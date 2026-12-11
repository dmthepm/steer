#!/usr/bin/env python3
"""'Ask agent to close' from a System alert row is bound to that alert's workspace (Security round on 6f97e18).

The row sent a card code alone. The server found the card by that code and checked the Sentry issue against the
owner of the row it FOUND, so an Ops alert that references a code only Product has picked Product's card and
queued a closeout for Product's active issue. The client now sends the alert's workspace and the server compares
it, exactly, inside the transaction before anything is queued. A code two workspaces share is still refused.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import deck_pwa  # noqa: E402
import desk_d  # noqa: E402

TOKEN = "tok_closeout_owner_123456789abcdef"


class AlertCloseoutOwnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "desk.db"
        self.iw_path = self.root / "incident-watch.db"
        self.assertTrue({"ops", "product"} <= set(desk_d.OWNERS))
        d = desk_d.DeskDaemon(self.db_path, transport=None)
        try:
            # Only Product has a card with this code.
            self.code = d.upsert_alert_item(
                owner="product", alert_key="sentry:web-1", subject="Checkout 500s", body="Spike in 500s",
                alert_meta={"alert_key": "sentry:web-1", "severity": "urgent", "short_id": "WEB-1"},
            )["code"]
        finally:
            d.close()
        # Incident Watch: Product's issue is active, and an Ops issue references the same card code.
        with closing(sqlite3.connect(self.iw_path)) as conn:
            conn.execute("""CREATE TABLE issues (business TEXT, issue_id TEXT, short_id TEXT, status TEXT,
                            severity TEXT, steer_card_code TEXT, last_seen TEXT)""")
            conn.executemany("INSERT INTO issues VALUES (?, ?, ?, 'open', 'P0', ?, '2026-12-10T10:00:00Z')",
                             [("product", "111", "WEB-1", self.code), ("ops", "222", "OPS-1", self.code)])
            conn.commit()
        self.app = deck_pwa.DeckApp(db_path=self.db_path, token=TOKEN, dry_run_deliveries=True,
                                    incident_watch_db=self.iw_path, closeout_db=self.root / "closeout.db")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(self.app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{srv.server_address[1]}"

    def ask(self, body):
        req = urllib.request.Request(
            self.base + "/api/alert-close-request", data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def queued(self):
        """(deliveries, closeout intents) as (owner, ...) rows: what a request left behind."""
        with closing(sqlite3.connect(self.db_path)) as conn:
            return (conn.execute("SELECT owner, target_agent FROM deliveries ORDER BY id").fetchall(),
                    conn.execute("SELECT owner, business, issue_id, steer_card_code FROM sentry_closeout_intents ORDER BY id").fetchall())

    def test_an_ops_alert_never_closes_out_the_card_only_product_has(self) -> None:
        self.assertEqual(self.queued(), ([], []))
        # The Ops alert row's tap: (ops, code). The code names exactly one card, and it is Product's.
        status, body = self.ask({"code": self.code, "owner": "ops"})
        self.assertEqual(status, 404, body)
        self.assertEqual(self.queued(), ([], []), "zero deliveries, zero intents")
        self.assertNotIn("product", json.dumps(body), "the refusal does not say whose card it found")
        # The same check where it lives, inside the daemon's transaction.
        d = desk_d.DeskDaemon(self.db_path, transport=None)
        try:
            for wrong in ("ops", "Product", " product", "never-existed", ""):
                with self.subTest(expected_owner=wrong), self.assertRaises(KeyError):
                    d.request_sentry_closeout(self.code, expected_owner=wrong, incident_watch_db=self.iw_path,
                                              closeout_db=self.root / "closeout.db")
                self.assertFalse(d.conn.in_transaction)
        finally:
            d.close()
        self.assertEqual(self.queued(), ([], []))

    def test_a_supplied_owner_is_an_exact_id_never_an_omission(self) -> None:
        for bad in ("", False, 0, [], {}, None, ["product"]):
            with self.subTest(owner=bad):
                status, body = self.ask({"code": self.code, "owner": bad})
                self.assertEqual((status, body.get("error")), (400, "invalid owner"))
        self.assertEqual(self.queued(), ([], []))

    def test_the_alerts_own_workspace_closes_out_its_card_and_a_shared_code_is_still_refused(self) -> None:
        status, body = self.ask({"code": self.code, "owner": "product"})
        self.assertEqual((status, body.get("owner"), body.get("business"), body.get("issue_id")), (200, "product", "product", "111"), body)
        deliveries, intents = self.queued()
        self.assertEqual([o for o, _ in deliveries], ["product"])
        self.assertEqual(intents, [("product", "product", "111", self.code)])
        # A card's own button names no workspace: the code must name one card, as before.
        status, body = self.ask({"code": self.code})
        self.assertEqual((status, body.get("coalesced")), (200, True), body)
        # Ops gets a card with the same code (a legacy twin is stored in another spelling): the code no longer
        # names one card, whoever asks.
        d = desk_d.DeskDaemon(self.db_path, transport=None)
        try:
            twin = d.upsert_alert_item(
                owner="ops", alert_key="sentry:ops-1", subject="Queue backlog", body="Backlog",
                alert_meta={"alert_key": "sentry:ops-1", "severity": "urgent", "short_id": "OPS-1"})
            with d.conn:
                d.conn.execute("UPDATE items SET code = ? WHERE id = ?", (self.code.lower(), twin["id"]))
        finally:
            d.close()
        before = self.queued()
        for body_in in ({"code": self.code, "owner": "ops"}, {"code": self.code, "owner": "product"}, {"code": self.code}):
            with self.subTest(body=body_in):
                status, body = self.ask(body_in)
                self.assertEqual(status, 400, body)
        self.assertEqual(self.queued(), before, "a shared code queues nothing")


if __name__ == "__main__":
    unittest.main()
