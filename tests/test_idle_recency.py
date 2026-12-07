"""HS202 (D184): idle agent recency data contract (state_since_ts for every team, demo tiers)."""
from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import demo_mode
import system_status


class FleetStateSinceTests(unittest.TestCase):
    def test_state_since_from_status_ms_for_configured_and_unknown_teams(self) -> None:
        with mock.patch.object(system_status, "_FLEET_TEAMS", ("alpha", "beta")), \
                mock.patch.object(system_status, "_PULSE_TEAMS", ("alpha",)):
            pulse = system_status._fleet_pulse_fields("alpha", {"status_ms": 1_700_000_000_000})
            other = system_status._fleet_pulse_fields("beta", {"status_ms": 1_700_000_000_500,
                                                                "labels": {"beta.queue_ready": "3"}})
            stray = system_status._fleet_pulse_fields("gamma", {"status_ms": 1_700_000_000_500,
                                                                 "labels": {"gamma.queue_ready": "3"}})
        self.assertEqual(pulse["state_since_ts"], 1_700_000_000.0)
        # D248: labels flow for every configured workspace (not only pulse: true), never for unknown owners.
        self.assertEqual(other, {"state_since_ts": 1_700_000_000.5, "labels": {"biz.queue_ready": 3}})
        self.assertEqual(stray, {"state_since_ts": 1_700_000_000.5})

    def test_pulse_team_labels_still_forwarded(self) -> None:
        with mock.patch.object(system_status, "_FLEET_TEAMS", ("alpha",)):
            fields = system_status._fleet_pulse_fields(
                "alpha", {"status_ms": 1_700_000_000_000, "labels": {"alpha.queue_ready": "3"}})
        self.assertEqual(fields["labels"], {"biz.queue_ready": 3})

    def test_invalid_status_ms_is_rejected(self) -> None:
        for bad in (True, False, 0, -5, float("nan"), float("inf"), None, "abc", [1], {"x": 1}):
            with self.subTest(bad=bad):
                self.assertNotIn("state_since_ts", system_status._fleet_state_since({"status_ms": bad}))
                self.assertNotIn("state_since_ts", system_status._fleet_pulse_fields("beta", {"status_ms": bad}))

    def test_working_started_at_fallback_without_status_ms(self) -> None:
        fields = system_status._fleet_state_since({"working_started_at": "2026-12-06T10:00:00Z"})
        self.assertNotIn("state_since_ts", fields)
        self.assertEqual(fields["working_started_at"],
                         dt.datetime(2026, 12, 6, 10, tzinfo=dt.timezone.utc).timestamp())
        self.assertEqual(system_status._fleet_state_since({}), {})

    def test_normalize_fleet_preserves_state_since(self) -> None:
        fleet = [
            {"name": "a", "state": "idle", "app": "claude", "state_since_ts": 1_700_000_000.0},
            {"name": "b", "state": "idle", "app": "bash", "state_since_ts": 1_700_000_100.0},
        ]
        out = system_status.normalize_fleet(fleet)
        self.assertEqual([a["state_since_ts"] for a in out], [1_700_000_000.0, 1_700_000_100.0])
        self.assertEqual(out[1]["state"], "shell")


class DemoIdleTiersTests(unittest.TestCase):
    def test_demo_idle_roles_cover_every_recency_tier(self) -> None:
        now = dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc)
        status = demo_mode.build_demo_system_status({}, lambda: now)
        ages = sorted(
            now.timestamp() - a["state_since_ts"] for a in status["fleet"]
            if a["state"] in ("idle", "done") and "state_since_ts" in a
        )
        self.assertTrue(any(age < 2 * 3600 for age in ages))
        self.assertTrue(any(2 * 3600 <= age < 86400 for age in ages))
        self.assertTrue(any(age >= 86400 for age in ages))
        self.assertTrue(all(age > 0 for age in ages))
        self.assertTrue(any(a["state"] == "idle" and "state_since_ts" not in a for a in status["fleet"]))


class DemoDiskShapeTests(unittest.TestCase):
    def test_demo_disks_match_live_collector_fields(self) -> None:
        """PWA Host Vitals renders used_gb / total_gb; the demo must never print 'undefined'."""
        status = demo_mode.build_demo_system_status({}, lambda: dt.datetime(2026, 12, 6, tzinfo=dt.timezone.utc))
        self.assertTrue(status["machine"]["disks"])
        for disk in status["machine"]["disks"]:
            for key in ("mount", "used_pct", "used_gb", "total_gb", "free_gb"):
                self.assertIn(key, disk)
            self.assertAlmostEqual(disk["used_gb"] + disk["free_gb"], disk["total_gb"])
            self.assertAlmostEqual(disk["used_gb"] / disk["total_gb"] * 100, disk["used_pct"], places=1)


if __name__ == "__main__":
    unittest.main()
