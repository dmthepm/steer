#!/usr/bin/env python3
"""4-axis Risk Strip: `steer ask --risk` writes one canonical `## Risk` context block, validated locally."""

from __future__ import annotations

import sys
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import steer_cli
import steer_validate

CANON = "## Risk\n- Undo: easy\n- Blast: team\n- Prod: live\n- Deps: few"


def _ask(*extra: str) -> dict:
    args = steer_cli.build_parser().parse_args([
        "ask", "--subject", "Merge the auth PR?", "--body", "Ready to merge. Tests are green.",
        "--opt", "A:Merge|rec", "--opt", "B:Hold", "--dry-run", *extra,
    ])
    return steer_cli.handle_ask_or_notice(args, kind="question", caller_user="operator", caller_biz=None)


class RiskFlagTests(unittest.TestCase):
    def test_comma_and_repeatable_forms_write_the_same_canonical_block_first(self) -> None:
        a = _ask("--context", "## Why\n- Tests: green", "--risk", "UNDO=Easy, blast=team,prod=live,deps=few")
        b = _ask("--context", "## Why\n- Tests: green", "--risk", "undo=easy", "--risk", "blast=team",
                 "--risk", "prod=live", "--risk", "deps=few")
        self.assertEqual(a["card"]["context"], CANON + "\n\n## Why\n- Tests: green")
        self.assertEqual(a["card"]["context"], b["card"]["context"])

    def test_risk_alone_becomes_the_context(self) -> None:
        self.assertEqual(_ask("--risk", "undo=easy,blast=team,prod=live,deps=few")["card"]["context"], CANON)

    def test_partial_unknown_and_bad_values_are_refused(self) -> None:
        for spec, needle in (
            ("undo=easy,blast=team", "missing prod, deps"),
            ("undo=easy,blast=team,prod=live,deps=few,cost=high", "unknown axis 'cost'"),
            ("undo=maybe,blast=team,prod=live,deps=few", "undo='maybe'"),
            ("undo,blast=team,prod=live,deps=few", "key=value"),
            ("undo=easy,undo=none,blast=team,prod=live,deps=few", "undo twice"),
        ):
            with self.subTest(spec=spec), self.assertRaises(steer_cli.SteerError) as ctx:
                _ask("--context", "x", "--risk", spec)
            self.assertIn(needle, str(ctx.exception))

    def test_risk_flag_beside_a_written_risk_section_is_refused(self) -> None:
        with self.assertRaises(steer_cli.SteerError) as ctx:
            _ask("--context", "## Risk\nCould log people out.", "--risk", "undo=easy,blast=team,prod=live,deps=few")
        self.assertIn("already has a ## Risk", str(ctx.exception))

    def test_notice_and_action_do_not_take_risk(self) -> None:
        parser = steer_cli.build_parser()
        for verb in ("notice", "action"):
            with self.subTest(verb=verb), self.assertRaises(SystemExit):
                with unittest.mock.patch("sys.stderr"):
                    parser.parse_args([verb, "--subject", "s", "--body", "b", "--risk", "undo=easy"])


class RiskBlockValidationTests(unittest.TestCase):
    def test_canonical_and_prose_risk_sections_pass(self) -> None:
        self.assertIsNone(steer_validate.risk_block_problem(CANON))
        self.assertIsNone(steer_validate.risk_block_problem("## Risk\nCould log people out for an hour."))
        self.assertIsNone(steer_validate.risk_block_problem("## Why\n- Undo: whatever"))
        self.assertIsNone(steer_validate.risk_block_problem("```\n## Risk\n- Undo: nope\n```"))

    def test_malformed_strip_blocks_are_named(self) -> None:
        for ctx, needle in (
            ("## Risk\n- Undo: easy", "missing blast, prod, deps"),
            ("## Risk\n- Undo: soon\n- Blast: team\n- Prod: live\n- Deps: few", "undo: 'soon'"),
            ("## Risk\n- Undo: easy\n- Undo: hard\n- Blast: team\n- Prod: live\n- Deps: few", "undo twice"),
            ("## Risk\n- Undo: easy\n- Cost: high", "'- Cost: high'"),
            (CANON + "\n\n" + CANON, "duplicate-risk-block"),
        ):
            with self.subTest(ctx=ctx):
                self.assertIn(needle, steer_validate.risk_block_problem(ctx) or "")

    def test_malformed_block_fails_preflight(self) -> None:
        with self.assertRaises(steer_cli.SteerError) as ctx:
            _ask("--context", "## Risk\n- Undo: easy")
        self.assertIn("malformed-risk-block", str(ctx.exception))

    def test_axes_match_the_shared_js_parser(self) -> None:
        core = (ROOT / "shared" / "steer_core.js").read_text(encoding="utf-8")
        for key, label, values in steer_validate.RISK_AXES:
            self.assertIn(f'["{key}", "{label}", [{", ".join(chr(34) + v + chr(34) for v in values)}]]', core)


if __name__ == "__main__":
    unittest.main()
