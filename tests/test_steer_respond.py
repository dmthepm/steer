#!/usr/bin/env python3
"""steer respond: the operator's Steer reply inside one open card, local or --remote, never a new card."""

from __future__ import annotations

import io
import json
import os
import re
import socket
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import desk_d
import steer_cli
import steer_config

TOKEN = "tok_respond_test_123456789abcdef"
# Longer than the 320-character card-front target: a reply is not a card front.
LONG = ("Use the March invoice for the refund, not the February one; that one was already credited back. "
        "Keep the receipt search going in the background, and send me the totals once the bank export lands. ") * 3


class RespondTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "desk.db"
        self.snap_base = self.root / "snaps"
        self.snap_base.mkdir()
        d = desk_d.DeskDaemon(self.db_path)
        try:
            self.cards = {
                "action": d.create_item(owner="product", target_agent="product-orchestrator", kind="action",
                                        subject="Rotate the staging key", body="Rotate the key.",
                                        action_meta={"unblocks": "Smoke tests", "steps": ["Rotate", "Verify"]})["code"],
                "question": d.create_item(owner="product", target_agent="product-orchestrator", kind="question",
                                          subject="Ship the export today?", body="Pick one.",
                                          options=[{"key": "A", "label": "Ship"}, {"key": "B", "label": "Hold"}])["code"],
                "notice": d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice",
                                        subject="Backups finished", body="Nightly backups finished.")["code"],
                "alert": d.upsert_alert_item(owner="product", alert_key="sentry:web-1", subject="Checkout errors",
                                             body="Spike in errors.",
                                             alert_meta={"alert_key": "sentry:web-1", "severity": "urgent",
                                                         "short_id": "WEB-1"})["code"],
            }
        finally:
            d.close()

    # -- harness ---------------------------------------------------------------------------------------------
    def _cli(self, argv, *, user=None, herdr_home=None, stdin_text=None):
        out, err = io.StringIO(), io.StringIO()
        saved = sys.stdin
        if stdin_text is not None:
            sys.stdin = io.StringIO(stdin_text)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                try:
                    rc = steer_cli.main(argv, override_user=user or steer_cli.OPERATOR_USERNAME,
                                        snapshot_base_dir=self.snap_base, herdr_app_home=herdr_home)
                except SystemExit as exc:
                    rc = int(exc.code) if isinstance(exc.code, int) else 2
        finally:
            sys.stdin = saved
        return rc, out.getvalue(), err.getvalue()

    def _server(self):
        app = deck_pwa.DeckApp(db_path=self.db_path, token=TOKEN, dry_run_deliveries=True, demo_mode=False,
                               config=steer_config.load_steer_config(use_starter_only=True))
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = ThreadingHTTPServer(("127.0.0.1", port), deck_pwa.make_handler(app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        tok = self.root / "respond.token"
        tok.write_text(TOKEN + "\n", encoding="utf-8")
        os.chmod(tok, 0o600)
        home = self.root / "herdr-home"
        home.mkdir(mode=0o700, exist_ok=True)
        decide = mock.patch.object(app, "decide", wraps=app.decide)
        self.decide = decide.start()
        self.addCleanup(decide.stop)
        return app, ["--url", f"http://127.0.0.1:{port}", "--token-file", str(tok)], home

    def _rows(self):
        d = desk_d.DeskDaemon(self.db_path)
        try:
            items = {r["code"]: dict(r) for r in d.conn.execute(
                "SELECT code, kind, status, reply_text, revision_count FROM items").fetchall()}
            deliveries = d.conn.execute("SELECT prompt_text FROM deliveries").fetchall()
        finally:
            d.close()
        return items, [r["prompt_text"] for r in deliveries]

    def assert_untouched(self, before):
        self.assertEqual(self._rows(), before)

    # -- remote ----------------------------------------------------------------------------------------------
    def test_remote_respond_answers_every_open_kind_in_place_with_a_steer_reply(self) -> None:
        _, remote, home = self._server()
        before, _ = self._rows()
        for kind, code in self.cards.items():
            rev = before[code]["revision_count"]
            rc, out, err = self._cli(["respond", code, LONG, *remote, "--json"], user="remote-laptop", herdr_home=home)
            self.assertEqual((rc, err), (0, ""), f"{kind}: {out}")   # no card-front warning for a long reply
            res = json.loads(out)
            self.assertEqual((res["decision"], res["source"], res["kind"], res["expected_revision"]),
                             ("steer", "remote", before[code]["kind"], rev))
            self.assertEqual(res["status"], "answered")
            self.assertTrue(res["decision_id"])
            call = self.decide.call_args
            self.assertEqual(call.args[:3], (code, "steer", LONG.strip()))
            self.assertEqual(call.kwargs["expected_revision"], rev)
            self.assertNotIn(TOKEN, out + err)
        self.assertEqual(self.decide.call_count, 4)
        after, prompts = self._rows()
        self.assertEqual(sorted(after), sorted(before))   # no card was opened
        for code in self.cards.values():
            self.assertEqual((after[code]["status"], after[code]["reply_text"]), ("answered", f"steer: {LONG.strip()}"))
        self.assertEqual(len(prompts), 4)

    def test_remote_respond_refuses_a_closed_or_folded_card_without_posting(self) -> None:
        _, remote, home = self._server()
        code = self.cards["action"]
        self.assertEqual(self._cli(["respond", code, "First answer.", *remote], user="remote-laptop",
                                   herdr_home=home)[0], 0)
        d = desk_d.DeskDaemon(self.db_path)
        try:
            spare = d.create_item(owner="product", target_agent="product-orchestrator", kind="question",
                                  subject="Old export question", body="Superseded.")["code"]
            d.fold_items(owner="product", fold_codes=[spare], into_code=self.cards["question"], reason="Superseded")
        finally:
            d.close()
        before = self._rows()
        for target, why in ((code, "status=answered"), (spare, f"folded into {self.cards['question']}")):
            rc, out, err = self._cli(["respond", target, "Second answer.", *remote], user="remote-laptop", herdr_home=home)
            self.assertNotEqual(rc, 0)
            self.assertIn(f"refusing to respond on {target}: it is not open ({why})", err)
            self.assertIn("no card was opened", err)
        self.assertEqual(self.decide.call_count, 1)
        self.assert_untouched(before)

    def test_a_folded_card_is_refused_even_if_it_still_reads_open(self) -> None:
        with self.assertRaisesRegex(steer_cli.SteerError, r"not open \(folded into PS9\)"):
            steer_cli._guard_open_for_respond({"status": "open", "folded_into": "PS9"}, "PS8")
        steer_cli._guard_open_for_respond({"status": "open", "folded_into": None}, "PS8")

    def test_remote_respond_binds_owner_and_sends_the_card_revision(self) -> None:
        app, remote, home = self._server()
        code = self.cards["action"]
        before = self._rows()
        for flag in ("--owner", "--business"):   # the server scopes the lookup: another workspace's code is not found
            rc, _, err = self._cli(["respond", code, "Go.", *remote, flag, "ops"], user="remote-laptop", herdr_home=home)
            self.assertNotEqual(rc, 0)
            self.assertIn("not found", err)
        self.assertEqual(self.decide.call_count, 0)
        self.assert_untouched(before)
        # A card revised after it was read is refused by the server's revision check: nothing lands.
        real_get = app.get_item
        with mock.patch.object(app, "get_item", side_effect=lambda c, owner=None: {**real_get(c, owner), "revision_count": 7}):
            rc, _, err = self._cli(["respond", code, "Go.", *remote, "--owner", "product"], user="remote-laptop",
                                   herdr_home=home)
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.decide.call_args.kwargs["expected_revision"], 7)
        self.assert_untouched(before)
        rc, out, err = self._cli(["respond", code, "Go.", *remote, "--owner", "product"], user="remote-laptop",
                                 herdr_home=home)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out.strip(), f"OK answered {code} with a Steer reply (answered)")

    def test_remote_dry_run_checks_the_card_and_sends_nothing(self) -> None:
        _, remote, home = self._server()
        code = self.cards["question"]
        before = self._rows()
        rc, out, err = self._cli(["respond", code, "Hold until Monday.", *remote, "--dry-run"], user="remote-laptop",
                                 herdr_home=home)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out.strip(), f"NOT SENT (dry run): would answer {code} (question, open) with a Steer reply of 18 chars")
        self.assertEqual(self.decide.call_count, 0)
        self.assert_untouched(before)

    # -- local -----------------------------------------------------------------------------------------------
    def test_local_respond_answers_in_place_and_dry_run_writes_nothing(self) -> None:
        code = self.cards["notice"]
        db = ["--db", str(self.db_path)]
        before = self._rows()
        rc, out, err = self._cli(["respond", code, LONG, *db, "--dry-run", "--json"])
        self.assertEqual((rc, err), (0, ""))
        self.assertTrue(json.loads(out)["dry_run"])
        self.assert_untouched(before)
        rc, out, err = self._cli(["respond", code, LONG, *db, "--json"])
        self.assertEqual((rc, err), (0, ""))
        res = json.loads(out)
        self.assertEqual((res["source"], res["decision"], res["status"], res["owner"]), ("desk.db", "steer", "answered", "ops"))
        after, prompts = self._rows()
        self.assertEqual(sorted(after), sorted(before[0]))
        self.assertEqual(after[code]["reply_text"], f"steer: {LONG.strip()}")
        self.assertEqual(len(prompts), 1)
        rc, _, err = self._cli(["respond", code, "Again.", *db])
        self.assertNotEqual(rc, 0)
        self.assertIn("it is not open (status=answered)", err)

    def test_local_respond_sends_the_revision_it_read(self) -> None:
        code = self.cards["question"]
        before = self._rows()
        real = desk_d.resolve_item_row
        def stale(conn, c, *a, **k):   # only the CLI's read is stale; desk_d's own lookups (by_id=...) stay real
            return real(conn, c, *a, **k) if k else {**dict(real(conn, c, *a)), "revision_count": 5}

        with mock.patch("desk_d.resolve_item_row", side_effect=stale):
            rc, _, err = self._cli(["respond", code, "Go.", "--db", str(self.db_path)])
        self.assertNotEqual(rc, 0)
        self.assertIn(f"{code} changed while the reply was checked; nothing was sent", err)
        self.assert_untouched(before)

    def test_local_respond_refuses_a_card_in_another_workspace(self) -> None:
        code = self.cards["action"]
        before = self._rows()
        for flag in ("--owner", "--business"):
            rc, _, err = self._cli(["respond", code, "Go.", "--db", str(self.db_path), flag, "ops"])
            self.assertNotEqual(rc, 0)
            self.assertIn(f"card {code} is not in workspace 'ops'; nothing was sent", err)
        rc, _, err = self._cli(["respond", code, "Go.", "--db", str(self.db_path), "--owner", "nope"])
        self.assertIn("unknown owner", err)
        self.assert_untouched(before)
        rc, _, err = self._cli(["respond", code, "Go.", "--db", str(self.db_path), "--owner", "product"])
        self.assertEqual((rc, err), (0, ""))

    def test_local_respond_needs_the_operator_account_and_no_token_file(self) -> None:
        code = self.cards["action"]
        before = self._rows()
        tok = self.root / "t.token"
        tok.write_text(TOKEN, encoding="utf-8")
        os.chmod(tok, 0o600)
        rc, _, err = self._cli(["respond", code, "Go.", "--db", str(self.db_path), "--token-file", str(tok)])
        self.assertNotEqual(rc, 0)
        self.assertIn("--token-file requires --remote or --url", err)
        rc, _, err = self._cli(["respond", code, "Go.", "--db", str(self.db_path)], user="remote-laptop")
        self.assertNotEqual(rc, 0)
        self.assertIn("unsupported caller identity", err)
        args = steer_cli.build_parser().parse_args(["respond", code, "Go.", "--db", str(self.db_path)])
        with self.assertRaisesRegex(steer_cli.SteerError, "requires the operator account"):   # the handler checks too
            steer_cli.handle_respond(args, caller_user="remote-laptop", caller_biz=None)
        self.assert_untouched(before)

    def test_workspace_accounts_cannot_respond_locally_or_remotely(self) -> None:
        _, remote, home = self._server()
        before = self._rows()
        for extra in ([], remote):
            rc, _, err = self._cli(["respond", self.cards["action"], "Go.", *extra], user="product-agent", herdr_home=home)
            self.assertNotEqual(rc, 0)
            self.assertIn("workspace users cannot respond as the operator; use steer ack or steer ask/notice", err)
        self.assertEqual(self.decide.call_count, 0)
        self.assert_untouched(before)

    # -- text ------------------------------------------------------------------------------------------------
    def test_file_and_stdin_carry_multi_line_replies(self) -> None:
        db = ["--db", str(self.db_path)]
        path = self.root / "reply.md"
        path.write_text("Go with B.\r\nKeep the old export for a week.\n", encoding="utf-8")
        rc, out, err = self._cli(["respond", self.cards["question"], "--file", str(path), *db, "--json"])
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(json.loads(out)["text"], "Go with B.\nKeep the old export for a week.")
        rc, out, err = self._cli(["respond", self.cards["action"], "--file", "-", *db, "--json"],
                                 stdin_text="Rotated.\n\tSmoke tests next.\n")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(json.loads(out)["text"], "Rotated.\n\tSmoke tests next.")
        items, _ = self._rows()
        self.assertEqual(items[self.cards["action"]]["reply_text"], "steer: Rotated.\n\tSmoke tests next.")

    def test_file_refuses_symlinks_and_text_together_and_nothing_at_all(self) -> None:
        db = ["--db", str(self.db_path)]
        code = self.cards["question"]
        real = self.root / "real.md"
        real.write_text("Go.", encoding="utf-8")
        link = self.root / "link.md"
        link.symlink_to(real)
        before = self._rows()
        for argv, msg in (
            (["--file", str(link)], "symlinks are refused"),
            (["Go.", "--file", str(real)], "pass the reply as text or with --file, not both"),
            ([], "reply text must be non-empty"),
            (["   \n "], "reply text must be non-empty"),
        ):
            rc, _, err = self._cli(["respond", code, *argv, *db])
            self.assertNotEqual(rc, 0, argv)
            self.assertIn(msg, err, argv)
        self.assert_untouched(before)

    def test_reply_text_is_screened_before_anything_is_read_or_sent(self) -> None:
        _, remote, home = self._server()
        code = self.cards["question"]
        before = self._rows()
        local = ["--db", str(self.db_path)]
        for text, msg in (
            ("Refund bash.74 to the card", "dollar amount the shell ate"),
            ("Pay the .58 balance", "dollar amount the shell ate"),
            ("The login is password=hunter2xyz", "reply contains credential-like material; nothing was sent"),
            ("Go\x07 now", "control characters"),
            ("Go\rnow", "control characters"),
            ("x" * (steer_cli.RESPOND_MAX_CHARS + 1), "exceeds 32000 chars"),
        ):
            for extra, user in ((local, None), (remote, "remote-laptop")):
                rc, _, err = self._cli(["respond", code, text, *extra], user=user, herdr_home=home)
                self.assertNotEqual(rc, 0, text)
                self.assertIn(msg, err, text)
                self.assertNotIn("hunter2", err)
        self.assertEqual(self.decide.call_count, 0)
        self.assert_untouched(before)
        rc, _, err = self._cli(["respond", code, "x" * steer_cli.RESPOND_MAX_CHARS, "--db", str(self.db_path)])
        self.assertEqual((rc, err), (0, ""))

    def test_respond_cap_matches_the_reply_dock(self) -> None:
        js = (ROOT / "static" / "js" / "ui_helpers.js").read_text(encoding="utf-8")
        self.assertEqual(int(re.search(r"const OPERATOR_TEXT_MAX = (\d+);", js).group(1)), steer_cli.RESPOND_MAX_CHARS)

    # -- discoverability -------------------------------------------------------------------------------------
    def test_steer_reply_remote_points_to_steer_respond(self) -> None:
        rc, _, err = self._cli(["reply", self.cards["action"], "Waiting on review.", "--remote"])
        self.assertNotEqual(rc, 0)
        self.assertIn("steer respond <CODE> '<text>' --remote", err)

    def test_schema_lists_respond_with_its_flags(self) -> None:
        rc, out, _ = self._cli(["schema", "respond", "--json"])
        self.assertEqual(rc, 0)
        doc = json.loads(out)
        self.assertEqual([p["name"] for p in doc["positionals"]], ["code", "text"])
        flags = {o["flags"][0] for o in doc["options"]}
        self.assertLessEqual({"--file", "--owner", "--business", "--remote", "--url", "--token-file", "--db",
                              "--dry-run", "--json"}, flags)
        self.assertNotIn("--decision", flags)


if __name__ == "__main__":
    unittest.main()
