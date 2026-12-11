"""HS655: setup recommends alerts plus one idle recovery agent, set with `steer init --rescuer`."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import release_flow
import steer_cli
import steer_setup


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

    def test_a_paused_rescuer_edit_keeps_a_competing_workspace_addition(self):
        self.init()
        paused, release, errors = threading.Event(), threading.Event(), []
        real_write = steer_setup.write_text_atomic

        def slow_write(path, text, mode):
            if path == self.config and '"ops-recovery"' in text and not paused.is_set():
                paused.set()
                release.wait(5)
            return real_write(path, text, mode)

        def rescuer_init():
            try:
                self.init("--rescuer", "ops-recovery")
            except Exception as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        with mock.patch("steer_setup.write_text_atomic", slow_write):
            first = threading.Thread(target=rescuer_init)
            first.start()
            self.assertTrue(paused.wait(5))
            second = threading.Thread(target=lambda: self.init("--workspace", "docs:Docs:docs-orchestrator"))
            second.start()
            second.join(0.5)
            self.assertTrue(second.is_alive(), "the second init must wait for the first one's lock")
            release.set()
            first.join(5)
            second.join(5)
        self.assertEqual(errors, [])
        after = json.loads(self.config.read_text())
        self.assertEqual(after["runtime"]["rescuers"], ["ops-recovery"])
        self.assertIn("docs", [w["id"] for w in after["workspaces"]])

    def test_workspace_retire_publish_waits_for_the_init_config_lock(self):
        import workspace_retire
        self.init()
        done = threading.Event()
        with mock.patch.dict(os.environ, {"STEER_CONFIG": str(self.config)}):
            conf = workspace_retire._Config()
            try:
                new_data = conf.data.replace(b'"Operator"', b'"Sam"')

                def publish():
                    conf.publish(new_data)
                    done.set()

                with steer_setup.config_write_lock(self.config.parent):
                    worker = threading.Thread(target=publish)
                    worker.start()
                    self.assertFalse(done.wait(0.5), "retire must not replace the config while init holds the lock")
                worker.join(5)
            finally:
                conf.close()
        self.assertTrue(done.is_set())
        self.assertEqual(json.loads(self.config.read_text())["owner_name"], "Sam")

if __name__ == "__main__":
    unittest.main()
