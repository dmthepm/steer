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

    def test_delivery_queue_and_receipts_are_machine(self):
        with tempfile.TemporaryDirectory() as td:
            db = _queue_db(td, held=1, failed=1, push_uncertain=2, att_uncertain=1, att_failed=3)
            out = _collect(_snapshot(), db_path=db)
        self.assertEqual(_scoped(out), [
            ("2 held/failed deliveries", "warn", "machine"),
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
            ("host", "memory", "Memory", "11.4 / 32.0 GB", 35.6, "ok", "20.6 GB free"),
            ("host", "pressure", "Pressure", "0.0%", 0.0, "ok", "Healthy"),
            ("host", "swap", "Swap", "Cold", 1.2, "ok", "no pressure"),
            ("host", "cpu", "CPU", "Calm", 3.5, "ok", "3.5% of 12 cores"),
            ("host", "disk-root", "Disk /", "41%", 41.0, "ok", "295.0 GB free"),
            ("watchers", "incident-watch", "Incident Watch", "OK", None, "ok", "Healthy"),
            ("service", "deliveries", "Deliveries", "0 · 0 · 0", None, "ok", "sending · held · failed"),
            ("service", "push", "Push", "OK", None, "ok", "0 uncertain"),
            ("service", "attachments", "Attachments", "OK", None, "ok", "0 uncertain · 0 failed"),
        ])
        keys = {"id", "group", "source", "label", "value", "unit", "pct", "pace_pct", "level", "detail", "more",
                "reset_at", "provider", "stale", "age_sec"}
        for t in tiles:
            self.assertEqual(set(t), keys)
            self.assertEqual(t["source"], "local")
            self.assertIn(t["level"], system_tiles.TILE_LEVELS)
        self.assertFalse(any(t["group"] == "other" for t in tiles), "Other boxes stays empty until Glass-in")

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
        self.assertTrue(any("elapsed" in line for line in tiles[0]["more"]))
        custom_pace = system_tiles.pool_pace_pct(
            {"id": "custom", "provider": "anthropic", "window_sec": 18000,
             "window_end": dt.datetime.fromtimestamp(NOW + 9000, tz=dt.timezone.utc).isoformat()},
            NOW,
        )
        self.assertEqual(custom_pace, 50.0)

    def test_host_tiles_warn_and_crit(self):
        m = _machine(
            ram={"used_gb": 30.0, "total_gb": 32.0, "avail_gb": 2.0, "used_pct": 94.0},
            psi={"level": "crit", "some_avg60": 31.0},
            swap={"used_gb": 7.9, "total_gb": 8.0, "used_pct": 98.0, "cold": False},
            disks=[{"mount": "/scratch", "used_pct": 96.0, "free_gb": 4.0, "used_gb": 96.0, "total_gb": 100.0}],
        )
        tiles = {t["id"]: t for t in system_tiles.host_tiles(m)}
        self.assertEqual(tiles["memory"]["level"], "warn")
        self.assertEqual((tiles["pressure"]["level"], tiles["pressure"]["detail"]), ("crit", "High"))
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
        self.assertEqual((measured_zero["cpu"]["value"], measured_zero["cpu"]["level"], measured_zero["cpu"]["detail"]), ("Calm", "ok", "0% of 12 cores"))
        with_cores = {t["id"]: t for t in system_tiles.host_tiles(_machine(cores=12, load=[1.92, 1.5, 1.2]))}
        self.assertEqual((with_cores["cpu"]["value"], with_cores["cpu"]["level"], with_cores["cpu"]["detail"]), ("Calm", "ok", "16% of 12 cores"))
        heavy_cpu = {t["id"]: t for t in system_tiles.host_tiles(_machine(cores=4, load=[5.2, 4.0, 3.0]))}
        self.assertEqual((heavy_cpu["cpu"]["value"], heavy_cpu["cpu"]["level"]), ("Heavy", "crit"))
        orig_read = system_status.Path.read_text

        def fail_loadavg(path_self, *args, **kwargs):
            if str(path_self) == "/proc/loadavg":
                raise OSError("unreadable")
            return orig_read(path_self, *args, **kwargs)

        with mock.patch.object(system_status.Path, "read_text", fail_loadavg):
            snap = system_status.collect_machine()
        self.assertIsNone(snap["load"])
        snap_cpu = {t["id"]: t for t in system_tiles.host_tiles(snap)}["cpu"]
        self.assertEqual((snap_cpu["value"], snap_cpu["level"]), ("Unavailable", "unknown"))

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
        self.assertEqual((tiles["push"]["value"], tiles["push"]["level"]), ("1 uncertain", "warn"))
        self.assertEqual((tiles["attachments"]["value"], tiles["attachments"]["level"]), ("1 need care", "warn"))
        # Regression (t8): failed-only push (push_failed > 0, push_uncertain == 0) must warn, never green OK
        fail_only = {t["id"]: t for t in system_tiles.service_tiles({"push_uncertain": 0, "push_failed": 2})}
        self.assertEqual((fail_only["push"]["value"], fail_only["push"]["level"], fail_only["push"]["detail"]),
                         ("2 failed", "warn", "2 failed"))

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

    def test_attach_tiles_is_additive(self):
        snap = _collect(_snapshot())
        out = system_tiles.attach_tiles(snap, now=NOW)
        for key in snap:
            self.assertEqual(out[key], snap[key])
        self.assertNotIn("tiles", snap)
        self.assertEqual([g["id"] for g in out["tile_groups"]], ["capacity", "host", "watchers", "service", "other"])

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


if __name__ == "__main__":
    unittest.main()
