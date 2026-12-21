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
        # The drain re-checks a wake's assignment against the Steer config it would be queued under.
        self.config = mock.patch.object(desk_d.DeskDaemon, "scheduled_wake_config_fn", staticmethod(lambda: CONFIG))
        self.config.start()
        self.addCleanup(self.config.stop)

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
            ("stale-queue-sweep", "stale_queue_stats", {"stale_count": 1, "actionable_count": 0, "parked_count": 1},
             {"stale_count": 2, "actionable_count": 1, "parked_count": 1}),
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

    def test_local_wake_queues_bounded_approval_prompt_without_sending(self):
        request = runner.wake(steer_presets.SPECS_BY_ID["evenings-back"], CONFIG)
        self.assertEqual((request["owner"], request["target"]), ("ops", "ops-orchestrator"))
        self.assertIn("at most one approval card", request["prompt"])
        self.assertIn("before operator approval", request["prompt"])
        self.enable("evenings-back")
        with mock.patch.object(runner, "preflight", return_value=0), \
                mock.patch.object(desk_d.HCTransport, "deliver") as deliver:
            run = self.tick()["runs"][0]
            deliver.assert_not_called()
        self.assertEqual((run["status"], run["last_result"]), ("busy", "queued"))
        rows = self.wake_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["id"], rows[0]["status"], rows[0]["target_agent"]),
                         (run["delivery_id"], "queued", "ops-orchestrator"))
        self.assertEqual(rows[0]["decision_id"], "wake:preset:evenings-back:2026-12-06")

    def test_queued_wake_takes_verified_local_path_and_dead_terminal_never_sends(self):
        self.enable("evenings-back")
        with self.owners():
            with mock.patch.object(runner, "preflight", return_value=0):
                self.assertEqual(self.tick()["runs"][0]["status"], "busy")
            # A multi-user drain transport would use the business gate for replies; a wake never does.
            drain = desk_d.DeskDaemon(self.path, transport=desk_d.HCTransport(single_user=False, verify_local_proc=False),
                                      now_fn=lambda: dt.datetime.fromtimestamp(SUNDAY, dt.timezone.utc))
            self.addCleanup(drain.close)
            dead = ({"name": "ops-orchestrator", "state": "dead"}, ("ok", ""))
            with mock.patch.object(desk_d.HCTransport, "_lookup_local_term", autospec=True, return_value=dead) as lookup, \
                    mock.patch.object(desk_d.HCTransport, "_deliver_business_gate") as gate, \
                    mock.patch.object(desk_d.HCTransport, "_hc_connect_send") as send:
                drain.drain_deliveries()
            gate.assert_not_called()
            send.assert_not_called()
            used = lookup.call_args.args[0]
            self.assertTrue(used.single_user and used.verify_local_proc)
            self.assertFalse(drain.transport.single_user or drain.transport.verify_local_proc)
            self.assertEqual(self.wake_rows()[0]["status"], "queued")

    # ---- Scheduled wakes ride the delivery queue (busy deferral) and settle from it.

    def wake_rows(self):
        return self.daemon.conn.execute(
            "SELECT * FROM deliveries WHERE item_id IS NULL AND decision_id LIKE 'wake:%' ORDER BY id").fetchall()

    def owners(self):
        return mock.patch.dict(desk_d.OWNERS, {"ops": ("O", "ops-orchestrator", ("ops",), "Ops")})

    def drainer(self, statuses):
        clock = [dt.datetime.fromtimestamp(SUNDAY, dt.timezone.utc)]
        sent = []

        class Fake:
            def deliver(self, owner, target, prompt):
                sent.append((owner, target, prompt))
                status = statuses.pop(0)
                return status, "agent state=working" if status == "busy" else ""
        drain = desk_d.DeskDaemon(self.path, transport=Fake(), now_fn=lambda: clock[0])
        self.addCleanup(drain.close)
        return drain, clock, sent

    def test_busy_agent_gets_its_run_once_idle_within_the_slot(self):
        self.enable("evenings-back")
        drain, clock, sent = self.drainer(["busy", "busy", "delivered"])
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0):
            self.assertEqual(self.tick()["runs"][0]["status"], "busy")
            drain.drain_deliveries()
            run = self.tick(now=SUNDAY + 60)["runs"][0]
            self.assertEqual((run["status"], run["last_result"]), ("busy", "busy-retrying"))
            self.assertEqual(self.tick(now=SUNDAY + 120)["runs"], [])  # unchanged receipt, no new claim
            clock[0] += dt.timedelta(minutes=1)
            drain.drain_deliveries()
            clock[0] += dt.timedelta(hours=2)
            drain.drain_deliveries()
            run = self.tick(now=SUNDAY + 2 * 3600 + 120)["runs"][0]
        # Delivered is not yet done: the run waits for its receipt (test_playbook_receipts.py).
        self.assertEqual((run["status"], run["last_result"]), ("awaiting_receipt", "woken"))
        self.assertEqual((run["woken_at"], run["last_useful_at"]), ("2026-12-06T20:01:00Z", None))
        self.assertEqual(run["missed_runs"], 0)
        self.assertEqual([s[1] for s in sent], ["ops-orchestrator"] * 3)
        self.assertEqual(self.wake_rows()[0]["status"], "delivered")

    def test_confirmed_delivery_marks_the_slot_done_exactly_once(self):
        self.enable("evenings-back")
        drain, clock, sent = self.drainer(["delivered"])
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0) as probe:
            result = self.tick()
            self.assertTrue(result["ok"])
            self.assertEqual(result["runs"][0]["status"], "busy")
            for _ in range(3):
                drain.drain_deliveries()
            self.assertEqual(self.tick(now=SUNDAY + 60)["runs"][0]["status"], "awaiting_receipt")
            for minute in range(2, 6):
                self.assertEqual(self.tick(now=SUNDAY + minute * 60)["runs"], [])
                drain.drain_deliveries()
            probe.assert_called_once()
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(self.wake_rows()), 1)
        with self.daemon.conn:
            again = desk_d.enqueue_scheduled_wake(self.daemon.conn, "ops", "ops-orchestrator", "Run it.",
                                                  desk_d.scheduled_wake_key("preset", "evenings-back", "2026-12-06"), SUNDAY)
        self.assertEqual(again, self.wake_rows()[0]["id"])
        self.assertEqual(len(self.wake_rows()), 1)

    def test_busy_all_day_is_withdrawn_and_counted_missed(self):
        self.enable("evenings-back")
        drain, clock, sent = self.drainer(["busy"] * 4)
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0):
            self.tick()
            drain.drain_deliveries()
            monday = SUNDAY + 6 * 3600 + 60  # the scheduled local day (UTC here) has ended
            result = self.tick(now=monday)
            self.assertFalse(result["ok"])
            run = result["runs"][0]
            self.assertEqual((run["status"], run["last_result"], run["missed_runs"]), ("missed", "gave-up", 1))
            self.assertEqual(self.wake_rows(), [])
            clock[0] += dt.timedelta(days=1)
            drain.drain_deliveries()
            self.assertEqual(len(sent), 1)  # withdrawn: never sent late
            run = self.tick(now=SUNDAY + 7 * 86400)["runs"][0]
        self.assertEqual((run["status"], run["missed_runs"]), ("busy", 1))
        doctor_row = runner.read_runs(self.daemon.conn)["evenings-back"]
        self.assertEqual(doctor_row["slot"], "2026-12-13")

    def test_uncertain_or_held_wake_is_recorded_and_never_resent(self):
        self.enable("evenings-back")
        drain, clock, sent = self.drainer(["uncertain"])
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0):
            self.tick()
            drain.drain_deliveries()
            run = self.tick(now=SUNDAY + 60)["runs"][0]
            self.assertEqual((run["status"], run["last_result"]), ("ambiguous", "uncertain"))
            for minute in range(2, 5):
                clock[0] += dt.timedelta(minutes=5)
                drain.drain_deliveries()
                self.assertEqual(self.tick(now=SUNDAY + minute * 60)["runs"], [])
        self.assertEqual(len(sent), 1)
        with self.daemon.conn:
            self.daemon.conn.execute("UPDATE deliveries SET status = 'held'")
        runs = runner.read_runs(self.daemon.conn)
        runs["evenings-back"].update(status="busy", last_result="busy-retrying")
        with self.daemon.conn:
            runner.save_runs(self.daemon.conn, runs)
        run = self.tick(now=SUNDAY + 600)["runs"][0]
        self.assertEqual((run["status"], run["last_result"], run["missed_runs"]), ("missed", "gave-up", 1))

    def test_drain_after_the_slot_closes_or_preset_turns_off_never_sends(self):
        self.enable("evenings-back")
        drain, clock, sent = self.drainer(["busy"])
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0):
            self.tick()
            drain.drain_deliveries()
            # The drain runs after the scheduled local day ends but before any tick settles the run.
            clock[0] += dt.timedelta(hours=6, minutes=1)
            self.assertEqual(drain.drain_deliveries()["delivered"], 0)
            receipt = runner.read_runs(self.daemon.conn)["evenings-back"]
            self.assertEqual((receipt["status"], receipt["last_result"], receipt["missed_runs"]), ("missed", "gave-up", 1))
            self.assertEqual(self.wake_rows(), [])
            self.assertEqual(self.tick(now=SUNDAY + 6 * 3600 + 120)["runs"], [])
            # Next week's slot is turned off while its wake is queued: withdrawn at dispatch, inside the day.
            week = SUNDAY + 7 * 86400
            self.tick(now=week)
            self.daemon.set_routine_preset("evenings-back", {"enabled": False})
            clock[0] = dt.datetime.fromtimestamp(week + 60, dt.timezone.utc)
            self.assertEqual(drain.drain_deliveries()["delivered"], 0)
        self.assertEqual(len(sent), 1)  # only the first, busy, attempt
        receipt = runner.read_runs(self.daemon.conn)["evenings-back"]
        self.assertEqual((receipt["status"], receipt["missed_runs"]), ("missed", 2))
        self.assertEqual(self.wake_rows(), [])

    def test_wake_for_a_reassigned_target_is_withdrawn_unsent(self):
        self.enable("evenings-back")
        drain, clock, sent = self.drainer(["delivered"])
        moved = {**CONFIG, "workspaces": [{"id": "ops", "orchestrator": "ops-lead"}]}
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0):
            self.tick()
            with mock.patch.object(desk_d.DeskDaemon, "scheduled_wake_config_fn", staticmethod(lambda: moved)):
                clock[0] += dt.timedelta(minutes=1)
                self.assertEqual(drain.drain_deliveries()["delivered"], 0)
        self.assertEqual(sent, [])
        receipt = runner.read_runs(self.daemon.conn)["evenings-back"]
        self.assertEqual((receipt["status"], receipt["missed_runs"]), ("missed", 1))
        self.assertEqual(self.wake_rows(), [])

    def exhaust_attempts(self, drain):
        """One more failed send holds the queued wake: its attempt budget is spent."""
        with self.daemon.conn:
            self.daemon.conn.execute("UPDATE deliveries SET attempts = ? WHERE status = 'queued' AND decision_id LIKE 'wake:%'",
                                     (desk_d.MAX_DELIVERY_ATTEMPTS - 1,))
        drain.drain_deliveries()
        row = self.wake_rows()[-1]
        self.assertEqual(row["status"], "held")
        return row["id"]

    def test_retry_never_revives_a_settled_wake_single_or_bulk(self):
        self.enable("evenings-back")
        drain, clock, sent = self.drainer(["failed"] * 4 + ["delivered"])
        retries = (lambda did: self.assertRaises(ValueError, drain.retry_delivery, did),
                   lambda did: self.assertEqual(drain.retry_all_deliveries([did])["count"], 0),
                   lambda did: self.assertEqual(drain.retry_all_deliveries()["count"], 0))
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0):
            for week, retry in enumerate(retries):
                now = SUNDAY + week * 7 * 86400
                clock[0] = dt.datetime.fromtimestamp(now, dt.timezone.utc)
                self.assertEqual(self.tick(now=now)["runs"][0]["status"], "busy")
                did = self.exhaust_attempts(drain)
                run = self.tick(now=now + 60)["runs"][0]
                self.assertEqual((run["status"], run["last_result"], run["missed_runs"]), ("missed", "gave-up", week + 1))
                clock[0] += dt.timedelta(minutes=10)
                retry(did)
                self.assertEqual(self.wake_rows()[-1]["status"], "held")
                drain.drain_deliveries()
                self.assertEqual(runner.read_runs(self.daemon.conn)["evenings-back"]["status"], "missed")
            self.assertEqual(len(sent), 3)
            # Control: a held wake its run still waits on (no tick settled it yet) retries within its slot.
            now = SUNDAY + 3 * 7 * 86400
            clock[0] = dt.datetime.fromtimestamp(now, dt.timezone.utc)
            self.tick(now=now)
            did = self.exhaust_attempts(drain)
            clock[0] += dt.timedelta(minutes=10)
            self.assertEqual(drain.retry_delivery(did)["status"], "queued")
            drain.drain_deliveries()
            run = self.tick(now=now + 11 * 60)["runs"][0]
        self.assertEqual((run["status"], run["missed_runs"]), ("awaiting_receipt", 3))
        self.assertEqual(len(sent), 5)

    def queue_reply(self, at):
        with self.daemon.conn:
            self.daemon.conn.execute(
                "INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at) "
                "VALUES (NULL, 'ops', 'ops-orchestrator', 'A reply for the agent.', 'queued', ?)",
                (desk_d.iso_utc(dt.datetime.fromtimestamp(at, dt.timezone.utc)),))

    def test_transport_age_is_per_prompt_in_both_arrival_orders(self):
        self.enable("evenings-back")
        clock = [dt.datetime.fromtimestamp(SUNDAY, dt.timezone.utc)]
        ages = []

        class Aged:
            accepts_age = True

            def deliver(self, owner, target, prompt, *, oldest_age_sec):
                ages.append(("wake" if "evenings-back" in prompt else "reply", oldest_age_sec))
                return "delivered", ""
        drain = desk_d.DeskDaemon(self.path, transport=Aged(), now_fn=lambda: clock[0])
        self.addCleanup(drain.close)
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0):
            # A 120-second-old wake, then a new reply to the same agent.
            self.tick()
            clock[0] += dt.timedelta(seconds=120)
            self.queue_reply(SUNDAY + 120)
            drain.drain_deliveries()
            self.assertEqual(sorted(ages), [("reply", 0.0), ("wake", 120.0)])
            # A 120-second-old reply, then a new wake (next week's slot).
            ages.clear()
            week = SUNDAY + 7 * 86400
            self.queue_reply(week - 120)
            self.tick(now=week)
            clock[0] = dt.datetime.fromtimestamp(week, dt.timezone.utc)
            drain.drain_deliveries()
        self.assertEqual(sorted(ages), [("reply", 120.0), ("wake", 0.0)])

    def test_corrupt_run_state_fails_closed(self):
        self.enable("evenings-back")
        self.daemon.conn.execute("INSERT INTO meta(key,value) VALUES (?,?)", (runner.RUNS_KEY, "[]"))
        self.daemon.conn.commit()
        with mock.patch.object(runner, "wake") as wake, self.assertRaises(ValueError):
            self.tick()
        wake.assert_not_called()

    def test_overlapping_tick_sees_claim_before_wake(self):
        self.enable("evenings-back")
        def overlapping_wake(spec, config, priorities=None):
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

    def run_server_main(self, *flags):
        """deck_pwa.main with its sweeper threads run inline for one pass, against a due actionable preset."""
        import types
        import deck_pwa
        import steer_guards
        import user_playbooks
        started = []

        class InlineThread:
            def __init__(self, target, name, daemon):
                self.target, self.name = target, name

            def start(self):
                started.append(self.name)
                self.target()

        class OnePassEvent:
            def __init__(self):
                self.waits = 0

            def wait(self, _timeout):
                self.waits += 1
                return self.waits > 1

            def set(self):
                pass

        srv = mock.Mock()
        srv.deck_app.config = CONFIG
        self.enable("evenings-back")
        with mock.patch.object(deck_pwa, "run_server", return_value=srv), \
                mock.patch.object(deck_pwa, "threading", types.SimpleNamespace(Thread=InlineThread, Event=OnePassEvent)), \
                mock.patch.object(deck_pwa.webpush, "flush_due_fallbacks"), \
                mock.patch.object(steer_guards, "check_quota"), \
                mock.patch.object(user_playbooks, "tick", return_value={"ok": True, "runs": [], "warnings": []}), \
                mock.patch.object(runner.time, "time", return_value=SUNDAY), \
                mock.patch.object(runner, "preflight", return_value=0), \
                mock.patch.object(steer_guards, "tick", wraps=steer_guards.tick) as tick, \
                mock.patch.object(desk_d.HCTransport, "deliver") as deliver:
            self.assertEqual(deck_pwa.main(["--db", str(self.path), "--token", "t" * 32, *flags]), 0)
        srv.serve_forever.assert_called_once()
        return started, tick, deliver

    def test_dry_run_deliveries_server_starts_no_scheduler_tick(self):
        started, tick, deliver = self.run_server_main("--dry-run-deliveries")
        self.assertNotIn("steer-guards", started)
        tick.assert_not_called()
        deliver.assert_not_called()
        self.assertEqual(self.wake_rows(), [])
        self.assertEqual(runner.read_runs(self.daemon.conn), {})
        # Control: the live server does start the guard tick, which queues the due wake.
        started, tick, deliver = self.run_server_main()
        self.assertIn("steer-guards", started)
        tick.assert_called_once()
        deliver.assert_not_called()
        self.assertEqual(len(self.wake_rows()), 1)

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
