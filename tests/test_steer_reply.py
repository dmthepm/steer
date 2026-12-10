#!/usr/bin/env python3
"""steer reply: a threaded "waiting on <who>, not you" status on an open card, local routes only."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import inbox_sync
import steer_cli

TEXT = "The gate install needs a Security review first. I will post again once it lands."


class SteerReplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.db_path = root / "desk.db"
        self.snap_base = root / "snaps"
        (self.snap_base / "product").mkdir(parents=True)
        self.desk = desk_d.DeskDaemon(self.db_path)
        self.addCleanup(self.desk.close)
        self.parent = self.desk.create_item(owner="product", kind="action", subject="Install the gate",
                                            body="Run the gate install.", target_agent="product-lead")["code"]
        for p in (mock.patch("steer_cli.push_new_local_card", return_value={}), mock.patch("steer_cli._stamp_provider")):
            p.start()
            self.addCleanup(p.stop)

    def cli(self, *argv, user=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = steer_cli.main(list(argv), override_user=user or steer_cli.OPERATOR_USERNAME,
                                    snapshot_base_dir=self.snap_base)
            except SystemExit as exc:
                rc = int(exc.code) if isinstance(exc.code, int) else 2
        return rc, out.getvalue(), err.getvalue()

    def rows(self):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(
                "SELECT code, owner, kind, status, subject, body, parent_code, target_agent, revision_count FROM items ORDER BY id")]

    def test_reply_threads_onto_the_parent_and_inherits_owner_and_target(self):
        rc, out, err = self.cli("reply", self.parent.lower(), TEXT, "--waiting-on", "platform", "--db", str(self.db_path))
        self.assertEqual(rc, 0, err)
        parent, child = self.rows()
        self.assertTrue(out.startswith(f"OK sent {child['code']} "), out)
        self.assertEqual(child["parent_code"], self.parent)
        self.assertEqual((child["owner"], child["target_agent"], child["kind"]), ("product", "product-lead", "notice"))
        self.assertEqual(child["subject"], "Waiting on platform, not you: The gate install needs a Security review first")
        self.assertEqual(child["body"], TEXT)
        # the parent is neither closed, reopened nor revised
        self.assertEqual((parent["status"], parent["revision_count"]), ("open", 1))

    def test_subject_without_waiting_on_is_the_first_clause_capped(self):
        rc, out, err = self.cli("reply", self.parent, TEXT, "--db", str(self.db_path), "--dry-run", "--json")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["card"]["subject"], "The gate install needs a Security review first")
        long_text = "word " * 60
        self.assertLessEqual(len(steer_cli._reply_subject(long_text, "a-very-long-agent-name")), steer_cli.REPLY_SUBJECT_MAX)

    def test_dry_run_sends_nothing(self):
        with mock.patch("steer_cli.send_via_local_desk") as local, mock.patch("steer_cli.send_via_business_gate") as gate:
            rc, out, err = self.cli("reply", self.parent, TEXT, "--waiting-on", "platform", "--db", str(self.db_path), "--dry-run")
        self.assertEqual(rc, 0, err)
        local.assert_not_called()
        gate.assert_not_called()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(json.loads(out)["parent_code"], self.parent)

    def test_unknown_and_closed_parents_are_refused(self):
        rc, out, err = self.cli("reply", "HS9999", TEXT, "--db", str(self.db_path))
        self.assertNotEqual(rc, 0)
        self.assertIn("unknown parent card HS9999", err + out)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("UPDATE items SET status = 'answered' WHERE code = ?", (self.parent,))
        rc, out, err = self.cli("reply", self.parent, TEXT, "--db", str(self.db_path))
        self.assertNotEqual(rc, 0)
        self.assertIn("is closed", err + out)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0]["status"], "answered")   # not reopened

    def test_bad_input_is_refused(self):
        for argv in (("reply", "not a code", TEXT), ("reply", self.parent, "   "),
                     ("reply", self.parent, TEXT, "--waiting-on", "platform; rm"), ("reply", self.parent, TEXT, "--waiting-on", "a" * 41)):
            rc, _, _ = self.cli(*argv, "--db", str(self.db_path))
            self.assertNotEqual(rc, 0, argv)
        self.assertEqual(len(self.rows()), 1)

    def test_remote_is_refused_and_names_the_local_route(self):
        for flag in (["--remote"], ["--url", "https://steer.example"]):
            with mock.patch("steer_cli.remote_get_json") as remote:
                rc, out, err = self.cli("reply", self.parent, TEXT, *flag, "--db", str(self.db_path))
            self.assertNotEqual(rc, 0)
            self.assertIn("ssh <desk host> steer reply", err + out)
            remote.assert_not_called()
        self.assertEqual(len(self.rows()), 1)

    def test_business_uid_uses_its_snapshot_and_the_gate(self):
        other = self.desk.create_item(owner="ops", kind="action", subject="Ops only", body="Not product's card.")["code"]
        inbox_sync.export_business_card_snapshots(self.desk, self.snap_base)
        sent = []

        def fake_gate(card, **kw):
            sent.append((card, kw))
            return {"transport": "prompt-platform", "sent": True}
        with mock.patch("steer_cli.send_via_business_gate", side_effect=fake_gate), \
                mock.patch("steer_cli.send_via_local_desk") as local:
            rc, out, err = self.cli("reply", self.parent, TEXT, "--waiting-on", "platform", user="product-agent")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.strip(), "OK queued (gate)")
            card, kw = sent[0]
            self.assertEqual((card["kind"], card["parent_code"], kw["target_agent"]), ("notice", self.parent, "product-lead"))
            self.assertTrue(card["subject"].startswith("Waiting on platform, not you: "))
            # another owner's card is not in this business's snapshot
            rc, out, err = self.cli("reply", other, TEXT, user="product-agent")
            self.assertNotEqual(rc, 0)
            self.assertIn("unknown parent card", err + out)
            # a business uid cannot point at the operator's desk.db
            rc, out, err = self.cli("reply", self.parent, TEXT, "--db", str(self.db_path), user="product-agent")
            self.assertNotEqual(rc, 0)
            self.assertIn("--db is operator-only", err + out)
            local.assert_not_called()
        self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()
