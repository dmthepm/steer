"""Security HOLD regressions for the recovery guard, quota alerts and Reading Mix figures."""
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import stat
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlsplit

import desk_d
import reading_mix_fetch as rmf
import steer_cli
import steer_config
import steer_guards
import steer_quota
import steer_setup
import system_status

NOW = 1800000000
ROOT = Path(__file__).resolve().parent.parent
REAL_AGY_REFRESH = system_status._maybe_refresh_antigravity_async  # GuardFixture mocks it out


def iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat()


class FakeHC:
    """Local terminals keyed by address; `hc get` resolves an address first, then a name."""

    def __init__(self, terms):
        self.terms = terms
        self.transport = mock.Mock()
        self.transport._lookup_local_term.side_effect = self.lookup
        self.transport._verify_local_term.side_effect = self.verify
        self.transport._deliver_local_hc.return_value = ("delivered", "")

    def lookup(self, target, _env, *, timeout=None):
        term = next((t for t in self.terms if t["address"] == target), None) or next(
            (t for t in self.terms if t["name"] == target), None)
        return (dict(term), ("ok", "")) if term else (None, ("error", "terminal not found"))

    def verify(self, name, term, **_kwargs):
        if term["name"] != name:
            return None, ("error", "hc name mismatch")
        return (term["address"], term.get("pid", 4242), "100", None, None, term["app"], term["state"]), ("ok", "")

    def states(self, *_args, **_kwargs):
        return {t["name"]: {"state": t["state"], "app": t["app"], "address": t["address"]} for t in self.terms}


class GuardFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "desk.db"
        self.desk = desk_d.DeskDaemon(self.db)
        self.addCleanup(self.desk.close)
        self.push = mock.Mock(return_value={})
        for target, name, value in ((steer_cli, "push_new_local_card", self.push),
                                    (system_status, "_maybe_refresh_antigravity_async", mock.Mock())):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def alert(self, key):
        return self.desk.conn.execute("SELECT code, body, alert_meta_json FROM items WHERE alert_key=?",
                                      (key,)).fetchone()


class RescueFixture(GuardFixture):
    def setUp(self):
        super().setUp()
        self.terms = [
            {"name": "worker", "address": "t1", "app": "codex", "state": "blocked", "created_ms": 1000},
            {"name": "recovery-agent", "address": "t2", "app": "claude", "state": "idle", "created_ms": 1000},
        ]
        self.hc = FakeHC(self.terms)
        self.config = {"local_owner": steer_cli.LOCAL_OWNER, "runtime": {
            "single_user": True, "rescuers": ["recovery-agent"], "quota_dir": str(self.root / "quota")},
            "workspaces": [{"id": steer_cli.LOCAL_OWNER, "label": "Ops", "letter": "O", "orchestrator": "system-agent"}]}
        for name, value in (("agent_states", self.hc.states), ("recovery_transport", lambda _c: self.hc.transport),
                            ("_just_restarted", lambda _now: False)):
            patch = mock.patch.object(steer_guards, name, side_effect=value)
            patch.start()
            self.addCleanup(patch.stop)

    def tick(self, offset):
        steer_guards.check_agent_blocked(self.config, db_path=self.db, now=NOW + offset)

    def stuck(self):
        for step in range(0, 301, 60):
            self.tick(step)

    def tracked(self):
        return steer_guards._meta_read(self.desk.conn, "agent_blocked")

    def term(self, name):
        return next(t for t in self.terms if t["name"] == name)


class RescueRegressionTests(RescueFixture):
    def test_core_addresses_are_valid_and_config_names_cannot_be_addresses(self):
        # HS498 finding 1: t1bb and t1bc are real Core addresses.
        self.term("worker")["address"], self.term("recovery-agent")["address"] = "t1bb", "t1bc"
        self.stuck()
        send = self.hc.transport._deliver_local_hc
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], "recovery-agent")
        self.assertEqual(send.call_args.kwargs["expected_agent"], ("t1bc", "claude"))
        self.assertIsNone(self.alert("agent:worker:blocked"))
        source = json.loads((ROOT / "steer.config.example.json").read_text())
        for names in (["t1bb"], ["t1bc"], ["tools"], ["t7"]):
            source["runtime"]["rescuers"] = names
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, "runtime.rescuers"):
                steer_config.validate_config(source)
        self.assertTrue(system_status._HC_ADDRESS_RE.fullmatch("t1bb"))

    def test_list_state_by_name_cannot_close_a_rescue(self):
        # HS498 finding 2: the original pane exits, its address is reused, and an older pane named
        # worker reports idle. Neither proves the bound target recovered.
        self.stuck()
        self.terms[0] = {"name": "scratch", "address": "t1", "app": "claude", "state": "idle", "created_ms": 9000}
        self.terms.append({"name": "worker", "address": "t3", "app": "codex", "state": "idle", "created_ms": 500})
        self.tick(360)
        self.assertEqual(self.tracked()["rescue_receipts"], [])
        self.assertIsNone(self.alert("agent:worker:blocked"))
        target = self.tracked()["agents"]["worker"].get("target") or {}
        self.assertEqual((target.get("address"), target.get("app"), target.get("created_ms")), ("t1", "codex", 1000))
        self.tick(900)
        self.assertIn("did not get it going within ten minutes", self.alert("agent:worker:blocked")["body"])
        self.push.assert_called_once()

    def test_original_target_or_verified_successor_closes_quietly(self):
        self.stuck()
        self.term("worker")["state"] = "idle"
        self.tick(360)
        receipt = self.tracked()["rescue_receipts"][-1]
        self.assertEqual((receipt["agent"], receipt["outcome"]), ("worker", "recovered"))
        self.assertNotIn("worker", self.tracked()["agents"])

        # A replacement terminal created after the request is an explicitly verified successor.
        worker = self.term("worker")
        worker.update(state="blocked", address="t4", created_ms=(NOW + 2000) * 1000)
        for step in range(4000, 4301, 60):
            self.tick(step)
        self.terms.remove(worker)
        self.terms.append({"name": "worker", "address": "t5", "app": "codex", "state": "idle",
                           "created_ms": (NOW + 4330) * 1000})
        self.tick(4360)
        receipt = self.tracked()["rescue_receipts"][-1]
        self.assertEqual(receipt["outcome"], "replaced")
        self.assertIsNone(self.alert("agent:worker:blocked"))
        self.push.assert_not_called()

    def test_one_spent_account_or_a_credited_window_keeps_a_rescuer(self):
        # HS498 finding 3: Claude Primary is spent but Claude Backup is healthy, and Codex is at its limit
        # with a reset credit available. Neither provider is unavailable.
        quota = self.root / "quota"
        taken = dt.datetime.now(dt.timezone.utc).isoformat()
        end = iso(NOW + 3600)
        steer_quota.write_cache(quota / "claude.v1.json", {"auth_state": "ok", "taken_at": taken, "accounts": {
            "claude-primary": {"remaining_fraction": 0, "used_pct": 100, "limit_reached": True, "window_end": end},
            "claude-backup": {"remaining_fraction": 0.6, "used_pct": 40, "window_end": end}}})
        steer_quota.write_cache(quota / "codex.v1.json", {
            "auth_state": "ok", "taken_at": taken, "used_pct": 100, "remaining_fraction": 0, "limit_reached": True,
            "window_end": end, "reset_credits": {"available_count": 1}})
        send = self.hc.transport._deliver_local_hc
        self.stuck()
        self.assertEqual([call.args[0] for call in send.call_args_list], ["recovery-agent"])

        self.term("worker")["state"] = "idle"
        self.tick(360)
        self.config["runtime"]["rescuers"] = ["backup-agent"]
        self.terms.append({"name": "backup-agent", "address": "t6", "app": "codex", "state": "idle", "created_ms": 1})
        self.term("worker").update(app="claude", state="blocked")
        for step in range(4000, 4301, 60):
            self.tick(step)
        self.assertEqual([call.args[0] for call in send.call_args_list], ["recovery-agent", "backup-agent"])
        self.assertIsNone(self.alert("agent:worker:blocked"))

    def test_successor_created_before_dispatch_cannot_close_a_rescue(self):
        # Round 3 finding 1: the tick starts at NOW+300 and the request goes out 900 ms later. A same-name,
        # same-app terminal created inside that gap predates the request and must not close the rescue.
        dispatch_ms = (NOW + 300) * 1000 + 900
        with mock.patch.object(steer_guards, "_clock_ms", return_value=dispatch_ms, create=True):
            self.stuck()
        self.hc.transport._deliver_local_hc.assert_called_once()
        self.terms[0] = {"name": "worker", "address": "t7", "app": "codex", "state": "idle",
                         "created_ms": dispatch_ms - 500}
        self.tick(360)
        self.assertEqual(self.tracked()["rescue_receipts"], [])
        self.assertIn("worker", self.tracked()["agents"])
        self.assertEqual(self.tracked()["agents"]["worker"].get("rescue_sent_ms"), dispatch_ms)
        self.assertIsNone(self.alert("agent:worker:blocked"))

        # One created after the dispatch millisecond is a verified successor.
        self.terms[0] = {"name": "worker", "address": "t8", "app": "codex", "state": "idle",
                         "created_ms": dispatch_ms + 1}
        self.tick(420)
        self.assertEqual(self.tracked()["rescue_receipts"][-1]["outcome"], "replaced")
        self.assertNotIn("worker", self.tracked()["agents"])
        self.push.assert_not_called()

    def test_stale_backup_cannot_keep_an_exhausted_provider_eligible(self):
        # Round 3 finding 2: Claude Primary is fresh and exhausted; Claude Backup looks healthy but is stale.
        quota = self.root / "quota"
        fresh = dt.datetime.now(dt.timezone.utc)
        stale = (fresh - dt.timedelta(days=1)).isoformat()
        end = iso(NOW + 3600)

        def write(primary_taken):
            steer_quota.write_cache(quota / "claude.v1.json", {"auth_state": "ok", "taken_at": fresh.isoformat(), "accounts": {
                "claude-primary": {"remaining_fraction": 0, "used_pct": 100, "limit_reached": True,
                                   "window_end": end, "taken_at": primary_taken},
                "claude-backup": {"remaining_fraction": 0.6, "used_pct": 40, "window_end": end, "taken_at": stale}}})

        write(fresh.isoformat())
        self.assertEqual(steer_guards.provider_availability(self.config, NOW).get("claude"), "out")
        self.stuck()
        self.hc.transport._deliver_local_hc.assert_not_called()
        self.assertIn("No helper agent is free right now", self.alert("agent:worker:blocked")["body"])

        # No fresh account at all is its own case: unknown, which neither rules a rescuer out nor ranks it first.
        write(stale)
        self.assertEqual(steer_guards.provider_availability(self.config, NOW).get("claude"), "unknown")
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "ok", "taken_at": fresh.isoformat(),
                                                          "used_pct": 10, "remaining_fraction": 0.9, "window_end": end})
        self.terms.append({"name": "fresh-agent", "address": "t9", "app": "codex", "state": "idle", "created_ms": 1})
        self.config["runtime"]["rescuers"] = ["recovery-agent", "fresh-agent"]
        ranked = list(steer_guards.healthy_rescuers(self.config, self.hc.states(), self.hc.transport,
                                                    steer_guards.provider_availability(self.config, NOW)))
        self.assertEqual(ranked, ["fresh-agent", "recovery-agent"])

    def test_auth_observation_age_decides_a_sign_out(self):
        # Round 4 finding 2: a cache whose only auth observation is a sign-out from a month ago is no evidence.
        quota = self.root / "quota"
        now = dt.datetime.now(dt.timezone.utc)
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "ok", "taken_at": now.isoformat(),
                                                          "used_pct": 10, "remaining_fraction": 0.9})
        self.terms.append({"name": "fresh-agent", "address": "t9", "app": "codex", "state": "idle", "created_ms": 1})
        self.config["runtime"]["rescuers"] = ["recovery-agent", "fresh-agent"]

        def ranked(checked_at):
            steer_quota.write_cache(quota / "claude.v1.json", {"auth_state": "signed_out", "stale": True,
                                                               "checked_at": checked_at.isoformat()})
            availability = steer_guards.provider_availability(self.config, NOW)
            return availability.get("claude"), list(steer_guards.healthy_rescuers(
                self.config, self.hc.states(), self.hc.transport, availability))

        self.assertEqual(ranked(now - dt.timedelta(days=30)), ("unknown", ["fresh-agent", "recovery-agent"]))
        self.assertEqual(ranked(now), ("out", ["fresh-agent"]))
        (quota / "claude.v1.json").unlink()
        self.assertEqual(steer_guards.provider_availability(self.config, NOW).get("claude"), "unknown")


class StuckAgentReplyTests(RescueFixture):
    """A reply on a stuck-agent card reaches a live helper, never the agent that cannot read it."""

    def setUp(self):
        super().setUp()
        self.terms.append({"name": "backup-agent", "address": "t6", "app": "claude", "state": "idle", "created_ms": 1})
        self.config["runtime"]["rescuers"] = ["recovery-agent", "backup-agent"]
        self.default = desk_d.OWNERS[steer_cli.LOCAL_OWNER][1]

    def row(self, name="worker"):
        return dict(self.desk.conn.execute("SELECT * FROM items WHERE alert_key=?", (f"agent:{name}:blocked",)).fetchone())

    def prompt(self):
        return self.hc.transport._deliver_local_hc.call_args.args[1]

    def command(self):
        """The `steer alert` command inside the helper's prompt, read by the real parser."""
        text = self.prompt()
        argv = shlex.split(text[text.index("steer alert "):text.index(" --send. ") + len(" --send")])
        return steer_cli.build_parser().parse_args(argv[1:])

    def test_the_asked_helper_gets_the_replies_and_so_does_its_own_update(self):
        self.stuck()
        args = self.command()
        self.assertEqual((args.target_agent, args.subject), ("recovery-agent", "worker is stuck and needs you"))
        self.tick(900)
        row = self.row()
        self.assertEqual((row["target_agent"], row["subject"]), ("recovery-agent", "worker is stuck and needs you"))
        self.assertEqual(row["body"], "worker has stopped and its work is waiting. recovery-agent was asked to help but "
                         "did not get it going within ten minutes. Reply here to tell recovery-agent what to do, or open "
                         "worker in Herdr and answer what is on its screen.")
        # The reply itself is queued for the helper, and names the stuck agent.
        self.desk.decide_item(row["code"], "steer", "skip")
        sent = self.desk.conn.execute("SELECT target_agent, prompt_text FROM deliveries ORDER BY id DESC").fetchone()
        self.assertEqual(sent["target_agent"], "recovery-agent")
        self.assertIn("worker is stuck and needs you", sent["prompt_text"])

    def test_the_helper_reports_a_question_at_once_and_never_answers_it(self):
        self.stuck()
        text = self.prompt()
        for part in ("shows a question, a choice or a permission request, do not answer it",
                     "Send the finding now rather than at the deadline", "which one you suggest",
                     "Leave out file paths, links, commands and secrets",
                     "The operator's reply comes to you. Before acting on it, read the screen again",
                     "If the question has changed, do nothing and report back",
                     "You may carry out a choice that declines or cancels",
                     "grants access, signs in or changes trust is for the operator to make in the terminal",
                     "If it clears, do not send an alert"):
            self.assertIn(part, text)

    def test_a_dead_helper_hands_replies_to_the_next_live_one(self):
        self.stuck()
        self.term("recovery-agent")["state"] = "blocked"
        self.tick(900)
        row = self.row()
        self.assertEqual(row["target_agent"], "backup-agent")
        self.assertIn("recovery-agent was asked to help", row["body"])
        self.assertIn("Reply here to tell backup-agent what to do", row["body"])

    def test_no_live_helper_keeps_the_default_and_promises_no_reply(self):
        for name in ("recovery-agent", "backup-agent"):
            self.term(name)["state"] = "error"
        self.stuck()
        self.hc.transport._deliver_local_hc.assert_not_called()
        row = self.row()
        self.assertEqual(row["target_agent"], self.default)
        self.assertEqual(row["body"], "worker has stopped and its work is waiting. No helper agent is free right now. "
                         "Please open worker in Herdr and answer what is on its screen, or restart it.")

    def test_a_stuck_helper_is_never_the_target_of_its_own_card(self):
        # hc lists it as blocked, but its own check answers idle: it must still be left out.
        self.config["runtime"]["rescuers"] = ["worker", "backup-agent"]
        lookup = self.hc.transport._verify_local_term.side_effect

        def verify(name, term, **kwargs):
            return lookup(name, {**term, "state": "idle"} if name == "worker" else term, **kwargs)

        states = {**self.hc.states(), "worker": {"state": "idle", "app": "codex", "address": "t1"}}
        self.hc.transport._verify_local_term.side_effect = verify
        self.assertEqual(steer_guards.reply_helper(self.config, states, self.hc.transport, {}, excluded={"worker"}),
                         "backup-agent")
        self.hc.transport._verify_local_term.side_effect = lookup
        self.stuck()
        row = self.row()
        self.assertEqual(row["target_agent"], "backup-agent")
        self.assertIn("normally helps the others. Reply here to tell backup-agent", row["body"])

    def test_a_helper_that_could_not_be_reached_is_not_offered(self):
        self.hc.transport._deliver_local_hc.return_value = ("error", "")
        self.stuck()
        row = self.row()
        self.assertEqual(row["target_agent"], "backup-agent")
        self.assertIn("Steer asked recovery-agent to help but could not reach it. Reply here to tell backup-agent",
                      row["body"])

    def test_live_helpers_at_their_limit_are_called_busy_not_missing(self):
        attempts = [{"at": NOW - 120 * i, "agent": f"earlier-{i}", "rescuer": name}
                    for i in range(3) for name in ("recovery-agent", "backup-agent")]
        steer_guards._meta_write(self.desk.conn, "agent_blocked", {"rescue_attempts": attempts})
        self.stuck()
        row = self.row()
        self.assertEqual(row["target_agent"], "recovery-agent")
        self.assertIn("The helper agents have been busy with other stuck agents. Reply here", row["body"])
        self.assertNotIn("No helper agent is free", row["body"])

    def test_an_unreadable_terminal_list_keeps_the_asked_helper_and_promises_nothing(self):
        self.stuck()
        steer_guards.agent_states.side_effect = lambda *_a, **_k: None
        self.tick(900)
        row = self.row()
        self.assertEqual(row["target_agent"], "recovery-agent")
        self.assertNotIn("Reply here", row["body"])

    def test_a_reopened_card_moves_to_the_second_helper(self):
        self.stuck()
        self.tick(900)
        self.assertEqual(self.row()["target_agent"], "recovery-agent")
        self.term("worker")["state"] = "idle"
        self.tick(960)
        self.assertEqual((json.loads(self.row()["alert_meta_json"])["severity"], self.row()["target_agent"]),
                         ("resolved", self.default))
        self.term("worker")["state"] = "blocked"
        self.term("recovery-agent")["state"] = "blocked"
        self.stuck_from(6000)
        self.assertEqual(self.hc.transport._deliver_local_hc.call_args.args[0], "backup-agent")
        self.tick(6900)
        row = self.row()
        self.assertEqual((json.loads(row["alert_meta_json"])["severity"], row["target_agent"]), ("watch", "backup-agent"))

    def stuck_from(self, start):
        for step in range(start, start + 301, 60):
            self.tick(step)

    def test_a_workspace_behind_the_gate_never_gets_a_local_helper(self):
        other = next(owner for owner in desk_d.OWNERS if owner != steer_cli.LOCAL_OWNER)
        self.config["system_owner"] = other
        self.config["runtime"]["single_user"] = False
        self.stuck()
        self.assertIsNone(self.command().target_agent)
        self.assertNotIn("reply comes to you", self.prompt())
        self.assertIn("Before acting on any reply, read the screen again", self.prompt())
        self.tick(900)
        row = self.row()
        self.assertEqual((row["owner"], row["target_agent"]), (other, desk_d.OWNERS[other][1]))
        self.assertNotIn("Reply here", row["body"])
        self.assertIn("Please open worker in Herdr", row["body"])


class ProviderEvidenceTests(RescueFixture):
    """Round 5 (HS498): availability reads the cache collect_pools reads, needs measured usage to call a provider
    healthy, and bounds a sign-out's observation time on both ends."""

    def availability(self, app):
        return steer_guards.provider_availability(self.config, NOW).get(app)

    def test_a_fresh_legacy_sign_out_is_read_from_the_same_cache_as_the_pools(self):
        quota = self.root / "quota"
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        steer_quota.write_cache(quota / "codex.json", {"auth_state": "signed_out", "checked_at": now, "taken_at": now,
                                                       "used_pct": 10, "remaining_fraction": 0.9})
        self.assertEqual(self.availability("codex"), "out")
        self.assertEqual(system_status.quota_cache_path(quota, "codex"), quota / "codex.json")
        steer_quota.write_cache(quota / "claude.json", {"auth_state": "signed_out", "checked_at": now})
        self.assertEqual(self.availability("claude"), "out")
        # Once a v1 cache exists both readers move to it together.
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "ok", "taken_at": now, "used_pct": 10,
                                                          "remaining_fraction": 0.9})
        self.assertEqual(system_status.quota_cache_path(quota, "codex"), quota / "codex.v1.json")
        self.assertEqual(self.availability("codex"), "ok")

    def test_healthy_requires_measured_unexpired_usage(self):
        quota = self.root / "quota"
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        steer_quota.write_cache(quota / "claude.v1.json", {"auth_state": "ok", "taken_at": now,
                                                           "accounts": {"claude-primary": {}}})
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "ok", "taken_at": now})
        self.assertEqual((self.availability("claude"), self.availability("codex")), ("unknown", "unknown"))
        # A measurement whose window already ended says nothing about the current window.
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "ok", "taken_at": now, "used_pct": 10,
                                                          "remaining_fraction": 0.9, "window_end": iso(NOW - 60)})
        self.assertEqual(self.availability("codex"), "unknown")
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "ok", "taken_at": now, "used_pct": 10,
                                                          "remaining_fraction": 0.9, "window_end": iso(NOW + 3600)})
        self.assertEqual(self.availability("codex"), "ok")
        # One spent account beside an unmeasured one is partial, never out and never ok.
        steer_quota.write_cache(quota / "claude.v1.json", {"auth_state": "ok", "taken_at": now, "accounts": {
            "claude-primary": {"remaining_fraction": 0, "limit_reached": True, "window_end": iso(NOW + 3600)},
            "claude-backup": {}}})
        self.assertEqual(self.availability("claude"), "partial")
        # An unmeasured provider is not ranked as healthy.
        self.terms.append({"name": "fresh-agent", "address": "t9", "app": "codex", "state": "idle", "created_ms": 1})
        self.config["runtime"]["rescuers"] = ["fresh-agent", "recovery-agent"]
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "ok", "taken_at": now})
        steer_quota.write_cache(quota / "claude.v1.json", {"auth_state": "ok", "taken_at": now, "accounts": {
            "claude-primary": {"remaining_fraction": 0.5, "window_end": iso(NOW + 3600)}}})
        ranked = list(steer_guards.healthy_rescuers(self.config, self.hc.states(), self.hc.transport,
                                                    steer_guards.provider_availability(self.config, NOW)))
        self.assertEqual(ranked, ["recovery-agent", "fresh-agent"])

    def test_a_future_dated_sign_out_is_no_evidence(self):
        quota = self.root / "quota"
        now = dt.datetime.now(dt.timezone.utc)

        def signed_out(at):
            steer_quota.write_cache(quota / "claude.v1.json", {"auth_state": "signed_out", "checked_at": at.isoformat()})
            return self.availability("claude")

        self.assertEqual(signed_out(now + dt.timedelta(days=1)), "unknown")
        self.assertEqual(signed_out(now + dt.timedelta(seconds=system_status.POOL_CLOCK_SKEW_SEC + 60)), "unknown")
        self.assertEqual(signed_out(now + dt.timedelta(seconds=60)), "out")  # within clock skew
        self.assertEqual(signed_out(now - dt.timedelta(seconds=steer_guards.AUTH_MAX_AGE_SEC + 60)), "unknown")
        self.assertEqual(signed_out(now), "out")

    def test_a_future_dated_pool_reading_is_stale_not_fresh(self):
        # A taken_at beyond the clock-skew bound used to clamp to age 0 and read fresh, so it could call a
        # provider healthy (or spent) on a reading that proves nothing about now.
        quota = self.root / "quota"
        now = dt.datetime.now(dt.timezone.utc)

        def codex(at, remaining):
            steer_quota.write_cache(quota / "codex.v1.json", {
                "auth_state": "ok", "taken_at": at.isoformat(), "used_pct": round(100 - remaining * 100),
                "remaining_fraction": remaining, "limit_reached": remaining == 0, "window_end": iso(NOW + 3600)})
            pool = next(p for p in system_status.collect_pools(quota, allow_bg_refresh=False, probe_jev=False)
                        if p["id"] == "codex")
            return pool["stale"], pool["age_sec"], self.availability("codex")

        skew = system_status.POOL_CLOCK_SKEW_SEC
        self.assertEqual(codex(now + dt.timedelta(days=1), 0.9), (True, None, "unknown"))
        self.assertEqual(codex(now + dt.timedelta(seconds=skew + 60), 0), (True, None, "unknown"))
        self.assertEqual(codex(now + dt.timedelta(seconds=60), 0.9), (False, 0, "ok"))  # within clock skew
        self.assertEqual(codex(now, 0), (False, 0, "out"))
        self.assertEqual(system_status._freshness((now + dt.timedelta(days=1)).isoformat()), (None, True))

    def test_sign_out_checked_now_beats_future_dated_retained_usage(self):
        # Finding 1: a sign-out keeps the previous usage's taken_at. When that usage is dated tomorrow, the later
        # of the two times was picked, the sign-out read unknown, and a signed-out rescuer stayed eligible.
        quota = self.root / "quota"
        now = dt.datetime.now(dt.timezone.utc)
        tomorrow = (now + dt.timedelta(days=1)).isoformat()
        steer_quota.write_cache(quota / "claude.v1.json", {"auth_state": "ok", "taken_at": tomorrow, "accounts": {
            "claude-primary": {"used_pct": 10, "remaining_fraction": 0.9, "window_end": iso(NOW + 3600)}}})
        steer_quota.run(mock.Mock(claude_statusline_stdin=True, write=True), self.config,
                        io.BytesIO(b'{"rate_limits_available":false}'), db_path=self.db)
        cache = json.loads((quota / "claude.v1.json").read_text())
        self.assertEqual((cache["auth_state"], cache["taken_at"]), ("signed_out", tomorrow))
        self.assertEqual(self.availability("claude"), "out")
        # The signed-out Claude rescuer is no longer eligible.
        self.assertEqual(list(steer_guards.healthy_rescuers(
            self.config, self.hc.states(), self.hc.transport, steer_guards.provider_availability(self.config, NOW))), [])
        self.assertEqual(steer_guards.auth_evidence(quota, "claude"), "signed_out")
        # A cache without checked_at still falls back to its legacy observation time.
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "signed_out", "taken_at": now.isoformat()})
        self.assertEqual(steer_guards.auth_evidence(quota, "codex"), "signed_out")
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "signed_out", "written_at": tomorrow})
        self.assertIsNone(steer_guards.auth_evidence(quota, "codex"))

    def test_operator_auth_alert_uses_rescue_auth_evidence(self):
        # Finding 2: the quota watch alerted auth:codex (and pushed) on a future-only signed_out sample that
        # rescue rightly read as unknown, and it read only the v1 file while rescue read the legacy name too.
        quota = self.root / "quota"
        config = self.config
        now = dt.datetime.now(dt.timezone.utc)
        steer_quota.write_cache(quota / "codex.v1.json", {"auth_state": "signed_out",
                                                          "checked_at": (now + dt.timedelta(days=1)).isoformat()})
        self.assertEqual(self.availability("codex"), "unknown")
        steer_guards.check_quota(config, db_path=self.db, now=NOW)
        self.assertIsNone(self.alert("auth:codex"))
        self.push.assert_not_called()
        # The same cache selection: with no v1 file, a fresh sign-out in the legacy codex.json alerts once.
        (quota / "codex.v1.json").unlink()
        steer_quota.write_cache(quota / "codex.json", {"auth_state": "signed_out", "checked_at": now.isoformat()})
        self.assertEqual(self.availability("codex"), "out")
        steer_guards.check_quota(config, db_path=self.db, now=NOW + 60)
        self.assertEqual(json.loads(self.alert("auth:codex")["alert_meta_json"])["severity"], "watch")
        self.push.assert_called_once()
        # An expired restore proves nothing either, so the open alert stays open.
        steer_quota.write_cache(quota / "codex.json", {"auth_state": "ok", "checked_at": (
            now - dt.timedelta(seconds=steer_guards.AUTH_MAX_AGE_SEC + 60)).isoformat()})
        steer_guards.check_quota(config, db_path=self.db, now=NOW + 120)
        self.assertEqual(json.loads(self.alert("auth:codex")["alert_meta_json"])["severity"], "watch")

    def test_future_dated_antigravity_reading_schedules_a_refresh(self):
        # Finding 3: _freshness marks a future-dated reading stale, but the refresh scheduler read it as fresh
        # and skipped the automatic refresh. The retry throttle still applies.
        now = dt.datetime.now(dt.timezone.utc)
        future = (now + dt.timedelta(days=1)).isoformat()
        self.assertEqual(system_status._freshness(future), (None, True))
        with mock.patch.object(system_status, "probe_antigravity_quota") as probe, \
             mock.patch.dict(system_status._AGY_STATE, {"running": False, "last_attempt": -1e9}), \
             mock.patch.dict(system_status._CACHE), \
             mock.patch.object(system_status.threading, "Thread") as thread:
            thread.return_value.start.side_effect = lambda: thread.call_args.kwargs["target"]()
            REAL_AGY_REFRESH(self.root, now.isoformat())
            thread.assert_not_called()  # a fresh reading needs no refresh
            REAL_AGY_REFRESH(self.root, future)
            self.assertEqual(probe.call_count, 1)
            REAL_AGY_REFRESH(self.root, future)
            self.assertEqual(probe.call_count, 1)  # throttled: one attempt per minute


class TransportBoundaryTests(RescueFixture):
    """Round 4 finding 1: drive the real HCTransport send path; only `hc` itself is faked, with a clock that
    advances on every hc call. A replacement worker appears during the send's own lookups."""

    def setUp(self):
        super().setUp()
        self.ms = (NOW + 300) * 1000 + 100
        self.reply = {"jsonrpc": "2.0", "id": 1, "result": {}}
        transport = desk_d.HCTransport(hc_bin="/nonexistent/hc", single_user=True, verify_local_proc=False,
                                       local_apps=["claude", "codex"])
        transport._lookup_local_term = self.hc.lookup
        transport._verify_local_term = self.hc.verify
        self.hc.transport = transport
        self.sends = []
        real_run = subprocess.run

        def run(argv, *args, **kwargs):
            if not argv or argv[0] != transport.hc_bin:
                return real_run(argv, *args, **kwargs)
            self.ms += 100
            if argv[1] == "get":
                term = next(t for t in self.terms if t["address"] == argv[2])
                return subprocess.CompletedProcess(argv, 0, json.dumps(term), "")
            self.sends.append(json.loads(kwargs["input"])["params"]["terminal"])
            # The replacement is created while terminal.send is in flight, before its reply.
            self.terms[0] = {"name": "worker", "address": "t7", "app": "codex", "state": "idle", "created_ms": self.ms}
            self.ms += 100
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.reply) + "\n", "")

        for target, name, value in ((desk_d.subprocess, "run", run),
                                    (steer_guards, "_clock_ms", lambda: self.ms)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_definite_send_failure_admits_no_successor(self):
        self.reply = {"jsonrpc": "2.0", "id": 1, "error": {"message": "gone", "data": {"kind": "not_found"}}}
        self.stuck()
        self.assertEqual(self.sends, ["t2"])
        self.assertIn("could not reach it", self.alert("agent:worker:blocked")["body"])
        self.assertNotIn("rescue_sent_ms", self.tracked()["agents"]["worker"])
        self.tick(360)
        self.assertEqual(self.tracked()["rescue_receipts"], [])
        self.assertNotEqual(json.loads(self.alert("agent:worker:blocked")["alert_meta_json"])["severity"], "resolved")

    def test_successor_must_postdate_confirmed_delivery(self):
        self.stuck()
        self.assertEqual(self.sends, ["t2"])
        replacement = self.term("worker")["created_ms"]
        self.assertGreater(self.tracked()["agents"]["worker"]["rescue_sent_ms"], replacement)
        self.tick(360)
        self.assertEqual(self.tracked()["rescue_receipts"], [])
        self.assertIsNone(self.alert("agent:worker:blocked"))
        self.terms[0] = {"name": "worker", "address": "t8", "app": "codex", "state": "idle", "created_ms": self.ms + 1}
        self.tick(420)
        self.assertEqual(self.tracked()["rescue_receipts"][-1]["outcome"], "replaced")
        self.push.assert_not_called()


class QuotaResetRegressionTests(GuardFixture):
    def test_reset_time_learned_at_equal_severity_resolves_the_alert(self):
        # HS498 finding 4: the first low reading has no reset time; the next one learns it.
        config = {"local_owner": steer_cli.LOCAL_OWNER, "runtime": {"quota_dir": str(self.root)},
                  "workspaces": [{"id": steer_cli.LOCAL_OWNER, "label": "Ops", "letter": "O", "orchestrator": "system-agent"}]}
        taken = dt.datetime.now(dt.timezone.utc).isoformat()

        def tick(offset, end):
            steer_quota.write_cache(self.root / "codex.v1.json", {
                "auth_state": "ok", "taken_at": taken, "used_pct": 95, "remaining_fraction": 0.05,
                "limit_reached": False, "window_end": end})
            steer_guards.check_quota(config, db_path=self.db, now=NOW + offset)
            return self.alert("quota:codex:weekly")

        self.assertEqual(json.loads(tick(0, None)["alert_meta_json"])["severity"], "watch")
        tick(60, iso(NOW + 600))
        watch = steer_guards._meta_read(self.desk.conn, "quota_watch")["windows"]["quota:codex:weekly"]
        self.assertEqual(watch["end"], NOW + 600)
        self.assertEqual(json.loads(tick(660, iso(NOW + 600))["alert_meta_json"])["severity"], "resolved")
        self.push.assert_not_called()  # running low needs nothing from the operator

    def test_reset_first_reported_after_it_passed_resolves_the_watch(self):
        # Round 3 finding 3: the watch opened with no known end, and the first reset time the provider
        # reports has already passed by the next tick.
        config = {"local_owner": steer_cli.LOCAL_OWNER, "runtime": {"quota_dir": str(self.root)},
                  "workspaces": [{"id": steer_cli.LOCAL_OWNER, "label": "Ops", "letter": "O", "orchestrator": "system-agent"}]}
        taken = dt.datetime.now(dt.timezone.utc).isoformat()

        def tick(offset, end):
            steer_quota.write_cache(self.root / "codex.v1.json", {
                "auth_state": "ok", "taken_at": taken, "used_pct": 95, "remaining_fraction": 0.05,
                "limit_reached": False, "window_end": end})
            steer_guards.check_quota(config, db_path=self.db, now=NOW + offset)
            return json.loads(self.alert("quota:codex:weekly")["alert_meta_json"])["severity"]

        self.assertEqual(tick(0, None), "watch")
        self.assertEqual(tick(60, iso(NOW + 30)), "resolved")
        watch = steer_guards._meta_read(self.desk.conn, "quota_watch")["windows"]["quota:codex:weekly"]
        self.assertEqual((watch["end"], watch["state"]), (NOW + 30, "ok"))
        # A later tick still reporting that past reset changes nothing.
        self.assertEqual(tick(120, iso(NOW + 30)), "resolved")
        self.push.assert_not_called()  # running low needs nothing from the operator

    def test_future_reset_reported_with_unknown_usage_still_resolves_the_watch(self):
        # Round 4 finding 3: the watch opened with no known end. The next sample reports the reset but no usage
        # (as the legacy Antigravity reader can), and then samples stop.
        config = {"local_owner": steer_cli.LOCAL_OWNER, "runtime": {"quota_dir": str(self.root)},
                  "workspaces": [{"id": steer_cli.LOCAL_OWNER, "label": "Ops", "letter": "O", "orchestrator": "system-agent"}]}
        taken = dt.datetime.now(dt.timezone.utc).isoformat()
        cache = self.root / "codex.v1.json"

        def tick(offset, **sample):
            if sample:
                steer_quota.write_cache(cache, {"auth_state": "ok", "taken_at": taken, "limit_reached": False, **sample})
            elif cache.exists():
                cache.unlink()
            steer_guards.check_quota(config, db_path=self.db, now=NOW + offset)
            return json.loads(self.alert("quota:codex:weekly")["alert_meta_json"])["severity"]

        self.assertEqual(tick(0, used_pct=95, remaining_fraction=0.05, window_end=None), "watch")
        self.assertEqual(tick(60, used_pct=None, remaining_fraction=None, window_end=iso(NOW + 600)), "watch")
        watch = steer_guards._meta_read(self.desk.conn, "quota_watch")["windows"]["quota:codex:weekly"]
        self.assertEqual(watch["end"], NOW + 600)
        self.assertEqual(tick(120), "watch")
        self.assertEqual(tick(660), "resolved")
        self.push.assert_not_called()  # running low needs nothing from the operator


def _resolver(host, port, type=0):
    if host != "images.example.org":
        raise socket.gaierror("unknown test host")
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


class _Response:
    def __init__(self, status, body=b"", location=None):
        self.status, self.body, self.location = status, body, location

    def getheader(self, name, default=None):
        return self.location if name == "Location" else default

    def read(self, amt=None):
        body, self.body = self.body, b""
        return body


class _Connection:
    def __init__(self, respond):
        self.respond, self.resp = respond, None

    def request(self, method, path, headers=None):
        self.resp = self.respond(path)

    def getresponse(self):
        return self.resp

    def close(self):
        pass


class FigureRegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_dir = Path(tmp.name)

    def fetch(self, url, respond, **options):
        return rmf.fetch_url(url, resolver=_resolver, connection_factory=lambda **_: _Connection(respond), **options)

    def test_service_worker_never_caches_api_figures(self):
        # HS503 finding 5 (server half is in test_mix_photos): /api/* is network-only in the worker.
        sw = (ROOT / "static" / "sw.js").read_text()
        start = sw.index('if (pathname.startsWith("/api/"))')
        block = sw[start:sw.index("return;\n  }", start)]
        self.assertNotIn("safeCachePut", block)
        self.assertNotIn(".put(", block)
        self.assertLess(start, sw.index("isCacheableShellPath(pathname)) {"))

    def test_picture_sources_are_bounded_and_consumed_once(self):
        # HS503 finding 6.
        calls = []
        real = rmf._image_source

        def counting(srcset):
            calls.append(srcset)
            return real(srcset)

        html = ("<p>Prose.</p><picture>" + '<source srcset="/a.png 300w">' * 5000 +
                "".join(f'<img src="/i{i}.png">' for i in range(40)) + "</picture>")
        images = []
        with mock.patch.object(rmf, "_image_source", counting):
            rmf.html_to_markdown(html, base_url="https://example.org/story", images=images)
        self.assertLessEqual(len(calls), 8 + 40)  # at most eight sources, read once, plus each img
        self.assertEqual([urlsplit(image["url"]).path for image in images[:2]], ["/a.png", "/i1.png"])

    def test_every_redirect_is_charged_against_the_image_budget(self):
        # HS503 finding 7.
        gets = []

        def respond(path):
            gets.append(path)
            if path.count("-hop") < 2:
                return _Response(302, location=path.replace(".png", "-hop.png"))
            return _Response(200, b"not an image")

        real = rmf.fetch_url

        def fetch_url(url, **options):
            return real(url, resolver=_resolver, connection_factory=lambda **_: _Connection(respond), **options)

        with mock.patch.object(rmf, "fetch_url", fetch_url), mock.patch.object(rmf, "MAX_IMAGE_REQUESTS", 5):
            images = rmf._ImagePass(self.state_dir, rmf.fetch_url)
            for index in range(4):
                self.assertIsNone(images._fetch_image(f"https://images.example.org/f{index}.png"))
        self.assertEqual(len(gets), 5)
        self.assertEqual(images.requests, 5)

    def test_unicode_paths_are_encoded_and_bad_figures_are_skipped(self):
        # HS503 finding 8.
        paths = []

        def respond(path):
            paths.append(path)
            return _Response(200, b"x")

        self.fetch("https://images.example.org/café-图.png?q=ü&r=%41", respond)
        self.assertEqual(paths, ["/caf%C3%A9-%E5%9B%BE.png?q=%C3%BC&r=%41"])
        with self.assertRaisesRegex(rmf.FetchError, "invalid Location"):
            self.fetch("https://images.example.org/a.png", lambda _path: _Response(302, location="http://[::1"))

        def fetcher(url, **_options):
            if "bad" in url:
                raise UnicodeEncodeError("ascii", "é", 0, 1, "ordinal not in range")
            return url, b"x", "image/png"

        images = rmf._ImagePass(self.state_dir, fetcher)
        self.assertIsNone(images._fetch_image("https://images.example.org/bad.png"))
        self.assertIsNone(images._fetch_image("https://images.example.org/good.png"))
        self.assertEqual(images.requests, 2)


class HerdrSkillInstallTests(unittest.TestCase):
    """Rounds 3 and 4, finding 4: the herdr-core install is a tested helper behind `steer init --herdr-skill`."""

    BODY = b"---\nname: herdr-core\n---\nUse hc.\n"

    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o022))  # group-writable dirs are refused; don't inherit a 002 umask
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "home"
        self.home.mkdir()
        self.env = steer_setup.Env(paths=steer_setup.Paths.default(home=self.home))
        self.skill = self.home / ".agents/skills/herdr-core/SKILL.md"
        patch = mock.patch.object(steer_setup, "HERDR_CORE_SKILL_SHA256", hashlib.sha256(self.BODY).hexdigest())
        patch.start()
        self.addCleanup(patch.stop)

    def install(self, cfg=None, *, body=None):
        return steer_setup.install_herdr_core_skill(self.env, cfg, fetch=lambda: self.BODY if body is None else body)

    def refused(self, pattern, cfg=None, **kwargs):
        with self.assertRaisesRegex(steer_setup.SetupError, pattern):
            self.install(cfg, **kwargs)

    def chmod_line(self, cfg):
        """The refusal's last line, as `steer error: ...` prints it: the whole command, nothing else."""
        with self.assertRaises(steer_setup.SetupError) as caught:
            self.install(cfg)
        message = str(caught.exception)
        last = f"steer error: {message}\n".splitlines()[-1]
        self.assertTrue(last.startswith("chmod "), message)
        return message, last

    def run_verbatim(self, line):
        subprocess.run(line, shell=True, check=True, cwd=self.home)

    def test_clean_install_then_identical_install_is_a_no_op(self):
        self.assertEqual([s["action"] for s in self.install()], ["created"])
        self.assertEqual(self.skill.read_bytes(), self.BODY)
        self.assertEqual(stat.S_IMODE(self.skill.stat().st_mode), 0o644)
        before = self.skill.stat()
        os.utime(self.skill, ns=(1_000_000_000, 1_000_000_000))
        self.assertEqual([s["action"] for s in self.install()], ["kept"])
        after = self.skill.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, 1_000_000_000))
        self.assertEqual(steer_setup.check_herdr_core_skill(self.env, None)["status"], "pass")
        self.assertTrue(steer_cli.build_parser().parse_args(["init", "--herdr-skill"]).herdr_skill)

    def test_differing_user_skill_is_refused_and_kept(self):
        self.skill.parent.mkdir(parents=True)
        self.skill.write_bytes(b"my own herdr-core skill\n")
        self.refused("differs")
        self.assertEqual(self.skill.read_bytes(), b"my own herdr-core skill\n")
        (self.skill.parent / "notes.md").write_bytes(b"x")
        self.refused("holds other files")

    def test_symlinked_destinations_are_refused_and_never_written_through(self):
        elsewhere = self.home / "dotfiles"
        elsewhere.mkdir()
        (elsewhere / "SKILL.md").write_bytes(b"dotfiles skill\n")
        skills = self.skill.parent.parent
        skills.parent.mkdir(parents=True)
        cases = (("skills", skills, elsewhere), ("dir", self.skill.parent, elsewhere),
                 ("file", self.skill, elsewhere / "SKILL.md"))
        for kind, link, target in cases:
            with self.subTest(kind=kind):
                if kind == "dir":
                    skills.unlink()
                    skills.mkdir()
                if kind == "file":
                    self.skill.parent.unlink()
                    self.skill.parent.mkdir()
                link.symlink_to(target)
                self.refused("symlink")
                self.assertEqual((elsewhere / "SKILL.md").read_bytes(), b"dotfiles skill\n")
                self.assertEqual(sorted(p.name for p in elsewhere.iterdir()), ["SKILL.md"])

    def test_hash_mismatch_installs_nothing(self):
        self.refused("hash mismatch", body=b"tampered\n")
        self.assertFalse(self.skill.parent.parent.exists())

    def test_preflight_refuses_before_any_write(self):
        # The second dir holds a different skill, so the first, clean dir must not be written either.
        other = self.home / ".claude/skills/herdr-core/SKILL.md"
        other.parent.mkdir(parents=True)
        other.write_bytes(b"different\n")
        self.refused("differs", {"runtime": {"skills_dirs": ["~/.agents/skills", "~/.claude/skills"]}})
        self.assertFalse(self.skill.parent.parent.exists())
        self.assertEqual(other.read_bytes(), b"different\n")

    def test_targets_include_runtime_skills_dir_as_doctor_does(self):
        # Round 4 finding 4: runtime.skills_dir is a target, as it is for doctor.
        cfg = {"runtime": {"skills_dirs": ["~/.agents/skills"], "skills_dir": "~/.claude/skills"}}
        self.assertEqual([s["detail"] for s in self.install(cfg)],
                         ["~/.agents/skills/herdr-core/SKILL.md (pinned)", "~/.claude/skills/herdr-core/SKILL.md (pinned)"])
        self.assertEqual((self.home / ".claude/skills/herdr-core/SKILL.md").read_bytes(), self.BODY)
        self.assertEqual(steer_setup.check_herdr_core_skill(self.env, cfg)["status"], "pass")

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_group_writable_refusal_prints_one_chmod_line_for_every_folder_found(self):
        # HS665 item 6: Ubuntu's default 0775 folders are still refused, and the refusal names them all in one
        # exact command; running that command lets the same install through.
        cfg = {"runtime": {"skills_dirs": ["~/.agents/skills", "~/.claude/skills"]}}
        home = Path(os.path.realpath(self.home))
        loose = [home / ".agents", home / ".agents/skills", home / ".claude/skills"]
        (home / ".claude").mkdir()
        for path in loose:
            path.mkdir(exist_ok=True)
            path.chmod(0o775)
            self.addCleanup(path.chmod, 0o755)
        message, line = self.chmod_line(cfg)
        self.assertIn("writable by other users; nothing installed", message)
        self.assertEqual(line, "chmod g-w " + " ".join(shlex.quote(str(path)) for path in loose))
        self.assertFalse(self.skill.parent.exists())
        self.run_verbatim(line)
        self.assertEqual([s["action"] for s in self.install(cfg)], ["created", "created"])
        # A world-writable folder needs go-w, and a sticky ancestor is not listed (custody accepts it).
        (home / "shared").mkdir()
        (home / "shared").chmod(0o1777)
        (home / "shared/skills").mkdir()
        (home / "shared/skills").chmod(0o777)
        self.addCleanup((home / "shared/skills").chmod, 0o755)
        self.addCleanup((home / "shared").chmod, 0o755)
        _, line = self.chmod_line({"runtime": {"skills_dir": "~/shared/skills"}})
        self.assertEqual(line, "chmod go-w " + shlex.quote(str(home / "shared/skills")))

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_chmod_line_names_only_folders_of_targets_the_installer_would_accept(self):
        # HS665 security hold 3: a '..' target, a relative one and one through a symlink are refused by the
        # installer whatever their modes, so the line must not touch their folders.
        home = Path(os.path.realpath(self.home))
        for path in (home / "ordinary", home / "collaboration", home / "real", home / "real/skills", home / "rel"):
            path.mkdir()
        (home / "linked").symlink_to(home / "real")
        valid = [home / ".agents", home / ".agents/skills"]
        for path in valid:
            path.mkdir(exist_ok=True)
        for path in (*valid, home / "collaboration", home / "real", home / "real/skills"):
            path.chmod(0o775)
            self.addCleanup(path.chmod, 0o755)
        cfg = {"runtime": {"skills_dirs": ["~/.agents/skills", "~/ordinary/../collaboration", "rel/skills",
                                           "~/linked/skills"]}}
        _, line = self.chmod_line(cfg)
        self.assertEqual(line, "chmod g-w " + " ".join(shlex.quote(str(path)) for path in valid))
        for refused in ("~/ordinary/../collaboration", "rel/skills", "~/linked/skills"):
            with self.subTest(refused=refused):
                self.refused("not an absolute path|symlink", {"runtime": {"skills_dir": refused}})
        self.assertEqual(steer_setup._writable_dirs(
            [home / "ordinary/../collaboration", Path("rel/skills"), home / "linked/skills"], self.home, os.getuid()),
            ([], []))
        self.assertEqual(stat.S_IMODE((home / "collaboration").stat().st_mode), 0o775)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_chmod_line_skips_a_destination_whose_contents_would_still_be_refused(self):
        # HS665 round 2: a 0775 folder that already holds a different herdr-core skill would be refused after
        # the chmod too, so it adds no operand and its permissions stay; the refusal says what blocks it.
        home = Path(os.path.realpath(self.home))
        collab = home / "collab/skills"
        (collab / "herdr-core").mkdir(parents=True)
        (collab / "herdr-core/SKILL.md").write_bytes(b"a colleague's own skill\n")
        pinned = home / "pinned/skills"
        (pinned / "herdr-core").mkdir(parents=True)
        (pinned / "herdr-core/SKILL.md").write_bytes(self.BODY)
        empty = home / ".agents/skills"
        (empty / "herdr-core").mkdir(parents=True)
        for path in (home / "collab", collab, home / "pinned", pinned, empty):
            path.chmod(0o775)
            self.addCleanup(path.chmod, 0o755)
        cfg = {"runtime": {"skills_dirs": ["~/collab/skills", "~/pinned/skills", "~/.agents/skills"]}}
        message, line = self.chmod_line(cfg)
        # The diagnostic comes first, on the lines before; the last line is the command and only the command.
        head = message.splitlines()[:-1]
        self.assertIn("A chmod will not help: ~/collab/skills/herdr-core/SKILL.md differs from the pinned file",
                      "\n".join(head))
        ok = [home / "pinned", pinned, empty]
        self.assertEqual(line, "chmod g-w " + " ".join(shlex.quote(str(path)) for path in ok))
        self.assertEqual(stat.S_IMODE(collab.stat().st_mode), 0o775)
        self.run_verbatim(line)
        # The empty and pinned targets now pass custody; the collab one is refused for its own skill, unchanged.
        self.refused("collab.*writable by other users", cfg)
        self.assertEqual(self.install({"runtime": {"skills_dirs": ["~/pinned/skills", "~/.agents/skills"]}})[0]["action"], "kept")
        self.assertEqual((collab / "herdr-core/SKILL.md").read_bytes(), b"a colleague's own skill\n")

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_chmod_last_line_runs_verbatim_with_spaces_and_quotes_in_folder_names(self):
        odd = Path(os.path.realpath(self.home)) / "team's skills; rm -rf x"
        odd.mkdir()
        odd.chmod(0o775)
        self.addCleanup(odd.chmod, 0o755)
        cfg = {"runtime": {"skills_dir": str(odd)}}
        _, line = self.chmod_line(cfg)
        self.run_verbatim(line)
        self.assertEqual(stat.S_IMODE(odd.stat().st_mode), 0o755)
        self.assertEqual([s["action"] for s in self.install(cfg)], ["created"])

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_ancestor_custody_and_permissions_are_checked(self):
        # Round 4 finding 4: a non-sticky directory other users can write, anywhere on the way, is refused.
        shared = self.home / "shared"
        shared.mkdir()
        shared.chmod(0o777)
        self.addCleanup(shared.chmod, 0o755)
        cfg = {"runtime": {"skills_dir": str(shared / "agents/skills")}}
        self.refused("writable by other users", cfg)
        self.assertEqual(list(shared.iterdir()), [])
        shared.chmod(0o1777)  # sticky, like /tmp: others cannot replace what we create inside it
        self.install(cfg)
        self.assertEqual((shared / "agents/skills/herdr-core/SKILL.md").read_bytes(), self.BODY)
        # The skill dir itself must be ours alone, sticky or not.
        (shared / "agents/skills").chmod(0o1777)
        self.addCleanup((shared / "agents/skills").chmod, 0o755)
        self.refused("writable by other users", cfg)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_a_failed_directory_listing_fails_instead_of_reading_as_empty(self):
        # Round 4 finding 4: `ls -A` failing used to read as an empty dir and then cp overwrote SKILL.md.
        self.skill.parent.mkdir(parents=True)
        self.skill.write_bytes(b"my own herdr-core skill\n")
        self.skill.parent.chmod(0o300)
        self.addCleanup(self.skill.parent.chmod, 0o755)
        self.refused("unreadable")
        self.skill.parent.chmod(0o755)
        self.assertEqual(self.skill.read_bytes(), b"my own herdr-core skill\n")
        with mock.patch.object(steer_setup.os, "listdir", side_effect=OSError(5, "Input/output error")):
            self.refused("cannot list")
        self.assertEqual(self.skill.read_bytes(), b"my own herdr-core skill\n")

    def test_a_destination_that_appears_mid_install_is_never_overwritten(self):
        # Round 4 finding 4: publish is an exclusive link of a verified temp file, never a clobbering copy.
        real = steer_setup._write_skill_temp

        def racing(sfd, body):
            name = real(sfd, body)
            self.skill.write_bytes(b"raced in\n")
            return name

        with mock.patch.object(steer_setup, "_write_skill_temp", racing):
            self.refused("appeared during install")
        self.assertEqual(self.skill.read_bytes(), b"raced in\n")
        self.assertEqual(sorted(p.name for p in self.skill.parent.iterdir()), ["SKILL.md"])

    def test_a_failed_write_leaves_no_partial_skill(self):
        with mock.patch.object(steer_setup.os, "fsync", side_effect=OSError(28, "No space left on device")):
            self.refused("install into .* failed")
        self.assertEqual(list(self.skill.parent.iterdir()), [])

    def test_a_symlinked_ancestor_under_home_is_refused(self):
        # Round 5 finding 4: ~/.agents -> elsewhere redirected the install because ancestors were resolved.
        elsewhere = self.home / "dotfiles"
        (elsewhere / "skills").mkdir(parents=True)
        (self.home / ".agents").symlink_to(elsewhere)
        self.refused("symlink")
        self.assertEqual(list((elsewhere / "skills").iterdir()), [])
        # The same deeper down, and through an absolute path under HOME.
        (self.home / "real").mkdir()
        (self.home / "cfg").symlink_to(self.home / "real")
        for skills_dir in ("~/cfg/agents/skills", str(self.home / "cfg/agents/skills")):
            with self.subTest(skills_dir=skills_dir):
                self.refused("symlink", {"runtime": {"skills_dir": skills_dir}})
                self.assertEqual(list((self.home / "real").iterdir()), [])
        self.refused(r"without '\.\.'", {"runtime": {"skills_dir": "~/x/../.agents/skills"}})

    def test_a_symlinked_home_itself_still_works(self):
        link = self.home.parent / "home-link"
        link.symlink_to(self.home)
        env = steer_setup.Env(paths=steer_setup.Paths.default(home=link))
        steps = steer_setup.install_herdr_core_skill(env, None, fetch=lambda: self.BODY)
        self.assertEqual([s["action"] for s in steps], ["created"])
        self.assertEqual(self.skill.read_bytes(), self.BODY)

    def test_a_pinned_skill_others_can_write_is_refused_not_kept(self):
        # Round 5 finding 5: a mode-0666 pinned SKILL.md was reported "kept" on its hash alone.
        self.install()
        for mode in (0o666, 0o664, 0o646):
            with self.subTest(mode=oct(mode)):
                self.skill.chmod(mode)
                self.refused("SKILL.md is writable by other users")
                self.assertEqual(stat.S_IMODE(self.skill.stat().st_mode), mode)
        self.skill.chmod(0o644)
        self.assertEqual([s["action"] for s in self.install()], ["kept"])

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_any_group_write_is_refused(self):
        # Round 5 finding 6: a group-writable dir was accepted when gr_mem looked private, though other users
        # can share that group as their primary GID. Any group write on the configured path is refused.
        skills = self.skill.parent.parent
        skills.mkdir(parents=True)
        for path in (skills, skills.parent, self.home):
            with self.subTest(path=path.name):
                path.chmod(0o775)
                self.addCleanup(path.chmod, 0o755)
                self.refused("writable by other users")
                path.chmod(0o755)
                self.assertFalse(self.skill.parent.exists())
        self.install()
        self.skill.parent.chmod(0o775)
        self.addCleanup(self.skill.parent.chmod, 0o755)
        self.refused("writable by other users")

    def test_a_write_phase_failure_keeps_earlier_dirs_and_a_rerun_finishes(self):
        # Round 5 finding 7: the preflight writes nothing, but a write-phase failure can leave earlier dirs
        # installed. Re-running keeps them and finishes; herdr.md tells the operator so.
        cfg = {"runtime": {"skills_dirs": ["~/.agents/skills", "~/.claude/skills"]}}
        real, calls = steer_setup._write_skill_temp, []

        def second_fails(sfd, body):
            calls.append(1)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            return real(sfd, body)

        with mock.patch.object(steer_setup, "_write_skill_temp", second_fails):
            self.refused("install into .* failed", cfg)
        self.assertEqual(self.skill.read_bytes(), self.BODY)
        self.assertEqual(list((self.home / ".claude/skills/herdr-core").iterdir()), [])
        self.assertEqual([s["action"] for s in self.install(cfg)], ["kept", "created"])
        doc = (ROOT / "skills/steer-setup/references/herdr.md").read_text(encoding="utf-8")
        self.assertNotIn("any refusal leaves every dir as it was", doc)
        self.assertIn("A preflight refusal", doc)
        self.assertIn("can leave the dirs before it installed", doc)
        self.assertIn("re-run", doc)
        self.assertIn("by hand", doc)


if __name__ == "__main__":
    unittest.main()
