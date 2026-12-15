"""The verified delivery transport (hc_transport): probe identity and readiness, refusals, uncertain sends."""
import copy
import ctypes
import datetime as dt
import json
import os
from pathlib import Path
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
import steer_setup

requires_proc = unittest.skipUnless(
    hc_transport._proc_uid_and_start(os.getpid()) is not None,
    "the local verifier reads process identity from Linux /proc or macOS libproc",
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


@requires_proc
class LocalRouteTests(unittest.TestCase):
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


def region_vnode(path_or_stat, *, address=0x1_0000_0000, size=0x4000, prot=hc_transport.VM_PROT_EXECUTE | 1,
                 vtype=hc_transport.VREG, **stat_overrides):
    st = path_or_stat if isinstance(path_or_stat, os.stat_result) else os.stat(path_or_stat)
    rec = hc_transport.ProcRegionWithPathInfo()
    rec.prp_prinfo.pri_protection = prot
    rec.prp_prinfo.pri_address = address
    rec.prp_prinfo.pri_size = size
    vst = rec.prp_vip.vip_vi.vi_stat
    vst.vst_dev = stat_overrides.get("vst_dev", st.st_dev & 0xFFFFFFFF)
    vst.vst_mode = stat_overrides.get("vst_mode", st.st_mode & 0xFFFF)
    vst.vst_nlink = stat_overrides.get("vst_nlink", st.st_nlink)
    vst.vst_ino = stat_overrides.get("vst_ino", st.st_ino)
    vst.vst_uid = stat_overrides.get("vst_uid", st.st_uid)
    vst.vst_gid = stat_overrides.get("vst_gid", st.st_gid)
    rec.prp_vip.vip_vi.vi_type = vtype
    if isinstance(path_or_stat, (str, Path)):
        rec.prp_vip.vip_path = os.fsencode(os.path.realpath(path_or_stat))[: hc_transport.MAXPATHLEN - 1]
    return rec


class FakeLibproc:
    """proc_pidinfo/proc_pidpath answering from tables. procs[pid] is a list of proc_bsdinfo field dicts, one per
    call (the last repeats), each optionally with "_size" for the byte count the kernel claims; paths[pid] is the
    executable path bytes; regions[pid] is an optional list of ProcRegionWithPathInfo (defaults to a PAGEZERO +
    live __TEXT region from stat(paths[pid]))."""

    def __init__(self, procs, paths=None, regions=None):
        self.procs = {pid: list(recs) for pid, recs in procs.items()}
        self.paths = dict(paths or {})
        self.regions = None if regions is None else {pid: list(recs) for pid, recs in regions.items()}
        self.proc_pidinfo = FakeFn(self._pidinfo)
        self.proc_pidpath = FakeFn(self._pidpath)

    def _default_regions(self, pid):
        raw = self.paths.get(pid)
        if not raw or b"\0" in raw or not raw.startswith(b"/"):
            return []
        try:
            resolved = Path(os.fsdecode(raw)).resolve(strict=True)
            st = os.stat(resolved)
        except (OSError, RuntimeError, ValueError):
            return []
        pagezero = hc_transport.ProcRegionWithPathInfo()
        pagezero.prp_prinfo.pri_address = 0
        pagezero.prp_prinfo.pri_size = 0x1_0000_0000
        return [pagezero, region_vnode(st)]

    def _pidinfo(self, pid, flavor, arg, buf, size):
        if flavor == hc_transport.PROC_PIDREGIONPATHINFO:
            assert size == hc_transport.PROC_REGIONWITHPATHINFO_SIZE
            recs = self._default_regions(pid) if self.regions is None else self.regions.get(pid, [])
            for rec in recs:
                end = rec.prp_prinfo.pri_address + rec.prp_prinfo.pri_size
                if end > arg or (rec.prp_prinfo.pri_size == 0 and rec.prp_prinfo.pri_address >= arg):
                    claimed = getattr(rec, "_size", hc_transport.PROC_REGIONWITHPATHINFO_SIZE)
                    if claimed > 0:
                        ctypes.memmove(buf, ctypes.addressof(rec), min(claimed, size))
                    return claimed
            return 0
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

    def _pidpath(self, pid, buf, size):
        assert size == hc_transport.PROC_PIDPATHINFO_MAXSIZE
        raw = self.paths.get(pid)
        if raw is None:
            return 0
        ctypes.memmove(buf, raw, len(raw))
        return len(raw)


def bsd(pid, *, uid=None, start=(1_765_000_000, 123_456), **fields):
    uid = os.getuid() if uid is None else uid
    rec = {"pbi_pid": pid, "pbi_uid": uid, "pbi_ruid": uid, "pbi_svuid": uid,
           "pbi_start_tvsec": start[0], "pbi_start_tvusec": start[1], "pbi_comm": b"claude"}
    rec.update(fields)
    return rec


class DarwinLibprocTests(unittest.TestCase):
    """The macOS process checks, run on every OS against a fake libproc: same answers, same refusals as procfs."""

    PID = 4242

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        self.root.chmod(0o755)
        self.install = self.root / "install"
        self.exe = self.make_exe(self.install / "bin/claude")

    def make_exe(self, path, mode=0o755):
        path.parent.mkdir(parents=True, exist_ok=True)
        for folder in (path.parent, *path.parent.parents):
            if folder == self.root:
                break
            folder.chmod(0o755)
        path.write_bytes(b"\xcf\xfa\xed\xfe")
        path.chmod(mode)
        return path

    def use(self, lib):
        for name, value in (("PROC_BACKEND", "libproc"), ("_LIBPROC", lib), ("_LIBPROC_LOADED", True)):
            patch = mock.patch.object(hc_transport, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        return lib

    def check(self, *, roots=None, strict=()):
        return hc_transport._check_local_agent_exe(self.PID, "claude", {"claude": roots or (self.install,)},
                                                   trusted_root_prefix="", versioned_roots={},
                                                   strict_roots=strict)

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

    def test_proc_regionwithpathinfo_layout_matches_the_darwin_header(self):
        # <sys/proc_info.h> on LP64: proc_regioninfo (96) + vnode_info (152) + vip_path[1024] = 1272.
        self.assertEqual(struct.calcsize("=4IQ14I2Q"), hc_transport.PROC_REGIONINFO_SIZE)
        self.assertEqual(struct.calcsize("=IHHQII10qiIII2q"), hc_transport.VINFO_STAT_SIZE)
        self.assertEqual(ctypes.sizeof(hc_transport.ProcRegionWithPathInfo), 1272)
        self.assertEqual(hc_transport.ProcRegionWithPathInfo.prp_vip.offset, 96)
        self.assertEqual(hc_transport.VnodeInfo.vi_type.offset, 136)
        self.assertEqual(hc_transport.VnodeInfoPath.vip_path.offset, 152)

    def test_self_test_refuses_a_libproc_that_misreads_this_process(self):
        me = os.getpid()
        me_exe = os.fsencode(self.exe)
        wrong_vnode = region_vnode(self.exe, vst_ino=self.exe.stat().st_ino + 1)
        for label, rec, paths, regions, ok in (
            ("matches", bsd(me), {me: me_exe}, None, True),
            ("wrong pid", bsd(me + 1), {me: me_exe}, None, False),
            ("wrong uid", bsd(me, uid=os.getuid() + 1), {me: me_exe}, None, False),
            ("missing pidpath", bsd(me), {}, None, False),
            ("mismatched vnode", bsd(me), {me: me_exe}, {me: [wrong_vnode]}, False),
        ):
            with self.subTest(case=label):
                lib = FakeLibproc({me: [rec]}, paths, regions)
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

    def test_executable_in_an_allowed_folder_is_accepted(self):
        lib = self.use(FakeLibproc({self.PID: [bsd(self.PID)]}, {self.PID: os.fsencode(self.exe)}))
        st = self.exe.stat()
        self.assertEqual(self.check(), ((str(self.exe), (st.st_dev, st.st_ino)), ""))
        self.assertEqual(lib.proc_pidpath.calls, 1)
        self.assertGreaterEqual(lib.proc_pidinfo.calls, 2, "pid identity is read before and after the path")

    def test_unreadable_or_malformed_path_is_refused(self):
        for label, raw in (("proc_pidpath fails", None), ("relative", b"bin/claude"),
                           ("embedded nul", os.fsencode(self.exe) + b"\0x"),
                           ("missing file", os.fsencode(self.install / "bin/gone/claude"))):
            with self.subTest(case=label):
                paths = {} if raw is None else {self.PID: raw}
                self.use(FakeLibproc({self.PID: [bsd(self.PID)]}, paths))
                self.assertEqual(self.check(), (None, "executable unreadable"))

    def test_recycled_pid_between_reads_is_refused(self):
        later = bsd(self.PID, start=(1_765_000_999, 0))
        self.use(FakeLibproc({self.PID: [bsd(self.PID), later]}, {self.PID: os.fsencode(self.exe)}))
        self.assertEqual(self.check(), (None, "process changed while its executable was read"))
        self.use(FakeLibproc({}, {self.PID: os.fsencode(self.exe)}))  # gone before its identity could be read
        self.assertEqual(self.check(), (None, "executable unreadable"))

    def test_replaced_or_unlinked_executable_while_process_is_alive_is_refused(self):
        old_vnode = region_vnode(self.exe)
        replacement = self.make_exe(self.install / "bin/claude.new")
        os.replace(replacement, self.exe)  # new inode at the same pathname while the live process maps the old vnode
        self.use(FakeLibproc({self.PID: [bsd(self.PID)]}, {self.PID: os.fsencode(self.exe)},
                             {self.PID: [old_vnode]}))
        self.assertEqual(self.check(), (None, "live executable vnode does not match file on disk"))

        for label, bad_region, expected in (
            ("unlinked live vnode", region_vnode(self.exe, vst_nlink=0),
             "live executable vnode does not match file on disk"),
            ("vnode mode drift", region_vnode(self.exe, vst_mode=0o100777),
             "live executable vnode does not match file on disk"),
            ("vnode uid drift", region_vnode(self.exe, vst_uid=os.getuid() + 1),
             "live executable vnode does not match file on disk"),
            ("no executable region", [region_vnode(self.exe, prot=0)], "live executable vnode unreadable"),
            ("zero-size stalled region", [region_vnode(self.exe, prot=0, size=0)], "live executable vnode unreadable"),
        ):
            with self.subTest(case=label):
                regs = bad_region if isinstance(bad_region, list) else [bad_region]
                self.use(FakeLibproc({self.PID: [bsd(self.PID)]}, {self.PID: os.fsencode(self.exe)},
                                     {self.PID: regs}))
                self.assertEqual(self.check(), (None, expected))

    def test_same_executable_checks_as_linux(self):
        cases = {
            "executable is world-writable": self.make_exe(self.install / "ww/claude", 0o757),
            "executable name is not claude": self.make_exe(self.install / "bin/claude-helper"),
            hc_transport.EXE_OUTSIDE_ROOTS: self.make_exe(self.root / "elsewhere/claude"),
        }
        for why, exe in cases.items():
            with self.subTest(why=why):
                self.use(FakeLibproc({self.PID: [bsd(self.PID)]}, {self.PID: os.fsencode(exe)}))
                self.assertEqual(self.check(), (None, why))

    def test_symlink_out_of_the_allowed_folder_is_refused(self):
        outside = self.make_exe(self.root / "outside/claude")
        link = self.install / "bin/link/claude"
        link.parent.mkdir()
        link.symlink_to(outside)
        self.use(FakeLibproc({self.PID: [bsd(self.PID)]}, {self.PID: os.fsencode(link)}))
        self.assertEqual(self.check(), (None, hc_transport.EXE_OUTSIDE_ROOTS))

    def test_shared_install_folders_need_a_closed_folder_chain(self):
        exe = self.make_exe(self.install / "Cellar/claude/2.0/bin/claude")
        self.use(FakeLibproc({self.PID: [bsd(self.PID)]}, {self.PID: os.fsencode(exe)}))
        self.assertEqual(self.check(strict={self.install})[1], "")
        self.addCleanup(lambda: [f.chmod(0o755) for f in (self.install, exe.parent, exe.parents[2])])
        for folder, mode in ((exe.parent, 0o775), (exe.parents[2], 0o757), (self.install, 0o775)):
            with self.subTest(folder=str(folder.relative_to(self.root)), mode=oct(mode)):
                folder.chmod(mode)
                self.assertEqual(self.check(strict={self.install}),
                                 (None, f"install folder {folder} is group- or world-writable"))
                self.assertEqual(self.check()[1], "", "an operator-configured folder keeps the Linux rule")
                folder.chmod(0o755)
        exe.chmod(0o775)
        self.assertEqual(self.check(strict={self.install}),
                         (None, "executable under a shared install folder is group- or world-writable"))
        exe.chmod(0o755)
        if os.getuid() != 0:
            with mock.patch.object(hc_transport.os, "getuid", return_value=os.getuid() + 1), \
                    mock.patch.object(hc_transport, "_libproc_uid_and_start",
                                      return_value=(os.getuid() + 1, "1.000000")):
                why = self.check(strict={self.install})[1]
            self.assertEqual(why, "executable is owned by another user")

    def test_macos_default_folders_are_strict_and_linux_has_none(self):
        home = Path.home()
        roots = hc_transport.platform_exe_roots(home, "darwin")
        for root in (home / ".local", home / ".npm-global", home / ".nvm", Path("/opt/homebrew"),
                     Path("/usr/local")):
            self.assertIn(root, roots)
        self.assertNotIn(Path("/Applications"), roots, "root:admin 0775 could never pass the strict check")
        self.assertEqual(hc_transport.platform_exe_roots(home, "linux"), ())
        self.assertEqual(hc_transport.STRICT_LOCAL_AGENT_EXE_ROOTS,
                         frozenset(hc_transport.PLATFORM_LOCAL_AGENT_EXE_ROOTS))
        for app, prefixes in hc_transport.DEFAULT_LOCAL_AGENT_EXE_PREFIXES.items():
            self.assertEqual(prefixes[:len(hc_transport.BUILTIN_LOCAL_AGENT_EXE_PREFIXES[app])],
                             hc_transport.BUILTIN_LOCAL_AGENT_EXE_PREFIXES[app], "narrow folders match first")

    def test_doctor_judges_macos_folders_with_the_same_strict_rule(self):
        env = SimpleNamespace(system="Darwin", paths=SimpleNamespace(home=self.root))
        transport = steer_setup._doctor_transport(env, {"runtime": {}})
        self.assertIn(self.root / ".local", transport.local_exe_prefixes["claude"])
        self.assertIn(self.root / ".local", transport.strict_exe_roots)
        env.system = "Linux"
        self.assertEqual(steer_setup._doctor_transport(env, {"runtime": {}}).strict_exe_roots, frozenset())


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


@requires_proc
class StrictRootRealProcessTests(unittest.TestCase):
    """The strict folder chain on a real running process, through this OS's own process reader."""

    def test_group_writable_folder_under_a_strict_root_is_refused(self):
        compiler = shutil.which("cc")
        if not compiler:
            self.skipTest("the agent executable fixture needs a C compiler")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(os.path.realpath(tmp.name)) / "brew"
        exe = root / "bin/claude"
        exe.parent.mkdir(parents=True)
        for folder in (root, exe.parent):
            folder.chmod(0o755)  # whatever the umask
        subprocess.run([compiler, "-x", "c", "-o", str(exe), "-"], check=True, capture_output=True, text=True,
                       input="#include <unistd.h>\nint main(void) { for (;;) pause(); }\n")
        exe.chmod(0o755)
        proc = subprocess.Popen([str(exe)])
        self.addCleanup(lambda: (proc.terminate(), proc.wait(timeout=5)))
        for _ in range(200):  # until the kernel shows the new image
            found, _ = hc_transport._proc_exe(proc.pid)
            if found and os.path.realpath(found[0]) == str(exe):
                break
            threading.Event().wait(0.01)

        def check():
            return hc_transport._check_local_agent_exe(proc.pid, "claude", {"claude": (root,)},
                                                       trusted_root_prefix="", versioned_roots={},
                                                       strict_roots={root})
        self.assertEqual(check()[0][0], str(exe))
        exe.parent.chmod(0o775)
        self.addCleanup(exe.parent.chmod, 0o755)
        self.assertEqual(check(), (None, f"install folder {exe.parent} is group- or world-writable"))

    def test_replaced_executable_while_process_is_alive_is_never_verified_as_replacement(self):
        compiler = shutil.which("cc")
        if not compiler:
            self.skipTest("the agent executable fixture needs a C compiler")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(os.path.realpath(tmp.name)) / "brew"
        exe = root / "bin/claude"
        replacement = root / "bin/claude.new"
        exe.parent.mkdir(parents=True)
        for folder in (root, exe.parent):
            folder.chmod(0o755)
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
                                                       trusted_root_prefix="", versioned_roots={},
                                                       strict_roots={root})

        self.assertEqual(check(), ((str(exe), (st_old.st_dev, st_old.st_ino)), ""))
        os.replace(replacement, exe)
        res, why = check()
        if hc_transport.PROC_BACKEND == "libproc":
            self.assertIsNone(res)
            self.assertEqual(why, "live executable vnode does not match file on disk")
        else:
            self.assertIsNotNone(res)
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
