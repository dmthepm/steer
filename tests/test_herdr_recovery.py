#!/usr/bin/env python3
"""`steer init --herdr-recovery`, `steer doctor --phase herdr` recovery rows, and the bare-shell alert's fix line."""

from __future__ import annotations

import hashlib
import json
import os
import pty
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
CODEX = shutil.which("codex")  # the installed CLI doctor asks; Codex-positive tests need it


def codex_hook_hash(handler):
    """The trust hash Codex 0.173 records for a SessionStart command handler (hooks/src/engine/discovery.rs
    hook_hash over config/src/fingerprint.rs version_for_toml): a fixture, so a scratch account's hook is trusted."""
    return "sha256:" + hashlib.sha256(json.dumps({"event_name": "session_start", "hooks": [
        {"type": "command", "command": handler["command"], "timeout": handler.get("timeout", 600), "async": False}]},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()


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


AGENT_SCRIPT = """import os, subprocess, sys, time
mode = sys.argv[1] if len(sys.argv) > 1 else "sleep"
if mode.startswith("child:"):
    _, exe, background = mode.split(":")
    subprocess.Popen([exe, sys.argv[0]], process_group=0 if background == "1" else None)
time.sleep(120)
"""


class DoctorTests(_Umask022, SetupTestBase):
    """Record owners are real terminal roots: forked onto their own pty (session leader, foreground group) and exec'd
    as a copy of the Python binary named like the program (claude, codex, node, bash), so /proc/<pid>/exe names it,
    each with its own account variable. The home sits under the real home, so account dirs have safe ancestors."""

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
        self.bindir = Path(safe.name) / "bin"
        self.bindir.mkdir(mode=0o700)
        self.script = self.bindir / "agent.py"
        self.script.write_text(AGENT_SCRIPT)
        # A node launcher's script: Claude Code's npm entry file, and look-alikes outside node_modules.
        self.entry = self.bindir / "node_modules/@anthropic-ai/claude-code/cli.js"
        self.entry.parent.mkdir(parents=True, mode=0o700)
        self.entry.write_text(AGENT_SCRIPT)
        for name in ("cli.js", "codex.js", "server.js"):
            (self.bindir / name).write_text(AGENT_SCRIPT)
        self.owners = {}
        self.work = self.home / "work"  # resume folder: its own project root
        self.work.mkdir()
        self.backup = str(self.home / ".claude-backup")
        os.mkdir(self.backup, 0o700)
        managed = Path(safe.name) / "managed"
        managed.mkdir(mode=0o700)
        patcher = mock.patch.object(herdr_recovery, "MANAGED_DIR", managed)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(herdr_recovery, "CODEX_CLI", CODEX)  # the installed codex answers hooks/list
        patcher.start()
        self.addCleanup(patcher.stop)

    def need_codex(self):
        if not CODEX:
            self.skipTest("no installed codex to ask hooks/list")

    def program(self, name):
        exe = self.bindir / name
        if not exe.exists():
            shutil.copy(os.path.realpath(sys.executable), exe)
            os.chmod(exe, 0o700)
        return str(exe)

    def owner(self, kind="claude", account=None, mode="sleep", extra=(), operand=None, options=()):
        """A live terminal root running `kind` (with its account variable): {"pid", "start"}. options go before the
        script, as a launcher's own options would."""
        key = (kind, account, mode, tuple(extra), operand, tuple(options))
        if key in self.owners:
            return dict(self.owners[key])
        exe = self.program(kind)
        if mode.startswith("child:"):
            _, child, background = mode.split(":")
            mode = f"child:{self.program(child)}:{background}"
        env = {"PATH": "/usr/bin:/bin"}
        if account:
            env["CLAUDE_CONFIG_DIR" if kind in ("claude", "node") else "CODEX_HOME"] = account
        argv = [exe, *options, str(operand or self.script), mode, *extra]
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.execve(exe, argv, env)
            finally:
                os._exit(127)

        def stop():
            for child in herdr_recovery._children(Path("/proc"), pid):
                try:
                    os.kill(child, 9)
                except OSError:
                    pass
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            os.close(fd)

        self.addCleanup(stop)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                ready = os.readlink(f"/proc/{pid}/exe") == exe and len(Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")) > 2
                if ready and mode.startswith("child:"):
                    kids = herdr_recovery._children(Path("/proc"), pid)
                    ready = bool(kids) and os.readlink(f"/proc/{kids[0]}/exe") == mode.split(":")[1]
            except OSError:
                ready = False
            if ready:
                break
            time.sleep(0.02)
        start, _ = herdr_recovery._process(Path("/proc"), pid, os.getuid())
        self.owners[key] = {"pid": pid, "start": start}
        return dict(self.owners[key])

    def term(self, name, records=(), keep=True, launch=None, root=None):
        """records: [(argv, owner)], one resume word each, in order. A bare argv list means a default-account owner
        of that CLI. The terminal root is the last owner unless given (a real terminal's root is its agent)."""
        if records and isinstance(records[0], str):
            records = [(list(records), self.owner(records[0]))]
        cwd = str(self.work)  # core's shape: offsets in order, no ancestors, reported in the terminal folder
        words = {str(i): {"offset": i, "record": {"owner": owner, "argv": argv, "gone_since": None, "ancestors": [],
                                                  "reported_cwd": cwd, "owner_cwd": cwd}}
                 for i, (argv, owner) in enumerate(records, 1)}
        root = root or (records[-1][1] if records else self.owner("bash"))
        return {"name": name, "keep": keep, "state": "live", "pid": root["pid"], "argv": launch or ["claude"],
                "cwd": cwd, "resume": {"root": dict(root), "words": words}}

    def trust(self, folder, claude=(), codex=()):
        """Trust a folder the way each CLI records it: Claude's .claude.json hasTrustDialogAccepted for that account,
        and for Codex the project trust plus the installed hook trusted under the hash Codex computes."""
        for config in claude:
            config = Path(config)
            state = self.home / ".claude.json" if config == self.home / ".claude" else config / ".claude.json"
            data = json.loads(state.read_text()) if state.exists() else {}
            data.setdefault("projects", {})[str(folder)] = {"hasTrustDialogAccepted": True}
            state.write_text(json.dumps(data))
        for config in codex:
            config = Path(config)
            hooks = json.loads((config / "hooks.json").read_text())
            lines = [f"[projects.{json.dumps(str(folder))}]", 'trust_level = "trusted"']
            for g, group in enumerate(hooks["hooks"]["SessionStart"]):
                for h, handler in enumerate(group["hooks"]):
                    key = json.dumps(f"{config / 'hooks.json'}:session_start:{g}:{h}")
                    lines += [f"[hooks.state.{key}]", f'trusted_hash = "{codex_hook_hash(handler)}"']
            (config / "config.toml").write_text("\n".join(lines) + "\n")

    def ready(self):
        """steer init --herdr-recovery, with the work folder trusted by Claude and Codex."""
        herdr_recovery.install(self.env)
        self.trust(self.work, claude=[self.home / ".claude"], codex=[self.home / ".codex"])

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
        # Nothing installed or trusted yet: every kept terminal is unverified with the one fix line.
        for name in ("ops-orchestrator", "ops-steward", "ops-qa", "ops-bad"):
            row = _by_id(checks, f"hc.recovery.{name}")
            self.assertEqual(row["status"], "warn")
            self.assertTrue(row["detail"].startswith("unverified: "), row["detail"])
            self.assertEqual(row["fix"], herdr_recovery.fix_line(name))
        self.assertFalse(any(c["id"] == "hc.recovery.lane" for c in checks))
        self.assertNotIn(SESSION, json.dumps(checks))
        hook = _by_id(checks, "herdr.recovery")
        self.assertEqual((hook["status"], hook["fix"]), ("warn", "steer init --herdr-recovery"))
        self.ready()
        checks = herdr_recovery.doctor_checks(self.env)
        self.assertEqual(_by_id(checks, "herdr.recovery")["status"], "pass")
        row = _by_id(checks, "hc.recovery.ops-orchestrator")
        self.assertEqual(row["status"], "pass")
        self.assertIn("resumes claude; hook in user ~/.claude/settings.json", row["detail"])
        self.assertIn("resumes codex; hook in user ~/.codex/hooks.json", _by_id(checks, "hc.recovery.ops-steward")["detail"])
        self.assertEqual(_by_id(checks, "hc.recovery.ops-bad")["detail"],
                         "unverified: the record core would resume is not one hc-osc7577 emits")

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
        self.ready()
        self.trust(self.work, claude=[backup])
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
        self.ready()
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

    def test_the_live_program_comes_from_the_executable_in_the_foreground(self):
        """Security HOLD (HS625, 327dfcfc): a shell with no Codex child passed because an argument said 'codex'."""
        codex = ["codex", "resume", SESSION]
        prefixed = ["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + self.backup, "claude", "--resume", SESSION]
        cases = [
            ("a shell whose argument says 'codex', no Codex child",
             [(codex, self.owner("bash", extra=("codex",)))], ["bash"], None),
            ("the same, launched as codex", [(codex, self.owner("bash", extra=("codex",)))], ["codex"], None),
            ("a shell with a live Codex child in its foreground", [(codex, self.owner("bash", mode="child:codex:0"))],
             ["bash"], codex),
            ("a shell whose Codex child left the foreground group", [(codex, self.owner("bash", mode="child:codex:1"))],
             ["bash"], None),
            ("a node launcher running Claude Code's npm entry",
             [(prefixed, self.owner("node", self.backup, operand=self.entry))],
             ["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + self.backup, "node", str(self.entry)], prefixed),
            ("a node launcher whose operand is something else", [(prefixed, self.owner("node", self.backup))],
             ["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + self.backup, "claude"], None),
            ("a node launcher running a cli.js outside the npm package",
             [(prefixed, self.owner("node", self.backup, operand=self.bindir / "cli.js"))],
             ["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + self.backup, "claude"], None),
        ]
        for label, records, launch, expected in cases:
            with self.subTest(case=label):
                got = herdr_recovery.registered(self.term("x", records, launch=launch), self.accept(), self.home,
                                                os.getuid(), Path("/proc"))
                self.assertEqual(got, expected)
        # Security HOLD r3 (HS625, f83d553e): a Node service whose preload is named codex runs server.js, not Codex.
        # The fake node is Python: -X takes an operand the way node's -r/--require does.
        preloaded = self.owner("node", options=("-X", "codex.js"), operand=self.bindir / "server.js")
        self.assertIsNone(herdr_recovery.exe_program(Path("/proc"), preloaded["pid"]))
        self.assertIsNone(herdr_recovery.registered(self.term("x", [(codex, preloaded)], launch=["codex"]), self.accept(),
                                                    self.home, os.getuid(), Path("/proc")))
        named = self.owner("node", operand=self.bindir / "codex.js")  # a script merely named codex.js
        self.assertIsNone(herdr_recovery.exe_program(Path("/proc"), named["pid"]))
        entry = "/usr/lib/node_modules/@openai/codex/bin/codex.js"
        for words, kind in [(["node", "-r", "/x/codex.js", "server.js"], None), (["node", "--require=codex", "server.js"], None),
                            (["node", "--import", entry, "server.js"], None), (["node", "-e", "require('codex')"], None),
                            (["node", "codex.js"], None), (["node", "codex"], None), (["bun", "cli.js"], None),
                            (["node", entry, "resume"], "codex"),
                            (["bun", "/x/node_modules/@anthropic-ai/claude-code/cli.js"], "claude"),
                            (["/usr/bin/claude", "--resume"], "claude"), (["codex"], "codex"), (["agy"], "agy")]:
            with self.subTest(launch=words):
                self.assertEqual(herdr_recovery.program_of(words), kind)
        outsider = self.term("x", [(codex, self.owner("codex"))], launch=["codex"],
                             root=self.owner("bash", mode="child:codex:0"))
        self.assertIsNone(herdr_recovery.registered(outsider, self.accept(), self.home, os.getuid(), Path("/proc")))

    def test_a_role_env_account_is_kept_when_the_launch_names_only_the_cli(self):
        """Security HOLD (HS625, 327dfcfc): the role's separate env account was read as the default account."""
        role = {"name": "x", "argv": ["claude"], "env": {"CLAUDE_CONFIG_DIR": self.backup}}
        prefixed = ["/usr/bin/env", "CLAUDE_CONFIG_DIR=" + self.backup, "claude", "--resume", SESSION]
        self.assertEqual(herdr_recovery.expected_identity({"argv": ["claude"]}, role, self.home),
                         (("claude", self.backup), "launch"))
        got = herdr_recovery.registered(self.term("x", [(prefixed, self.owner("claude", self.backup))], launch=["claude"]),
                                        self.accept(), self.home, os.getuid(), Path("/proc"), role)
        self.assertEqual(got, prefixed)
        bare = self.term("x", ["claude", "--resume", SESSION], launch=["claude"])
        self.assertIsNone(herdr_recovery.registered(bare, self.accept(), self.home, os.getuid(), Path("/proc"), role))

    def test_disabled_hooks_are_not_ready_and_init_leaves_the_setting(self):
        """Security HOLD (HS625, 327dfcfc): a profile with disableAllHooks=true passed doctor."""
        self.ready()
        settings = self.home / ".claude/settings.json"
        data = json.loads(settings.read_text())
        data["disableAllHooks"] = True
        settings.write_text(json.dumps(data))
        steps = herdr_recovery.install(self.env)
        self.assertTrue(any(s["action"] == "hooks disabled" and "disableAllHooks in user ~/.claude/settings.json" in s["detail"]
                            for s in steps))
        self.assertIs(json.loads(settings.read_text())["disableAllHooks"], True)  # never changed by init
        self.registry(self.term("ops-orchestrator", ["claude", "--resume", SESSION]))
        checks = herdr_recovery.doctor_checks(self.env)
        hook = _by_id(checks, "herdr.recovery")
        self.assertEqual(hook["status"], "fail")
        self.assertIn("~/.claude: disableAllHooks in user ~/.claude/settings.json", hook["detail"])
        row = _by_id(checks, "hc.recovery.ops-orchestrator")
        self.assertEqual((row["status"], row["detail"], row["fix"]),
                         ("warn", "unverified: disableAllHooks in user ~/.claude/settings.json",
                          herdr_recovery.fix_line("ops-orchestrator")))
        project = self.work / ".claude"
        project.mkdir()
        (project / "settings.json").write_text(json.dumps({"disableAllHooks": False}))  # project outranks user
        self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-orchestrator")["status"], "pass")
        (project / "settings.local.json").write_text(json.dumps({"disableAllHooks": True}))  # local outranks project
        self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-orchestrator")["status"], "warn")

    def why(self, fn, *args):
        try:
            return fn(*args)
        except herdr_recovery.Unverified as exc:
            return "unverified: " + str(exc)

    def test_managed_settings_decide_first(self):
        self.ready()
        managed, config = herdr_recovery.MANAGED_DIR, self.home / ".claude"
        (managed / "managed-settings.d").mkdir()
        hooked = json.loads((config / "settings.json").read_text())
        command = herdr_recovery.hook_command(self.home, "claude")

        def ready():
            return self.why(herdr_recovery.claude_ready, self.home, None, str(self.work), ["claude", "--resume", SESSION],
                            command)

        (config / "settings.json").write_text(json.dumps(dict(hooked, disableAllHooks=True)))
        (managed / "managed-settings.json").write_text(json.dumps({"disableAllHooks": False}))
        self.assertEqual(ready(), "user ~/.claude/settings.json")
        (managed / "managed-settings.d/10.json").write_text(json.dumps({"disableAllHooks": True}))
        self.assertEqual(ready(), "unverified: disableAllHooks in managed managed-settings.d/10.json")
        (managed / "managed-settings.d/10.json").write_text(json.dumps({"allowManagedHooksOnly": True}))
        self.assertEqual(ready(), "unverified: allowManagedHooksOnly in managed managed-settings.d/10.json")
        (managed / "managed-settings.d/10.json").unlink()
        os.mkfifo(managed / "managed-settings.d/10.json", 0o600)  # never blocks; unverifiable
        self.assertEqual(ready(), "unverified: managed managed-settings.d/10.json unreadable")

    def test_the_hook_must_be_in_a_layer_the_next_launch_loads(self):
        """Security HOLD r3 (HS625, f83d553e): doctor passed a record launched with --setting-sources project while the
        hook was only in user settings, which that launch never loads."""
        self.ready()
        bare = ["claude", "--resume", SESSION]
        self.registry(self.term("ops-all", bare), self.term("ops-proj", bare + ["--setting-sources", "project"]),
                      self.term("ops-odd", bare + ["--setting-sources", "project,bogus"]))
        checks = herdr_recovery.doctor_checks(self.env)
        self.assertIn("hook in user ~/.claude/settings.json", _by_id(checks, "hc.recovery.ops-all")["detail"])
        row = _by_id(checks, "hc.recovery.ops-proj")
        self.assertEqual((row["status"], row["detail"], row["fix"]), (
            "warn", "unverified: no settings layer this launch loads runs the hook (it is only in user "
            "~/.claude/settings.json, which this launch leaves out)", herdr_recovery.fix_line("ops-proj")))
        self.assertEqual(_by_id(checks, "hc.recovery.ops-odd")["detail"], "unverified: its settings flags cannot be read")
        # The reverse: a project-only hook counts for a launch loading the project, never for a user-only launch.
        user = self.home / ".claude/settings.json"
        hook = json.loads(user.read_text())
        project = self.work / ".claude"
        project.mkdir()
        (project / "settings.json").write_text(json.dumps(hook))
        user.write_text("{}")
        self.registry(self.term("ops-proj", bare + ["--setting-sources", "project"]),
                      self.term("ops-user", bare + ["--setting-sources", "user"]))
        checks = herdr_recovery.doctor_checks(self.env)
        self.assertIn("hook in project .claude/settings.json", _by_id(checks, "hc.recovery.ops-proj")["detail"])
        self.assertTrue(_by_id(checks, "hc.recovery.ops-user")["detail"].startswith(
            "unverified: no settings layer this launch loads runs the hook"))
        clear = dict(hook)
        clear["hooks"] = dict(hook["hooks"], SessionEnd=[{"hooks": [{"type": "command", "command": herdr_recovery.hook_command(
            self.home, "claude") + " --clear"}]}])
        (project / "settings.json").write_text(json.dumps(clear))
        self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-proj")["detail"],
                         "unverified: a SessionEnd --clear in project .claude/settings.json wipes the record at shutdown")
        for flags in [("--setting-sources", ""), ("--setting-sources", "user", "--setting-sources", "project"),
                      ("--setting-sources=user",), ("--settings", "/x.json"), ("--bare",), ("--safe-mode",)]:
            with self.subTest(flags=flags):
                self.assertIsNone(herdr_recovery.setting_sources(bare + list(flags)))

    def test_codex_readiness_is_the_installed_codex_answer(self):
        """Security HOLD r6 (HS625, 3b92267c): doctor re-implemented Codex's parser and passed files Codex drops. Now
        the installed codex itself, asked hooks/list with the record's config flags, decides."""
        self.need_codex()
        self.ready()
        codex = self.home / ".codex"
        trusted = (codex / "config.toml").read_text()
        base = ["codex", "resume", SESSION]
        missing = "unverified: codex hooks/list does not list the hook as trusted and enabled from user ~/.codex/hooks.json"

        def doctor(*flags):
            self.registry(self.term("ops-steward", base + list(flags), launch=["codex"]))
            return _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-steward")

        self.assertIn("hook in user ~/.codex/hooks.json", doctor()["detail"])
        self.assertEqual(doctor("--config", "model_reasoning_effort=low")["status"], "pass")
        row = doctor("--disable", "hooks")
        self.assertEqual((row["detail"], row["fix"]), (missing, herdr_recovery.fix_line("ops-steward")))
        self.assertEqual(doctor("--disable", "hooks", "--enable", "hooks")["detail"], missing)  # codex: off stays off
        hooks_json = (codex / "hooks.json").read_text()
        data = json.loads(hooks_json)
        (codex / "hooks.json").write_text(json.dumps({"hooks": dict(data["hooks"], Bogus=[])}))
        self.assertEqual(doctor()["status"], "pass")  # codex ignores an unknown event: it decides
        (codex / "hooks.json").write_text(json.dumps(dict(data, x=1)))
        self.assertEqual(doctor()["detail"], "unverified: codex hooks/list reported errors or warnings for the resume folder")
        (codex / "hooks.json").write_text(hooks_json)
        profile = "unverified: the launch selects a Codex profile, which hooks/list cannot be asked about"
        cases = [
            ((), "config.toml", trusted + "[features]\nhooks = false\n", missing),
            (("--enable", "hooks"), "config.toml", trusted + "[features]\nhooks = false\n", None),
            (("-p", "work"), "work.config.toml", "", profile),
            ((), "../work/.codex/config.toml", "[features]\nhooks = false\n", missing),
            ((), "config.toml", "not toml [", "unverified: user ~/.codex/config.toml unreadable"),
        ]
        for flags, rel, body, why in cases:
            with self.subTest(flags=flags, rel=rel, body=body):
                path = codex / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                before = path.read_text() if path.exists() else None
                path.write_text(body)
                try:
                    row = doctor(*flags)
                    self.assertEqual(row["detail"] if why else row["status"], why or "pass")
                finally:
                    path.write_text(before) if before is not None else path.unlink()
        command = herdr_recovery.hook_command(self.home, "codex")
        for flags, why in ((("--profile=work",), profile), (("--enable",), "unverified: the launch flag --enable has no value"),
                           (("--config=features.hooks=true",), "unverified: a launch flag in --flag=value form cannot be read")):
            self.assertEqual(self.why(herdr_recovery.codex_ready, self.home, None, str(self.work), base + list(flags),
                                      command), why)  # hc-osc7577 never emits these; codex_ready still refuses them

    def test_codex_readiness_fails_closed_on_every_other_hooks_list_answer(self):
        """Only an answer listing this hook, trusted, enabled, unconditional, from the account's hooks.json, with no
        errors or warnings, passes; a missing CLI, an exit, a hang, garbage or any other answer is unverified."""
        self.ready()
        codex, cwd = self.home / ".codex", str(self.work)
        command = herdr_recovery.hook_command(self.home, "codex")
        stub = self.home / "codex-stub"
        stub.write_text("#!" + sys.executable + '''
import json, os, sys, time
home = os.environ["CODEX_HOME"]
open(os.path.join(home, "stub-argv.json"), "w").write(json.dumps(sys.argv[1:]))
plan = json.load(open(os.path.join(home, "stub.json")))
if plan["mode"] == "exit":
    sys.exit(1)
if plan["mode"] == "hang":
    time.sleep(30)
for line in sys.stdin:
    message = json.loads(line)
    if message.get("id") == 1:
        print(json.dumps({"id": 1, "result": {}}), flush=True)
    elif message.get("id") == 2:
        print(plan["raw"] if "raw" in plan else json.dumps(dict(plan["reply"], id=2)), flush=True)
''')
        stub.chmod(0o700)
        good = {"eventName": "sessionStart", "handlerType": "command", "command": command, "matcher": None,
                "enabled": True, "trustStatus": "trusted", "source": "user", "sourcePath": str(codex / "hooks.json"),
                "key": "k", "timeoutSec": 5}
        other = dict(good, command="/bin/true", key="other")

        def answer(hooks=(good,), errors=(), warnings=(), at=cwd):
            return {"mode": "answer", "reply": {"result": {"data": [
                {"cwd": at, "hooks": list(hooks), "errors": list(errors), "warnings": list(warnings)}]}}}

        def ready(plan, *flags, program=str(stub)):
            (codex / "stub.json").write_text(json.dumps(plan))
            with mock.patch.object(herdr_recovery, "CODEX_CLI", program), mock.patch.object(herdr_recovery, "CODEX_TIMEOUT", 1):
                return self.why(herdr_recovery.codex_ready, self.home, None, cwd, ["codex", "resume", SESSION, *flags],
                                command)

        self.assertEqual(ready(answer(hooks=(other, good))), "user ~/.codex/hooks.json")
        ready(answer(), "-m", "x", "--config", "model_reasoning_effort=low", "--enable", "hooks", "--no-daemon")
        self.assertEqual(json.loads((codex / "stub-argv.json").read_text()),
                         ["app-server", "--config", "model_reasoning_effort=low", "--enable", "hooks"])
        listed = "unverified: codex hooks/list does not list the hook as trusted and enabled from user ~/.codex/hooks.json"
        reported = "unverified: codex hooks/list reported errors or warnings for the resume folder"
        no_entry = "unverified: codex hooks/list returned an error or no entry for the resume folder"
        cases = [
            ("an exit without an answer", {"mode": "exit"}, "unverified: codex exited without answering hooks/list"),
            ("a hang", {"mode": "hang"}, "unverified: codex hooks/list did not answer in time"),
            ("garbage", {"mode": "answer", "raw": "not json"}, "unverified: codex hooks/list could not be read"),
            ("a duplicate key in the answer", {"mode": "answer", "raw": '{"id": 2, "id": 2, "result": {}}'},
             "unverified: codex hooks/list could not be read"),
            ("an error answer", {"mode": "answer", "reply": {"error": {"code": -1, "message": "x"}}}, no_entry),
            ("an entry for another folder", answer(at=str(self.home)), no_entry),
            ("a warning", answer(warnings=["failed to parse hooks config"]), reported),
            ("an error", answer(errors=[{"path": "x", "message": "y"}]), reported),
            ("zero hooks", answer(hooks=()), listed),
            ("another hook only", answer(hooks=(other,)), listed),
            ("untrusted", answer(hooks=(dict(good, trustStatus="untrusted"),)), listed),
            ("modified", answer(hooks=(dict(good, trustStatus="modified"),)), listed),
            ("disabled", answer(hooks=(dict(good, enabled=False),)), listed),
            ("a matcher", answer(hooks=(dict(good, matcher="startup"),)), listed),
            ("from a project", answer(hooks=(dict(good, source="project"),)), listed),
            ("from another file", answer(hooks=(dict(good, sourcePath=str(self.home / "hooks.json")),)), listed),
            ("another handler type", answer(hooks=(dict(good, handlerType="prompt"),)), listed),
            ("a SessionEnd --clear", answer(hooks=(good, dict(good, eventName="sessionEnd", command=command + " --clear"))),
             "unverified: a SessionEnd --clear in user ~/.codex/hooks.json wipes the record at shutdown"),
        ]
        for label, plan, expected in cases:
            with self.subTest(answer=label):
                self.assertEqual(ready(plan), expected)
        with mock.patch.dict(os.environ, {"PATH": str(self.home / "empty")}):
            self.assertEqual(ready(answer(), program=None), "unverified: no installed codex to ask for its hooks")

    def test_ready_only_in_the_folder_and_record_core_resumes(self):
        """Security HOLD r4 (HS625, 4bc70bdc): the project hook was in the terminal folder, but core resumes in the
        record's reported folder, which had none; doctor passed."""
        self.ready()
        bare = ["claude", "--resume", SESSION]
        user = self.home / ".claude/settings.json"
        hook = json.loads(user.read_text())
        user.write_text("{}")
        (self.work / ".claude").mkdir()
        (self.work / ".claude/settings.json").write_text(json.dumps(hook))
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        self.trust(elsewhere, claude=[self.home / ".claude"])
        owner = self.owner("claude")

        def judge(term):
            argv, layer, why = herdr_recovery.verdict(term, self.accept(), self.home, os.getuid(), Path("/proc"))
            self.registry(term)
            row = _by_id(herdr_recovery.doctor_checks(self.env), f"hc.recovery.{term['name']}")
            self.assertEqual(row["status"], "pass" if argv else "warn")
            return layer or "unverified: " + why

        term = self.term("ops-a", [(bare, owner)])
        self.assertEqual(judge(term), "project .claude/settings.json")
        record = term["resume"]["words"]["1"]["record"]
        record["reported_cwd"] = str(elsewhere)  # Security's case: core resumes there
        self.assertEqual(judge(term), "unverified: no settings layer this launch loads runs the hook")
        record["reported_cwd"] = str(self.home / "gone")
        self.assertEqual(judge(term), "unverified: the record's reported folder is missing, so core will not resume it")
        record["reported_cwd"] = None
        self.assertEqual(judge(term), "unverified: the record has no plain absolute reported folder, so core would "
                                      "resume in another one")
        (self.work / "sub").mkdir()
        (self.work / ".git").mkdir()
        record["reported_cwd"] = str(self.work / "sub")
        self.assertEqual(judge(term), "unverified: the resume folder is inside a project rooted above it")
        (self.work / ".git").rmdir()
        # Core's choice, never a substitute: the highest offset among outermost records.
        later = self.term("ops-a", [(bare, owner), (["bash"], owner)])
        self.assertEqual(judge(later), "unverified: the record core would resume is not one hc-osc7577 emits")
        inner = self.term("ops-a", [(bare, owner), (["bash"], owner)])
        inner["resume"]["words"]["2"]["record"]["ancestors"] = [dict(owner)]  # inside the first: not chosen
        self.assertEqual(judge(inner), "project .claude/settings.json")
        tie = self.term("ops-a", [(bare, owner), (bare, owner)])
        tie["resume"]["words"]["2"]["offset"] = 1
        self.assertEqual(judge(tie), "unverified: two resume records tie for the one core would resume")

    def test_a_codex_project_layer_counts_only_when_codex_trusts_the_folder(self):
        """Security HOLD r4 (HS625, 4bc70bdc): an untrusted project's features.hooks=true overrode the account's false,
        though Codex 0.173 ignores an untrusted project's config."""
        self.need_codex()
        self.ready()
        codex = self.home / ".codex"
        trusted = (codex / "config.toml").read_text()
        (codex / "config.toml").write_text(trusted + "[features]\nhooks = false\n")
        (self.work / ".codex").mkdir()
        (self.work / ".codex/config.toml").write_text("[features]\nhooks = true\n")
        self.registry(self.term("ops-steward", ["codex", "resume", SESSION], launch=["codex"]))
        row = _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-steward")
        self.assertEqual(row["status"], "pass")  # trusted: Codex loads the project, whose true wins
        untrusted = trusted.replace('trust_level = "trusted"', 'trust_level = "untrusted"')
        (codex / "config.toml").write_text(untrusted + "[features]\nhooks = false\n")
        row = _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-steward")
        self.assertEqual((row["status"], row["detail"]), ("warn", "unverified: Codex has not trusted the resume folder"))
        (codex / "config.toml").write_text(untrusted)  # untrusted, with nothing to override: still never a pass
        self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-steward")["status"], "warn")

    def test_every_unrecognised_shape_is_unverified(self):
        """The stance: a pass only in the narrow provable case; any shape doctor does not model warns unverified with
        the fix line."""
        self.need_codex()
        self.ready()
        claude_term = self.term("ops-a", ["claude", "--resume", SESSION])
        codex_term = self.term("ops-b", ["codex", "resume", SESSION], launch=["codex"])
        codex_dir, settings = self.home / ".codex", self.home / ".claude/settings.json"
        hooked = json.loads(settings.read_text())
        codex_config = (codex_dir / "config.toml").read_text()
        codex_hooks = json.loads((codex_dir / "hooks.json").read_text())
        handler = codex_hooks["hooks"]["SessionStart"][0]["hooks"][0]
        (self.work / ".codex").mkdir()

        def word(t):
            return t["resume"]["words"]["1"]

        def duplicate(data):
            """The trusted SessionStart last, after an empty duplicate key: Python would keep the last value."""
            return '{"hooks": {"SessionStart": [], "SessionStart": %s}}' % json.dumps(data["hooks"]["SessionStart"])

        def sibling(data, field):
            """The valid file plus a sibling Stop handler carrying one raw field."""
            start = json.dumps(data["hooks"]["SessionStart"])
            return ('{"hooks": {"SessionStart": %s, "Stop": [{"hooks": [{"type": "command", "command": "x", %s}]}]}}'
                    % (start, field)).replace('"command": "x", "command"', '"command"')

        def edit(fn):
            def change(t):
                fn(t)
            return change

        def files(path, body):
            def change(_):
                before = path.read_bytes() if path.exists() else None
                path.write_text(body)
                return lambda: path.write_bytes(before) if before is not None else path.unlink()
            return change

        def start(group):
            return json.dumps({"hooks": {"SessionStart": [group]}})

        shapes = {"ops-a": [
            ("offset missing", edit(lambda t: word(t).pop("offset"))),
            ("offset a string", edit(lambda t: word(t).update(offset="1"))),
            ("offset a bool", edit(lambda t: word(t).update(offset=True))),
            ("ancestors missing", edit(lambda t: word(t)["record"].pop("ancestors"))),
            ("ancestors not a list", edit(lambda t: word(t)["record"].update(ancestors={}))),
            ("an ancestor without start", edit(lambda t: word(t)["record"].update(ancestors=[{"pid": 1}]))),
            ("words a list", edit(lambda t: t["resume"].update(words=[]))),
            ("a word not an object", edit(lambda t: t["resume"]["words"].update({"2": "x"}))),
            ("record a list", edit(lambda t: word(t).update(record=[]))),
            ("root missing", edit(lambda t: t["resume"].pop("root"))),
            ("owner without start", edit(lambda t: word(t)["record"].update(owner={"pid": 1}))),
            ("gone_since set", edit(lambda t: word(t)["record"].update(gone_since=1))),
            ("reported folder relative", edit(lambda t: word(t)["record"].update(reported_cwd="work"))),
            ("reported folder not normal", edit(lambda t: word(t)["record"].update(
                reported_cwd=str(self.work) + "/../work"))),
            ("reported folder a number", edit(lambda t: word(t)["record"].update(reported_cwd=7))),
            ("disableAllHooks a string", files(settings, json.dumps(dict(hooked, disableAllHooks="false")))),
            ("disableAllHooks zero", files(settings, json.dumps(dict(hooked, disableAllHooks=0)))),
            ("allowManagedHooksOnly in the account", files(settings, json.dumps(dict(hooked, allowManagedHooksOnly=True)))),
            ("hooks a list", files(settings, json.dumps({"hooks": []}))),
            ("SessionStart an object", files(settings, json.dumps({"hooks": {"SessionStart": {}}}))),
            ("settings a list", files(settings, "[]")),
            ("settings not JSON", files(settings, "{")),
            ("trust a string", files(self.home / ".claude.json", json.dumps(
                {"projects": {str(self.work): {"hasTrustDialogAccepted": "true"}}}))),
            ("trust for another folder", files(self.home / ".claude.json", json.dumps(
                {"projects": {str(self.home): {"hasTrustDialogAccepted": True}}}))),
            ("trust file not JSON", files(self.home / ".claude.json", "{")),
            ("managed settings not JSON", files(herdr_recovery.MANAGED_DIR / "managed-settings.json", "{")),
            ("a sibling Stop that is a number", files(settings, json.dumps({"hooks": dict(hooked["hooks"], Stop=123)}))),
            ("a sibling event Claude does not define", files(settings, json.dumps({"hooks": dict(hooked["hooks"], Bogus=[])}))),
            ("a sibling handler of another type", files(settings, json.dumps({"hooks": dict(
                hooked["hooks"], Stop=[{"hooks": [{"type": "http", "url": "x"}]}])}))),
            ("a sibling handler with a string timeout", files(settings, json.dumps({"hooks": dict(
                hooked["hooks"], Stop=[{"hooks": [{"type": "command", "command": "x", "timeout": "5"}]}])}))),
            # Security HOLD r6 (HS625, 3b92267c): strict decoding, as the CLI parses.
            ("a duplicate SessionStart key", files(settings, duplicate(hooked))),
            ("a sibling timeout of 2**64", files(settings, sibling(hooked, '"timeout": 18446744073709551616'))),
            ("a sibling timeout above 2**31-1", files(settings, sibling(hooked, '"timeout": 2147483648'))),
            ("a lone surrogate in a sibling command", files(settings, sibling(hooked, '"command": "x\\ud800"'))),
            ("a NaN timeout", files(settings, sibling(hooked, '"timeout": NaN'))),
        ], "ops-b": [
            ("features.hooks a string", files(codex_dir / "config.toml", codex_config + '[features]\nhooks = "true"\n')),
            ("features a string", files(codex_dir / "config.toml", 'features = "x"\n' + codex_config)),
            ("hook trust missing", files(codex_dir / "config.toml", codex_config.split("[hooks.state")[0])),
            ("hook trust for another hash", files(codex_dir / "config.toml", codex_config.replace("sha256:", "sha256:0"))),
            ("hook disabled in its state", files(codex_dir / "config.toml", codex_config + "enabled = false\n")),
            ("folder untrusted", files(codex_dir / "config.toml", codex_config.replace('"trusted"', '"untrusted"'))),
            ("inline hooks in the account", files(codex_dir / "config.toml", codex_config + "[[hooks.SessionStart]]\n")),
            ("handler with an extra key", files(codex_dir / "hooks.json", start({"hooks": [dict(handler, statusMessage="x")]}))),
            ("group with a matcher", files(codex_dir / "hooks.json", start({"matcher": "*", "hooks": [handler]}))),
            ("handler without a timeout", files(codex_dir / "hooks.json", start(
                {"hooks": [{"type": "command", "command": handler["command"]}]}))),
            ("project config not TOML", files(self.work / ".codex/config.toml", "x [")),
            # Security HOLD r5 (HS625, ee4523dd): Codex drops the whole hooks.json for one malformed sibling.
            ("a sibling Stop that is a number", files(codex_dir / "hooks.json", json.dumps(
                {"hooks": dict(codex_hooks["hooks"], Stop=123)}))),
            ("a top-level key besides hooks", files(codex_dir / "hooks.json", json.dumps(dict(codex_hooks, x=1)))),
            ("a sibling group with a numeric matcher", files(codex_dir / "hooks.json", json.dumps({"hooks": dict(
                codex_hooks["hooks"], Stop=[{"matcher": 1, "hooks": []}])}))),
            ("a sibling handler without a command", files(codex_dir / "hooks.json", json.dumps({"hooks": dict(
                codex_hooks["hooks"], Stop=[{"hooks": [{"type": "command"}]}])}))),
            ("a sibling handler with a boolean timeout", files(codex_dir / "hooks.json", json.dumps({"hooks": dict(
                codex_hooks["hooks"], Stop=[{"hooks": [{"type": "command", "command": "x", "timeout": True}]}])}))),
            ("a sibling prompt handler", files(codex_dir / "hooks.json", json.dumps({"hooks": dict(
                codex_hooks["hooks"], Stop=[{"hooks": [{"type": "prompt"}]}])}))),
            # Security HOLD r6 (HS625, 3b92267c): installed Codex 0.173 lists zero hooks for each of these.
            ("a duplicate SessionStart key", files(codex_dir / "hooks.json", duplicate(codex_hooks))),
            ("a sibling timeout of 2**64", files(codex_dir / "hooks.json",
                                                sibling(codex_hooks, '"timeout": 18446744073709551616'))),
            ("a lone surrogate in a sibling command", files(codex_dir / "hooks.json",
                                                            sibling(codex_hooks, '"command": "x\\ud800"'))),
            ("features off in the launch", edit(lambda t: word(t)["record"]["argv"].extend(["--disable", "hooks"]))),
            ("a launch profile", edit(lambda t: word(t)["record"]["argv"].extend(["--profile", "work"]))),
        ]}
        # The valid-file controls: a well-formed sibling Stop leaves each PASS.
        valid_stop = [{"matcher": "", "hooks": [{"type": "command", "command": "true", "timeout": 5}]}]
        for path, data, base in ((settings, hooked, claude_term), (codex_dir / "hooks.json", codex_hooks, codex_term)):
            undo = files(path, json.dumps({**data, "hooks": dict(data["hooks"], Stop=valid_stop)}))(None)
            try:
                self.registry(base)
                self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), f"hc.recovery.{base['name']}")["status"],
                                 "pass")
            finally:
                undo()
        for base in (claude_term, codex_term):
            name = base["name"]
            self.registry(base)
            self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), f"hc.recovery.{name}")["status"], "pass")
            for label, change in shapes[name]:
                with self.subTest(shape=label):
                    term = json.loads(json.dumps(base))
                    undo = change(term)
                    try:
                        self.registry(term)
                        row = _by_id(herdr_recovery.doctor_checks(self.env), f"hc.recovery.{name}")
                        self.assertEqual(row["status"], "warn")
                        self.assertTrue(row["detail"].startswith("unverified: "), row["detail"])
                        self.assertEqual(row["fix"], herdr_recovery.fix_line(name))
                    finally:
                        if undo:
                            undo()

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
