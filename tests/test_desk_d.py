#!/usr/bin/env python3
"""Core DeskDaemon SQLite lifecycle and migration tests (public-clean)."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import steer_config


class DeskDaemonCoreTests(unittest.TestCase):
    def test_four_primitives_park_decide_undo_and_snooze(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            d = desk_d.DeskDaemon(db)
            try:
                q = d.create_item(
                    owner="product", target_agent="product-orchestrator",
                    kind="question", subject="Ship behind 20% flag?",
                    body="Ready for rollout.", context="## Plan\n- 20% flag",
                    options=[{"key": "A", "label": "20% rollout", "recommended": True}, {"key": "B", "label": "100%"}],
                )
                act = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="action", subject="Approve staging rollout checklist",
                    body="Verify release notes before shipping to staging.",
                    action_meta={"unblocks": "Staging tests", "hint": "~60s", "steps": ["Open dashboard", "Confirm checklist"]},
                )
                n = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="notice", subject="Build green", body="All checks passed.",
                )
                self.assertEqual(len(d.open_items()), 3)

                # Park & unpark Action card
                pk = d.park_action_item(act["code"], parked=True)
                self.assertTrue(pk["parked"])
                self.assertEqual([i["code"] for i in d.parked_action_items()], [act["code"]])
                self.assertEqual(len(d.open_items()), 2)

                unpk = d.park_action_item(act["code"], parked=False)
                self.assertFalse(unpk["parked"])
                self.assertEqual(len(d.open_items()), 3)

                # Decide + Undo
                dec = d.decide_item(q["code"], "option", "A: 20% rollout", delay_seconds=6)
                self.assertEqual(len(d.open_items()), 2)
                d.undo_decision(q["code"], decision_id=dec["decision_id"])
                self.assertEqual(len(d.open_items()), 3)

                # Snooze + Unsnooze
                d.snooze_item(n["code"], "2099-01-01T00:00:00Z")
                self.assertEqual(len(d.snoozed_items()), 1)
                d.unsnooze_item(n["code"])
                self.assertEqual(len(d.snoozed_items()), 0)
            finally:
                d.close()

    def test_done_decision_is_action_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                q = d.create_item(owner="product", target_agent="product-orchestrator", kind="question",
                                  subject="Ship it?", body="Ready.")
                n = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice",
                                  subject="Build green", body="All checks passed.")
                act = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="action",
                                    subject="Rotate key", body="Rotate.", action_meta={"steps": ["Rotate"]})
                for card in (q, n):
                    with self.assertRaisesRegex(ValueError, "only allowed on action cards"):
                        d.decide_item(card["code"], "done", "proof")
                self.assertEqual({i["code"] for i in d.open_items()}, {q["code"], n["code"], act["code"]})
                res = d.decide_item(act["code"], "done", "Rotated; smoke green")
                self.assertEqual(res["status"], "answered")
                row = d.conn.execute("SELECT reply_text FROM items WHERE code = ?", (act["code"],)).fetchone()
                self.assertEqual(row["reply_text"], "Done: Rotated; smoke green")
            finally:
                d.close()

    def test_legacy_db_migration_preserves_sequence_and_enables_action_kind(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "legacy.db"
            conn = sqlite3.connect(db)
            conn.executescript(
                """
                CREATE TABLE items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE NOT NULL,
                    owner TEXT NOT NULL,
                    target_agent TEXT NOT NULL,
                    urgency TEXT NOT NULL DEFAULT 'normal',
                    channel TEXT NOT NULL DEFAULT 'morning_paper',
                    kind TEXT NOT NULL DEFAULT 'question'
                        CHECK (kind IN ('question','approval','dump','notice')),
                    subject TEXT NOT NULL,
                    body TEXT NOT NULL,
                    context TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    outbound_guid TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO items (id, code, owner, target_agent, kind, subject, body, created_at, updated_at)
                VALUES (41, 'OS41', 'ops', 'ops-orchestrator', 'question', 'Legacy Q', 'Body', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z');
                """
            )
            conn.commit()
            conn.close()

            d = desk_d.DeskDaemon(db)
            try:
                act = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="action", subject="Migrated action", body="Works cleanly.",
                    action_meta={"steps": ["Verify"]},
                )
                self.assertGreater(act["id"], 41)
            finally:
                d.close()

    def test_ack_item_preserves_bounded_sanitized_history(self):
        import deck_views

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            d = desk_d.DeskDaemon(db_path=db)
            try:
                card = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="question", subject="History check", body="Check ack trail.",
                )
                code = card["code"]
                # Answered: a closing --done is refused while a card still waits on the operator.
                d.conn.execute("UPDATE items SET status='delivered', reply_text='Go', resolved_at=? WHERE code=?", (desk_d.iso_utc(), code))
                d.conn.commit()
                for i in range(1, 13):
                    d.ack_item(owner="ops", code=code, status_text=f"Step {i} complete")
                # Duplicate consecutive text updates timestamp without duplicating entry
                d.ack_item(owner="ops", code=code, status_text="Step 12 complete", done=True)
                ack = deck_views.load_item_waiting_ack(d.conn, code)
                self.assertIsNotNone(ack)
                self.assertEqual(ack["status"], "Step 12 complete")
                self.assertEqual(len(ack["history"]), 10)
                self.assertEqual(ack["history"][0]["status"], "Step 3 complete")
                self.assertEqual(ack["history"][-1]["status"], "Step 12 complete")

                # Identical consecutive text from two distinct verified senders preserves both entries
                card2 = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="question", subject="Two-sender dedupe", body="Check sender attribution.",
                )
                code2 = card2["code"]
                d.conn.execute("UPDATE items SET status='delivered', reply_text='Go', resolved_at=? WHERE code=?", (desk_d.iso_utc(), code2))
                d.conn.commit()
                d.ack_item(owner="ops", code=code2, status_text="Checks green", sender="ops-orchestrator")
                d.ack_item(owner="ops", code=code2, status_text="Checks green", sender="ops-orchestrator")
                d.ack_item(owner="ops", code=code2, status_text="Checks green", sender="ops-reviewer", done=True)
                ack2 = deck_views.load_item_waiting_ack(d.conn, code2)
                self.assertIsNotNone(ack2)
                self.assertEqual(len(ack2["history"]), 2)
                self.assertEqual(ack2["history"][0]["sender"], "ops-orchestrator")
                self.assertEqual(ack2["history"][1]["sender"], "ops-reviewer")
                raw_meta = json.loads(
                    d.conn.execute("SELECT value FROM meta WHERE key = ?", (f"waiting_ack:{code2}",)).fetchone()["value"]
                )
                self.assertEqual(len(raw_meta["history"]), 2)
                self.assertFalse(raw_meta["history"][0]["done"])
                self.assertTrue(raw_meta["history"][1]["done"])

                # Thought dump title rename via ack_item (dump only; never overwrites Decision subjects)
                dump = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="dump", subject="Raw opening words of voice note", body="Full voice note body.",
                )
                d_code = dump["code"]
                res1 = d.ack_item(owner="ops", code=d_code, status_text="Investigating", title="Agent-named Thought Dump titles")
                self.assertTrue(res1["title_applied"])
                self.assertEqual(res1["title"], "Agent-named Thought Dump titles")
                row_d = d.conn.execute("SELECT subject FROM items WHERE code = ?", (d_code,)).fetchone()
                self.assertEqual(row_d["subject"], "Agent-named Thought Dump titles")
                # Title-only ack preserves existing waiting_ack status
                res2 = d.ack_item(owner="ops", code=d_code, title="Refined dump title")
                self.assertTrue(res2["title_applied"])
                ack_d = deck_views.load_item_waiting_ack(d.conn, d_code)
                self.assertEqual(ack_d["status"], "Investigating")
                # Non-dump card ignores title overwrite
                res3 = d.ack_item(owner="ops", code=code2, status_text="Still green", title="Should not overwrite")
                self.assertFalse(res3["title_applied"])
                row_q = d.conn.execute("SELECT subject FROM items WHERE code = ?", (code2,)).fetchone()
                self.assertEqual(row_q["subject"], "Two-sender dedupe")
                # Rejects path/length/control violations in title
                with self.assertRaises(ValueError):
                    d.ack_item(owner="ops", code=d_code, title="/etc/passwd leak")
                with self.assertRaises(ValueError):
                    d.ack_item(owner="ops", code=d_code, title="x" * 81)
            finally:
                d.close()

    def test_acked_option_decision_appears_in_waiting_until_done(self) -> None:
        """D223 / HS240: actively acked A/B/C decisions appear in Working; unacked ones stay quiet."""
        import deck_views
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            d = desk_d.DeskDaemon(db_path=db)
            try:
                card = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="question", subject="Build routines skill?", body="Pick A or B.",
                    options=[{"key": "A", "label": "Build it"}, {"key": "B", "label": "Skip"}],
                )
                code = card["code"]
                now = desk_d.iso_utc()
                d.conn.execute(
                    "UPDATE items SET status='delivered', reply_text='A: Build it', resolved_at=? WHERE code=?",
                    (now, code),
                )
                d.conn.commit()
                cutoff = "2000-01-01T00:00:00Z"

                # 1. Quick one-tap A/B/C answer with no ack stays quiet (not in Working)
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertEqual([w["code"] for w in waiting], [])

                # 2. Active steer ack puts it into Working with live status
                d.ack_item(owner="ops", code=code, status_text="Building routines skill now")
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertEqual([w["code"] for w in waiting], [code])
                self.assertEqual(waiting[0]["waiting_ack"]["status"], "Building routines skill now")

                # 3. Completing with done=True clears it from Working
                d.ack_item(owner="ops", code=code, status_text="Installed and verified", done=True)
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertEqual([w["code"] for w in waiting], [])

                # 4. Malformed waiting_ack JSON fails closed without crashing SQLite
                card_bad = d.create_item(
                    owner="ops", target_agent="ops-orchestrator",
                    kind="question", subject="Bad meta check", body="Check json_valid.",
                )
                bad_code = card_bad["code"]
                d.conn.execute(
                    "UPDATE items SET status='delivered', reply_text='A: Go', resolved_at=? WHERE code=?",
                    (now, bad_code),
                )
                d.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (f"waiting_ack:{bad_code.upper()}", "{not-valid-json"),
                )
                d.conn.commit()
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertEqual([w["code"] for w in waiting], [])
            finally:
                d.close()



class OperatorThemeTests(unittest.TestCase):
    def test_palettes_load_from_shared_tokens_and_match_builtin_fallback(self) -> None:
        tokens = json.loads((ROOT / "shared" / "design-tokens.json").read_text(encoding="utf-8"))["themes"]
        self.assertEqual(set(steer_config.THEME_PALETTES), set(steer_config.RESOLVED_THEME_KEYS))
        for key, pal in steer_config.THEME_PALETTES.items():
            for tk in ("scheme",) + steer_config.THEME_TOKEN_KEYS:
                self.assertEqual(pal[tk], tokens[key][tk], f"{key}.{tk}")
        # The built-in fallback is identical to the canonical file, so a missing file changes nothing.
        self.assertEqual(steer_config.THEME_PALETTES, steer_config._BUILTIN_THEME_PALETTES)
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(steer_config.load_theme_palettes(Path(td) / "missing.json"), steer_config._BUILTIN_THEME_PALETTES)
            bad = Path(td) / "bad.json"
            bad.write_text(json.dumps({"themes": {**tokens, "kyoto": {**tokens["kyoto"], "bg": "red;}"}}}))
            self.assertEqual(steer_config.load_theme_palettes(bad), steer_config._BUILTIN_THEME_PALETTES)

    def test_resolve_operator_theme_mapping_and_semantic_tokens(self) -> None:
        cases = [
            (("kyoto", "light"), ("kyoto", "dark", "kyoto")),
            (("kyoto", None), ("kyoto", "dark", "kyoto")),
            # HS328: Paper follows the OS scheme like Dither (espresso after dark, cream by day).
            (("paper", "dark"), ("paper", "dark", "paper-dark")),
            (("paper", "light"), ("paper", "light", "paper-light")),
            (("paper", None), ("paper", "dark", "paper-dark")),
            (("Paper-Light", "dark"), ("paper", "light", "paper-light")),
            (("paper-dark", None), ("paper", "dark", "paper-dark")),
            # Retired keys resolve to their survivor before the allowlist check.
            (("classic", "light"), ("dither", "light", "dither-light")),
            (("classic", None), ("dither", "dark", "dither-dark")),
            (("classic-light", "dark"), ("dither", "light", "dither-light")),
            (("Classic-Dark", None), ("dither", "dark", "dither-dark")),
            (("forest", "light"), ("kyoto", "dark", "kyoto")),
            (("ceramic", "light"), ("paper", "light", "paper-light")),
            (("ceramic", "dark"), ("paper", "dark", "paper-dark")),
            (("dither", "dark"), ("dither", "dark", "dither-dark")),
            (("dither", "light"), ("dither", "light", "dither-light")),
            (("dither", None), ("dither", "dark", "dither-dark")),
            (("Dither-Light", "dark"), ("dither", "light", "dither-light")),
            (("dither-dark", None), ("dither", "dark", "dither-dark")),
        ]
        for (theme, scheme), (want_theme, want_scheme, want_resolved) in cases:
            res = desk_d.resolve_operator_theme(theme, scheme)
            self.assertEqual((res["theme"], res["scheme"], res["resolved"]), (want_theme, want_scheme, want_resolved))
            self.assertEqual(set(res["tokens"]), set(steer_config.THEME_TOKEN_KEYS) | {"warn", "danger"})
        dark = desk_d.resolve_operator_theme("kyoto", "dark")["tokens"]
        light = desk_d.resolve_operator_theme("paper", "light")["tokens"]
        self.assertEqual((dark["warn"], dark["danger"]), ("#E5A95C", "#F08A7B"))
        self.assertEqual((light["warn"], light["danger"]), ("#9A5618", "#B33A2B"))

    def test_resolve_operator_theme_rejects_everything_off_the_allowlist(self) -> None:
        for theme, scheme in (
            ("midnight", "dark"), ("", "dark"), (None, "dark"), (3, "dark"), ("kyoto;", "dark"),
            ("classic", "sepia"), ("kyoto", 1), ("classic-dim", None), ("../paper", "light"),
            ("dither-dim", None), ("dither-", "dark"), ("-dark", None), ("kyoto-light", None), ("forest-dark", None),
            ("paper-dim", None), ("ceramic-", "dark"), ("constructor", "dark"), ("__proto__", None),
        ):
            with self.assertRaises(ValueError, msg=(theme, scheme)):
                desk_d.resolve_operator_theme(theme, scheme)

    def test_dither_pair_follows_the_os_scheme_persists_and_meets_wcag_aa(self) -> None:
        def lum(hex_: str) -> float:
            ch = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            ch = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
            return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]

        def ratio(a: str, b: str) -> float:
            hi, lo = sorted((lum(a), lum(b)), reverse=True)
            return (hi + 0.05) / (lo + 0.05)

        carbon = steer_config.THEME_PALETTES["dither-dark"]
        riso = steer_config.THEME_PALETTES["dither-light"]
        self.assertEqual(
            (carbon["bg"], carbon["card"], carbon["surface"], carbon["border"], carbon["ink"], carbon["body"], carbon["muted"], carbon["approve"]),
            ("#0B0B0C", "#131315", "#1B1B1E", "#26262A", "#EDEDEA", "#C9C9C5", "#8E8E93", "#9C81F7"),
        )
        self.assertEqual(
            (riso["bg"], riso["card"], riso["surface"], riso["border"], riso["ink"], riso["body"], riso["muted"], riso["approve"]),
            ("#F4F1EA", "#FBF9F4", "#E9E5DB", "#DCD6C9", "#1C1B19", "#3D3A35", "#66625A", "#5F3BBB"),
        )
        for key in ("dither-dark", "dither-light"):
            tokens = desk_d.resolve_operator_theme(key)["tokens"]
            for fg in ("ink", "body", "muted", "approve", "action", "actionInk"):
                for bg in ("bg", "card", "surface"):
                    self.assertGreaterEqual(ratio(tokens[fg], tokens[bg]), 4.5, f"{key}: {fg} on {bg}")
            for fg in ("warn", "danger"):  # shared semantic tokens; visuals set them on the page or card ground
                for bg in ("bg", "card"):
                    self.assertGreaterEqual(ratio(tokens[fg], tokens[bg]), 4.5, f"{key}: {fg} on {bg}")
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                for scheme in ("dark", "light"):
                    res = d.set_operator_theme("dither", scheme)
                    self.assertEqual((res["theme"], res["scheme"], res["resolved"]), ("dither", scheme, f"dither-{scheme}"))
                    self.assertEqual(d.get_operator_theme(), res)
                    stored = json.loads(d.conn.execute("SELECT value FROM meta WHERE key = 'operator_theme'").fetchone()[0])
                    self.assertEqual((stored["theme"], stored["scheme"]), ("dither", scheme))
            finally:
                d.close()

    def test_get_set_operator_theme_persists_and_falls_back_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            d = desk_d.DeskDaemon(db)
            try:
                self.assertEqual(d.get_operator_theme()["resolved"], "dither-dark")
                res = d.set_operator_theme("kyoto", "light")
                self.assertEqual((res["theme"], res["scheme"], res["resolved"]), ("kyoto", "dark", "kyoto"))
                with self.assertRaises(ValueError):
                    d.set_operator_theme("neon", "dark")
                with self.assertRaises(ValueError):
                    d.set_operator_theme("dither", "dusk")
            finally:
                d.close()
            d = desk_d.DeskDaemon(db)
            try:
                self.assertEqual(d.get_operator_theme(), desk_d.resolve_operator_theme("kyoto"))
                d.set_operator_theme("paper", "light")
                self.assertEqual(d.get_operator_theme()["resolved"], "paper-light")
                stored = json.loads(d.conn.execute("SELECT value FROM meta WHERE key = 'operator_theme'").fetchone()[0])
                self.assertEqual((stored["theme"], stored["scheme"]), ("paper", "light"))
                self.assertNotIn("tokens", stored)
                for corrupt in ("not json", json.dumps(["kyoto"]), json.dumps({"theme": "evil", "scheme": "dark"})):
                    d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('operator_theme', ?)", (corrupt,))
                    d.conn.commit()
                    self.assertEqual(d.get_operator_theme()["resolved"], "dither-dark", corrupt)
            finally:
                d.close()

    def test_long_reply_splits_across_ordered_deliveries_and_undo_cancels_all_parts(self) -> None:
        long_tail = "FINAL_SENTENCE_MUST_NOT_TRUNCATE_9911"
        long_note = ("Paragraph about planning and capacity.\n\n" * 130) + long_tail
        self.assertGreater(len(long_note), desk_d.MAX_GATE_PROMPT_CHARS)

        # 1. Direct split_gate_prompts preserves full text + links across ordered parts
        parts = desk_d.split_gate_prompts(
            f"Desk for Operator (PS1, reply): {long_note}",
            ["https://example.com/issue/42"],
            code="PS1",
        )
        self.assertGreaterEqual(len(parts), 2)
        for part in parts:
            self.assertLessEqual(len(part), desk_d.MAX_GATE_PROMPT_CHARS)
        self.assertIn("[continued in part 2/", parts[0])
        self.assertIn("continuation 2/", parts[1])
        self.assertIn(long_tail, parts[-1])
        self.assertIn("https://example.com/issue/42", parts[-1])

        # 2. End-to-end decide_item + drain_deliveries delivers all parts in order; Undo cancels all parts
        with tempfile.TemporaryDirectory() as td:
            delivered: list[str] = []

            class RecordingTransport:
                def deliver(self, owner, target_agent, prompt_text):
                    delivered.append(prompt_text)
                    return ("delivered", "ok")

            d = desk_d.DeskDaemon(Path(td) / "desk.db", transport=RecordingTransport())
            try:
                q1 = d.create_item(
                    owner="product", target_agent="product-orchestrator",
                    kind="question", subject="Long reply test", body="Tell me your plan.",
                    context="## Plan\n- Ready",
                )
                d.decide_item(q1["code"], decision="note", note=long_note, delay_seconds=0)
                d.drain_deliveries()
                self.assertGreaterEqual(len(delivered), 2)
                self.assertTrue(any(long_tail in p for p in delivered))
                item1 = d.conn.execute("SELECT status FROM items WHERE code = ?", (q1["code"],)).fetchone()
                self.assertEqual(item1["status"], "delivered")

                # Undo within 6s delay cancels ALL queued parts atomically
                q2 = d.create_item(
                    owner="product", target_agent="product-orchestrator",
                    kind="question", subject="Undo multi-part test", body="Tell me your plan.",
                    context="## Plan\n- Ready",
                )
                res2 = d.decide_item(q2["code"], decision="note", note=long_note, delay_seconds=6)
                queued_before = d.conn.execute(
                    "SELECT COUNT(*) FROM deliveries WHERE item_id = ? AND status = 'queued'",
                    (q2["id"],),
                ).fetchone()[0]
                self.assertGreaterEqual(queued_before, 2)
                d.undo_decision(q2["code"], decision_id=res2["decision_id"])
                queued_after = d.conn.execute(
                    "SELECT COUNT(*) FROM deliveries WHERE item_id = ? AND status = 'queued'",
                    (q2["id"],),
                ).fetchone()[0]
                self.assertEqual(queued_after, 0)
            finally:
                d.close()

    def test_multipart_continuation_gated_on_predecessor_under_busy_and_uncertain(self) -> None:
        import datetime as dt

        long_tail = "TAIL_AFTER_BUSY_AND_UNCERTAIN_7742"
        long_note = ("Structured update paragraph for multi-part ordering.\n\n" * 122) + long_tail

        # 1. Busy/retry: Part 1 returns busy on first attempt -> Part 2 MUST NOT send;
        # after backoff when Part 1 delivers -> Part 1 then Part 2 deliver in exact order.
        with tempfile.TemporaryDirectory() as td:
            clock = [dt.datetime(2026, 12, 7, 12, 0, 0, tzinfo=dt.timezone.utc)]
            attempts: list[tuple[str, str]] = []
            outcomes = [("busy", "pane busy"), ("delivered", "ok"), ("delivered", "ok")]

            class ScriptedTransport:
                def deliver(self, owner, target_agent, prompt_text):
                    st, det = outcomes.pop(0)
                    attempts.append((st, prompt_text))
                    return (st, det)

            d = desk_d.DeskDaemon(Path(td) / "desk.db", transport=ScriptedTransport(), now_fn=lambda: clock[0])
            try:
                q = d.create_item(
                    owner="product", target_agent="product-orchestrator",
                    kind="question", subject="Busy gating test", body="Proceed?",
                    context="## Plan\n- Check ordering",
                )
                d.decide_item(q["code"], decision="note", note=long_note, delay_seconds=0)
                c1 = d.drain_deliveries()
                self.assertEqual(c1["deferred"], 1)
                self.assertEqual(c1["delivered"], 0)
                # Only Part 1 was attempted; Part 2 was NOT sent while Part 1 was busy
                self.assertEqual(len(attempts), 1)
                self.assertIn("[continued in part 2/", attempts[0][1])

                # Advance past backoff: Part 1 succeeds, then Part 2 unlocks and delivers in exact order
                clock[0] = clock[0] + dt.timedelta(seconds=desk_d.RETRY_BACKOFF_SECONDS + 5)
                c2 = d.drain_deliveries()
                self.assertEqual(c2["delivered"], 2)
                self.assertEqual(len(attempts), 3)
                self.assertIn("[continued in part 2/", attempts[1][1])
                self.assertIn("continuation 2/", attempts[2][1])
                self.assertIn(long_tail, attempts[2][1])
                self.assertEqual(
                    d.conn.execute("SELECT status FROM items WHERE code = ?", (q["code"],)).fetchone()["status"],
                    "delivered",
                )
            finally:
                d.close()

        # 2. Uncertain predecessor: Part 1 returns uncertain -> Part 2 MUST stay queued and NEVER send.
        with tempfile.TemporaryDirectory() as td:
            sent: list[str] = []

            class UncertainTransport:
                def deliver(self, owner, target_agent, prompt_text):
                    sent.append(prompt_text)
                    return ("uncertain", "timeout exit 124")

            d = desk_d.DeskDaemon(Path(td) / "desk.db", transport=UncertainTransport())
            try:
                q = d.create_item(
                    owner="product", target_agent="product-orchestrator",
                    kind="question", subject="Uncertain gating test", body="Proceed?",
                    context="## Plan\n- Check halt",
                )
                d.decide_item(q["code"], decision="note", note=long_note, delay_seconds=0)
                c1 = d.drain_deliveries()
                self.assertEqual(c1["uncertain"], 1)
                self.assertEqual(c1["delivered"], 0)
                self.assertEqual(len(sent), 1)
                # Second drain pass MUST still hold Part 2 (predecessor is uncertain, not delivered)
                c2 = d.drain_deliveries()
                self.assertEqual(c2, {"delivered": 0, "deferred": 0, "held": 0, "uncertain": 0})
                self.assertEqual(len(sent), 1)
                rows = d.conn.execute("SELECT status, after_delivery_id FROM deliveries ORDER BY id ASC").fetchall()
                self.assertEqual(rows[0]["status"], "uncertain")
                self.assertIsNone(rows[0]["after_delivery_id"])
                self.assertEqual(rows[1]["status"], "queued")
                self.assertIsNotNone(rows[1]["after_delivery_id"])
                self.assertEqual(
                    d.conn.execute("SELECT status FROM items WHERE code = ?", (q["code"],)).fetchone()["status"],
                    "answered",
                )
            finally:
                d.close()

    def test_reply_hint_separates_live_progress_ack_from_final_done(self) -> None:
        hint = desk_d.format_steer_reply_hint("PS12")
        self.assertNotIn("[--done]", hint)
        self.assertIn('steer ack PS12 "<plain 1-line update>" --send', hint)
        self.assertIn("plain English", hint)
        self.assertIn("--until <time>", hint)
        self.assertIn("--until <time> only when paused waiting on an external event or later window", hint)
        self.assertNotIn("while work/PRs/lanes are running", hint, "an active agent is working, not waiting")
        self.assertIn("use --done only when finished", hint)
        self.assertIn("never on plan/kickoff", hint)

    def test_ack_item_refuses_in_progress_proof_and_done_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                card = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="question",
                                     subject="Ship tonight's plan?", body="Ready to start.")
                code = card["code"]
                d.conn.execute("UPDATE items SET status='delivered', reply_text='steer: A' WHERE code=?", (code,))
                d.conn.commit()
                with self.assertRaisesRegex(ValueError, "still in progress"):
                    d.ack_item(owner="ops", code=code,
                               proof="Locked tonight's plan; #2120 is finishing CI and #2119 is building in Slot 1.")
                with self.assertRaisesRegex(ValueError, "still in progress"):
                    d.ack_item(owner="ops", code=code, status_text="On it, will follow up soon.", done=True)
                # Regular non-done progress ack is still allowed.
                res = d.ack_item(owner="ops", code=code, status_text="On it, build is running.")
                self.assertFalse(res.get("done"))
            finally:
                d.close()

    def test_reply_hint_leads_with_the_ack_command(self) -> None:
        hint = desk_d.format_steer_reply_hint("PS12")
        self.assertTrue(hint.startswith('ACK: steer ack PS12 "<plain 1-line update>" --send'), hint)
        self.assertLess(hint.index("steer ack"), hint.index("steer ask|action --parent PS12"))
        self.assertNotIn("ask|action|notice", hint)
        self.assertIn("steer notice --parent PS12 --send (never closes it)", hint)
        self.assertIn("only ask/action can bundle owed items with --closes PS12", hint)
        # --done appears only inside the completion guidance, never in the progress example.
        self.assertEqual(hint.count("--done"), 1)
        dump_hint = desk_d.format_steer_reply_hint("D42", is_dump=True)
        self.assertTrue(dump_hint.startswith('ACK: steer ack D42 "<plain 1-line update>" --title "<5-6 word title>" --send'), dump_hint)
        self.assertTrue(desk_d.format_steer_reply_hint("not a code").startswith("ACK: steer ack <CODE> "))

    def test_working_row_reports_delivered_items_with_zero_acks(self) -> None:
        import datetime as dt
        import deck_views

        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                card = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="question",
                                     subject="Ship the fix?", body="Ready to ship.")
                code = card["code"]
                delivered = desk_d.iso_utc(desk_d.utc_now() - dt.timedelta(minutes=5))
                d.conn.execute(
                    "UPDATE items SET status='delivered', reply_text='steer: yes, ship it', resolved_at=? WHERE code=?",
                    (delivered, code),
                )
                d.conn.execute(
                    "INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at, delivered_at) "
                    "VALUES (?, 'ops', 'ops-orchestrator', 'reply', 'delivered', ?, ?)",
                    (card["id"], delivered, delivered),
                )
                d.conn.commit()
                cutoff = "2000-01-01T00:00:00Z"
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertEqual([w["code"] for w in waiting], [code])
                self.assertEqual(waiting[0]["ack_pending_since"], delivered)
                # One ack clears the silence marker.
                d.ack_item(owner="ops", code=code, status_text="On it: shipping now")
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertIsNone(waiting[0]["ack_pending_since"])
                # Not yet delivered (queued) never claims silence.
                d.conn.execute("DELETE FROM meta WHERE key = ?", (f"waiting_ack:{code}",))
                d.conn.execute("UPDATE deliveries SET status='queued' WHERE item_id = ?", (card["id"],))
                d.conn.commit()
                waiting = deck_views.load_waiting_items(d.conn, cutoff=cutoff, working_starts_provider=None)
                self.assertIsNone(waiting[0]["ack_pending_since"])
            finally:
                d.close()


class SchemaDurabilityTests(unittest.TestCase):
    """TABLES_SQL -> migrations -> INDEXES_SQL: old databases open cleanly and end with today's exact schema."""

    @staticmethod
    def _schema(db: Path):
        conn = sqlite3.connect(db)
        try:
            cols = {
                t: [r[1] for r in conn.execute(f"PRAGMA table_info({t})").fetchall()]
                for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
            }
            idx = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'")}
        finally:
            conn.close()
        return cols, idx

    def _fresh_schema(self, td: str):
        fresh = Path(td) / "fresh.db"
        desk_d.open_db(fresh).close()
        return self._schema(fresh)

    def test_tables_sql_has_no_indexes_and_items_ddl_is_shared(self) -> None:
        self.assertNotIn("CREATE INDEX", desk_d.TABLES_SQL)
        self.assertNotIn("CREATE TABLE", desk_d.INDEXES_SQL)
        self.assertIn(desk_d.ITEMS_COLUMNS_SQL, desk_d.TABLES_SQL)
        src = (ROOT / "desk_d.py").read_text(encoding="utf-8")
        self.assertIn('CREATE TABLE items_migrated (""" + ITEMS_COLUMNS_SQL + """)', src)
        for col in ("undo_token", "snooze_token", "alert_key", "folded_into"):
            self.assertIn(f"    {col} ", desk_d.ITEMS_COLUMNS_SQL)
        self.assertEqual(len(desk_d.ITEMS_INDEX_DDL), 10)
        # Every additive column is already in the fresh tables, so a new database needs no ALTER.
        with tempfile.TemporaryDirectory() as td:
            cols, _ = self._fresh_schema(td)
            for table, column, _decl in desk_d.ADDITIVE_COLUMNS:
                self.assertIn(column, cols[table], f"{table}.{column} missing from TABLES_SQL")

    def test_poll_indexes_on_fresh_and_existing_databases_preserve_thread_order(self) -> None:
        import deck_views

        indexes = {"idx_deliveries_item_id", "idx_items_owner_topic_id"}
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            d = desk_d.DeskDaemon(db_path=db)
            self.assertTrue(indexes <= self._schema(db)[1])
            with d.conn:
                for name in indexes:
                    d.conn.execute(f"DROP INDEX {name}")
                d.conn.executemany("""
                    INSERT INTO items(code, status, parent_code, owner, target_agent, kind, urgency,
                                      topic_key, body, created_at)
                    VALUES (?, ?, ?, 'ops', 'ops', 'question', 'normal', 'topic', '', '2026-01-01T00:00:00Z')
                """, [("A1", "delivered", None), ("A2", "answered", "A1"), ("A3", "open", "A2")])

            def threads(daemon):
                rows = daemon.conn.execute(
                    "SELECT id, owner FROM items WHERE owner = 'ops' AND topic_key = 'topic' ORDER BY id DESC"
                ).fetchall()
                return [deck_views.attach_thread(daemon, dict(row))["thread"] for row in rows]

            before = threads(d)
            d.close()
            self.assertEqual([[turn["code"] for turn in thread] for thread in before], [["A1", "A2", "A3"]] * 3)
            d = desk_d.DeskDaemon(db_path=db)
            try:
                self.assertTrue(indexes <= self._schema(db)[1])
                self.assertEqual(threads(d), before)
            finally:
                d.close()

    def test_pre_alert_key_legacy_db_migrates_cleanly_to_the_current_schema(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            want_cols, want_idx = self._fresh_schema(td)
            db = Path(td) / "pre-alert-key.db"
            conn = sqlite3.connect(db)
            conn.executescript(
                """
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('question', 'approval', 'dump', 'notice', 'action')),
                    owner TEXT NOT NULL,
                    target_agent TEXT NOT NULL,
                    urgency TEXT NOT NULL CHECK(urgency IN ('urgent', 'normal', 'routine')),
                    status TEXT NOT NULL CHECK(status IN ('open', 'answered', 'delivered', 'held', 'expired')),
                    subject TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL,
                    media_path TEXT,
                    outbound_guid TEXT,
                    trigger_rowid INTEGER,
                    reply_text TEXT,
                    hold_reason TEXT,
                    created_at TEXT NOT NULL,
                    expires_at TEXT,
                    resolved_at TEXT
                );
                CREATE INDEX idx_items_status_owner ON items(status, owner);
                CREATE TABLE inbound (
                    rowid INTEGER PRIMARY KEY, guid TEXT UNIQUE, sender TEXT NOT NULL, text TEXT NOT NULL,
                    reply_to_guid TEXT, is_tapback_yes INTEGER NOT NULL DEFAULT 0, media_path TEXT,
                    received_at TEXT NOT NULL, status TEXT NOT NULL, route_method TEXT, route_json TEXT, routed_at TEXT
                );
                CREATE TABLE deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id INTEGER REFERENCES items(id),
                    inbound_rowid INTEGER REFERENCES inbound(rowid),
                    owner TEXT NOT NULL,
                    target_agent TEXT NOT NULL,
                    prompt_text TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued', 'delivered', 'held', 'failed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    next_attempt_at TEXT,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                );
                INSERT INTO items (id, code, kind, owner, target_agent, urgency, status, body, created_at)
                VALUES (7, 'OS7', 'question', 'ops', 'ops-orchestrator', 'normal', 'open', 'Legacy body', '2026-01-01T00:00:00Z');
                INSERT INTO deliveries (item_id, owner, target_agent, prompt_text, status, created_at, delivered_at)
                VALUES (7, 'ops', 'ops-orchestrator', 'legacy prompt', 'delivered', '2026-01-01T00:00:00Z', '2026-01-01T00:01:00Z');
                """
            )
            conn.commit()
            conn.close()

            desk_d.open_db(db).close()  # must not raise "no such column"
            got_cols, got_idx = self._schema(db)
            self.assertEqual(set(got_cols), set(want_cols))
            for table, cols in want_cols.items():
                self.assertEqual(set(got_cols[table]), set(cols), table)
            self.assertEqual(got_idx, want_idx)

            d = desk_d.DeskDaemon(db)
            try:
                row = d.conn.execute("SELECT body, alert_key, undo_token FROM items WHERE code = 'OS7'").fetchone()
                self.assertEqual((row["body"], row["alert_key"], row["undo_token"]), ("Legacy body", None, None))
                legacy = d.conn.execute("SELECT status, delivered_at, after_delivery_id FROM deliveries").fetchone()
                self.assertEqual((legacy["status"], legacy["delivered_at"], legacy["after_delivery_id"]),
                                 ("delivered", "2026-01-01T00:01:00Z", None))
                d.upsert_alert_item(owner="ops", alert_key="disk:root", subject="Disk almost full", body="Root is at 92%.",
                                    alert_meta={"alert_key": "disk:root", "severity": "urgent", "source": "monitor"})
                again = desk_d.open_db(db)  # idempotent second open
                again.close()
            finally:
                d.close()

    def test_legacy_deliveries_rebuild_preserves_autoincrement_after_deleted_max_id(self) -> None:
        """Deleted max delivery id (e.g. id=42) must not rewind to id=1 across deliveries table rebuild."""
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "legacy_seq.db"
            conn = sqlite3.connect(str(db))
            conn.executescript(
                """
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('question', 'approval', 'dump', 'notice', 'action')),
                    owner TEXT NOT NULL,
                    target_agent TEXT NOT NULL,
                    urgency TEXT NOT NULL CHECK(urgency IN ('urgent', 'normal', 'routine')),
                    status TEXT NOT NULL CHECK(status IN ('open', 'answered', 'delivered', 'held', 'expired')),
                    subject TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL,
                    media_path TEXT,
                    outbound_guid TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE inbound (
                    rowid INTEGER PRIMARY KEY, guid TEXT UNIQUE, sender TEXT NOT NULL, text TEXT NOT NULL,
                    reply_to_guid TEXT, is_tapback_yes INTEGER NOT NULL DEFAULT 0, media_path TEXT,
                    received_at TEXT NOT NULL, status TEXT NOT NULL, route_method TEXT, route_json TEXT, routed_at TEXT
                );
                CREATE TABLE deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id INTEGER REFERENCES items(id),
                    inbound_rowid INTEGER REFERENCES inbound(rowid),
                    owner TEXT NOT NULL,
                    target_agent TEXT NOT NULL,
                    prompt_text TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued', 'delivered', 'held', 'failed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    next_attempt_at TEXT,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                );
                INSERT INTO items (id, code, kind, owner, target_agent, urgency, status, body, created_at)
                VALUES (7, 'OS7', 'question', 'ops', 'ops-orchestrator', 'normal', 'open', 'Legacy body', '2026-01-01T00:00:00Z');
                INSERT INTO deliveries (id, item_id, owner, target_agent, prompt_text, status, created_at)
                VALUES (42, 7, 'ops', 'ops-orchestrator', 'deleted prompt', 'delivered', '2026-01-01T00:00:00Z');
                DELETE FROM deliveries WHERE id = 42;
                """
            )
            conn.commit()
            conn.close()

            migrated_conn = desk_d.open_db(db)
            try:
                seq_row = migrated_conn.execute(
                    "SELECT seq FROM sqlite_sequence WHERE name = 'deliveries'"
                ).fetchone()
                self.assertIsNotNone(seq_row)
                self.assertEqual(int(seq_row["seq"]), 42)
                cur = migrated_conn.execute(
                    "INSERT INTO deliveries (item_id, owner, target_agent, prompt_text, status, created_at) "
                    "VALUES (7, 'ops', 'ops-orchestrator', 'post-migration prompt', 'sending', '2026-01-02T00:00:00Z')"
                )
                migrated_conn.commit()
                self.assertEqual(cur.lastrowid, 43)
            finally:
                migrated_conn.close()


class RetiredOutboundTests(unittest.TestCase):
    def test_no_path_writes_to_the_retired_outbound_table(self) -> None:
        self.assertFalse(hasattr(desk_d.DeskDaemon, "drain_outbound_imsg"))
        src = (ROOT / "desk_d.py").read_text(encoding="utf-8")
        self.assertNotIn("INSERT INTO outbound", src)
        self.assertNotIn("imsg_sender", src)
        self.assertIn("CREATE TABLE IF NOT EXISTS outbound", desk_d.TABLES_SQL)  # kept for old DBs and rollbacks
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                d.create_item(owner="ops", target_agent="ops-orchestrator", kind="question",
                              subject="Ship it?", body="Ready.", urgency="urgent")
                d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice",
                              subject="Build green", body="All checks passed.", urgency="routine")
                d.upsert_alert_item(owner="ops", alert_key="backup:nightly", subject="Backup failed",
                                    body="Nightly backup failed.", urgency="urgent",
                                    alert_meta={"alert_key": "backup:nightly", "severity": "urgent", "source": "monitor"})
                d.ingest_inbound(rowid=1, guid="g-1", sender="operator", text="password=hunter2")
                d.ingest_inbound(rowid=2, guid="g-2", sender="operator", text="what about that thing")
                self.assertEqual(d.conn.execute("SELECT COUNT(*) FROM outbound").fetchone()[0], 0)
                self.assertNotIn("queued_imsg", d.status_summary())
            finally:
                d.close()
        dump_hint = desk_d.format_steer_reply_hint("D42", is_dump=True)
        self.assertNotIn("[--done]", dump_hint)
        self.assertIn('--title "<5-6 word title>" --send', dump_hint)


if __name__ == "__main__":
    unittest.main()
