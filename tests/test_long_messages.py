"""A long reply or thought dump arrives whole: stored in full, delivered in ordered gate-safe parts, never cut."""
from __future__ import annotations

import base64
import random
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import deck_attachments
import deck_pwa
import desk_d
import steer_cli
import steer_config
import steer_validate

ROOT = Path(__file__).resolve().parents[1]
LIMIT = steer_validate.MAX_OPERATOR_TEXT
WORDS = "please check that the new plan covers every team before we ship it on Friday morning".split()


def words(size: int, *, seed: int = 1, breaks: float = 0.02) -> str:
    """SIZE characters of numbered prose with line and paragraph breaks, so a lost or swapped piece shows."""
    rng = random.Random(seed)
    out, n = [], 0
    while n < size:
        chunk = f"{len(out)}-{rng.choice(WORDS)}" + (rng.choice(["\n", "\n\n"]) if rng.random() < breaks else " ")
        out.append(chunk)
        n += len(chunk)
    return "".join(out)[: size - 4].rstrip().ljust(size - 4, "x") + " END"


def squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def joined(parts) -> str:
    """The delivered parts as the one text the agent reads: continuation headers and footers off."""
    out = []
    for part in parts:
        part = re.sub(r"\ADesk for [^\n]*continuation \d+/\d+\):\n", "", part)
        out.append(re.sub(r"\n\[continued in part \d+/\d+\]\Z", "", part))
    return " ".join(out)


class SplitTests(unittest.TestCase):
    def check(self, text, urls=(), tail=""):
        parts = desk_d.split_gate_prompts(text, list(urls), tail, code="PS123")
        self.assertLessEqual(len(parts), desk_d.MAX_PROMPT_PARTS)
        self.assertLessEqual(max(map(len, parts)), desk_d.MAX_GATE_PROMPT_CHARS)
        self.assertEqual(squash(joined(parts)), squash(text + desk_d.format_links_block(list(urls)) + tail))
        for idx, part in enumerate(parts[1:], 2):
            self.assertIn(f"continuation {idx}/{len(parts)}):", part.split("\n", 1)[0])
            self.assertTrue(parts[idx - 2].endswith(f"[continued in part {idx}/{len(parts)}]"))
        return parts

    def test_a_full_message_with_full_links_and_files_always_fits(self) -> None:
        urls = [f"https://example.com/{n}/" + "a" * 700 for n in range(4)]
        tail = "\nLocal attached files:\n  - /srv/steer/uploads/" + "b" * 400
        self.assertGreater(len(desk_d.format_links_block(urls)) + len(tail), 3300)
        size = desk_d.MAX_INBOUND_DUMP_TEXT + 1500  # the prompt's own header, hint and priority line
        shapes = {
            "prose": words(size),
            "no spaces": "x" * size,
            "long paragraphs": ("p" * 2300 + "\n\n" + "q" * 1300 + " ") * (size // 3603),
            "long lines": ("p" * 2240 + "\n") * (size // 2241),
            # Every word ends just past half a part, where the loose pass takes it: that pass alone needs too many.
            "long words": ("w" * 1900 + " ") * (size // 1901),
        }
        loose = desk_d._cut_prompt(shapes["long words"].rstrip(), 3767, 3700, 3300, 0.6, 0.5)
        self.assertGreater(len(loose), desk_d.MAX_PROMPT_PARTS)
        for name, text in shapes.items():
            for extra in ((), (urls, tail)):
                with self.subTest(shape=name, extras=bool(extra)):
                    parts = self.check(text, *extra)
                    for url in extra[0] if extra else ():
                        self.assertIn(url, parts[-1])

    def test_random_breaks_lose_nothing(self) -> None:
        for seed in range(120):
            rng = random.Random(seed)
            with self.subTest(seed=seed):
                self.check(words(rng.randrange(3000, LIMIT), seed=seed, breaks=rng.choice([0, 0.002, 0.02, 0.3])),
                           ["https://example.com/" + "a" * rng.randrange(1, 1900)], "x" * rng.randrange(0, 1200))

    def test_links_survive_a_last_part_with_no_break_in_it(self) -> None:
        """An unbroken end longer than the room beside the links used to push the links out of the prompt."""
        urls = ["https://example.com/" + "a" * 1900, "https://example.com/" + "b" * 1000]
        for size in range(3700, 7600, 97):
            with self.subTest(size=size):
                self.assertTrue(self.check("x" * size, urls)[-1].endswith(urls[-1]))

    def test_text_that_cannot_fit_is_refused_not_cut(self) -> None:
        with self.assertRaisesRegex(ValueError, "over 32,000 characters"):
            desk_d.split_gate_prompts(words(70_000))
        with self.assertRaisesRegex(ValueError, "over 32,000 characters"):
            desk_d.split_gate_prompts(words(9000), max_parts=2)


class RecordingTransport:
    def __init__(self):
        self.sent = []

    def deliver(self, owner, target_agent, prompt_text):
        self.sent.append((owner, prompt_text))
        return "delivered", "ok"


class RoundTripTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "desk.db"
        self.transport = RecordingTransport()
        self.app = deck_pwa.DeckApp(db_path=self.db, token="long-message-token", transport=self.transport,
                                    config=steer_config.load_steer_config(use_starter_only=True))
        timer = patch("deck_pwa.threading.Timer")
        timer.start()
        self.addCleanup(timer.stop)
        d = desk_d.DeskDaemon(self.db)
        self.addCleanup(d.close)
        self.d = d

    def card(self, **extra):
        return self.d.create_item(owner="product", target_agent="product-orchestrator", kind="question",
                                  subject="Plan", body="Tell me your plan.", context="## Plan\n- Ready", **extra)["code"]

    def assert_delivered_whole(self, text: str, owner: str) -> str:
        self.assertEqual({o for o, _ in self.transport.sent}, {owner})
        got = joined(p for _, p in self.transport.sent)
        self.assertIn(squash(text), squash(got))
        self.assertNotIn("truncated", got)
        self.assertLessEqual(max(len(p) for _, p in self.transport.sent), desk_d.MAX_GATE_PROMPT_CHARS)
        left = self.d.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status != 'delivered'").fetchone()[0]
        self.assertEqual(left, 0, "one drain sends every part")
        return got

    def test_reply_is_stored_and_delivered_whole(self) -> None:
        for size in (4_001, 17_000, 25_000, LIMIT):
            with self.subTest(size=size):
                self.transport.sent.clear()
                code, note = self.card(), words(size, seed=size)
                self.assertEqual(len(note), size)
                res = self.app.decide(code, "steer", note, links=["https://example.com/plan"])
                self.assertEqual(res["reply"], f"steer: {note}")
                self.assertEqual(self.app.get_item(code)["reply_text"], f"steer: {note}")
                self.assertIn("https://example.com/plan", self.assert_delivered_whole(note, "product"))

    def test_dump_is_stored_and_delivered_whole(self) -> None:
        code = self.card()
        self.app.decide(code, "steer", "go")
        for kind, kwargs, owner in (
            ("chosen team", {"owner": "product"}, "product"),
            ("follow-up", {"owner": "product", "parent_code": code}, "product"),
            ("no team", {}, desk_d.LOCAL_OWNER),
        ):
            for size in (17_000, LIMIT):
                with self.subTest(kind=kind, size=size):
                    self.transport.sent.clear()
                    text = words(size, seed=size)
                    res = self.app.submit_dump(text, **kwargs)
                    self.assertEqual(res["status"], "routed")
                    self.assertEqual(self.app.get_item(res["routes"][0]["code"])["body"], text)
                    self.assert_delivered_whole(text, owner)

    def test_a_dump_the_router_cannot_place_keeps_every_word_for_the_tap(self) -> None:
        seen = []
        self.app.brain_dump_router = lambda payload: seen.append(payload["text"]) or [{"action": "clarify"}]
        text = words(LIMIT)
        res = self.app.submit_dump(text)
        self.assertEqual((res["status"], seen), ("needs_clarify", [text]))
        options = self.app.get_item(res["clarify_code"])["options"]
        pick = next(o for o in options if o["label"].lower().startswith("product"))
        self.app.decide(res["clarify_code"], "option", f"{pick['key']}: {pick['label']}")
        self.d.drain_deliveries()
        self.assert_delivered_whole(text, "product")

    def test_over_the_limit_is_refused_with_nothing_stored(self) -> None:
        code = self.card()
        before = [self.d.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("items", "deliveries", "inbound")]
        with self.assertRaisesRegex(ValueError, "over 32,000 characters"):
            self.app.decide(code, "steer", "x" * (LIMIT + 1))
        with self.assertRaisesRegex(ValueError, "over 32,000 characters"):
            self.app.submit_dump("x " * LIMIT, owner="product")
        with self.assertRaisesRegex(ValueError, "over 32,000 characters"):
            self.d.ingest_inbound(rowid=7, text="product: " + "x " * LIMIT)
        after = [self.d.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("items", "deliveries", "inbound")]
        self.assertEqual(after, before)
        self.assertEqual(self.app.get_item(code)["status"], "open")

    def test_attached_text_gives_way_to_the_operators_words(self) -> None:
        files = [{"name": f"notes-{n}.md", "data_b64": base64.b64encode((f"file {n} " * 1300).encode()).decode()} for n in range(3)]
        for size in (200, 30_000, LIMIT):
            with self.subTest(size=size):
                self.transport.sent.clear()
                text = words(size)
                self.app.decide(self.card(), "steer", text, attachments=files)
                got = squash(joined(p for _, p in self.transport.sent))
                self.assertIn(squash(text), got)
                self.assertIn("[Attachedfiles:notes-0.md,notes-1.md,notes-2.md]", got)
        with_room = deck_attachments.add_file_text("Hi", [{"name": "a.md"}, {"name": "b.md"}], ["n" * 40_000, "small"])
        self.assertLessEqual(len(with_room), desk_d.MAX_INBOUND_DUMP_TEXT)
        self.assertIn("[truncated; full file attached]", with_room)
        self.assertIn("\n\nsmall\n\n[Attached files: a.md, b.md]", with_room)

    def test_undo_takes_back_every_part_and_lists_stay_small(self) -> None:
        code = self.card()
        res = self.app.decide(code, "steer", words(LIMIT), delay_seconds=6)
        row = next(w for w in self.app.get_state()["waiting"] if w["code"] == code)
        self.assertLessEqual(len(row["reply_text"]), 600)
        self.app.undo(code, res["decision_id"])
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'queued'").fetchone()[0], 0)
        self.assertEqual(self.app.get_item(code)["status"], "open")


class OneLimitTests(unittest.TestCase):
    def test_browser_server_and_cli_share_one_limit_and_no_box_cuts_text(self) -> None:
        js = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "static" / "js").glob("*.js")}
        self.assertEqual(int(re.search(r"const OPERATOR_TEXT_MAX = (\d+);", js["ui_helpers.js"]).group(1)), LIMIT)
        self.assertEqual((steer_cli.RESPOND_MAX_CHARS, steer_cli.MAX_DONE_NOTE_CHARS), (LIMIT, LIMIT))
        composer = js["ui_helpers.js"].split("function composerPillHtml", 1)[1].split("\n}\n", 1)[0]
        self.assertNotIn("maxlength", composer)
        for name in ("reply_dock.js", "context_composer.js", "routines.js"):
            self.assertNotRegex(js[name], r"value(\.trim\(\))?\.slice\(0, [A-Z]", name)


if __name__ == "__main__":
    unittest.main()
