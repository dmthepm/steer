"""A living Alert's timeline reads in true time order, and two real breakdown posts both show (synthetic data)."""

from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_views  # noqa: E402
import desk_d  # noqa: E402

T0 = dt.datetime(2026, 3, 4, 9, 0, 0, tzinfo=dt.timezone.utc)
SUFFIX = desk_d.ALERT_WOKE_BEFORE_OPEN_SUFFIX


class _Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> dt.datetime:
        return self.now


class AlertTimelineOrderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.clock = _Clock()
        self.d = desk_d.DeskDaemon(Path(self.td.name) / "desk.db", now_fn=self.clock)

    def tearDown(self) -> None:
        self.d.close()
        self.td.cleanup()

    def _history(self, code: str) -> list:
        row = self.d.conn.execute("SELECT alert_meta_json FROM items WHERE code = ?", (code,)).fetchone()
        return json.loads(row["alert_meta_json"])["history"]

    def _served_history(self, code: str, history: list) -> list:
        """Store `history` as a pre-fix row would have, then read it back through the API serializer."""
        row = self.d.conn.execute("SELECT alert_meta_json FROM items WHERE code = ?", (code,)).fetchone()
        meta = {**json.loads(row["alert_meta_json"]), "history": history}
        self.d.conn.execute("UPDATE items SET alert_meta_json = ? WHERE code = ?", (json.dumps(meta), code))
        self.d.conn.commit()
        full = self.d.conn.execute("SELECT * FROM items WHERE code = ?", (code,)).fetchone()
        return deck_views.serialize_item(dict(full))["alert_meta"]["history"]

    def test_wake_before_the_card_opened_sorts_first_and_says_so(self) -> None:
        # The producer woke the owner at 09:10 and only carded the alert once it was still active, at 09:25.
        self.clock.now = T0 + dt.timedelta(minutes=25)
        card = self.d.upsert_alert_item(
            owner="ops", alert_key="sentry:queue-31", subject="Queue worker timeout", body="One timeout.",
            target_agent="ops-orchestrator",
            alert_meta={"alert_key": "sentry:queue-31", "severity": "watch", "source": "sentry",
                        "owner_label": "Ops Orchestrator", "woke_at": "2026-03-04T09:10:00Z",
                        "wake_status": "woken"},
        )
        for minutes in (4, 5):  # two real posts with different bodies
            self.clock.now += dt.timedelta(minutes=minutes)
            self.d.merge_alert_breakdown(owner="ops", parent_code=card["code"], body=f"Breakdown after {minutes}m.",
                                         sender="ops-orchestrator")
        hist = self._history(card["code"])
        self.assertEqual([h["event"] for h in hist], ["woke", "opened", "breakdown", "breakdown"])
        self.assertEqual(hist[0]["label"], "Woke Ops Orchestrator" + SUFFIX)
        self.assertEqual([h["at"] for h in hist], sorted(h["at"] for h in hist))

    def test_wake_after_open_keeps_plain_wording(self) -> None:
        card = self.d.upsert_alert_item(
            owner="ops", alert_key="sentry:queue-32", subject="Later wake", body="x",
            alert_meta={"alert_key": "sentry:queue-32", "severity": "watch", "source": "sentry",
                        "owner_label": "Ops Orchestrator", "woke_at": "2026-03-04T09:02:00Z",
                        "wake_status": "woken"},
        )
        hist = self._history(card["code"])
        self.assertEqual([h["event"] for h in hist], ["opened", "woke"])
        self.assertEqual(hist[1]["label"], "Woke Ops Orchestrator")

    def test_already_stored_out_of_order_row_is_served_in_time_order(self) -> None:
        card = self.d.upsert_alert_item(
            owner="ops", alert_key="sentry:queue-33", subject="Stored before the fix", body="x",
            alert_meta={"alert_key": "sentry:queue-33", "severity": "watch", "source": "sentry"},
        )
        served = self._served_history(card["code"], [
            {"at": "2026-03-04T10:30:00Z", "event": "opened", "label": "Opened (Watch)", "severity": "watch"},
            {"at": "2026-03-04T10:12:00Z", "event": "woke", "label": "Woke Ops Orchestrator", "severity": "watch"},
            {"at": "2026-03-04T10:41:00Z", "event": "breakdown", "label": "posted breakdown", "severity": "watch"},
            {"at": "2026-03-04T10:44:00Z", "event": "breakdown", "label": "posted breakdown", "severity": "watch"},
        ])
        self.assertEqual([h["at"][11:16] for h in served], ["10:12", "10:30", "10:41", "10:44"])
        self.assertEqual(served[0]["label"], "Woke Ops Orchestrator" + SUFFIX)
        self.assertEqual(len(served), 4)  # two real breakdown posts both stay

    def test_a_full_length_wake_label_keeps_its_pre_open_note_within_the_cap(self) -> None:
        cap = desk_d.ALERT_HISTORY_LABEL_MAX
        long_label = "Woke " + "x" * (cap - len("Woke "))
        self.assertEqual(len(long_label), cap)
        card = self.d.upsert_alert_item(
            owner="ops", alert_key="sentry:queue-34", subject="Long legacy label", body="x",
            alert_meta={"alert_key": "sentry:queue-34", "severity": "watch", "source": "sentry"},
        )
        served = self._served_history(card["code"], [
            {"at": "2026-03-04T11:20:00Z", "event": "opened", "label": "Opened (Watch)", "severity": "watch"},
            {"at": "2026-03-04T11:05:00Z", "event": "woke", "label": long_label, "severity": "watch"},
        ])
        label = served[0]["label"]
        self.assertTrue(label.endswith(SUFFIX), label)
        self.assertLessEqual(len(label), cap)
        self.assertTrue(label.startswith("Woke xxx"))
        # The clipped label still validates, so the next write on this card does not fail.
        self.assertEqual(desk_d._validate_alert_history(served)[0]["label"], label)

    def test_equal_times_and_offsets_sort_stably(self) -> None:
        hist = [
            {"at": "2026-03-04T12:00:00Z", "event": "updated", "label": "a"},
            {"at": "2026-03-04T04:00:00-08:00", "event": "updated", "label": "b"},
            {"at": "2026-03-04T11:59:59Z", "event": "updated", "label": "c"},
        ]
        self.assertEqual([h["label"] for h in desk_d.order_alert_history(hist)], ["c", "a", "b"])


if __name__ == "__main__":
    unittest.main()
