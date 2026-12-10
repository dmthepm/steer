#!/usr/bin/env python3
"""steer reply: a threaded "waiting on <who>, not you" status on an open card, local routes only."""

from __future__ import annotations

import hashlib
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

    def cli(self, *argv, user=None, **kw):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = steer_cli.main(list(argv), override_user=user or steer_cli.OPERATOR_USERNAME,
                                    snapshot_base_dir=self.snap_base, **kw)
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

    def gate_reply(self, *argv):
        """Run `steer reply` as a workspace uid through a fake prompt-platform; return (rc, argv, payload)."""
        inbox_sync.export_business_card_snapshots(self.desk, self.snap_base)
        seen = {}

        def runner(cmd, **kw):
            seen["argv"] = list(cmd)
            seen["payload"] = Path(cmd[cmd.index("--file") + 1]).read_bytes()
            return mock.Mock(returncode=0, stdout="queued", stderr="")
        rc, out, err = self.cli("reply", *argv, user="product-agent", gate_cmd="/bin/false", runner=runner)
        return rc, out, err, seen

    def ingest(self, payload: bytes, sender: str, n: int):
        """Feed a payload through the real gate import as a drop authenticated as SENDER."""
        inbox = Path(self.tmp.name) / "inbox"
        inbox.mkdir(mode=0o700, exist_ok=True)
        d = inbox / f"product-{n}.d"
        d.mkdir(mode=0o700)
        f = d / "steer-card.json"
        f.write_bytes(payload)
        (inbox / f"product-{n}.json").write_text(json.dumps({
            "id": f"product-{n}", "business": "product", "from": sender, "text": "desk-card",
            "file": {"path": str(f), "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}}))
        rejected = []
        with mock.patch.object(self.desk.transport, "deliver") as bounce:
            created = inbox_sync.ingest_business_card_drops(self.desk, inbox, rejected_out=rejected)
        return created, rejected, bounce

    def test_business_uid_sends_through_the_gate_without_from_and_keeps_the_target(self):
        rc, out, err, seen = self.gate_reply(self.parent, TEXT, "--waiting-on", "platform")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "OK queued (gate)")
        self.assertNotIn("--from", seen["argv"])   # the gate derives the sender from the authenticated caller
        card = json.loads(seen["payload"])
        self.assertEqual((card["kind"], card["parent_code"], card["reply_to"], card["target_agent"]),
                         ("notice", self.parent, self.parent, "product-lead"))
        self.assertTrue(card["subject"].startswith("Waiting on platform, not you: "))
        # A different authorized agent of the same workspace sent it: the import accepts it, keeps the payload
        # target for Devon's answer, and threads a new child onto the still-open parent.
        created, rejected, _ = self.ingest(seen["payload"], "product-pm", 1)
        self.assertEqual((len(created), rejected), (1, []))
        parent, child = self.rows()
        self.assertEqual((child["parent_code"], child["target_agent"], child["owner"]), (self.parent, "product-lead", "product"))
        self.assertEqual((parent["status"], parent["revision_count"]), ("open", 1))

    def test_business_uid_cannot_reach_other_owners_or_the_operator_db(self):
        other = self.desk.create_item(owner="ops", kind="action", subject="Ops only", body="Not product's card.")["code"]
        rc, out, err, seen = self.gate_reply(other, TEXT)
        self.assertNotEqual(rc, 0)
        self.assertIn("unknown parent card", err + out)
        self.assertNotIn("argv", seen)
        rc, out, err, seen = self.gate_reply(self.parent, TEXT, "--db", str(self.db_path))
        self.assertNotEqual(rc, 0)
        self.assertIn("--db is operator-only", err + out)
        self.assertNotIn("argv", seen)

    def test_gate_reply_to_a_living_alert_inserts_a_child_and_keeps_the_alert(self):
        alert = self.desk.upsert_alert_item(owner="product", alert_key="disk:root", subject="Disk almost full",
                                            body="Root is at 92%.", alert_meta={"alert_key": "disk:root", "severity": "urgent", "source": "monitor"})["code"]
        before = {r["code"]: r for r in self.rows()}[alert]
        rc, out, err, seen = self.gate_reply(alert, TEXT, "--waiting-on", "platform")
        self.assertEqual(rc, 0, err)
        created, rejected, _ = self.ingest(seen["payload"], "product-pm", 2)
        self.assertEqual((len(created), rejected), (1, []))
        rows = {r["code"]: r for r in self.rows()}
        self.assertEqual(rows[alert], before)   # body, subject, status and revision untouched
        child = [r for r in rows.values() if r["parent_code"] == alert]
        self.assertEqual(len(child), 1)
        self.assertEqual(child[0]["body"], TEXT)

    def test_reply_follows_a_reassignment_made_after_the_lookup_on_both_routes(self):
        meta = {"alert_key": "disk:root", "severity": "urgent", "source": "monitor"}
        alert = self.desk.upsert_alert_item(owner="product", alert_key="disk:root", subject="Disk almost full",
                                            body="Root is at 92%.", alert_meta=meta, target_agent="product-lead")["code"]
        rc, out, err, seen = self.gate_reply(alert, TEXT, "--waiting-on", "platform")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(seen["payload"])["target_agent"], "product-lead")   # what the snapshot said
        again = self.desk.upsert_alert_item(owner="product", alert_key="disk:root", subject="Disk almost full",
                                            body="Root is at 92%.", alert_meta=meta, target_agent="product-ops")
        self.assertEqual(again["code"], alert)
        created, rejected, _ = self.ingest(seen["payload"], "product-pm", 5)
        self.assertEqual((len(created), rejected), (1, []))
        rows = {r["code"]: r for r in self.rows()}
        self.assertEqual(rows[alert]["target_agent"], "product-ops")
        self.assertEqual([r["target_agent"] for r in rows.values() if r["parent_code"] == alert], ["product-ops"])
        # local route: the parent is reassigned between the CLI lookup and the insert
        real = steer_cli.query_operator_db_cards

        def racing_lookup(*a, **kw):
            hits = real(*a, **kw)
            with closing(sqlite3.connect(self.db_path)) as conn, conn:
                conn.execute("UPDATE items SET target_agent = 'product-ops' WHERE code = ?", (self.parent,))
            return hits
        with mock.patch("steer_cli.query_operator_db_cards", side_effect=racing_lookup):
            rc, out, err = self.cli("reply", self.parent, TEXT, "--db", str(self.db_path))
        self.assertEqual(rc, 0, err)
        self.assertEqual([r["target_agent"] for r in self.rows() if r["parent_code"] == self.parent], ["product-ops"])

    def test_gate_import_refuses_a_parent_closed_after_the_snapshot(self):
        rc, out, err, seen = self.gate_reply(self.parent, TEXT, "--waiting-on", "platform")
        self.assertEqual(rc, 0, err)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("UPDATE items SET status = 'answered' WHERE code = ?", (self.parent,))
        created, rejected, bounce = self.ingest(seen["payload"], "product-pm", 3)
        self.assertEqual(created, [])
        self.assertEqual(len(rejected), 1)
        self.assertIn("closed", rejected[0]["reason"])
        self.assertEqual([r["code"] for r in self.rows()], [self.parent])
        # and a forged reply_to that disagrees with parent_code is bounced too
        card = json.loads(seen["payload"])
        card["reply_to"] = "PS77"
        created, rejected, _ = self.ingest(json.dumps(card).encode(), "product-pm", 4)
        self.assertEqual(created, [])
        self.assertIn("invalid-reply", rejected[0]["reason"])

    def test_local_parent_closed_or_gone_after_lookup_is_refused_at_insert(self):
        real = steer_cli.query_operator_db_cards
        for change in ("UPDATE items SET status = 'answered' WHERE code = ?", "DELETE FROM items WHERE code = ?"):
            def racing_lookup(*a, **kw):
                hits = real(*a, **kw)
                with closing(sqlite3.connect(self.db_path)) as conn, conn:
                    conn.execute(change, (self.parent,))
                return hits
            with mock.patch("steer_cli.query_operator_db_cards", side_effect=racing_lookup):
                rc, out, err = self.cli("reply", self.parent, TEXT, "--db", str(self.db_path))
            self.assertNotEqual(rc, 0, change)
            self.assertNotIn("OK sent", out)
            # no child, and in particular no standalone notice when the parent vanished
            self.assertEqual([r for r in self.rows() if r["code"] != self.parent], [], change)
            with closing(sqlite3.connect(self.db_path)) as conn, conn:
                conn.execute("DELETE FROM items")
            self.parent = self.desk.create_item(owner="product", kind="action", subject="Install the gate",
                                                body="Run the gate install.", target_agent="product-lead")["code"]

    def _clone_parent_as(self, code):
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(items)") if r[1] != "id"]
            sel = ", ".join("?" if c == "code" else c for c in cols)
            conn.execute(f"INSERT INTO items ({', '.join(cols)}) SELECT {sel} FROM items WHERE code = ?", (code, self.parent))

    def test_ambiguous_parent_codes_are_refused_by_the_cli_and_the_insert(self):
        self._clone_parent_as(self.parent.lower())
        rc, out, err = self.cli("reply", self.parent, TEXT, "--db", str(self.db_path))
        self.assertNotEqual(rc, 0)
        self.assertIn("ambiguous", err + out)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.desk.create_item(owner="product", kind="notice", subject="s", body="b", reply_to=self.parent)
        self.assertEqual(len(self.rows()), 2)

    def test_desk_insert_requires_a_unique_open_unfolded_same_owner_parent(self):
        make = lambda **kw: self.desk.create_item(**{"owner": "product", "kind": "notice", "subject": "s", "body": "b", **kw})
        with self.assertRaisesRegex(ValueError, "not found"):
            make(reply_to="PS999")
        with self.assertRaisesRegex(ValueError, "not found"):
            make(owner="ops", reply_to=self.parent)
        for bad in ({"topic_key": "t:1"}, {"closes_codes": [self.parent]}, {"kind": "question"},
                    {"parent_code": "PS2"}, {"options": [{"key": "A", "label": "Go"}]}):
            with self.assertRaises(ValueError, msg=bad):
                make(reply_to=self.parent, **bad)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("UPDATE items SET folded_into = 'PS9' WHERE code = ?", (self.parent,))
        with self.assertRaisesRegex(ValueError, "closed"):
            make(reply_to=self.parent)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("UPDATE items SET folded_into = NULL WHERE code = ?", (self.parent,))
        res = make(reply_to=self.parent.lower())
        child = {r["code"]: r for r in self.rows()}[res["code"]]
        self.assertEqual(child["parent_code"], self.parent)
        self.assertEqual(len(self.rows()), 2)

    def test_operator_db_path_with_url_characters_is_read_in_place(self):
        odd = Path(self.tmp.name) / "odd#dir?x%"
        odd.mkdir()
        db = odd / "desk.db"
        d2 = desk_d.DeskDaemon(db)
        self.addCleanup(d2.close)
        code = d2.create_item(owner="product", kind="action", subject="Install", body="Run it.")["code"]
        before = sorted(p.name for p in Path(self.tmp.name).iterdir())
        rc, out, err = self.cli("reply", code, TEXT, "--db", str(db), "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["parent_code"], code)
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), before)

if __name__ == "__main__":
    unittest.main()
