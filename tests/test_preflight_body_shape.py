#!/usr/bin/env python3
"""Pre-flight body shape: the body is 2-3 sentences, lists live in context, and a big catch-up carries a picture."""
from __future__ import annotations

import hashlib
import json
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

# The flagged shape: every section of a catch-up packed into the body, context left empty, no picture.
SECTIONED_BODY = (
    "As of 04:20Z\nNothing needs you. Tomorrow morning: the release push, then one admin sitting.\n\n"
    "Since the last catch-up:\n- The planner is back after your login.\n- New errors now wake the support agent.\n"
    "- The test key is complete.\n\nMoving:\n- The agent check is down to two small findings.\n\n"
    "Watch: machine healthy, backups ran at 02:02Z."
)
CLEAN_BODY = "As of 04:20Z. Nothing needs you; tomorrow starts with the release push, then one admin sitting."
CLEAN_CONTEXT = (
    "## Shipped\n- Planner back after your login\n- New errors wake the support agent (S12)\n- Test key complete\n\n"
    "## Moving\n- Agent check: two small findings left\n- Waiting pill: in review\n\n"
    "## Watch\n- Machine healthy; backups ran at 02:02Z"
)


def problem(card, has_media=False):
    return steer_validate.preflight_card_problem(card, card.get("subject", ""), [], has_media)


def catchup(**extra):
    card = {"kind": "notice", "subject": "Ops catch-up: quiet night", "body": CLEAN_BODY,
            "context": CLEAN_CONTEXT, "topic_key": "catchup-ops"}
    card.update(extra)
    return card


class BodyShapeTests(unittest.TestCase):
    def test_sections_in_the_body_bounce_with_a_fix(self):
        card = catchup(body=SECTIONED_BODY, context="")
        self.assertEqual(problem(card), "body-holds-sections")
        errors, _ = steer_cli.validate_card_payload(card)
        self.assertTrue(any(e.startswith("body-holds-sections: the body is 2-3 plain sentences") for e in errors), errors)
        # Questions too: options or facts listed in the body belong in context.
        q = {"kind": "question", "subject": "Ship the plan?", "context": "## Why\n- Saves a day",
             "body": "Plan:\n- Merge the fix\n- Rerun checks\n- Tag the release", "options": [{"key": "A", "label": "Ship"}, {"key": "B", "label": "Hold"}]}
        self.assertEqual(steer_validate.preflight_card_problem(q, q["subject"], q["options"], False), "body-holds-sections")

    def test_three_bullets_bounce_but_two_or_a_fenced_list_do_not(self):
        three = {"kind": "notice", "subject": "Deploy finished", "body": "Done.\n- one\n- two\n- three"}
        self.assertEqual(problem(three), "body-holds-sections")
        numbered = {**three, "body": "Done.\n1. one\n2) two\n3. three"}
        self.assertEqual(problem(numbered), "body-holds-sections")
        two = {**three, "body": "Done. Two notes:\n- one\n- two"}
        self.assertIsNone(problem(two))
        fenced = {**three, "body": "Run this:\n```\n- one\n- two\n- three\n```"}
        self.assertIsNone(problem(fenced))
        # A "Key: value" sentence is not a section label.
        kv = {**three, "body": "Watch: machine healthy.\n- one\n- two"}
        self.assertIsNone(problem(kv))
        # One lead-in label with two findings is a sentence; two labelled sections are a report.
        self.assertIsNone(problem({**three, "body": "Tested live:\n1. Reload lands on the list.\n2. Drafts drop photos."}))
        self.assertEqual(problem({**three, "body": "Shipped:\n- one\n\nMoving:\n- two"}), "body-holds-sections")

    def test_big_catchup_without_a_picture_bounces_and_passes_with_one(self):
        card = catchup()
        self.assertEqual(problem(card), "catchup-needs-visual")
        errors, _ = steer_cli.validate_card_payload(card)
        self.assertTrue(any(e.startswith("catchup-needs-visual: a catch-up with 4 or more items needs a picture") for e in errors), errors)
        self.assertIsNone(problem(card, has_media=True))
        ok, _ = steer_cli.validate_card_payload(card, has_media=True)
        self.assertEqual(ok, [])
        # Subject alone marks a catch-up, on any kind.
        by_subject = catchup(topic_key="ops:status", kind="question", subject="Catch up: pick tonight's order",
                             options=[{"key": "A", "label": "Fix first"}, {"key": "B", "label": "Ship first"}])
        self.assertEqual(steer_validate.preflight_card_problem(by_subject, by_subject["subject"], by_subject["options"], False),
                         "catchup-needs-visual")

    def test_small_catchups_and_cards_about_catchups_are_left_alone(self):
        small = catchup(context="## Shipped\n- Planner back\n- Test key complete\n\n## Watch\n- Machine healthy")
        self.assertIsNone(problem(small))
        for topic, subject in (("catchup-v2", "Catch-me-up v2: put the ask first"),
                               ("d290-steerable-catchup-primitives", "Keep routines scheduled-only?"),
                               ("ops:status", "Status: four fixes landed")):
            self.assertIsNone(problem(catchup(topic_key=topic, subject=subject)), topic)

    def test_the_gate_bounces_both_shapes_before_the_deck(self):
        with tempfile.TemporaryDirectory() as tmp:
            desk = desk_d.DeskDaemon(Path(tmp) / "desk.db")
            self.addCleanup(desk.close)
            inbox = Path(tmp) / "inbox"
            inbox.mkdir(mode=0o700)
            for n, card in enumerate((catchup(body=SECTIONED_BODY, context=""), catchup(), catchup(context="")), 1):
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
            reasons = sorted(str(r) for r in rejected)
            self.assertEqual(len(created), 1, (created, reasons))   # the 2-sentence catch-up with no list passes
            self.assertTrue(any("body-holds-sections" in r for r in reasons), reasons)
            self.assertTrue(any("catchup-needs-visual" in r for r in reasons), reasons)


def gate_reasons(card):
    """Import one card through the real gate path; return (created count, rejection text)."""
    with tempfile.TemporaryDirectory() as tmp:
        desk = desk_d.DeskDaemon(Path(tmp) / "desk.db")
        try:
            inbox = Path(tmp) / "inbox"
            inbox.mkdir(mode=0o700)
            payload = json.dumps(card).encode()
            d = inbox / "ops-1.d"
            d.mkdir(mode=0o700)
            (d / "steer-card.json").write_bytes(payload)
            (inbox / "ops-1.json").write_text(json.dumps({
                "id": "ops-1", "business": "ops", "from": "ops-orchestrator", "text": "desk-card",
                "file": {"path": str(d / "steer-card.json"), "size": len(payload),
                         "sha256": hashlib.sha256(payload).hexdigest()}}))
            rejected = []
            with mock.patch.object(desk.transport, "deliver"):
                created = inbox_sync.ingest_business_card_drops(desk, inbox, rejected_out=rejected)
            return len(created), " ".join(str(r) for r in rejected)
        finally:
            desk.close()


class RendererSyntaxTests(unittest.TestCase):
    """Every list or heading form the deck renders counts, on the CLI and at the gate; fenced text never does."""

    def assert_both_routes(self, card, reason):
        errors, _ = steer_cli.validate_card_payload(card)
        n, rejected = gate_reasons(card)
        if reason is None:
            self.assertEqual(errors, [], card)
            self.assertEqual((n, rejected), (1, ""), card)
        else:
            self.assertTrue(any(e.startswith(reason + ":") for e in errors), (card, errors))
            self.assertEqual(n, 0, card)
            self.assertIn(reason, rejected, card)

    def test_body_forms_the_renderers_draw_are_counted(self):
        base = {"kind": "notice", "subject": "Deploy finished", "topic_key": "ops:deploy"}
        sectioned = {
            "bold headings": "Done.\n\n**Shipped**\n- one\n\n**Next**\n- two",
            "bold headings with colon": "Done.\n\n**Shipped:**\n- one\n\n**Next:**\n- two",
            "deep headings": "Done.\n\n#### Shipped\n- one\n\n###### Next\n- two",
            "ordered from 100": "Done.\n100. one\n101. two\n102. three",
            "ordered with paren": "Done.\n10) one\n11) two\n12) three",
            "plus bullets": "Done.\n+ one\n+ two\n+ three",
            "dot bullets": "Done.\n• one\n• two\n• three",
            "indented bullets": "Done.\n  - one\n  - two\n  - three",
        }
        for name, body in sectioned.items():
            with self.subTest(name):
                self.assert_both_routes({**base, "body": body}, "body-holds-sections")
        clean = {
            "fenced list": "Run this:\n```\n- one\n- two\n- three\n**A**\n**B**\n```",
            "long bold line is prose": "Done.\n\n**" + "x" * 95 + "**\n- one\n\n**" + "y" * 95 + "**\n- two",
            "bold inside a sentence": "Done. **Shipped** two fixes and **Next** is the push.\n- one\n- two",
            "horizontal rules": "Done.\n---\n***\nAll green.",
        }
        for name, body in clean.items():
            with self.subTest(name):
                self.assert_both_routes({**base, "body": body}, None)

    def test_catchup_items_in_any_rendered_list_form_need_a_picture(self):
        for name, ctx in {
            "plus bullets": "## Shipped\n+ one\n+ two\n+ three\n+ four",
            "dot bullets": "## Shipped\n• one\n• two\n• three\n• four",
            "ordered from 100": "## Shipped\n100. one\n101. two\n102. three\n103. four",
            "mixed": "## Shipped\n- one\n* two\n\n## Next\n1) three\n+ four",
        }.items():
            with self.subTest(name):
                self.assert_both_routes(catchup(context=ctx), "catchup-needs-visual")
        fenced = catchup(context="## Shipped\n- one\n- two\n- three\n\n```text\n+ four\n+ five\n```")
        self.assert_both_routes(fenced, None)


if __name__ == "__main__":
    unittest.main()
