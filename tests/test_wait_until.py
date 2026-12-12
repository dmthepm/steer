#!/usr/bin/env python3
"""Waits with a due time. `steer ack <CODE> "..." --until <time>` stores when the wait ends; Working lists the
row under Waiting until then and as late after it; `steer owed` says which. Fictional fixtures only."""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for p in (ROOT, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import deck_views
import desk_d
import inbox_sync
import steer_cli
from steer_validate import parse_wait_until
from test_owed_ledger import OwedFixture

PST = dt.timezone(dt.timedelta(hours=-8))
TUE = dt.datetime(2027, 1, 5, 10, 30, tzinfo=PST)  # a Tuesday morning, local time


class ParseWaitUntilTests(unittest.TestCase):
    def at(self, text: str) -> str:
        return parse_wait_until(text, TUE).strftime("%Y-%m-%dT%H:%MZ")

    def test_relative_spans(self) -> None:
        self.assertEqual(self.at("2h"), "2027-01-05T20:30Z")
        self.assertEqual(self.at("in 45m"), "2027-01-05T19:15Z")
        self.assertEqual(self.at("1h30m"), "2027-01-05T20:00Z")
        self.assertEqual(self.at("3 days"), "2027-01-08T18:30Z")

    def test_days_and_clock_times_read_in_the_callers_zone(self) -> None:
        self.assertEqual(self.at("tomorrow"), "2027-01-06T17:00Z", "a day with no time means 09:00 local")
        self.assertEqual(self.at("Tomorrow 9am"), "2027-01-06T17:00Z")
        self.assertEqual(self.at("5pm"), "2027-01-06T01:00Z")
        self.assertEqual(self.at("9am"), "2027-01-06T17:00Z", "a clock time already past today means tomorrow")
        self.assertEqual(self.at("Monday"), "2027-01-11T17:00Z")
        self.assertEqual(self.at("mon 14:00"), "2027-01-11T22:00Z")
        self.assertEqual(self.at("Tuesday"), "2027-01-12T17:00Z", "today's weekday means next week")
        self.assertEqual(self.at("today 5pm"), "2027-01-06T01:00Z")

    def test_iso_forms(self) -> None:
        self.assertEqual(self.at("2027-01-07"), "2027-01-07T17:00Z")
        self.assertEqual(self.at("2027-01-07T08:00Z"), "2027-01-07T08:00Z")
        self.assertEqual(self.at("2027-01-07 17:30"), "2027-01-08T01:30Z")

    def test_named_wall_times_keep_their_clock_reading_across_daylight_saving(self) -> None:
        la = ZoneInfo("America/Los_Angeles")
        eve = dt.datetime(2026, 3, 7, 10, 30, tzinfo=la)  # the day before clocks spring forward
        local = lambda text, now=eve: parse_wait_until(text, now).astimezone(la).strftime("%Y-%m-%d %H:%M %Z")
        self.assertEqual(local("tomorrow 9am"), "2026-03-08 09:00 PDT")
        self.assertEqual(local("Monday"), "2026-03-09 09:00 PDT")
        self.assertEqual(local("2026-03-08"), "2026-03-08 09:00 PDT")
        self.assertEqual(local("2026-03-08T09:00"), "2026-03-08 09:00 PDT")
        self.assertEqual(local("1d"), "2026-03-08 11:30 PDT", "a span is elapsed time: 24 h after 10:30 PST")
        night = dt.datetime(2026, 3, 8, 1, 30, tzinfo=la)
        self.assertEqual(local("2h", night), "2026-03-08 04:30 PDT", "two elapsed hours across the jump")
        fall = dt.datetime(2026, 10, 31, 18, 0, tzinfo=la)
        self.assertEqual(local("tomorrow 9am", fall), "2026-11-01 09:00 PST")

    def test_day_names_are_whole_words_or_listed_abbreviations(self) -> None:
        for text in ("mon", "Monday", "tues", "weds", "thurs 5pm", "next friday", "sat 10:00", "sun"):
            parse_wait_until(text, TUE)
        for text in ("monkey", "mond", "sundae", "fried", "satellite", "wedding 5pm", "tuesdays"):
            with self.assertRaises(ValueError, msg=text):
                parse_wait_until(text, TUE)

    def test_the_cli_reads_named_times_in_a_zone_with_rules(self) -> None:
        with mock.patch.dict("os.environ", {"TZ": "America/Los_Angeles"}):
            self.assertEqual(getattr(steer_cli._local_zone(), "key", None), "America/Los_Angeles")
        with mock.patch.dict("os.environ", {"TZ": "Not/AZone"}):
            self.assertIsNotNone(steer_cli._local_zone().utcoffset(dt.datetime.now()), "an unknown TZ falls back, never fails")

    def test_refusals(self) -> None:
        for text, msg in (("", "needs"), ("soon", "unreadable"), ("today", "needs a time"), ("40d", "30 days"),
                          ("2027-01-01", "not in the future"), ("25:00", "unreadable"), ("13pm", "unreadable"),
                          ("funday", "unreadable"), ("x" * 41, "needs")):
            with self.assertRaises(ValueError, msg=text) as cm:
                parse_wait_until(text, TUE)
            self.assertIn(msg, str(cm.exception), text)
        with self.assertRaises(ValueError):
            parse_wait_until("2h", TUE.replace(tzinfo=None))


class AckUntilTests(OwedFixture):
    def owed_dump(self) -> str:
        return self.d.submit_pwa_dump(text="ops: renew the sample certificate")["routes"][0]["code"]

    def row(self, code: str):
        cutoff = desk_d.iso_utc(self.now - dt.timedelta(hours=6))
        rows = deck_views.load_waiting_items(self.d.conn, cutoff=cutoff, working_starts_provider=None)
        return next(w for w in rows if w["code"] == code)

    def test_until_is_stored_listed_and_replaced_by_the_next_ack(self) -> None:
        dump = self.owed_dump()
        due = desk_d.iso_utc(self.now + dt.timedelta(hours=3))
        res = self.d.ack_item(owner="ops", code=dump, status_text="Waiting on the vendor; back by 3pm", until=due)
        self.assertEqual(res["until"], due)
        w = self.row(dump)
        self.assertEqual((w["waiting_until"], w["waiting_ack"]["until"]), (due, due))
        self.tick()
        self.d.ack_item(owner="ops", code=dump, status_text="Vendor replied; renewing now")
        self.assertIsNone(self.row(dump)["waiting_until"], "an ack without --until ends the wait")

    def test_owed_view_says_waiting_then_late(self) -> None:
        dump = self.owed_dump()
        due = desk_d.iso_utc(self.now + dt.timedelta(hours=2))
        self.d.ack_item(owner="ops", code=dump, status_text="Checking back in two hours", until=due)
        entry = next(e for e in deck_views.load_owed(self.d.conn, now_dt=self.now)["owed"] if e["code"] == dump)
        self.assertEqual((entry["until"], entry["state"]), (due, "waiting"))
        self.tick(hours=2)
        entry = next(e for e in deck_views.load_owed(self.d.conn, now_dt=self.now)["owed"] if e["code"] == dump)
        self.assertEqual(entry["state"], "late", "a wait is late from its due time on")
        plain = self.ask("Plain owed ask?")
        self.tap(plain)
        entry = next(e for e in deck_views.load_owed(self.d.conn, now_dt=self.now)["owed"] if e["code"] == plain)
        self.assertNotIn("state", entry)

    def test_bad_until_is_refused_and_changes_nothing(self) -> None:
        dump = self.owed_dump()
        soon = desk_d.iso_utc(self.now + dt.timedelta(hours=1))
        for kw, msg in (({"status_text": "x", "until": desk_d.iso_utc(self.now - dt.timedelta(minutes=1))}, "in the future"),
                        ({"status_text": "x", "until": desk_d.iso_utc(self.now + dt.timedelta(days=31))}, "30 days"),
                        ({"status_text": "x", "until": desk_d.iso_utc(self.now + dt.timedelta(days=30, minutes=1))}, "30 days"),
                        ({"status_text": "x", "until": "tomorrow"}, "ISO"),
                        ({"done": True, "until": soon}, "takes no due time"),
                        ({"proof": "Renewed; expiry shows next year", "until": soon}, "takes no due time"),
                        ({"title": "Renew certificate", "until": soon}, "needs a status")):
            with self.assertRaises(ValueError, msg=str(kw)) as cm:
                self.d.ack_item(owner="ops", code=dump, **kw)
            self.assertIn(msg, str(cm.exception))
        self.assertIsNone(self.meta(f"waiting_ack:{dump}"))

    def test_cli_until_sends_a_resolved_utc_time(self) -> None:
        dump = self.owed_dump()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch("steer_cli._stamp_provider"):
            rc = steer_cli.main(["ack", dump, "Waiting on the vendor reply", "--until", "2h", "--owner", "ops",
                                 "--db", str(self.db_path), "--send", "--json"],
                                override_user=steer_cli.OPERATOR_USERNAME, snapshot_base_dir=self.root / "snaps")
        self.assertEqual(rc, 0, err.getvalue())
        until = json.loads(self.meta(f"waiting_ack:{dump}"))["until"]
        left = desk_d.parse_iso(until) - desk_d.utc_now()
        self.assertTrue(dt.timedelta(minutes=118) < left <= dt.timedelta(hours=2), until)
        for argv, msg in ((["--until", "soon"], "unreadable"), (["--until", "2h", "--done"], "takes no due time"),
                          (["--until", "0001-01-01T00:30:00+01:00"], "out of range"),
                          (["--until", "9999-12-31T23:30:00-01:00"], "out of range")):
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                rc = steer_cli.main(["ack", dump, "Still waiting", *argv, "--owner", "ops", "--db", str(self.db_path), "--send"],
                                    override_user=steer_cli.OPERATOR_USERNAME, snapshot_base_dir=self.root / "snaps")
            self.assertEqual(rc, 1, argv)
            self.assertIn(msg, err.getvalue())

    def test_cli_owed_prints_waiting_and_late(self) -> None:
        wait, late = self.owed_dump(), self.d.submit_pwa_dump(text="ops: check the sample backup")["routes"][0]["code"]
        self.d.ack_item(owner="ops", code=late, status_text="Back after the restore test", until=desk_d.iso_utc(self.now + dt.timedelta(minutes=30)))
        self.tick(hours=1)
        self.d.ack_item(owner="ops", code=wait, status_text="Vendor answers tomorrow", until=desk_d.iso_utc(self.now + dt.timedelta(days=1)))
        doc = deck_views.load_owed(self.d.conn, now_dt=self.now)
        out = io.StringIO()
        with redirect_stdout(out):
            steer_cli._print_owed({**doc, "ok": True})
        text = out.getvalue()
        self.assertIn("waiting until ", text)
        self.assertIn("LATE: was due ", text)

    def test_gate_drop_carries_until_and_bounces_a_non_string(self) -> None:
        dump = self.owed_dump()
        due = desk_d.iso_utc(self.now + dt.timedelta(hours=4))
        inbox = self.root / "inbox"
        inbox.mkdir(mode=0o700)

        def drop(stem: str, card: dict) -> None:
            directory = inbox / f"{stem}.d"
            directory.mkdir(mode=0o700)
            raw = json.dumps(card).encode()
            (directory / "card.json").write_bytes(raw)
            (inbox / f"{stem}.json").write_text(json.dumps({
                "id": stem, "business": "ops", "from": "ops-orchestrator", "text": "desk-card",
                "file": {"path": str(directory / "card.json"), "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()},
            }))

        drop("ops-0001", {"action": "ack", "code": dump, "status": "Back at four", "until": 5})
        inbox_sync.ingest_business_card_drops(self.d, inbox)
        self.assertEqual(self.meta("inbox_card:ops-0001.json"), "rejected:invalid-ack-until")
        self.assertIsNone(self.meta(f"waiting_ack:{dump}"))
        drop("ops-0003", {"action": "ack", "code": dump, "status": "Back next month",
                          "until": desk_d.iso_utc(self.now + dt.timedelta(days=30, minutes=1))})
        inbox_sync.ingest_business_card_drops(self.d, inbox)
        self.assertTrue(str(self.meta("inbox_card:ops-0003.json")).startswith("rejected:invalid-ack-until"),
                        "a drop is held to the same 30-day limit as the CLI")
        self.assertIsNone(self.meta(f"waiting_ack:{dump}"))
        drop("ops-0002", {"action": "ack", "code": dump, "status": "Back at four", "until": due})
        inbox_sync.ingest_business_card_drops(self.d, inbox)
        self.assertEqual(json.loads(self.meta(f"waiting_ack:{dump}"))["until"], due)

class UnrepresentableUntilTests(OwedFixture):
    """A time an offset pushes outside the years Python can carry to UTC is an ordinary bad --until, at the CLI and
    at the desk, and no bad drop field (this one or any other) can stop the shared inbox."""

    OUT_OF_RANGE = ("0001-01-01T00:30:00+01:00", "9999-12-31T23:30:00-01:00")
    owed_dump = AckUntilTests.owed_dump

    def setUp(self) -> None:
        super().setUp()
        self.inbox = self.root / "inbox"
        self.inbox.mkdir(mode=0o700)

    def drop(self, stem: str, card: dict) -> None:
        directory = self.inbox / f"{stem}.d"
        directory.mkdir(mode=0o700)
        raw = json.dumps(card).encode()
        (directory / "card.json").write_bytes(raw)
        (self.inbox / f"{stem}.json").write_text(json.dumps({
            "id": stem, "business": "ops", "from": "ops-orchestrator", "text": "desk-card",
            "file": {"path": str(directory / "card.json"), "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()},
        }))

    def ingest(self) -> None:
        inbox_sync.ingest_business_card_drops(self.d, self.inbox)

    def test_both_validators_refuse_it_as_a_bad_until(self) -> None:
        for text in self.OUT_OF_RANGE:
            with self.assertRaisesRegex(ValueError, "out of range"):
                parse_wait_until(text, TUE)
            with self.assertRaisesRegex(ValueError, "until must be a real ISO time within range"):
                desk_d.DeskDaemon._wait_until(text, self.now, status="Back soon", done=False)

    def test_a_bad_until_drop_is_rejected_once_and_the_good_one_in_the_same_tick_goes_through(self) -> None:
        dump = self.owed_dump()
        for n, text in enumerate(self.OUT_OF_RANGE, 1):
            self.drop(f"ops-000{n}", {"action": "ack", "code": dump, "status": "Back soon", "until": text})
        due = desk_d.iso_utc(self.now + dt.timedelta(hours=4))
        self.drop("ops-0003", {"action": "ack", "code": dump, "status": "Back at four", "until": due})
        self.ingest()  # the bad drops and the good one in one tick
        for n in (1, 2):
            self.assertTrue(str(self.meta(f"inbox_card:ops-000{n}.json")).startswith("rejected:invalid-ack-until"))
        self.assertEqual(len(self.transport.sent), 2, "one bounce per bad drop, to its sender")
        self.assertEqual(self.meta("inbox_card:ops-0003.json"), f"acked:{dump}")
        self.assertEqual(json.loads(self.meta(f"waiting_ack:{dump}"))["until"], due)
        self.ingest()  # a retry is quiet: nothing bounces again
        self.assertEqual(len(self.transport.sent), 2)

    def history(self, code: str) -> list:
        return json.loads(self.meta(f"waiting_ack:{code}"))["history"]

    def test_the_ack_and_its_receipt_commit_together_and_a_retry_never_applies_or_validates_again(self) -> None:
        real = inbox_sync._mark_ingested
        for n, fault in enumerate((TypeError, ValueError), 1):
            stem, wait = f"ops-000{n}", self.owed_dump()
            due = desk_d.iso_utc(self.now + dt.timedelta(seconds=60))  # a one-minute wait

            def close_fault(conn, key, value="1", _fault=fault, _stem=stem):
                if key in (f"inbox_card:{_stem}.json", f"inbox_done:{_stem}.json"):  # any receipt write for it
                    raise _fault("sample receipt fault")
                return real(conn, key, value)

            self.drop(stem, {"action": "ack", "code": wait, "status": "Back in a minute", "until": due})
            with mock.patch.object(inbox_sync, "_mark_ingested", side_effect=close_fault):
                with self.assertRaisesRegex(fault, "sample receipt fault"):
                    self.ingest()  # raised on the existing internal path, never as a bad drop
            self.assertEqual(self.meta(f"inbox_card:{stem}.json"), f"acked:{wait}", "the receipt committed with the ack")
            self.assertEqual(len(self.history(wait)), 1)
            self.assertEqual(self.transport.sent, [], f"{fault.__name__}: nobody is told to fix and re-drop")
            self.assertFalse(self.d.conn.in_transaction)
            self.now += dt.timedelta(seconds=61)  # the retry comes after the deadline has passed
            self.ingest()
            self.assertEqual(self.meta(f"inbox_card:{stem}.json"), f"acked:{wait}", "one success receipt, kept")
            self.assertEqual(self.meta(f"inbox_done:{stem}.json"), "1", "the retry only closed the envelope")
            self.assertEqual(len(self.history(wait)), 1, "applied exactly once")
            self.assertEqual(json.loads(self.meta(f"waiting_ack:{wait}"))["until"], due)
            self.assertEqual(self.transport.sent, [])
        self.ingest()
        self.assertEqual(self.transport.sent, [], "and the inbox stays quiet")

    def test_a_proof_close_and_its_receipt_commit_together(self) -> None:
        close = self.owed_dump()
        self.drop("ops-0001", {"action": "ack", "code": close, "status": "", "done": True,
                               "proof": "Renewed; the sample site shows next year"})
        real = inbox_sync._mark_ingested

        def close_fault(conn, key, value="1"):
            if key.startswith(("inbox_card:", "inbox_done:")):
                raise ValueError("sample receipt fault")
            return real(conn, key, value)

        with mock.patch.object(inbox_sync, "_mark_ingested", side_effect=close_fault):
            with self.assertRaisesRegex(ValueError, "sample receipt fault"):
                self.ingest()
        self.ingest()
        self.assertEqual(self.meta("inbox_card:ops-0001.json"), f"acked:{close}:done")
        self.assertTrue(json.loads(self.meta(f"waiting_ack:{close}")).get("closed_at"))
        self.assertEqual(len(self.history(close)), 1)
        self.assertEqual(self.transport.sent, [])

    def test_the_desk_refuses_to_apply_a_settled_drop_again(self) -> None:
        wait = self.owed_dump()
        self.d.ack_item(owner="ops", code=wait, status_text="Back at four", receipt_key="inbox_card:ops-0009.json")
        with self.assertRaises(desk_d.DropAlreadySettled):
            self.d.ack_item(owner="ops", code=wait, status_text="Back at five", receipt_key="inbox_card:ops-0009.json")
        self.assertEqual([h["status"] for h in self.history(wait)], ["Back at four"])
        self.assertEqual(self.meta("inbox_card:ops-0009.json"), f"acked:{wait}")
        self.assertFalse(self.d.conn.in_transaction)

    def test_any_field_a_check_misses_rejects_its_drop_and_never_wedges_the_inbox(self) -> None:
        dump = self.owed_dump()
        self.drop("ops-0001", {"kind": "notice", "subject": "Sample rollout", "body": "Halfway.", "media": 5})
        self.drop("ops-0002", {"action": "ack", "code": dump, "status": "Back soon", "provider": "sample"})
        real = desk_d.normalize_provider

        def provider(value):
            if value == "sample":
                raise OverflowError("sample")
            return real(value)

        with mock.patch.object(desk_d, "normalize_provider", side_effect=provider):
            self.ingest()
        self.assertEqual(self.meta("inbox_card:ops-0001.json"), "rejected:invalid-media", "media is type-checked first")
        self.assertEqual(self.meta("inbox_card:ops-0002.json"), "rejected:invalid-field (OverflowError)")
        self.assertEqual([t for _o, t, _p in self.transport.sent], ["ops-orchestrator", "ops-orchestrator"])
        self.assertIn("wrong type or an out-of-range value", self.transport.sent[1][2])
        self.assertFalse(self.d.conn.in_transaction)
        self.drop("ops-0003", {"action": "ack", "code": dump, "status": "Back at four"})
        self.ingest()
        self.assertEqual(self.meta("inbox_card:ops-0003.json"), f"acked:{dump}")
        self.ingest()
        self.assertEqual(len(self.transport.sent), 2, "a retry stays quiet")


if __name__ == "__main__":
    unittest.main()
