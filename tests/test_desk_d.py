#!/usr/bin/env python3
"""Core DeskDaemon SQLite lifecycle and migration tests (public-clean)."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d


class DeskDaemonCoreTests(unittest.TestCase):
    def test_four_primitives_park_decide_undo_and_snooze(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            d = desk_d.DeskDaemon(db)
            try:
                q = d.create_item(
                    owner="product", target_agent="product-orchestrator",
                    kind="question", subject="Ship behind 20% flag?",
                    body="Ready for rollout.", context="## Plan\n- 20% flag",
                    options=[{"key": "A", "label": "20% rollout", "recommended": True}, {"key": "B", "label": "100%"}],
                )
                act = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="action", subject="Approve staging rollout checklist",
                    body="Verify release notes before shipping to staging.",
                    action_meta={"unblocks": "Staging tests", "hint": "~60s", "steps": ["Open dashboard", "Confirm checklist"]},
                )
                n = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="notice", subject="Build green", body="All checks passed.",
                )
                self.assertEqual(len(d.open_items()), 3)

                # Park & unpark Action card
                pk = d.park_action_item(act["code"], parked=True)
                self.assertTrue(pk["parked"])
                self.assertEqual([i["code"] for i in d.parked_action_items()], [act["code"]])
                self.assertEqual(len(d.open_items()), 2)

                unpk = d.park_action_item(act["code"], parked=False)
                self.assertFalse(unpk["parked"])
                self.assertEqual(len(d.open_items()), 3)

                # Decide + Undo
                dec = d.decide_item(q["code"], "option", "A: 20% rollout", delay_seconds=6)
                self.assertEqual(len(d.open_items()), 2)
                d.undo_decision(q["code"], decision_id=dec["decision_id"])
                self.assertEqual(len(d.open_items()), 3)

                # Snooze + Unsnooze
                d.snooze_item(n["code"], "2099-01-01T00:00:00Z")
                self.assertEqual(len(d.snoozed_items()), 1)
                d.unsnooze_item(n["code"])
                self.assertEqual(len(d.snoozed_items()), 0)
            finally:
                d.close()

    def test_done_decision_is_action_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                q = d.create_item(owner="product", target_agent="product-orchestrator", kind="question",
                                  subject="Ship it?", body="Ready.")
                n = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice",
                                  subject="Build green", body="All checks passed.")
                act = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="action",
                                    subject="Rotate key", body="Rotate.", action_meta={"steps": ["Rotate"]})
                for card in (q, n):
                    with self.assertRaisesRegex(ValueError, "only allowed on action cards"):
                        d.decide_item(card["code"], "done", "proof")
                self.assertEqual({i["code"] for i in d.open_items()}, {q["code"], n["code"], act["code"]})
                res = d.decide_item(act["code"], "done", "Rotated; smoke green")
                self.assertEqual(res["status"], "answered")
                row = d.conn.execute("SELECT reply_text FROM items WHERE code = ?", (act["code"],)).fetchone()
                self.assertEqual(row["reply_text"], "Done: Rotated; smoke green")
            finally:
                d.close()

    def test_legacy_db_migration_preserves_sequence_and_enables_action_kind(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "legacy.db"
            conn = sqlite3.connect(db)
            conn.executescript(
                """
                CREATE TABLE items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE NOT NULL,
                    owner TEXT NOT NULL,
                    target_agent TEXT NOT NULL,
                    urgency TEXT NOT NULL DEFAULT 'normal',
                    channel TEXT NOT NULL DEFAULT 'morning_paper',
                    kind TEXT NOT NULL DEFAULT 'question'
                        CHECK (kind IN ('question','approval','dump','notice')),
                    subject TEXT NOT NULL,
                    body TEXT NOT NULL,
                    context TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    outbound_guid TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO items (id, code, owner, target_agent, kind, subject, body, created_at, updated_at)
                VALUES (41, 'OS41', 'ops', 'ops-orchestrator', 'question', 'Legacy Q', 'Body', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z');
                """
            )
            conn.commit()
            conn.close()

            d = desk_d.DeskDaemon(db)
            try:
                act = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="action", subject="Migrated action", body="Works cleanly.",
                    action_meta={"steps": ["Verify"]},
                )
                self.assertGreater(act["id"], 41)
            finally:
                d.close()

    def test_ack_item_preserves_bounded_sanitized_history(self):
        import deck_views

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            d = desk_d.DeskDaemon(db_path=db)
            try:
                card = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="question", subject="History check", body="Check ack trail.",
                )
                code = card["code"]
                for i in range(1, 13):
                    d.ack_item(owner="ops", code=code, status_text=f"Step {i} complete")
                # Duplicate consecutive text updates timestamp without duplicating entry
                d.ack_item(owner="ops", code=code, status_text="Step 12 complete", done=True)
                ack = deck_views.load_item_waiting_ack(d.conn, code)
                self.assertIsNotNone(ack)
                self.assertEqual(ack["status"], "Step 12 complete")
                self.assertEqual(len(ack["history"]), 10)
                self.assertEqual(ack["history"][0]["status"], "Step 3 complete")
                self.assertEqual(ack["history"][-1]["status"], "Step 12 complete")

                # Identical consecutive text from two distinct verified senders preserves both entries
                card2 = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="question", subject="Two-sender dedupe", body="Check sender attribution.",
                )
                code2 = card2["code"]
                d.ack_item(owner="ops", code=code2, status_text="Checks green", sender="ops-orchestrator")
                d.ack_item(owner="ops", code=code2, status_text="Checks green", sender="ops-orchestrator")
                d.ack_item(owner="ops", code=code2, status_text="Checks green", sender="ops-reviewer", done=True)
                ack2 = deck_views.load_item_waiting_ack(d.conn, code2)
                self.assertIsNotNone(ack2)
                self.assertEqual(len(ack2["history"]), 2)
                self.assertEqual(ack2["history"][0]["sender"], "ops-orchestrator")
                self.assertEqual(ack2["history"][1]["sender"], "ops-reviewer")
                raw_meta = json.loads(
                    d.conn.execute("SELECT value FROM meta WHERE key = ?", (f"waiting_ack:{code2}",)).fetchone()["value"]
                )
                self.assertEqual(len(raw_meta["history"]), 2)
                self.assertFalse(raw_meta["history"][0]["done"])
                self.assertTrue(raw_meta["history"][1]["done"])

                # Thought dump title rename via ack_item (dump only; never overwrites Decision subjects)
                dump = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="dump", subject="Raw opening words of voice note", body="Full voice note body.",
                )
                d_code = dump["code"]
                res1 = d.ack_item(owner="ops", code=d_code, status_text="Investigating", title="Agent-named Thought Dump titles")
                self.assertTrue(res1["title_applied"])
                self.assertEqual(res1["title"], "Agent-named Thought Dump titles")
                row_d = d.conn.execute("SELECT subject FROM items WHERE code = ?", (d_code,)).fetchone()
                self.assertEqual(row_d["subject"], "Agent-named Thought Dump titles")
                # Title-only ack preserves existing waiting_ack status
                res2 = d.ack_item(owner="ops", code=d_code, title="Refined dump title")
                self.assertTrue(res2["title_applied"])
                ack_d = deck_views.load_item_waiting_ack(d.conn, d_code)
                self.assertEqual(ack_d["status"], "Investigating")
                # Non-dump card ignores title overwrite
                res3 = d.ack_item(owner="ops", code=code2, status_text="Still green", title="Should not overwrite")
                self.assertFalse(res3["title_applied"])
                row_q = d.conn.execute("SELECT subject FROM items WHERE code = ?", (code2,)).fetchone()
                self.assertEqual(row_q["subject"], "Two-sender dedupe")
                # Rejects path/length/control violations in title
                with self.assertRaises(ValueError):
                    d.ack_item(owner="ops", code=d_code, title="/etc/passwd leak")
                with self.assertRaises(ValueError):
                    d.ack_item(owner="ops", code=d_code, title="x" * 81)
            finally:
                d.close()

    def test_acked_option_decision_appears_in_waiting_until_done(self) -> None:
        """D223 / HS240: actively acked A/B/C decisions appear in Working; unacked ones stay quiet."""
        import deck_views
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            d = desk_d.DeskDaemon(db_path=db)
            try:
                card = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="question", subject="Build routines skill?", body="Pick A or B.",
                    options=[{"key": "A", "label": "Build it"}, {"key": "B", "label": "Skip"}],
                )
                code = card["code"]
                now = desk_d.iso_utc()
                d.conn.execute(
                    "UPDATE items SET status='delivered', reply_text='A: Build it', resolved_at=? WHERE code=?",
                    (now, code),
                )
                d.conn.commit()
                cutoff = "2000-01-01T00:00:00Z"

                # 1. Quick one-tap A/B/C answer with no ack stays quiet (not in Working)
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertEqual([w["code"] for w in waiting], [])

                # 2. Active steer ack puts it into Working with live status
                d.ack_item(owner="ops", code=code, status_text="Building routines skill now")
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertEqual([w["code"] for w in waiting], [code])
                self.assertEqual(waiting[0]["waiting_ack"]["status"], "Building routines skill now")

                # 3. Completing with done=True clears it from Working
                d.ack_item(owner="ops", code=code, status_text="Installed and verified", done=True)
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertEqual([w["code"] for w in waiting], [])

                # 4. Malformed waiting_ack JSON fails closed without crashing SQLite
                card_bad = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="question", subject="Bad meta check", body="Check json_valid.",
                )
                bad_code = card_bad["code"]
                d.conn.execute(
                    "UPDATE items SET status='delivered', reply_text='A: Go', resolved_at=? WHERE code=?",
                    (now, bad_code),
                )
                d.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (f"waiting_ack:{bad_code.upper()}", "{not-valid-json"),
                )
                d.conn.commit()
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertEqual([w["code"] for w in waiting], [])
            finally:
                d.close()


if __name__ == "__main__":
    unittest.main()
