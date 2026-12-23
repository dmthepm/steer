#!/usr/bin/env python3
"""`steer init --herdr-recovery`, `steer doctor --phase herdr` recovery rows, and the bare-shell alert's fix line."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import pty
import re
import select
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
        line = herdr_recovery.fix_line("ops-orchestrator", "linux")
        self.assertTrue(line.startswith("steer init --herdr-recovery, then restart the agent in ops-orchestrator"))
        # The hook reads Linux /proc: a Mac gets the restart alone, never a Linux-only setup step.
        self.assertEqual(herdr_recovery.fix_line("ops-orchestrator", "darwin"),
                         line.removeprefix("steer init --herdr-recovery, then "))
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

    def test_off_linux_the_flag_is_refused_before_anything_is_written(self):
        def tree():
            return sorted((str(p), p.lstat().st_mtime_ns) for p in Path(self.tmp.name).rglob("*"))

        before = tree()
        for system in ("Darwin", "FreeBSD"):
            env = self.make_env(system=system)
            with self.subTest(system=system):
                said = (r"Linux-only; on " + system + r" Steer installs no CLI hooks: Herdr's --keep restores the "
                        r"terminal, and the agent resumes only if it recorded how")
                with self.assertRaisesRegex(steer_setup.SetupError, said):
                    steer_setup.run_init(_init_args(herdr_recovery=True), env)
                with self.assertRaisesRegex(steer_setup.SetupError, "Linux-only.*Nothing installed"):
                    herdr_recovery.install(env)
                self.assertEqual(tree(), before)
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown), self.assertRaises(SystemExit):
            steer_cli.build_parser().parse_args(["init", "--help"])
        self.assertIn("Linux only: install the pinned hc-osc7577", " ".join(shown.getvalue().split()))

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
if mode in ("hidden-lock", "readable-lock"):
    # Codex keeps an exclusive lock on each conversation it writes, in the login folder it runs on.
    import fcntl
    held = [open(path, "a") for path in sys.argv[3:]]
    for lock in held:
        fcntl.flock(lock, fcntl.LOCK_EX)
    if mode == "readable-lock":
        open(sys.argv[2], "w").close()
if mode in ("hidden", "hidden-hook", "hidden-lock"):
    # What Codex 0.177.3 does: the kernel then hides exe, cwd, environ and fd from the process's own user.
    import ctypes
    ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE = 0
    if mode == "hidden-hook":
        # The start hook as a CLI runs it: a child in its own session (no controlling terminal), payload on stdin.
        python, hook, payload = sys.argv[3:6]
        subprocess.run([python, hook, "--hook", "codex"], input=payload.encode(), start_new_session=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={"PATH": "/usr/bin:/bin", "OSC7577_TOKEN": "token"})
    open(sys.argv[2], "w").close()
time.sleep(120)
"""


@unittest.skipUnless(Path("/proc/self/exe").exists(),
                     "needs Linux /proc: these tests read /proc/<pid>/exe and process metadata of real processes")
class AgentFixture(_Umask022, SetupTestBase):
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
        # The renamed fixture lives outside its interpreter install, including for relocatable Python builds.
        env = {
            "PATH": "/usr/bin:/bin",
            "PYTHONHOME": f"{sys.base_prefix}:{sys.base_exec_prefix}",
            "LD_LIBRARY_PATH": str(Path(sys.base_exec_prefix) / "lib"),
        }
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

    def hidden_owner(self, mode="hidden", extra=(), kind="codex"):
        """A live terminal root named `kind` that set PR_SET_DUMPABLE=0, as Codex 0.177.3 does: ({"pid", "start"},
        pty master fd). Skips where the kernel still shows such a process to this user (root, CAP_SYS_PTRACE)."""
        exe = self.program(kind)
        marker = self.bindir / f"marker-{len(os.listdir(self.bindir))}"
        env = {"PATH": "/usr/bin:/bin", "PYTHONHOME": f"{sys.base_prefix}:{sys.base_exec_prefix}",
               "LD_LIBRARY_PATH": str(Path(sys.base_exec_prefix) / "lib")}
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.execve(exe, [exe, str(self.script), mode, str(marker), *extra], env)
            finally:
                os._exit(127)

        def stop():
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            os.close(fd)

        self.addCleanup(stop)
        deadline = time.monotonic() + 15
        while not marker.exists():
            if time.monotonic() > deadline:
                self.fail("the hidden fixture never started")
            time.sleep(0.02)
        try:
            os.readlink(f"/proc/{pid}/exe")
        except PermissionError:
            pass
        else:
            self.skipTest("this kernel or user can read a non-dumpable process")
        return {"pid": pid, "start": herdr_recovery._process(Path("/proc"), pid, os.getuid())[0]}, fd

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

    def trust(self, folder, claude=()):
        """Trust a folder the way Claude records it: .claude.json hasTrustDialogAccepted for that account."""
        for config in claude:
            config = Path(config)
            state = self.home / ".claude.json" if config == self.home / ".claude" else config / ".claude.json"
            data = json.loads(state.read_text()) if state.exists() else {}
            data.setdefault("projects", {})[str(folder)] = {"hasTrustDialogAccepted": True}
            state.write_text(json.dumps(data))
    def ready(self):
        """steer init --herdr-recovery (helper and hooks), with the work folder trusted by Claude."""
        herdr_recovery.install(self.env)
        self.trust(self.work, claude=[self.home / ".claude"])

    def registry(self, *terms):
        (self.state / "terminals.json").write_text(json.dumps({"terminals": {str(i): t for i, t in enumerate(terms)}}))

    def accept(self):
        validator = herdr_recovery.hook_validator(herdr_recovery.hook_bytes())
        return lambda argv: validator["accepted_record"](argv, str(self.home))


class DoctorTests(AgentFixture):
    def test_a_codex_that_hides_its_executable_and_environment_is_still_identified(self):
        """F529: Codex 0.177.3 sets PR_SET_DUMPABLE=0, so /proc/<pid>/exe and environ answer EACCES to the same user.
        The program then comes from argv[0] and comm together, and the account from the record the hook emitted."""
        owner, _ = self.hidden_owner()
        proc, pid, uid = Path("/proc"), owner["pid"], os.getuid()
        for name in ("exe", "cwd"):
            with self.assertRaises(PermissionError):
                os.readlink(proc / str(pid) / name)
        with self.assertRaises(PermissionError):
            (proc / str(pid) / "environ").read_bytes()
        self.assertEqual((proc / str(pid)).stat().st_uid, uid, "the process directory still proves it is ours")
        self.assertEqual(herdr_recovery.exe_program(proc, pid), "codex")
        with self.assertRaises(PermissionError):
            herdr_recovery.process_identity(proc, pid, uid, self.home)  # no record: the account is not guessed
        self.assertEqual(herdr_recovery.process_identity(proc, pid, uid, self.home, pid, hidden_account=None),
                         ("codex", None))
        record = ["codex", "resume", SESSION, "--model", "gpt"]
        term = self.term("ops-codex", [(record, owner)], launch=["codex"])
        self.assertEqual(herdr_recovery.registered(term, self.accept(), self.home, uid, proc), record)
        self.assertEqual(herdr_recovery.verdict(term, self.accept(), self.home, uid, proc, helper="yes"),
                         (None, None, herdr_recovery.CODEX_UNVERIFIED), "still never a pass: hc-boot keeps Codex")
        # Every custody rule holds: another CLI's record, a launch that names another account, and a record that
        # is not the hook's exact shape are all refused.
        other = str(self.home / ".codex-b")
        os.mkdir(other, 0o700)
        refused = [
            self.term("x", [(["claude", "--resume", SESSION], owner)], launch=["claude"]),
            self.term("x", [(record, owner)], launch=[herdr_recovery.ENV, "CODEX_HOME=" + other, "codex"]),
            self.term("x", [(["codex", "resume", SESSION, "--evil"], owner)], launch=["codex"]),
        ]
        for case in refused:
            self.assertIsNone(herdr_recovery.registered(case, self.accept(), self.home, uid, proc))
        with self.assertRaises(ValueError):
            herdr_recovery.process_identity(proc, pid, uid + 1, self.home)

    def test_a_hidden_process_is_named_only_when_argv0_and_comm_agree_on_a_native_cli(self):
        root = self.bindir / "proc"
        cases = [("/opt/codex/bin/codex", "codex", "codex", "codex"), ("codex", "python3", None, None),
                 ("/usr/bin/node", "node", "node", None), ("/bin/bash", "bash", "bash", None),
                 ("/usr/bin/antigravity", "antigravity", "antigravity", "agy"), ("", "codex", None, None)]
        real_readlink = os.readlink

        def readlink(path, *args, **kwargs):
            if str(path).startswith(str(root)):
                raise PermissionError(13, "Permission denied")
            return real_readlink(path, *args, **kwargs)

        for pid, (argv0, comm, name, program) in enumerate(cases, 100):
            (root / str(pid)).mkdir(parents=True)
            (root / str(pid) / "cmdline").write_bytes(argv0.encode() + b"\0resume\0")
            (root / str(pid) / "comm").write_text(comm + "\n")
            with self.subTest(argv0=argv0, comm=comm), mock.patch("os.readlink", readlink):
                self.assertEqual(herdr_recovery._exe_name(root, pid), name)
                self.assertEqual(herdr_recovery.exe_program(root, pid), program)

    def test_an_antigravity_binary_its_updater_renamed_aside_is_still_antigravity(self):
        """Antigravity's in-place updater renames the running binary to antigravity.<digits>.old inside its versioned
        install dir, so the kernel shows that name with " (deleted)". Only that exact live shape is Antigravity."""
        root, digits = self.bindir / "proc", "1797492656587443905"
        install = "/opt/mise/installs/antigravity-cli/1.5.31"
        cases = [
            (f"{install}/antigravity.{digits}.old (deleted)", "agy"),
            (f"{install}/antigravity.1797492656.old (deleted)", "agy"),  # a seconds stamp
            (f"{install}/antigravity (deleted)", "agy"),
            (f"{install}/antigravity.{digits}.old", None),  # a leftover file on disk is not a running upgrade
            (f"{install}/antigravity.foo.old (deleted)", None),
            (f"{install}/antigravity..old (deleted)", None),
            (f"{install}/antigravity.123.old (deleted)", None),
            (f"{install}/antigravity.{digits}00.old (deleted)", None),
            (f"{install}/antigravity.{digits} (deleted)", None),
            (f"{install}/evil.{digits}.old (deleted)", None),
            (f"{install}/antigravity-fake.{digits}.old (deleted)", None),
            (f"{install}/xantigravity.{digits}.old (deleted)", None),
            (f"{install}/antigravity.{digits}.old.bak (deleted)", None),
            (f"/tmp/antigravity.{digits}.old (deleted)", None),
            (f"/opt/antigravity-cli/antigravity.{digits}.old (deleted)", None),
            (f"/opt/mise/installs/other-cli/1.5.31/antigravity.{digits}.old (deleted)", None),
        ]
        for pid, (exe, program) in enumerate(cases, 100):
            (root / str(pid)).mkdir(parents=True)
            (root / str(pid) / "exe").symlink_to(exe)
            with self.subTest(exe=exe):
                self.assertEqual(herdr_recovery.exe_program(root, pid), program)
        # Live: the renamed binary counts only once it is gone from disk, and then passes identity and doctor.
        kind = f"antigravity-cli/1.5.31/antigravity.{digits}.old"
        (self.bindir / kind).parent.mkdir(parents=True, mode=0o700)
        owner = self.owner(kind)
        proc, pid, uid = Path("/proc"), owner["pid"], os.getuid()
        self.assertIsNone(herdr_recovery.exe_program(proc, pid))
        (self.bindir / kind).unlink()
        self.assertTrue(os.readlink(proc / str(pid) / "exe").endswith(f"antigravity.{digits}.old (deleted)"))
        self.assertEqual(herdr_recovery.exe_program(proc, pid), "agy")
        self.assertEqual(herdr_recovery.process_identity(proc, pid, uid, self.home, pid), ("agy", None))
        self.ready()
        record = ["agy", "--resume", SESSION]
        term = self.term("ops-agy", [(record, owner)], launch=["agy"])
        self.assertEqual(herdr_recovery.registered(term, self.accept(), self.home, uid, proc), record)
        self.registry(term)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-agy")
        self.assertEqual(row["detail"], "unverified: agy readiness is not modelled")  # identity proven, not readiness

    def test_the_hook_reports_from_a_cli_that_hides_its_fd_links(self):
        """F529 end to end: the real hook, run as the child of a PR_SET_DUMPABLE=0 `codex` with no controlling
        terminal of its own, still writes its signed resume frame to that CLI's PTY."""
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": SESSION, "cwd": str(self.work)})
        hook = herdr_recovery._HERE / herdr_recovery.HOOK_NAME
        owner, master = self.hidden_owner("hidden-hook", extra=(os.path.realpath(sys.executable), str(hook), payload))
        with self.assertRaises(PermissionError):
            os.readlink(f"/proc/{owner['pid']}/fd/1")
        data, deadline = b"", time.monotonic() + 5
        while b"\x1b\\" not in data and time.monotonic() < deadline:
            if select.select([master], [], [], 0.2)[0]:
                data += os.read(master, 8192)
        frame = re.search(rb"\x1b\]7577;pid=(\d+):time=\d+:argv=([A-Za-z0-9+/=,]+):cwd=[A-Za-z0-9+/=]+:mac=[0-9a-f]{64}\x1b\\", data)
        self.assertIsNotNone(frame, data)
        self.assertEqual(int(frame.group(1)), owner["pid"])
        self.assertEqual([base64.b64decode(word).decode() for word in frame.group(2).split(b",")],
                         [herdr_recovery.ENV, "-u", "CODEX_HOME", "codex", "resume", SESSION])

    def test_the_hook_takes_its_account_from_its_own_environment(self):
        hook = herdr_recovery.hook_validator(herdr_recovery.hook_bytes())
        account = str(self.home / ".codex-work")
        os.mkdir(account, 0o700)
        root = self.bindir / "proc"
        (root / "41").mkdir(parents=True)  # a CLI whose exe, environ and fd do not exist to read: only cmdline and stat
        (root / "41" / "cmdline").write_bytes(b"/opt/codex/bin/codex\0--model\0gpt\0")
        (root / "41" / "stat").write_text("41 (codex) S 1 41 41 34816 41 0 0")
        self.assertEqual(hook["find_cli"]("codex", 41, root), (41, ["/opt/codex/bin/codex", "--model", "gpt"]))
        argv = hook["record_argv"](["/opt/codex/bin/codex", "--model", "gpt"], "codex", SESSION,
                                   {"CODEX_HOME": account}, str(self.home))
        self.assertEqual(argv, [herdr_recovery.ENV, "CODEX_HOME=" + account, "codex", "resume", SESSION, "--model", "gpt"])
        self.assertTrue(hook["accepted_record"](argv, str(self.home)))
        self.assertEqual(hook["_controlling_pty"](41, root), (0, os.makedev(136, 0)))
        (root / "41" / "stat").write_text("41 (codex) S 1 41 41 1025 41 0 0")  # /dev/tty1: not a PTY
        with self.assertRaises(ValueError):
            hook["_controlling_pty"](41, root)

    def test_the_record_always_says_which_login_and_older_records_still_count(self):
        """A record without a word for the default login came back on whatever login the shell exports."""
        hook = herdr_recovery.hook_validator(herdr_recovery.hook_bytes())
        home, env, role = str(self.home), herdr_recovery.ENV, "MB_ROLE=ops-lead"
        for kind, var, tail in (("claude", "CLAUDE_CONFIG_DIR", ["claude", "--resume", SESSION]),
                                ("codex", "CODEX_HOME", ["codex", "resume", SESSION])):
            default = f"{home}/.{kind}"
            with self.subTest(kind=kind):
                unset = hook["record_argv"]([kind], kind, SESSION, {}, home)
                self.assertEqual(unset, [env, "-u", var, *tail])
                # Set to the default dir is not the same as unset (Claude keeps its trust file elsewhere): kept as is.
                given = hook["record_argv"]([kind], kind, SESSION, {var: default + "/"}, home)
                self.assertEqual(given, [env, f"{var}={default}", *tail])
                for argv in (unset, given, tail, [env, role, *tail], [env, "-u", var, role, *tail]):
                    self.assertTrue(hook["accepted_record"](argv, home), argv)
                    self.assertEqual(herdr_recovery.record_identity(argv, self.home), (kind, None))
                for argv in ([env, "-u", "PATH", *tail], [env, "-u", var, f"{var}={default}", *tail], [env, *tail],
                             [env, role, "-u", var, *tail], [env, "-u", *tail], [env, "-u", var, "-u", var, *tail]):
                    self.assertFalse(hook["accepted_record"](argv, home), argv)
        self.assertEqual(hook["record_argv"](["agy"], "agy", SESSION, {}, home), ["agy", "--resume", SESSION])
        # The recorded command really clears an inherited login.
        shown = subprocess.run([env, "-u", "CLAUDE_CONFIG_DIR", "/bin/sh", "-c", "echo ${CLAUDE_CONFIG_DIR-unset}"],
                               env={"CLAUDE_CONFIG_DIR": self.backup}, capture_output=True, text=True, check=True)
        self.assertEqual(shown.stdout.strip(), "unset")

    def test_trust_is_read_where_that_launch_keeps_it(self):
        self.ready()
        unset = [herdr_recovery.ENV, "-u", "CLAUDE_CONFIG_DIR", "claude", "--resume", SESSION]
        given = [herdr_recovery.ENV, f"CLAUDE_CONFIG_DIR={self.home}/.claude", "claude", "--resume", SESSION]
        command = herdr_recovery.hook_command(self.home, "claude")
        herdr_recovery.claude_ready(self.home, None, str(self.work), unset, command)
        with self.assertRaisesRegex(herdr_recovery.Unverified, "~/.claude/.claude.json is absent"):
            herdr_recovery.claude_ready(self.home, None, str(self.work), given, command)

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
        self.assertEqual(_by_id(checks, "hc.recovery.ops-steward")["detail"],
                         "unverified: " + herdr_recovery.CODEX_UNVERIFIED)  # Codex keeps hc-boot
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

    def test_a_role_name_is_recorded_with_the_account_and_an_unsafe_one_refuses_the_record(self):
        hook = herdr_recovery.hook_validator(herdr_recovery.hook_bytes())
        home, backup, role = str(self.home), self.backup, "MB_ROLE=ops-lead"
        env, tail = herdr_recovery.ENV, ["claude", "--resume", SESSION]
        both = [env, "CLAUDE_CONFIG_DIR=" + backup, role, *tail]
        unset = [env, "-u", "CLAUDE_CONFIG_DIR"]
        self.assertEqual(hook["record_argv"](["claude"], "claude", SESSION, {}, home), [*unset, *tail])
        self.assertEqual(hook["record_argv"](["claude"], "claude", SESSION, {"MB_ROLE": "ops-lead"}, home),
                         [*unset, role, *tail])
        self.assertEqual(hook["record_argv"](["claude"], "claude", SESSION,
                                             {"MB_ROLE": "ops-lead", "CLAUDE_CONFIG_DIR": backup}, home), both)
        for value in ("ops lead", "ops;id", "$(id)", "../ops", "/tmp/ops", "Ops", "ops\n", "a" * 65, "sk-ant-abc123",
                      "deploy-0123456789abcdef01234567"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                hook["account_prefix"]("claude", {"MB_ROLE": value}, home)
            self.assertFalse(hook["accepted_record"]([env, "MB_ROLE=" + value, *tail], home))
        for argv in ([env, role, "CLAUDE_CONFIG_DIR=" + backup, *tail], [env, role, "LD_PRELOAD=/tmp/x.so", *tail]):
            self.assertFalse(hook["accepted_record"](argv, home))
        # Doctor still reads the CLI and account behind the longer prefix, and never prints the role.
        self.assertEqual(herdr_recovery.record_identity([env, role, *tail], self.home), ("claude", None))
        self.assertEqual(herdr_recovery.record_identity(both, self.home), ("claude", backup))
        self.ready()
        self.trust(self.work, claude=[backup])
        self.registry(self.term("ops-one", [([env, role, *tail], self.owner("claude"))], launch=[env, role, "claude"]),
                      self.term("ops-two", [(both, self.owner("claude", backup))], launch=both[:3] + ["claude"]),
                      self.term("ops-three", [(both, self.owner("claude"))], launch=["claude"]))
        checks = herdr_recovery.doctor_checks(self.env)
        self.assertEqual([_by_id(checks, f"hc.recovery.ops-{n}")["status"] for n in ("one", "two", "three")],
                         ["pass", "pass", "warn"])
        self.assertNotIn("ops-lead", json.dumps(checks))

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

    def test_codex_is_never_ready_and_never_started(self):
        """Security HOLD r7 (HS625, aca2d5c7): doctor started codex app-server on the account it inspected, which wrote
        installation_id, skills, tmp and five SQLite families. Codex is now always unverified and nothing is started or
        written."""
        self.ready()
        codex = self.home / ".codex"
        (codex / "config.toml").write_text(f'[projects.{json.dumps(str(self.work))}]\ntrust_level = "trusted"\n')
        before = sorted(p.name for p in codex.iterdir())
        self.registry(self.term("ops-steward", ["codex", "resume", SESSION], launch=["codex"]))
        with mock.patch("subprocess.Popen", side_effect=AssertionError("a subprocess")), \
                mock.patch("subprocess.run", side_effect=AssertionError("a subprocess")):
            row = _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-steward")
        self.assertEqual((row["status"], row["detail"], row["fix"]),
                         ("warn", "unverified: " + herdr_recovery.CODEX_UNVERIFIED,
                          herdr_recovery.doctor_fix_line("ops-steward", herdr_recovery.CODEX_UNVERIFIED, helper="yes")))
        self.assertNotIn("steer init --herdr-recovery", row["fix"])
        self.assertEqual(sorted(p.name for p in codex.iterdir()), before)  # the account is untouched
        self.assertFalse(hasattr(herdr_recovery, "codex_ready") or hasattr(herdr_recovery, "codex_hooks_list"))

    def test_targeted_doctor_fix_lines_avoid_noisy_reinstall_hints(self):
        self.assertNotIn(
            "steer init --herdr-recovery",
            herdr_recovery.doctor_fix_line("ops-orchestrator", "agy readiness is not modelled", helper="yes"),
        )
        self.assertNotIn(
            "steer init --herdr-recovery",
            herdr_recovery.doctor_fix_line("ops-recovery", "no resume record", helper="yes"),
        )
        self.assertIn(
            "steer init --herdr-recovery",
            herdr_recovery.doctor_fix_line("ops-recovery", "no resume record", helper="absent"),
        )
        trust_fix = herdr_recovery.doctor_fix_line(
            "ops",
            "Claude has not trusted the resume folder (~/work not listed in ~/.claude.json)",
            helper="yes",
        )
        self.assertNotIn("steer init --herdr-recovery", trust_fix)
        self.assertIn("once ops is idle", trust_fix)
        self.assertIn("trust prompt", trust_fix)

    def test_claude_trust_warning_names_folder_and_profile_with_targeted_fix(self):
        self.ready()
        term = self.term("ops", ["claude", "--resume", SESSION])
        self.registry(term)
        trust_file = self.home / ".claude.json"

        trust_file.unlink()
        row = _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops")
        self.assertEqual(row["status"], "warn")
        self.assertIn("Claude has not trusted the resume folder", row["detail"])
        self.assertIn("~/work", row["detail"])
        self.assertIn("~/.claude.json is absent", row["detail"])
        self.assertNotIn("steer init --herdr-recovery", row["fix"])
        self.assertIn("once ops is idle", row["fix"])

        trust_file.write_text(json.dumps({"projects": {}}))
        row = _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops")
        self.assertIn("~/work not listed in ~/.claude.json", row["detail"])

        trust_file.write_text(json.dumps({"projects": {str(self.work): {"hasTrustDialogAccepted": False}}}))
        row = _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops")
        self.assertIn("~/work not accepted in ~/.claude.json", row["detail"])

    def test_a_pass_requires_the_installed_helper(self):
        """Security HOLD r7 (HS625, aca2d5c7): with the installed helper removed, a trusted Claude role still passed
        while the overall row warned. Every role row now requires ~/.local/bin/hc-osc7577 to be the pinned 0755 file in
        our custody."""
        self.ready()
        term = self.term("ops-orchestrator", ["claude", "--resume", SESSION])
        self.registry(term)
        helper = self.home / ".local/bin/hc-osc7577"
        good = helper.read_bytes()

        def rows():
            checks = herdr_recovery.doctor_checks(self.env)
            return _by_id(checks, "herdr.recovery")["status"], _by_id(checks, "hc.recovery.ops-orchestrator")

        overall, row = rows()
        self.assertEqual((overall, row["status"]), ("pass", "pass"))  # the valid control
        self.assertEqual(herdr_recovery.verdict(term, self.accept(), self.home, os.getuid(), helper="yes")[1],
                         "user ~/.claude/settings.json")
        cases = [
            ("absent", lambda: helper.unlink()),
            ("stale", lambda: helper.write_bytes(good + b"# tampered\n")),
            ("not-executable", lambda: helper.chmod(0o644)),
            ("unsafe", lambda: (helper.unlink(), helper.symlink_to(self.home / "elsewhere"))),
        ]
        for state, change in cases:
            with self.subTest(helper=state):
                change()
                try:
                    overall, row = rows()
                    why = f"unverified: the installed helper ~/.local/bin/hc-osc7577 is {state}"
                    self.assertNotEqual(overall, "pass")
                    self.assertEqual((row["status"], row["detail"], row["fix"]),
                                     ("warn", why, herdr_recovery.fix_line("ops-orchestrator")))
                    self.assertEqual(herdr_recovery.verdict(term, self.accept(), self.home, os.getuid(), helper=state),
                                     (None, None, why[len("unverified: "):]))
                finally:
                    if helper.is_symlink() or helper.exists():
                        helper.unlink()
                    helper.write_bytes(good)
                    helper.chmod(0o755)
        self.assertEqual(rows()[1]["status"], "pass")  # restored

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
            argv, layer, why = herdr_recovery.verdict(term, self.accept(), self.home, os.getuid(), Path("/proc"),
                                                      helper="yes")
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

    def test_every_unrecognised_shape_is_unverified(self):
        """The stance: a pass only in the narrow provable case; any shape doctor does not model warns unverified with
        the fix line."""
        self.ready()
        claude_term = self.term("ops-a", ["claude", "--resume", SESSION])
        settings = self.home / ".claude/settings.json"
        hooked = json.loads(settings.read_text())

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
        ]}
        # The valid-file controls: a well-formed sibling Stop leaves each PASS.
        valid_stop = [{"matcher": "", "hooks": [{"type": "command", "command": "true", "timeout": 5}]}]
        for path, data, base in ((settings, hooked, claude_term),):
            undo = files(path, json.dumps({**data, "hooks": dict(data["hooks"], Stop=valid_stop)}))(None)
            try:
                self.registry(base)
                self.assertEqual(_by_id(herdr_recovery.doctor_checks(self.env), f"hc.recovery.{base['name']}")["status"],
                                 "pass")
            finally:
                undo()
        for base in (claude_term,):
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
                        why = row["detail"][len("unverified: "):]
                        self.assertEqual(row["fix"], herdr_recovery.doctor_fix_line(name, why, helper="yes"))
                    finally:
                        if undo:
                            undo()

    def test_phase_herdr_includes_the_recovery_rows(self):
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        self.registry(self.term("ops-orchestrator"))
        ids = [c["id"] for c in steer_setup.phase_herdr(self.env)]
        self.assertIn("herdr.recovery", ids)
        self.assertIn("hc.recovery.ops-orchestrator", ids)

    def test_doctor_warns_with_chmod_hint_when_uninstalled_dirs_are_group_writable(self):
        for rel in (".claude", ".codex"):
            d = self.home / rel
            d.mkdir(exist_ok=True)
            os.chmod(d, 0o775)
            self.addCleanup(os.chmod, d, 0o755)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual(row["status"], "warn")
        self.assertIn("~/.claude unsafe (group/world-writable)", row["detail"])
        self.assertIn("~/.codex unsafe (group/world-writable)", row["detail"])
        self.assertIn("optional unless you want reboot recovery", row["fix"])
        self.assertIn("chmod go-w ~/.claude ~/.codex", row["fix"])
        with self.assertRaises(steer_setup.SetupError):
            herdr_recovery.install(self.env)
        self.assertFalse((self.home / ".local/bin/hc-osc7577").exists())

    def test_doctor_warns_naming_writable_hook_file_when_dir_is_tight(self):
        cdir = self.home / ".claude"
        cdir.mkdir(exist_ok=True)
        os.chmod(cdir, 0o755)
        settings = cdir / "settings.json"
        settings.write_text("{}")
        os.chmod(settings, 0o664)
        self.addCleanup(os.chmod, settings, 0o600)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual(row["status"], "warn")
        self.assertIn("~/.claude unsafe (~/.claude/settings.json: group/world-writable)", row["detail"])
        self.assertIn("chmod go-w ~/.claude/settings.json", row["fix"])

    def test_doctor_fails_with_safe_reason_when_installed_profile_becomes_unsafe(self):
        herdr_recovery.install(self.env)
        codex_dir = self.home / ".codex"
        os.chmod(codex_dir, 0o775)
        self.addCleanup(os.chmod, codex_dir, 0o755)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual(row["status"], "fail")
        self.assertIn("~/.codex unsafe (group/world-writable)", row["detail"])
        self.assertIn("chmod go-w ~/.codex", row["fix"])
        self.assertIn("rerun steer init --herdr-recovery", row["fix"])
        os.chmod(codex_dir, 0o755)
        settings = self.home / ".claude/settings.json"
        settings.write_text("{SECRET_MARKER_NEVER_LEAK")
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual(row["status"], "fail")
        self.assertIn("~/.claude unsafe (~/.claude/settings.json: invalid JSON)", row["detail"])
        self.assertNotIn("SECRET_MARKER_NEVER_LEAK", row["detail"] + row["fix"])
        self.assertIn("inspect and fix the unsafe paths above", row["fix"])

    def test_doctor_fails_when_installed_helper_and_profiles_all_become_unsafe(self):
        herdr_recovery.install(self.env)
        helper = self.home / ".local/bin/hc-osc7577"
        targets = [helper, self.home / ".claude", self.home / ".codex", self.home / ".gemini/config"]
        for p in targets:
            os.chmod(p, 0o775)
            self.addCleanup(os.chmod, p, 0o755)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual(row["status"], "fail")
        self.assertIn("recovery hook unusable:", row["detail"])
        self.assertIn("~/.local/bin/hc-osc7577 unsafe (group/world-writable)", row["detail"])
        self.assertNotIn("optional", row["fix"])
        self.assertIn("chmod go-w", row["fix"])

    def test_doctor_fails_on_present_writable_helper_even_without_profile_hooks(self):
        bindir = self.home / ".local/bin"
        bindir.mkdir(parents=True, exist_ok=True)
        helper = bindir / "hc-osc7577"
        helper.write_bytes(herdr_recovery.hook_bytes(ROOT))
        os.chmod(helper, 0o775)
        self.addCleanup(os.chmod, helper, 0o755)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual(row["status"], "fail")
        self.assertIn("~/.local/bin/hc-osc7577 unsafe (group/world-writable)", row["detail"])
        self.assertNotIn("optional", row["fix"])

    def test_doctor_warns_when_uninstalled_account_has_disable_all_hooks(self):
        cdir = self.home / ".claude"
        cdir.mkdir(exist_ok=True)
        os.chmod(cdir, 0o700)
        settings = cdir / "settings.json"
        settings.write_text(json.dumps({"disableAllHooks": True}))
        os.chmod(settings, 0o600)
        row = _by_id(herdr_recovery.doctor_checks(self.env), "herdr.recovery")
        self.assertEqual(row["status"], "warn")
        self.assertIn("recovery hook not installed (hooks disabled)", row["detail"])
        self.assertIn("disableAllHooks", row["detail"])
        self.assertIn("optional unless you want reboot recovery", row["fix"])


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
