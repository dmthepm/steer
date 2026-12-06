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


if __name__ == "__main__":
    unittest.main()
