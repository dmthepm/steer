#!/usr/bin/env python3
"""HS322 Routine Inspector: enriched zero-leak routine fields, the confined SKILL.md reader, and
GET /api/routine/<owner>/<id> (auth, validation, 404s, symlink/FIFO/hard-link refusal, truncation)."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import demo_mode
import steer_config
import system_status

TOKEN = "tok-hs322-routine-inspector-0123456789"
NOW = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc).timestamp()

ROUTINES_TOML = """
[routine.steer-daily-release]
schedule = "0 3 * * *"
timezone = "America/Los_Angeles"
mode = "routine"
skill = "daily-release"
preflight = ["/usr/bin/env", "python3", "/srv/private/bin/collect_merged.py", "--token", "SECRET_VALUE"]
template = "claude-writer"
max_minutes = 30
cwd = "/srv/private/work"
prompt = "secret prompt text"

[routine.midnight-architect]
schedule = "0 0 * * *"
timezone = "UTC"
mode = "routine"
skill = "architect"
owner = "app"
template = "Bad Template!"
max_minutes = 99999

[routine.oss-pulse]
schedule = "*/30 * * * *"
mode = "watch"
command = "/srv/private/bin/pulse --api-key PRIVATE_TOKEN"
on_change = true
owner = "Not A Slug"

[routine.quiet-check]
schedule = "0 8 * * *"
mode = "watch"
command = ["/srv/private/bin/check.sh", "--verbose"]
on_change = "yes"
max_minutes = true

[routine.weird-script]
schedule = "0 9 * * *"
mode = "routine"
skill = "architect"
preflight = ["/srv/private/bin/has space.py"]
"""

SKILL_TEXT = """---
name: daily-release
description: >
  Drafts the daily release card
  from merged PRs.
owner: "ignored"
---

# Daily release

- Read `merged.json`
- Ask **once**\x07 per day
<script>alert(1)</script>
"""


def _routine_db(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE routines (id TEXT PRIMARY KEY, next_run_at TEXT, last_run_at TEXT, status TEXT)")
    conn.execute("INSERT INTO routines VALUES (?, ?, ?, ?)", ("steer-daily-release", "2026-12-06T19:25:00Z", "2026-12-05T11:00:00Z", "done"))
    conn.commit()
    conn.close()
    return path


class RoutineFieldTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        (self.root / "routines.toml").write_text(ROUTINES_TOML, encoding="utf-8")
        self.cfg = {"runtime": {"routines": [{"owner": "ops", "config": str(self.root / "routines.toml"),
                                               "db": str(_routine_db(self.root / "state.db"))}]}}

    def test_new_display_fields_are_slugs_or_basenames_only(self) -> None:
        out = system_status.collect_routines(self.cfg, now=NOW)
        by = {r["id"]: r for r in out}
        rel = by["steer-daily-release"]
        self.assertEqual((rel["owner"], rel["kind"], rel["has_preflight"], rel["script_name"], rel["template"], rel["max_minutes"]),
                         ("ops", "cli_skill", True, "collect_merged.py", "claude-writer", 30))
        arch = by["midnight-architect"]
        self.assertEqual((arch["owner"], arch["kind"], arch["template"], arch["max_minutes"], arch["script_name"]),
                         ("app", "skill", "", None, ""), "per-routine owner slug wins; bad template / bounds drop")
        pulse = by["oss-pulse"]
        self.assertEqual((pulse["owner"], pulse["kind"], pulse["script_name"], pulse["on_change"]),
                         ("ops", "watch", "pulse", True), "invalid per-routine owner falls back to the source owner")
        quiet = by["quiet-check"]
        self.assertEqual((quiet["script_name"], quiet["on_change"], quiet["max_minutes"]), ("check.sh", False, None))
        self.assertEqual(by["weird-script"]["script_name"], "", "a basename outside the strict pattern is dropped")
        blob = json.dumps(out)
        for leak in ("/srv/private", "/usr/bin", "SECRET_VALUE", "--token", "PRIVATE_TOKEN", "--api-key", "--verbose",
                     "secret prompt", "python3", str(self.root), "Bad Template", "Not A Slug"):
            self.assertNotIn(leak, blob)

    def test_script_name_rules(self) -> None:
        f = system_status.routine_script_name
        self.assertEqual(f(["python3", "-u", "/a/b/run_it.py", "--x"]), "run_it.py")
        self.assertEqual(f("bash /opt/x/deploy.sh now"), "deploy.sh")
        self.assertEqual(f(["/opt/tools/collector", "--flag"]), "collector")
        self.assertEqual(f(["--only-flag.py"]), "", "a flag is never a script name")
        self.assertEqual(f(["../../etc/passwd"]), "passwd")
        self.assertEqual(f(["/x/.hidden"]), "")
        self.assertEqual(f(["/x/" + "a" * 70 + ".py"]), "")
        self.assertEqual(f(None), "")
        self.assertEqual(f([5, None]), "")
        self.assertEqual(f({"cmd": "x"}), "")


class SkillReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.skills = self.root / "skills"
        (self.skills / "daily-release").mkdir(parents=True)
        (self.skills / "daily-release" / "SKILL.md").write_text(SKILL_TEXT, encoding="utf-8")
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "SKILL.md").write_text("OUTSIDE-SECRET", encoding="utf-8")

    def test_reads_frontmatter_and_clean_body(self) -> None:
        got = system_status.read_skill_md(self.skills, "daily-release")
        self.assertEqual(got["skill_status"], "ok")
        self.assertEqual(got["skill_description"], "Drafts the daily release card from merged PRs.")
        self.assertFalse(got["skill_truncated"])
        self.assertTrue(got["skill_markdown"].startswith("# Daily release"))
        self.assertNotIn("\x07", got["skill_markdown"])
        self.assertNotIn("description:", got["skill_markdown"])
        # Raw text only: escaping is the browser renderer's job, so the markup survives as text.
        self.assertIn("<script>alert(1)</script>", got["skill_markdown"])

    def test_no_frontmatter_and_unclosed_frontmatter(self) -> None:
        self.assertEqual(system_status.parse_skill_md("# Title\nbody"), {"description": "", "body": "# Title\nbody"})
        self.assertEqual(system_status.parse_skill_md("---\nname: x\n# never closed"),
                         {"description": "", "body": "---\nname: x\n# never closed"})
        self.assertEqual(system_status.parse_skill_md("﻿---\r\ndescription: 'quoted'\r\n---\r\nhi\r\n"),
                         {"description": "quoted", "body": "hi"})

    def _unavailable(self, skills_dir: Path, skill: str) -> None:
        got = system_status.read_skill_md(skills_dir, skill)
        self.assertEqual(got, {"skill_status": "unavailable", "skill_markdown": None, "skill_description": "",
                               "skill_truncated": False})

    def test_symlinked_skill_md_is_refused_unread(self) -> None:
        d = self.skills / "linked-file"
        d.mkdir()
        os.symlink(self.outside / "SKILL.md", d / "SKILL.md")
        self._unavailable(self.skills, "linked-file")

    def test_symlinked_skill_dir_is_refused(self) -> None:
        os.symlink(self.outside, self.skills / "linked-dir")
        self._unavailable(self.skills, "linked-dir")

    def test_hard_link_fifo_directory_and_missing_are_refused(self) -> None:
        hl = self.skills / "hard-link"
        hl.mkdir()
        os.link(self.outside / "SKILL.md", hl / "SKILL.md")
        self._unavailable(self.skills, "hard-link")
        fifo = self.skills / "fifo"
        fifo.mkdir()
        os.mkfifo(fifo / "SKILL.md")
        self._unavailable(self.skills, "fifo")  # must not block on open
        dir_md = self.skills / "dir-md"
        (dir_md / "SKILL.md").mkdir(parents=True)
        self._unavailable(self.skills, "dir-md")
        self._unavailable(self.skills, "missing")
        self._unavailable(self.root / "no-such-root", "daily-release")

    def test_traversal_slugs_never_reach_the_filesystem(self) -> None:
        for bad in ("../outside", "..", ".", "daily-release/../../outside", "/etc", "Daily-Release", "", "a" * 65):
            self._unavailable(self.skills, bad)

    def test_oversized_skill_truncates_at_32_kib(self) -> None:
        big = self.skills / "big"
        big.mkdir()
        (big / "SKILL.md").write_text("# Big\n" + "x" * 40000, encoding="utf-8")
        got = system_status.read_skill_md(self.skills, "big")
        self.assertEqual(got["skill_status"], "ok")
        self.assertTrue(got["skill_truncated"])
        self.assertLessEqual(len(got["skill_markdown"].encode("utf-8")), system_status.SKILL_MD_MAX_BYTES)
        exact = self.skills / "exact"
        exact.mkdir()
        (exact / "SKILL.md").write_bytes(b"y" * system_status.SKILL_MD_MAX_BYTES)
        self.assertFalse(system_status.read_skill_md(self.skills, "exact")["skill_truncated"])

    def test_symlinked_root_is_refused(self) -> None:
        link_root = self.root / "skills-link"
        os.symlink(self.skills, link_root)
        self._unavailable(link_root, "daily-release")

    def test_multi_root_skills_dirs_skips_symlinks_and_isolates_owners(self) -> None:
        # Root 1 has a symlinked skill dir (like ~/.agents/skills/<skill> -> repo); root 2 has the real dir.
        real_repo_skills = self.root / "repo-skills"
        real_skill = real_repo_skills / "linked-dir"
        real_skill.mkdir(parents=True)
        (real_skill / "SKILL.md").write_text("---\ndescription: Real routine\n---\n\n# Real\nBody.\n", encoding="utf-8")
        os.symlink(real_skill, self.skills / "linked-dir")
        # Single root still refuses the symlink unread.
        self._unavailable(self.skills, "linked-dir")
        # Ordered roots skip the symlink in root 1 and read the real regular file in root 2.
        got = system_status.read_skill_md([self.skills, real_repo_skills], "linked-dir")
        self.assertEqual(got["skill_status"], "ok")
        self.assertEqual(got["skill_description"], "Real routine")
        self.assertIn("# Real", got["skill_markdown"])
        # Per-owner runtime.routines[].skills_dirs scopes to that owner only.
        cfg = {
            "runtime": {
                "skills_dir": str(self.skills),
                "routines": [
                    {"owner": "ops", "skills_dirs": [str(real_repo_skills)]},
                ],
            }
        }
        self.assertEqual(system_status.routine_skills_dirs(cfg, "ops"), [real_repo_skills, self.skills])
        self.assertEqual(system_status.routine_skills_dirs(cfg, "other"), [self.skills])
        # Symlink inside real_repo_skills is still refused even when listed in skills_dirs.
        os.symlink(self.outside, real_repo_skills / "bad-link")
        self.assertEqual(system_status.read_skill_md([real_repo_skills, self.skills], "bad-link")["skill_status"], "unavailable")

    def test_loaded_profile_preserves_skills_dirs_end_to_end_and_stays_server_only(self) -> None:
        real_repo_skills = self.root / "repo-skills"
        real_skill = real_repo_skills / "daily-release"
        real_skill.mkdir(parents=True)
        (real_skill / "SKILL.md").write_text(SKILL_TEXT, encoding="utf-8")
        # Default skills root holds a symlink to the repo skill (mimicking ~/.agents/skills/<skill>).
        default_root = self.root / "default-skills"
        default_root.mkdir()
        os.symlink(real_skill, default_root / "daily-release")
        (self.root / "routines.toml").write_text(ROUTINES_TOML, encoding="utf-8")
        db_path = _routine_db(self.root / "state.db")
        profile = self.root / "steer.profile.json"
        profile.write_text(
            json.dumps({
                "schema": "steer-config.v1",
                "workspaces": [{"id": "ops", "label": "Ops", "letter": "O"}, {"id": "app", "label": "App", "letter": "A"}],
                "runtime": {
                    "skills_dir": str(default_root),
                    "skills_dirs": [str(default_root)],
                    "routines": [
                        {
                            "owner": "ops",
                            "config": str(self.root / "routines.toml"),
                            "db": str(db_path),
                            "skills_dirs": [str(real_repo_skills), str(default_root)],
                        }
                    ],
                },
            }),
            encoding="utf-8",
        )
        profile.chmod(0o600)
        loaded = steer_config.load_steer_config(config_path=profile)
        self.assertEqual(loaded["runtime"]["skills_dirs"], [str(default_root)])
        self.assertEqual(loaded["runtime"]["routines"][0]["skills_dirs"], [str(real_repo_skills), str(default_root)])
        # Server-only: client config payload never exposes skills_dirs or routine paths.
        pub = json.dumps(steer_config.client_config_payload(loaded))
        self.assertNotIn("repo-skills", pub)
        self.assertNotIn("skills_dirs", pub)
        # End-to-end routine_detail uses validated loaded config to read the real SKILL.md.
        detail = system_status.routine_detail("ops", "steer-daily-release", cfg=loaded, now=NOW)
        self.assertIsNotNone(detail)
        self.assertEqual(detail["skill_status"], "ok")
        self.assertIn("# Daily release", detail["skill_markdown"])
        # Invalid skills_dirs values are rejected by validate_config.
        for bad in (
            {"runtime": {"skills_dirs": "not-a-list"}},
            {"runtime": {"skills_dirs": [""]}},
            {"runtime": {"skills_dirs": [f"/p/{i}" for i in range(9)]}},
            {"runtime": {"routines": [{"owner": "ops", "config": "/a", "db": "/b", "skills_dirs": ["bad\npath"]}]}},
            {"runtime": {"routines": [{"owner": "ops", "config": "/a", "db": "/b", "skills_dir": ""}]}},
        ):
            with self.assertRaises(ValueError):
                steer_config.validate_config({"schema": "steer-config.v1", "workspaces": [{"id": "ops", "label": "Ops", "letter": "O"}], **bad})

    def test_default_skills_dir(self) -> None:
        self.assertEqual(system_status.default_skills_dir({"runtime": {}}), Path.home() / ".agents" / "skills")
        self.assertEqual(system_status.default_skills_dir({"runtime": {"skills_dir": str(self.skills)}}), self.skills)
        raw = json.loads(json.dumps(steer_config.DEFAULT_STARTER_CONFIG))
        raw["runtime"]["skills_dir"] = "/srv/private/skills"
        cfg = steer_config.validate_config(raw)
        self.assertEqual(cfg["runtime"]["skills_dir"], "/srv/private/skills")
        self.assertNotIn("/srv/private", json.dumps(steer_config.client_config_payload(cfg)))
        raw["runtime"]["skills_dir"] = "bad\npath"
        with self.assertRaises(ValueError):
            steer_config.validate_config(raw)


class RoutineEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        (self.root / "routines.toml").write_text(ROUTINES_TOML, encoding="utf-8")
        self.skills = self.root / "skills"
        (self.skills / "daily-release").mkdir(parents=True)
        (self.skills / "daily-release" / "SKILL.md").write_text(SKILL_TEXT, encoding="utf-8")
        (self.root / "outside").mkdir()
        (self.root / "outside" / "SKILL.md").write_text("OUTSIDE-SECRET", encoding="utf-8")
        os.symlink(self.root / "outside", self.skills / "architect")
        raw = json.loads(json.dumps(steer_config.DEFAULT_STARTER_CONFIG))
        raw["runtime"]["routines"] = [{"owner": "ops", "config": str(self.root / "routines.toml"),
                                       "db": str(_routine_db(self.root / "state.db"))}]
        self.app = deck_pwa.DeckApp(db_path=self.root / "desk.db", token=TOKEN, dry_run_deliveries=True,
                                    config=steer_config.validate_config(raw), skills_dir=self.skills)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(self.app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{srv.server_address[1]}"

    def _get(self, path: str, token: str = TOKEN):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        req = urllib.request.Request(self.base + path, headers=headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def test_skill_routine_returns_parsed_skill(self) -> None:
        status, body = self._get("/api/routine/ops/steer-daily-release")
        self.assertEqual(status, 200)
        self.assertEqual((body["id"], body["owner"], body["kind"], body["script_name"]),
                         ("steer-daily-release", "ops", "cli_skill", "collect_merged.py"))
        self.assertEqual(body["skill_status"], "ok")
        self.assertEqual(body["skill_description"], "Drafts the daily release card from merged PRs.")
        self.assertTrue(body["skill_markdown"].startswith("# Daily release"))
        blob = json.dumps(body)
        for leak in (str(self.root), str(self.skills), "/srv/private", "SECRET_VALUE", "secret prompt"):
            self.assertNotIn(leak, blob)

    def test_watch_returns_metadata_without_instructions(self) -> None:
        status, body = self._get("/api/routine/ops/oss-pulse")
        self.assertEqual(status, 200)
        self.assertEqual((body["kind"], body["script_name"], body["on_change"], body["schedule"]),
                         ("watch", "pulse", True, "*/30 * * * *"))
        self.assertIsNone(body["skill_markdown"])
        self.assertEqual(body["skill_status"], "none")

    def test_symlinked_skill_dir_is_unavailable_and_never_read(self) -> None:
        status, body = self._get("/api/routine/app/midnight-architect")
        self.assertEqual(status, 200)
        self.assertEqual((body["skill_status"], body["skill_markdown"]), ("unavailable", None))
        self.assertNotIn("OUTSIDE-SECRET", json.dumps(body))

    def test_unknown_routine_and_wrong_owner_are_404(self) -> None:
        self.assertEqual(self._get("/api/routine/ops/nope")[0], 404)
        self.assertEqual(self._get("/api/routine/app/steer-daily-release")[0], 404, "owner must match exactly")
        self.assertEqual(self._get("/api/routine/ops/midnight-architect")[0], 404)

    def test_bad_references_are_400(self) -> None:
        for bad in ("/api/routine/ops", "/api/routine/ops/a/b", "/api/routine/OPS/steer-daily-release",
                    "/api/routine/ops/..", "/api/routine/ops/%2e%2e", "/api/routine/ops/..%2Fetc",
                    "/api/routine/ops/" + "a" * 65, "/api/routine//steer-daily-release", "/api/routine/ops/"):
            status, body = self._get(bad)
            self.assertEqual(status, 400, bad)
            self.assertEqual(body, {"error": "invalid routine"})

    def test_unauthenticated_is_401(self) -> None:
        status, body = self._get("/api/routine/ops/steer-daily-release", token="")
        self.assertEqual((status, body), (401, {"error": "unauthorized"}))
        self.assertEqual(self._get("/api/routine/ops/steer-daily-release", token="wrong")[0], 401)


class DemoRoutineTests(unittest.TestCase):
    def test_demo_has_three_kinds_across_workspaces_and_readable_skills(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "demo.db"
            demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
            app = deck_pwa.DeckApp(db_path=db_path, demo_mode=True,
                                   config=steer_config.load_steer_config(use_starter_only=True))
            routines = app._demo_system_status()["routines"]
            self.assertEqual({r["kind"] for r in routines}, {"cli_skill", "skill", "watch"})
            self.assertGreaterEqual(len({r["owner"] for r in routines}), 2)
            ws = {w["id"] for w in app.config["workspaces"]}
            self.assertTrue(all(r["owner"] in ws for r in routines), "demo inline Steer targets real workspaces")
            keys = {"id", "owner", "mode", "schedule", "timezone", "skill", "enabled", "expires", "status", "next_run_at",
                    "last_run_at", "kind", "has_preflight", "script_name", "template", "on_change", "max_minutes",
                    "trigger", "trigger_label", "title", "source", "summary", "snapshot_stale"}
            self.assertTrue(all(set(r) == keys for r in routines), "demo rows match the collect_routines() shape")
            self.assertTrue(all(isinstance(r["title"], str) and r["title"] for r in routines), "demo routines carry plain-English titles")
            on_demand = {(r["owner"], r["id"]): r for r in routines if r["trigger"] == "on-demand"}
            self.assertEqual(set(on_demand), {("product", "catch-up"), ("ops", "catch-up")})
            for (own, rid), row in on_demand.items():
                self.assertEqual(row["schedule"], "")
                self.assertIsNone(row["next_run_at"])
                self.assertEqual(row["trigger_label"], "Catch me up button")
                detail = app.get_routine_detail(own, rid)
                self.assertEqual(detail["trigger"], "on-demand")
                self.assertEqual(detail["trigger_label"], "Catch me up button")
                self.assertEqual(detail["skill_status"], "ok")
                self.assertIn("# Workspace catch-up", detail["skill_markdown"])
            for r in routines:
                if r["source"] == "snapshot":  # HS431: never reads SKILL.md across accounts
                    detail = app.get_routine_detail(r["owner"], r["id"])
                    self.assertEqual((detail["skill_status"], detail["skill_markdown"]), ("snapshot", None))
                    self.assertEqual(detail["skill_description"], r["summary"])
                    continue
                if r["kind"] == "watch":
                    self.assertIsNone(app.get_routine_detail(r["owner"], r["id"])["skill_markdown"])
                    continue
                detail = app.get_routine_detail(r["owner"], r["id"])
                self.assertEqual(detail["skill_status"], "ok", r["id"])
                self.assertTrue(detail["skill_description"])
            self.assertIsNone(app.get_routine_detail("ops", "missing"))


class OnDemandPlaybookTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.skills = self.root / "skills"
        (self.skills / "catch-up").mkdir(parents=True)
        (self.skills / "catch-up" / "SKILL.md").write_text(
            "---\nname: catch-up\ndescription: Workspace catch-up rollup.\n---\n\n# Catch up\nCheck open PRs.\n",
            encoding="utf-8",
        )
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "SKILL.md").write_text("SECRET-OUTSIDE", encoding="utf-8")
        os.symlink(self.outside, self.skills / "linked-catchup")
        self.toml = self.root / "routines.toml"
        self.toml.write_text(
            """
[routine.catch-up]
mode = "routine"
skill = "catch-up"
trigger = "on-demand"
trigger_label = "Catch me up button"
timezone = "America/Los_Angeles"
template = "claude-writer"

[routine.alias-catchup]
owner = "product"
mode = "routine"
skill = "catch-up"
schedule = "0 3 * * *"
trigger = "catchup-button"

[routine.bad-trigger]
mode = "routine"
skill = "catch-up"
schedule = "0 4 * * *"
trigger = "webhook"
trigger_label = "/srv/private/secret"

[routine.bad-label]
mode = "routine"
skill = "linked-catchup"
trigger = "on-demand"
trigger_label = "/srv/private/<script>alert(1)</script>"

[routine.scheduled-default]
mode = "routine"
skill = "catch-up"
schedule = "0 8 * * *"
timezone = "UTC"
""",
            encoding="utf-8",
        )
        conn = sqlite3.connect(self.root / "state.db")
        conn.execute("CREATE TABLE routines (id TEXT PRIMARY KEY, next_run_at TEXT, last_run_at TEXT, status TEXT)")
        conn.execute("INSERT INTO routines VALUES (?, ?, ?, ?)",
                     ("alias-catchup", "2026-12-07T11:00:00Z", "2026-12-06T09:00:00Z", "done"))
        conn.commit()
        conn.close()
        self.cfg = {
            "runtime": {
                "routines": [{
                    "owner": "ops",
                    "config": str(self.toml),
                    "db": str(self.root / "state.db"),
                    "skills_dir": str(self.skills),
                }],
            }
        }

    def test_on_demand_parsing_allowlist_and_zero_leak(self) -> None:
        out = system_status.collect_routines(self.cfg, now=NOW)
        by = {(r["owner"], r["id"]): r for r in out}

        cu = by[("ops", "catch-up")]
        self.assertEqual((cu["trigger"], cu["trigger_label"], cu["schedule"], cu["status"]),
                         ("on-demand", "Catch me up button", "", "on-demand"))
        self.assertIsNone(cu["next_run_at"])

        alias = by[("product", "alias-catchup")]
        self.assertEqual((alias["trigger"], alias["trigger_label"], alias["schedule"], alias["status"]),
                         ("on-demand", "Catch me up button", "", "done"))
        self.assertIsNone(alias["next_run_at"], "on-demand entries never expose a scheduled next_run_at")
        self.assertEqual(alias["last_run_at"], "2026-12-06T09:00:00Z")

        bad_t = by[("ops", "bad-trigger")]
        self.assertEqual((bad_t["trigger"], bad_t["trigger_label"], bad_t["schedule"]),
                         ("schedule", "", "0 4 * * *"))

        bad_l = by[("ops", "bad-label")]
        self.assertEqual((bad_l["trigger"], bad_l["trigger_label"], bad_l["schedule"]),
                         ("on-demand", "", ""))

        sched = by[("ops", "scheduled-default")]
        self.assertEqual((sched["trigger"], sched["trigger_label"], sched["schedule"], sched["status"]),
                         ("schedule", "", "0 8 * * *", "pending"))

        blob = json.dumps(out)
        for leak in ("/srv/private", "<script>", "webhook", str(self.root)):
            self.assertNotIn(leak, blob)

    def test_on_demand_routine_detail_reads_skill_md_and_refuses_symlinks(self) -> None:
        detail = system_status.routine_detail("ops", "catch-up", cfg=self.cfg, now=NOW)
        self.assertIsNotNone(detail)
        self.assertEqual((detail["trigger"], detail["trigger_label"], detail["skill_status"]),
                         ("on-demand", "Catch me up button", "ok"))
        self.assertIn("# Catch up", detail["skill_markdown"])
        self.assertNotIn(str(self.root), json.dumps(detail))

        linked = system_status.routine_detail("ops", "bad-label", cfg=self.cfg, now=NOW)
        self.assertIsNotNone(linked)
        self.assertEqual((linked["trigger"], linked["skill_status"], linked["skill_markdown"]),
                         ("on-demand", "unavailable", None))
        self.assertNotIn("SECRET-OUTSIDE", json.dumps(linked))

    def test_custom_title_sanitization_and_fallback(self) -> None:
        title_toml = self.root / "titles.toml"
        title_toml.write_text(
            """
[routine.good-title]
title = "  Review yesterday's merged PRs for drift  "
mode = "routine"
skill = "catch-up"
schedule = "0 0 * * *"

[routine.no-title]
mode = "routine"
skill = "catch-up"
schedule = "0 8 * * *"

[routine.html-title]
title = "Check <b>builds</b>"
mode = "routine"
skill = "catch-up"
schedule = "0 8 * * *"

[routine.path-title]
title = "Inspect /srv/private/repo daily"
mode = "routine"
skill = "catch-up"
schedule = "0 8 * * *"

[routine.secret-title]
title = "Check token=SECRET_ABC_12345"
mode = "routine"
skill = "catch-up"
schedule = "0 8 * * *"

[routine.long-title]
title = "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
mode = "routine"
skill = "catch-up"
schedule = "0 8 * * *"
""",
            encoding="utf-8",
        )
        cfg = {"runtime": {"routines": [{"owner": "ops", "config": str(title_toml), "db": str(self.root / "missing.db"),
                                         "skills_dir": str(self.skills)}]}}
        by = {r["id"]: r for r in system_status.collect_routines(cfg, now=NOW)}
        self.assertEqual(by["good-title"]["title"], "Review yesterday's merged PRs for drift")
        for rid in ("no-title", "html-title", "path-title", "secret-title", "long-title"):
            self.assertEqual(by[rid]["title"], "", f"{rid} must fail closed to empty title")
        detail = system_status.routine_detail("ops", "good-title", cfg=cfg, now=NOW)
        self.assertEqual(detail["title"], "Review yesterday's merged PRs for drift")
        blob = json.dumps(list(by.values()))
        for leak in ("<b>", "/srv/private", "SECRET_ABC"):
            self.assertNotIn(leak, blob)


if __name__ == "__main__":
    unittest.main()
