"""Scoped optional readiness: steer_readiness, steer doctor --expect, and the shared release import closure."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import preset_runner
import steer_cli
import steer_presets
import steer_readiness as rd
import steer_setup
import user_playbooks
from test_steer_setup import SetupTestBase, _by_id, _doctor_args, _proc

UTC = dt.timezone.utc


def ts(*args):
    return dt.datetime(*args, tzinfo=UTC).timestamp()


def iso(value):
    return dt.datetime.fromtimestamp(value, UTC).isoformat()


# Wednesday 9 December 2026, 12:00 UTC. Sunday the 6th is the latest Sunday; Monday the 7th the latest Monday.
NOW = ts(2026, 12, 9, 12)
WEEKLY = "0 18 * * 0"
SUNDAY = ts(2026, 12, 6, 18)
CONFIG = {"local_owner": "ops", "system_owner": "ops", "runtime": {},
          "workspaces": [{"id": "ops", "label": "Ops", "orchestrator": "ops-orchestrator"}]}


class ScheduleTests(unittest.TestCase):
    def test_occurrences_follow_the_cron_in_its_zone(self):
        self.assertEqual(rd.occurrences_before(WEEKLY, "UTC", NOW, 2), [SUNDAY, ts(2026, 11, 29, 18)])
        self.assertEqual(rd.next_occurrence(WEEKLY, "UTC", NOW), ts(2026, 12, 13, 18))
        self.assertEqual(rd.occurrences_before("* * * * *", "UTC", NOW + 30, 2), [NOW, NOW - 60])
        # 1 November 2026: 01:30 happens twice in Los Angeles, and both are due times.
        both = rd.occurrences_before("30 1 * * *", "America/Los_Angeles", ts(2026, 11, 1, 12), 2)
        self.assertEqual(both, [ts(2026, 11, 1, 9, 30), ts(2026, 11, 1, 8, 30)])
        # 8 March 2026: 02:30 never happens there, so that day has no due time.
        self.assertEqual(rd.occurrences_before("30 2 8 3 *", "America/Los_Angeles", ts(2026, 3, 9), 1)[0],
                         ts(2025, 3, 8, 10, 30))

    def test_preset_schedule_agrees_with_the_runner(self):
        entry = {"enabled": True, "slot": "mon_0800", "updated_at": None}
        for spec in steer_presets.PRESET_SPECS:
            with self.subTest(preset=spec["id"]):
                sched = preset_runner.schedule(spec, {**entry, "slot": spec["default_slot"]}, "America/Los_Angeles")
                if spec.get("read_only"):
                    self.assertIsNone(sched)
                    continue
                at = NOW - 14 * 86400
                for _ in range(3):
                    at = rd.next_occurrence(*sched, at)
                    self.assertIsNotNone(preset_runner.due_slot(spec, {**entry, "slot": spec["default_slot"]},
                                                                "America/Los_Angeles", at))
                    if sched[0] != "* * * * *":
                        self.assertIsNone(preset_runner.due_slot(spec, {**entry, "slot": spec["default_slot"]},
                                                                 "America/Los_Angeles", at - 60))


class AssessJobTests(unittest.TestCase):
    def job(self, receipt=None, changed_at=ts(2026, 11, 1), now=NOW, schedule=WEEKLY):
        return rd.assess_job(schedule=schedule, zone="UTC", receipt=receipt or {}, changed_at=changed_at, now=now)

    def test_absent_receipt_after_a_due_time_is_overdue(self):
        r = self.job()
        self.assertEqual((r.state, r.due_at, r.last_outcome), ("overdue", "2026-12-06T18:00:00Z", "never run"))
        self.assertTrue(r.blocks())

    def test_set_after_the_latest_due_time_awaits_its_first_due_run(self):
        r = self.job(changed_at=ts(2026, 12, 7))
        self.assertEqual((r.state, r.due_at), ("awaiting", "2026-12-13T18:00:00Z"))
        self.assertFalse(r.blocks())
        # Still awaiting inside the grace after the first due time; overdue once the grace has passed unproven.
        self.assertEqual(self.job(changed_at=ts(2026, 12, 7), now=ts(2026, 12, 13, 18, 10)).state, "awaiting")
        self.assertEqual(self.job(changed_at=ts(2026, 12, 7), now=ts(2026, 12, 13, 18, 16)).state, "overdue")

    def test_a_run_before_the_change_never_proves_the_new_setting(self):
        receipt = {"status": "checked", "last_result": "checked", "last_run_at": iso(NOW - 120),
                   "last_useful_at": iso(NOW - 120)}
        minute = dict(schedule="* * * * *", receipt=receipt)
        self.assertEqual(self.job(**minute, changed_at=NOW - 3600).state, "verified")
        self.assertEqual(self.job(**minute, changed_at=NOW - 60).state, "awaiting")
        fresh = {**receipt, "last_run_at": iso(NOW - 30), "last_useful_at": iso(NOW - 30)}
        self.assertEqual(self.job(schedule="* * * * *", receipt=fresh, changed_at=NOW - 60).state, "verified")

    def test_only_a_useful_run_since_the_latest_due_time_verifies(self):
        quiet = {"status": "quiet", "last_result": "quiet"}
        r = self.job({**quiet, "last_run_at": iso(SUNDAY + 60), "last_useful_at": iso(SUNDAY + 60)})
        self.assertEqual((r.state, r.age_seconds), ("verified", int(NOW - SUNDAY - 60)))
        old = self.job({**quiet, "last_run_at": iso(SUNDAY - 7 * 86400), "last_useful_at": iso(SUNDAY - 7 * 86400)})
        self.assertEqual(old.state, "overdue", "an old quiet result cannot prove this week's run")

    def test_minute_job_is_stale_after_three_minutes(self):
        receipt = lambda age: {"status": "checked", "last_result": "checked", "last_run_at": iso(NOW - age),
                               "last_useful_at": iso(NOW - age)}
        self.assertEqual(self.job(receipt(100), schedule="* * * * *").state, "verified")
        self.assertEqual(self.job(receipt(600), schedule="* * * * *").state, "overdue")

    def test_interrupted_in_flight_and_failed_runs(self):
        running = {"status": "running", "last_result": None}
        self.assertEqual(self.job({**running, "last_run_at": iso(SUNDAY)}).state, "interrupted")
        self.assertEqual(self.job({**running, "last_run_at": "not a time"}).state, "interrupted")
        in_flight = self.job({**running, "last_run_at": iso(SUNDAY + 1200)}, now=SUNDAY + 1500)
        self.assertEqual(in_flight.state, "pending")
        self.assertFalse(in_flight.blocks())
        queued = self.job({"status": "busy", "last_result": "queued", "last_run_at": iso(SUNDAY + 60)})
        self.assertEqual(queued.state, "pending")
        failed = self.job({"status": "ambiguous", "last_result": "uncertain", "last_run_at": iso(SUNDAY + 60)})
        self.assertEqual((failed.state, failed.last_outcome), ("failed", "uncertain"))

    def test_change_time_after_now_is_ignored(self):
        self.assertEqual(self.job(changed_at=NOW + 86400).state, "overdue")

    def test_a_failed_run_after_the_useful_one_is_never_verified(self):
        # Minute job: useful 100 s ago, then a run 30 s ago that failed. The newest run decides.
        receipt = {"status": "error", "last_result": "error", "last_run_at": iso(NOW - 30), "last_useful_at": iso(NOW - 100)}
        r = self.job(receipt, schedule="* * * * *")
        self.assertEqual((r.state, r.last_outcome), ("failed", "error"))
        self.assertTrue(r.blocks())
        ambiguous = {**receipt, "status": "ambiguous", "last_result": "uncertain"}
        self.assertEqual(self.job(ambiguous, schedule="* * * * *").state, "failed")
        # A run still in flight after a useful one keeps the useful proof.
        running = {"status": "running", "last_result": None, "last_run_at": iso(NOW - 30), "last_useful_at": iso(NOW - 100)}
        self.assertEqual(self.job(running, schedule="* * * * *").state, "verified")
        # The useful run is the newest run: verified.
        useful = {"status": "checked", "last_result": "checked", "last_run_at": iso(NOW - 30), "last_useful_at": iso(NOW - 30)}
        self.assertEqual(self.job(useful, schedule="* * * * *").state, "verified")

    def test_receipt_times_in_the_future_fail(self):
        tomorrow = NOW + 86400
        running = self.job({"status": "running", "last_result": None, "last_run_at": iso(tomorrow)})
        self.assertEqual(running.state, "failed")
        self.assertTrue(running.blocks(), "a run dated tomorrow is never a nonblocking pending run")
        queued = self.job({"status": "busy", "last_result": "queued", "last_run_at": iso(tomorrow)})
        self.assertEqual(queued.state, "failed")
        useful = self.job({"status": "quiet", "last_result": "quiet", "last_run_at": iso(tomorrow),
                           "last_useful_at": iso(tomorrow)})
        self.assertEqual(useful.state, "failed")
        self.assertIn("future", useful.detail)
        # Inside the allowed clock skew it is still an ordinary receipt.
        near = self.job({"status": "quiet", "last_result": "quiet", "last_run_at": iso(NOW + 60), "last_useful_at": iso(NOW + 60)})
        self.assertEqual(near.state, "verified")

    def test_a_sparse_schedule_owes_the_due_time_it_missed_years_ago(self):
        leap = "0 12 29 2 *"
        r = self.job(schedule=leap, changed_at=ts(2023, 1, 15), now=ts(2026, 12, 9))
        self.assertEqual((r.state, r.due_at), ("overdue", "2024-02-29T12:00:00Z"))
        self.assertTrue(r.blocks())
        later = self.job(schedule=leap, changed_at=ts(2024, 3, 1), now=ts(2026, 12, 9))
        self.assertEqual((later.state, later.due_at), ("awaiting", "2028-02-29T12:00:00Z"))
        proved = self.job({"status": "quiet", "last_result": "quiet", "last_run_at": iso(ts(2024, 2, 29, 12, 1)),
                           "last_useful_at": iso(ts(2024, 2, 29, 12, 1))}, schedule=leap, changed_at=ts(2023, 1, 15),
                          now=ts(2026, 12, 9))
        self.assertEqual(proved.state, "verified")
        # No floor at all: the newest due time ever is owed.
        self.assertEqual(self.job(schedule=leap, changed_at=None, now=ts(2026, 12, 9)).due_at, "2024-02-29T12:00:00Z")


class AssessSampleTests(unittest.TestCase):
    def sample(self, **kw):
        return rd.assess_sample(**{"present": True, "taken_at": iso(NOW - 60), "now": NOW, "max_age": 1800, **kw})

    def test_absent_stale_failed_and_verified(self):
        self.assertEqual(self.sample(present=False).state, "absent")
        self.assertEqual(self.sample(taken_at=iso(NOW - 3600)).state, "stale")
        self.assertEqual(self.sample(taken_at="yesterday").state, "stale")
        self.assertEqual(self.sample(stale_flag=True).state, "stale")
        self.assertEqual(self.sample(ok=False, problem="auth_state=signed_out").detail, "auth_state=signed_out")
        self.assertEqual(self.sample().state, "verified")


class DoctorReadinessTests(unittest.TestCase):
    """check_optional_readiness over a real Desk database, a Playbooks file and quota samples."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="steer-readiness-test-", dir=Path.home())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "desk.db"
        self.toml = self.root / "playbooks.toml"
        bundled = self.root / "bundled-skills"
        (bundled / "catch-up").mkdir(parents=True, mode=0o700)
        bundled.chmod(0o700)
        (bundled / "catch-up/SKILL.md").write_text("# catch-up\n")
        (bundled / "catch-up/SKILL.md").chmod(0o600)
        for patcher in (mock.patch.object(steer_presets, "BUNDLED_SKILLS_DIR", bundled),
                        mock.patch.dict(os.environ, STEER_PLAYBOOKS_PATH=str(self.toml)),
                        mock.patch.object(steer_presets, "preset_timezone", return_value="UTC"),
                        mock.patch.object(steer_setup, "check_routes", return_value=[])):
            patcher.start()
            self.addCleanup(patcher.stop)
        daemon = desk_d.DeskDaemon(self.db, now_fn=lambda: dt.datetime.fromtimestamp(ts(2026, 11, 1), UTC))
        for pid in steer_presets.PRESET_IDS:
            if not steer_presets.SPECS_BY_ID[pid].get("read_only"):
                daemon.set_routine_preset(pid, {"enabled": False})
        daemon.set_routine_preset("patch-check", {"enabled": True, "slot": "mon_0800"})
        with daemon.conn:
            daemon.conn.execute("UPDATE meta SET value=? WHERE key=?", (iso(ts(2026, 10, 1)), rd.INSTALLED_SINCE_META_KEY))
        self.daemon = daemon
        self.addCleanup(lambda: daemon.close())
        self.env = steer_setup.Env(steer_setup.Paths(home=self.root, state_dir=self.root, repo_dir=ROOT))

    def save_preset_run(self, receipt):
        with self.daemon.conn:
            preset_runner.save_runs(self.daemon.conn, {"patch-check": receipt})

    def write_playbook(self, receipt=None, enabled=True):
        self.toml.write_text('[playbooks.weekly-review]\ntitle = "Weekly review"\nschedule = "0 18 * * 0"\n'
                             f'skill = "catch-up"\nenabled = {str(enabled).lower()}\n')
        self.toml.chmod(0o600)
        os.utime(self.toml, (ts(2026, 11, 1), ts(2026, 11, 1)))
        if receipt is not None:
            self.save_playbook_receipt(receipt)

    def save_playbook_receipt(self, receipt):
        """A receipt as the runner writes it: bound to the definition in the file now."""
        spec, = user_playbooks.load(CONFIG)
        with self.daemon.conn:
            user_playbooks.save_runs(self.daemon.conn, {"weekly-review": {
                "definition": user_playbooks.definition_digest(spec), **receipt}})

    def write_quota(self, provider, age, auth="ok"):
        (self.root / "quota").mkdir(exist_ok=True)
        (self.root / f"quota/{provider}.v1.json").write_text(json.dumps({"taken_at": iso(NOW - age), "auth_state": auth}))

    def readiness(self, expect=None, now=NOW):
        # The database and its write-ahead log; a reader may touch the shared-memory index, never these.
        before = {p.name: p.read_bytes() for p in self.root.glob("desk.db*") if not p.name.endswith("-shm")}
        boom = AssertionError("doctor claimed, ran or queued a job")
        with mock.patch.object(preset_runner, "tick", side_effect=boom), \
                mock.patch.object(preset_runner, "execute", side_effect=boom), \
                mock.patch.object(user_playbooks, "tick", side_effect=boom), \
                mock.patch.object(desk_d, "enqueue_scheduled_wake", side_effect=boom), \
                mock.patch.object(preset_runner, "save_runs", side_effect=boom), \
                mock.patch.object(user_playbooks, "save_runs", side_effect=boom):
            rows = steer_setup.check_optional_readiness(self.env, CONFIG, now=now, expect=expect)
        after = {p.name: p.read_bytes() for p in self.root.glob("desk.db*") if not p.name.endswith("-shm")}
        self.assertEqual(after, before, "doctor wrote to the database")
        return {row["id"]: row for row in rows}

    def test_default_mode_reports_everything_and_only_verified_passes(self):
        rows = self.readiness()
        self.assertEqual((rows["quota.codex"]["status"], rows["quota.codex"]["state"]), ("warn", "absent"))
        self.assertEqual(rows["host-updates.freshness"]["status"], "warn")
        self.assertEqual((rows["preset.patch-check"]["status"], rows["preset.patch-check"]["state"]), ("warn", "overdue"))
        self.assertFalse(rows["preset.patch-check"]["required"])

    def test_enabled_presets_are_required_once_scoped(self):
        cases = {
            "absent receipt": (None, "overdue", "fail"),
            "old quiet result": ({"status": "quiet", "last_result": "quiet", "last_run_at": iso(ts(2026, 11, 30, 8)),
                                  "last_useful_at": iso(ts(2026, 11, 30, 8))}, "overdue", "fail"),
            "verified": ({"status": "quiet", "last_result": "quiet", "last_run_at": iso(ts(2026, 12, 7, 8)),
                          "last_useful_at": iso(ts(2026, 12, 7, 8))}, "verified", "pass"),
            "interrupted": ({"status": "running", "last_run_at": iso(ts(2026, 12, 7, 8))}, "interrupted", "fail"),
            "failed": ({"status": "error", "last_result": "error", "last_run_at": iso(ts(2026, 12, 7, 8))}, "failed", "fail"),
        }
        for label, (receipt, state, status) in cases.items():
            with self.subTest(fixture=label):
                if receipt is not None:
                    self.save_preset_run(receipt)
                row = self.readiness(expect=[])["preset.patch-check"]
                self.assertEqual((row["state"], row["status"], row["required"]), (state, status, True))
                self.assertEqual(row["setting"], "enabled; due 0 8 * * 1 (UTC)")

    def test_first_due_run_after_enabling_is_awaited_not_failed(self):
        self.daemon.now_fn = lambda: dt.datetime.fromtimestamp(ts(2026, 12, 8), UTC)
        self.daemon.set_routine_preset("patch-check", {"enabled": True, "slot": "mon_0800"})
        row = self.readiness(expect=[])["preset.patch-check"]
        self.assertEqual((row["state"], row["status"], row["due_at"]), ("awaiting", "warn", "2026-12-14T08:00:00Z"))

    def test_playbooks_from_toml_are_judged_by_their_schedule(self):
        self.write_playbook()
        self.runner_tick(ts(2026, 11, 1, 0, 5))  # the runner has seen these settings, so their receipts count
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["state"], "overdue")
        self.write_playbook({"status": "woken", "last_result": "woken", "last_run_at": iso(SUNDAY - 7 * 86400),
                             "last_useful_at": iso(SUNDAY - 7 * 86400)})
        row = self.readiness(expect=[])["playbook.weekly-review"]
        self.assertEqual((row["state"], row["status"]), ("overdue", "fail"), "last week's wake cannot prove this week")
        self.write_playbook({"status": "running", "last_run_at": iso(SUNDAY)})
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["state"], "interrupted")
        self.write_playbook({"status": "woken", "last_result": "woken", "last_run_at": iso(SUNDAY + 60),
                             "last_useful_at": iso(SUNDAY + 60)})
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["status"], "pass")

    def test_collectors_skip_when_absent_and_unexpected(self):
        rows = self.readiness(expect=[])
        self.assertNotIn("quota.codex", rows)
        self.assertNotIn("host-updates.freshness", rows)
        rows = self.readiness(expect=["quota.codex", "host-updates.freshness"])
        self.assertEqual((rows["quota.codex"]["status"], rows["quota.codex"]["state"]), ("fail", "absent"))
        self.assertEqual(rows["host-updates.freshness"]["status"], "fail")
        self.write_quota("claude", 7200)
        self.write_quota("codex", 7200)
        rows = self.readiness(expect=["quota.codex"])
        self.assertEqual((rows["quota.claude"]["status"], rows["quota.claude"]["state"]), ("warn", "stale"),
                         "a present but broken collector is still reported")
        self.assertEqual((rows["quota.codex"]["status"], rows["quota.codex"]["state"]), ("fail", "stale"))
        self.write_quota("codex", 60, auth="signed_out")
        self.assertEqual(self.readiness(expect=["quota.codex"])["quota.codex"]["state"], "failed")
        self.write_quota("codex", 60)
        self.assertEqual(self.readiness(expect=["quota.codex"])["quota.codex"]["status"], "pass")

    def test_expected_but_disabled_capabilities_fail(self):
        self.write_playbook(enabled=False)
        rows = self.readiness(expect=["preset.host-pressure", "playbook.weekly-review", "playbook.not-there"])
        for cid in ("preset.host-pressure", "playbook.weekly-review", "playbook.not-there"):
            with self.subTest(check=cid):
                self.assertEqual((rows[cid]["status"], rows[cid]["state"], rows[cid]["required"]), ("fail", "absent", True))

    def runner_tick(self, at):
        """The Playbook runner's tick at a minute nothing is due: it only records what it sees."""
        result = user_playbooks.tick(self.db, CONFIG, now=at)
        self.assertEqual(result["runs"], [])

    def test_a_comment_only_edit_never_resets_an_overdue_playbook(self):
        self.write_playbook()
        self.runner_tick(ts(2026, 11, 1, 0, 5))
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["state"], "overdue")
        with self.toml.open("a") as fh:
            fh.write("# a note, nothing else\n")
        os.utime(self.toml, (NOW - 60, NOW - 60))
        self.runner_tick(NOW - 30)
        row = self.readiness(expect=[])["playbook.weekly-review"]
        self.assertEqual((row["state"], row["status"]), ("overdue", "fail"))
        # A real change to its schedule is a new setting: it awaits its first due run since then.
        self.toml.write_text(self.toml.read_text().replace('"0 18 * * 0"', '"0 19 * * 0"'))
        os.utime(self.toml, (NOW - 20, NOW - 20))
        self.runner_tick(NOW - 10)
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["state"], "awaiting")

    def test_a_changed_playbook_never_inherits_the_old_definitions_run(self):
        other = steer_presets.BUNDLED_SKILLS_DIR / "other-review"
        other.mkdir(mode=0o700)
        (other / "SKILL.md").write_text("# other-review\n")
        (other / "SKILL.md").chmod(0o600)
        useful = {"status": "woken", "last_result": "woken", "last_run_at": iso(SUNDAY + 60), "last_useful_at": iso(SUNDAY + 60)}
        self.write_playbook(useful)
        self.runner_tick(ts(2026, 11, 1, 0, 5))
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["status"], "pass")
        # Control: a comment-only edit keeps the same settings, so the run still counts.
        with self.toml.open("a") as fh:
            fh.write("# note\n")
        os.utime(self.toml, (NOW - 60, NOW - 60))
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["status"], "pass")
        # Its skill changes before the runner's next tick: the old skill's run proves nothing about the new one.
        self.toml.write_text(self.toml.read_text().replace('skill = "catch-up"', 'skill = "other-review"'))
        os.utime(self.toml, (NOW - 30, NOW - 30))
        row = self.readiness(expect=[])["playbook.weekly-review"]
        self.assertNotEqual(row["state"], "verified")
        self.assertEqual(row["status"], "fail")
        # Once the runner notes the new settings, it awaits their first due run; the old run still never verifies.
        self.runner_tick(NOW - 10)
        row = self.readiness(expect=[])["playbook.weekly-review"]
        self.assertEqual((row["state"], row["status"]), ("awaiting", "warn"))

    def preflight_playbook(self, *, skill="catch-up", args=("a",), mtime=ts(2026, 11, 1), code=10):
        script = self.root / f"probe-{code}"  # 10: quiet, nothing to do; 1: error
        if not script.exists():
            script.write_text(f"#!/bin/sh\nexit {code}\n")
            script.chmod(0o700)
        argv = ", ".join(json.dumps(a) for a in (str(script), *args))
        self.toml.write_text('[playbooks.weekly-review]\ntitle = "Weekly review"\nschedule = "0 18 * * 0"\n'
                             f'skill = "{skill}"\npreflight = [{argv}]\n')
        self.toml.chmod(0o600)
        os.utime(self.toml, (mtime, mtime))

    def other_skill(self):
        other = steer_presets.BUNDLED_SKILLS_DIR / "other-review"
        other.mkdir(mode=0o700)
        (other / "SKILL.md").write_text("# other-review\n")
        (other / "SKILL.md").chmod(0o600)

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "preflight execution needs /proc/self/fd")
    def test_a_receipt_counts_only_for_the_definition_that_earned_it(self):
        self.other_skill()
        self.preflight_playbook()
        run = user_playbooks.tick(self.db, CONFIG, now=SUNDAY + 60)
        self.assertEqual([r["last_result"] for r in run["runs"]], ["quiet"])
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["status"], "pass")
        # (d) Control: a comment-only edit is the same definition.
        with self.toml.open("a") as fh:
            fh.write("# a note\n")
        os.utime(self.toml, (ts(2026, 11, 1), ts(2026, 11, 1)))
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["status"], "pass")
        # (a) Another installed skill, file time preserved: the old skill's run never counts, before or after a
        # tick that runs nothing.
        self.preflight_playbook(skill="other-review")
        self.assertNotEqual(self.readiness(expect=[])["playbook.weekly-review"]["state"], "verified")
        self.runner_tick(NOW - 30)
        row = self.readiness(expect=[])["playbook.weekly-review"]
        self.assertEqual((row["state"], row["status"]), ("overdue", "fail"))
        # (e) The replacement passes after its own useful run at its next due time.
        next_due = ts(2026, 12, 13, 18)
        run = user_playbooks.tick(self.db, CONFIG, now=next_due + 60)
        self.assertEqual([r["last_result"] for r in run["runs"]], ["quiet"])
        self.assertEqual(self.readiness(expect=[], now=next_due + 120)["playbook.weekly-review"]["status"], "pass")

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "preflight execution needs /proc/self/fd")
    def test_a_changed_preflight_argument_drops_the_old_runs_credit(self):
        self.preflight_playbook(args=("a",))
        user_playbooks.tick(self.db, CONFIG, now=SUNDAY + 60)
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["status"], "pass")
        self.preflight_playbook(args=("b",))  # (b) same command, another argument, file time preserved
        self.assertNotEqual(self.readiness(expect=[])["playbook.weekly-review"]["state"], "verified")
        self.runner_tick(NOW - 30)
        self.assertNotEqual(self.readiness(expect=[])["playbook.weekly-review"]["state"], "verified")

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "preflight execution needs /proc/self/fd")
    def test_a_targeted_tick_is_credited_at_once(self):
        self.preflight_playbook()
        run = user_playbooks.tick(self.db, CONFIG, now=SUNDAY + 60, only="weekly-review")  # (c)
        self.assertEqual([r["last_result"] for r in run["runs"]], ["quiet"])
        row = self.readiness(expect=[])["playbook.weekly-review"]
        self.assertEqual((row["state"], row["status"]), ("verified", "pass"))

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "preflight execution needs /proc/self/fd")
    def test_a_targeted_tick_keeps_when_the_definition_was_active(self):
        """A missed run stays overdue after a comment and an ordinary tick that runs nothing."""
        self.preflight_playbook()
        run = user_playbooks.tick(self.db, CONFIG, now=ts(2026, 11, 29, 18, 1), only="weekly-review")
        self.assertEqual([r["last_result"] for r in run["runs"]], ["quiet"])
        row = self.readiness(expect=[])["playbook.weekly-review"]
        self.assertEqual((row["state"], row["status"]), ("overdue", "fail"))
        with self.toml.open("a") as fh:
            fh.write("# a note\n")
        os.utime(self.toml, (NOW - 60, NOW - 60))
        self.runner_tick(NOW - 30)
        row = self.readiness(expect=[])["playbook.weekly-review"]
        self.assertEqual((row["state"], row["status"]), ("overdue", "fail"))

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "preflight execution needs /proc/self/fd")
    def test_a_first_run_that_failed_is_not_awaiting(self):
        self.preflight_playbook(mtime=SUNDAY - 120, code=1)  # enabled two minutes before its first due time
        self.runner_tick(SUNDAY - 100)
        row = self.readiness(expect=[], now=SUNDAY - 60)["playbook.weekly-review"]
        self.assertEqual((row["state"], row["status"]), ("awaiting", "warn"), "control: not run yet")
        run = user_playbooks.tick(self.db, CONFIG, now=SUNDAY + 60)
        self.assertEqual([r["last_result"] for r in run["runs"]], ["error"])
        row = self.readiness(expect=[], now=SUNDAY + 120)["playbook.weekly-review"]
        self.assertEqual((row["state"], row["status"]), ("failed", "fail"))

    def test_a_disabled_playbooks_missing_skill_fails_only_its_own_expectation(self):
        self.toml.write_text('[playbooks.weekly-review]\ntitle = "Weekly review"\nschedule = "0 18 * * 0"\n'
                             'skill = "not-installed"\nenabled = false\n')
        self.toml.chmod(0o600)
        self.write_quota("codex", 60)
        rows = self.readiness(expect=["quota.codex"])
        self.assertEqual(rows["quota.codex"]["status"], "pass")
        self.assertNotEqual(rows.get("playbooks.readiness", {}).get("status"), "fail", rows.get("playbooks.readiness"))
        rows = self.readiness(expect=["playbook.weekly-review"])
        self.assertEqual(rows["playbook.weekly-review"]["status"], "fail")
        # An invalid file still fails whatever is expected.
        self.toml.write_text("[playbooks.weekly-review\n")
        self.assertEqual(self.readiness(expect=["quota.codex"])["playbooks.readiness"]["status"], "fail")

    def test_a_malformed_receipt_fails_its_row_and_keeps_the_rest(self):
        self.write_quota("codex", 60)
        for bad in ({"status": ["running"]}, {"status": {"a": 1}}, {"last_run_at": ["x"]},
                    {"last_useful_at": 5}, {"last_result": ["quiet"]}):
            with self.subTest(bad=bad):
                self.write_playbook({"status": "quiet", "last_run_at": iso(SUNDAY + 60),
                                     "last_useful_at": iso(SUNDAY + 60), "last_result": "quiet", **bad})
                self.save_preset_run({"slot": "2026-12-07T08:00", "status": "checked", "last_run_at": iso(NOW - 60),
                                      "last_useful_at": iso(NOW - 60), **bad})
                rows = self.readiness(expect=["quota.codex"])
                for cid in ("playbook.weekly-review", "preset.patch-check"):
                    self.assertEqual((rows[cid]["status"], rows[cid]["state"]), ("fail", "failed"), cid)
                    self.assertIn("receipt is unreadable", rows[cid]["detail"])
                self.assertEqual(rows["quota.codex"]["state"], "verified")  # independent rows remain
                self.assertNotIn("playbooks.readiness", rows)
        # Running receipt with explicit null last_run_at becomes interrupted without crashing doctor
        self.write_playbook({"status": "running", "last_run_at": None, "last_useful_at": None})
        rows = self.readiness(expect=["quota.codex"])
        self.assertEqual((rows["playbook.weekly-review"]["status"], rows["playbook.weekly-review"]["state"]),
                         ("fail", "interrupted"))
        self.assertEqual(rows["quota.codex"]["state"], "verified")

    def test_preset_settings_are_judged_from_one_read(self):
        """A repair committed while doctor reads cannot hide both the settings failure and the preset's own row."""
        with self.daemon.conn:
            self.daemon.conn.execute("UPDATE meta SET value=? WHERE key=?", ("[]", steer_presets.ROUTINE_PRESETS_META_KEY))
        good = json.dumps({"patch-check": {"enabled": True, "slot": "mon_0800"}})
        daemon, reads = self.daemon, []
        real_ro = steer_setup._db_ro

        class Rows:
            def __init__(self, rows):
                self.rows = rows

            def fetchone(self):
                return self.rows[0] if self.rows else None

            def fetchall(self):
                return list(self.rows)

        class RepairAfterRead:
            def __init__(self, conn):
                self.conn = conn

            def execute(self, sql, params=()):
                rows = self.conn.execute(sql, params).fetchall()
                if steer_presets.ROUTINE_PRESETS_META_KEY in params:
                    reads.append(sql)
                    with daemon.conn:  # the operator's repair lands right after this read
                        daemon.conn.execute("UPDATE meta SET value=? WHERE key=?", (good, steer_presets.ROUTINE_PRESETS_META_KEY))
                return Rows(rows)

            def __getattr__(self, name):
                return getattr(self.conn, name)

        with mock.patch.object(steer_setup, "_db_ro", side_effect=lambda path: RepairAfterRead(real_ro(path))):
            rows = {r["id"]: r for r in steer_setup.check_optional_readiness(self.env, CONFIG, now=NOW, expect=["quota.codex"])}
        self.assertEqual(len(reads), 1, "preset settings were read more than once")
        self.assertTrue(rows.get("presets.readiness", {}).get("status") == "fail"
                        or rows.get("preset.patch-check", {}).get("status") == "fail", sorted(rows))

    def test_deeply_nested_json_is_malformed_input(self):
        deep = "[" * 200000
        with self.daemon.conn:
            for key in (steer_presets.ROUTINE_PRESETS_META_KEY, preset_runner.RUNS_KEY, user_playbooks.RUNS_KEY):
                self.daemon.conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET "
                                         "value=excluded.value", (key, deep))
        self.write_playbook()
        (self.root / "quota").mkdir()
        (self.root / "quota/codex.v1.json").write_text(deep)
        rows = self.readiness(expect=["quota.codex"])
        self.assertEqual(rows["presets.readiness"]["status"], "fail")
        self.assertEqual((rows["quota.codex"]["status"], rows["quota.codex"]["state"]), ("fail", "failed"))
        self.assertEqual(rows["playbooks.readiness"]["status"], "fail")
        self.assertFalse(steer_presets.resolve_routine_presets(deep)["patch-check"]["enabled"], "the scheduler still skips")

    def test_malformed_preset_settings_are_a_failing_row(self):
        self.write_quota("codex", 60)
        self.assertNotIn("presets.readiness", self.readiness(expect=["quota.codex"]))
        for raw in ("[]", "not json", '{"patch-check": []}', '{"patch-check": {"enabled": "yes"}}',
                    '{"patch-check": {"enabled": true, "slot": "someday"}}'):
            with self.subTest(raw=raw):
                with self.daemon.conn:
                    self.daemon.conn.execute("UPDATE meta SET value=? WHERE key=?", (raw, steer_presets.ROUTINE_PRESETS_META_KEY))
                rows = self.readiness(expect=["quota.codex"])
                self.assertEqual(rows["presets.readiness"]["status"], "fail")
                self.assertEqual(rows["quota.codex"]["status"], "pass")
                self.assertEqual(self.readiness()["presets.readiness"]["status"], "warn")
                # The scheduler's reading is unchanged: corrupt settings stay disabled.
                self.assertFalse(steer_presets.resolve_routine_presets(raw)["patch-check"]["enabled"])
        with self.daemon.conn:
            self.daemon.conn.execute("DELETE FROM meta WHERE key=?", (steer_presets.ROUTINE_PRESETS_META_KEY,))
        self.assertNotIn("presets.readiness", self.readiness(expect=["quota.codex"]), "an absent row uses the defaults")

    def test_a_playbook_the_runner_has_not_recorded_is_judged_from_the_install(self):
        self.write_playbook()
        os.utime(self.toml, (NOW - 60, NOW - 60))  # a fresh file time alone proves nothing
        self.assertEqual(self.readiness(expect=[])["playbook.weekly-review"]["state"], "overdue")

    def test_an_unreadable_preset_database_is_a_failing_row(self):
        if os.getuid() == 0:
            self.skipTest("root reads any file")
        self.write_quota("codex", 60)
        self.daemon.close()
        self.db.chmod(0)
        self.addCleanup(self.db.chmod, 0o600)
        rows = {r["id"]: r for r in steer_setup.check_optional_readiness(self.env, CONFIG, now=NOW, expect=["quota.codex"])}
        self.assertEqual(rows["quota.codex"]["status"], "pass", "independent checks still run")
        self.assertEqual(rows["presets.readiness"]["status"], "fail")
        self.assertIn("could not be read", rows["presets.readiness"]["detail"])

    def test_an_invalid_preset_receipt_still_judges_playbooks(self):
        self.write_playbook()
        with self.daemon.conn:
            self.daemon.conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET "
                                     "value=excluded.value", (preset_runner.RUNS_KEY, "[1, 2]"))
        rows = self.readiness(expect=["quota.codex"])
        self.assertEqual(rows["presets.readiness"]["status"], "fail")
        self.assertEqual(rows["playbook.weekly-review"]["state"], "overdue")

    def test_a_null_quota_sample_is_broken_evidence_not_absent(self):
        (self.root / "quota").mkdir()
        for body in ("null", "[]", "3"):
            with self.subTest(body=body):
                (self.root / "quota/codex.v1.json").write_text(body)
                for expect in (None, [], ["quota.claude"]):
                    row = self.readiness(expect=expect)["quota.codex"]
                    self.assertEqual((row["status"], row["state"]), ("warn", "failed"))
                self.assertEqual(self.readiness(expect=["quota.codex"])["quota.codex"]["status"], "fail")

    def test_expected_route_must_pass(self):
        route = {"id": "route.ops", "status": "warn", "detail": "configured route unavailable or unverified", "fix": "x"}
        with mock.patch.object(steer_setup, "check_routes", return_value=[dict(route)]):
            self.assertEqual(self.readiness()["route.ops"]["status"], "warn")
            self.assertEqual(self.readiness(expect=["route.ops"])["route.ops"]["status"], "fail")


class DoctorExpectCliTests(SetupTestBase):
    def test_expect_ids_are_validated_before_anything_runs(self):
        parser = steer_cli.build_parser()
        for good in ("quota.codex", "quota.claude", "host-updates.freshness", "preset.host-pressure",
                     "playbook.weekly-review", "route.ops"):
            self.assertEqual(parser.parse_args(["doctor", "--expect", good]).expect, [good])
        for bad in ("quota.gemini", "preset.off-host-watchdog", "preset.nope", "playbook.Bad", "token", "route.",
                    "alerts.secrets", "release.version"):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                parser.parse_args(["doctor", "--expect", bad])
            self.assertEqual(raised.exception.code, 2)
        args = parser.parse_args(["doctor", "--expect", "quota.codex", "--expect", "preset.patch-check"])
        self.assertEqual(args.expect, ["quota.codex", "preset.patch-check"])
        self.assertEqual(parser.parse_args(["doctor"]).expect, [])

    def test_expect_needs_core_and_a_named_workspace(self):
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        env = self.make_env()
        with self.assertRaisesRegex(steer_setup.SetupError, "--phase core"):
            steer_setup.run_doctor(_doctor_args(phase="herdr", expect=["quota.codex"]), env)
        with self.assertRaisesRegex(steer_setup.SetupError, "no workspace 'shop'"):
            steer_setup.run_doctor(_doctor_args(phase="core", expect=["route.shop"]), env)
        with self.assertRaisesRegex(steer_setup.SetupError, "unknown check"):
            steer_setup.run_doctor(_doctor_args(phase="core", expect=["preset.nope"]), env)

    def test_expected_capability_turns_the_verdict(self):
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        env = self.make_env()
        with mock.patch.object(steer_setup, "check_routes", return_value=[]):
            plain = steer_setup.run_doctor(_doctor_args(phase="core"), env)
            scoped = steer_setup.run_doctor(_doctor_args(phase="core", expect=["quota.codex"]), env)
        self.assertEqual(_by_id(plain["phases"]["core"], "quota.codex")["status"], "warn")
        self.assertNotIn("expect", plain)
        row = _by_id(scoped["phases"]["core"], "quota.codex")
        self.assertEqual((row["status"], row["state"], row["required"]), ("fail", "absent", True))
        self.assertEqual((scoped["expect"], scoped["verdict"], steer_setup.doctor_exit_code(scoped)),
                         (["quota.codex"], "fail", 1))

    def test_config_secrets_check_runs_in_core(self):
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        self.assertEqual(_by_id(steer_setup.phase_core(self.make_env()), "alerts.secrets")["status"], "pass")
        raw = json.loads(self.paths.config.read_text())
        raw["runtime"]["note"] = "sentry_auth_token"
        self.paths.config.write_text(json.dumps(raw))
        self.assertEqual(_by_id(steer_setup.phase_core(self.make_env()), "alerts.secrets")["status"], "fail")
        self.assertEqual(_by_id(steer_setup.phase_alerts(self.make_env()), "alerts.secrets")["status"], "fail")


    def test_agents_phase_refuses_expect_before_dispatch(self):
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        import agent_currency
        with mock.patch.object(agent_currency, "run_doctor", side_effect=AssertionError("dispatched")), \
                self.assertRaisesRegex(steer_setup.SetupError, "--expect"):
            steer_setup.run_doctor(_doctor_args(phase="agents", expect=["quota.codex"]), self.make_env())

    def test_secrets_scan_that_cannot_finish_never_passes(self):
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        env = self.make_env()
        good = self.paths.config.read_bytes()
        self.paths.config.write_bytes(good[:-2] + b"\xff\xfe" + good[-2:])
        row = steer_setup.check_config_secrets(env)
        self.assertEqual(row["status"], "fail")
        self.assertIn("UTF-8", row["detail"])
        self.paths.config.write_bytes(good)
        if os.getuid() != 0:
            self.paths.config.chmod(0)
            try:
                row = steer_setup.check_config_secrets(env)
            finally:
                self.paths.config.chmod(0o600)
            self.assertEqual(row["status"], "fail")
            self.assertIn("could not be read", row["detail"])
        self.paths.config.unlink()
        self.paths.config.symlink_to(self.paths.config.parent / "nowhere.json")
        row = steer_setup.check_config_secrets(env)
        self.assertEqual(row["status"], "fail", "a dangling link is not an absent config")
        self.assertIn("unverified", row["detail"])
        self.paths.config.unlink()
        os.mkfifo(self.paths.config, 0o600)
        import threading
        result = {}
        worker = threading.Thread(target=lambda: result.update(row=steer_setup.check_config_secrets(env)), daemon=True)
        worker.start()
        worker.join(10)
        if worker.is_alive():
            with open(self.paths.config, "wb"):  # release the blocked reader before failing
                pass
            self.fail("the secrets scan blocked on a FIFO")
        self.assertEqual(result["row"]["status"], "fail")
        self.paths.config.unlink()
        self.paths.config.mkdir()
        self.addCleanup(self.paths.config.rmdir)
        self.assertEqual(steer_setup.check_config_secrets(env)["status"], "fail")
        self.paths.config.rmdir()
        self.assertEqual(steer_setup.check_config_secrets(env)["status"], "pass", "a truly absent config holds nothing")
        self.paths.config.mkdir()


class RouteCheckTests(unittest.TestCase):
    """route.<workspace> through the delivery transport's read-only probe, with the selected config's gate policy."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        policy = root / "gate-policy.json"
        policy.write_text(json.dumps({"businesses": {"shop": {"platform_socket": str(root / "shop.sock")}}}))
        self.cfg = {"local_owner": "ops", "system_owner": "ops",
                    "runtime": {"single_user": False, "gate_policy_path": str(policy)},
                    "workspaces": [{"id": "ops", "label": "Ops", "orchestrator": "ops-orchestrator"},
                                   {"id": "shop", "label": "Shop", "orchestrator": "shop-orchestrator"}]}
        self.env = steer_setup.Env(steer_setup.Paths(home=root, state_dir=root, repo_dir=ROOT))
        self.calls = []
        real = steer_setup._doctor_transport

        def socket_on(*args, **kwargs):
            transport = real(*args, **kwargs)
            transport.use_gate_socket = True  # test isolation turns the socket off at construction
            return transport
        patcher = mock.patch.object(steer_setup, "_doctor_transport", side_effect=socket_on)
        patcher.start()
        self.addCleanup(patcher.stop)

    def route(self, agent, cid="route.shop"):
        import hc_transport

        def gate(cfg, method, params, timeout=30.0):
            self.calls.append((cfg.get("platform_socket"), method, params))
            if method == "ping":
                return {"result": {"type": "pong", "gate": "platform-gate"}}
            return {"result": {"agent": agent}}
        with mock.patch.object(hc_transport, "_call_platform_socket", side_effect=gate):
            rows = {r["id"]: r for r in steer_setup.check_routes(self.env, self.cfg)}
        return rows[cid]

    def test_a_wrong_or_unverified_gate_row_never_passes(self):
        cases = {
            "wrong agent, idle, no address": {"name": "other-agent", "agent_status": "idle", "agent": "claude"},
            "right name, no address": {"name": "shop-orchestrator", "agent_status": "idle", "agent": "claude"},
            "no app": {"name": "shop-orchestrator", "agent_status": "idle", "pane_id": "w1:p1"},
            "finished (offline)": {"name": "shop-orchestrator", "agent_status": "offline", "agent": "claude", "pane_id": "w1:p1"},
            "unknown state": {"name": "shop-orchestrator", "agent_status": "exited", "agent": "claude", "pane_id": "w1:p1"},
            "empty": {},
        }
        for label, agent in cases.items():
            with self.subTest(label):
                self.assertEqual(self.route(agent)["status"], "warn")
        self.assertTrue(self.calls)
        self.assertEqual({sock for sock, _m, _p in self.calls}, {str(Path(self.temp.name) / "shop.sock")},
                         "the selected config's gate policy names the socket")

    def test_a_verified_agent_is_reachable_in_any_live_state(self):
        for state in ("idle", "done", "working", "blocked", "error"):
            with self.subTest(state):
                row = self.route({"name": "shop-orchestrator", "agent_status": state, "agent": "claude", "pane_id": "w1:p1"})
                self.assertEqual(row["status"], "pass")
                self.assertIn(state, row["detail"])

    def test_the_local_route_needs_a_verified_agent_foreground(self):
        import hc_transport
        shell = {"state": "live", "name": "ops-orchestrator", "address": "w1:p1", "foreground": {"name": "bash", "pid": 4242},
                 "status": {"state": "idle", "app": "claude"}}
        for term, err in ((None, ("error", "terminal not found")), (shell, ("ok", ""))):
            with self.subTest(term=bool(term)), mock.patch.object(hc_transport.HCTransport, "_lookup_local_term",
                                                                  return_value=(term, err)):
                self.assertEqual(self.route({}, cid="route.ops")["status"], "warn")


class HerdrRouteTests(SetupTestBase):
    """hc.<workspace> in the Herdr phase follows the configured route: a remote workspace is never passed by a local
    terminal of the same name."""

    def test_a_remote_workspace_never_passes_from_a_local_namesake(self):
        self.init(workspace=["ops:Ops:ops-orchestrator", "shop:Shop:shop-orchestrator"])
        raw = json.loads(self.paths.config.read_text())
        raw["runtime"]["single_user"] = False
        raw["runtime"]["gate_policy_path"] = str(self.paths.state_dir / "gate-policy.json")
        self.paths.config.write_text(json.dumps(raw))
        (self.paths.state_dir / "gate-policy.json").write_text(
            json.dumps({"businesses": {"shop": {"platform_socket": str(self.paths.state_dir / "shop.sock")}}}))
        term = {"state": "live", "name": "shop-orchestrator", "address": "w9:p9",
                "foreground": {"name": "claude", "pid": 4242}, "status": {"state": "idle", "app": "claude"}}

        def run(argv, **_k):
            if argv[:2] == ["hc", "get"] or (len(argv) > 2 and argv[1] == "get"):
                return _proc(0, json.dumps(term))  # a local terminal that merely shares the remote's name
            return _proc(0)
        import hc_transport
        probes = []
        real_probe = hc_transport.HCTransport.probe

        def probe(transport, owner, target, **kw):
            probes.append((owner, target))
            return real_probe(transport, owner, target, **kw)
        with mock.patch.object(hc_transport.HCTransport, "probe", probe), \
                mock.patch.object(hc_transport.HCTransport, "_lookup_local_term", return_value=(term, ("ok", ""))):
            checks = steer_setup.phase_herdr(self.make_env(run=run))
        self.assertNotEqual(_by_id(checks, "hc.shop")["status"], "pass")
        self.assertIn(("shop", "shop-orchestrator"), probes, "the configured gate route was not consulted")

        def gate(cfg, method, params, timeout=30.0):
            if method == "ping":
                return {"result": {"type": "pong", "gate": "platform-gate"}}
            return {"result": {"agent": {"name": "shop-orchestrator", "agent_status": "blocked", "agent": "claude",
                                         "pane_id": "w1:p1"}}}
        real = steer_setup._doctor_transport

        def socket_on(*a, **k):
            transport = real(*a, **k)
            transport.use_gate_socket = True
            return transport
        with mock.patch.object(steer_setup, "_doctor_transport", side_effect=socket_on), \
                mock.patch.object(hc_transport, "_call_platform_socket", side_effect=gate):
            checks = steer_setup.phase_herdr(self.make_env(run=run))
        self.assertEqual(_by_id(checks, "hc.shop")["status"], "pass")
        self.assertIn("gate", _by_id(checks, "hc.shop")["detail"])

    def test_the_selected_configs_install_roots_reach_the_transport(self):
        root = Path(self.tmp.name) / "opt-claude"
        cfg = {"local_owner": "ops", "runtime": {"single_user": True, "local_app_roots": {"claude": [str(root)]}},
               "workspaces": [{"id": "ops", "label": "Ops", "orchestrator": "ops-orchestrator"}]}
        env = self.make_env()
        transport = steer_setup._doctor_transport(env, cfg)
        self.assertIn(root, transport.local_exe_prefixes["claude"])
        self.assertIn(env.paths.home / ".local/share/mise/installs/claude", transport.local_exe_prefixes["claude"])
        self.assertNotIn(root, transport.local_exe_prefixes["codex"])
        bare = steer_setup._doctor_transport(env, {**cfg, "runtime": {"single_user": True}})
        self.assertNotIn(root, bare.local_exe_prefixes["claude"])


class SharedReleaseClosureTests(unittest.TestCase):
    def test_every_shared_module_imports_with_only_the_shared_release(self):
        files = steer_setup.SHARED_RELEASE_CLI_FILES
        self.assertIn("steer_readiness.py", files)
        self.assertIn("host_pressure.py", files)
        with tempfile.TemporaryDirectory() as tmp:
            release = Path(tmp) / "release"
            release.mkdir()
            for name in files:
                shutil.copyfile(ROOT / name, release / name)
            # -I: no PYTHONPATH, no script or working directory on the path, so the repo can never fill a gap.
            code = ("import importlib, json, sys\n"
                    "sys.path.insert(0, sys.argv[1])\n"
                    "mod = importlib.import_module(sys.argv[2])\n"
                    "local = sorted(n for n, m in sys.modules.items() if (getattr(m, '__file__', '') or '').startswith(sys.argv[1]))\n"
                    "print(json.dumps({'file': mod.__file__, 'local': local, 'path': sys.path}))")
            env = {"HOME": tmp, "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "STEER_TEST_ISOLATION": "1"}
            for name in files:
                if not name.endswith(".py"):
                    continue
                with self.subTest(module=name):
                    proc = subprocess.run([sys.executable, "-I", "-c", code, str(release), name[:-3]], cwd=release,
                                          env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
                    loaded = json.loads(proc.stdout)
                    self.assertEqual(Path(loaded["file"]).parent, release)
                    self.assertNotIn(str(ROOT), loaded["path"])
                    self.assertTrue(all(f"{m}.py" in files for m in loaded["local"]), loaded["local"])

    def test_packaged_cli_runs_the_scoped_doctor_from_the_shared_release_alone(self):
        files = steer_setup.SHARED_RELEASE_CLI_FILES
        with tempfile.TemporaryDirectory() as tmp:
            release, home = Path(tmp) / "release", Path(tmp) / "home"
            release.mkdir()
            home.mkdir(mode=0o700)
            for name in files:
                shutil.copy2(ROOT / name, release / name)
            clean_path = os.pathsep.join(
                d for d in os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep)
                if d and not (Path(d) / "hc").exists()
            ) or "/usr/bin:/bin"
            env = {"HOME": str(home), "PATH": clean_path, "LANG": "C.UTF-8",
                   "STEER_TEST_ISOLATION": "1"}

            def steer(*argv):
                return subprocess.run([sys.executable, "-I", str(release / "steer"), *argv], cwd=home, env=env,
                                      capture_output=True, text=True, timeout=120)
            init = steer("init", "--workspace", "ops:Ops:ops-orchestrator", "--json")
            self.assertEqual(init.returncode, 0, init.stderr[-2000:])
            doctor = steer("doctor", "--phase", "core", "--expect", "quota.codex", "--json")
            self.assertNotIn("ModuleNotFoundError", doctor.stderr)
            self.assertNotIn("Traceback", doctor.stderr, doctor.stderr[-2000:])
            self.assertIn(doctor.returncode, (0, 1), doctor.stderr[-2000:])
            report = json.loads(doctor.stdout)
            self.assertEqual(report["expect"], ["quota.codex"])
            self.assertIn(report["verdict"], ("pass", "warn", "fail", "human"))
            rows = {row["id"]: row for row in report["phases"]["core"]}
            self.assertEqual((rows["quota.codex"]["status"], rows["quota.codex"]["state"]), ("fail", "absent"))
            self.assertIn("route.ops", rows)
            # With a configured rescuer the doctor diagnoses it from the release alone too (hc unavailable here).
            rescuer = steer("recovery", "set", "ops-recovery", "--json")
            self.assertEqual(rescuer.returncode, 0, rescuer.stderr[-2000:])
            doctor = steer("doctor", "--phase", "core", "--expect", "quota.codex", "--json")
            self.assertNotIn("Traceback", doctor.stderr, doctor.stderr[-2000:])
            self.assertIn(doctor.returncode, (0, 1))
            rows = {row["id"]: row for row in json.loads(doctor.stdout)["phases"]["core"]}
            self.assertEqual(rows["agents.recovery"]["status"], "warn")
            self.assertIn("route.ops", rows)

            # A successful hc listing, injected at the runner boundary: the child stays isolated, so no hc runs
            # and no transport can be built to verify a listed terminal. (a) no terminals; (b) the rescuer listed,
            # which passes the state and quota checks (provider availability runs without system_status).
            listed = {"name": "ops-recovery", "state": "live", "address": "w1:p2",
                      "status": {"state": "idle", "app": "claude"}, "foreground": {"name": "claude", "pid": 4242}}
            listing = Path(tmp) / "hc-listing.json"
            for label, terminals, reason in (("empty listing", [], "no hc terminal with this name"),
                                             ("listed rescuer", [listed], "hc not found")):
                with self.subTest(label):
                    listing.write_text(json.dumps({"terminals": terminals}))
                    child = dict(env, STEER_TEST_HC_LISTING=str(listing))
                    self.assertEqual(child["STEER_TEST_ISOLATION"], "1")
                    doctor = subprocess.run([sys.executable, "-I", str(release / "steer"), "doctor", "--phase", "core",
                                             "--expect", "quota.codex", "--json"], cwd=home, env=child,
                                            capture_output=True, text=True, timeout=120)
                    self.assertNotIn("Traceback", doctor.stderr, doctor.stderr[-2000:])
                    self.assertIn(doctor.returncode, (0, 1))
                    rows = {row["id"]: row for row in json.loads(doctor.stdout)["phases"]["core"]}
                    self.assertEqual(rows["agents.recovery"]["status"], "warn")
                    self.assertIn(reason, rows["agents.recovery.ops-recovery"]["detail"],
                                  "the rescuer gets its own diagnostic row from the listing")

    def test_stored_presets_problem_flags_malformed_updated_at(self):
        slot = steer_presets.SPECS_BY_ID["release-updates"]["default_slot"]
        self.assertIsNone(steer_presets.stored_presets_problem(
            json.dumps({"release-updates": {"enabled": False, "slot": slot, "updated_at": None}})))
        self.assertIsNone(steer_presets.stored_presets_problem(
            json.dumps({"release-updates": {"enabled": False, "slot": slot, "updated_at": "2026-12-14T00:00:00Z"}})))
        self.assertIsNone(steer_presets.stored_presets_problem(
            json.dumps({"release-updates": {"enabled": False, "slot": slot}})))
        for bad in ("yesterday", 123, "2026-12-14T00:00:00+00:00"):
            problem = steer_presets.stored_presets_problem(
                json.dumps({"release-updates": {"enabled": True, "slot": slot, "updated_at": bad}}))
            self.assertIsNotNone(problem, repr(bad))
            self.assertIn("updated_at", problem)

if __name__ == "__main__":
    unittest.main()
