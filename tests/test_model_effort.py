#!/usr/bin/env python3
"""Reasoning effort on cards (D430): recorded from what the runtime states, never guessed, shown as a small tag."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import stat
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_views
import desk_d
import inbox_sync
import steer_cli
import steer_config
import system_status

AGENT_ENV_KEYS = (
    "STEER_PROVIDER", "STEER_MODEL", "STEER_EFFORT", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_EFFORT",
    "CLAUDE_CODE_EFFORT_LEVEL", "CLAUDE_CONFIG_DIR", "CODEX_SANDBOX", "CODEX_THREAD_ID", "CODEX_SANDBOX_NETWORK_DISABLED",
    "CODEX_HOME", "GEMINI_CLI", "ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID", "HC_TERMINAL_ID", "HOME",
)


class EffortCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        # No host settings file may leak into a result.
        patcher = mock.patch.object(steer_cli, "CLAUDE_MANAGED_SETTINGS", Path(self.tmp.name) / "managed-settings.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    def env(self, **extra: str) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in AGENT_ENV_KEYS}
        env["HOME"] = str(self.home)
        env.update(extra)
        return env

    def turn(self, argv=None, *, cwd: str = "", **env: str) -> dict:
        """detect_agent_turn with an hc terminal whose foreground argv is `argv` (no hc lookup when None)."""
        info = {"foreground": {"argv": argv, "cwd": cwd}} if argv is not None else None
        e = self.env(HC_TERMINAL_ID="t14", **env) if info else self.env(**env)

        def run(cmd, **kw):
            return types.SimpleNamespace(returncode=0, stdout=json.dumps(info))

        with mock.patch.object(steer_cli.shutil, "which", return_value="/usr/bin/hc"):
            return steer_cli.detect_agent_turn(e, runner=run)

    def write(self, rel: str, text: str) -> Path:
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class LaunchArgvTests(EffortCase):
    def test_each_runtime_reads_its_own_flag(self) -> None:
        cases = (
            (["claude", "--model", "claude-opus-5-5", "--effort", "high"], ("claude", "claude-opus-5-5", "high")),
            (["claude", "--effort=xhigh", "--model=claude-opus-5-5"], ("claude", "claude-opus-5-5", "xhigh")),
            (["sh", "-c", "/opt/bin/claude --model claude-opus-5-5 --effort high --dangerously-skip-permissions"],
             ("claude", "claude-opus-5-5", "high")),
            (["agy", "--model", "claude-opus-5-5", "--effort", "max"], ("claude", "claude-opus-5-5", "max")),
            (["agy", "--model", "gemini-4-neon", "--effort", "low"], ("gemini", "gemini-4-neon", "low")),
            (["agy", "--effort", "medium"], ("agy", "", "medium")),
            (["codex", "-m", "gpt-6-sol", "-c", 'model_reasoning_effort="high"'], ("codex", "gpt-6-sol", "high")),
            (["codex", "-m", "gpt-6-sol", "--config", "model_reasoning_effort=minimal"], ("codex", "gpt-6-sol", "minimal")),
            (["codex", "--config=model_reasoning_effort='low'", "-m", "gpt-6-sol"], ("codex", "gpt-6-sol", "low")),
            (["codex", "-c", "model_reasoning_effort=low", "-c", "model_reasoning_effort=xhigh"], ("codex", "", "xhigh")),
            (["sh", "-c", "exec codex -m gpt-6-sol -c 'model_reasoning_effort=\"medium\"'"], ("codex", "gpt-6-sol", "medium")),
        )
        for argv, want in cases:
            with self.subTest(argv=argv):
                got = self.turn(argv)
                self.assertEqual((got["provider"], got["model"], got["effort"]), want)

    def test_junk_and_misplaced_flags_record_nothing(self) -> None:
        for argv in (
            ["claude", "--model", "claude-opus-5-5", "--effort", "turbo"],
            ["claude", "--model", "claude-opus-5-5", "--effort", "high;rm"],
            ["claude", "--model", "claude-opus-5-5", "--effort"],
            ["claude", "--model", "claude-opus-5-5", "--", "--effort", "high"],
            ["claude", "--model", "claude-opus-5-5", "-c", "model_reasoning_effort=high"],  # a Codex flag on Claude
            ["codex", "-m", "gpt-6-sol", "--effort", "high"],                                # a Claude flag on Codex
            ["codex", "-m", "gpt-6-sol", "-c", "model_reasoning_effort=ultra"],
            ["codex", "-m", "gpt-6-sol", "-c", "model_reasoning_summary=high"],
            ["codex", "-m", "gpt-6-sol", "-c", "model_reasoning_effort"],
            ["agy", "--model", "claude-opus-5-5", "-c", "high"],                            # agy -c is --continue
            ["sh", "-c", "echo claude --effort high"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.turn(argv)["effort"], "")

    def test_normalize_effort_allowlist(self) -> None:
        for raw, want in (("high", "high"), ('"xhigh"', "xhigh"), ("'max'", "max"), (" Medium ", "medium"),
                          ("minimal", "minimal"), ("turbo", ""), ("", ""), (None, ""), (3, ""), (["high"], ""),
                          ("high" + " " * 20, ""), ("hi gh", ""), ("auto", "")):
            with self.subTest(raw=raw):
                self.assertEqual(steer_config.normalize_effort(raw), want)
        self.assertEqual(steer_config.EFFORT_LEVELS, ("minimal", "low", "medium", "high", "xhigh", "max"))


class EnvAndConfigFallbackTests(EffortCase):
    def test_claude_live_effort_beats_launch_argv(self) -> None:
        argv = ["claude", "--model", "claude-opus-5-5", "--effort", "high"]
        self.assertEqual(self.turn(argv, CLAUDE_EFFORT="low")["effort"], "low")
        self.assertEqual(self.turn(argv, CLAUDE_CODE_EFFORT_LEVEL="max")["effort"], "max")
        self.assertEqual(self.turn(argv, CLAUDE_EFFORT="medium", CLAUDE_CODE_EFFORT_LEVEL="max")["effort"], "medium")
        self.assertEqual(self.turn(argv, CLAUDE_EFFORT="auto")["effort"], "high", "junk live value falls back to argv")
        # Without hc, Claude's own env markers name the runtime.
        self.assertEqual(self.turn(None, CLAUDECODE="1", STEER_MODEL="claude-opus-5-5", CLAUDE_EFFORT="xhigh")["effort"], "xhigh")

    def test_claude_env_is_ignored_for_other_runtimes(self) -> None:
        self.assertEqual(self.turn(["codex", "-m", "gpt-6-sol"], CLAUDE_EFFORT="max")["effort"], "")
        self.assertEqual(self.turn(["agy", "--model", "claude-opus-5-5"], CLAUDE_EFFORT="max")["effort"], "")

    def test_steer_effort_after_argv(self) -> None:
        self.assertEqual(self.turn(["claude", "--model", "claude-opus-5-5"], STEER_EFFORT="medium")["effort"], "medium")
        self.assertEqual(self.turn(["claude", "--model", "claude-opus-5-5", "--effort", "high"], STEER_EFFORT="low")["effort"], "high")
        self.assertEqual(self.turn(["agy", "--model", "gemini-4-neon"], STEER_EFFORT="Low")["effort"], "low")
        self.assertEqual(self.turn(None, STEER_PROVIDER="gemini", STEER_EFFORT="high")["effort"], "high")
        self.assertEqual(self.turn(None, STEER_PROVIDER="gemini", STEER_EFFORT="ludicrous")["effort"], "")

    def test_codex_config_profile_then_base(self) -> None:
        base = self.home / ".codex"
        self.write(".codex/config.toml", 'model = "gpt-6-sol"\nmodel_reasoning_effort = "high"\n')
        self.assertEqual(self.turn(["codex", "-m", "gpt-6-sol"])["effort"], "high")
        self.write(".codex/lane.config.toml", 'model_reasoning_effort = "medium"\n')
        self.assertEqual(self.turn(["codex", "-p", "lane"])["effort"], "medium")
        self.assertEqual(self.turn(["codex", "--profile=lane"])["effort"], "medium")
        self.assertEqual(self.turn(["codex", "-p", "missing"])["effort"], "high", "absent profile file: base config")
        self.assertEqual(self.turn(["codex", "-p", "../lane"])["effort"], "high", "a traversal profile name is not read")
        self.assertEqual(self.turn(["codex", "-p", "lane", "-c", "model_reasoning_effort=low"])["effort"], "low", "argv first")
        self.assertEqual(self.turn(["codex", "-m", "gpt-6-sol"], STEER_EFFORT="xhigh")["effort"], "xhigh", "env before config")
        other = Path(self.tmp.name) / "codex-home"
        other.mkdir()
        (other / "config.toml").write_text('model_reasoning_effort = "minimal"\n', encoding="utf-8")
        self.assertEqual(self.turn(["codex"], CODEX_HOME=str(other))["effort"], "minimal")
        (base / "config.toml").write_text('model_reasoning_effort = "turbo"\n', encoding="utf-8")
        self.assertEqual(self.turn(["codex", "-p", "missing"])["effort"], "")
        (base / "config.toml").write_text("model_reasoning_effort = [not toml\n", encoding="utf-8")
        self.assertEqual(self.turn(["codex"])["effort"], "")
        # A nested profile table is not the top-level default.
        (base / "config.toml").write_text('[profiles.x]\nmodel_reasoning_effort = "high"\n', encoding="utf-8")
        self.assertEqual(self.turn(["codex"])["effort"], "")

    def test_claude_settings_precedence(self) -> None:
        argv = ["claude", "--model", "claude-opus-5-5"]
        self.assertEqual(self.turn(argv)["effort"], "")
        self.write(".claude/settings.json", json.dumps({"effortLevel": "medium"}))
        self.assertEqual(self.turn(argv)["effort"], "medium")
        project = Path(self.tmp.name) / "proj"
        (project / ".claude").mkdir(parents=True)
        (project / ".claude" / "settings.json").write_text(json.dumps({"effortLevel": "high"}), encoding="utf-8")
        self.assertEqual(self.turn(argv, cwd=str(project))["effort"], "high")
        (project / ".claude" / "settings.local.json").write_text(json.dumps({"effortLevel": "xhigh"}), encoding="utf-8")
        self.assertEqual(self.turn(argv, cwd=str(project))["effort"], "xhigh")
        steer_cli.CLAUDE_MANAGED_SETTINGS.write_text(json.dumps({"effortLevel": "low"}), encoding="utf-8")
        self.assertEqual(self.turn(argv, cwd=str(project))["effort"], "low")
        self.assertEqual(self.turn(argv + ["--effort", "max"], cwd=str(project))["effort"], "max", "argv beats settings")
        steer_cli.CLAUDE_MANAGED_SETTINGS.write_text(json.dumps({"effortLevel": "ultra"}), encoding="utf-8")
        self.assertEqual(self.turn(argv, cwd=str(project))["effort"], "xhigh", "junk settings value is skipped")
        cfg = Path(self.tmp.name) / "claude-cfg"
        cfg.mkdir()
        (cfg / "settings.json").write_text(json.dumps({"effortLevel": "minimal"}), encoding="utf-8")
        self.assertEqual(self.turn(argv, CLAUDE_CONFIG_DIR=str(cfg))["effort"], "minimal")

    def test_no_runtime_config_for_gemini_or_agy_and_none_without_provider(self) -> None:
        self.write(".codex/config.toml", 'model_reasoning_effort = "high"\n')
        self.write(".claude/settings.json", json.dumps({"effortLevel": "high"}))
        self.assertEqual(self.turn(["agy", "--model", "gemini-4-neon"])["effort"], "")
        self.assertEqual(self.turn(None, GEMINI_CLI="1")["effort"], "")
        self.assertEqual(self.turn(None, STEER_EFFORT="high"), {"provider": "", "model": "", "effort": ""})
        self.assertEqual(self.turn(["claude", "--effort", "high"], STEER_PROVIDER="none"), {"provider": "", "model": "", "effort": ""})


class SecurityHoldTests(EffortCase):
    """Security holds on e6aa8176: launch-argv search order and the optional settings-file read."""

    def turn_info(self, info: dict, **env: str) -> dict:
        def run(cmd, **kw):
            return types.SimpleNamespace(returncode=0, stdout=json.dumps(info))

        with mock.patch.object(steer_cli.shutil, "which", return_value="/usr/bin/hc"):
            return steer_cli.detect_agent_turn(self.env(HC_TERMINAL_ID="t14", **env), runner=run)

    def test_bare_foreground_argv_does_not_hide_launch_effort(self) -> None:
        info = {"foreground": {"name": "claude", "argv": ["claude"]},
                "argv": ["claude", "--model", "claude-opus-5-5", "--effort", "high"]}
        self.assertEqual(self.turn_info(info, STEER_EFFORT="low")["effort"], "high")
        # The foreground argv still wins when it names an effort itself.
        info["foreground"]["argv"] = ["claude", "--effort", "medium"]
        self.assertEqual(self.turn_info(info, STEER_EFFORT="low")["effort"], "medium")
        # A launch argv of another runtime is never read.
        info = {"foreground": {"name": "claude", "argv": ["claude"]}, "argv": ["codex", "-c", "model_reasoning_effort=high"]}
        self.assertEqual(self.turn_info(info, STEER_EFFORT="low")["effort"], "low")

    def test_bare_foreground_argv_does_not_hide_launch_profile(self) -> None:
        self.write(".codex/config.toml", 'model_reasoning_effort = "high"\n')
        self.write(".codex/lane.config.toml", 'model_reasoning_effort = "medium"\n')
        info = {"foreground": {"name": "codex", "argv": ["codex"]}, "argv": ["codex", "-p", "lane"]}
        self.assertEqual(self.turn_info(info)["effort"], "medium")

    def _settings(self, text: str | bytes) -> Path:
        path = self.home / ".claude" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return path

    def _claude_effort(self) -> str:
        return self.turn(["claude", "--model", "claude-opus-5-5"])["effort"]

    def test_settings_baseline_is_read(self) -> None:
        self._settings(json.dumps({"effortLevel": "medium"}))
        self.assertEqual(self._claude_effort(), "medium")

    def test_unreadable_settings_omit_effort(self) -> None:
        path = self._settings(json.dumps({"effortLevel": "medium"}))
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        if os.access(path, os.R_OK):
            self.skipTest("running with read access to mode-000 files (root)")
        self.assertEqual(self._claude_effort(), "")

    def test_oversized_settings_omit_effort(self) -> None:
        cap = steer_cli.EFFORT_CONFIG_MAX_BYTES
        self._settings('{"effortLevel": "medium", "pad": "' + "x" * cap + '"}')
        self.assertEqual(self._claude_effort(), "")
        exact = '{"effortLevel": "medium", "pad": ""}'
        self._settings(exact[:-2] + "x" * (cap - len(exact)) + '"}')
        self.assertEqual(self._claude_effort(), "medium", "a file of exactly the cap is still read")

    def test_read_is_capped_whatever_stat_said(self) -> None:
        # The size is judged on the bytes read from the one descriptor, not a pathname stat that can go stale.
        self._settings('{"effortLevel": "medium", "pad": "' + "x" * (steer_cli.EFFORT_CONFIG_MAX_BYTES * 2) + '"}')
        small = types.SimpleNamespace(st_size=10, st_mode=stat.S_IFREG | 0o644)
        real_read, asked = os.read, []

        def spy(fd, n):
            asked.append(n)
            return real_read(fd, n)

        with mock.patch.object(Path, "stat", return_value=small), mock.patch.object(steer_cli.os, "read", spy):
            self.assertEqual(self._claude_effort(), "")
        self.assertLessEqual(sum(asked), steer_cli.EFFORT_CONFIG_MAX_BYTES + 1)

    def test_over_nested_settings_omit_effort(self) -> None:
        self._settings("[" * 200000 + "]" * 200000)
        self.assertEqual(self._claude_effort(), "")
        self._settings('{"effortLevel": "high", "x": ' + "[" * 100000 + "]" * 100000 + "}")
        self.assertEqual(self._claude_effort(), "")
        self.write(".codex/config.toml", "x = " + "[" * 100000 + "]" * 100000 + '\nmodel_reasoning_effort = "high"\n')
        self.assertEqual(self.turn(["codex"])["effort"], "")

    def test_effort_json_depth_boundary_and_quoted_brackets(self) -> None:
        for depth, wanted in ((steer_cli.EFFORT_JSON_MAX_DEPTH, "high"),
                              (steer_cli.EFFORT_JSON_MAX_DEPTH + 1, "")):
            with self.subTest(depth=depth):
                quoted = json.dumps('quoted " and backslash ' + chr(92) + "[" * 200)
                self._settings('{"effortLevel":"high","label":' + quoted + ',"x":'
                               + "[" * (depth - 1) + "null" + "]" * (depth - 1) + "}")
                self.assertEqual(self._claude_effort(), wanted)

    def test_symlinked_fifo_and_directory_settings_omit_effort(self) -> None:
        real = Path(self.tmp.name) / "elsewhere.json"
        real.write_text(json.dumps({"effortLevel": "max"}), encoding="utf-8")
        link = self.home / ".claude" / "settings.json"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(real)
        self.assertEqual(self._claude_effort(), "", "a symlinked settings file is not followed")
        link.unlink()
        os.mkfifo(link)
        self.assertEqual(self._claude_effort(), "", "a FIFO neither blocks nor is read")
        link.unlink()
        link.mkdir()
        self.assertEqual(self._claude_effort(), "")

    def test_bad_settings_still_allow_the_send(self) -> None:
        self._settings("[" * 200000 + "]" * 200000)
        db = Path(self.tmp.name) / "desk.db"
        out, err = io.StringIO(), io.StringIO()
        env = self.env(CLAUDECODE="1", STEER_MODEL="claude-opus-5-5")
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out), redirect_stderr(err):
            rc = steer_cli.main(["notice", "--subject", "Cache warmed", "--body", "Edge cache is warm.", "--owner", "ops",
                                 "--db", str(db), "--send", "--json"], override_user=steer_cli.OPERATOR_USERNAME,
                                snapshot_base_dir=Path(self.tmp.name), herdr_app_home=None)
        self.assertEqual(rc, 0, err.getvalue())
        code = json.loads(out.getvalue())["delivery"]["result"]["code"]
        d = desk_d.DeskDaemon(db)
        try:
            row = d.conn.execute("SELECT model, effort FROM items WHERE code = ?", (code,)).fetchone()
        finally:
            d.close()
        self.assertEqual(row[0], "claude-opus-5-5")
        self.assertFalse(row[1])


class StampAndStorageTests(EffortCase):
    def _cli(self, argv, env):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out), redirect_stderr(err):
            rc = steer_cli.main(argv, override_user=steer_cli.OPERATOR_USERNAME,
                                snapshot_base_dir=Path(self.tmp.name), herdr_app_home=None)
        return rc, out.getvalue(), err.getvalue()

    def test_send_stamps_effort_on_card_ack_and_api(self) -> None:
        db = Path(self.tmp.name) / "desk.db"
        rc, out, err = self._cli(["notice", "--subject", "Cache warmed", "--body", "Edge cache is warm.", "--owner", "ops",
                                  "--db", str(db), "--send", "--json"],
                                 self.env(CLAUDECODE="1", STEER_MODEL="claude-opus-5-5", CLAUDE_EFFORT="high"))
        self.assertEqual(rc, 0, err)
        code = json.loads(out)["delivery"]["result"]["code"]
        rc, _, err = self._cli(["ack", code, "Looking into it now", "--owner", "ops", "--db", str(db), "--send"],
                               self.env(CODEX_SANDBOX="1", STEER_MODEL="gpt-6-sol", STEER_EFFORT="xhigh"))
        self.assertEqual(rc, 0, err)
        rc, _, err = self._cli(["ack", code, "Still on it", "--owner", "ops", "--db", str(db), "--send"],
                               self.env(CODEX_SANDBOX="1", STEER_MODEL="gpt-6-sol"))
        self.assertEqual(rc, 0, err)
        d = desk_d.DeskDaemon(db)
        try:
            row = d.conn.execute("SELECT provider, model, effort FROM items WHERE code = ?", (code,)).fetchone()
            api = deck_views.serialize_item(dict(d.conn.execute("SELECT * FROM items WHERE code = ?", (code,)).fetchone()))
            ack = deck_views.load_item_waiting_ack(d.conn, code)
        finally:
            d.close()
        self.assertEqual(tuple(row), ("claude", "claude-opus-5-5", "high"))
        self.assertEqual((api["model"], api["effort"]), ("claude-opus-5-5", "high"))
        self.assertNotIn("effort", ack, "the latest ack recorded no effort")
        self.assertEqual([h.get("effort") for h in ack["history"]], ["xhigh", None])

    def test_storage_refuses_junk_and_revisions_restamp(self) -> None:
        d = desk_d.DeskDaemon(Path(self.tmp.name) / "desk.db")
        try:
            good = d.create_item(owner="ops", body="b", subject="s", provider="claude", model="claude-opus-5-5", effort="max")["code"]
            bad = d.create_item(owner="ops", body="b", subject="t", provider="claude", model="claude-opus-5-5", effort="<img>")["code"]
            d.create_item(owner="ops", kind="notice", body="v1", subject="Topic", topic_key="ops:t", model="claude-opus-5-5", effort="high")
            d.create_item(owner="ops", kind="notice", body="v2", subject="Topic", topic_key="ops:t", model="claude-opus-5-5")
            rows = dict(d.conn.execute("SELECT code, effort FROM items").fetchall())
            topic = d.conn.execute("SELECT effort, revision_count FROM items WHERE topic_key = 'ops:t'").fetchone()
            d.ack_item(owner="ops", code=good, status_text="On it", effort="turbo")
            ack = json.loads(d.conn.execute("SELECT value FROM meta WHERE key = ?", (f"waiting_ack:{good}",)).fetchone()[0])
        finally:
            d.close()
        self.assertEqual((rows[good], rows[bad]), ("max", ""))
        self.assertEqual(tuple(topic), ("", 2), "a revision restamps effort with the model")
        self.assertNotIn("effort", ack)

    def test_old_database_gains_effort_column_and_old_rows_show_none(self) -> None:
        db = Path(self.tmp.name) / "old.db"
        d = desk_d.DeskDaemon(db)
        code = d.create_item(owner="ops", body="Old card", subject="Old", provider="claude", model="claude-opus-5-5")["code"]
        d.close()
        conn = sqlite3.connect(db)
        conn.execute("ALTER TABLE items DROP COLUMN effort")
        conn.commit()
        conn.close()
        for _ in range(2):
            conn = desk_d.open_db(db)
            row = dict(conn.execute("SELECT * FROM items WHERE code = ?", (code,)).fetchone())
            conn.close()
            self.assertEqual(row["effort"], "")
        api = deck_views.serialize_item(row)
        self.assertEqual(api["model"], "claude-opus-5-5")
        self.assertNotIn("effort", api)

    def test_gate_drop_carries_effort_and_refuses_junk(self) -> None:
        local = steer_config.get_config()["local_owner"]
        biz = next(k for k in desk_d.OWNERS if k != local)
        inbox = Path(self.tmp.name) / "inbox"
        inbox.mkdir(mode=0o700)
        for n, effort in ((201, "xhigh"), (202, "turbo")):
            card_dir = inbox / f"{biz}-{n}.d"
            card_dir.mkdir(mode=0o700)
            payload = json.dumps({"kind": "notice", "subject": f"Build {n}", "body": "All checks passed.",
                                  "provider": "codex", "model": "gpt-6-sol", "effort": effort}).encode("utf-8")
            card = card_dir / "steer-card.json"
            card.write_bytes(payload)
            (inbox / f"{biz}-{n}.json").write_text(json.dumps({
                "id": f"{biz}-{n}", "business": biz, "from": f"{biz}-orchestrator", "text": "desk-card",
                "file": {"path": str(card), "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()},
            }), encoding="utf-8")
        d = desk_d.DeskDaemon(Path(self.tmp.name) / "desk.db")
        try:
            created = inbox_sync.ingest_business_card_drops(d, inbox, rejected_out=[])
            rows = {r["subject"]: (r["model"], r["effort"]) for r in d.conn.execute("SELECT subject, model, effort FROM items")}
        finally:
            d.close()
        self.assertEqual(len(created), 2)
        self.assertEqual(rows, {"Build 201": ("gpt-6-sol", "xhigh"), "Build 202": ("gpt-6-sol", "")})

    def test_clean_turn_meta_allowlists_effort(self) -> None:
        for raw, want in (("high", "high"), ("xhigh", "xhigh"), ("ultra", None), (None, None), ("", None), ({"x": 1}, None)):
            with self.subTest(raw=raw):
                out = deck_views.clean_turn_meta({"provider": "claude", "model": "claude-opus-5-5", "effort": raw}, {"effort": "stale"})
                self.assertEqual(out.get("effort"), want)


NEON_ARGV = ["agy", "--model", "gemini-4-neon-high"]


class ModelLabelTests(unittest.TestCase):
    """the server hands every surface the model and level the launch argv names, and nothing it guessed."""

    def test_send_time_provider_agrees_with_the_display_fixture(self) -> None:
        ids = json.loads((ROOT / "tests/fixtures/model_labels.json").read_text(encoding="utf-8"))["ids"]
        for row in ids:
            with self.subTest(row["model"]):
                self.assertEqual(steer_cli._provider_from_model_name(row["model"]), row["provider"])

    def fleet_row(self, detail: dict, state: str = "working", app: str = "claude") -> dict:
        rows = [{"name": "ops-lane", "term": {"address": "t20", "name": "ops-lane"}}]
        with mock.patch.object(system_status, "_hc_get_foreground", return_value=(state, app, detail)):
            return system_status._resolve_hc_rows("hc", rows, {})[0]

    def test_fleet_rows_carry_the_model_and_effort_on_the_launch_argv(self) -> None:
        cases = (
            (["claude", "--model", "claude-opus-5-6", "--effort", "high"], "claude", ("claude-opus-5-6", "high")),
            (["codex", "-m", "gpt-6-sol", "-c", "model_reasoning_effort=xhigh"], "codex", ("gpt-6-sol", "xhigh")),
            (NEON_ARGV, "agy", ("gemini-4-neon-high", None)),
            (["claude"], "claude", ("", None)),
        )
        for argv, app, want in cases:
            with self.subTest(argv):
                row = self.fleet_row({"state": "live", "foreground": {"argv": argv}}, app=app)
                self.assertEqual((row["model"], row.get("effort")), want)

    def test_a_reported_model_survives_an_argv_that_names_none(self) -> None:
        detail = {"state": "live", "foreground": {"argv": ["claude"]}, "status": {"app": "claude", "model": "claude-opus-5-6"}}
        self.assertEqual(self.fleet_row(detail)["model"], "claude-opus-5-6")
        self.assertEqual(self.fleet_row(detail, state="shell", app="bash")["model"], "", "a bare shell runs no model")
        self.assertEqual(self.fleet_row({}, state="unknown", app="")["model"], "")

    def test_a_working_row_names_the_model_its_probe_saw(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = desk_d.DeskDaemon(Path(tmp.name) / "desk.db")
        self.addCleanup(d.close)
        code = d.create_item(owner="ops", subject="Ship?", body="Ship it?", kind="question", target_agent="ops-orchestrator")["code"]
        d.conn.execute("UPDATE items SET status = 'delivered', reply_text = 'steer: yes', resolved_at = ? WHERE code = ?", (desk_d.iso_utc(), code))

        def rows(probe):
            return deck_views.load_waiting_items(d.conn, cutoff="2000-01-01T00:00:00Z", working_starts_provider=lambda targets: {t: probe for t in targets})
        self.assertEqual(rows({"agent_state": "working", "model": "gemini-4-neon-high"})[0]["agent_model"], {"model": "gemini-4-neon-high"})
        self.assertIsNone(rows({"agent_state": "working"})[0]["agent_model"])
        self.assertIsNone(rows("2026-01-01T00:00:00Z")[0]["agent_model"])


if __name__ == "__main__":
    unittest.main()
