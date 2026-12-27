#!/usr/bin/env python3
"""HS327: FYI quiet hours (plain FYI notices never buzz the phone 6 PM - 7 AM) and the evening push audit."""

from __future__ import annotations

import datetime as dt
import io
import json
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import desk_d
import steer_config
import webpush

LA = "America/Los_Angeles"
TOKEN = "tok_quiet_test_123456789abcdef"


def local_ts(y: int, mo: int, d: int, h: int, mi: int = 0, tz: str = LA, fold: int = 0) -> float:
    return dt.datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(tz), fold=fold).timestamp()


class FakeSender:
    def __init__(self) -> None:
        self.calls = []

    def __call__(self, sub, payload, vapid, urgency="normal"):
        self.calls.append((sub["endpoint"], payload["code"], urgency))
        return 201, ""


class QuietHoursBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vapid = self.root / "vapid.json"
        self.d = desk_d.DeskDaemon(self.root / "desk.db")
        self.addCleanup(self.d.close)
        self.d.set_fyi_quiet_hours({"timezone": LA})
        webpush.ensure_push_table(self.d.conn)
        for ep in ("https://push.example/phone", "https://push.example/tablet"):
            webpush.save_subscription(self.d.conn, ep, "p", "a", desk_d.iso_utc())
        self.sender = FakeSender()

    def card(self, kind: str = "notice", urgency: str = "normal", **kw) -> str:
        return self.d.create_item(owner="ops", body="Body text", subject="Subject", kind=kind, urgency=urgency, **kw)["code"]

    def notify(self, code: str, at: float, urgency: str = "normal", event_key: str = "") -> dict:
        return webpush.notify_all(
            self.d.conn, "Ops", "Subject", code=code, event_key=event_key, urgency=urgency,
            vapid_path=self.vapid, sender_fn=self.sender, now_ts=at,
        )

    def states(self, code: str) -> list:
        rows = self.d.conn.execute("SELECT state FROM push_deliveries WHERE code = ? ORDER BY endpoint", (code,)).fetchall()
        return [r[0] for r in rows]


class FyiQuietHoldTests(QuietHoursBase):
    def test_fyi_inside_window_is_held_not_pushed_and_stays_on_deck(self) -> None:
        for h, mi in ((18, 5), (23, 59), (0, 0), (6, 59)):
            code = self.card()
            res = self.notify(code, local_ts(2026, 12, 7, h, mi))
            self.assertEqual((res["sent"], res["quiet_held"]), (0, 2), (h, mi))
            self.assertEqual(self.states(code), ["quiet_held", "quiet_held"])
            row = self.d.conn.execute("SELECT status FROM items WHERE code = ?", (code,)).fetchone()
            self.assertEqual(row["status"], "open")
        self.assertEqual(self.sender.calls, [])

    def test_fyi_outside_window_pushes_normally(self) -> None:
        for h, mi in ((17, 55), (7, 5), (7, 0), (12, 0)):
            code = self.card()
            res = self.notify(code, local_ts(2026, 12, 7, h, mi))
            self.assertEqual((res["sent"], res["quiet_held"]), (2, 0), (h, mi))
            self.assertEqual(self.states(code), ["pushed", "pushed"])

    def test_questions_approvals_actions_alerts_and_urgent_are_never_held(self) -> None:
        at = local_ts(2026, 12, 7, 21, 0)
        codes = {
            "question": self.card("question", options=[{"key": "A", "label": "Yes"}]),
            "approval": self.card("approval"),
            "action": self.card("action", action_meta={"steps": ["Restart the worker"]}),
            "notice_with_options": self.card("notice", options=[{"key": "A", "label": "Got it"}]),
            "urgent_notice": self.card("notice", urgency="urgent"),
            "alert": self.d.upsert_alert_item(
                owner="ops", alert_key="disk:root", subject="Disk almost full", body="Root is at 92%.",
                alert_meta={"alert_key": "disk:root", "severity": "watch"},
            )["code"],
        }
        for label, code in codes.items():
            urgency = "urgent" if label == "urgent_notice" else "normal"
            res = self.notify(code, at, urgency=urgency)
            self.assertEqual((res["sent"], res["quiet_held"]), (2, 0), label)
        # An urgent card is never held even if a caller passes the wrong urgency.
        res = self.notify(codes["urgent_notice"], at, event_key=f"{codes['urgent_notice']}:rev:2")
        self.assertEqual((res["sent"], res["quiet_held"]), (2, 0))

    def test_toggle_off_pushes_fyi_at_night(self) -> None:
        self.d.set_fyi_quiet_hours({"enabled": False})
        code = self.card()
        res = self.notify(code, local_ts(2026, 12, 7, 21, 0))
        self.assertEqual((res["sent"], res["quiet_held"]), (2, 0))

    def test_held_fyi_never_buzzes_later(self) -> None:
        code = self.card()
        self.notify(code, local_ts(2026, 12, 7, 22, 0))
        morning = local_ts(2026, 12, 8, 7, 30)
        fb = webpush.flush_due_fallbacks(self.d.conn, vapid_path=self.vapid, sender_fn=self.sender, now_ts=morning)
        self.assertEqual(fb["sent"], 0)
        res = self.notify(code, morning)  # same event key again (e.g. a replayed sync tick)
        self.assertEqual((res["sent"], res["deduped"]), (0, 2))
        self.assertEqual(self.sender.calls, [])
        self.assertEqual(self.states(code), ["quiet_held", "quiet_held"])

    def test_foreground_device_is_held_too_without_in_app_fallback(self) -> None:
        at = local_ts(2026, 12, 7, 20, 0)
        webpush.update_presence(self.d.conn, "https://push.example/phone", visible=True, now_ts=at)
        code = self.card()
        res = self.notify(code, at)
        self.assertEqual((res["deferred"], res["quiet_held"]), (0, 2))
        self.assertEqual(webpush.list_pending_in_app(self.d.conn, "https://push.example/phone"), [])

    def test_unknown_card_fails_open(self) -> None:
        res = self.notify("ZZ999", local_ts(2026, 12, 7, 21, 0))
        self.assertEqual((res["sent"], res["quiet_held"]), (2, 0))

    def test_window_uses_operator_timezone_and_custom_hours(self) -> None:
        code = self.card()
        # 21:00 in Los Angeles is 14:00 next day in Tokyo: outside the window there.
        self.d.set_fyi_quiet_hours({"timezone": "Asia/Tokyo"})
        self.assertFalse(webpush.fyi_quiet_hold(self.d.conn, code, now_ts=local_ts(2026, 12, 7, 21, 0)))
        self.d.set_fyi_quiet_hours({"timezone": LA, "start_hour": 22, "end_hour": 6})
        self.assertFalse(webpush.fyi_quiet_hold(self.d.conn, code, now_ts=local_ts(2026, 12, 7, 21, 30)))
        self.assertTrue(webpush.fyi_quiet_hold(self.d.conn, code, now_ts=local_ts(2026, 12, 7, 22, 0)))
        self.assertFalse(webpush.fyi_quiet_hold(self.d.conn, code, now_ts=local_ts(2026, 12, 8, 6, 0)))
        self.d.set_fyi_quiet_hours({"start_hour": 9, "end_hour": 17})  # non-wrapping window
        self.assertTrue(webpush.fyi_quiet_hold(self.d.conn, code, now_ts=local_ts(2026, 12, 7, 9, 0)))
        self.assertFalse(webpush.fyi_quiet_hold(self.d.conn, code, now_ts=local_ts(2026, 12, 7, 17, 0)))

    def test_prune_expires_old_quiet_held_rows(self) -> None:
        code = self.card()
        at = local_ts(2026, 12, 7, 22, 0)
        self.notify(code, at)
        self.assertEqual(webpush.prune_old_deliveries(self.d.conn, now_ts=at + 8 * 86400), 2)

    def test_flush_due_fallbacks_holds_deferred_and_failed_fyis_across_1800(self) -> None:
        before = local_ts(2026, 12, 7, 17, 58)
        after = local_ts(2026, 12, 7, 18, 2)
        morning = local_ts(2026, 12, 8, 8, 0)
        webpush.update_presence(self.d.conn, "https://push.example/phone", visible=True, now_ts=before)
        webpush.update_presence(self.d.conn, "https://push.example/tablet", visible=True, now_ts=before)
        deferred_fyi = self.card()
        deferred_decision = self.card(kind="decision", options=[{"key": "A", "label": "Ship"}])
        self.assertEqual(self.notify(deferred_fyi, before)["deferred"], 2)
        self.assertEqual(self.notify(deferred_decision, before)["deferred"], 2)

        # Separate daytime failures (backgrounded devices via failing sender) due for retry after 18:00.
        webpush.update_presence(self.d.conn, "https://push.example/phone", visible=False, now_ts=before + 60)
        webpush.update_presence(self.d.conn, "https://push.example/tablet", visible=False, now_ts=before + 60)
        fail_sender = lambda sub, payload, vapid, urgency="normal": (500, "upstream 500")
        failed_fyi = self.card()
        failed_urgent = self.card(urgency="urgent")
        self.assertEqual(
            webpush.notify_all(
                self.d.conn, "t", "b", code=failed_fyi, vapid_path=self.vapid,
                sender_fn=fail_sender, now_ts=before + 60,
            )["failed"],
            2,
        )
        self.assertEqual(
            webpush.notify_all(
                self.d.conn, "t", "b", code=failed_urgent, urgency="urgent", vapid_path=self.vapid,
                sender_fn=fail_sender, now_ts=before + 60,
            )["failed"],
            2,
        )
        self.d.conn.execute("UPDATE push_deliveries SET fallback_after = ?", (after - 1,))
        self.d.conn.commit()

        fb = webpush.flush_due_fallbacks(self.d.conn, vapid_path=self.vapid, sender_fn=self.sender, now_ts=after)
        self.assertEqual((fb["sent"], fb["quiet_held"]), (4, 4))
        sent_codes = sorted(code for _ep, code, _urg in self.sender.calls)
        self.assertEqual(sent_codes, sorted([deferred_decision, deferred_decision, failed_urgent, failed_urgent]))
        self.assertEqual(self.states(deferred_fyi), ["quiet_held", "quiet_held"])
        self.assertEqual(self.states(failed_fyi), ["quiet_held", "quiet_held"])
        self.assertEqual(self.states(deferred_decision), ["pushed", "pushed"])
        self.assertEqual(self.states(failed_urgent), ["pushed", "pushed"])
        # Terminal: morning flush sends nothing.
        self.sender.calls.clear()
        fb2 = webpush.flush_due_fallbacks(self.d.conn, vapid_path=self.vapid, sender_fn=self.sender, now_ts=morning)
        self.assertEqual((fb2["sent"], fb2["quiet_held"]), (0, 0))
        self.assertEqual(self.sender.calls, [])

    def test_notify_all_retry_holds_failed_daytime_fyi_across_1800(self) -> None:
        before = local_ts(2026, 12, 7, 17, 59)
        after = local_ts(2026, 12, 7, 18, 5)
        morning = local_ts(2026, 12, 8, 8, 0)
        fail_sender = lambda sub, payload, vapid, urgency="normal": (503, "down")
        fyi = self.card()
        decision = self.card(kind="decision", options=[{"key": "A", "label": "Yes"}])
        urgent = self.card(urgency="urgent")
        for code, urg in ((fyi, "normal"), (decision, "normal"), (urgent, "urgent")):
            res = webpush.notify_all(
                self.d.conn, "t", "b", code=code, urgency=urg, vapid_path=self.vapid,
                sender_fn=fail_sender, now_ts=before,
            )
            self.assertEqual(res["failed"], 2, code)

        # Retry after 18:00: plain FYI becomes terminally quiet_held; decision and urgent retry and push.
        res_fyi = self.notify(fyi, after)
        res_dec = self.notify(decision, after)
        res_urg = self.notify(urgent, after, urgency="urgent")
        self.assertEqual((res_fyi["sent"], res_fyi["quiet_held"]), (0, 2))
        self.assertEqual((res_dec["sent"], res_dec["quiet_held"]), (2, 0))
        self.assertEqual((res_urg["sent"], res_urg["quiet_held"]), (2, 0))
        self.assertEqual(self.states(fyi), ["quiet_held", "quiet_held"])
        self.assertEqual(self.states(decision), ["pushed", "pushed"])
        self.assertEqual(self.states(urgent), ["pushed", "pushed"])
        # Re-invoking notify_all in the morning dedupes the terminally held FYI.
        res_morning = self.notify(fyi, morning)
        self.assertEqual((res_morning["sent"], res_morning["deduped"], res_morning["quiet_held"]), (0, 2, 0))


class PushTableMigrationTests(unittest.TestCase):
    def test_state_check_migration_copies_rows_exactly(self) -> None:
        conn = sqlite3.connect(":memory:")
        old_ddl = webpush._push_deliveries_ddl("push_deliveries").replace(", 'quiet_held'", "")
        conn.execute(old_ddl)
        conn.execute(
            "INSERT INTO push_deliveries(event_key, code, endpoint, title, body, urgency, state, created_at, attempts, last_error)"
            " VALUES ('OS1:wake:2026-12-07T15:00:00Z', 'OS1', 'https://push.example/a', 't', 'b', 'normal', 'uncertain', 5.0, 2, 'timeout')"
        )
        webpush.ensure_push_table(conn)
        row = conn.execute("SELECT event_key, state, attempts, last_error FROM push_deliveries").fetchone()
        self.assertEqual(row, ("OS1:wake:2026-12-07T15:00:00Z", "uncertain", 2, "timeout"))
        conn.execute(
            "INSERT INTO push_deliveries(event_key, code, endpoint, title, body, state, created_at)"
            " VALUES ('OS2:new', 'OS2', 'https://push.example/a', 't', 'b', 'quiet_held', 6.0)"
        )
        webpush.ensure_push_table(conn)  # idempotent once current
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM push_deliveries").fetchone()[0], 2)


class QuietHoursConfigTests(unittest.TestCase):
    def test_defaults_and_strict_validation(self) -> None:
        prefs = steer_config.resolve_fyi_quiet_hours({"timezone": LA})
        self.assertEqual(prefs, {"enabled": True, "start_hour": 18, "end_hour": 7, "timezone": LA, "scope": "fyi"})
        self.assertTrue(steer_config.valid_timezone_name(steer_config.resolve_fyi_quiet_hours()["timezone"]))
        for bad in (
            {"enabled": "no"},
            {"start_hour": True},
            {"start_hour": 24},
            {"end_hour": "7"},
            {"start_hour": 7},
            {"timezone": "Mars/Olympus_Mons"},
            {"timezone": "../../etc/passwd"},
            {"quiet": True},
            ["enabled"],
        ):
            with self.assertRaises(ValueError, msg=bad):
                steer_config.resolve_fyi_quiet_hours(bad)

    def test_stored_value_reads_leniently_field_by_field(self) -> None:
        got = steer_config.load_fyi_quiet_hours(json.dumps({"enabled": False, "start_hour": 99, "timezone": "Asia/Tokyo"}))
        self.assertEqual((got["enabled"], got["start_hour"], got["timezone"]), (False, 18, "Asia/Tokyo"))
        self.assertTrue(steer_config.load_fyi_quiet_hours("{not json")["enabled"])
        self.assertTrue(steer_config.load_fyi_quiet_hours(None)["enabled"])

    def test_plain_fyi_rule(self) -> None:
        self.assertTrue(steer_config.is_plain_fyi("notice", [], "normal"))
        self.assertTrue(steer_config.is_plain_fyi("notice", [], "routine"))
        self.assertFalse(steer_config.is_plain_fyi("notice", [], "urgent"))
        self.assertFalse(steer_config.is_plain_fyi("notice", [{"key": "A"}], "normal"))
        self.assertFalse(steer_config.is_plain_fyi("notice", [], "normal", "disk:root"))
        for kind in ("question", "approval", "action", "dump"):
            self.assertFalse(steer_config.is_plain_fyi(kind, [], "normal"))


class EveningPushStatsTests(QuietHoursBase):
    def add_delivery(self, code: str, state: str, at: float, endpoint: str = "https://push.example/phone", evk: str = "") -> None:
        pushed_at = at if state == "pushed" else None
        self.d.conn.execute(
            "INSERT INTO push_deliveries(event_key, code, endpoint, title, body, state, created_at, pushed_at)"
            " VALUES (?, ?, ?, 't', 'b', ?, ?, ?)",
            (evk or f"{code}:new", code, endpoint, state, at, pushed_at),
        )
        self.d.conn.commit()

    def test_counts_events_by_local_hour_across_fall_back_dst(self) -> None:
        fyi_a, fyi_b, fyi_c = self.card(), self.card(), self.card()
        question = self.card("question", options=[{"key": "A", "label": "Yes"}])
        held = self.d.create_item(owner="product", body="Body", subject="Later", kind="notice")["code"]
        # 2026-11-01: LA falls back at 02:00. 18:30 PST is 02:30 UTC; 17:30 PST is 01:30 UTC (a UTC-hour bug counts it).
        self.add_delivery(fyi_a, "pushed", local_ts(2026, 11, 1, 18, 30))
        self.add_delivery(fyi_a, "pushed", local_ts(2026, 11, 1, 18, 31), endpoint="https://push.example/tablet")
        self.add_delivery(fyi_b, "pushed", local_ts(2026, 11, 1, 1, 30, fold=1))  # the repeated 01:30 (PST)
        self.add_delivery(fyi_c, "pushed", local_ts(2026, 11, 1, 17, 30))
        self.add_delivery(question, "pushed", local_ts(2026, 11, 1, 22, 0))
        self.add_delivery(question, "pushed", local_ts(2026, 11, 1, 16, 0), evk=f"{question}:rev:3")  # 00:00 UTC
        self.add_delivery(held, "quiet_held", local_ts(2026, 11, 1, 23, 0))
        self.add_delivery(held, "quiet_held", local_ts(2026, 11, 1, 23, 0), endpoint="https://push.example/tablet")
        self.add_delivery(question, "uncertain", local_ts(2026, 11, 1, 22, 0), evk=f"{question}:rev:2")
        self.add_delivery(fyi_c, "in_app_acked", local_ts(2026, 11, 1, 20, 0), evk=f"{fyi_c}:wake:x")
        self.add_delivery(fyi_c, "pushed", local_ts(2026, 10, 20, 20, 0), evk=f"{fyi_c}:old")  # outside 7 days

        stats = desk_d.evening_push_stats(self.d.conn, days=7, now_ts=local_ts(2026, 11, 3, 9, 0))
        self.assertEqual((stats["timezone"], stats["start_hour"], stats["end_hour"]), (LA, 18, 7))
        self.assertEqual(stats["total_pushes"], 5)
        self.assertEqual(stats["evening_pushes"], 3)  # fyi_a (once, two devices), fyi_b, question
        self.assertEqual(stats["evening_fyi_pushes"], 2)
        self.assertEqual(stats["quiet_held"], 1)
        self.assertEqual(stats["by_workspace"], {
            "ops": {"evening_pushes": 3, "evening_fyi_pushes": 2, "evening_urgent_pushes": 0, "quiet_held": 0},
            "product": {"evening_pushes": 0, "evening_fyi_pushes": 0, "evening_urgent_pushes": 0, "quiet_held": 1},
        })

    def test_spring_forward_and_timezone_override(self) -> None:
        fyi_a, fyi_b = self.card(), self.card()
        # 2026-03-08: LA springs forward. 18:10 PDT is 01:10 UTC the next day; 07:10 PDT is 14:10 UTC.
        self.add_delivery(fyi_a, "pushed", local_ts(2026, 3, 8, 18, 10))
        self.add_delivery(fyi_b, "pushed", local_ts(2026, 3, 8, 7, 10))
        now = local_ts(2026, 3, 9, 12, 0)
        stats = desk_d.evening_push_stats(self.d.conn, days=2, now_ts=now)
        self.assertEqual((stats["total_pushes"], stats["evening_pushes"], stats["evening_fyi_pushes"]), (2, 1, 1))
        # The same instants in Tokyo: 10:10 and 23:10 local, so only fyi_b lands in the evening.
        tokyo = desk_d.evening_push_stats(self.d.conn, days=2, now_ts=now, tz_name="Asia/Tokyo")
        self.assertEqual(tokyo["evening_pushes"], 1)
        late = desk_d.evening_push_stats(self.d.conn, days=2, now_ts=now, start_hour=20, end_hour=6)
        self.assertEqual(late["evening_pushes"], 0)
        with self.assertRaises(ValueError):
            desk_d.evening_push_stats(self.d.conn, days=0)
        with self.assertRaises(ValueError):
            desk_d.evening_push_stats(self.d.conn, tz_name="Nowhere/Land")

    def test_missing_push_table_reports_zero(self) -> None:
        conn = sqlite3.connect(":memory:")
        stats = desk_d.evening_push_stats(conn, now_ts=local_ts(2026, 12, 7, 9, 0), tz_name=LA)
        self.assertEqual((stats["total_pushes"], stats["evening_pushes"], stats["quiet_held"], stats["by_workspace"]), (0, 0, 0, {}))

    def test_cli_is_read_only(self) -> None:
        code = self.card()
        self.add_delivery(code, "pushed", local_ts(2026, 12, 6, 21, 0))
        self.d.close()
        db = self.root / "desk.db"
        con = sqlite3.connect(str(db))
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("PRAGMA journal_mode = DELETE")
        con.close()
        before = db.read_bytes()
        out = io.StringIO()
        with redirect_stdout(out):
            rc = desk_d.main(["--db", str(db), "evening-stats", "--days", "3"])
        self.assertEqual(rc, 0)
        stats = json.loads(out.getvalue())
        self.assertEqual(stats["days"], 3)
        self.assertEqual(db.read_bytes(), before)
        self.assertFalse((self.root / "desk.db-wal").exists())
        self.d = desk_d.DeskDaemon(db)


class QuietHoursPreferencesApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = deck_pwa.DeckApp(
            db_path=Path(self.tmp.name) / "desk.db", token=TOKEN, dry_run_deliveries=True,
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

    def _req(self, method: str, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Authorization": f"Bearer {TOKEN}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + "/api/preferences", data=data, headers=headers, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def test_get_defaults_and_put_toggle_persists(self) -> None:
        status, body = self._req("GET")
        self.assertEqual(status, 200)
        q = body["fyi_quiet_hours"]
        self.assertEqual((q["enabled"], q["start_hour"], q["end_hour"]), (True, 18, 7))
        status, body = self._req("PUT", {"fyi_quiet_hours": {"enabled": False, "timezone": "Asia/Tokyo"}})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["fyi_quiet_hours"], {"enabled": False, "start_hour": 18, "end_hour": 7, "timezone": "Asia/Tokyo", "scope": "fyi"})
        self.assertEqual(body["theme"]["resolved"], "dither-dark")
        self.assertFalse(self._req("GET")[1]["fyi_quiet_hours"]["enabled"])
        status, body = self._req("PUT", {"theme": "kyoto", "fyi_quiet_hours": {"enabled": True}})
        self.assertEqual((status, body["theme"]["resolved"], body["fyi_quiet_hours"]["enabled"]), (200, "kyoto", True))
        self.assertEqual(body["fyi_quiet_hours"]["timezone"], "Asia/Tokyo")

    def test_put_rejects_bad_quiet_payloads_without_partial_writes(self) -> None:
        self._req("PUT", {"fyi_quiet_hours": {"enabled": False, "timezone": LA}})
        for bad in (
            {"fyi_quiet_hours": {"enabled": "off"}},
            {"fyi_quiet_hours": {"timezone": "Mars/Olympus_Mons"}},
            {"fyi_quiet_hours": {"start_hour": 7}},
            {"fyi_quiet_hours": {"bogus": 1}},
            {"fyi_quiet_hours": []},
            {"fyi_quiet_hours": None},
            {"scheme": "dark"},
            {"theme": "kyoto", "fyi_quiet_hours": {"enabled": "yes"}},
            {"theme": "neon", "fyi_quiet_hours": {"enabled": True}},
        ):
            status, body = self._req("PUT", bad)
            self.assertEqual(status, 400, (bad, body))
        _, body = self._req("GET")
        self.assertEqual(body["theme"]["resolved"], "dither-dark")
        self.assertEqual(body["fyi_quiet_hours"], {"enabled": False, "start_hour": 18, "end_hour": 7, "timezone": LA, "scope": "fyi"})

    def test_put_round_trips_custom_hours_and_rejects_equal_hours(self) -> None:
        for start, end in ((20, 8), (9, 17), (0, 23)):
            status, body = self._req("PUT", {"fyi_quiet_hours": {"start_hour": start, "end_hour": end, "timezone": LA}})
            self.assertEqual(status, 200, body)
            self.assertEqual(body["fyi_quiet_hours"], {"enabled": True, "start_hour": start, "end_hour": end, "timezone": LA, "scope": "fyi"})
            self.assertEqual(self._req("GET")[1]["fyi_quiet_hours"]["start_hour"], start)
        for bad in ({"start_hour": 12, "end_hour": 12}, {"start_hour": 23}, {"start_hour": -1, "end_hour": 7}, {"end_hour": 24}):
            status, body = self._req("PUT", {"fyi_quiet_hours": bad})
            self.assertEqual(status, 400, (bad, body))
        self.assertEqual(self._req("GET")[1]["fyi_quiet_hours"], {"enabled": True, "start_hour": 0, "end_hour": 23, "timezone": LA, "scope": "fyi"})


class QuietFyiSettingsContractTests(unittest.TestCase):
    def test_settings_sheet_wires_the_toggle(self) -> None:
        js = (ROOT / "static/js/settings.js").read_text(encoding="utf-8")
        body = js.split("function renderSettingsBodyHtml() {", 1)[1].split("\n}\n", 1)[0]
        self.assertLess(body.index("renderPushRowHtml()"), body.index("renderQuietFyiRowHtml()"))
        self.assertIn('onclick="toggleQuietFyis()"', js)
        self.assertIn("Quiet FYIs (", js)
        self.assertIn("JSON.stringify({ fyi_quiet_hours: patch })", js)
        self.assertIn("resolvedOptions().timeZone", js)
        open_fn = js.split("function openSettingsSheet() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("quietFyiRequest()", open_fn)
        rerender = js.split("function rerenderSettingsSheet() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("syncQuietFyiRow();", rerender)

    def test_settings_sheet_wires_editable_hours(self) -> None:
        js = (ROOT / "static/js/settings.js").read_text(encoding="utf-8")
        row = js.split("function renderQuietFyiRowHtml() {", 1)[1].split("\n}\n", 1)[0]
        self.assertLess(row.index('id="setQuietRow"'), row.index('id="setQuietHoursRow"'))
        self.assertIn('quietHourSelectHtml("setQuietStart", "Quiet FYIs start hour")', row)
        self.assertIn('quietHourSelectHtml("setQuietEnd", "Quiet FYIs end hour")', row)
        self.assertIn('onchange="updateQuietFyiHours()"', js)
        update = js.split("async function updateQuietFyiHours() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("{ start_hour: Number(s.value), end_hour: Number(e.value) }", update)
        self.assertIn("patch.start_hour === patch.end_hour", update)
        self.assertIn("saveQuietFyis(patch", update)
        css = (ROOT / "static/css/components.css").read_text(encoding="utf-8")
        self.assertIn("#setQuietStart:focus-visible, #setQuietEnd:focus-visible", css)
        self.assertIn(".set-hours[hidden] { display: none; }", css)


class QuietScopeConfigTests(unittest.TestCase):
    def test_scope_defaults_to_fyi_and_accepts_both_values(self) -> None:
        self.assertEqual(steer_config.FYI_QUIET_SCOPES, ("fyi", "non_urgent"))
        self.assertIn("scope", steer_config.FYI_QUIET_FIELDS)
        self.assertEqual(steer_config.resolve_fyi_quiet_hours({"timezone": LA})["scope"], "fyi")
        for scope in ("fyi", "non_urgent"):
            self.assertEqual(steer_config.resolve_fyi_quiet_hours({"scope": scope, "timezone": LA})["scope"], scope)
        base = steer_config.resolve_fyi_quiet_hours({"scope": "non_urgent", "timezone": LA})
        self.assertEqual(steer_config.resolve_fyi_quiet_hours({"enabled": False}, base)["scope"], "non_urgent")
        self.assertEqual(steer_config.resolve_fyi_quiet_hours({"scope": "fyi"}, base)["scope"], "fyi")

    def test_scope_is_validated_strictly(self) -> None:
        for bad in ("", "all", "urgent", "NON_URGENT", "Fyi", " fyi", "non-urgent", 1, 0, True, False, None, [], {}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                steer_config.resolve_fyi_quiet_hours({"scope": bad, "timezone": LA})

    def test_stored_scope_loads_leniently(self) -> None:
        legacy = json.dumps({"enabled": True, "start_hour": 20, "end_hour": 6, "timezone": LA, "updated_at": "x"})
        got = steer_config.load_fyi_quiet_hours(legacy)
        self.assertEqual(got, {"enabled": True, "start_hour": 20, "end_hour": 6, "timezone": LA, "scope": "fyi"})
        stored = json.dumps({"timezone": LA, "scope": "non_urgent"})
        self.assertEqual(steer_config.load_fyi_quiet_hours(stored)["scope"], "non_urgent")
        for bad in ("everything", True, 3, None, ""):
            got = steer_config.load_fyi_quiet_hours(json.dumps({"timezone": LA, "start_hour": 21, "scope": bad}))
            self.assertEqual((got["scope"], got["start_hour"]), ("fyi", 21), bad)
        self.assertEqual(steer_config.load_fyi_quiet_hours(None)["scope"], "fyi")

    def test_should_hold_matrix(self) -> None:
        cards = {
            "question": ("question", [{"key": "A", "label": "Yes"}], None),
            "action": ("action", [], None),
            "notice": ("notice", [], None),
            "alert": ("notice", [], "disk:root"),
        }
        for name, (kind, options, alert_key) in cards.items():
            for urgency in ("normal", "routine", "urgent", "URGENT", " urgent "):
                for scope in ("fyi", "non_urgent"):
                    urgent = urgency.strip().lower() == "urgent"
                    want = not urgent and (scope == "non_urgent" or name == "notice")
                    got = steer_config.should_hold_for_quiet_hours(kind, options, urgency, alert_key, scope=scope)
                    self.assertIs(got, want, (name, urgency, scope))
        self.assertFalse(steer_config.should_hold_for_quiet_hours("question", [{"key": "A"}], "normal"), "default scope is fyi")
        self.assertTrue(steer_config.should_hold_for_quiet_hours("notice", [], None))
        self.assertTrue(steer_config.should_hold_for_quiet_hours("notice", [], "normal", scope="fyi"))
        for scope in ("", "all", None, True, "NON_URGENT"):
            self.assertFalse(steer_config.should_hold_for_quiet_hours("question", [{"key": "A"}], "normal", scope=scope), scope)
            self.assertFalse(steer_config.should_hold_for_quiet_hours("notice", [], "normal", scope=scope), scope)


class NonUrgentScopeTests(QuietHoursBase):
    def setUp(self) -> None:
        super().setUp()
        self.d.set_fyi_quiet_hours({"scope": "non_urgent"})

    def alert(self, key: str, severity: str, urgency: str = "normal") -> str:
        return self.d.upsert_alert_item(
            owner="ops", alert_key=key, subject="Disk almost full", body="Root is at 92%.", urgency=urgency,
            alert_meta={"alert_key": key, "severity": severity},
        )["code"]

    def non_urgent_cards(self) -> dict:
        return {
            "question": self.card("question", options=[{"key": "A", "label": "Yes"}]),
            "routine_question": self.card("question", urgency="routine", options=[{"key": "A", "label": "Yes"}]),
            "approval": self.card("approval"),
            "action": self.card("action", action_meta={"steps": ["Restart the worker"]}),
            "notice": self.card(),
            "notice_with_options": self.card("notice", options=[{"key": "A", "label": "Got it"}]),
            "watch_alert": self.alert("disk:root", "watch"),
        }

    def test_inside_window_holds_every_non_urgent_card_and_keeps_it_on_deck(self) -> None:
        at = local_ts(2026, 12, 7, 21, 0)
        for label, code in self.non_urgent_cards().items():
            res = self.notify(code, at)
            self.assertEqual((res["sent"], res["quiet_held"]), (0, 2), label)
            self.assertEqual(self.states(code), ["quiet_held", "quiet_held"], label)
            row = self.d.conn.execute("SELECT status FROM items WHERE code = ?", (code,)).fetchone()
            self.assertEqual(row["status"], "open", label)
        self.assertEqual(self.sender.calls, [])

    def test_outside_window_pushes_every_card(self) -> None:
        at = local_ts(2026, 12, 7, 12, 0)
        for label, code in self.non_urgent_cards().items():
            res = self.notify(code, at)
            self.assertEqual((res["sent"], res["quiet_held"]), (2, 0), label)

    def test_urgent_always_rings(self) -> None:
        at = local_ts(2026, 12, 7, 21, 0)
        urgent_notice = self.card(urgency="urgent")
        urgent_question = self.card("question", urgency="urgent", options=[{"key": "A", "label": "Yes"}])
        for label, code in (("urgent_notice", urgent_notice), ("urgent_question", urgent_question)):
            res = self.notify(code, at, urgency="urgent")
            self.assertEqual((res["sent"], res["quiet_held"]), (2, 0), label)
        # The card says urgent although the caller does not (a stale or careless caller).
        res = self.notify(urgent_question, at, event_key=f"{urgent_question}:rev:2")
        self.assertEqual((res["sent"], res["quiet_held"]), (2, 0))
        # The caller says urgent although the card row does not (yet).
        plain = self.card("question", options=[{"key": "A", "label": "Yes"}])
        res = self.notify(plain, at, urgency="urgent", event_key=f"{plain}:urgent")
        self.assertEqual((res["sent"], res["quiet_held"]), (2, 0))
        # An alert whose severity is urgent rings even if its card urgency says normal.
        res = self.notify(self.alert("backup:nightly", "urgent"), at)
        self.assertEqual((res["sent"], res["quiet_held"]), (2, 0))
        self.assertEqual(len(self.sender.calls), 10)

    def test_urgent_is_read_case_and_space_blind(self) -> None:
        at = local_ts(2026, 12, 7, 21, 0)
        plain = self.card("question", options=[{"key": "A", "label": "Yes"}])
        self.assertTrue(webpush.fyi_quiet_hold(self.d.conn, plain, "normal", now_ts=at))
        for urgency in ("URGENT", " urgent", "Urgent "):
            self.assertFalse(webpush.fyi_quiet_hold(self.d.conn, plain, urgency, now_ts=at), urgency)
        alert = self.alert("backup:nightly", "watch")
        self.assertTrue(webpush.fyi_quiet_hold(self.d.conn, alert, now_ts=at))
        self.d.conn.execute(
            "UPDATE items SET alert_meta_json = ? WHERE code = ?", (json.dumps({"severity": " Urgent "}), alert)
        )
        self.assertFalse(webpush.fyi_quiet_hold(self.d.conn, alert, now_ts=at))

    def test_urgent_topic_revision_rings_after_a_held_first_push(self) -> None:
        at = local_ts(2026, 12, 7, 21, 0)
        code = self.card("question", options=[{"key": "A", "label": "Yes"}])
        self.assertEqual(self.notify(code, at, event_key=f"{code}:new")["quiet_held"], 2)
        self.d.conn.execute("UPDATE items SET urgency = 'urgent' WHERE code = ?", (code,))
        self.d.conn.commit()
        res = self.notify(code, at + 600, urgency="urgent", event_key=f"{code}:rev:2")
        self.assertEqual((res["sent"], res["quiet_held"]), (2, 0))

    def test_toggle_off_pushes_everything(self) -> None:
        self.d.set_fyi_quiet_hours({"enabled": False})
        code = self.card("question", options=[{"key": "A", "label": "Yes"}])
        res = self.notify(code, local_ts(2026, 12, 7, 21, 0))
        self.assertEqual((res["sent"], res["quiet_held"]), (2, 0))

    def test_switching_back_to_fyi_rings_questions_again(self) -> None:
        at = local_ts(2026, 12, 7, 21, 0)
        held = self.card("question", options=[{"key": "A", "label": "Yes"}])
        self.assertEqual(self.notify(held, at)["quiet_held"], 2)
        self.d.set_fyi_quiet_hours({"scope": "fyi"})
        rings = self.card("question", options=[{"key": "A", "label": "Yes"}])
        self.assertEqual(self.notify(rings, at)["sent"], 2)
        self.assertEqual(self.notify(self.card(), at)["quiet_held"], 2)

    def test_flush_due_fallbacks_holds_deferred_and_failed_non_urgent_cards(self) -> None:
        before = local_ts(2026, 12, 7, 17, 58)
        after = local_ts(2026, 12, 7, 18, 2)
        for ep in ("https://push.example/phone", "https://push.example/tablet"):
            webpush.update_presence(self.d.conn, ep, visible=True, now_ts=before)
        deferred_question = self.card("question", options=[{"key": "A", "label": "Ship"}])
        deferred_action = self.card("action", action_meta={"steps": ["Rotate the key"]})
        self.assertEqual(self.notify(deferred_question, before)["deferred"], 2)
        self.assertEqual(self.notify(deferred_action, before)["deferred"], 2)
        for ep in ("https://push.example/phone", "https://push.example/tablet"):
            webpush.update_presence(self.d.conn, ep, visible=False, now_ts=before + 60)
        fail_sender = lambda sub, payload, vapid, urgency="normal": (500, "upstream 500")
        failed_alert = self.alert("disk:root", "watch")
        failed_urgent = self.card("question", urgency="urgent", options=[{"key": "A", "label": "Yes"}])
        for code, urg in ((failed_alert, "normal"), (failed_urgent, "urgent")):
            res = webpush.notify_all(
                self.d.conn, "t", "b", code=code, urgency=urg, vapid_path=self.vapid, sender_fn=fail_sender,
                now_ts=before + 60,
            )
            self.assertEqual(res["failed"], 2, code)
        self.d.conn.execute("UPDATE push_deliveries SET fallback_after = ?", (after - 1,))
        self.d.conn.commit()
        fb = webpush.flush_due_fallbacks(self.d.conn, vapid_path=self.vapid, sender_fn=self.sender, now_ts=after)
        self.assertEqual((fb["sent"], fb["quiet_held"]), (2, 6))
        self.assertEqual(sorted(code for _ep, code, _u in self.sender.calls), [failed_urgent, failed_urgent])
        for code in (deferred_question, deferred_action, failed_alert):
            self.assertEqual(self.states(code), ["quiet_held", "quiet_held"], code)
        self.assertEqual(self.states(failed_urgent), ["pushed", "pushed"])


class TransportUrgencyTests(QuietHoursBase):
    def test_decisions_and_actions_use_high_transport_urgency_while_fyis_stay_normal(self) -> None:
        noon = local_ts(2026, 12, 7, 12, 0)
        q_code = self.card(kind="question", urgency="normal")
        a_code = self.card(kind="action", urgency="normal")
        fyi_code = self.card(kind="notice", urgency="normal")
        urg_code = self.card(kind="notice", urgency="urgent")
        alert_code = self.d.upsert_alert_item(
            owner="ops", alert_key="disk:watch", subject="Disk watch", body="Watch", urgency="normal",
            alert_meta={"alert_key": "disk:watch", "severity": "watch"},
        )["code"]

        for code, caller_urg in (
            (q_code, "normal"),
            (a_code, "normal"),
            (fyi_code, "normal"),
            (urg_code, "urgent"),
            (alert_code, "normal"),
        ):
            self.notify(code, noon, urgency=caller_urg)

        by_code = {}
        for _ep, code, urg in self.sender.calls:
            by_code.setdefault(code, set()).add(urg)
        self.assertEqual(by_code[q_code], {"high"})
        self.assertEqual(by_code[a_code], {"high"})
        self.assertEqual(by_code[fyi_code], {"normal"})
        self.assertEqual(by_code[urg_code], {"urgent"})
        self.assertEqual(by_code[alert_code], {"normal"})

        # Stored push_deliveries.urgency stays 'normal' for Decisions & Actions so quiet hours and audits stay unchanged.
        for code in (q_code, a_code, fyi_code, alert_code):
            stored = {
                r[0]
                for r in self.d.conn.execute("SELECT urgency FROM push_deliveries WHERE code = ?", (code,))
            }
            self.assertEqual(stored, {"normal"}, code)

        # Quiet hours under scope="non_urgent" still holds Decisions and Actions (never treated as urgent).
        self.d.set_fyi_quiet_hours({"timezone": LA, "scope": "non_urgent"})
        night = local_ts(2026, 12, 7, 21, 0)
        self.sender.calls.clear()
        q_night = self.card(kind="question", urgency="normal")
        a_night = self.card(kind="action", urgency="normal")
        self.assertEqual(self.notify(q_night, night)["quiet_held"], 2)
        self.assertEqual(self.notify(a_night, night)["quiet_held"], 2)
        self.assertEqual(self.sender.calls, [])

    def test_deferred_decision_fallback_and_send_push_header_use_high(self) -> None:
        noon = local_ts(2026, 12, 7, 12, 0)
        ep = "https://push.example/phone"
        webpush.update_presence(self.d.conn, ep, visible=True, now_ts=noon)
        q_code = self.card(kind="question", urgency="normal")
        res = self.notify(q_code, noon, urgency="normal")
        self.assertEqual((res["sent"], res["deferred"]), (1, 1))
        self.sender.calls.clear()

        fb = webpush.flush_due_fallbacks(
            self.d.conn, vapid_path=self.vapid, sender_fn=self.sender, now_ts=noon + 60
        )
        self.assertEqual(fb["sent"], 1)
        self.assertEqual(self.sender.calls, [(ep, q_code, "high")])

        # Verify send_push maps both 'high' and 'urgent' to HTTP header Urgency: high, and 'normal' to normal.
        from unittest import mock

        class FakeResp:
            status = 201
            def __enter__(self): return self
            def __exit__(self, *a): return False

        headers_seen = []

        def fake_urlopen(req, timeout=12):
            headers_seen.append(req.get_header("Urgency"))
            return FakeResp()

        sub = {"endpoint": "https://push.example/p", "p256dh": "x", "auth": "y"}
        vapid = {"public_b64u": "pub"}
        with mock.patch.object(webpush, "CRYPTO_AVAILABLE", True), \
                mock.patch.object(webpush, "encrypt_payload_aes128gcm", return_value=b"ct"), \
                mock.patch.object(webpush, "build_vapid_jwt", return_value="jwt"), \
                mock.patch.object(webpush.urllib.request, "urlopen", side_effect=fake_urlopen):
            for urg in ("high", "urgent", "normal"):
                st, _ = webpush.send_push(sub, {"title": "T"}, vapid, urgency=urg)
                self.assertEqual(st, 201)
        self.assertEqual(headers_seen, ["high", "high", "normal"])


class EveningScopeStatsTests(QuietHoursBase):
    def add_delivery(self, code: str, at: float, urgency: str = "normal", state: str = "pushed", evk: str = "") -> None:
        for ep in ("https://push.example/phone", "https://push.example/tablet"):
            self.d.conn.execute(
                "INSERT INTO push_deliveries(event_key, code, endpoint, title, body, urgency, state, created_at, pushed_at)"
                " VALUES (?, ?, ?, 't', 'b', ?, ?, ?, ?)",
                (evk or f"{code}:new", code, ep, urgency, state, at, at if state == "pushed" else None),
            )
        self.d.conn.commit()

    def test_reports_scope(self) -> None:
        now = local_ts(2026, 12, 9, 9, 0)
        self.assertEqual(desk_d.evening_push_stats(self.d.conn, now_ts=now)["scope"], "fyi")
        self.d.set_fyi_quiet_hours({"scope": "non_urgent"})
        self.assertEqual(desk_d.evening_push_stats(self.d.conn, now_ts=now)["scope"], "non_urgent")
        self.d.set_fyi_quiet_hours({"enabled": False})
        self.assertEqual(desk_d.evening_push_stats(self.d.conn, now_ts=now)["scope"], "non_urgent")

    def test_counts_evening_urgent_pushes_overall_and_per_workspace(self) -> None:
        self.d.set_fyi_quiet_hours({"scope": "non_urgent"})
        evening = local_ts(2026, 12, 7, 21, 0)
        urgent_card = self.card("question", urgency="urgent", options=[{"key": "A", "label": "Yes"}])
        urgent_push = self.card("question", options=[{"key": "A", "label": "Yes"}])
        alert = self.d.upsert_alert_item(
            owner="product", alert_key="backup:nightly", subject="Backup failed", body="Last night's backup failed.",
            alert_meta={"alert_key": "backup:nightly", "severity": "urgent"},
        )["code"]
        normal = self.card("question", options=[{"key": "A", "label": "Yes"}])
        daytime_urgent = self.card(urgency="urgent")
        held = self.card()
        self.add_delivery(urgent_card, evening)  # the card is urgent
        self.add_delivery(urgent_push, evening, urgency="urgent", evk=f"{urgent_push}:urgent")  # the push was
        self.add_delivery(alert, evening + 60)  # the alert's severity is urgent
        self.add_delivery(normal, evening + 120)
        self.add_delivery(daytime_urgent, local_ts(2026, 12, 7, 12, 0), urgency="urgent")
        self.add_delivery(held, evening, state="quiet_held")
        stats = desk_d.evening_push_stats(self.d.conn, days=7, now_ts=local_ts(2026, 12, 8, 9, 0))
        self.assertEqual(stats["scope"], "non_urgent")
        self.assertEqual(
            (stats["total_pushes"], stats["evening_pushes"], stats["evening_urgent_pushes"], stats["quiet_held"]),
            (5, 4, 3, 1),
        )
        self.assertEqual(stats["by_workspace"], {
            "ops": {"evening_pushes": 3, "evening_fyi_pushes": 0, "evening_urgent_pushes": 2, "quiet_held": 1},
            "product": {"evening_pushes": 1, "evening_fyi_pushes": 0, "evening_urgent_pushes": 1, "quiet_held": 0},
        })

    def test_cli_prints_scope_and_urgent_count(self) -> None:
        self.d.set_fyi_quiet_hours({"scope": "non_urgent"})
        code = self.card(urgency="urgent")
        now = dt.datetime.now(dt.timezone.utc).timestamp()
        evening = now - 86400
        while not steer_config.in_quiet_window(dt.datetime.fromtimestamp(evening, ZoneInfo(LA)).hour, 18, 7):
            evening -= 3600
        self.add_delivery(code, evening, urgency="urgent")
        self.d.close()
        out = io.StringIO()
        with redirect_stdout(out):
            rc = desk_d.main(["--db", str(self.root / "desk.db"), "evening-stats", "--days", "3"])
        self.assertEqual(rc, 0)
        stats = json.loads(out.getvalue())
        self.assertEqual((stats["scope"], stats["evening_urgent_pushes"]), ("non_urgent", 1))
        self.d = desk_d.DeskDaemon(self.root / "desk.db")


class QuietScopePreferencesApiTests(QuietHoursPreferencesApiTests):
    # Reuses the parent's HTTP fixture (its tests run again here).
    def test_put_round_trips_scope_and_survives_reload(self) -> None:
        status, body = self._req("PUT", {"fyi_quiet_hours": {"scope": "non_urgent", "timezone": LA}})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["fyi_quiet_hours"], {"enabled": True, "start_hour": 18, "end_hour": 7, "timezone": LA, "scope": "non_urgent"})
        self.assertEqual(self._req("GET")[1]["fyi_quiet_hours"]["scope"], "non_urgent")
        status, body = self._req("PUT", {"fyi_quiet_hours": {"start_hour": 21, "end_hour": 6}})
        self.assertEqual((status, body["fyi_quiet_hours"]["scope"]), (200, "non_urgent"))
        status, body = self._req("PUT", {"fyi_quiet_hours": {"scope": "fyi"}})
        self.assertEqual((status, body["fyi_quiet_hours"]["scope"]), (200, "fyi"))
        self.assertEqual(self._req("GET")[1]["fyi_quiet_hours"]["start_hour"], 21)

    def test_put_rejects_bad_scope_without_partial_writes(self) -> None:
        self._req("PUT", {"fyi_quiet_hours": {"scope": "non_urgent", "timezone": LA}})
        before = self._req("GET")[1]
        for bad in ("everything", "", "NON_URGENT", 1, True, None, ["fyi"]):
            for payload in ({"fyi_quiet_hours": {"scope": bad}},
                            {"theme": "kyoto", "fyi_quiet_hours": {"enabled": False, "scope": bad}}):
                status, body = self._req("PUT", payload)
                self.assertEqual(status, 400, (payload, body))
                self.assertIn("scope must be one of fyi, non_urgent", body.get("error", ""))
        self.assertEqual(self._req("GET")[1], before)


class QuietScopeSettingsContractTests(unittest.TestCase):
    def test_settings_sheet_wires_the_scope_select(self) -> None:
        js = (ROOT / "static/js/settings.js").read_text(encoding="utf-8")
        row = js.split("function renderQuietFyiRowHtml() {", 1)[1].split("\n}\n", 1)[0]
        self.assertLess(row.index('id="setQuietHoursRow"'), row.index('id="setQuietScopeRow"'))
        self.assertIn('onchange="updateQuietFyiScope()"', js)
        self.assertIn('["non_urgent", "Everything except urgent"]', js)
        self.assertIn('["fyi", "FYIs only"]', js)
        css = (ROOT / "static/css/components.css").read_text(encoding="utf-8")
        self.assertIn("#setQuietScope:focus-visible", css)


if __name__ == "__main__":
    unittest.main()
