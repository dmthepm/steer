#!/usr/bin/env python3
"""Issue #4: scoped System alerts (Fleet | Machine) and the Machine tile adapter."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import demo_mode
import steer_config
import system_status
import system_tiles

HOST = system_status.HOST_LABEL


def _machine(**over):
    m = {
        "host": "box",
        "load": [0.5, 0.4, 0.3],
        "uptime_days": 3.0,
        "ram": {"used_gb": 10.0, "total_gb": 32.0, "avail_gb": 22.0, "used_pct": 31.0},
        "psi": {"level": "ok", "some_avg60": 0.0},
        "swap": {"used_gb": 0.0, "total_gb": 8.0, "used_pct": 0.0, "cold": False},
        "disks": [{"mount": "/", "used_pct": 40.0, "used_gb": 200.0, "total_gb": 500.0, "free_gb": 300.0}],
    }
    m.update(over)
    return m


def _snapshot(*, machine=None, fleet=None, iw=None):
    return {
        "collected_at": "2026-12-06T12:00:00Z",
        "machine": machine or _machine(),
        "pools": [],
        "fleet": fleet or [],
        "pulse": [],
        "incident_watch": iw if iw is not None else {"present": False},
    }


def _queue_db(td: str, *, held=0, failed=0, push_uncertain=0, att_uncertain=0, att_failed=0) -> Path:
    db = Path(td) / "q.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE deliveries (id INTEGER PRIMARY KEY, status TEXT)")
    conn.execute("CREATE TABLE push_deliveries (id INTEGER PRIMARY KEY, state TEXT)")
    conn.execute("CREATE TABLE attachment_deliveries (id INTEGER PRIMARY KEY, status TEXT)")
    conn.executemany("INSERT INTO deliveries (status) VALUES (?)", [("held",)] * held + [("failed",)] * failed)
    conn.executemany("INSERT INTO push_deliveries (state) VALUES (?)", [("uncertain",)] * push_uncertain)
    conn.executemany("INSERT INTO attachment_deliveries (status) VALUES (?)",
                     [("uncertain",)] * att_uncertain + [("failed",)] * att_failed)
    conn.commit()
    conn.close()
    return db


def _collect(snap, db_path=None):
    with mock.patch.object(system_status, "_collect_system_snapshot", return_value=snap):
        return system_status.collect_snapshot(db_path=db_path)


def _scoped(out):
    return list(zip(out["alerts"], out["alert_levels"], out["alert_scopes"]))


class AlertScopeTests(unittest.TestCase):
    def assert_single(self, out, scope, level, text_re):
        rows = _scoped(out)
        self.assertEqual(len(rows), 1, rows)
        text, lvl, sc = rows[0]
        self.assertRegex(text, text_re)
        self.assertEqual((lvl, sc), (level, scope))

    def test_calm_snapshot_has_parallel_empty_scopes(self):
        out = _collect(_snapshot())
        self.assertEqual(out["alerts"], [])
        self.assertEqual(out["alert_scopes"], [])
        self.assertEqual((out["level"], out["level_fleet"], out["level_machine"]), ("ok", "ok", "ok"))

    def test_memory_pressure_is_machine(self):
        out = _collect(_snapshot(machine=_machine(psi={"level": "warn", "some_avg60": 12.5})))
        self.assert_single(out, "machine", "warn", rf"^{HOST} memory pressure 12\.5%$")

    def test_low_ram_is_machine(self):
        ram = {"used_gb": 30.0, "total_gb": 32.0, "avail_gb": 2.0, "used_pct": 94.0}
        out = _collect(_snapshot(machine=_machine(ram=ram, psi=None)))
        self.assert_single(out, "machine", "warn", r"RAM low \(2\.0 GB free\)")

    def test_swap_pressure_is_machine(self):
        ram = {"used_gb": 27.0, "total_gb": 32.0, "avail_gb": 5.0, "used_pct": 84.0}
        swap = {"used_gb": 7.8, "total_gb": 8.0, "used_pct": 97.0, "cold": False}
        out = _collect(_snapshot(machine=_machine(ram=ram, swap=swap, psi=None)))
        self.assert_single(out, "machine", "warn", r"swap under pressure \(97%\)")

    def test_disk_is_machine(self):
        disks = [{"mount": "/", "used_pct": 91.0, "used_gb": 455.0, "total_gb": 500.0, "free_gb": 45.0}]
        out = _collect(_snapshot(machine=_machine(disks=disks)))
        self.assert_single(out, "machine", "warn", r"^Disk / at 91%$")

    def test_blocked_agents_are_fleet(self):
        fleet = [{"owner": "ops", "team_label": "Ops", "name": "ops-qa", "display_label": "QA", "state": "blocked",
                  "role_kind": "standing"}]
        with mock.patch.object(system_status, "fleet_health_alerts", return_value=[]):
            out = _collect(_snapshot(fleet=fleet))
        self.assert_single(out, "fleet", "warn", r"^Blocked: Ops QA$")
        self.assertEqual((out["level_fleet"], out["level_machine"]), ("warn", "ok"))

    def test_fleet_health_alerts_are_fleet_and_lead(self):
        disks = [{"mount": "/", "used_pct": 99.0, "used_gb": 495.0, "total_gb": 500.0, "free_gb": 5.0}]
        health = [("crit", "Ops orchestrator down (bare shell)"), ("warn", "Ops: 1 role at bare shell")]
        with mock.patch.object(system_status, "fleet_health_alerts", return_value=health):
            out = _collect(_snapshot(machine=_machine(disks=disks)))
        self.assertEqual(_scoped(out), [
            ("Ops orchestrator down (bare shell)", "crit", "fleet"),
            ("Ops: 1 role at bare shell", "warn", "fleet"),
            ("Disk / at 99%", "warn", "machine"),
        ])
        self.assertEqual((out["level"], out["level_fleet"], out["level_machine"]), ("crit", "crit", "warn"))

    def test_real_fleet_health_alerts_classify_as_fleet(self):
        fleet = [{"owner": system_status.LOCAL_OWNER, "name": f"{system_status.LOCAL_OWNER}-orchestrator",
                  "role_kind": "orchestrator", "state": "shell"}]
        out = _collect(_snapshot(fleet=fleet))
        self.assertTrue(out["alerts"], "a bare-shell orchestrator raises an alert")
        self.assertEqual(set(out["alert_scopes"]), {"fleet"})

    def test_old_busy_queue_warns_even_without_failed_attempts(self):
        import desk_d
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            d = desk_d.DeskDaemon(db)
            try:
                with d.conn:
                    d.conn.execute(
                        "INSERT INTO deliveries(owner,target_agent,prompt_text,status,attempts,last_error,created_at) VALUES (?,?,?,'queued',0,'agent state=working',?)",
                        ("ops", "ops-orchestrator", "Check progress", desk_d.iso_utc(desk_d.utc_now() - dt.timedelta(minutes=11))),
                    )
                out = _collect(_snapshot(), db_path=db)
            finally:
                d.close()
        self.assertEqual(out["queue"]["stale_queued"], 1)
        self.assertEqual(out["level_machine"], "warn")
        self.assertTrue(any("waiting over 10 minutes" in text for text in out["alerts"]))

    def test_delivery_queue_and_receipts_are_machine(self):
        with tempfile.TemporaryDirectory() as td:
            db = _queue_db(td, held=1, failed=1, push_uncertain=2, att_uncertain=1, att_failed=3)
            out = _collect(_snapshot(), db_path=db)
        self.assertEqual(_scoped(out), [
            ("2 messages couldn't be delivered", "warn", "machine"),
            ("2 uncertain push receipt(s)", "warn", "machine"),
            ("1 uncertain attachment receipt(s)", "warn", "machine"),
            ("3 failed attachment(s)", "warn", "machine"),
        ])
        self.assertEqual((out["level_fleet"], out["level_machine"]), ("ok", "warn"))

    def test_incident_watch_business_incident_is_fleet_watcher_health_is_machine(self):
        iw = {
            "present": True,
            "businesses": [
                {"business": "shop", "label": "Shop", "active_p0": 2, "breaker_tripped": True,
                 "last_run_ok": False, "stale": True, "last_run_age_sec": 1260, "uncertain_sends_24h": 1},
                {"business": "lab", "label": "Lab", "stale": True, "last_run_age_sec": None},
            ],
        }
        out = _collect(_snapshot(iw=iw))
        self.assertEqual(_scoped(out), [
            ("Shop: 2 urgent alerts", "crit", "fleet"),
            ("Shop incident breaker tripped", "warn", "machine"),
            ("Shop incident watch poll failed", "warn", "machine"),
            ("Shop incident watch stale (21m)", "warn", "machine"),
            ("Shop incident watch: 1 uncertain send", "warn", "machine"),
            ("Lab incident watch has no finished poll", "warn", "machine"),
        ])
        self.assertEqual((out["level_fleet"], out["level_machine"]), ("crit", "warn"))

    def test_unreadable_incident_watch_is_machine(self):
        out = _collect(_snapshot(iw={"present": True, "error": "Incident Watch ledger unreadable"}))
        self.assert_single(out, "machine", "warn", r"ledger unreadable")

    def test_unscoped_incident_watch_alerts_stay_backward_compatible(self):
        iw = {"present": True, "businesses": [{"label": "Shop", "active_p0": 1, "breaker_tripped": True}]}
        self.assertEqual(system_status.incident_watch_alerts(iw), [
            ("crit", "Shop: 1 urgent alert"),
            ("warn", "Shop incident breaker tripped"),
        ])

    def test_apply_alert_scopes_rejects_mismatch_and_cleans_unknown(self):
        snap = {"alerts": ["a", "b"], "alert_levels": ["warn", "crit"]}
        with self.assertRaises(ValueError):
            system_status.apply_alert_scopes(dict(snap), ["fleet"])
        out = system_status.apply_alert_scopes(dict(snap), ["bogus", "fleet"])
        self.assertEqual(out["alert_scopes"], ["machine", "fleet"])
        self.assertEqual((out["level_fleet"], out["level_machine"]), ("crit", "warn"))

    def test_cached_snapshot_is_not_mutated_with_scopes(self):
        snap = _snapshot()
        _collect(snap)
        self.assertNotIn("alert_scopes", snap)


NOW = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc).timestamp()


class TileAdapterTests(unittest.TestCase):
    def test_golden_tiles_from_demo_snapshot(self):
        cfg = steer_config.load_steer_config(use_starter_only=True)
        snap = demo_mode.build_demo_system_status(cfg, lambda: dt.datetime.fromtimestamp(NOW, dt.timezone.utc))
        tiles = system_tiles.build_tiles(snap, now=NOW)
        compact = [(t["group"], t["id"], t["label"], t["value"], t["pct"], t["level"], t["detail"]) for t in tiles]
        self.assertEqual(compact, [
            ("capacity", "pool-primary-model-pool", "Primary Model Pool", "24%", 24.0, "ok", "resets 4h 12m"),
            ("capacity", "pool-secondary-pool", "Secondary Pool", "11%", 11.0, "ok", "resets 2d 8h"),
            # HS262: Codex at 76% of its cycle with 2 banked resets reads as 25.3% of the 3-tank pool.
            ("capacity", "pool-codex", "Codex", "25.3%", 76.0, "ok", "resets 2d 15h"),
            ("host", "memory", "Memory", "11.4 / 32.0 GB", 35.6, "ok", "20.6 GB free"),
            ("host", "pressure", "Pressure", "0.0%", 0.0, "ok", "Healthy"),
            ("host", "swap", "Swap", "Cold", 1.2, "ok", "no pressure"),
            ("host", "cpu", "Load", "0.0×", 3.5, "ok", "0.4 on 12 CPUs"),
            ("host", "disk-root", "Disk /", "41%", 41.0, "ok", "295.0 GB free"),
            ("host", "box-3-local-host", "Updates", "3 updates", None, "ok", "No security updates"),
            ("routines", "routine-product-catch-up", "Summarize live status and blockers", "On demand", None, "ok", "Catch me up button"),
            ("routines", "routine-nightly-review", "Review yesterday's merged pull requests", "00:00 UTC", None, "ok", "Next in 12h"),
            ("routines", "routine-ops-catch-up", "Summarize fleet health and open work", "On demand", None, "ok", "Catch me up button"),
            ("routines", "routine-release-notes", "Draft release notes from merged PRs", "Scheduled", None, "ok", "Next in 5h 25m"),
            ("routines", "routine-release-watch", "Watch release repo for new tags", "Scheduled", None, "ok", "Next in 18m"),
            ("routines", "routine-weekly-digest", "Recap shipped work and open decisions", "Off", None, "unknown", "Disabled"),
            ("routines", "routine-inbox-sweep", "Sweep the inbox for replies that need y…", "07:00 PT", None, "ok", "Next in 9h"),
            ("watchers", "incident-watch", "Incident Watch", "OK", None, "ok", "Healthy"),
            ("service", "deliveries", "Deliveries", "0 · 0 · 0", None, "ok", "sending · held · failed"),
            ("service", "push", "Push", "OK", None, "ok", "0 uncertain"),
            ("service", "attachments", "Attachments", "OK", None, "ok", "0 uncertain · 0 failed"),
            ("other", "box-0-backup-nas", "backup-nas", "Online", None, "ok", "Disk 61% · 840.0 GB free"),
            ("other", "box-1-work-laptop", "work-laptop", "Sleeping", None, "ok", "Expected offline"),
            ("other", "box-2-edge-relay", "edge-relay", "Needs attention", None, "warn", "2 security updates"),
        ])
        keys = {"id", "group", "source", "label", "value", "unit", "pct", "pace_pct", "level", "detail", "more",
                "reset_at", "provider", "stale", "age_sec", "action"}
        seg_keys = {"subvalue", "segments"}  # HS262: present only on segmented multi-tank tiles
        optional = seg_keys | {"pool_kind", "remaining_fraction", "limit_reached"}
        for t in tiles:
            self.assertEqual(set(t) - optional, keys)
            self.assertEqual(bool(set(t) & seg_keys), t["id"] == "pool-codex")
            self.assertEqual("pool_kind" in t, t["group"] == "capacity")
            if t["group"] == "capacity":
                self.assertEqual(t["pool_kind"], "agent_quota")
            self.assertEqual(t["source"], "local")
            self.assertIn(t["level"], system_tiles.TILE_LEVELS)
            if t["group"] == "routines" or (t["group"] == "other" and t["level"] == "warn"):
                self.assertEqual(t["action"]["kind"], "steer")
            else:
                self.assertIsNone(t["action"])
        self.assertEqual(snap["machine"]["label"], "Host")
        self.assertEqual(sum(t["group"] == "other" for t in tiles), 3)

    def test_pool_tiles_brand_levels_reset_and_stale_never_green(self):
        end = dt.datetime.fromtimestamp(NOW + 3 * 3600 + 5 * 60, dt.timezone.utc).isoformat()
        pools = [
            {"id": "claude-primary", "provider": "anthropic", "used_pct": 62, "window_end": end},
            {"id": "claude-backup", "provider": "anthropic", "used_pct": 8},
            {"id": "codex", "provider": "openai", "used_pct": 81, "five_hour_used_pct": 40},
            {"id": "antigravity-gemini", "provider": "google", "used_pct": 34, "stale": True, "age_sec": 1080},
            {"id": "jev", "provider": "typesafe", "used_pct": 96.5, "note": "$48.250 / $50 this month · ok"},
            {"id": "antigravity", "provider": "google", "used_pct": None, "stale": True, "age_sec": None},
        ]
        tiles = system_tiles.pool_tiles(pools, NOW)
        got = [(t["label"], t["value"], t["level"], t["provider"], t["detail"]) for t in tiles]
        self.assertEqual(got, [
            ("Claude · Primary", "62%", "ok", "claude", "resets 3h 5m"),
            ("Claude · Backup", "8%", "ok", "claude", ""),
            ("Codex", "81%", "warn", "codex", ""),
            ("AGY · Gemini", "34%", "unknown", "agy", "stale 18m"),
            ("Jev", "96.5%", "crit", "jev", ""),
            ("AGY", "active", "unknown", "agy", "stale"),
        ])
        self.assertEqual(tiles[0]["reset_at"], end)
        self.assertIn("5h window 40% used", tiles[2]["more"])
        self.assertIn("$48.250 / $50 this month · ok", tiles[4]["more"])
        self.assertTrue(tiles[3]["stale"])
        # D204: per-subscription pacing marker (7d weekly for Claude/Codex/AGY, calendar month for Jev)
        self.assertIsNotNone(tiles[0]["pace_pct"])
        self.assertGreater(tiles[0]["pace_pct"], 95.0)  # 3h5m left in 7d cycle -> ~98.2% elapsed
        self.assertIsNone(tiles[1]["pace_pct"])         # no window_end -> None
        self.assertIsNotNone(tiles[4]["pace_pct"])      # Jev calendar-month pace
        self.assertEqual(
            [t["pool_kind"] for t in tiles],
            ["agent_quota", "agent_quota", "agent_quota", "agent_quota", "spend_cap", "agent_quota"],
        )
        self.assertTrue(any("elapsed" in line for line in tiles[0]["more"]))
        custom_pace = system_tiles.pool_pace_pct(
            {"id": "custom", "provider": "anthropic", "window_sec": 18000,
             "window_end": dt.datetime.fromtimestamp(NOW + 9000, tz=dt.timezone.utc).isoformat()},
            NOW,
        )
        self.assertEqual(custom_pace, 50.0)

    def test_pool_kind_classification_and_spend_cap_alerts(self):
        # General OSS classification: explicit pool_kind, rollup=False, unit=usd, and monthly spend providers.
        custom = system_tiles.pool_tiles([
            {"id": "agent-a", "label": "Agent A", "used_pct": 55, "pool_kind": "agent_quota"},
            {"id": "api-budget", "label": "API Budget", "used_pct": 12, "unit": "usd"},
            {"id": "aux-cap", "label": "Aux Cap", "used_pct": 5, "rollup": False},
            {"id": "explicit-cap", "label": "Explicit Cap", "used_pct": 82, "pool_kind": "spend_cap"},
            {"id": "bad-kind", "label": "Bad Kind", "used_pct": 30, "pool_kind": "bogus"},
        ], NOW)
        self.assertEqual(
            [(t["id"], t["pool_kind"], t["level"]) for t in custom],
            [
                ("pool-agent-a", "agent_quota", "ok"),
                ("pool-api-budget", "spend_cap", "ok"),
                ("pool-aux-cap", "spend_cap", "ok"),
                ("pool-explicit-cap", "spend_cap", "warn"),
                ("pool-bad-kind", "agent_quota", "ok"),
            ],
        )
        # Non-capacity tiles drop invalid or stray pool_kind gracefully, and only accept allowlisted values.
        self.assertNotIn("pool_kind", system_tiles.make_tile(id="x", group="host", label="X", value="1", pool_kind="evil"))

        # Hot spend_cap pools surface directly in Needs you alerts (warn >= 80, crit >= 95); calm/stale stay silent.
        base_snap = {
            "collected_at": "2026-12-06T12:00:00Z",
            "machine": {"ram": {"avail_gb": 16.0}, "swap": {"used_pct": 1.0}, "psi": {"level": "ok", "some_avg60": 0.0}, "disks": []},
            "pools": [
                {"id": "claude-primary", "label": "Claude Primary", "pool_kind": "agent_quota", "used_pct": 50.0, "stale": False},
                {"id": "jev", "label": "Utility Cap", "pool_kind": "spend_cap", "used_pct": 0.0, "stale": False},
                {"id": "warn-cap", "label": "Search Cap", "pool_kind": "spend_cap", "used_pct": 84.0, "stale": False},
                {"id": "crit-cap", "label": "Audio Cap", "unit": "usd", "used_pct": 96.0, "stale": False},
                {"id": "stale-cap", "label": "Stale Cap", "pool_kind": "spend_cap", "used_pct": 99.0, "stale": True},
            ],
            "fleet": [],
            "pulse": [],
            "incident_watch": {"status": "ok", "active_alerts": []},
            "routines": [],
        }
        with unittest.mock.patch.object(system_status, "_collect_system_snapshot", return_value=base_snap):
            snap = system_status.collect_snapshot(db_path=None, probe_agents=False)
        pairs = list(zip(snap["alerts"], snap["alert_levels"], snap["alert_scopes"]))
        self.assertIn(("Search Cap spend cap at 84%", "warn", system_status.SCOPE_MACHINE), pairs)
        self.assertIn(("Audio Cap spend cap at 96%", "crit", system_status.SCOPE_MACHINE), pairs)
        self.assertFalse(any("Utility Cap" in a or "Stale Cap" in a for a in snap["alerts"]))
        self.assertEqual(snap["level"], "crit")

    def test_host_tiles_warn_and_crit(self):
        m = _machine(
            ram={"used_gb": 30.0, "total_gb": 32.0, "avail_gb": 2.0, "used_pct": 94.0},
            psi={"level": "crit", "some_avg60": 31.0},
            swap={"used_gb": 7.9, "total_gb": 8.0, "used_pct": 98.0, "cold": False},
            disks=[{"mount": "/scratch", "used_pct": 96.0, "free_gb": 4.0, "used_gb": 96.0, "total_gb": 100.0}],
        )
        tiles = {t["id"]: t for t in system_tiles.host_tiles(m)}
        # HS622: memory PSI crit names the Memory row itself: Stalled, red, with the occupancy bar kept.
        self.assertEqual((tiles["memory"]["level"], tiles["memory"]["vital"], tiles["memory"]["pct"]), ("crit", "Stalled", 94.0))
        self.assertEqual((tiles["pressure"]["level"], tiles["pressure"]["detail"]), ("crit", "Some stall · high"))
        self.assertEqual(tiles["swap"]["level"], "crit")
        self.assertEqual((tiles["disk-scratch"]["level"], tiles["disk-scratch"]["value"]), ("crit", "96%"))
        missing = {t["id"]: t for t in system_tiles.host_tiles({"psi": None, "ram": {}})}
        self.assertEqual(missing["memory"]["level"], "unknown")
        self.assertEqual(missing["pressure"]["level"], "unknown")
        self.assertEqual((missing["swap"]["value"], missing["swap"]["level"]), ("Unavailable", "unknown"))
        self.assertEqual((missing["cpu"]["value"], missing["cpu"]["level"]), ("Unavailable", "unknown"))
        measured_zero = {t["id"]: t for t in system_tiles.host_tiles(
            _machine(swap={"used_gb": 0.0, "total_gb": 8.0, "used_pct": 0.0, "cold": False}, cores=12, load=[0.0, 0.0, 0.0]))}
        self.assertEqual((measured_zero["swap"]["value"], measured_zero["swap"]["level"]), ("0%", "ok"))
        self.assertEqual((measured_zero["cpu"]["value"], measured_zero["cpu"]["level"], measured_zero["cpu"]["detail"]), ("0.0×", "ok", "0.0 on 12 CPUs"))
        with_cores = {t["id"]: t for t in system_tiles.host_tiles(_machine(cores=12, load=[1.92, 1.5, 1.2]))}
        self.assertEqual((with_cores["cpu"]["value"], with_cores["cpu"]["level"], with_cores["cpu"]["detail"]), ("0.2×", "ok", "1.9 on 12 CPUs"))
        heavy_cpu = {t["id"]: t for t in system_tiles.host_tiles(_machine(cores=4, load=[5.2, 4.0, 3.0]))}
        self.assertEqual((heavy_cpu["cpu"]["value"], heavy_cpu["cpu"]["level"]), ("1.3×", "ok"), "Load alone never alarms below 1.5x")
        orig_read = system_status.Path.read_text

        def fail_loadavg(path_self, *args, **kwargs):
            if str(path_self) == "/proc/loadavg":
                raise OSError("unreadable")
            return orig_read(path_self, *args, **kwargs)

        with mock.patch.object(system_status.Path, "read_text", fail_loadavg), \
                mock.patch.object(system_status.os, "getloadavg", side_effect=OSError("no load average")):
            snap = system_status.collect_machine()
        self.assertIsNone(snap["load"])
        snap_cpu = {t["id"]: t for t in system_tiles.host_tiles(snap)}["cpu"]
        self.assertEqual((snap_cpu["value"], snap_cpu["level"]), ("Unavailable", "unknown"))

    def test_negative_load_is_unavailable_but_measured_zero_is_calm(self):
        for m in (_machine(cores=12, load=[-0.5, 0.1, 0.1]), _machine(load=[-1.0, -1.0, -1.0])):
            cpu = {t["id"]: t for t in system_tiles.host_tiles(m)}["cpu"]
            self.assertEqual((cpu["value"], cpu["level"], cpu["pct"]), ("Unavailable", "unknown", None))
        zero = {t["id"]: t for t in system_tiles.host_tiles(_machine(cores=12, load=[0.0, 0.0, 0.0]))}["cpu"]
        self.assertEqual((zero["value"], zero["level"]), ("0.0×", "ok"))
        mixed = {t["id"]: t for t in system_tiles.host_tiles(_machine(cores=4, load=[0.5, -2.0, 0.25]))}["cpu"]
        self.assertEqual(mixed["more"][0], "Load avg (1m/5m/15m): 0.50 · 0.25", "negative samples never printed")

    # ---- HS622: Live host tile (Load as a multiple, Mem / Disk Stalled, unknown never green) ----

    @staticmethod
    def _host(**over):
        base = dict(
            cores=12, load=[2.4, 2.0, 1.8],
            ram={"used_gb": 13.1, "total_gb": 32.0, "avail_gb": 18.9, "used_pct": 41.0},
            psi={"level": "ok", "some_avg60": 0.0, "full_avg60": 0.0},
            psi_io={"some_avg60": 0.4, "full_avg60": 0.1},
            swap={"used_gb": 0.3, "total_gb": 8.0, "used_pct": 4.0, "cold": False},
            disks=[{"mount": "/", "used_pct": 61.0, "used_gb": 305.0, "total_gb": 500.0, "free_gb": 195.0}],
        )
        base.update(over)
        return {t["id"]: t for t in system_tiles.host_tiles(_machine(**base))}

    def test_hs622_healthy_reads_load_as_a_fraction_of_logical_cpus(self):
        t = self._host()
        self.assertEqual((t["cpu"]["label"], t["cpu"]["value"], t["cpu"]["pct"], t["cpu"]["pace_pct"], t["cpu"]["level"]),
                         ("Load", "0.2×", 20.0, None, "ok"))
        self.assertEqual(t["cpu"]["detail"], "2.4 on 12 CPUs")
        for tid in ("memory", "swap", "disk-root"):
            self.assertEqual(t[tid]["level"], "ok", tid)
            self.assertNotIn("vital", t[tid], tid)

    def test_hs622_busy_build_stays_neutral_and_load_never_turns_red(self):
        busy = self._host(load=[12.0, 11.0, 9.0])["cpu"]  # every CPU working, nothing stuck
        self.assertEqual((busy["value"], busy["pct"], busy["pace_pct"], busy["level"]), ("1.0×", 100.0, None, "ok"))
        under = self._host(load=[17.3, 11.0, 9.0])["cpu"]
        self.assertEqual((under["value"], under["level"]), ("1.4×", "ok"))
        for load1 in (17.9, 18.0):  # judged on the shown multiple: every "1.5×" is amber
            amber = self._host(load=[load1, 11.0, 9.0])["cpu"]
            self.assertEqual((amber["value"], amber["level"]), ("1.5×", "warn"), load1)
        for load1 in (35.0, 48.0, 130.0, 1200.0):
            self.assertEqual(self._host(load=[load1, 1.0, 1.0])["cpu"]["level"], "warn", load1)
        self.assertEqual(system_tiles.LOAD_WARN_MULTIPLE, 1.5)

    def test_hs622_load_text_is_uncapped_with_one_decimal_below_ten(self):
        fmt = system_tiles.load_multiple_text
        self.assertEqual([fmt(r) for r in (0.0, 0.04, 0.2, 2.916, 9.94, 9.96, 10.8, 40.0)],
                         ["0.0×", "0.0×", "0.2×", "2.9×", "9.9×", "10×", "11×", "40×"])
        self.assertEqual(self._host(load=[130.0, 1.0, 1.0])["cpu"]["value"], "11×")

    def test_hs622_stalled_fills_load_to_1x_and_marks_1x_with_the_pace_tick(self):
        t = self._host(
            load=[35.0, 30.0, 20.0],
            ram={"used_gb": 28.1, "total_gb": 32.0, "avail_gb": 3.9, "used_pct": 88.0},
            psi={"level": "crit", "some_avg60": 51.6, "full_avg60": 20.2},
            psi_io={"some_avg60": 60.0, "full_avg60": 45.0},
            swap={"used_gb": 8.0, "total_gb": 8.0, "used_pct": 100.0, "cold": False},
        )
        self.assertEqual((t["cpu"]["value"], t["cpu"]["pct"], t["cpu"]["level"]), ("2.9×", 100.0, "warn"))
        self.assertAlmostEqual(t["cpu"]["pace_pct"], 34.3, places=1)
        self.assertEqual((t["memory"]["vital"], t["memory"]["level"], t["memory"]["pct"]), ("Stalled", "crit", 88.0))
        self.assertIn("Memory stalled: PSI some 51.6% · full 20.2% (avg60)", t["memory"]["more"])
        self.assertEqual(t["swap"]["level"], "crit")
        self.assertNotIn("vital", t["disk-root"], "memory wins when IO also trips: swap thrash is IO caused by memory")
        self.assertEqual(t["disk-root"]["level"], "ok")

    def test_hs622_memory_slowing_uses_the_existing_warn_threshold(self):
        warn = system_status.collect_memory_pressure  # thresholds live with the collector; host_tiles reads its level
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "memory"
            f.write_text("some avg10=6.00 avg60=5.00 avg300=1.00 total=1\nfull avg10=0.10 avg60=0.20 avg300=0.10 total=1\n")
            self.assertEqual(warn(f)["level"], "warn")
            f.write_text("some avg10=6.00 avg60=4.99 avg300=1.00 total=1\nfull avg10=0.10 avg60=0.99 avg300=0.10 total=1\n")
            self.assertEqual(warn(f)["level"], "ok")
            f.write_text("some avg10=6.00 avg60=20.00 avg300=1.00 total=1\nfull avg10=0.10 avg60=0.20 avg300=0.10 total=1\n")
            self.assertEqual(warn(f)["level"], "crit")
        t = self._host(psi={"level": "warn", "some_avg60": 6.0, "full_avg60": 0.5}, psi_io={"full_avg60": 30.0}, load=[20.0, 1, 1])
        self.assertEqual((t["memory"]["vital"], t["memory"]["level"]), ("Slowing", "warn"))
        self.assertNotIn("vital", t["disk-root"], "a Slowing memory row still wins over IO")

    def test_pressure_names_the_metric_that_reached_the_level(self):
        cases = [
            (2.1, 0.9, "ok", 2.1, "Healthy"),
            (2.1, 1.0, "warn", 1.0, "Full stall · early"),
            (2.1, 1.9, "warn", 1.9, "Full stall · early"),
            (5.0, 1.9, "warn", 5.0, "Some stall · early"),
            (19.9, 5.0, "crit", 5.0, "Full stall · high"),
            (20.0, 5.0, "crit", 20.0, "Some stall · high"),
        ]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "memory"
            for some, full, level, avg, detail in cases:
                with self.subTest(some=some, full=full):
                    path.write_text(f"some avg10=0 avg60={some} avg300=0\nfull avg10=0 avg60={full} avg300=0\n")
                    psi = system_status.collect_memory_pressure(path)
                    tile = self._host(psi=psi)["pressure"]
                    self.assertEqual((tile["level"], tile["value"], tile["pct"], tile["detail"]),
                                     (level, f"{avg:.1f}%", avg, detail))
                    self.assertIn(f"some avg60: {some:.1f}%", tile["more"][0])
                    self.assertIn(f"full avg60: {full:.1f}%", tile["more"][0])
                    self.assertRegex(tile["more"][1], "early.*host-pressure.*sustained")
                    if detail.startswith("Full"):
                        alerts = _collect(_snapshot(machine=_machine(psi=psi)))["alerts"]
                        self.assertEqual(alerts, [f"{HOST} memory pressure {avg:.1f}% (full stall)"])

    def test_swap_needs_memory_stress_to_go_red(self):
        for level, ram, pct, expected in [
            ("warn", {"avail_gb": 15, "used_pct": 53}, 98.9, "warn"),
            ("warn", {"avail_gb": 4, "used_pct": 85}, 100, "warn"),
            ("warn", {"avail_gb": 15}, 85, "warn"),
            ("warn", {"avail_gb": 15}, 84.9, "ok"),
            ("warn", {"avail_gb": 3.9}, 95, "crit"),
            ("warn", {"avail_gb": 8, "used_pct": 85.1}, 99, "crit"),
            ("warn", {"avail_gb": 8, "total_gb": 64}, 99, "crit"),
            ("warn", {"avail_gb": 8, "avail_pct": 14}, 99, "crit"),
            ("crit", {"avail_gb": 15}, 95, "crit"),
            ("crit", {"avail_gb": 15}, 94.9, "warn"),
            (None, {"avail_gb": 15}, 99, "ok"),
            (None, {"avail_gb": 3}, 99, "crit"),
        ]:
            with self.subTest(level=level, ram=ram, pct=pct):
                psi = {"level": level, "some_avg60": 6.1, "full_avg60": 5 if level == "crit" else 1.9} if level else None
                tile = self._host(ram=ram, psi=psi, swap={"used_pct": pct, "cold": False})["swap"]
                self.assertEqual((tile["level"], tile["pct"]), (expected, pct))
                if level == expected == "warn":
                    self.assertIn("mild stall", tile["detail"])

    def test_high_swap_returns_to_cold_when_psi_recovers(self):
        original = Path.read_text

        def read(path, *args, **kwargs):
            if str(path) == "/proc/meminfo":
                return "MemTotal: 33554432 kB\nMemAvailable: 3145728 kB\nSwapTotal: 8388608 kB\nSwapFree: 0 kB\n"
            if str(path) == "/proc/pressure/memory":
                return "some avg10=0 avg60=0 avg300=0\nfull avg10=0 avg60=0 avg300=0\n"
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", read):
            machine = system_status.collect_machine({})
        self.assertTrue(machine["swap"]["cold"])
        swap = self._host(**machine)["swap"]
        self.assertEqual((swap["level"], swap["value"], swap["pct"]), ("ok", "Cold", 100))

    def test_hs622_disk_stalled_needs_io_pressure_and_a_backed_up_load(self):
        stalled = self._host(load=[30.0, 25.0, 20.0], psi_io={"some_avg60": 40.0, "full_avg60": 30.0})
        self.assertEqual((stalled["disk-root"]["vital"], stalled["disk-root"]["level"], stalled["disk-root"]["value"]),
                         ("Stalled", "crit", "61%"))
        self.assertIn("Disk stalled: IO PSI full 30.0% (avg60) with Load 2.5×", stalled["disk-root"]["more"])
        self.assertNotIn("vital", stalled["memory"])
        self.assertEqual(stalled["memory"]["level"], "ok")
        edge = self._host(load=[12.0, 1, 1], psi_io={"full_avg60": 20.0})["disk-root"]
        self.assertEqual((edge["vital"], edge["level"]), ("Stalled", "crit"), "io full avg60 >= 20% and Load >= 1.0x")
        slowing = self._host(load=[12.0, 1, 1], psi_io={"full_avg60": 8.0})["disk-root"]
        self.assertEqual((slowing["vital"], slowing["level"]), ("Slowing", "warn"))
        calm_box_copy = self._host(load=[11.9, 1, 1], psi_io={"full_avg60": 63.0})["disk-root"]
        self.assertNotIn("vital", calm_box_copy, "one big copy on an idle box is not a stall")
        quiet_io = self._host(load=[30.0, 1, 1], psi_io={"full_avg60": 4.9})["disk-root"]
        self.assertNotIn("vital", quiet_io)
        no_io = self._host(load=[30.0, 1, 1], psi_io=None)["disk-root"]
        self.assertNotIn("vital", no_io)
        self.assertEqual(no_io["level"], "unknown", "no IO PSI: the Disk stall state is unknown, never calm")
        self.assertEqual((system_tiles.IO_STALL_FULL_AVG60, system_tiles.IO_SLOW_FULL_AVG60, system_tiles.IO_LOAD_GATE), (20.0, 5.0, 1.0))
        # The word lands on the row the Live band shows: root first, else the first disk.
        both = self._host(load=[30.0, 1, 1], psi_io={"full_avg60": 30.0}, disks=[
            {"mount": "/scratch", "used_pct": 90.0, "free_gb": 10.0}, {"mount": "/", "used_pct": 61.0, "free_gb": 195.0}])
        self.assertEqual((both["disk-root"].get("vital"), both["disk-scratch"].get("vital")), ("Stalled", None))
        self.assertEqual(both["disk-scratch"]["level"], "warn", "its own fullness level is untouched")
        only = self._host(load=[30.0, 1, 1], psi_io={"full_avg60": 30.0}, disks=[{"mount": "/scratch", "used_pct": 96.0}])
        self.assertEqual((only["disk-scratch"]["vital"], only["disk-scratch"]["level"]), ("Stalled", "crit"))

    def test_hs622_missing_io_psi_keeps_occupancy_but_never_paints_disk_calm(self):
        # Security recheck case: no IO PSI, 20% disk use, Load 1.0x used to read disk-root 20% ok.
        t = self._host(load=[12.0, 1, 1], psi_io=None, disks=[{"mount": "/", "used_pct": 20.0, "free_gb": 400.0}])
        d = t["disk-root"]
        self.assertEqual((d["value"], d["pct"], d["level"]), ("20%", 20.0, "unknown"))
        self.assertNotIn("vital", d)
        self.assertIn("Disk pressure unavailable on this host", d["more"])
        for used, level in ((90.0, "warn"), (96.0, "crit")):
            full = self._host(psi_io=None, disks=[{"mount": "/", "used_pct": used}])["disk-root"]
            self.assertEqual((full["level"], full["pct"]), (level, used), "a measured capacity warning still shows")
        # Unreadable IO PSI next to a memory stall: memory still names the cause, the disk stays unknown.
        st = self._host(load=[35.0, 1, 1], psi={"level": "crit", "some_avg60": 40.0, "full_avg60": 9.0}, psi_io=None)
        self.assertEqual((st["memory"]["vital"], st["disk-root"]["level"]), ("Stalled", "unknown"))
        self.assertNotIn("vital", st["disk-root"])
        # No Load to gate IO by is unknown too; a readable IO PSI with a quiet Load stays calm.
        self.assertEqual(self._host(load=None)["disk-root"]["level"], "unknown")
        self.assertEqual(self._host(load=[0.5, 1, 1], psi_io={"full_avg60": 63.0})["disk-root"]["level"], "ok")

    def test_hs622_no_psi_is_unknown_never_green(self):
        mac = self._host(psi=None, psi_io=None)
        self.assertEqual((mac["memory"]["level"], mac["memory"]["pct"]), ("unknown", 41.0))
        self.assertNotIn("vital", mac["memory"])
        self.assertIn("Memory pressure unavailable on this host", mac["memory"]["more"])
        self.assertEqual(mac["pressure"]["level"], "unknown")
        full = self._host(psi=None, ram={"used_gb": 30.0, "total_gb": 32.0, "avail_gb": 2.0, "used_pct": 94.0})
        self.assertEqual(full["memory"]["level"], "warn", "a measured occupancy warning still shows")
        bare = {t["id"]: t for t in system_tiles.host_tiles({"psi": None, "ram": {}, "swap": {"used_pct": None, "total_gb": 0.0}})}
        self.assertEqual({k: bare[k]["level"] for k in ("memory", "pressure", "swap", "cpu")},
                         dict.fromkeys(("memory", "pressure", "swap", "cpu"), "unknown"))
        self.assertEqual((bare["swap"]["value"], bare["swap"]["pct"]), ("Unavailable", None))

    def test_hs622_swap_without_meminfo_is_unknown_not_a_calm_zero(self):
        orig_read = system_status.Path.read_text

        def no_meminfo(path_self, *args, **kwargs):
            if str(path_self) == "/proc/meminfo":
                raise OSError("no /proc/meminfo here")
            return orig_read(path_self, *args, **kwargs)

        with mock.patch.object(system_status.Path, "read_text", no_meminfo):
            m = system_status.collect_machine({})
        self.assertIsNone(m["swap"]["used_pct"])
        self.assertFalse(m["swap"]["cold"])
        swap = {t["id"]: t for t in system_tiles.host_tiles(m)}["swap"]
        self.assertEqual((swap["value"], swap["level"], swap["pct"]), ("Unavailable", "unknown", None))
        out = _collect(_snapshot(machine=m))  # the alert pass reads the same unknown swap without crashing
        self.assertFalse(any("swap" in a for a in out["alerts"]))
        # A Linux host with no swap configured reads Off, not a 0% bar that looks like headroom.
        off = self._host(swap={"used_gb": 0.0, "total_gb": 0.0, "used_pct": 0.0, "cold": False})["swap"]
        self.assertEqual((off["value"], off["pct"], off["level"], off["detail"]), ("Off", None, "ok", "no swap configured"))

        def meminfo_no_swap(path_self, *args, **kwargs):
            if str(path_self) == "/proc/meminfo":
                return "MemTotal: 1000 kB\nMemAvailable: 500 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"
            return orig_read(path_self, *args, **kwargs)

        with mock.patch.object(system_status.Path, "read_text", meminfo_no_swap):
            m = system_status.collect_machine({})
        self.assertEqual(m["swap"]["used_pct"], 0.0)
        self.assertEqual({t["id"]: t for t in system_tiles.host_tiles(m)}["swap"]["value"], "Off")

    def test_hs622_mac_keeps_load_from_getloadavg_while_stall_words_stay_unknown(self):
        orig_read = system_status.Path.read_text

        def no_proc(path_self, *args, **kwargs):
            if str(path_self).startswith("/proc/"):
                raise OSError("no /proc on macOS")
            return orig_read(path_self, *args, **kwargs)

        with mock.patch.object(system_status.Path, "read_text", no_proc), \
                mock.patch.object(system_status.os, "getloadavg", return_value=(4.8, 3.1, 2.04)), \
                mock.patch.object(system_status.os, "cpu_count", return_value=10):
            m = system_status.collect_machine({})
        self.assertEqual((m["load"], m["cores"], m["psi"], m["psi_io"]), ([4.8, 3.1, 2.04], 10, None, None))
        t = {x["id"]: x for x in system_tiles.host_tiles(m)}
        self.assertEqual((t["cpu"]["value"], t["cpu"]["level"], t["cpu"]["detail"]), ("0.5×", "ok", "4.8 on 10 CPUs"))
        self.assertEqual((t["swap"]["value"], t["swap"]["level"]), ("Unavailable", "unknown"))
        self.assertEqual((t["memory"]["level"], t["pressure"]["level"]), ("unknown", "unknown"))
        self.assertEqual((t["disk-root"]["level"] if "disk-root" in t else "unknown"), "unknown")
        for x in t.values():
            self.assertNotIn("vital", x, "no stall word without PSI")

    def test_hs622_io_pressure_reuses_the_psi_parser_without_memory_levels(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "io"
            f.write_text("some avg10=63.50 avg60=41.20 avg300=12.00 total=9\nfull avg10=49.60 avg60=30.10 avg300=9.00 total=9\n")
            io = system_status.collect_io_pressure(f)
            self.assertEqual(io, {"some_avg10": 63.5, "some_avg60": 41.2, "full_avg10": 49.6, "full_avg60": 30.1})
            f.write_text("some avg10=1 avg60=x avg300=1 total=1\n")
            self.assertIsNone(system_status.collect_io_pressure(f))
            self.assertIsNone(system_status.collect_io_pressure(Path(td) / "missing"))
        self.assertIn("psi_io", system_status.collect_machine({}))

    def test_collect_machine_carries_host_label_and_raw_nodename(self):
        snap = system_status.collect_machine({"host_label": "Studio"})
        self.assertEqual(snap["label"], "Studio")
        self.assertEqual(snap["host"], system_status.os.uname().nodename)
        self.assertEqual(system_status.collect_machine({})["label"], "")

    def test_watcher_tile_shows_health_not_business_incidents(self):
        healthy = {"present": True, "last_run_age_sec": 180,
                   "businesses": [{"label": "Shop", "active_p0": 3, "wakes_24h": 2}]}
        t = system_tiles.watcher_tiles(healthy)[0]
        self.assertEqual((t["value"], t["level"], t["detail"]), ("OK", "ok", "last run 3m ago"))
        self.assertNotIn("urgent", json.dumps(t))
        stale = {"present": True, "businesses": [{"label": "Shop", "stale": True, "last_run_age_sec": 1200}]}
        t = system_tiles.watcher_tiles(stale)[0]
        self.assertEqual((t["level"], t["detail"]), ("warn", "Shop stale 20m"))
        self.assertEqual(system_tiles.watcher_tiles({"present": False})[0]["level"], "unknown")
        self.assertEqual(system_tiles.watcher_tiles({"present": True, "error": "bad"})[0]["value"], "Unreadable")

    def test_service_tiles_warn_on_held_and_uncertain(self):
        tiles = {t["id"]: t for t in system_tiles.service_tiles(
            {"queued": 1, "held": 2, "failed": 0, "push_uncertain": 1, "att_failed": 1})}
        self.assertEqual((tiles["deliveries"]["value"], tiles["deliveries"]["level"]), ("1 · 2 · 0", "warn"))
        self.assertEqual((tiles["push"]["value"], tiles["push"]["level"], tiles["push"]["detail"]),
                         ("1 uncertain", "warn", "0 failed"))
        self.assertEqual((tiles["attachments"]["value"], tiles["attachments"]["level"]), ("1 need care", "warn"))
        # Regression (t8): failed-only push (push_failed > 0, push_uncertain == 0) must warn, never green OK
        fail_only = {t["id"]: t for t in system_tiles.service_tiles({"push_uncertain": 0, "push_failed": 2})}
        self.assertEqual((fail_only["push"]["value"], fail_only["push"]["level"], fail_only["push"]["detail"]),
                         ("2 failed", "warn", "2 failed"))
        both = {t["id"]: t for t in system_tiles.service_tiles({"push_uncertain": 3, "push_failed": 2})}
        self.assertEqual((both["push"]["value"], both["push"]["level"], both["push"]["detail"]),
                         ("3 uncertain", "warn", "2 failed"))

    def test_push_errors_clear_per_endpoint_after_later_pushed_delivery(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "push.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE deliveries (id INTEGER PRIMARY KEY, status TEXT)")
            conn.execute(
                "CREATE TABLE push_deliveries (event_key TEXT, endpoint TEXT, state TEXT, created_at REAL, pushed_at REAL)"
            )
            # ep1 hit transient outage errors at t=100,105 then recovered with pushed at t=200
            conn.executemany(
                "INSERT INTO push_deliveries (event_key, endpoint, state, created_at, pushed_at) VALUES (?, ?, ?, ?, ?)",
                [
                    ("A:new", "ep1", "uncertain", 100.0, None),
                    ("B:new", "ep1", "failed", 105.0, None),
                    ("C:new", "ep1", "pushed", 200.0, 200.0),
                ],
            )
            conn.commit()
            conn.close()
            out = _collect(_snapshot(), db_path=db)
            self.assertEqual((out["queue"]["push_uncertain"], out["queue"]["push_failed"]), (0, 0))
            self.assertEqual(out["alerts"], [])

            # in_app_acked does NOT prove Web Push transport recovered; ep2 stays warned
            conn = sqlite3.connect(db)
            conn.executemany(
                "INSERT INTO push_deliveries (event_key, endpoint, state, created_at, pushed_at) VALUES (?, ?, ?, ?, ?)",
                [
                    ("D:new", "ep2", "uncertain", 110.0, None),
                    ("E:new", "ep2", "in_app_acked", 210.0, None),
                ],
            )
            conn.commit()
            conn.close()
            out = _collect(_snapshot(), db_path=db)
            self.assertEqual((out["queue"]["push_uncertain"], out["queue"]["push_failed"]), (1, 0))
            self.assertIn("1 uncertain push receipt(s)", out["alerts"])

            # A new error on ep1 AFTER its t=200 recovery warns again (and equal timestamp fails closed)
            conn = sqlite3.connect(db)
            conn.executemany(
                "INSERT INTO push_deliveries (event_key, endpoint, state, created_at, pushed_at) VALUES (?, ?, ?, ?, ?)",
                [
                    ("F:new", "ep1", "failed", 200.0, None),
                    ("G:new", "ep1", "uncertain", 250.0, None),
                ],
            )
            conn.commit()
            conn.close()
            out = _collect(_snapshot(), db_path=db)
            self.assertEqual((out["queue"]["push_uncertain"], out["queue"]["push_failed"]), (2, 1))

    def test_make_tile_bounds_and_sanitizes(self):
        t = system_tiles.make_tile(id="../../X Y", group="evil", label="L " + "x" * 99, value="v\x00",
                                   level="purple", pct=250, provider="evilcorp", reset_at="not a date",
                                   more=["a", "", "b", "c", "d", "e"])
        self.assertEqual(t["id"], "x-y")
        self.assertEqual(t["group"], "other")
        self.assertEqual(len(t["label"]), 40)
        self.assertNotIn(" ", t["label"])
        self.assertEqual(t["value"], "v")
        self.assertEqual(t["level"], "unknown")
        self.assertEqual(t["pct"], 100.0)
        self.assertEqual(t["provider"], "")
        self.assertIsNone(t["reset_at"])
        self.assertEqual(t["more"], ["a", "b", "c", "d"])

    def test_make_tile_action_is_strictly_sanitized(self):
        def act(**kw):
            return system_tiles.make_tile(id="r", group="routines", label="R", value="v", action=kw or None)["action"]

        self.assertIsNone(act())
        self.assertEqual(act(kind="steer", owner="ops", prefill="Routine r (watch): ", label="Steer routine", extra="x"),
                         {"kind": "steer", "label": "Steer routine", "owner": "ops", "prefill": "Routine r (watch): "})
        for bad in ({"kind": "exec", "owner": "ops", "prefill": "x"}, {"kind": "steer", "owner": "Ops", "prefill": "x"},
                    {"kind": "steer", "owner": "../x", "prefill": "x"}, {"kind": "steer", "owner": "ops", "prefill": "  "},
                    {"kind": "steer", "owner": "ops", "prefill": 5}, {"kind": "steer", "prefill": "x"}):
            self.assertIsNone(act(**bad), bad)
        long = act(kind="steer", owner="ops", prefill="  a\x00b\n\u2028c  " + "y" * 400, label="")
        self.assertEqual(long["label"], "Steer routine")
        self.assertEqual(len(long["prefill"]), 200)
        self.assertTrue(long["prefill"].startswith("a b c y"))
        self.assertIsNone(system_tiles.make_tile(id="r", group="routines", label="R", value="v", action="steer")["action"])

    def test_attach_tiles_is_additive(self):
        snap = _collect(_snapshot())
        out = system_tiles.attach_tiles(snap, now=NOW)
        for key in snap:
            self.assertEqual(out[key], snap[key])
        self.assertNotIn("tiles", snap)
        self.assertEqual([g["id"] for g in out["tile_groups"]], ["capacity", "host", "routines", "watchers", "service", "other"])
        self.assertFalse(any(t["group"] == "routines" for t in out["tiles"]), "no routines configured → empty group")

    def test_demo_api_system_serves_scopes_and_tiles(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "demo.db"
            demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
            srv = deck_pwa.run_server(host="127.0.0.1", port=0, db_path=db_path, demo_mode=True,
                                      config=steer_config.load_steer_config(use_starter_only=True))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/system") as r:
                    data = json.loads(r.read().decode("utf-8"))
            finally:
                srv.shutdown()
                srv.server_close()
        self.assertEqual(data["level"], "ok")
        self.assertEqual((data["alert_scopes"], data["level_fleet"], data["level_machine"]), ([], "ok", "ok"))
        self.assertTrue(data["tiles"])
        self.assertIn("fleet", data)
        self.assertIn("pools", data)


ROUTINES_TOML = """
[routine.midnight-architect]
schedule = "0 0 * * *"
timezone = "America/Los_Angeles"
mode = "routine"
skill = "daily-architect-review"
template = "claude-opus"
cwd = "/srv/private/work"
prompt = "secret prompt text"
max_minutes = 25
expires = 2027-03-01
enabled = true

[routine.oss-pulse]
schedule = "0 8 * * *"
timezone = "America/Los_Angeles"
mode = "watch"
command = ["collector", "--token-env", "PRIVATE_TOKEN"]
on_change = true

[routine.morning-paper]
schedule = "0 6 * * *"
timezone = "America/Los_Angeles"
mode = "routine"
skill = "audio-brief"
cwd = "/srv/private/work"
enabled = false

[routine.old-trial]
schedule = "*/15 * * * *"
timezone = "UTC"
mode = "watch"
command = ["true"]
expires = "2026-01-01"

[routine.flaky]
schedule = "30 7 * * 1-5"
timezone = "Not/AZone"
mode = "routine"
skill = "Bad Skill!"
cwd = "/srv/private/work"

[routine."../escape"]
schedule = "0 0 * * *"
mode = "watch"
command = ["true"]
"""


def _routine_db(path: Path, rows) -> Path:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE routines (id TEXT PRIMARY KEY, sched TEXT, next_run_at TEXT, last_run_at TEXT, "
                 "last_run_key TEXT, last_hash TEXT, active_terminal TEXT, active_started_at TEXT, "
                 "active_run_key TEXT, status TEXT)")
    conn.executemany("INSERT INTO routines (id, next_run_at, last_run_at, status, active_terminal) VALUES (?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    return path


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds")


class RoutineTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.toml = self.root / "routines.toml"
        self.toml.write_text(ROUTINES_TOML, encoding="utf-8")

    def tearDown(self):
        self._td.cleanup()

    def _cfg(self, db: Path, toml: Path = None, owner: str = "ops"):
        return {"runtime": {"routines": [{"owner": owner, "config": str(toml or self.toml), "db": str(db)}]}}

    def test_collect_routines_reads_toml_and_db_read_only_and_sanitized(self):
        db = _routine_db(self.root / "state.db", [
            ("midnight-architect", _iso(NOW + 5700), _iso(NOW - 80000), "scheduled", "w1:p1"),
            ("oss-pulse", _iso(NOW + 3600), None, "ambiguous", None),
            ("flaky", "not a date", _iso(NOW - 60), "<script>", None),
        ])
        before = db.read_bytes()
        out = system_status.collect_routines(self._cfg(db), now=NOW)
        self.assertEqual(db.read_bytes(), before, "state DB is never written")
        by = {r["id"]: r for r in out}
        self.assertEqual(list(by), ["midnight-architect", "oss-pulse", "morning-paper", "old-trial", "flaky"])
        keys = {"id", "owner", "mode", "schedule", "timezone", "skill", "enabled", "expires", "status", "next_run_at", "last_run_at",
                "kind", "has_preflight", "script_name", "template", "on_change", "max_minutes", "trigger", "trigger_label", "title",
                "source", "summary", "snapshot_stale"}
        for r in out:
            self.assertEqual(set(r), keys)
            self.assertEqual((r["source"], r["summary"], r["snapshot_stale"]), ("config", "", False))
            self.assertEqual(r["owner"], "ops")
        self.assertEqual(by["midnight-architect"], {
            "id": "midnight-architect", "owner": "ops", "mode": "routine", "schedule": "0 0 * * *",
            "timezone": "America/Los_Angeles", "skill": "daily-architect-review", "enabled": True,
            "expires": "2027-03-01", "status": "scheduled", "next_run_at": _iso(NOW + 5700), "last_run_at": _iso(NOW - 80000),
            "kind": "skill", "has_preflight": False, "script_name": "", "template": "claude-opus", "on_change": False,
            "max_minutes": 25, "trigger": "schedule", "trigger_label": "", "title": "",
            "source": "config", "summary": "", "snapshot_stale": False,
        })
        self.assertEqual((by["oss-pulse"]["kind"], by["oss-pulse"]["script_name"], by["oss-pulse"]["on_change"]),
                         ("watch", "collector", True), "a watch shows only its command's basename")
        self.assertEqual((by["oss-pulse"]["mode"], by["oss-pulse"]["status"], by["oss-pulse"]["skill"]), ("watch", "ambiguous", ""))
        self.assertEqual((by["morning-paper"]["enabled"], by["morning-paper"]["status"]), (False, "disabled"))
        self.assertEqual((by["old-trial"]["status"], by["old-trial"]["expires"]), ("expired", "2026-01-01"))
        self.assertEqual((by["flaky"]["timezone"], by["flaky"]["skill"], by["flaky"]["status"], by["flaky"]["next_run_at"]),
                         ("", "", "pending", None), "bad tz / skill / status / timestamps are dropped")
        blob = json.dumps(out)
        for leak in ("/srv/private", "secret prompt", "PRIVATE_TOKEN", "--token-env", "w1:p1", str(self.root), "escape"):
            self.assertNotIn(leak, blob)

    def test_collect_routines_fails_safe(self):
        missing_db = self.root / "never.db"
        out = system_status.collect_routines(self._cfg(missing_db), now=NOW)
        self.assertEqual(len(out), 5)
        self.assertTrue(all(r["next_run_at"] is None for r in out))
        self.assertEqual({r["id"]: r["status"] for r in out}["midnight-architect"], "pending")
        self.assertFalse(missing_db.exists(), "mode=ro never creates the DB")

        garbage = self.root / "garbage.db"
        garbage.write_bytes(b"not sqlite at all" * 100)
        self.assertEqual(len(system_status.collect_routines(self._cfg(garbage), now=NOW)), 5)
        no_table = self.root / "empty.db"
        sqlite3.connect(no_table).close()
        self.assertEqual(len(system_status.collect_routines(self._cfg(no_table), now=NOW)), 5)

        bad_toml = self.root / "bad.toml"
        bad_toml.write_text("[routine.x\nnope", encoding="utf-8")
        self.assertEqual(system_status.collect_routines(self._cfg(missing_db, bad_toml), now=NOW), [])
        self.assertEqual(system_status.collect_routines(self._cfg(missing_db, self.root / "nope.toml"), now=NOW), [])
        self.assertEqual(system_status.collect_routines(self._cfg(missing_db, self.root), now=NOW), [], "a directory is not a config")
        huge = self.root / "huge.toml"
        huge.write_text("# " + "x" * (300 * 1024), encoding="utf-8")
        self.assertEqual(system_status.collect_routines(self._cfg(missing_db, huge), now=NOW), [])
        self.assertEqual(system_status.collect_routines({}, now=NOW), [])
        self.assertEqual(system_status.collect_routines({"runtime": {"routines": "bad"}}, now=NOW), [])
        self.assertEqual(system_status.collect_routines({"runtime": {"routines": [None, 5]}}, now=NOW), [])

    def test_collect_routines_is_bounded(self):
        many = self.root / "many.toml"
        many.write_text("".join(f'[routine.r{i}]\nschedule = "0 0 * * *"\nmode = "watch"\ncommand = ["true"]\n' for i in range(80)),
                        encoding="utf-8")
        out = system_status.collect_routines(self._cfg(self.root / "x.db", many), now=NOW)
        self.assertEqual(len(out), system_status.MAX_ROUTINES)

    def test_snapshot_attaches_routines(self):
        snap = _snapshot()
        snap["routines"] = system_status.collect_routines(self._cfg(self.root / "x.db"), now=NOW)
        out = system_tiles.attach_tiles(_collect(snap), now=NOW)
        self.assertEqual(len([t for t in out["tiles"] if t["group"] == "routines"]), 5)
        orig_cache = system_status._CACHE
        try:
            with mock.patch.object(system_status, "collect_routines", return_value=[{"id": "x"}]) as cr, \
                    mock.patch.object(system_status, "collect_fleet", return_value=[]), \
                    mock.patch.object(system_status, "collect_pools", return_value=[]), \
                    mock.patch.object(system_status, "collect_incident_watch", return_value={"present": False}):
                fresh = system_status._collect_system_snapshot((None, False, system_status.QUOTA_DIR), force=True,
                                                               allow_bg_refresh=False)
        finally:
            system_status._CACHE = orig_cache
        cr.assert_called_once()
        self.assertEqual(fresh["routines"], [{"id": "x"}])
        self.assertIn("label", fresh["machine"])

    def test_routine_tiles_values_levels_details_more_and_action(self):
        base = {"owner": "product", "mode": "routine", "schedule": "0 0 * * *", "timezone": "America/Los_Angeles",
                "skill": "daily-architect-review", "enabled": True, "expires": None, "status": "scheduled",
                "next_run_at": _iso(NOW + 5700), "last_run_at": None}

        def tile(**over):
            return system_tiles.routine_tiles([{**base, "id": "midnight-architect", **over}], NOW)[0]

        t = tile()
        self.assertEqual((t["id"], t["group"], t["label"], t["value"], t["level"], t["detail"]),
                         ("routine-midnight-architect", "routines", "Midnight Architect", "00:00 PT", "ok", "Next in 1h 35m"))
        self.assertEqual(t["more"], ["Skill: daily-architect-review", "Schedule: 0 0 * * * (America/Los_Angeles)", "Status: scheduled"])
        self.assertEqual(t["action"], {"kind": "steer", "label": "Steer routine", "owner": "product",
                                       "prefill": "Routine midnight-architect (daily-architect-review): "})
        self.assertEqual(tile(schedule="0 8 * * *", timezone="America/New_York")["value"], "08:00 ET")
        self.assertEqual(tile(schedule="0 8 * * *", timezone="Asia/Kolkata")["value"], "08:00 IST")
        self.assertEqual(tile(schedule="*/30 * * * *")["value"], "Scheduled")
        self.assertEqual(tile(schedule="", timezone="")["value"], "Active")
        self.assertEqual(tile(next_run_at=_iso(NOW - 60))["detail"], "Active")
        self.assertEqual(tile(next_run_at=None)["detail"], "Active")
        off = tile(enabled=False, status="disabled")
        self.assertEqual((off["value"], off["level"], off["detail"]), ("Off", "unknown", "Disabled"))
        exp = tile(status="expired", expires="2026-01-01")
        self.assertEqual((exp["value"], exp["level"], exp["detail"]), ("Expired", "unknown", "Expired 2026-01-01"))
        self.assertIn("Expires: 2026-01-01", exp["more"])
        run = tile(status="running")
        self.assertEqual((run["value"], run["level"]), ("Running", "ok"))
        for st in ("error", "ambiguous", "timeout", "kill-failed", "mismatch"):
            care = tile(status=st)
            self.assertEqual((care["value"], care["level"], care["detail"]), ("Needs care", "warn", f"Last run: {st}"))
        watch = system_tiles.routine_tiles([{**base, "id": "oss-pulse", "mode": "watch", "skill": "", "owner": "ops"}], NOW)[0]
        self.assertEqual(watch["more"][0], "Mode: watch (0 tokens quiet)")
        self.assertEqual(watch["action"]["prefill"], "Routine oss-pulse (watch): ")
        on_demand = system_tiles.routine_tiles([
            {"id": "catch-up", "owner": "ops", "mode": "routine", "schedule": "", "timezone": "UTC",
             "skill": "catch-up", "enabled": True, "status": "on-demand", "trigger": "on-demand",
             "trigger_label": "Catch me up button"},
            {"id": "catch-up", "owner": "product", "mode": "routine", "schedule": "", "timezone": "UTC",
             "skill": "catch-up", "enabled": True, "status": "on-demand", "trigger": "on-demand",
             "trigger_label": "Catch me up button"},
        ], NOW)
        self.assertEqual([t["id"] for t in on_demand], ["routine-ops-catch-up", "routine-product-catch-up"])
        self.assertEqual((on_demand[0]["value"], on_demand[0]["level"], on_demand[0]["detail"]),
                         ("On demand", "ok", "Catch me up button"))
        self.assertIn("Trigger: Catch me up button", on_demand[0]["more"])
        self.assertIsNone(tile(owner="")["action"], "no valid owner → no action")
        self.assertEqual(system_tiles.routine_tiles(None, NOW), [])
        self.assertEqual(system_tiles.routine_tiles([None, {"id": ""}, {"id": 5}], NOW), [])


class RoutineConfigTests(unittest.TestCase):
    def _cfg(self, routines):
        raw = json.loads(json.dumps(steer_config.DEFAULT_STARTER_CONFIG))
        raw["runtime"]["routines"] = routines
        return steer_config.validate_config(raw)

    def test_runtime_routines_validation(self):
        self.assertEqual(steer_config.load_steer_config(use_starter_only=True)["runtime"]["routines"], [])
        ok = self._cfg([{"owner": " Ops ", "config": " ~/routines.toml ", "db": "~/state.db", "extra": 1}])
        self.assertEqual(ok["runtime"]["routines"], [{"owner": "ops", "config": "~/routines.toml", "db": "~/state.db"}])
        self.assertEqual(self._cfg(None)["runtime"]["routines"], [])
        for bad in ("x", [1], [{"owner": "bad owner!", "config": "a", "db": "b"}], [{"owner": "ops", "config": 5, "db": "b"}],
                    [{"owner": "ops", "config": "a", "db": ""}], [{"owner": "ops", "config": "a\n", "db": "b"}],
                    [{"owner": "ops", "config": "x" * 201, "db": "b"}],
                    [{"owner": "ops", "config": "a", "db": "b"}] * 21):
            with self.assertRaises(ValueError, msg=repr(bad)[:80]):
                self._cfg(bad)

    def test_routine_sources_never_reach_client_config(self):
        cfg = self._cfg([{"owner": "ops", "config": "/srv/private/routines.toml", "db": "/srv/private/state.db"}])
        blob = json.dumps(steer_config.client_config_payload(cfg))
        self.assertNotIn("routines", blob)
        self.assertNotIn("/srv/private", blob)


class ThinOrchestratorDescendantWorkingTests(unittest.TestCase):
    def test_idle_orchestrator_with_verified_working_child_stays_working(self):
        from unittest import mock

        ls_payload = json.dumps({
            "terminals": [
                {"address": "t20", "name": "ops-orchestrator", "state": "live", "status": {"state": "done"}},
                {"address": "t12a", "name": "worker-1", "parent": "t20", "state": "live", "status": {"state": "working"}},
                {"address": "t12b", "name": "worker-2", "parent": "t20", "state": "live", "status": {"state": "working"}},
            ]
        })

        def fake_fg(_hc_bin, addr, _name, _env, *, timeout=None, timed_out_ev=None):
            if addr == "t20":
                return ("done", "claude", {"address": "t20", "state": "live", "status_ms": 1796750000000, "labels": {}})
            if addr == "t12a":
                return ("working", "claude", {"address": "t12a", "state": "live", "parent": "t20", "status_ms": 1796750100000})
            if addr == "t12b":
                return ("working", "claude", {"address": "t12b", "state": "live", "parent": "t20", "status_ms": 1796750050000})
            return ("unknown", "", {})

        ls_ok = mock.Mock(returncode=0, stdout=ls_payload)
        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", return_value=ls_ok), \
             mock.patch.object(system_status, "_hc_get_foreground", side_effect=fake_fg):
            meta = system_status.collect_verified_waiting_meta([(system_status.LOCAL_OWNER, "ops-orchestrator")])

        entry = meta[(system_status.LOCAL_OWNER, "ops-orchestrator")]
        self.assertEqual(entry["agent_state"], "working")
        # Earliest verified working child timestamp wins (1796750050s)
        self.assertEqual(entry["working_since"], "2026-12-08T17:14:10Z")

    def test_idle_orchestrator_ignores_bare_shell_child(self):
        from unittest import mock

        ls_payload = json.dumps({
            "terminals": [
                {"address": "t20", "name": "ops-orchestrator", "state": "live", "status": {"state": "done"}},
                {"address": "t12a", "name": "shell-child", "parent": "t20", "state": "live", "status": {"state": "working"}},
            ]
        })

        def fake_fg(_hc_bin, addr, _name, _env, *, timeout=None, timed_out_ev=None):
            if addr == "t20":
                return ("done", "claude", {"address": "t20", "state": "live", "status_ms": 1796750000000, "labels": {}})
            return ("shell", "bash", {"address": "t12a", "state": "live", "parent": "t20"})

        ls_ok = mock.Mock(returncode=0, stdout=ls_payload)
        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", return_value=ls_ok), \
             mock.patch.object(system_status, "_hc_get_foreground", side_effect=fake_fg):
            meta = system_status.collect_verified_waiting_meta([(system_status.LOCAL_OWNER, "ops-orchestrator")])

        entry = meta[(system_status.LOCAL_OWNER, "ops-orchestrator")]
        self.assertEqual(entry["agent_state"], "done")
        self.assertIsNone(entry["working_since"])

    def test_reparented_missing_invalid_replaced_and_cyclic_children_rejected(self):
        from unittest import mock

        ls_payload = json.dumps({
            "terminals": [
                {"address": "t20", "name": "ops-orchestrator", "state": "live", "status": {"state": "done"}},
                {"address": "t12a", "name": "worker-reparented", "parent": "t20", "state": "live", "status": {"state": "working"}},
                {"address": "t12b", "name": "worker-missing-parent", "parent": "t20", "state": "live", "status": {"state": "working"}},
                {"address": "t12c", "name": "worker-bad-parent", "parent": "t20", "state": "live", "status": {"state": "working"}},
                {"address": "t12d", "name": "worker-replaced", "parent": "t20", "state": "live", "status": {"state": "working"}},
                {"address": "t12e", "name": "worker-cycle-1", "parent": "t20", "state": "live", "status": {"state": "done"}},
                {"address": "t12f", "name": "worker-cycle-2", "parent": "t12e", "state": "live", "status": {"state": "working"}},
            ]
        })

        def fake_fg(_hc_bin, addr, _name, _env, *, timeout=None, timed_out_ev=None):
            if addr == "t20":
                return ("done", "claude", {"address": "t20", "state": "live", "status_ms": 1796750000000, "labels": {}})
            if addr == "t12a":
                # Reparented to another root between hc ls and hc get
                return ("working", "claude", {"address": "t12a", "state": "live", "parent": "t99", "status_ms": 1796750010000})
            if addr == "t12b":
                # Missing parent field in live hc get detail
                return ("working", "claude", {"address": "t12b", "state": "live", "status_ms": 1796750020000})
            if addr == "t12c":
                # Invalid parent syntax
                return ("working", "claude", {"address": "t12c", "state": "live", "parent": "../t20", "status_ms": 1796750030000})
            if addr == "t12d":
                # Replaced terminal fails _hc_get_foreground address/name check -> unknown
                return ("unknown", "", {})
            if addr == "t12e":
                # Cycle: t12e points back to t12f instead of t20
                return ("done", "claude", {"address": "t12e", "state": "live", "parent": "t12f", "status_ms": 1796750040000})
            if addr == "t12f":
                return ("working", "claude", {"address": "t12f", "state": "live", "parent": "t12e", "status_ms": 1796750050000})
            return ("unknown", "", {})

        ls_ok = mock.Mock(returncode=0, stdout=ls_payload)
        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", return_value=ls_ok), \
             mock.patch.object(system_status, "_hc_get_foreground", side_effect=fake_fg):
            meta = system_status.collect_verified_waiting_meta([(system_status.LOCAL_OWNER, "ops-orchestrator")])

        entry = meta[(system_status.LOCAL_OWNER, "ops-orchestrator")]
        self.assertEqual(entry["agent_state"], "done")
        self.assertIsNone(entry["working_since"])

    def test_multi_hop_verified_parent_chain_passes_and_broken_mid_hop_fails(self):
        from unittest import mock

        ls_payload = json.dumps({
            "terminals": [
                {"address": "t20", "name": "ops-orchestrator", "state": "live", "status": {"state": "done"}},
                {"address": "t12m", "name": "ops-pm", "parent": "t20", "state": "live", "status": {"state": "done"}},
                {"address": "t12c", "name": "worker-1", "parent": "t12m", "state": "live", "status": {"state": "working"}},
            ]
        })
        ls_ok = mock.Mock(returncode=0, stdout=ls_payload)

        # 1. Valid multi-hop live chain (t20 -> t12m -> t12c) passes
        def valid_fg(_hc_bin, addr, _name, _env, *, timeout=None, timed_out_ev=None):
            if addr == "t20":
                return ("done", "claude", {"address": "t20", "state": "live", "status_ms": 1796750000000, "labels": {}})
            if addr == "t12m":
                return ("done", "claude", {"address": "t12m", "state": "live", "parent": "t20", "status_ms": 1796750010000})
            if addr == "t12c":
                return ("working", "claude", {"address": "t12c", "state": "live", "parent": "t12m", "status_ms": 1796750050000})
            return ("unknown", "", {})

        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", return_value=ls_ok), \
             mock.patch.object(system_status, "_hc_get_foreground", side_effect=valid_fg):
            meta = system_status.collect_verified_waiting_meta([(system_status.LOCAL_OWNER, "ops-orchestrator")])

        entry = meta[(system_status.LOCAL_OWNER, "ops-orchestrator")]
        self.assertEqual(entry["agent_state"], "working")
        self.assertEqual(entry["working_since"], "2026-12-08T17:14:10Z")

        # 2. Same multi-hop chain where intermediate hop t12m was reparented to t99 fails closed
        def reparented_mid_fg(_hc_bin, addr, _name, _env, *, timeout=None, timed_out_ev=None):
            if addr == "t20":
                return ("done", "claude", {"address": "t20", "state": "live", "status_ms": 1796750000000, "labels": {}})
            if addr == "t12m":
                return ("done", "claude", {"address": "t12m", "state": "live", "parent": "t99", "status_ms": 1796750010000})
            if addr == "t12c":
                return ("working", "claude", {"address": "t12c", "state": "live", "parent": "t12m", "status_ms": 1796750050000})
            return ("unknown", "", {})

        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", return_value=ls_ok), \
             mock.patch.object(system_status, "_hc_get_foreground", side_effect=reparented_mid_fg):
            meta2 = system_status.collect_verified_waiting_meta([(system_status.LOCAL_OWNER, "ops-orchestrator")])

        entry2 = meta2[(system_status.LOCAL_OWNER, "ops-orchestrator")]
        self.assertEqual(entry2["agent_state"], "done")
        self.assertIsNone(entry2["working_since"])

    def test_shared_probe_cache_never_reprobes_same_address_and_wait_is_bounded(self):
        import threading
        import time
        from unittest import mock

        ls_payload = json.dumps({
            "terminals": [
                {"address": "t20", "name": "ops-orchestrator", "state": "live", "status": {"state": "done"}},
                {"address": "t12m", "name": "ops-pm", "parent": "t20", "state": "live", "status": {"state": "done"}},
                {"address": "t12c", "name": "worker-1", "parent": "t12m", "state": "live", "status": {"state": "working"}},
            ]
        })
        ls_ok = mock.Mock(returncode=0, stdout=ls_payload)
        counts: dict[str, int] = {}
        count_lock = threading.Lock()

        def counting_fg(_hc_bin, addr, _name, _env, *, timeout=None, timed_out_ev=None):
            with count_lock:
                counts[addr] = counts.get(addr, 0) + 1
            time.sleep(0.02)
            if addr == "t20":
                return ("done", "claude", {"address": "t20", "state": "live", "status_ms": 1796750000000, "labels": {}})
            if addr == "t12m":
                return ("done", "claude", {"address": "t12m", "state": "live", "parent": "t20", "status_ms": 1796750010000})
            if addr == "t12c":
                return ("working", "claude", {"address": "t12c", "state": "live", "parent": "t12m", "status_ms": 1796750050000})
            return ("unknown", "", {})

        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", return_value=ls_ok), \
             mock.patch.object(system_status, "_hc_get_foreground", side_effect=counting_fg):
            meta = system_status.collect_verified_waiting_meta([
                (system_status.LOCAL_OWNER, "ops-orchestrator"),
                (system_status.LOCAL_OWNER, "ops-pm"),
            ])

        self.assertEqual(meta[(system_status.LOCAL_OWNER, "ops-orchestrator")]["agent_state"], "working")
        self.assertEqual(meta[(system_status.LOCAL_OWNER, "ops-pm")]["agent_state"], "working")
        self.assertEqual(counts, {"t20": 1, "t12m": 1, "t12c": 1}, f"each address must be probed once: {counts}")

        # Strict request-wide wall-clock deadline: 8 slow children cannot block serially for 8 * 0.6s
        many_terms = [{"address": "t20", "name": "ops-orchestrator", "state": "live", "status": {"state": "done"}}]
        for idx in range(8):
            many_terms.append({
                "address": f"t3{idx}", "name": f"slow-worker-{idx}", "parent": "t20",
                "state": "live", "status": {"state": "working"},
            })
        slow_ls = mock.Mock(returncode=0, stdout=json.dumps({"terminals": many_terms}))
        seen_timeouts: list[float] = []

        def slow_fg(_hc_bin, addr, _name, _env, *, timeout=None, timed_out_ev=None):
            if timeout is not None:
                seen_timeouts.append(timeout)
            if addr == "t20":
                return ("done", "claude", {"address": "t20", "state": "live", "status_ms": 1796750000000, "labels": {}})
            time.sleep(0.6)
            return ("working", "claude", {"address": addr, "state": "live", "parent": "t20", "status_ms": 1796750050000})

        t0 = time.monotonic()
        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status, "WAIT_META_BUDGET_SEC", 0.25), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", return_value=slow_ls), \
             mock.patch.object(system_status, "_hc_get_foreground", side_effect=slow_fg):
            system_status.collect_verified_waiting_meta([(system_status.LOCAL_OWNER, "ops-orchestrator")])
            elapsed = time.monotonic() - t0
            # Timed-out partial results must not poison the TTL cache
            self.assertIsNone(system_status._WAIT_META_CACHE["key"])
        self.assertLess(elapsed, 0.55, f"collect_verified_waiting_meta must obey WAIT_META_BUDGET_SEC (took {elapsed:.2f}s)")
        self.assertTrue(seen_timeouts and all(t <= 0.25 for t in seen_timeouts), f"bounded per-call timeouts expected: {seen_timeouts}")

    def test_discovery_and_probe_timeouts_never_cache_empty_snapshot(self):
        import subprocess
        from unittest import mock

        ls_payload = json.dumps({
            "terminals": [
                {"address": "t20", "name": "ops-orchestrator", "state": "live", "status": {"state": "working"}},
            ]
        })
        hc_get_working = json.dumps({
            "address": "t20",
            "name": "ops-orchestrator",
            "state": "live",
            "foreground": {"name": "claude", "argv": ["claude"]},
            "status": {"app": "claude", "state": "working"},
            "status_ms": 1796750050000,
            "labels": {},
        })
        local_key = [(system_status.LOCAL_OWNER, "ops-orchestrator")]

        # 1. Discovery (hc ls) TimeoutExpired -> empty result NOT cached -> immediate retry returns fresh working state
        ls_calls = {"n": 0}

        def subproc_ls_then_ok(cmd, **_kw):
            if cmd[1] == "ls":
                ls_calls["n"] += 1
                if ls_calls["n"] == 1:
                    raise subprocess.TimeoutExpired(cmd=cmd, timeout=2.0)
                return mock.Mock(returncode=0, stdout=ls_payload)
            return mock.Mock(returncode=0, stdout=hc_get_working)

        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", side_effect=subproc_ls_then_ok):
            first = system_status.collect_verified_waiting_meta(local_key)
            self.assertEqual(first, {})
            self.assertIsNone(system_status._WAIT_META_CACHE["key"], "hc ls timeout must not cache empty snapshot")
            second = system_status.collect_verified_waiting_meta(local_key)
            self.assertEqual(second[local_key[0]]["agent_state"], "working")
            self.assertEqual(second[local_key[0]]["working_since"], "2026-12-08T17:14:10Z")

        # 2. Foreground probe (hc get) TimeoutExpired -> empty result NOT cached -> immediate retry returns fresh working state
        get_calls = {"n": 0}

        def subproc_hc_get_timeout_then_ok(cmd, **_kw):
            if cmd[1] == "ls":
                return mock.Mock(returncode=0, stdout=ls_payload)
            get_calls["n"] += 1
            if get_calls["n"] == 1:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=2.0)
            return mock.Mock(returncode=0, stdout=hc_get_working)

        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", side_effect=subproc_hc_get_timeout_then_ok):
            first = system_status.collect_verified_waiting_meta(local_key)
            self.assertEqual(first, {})
            self.assertIsNone(system_status._WAIT_META_CACHE["key"], "hc get timeout must not cache empty snapshot")
            second = system_status.collect_verified_waiting_meta(local_key)
            self.assertEqual(second[local_key[0]]["agent_state"], "working")
            self.assertEqual(second[local_key[0]]["working_since"], "2026-12-08T17:14:10Z")

        # 3. Remote gate-prompt TimeoutExpired -> empty result NOT cached -> immediate retry returns fresh working state
        remote_key = [("product", "product-orchestrator")]
        gp_calls = {"n": 0}
        gp_working = json.dumps({
            "result": {"agent": {"agent_status": "working", "status_ms": 1796750050000, "labels": {}}}
        })

        def subproc_gp_timeout_then_ok(cmd, **_kw):
            gp_calls["n"] += 1
            if gp_calls["n"] == 1:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=3.0)
            return mock.Mock(returncode=0, stdout=gp_working)

        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
             mock.patch.object(system_status.subprocess, "run", side_effect=subproc_gp_timeout_then_ok):
            first = system_status.collect_verified_waiting_meta(remote_key)
            self.assertEqual(first, {})
            self.assertIsNone(system_status._WAIT_META_CACHE["key"], "gate-prompt timeout must not cache empty snapshot")
            second = system_status.collect_verified_waiting_meta(remote_key)
            self.assertEqual(second[remote_key[0]]["agent_state"], "working")
            self.assertEqual(second[remote_key[0]]["working_since"], "2026-12-08T17:14:10Z")


if __name__ == "__main__":
    unittest.main()
