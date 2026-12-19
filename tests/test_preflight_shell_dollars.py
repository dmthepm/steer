#!/usr/bin/env python3
"""Pre-flight `shell-ate-dollars`: money typed inside shell double quotes reaches the deck without its '$N'.

bash expands "$0" to the shell's name and "$1".."$9" to nothing, so "$0.74" lands as "bash.74", "$2.58" as ".58"
and "$4,000" as ",000". Such a card would ask the operator to approve wrong amounts, so it bounces. Also: a bare
URL link is labelled like its chip instead of showing the whole URL.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import inbox_sync
import steer_cli
import steer_validate

OPTS = [{"key": "A", "label": "Reply on the issue", "recommended": True}, {"key": "B", "label": "I will reply myself"}]
# The flagged shape: "$106.43", "$0.74", "$107.17", "$2.58" and "$209.75" typed inside double quotes.
EATEN_CONTEXT = (
    "## Live readback\n- Posted: Vendor 06.43\n- Posted: Vendor bash.74\n"
    "- Total: 07.17 (settled with .58 hosting in 09.75 autopay)"
)
CLEAN_CONTEXT = (
    "## Live readback\n- Posted: Vendor $106.43\n- Posted: Vendor $0.74\n"
    "- Total: $107.17 (settled with $2.58 hosting in $209.75 autopay)"
)


def question(**extra):
    card = {"kind": "question", "subject": "Confirm the two vendor charges?", "body": "Want me to confirm both charges?",
            "context": CLEAN_CONTEXT, "options": OPTS}
    card.update(extra)
    return card


def problem(card):
    options, _ = steer_validate.parse_card_options(card.get("options"))
    return steer_validate.preflight_card_problem(card, card.get("subject", ""), options, False)


class ShellDollarTests(unittest.TestCase):
    def test_the_flagged_card_bounces_with_a_fix_and_the_clean_one_passes(self):
        self.assertEqual(problem(question(context=EATEN_CONTEXT)), "shell-ate-dollars")
        self.assertIsNone(problem(question()))
        errors, _ = steer_cli.validate_card_payload(question(context=EATEN_CONTEXT))
        self.assertTrue(any(e.startswith("shell-ate-dollars: a dollar amount lost its '$N'") for e in errors), errors)
        self.assertIn("single quotes", steer_validate.PREFLIGHT_FIXES["shell-ate-dollars"])

    def test_each_eaten_shape_bounces_alone(self):
        for text in ("Vendor bash.74 posted", "about ~bash.12/mo", "-bash.5 left", "zsh.20 a month", "dash.99",
                     "with .58 hosting", "~.56/mo total", "holds (.83) today", ".58 at line start",
                     "the ,000 transfer", "holds (,560.83)", ",100 founder inflows"):
            with self.subTest(text=text):
                self.assertEqual(problem(question(context=f"## Facts\n- {text}")), "shell-ate-dollars")

    def test_every_operator_facing_field_is_checked(self):
        self.assertEqual(problem(question(subject="Approve bash.74 refund?")), "shell-ate-dollars")
        self.assertEqual(problem(question(body="Want me to pay the .58 fee?")), "shell-ate-dollars")
        bad_opt = [{"key": "A", "label": "Pay it", "detail": "Pay ,000 today"}, {"key": "B", "label": "Hold"}]
        self.assertEqual(problem(question(options=bad_opt)), "shell-ate-dollars")
        bad_label = [{"key": "A", "label": "Pay bash.50"}, {"key": "B", "label": "Hold"}]
        self.assertEqual(problem(question(options=bad_label)), "shell-ate-dollars")
        action = {"kind": "action", "subject": "Top up the account", "body": "One step.",
                  "action_meta": {"unblocks": "Keeps the line live.", "steps": ["Add .50 credit"]}}
        self.assertEqual(problem(action), "shell-ate-dollars")
        action["action_meta"] = {"unblocks": "Keeps the line live for ,000 calls.", "steps": ["Add credit"]}
        self.assertEqual(problem(action), "shell-ate-dollars")
        # A copy-ready draft is prose the operator will send: it is checked too.
        draft = "## Draft\n```copy\nBoth posted: $106.43 and bash.74.\n```"
        self.assertEqual(problem(question(context=draft)), "shell-ate-dollars")

    def test_real_money_numbers_and_code_are_left_alone(self):
        for text in ("$0.74 and $2.58 and $4,000", "1,000 rows", "0.5 GB", "v1.58 shipped", "deploy.sh.1 rotated",
                     "ops/bash.1 log", "flash.12 build", "12.5% of 3.14", "Q4,2026", "a, 300 items", ".25% fee",
                     "see .gitignore", "$1,560.83 held", "x.58 suffix"):
            with self.subTest(text=text):
                self.assertIsNone(problem(question(context=f"## Facts\n- {text}")))
        css = "## Snippet\n```css\n.chip { opacity: .85; }\n```"
        self.assertIsNone(problem(question(context=css)))
        # After a code fence closes, prose is checked again.
        self.assertEqual(problem(question(context=css + "\n\n- Total .58 left")), "shell-ate-dollars")

    def test_the_gate_bounces_it_before_the_deck(self):
        with tempfile.TemporaryDirectory() as tmp:
            desk = desk_d.DeskDaemon(Path(tmp) / "desk.db")
            self.addCleanup(desk.close)
            inbox = Path(tmp) / "inbox"
            inbox.mkdir(mode=0o700)
            for n, card in enumerate((question(context=EATEN_CONTEXT), question()), 1):
                payload = json.dumps(card).encode()
                d = inbox / f"ops-{n}.d"
                d.mkdir(mode=0o700)
                (d / "steer-card.json").write_bytes(payload)
                (inbox / f"ops-{n}.json").write_text(json.dumps({
                    "id": f"ops-{n}", "business": "ops", "from": "ops-orchestrator", "text": "desk-card",
                    "file": {"path": str(d / "steer-card.json"), "size": len(payload),
                             "sha256": hashlib.sha256(payload).hexdigest()}}))
            rejected = []
            with mock.patch.object(desk.transport, "deliver"):
                created = inbox_sync.ingest_business_card_drops(desk, inbox, rejected_out=rejected)
            reasons = " ".join(str(r) for r in rejected)
            self.assertEqual(len(created), 1, (created, reasons))
            self.assertIn("shell-ate-dollars", reasons)


class BareLinkLabelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "desk.db"
        self.desk = desk_d.DeskDaemon(self.db_path)
        self.addCleanup(self.desk.close)

    def labels(self, links):
        code = self.desk.create_item(owner="ops", kind="notice", subject="Status", body="Nothing moved.", links=links)["code"]
        with sqlite3.connect(self.db_path) as conn:
            stored = json.loads(conn.execute("SELECT links_json FROM items WHERE code = ?", (code,)).fetchone()[0])
        return [lk["label"] for lk in stored]

    def test_a_bare_url_reads_as_its_chip_and_a_named_link_keeps_its_name(self):
        issue = "https://linear.app/acme/issue/ENG-214"
        pr = "https://github.com/acme/app/pull/12"
        self.assertEqual(self.labels([
            {"label": issue, "url": issue, "kind": "issue"},
            {"label": "", "url": pr, "kind": "pr"},
            {"url": issue + "/", "label": issue},
            {"label": "Vendor charges question", "url": issue, "kind": "issue"},
        ]), ["ENG-214", "PR #12", "ENG-214", "Vendor charges question"])

    def test_the_cli_bare_link_lands_labelled(self):
        parsed = steer_cli.parse_link_flag("https://linear.app/acme/issue/ENG-214")
        self.assertEqual(self.labels([parsed]), ["ENG-214"])


if __name__ == "__main__":
    unittest.main()
