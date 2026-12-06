#!/usr/bin/env python3
"""Tests for deck_views.py server view-model fields and byte-exact parity with shared/steer_core.js."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_views


class DeckViewsViewModelTests(unittest.TestCase):
    def test_serialize_item_enriches_canonical_view_model_and_preserves_raw_fields(self) -> None:
        raw_item = {
            "id": 7,
            "code": "OS7",
            "kind": "action",
            "owner": "ops",
            "status": "open",
            "urgency": "normal",
            "subject": "Rotate webhook secret",
            "body": "Detailed body that should be deduped on the feed when Unblocks is set.",
            "context": "## Rotate command\n```bash\nsteer-ctl rotate --env staging\n```\n\n## Draft note\n> Rotated and verified.",
            "action_meta_json": json.dumps({
                "unblocks": "Unblocks staging webhook smoke tests.",
                "hint": "~60s",
                "steps": ["Open dashboard", "Rotate secret", "Verify smoke test"],
            }),
            "links_json": json.dumps([{"label": "Dashboard", "url": "https://example.com/settings"}]),
            "options_json": "[]",
            "revision_count": 2,
        }
        ser = deck_views.serialize_item(dict(raw_item))
        # Raw fields preserved for backwards compatibility
        self.assertEqual(ser["subject"], "Rotate webhook secret")
        self.assertEqual(ser["action_meta"]["hint"], "~60s")
        self.assertEqual(len(ser["action_meta"]["steps"]), 3)

        # Canonical pre-computed view-model fields
        self.assertEqual(ser["feed_summary"], "Unblocks staging webhook smoke tests.")
        self.assertEqual(ser["step_count"], 3)
        self.assertTrue(ser["has_details"])
        self.assertTrue(ser["has_commands"])
        self.assertEqual(ser["copy_blocks"], [
            {"label": "BASH", "lang": "bash", "code": "steer-ctl rotate --env staging"}
        ])
        self.assertEqual(ser["context_blocks"], [
            {"type": "heading", "level": 2, "text": "Rotate command"},
            {"type": "code", "label": "BASH", "lang": "bash", "code": "steer-ctl rotate --env staging"},
            {"type": "heading", "level": 2, "text": "Draft note"},
            {"type": "quote", "text": "Rotated and verified."},
        ])
        self.assertEqual(ser["badges"], [
            {"kind": "primitive", "label": "Action", "tone": "action"},
            {"kind": "hint", "label": "~60s", "tone": "muted"},
            {"kind": "revision", "label": "v2", "tone": "muted"},
        ])

    def test_parity_with_shared_steer_core_js(self) -> None:
        fixtures = [
            {
                "kind": "action",
                "subject": "Rotate staging key",
                "body": "Paste the rotated key.",
                "context": "### Scopes\n```copy\nIssue: Write\n```\n\n> Ready for review.",
                "action_meta": {"unblocks": "Staging deploy", "hint": "~60s", "steps": ["Step 1", "Step 2"]},
                "links": [],
                "revision_count": 1,
                "urgency": "normal",
            },
            {
                "kind": "action",
                "subject": "Check DNS",
                "body": "Confirm TTL is 60s before cutover.",
                "context": "",
                "action_meta": {"steps": ["Inspect apex record"]},
                "links": [],
                "revision_count": 1,
                "urgency": "urgent",
            },
            {
                "kind": "question",
                "subject": "Ship behind 20% flag?",
                "body": "Ship behind 20% flag?",
                "context": "# Overview\nRollout notes with **bold** and `code`.\n\n- Flag at 20%\n- Watch error rate\n\n1. Enable staging\n2. Enable prod\n\n```bash\ncurl -fsS https://example.com/healthz\n```\n\n> Approved for 20% rollout.",
                "links": [],
                "revision_count": 3,
                "urgency": "normal",
            },
            {
                "kind": "alert",
                "subject": "API 500 spike",
                "body": "Fallback body",
                "context": "",
                "alert_meta": {"severity": "urgent", "breakdown": {"body": "Null token on retry path."}},
                "links": [],
                "revision_count": 1,
                "urgency": "urgent",
            },
        ]
        py_results = [deck_views.compute_item_view_model(f) for f in fixtures]

        core_path = ROOT / "shared" / "steer_core.js"
        node_code = (
            f"const core = await import({json.dumps(str(core_path))});"
            f"const fixtures = {json.dumps(fixtures)};"
            "const out = fixtures.map(f => ({"
            "  feed_summary: core.buildFeedSummary(f),"
            "  copy_blocks: core.extractCopyBlocks(f.body, f.context),"
            "  context_blocks: core.parseContextBlocks(f.context),"
            "  step_count: core.normalizeActionMeta(f.action_meta).steps.length,"
            "  badges: core.cardBadges(f),"
            "}));"
            "console.log(JSON.stringify({"
            "  items: out,"
            "  quotes: core.parseDraftQuotes(fixtures[0].context),"
            "  dur: [core.formatDuration(45), core.formatDuration(135), core.formatDuration(7260)],"
            "}));"
        )
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", node_code],
            capture_output=True, text=True, timeout=15, check=True,
        )
        js_data = json.loads(proc.stdout)
        for idx, (py_vm, js_vm) in enumerate(zip(py_results, js_data["items"])):
            self.assertEqual(py_vm["feed_summary"], js_vm["feed_summary"], f"feed_summary mismatch on fixture {idx}")
            self.assertEqual(py_vm["copy_blocks"], js_vm["copy_blocks"], f"copy_blocks mismatch on fixture {idx}")
            self.assertEqual(py_vm["context_blocks"], js_vm["context_blocks"], f"context_blocks mismatch on fixture {idx}")
            self.assertEqual(py_vm["step_count"], js_vm["step_count"], f"step_count mismatch on fixture {idx}")
            self.assertEqual(py_vm["badges"], js_vm["badges"], f"badges mismatch on fixture {idx}")

        self.assertEqual(js_data["quotes"], [{"label": "Scopes", "text": "Ready for review."}])
        self.assertEqual(js_data["dur"], ["45s", "2m", "2h 1m"])

    def test_reply_receipt_strips_wire_prefixes_and_matches_steer_core_js(self) -> None:
        cases = [
            (
                {"status": "delivered", "reply_text": "steer: Okay, keep it clean."},
                {"actor_label": "You replied", "delivery_label": "✓ Delivered", "clean_text": "Okay, keep it clean."},
            ),
            (
                {"status": "answered", "reply_text": "note: Follow up Monday."},
                {"actor_label": "You replied", "delivery_label": "Sending…", "clean_text": "Follow up Monday."},
            ),
            (
                {"status": "delivered", "reply_text": "A: 20% rollout"},
                {"actor_label": "You chose A", "delivery_label": "✓ Delivered", "clean_text": "20% rollout"},
            ),
            (
                {"status": "delivered", "reply_text": "Done"},
                {"actor_label": "You marked Done", "delivery_label": "✓ Delivered", "clean_text": ""},
            ),
            (
                {"status": "delivered", "reply_text": "Done: verified live"},
                {"actor_label": "You marked Done", "delivery_label": "✓ Delivered", "clean_text": "verified live"},
            ),
            (
                {"status": "delivered", "reply_text": "Acknowledged"},
                {"actor_label": "You acknowledged", "delivery_label": "✓ Delivered", "clean_text": ""},
            ),
            (
                {"status": "delivered", "reply_text": "yes"},
                {"actor_label": "You approved", "delivery_label": "✓ Delivered", "clean_text": ""},
            ),
            (
                {"status": "delivered", "reply_text": "no: wait until next week"},
                {"actor_label": "You declined", "delivery_label": "✓ Delivered", "clean_text": "wait until next week"},
            ),
            (
                {"status": "delivered", "reply_text": "hold"},
                {"actor_label": "You held", "delivery_label": "✓ Delivered", "clean_text": ""},
            ),
        ]
        for raw, expected in cases:
            ser = deck_views.serialize_item({
                "id": 1, "code": "OS1", "kind": "question", "owner": "ops",
                "subject": "Test", "body": "Body", "context": "",
                "options_json": "[]", "links_json": "[]",
                **raw,
            })
            # Stored wire reply_text is never mutated
            self.assertEqual(ser["reply_text"], raw["reply_text"])
            self.assertEqual(ser["reply_receipt"], expected)

        core_path = ROOT / "shared" / "steer_core.js"
        payload = [raw for raw, _ in cases]
        node_code = (
            f"const core = await import({json.dumps(str(core_path))});"
            f"const cases = {json.dumps(payload)};"
            "console.log(JSON.stringify(cases.map(c => core.formatReplyReceipt(c))));"
        )
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", node_code],
            capture_output=True, text=True, timeout=15, check=True,
        )
        js_receipts = json.loads(proc.stdout)
        for (_, expected), js_r in zip(cases, js_receipts):
            self.assertEqual(js_r, expected)


if __name__ == "__main__":
    unittest.main()
