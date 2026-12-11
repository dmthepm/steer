"""HS655: setup recommends alerts plus one idle recovery agent, set with `steer init --rescuer`."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import release_flow
import workspace_retire
import steer_cli
import steer_setup
from tests.test_workspace_retire import RetireFixture


class RescuerSetupTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.env = steer_setup.Env(paths=steer_setup.Paths.default(home=root, state_dir=root / "state"))
        self.config = self.env.paths.config

    def tearDown(self):
        self.td.cleanup()

    def init(self, *argv):
        return steer_setup.run_init(steer_cli.build_parser().parse_args(["init", *argv]), self.env)

    def test_rescuer_flag_sets_only_runtime_rescuers_and_points_at_the_preset(self):
        self.init("--workspace", "ops:Ops:ops-orchestrator")
        raw = json.loads(self.config.read_text())
        raw["runtime"]["agent_blocked_seconds"] = 600
        raw["owner_name"] = "Sam"
        self.config.write_text(json.dumps(raw))
        res = self.init("--rescuer", "ops-recovery", "--rescuer", "ops-fallback")
        after = json.loads(self.config.read_text())
        self.assertEqual(after["runtime"]["rescuers"], ["ops-recovery", "ops-fallback"])
        self.assertEqual(after["runtime"]["agent_blocked_seconds"], 600)
        self.assertEqual(after["owner_name"], "Sam")
        self.assertEqual(after["runtime"]["single_user"], True)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        step = next(s for s in res["steps"] if s["id"] == "recovery")
        self.assertEqual(step["action"], "updated")
        self.assertTrue(any("Blocked agents" in n and "restart" in n for n in res["next"]))
        again = self.init("--rescuer", "ops-recovery", "--rescuer", "ops-fallback")
        self.assertEqual(next(s for s in again["steps"] if s["id"] == "recovery")["action"], "kept")

    def test_rescuer_flag_refuses_hc_addresses_and_duplicates_without_writing(self):
        self.init()
        before = self.config.read_bytes()
        for names in (["t1bb"], ["ops-recovery", "ops-recovery"], ["bad name"]):
            with self.subTest(names=names), self.assertRaises(steer_setup.SetupError):
                self.init(*sum((["--rescuer", n] for n in names), []))
        self.assertEqual(self.config.read_bytes(), before)

    def test_fresh_init_with_rescuer_writes_it(self):
        self.init("--rescuer", "ops-recovery")
        self.assertEqual(json.loads(self.config.read_text())["runtime"]["rescuers"], ["ops-recovery"])

    def recovery_row(self):
        return next(c for c in steer_setup.phase_core(self.env) if c["id"] == "agents.recovery")

    def test_doctor_core_warns_without_a_rescuer_and_passes_only_with_a_healthy_one(self):
        self.init()
        row = self.recovery_row()
        self.assertEqual(row["status"], "warn")
        self.assertIn("steer init --rescuer", row["fix"])
        self.init("--rescuer", "ops-recovery")
        with mock.patch("steer_guards.rescuer_counts", return_value=(1, 1)):
            row = self.recovery_row()
        self.assertEqual((row["status"], row["detail"]), ("pass", "1 configured, 1 healthy"))
        with mock.patch("steer_guards.rescuer_counts", return_value=(1, 0)):
            self.assertEqual(self.recovery_row()["status"], "warn")
        with mock.patch("steer_guards.rescuer_counts", side_effect=OSError("hc down")):
            self.assertEqual(self.recovery_row()["status"], "warn")

    def test_doctor_reports_recovery_unverified_when_the_config_is_missing_or_invalid(self):
        self.init("--rescuer", "ops-recovery")
        good = self.config.read_text()
        for broken in (None, "{not json", json.dumps({"schema": "nope"})):
            with self.subTest(broken=broken):
                if broken is None:
                    self.config.unlink()
                else:
                    self.config.write_text(broken)
                    self.config.chmod(0o600)
                row = self.recovery_row()
                self.assertEqual(row["status"], "warn")
                self.assertIn("unverified", row["detail"])
        self.config.write_text(good)

    def test_no_rescuer_clears_the_list_and_omitting_it_keeps_it(self):
        self.init("--rescuer", "ops-recovery")
        self.init()
        self.assertEqual(json.loads(self.config.read_text())["runtime"]["rescuers"], ["ops-recovery"])
        res = self.init("--no-rescuer")
        self.assertEqual(json.loads(self.config.read_text())["runtime"]["rescuers"], [])
        self.assertEqual(next(s for s in res["steps"] if s["id"] == "recovery")["action"], "updated")
        self.assertTrue(any("only alerts" in n for n in res["next"]))
        with self.assertRaises(steer_setup.SetupError):
            self.init("--no-rescuer", "--rescuer", "ops-recovery")

    def test_refused_rescuer_on_a_fresh_home_creates_nothing(self):
        state = self.env.paths.state_dir
        with self.assertRaises(steer_setup.SetupError):
            self.init("--workspace", "ops:Ops:ops-orchestrator", "--rescuer", "t1bb")
        self.assertFalse(state.exists())
        self.assertFalse((self.env.paths.bin_dir / "steer").exists())

    def test_refused_rescuer_keeps_a_valid_workspace_addition_out_of_the_config(self):
        self.init()
        before = self.config.read_bytes()
        with self.assertRaises(steer_setup.SetupError):
            self.init("--workspace", "docs:Docs:docs-orchestrator", "--rescuer", "t1bb")
        self.assertEqual(self.config.read_bytes(), before)
        with self.assertRaises(steer_setup.SetupError):
            self.init("--workspace", "docs:Docs:docs-orchestrator", "--vapid-contact", "mailto:bad")
        self.assertEqual(self.config.read_bytes(), before)

    def test_a_config_changed_after_planning_is_refused_and_the_newer_edit_kept(self):
        self.init()
        real = steer_setup._publish_config
        interleaved = []

        def interleave(paths, data, expect_sha):
            if b"ops-recovery" in data and not interleaved:
                interleaved.append(True)
                self.init("--workspace", "docs:Docs:docs-orchestrator")
            return real(paths, data, expect_sha)

        with mock.patch("steer_setup._publish_config", interleave):
            with self.assertRaisesRegex(steer_setup.SetupError, "changed while steer init ran; nothing was written"):
                self.init("--rescuer", "ops-recovery")
        after = json.loads(self.config.read_text())
        self.assertIn("docs", [w["id"] for w in after["workspaces"]])
        self.assertEqual(after["runtime"]["rescuers"], [])
        self.assertEqual([p.name for p in self.config.parent.glob(".steer.config.json.init.*")], [])

    def test_a_token_path_refusal_writes_no_roster(self):
        self.init()
        before = self.config.read_bytes()
        token = self.env.paths.token
        token.unlink()
        token.mkdir()
        with self.assertRaisesRegex(steer_setup.SetupError, "not a regular file"):
            self.init("--rescuer", "ops-recovery")
        self.assertEqual(self.config.read_bytes(), before)

    def test_a_late_step_failure_leaves_the_config_unwritten(self):
        self.init()
        before = self.config.read_bytes()
        with mock.patch("steer_setup.create_token_exclusive", side_effect=OSError("disk full")):
            self.env.paths.token.unlink()
            with self.assertRaises(OSError):
                self.init("--rescuer", "ops-recovery")
        self.assertEqual(self.config.read_bytes(), before)

    def big_config(self, pad):
        self.init()
        raw = json.loads(self.config.read_text())
        raw["workspaces"] = [dict(raw["workspaces"][0], id=f"w{i:02d}", letter=chr(65 + i), aliases=[f"w{i:02d}"],
                                  orchestrator=f"w{i:02d}-orchestrator", description="d" * pad) for i in range(20)]
        raw["local_owner"] = "w00"
        raw["runtime"]["rescuers"] = []
        self.config.write_text(json.dumps(raw, separators=(",", ":")))
        return raw

    def test_the_written_config_stays_within_the_size_steer_reads(self):
        self.big_config(120)
        compact = self.config.stat().st_size
        self.assertGreater(len(json.dumps(json.loads(self.config.read_text()), indent=2)), compact + 50)
        with mock.patch.object(steer_setup.steer_config, "MAX_CONFIG_BYTES", compact + 50):
            self.init("--rescuer", "ops-recovery")  # indented it would not fit; compact does
            self.assertLessEqual(self.config.stat().st_size, compact + 50)
            loaded = steer_setup.steer_config.load_steer_config(config_path=self.config)
            self.assertEqual(loaded["runtime"]["rescuers"], ["ops-recovery"])
        self.big_config(120)
        before = self.config.read_bytes()
        with mock.patch.object(steer_setup.steer_config, "MAX_CONFIG_BYTES", compact + 5):
            with self.assertRaisesRegex(steer_setup.SetupError, f"over the {compact + 5}-byte limit"):
                self.init("--rescuer", "ops-recovery")
        self.assertEqual(self.config.read_bytes(), before)

    def test_a_null_runtime_takes_a_rescuer_as_the_loader_reads_it(self):
        self.init()
        raw = json.loads(self.config.read_text())
        raw["runtime"] = None
        self.config.write_text(json.dumps(raw))
        steer_setup.steer_config.load_steer_config(config_path=self.config)
        self.init("--rescuer", "ops-recovery")
        self.assertEqual(json.loads(self.config.read_text())["runtime"], {"rescuers": ["ops-recovery"]})
        raw["runtime"] = None
        self.config.write_text(json.dumps(raw))
        self.init("--no-rescuer")
        self.assertEqual(json.loads(self.config.read_text())["runtime"], {"rescuers": []})


class RescuerDuringRetireTests(RetireFixture):
    def setUp(self):
        super().setUp()
        self.env = steer_setup.Env(paths=steer_setup.Paths.default(home=self.root, state_dir=self.state))

    def rescuer_init(self):
        args = steer_cli.build_parser().parse_args(["init", "--rescuer", "ops-recovery"])
        return steer_setup.run_init(args, self.env)

    def test_init_between_fence_and_publish_is_refused_and_the_retire_finishes(self):
        real_publish = workspace_retire._Config.publish
        refused = []

        def publish(conf, new_data):
            try:
                self.rescuer_init()
            except steer_setup.SetupError as exc:
                refused.append(str(exc))
            return real_publish(conf, new_data)

        with mock.patch.object(workspace_retire._Config, "publish", publish), \
                mock.patch.object(steer_setup, "WORKSPACE_LOCK_WAIT_SECONDS", 0.2):
            res = workspace_retire.apply("personal")
        self.assertTrue(res["applied"])
        self.assertEqual(len(refused), 1)
        self.assertIn("retire or restore is running", refused[0])
        after = json.loads(self.cfg.read_text())
        self.assertNotIn("personal", [w["id"] for w in after["workspaces"]])
        self.assertNotIn("rescuers", after["runtime"])
        self.rescuer_init()
        self.assertEqual(json.loads(self.cfg.read_text())["runtime"]["rescuers"], ["ops-recovery"])
        workspace_retire.restore("personal")
        restored = json.loads(self.cfg.read_text())
        self.assertIn("personal", [w["id"] for w in restored["workspaces"]])
        self.assertEqual(restored["runtime"]["rescuers"], ["ops-recovery"])
        self.assertEqual(self.fence_count(), 0)

    def test_init_refuses_while_an_interrupted_retire_waits_for_recovery(self):
        record_dir = self.state / workspace_retire.RECORD_DIRNAME
        record_dir.mkdir(mode=0o700, exist_ok=True)
        (record_dir / "personal.json").write_text(json.dumps({"state": "pending"}))
        before = self.cfg.read_bytes()
        with self.assertRaisesRegex(steer_setup.SetupError, "interrupted retire of personal"):
            self.rescuer_init()
        self.assertEqual(self.cfg.read_bytes(), before)

if __name__ == "__main__":
    unittest.main()
