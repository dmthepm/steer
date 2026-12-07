#!/usr/bin/env python3
"""HS262: Codex reset-credit fields and the segmented multi-tank capacity tile."""

from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import demo_mode
import system_status
import system_tiles

NOW = 1_800_000_000.0


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).isoformat().replace("+00:00", "Z")


class CodexCreditFieldsTests(unittest.TestCase):
    def test_available_unexpired_sorted_and_effective_math(self):
        rc = {"available_count": 4, "credits": [
            {"status": "available", "expires_at": _iso(NOW + 18 * 86400), "granted_at": _iso(NOW - 86400)},
            {"status": "available", "expires_at": _iso(NOW + 5 * 86400), "granted_at": _iso(NOW - 86400)},
            {"status": "available", "expires_at": _iso(NOW - 60)},          # expired
            {"status": "used", "expires_at": _iso(NOW + 9 * 86400)},        # not available
            {"status": "available", "expires_at": "not-a-date"},
            "junk",
        ]}
        f = system_status.codex_credit_fields(76, rc, now=NOW)
        self.assertEqual(f["reset_credits_count"], 2)
        self.assertEqual(f["reset_credits_expires"], [_iso(NOW + 5 * 86400), _iso(NOW + 18 * 86400)])
        self.assertEqual(f["next_credit_expires"], _iso(NOW + 5 * 86400))
        self.assertEqual(f["cycle_used_pct"], 76.0)
        self.assertEqual(f["cycle_remaining_pct"], 24.0)
        self.assertEqual(f["effective_total_pct"], 300)
        self.assertEqual(f["effective_used_pct"], 25.3)
        self.assertEqual(f["effective_remaining_pct"], 224.0)

    def test_count_fallback_without_credit_list_and_none_used(self):
        f = system_status.codex_credit_fields(None, {"available_count": 3}, now=NOW)
        self.assertEqual((f["reset_credits_count"], f["reset_credits_expires"], f["next_credit_expires"]), (3, [], None))
        self.assertEqual(f["effective_total_pct"], 400)
        self.assertIsNone(f["cycle_remaining_pct"])
        self.assertIsNone(f["effective_used_pct"])
        self.assertIsNone(f["effective_remaining_pct"])
        none = system_status.codex_credit_fields(40, None, now=NOW)
        self.assertEqual((none["reset_credits_count"], none["effective_used_pct"], none["effective_total_pct"]), (0, 40.0, 100))
        self.assertEqual(system_status.codex_credit_fields(40, {"available_count": True}, now=NOW)["reset_credits_count"], 0)
        capped = system_status.codex_credit_fields(10, {"available_count": 99}, now=NOW)
        self.assertEqual(capped["reset_credits_count"], system_status.CODEX_RESET_CREDITS_MAX)

    def test_collect_pools_reads_codex_cache(self):
        future = time.time() + 6 * 86400
        with tempfile.TemporaryDirectory() as td:
            Path(td, "codex.v1.json").write_text(json.dumps({
                "used_pct": 50, "taken_at": _iso(time.time() - 30),
                "reset_credits": {"available_count": 2, "credits": [
                    {"status": "available", "expires_at": _iso(future)},
                    {"status": "available", "expires_at": _iso(time.time() - 3600)},
                ]},
            }))
            pools = system_status.collect_pools(Path(td), allow_bg_refresh=False, probe_jev=False)
        codex = next(p for p in pools if p["id"] == "codex")
        self.assertEqual(codex["used_pct"], 50.0, "used_pct stays the current cycle for back-compat")
        self.assertEqual(codex["reset_credits_count"], 1)
        self.assertEqual(codex["next_credit_expires"], _iso(future))
        self.assertEqual(codex["effective_used_pct"], 25.0)
        self.assertEqual(codex["note"], "1 reset credit available")


class CodexTankTileTests(unittest.TestCase):
    def _pool(self, **over):
        end = _iso(NOW + 0.376 * 7 * 86400)
        pool = {"id": "codex", "provider": "openai", "used_pct": 76.0, "window_end": end, "age_sec": 120,
                "note": "2 reset credits available"}
        pool.update(over)
        return pool

    def test_segmented_tile_with_two_credits(self):
        fields = system_status.codex_credit_fields(76.0, {"credits": [
            {"status": "available", "expires_at": _iso(NOW + 5 * 86400 + 6 * 3600 + 30)},
            {"status": "available", "expires_at": _iso(NOW + 18 * 86400 + 14 * 3600 + 30)},
        ]}, now=NOW)
        t = system_tiles.pool_tiles([self._pool(**fields)], NOW)[0]
        self.assertEqual((t["value"], t["level"], t["pct"], t["subvalue"]), ("25.3%", "ok", 76.0, "+2 resets"))
        self.assertEqual(t["pace_pct"], 62.4)
        segs = t["segments"]
        self.assertEqual([s["kind"] for s in segs], ["active", "reserve", "reserve"])
        self.assertEqual(segs[0], {"kind": "active", "pct": 76.0, "pace_pct": 62.4, "label": "Tank 1 · 76%", "sub": "24% to reset"})
        self.assertEqual((segs[1]["label"], segs[1]["sub"], segs[1]["pace_pct"]), ("Reset 1", "exp Jan 20", None))
        self.assertEqual(t["more"][0], "Current tank: 76% used (24% to reset) · Cycle 62.4% elapsed")
        self.assertEqual(t["more"][1], "Total pool: 224% left (1 cycle + 2 resets)")
        self.assertEqual(t["more"][2], "Resets expire: Jan 20 (5d 6h) · Feb 2 (18d)")
        self.assertEqual(t["more"][3], "Read 2m ago")
        self.assertFalse(any("reset credits available" in m for m in t["more"]), "segments replace the old note")

    def test_many_credits_cap_reserve_tanks(self):
        t = system_tiles.pool_tiles([self._pool(**system_status.codex_credit_fields(76.0, {"available_count": 6}, now=NOW))], NOW)[0]
        self.assertEqual(len(t["segments"]), 5)
        self.assertEqual([s["label"] for s in t["segments"][1:]], ["Reset 1", "Reset 2", "Reset 3", "+3 more"])
        self.assertTrue(all(s["sub"] == "available" for s in t["segments"][1:]))
        self.assertEqual(t["subvalue"], "+6 resets")

    def test_zero_credits_keeps_single_bar(self):
        t = system_tiles.pool_tiles([self._pool(note="", **system_status.codex_credit_fields(76.0, {}, now=NOW))], NOW)[0]
        self.assertEqual((t["value"], t["level"]), ("76%", "ok"))
        self.assertNotIn("segments", t)
        self.assertNotIn("subvalue", t)
        high = system_tiles.pool_tiles([self._pool(used_pct=85, note="")], NOW)[0]
        self.assertEqual((high["value"], high["level"]), ("85%", "warn"))
        self.assertTrue(high["more"][0].startswith("Cycle "))

    def test_make_tile_bounds_segments(self):
        t = system_tiles.make_tile(id="x", group="capacity", label="X", value="1", segments=[
            {"kind": "active", "pct": 500, "pace_pct": "x", "label": "L" * 60, "sub": "s"},
            {"kind": "evil", "pct": 1},
        ] + [{"kind": "reserve"}] * 9, subvalue="v" * 60)
        self.assertEqual(len(t["segments"]), 6)
        self.assertEqual((t["segments"][0]["pct"], t["segments"][0]["pace_pct"]), (100.0, None))
        self.assertLessEqual(len(t["segments"][0]["label"]), 32)
        self.assertLessEqual(len(t["subvalue"]), 40)
        lone = system_tiles.make_tile(id="x", group="capacity", label="X", value="1", segments=[{"kind": "active", "pct": 4}])
        self.assertNotIn("segments", lone)

    def test_demo_showcases_three_tank_codex(self):
        snap = demo_mode.build_demo_system_status({}, lambda: dt.datetime.fromtimestamp(NOW, tz=dt.timezone.utc))
        tile = next(t for t in system_tiles.attach_tiles(snap, now=NOW)["tiles"] if t["id"] == "pool-codex")
        self.assertEqual([s["kind"] for s in tile["segments"]], ["active", "reserve", "reserve"])
        self.assertEqual(tile["level"], "ok")

    def test_out_of_range_utc_expiry_is_rejected_without_breaking_valid_credits(self):
        """Regression (t8 HS262): out-of-range offset expiry (9999-12-31T23:59:59-10:00) is dropped safely."""
        credits = {
            "available_count": 3,
            "credits": [
                {"status": "available", "expires_at": "9999-12-31T23:59:59-10:00"},
                {"status": "available", "expires_at": "0001-01-01T00:00:00+14:00"},
                {"status": "available", "expires_at": "2027-01-20T18:00:00-04:00"},
            ],
        }
        f = system_status.codex_credit_fields(76.0, credits, now=NOW)
        self.assertEqual(f["reset_credits_count"], 1)
        self.assertEqual(f["reset_credits_expires"], ["2027-01-20T22:00:00Z"])
        self.assertEqual(f["next_credit_expires"], "2027-01-20T22:00:00Z")
        self.assertEqual(f["effective_used_pct"], 38.0)

        # Also verify system_tiles._parse_iso and pool_tiles survive raw unvalidated out-of-range strings.
        self.assertIsNone(system_tiles._parse_iso("9999-12-31T23:59:59-10:00"))
        raw_pool = self._pool(
            reset_credits_count=1,
            reset_credits_expires=["9999-12-31T23:59:59-10:00", "2027-01-20T22:00:00Z"],
            cycle_remaining_pct=24.0,
            effective_used_pct=38.0,
            effective_remaining_pct=124.0,
        )
        tile = system_tiles.pool_tiles([raw_pool], NOW)[0]
        self.assertEqual(tile["segments"][1]["sub"], "exp Jan 20")


if __name__ == "__main__":
    unittest.main()
