"""Numeric probes, duty profiles, sustained-pressure delivery and built-in guard contracts."""
import copy
from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import desk_d
import host_pressure as hp
import steer_config
import steer_cli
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
            "laptop": {"ram_free_pct": 25, "swap_used_pct": 50, "load_per_core": .85},
            "workstation": {"ram_free_pct": 18, "swap_used_pct": 85, "memory_full_psi_pct": 10, "disk_used_pct": 90},
            "server": {"ram_free_pct": 12, "swap_used_pct": 90, "memory_full_psi_pct": 15, "disk_used_pct": 92},
        }
        for profile, thresholds in expected.items():
            self.assertEqual(hp.PROFILES[profile], thresholds)
            self.assertEqual(hp.breaches({key: value for key, value in thresholds.items()
                                          if key != "swap_used_pct"}, profile), [])
            for signal, limit in thresholds.items():
                if signal == "swap_used_pct":
                    continue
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

    def test_swap_needs_memory_stress_in_both_samples(self):
        calm = {"swap_used_pct": 99.3, "ram_free_pct": 35.5, "memory_full_psi_pct": 0.0,
                "load_per_core": .45, "disk_used_pct": 76.6}
        first, due = hp.advance({}, calm, "workstation", 1000)
        self.assertEqual(first["breached_signals"], [])
        self.assertFalse(due)
        self.assertFalse(hp.advance(first, calm, "workstation", 1060)[1])
        for stressed in ({**calm, "memory_full_psi_pct": 8.0},
                         {**calm, "ram_free_pct": 18.0, "memory_full_psi_pct": None}):
            first, due = hp.advance({}, stressed, "workstation", 1000)
            self.assertEqual(first["breached_signals"], ["swap_used_pct"])
            self.assertFalse(due)
            self.assertTrue(hp.advance(first, stressed, "workstation", 1060)[1])
            self.assertFalse(hp.advance(first, calm, "workstation", 1060)[1])
            del first["swap_requires_memory_stress"]
            self.assertFalse(hp.advance(first, stressed, "workstation", 1060)[1])

    def test_swap_companion_thresholds_are_inclusive(self):
        for profile, ram_limit in (("laptop", 25), ("workstation", 18), ("server", 12)):
            with self.subTest(profile=profile):
                swap_limit = hp.PROFILES[profile]["swap_used_pct"]
                self.assertEqual(hp.breaches({"swap_used_pct": swap_limit, "memory_full_psi_pct": 5}, profile),
                                 ["swap_used_pct"])
                self.assertEqual(hp.breaches({"swap_used_pct": swap_limit, "ram_free_pct": ram_limit}, profile),
                                 ["swap_used_pct"])
                self.assertEqual(hp.breaches({"swap_used_pct": swap_limit, "ram_free_pct": ram_limit + .01,
                                             "memory_full_psi_pct": 4.99}, profile), [])
                self.assertEqual(hp.breaches({"swap_used_pct": swap_limit - .01, "memory_full_psi_pct": 5}, profile), [])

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
                mock.patch.object(hp, "sample", return_value={"swap_used_pct": 99, "memory_full_psi_pct": 8}), \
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
                self.assertEqual(host["thresholds"]["ram_free_pct"], 12)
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
                    self.assertEqual(guard, {"configured": True, "heartbeat_age_seconds": 60, "last_outage": None, "phone_alerts_ok": None})
                    self.assertNotIn("secret", json.dumps(guard))
            finally:
                daemon.close()

    def test_alert_formats_thresholds_snapshot_and_bounded_process_names(self):
        result = {
            "profile": "workstation", "sustained_signals": ["memory_full_psi_pct", "ram_free_pct"],
            "metrics": {"ram_free_pct": 9.2, "memory_full_psi_pct": 24.1, "disk_used_pct": 76.6,
                        "swap_used_pct": 99.3, "load_per_core": .45},
            "top_processes": {
                "cpu": [{"pid": n, "cpu_pct": 21, "rss_bytes": 690 * 2**20} for n in (1234, 2, 3, 4)],
                "rss": [{"pid": n, "cpu_pct": 1, "rss_bytes": 730 * 2**20} for n in (1234, 5, 6, 7)],
            },
        }
        with tempfile.TemporaryDirectory() as td:
            proc = Path(td)
            for pid, name in ((1234, "/opt/bin/python3 --token secret-argument"), (2, "unsafe{name}"),
                              (3, "KEY=secret-value")):
                (proc / str(pid)).mkdir()
                (proc / str(pid) / "comm").write_text(name)
                (proc / str(pid) / "cmdline").write_text("private command arguments")
            context = hp.alert_details(result, proc)
            self.assertNotIn("PID", hp.alert_details(result, proc, processes=False))
        for line in ("## Details", "- RAM free: 9.2% (alerts below 18%).",
                     "- Memory stall (PSI): 24.1% (alerts above 10%).",
                     "## Computer now", "- Swap used: 99.3%", "- Disk used: 76.6%",
                     "- CPU load/core: 0.45", "- Profile: workstation", "## Top processes",
                     "- PID 1234 · python3 · 21% CPU · 690 MiB RAM", "- PID 2 · unknown"):
            self.assertIn(line, context)
        self.assertEqual(context.count("- PID "), 5)
        for unwanted in ("breached_signals", "{", "/opt", "--token", "secret", "private command", "PID 4 ", "PID 7 "):
            self.assertNotIn(unwanted, context)

    def test_cli_flags_update_one_living_alert_and_request_system_triage(self):
        owner = desk_d.LOCAL_OWNER
        config = {"local_owner": owner, "runtime": {"host_pressure_profile": "workstation"}}
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                mock.patch.object(steer_cli._steer_config, "get_config", return_value=config), \
                mock.patch.object(hp, "sample", return_value={"disk_used_pct": 92.3}), \
                mock.patch.object(hp, "process_counters", return_value={}), \
                mock.patch.object(steer_cli, "push_new_local_card") as push:
            path = Path(td) / "desk.db"
            for timestamp, flags, delivered in (
                (1000, ["--send"], False), (1060, ["--send"], True), (1120, ["--wake"], False),
                (2800, ["--wake"], False), (2860, ["--wake"], True),
            ):
                with mock.patch.object(hp.time, "time", return_value=timestamp), redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(steer_cli.main(["host-pressure", "--db", str(path), "--json", *flags],
                                                    override_user=steer_cli.OPERATOR_USERNAME), 0, out.getvalue())
                report = json.loads(out.getvalue())
                self.assertEqual(report["metrics"], {"disk_used_pct": 92.3})
                self.assertEqual(report["delivered"], delivered)
            with closing(desk_d.DeskDaemon(path)) as daemon:
                alerts = daemon.conn.execute("SELECT * FROM items WHERE alert_key='host-pressure'").fetchall()
                self.assertEqual(len(alerts), 1)
                self.assertEqual(alerts[0]["subject"], "Your computer is running out of storage")
                self.assertIn("System is looking into it and will ask before changing anything. Nothing for you to do.",
                              alerts[0]["body"])
                self.assertIn("- Disk used: 92.3% (alerts above 90%).", alerts[0]["context"])
                self.assertEqual(json.loads(alerts[0]["alert_meta_json"])["wake_status"], "queued")
                dumps = daemon.conn.execute("SELECT owner, body FROM items WHERE kind='dump'").fetchall()
                self.assertEqual([row["owner"] for row in dumps], [owner, owner])
                self.assertTrue(all("Ask for approval before changing workloads" in row["body"] for row in dumps))
                self.assertTrue(all("## Details" in row["body"] for row in dumps))
                self.assertEqual(daemon.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 2)
            push.assert_not_called()  # an agent has it, so nothing reaches the phone

    def test_unavailable_system_triage_still_sends_actionable_alert(self):
        owner = desk_d.LOCAL_OWNER
        result = {"profile": "workstation", "sampled_at": 1060, "sustained_signals": ["ram_free_pct"],
                  "metrics": {"ram_free_pct": 9}}
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                mock.patch.object(desk_d.DeskDaemon, "submit_pwa_dump", return_value={"status": "held"}), \
                mock.patch.object(steer_cli, "push_new_local_card") as push:
            path = Path(td) / "desk.db"
            hp.deliver(result, config={"local_owner": owner}, db_path=path)
            with closing(desk_d.DeskDaemon(path)) as daemon:
                row = daemon.conn.execute("SELECT * FROM items WHERE alert_key='host-pressure'").fetchone()
                self.assertIn("Please check what is running", row["body"])
                push.assert_called_once()
                self.assertEqual(json.loads(row["alert_meta_json"])["wake_status"], "action_needed")

    def test_the_operator_step_matches_the_cause(self):
        busy = "Please check what is running and close what you do not need."
        for signals, metrics, step in (
                (["disk_used_pct"], {"disk_used_pct": 95}, "Please delete or move files you do not need."),
                (["thermal_limit"], {}, "Please check that its fans and vents are clear."),
                (["ram_free_pct"], {"ram_free_pct": 9}, busy),
                (["disk_used_pct", "thermal_limit"], {"disk_used_pct": 95}, busy)):
            with self.subTest(signals=signals), tempfile.TemporaryDirectory() as td, \
                    mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                    mock.patch.object(desk_d.DeskDaemon, "submit_pwa_dump", return_value={"status": "held"}), \
                    mock.patch.object(steer_cli, "push_new_local_card"):
                path = Path(td) / "desk.db"
                hp.deliver({"profile": "workstation", "sampled_at": 1060, "sustained_signals": signals,
                            "metrics": metrics}, config={"local_owner": desk_d.LOCAL_OWNER}, db_path=path)
                with closing(desk_d.DeskDaemon(path)) as daemon:
                    body = daemon.conn.execute("SELECT body FROM items WHERE alert_key='host-pressure'").fetchone()[0]
                self.assertTrue(body.endswith(f"No agent could be asked to help. {step}"), body)

    def test_memory_goes_to_the_heaviest_team_and_reaches_the_phone_only_when_no_agent_took_it(self):
        import hc_transport
        config = {"local_owner": desk_d.LOCAL_OWNER, "runtime": {}}
        heavy = {"owner": "shop", "orchestrator": "shop-orchestrator", "memory_bytes": 9 * 2**30, "sessions": 25}
        result = {"profile": "workstation", "sampled_at": 1060, "sustained_signals": ["ram_free_pct"],
                  "metrics": {"ram_free_pct": 9}}
        transport = mock.Mock()
        transport.deliver.return_value = hc_transport.Delivery("delivered", "")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                mock.patch.dict(desk_d.WORKSPACE_LABELS, {"shop": "Shop"}), \
                mock.patch.object(desk_d.DeskDaemon, "submit_pwa_dump", return_value={"status": "held"}) as system, \
                mock.patch.object(steer_cli, "push_new_local_card") as push:
            path = Path(td) / "desk.db"

            def card():
                with closing(desk_d.DeskDaemon(path)) as daemon:
                    return daemon.conn.execute("SELECT * FROM items WHERE alert_key='host-pressure'").fetchone()

            self.assertEqual(hp.deliver(result, config=config, db_path=path, heavy=heavy, transport=transport), "shop")
            owner, agent, text = transport.deliver.call_args.args
            self.assertEqual((owner, agent), ("shop", "shop-orchestrator"))
            self.assertIn("steer sessions stale", text)
            self.assertIn("Never close a session that is still working", text)
            row = card()
            self.assertEqual(row["body"], "Agents may be slow until some of it is freed. Shop is using the most with 25 "
                                          "sessions open. It has been asked to close finished sessions. Nothing for you to do.")
            self.assertIn("9.0 GiB", row["context"])
            system.assert_not_called()
            push.assert_not_called()
            # The team cannot be reached and System is held: now the operator is needed, at the same severity.
            transport.deliver.return_value = hc_transport.Delivery("busy", "working")
            self.assertIsNone(hp.deliver(result, config=config, db_path=path, heavy=heavy, transport=transport))
            system.assert_called_once()
            push.assert_called_once()
            self.assertIn("Please check what is running", card()["body"])
            # A full disk is not one team's sessions: it goes to System even when a team is heavy.
            transport.deliver.reset_mock()
            hp.deliver({**result, "sustained_signals": ["disk_used_pct"], "metrics": {"disk_used_pct": 95}},
                       config=config, db_path=path, heavy=heavy, transport=transport)
            transport.deliver.assert_not_called()

    def test_heaviest_owner_reads_every_account_and_ignores_the_disk_cache(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            policy = root / "gate-policy.json"
            policy.write_text(json.dumps({"businesses": {"alpha": {"agent_uid": 2101}, "bravo": {"agent_uid": 2102}}}))
            for uid, anon, cache in ((2101, 2, 40), (2102, 6, 1)):
                (root / f"user-{uid}.slice").mkdir()
                (root / f"user-{uid}.slice/memory.stat").write_text(f"anon {anon * 2**30}\nfile {cache * 2**30}\n")
            cfg = {"local_owner": "ops", "runtime": {"gate_policy_path": str(policy)},
                   "workspaces": [{"id": "ops", "kind": "system", "orchestrator": "ops-orchestrator"},
                                  {"id": "alpha", "orchestrator": "alpha-orchestrator"},
                                  {"id": "bravo", "orchestrator": "bravo-orchestrator"}]}
            top = hp.heaviest_owner(cfg, cgroup_root=root, rows=[])
            self.assertEqual((top["owner"], top["orchestrator"], top["sessions"]), ("bravo", "bravo-orchestrator", None))
            local = [{"owner": "ops", "memory_bytes": 5 * 2**30}, {"owner": "ops", "memory_bytes": 4 * 2**30}]
            top = hp.heaviest_owner(cfg, cgroup_root=root, rows=local)
            self.assertEqual((top["owner"], top["sessions"], top["memory_bytes"]), ("ops", 2, 9 * 2**30))
            self.assertIsNone(hp.heaviest_owner(cfg, cgroup_root=root / "none", rows=[]))

    def test_the_card_clears_itself_once_the_strain_has_passed(self):
        samples = [{"disk_used_pct": 95}, {"disk_used_pct": 95}, {"disk_used_pct": 50}, {"disk_used_pct": 50}, {"disk_used_pct": 50}]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                mock.patch.object(hp, "sample", side_effect=samples), mock.patch.object(hp, "deliver", return_value=None), \
                mock.patch.object(hp, "process_counters", return_value={}), \
                mock.patch.object(steer_guards, "living_alert") as alert:
            cfg = {"runtime": {"host_pressure_profile": "server"}}
            for i in range(3):
                hp.run(cfg, db_path="unused", wake=True, now=1000 + 60 * i)
            alert.assert_not_called()  # one calm sample is not enough
            for i in range(3, 5):
                hp.run(cfg, db_path="unused", wake=True, now=1000 + 60 * i)
            alert.assert_called_once()
            self.assertEqual((alert.call_args.args[2], alert.call_args.args[4]), ("host-pressure", True))

    def test_missing_metric_samples_never_clear_an_open_alert(self):
        # Absent disk readings after a disk alert must keep the alert open.
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                mock.patch.object(hp, "sample", side_effect=[{"disk_used_pct": 95}, {"disk_used_pct": 95}, {}, {}, {"ram_free_pct": 60}]), \
                mock.patch.object(hp, "deliver", return_value=None), \
                mock.patch.object(hp, "process_counters", return_value={}), \
                mock.patch.object(steer_guards, "living_alert") as alert:
            cfg = {"runtime": {"host_pressure_profile": "server"}}
            for i in range(5):
                hp.run(cfg, db_path="unused", wake=True, now=1000 + 60 * i)
            alert.assert_not_called()

        # Confirmed RAM alert followed by healthy disk-only readings stays open, then resolves once RAM is observed calm twice.
        ram_samples = [
            {"ram_free_pct": 5, "disk_used_pct": 40},
            {"ram_free_pct": 5, "disk_used_pct": 40},
            {"disk_used_pct": 40},
            {"disk_used_pct": 40},
            {"ram_free_pct": 40},
            {"disk_used_pct": 40},  # missing RAM resets the clear streak
            {"ram_free_pct": 40},
            {"ram_free_pct": 40},
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                mock.patch.object(hp, "sample", side_effect=ram_samples), \
                mock.patch.object(hp, "deliver", return_value=None), \
                mock.patch.object(hp, "process_counters", return_value={}), \
                mock.patch.object(steer_guards, "living_alert") as alert:
            cfg = {"runtime": {"host_pressure_profile": "server"}}
            for i in range(7):
                hp.run(cfg, db_path="unused", wake=True, now=2000 + 60 * i)
            alert.assert_not_called()
            hp.run(cfg, db_path="unused", wake=True, now=2000 + 60 * 7)
            alert.assert_called_once()
            self.assertEqual((alert.call_args.args[2], alert.call_args.args[4]), ("host-pressure", True))

        # Composite swap alert triggered by PSI (95% swap, PSI 8) must NOT clear on high swap + calm RAM with PSI missing,
        # and resolves once PSI is observed calm twice (or swap itself drops below threshold).
        swap_psi_samples = [
            {"swap_used_pct": 95, "memory_full_psi_pct": 8, "ram_free_pct": 40},
            {"swap_used_pct": 95, "memory_full_psi_pct": 8, "ram_free_pct": 40},
            {"swap_used_pct": 95, "ram_free_pct": 40},  # PSI missing -> must stay open
            {"swap_used_pct": 95, "ram_free_pct": 40},  # PSI missing -> must stay open
            {"swap_used_pct": 95, "memory_full_psi_pct": 2, "ram_free_pct": 40},
            {"swap_used_pct": 95, "memory_full_psi_pct": 2, "ram_free_pct": 40},
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                mock.patch.object(hp, "sample", side_effect=swap_psi_samples), \
                mock.patch.object(hp, "deliver", return_value=None), \
                mock.patch.object(hp, "process_counters", return_value={}), \
                mock.patch.object(steer_guards, "living_alert") as alert:
            cfg = {"runtime": {"host_pressure_profile": "server"}}
            for i in range(5):
                hp.run(cfg, db_path="unused", wake=True, now=3000 + 60 * i)
            alert.assert_not_called()
            hp.run(cfg, db_path="unused", wake=True, now=3000 + 60 * 5)
            alert.assert_called_once()
            self.assertEqual((alert.call_args.args[2], alert.call_args.args[4]), ("host-pressure", True))

        # Swap alert triggered by low RAM on a host without PSI still resolves once RAM recovers, without needing PSI.
        swap_ram_samples = [
            {"swap_used_pct": 95, "ram_free_pct": 10},
            {"swap_used_pct": 95, "ram_free_pct": 10},
            {"swap_used_pct": 95},  # RAM missing -> must stay open
            {"swap_used_pct": 95},
            {"swap_used_pct": 95, "ram_free_pct": 40},
            {"swap_used_pct": 95, "ram_free_pct": 40},
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}), \
                mock.patch.object(hp, "sample", side_effect=swap_ram_samples), \
                mock.patch.object(hp, "deliver", return_value=None), \
                mock.patch.object(hp, "process_counters", return_value={}), \
                mock.patch.object(steer_guards, "living_alert") as alert:
            cfg = {"runtime": {"host_pressure_profile": "server"}}
            for i in range(5):
                hp.run(cfg, db_path="unused", wake=True, now=4000 + 60 * i)
            alert.assert_not_called()
            hp.run(cfg, db_path="unused", wake=True, now=4000 + 60 * 5)
            alert.assert_called_once()
            self.assertEqual((alert.call_args.args[2], alert.call_args.args[4]), ("host-pressure", True))

    def test_corrupt_sample_state_fails_quietly(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.json"
            for value in ({"sampled_at": "bad"}, {"sampled_at": float("nan")}, {"breached_signals": [{}]}, {"active_signals": [1]}, {"active_swap_triggers": ["bad"]}, {"clear_streak": -1}, {"processes": {"5": "bad"}}):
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
                self.assertEqual(update.call_args.kwargs["db_path"], path.resolve())

    def test_business_slice_sampling_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            policy = root / "gate-policy.json"
            policy.write_text(json.dumps({
                "defaults": {"orchestrator_name": "<biz>-orchestrator"},
                "businesses": {
                    "alpha": {"agent_uid": 2101},
                    "bravo": {"agent_uid": 2102},
                    "gamma": {"agent_uid": 2103},
                },
            }))
            cg = root / "cgroup"
            # alpha: 85% of 10 GiB
            (cg / "user-2101.slice").mkdir(parents=True)
            (cg / "user-2101.slice/memory.high").write_text(str(10 * 2**30))
            (cg / "user-2101.slice/memory.current").write_text(str(int(8.5 * 2**30)))
            # bravo: memory.high=max (must skip fail-closed)
            (cg / "user-2102.slice").mkdir(parents=True)
            (cg / "user-2102.slice/memory.high").write_text("max")
            (cg / "user-2102.slice/memory.current").write_text(str(5 * 2**30))
            # gamma: missing cgroup dir (must skip)
            cfg = {
                "local_owner": "ops",
                "system_owner": "ops",
                "runtime": {"single_user": False, "gate_policy_path": str(policy)},
                "workspaces": [
                    {"id": "ops", "kind": "system", "orchestrator": "ops-orchestrator"},
                    {"id": "alpha", "kind": "workspace", "orchestrator": "alpha-orchestrator"},
                    {"id": "bravo", "kind": "workspace"},
                    {"id": "gamma", "kind": "workspace"},
                ],
            }
            got = hp.sample_business_slices(cfg, cgroup_root=cg)
            self.assertEqual(list(got.keys()), ["alpha"])
            self.assertEqual(got["alpha"]["used_pct"], 85.0)
            self.assertEqual(got["alpha"]["orchestrator"], "alpha-orchestrator")
            # single_user must always skip
            cfg_single = copy.deepcopy(cfg)
            cfg_single["runtime"]["single_user"] = True
            self.assertEqual(hp.sample_business_slices(cfg_single, cgroup_root=cg), {})

    def _slice_fixture(self, root, current, high, stat=None):
        """One workspace account whose slice holds current of high bytes, with this memory.stat (None: no file)."""
        policy = root / "gate-policy.json"
        policy.write_text(json.dumps({"businesses": {"alpha": {"agent_uid": 2101}}}))
        sdir = root / "cgroup/user-2101.slice"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "memory.current").write_text(f"{current}\n")
        (sdir / "memory.high").write_text(f"{high}\n")
        (sdir / "memory.stat").unlink(missing_ok=True)
        if stat is not None:
            (sdir / "memory.stat").write_bytes(stat)
        return {"runtime": {"single_user": False, "gate_policy_path": str(policy), "host_pressure_profile": "workstation"},
                "workspaces": [{"id": "alpha", "kind": "workspace", "orchestrator": "alpha-orchestrator"}]}

    def _slice_warnings(self, cfg, root):
        """Owners warned after two samples in a row on an otherwise calm host."""
        import hc_transport
        calm_host = {"ram_free_pct": 40.0, "swap_used_pct": 10.0, "memory_full_psi_pct": 0.1,
                     "disk_used_pct": 50.0, "load_per_core": 0.5, "thermal_limit": False}
        sent = []

        def fake_deliver(_self, owner, _target_agent, prompt_text, **_kw):
            sent.append((owner, prompt_text))
            return hc_transport.Delivery("delivered", "")

        with tempfile.TemporaryDirectory() as state, mock.patch.dict(os.environ, {"STEER_STATE_DIR": state}), \
                mock.patch.object(hp, "sample", return_value=calm_host), \
                mock.patch.object(hc_transport.HCTransport, "deliver", fake_deliver):
            for now in (1000, 1060):
                hp.run(cfg, db_path=Path(state) / "desk.db", wake=True, now=now, cgroup_root=root / "cgroup")
        return sent

    def test_business_slice_cold_file_cache_is_not_pressure(self):
        gib = 2**30
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, cold = int(19.2 * gib), 11 * gib
            stat = f"anon {5 * gib}\nfile {13 * gib}\ninactive_file {cold}\nactive_file {2 * gib}\n".encode()
            cfg = self._slice_fixture(root, raw, 20 * gib, stat)
            got = hp.sample_business_slices(cfg, cgroup_root=root / "cgroup")["alpha"]
            self.assertEqual((got["raw_current_bytes"], got["inactive_file_bytes"], got["current_bytes"]),
                             (raw, cold, raw - cold))
            self.assertEqual(got["used_pct"], 41.0)
            self.assertEqual(self._slice_warnings(cfg, root), [])

    def test_business_slice_genuine_working_set_still_warns(self):
        gib = 2**30
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = self._slice_fixture(root, 18 * gib, 20 * gib, f"inactive_file {gib // 2}\n".encode())
            got = hp.sample_business_slices(cfg, cgroup_root=root / "cgroup")["alpha"]
            self.assertEqual(got["used_pct"], 87.5)
            sent = self._slice_warnings(cfg, root)
            self.assertEqual([owner for owner, _ in sent], ["alpha"])
            self.assertIn("17.5 GiB of 20.0 GiB", sent[0][1])

    def test_business_slice_unreadable_memory_stat_counts_everything(self):
        gib = 2**30
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for stat in (None, b"", b"anon 5\n", b"inactive_file\n", b"inactive_file -1\n", b"inactive_file 1.5\n",
                         b"inactive_file max\n", b"inactive_file 12 kB\n", b"total_inactive_file 12\n",
                         "inactive_file \u0661\u0662\n".encode(), b"inactive_file 12\n\xff\xfe\n",
                         b"inactive_file " + b"9" * 40 + b"\n"):
                with self.subTest(stat=stat):
                    cfg = self._slice_fixture(root, 18 * gib, 20 * gib, stat)
                    got = hp.sample_business_slices(cfg, cgroup_root=root / "cgroup")["alpha"]
                    self.assertEqual((got["current_bytes"], got["inactive_file_bytes"], got["used_pct"]), (18 * gib, 0, 90.0))
            # The two files are read a moment apart, so the cache can look larger than the total: never below zero.
            cfg = self._slice_fixture(root, 4 * gib, 20 * gib, f"inactive_file {5 * gib}\n".encode())
            got = hp.sample_business_slices(cfg, cgroup_root=root / "cgroup")["alpha"]
            self.assertEqual((got["current_bytes"], got["inactive_file_bytes"], got["used_pct"]), (0, 4 * gib, 0.0))

    def test_business_slice_warning_routes_to_business_orchestrator_not_operator(self):
        import hc_transport
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"STEER_STATE_DIR": td}):
            root = Path(td)
            db_path = root / "desk.db"
            policy = root / "gate-policy.json"
            policy.write_text(json.dumps({
                "defaults": {"orchestrator_name": "<biz>-orchestrator"},
                "businesses": {"alpha": {"agent_uid": 2101}, "bravo": {"agent_uid": 2102}},
            }))
            cg = root / "cgroup"
            for uid, cur_gib in ((2101, 8.4), (2102, 4.0)):
                d = cg / f"user-{uid}.slice"
                d.mkdir(parents=True)
                (d / "memory.high").write_text(str(10 * 2**30))
                (d / "memory.current").write_text(str(int(cur_gib * 2**30)))
            cfg = {
                "local_owner": "ops",
                "system_owner": "ops",
                "runtime": {"single_user": False, "gate_policy_path": str(policy), "host_pressure_profile": "workstation"},
                "workspaces": [
                    {"id": "ops", "kind": "system", "orchestrator": "ops-orchestrator"},
                    {"id": "alpha", "kind": "workspace", "orchestrator": "alpha-orchestrator"},
                    {"id": "bravo", "kind": "workspace", "orchestrator": "bravo-orchestrator"},
                ],
            }
            calm_host = {"ram_free_pct": 40.0, "swap_used_pct": 10.0, "memory_full_psi_pct": 0.1,
                         "disk_used_pct": 50.0, "load_per_core": 0.5, "thermal_limit": False}
            sent = []

            def fake_deliver(_self, owner, target_agent, prompt_text, **_kw):
                sent.append((owner, target_agent, prompt_text))
                return hc_transport.Delivery("delivered", "")

            with mock.patch.object(hp, "sample", return_value=calm_host), \
                    mock.patch.object(hp, "deliver") as host_deliver, \
                    mock.patch.object(hc_transport.HCTransport, "deliver", fake_deliver):
                # Sample 1: single breach must not warn yet
                r1 = hp.run(cfg, db_path=db_path, wake=True, now=1000, cgroup_root=cg)
                self.assertEqual(r1["slice_warnings_due"], [])
                self.assertEqual(sent, [])
                # Sample 2 (+60s): sustained >=70% warns ONLY alpha-orchestrator, never operator
                r2 = hp.run(cfg, db_path=db_path, wake=True, now=1060, cgroup_root=cg)
                self.assertEqual(r2["slice_warnings_due"], ["alpha"])
                self.assertEqual(r2["slice_warnings_delivered"], ["alpha"])
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0][0], "alpha")
                self.assertEqual(sent[0][1], "alpha-orchestrator")
                self.assertIn("84%", sent[0][2])
                host_deliver.assert_not_called()
                # Sample 3 (+120s): inside 30-min cooldown must not resend
                r3 = hp.run(cfg, db_path=db_path, wake=True, now=1120, cgroup_root=cg)
                self.assertEqual(r3["slice_warnings_due"], [])
                self.assertEqual(len(sent), 1)

    def test_business_slice_busy_retries_and_corrupt_slices_state_resets(self):
        import hc_transport
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.json"
            path.write_text(json.dumps({"sampled_at": 1000, "slices": {"alpha": {"breached": "yes"}}}))
            self.assertEqual(hp.read_state(path), {})

        slices = {"alpha": {"uid": 2101, "orchestrator": "alpha-orchestrator",
                            "current_bytes": 9 * 2**30, "high_bytes": 10 * 2**30, "used_pct": 90.0}}
        fake_busy = mock.Mock()
        fake_busy.deliver.return_value = hc_transport.Delivery("busy", "working")
        self.assertEqual(hp.deliver_slice_warnings(["alpha"], slices, config={}, transport=fake_busy), [])
        fake_unc = mock.Mock()
        fake_unc.deliver.return_value = hc_transport.Delivery("uncertain", "timeout")
        self.assertEqual(hp.deliver_slice_warnings(["alpha"], slices, config={}, transport=fake_unc), ["alpha"])
