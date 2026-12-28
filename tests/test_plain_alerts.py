"""Every built-in alert front is plain English, keeps its numbers in Details, and stays off the phone when nothing
is needed from the operator."""
import argparse
from contextlib import closing
import itertools
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest import mock

import desk_d
import host_pressure
import steer_cli
import steer_guards
import steer_setup

CONFIG = {"local_owner": desk_d.LOCAL_OWNER, "runtime": {}, "workspaces": []}
JARGON = re.compile(r"\b(PSI|swap|load/core|slices?|PIDs?|MiB|GiB|RAM|cgroup|pane|heart ?beats?|beats?|watchdog|workers?|subscriptions?|bare shell|wake)\b|[\u2013\u2014]", re.I)


class PlainAlertTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "desk.db"
        for patch in (mock.patch.dict(os.environ, {"STEER_STATE_DIR": tmp.name}),):
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(steer_cli, "push_new_local_card", return_value={})
        self.push = patch.start()
        self.addCleanup(patch.stop)

    def card(self, key):
        with closing(desk_d.DeskDaemon(self.db)) as daemon:
            return dict(daemon.conn.execute("SELECT * FROM items WHERE alert_key=?", (key,)).fetchone())

    def check(self, key, *, pushed):
        row = self.card(key)
        front = f"{row['subject']} {row['body']}"
        self.assertIsNone(JARGON.search(front), front)
        self.assertEqual("Nothing for you to do." in front, not pushed, front)
        self.assertEqual(self.push.called, pushed, front)
        self.push.reset_mock()
        return row

    def outage_state(self, **state):
        path = self.db.parent / "outage-alerts.json"
        path.write_text(json.dumps({"opted_in": True, "problems": [], "problem_checks": 0, **state}))
        path.chmod(0o600)

    def finding(self, technical):
        """The details line for one finding, on a fresh card."""
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DELETE FROM meta WHERE key='outage_alerts'")
        self.outage_state(problems=[technical], problem_checks=2)
        with mock.patch.object(steer_guards, "living_alert") as alert:
            self.look(9)
        return alert.call_args.kwargs["context"]

    def look(self, now):
        steer_guards.check_outage_alerts(CONFIG, db_path=self.db, now=now)

    def test_phone_that_cannot_be_alerted_is_one_card_that_closes_itself(self):
        desk_d.DeskDaemon(self.db).close()
        no_phone = "Steer on this host has no phone registered for notifications"
        self.outage_state(problems=[no_phone], problem_checks=1)
        self.look(1000)
        self.push.assert_not_called()
        self.outage_state(problems=[no_phone], problem_checks=2)
        self.look(1060)
        row = self.check("outage-alerts", pushed=True)
        self.assertEqual(row["subject"], "Outage alerts cannot reach your phone")
        self.assertIn("turn notifications off and on again", row["body"])
        self.assertIn("Steer has no phone to alert", row["context"])
        self.outage_state(problems=[no_phone], problem_checks=3)
        self.look(1120)
        self.push.assert_not_called()
        self.outage_state()
        self.look(1180)
        self.assertEqual(self.check("outage-alerts", pushed=False)["subject"], "Outage alerts reach your phone again")
        self.outage_state(problems=["Worker cron has not run in the last 5 minutes"], problem_checks=2)
        self.look(2000)
        self.push.assert_called_once()
        row = self.card("outage-alerts")
        self.assertIn("ask your platform agent", row["body"])
        self.assertIn("stopped checking your computer", row["context"])
        self.assertIsNone(JARGON.search(row["context"]))
        self.assertIn("did not answer", self.finding("Worker status unavailable (URLError)"))
        for technical in ("VAPID key mismatch: the Worker signs with a different key than this host's vapid.json",
                          "no active push subscriptions on the Worker (run --sync-subscriptions)",
                          "Worker rejected the status signature (secret mismatch or clock skew)"):
            self.assertIsNone(JARGON.search(self.finding(technical)), technical)

    def test_outage_is_noted_once_with_its_length_and_closes_a_day_later(self):
        desk_d.DeskDaemon(self.db).close()
        end = 1_800_000_000
        self.outage_state(last_outage={"kind": "down", "started_at": end - 360, "ended_at": None})
        self.look(end - 10)
        with closing(desk_d.DeskDaemon(self.db)) as daemon:
            self.assertIsNone(daemon.conn.execute("SELECT 1 FROM items").fetchone(), "an outage that is still on is not over")
        self.outage_state(last_outage={"kind": "down", "started_at": end - 360, "ended_at": end})
        self.look(end + 60)
        row = self.check("home-offline", pushed=False)
        self.assertEqual(row["subject"], "Your home computer was offline for 6 min")
        with mock.patch.object(steer_guards, "living_alert") as again:
            self.look(end + 120)
            again.assert_not_called()
        self.look(end + 86400)
        self.assertEqual(self.check("home-offline", pushed=False)["subject"], "No outage in the last day")

    def test_old_outage_and_no_opt_in_stay_silent(self):
        desk_d.DeskDaemon(self.db).close()
        with mock.patch.object(steer_guards, "living_alert") as alert:
            self.outage_state(last_outage={"kind": "down", "started_at": 1000, "ended_at": 2000})
            self.look(2000 + 86400)
            self.outage_state(opted_in=False, problems=["x"], problem_checks=9)
            self.look(3000 + 86400)
            for bad in ("x", {"kind": "up"}, {"kind": "down", "started_at": 5, "ended_at": 4}, {"kind": "down", "started_at": True, "ended_at": 9}):
                self.outage_state(last_outage=bad)
                self.look(9)
            alert.assert_not_called()

    def test_watch_row_is_plain(self):
        state = {"last_ok_at": 1_800_000_000}
        (self.db.parent / "watchdog-heartbeat.json").write_text(json.dumps(state))
        stored = {s["id"]: {"enabled": True, "updated_at": None} for s in steer_guards.GUARD_SPECS}
        for problems, want in (([], "Checked in 1 min ago"), (["x"], "Alerts cannot reach your phone")):
            self.outage_state(problems=problems, last_outage={"kind": "down", "started_at": 1_799_999_000, "ended_at": 1_799_999_360})
            row = steer_guards.rows(stored, CONFIG, 1_800_000_060)[-1]
            self.assertEqual(row["status_line"], f"{want} · Last outage 6 min, 2027-01-15 07:49 UTC")
            self.assertIsNone(JARGON.search(" ".join((row["title"], row["subtitle"], row["status_line"]))))

    def test_quota_and_sign_in_fronts(self):
        reading = {"remaining_fraction": 0.04, "limit_reached": False}
        for state, pushed in (("low", False), ("critical", True), ("exhausted", True), ("grace", True)):
            with self.subTest(state=state):
                key = f"quota:codex-{state}:weekly"
                steer_guards.quota_alert(CONFIG, self.db, key, "codex", "weekly", state, reading, 1_800_000_000)
                row = self.check(key, pushed=pushed)
                self.assertNotRegex(row["subject"] + row["body"], r"\d")
                self.assertIn("- Measured: 96% used, 4% left", row["context"])
                self.assertIn("- Refills: 2027-01-15 08:00 UTC", row["context"])
                self.assertEqual("reply here and ask to move it to another provider" in row["body"],
                                 state in ("critical", "exhausted"))
        steer_guards.quota_clear(CONFIG, self.db, "quota:codex-critical:weekly", "codex")
        self.check("quota:codex-critical:weekly", pushed=False)
        steer_guards.auth_alert(CONFIG, self.db, "agy", False)
        self.assertEqual(self.check("auth:agy", pushed=True)["subject"], "Antigravity is signed out")
        steer_guards.auth_alert(CONFIG, self.db, "agy", True)
        self.check("auth:agy", pushed=False)

    def test_host_pressure_fronts_for_every_combination_of_signals(self):
        signals = [*host_pressure.METRIC_TEXT, "thermal_limit"]
        for size in (1, 2, len(signals)):
            for combo in itertools.combinations(signals, size):
                front = " ".join(host_pressure.alert_front(list(combo)))
                self.assertIsNone(JARGON.search(front), front)
                self.assertNotRegex(front, r"\d")

    def test_a_quiet_card_that_starts_to_need_the_operator_reaches_the_phone_once(self):
        def send(quiet):
            steer_guards.living_alert(CONFIG, self.db, "disk:root", "Storage is low", False, "Plain words.", quiet=quiet)

        send(True)
        send(True)
        self.push.assert_not_called()
        send(False)
        send(False)
        self.push.assert_called_once()
        self.assertNotIn("quiet", self.card("disk:root")["alert_meta_json"])

    def test_the_cli_flag_and_meta_are_strict(self):
        args = steer_cli.build_parser().parse_args(["alert", "--key", "a:b", "--subject", "S", "--body", "B", "--quiet"])
        self.assertIs(steer_setup.build_alert(args, existing=None)["alert_meta"]["quiet"], True)
        self.assertIsInstance(args, argparse.Namespace)
        with self.assertRaisesRegex(ValueError, "quiet"):
            desk_d.validate_alert_meta({"alert_key": "a:b", "severity": "watch", "quiet": "yes"})


if __name__ == "__main__":
    unittest.main()
