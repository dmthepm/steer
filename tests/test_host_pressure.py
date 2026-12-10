"""Numeric probes, duty profiles, sustained-pressure delivery and built-in guard contracts."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import desk_d
import host_pressure as hp
import steer_config
import steer_guards
import steer_presets
import system_status


class PressureTests(unittest.TestCase):
    def test_hardware_detection(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(hp.detect_profile(root), "workstation")
            chassis = root / "class/dmi/id/chassis_type"
            chassis.parent.mkdir(parents=True)
            for value, expected in (("3", "workstation"), ("35", "workstation"), ("23", "server"), ("17", "server"), ("9", "laptop")):
                chassis.write_text(value)
                self.assertEqual(hp.detect_profile(root), expected)
            battery = root / "class/power_supply/BAT0/type"
            battery.parent.mkdir(parents=True)
            battery.write_text("Battery")
            chassis.write_text("23")
            self.assertEqual(hp.detect_profile(root), "laptop")

    def test_profiles_and_strict_thresholds(self):
        expected = {
            "laptop": {"ram_free_pct": 20, "swap_used_pct": 50, "load_per_core": .85},
            "workstation": {"ram_free_pct": 12, "swap_used_pct": 85, "memory_full_psi_pct": 20, "disk_used_pct": 90},
            "server": {"ram_free_pct": 8, "swap_used_pct": 90, "memory_full_psi_pct": 30, "disk_used_pct": 92},
        }
        for profile, thresholds in expected.items():
            self.assertEqual(hp.PROFILES[profile], thresholds)
            self.assertEqual(hp.breaches(thresholds, profile), [])
            for signal, limit in thresholds.items():
                value = limit - .01 if signal == "ram_free_pct" else limit + .01
                self.assertEqual(hp.breaches({signal: value}, profile), [signal])
            self.assertEqual(hp.breaches({"thermal_limit": True}, profile), ["thermal_limit"])
        for profile in ("workstation", "server"):
            self.assertEqual(hp.breaches({"load_per_core": 100}, profile), [])
        cfg = copy.deepcopy(steer_config.DEFAULT_STARTER_CONFIG)
        for value in ("auto", "laptop", "workstation", "server"):
            cfg["runtime"]["host_pressure_profile"] = value
            self.assertEqual(steer_config.validate_config(cfg)["runtime"]["host_pressure_profile"], value)
        for value in (None, [], "desktop"):
            cfg["runtime"]["host_pressure_profile"] = value
            with self.assertRaises(ValueError):
                steer_config.validate_config(cfg)

    def test_consecutive_samples_cooldown_and_reset(self):
        bad = {"memory_full_psi_pct": 21}
        first, due = hp.advance({}, bad, "workstation", 1000)
        self.assertFalse(due)
        self.assertFalse(hp.advance(first, bad, "workstation", 1005)[1])
        self.assertFalse(hp.advance(first, {}, "workstation", 1060)[1])
        second, due = hp.advance(first, bad, "workstation", 1060)
        self.assertTrue(due)
        second["last_sent_at"] = 1060
        for now in range(1120, 2860, 60):
            second, due = hp.advance(second, bad, "workstation", now)
            self.assertFalse(due)
        self.assertTrue(hp.advance(second, bad, "workstation", 2860)[1])
        self.assertFalse(hp.advance(first, bad, "server", 1060)[1])
        self.assertFalse(hp.advance(first, bad, "workstation", 2000)[1])
        self.assertFalse(hp.advance(first, {"swap_used_pct": 99}, "workstation", 1060)[1])

    def test_probe_and_process_sanitization(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "meminfo").write_text("MemTotal: 1000 kB\nMemAvailable: 100 kB\nSwapTotal: 100 kB\nSwapFree: 10 kB\n")
            (root / "pressure").mkdir()
            (root / "pressure/memory").write_text("some avg10=90\nfull avg10=21.00 avg60=10 total=123\n")
            proc = root / "42"
            proc.mkdir()
            fields = ["0"] * 22
            fields[11], fields[12], fields[19], fields[21] = "100", "50", "5", "20"
            (proc / "stat").write_text("42 (untrusted ) process) " + " ".join(fields))
            (proc / "cmdline").write_text("SECRET=never-output --token hidden")
            values = hp.process_counters(root)
            self.assertEqual(values["42"]["ticks"], 150)
            summary = hp.top_processes(values, {"42": {**values["42"], "ticks": 50}}, 60)
            self.assertEqual(summary["rss"][0]["pid"], 42)
            self.assertEqual(set(summary["cpu"][0]), {"pid", "rss_bytes", "cpu_pct"})
            self.assertNotIn("SECRET", json.dumps(summary))
            metrics = hp.sample(root, root)
            self.assertEqual(metrics["ram_free_pct"], 10)
            self.assertEqual(metrics["swap_used_pct"], 90)
            self.assertEqual(metrics["memory_full_psi_pct"], 21)
            self.assertEqual(hp.sample(root / "missing", root).get("ram_free_pct"), None)
            thermal = root / "class/thermal/thermal_zone0"
            thermal.mkdir(parents=True)
            (thermal / "temp").write_text("90000")
            (thermal / "trip_point_0_type").write_text("passive")
            (thermal / "trip_point_0_temp").write_text("85000")
            self.assertTrue(hp.sample(root, root)["thermal_limit"])

    def test_persisted_delivery_and_cooldown(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                mock.patch.object(hp, "sample", return_value={"swap_used_pct": 99}), \
                mock.patch.object(hp, "process_counters", return_value={}), mock.patch.object(hp, "deliver") as deliver:
            cfg = {"runtime": {"host_pressure_profile": "server"}}
            self.assertFalse(hp.run(cfg, db_path="unused", wake=True, now=1000)["delivered"])
            self.assertFalse(hp.run(cfg, db_path="unused", wake=True, now=1005)["delivered"])
            self.assertTrue(hp.run(cfg, db_path="unused", wake=True, now=1060)["delivered"])
            self.assertFalse(hp.run(cfg, db_path="unused", wake=True, now=1120)["delivered"])
            deliver.assert_called_once()
            path = Path(td) / "host-pressure.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertLess(path.stat().st_size, 2048)

    def test_guard_toggle_inspector_and_watchdog_disclosure(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}):
            daemon = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                self.assertFalse(daemon.get_routine_presets()["host-pressure"]["enabled"])
                daemon.set_routine_preset("host-pressure", {"enabled": True})
                cfg = {"runtime": {"host_pressure_profile": "server"}}
                rows = steer_presets.build_preset_views(daemon.conn, config=cfg)
                host = next(r for r in rows if r["id"] == "host-pressure")
                self.assertTrue(host["enabled"])
                self.assertEqual(host["thresholds"]["ram_free_pct"], 8)
                detail = system_status.routine_detail("steer", "host-pressure", routines=rows)
                self.assertEqual(detail["kind"], "watch")
                self.assertEqual(detail["skill_status"], "none")
                with mock.patch.object(hp, "run") as run:
                    steer_guards.tick(Path(td) / "desk.db", cfg)
                    run.assert_called_once()
                    self.assertTrue(run.call_args.kwargs["wake"])
                daemon.set_routine_preset("host-pressure", {"enabled": False})
                with mock.patch.object(hp, "run") as run:
                    steer_guards.tick(Path(td) / "desk.db", cfg)
                    run.assert_not_called()
                for patch in ({"slot": "sun_1800"}, {"enabled": "true"}):
                    with self.assertRaises(ValueError):
                        steer_presets.validate_preset_patch("host-pressure", patch)
                with self.assertRaises(ValueError):
                    steer_presets.validate_preset_patch("off-host-watchdog", {"enabled": True})
                with mock.patch("watchdog_heartbeat.load_config", return_value={"url": "https://secret.invalid"}):
                    (Path(td) / "watchdog-heartbeat.json").write_text(json.dumps({"last_ok_at": 1000, "boot_id": "private"}))
                    guard = steer_guards.watchdog_view(1060)
                    self.assertEqual(guard, {"configured": True, "heartbeat_age_seconds": 60})
                    self.assertNotIn("secret", json.dumps(guard))
            finally:
                daemon.close()

    def test_delivery_uses_one_alert_topic_or_explicit_system_route(self):
        import steer_cli
        import steer_setup
        result = {"profile": "workstation", "sampled_at": 1060, "sustained_signals": ["ram_free_pct"]}
        cfg = {"local_owner": steer_cli.LOCAL_OWNER, "system_owner": steer_cli.LOCAL_OWNER}
        with mock.patch.object(steer_setup, "run_alert", return_value={}) as alert:
            hp.deliver(result, config=cfg, db_path="unused", send=True)
            args = alert.call_args.args[0]
            self.assertEqual(args.key, "host-pressure")
            self.assertTrue(args.send)
        with mock.patch.object(desk_d, "DeskDaemon") as factory:
            factory.return_value.submit_pwa_dump.return_value = {"status": "routed"}
            hp.deliver(result, config=cfg, db_path="unused", wake=True)
            call = factory.return_value.submit_pwa_dump.call_args.kwargs
            self.assertTrue(call["text"].startswith(steer_cli.LOCAL_OWNER + ":"))
            self.assertEqual(call["owner"], steer_cli.LOCAL_OWNER)
            self.assertEqual(call["idempotency_key"], "host-pressure-0")

    def test_corrupt_sample_state_fails_quietly(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.json"
            for value in ({"sampled_at": "bad"}, {"sampled_at": float("nan")}, {"breached_signals": [{}]}, {"processes": {"5": "bad"}}):
                path.write_text(json.dumps(value))
                self.assertEqual(hp.read_state(path), {})

    def test_release_timer_runs_once_per_day_and_uses_server_database(self):
        import steer_cli
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}):
            path = Path(td) / "desk.db"
            daemon = desk_d.DeskDaemon(path)
            daemon.set_routine_preset("release-updates", {"enabled": True})
            daemon.close()
            with mock.patch.object(steer_cli, "handle_update_check", return_value={"ok": True}) as update:
                steer_guards.tick(path, {}, now=36000)
                steer_guards.tick(path, {}, now=36060)
                update.assert_called_once()
                self.assertEqual(update.call_args.kwargs["db_path"], path)
