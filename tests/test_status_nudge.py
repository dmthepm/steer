#!/usr/bin/env python3
"""A status nudge asks for a close with proof or a wait with a due time, never for a notice or parent card.
Fictional fixtures only."""

from __future__ import annotations

import io
import json
import re
import shlex
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for p in (ROOT, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import desk_d
import steer_cli
from test_owed_ledger import OwedFixture


class NudgeWordingTests(OwedFixture):
    def nudge_prompt(self, code: str) -> str:
        self.d.nudge_waiting_item(code, delay_seconds=0)
        row = self.d.conn.execute(
            "SELECT prompt_text FROM deliveries WHERE prompt_text LIKE 'Desk status nudge%' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row["prompt_text"]

    def test_nudge_asks_for_done_with_proof_or_an_ack_with_until(self) -> None:
        code = self.ask("Ship the sample reader?")
        self.tap(code)
        prompt = self.nudge_prompt(code)
        self.assertTrue(prompt.startswith(f"Desk status nudge for {desk_d.OWNER_NAME} ({code}, "), prompt)
        self.assertIn(f'If finished, close it now: `steer done {code} --proof "<what shipped, where to check>"`.', prompt)
        self.assertIn(f'If not, record the wait: `steer ack {code} "<next step> by <time>" --until "<time>" --send`.', prompt)
        self.assertIn("still owed in Working", prompt)
        self.assertIn(f"A notice never closes {code}.", prompt)
        for gone in ("What moved", "parent_code=", "follow-up Steer card", "notice --parent", "ask|action|notice"):
            self.assertNotIn(gone, prompt, "the nudge no longer asks for a status card")

    def test_formatter_carries_the_owner_flag_and_refuses_a_bad_code(self) -> None:
        text = desk_d.format_status_nudge("ab12", owner_flag=" --owner ops")
        self.assertIn('`steer done AB12 --proof "<what shipped, where to check>" --owner ops`', text)
        self.assertIn('`steer ack AB12 "<next step> by <time>" --until "<time>" --send --owner ops`', text)
        self.assertIn("<CODE>", desk_d.format_status_nudge("rm -rf"))

    def run_printed(self, command: str, fills: dict) -> tuple:
        """Fill the <...> slots of a printed command and run it through the CLI against this test's desk."""
        for slot, value in fills.items():
            command = command.replace(slot, value)
        self.assertNotIn("<", command, command)
        argv = shlex.split(command)
        self.assertEqual(argv[0], "steer")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch("steer_cli._stamp_provider"):
            rc = steer_cli.main(argv[1:] + ["--db", str(self.db_path)], override_user=steer_cli.OPERATOR_USERNAME,
                                snapshot_base_dir=self.root / "snaps")
        return rc, out.getvalue(), err.getvalue()

    def test_the_printed_commands_run_as_printed_and_record_the_wait_and_the_close(self) -> None:
        code = self.d.submit_pwa_dump(text="ops: renew the sample certificate")["routes"][0]["code"]
        wait_cmd, done_cmd = (None, None)
        for cmd in re.findall(r"`([^`]+)`", desk_d.format_status_nudge(code, owner_flag=" --owner ops")):
            if cmd.startswith("steer ack"):
                wait_cmd = cmd
            elif cmd.startswith("steer done"):
                done_cmd = cmd
        rc, out, err = self.run_printed(wait_cmd, {"<next step> by <time>": "Vendor replies by five", "<time>": "2h"})
        self.assertEqual(rc, 0, err)
        self.assertNotIn("NOT SENT", out + err)
        ack = json.loads(self.meta(f"waiting_ack:{code}"))
        self.assertEqual(ack["status"], "Vendor replies by five")
        self.assertTrue(ack.get("until"), "the printed ack recorded a due time")
        rc, out, err = self.run_printed(done_cmd, {"<what shipped, where to check>": "Renewed; the sample site shows next year"})
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(self.meta(f"waiting_ack:{code}")).get("closed_at"), "the printed done closed it")

    def test_reply_skill_answers_a_nudge_with_a_close_or_a_wait(self) -> None:
        replies = (ROOT / "skills" / "steer-card" / "references" / "replies.md").read_text(encoding="utf-8")
        row = next(line for line in replies.splitlines() if line.startswith("| `Desk status nudge"))
        self.assertIn('steer done <CODE> --proof "..."', row)
        self.assertIn('--until "<time>" --send', row)
        self.assertIn("Never answer with a notice", row)

    def test_steer_card_skill_states_one_close_rule(self) -> None:
        skill = (ROOT / "skills" / "steer-card" / "SKILL.md").read_text(encoding="utf-8")
        rule = next(line for line in skill.splitlines() if line.startswith("**Close rule:**"))
        for needle in ('steer done <CODE> --proof "<what shipped, where to check>"', "--closes <CODE>",
                       "A notice never closes it", 'steer ack <CODE> "<next step> by <time>" --until <time>'):
            self.assertIn(needle, rule)
        self.assertEqual(skill.count("**Close rule:**"), 1)


if __name__ == "__main__":
    unittest.main()
