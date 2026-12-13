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
from test_steer_setup import SetupTestBase, _by_id, _doctor_args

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
            with self.daemon.conn:
                user_playbooks.save_runs(self.daemon.conn, {"weekly-review": receipt})

    def write_quota(self, provider, age, auth="ok"):
        (self.root / "quota").mkdir(exist_ok=True)
        (self.root / f"quota/{provider}.v1.json").write_text(json.dumps({"taken_at": iso(NOW - age), "auth_state": auth}))

    def readiness(self, expect=None):
        # The database and its write-ahead log; a reader may touch the shared-memory index, never these.
        before = {p.name: p.read_bytes() for p in self.root.glob("desk.db*") if not p.name.endswith("-shm")}
        boom = AssertionError("doctor claimed, ran or queued a job")
        with mock.patch.object(preset_runner, "tick", side_effect=boom), \
                mock.patch.object(preset_runner, "execute", side_effect=boom), \
                mock.patch.object(user_playbooks, "tick", side_effect=boom), \
                mock.patch.object(desk_d, "enqueue_scheduled_wake", side_effect=boom), \
                mock.patch.object(preset_runner, "save_runs", side_effect=boom), \
                mock.patch.object(user_playbooks, "save_runs", side_effect=boom):
            rows = steer_setup.check_optional_readiness(self.env, CONFIG, now=NOW, expect=expect)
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


if __name__ == "__main__":
    unittest.main()
