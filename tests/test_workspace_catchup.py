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
        self.assertEqual(res["waiting_codes"], [codes["ops_waiting"]])
        self.assertEqual(res["alert_codes"], [])
        self.assertEqual(res["cooldown_until"], "2026-12-06T15:05:00Z")

        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            rows = d.conn.execute(
                "SELECT owner, target_agent, prompt_text FROM deliveries WHERE item_id IS NULL"
            ).fetchall()
        finally:
            d.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["owner"], rows[0]["target_agent"]), ("ops", "ops-orchestrator"))
        prompt = rows[0]["prompt_text"]
        self.assertIn("Desk catch-up", prompt)
        self.assertIn(codes["ops_waiting"], prompt)
        self.assertNotIn(codes["product_waiting"], prompt)
        self.assertIn(f"--closes {codes['ops_waiting']}", prompt)
        self.assertIn("ONE concise status card", prompt)
        self.assertIn("390px visual", prompt)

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


if __name__ == "__main__":
    unittest.main()
