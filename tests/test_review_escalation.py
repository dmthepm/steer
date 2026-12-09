#!/usr/bin/env python3
"""Deterministic provider stamps, review escalation (2nd opinion -> Stress-test) and pluggable review hooks."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import socket
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import deck_views
import desk_d
import steer_cli
import steer_config
import system_status

TOKEN = "tok_review_escalation_123456789"
AGENT_ENV_KEYS = ("STEER_PROVIDER", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_SANDBOX", "CODEX_THREAD_ID",
                  "CODEX_SANDBOX_NETWORK_DISABLED", "GEMINI_CLI", "ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID",
                  "HC_TERMINAL_ID")


def _clean_env(**extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in AGENT_ENV_KEYS}
    env.update(extra)
    return env


class ProviderDetectionTests(unittest.TestCase):
    def _runner(self, payload, rc=0):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            return types.SimpleNamespace(returncode=rc, stdout=json.dumps(payload) if not isinstance(payload, str) else payload)

        return run, calls

    def test_explicit_hint_then_single_env_family(self) -> None:
        run, calls = self._runner({})
        self.assertEqual(steer_cli.detect_agent_provider(_clean_env(STEER_PROVIDER="Gemini"), runner=run), "gemini")
        self.assertEqual(steer_cli.detect_agent_provider(_clean_env(STEER_PROVIDER="none", CLAUDECODE="1"), runner=run), "")
        self.assertEqual(steer_cli.detect_agent_provider(_clean_env(CLAUDECODE="1"), runner=run), "claude")
        self.assertEqual(steer_cli.detect_agent_provider(_clean_env(CODEX_SANDBOX="seatbelt"), runner=run), "codex")
        self.assertEqual(steer_cli.detect_agent_provider(_clean_env(GEMINI_CLI="1"), runner=run), "gemini")
        # Unknown hint values are ignored, never stamped.
        self.assertEqual(steer_cli.detect_agent_provider(_clean_env(STEER_PROVIDER="gpt"), runner=run), "")
        self.assertEqual(calls, [], "env answers never spawn hc")

    def test_ambiguous_env_falls_back_to_one_bounded_hc_lookup(self) -> None:
        run, calls = self._runner({"status": {"app": "codex", "state": "working"}, "foreground": {"name": "codex"}})
        env = _clean_env(CLAUDECODE="1", CODEX_SANDBOX="1", HC_TERMINAL_ID="t42")
        with mock.patch.object(steer_cli.shutil, "which", return_value="/usr/bin/hc"):
            self.assertEqual(steer_cli.detect_agent_provider(env, runner=run), "codex")
        self.assertEqual(len(calls), 1)
        argv, kw = calls[0]
        self.assertEqual(argv[1:], ["get", "t42", "--json"])
        self.assertLessEqual(kw["timeout"], 2)
        self.assertIs(kw["shell"], False)

    def test_hc_lookup_fails_safe(self) -> None:
        env = _clean_env(HC_TERMINAL_ID="t7")
        with mock.patch.object(steer_cli.shutil, "which", return_value="/usr/bin/hc"):
            for payload, rc in (({"status": {"app": "bash"}}, 0), ("not json", 0), ({"status": {"app": "codex"}}, 1),
                                ([], 0), ({"foreground": {"name": "claude"}}, 0)):
                run, _ = self._runner(payload, rc)
                want = "claude" if payload == {"foreground": {"name": "claude"}} else ""
                self.assertEqual(steer_cli.detect_agent_provider(env, runner=run), want)

            def boom(*a, **k):
                raise TimeoutError("hc hung")

            self.assertEqual(steer_cli.detect_agent_provider(env, runner=boom), "")
        # hc absent, or a terminal id that is not id-shaped: no subprocess at all.
        run, calls = self._runner({"status": {"app": "codex"}})
        with mock.patch.object(steer_cli.shutil, "which", return_value=None):
            self.assertEqual(steer_cli.detect_agent_provider(env, runner=run), "")
        with mock.patch.object(steer_cli.shutil, "which", return_value="/usr/bin/hc"):
            self.assertEqual(steer_cli.detect_agent_provider(_clean_env(HC_TERMINAL_ID="t1; rm -rf ~"), runner=run), "")
        self.assertEqual(calls, [])

    def test_antigravity_model_argv_and_env_fallback(self) -> None:
        env = _clean_env(ANTIGRAVITY_AGENT="1", HC_TERMINAL_ID="t14")
        cases = (
            ({"status": {"app": "antigravity"}, "foreground": {"name": "agy", "argv": ["agy", "--model", "gemini-4-neon-high"]}}, "gemini"),
            ({"status": {"app": "antigravity"}, "foreground": {"name": "agy", "argv": ["agy", "--model", "claude-opus-5-5"]}}, "claude"),
            ({"status": {"app": "antigravity"}, "foreground": {"name": "agy", "argv": ["agy", "--model", "gpt-6-sol"]}}, "codex"),
            ({"status": {"app": "antigravity"}, "argv": ["agy", "--model=codex-mini"]}, "codex"),
            ({"status": {"app": "antigravity"}, "argv": ["agy", "--model=o3-pro"]}, "codex"),
            ({"foreground": {"name": "agy", "argv": ["agy"]}}, "gemini"),
            ({"status": {"app": "agy"}, "argv": ["agy", "--model", "custom-unknown"]}, "gemini"),
        )
        with mock.patch.object(steer_cli.shutil, "which", return_value="/usr/bin/hc"):
            for payload, want in cases:
                run, _ = self._runner(payload, 0)
                self.assertEqual(steer_cli.detect_agent_provider(env, runner=run), want, payload)

        # Without hc (or when hc fails), ANTIGRAVITY_AGENT / ANTIGRAVITY_CONVERSATION_ID falls back to gemini.
        run_fail, _ = self._runner({}, rc=1)
        with mock.patch.object(steer_cli.shutil, "which", return_value=None):
            self.assertEqual(steer_cli.detect_agent_provider(_clean_env(ANTIGRAVITY_AGENT="1"), runner=run_fail), "gemini")
            self.assertEqual(
                steer_cli.detect_agent_provider(_clean_env(ANTIGRAVITY_CONVERSATION_ID="conv-1"), runner=run_fail),
                "gemini",
            )
        with mock.patch.object(steer_cli.shutil, "which", return_value="/usr/bin/hc"):
            self.assertEqual(steer_cli.detect_agent_provider(env, runner=run_fail), "gemini")

        # Explicit STEER_PROVIDER=none suppresses even when ANTIGRAVITY_AGENT is set.
        self.assertEqual(
            steer_cli.detect_agent_provider(_clean_env(STEER_PROVIDER="none", ANTIGRAVITY_AGENT="1"), runner=run_fail),
            "",
        )


class ProviderStampTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "desk.db"

    def _cli(self, argv, env):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out), redirect_stderr(err):
            rc = steer_cli.main(argv, override_user=steer_cli.OPERATOR_USERNAME,
                                snapshot_base_dir=Path(self.tmp.name), herdr_app_home=None)
        return rc, out.getvalue(), err.getvalue()

    def test_ask_and_ack_send_stamp_provider_without_any_flag(self) -> None:
        rc, out, err = self._cli(["ask", "--subject", "Pick a cache", "--body", "Two options.",
                                  "--context", "## Facts\n- Load: 2k rps reads\n- Budget: one small node", "--opt", "A:Redis|rec",
                                  "--opt", "B:Memcached", "--owner", "ops", "--db", str(self.db_path), "--send", "--json"],
                                 _clean_env(STEER_PROVIDER="gemini"))
        self.assertEqual(rc, 0, err)
        code = json.loads(out)["delivery"]["result"]["code"]
        rc, _, err = self._cli(["ack", code, "Looking into it now", "--owner", "ops", "--db", str(self.db_path), "--send"],
                               _clean_env(CODEX_SANDBOX="1"))
        self.assertEqual(rc, 0, err)
        d = desk_d.DeskDaemon(self.db_path)
        try:
            self.assertEqual(d.conn.execute("SELECT provider FROM items WHERE code = ?", (code,)).fetchone()[0], "gemini")
            ack = json.loads(d.conn.execute("SELECT value FROM meta WHERE key = ?", (f"waiting_ack:{code}",)).fetchone()[0])
        finally:
            d.close()
        self.assertEqual(ack["provider"], "codex")

    def test_dry_run_and_out_carry_no_provider(self) -> None:
        out_path = Path(self.tmp.name) / "card.json"
        rc, _, err = self._cli(["notice", "--subject", "FYI", "--body", "Done.", "--out", str(out_path), "--dry-run"],
                               _clean_env(STEER_PROVIDER="claude"))
        self.assertEqual(rc, 0, err)
        self.assertNotIn("provider", json.loads(out_path.read_text()))


class SchemaAndStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "desk.db"

    def test_old_database_gains_nullable_columns_idempotently(self) -> None:
        d = desk_d.DeskDaemon(self.db_path)
        code = d.create_item(owner="ops", body="Old card", subject="Old")["code"]
        d.close()
        conn = sqlite3.connect(self.db_path)
        for col in ("provider", "decision_intent", "target_provider"):
            conn.execute(f"ALTER TABLE items DROP COLUMN {col}")
        conn.commit()
        conn.close()
        for _ in range(2):  # reopening twice is a no-op the second time
            conn = desk_d.open_db(self.db_path)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
            row = conn.execute("SELECT provider, decision_intent, target_provider FROM items WHERE code = ?", (code,)).fetchone()
            conn.close()
            self.assertLessEqual({"provider", "decision_intent", "target_provider"}, cols)
            self.assertEqual(tuple(row), ("", "", ""))

    def test_create_item_and_ack_keep_only_allowlisted_providers(self) -> None:
        d = desk_d.DeskDaemon(self.db_path)
        try:
            good = d.create_item(owner="ops", body="b", subject="s", provider="Codex")["code"]
            bad = d.create_item(owner="ops", body="b", subject="t", provider="<script>")["code"]
            d.ack_item(owner="ops", code=good, status_text="On it", provider="nope")
            rows = dict(d.conn.execute("SELECT code, provider FROM items").fetchall())
            ack = json.loads(d.conn.execute("SELECT value FROM meta WHERE key = ?", (f"waiting_ack:{good}",)).fetchone()[0])
        finally:
            d.close()
        self.assertEqual(rows[good], "codex")
        self.assertEqual(rows[bad], "")
        self.assertNotIn("provider", ack)

    def test_validators(self) -> None:
        self.assertEqual(desk_d.validate_decision_intent(None), "")
        self.assertEqual(desk_d.validate_decision_intent("stress_test"), "stress_test")
        self.assertEqual(desk_d.validate_target_provider("all"), "all")
        for bad in ("STRESS_TEST", "second-opinion", 3, ["visual"]):
            with self.assertRaises(ValueError):
                desk_d.validate_decision_intent(bad)
        for bad in ("gpt", "Claude", 1):
            with self.assertRaises(ValueError):
                desk_d.validate_target_provider(bad)


class ReviewHookSkillTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.skills = Path(self.tmp.name) / "skills"
        for slug in ("adversarial-review", "catch-up"):
            (self.skills / slug).mkdir(parents=True)
            (self.skills / slug / "SKILL.md").write_text(f"---\nname: {slug}\ndescription: x.\n---\n\nBody\n", encoding="utf-8")

    def _rows(self, **over):
        row = {"owner": "ops", "id": "stress-test", "kind": "routine", "skill": "adversarial-review", "enabled": True,
               "status": "on-demand", "trigger": "on-demand"}
        row.update(over)
        return [row]

    def test_custom_on_demand_hook_resolves(self) -> None:
        got = system_status.resolve_workspace_hook_skill("ops", "stress-test", routines=self._rows(), skills_dir=self.skills)
        self.assertEqual(got, "adversarial-review")

    def test_fails_closed(self) -> None:
        res = system_status.resolve_workspace_hook_skill
        self.assertIsNone(res("ops", "evil-hook", routines=self._rows(id="evil-hook"), skills_dir=self.skills))
        self.assertIsNone(res("ops", "../stress-test", routines=self._rows(), skills_dir=self.skills))
        self.assertIsNone(res("ops", "stress-test", routines=self._rows(trigger="schedule"), skills_dir=self.skills))
        self.assertIsNone(res("ops", "stress-test", routines=self._rows(enabled=False), skills_dir=self.skills))
        self.assertIsNone(res("ops", "stress-test", routines=self._rows(skill="missing-skill"), skills_dir=self.skills))
        self.assertIsNone(res("ops", "second-opinion", routines=self._rows(), skills_dir=self.skills))
        self.assertIsNone(res("ops", "stress-test", routines=self._rows(owner="product"), skills_dir=self.skills))

    def test_catchup_wrapper_unchanged(self) -> None:
        rows = [{"owner": "ops", "id": "catch-up", "kind": "routine", "skill": "catch-up", "enabled": True, "trigger": "schedule"}]
        self.assertEqual(system_status.resolve_workspace_catchup_skill("ops", routines=rows, skills_dir=self.skills), "catch-up")
        self.assertEqual(system_status.WORKSPACE_HOOK_IDS, ("catch-up", "second-opinion", "stress-test"))


class DecideIntentApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "desk.db"
        self.now = [dt.datetime(2026, 12, 6, 15, 0, tzinfo=dt.timezone.utc)]

    def _app(self, *, hook_skill: bool = False) -> deck_pwa.DeckApp:
        cfg = json.loads(json.dumps(steer_config.DEFAULT_STARTER_CONFIG))
        skills = self.root / "skills"
        if hook_skill:
            (skills / "adversarial-review").mkdir(parents=True, exist_ok=True)
            (skills / "adversarial-review" / "SKILL.md").write_text(
                "---\nname: adversarial-review\ndescription: Attack the rec.\n---\n\n# Review\n", encoding="utf-8")
            toml = self.root / "routines.toml"
            toml.write_text('[routine.stress-test]\nmode = "routine"\nskill = "adversarial-review"\ntrigger = "on-demand"\n',
                            encoding="utf-8")
            cfg["runtime"]["routines"] = [{"owner": "ops", "config": str(toml), "db": str(self.root / "r.db"),
                                           "skills_dir": str(skills)}]
        return deck_pwa.DeckApp(db_path=self.db_path, token=TOKEN, dry_run_deliveries=True,
                                config=steer_config.validate_config(cfg),
                                skills_dir=skills if hook_skill else None, now_fn=lambda: self.now[0])

    def _serve(self, app) -> str:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = ThreadingHTTPServer(("127.0.0.1", port), deck_pwa.make_handler(app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{port}"

    def _post(self, base: str, path: str, body: dict, *, headers: dict | None = None):
        req_headers = {"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers=req_headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def _card(self, provider: str, parent: str = "") -> str:
        d = desk_d.DeskDaemon(self.db_path, now_fn=lambda: self.now[0])
        try:
            return d.create_item(owner="ops", subject="Cache?", body="Pick one.", provider=provider,
                                 options=[{"key": "A", "label": "Redis", "recommended": True}, {"key": "B", "label": "Memcached"}],
                                 parent_code=parent or None)["code"]
        finally:
            d.close()

    def _row(self, code: str) -> sqlite3.Row:
        d = desk_d.DeskDaemon(self.db_path)
        try:
            row = d.conn.execute("SELECT * FROM items WHERE code = ?", (code,)).fetchone()
            prompt = d.conn.execute("SELECT prompt_text FROM deliveries d JOIN items i ON i.id = d.item_id "
                                    "WHERE i.code = ? ORDER BY d.id", (code,)).fetchall()
            return row, " ".join(r[0] for r in prompt)
        finally:
            d.close()

    def _thread_item(self, code: str) -> dict:
        d = desk_d.DeskDaemon(self.db_path)
        try:
            raw = dict(d.conn.execute("SELECT * FROM items WHERE code = ?", (code,)).fetchone())
            return deck_views.attach_thread(d, deck_views.serialize_item(raw))
        finally:
            d.close()

    def test_invalid_intent_or_target_is_400_and_writes_nothing(self) -> None:
        app = self._app()
        base = self._serve(app)
        code = self._card("gemini")
        for extra in ({"intent": "hack"}, {"intent": "second_opinion", "target_provider": "gpt"},
                      {"intent": "visual", "target_provider": "claude"}, {"intent": ["visual"]},
                      {"intent": "stress_test", "decision": "option"}):
            body = {"code": code, "decision": "steer", "note": "x", **extra}
            status, data = self._post(base, "/api/decide", body)
            self.assertEqual(status, 400, (extra, data))
        row, prompt = self._row(code)
        self.assertEqual(row["status"], "open")
        self.assertEqual(prompt, "")

    def test_three_family_rotation_and_clean_reply_text(self) -> None:
        app = self._app()
        base = self._serve(app)
        draft = self._card("gemini")
        status, data = self._post(base, "/api/decide", {"code": draft, "decision": "steer", "note": "",
                                                         "intent": "second_opinion", "target_provider": "auto"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["target_provider"], "claude")  # Stage 0: not the family that wrote the card
        row, prompt = self._row(draft)
        self.assertEqual(row["reply_text"], "steer: 2nd opinion (Claude)")
        self.assertEqual((row["decision_intent"], row["target_provider"]), ("second_opinion", "claude"))
        self.assertIn("2nd opinion: run an independent pass on a Claude model", prompt)
        self.assertIn(f"--parent {draft}", prompt)

        second = self._card("claude", parent=draft)
        item = self._thread_item(second)
        parent_entry = next(e for e in item["thread"] if e["code"] == draft)
        self.assertEqual((parent_entry["decision_intent"], parent_entry["provider"]), ("second_opinion", "gemini"))
        self.assertEqual(parent_entry["target_provider"], "claude")
        self.assertEqual(next(e for e in item["thread"] if e["code"] == second)["parent_code"], draft)

        status, data = self._post(base, "/api/decide", {"code": second, "decision": "steer", "note": "check rollback",
                                                         "intent": "stress_test"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["target_provider"], "codex")  # Stage 1: the family not yet seen on the chain
        row, prompt = self._row(second)
        self.assertEqual(row["reply_text"], "steer: Stress-test (Codex) — check rollback")
        self.assertIn("Stress-test: have a Codex model", prompt)
        self.assertIn("this holds", prompt)

    def test_all_three_and_workspace_hook_skill(self) -> None:
        app = self._app(hook_skill=True)
        base = self._serve(app)
        code = self._card("codex")
        status, data = self._post(base, "/api/decide", {"code": code, "decision": "steer", "intent": "stress_test",
                                                         "target_provider": "all"})
        self.assertEqual(status, 200, data)
        row, prompt = self._row(code)
        self.assertEqual(row["reply_text"], "steer: Stress-test (all 3)")
        self.assertIn("Review hook `stress-test`: use the workspace `adversarial-review` skill (SKILL.md)", prompt)
        self.assertIn("Claude, Codex and Gemini independently", prompt)
        self.assertNotIn(str(self.root), prompt)
        # The 2nd opinion hook is not configured: built-in rubric.
        other = self._card("claude")
        self._post(base, "/api/decide", {"code": other, "decision": "steer", "intent": "second_opinion"})
        _, prompt2 = self._row(other)
        self.assertIn("2nd opinion: run an independent pass on a Codex model", prompt2)

    def test_undo_clears_intent_so_stage_never_advances(self) -> None:
        app = self._app()
        base = self._serve(app)
        code = self._card("gemini")
        status, data = self._post(base, "/api/decide", {"code": code, "decision": "steer", "intent": "second_opinion",
                                                         "target_provider": "codex", "delay_seconds": 6})
        self.assertEqual(status, 200, data)
        status, _ = self._post(base, "/api/undo", {"code": code, "decision_id": data["decision_id"]})
        self.assertEqual(status, 200)
        row, prompt = self._row(code)
        self.assertEqual((row["status"], row["decision_intent"], row["target_provider"]), ("open", "", ""))
        self.assertEqual(prompt, "")
        child = self._card("claude", parent=code)
        item = self._thread_item(child)
        self.assertNotIn("decision_intent", next(e for e in item["thread"] if e["code"] == code))
        # The server's own default ignores the undone tap too: still Stage 0 for the child.
        d = desk_d.DeskDaemon(self.db_path)
        try:
            chain = d._review_chain_in_tx(d.conn.execute("SELECT * FROM items WHERE code = ?", (child,)).fetchone())
        finally:
            d.close()
        self.assertEqual([r["code"] for r in chain], [child, code])
        self.assertEqual(desk_d.default_review_provider(chain, "stress_test"), "codex")

    def test_plain_intents_store_without_target(self) -> None:
        app = self._app()
        base = self._serve(app)
        code = self._card("claude")
        status, data = self._post(base, "/api/decide", {"code": code, "decision": "option", "note": "A: Redis",
                                                         "intent": "decision"})
        self.assertEqual(status, 200, data)
        row, prompt = self._row(code)
        self.assertEqual((row["reply_text"], row["decision_intent"], row["target_provider"]), ("A: Redis", "decision", ""))
        self.assertNotIn("Review hook", prompt)
        item = self._thread_item(self._card("codex", parent=code))
        entry = next(e for e in item["thread"] if e["code"] == code)
        self.assertEqual(entry["decision_intent"], "decision")
        self.assertTrue(entry["has_options"])
        self.assertNotIn("target_provider", entry)

    def test_pre_upgrade_idempotency_replay_returns_recorded_response_and_rejects_intent_mismatch(self) -> None:
        app = self._app()
        base = self._serve(app)
        code = self._card("gemini")
        idem_key = "legacy-decide-replay-key-0001"
        legacy_hash = desk_d.compute_idempotency_request_hash(
            "/api/decide",
            {
                "code": code,
                "decision": "steer",
                "note": "use Redis",
                "expected_revision": None,
                "links": [],
                "attachments": [],
            },
        )
        recorded = {"ok": True, "code": code, "decision": "steer", "decision_id": "dec-legacy-1"}
        d = desk_d.DeskDaemon(self.db_path, now_fn=lambda: self.now[0])
        try:
            with d.conn:
                d.conn.execute(
                    "INSERT INTO client_idempotency(endpoint, idempotency_key, request_hash, status_code, response_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ("/api/decide", idem_key, legacy_hash, 200, json.dumps(recorded), desk_d.iso_utc(self.now[0])),
                )
        finally:
            d.close()

        # Replaying the exact pre-upgrade request (without intent/target_provider) returns 200 with recorded payload.
        status, data = self._post(
            base,
            "/api/decide",
            {"code": code, "decision": "steer", "note": "use Redis"},
            headers={"X-Idempotency-Key": idem_key},
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data, recorded)
        row, prompt = self._row(code)
        self.assertEqual((row["status"], prompt), ("open", ""))

        # Replaying with a non-empty intent or target_provider under the same key still conflicts (409).
        for extra in (
            {"intent": "second_opinion"},
            {"intent": "second_opinion", "target_provider": "claude"},
        ):
            st_c, body_c = self._post(
                base,
                "/api/decide",
                {"code": code, "decision": "steer", "note": "use Redis", **extra},
                headers={"X-Idempotency-Key": idem_key},
            )
            self.assertEqual(st_c, 409, (extra, body_c))


class WorkingProviderTests(unittest.TestCase):
    def test_ack_then_review_target_then_writer(self) -> None:
        wp = deck_views.working_provider
        self.assertEqual(wp({"card_provider": "gemini", "waiting_ack": {"provider": "codex"}}), "codex")
        self.assertEqual(wp({"card_provider": "gemini", "decision_intent": "second_opinion", "target_provider": "claude",
                             "waiting_ack": None}), "claude")
        self.assertEqual(wp({"card_provider": "gemini", "decision_intent": "second_opinion", "target_provider": "all"}), "gemini")
        self.assertEqual(wp({"card_provider": "gemini", "decision_intent": "freshness", "target_provider": "claude"}), "gemini")
        row = {"card_provider": "<b>", "decision_intent": "x", "target_provider": "y"}
        self.assertIsNone(wp(row))
        self.assertEqual(row, {}, "raw columns never reach the client")


if __name__ == "__main__":
    unittest.main()
