#!/usr/bin/env python3
"""Request-path concurrency: read endpoints never wait on SQLite writers, slow work stays off self.lock."""

from __future__ import annotations

import http.client
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import desk_d
import steer_config
import system_status
import webpush

TOKEN = "tok-reqpath-test-0123456789abcdef"
FAST_SEC = 0.2
ENDPOINT = "https://push.example.invalid/ep-1"


class _Harness(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name).resolve() / "desk.db"

    def _app(self, **kwargs) -> deck_pwa.DeckApp:
        kwargs.setdefault("dry_run_deliveries", True)
        app = deck_pwa.DeckApp(
            db_path=self.db_path, token=TOKEN, config=steer_config.load_steer_config(use_starter_only=True), **kwargs
        )
        self.addCleanup(app.close)
        return app

    def _serve(self, app: deck_pwa.DeckApp) -> int:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(app))
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(t.join, 2)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def _req(self, port: int, method: str, path: str, body=None) -> tuple[int, dict, float]:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            t0 = time.monotonic()
            conn.request(method, path, body=data, headers=headers)
            res = conn.getresponse()
            raw = res.read()
            return res.status, json.loads(raw.decode("utf-8") or "{}"), time.monotonic() - t0
        finally:
            conn.close()

    def _hold_writer(self, seconds: float) -> tuple[threading.Thread, threading.Event]:
        """Hold BEGIN IMMEDIATE (with an uncommitted write) on desk.db from another connection."""
        started = threading.Event()

        def hold() -> None:
            conn = sqlite3.connect(str(self.db_path), isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('writer_hold_probe', '1')")
                started.set()
                time.sleep(seconds)
                conn.execute("ROLLBACK")
            finally:
                conn.close()

        t = threading.Thread(target=hold, daemon=True)
        t.start()
        self.assertTrue(started.wait(5))
        return t, started

    def _create_card(self, **kwargs) -> str:
        d = desk_d.DeskDaemon(db_path=self.db_path)
        try:
            return d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="question",
                subject=kwargs.pop("subject", "Ship it?"), body="Pick one.", **kwargs,
            )["code"]
        finally:
            d.close()


class WriterHoldTests(_Harness):
    def test_reads_return_fast_while_a_writer_holds_the_lock_for_three_seconds(self) -> None:
        app = self._app()
        code = self._create_card()
        due = self._create_card(subject="Already due")
        d = desk_d.DeskDaemon(db_path=self.db_path)
        try:
            with d.conn:
                d.conn.execute("UPDATE items SET expires_at = '2000-01-01T00:00:00Z' WHERE code = ?", (due,))
        finally:
            d.close()
        port = self._serve(app)

        holder, _ = self._hold_writer(2.8)
        timings = {}
        for path in ("/api/state", f"/api/item/{code}", "/api/recent", "/api/appearance", "/api/preferences"):
            status, body, elapsed = self._req(port, "GET", path)
            self.assertEqual(status, 200, f"{path}: {body}")
            timings[path] = elapsed
            if path == "/api/state":
                state = body
            if path.startswith("/api/item/"):
                self.assertEqual(body["code"], code)
        self.assertTrue(holder.is_alive(), "reads must finish while the writer still holds the lock")
        for path, elapsed in timings.items():
            self.assertLess(elapsed, FAST_SEC, f"{path} took {elapsed:.3f}s under a writer hold")
        open_codes = [it["code"] for it in state["items"]]
        self.assertIn(code, open_codes)
        self.assertNotIn(due, open_codes, "a due card is hidden even when it cannot be expired yet")
        holder.join(5)

        # With the writer gone, the next poll expires the due card for real.
        status, _, _ = self._req(port, "GET", "/api/state")
        self.assertEqual(status, 200)
        conn = sqlite3.connect(str(self.db_path))
        try:
            self.assertEqual(conn.execute("SELECT status FROM items WHERE code = ?", (due,)).fetchone()[0], "expired")
            self.assertIsNone(conn.execute("SELECT 1 FROM meta WHERE key = 'writer_hold_probe'").fetchone())
        finally:
            conn.close()

    def test_read_only_connection_runs_no_ddl_and_refuses_writes(self) -> None:
        app = self._app()
        holder, _ = self._hold_writer(1.0)
        t0 = time.monotonic()
        d = app._open(read_only=True)
        try:
            self.assertLess(time.monotonic() - t0, FAST_SEC)
            self.assertEqual(d.conn.execute("PRAGMA query_only").fetchone()[0], 1)
            self.assertEqual(d.conn.execute("PRAGMA busy_timeout").fetchone()[0], desk_d.READ_BUSY_TIMEOUT_MS)
            with self.assertRaises(sqlite3.OperationalError):
                d.conn.execute("INSERT INTO meta(key, value) VALUES ('ro_probe', '1')")
        finally:
            d.close()
        holder.join(5)

    def test_light_connection_never_creates_a_missing_database(self) -> None:
        with self.assertRaises(sqlite3.OperationalError):
            desk_d.connect_db(Path(self.tmp.name) / "missing.db")
        self.assertFalse((Path(self.tmp.name) / "missing.db").exists())


class SlowSubprocessTests(_Harness):
    def test_slow_dump_router_runs_before_the_deck_lock(self) -> None:
        entered = threading.Event()
        lock_held_during_router = []
        holder = {}

        def slow_router(payload):
            lock_held_during_router.append(holder["app"].lock.locked())
            entered.set()
            time.sleep(1.5)
            return [{"action": "clarify"}]

        app = self._app(brain_dump_router=slow_router)
        holder["app"] = app
        # Dismiss writes only for a card that exists (D422 r6), so the short write below needs a real one.
        seed = desk_d.DeskDaemon(db_path=self.db_path)
        try:
            waiting = seed.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice", subject="s", body="b")["code"]
        finally:
            seed.close()
        port = self._serve(app)
        result = {}

        def post_dump() -> None:
            result["dump"] = self._req(port, "POST", "/api/dump", {"text": "remember to rotate the backup drive"})

        t = threading.Thread(target=post_dump, daemon=True)
        t.start()
        self.assertTrue(entered.wait(5))
        status, _, elapsed = self._req(port, "GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertLess(elapsed, FAST_SEC, f"/api/state took {elapsed:.3f}s during a slow dump router")
        # A short write endpoint is not stuck behind the router either.
        status, _, elapsed = self._req(port, "POST", "/api/waiting/dismiss", {"code": waiting})
        self.assertEqual(status, 200)
        self.assertLess(elapsed, FAST_SEC)
        # A code no row carries is answered just as fast, and writes nothing.
        status, _, elapsed = self._req(port, "POST", "/api/waiting/dismiss", {"code": "Q999"})
        self.assertEqual(status, 404)
        self.assertLess(elapsed, FAST_SEC)
        t.join(10)
        self.assertEqual(lock_held_during_router, [False])
        status, body, _ = result["dump"]
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "needs_clarify")

    def test_submit_pwa_dump_uses_precomputed_routes_without_calling_the_router(self) -> None:
        def router(payload):
            raise AssertionError("router must not run when routes are precomputed")

        d = desk_d.DeskDaemon(db_path=self.db_path, brain_dump_router=router)
        try:
            text = "check the garden hose"
            self.assertTrue(desk_d.dump_needs_brain_router(text))
            self.assertFalse(desk_d.dump_needs_brain_router("ops: check the garden hose"))
            self.assertFalse(desk_d.dump_needs_brain_router(text, parent_code="D1"))
            res = d.submit_pwa_dump(
                text=text, precomputed_routes=[{"action": "route", "owner": "ops", "text": text}],
            )
            self.assertEqual(res["route_method"], "brain_dump_llm")
            self.assertEqual(res["routes"][0]["owner"], "ops")
        finally:
            d.close()

    def test_waiting_meta_probes_run_off_the_request_thread(self) -> None:
        code = self._create_card()
        d = desk_d.DeskDaemon(db_path=self.db_path)
        try:
            with d.conn:
                d.conn.execute(
                    "UPDATE items SET status = 'delivered', reply_text = 'steer: go', resolved_at = ? WHERE code = ?",
                    (desk_d.iso_utc(), code),
                )
        finally:
            d.close()
        probe_threads = []
        done = threading.Event()

        def slow_probe(targets, **_kw):
            probe_threads.append(threading.current_thread().name)
            time.sleep(1.0)
            done.set()
            return {(o, t): {"working_since": "2026-01-01T00:00:00Z", "agent_state": "working"} for o, t in targets}

        with mock.patch.object(system_status, "collect_verified_waiting_meta", slow_probe), \
                mock.patch.object(system_status, "get_cached_pulse", return_value=[]):
            app = self._app(dry_run_deliveries=False, file_sender=lambda *a, **k: [])
            self.assertTrue(app._async_waiting_meta)
            t0 = time.monotonic()
            first = app.get_state()
            self.assertLess(time.monotonic() - t0, FAST_SEC)
            self.assertEqual([w["code"] for w in first["waiting"]], [code])
            self.assertIsNone(first["waiting"][0]["agent_state"])
            self.assertTrue(done.wait(5))
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                second = app.get_state()
                if second["waiting"][0]["agent_state"] == "working":
                    break
                time.sleep(0.05)
        self.assertEqual(second["waiting"][0]["agent_state"], "working")
        self.assertEqual(probe_threads, ["steer-waiting-meta"])

    def test_custom_waiting_provider_still_answers_synchronously(self) -> None:
        code = self._create_card()
        d = desk_d.DeskDaemon(db_path=self.db_path)
        try:
            with d.conn:
                d.conn.execute(
                    "UPDATE items SET status = 'delivered', reply_text = 'steer: go', resolved_at = ? WHERE code = ?",
                    (desk_d.iso_utc(), code),
                )
        finally:
            d.close()
        app = self._app(working_starts_provider=lambda targets: {t: "2026-01-01T00:00:00Z" for t in targets})
        waiting = app.get_state()["waiting"]
        self.assertEqual(waiting[0]["agent_state"], "working")


class WriteDurabilityTests(_Harness):
    def _pragmas(self, d: desk_d.DeskDaemon) -> tuple[int, int, int]:
        c = d.conn
        return (
            c.execute("PRAGMA busy_timeout").fetchone()[0],
            c.execute("PRAGMA synchronous").fetchone()[0],
            c.execute("PRAGMA query_only").fetchone()[0],
        )

    def test_pending_nudge_drain_does_not_open_db_after_close(self) -> None:
        app = self._app(dry_run_deliveries=False)
        app.close()
        self.db_path.unlink()
        app._background_drain_nudges()

    def test_write_connections_fail_fast_and_keep_full_sync(self) -> None:
        app = self._app()
        d = app._open()
        try:
            self.assertEqual(self._pragmas(d), (4000, 2, 0))  # FULL
        finally:
            d.close()
        d = app._open(synchronous="NORMAL")
        try:
            self.assertEqual(self._pragmas(d), (4000, 1, 0))  # NORMAL
        finally:
            d.close()

        # Hold the write lock until the call returns, so lock release cannot decide the outcome.
        holder = sqlite3.connect(self.db_path, isolation_level=None)
        try:
            holder.execute("BEGIN IMMEDIATE")
            t0 = time.monotonic()
            with self.assertRaises(sqlite3.OperationalError) as caught:
                app.dismiss_waiting("Q999")
            elapsed = time.monotonic() - t0
            self.assertEqual(caught.exception.sqlite_errorcode & 0xff, sqlite3.SQLITE_BUSY)
            self.assertGreater(elapsed, 3.5)
            self.assertLess(elapsed, 12, f"write waited {elapsed:.2f}s despite a 4s busy timeout")
        finally:
            holder.close()

    def test_dump_and_decide_write_full_while_ack_and_presence_write_normal(self) -> None:
        app = self._app()
        code = self._create_card()
        d = desk_d.DeskDaemon(db_path=self.db_path)
        try:
            webpush.save_subscription(d.conn, ENDPOINT, "p256dh", "auth", desk_d.iso_utc())
        finally:
            d.close()
        real_connect = desk_d.connect_db
        calls = []

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return real_connect(*args, **kwargs)

        def write_modes(fn) -> set:
            calls.clear()
            with mock.patch.object(desk_d, "connect_db", side_effect=spy):
                fn()
            return {c.get("synchronous") for c in calls if not c.get("read_only")}

        self.assertEqual(write_modes(lambda: app.submit_dump("ops: water the plants")), {"FULL"})
        self.assertEqual(write_modes(lambda: app.decide(code, "approve")), {"FULL"})
        self.assertEqual(write_modes(lambda: app.ack_in_app(ENDPOINT, ["X1:new"])), {"NORMAL"})
        self.assertEqual(write_modes(lambda: app.report_presence(ENDPOINT, True)), {"NORMAL"})


class PresenceCoalescingTests(_Harness):
    def setUp(self) -> None:
        super().setUp()
        self.app = self._app()
        d = desk_d.DeskDaemon(db_path=self.db_path)
        try:
            webpush.save_subscription(d.conn, ENDPOINT, "p256dh", "auth", desk_d.iso_utc())
        finally:
            d.close()

    def _row(self):
        conn = sqlite3.connect(str(self.db_path))
        try:
            return conn.execute(
                "SELECT visible, last_seen_at FROM push_presence WHERE endpoint = ?", (ENDPOINT,)
            ).fetchone()
        finally:
            conn.close()

    def _foreground(self) -> bool:
        conn = sqlite3.connect(str(self.db_path))
        try:
            return webpush.is_endpoint_foreground(conn, ENDPOINT, _ensure=False)
        finally:
            conn.close()

    def test_rapid_heartbeats_coalesce_and_visibility_changes_write_through(self) -> None:
        first = self.app.report_presence(ENDPOINT, True)
        self.assertTrue(first["ok"])
        visible, ts0 = self._row()
        self.assertEqual(visible, 1)
        self.assertTrue(self._foreground())

        writes = []
        real_connect = desk_d.connect_db

        def spy(*args, **kwargs):
            if not kwargs.get("read_only"):
                writes.append(kwargs)
            return real_connect(*args, **kwargs)

        with mock.patch.object(desk_d, "connect_db", side_effect=spy):
            for _ in range(20):
                t0 = time.monotonic()
                res = self.app.report_presence(ENDPOINT, True)
                self.assertLess(time.monotonic() - t0, FAST_SEC)
                self.assertTrue(res["ok"])
        self.assertEqual(writes, [], "repeat visible heartbeats must not write SQLite on the request thread")
        self.assertEqual(self._row()[1], ts0)
        latest = self.app._presence_pending[ENDPOINT]
        self.assertGreater(latest, ts0)

        self.assertEqual(self.app.flush_presence(), 1)
        self.assertEqual(self._row(), (1, latest))
        self.assertEqual(self.app._presence_pending, {})

        # Hidden is written immediately so fallback pushes are never delayed.
        self.app.report_presence(ENDPOINT, False)
        self.assertEqual(self._row()[0], 0)
        self.assertFalse(self._foreground())

        # A late flush of an older heartbeat can never resurrect visibility.
        self.app._presence_pending[ENDPOINT] = latest
        self.app.flush_presence()
        self.assertEqual(self._row()[0], 0)

    def test_heartbeat_writes_through_when_sqlite_presence_is_close_to_stale(self) -> None:
        self.app.report_presence(ENDPOINT, True)
        with self.app._presence_lock:
            self.app._presence_db[ENDPOINT] = (True, time.time() - deck_pwa.PRESENCE_COALESCE_MAX_AGE_SEC - 1)
        before = self._row()[1]
        self.app.report_presence(ENDPOINT, True)
        self.assertGreater(self._row()[1], before)
        self.assertNotIn(ENDPOINT, self.app._presence_pending)

    def test_background_flusher_and_close_persist_pending_heartbeats(self) -> None:
        with mock.patch.object(deck_pwa, "PRESENCE_FLUSH_SEC", 0.05):
            self.app.report_presence(ENDPOINT, True)
            self.app.report_presence(ENDPOINT, True)
            latest = self.app._presence_pending[ENDPOINT]
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and self._row()[1] != latest:
                time.sleep(0.02)
        self.assertEqual(self._row(), (1, latest))

        self.app.report_presence(ENDPOINT, True)
        pending = self.app._presence_pending[ENDPOINT]
        self.app.close()
        self.assertEqual(self._row(), (1, pending))

    def test_unsubscribed_endpoint_never_gets_presence(self) -> None:
        other = "https://push.example.invalid/unknown"
        self.assertFalse(self.app.report_presence(other, True)["ok"])
        self.assertFalse(self.app.report_presence(other, True)["ok"])
        self.assertNotIn(other, self.app._presence_pending)


if __name__ == "__main__":
    unittest.main()
