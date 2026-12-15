#!/usr/bin/env python3
"""1-tap workspace "Catch me up" rollup: POST /api/workspace/<owner>/catchup + catchup_cooldowns in /api/state."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import deck_views
import demo_mode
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
        self.assertIn(f"candidates: {codes['ops_waiting']})", prompt)
        self.assertIn("Send ONE card", prompt)
        self.assertIn("390px status-rollup visual", prompt)
        for phrase in ("As of", "On you", "Nothing needs you.", "Status rollup", "first catch-up: last 24h",
                       "Re-check live state", "Next / Watch", "--topic catchup-ops"):
            self.assertIn(phrase, prompt)
        self.assertIn(f"For steer notice use --topic catchup-ops --parent {res['code']} without --closes", prompt)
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
        self.addCleanup(app.close)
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

    def test_demo_shutdown_closes_app_before_removing_db_with_pending_catchup(self) -> None:
        def serve(server):
            self.assertTrue(server.deck_app.request_workspace_catchup("ops")["ok"])

        close = deck_pwa.DeckApp.close

        def close_with_db(app):
            self.assertTrue(app.db_path.is_file())
            close(app)

        with (
            mock.patch.object(ThreadingHTTPServer, "serve_forever", autospec=True, side_effect=serve) as serving,
            mock.patch.object(deck_pwa.DeckApp, "close", autospec=True, side_effect=close_with_db) as closing,
            mock.patch.object(threading, "Timer") as timer,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(deck_pwa.main(["--demo", "--port", "0"]), 0)

        app = serving.call_args.args[0].deck_app
        self.assertFalse(app.db_path.parent.exists())
        timer.assert_called_once()
        timer.return_value.start.assert_called_once()
        timer.call_args.args[1]()
        closing.assert_called_once_with(app)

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
        self.assertIn(f"--parent {second['code']}", prompt)
        self.assertNotIn(f"--parent {first['code']}", prompt)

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

    def test_catchup_settles_waiting_items_before_the_rollup(self) -> None:
        # Settling what is handled is step 0 of both prompts, and a tap with nothing Waiting carries no step 0.
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            res = d.request_workspace_catchup("ops", waiting_codes=["OS11", "OS12"], cooldown_seconds=0)
            skilled = d.request_workspace_catchup("ops", waiting_codes=["OS11"], catchup_skill="catch-up", cooldown_seconds=0)
            empty = d.request_workspace_catchup("ops", waiting_codes=[], cooldown_seconds=0)
            prompts = {
                r["code"]: r["prompt_text"]
                for r in d.conn.execute("SELECT i.code, d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id")
            }
        finally:
            d.close()
        for code, cands in ((res["code"], "OS11,OS12"), (skilled["code"], "OS11")):
            prompt = prompts[code]
            self.assertIn(f"For steer ask use --topic catchup-ops --closes {code}", prompt)
            self.assertIn(f"For steer notice use --topic catchup-ops --parent {code} without --closes", prompt)
            self.assertIn(f"steer done {code} --proof", prompt)
            step0 = prompt.index("0) Settle each Waiting item before the rollup")
            self.assertLess(step0, prompt.index("1) "))
            for phrase in ('steer done CODE --proof "<what shipped, where to check>"',
                           f"the rollup's --closes after {code} (at most {desk_d.MAX_CLOSES_CODES} codes in all; "
                           f"candidates: {cands})",
                           "Close nothing you did not check",
                           "Count an item settled only on its matching closed_24h entry in steer owed --workspace ops --json",
                           "absence from owed when that output says complete: true and its as_of (the desk's snapshot "
                           "time, not when you read it) is after the close was processed",
                           "If completeness or timing is unknown (complete false, as_of missing or older), put "
                           '"settlement unconfirmed" under Next / Watch'):
                self.assertIn(phrase, prompt)
            self.assertNotIn("do not fit there", prompt)
            for stale in ("no longer lists it", "truncated is empty"):
                self.assertNotIn(stale, prompt, "absence alone is no proof: the owed list can be cut or old")
        self.assertNotIn("0) Settle", prompts[empty["code"]])
        self.assertNotIn("candidates:", prompts[empty["code"]])

    def test_catchup_skill_counts_settled_only_on_a_close_or_a_complete_owed_list(self) -> None:
        # The owed list can be cut (truncated) or read from a snapshot older than a queued close, so the bundled
        # skill, like both prompts, never takes absence alone as proof.
        text = (Path(desk_d.__file__).resolve().parent / "skills" / "catch-up" / "SKILL.md").read_text(encoding="utf-8")
        for phrase in ("matching `closed_24h` entry in `steer owed --workspace ops --json`", "says `complete: true`",
                       "its `as_of` (the desk's snapshot time, not when you read it) is after the close was processed",
                       "(`complete` false, `as_of` missing or older), report \"settlement unconfirmed\""):
            self.assertIn(phrase, text)
        for stale in ("no longer lists it", "`truncated` is empty"):
            self.assertNotIn(stale, text)

    def test_catchup_settle_step_fits_the_closes_limit_and_names_the_rest(self) -> None:
        # A card acts on at most MAX_CLOSES_CODES --closes codes. The request keeps its slot, so eleven Waiting items
        # offer nine candidates and name the other two as items to close one by one or list as still owed.
        waiting = [f"OS{n}" for n in range(21, 32)]
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            res = d.request_workspace_catchup("ops", waiting_codes=waiting, catchup_skill="catch-up")
            prompt = d.conn.execute(
                "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id WHERE i.code = ?", (res["code"],)
            ).fetchone()["prompt_text"]
        finally:
            d.close()
        room = desk_d.MAX_CLOSES_CODES - 1
        self.assertIn(f"candidates: {','.join(waiting[:room])})", prompt)
        self.assertIn(f"; {', '.join(waiting[room:])} do not fit there: close each with steer done CODE --proof "
                      "or list it under Next / Watch as still owed", prompt)
        self.assertNotIn(f"{waiting[room - 1]},{waiting[room]}", prompt)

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
        # The settle step names the owed list's own `truncated` field, so look for the sanitizer's cut marker itself.
        self.assertNotIn("[truncated to fit gate limit", prompt)
        self.assertTrue(prompt.endswith("Never one card per item."))

    def _app_with_catchup_playbook(self, toml_text: str, *, create_skill: bool = True, symlink_skill: bool = False) -> deck_pwa.DeckApp:
        root = Path(self.tmp.name)
        toml_path = root / "routines.toml"
        toml_path.write_text(toml_text, encoding="utf-8")
        skills = root / "skills"
        skills.mkdir(exist_ok=True)
        outside = root / "outside"
        outside.mkdir(exist_ok=True)
        (outside / "SKILL.md").write_text("SECRET-OUTSIDE", encoding="utf-8")
        if symlink_skill:
            os.symlink(outside, skills / "catch-up")
        elif create_skill:
            (skills / "catch-up").mkdir(exist_ok=True)
            (skills / "catch-up" / "SKILL.md").write_text(
                "---\nname: catch-up\ndescription: Ops catch-up playbook.\n---\n\n# Ops catch-up\nCheck CI and deploys.\n",
                encoding="utf-8",
            )
        cfg = json.loads(json.dumps(steer_config.DEFAULT_STARTER_CONFIG))
        cfg["runtime"]["routines"] = [{
            "owner": "ops",
            "config": str(toml_path),
            "db": str(root / "routines.db"),
            "skills_dir": str(skills),
        }]
        return deck_pwa.DeckApp(
            db_path=self.db_path,
            token="tok_catchup_test_123456789",
            dry_run_deliveries=True,
            config=steer_config.validate_config(cfg),
            skills_dir=skills,
            now_fn=self.clock,
        )

    def test_catchup_uses_workspace_skill_when_readable_and_keeps_plumbing(self) -> None:
        codes = self._seed()
        app = self._app_with_catchup_playbook(
            """
[routine.catch-up]
mode = "routine"
skill = "catch-up"
trigger = "on-demand"
trigger_label = "Catch me up button"
"""
        )
        res = app.request_workspace_catchup("ops")
        self.assertTrue(res["ok"])
        self.assertEqual(res.get("skill"), "catch-up")

        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            prompt = d.conn.execute(
                "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id WHERE i.code = ?",
                (res["code"],),
            ).fetchone()["prompt_text"]
        finally:
            d.close()
        self.assertIn("workspace `catch-up` skill (SKILL.md)", prompt)
        self.assertNotIn("Re-check live state now (PRs, project tracker", prompt)
        for plumbing in (
            f"({res['code']}, ops, 15:00Z)",
            "first catch-up: last 24h",
            codes["ops_waiting"],
            f"candidates: {codes['ops_waiting']})",
            f"--closes {res['code']}",
            "--topic catchup-ops",
            f"steer ack {res['code']}",
            "Never one card per item.",
        ):
            self.assertIn(plumbing, prompt)
        self.assertNotIn(str(self.tmp.name), prompt)

    def test_catchup_falls_back_when_skill_missing_disabled_or_symlinked(self) -> None:
        # 1. Missing SKILL.md -> fail closed to built-in default prompt.
        app_missing = self._app_with_catchup_playbook(
            '[routine.catch-up]\nmode = "routine"\nskill = "catch-up"\ntrigger = "on-demand"\n',
            create_skill=False,
        )
        res1 = app_missing.request_workspace_catchup("ops")
        self.assertTrue(res1["ok"])
        self.assertNotIn("skill", res1)
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            p1 = d.conn.execute(
                "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id WHERE i.code = ?",
                (res1["code"],),
            ).fetchone()["prompt_text"]
        finally:
            d.close()
        self.assertIn("Re-check live state now", p1)
        self.assertNotIn("workspace `catch-up` skill", p1)

        # 2. Symlinked skill directory -> refused unread, falls back to built-in prompt.
        self.now[0] += dt.timedelta(minutes=10)
        app_link = self._app_with_catchup_playbook(
            '[routine.catch-up]\nmode = "routine"\nskill = "catch-up"\ntrigger = "on-demand"\n',
            create_skill=False,
            symlink_skill=True,
        )
        res2 = app_link.request_workspace_catchup("ops")
        self.assertTrue(res2["ok"])
        self.assertNotIn("skill", res2)
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            p2 = d.conn.execute(
                "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id WHERE i.code = ?",
                (res2["code"],),
            ).fetchone()["prompt_text"]
        finally:
            d.close()
        self.assertIn("Re-check live state now", p2)
        self.assertNotIn("SECRET-OUTSIDE", p2)

        # 3. Disabled catch-up playbook -> falls back to built-in prompt.
        self.now[0] += dt.timedelta(minutes=10)
        os.unlink(Path(self.tmp.name) / "skills" / "catch-up")
        app_disabled = self._app_with_catchup_playbook(
            '[routine.catch-up]\nmode = "routine"\nskill = "catch-up"\ntrigger = "on-demand"\nenabled = false\n',
            create_skill=True,
        )
        res3 = app_disabled.request_workspace_catchup("ops")
        self.assertTrue(res3["ok"])
        self.assertNotIn("skill", res3)

        # 4. Invalid/raising provider directly on DeskDaemon -> fails closed cleanly.
        self.now[0] += dt.timedelta(minutes=10)
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            res4 = d.request_workspace_catchup("ops", catchup_skill="../etc/passwd")
            self.assertNotIn("skill", res4)
            self.now[0] += dt.timedelta(minutes=10)
            res5 = d.request_workspace_catchup("ops", catchup_skill_provider=lambda _o: (_ for _ in ()).throw(RuntimeError("boom")))
            self.assertNotIn("skill", res5)
        finally:
            d.close()

    def test_demo_mode_seeded_catchup_uses_demo_skill(self) -> None:
        root = Path(self.tmp.name)
        db_path = root / "demo.db"
        demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
        app = deck_pwa.DeckApp(
            db_path=db_path,
            demo_mode=True,
            config=steer_config.load_steer_config(use_starter_only=True),
            now_fn=self.clock,
        )
        self.addCleanup(app.close)
        res = app.request_workspace_catchup("ops")
        self.assertTrue(res["ok"])
        self.assertEqual(res.get("skill"), "catch-up")

    def test_skill_backed_catchup_persists_immutable_skill_ref_and_hides_topic_key(self) -> None:
        app = self._app_with_catchup_playbook(
            """
[routine.catch-up]
mode = "routine"
skill = "catch-up"
trigger = "on-demand"
trigger_label = "Catch me up button"
"""
        )
        # 1. Real skill-backed catch-up dispatch persists an execution token bound to the dump code.
        req1 = app.request_workspace_catchup("ops")
        self.assertTrue(req1["ok"])
        self.assertEqual(req1.get("skill"), "catch-up")

        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            exec_row = d.conn.execute(
                "SELECT value FROM meta WHERE key = ?",
                (f"{desk_d.CATCHUP_EXEC_META_PREFIX}{req1['code'].upper()}",),
            ).fetchone()
            self.assertIsNotNone(exec_row)

            # Rollup notice explicitly referencing the server-created dump code via parent_code consumes the token.
            rollup_notice = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Ops catch-up", body="Nothing needs you.",
                topic_key="catchup-ops", parent_code=req1["code"],
            )
            # Single-use consumption: pending execution token is deleted once bound.
            after_row = d.conn.execute(
                "SELECT value FROM meta WHERE key = ?",
                (f"{desk_d.CATCHUP_EXEC_META_PREFIX}{req1['code'].upper()}",),
            ).fetchone()
            self.assertIsNone(after_row)
        finally:
            d.close()

        state1 = app.get_state()
        by_code1 = {it["code"]: it for it in state1["items"]}
        n_item = by_code1[rollup_notice["code"]]
        self.assertNotIn("topic_key", n_item)
        self.assertEqual(n_item.get("skill_ref"), {"owner": "ops", "id": "catch-up", "label": "catch-up"})
        n_detail = app.get_item(rollup_notice["code"])
        self.assertNotIn("topic_key", n_detail)
        self.assertEqual(n_detail.get("skill_ref"), {"owner": "ops", "id": "catch-up", "label": "catch-up"})
        # Confirm the persisted skill_ref resolves cleanly to a real routine detail (no 404).
        ref = n_item["skill_ref"]
        detail = app.get_routine_detail(ref["owner"], ref["id"])
        self.assertIsNotNone(detail)
        self.assertEqual(detail["skill_status"], "ok")

        # 2. Second skill-backed catch-up linked explicitly via closes_codes (even without topic_key).
        self.now[0] = self.now[0] + dt.timedelta(minutes=6)
        req2 = app.request_workspace_catchup("ops")
        self.assertTrue(req2["ok"])
        self.assertEqual(req2.get("skill"), "catch-up")
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            rollup_question = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="question",
                subject="Ops catch-up decision", body="One decision needs you.",
                closes_codes=[req2["code"]],
                options=[{"key": "A", "label": "Ship", "recommended": True}, {"key": "B", "label": "Wait"}],
            )
        finally:
            d.close()

        # 3. Third pending catch-up dump stays in Waiting and never gets skill_ref or leaks topic_key.
        self.now[0] = self.now[0] + dt.timedelta(minutes=6)
        req3 = app.request_workspace_catchup("ops")
        state2 = app.get_state()
        by_code2 = {it["code"]: it for it in state2["items"]}
        for it in state2["items"]:
            self.assertNotIn("topic_key", it)
        for w in state2["waiting"]:
            self.assertNotIn("topic_key", w)
            self.assertNotIn("skill_ref", w)
        self.assertEqual(
            by_code2[rollup_question["code"]].get("skill_ref"),
            {"owner": "ops", "id": "catch-up", "label": "catch-up"},
        )
        dump_detail = app.get_item(req3["code"])
        self.assertNotIn("topic_key", dump_detail)
        self.assertNotIn("skill_ref", dump_detail)

    def test_fallback_catchup_records_no_skill_ref_and_clears_stale_exec(self) -> None:
        # Fallback (no skill configured) catch-up must NOT record catchup_exec or attach skill_ref.
        app_plain = self._app()
        req_plain = app_plain.request_workspace_catchup("ops")
        self.assertTrue(req_plain["ok"])
        self.assertNotIn("skill", req_plain)
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            self.assertIsNone(
                d.conn.execute(
                    "SELECT value FROM meta WHERE key = ?",
                    (f"{desk_d.CATCHUP_EXEC_META_PREFIX}{req_plain['code'].upper()}",),
                ).fetchone()
            )
            plain_rollup = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Fallback rollup", body="No skill used.",
                topic_key="catchup-ops", parent_code=req_plain["code"],
            )
        finally:
            d.close()
        self.assertNotIn("skill_ref", app_plain.get_item(plain_rollup["code"]))

        # Even if an earlier skill-backed catch-up went unanswered, a subsequent fallback catch-up
        # clears the stale execution token so the fallback rollup cannot inherit it.
        self.now[0] = self.now[0] + dt.timedelta(minutes=6)
        app_skill = self._app_with_catchup_playbook(
            """
[routine.catch-up]
mode = "routine"
skill = "catch-up"
trigger = "on-demand"
"""
        )
        req_skill = app_skill.request_workspace_catchup("ops")
        self.assertEqual(req_skill.get("skill"), "catch-up")

        self.now[0] = self.now[0] + dt.timedelta(minutes=6)
        app_fallback = self._app_with_catchup_playbook("", create_skill=False)
        req_fb = app_fallback.request_workspace_catchup("ops")
        self.assertNotIn("skill", req_fb)
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            fb_rollup = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="question",
                subject="Fallback after stale skill tap", body="Built-in prompt only.",
                topic_key="catchup-ops", closes_codes=[req_fb["code"]],
                options=[{"key": "A", "label": "Ack", "recommended": True}, {"key": "B", "label": "Hold"}],
            )
        finally:
            d.close()
        fb_detail = app_fallback.get_item(fb_rollup["code"])
        self.assertNotIn("skill_ref", fb_detail)

    def test_forged_and_ordinary_cards_fail_closed_for_skill_ref(self) -> None:
        app = self._app_with_catchup_playbook(
            """
[routine.catch-up]
mode = "routine"
skill = "catch-up"
trigger = "on-demand"
"""
        )
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            # 1. Forged/ordinary same-owner cards with topic_key='catchup-ops' and NO pending catch-up execution.
            forged_notice = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Forged catch-up notice", body="Never dispatched.", topic_key="catchup-ops",
            )
            forged_question = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="question",
                subject="Forged catch-up question", body="Never dispatched.", topic_key="catchup-ops",
                options=[{"key": "A", "label": "Yes", "recommended": True}, {"key": "B", "label": "No"}],
            )
            action_card = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="action",
                subject="Manual step", body="Do a thing.", topic_key="catchup-ops",
            )
            normal_card = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Normal deploy note", body="All green.", topic_key="ops:deploy",
            )
            cross_owner_topic = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Wrong topic owner", body="Body.", topic_key="catchup-product",
            )
            alert_card = d.upsert_alert_item(
                owner="ops", alert_key="ops:err-1", subject="Alert", body="Spike.",
                target_agent="ops-orchestrator", alert_meta={"severity": "watch", "alert_key": "ops:err-1"},
            )
            d.conn.execute("UPDATE items SET topic_key = 'catchup-ops' WHERE code = ?", (alert_card["code"],))
            # Even a manually injected meta row on an alert or with mismatched owner must fail closed.
            d.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (
                    f"{desk_d.ITEM_SKILL_REF_META_PREFIX}{alert_card['id']}",
                    json.dumps({"owner": "ops", "id": "catch-up", "label": "catch-up"}),
                ),
            )
            d.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (
                    f"{desk_d.ITEM_SKILL_REF_META_PREFIX}{normal_card['id']}",
                    json.dumps({"owner": "product", "id": "catch-up", "label": "catch-up"}),
                ),
            )
            d.conn.commit()
        finally:
            d.close()

        for card in (forged_notice, forged_question, action_card, normal_card, cross_owner_topic, alert_card):
            item_view = app.get_item(card["code"])
            self.assertNotIn("topic_key", item_view)
            self.assertNotIn("skill_ref", item_view, f"expected fail-closed for {card['code']}")

        # 2. Single-use execution token: after the legitimate rollup consumes it, a second same-owner card
        #    cannot forge attribution via topic_key OR by replaying parent_code/closes_codes.
        req = app.request_workspace_catchup("ops")
        self.assertEqual(req.get("skill"), "catch-up")
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            legit = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Real catch-up", body="First rollup.",
                topic_key="catchup-ops", parent_code=req["code"],
            )
            self.assertEqual(
                app.get_item(legit["code"]).get("skill_ref"),
                {"owner": "ops", "id": "catch-up", "label": "catch-up"},
            )
            replay = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="question",
                subject="Replayed catch-up", body="Second card trying to steal attribution.",
                topic_key="catchup-ops", parent_code=req["code"], closes_codes=[req["code"]],
                options=[{"key": "A", "label": "Go", "recommended": True}, {"key": "B", "label": "Stop"}],
            )
        finally:
            d.close()
        self.assertNotIn("skill_ref", app.get_item(replay["code"]))

        # 3. In-place refresh of an open skill-backed notice with non-skill content clears prior skill_ref.
        self.now[0] = self.now[0] + dt.timedelta(minutes=6)
        req_live = app.request_workspace_catchup("ops")
        self.assertEqual(req_live.get("skill"), "catch-up")
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            live_notice = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Live catch-up v1", body="Skill-backed summary.",
                topic_key="catchup-ops", parent_code=req_live["code"],
            )
            self.assertEqual(
                app.get_item(live_notice["code"]).get("skill_ref"),
                {"owner": "ops", "id": "catch-up", "label": "catch-up"},
            )
            refreshed = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Unrelated overwrite", body="Replaced without a new skill-backed catch-up.",
                topic_key="catchup-ops",
            )
            self.assertTrue(refreshed.get("updated"))
            self.assertEqual(refreshed["code"], live_notice["code"])
        finally:
            d.close()
        self.assertNotIn("skill_ref", app.get_item(live_notice["code"]))

        # 4. Dismissing a pending Waiting catch-up dump revokes its execution token.
        self.now[0] = self.now[0] + dt.timedelta(minutes=6)
        req_dismissed = app.request_workspace_catchup("ops")
        self.assertEqual(req_dismissed.get("skill"), "catch-up")
        app.dismiss_waiting(req_dismissed["code"])
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            after_dismiss = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="After dismiss", body="Should not inherit dismissed catch-up.",
                topic_key="catchup-ops", closes_codes=[req_dismissed["code"]],
            )
        finally:
            d.close()
        self.assertNotIn("skill_ref", app.get_item(after_dismiss["code"]))

        # 5. Direct serialize_item without an execution-bound skill_ref fails closed and strips topic_key.
        direct = deck_views.serialize_item({
            "id": 99, "code": "O99", "owner": "ops", "kind": "notice",
            "subject": "Rollup", "body": "Nothing needs you.", "topic_key": "catchup-ops",
        })
        self.assertNotIn("topic_key", direct)
        self.assertNotIn("skill_ref", direct)

    def test_persisted_skill_ref_is_immutable_across_config_changes(self) -> None:
        app_initial = self._app_with_catchup_playbook(
            """
[routine.catch-up]
mode = "routine"
skill = "catch-up"
trigger = "on-demand"
"""
        )
        req = app_initial.request_workspace_catchup("ops")
        self.assertEqual(req.get("skill"), "catch-up")
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            rollup = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Ops catch-up", body="All green.",
                topic_key="catchup-ops", parent_code=req["code"],
            )
        finally:
            d.close()

        expected_ref = {"owner": "ops", "id": "catch-up", "label": "catch-up"}
        self.assertEqual(app_initial.get_item(rollup["code"]).get("skill_ref"), expected_ref)

        # Later config change 1: remove the catch-up playbook entirely from config.
        app_removed = self._app_with_catchup_playbook("", create_skill=False)
        state_removed = app_removed.get_state()
        by_code_removed = {it["code"]: it for it in state_removed["items"]}
        self.assertEqual(by_code_removed[rollup["code"]].get("skill_ref"), expected_ref)
        self.assertEqual(app_removed.get_item(rollup["code"]).get("skill_ref"), expected_ref)

        # Later config change 2: point [routine.catch-up] to a different skill slug.
        root = Path(self.tmp.name)
        renamed_dir = root / "skills" / "renamed-catchup"
        renamed_dir.mkdir(parents=True, exist_ok=True)
        (renamed_dir / "SKILL.md").write_text("---\nname: renamed-catchup\n---\n# Renamed\n", encoding="utf-8")
        app_renamed = self._app_with_catchup_playbook(
            """
[routine.catch-up]
mode = "routine"
skill = "renamed-catchup"
trigger = "on-demand"
""",
            create_skill=False,
        )
        state_renamed = app_renamed.get_state()
        by_code_renamed = {it["code"]: it for it in state_renamed["items"]}
        self.assertEqual(by_code_renamed[rollup["code"]].get("skill_ref"), expected_ref)
        self.assertEqual(app_renamed.get_item(rollup["code"]).get("skill_ref"), expected_ref)

    def test_unrelated_notice_during_pending_catchup_cannot_steal_exec_marker(self) -> None:
        app = self._app_with_catchup_playbook(
            """
[routine.catch-up]
mode = "routine"
skill = "catch-up"
trigger = "on-demand"
"""
        )
        # Round 1: unrelated notices (even with bare topic_key='catchup-ops') sent while a
        # skill-backed catch-up is pending must get skill_ref=None AND leave catchup_exec:<CODE>
        # intact for the genuine rollup referencing the request as its parent.
        req1 = app.request_workspace_catchup("ops")
        self.assertEqual(req1.get("skill"), "catch-up")
        exec_key1 = f"{desk_d.CATCHUP_EXEC_META_PREFIX}{req1['code'].upper()}"

        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            unrelated_topic = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Unrelated same-topic notice", body="Bare topic_key only.",
                topic_key="catchup-ops",
            )
            unrelated_normal = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Unrelated deploy notice", body="Deploy finished.",
                topic_key="ops:deploy",
            )
            # Pending marker must still be intact after both unrelated notices.
            marker_still_intact = d.conn.execute(
                "SELECT value FROM meta WHERE key = ?", (exec_key1,)
            ).fetchone()
            self.assertIsNotNone(marker_still_intact)
        finally:
            d.close()

        self.assertIsNone(app.get_item(unrelated_topic["code"]).get("skill_ref"))
        self.assertIsNone(app.get_item(unrelated_normal["code"]).get("skill_ref"))

        # Now the genuine rollup arrives with the explicit request parent and claims the marker.
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            genuine1 = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="notice",
                subject="Genuine ops catch-up", body="Nothing needs you.",
                topic_key="catchup-ops", parent_code=req1["code"],
            )
            marker_after = d.conn.execute(
                "SELECT value FROM meta WHERE key = ?", (exec_key1,)
            ).fetchone()
            self.assertIsNone(marker_after)
        finally:
            d.close()

        expected = {"owner": "ops", "id": "catch-up", "label": "catch-up"}
        self.assertEqual(app.get_item(genuine1["code"]).get("skill_ref"), expected)

        # Round 2: same protection when a decision links to the request.
        self.now[0] = self.now[0] + dt.timedelta(minutes=6)
        req2 = app.request_workspace_catchup("ops")
        self.assertEqual(req2.get("skill"), "catch-up")
        exec_key2 = f"{desk_d.CATCHUP_EXEC_META_PREFIX}{req2['code'].upper()}"

        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            early_noise = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="question",
                subject="Unrelated question on catchup topic", body="Not the rollup.",
                topic_key="catchup-ops",
                options=[{"key": "A", "label": "Yes", "recommended": True}, {"key": "B", "label": "No"}],
            )
            self.assertIsNotNone(
                d.conn.execute("SELECT value FROM meta WHERE key = ?", (exec_key2,)).fetchone()
            )
            genuine2 = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="question",
                subject="Genuine catch-up question", body="One item needs you.",
                parent_code=req2["code"],
                options=[{"key": "A", "label": "Ship", "recommended": True}, {"key": "B", "label": "Wait"}],
            )
            self.assertIsNone(
                d.conn.execute("SELECT value FROM meta WHERE key = ?", (exec_key2,)).fetchone()
            )
        finally:
            d.close()

        self.assertIsNone(app.get_item(early_noise["code"]).get("skill_ref"))
        self.assertEqual(app.get_item(genuine2["code"]).get("skill_ref"), expected)

    def test_collect_routines_merges_catchup_button_last_run_at(self):
        import system_status
        routines_toml = Path(self.tmp.name) / "routines.toml"
        routines_toml.write_text(
            '[routine.catch-up]\n'
            'mode = "routine"\n'
            'trigger = "on-demand"\n'
            'trigger_label = "Catch me up button"\n'
            'title = "Summarize fleet health"\n'
            'skill = "catch-up"\n',
            encoding="utf-8",
        )
        d = desk_d.DeskDaemon(self.db_path, now_fn=self.clock)
        try:
            d.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("workspace_catchup_at:ops", "2026-12-10T15:48:16Z"),
            )
            d.conn.commit()
        finally:
            d.close()
        cfg = {
            "local_owner": "ops",
            "runtime": {
                "routines": [
                    {"owner": "ops", "config": str(routines_toml), "db": str(Path(self.tmp.name) / "missing.db")},
                ]
            },
        }
        rows = system_status.collect_routines(cfg, db_path=self.db_path)
        cu = next(r for r in rows if r["owner"] == "ops" and r["id"] == "catch-up")
        self.assertEqual(cu["status"], "on-demand")
        self.assertEqual(cu["last_run_at"], "2026-12-10T15:48:16Z")
        # URI delimiter characters (# and ?) in the DB path must be percent-encoded so mode=ro holds.
        delim_dir = Path(self.tmp.name) / "dir#1?x=2"
        delim_dir.mkdir()
        delim_db = delim_dir / "desk#test?a=1.db"
        d2 = desk_d.DeskDaemon(delim_db, now_fn=self.clock)
        try:
            d2.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("workspace_catchup_at:ops", "2026-12-10T16:00:00Z"),
            )
            d2.conn.commit()
        finally:
            d2.close()
        rows2 = system_status.collect_routines(cfg, db_path=delim_db)
        cu2 = next(r for r in rows2 if r["owner"] == "ops" and r["id"] == "catch-up")
        self.assertEqual(cu2["last_run_at"], "2026-12-10T16:00:00Z")


if __name__ == "__main__":
    unittest.main()
