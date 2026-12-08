#!/usr/bin/env python3
"""1-tap workspace "Catch me up" rollup: POST /api/workspace/<owner>/catchup + catchup_cooldowns in /api/state."""

from __future__ import annotations

import datetime as dt
import json
import socket
import sys
import tempfile
import threading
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


class WorkspaceCatchupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "desk.db"
        self.now = [dt.datetime(2026, 12, 6, 15, 0, tzinfo=dt.timezone.utc)]
        self.clock = lambda: self.now[0]

    def _app(self, **kw) -> deck_pwa.DeckApp:
        return deck_pwa.DeckApp(
            db_path=self.db_path, token="tok_catchup_test_123456789", dry_run_deliveries=True,
            config=steer_config.load_steer_config(use_starter_only=True), now_fn=self.clock, **kw,
        )

    def _serve(self, app: deck_pwa.DeckApp) -> str:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = ThreadingHTTPServer(("127.0.0.1", port), deck_pwa.make_handler(app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{port}"

    def _post(self, url: str, body: bytes, *, token: str = "tok_catchup_test_123456789", ctype: str = "application/json"):
        headers = {"Content-Type": ctype}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def _seed(self) -> dict:
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            w = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="question",
                              subject="Migrate staging DB?", body="Ready.")
            d.decide_item(w["code"], "steer", "Go ahead, report back")
            other = d.create_item(owner="product", target_agent="product-orchestrator", kind="question",
                                  subject="Pricing copy?", body="Draft ready.")
            d.decide_item(other["code"], "steer", "Tighten headline")
            return {"ops_waiting": w["code"], "product_waiting": other["code"]}
        finally:
            d.close()

    def test_catchup_enqueues_one_prompt_with_exact_waiting_codes_and_cooldown(self) -> None:
        codes = self._seed()
        app = self._app()
        base = self._serve(app)

        status, res = self._post(f"{base}/api/workspace/ops/catchup", b"{}")
        self.assertEqual(status, 200, res)
        self.assertTrue(res["ok"])
        self.assertEqual(res["owner"], "ops")
        self.assertRegex(str(res.get("code") or ""), r"^D\d+$")
        self.assertEqual(res["waiting_codes"], [codes["ops_waiting"]])
        self.assertEqual(res["alert_codes"], [])
        self.assertEqual(res["cooldown_until"], "2026-12-06T15:05:00Z")

        # Catch me up appears immediately in Activity > Working as a real Waiting card.
        waiting_now = app.get_state()["waiting"]
        catchup_row = next((w for w in waiting_now if w["code"] == res["code"]), None)
        self.assertIsNotNone(catchup_row)
        self.assertEqual(catchup_row["owner"], "ops")
        self.assertEqual(catchup_row["kind"], "dump")
        self.assertIn("Catch me up", catchup_row["subject"])

        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            rows = d.conn.execute(
                "SELECT d.owner, d.target_agent, d.prompt_text, i.code FROM deliveries d "
                "JOIN items i ON i.id = d.item_id WHERE i.topic_key = 'catchup-ops'"
            ).fetchall()
        finally:
            d.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["owner"], rows[0]["target_agent"], rows[0]["code"]), ("ops", "ops-orchestrator", res["code"]))
        prompt = rows[0]["prompt_text"]
        self.assertIn("Desk catch-up", prompt)
        self.assertIn(f"steer ack {res['code']}", prompt)
        self.assertIn(codes["ops_waiting"], prompt)
        self.assertNotIn(codes["product_waiting"], prompt)
        self.assertIn(f"--closes {codes['ops_waiting']}", prompt)
        self.assertIn("Send ONE card", prompt)
        self.assertIn("390px status-rollup visual", prompt)
        for phrase in ("As of", "On you", "Nothing needs you.", "Status rollup", "first catch-up: last 24h",
                       "Re-check live state", "Next / Watch", "--topic catchup-ops"):
            self.assertIn(phrase, prompt)
        self.assertNotIn("--parent", prompt)
        self.assertLess(len(prompt), desk_d.MAX_GATE_PROMPT_CHARS - 1500)

        # Cooldown: second tap is refused with 429 and queues nothing
        self.now[0] += dt.timedelta(seconds=60)
        status2, res2 = self._post(f"{base}/api/workspace/ops/catchup", b"{}")
        self.assertEqual(status2, 429)
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["reason"], "cooldown")
        self.assertEqual(res2["cooldown_until"], "2026-12-06T15:05:00Z")

        state = app.get_state()
        self.assertEqual(state["catchup_cooldowns"], {"ops": "2026-12-06T15:05:00Z"})

        # Other workspaces have independent cooldowns
        status3, res3 = self._post(f"{base}/api/workspace/product/catchup", b"{}")
        self.assertEqual(status3, 200, res3)
        self.assertEqual(res3["waiting_codes"], [codes["product_waiting"]])

        # After the cooldown the workspace can be asked again and the state map clears
        self.now[0] += dt.timedelta(minutes=10)
        self.assertEqual(app.get_state()["catchup_cooldowns"], {})
        status4, res4 = self._post(f"{base}/api/workspace/ops/catchup", b"{}")
        self.assertEqual(status4, 200, res4)

    def test_catchup_validation_auth_and_csrf(self) -> None:
        app = self._app()
        base = self._serve(app)
        status, res = self._post(f"{base}/api/workspace/nope/catchup", b"{}")
        self.assertEqual(status, 400)
        self.assertIn("unknown workspace", res["error"])
        status_u, _ = self._post(f"{base}/api/workspace/ops/catchup", b"{}", token="")
        self.assertEqual(status_u, 401)
        status_c, _ = self._post(f"{base}/api/workspace/ops/catchup", b"{}", ctype="text/plain")
        self.assertEqual(status_c, 415)

    def test_catchup_works_in_demo_mode_and_lists_open_alerts(self) -> None:
        app = deck_pwa.DeckApp(
            db_path=self.db_path, demo_mode=True,
            config=steer_config.load_steer_config(use_starter_only=True), now_fn=self.clock,
        )
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            alert = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice",
                                  subject="Checkout 500 spike", body="Spike.")
            d.conn.execute(
                "UPDATE items SET alert_meta_json = ? WHERE code = ?",
                (json.dumps({"severity": "urgent"}), alert["code"]),
            )
            d.conn.commit()
        finally:
            d.close()
        res = app.request_workspace_catchup("ops")
        self.assertTrue(res["ok"])
        self.assertEqual(res["alert_codes"], [alert["code"]])
        self.assertIn("ops", app.get_state()["catchup_cooldowns"])


    def test_second_catchup_threads_onto_previous_card_and_time(self) -> None:
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            first = d.request_workspace_catchup("ops")
            self.assertTrue(first["ok"])
            first_prompt = d.conn.execute(
                "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id "
                "WHERE i.code = ? ORDER BY d.id DESC LIMIT 1",
                (first["code"],),
            ).fetchone()["prompt_text"]
            self.assertIn("first catch-up: last 24h", first_prompt)
            # The orchestrator answers with a catch-up card on the workspace topic, auto-clearing the Waiting row.
            self.now[0] += dt.timedelta(minutes=2)
            card = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice",
                                 subject="Nothing needs you; migration ships tonight", body="Nothing needs you.",
                                 topic_key="catchup-ops")
            # Another workspace's catch-up card must not leak into ops.
            d.create_item(owner="product", target_agent="product-orchestrator", kind="notice",
                          subject="Product status", body="Nothing needs you.", topic_key="catchup-product")
            self.now[0] += dt.timedelta(hours=3, minutes=30)
            second = d.request_workspace_catchup("ops")
            self.assertTrue(second["ok"])
            prompt = d.conn.execute(
                "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id "
                "WHERE i.code = ? ORDER BY d.id DESC LIMIT 1",
                (second["code"],),
            ).fetchone()["prompt_text"]
            meta = d.conn.execute(
                "SELECT value FROM meta WHERE key = ?", (f"{desk_d.WORKSPACE_CATCHUP_META_PREFIX}ops",)
            ).fetchone()["value"]
        finally:
            d.close()
        self.assertIn(f"Last catch-up: {card['code']} at 2026-12-06T15:02:00Z", prompt)
        self.assertIn(f"--topic catchup-ops --parent {card['code']}", prompt)
        self.assertNotIn("first catch-up: last 24h", prompt)
        self.assertIn(f"({second['code']}, ops, 18:32Z)", prompt)
        self.assertEqual(meta, "2026-12-06T18:32:00Z")
        self.assertLess(len(prompt), desk_d.MAX_GATE_PROMPT_CHARS - 1500)

    def test_catchup_waiting_row_accepts_live_ack_and_autoclears_on_rollup(self) -> None:
        app = self._app()
        res = app.request_workspace_catchup("ops")
        self.assertTrue(res["ok"])
        code = res["code"]
        waiting = app.get_state()["waiting"]
        self.assertEqual([w["code"] for w in waiting], [code])
        # Agent sends a live ack on the catch-up request card.
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            d.ack_item(owner="ops", code=code, status_text="Checking PRs and prod health")
        finally:
            d.close()
        w_after_ack = app.get_state()["waiting"][0]
        self.assertEqual(w_after_ack["waiting_ack"]["status"], "Checking PRs and prod health")
        # Orchestrator publishes the catch-up rollup card -> auto-clears the Catch me up Waiting row.
        self.now[0] += dt.timedelta(minutes=1)
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice",
                          subject="All clear", body="Nothing needs you.", topic_key="catchup-ops")
        finally:
            d.close()
        self.assertEqual([w["code"] for w in app.get_state()["waiting"]], [])

    def test_failed_prior_request_with_no_rollup_keeps_first_run_window(self) -> None:
        """A queued/failed prior catch-up request with no rollup card must not cut off the first-run window."""
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            first = d.request_workspace_catchup("ops")
            self.assertTrue(first["ok"])
            # Simulate failed delivery and no rollup card produced.
            d.conn.execute("UPDATE deliveries SET status = 'failed' WHERE id = (SELECT MAX(id) FROM deliveries)")
            d.conn.commit()
            self.now[0] += dt.timedelta(hours=2)
            second = d.request_workspace_catchup("ops")
            self.assertTrue(second["ok"])
            prompt = d.conn.execute(
                "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id "
                "WHERE i.code = ? ORDER BY d.id DESC LIMIT 1",
                (second["code"],),
            ).fetchone()["prompt_text"]
        finally:
            d.close()
        self.assertIn("No earlier catch-up (first catch-up: last 24h).", prompt)
        self.assertNotIn("Last catch-up:", prompt)
        self.assertNotIn("--parent", prompt)

    def test_newer_failed_request_after_older_rollup_anchors_to_older_rollup_timestamp(self) -> None:
        """A newer failed request after an older rollup must not advance the catch-up anchor timestamp."""
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            # 15:00Z request -> 15:02Z rollup card created.
            self.assertTrue(d.request_workspace_catchup("ops")["ok"])
            self.now[0] += dt.timedelta(minutes=2)
            card = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice",
                                 subject="Nothing needs you; baseline shipped", body="Nothing needs you.",
                                 topic_key="catchup-ops")
            # 18:02Z request fails/goes unanswered (meta advances to 18:02Z, no new card).
            self.now[0] += dt.timedelta(hours=3)
            self.assertTrue(d.request_workspace_catchup("ops")["ok"])
            d.conn.execute("UPDATE deliveries SET status = 'failed' WHERE id = (SELECT MAX(id) FROM deliveries)")
            d.conn.commit()
            # Next day 09:00Z request must still anchor strictly to the 2026-12-06T15:02:00Z rollup card.
            self.now[0] = dt.datetime(2026, 12, 7, 9, 0, tzinfo=dt.timezone.utc)
            third = d.request_workspace_catchup("ops")
            self.assertTrue(third["ok"])
            prompt = d.conn.execute(
                "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id "
                "WHERE i.code = ? ORDER BY d.id DESC LIMIT 1",
                (third["code"],),
            ).fetchone()["prompt_text"]
        finally:
            d.close()
        self.assertIn(f"Last catch-up: {card['code']} at 2026-12-06T15:02:00Z", prompt)
        self.assertNotIn("18:02", prompt)
        self.assertIn(f"--topic catchup-ops --parent {card['code']}", prompt)

    def test_catchup_prompt_with_many_codes_stays_under_gate_cap(self) -> None:
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            waiting = [f"OS{n}" for n in range(1000, 1040)]
            res = d.request_workspace_catchup("ops", waiting_codes=waiting)
            prompt = d.conn.execute(
                "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id "
                "WHERE i.code = ? ORDER BY d.id DESC LIMIT 1",
                (res["code"],),
            ).fetchone()["prompt_text"]
        finally:
            d.close()
        self.assertTrue(res["ok"])
        self.assertLessEqual(len(prompt), desk_d.MAX_GATE_PROMPT_CHARS)
        self.assertNotIn("truncated", prompt)
        self.assertIn("Never one card per item.", prompt)


if __name__ == "__main__":
    unittest.main()
