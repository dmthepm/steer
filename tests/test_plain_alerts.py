"""Every built-in alert front is plain English, keeps its numbers in Details, and stays off the phone when nothing
is needed from the operator."""
import argparse
from contextlib import closing
import itertools
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

import desk_d
import host_pressure
import steer_cli
import steer_guards
import steer_setup

CONFIG = {"local_owner": desk_d.LOCAL_OWNER, "runtime": {}, "workspaces": []}
JARGON = re.compile(r"\b(PSI|swap|load/core|slices?|PIDs?|MiB|GiB|RAM|cgroup|pane|heartbeat|bare shell|wake)\b|[\u2013\u2014]", re.I)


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
