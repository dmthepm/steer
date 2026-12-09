#!/usr/bin/env python3
"""Stuck deliveries: the 'dismissed' status migration, Retry / Dismiss / Undo, and the redacted held list."""

from __future__ import annotations

import datetime as dt
import json
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import desk_d
import steer_config
import system_status

TOKEN = "tok_stuck_deliveries_123456789"
SECRET = "sk-ant-api03-" + "Z" * 40
# A local-path-shaped error detail, assembled at runtime so the repo carries no literal home path.
LOCAL_PATH = "/" + "/".join(("var", "lib", "steer-test", ".ssh"))


class _NoopTransport:
    def deliver(self, owner, target_agent, prompt_text):
        return ("delivered", "ok")


def _owner() -> str:
    return next(iter(desk_d.OWNERS))


def _seed(d: desk_d.DeskDaemon, status: str, *, subject: str = "Rotate the backup drive", prompt: str = "hello",
          last_error: str = "hc send failed", attempts: int = 30, created_at: str = "",
          after_delivery_id: int | None = None, next_attempt_at: str | None = None) -> int:
    owner = _owner()
    now = created_at or desk_d.iso_utc(d.now_fn())
    with d.conn:
        cur = d.conn.execute(
            "INSERT INTO items(code, kind, owner, target_agent, urgency, status, subject, body, created_at) "
            "VALUES (?, 'dump', ?, ?, 'normal', 'answered', ?, ?, ?)",
            (desk_d._next_code(d.conn, "D"), owner, f"{owner}-orchestrator", subject, prompt, now),
        )
        cur_d = d.conn.execute(
            "INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, attempts, last_error, "
            "next_attempt_at, created_at, after_delivery_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cur.lastrowid, owner, f"{owner}-orchestrator", prompt, status, attempts, last_error,
             next_attempt_at, now, after_delivery_id),
        )
    return int(cur_d.lastrowid)


def _status(d: desk_d.DeskDaemon, did: int) -> str:
    return str(d.conn.execute("SELECT status FROM deliveries WHERE id = ?", (did,)).fetchone()["status"])


LEGACY_DELIVERIES = """
CREATE TABLE deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER REFERENCES items(id),
    inbound_rowid INTEGER REFERENCES inbound(rowid),
    owner TEXT NOT NULL,
    target_agent TEXT NOT NULL,
    prompt_text TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN (%s)),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    next_attempt_at TEXT,
    created_at TEXT NOT NULL,
    delivered_at TEXT%s
);
CREATE INDEX idx_deliveries_status_next ON deliveries(status, next_attempt_at);
"""
EXTRA_COLS = """,
    claimed_at TEXT,
    decision_id TEXT,
    continue_after_reopen INTEGER NOT NULL DEFAULT 0,
    after_delivery_id INTEGER"""


class DismissedStatusMigrationTests(unittest.TestCase):
    def _legacy_db(self, td: str, statuses: str, extra: str) -> Path:
        db = Path(td) / "desk.db"
        conn = sqlite3.connect(db)
        conn.executescript(LEGACY_DELIVERIES % (statuses, extra))
        conn.executemany(
            "INSERT INTO deliveries(id, owner, target_agent, prompt_text, status, attempts, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(3, "ops", "ops-orchestrator", "one", "held", 30, "2026-01-01T00:00:00Z"),
             (9, "ops", "ops-orchestrator", "two", "delivered", 1, "2026-01-01T00:00:00Z")],
        )
        conn.execute("DELETE FROM deliveries WHERE id = 9")  # the high-water mark must survive the rebuild
        conn.commit()
        conn.close()
        return db

    def _assert_migrated(self, db: Path) -> None:
        conn = desk_d.open_db(db)
        try:
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='deliveries'").fetchone()[0]
            self.assertIn("'dismissed'", sql)
            self.assertIn("'sending'", sql)
            row = conn.execute("SELECT id, prompt_text, status, attempts FROM deliveries").fetchone()
            self.assertEqual((row["id"], row["prompt_text"], row["status"], row["attempts"]), (3, "one", "held", 30))
            idx = {r["name"] for r in conn.execute("PRAGMA index_list(deliveries)").fetchall()}
            self.assertIn("idx_deliveries_status_next", idx)
            conn.execute("UPDATE deliveries SET status = 'dismissed' WHERE id = 3")
            cur = conn.execute(
                "INSERT INTO deliveries(owner, target_agent, prompt_text, status, created_at) VALUES ('ops', 'x', 'p', 'queued', 'now')"
            )
            self.assertGreater(cur.lastrowid, 9, "AUTOINCREMENT never rewinds past a deleted max id")
            conn.commit()
        finally:
            conn.close()
        # Second open is a no-op (idempotent) and keeps the rows.
        self.assertFalse(desk_d._migrate_deliveries_status_check_if_needed(desk_d.open_db(db)))

    def test_rebuilds_table_without_dismissed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = self._legacy_db(td, "'queued', 'sending', 'delivered', 'held', 'failed', 'uncertain'", EXTRA_COLS)
            self._assert_migrated(db)

    def test_rebuilds_oldest_table_without_sending_or_newer_columns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = self._legacy_db(td, "'queued', 'delivered', 'held', 'failed'", "")
            self._assert_migrated(db)

    def test_fresh_database_allows_dismissed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn = desk_d.open_db(Path(td) / "desk.db")
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='deliveries'").fetchone()[0]
            conn.close()
            self.assertIn("'dismissed'", sql)


class StuckDeliveryOpsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.timezone.utc)
        self.d = desk_d.DeskDaemon(Path(self.tmp.name) / "desk.db", transport=_NoopTransport(), now_fn=lambda: self.now)
        self.addCleanup(self.d.close)

    def test_retry_requeues_with_fresh_budget(self) -> None:
        did = _seed(self.d, "held")
        res = self.d.retry_delivery(did)
        self.assertEqual(res, {"ok": True, "id": did, "status": "queued"})
        row = self.d.conn.execute("SELECT * FROM deliveries WHERE id = ?", (did,)).fetchone()
        self.assertEqual((row["status"], row["attempts"], row["last_error"]), ("queued", 0, None))
        self.assertEqual(row["next_attempt_at"], desk_d.iso_utc(self.now))
        with self.assertRaises(KeyError):
            self.d.retry_delivery(did)  # no longer stuck: 404, never a second requeue
        with self.assertRaises(KeyError):
            self.d.retry_delivery(999)

    def test_retry_refuses_expired_text(self) -> None:
        did = _seed(self.d, "failed", prompt=desk_d.EXPIRED_PROMPT_TEXT)
        with self.assertRaises(ValueError):
            self.d.retry_delivery(did)
        self.assertEqual(_status(self.d, did), "failed")

    def test_dismiss_then_undo_restores_previous_status(self) -> None:
        did = _seed(self.d, "failed", attempts=2)
        res = self.d.dismiss_delivery(did)
        self.assertEqual(_status(self.d, did), "dismissed")
        self.assertEqual(res["undo_seconds"], 6)
        with self.assertRaises(desk_d.UndoConflictError):
            self.d.undismiss_deliveries([did], "wrong-token")
        self.assertEqual(self.d.undismiss_deliveries([did], res["undo_token"])["restored"], 1)
        self.assertEqual(_status(self.d, did), "failed")
        with self.assertRaises(desk_d.UndoConflictError):
            self.d.undismiss_deliveries([did], res["undo_token"])  # token is single-use

    def test_undo_window_closes(self) -> None:
        did = _seed(self.d, "held")
        tok = self.d.dismiss_delivery(did)["undo_token"]
        self.now += dt.timedelta(seconds=desk_d.DELIVERY_UNDO_GRACE_SECONDS + 1)
        with self.assertRaises(desk_d.UndoConflictError):
            self.d.undismiss_deliveries([did], tok)
        self.assertEqual(_status(self.d, did), "dismissed")

    def test_dismissed_rows_never_drain(self) -> None:
        did = _seed(self.d, "held")
        self.d.dismiss_delivery(did)
        self.d.drain_deliveries()
        self.assertEqual(_status(self.d, did), "dismissed")

    def test_dismiss_all_and_retry_all(self) -> None:
        a, b = _seed(self.d, "held"), _seed(self.d, "failed")
        ok = _seed(self.d, "delivered")
        res = self.d.dismiss_all_deliveries()
        self.assertEqual((res["count"], res["ids"]), (2, [a, b]))
        self.assertEqual(_status(self.d, ok), "delivered")
        self.d.undismiss_deliveries(res["ids"], res["undo_token"])
        self.assertEqual((_status(self.d, a), _status(self.d, b)), ("held", "failed"))
        expired = _seed(self.d, "failed", prompt=desk_d.EXPIRED_PROMPT_TEXT)
        self.assertEqual(self.d.retry_all_deliveries()["count"], 2)
        self.assertEqual((_status(self.d, a), _status(self.d, b), _status(self.d, expired)), ("queued", "queued", "failed"))
        self.assertEqual(self.d.dismiss_all_deliveries(), {"ok": True, "count": 1, "ids": [expired], "undo_seconds": 6,
                                                           "undo_token": self.d.conn.execute(
                                                               "SELECT json_extract(value, '$.token') FROM meta WHERE key = ?",
                                                               (f"delivery_dismissed:{expired}",)).fetchone()[0]})

    def test_dismiss_and_undismiss_multipart_chain_atomically_preserves_ordering(self) -> None:
        now_str = desk_d.iso_utc(self.now)
        leg1 = _seed(self.d, "held", prompt="part 1/3", attempts=30, created_at=now_str)
        leg2 = _seed(self.d, "queued", prompt="part 2/3", attempts=0, last_error="", created_at=now_str,
                     after_delivery_id=leg1, next_attempt_at=now_str)
        leg3 = _seed(self.d, "queued", prompt="part 3/3", attempts=0, last_error="", created_at=now_str,
                     after_delivery_id=leg2, next_attempt_at=now_str)

        # Dismissing leg 1 atomically dismisses the entire 3-leg dependent chain (0 queued/held left).
        res = self.d.dismiss_delivery(leg1)
        self.assertEqual(res["id"], leg1)
        self.assertEqual(res["ids"], [leg1, leg2, leg3])
        self.assertEqual([_status(self.d, i) for i in (leg1, leg2, leg3)], ["dismissed", "dismissed", "dismissed"])
        rem = self.d.conn.execute(
            "SELECT COUNT(*) FROM deliveries WHERE status IN ('queued', 'held', 'failed', 'uncertain')"
        ).fetchone()[0]
        self.assertEqual(rem, 0)

        # Undoing via the root id (single-row /undismiss route) restores the full chain atomically.
        undone = self.d.undismiss_deliveries([leg1], res["undo_token"])
        self.assertEqual(undone, {"ok": True, "ids": [leg1, leg2, leg3], "restored": 3})
        rows = [
            self.d.conn.execute("SELECT status, after_delivery_id, next_attempt_at FROM deliveries WHERE id = ?", (i,)).fetchone()
            for i in (leg1, leg2, leg3)
        ]
        self.assertEqual([(r["status"], r["after_delivery_id"]) for r in rows], [
            ("held", None),
            ("queued", leg1),
            ("queued", leg2),
        ])
        self.assertEqual((rows[1]["next_attempt_at"], rows[2]["next_attempt_at"]), (now_str, now_str))

        # Ordering predicate: draining while leg 1 is held must NOT deliver leg 2 or leg 3.
        sent: list[str] = []

        class _RecordingTransport:
            def __init__(self, fail_first: bool) -> None:
                self.fail_first = fail_first

            def deliver(self, owner, target_agent, prompt_text):
                sent.append(prompt_text)
                if self.fail_first and prompt_text == "part 1/3":
                    return ("retry", "busy")
                return ("delivered", "ok")

        self.d.transport = _RecordingTransport(fail_first=True)
        self.d.drain_deliveries()
        self.assertEqual(sent, [])

        # Retrying leg 1 when leg 1 defers still blocks legs 2 & 3 behind the ordering predicate.
        self.d.retry_delivery(leg1)
        self.d.drain_deliveries()
        self.assertEqual(sent, ["part 1/3"])
        self.assertEqual([_status(self.d, i) for i in (leg1, leg2, leg3)], ["queued", "queued", "queued"])

        # Once leg 1 delivers, legs 2 and 3 unlock and deliver in strict order.
        sent.clear()
        self.now += dt.timedelta(seconds=desk_d.RETRY_BACKOFF_SECONDS + 5)
        self.d.transport = _RecordingTransport(fail_first=False)
        self.d.drain_deliveries()
        self.assertEqual(sent, ["part 1/3", "part 2/3", "part 3/3"])
        self.assertEqual([_status(self.d, i) for i in (leg1, leg2, leg3)], ["delivered", "delivered", "delivered"])

    def test_dismiss_all_cascades_and_undismiss_all_restores_multipart_chain(self) -> None:
        now_str = desk_d.iso_utc(self.now)
        leg1 = _seed(self.d, "failed", prompt="part 1/2", attempts=4, created_at=now_str)
        leg2 = _seed(self.d, "queued", prompt="part 2/2", attempts=0, last_error="", created_at=now_str,
                     after_delivery_id=leg1, next_attempt_at=now_str)
        solo = _seed(self.d, "held", prompt="solo", attempts=30, created_at=now_str)

        res = self.d.dismiss_all_deliveries()
        self.assertEqual(res["count"], 3)
        self.assertEqual(res["ids"], [leg1, leg2, solo])
        self.assertEqual([_status(self.d, i) for i in (leg1, leg2, solo)], ["dismissed", "dismissed", "dismissed"])

        undone = self.d.undismiss_deliveries(res["ids"], res["undo_token"])
        self.assertEqual(undone["restored"], 3)
        self.assertEqual([_status(self.d, i) for i in (leg1, leg2, solo)], ["failed", "queued", "held"])

    def test_bulk_dismiss_and_undo_exceeding_500_cascaded_rows_restores_all_atomically(self) -> None:
        now_str = desk_d.iso_utc(self.now)
        owner = _owner()
        # Seed 101 chains x 5 legs = 505 deliveries (> MAX_STUCK_DELIVERY_BATCH == 500).
        roots: list[int] = []
        tails: list[int] = []
        with self.d.conn:
            for c in range(101):
                cur = self.d.conn.execute(
                    "INSERT INTO deliveries(owner, target_agent, prompt_text, status, attempts, last_error, created_at) "
                    "VALUES (?, ?, ?, 'held', 30, 'busy', ?)",
                    (owner, f"{owner}-orchestrator", f"chain {c} part 1", now_str),
                )
                prev_id = int(cur.lastrowid)
                roots.append(prev_id)
                for leg in range(2, 6):
                    cur_n = self.d.conn.execute(
                        "INSERT INTO deliveries(owner, target_agent, prompt_text, status, attempts, next_attempt_at, "
                        "created_at, after_delivery_id) VALUES (?, ?, ?, 'queued', 0, ?, ?, ?)",
                        (owner, f"{owner}-orchestrator", f"chain {c} part {leg}", now_str, now_str, prev_id),
                    )
                    prev_id = int(cur_n.lastrowid)
                    tails.append(prev_id)

        self.assertEqual(len(roots) + len(tails), 505)
        res = self.d.dismiss_all_deliveries()
        self.assertEqual(res["count"], 505)
        self.assertEqual(len(res["ids"]), 505)
        self.assertEqual(
            self.d.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'dismissed'").fetchone()[0],
            505,
        )

        # Resolve full 505-row batch directly from undo_token (token-only, no ids list needed).
        undone = self.d.undismiss_deliveries(None, res["undo_token"])
        self.assertEqual(undone["restored"], 505)
        self.assertEqual(len(undone["ids"]), 505)
        self.assertEqual(
            self.d.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'held'").fetchone()[0],
            101,
        )
        self.assertEqual(
            self.d.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'queued'").fetchone()[0],
            404,
        )
        # Batch meta record is consumed atomically (single-use token).
        with self.assertRaises(desk_d.UndoConflictError):
            self.d.undismiss_deliveries(None, res["undo_token"])

        # Re-dismiss and undo passing all 505 ids explicitly (HTTP client shape) also succeeds.
        res2 = self.d.dismiss_all_deliveries()
        self.assertEqual(res2["count"], 505)
        undone2 = self.d.undismiss_deliveries(res2["ids"], res2["undo_token"])
        self.assertEqual(undone2["restored"], 505)
        self.assertEqual(
            self.d.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'dismissed'").fetchone()[0],
            0,
        )


class HeldDeliveriesListTests(unittest.TestCase):
    def test_list_is_bounded_redacted_and_plain(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            now = dt.datetime.now(dt.timezone.utc)
            d = desk_d.DeskDaemon(db, transport=_NoopTransport(), now_fn=lambda: now)
            try:
                first = _seed(d, "held", subject="x" * 200, prompt=f"token {SECRET}",
                              last_error=f"timeout talking to {LOCAL_PATH} {SECRET}",
                              created_at=desk_d.iso_utc(now - dt.timedelta(seconds=120)))
                for _ in range(25):
                    _seed(d, "failed", attempts=2)
                _seed(d, "dismissed")
            finally:
                d.close()
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                rows = system_status.load_held_deliveries(conn, now_ts=now.timestamp())
            finally:
                conn.close()
        self.assertEqual(len(rows), system_status.MAX_HELD_DELIVERIES)
        head = rows[0]
        self.assertEqual(set(head), {"id", "code", "owner", "subject_preview", "reason", "attempts", "age_s", "status"})
        self.assertEqual(head["id"], first)
        self.assertLessEqual(len(head["subject_preview"]), 80)
        self.assertEqual(head["reason"], "The agent didn't answer in time")
        self.assertGreaterEqual(head["age_s"], 119)
        blob = json.dumps(rows)
        for leak in (SECRET, LOCAL_PATH, ".ssh", "prompt_text", "last_error", "token "):
            self.assertNotIn(leak, blob)
        self.assertTrue(all(r["status"] in ("held", "failed") for r in rows))

    def test_alert_text_is_plain_english(self) -> None:
        self.assertEqual(system_status.stuck_deliveries_alert_text(1), "1 message couldn't be delivered")
        self.assertEqual(system_status.stuck_deliveries_alert_text(3), "3 messages couldn't be delivered")


class StuckDeliveryHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "desk.db"
        self.app = deck_pwa.DeckApp(
            db_path=self.db, token=TOKEN, dry_run_deliveries=True,
            config=steer_config.load_steer_config(use_starter_only=True),
        )
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = ThreadingHTTPServer(("127.0.0.1", port), deck_pwa.make_handler(self.app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{port}"
        d = desk_d.DeskDaemon(self.db, transport=_NoopTransport())
        try:
            self.held = _seed(d, "held")
            self.failed = _seed(d, "failed", attempts=3)
        finally:
            d.close()

    def _post(self, path: str, body=None, *, token=TOKEN):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(self.base + path, data=json.dumps(body or {}).encode(), headers=headers, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode() or "{}")
            finally:
                exc.close()

    def _status(self, did: int) -> str:
        d = desk_d.DeskDaemon(self.db, transport=_NoopTransport())
        try:
            return _status(d, did)
        finally:
            d.close()

    def test_requires_auth(self) -> None:
        self.assertEqual(self._post(f"/api/deliveries/{self.held}/retry", token="")[0], 401)
        self.assertEqual(self._status(self.held), "held")

    def test_bad_ids_and_verbs(self) -> None:
        for path in ("/api/deliveries/abc/retry", "/api/deliveries/0/retry", "/api/deliveries/-1/dismiss",
                     "/api/deliveries/1e3/retry", "/api/deliveries/1/2/retry"):
            self.assertEqual(self._post(path)[0], 400, path)
        self.assertEqual(self._post(f"/api/deliveries/{self.held}/explode")[0], 404)
        self.assertEqual(self._post("/api/deliveries/424242/retry")[0], 404)

    def test_retry_dismiss_undo_round_trip(self) -> None:
        st, body = self._post(f"/api/deliveries/{self.held}/retry")
        self.assertEqual((st, body["status"]), (200, "queued"))
        self.assertEqual(self._post(f"/api/deliveries/{self.held}/retry")[0], 404, "a second retry is a no-op 404")
        st, body = self._post(f"/api/deliveries/{self.failed}/dismiss")
        self.assertEqual(st, 200)
        self.assertEqual(self._status(self.failed), "dismissed")
        self.assertEqual(self._post(f"/api/deliveries/{self.failed}/undismiss", {"undo_token": "nope"})[0], 409)
        st, _ = self._post(f"/api/deliveries/{self.failed}/undismiss", {"undo_token": body["undo_token"]})
        self.assertEqual((st, self._status(self.failed)), (200, "failed"))

    def test_bulk_routes(self) -> None:
        st, body = self._post("/api/deliveries/dismiss-all")
        self.assertEqual((st, body["count"]), (200, 2))
        self.assertEqual(self._post("/api/deliveries/undismiss-all", {"ids": ["1"], "undo_token": "x"})[0], 400)
        st, undone = self._post("/api/deliveries/undismiss-all", {"undo_token": body["undo_token"]})
        self.assertEqual((st, undone["restored"]), (200, 2))
        st, body2 = self._post("/api/deliveries/dismiss-all")
        self.assertEqual((st, body2["count"]), (200, 2))
        st, undone2 = self._post("/api/deliveries/undismiss-all", {"ids": body2["ids"], "undo_token": body2["undo_token"]})
        self.assertEqual((st, undone2["restored"]), (200, 2))
        st, body = self._post("/api/deliveries/retry-all")
        self.assertEqual((st, body["count"]), (200, 2))
        self.assertEqual(self._post("/api/deliveries/retry-all")[1]["count"], 0)


if __name__ == "__main__":
    unittest.main()
