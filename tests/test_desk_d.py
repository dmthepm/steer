#!/usr/bin/env python3
"""Core DeskDaemon SQLite lifecycle and migration tests (public-clean)."""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
