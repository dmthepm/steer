#!/usr/bin/env python3
"""A status nudge asks for a close with proof or a wait with a due time, never for a notice or parent card.
Fictional fixtures only."""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
import shlex
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for p in (ROOT, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import deck_views
import desk_d
import inbox_sync
import steer_cli
from test_owed_ledger import OwedFixture


class NudgeWordingTests(OwedFixture):
    def nudge_prompt(self, code: str) -> str:
        self.d.nudge_waiting_item(code, delay_seconds=0)
        row = self.d.conn.execute(
            "SELECT prompt_text FROM deliveries WHERE prompt_text LIKE 'Desk status nudge%' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row["prompt_text"]

    def test_nudge_asks_for_done_with_proof_or_an_ack_with_until(self) -> None:
        code = self.ask("Ship the sample reader?")
        self.tap(code)
        prompt = self.nudge_prompt(code)
        self.assertTrue(prompt.startswith(f"Desk status nudge for {desk_d.OWNER_NAME} ({code}, "), prompt)
        self.assertIn(f'If finished, close it now: `steer done {code} --proof "<what shipped, where to check>"`.', prompt)
        self.assertIn(f'If not, record the wait: `steer ack {code} "<next step> by <time>" --until "<time>" --send`.', prompt)
        self.assertIn("still owed in Working", prompt)
        self.assertIn(f"A notice never closes {code}.", prompt)
        for gone in ("What moved", "parent_code=", "follow-up Steer card", "notice --parent", "ask|action|notice"):
            self.assertNotIn(gone, prompt, "the nudge no longer asks for a status card")

    def test_formatter_carries_the_owner_flag_and_refuses_a_bad_code(self) -> None:
        text = desk_d.format_status_nudge("ab12", owner_flag=" --owner ops")
        self.assertIn('`steer done AB12 --proof "<what shipped, where to check>" --owner ops`', text)
        self.assertIn('`steer ack AB12 "<next step> by <time>" --until "<time>" --send --owner ops`', text)
        self.assertIn("<CODE>", desk_d.format_status_nudge("rm -rf"))

    def run_printed(self, command: str, fills: dict) -> tuple:
        """Fill the <...> slots of a printed command and run it through the CLI against this test's desk."""
        for slot, value in fills.items():
            command = command.replace(slot, value)
        self.assertNotIn("<", command, command)
        argv = shlex.split(command)
        self.assertEqual(argv[0], "steer")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch("steer_cli._stamp_provider"):
            rc = steer_cli.main(argv[1:] + ["--db", str(self.db_path)], override_user=steer_cli.OPERATOR_USERNAME,
                                snapshot_base_dir=self.root / "snaps")
        return rc, out.getvalue(), err.getvalue()

    def test_the_printed_commands_run_as_printed_and_record_the_wait_and_the_close(self) -> None:
        code = self.d.submit_pwa_dump(text="ops: renew the sample certificate")["routes"][0]["code"]
        wait_cmd, done_cmd = (None, None)
        for cmd in re.findall(r"`([^`]+)`", desk_d.format_status_nudge(code, owner_flag=" --owner ops")):
            if cmd.startswith("steer ack"):
                wait_cmd = cmd
            elif cmd.startswith("steer done"):
                done_cmd = cmd
        rc, out, err = self.run_printed(wait_cmd, {"<next step> by <time>": "Vendor replies by five", "<time>": "2h"})
        self.assertEqual(rc, 0, err)
        self.assertNotIn("NOT SENT", out + err)
        ack = json.loads(self.meta(f"waiting_ack:{code}"))
        self.assertEqual(ack["status"], "Vendor replies by five")
        self.assertTrue(ack.get("until"), "the printed ack recorded a due time")
        rc, out, err = self.run_printed(done_cmd, {"<what shipped, where to check>": "Renewed; the sample site shows next year"})
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(self.meta(f"waiting_ack:{code}")).get("closed_at"), "the printed done closed it")

    def test_reply_skill_answers_a_nudge_with_a_close_or_a_wait(self) -> None:
        replies = (ROOT / "skills" / "steer-card" / "references" / "replies.md").read_text(encoding="utf-8")
        row = next(line for line in replies.splitlines() if line.startswith("| `Desk status nudge"))
        self.assertIn('steer done <CODE> --proof "..."', row)
        self.assertIn('--until "<time>" --send', row)
        self.assertIn("Never answer with a notice", row)

    def test_steer_card_skill_states_one_close_rule(self) -> None:
        skill = (ROOT / "skills" / "steer-card" / "SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(skill.encode("utf-8")), 8192)
        rule = next(line for line in skill.splitlines() if line.startswith("**Close rule:**"))
        for needle in ('steer done <CODE> --proof "<what shipped, where to check>"', "--closes <CODE>",
                       "A notice never closes it", 'steer ack <CODE> "<next step> by <time>" --until <time>'):
            self.assertIn(needle, rule)
        self.assertEqual(skill.count("**Close rule:**"), 1)


class LateWaitNudgeTests(OwedFixture):
    def owed_wait(self, minutes: int = 60) -> str:
        code = self.d.submit_pwa_dump(text="ops: renew the sample certificate")["routes"][0]["code"]
        self.d.ack_item(owner="ops", code=code, status_text="Vendor answers within the hour",
                        until=desk_d.iso_utc(self.now + dt.timedelta(minutes=minutes)))
        self.d.drain_deliveries()
        return code

    def nudges(self, code: str):
        return [r["prompt_text"] for r in self.d.conn.execute(
            "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id "
            "WHERE i.code = ? AND d.prompt_text LIKE 'Desk status nudge%' ORDER BY d.id", (code,))]

    def test_a_late_wait_gets_exactly_one_nudge_per_due_time(self) -> None:
        code = self.owed_wait()
        self.assertEqual(self.d.nudge_late_waits(), [], "nothing is late before its time")
        self.tick(minutes=61)
        res = self.d.nudge_late_waits()
        self.assertEqual([(r["code"], r["coalesced"]) for r in res], [(code, False)])
        prompts = self.nudges(code)
        self.assertEqual(len(prompts), 1)
        self.assertIn("was due ", prompts[0])
        self.assertIn("and is late; it is still owed in Working.", prompts[0])
        self.assertIn(f"If finished, close it now: `steer done {code} --proof", prompts[0])
        self.assertIn('--until "<time>" --send`', prompts[0])
        self.d.drain_deliveries()
        self.tick(hours=3)
        self.assertEqual(self.d.nudge_late_waits(), [], "deduped: one automatic nudge per due time")
        self.assertEqual(len(self.nudges(code)), 1)
        # A fresh wait that also lapses earns its own nudge.
        self.d.ack_item(owner="ops", code=code, status_text="Vendor moved it to this afternoon",
                        until=desk_d.iso_utc(self.now + dt.timedelta(hours=2)))
        self.tick(hours=2, minutes=1)
        self.assertEqual([r["code"] for r in self.d.nudge_late_waits()], [code])
        self.assertEqual(len(self.nudges(code)), 2)

    def test_a_new_ack_or_a_close_before_the_sweep_means_no_nudge(self) -> None:
        acked, closed = self.owed_wait(), self.owed_wait()
        self.tick(minutes=61)
        self.d.ack_item(owner="ops", code=acked, status_text="Vendor replied; renewing now")
        self.d.ack_item(owner="ops", code=closed, proof="Renewed; the sample site shows next year's expiry")
        self.assertEqual(self.d.nudge_late_waits(), [])
        self.assertEqual(self.nudges(acked) + self.nudges(closed), [])

    def test_a_manual_nudge_in_cooldown_does_not_swallow_the_late_one(self) -> None:
        code = self.owed_wait()
        self.tick(minutes=50)
        self.d.nudge_waiting_item(code, delay_seconds=0)
        self.d.drain_deliveries()
        self.tick(minutes=11)
        self.assertEqual([r["coalesced"] for r in self.d.nudge_late_waits()], [False])
        self.assertEqual(len(self.nudges(code)), 2)

    def due(self, code: str) -> str:
        return json.loads(self.meta(f"waiting_ack:{code}"))["until"]

    def test_a_close_or_a_new_due_time_after_the_scan_wins_inside_the_transaction(self) -> None:
        closed, moved = self.owed_wait(), self.owed_wait()
        self.tick(minutes=61)
        stale = {c: self.due(c) for c in (closed, moved)}  # what the scan read
        self.d.ack_item(owner="ops", code=closed, proof="Renewed; the sample site shows next year")
        self.d.ack_item(owner="ops", code=moved, status_text="Vendor moved it to tomorrow",
                        until=desk_d.iso_utc(self.now + dt.timedelta(days=1)))
        for code in (closed, moved):
            res = self.d.nudge_waiting_item(code, cooldown_seconds=0, delay_seconds=0, late_due=stale[code])
            self.assertEqual(res["reason"], "late_stale", code)
            self.assertEqual(self.nudges(code), [])
            self.assertIsNone(self.meta(f"late_nudged:{code}"), "nothing marked for a deadline that no longer stands")
        early = self.owed_wait(minutes=120)
        res = self.d.nudge_waiting_item(early, cooldown_seconds=0, delay_seconds=0, late_due=self.due(early))
        self.assertEqual(res["reason"], "late_stale", "a due time still ahead is not late")

    def test_a_queued_plain_nudge_is_rewritten_to_carry_the_late_notice(self) -> None:
        code = self.owed_wait()
        self.tick(minutes=50)
        self.d.nudge_waiting_item(code, delay_seconds=0)  # the operator's own nudge, still queued
        self.tick(minutes=11)
        res = self.d.nudge_late_waits()
        self.assertEqual([r["code"] for r in res], [code])
        prompts = self.nudges(code)
        self.assertEqual(len(prompts), 1, "one queued nudge, not two")
        self.assertIn("was due ", prompts[0])
        self.assertEqual(self.meta(f"late_nudged:{code}"), self.due(code))

    def test_a_plain_nudge_already_sending_leaves_the_deadline_for_the_next_tick(self) -> None:
        code = self.owed_wait()
        self.tick(minutes=50)
        self.d.nudge_waiting_item(code, delay_seconds=0)
        with self.d.conn:
            self.d.conn.execute("UPDATE deliveries SET status = 'sending' WHERE prompt_text LIKE 'Desk status nudge%'")
        self.tick(minutes=11)
        self.assertEqual([r.get("reason") for r in self.d.nudge_late_waits()], ["already_sending"])
        self.assertIsNone(self.meta(f"late_nudged:{code}"))
        with self.d.conn:
            self.d.conn.execute("UPDATE deliveries SET status = 'delivered' WHERE status = 'sending'")
        self.assertEqual([r["coalesced"] for r in self.d.nudge_late_waits()], [False])
        self.assertIn("was due ", self.nudges(code)[-1])

    def test_a_close_waiting_in_the_inbox_suppresses_that_ticks_nudge(self) -> None:
        code = self.owed_wait()
        self.tick(minutes=61)
        inbox = self.root / "inbox"
        inbox.mkdir(mode=0o700)
        card = {"action": "ack", "code": code, "status": "", "done": True, "proof": "Renewed; the sample site shows next year"}
        raw = json.dumps(card).encode()
        (inbox / "ops-0001.d").mkdir(mode=0o700)
        (inbox / "ops-0001.d" / "card.json").write_bytes(raw)
        (inbox / "ops-0001.json").write_text(json.dumps({
            "id": "ops-0001", "business": "ops", "from": "ops-orchestrator", "text": "desk-card",
            "file": {"path": str(inbox / "ops-0001.d" / "card.json"), "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()},
        }))
        res = inbox_sync.run_tick(db_path=self.db_path, inbox_dir=inbox, transport=self.transport,
                                  now_fn=lambda: self.now, snapshot_base_dir=self.root / "snaps")
        self.assertEqual(res["late_nudged"], [], "the drop is ingested before the scan")
        self.assertEqual(self.nudges(code), [])
        self.assertTrue(json.loads(self.meta(f"waiting_ack:{code}")).get("closed_at"))

    def test_the_sync_tick_sends_the_late_nudge(self) -> None:
        code = self.owed_wait()
        self.tick(minutes=61)
        res = inbox_sync.run_tick(db_path=self.db_path, inbox_dir=None, transport=self.transport,
                                  now_fn=lambda: self.now, snapshot_base_dir=self.root / "snaps")
        self.assertEqual(res["late_nudged"], [code])
        sent = [t for (_o, _a, t) in self.transport.sent if t.startswith("Desk status nudge") and f"({code}," in t]
        self.assertEqual(len(sent), 1, "queued with no delay, so the same tick delivers it")
        res = inbox_sync.run_tick(db_path=self.db_path, inbox_dir=None, transport=self.transport,
                                  now_fn=lambda: self.now, snapshot_base_dir=self.root / "snaps")
        self.assertEqual(res["late_nudged"], [])


class NoticeKeepsParentOwedTests(OwedFixture):
    """A notice once hid its parent only while unread, so a nudge answered with a notice looked like it did
    nothing. A notice now never hides an owed row; the row carries it as its newest word."""

    def rows(self):
        cutoff = desk_d.iso_utc(self.now - dt.timedelta(hours=6))
        return {w["code"]: w for w in deck_views.load_waiting_items(self.d.conn, cutoff=cutoff, working_starts_provider=None)}

    def test_the_parent_stays_owed_and_labelled_while_the_notice_is_unread_and_after(self) -> None:
        code = self.ask("Ship the sample reader?")
        self.tap(code)
        self.tick()
        note = self.d.create_item(owner="ops", kind="notice", subject="Reader is halfway; tests next",
                                  body="Halfway.", parent_code=code)["code"]
        row = self.rows()[code]
        self.assertEqual(row["latest_notice"], {"code": note, "subject": "Reader is halfway; tests next",
                                                "at": desk_d.iso_utc(self.now), "read": False})
        self.tick()
        self.d.decide_item(note, "ack", "")
        self.assertTrue(self.rows()[code]["latest_notice"]["read"], "reading the notice changes its label, not the list")
        res = self.d.nudge_waiting_item(code, delay_seconds=0)
        self.assertFalse(res["coalesced"], "a notice is not a reply: Nudge still reaches the agent")
        self.d.ack_item(owner="ops", code=code, proof="Reader shipped; open the sample library to check")
        self.assertNotIn(code, self.rows())

    def test_a_topic_notice_labels_the_row_and_a_plain_row_has_none(self) -> None:
        code = self.ask("Rotate the sample key?", topic_key="sample:key")
        plain = self.ask("Plain ask?")
        self.tap(code)
        self.tap(plain)
        self.tick()
        self.d.create_item(owner="ops", kind="notice", subject="Rotation scheduled", body="Tonight.", topic_key="sample:key")
        rows = self.rows()
        self.assertEqual(rows[code]["latest_notice"]["subject"], "Rotation scheduled")
        self.assertIsNone(rows[plain]["latest_notice"])

    def test_a_row_from_before_the_ledger_still_clears_on_a_notice(self) -> None:
        code = self.d.submit_pwa_dump(text="ops: an old thought")["routes"][0]["code"]
        self.set_owed_since(self.now + dt.timedelta(minutes=5))
        self.assertIn(code, self.rows())
        self.d.create_item(owner="ops", kind="notice", subject="Done", body="Done.", parent_code=code)
        self.assertNotIn(code, self.rows())


if __name__ == "__main__":
    unittest.main()
