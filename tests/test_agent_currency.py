#!/usr/bin/env python3
"""`steer doctor --phase agents`: read-only tool, skill and receipt drift, and the agent-currency Playbook guard."""

from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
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


def _public(path: Path) -> None:
    """Make path and everything in it readable by every account, whatever the umask."""
    os.chmod(path, 0o755 if path.is_dir() else 0o644)
    if path.is_dir():
        for sub in path.rglob("*"):
            if not sub.is_symlink():
                os.chmod(sub, 0o755 if sub.is_dir() else 0o644)


def _tree(root: Path) -> list:
    """Every path under root with its type, mode, size and mtime: what a read-only run must leave alone."""
    out = []
    for path in sorted(root.rglob("*")):
        st = path.lstat()
        out.append((str(path.relative_to(root)), st.st_mode, st.st_size, st.st_mtime_ns))
    return out


def _plain_umask(case: unittest.TestCase) -> None:
    """Folders a test makes are writable by their owner only, whatever umask the suite was started with.

    A note or a stamp is refused in a folder its group may write, so a 0002 umask would turn every fixture into one.
    """
    case.addCleanup(os.umask, os.umask(0o022))


class CurrencyBase(unittest.TestCase):
    def setUp(self) -> None:
        _plain_umask(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(os.path.realpath(self.tmp.name))
        # The temp root stands in for `/`: the walk that proves a peer's path is public starts here.
        os.chmod(self.root, 0o755)
        base = mock.patch.object(ac, "_PUBLIC_WALK_BASE", str(self.root), create=True)
        base.start()
        self.addCleanup(base.stop)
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
        os.chmod(target, 0o755)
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
        self.assertEqual(ac.read_pins(config), ({"claude": "2.1.321", "npm:cf": "1.0.0-beta.20", "node": "26.12.1"}, [], ""))
        self.assertEqual(ac.read_pins(lock), ({"codex": "0.173.0", "npm:wrangler": "4.152.0"}, [], ""))
        self.assertEqual(ac.read_pins(self.root / "missing.toml"), ({}, [], "unreadable"))
        config.write_text("not = [toml")
        self.assertEqual(ac.read_pins(config)[2], "not valid TOML")
        # An entry that gives no version is kept apart: it is listed, so it is not "no pin".
        config.write_text('[tools]\nclaude = "2.1.321"\ncodex = {}\nhc = []\nmb = 7\ncf = { version = 3 }\n')
        self.assertEqual(ac.read_pins(config), ({"claude": "2.1.321"}, ["cf", "codex", "hc", "mb"], ""))
        lock.write_text('[[tools.codex]]\nbackend = "aqua:openai/codex"\n')
        self.assertEqual(ac.read_pins(lock), ({}, ["codex"], ""))

    def test_a_listed_tool_with_no_version_is_not_called_unpinned(self) -> None:
        pins = self.root / "config.toml"
        self.which = {"codex": self.install(self.home, "codex", "2.0.0")}
        for scope, body in (("operator_pins", "[tools]\ncodex = {}\n"), ("operator_pins", '[tools]\n"npm:@openai/codex" = []\n'),
                            ("shared_pins", '[[tools.codex]]\nbackend = "aqua:openai/codex"\n')):
            with self.subTest(scope=scope, body=body):
                pins.write_text(body)
                self.settings = {"skill_dirs": [".agents/skills"], "shared_bin_dir": str(self.opt / "bin"), scope: str(pins)}
                report = self.collect()
                self.assertEqual(self.kinds(report), {"pin-unusable": 1})
                self.assertEqual((report["complete"], report["drift"]["unverified"]), (False, 1))
                rows = {c["id"]: c["status"] for c in ac.checks_for(report)}
                self.assertEqual(rows[f"pins.{scope.split('_')[0]}"], "warn")
        # Under the operator's pins, the installed tool itself reads "not verified", never "no pin".
        pins.write_text("[tools]\ncodex = {}\n")
        self.settings = {"skill_dirs": [".agents/skills"], "operator_pins": str(pins)}
        tools = {t["tool"]: t["status"] for t in self.collect()["accounts"][0]["tools"]}
        self.assertEqual((tools["codex"], tools["claude"]), ("unverified", "absent"))
        # A name the pin file does not list at all is still simply unpinned, and clean.
        pins.write_text('[tools]\nnode = "26.12.1"\n')
        report = self.collect()
        self.assertEqual((report["complete"], self.kinds(report)), (True, {}))
        self.assertEqual({t["tool"]: t["status"] for t in report["accounts"][0]["tools"]}["codex"], "unpinned")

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
        # No install path to read the version from: it stays unknown. The binary is never asked.
        self.assertEqual((tools["hc"]["version"], tools["hc"]["status"]), ("", "unpinned"))
        self.assertEqual(tools["cf"]["status"], "missing")
        self.assertEqual(tools["wrangler"]["status"], "absent")
        self.assertEqual(self.ran, [])

    def test_versions_come_from_the_install_and_never_from_running_it(self) -> None:
        native = self.home / ".local/share/claude/versions/2.1.340"
        native.parent.mkdir(parents=True)
        native.write_text("bin")
        package = self.home / "lib/node_modules/wrangler"
        (package / "bin").mkdir(parents=True)
        (package / "bin/wrangler.js").write_text("js")
        (package / "package.json").write_text(json.dumps({"name": "wrangler", "version": "4.152.0", "bin": {"wrangler": "bin/wrangler.js"}}))
        # A package.json that does not name the file as its bin says nothing about it.
        (self.home / "package.json").write_text(json.dumps({"name": "unrelated", "version": "7.7.7", "bin": "cli.js"}))
        (self.home / "tools").mkdir()
        (self.home / "tools/hc").write_text("bin")
        (self.home / "bin").mkdir()
        (self.home / "bin/wrangler").symlink_to(package / "bin/wrangler.js")
        self.which = {"claude": str(native), "wrangler": str(self.home / "bin/wrangler"), "hc": str(self.home / "tools/hc")}
        tools = {t["tool"]: t for t in self.collect()["accounts"][0]["tools"]}
        self.assertEqual([tools[t]["version"] for t in ("claude", "wrangler", "hc")], ["2.1.340", "4.152.0", ""])
        self.assertEqual(self.ran, [], "no program is run to learn a version or a commit")

    def test_a_checkout_commit_is_read_from_git_files_not_asked_of_git(self) -> None:
        (self.repo / "VERSION").unlink()
        git = self.repo / ".git"
        (git / "refs/heads").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n")
        (git / "refs/heads/main").write_text(COMMIT + "\n")
        self.assertEqual(self.collect()["steer"]["commit"], COMMIT)
        (git / "refs/heads/main").unlink()
        (git / "packed-refs").write_text(f"# pack-refs with: peeled fully-peeled sorted\n{OTHER} refs/heads/main\n")
        self.assertEqual(self.collect()["steer"]["commit"], OTHER)
        # A linked worktree: .git is a file that points at its own git dir, which points at the common one.
        linked = self.root / "linked"
        (git / "worktrees/w").mkdir(parents=True)
        linked.mkdir()
        (linked / ".git").write_text(f"gitdir: {git / 'worktrees/w'}\n")
        (git / "worktrees/w/HEAD").write_text("ref: refs/heads/lane\n")
        (git / "worktrees/w/commondir").write_text("../..\n")
        (git / "refs/heads/lane").write_text(COMMIT + "\n")
        self.assertEqual(ac.install_commit(linked), COMMIT)
        (git / "HEAD").write_text(OTHER + "\n")
        self.assertEqual(ac.install_commit(self.repo), OTHER)
        self.assertEqual(self.ran, [])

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

    def test_a_skill_md_that_was_not_read_is_not_counted_as_scanned(self) -> None:
        big = _skill(self.home / ".agents/skills", "house-notes")
        (big / "SKILL.md").write_bytes(b"x" * (ac.MAX_SKILL_MD_BYTES + 1))
        report = self.collect()
        account = report["accounts"][0]
        self.assertEqual(account["skill_files_scanned"], 0)
        self.assertEqual((self.kinds(report), report["complete"]), ({"scan-incomplete": 1}, False))
        self.assertIn("its contents were not read", account["findings"][0]["detail"])
        rows = {c["id"]: c["status"] for c in ac.checks_for(report)}
        self.assertEqual(rows["operator.skills"], "warn")
        # At the limit it is read and scanned like any other.
        (big / "SKILL.md").write_bytes(b"x" * ac.MAX_SKILL_MD_BYTES)
        report = self.collect()
        self.assertEqual((report["accounts"][0]["skill_files_scanned"], report["complete"]), (1, True))

    def test_an_entry_that_will_not_open_is_reported_not_passed_over(self) -> None:
        skills = self.home / ".agents/skills"
        skills.mkdir(parents=True)
        (skills / "steer-card").symlink_to(self.root / "gone")  # a link that leads nowhere
        (skills / "README.md").write_text("a plain file beside the skills is not a skill\n")
        (skills / "notes/SKILL.md").mkdir(parents=True)  # a folder where the SKILL.md should be
        report = self.collect()
        self.assertEqual((self.kinds(report), report["complete"]), ({"scan-incomplete": 2}, False))
        self.assertEqual(sorted(i["path"] for i in report["accounts"][0]["incomplete"]),
                         ["~/.agents/skills/notes/SKILL.md", "~/.agents/skills/steer-card"])

    def test_this_steers_own_skills_must_be_readable_to_compare_against(self) -> None:
        (self.repo / "skills/steer-card/extra").symlink_to(self.root)  # a link in a shipped skill: it cannot be hashed
        _skill(self.home / ".agents/skills", "steer-card")
        report = self.collect()
        # It is still one of this Steer's skills, and named as one. What is missing is a hash to compare with.
        self.assertEqual(report["steer"]["skills"], ["steer-card", "steer-visual"])
        self.assertEqual(report["accounts"][0]["skills"], [], "the operator's copy was compared with nothing")
        self.assertEqual((self.kinds(report), report["complete"]), ({"install-unverified": 1}, False))
        rows = {c["id"]: c["status"] for c in ac.checks_for(report)}
        self.assertEqual(rows["install"], "warn")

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
        # The shared binary behind its pin is one finding for everybody, not one per account that runs it.
        self.assertEqual([(f["kind"], f["needs"], f["class"]) for f in account["findings"]],
                         [("account-unverified", "agent", "unverified")])
        self.assertEqual([(f["kind"], f["subject"], f["needs"], f["class"]) for f in report["shared_findings"]],
                         [("tool-drift", "claude", "sudo", "drift")])
        self.assertEqual(report["drift"]["unverified_accounts"], 1)
        # An account that was asked for and could not be read is never part of a clean result.
        self.assertFalse(report["complete"])
        rows = {c["id"]: c["status"] for c in ac.checks_for(report)}
        self.assertEqual((rows["shop-agent.tools"], rows["shop-agent.skills"]), ("warn", "warn"))
        # Nothing is ever executed to learn a version.
        self.assertEqual(self.ran, [])

    def test_a_private_copy_first_on_path_does_not_hide_a_stale_shared_tool(self) -> None:
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "2.0.0"\n')
        config = self.root / "config.toml"
        config.write_text('[tools]\ncodex = "2.0.0"\n')
        self.settings.update(shared_pins=str(lock), operator_pins=str(config))
        (self.opt / "bin/codex").symlink_to(self.install(self.opt, "codex", "1.0.0"))
        # The operator's own copy is current and comes first on its PATH.
        self.which = {"codex": self.install(self.home, "codex", "2.0.0")}
        report = self.collect()
        own = {t["tool"]: t for t in report["accounts"][0]["tools"]}["codex"]
        self.assertEqual((own["status"], own["shared"]), ("ok", False))
        shared = {t["tool"]: t for t in report["shared_tools"]["tools"]}["codex"]
        self.assertEqual((shared["version"], shared["pin"], shared["status"]), ("1.0.0", "2.0.0", "drift"))
        self.assertEqual([(f["kind"], f["needs"], f["class"]) for f in report["shared_findings"]],
                         [("tool-drift", "sudo", "drift")])
        self.assertEqual((report["drift"]["total"], report["drift"]["needs_sudo"]), (1, 1))
        self.assertEqual(len(ac.hands_needed(report)), 1)
        rows = {c["id"]: c for c in ac.checks_for(report)}
        self.assertEqual((rows["operator.tools"]["status"], rows["shared-tools"]["status"]), ("pass", "warn"))
        self.assertIn("the shared codex 1.0.0 is not the reviewed pin 2.0.0", rows["shared-tools"]["detail"])
        # When the operator's PATH does reach the shared copy it is still one finding, not one more per account.
        self.which = {"codex": str(self.opt / "bin/codex")}
        report = self.collect()
        self.assertEqual((report["drift"]["total"], report["drift"]["needs_sudo"]), (1, 1))
        self.assertEqual([a["findings"] for a in report["accounts"]], [[]])
        self.assertEqual(self.ran, [])

    def test_shared_entries_are_classified_absent_dangling_or_unusable(self) -> None:
        lock = self.root / "mise.lock"
        lock.write_text("".join(f'[[tools.{tool}]]\nversion = "1.0.0"\n\n' for tool in ("claude", "codex", "hc", "cf", "wrangler")))
        self.settings["shared_pins"] = str(lock)
        bin_dir = self.opt / "bin"
        (bin_dir / "claude").symlink_to(self.opt / "mise/installs/claude/1.0.0/gone")  # a link that leads nowhere
        plain = Path(self.install(self.opt, "hc", "1.0.0"))
        os.chmod(plain, 0o644)  # there, and nobody can run it
        (bin_dir / "hc").symlink_to(plain)
        hidden = Path(self.install(self.opt, "cf", "1.0.0"))
        os.chmod(hidden.parent, 0o700)  # runnable, behind a folder other accounts cannot enter
        self.addCleanup(os.chmod, hidden.parent, 0o755)
        (bin_dir / "cf").symlink_to(hidden)
        (bin_dir / "wrangler").mkdir()  # a folder where the binary should be
        report = self.collect()  # codex is pinned and not in the directory at all
        self.assertEqual({t["tool"]: t["status"] for t in report["shared_tools"]["tools"]},
                         {"claude": "dangling", "codex": "missing", "hc": "unusable", "cf": "unusable",
                          "wrangler": "unusable", "mb": "absent", "steer": "absent"})
        self.assertEqual(self.kinds(report), {"shared-tool-broken": 4, "tool-missing": 1})
        self.assertEqual({f["needs"] for f in report["shared_findings"]}, {"sudo"})
        self.assertEqual(len(ac.hands_needed(report)), 5)
        rows = {c["id"]: c["status"] for c in ac.checks_for(report)}
        self.assertEqual(rows["shared-tools"], "warn")
        # A shared binary that is fine, and one whose install does not say its version.
        for name in ("claude", "hc", "cf"):
            (bin_dir / name).unlink()
        (bin_dir / "wrangler").rmdir()
        lock.write_text('[[tools.codex]]\nversion = "1.0.0"\n\n[[tools.hc]]\nversion = "1.0.0"\n')
        (bin_dir / "codex").symlink_to(self.install(self.opt, "codex", "1.0.0"))
        (bin_dir / "hc").write_text("#!/bin/sh\n")
        os.chmod(bin_dir / "hc", 0o755)
        report = self.collect()
        status = {t["tool"]: t["status"] for t in report["shared_tools"]["tools"]}
        self.assertEqual((status["codex"], status["hc"]), ("ok", "unknown"))
        self.assertEqual((self.kinds(report), report["complete"]), ({"tool-unverified": 1}, False))
        self.assertEqual(self.ran, [])

    def test_a_shared_tool_is_ok_only_if_every_account_can_walk_the_whole_way_to_it(self) -> None:
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "1.0.0"\n')
        self.settings["shared_pins"] = str(lock)
        bin_dir = self.opt / "bin"
        target = self.install(self.opt, "codex", "1.0.0")
        (bin_dir / "codex").symlink_to(target)

        def codex() -> tuple:
            report = self.collect()
            row = {t["tool"]: t for t in report["shared_tools"]["tools"]}.get("codex", {})
            return row.get("status"), self.kinds(report), [f["needs"] for f in report["shared_findings"]]

        self.assertEqual(codex(), ("ok", {}, []))
        broken = ("unusable", {"shared-tool-broken": 1}, ["sudo"])
        # The directory itself closed: one finding for it, and no entry in it is looked up at all.
        shut = (None, {"shared-tool-broken": 1}, ["sudo"])
        # Only the configured directory is closed to other accounts; where the link ends up is still open to all.
        os.chmod(bin_dir, 0o700)
        self.addCleanup(os.chmod, bin_dir, 0o755)
        self.assertEqual(codex(), shut)
        os.chmod(bin_dir, 0o755)
        # A folder above the configured directory.
        os.chmod(self.opt, 0o700)
        self.addCleanup(os.chmod, self.opt, 0o755)
        self.assertEqual(codex(), shut)
        os.chmod(self.opt, 0o755)
        # A link hop through a folder others cannot enter, ending at the same public file.
        hop = self.root / "hop"
        hop.mkdir()
        (hop / "codex").symlink_to(target)
        (bin_dir / "codex").unlink()
        (bin_dir / "codex").symlink_to(hop / "codex")
        self.assertEqual(codex(), ("ok", {}, []))
        os.chmod(hop, 0o700)
        self.addCleanup(os.chmod, hop, 0o755)
        self.assertEqual(codex(), broken)
        os.chmod(hop, 0o755)
        # The file itself: others must be able to read and run it.
        for mode in (0o750, 0o754, 0o744):
            with self.subTest(mode=oct(mode)):
                os.chmod(target, mode)
                self.assertEqual(codex(), broken)
        os.chmod(target, 0o755)
        self.assertEqual(codex(), ("ok", {}, []))
        # A directory that is not named by an absolute path is not looked for somewhere else.
        self.settings["shared_bin_dir"] = "opt/bin"
        self.assertEqual(self.kinds(self.collect()), {"shared-tools-unverified": 1})

    def test_open_to_all_means_the_owner_the_group_and_everyone_else(self) -> None:
        for mode, want, ok in ((0o755, 0o5, True), (0o555, 0o5, True), (0o745, 0o5, False), (0o705, 0o5, False),
                               (0o475, 0o5, False), (0o750, 0o5, False), (0o711, 0o1, True), (0o111, 0o1, True),
                               (0o701, 0o1, False), (0o710, 0o1, False), (0o011, 0o1, False), (0o644, 0o4, True),
                               (0o444, 0o4, True), (0o604, 0o4, False), (0o640, 0o4, False), (0o044, 0o4, False)):
            with self.subTest(mode=oct(mode), want=want):
                self.assertEqual(ac._all_may(mode, want), ok)

    def test_a_shared_tool_closed_to_its_group_or_owner_is_not_ok(self) -> None:
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "1.0.0"\n')
        self.settings["shared_pins"] = str(lock)
        bin_dir = self.opt / "bin"
        target = Path(self.install(self.opt, "codex", "1.0.0"))
        (bin_dir / "codex").symlink_to(target)

        def codex() -> tuple:
            report = self.collect()
            row = {t["tool"]: t for t in report["shared_tools"]["tools"]}.get("codex", {})
            return row.get("status"), self.kinds(report), [f["needs"] for f in report["shared_findings"]]

        fine, broken = ("ok", {}, []), ("unusable", {"shared-tool-broken": 1}, ["sudo"])
        shut = (None, {"shared-tool-broken": 1}, ["sudo"])  # the directory itself: nothing in it is looked up
        self.assertEqual(codex(), fine)
        # Everyone else may pass and the owning group may not: an account in that group is shut out.
        for path, modes, back, want in ((target, (0o745, 0o705, 0o475, 0o715), 0o755, broken),
                                        (bin_dir, (0o705, 0o745), 0o755, shut), (self.opt, (0o705,), 0o755, shut),
                                        (target.parent, (0o705,), 0o755, broken)):
            for mode in modes:
                with self.subTest(path=str(path.relative_to(self.root)), mode=oct(mode)):
                    os.chmod(path, mode)
                    try:
                        self.assertEqual(codex(), want)
                    finally:
                        os.chmod(path, back)
        # A folder on the way has only to let everyone through. Nobody needs to list it to run the tool.
        for path, mode in ((self.opt, 0o111), (target.parent, 0o711), (target.parent, 0o111)):
            with self.subTest(path=str(path.relative_to(self.root)), mode=oct(mode)):
                os.chmod(path, mode)
                try:
                    self.assertEqual(codex(), fine)
                finally:
                    os.chmod(path, 0o755)
        os.chmod(target, 0o555)
        self.assertEqual(codex(), fine)

    def test_a_shared_tool_directory_is_only_searched_never_listed(self) -> None:
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "1.0.0"\n')
        self.settings["shared_pins"] = str(lock)
        bin_dir = self.opt / "bin"
        (bin_dir / "codex").symlink_to(self.install(self.opt, "codex", "1.0.0"))
        self.addCleanup(os.chmod, bin_dir, 0o755)

        def codex() -> tuple:
            report = self.collect()
            rows = {t["tool"]: t["status"] for t in report["shared_tools"]["tools"]}
            return report["shared_tools"]["present"], rows.get("codex"), self.kinds(report)

        # Each tool is looked up by name, so a directory accounts may enter and not list is read in full.
        for mode in (0o755, 0o711, 0o111):
            with self.subTest(mode=oct(mode)):
                os.chmod(bin_dir, mode)
                self.assertEqual(codex(), (True, "ok", {}))
        # A stale tool behind such a directory is still found.
        os.chmod(bin_dir, 0o755)
        (bin_dir / "codex").unlink()
        (bin_dir / "codex").symlink_to(self.install(self.opt, "codex", "0.9.0"))
        os.chmod(bin_dir, 0o111)
        self.assertEqual(codex(), (True, "drift", {"tool-drift": 1}))
        # A directory no account may enter is seen to be closed: one finding for it, not one per tool, and it
        # is not called absent.
        os.chmod(bin_dir, 0o000)
        self.assertEqual(codex(), (True, None, {"shared-tool-broken": 1}))

    def test_a_link_is_never_opened_as_a_folder_to_pass_through(self) -> None:
        folder = self.root / "real-folder"
        folder.mkdir()
        (self.root / "link").symlink_to(folder)
        with self.assertRaises(OSError):
            os.close(os.open(self.root / "link", ac._O_WALK))
        fd = os.open(folder, ac._O_WALK)
        self.addCleanup(os.close, fd)
        self.assertTrue(stat.S_ISDIR(os.fstat(fd).st_mode))

    def test_a_shared_tool_directory_that_was_asked_for_must_be_readable(self) -> None:
        # Named in the config and not there: nothing in it was checked, so the result is not clean.
        self.settings["shared_bin_dir"] = str(self.root / "no-such/bin")
        report = self.collect()
        self.assertEqual((self.kinds(report), report["complete"]), ({"shared-tools-unverified": 1}, False))
        # Shared pins with nowhere to look for what they pin.
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "2.0.0"\n')
        self.settings = {"skill_dirs": [".agents/skills"], "shared_pins": str(lock)}
        self.assertEqual(self.kinds(self.collect()), {"shared-tools-unverified": 1})
        # Only the trusted-root default names a directory, and nothing is pinned there: that stays optional.
        self.settings = {"skill_dirs": [".agents/skills"]}
        cfg = self.cfg()
        cfg["runtime"]["trusted_root_prefix"] = str(self.root / "no-such")
        with mock.patch.object(ac, "_username", return_value="operator"):
            report = ac.collect(cfg, self.env(), now=NOW)
        self.assertEqual((self.kinds(report), report["complete"], report["shared_tools"]["present"]), ({}, True, False))

    def test_readable_other_home_is_scanned_and_missing_accounts_are_skipped(self) -> None:
        self.workspaces.append({"id": "ghost", "kind": "workspace"})
        _skill(self.root / "shop-home/.agents/skills", "steer-card")
        _public(self.root / "shop-home")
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


class PeerBoundaryTests(CurrencyBase):
    """`--all` reads another account only where every local account could read, the shared release included."""

    def setUp(self) -> None:
        super().setUp()
        self.peer = self.root / "shop-home"
        self.peer_skills = self.peer / ".agents/skills"
        self.peer_skills.mkdir(parents=True)
        _public(self.peer)
        # A place the operator can read and other accounts cannot: what a peer's link must never reach.
        self.private = self.root / "operator-only"
        self.private.mkdir()
        os.chmod(self.private, 0o700)

    def peer_row(self) -> tuple:
        report = self.collect(all_accounts=True)
        return report, report["accounts"][1]

    def assert_not_read(self, report: dict, row: dict) -> None:
        self.assertEqual(row["skills"], [])
        self.assertEqual(row["skill_files_scanned"], 0)
        self.assertNotIn("7.7.7", json.dumps(report), "nothing from the private file reaches the report")
        self.assertEqual([(f["kind"], f["class"]) for f in row["findings"]], [("scan-incomplete", "unverified")])
        self.assertEqual(row["incomplete"][0]["path"], "~shop-agent/.agents/skills/steer-card")
        self.assertFalse(row["complete"])
        self.assertFalse(report["complete"])

    def test_a_peer_link_into_a_private_place_is_not_read(self) -> None:
        secret = _skill(self.private, "steer-card", "# Private\n\nInternal build 7.7.7 only.\n")
        (self.peer_skills / "steer-card").symlink_to(secret)
        self.assert_not_read(*self.peer_row())
        # The operator's own account, reading through its own link, is not held to the public rule.
        (self.home / ".agents/skills").mkdir(parents=True)
        (self.home / ".agents/skills/steer-card").symlink_to(secret)
        own = self.collect()["accounts"][0]
        self.assertEqual([s["state"] for s in own["skills"]], ["stale"])

    def test_a_readable_target_behind_a_private_folder_is_not_read(self) -> None:
        inner = _skill(self.private / "deep", "steer-card", "# Private\n\nInternal build 7.7.7 only.\n")
        _public(self.private / "deep")  # readable by all itself, yet no other account can get to it
        (self.peer_skills / "steer-card").symlink_to(inner)
        self.assert_not_read(*self.peer_row())

    def test_a_peer_link_out_of_the_walk_or_through_a_private_hop_is_not_read(self) -> None:
        hop = self.private / "hop"
        hop.symlink_to(_skill(self.peer / "store", "steer-card", "Build 7.7.7.\n"))
        _public(self.peer)
        (self.peer_skills / "steer-card").symlink_to(hop)  # the final target is public; the link in between is not
        self.assert_not_read(*self.peer_row())
        (self.peer_skills / "steer-card").unlink()
        (self.peer_skills / "steer-card").symlink_to("/etc")  # outside the directory the walk starts from
        self.assert_not_read(*self.peer_row())
        (self.peer_skills / "steer-card").unlink()
        (self.peer_skills / "steer-card").symlink_to("../../../operator-only")  # climbs out of the peer's home
        _skill(self.private.parent, "operator-only", "Build 7.7.7.\n")
        self.assert_not_read(*self.peer_row())

    def test_public_peer_copies_and_public_links_are_read(self) -> None:
        _skill(self.peer / "store", "steer-card")
        (self.peer_skills / "steer-card").symlink_to("../../store/steer-card")
        _skill(self.peer_skills, "steer-visual", "# Changed\n")
        _public(self.peer)
        report, row = self.peer_row()
        self.assertEqual([(s["skill"], s["state"], s["provenance"]) for s in row["skills"]],
                         [("steer-card", "current", "link"), ("steer-visual", "stale", "copy")])
        self.assertEqual(row["skills"][0]["path"], "~shop-agent/store/steer-card")
        self.assertTrue(row["complete"])

    def test_a_private_file_inside_a_public_skill_leaves_it_unverified(self) -> None:
        card = _skill(self.peer_skills, "steer-card")
        (card / "notes.md").write_text("Build 7.7.7.\n")
        _public(self.peer)
        os.chmod(card / "notes.md", 0o600)
        report, row = self.peer_row()
        self.assertEqual([(s["state"], s.get("why")) for s in row["skills"]], [("unverified", "private")])
        self.assertEqual([(f["kind"], f["class"]) for f in row["findings"]], [("skill-unverified", "unverified")])
        self.assertNotIn("7.7.7", json.dumps(report))
        # A private SKILL.md means the folder is not read as a skill at all.
        os.chmod(card / "notes.md", 0o644)
        os.chmod(card / "SKILL.md", 0o640)
        report, row = self.peer_row()
        self.assertEqual((row["skills"], [f["kind"] for f in row["findings"]]), ([], ["scan-incomplete"]))

    def test_a_peer_link_into_the_shared_release_is_read_under_the_same_rule_as_any_other(self) -> None:
        self.publish_shared()
        _public(self.root / "share")
        (self.peer_skills / "steer-card").symlink_to(self.shared / "skills/steer-card")
        report, row = self.peer_row()
        self.assertTrue(report["shared_release"]["intact"])
        self.assertEqual([(s["state"], s["provenance"], s["receipt"]) for s in row["skills"]], [("current", "shared-release", "managed")])
        self.assertTrue(row.get("complete"))
        # A matching content hash opens nothing: a folder of the release that is closed to others is not read
        # for a peer, intact or not.
        os.chmod(self.shared / "skills", 0o750)
        self.addCleanup(os.chmod, self.shared / "skills", 0o755)
        report, row = self.peer_row()
        self.assertEqual((report["shared_release"]["intact"], report["shared_release"]["reachable"]), (True, False))
        self.assertEqual(row["skills"], [])
        self.assertIn("scan-incomplete", [f["kind"] for f in row["findings"]])

    def release_with_steer(self) -> None:
        """A published release that also holds the `steer` entry point, with its marker written over all of it."""
        self.publish_shared()
        (self.shared / "steer").write_text("#!/bin/sh\n")
        os.chmod(self.shared / "steer", 0o755)
        (self.shared / "CONTENT-SHA256").write_text(steer_setup.shared_release_content_sha256(self.shared) + "\n")
        _public(self.root / "share")
        os.chmod(self.shared / "steer", 0o755)

    def test_no_view_reads_a_private_folder_of_the_release_that_its_hash_does_not_cover(self) -> None:
        self.release_with_steer()
        # Outside the content roots, so the marker still matches; closed to other accounts.
        extra = _skill(self.shared / "extra", "steer-card", "# Private\n\nInternal build 7.7.7 only.\n")
        os.chmod(self.shared / "extra", 0o700)
        self.addCleanup(os.chmod, self.shared / "extra", 0o755)
        (self.peer_skills / "steer-card").symlink_to(extra)

        def check(report: dict, row: dict) -> None:
            # The hash covers only the publisher's content roots, so it still matches; a walk cut short can no
            # longer say the tree holds no link, so intact is then not known.
            self.assertIs(report["shared_release"]["intact"], None if report["shared_release"]["access_cut"] else True)
            self.assertIsNot(report["shared_release"]["reachable"], True)
            self.assertEqual((row["skills"], row["skill_files_scanned"]), ([], 0))
            self.assertEqual([(f["kind"], f["class"]) for f in row["findings"]], [("scan-incomplete", "unverified")])
            self.assertNotIn("7.7.7", json.dumps(report), "nothing from the private file reaches any part of the report")
            self.assertFalse(report["complete"])

        report, row = self.peer_row()
        self.assertEqual((report["shared_release"]["reachable"], report["shared_release"]["closed"]), (False, ["extra"]))
        self.assertEqual(self.kinds(report), {"scan-incomplete": 1, "shared-release-broken": 1})
        check(report, row)
        # The same when the release was not walked to the end, whatever part of it the walk got to.
        for limit in (1, 2, 3):
            with self.subTest(limit=limit), mock.patch.object(ac, "MAX_RELEASE_ENTRIES", limit):
                report, row = self.peer_row()
                self.assertTrue(report["shared_release"]["access_cut"])
                check(report, row)

    def test_no_view_goes_through_a_link_inside_the_release(self) -> None:
        self.release_with_steer()
        outside = _skill(self.private, "steer-visual", "# Elsewhere\n\nInternal build 7.7.7 only.\n")
        same = _skill(self.root / "elsewhere", "steer-visual")  # byte for byte this Steer's copy, and still not the release's
        _public(self.root / "elsewhere")
        for target in (outside, same):
            with self.subTest(target=str(target.relative_to(self.root))):
                link = self.shared / "skills" / "steer-visual"
                link.symlink_to(target)
                peer_link = self.peer_skills / "steer-visual"
                peer_link.symlink_to(link)
                try:
                    report, row = self.peer_row()
                    state = report["shared_release"]
                    self.assertEqual((state["links"], state["skills"], state["stale_skills"], state["intact"]),
                                     (["skills/steer-visual"], ["steer-card"], [], False))
                    self.assertEqual(self.kinds(report).get("shared-release-broken"), 1)
                    self.assertNotIn("shared-release-stale", self.kinds(report), "what the link leads to was not compared")
                    self.assertNotIn("7.7.7", json.dumps(report))
                    self.assertEqual(row["skills"], [], "a peer's link through it is not read, wherever it ends up")
                    self.assertEqual([f["kind"] for f in row["findings"]], ["scan-incomplete"])
                    self.assertIn("link inside the shared release", row["findings"][0]["detail"])
                finally:
                    link.unlink()
                    peer_link.unlink()
        # A linked SKILL.md does not make its folder a skill of the release either.
        card_md = self.shared / "skills/steer-card/SKILL.md"
        card_md.unlink()
        card_md.symlink_to(outside / "SKILL.md")
        report, _row = self.peer_row()
        state = report["shared_release"]
        self.assertEqual((state["links"], state["skills"]), (["skills/steer-card/SKILL.md"], []))
        self.assertNotIn("7.7.7", json.dumps(report))
        # `skills` itself as a link: nothing is listed through it.
        card_md.unlink()
        shutil.rmtree(self.shared / "skills")
        (self.shared / "skills").symlink_to(self.root / "elsewhere")
        report, _row = self.peer_row()
        state = report["shared_release"]
        self.assertEqual((state["links"], state["skills"], state["skills_read"]), (["skills"], [], False))
        self.assertEqual(self.kinds(report).get("shared-release-broken"), 1)

    def test_every_view_of_the_shared_steer_shows_the_one_validated_commit(self) -> None:
        self.release_with_steer()
        (self.opt / "bin" / "steer").symlink_to(self.shared / "steer")
        self.which = {"steer": str(self.shared / "steer")}

        def views(report: dict) -> dict:
            mine = {t["tool"]: t for t in report["accounts"][0]["tools"]}["steer"]
            theirs = {t["tool"]: t for t in report["accounts"][1]["tools"]}["steer"]
            shared = {t["tool"]: t for t in report["shared_tools"]["tools"]}["steer"]
            return {"release": report["shared_release"]["commit"][:12], "operator": mine["version"],
                    "peer": theirs["version"], "shared tool": shared["version"]}

        report, _row = self.peer_row()
        self.assertEqual(set(views(report).values()), {COMMIT[:12]})
        # VERSION becomes a link to a file that names some other commit. No view may show that commit.
        other = "d" * 40
        fixture = self.root / "fixture-version"
        fixture.write_text(other + "\n")
        for mode in (0o600, 0o644):
            with self.subTest(fixture=oct(mode)):
                os.chmod(fixture, mode)
                version = self.shared / "VERSION"
                version.unlink()
                version.symlink_to(fixture)
                try:
                    report, _row = self.peer_row()
                    self.assertEqual(set(views(report).values()), {""}, views(report))
                    self.assertNotIn(other[:12], json.dumps(report), "the linked file's commit reaches no part of the report")
                    self.assertEqual(report["shared_release"]["links"], ["VERSION"])
                    self.assertEqual(self.kinds(report).get("shared-release-broken"), 1)
                    self.assertFalse(report["complete"])
                finally:
                    version.unlink()
                    version.write_text(COMMIT + "\n")
        # An install that is not the release reads its own marker the same way: a link there is not followed.
        other_install = self.root / "other-install"
        other_install.mkdir()
        (other_install / "steer").write_text("#!/bin/sh\n")
        os.chmod(other_install / "steer", 0o755)
        (other_install / "VERSION").symlink_to(fixture)
        self.which = {"steer": str(other_install / "steer")}
        report, _row = self.peer_row()
        mine = {t["tool"]: t for t in report["accounts"][0]["tools"]}["steer"]
        self.assertEqual(mine["version"], "")
        self.assertNotIn(other[:12], json.dumps(report))
        self.assertEqual(ac.install_commit(other_install), "")
        (other_install / "VERSION").unlink()
        (other_install / "VERSION").write_text(other + "\n")
        self.assertEqual(ac.install_commit(other_install), other)

    def test_bounds_hold_during_the_walk_and_a_cut_scan_is_incomplete(self) -> None:
        skills = self.home / ".agents/skills"
        card = _skill(skills, "steer-card")
        for index in range(6):
            _skill(skills, f"extra-{index}")
        with mock.patch.object(ac, "MAX_DIR_ENTRIES", 3):
            report = self.collect()
        row = report["accounts"][0]
        self.assertEqual((row["skill_dirs"][0]["skills"], row["skill_dirs"][0].get("cut")), (3, True))
        self.assertEqual(self.kinds(report)["scan-incomplete"], 1)
        self.assertFalse(report["complete"])
        with mock.patch.object(ac, "MAX_ACCOUNT_SKILL_FILES", 2, create=True):
            report = self.collect()
        self.assertEqual(report["accounts"][0]["skill_files_scanned"], 2)
        self.assertIn("scan-incomplete", self.kinds(report))

        def card_state(**bound) -> tuple:
            name, value = next(iter(bound.items()))
            with mock.patch.object(ac, name, value, create=True):
                got = {s["skill"]: s for s in self.collect()["accounts"][0]["skills"]}["steer-card"]
            return got["state"], got["why"]

        for index in range(8):
            (card / f"file-{index}.md").write_text("x\n")
        self.assertEqual(card_state(MAX_TREE_ENTRIES=4), ("unverified", "cut"))
        deep = card
        for index in range(5):
            deep = deep / f"d{index}"
            deep.mkdir()
        (deep / "leaf.md").write_text("x\n")
        self.assertEqual(card_state(MAX_TREE_DEPTH=3), ("unverified", "cut"))
        (card / "big.bin").write_bytes(b"x" * 4096)
        self.assertEqual(card_state(MAX_FILE_BYTES=1024), ("unreadable", "oversized"))
        fd = os.open(card, os.O_RDONLY)
        try:
            self.assertEqual(ac.scan_tree(fd, public=False, budget={"bytes": 100})["why"], "cut")
        finally:
            os.close(fd)
        self.assertEqual(self.ran, [])

    def test_the_bounded_hash_equals_the_plain_skill_tree_hash(self) -> None:
        tree = _skill(self.root / "sample", "steer-card")
        for rel in ("references/a.md", "references/deep/b.md", "a.txt", "a/b.md", "A.md", "z-last", "a.d/c", "a-b"):
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            (tree / rel).write_text(rel + "\n")
        (tree / "empty").mkdir()
        os.mkfifo(tree / "pipe")  # not a file: left out of the hash, and never opened for reading
        self.assertEqual(ac.tree_sha256(tree), steer_setup._skill_tree_sha256(tree))
        self.assertIsNotNone(ac.tree_sha256(tree))
        for folder in sorted((ROOT / "skills").iterdir()):
            if (folder / "SKILL.md").is_file():
                self.assertEqual(ac.tree_sha256(folder), steer_setup._skill_tree_sha256(folder), folder.name)
        (tree / "link").symlink_to("SKILL.md")
        self.assertEqual((ac.tree_sha256(tree), steer_setup._skill_tree_sha256(tree)), (None, None))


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
        self.assertEqual((res["verdict"], res["ok"], res["phases"]["agents"][0]["id"]), ("unverified", False, "config"))
        self.assertEqual(steer_setup.doctor_exit_code(res), 1)

    def doctor(self) -> tuple:
        rc, out, _ = self.run_cli("doctor", "--phase", "agents", "--json")
        doc = json.loads(out)
        return rc, doc["verdict"], doc["ok"], doc["agents"]["drift"]["by_kind"]

    def test_nothing_configured_is_optional_and_clean(self) -> None:
        self.which = {"hc": str(self.home / "hc")}
        (self.home / "hc").write_text("bin")
        self.assertEqual(self.doctor(), (0, "pass", True, {}))
        rows = {c["id"]: c["status"] for c in ac.checks_for(self.collect())}
        self.assertEqual(rows["pins"], "skip")

    def test_a_configured_pin_file_that_cannot_be_read_is_not_clean(self) -> None:
        base = dict(self.settings)
        for scope in ("operator_pins", "shared_pins"):
            self.settings = {**base, scope: str(self.root / "gone.toml")}
            with self.subTest(scope=scope, case="missing"):
                self.assertEqual(self.doctor(), (1, "unverified", False, {"pins-unverified": 1}))
            (self.root / "broken.toml").write_text("not = [toml")
            self.settings[scope] = str(self.root / "broken.toml")
            with self.subTest(scope=scope, case="not TOML"):
                self.assertEqual(self.doctor(), (1, "unverified", False, {"pins-unverified": 1}))
        rc, out, _ = self.run_cli("doctor", "--phase", "agents")
        self.assertEqual(rc, 1)
        self.assertIn("Result: NOT VERIFIED · 0 drift, 1 not verified", out)
        self.assertIn("WARN  pins.shared", out)
        report = self.collect()
        self.assertEqual((report["complete"], report["drift"]["unverified"]), (False, 1))
        # A tool that file would have pinned is not called unpinned.
        self.which = {"codex": self.install(self.opt, "codex", "0.173.0")}
        tools = {t["tool"]: t["status"] for t in self.collect()["accounts"][0]["tools"]}
        self.assertEqual(tools["codex"], "unverified")

    def test_a_configured_steer_pin_that_cannot_be_read_is_not_clean(self) -> None:
        self.publish_shared()  # the same commit as this Steer: without the pin it would simply match
        pin = self.root / "STEER-PIN"
        self.settings["steer_pin"] = str(pin)
        want = {"pins-unverified": 1, "shared-release-unverified": 1}
        self.assertEqual(self.doctor(), (1, "unverified", False, want))
        pin.write_text("not a commit\n")
        self.assertEqual(self.doctor(), (1, "unverified", False, want))
        self.assertIsNone(self.collect()["shared_release"]["matches_install"])
        pin.write_text(OTHER + "\n")
        self.assertEqual(self.doctor()[:2], (1, "drift"))
        pin.write_text(COMMIT + "\n")
        self.assertEqual(self.doctor(), (0, "pass", True, {}))

    def test_a_shared_release_with_no_readable_version_is_not_clean(self) -> None:
        self.publish_shared()
        (self.shared / "VERSION").unlink()
        (self.shared / "CONTENT-SHA256").write_text(steer_setup.shared_release_content_sha256(self.shared) + "\n")
        rc, verdict, ok, kinds = self.doctor()
        self.assertEqual((rc, verdict, ok), (1, "unverified", False))
        self.assertEqual(kinds["shared-release-unverified"], 1)

    def test_a_shared_release_other_accounts_cannot_reach_is_not_clean(self) -> None:
        self.publish_shared()
        self.assertEqual(self.doctor(), (0, "pass", True, {}))
        # Readable from here, and closed to everybody else: at the release, at its skills, or on the way to it.
        # Where the release folder itself cannot be reached by all, its commit is nobody's to quote either, so the
        # comparison with this Steer is reported as not made.
        # The same for its skills: a hash taken from here of a copy the others cannot read is not compared.
        unreached = {"shared-release-broken": 1, "shared-release-unverified": 2}
        skills_shut = {"shared-release-broken": 1, "shared-release-unverified": 1}
        for folder, kinds in ((self.shared, unreached), (self.shared / "skills", skills_shut),
                              (self.shared.parent, unreached), (self.root / "share", unreached)):
            with self.subTest(folder=str(folder.relative_to(self.root))):
                os.chmod(folder, 0o700)
                try:
                    self.assertEqual(self.doctor(), (1, "drift", False, kinds))
                    report = self.collect()
                    found = {f["kind"]: f["needs"] for f in report["shared_findings"]}
                    self.assertEqual(found["shared-release-broken"], "sudo")
                    state = report["shared_release"]
                    self.assertEqual(state["commit"], "" if kinds is unreached else COMMIT)
                    self.assertEqual((state["matches_install"], state["unverified_skills"]), (None, ["steer-card"]))
                finally:
                    os.chmod(folder, 0o755)
        # Reached through a link: every hop counts, not only where the link ends up.
        real = self.root / "share/steer/releases"
        real.mkdir()
        self.shared.rename(real / "r1")
        hop = self.root / "hop"
        hop.mkdir()
        (hop / "r1").symlink_to(real / "r1")
        self.shared.symlink_to(hop / "r1")
        self.assertEqual(self.doctor(), (0, "pass", True, {}))
        os.chmod(hop, 0o700)
        self.addCleanup(os.chmod, hop, 0o755)
        self.assertEqual(self.doctor(), (1, "drift", False, unreached))

    def release(self) -> tuple:
        report = self.collect()
        state = report["shared_release"]
        return (state["present"], state["reachable"], state["intact"]), self.kinds(report)

    # ---- One verified release, read by every view, in both layouts ----

    def full_release(self) -> None:
        """A published release with both of this Steer's skills and the `steer` entry point, marker over all of it."""
        self.publish_shared()
        _skill(self.shared / "skills", "steer-visual")
        (self.shared / "steer").write_text("#!/bin/sh\n")
        os.chmod(self.shared / "steer", 0o755)
        self.mark()

    def mark(self) -> None:
        (self.shared / "CONTENT-SHA256").write_text(steer_setup.shared_release_content_sha256(self.shared) + "\n")

    def both(self) -> tuple:
        """The same run through collect and through `steer doctor --phase agents --json`: (report, doctor's document)."""
        report = self.collect()
        rc, out, _ = self.run_cli("doctor", "--phase", "agents", "--json")
        doc = json.loads(out)
        self.assertEqual(doc["agents"]["steer"], report["steer"], "doctor shows what collect found")
        self.assertEqual(doc["agents"]["shared_release"], report["shared_release"])
        self.assertEqual(rc, 0 if doc["verdict"] == "pass" else 1)
        return report, doc

    def private_skill(self, name: str) -> Path:
        folder = self.root / "operator-only"
        folder.mkdir(exist_ok=True)
        os.chmod(folder, 0o700)
        return _skill(folder, name, "# Private\n\nInternal build 7.7.7 only.\n")

    # ---- The release boundary is enforced by the walk that opens a path, not by a list made earlier ----

    def test_the_walk_refuses_a_link_below_the_release_for_any_account(self) -> None:
        self.full_release()
        release = str(self.shared)
        twin = _skill(self.root / "elsewhere", "steer-visual")
        _public(self.root / "elsewhere")
        (self.shared / "inside-link").symlink_to(twin)
        (self.root / "outside-link").symlink_to(self.shared / "skills")
        for public in (False, True):
            with self.subTest(public=public):
                def walk(path, **kw):
                    fd, real, why = ac._walk_open(path, public=public, release=release, **kw)
                    if fd is not None:
                        os.close(fd)
                    return real, why

                self.assertEqual(walk(self.shared / "inside-link", kind="dir"), (release, "rejected"))
                self.assertEqual(walk(self.shared / "inside-link" / "SKILL.md"), (release, "rejected"))
                # Reached through another link first: it is the link below the release that is refused.
                (self.root / "to-release").symlink_to(self.shared)
                try:
                    self.assertEqual(walk(self.root / "to-release" / "inside-link" / "SKILL.md"), (release, "rejected"))
                    # A link from outside into a real folder of the release is an ordinary link.
                    self.assertEqual(walk(self.root / "outside-link" / "steer-card" / "SKILL.md"),
                                     (f"{release}/skills/steer-card/SKILL.md", ""))
                    self.assertEqual(walk(self.root / "to-release" / "skills", kind="dir"), (f"{release}/skills", ""))
                finally:
                    (self.root / "to-release").unlink()
                # Without the boundary the same link is followed: it is the release that makes the difference.
                fd, real, why = ac._walk_open(self.shared / "inside-link" / "SKILL.md", public=public)
                os.close(fd)
                self.assertEqual((real, why), (str(twin / "SKILL.md"), ""))
        # A last name that is a link is not followed when a plain file is asked for.
        (self.root / "v").symlink_to(self.shared / "VERSION")
        self.assertEqual(ac._walk_open(self.root / "v", public=False, final_link=False)[::2], (None, "link"))
        self.assertEqual(ac._resolve(self.root / "v", ac.OWN), (f"{release}/VERSION", ""))

    def test_a_link_the_verification_never_listed_is_still_not_followed(self) -> None:
        self.full_release()
        twin = _skill(self.root / "elsewhere", "steer-visual")  # byte for byte this Steer's copy
        shutil.rmtree(self.shared / "skills" / "steer-visual")
        (self.shared / "skills" / "steer-visual").symlink_to(twin)
        target = self.install(self.home, "codex", "2.0.0")
        (self.shared / "codex").symlink_to(target)
        mine = self.home / ".agents/skills"
        mine.mkdir(parents=True)
        (mine / "steer-visual").symlink_to(self.shared / "skills" / "steer-visual")
        (mine / "steer-card").symlink_to(self.shared / "skills" / "steer-card")
        (self.home / "bin").mkdir()
        (self.home / "bin" / "codex").symlink_to(self.shared / "codex")
        self.which = {"codex": str(self.home / "bin" / "codex")}
        # The walk of the release stops at its limit, wherever that falls: some or all of its links go unlisted.
        for limit in (1, 2, 3, 4):
            with self.subTest(limit=limit), mock.patch.object(ac, "MAX_RELEASE_ENTRIES", limit):
                report, doc = self.both()
                state = report["shared_release"]
                self.assertTrue(state["access_cut"])
                self.assertIsNot(state["intact"], True, "a walk cut short cannot say the tree holds no link")
                row = report["accounts"][0]
                self.assertEqual([(s["skill"], s["state"]) for s in row["skills"]], [("steer-card", "current")])
                self.assertIn("~/.agents/skills/steer-visual", [f["subject"] for f in row["findings"] if f["kind"] == "scan-incomplete"])
                tool = {t["tool"]: t for t in row["tools"]}["codex"]
                self.assertEqual((tool["status"], tool["version"]), ("rejected", ""))
                self.assertEqual((doc["verdict"] == "pass", doc["complete"]), (False, False))

    def test_the_shared_tool_directory_is_not_found_through_a_link_inside_the_release(self) -> None:
        self.full_release()
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "1.0.0"\n')
        self.settings["shared_pins"] = str(lock)
        (self.opt / "bin" / "codex").symlink_to(self.install(self.opt, "codex", "1.0.0"))
        self.assertEqual(self.kinds(self.collect()), {})
        (self.shared / "tools").symlink_to(self.opt / "bin")
        self.settings["shared_bin_dir"] = str(self.shared / "tools")
        report, doc = self.both()
        tools = report["shared_tools"]
        self.assertEqual((tools["present"], tools["reachable"], tools["tools"]), (True, None, []),
                         "there, not read, and so not called absent")
        found = [f for f in report["shared_findings"] if f["kind"] == "shared-tools-unverified"]
        self.assertEqual(len(found), 1)
        self.assertIn("link inside the shared release", found[0]["detail"])
        self.assertEqual((doc["verdict"] == "pass", doc["complete"]), (False, False))
        # A real folder of the release, named through the `current` alias, is an ordinary place for shared tools.
        (self.shared / "tools").unlink()
        (self.shared / "tools").mkdir()
        (self.shared / "tools" / "codex").symlink_to(self.install(self.opt, "codex", "1.0.0"))
        self.shared.rename(self.shared.parent / "r1")
        self.shared.symlink_to("r1")
        self.settings["shared_bin_dir"] = str(self.shared / "tools")
        report = self.collect()
        rows = {t["tool"]: t["status"] for t in report["shared_tools"]["tools"]}
        self.assertEqual((report["shared_tools"]["present"], rows["codex"]), (True, "unusable"),
                         "the entry inside it is itself a link below the release, so that one is refused")
        (self.shared / "tools" / "codex").unlink()
        shutil.copy(self.install(self.opt, "codex", "1.0.0"), self.shared / "tools" / "codex")
        rows = {t["tool"]: t["status"] for t in self.collect()["shared_tools"]["tools"]}
        self.assertNotEqual(rows["codex"], "unusable")

    # ---- What is said about a tool every account runs is read only where every account could read it ----

    def npm_codex(self, base: Path) -> Path:
        package = base / "lib/node_modules/codex"
        (package / "bin").mkdir(parents=True)
        (package / "bin/codex.js").write_text("js")
        os.chmod(package / "bin/codex.js", 0o755)
        (package / "package.json").write_text(json.dumps({"name": "codex", "version": "1.2.3", "bin": {"codex": "bin/codex.js"}}))
        return package

    def test_a_shared_tools_version_is_not_read_from_metadata_others_cannot_read(self) -> None:
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "1.2.3"\n')
        self.settings["shared_pins"] = str(lock)
        package = self.npm_codex(self.opt)
        (self.opt / "bin" / "codex").symlink_to(package / "bin/codex.js")
        self.which = {"codex": str(self.opt / "bin" / "codex")}  # the operator runs the shared one too

        def seen() -> tuple:
            report, doc = self.both()
            shared = {t["tool"]: t for t in report["shared_tools"]["tools"]}["codex"]
            mine = {t["tool"]: t for t in report["accounts"][0]["tools"]}["codex"]
            return (shared["version"], shared["status"], mine["version"], mine["status"]), self.kinds(report), json.dumps(doc)

        self.assertEqual(seen()[:2], (("1.2.3", "ok", "1.2.3", "ok"), {}))
        for path, mode, back in ((package / "package.json", 0o600, 0o644), (package / "package.json", 0o640, 0o644)):
            with self.subTest(path=path.name, mode=oct(mode)):
                os.chmod(path, mode)
                try:
                    rows, kinds, whole = seen()
                    self.assertEqual(rows, ("", "unknown", "", "unknown"), "a runnable tool, and no version every account could read")
                    self.assertEqual(kinds, {"tool-unverified": 1})
                    self.assertNotIn("1.2.3\"", whole.replace('"pin": "1.2.3"', ""), "the private version reaches no view")
                finally:
                    os.chmod(path, back)
        # The operator's own private install is the operator's to read.
        own = self.npm_codex(self.home)
        os.chmod(own / "package.json", 0o600)
        (self.home / "bin").mkdir()
        (self.home / "bin" / "codex").symlink_to(own / "bin/codex.js")
        self.which = {"codex": str(self.home / "bin" / "codex")}
        mine = {t["tool"]: t for t in self.collect()["accounts"][0]["tools"]}["codex"]
        self.assertEqual(mine["version"], "1.2.3")

    def test_a_release_commit_others_cannot_read_is_shown_to_nobody(self) -> None:
        self.full_release()
        (self.root / "shop-home").mkdir()
        _public(self.root / "shop-home")
        (self.opt / "bin" / "steer").symlink_to(self.shared / "steer")
        self.which = {"steer": str(self.shared / "steer")}

        def views() -> tuple:
            report = self.collect(all_accounts=True)
            mine = {t["tool"]: t for t in report["accounts"][0]["tools"]}["steer"]
            theirs = {t["tool"]: t for t in report["accounts"][1]["tools"]}["steer"]
            shared = {t["tool"]: t for t in report["shared_tools"]["tools"]}["steer"]
            return ({report["shared_release"]["commit"][:12], mine["version"], theirs["version"], shared["version"]},
                    {theirs["status"], shared["status"]}, report)

        commits, statuses, report = views()
        self.assertEqual((commits, statuses, self.kinds(report)), ({COMMIT[:12]}, {"ok"}, {}))
        for path, mode, back in ((self.shared / "VERSION", 0o600, 0o644), (self.shared / "VERSION", 0o640, 0o644),
                                 (self.shared.parent, 0o700, 0o755), (self.shared, 0o711, 0o755)):
            with self.subTest(path=str(path.relative_to(self.root)), mode=oct(mode)):
                os.chmod(path, mode)
                try:
                    commits, statuses, report = views()
                    self.assertEqual(commits, {""}, "no view prints a commit the other accounts could not read")
                    self.assertNotIn("ok", statuses, "and no row calls it ok")
                    kinds = self.kinds(report)
                    self.assertEqual(kinds.get("shared-release-broken"), 1)
                    self.assertIn("shared-release:commit", [f["key"] for f in report["shared_findings"]])
                    self.assertNotIn("shared-release-stale", kinds)
                    self.assertFalse(report["complete"])
                    rc, verdict, ok, _kinds = self.doctor()
                    self.assertEqual((rc, verdict, ok), (1, "drift", False))
                finally:
                    os.chmod(path, back)

    def test_a_shared_steer_outside_the_release_says_only_what_every_account_could_read(self) -> None:
        other = self.root / "other-install"
        other.mkdir()
        (other / "steer").write_text("#!/bin/sh\n")
        os.chmod(other / "steer", 0o755)
        (other / ".git").mkdir()
        (other / ".git" / "HEAD").write_text(COMMIT + "\n")
        (self.opt / "bin" / "steer").symlink_to(other / "steer")

        def shared() -> tuple:
            report, doc = self.both()
            row = {t["tool"]: t for t in report["shared_tools"]["tools"]}["steer"]
            return row["version"], row["status"], doc["verdict"]

        self.assertEqual(shared(), (COMMIT[:12], "ok", "pass"), "a checkout every account can read")
        for path, mode, back in ((other / ".git" / "HEAD", 0o600, 0o644), (other / ".git", 0o700, 0o755)):
            with self.subTest(path=str(path.relative_to(self.root)), mode=oct(mode)):
                os.chmod(path, mode)
                try:
                    self.assertEqual(shared(), ("", "unknown", "unverified"))
                    self.assertEqual(ac.install_commit(other), COMMIT, "the operator's own access still reads it")
                finally:
                    os.chmod(path, back)
        # The same for its marker: a VERSION others cannot read is not the shared install's word.
        # A marker that is there and that others cannot read is not passed over for the checkout around it: the
        # marker is the install's word, and what it says was not read.
        (other / "VERSION").write_text(OTHER + "\n")
        os.chmod(other / "VERSION", 0o600)
        self.assertEqual(shared(), ("", "unknown", "unverified"))
        os.chmod(other / "VERSION", 0o644)
        self.assertEqual(shared()[:2], (OTHER[:12], "drift"))

    def test_one_inventory_of_names_when_the_install_is_the_release_and_hashing_stops_short(self) -> None:
        self.full_release()
        self.repo = self.shared
        _skill(self.home / ".agents/skills", "steer-card")
        with mock.patch.object(ac, "MAX_ACCOUNT_BYTES", 1):  # no skill can be hashed within this
            report, doc = self.both()
        self.assertEqual(report["shared_release"]["skills"], ["steer-card", "steer-visual"])
        self.assertEqual(report["steer"]["skills"], report["shared_release"]["skills"], "one list of names, in both places")
        self.assertEqual(doc["agents"]["steer"]["skills"], ["steer-card", "steer-visual"])
        self.assertEqual(self.kinds(report).get("install-unverified"), 1, "what is missing is the hashes, and that is said")
        self.assertEqual((doc["verdict"] == "pass", doc["complete"]), (False, False))
        # Separate roots: the same rule for this Steer's own skills.
        self.repo = self.root / "repo"
        with mock.patch.object(ac, "MAX_ACCOUNT_BYTES", 1):
            report = self.collect()
        self.assertEqual(report["steer"]["skills"], ["steer-card", "steer-visual"])
        self.assertEqual(self.kinds(report).get("install-unverified"), 1)

    # ---- Seen to be closed, seen to be absent and not seen are three different answers ----

    def test_a_shared_tool_directory_some_account_cannot_enter_is_never_clean(self) -> None:
        tools = self.root / "tools"
        tools.mkdir()
        self.settings["shared_bin_dir"] = str(tools)  # named in the config, and empty
        self.addCleanup(os.chmod, tools, 0o755)
        self.assertEqual(self.doctor(), (0, "pass", True, {}), "empty and open to all: nothing to check")
        (self.root / "shop-home").mkdir()
        _public(self.root / "shop-home")
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "1.0.0"\n')
        for pinned in (False, True):
            if pinned:
                self.settings["shared_pins"] = str(lock)
            for mode in (0o700, 0o750, 0o705, 0o000):
                with self.subTest(mode=oct(mode), pinned=pinned):
                    os.chmod(tools, mode)
                    try:
                        report, doc = self.both()
                        shared = report["shared_tools"]
                        self.assertEqual((shared["present"], shared["reachable"], shared["tools"]), (True, False, []))
                        # One finding for the directory. A pinned tool is not called missing from a directory
                        # that was not looked into.
                        self.assertEqual(self.kinds(report), {"shared-tool-broken": 1})
                        self.assertEqual([f["needs"] for f in report["shared_findings"]], ["sudo"])
                        self.assertEqual((doc["verdict"], doc["ok"]), ("drift", False))
                        rows = {c["id"]: c["status"] for c in doc["phases"]["agents"]}
                        self.assertEqual(rows["shared-tools"], "warn")
                        peer = self.collect(all_accounts=True)["accounts"][1]["tools"]
                        self.assertEqual({t["status"] for t in peer if t["tool"] != "steer"}, {"unchecked"},
                                         "what another account runs from it was not looked at, which is not absent")
                    finally:
                        os.chmod(tools, 0o755)
        # Open again and still empty: now the pinned tool is seen to be missing.
        self.assertEqual(self.kinds(self.collect()), {"tool-missing": 1})

    def test_a_branch_file_others_cannot_read_is_not_answered_from_packed_refs(self) -> None:
        other = self.root / "other-install"
        heads = other / ".git/refs/heads"
        heads.mkdir(parents=True)
        (other / "steer").write_text("#!/bin/sh\n")
        os.chmod(other / "steer", 0o755)
        (other / ".git/HEAD").write_text("ref: refs/heads/main\n")
        (heads / "main").write_text(COMMIT + "\n")  # where the branch is now
        (other / ".git/packed-refs").write_text(f"{OTHER} refs/heads/main\n")  # where it was when refs were packed
        pin = self.root / "steer.pin"
        pin.write_text(OTHER + "\n")  # and the old commit is the reviewed one
        self.settings["steer_pin"] = str(pin)
        (self.opt / "bin/steer").symlink_to(other / "steer")
        # The operator runs the same file through a private link that is nowhere near the shared tool tree.
        (self.home / "bin").mkdir()
        (self.home / "bin/steer").symlink_to(other / "steer")
        self.which = {"steer": str(self.home / "bin/steer")}

        def rows() -> tuple:
            report, doc = self.both()
            shared = {t["tool"]: t for t in report["shared_tools"]["tools"]}["steer"]
            mine = {t["tool"]: t for t in report["accounts"][0]["tools"]}["steer"]
            self.assertEqual((mine["version"], mine["status"], mine["shared"]), (shared["version"], shared["status"], True),
                             "one executable, one answer, whichever way it was reached")
            return shared["version"], shared["status"], doc["verdict"]

        self.assertEqual(rows(), (COMMIT[:12], "drift", "drift"), "the branch's own file wins over the packed value")
        for path, mode, back in ((heads / "main", 0o600, 0o644), (heads / "main", 0o640, 0o644), (heads, 0o700, 0o755),
                                 (other / ".git/HEAD", 0o600, 0o644), (other / ".git", 0o700, 0o755)):
            with self.subTest(path=str(path.relative_to(self.root)), mode=oct(mode)):
                os.chmod(path, mode)
                try:
                    self.assertEqual(rows(), ("", "unknown", "unverified"),
                                     "there and not readable by all: no answer, and never the packed one as ok")
                    self.assertEqual(ac.install_commit(other), COMMIT, "the operator's own read is another question")
                finally:
                    os.chmod(path, back)
        # A branch file that holds something else is still the branch's file.
        (heads / "main").write_text("not a commit\n")
        self.assertEqual(rows(), ("", "unknown", "unverified"))
        # Really not there: then, and only then, the packed value is the branch.
        (heads / "main").unlink()
        self.assertEqual(rows(), (OTHER[:12], "ok", "pass"))
        # The same for a marker. One that is there and holds no commit is not "no marker": the checkout behind it
        # matches the pin, and is still not asked.
        for text in ("v1.2.3\n", "", "main\n", OTHER[:12] + "\n", OTHER + " trailing\n"):
            with self.subTest(marker=text):
                (other / "VERSION").write_text(text)
                self.assertEqual(rows(), ("", "unknown", "unverified"))
                self.assertEqual(ac.install_commit(other), "", "for the operator's own read as well")
        (other / "VERSION").unlink()
        (other / "VERSION").mkdir()
        self.assertEqual(rows(), ("", "unknown", "unverified"), "a folder of that name is there too")
        (other / "VERSION").rmdir()
        self.assertEqual(rows(), (OTHER[:12], "ok", "pass"), "gone again: the checkout answers")
        # And one that is there and closed is not passed over for the checkout around it.
        (other / "VERSION").write_text(COMMIT + "\n")
        self.assertEqual(rows()[:2], (COMMIT[:12], "drift"))
        os.chmod(other / "VERSION", 0o600)
        self.assertEqual(rows(), ("", "unknown", "unverified"))

    def test_a_tool_version_is_not_taken_from_a_package_json_further_up_when_the_nearest_is_closed(self) -> None:
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "1.2.3"\n')
        self.settings["shared_pins"] = str(lock)
        outer = self.opt / "lib/node_modules/outer"
        inner = outer / "vendor"
        (inner / "bin").mkdir(parents=True)
        (inner / "bin/codex.js").write_text("js")
        os.chmod(inner / "bin/codex.js", 0o755)
        (inner / "package.json").write_text(json.dumps({"name": "codex", "version": "9.9.9", "bin": {"codex": "bin/codex.js"}}))
        (outer / "package.json").write_text(json.dumps({"name": "outer", "version": "1.2.3", "bin": {"codex": "vendor/bin/codex.js"}}))
        (self.opt / "bin/codex").symlink_to(inner / "bin/codex.js")

        def codex() -> tuple:
            row = {t["tool"]: t for t in self.collect()["shared_tools"]["tools"]}["codex"]
            return row["version"], row["status"]

        self.assertEqual(codex(), ("9.9.9", "drift"), "the nearest package.json that names it")
        os.chmod(inner / "package.json", 0o600)
        self.assertEqual(codex(), ("", "unknown"), "closed, so not read; the one further up is not its stand-in")
        (inner / "package.json").unlink()
        (inner / "package.json").mkdir()
        self.assertEqual(codex(), ("", "unknown"), "a folder of that name is there, and is not 'no package.json'")
        (inner / "package.json").rmdir()
        (inner / "package.json").symlink_to(outer / "package.json")
        self.assertEqual(codex(), ("", "unknown"), "nor is a link")
        (inner / "package.json").unlink()
        self.assertEqual(codex(), ("1.2.3", "ok"), "really not there: the next one up is asked")

    def test_equal_needs_this_steers_own_skills_read_in_full_as_well(self) -> None:
        self.full_release()
        report = self.collect()
        self.assertEqual((report["shared_release"]["matches_install"], self.kinds(report)), (True, {}))
        skills = self.repo / "skills"
        self.addCleanup(os.chmod, skills, 0o755)

        def unknown() -> None:
            report, doc = self.both()
            state = report["shared_release"]
            self.assertEqual((state["matches_install"], state["stale_skills"], state["unverified_skills"]),
                             (None, [], ["steer-card", "steer-visual"]),
                             "equal commits and a release that lists fine prove nothing about skills never compared")
            self.assertEqual(self.kinds(report), {"install-unverified": 1, "shared-release-unverified": 1})
            self.assertEqual((doc["verdict"], doc["ok"], doc["complete"]), ("unverified", False, False))
            rows = {c["id"]: c["status"] for c in doc["phases"]["agents"]}
            self.assertEqual((rows["shared-release"], rows["install"]), ("warn", "warn"))

        os.chmod(skills, 0o000)  # this Steer's own skills folder will not open
        unknown()
        os.chmod(skills, 0o755)
        skills.rename(self.repo / "skills.away")  # or is not there
        unknown()
        (self.repo / "skills.away").rename(skills)
        with mock.patch.object(ac, "_skill_names", return_value=([], False)):  # or its listing was not finished
            unknown()
        # A release with no skill to name is still not shown to be the same.
        for name in ("steer-card", "steer-visual"):
            shutil.rmtree(self.shared / "skills" / name)
        self.mark()
        os.chmod(skills, 0o000)
        report = self.collect()
        os.chmod(skills, 0o755)
        self.assertEqual((report["shared_release"]["matches_install"], report["shared_release"]["unverified_skills"]), (None, []))
        self.assertIn("shared-release:reference", [f["key"] for f in report["shared_findings"]])
        self.assertEqual({c["id"]: c["status"] for c in ac.checks_for(report)}["shared-release"], "warn")

    def test_a_release_skill_this_steer_does_not_ship_still_needs_a_full_hash(self) -> None:
        self.full_release()
        extra = _skill(self.shared / "skills", "steer-extra")  # in the release, and not one of this Steer's skills
        self.mark()

        def seen() -> tuple:
            report, doc = self.both()
            state = report["shared_release"]
            rows = {c["id"]: c["status"] for c in doc["phases"]["agents"]}
            return ((state["intact"], state["unverified_skills"], state["matches_install"]), self.kinds(report),
                    (doc["verdict"], doc["ok"], rows["shared-release"]))

        clean = ((True, [], True), {}, ("pass", True, "pass"))
        self.assertEqual(seen(), clean, "hashed in full and simply not compared: as before")
        self.assertEqual(self.doctor()[0], 0)
        # One file a byte over what is hashed. The marker still matches and the commits are equal.
        (extra / "big.bin").write_bytes(b"x" * (ac.MAX_FILE_BYTES + 1))
        self.mark()
        unverified = ((True, ["steer-extra"], None), {"shared-release-unverified": 1}, ("unverified", False, "warn"))
        self.assertEqual(seen(), unverified)
        self.assertEqual(self.doctor()[0], 1)
        found = self.collect()["shared_findings"]
        self.assertEqual([(f["key"], f["class"]) for f in found], [("shared-release:skill-hashes", "unverified")])
        self.assertIn("steer-extra", found[0]["detail"])
        (extra / "big.bin").unlink()
        self.mark()
        self.assertEqual(seen(), clean)
        # The same for any other reason it has no full hash: over the byte budget, or closed to some account.
        (extra / "more.bin").write_bytes(b"x" * 8192)
        self.mark()
        with mock.patch.object(ac, "MAX_ACCOUNT_BYTES", 4096):
            self.assertEqual(seen(), unverified)
        (extra / "more.bin").unlink()
        self.mark()
        os.chmod(extra / "SKILL.md", 0o600)
        self.addCleanup(os.chmod, extra / "SKILL.md", 0o644)
        state = self.collect()["shared_release"]
        self.assertEqual((state["unverified_skills"], state["matches_install"]), (["steer-extra"], None))
        os.chmod(extra / "SKILL.md", 0o644)
        # A difference that was measured is still a difference, with the unhashed skill named beside it.
        (extra / "big.bin").write_bytes(b"x" * (ac.MAX_FILE_BYTES + 1))
        card = self.shared / "skills/steer-card/SKILL.md"
        card.write_text(card.read_text() + "\nAn older wording.\n")
        self.mark()
        report = self.collect()
        state = report["shared_release"]
        self.assertEqual((state["stale_skills"], state["unverified_skills"], state["matches_install"]),
                         (["steer-card"], ["steer-extra"], False))
        kinds = {"shared-release-stale": 1, "shared-release-unverified": 1}
        self.assertEqual(self.kinds(report), kinds)
        self.assertEqual(self.doctor(), (1, "drift", False, kinds))

    def test_the_fix_shown_for_the_shared_release_follows_what_was_found(self) -> None:
        self.full_release()
        skills = self.repo / "skills"
        self.addCleanup(os.chmod, skills, 0o755)

        def shown() -> tuple:
            report = self.collect()
            release = {c["id"]: c for c in ac.checks_for(report)}["shared-release"]
            _rc, printed, _ = self.run_cli("doctor", "--phase", "agents")
            return release.get("fix", ""), report["drift"]["needs_sudo"], printed

        republish = "republish the shared release"
        # This Steer's own skills folder will not open: the release is fine, and publishing it again fixes nothing.
        os.chmod(skills, 0o000)
        fix, needs_sudo, printed = shown()
        os.chmod(skills, 0o755)
        self.assertEqual(needs_sudo, 0)
        self.assertIn("this Steer's own skills folder", fix)
        self.assertIn("run this again", fix)
        for text in (fix, printed):
            self.assertNotIn(republish, text)
            self.assertNotIn("a root step", text)
        # A release skill over the size that is hashed: something to look into, and still no root step.
        extra = _skill(self.shared / "skills", "steer-extra")
        (extra / "big.bin").write_bytes(b"x" * (ac.MAX_FILE_BYTES + 1))
        self.mark()
        fix, needs_sudo, printed = shown()
        self.assertEqual(needs_sudo, 0)
        self.assertIn("larger than what is read and hashed", fix)
        self.assertNotIn("this Steer's own skills folder", fix)
        for text in (fix, printed):
            self.assertNotIn(republish, text)
            self.assertNotIn("a root step", text)
        # The release walk cut short is the same kind of thing.
        with mock.patch.object(ac, "MAX_RELEASE_ENTRIES", 2):
            fix, needs_sudo, _printed = shown()
        self.assertEqual((needs_sudo, republish in fix), (0, False))
        # As soon as one finding does need root (here the release really differs), the root fix is the one shown.
        card = self.shared / "skills/steer-card/SKILL.md"
        card.write_text(card.read_text() + "\nAn older wording.\n")
        self.mark()
        fix, needs_sudo, printed = shown()
        self.assertEqual(needs_sudo, 1)
        self.assertIn(republish, fix)
        self.assertIn(republish, printed)
        # And a clean release shows no fix at all.
        shutil.rmtree(extra)
        card.write_text(card.read_text().replace("\nAn older wording.\n", ""))
        self.mark()
        self.assertEqual(shown()[:2], ("", 0))

    def test_a_measured_difference_still_counts_when_this_steers_skills_were_not_all_read(self) -> None:
        self.full_release()
        (self.repo / "skills/steer-visual/extra").symlink_to(self.root)  # this Steer's own steer-visual cannot be hashed
        card = self.shared / "skills/steer-card/SKILL.md"
        card.write_text(card.read_text() + "\nAn older wording.\n")  # and the release's steer-card really differs
        self.mark()
        report = self.collect()
        state = report["shared_release"]
        self.assertEqual((state["matches_install"], state["stale_skills"], state["unverified_skills"]),
                         (False, ["steer-card"], ["steer-visual"]))
        kinds = {"install-unverified": 1, "shared-release-stale": 1, "shared-release-unverified": 1}
        self.assertEqual(self.kinds(report), kinds)
        self.assertEqual(self.doctor(), (1, "drift", False, kinds))

    def test_a_release_skill_with_no_full_hash_was_not_compared_and_is_not_stale(self) -> None:
        self.full_release()
        (self.shared / "skills/steer-card/big.bin").write_bytes(b"x" * 4096)
        self.mark()
        report = self.collect()
        self.assertEqual((report["shared_release"]["stale_skills"], report["shared_release"]["matches_install"],
                          self.kinds(report)), (["steer-card"], False, {"shared-release-stale": 1}),
                         "hashed in full on both sides and different: that is stale")
        with mock.patch.object(ac, "MAX_ACCOUNT_BYTES", 1024):  # this Steer's copy fits in that; the release's does not
            report, doc = self.both()
        state = report["shared_release"]
        self.assertEqual((state["stale_skills"], state["unverified_skills"], state["matches_install"]),
                         ([], ["steer-card"], None))
        self.assertEqual(self.kinds(report), {"shared-release-unverified": 1})
        self.assertIn("steer-card", report["shared_findings"][0]["detail"])
        self.assertEqual((doc["verdict"], doc["ok"], doc["complete"]), ("unverified", False, False))
        # A commit that was not read proves no version differs. A skill that does differ is said of the skill.
        os.chmod(self.shared / "VERSION", 0o600)
        self.addCleanup(os.chmod, self.shared / "VERSION", 0o644)
        report = self.collect()
        self.assertEqual((report["shared_release"]["commit"], report["shared_release"]["matches_install"]), ("", False))
        stale = [f for f in report["shared_findings"] if f["kind"] == "shared-release-stale"]
        self.assertEqual(len(stale), 1)
        self.assertIn("commit was not compared", stale[0]["detail"])
        self.assertNotIn(COMMIT[:12], stale[0]["detail"])
        self.assertNotIn("unknown", stale[0]["detail"])
        self.assertIn("shared-release:commit", [f["key"] for f in report["shared_findings"]])

    def test_a_skill_that_was_not_looked_at_is_not_the_same_as_no_skill(self) -> None:
        skills = self.repo / "skills"
        (skills / "README.md").write_text("notes\n")  # a plain file beside the skills
        (skills / "odd").mkdir()
        (skills / "odd" / "SKILL.md").mkdir()  # a folder where the file should be
        (skills / "bare").mkdir()  # no SKILL.md at all
        # Each of those was seen and is not a skill: the listing is whole.
        self.assertEqual(ac._skill_names(skills), (["steer-card", "steer-visual"], True))
        self.assertEqual(self.doctor(), (0, "pass", True, {}))
        for why in ("type", "missing"):
            self.assertEqual(ac._walk_open(skills / {"type": "README.md", "missing": "bare"}[why] / "SKILL.md",
                                           public=False)[2], why)
        # A walk that stops at its limit before it gets to a SKILL.md has seen nothing about it.
        depth = len([part for part in str(skills).split("/") if part])
        with mock.patch.object(ac, "MAX_PATH_PARTS", depth + 1):
            self.assertEqual(ac._walk_open(skills / "steer-card" / "SKILL.md", public=False)[2], "other")
            self.assertEqual(ac._skill_names(skills), ([], False))
            report = self.collect()
        self.assertEqual((self.kinds(report).get("install-unverified"), report["complete"]), (1, False))
        # The same for an error while opening one.
        real_open = os.open

        def flaky(path, flags, *args, **kw):
            if path == "SKILL.md" and kw.get("dir_fd") is not None:
                raise OSError(5, "Input/output error")
            return real_open(path, flags, *args, **kw)

        with mock.patch.object(ac.os, "open", side_effect=flaky):
            self.assertEqual(ac._skill_names(skills), ([], False))

    def test_a_release_too_large_to_check_is_not_walked_a_second_time_to_hash_it(self) -> None:
        self.full_release()
        with mock.patch.object(steer_setup, "shared_release_content_sha256", side_effect=AssertionError("hashed after a cut")), \
                mock.patch.object(ac, "MAX_RELEASE_ENTRIES", 2):
            report = self.collect()
        state = report["shared_release"]
        self.assertEqual((state["access_cut"], state["intact"], state["reachable"]), (True, None, None))
        self.assertEqual(self.kinds(report), {"shared-release-unverified": 1})
        # The hash itself stops at a bound on folders as well as on files.
        self.assertIsNotNone(steer_setup._release_files(self.shared))
        for index in range(6):
            (self.shared / "shared" / f"d{index}" / "deeper").mkdir(parents=True)
        with mock.patch.object(steer_setup, "MAX_RELEASE_FILES", 8):
            self.assertIsNone(steer_setup._release_files(self.shared), "twelve empty folders and no file past the bound")
            self.assertIsNone(steer_setup.shared_release_content_sha256(self.shared))

    def test_a_path_that_could_not_be_walked_is_not_a_release_seen_to_be_closed(self) -> None:
        self.publish_shared()
        depth = len([part for part in str(self.shared).split("/") if part])
        with mock.patch.object(ac, "MAX_PATH_PARTS", depth - 1):  # the walk stops one folder short of the release
            report = self.collect()
        state = report["shared_release"]
        self.assertEqual((state["present"], state["reachable"], state["closed"], state["commit"]), (True, None, [], ""))
        self.assertNotIn("shared-release-broken", self.kinds(report))
        self.assertNotIn("shared-release-stale", self.kinds(report))
        self.assertEqual(self.kinds(report).get("shared-release-unverified"), 1)
        self.assertFalse(report["complete"])

    def test_install_and_release_in_one_folder_are_read_once(self) -> None:
        self.full_release()
        for repo in ("the folder", "a link to it"):
            with self.subTest(repo=repo):
                self.repo = self.shared
                if repo == "a link to it":
                    self.shared.rename(self.shared.parent / "r1")
                    self.shared.symlink_to("r1")
                    self.repo = self.shared.parent / "r1"  # the install is named by its real folder, the release by `current`
                report, doc = self.both()
                self.assertEqual((doc["verdict"], self.kinds(report)), ("pass", {}))
                self.assertEqual(report["steer"], {"commit": COMMIT, "path": report["steer"]["path"],
                                                   "skills": ["steer-card", "steer-visual"]})
                self.assertEqual(report["shared_release"]["skills"], report["steer"]["skills"])
                self.assertEqual(report["shared_release"]["commit"], report["steer"]["commit"])
        with mock.patch.object(ac, "reference_skills", side_effect=AssertionError("the release is not read a second time")), \
                mock.patch.object(ac, "install_commit", side_effect=AssertionError("nor is its commit")), \
                mock.patch.object(ac, "_git_head", side_effect=AssertionError("nor the checkout around it")):
            self.assertEqual(self.kinds(self.collect()), {})

    def test_when_the_install_is_the_release_a_linked_skill_is_in_no_view(self) -> None:
        self.full_release()
        self.repo = self.shared
        outside = self.private_skill("steer-visual")
        shutil.rmtree(self.shared / "skills" / "steer-visual")
        (self.shared / "skills" / "steer-visual").symlink_to(outside)
        # The operator has both skills installed; only the one this install can vouch for is compared.
        mine = self.home / ".agents/skills"
        _skill(mine, "steer-card")
        _skill(mine, "steer-visual", "# Private\n\nInternal build 7.7.7 only.\n".replace("7.7.7", "x"))
        report, doc = self.both()
        self.assertEqual(report["steer"]["skills"], ["steer-card"])
        self.assertEqual(report["shared_release"]["skills"], ["steer-card"])
        self.assertEqual(report["shared_release"]["links"], ["skills/steer-visual"])
        self.assertNotIn("7.7.7", json.dumps(report) + json.dumps(doc), "nothing behind the link reaches any view")
        self.assertEqual([s["skill"] for s in report["accounts"][0]["skills"]], ["steer-card"])
        kinds = self.kinds(report)
        self.assertEqual((kinds.get("shared-release-broken"), kinds.get("install-unverified")), (1, 1))
        self.assertEqual((doc["verdict"], doc["ok"], doc["complete"]), ("drift", False, False))

    def test_when_the_install_is_the_release_a_linked_version_is_blank_in_every_view(self) -> None:
        self.full_release()
        self.repo = self.shared
        self.which = {"steer": str(self.shared / "steer")}
        (self.opt / "bin" / "steer").symlink_to(self.shared / "steer")
        # A checkout around the same folder says a third thing. It is not asked.
        head, other = "e" * 40, "d" * 40
        (self.shared / ".git").mkdir()
        (self.shared / ".git" / "HEAD").write_text(head + "\n")
        fixture = self.root / "fixture-version"
        fixture.write_text(other + "\n")

        def commits(report: dict) -> set:
            mine = {t["tool"]: t for t in report["accounts"][0]["tools"]}["steer"]
            shared = {t["tool"]: t for t in report["shared_tools"]["tools"]}["steer"]
            return {report["steer"]["commit"][:12], report["shared_release"]["commit"][:12], mine["version"], shared["version"]}

        report, doc = self.both()
        self.assertEqual(commits(report), {COMMIT[:12]})
        self.assertEqual(doc["verdict"], "pass")
        (self.shared / "VERSION").unlink()
        (self.shared / "VERSION").symlink_to(fixture)
        report, doc = self.both()
        self.assertEqual(commits(report), {""}, "one blank commit, in the install line as in the release line")
        whole = json.dumps(report) + json.dumps(doc)
        self.assertNotIn(other[:12], whole, "not the linked file's commit")
        self.assertNotIn(head[:12], whole, "and not the checkout's HEAD")
        self.assertEqual(self.kinds(report).get("shared-release-broken"), 1)
        self.assertEqual((doc["verdict"], doc["ok"], doc["complete"]), ("drift", False, False))

    def test_with_separate_roots_no_account_lookup_goes_through_a_rejected_release_entry(self) -> None:
        self.full_release()
        twin = _skill(self.root / "elsewhere", "steer-visual")  # byte for byte this Steer's copy, outside the release
        shutil.rmtree(self.shared / "skills" / "steer-visual")
        (self.shared / "skills" / "steer-visual").symlink_to(twin)
        mine = self.home / ".agents/skills"
        mine.mkdir(parents=True)
        (mine / "steer-visual").symlink_to(self.shared / "skills" / "steer-visual")  # through the rejected link
        (mine / "steer-card").symlink_to(self.shared / "skills" / "steer-card")  # an ordinary link into the release
        other = self.home / ".claude/skills"
        other.mkdir(parents=True)
        (other / "steer-visual").symlink_to(twin)  # an ordinary link that never touches the release
        report, doc = self.both()
        row = report["accounts"][0]
        self.assertEqual([(s["skill"], s["state"], s["provenance"]) for s in row["skills"]],
                         [("steer-card", "current", "shared-release"), ("steer-visual", "current", "link")])
        self.assertEqual([s["via"] for s in row["skills"]], [["~/.agents/skills"], ["~/.claude/skills"]],
                         "the copy reached through the rejected link is not the one reported")
        skipped = [f for f in row["findings"] if f["kind"] == "scan-incomplete"]
        self.assertEqual([(f["subject"], f["class"]) for f in skipped], [("~/.agents/skills/steer-visual", "unverified")])
        self.assertIn("link inside the shared release", skipped[0]["detail"])
        # The link beside the release's skills is broken, and it also leaves their list not whole: what is behind
        # it was not looked at, so the release is not said to hold every skill of this Steer.
        self.assertEqual(self.kinds(report), {"scan-incomplete": 1, "shared-release-broken": 1, "shared-release-unverified": 1})
        self.assertEqual((report["shared_release"]["skills_read"], report["shared_release"]["matches_install"]), (False, None))
        self.assertEqual((doc["verdict"], doc["ok"], doc["complete"]), ("drift", False, False))
        # A SKILL.md that is a link inside a real release folder is refused the same way.
        (self.shared / "skills" / "steer-visual").unlink()
        card_md = self.shared / "skills" / "steer-card" / "SKILL.md"
        card_md.unlink()
        card_md.symlink_to(self.repo / "skills" / "steer-card" / "SKILL.md")
        report, _doc = self.both()
        row = report["accounts"][0]
        self.assertEqual([(s["skill"], s["via"]) for s in row["skills"]], [("steer-visual", ["~/.claude/skills"])])
        self.assertIn("~/.agents/skills/steer-card/SKILL.md", [f["subject"] for f in row["findings"]])

    def test_with_separate_roots_a_tool_found_through_a_rejected_release_entry_is_not_read(self) -> None:
        self.full_release()
        lock = self.root / "pins.lock"
        lock.write_text('[[tools.codex]]\nversion = "2.0.0"\n')
        self.settings["operator_pins"] = str(lock)
        target = self.install(self.home, "codex", "2.0.0")
        (self.home / "bin").mkdir()
        (self.home / "bin" / "codex").symlink_to(target)
        self.which = {"codex": str(self.home / "bin" / "codex")}
        report, doc = self.both()
        row = {t["tool"]: t for t in report["accounts"][0]["tools"]}["codex"]
        self.assertEqual((row["status"], row["version"], doc["verdict"]), ("ok", "2.0.0", "pass"))
        # The same tool, now found through a link somebody put inside the release.
        (self.shared / "codex").symlink_to(target)
        (self.home / "bin" / "codex").unlink()
        (self.home / "bin" / "codex").symlink_to(self.shared / "codex")
        report, doc = self.both()
        row = {t["tool"]: t for t in report["accounts"][0]["tools"]}["codex"]
        self.assertEqual((row["status"], row["version"], row["path"]), ("rejected", "", "~/bin/codex"))
        self.assertEqual(self.kinds(report), {"shared-release-broken": 1, "tool-unverified": 1})
        self.assertEqual((doc["verdict"], doc["ok"], doc["complete"]), ("drift", False, False))
        rc, out, _ = self.run_cli("doctor", "--phase", "agents")
        self.assertEqual(rc, 1)
        self.assertIn("link inside the shared release", out)
        # The shared tool directory is held to the same rule.
        (self.opt / "bin" / "codex").symlink_to(self.shared / "codex")
        report = self.collect()
        shared = {t["tool"]: t for t in report["shared_tools"]["tools"]}["codex"]
        self.assertEqual((shared["status"], shared["version"]), ("unusable", ""))

    def test_a_shared_release_closed_to_its_group_is_not_clean_whatever_its_hash_says(self) -> None:
        self.publish_shared()
        self.assertEqual(self.release(), ((True, True, True), {}))
        card = self.shared / "skills" / "steer-card"
        # Each of these still hashes to the marker from here: who may read it is a separate question.
        broken = {"shared-release-broken": 1}
        # One thing closed to some account, and so one comparison not made: the commit when it is the marker, the
        # skill when it is the skill or a folder above it. Neither is then quoted or compared for all of them.
        one = {"shared-release-broken": 1, "shared-release-unverified": 1}
        # The release folder or the way to it: both.
        both = {"shared-release-broken": 1, "shared-release-unverified": 2}
        for path, modes, back, kinds, commit in (
                (card / "SKILL.md", (0o600, 0o604, 0o640), 0o644, one, COMMIT),
                (self.shared / "VERSION", (0o600, 0o640), 0o644, one, ""),
                (self.shared / "CONTENT-SHA256", (0o640,), 0o644, broken, COMMIT),
                (card, (0o705, 0o750, 0o711), 0o755, one, COMMIT),
                (self.shared / "skills", (0o705, 0o711), 0o755, one, COMMIT),
                (self.shared, (0o705, 0o711), 0o755, both, ""),
                (self.shared.parent, (0o705,), 0o755, both, ""), (self.root / "share", (0o705,), 0o755, both, "")):
            for mode in modes:
                with self.subTest(path=str(path.relative_to(self.root)), mode=oct(mode)):
                    os.chmod(path, mode)
                    try:
                        self.assertEqual(self.release(), ((True, False, True), kinds))
                        self.assertEqual(self.doctor(), (1, "drift", False, kinds))
                        state = self.collect()["shared_release"]
                        self.assertEqual(state["commit"], commit)
                        self.assertEqual((state["matches_install"], state["stale_skills"]),
                                         (True if kinds is broken else None, []))
                    finally:
                        os.chmod(path, back)
        os.chmod(card / "SKILL.md", 0o600)
        self.addCleanup(os.chmod, card / "SKILL.md", 0o644)
        found = self.collect()["shared_findings"]
        self.assertEqual([(f["kind"], f["needs"]) for f in found],
                         [("shared-release-broken", "sudo"), ("shared-release-unverified", "agent")])
        self.assertIn("skills/steer-card/SKILL.md", found[0]["detail"])
        self.assertIn("steer-card", found[1]["detail"])

    def test_who_may_use_each_file_of_a_release_is_read_file_by_file(self) -> None:
        tree = self.root / "tree"
        (tree / "bin").mkdir(parents=True)
        (tree / "deep" / "er").mkdir(parents=True)
        for rel, mode in (("bin/run", 0o755), ("bin/half", 0o744), ("bin/group", 0o745), ("plain", 0o644),
                          ("deep/er/private", 0o600), ("deep/er/fine", 0o444)):
            (tree / rel).write_text("x")
            os.chmod(tree / rel, mode)
        (tree / "link").symlink_to(tree / "plain")
        (tree / "shut").mkdir()
        os.chmod(tree / "shut", 0o700)
        fd = os.open(tree, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        self.assertEqual(ac._release_access(fd),
                         (["bin/group", "bin/half", "deep/er/private", "shut"], ["link"], False))
        with mock.patch.object(ac, "MAX_RELEASE_ENTRIES", 3):
            self.assertTrue(ac._release_access(fd)[2], "a release too big to check is not called checked")

    def test_a_release_walk_cut_short_still_judges_every_entry_it_read(self) -> None:
        flat = self.root / "flat"
        flat.mkdir()
        for index in range(6):
            (flat / f"f{index}").write_text("x")
            os.chmod(flat / f"f{index}", 0o600)
        fd = os.open(flat, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        with mock.patch.object(ac, "MAX_RELEASE_ENTRIES", 4):
            closed, links, cut = ac._release_access(fd)
        self.assertEqual((len(closed), links, cut), (4, [], True), "the four entries read are judged, not dropped")
        # Too deep to walk is a cut as well, and the entries beside the deep folder are still judged.
        deep = self.root / "deep"
        (deep / "a" / "b").mkdir(parents=True)
        (deep / "a" / "z-private").write_text("x")
        os.chmod(deep / "a" / "z-private", 0o600)
        fd2 = os.open(deep, os.O_RDONLY)
        self.addCleanup(os.close, fd2)
        with mock.patch.object(ac, "MAX_RELEASE_DEPTH", 1):
            self.assertEqual(ac._release_access(fd2), (["a/z-private"], [], True))

    def test_a_shared_release_too_big_to_check_is_not_called_reachable(self) -> None:
        self.publish_shared()
        self.assertEqual(self.release(), ((True, True, True), {}))
        entries = sum(len(dirs) + len(files) for _top, dirs, files in os.walk(self.shared))
        with mock.patch.object(ac, "MAX_RELEASE_ENTRIES", entries - 1):
            report = self.collect()
            state = report["shared_release"]
            # Nothing closed among the entries read, and not all of them read: no evidence either way.
            self.assertEqual((state["access_cut"], state["reachable"], report["complete"]), (True, None, False))
            self.assertEqual(self.kinds(report), {"shared-release-unverified": 1})
        # One known closed path settles it, cut short or not.
        for name in ("VERSION", "CONTENT-SHA256"):
            os.chmod(self.shared / name, 0o600)
            self.addCleanup(os.chmod, self.shared / name, 0o644)
        with mock.patch.object(ac, "MAX_RELEASE_ENTRIES", 3):  # the release folder itself holds exactly these three
            report = self.collect()
            state = report["shared_release"]
            self.assertEqual((state["access_cut"], state["reachable"]), (True, False))
            self.assertEqual(state["closed"], ["CONTENT-SHA256", "VERSION"])
            # Not verified twice over: the walk was cut, and a VERSION others cannot read gives no commit to compare.
            self.assertEqual(self.kinds(report), {"shared-release-broken": 1, "shared-release-unverified": 2})
            self.assertEqual((state["commit"], state["intact"]), ("", None))

    def test_a_link_inside_a_shared_release_is_not_followed_and_not_passed_over(self) -> None:
        self.publish_shared()
        self.assertEqual(self.release(), ((True, True, True), {}))
        # VERSION swapped for a link to a private file that says the same commit: nothing in the hash notices.
        marker = self.root / "private-marker"
        marker.write_text(COMMIT + "\n")
        os.chmod(marker, 0o600)
        version = self.shared / "VERSION"
        version.unlink()
        version.symlink_to(marker)
        report = self.collect()
        state = report["shared_release"]
        self.assertEqual((state["commit"], state["intact"], state["matches_install"], state["links"]),
                         ("", False, None, ["VERSION"]))
        self.assertEqual(self.kinds(report), {"shared-release-broken": 1, "shared-release-unverified": 1})
        broken = [f for f in report["shared_findings"] if f["kind"] == "shared-release-broken"][0]
        self.assertEqual(broken["needs"], "sudo")
        self.assertIn("VERSION", broken["detail"])
        self.assertEqual(self.doctor()[:3], (1, "drift", False))
        version.unlink()
        version.write_text(COMMIT + "\n")
        self.assertEqual(self.release(), ((True, True, True), {}))
        # A link anywhere else in it, to a file or to a folder, readable by all or not.
        extra = self.root / "extra-skill"
        _skill(extra, "x")
        # A link in a skill leaves that skill with no full hash, and a link beside the skills leaves their list
        # not whole: each is said once as not compared, and neither is ever worded as a skill that differs.
        for rel, to, unverified in (("skills/steer-card/more.md", marker, 1), ("skills/linked", extra / "x", 1),
                                    ("notes", marker, None)):
            with self.subTest(link=rel):
                (self.shared / rel).symlink_to(to)
                try:
                    report = self.collect()
                    state = report["shared_release"]
                    self.assertEqual((state["links"], state["intact"]), ([rel], False))
                    self.assertEqual(self.kinds(report).get("shared-release-broken"), 1)
                    self.assertEqual(self.kinds(report).get("shared-release-unverified"), unverified)
                    self.assertNotIn("shared-release-stale", self.kinds(report))
                    self.assertEqual((state["stale_skills"], state["matches_install"]),
                                     ([], None if unverified else True))
                finally:
                    (self.shared / rel).unlink()
        # The link that names the release, such as `current`, is still supported.
        self.shared.rename(self.shared.parent / "r1")
        self.shared.symlink_to("r1")
        self.assertEqual(self.release(), ((True, True, True), {}))

    def test_a_shared_release_behind_a_closed_folder_is_not_taken_for_absent(self) -> None:
        self.publish_shared()
        share = self.root / "share"
        os.chmod(share, 0o000)
        self.addCleanup(os.chmod, share, 0o755)
        report = self.collect()
        state = report["shared_release"]
        self.assertEqual((state["present"], state["reachable"], state["readable"]), (True, False, False))
        self.assertEqual(self.kinds(report), {"shared-release-broken": 1})
        self.assertEqual(self.doctor(), (1, "drift", False, {"shared-release-broken": 1}))
        os.chmod(share, 0o755)
        self.assertEqual(self.doctor(), (0, "pass", True, {}))
        # A link that leads nowhere is a broken release, not a missing one.
        self.shared.rename(self.shared.parent / "r1")
        self.shared.symlink_to(self.shared.parent / "gone")
        report = self.collect()
        self.assertEqual(self.kinds(report), {"shared-release-broken": 1})
        self.assertIn("leads nowhere", report["shared_findings"][0]["detail"])
        # Only a path that is really not there means there is no shared release on this machine.
        self.shared.unlink()
        report = self.collect()
        self.assertEqual((report["shared_release"]["present"], self.kinds(report)), (False, {}))

    def test_a_skill_folder_that_is_closed_is_not_taken_for_one_without_a_skill(self) -> None:
        skills = self.root / "some-skills"
        _skill(skills, "open")
        shut = _skill(skills, "shut")
        (skills / "notes").mkdir()  # really no SKILL.md: not a skill, and not a gap either
        self.assertEqual(ac._skill_names(skills), (["open", "shut"], True))
        os.chmod(shut, 0o000)
        self.addCleanup(os.chmod, shut, 0o755)
        self.assertEqual(ac._skill_names(skills), (["open"], False))

    def test_a_shared_release_behind_a_folder_that_may_only_be_passed_through_is_fine(self) -> None:
        self.publish_shared()
        for folder in (self.root / "share", self.shared.parent):
            with self.subTest(folder=str(folder.relative_to(self.root))):
                os.chmod(folder, 0o111)  # enter, not list: every account still reaches the release by name
                try:
                    self.assertEqual(self.release(), ((True, True, True), {}))
                    self.assertEqual(self.doctor(), (0, "pass", True, {}))
                finally:
                    os.chmod(folder, 0o755)

    def test_a_shared_release_whose_skills_cannot_be_listed_is_not_clean(self) -> None:
        self.publish_shared()
        shutil.rmtree(self.shared / "skills")
        (self.shared / "CONTENT-SHA256").write_text(steer_setup.shared_release_content_sha256(self.shared) + "\n")
        self.assertEqual(self.doctor(), (1, "unverified", False, {"shared-release-unverified": 1}))

    def test_a_pinned_tool_whose_version_cannot_be_read_is_not_clean(self) -> None:
        pins = self.root / "config.toml"
        pins.write_text('[tools]\nhc = "9.9.9"\n')
        self.settings["operator_pins"] = str(pins)
        (self.home / "hc").write_text("bin")
        self.which = {"hc": str(self.home / "hc")}
        self.assertEqual(self.doctor(), (1, "unverified", False, {"tool-unverified": 1}))
        tools = {t["tool"]: t for t in self.collect()["accounts"][0]["tools"]}
        self.assertEqual((tools["hc"]["status"], tools["hc"]["version"], tools["hc"]["pin"]), ("unknown", "", "9.9.9"))
        self.assertEqual(self.ran, [], "the pinned binary is not run to find out")
        # Once the install says its version, the same tool is judged normally.
        self.which = {"hc": self.install(self.home, "hc", "9.9.9")}
        self.assertEqual(self.doctor(), (0, "pass", True, {}))


class InvariantTests(CurrencyBase):
    """One rule, tried on every shared object and every way of closing it.

    Nothing is called ok, current or a match, and no version or commit is printed, from a file or folder that the
    accounts it is said about could not read. And what was not read is never worded as different or as absent.

    The table is run twice. Once in a world where everything matches, so a wrong answer would be an "ok". Once
    with the closed object holding a different value, so a wrong answer would be that value or a "differs".
    """

    run_cli = DoctorPhaseTests.run_cli
    full_release = DoctorPhaseTests.full_release
    mark = DoctorPhaseTests.mark

    DIFFERS = {"tool-drift", "tool-missing", "skill-stale", "shared-release-stale"}
    SAID = ("ok", "drift", "absent", "missing")  # a tool status that states something that was read
    ROW = {"shared": "shared-tools", "peer": "shop-agent.tools", "own": "operator.tools", "release": "shared-release"}

    def setUp(self) -> None:
        super().setUp()
        self.full_release()
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "1.2.3"\n')
        self.settings["shared_pins"] = str(lock)
        # A shared codex that is an npm package: the version is in its package.json.
        self.package = self.opt / "lib/node_modules/codex"
        (self.package / "bin").mkdir(parents=True)
        self.codex = self.package / "bin/codex.js"
        self.codex.write_text("js")
        os.chmod(self.codex, 0o755)
        self.package_json = self.package / "package.json"
        self.write_package("1.2.3")
        (self.opt / "bin/codex").symlink_to(self.codex)
        # A shared steer that is a checkout outside the release: the commit is in its git files. packed-refs still
        # holds an older value for the same branch, as it does after any ordinary commit.
        self.other = self.root / "other-install"
        self.heads = self.other / ".git/refs/heads"
        self.heads.mkdir(parents=True)
        (self.other / "steer").write_text("#!/bin/sh\n")
        os.chmod(self.other / "steer", 0o755)
        (self.other / ".git/HEAD").write_text("ref: refs/heads/main\n")
        self.ref = self.heads / "main"
        self.ref.write_text(COMMIT + "\n")
        (self.other / ".git/packed-refs").write_text(f"# pack-refs with: peeled fully-peeled sorted\n{OTHER} refs/heads/main\n")
        (self.opt / "bin/steer").symlink_to(self.other / "steer")
        # The operator reaches both through private links that are nowhere near the shared tool tree.
        (self.home / "bin").mkdir()
        (self.home / "bin/codex").symlink_to(self.codex)
        (self.home / "bin/steer").symlink_to(self.other / "steer")
        self.which = {"codex": str(self.home / "bin/codex"), "steer": str(self.home / "bin/steer")}
        # Another account: one skill linked into the release, one linked to a folder of its own.
        peer = self.root / "shop-home"
        self.store = peer / "store"
        _skill(self.store, "steer-visual")
        (peer / ".agents/skills").mkdir(parents=True)
        (peer / ".agents/skills/steer-card").symlink_to(self.shared / "skills/steer-card")
        (peer / ".agents/skills/steer-visual").symlink_to(self.store / "steer-visual")
        _public(peer)
        self.kept = self.root / "kept"
        self.kept.mkdir()
        self.card = self.shared / "skills/steer-card"

    def write_package(self, version: str) -> None:
        self.package_json.write_text(json.dumps({"name": "codex", "version": version, "bin": {"codex": "bin/codex.js"}}))

    # ---- Looking ----

    def look(self) -> tuple:
        """One run through collect, `doctor --json` and the printed doctor: (report, doctor's document, the print)."""
        homes = {"shop-agent": self.root / "shop-home"}
        with mock.patch.object(ac, "_account_home", side_effect=lambda name: homes.get(name)):
            report = self.collect(all_accounts=True)
            rc, out, _ = self.run_cli("doctor", "--phase", "agents", "--all", "--json")
            _rc, human, _ = self.run_cli("doctor", "--phase", "agents", "--all")
        doc = json.loads(out)
        self.assertEqual(doc["agents"]["drift"], report["drift"], "doctor and collect read the same thing")
        self.assertEqual(rc, 0 if doc["verdict"] == "pass" else 1)
        return report, doc, human

    def tool(self, report: dict, who: str, name: str):
        rows = report["shared_tools"]["tools"] if who == "shared" else report["accounts"][{"own": 0, "peer": 1}[who]]["tools"]
        return {t["tool"]: t for t in rows}.get(name)

    def said(self, report: dict, claim: str) -> str:
        """What the report states about claim as if it had been read; '' when it states nothing of the kind."""
        who, _, what = claim.partition(".")
        release = report["shared_release"]
        if claim == "release.commit":
            stated = (release["commit"], release["matches_install"])
            return "" if stated == ("", None) else f"commit {stated[0][:12]!r}, matches_install {stated[1]}"
        if who == "release":  # one of its skills
            if release["matches_install"] is not None:
                return f"matches_install {release['matches_install']}"
            if what in release["stale_skills"] or what in release["missing_skills"]:
                return f"{what} stale or missing"
            # Named as not compared, or the skills were not listed in full (or at all): either says it was not read.
            return "" if what in release["unverified_skills"] or release["skills_read"] is not True else f"{what} passed over"
        if what.startswith("skill:"):
            name = what[6:]
            states = [s["state"] for s in report["accounts"][1]["skills"] or [] if s["skill"] == name]
            if any(state in ("current", "stale") for state in states):
                return f"{name} is {states}"
            # Dropped without a word would be "not installed". Something must say it was not checked.
            noted = [f for f in report["accounts"][1]["findings"] if f["class"] == "unverified" or f["kind"] == "skill-unreadable"]
            return "" if noted or "install-unverified" in self.kinds(report) else f"{name} dropped silently"
        row = self.tool(report, who, what)
        if row is None:
            return ""
        return f"{what} {row['version']!r} {row['status']}" if row["version"] or row["status"] in self.SAID else ""

    def check_row(self, doc: dict, claim: str) -> str:
        who, _, what = claim.partition(".")
        cid = "shop-agent.skills" if what.startswith("skill:") else self.ROW[who]
        return {c["id"]: c["status"] for c in doc["phases"]["agents"]}.get(cid, "")

    # ---- Closing ----

    def mode(self, path: Path, mode: int):
        old = stat.S_IMODE(os.lstat(path).st_mode)
        os.chmod(path, mode)
        return lambda: os.chmod(path, old)

    def replaced(self, path: Path, make) -> object:
        """Move path aside, let make() put something else there, and give back the undo."""
        aside = self.kept / f"{len(list(self.kept.iterdir()))}-{path.name}"
        path.rename(aside)
        made = make(aside)

        def undo() -> None:
            path.unlink()
            aside.rename(path)
            for extra in made or ():
                extra.unlink()
        return undo

    def link_in_release(self, path: Path):
        """path becomes a link that leads through a link sitting inside the release to what path was."""
        def make(aside: Path) -> list:
            inside = self.shared / f"link-{aside.name}"
            inside.symlink_to(aside)
            path.symlink_to(inside)
            return [inside]
        return self.replaced(path, make)

    def link_at(self, path: Path):
        """path, which is inside the release, becomes a link to what it was."""
        return self.replaced(path, lambda aside: path.symlink_to(aside))

    def padded(self, path: Path):
        old = path.read_bytes()
        path.write_bytes(old + b"\n" * 400)
        return lambda: path.write_bytes(old)

    def limit(self, name: str, value: int):
        patch = mock.patch.object(ac, name, value)
        patch.start()
        return patch.stop

    def off_path(self, close):
        """close, with nothing on the operator's PATH: only the shared tool directory's own view is left.

        (Closing the directory does not close the files its entries lead to. A PATH that reaches one of those
        some other way reads a file every account can still read, which is not what these cases are about.)
        """
        def run():
            kept, self.which = self.which, {}
            undo = close()

            def back() -> None:
                undo()
                self.which = kept
            return back
        return run

    def bin_through_release(self):
        link = self.shared / "tools"
        link.symlink_to(self.opt / "bin")
        self.settings["shared_bin_dir"] = str(link)

        def undo() -> None:
            self.settings["shared_bin_dir"] = str(self.opt / "bin")
            link.unlink()
        return undo

    def differ(self, what: str):
        """Make one object hold something else. Returns (undo, the text that must then never be printed)."""
        if what == "codex":
            self.write_package("9.8.7")
            return (lambda: self.write_package("1.2.3")), "9.8.7"
        if what in ("commit", "git"):
            path, value = (self.shared / "VERSION", "d" * 40) if what == "commit" else (self.ref, "e" * 40)
            path.write_text(value + "\n")
            return (lambda: path.write_text(COMMIT + "\n")), value[:12]
        path = {"card": self.card, "visual-release": self.shared / "skills/steer-visual",
                "visual": self.store / "steer-visual"}[what] / "SKILL.md"
        old = path.read_text()
        path.write_text(old + "\nSomething this Steer does not ship.\n")
        if what != "visual":
            self.mark()

        def undo() -> None:
            path.write_text(old)
            if what != "visual":
                self.mark()
        return undo, ""

    def cases(self) -> list:
        """(object, how it is closed, which value differs in the second world, close it, what is said from it, closed)."""
        files, listed, searched = (0o700, 0o711, 0o600, 0o640), {0o700, 0o711, 0o600, 0o640}, {0o700, 0o600, 0o640}
        shared_codex = ["shared.codex", "peer.codex"]
        all_codex = shared_codex + ["own.codex"]
        steer = ["shared.steer", "own.steer"]
        commit = ["release.commit", "peer.steer"]
        peer_card = ["peer.skill:steer-card"]
        card = ["release.steer-card"] + peer_card
        visual = ["peer.skill:steer-visual"]
        out: list = []

        def add(name: str, how: str, differs: str, close, claims: list, closed: bool = True) -> None:
            out.append((name, how, differs, close, claims, closed))

        # Folders: (name, path, value that differs, what is said from it, what is only reached by name through
        # it, the modes that close it). A folder that may be entered and not listed (0711) still lets every
        # account reach what is below it by name, so only what needs the folder listed is closed by that.
        for name, path, differs, claims, through, shut in (
                ("bin dir", self.opt / "bin", "codex", shared_codex + ["shared.steer"], [], searched),
                ("tool folder", self.package / "bin", "codex", all_codex, [], searched),
                ("package folder", self.package, "codex", all_codex, [], searched),
                ("release folder", self.shared, "commit", commit + ["release.steer-card"], peer_card, listed),
                ("git folder", self.other / ".git", "git", steer, [], searched),
                ("git heads folder", self.heads, "git", steer, [], searched),
                ("release skills folder", self.shared / "skills", "card", ["release.steer-card"], peer_card, listed),
                ("release skill dir", self.card, "card", card, [], listed),
                ("peer skill dir", self.store / "steer-visual", "visual", visual, [], listed)):
            for mode in files:
                close = lambda path=path, mode=mode: self.mode(path, mode)  # noqa: E731
                # The peer's own link into a release skill is still readable by all through a 0711 folder, so a
                # skill that differs is then rightly reported: that mode is tried in the matching world only.
                add(name, oct(mode), "" if through and mode == 0o711 and differs == "card" else differs,
                    self.off_path(close) if name == "bin dir" and mode in shut else close,
                    claims + (through if mode in searched else []), mode in shut)
        for name, path, differs, claims in (
                ("tool", self.codex, "codex", all_codex), ("package.json", self.package_json, "codex", all_codex),
                ("VERSION", self.shared / "VERSION", "commit", commit), ("git ref", self.ref, "git", steer),
                ("git HEAD", self.other / ".git/HEAD", "git", steer),
                ("release SKILL.md", self.card / "SKILL.md", "card", card),
                ("peer SKILL.md", self.store / "steer-visual/SKILL.md", "visual", visual)):
            for mode in files:
                add(name, oct(mode), differs, lambda path=path, mode=mode: self.mode(path, mode), claims)
        # Reached through a link that sits inside the release, or (for what is in the release) being one.
        add("bin dir", "link inside release", "codex", self.off_path(self.bin_through_release), shared_codex + ["shared.steer"])
        add("tool", "link inside release", "codex",
            self.off_path(lambda: self.link_in_release(self.opt / "bin/codex")), shared_codex)
        add("package.json", "link inside release", "codex", lambda: self.link_in_release(self.package_json), all_codex)
        add("VERSION", "link inside release", "commit", lambda: self.link_at(self.shared / "VERSION"), commit)
        add("git ref", "link inside release", "git", lambda: self.link_in_release(self.ref), steer)
        add("release skill dir", "link inside release", "card", lambda: self.link_at(self.card), card)
        add("release SKILL.md", "link inside release", "card", lambda: self.link_at(self.card / "SKILL.md"), card)
        add("peer skill dir", "link inside release", "visual",
            lambda: self.link_in_release(self.root / "shop-home/.agents/skills/steer-visual"), visual)
        add("peer SKILL.md", "link inside release", "visual",
            lambda: self.link_in_release(self.store / "steer-visual/SKILL.md"), visual)
        # Cut: more than is read, or a walk that stops at its limit. (The bin dir is never listed, so it has none.)
        add("tool", "cut: link hops", "codex", lambda: self.limit("MAX_LINK_HOPS", 0), shared_codex + ["shared.steer"])
        add("package.json", "cut: size", "codex", lambda: self.limit("MAX_PACKAGE_JSON_BYTES", 8), all_codex)
        add("VERSION", "cut: size", "commit", lambda: self.padded(self.shared / "VERSION"), commit)
        add("git ref", "cut: size", "git", lambda: self.padded(self.ref), steer)
        add("release folder", "cut: entries", "", lambda: self.limit("MAX_RELEASE_ENTRIES", 2), [])
        add("release folder", "cut: path depth", "commit", lambda: self.limit("MAX_PATH_PARTS", 3),
            commit + card + shared_codex + visual)
        add("skill dir", "cut: bytes hashed", "card", lambda: self.limit("MAX_ACCOUNT_BYTES", 1), card + visual)
        add("SKILL.md", "cut: file size", "card", lambda: self.limit("MAX_FILE_BYTES", 8), card + visual)
        # Which of the two skills a listing cut at one entry keeps is up to the file system, and the one it keeps is
        # read in full. So this is tried in the matching world only: nothing passes, nothing is called different.
        add("skill dir", "cut: entries listed", "", lambda: self.limit("MAX_DIR_ENTRIES", 1), [])
        # There, and saying nothing that can be used, is not the same as not there: nothing else answers for it.
        # (The checkout behind this marker matches in the first world and holds another commit in the second.)
        marker = self.other / "VERSION"
        for how, text in (("malformed", "v1.2.3\n"), ("empty", ""), ("a branch name", "main\n"),
                          ("a short commit", COMMIT[:12] + "\n")):
            add("install VERSION", how, "git", lambda text=text: self.written(marker, text), steer)
        add("install VERSION", "0o600", "git", lambda: self.written(marker, COMMIT + "\n", 0o600), steer)
        add("install VERSION", "a folder", "git", lambda: self.folder(marker), steer)
        add("package.json", "a folder, with one further up", "codex", self.package_json_is_a_folder, all_codex)
        # This Steer's own skills are the other side of every comparison. Equal needs both sides read in full.
        skills = self.repo / "skills"
        add("reference skills dir", "0o000", "card", lambda: self.mode(skills, 0o000), card + visual)
        add("reference skills dir", "gone", "card", lambda: self.moved(skills), card + visual)
        add("reference skill", "holds a link", "card", lambda: self.linked(skills / "steer-card"), card)
        add("reference skill", "cut: bytes hashed, its side only", "card", lambda: self.heavy(skills / "steer-card"), card)
        # A skill the release holds and this Steer does not ship has nothing to be compared with. It is still part
        # of the release every account runs, so it needs a full hash of its own before anything is called equal.
        # (Matching world only: these add a skill, and the value that differs in the other world is elsewhere.)
        extra = ["release.steer-extra"]
        add("release-only skill", "cut: over the hash budget", "", self.release_only(
            lambda folder: (folder / "big.bin").write_bytes(b"x" * (ac.MAX_FILE_BYTES + 1))), extra)
        add("release-only skill", "0o700", "", self.release_only(lambda folder: os.chmod(folder, 0o700)), extra)
        add("release-only skill", "SKILL.md 0o600", "", self.release_only(
            lambda folder: os.chmod(folder / "SKILL.md", 0o600)), extra)
        add("release-only skill", "link inside release", "", self.release_only(
            lambda folder: (folder / "more.md").symlink_to(self.root / "mise.lock")), extra)
        return out

    def release_only(self, spoil):
        """A skill that is only in the release, with something about it that leaves it without a full hash."""
        def run():
            folder = _skill(self.shared / "skills", "steer-extra")
            spoil(folder)
            self.mark()

            def undo() -> None:
                os.chmod(folder, 0o755)
                shutil.rmtree(folder)
                self.mark()
            return undo
        return run

    def written(self, path: Path, text: str, mode: int = 0o644):
        path.write_text(text)
        os.chmod(path, mode)
        return path.unlink

    def folder(self, path: Path):
        path.mkdir()
        return path.rmdir

    def moved(self, path: Path):
        aside = self.kept / f"{len(list(self.kept.iterdir()))}-{path.name}"
        path.rename(aside)
        return lambda: aside.rename(path)

    def linked(self, folder: Path):
        (folder / "extra").symlink_to(self.root)  # a link in a skill: the skill cannot be hashed
        return (folder / "extra").unlink

    def heavy(self, folder: Path):
        """This Steer's copy of one skill grows past what is hashed, and the release's does not."""
        (folder / "big.bin").write_bytes(b"x" * 8192)
        stop = self.limit("MAX_ACCOUNT_BYTES", 4096)

        def undo() -> None:
            stop()
            (folder / "big.bin").unlink()
        return undo

    def package_json_is_a_folder(self):
        """A folder where the package.json should be, and a readable package.json one level up that names the tool."""
        version = json.loads(self.package_json.read_text())["version"]
        back = self.moved(self.package_json)
        self.package_json.mkdir()
        upper = self.package.parent / "package.json"
        upper.write_text(json.dumps({"name": "all", "version": version, "bin": {"codex": "codex/bin/codex.js"}}))

        def undo() -> None:
            upper.unlink()
            self.package_json.rmdir()
            back()
        return undo

    def test_nothing_is_stated_from_what_its_audience_cannot_read(self) -> None:
        report, doc, human = self.look()
        self.assertEqual((doc["verdict"], self.kinds(report)), ("pass", {}), "the world is clean before anything is closed")
        clean = json.dumps(report["shared_release"]) + json.dumps(report["shared_tools"]) + json.dumps(report["accounts"])
        ran = 0
        for differs_world in (False, True):
            for name, how, differs, close, claims, closed in self.cases():
                if differs_world and not (closed and differs):
                    continue
                with self.subTest(object=name, how=how, world="differs" if differs_world else "matches"):
                    restore, token = self.differ(differs) if differs_world else ((lambda: None), "")
                    try:
                        if differs_world:
                            # Open, the different value is read and reported: the case below can tell.
                            before, _doc, _human = self.look()
                            self.assertTrue(self.DIFFERS & set(self.kinds(before)), self.kinds(before))
                            self.assertIn(token, json.dumps(before))
                        undo = close()
                        try:
                            report, doc, human = self.look()
                        finally:
                            undo()
                    finally:
                        restore()
                    ran += 1
                    everything = json.dumps(report) + json.dumps(doc) + human
                    self.assertNotIn(OTHER[:12], everything, "a packed ref the branch has moved on from is never the answer")
                    if not closed:
                        # Every account can still read it (a folder that is only passed through): nothing changes.
                        self.assertEqual(doc["verdict"], "pass")
                        self.assertEqual(json.dumps(report["shared_release"]) + json.dumps(report["shared_tools"])
                                         + json.dumps(report["accounts"]), clean)
                        continue
                    self.assertEqual([c for c in claims if self.said(report, c)], [],
                                     {c: self.said(report, c) for c in claims})
                    self.assertEqual([c for c in claims if self.check_row(doc, c) == "pass"], [], "no row passes on it")
                    self.assertEqual((doc["verdict"] == "pass", doc["ok"]), (False, False))
                    self.assertNotIn("Result: PASS", human)
                    self.assertEqual(self.DIFFERS & set(self.kinds(report)), set(), "not read is never worded as different")
                    if token:
                        self.assertNotIn(token, everything, "what its audience cannot read is printed nowhere")
        self.assertGreater(ran, 100)
        report, doc, _human = self.look()
        self.assertEqual((doc["verdict"], self.kinds(report)), ("pass", {}), "every case put back what it closed")


class SoloInstallTests(CurrencyBase):
    """A solo install (runtime.single_user, nothing configured under runtime.agent_currency) checks this Steer's own
    tools and skills, and nothing that belongs to a multi-account fleet."""

    def setUp(self) -> None:
        super().setUp()
        self.settings = {}
        self.workspaces = [{"id": "ops", "kind": "system"}, {"id": "shop", "kind": "workspace"},
                           {"id": "studio", "kind": "workspace"}]
        build = self.home / ".local/share/claude/versions/2.1.347"
        build.parent.mkdir(parents=True)
        build.write_text("#!/bin/sh\n")
        os.chmod(build, 0o755)
        (self.home / ".local/bin").mkdir(parents=True)
        (self.home / ".local/bin/claude").symlink_to(build)
        self.which = {"claude": str(self.home / ".local/bin/claude")}
        # The skills CLI links the skill straight to this Steer's own copy.
        (self.home / ".claude/skills").mkdir(parents=True)
        (self.home / ".claude/skills/steer-card").symlink_to(self.repo / "skills/steer-card")

    def cfg(self) -> dict:
        return {"local_owner": "ops", "workspaces": self.workspaces, "runtime": {"single_user": True}}

    def env(self) -> steer_setup.Env:
        env = super().env()
        env.system = "Darwin"
        return env

    def test_doctor_is_clean_with_no_pin_noise_and_no_account_walk(self) -> None:
        for all_accounts in (False, True):
            with self.subTest(all_accounts=all_accounts), \
                    mock.patch.object(ac, "_username", return_value="operator"), \
                    mock.patch.object(ac, "_account_home", side_effect=AssertionError("walked a fleet account")), \
                    mock.patch.object(steer_config, "load_steer_config", return_value=self.cfg()):
                res = ac.run_doctor(SimpleNamespace(all=all_accounts), self.env())
            self.assertEqual((res["verdict"], res["ok"], res["complete"]), ("pass", True, True))
            rows = {c["id"]: c["status"] for c in res["phases"]["agents"]}
            self.assertEqual(rows, {"pins": "skip", "operator.tools": "pass", "operator.skills": "pass",
                                    "operator.hygiene": "pass"})
            self.assertEqual([a["account"] for a in res["agents"]["accounts"]], ["operator"])
            self.assertEqual(steer_setup.doctor_exit_code(res), 0)

    def test_a_configured_fleet_still_walks_its_accounts(self) -> None:
        self.settings = {"skill_dirs": [".claude/skills"]}

        def cfg() -> dict:
            return {"local_owner": "ops", "workspaces": self.workspaces,
                    "runtime": {"agent_currency": ac.validate_settings(self.settings)}}
        self.cfg = cfg
        homes = {"shop-agent": self.root / "shop-home"}
        with mock.patch.object(ac, "_username", return_value="operator"), \
                mock.patch.object(ac, "_account_home", side_effect=homes.get):
            report = ac.collect(self.cfg(), self.env(), now=NOW, all_accounts=True)
        self.assertEqual([a["account"] for a in report["accounts"]], ["operator", "shop-agent"])


class RealEntryTests(unittest.TestCase):
    """The real `steer` entry point, with a scratch home and state: the agents phase changes neither and runs nothing."""

    INSTALLED_VERSION = "9.8.7"

    def setUp(self) -> None:
        _plain_umask(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(os.path.realpath(self.tmp.name))
        self.home, self.state, self.bin = self.root / "home", self.root / "state", self.root / "bin"
        for folder in (self.home, self.state, self.bin):
            folder.mkdir()
        self.install = self.root / "install"
        self.install.mkdir()
        # Use the real entry point in a release-style install with its own version marker.
        for source in (*ROOT.glob("*.py"), ROOT / "steer"):
            shutil.copyfile(source, self.install / source.name)
        shutil.copytree(ROOT / "skills", self.install / "skills")
        (self.install / "VERSION").write_text(self.INSTALLED_VERSION + "\n")
        self.marker = self.root / "a-tool-was-run"
        # Stand-ins for every agent CLI, first on PATH, with no install path to read a version from. Running one
        # leaves a mark.
        for tool in ("claude", "codex", "hc", "mb", "cf", "wrangler"):
            script = self.bin / tool
            script.write_text(f"#!/bin/sh\necho ran >> '{self.marker}'\necho '{tool} 9.9.9'\n")
            os.chmod(script, 0o755)
        _skill(self.home / ".agents/skills", "steer-card", "# An old copy\n")

    def steer(self, *argv: str, state: Path | None = None) -> subprocess.CompletedProcess:
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home), "LANG": "C.UTF-8",
               "STEER_STATE_DIR": str(state or self.state), "STEER_TEST_ISOLATION": "1"}
        return subprocess.run([sys.executable, "-B", str(self.install / "steer"), *argv], env=env, cwd=str(self.root),
                              capture_output=True, text=True, timeout=120)

    def test_empty_state_stays_empty_and_no_tool_is_run(self) -> None:
        home_before = _tree(self.home)
        for argv in (("doctor", "--phase", "agents", "--json"), ("doctor", "--phase", "agents"),
                     ("doctor", "--phase", "agents", "--all", "--json")):
            with self.subTest(argv=argv):
                proc = self.steer(*argv)
                self.assertIn(proc.returncode, (0, 1), proc.stderr)
                self.assertEqual(_tree(self.state), [], "the phase wrote into an empty state dir")
                self.assertEqual(_tree(self.home), home_before)
                self.assertFalse(self.marker.exists(), "an agent CLI was executed")
                self.assertNotIn("steer note:", proc.stderr)
        doc = json.loads(self.steer("doctor", "--phase", "agents", "--json").stdout)
        self.assertEqual((doc["phase"], doc["agents"]["schema"]), ("agents", ac.SCHEMA))
        self.assertNotIn("notice", doc)
        tools = {t["tool"]: t for t in doc["agents"]["accounts"][0]["tools"]}
        self.assertEqual((tools["hc"]["path"], tools["hc"]["version"]), (str(self.bin / "hc"), ""))
        # A state dir that is not there is not created either.
        absent = self.root / "no-state-yet"
        self.assertIn(self.steer("doctor", "--phase", "agents", "--json", state=absent).returncode, (0, 1))
        self.assertFalse(absent.exists())

    def test_seeded_state_is_not_read_into_a_notice_and_not_rewritten(self) -> None:
        stamp = self.state / "cli-seen.json"
        stamp.write_text(json.dumps({"key": "marker:an-older-install:", "version": "0.0.1", "note": "seen-before"}))
        note = self.state / ac.NOTE_FILENAME
        note.write_text(json.dumps({"schema": ac.NOTE_SCHEMA, "digest": "not-seen-yet", "summary": "agent currency: 3 drift items"}))
        before = (_tree(self.state), stamp.read_bytes(), note.read_bytes())
        for argv in (("doctor", "--phase", "agents", "--json"), ("doctor", "--phase", "agents")):
            with self.subTest(argv=argv):
                proc = self.steer(*argv)
                self.assertIn(proc.returncode, (0, 1), proc.stderr)
                self.assertEqual((_tree(self.state), stamp.read_bytes(), note.read_bytes()), before)
                self.assertNotIn("steer note:", proc.stderr)
                if "--json" in argv:
                    self.assertNotIn("notice", json.loads(proc.stdout))
        self.assertFalse(self.marker.exists())
        # The doctor did not use the pending line up: the next ordinary command still says it, once.
        proc = self.steer("version")
        self.assertIn(f"steer note: Steer changed 0.0.1 -> {self.INSTALLED_VERSION}.", proc.stderr)
        self.assertNotEqual(stamp.read_bytes(), before[1])

    def test_a_state_dir_that_is_not_the_accounts_alone_gets_no_stamp_and_no_line(self) -> None:
        seeded = json.dumps({"key": "marker:an-older-install:", "version": "0.0.1"})
        real = self.root / "real-state"
        real.mkdir()
        (real / "cli-seen.json").write_text(seeded)
        (self.root / "linked-state").symlink_to(real)
        (self.state / "cli-seen.json").write_text(seeded)
        os.chmod(self.state, 0o770)
        for state, folder in ((self.root / "linked-state", real), (self.state, self.state)):
            with self.subTest(state=state.name):
                before = _tree(folder)
                proc = self.steer("version", state=state)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertNotIn("steer note:", proc.stderr)
                self.assertEqual((_tree(folder), (folder / "cli-seen.json").read_text()), (before, seeded))
        # Private again, the same seeded stamp is believed and the pending line is said.
        os.chmod(self.state, 0o700)
        self.assertIn(f"steer note: Steer changed 0.0.1 -> {self.INSTALLED_VERSION}.", self.steer("version").stderr)

    def test_a_stamp_that_is_a_fifo_never_blocks_a_command(self) -> None:
        os.mkfifo(self.state / "cli-seen.json")
        proc = self.steer("version")  # times out on a reader that opens the FIFO and waits for a writer
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("steer note:", proc.stderr)
        self.assertIn(self.steer("doctor", "--phase", "agents", "--json").returncode, (0, 1))


class GuardTests(CurrencyBase):
    def setUp(self) -> None:
        super().setUp()
        # Every open of the database makes its folder private, so it gets a folder of its own: the temp root stands
        # in for `/` here and has to stay open to all.
        (self.root / "db").mkdir()
        self.db = self.root / "db" / "desk.db"
        self.daemon = desk_d.DeskDaemon(self.db)
        self.addCleanup(self.daemon.close)
        self.config = steer_config.load_steer_config(use_starter_only=True)
        self.config["runtime"]["agent_currency"] = ac.validate_settings(self.settings)
        self.config["runtime"]["snapshot_dir"] = str(self.root / "snap")
        self.snap = self.root / "snap"
        (self.snap / "product").mkdir(parents=True)
        self.state = self.home / ".local/state/desk"
        self.err = ""

    def guard(self, now: float = NOW) -> str:
        err = io.StringIO()
        with mock.patch.object(ac, "_username", return_value="operator"), \
                mock.patch.object(ac, "_account_home", return_value=None), redirect_stderr(err):
            try:
                return ac.run_guard(self.config, db_path=self.db, now=now, env=self.env())
            finally:
                self.err = err.getvalue()

    def cards(self) -> list:
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute("SELECT kind, topic_key, subject, status FROM items ORDER BY id").fetchall()

    def guard_state(self) -> dict:
        with closing(sqlite3.connect(self.db)) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (ac.GUARD_META_KEY,)).fetchone()
        return json.loads(row[0]) if row else {}

    def drift(self) -> None:
        """Something every account shares is behind (for two hours: no card yet), so every recipient gets a note."""
        self.state.mkdir(parents=True, exist_ok=True)
        self.publish_shared(OTHER)
        stamp = NOW - 2 * 3600
        os.utime(self.shared, (stamp, stamp))
        os.utime(self.repo / "VERSION", (stamp, stamp))

    def test_the_guard_checks_the_operator_account_only(self) -> None:
        # A workspace account with a readable home and a stale copy: the guard must not look at it.
        peer = self.root / "shop-home"
        _skill(peer / ".agents/skills", "steer-card", "# A peer's old copy\n")
        _public(peer)
        self.config["workspaces"].append({"id": "shop", "letter": "S", "kind": "workspace"})
        self.state.mkdir(parents=True)
        err = io.StringIO()
        with mock.patch.object(ac, "_username", return_value="operator"), \
                mock.patch.object(ac, "_account_home", return_value=peer) as homes, \
                mock.patch.object(ac, "collect", wraps=ac.collect) as collect, redirect_stderr(err):
            self.assertEqual(ac.run_guard(self.config, db_path=self.db, now=NOW, env=self.env()), "quiet")
        self.assertIs(collect.call_args.kwargs["all_accounts"], False)
        homes.assert_not_called()
        self.assertEqual(list(self.state.iterdir()), [])
        spec = {row["id"]: row for row in steer_presets.build_preset_views(self.daemon.conn, now_ts=NOW, config=self.config)}
        self.assertNotIn("--all", spec["agent-currency"]["script_name"])

    def test_a_workspace_note_carries_only_what_every_account_shares(self) -> None:
        self.state.mkdir(parents=True)
        _skill(self.home / ".agents/skills", "steer-card", "# The operator's own edited copy\n")
        self.assertEqual(self.guard(), "checked")
        self.assertIn("2 drift items", ac.read_note(self.state / ac.NOTE_FILENAME)["summary"])
        self.assertEqual(list((self.snap / "product").iterdir()), [], "the operator's own copies are not a workspace's news")
        self.publish_shared(OTHER)
        stamp = NOW - 2 * 3600
        os.utime(self.shared, (stamp, stamp))
        os.utime(self.repo / "VERSION", (stamp, stamp))
        self.assertEqual(self.guard(now=NOW + 60), "checked")
        mine = ac.read_note(self.state / ac.NOTE_FILENAME)
        theirs = ac.read_note(self.snap / "product" / ac.NOTE_FILENAME)
        self.assertEqual((mine["summary"], theirs["summary"]), ("agent currency: 3 drift items", "agent currency: 1 drift items"))
        self.assertNotEqual(mine["digest"], theirs["digest"])
        self.assertEqual(theirs["lines"][0], "1 items: shared-release-stale 1.")

    def test_a_linked_workspace_dir_is_refused_not_followed_and_tried_again(self) -> None:
        self.drift()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.snap / "product").rmdir()
        (self.snap / "product").symlink_to(elsewhere)
        self.assertEqual(self.guard(), "checked")
        self.assertEqual(list(elsewhere.iterdir()), [], "nothing is written through the link")
        digest = ac.read_note(self.state / ac.NOTE_FILENAME)["digest"]
        self.assertTrue(digest)
        self.assertIn("note not published for product: refused", self.err)
        self.assertEqual(self.guard_state()["notes"], {"operator": digest})
        # The dir becomes a real one: the next pass writes that note only, and leaves the operator's alone.
        (self.snap / "product").unlink()
        (self.snap / "product").mkdir()
        before = os.stat(self.state / ac.NOTE_FILENAME).st_mtime_ns
        self.assertEqual(self.guard(now=NOW + 60), "checked")
        self.assertEqual(ac.read_note(self.snap / "product" / ac.NOTE_FILENAME)["digest"], digest)
        self.assertEqual(os.stat(self.state / ac.NOTE_FILENAME).st_mtime_ns, before)
        self.assertEqual(self.guard_state()["notes"], {"operator": digest, "product": digest})
        self.assertEqual(self.err, "")
        # A linked snapshot base, and a link or a folder where the note file goes, are refused too.
        (self.snap / "personal").mkdir()
        target = self.root / "not-a-note"
        target.write_text("keep")
        (self.snap / "personal" / ac.NOTE_FILENAME).symlink_to(target)
        self.guard(now=NOW + 120)
        self.assertEqual(target.read_text(), "keep")
        self.assertIn("personal: refused", self.err)
        moved = self.root / "snap-real"
        self.snap.rename(moved)
        self.snap.symlink_to(moved)
        (moved / "personal" / ac.NOTE_FILENAME).unlink()
        self.guard(now=NOW + 180)
        self.assertFalse((moved / "personal" / ac.NOTE_FILENAME).exists())
        self.assertIn("personal: refused", self.err)

    def test_a_stale_shared_tool_cards_the_operator_whatever_its_own_path_finds(self) -> None:
        self.state.mkdir(parents=True)
        lock = self.root / "mise.lock"
        lock.write_text('[[tools.codex]]\nversion = "2.0.0"\n')
        config = self.root / "config.toml"
        config.write_text('[tools]\ncodex = "2.0.0"\n')
        self.settings.update(shared_pins=str(lock), operator_pins=str(config))
        self.config["runtime"]["agent_currency"] = ac.validate_settings(self.settings)
        (self.opt / "bin/codex").symlink_to(self.install(self.opt, "codex", "1.0.0"))
        self.which = {"codex": self.install(self.home, "codex", "2.0.0")}  # a healthy private copy, first on PATH
        self.assertEqual(self.guard(), "checked")
        self.assertEqual([(c[0], c[1], c[3]) for c in self.cards()], [("action", ac.GUARD_TOPIC, "open")])
        theirs = ac.read_note(self.snap / "product" / ac.NOTE_FILENAME)
        self.assertIn("the shared codex 1.0.0 is not the reviewed pin 2.0.0", theirs["lines"])
        self.assertIn("root steps carded to the operator", theirs["summary"])

    def test_a_linked_state_dir_or_a_link_above_the_snapshot_base_is_never_written_through(self) -> None:
        self.drift()
        # The operator's state dir is a link the operator made (not root): where it leads is not trusted.
        elsewhere = self.root / "state-elsewhere"
        self.state.rename(elsewhere)
        self.state.symlink_to(elsewhere)
        self.assertEqual(self.guard(), "checked")
        self.assertEqual(list(elsewhere.iterdir()), [], "nothing is written through the linked state dir")
        self.assertIn("note not published for operator: refused", self.err)
        self.assertTrue(ac.read_note(self.snap / "product" / ac.NOTE_FILENAME)["digest"], "the others are not held back")
        self.state.unlink()
        elsewhere.rename(self.state)
        (self.snap / "product" / ac.NOTE_FILENAME).unlink()
        # A link above the snapshot base: the base and the workspace dir are real, the way to them is not.
        (self.root / "via").symlink_to(self.root)
        self.config["runtime"]["snapshot_dir"] = str(self.root / "via" / "snap")
        self.assertEqual(self.guard(now=NOW + 60), "checked")
        self.assertEqual(list((self.snap / "product").iterdir()), [], "nothing is written past the linked ancestor")
        self.assertIn("note not published for product: refused", self.err)
        self.assertTrue(ac.read_note(self.state / ac.NOTE_FILENAME)["digest"])
        # A snapshot dir that is not an absolute path names no recipients at all.
        self.config["runtime"]["snapshot_dir"] = "snap"
        self.assertEqual([t["id"] for t in ac.note_targets(self.config, self.state)], ["operator"])

    def test_a_folder_others_may_write_is_never_a_destination(self) -> None:
        self.drift()
        product = self.snap / "product"
        cases = ((product, 0o770, product, "product"), (product, 0o757, product, "product"),
                 (self.snap, 0o775, product, "product"), (self.state, 0o770, self.state, "operator"),
                 (self.state.parent, 0o775, self.state, "operator"))
        for step, (folder, mode, dest, who) in enumerate(cases):
            with self.subTest(folder=str(folder.relative_to(self.root)), mode=oct(mode)):
                for old in (product / ac.NOTE_FILENAME, self.state / ac.NOTE_FILENAME):
                    old.unlink(missing_ok=True)
                os.chmod(folder, mode)
                try:
                    self.assertEqual(self.guard(now=NOW + step), "checked")
                finally:
                    os.chmod(folder, 0o755)
                self.assertEqual(list(dest.iterdir()), [], "a note was written where others may write")
                self.assertIn(f"note not published for {who}: refused", self.err)
        # The supported shape still works: the operator's folder, readable by the workspace's group, setgid.
        os.chmod(product, 0o2750)
        self.assertEqual(self.guard(now=NOW + 60), "checked")
        self.assertEqual(self.err, "")
        self.assertEqual(os.stat(product / ac.NOTE_FILENAME).st_mode & 0o777, 0o640)
        self.assertEqual(os.stat(self.state / ac.NOTE_FILENAME).st_mode & 0o777, 0o600)

    def test_a_destination_is_this_users_own_folder_reached_by_folders_only_it_or_root_could_change(self) -> None:
        self.state.mkdir(parents=True)
        fd, why = ac.open_owned_dir(self.state)
        self.assertEqual(why, "")
        os.close(fd)
        with mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1):  # every folder is now somebody else's
            self.assertEqual(ac.open_owned_dir(self.state), (None, "refused"))
        self.assertEqual(ac.open_owned_dir(self.state / "nope"), (None, "absent"))
        self.assertEqual(ac.open_owned_dir("relative/path"), (None, "refused"))
        self.assertEqual(ac.open_owned_dir(self.repo / "VERSION"), (None, "refused"))
        made = self.state / "a/b"
        fd, why = ac.open_owned_dir(made, create=True)
        self.assertEqual(why, "")
        os.close(fd)
        self.assertEqual([os.stat(p).st_mode & 0o777 for p in (made.parent, made)], [0o700, 0o700])
        # The operator's own note is read only from such a folder.
        (self.state / ac.NOTE_FILENAME).write_text(json.dumps({"schema": ac.NOTE_SCHEMA, "digest": "d", "summary": "s"}))
        self.assertEqual(ac.read_note(self.state / ac.NOTE_FILENAME, own=True)["digest"], "d")
        os.chmod(self.state, 0o770)
        self.assertEqual(ac.read_note(self.state / ac.NOTE_FILENAME, own=True), {})

    def test_a_workspace_reads_its_note_only_from_the_publishers_own_folder(self) -> None:
        self.drift()
        product = self.snap / "product"
        os.chmod(product, 0o2750)  # the supported shape: the operator's folder, readable by the workspace's group
        self.assertEqual(self.guard(), "checked")
        theirs = product / ac.NOTE_FILENAME
        self.assertEqual(os.stat(theirs).st_mode & 0o777, 0o640)
        digest = ac.read_note(theirs)["digest"]
        self.assertTrue(digest)
        # The same note through a link somebody made on the way is not believed.
        (self.root / "via").symlink_to(self.snap)
        self.assertEqual(ac.read_note(self.root / "via" / "product" / ac.NOTE_FILENAME), {})
        # Nor is a note, or a folder, that its group or anyone else may write.
        for path, modes, back in ((theirs, (0o660, 0o646), 0o640), (product, (0o2770, 0o757), 0o2750), (self.snap, (0o775,), 0o755)):
            for mode in modes:
                with self.subTest(path=path.name, mode=oct(mode)):
                    os.chmod(path, mode)
                    try:
                        self.assertEqual(ac.read_note(theirs), {})
                    finally:
                        os.chmod(path, back)
        # A folder above that may only be passed through, not listed, is no obstacle: the note is opened by name.
        for mode in (0o111, 0o711, 0o511):
            with self.subTest(base=oct(mode)):
                os.chmod(self.snap, mode)
                try:
                    self.assertEqual(ac.read_note(theirs)["digest"], digest)
                finally:
                    os.chmod(self.snap, 0o755)
        # Nor a link where the note should be, nor a file with a second name somewhere else.
        elsewhere = self.root / "elsewhere.json"
        theirs.rename(elsewhere)
        theirs.symlink_to(elsewhere)
        self.assertEqual(ac.read_note(theirs), {})
        theirs.unlink()
        os.link(elsewhere, theirs)
        self.assertEqual(ac.read_note(theirs), {})
        theirs.unlink()
        elsewhere.rename(theirs)
        self.assertEqual(ac.read_note(theirs)["digest"], digest)

    def test_a_published_folder_is_one_that_root_handed_to_its_owner(self) -> None:
        def folder(uid: int, mode: int) -> SimpleNamespace:
            return SimpleNamespace(st_uid=uid, st_mode=stat.S_IFDIR | mode)

        me, operator, other = 2001, 1000, 3000
        ok = ac._published_chain_ok
        root, tmp = folder(0, 0o755), folder(0, 0o1777)
        self.assertTrue(ok([root, folder(0, 0o755), folder(operator, 0o2750)], me), "root's base, the operator's folder")
        self.assertTrue(ok([root, folder(operator, 0o750), folder(operator, 0o750)], me), "under the operator's own tree")
        self.assertTrue(ok([root, tmp, folder(me, 0o700)], me), "the reader's own folder in /tmp")
        self.assertFalse(ok([root, tmp, folder(other, 0o755)], me), "anybody can make a folder of their own in /tmp")
        self.assertFalse(ok([root, tmp, folder(other, 0o755), folder(other, 0o755)], me))
        self.assertFalse(ok([root, folder(other, 0o755), folder(operator, 0o750)], me), "a third account's folder above")
        self.assertFalse(ok([root, folder(0, 0o775), folder(operator, 0o750)], me), "a folder above that a group may write")
        self.assertFalse(ok([root, folder(0, 0o755), folder(operator, 0o2770)], me), "a folder its group may write")
        self.assertFalse(ok([root, folder(0, 0o755), SimpleNamespace(st_uid=operator, st_mode=stat.S_IFREG | 0o640)], me))
        self.assertFalse(ok([], me))

    def test_a_note_that_vanished_is_written_again_with_unchanged_findings(self) -> None:
        self.drift()
        self.assertEqual(self.guard(), "checked")
        mine, theirs = self.state / ac.NOTE_FILENAME, self.snap / "product" / ac.NOTE_FILENAME
        digest = ac.read_note(theirs)["digest"]
        self.assertEqual(self.guard_state()["notes"], {"operator": ac.read_note(mine)["digest"], "product": digest})
        theirs.unlink()  # a reboot empties /run; the findings and the stored digests are what they were
        self.assertEqual(self.guard(now=NOW + 60), "checked")
        self.assertEqual(ac.read_note(theirs).get("digest"), digest, "the note that vanished was not put back")
        # The whole folder goes and comes back.
        shutil.rmtree(self.snap / "product")
        self.assertEqual(self.guard(now=NOW + 120), "checked")
        self.assertNotIn("product", self.guard_state()["notes"])
        (self.snap / "product").mkdir()
        self.assertEqual(self.guard(now=NOW + 180), "checked")
        self.assertEqual(ac.read_note(theirs).get("digest"), digest)
        # A note there that no longer says what was published is put right, and so is the operator's own.
        theirs.write_text(json.dumps({"schema": ac.NOTE_SCHEMA, "digest": digest, "summary": "all fine", "lines": []}))
        os.chmod(theirs, 0o640)
        mine.unlink()
        self.assertEqual(self.guard(now=NOW + 240), "checked")
        self.assertNotEqual(ac.read_note(theirs)["summary"], "all fine")
        self.assertTrue(ac.read_note(mine)["digest"])
        self.assertEqual(self.err, "")

    @unittest.skipIf(os.geteuid() == 0, "root can write into a read-only directory")
    def test_one_failed_recipient_is_retried_and_does_not_mark_the_others(self) -> None:
        self.drift()
        (self.snap / "personal").mkdir()
        os.chmod(self.snap / "product", 0o555)
        self.addCleanup(os.chmod, self.snap / "product", 0o755)
        self.assertEqual(self.guard(), "checked")
        first_err = self.err
        digest = ac.read_note(self.state / ac.NOTE_FILENAME)["digest"]
        self.assertEqual(ac.read_note(self.snap / "personal" / ac.NOTE_FILENAME)["digest"], digest)
        self.assertEqual(list((self.snap / "product").iterdir()), [])
        os.chmod(self.snap / "product", 0o755)
        self.assertEqual(self.guard(now=NOW + 60), "checked")
        self.assertEqual(ac.read_note(self.snap / "product" / ac.NOTE_FILENAME).get("digest"), digest,
                         "the recipient that failed is written on the next pass")
        self.assertIn("product: failed", first_err)
        self.assertEqual(self.guard_state()["notes"], {"operator": digest, "personal": digest, "product": digest})
        self.assertEqual([p.name for p in (self.snap / "product").iterdir()], [ac.NOTE_FILENAME], "no temp file is left")

    def test_a_temp_file_the_writer_did_not_make_is_left_alone(self) -> None:
        self.drift()
        foreign = self.state / f".{ac.NOTE_FILENAME}.{os.getpid()}.tmp"
        foreign.write_text("someone else's")
        with mock.patch("secrets.token_hex", return_value=str(os.getpid())):  # force the name collision
            self.assertEqual(self.guard(), "checked")
        self.assertEqual(foreign.read_text(), "someone else's")
        self.assertFalse((self.state / ac.NOTE_FILENAME).exists())
        self.assertIn("operator: failed", self.err)
        self.assertNotIn("operator", self.guard_state()["notes"])
        self.assertEqual(self.guard(now=NOW + 60), "checked")
        self.assertTrue(ac.read_note(self.state / ac.NOTE_FILENAME)["digest"])
        self.assertEqual(foreign.read_text(), "someone else's")

    def test_crossing_a_day_rewrites_the_note_to_say_the_operator_has_a_card(self) -> None:
        self.state.mkdir(parents=True)
        self.publish_shared(OTHER)
        stamp = NOW - 2 * 3600
        os.utime(self.shared, (stamp, stamp))
        os.utime(self.repo / "VERSION", (stamp, stamp))
        self.assertEqual(self.guard(), "checked")
        early = ac.read_note(self.state / ac.NOTE_FILENAME)
        self.assertEqual(self.cards(), [])
        self.assertIn("Nothing here needs the operator", early["lines"][-1])
        self.assertNotIn("carded", early["summary"])
        # Same findings a day later, but now they need the operator: that is a new note for every reader.
        self.assertEqual(self.guard(now=NOW + 30 * 3600), "checked")
        late = ac.read_note(self.state / ac.NOTE_FILENAME)
        self.assertEqual(len(self.cards()), 1)
        self.assertNotEqual(late["digest"], early["digest"])
        self.assertIn("The operator has a card", late["lines"][-1])
        self.assertIn("root steps carded to the operator", late["summary"])
        self.assertEqual(ac.read_note(self.snap / "product" / ac.NOTE_FILENAME)["digest"], late["digest"])
        before = os.stat(self.state / ac.NOTE_FILENAME).st_mtime_ns
        self.assertEqual(self.guard(now=NOW + 54 * 3600), "checked")
        self.assertEqual(os.stat(self.state / ac.NOTE_FILENAME).st_mtime_ns, before, "an unchanged note is not rewritten")
        self.assertEqual(len(self.cards()), 1)

    def test_something_not_verified_is_never_a_quiet_pass(self) -> None:
        self.state.mkdir(parents=True)
        self.settings["operator_pins"] = str(self.root / "gone.toml")
        self.config["runtime"]["agent_currency"] = ac.validate_settings(self.settings)
        self.assertEqual(self.guard(), "checked")
        note = ac.read_note(self.state / ac.NOTE_FILENAME)
        self.assertEqual(note["summary"], "agent currency: 1 items not checked")
        self.assertEqual(self.cards(), [])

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
        self.assertEqual(rows["agent-currency"]["script_name"], "steer doctor --phase agents")


if __name__ == "__main__":
    unittest.main()
