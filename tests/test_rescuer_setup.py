"""HS655: setup recommends alerts plus one idle recovery agent (opt-in), set with `steer recovery set|clear`.

The roster edit is its own verb, apart from `steer init`: it changes only runtime.rescuers, under the workspace
retire lock, as a compare-and-swap of bytes the service loader accepted, and a refusal changes nothing."""
import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import release_flow
import steer_cli
import steer_recovery
import steer_setup
import workspace_retire
from tests.test_workspace_retire import CONFIG_TEXT, RetireFixture, run_cli

ROOT = Path(__file__).resolve().parents[1]


def tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


class RecoveryVerbTests(RetireFixture):
    def setUp(self):
        super().setUp()
        self.env = steer_setup.Env(paths=steer_setup.Paths.default(home=self.root, state_dir=self.state))

    def raw(self):
        return json.loads(self.cfg.read_text())

    def write_raw(self, raw, **kw):
        self.cfg.write_text(json.dumps(raw, **kw))
        os.chmod(self.cfg, 0o600)

    def test_set_changes_only_runtime_rescuers_and_clear_empties_them(self):
        before = self.raw()
        res = steer_recovery.set_rescuers(["ops-recovery", "ops-fallback"])
        after = self.raw()
        self.assertEqual(after["runtime"].pop("rescuers"), ["ops-recovery", "ops-fallback"])
        self.assertEqual(after, before)
        self.assertEqual(res["action"], "updated")
        self.assertTrue(any("Blocked agents" in n for n in res["next"]))
        self.assertEqual(self.cfg.stat().st_mode & 0o777, 0o600)
        self.assertEqual(steer_recovery.set_rescuers(["ops-recovery", "ops-fallback"])["action"], "kept")
        res = steer_recovery.set_rescuers([])
        self.assertEqual(self.raw()["runtime"]["rescuers"], [])
        self.assertTrue(any("only alerts" in n for n in res["next"]))
        self.assertEqual([p for p in os.listdir(self.state) if ".recovery." in p], [])

    def test_cli_set_and_clear(self):
        rc, out, _ = run_cli(["recovery", "set", "ops-recovery", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["rescuers"], ["ops-recovery"])
        rc, out, _ = run_cli(["recovery", "clear"])
        self.assertEqual(rc, 0)
        self.assertIn("alerts only", out)
        self.assertEqual(self.raw()["runtime"]["rescuers"], [])

    def test_refusals_change_nothing(self):
        before = self.cfg.read_bytes()
        for names in (["t1bb"], ["ops-recovery", "ops-recovery"], ["bad name"]):
            with self.subTest(names=names), self.assertRaises(steer_recovery.RecoveryError):
                steer_recovery.set_rescuers(names)
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_init_no_longer_edits_the_roster(self):
        parser = steer_cli.build_parser()
        for flag in ("--rescuer", "--no-rescuer"):
            with self.subTest(flag=flag), self.assertRaises(SystemExit), \
                    mock.patch("sys.stderr"):
                parser.parse_args(["init", flag, "ops-recovery"] if flag == "--rescuer" else ["init", flag])

    # r3 case 1 (VAPID / clipboard failures after the roster save) and case 2 (unit files written before a pending
    # retire refusal) are N/A: the verb runs no other step. A pending retire refuses it with nothing changed.
    def test_set_runs_no_install_step(self):
        before = tree(self.root)
        with mock.patch("webpush.ensure_vapid_keys") as vapid, mock.patch("steer_setup.copy_token_to_clipboard") as clip, \
                mock.patch("steer_setup.service_files") as units, mock.patch("steer_setup.install_herdr_mods") as mods:
            steer_recovery.set_rescuers(["ops-recovery"])
        for m in (vapid, clip, units, mods):
            m.assert_not_called()
        self.assertEqual(sorted(set(tree(self.root)) - set(before)),
                         [f"state/{workspace_retire.RECORD_DIRNAME}", f"state/{workspace_retire.RECORD_DIRNAME}/.lock"])

    def test_a_pending_retire_refuses_with_nothing_changed(self):
        record_dir = self.state / workspace_retire.RECORD_DIRNAME
        record_dir.mkdir(mode=0o700)
        before = self.cfg.read_bytes()
        record = {"schema": workspace_retire.RECORD_SCHEMA, "workspace": "personal", "state": "pending",
                  "config_path": str(self.cfg), "alerts": []}
        (record_dir / "personal.json").write_text(json.dumps(record))
        os.chmod(record_dir / "personal.json", 0o600)
        with self.assertRaisesRegex(steer_recovery.RecoveryError, "interrupted retire of personal"):
            steer_recovery.set_rescuers(["ops-recovery"])
        self.assertEqual(self.cfg.read_bytes(), before)

    # r3 case 3: bounded, custody-checked reads of the config and of retire records.
    def test_an_oversized_config_is_refused_after_reading_at_most_cap_plus_one(self):
        cap = steer_recovery.steer_config.MAX_CONFIG_BYTES
        self.cfg.write_bytes(b" " * (1024 * 1024))
        reads = []
        real_read = os.read

        def counting_read(fd, n):
            data = real_read(fd, n)
            reads.append(len(data))
            return data

        with mock.patch("steer_recovery.os.read", counting_read):
            with self.assertRaisesRegex(steer_recovery.RecoveryError, "outside 1..131072 bytes"):
                steer_recovery.set_rescuers(["ops-recovery"])
        self.assertLessEqual(sum(reads), cap + 1)

    def test_unsafe_config_and_record_files_are_refused_without_reading_them(self):
        before = self.cfg.read_bytes()
        os.chmod(self.cfg, 0o620)
        with self.assertRaisesRegex(steer_recovery.RecoveryError, "group- or world-writable"):
            steer_recovery.set_rescuers(["ops-recovery"])
        os.chmod(self.cfg, 0o600)
        record_dir = self.state / workspace_retire.RECORD_DIRNAME
        record_dir.mkdir(mode=0o700, exist_ok=True)
        fifo = record_dir / "personal.json"
        os.mkfifo(fifo, 0o600)  # a FIFO would block a plain open; the guarded reader refuses it
        with self.assertRaisesRegex(steer_recovery.RecoveryError, "not a regular file"):
            steer_recovery.set_rescuers(["ops-recovery"])
        fifo.unlink()
        for leaf, body in (("personal.json", "{not json"), ("product.json", json.dumps({"state": "pending"})),
                           ("Notes.json", "{}")):
            with self.subTest(leaf=leaf):
                (record_dir / leaf).write_text(body)
                os.chmod(record_dir / leaf, 0o600)
                with self.assertRaises(steer_recovery.RecoveryError):
                    steer_recovery.set_rescuers(["ops-recovery"])
                (record_dir / leaf).unlink()
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_retire_running_refuses_and_a_change_after_reading_is_not_overwritten(self):
        with workspace_retire._locked(), mock.patch.object(steer_recovery, "LOCK_WAIT_SECONDS", 0.1):
            with self.assertRaisesRegex(steer_recovery.RecoveryError, "retire, restore or config change is running"):
                steer_recovery.set_rescuers(["ops-recovery"])
        real_check = steer_recovery._check_with_loader

        def interleave(dfd, path, data):
            raw = self.raw()
            raw["owner_name"] = "Sam"
            self.write_raw(raw)
            return real_check(dfd, path, data)

        with mock.patch("steer_recovery._check_with_loader", interleave):
            with self.assertRaisesRegex(steer_recovery.RecoveryError, "changed while"):
                steer_recovery.set_rescuers(["ops-recovery"])
        self.assertEqual(self.raw()["owner_name"], "Sam")
        self.assertNotIn("rescuers", self.raw()["runtime"])

    # r4: init's own config writes share the lock and the compare-and-swap, from both commands' entry points.
    def init(self, *argv):
        return steer_setup.run_init(steer_cli.build_parser().parse_args(["init", *argv]), self.env)

    def test_init_paused_before_its_write_cannot_erase_a_roster_saved_meanwhile(self):
        real = steer_recovery.publish_config
        for argv in (["--workspace", "docs:Docs:docs-orchestrator"], ["--vapid-contact", "mailto:ops@example.com"]):
            with self.subTest(argv=argv):
                run_cli(["recovery", "clear"])
                before_init = self.raw()

                def paused(state_dir, path, data, expect_sha):
                    rc, out, err = run_cli(["recovery", "set", "ops-recovery"])
                    self.assertEqual(rc, 0, err)
                    self.assertEqual(self.raw()["runtime"]["rescuers"], ["ops-recovery"])
                    return real(state_dir, path, data, expect_sha)

                with mock.patch("steer_recovery.publish_config", paused):
                    with self.assertRaisesRegex(steer_setup.SetupError, "changed while this ran; nothing was changed"):
                        self.init(*argv)
                after = self.raw()
                self.assertEqual(after["runtime"]["rescuers"], ["ops-recovery"])
                self.assertEqual(after["workspaces"], before_init["workspaces"])
                self.assertEqual(after.get("mail_subject"), before_init.get("mail_subject"))
        self.init("--workspace", "docs:Docs:docs-orchestrator")  # run again: both edits stand
        after = self.raw()
        self.assertEqual(after["runtime"]["rescuers"], ["ops-recovery"])
        self.assertIn("docs", [w["id"] for w in after["workspaces"]])

    def test_recovery_paused_before_its_write_keeps_init_out_and_both_edits_stand(self):
        real = steer_recovery._check_with_loader
        refused = []

        def paused(dfd, path, data):
            try:
                self.init("--workspace", "docs:Docs:docs-orchestrator")
            except steer_setup.SetupError as exc:
                refused.append(str(exc))
            return real(dfd, path, data)

        with mock.patch("steer_recovery._check_with_loader", paused), \
                mock.patch.object(steer_recovery, "LOCK_WAIT_SECONDS", 0.1):
            rc, _, err = run_cli(["recovery", "set", "ops-recovery"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(refused), 1)
        self.assertIn("config change is running", refused[0])
        self.assertNotIn("docs", [w["id"] for w in self.raw()["workspaces"]])
        self.init("--workspace", "docs:Docs:docs-orchestrator")
        after = self.raw()
        self.assertEqual(after["runtime"]["rescuers"], ["ops-recovery"])
        self.assertIn("docs", [w["id"] for w in after["workspaces"]])

    def test_init_creating_a_config_never_replaces_one_that_appeared(self):
        self.cfg.unlink()

        def appear(state_dir, path, data, expect_sha):
            self.cfg.write_text(CONFIG_TEXT)
            os.chmod(self.cfg, 0o600)
            return real(state_dir, path, data, expect_sha)

        real = steer_recovery.publish_config
        with mock.patch("steer_recovery.publish_config", appear):
            with self.assertRaisesRegex(steer_setup.SetupError, "already exists"):
                self.init()
        self.assertEqual(self.cfg.read_text(), CONFIG_TEXT)

    def test_retire_and_restore_around_a_roster_edit(self):
        self.assertTrue(workspace_retire.apply("personal")["applied"])
        steer_recovery.set_rescuers(["ops-recovery"])
        workspace_retire.restore("personal")
        restored = self.raw()
        self.assertIn("personal", [w["id"] for w in restored["workspaces"]])
        self.assertEqual(restored["runtime"]["rescuers"], ["ops-recovery"])
        self.assertEqual(self.fence_count(), 0)

    def test_size_cap_uses_compact_output_or_refuses(self):
        raw = self.raw()
        raw["role_labels"] = {f"role{i:03d}": "x" * 20 for i in range(40)}
        self.write_raw(raw, separators=(",", ":"))
        compact = self.cfg.stat().st_size
        indented = len(json.dumps(raw, indent=2))
        self.assertGreater(indented, compact + 60)
        with mock.patch.object(steer_recovery.steer_config, "MAX_CONFIG_BYTES", compact + 60):
            steer_recovery.set_rescuers(["ops-recovery"])
            self.assertLessEqual(self.cfg.stat().st_size, compact + 60)
            loaded = steer_recovery.steer_config.load_steer_config(config_path=self.cfg)
            self.assertEqual(loaded["runtime"]["rescuers"], ["ops-recovery"])
        self.write_raw(raw, separators=(",", ":"))
        before = self.cfg.read_bytes()
        with mock.patch.object(steer_recovery.steer_config, "MAX_CONFIG_BYTES", compact + 5):
            with self.assertRaisesRegex(steer_recovery.RecoveryError, f"over the {compact + 5}-byte limit"):
                steer_recovery.set_rescuers(["ops-recovery"])
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_a_null_runtime_takes_a_roster_as_the_loader_reads_it(self):
        raw = {k: v for k, v in self.raw().items() if k != "runtime"}
        self.write_raw(dict(raw, runtime=None))
        steer_recovery.set_rescuers(["ops-recovery"])
        self.assertEqual(self.raw()["runtime"], {"rescuers": ["ops-recovery"]})
        self.write_raw(dict(raw, runtime=None))
        steer_recovery.set_rescuers([])
        self.assertEqual(self.raw()["runtime"], {"rescuers": []})

    def test_a_missing_config_is_refused(self):
        self.cfg.unlink()
        with self.assertRaisesRegex(steer_recovery.RecoveryError, "run steer init first"):
            steer_recovery.set_rescuers(["ops-recovery"])
        self.assertFalse(self.cfg.exists())

    def recovery_row(self):
        return next(c for c in steer_setup.phase_core(self.env) if c["id"] == "agents.recovery")

    def test_doctor_core_warns_unless_a_rescuer_is_verified_healthy(self):
        row = self.recovery_row()
        self.assertEqual(row["status"], "warn")
        self.assertIn("steer recovery set", row["fix"])
        steer_recovery.set_rescuers(["ops-recovery"])
        with mock.patch("steer_guards.rescuer_report", return_value=(1, 1, {})):
            row = self.recovery_row()
        self.assertEqual((row["status"], row["detail"]), ("pass", "1 configured, 1 healthy"))
        with mock.patch("steer_guards.rescuer_report", return_value=(1, 0, {"ops-recovery": ("missing", "gone")})):
            self.assertEqual(self.recovery_row()["status"], "warn")
        with mock.patch("steer_guards.rescuer_report", side_effect=OSError("hc down")):
            self.assertEqual(self.recovery_row()["status"], "warn")
        for broken in (None, "{not json"):
            with self.subTest(broken=broken):
                if broken is None:
                    self.cfg.unlink()
                else:
                    self.cfg.write_text(broken)
                    os.chmod(self.cfg, 0o600)
                row = self.recovery_row()
                self.assertEqual(row["status"], "warn")
                self.assertIn("unverified", row["detail"])


    def test_doctor_names_why_each_configured_rescuer_is_not_healthy(self):
        steer_recovery.set_rescuers(["ops-recovery", "spare"])
        why = "foreground pid 4242 executable failed verification for codex: executable is outside every allowed install folder"
        report = (2, 0, {"ops-recovery": ("root", why), "spare": ("missing", "no hc terminal with this name")})
        with mock.patch("steer_guards.rescuer_report", return_value=report):
            rows = {c["id"]: c for c in steer_setup.phase_core(self.env) if c["id"].startswith("agents.recovery")}
        self.assertEqual(rows["agents.recovery"]["status"], "warn")
        self.assertEqual(rows["agents.recovery"]["detail"], "2 configured, 0 healthy")
        self.assertEqual((rows["agents.recovery.ops-recovery"]["status"], rows["agents.recovery.ops-recovery"]["detail"]),
                         ("warn", why))
        self.assertIn("runtime.local_app_roots.<app>", rows["agents.recovery.ops-recovery"]["fix"])
        # Any other refusal (name, owner, mode) never suggests extending trust.
        named = "foreground pid 4242 executable failed verification for codex: executable name is not codex"
        with mock.patch("steer_guards.rescuer_report", return_value=(1, 0, {"ops-recovery": ("verify", named)})):
            row = next(c for c in steer_setup.phase_core(self.env) if c["id"] == "agents.recovery.ops-recovery")
        self.assertEqual(row["detail"], named)
        self.assertIn("do not widen runtime.local_app_roots", row["fix"])
        self.assertIn("hc terminal with exactly this name", rows["agents.recovery.spare"]["fix"])
        with mock.patch("steer_guards.rescuer_report", return_value=(2, 1, {"spare": ("state", "agent state=blocked")})):
            rows = {c["id"]: c for c in steer_setup.phase_core(self.env) if c["id"].startswith("agents.recovery")}
        self.assertEqual(rows["agents.recovery"]["status"], "pass")
        self.assertEqual((rows["agents.recovery.spare"]["status"], rows["agents.recovery.spare"]["detail"]),
                         ("warn", "agent state=blocked"))
        self.assertNotIn("agents.recovery.ops-recovery", rows)


class RecoveryDocsTests(unittest.TestCase):
    def test_post_update_review_recommends_a_recovery_agent(self):
        self.assertIn("alerts plus one idle recovery agent", release_flow.WELCOME_PROMPT)
        self.assertIn("steer recovery set", release_flow.WELCOME_PROMPT)

    def test_skills_recommend_alerts_plus_recovery_agent_as_opt_in(self):
        skills = ROOT / "skills"
        setup = (skills / "steer-setup" / "SKILL.md").read_text()
        self.assertIn("A) alerts plus one idle recovery agent *(recommended)*, B) alerts only, or C) off", setup)
        for rel in ("steer-setup/SKILL.md", "steer-setup/references/day-2.md", "steer-workspaces/SKILL.md"):
            text = (skills / rel).read_text()
            self.assertIn("steer recovery set", text, rel)
            self.assertIn("opt-in", text, rel)
            self.assertNotIn("--rescuer", text, rel)
            self.assertNotIn("edit the private Steer config and set `runtime.rescuers`", text, rel)
        self.assertIn("steer recovery clear", (skills / "steer-setup" / "references" / "day-2.md").read_text())


if __name__ == "__main__":
    unittest.main()
