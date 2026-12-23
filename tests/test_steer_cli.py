#!/usr/bin/env python3
"""Public CLI tests for steer_cli.py (local actions/show, remote HTTPS custody, and auth.js parity)."""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import desk_d
import steer_cli
import steer_config
import steer_validate


class SteerCliPublicTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "desk.db"
        self.snap_base = self.root / "snaps"
        self.snap_base.mkdir(mode=0o755)

    def _run_cli(self, argv, *, user=None, herdr_app_home=None, runner=None):
        out_buf, err_buf = io.StringIO(), io.StringIO()
        kwargs = {
            "override_user": user or steer_cli.OPERATOR_USERNAME,
            "snapshot_base_dir": self.snap_base,
            "herdr_app_home": herdr_app_home,
        }
        if runner is not None:
            kwargs["runner"] = runner
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            try:
                rc = steer_cli.main(argv, **kwargs)
            except SystemExit as exc:
                rc = int(exc.code) if isinstance(exc.code, int) else 2
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_send_prints_actual_code_and_revision_outcome(self):
        args = ["notice", "--subject", "Checks passed", "--body", "The checks passed.",
                "--topic", "checks:daily", "--db", str(self.db_path), "--send"]
        with mock.patch("steer_cli.push_new_local_card", return_value={}), mock.patch("steer_cli._stamp_provider"):
            rc, out, err = self._run_cli(args)
            self.assertEqual(rc, 0, err)
            code = out.split()[2]
            self.assertEqual(out.strip(), f"OK sent {code} (new)")
            rc, out, err = self._run_cli(args)
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.strip(), f"OK sent {code} (revised, no push)")
            decision = ["ask", "--subject", "Proceed with checks?", "--body", "May I run the checks?",
                        "--context", "## Plan\n- Run: Current checks", "--topic", "checks:daily",
                        "--db", str(self.db_path), "--send"]
            rc, out, err = self._run_cli(decision)
            self.assertEqual(rc, 0, err)
            self.assertIn(f"(supersedes {code})", out)
        with mock.patch("steer_cli.send_via_business_gate", return_value={"transport": "prompt-platform", "sent": True}):
            rc, out, err = self._run_cli(["notice", "--subject", "Checks passed", "--body", "The checks passed.", "--send"], user="product-agent")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.strip(), "OK queued (gate)")

    def test_show_thought_reply_and_scrubbed_delivery_and_owner_scope(self):
        import inbox_sync
        d = desk_d.DeskDaemon(self.db_path)
        self.addCleanup(d.close)
        thought = d.submit_pwa_dump(text="product: Review the next steps", owner="product")
        code = thought["undo_codes"][0]
        d.conn.execute("UPDATE items SET reply_text = 'Please continue' WHERE code = ?", (code,))
        d.conn.execute("UPDATE deliveries SET last_error = ? WHERE item_id = (SELECT id FROM items WHERE code = ?)",
                       ("Bearer secret-value prompt body private text", code))
        d.conn.commit()
        rc, out, err = self._run_cli(["show", code, "--db", str(self.db_path)])
        self.assertEqual(rc, 0, err)
        for expected in (code, "Reply: Please continue", "Reply at:", "Delivery: queued", "details withheld"):
            self.assertIn(expected, out)
        self.assertNotIn("secret-value", out)
        self.assertNotIn("prompt body", out)
        (self.snap_base / "product").mkdir()
        (self.snap_base / "personal").mkdir()
        # A tools leg owned by another workspace must not expose the source card's code or reply.
        d.conn.execute("INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at) "
                       "SELECT id, 'personal', 'personal-orchestrator', 'private text', 'queued', created_at FROM items WHERE code = ?",
                       (code,))
        d.conn.commit()
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        # Delivery is still queued -> cross-UID snapshot must NOT leak unsent reply_text!
        rc, out, err = self._run_cli(["show", code, "--json"], user="product-agent")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(json.loads(out)["card"]["reply_text"])
        self.assertIsNone(json.loads(out)["card"]["reply_at"])
        rc, out, err = self._run_cli(["show", code, "--db", str(self.db_path)], user="personal-agent")
        self.assertEqual(rc, 1)
        self.assertNotIn("Please continue", out + err)
        rc, out, err = self._run_cli(["deliveries", "--owner", "product", "--db", str(self.db_path)], user="personal-agent")
        self.assertEqual(rc, 1)
        rc, out, err = self._run_cli(["deliveries", "--json", "--db", str(self.db_path)], user="personal-agent")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["deliveries"], [])
        rc, out, err = self._run_cli(["deliveries", "--stuck", "--json"], user="product-agent")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["deliveries"][0]["code"], code)
        # Even if personal's cross-owner leg is marked delivered, product's queued leg still gates reply_text.
        now_iso = desk_d.iso_utc(d.now_fn())
        d.conn.execute("UPDATE deliveries SET status = 'delivered', delivered_at = ? WHERE owner = 'personal'", (now_iso,))
        d.conn.commit()
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        rc, out, err = self._run_cli(["show", code, "--json"], user="product-agent")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(json.loads(out)["card"]["reply_text"])
        # An unbound (decision_id IS NULL) delivered leg (e.g., status nudge) must NOT expose reply_text.
        d.conn.execute("UPDATE items SET status = 'delivered', resolved_at = ? WHERE code = ?", (now_iso, code))
        d.conn.execute("UPDATE deliveries SET status = 'delivered', delivered_at = ? WHERE owner = 'product'", (now_iso,))
        d.conn.commit()
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        rc, out, err = self._run_cli(["show", code, "--json"], user="product-agent")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(json.loads(out)["card"]["reply_text"])
        self.assertIsNone(json.loads(out)["card"]["reply_at"])
        # Once bound to an exact non-null decision_id and confirmed delivered, product's snapshot exposes reply_text & reply_at.
        d.conn.execute("UPDATE items SET decision_id = 'dec00001' WHERE code = ?", (code,))
        d.conn.execute("UPDATE deliveries SET decision_id = 'dec00001' WHERE owner = 'product'", ())
        d.conn.commit()
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        rc, out, err = self._run_cli(["show", code, "--json"], user="product-agent")
        self.assertEqual(rc, 0, err)
        card_out = json.loads(out)["card"]
        self.assertEqual(card_out["reply_text"], "Please continue")
        self.assertEqual(card_out["reply_at"], now_iso)

    def test_snapshot_reply_gated_across_queued_undo_held_stale_decision_and_byte_budget(self):
        import inbox_sync
        import steer_validate
        self.assertIs(inbox_sync.MAX_SNAPSHOT_BYTES, steer_validate.MAX_SNAPSHOT_BYTES)
        self.assertIs(steer_cli.MAX_SNAPSHOT_BYTES, steer_validate.MAX_SNAPSHOT_BYTES)
        (self.snap_base / "product").mkdir(exist_ok=True)
        d = desk_d.DeskDaemon(self.db_path)
        self.addCleanup(d.close)
        card = d.create_item(
            owner="product",
            kind="question",
            subject="Ship feature?",
            body="Pick an option.",
            options=[{"key": "A", "label": "Ship"}, {"key": "B", "label": "Hold"}],
        )
        code = card["code"]
        item_id = d.conn.execute("SELECT id FROM items WHERE code = ?", (code,)).fetchone()["id"]

        # 1. Undo-delayed decision (queued with future next_attempt_at): must NOT leak reply_text.
        res1 = d.decide_item(code, "option", note="A: Private draft reply during undo", delay_seconds=20)
        dec1 = res1["decision_id"]
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        snap = steer_cli.read_business_snapshot("product", snapshot_base_dir=self.snap_base)
        c1 = next(c for c in snap["cards"] if c["code"] == code)
        self.assertIsNone(c1["reply_text"])
        self.assertIsNone(c1["reply_at"])

        # Undo reopens cleanly and still never leaks.
        d.undo_decision(code, decision_id=dec1)
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        snap = steer_cli.read_business_snapshot("product", snapshot_base_dir=self.snap_base)
        c_undo = next(c for c in snap["cards"] if c["code"] == code)
        self.assertIsNone(c_undo["reply_text"])
        self.assertEqual(c_undo["status"], "open")

        # 2. Queued & held decisions must NOT leak reply_text.
        res2 = d.decide_item(code, "option", note="A: Queued then held reply", delay_seconds=0)
        dec2 = res2["decision_id"]
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        c_q = next(c for c in steer_cli.read_business_snapshot("product", snapshot_base_dir=self.snap_base)["cards"] if c["code"] == code)
        self.assertIsNone(c_q["reply_text"])
        d.conn.execute("UPDATE deliveries SET status = 'held', last_error = 'busy' WHERE item_id = ? AND decision_id = ?", (item_id, dec2))
        d.conn.commit()
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        c_h = next(c for c in steer_cli.read_business_snapshot("product", snapshot_base_dir=self.snap_base)["cards"] if c["code"] == code)
        self.assertIsNone(c_h["reply_text"])

        # 3. Confirmed same-owner delivery for dec2 exposes reply_text & reply_at.
        now_iso = desk_d.iso_utc(d.now_fn())
        d.conn.execute("UPDATE items SET status = 'delivered', resolved_at = ? WHERE id = ?", (now_iso, item_id))
        d.conn.execute("UPDATE deliveries SET status = 'delivered', delivered_at = ? WHERE item_id = ? AND decision_id = ?", (now_iso, item_id, dec2))
        d.conn.commit()
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        c_ok = next(c for c in steer_cli.read_business_snapshot("product", snapshot_base_dir=self.snap_base)["cards"] if c["code"] == code)
        self.assertEqual(c_ok["reply_text"], "A: Queued then held reply")
        self.assertEqual(c_ok["reply_at"], now_iso)

        # 4. A prior delivered decision (dec2) must NOT leak a newer undelivered decision (dec3) on the same item.
        dec3 = "deadbeef12345678"
        d.conn.execute(
            "UPDATE items SET status = 'delivered', decision_id = ?, reply_text = 'New unsent secret reply' WHERE id = ?",
            (dec3, item_id),
        )
        d.conn.execute(
            "INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at, decision_id) "
            "VALUES (?, 'product', 'product-orchestrator', 'prompt', 'queued', ?, ?)",
            (item_id, now_iso, dec3),
        )
        d.conn.commit()
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        c_new = next(c for c in steer_cli.read_business_snapshot("product", snapshot_base_dir=self.snap_base)["cards"] if c["code"] == code)
        self.assertIsNone(c_new["reply_text"])
        self.assertIsNone(c_new["reply_at"])

        # 5. Byte-budget enforcement: >2 MiB raw snapshot trims strictly within MAX_SNAPSHOT_BYTES and loads in steer_cli.
        open_card = d.create_item(owner="product", kind="notice", subject="Keep open card", body="Stay visible.")
        huge_reply = "R" * 400_000
        for idx in range(7):
            c = d.create_item(owner="product", kind="notice", subject=f"Delivered {idx}", body="Body.")
            cid = d.conn.execute("SELECT id FROM items WHERE code = ?", (c["code"],)).fetchone()["id"]
            dec_big = f"decbig{idx:010d}"
            d.conn.execute(
                "UPDATE items SET status = 'delivered', decision_id = ?, reply_text = ?, resolved_at = ? WHERE id = ?",
                (dec_big, huge_reply, now_iso, cid),
            )
            d.conn.execute(
                "INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at, delivered_at, decision_id) "
                "VALUES (?, 'product', 'product-orchestrator', 'p', 'delivered', ?, ?, ?)",
                (cid, now_iso, now_iso, dec_big),
            )
            d.conn.commit()
        d.conn.commit()
        inbox_sync.export_business_card_snapshots(d, self.snap_base)
        snap_file = self.snap_base / "product" / inbox_sync.SNAPSHOT_FILENAME
        self.assertLessEqual(snap_file.stat().st_size, steer_validate.MAX_SNAPSHOT_BYTES)
        loaded = steer_cli.read_business_snapshot("product", snapshot_base_dir=self.snap_base)
        self.assertIn(open_card["code"], [c["code"] for c in loaded["cards"]])
        # Also verify tight-budget trimming keeps open cards first and fails closed if impossible.
        tight = json.loads(inbox_sync._serialize_business_snapshot(loaded, max_bytes=1600).decode("utf-8"))
        self.assertIn(open_card["code"], [c["code"] for c in tight["cards"]])
        self.assertLess(len(tight["cards"]), len(loaded["cards"]))
        with self.assertRaises(ValueError):
            inbox_sync._serialize_business_snapshot(loaded, max_bytes=16)

    def test_deliveries_stuck_limit_and_failure_summary(self):
        import inbox_sync
        d = desk_d.DeskDaemon(self.db_path)
        self.addCleanup(d.close)
        thought = d.submit_pwa_dump(text="product: Review next steps", owner="product")
        code = thought["undo_codes"][0]
        d.transport = mock.Mock()
        d.transport.accepts_age = False
        d.transport.deliver.return_value = ("error", "Bearer secret-value; PRIVATE PROMPT")
        diagnostics = io.StringIO()
        with redirect_stderr(diagnostics):
            inbox_sync.run_tick(db_path=self.db_path, inbox_dir=None, transport=d.transport,
                                snapshot_base_dir=self.snap_base)
        events = [json.loads(line.removeprefix("steer delivery ")) for line in diagnostics.getvalue().splitlines()]
        self.assertNotIn("secret-value", diagnostics.getvalue())
        self.assertEqual(events, [{"code": code, "owner": "product", "status": "queued",
                                  "reason": "transport error (details withheld)"}])
        rc, out, err = self._run_cli(["deliveries", "--stuck", "--limit", "1", "--db", str(self.db_path), "--json"])
        self.assertEqual(rc, 0, err)
        rows = json.loads(out)["deliveries"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["attempts"], 1)
        self.assertGreaterEqual(rows[0]["age"], 0)
        self.assertNotIn("secret-value", out)
        d.conn.execute("UPDATE deliveries SET status = 'delivered'")
        d.conn.commit()
        rc, out, err = self._run_cli(["deliveries", "--stuck", "--db", str(self.db_path), "--json"])
        self.assertEqual(json.loads(out)["deliveries"], [])
        rc, out, err = self._run_cli(["deliveries", "--limit", "0", "--db", str(self.db_path)])
        self.assertEqual(rc, 1)
        self.assertIn("--limit", err)

    def test_fold_counts_and_clean_daemon_errors(self):
        d = desk_d.DeskDaemon(self.db_path)
        self.addCleanup(d.close)
        first = d.create_item(owner="ops", kind="notice", subject="First", body="First check.")
        into = d.create_item(owner="ops", kind="notice", subject="Latest", body="Latest check.")
        args = ["fold", "--codes", first["code"] + ",O99999", "--into", into["code"], "--db", str(self.db_path), "--send"]
        rc, out, err = self._run_cli(args)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "OK folded 1, skipped 1")
        rc, out, err = self._run_cli(args)
        self.assertEqual(rc, 1)
        self.assertEqual(out.strip(), "OK folded 0, skipped 2")
        args[args.index("--into") + 1] = "O99998"
        rc, out, err = self._run_cli(args)
        self.assertEqual(rc, 1)
        self.assertIn("steer error:", err)
        rc, out, err = self._run_cli(["breakdown", into["code"], "--body", "New details.", "--db", str(self.db_path), "--send"])
        self.assertEqual(rc, 1)
        self.assertIn("steer error:", err)
        self.assertNotIn("Traceback", err)

    def test_help_alias_version_and_option_format(self):
        rc, out, err = self._run_cli(["ask", "--help"])
        self.assertIn("required for decisions", out)
        parsed = steer_cli.build_parser().parse_args(["alert", "--topic", "checks:daily", "--resolve", "--dry-run"])
        self.assertEqual(parsed.key, "checks:daily")
        with self.assertRaisesRegex(steer_cli.SteerError, "KEY:Label\\|detail\\|rec"):
            steer_cli.parse_opt_flag("A=Label")
        rc, out, err = self._run_cli(["version", "--json"])
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(out)["version"])

    def test_fix_resend_only_queues_live_configured_tools(self):
        for role, terminal, expected in (
            ("", {"name": "platform-tools", "state": "live"}, 1),
            ("platform-tools", None, 1),
            ("platform-tools", {"name": "other", "state": "live"}, 1),
            ("platform-tools", {"name": "platform-tools", "state": "dead"}, 1),
            ("platform-tools", {"name": "platform-tools", "state": "live"}, 2),
        ):
            with self.subTest(role=role, terminal=terminal):
                d = desk_d.DeskDaemon(self.root / f"tools-{expected}-{len(list(self.root.iterdir()))}.db")
                try:
                    card = d.create_item(owner="product", kind="notice", subject="Checks passed", body="The checks passed.")
                    with mock.patch.dict(desk_d._RUNTIME_CFG, {"tools_role": role}), mock.patch.object(
                        desk_d.HCTransport, "_lookup_local_term", return_value=(terminal, ("ok", ""))
                    ):
                        d.flag_fix_resend(card["code"])
                    self.assertEqual(d.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], expected)
                finally:
                    d.close()

    def test_wrapper_help_and_local_actions_show(self) -> None:
        wrapper = ROOT / "steer"
        self.assertTrue(os.access(wrapper, os.X_OK))
        proc = subprocess.run([str(wrapper), "--help"], capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for sub in ("ask", "action", "notice", "fold", "ack", "breakdown", "actions", "open", "show", "visual"):
            self.assertIn(sub, proc.stdout)

        d = desk_d.DeskDaemon(self.db_path)
        try:
            a1 = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="action",
                subject="Create tracker token", body="Create internal token.",
                context="## Scopes\n```copy\nIssue: Write\n```",
                action_meta={"unblocks": "MCP triage", "hint": "~60s", "steps": ["Open settings", "Create token"]},
                links=[{"label": "Settings", "url": "https://example.com/settings"}],
            )
            a2 = d.create_item(
                owner="product", target_agent="product-orchestrator", kind="action",
                subject="Verify DNS TTL", body="Check apex TTL.",
                action_meta={"hint": "5m", "steps": ["Check TTL"]},
            )
            d.park_action_item(a2["code"], parked=True)
        finally:
            d.close()

        rc, out, err = self._run_cli(["actions", "--db", str(self.db_path), "--json"])
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual([(a["code"], a["state"]) for a in data["actions"]], [(a1["code"], "open"), (a2["code"], "parked")])

        rc_s, out_s, err_s = self._run_cli(["show", a1["code"], "--db", str(self.db_path)])
        self.assertEqual(rc_s, 0, err_s)
        self.assertIn("Unblocks: MCP triage", out_s)
        self.assertIn("1. Open settings", out_s)
        self.assertIn("Issue: Write", out_s)

    def test_remote_https_custody_redirect_proxy_and_auth_js_parity(self) -> None:
        d = desk_d.DeskDaemon(self.db_path)
        try:
            a1 = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="action",
                subject="Stage Herdr mod", body="Copy mod folder.",
                context="```bash\nherdr-app check ~/.config/herdr-app/mods/steer\n```",
                action_meta={"unblocks": "Live GPUI verification", "hint": "~2m", "steps": ["Copy mod", "Run check"]},
            )
            a2 = d.create_item(
                owner="product", target_agent="product-orchestrator", kind="action",
                subject="Confirm billing tier", body="Check dashboard.",
                action_meta={"steps": ["Open billing"]},
            )
            d.park_action_item(a2["code"], parked=True)
        finally:
            d.close()

        secret_tok = "tok_public_remote_test_987654321"
        app = deck_pwa.DeckApp(
            db_path=self.db_path, token=secret_tok, dry_run_deliveries=True, demo_mode=False,
            config=steer_config.load_steer_config(use_starter_only=True),
        )
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = ThreadingHTTPServer(("127.0.0.1", port), deck_pwa.make_handler(app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base_url = f"http://127.0.0.1:{port}"

        herdr_home = self.root / "herdr-home"
        herdr_home.mkdir(mode=0o700)
        os.chmod(herdr_home, 0o700)
        tok_file = self.root / "valid.token"
        tok_file.write_text(f"{secret_tok}\n", encoding="utf-8")
        os.chmod(tok_file, 0o600)

        def no_keyring(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="none")

        # Remote actions + show work with --token-file and consume server view-model fields
        rc, out, err = self._run_cli(
            ["actions", "--url", base_url, "--token-file", str(tok_file), "--json"],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertEqual(rc, 0, err + out)
        actions = json.loads(out)["actions"]
        self.assertEqual([(a["code"], a["state"]) for a in actions], [(a1["code"], "open"), (a2["code"], "parked")])
        self.assertTrue(actions[0]["has_commands"])
        self.assertEqual(actions[0]["step_count"], 2)

        # Cleartext non-loopback HTTP refused
        rc_http, _, err_http = self._run_cli(
            ["actions", "--url", "http://steer.example.ts.net", "--token-file", str(tok_file)],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertNotEqual(rc_http, 0)
        self.assertIn("cleartext http://", err_http)

        # Symlink & 0644 token files refused
        loose = self.root / "loose.token"
        loose.write_text(f"{secret_tok}\n", encoding="utf-8")
        os.chmod(loose, 0o644)
        rc_l, _, _ = self._run_cli(["actions", "--url", base_url, "--token-file", str(loose)], user="remote-laptop")
        self.assertNotEqual(rc_l, 0)

        sym = self.root / "sym.token"
        os.symlink(tok_file, sym)
        rc_s, _, _ = self._run_cli(["actions", "--url", base_url, "--token-file", str(sym)], user="remote-laptop")
        self.assertNotEqual(rc_s, 0)

        # Ambient HTTP_PROXY ignored & ambient STEER_TOKEN ignored
        saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "STEER_TOKEN")}
        try:
            os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"
            rc_px, _, err_px = self._run_cli(
                ["actions", "--url", base_url, "--token-file", str(tok_file), "--json"],
                user="remote-laptop", herdr_app_home=herdr_home,
            )
            self.assertEqual(rc_px, 0, err_px)

            os.environ["STEER_TOKEN"] = secret_tok
            rc_env, _, err_env = self._run_cli(
                ["actions", "--url", base_url],
                user="remote-laptop", herdr_app_home=herdr_home, runner=no_keyring,
            )
            self.assertNotEqual(rc_env, 0)
            self.assertIn("no bearer token found", err_env)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        # Redirect refused (Bearer never forwarded)
        class Redir(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"{base_url}/api/deck")
                self.end_headers()
            def log_message(self, *a):
                pass
        rs = socket.socket()
        rs.bind(("127.0.0.1", 0))
        rp = rs.getsockname()[1]
        rs.close()
        rsrv = ThreadingHTTPServer(("127.0.0.1", rp), Redir)
        threading.Thread(target=rsrv.serve_forever, daemon=True).start()
        self.addCleanup(rsrv.server_close)
        self.addCleanup(rsrv.shutdown)
        rc_rd, _, err_rd = self._run_cli(
            ["actions", "--url", f"http://127.0.0.1:{rp}", "--token-file", str(tok_file)],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertNotEqual(rc_rd, 0)
        self.assertNotIn(secret_tok, err_rd)

        # Byte-for-byte origin-key parity with herdr/steer/mods/steer/auth.js
        auth_js = ROOT / "herdr" / "steer" / "mods" / "steer" / "auth.js"
        urls = ["https://steer.example.ts.net", "https://steer.example.ts.net:8443", "http://127.0.0.1:8765", "http://[::1]:8765"]
        proc = subprocess.run(
            [
                "node", "--input-type=module", "-e",
                (
                    "import { registerHooks } from 'node:module';"
                    "registerHooks({"
                    "  resolve(s, c, n) { return s === 'herdr' ? { url: 'virtual:herdr', shortCircuit: true } : n(s, c); },"
                    "  load(u, c, n) { return u === 'virtual:herdr' ? { format: 'module', source: 'export const appHome=()=>\"\";export const exec=async()=>({});export const home=()=>\"\";export const readTextFile=async()=>\"\";export const window=()=>null;export const writeTextFile=async()=>{};', shortCircuit: true } : n(u, c); },"
                    "});"
                    f"const auth = await import({json.dumps(str(auth_js))});"
                    f"const urls = {json.dumps(urls)};"
                    "console.log(JSON.stringify(Object.fromEntries(urls.map(u => [u, auth.accountKeyForUrl(u)]))));"
                ),
            ],
            capture_output=True, text=True, timeout=10, check=True,
        )
        js_keys = json.loads(proc.stdout)
        for u in urls:
            self.assertEqual(steer_cli.account_key_for_url(u), js_keys[u])

    # ---- steer done <CODE> (remote Action-only Done with proof note)

    def _start_server(self, handler_cls):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{port}"

    def _token_file(self, secret_tok):
        tok_file = self.root / "done.token"
        tok_file.write_text(f"{secret_tok}\n", encoding="utf-8")
        os.chmod(tok_file, 0o600)
        herdr_home = self.root / "herdr-home-done"
        herdr_home.mkdir(mode=0o700, exist_ok=True)
        os.chmod(herdr_home, 0o700)
        return tok_file, herdr_home

    def test_done_remote_marks_action_done_with_note_note_file_and_stdin(self) -> None:
        d = desk_d.DeskDaemon(self.db_path)
        try:
            acts = [
                d.create_item(
                    owner="ops", target_agent="ops-orchestrator", kind="action",
                    subject=f"Rotate staging key {i}", body="Rotate the key.",
                    action_meta={"unblocks": "Smoke tests", "steps": ["Rotate", "Verify"]},
                )
                for i in range(3)
            ]
        finally:
            d.close()
        secret_tok = "tok_public_done_test_123456789"
        app = deck_pwa.DeckApp(
            db_path=self.db_path, token=secret_tok, dry_run_deliveries=True, demo_mode=False,
            config=steer_config.load_steer_config(use_starter_only=True),
        )
        posted = []
        base_handler = deck_pwa.make_handler(app)

        class Recording(base_handler):
            def do_POST(self):
                posted.append(self.path)
                return super().do_POST()

        base_url = self._start_server(Recording)
        tok_file, herdr_home = self._token_file(secret_tok)
        common = ["--url", base_url, "--token-file", str(tok_file), "--json"]

        # 1. --note
        rc, out, err = self._run_cli(
            ["done", acts[0]["code"], *common, "--note", "Rotated; smoke tests green"],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertEqual(rc, 0, err + out)
        res = json.loads(out)
        self.assertTrue(res["ok"])
        self.assertEqual(res["decision"], "done")
        self.assertTrue(res["decision_id"])

        # 2. --note-file PATH (multi-line)
        note_path = self.root / "proof.md"
        note_path.write_text("Rotated key\nSmoke tests: 14/14 green\n", encoding="utf-8")
        rc2, out2, err2 = self._run_cli(
            ["done", acts[1]["code"], *common, "--note-file", str(note_path)],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertEqual(rc2, 0, err2 + out2)

        # 3. --note-file - (multi-line stdin)
        saved_stdin = sys.stdin
        sys.stdin = io.StringIO("Line one of proof\nLine two of proof\n")
        try:
            rc3, out3, err3 = self._run_cli(
                ["done", acts[2]["code"], *common, "--note-file", "-"],
                user="remote-laptop", herdr_app_home=herdr_home,
            )
        finally:
            sys.stdin = saved_stdin
        self.assertEqual(rc3, 0, err3 + out3)
        self.assertEqual(json.loads(out3)["note"], "Line one of proof\nLine two of proof")
        self.assertEqual(posted, ["/api/decide"] * 3)

        d = desk_d.DeskDaemon(self.db_path)
        try:
            rows = {
                r["code"]: (r["status"], r["reply_text"])
                for r in d.conn.execute("SELECT code, status, reply_text FROM items").fetchall()
            }
        finally:
            d.close()
        self.assertEqual(rows[acts[0]["code"]], ("answered", "Done: Rotated; smoke tests green"))
        self.assertEqual(rows[acts[1]["code"]], ("answered", "Done: Rotated key\nSmoke tests: 14/14 green"))
        self.assertEqual(rows[acts[2]["code"]][0], "answered")
        self.assertNotIn(secret_tok, out + out2 + out3 + err + err2 + err3)

        # A closed action is refused client-side without a second POST
        rc4, _, err4 = self._run_cli(
            ["done", acts[0]["code"], "--url", base_url, "--token-file", str(tok_file)],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertNotEqual(rc4, 0)
        self.assertIn("not open", err4)
        self.assertEqual(len(posted), 3)

    def test_done_proof_unified_on_action_cards_and_bare_close_attach(self) -> None:
        # --proof works on open and recently bare-closed Action cards (local & remote, any owner),
        # bare `steer done` tips stderr, and missing-flag errors on ask/notice/action print runnable examples.
        d = desk_d.DeskDaemon(self.db_path)
        try:
            a_local = d.create_item(
                owner="product", target_agent="product-orchestrator", kind="action",
                subject="Verify billing settings", body="Check live prices.",
                action_meta={"steps": ["Check live prices"]},
            )["code"]
            a_bare = d.create_item(
                owner="product", target_agent="product-orchestrator", kind="action",
                subject="Close bare then attach note", body="Verify.",
                action_meta={"steps": ["Verify"]},
            )["code"]
            a_remote = d.create_item(
                owner="product", target_agent="product-orchestrator", kind="action",
                subject="Remote proof action", body="Check remote.",
                action_meta={"steps": ["Check"]},
            )["code"]
        finally:
            d.close()

        # 1. Local `steer done CODE --proof "..."` works on another workspace's open Action card without --owner
        rc, out, err = self._run_cli(
            ["done", a_local, "--proof", "All 3 prices already inclusive", "--db", str(self.db_path)],
            user=steer_cli.OPERATOR_USERNAME,
        )
        self.assertEqual(rc, 0, err)
        self.assertIn(f"OK {a_local} marked done with proof: All 3 prices already inclusive", out)

        # 2. Bare `steer done CODE` prints clean stdout and actionable stderr tip, then `--proof` attaches quietly
        rc2, out2, err2 = self._run_cli(
            ["done", a_bare, "--owner", "product", "--db", str(self.db_path)],
            user=steer_cli.OPERATOR_USERNAME,
        )
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(out2.strip(), f"OK {a_bare} marked done")
        self.assertIn(f"steer done {a_bare} --proof", err2)

        rc3, out3, err3 = self._run_cli(
            ["done", a_bare, "--owner", "product", "--proof", "Confirmed set Nov 29; no change", "--db", str(self.db_path)],
            user=steer_cli.OPERATOR_USERNAME,
        )
        self.assertEqual(rc3, 0, err3)
        self.assertIn(f"OK {a_bare} closing note saved: Confirmed set Nov 29; no change", out3)

        # Second attach attempt on already-annotated Action card is refused (never overwrites recorded proof)
        rc4, _out4, err4 = self._run_cli(
            ["done", a_bare, "--proof", "Overwrite attempt", "--db", str(self.db_path)],
            user=steer_cli.OPERATOR_USERNAME,
        )
        self.assertEqual(rc4, 1)

        # 3. Remote `steer done CODE --proof "..."` closes Action card over HTTPS
        secret_tok = "tok_public_done_proof_test_987654321"
        app = deck_pwa.DeckApp(
            db_path=self.db_path, token=secret_tok, dry_run_deliveries=True, demo_mode=False,
            config=steer_config.load_steer_config(use_starter_only=True),
        )
        base_url = self._start_server(deck_pwa.make_handler(app))
        tok_file, herdr_home = self._token_file(secret_tok)
        rc5, out5, err5 = self._run_cli(
            ["done", a_remote, "--url", base_url, "--token-file", str(tok_file), "--proof", "Verified over HTTPS"],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertEqual(rc5, 0, err5)
        self.assertIn(f"OK {a_remote} marked done with proof: Verified over HTTPS", out5)

        # Verify DB state and zero extra cards created
        d = desk_d.DeskDaemon(self.db_path)
        try:
            rows = {r["code"]: r["reply_text"] for r in d.conn.execute("SELECT code, reply_text FROM items").fetchall()}
        finally:
            d.close()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[a_local], "Done: All 3 prices already inclusive")
        self.assertEqual(rows[a_bare], "Done: Confirmed set Nov 29; no change")
        self.assertEqual(rows[a_remote], "Done: Verified over HTTPS")

        # 4. Missing-flag errors on notice/ask/action include runnable examples
        for argv, want in (
            (["notice", "--parent", "OS12", "text"], "steer done CODE --proof"),
            (["notice"], "Example: steer notice --parent CODE"),
            (["ask"], "Example: steer ask --subject"),
            (["action"], "Example: steer action --subject"),
        ):
            buf = io.StringIO()
            with mock.patch("sys.stderr", buf):
                with self.assertRaises(SystemExit) as cm:
                    steer_cli.build_parser().parse_args(argv)
            self.assertEqual(cm.exception.code, 2)
            self.assertIn(want, buf.getvalue())

    def test_done_refuses_non_action_cards_without_posting(self) -> None:
        cards = {
            "Q11": {"code": "Q11", "kind": "question", "status": "open", "revision_count": 1},
            "N12": {"code": "N12", "kind": "notice", "status": "open", "revision_count": 1},
            "AL13": {"code": "AL13", "kind": "alert", "status": "open", "revision_count": 1,
                     "alert_meta": {"severity": "urgent"}},
        }
        posted = []

        class Stub(BaseHTTPRequestHandler):
            def do_GET(self):
                code = self.path.rsplit("/", 1)[-1]
                body = json.dumps(cards.get(code, {})).encode("utf-8")
                self.send_response(200 if code in cards else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                posted.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

        base_url = self._start_server(Stub)
        tok_file, herdr_home = self._token_file("tok_public_done_stub_123456789")
        for code, kind in (("Q11", "question"), ("N12", "notice"), ("AL13", "alert")):
            rc, out, err = self._run_cli(
                ["done", code, "--url", base_url, "--token-file", str(tok_file), "--note", "proof"],
                user="remote-laptop", herdr_app_home=herdr_home,
            )
            self.assertNotEqual(rc, 0, out)
            self.assertIn(f"it is a {kind} card, not an action", err)
        self.assertEqual(posted, [])

        # Invalid code is refused before any network call
        rc_bad, _, err_bad = self._run_cli(
            ["done", "not-a-code", "--url", base_url, "--token-file", str(tok_file)],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertNotEqual(rc_bad, 0)
        self.assertIn("invalid card code", err_bad)

    def test_done_server_rejects_done_on_question_and_refuses_sandbox_and_redirects(self) -> None:
        d = desk_d.DeskDaemon(self.db_path)
        try:
            q = d.create_item(
                owner="product", target_agent="product-orchestrator", kind="question",
                subject="Ship it?", body="Ready.",
            )
            act = d.create_item(
                owner="ops", target_agent="ops-orchestrator", kind="action",
                subject="Rotate key", body="Rotate.", action_meta={"steps": ["Rotate"]},
            )
        finally:
            d.close()
        secret_tok = "tok_public_done_srv_123456789"
        app = deck_pwa.DeckApp(
            db_path=self.db_path, token=secret_tok, dry_run_deliveries=True, demo_mode=False,
            config=steer_config.load_steer_config(use_starter_only=True),
        )
        base_url = self._start_server(deck_pwa.make_handler(app))

        # Server-side: a raw POST /api/decide with decision=done on a question returns 400 and leaves it open
        import urllib.error
        import urllib.request
        req = urllib.request.Request(
            f"{base_url}/api/decide",
            data=json.dumps({"code": q["code"], "decision": "done", "note": "x"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {secret_tok}"},
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)
        err_body = json.loads(ctx.exception.read().decode("utf-8"))
        ctx.exception.close()
        self.assertIn("only allowed on action cards", err_body["error"])
        with self.assertRaises(ValueError):
            app.decide(q["code"], "done", "")
        d = desk_d.DeskDaemon(self.db_path)
        try:
            with self.assertRaises(ValueError):
                d.decide_item(q["code"], "done", "proof")
            self.assertEqual(
                d.conn.execute("SELECT status FROM items WHERE code = ?", (q["code"],)).fetchone()["status"], "open"
            )
        finally:
            d.close()

        tok_file, herdr_home = self._token_file(secret_tok)

        # Sandboxed workspace business account is refused (no remote flags, no local DB)
        biz_user = sorted(steer_cli.ALLOWLISTED_BUSINESSES)[0] + "-agent"
        rc_biz, _, err_biz = self._run_cli(
            ["done", act["code"], "--url", base_url, "--token-file", str(tok_file)], user=biz_user,
        )
        self.assertNotEqual(rc_biz, 0)
        self.assertIn("workspace users cannot mark cards done", err_biz)
        rc_biz2, _, err_biz2 = self._run_cli(["done", act["code"], "--db", str(self.db_path)], user=biz_user)
        self.assertNotEqual(rc_biz2, 0)
        self.assertIn("workspace users cannot mark cards done", err_biz2)

        # Redirects are refused and the bearer token never leaks into errors
        class Redir(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"{base_url}/api/item/{act['code']}")
                self.end_headers()

            def do_POST(self):
                self.do_GET()

            def log_message(self, *a):
                pass

        redir_url = self._start_server(Redir)
        rc_rd, out_rd, err_rd = self._run_cli(
            ["done", act["code"], "--url", redir_url, "--token-file", str(tok_file), "--note", "proof"],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertNotEqual(rc_rd, 0)
        self.assertIn("redirect", err_rd)
        self.assertNotIn(secret_tok, err_rd + out_rd)

        # Ambient STEER_TOKEN is never used
        saved_tok = os.environ.get("STEER_TOKEN")
        os.environ["STEER_TOKEN"] = secret_tok
        try:
            rc_env, _, err_env = self._run_cli(
                ["done", act["code"], "--url", base_url],
                user="remote-laptop", herdr_app_home=herdr_home,
                runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr=""),
            )
        finally:
            if saved_tok is None:
                os.environ.pop("STEER_TOKEN", None)
            else:
                os.environ["STEER_TOKEN"] = saved_tok
        self.assertNotEqual(rc_env, 0)
        self.assertIn("no bearer token found", err_env)

        # Credential-like proof notes are refused client-side
        synthetic_secret = "api_key=" + "sk_" + "live_" + ("a" * 24)
        rc_cred, _, err_cred = self._run_cli(
            ["done", act["code"], "--url", base_url, "--token-file", str(tok_file),
             "--note", synthetic_secret],
            user="remote-laptop", herdr_app_home=herdr_home,
        )
        self.assertNotEqual(rc_cred, 0)

        # Still open after all refusals; then the operator's local path closes it
        rc_ok, out_ok, err_ok = self._run_cli(
            ["done", act["code"], "--db", str(self.db_path), "--note", "Rotated locally", "--json"],
        )
        self.assertEqual(rc_ok, 0, err_ok + out_ok)
        self.assertEqual(json.loads(out_ok)["source"], "desk.db")



def _fake_png(width: int = 1170, height: int = 400) -> bytes:
    import struct

    return steer_validate.PNG_SIG + b"\x00\x00\x00\x0d" + b"IHDR" + struct.pack(">II", width, height) + b"\x08\x06\x00\x00\x00" + b"\x00" * 4


class VisualThemeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "desk.db"
        self.snap_base = self.root / "snaps"
        self.snap_base.mkdir(mode=0o755)
        self.biz = sorted(steer_cli.ALLOWLISTED_BUSINESSES)[0]
        (self.snap_base / self.biz).mkdir(mode=0o750)

    def _cli(self, argv, *, user=None, runner=None):
        out_buf, err_buf = io.StringIO(), io.StringIO()
        kwargs = {
            "override_user": user or steer_cli.OPERATOR_USERNAME,
            "snapshot_base_dir": self.snap_base,
            "db_path": self.db_path,
        }
        if runner is not None:
            kwargs["runner"] = runner
            kwargs["chrome_bin"] = "fake-chrome"
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = steer_cli.main(argv, **kwargs)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def _write_snapshot(self, operator_theme) -> None:
        data = {"schema": "steer-cards.v1", "business": self.biz, "exported_at": "2026-12-07T00:00:00Z",
                "open_count": 0, "cards": []}
        if operator_theme is not None:
            data["operator_theme"] = operator_theme
        (self.snap_base / self.biz / "steer-cards.json").write_text(json.dumps(data), encoding="utf-8")

    def _resolve(self, override=None, *, user=None):
        return steer_cli.resolve_active_visual_theme(
            override, db_path=self.db_path, snapshot_dir=self.snap_base, override_user=user or steer_cli.OPERATOR_USERNAME
        )

    def test_cli_and_desk_d_share_one_theme_resolver_from_steer_config(self) -> None:
        # One copy, not two kept in parity: both entry points import the resolver from steer_config.
        self.assertIs(steer_cli.resolve_operator_theme, steer_config.resolve_operator_theme)
        self.assertIs(desk_d.resolve_operator_theme, steer_config.resolve_operator_theme)
        self.assertIs(steer_cli.OPERATOR_THEME_META_KEY, desk_d.OPERATOR_THEME_META_KEY)
        self.assertEqual(steer_config.THEME_PALETTES, steer_config._BUILTIN_THEME_PALETTES)

    def test_override_allowlist(self) -> None:
        self.assertEqual(self._resolve("kyoto")["resolved"], "kyoto")
        self.assertEqual(self._resolve("paper")["resolved"], "paper-dark")
        self.assertEqual(self._resolve("Paper-Light")["resolved"], "paper-light")
        # Retired names still preview their survivor.
        self.assertEqual(self._resolve("classic")["resolved"], "dither-dark")
        self.assertEqual(self._resolve("Classic-Light")["resolved"], "dither-light")
        self.assertEqual(self._resolve("forest")["resolved"], "kyoto")
        self.assertEqual(self._resolve("ceramic")["resolved"], "paper-dark")
        for bad in ("neon", "", "kyoto;}", "classic-dim", "dither-dim", "forest-light", "kyoto-dark"):
            with self.assertRaises(steer_cli.SteerError, msg=bad):
                self._resolve(bad)

    def test_dither_resolves_both_schemes_for_theme_check_and_render(self) -> None:
        self.assertEqual(self._resolve("dither")["resolved"], "dither-dark")
        self.assertEqual(self._resolve("dither-dark")["resolved"], "dither-dark")
        self.assertEqual(self._resolve("Dither-Light")["resolved"], "dither-light")
        carbon = dict(steer_cli.theme_css_vars(self._resolve("dither-dark")))
        riso = dict(steer_cli.theme_css_vars(self._resolve("dither-light")))
        self.assertEqual((carbon["--steer-bg"], carbon["--steer-accent"]), ("#0B0B0C", "#9C81F7"))
        self.assertEqual((riso["--steer-bg"], riso["--steer-accent"]), ("#F4F1EA", "#5F3BBB"))
        html = ('<html><head><style>body{background:var(--steer-bg);color:var(--steer-ink)}'
                '.m{color:var(--steer-muted)} .a{color:var(--steer-accent)} .b{color:var(--steer-body)}'
                '.s{background:var(--steer-surface);color:var(--steer-muted)}</style></head><body></body></html>')
        for key in ("dither", "dither-dark", "dither-light"):
            res = steer_cli.lint_visual_html(html, theme_tokens=self._resolve(key)["tokens"])
            self.assertFalse([w for w in res["warnings"] if "low-contrast" in w], (key, res))
        d = desk_d.DeskDaemon(self.db_path)
        try:
            d.set_operator_theme("dither", "light")
        finally:
            d.close()
        got = self._resolve()
        self.assertEqual((got["theme"], got["scheme"], got["resolved"], got["source"]), ("dither", "light", "dither-light", "operator-db"))
        self.assertIn(":root { --steer-bg: #F4F1EA;", steer_cli.theme_root_css(got))
        self.assertIn("color-scheme: light; }", steer_cli.theme_root_css(got))
        user = f"{self.biz}-agent"
        self._write_snapshot(desk_d.resolve_operator_theme("dither", "dark"))
        self.assertEqual(self._resolve(user=user)["resolved"], "dither-dark")

    def test_operator_reads_local_db_read_only_with_clean_fallback(self) -> None:
        self.assertEqual(self._resolve()["source"], "default")
        self.assertFalse(self.db_path.exists(), "resolving must never create the operator DB")
        d = desk_d.DeskDaemon(self.db_path)
        try:
            self.assertEqual(self._resolve()["resolved"], "dither-dark")
            d.set_operator_theme("paper", "light")
        finally:
            d.close()
        got = self._resolve()
        self.assertEqual((got["resolved"], got["source"]), ("paper-light", "operator-db"))
        # An unknown non-operator, non-workspace user never reads the operator DB.
        self.assertEqual(self._resolve(user="someone-else")["resolved"], "dither-dark")
        # A row written before HS328 still holds a retired key; it reads back as the survivor.
        d = desk_d.DeskDaemon(self.db_path)
        try:
            d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('operator_theme', ?)",
                           (json.dumps({"theme": "ceramic", "scheme": "dark"}),))
            d.conn.commit()
        finally:
            d.close()
        got = self._resolve()
        self.assertEqual((got["theme"], got["resolved"], got["source"]), ("paper", "paper-dark", "operator-db"))

    def test_workspace_reads_snapshot_and_never_trusts_snapshot_token_values(self) -> None:
        user = f"{self.biz}-agent"
        self.assertEqual(self._resolve(user=user)["source"], "default")
        forged = desk_d.resolve_operator_theme("kyoto")
        forged["tokens"]["bg"] = "red;} body{background:url(http://x)}"
        self._write_snapshot(forged)
        got = self._resolve(user=user)
        self.assertEqual((got["resolved"], got["source"]), ("kyoto", "snapshot"))
        self.assertEqual(got["tokens"], desk_d.resolve_operator_theme("kyoto")["tokens"])
        for bad in ({"resolved": "../../etc"}, {"resolved": "kyoto;"}, "kyoto", {"theme": "kyoto"}, None):
            self._write_snapshot(bad)
            self.assertEqual(self._resolve(user=user)["resolved"], "dither-dark", bad)
        # Snapshots exported before HS328 carry retired resolved keys; each maps onto today's palette.
        for old, want in (("classic-dark", "dither-dark"), ("classic-light", "dither-light"), ("forest", "kyoto"),
                          ("paper", "paper-light"), ("ceramic", "paper-dark")):
            self._write_snapshot({"resolved": old})
            got = self._resolve(user=user)
            self.assertEqual((got["resolved"], got["source"]), (want, "snapshot"), old)

    def test_inject_theme_style_html_and_svg(self) -> None:
        theme = self._resolve("kyoto")
        html = "<!doctype html><html><head><title>t</title></head><body></body></html>"
        out = steer_cli.inject_theme_style(html, theme)
        self.assertIn('<head><style id="steer-active-theme">:root { --steer-bg: #121520;', out)
        self.assertIn("--steer-warn: #E5A95C; --steer-danger: #F08A7B; color-scheme: dark; }</style><title>", out)
        self.assertTrue(steer_cli.inject_theme_style("<p>x</p>", theme).startswith('<style id="steer-active-theme">'))
        self.assertIn("<!doctype html><style", steer_cli.inject_theme_style("<!doctype html><p>x</p>", theme))
        svg = '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 390 200"><rect/></svg>'
        out_svg = steer_cli.inject_theme_style(svg, theme, is_svg=True)
        self.assertIn('viewBox="0 0 390 200"><style id="steer-active-theme">', out_svg)
        with self.assertRaises(steer_cli.SteerError):
            steer_cli.inject_theme_style("<html></html>", theme, is_svg=True)
        with self.assertRaises(steer_cli.SteerError):
            steer_cli.theme_css_vars({"resolved": "evil"})

    def test_lint_contrast_sees_through_steer_vars(self) -> None:
        html = ('<html><head><style>body{background:var(--steer-bg);color:var(--steer-ink)}'
                '.m{color:var(--steer-muted, #999999)}</style></head><body></body></html>')
        self.assertFalse([w for w in steer_cli.lint_visual_html(html)["warnings"] if "low-contrast" in w])
        for key in steer_config.RESOLVED_THEME_KEYS:
            ok = steer_cli.lint_visual_html(html, theme_tokens=self._resolve(key)["tokens"])
            self.assertFalse([w for w in ok["warnings"] if "low-contrast" in w], (key, ok))
        # Hairline border ink used as text is caught once the var() resolves to the theme's real value.
        weak = html.replace("var(--steer-muted, #999999)", "var(--steer-border)")
        paper = steer_cli.lint_visual_html(weak, theme_tokens=self._resolve("paper-light")["tokens"])
        self.assertTrue(any("low-contrast-text: #E2D7C5 on #F5F0E6" in w for w in paper["warnings"]), paper)

    def test_visual_theme_cli_human_css_json(self) -> None:
        rc, out, _ = self._cli(["visual", "theme", "--theme", "kyoto"])
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("Theme: kyoto (dark)"), out)
        self.assertIn("--steer-accent", out)
        rc, out, _ = self._cli(["visual", "theme", "--theme", "paper-light", "--css"])
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith(":root { --steer-bg: #F5F0E6;") and "color-scheme: light; }" in out, out)
        rc, out, _ = self._cli(["visual", "theme", "--json"])
        data = json.loads(out)
        self.assertEqual((rc, data["resolved"], data["source"]), (0, "dither-dark", "default"))
        self.assertEqual(data["css_vars"]["--steer-danger"], "#F08A7B")
        rc, _, err = self._cli(["visual", "theme", "--theme", "nope"])
        self.assertEqual(rc, 1)
        self.assertIn("unknown --theme", err)

    def test_visual_check_cli_reports_theme(self) -> None:
        f = self.root / "v.html"
        f.write_text('<html><head><style>body{background:var(--steer-bg);color:var(--steer-border)}</style></head></html>')
        rc, out, _ = self._cli(["visual", "check", str(f), "--theme", "paper", "--json"])
        data = json.loads(out)
        self.assertEqual((rc, data["theme"]), (0, "paper-dark"))
        self.assertTrue(any("low-contrast" in w for w in data["warnings"]))

    def _fake_runner(self, seen: dict):
        def runner(cmd, **kw):
            if "--dump-dom" in cmd:  # the height measurement that comes before every capture
                return subprocess.CompletedProcess(cmd, 0, stdout='<html data-steer-height="640"></html>', stderr="")
            shot = next(a for a in cmd if a.startswith("--screenshot=")).split("=", 1)[1]
            src = Path(urllib.request.url2pathname(cmd[-1][len("file://"):]))
            seen["input"] = src.read_text(encoding="utf-8")
            Path(shot).write_bytes(_fake_png())
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        return runner

    def test_render_injects_active_theme_before_chrome(self) -> None:
        from unittest import mock
        src = self.root / "v.html"
        src.write_text('<!doctype html><html><head><meta name="viewport" content="width=390"></head><body>x</body></html>')
        svg = self.root / "v.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 390 200"><text y="20" font-size="14">x</text></svg>')
        d = desk_d.DeskDaemon(self.db_path)
        try:
            d.set_operator_theme("paper", "dark")
        finally:
            d.close()
        with mock.patch.object(steer_cli, "assert_offline_isolation_supported", return_value=(0, 0)):
            seen: dict = {}
            rc, out, err = self._cli(["visual", "render", str(src), "--out", str(self.root / "a.png"), "--json"],
                                     runner=self._fake_runner(seen))
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["theme"]["resolved"], "paper-dark")
            self.assertIn('<head><style id="steer-active-theme">:root { --steer-bg: #191613;', seen["input"])
            seen = {}
            rc, out, err = self._cli(["visual", "render", str(svg), "--out", str(self.root / "b.png"), "--theme", "paper",
                                      "--json"], runner=self._fake_runner(seen))
            self.assertEqual(rc, 0, err)
            self.assertIn('viewBox="0 0 390 200"><style id="steer-active-theme">:root { --steer-bg: #191613;', seen["input"])
            seen = {}
            rc, out, err = self._cli(["visual", "render", str(src), "--out", str(self.root / "c.png"), "--no-auto-theme",
                                      "--json"], runner=self._fake_runner(seen))
            self.assertEqual(rc, 0, err)
            self.assertIsNone(json.loads(out)["theme"])
            self.assertEqual(seen["input"], src.read_text())
            rc, _, err = self._cli(["visual", "render", str(src), "--out", str(self.root / "d.png"), "--no-auto-theme",
                                    "--theme", "kyoto"], runner=self._fake_runner({}))
            self.assertEqual(rc, 1)
            self.assertIn("--no-auto-theme", err)

    def test_ack_rejects_commit_shas_and_code_jargon_but_allows_plain_english(self) -> None:
        import steer_validate

        for bad, expected in (
            ("Built on main (0b2bbbc), ready to ship.", "commit-sha"),
            ("Fixed ui_helpers.js and bare:true layout.", "code-syntax"),
            ("97/97 Herdr tests passing.", "test-counts"),
            ("Lane 1 done, waiting on t8 review.", "internal-plumbing"),
            ("Updated `renderDeck` with <= 2 borders.", "code-syntax"),
        ):
            reasons = steer_validate.ack_plain_language_problems(bad)
            self.assertIn(expected, reasons, f"{bad!r} -> {reasons}")
            rc, _, err = self._cli(["ack", "PS12", bad, "--dry-run"])
            self.assertEqual(rc, 1, f"expected refusal for {bad!r}")
            self.assertIn("plain-English", err)

        for good in (
            "Cleaned up desktop colors and card borders. Now fixing how it resizes on smaller laptop screens.",
            "Found why iOS clipped the text box and rebuilt it on the shared home composer.",
            "Shipped and verified live.",
            "Waiting on a teammate reply before switching the vaults over.",
            "Updated SKILL.md and README rules for nightly releases.",
        ):
            self.assertEqual(steer_validate.ack_plain_language_problems(good), [], good)
            rc, out, err = self._cli(["ack", "PS12", good, "--dry-run", "--json"])
            self.assertEqual(rc, 0, f"{good!r}: {err}")
            self.assertEqual(json.loads(out)["card"]["status"], good)

    def test_done_and_ack_done_reject_in_progress_work_but_allow_shipped_proof(self) -> None:
        import steer_validate

        for bad, expected in (
            ("Locked tonight's plan: #2120 is finishing CI; #2119 is building in Slot 1.", "active-build-or-ci"),
            ("Tests are still running in CI right now.", "active-build-or-ci"),
            ("Fix is in progress and not yet merged.", "in-progress"),
            ("On it, will follow up once deploy lands.", "kickoff-only"),
            ("Kicked off the build and queued the follow-up.", "kickoff-only"),
        ):
            reasons = steer_validate.done_in_progress_problems(bad)
            self.assertIn(expected, reasons, f"{bad!r} -> {reasons}")
            rc, _, err = self._cli(["done", "PS12", "--proof", bad])
            self.assertEqual(rc, 1, f"expected steer done refusal for {bad!r}")
            self.assertIn("still in progress", err)
            self.assertIn("--until", err)

        for bad_ack in (
            "On it, will follow up once checks pass.",
            "Fix is in progress.",
        ):
            rc, _, err = self._cli(["ack", "PS12", bad_ack, "--done", "--dry-run"])
            self.assertEqual(rc, 1, f"expected steer ack --done refusal for {bad_ack!r}")
            self.assertIn("still in progress", err)

        for good in (
            "PR #2103 merged & live on prod (50b0c23e, deploy/prod-smoke green, S2 PASS).",
            "Posted your approval on the issue and notified the team.",
            "Recorded your pricing decision on the tracker issue.",
            "Support inbox signed in; health check green (12 rows).",
            "Budgets saved and verified live in the dashboard.",
            "Rehearsal done (cold-boot PASS, 0 bare shells); follow-up checks moved to the next card.",
        ):
            self.assertEqual(steer_validate.done_in_progress_problems(good), [], good)
            rc, out, err = self._cli(["ack", "PS12", "Shipped and verified live.", "--done", "--dry-run", "--json"])
            self.assertEqual(rc, 0, err)
            self.assertTrue(json.loads(out)["card"]["done"])


class BuriedHumanActionTipTests(unittest.TestCase):
    """Advisory pre-flight tip: a hands-on step for the operator belongs on an Action card."""

    def tip(self, kind="question", subject="Next step on the integration", body="One thing left.", context=""):
        return steer_validate.buried_human_action_tip({"kind": kind, "subject": subject, "body": body, "context": context})

    def payload_warnings(self, **card):
        card.setdefault("topic_key", "ops:integration")
        card.setdefault("context", "## Facts\n- Sync: ready to verify events")
        errors, warnings = steer_cli.validate_card_payload(card)
        self.assertEqual(errors, [], card)
        return [w for w in warnings if w.startswith("buried-human-step")]

    BURIED = (
        {"body": "Please save the new webhook secret in the password manager, then I will redeploy."},
        {"body": "Once it deploys, you need to sign in to the billing dashboard and turn on invoicing."},
        {"body": "Can you run sudo apt upgrade on the build box today?"},
        {"context": "## On you\n1. Create an API token in the tracker dashboard\n2. Paste the token into the vault"},
        {"subject": "Paste the webhook secret into the password manager"},
        {"body": "I need you to authorize the OAuth sign-in before the sync can start."},
        {"context": "## Steps\n- Rotate the API key in the provider dashboard"},
        {"context": "## Next steps for you\n1. Sign in to the billing dashboard with the admin account"},
        {"context": "## Next for you\n- Paste the webhook secret into the password manager"},
    )

    def test_ask_and_notice_with_a_buried_step_get_the_tip(self):
        for kind in ("question", "notice", "approval"):
            for fields in self.BURIED:
                with self.subTest(kind=kind, fields=fields):
                    tip = self.tip(kind=kind, **fields)
                    self.assertIsNotNone(tip)
                    self.assertTrue(tip.startswith("buried-human-step ("), tip)
                    self.assertIn("steer action", tip)
                    self.assertIn("appears on the deck", tip)
                    self.assertIn("Save for later parks it in My Actions", tip)

    def test_the_tip_names_the_field_and_line_and_quotes_no_card_text(self):
        tip = self.tip(body="Status is fine.", context="## Facts\n- Sync: ready\n\nPlease save the Quiet Orchard token in the vault.")
        self.assertTrue(tip.startswith("buried-human-step (context, line 4): "), tip)
        for fragment in ("Quiet", "Orchard", "Please save", "vault", "\""):
            self.assertNotIn(fragment, tip)
        fixed = {self.tip(kind=kind, **fields).split("): ", 1)[1] for kind in ("question", "notice") for fields in self.BURIED}
        self.assertEqual(len(fixed), 1, fixed)  # the guidance is fixed text, whatever the card says

    def test_an_action_card_never_gets_the_tip(self):
        for fields in self.BURIED:
            with self.subTest(fields=fields):
                self.assertIsNone(self.tip(kind="action", **fields))

    def test_cards_that_mention_tokens_or_webhooks_in_passing_get_no_tip(self):
        clean = (
            {"subject": "Rotate the API token now?", "body": "The old token expires Friday. Should I rotate it?"},
            {"kind": "notice", "body": "Rotated the API token and updated the webhook; checks pass."},
            {"body": "Approve and I will create the webhook myself.", "subject": "Create the billing webhook?"},
            {"kind": "notice", "body": "The webhook token expires on Friday; I will rotate it."},
            {"kind": "notice", "context": "## Shipped\n- Create webhook: done\n- Rotate the token after deploy"},
            {"kind": "notice", "context": "## Next\n- Rotate the signing secret in the dashboard after launch"},
            {"kind": "notice", "context": "## Rollout\n- Create webhook: done\n- DNS change: shipped"},
            {"body": "Pick how to store secrets.", "context": "## Options\n- Vault keeps every token in one place"},
            {"kind": "notice", "context": "## Ran\n```bash\nsudo systemctl restart app\n```"},
            {"body": "Approve this draft.", "context": "> Please save the token in your password manager."},
            {"body": "Please pick A or B so I can start.", "context": "We add a webhook either way."},
            {"body": "Would you authorize me to rotate the API token?"},
            {"body": "Can you approve me to create the webhook in the billing dashboard?"},
            {"body": "Should I rotate the API token tonight, or wait for the release?"},
            {"body": "Please let us add the webhook to the dashboard before Friday."},
            {"kind": "notice", "context": "## Shipped\n1. Sign in to the billing dashboard with the admin account"},
            {"kind": "notice", "context": "## Done\n1. Rotate the API key in the provider dashboard"},
            {"kind": "notice", "context": "## Completed\n- Paste the webhook secret into the password manager"},
            {"kind": "notice", "context": "## Moving\n- Create the API token in the tracker dashboard"},
        )
        for fields in clean:
            with self.subTest(fields=fields):
                self.assertIsNone(self.tip(**fields))

    def test_validate_card_payload_appends_it_as_a_warning_only(self):
        self.assertEqual(len(self.payload_warnings(kind="question", subject="Billing sync",
                                                   body="Please paste the webhook secret into the password manager.")), 1)
        self.assertEqual(self.payload_warnings(kind="action", subject="Billing sync",
                                               body="Please paste the webhook secret into the password manager."), [])
        self.assertEqual(self.payload_warnings(kind="question", subject="Billing sync", body="Should I add the webhook?"), [])

    def test_it_is_linear_on_long_hostile_text(self):
        import time
        hostile = ("please " * 20000) + ("token " * 20000) + ("- " * 20000)
        started = time.monotonic()
        self.tip(body=hostile[:3900], context=hostile)
        self.assertLess(time.monotonic() - started, 2.0)


class BuriedHumanActionSendTests(unittest.TestCase):
    setUp = SteerCliPublicTests.setUp
    _run_cli = SteerCliPublicTests._run_cli

    def test_send_still_succeeds_with_the_advisory_warning(self):
        args = ["ask", "--subject", "Billing sync is ready", "--body",
                "Please save the new webhook secret in the password manager, then I will redeploy.",
                "--context", "## Facts\n- Sync: ready to verify events", "--topic", "ops:billing-sync", "--db", str(self.db_path), "--send"]
        with mock.patch("steer_cli.push_new_local_card", return_value={}), mock.patch("steer_cli._stamp_provider"):
            rc, out, err = self._run_cli(args)
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.startswith("OK sent "), out)
        self.assertIn("steer warning: buried-human-step (body, line 1)", err)
        action = ["action", "--subject", "Save the billing webhook secret", "--unblocks", "Lets the sync verify events.",
                  "--step", "Open the provider dashboard", "--step", "Save the webhook secret in the password manager",
                  "--topic", "ops:billing-secret", "--db", str(self.db_path), "--send"]
        with mock.patch("steer_cli.push_new_local_card", return_value={}), mock.patch("steer_cli._stamp_provider"):
            rc, out, err = self._run_cli(action)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("buried-human-step", err)

    def test_send_keeps_card_text_out_of_the_warning(self):
        marker_body, marker_context = "Zephyrmarker4471", "Quillmarker9038"
        args = ["notice", "--subject", "Billing sync is ready", "--body",
                f"Please save the {marker_body} webhook secret in the password manager.",
                "--context", f"## Next steps for you\n1. Sign in to the {marker_context} billing dashboard",
                "--topic", "ops:billing-sync-marker", "--db", str(self.db_path), "--send"]
        with mock.patch("steer_cli.push_new_local_card", return_value={}), mock.patch("steer_cli._stamp_provider"):
            rc, out, err = self._run_cli(args)
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.startswith("OK sent "), out)
        self.assertIn("steer warning: buried-human-step (body, line 1): ", err)
        for marker in (marker_body, marker_context, "Please save", "Sign in to"):
            self.assertNotIn(marker, err)
        card = {"kind": "notice", "subject": "Billing sync is ready", "body": f"Please save the {marker_body} token.",
                "context": f"## Next steps for you\n1. Sign in to the {marker_context} billing dashboard",
                "topic_key": "ops:billing-sync-marker"}
        _, warnings = steer_cli.validate_card_payload(card)
        self.assertTrue(any(w.startswith("buried-human-step") for w in warnings), warnings)
        for warning in warnings:
            self.assertNotIn(marker_body, warning)
            self.assertNotIn(marker_context, warning)


PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x40\x00\x00\x00\x40\x08\x02\x00\x00\x00\x25\x0b\xe6\x89"
MP4_BYTES = (20).to_bytes(4, "big") + b"ftypisom\x00\x00\x02\x00isom" + b"\x00\x00\x00\x08free"


class ShowAttachmentTests(unittest.TestCase):
    """`steer show` and `--send` say what was attached: names and sizes only, never a directory."""

    setUp = SteerCliPublicTests.setUp
    _run_cli = SteerCliPublicTests._run_cli

    def _files(self):
        shots = self.root / "shots"
        shots.mkdir()
        png = shots / "19-result.png"
        png.write_bytes(PNG_BYTES + b"\x00" * (433_000 - len(PNG_BYTES)))
        mp4 = shots / "walkthrough.mp4"
        mp4.write_bytes(MP4_BYTES)
        return png, mp4

    def _send(self, *extra):
        args = ["notice", "--subject", "Result screens are ready", "--body", "The result screens are attached.",
                *extra, "--db", str(self.db_path), "--send"]
        with mock.patch("steer_cli.push_new_local_card", return_value={}), mock.patch("steer_cli._stamp_provider"):
            rc, out, err = self._run_cli(args)
        self.assertEqual(rc, 0, err)
        return out.strip(), out.split()[2]

    def test_send_counts_attachments_and_a_bare_send_is_unchanged(self):
        png, mp4 = self._files()
        out, code = self._send("--attach", str(png))
        self.assertEqual(out, f"OK sent {code} (new, 1 attachment)")
        out, code = self._send("--attach", str(png), "--attach", str(mp4), "--topic", "shots:two")
        self.assertEqual(out, f"OK sent {code} (new, 2 attachments)")
        out, code = self._send("--topic", "shots:none")
        self.assertEqual(out, f"OK sent {code} (new)")

    def test_local_show_lists_attachments_by_name_type_and_size(self):
        png, mp4 = self._files()
        _, code = self._send("--attach", str(png), "--attach", str(mp4))
        rc, out, err = self._run_cli(["show", code, "--json", "--db", str(self.db_path)])
        self.assertEqual(rc, 0, err)
        card = json.loads(out)["card"]
        self.assertEqual(card["attachments"], [
            {"name": "19-result.png", "type": "image", "bytes": 433_000},
            {"name": "walkthrough.mp4", "type": "video", "bytes": len(MP4_BYTES)},
        ])
        self.assertEqual(card["attachment_count"], 2)
        self.assertNotIn(str(self.root), out)
        rc, out, err = self._run_cli(["show", code, "--db", str(self.db_path)])
        self.assertEqual(rc, 0, err)
        self.assertIn("Attachments (2):", out)
        self.assertIn("  - 19-result.png (image, 433 KB)", out)
        self.assertIn(f"  - walkthrough.mp4 (video, {len(MP4_BYTES)} B)", out)
        self.assertNotIn(str(self.root), out)

    def test_a_vanished_or_symlinked_file_is_not_reported(self):
        png, mp4 = self._files()
        link = self.root / "shots" / "linked.png"
        link.symlink_to(png)
        _, code = self._send("--attach", str(png), "--attach", str(mp4))
        d = desk_d.DeskDaemon(self.db_path)
        self.addCleanup(d.close)
        d.conn.execute("UPDATE items SET media_path = NULL, media_paths_json = ? WHERE code = ?",
                       (json.dumps([str(link), str(mp4)]), code))
        d.conn.commit()
        mp4.unlink()
        rc, out, err = self._run_cli(["show", code, "--json", "--db", str(self.db_path)])
        self.assertEqual(rc, 0, err)
        card = json.loads(out)["card"]
        self.assertEqual(card["attachments"], [])
        self.assertEqual(card["attachment_count"], 0)
        rc, out, err = self._run_cli(["show", code, "--db", str(self.db_path)])
        self.assertNotIn("Attachments", out)

    def test_remote_show_has_the_same_attachment_fields(self):
        remote_card = {"code": "N7", "owner": "ops", "kind": "notice", "status": "open", "subject": "Shots",
                       "body": "Attached.", "media_items": [
                           {"url": "/media/7/0", "type": "image", "name": "19-result.png", "bytes": 433_000},
                           {"url": "/media/7/1", "type": "diagram", "svg": True},
                           {"url": "/media/7/2", "type": "image", "name": "a\x1b[2Jb\u202e.png", "bytes": 1_500_000},
                       ], "attachments": [{"name": "\u202eforged.png", "type": "image"}], "attachment_count": 9}
        with mock.patch("steer_cli._resolve_remote_context",
                        return_value=({"url": "https://deck.example"}, "tok", "file")), \
                mock.patch("steer_cli.remote_get_json", return_value=dict(remote_card)):
            rc, out, err = self._run_cli(["show", "N7", "--remote", "--json"])
            self.assertEqual(rc, 0, err)
            card = json.loads(out)["card"]
            self.assertEqual(card["attachments"][:2], [{"name": "19-result.png", "type": "image", "bytes": 433_000},
                                                       {"type": "diagram"}])
            self.assertEqual(card["attachment_count"], 3)
            self.assertEqual(card["attachments"][2], {"name": "a[2Jb.png", "type": "image", "bytes": 1_500_000})
            for ch in ("\x1b", "\u202e", "\\u202e", "\\u001b"):
                self.assertNotIn(ch, out)
            rc, out, err = self._run_cli(["show", "N7", "--remote"])
        self.assertEqual(rc, 0, err)
        self.assertIn("Attachments (3):", out)
        self.assertIn("  - 19-result.png (image, 433 KB)", out)
        self.assertIn("  - diagram (diagram)", out)
        self.assertIn("  - a[2Jb.png (image, 1.5 MB)", out)
        # A card with no media_items list never passes a server-sent attachments field through.
        forged = {"code": "N8", "owner": "ops", "kind": "notice", "status": "open", "subject": "Shots", "body": "None.",
                  "attachments": [{"name": "\u202eforged.png", "type": "image"}], "attachment_count": 1}
        with mock.patch("steer_cli._resolve_remote_context",
                        return_value=({"url": "https://deck.example"}, "tok", "file")), \
                mock.patch("steer_cli.remote_get_json", return_value=forged):
            rc, out, err = self._run_cli(["show", "N8", "--remote", "--json"])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("attachments", json.loads(out)["card"])
        self.assertNotIn("forged", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\u202e", out)

    def test_a_bidi_or_control_character_in_a_file_name_never_reaches_json(self):
        import deck_views
        shots = self.root / "shots"
        shots.mkdir()
        odd = shots / "re\u202esult\u200b\u2028\x07\u2066.png"
        odd.write_bytes(PNG_BYTES)
        _, code = self._send("--attach", str(odd))
        rc, out, err = self._run_cli(["show", code, "--json", "--db", str(self.db_path)])
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["card"]["attachments"],
                         [{"name": "result.png", "type": "image", "bytes": len(PNG_BYTES)}])
        for ch in ("\u202e", "\u200b", "\u2028", "\x07", "\u2066"):
            self.assertNotIn(ch, out)
            self.assertNotIn(json.dumps(ch), out)
        item = {"id": 9, "media_path": str(odd), "media_paths_json": "[]"}
        self.assertEqual(deck_views.serialize_item(item)["media_items"][0]["name"], "result.png")
        # A name with nothing showable is left out, never sent blank.
        blank = shots / "\u202e\u200b.png"
        blank.write_bytes(PNG_BYTES)
        self.assertEqual(deck_views.display_name(blank.name), ".png")
        self.assertEqual(deck_views.display_name("\u202e\u200b"), "")

    def test_a_leaf_replaced_after_the_slot_check_reports_no_size(self):
        import deck_views
        png, _ = self._files()
        link = self.root / "shots" / "swapped.png"
        link.symlink_to(png)
        # The slot check passed on a regular file; by the size read the leaf is a symlink.
        with mock.patch.object(deck_views, "item_media_list", return_value=[link]):
            self.assertEqual(deck_views.item_attachments({}), [])
        with mock.patch.object(deck_views, "item_media_slots", return_value=[link]):
            entry = deck_views.serialize_item({"id": 3})["media_items"][0]
        self.assertEqual(entry, {"url": "/media/3/0", "type": "image", "name": "swapped.png"})
        self.assertNotIn("bytes", entry)

    def test_deck_media_items_carry_name_and_size_and_stay_compatible(self):
        import deck_views
        png, mp4 = self._files()
        item = {"id": 5, "media_path": None, "media_paths_json": json.dumps([str(png), str(mp4)])}
        self.assertEqual(deck_views.serialize_item(item)["media_items"], [
            {"url": "/media/5/0", "type": "image", "name": "19-result.png", "bytes": 433_000},
            {"url": "/media/5/1", "type": "video", "name": "walkthrough.mp4", "bytes": len(MP4_BYTES)},
        ])

    def test_notice_help_says_context_is_a_collapsible_section(self):
        rc, out, err = self._run_cli(["notice", "--help"])
        self.assertIn("collapsible Context section", " ".join(out.split()))
        self.assertNotIn("required for decisions", out)
        rc, out, err = self._run_cli(["ask", "--help"])
        self.assertIn("required for decisions", out)
        self.assertNotIn("collapsible", out)


if __name__ == "__main__":
    unittest.main()
