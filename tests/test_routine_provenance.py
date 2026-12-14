#!/usr/bin/env python3
"""Tests for quiet Playbook provenance (`routine_id` / `routine_ref`) across DB, CLI, sync, views, and demo mode."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import deck_pwa
import deck_views
import demo_mode
import desk_d
import inbox_sync
import steer_cli
import steer_config


class RoutineProvenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="steer-routine-prov-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "desk.db"
        self.now = [dt.datetime(2026, 12, 8, 18, 0, tzinfo=dt.timezone.utc)]
        self.clock = lambda: self.now[0]

    def test_idempotent_db_migration_adds_routine_id_without_affecting_existing_rows(self) -> None:
        # Seed a legacy DB missing `items.routine_id`
        d = desk_d.DeskDaemon(db_path=self.db_path, now_fn=self.clock)
        old_item = d.create_item(
            owner="ops",
            subject="Legacy card before migration",
            body="Existing card without routine_id.",
            kind="question",
            options=[{"key": "A", "label": "Approve"}],
        )
        d.conn.execute("ALTER TABLE items DROP COLUMN routine_id")
        d.conn.commit()
        cols_before = {r[1] for r in d.conn.execute("PRAGMA table_info(items)").fetchall()}
        self.assertNotIn("routine_id", cols_before)
        d.close()

        # Re-opening DeskDaemon twice must add routine_id idempotently
        for _ in range(2):
            d2 = desk_d.DeskDaemon(db_path=self.db_path, now_fn=self.clock)
            cols_after = {r[1] for r in d2.conn.execute("PRAGMA table_info(items)").fetchall()}
            self.assertIn("routine_id", cols_after)
            row = dict(d2.conn.execute("SELECT * FROM items WHERE code = ?", (old_item["code"],)).fetchone())
            ser = deck_views.serialize_item(row)
            self.assertNotIn("routine_id", ser)
            self.assertNotIn("routine_ref", ser)
            d2.close()

    def test_create_item_validates_routine_id_strictly_and_clears_on_non_routine_notice_refresh(self) -> None:
        d = desk_d.DeskDaemon(db_path=self.db_path, now_fn=self.clock)
        try:
            ok_item = d.create_item(
                owner="ops",
                subject="Nightly check summary",
                body="All services healthy with zero drift.",
                kind="notice",
                topic_key="ops:nightly-check",
                routine_id="nightly-review_v1.2",
            )
            row = dict(d.conn.execute("SELECT * FROM items WHERE code = ?", (ok_item["code"],)).fetchone())
            self.assertEqual(row["routine_id"], "nightly-review_v1.2")

            # Identical re-post preserves routine_id
            d.create_item(
                owner="ops",
                subject="Nightly check summary",
                body="All services healthy with zero drift.",
                kind="notice",
                topic_key="ops:nightly-check",
            )
            row_same = dict(d.conn.execute("SELECT * FROM items WHERE code = ?", (ok_item["code"],)).fetchone())
            self.assertEqual(row_same["routine_id"], "nightly-review_v1.2")

            # Non-routine notice refresh with new content must NOT inherit stale routine_id
            d.create_item(
                owner="ops",
                subject="Manual follow-up note",
                body="Updated manually outside the playbook.",
                kind="notice",
                topic_key="ops:nightly-check",
            )
            row_updated = dict(d.conn.execute("SELECT * FROM items WHERE code = ?", (ok_item["code"],)).fetchone())
            self.assertEqual(row_updated["routine_id"], "")

            # Malformed / injection / oversized / uppercase / non-str slugs fail closed
            for bad in (
                "../etc/passwd",
                "bad slug",
                "<script>alert(1)</script>",
                "UPPERCASE",
                "-leading-dash",
                "a" * 65,
                "ops:colon-not-allowed",
                12345,
            ):
                with self.assertRaises(ValueError, msg=f"expected rejection for {bad!r}"):
                    d.create_item(
                        owner="ops",
                        subject="Should fail",
                        body="Invalid routine slug.",
                        kind="notice",
                        routine_id=bad,  # type: ignore[arg-type]
                    )
        finally:
            d.close()

    def test_cli_routine_flag_and_env_var_autopopulation(self) -> None:
        parser = steer_cli.build_parser()
        # 1. Explicit --routine across ask / notice / action
        for mode, extra in (
            ("ask", ["--body", "Pick A or B.", "--context", "## Summary\n- Ready to ship", "--opt", "A:Ship", "--opt", "B:Hold"]),
            ("notice", ["--body", "Done with nightly pass."]),
            ("action", ["--unblocks", "Unblocks deploy", "--step", "Run check"]),
        ):
            args = parser.parse_args([
                mode,
                "--subject", f"Playbook {mode}",
                *extra,
                "--routine", "release-notes",
                "--owner", "ops",
                "--db", str(self.db_path),
                "--send",
            ])
            kind_arg = "question" if mode == "ask" else mode
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("STEER_ROUTINE_ID", None)
                out = steer_cli.handle_ask_or_notice(args, kind=kind_arg, caller_user="operator", caller_biz=None)
            self.assertEqual(out["card"]["routine_id"], "release-notes")
            self.assertTrue(out["delivery"]["sent"])

        # 2. Invalid explicit --routine fails closed before sending
        bad_args = parser.parse_args([
            "notice",
            "--subject", "Bad routine",
            "--body", "Should fail preflight.",
            "--routine", "../escape",
            "--owner", "ops",
            "--dry-run",
        ])
        with self.assertRaises(steer_cli.SteerError) as ctx:
            steer_cli.handle_ask_or_notice(bad_args, kind="notice", caller_user="operator", caller_biz=None)
        self.assertIn("invalid-routine-id", str(ctx.exception))

        # 3. STEER_ROUTINE_ID auto-populates when --routine is omitted and valid
        env_args = parser.parse_args([
            "notice",
            "--subject", "Env auto routine",
            "--body", "Spawned by scheduled routine.",
            "--owner", "ops",
            "--dry-run",
        ])
        with mock.patch.dict(os.environ, {"STEER_ROUTINE_ID": "nightly-review"}, clear=False):
            out_env = steer_cli.handle_ask_or_notice(env_args, kind="notice", caller_user="operator", caller_biz=None)
        self.assertEqual(out_env["card"]["routine_id"], "nightly-review")

        # 4. Malformed STEER_ROUTINE_ID env var is ignored cleanly (never leaks invalid slug)
        with mock.patch.dict(os.environ, {"STEER_ROUTINE_ID": "../bad/slug"}, clear=False):
            out_bad_env = steer_cli.handle_ask_or_notice(env_args, kind="notice", caller_user="operator", caller_biz=None)
        self.assertNotIn("routine_id", out_bad_env["card"])

        # 5. Explicit --routine overrides STEER_ROUTINE_ID
        ov_args = parser.parse_args([
            "notice",
            "--subject", "Override routine",
            "--body", "Explicit flag wins.",
            "--routine", "custom-check",
            "--owner", "ops",
            "--dry-run",
        ])
        with mock.patch.dict(os.environ, {"STEER_ROUTINE_ID": "nightly-review"}, clear=False):
            out_ov = steer_cli.handle_ask_or_notice(ov_args, kind="notice", caller_user="operator", caller_biz=None)
        self.assertEqual(out_ov["card"]["routine_id"], "custom-check")

    def test_inbox_sync_ingests_valid_routine_id_and_bounces_invalid(self) -> None:
        inbox = self.root / "inbox"
        inbox.mkdir(mode=0o700)
        biz = next(k for k in desk_d.OWNERS if k != "ops")

        def _drop(stem: str, card_obj: dict) -> None:
            d_dir = inbox / f"{stem}.d"
            d_dir.mkdir(mode=0o700)
            raw_bytes = json.dumps(card_obj).encode("utf-8")
            payload = d_dir / "card.json"
            payload.write_bytes(raw_bytes)
            (inbox / f"{stem}.json").write_text(json.dumps({
                "id": stem,
                "business": biz,
                "from": f"{biz}-orchestrator",
                "text": "desk-card",
                "file": {
                    "path": str(payload),
                    "size": len(raw_bytes),
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                },
            }), encoding="utf-8")

        _drop(f"{biz}-901", {
            "kind": "notice",
            "subject": "Routine drop",
            "body": "Valid routine drop.",
            "routine_id": "release-notes",
        })
        _drop(f"{biz}-902", {
            "kind": "notice",
            "subject": "Bad routine drop",
            "body": "Invalid routine slug should bounce.",
            "routine_id": "<script>x</script>",
        })

        transport = mock.Mock()
        d = desk_d.DeskDaemon(db_path=self.db_path, now_fn=self.clock, transport=transport)
        try:
            rejected: list[dict[str, str]] = []
            created = inbox_sync.ingest_business_card_drops(d, inbox, rejected_out=rejected)
            self.assertEqual(len(created), 1)
            row = dict(d.conn.execute("SELECT * FROM items WHERE code = ?", (created[0]["code"],)).fetchone())
            self.assertEqual(row["routine_id"], "release-notes")
            self.assertEqual(len(rejected), 1)
            self.assertIn("invalid-routine-id", rejected[0]["reason"])
            transport.deliver.assert_called_once()
            self.assertEqual(transport.deliver.call_args.args[:2], (biz, f"{biz}-orchestrator"))
        finally:
            d.close()

    def test_state_and_recent_expose_same_owner_routine_ref_and_fail_closed_on_corrupt_db(self) -> None:
        cfg = steer_config.load_steer_config(use_starter_only=True)
        app = deck_pwa.DeckApp(
            db_path=self.db_path,
            token="test-token-routine-prov",
            config=cfg,
            dry_run_deliveries=True,
            now_fn=self.clock,
        )
        self.addCleanup(app.close)
        d = desk_d.DeskDaemon(db_path=self.db_path, now_fn=self.clock)
        try:
            open_pb = d.create_item(
                owner="ops",
                subject="Open playbook card",
                body="Needs approval.",
                kind="question",
                options=[{"key": "A", "label": "Approve"}],
                routine_id="release-notes",
            )
            open_norm = d.create_item(
                owner="ops",
                subject="Normal card",
                body="No routine attached.",
                kind="notice",
            )
            closed_pb = d.create_item(
                owner="product",
                subject="Resolved playbook card",
                body="Already handled.",
                kind="notice",
                routine_id="nightly-review",
            )
            d.conn.execute(
                "UPDATE items SET status = 'answered', reply_text = 'ack', resolved_at = ? WHERE code = ?",
                (desk_d.iso_utc(self.now[0]), closed_pb["code"]),
            )
            d.conn.commit()
            # Corrupt/injected raw value written directly to DB must fail closed on read
            bad_db = d.create_item(
                owner="ops",
                subject="Tampered DB row",
                body="Direct DB write with invalid slug.",
                kind="notice",
            )
            d.conn.execute("UPDATE items SET routine_id = '../evil' WHERE code = ?", (bad_db["code"],))
            d.conn.commit()
        finally:
            d.close()

        with mock.patch.object(deck_pwa.system_status, "get_cached_pulse", return_value=[]):
            state = app.get_state()
        by_code = {it["code"]: it for it in state["items"]}
        self.assertEqual(by_code[open_pb["code"]]["routine_id"], "release-notes")
        self.assertEqual(by_code[open_pb["code"]]["routine_ref"], {"owner": "ops", "id": "release-notes"})
        self.assertNotIn("routine_id", by_code[open_norm["code"]])
        self.assertNotIn("routine_ref", by_code[open_norm["code"]])
        self.assertNotIn("routine_id", by_code[bad_db["code"]])
        self.assertNotIn("routine_ref", by_code[bad_db["code"]])

        # State recent[] and /api/recent both expose validated same-owner routine_ref
        recent_state = {r["code"]: r for r in state["recent"]}
        self.assertEqual(recent_state[closed_pb["code"]]["routine_id"], "nightly-review")
        self.assertEqual(recent_state[closed_pb["code"]]["routine_ref"], {"owner": "product", "id": "nightly-review"})

        recent_api = app.get_recent_activity(offset=0, limit=25)
        recent_by_code = {r["code"]: r for r in recent_api["items"]}
        self.assertEqual(recent_by_code[closed_pb["code"]]["routine_id"], "nightly-review")
        self.assertEqual(recent_by_code[closed_pb["code"]]["routine_ref"], {"owner": "product", "id": "nightly-review"})

    def test_demo_mode_seeds_inspectable_routine_card_alongside_normal_cards(self) -> None:
        demo_mode.seed_demo_workspace(self.db_path, self.root / "assets", self.root / "bd" / "deck.json")
        cfg = steer_config.load_steer_config(use_starter_only=True)
        app = deck_pwa.DeckApp(db_path=self.db_path, demo_mode=True, config=cfg, now_fn=self.clock)
        self.addCleanup(app.close)
        with mock.patch.object(deck_pwa.system_status, "get_cached_pulse", return_value=[]):
            state = app.get_state()
        sys_snap = demo_mode.build_demo_system_status(cfg, self.clock)
        live_routines = {(r["owner"], r["id"]) for r in sys_snap["routines"]}

        pb_cards = [it for it in state["items"] if it.get("routine_ref")]
        normal_cards = [it for it in state["items"] if not it.get("routine_ref")]
        self.assertGreaterEqual(len(pb_cards), 1)
        self.assertGreaterEqual(len(normal_cards), 1)
        for card in pb_cards:
            ref = card["routine_ref"]
            self.assertEqual(ref["owner"], card["owner"])
            self.assertIn((ref["owner"], ref["id"]), live_routines)


if __name__ == "__main__":
    unittest.main()
