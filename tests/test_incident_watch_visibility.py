"""Incident Watch alerts reach every Fleet surface: Watch alerts are Fleet warnings, and /api/state carries the
cached active alerts so the Queue Zero strip agrees with Needs you."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import deck_pwa
import steer_config
import system_status

URGENT = {"business": "shop", "business_label": "Shop", "severity_label": "urgent", "short_id": "SHOP-1", "steer_card_code": "AL1"}
WATCH = {"business": "lab", "business_label": "Lab", "severity_label": "watch", "short_id": "LAB-9", "steer_card_code": "AL2"}


class WatchAlertScopeTests(unittest.TestCase):
    def test_watch_only_business_raises_one_fleet_warning(self) -> None:
        iw = {"present": True, "businesses": [{"business": "lab", "label": "Lab", "active_p1": 1}]}
        self.assertEqual(system_status.incident_watch_alerts_scoped(iw), [("warn", "Lab: 1 watch alert", "fleet")])

    def test_urgent_and_watch_are_symmetric_and_pluralised(self) -> None:
        iw = {"present": True, "businesses": [
            {"business": "shop", "label": "Shop", "active_p0": 2, "active_p1": 3},
            {"business": "lab", "active_p1": 1},
        ]}
        self.assertEqual(system_status.incident_watch_alerts_scoped(iw), [
            ("crit", "Shop: 2 urgent alerts", "fleet"),
            ("warn", "Shop: 3 watch alerts", "fleet"),
            ("warn", "lab: 1 watch alert", "fleet"),
        ])

    def test_healthy_absent_and_unreadable_ledgers_raise_no_watch_alert(self) -> None:
        self.assertEqual(system_status.incident_watch_alerts_scoped(None), [])
        self.assertEqual(system_status.incident_watch_alerts_scoped({"present": False}), [])
        self.assertEqual(system_status.incident_watch_alerts_scoped(
            {"present": True, "businesses": [{"business": "lab", "active_p0": 0, "active_p1": 0}]}), [])
        self.assertEqual(system_status.incident_watch_alerts_scoped({"present": True, "error": "Incident watch state is unreadable"}),
                         [("warn", "Incident watch state is unreadable", "machine")])

    def test_watch_only_snapshot_warns_fleet_not_machine(self) -> None:
        snap = {"incident_watch": {"present": True, "businesses": [{"business": "lab", "label": "Lab", "active_p1": 2}],
                                   "active_alerts": [WATCH, dict(WATCH, short_id="LAB-10")]}}
        alerts = system_status.incident_watch_alerts_scoped(snap["incident_watch"])
        self.assertEqual([(lvl, scope) for lvl, _t, scope in alerts], [("warn", "fleet")])


class CachedActiveAlertsTests(unittest.TestCase):
    def _cache(self, key, iw):
        return mock.patch.object(system_status, "_CACHE", {"key": key, "at": time.monotonic(), "data": {"pulse": [], "incident_watch": iw}})

    def test_reads_the_cached_snapshot_with_no_io(self) -> None:
        db = Path("/nonexistent/desk.db")
        key = (db, True, system_status.QUOTA_DIR)
        with self._cache(key, {"present": True, "active_alerts": [URGENT, "junk", None, WATCH]}), \
             mock.patch.object(system_status, "collect_incident_watch", side_effect=AssertionError("no I/O")), \
             mock.patch.object(system_status, "_kick_snapshot_refresh", side_effect=AssertionError("no refresh")):
            self.assertEqual(system_status.get_cached_active_alerts(db), [URGENT, WATCH])

    def test_no_snapshot_for_this_source_is_none_and_unreadable_is_empty(self) -> None:
        db = Path("/nonexistent/desk.db")
        with mock.patch.object(system_status, "_CACHE", {"at": 0.0, "data": None}):
            self.assertIsNone(system_status.get_cached_active_alerts(db))
        with self._cache((db, False, system_status.QUOTA_DIR), {"present": True, "active_alerts": [URGENT]}):
            self.assertIsNone(system_status.get_cached_active_alerts(db, probe_agents=True), "another source's snapshot")
        with self._cache((db, True, system_status.QUOTA_DIR), {"present": True, "error": "bad", "active_alerts": [URGENT]}):
            self.assertEqual(system_status.get_cached_active_alerts(db), [])
        with self._cache((db, True, system_status.QUOTA_DIR), None):
            self.assertEqual(system_status.get_cached_active_alerts(db), [])

    def test_get_cached_pulse_is_unchanged(self) -> None:
        db = Path("/nonexistent/desk.db")
        pulse = [{"owner": "lab"}]
        with mock.patch.object(system_status, "_CACHE", {"key": (db, True, system_status.QUOTA_DIR), "at": time.monotonic(),
                                                         "data": {"pulse": pulse, "incident_watch": {"active_alerts": [WATCH]}}}):
            self.assertIs(system_status.get_cached_pulse(db), pulse)


class ApiStateActiveAlertsTests(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.db = Path(td.name) / "desk.db"
        self.app = deck_pwa.DeckApp(db_path=self.db, token="hs-tok-0123456789abcdef", dry_run_deliveries=True,
                                    config=steer_config.load_steer_config(use_starter_only=True))
        self.addCleanup(self.app.close)

    def _state(self, cache):
        with mock.patch.object(system_status, "_CACHE", cache), \
             mock.patch.object(system_status, "_kick_snapshot_refresh", return_value=False):
            return self.app.get_state()

    def test_state_carries_the_cached_active_alerts(self) -> None:
        key = (self.db, False, system_status.QUOTA_DIR)  # dry-run deliveries: no agent probes
        state = self._state({"key": key, "at": time.monotonic(),
                             "data": {"pulse": [{"owner": "lab"}], "incident_watch": {"present": True, "active_alerts": [WATCH, URGENT]}}})
        self.assertEqual(state["active_alerts"], [WATCH, URGENT])
        self.assertEqual(state["pulse"], [{"owner": "lab"}])

    def test_state_says_nothing_before_any_snapshot(self) -> None:
        state = self._state({"at": 0.0, "data": None})
        self.assertNotIn("active_alerts", state, "absent, so the client keeps what /api/system showed")
        self.assertEqual(state["pulse"], [])

    def test_state_after_close_has_no_alerts_key(self) -> None:
        self.app.close()
        key = (self.db, False, system_status.QUOTA_DIR)
        state = self._state({"key": key, "at": time.monotonic(), "data": {"pulse": [], "incident_watch": {"active_alerts": [WATCH]}}})
        self.assertNotIn("active_alerts", state)


if __name__ == "__main__":
    unittest.main()
