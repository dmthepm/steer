#!/usr/bin/env python3
"""`steer doctor --phase agents`: read-only tool, skill and receipt drift, and the agent-currency Playbook guard."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_currency as ac
import desk_d
import preset_runner
import steer_cli
import steer_config
import steer_presets
import steer_setup

COMMIT = "a" * 40
OTHER = "b" * 40
NOW = 1_800_000_000.0


def _skill(root: Path, name: str, body: str = "# Skill\n\nDo the thing.\n") -> Path:
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: test\n---\n{body}")
    return folder


class CurrencyBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.repo = self.root / "repo"
        self.opt = self.root / "opt"
        self.shared = self.root / "share" / "steer" / "current"
        for folder in (self.home, self.repo / "skills", self.opt / "bin", self.opt / "mise/installs"):
            folder.mkdir(parents=True)
        (self.repo / "VERSION").write_text(COMMIT + "\n")
        _skill(self.repo / "skills", "steer-card")
        _skill(self.repo / "skills", "steer-visual")
        self.which: dict = {}
        self.ran: list = []
        self.settings: dict = {"skill_dirs": [".agents/skills", ".claude/skills"], "shared_bin_dir": str(self.opt / "bin")}
        self.workspaces = [{"id": "ops", "kind": "system"}, {"id": "shop", "kind": "workspace"}]

    def cfg(self) -> dict:
        return {"local_owner": "ops", "workspaces": self.workspaces,
                "runtime": {"agent_currency": ac.validate_settings(self.settings)}}

    def env(self) -> steer_setup.Env:
        def run(argv, **_kw):
            self.ran.append(list(argv))
            if argv[-1] == "--version":
                return SimpleNamespace(returncode=0, stdout="tool 9.9.9\n", stderr="")
            return SimpleNamespace(returncode=1, stdout="", stderr="")

        paths = steer_setup.Paths(home=self.home, state_dir=self.home / ".local/state/desk", repo_dir=self.repo)
        return steer_setup.Env(paths=paths, which=lambda name: self.which.get(name), run=run,
                               shared_release_dir=self.shared)

    def install(self, base: Path, tool: str, version: str) -> str:
        target = base / "mise/installs" / tool / version / tool
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("#!/bin/sh\n")
        return str(target)

    def collect(self, **kw) -> dict:
        with mock.patch.object(ac, "_username", return_value="operator"), \
                mock.patch.object(ac, "_account_home", side_effect=lambda n: {"shop-agent": self.root / "shop-home"}.get(n)):
            return ac.collect(self.cfg(), self.env(), now=NOW, **kw)

    def kinds(self, report: dict) -> dict:
        return report["drift"]["by_kind"]

    def publish_shared(self, commit: str = COMMIT, card_body: str | None = None) -> None:
        self.shared.mkdir(parents=True)
        (self.shared / "VERSION").write_text(commit + "\n")
        _skill(self.shared / "skills", "steer-card", *([card_body] if card_body else []))
        digest = steer_setup.shared_release_content_sha256(self.shared)
        (self.shared / "CONTENT-SHA256").write_text(digest + "\n")


class SettingsTests(unittest.TestCase):
    def test_accepts_known_keys_and_rejects_the_rest(self) -> None:
        clean = ac.validate_settings({"operator_pins": " ~/pins/config.toml ", "skill_dirs": [".agents/skills"],
                                      "retired_skills": ["herdr"], "pin_names": {"hc": "github:herdrdev/herdr-core"}})
        self.assertEqual(clean["operator_pins"], "~/pins/config.toml")
        for bad in ({"nope": 1}, {"operator_pins": ""}, {"shared_pins": "a\nb"}, {"skill_dirs": ["/abs"]},
                    {"skill_dirs": ["../up"]}, {"skill_dirs": []}, {"retired_skills": ["Bad Name"]},
                    {"pin_names": {"unknown-tool": "x"}}, "text"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ac.validate_settings(bad)

    def test_config_validates_the_block_and_defaults_stay_untouched(self) -> None:
        raw = steer_config.load_steer_config(use_starter_only=True)
        self.assertNotIn("agent_currency", raw["runtime"])
        doc = {"workspaces": [{"id": "ops", "letter": "O"}], "runtime": {"agent_currency": {"steer_pin": "~/pin"}}}
        self.assertEqual(steer_config.validate_config(doc)["runtime"]["agent_currency"], {"steer_pin": "~/pin"})
        doc["runtime"]["agent_currency"] = {"bogus": True}
        with self.assertRaises(ValueError):
            steer_config.validate_config(doc)

    def test_shared_bin_dir_defaults_to_the_trusted_root(self) -> None:
        got = ac.settings({"runtime": {"trusted_root_prefix": "/opt/tools/"}})
        self.assertEqual(got["shared_bin_dir"], "/opt/tools/bin")
        self.assertEqual(got["retired_skills"], ["herdr"])


class PinTests(CurrencyBase):
    def test_reads_mise_config_and_lock(self) -> None:
        config = self.root / "config.toml"
        config.write_text('[tools]\nclaude = "2.1.321"\n"npm:cf" = "1.0.0-beta.20"\nnode = { version = "26.12.1" }\n')
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "0.173.0"\nbackend = "aqua:openai/codex"\n\n[[tools."npm:wrangler"]]\nversion = "4.152.0"\n')
        self.assertEqual(ac.read_pins(config), ({"claude": "2.1.321", "npm:cf": "1.0.0-beta.20", "node": "26.12.1"}, ""))
        self.assertEqual(ac.read_pins(lock), ({"codex": "0.173.0", "npm:wrangler": "4.152.0"}, ""))
        self.assertEqual(ac.read_pins(self.root / "missing.toml"), ({}, "unreadable"))
        config.write_text("not = [toml")
        self.assertEqual(ac.read_pins(config)[1], "not valid TOML")

    def test_tool_rows_compare_the_resolved_binary_with_its_pin(self) -> None:
        pins = self.root / "config.toml"
        pins.write_text('[tools]\nclaude = "2.1.321"\ncodex = "0.173.0"\n"npm:cf" = "1.0.0"\n')
        self.settings["operator_pins"] = str(pins)
        self.which = {"claude": self.install(self.home, "claude", "2.1.334"),
                      "codex": self.install(self.home, "codex", "0.173.0~aube~abc123"),
                      "hc": str(self.home / "hc")}
        (self.home / "hc").write_text("bin")
        tools = {t["tool"]: t for t in self.collect()["accounts"][0]["tools"]}
        self.assertEqual((tools["claude"]["version"], tools["claude"]["pin"], tools["claude"]["status"]), ("2.1.334", "2.1.321", "drift"))
        self.assertEqual((tools["codex"]["version"], tools["codex"]["status"]), ("0.173.0", "ok"))
        # No install path to read the version from: ask the binary, read-only.
        self.assertEqual((tools["hc"]["version"], tools["hc"]["status"]), ("9.9.9", "unpinned"))
        self.assertEqual(tools["cf"]["status"], "missing")
        self.assertEqual(tools["wrangler"]["status"], "absent")
        self.assertIn([str(self.home / "hc"), "--version"], self.ran)

    def test_report_shows_home_as_tilde(self) -> None:
        self.which = {"claude": self.install(self.home, "claude", "1.2.3")}
        report = self.collect()
        self.assertNotIn(str(self.home), json.dumps(report))
        self.assertTrue(report["accounts"][0]["tools"][0]["path"].startswith("~/"))


class SkillTests(CurrencyBase):
    def test_unreceipted_receipted_modified_and_stale_copies(self) -> None:
        skills = self.home / ".agents/skills"
        card = _skill(skills, "steer-card")
        _skill(skills, "steer-visual", "# Changed\n")
        report = self.collect()
        by_skill = {s["skill"]: s for s in report["accounts"][0]["skills"]}
        self.assertEqual((by_skill["steer-card"]["state"], by_skill["steer-card"]["receipt"]), ("current", "none"))
        self.assertEqual(by_skill["steer-visual"]["state"], "stale")
        self.assertEqual(self.kinds(report), {"skill-stale": 1, "skill-unreceipted": 2})

        receipts = skills / ac.RECEIPT_DIRNAME
        receipts.mkdir()
        digest = steer_setup._skill_tree_sha256(card)
        (receipts / "steer-card.json").write_text(json.dumps(
            {"schema": ac.RECEIPT_SCHEMA, "skill": "steer-card", "tree_sha256": digest}))
        (receipts / "steer-visual.json").write_text(json.dumps(
            {"schema": ac.RECEIPT_SCHEMA, "skill": "steer-visual", "tree_sha256": "0" * 64}))
        report = self.collect()
        by_skill = {s["skill"]: s for s in report["accounts"][0]["skills"]}
        self.assertEqual(by_skill["steer-card"]["receipt"], "ok")
        self.assertEqual(by_skill["steer-visual"]["receipt"], "modified")
        self.assertEqual(self.kinds(report), {"skill-modified": 1, "skill-stale": 1})

        (receipts / "steer-card.json").write_text("{not json")
        self.assertEqual(self.kinds(self.collect())["skill-unreceipted"], 1)

    def test_a_copy_reached_through_several_dirs_is_one_finding(self) -> None:
        _skill(self.home / ".agents/skills", "steer-card")
        (self.home / ".claude/skills").mkdir(parents=True)
        (self.home / ".claude/skills/steer-card").symlink_to("../../.agents/skills/steer-card")
        report = self.collect()
        skills = report["accounts"][0]["skills"]
        self.assertEqual(len(skills), 1)
        self.assertEqual(skills[0]["via"], ["~/.agents/skills", "~/.claude/skills"])
        self.assertEqual(self.kinds(report), {"skill-unreceipted": 1})

    def test_link_into_the_shared_release_needs_no_receipt(self) -> None:
        self.publish_shared()
        (self.home / ".agents/skills").mkdir(parents=True)
        (self.home / ".agents/skills/steer-card").symlink_to(self.shared / "skills/steer-card")
        report = self.collect()
        skill = report["accounts"][0]["skills"][0]
        self.assertEqual((skill["provenance"], skill["receipt"], skill["state"]), ("shared-release", "managed", "current"))
        self.assertEqual(report["drift"]["total"], 0)
        self.assertTrue(report["shared_release"]["matches_install"])

    def test_backups_retired_skills_versions_and_home_paths(self) -> None:
        skills = self.home / ".agents/skills"
        card = _skill(skills, "steer-card")
        (card / "SKILL.md.bak-20261201").write_text("old")
        (card / "references").mkdir()
        (card / "references/backup-2026").mkdir()
        _skill(skills, "steer-card.bak")
        _skill(skills, "herdr")
        _skill(skills, "backup-restore", "A real skill whose name starts with backup.\n")
        mac_home = "/Users" + "/someone"  # built at run time: the repo's leak guard forbids a literal home path
        _skill(skills, "vendor", f"## Our setup\n\nPinned to cf 1.0.0-beta.14 and wrangler 4.148.0.\nConfig is at {mac_home}/.config/tool.\nLoopback 127.0.0.1 is not a version.\n")
        report = self.collect()
        kinds = self.kinds(report)
        self.assertEqual(kinds["skill-backup"], 3)
        self.assertEqual(kinds["skill-retired"], 1)
        self.assertEqual(kinds["skill-states-version"], 1)
        self.assertEqual(kinds["skill-states-home-path"], 1)
        findings = {f["kind"]: f for f in report["accounts"][0]["findings"]}
        self.assertIn("1.0.0-beta.14", findings["skill-states-version"]["detail"])
        self.assertIn("(2 in all)", findings["skill-states-version"]["detail"])
        self.assertNotIn("someone", json.dumps(report))
        self.assertNotIn("backup-restore", json.dumps([f for f in report["accounts"][0]["findings"] if f["kind"] == "skill-backup"]))

    def test_statement_scan_ignores_placeholders_and_addresses(self) -> None:
        path = self.root / "SKILL.md"
        path.write_text("Never put /home/<user>/... or /Users/... in a card.\nListen on 127.0.0.1:8787.\nPython 3.11 is fine.\n")
        self.assertEqual(ac.scan_statements(path), {"readable": True, "versions": [], "home_paths": []})
        path.write_text("Use v2.1.309 here.\nSee " + "/home" + "/alex/notes.\n")
        got = ac.scan_statements(path)
        self.assertEqual(got["versions"], [{"line": 1, "version": "2.1.309"}])
        self.assertEqual(got["home_paths"], [2])

    def test_collect_writes_nothing(self) -> None:
        _skill(self.home / ".agents/skills", "steer-card")
        self.publish_shared(OTHER)

        def snapshot() -> list:
            return sorted((str(p), p.stat().st_mtime_ns) for p in self.root.rglob("*"))

        before = snapshot()
        self.collect(all_accounts=True)
        self.assertEqual(snapshot(), before)


class AccountTests(CurrencyBase):
    def test_other_accounts_use_shared_tools_and_unreadable_homes_are_not_guessed(self) -> None:
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "0.173.0"\n\n[[tools.claude]]\nversion = "2.1.321"\n')
        self.settings["shared_pins"] = str(lock)
        for tool, version in (("codex", "0.173.0"), ("claude", "2.1.309")):
            (self.opt / "bin" / tool).symlink_to(self.install(self.opt, tool, version))
        shop = self.root / "shop-home"
        shop.mkdir()
        os.chmod(shop, 0)
        self.addCleanup(os.chmod, shop, 0o700)
        report = self.collect(all_accounts=True)
        self.assertEqual([a["account"] for a in report["accounts"]], ["operator", "shop-agent"])
        account = report["accounts"][1]
        tools = {t["tool"]: t for t in account["tools"]}
        self.assertEqual((tools["codex"]["status"], tools["claude"]["status"]), ("ok", "drift"))
        self.assertFalse(account["home_readable"])
        self.assertIsNone(account["skills"])
        self.assertEqual([f["needs"] for f in account["findings"]], ["sudo"])
        self.assertEqual(report["drift"]["unverified_accounts"], 1)
        rows = {c["id"]: c["status"] for c in ac.checks_for(report)}
        self.assertEqual((rows["shop-agent.tools"], rows["shop-agent.skills"]), ("warn", "skip"))
        # A shared binary is never executed to learn its version.
        self.assertFalse([argv for argv in self.ran if argv[-1] == "--version"])

    def test_readable_other_home_is_scanned_and_missing_accounts_are_skipped(self) -> None:
        self.workspaces.append({"id": "ghost", "kind": "workspace"})
        _skill(self.root / "shop-home/.agents/skills", "steer-card")
        report = self.collect(all_accounts=True)
        self.assertEqual([a["account"] for a in report["accounts"]], ["operator", "shop-agent"])
        self.assertEqual(report["accounts"][1]["skills"][0]["path"], "~shop-agent/.agents/skills/steer-card")
        self.assertEqual([a["account"] for a in self.collect()["accounts"]], ["operator"])

    def test_stale_shared_release_is_one_root_finding(self) -> None:
        self.publish_shared(OTHER, card_body="# Old card\n")
        report = self.collect(all_accounts=True)
        shared = report["shared_release"]
        self.assertEqual((shared["matches_install"], shared["intact"], shared["stale_skills"]), (False, True, ["steer-card"]))
        self.assertEqual([f["kind"] for f in report["shared_findings"]], ["shared-release-stale"])
        self.assertEqual(report["drift"]["needs_sudo"], 1)
        # Counted once for the release, yet each account that runs the old shared Steer still shows it.
        rows = {c["id"]: c for c in ac.checks_for(report)}
        self.assertEqual(rows["shop-agent.tools"]["status"], "warn")
        self.assertIn("(shared, counted once)", rows["shop-agent.tools"]["detail"])
        self.assertIn(f"shared release {OTHER[:12]} is not this Steer's {COMMIT[:12]}", report["shared_findings"][0]["detail"])
        # Same commit but different skill bytes is said as that, not as a version mismatch.
        (self.shared / "VERSION").write_text(COMMIT + "\n")
        detail = self.collect()["shared_findings"][-1]["detail"]
        self.assertIn("is the right commit, but its skills are not this Steer's; stale skills: steer-card", detail)
        (self.shared / "skills/steer-card/SKILL.md").write_text("tampered")
        self.assertIn("shared-release-unverified", self.kinds(self.collect()))

    def test_steer_pin_decides_whether_the_shared_release_is_current(self) -> None:
        self.publish_shared(OTHER)
        pin = self.root / "STEER-PIN"
        pin.write_text(OTHER + "\n")
        self.settings["steer_pin"] = str(pin)
        self.assertTrue(self.collect()["shared_release"]["matches_install"])


class DoctorPhaseTests(CurrencyBase):
    def run_cli(self, *argv: str):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(steer_setup, "env_from_args", return_value=self.env()), \
                mock.patch.object(steer_config, "load_steer_config", return_value=self.cfg()), \
                mock.patch.object(ac, "_username", return_value="operator"), \
                redirect_stdout(out), redirect_stderr(err):
            rc = steer_cli.main(list(argv), override_user=steer_cli.OPERATOR_USERNAME)
        return rc, out.getvalue(), err.getvalue()

    def test_clean_is_exit_zero_and_drift_is_exit_one(self) -> None:
        rc, out, _ = self.run_cli("doctor", "--phase", "agents", "--json")
        doc = json.loads(out)
        self.assertEqual((rc, doc["verdict"], doc["ok"], doc["agents"]["schema"]), (0, "pass", True, ac.SCHEMA))
        _skill(self.home / ".agents/skills", "steer-card", "# Edited\n")
        rc, out, _ = self.run_cli("doctor", "--phase", "agents", "--json")
        doc = json.loads(out)
        self.assertEqual((rc, doc["verdict"], doc["ok"]), (1, "drift", False))
        self.assertEqual(doc["agents"]["drift"]["by_kind"], {"skill-stale": 1, "skill-unreceipted": 1})
        rc, out, _ = self.run_cli("doctor", "--phase", "agents")
        self.assertEqual(rc, 1)
        self.assertIn("Result: DRIFT · 2 drift", out)
        self.assertIn("WARN  operator.skills", out)

    def test_agents_is_opt_in_and_never_part_of_phase_all(self) -> None:
        self.assertNotIn(steer_setup.AGENTS_PHASE, steer_setup.PHASES)
        args = steer_cli.build_parser().parse_args(["doctor", "--phase", "agents", "--all"])
        self.assertEqual((args.phase, args.all), ("agents", True))
        with mock.patch.object(ac, "run_doctor", side_effect=AssertionError("agents phase ran")):
            res = steer_setup.run_doctor(SimpleNamespace(phase="preflight", all=False, port=None, url=None), self.env())
        self.assertEqual(list(res["phases"]), ["preflight"])

    def test_unreadable_config_is_reported_not_raised(self) -> None:
        with mock.patch.object(steer_config, "load_steer_config",
                               side_effect=[ValueError("bad config"), steer_config.validate_config(
                                   {"workspaces": [{"id": "ops", "letter": "O"}]})]), \
                mock.patch.object(ac, "_username", return_value="operator"):
            res = ac.run_doctor(SimpleNamespace(all=False), self.env())
        self.assertEqual((res["verdict"], res["phases"]["agents"][0]["id"]), ("drift", "config"))


class GuardTests(CurrencyBase):
    def setUp(self) -> None:
        super().setUp()
        self.db = self.root / "desk.db"
        self.daemon = desk_d.DeskDaemon(self.db)
        self.addCleanup(self.daemon.close)
        self.config = steer_config.load_steer_config(use_starter_only=True)
        self.config["runtime"]["agent_currency"] = ac.validate_settings(self.settings)
        self.config["runtime"]["snapshot_dir"] = str(self.root / "snap")
        (self.root / "snap/product").mkdir(parents=True)

    def guard(self, now: float = NOW) -> str:
        with mock.patch.object(ac, "_username", return_value="operator"), \
                mock.patch.object(ac, "_account_home", return_value=None), redirect_stderr(io.StringIO()):
            return ac.run_guard(self.config, db_path=self.db, now=now, env=self.env())

    def cards(self) -> list:
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute("SELECT kind, topic_key, subject, status FROM items ORDER BY id").fetchall()

    def test_clean_run_is_quiet_and_sends_nothing(self) -> None:
        (self.home / ".local/state/desk").mkdir(parents=True)
        self.assertEqual(self.guard(), "quiet")
        self.assertEqual(self.cards(), [])
        self.assertEqual(list((self.home / ".local/state/desk").iterdir()), [])
        self.assertEqual(list((self.root / "snap/product").iterdir()), [])

    def test_note_clears_when_drift_is_gone(self) -> None:
        state = self.home / ".local/state/desk"
        state.mkdir(parents=True)
        card = _skill(self.home / ".agents/skills", "steer-card", "# Edited\n")
        self.assertEqual(self.guard(), "checked")
        self.assertTrue(ac.read_note(state / ac.NOTE_FILENAME)["summary"])
        (card / "SKILL.md").write_bytes((self.repo / "skills/steer-card/SKILL.md").read_bytes())
        receipts = self.home / ".agents/skills" / ac.RECEIPT_DIRNAME
        receipts.mkdir()
        (receipts / "steer-card.json").write_text(json.dumps({
            "schema": ac.RECEIPT_SCHEMA, "skill": "steer-card", "tree_sha256": steer_setup._skill_tree_sha256(card)}))
        self.assertEqual(self.guard(), "quiet")
        self.assertEqual(ac.read_note(state / ac.NOTE_FILENAME)["summary"], "")

    def test_agent_fixable_drift_writes_a_note_and_no_card(self) -> None:
        _skill(self.home / ".agents/skills", "steer-card", "# Edited\n")
        (self.home / ".local/state/desk").mkdir(parents=True)
        self.assertEqual(self.guard(), "checked")
        self.assertEqual(self.cards(), [])
        note = ac.read_note(self.home / ".local/state/desk" / ac.NOTE_FILENAME)
        self.assertIn("2 drift items", note["summary"])
        self.assertLessEqual(len(note["lines"]), 5)
        shared = ac.read_note(self.root / "snap/product" / ac.NOTE_FILENAME)
        self.assertEqual(shared["digest"], note["digest"])

    def test_stale_shared_release_cards_the_operator_once_after_a_day(self) -> None:
        self.publish_shared(OTHER)
        stamp = NOW - 2 * 3600
        os.utime(self.shared, (stamp, stamp))
        os.utime(self.repo / "VERSION", (stamp, stamp))
        self.assertEqual(self.guard(), "checked")
        self.assertEqual(self.cards(), [])  # stale for two hours: no hands needed yet
        self.assertEqual(self.guard(now=NOW + 30 * 3600), "checked")
        cards = self.cards()
        self.assertEqual([(c[0], c[1], c[3]) for c in cards], [("action", ac.GUARD_TOPIC, "open")])
        self.assertEqual(self.guard(now=NOW + 54 * 3600), "checked")
        self.assertEqual(len(self.cards()), 1)  # same findings: no second card

    def test_hands_needed_filters_by_need_and_age(self) -> None:
        report = {"shared_release": {"stale_hours": 30.0}, "shared_findings": [
            {"kind": "shared-release-stale", "needs": "sudo", "key": "shared-release:version"}],
            "accounts": [{"findings": [{"kind": "tool-drift", "needs": "sudo", "key": "tool:x"},
                                       {"kind": "tool-drift", "needs": "sudo", "key": "tool:x"},
                                       {"kind": "skill-unreceipted", "needs": "agent", "key": "k"}]}]}
        self.assertEqual([f["key"] for f in ac.hands_needed(report)], ["shared-release:version", "tool:x"])
        report["shared_release"]["stale_hours"] = 3.0
        self.assertEqual([f["key"] for f in ac.hands_needed(report)], ["tool:x"])

    def test_preset_is_off_by_default_daily_and_dispatched_by_the_runner(self) -> None:
        spec = steer_presets.SPECS_BY_ID["agent-currency"]
        self.assertFalse(spec["default_enabled"])
        self.assertEqual(spec["cadence"], "Daily")
        nine = 1_796_634_000.0  # 2026-12-07 09:00:00 UTC
        with mock.patch.object(ac, "run_guard", return_value="quiet") as guard:
            self.assertEqual(preset_runner.tick(self.db, self.config, now=nine, only="agent-currency")["runs"], [])
            self.daemon.set_routine_preset("agent-currency", {"enabled": True})
            self.assertEqual(preset_runner.tick(self.db, self.config, now=nine - 60, only="agent-currency")["runs"], [])
            dry = preset_runner.tick(self.db, self.config, now=nine, only="agent-currency", dry_run=True)
            self.assertEqual([r["status"] for r in dry["runs"]], ["due"])
            guard.assert_not_called()
            run = preset_runner.tick(self.db, self.config, now=nine, only="agent-currency")
            self.assertEqual([(r["id"], r["status"]) for r in run["runs"]], [("agent-currency", "quiet")])
            self.assertEqual(preset_runner.tick(self.db, self.config, now=nine + 3600, only="agent-currency")["runs"], [])
            guard.assert_called_once()
        rows = {r["id"]: r for r in steer_presets.build_preset_views(self.daemon.conn, now_ts=nine, config=self.config)}
        self.assertEqual(rows["agent-currency"]["script_name"], "steer doctor --phase agents --all")


if __name__ == "__main__":
    unittest.main()
