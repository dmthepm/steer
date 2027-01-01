"""The verified delivery transport (hc_transport): probe identity and readiness, refusals, uncertain sends."""
import copy
import ctypes
import datetime as dt
import errno
import json
import os
from pathlib import Path
import pty
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import hc_transport
import steer_paths
import steer_guards
import steer_setup

requires_proc = unittest.skipUnless(
    hc_transport._proc_uid_and_start(os.getpid()) is not None,
    "the local verifier reads process identity from Linux /proc or macOS libproc",
)
# The multi-user executable check (installer layouts) runs only where multi-user installs do: Linux.
requires_procfs_exe = unittest.skipUnless(
    hc_transport.PROC_BACKEND == "procfs" and hc_transport._proc_uid_and_start(os.getpid()) is not None,
    "the multi-user executable check reads Linux /proc only",
)


def other_uid_pid():
    """A live process (pid > 1) run by another account, or None: from /proc on Linux, from ps on macOS."""
    if Path("/proc").is_dir():
        pids = [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()]
    else:
        out = subprocess.run(["ps", "-axo", "pid="], capture_output=True, text=True, check=False).stdout
        pids = [int(w) for w in out.split() if w.isdigit()]
    return next((pid for pid in pids if pid > 1
                 and (hc_transport._proc_uid_and_start(pid) or (os.getuid(),))[0] != os.getuid()), None)
FIXTURE = json.loads((Path(__file__).parent / "fixtures/hc_get_local_agent.json").read_text())
LOCAL = hc_transport.LOCAL_OWNER
REMOTE = LOCAL + "-elsewhere"


class FakeHC:
    """Answers `hc get` from a list of terminals (one per call, the last repeats) and records `hc connect` sends."""

    def __init__(self, terms, connect=None):
        self.terms = list(terms)
        self.gets = []
        self.sends = []
        self.connect = connect or (lambda req: SimpleNamespace(
            returncode=0, stdout=json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}) + "\n", stderr=""))

    def __call__(self, argv, **kwargs):
        if argv[1] == "get":
            self.gets.append(argv[2])
            term = self.terms.pop(0) if len(self.terms) > 1 else self.terms[0]
            return SimpleNamespace(returncode=0, stdout=json.dumps(term), stderr="")
        if argv[1] == "connect":
            self.sends.append((list(argv), json.loads(kwargs["input"])))
            return self.connect(kwargs["input"])
        raise AssertionError(f"unexpected command {argv!r}")


@requires_procfs_exe
class LocalRouteTests(unittest.TestCase):
    """A multi-user Linux install: the same checks plus the foreground's executable inside an install folder."""

    @classmethod
    def setUpClass(cls):
        compiler = shutil.which("cc")
        if not compiler:
            raise unittest.SkipTest("the agent executable fixture needs a C compiler")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.install = Path(cls.tmp.name) / "install"
        cls.install.mkdir()
        cls.exe = cls.install / "claude"
        subprocess.run([compiler, "-x", "c", "-o", str(cls.exe), "-"], check=True, capture_output=True, text=True,
                       input="#include <unistd.h>\nint main(void) { for (;;) pause(); }\n")
        cls.exe.chmod(0o700)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.proc = self.spawn()
        self.transport = hc_transport.HCTransport(single_user=False, local_exe_prefixes={"claude": (self.install,)},
                                                  versioned_exe_roots={})

    def spawn(self):
        proc = subprocess.Popen([str(self.exe)])
        self.addCleanup(lambda: (proc.terminate(), proc.wait(timeout=5)))
        return proc

    def term(self, *, state="idle", pid=None, **fields):
        term = copy.deepcopy(FIXTURE)
        term["foreground"]["pid"] = self.proc.pid if pid is None else pid
        term["status"]["state"] = state
        term.update(fields)
        return term

    def run_with(self, fake, call):
        with mock.patch.object(hc_transport.subprocess, "run", fake):
            return call()

    def probe(self, *terms, oldest_age_sec=0.0):
        fake = FakeHC(terms)
        result = self.run_with(fake, lambda: self.transport.probe(LOCAL, "ops-orchestrator",
                                                                   oldest_age_sec=oldest_age_sec))
        self.assertEqual(fake.sends, [], "a probe never sends")
        return result

    def deliver(self, fake, text="Check the queue"):
        return self.run_with(fake, lambda: self.transport.deliver(LOCAL, "ops-orchestrator", text))

    def test_idle_agent_is_reachable_and_ready_with_its_process_identity(self):
        result = self.probe(self.term())
        self.assertEqual((result.route, result.reachable, result.ready, result.status, result.state),
                         (hc_transport.LOCAL_ROUTE, True, True, "ready", "idle"))
        st = self.exe.stat()
        ident = result.identity
        self.assertEqual((ident.address, ident.app, ident.pid, ident.exe_path, ident.exe_id),
                         ("t1", "claude", self.proc.pid, str(self.exe.resolve()), (st.st_dev, st.st_ino)))
        self.assertEqual(ident.process_start, hc_transport._proc_uid_and_start(self.proc.pid)[1])

    def test_blocked_agent_is_reachable_but_never_ready(self):
        # The core check accepts a blocked agent as reachable; a Herdr send needs it ready.
        for state in ("blocked", "error", "offline"):
            with self.subTest(state=state):
                result = self.probe(self.term(state=state))
                self.assertTrue(result.reachable)
                self.assertIsNotNone(result.identity)
                self.assertFalse(result.ready)
                self.assertEqual((result.status, result.detail), ("error", f"agent is {state}"))
                binding, _ = self.transport._verify_local_term("ops-orchestrator", self.term(state=state),
                                                               oldest_age_sec=0, require_ready=False)
                self.assertEqual(binding[6], state)
                self.assertEqual(self.transport._verify_local_term("ops-orchestrator", self.term(state=state),
                                                                   oldest_age_sec=0),
                                 (None, ("error", f"agent is {state}")))
                fake = FakeHC([self.term(state=state)])
                self.assertEqual(self.deliver(fake), ("error", f"agent is {state}"))
                self.assertEqual(fake.sends, [])

    def test_working_agent_waits_until_the_oldest_message_has_waited_long_enough(self):
        young = self.probe(self.term(state="working"))
        self.assertEqual((young.reachable, young.ready, young.status), (True, False, "busy"))
        old = self.probe(self.term(state="working"), oldest_age_sec=hc_transport.WORKING_MAX_DEFER_SECONDS)
        self.assertEqual((old.reachable, old.ready, old.status), (True, True, "ready"))

    def test_unproven_identity_is_unreachable(self):
        other_uid = other_uid_pid()
        cases = {
            "hc name mismatch": self.term(name="ops-impostor"),
            "unverified foreground=bash for app=claude": self.term(foreground={"name": "bash", "pid": self.proc.pid}),
            "executable failed verification": self.term(pid=os.getpid()),
            "missing foreground pid": self.term(pid=1),
        }
        if other_uid is not None:
            cases["uid check failed"] = self.term(pid=other_uid)
        for reason, term in cases.items():
            with self.subTest(reason=reason):
                result = self.probe(term)
                self.assertEqual((result.reachable, result.ready, result.identity, result.status),
                                 (False, False, None, "error"))
                self.assertIn(reason, result.detail)
                fake = FakeHC([term])
                self.assertEqual(self.deliver(fake)[0], "error")
                self.assertEqual(fake.sends, [])

    def test_changed_foreground_between_check_and_send_is_refused(self):
        swapped = self.spawn()
        for label, fresh in (("process", self.term(pid=swapped.pid)), ("address", self.term(address="t9"))):
            with self.subTest(changed=label):
                fake = FakeHC([self.term(), fresh])
                self.assertEqual(self.deliver(fake), ("busy", "agent foreground binding changed before send"))
                self.assertEqual(fake.gets, ["ops-orchestrator", "t1"], "re-read by address just before the send")
                self.assertEqual(fake.sends, [])

    def test_verified_send_carries_the_prompt_on_stdin_only(self):
        fake = FakeHC([self.term()])
        result = self.deliver(fake, text="Private words")
        self.assertIsInstance(result, hc_transport.Delivery)
        self.assertEqual(result, ("delivered", "t1"))
        (argv, request), = fake.sends
        self.assertEqual(argv, [self.transport.hc_bin, "connect"])
        self.assertEqual(request["params"], {"terminal": "t1", "text": "Private words", "if": "idle"})

    def test_ambiguous_local_send_stays_uncertain(self):
        def raise_timeout(req):
            raise subprocess.TimeoutExpired("hc", 20)
        replies = {
            "timeout": raise_timeout,
            "empty": lambda req: SimpleNamespace(returncode=1, stdout="", stderr=""),
            "non-json": lambda req: SimpleNamespace(returncode=0, stdout="ok\n", stderr=""),
            "unknown error": lambda req: SimpleNamespace(returncode=1, stderr="", stdout=json.dumps(
                {"error": {"message": "lost", "data": {"kind": "io"}}}) + "\n"),
            "no result": lambda req: SimpleNamespace(returncode=0, stdout=json.dumps({"id": 1}) + "\n", stderr=""),
        }
        for label, connect in replies.items():
            with self.subTest(reply=label):
                fake = FakeHC([self.term()], connect=connect)
                self.assertEqual(self.deliver(fake).status, "uncertain")
                self.assertEqual(len(fake.sends), 1)


@requires_proc
class SingleUserRouteTests(unittest.TestCase):
    """A single-user install (every Mac, a one-login Linux box): hc's report, never a shell, and the foreground
    process's owner and start time. No installer layout is read, so any build of the agent is reachable."""

    def setUp(self):
        self.proc = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (self.proc.terminate(), self.proc.wait(timeout=5)))
        self.transport = hc_transport.HCTransport(single_user=True)

    def term(self, *, state="idle", pid=None, fg="claude", **fields):
        term = copy.deepcopy(FIXTURE)
        term["foreground"].update(name=fg, pid=self.proc.pid if pid is None else pid)
        term["status"]["state"] = state
        term.update(fields)
        return term

    def deliver(self, fake, *, oldest_age_sec=0.0):
        with mock.patch.object(hc_transport.subprocess, "run", fake):
            return self.transport.deliver(LOCAL, "ops-orchestrator", "Check the queue", oldest_age_sec=oldest_age_sec)

    def test_no_executable_or_install_folder_is_read(self):
        self.assertFalse(self.transport.verify_local_exe)
        with mock.patch.object(hc_transport, "_proc_exe", side_effect=AssertionError("read an executable")):
            # A version-named native build, a renamed image, a wrapper: hc's agent report plus a non-shell foreground.
            for fg in ("claude", "2.1.347", "agy.1.old", "node", "claude-wrapper"):
                with self.subTest(foreground=fg):
                    fake = FakeHC([self.term(fg=fg)])
                    self.assertEqual(self.deliver(fake), ("delivered", "t1"))
                    self.assertEqual(len(fake.sends), 1)
            result = self.probe_with(self.term(fg="2.1.347"))
        self.assertEqual((result.reachable, result.ready), (True, True))
        ident = result.identity
        self.assertEqual((ident.pid, ident.exe_path, ident.exe_id), (self.proc.pid, None, None))
        self.assertEqual(ident.process_start, hc_transport._proc_uid_and_start(self.proc.pid)[1])

    def probe_with(self, *terms):
        fake = FakeHC(terms)
        with mock.patch.object(hc_transport.subprocess, "run", fake):
            result = self.transport.probe(LOCAL, "ops-orchestrator")
        self.assertEqual(fake.sends, [])
        return result

    def test_a_shell_is_never_the_agent(self):
        for fg in ("bash", "zsh", "sh", "-zsh", "fish", "dash", "ksh", "tcsh", "nu", ""):
            with self.subTest(foreground=fg):
                fake = FakeHC([self.term(fg=fg)])
                status, detail = self.deliver(fake)
                self.assertEqual(status, "error")
                self.assertIn("unverified foreground=", detail)
                self.assertEqual(fake.sends, [])
                self.assertFalse(self.probe_with(self.term(fg=fg)).reachable)

    def test_hc_report_must_name_a_live_allowed_agent(self):
        finished = self.term()
        finished["state"] = "finished"
        cases = {
            "terminal not live": finished,
            "hc name mismatch": self.term(name="ops-impostor"),
            "unverified agent app=bash": self.term(status={"app": "bash", "state": "idle"}),
            "unverified agent app=unknown": self.term(status={"app": None, "state": "idle"}),
        }
        for reason, term in cases.items():
            with self.subTest(reason=reason):
                fake = FakeHC([term])
                self.assertEqual(self.deliver(fake), ("error", reason))
                self.assertEqual(fake.sends, [])

    def test_foreign_uid_and_a_missing_pid_are_refused(self):
        cases = {"missing foreground pid": self.term(pid=1),
                 f"foreground pid {self.proc.pid} uid check failed": self.term()}
        with mock.patch.object(hc_transport, "_proc_uid_and_start", return_value=(os.getuid() + 1, "1")):
            for reason, term in cases.items():
                with self.subTest(reason=reason):
                    fake = FakeHC([term])
                    self.assertEqual(self.deliver(fake), ("error", reason))
                    self.assertEqual(fake.sends, [])
        other_uid = other_uid_pid()
        if other_uid is not None:  # a real process of another account, through this OS's own reader
            fake = FakeHC([self.term(pid=other_uid)])
            self.assertEqual(self.deliver(fake), ("error", f"foreground pid {other_uid} uid check failed"))

    def test_a_restarted_or_swapped_process_is_refused(self):
        me = os.getuid()
        # The start time moves while one check runs (PID reuse).
        with mock.patch.object(hc_transport, "_proc_uid_and_start", side_effect=[(me, "100"), (me, "200")]):
            fake = FakeHC([self.term()])
            self.assertEqual(self.deliver(fake), ("error", f"foreground pid {self.proc.pid} changed during verification"))
        # Or between the first check and the re-check just before the send: same pid, new process.
        with mock.patch.object(hc_transport, "_proc_uid_and_start",
                               side_effect=[(me, "100"), (me, "100"), (me, "200"), (me, "200")]):
            fake = FakeHC([self.term()])
            self.assertEqual(self.deliver(fake), ("busy", "agent foreground binding changed before send"))
            self.assertEqual(fake.sends, [])
        swapped = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (swapped.terminate(), swapped.wait(timeout=5)))
        fake = FakeHC([self.term(), self.term(pid=swapped.pid)])
        self.assertEqual(self.deliver(fake), ("busy", "agent foreground binding changed before send"))
        self.assertEqual(fake.sends, [])

    def test_every_idle_or_working_send_carries_hcs_own_state_guard(self):
        for state, age, want in (("idle", 0.0, "idle"), ("working", hc_transport.WORKING_MAX_DEFER_SECONDS, "working"),
                                 ("done", 0.0, None)):
            with self.subTest(state=state):
                fake = FakeHC([self.term(state=state)])
                self.assertEqual(self.deliver(fake, oldest_age_sec=age), ("delivered", "t1"))
                (_, request), = fake.sends
                self.assertEqual(request["params"].get("if"), want)
        # hc refuses the send when the agent left that state in the gap: a retry later, never a guess.
        mismatch = lambda req: SimpleNamespace(returncode=10, stderr="", stdout=json.dumps(
            {"jsonrpc": "2.0", "id": 1, "error": {"message": "status mismatch", "data": {"kind": "status_mismatch"}}}))
        fake = FakeHC([self.term(state="working")], connect=mismatch)
        self.assertEqual(self.deliver(fake, oldest_age_sec=hc_transport.WORKING_MAX_DEFER_SECONDS).status, "busy")

    def test_a_reply_to_another_request_is_never_a_delivery(self):
        for label, rid in (("other id", 2), ("string id", "1"), ("no id", None), ("bool id", True),
                           ("float id", 1.0)):
            with self.subTest(reply=label):
                body = {"jsonrpc": "2.0", "result": {}} if rid is None else {"jsonrpc": "2.0", "id": rid, "result": {}}
                self.assertEqual(self.reply(body), "uncertain")

    def reply(self, body):
        fake = FakeHC([self.term()], connect=lambda req: SimpleNamespace(
            returncode=0, stdout=json.dumps(body) + "\n", stderr=""))
        status = self.deliver(fake).status
        self.assertEqual(len(fake.sends), 1)
        return status

    def test_a_malformed_or_foreign_envelope_is_held_never_retried(self):
        mismatch = {"message": "status mismatch", "data": {"kind": "status_mismatch"}}
        # The same status_mismatch is a retry only when it answers this request.
        self.assertEqual(self.reply({"jsonrpc": "2.0", "id": 1, "error": mismatch}), "busy")
        for label, body in (
            ("error for another id", {"jsonrpc": "2.0", "id": 2, "error": mismatch}),
            ("error with a float id", {"jsonrpc": "2.0", "id": 1.0, "error": mismatch}),
            ("error with no id", {"jsonrpc": "2.0", "error": mismatch}),
            ("both result and error", {"jsonrpc": "2.0", "id": 1, "result": {}, "error": mismatch}),
            ("neither result nor error", {"jsonrpc": "2.0", "id": 1}),
            ("error is not an object", {"jsonrpc": "2.0", "id": 1, "error": "status_mismatch"}),
            ("not an object", [1]),
        ):
            with self.subTest(reply=label):
                self.assertEqual(self.reply(body), "uncertain")


class HiddenCodex:
    """A fake /proc and install folder for a Codex that hides its executable (PR_SET_DUMPABLE=0), and hc's report of it:
    a pid and a launch argv, no foreground. Tests change one fact at a time."""

    PID = 4242

    def __init__(self, test, *, name="ops-orchestrator"):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.install = self.base / "install"
        self.exe = self.program(self.install / "0.177.3/bin/codex")
        self.name = name
        self.exe_links = {}  # pid -> a readable /proc/<pid>/exe target, else EACCES
        self.process()
        readlink = os.readlink

        def fake_readlink(path, *args, **kwargs):
            p = Path(os.fsdecode(path))
            if p.name == "exe" and p.parent.parent == self.base / "proc":
                if p.parent.name in self.exe_links:
                    return self.exe_links[p.parent.name]
                raise PermissionError(errno.EACCES, "Permission denied", str(p))
            return readlink(path, *args, **kwargs)

        for patcher in (mock.patch.object(hc_transport, "PROC_BACKEND", "procfs"),
                        mock.patch.object(hc_transport, "PROC_ROOT", self.base / "proc"),
                        mock.patch.object(hc_transport.os, "readlink", fake_readlink)):
            patcher.start()
            test.addCleanup(patcher.stop)

    @staticmethod
    def program(path, mode=0o755):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"binary")
        path.chmod(mode)
        return path

    def process(self, *, pid=PID, uids=None, pgrp=PID, tpgid=PID, start="777", comm="codex", argv0=None):
        proc = self.base / "proc" / str(pid)
        proc.mkdir(parents=True, exist_ok=True)
        me = os.getuid()
        (proc / "status").write_text("Name:\tcodex\nUid:\t" + "\t".join(map(str, uids or (me,) * 4)) + "\n")
        rest = ["S", "1", pgrp, pgrp, "34816", tpgid, *["0"] * 13, start, "0"]
        (proc / "stat").write_text(f"{pid} ({comm}) " + " ".join(map(str, rest)) + "\n")
        (proc / "comm").write_text(comm + "\n")
        (proc / "cmdline").write_bytes((str(self.exe) if argv0 is None else argv0).encode() + b"\0-m\0gpt\0")

    def term(self, *, state="done", **fields):
        term = copy.deepcopy(FIXTURE)
        term.update(name=self.name, pid=self.PID, foreground=None, status={"app": "codex", "state": state, "msg": ""},
                    argv=["/usr/bin/env", "-u", "OPENAI_API_KEY", "-i", "--", "LANG=C", str(self.exe), "-m", "gpt"])
        term.update(fields)
        return term

    def transport(self, *, single_user=False, **kw):
        kw.setdefault("local_exe_prefixes", {"codex": (self.install,)})
        return hc_transport.HCTransport(single_user=single_user, verify_local_exe=not single_user,
                                        trusted_root_prefix=kw.pop("trusted_root_prefix", ""), **kw)


class HiddenCodexTests(unittest.TestCase):
    """hc reports no foreground for a Codex that hides its executable. Unknown is never accepted: the terminal's own
    process must prove itself, or nothing is sent."""

    def setUp(self):
        self.codex = HiddenCodex(self)

    def deliver(self, transport, *terms):
        fake = FakeHC(terms)
        with mock.patch.object(hc_transport.subprocess, "run", fake):
            return transport.deliver(LOCAL, "ops-orchestrator", "Check the queue"), fake

    def refused(self, reason, *, single_user=False, transport=None, **fields):
        transport = transport or self.codex.transport(single_user=single_user)
        result, fake = self.deliver(transport, self.codex.term(**fields))
        self.assertEqual((result.status, fake.sends), ("error", []))
        self.assertIn(reason, result.detail)
        with mock.patch.object(hc_transport.subprocess, "run", FakeHC([self.codex.term(**fields)])):
            self.assertFalse(transport.probe(LOCAL, "ops-orchestrator").reachable)

    def test_probe_guard_and_delivery_accept_a_proven_codex(self):
        st = self.codex.exe.stat()
        for single_user, exe in ((False, (str(self.codex.exe), (st.st_dev, st.st_ino))), (True, (None, None))):
            for state in ("done", "idle"):
                with self.subTest(single_user=single_user, state=state):
                    transport = self.codex.transport(single_user=single_user)
                    term = self.codex.term(state=state)
                    with mock.patch.object(hc_transport.subprocess, "run", FakeHC([term])):
                        result = transport.probe(LOCAL, "ops-orchestrator")
                        found = steer_guards.verified_local(transport, "ops-orchestrator",
                                                            {"address": "t1", "app": "codex", "state": state})
                    self.assertEqual((result.reachable, result.ready, result.status), (True, True, "ready"))
                    ident = result.identity
                    self.assertEqual((ident.app, ident.pid, ident.process_start, ident.exe_path, ident.exe_id),
                                     ("codex", 4242, "777", *exe))
                    self.assertEqual(found, {"address": "t1", "app": "codex", "pid": 4242, "start": "777", "created_ms": 0})
                    sent, fake = self.deliver(transport, term)
                    self.assertEqual(sent, ("delivered", "t1"))
                    self.assertEqual(fake.gets, ["ops-orchestrator", "t1"], "verified again just before the send")
                    self.assertEqual(len(fake.sends), 1)

    def test_readiness_still_applies(self):
        for state, want in (("working", "busy"), ("blocked", "error")):
            with self.subTest(state=state):
                result, fake = self.deliver(self.codex.transport(), self.codex.term(state=state))
                self.assertEqual((result.status, fake.sends), (want, []))

    def test_a_process_that_is_not_a_hidden_foreground_codex_of_ours_is_refused(self):
        me, other = os.getuid(), os.getuid() + 1
        cases = (
            ("foreign uid", "uid check failed", dict(uids=(other,) * 4)),
            ("setuid effective", "uid check failed", dict(uids=(me, 0, me, me))),
            ("setuid saved", "uid check failed", dict(uids=(me, me, 0, me))),
            ("foreign real", "uid check failed", dict(uids=(other, me, me, me))),
            ("foreground shell", "not the terminal's foreground", dict(tpgid=5151)),
            ("no terminal", "not the terminal's foreground", dict(tpgid=-1)),
            ("no group", "not the terminal's foreground", dict(pgrp=0, tpgid=0)),
            ("wrong comm", "not named codex", dict(comm="bash")),
            ("longer comm", "not named codex", dict(comm="codex-helper")),
            ("wrong argv0", "not named codex", dict(argv0="/bin/bash")),
            ("similar argv0", "not named codex", dict(argv0="/x/codex.sh")),
            ("empty argv0", "not named codex", dict(argv0="")),
        )
        for single_user in (False, True):
            for label, reason, facts in cases:
                with self.subTest(case=label, single_user=single_user):
                    self.codex.process(**facts)
                    self.refused(reason, single_user=single_user)

    def test_only_a_permission_error_means_hidden(self):
        self.codex.exe_links["4242"] = str(self.codex.exe)
        for single_user in (False, True):
            self.refused("executable is not hidden", single_user=single_user)
        self.codex.exe_links.clear()
        for err in (errno.ENOENT, errno.EPERM):
            with mock.patch.object(hc_transport.os, "readlink", side_effect=OSError(err, "x")):
                self.assertEqual(hc_transport._hidden_codex_proc(4242), (None, "executable unreadable"))
        shutil.rmtree(self.codex.base / "proc/4242")
        self.refused("process unreadable")

    def test_only_codex_with_no_reported_foreground_takes_the_fallback(self):
        proof = mock.patch.object(hc_transport, "_hidden_codex_proc", side_effect=AssertionError("fallback used"))
        with proof:
            for app in ("claude-code", "antigravity"):
                self.refused("unverified foreground=unknown", status={"app": app, "state": "done"})
            for foreground in ({"name": "bash", "pid": 4242}, {"name": "", "pid": 4242}, {"name": "bash"}, "bash", []):
                for single_user in (False, True):
                    with self.subTest(foreground=foreground, single_user=single_user):
                        self.refused("unverified foreground=", single_user=single_user, foreground=foreground)
            for pid in (None, 0, 1, -5, True, "4242", 4242.0):
                with self.subTest(pid=pid):
                    self.refused("unverified foreground=unknown", pid=pid)
            self.refused("unverified foreground=unknown", transport=self.codex.transport(verify_local_proc=False))
            with mock.patch.object(hc_transport, "PROC_BACKEND", "libproc"):
                self.refused("unverified foreground=unknown")

    def test_a_multi_user_install_proves_the_launched_binary(self):
        outside = self.codex.program(self.codex.base / "elsewhere/codex")
        writable = self.codex.program(self.codex.install / "0.177.4/bin/codex", mode=0o757)
        plain = self.codex.program(self.codex.install / "0.177.5/bin/codex", mode=0o644)
        renamed = self.codex.program(self.codex.install / "other")
        alias = self.codex.base / "codex"
        alias.symlink_to(renamed)
        prefix = "executable failed verification for codex: "
        for label, exe, reason in (("outside", outside, hc_transport.EXE_OUTSIDE_ROOTS),
                                   ("world-writable", writable, "executable is world-writable"),
                                   ("not executable", plain, "executable is not a regular executable file"),
                                   ("another program", alias, "executable name is not codex"),
                                   ("missing", self.codex.install / "gone/codex", "executable unreadable")):
            with self.subTest(binary=label):
                self.codex.process(argv0=str(exe))
                self.refused(prefix + reason, argv=["env", str(exe)])
        self.codex.process()
        if os.getuid() != 0:
            self.refused(prefix + "executable under the trusted root must be root's",
                         transport=self.codex.transport(trusted_root_prefix=str(self.codex.base)))

    def test_the_launch_command_must_name_the_running_binary(self):
        exe, other = str(self.codex.exe), str(self.codex.program(self.codex.install / "0.170.0/bin/codex"))
        reason = "launch command does not name the running executable"
        for argv in (["/bin/bash"], ["codex"], [other], ["env", other], ["env", "-S", exe], ["env", "--split-string", exe],
                     ["env", "-u"], ["env"], [], None, exe, ["/bin/sh", "-c", exe], [exe, 7]):
            with self.subTest(argv=argv):
                self.refused(reason, argv=argv)
        self.codex.process(argv0="codex")
        for argv in (["codex"], [exe]):  # a bare name proves no file
            self.refused(reason, argv=argv)
        self.codex.process()
        for argv in ([exe], ["env", exe], ["env", "A=b", "C=", exe], ["/usr/bin/env", "-u", "A", "--", exe]):
            with self.subTest(argv=argv):
                self.assertEqual(self.deliver(self.codex.transport(), self.codex.term(argv=argv))[0].status, "delivered")
        link = self.codex.base / "bin/codex"
        link.parent.mkdir()
        link.symlink_to(self.codex.exe)  # another path to the very same file
        self.assertEqual(self.deliver(self.codex.transport(), self.codex.term(argv=[str(link)]))[0].status, "delivered")

    def test_a_process_that_changes_during_the_check_is_refused(self):
        real = hc_transport._hidden_codex_proc
        for label, change in (("pid reuse", lambda: self.codex.process(start="778")),
                              ("foreground shell", lambda: self.codex.process(tpgid=5151)),
                              ("new program", lambda: self.codex.exe_links.update({"4242": "/bin/bash"}))):
            with self.subTest(change=label):
                self.codex.process()
                self.codex.exe_links.clear()

                def once(pid):
                    seen = real(pid)
                    change()
                    return seen
                with mock.patch.object(hc_transport, "_hidden_codex_proc", side_effect=once):
                    binding, err = self.codex.transport()._verify_local_term("ops-orchestrator", self.codex.term(),
                                                                             oldest_age_sec=0)
                self.assertIsNone(binding)
                self.assertEqual(err, ("error", "foreground pid 4242 changed during verification"))

    def test_a_swap_between_the_check_and_the_send_is_refused(self):
        self.codex.process(pid=5151, pgrp=5151, tpgid=5151)
        term = self.codex.term()
        shell = self.codex.term(foreground={"name": "bash", "pid": 5151, "argv": ["bash"], "cwd": "/tmp"})
        cases = (
            ("pid reuse", term, dict(start="778"), "busy", "binding changed before send"),
            ("shell unseen by hc", term, dict(tpgid=5151), "error", "not the terminal's foreground"),
            ("shell reported by hc", shell, {}, "error", "unverified foreground=bash"),
            ("other process", self.codex.term(pid=5151), {}, "busy", "binding changed before send"),
        )
        for single_user in (False, True):
            for label, fresh, facts, status, reason in cases:
                with self.subTest(swap=label, single_user=single_user):
                    self.codex.process()
                    fake = FakeHC([term, fresh])

                    def run(argv, **kwargs):
                        if argv[1] == "get" and fake.gets:
                            self.codex.process(**facts)
                        return fake(argv, **kwargs)
                    with mock.patch.object(hc_transport.subprocess, "run", run):
                        result = self.codex.transport(single_user=single_user).deliver(LOCAL, "ops-orchestrator", "x")
                    self.assertEqual((result.status, fake.sends), (status, []))
                    self.assertIn(reason, result.detail)


@requires_procfs_exe
class HiddenCodexProcessTests(unittest.TestCase):
    """The same proof against real processes and the real /proc."""

    @classmethod
    def setUpClass(cls):
        compiler = shutil.which("cc")
        if not compiler:
            raise unittest.SkipTest("the hidden agent fixture needs a C compiler")
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.install = Path(tmp.name).resolve()
        cls.exe = cls.install / "codex"
        subprocess.run([compiler, "-x", "c", "-o", str(cls.exe), "-"], check=True, capture_output=True, text=True,
                       input="#include <sys/prctl.h>\n#include <unistd.h>\n"
                             "int main(int c, char **v) { if (c < 2) prctl(PR_SET_DUMPABLE, 0); write(1, \"up\", 2);"
                             " for (;;) pause(); }\n")
        cls.exe.chmod(0o755)

    def spawn(self, *argv):
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.execv(argv[0], argv)
            finally:
                os._exit(127)

        def stop():
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            os.close(fd)
        self.addCleanup(stop)
        self.assertEqual(os.read(fd, 2), b"up")
        return pid

    def verify(self, pid, argv, single_user=False):
        term = copy.deepcopy(FIXTURE)
        term.update(pid=pid, argv=list(argv), foreground=None, status={"app": "codex", "state": "done"})
        transport = hc_transport.HCTransport(single_user=single_user, verify_local_exe=not single_user,
                                             local_exe_prefixes={"codex": (self.install,)}, trusted_root_prefix="")
        return transport._verify_local_term("ops-orchestrator", term, oldest_age_sec=0)

    def test_a_real_hidden_process_passes_and_a_readable_or_background_one_does_not(self):
        launch = ("/usr/bin/env", "-u", "OPENAI_API_KEY", str(self.exe))
        pid = self.spawn(*launch)
        try:
            os.readlink(f"/proc/{pid}/exe")
        except PermissionError:
            pass
        else:
            self.skipTest("this user can read a non-dumpable process")
        start = hc_transport._proc_uid_and_start(pid)[1]
        self.assertEqual(self.verify(pid, launch)[0][:4], ("t1", pid, start, str(self.exe)))
        self.assertEqual(self.verify(pid, launch, single_user=True)[0][:4], ("t1", pid, start, None))
        readable = self.spawn(str(self.exe), "readable")
        self.assertIn("executable is not hidden", self.verify(readable, [str(self.exe)])[1][1])
        background = subprocess.Popen([str(self.exe)], stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(lambda: (background.kill(), background.wait(timeout=5), background.stdout.close()))
        self.assertEqual(background.stdout.read(2), b"up")
        self.assertIn("not the terminal's foreground", self.verify(background.pid, [str(self.exe)])[1][1])


class GateRouteTests(unittest.TestCase):
    CFG = {"platform_socket": "fixture.sock", "agent_uid": 4242}

    def setUp(self):
        self.transport = hc_transport.HCTransport(single_user=False)
        self.transport.use_gate_socket = True  # test isolation turns it off; every gate call here is faked
        self.calls = []
        self.prompt_params = []
        self.state = "idle"
        self.ping_reply = {"result": {"type": "pong", "gate": "hc-platform-gate", "backend": "hc"}}
        self.prompt_reply = {"result": {"type": "agent_prompted", "agent": {"name": "worker", "pane_id": "p7", "agent": "claude", "agent_status": "working"}}}
        for name, value in (("_load_gate_business_cfg", lambda owner: dict(self.CFG)),
                            ("_call_platform_socket", self.gate)):
            patch = mock.patch.object(hc_transport, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def gate(self, cfg, method, params, timeout=30.0):
        self.calls.append(method)
        if method == "ping":
            return self.ping_reply
        if method == "agent.get":
            if hasattr(self, "get_reply"):
                return self.get_reply
            name = getattr(self, "agent_name", "worker")
            return {"result": {"agent": {"name": name, "agent_status": self.state, "agent": "claude", "pane_id": "p7"}}}
        self.prompt_params.append(dict(params))
        return self.prompt_reply

    def test_gate_probe_separates_reachable_from_ready(self):
        self.assertFalse(hc_transport.routes_to_local_hc(REMOTE, False))
        ready = self.transport.probe(REMOTE, "worker")
        self.assertEqual((ready.route, ready.reachable, ready.ready, ready.status), ("gate", True, True, "ready"))
        self.assertEqual((ready.identity.address, ready.identity.app, ready.identity.pid), ("p7", "claude", None))
        self.state = "blocked"
        blocked = self.transport.probe(REMOTE, "worker")
        self.assertEqual((blocked.reachable, blocked.ready, blocked.status), (True, False, "busy"))
        self.assertNotIn("agent.prompt", self.calls, "a probe never sends")

    def test_gate_probe_and_deliver_refuse_malformed_envelopes_and_empty_ping(self):
        # Malformed ping envelopes and unrecognized/empty ping results
        for label, ping in (
            ("list ping", ["bad"]),
            ("string ping error", {"error": "ping failed"}),
            ("empty ping result", {"result": {}}),
            ("bare pong without backend", {"result": {"type": "pong"}}),
            ("unknown gate", {"result": {"type": "pong", "gate": "other"}}),
        ):
            with self.subTest(case=label):
                self.calls.clear()
                self.ping_reply = ping
                res = self.transport.probe(REMOTE, "worker")
                self.assertEqual((res.route, res.reachable, res.ready, res.status, res.identity),
                                 ("gate", False, False, "error", None))
                deliv = self.transport.deliver(REMOTE, "worker", "hello")
                self.assertEqual(deliv.status, "error")
                self.assertNotIn("agent.prompt", self.calls)

        # Restore genuine HC ping and test malformed agent.get envelopes
        self.ping_reply = {"result": {"type": "pong", "gate": "hc-platform-gate", "backend": "hc"}}
        for label, get_reply in (
            ("list get", ["bad"]),
            ("string get error", {"error": "get failed"}),
        ):
            with self.subTest(case=label):
                self.calls.clear()
                self.get_reply = get_reply
                res = self.transport.probe(REMOTE, "worker")
                self.assertEqual((res.route, res.reachable, res.ready, res.status, res.identity),
                                 ("gate", False, False, "error", None))
                deliv = self.transport.deliver(REMOTE, "worker", "hello")
                self.assertEqual(deliv.status, "error")
                self.assertNotIn("agent.prompt", self.calls)

    def test_gate_accepts_both_hc_and_legacy_pong_shapes(self):
        # HC gate pins expected_addr + allowed_states
        self.ping_reply = {"result": {"type": "pong", "gate": "hc-platform-gate", "backend": "hc"}}
        self.assertEqual(self.transport.probe(REMOTE, "worker").ready, True)
        self.assertEqual(self.transport.deliver(REMOTE, "worker", "hello").status, "delivered")
        self.assertEqual(self.prompt_params[-1]["expected_addr"], "p7")
        self.assertEqual(self.prompt_params[-1]["allowed_states"], ["idle", "done"])
        # Legacy platform-gate uses strict {target, text}
        self.ping_reply = {"result": {"type": "pong", "gate": "platform-gate"}}
        self.assertEqual(self.transport.probe(REMOTE, "worker").ready, True)
        self.assertEqual(self.transport.deliver(REMOTE, "worker", "hello").status, "delivered")
        self.assertEqual(self.prompt_params[-1], {"target": "worker", "text": "hello"})

    def test_gate_probe_refuses_incomplete_mismatched_finished_or_malformed_records(self):
        base = {"name": "worker", "agent_status": "idle", "agent": "claude", "pane_id": "p7"}
        bad_replies = {
            "empty agent": {"result": {"agent": {}}},
            "list agent": {"result": {"agent": ["bad"]}},
            "non-dict result": {"result": ["bad"]},
            "wrong name": {"result": {"agent": {**base, "name": "other-worker"}}},
            "missing name": {"result": {"agent": {k: v for k, v in base.items() if k != "name"}}},
            "finished": {"result": {"agent": {**base, "agent_status": "finished"}}},
            "missing state": {"result": {"agent": {k: v for k, v in base.items() if k != "agent_status"}}},
            "missing address": {"result": {"agent": {**base, "pane_id": ""}}},
            "missing app": {"result": {"agent": {**base, "agent": ""}}},
        }
        for label, reply in bad_replies.items():
            with self.subTest(case=label):
                self.get_reply = reply
                res = self.transport.probe(REMOTE, "worker")
                self.assertEqual((res.route, res.reachable, res.ready, res.status, res.identity),
                                 ("gate", False, False, "error", None))
        # Running (unclassified live shell) is reachable but not ready
        self.get_reply = {"result": {"agent": {**base, "agent_status": "running"}}}
        running = self.transport.probe(REMOTE, "worker")
        self.assertEqual((running.reachable, running.ready, running.status), (True, False, "busy"))
        self.assertNotIn("agent.prompt", self.calls)

    def test_gate_send_is_pinned_to_the_checked_pane_and_states(self):
        self.assertEqual(self.transport.deliver(REMOTE, "worker", "hello"), ("delivered", "worker"))
        self.assertEqual(self.calls, ["ping", "agent.get", "agent.prompt"])

    def test_ambiguous_gate_send_stays_uncertain_and_refusals_are_busy(self):
        for reply, status in (
            (None, "uncertain"),
            (["bad"], "uncertain"),
            ({}, "uncertain"),
            ({"result": None}, "uncertain"),
            ({"result": {"type": "agent_prompt_unknown", "agent": {}}}, "uncertain"),
            ({"result": {"type": "agent_prompted"}, "error": {"code": "gate_denied"}}, "uncertain"),
            ({"error": "string error"}, "uncertain"),
            ({"error": {"message": "missing code"}}, "uncertain"),
            ({"error": {"code": "unknown_post_dispatch", "message": "weird"}}, "uncertain"),
            ({"error": {"code": "gate_uncertain", "message": "lost"}}, "uncertain"),
            ({"error": {"code": "gate_timeout", "message": "slow"}}, "uncertain"),
            ({"error": {"code": "gate_upstream", "message": "bad"}}, "uncertain"),
            ({"error": {"code": "not_idle", "message": "agent busy"}}, "busy"),
            ({"error": {"code": "gate_denied", "message": "nope"}}, "error"),
        ):
            with self.subTest(reply=reply):
                self.prompt_reply = reply
                self.assertEqual(self.transport.deliver(REMOTE, "worker", "hello").status, status)

    # What a gate refuses, spelled out here and not taken from hc_transport, so the two cannot drift together.
    REFUSED = {chr(c) for a, b in ((0x00, 0x08), (0x0B, 0x1F), (0x7F, 0x9F), (0x200B, 0x200F), (0x2028, 0x202E),
                                   (0x2066, 0x2069)) for c in range(a, b + 1)}

    def strict_gate(self, cfg, method, params, timeout=30.0):
        """A gate that refuses a prompt holding any refused character, as the real one does."""
        reply = self.gate(cfg, method, params, timeout)
        if method == "agent.prompt" and self.REFUSED & set(params["text"]):
            return {"error": {"code": "gate_denied", "message": "no control chars except TAB/LF"}}
        return reply

    def test_line_separators_become_newlines_and_refused_characters_are_dropped(self):
        for label, raw, sent in (
            ("line separator", "one\u2028two", "one\ntwo"),
            ("paragraph separator", "one\u2029two", "one\ntwo"),
            ("CRLF is one break", "one\r\ntwo", "one\ntwo"),
            ("lone CR", "one\rtwo", "one\ntwo"),
            ("zero-width space", "one\u200btwo", "onetwo"),
            ("bidi override and isolate", "\u202eone\u202c \u2066two\u2069", "one two"),
            ("C0, DEL and C1", "o\x00n\x1be\x7f \x85t\x9bwo", "one two"),
            ("compound emoji keeps its parts", "\U0001f469\u200d\U0001f4bb", "\U0001f469\U0001f4bb"),
            ("ordinary text", "tab\tline\n\ncaf\u00e9 \u201cquote\u201d \u2026 \u65e5\u672c", None),
        ):
            with self.subTest(case=label):
                self.assertEqual(self.transport.deliver(REMOTE, "worker", raw).status, "delivered")
                self.assertEqual(self.prompt_params[-1]["text"], raw if sent is None else sent)
        everything = "".join(map(chr, range(0x3000)))
        sent = hc_transport.gate_safe_text(everything)
        self.assertFalse(self.REFUSED & set(sent))
        self.assertEqual(set(everything) - set(sent), self.REFUSED, "nothing else is dropped")
        self.assertEqual(len(hc_transport.gate_safe_text(everything)), len(set(everything) - self.REFUSED) + 3,
                         "a CR and the two separators each leave one newline, so text never grows")

    def test_rows_queued_with_refused_characters_drain_and_keep_their_stored_text(self):
        owner = next(k for k in desk_d.OWNERS if k != LOCAL)
        self.agent_name = target = desk_d.OWNERS[owner][1]
        self.prompt_reply = {"result": {"type": "agent_prompted", "agent": {"name": target, "pane_id": "p7"}}}
        now = [desk_d.utc_now()]
        raw = "first line\u2028second\u2029third \u200b\u202e\x85end"
        for label, rows, attempts in (("one row, already refused before", [raw], 3), ("batched rows", [raw, "plain", raw], 0)):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(hc_transport, "_call_platform_socket", self.strict_gate):
                daemon = desk_d.DeskDaemon(Path(tmp) / "desk.db", transport=self.transport, now_fn=lambda: now[0])
                try:
                    with daemon.conn:
                        daemon.conn.executemany(
                            "INSERT INTO deliveries(owner,target_agent,prompt_text,status,created_at,attempts) "
                            "VALUES (?,?,?,'queued',?,?)",
                            [(owner, target, text, desk_d.iso_utc(now[0]), attempts) for text in rows])
                    daemon.drain_deliveries()
                    stored = daemon.conn.execute("SELECT status, prompt_text FROM deliveries ORDER BY id").fetchall()
                finally:
                    daemon.close()
                self.assertEqual([tuple(row) for row in stored], [("delivered", text) for text in rows])
                self.assertEqual(self.prompt_params[-1]["text"].count("first line\nsecond\nthird end"), rows.count(raw))

    # Joiners that carry meaning (a compound emoji, a Persian word), and separators and CRLF from a pasted note.
    PASTED = "a note \U0001f469\u200d\U0001f4bb \u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645\u2028second\u2029third\r\nfourth"
    PASTED_AT_GATE = "a note \U0001f469\U0001f4bb \u0645\u06cc\u062e\u0648\u0627\u0647\u0645\nsecond\nthird\nfourth"

    def send_operator_message(self, owner, text):
        """Queue an operator message the way the app does, drain it, and return (stored rows, item body, prompts sent)."""
        self.agent_name = target = desk_d.OWNERS[owner][1]
        self.prompt_reply = {"result": {"type": "agent_prompted", "agent": {"name": target, "pane_id": "p7"}}}
        self.prompt_params.clear()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(hc_transport, "_call_platform_socket", self.strict_gate), \
                mock.patch.object(self.transport, "_deliver_local_hc", return_value=("delivered", "t1")) as local:
            daemon = desk_d.DeskDaemon(Path(tmp) / "desk.db", transport=self.transport)
            try:
                code = daemon.submit_pwa_dump(text=f"{owner}: {text}")["routes"][0]["code"]
                queued = [row[0] for row in daemon.conn.execute("SELECT prompt_text FROM deliveries ORDER BY id")]
                daemon.drain_deliveries()
                rows = [tuple(row) for row in daemon.conn.execute("SELECT status, prompt_text FROM deliveries ORDER BY id")]
                body = daemon.conn.execute("SELECT body FROM items WHERE code = ?", (code,)).fetchone()[0]
            finally:
                daemon.close()
        self.assertEqual(rows, [("delivered", prompt) for prompt in queued], "delivery never rewrites the queued text")
        return queued, body, [c.args[1] for c in local.call_args_list], [p["text"] for p in self.prompt_params]

    def test_the_local_route_and_the_queue_keep_joiners_and_separators(self):
        queued, body, to_local, to_gate = self.send_operator_message(LOCAL, self.PASTED)
        self.assertEqual((body, to_local, to_gate), (self.PASTED, queued, []))
        self.assertIn(self.PASTED, queued[0])

    def test_the_gate_route_changes_only_the_text_it_sends(self):
        owner = next(k for k in desk_d.OWNERS if k != LOCAL)
        queued, body, to_local, to_gate = self.send_operator_message(owner, self.PASTED)
        self.assertEqual((body, to_local, len(to_gate)), (self.PASTED, [], 1))
        self.assertIn(self.PASTED, queued[0])
        self.assertIn(self.PASTED_AT_GATE, to_gate[0])

    def test_a_long_pasted_message_arrives_whole_within_the_limit_on_both_routes(self):
        words = [f"w{n}\u200d\U0001f4bb" for n in range(1500)]
        text = "".join(w + ("\u2028" if n % 9 == 0 else "\r\n" if n % 9 == 4 else " ") for n, w in enumerate(words)).strip()
        for owner in (LOCAL, next(k for k in desk_d.OWNERS if k != LOCAL)):
            with self.subTest(route="local" if owner == LOCAL else "gate"):
                queued, body, to_local, to_gate = self.send_operator_message(owner, text)
                sent = to_local or to_gate
                self.assertGreater(len(sent), 2)
                self.assertEqual(len(sent), len(queued))
                self.assertLessEqual(max(map(len, sent)), desk_d.MAX_GATE_PROMPT_CHARS)
                expected = words if owner == LOCAL else [w.replace("\u200d", "") for w in words]
                arrived = [w for part in sent for w in part.split() if w.endswith("\U0001f4bb")]
                self.assertEqual(arrived, expected, "every word, once and in order")

    def test_queue_holds_ambiguous_gate_prompt_replies_across_two_drains(self):
        remote_owner = next(k for k in desk_d.OWNERS if k != LOCAL)
        remote_target = desk_d.OWNERS[remote_owner][1]
        self.agent_name = remote_target
        good_ack = {"result": {"type": "agent_prompted", "agent": {"name": remote_target, "pane_id": "p7", "agent": "claude", "agent_status": "working"}}}
        cases = (
            ("string error", {"error": "string error"}, "uncertain", 1),
            ("legacy agent_prompt_unknown", {"result": {"type": "agent_prompt_unknown", "agent": {}}}, "uncertain", 1),
            ("null result", {"result": None}, "uncertain", 1),
            ("contradictory result+error", {"result": {"type": "agent_prompted"}, "error": {"code": "gate_denied"}}, "uncertain", 1),
            ("HC wrong pane_id", {"result": {"type": "agent_prompted", "agent": {"name": remote_target, "pane_id": "p8", "agent": "claude", "agent_status": "working"}}}, "uncertain", 1),
            ("HC missing pane_id", {"result": {"type": "agent_prompted", "agent": {"name": remote_target, "agent": "claude", "agent_status": "working"}}}, "uncertain", 1),
            ("HC missing agent", {"result": {"type": "agent_prompted"}}, "uncertain", 1),
            ("confirmed success", good_ack, "delivered", 1),
            ("definite refusal retries", {"error": {"code": "gate_denied", "message": "nope"}}, "queued", 2),
        )
        for label, prompt_reply, expected_status, expected_prompts in cases:
            with self.subTest(case=label):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                now = [desk_d.utc_now()]
                self.calls.clear()
                self.prompt_params.clear()
                self.prompt_reply = prompt_reply
                daemon = desk_d.DeskDaemon(Path(tmp.name) / "desk.db", transport=self.transport, now_fn=lambda: now[0])
                self.addCleanup(daemon.close)
                with daemon.conn:
                    daemon.conn.execute(
                        "INSERT INTO deliveries(owner,target_agent,prompt_text,status,created_at) VALUES (?,?,?,'queued',?)",
                        (remote_owner, remote_target, "One prompt only", desk_d.iso_utc(now[0])),
                    )
                daemon.drain_deliveries()
                now[0] += dt.timedelta(seconds=desk_d.RETRY_BACKOFF_SECONDS + 5)
                daemon.drain_deliveries()
                row = daemon.conn.execute("SELECT status FROM deliveries").fetchone()
                self.assertEqual(row[0], expected_status)
                self.assertEqual(len(self.prompt_params), expected_prompts)


@unittest.skipUnless(sys.platform in ("linux", "darwin"), "reads the peer uid with SO_PEERCRED or LOCAL_PEERCRED")
class PeerCredentialTests(unittest.TestCase):
    """A real Unix socket: the gate's peer UID is checked before a single request byte is written."""

    def serve(self, reply):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "gate.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        server.listen(1)
        self.addCleanup(server.close)
        received = []

        def run():
            conn, _ = server.accept()
            with conn:
                line = conn.makefile("rb").readline()
                received.append(line)
                if line:
                    conn.sendall(json.dumps(reply).encode() + b"\n")
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return path, received, thread

    def call(self, cfg, method="agent.prompt", params=None):
        with mock.patch.object(steer_paths, "ISOLATE_AGENTS", False):
            return hc_transport._call_platform_socket(cfg, method, params or {"text": "private"}, timeout=5)

    def test_wrong_peer_uid_gets_no_request(self):
        path, received, thread = self.serve({"result": {}})
        reply = self.call({"platform_socket": path, "agent_uid": os.getuid() + 1})
        thread.join(timeout=5)
        self.assertEqual(reply["error"]["code"], "gate_foreign_server")
        self.assertEqual(received, [b""])

    def test_matching_peer_uid_is_answered(self):
        path, received, thread = self.serve({"result": {"pong": True}})
        self.assertEqual(self.call({"platform_socket": path, "agent_uid": os.getuid()}, "ping", {}),
                         {"result": {"pong": True}})
        thread.join(timeout=5)
        self.assertEqual(json.loads(received[0])["method"], "ping")

    def test_wrong_peer_makes_the_route_unreachable(self):
        path, received, thread = self.serve({"result": {}})
        transport = hc_transport.HCTransport(single_user=False)
        transport.use_gate_socket = True  # test isolation turns it off; the socket here is a local fixture
        with mock.patch.object(hc_transport, "_load_gate_business_cfg",
                               return_value={"platform_socket": path, "agent_uid": os.getuid() + 1}), \
                mock.patch.object(steer_paths, "ISOLATE_AGENTS", False):
            result = transport.probe(REMOTE, "worker")
        thread.join(timeout=5)
        self.assertEqual((result.reachable, result.identity, result.status), (False, None, "error"))
        self.assertIn("socket peer uid", result.detail)
        self.assertEqual(received, [b""])


class FakeFn:
    """A libproc entry point: callable, and takes argtypes/restype like a ctypes function."""

    def __init__(self, fn):
        self.fn = fn
        self.calls = 0

    def __call__(self, *args):
        self.calls += 1
        return self.fn(*args)


class FakeLibproc:
    """proc_pidinfo answering PROC_PIDTBSDINFO from a table. procs[pid] is a list of proc_bsdinfo field dicts, one
    per call (the last repeats), each optionally with "_size" for the byte count the kernel claims."""

    def __init__(self, procs):
        self.procs = {pid: list(recs) for pid, recs in procs.items()}
        self.proc_pidinfo = FakeFn(self._pidinfo)

    def _pidinfo(self, pid, flavor, arg, buf, size):
        assert (flavor, arg, size) == (hc_transport.PROC_PIDTBSDINFO, 0, hc_transport.PROC_BSDINFO_SIZE)
        recs = self.procs.get(pid)
        if not recs:
            return 0
        rec = dict(recs.pop(0) if len(recs) > 1 else recs[0])
        claimed = rec.pop("_size", hc_transport.PROC_BSDINFO_SIZE)
        info = hc_transport.ProcBsdInfo(**rec)
        if claimed > 0:
            ctypes.memmove(buf, ctypes.addressof(info), min(claimed, size))
        return claimed


def bsd(pid, *, uid=None, start=(1_765_000_000, 123_456), **fields):
    uid = os.getuid() if uid is None else uid
    rec = {"pbi_pid": pid, "pbi_uid": uid, "pbi_ruid": uid, "pbi_svuid": uid,
           "pbi_start_tvsec": start[0], "pbi_start_tvusec": start[1], "pbi_comm": b"claude"}
    rec.update(fields)
    return rec


class DarwinLibprocTests(unittest.TestCase):
    """The macOS process check (owner and start time), run on every OS against a fake libproc."""

    PID = 4242

    def use(self, lib):
        for name, value in (("PROC_BACKEND", "libproc"), ("_LIBPROC", lib), ("_LIBPROC_LOADED", True)):
            patch = mock.patch.object(hc_transport, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        return lib

    def test_proc_bsdinfo_layout_matches_the_darwin_header(self):
        # <sys/proc_info.h> on LP64: 12 u32, comm[16], name[32], 5 u32, i32 nice, two u64 start fields.
        self.assertEqual(struct.calcsize("=12I16s32s5Ii2Q"), hc_transport.PROC_BSDINFO_SIZE)
        self.assertEqual(ctypes.sizeof(hc_transport.ProcBsdInfo), 136)
        offsets = {name: getattr(hc_transport.ProcBsdInfo, name).offset
                   for name in ("pbi_pid", "pbi_uid", "pbi_ruid", "pbi_svuid", "pbi_comm", "pbi_name",
                                "pbi_nfiles", "pbi_nice", "pbi_start_tvsec", "pbi_start_tvusec")}
        self.assertEqual(offsets, {"pbi_pid": 12, "pbi_uid": 20, "pbi_ruid": 28, "pbi_svuid": 36, "pbi_comm": 48,
                                   "pbi_name": 64, "pbi_nfiles": 96, "pbi_nice": 116, "pbi_start_tvsec": 120,
                                   "pbi_start_tvusec": 128})

    def test_uid_and_start_come_from_the_kernel_record(self):
        self.use(FakeLibproc({self.PID: [bsd(self.PID)]}))
        self.assertEqual(hc_transport._proc_uid_and_start(self.PID), (os.getuid(), "1765000000.123456"))
        self.assertIsNone(hc_transport._proc_uid_and_start(self.PID + 1), "no such process")

    def test_uid_and_start_fail_closed_on_a_suspect_record(self):
        cases = {
            "another pid's record": bsd(self.PID + 1),
            "short record": {**bsd(self.PID), "_size": 120},
            "oversized record": {**bsd(self.PID), "_size": 200},
            "error": {**bsd(self.PID), "_size": -1},
            "setuid (effective differs)": bsd(self.PID, pbi_uid=0),
            "setuid (saved differs)": bsd(self.PID, pbi_svuid=0),
            "no start time": bsd(self.PID, start=(0, 0)),
            "bad microseconds": bsd(self.PID, start=(1, 1_000_000)),
        }
        for label, rec in cases.items():
            with self.subTest(case=label):
                self.use(FakeLibproc({self.PID: [rec]}))
                self.assertIsNone(hc_transport._proc_uid_and_start(self.PID))

    def test_self_test_refuses_a_libproc_that_misreads_this_process(self):
        me = os.getpid()
        for label, rec, ok in (
            ("matches", bsd(me), True),
            ("wrong pid", bsd(me + 1), False),
            ("wrong uid", bsd(me, uid=os.getuid() + 1), False),
            ("short record", {**bsd(me), "_size": 120}, False),
        ):
            with self.subTest(case=label):
                lib = FakeLibproc({me: [rec]})
                with mock.patch.object(hc_transport, "_LIBPROC_LOADED", False), \
                        mock.patch.object(hc_transport, "_LIBPROC", None), \
                        mock.patch.object(hc_transport.ctypes, "CDLL", return_value=lib) as cdll, \
                        mock.patch.object(hc_transport.os, "geteuid", return_value=os.getuid()):
                    self.assertEqual(hc_transport._load_libproc() is lib, ok)
                    self.assertEqual(hc_transport._load_libproc() is lib, ok, "loaded once, answer kept")
                cdll.assert_called_once_with("/usr/lib/libSystem.B.dylib", use_errno=True)
                self.assertEqual(lib.proc_pidinfo.restype, ctypes.c_int)
        with mock.patch.object(hc_transport, "_LIBPROC_LOADED", False), \
                mock.patch.object(hc_transport.ctypes, "CDLL", side_effect=OSError("no libSystem")):
            self.assertIsNone(hc_transport._load_libproc())

    def test_macos_never_reads_an_executable_or_an_install_folder(self):
        self.use(FakeLibproc({self.PID: [bsd(self.PID)]}))
        self.assertEqual(hc_transport._proc_exe(self.PID), (None, hc_transport.EXE_PROOF_NEEDS_PROCFS))
        self.assertFalse(hc_transport.checks_local_exe(False), "no executable proof off Linux")
        self.assertFalse(hc_transport.HCTransport(single_user=False).verify_local_exe)
        self.assertFalse(hc_transport.HCTransport(single_user=True).verify_local_exe)

    def test_doctor_checks_installer_layouts_only_for_a_multi_user_linux_config(self):
        home = Path(tempfile.gettempdir()) / "doctor-home"
        for system, single_user, want in (("Darwin", True, False), ("Darwin", False, False),
                                          ("Linux", True, False), ("Linux", False, True)):
            with self.subTest(system=system, single_user=single_user):
                env = SimpleNamespace(system=system, paths=SimpleNamespace(home=home))
                cfg = {"runtime": {"single_user": single_user, "local_app_roots": {"codex": ["/opt/codex"]}}}
                transport = steer_setup._doctor_transport(env, cfg)
                self.assertEqual(transport.verify_local_exe, want)
                # One table of install folders, shared with delivery and rescues.
                self.assertEqual((transport.local_exe_prefixes, transport.versioned_exe_roots),
                                 hc_transport.local_exe_roots(home, {"codex": ["/opt/codex"]}))
        self.assertIn(Path("/opt/codex"), transport.local_exe_prefixes["codex"])
        self.assertEqual(hc_transport.local_exe_roots(home)[1],
                         {"claude": (home / ".local/share/claude/versions",)})


class DarwinPeerCredentialTests(unittest.TestCase):
    """LOCAL_PEERCRED's struct xucred, parsed on every OS from fixed bytes."""

    class Sock:
        def __init__(self, raw):
            self.raw = raw
            self.asked = None

        def getsockopt(self, level, name, size):
            self.asked = (level, name, size)
            return self.raw

    def test_xucred_uid_is_read_only_from_a_whole_version_0_record(self):
        good = struct.pack("=IIh2x16I", 0, 501, 1, 20, *([0] * 15))
        self.assertEqual(len(good), hc_transport.XUCRED_SIZE)
        sock = self.Sock(good)
        self.assertEqual(hc_transport._socket_peer_uid(sock, "darwin"), 501)
        self.assertEqual(sock.asked, (0, 1, 76))
        self.assertIsNone(hc_transport._socket_peer_uid(self.Sock(good[:40]), "darwin"))
        self.assertIsNone(hc_transport._socket_peer_uid(self.Sock(struct.pack("=I", 1) + good[4:]), "darwin"))

    def test_os_without_a_peer_uid_fails_closed(self):
        with mock.patch.object(hc_transport.socket, "SO_PEERCRED", None, create=True):
            self.assertIsNone(hc_transport._socket_peer_uid(self.Sock(b""), "freebsd"))
        with mock.patch.object(hc_transport, "_socket_peer_uid", return_value=None), \
                mock.patch.object(steer_paths, "ISOLATE_AGENTS", False), \
                mock.patch.object(hc_transport.socket, "socket") as sock_cls:
            reply = hc_transport._call_platform_socket({"platform_socket": "/x.sock", "agent_uid": 1}, "ping", {})
        self.assertEqual(reply["error"]["code"], "gate_foreign_server")
        sock_cls.return_value.sendall.assert_not_called()


@requires_procfs_exe
class ReplacedExecutableTests(unittest.TestCase):
    """The multi-user executable check on a real running process, through Linux /proc."""

    def test_replaced_executable_while_process_is_alive_is_never_verified_as_replacement(self):
        compiler = shutil.which("cc")
        if not compiler:
            self.skipTest("the agent executable fixture needs a C compiler")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(os.path.realpath(tmp.name)) / "install"
        exe = root / "bin/claude"
        replacement = root / "bin/claude.new"
        exe.parent.mkdir(parents=True)
        src = "#include <unistd.h>\nint main(void) { for (;;) pause(); }\n"
        for target in (exe, replacement):
            subprocess.run([compiler, "-x", "c", "-o", str(target), "-"], check=True, capture_output=True,
                           text=True, input=src)
            target.chmod(0o755)
        st_old = exe.stat()
        st_new = replacement.stat()
        self.assertNotEqual((st_old.st_dev, st_old.st_ino), (st_new.st_dev, st_new.st_ino))
        proc = subprocess.Popen([str(exe)])
        self.addCleanup(lambda: (proc.terminate(), proc.wait(timeout=5)))
        for _ in range(200):
            found, _ = hc_transport._proc_exe(proc.pid)
            if found and os.path.realpath(found[0]) == str(exe):
                break
            threading.Event().wait(0.01)

        def check():
            return hc_transport._check_local_agent_exe(proc.pid, "claude", {"claude": (root,)},
                                                       trusted_root_prefix="", versioned_roots={})

        self.assertEqual(check(), ((str(exe), (st_old.st_dev, st_old.st_ino)), ""))
        os.replace(replacement, exe)
        res, why = check()
        # /proc/<pid>/exe stats the running image itself, never the file now at its path.
        self.assertIsNotNone(res, why)
        self.assertEqual(res[1], (st_old.st_dev, st_old.st_ino))
        self.assertNotEqual(res[1], (st_new.st_dev, st_new.st_ino))


class DaemonHandoffTests(unittest.TestCase):
    def test_uncertain_delivery_is_held_and_never_resent(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        now = [desk_d.utc_now()]
        transport = hc_transport.HCTransport(single_user=True)
        sends = []

        def send(*args, **kwargs):
            sends.append(args)
            return "uncertain", "hc connect send timed out; hold for reconciliation"
        d = desk_d.DeskDaemon(Path(tmp.name) / "desk.db", transport=transport, now_fn=lambda: now[0])
        self.addCleanup(d.close)
        with d.conn:
            d.conn.execute("INSERT INTO deliveries(owner,target_agent,prompt_text,status,created_at) "
                           "VALUES (?,?,?,'queued',?)", (LOCAL, "ops-orchestrator", "Test", desk_d.iso_utc(now[0])))
        with mock.patch.object(transport, "_deliver_local_hc", side_effect=send):
            for _ in range(3):
                d.drain_deliveries()
                now[0] += dt.timedelta(seconds=desk_d.RETRY_BACKOFF_SECONDS + 1)
        self.assertEqual(len(sends), 1)
        self.assertEqual(d.conn.execute("SELECT status FROM deliveries").fetchone()[0], "uncertain")


class CompatibilityTests(unittest.TestCase):
    NAMES = ("HCTransport", "routes_to_local_hc", "sanitize_gate_prompt", "_clean_hc_env", "_proc_uid_and_start",
             "_verify_local_agent_exe", "_versioned_exe_refusal", "_check_local_agent_exe", "_load_gate_business_cfg",
             "_call_platform_socket", "EXE_OUTSIDE_ROOTS", "GATE_POLICY_PATH", "SINGLE_USER_MODE",
             "TRUSTED_ROOT_PREFIX", "BUILTIN_LOCAL_AGENT_EXE_PREFIXES", "DEFAULT_LOCAL_AGENT_EXE_PREFIXES",
             "VERSIONED_LOCAL_AGENT_EXE_ROOTS", "VERSIONED_EXE_BASENAME_RE", "LOCAL_AGENT_EXE_BASENAME_RE",
             "CLAUDE_NATIVE_VERSIONS_ROOT", "SHELL_COMMS", "WORKING_MAX_DEFER_SECONDS", "MAX_GATE_PROMPT_CHARS",
             "_RUNTIME_CFG", "Delivery", "ProbeResult", "AgentIdentity")

    def test_desk_d_names_are_the_transport_objects(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                self.assertIs(getattr(desk_d, name), getattr(hc_transport, name))
        self.assertEqual(desk_d.LOCAL_OWNER, hc_transport.LOCAL_OWNER)

    def test_delivery_is_still_a_status_detail_pair(self):
        status, detail = hc_transport.Delivery("busy", "agent state=working")
        self.assertEqual((status, detail), ("busy", "agent state=working"))
        self.assertEqual(json.dumps(hc_transport.Delivery("delivered", "t1")), '["delivered", "t1"]')
        self.assertEqual(set(hc_transport.DELIVERY_STATUSES), {"delivered", "busy", "uncertain", "error"})

    def test_shared_cli_release_ships_the_transport_and_never_loads_the_daemon(self):
        # steer doctor's route check probes through the transport, so the shared release ships it; the daemon
        # (desk_d) stays out: no shared module imports it at the top level, and importing one never loads it.
        shared = [n for n in steer_setup.SHARED_RELEASE_CLI_FILES if n.endswith(".py")]
        self.assertIn("hc_transport.py", steer_setup.SHARED_RELEASE_CLI_FILES)
        self.assertNotRegex((ROOT / "hc_transport.py").read_text(encoding="utf-8"), r"(?m)^\s*(import|from)\s+desk_d\b")
        with tempfile.TemporaryDirectory() as tmp:
            release = Path(tmp) / "release"
            release.mkdir()
            for name in steer_setup.SHARED_RELEASE_CLI_FILES:
                shutil.copyfile(ROOT / name, release / name)
            # Each module alone; one that needs a module outside the release is reported, never judged here.
            code = ("import importlib, json, sys; sys.path.insert(0, sys.argv[1]); m = sys.argv[2]\n"
                    "try:\n    importlib.import_module(m); missing = ''\n"
                    "except ModuleNotFoundError as exc:\n    missing = exc.name\n"
                    "print(json.dumps([missing, sorted({'desk_d', 'hc_transport'} & set(sys.modules))]))")
            env = {"HOME": tmp, "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "STEER_TEST_ISOLATION": "1"}
            for name in shared:
                with self.subTest(imported=name):
                    proc = subprocess.run([sys.executable, "-I", "-c", code, str(release), name[:-3]], cwd=release,
                                          env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    missing, loaded = json.loads(proc.stdout)
                    self.assertNotIn(missing, ("desk_d", "hc_transport"))
                    self.assertNotIn("desk_d", loaded)


if __name__ == "__main__":
    unittest.main()
