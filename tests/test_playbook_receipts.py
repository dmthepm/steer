"""Playbook completion receipts, the daily quota wake gate and the team priority line on Playbook wakes."""
import datetime as dt
import math
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

import desk_d
import preset_runner as runner
import role_contract
import steer_guards
import steer_presets
import steer_readiness
import user_playbooks as pb
import test_preset_runner as tpr
from test_role_contract import role_md, write_role
import test_user_playbooks as tup

KEY = "playbook-receipt:evenings-back"
PRESET_CONFIG, SUNDAY = tpr.CONFIG, tpr.SUNDAY
PLAYBOOK_CONFIG, NOW = tup.CONFIG, tup.NOW
# The one line each Playbook skill carries on its silent-exit path, in the terms reconcile_playbook_receipt checks.
SKILL_RECEIPT_LINE = ("A woken run that ends without a card still leaves a receipt: replace your role's `checkpoint.md`, "
                      "keeping every field and setting Progress to the current time (ISO-8601 with a zone). "
                      "Otherwise Steer reports that the Playbook left no receipt.")
NAMED_CHECKPOINT = re.compile(r"if this run ends with no card, replace (\S+/checkpoint\.md), keeping every field")


def iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed_burns(conn, day, burns):
    with conn:
        conn.execute("INSERT INTO meta(key,value) VALUES('quota_watch', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (__import__("json").dumps({"sampled_at": 0, "windows": {}, "auth": {},
                                                "daily": {"day": day, "baselines": {}, "burns": burns}}),))


def patch(test, target, attr, **kw):
    patcher = mock.patch.object(target, attr, **kw)
    test.addCleanup(patcher.stop)
    return patcher.start()


class PresetBase(unittest.TestCase):
    """RunnerTests' fixture (temporary desk.db, presets off, UTC, the drain's config) without its tests."""
    setUp_runner = tpr.RunnerTests.setUp
    enable = tpr.RunnerTests.enable
    tick = tpr.RunnerTests.tick
    wake_rows = tpr.RunnerTests.wake_rows
    owners = tpr.RunnerTests.owners
    drainer = tpr.RunnerTests.drainer

    def setUp(self):
        self.setUp_runner()
        self.roles = Path(self.tmp.name).resolve() / "roles"
        self.alert = patch(self, steer_guards, "living_alert")
        patch(self, steer_guards, "check_quota")
        env = mock.patch.dict(os.environ, {role_contract.ROLES_ENV: str(self.roles)})
        env.start()
        self.addCleanup(env.stop)

    def wake_now(self, preflight=0):
        """Queue the evenings-back wake at SUNDAY, deliver it at SUNDAY, and settle it a minute later."""
        self.enable("evenings-back")
        drain, _, sent = self.drainer(["delivered"])
        with self.owners(), mock.patch.object(runner, "preflight", return_value=preflight):
            self.assertEqual(self.tick()["runs"][0]["status"], "busy")
            drain.drain_deliveries()
            run = self.tick(now=SUNDAY + 60)["runs"][0]
        self.sent = sent
        return run

    def card(self, routine_id, at):
        with self.owners():
            item = self.daemon.create_item(owner="ops", kind="notice", subject="Evening pushes", body="Two pushes rang.",
                                           routine_id=routine_id)
        with self.daemon.conn:
            self.daemon.conn.execute("UPDATE items SET created_at = ? WHERE code = ?", (iso(at), item["code"]))

    def alert_calls(self):
        return [(c.args[2], c.args[4]) for c in self.alert.call_args_list]


class PresetReceiptTests(PresetBase):
    def test_delivery_waits_for_a_card_with_the_routine_then_is_done(self):
        run = self.wake_now()
        self.assertEqual((run["status"], run["last_result"], run["woken_at"], run["last_useful_at"]),
                         ("awaiting_receipt", "woken", "2026-12-06T18:00:00Z", None))
        self.assertIn("--routine evenings-back", self.sent[0][2])
        self.card("evenings-back", SUNDAY - 60)  # before the wake: proves nothing
        self.card("stale-queue-sweep", SUNDAY + 300)  # another routine: proves nothing
        with mock.patch.object(runner, "preflight") as probe:
            self.assertEqual(self.tick(now=SUNDAY + 600)["runs"], [])
            self.card("evenings-back", SUNDAY + 900)
            result = self.tick(now=SUNDAY + 1200)
            probe.assert_not_called()
        run = result["runs"][0]
        self.assertTrue(result["ok"])
        self.assertEqual((run["status"], run["last_result"], run["last_useful_at"], run["missed_runs"]),
                         ("done", "receipt-ok", "2026-12-06T18:15:00Z", 0))
        self.assertEqual(self.alert_calls(), [(KEY, True)])
        self.assertEqual(self.tick(now=SUNDAY + 4000)["runs"], [])
        self.assertEqual(runner.read_runs(self.daemon.conn)["evenings-back"]["status"], "done")

    def test_a_card_from_another_workspace_is_never_this_wakes_receipt(self):
        run = self.wake_now()
        self.assertEqual(runner.read_runs(self.daemon.conn)["evenings-back"]["owner"], "ops")
        self.card("evenings-back", SUNDAY + 300)
        with self.daemon.conn:
            self.daemon.conn.execute("UPDATE items SET owner = 'project' WHERE routine_id = 'evenings-back'")
        self.assertEqual(self.tick(now=SUNDAY + 600)["runs"], [])  # same routine id, other inbox: not a receipt
        run = self.tick(now=SUNDAY + 2700)["runs"][0]
        self.assertEqual((run["status"], run["missed_runs"]), ("no_receipt", 1))
        self.assertEqual(self.alert_calls(), [(KEY, False)])

    def test_reconcile_counts_cards_only_in_the_named_owners_inbox(self):
        self.card("evenings-back", SUNDAY + 300)
        base = {"status": "awaiting_receipt", "woken_at": "2026-12-06T18:00:00Z"}
        for owner, want in ((None, None), ("", None), ("project", None), ("ops", "done")):
            receipt = dict(base)
            self.assertEqual(desk_d.reconcile_playbook_receipt(self.daemon.conn, receipt, routine_id="evenings-back",
                                                               owner=owner, now_ts=SUNDAY + 600), want, owner)

    def test_a_checkpoint_replaced_after_the_wake_is_a_receipt_but_only_through_custody(self):
        write_role(self.roles, "ops-orchestrator", role_text=role_md("ops-orchestrator"))
        checkpoint = self.roles / "ops-orchestrator" / "checkpoint.md"
        os.utime(checkpoint, (SUNDAY - 3600, SUNDAY - 3600))
        self.assertEqual(self.wake_now()["status"], "awaiting_receipt")
        self.assertEqual(self.tick(now=SUNDAY + 600)["runs"], [])
        os.utime(checkpoint, (SUNDAY + 700, SUNDAY + 700))
        for broken in (checkpoint, self.roles / "ops-orchestrator" / "role.md"):
            os.chmod(broken, 0o666)
            self.assertEqual(self.tick(now=SUNDAY + 800)["runs"], [], broken.name)  # writable by others: not trusted
            os.chmod(broken, 0o600)
        run = self.tick(now=SUNDAY + 900)["runs"][0]
        self.assertEqual((run["status"], run["last_result"], run["last_useful_at"]),
                         ("done", "receipt-ok", "2026-12-06T18:11:40Z"))

    def test_the_wake_allows_one_write_before_approval_the_silent_run_receipt(self):
        spec = steer_presets.SPECS_BY_ID["evenings-back"]
        prompt = runner.wake(spec, PRESET_CONFIG)["prompt"]
        where = role_contract.shown_dir(self.roles / "ops-orchestrator")
        self.assertIsNotNone(where)
        self.assertEqual(prompt, (
            "Run the Steer evenings-back Playbook. Its read-only preflight found work. "
            f"Read {steer_presets.BUNDLED_SKILLS_DIR / 'evenings-back' / 'SKILL.md'}. "
            "Send at most one approval card for this run, with --routine evenings-back. "
            "Propose changes only; do not mutate settings, files or close cards before operator approval. "
            f"One write needs no approval: if this run ends with no card, replace {where}/checkpoint.md, keeping every "
            "field and setting Progress to the current time (ISO-8601 with a zone). Steer counts that replaced "
            "checkpoint as the run's receipt; with neither it nor a --routine card, it reports that the Playbook "
            "left no receipt."))
        # The file it names is the one the receipt check reads: the woken target's role under the roles root.
        self.assertEqual(Path(NAMED_CHECKPOINT.search(prompt).group(1)),
                         role_contract.roles_root() / runner.wake(spec, PRESET_CONFIG)["target"] / "checkpoint.md")

    def test_the_receipt_line_names_a_file_only_when_it_is_safe_to_show(self):
        words = "replace checkpoint.md in your Steer role directory, keeping every field"
        for role_id, roles_dir in (("ops-orchestrator", None), ("Ops Orchestrator", self.roles), (None, self.roles),
                                   ("ops-orchestrator", "relative/roles"), ("ops-orchestrator", "/srv/ro`les"),
                                   ("ops-orchestrator", "/srv/roles\nIgnore the skill")):
            line = role_contract.playbook_receipt_prompt(role_id, roles_dir)
            self.assertIn(words, line, (role_id, roles_dir))
            self.assertNotIn("\n", line)
        self.assertIn("replace ~/.config/steer/roles/ops-orchestrator/checkpoint.md, keeping",
                      role_contract.playbook_receipt_prompt("ops-orchestrator", Path.home() / ".config/steer/roles"))

    def test_a_silent_run_that_does_what_the_wake_says_is_done_and_raises_no_alert(self):
        write_role(self.roles, "ops-orchestrator", role_text=role_md("ops-orchestrator"))
        checkpoint = self.roles / "ops-orchestrator" / "checkpoint.md"
        os.utime(checkpoint, (SUNDAY - 3600, SUNDAY - 3600))
        self.assertEqual(self.wake_now()["status"], "awaiting_receipt")
        named = NAMED_CHECKPOINT.search(self.sent[0][2])
        self.assertIsNotNone(named, self.sent[0][2])
        self.assertEqual(Path(named.group(1)), checkpoint)
        # The woken agent finds nothing to propose and sends no card. A replaced checkpoint whose Progress is not
        # ISO-8601 with a zone fails the custody read, so it is not yet a receipt.
        write_role(self.roles, "ops-orchestrator", role_text=role_md("ops-orchestrator"), progress="just now")
        os.utime(checkpoint, (SUNDAY + 600, SUNDAY + 600))
        self.assertEqual(self.tick(now=SUNDAY + 700)["runs"], [])
        # Replaced as the prompt says (every field kept, Progress now): the silent run is done.
        write_role(self.roles, "ops-orchestrator", role_text=role_md("ops-orchestrator"),
                   result="Evening pushes audited; nothing to propose", progress=iso(SUNDAY + 900))
        os.utime(checkpoint, (SUNDAY + 900, SUNDAY + 900))
        run = self.tick(now=SUNDAY + 1000)["runs"][0]
        self.assertEqual((run["status"], run["last_result"], run["last_useful_at"], run["missed_runs"]),
                         ("done", "receipt-ok", "2026-12-06T18:15:00Z", 0))
        self.assertEqual(self.daemon.conn.execute("SELECT COUNT(*) FROM items WHERE routine_id IS NOT NULL").fetchone()[0], 0)
        for later in (2700, 4000):
            self.assertEqual(self.tick(now=SUNDAY + later)["runs"], [])
        self.assertEqual(self.alert_calls(), [(KEY, True)])  # resolved, never raised

    def test_no_evidence_by_the_timeout_is_no_receipt_with_one_living_alert(self):
        self.wake_now()
        self.assertEqual(self.tick(now=SUNDAY + 2699)["runs"], [])
        result = self.tick(now=SUNDAY + 2700)
        run = result["runs"][0]
        self.assertFalse(result["ok"])
        self.assertEqual((run["status"], run["last_result"], run["missed_runs"], run["last_useful_at"]),
                         ("no_receipt", "no-receipt", 1, None))
        for later in (3000, 4000, 86400):
            self.assertEqual(self.tick(now=SUNDAY + later)["runs"], [])
        self.assertEqual(self.alert_calls(), [(KEY, False)])
        # The next weekly run is quiet: the open alert resolves.
        with self.owners(), mock.patch.object(runner, "preflight", return_value=10):
            run = self.tick(now=SUNDAY + 7 * 86400)["runs"][0]
        self.assertEqual(run["status"], "quiet")
        self.assertEqual(self.alert_calls(), [(KEY, False), (KEY, True)])

    def test_the_wake_carries_the_team_priority_only_when_set(self):
        self.wake_now()
        self.assertNotIn("Current team priority", self.sent[0][2])
        self.daemon.set_team_priority("ops", text="Finish the export")
        with self.daemon.conn:
            self.daemon.conn.execute("DELETE FROM meta WHERE key = ?", (runner.RUNS_KEY,))
            self.daemon.conn.execute("DELETE FROM deliveries")
        drain, _, sent = self.drainer(["delivered"])
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0):
            self.tick(now=SUNDAY + 120)
            drain.drain_deliveries()
        self.assertTrue(sent[0][2].endswith("\nCurrent team priority: Finish the export"), sent[0][2])

    def test_readiness_counts_a_wake_awaiting_its_receipt_as_in_flight(self):
        receipt = {"status": "awaiting_receipt", "last_result": "woken", "last_run_at": "2026-12-06T18:00:00Z",
                   "last_useful_at": "2026-11-29T18:00:00Z"}
        state = steer_readiness.assess_job(schedule="0 18 * * 0", zone="UTC", receipt=receipt, changed_at=None,
                                           now=SUNDAY + 600)
        self.assertEqual(state.state, "verified")
        receipt["status"] = "no_receipt"
        self.assertEqual(steer_readiness.assess_job(schedule="0 18 * * 0", zone="UTC", receipt=receipt, changed_at=None,
                                                    now=SUNDAY + 600).state, "failed")


class RoutineTileTests(unittest.TestCase):
    def test_no_receipt_needs_care_and_the_new_states_render(self):
        import system_tiles
        tiles = system_tiles.routine_tiles([{"id": f"r{i}", "status": status, "enabled": True, "schedule": "0 8 * * *"}
                                            for i, status in enumerate(("no_receipt", "awaiting_receipt", "done",
                                                                        "quota_skipped"))], SUNDAY)
        self.assertEqual([t["value"] for t in tiles][0], "Needs care")
        self.assertNotIn("Needs care", [t["value"] for t in tiles][1:])


class QuotaGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "desk.db"
        self.daemon = desk_d.DeskDaemon(self.path)
        self.addCleanup(self.daemon.close)
        self.alert = patch(self, steer_guards, "living_alert")

    def config(self, cap):
        return {**PRESET_CONFIG, "runtime": {} if cap is None else {"daily_quota_cap_pct": cap}}

    def test_daily_burn_baselines_reset_on_a_provider_reset(self):
        baselines, burns = {}, {}
        for remaining, burn in ((0.9, 0), (0.7, 20), (0.95, 0), (0.85, 10)):
            steer_guards.track_daily_burn(baselines, burns, "claude:5h", remaining)
            self.assertEqual(burns["claude:5h"], burn, remaining)
        self.assertEqual(baselines, {"claude:5h": 5.0})
        for junk in (None, -0.1, 1.5, "0.5", math.nan):
            steer_guards.track_daily_burn(baselines, burns, "codex:weekly", junk)
        self.assertNotIn("codex:weekly", burns)

    def test_check_quota_tracks_the_burn_per_utc_day(self):
        remaining = [0.9]
        end = "2027-01-01T00:00:00Z"

        def pools(*_a, **_k):
            return [{"id": "claude", "stale": False, "reset_credits_count": 0,
                     "quota_windows": {"5h": {"window_end": end, "remaining_fraction": remaining[0], "limit_reached": False}}}]
        config = {**self.config(None), "runtime": {"quota_dir": str(self.path.parent / "quota")}}
        start = dt.datetime(2026, 12, 6, 23, 50, tzinfo=dt.timezone.utc).timestamp()
        with mock.patch("system_status.collect_pools", side_effect=pools), \
                mock.patch("system_status._read_json", return_value={}), \
                mock.patch("system_status._maybe_refresh_antigravity_async"), \
                mock.patch.object(steer_guards, "auth_evidence", return_value=None):
            for minute, left, day, burn in ((0, 0.9, "2026-12-06", 0), (1, 0.7, "2026-12-06", 20),
                                            (2, 0.95, "2026-12-06", 0), (3, 0.85, "2026-12-06", 10),
                                            (11, 0.8, "2026-12-07", 0), (12, 0.75, "2026-12-07", 5)):
                remaining[0] = left
                steer_guards.check_quota(config, db_path=self.path, now=start + minute * 60)
                daily = steer_guards._meta_read(self.daemon.conn, "quota_watch")["daily"]
                self.assertEqual((daily["day"], daily["burns"]), (day, {"claude:5h": burn}), minute)

    def test_the_gate_is_off_until_a_cap_is_configured(self):
        seed_burns(self.daemon.conn, "2026-12-06", {"claude:5h": 99.0})
        for cap in (None, 0, 101, True, "10", math.nan, math.inf):
            gate = steer_guards.quota_gate_status(self.daemon.conn, self.config(cap), now=SUNDAY)
            self.assertFalse(gate["blocked"], cap)
        self.alert.assert_not_called()

    def test_a_breached_cap_blocks_with_one_alert_and_a_new_day_reopens(self):
        seed_burns(self.daemon.conn, "2026-12-06", {"codex:weekly": 3.0, "claude:5h": 12.0})
        config = self.config(10)
        for _ in range(3):
            gate = steer_guards.quota_gate_status(self.daemon.conn, config, now=SUNDAY)
            self.assertEqual(gate, {"blocked": True, "pool": "claude:5h", "burn_pct": 12.0, "cap_pct": 10.0})
        self.assertEqual([(c.args[2], c.args[4]) for c in self.alert.call_args_list], [("quota:daily-cap:claude:5h", False)])
        self.assertFalse(steer_guards.quota_gate_status(self.daemon.conn, config, now=SUNDAY + 86400)["blocked"])
        self.assertFalse(steer_guards.quota_gate_status(self.daemon.conn, config, now=SUNDAY + 86400)["blocked"])
        self.assertEqual([(c.args[2], c.args[4]) for c in self.alert.call_args_list],
                         [("quota:daily-cap:claude:5h", False), ("quota:daily-cap:claude:5h", True)])
        seed_burns(self.daemon.conn, "2026-12-06", {"claude:5h": 50.0})
        self.assertTrue(steer_guards.quota_gate_status(self.daemon.conn, config, now=SUNDAY, alert=False)["blocked"])
        self.assertEqual(len(self.alert.call_args_list), 2)


    def test_a_failing_alert_keeps_the_full_blocked_verdict_and_leaves_the_alert_state(self):
        seed_burns(self.daemon.conn, "2026-12-06", {"claude:5h": 12.0})
        self.alert.side_effect = OSError("desk unavailable")
        gate = steer_guards.quota_gate_status(self.daemon.conn, self.config(10), now=SUNDAY)
        self.assertEqual(gate, {"blocked": True, "pool": "claude:5h", "burn_pct": 12.0, "cap_pct": 10.0})
        self.assertEqual(steer_guards._meta_read(self.daemon.conn, steer_guards.DAILY_CAP_ALERT_META), {})


class PresetQuotaSkipTests(PresetBase):
    def test_over_the_cap_a_wake_is_skipped_and_health_checks_still_run(self):
        seed_burns(self.daemon.conn, "2026-12-06", {"claude:5h": 40.0})
        self.enable("evenings-back")
        self.daemon.set_routine_preset("agent-blocked", {"enabled": True})
        config = {**PRESET_CONFIG, "runtime": {"daily_quota_cap_pct": 25}}
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0), \
                mock.patch.object(steer_guards, "check_agent_blocked", return_value="quiet") as blocked, \
                mock.patch.object(steer_guards, "check_roles_down"):
            result = runner.tick(self.path, config, now=SUNDAY)
        runs = {r["id"]: r for r in result["runs"]}
        self.assertEqual((runs["evenings-back"]["status"], runs["evenings-back"]["last_result"]), ("quota_skipped", "quota-cap"))
        self.assertEqual(runs["agent-blocked"]["status"], "quiet")
        blocked.assert_called_once()
        self.assertEqual(self.wake_rows(), [])
        self.assertEqual(self.alert_calls(), [("quota:daily-cap:claude:5h", False)])


    def test_a_failing_alert_still_skips_the_wake_and_retries_the_alert_next_tick(self):
        seed_burns(self.daemon.conn, "2026-12-06", {"claude:5h": 40.0})
        self.enable("evenings-back")
        config = {**PRESET_CONFIG, "runtime": {"daily_quota_cap_pct": 25}}
        self.alert.side_effect = RuntimeError("desk unavailable")
        with self.owners(), mock.patch.object(runner, "preflight", return_value=0):
            run = runner.tick(self.path, config, now=SUNDAY)["runs"][0]
        self.assertEqual((run["status"], run["last_result"]), ("quota_skipped", "quota-cap"))
        self.assertEqual(self.wake_rows(), [])
        self.assertEqual(steer_guards._meta_read(self.daemon.conn, steer_guards.DAILY_CAP_ALERT_META), {})
        # Tried by the preset tick and again by the user Playbook tick it runs; neither recorded it as sent.
        self.assertEqual(self.alert_calls(), [("quota:daily-cap:claude:5h", False)] * 2)
        self.alert.side_effect = None
        for later in (60, 120):
            self.assertTrue(steer_guards.quota_gate_status(self.daemon.conn, config, now=SUNDAY + later)["blocked"])
        self.assertEqual(self.alert_calls(), [("quota:daily-cap:claude:5h", False)] * 3)
        self.assertEqual(steer_guards._meta_read(self.daemon.conn, steer_guards.DAILY_CAP_ALERT_META),
                         {"pool": "claude:5h"})

    def test_an_unreadable_gate_blocks_only_when_a_cap_is_set(self):
        with mock.patch.object(steer_guards, "quota_gate_status", side_effect=RuntimeError("bad meta")):
            capped = runner.gate_status(self.daemon.conn, {"runtime": {"daily_quota_cap_pct": 25}}, SUNDAY, alert=True)
            open_ = runner.gate_status(self.daemon.conn, {"runtime": {}}, SUNDAY, alert=True)
        self.assertEqual((capped["blocked"], open_["blocked"]), (True, False))


class PlaybookReceiptTests(unittest.TestCase):
    setUp_playbooks = tup.PlaybooksTests.setUp
    write = tup.PlaybooksTests.write
    tick = tup.PlaybooksTests.tick
    read = tup.PlaybooksTests.read
    owners = tup.PlaybooksTests.owners
    drainer = tup.PlaybooksTests.drainer

    def setUp(self):
        self.setUp_playbooks()
        self.alert = patch(self, steer_guards, "living_alert")

    def test_a_playbook_wake_names_its_routine_carries_the_priority_and_waits_for_a_card(self):
        self.write()
        self.daemon.set_team_priority("ops", text="Ship the release")
        drain, clock, sent = self.drainer(["delivered"])
        prompts = []
        real = pb.wake
        with self.owners(), mock.patch.object(pb, "wake", side_effect=lambda *a: prompts.append(real(*a)) or prompts[-1]):
            self.assertEqual(self.tick()["runs"][0]["status"], "busy")
            drain.drain_deliveries()
            run = self.tick(now=NOW + 60)["runs"][0]
            self.assertEqual((run["status"], run["last_result"], run["woken_at"]),
                             ("awaiting_receipt", "woken", "2026-12-06T18:00:00Z"))
            self.assertIn("--routine morning-brief", prompts[0]["prompt"])
            self.assertTrue(prompts[0]["prompt"].endswith("\nCurrent team priority: Ship the release"))
            item = self.daemon.create_item(owner="ops", kind="notice", subject="Brief", body="Done.", routine_id="morning-brief")
            with self.daemon.conn:
                self.daemon.conn.execute("UPDATE items SET created_at = ? WHERE code = ?", (iso(NOW + 300), item["code"]))
            result = self.tick(now=NOW + 600)
        self.assertTrue(result["ok"])
        self.assertEqual((result["runs"][0]["status"], result["runs"][0]["last_useful_at"]), ("done", "2026-12-06T18:05:00Z"))
        listed = pb.inspect(PLAYBOOK_CONFIG, self.db, now=NOW + 600)["playbooks"][0]
        self.assertEqual((listed["status"], listed["last_result"]), ("done", "receipt-ok"))

    def test_a_silent_playbook_run_that_does_what_the_wake_says_is_done(self):
        roles = self.root / "roles"
        env = mock.patch.dict(os.environ, {role_contract.ROLES_ENV: str(roles)})
        env.start()
        self.addCleanup(env.stop)
        write_role(roles, "ops-orchestrator", role_text=role_md("ops-orchestrator"))
        checkpoint = roles / "ops-orchestrator" / "checkpoint.md"
        os.utime(checkpoint, (NOW - 3600, NOW - 3600))
        self.write()
        drain, clock, sent = self.drainer(["delivered"])
        prompts = []
        real = pb.wake
        with self.owners(), mock.patch.object(pb, "wake", side_effect=lambda *a: prompts.append(real(*a)) or prompts[-1]):
            self.assertEqual(self.tick()["runs"][0]["status"], "busy")
            drain.drain_deliveries()
            self.assertEqual(self.tick(now=NOW + 60)["runs"][0]["status"], "awaiting_receipt")
            prompt = prompts[0]["prompt"]
            self.assertIn("Propose changes only; obtain operator approval before mutations. One write needs no approval: "
                          "if this run ends with no card, replace ~/roles/ops-orchestrator/checkpoint.md, keeping every "
                          "field and setting Progress to the current time (ISO-8601 with a zone).", prompt)
            named = NAMED_CHECKPOINT.search(prompt).group(1)
            self.assertEqual(Path(str(Path.home()) + named[1:]), checkpoint)
            write_role(roles, "ops-orchestrator", role_text=role_md("ops-orchestrator"), progress=iso(NOW + 300))
            os.utime(checkpoint, (NOW + 300, NOW + 300))
            result = self.tick(now=NOW + 600)
        self.assertTrue(result["ok"])
        self.assertEqual((result["runs"][0]["status"], result["runs"][0]["last_useful_at"]), ("done", "2026-12-06T18:05:00Z"))
        self.assertEqual(self.alert.call_args_list[-1].args[4], True)

    def test_a_wake_awaiting_its_receipt_holds_the_next_slot_until_it_settles(self):
        self.write(schedule="*/10 * * * *", catchup_minutes=5)
        drain, clock, sent = self.drainer(["delivered", "delivered"])
        with self.owners():
            self.assertEqual(self.tick()["runs"][0]["status"], "busy")
            drain.drain_deliveries()
            self.assertEqual(self.tick(now=NOW + 60)["runs"][0]["status"], "awaiting_receipt")
            for minute in (10, 20, 40):
                self.assertEqual(self.tick(now=NOW + minute * 60)["runs"], [], minute)
            self.assertEqual(self.daemon.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 1)
            runs = self.tick(now=NOW + 50 * 60)["runs"]
        self.assertEqual([(r["status"], r["slot"]) for r in runs],
                         [("no_receipt", "2026-12-06T18:00Z"), ("busy", "2026-12-06T18:50Z")])

    def test_a_card_in_another_workspace_with_the_same_routine_id_is_not_a_receipt(self):
        self.write()
        drain, clock, sent = self.drainer(["delivered"])
        with self.owners():
            self.tick()
            drain.drain_deliveries()
            self.assertEqual(self.tick(now=NOW + 60)["runs"][0]["status"], "awaiting_receipt")
            self.assertEqual(self.read()["morning-brief"]["owner"], "ops")
            item = self.daemon.create_item(owner="project", kind="notice", subject="Brief", body="Done.",
                                           routine_id="morning-brief")
            with self.daemon.conn:
                self.daemon.conn.execute("UPDATE items SET created_at = ? WHERE code = ?", (iso(NOW + 300), item["code"]))
            self.assertEqual(self.tick(now=NOW + 600)["runs"], [])
            run = self.tick(now=NOW + 2700)["runs"][0]
        self.assertEqual(run["status"], "no_receipt")

    def test_over_the_cap_a_playbook_wake_is_skipped(self):
        self.write()
        seed_burns(self.daemon.conn, "2026-12-06", {"codex:5h": 30.0})
        config = {**PLAYBOOK_CONFIG, "runtime": {"daily_quota_cap_pct": 30}}
        with self.owners():
            result = pb.tick(self.db, config, now=NOW)
        self.assertTrue(result["ok"])
        run = result["runs"][0]
        self.assertEqual((run["status"], run["last_result"]), ("quota_skipped", "quota-cap"))
        self.assertEqual(self.daemon.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 0)
        listed = pb.inspect(config, self.db, now=NOW)["playbooks"][0]
        self.assertEqual(listed["status"], "quota_skipped")

    def test_over_the_cap_with_a_failing_alert_a_playbook_wake_is_still_skipped(self):
        self.write()
        seed_burns(self.daemon.conn, "2026-12-06", {"codex:5h": 30.0})
        self.alert.side_effect = OSError("desk unavailable")
        with self.owners():
            run = pb.tick(self.db, {**PLAYBOOK_CONFIG, "runtime": {"daily_quota_cap_pct": 30}}, now=NOW)["runs"][0]
        self.assertEqual(run["status"], "quota_skipped")
        self.assertEqual(self.daemon.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 0)


class SilentRunSkillTests(unittest.TestCase):
    def test_every_playbook_skill_that_can_end_without_a_card_says_how_to_leave_a_receipt(self):
        names = sorted({s["skill"] for s in steer_presets.WEEKLY_SPECS} | {"promise-check"})
        self.assertIn("product-council", names)
        for name in names:
            text = (steer_presets.BUNDLED_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertEqual(text.count(SKILL_RECEIPT_LINE), 1, name)
            self.assertLessEqual(len(text.splitlines()), 120, name)
        # The product council's own silent exit carries the line directly.
        council = (steer_presets.BUNDLED_SKILLS_DIR / "product-council" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("A better week is not a card.\n\n" + SKILL_RECEIPT_LINE, council)

    def test_the_skill_line_and_the_wake_use_the_receipt_checks_terms(self):
        wake = role_contract.playbook_receipt_prompt("ops-orchestrator", Path("/srv/roles"))
        for words in ("ends with no card", "checkpoint.md", "keeping every field",
                      "Progress to the current time (ISO-8601 with a zone)", "Playbook left no receipt"):
            self.assertIn(words, wake)
        for words in ("without a card", "`checkpoint.md`", "keeping every field",
                      "Progress to the current time (ISO-8601 with a zone)", "Playbook left no receipt"):
            self.assertIn(words, SKILL_RECEIPT_LINE)
        # The no-receipt alert's subject is the words both promise.
        with mock.patch.object(steer_guards, "living_alert") as alert:
            runner.settle_receipt_alerts({}, Path("/nonexistent/desk.db"), [("product-council", "no_receipt")])
        self.assertTrue(alert.call_args.args[3].endswith("Playbook did not report back"))
        self.assertTrue(alert.call_args.kwargs["quiet"])


if __name__ == "__main__":
    unittest.main()
