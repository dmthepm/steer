#!/usr/bin/env python3
"""`steer init --herdr-recovery`, `steer doctor --phase herdr` recovery rows, and the bare-shell alert's fix line."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import herdr_recovery
import steer_cli
import steer_setup
import system_status
from test_steer_setup import SetupTestBase, _by_id, _init_args

SESSION = "01234567-89ab-cdef-0123-456789abcdef"


class PinAndReleaseTests(unittest.TestCase):
    def test_vendored_hook_matches_the_pin_and_ships_in_the_shared_release(self):
        body = (ROOT / herdr_recovery.HOOK_NAME).read_bytes()
        self.assertEqual(hashlib.sha256(body).hexdigest(), herdr_recovery.HOOK_SHA256)
        self.assertEqual(herdr_recovery.hook_bytes(ROOT), body)
        for name in ("herdr_recovery.py", herdr_recovery.HOOK_NAME):
            self.assertIn(name, steer_setup.SHARED_RELEASE_CLI_FILES)

    def test_init_flag_parses_and_doc_names_it(self):
        args = steer_cli.build_parser().parse_args(["init", "--herdr-recovery"])
        self.assertTrue(args.herdr_recovery)
        ref = (ROOT / "skills/steer-setup/references/herdr.md").read_text()
        self.assertIn("steer init --herdr-recovery", ref)
        self.assertIn("hc.recovery.<name>", ref)

    def test_fix_line_is_one_exact_line(self):
        line = herdr_recovery.fix_line("ops-orchestrator")
        self.assertTrue(line.startswith("steer init --herdr-recovery, then restart the agent in ops-orchestrator"))
        self.assertIn("claude --continue", line)
        self.assertIn("codex resume --last", line)
        self.assertIn("agy --continue", line)
        self.assertNotIn("\n", line)
        self.assertIn("in that terminal", herdr_recovery.fix_line("bad name; rm -rf"))


class _Umask022:
    """Real homes are 0755 at most: pin the umask so a 002 shell cannot make the fixtures group-writable."""

    def setUp(self):
        previous = os.umask(0o022)
        self.addCleanup(os.umask, previous)
        super().setUp()
        os.chmod(self.home, 0o755)


class InstallTests(_Umask022, SetupTestBase):
    def setUp(self):
        super().setUp()
        self.env = self.make_env()

    def put(self, rel, data, mode=0o600):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(json.dumps(data))
        os.chmod(path, mode)
        return path

    def starts(self, rel):
        data = json.loads((self.home / rel).read_text())
        return [h["command"] for g in data["hooks"]["SessionStart"] for h in g["hooks"]]

    def test_installs_into_every_config_dir_in_use_idempotently(self):
        roster = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "role-roster --agent x"}]}],
                            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}]},
                  "model": "opus"}
        self.put(".claude-backup/settings.json", roster)
        self.put(".codex-work/hooks.json", {"hooks": {"Stop": [{"hooks": [{"command": "keep-me"}]}]}})
        (self.home / ".claude-Bad").mkdir()
        (self.home / ".claude.json").write_text("{}")
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (self.home / ".claude-link").symlink_to(outside, target_is_directory=True)
        steps = herdr_recovery.install(self.env)
        cmd = shlex.quote(str(self.home / ".local/bin/hc-osc7577"))
        self.assertEqual({s["detail"] for s in steps}, {
            "~/.local/bin/hc-osc7577", "~/.claude/settings.json", "~/.claude-backup/settings.json",
            "~/.codex/hooks.json", "~/.codex-work/hooks.json", "~/.gemini/config/hooks.json"})
        helper = self.home / ".local/bin/hc-osc7577"
        self.assertEqual(hashlib.sha256(helper.read_bytes()).hexdigest(), herdr_recovery.HOOK_SHA256)
        self.assertEqual(helper.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.starts(".claude-backup/settings.json"), ["role-roster --agent x", cmd + " --hook claude"])
        backup = json.loads((self.home / ".claude-backup/settings.json").read_text())
        self.assertEqual(backup["hooks"]["PreToolUse"], roster["hooks"]["PreToolUse"])
        self.assertEqual(backup["model"], "opus")
        self.assertEqual(self.starts(".claude/settings.json"), [cmd + " --hook claude"])
        self.assertEqual(self.starts(".codex-work/hooks.json"), [cmd + " --hook codex"])
        self.assertEqual(json.loads((self.home / ".codex-work/hooks.json").read_text())["hooks"]["Stop"],
                         [{"hooks": [{"command": "keep-me"}]}])
        agy = json.loads((self.home / ".gemini/config/hooks.json").read_text())
        self.assertEqual(set(agy["hc-native-recovery"]), {"SessionStart", "PreInvocation"})
        self.assertEqual(list((self.home / ".claude-Bad").iterdir()), [])
        self.assertEqual(list(outside.iterdir()), [])
        for rel in (".claude/settings.json", ".gemini/config/hooks.json"):
            self.assertEqual((self.home / rel).stat().st_mode & 0o777, 0o600)
        snapshot = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file() and not p.is_symlink()}
        again = herdr_recovery.install(self.env)
        self.assertTrue(all(s["action"] == "kept" for s in again), again)
        self.assertEqual(snapshot, {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file() and not p.is_symlink()})

    def test_unsafe_dirs_files_and_conflicts_write_nothing(self):
        cases = []
        def writable_dir():
            self.put(".claude-backup/settings.json", {})
            os.chmod(self.home / ".claude-backup", 0o775)
        def writable_file():
            self.put(".claude-backup/settings.json", {}, mode=0o664)
        def symlinked_settings():
            target = self.put("elsewhere.json", {})
            (self.home / ".claude").mkdir(mode=0o700)
            (self.home / ".claude/settings.json").symlink_to(target)
        def agy_conflict():
            self.put(".gemini/config/hooks.json", {"hc-native-recovery": {"SessionStart": [{"command": "other"}]}})
        def bad_json():
            path = self.home / ".codex/hooks.json"
            path.parent.mkdir(mode=0o700)
            path.write_text("{not json")
            os.chmod(path, 0o600)
        cases = [("writable dir", writable_dir, "chmod go-w"), ("writable file", writable_file, "chmod go-w"),
                 ("symlinked settings", symlinked_settings, "cannot read"), ("agy conflict", agy_conflict, "differs"),
                 ("bad json", bad_json, "not valid JSON")]
        for label, arrange, message in cases:
            with self.subTest(case=label):
                shutil.rmtree(self.home)
                self.home.mkdir(mode=0o755)
                arrange()
                before = sorted(str(p) for p in self.home.rglob("*"))
                with self.assertRaisesRegex(steer_setup.SetupError, message):
                    herdr_recovery.install(self.env)
                self.assertEqual(before, sorted(str(p) for p in self.home.rglob("*")))

    def test_a_hook_that_does_not_match_the_pin_is_never_installed(self):
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        (repo / "hc-osc7577").write_bytes((ROOT / "hc-osc7577").read_bytes() + b"\n# changed\n")
        self.env.paths.repo_dir = repo
        with self.assertRaisesRegex(steer_setup.SetupError, "pinned sha256"):
            herdr_recovery.install(self.env)
        self.assertFalse((self.home / ".local").exists())
        (repo / "hc-osc7577").unlink()
        with self.assertRaisesRegex(steer_setup.SetupError, "missing"):
            herdr_recovery.install(self.env)

    def test_conditional_copies_do_not_count_and_an_unconditional_entry_is_added(self):
        """Security HOLD (HS625, 21fc2e49): a matcher- or condition-limited copy was treated as installed."""
        cmd = herdr_recovery.hook_command(self.home, "claude")
        for groups in ([{"matcher": "startup", "hooks": [{"type": "command", "command": cmd}]}],
                       [{"hooks": [{"type": "command", "command": cmd, "if": "Bash(git *)"}]}],
                       [{"when": "x", "hooks": [{"type": "command", "command": cmd}]}]):
            with self.subTest(groups=groups):
                self.put(".claude/settings.json", {"hooks": {"SessionStart": groups}})
                herdr_recovery.install(self.env)
                after = json.loads((self.home / ".claude/settings.json").read_text())["hooks"]["SessionStart"]
                self.assertEqual(after, groups + [{"hooks": [{"type": "command", "command": cmd, "timeout": 5}]}])
        self.assertTrue(herdr_recovery.unconditional_start([{"matcher": "*", "hooks": [{"command": cmd}]}], cmd))

    def test_init_removes_a_stale_clear_and_repairs_the_helper_mode(self):
        """Security HOLD (HS625, 21fc2e49): init kept a stale SessionEnd --clear and a 0600 helper."""
        cmd = herdr_recovery.hook_command(self.home, "claude")
        herdr_recovery.install(self.env)
        settings = self.home / ".claude/settings.json"
        data = json.loads(settings.read_text())
        data["hooks"]["SessionEnd"] = [{"matcher": "x", "hooks": [{"type": "command", "command": cmd + " --clear"},
                                                                 {"type": "command", "command": "keep-me"}]}]
        settings.write_text(json.dumps(data))
        helper = self.home / ".local/bin/hc-osc7577"
        os.chmod(helper, 0o600)
        steps = {s["detail"]: s["action"] for s in herdr_recovery.install(self.env)}
        self.assertEqual(steps["~/.local/bin/hc-osc7577"], "mode fixed")
        self.assertEqual(steps["~/.claude/settings.json"], "updated")
        self.assertEqual(helper.stat().st_mode & 0o777, 0o755)
        self.assertEqual(json.loads(settings.read_text())["hooks"]["SessionEnd"],
                         [{"matcher": "x", "hooks": [{"type": "command", "command": "keep-me"}]}])
        self.assertTrue(all(a == "kept" for a in (s["action"] for s in herdr_recovery.install(self.env))))

    def test_a_config_edited_during_init_is_refused_not_overwritten(self):
        """Security HOLD (HS625, 21fc2e49): the merge planned from earlier snapshots."""
        self.put(".claude/settings.json", {})
        codex = self.put(".codex/hooks.json", {})
        real = herdr_recovery._write

        def racing(dfd, name, body, mode):
            if name == "hc-osc7577":
                codex.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "added-meanwhile"}]}]}}))
            return real(dfd, name, body, mode)

        with mock.patch.object(herdr_recovery, "_write", side_effect=racing):
            with self.assertRaisesRegex(steer_setup.SetupError, r"~/\.codex/hooks\.json changed while installing"):
                herdr_recovery.install(self.env)
        self.assertIn("added-meanwhile", codex.read_text())
        self.assertNotIn("hc-osc7577", codex.read_text())

    def test_a_fifo_in_place_of_the_vendored_hook_is_refused_without_blocking(self):
        repo = Path(self.tmp.name) / "fifo-repo"
        repo.mkdir()
        os.mkfifo(repo / "hc-osc7577", 0o600)
        with self.assertRaisesRegex(steer_setup.SetupError, "missing"):
            herdr_recovery.hook_bytes(repo)

    def test_run_init_flag_installs_and_points_at_doctor(self):
        res = steer_setup.run_init(_init_args(herdr_recovery=True), self.env)
        self.assertTrue(any(s["id"] == "herdr.recovery" and s["detail"] == "~/.claude/settings.json" for s in res["steps"]))
        self.assertIn("steer doctor --phase herdr", res["next"])
        self.assertTrue(any("hook-trust" in n for n in res["next"]))


class DoctorTests(_Umask022, SetupTestBase):
    """Record owners are real child processes whose command line names the CLI (as node runs cli.js), each with its
    own account variable. The home sits under the real home, so account dirs have safe ancestors as in production."""

    def setUp(self):
        super().setUp()
        safe = tempfile.TemporaryDirectory(dir=Path.home(), prefix=".steer-hs625-")
        self.addCleanup(safe.cleanup)
        os.chmod(safe.name, 0o755)
        self.home = Path(safe.name) / "home"
        self.home.mkdir(mode=0o755)
        self.paths = steer_setup.Paths.default(home=self.home)
        self.env = self.make_env()
        self.env.proc_root = Path("/proc")
        self.state = self.home / ".local/state/herdr-core/default"
        self.state.mkdir(parents=True)
        os.chmod(self.state, 0o700)
        start, _ = herdr_recovery._process(Path("/proc"), os.getpid(), os.getuid())
        self.root = {"pid": os.getpid(), "start": start}
        self.bindir = Path(safe.name) / "bin"
        self.bindir.mkdir(mode=0o700)
        self.owners = {}
        self.backup = str(self.home / ".claude-backup")
        os.mkdir(self.backup, 0o700)

    def owner(self, kind="claude", account=None):
        key = (kind, account)
        if key not in self.owners:
            script = self.bindir / kind
            if not script.exists():
                script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(120)\n")
                os.chmod(script, 0o700)
            env = {"PATH": "/usr/bin:/bin"}
            if account:
                env[herdr_recovery.ACCOUNT_VARS[kind]] = account
            proc = subprocess.Popen([str(script)], env=env)
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            for _ in range(200):  # until the interpreter shows the script on its command line
                if kind in Path("/proc", str(proc.pid), "cmdline").read_bytes().decode():
                    break
                time.sleep(0.01)
            start, _ = herdr_recovery._process(Path("/proc"), proc.pid, os.getuid())
            self.owners[key] = {"pid": proc.pid, "start": start}
        return dict(self.owners[key])

    def term(self, name, records=(), keep=True, launch=None):
        """records: [(argv, owner)], one resume word each, in order. A bare argv list means a default-account owner
        of that CLI."""
        if records and isinstance(records[0], str):
            records = [(list(records), self.owner(records[0]))]
        words = {str(i): {"record": {"owner": owner, "argv": argv, "gone_since": None}}
                 for i, (argv, owner) in enumerate(records, 1)}
        return {"name": name, "keep": keep, "state": "live", "pid": os.getpid(), "argv": launch or ["claude"],
                "resume": {"root": dict(self.root), "words": words}}

    def registry(self, *terms):
        (self.state / "terminals.json").write_text(json.dumps({"terminals": {str(i): t for i, t in enumerate(terms)}}))

    def accept(self):
        validator = herdr_recovery.hook_validator(herdr_recovery.hook_bytes())
        return lambda argv: validator["accepted_record"](argv, str(self.home))

    def test_kept_terminals_pass_when_registered_and_warn_with_the_fix_otherwise(self):
        self.registry(self.term("ops-orchestrator", ["claude", "--resume", SESSION, "--model", "opus"]),
                      self.term("ops-steward", ["codex", "resume", SESSION], launch=["codex"]),
                      self.term("ops-qa"), self.term("lane", ["claude", "--resume", SESSION], keep=False),
                      self.term("ops-bad", ["claude", "--resume", SESSION, "--settings", "{}"]))
        checks = herdr_recovery.doctor_checks(self.env)
        self.assertEqual(_by_id(checks, "hc.recovery.ops-orchestrator")["status"], "pass")
        self.assertIn("resumes claude", _by_id(checks, "hc.recovery.ops-orchestrator")["detail"])
        self.assertEqual(_by_id(checks, "hc.recovery.ops-steward")["status"], "pass")
        for name in ("ops-qa", "ops-bad"):
            row = _by_id(checks, f"hc.recovery.{name}")
            self.assertEqual(row["status"], "warn")
            self.assertEqual(row["fix"], herdr_recovery.fix_line(name))
        self.assertFalse(any(c["id"] == "hc.recovery.lane" for c in checks))
        self.assertNotIn(SESSION, json.dumps(checks))
        hook = _by_id(checks, "herdr.recovery")
        self.assertEqual((hook["status"], hook["fix"]), ("warn", "steer init --herdr-recovery"))
        herdr_recovery.install(self.env)
        self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")["status"], "pass")

    def test_stale_owner_dead_root_or_unprivate_registry_is_not_registered(self):
        stale = self.term("a", ["claude", "--resume", SESSION])
        stale["resume"]["words"]["1"]["record"]["owner"]["start"] += 1
        root = self.term("b", ["claude", "--resume", SESSION])
        root["resume"]["root"]["start"] += 1
        gone = self.term("c", ["claude", "--resume", SESSION])
        gone["resume"]["words"]["1"]["record"]["gone_since"] = 1
        self.registry(stale, root, gone)
        checks = herdr_recovery.doctor_checks(self.env)
        self.assertEqual([_by_id(checks, f"hc.recovery.{n}")["status"] for n in "abc"], ["warn"] * 3)
        os.chmod(self.state, 0o755)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery")
        self.assertEqual(row["status"], "warn")
        self.assertIn("registry", row["detail"])

    def test_the_record_must_match_the_terminals_cli_and_account(self):
        """Security HOLD (HS625, 21fc2e49): a bare Codex record passed in a backup-Claude terminal."""
        backup, home = self.backup, self.home
        launch = ["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + backup, "/opt/claude", "--model", "opus"]
        role = {"name": "x", "argv": ["claude"], "env": {"CLAUDE_CONFIG_DIR": backup}}
        prefixed = ["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + backup, "claude", "--resume", SESSION]
        bare, codex = ["claude", "--resume", SESSION], ["codex", "resume", SESSION]
        cb, cd, xd = self.owner("claude", backup), self.owner("claude"), self.owner("codex")
        cases = [
            ("prefixed, backup launch", [(prefixed, cb)], launch, None, prefixed),
            ("bare codex in a backup-claude terminal", [(codex, xd)], launch, None, None),
            ("bare codex, shell launch, backup-claude role", [(codex, xd)], ["bash"], role, None),
            ("bare claude in a backup-claude terminal", [(bare, cd)], launch, None, None),
            ("other account", [(["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + backup + "2", "claude", "--resume", SESSION],
                                cb)], launch, None, None),
            ("prefixed in a default terminal", [(prefixed, cb)], ["claude"], None, None),
            ("record says backup, owner runs default", [(prefixed, cd)], launch, None, None),
            ("prefixed after recovery, role", [(prefixed, cb)], ["bash"], role, prefixed),
            ("prefixed after recovery, no role: the owner decides", [(prefixed, cb)], ["bash"], None, prefixed),
            ("default-dir launch, bare", [(bare, cd)], ["/usr/bin/env", f"CLAUDE_CONFIG_DIR={home}/.claude", "claude"],
             None, bare),
            ("wrong record first, right one second", [(codex, xd), (prefixed, cb)], launch, None, prefixed),
        ]
        for label, records, launched, role_, expected in cases:
            with self.subTest(case=label):
                got = herdr_recovery.registered(self.term("x", records, launch=launched), self.accept(), home,
                                                os.getuid(), Path("/proc"), role_)
                self.assertEqual(got, expected)

    def test_doctor_reads_the_hc_boot_role_and_describes_the_record_that_passed(self):
        backup = self.backup
        prefixed = ["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + backup, "claude", "--resume", SESSION]
        codex = ["codex", "resume", SESSION]
        boot = self.home / ".config/herdr-core"
        boot.mkdir(parents=True)
        (boot / "boot.json").write_text(json.dumps({"roles": [
            {"name": "ops-backup", "argv": ["claude"], "env": {"CLAUDE_CONFIG_DIR": backup}}]}))
        launch = ["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + backup, "claude"]
        self.registry(self.term("ops-backup", [(codex, self.owner("codex"))], launch=["bash"]),
                      self.term("ops-two", [(codex, self.owner("codex")), (prefixed, self.owner("claude", backup))],
                                launch=launch))
        checks = herdr_recovery.doctor_checks(self.env)
        self.assertEqual(_by_id(checks, "hc.recovery.ops-backup")["status"], "warn")
        row = _by_id(checks, "hc.recovery.ops-two")
        self.assertEqual(row["status"], "pass")
        self.assertIn("resumes claude (CLAUDE_CONFIG_DIR)", row["detail"])
        self.assertNotIn(backup, json.dumps(checks))

    def test_doctor_fails_on_a_stale_clear_or_an_unusable_helper(self):
        """Security HOLD (HS625, 21fc2e49): init kept a stale SessionEnd --clear and a 0600 helper, yet doctor passed."""
        herdr_recovery.install(self.env)
        self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")["status"], "pass")
        helper = self.home / ".local/bin/hc-osc7577"
        os.chmod(helper, 0o600)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual((row["status"], row["fix"]), ("fail", "steer init --herdr-recovery"))
        self.assertIn("not-executable", row["detail"])
        herdr_recovery.install(self.env)
        self.assertEqual(helper.stat().st_mode & 0o777, 0o755)
        helper.write_bytes(helper.read_bytes() + b"# altered\n")
        self.assertIn("stale", _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")["detail"])
        herdr_recovery.install(self.env)
        settings = self.home / ".claude/settings.json"
        data = json.loads(settings.read_text())
        cmd = herdr_recovery.hook_command(self.home, "claude")
        data["hooks"]["SessionEnd"] = [{"hooks": [{"type": "command", "command": cmd + " --clear"}]}]
        settings.write_text(json.dumps(data))
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual(row["status"], "fail")
        self.assertIn("~/.claude stale-clear", row["detail"])
        herdr_recovery.install(self.env)
        self.assertNotIn("SessionEnd", json.loads(settings.read_text())["hooks"])
        self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")["status"], "pass")

    def test_doctor_never_reopens_the_hook_and_a_fifo_cannot_stall_it(self):
        """Security HOLD (HS625, 21fc2e49): doctor hashed the hook, then ran a fresh path lookup."""
        herdr_recovery.install(self.env)
        self.registry(self.term("ops-orchestrator", ["claude", "--resume", SESSION]))
        with mock.patch("runpy.run_path", side_effect=AssertionError("second lookup")):
            checks = herdr_recovery.doctor_checks(self.env)
        self.assertEqual(_by_id(checks, "hc.recovery.ops-orchestrator")["status"], "pass")
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        os.mkfifo(repo / "hc-osc7577", 0o600)
        self.env.paths.repo_dir = repo
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")  # returns, never blocks on the FIFO
        self.assertEqual(row["status"], "warn")
        self.env.paths.repo_dir = ROOT
        settings = self.home / ".claude/settings.json"
        settings.unlink()
        os.mkfifo(settings, 0o600)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual(row["status"], "fail")
        self.assertIn("~/.claude unsafe", row["detail"])

    def test_a_group_writable_home_is_a_warning_not_a_crash(self):
        os.chmod(self.home, 0o775)
        self.addCleanup(os.chmod, self.home, 0o755)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual((row["status"], row["fix"]), ("warn", "chmod go-w ~"))

    def test_phase_herdr_includes_the_recovery_rows(self):
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        self.registry(self.term("ops-orchestrator"))
        ids = [c["id"] for c in steer_setup.phase_herdr(self.env)]
        self.assertIn("herdr.recovery", ids)
        self.assertIn("hc.recovery.ops-orchestrator", ids)


class BareShellAlertTests(unittest.TestCase):
    def test_bare_shell_orchestrator_alert_carries_the_fix_line(self):
        alerts = system_status.fleet_health_alerts([
            {"owner": "ops", "name": "ops-orchestrator", "state": "idle", "app": "bash"},
            {"owner": "ops", "name": "ops-qa", "state": "idle", "app": "bash"},
        ])
        level, text = alerts[0]
        self.assertEqual(level, "crit")
        self.assertIn("orchestrator down (bare shell). Fix: " + herdr_recovery.fix_line("ops-orchestrator"), text)
        self.assertTrue(any(t.endswith("1 role at bare shell") for _, t in alerts[1:]))


if __name__ == "__main__":
    unittest.main()
