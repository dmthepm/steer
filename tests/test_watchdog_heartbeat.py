#!/usr/bin/env python3
"""Outage watchdog home side: /api/health readiness, heartbeat sender state, signing interop, skew reporting."""

from __future__ import annotations

import contextlib
import errno
import http.client
import io
import json
import os
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import unittest.mock
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import steer_config
import watchdog_heartbeat as wh

TOKEN = "tok_watchdog_test_0123456789abcdef"
SECRET = "hb-test-secret-0123456789abcdefghijklmnop"
ADMIN = "admin-test-token-0123456789abcdefghijklmno"
T0 = 1_900_000_000


def _write_private(path: Path, text: str, mode: int = 0o600) -> None:
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeTransport:
    """Records requests; answers with scripted (status, body) pairs."""

    def __init__(self, *answers: Tuple[int, Dict[str, Any]] | Exception) -> None:
        self.answers = list(answers)
        self.requests: List[Any] = []
        self.timeouts: List[float] = []
        self.state_seq_at_send: List[Any] = []
        self.state_path: Path = Path("/nonexistent")

    def __call__(self, req, timeout):
        self.requests.append(req)
        self.timeouts.append(timeout)
        if self.state_path.exists():
            self.state_seq_at_send.append(json.loads(self.state_path.read_text())["seq"])
        if not self.answers:
            return 200, {"ok": True, "state": "up"}
        ans = self.answers.pop(0)
        if isinstance(ans, BaseException):
            raise ans
        return ans


class DeckServerMixin:
    def start_deck(self, root: Path) -> str:
        self.app = deck_pwa.DeckApp(
            db_path=root / "desk.db", token=TOKEN, dry_run_deliveries=True,
            config=steer_config.load_steer_config(use_starter_only=True),
        )
        port = _free_port()
        srv = ThreadingHTTPServer(("127.0.0.1", port), deck_pwa.make_handler(self.app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{port}"


class HealthEndpointTests(DeckServerMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.base = self.start_deck(self.root)

    def _get(self, path: str, token: str = TOKEN) -> Tuple[int, bytes]:
        import http.client

        u = urlparse(self.base)
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
        try:
            conn.request("GET", path, headers={"Authorization": f"Bearer {token}"} if token else {})
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def test_health_requires_auth_and_leaks_nothing(self) -> None:
        status, body = self._get("/api/health", token="")
        self.assertEqual(status, 401)
        status, body = self._get("/api/health", token="wrong-token-value")
        self.assertEqual(status, 401)
        status, body = self._get("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True, "db": "ok"}, "no counts, names, paths or versions")

    def test_health_reports_unreadable_db_as_503(self) -> None:
        self.app.db_path = self.root / "missing" / "desk.db"
        status, body = self._get("/api/health")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body), {"ok": False, "db": "error"})

    def test_health_reports_empty_or_uninitialized_db_as_503(self) -> None:
        empty_db = self.root / "empty.db"
        sqlite3.connect(empty_db).close()
        self.app.db_path = empty_db
        status, body = self._get("/api/health")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body), {"ok": False, "db": "error"})

        # Partial schema missing `meta` must also fail closed as 503.
        partial_db = self.root / "partial.db"
        conn = sqlite3.connect(partial_db)
        try:
            conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
            conn.commit()
        finally:
            conn.close()
        self.app.db_path = partial_db
        status, body = self._get("/api/health")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body), {"ok": False, "db": "error"})

    def test_health_check_is_cheap_and_lock_free(self) -> None:
        self.app.health_check()  # warm
        samples = []
        with self.app.lock:  # a wedged app lock must not hide a live, readable deck
            for _ in range(25):
                t = time.perf_counter()
                status, body = self.app.health_check()
                samples.append((time.perf_counter() - t) * 1000)
                self.assertEqual(status, 200)
        samples.sort()
        self.assertLess(samples[len(samples) // 2], 5.0, f"median health_check {samples[len(samples) // 2]:.2f}ms")


class ReadinessCheckTests(DeckServerMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.token_file = self.root / "token"
        _write_private(self.token_file, TOKEN + "\n")

    def _cfg(self, health_url: str) -> Dict[str, Any]:
        return {"health_url": urlparse(health_url), "token_file": self.token_file}

    def test_ready_deck_with_token(self) -> None:
        base = self.start_deck(self.root)
        self.assertEqual(wh.check_readiness(self._cfg(base + "/api/health")), (True, "ok"))

    def test_wrong_token_is_not_ready(self) -> None:
        base = self.start_deck(self.root)
        _write_private(self.token_file, "some-other-token-value")
        self.assertEqual(wh.check_readiness(self._cfg(base + "/api/health")), (False, "health http 401"))

    def test_unreadable_token_file_is_not_ready(self) -> None:
        base = self.start_deck(self.root)
        os.chmod(self.token_file, 0o644)
        self.assertEqual(wh.check_readiness(self._cfg(base + "/api/health")), (False, "deck token unreadable"))

    def test_deck_down_is_not_ready(self) -> None:
        port = _free_port()
        self.assertEqual(wh.check_readiness(self._cfg(f"http://127.0.0.1:{port}/api/health")), (False, "deck not listening"))

    def test_hung_deck_times_out_fast(self) -> None:
        lsock = socket.socket()
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(1)  # accepts the TCP handshake, never answers
        self.addCleanup(lsock.close)
        t = time.monotonic()
        ok, detail = wh.check_readiness(self._cfg(f"http://127.0.0.1:{lsock.getsockname()[1]}/api/health"), timeout=0.3)
        self.assertEqual((ok, detail), (False, "health timeout"))
        self.assertLess(time.monotonic() - t, 2.0)


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sd = Path(self.tmp.name)
        _write_private(self.sd / "watchdog-heartbeat.secret", SECRET)
        self.env = {"STEER_STATE_DIR": str(self.sd), "WATCHDOG_URL": "https://wd.example.workers.dev"}

    def test_defaults_and_secret_file(self) -> None:
        cfg = wh.load_config(self.env)
        self.assertEqual(cfg["host_id"], "home")
        self.assertEqual(cfg["secret"], SECRET)
        self.assertEqual(cfg["health_url"].hostname, "127.0.0.1")
        self.assertEqual(cfg["url"], "https://wd.example.workers.dev")

    def test_env_file_is_read_and_environment_wins(self) -> None:
        _write_private(self.sd / "watchdog.env", "# comment\nWATCHDOG_HOST_ID=lab-box\nWATCHDOG_URL=https://a.example.workers.dev\nUNRELATED=1\n")
        cfg = wh.load_config({"STEER_STATE_DIR": str(self.sd)})
        self.assertEqual(cfg["host_id"], "lab-box")
        self.assertEqual(cfg["url"], "https://a.example.workers.dev")
        cfg = wh.load_config({**self.env, "WATCHDOG_HOST_ID": "other"})
        self.assertEqual(cfg["host_id"], "other")

    def test_rejects_unsafe_configuration(self) -> None:
        bad = [
            {"WATCHDOG_URL": "http://wd.example.workers.dev"},
            {"WATCHDOG_URL": "https://user:pw" + "@" + "wd.example.workers.dev"},
            {"WATCHDOG_URL": "https://wd.example.workers.dev/heartbeat"},
            {"WATCHDOG_URL": ""},
            {"STEER_HEALTH_URL": "http://192.168.1.5:8787/api/health"},
            {"STEER_HEALTH_URL": "https://127.0.0.1:8787/api/health"},
            {"WATCHDOG_HOST_ID": "Home Box"},
            {"WATCHDOG_HEARTBEAT_SECRET": "too-short"},
        ]
        for over in bad:
            with self.subTest(over=over), self.assertRaises(wh.ConfigError):
                wh.load_config({**self.env, **over})

    def test_secret_file_must_be_private(self) -> None:
        os.chmod(self.sd / "watchdog-heartbeat.secret", 0o644)
        with self.assertRaisesRegex(wh.ConfigError, "0600"):
            wh.load_config(self.env)
        os.chmod(self.sd / "watchdog-heartbeat.secret", 0o600)
        (self.sd / "link.secret").symlink_to(self.sd / "watchdog-heartbeat.secret")
        with self.assertRaises(wh.ConfigError):
            wh.load_config({**self.env, "WATCHDOG_HEARTBEAT_SECRET_FILE": str(self.sd / "link.secret")})

    def test_secret_is_never_accepted_on_argv(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            wh.main(["--secret", SECRET])


class SessionStateTests(unittest.TestCase):
    def test_fresh_state_starts_a_random_session(self) -> None:
        s = wh.next_session({}, "kernel-a")
        self.assertEqual(s["seq"], 1)
        self.assertRegex(s["boot_id"], r"^[0-9a-f-]{36}$")
        self.assertNotEqual(s["boot_id"], "kernel-a", "the kernel boot id never leaves the host")
        s2 = wh.next_session(s, "kernel-a")
        self.assertEqual((s2["boot_id"], s2["seq"]), (s["boot_id"], 2))

    def test_reboot_or_lost_state_starts_seq_1_under_a_new_boot_id(self) -> None:
        s = wh.next_session(wh.next_session({}, "kernel-a"), "kernel-a")
        rebooted = wh.next_session(s, "kernel-b")
        self.assertEqual(rebooted["seq"], 1)
        self.assertNotEqual(rebooted["boot_id"], s["boot_id"])
        for corrupt in ({"boot_id": s["boot_id"], "seq": "7"}, {"seq": 7}, {"boot_id": 5, "seq": 1}, {"boot_id": "x", "seq": True}):
            with self.subTest(corrupt=corrupt):
                fresh = wh.next_session(corrupt, "kernel-a")
                self.assertEqual(fresh["seq"], 1)
        # No kernel boot id (macOS): the persisted session simply continues.
        self.assertEqual(wh.next_session({"boot_id": "b", "seq": 41, "kernel_boot_id": None}, None)["seq"], 42)


class SendHeartbeatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sd = Path(self.tmp.name) / "state"
        self.sd.mkdir(mode=0o700)
        _write_private(self.sd / "watchdog-heartbeat.secret", SECRET)
        self.cfg = wh.load_config({"STEER_STATE_DIR": str(self.sd), "WATCHDOG_URL": "https://wd.example.workers.dev"})
        self.clock = [float(T0)]
        self.elapsed = 0.0
        self.delays = []
        self.readiness = unittest.mock.Mock()

    def sleep(self, delay):
        self.delays.append(delay)
        self.elapsed += delay
        self.clock[0] += delay

    def send(self, transport: FakeTransport, deck: Tuple[bool, str] = (True, "ok"), kernel: str = "kernel-a") -> Tuple[int, str]:
        transport.state_path = self.cfg["state_path"]
        self.readiness.return_value = deck
        err = io.StringIO()
        with contextlib.redirect_stderr(err), unittest.mock.patch.object(wh.random, "uniform", return_value=1.0):
            code = wh.send_heartbeat(
                self.cfg, transport=transport, readiness=self.readiness, now=lambda: self.clock[0], boot_id_fn=lambda: kernel,
                monotonic=lambda: self.elapsed, sleep_fn=self.sleep,
            )
        return code, err.getvalue()

    def test_beat_carries_exactly_six_signed_fields(self) -> None:
        tr = FakeTransport()
        code, log = self.send(tr)
        self.assertEqual(code, 0)
        self.assertIn("beat accepted", log)
        req = tr.requests[0]
        self.assertEqual(req.full_url, "https://wd.example.workers.dev/heartbeat")
        self.assertEqual(req.get_header("User-agent"), wh.USER_AGENT)
        self.assertEqual(req.get_method(), "POST")
        body = json.loads(req.data)
        self.assertEqual(sorted(body), ["boot_id", "deck_ok", "host_id", "nonce", "sent_at", "seq"])
        self.assertEqual(body["host_id"], "home")
        self.assertEqual(body["seq"], 1)
        self.assertIs(body["deck_ok"], True)
        self.assertEqual(body["sent_at"], T0)
        self.assertRegex(body["nonce"], r"^[A-Za-z0-9_-]{16,64}$")
        sig = req.get_header("X-watchdog-signature")
        self.assertEqual(sig, wh.sign(SECRET, "POST\n/heartbeat\n", req.data))
        self.assertNotIn(SECRET, req.data.decode())
        self.assertNotIn(SECRET, log)

    def test_seq_is_monotonic_persisted_before_send_and_state_is_0600(self) -> None:
        tr = FakeTransport()
        for _ in range(3):
            self.clock[0] += 60
            self.send(tr, deck=(False, "deck not listening"))
        seqs = [json.loads(r.data)["seq"] for r in tr.requests]
        self.assertEqual(seqs, [1, 2, 3])
        self.assertEqual(tr.state_seq_at_send, [1, 2, 3], "seq hits disk before the request leaves")
        self.assertEqual(len({json.loads(r.data)["nonce"] for r in tr.requests}), 3)
        self.assertEqual(len({json.loads(r.data)["boot_id"] for r in tr.requests}), 1)
        self.assertIs(json.loads(tr.requests[-1].data)["deck_ok"], False)
        st = os.stat(self.cfg["state_path"])
        self.assertEqual(st.st_mode & 0o777, 0o600)
        # A failed send never rewinds seq.
        self.send(FakeTransport(*(OSError("network unreachable") for _ in range(3))))
        self.send(tr)
        self.assertEqual(json.loads(tr.requests[-1].data)["seq"], 7)

    def test_reboot_sends_seq_1_with_new_boot_id(self) -> None:
        tr = FakeTransport()
        self.send(tr, kernel="kernel-a")
        self.send(tr, kernel="kernel-a")
        self.send(tr, kernel="kernel-b")
        a, b, c = (json.loads(r.data) for r in tr.requests)
        self.assertEqual((a["seq"], b["seq"], c["seq"]), (1, 2, 1))
        self.assertEqual(a["boot_id"], b["boot_id"])
        self.assertNotEqual(b["boot_id"], c["boot_id"])

    def test_clock_skew_is_reported_as_clock_skew_not_outage(self) -> None:
        code, log = self.send(FakeTransport((401, {"error": "clock_skew", "server_time": T0 - 125})))
        self.assertEqual(code, wh.EXIT_CLOCK_SKEW)
        self.assertIn("CLOCK SKEW", log)
        self.assertIn("+125s", log)
        self.assertIn("fix NTP", log)
        self.assertNotIn("bad signature", log)
        state = json.loads(self.cfg["state_path"].read_text())
        self.assertEqual(state["clock_skew_sec"], 125)
        self.assertEqual(state["last_result"], "clock_skew")
        # A later accepted beat clears the skew marker.
        self.send(FakeTransport())
        self.assertNotIn("clock_skew_sec", json.loads(self.cfg["state_path"].read_text()))

    def test_auth_and_server_errors_are_distinct(self) -> None:
        code, log = self.send(FakeTransport((401, {"error": "bad_sig"})))
        self.assertEqual(code, wh.EXIT_AUTH)
        self.assertIn("bad signature", log)
        self.assertNotIn("CLOCK", log)
        code, log = self.send(FakeTransport((403, {"error": "unknown_host"})))
        self.assertEqual(code, wh.EXIT_AUTH)
        self.assertIn("WATCHDOG_HOST_ID", log)
        code, log = self.send(FakeTransport((409, {"error": "stale_seq"})))
        self.assertEqual(code, wh.EXIT_NETWORK)
        self.assertIn("stale_seq", log)
        code, log = self.send(FakeTransport((503, {"error": "storage_unavailable"})))
        self.assertEqual(code, wh.EXIT_NETWORK)
        code, log = self.send(FakeTransport(*(TimeoutError("timed out") for _ in range(3))))
        self.assertEqual(code, wh.EXIT_NETWORK)
        self.assertIn("attempt=3/3 elapsed_ms=0 read_timeout", log)

    def test_transport_retries_use_fresh_signed_beats_and_one_readiness_sample(self) -> None:
        tr = FakeTransport(urllib.error.URLError(ConnectionResetError("hidden")), http.client.RemoteDisconnected("hidden"))
        code, log = self.send(tr, deck=(False, "deck not listening"))
        self.assertEqual(code, wh.EXIT_OK)
        self.readiness.assert_called_once_with(self.cfg)
        self.assertEqual(self.delays, [1.0, 3.0])
        self.assertEqual(tr.state_seq_at_send, [1, 2, 3])
        beats = [json.loads(req.data) for req in tr.requests]
        self.assertEqual([beat["seq"] for beat in beats], [1, 2, 3])
        self.assertEqual([beat["sent_at"] for beat in beats], [T0, T0 + 1, T0 + 4])
        self.assertEqual(len({beat["boot_id"] for beat in beats}), 1)
        self.assertEqual([beat["deck_ok"] for beat in beats], [False] * 3)
        self.assertEqual(len({beat["nonce"] for beat in beats}), 3)
        self.assertRegex(beats[1]["nonce"], r"^r1_[A-Za-z0-9_-]{24}$")
        self.assertRegex(beats[2]["nonce"], r"^r2_[A-Za-z0-9_-]{24}$")
        signatures = [req.get_header("X-watchdog-signature") for req in tr.requests]
        self.assertEqual(len(set(signatures)), 3)
        self.assertEqual(signatures, [wh.sign(SECRET, "POST\n/heartbeat\n", req.data) for req in tr.requests])
        self.assertTrue(all(signature not in log for signature in signatures))
        self.assertNotIn("hidden", log)

    def test_conflict_retries_with_fresh_sequence_and_nonce(self) -> None:
        tr = FakeTransport((409, {"error": "conflict"}))
        code, log = self.send(tr)
        self.assertEqual(code, wh.EXIT_OK)
        self.assertIn("attempt=1/3 elapsed_ms=0 http_409_conflict", log)
        first, second = (json.loads(req.data) for req in tr.requests)
        self.assertEqual(tr.state_seq_at_send, [1, 2])
        self.assertEqual((first["seq"], second["seq"]), (1, 2))
        self.assertNotEqual(first["nonce"], second["nonce"])
        self.readiness.assert_called_once_with(self.cfg)

    def test_permanent_errors_stop_after_one_attempt_and_keep_diagnostics_safe(self) -> None:
        for answer, expected, result in [
            ((401, {"error": "bad_sig"}), wh.EXIT_AUTH, "bad_sig"),
            ((403, {"error": "unknown_host"}), wh.EXIT_AUTH, "unknown_host"),
            ((401, {"error": "clock_skew"}), wh.EXIT_CLOCK_SKEW, "clock_skew"),
            (urllib.error.URLError(ssl.SSLCertVerificationError(1, "hidden")), wh.EXIT_NETWORK, "tls_cert"),
            *(((status, {"error": "hidden"}), wh.EXIT_NETWORK, f"http_{status}") for status in (400, 404, 405, 413, 422)),
            ((409, {"error": "replay"}), wh.EXIT_NETWORK, "replay"),
            ((409, {"error": "stale_seq"}), wh.EXIT_NETWORK, "stale_seq"),
            ((503, {"error": "hidden"}), wh.EXIT_NETWORK, "http_503"),
            ((302, {"error": "hidden"}), wh.EXIT_NETWORK, "redirect_refused"),
            (ValueError("hidden"), wh.EXIT_CONFIG, "config_error"),
        ]:
            with self.subTest(result=result):
                tr = FakeTransport(answer)
                code, log = self.send(tr)
                self.assertEqual(code, expected)
                self.assertEqual(len(tr.requests), 1)
                self.assertEqual(self.delays, [])
                self.assertNotIn("hidden", log)
                self.assertNotIn(self.cfg["url"], log)
                self.assertEqual(wh.load_state(self.cfg["state_path"])["last_result"], result)

    def test_wall_clock_budget_includes_readiness_and_cuts_off_retries(self) -> None:
        def readiness(_):
            self.elapsed += 22
            return True, "ok"

        class SlowTransport(FakeTransport):
            def __call__(transport, req, timeout):
                self.elapsed += 2.5
                return super().__call__(req, timeout)

        self.readiness.side_effect = readiness
        tr = SlowTransport(TimeoutError("hidden"))
        code, log = self.send(tr)
        self.assertEqual(code, wh.EXIT_NETWORK)
        self.assertEqual(tr.timeouts, [3.0])
        self.assertEqual(tr.state_seq_at_send, [1])
        self.assertEqual(self.delays, [])
        self.assertIn("attempt=1/3 elapsed_ms=2500 read_timeout", log)
        self.assertIn("heartbeat budget exhausted", log)
        self.readiness.assert_called_once_with(self.cfg)

    def test_transport_diagnostics_only_log_allowlisted_codes(self) -> None:
        cases = [
            (socket.gaierror(socket.EAI_NONAME, "hidden"), "dns_nxdomain"),
            (socket.gaierror(socket.EAI_AGAIN, "hidden"), "dns_tempfail"),
            (socket.gaierror(-999, "hidden"), "dns_fail"),
            (ConnectionRefusedError("hidden"), "tcp_refused"),
            (OSError(errno.ENETUNREACH, "hidden"), "tcp_unreachable"),
            (ConnectionResetError("hidden"), "tcp_reset"),
            (ssl.SSLEOFError(1, "hidden"), "tls_eof"),
            (ssl.SSLError(1, "hidden"), "tls_err"),
            (TimeoutError("hidden"), "read_timeout"),
            (http.client.BadStatusLine("hidden"), "transport_err"),
        ]
        if getattr(socket, "EAI_NODATA", socket.EAI_NONAME) != socket.EAI_NONAME:
            cases.append((socket.gaierror(socket.EAI_NODATA, "hidden"), "dns_nodata"))
        for error, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                tr = FakeTransport(urllib.error.URLError(error))
                code, log = self.send(tr)
                self.assertEqual(code, wh.EXIT_OK)
                self.assertEqual(len(tr.requests), 2)
                self.assertIn(f"attempt=1/3 elapsed_ms=0 {diagnostic}", log)
                self.assertNotIn("hidden", log)

    def test_default_transport_reports_each_failed_address_family(self) -> None:
        addresses = [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.0.2.1", 443)),
            (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("2001:db8::1", 443, 0, 0)),
        ]
        v4, v6 = unittest.mock.Mock(), unittest.mock.Mock()
        v4.connect.side_effect = ConnectionRefusedError("hidden")
        v6.connect.side_effect = OSError(errno.ENETUNREACH, "hidden")
        stderr = io.StringIO()
        with (
            unittest.mock.patch.object(socket, "getaddrinfo", return_value=addresses),
            unittest.mock.patch.object(socket, "socket", side_effect=[v4, v6] * 3),
            contextlib.redirect_stderr(stderr),
        ):
            code = wh.send_heartbeat(self.cfg, readiness=lambda _: (True, "ok"), sleep_fn=lambda _: None)
        self.assertEqual(code, wh.EXIT_NETWORK)
        for attempt in (1, 2, 3):
            self.assertRegex(stderr.getvalue(), rf"attempt={attempt}/3 elapsed_ms=\d+ tcp_refused family=v4\b")
            self.assertRegex(stderr.getvalue(), rf"attempt={attempt}/3 elapsed_ms=\d+ tcp_unreachable family=v6\b")
        self.assertNotIn("hidden", stderr.getvalue())
        self.assertEqual(v4.close.call_count, 3)
        self.assertEqual(v6.close.call_count, 3)

    def test_cli_deadline_terminates_a_blocked_transport(self) -> None:
        script = """
import time
import watchdog_heartbeat as wh
wh.HEARTBEAT_BUDGET_SEC = 0.25
send = wh.send_heartbeat
def blocked_request(req, timeout):
    time.sleep(10)
wh.send_heartbeat = lambda cfg: send(cfg, transport=blocked_request, readiness=lambda _: (True, 'ok'))
raise SystemExit(wh.main([]))
"""
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=5,
            env={"STEER_STATE_DIR": str(self.sd), "WATCHDOG_URL": self.cfg["url"]},
        )
        self.assertEqual(result.returncode, wh.EXIT_NETWORK)
        self.assertIn("heartbeat budget exhausted", result.stderr)
        state = wh.load_state(self.cfg["state_path"])
        self.assertEqual(state["seq"], 1)
        self.assertEqual(state["last_result"], "pending")

    def test_concurrent_run_is_refused_by_the_lock(self) -> None:
        with wh.state_lock(self.cfg["lock_path"]):
            with self.assertRaisesRegex(wh.ConfigError, "lock"):
                self.send(FakeTransport())

    def test_default_transport_refuses_redirects_and_ignores_proxies(self) -> None:
        import urllib.request

        with unittest.mock.patch.dict(os.environ, {"https_proxy": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9"}):
            opener = wh._opener()
        names = {type(h).__name__ for h in opener.handlers}
        self.assertIn("_NoRedirect", names)
        self.assertNotIn("HTTPRedirectHandler", names)
        self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in opener.handlers), "env proxies ignored")
        https = next(h for h in opener.handlers if type(h).__name__ == "HTTPSHandler")
        ctx = https._context
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, __import__("ssl").CERT_REQUIRED)


@unittest.skipUnless(shutil.which("node"), "needs node")
class SignatureInteropTests(unittest.TestCase):
    """The Python signer and the Worker's verifier agree byte for byte."""

    def test_python_signature_matches_worker_sign_message(self) -> None:
        body = json.dumps({"host_id": "home", "boot_id": "b-12345678", "seq": 7, "deck_ok": True, "sent_at": T0, "nonce": "n" * 24},
                          separators=(",", ":"), sort_keys=True)
        probe = (
            "import('./edge/watchdog/worker.js').then(async m => {"
            "const [secret, body, ts] = JSON.parse(process.argv[1]);"
            "const a = await m.signMessage(secret, 'POST\\n/heartbeat\\n', new TextEncoder().encode(body));"
            "const b = await m.signMessage(secret, 'GET\\n/status\\n', ts);"
            "process.stdout.write(JSON.stringify([a, b]));"
            "})"
        )
        res = subprocess.run(
            ["node", "-e", probe, json.dumps([SECRET, body, str(T0)])], cwd=ROOT, capture_output=True, text=True, timeout=30, check=True,
        )
        js_beat, js_status = json.loads(res.stdout)
        self.assertEqual(wh.sign(SECRET, "POST\n/heartbeat\n", body.encode()), js_beat)
        self.assertEqual(wh.sign(SECRET, "GET\n/status\n", str(T0).encode()), js_status)

    def test_vapid_fingerprint_matches_worker(self) -> None:
        pub = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
        probe = (
            "import('./edge/watchdog/webpush_cf.js').then(async m => "
            "process.stdout.write(await m.vapidFingerprint(m.b64uDecode(process.argv[1]))))"
        )
        res = subprocess.run(["node", "-e", probe, pub], cwd=ROOT, capture_output=True, text=True, timeout=30, check=True)
        self.assertEqual(wh.vapid_fingerprint(pub), res.stdout)


class DoctorAndAdminTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sd = Path(self.tmp.name)
        _write_private(self.sd / "watchdog-heartbeat.secret", SECRET)
        _write_private(self.sd / "watchdog-admin.token", ADMIN)
        self.pub = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
        _write_private(self.sd / "vapid.json", json.dumps({"private_pem": "-----BEGIN PRIVATE KEY-----\nSECRETPEM\n-----END PRIVATE KEY-----\n", "public_b64u": self.pub}))
        self.cfg = wh.load_config({"STEER_STATE_DIR": str(self.sd), "WATCHDOG_URL": "https://wd.example.workers.dev"})

    def _worker_status(self, **over: Any) -> Dict[str, Any]:
        body = {
            "host_id": "home", "state": "up", "last_beat_at": T0 - 30, "deck_ok": True, "last_cron_at": T0 - 20,
            "vapid_fingerprint": wh.vapid_fingerprint(self.pub), "vapid_ok": True, "active_subscriptions": 1,
            "pending_pushes": 0, "server_time": T0,
        }
        body.update(over)
        return body

    def test_status_prints_fingerprints_never_secrets(self) -> None:
        tr = FakeTransport((200, self._worker_status()))
        report = wh.build_status(self.cfg, transport=tr, now=lambda: T0)
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["worker"]["last_beat_at_age_sec"], 30)
        req = tr.requests[0]
        self.assertEqual(req.full_url, "https://wd.example.workers.dev/status")
        self.assertEqual(req.get_header("User-agent"), wh.USER_AGENT)
        self.assertEqual(req.get_header("X-watchdog-timestamp"), str(T0))
        self.assertIsNone(req.get_header("Authorization"), "the HMAC secret is never sent as a bearer")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            wh.print_status(report)
        text = out.getvalue() + json.dumps(report)
        for secret in (SECRET, ADMIN, "SECRETPEM"):
            self.assertNotIn(secret, text)
        self.assertIn(wh.secret_fingerprint(SECRET), text)
        self.assertIn(wh.vapid_fingerprint(self.pub), text)

    def test_status_flags_vapid_mismatch_stale_cron_and_no_subscriptions(self) -> None:
        tr = FakeTransport((200, self._worker_status(vapid_fingerprint="sha256:0000000000000000", last_cron_at=T0 - 900, active_subscriptions=0)))
        problems = " | ".join(wh.build_status(self.cfg, transport=tr, now=lambda: T0)["problems"])
        self.assertIn("VAPID key mismatch", problems)
        self.assertIn("cron has not run", problems)
        self.assertIn("no active push subscriptions", problems)
        tr = FakeTransport((401, {"error": "unauthorized"}))
        self.assertIn("rejected the status signature", wh.build_status(self.cfg, transport=tr, now=lambda: T0)["problems"][0])

    def test_sync_subscriptions_sends_local_subs_with_admin_bearer(self) -> None:
        conn = sqlite3.connect(self.sd / "desk.db")
        conn.execute("CREATE TABLE push_subs (endpoint TEXT PRIMARY KEY, p256dh TEXT, auth TEXT, created_at TEXT)")
        for i in range(6):
            conn.execute("INSERT INTO push_subs VALUES (?, ?, ?, ?)", (f"https://web.push.apple.com/dev{i}", self.pub, "BTBZMqHH6r4Tts7J_aSIgg", f"2026-01-0{i + 1}"))
        conn.commit()
        conn.close()
        tr = FakeTransport((200, {"ok": True, "active_subscriptions": 4, "vapid_fingerprint": wh.vapid_fingerprint(self.pub)}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(wh.sync_subscriptions(self.cfg, transport=tr), 0)
        req = tr.requests[0]
        self.assertEqual(req.full_url, "https://wd.example.workers.dev/admin/subscriptions")
        self.assertEqual(req.get_header("User-agent"), wh.USER_AGENT)
        self.assertEqual(req.get_header("Authorization"), f"Bearer {ADMIN}")
        body = json.loads(req.data)
        self.assertEqual(body["vapid_key_id"], wh.vapid_fingerprint(self.pub))
        self.assertEqual(len(body["subscriptions"]), 4, "capped to the Worker's limit, newest first")
        self.assertEqual(body["subscriptions"][0]["endpoint"], "https://web.push.apple.com/dev5")
        self.assertNotIn("web.push.apple.com", out.getvalue(), "endpoints are never printed")

    def _phones(self, *names: str) -> None:
        with contextlib.closing(sqlite3.connect(self.sd / "desk.db")) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS push_subs (endpoint TEXT PRIMARY KEY, p256dh TEXT, auth TEXT, created_at TEXT)")
            conn.execute("DELETE FROM push_subs")
            for n in names:
                conn.execute("INSERT INTO push_subs VALUES (?, ?, ?, ?)", (f"https://web.push.apple.com/{n}", self.pub, "BTBZMqHH6r4Tts7J_aSIgg", "2026-01-01"))

    def _care(self, at: float, *answers: Any, previous_ok: Any = None) -> Tuple[List[str], Dict[str, Any]]:
        for answer in answers:
            if isinstance(answer, tuple) and "last_cron_at" in answer[1]:
                answer[1]["last_cron_at"] = int(at) - 20
        tr = FakeTransport(*answers)
        wh.care(self.cfg, transport=tr, now=lambda: at, previous_ok=previous_ok)
        path = self.sd / "outage-alerts.json"
        return [r.full_url.rsplit("example.workers.dev", 1)[1] for r in tr.requests], json.loads(path.read_text()) if path.exists() else {}

    def test_changed_phone_is_registered_again_without_the_operator(self) -> None:
        ok = (200, {"ok": True, "active_subscriptions": 1})
        self._phones("old")
        urls, state = self._care(T0, (200, self._worker_status()), ok, (200, self._worker_status()))
        self.assertEqual(urls, ["/status", "/admin/subscriptions", "/status"], "a phone on the Worker proves the opt-in")
        self.assertEqual((state["opted_in"], state["problems"]), (True, []))
        self.assertEqual(self._care(T0 + 60)[0], [], "nothing changed: no traffic")
        self.assertEqual(self._care(T0 + 600, (200, self._worker_status()))[0], ["/status"])
        self._phones("new")
        gone = self._worker_status(active_subscriptions=0)
        urls, state = self._care(T0 + 660, (200, gone), ok, (200, self._worker_status()))
        self.assertEqual(urls, ["/status", "/admin/subscriptions", "/status"], "at once, not at the next ten minutes")
        self.assertEqual(state["problems"], [])

    def test_no_phone_leaves_the_host_before_the_operator_opted_in(self) -> None:
        self._phones("mine")
        urls, state = self._care(T0, (200, self._worker_status(active_subscriptions=0)))
        self.assertEqual(urls, ["/status"])
        self.assertFalse(state["opted_in"])
        with contextlib.redirect_stdout(io.StringIO()):
            wh.sync_subscriptions(self.cfg, transport=FakeTransport((200, {"ok": True, "active_subscriptions": 1})))
        self.assertTrue(json.loads((self.sd / "outage-alerts.json").read_text())["opted_in"])

    def test_an_empty_phone_list_is_a_problem_and_never_wipes_the_worker(self) -> None:
        self._phones()
        urls, state = self._care(T0, (200, self._worker_status()))
        self.assertEqual(urls, ["/status"])
        self.assertIn("no phone registered", state["problems"][0])
        self.assertEqual(state["problem_checks"], 1)
        self.assertEqual(self._care(T0 + 600, (200, self._worker_status()))[1]["problem_checks"], 2)

    def test_upkeep_sends_the_very_list_it_checked(self) -> None:
        self._phones("mine")
        phones, sent = wh.read_local_subscriptions(self.sd / "desk.db"), []

        def transport(req, timeout):
            if req.data is None:
                return 200, self._worker_status(last_cron_at=T0)
            sent.append(json.loads(req.data)["subscriptions"])
            return 200, {"ok": True, "active_subscriptions": 1}

        # The last phone goes, or the database fails, between the check and the send.
        for later in ([], sqlite3.OperationalError("locked")):
            (self.sd / "outage-alerts.json").unlink(missing_ok=True)
            sent.clear()
            with mock.patch.object(wh, "read_local_subscriptions", side_effect=[phones, later]) as reads:
                wh.care(self.cfg, transport=transport, now=lambda: T0)
            self.assertEqual((sent, reads.call_count), ([phones], 1))
            self.assertEqual(json.loads((self.sd / "outage-alerts.json").read_text())["synced_digest"], wh.subscriptions_digest(phones))

    def test_a_failed_read_of_the_phones_sends_and_records_nothing(self) -> None:
        (self.sd / "desk.db").write_bytes(b"not a database" * 100)
        tr = FakeTransport()
        with self.assertRaises(sqlite3.Error):
            wh.care(self.cfg, transport=tr, now=lambda: T0)
        self.assertEqual(tr.requests, [])
        self.assertFalse((self.sd / "outage-alerts.json").exists())
        self.assertEqual(wh.read_local_subscriptions(self.sd / "desk.db"), [], "the operator's own command keeps its behaviour")

    def test_a_worker_that_lost_the_same_phone_gets_it_back_once_a_day(self) -> None:
        self._phones("mine")
        ok, gone = (200, {"ok": True, "active_subscriptions": 1}), (200, self._worker_status(active_subscriptions=0))
        self._care(T0, (200, self._worker_status()), ok, (200, self._worker_status()))
        urls, state = self._care(T0 + 600, gone)
        self.assertEqual(urls, ["/status"])
        self.assertIn("no active push subscriptions", state["problems"][0])
        self.assertEqual(self._care(T0 + 86400, gone, ok, (200, self._worker_status()))[1]["problems"], [])

    def test_a_failed_registration_is_kept_as_a_problem_and_tried_again(self) -> None:
        self._phones("old")
        self._care(T0, (200, self._worker_status()), (200, {"ok": True}), (200, self._worker_status()))
        self._phones("new")
        gone = (200, self._worker_status(active_subscriptions=0))
        with contextlib.redirect_stderr(io.StringIO()):
            for at, answer in ((T0 + 60, (409, {"error": "vapid_mismatch"})), (T0 + 660, TimeoutError())):
                urls, state = self._care(at, gone, answer)
                self.assertEqual(urls, ["/status", "/admin/subscriptions"])
        self.assertEqual(state["problem_checks"], 2)

    def test_the_last_outage_is_kept_and_a_gap_asks_at_once(self) -> None:
        self._phones("mine")
        outage = {"kind": "down", "started_at": T0 - 400, "ended_at": T0 - 40}
        self._care(T0 - 500, (200, self._worker_status()), (200, {"ok": True}), (200, self._worker_status(last_outage=None)))
        urls, state = self._care(T0, (200, self._worker_status(last_outage=outage)), previous_ok=T0 - 400)
        self.assertEqual((urls, state["last_outage"], state["page_ready"]), (["/status"], outage, True))
        state = self._care(T0 + 600, (0, {"error": "URLError"}))[1]
        self.assertEqual((state["last_outage"], state["page_ready"]), (outage, True), "one unreachable check forgets nothing")
        self.assertFalse(self._care(T0 + 1200, (200, self._worker_status()))[1]["page_ready"], "an older Worker has no page")
        for bad in ("x", {"kind": "up", "started_at": 1, "ended_at": 2}, {**outage, "ended_at": 5}, {**outage, "started_at": True}):
            self.assertIsNone(wh._outage(bad))

    def test_upkeep_never_changes_the_result_of_an_accepted_beat(self) -> None:
        err = io.StringIO()
        with mock.patch.object(wh, "load_config", return_value=self.cfg), mock.patch.object(wh, "send_heartbeat", return_value=0), \
                mock.patch.object(wh, "care", side_effect=RuntimeError("private detail")) as care, contextlib.redirect_stderr(err):
            self.assertEqual(wh.main([]), 0)
        care.assert_called_once()
        self.assertNotIn("private detail", err.getvalue())
        with mock.patch.object(wh, "load_config", return_value=self.cfg), mock.patch.object(wh, "send_heartbeat", return_value=1), \
                mock.patch.object(wh, "care") as care:
            self.assertEqual(wh.main([]), 1)
        care.assert_not_called()
        self.assertLess(wh.HEARTBEAT_BUDGET_SEC + wh.CARE_BUDGET_SEC, 35, "the unit's start limit")

    def test_init_secrets_creates_private_files_without_printing_them(self) -> None:
        sd = self.sd / "fresh"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            wh.init_secrets(sd)
        hb = sd / "watchdog-heartbeat.secret"
        adm = sd / "watchdog-admin.token"
        for p in (hb, adm):
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
            val = p.read_text()
            self.assertGreaterEqual(len(val), 32)
            self.assertFalse(val.endswith("\n"), "piped into wrangler verbatim")
            self.assertNotIn(val, out.getvalue())
        self.assertNotEqual(hb.read_text(), adm.read_text())
        before = hb.read_text()
        with contextlib.redirect_stdout(io.StringIO()):
            wh.init_secrets(sd)
        self.assertEqual(hb.read_text(), before, "never overwrites an existing secret")


if __name__ == "__main__":
    unittest.main()
