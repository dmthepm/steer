#!/usr/bin/env python3
"""Owed ledger: Waiting holds dumps and option taps until an agent closes them, one card per thread,
"Which workspace?" cards for unrouted messages, and the read-only `steer owed` view (public-clean)."""

from __future__ import annotations

import datetime as dt
import io
import json
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_views
import desk_d
import focus_state
import inbox_sync
import steer_cli
import system_status

T0 =dt.datetime(2027, 1, 5, 12, 0, tzinfo=dt.timezone.utc)
AB = [{"key": "A", "label": "Ship"}, {"key": "B", "label": "Hold"}]


class _Transport:
    single_user = False

    def __init__(self) -> None:
        self.sent = []

    def deliver(self, owner, target_agent, prompt_text, **_kw):
        self.sent.append((owner, target_agent, prompt_text))
        return "delivered", "ok"


class OwedFixture(unittest.TestCase):
    routes = [{"action": "clarify"}]

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "desk.db"
        self.now = T0
        self.transport = _Transport()
        self.d = desk_d.DeskDaemon(self.db_path, transport=self.transport, now_fn=lambda: self.now,
                                   brain_dump_router=lambda _payload: list(self.routes))
        self.addCleanup(self.d.close)
        # The ledger started a day before T0, so everything these tests resolve is owed.
        self.set_owed_since(T0 - dt.timedelta(days=1))

    def set_owed_since(self, when: dt.datetime) -> None:
        with self.d.conn:
            self.d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                                (desk_d.OWED_SINCE_META_KEY, desk_d.iso_utc(when)))

    def tick(self, **kw) -> None:
        self.now = self.now + dt.timedelta(**(kw or {"minutes": 1}))

    def ask(self, subject="Ship it?", **kw):
        kw.setdefault("options", AB)
        return self.d.create_item(owner="ops", kind="question", subject=subject, body="Ready.", **kw)["code"]

    def tap(self, code, note="A: Ship"):
        self.tick()
        res = self.d.decide_item(code, "option", note)
        self.d.drain_deliveries()
        return res

    def waiting(self, **kw):
        cutoff = desk_d.iso_utc(self.now - dt.timedelta(hours=6))
        rows = deck_views.load_waiting_items(self.d.conn, cutoff=cutoff, working_starts_provider=None, **kw)
        return [w["code"] for w in rows]

    def meta(self, key):
        row = self.d.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row is not None else None


class OwedStaysOpenTests(OwedFixture):
    def test_option_tap_enters_waiting_and_never_ages_out(self) -> None:
        code = self.ask()
        self.assertEqual(self.waiting(), [])
        self.tap(code)
        self.assertEqual(self.waiting(), [code])
        self.tick(days=9)
        self.assertEqual(self.waiting(), [code], "an owed option reply must not vanish after the old 6h window")
        row = deck_views.load_waiting_items(self.d.conn, cutoff=desk_d.iso_utc(self.now), working_starts_provider=None)[0]
        self.assertEqual(row["reply_text"], "A: Ship")
        self.assertTrue(row["waiting_since"], "Waiting carries the timestamp the client renders as age")

    def test_dump_stays_until_closed(self) -> None:
        res = self.d.submit_pwa_dump(text="ops: please fix the flaky deploy check")
        dump = res["routes"][0]["code"]
        self.tick(days=3)
        self.assertEqual(self.waiting(), [dump])
        self.d.ack_item(owner="ops", code=dump, proof="Fixed in 3f2a1c9; deploy check green three runs in a row")
        self.assertEqual(self.waiting(), [])

    def test_plain_acknowledgement_is_not_owed(self) -> None:
        note = self.d.create_item(owner="ops", kind="notice", subject="Build green", body="All checks passed.")["code"]
        self.tick()
        self.d.decide_item(note, "ack", "")
        self.assertEqual(self.waiting(), [])

    def test_rows_from_before_the_ledger_keep_the_short_window(self) -> None:
        code = self.ask()
        self.tap(code)
        dump = self.d.submit_pwa_dump(text="ops: old thought")["routes"][0]["code"]
        self.set_owed_since(self.now + dt.timedelta(minutes=5))
        self.assertEqual(self.waiting(), [dump], "a pre-ledger option tap is not pulled into Waiting")
        self.tick(hours=7)
        self.assertEqual(self.waiting(), [], "pre-ledger rows still leave after the legacy window")

    def test_open_db_records_when_the_ledger_started_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "desk.db"
            desk_d.open_db(path).close()
            conn = desk_d.open_db(path)
            try:
                first = conn.execute("SELECT value FROM meta WHERE key = 'owed_since'").fetchone()[0]
                conn.execute("UPDATE meta SET value = '2020-01-01T00:00:00Z' WHERE key = 'owed_since'")
                conn.commit()
            finally:
                conn.close()
            conn = desk_d.open_db(path)
            try:
                self.assertTrue(desk_d.ALERT_ISO_RE.fullmatch(first))
                self.assertEqual(conn.execute("SELECT value FROM meta WHERE key = 'owed_since'").fetchone()[0],
                                 "2020-01-01T00:00:00Z", "a later open never moves the start")
            finally:
                conn.close()

    def test_owner_filter_and_limit(self) -> None:
        a = self.ask("Ops one")
        self.tap(a)
        p = self.d.create_item(owner="product", kind="question", subject="Product one", body="Ready.", options=AB)["code"]
        self.tap(p)
        self.assertEqual(sorted(self.waiting()), sorted([a, p]))
        self.assertEqual(self.waiting(owner="product"), [p])
        self.assertEqual(len(self.waiting(limit=1)), 1)


class CloseTests(OwedFixture):
    def test_done_proof_closes_and_keeps_the_evidence(self) -> None:
        code = self.ask()
        self.tap(code)
        res = self.d.ack_item(owner="ops", code=code, proof="Deployed  3f2a1c9;\nsmoke test green")
        self.assertTrue(res["done"])
        self.assertEqual(res["proof"], "Deployed 3f2a1c9; smoke test green")
        self.assertEqual(self.waiting(), [])
        ack = deck_views.load_item_waiting_ack(self.d.conn, code)
        self.assertEqual((ack["status"], ack["proof"]), ("Done", "Deployed 3f2a1c9; smoke test green"))

    def test_proof_is_refused_while_the_card_waits_on_the_operator(self) -> None:
        code = self.ask()
        with self.assertRaisesRegex(ValueError, "nothing to close"):
            self.d.ack_item(owner="ops", code=code, proof="Shipped")
        self.assertIsNone(self.meta(f"dismissed_waiting:{code}"))

    def closed(self):
        return [(c["code"], c["how"], c.get("proof")) for c in deck_views.load_owed(self.d.conn, now_dt=self.now)["closed_24h"]]

    def test_a_later_status_never_erases_the_proof(self) -> None:
        # Security round on 23aed45: an ordinary ack after the close replaced the record, so the proof was gone and
        # the item left closed_24h / Shipped while it stayed dismissed.
        code = self.ask()
        self.tap(code)
        self.tick()
        closed_at = self.d.ack_item(owner="ops", code=code, proof="Deployed 3f2a1c9; smoke test green")["at"]
        self.tick(minutes=5)
        late = self.d.ack_item(owner="ops", code=code, status_text="Also tidied the runbook.")
        self.assertEqual((late["already_closed"], late["closed_at"]), (True, closed_at))
        self.tick(minutes=5)
        self.d.ack_item(owner="ops", code=code, status_text="Really done now.", done=True)
        self.assertEqual(self.closed(), [(code, "proof", "Deployed 3f2a1c9; smoke test green")])
        self.assertEqual(deck_views.load_owed(self.d.conn, now_dt=self.now)["closed_24h"][0]["closed_at"], closed_at)
        self.assertEqual(self.waiting(), [])
        raw = json.loads(self.meta(f"waiting_ack:{code}"))
        self.assertEqual((raw["proof"], raw["closed_at"], raw["done"]), ("Deployed 3f2a1c9; smoke test green", closed_at, True))
        self.assertEqual([h["status"] for h in raw["history"]], ["Done", "Also tidied the runbook.", "Really done now."])
        self.assertEqual(raw["history"][0]["proof"], "Deployed 3f2a1c9; smoke test green")

    def test_a_second_proof_cannot_replace_the_first(self) -> None:
        code = self.ask()
        self.tap(code)
        first = self.d.ack_item(owner="ops", code=code, proof="Deployed 3f2a1c9")
        self.tick()
        with self.assertRaisesRegex(ValueError, "already closed"):
            self.d.ack_item(owner="ops", code=code, proof="Actually it was 77aa001")
        again = self.d.ack_item(owner="ops", code=code, proof="Deployed 3f2a1c9")  # the same close sent twice
        self.assertEqual((again["already_closed"], again["closed_at"]), (True, first["at"]))
        self.assertEqual(self.closed(), [(code, "proof", "Deployed 3f2a1c9")])

    def test_proof_on_an_acknowledged_fyi_nobody_owed_is_refused(self) -> None:
        # Security round on 23aed45: `steer done <FYI> --proof` on a read notice was listed as shipped.
        note = self.d.create_item(owner="ops", kind="notice", subject="Build green", body="All checks passed.")["code"]
        self.tick()
        self.d.decide_item(note, "ack", "")
        with self.assertRaisesRegex(ValueError, f"nothing owed on {note}: no agent owes this card"):
            self.d.ack_item(owner="ops", code=note, proof="Shipped the thing")
        self.assertEqual(self.closed(), [])
        self.assertIsNone(self.meta(f"waiting_ack:{note}"))
        # A plain --done there still clears a row as it always did, and is not counted as a close of owed work.
        self.d.ack_item(owner="ops", code=note, status_text="Nothing more here.", done=True)
        self.assertEqual(self.closed(), [])

    def test_refused_proof_names_the_reply_that_keeps_a_done_action_closed(self) -> None:
        # The operator marked an action Done, so `steer done --proof` is refused; a plain thank-you ack sent next
        # would put the card back in Working with nobody owing it. The refusal names the reply that does not.
        act = self.d.create_item(owner="ops", target_agent="ops-orchestrator", kind="action", subject="Clear the dialog",
                                 body="Clear it.", action_meta={"steps": ["Clear"]})["code"]
        self.tick()
        self.d.decide_item(act, "done", "Done")
        self.d.drain_deliveries()
        self.assertEqual(self.waiting(), [])
        with self.assertRaisesRegex(ValueError, rf'nothing owed on {act}: no agent owes this card; .*'
                                                rf'steer ack {act} "<reply>" --done --send$'):
            self.d.ack_item(owner="ops", code=act, proof="Signed in")
        self.d.ack_item(owner="ops", code=act, status_text="Thanks: it is back at work.", done=True)
        self.assertEqual(self.waiting(), [], "the reply the refusal names leaves the card out of Working")
        self.assertEqual(self.closed(), [])
        self.d.ack_item(owner="ops", code=act, status_text="Thanks again.")
        self.assertEqual(self.waiting(), [], "a later plain ack on a done-acked card stays out too")

    def test_proof_after_the_operator_dismissed_the_row_is_refused(self) -> None:
        code = self.ask()
        self.tap(code)
        self.d.dismiss_waiting_item(code)
        with self.assertRaisesRegex(ValueError, "nothing owed"):
            self.d.ack_item(owner="ops", code=code, proof="Shipped anyway")
        self.assertEqual(self.closed(), [])

    def test_proof_rejects_paths_secrets_and_length(self) -> None:
        code = self.ask()
        self.tap(code)
        for bad, msg in (("see ~/.local/notes.txt", "local path"),
                         ("token sk-ant-api03-" + "a" * 40, "credential"),
                         ("x" * (desk_d.ACK_MAX_PROOF_CHARS + 1), "max length")):
            with self.assertRaisesRegex(ValueError, msg):
                self.d.ack_item(owner="ops", code=code, proof=bad)
        self.assertEqual(self.waiting(), [code])

    # `steer done --proof` was written with one path check and read back with a stricter one, so a proof
    # naming a web route ("/api/state 200") closed with "OK" and then showed as a close without proof.
    PROOF_ROUTES = ("Live and verified: /api/state 200.", "Checked https://example.com/start/ on the phone",
                    "Rewrote /help/no-show/ and /blog/foo/", "Linked /dms-to-bookings/ from the menu",
                    "Plan is ~5-5/mo, about ~10/mo at peak", "Picked A/B/C; Yes/No; scored 10/10")
    # Home paths are built at run time: the repo's leak guard forbids a literal one.
    PROOF_PATHS = ("/tmp/x", "/var/log/a", "/etc/passwd", "/scratch/foo", "/home" + "/someone/x",
                   "/Users" + "/someone/x", "~/notes", "~someone/x", "~/.local/notes.txt", "./local", "../secret",
                   "file:///etc/hosts", "C:\\Users\\x", "\\\\server\\share", "dir\\file",
                   "host:" + "/home" + "/someone/x")
    PROOF_SECRET = "token sk-ant-api03-" + "a" * 40
    # Stripe object IDs are not secrets; a client secret built on one is.
    PROOF_STRIPE = ("Verified pmd_1AbCdEfGhIjKlMnOpQrStUvW on the live account",
                    "Webhook we_1AbCdEfGhIjKlMnOpQrStUvW got evt_1AbCdEfGhIjKlMnOpQrStUvW for pi_1AbCdEfGhIjKlMnOpQrStUvW")
    PROOF_STRIPE_SECRETS = ("Paid with pi_1AbCdEfGhIjKlMnOpQrStUvW_secret_1AbCdEfGhIjKlMnOpQrStUvW",
                            "Paid with pi_" + "a" * 16 + "_secret_" + "b" * 16)

    def close_with(self, proof):
        code = self.ask(f"Ship {proof[:20]}?")
        self.tap(code)
        return code, self.d.ack_item(owner="ops", code=code, proof=proof)

    def read_proof(self, code):
        rows = [c for c in deck_views.load_owed(self.d.conn, now_dt=self.now)["closed_24h"] if c["code"] == code]
        return rows[0]["how"], rows[0].get("proof"), deck_views.load_item_waiting_ack(self.d.conn, code).get("proof")

    def test_a_proof_naming_web_routes_reads_back_word_for_word(self) -> None:
        for proof in self.PROOF_ROUTES:
            code, res = self.close_with(proof)
            self.assertEqual(res["proof"], proof)
            self.assertEqual(self.read_proof(code), ("proof", proof, proof), proof)

    def test_a_proof_naming_stripe_object_ids_reads_back_word_for_word(self) -> None:
        for proof in self.PROOF_STRIPE:
            code, res = self.close_with(proof)
            self.assertEqual(res["proof"], proof)
            self.assertEqual(self.read_proof(code), ("proof", proof, proof), proof)
        code = self.ask()
        self.tap(code)
        for proof in self.PROOF_STRIPE_SECRETS:
            with self.assertRaisesRegex(ValueError, "credential", msg=proof):
                self.d.ack_item(owner="ops", code=code, proof=proof)

    def test_proof_refuses_every_filesystem_path_shape(self) -> None:
        code = self.ask()
        self.tap(code)
        for path in self.PROOF_PATHS:
            for proof in (path, f"Wrote it to {path} and checked it"):
                with self.assertRaisesRegex(ValueError, "local path", msg=proof):
                    self.d.ack_item(owner="ops", code=code, proof=proof)
        with self.assertRaisesRegex(ValueError, "credential"):
            self.d.ack_item(owner="ops", code=code, proof=self.PROOF_SECRET)
        self.assertEqual(self.waiting(), [code])

    def test_a_stored_proof_with_a_path_or_secret_is_dropped_on_read(self) -> None:
        # A row written before the write check matched it: the close stays, its words never leave the desk.
        for bad in self.PROOF_PATHS + (self.PROOF_SECRET,):
            code, _res = self.close_with("Deployed 3f2a1c9")
            raw = json.loads(self.meta(f"waiting_ack:{code}"))
            raw["proof"] = raw["history"][0]["proof"] = f"Wrote it to {bad} and checked it"
            with self.d.conn:
                self.d.conn.execute("UPDATE meta SET value = ? WHERE key = ?", (json.dumps(raw), f"waiting_ack:{code}"))
            self.assertEqual(self.read_proof(code), ("done", None, None), bad)
            ack = deck_views.load_item_waiting_ack(self.d.conn, code)
            self.assertEqual([h.get("proof") for h in ack["history"]], [None], bad)
        self.assertNotIn("Wrote it to", json.dumps(deck_views.load_owed(self.d.conn, now_dt=self.now)))
        code, _res = self.close_with("Deployed 3f2a1c9")
        raw = json.loads(self.meta(f"waiting_ack:{code}"))
        raw["proof"] = "Deployed\x07 3f2a1c9;\n\t smoke  green"
        with self.d.conn:
            self.d.conn.execute("UPDATE meta SET value = ? WHERE key = ?", (json.dumps(raw), f"waiting_ack:{code}"))
        self.assertEqual(self.read_proof(code)[:2], ("proof", "Deployed 3f2a1c9; smoke green"))

    def test_proof_write_and_read_back_agree(self) -> None:
        # The golden rule: a proof is kept on read exactly when the desk accepted it on write.
        samples = self.PROOF_ROUTES + self.PROOF_PATHS + self.PROOF_STRIPE + self.PROOF_STRIPE_SECRETS + (
            self.PROOF_SECRET, "Merged in 4be1d02; live", "x" * (desk_d.ACK_MAX_PROOF_CHARS + 1))
        for i, proof in enumerate(samples):
            code = self.ask(f"Parity {i}?")
            self.tap(code)
            try:
                self.d.ack_item(owner="ops", code=code, proof=proof)
                accepted = True
            except ValueError:
                accepted = False
                self.d.ack_item(owner="ops", code=code, proof="Deployed 3f2a1c9")
                raw = json.loads(self.meta(f"waiting_ack:{code}"))
                raw["proof"] = proof
                with self.d.conn:
                    self.d.conn.execute("UPDATE meta SET value = ? WHERE key = ?", (json.dumps(raw), f"waiting_ack:{code}"))
            how, shown, _ack = self.read_proof(code)
            if accepted:
                self.assertEqual((how, shown), ("proof", proof), proof)
            elif len(proof) > desk_d.ACK_MAX_PROOF_CHARS:
                self.assertEqual((how, len(shown)), ("proof", desk_d.ACK_MAX_PROOF_CHARS), "an overlong row is cut")
            else:
                self.assertEqual((how, shown), ("done", None), proof)

    def test_thread_subjects_still_hide_routes_proofs_do_not(self) -> None:
        # Thread text keeps its stricter D72 rule on purpose; only proofs read with the write check.
        for text in ("Live: /api/state 200.", "Plan is ~5-5/mo", "/tmp/x"):
            self.assertEqual(deck_views._history_clean_text(text), "[redacted]", text)
        self.assertFalse(desk_d.has_filesystem_path("Live: /api/state 200. Plan is ~5-5/mo"))

    def test_closes_card_closes_and_parent_notice_does_not(self) -> None:
        code = self.ask()
        self.tap(code)
        self.tick()
        status = self.d.create_item(owner="ops", kind="notice", subject="On it", body="Working on it.", parent_code=code)["code"]
        self.assertEqual(self.waiting(), [code], "a notice never hides the owed ask, read or unread")
        self.tick()
        self.d.decide_item(status, "ack", "")
        self.assertEqual(self.waiting(), [code], "a read status notice never closes the ask")
        self.tick()
        self.ask("Schedule the next release?", parent_code=code, closes_codes=[code])
        self.assertEqual(self.waiting(), [])

    def test_same_topic_notice_does_not_close_either(self) -> None:
        code = self.ask(topic_key="deploy:key")
        self.tap(code)
        self.tick()
        note = self.d.create_item(owner="ops", kind="notice", subject="Status", body="Halfway.", topic_key="deploy:key")["code"]
        self.assertEqual(self.waiting(), [code], "an unread topic notice does not hide it either")
        self.tick()
        self.d.decide_item(note, "ack", "")
        self.assertEqual(self.waiting(), [code])

    def test_operator_hide_still_clears(self) -> None:
        code = self.ask()
        self.tap(code)
        with self.d.conn:
            self.d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')", (f"dismissed_waiting:{code}",))
        self.assertEqual(self.waiting(), [])


class ClosesTests(OwedFixture):
    """Security round on 78d12e4: a card with --closes wrote "closed by this card" for any code that merely existed
    in the workspace. It is now a close only for a row that was owed when the card's transaction began."""

    TOPIC = "rollup:ops"

    def closer(self, path: str, closes):
        """A new decision or an in-place refresh of an identical live decision."""
        if path == "fresh":
            return self.d.create_item(owner="ops", kind="question", subject="Publish?", body="Ready.", closes_codes=closes)
        res = self.d.create_item(owner="ops", kind="question", subject="Rollup", body="Ready.", options=AB,
                                 topic_key=self.TOPIC, closes_codes=closes)
        self.assertTrue(res["updated"], "the existing-topic path: the live card was refreshed in place")
        return res

    def closed(self):
        return sorted((c["code"], c["how"], c.get("by") or c.get("proof"))
                      for c in deck_views.load_owed(self.d.conn, now_dt=self.now)["closed_24h"])

    def keys(self, code):
        return self.meta(f"dismissed_waiting:{code}"), self.meta(f"waiting_closed_by:{code}")

    def test_notice_refuses_whole_bundle_before_insert_or_topic_refresh(self) -> None:
        owed = self.ask()
        self.tap(owed)
        flagged = self.ask("Needs a rewrite")
        self.d.flag_fix_resend(flagged, "too long")
        self.d.drain_deliveries()
        live = self.d.create_item(owner="ops", kind="notice", subject="Original", body="First.", topic_key=self.TOPIC)
        other = self.d.create_item(owner="ops", kind="notice", subject="Earlier", body="Earlier.")["code"]
        for target in (owed, flagged):
            for topic in (None, self.TOPIC):
                with self.subTest(target=target, topic=topic):
                    before = self.d.conn.total_changes
                    with self.assertRaisesRegex(ValueError, f"a notice never closes.*steer ack {target}.*steer done {target}"):
                        self.d.create_item(owner="ops", kind="notice", subject="Starting", body="Checking.",
                                           parent_code=target, topic_key=topic, closes_codes=[other, target])
                    self.assertEqual(self.d.conn.total_changes, before)
                    self.assertEqual(self.keys(target), (None, None))
                    self.assertIsNone(self.meta(f"{desk_d.WAITING_CLOSED_AT_META_PREFIX}{target}"))
                    self.assertCountEqual(self.waiting(), [owed, flagged])
                    self.assertEqual(self.closed(), [])
        self.assertEqual(desk_d.resolve_item_row(self.d.conn, live["code"])["subject"], "Original")
        self.assertEqual(desk_d.resolve_item_row(self.d.conn, other)["status"], "open")

    def matrix(self, path: str) -> None:
        live = None
        if path == "existing-topic":
            live = self.ask("Rollup", topic_key=self.TOPIC)
        open_q = self.ask("An open decision")
        fyi = self.d.create_item(owner="ops", kind="notice", subject="Build green", body="All checks passed.")["code"]
        self.d.decide_item(fyi, "ack", "")
        shared = self.ask("A code two workspaces share")
        self.tap(shared)
        twin = self.d.create_item(owner="product", kind="question", subject="Twin", body="Ready.", options=AB)["code"]
        with self.d.conn:
            self.d.conn.execute("UPDATE items SET code = ? WHERE code = ?", (shared.lower(), twin))
        proved = self.ask("Closed with proof before")
        self.tap(proved)
        self.d.ack_item(owner="ops", code=proved, proof="Shipped in 1a2b3c4")
        by_card = self.ask("Closed by a card before")
        self.tap(by_card)
        first = self.ask("Follow up?", closes_codes=[by_card])
        owed = self.ask("Still owed")
        self.tap(owed)
        self.assertEqual(sorted(self.waiting()), sorted([shared, owed]))
        before = self.closed()
        self.assertEqual(before, sorted([(proved, "proof", "Shipped in 1a2b3c4"), (by_card, "card", first)]))
        self.tick()

        res = self.closer(path, [open_q, fyi, shared, proved, by_card, owed])
        closer = res["code"]
        self.assertEqual(closer, live or closer)
        self.assertEqual(self.keys(owed), ("1", closer), "the one row that was owed is closed by the card")
        self.assertEqual(self.keys(fyi), (None, None), "a read FYI nobody owed gets no completion record")
        self.assertEqual(self.keys(shared), (None, None), "a code two rows share is closed by nothing")
        self.assertEqual(self.keys(proved), ("1", None), "a row closed with proof keeps that close and gains no second one")
        self.assertEqual(self.keys(by_card), ("1", first), "the first closure stands")
        # The open decision is replaced by the card (the documented fold). That is a replacement, not a close.
        self.assertEqual(res.get("folded"), [open_q])
        self.assertEqual(self.meta(f"waiting_closed_by:{open_q}"), None)
        row = self.d.conn.execute("SELECT status, folded_into FROM items WHERE code = ?", (open_q,)).fetchone()
        self.assertEqual((row["status"], row["folded_into"]), ("delivered", closer))
        self.assertEqual(self.closed(), sorted(before + [(owed, "card", closer)]),
                         "the ledger gained exactly the one obligation the card closed")
        self.assertEqual(self.waiting(), [shared], "the shared code's row is still owed")

    def test_fresh_card_closes_only_what_was_owed(self) -> None:
        self.matrix("fresh")

    def test_existing_topic_card_closes_only_what_was_owed(self) -> None:
        self.matrix("existing-topic")

    def test_replacing_a_flagged_card_is_not_work_completed(self) -> None:
        # Fix & resend: the operator flags a card he has not answered; the agent resends a clean one with --closes.
        # The flagged card leaves Working, and the ledger lists nothing as closed.
        for path in ("fresh", "existing-topic"):
            with self.subTest(path=path):
                if path == "existing-topic":
                    self.ask("Rollup", topic_key=self.TOPIC)
                flagged = self.ask(f"Badly formatted card ({path})")
                self.d.flag_fix_resend(flagged, "too long")
                self.d.drain_deliveries()
                self.assertEqual(self.waiting(), [flagged], "a flagged card waits in Working for its resend")
                self.tick()
                self.closer(path, [flagged])
                self.assertEqual(self.waiting(), [])
                self.assertEqual(self.keys(flagged), ("1", None), "cleared from Working, with no closed-by record")
                self.assertEqual(self.closed(), [])

    def test_a_corrected_card_sent_with_parent_is_not_work_completed_either(self) -> None:
        # Security round on a720ef5: --parent was judged by a yes/no "was it owed", which a flag-only card answers
        # yes, so a corrected question sent with --parent (alone, or beside --closes) counted as a completion.
        for form in ("--parent", "--parent and --closes"):
            with self.subTest(form=form):
                flagged = self.ask(f"Badly formatted card ({form})")
                self.d.flag_fix_resend(flagged, "too long")
                self.d.drain_deliveries()
                self.assertEqual(self.waiting(), [flagged])
                self.tick()
                kw = {"parent_code": flagged, **({"closes_codes": [flagged]} if "closes" in form else {})}
                fixed = self.ask("The corrected question", **kw)
                self.assertEqual(self.waiting(), [], "the flagged card left Working")
                self.assertEqual(self.keys(flagged), ("1", None), "one outcome: replaced, with no closed-by record")
                self.assertIsNone(self.meta(f"{desk_d.WAITING_CLOSED_AT_META_PREFIX}{flagged}"))
                self.assertEqual(self.closed(), [], "no work was completed")
                self.tap(fixed)
                self.assertEqual(self.waiting(), [fixed], "the corrected card's answer is what is owed")
                self.d.dismiss_waiting_item(fixed)

    def test_a_card_close_is_dated_when_it_happened_and_only_once(self) -> None:
        # Security round on a720ef5: closed_24h dated a card close by the closer card's creation time, so a
        # 26-hour-old topic card refreshed with --closes took today's obligation out of Working and listed nothing.
        live = self.ask("Rollup", topic_key=self.TOPIC)
        self.tick(hours=26)
        owed = self.ask("Owed today")
        self.tap(owed)
        self.tick()
        self.assertEqual(self.closer("existing-topic", [owed])["code"], live)
        closed_at = desk_d.iso_utc(self.now)

        def entry():
            return [(c["code"], c["how"], c["by"], c["closed_at"]) for c in deck_views.load_owed(self.d.conn, now_dt=self.now)["closed_24h"]]

        self.assertEqual(self.waiting(), [])
        self.assertEqual(entry(), [(owed, "card", live, closed_at)], "listed, at the time the row was closed")
        self.tick(hours=2)
        self.closer("existing-topic", [owed])  # a later refresh of the same card
        self.tick(hours=1)
        self.closer("fresh", [owed])  # and another card naming it
        self.assertEqual(entry(), [(owed, "card", live, closed_at)], "the first closure and its time stand")
        self.assertEqual(self.meta(f"{desk_d.WAITING_CLOSED_AT_META_PREFIX}{owed}"), closed_at)
        self.tick(hours=20)
        self.assertEqual(entry(), [(owed, "card", live, closed_at)], "23 hours after the close")
        self.tick(hours=2)
        self.assertEqual(entry(), [], "the window is measured from the close, not from the closer card's age")

    def test_a_flag_on_a_card_the_operator_already_answered_does_not_unmake_the_obligation(self) -> None:
        code = self.ask("Answered, then flagged")
        self.tap(code)
        self.d.flag_fix_resend(code, "")
        self.d.drain_deliveries()
        self.tick()
        closer = self.closer("fresh", [code])["code"]
        self.assertEqual(self.keys(code), ("1", closer), "his answer is what was owed; the card closes that")

    def test_parent_takeover_is_recorded_only_for_a_parent_that_was_owed(self) -> None:
        fyi = self.d.create_item(owner="ops", kind="notice", subject="Build green", body="All checks passed.")["code"]
        self.d.decide_item(fyi, "ack", "")
        proved = self.ask("Closed with proof before")
        self.tap(proved)
        self.d.ack_item(owner="ops", code=proved, proof="Shipped in 1a2b3c4")
        owed = self.ask("Still owed")
        self.tap(owed)
        self.tick()
        children = {p: self.ask(f"Follow-up to {p}", parent_code=p) for p in (fyi, proved, owed)}
        self.assertEqual([self.meta(f"waiting_closed_by:{p}") for p in (fyi, proved, owed)], [None, None, children[owed]])
        self.assertEqual(self.closed(), sorted([(proved, "proof", "Shipped in 1a2b3c4"), (owed, "card", children[owed])]))


class FoldingTests(OwedFixture):
    def test_child_question_replaces_open_parent_on_the_deck(self) -> None:
        parent = self.ask("Which rollout?")
        self.tick()
        res = self.d.create_item(owner="ops", kind="question", subject="Rollout, with the new numbers", body="Pick.",
                                 options=AB, parent_code=parent)
        self.assertEqual(res["replaced_parent"], parent)
        self.assertEqual([i["code"] for i in self.d.open_items()], [res["code"]], "one topic shows one card")
        row = self.d.conn.execute("SELECT status, folded_into FROM items WHERE code = ?", (parent,)).fetchone()
        self.assertEqual((row["status"], row["folded_into"]), ("delivered", res["code"]))

    def test_notice_never_replaces_an_open_decision_but_replaces_a_notice(self) -> None:
        question = self.ask()
        self.tick()
        self.d.create_item(owner="ops", kind="notice", subject="FYI", body="Context for you.", parent_code=question)
        self.assertIn(question, [i["code"] for i in self.d.open_items()])
        first = self.d.create_item(owner="ops", kind="notice", subject="Catch-up 1", body="Nothing needs you.")["code"]
        self.tick()
        second = self.d.create_item(owner="ops", kind="notice", subject="Catch-up 2", body="Nothing needs you.", parent_code=first)
        self.assertEqual(second["replaced_parent"], first)
        self.assertNotIn(first, [i["code"] for i in self.d.open_items()])

    def test_steer_reply_and_inferred_parents_never_replace(self) -> None:
        parent = self.ask()
        self.tick()
        self.d.create_item(owner="ops", kind="notice", subject="Waiting on security, not you: review running",
                           body="Review running.", reply_to=parent)
        inferred = self.d.create_item(owner="ops", kind="question", subject=f"{parent} follow-up question", body="Pick.", options=AB)
        self.assertNotIn("replaced_parent", inferred)
        self.assertIn(parent, [i["code"] for i in self.d.open_items()])

    def test_operator_follow_up_thought_never_removes_an_open_card(self) -> None:
        parent = self.ask()
        res = self.d.create_item(owner="ops", kind="dump", subject="Thought", body="one more thing on this", parent_code=parent)
        self.assertNotIn("replaced_parent", res)
        self.assertIn(parent, [i["code"] for i in self.d.open_items()])

    def test_code_shared_by_two_workspaces_is_taken_over_by_nothing(self) -> None:
        parent = self.ask()
        twin = self.d.create_item(owner="product", kind="question", subject="Twin", body="Ready.", options=AB)["code"]
        with self.d.conn:
            self.d.conn.execute("UPDATE items SET code = ? WHERE code = ?", (parent.lower(), twin))
        res = self.ask("Follow-up", parent_code=parent)
        self.assertEqual(sorted((i["code"], i["owner"]) for i in self.d.open_items()),
                         sorted([(parent, "ops"), (parent.lower(), "product"), (res, "ops")]),
                         "a bare code that names two rows folds neither")
        self.assertIsNone(self.meta(f"waiting_closed_by:{parent}"))

    def test_alert_parent_is_never_replaced(self) -> None:
        alert = self.d.upsert_alert_item(owner="ops", alert_key="backup:nightly", subject="Backup failed",
                                         body="Nightly backup failed.", urgency="urgent",
                                         alert_meta={"alert_key": "backup:nightly", "severity": "urgent", "source": "monitor"})
        res = self.ask("Restore from the older backup?", parent_code=alert["code"])
        self.assertIn(alert["code"], [i["code"] for i in self.d.open_items()])
        self.assertIn(res, [i["code"] for i in self.d.open_items()])

    def test_child_decision_supersedes_the_parents_waiting_row(self) -> None:
        parent = self.ask()
        self.tap(parent)
        self.tick()
        child = self.ask("One more choice", parent_code=parent)
        self.assertEqual(self.waiting(), [], "the open child is the one card for the topic")
        self.assertEqual(self.meta(f"waiting_closed_by:{parent}"), child)
        self.tap(child, "B: Hold")
        self.assertEqual(self.waiting(), [child], "the obligation moved to the child")

    def test_follow_up_dump_takes_over_the_row(self) -> None:
        parent = self.ask()
        self.tap(parent)
        self.tick()
        dump = self.d.submit_pwa_dump(text="one more thing on this", parent_code=parent)["routes"][0]["code"]
        self.assertEqual(self.waiting(), [dump])


class AckThreadTests(OwedFixture):
    def test_ack_on_a_folded_card_lands_on_the_live_card(self) -> None:
        parent = self.ask()
        self.tick()
        child = self.ask("Updated question", parent_code=parent)
        res = self.d.ack_item(owner="ops", code=parent, status_text="Checking the numbers now.")
        self.assertEqual((res["code"], res["threaded_to"], res["asked_code"]), (child, child, parent))
        self.assertEqual(deck_views.load_item_waiting_ack(self.d.conn, child)["status"], "Checking the numbers now.")
        self.assertIsNone(self.meta(f"waiting_ack:{parent}"))

    def test_ack_on_a_superseded_answer_shows_on_the_card_that_took_over(self) -> None:
        parent = self.ask()
        self.tap(parent)
        self.tick()
        child = self.ask("One more choice", parent_code=parent)
        self.tap(child)
        res = self.d.ack_item(owner="ops", code=parent, status_text="Rolling it out now.")
        self.assertEqual(res["threaded_to"], child)
        rows = deck_views.load_waiting_items(self.d.conn, cutoff=desk_d.iso_utc(self.now), working_starts_provider=None)
        self.assertEqual([(w["code"], w["waiting_ack"]["status"]) for w in rows], [(child, "Rolling it out now.")])

    def test_done_never_pre_dismisses_an_open_card(self) -> None:
        parent = self.ask()
        self.tap(parent)
        self.tick()
        child = self.ask("One more choice", parent_code=parent)
        for asked in (parent, child):
            with self.assertRaisesRegex(ValueError, f"nothing to close: {child} still waits"):
                self.d.ack_item(owner="ops", code=asked, status_text="Finished.", done=True)
        self.assertEqual([self.meta(f"dismissed_waiting:{c}") for c in (parent, child)], [None, None])
        self.assertIsNone(self.meta(f"waiting_ack:{child}"), "a refused close leaves no status behind either")
        self.tap(child)
        self.assertEqual(self.waiting(), [child])

    def test_an_early_done_on_an_open_question_cannot_hide_the_later_tap(self) -> None:
        # Security round on 23aed45: `ack --done` on a card that still waited wrote dismissed_waiting, so the work
        # the operator's later tap started never reached Working.
        code = self.ask()
        with self.assertRaisesRegex(ValueError, "still waits on"):
            self.d.ack_item(owner="ops", code=code, status_text="All done here.", done=True)
        self.assertIsNone(self.meta(f"dismissed_waiting:{code}"))
        self.d.ack_item(owner="ops", code=code, status_text="Still looking into it.")  # a status is not a close
        self.tap(code)
        self.assertEqual(self.waiting(), [code], "the tap is owed")

    def test_done_on_the_parent_of_a_follow_up_dump_closes_the_dump(self) -> None:
        # Security round on 23aed45: the dump took the parent's place in Working, the ack did not follow it, and
        # `steer done <parent> --proof` reported success while the dump stayed owed.
        parent = self.ask()
        self.tap(parent)
        self.tick()
        dump = self.d.submit_pwa_dump(text="one more thing on this", parent_code=parent)["routes"][0]["code"]
        self.d.drain_deliveries()
        self.assertEqual(self.waiting(), [dump])
        self.tick()
        res = self.d.ack_item(owner="ops", code=parent, proof="Both parts shipped in 4be1d02")
        self.assertEqual((res["code"], res["threaded_to"], res["asked_code"], res.get("closed")), (dump, dump, parent, True))
        self.assertEqual(self.waiting(), [], "the row Working showed is the row that closed")
        doc = deck_views.load_owed(self.d.conn, now_dt=self.now)
        self.assertEqual([(c["code"], c["how"]) for c in doc["closed_24h"]], [(dump, "proof")])
        self.assertIsNone(self.meta(f"dismissed_waiting:{parent}"), "nothing is written on the row nobody could see")

    def test_a_status_on_a_superseded_topic_card_lands_on_the_newer_card(self) -> None:
        old = self.ask(topic_key="deploy:key")
        self.tap(old)
        self.tick()
        new = self.d.submit_pwa_dump(text="ops: and rotate the other key too")["routes"][0]["code"]
        with self.d.conn:
            self.d.conn.execute("UPDATE items SET topic_key = 'deploy:key' WHERE code = ?", (new,))
        self.d.drain_deliveries()
        self.assertEqual(self.waiting(), [new])
        res = self.d.ack_item(owner="ops", code=old, proof="Both keys rotated; CI green")
        self.assertEqual((res["code"], res.get("threaded_to")), (new, new))
        self.assertEqual(self.waiting(), [])

    def test_plain_ack_is_unchanged(self) -> None:
        code = self.ask()
        self.tap(code)
        res = self.d.ack_item(owner="ops", code=code, status_text="On it.")
        self.assertEqual(res["code"], code)
        self.assertNotIn("threaded_to", res)
        self.assertNotIn("proof", res)


class ClarifyCardTests(OwedFixture):
    TEXT = "when does our email go out to the next waves"

    def card(self):
        cards = [i for i in self.d.open_items() if str(i["topic_key"] or "").startswith(desk_d.CLARIFY_TOPIC_PREFIX)]
        self.assertEqual(len(cards), 1)
        return cards[0]

    def inbound(self):
        return [(r["status"], r["route_method"]) for r in self.d.conn.execute("SELECT status, route_method FROM inbound ORDER BY rowid DESC")]

    def test_unrouted_message_becomes_one_card_with_a_tap_per_workspace(self) -> None:
        res = self.d.submit_pwa_dump(text=self.TEXT)
        self.assertEqual(res["status"], "needs_clarify")
        card = self.card()
        self.assertEqual(res["clarify_code"], card["code"])
        self.assertEqual((card["owner"], card["kind"], card["subject"], card["body"]),
                         (desk_d.LOCAL_OWNER, "question", desk_d.CLARIFY_SUBJECT, self.TEXT))
        self.assertIsNone(card["expires_at"], "a routing card never expires and drops the message again")
        labels = [o["label"] for o in json.loads(card["options_json"])]
        self.assertEqual(labels, [desk_d.WORKSPACE_LABELS.get(o) or o.title() for o in desk_d.OWNERS] + [desk_d.CLARIFY_DISMISS_LABEL])
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM outbound").fetchone()[0], 0)

    def test_one_tap_routes_the_original_words_with_zero_new_text(self) -> None:
        self.d.submit_pwa_dump(text=self.TEXT)
        card = self.card()
        owners = json.loads(self.meta(f"{desk_d.CLARIFY_CARD_META_PREFIX}{card['code']}"))["owners"]
        key = next(k for k, o in owners.items() if o == "product")
        self.tick()
        out = self.d.decide_item(card["code"], "option", f"{key}: Product", expected_revision=1)
        self.assertEqual((out["status"], out["reply"], out["routed"]["owner"]), ("delivered", "Product", "product"))
        self.assertEqual(self.inbound(), [("routed", "clarify_pick")])
        dump = self.d.conn.execute("SELECT kind, owner, body, status FROM items WHERE code = ?", (out["routed"]["code"],)).fetchone()
        self.assertEqual(tuple(dump), ("dump", "product", self.TEXT, "answered"))
        self.d.drain_deliveries()
        self.assertEqual([(o, t) for o, t, _p in self.transport.sent], [("product", "product-orchestrator")])
        self.assertIn(self.TEXT, self.transport.sent[0][2])
        self.assertEqual(self.waiting(), [out["routed"]["code"]], "the routed dump is owed like any other dump")
        self.assertEqual([i["code"] for i in self.d.open_items()], [])

    def test_dismiss_sets_the_message_aside(self) -> None:
        self.d.submit_pwa_dump(text=self.TEXT)
        card = self.card()
        out = self.d.decide_item(card["code"], "option", f"{desk_d.CLARIFY_DISMISS_KEY}: {desk_d.CLARIFY_DISMISS_LABEL}", expected_revision=1)
        self.assertEqual(out["reply"], "Dismissed")
        self.assertEqual(self.inbound(), [("held", "clarify_dismissed")])
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM items WHERE kind = 'dump'").fetchone()[0], 0)
        self.assertEqual(self.d.backfill_clarify_cards(), [])

    def test_typed_reply_goes_to_the_local_workspace_with_the_note(self) -> None:
        self.d.submit_pwa_dump(text=self.TEXT)
        card = self.card()
        out = self.d.decide_item(card["code"], "steer", "this is about the launch list", expected_revision=1)
        self.assertEqual(out["routed"]["owner"], desk_d.LOCAL_OWNER)
        body = self.d.conn.execute("SELECT body FROM items WHERE code = ?", (out["routed"]["code"],)).fetchone()[0]
        self.assertEqual(body, f"{self.TEXT}\n\nRouting note: this is about the launch list")
        with self.assertRaisesRegex(KeyError, "open item not found"):
            self.d.decide_item(card["code"], "option", "A: Ops", expected_revision=1)

    def typed(self, n: int, reply: str):
        """Type ``reply`` on a fresh routing card; returns (workspace it went to, the dump's body, the message, card reply)."""
        text = f"{self.TEXT} ({n})"
        self.d.submit_pwa_dump(text=text)
        self.tick()
        out = self.d.decide_item(self.card()["code"], "steer", reply, expected_revision=1)
        body = self.d.conn.execute("SELECT body FROM items WHERE code = ?", (out["routed"]["code"],)).fetchone()[0]
        return out["routed"]["owner"], body, text, out["reply"]

    def test_a_typed_reply_that_opens_with_one_workspace_routes_there_like_its_tap(self) -> None:
        # Live feedback: "<Workspace>. Only <workspace> has ..." typed on a routing card went to the local workspace.
        self.assertNotEqual(desk_d.LOCAL_OWNER, "product")
        cases = (
            ("Product. Only product has the launch list", "product", "Only product has the launch list"),  # label
            ("product", "product", ""),  # id, nothing else: exactly the tap
            ("PRODUCT - they own the list", "product", "they own the list"),
            ("App: launch list", "product", "launch list"),  # an alias only one workspace has
            ("Personal\nnot work", "personal", "not work"),
            ("B.", "product", ""),  # the card's own letter for it
            ("b) for the launch", "product", "for the launch"),
            ("Product. The product list, I mean.", "product", "The product list, I mean."),
            # Security round on 8355b9f: only the separator is dropped; the note keeps its own punctuation.
            ("Product: .env is missing", "product", ".env is missing"),
            ("B: --dry-run only", "product", "--dry-run only"),
            ("Product — they own it", "product", "they own it"),
            ("Product. Fine. Tell personal too", "product", "Fine. Tell personal too"),  # past the first clause
            # Security round on 33a4a6f: a hyphenated word is one token, so "product-ops" does not name Ops.
            ("Product. product-ops is fine", "product", "product-ops is fine"),
            ("Product: the ops-team knows", "product", "the ops-team knows"),
            ("B. C is the old one", "product", "C is the old one"),  # a letter with no separator is a word
        )
        for n, (reply, owner, note) in enumerate(cases):
            with self.subTest(reply=reply):
                went, body, text, shown = self.typed(n, reply)
                self.assertEqual(went, owner)
                self.assertEqual(body, f"{text}\n\nRouting note: {note}" if note else text, "the rest of the reply is the note")
                self.assertEqual(shown, desk_d.WORKSPACE_LABELS[owner], "answered as the tap would be")
        self.assertEqual({o for o, _ in self.inbound()}, {"routed"})
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM outbound").fetchone()[0], 0, "zero tokens")

    def test_a_typed_reply_that_names_no_single_workspace_stays_local_whole(self) -> None:
        local = desk_d.LOCAL_OWNER
        replies = (
            "Product or personal, not sure",  # a name inside a sentence
            "App is broken again",
            "product-team should look",
            "not product",
            "B, C or A?",
            "A discord thing for the app",
            "Product, personal",  # two workspaces named the same way
            "Product. Personal.",
            "this is about the launch list",
            # Security round on 8355b9f. Another workspace named in the first clause of the note:
            "Product, or Personal?",
            "Product. Send me the list",  # "me" is another workspace's alias
            # The name does not stand alone: one separator, then whitespace or the end.
            "B—FYI",
            "Product.example is unavailable",
            "Product...",
            "B ...",
            "Product:: x",
            # Security round on 33a4a6f: two explicit picks. The second is this card's letter with its separator.
            "B. C.",
            "B: C",
            "Product. Plan A.",
        )
        for n, reply in enumerate(replies):
            with self.subTest(reply=reply):
                went, body, text, _ = self.typed(n, reply)
                self.assertEqual((went, body), (local, f"{text}\n\nRouting note: {reply}"))
        with mock.patch.dict(desk_d.TYPED_NAME_TO_OWNERS, {"crew": [o for o in desk_d.OWNERS if o != local]}):
            with self.subTest("an alias two workspaces share names neither"):
                self.assertIsNone(desk_d.workspace_named("crew"))
                went, body, text, _ = self.typed(100, "Crew. Either of them")
                self.assertEqual((went, body), (local, f"{text}\n\nRouting note: Crew. Either of them"))
        with self.subTest("a workspace this card does not offer is not routed to"):
            self.d.submit_pwa_dump(text="one more")
            card = self.card()
            key = f"{desk_d.CLARIFY_CARD_META_PREFIX}{card['code']}"
            info = json.loads(self.meta(key))
            info["owners"] = {k: o for k, o in info["owners"].items() if o != "product"}
            with self.d.conn:
                self.d.conn.execute("UPDATE meta SET value = ? WHERE key = ?", (json.dumps(info), key))
            out = self.d.decide_item(card["code"], "steer", "Product. Please", expected_revision=1)
            self.assertEqual(out["routed"]["owner"], local)
        with self.subTest("a second workspace counts even when this card does not offer it"):
            self.assertIn("personal", desk_d.OWNERS)
            self.assertEqual(desk_d.typed_workspace_pick("Product, Personal.", {"A": local, "B": "product"}), (None, "Product, Personal."))
            self.assertEqual(desk_d.typed_workspace_pick("Product, thanks.", {"A": local, "B": "product"}), ("product", "thanks."))

    def test_a_typed_name_is_found_in_the_reply_as_typed_not_in_a_lowercased_copy(self) -> None:
        # Security round on 8355b9f: offsets were taken from the lowercased reply, and lowercasing "İ" gives two
        # code points, so a label that resolved by name could not be picked by typing it.
        label = "İstanbul"
        self.assertNotEqual(len(label.lower()), len(label))
        with mock.patch.dict(desk_d.TYPED_NAME_TO_OWNERS, {label.lower(): ["product"]}):
            self.assertEqual(desk_d.workspace_named(label), "product")
            offered = {"A": desk_d.LOCAL_OWNER, "B": "product"}
            self.assertEqual(desk_d.typed_workspace_pick(label, offered), ("product", ""))
            self.assertEqual(desk_d.typed_workspace_pick(f"{label}. Only they have it", offered), ("product", "Only they have it"))
            self.assertEqual(desk_d.typed_workspace_pick(f"{label}: .env is missing", offered), ("product", ".env is missing"))

    def test_a_typed_name_is_read_by_the_jump_rule(self) -> None:
        self.assertEqual([desk_d.workspace_named(n) for n in ("product", " Product ", "ENG", "nowhere", "")],
                         ["product", "product", "product", None, None])
        # An id wins over another workspace's alias of the same word, wherever each sits in the config.
        with mock.patch.dict(desk_d.TYPED_NAME_TO_OWNERS, {"product": ["personal", "product"]}):
            self.assertEqual(desk_d.workspace_named("product"), "product")
            self.assertEqual(desk_d.typed_workspace_pick("Product.", {"A": "personal", "B": "product"}), ("product", ""))
            # Security round on 33a4a6f: the note is read by the same rule. The id is Product there too, even
            # though Personal lists the word as an alias; Personal by its own name is still a second workspace.
            offered = {"A": "personal", "B": "product"}
            self.assertEqual(desk_d.typed_workspace_pick("Product. Only product has it", offered), ("product", "Only product has it"))
            self.assertEqual(desk_d.typed_workspace_pick("Product. Personal too", offered), (None, "Product. Personal too"))

    def test_an_alternative_in_the_note_is_found_by_any_configured_name_also_one_with_a_symbol_or_two_claimants(self) -> None:
        # Security round on 6f97e18, on a real routing card. With Personal labelled "#Sales", "#Sales. Good." was
        # a pick, but "Product, or #Sales?" went to Product: the note was read from word starts only. And
        # "Product, or crew?" went to Product when two other workspaces claim "crew": a shared name was nobody.
        local = desk_d.LOCAL_OWNER
        others = [o for o in desk_d.OWNERS if o != "product"]
        self.assertGreaterEqual(len(others), 2)
        shared = {"#sales": ["personal"], "crew": others[:2], "squad": ["product", "personal"]}
        with mock.patch.dict(desk_d.TYPED_NAME_TO_OWNERS, shared):
            routed = (
                ("#Sales. Good.", "personal", "Good."),  # the head already read a label with a symbol
                ("Product. #Sales-team is fine", "product", "#Sales-team is fine"),  # part of a longer word
                ("Product. hash # sales ok", "product", "hash # sales ok"),
                ("Product. Only product has it", "product", "Only product has it"),  # exact id, its own
            )
            for n, (reply, owner, note) in enumerate(routed):
                with self.subTest(reply=reply):
                    went, body, text, _ = self.typed(200 + n, reply)
                    self.assertEqual((went, body), (owner, f"{text}\n\nRouting note: {note}"))
            stays = (
                "Product, or #Sales?",
                "Product: ask #Sales",
                "Product, or crew?",  # two other workspaces claim it: an alternative, though not one workspace
                "Product. the squad knows",  # Product shares it with another workspace
                "#Sales, or product?",
            )
            for n, reply in enumerate(stays):
                with self.subTest(reply=reply):
                    went, body, text, _ = self.typed(300 + n, reply)
                    self.assertEqual((went, body), (local, f"{text}\n\nRouting note: {reply}"))
            self.assertEqual([desk_d.workspaces_named(n) for n in ("crew", "#Sales", "nowhere")], [others[:2], ["personal"], []])
        # Exact-id precedence holds in the note: "product" is Product's id even if Personal lists the word too.
        with mock.patch.dict(desk_d.TYPED_NAME_TO_OWNERS, {"product": ["personal", "product"]}):
            self.assertEqual(self.typed(400, "Product. Only product has it")[0], "product")
            self.assertEqual(desk_d.workspaces_named("product"), ["product"])

    def test_punctuation_inside_a_label_does_not_end_the_first_clause(self) -> None:
        # Security round on c340319, on a real routing card. With Personal labelled "! Support", "! Support. Good."
        # was a pick, but "Product, or ! Support?" went to Product: the clause was cut at the "!" before any
        # label was matched. Labels are matched first; only punctuation outside one ends the clause.
        local = desk_d.LOCAL_OWNER
        with mock.patch.dict(desk_d.TYPED_NAME_TO_OWNERS, {"! support": ["personal"], "r&d. team": ["personal"], "go! now": ["product"]}):
            routed = (
                ("! Support. Good.", "personal", "Good."),
                ("Product. Fine!Support can wait", "product", "Fine!Support can wait"),  # not the label: no space
                ("Product: done. ! Support is next", "product", "done. ! Support is next"),  # past the first clause
                ("Product, go! now is theirs", "product", "go! now is theirs"),  # its own label, punctuation and all
                ("Product, go! now. Personal later", "product", "go! now. Personal later"),  # the clause ends after it
            )
            for n, (reply, owner, note) in enumerate(routed):
                with self.subTest(reply=reply):
                    went, body, text, _ = self.typed(500 + n, reply)
                    self.assertEqual((went, body), (owner, f"{text}\n\nRouting note: {note}"))
            stays = (
                "Product, or ! Support?",
                "Product: ask ! Support",
                "Product, or R&D. Team?",
                "Product. Fine! Support can wait",  # the label as typed, wherever it starts
                "Product, go! now or personal",  # its own label does not end the clause, so Personal is seen
            )
            for n, reply in enumerate(stays):
                with self.subTest(reply=reply):
                    went, body, text, _ = self.typed(600 + n, reply)
                    self.assertEqual((went, body), (local, f"{text}\n\nRouting note: {reply}"))

    def test_unknown_option_is_refused_and_changes_nothing(self) -> None:
        self.d.submit_pwa_dump(text=self.TEXT)
        card = self.card()
        for decision, note in (("option", "Q: Nowhere"), ("approve", "")):
            with self.assertRaisesRegex(ValueError, "pick a workspace"):
                self.d.decide_item(card["code"], decision, note, expected_revision=1)
        self.assertEqual(self.inbound(), [("needs_clarify", "clarify")])
        self.assertEqual(self.card()["code"], card["code"])

    def test_workspace_that_left_the_config_is_refused_not_guessed(self) -> None:
        self.d.submit_pwa_dump(text=self.TEXT)
        card = self.card()
        key = f"{desk_d.CLARIFY_CARD_META_PREFIX}{card['code']}"
        info = json.loads(self.meta(key))
        info["owners"]["A"] = "Ops"  # the same letters in another case are another, retired workspace
        with self.d.conn:
            self.d.conn.execute("UPDATE meta SET value = ? WHERE key = ?", (json.dumps(info), key))
        with self.assertRaisesRegex(ValueError, "not in today's config"):
            self.d.decide_item(card["code"], "option", "A: Ops", expected_revision=1)
        self.assertEqual(self.inbound(), [("needs_clarify", "clarify")])
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM items WHERE kind = 'dump'").fetchone()[0], 0)
        self.assertEqual(self.card()["code"], card["code"])

    def test_undo_takes_the_route_back(self) -> None:
        self.d.submit_pwa_dump(text=self.TEXT)
        card = self.card()
        out = self.d.decide_item(card["code"], "option", "A: Ops", expected_revision=1, delay_seconds=6)
        self.d.undo_decision(card["code"], decision_id=out["decision_id"])
        self.assertEqual(self.inbound(), [("needs_clarify", "clarify")])
        self.assertEqual(self.card()["code"], card["code"])
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM items WHERE kind = 'dump'").fetchone()[0], 0)
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 0)

    def test_a_replayed_key_after_undo_reports_the_cancellation(self) -> None:
        kw = {"text": "ops: Check the swap tile", "delay_seconds": 6,
              "idempotency_key": "review-key-0001", "idempotency_hash": "h" * 64}
        first = self.d.submit_pwa_dump(**kw)
        self.assertEqual(first["status"], "routed")
        self.assertEqual(self.d.submit_pwa_dump(**kw)["rowid"], first["rowid"], "an unchanged retry is the same message")
        self.d.undo_dumps(first["undo_codes"], undo_token=first["undo_token"])
        replay = self.d.submit_pwa_dump(**kw)
        self.assertEqual((replay["status"], replay["routes"], replay["rowid"]), ("undone", [], first["rowid"]))
        self.assertNotIn("undo_token", replay)
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM items WHERE kind = 'dump'").fetchone()[0], 0)

    def test_undo_is_refused_once_the_message_was_sent_on(self) -> None:
        self.d.submit_pwa_dump(text=self.TEXT)
        card = self.card()
        out = self.d.decide_item(card["code"], "option", "A: Ops", expected_revision=1)
        self.d.drain_deliveries()
        with self.assertRaises(desk_d.UndoConflictError):
            self.d.undo_decision(card["code"], decision_id=out["decision_id"])
        self.assertEqual(self.inbound(), [("routed", "clarify_pick")])

    def test_backfill_cards_old_stuck_rows_once_and_folds_double_sends(self) -> None:
        with self.d.conn:
            for rowid, text, at in ((-5, self.TEXT, "2027-01-04T10:00:00Z"), (-6, self.TEXT, "2027-01-04T10:00:10Z"),
                                    (-7, "app load speed: skeleton or app shell?", "2027-01-04T11:00:00Z"),
                                    (-8, desk_d.EXPIRED_PROMPT_TEXT, "2026-11-01T11:00:00Z")):
                self.d.conn.execute(
                    "INSERT INTO inbound(rowid, sender, text, received_at, status, route_method, route_json) "
                    "VALUES (?, 'operator-pwa', ?, ?, 'needs_clarify', 'clarify', '[]')", (rowid, text, at))
        created = self.d.backfill_clarify_cards()
        self.assertEqual(len(created), 2, "one card per distinct stuck message; expired text is skipped")
        self.assertEqual(self.d.backfill_clarify_cards(), [], "idempotent")
        twin = next(i for i in self.d.open_items() if i["body"] == self.TEXT)
        self.d.decide_item(twin["code"], "option", "B: Product", expected_revision=1)
        states = dict((r["rowid"], r["status"]) for r in self.d.conn.execute("SELECT rowid, status FROM inbound"))
        self.assertEqual((states[-5], states[-6], states[-7]), ("routed", "routed", "needs_clarify"))
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM items WHERE kind = 'dump'").fetchone()[0], 1)
        self.assertEqual(self.d.backfill_clarify_cards(), [])

    def cards(self):
        return [i for i in self.d.open_items() if str(i["topic_key"] or "").startswith(desk_d.CLARIFY_TOPIC_PREFIX)]

    def rows_of(self, code):
        return json.loads(self.meta(f"{desk_d.CLARIFY_CARD_META_PREFIX}{code}"))["rows"]

    def test_messages_that_share_their_first_600_characters_get_a_card_each(self) -> None:
        # Security round on 23aed45: a double send was recognised by the 600-character preview, so a second,
        # different message with the same opening got no card at all.
        opening = "status of the launch plan " * 30
        first = self.d.submit_pwa_dump(text=opening + "for the spring wave")
        self.tick()
        second = self.d.submit_pwa_dump(text=opening + "for the autumn wave, a different question")
        cards = self.cards()
        self.assertEqual(sorted(c["code"] for c in cards), sorted([first["clarify_code"], second["clarify_code"]]))
        self.assertEqual(cards[0]["body"], cards[1]["body"], "the previews are equal; the messages are not")
        self.assertEqual([self.rows_of(c["code"]) for c in cards], [[first["rowid"]], [second["rowid"]]])

    def test_second_auto_receipt_names_the_shared_card(self) -> None:
        first = self.d.submit_pwa_dump(text=self.TEXT)
        second = self.d.submit_pwa_dump(text=self.TEXT)
        self.assertLess(second["rowid"], first["rowid"])
        self.assertEqual(second["clarify_code"], first["clarify_code"])
        self.assertEqual(self.rows_of(self.card()["code"]), [first["rowid"], second["rowid"]])
        self.assertEqual(self.d.backfill_clarify_cards(), [])

    def test_a_double_send_joins_the_card_and_its_rows_are_stored(self) -> None:
        with self.d.conn:
            for rowid, at in ((-5, "2027-01-04T10:00:00Z"), (-6, "2027-01-04T10:00:10Z")):
                self.d.conn.execute(
                    "INSERT INTO inbound(rowid, sender, text, received_at, status, route_method, route_json) "
                    "VALUES (?, 'operator-pwa', ?, ?, 'needs_clarify', 'clarify', '[]')", (rowid, self.TEXT, at))
        (code,) = self.d.backfill_clarify_cards()
        self.assertEqual(sorted(self.rows_of(code)), [-6, -5])
        self.d.decide_item(code, "option", f"{desk_d.CLARIFY_DISMISS_KEY}: {desk_d.CLARIFY_DISMISS_LABEL}", expected_revision=1)
        self.assertEqual(sorted(json.loads(self.meta(f"{desk_d.CLARIFY_PICK_META_PREFIX}{code}"))["rows"]), [-6, -5])

    def test_retention_redacts_the_preview_on_open_and_answered_cards(self) -> None:
        # Security round on 23aed45: retention redacted the inbound text and left its copy in the card body for good.
        answered = self.d.submit_pwa_dump(text="private note one, already handled")["clarify_code"]
        self.d.decide_item(answered, "option", f"{desk_d.CLARIFY_DISMISS_KEY}: {desk_d.CLARIFY_DISMISS_LABEL}", expected_revision=1)
        self.tick()
        still_open = self.d.submit_pwa_dump(text="private note two, never answered")["clarify_code"]
        self.tick(days=desk_d.DUMP_RETENTION_DAYS - 1)
        self.d.prune_old_dumps()
        bodies = dict(self.d.conn.execute("SELECT code, body FROM items WHERE code IN (?, ?)", (answered, still_open)).fetchall())
        self.assertEqual(bodies, {answered: "private note one, already handled", still_open: "private note two, never answered"},
                         "inside retention the preview stays")
        self.tick(days=2)
        self.d.prune_old_dumps()
        self.assertEqual({r["text"] for r in self.d.conn.execute("SELECT text FROM inbound")}, {desk_d.EXPIRED_PROMPT_TEXT})
        bodies = dict(self.d.conn.execute("SELECT code, body FROM items WHERE code IN (?, ?)", (answered, still_open)).fetchall())
        self.assertEqual(bodies, dict.fromkeys((answered, still_open), desk_d.EXPIRED_PROMPT_TEXT))
        leaked = self.d.conn.execute(
            "SELECT COUNT(*) FROM items WHERE body LIKE '%private note%' OR subject LIKE '%private note%' "
            "OR context LIKE '%private note%' OR reply_text LIKE '%private note%'").fetchone()[0]
        self.assertEqual(leaked, 0)

    def test_a_tap_after_expiry_touches_only_its_own_message(self) -> None:
        # Security round on 23aed45: the tap matched other rows by text, and after retention every expired message
        # carries the same words, so answering one question dismissed unrelated messages.
        mine = self.d.submit_pwa_dump(text="first unrelated message")
        self.tick()
        other = self.d.submit_pwa_dump(text="second unrelated message")
        self.tick(days=desk_d.DUMP_RETENTION_DAYS + 1)
        self.d.prune_old_dumps()
        self.d.decide_item(mine["clarify_code"], "option", f"{desk_d.CLARIFY_DISMISS_KEY}: {desk_d.CLARIFY_DISMISS_LABEL}", expected_revision=1)
        states = dict((r["rowid"], (r["status"], r["route_method"])) for r in self.d.conn.execute("SELECT rowid, status, route_method FROM inbound"))
        self.assertEqual(states, {mine["rowid"]: ("held", "clarify_dismissed"), other["rowid"]: ("needs_clarify", "clarify")})
        self.assertEqual([c["code"] for c in self.cards()], [other["clarify_code"]], "the other question is still open")

    def test_a_tap_routes_from_the_copy_that_still_has_its_words(self) -> None:
        # Security round on 78d12e4: only the card's first inbound row was checked. With the same message sent twice
        # 29 days apart, retention redacted the older copy, the preview stayed, and tapping Product dismissed the
        # card and routed nothing.
        first = self.d.submit_pwa_dump(text=self.TEXT)
        self.tick(days=29)
        second = self.d.submit_pwa_dump(text=self.TEXT)
        card = self.card()
        self.assertEqual((card["code"], self.rows_of(card["code"])), (first["clarify_code"], [first["rowid"], second["rowid"]]))
        self.tick(days=2)
        self.d.prune_old_dumps()
        texts = dict(self.d.conn.execute("SELECT rowid, text FROM inbound").fetchall())
        self.assertEqual(texts, {first["rowid"]: desk_d.EXPIRED_PROMPT_TEXT, second["rowid"]: self.TEXT})
        self.assertEqual(self.card()["body"], self.TEXT, "one copy is still inside retention, so the preview stays")
        out = self.d.decide_item(card["code"], "option", "B: Product", expected_revision=1)
        self.assertEqual((out["reply"], out["routed"]["owner"]), ("Product", "product"))
        dump = self.d.conn.execute("SELECT kind, owner, body, trigger_rowid FROM items WHERE code = ?", (out["routed"]["code"],)).fetchone()
        self.assertEqual(tuple(dump), ("dump", "product", self.TEXT, second["rowid"]), "routed from the intact copy")
        self.assertEqual(self.inbound(), [("routed", "clarify_pick"), ("routed", "clarify_pick")])

    def test_a_fully_expired_message_is_never_reported_as_routed(self) -> None:
        res = self.d.submit_pwa_dump(text=self.TEXT)
        self.tick(days=desk_d.DUMP_RETENTION_DAYS + 1)
        self.d.prune_old_dumps()
        card = self.card()
        self.assertEqual(card["body"], desk_d.EXPIRED_PROMPT_TEXT)
        for decision, note in (("option", "B: Product"), ("steer", "send it to ops please")):
            with self.assertRaisesRegex(ValueError, "nothing can be routed; Dismiss the card"):
                self.d.decide_item(card["code"], decision, note, expected_revision=1)
        self.assertEqual((self.card()["code"], self.inbound()), (card["code"], [("needs_clarify", "clarify")]), "nothing changed")
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM items WHERE kind = 'dump'").fetchone()[0], 0)
        out = self.d.decide_item(card["code"], "option", f"{desk_d.CLARIFY_DISMISS_KEY}: {desk_d.CLARIFY_DISMISS_LABEL}", expected_revision=1)
        self.assertEqual((out["reply"], "routed" in out), ("Dismissed", False))
        self.assertEqual(self.inbound(), [("held", "clarify_dismissed")])
        self.assertEqual(res["rowid"], self.rows_of(card["code"])[0])

    def test_a_message_the_router_only_partly_places_is_asked_about_whole(self) -> None:
        other = self.ask("Open decision")
        self.routes = [{"action": "route", "owner": "product", "text": "ship the banner"},
                       {"action": "reply", "code": other}]
        text = "ship the banner and yes to the open one"
        res = self.d.submit_pwa_dump(text=text)
        self.assertEqual((res["status"], res["routes"]), ("needs_clarify", []))
        self.assertEqual([c["code"] for c in res["confirm_required"]], [other], "a guessed reply is never applied")
        self.assertEqual(sorted(i["code"] for i in self.d.open_items()), sorted([other, res["clarify_code"]]))
        self.assertIn(text, next(i["body"] for i in self.d.open_items() if i["code"] == res["clarify_code"]))
        self.assertEqual(self.d.backfill_clarify_cards(), [])


class OwedViewTests(OwedFixture):
    def seed(self):
        open_q = self.ask("Copy the billing test key?")
        owed_q = self.ask("Ship the reader?")
        self.tap(owed_q)
        dump = self.d.submit_pwa_dump(text="ops: tidy the lane branches")["routes"][0]["code"]
        self.d.ack_item(owner="ops", code=dump, status_text="Pruning the merged ones first.")
        closed = self.ask("Rotate the deploy key?")
        self.tap(closed)
        self.d.ack_item(owner="ops", code=closed, proof="Rotated; CI green on run 8841")
        prod = self.d.create_item(owner="product", kind="question", subject="Product thing", body="Ready.", options=AB)["code"]
        self.tap(prod)
        self.tick(hours=3)
        return open_q, owed_q, dump, closed, prod

    def test_load_owed_lists_each_bucket_with_ages(self) -> None:
        open_q, owed_q, dump, closed, prod = self.seed()
        doc = deck_views.load_owed(self.d.conn, now_dt=self.now, owner="ops")
        self.assertEqual([r["code"] for r in doc["on_operator"]], [open_q])
        self.assertEqual([(r["code"], r["kind"]) for r in doc["owed"]], [(owed_q, "decision"), (dump, "dump")])
        self.assertEqual(doc["owed"][0]["operator_said"], "A: Ship")
        self.assertEqual(doc["owed"][1]["last_update"], "Pruning the merged ones first.")
        self.assertTrue(all(isinstance(r["age_seconds"], int) and r["age_seconds"] >= 3 * 3600 for r in doc["on_operator"] + doc["owed"]))
        self.assertEqual([(r["code"], r["how"], r["proof"]) for r in doc["closed_24h"]],
                         [(closed, "proof", "Rotated; CI green on run 8841")])
        self.assertEqual({r["code"] for r in deck_views.load_owed(self.d.conn, now_dt=self.now)["owed"]}, {owed_q, dump, prod})

    def test_load_owed_never_writes(self) -> None:
        self.seed()
        before = self.d.conn.total_changes
        ro = desk_d.connect_db(self.db_path, read_only=True)
        try:
            deck_views.load_owed(ro, now_dt=self.now)
        finally:
            ro.close()
        self.assertEqual(self.d.conn.total_changes, before)

    def _cli(self, argv, user=None, snap_base=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch("steer_cli._stamp_provider"):
            rc = steer_cli.main(argv, override_user=user or steer_cli.OPERATOR_USERNAME,
                                snapshot_base_dir=snap_base or (self.root / "snaps"))
        return rc, out.getvalue(), err.getvalue()

    def test_notice_cli_preflight_protects_local_and_workspace_obligations(self) -> None:
        _, owed, dump, _, prod = self.seed()
        flagged = self.ask("Needs correction")
        self.d.flag_fix_resend(flagged, "too long")
        self.d.drain_deliveries()
        argv = ["notice", "--subject", "Progress", "--body", "Checking the release."]
        snap = self.root / "snaps"
        (snap / "product").mkdir(parents=True)
        inbox_sync.export_business_card_snapshots(self.d, snap)
        with mock.patch("steer_cli.send_via_local_desk") as local, mock.patch("steer_cli.send_via_business_gate") as gate:
            for code in (owed, dump, flagged, prod):
                user = "product-agent" if code == prod else None
                opts = [] if user else ["--db", str(self.db_path), "--owner", "ops"]
                for flag in ("--dry-run", "--send"):
                    with self.subTest(code=code, flag=flag):
                        rc, _, err = self._cli(argv + opts + ["--parent", code, "--closes", code, flag], user=user)
                        self.assertEqual(rc, 1)
                        self.assertIn("a notice never closes an owed item", err)
                        self.assertIn("--until", err)
                        self.assertIn(f"steer done {code} --proof", err)
                        self.assertIn(code, self.waiting())
                        self.assertIsNone(self.meta(f"dismissed_waiting:{code}"))
                        self.assertIsNone(self.meta(f"waiting_closed_by:{code}"))
            local.assert_not_called()
            gate.assert_not_called()

    def test_incomplete_workspace_ledger_allows_only_confirmed_open_folds(self) -> None:
        snap_dir = self.root / "snaps" / "product"
        snap_dir.mkdir(parents=True)
        snap = {"business": "product", "owed": {"complete": False, "truncated": ["owed"], "owed": []},
                "cards": [{"code": "PS1", "owner": "product", "kind": "notice", "status": "open"}]}
        (snap_dir / steer_cli.SNAPSHOT_FILENAME).write_text(json.dumps(snap), encoding="utf-8")
        argv = ["notice", "--subject", "Release news", "--body", "The release is live.", "--dry-run", "--closes"]
        rc, _, err = self._cli(argv + ["PS1"], user="product-agent")
        self.assertEqual(rc, 0, err)
        rc, _, err = self._cli(argv + ["PS1,PS2"], user="product-agent")
        self.assertEqual(rc, 1)
        self.assertIn("cannot verify PS2 is open", err)

    def test_notice_cli_still_folds_an_open_unread_notice(self) -> None:
        old = self.d.create_item(owner="ops", kind="notice", subject="Earlier", body="Earlier.")["code"]
        with mock.patch("steer_cli.push_new_local_card", return_value={}):
            rc, out, err = self._cli(["notice", "--subject", "Release news", "--body", "The release is live.",
                                      "--owner", "ops", "--closes", old, "--db", str(self.db_path), "--send", "--json"])
        self.assertEqual(rc, 0, err)
        result = json.loads(out)["delivery"]["result"]
        self.assertEqual(result["folded"], [old])
        self.assertEqual(desk_d.resolve_item_row(self.d.conn, old)["folded_into"], result["code"])
        self.assertIsNone(self.meta(f"waiting_closed_by:{old}"))

    def test_cli_owed_json_and_human(self) -> None:
        open_q, owed_q, dump, closed, prod = self.seed()
        rc, out, err = self._cli(["owed", "--workspace", "ops", "--db", str(self.db_path), "--json"])
        self.assertEqual(rc, 0, err)
        doc = json.loads(out)
        self.assertEqual((doc["ok"], doc["source"], doc["owner"]), (True, "desk.db", "ops"))
        self.assertEqual([r["code"] for r in doc["owed"]], [owed_q, dump])
        rc, out, err = self._cli(["owed", "--db", str(self.db_path)])
        self.assertEqual(rc, 0, err)
        for needle in (open_q, owed_q, dump, prod, "Waiting on", "by agents (3), oldest first",
                       "last update: Pruning the merged ones first.", "no update yet", "Closed in the last 24h: 1 (1 with proof)"):
            self.assertIn(needle, out)
        self.assertNotIn(closed + " ", out.split("Closed in the last 24h")[0].split("by agents")[1])
        rc, _out, err = self._cli(["owed", "--workspace", "nowhere", "--db", str(self.db_path)])
        self.assertEqual(rc, 1)
        self.assertIn("unknown workspace", err)
        for blank in ("--workspace", "--owner"):
            rc, out, err = self._cli(["owed", blank, "", "--db", str(self.db_path)])
            self.assertEqual((rc, out), (1, ""), "a blank selector is refused, never read as every workspace")
            self.assertIn("is empty", err)
        with self.assertRaises(SystemExit) as two:
            self._cli(["owed", "--workspace", "ops", "--owner", "product", "--db", str(self.db_path)])
        self.assertEqual(two.exception.code, 2, "the workspace is named once")

    def test_cli_done_proof_uses_the_desk_path_check(self) -> None:
        open_q, owed_q, *_ = self.seed()
        for bad in ("Notes in /tmp/x", "See ./local", "Kept at ~someone/x"):
            rc, _out, err = self._cli(["done", owed_q, "--proof", bad, "--owner", "ops", "--db", str(self.db_path)])
            self.assertEqual(rc, 1, bad)
            self.assertIn("must not contain local filesystem paths", err)
        proof = "Live and verified: /api/state 200."
        rc, out, err = self._cli(["done", owed_q, "--proof", proof, "--owner", "ops", "--db", str(self.db_path)])
        self.assertEqual((rc, out.strip()), (0, f"OK {owed_q} closed with proof"), err)
        rc, out, err = self._cli(["owed", "--workspace", "ops", "--db", str(self.db_path), "--json"])
        self.assertEqual(rc, 0, err)
        row = [c for c in json.loads(out)["closed_24h"] if c["code"] == owed_q]
        self.assertEqual([(c["how"], c["proof"]) for c in row], [("proof", proof)])

    def test_cli_done_proof_closes_through_the_local_desk(self) -> None:
        open_q, owed_q, *_ = self.seed()
        rc, out, err = self._cli(["done", owed_q, "--proof", "Merged and live; checked on the phone", "--owner", "ops", "--db", str(self.db_path)])
        self.assertEqual((rc, out.strip()), (0, f"OK {owed_q} closed with proof"), err)
        self.assertNotIn(owed_q, self.waiting())
        rc, _out, err = self._cli(["done", open_q, "--proof", "Shipped", "--owner", "ops", "--db", str(self.db_path)])
        self.assertEqual(rc, 1)
        self.assertIn("nothing to close", err)
        for argv, msg in ((["done", owed_q, "--proof", "  "], "needs the evidence"),
                          (["done", owed_q, "--proof", "x", "--note", "y"], "not both")):
            rc, _out, err = self._cli(argv + ["--db", str(self.db_path)])
            self.assertEqual(rc, 1, argv)
            self.assertIn(msg, err)
        # Remote `steer done --proof` closes Action cards remotely, and still refuses non-Action owed items.
        ctx = ({"url": "https://steer.example"}, "tok", "file")
        with mock.patch("steer_cli._resolve_remote_context", return_value=ctx), \
             mock.patch("steer_cli.remote_get_json",
                        return_value={"code": owed_q, "owner": "ops", "kind": "question", "status": "answered", "revision_count": 1}):
            rc, _out, err = self._cli(["done", owed_q, "--proof", "x", "--remote"])
            self.assertEqual(rc, 1)
            self.assertIn("no remote path", err)

    def test_workspace_account_closes_through_the_gate_and_reads_its_snapshot(self) -> None:
        *_, prod = self.seed()
        snap_base = self.root / "snaps"
        (snap_base / "product").mkdir(parents=True)
        inbox_sync.export_business_card_snapshots(self.d, snap_base)
        rc, out, err = self._cli(["owed", "--json"], user="product-agent", snap_base=snap_base)
        self.assertEqual(rc, 0, err)
        doc = json.loads(out)
        self.assertEqual((doc["source"], doc["owner"], [r["code"] for r in doc["owed"]]), ("snapshot", "product", [prod]))
        self.assertNotIn("operator_said", doc["owed"][0], "the snapshot never carries the operator's reply text")
        self.assertNotIn("ops", out)
        rc, _out, err = self._cli(["owed", "--workspace", "ops"], user="product-agent", snap_base=snap_base)
        self.assertEqual(rc, 1)
        self.assertIn("cross-workspace", err)

        sent = []

        def gate(argv, **_kw):
            sent.append(json.loads(Path(argv[argv.index("--file") + 1]).read_text(encoding="utf-8")))
            return mock.Mock(returncode=0, stdout="queued", stderr="")

        out_buf, err_buf = io.StringIO(), io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf), mock.patch("steer_cli._stamp_provider"):
            rc = steer_cli.main(["done", prod, "--proof", "Live behind the flag; dashboard shows 0 errors"],
                                override_user="product-agent", snapshot_base_dir=snap_base, runner=gate, gate_cmd="gate")
        self.assertEqual((rc, out_buf.getvalue().strip()),
                         (0, f"OK queued (gate): {prod} is closed once the desk accepts it; check `steer owed`"), err_buf.getvalue())
        self.assertEqual(sent, [{"action": "ack", "code": prod, "status": "", "done": True,
                                 "proof": "Live behind the flag; dashboard shows 0 errors"}])
        rc, _out, err = self._cli(["done", prod], user="product-agent", snap_base=snap_base)
        self.assertEqual(rc, 1)
        self.assertIn("workspace users cannot mark cards done", err)

    def test_legacy_snapshot_without_completeness_is_not_proof_of_settlement(self) -> None:
        # A snapshot whose owed section carries no completeness or export time reads as complete=false, truncated=[],
        # as_of=null. The catch-up rule counts absence only on complete: true with an as_of after the close, so an
        # item missing from this empty list must stay "settlement unconfirmed".
        *_, prod = self.seed()
        snap_dir = self.root / "snaps" / "product"
        snap_dir.mkdir(parents=True)
        legacy = {"business": "product", "cards": [], "owed": {"on_operator": [], "owed": [], "closed_24h": []}}
        (snap_dir / steer_cli.SNAPSHOT_FILENAME).write_text(json.dumps(legacy), encoding="utf-8")
        rc, out, err = self._cli(["owed", "--json"], user="product-agent")
        self.assertEqual(rc, 0, err)
        doc = json.loads(out)
        self.assertEqual((doc["complete"], doc["truncated"], doc["as_of"], doc["owed"], doc["closed_24h"]),
                         (False, [], None, [], []))
        self.assertEqual(self.waiting(owner="product"), [prod], "the desk still owes the item the snapshot omits")
        res = self.d.request_workspace_catchup("product", waiting_codes=[prod])
        prompt = self.d.conn.execute(
            "SELECT d.prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id WHERE i.code = ?", (res["code"],)
        ).fetchone()["prompt_text"]
        self.assertIn("complete: true and its as_of", prompt)
        self.assertIn("(complete false, as_of missing or older), put \"settlement unconfirmed\"", prompt)

    def test_gate_close_reports_queued_until_the_desk_confirms(self) -> None:
        # Security round on 23aed45: the cross-account path answered `"decision": "closed"` as soon as the drop was
        # written, before the desk had decided whether anything was owed.
        *_, prod = self.seed()
        gate = mock.Mock(return_value=mock.Mock(returncode=0, stdout="queued", stderr=""))
        out_buf = io.StringIO()
        with redirect_stdout(out_buf), mock.patch("steer_cli._stamp_provider"):
            rc = steer_cli.main(["done", prod, "--proof", "Live behind the flag", "--json"], override_user="product-agent",
                                snapshot_base_dir=self.root / "snaps", runner=gate, gate_cmd="gate")
        res = json.loads(out_buf.getvalue())
        self.assertEqual((rc, res["decision"], res["code"]), (0, "queued", prod))
        self.assertNotIn("closed", json.dumps(res))
        self.assertEqual(self.waiting(owner="product"), [prod], "nothing is closed until the desk takes the drop")
        local = json.loads(self._cli(["done", prod, "--proof", "Live behind the flag", "--owner", "product",
                                      "--db", str(self.db_path), "--json"])[1])
        self.assertEqual(local["decision"], "closed", "the desk's own answer is the confirmation")

    def test_refused_done_prints_a_reply_command_that_sends_and_keeps_the_card_closed(self) -> None:
        # The command the refusal prints is run through the CLI as printed (only the placeholder filled in and the
        # desk's own --owner/--db added): it must reach the desk, not stop at a NOT SENT draft.
        act = self.d.create_item(owner="ops", target_agent="ops-orchestrator", kind="action", subject="Clear the dialog",
                                 body="Clear it.", action_meta={"steps": ["Clear"]})["code"]
        self.tick()
        self.d.decide_item(act, "done", "Done")
        self.d.drain_deliveries()
        desk = ["--owner", "ops", "--db", str(self.db_path)]
        rc, out, err = self._cli(["done", act, "--proof", "Signed in", *desk])
        self.assertEqual((rc, out), (1, ""))
        printed = err.split("to reply without reopening it in Working: ", 1)[1].strip()
        argv = shlex.split(printed.replace("<reply>", "Thanks, it is back at work."))
        self.assertEqual(argv[:2], ["steer", "ack"])
        rc, out, err = self._cli([*argv[1:], *desk, "--json"])
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertNotIn("not_sent", res)
        self.assertIn("delivery", res)
        ack = json.loads(self.meta(f"waiting_ack:{act}"))
        self.assertEqual((ack["status"], ack["done"]), ("Thanks, it is back at work.", True))
        self.assertEqual(self.waiting(), [], "the printed reply leaves the card out of Working")

    def test_plain_done_binds_a_supplied_owner(self) -> None:
        # Security round on 23aed45: `steer done <CODE> --owner X` without --proof ignored the selector.
        act = self.d.create_item(owner="ops", target_agent="ops-orchestrator", kind="action", subject="Rotate key",
                                 body="Rotate.", action_meta={"steps": ["Rotate"]})["code"]
        rc, out, err = self._cli(["done", act, "--owner", "product", "--db", str(self.db_path)])
        self.assertEqual((rc, out), (1, ""))
        self.assertIn(f"card {act} is not in workspace 'product'", err)
        self.assertEqual([i["code"] for i in self.d.open_items()], [act], "the card of another workspace is untouched")
        rc, _out, err = self._cli(["done", act, "--owner", "nowhere", "--db", str(self.db_path)])
        self.assertEqual(rc, 1)
        self.assertIn("unknown owner", err)
        rc, out, err = self._cli(["done", act, "--owner", "ops", "--db", str(self.db_path)])
        self.assertEqual((rc, out.strip()), (0, f"OK {act} marked done"), err)

    def test_remote_done_binds_a_supplied_owner(self) -> None:
        card = {"code": "OS7", "owner": "ops", "kind": "action", "status": "open", "revision_count": 1}
        ctx = ({"url": "https://steer.example"}, "tok", "file")
        with mock.patch("steer_cli._resolve_remote_context", return_value=ctx), \
             mock.patch("steer_cli.remote_get_json", return_value=card) as get, \
             mock.patch("steer_cli.remote_post_json", return_value={"status": "done"}) as post:
            rc, _out, err = self._cli(["done", "OS7", "--owner", "product", "--remote"])
            self.assertEqual(rc, 1)
            self.assertIn("card OS7 is not in workspace 'product'", err)
            post.assert_not_called()
            rc, _out, err = self._cli(["done", "OS7", "--owner", "ops", "--remote"])
            self.assertEqual(rc, 0, err)
            self.assertEqual(get.call_args.args[1], "/api/item/OS7?owner=ops")
            post.assert_called_once()

    def test_cli_reads_a_ledger_whose_name_holds_a_hash_or_question_mark(self) -> None:
        # Security round on 23aed45: `--db a#b.db` was pasted into a SQLite URI and opened (and created) `a`.
        _open_q, owed_q, dump, _closed, prod = self.seed()
        self.d.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for name in ("ledger#scratch.db", "ledger?mode=rwc.db"):
            with self.subTest(name=name):
                box = self.root / f"box{len(name)}"
                box.mkdir()
                odd = box / name
                odd.write_bytes(self.db_path.read_bytes())
                rc, out, err = self._cli(["owed", "--db", str(odd), "--json"])
                self.assertEqual(rc, 0, err)
                self.assertEqual({r["code"] for r in json.loads(out)["owed"]}, {owed_q, dump, prod})
                self.assertLessEqual({p.name for p in box.iterdir()}, {name, f"{name}-wal", f"{name}-shm"},
                                     "only that file (and its own WAL sidecars); no other database was created")

    def test_a_cut_list_keeps_the_oldest_obligations_and_says_it_was_cut(self) -> None:
        # Security round on 23aed45: the newest 300 were selected and then sorted oldest first, and the snapshot cut
        # to 150 without a word, so an audit of "the whole list" could lose exactly the oldest obligations.
        codes = []
        for n in range(5):
            codes.append(self.d.create_item(owner="product", kind="question", subject=f"Owed {n}", body="Ready.", options=AB)["code"])
            self.tap(codes[-1])
            self.tick(minutes=10)
        whole = deck_views.load_owed(self.d.conn, now_dt=self.now, owner="product")
        self.assertEqual(([r["code"] for r in whole["owed"]], whole["complete"], whole["truncated"]), (codes, True, []))
        with mock.patch.object(deck_views, "OWED_MAX_ROWS", 3):
            cut = deck_views.load_owed(self.d.conn, now_dt=self.now, owner="product")
            self.assertEqual([r["code"] for r in cut["owed"]], codes[:3], "the oldest stay; the newest are what a cap drops")
            self.assertEqual((cut["complete"], cut["truncated"]), (False, ["owed"]))
            rc, out, err = self._cli(["owed", "--workspace", "product", "--db", str(self.db_path)])
            self.assertEqual(rc, 0, err)
            self.assertIn("INCOMPLETE: more rows exist than one list holds (cut: owed", out)
        rc, out, _err = self._cli(["owed", "--workspace", "product", "--db", str(self.db_path)])
        self.assertNotIn("INCOMPLETE", out)
        snap_base = self.root / "snaps"
        (snap_base / "product").mkdir(parents=True)
        with mock.patch.object(inbox_sync, "SNAPSHOT_OWED_MAX", 2):
            inbox_sync.export_business_card_snapshots(self.d, snap_base)
        rc, out, err = self._cli(["owed", "--json"], user="product-agent", snap_base=snap_base)
        self.assertEqual(rc, 0, err)
        doc = json.loads(out)
        self.assertEqual(([r["code"] for r in doc["owed"]], doc["complete"], doc["truncated"]), (codes[:2], False, ["owed"]))
        inbox_sync.export_business_card_snapshots(self.d, snap_base)
        doc = json.loads(self._cli(["owed", "--json"], user="product-agent", snap_base=snap_base)[1])
        self.assertEqual((len(doc["owed"]), doc["complete"], doc["truncated"]), (5, True, []))

    def test_closed_24h_is_one_list_with_one_cap(self) -> None:
        # Security round on 78d12e4: proof closes and card closes were capped separately, so max_rows=1 returned
        # two rows and still said complete.
        proved = self.ask("Closed with proof")
        self.tap(proved)
        self.d.ack_item(owner="ops", code=proved, proof="Shipped in 1a2b3c4")
        self.tick(minutes=5)
        carded = self.ask("Closed by a card")
        self.tap(carded)
        self.tick(minutes=5)
        closer = self.d.create_item(owner="ops", kind="action", subject="Check release", body="Check the release.", closes_codes=[carded])["code"]
        self.tick(minutes=5)
        late = self.ask("Closed with proof later")
        self.tap(late)
        self.d.ack_item(owner="ops", code=late, proof="Shipped in 5d6e7f8")
        newest_first = [(late, "proof"), (carded, "card"), (proved, "proof")]

        def read(cap):
            doc = deck_views.load_owed(self.d.conn, now_dt=self.now, owner="ops", max_rows=cap)
            return [(c["code"], c["how"]) for c in doc["closed_24h"]], doc["complete"], doc["truncated"]

        self.assertEqual(read(3), (newest_first, True, []), "merged in time order, not one kind after the other")
        self.assertEqual(read(2), (newest_first[:2], False, ["closed_24h"]))
        self.assertEqual(read(1), (newest_first[:1], False, ["closed_24h"]))
        self.assertEqual(read(1), read(1), "the same cut every time")
        self.assertEqual(self.meta(f"waiting_closed_by:{carded}"), closer)

    def test_snapshot_without_owed_section_says_so(self) -> None:
        snap_base = self.root / "snaps"
        (snap_base / "product").mkdir(parents=True)
        (snap_base / "product" / "steer-cards.json").write_text(
            json.dumps({"schema": "steer-cards.v1", "business": "product", "cards": []}), encoding="utf-8")
        rc, _out, err = self._cli(["owed"], user="product-agent", snap_base=snap_base)
        self.assertEqual(rc, 1)
        self.assertIn("does not publish an owed list yet", err)


class ReplyHintAndSkillTests(unittest.TestCase):
    def test_reply_hint_teaches_the_close(self) -> None:
        hint = desk_d.format_steer_reply_hint("HS12")
        self.assertIn('steer done HS12 --proof "<what shipped, where to check>"', hint)
        self.assertIn("--closes HS12", hint)

    def test_promise_check_reads_the_owed_list(self) -> None:
        text = (ROOT / "skills" / "promise-check" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("steer owed --workspace", text)
        self.assertNotIn("mode=ro", text, "the nightly check reads `steer owed`, it no longer queries desk.db by hand")
        self.assertIn("Check `complete` first", text, "a cut list is reported as a partial audit, never as a clean one")
        self.assertIn("`truncated`", text)


class FocusFromOwedTests(OwedFixture):
    """Live > Teams: Queued and Shipped today come from the owed list, so they cannot go stale."""

    TEAMS = {"ops": {}, "product": {}}

    def derive(self):
        return system_status.derive_owed_focus(self.db_path, now=self.now.timestamp())

    def project(self, manual, owed):
        return system_status.project_live_focus([], manual, self.TEAMS, now=self.now.timestamp(), owed=owed)

    def hand_set(self, **kw):
        return {"headline": "Release week", "queued": [], "shipped": [], "updated_at": desk_d.iso_utc(self.now), **kw}

    def test_queued_is_the_open_owed_items_oldest_first_then_hand_set_entries(self) -> None:
        first = self.ask("Rotate the deploy key?")
        self.tap(first)
        self.tick(hours=2)
        dump = self.d.submit_pwa_dump(text="ops: tidy the lane branches")["routes"][0]["code"]
        prod = self.d.create_item(owner="product", kind="question", subject="Product thing", body="Ready.", options=AB)["code"]
        self.tap(prod)
        self.tick(minutes=30)
        owed = self.derive()
        self.assertEqual([(q["code"], q["age"]) for q in owed["ops"]["queued"]], [(first, "2h"), (dump, "30m")])
        self.assertEqual(owed["ops"]["queued"][0]["title"], "Rotate the deploy key?")
        manual = {"ops": self.hand_set(queued=[{"title": "Write the changelog"}, {"title": "rotate the deploy key?"}])}
        focus = self.project(manual, owed)
        self.assertEqual([q.get("code") or q["title"] for q in focus["ops"]["queued"]], [first, dump, "Write the changelog"],
                         "owed items first, hand-set entries after, a hand-set copy of an owed item shown once")
        self.assertEqual((focus["product"]["headline"], [q["code"] for q in focus["product"]["queued"]]), ("Owed work", [prod]),
                         "a workspace that set no focus still shows what it owes")

        self.d.ack_item(owner="ops", code=first, proof="Rotated; CI green on the next run")
        self.tick(minutes=5)
        owed = self.derive()
        self.assertEqual([q["code"] for q in owed["ops"]["queued"]], [dump], "a closed item leaves Queued by itself")
        self.assertEqual(owed["ops"]["shipped"], [{"title": "Rotate the deploy key?", "code": first, "age": "5m ago"}])

    def test_shipped_today_is_only_what_closed_today_with_proof(self) -> None:
        self.now = T0 - dt.timedelta(hours=6)  # the evening before, operator time
        self.set_owed_since(self.now - dt.timedelta(days=1))
        old = self.ask("Shipped last night")
        self.tap(old)
        self.d.ack_item(owner="ops", code=old, proof="Live since last night")
        self.now = T0
        with_proof = self.ask("Shipped with proof")
        self.tap(with_proof)
        self.d.ack_item(owner="ops", code=with_proof, proof="Merged and live; checked on the phone")
        no_proof = self.ask("Closed without proof")
        self.tap(no_proof)
        self.d.ack_item(owner="ops", code=no_proof, status_text="Finished.", done=True)
        still_owed = self.ask("Still owed")
        self.tap(still_owed)
        self.tick(minutes=10)
        owed = self.derive()
        self.assertEqual([s["code"] for s in owed["ops"]["shipped"]], [with_proof])
        self.assertEqual([q["code"] for q in owed["ops"]["queued"]], [still_owed])

    def test_shipped_count_always_matches_the_rows_shown(self) -> None:
        code = self.ask("Shipped with proof")
        self.tap(code)
        self.d.ack_item(owner="ops", code=code, proof="Merged and live")
        manual = {"ops": self.hand_set(shipped=[{"title": "One"}, {"title": "Two"}, {"title": "Three"}])}
        focus = self.project(manual, self.derive())
        self.assertEqual([s["code"] for s in focus["ops"]["shipped"]], [code],
                         "a hand-written shipped list never stands in for closed-with-proof rows")
        many = {"ops": {"queued": [{"title": f"Owed {n}", "code": f"OS{n}"} for n in range(1, 31)],
                        "shipped": [{"title": f"Done {n}", "code": f"OS{n + 40}", "age": "1m ago"} for n in range(1, 16)]}}
        capped = self.project(manual, many)["ops"]
        self.assertEqual((len(capped["queued"]), len(capped["shipped"])),
                         (focus_state.FOCUS_QUEUED_MAX, focus_state.FOCUS_SHIPPED_MAX), "one capped list feeds count and rows")

    def test_a_readable_ledger_with_no_rows_for_a_workspace_clears_its_hand_set_shipped(self) -> None:
        # Security round on 23aed45: only workspaces with ledger rows were visited, so a workspace that closed
        # nothing today kept its hand-written Shipped list.
        code = self.ask("Ops thing")
        self.tap(code)
        owed = self.derive()
        self.assertNotIn("product", owed)
        manual = {"ops": self.hand_set(), "product": self.hand_set(
            queued=[{"title": "Write the changelog"}], shipped=[{"title": "Hand-written win"}, {"title": "Another"}])}
        focus = self.project(manual, owed)
        self.assertEqual(focus["product"]["shipped"], [], "an authoritative empty is still the answer")
        self.assertEqual(focus["product"]["queued"], [{"title": "Write the changelog"}], "hand-set Queued entries stay")
        self.d.dismiss_waiting_item(code)
        empty = self.derive()
        self.assertEqual(empty, {}, "a readable desk that owes nothing anywhere")
        self.assertEqual([self.project(manual, empty)[w]["shipped"] for w in ("ops", "product")], [[], []])
        self.assertNotIn("personal", self.project(manual, empty), "no entry is invented for a workspace with nothing")

    def test_ledger_path_with_a_hash_or_question_mark_opens_that_file_read_only(self) -> None:
        # Security round on 23aed45: the path was pasted into a SQLite URI, so `a#b.db` opened (and created) `a`.
        code = self.ask("Rotate the deploy key?")
        self.tap(code)
        self.d.close()
        for name in ("ledger#scratch.db", "ledger?mode=rwc.db"):
            with self.subTest(name=name):
                box = self.root / f"box{len(name)}"
                box.mkdir()
                odd = box / name
                odd.write_bytes(self.db_path.read_bytes())
                owed = system_status.derive_owed_focus(odd, now=self.now.timestamp())
                self.assertEqual([q["code"] for q in owed["ops"]["queued"]], [code])
                self.assertLessEqual({p.name for p in box.iterdir()}, {name, f"{name}-wal", f"{name}-shm"},
                                     "only that file (and its own WAL sidecars); no other database was created")

    def test_unreadable_desk_keeps_the_hand_set_lists(self) -> None:
        self.assertIsNone(system_status.derive_owed_focus(None, now=self.now.timestamp()))
        self.assertIsNone(system_status.derive_owed_focus(self.root / "missing.db", now=self.now.timestamp()))
        manual = {"ops": self.hand_set(queued=[{"title": "Write the changelog"}], shipped=[{"title": "One"}])}
        focus = self.project(manual, None)
        self.assertEqual((focus["ops"]["queued"], focus["ops"]["shipped"]), ([{"title": "Write the changelog"}], [{"title": "One"}]))
        self.assertNotIn("product", focus)

    def test_collect_snapshot_serves_the_derived_lists(self) -> None:
        code = self.ask("Rotate the deploy key?")
        self.tap(code)
        focus_file = self.root / focus_state.FOCUS_FILENAME
        focus_file.write_text(json.dumps({"owners": {"ops": {
            "headline": "Release week", "shipped": [{"title": "Hand-written win"}], "updated_at": desk_d.iso_utc(self.now)}}}),
            encoding="utf-8")
        focus_file.chmod(0o600)
        with mock.patch.object(system_status, "_WORKSPACES_BY_ID", self.TEAMS), \
             mock.patch.object(system_status.time, "time", return_value=self.now.timestamp() + 60):
            snap = system_status.collect_snapshot(db_path=self.db_path, force=True, probe_agents=False)
        ops = snap["focus"]["ops"]
        self.assertEqual(([q["code"] for q in ops["queued"]], ops["shipped"]), ([code], []))


class HandSetFocusAgeTests(unittest.TestCase):
    """Hand-set headline, summary and stall reason carry their age, dim after 2 h and lose the stall line after 4 h."""

    NOW = 1_800_000_000

    def aged(self, seconds, **kw):
        stamp = dt.datetime.fromtimestamp(self.NOW - seconds, dt.timezone.utc).isoformat().replace("+00:00", "Z")
        entry = {"headline": "Release week", "summary": "Publishing waits on the key", "stall_reason": "Waiting on the signing key",
                 "queued": [], "shipped": [], "updated_at": stamp, **kw}
        return system_status.project_live_focus([], {"ops": entry}, {"ops": {}}, now=self.NOW)["ops"]

    def test_fresh_text_shows_its_age_and_keeps_the_stall_line(self) -> None:
        ops = self.aged(10 * 60)
        self.assertEqual(ops["set_age_seconds"], 600)
        self.assertNotIn("stale", ops)
        self.assertEqual(ops["stall_reason"], "Waiting on the signing key")

    def test_dims_after_seven_days_never_by_the_hour(self) -> None:
        for seconds in (2 * 3600, 6 * 86400, system_status.FOCUS_DIM_AFTER_SECONDS - 1):
            self.assertNotIn("stale", self.aged(seconds), "nothing greys out two hours (or six days) after it was written")
        self.assertEqual(system_status.FOCUS_DIM_AFTER_SECONDS, 7 * 86400)
        self.assertEqual(system_status.FOCUS_HIDE_AFTER_SECONDS, 14 * 86400)
        self.assertIs(self.aged(system_status.FOCUS_DIM_AFTER_SECONDS)["stale"], True)
        ops = self.aged(system_status.FOCUS_STALL_DROP_AFTER_SECONDS - 1)
        self.assertEqual(ops["stall_reason"], "Waiting on the signing key", "the stall line survives until 4 h")

    def test_stall_line_drops_after_four_hours_unless_re_set(self) -> None:
        ops = self.aged(5 * 3600)
        self.assertNotIn("stall_reason", ops, "nothing claims 'waiting on X' five hours after it was written")
        self.assertNotIn("stale", ops)
        self.assertEqual((ops["stall_expired"], ops["headline"], ops["summary"]),
                         (True, "Release week", "Publishing waits on the key"))
        now_dt = dt.datetime.fromtimestamp(self.NOW, dt.timezone.utc)
        with mock.patch.object(focus_state, "_update_focus", side_effect=lambda _dir, owner, entry, **_kw: {"owners": {owner: entry}}):
            saved = focus_state.save_focus_entry(Path("."), "ops", {"headline": "Release week", "stall_reason": "Waiting on the signing key"},
                                                 allowed_owners=["ops"], now=now_dt - dt.timedelta(minutes=3))
        manual = focus_state.parse_focus_payload(saved, allowed_owners=["ops"])
        reset = system_status.project_live_focus([], manual, {"ops": {}}, now=self.NOW)["ops"]
        self.assertEqual((reset["stall_reason"], reset["set_age_seconds"]), ("Waiting on the signing key", 180))
        self.assertNotIn("stale", reset)

    def test_text_with_no_readable_stamp_is_treated_as_old(self) -> None:
        for kw in ({"updated_at": ""}, {"updated_at": "soon"}, {"updated_at": "2099-01-01T00:00:00Z"}):
            ops = self.aged(0, **kw)
            self.assertNotIn("stall_reason", ops, kw)
            self.assertNotIn("set_age_seconds", ops, kw)
            self.assertIs(ops["stale"], True, kw)

    def test_live_only_focus_has_no_hand_set_age(self) -> None:
        fleet = [{"owner": "ops", "state": "working", "display_label": "Docs", "app": "codex"}]
        ops = system_status.project_live_focus(fleet, {}, {"ops": {}}, now=self.NOW)["ops"]
        self.assertNotIn("stale", ops)
        self.assertNotIn("set_age_seconds", ops)


if __name__ == "__main__":
    unittest.main()
