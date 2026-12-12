"""Schedule, quiet gates, deterministic guards and verified local Playbook delivery."""
import datetime as dt
import json
import io
from contextlib import closing, redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import desk_d
import host_pressure
import preset_runner as runner
import steer_cli
import steer_presets

SUNDAY = dt.datetime(2026, 12, 6, 18, 0, tzinfo=dt.timezone.utc).timestamp()
CONFIG = {"local_owner": "ops", "workspaces": [{"id": "ops", "orchestrator": "ops-orchestrator"}]}


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name).resolve() / "desk.db"
        self.daemon = desk_d.DeskDaemon(self.path)
        self.addCleanup(self.daemon.close)
        for pid in steer_presets.PRESET_IDS:
            if not steer_presets.SPECS_BY_ID[pid].get("read_only"):
                self.daemon.set_routine_preset(pid, {"enabled": False})
        self.zone = mock.patch.object(steer_presets, "preset_timezone", return_value="UTC")
        self.zone.start()
        self.addCleanup(self.zone.stop)

    def enable(self, pid, slot="sun_1800"):
        patch = {"enabled": True}
        if pid not in ("host-pressure", "release-updates"):
            patch["slot"] = slot
        self.daemon.set_routine_preset(pid, patch)

    def tick(self, **kwargs):
        return runner.tick(self.path, CONFIG, now=kwargs.pop("now", SUNDAY), **kwargs)

    def test_disabled_and_not_due_do_no_work(self):
        with mock.patch.object(runner, "preflight") as probe, mock.patch.object(runner, "wake") as wake:
            self.assertEqual(self.tick()["runs"], [])
            self.enable("evenings-back")
            self.assertEqual(self.tick(now=SUNDAY - 60)["runs"], [])
            self.assertEqual(self.tick(now=SUNDAY + 86400)["runs"], [])
            probe.assert_not_called()
            wake.assert_not_called()

    def test_zero_token_quiet_preflight_claims_once_and_updates_live_view(self):
        self.enable("evenings-back")
        with mock.patch.object(runner, "wake") as wake:
            result = self.tick()
            self.assertEqual(result["runs"][0]["status"], "quiet")
            self.assertEqual(self.tick()["runs"], [])
            wake.assert_not_called()
        view = next(v for v in steer_presets.build_preset_views(self.daemon.conn, now_ts=SUNDAY) if v["id"] == "evenings-back")
        self.assertEqual(view["last_run_at"], "2026-12-06T18:00:00Z")
        self.assertEqual(view["last_result"], "quiet")

    def test_actionable_preflight_wakes_once_and_next_week_can_run(self):
        self.enable("evenings-back")
        with mock.patch.object(desk_d, "evening_push_stats", return_value={"evening_pushes": 2}), mock.patch.object(runner, "wake", return_value="woken") as wake:
            self.assertEqual(self.tick()["runs"][0]["status"], "woken")
            self.tick(now=SUNDAY + 60)
            self.assertEqual(wake.call_count, 1)
            self.tick(now=SUNDAY + 7 * 86400)
            self.assertEqual(wake.call_count, 2)

    def test_stale_and_balance_preflights(self):
        for pid, func, quiet, items in (
            ("stale-queue-sweep", "stale_queue_stats", {"stale_count": 0}, {"stale_count": 2}),
            ("balance-deck-curate", "balance_deck_stats", {"needs_curate": False}, {"needs_curate": True}),
        ):
            with mock.patch.object(desk_d, func, return_value=quiet):
                self.assertEqual(runner.preflight(pid, self.daemon.conn, self.path, SUNDAY), 10)
            with mock.patch.object(desk_d, func, return_value=items):
                self.assertEqual(runner.preflight(pid, self.daemon.conn, self.path, SUNDAY), 0)

    def test_reading_preflight_quiet_and_actionable(self):
        import reading_mix_fetch
        self.enable("curate-reading-mix")
        with mock.patch.object(reading_mix_fetch, "preflight_status", return_value=(10, {})), mock.patch.object(runner, "wake") as wake:
            self.assertEqual(self.tick()["runs"][0]["status"], "quiet")
            wake.assert_not_called()
        with mock.patch.object(reading_mix_fetch, "preflight_status", return_value=(0, {})), mock.patch.object(runner, "wake", return_value="woken") as wake:
            self.assertEqual(self.tick(now=SUNDAY + 7 * 86400)["runs"][0]["status"], "woken")
            wake.assert_called_once()

    def test_failed_or_uncertain_wake_never_repeats_within_slot(self):
        self.enable("evenings-back")
        with mock.patch.object(runner, "preflight", return_value=0), mock.patch.object(runner, "wake", return_value="uncertain") as wake:
            self.assertFalse(self.tick()["ok"])
            self.tick(now=SUNDAY + 60)
            wake.assert_called_once()

    def test_failed_preflight_never_wakes(self):
        self.enable("evenings-back")
        with mock.patch.object(runner, "preflight", return_value=1), mock.patch.object(runner, "wake") as wake:
            self.assertEqual(self.tick()["runs"][0]["status"], "error")
            wake.assert_not_called()

    def test_dry_run_probes_without_claim_or_wake(self):
        self.enable("evenings-back")
        with mock.patch.object(runner, "preflight", return_value=0), mock.patch.object(runner, "wake", return_value="woken") as wake:
            self.assertEqual(self.tick(dry_run=True)["runs"][0]["status"], "actionable")
            self.assertEqual(runner.read_runs(self.daemon.conn), {})
            wake.assert_not_called()
            self.tick()
            wake.assert_called_once()

    def test_only_and_deterministic_guards(self):
        self.enable("host-pressure")
        self.enable("release-updates")
        with mock.patch.object(host_pressure, "run") as host, mock.patch.object(steer_cli, "handle_update_check") as update:
            result = self.tick(only="host-pressure")
            self.assertEqual([r["id"] for r in result["runs"]], ["host-pressure"])
            host.assert_called_once_with(CONFIG, db_path=self.path, wake=True, now=SUNDAY)
            update.assert_not_called()
            self.tick()
            update.assert_called_once()
            self.assertTrue(update.call_args.args[0].send)
            self.assertEqual(update.call_args.kwargs["db_path"], self.path)
            self.tick(now=SUNDAY + 60)
            self.assertEqual(host.call_count, 2)
            self.assertEqual(update.call_count, 1)

    def test_guard_dry_run_has_no_probes_or_state(self):
        self.enable("host-pressure")
        self.enable("release-updates")
        with mock.patch.object(host_pressure, "run") as host, mock.patch.object(steer_cli, "handle_update_check") as update:
            self.assertEqual(len(self.tick(dry_run=True)["runs"]), 2)
            host.assert_not_called()
            update.assert_not_called()
            self.assertEqual(runner.read_runs(self.daemon.conn), {})

    def test_release_schedule_is_utc_and_readonly_watchdog_never_executes(self):
        self.enable("release-updates")
        with mock.patch.object(steer_cli, "handle_update_check") as update:
            self.assertEqual(self.tick(now=SUNDAY - 10 * 3600)["runs"], [])
            self.tick(now=SUNDAY - 9 * 3600)
            update.assert_called_once()
        self.assertEqual(self.tick(only="off-host-watchdog")["runs"], [])

    def test_weekly_slot_obeys_timezone(self):
        self.enable("evenings-back")
        with mock.patch.object(steer_presets, "preset_timezone", return_value="America/New_York"), mock.patch.object(runner, "preflight", return_value=10):
            self.assertEqual(self.tick()["runs"], [])
            self.assertEqual(self.tick(now=SUNDAY + 5 * 3600)["runs"][0]["status"], "quiet")

    def test_local_wake_uses_verified_transport_and_bounded_approval_prompt(self):
        with mock.patch.object(desk_d, "HCTransport") as transport:
            transport.return_value.deliver.return_value = ("delivered", "")
            status = runner.wake(steer_presets.SPECS_BY_ID["evenings-back"], CONFIG)
            self.assertEqual(status, "woken")
            transport.assert_called_once_with(single_user=True, verify_local_proc=True)
            owner, target, prompt = transport.return_value.deliver.call_args.args
            self.assertEqual((owner, target), ("ops", "ops-orchestrator"))
            self.assertIn("at most one approval card", prompt)
            self.assertIn("before operator approval", prompt)

    def test_actual_transport_rejects_dead_terminal_without_send(self):
        with mock.patch.object(desk_d.HCTransport, "_lookup_local_term", return_value=({"name": "ops-orchestrator", "state": "dead"}, ("ok", ""))), mock.patch.object(desk_d.HCTransport, "_hc_connect_send") as send:
            self.assertEqual(runner.wake(steer_presets.SPECS_BY_ID["evenings-back"], CONFIG), "error")
            send.assert_not_called()

    def test_corrupt_run_state_fails_closed(self):
        self.enable("evenings-back")
        self.daemon.conn.execute("INSERT INTO meta(key,value) VALUES (?,?)", (runner.RUNS_KEY, "[]"))
        self.daemon.conn.commit()
        with mock.patch.object(runner, "wake") as wake, self.assertRaises(ValueError):
            self.tick()
        wake.assert_not_called()

    def test_overlapping_tick_sees_claim_before_wake(self):
        self.enable("evenings-back")
        def overlapping_wake(spec, config):
            self.assertEqual(self.tick()["runs"], [])
            return "woken"
        with mock.patch.object(runner, "preflight", return_value=0), mock.patch.object(runner, "wake", side_effect=overlapping_wake) as wake:
            self.assertEqual(self.tick()["runs"][0]["status"], "woken")
            wake.assert_called_once()

    def test_older_slot_rejected_and_late_completion_cannot_erase_newer_claim(self):
        self.enable("host-pressure")
        t1 = SUNDAY
        t2 = SUNDAY + 60  # next minute slot for host-pressure
        t0 = SUNDAY - 60  # earlier minute slot

        def supersede_during_execute(spec, conn, db_path, config, now, dry_run):
            # While t1 is executing, t2 claims and completes the newer slot.
            if now == t1:
                with mock.patch.object(runner, "execute", return_value="checked"):
                    res2 = runner.tick(self.path, CONFIG, now=t2, only="host-pressure")
                    self.assertEqual(len(res2["runs"]), 1)
                return "error"
            return "checked"

        with mock.patch.object(runner, "execute", side_effect=supersede_during_execute):
            runner.tick(self.path, CONFIG, now=t1, only="host-pressure")

        # Newer t2 claim must NOT be erased by t1's late completion.
        with closing(runner.sqlite3.connect(self.path)) as conn:
            recorded = runner.read_runs(conn)["host-pressure"]
        self.assertEqual(recorded["slot"], runner.due_slot(runner.presets.SPECS_BY_ID["host-pressure"], {"enabled": True}, "UTC", t2))
        self.assertEqual(recorded["status"], "checked")

        # An older slot (t0 < t2) must be rejected at claim time.
        with mock.patch.object(runner, "execute") as ex:
            res_old = runner.tick(self.path, CONFIG, now=t0, only="host-pressure")
            self.assertEqual(res_old["runs"], [])
            ex.assert_not_called()

    def test_cli_quiet_output_and_failed_wake_exit_status(self):
        self.enable("host-pressure")
        with mock.patch.object(steer_cli._steer_config, "get_config", return_value=CONFIG), mock.patch.object(host_pressure, "run"), redirect_stdout(io.StringIO()) as out:
            result = steer_cli.main(["presets", "tick", "--only", "evenings-back"],
                                    override_user=steer_cli.OPERATOR_USERNAME, db_path=self.path)
            self.assertEqual(result, 0)
            self.assertEqual(out.getvalue(), "")
        self.enable("evenings-back", slot="sun_1800")
        with mock.patch.object(steer_cli._steer_config, "get_config", return_value=CONFIG), mock.patch.object(runner.time, "time", return_value=SUNDAY), mock.patch.object(runner, "preflight", return_value=0), mock.patch.object(runner, "wake", return_value="uncertain"), redirect_stdout(io.StringIO()) as out:
            result = steer_cli.main(["presets", "tick", "--only", "evenings-back", "--json"],
                                    override_user=steer_cli.OPERATOR_USERNAME, db_path=self.path)
            self.assertEqual(result, 1)
            self.assertEqual(json.loads(out.getvalue())["runs"][0]["status"], "ambiguous")
            self.assertEqual(json.loads(out.getvalue())["runs"][0]["last_result"], "uncertain")

    def test_unknown_preset_refused_before_db_open(self):
        with self.assertRaises(ValueError):
            runner.tick(Path(self.tmp.name) / "missing.db", CONFIG, only="unknown")

    def test_cli_flags_parse(self):
        args = steer_cli.build_parser().parse_args(["presets", "tick", "--dry-run", "--json", "--only", "evenings-back"])
        self.assertTrue(args.dry_run)
        self.assertEqual(args.only, "evenings-back")
        args = steer_cli.build_parser().parse_args(["quota", "--write", "--json", "--claude-statusline-stdin"])
        self.assertTrue(args.claude_statusline_stdin)


if __name__ == "__main__":
    unittest.main()
