"""The verified delivery transport (hc_transport): probe identity and readiness, refusals, uncertain sends."""
import copy
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import socket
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
    Path("/proc/self/exe").exists(), "the local verifier reads Linux /proc process identity"
)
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
        other_uid = next((int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit() and int(p.name) > 1
                          and (hc_transport._proc_uid_and_start(int(p.name)) or (os.getuid(),))[0] != os.getuid()),
                         None)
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


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "requires Linux SO_PEERCRED")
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
