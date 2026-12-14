"""A card that answers a follow-up dump takes over the earlier open card on the same thread.

The operator sends a dump, then a second thought on it. An agent that answers each under its own topic used to
leave two open cards for one conversation. The new card now folds the earlier one, unless `--keep-open` is given.
Cards that fan out under a question or under a first dump stay side by side.
"""
from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import steer_cli
from test_owed_ledger import AB, OwedFixture


class FollowUpDumpFoldTests(OwedFixture):
    def dump(self, text: str, parent: str | None = None) -> str:
        self.tick()
        return self.d.submit_pwa_dump(text=text, parent_code=parent)["routes"][0]["code"]

    def thread(self) -> tuple[str, str]:
        """A dump and the operator's follow-up on it: (first, follow-up)."""
        first = self.dump("ops: write the playbook up")
        follow = self.dump("and fold the skills upgrade into it", parent=first)
        row = self.d.conn.execute("SELECT kind, parent_code FROM items WHERE code = ?", (follow,)).fetchone()
        self.assertEqual((row["kind"], row["parent_code"]), ("dump", first))
        return first, follow

    def open_codes(self) -> list[str]:
        return sorted(i["code"] for i in self.d.open_items())

    def folded_into(self, code: str) -> str | None:
        return self.d.conn.execute("SELECT folded_into FROM items WHERE code = ?", (code,)).fetchone()[0]

    def test_a_card_on_the_follow_up_folds_the_earlier_card_on_the_same_thread(self) -> None:
        first, follow = self.thread()
        earlier = self.ask("Playbook plan", parent_code=first, topic_key="d1-playbook")
        self.tick()
        res = self.d.create_item(owner="ops", kind="question", subject="Playbook plan with skills", body="Pick.",
                                 options=AB, parent_code=follow, topic_key="d2-skills-upgrade")
        self.assertEqual(res["folded"], [earlier])
        self.assertEqual(self.open_codes(), [res["code"]], "one conversation shows one card")
        row = self.d.conn.execute("SELECT status, folded_into, reply_text FROM items WHERE code = ?", (earlier,)).fetchone()
        self.assertEqual((row["status"], row["folded_into"]), ("delivered", res["code"]))
        self.assertIn("follow-up", row["reply_text"])

    def test_keep_open_leaves_both_cards(self) -> None:
        first, follow = self.thread()
        earlier = self.ask("Playbook plan", parent_code=first)
        res = self.d.create_item(owner="ops", kind="question", subject="A separate question", body="Pick.",
                                 options=AB, parent_code=follow, keep_open=True)
        self.assertNotIn("folded", res)
        self.assertEqual(self.open_codes(), sorted([earlier, res["code"]]))

    def test_fan_out_under_a_question_or_a_first_dump_is_untouched(self) -> None:
        question = self.ask("Which tax calls?")
        self.tap(question)
        calls = [self.ask(f"Tax call {n}", parent_code=question, topic_key=f"tax-call-{n}") for n in (3, 4, 5)]
        self.assertEqual(self.open_codes(), sorted(calls), "a question's children stand side by side")
        first = self.dump("ops: two things")
        pair = [self.ask(f"Thing {n}", parent_code=first, topic_key=f"thing-{n}") for n in (1, 2)]
        self.assertEqual(self.open_codes(), sorted(calls + pair), "a first dump is not a follow-up")

    def test_several_cards_on_the_follow_up_itself_stay_open(self) -> None:
        first, follow = self.thread()
        earlier = self.ask("Playbook plan", parent_code=first)
        one = self.ask("Part one", parent_code=follow, topic_key="part-1")
        two = self.ask("Part two", parent_code=follow, topic_key="part-2")
        self.assertEqual(self.folded_into(earlier), one)
        self.assertEqual(self.open_codes(), sorted([one, two]))

    def test_a_notice_folds_only_a_notice(self) -> None:
        first, follow = self.thread()
        question = self.ask("Playbook plan", parent_code=first)
        fyi = self.d.create_item(owner="ops", kind="notice", subject="Noted", body="Working on it.", parent_code=first)["code"]
        self.tick()
        res = self.d.create_item(owner="ops", kind="notice", subject="Noted, with skills", body="Working on both.",
                                 parent_code=follow)
        self.assertEqual(res["folded"], [fyi])
        self.assertEqual(self.open_codes(), sorted([question, res["code"]]), "a notice never removes a question")

    def test_answered_snoozed_and_other_threads_are_left_alone(self) -> None:
        first, follow = self.thread()
        answered = self.ask("Already answered", parent_code=first, topic_key="answered")
        self.tap(answered)
        snoozed = self.ask("Set aside", parent_code=first, topic_key="snoozed")
        self.d.snooze_item(snoozed, (self.now + dt.timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        other_dump = self.dump("ops: unrelated")
        unrelated = self.ask("Unrelated", parent_code=other_dump, topic_key="unrelated")
        res = self.d.create_item(owner="ops", kind="question", subject="On the follow-up", body="Pick.", options=AB,
                                 parent_code=follow)
        self.assertNotIn("folded", res)
        self.assertEqual([self.folded_into(c) for c in (answered, snoozed, unrelated)], [None, None, None])
        self.assertIn(unrelated, self.open_codes())

    def test_a_follow_up_dump_itself_never_folds_a_card(self) -> None:
        first, follow = self.thread()
        earlier = self.ask("Playbook plan", parent_code=first)
        self.dump("a third thought", parent=follow)
        self.assertEqual(self.open_codes(), [earlier])


class KeepOpenFlagTests(unittest.TestCase):
    def test_every_card_verb_takes_the_flag_and_the_payload_is_checked(self) -> None:
        parser = steer_cli.build_parser()
        for verb in ("ask", "notice", "action"):
            args = parser.parse_args([verb, "--subject", "S", "--body", "B", "--parent", "D2", "--keep-open"])
            self.assertTrue(args.keep_open)
            self.assertFalse(parser.parse_args([verb, "--subject", "S", "--body", "B"]).keep_open)
        card = {"kind": "notice", "subject": "S", "body": "Body text.", "parent_code": "D2", "keep_open": "yes"}
        errors, _ = steer_cli.validate_card_payload(card, has_media=False, caller_biz=None)
        self.assertTrue(any(e.startswith("invalid-keep-open") for e in errors), errors)
        card["keep_open"] = True
        errors, _ = steer_cli.validate_card_payload(card, has_media=False, caller_biz=None)
        self.assertFalse(any(e.startswith("invalid-keep-open") for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
