#!/usr/bin/env python3
"""steer restart-check: the 15 minute save, Ready, the check after a restart, Recover, and doctor's login check.

Agents are real throwaway processes (test_herdr_recovery.AgentFixture) with real conversation files in a temp home.
A restart is a new boot id, a later start time and a new terminal list. `hc` is a recorder: nothing real is started."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import hc_transport
import herdr_recovery
import inbox_sync
import restart_check as rc
import steer_cli
import steer_setup
import system_status
from test_herdr_recovery import SESSION, AgentFixture
from test_steer_setup import _by_id

OTHER = "89abcdef-0123-4567-89ab-cdef01234567"
T0 = 1_790_000_000.0
JARGON = ("boot id", "daemon", "roster", "fleet", "keyring", "session file", "cold boot", "—", "–", "role")


def iso(at):
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat().replace("+00:00", "Z")


class RestartFixture(AgentFixture):
    def setUp(self):
        super().setUp()
        short = tempfile.mkdtemp(prefix="rc-", dir="/tmp")  # a socket path must stay short
        self.addCleanup(shutil.rmtree, short, True)
        self.sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.sock.close)
        self.sock.bind(f"{short}/s")
        self.sock.listen(64)
        self.lock = self.state / "core.lock"
        self.lock.write_text(f"{short}/s\n")
        self.steer = Path(short) / "steer"
        self.steer.mkdir(mode=0o700)
        self.db = self.steer / "desk.db"
        desk_d.DeskDaemon(db_path=self.db).close()
        self.now, self.boot, self.booted, self.fleet = T0, "boot-one", T0 - 86400, []
        self.calls, self.on_hc = [], lambda argv: None
        self.m = rc.Machine(home=self.home, uid=os.getuid(), environ={"PATH": "/nonexistent"}, state_dir=self.steer,
                            fleet=lambda: self.fleet, run=self.fake_run, sleep=self.sleep, clock=lambda: self.now)
        self.config = {"local_owner": desk_d.LOCAL_OWNER}
        self.pushes = []
        for patch in (mock.patch.object(rc, "boot_info", lambda m: (self.boot, self.booted)),
                      mock.patch.object(steer_cli, "push_new_local_card",
                                        lambda daemon, **kw: self.pushes.append(kw["code"]) or {})):
            patch.start()
            self.addCleanup(patch.stop)
        self.claude, self.codex = self.home / ".claude", self.home / ".codex"
        self.claude.mkdir(mode=0o700, exist_ok=True)
        self.tool = self.home / ".local/bin/hc-boot"
        self.tool.parent.mkdir(parents=True, exist_ok=True)
        self.tool.write_text("")
        self.tool.chmod(0o700)

    def sleep(self, seconds):
        self.now += seconds

    def fake_run(self, argv, **kw):
        if Path(argv[0]).name == "systemctl":
            return SimpleNamespace(returncode=0, stdout="running\n")
        if Path(argv[0]).name == "hc-boot":
            self.assertEqual(argv[1:], ["check"])  # the only hc-boot command that runs nothing
            return self.hc_boot()
        self.calls.append(argv[1:])
        self.on_hc(argv)
        return SimpleNamespace(returncode=0, stdout="")

    def hc_boot(self):
        """hc-boot's own answer for a start list it accepts."""
        roles = json.loads((self.home / ".config/herdr-core/boot.json").read_text())["roles"]
        return self.boot_answer(*({"name": r["name"], "enabled": r.get("enabled", True), "cwd": r.get("cwd", str(self.home)),
                                   "handoff_ok": True if r.get("steer_checkpoint_boot") else None} for r in roles))

    def boot_answer(self, *roles, code=0, **top):
        return SimpleNamespace(returncode=code, stdout=json.dumps(
            {"type": "hc_boot_check", "hc_bin_ok": True, "roles": list(roles), **top}))

    def write(self, login, last, conversation=SESSION, kind="claude", first=None):
        """A conversation whose last real message is `last`, plus the undated rows a resume appends. File time: now."""
        row = {"claude": "user", "codex": "response_item"}[kind]
        path = (Path(login) / "projects/-work" / f"{conversation}.jsonl" if kind == "claude"
                else Path(login) / "sessions/2026/12/22" / f"rollout-2026-12-22T00-00-00-{conversation}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"type": row, "timestamp": iso(first or last - 60)}, {"type": row, "timestamp": iso(last)},
                {"type": "file-history-snapshot"}, {"type": "last-prompt", "note": "x" * 300}]
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return path

    def agent(self, name, *, login=None, conversation=SESSION, kind="claude", record=True, **kw):
        """A kept terminal running an agent on that login, with the resume record its hook would report."""
        words = ["--resume", conversation] if kind == "claude" else ["resume", conversation]
        owner = self.owner(kind, str(login) if login else None, extra=(name, *(words if conversation else ())))
        var = herdr_recovery.ACCOUNT_VARS[kind]
        prefix = [herdr_recovery.ENV, f"{var}={login}"] if login else [herdr_recovery.ENV, "-u", var]
        argv = [*prefix, kind, *words]
        return self.term(name, [(argv, owner)] if record else (), root=owner, launch=[*prefix, kind], **kw)

    def shell(self, name):
        return {**self.term(name, root=self.owner("bash", extra=(name,)), launch=["/bin/bash"]), "address": "t9"}

    def tick(self):
        return rc.tick(self.db, self.config, self.m)

    def restart(self, *terms, after=180):
        self.boot, self.booted = "boot-two", self.now + 60
        self.now = self.booted + after
        self.registry(*terms)

    def cards(self):
        daemon = desk_d.DeskDaemon(db_path=self.db)
        try:
            rows = daemon.conn.execute("SELECT * FROM items ORDER BY id").fetchall()
            return [dict(r) for r in rows]
        finally:
            daemon.close()

    def answer(self, code, note="A: Recover"):
        daemon = desk_d.DeskDaemon(db_path=self.db, now_fn=lambda: dt.datetime.fromtimestamp(self.now, dt.timezone.utc))
        try:
            daemon.decide_item(code, "option", note)
        finally:
            daemon.close()

    def cli(self, *flags, operator=True):
        args = argparse.Namespace(ready=False, snapshot=False, recover=False, all=False, json=False)
        for flag in flags:
            setattr(args, flag, True)
        res = rc.run(args, self.db, operator=operator, m=self.m)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc.print_human(res)
        self.assertPlain(out.getvalue())
        return res, out.getvalue()

    def assertPlain(self, text):
        for word in JARGON:
            self.assertNotIn(word, text.lower())

    def meta(self):
        with rc._state(self.db) as conn:
            return rc._read(conn)


class SaveTests(RestartFixture):
    def test_it_saves_every_fifteen_minutes_with_login_conversation_and_last_message(self):
        self.write(self.backup, T0 - 100)
        self.write(self.codex, T0 - 50, OTHER, "codex")
        self.registry(self.agent("ops-tools", login=self.backup), self.agent("ops-steward", conversation=OTHER, kind="codex"),
                      self.agent("helper", keep=False), self.shell("spare"))
        self.fleet = [{"owner": g, "name": f"{g}-orchestrator", "state": "idle", "app": "codex", "role_kind": "orchestrator"}
                      for g in system_status.GATE_WORKSPACES[:1]]
        self.assertEqual(self.tick(), "saved")
        saved = self.meta()["snapshot"]
        self.assertEqual((saved["boot"], saved["at"]), ("boot-one", T0))
        agents = saved["agents"]
        self.assertEqual(sorted(a["name"] for a in agents.values()),
                         sorted(["ops-steward", "ops-tools", *(f["name"] for f in self.fleet)]))
        tools = agents["ops-tools"]
        self.assertEqual((tools["kind"], tools["login"], tools["conversation"], tools["last_message"]),
                         ("claude", self.backup, SESSION, T0 - 100))  # the message, never the file's own time
        self.assertEqual(tools["argv"], [herdr_recovery.ENV, "CLAUDE_CONFIG_DIR=" + self.backup, "claude", "--resume", SESSION])
        self.assertEqual(agents["ops-steward"]["login"], str(self.codex))
        self.now += 14 * 60
        self.assertEqual(self.tick(), "idle")
        self.now += 61
        self.assertEqual(self.tick(), "saved")
        self.assertEqual(self.cards(), [])
        self.assertEqual(os.stat(self.db).st_mode & 0o077, 0)

    def test_a_save_is_kept_while_the_machine_stops_or_herdr_is_down(self):
        self.write(self.claude, T0)
        self.registry(self.agent("ops-one"))
        self.tick()
        before = self.meta()
        self.now += 1000
        stopping = lambda argv, **kw: SimpleNamespace(returncode=1, stdout="stopping\n")  # noqa: E731
        with mock.patch.object(self.m, "run", stopping):
            self.assertEqual(self.tick(), "idle")
        self.lock.unlink()
        self.assertEqual(self.tick(), "idle")
        self.assertEqual(self.meta(), before)
        with self.assertRaisesRegex(rc.RestartCheckError, "Herdr is not running"):
            self.cli("snapshot")

    def test_a_restart_is_never_saved_over_before_it_was_checked(self):
        self.write(self.claude, T0)
        self.registry(self.agent("ops-one"))
        self.tick()
        self.restart(self.shell("ops-one"), after=30)
        self.assertEqual(self.tick(), "waiting")
        with self.assertRaisesRegex(rc.RestartCheckError, "still checking the last restart"):
            self.cli("snapshot")
        self.assertFalse(self.cli("ready")[0]["saved"])
        self.assertEqual(self.meta()["snapshot"]["boot"], "boot-one")

    def test_the_sync_tick_runs_it_only_for_the_live_database_and_survives_a_failure(self):
        ran = []
        with mock.patch.object(inbox_sync, "run_tick", return_value={}), mock.patch("builtins.print"), \
                mock.patch.object(rc, "tick", side_effect=lambda db: ran.append(db) or "idle"):
            inbox_sync.main(["--db", str(self.db)])
            self.assertEqual(ran, [])
            inbox_sync.main([])
        self.assertEqual(ran, [desk_d.DEFAULT_DB])
        with mock.patch.object(rc, "tick", side_effect=RuntimeError("x")), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(inbox_sync.restart_check_step(self.db), "error")

    def test_one_check_runs_at_a_time(self):
        with rc._state(self.db), self.assertRaisesRegex(rc.RestartCheckError, "another restart check"):
            self.tick()


class ReadyTests(RestartFixture):
    def ready(self, **kw):
        res, text = self.cli("ready", **kw)
        self.assertEqual(rc.exit_code(res), 0 if res["ready"] else 1)
        self.assertTrue(text.startswith("Ready to restart" if res["ready"] else "Not ready to restart."), text)
        return res, text

    def second_copy(self, age=3600):
        marker = self.steer / rc.BACKUP_MARKER
        marker.touch()
        os.utime(marker, (self.now - age, self.now - age))

    def test_ready_needs_proof_of_a_second_copy(self):
        self.write(self.claude, T0)
        self.registry(self.agent("ops-one"))
        res, text = self.ready()
        self.assertEqual((res["ready"], res["backup"]["status"]), (False, "not checked"))
        self.assertIn("Second copy: not checked", text)
        self.second_copy(age=40 * 3600)
        res, text = self.ready()
        self.assertEqual((res["ready"], res["backup"]["status"]), (False, "old"))
        self.assertIn("finished 40 hours ago", text)
        self.second_copy()
        self.assertTrue(self.ready()[0]["ready"])
        marker = self.steer / rc.BACKUP_MARKER
        marker.unlink()
        marker.symlink_to(self.db)  # not a marker the backup wrote
        self.assertFalse(self.ready()[0]["ready"])

    def test_each_missing_piece_is_named(self):
        self.second_copy()
        for why, term in (("conversation is not saved in the claude login", lambda: self.agent("ops-one")),
                          ("cannot tell which conversation", lambda: self.agent("ops-one", conversation=None, record=False)),
                          ("nothing is set to reopen", lambda: self.agent("ops-one", record=False))):
            with self.subTest(why=why):
                self.registry(term())
                res, text = self.ready()
                self.assertFalse(res["ready"])
                self.assertIn(why, text)
                self.write(self.claude, T0)
        self.write(self.backup, T0 + 500)
        self.registry(self.agent("ops-one"))
        self.assertIn("a newer one is in the claude-backup login", self.ready()[1])

    def test_an_agent_that_restarts_from_notes_needs_fresh_notes(self):
        self.second_copy()
        (self.home / ".config/herdr-core").mkdir(parents=True)
        (self.home / ".config/herdr-core/boot.json").write_text(json.dumps({"roles": [
            {"name": "ops-pm", "enabled": True, "keep": True, "argv": ["claude"], "steer_checkpoint_boot": True}]}))
        self.registry(self.agent("ops-pm", conversation=None, record=False))
        self.assertIn("restarts from its notes, and it has none", self.ready()[1])
        folder = self.home / ".config/steer/roles/ops-pm"
        folder.mkdir(parents=True, mode=0o700)
        notes = folder / "checkpoint.md"
        notes.write_text("Task: x\n")
        for part in (folder, folder.parent, folder.parent.parent):
            os.chmod(part, 0o700)
        os.chmod(notes, 0o600)
        self.assertIn("cannot be used: its instructions file is missing", self.ready()[1])
        (folder / "role.md").write_text("Role: ops-pm\n")
        os.chmod(folder / "role.md", 0o600)
        os.utime(notes, (self.now - 7200, self.now - 7200))
        self.assertIn("notes were last saved 2 hours ago", self.ready()[1])
        os.utime(notes, (self.now - 600, self.now - 600))
        self.assertTrue(self.ready()[0]["ready"])

    def test_other_accounts_are_never_called_ready(self):
        self.second_copy()
        self.write(self.claude, T0)
        self.registry(self.agent("ops-one"))
        team = system_status.GATE_WORKSPACES[0]
        self.fleet = [{"owner": team, "name": "lead", "state": "idle", "app": "claude", "role_kind": "orchestrator"}]
        res, text = self.ready()
        self.assertEqual(len(res["not_checked"]), 1)
        self.assertIn("for the agents on this account", text)
        self.assertIn("Not checked, on other accounts: lead", text)

    def test_a_workspace_account_can_only_ask_ready(self):
        self.registry()
        self.assertFalse(self.ready(operator=False)[0]["saved"])
        for flags in ((), ("snapshot",), ("recover",)):
            with self.subTest(flags=flags), self.assertRaisesRegex(rc.RestartCheckError, "operator runs the rest"):
                self.cli(*flags, operator=False)


class RestartLessonTests(RestartFixture):
    """What the 28 December 2026 restart got wrong or left unsaid."""

    def test_a_workspace_account_is_not_blamed_for_the_operators_second_copy(self):
        self.write(self.claude, T0)
        self.registry(self.agent("ops-one"))
        res, text = self.cli("ready", operator=False)
        self.assertTrue(res["ready"])
        self.assertEqual(res["backup"]["status"], "operator")
        self.assertIn("the operator's own check covers it", text)
        self.assertNotIn("off this machine", text)
        self.assertFalse(self.cli("ready")[0]["ready"])  # the operator still needs the proof

    def test_the_status_looks_again_instead_of_repeating_the_first_check(self):
        self.write(self.claude, T0)
        self.registry(self.agent("ops-one"))
        self.tick()
        self.restart()
        self.assertEqual(self.tick(), "recover card")
        self.assertIn("Now: 0 of 1 back.", self.cli()[1])
        self.registry(self.agent("ops-one"))
        res, text = self.cli()
        self.assertIn("0 of 1 agent back.", text)
        self.assertIn("Now: 1 of 1 back.", text)
        self.assertEqual([r["problems"] for r in res["report"]["results"]], [["did not come back"]])  # history is kept
        self.assertEqual(self.calls, [])

    def test_a_signed_out_agent_is_named_as_that_and_gets_the_right_step(self):
        self.write(self.claude, T0)
        self.registry(self.agent("ops-one"))
        self.tick()
        self.restart({**self.agent("ops-one"), "status": {"state": "blocked", "app": "claude", "kind": "auth"}})
        self.assertEqual(self.tick(), "recover card")
        self.assertIn("ops-one is signed out", self.cards()[0]["body"])
        res = self.cli("recover")[0]["results"]
        self.assertIn("sign it in again in its terminal: hc attach ops-one", res[0]["text"])
        self.assertEqual(self.calls, [])

    def test_back_never_claims_the_same_conversation_when_it_is_new_or_unseen(self):
        row = {"name": "a", "team": None, "problems": [], "read": True, "fresh": False, "other": False}
        fresh, other = {**row, "name": "from-notes", "fresh": True}, {**row, "name": "far", "team": "Team", "other": True}
        self.assertEqual(rc._how_back([row]), [])
        text = " ".join(rc._how_back([row, fresh, other, {**fresh, "name": "gone", "problems": ["did not come back"]}]))
        self.assertIn("New conversation, started from saved notes: from-notes.", text)
        self.assertIn("1 agent on other accounts is running", text)
        self.assertNotIn("gone", text)
        self.assertIn("from-notes", rc.result_card([row, fresh])["context"])
        self.assertNotIn("own conversation", rc.recover_text([])["body"])
        self.assertPlain(text + rc.result_card([row, fresh, other])["context"])

    def test_notes_that_cannot_be_trusted_are_not_ready(self):
        row = {"state": "running", "login": str(self.claude), "notes": True, "notes_at": self.now, "notes_problem": None, "kept": False}
        self.assertIsNone(rc._unready(row, self.m))
        both = rc._unready({**row, "name": "ops-pm", "kept": True, "notes_only": True}, self.m)
        self.assertIn("hc keep ops-pm --off", both)
        self.assertIsNone(rc._unready({**row, "kept": True, "notes_only": False}, self.m))
        # An unknown login never hides that the notes themselves are missing.
        self.assertIn("it has none", rc._unready({**row, "login": None, "notes_at": None}, self.m))
        self.assertIsNone(rc._notes_problem(["checkpoint.md is missing evidence", "role.md has a work window Steer cannot read"]))
        self.assertEqual(rc._notes_problem(["role.md is missing"]), "its instructions file is missing")
        self.assertEqual(rc._notes_problem(["checkpoint.md names another role"]), "its notes file names another agent")
        why = rc._unready({**row, "notes_problem": "its notes file is writable by group or others"}, self.m)
        self.assertIn("cannot be used: its notes file is writable by group or others", why)


class AllTeamsReadyTests(RestartFixture):
    GOOD = {"type": "restart_ready", "ready": True, "agents": 3, "missing": [], "working": []}

    def setUp(self):
        super().setUp()
        self.write(self.claude, T0)
        self.registry(self.agent("ops-one"))
        marker = self.steer / rc.BACKUP_MARKER
        marker.touch()
        os.utime(marker, (self.now - 60, self.now - 60))
        self.teams = list(system_status.GATE_WORKSPACES)
        self.answers = {team: dict(self.GOOD) for team in self.teams}
        self.m.team_ready = lambda team: self.answers[team]

    def all(self):
        res, text = self.cli("ready", "all")
        return res, text, rc.exit_code(res)

    def test_ready_only_when_every_team_says_so(self):
        res, text, code = self.all()
        self.assertEqual((res["ready"], code, res["agents"], res["not_checked"]), (True, 0, 1 + 3 * len(self.teams), []))
        self.assertIn(f"Asked {len(self.teams)} teams: {len(self.teams)} ready.", text)
        self.answers[self.teams[0]] = {**self.GOOD, "ready": False, "agents": 2, "missing": [{"what": "lead", "why": "it is busy"}],
                                       "working": ["lead"]}
        res, text, code = self.all()
        self.assertEqual((res["ready"], code), (False, 1))
        self.assertIn("lead: it is busy", text)
        self.assertIn("Working right now: lead (", text)

    def test_a_silent_or_strange_answer_is_never_ready(self):
        for answer in (None, {}, [], "ready", {**self.GOOD, "ready": "yes"}, {**self.GOOD, "ready": False},
                       {**self.GOOD, "missing": [{"what": "x", "why": "y"}]}, {**self.GOOD, "agents": None},
                       {**self.GOOD, "missing": [3]}, {k: v for k, v in self.GOOD.items() if k != "type"},
                       {**self.GOOD, "type": "agent_list"}, {**self.GOOD, "agents": 0}, {**self.GOOD, "agents": -1},
                       {**self.GOOD, "agents": True}, {**self.GOOD, "agents": 3.0}, {**self.GOOD, "agents": "3"},
                       {**self.GOOD, "missing": {}}, {**self.GOOD, "missing": ""}, {**self.GOOD, "working": {}},
                       {**self.GOOD, "working": None}, {**self.GOOD, "working": [1]},
                       {**self.GOOD, "ready": False, "missing": [{"what": 1, "why": "y"}]}):
            with self.subTest(answer=answer):
                self.answers[self.teams[-1]] = answer
                res, text, code = self.all()
                self.assertEqual((res["ready"], code), (False, 1))
                self.assertIn("did not give a Ready answer", text)

    def test_this_accounts_own_gap_still_counts(self):
        (self.steer / rc.BACKUP_MARKER).unlink()
        self.assertEqual(self.all()[2], 1)

    def test_all_needs_ready_and_the_operator(self):
        for flags, operator in ((("all",), True), (("recover", "all"), True), (("ready", "all"), False)):
            with self.subTest(flags=flags), self.assertRaisesRegex(rc.RestartCheckError, "goes with --ready"):
                self.cli(*flags, operator=operator)


    def test_the_whole_command_stops_a_restart_unless_every_real_answer_is_ready(self):
        """From the command itself, through a stand-in gate program, to the exit status a shell's && reads."""
        self.m.team_ready = None
        good = json.dumps({"id": 1, "result": self.GOOD})
        tool = self.home / "fixture-gate"
        answers = self.home / "answers"
        answers.mkdir()
        tool.write_text(f'#!/bin/sh\n[ "$2" = --ready ] && [ $# = 2 ] || exit 9\ncat "{answers}/$1"\n'
                        f'exit "$(cat "{answers}/$1.rc" 2>/dev/null || echo 0)"\n')
        tool.chmod(0o700)

        def code():
            out = io.StringIO()
            with mock.patch.object(rc, "Machine", lambda: self.m), \
                    mock.patch.object(rc.shutil, "which", lambda name: str(tool)), \
                    mock.patch.object(steer_cli, "_import_local_desk_d", lambda: SimpleNamespace(DEFAULT_DB=self.db)), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                return steer_cli.main(["restart-check", "--ready", "--all"]), out.getvalue()

        for team in self.teams:
            (answers / team).write_text(good)
        self.assertEqual(code()[0], 0, code()[1])
        last = answers / self.teams[-1]
        gap = {**self.GOOD, "ready": False, "missing": [{"what": "lead", "why": "is signed out"}]}
        for reply in ({"id": 1, "result": gap}, {"id": 1, "error": {"code": "denied"}}, {"error": "x", "result": self.GOOD},
                      {"result": {**self.GOOD, "agents": 0}}, [self.GOOD], {}, None):
            with self.subTest(reply=reply):
                last.write_text(json.dumps(reply))
                self.assertEqual(code()[0], 1)
        last.write_text(good)
        (answers / f"{self.teams[-1]}.rc").write_text("1")  # a good answer from a program that failed
        self.assertEqual(code()[0], 1)


class ExpectedAgentTests(RestartFixture):
    """Ready starts from who should be here, not from who happens to be running."""

    def setUp(self):
        super().setUp()
        self.write(self.claude, T0)

    def boot_file(self, text, mode=0o600):
        folder = self.home / ".config/herdr-core"
        folder.mkdir(parents=True, exist_ok=True)
        for part in (folder.parent, folder):
            part.chmod(0o700)
        (folder / "boot.json").write_text(text if isinstance(text, str) else json.dumps({"roles": text}))
        (folder / "boot.json").chmod(mode)

    def verdict(self):
        """The same answer for a workspace account and for the operator with a proven second copy."""
        marker = self.steer / rc.BACKUP_MARKER
        marker.touch()
        os.utime(marker, (self.now - 60, self.now - 60))
        res, text = self.cli("ready", operator=False)
        mine = self.cli("ready")[0]
        self.assertEqual((mine["ready"], mine["missing"]), (res["ready"], res["missing"]))
        self.assertEqual(rc.exit_code(res), 0 if res["ready"] else 1)
        return res["ready"], text

    def test_no_agents_at_all_is_not_ready(self):
        self.registry()
        ready, text = self.verdict()
        self.assertFalse(ready)
        self.assertIn("found none on this account", text)

    def test_a_signed_out_agent_is_not_ready(self):
        blocked = {"state": "blocked", "app": "claude"}
        self.registry({**self.agent("ops-one"), "status": {**blocked, "kind": "auth"}})
        ready, text = self.verdict()
        self.assertFalse(ready)
        self.assertIn("ops-one: is signed out", text)
        self.registry({**self.agent("ops-one"), "status": {**blocked, "kind": "question"}})
        self.assertTrue(self.verdict()[0])  # waiting for an answer is not a gap

    def test_a_kept_agent_that_fell_back_to_a_shell_is_not_ready(self):
        self.registry(self.agent("ops-one"), self.shell("ops-two"))
        ready, text = self.verdict()
        self.assertFalse(ready)
        self.assertIn("ops-two: its agent is not running", text)
        self.assertIn("hc keep ops-two --off", text)

    def test_a_kept_tab_that_never_held_an_agent_does_not_block(self):
        self.registry(self.agent("ops-one"), {**self.shell(""), "name": None})
        self.assertTrue(self.verdict()[0])

    def test_everyone_on_the_start_list_must_be_here(self):
        role = {"name": "ops-one", "enabled": True, "keep": True, "argv": ["claude"]}
        self.boot_file([role, {**role, "name": "ops-two"}, {**role, "name": "ops-off", "enabled": False}])
        self.registry(self.agent("ops-one"))
        ready, text = self.verdict()
        self.assertFalse(ready)
        self.assertIn("ops-two: it should start with this machine, but it is not running now", text)
        self.assertNotIn("ops-off", text)
        self.registry(self.agent("ops-one"), {**self.shell("ops-two"), "keep": False})
        ready, text = self.verdict()
        self.assertFalse(ready)
        self.assertIn("ops-two: its agent is not running", text)
        self.registry(self.agent("ops-one"), {**self.agent("ops-two"), "state": "finished"})
        self.assertFalse(self.verdict()[0])
        self.registry(self.agent("ops-one"), self.agent("ops-two"))
        self.assertTrue(self.verdict()[0])

    def test_a_start_list_that_cannot_be_read_is_not_an_empty_one(self):
        role = {"name": "ops-one", "argv": ["claude"]}
        self.registry(self.agent("ops-one"))
        self.assertTrue(self.verdict()[0])  # an account without a start list has only its kept agents
        for text, mode in (("{", 0o600), ("[]", 0o600), ('{"roles": {}}', 0o600), ([3], 0o600), ([{"argv": []}], 0o600),
                           ([role, role], 0o600), ([{**role, "enabled": "no"}], 0o600), ([role], 0o666)):
            with self.subTest(text=text, mode=oct(mode)):
                self.boot_file(text, mode)
                ready, shown = self.verdict()
                self.assertFalse(ready)
                self.assertIn("Start list: Steer cannot read", shown)
        self.boot_file([role])
        self.assertTrue(self.verdict()[0])


    def test_a_start_list_hc_boot_refuses_is_not_ready(self):
        self.boot_file([{"name": "ops-one", "argv": ["claude"]}])  # no cwd: hc-boot starts nobody from such a list
        self.registry(self.agent("ops-one"))
        self.assertTrue(self.verdict()[0])
        row = {"name": "ops-one", "enabled": True, "cwd": str(self.home), "handoff_ok": None}
        say, raw = self.boot_answer, lambda code, out: SimpleNamespace(returncode=code, stdout=out)
        for reply in (raw(1, "hc-boot: role ops-one lacks cwd"), say(row, code=1), raw(2, ""), raw(0, ""), raw(0, "[]"), say(),
                      say({**row, "enabled": False}), say({**row, "name": "ops-two"}), say(row, {**row, "name": "ops-two"}),
                      say({"name": "ops-one", "enabled": True}), say({**row, "handoff_ok": "yes"}), say({**row, "cwd": "work"}),
                      say({**row, "cwd": None}), say(row, type="other"), say(3)):
            with self.subTest(reply=reply):
                self.hc_boot = lambda: reply
                ready, text = self.verdict()
                self.assertFalse(ready)
                self.assertIn("Start list: hc-boot did not accept it", text)
                self.assertNotIn("lacks cwd", text)
        self.hc_boot = mock.Mock(side_effect=subprocess.TimeoutExpired("hc-boot", 1))
        self.assertFalse(self.verdict()[0])
        for reply, why in ((say({**row, "cwd": "/nonexistent/x"}), "ops-one: the folder it starts in is missing"),
                           (say(row, hc_bin_ok=False), "Start list: the hc program it starts agents with is missing")):
            self.hc_boot = lambda: reply
            self.assertIn(why, self.verdict()[1])
        self.tool.unlink()
        ready, text = self.verdict()
        self.assertFalse(ready)
        self.assertIn("hc-boot, which starts it, was not found", text)

    def test_notes_are_judged_where_a_start_reads_them_and_by_hc_boot(self):
        self.boot_file([{"name": "ops-pm", "keep": False, "argv": ["claude"], "steer_checkpoint_boot": True}])
        self.registry({**self.agent("ops-pm", conversation=None, record=False), "keep": False})

        def notes(root):
            folder = root / "ops-pm"
            folder.mkdir(parents=True)
            for part in (folder, root, root.parent):
                part.chmod(0o700)
            for name in ("role.md", "checkpoint.md"):
                (folder / name).write_text("Role: ops-pm\n")
                (folder / name).chmod(0o600)
                os.utime(folder / name, (self.now - 60, self.now - 60))
            return folder

        folder = notes(self.home / ".config/steer/roles")
        self.assertTrue(self.verdict()[0], self.verdict()[1])
        row = {"name": "ops-pm", "enabled": True, "cwd": str(self.home), "handoff_ok": False}
        accepts, self.hc_boot = self.hc_boot, lambda: self.boot_answer(row)
        ready, text = self.verdict()
        self.assertFalse(ready)
        self.assertIn("ops-pm: it restarts from its notes, and hc-boot would refuse them", text)
        self.hc_boot = accepts
        # Good notes in another folder never stand in for the ones a start reads.
        self.m.environ = {**self.m.environ, "STEER_ROLES_DIR": str(notes(self.home / "other/roles").parent)}
        self.assertTrue(self.verdict()[0])
        (folder / "checkpoint.md").chmod(0o666)
        ready, text = self.verdict()
        self.assertFalse(ready)
        self.assertEqual(text.count("ops-pm:"), 1)
        shutil.rmtree(folder)
        self.assertFalse(self.verdict()[0])


class RestartRescueTests(unittest.TestCase):
    def test_help_is_asked_for_sooner_only_in_the_first_minutes_after_a_restart(self):
        import steer_guards

        for age, soon in ((0, True), (899, True), (901, False), (-5, False)):
            with self.subTest(age=age), mock.patch.object(rc, "boot_info", lambda m: ("boot", T0 - age)):
                self.assertIs(steer_guards._just_restarted(T0), soon)
        with mock.patch.object(rc, "boot_info", lambda m: (None, 0.0)):
            self.assertFalse(steer_guards._just_restarted(T0))


class HiddenCodexTests(RestartFixture):
    """Codex 0.177.3 hides its environment, so its login folder is proven another way or stays unknown."""
    UNKNOWN = "cannot tell which saved login it uses"

    def setUp(self):
        super().setUp()
        self.other = self.home / ".codex-second"
        for login in (self.codex, self.other):
            (login / "thread-writer-locks").mkdir(parents=True, mode=0o700)
        (self.home / ".config/herdr-core").mkdir(parents=True)
        (self.home / ".config/herdr-core/boot.json").write_text(json.dumps({"roles": [
            {"name": "ops-steward", "enabled": True, "keep": False, "argv": ["codex"], "steer_checkpoint_boot": True}]}))
        folder = self.home / ".config/steer/roles/ops-steward"
        folder.mkdir(parents=True, mode=0o700)
        for part in (folder, folder.parent, folder.parent.parent):
            os.chmod(part, 0o700)
        notes = folder / "checkpoint.md"
        notes.write_text("Task: x\n")
        (folder / "role.md").write_text("Role: ops-steward\n")
        os.chmod(folder / "role.md", 0o600)
        os.chmod(notes, 0o600)
        os.utime(notes, (self.now - 600, self.now - 600))
        marker = self.steer / rc.BACKUP_MARKER
        marker.touch()
        os.utime(marker, (self.now - 60, self.now - 60))

    def locked(self, login, conversation=SESSION, name=None):
        path = login / "thread-writer-locks" / (name or f"{conversation}.lock")
        path.touch()
        return str(path)

    def steward(self, *locks):
        """A Codex that hides itself, started at boot and not kept, with no resume record: only its locks speak."""
        self.owner_row, _ = self.hidden_owner("hidden-lock", extra=locks)
        term = self.term("ops-steward", root=self.owner_row, launch=["codex"], keep=False)
        self.registry(term)
        return term

    def login(self):
        return rc.own_agents(self.m)["ops-steward"]["login"]

    def shown(self, pid=None):
        """What the evidence names for a Codex started on SESSION, which only the first login folder holds."""
        self.write(self.codex, T0, kind="codex")
        return rc._hidden_login(self.m, pid or self.owner_row["pid"], "codex", SESSION)

    def test_the_login_that_holds_its_conversation_lock_makes_it_ready(self):
        for login in (self.codex, self.other):
            with self.subTest(login=login.name):
                self.steward(self.locked(login), self.locked(login, OTHER))  # its own conversation and a helper's
                self.assertEqual(self.login(), str(login))
                res, text = self.cli("ready")
                self.assertTrue(res["ready"], text)

    def test_anything_short_of_one_locked_login_folder_stays_unknown(self):
        linked = self.locked(self.codex, OTHER)
        os.link(linked, self.other / "thread-writer-locks" / f"{OTHER}.lock")
        for why, locks in (("no lock at all", ()),
                           ("a lock in two login folders", (self.locked(self.codex), self.locked(self.other))),
                           ("one file linked into two login folders", (linked,)),
                           ("a lock that is not a conversation", (self.locked(self.codex, name="notes.lock"),)),
                           ("a lock outside every login folder", (str(self.home / f"{SESSION}.lock"),))):
            with self.subTest(why):
                self.steward(*locks)
                self.assertIsNone(self.login())
                res, text = self.cli("ready")
                self.assertFalse(res["ready"])
                self.assertIn(f"ops-steward: Steer {self.UNKNOWN}", text)

    def test_a_lock_another_process_holds_or_a_linked_lock_file_is_no_proof(self):
        held = self.locked(self.codex)
        other, _ = self.hidden_owner("hidden-lock", extra=(held,))
        self.assertIn(os.stat(held).st_ino, {inode for _, _, inode in rc._write_locks(Path("/proc"), other["pid"])})
        self.steward()
        self.assertIsNone(self.login())
        real = self.home / "elsewhere.lock"
        (self.other / "thread-writer-locks" / f"{SESSION}.lock").symlink_to(real)
        self.steward(str(real))
        self.assertIsNone(self.login())

    def test_only_a_proven_foreground_codex_that_stays_the_same_counts(self):
        self.steward(self.locked(self.codex))
        pid, real = self.owner_row["pid"], hc_transport._hidden_codex_proc
        self.assertEqual(self.shown(), self.codex)
        with mock.patch.object(self.m, "uid", self.m.uid + 1):  # the lock file must be this account's own
            self.assertIsNone(self.shown())
        for why, seen in (("refused", [(None, "not the terminal's foreground process group")]),
                          ("gone after", [real(pid), (None, "process unreadable")]),
                          ("another process after", [real(pid), (("1", "codex"), "")])):
            with self.subTest(why), mock.patch.object(hc_transport, "_hidden_codex_proc", side_effect=seen):
                self.assertIsNone(self.shown())
        readable = self.locked(self.other, OTHER)
        started = self.bindir / "readable-started"
        owner = self.owner("codex", mode="readable-lock", extra=(str(started), readable))
        for _ in range(500):
            if started.exists():
                break
            time.sleep(0.02)
        self.assertTrue(rc._write_locks(Path("/proc"), owner["pid"]))
        self.assertIsNone(self.shown(owner["pid"]))

    def test_a_lock_folder_that_links_outside_the_login_is_no_proof(self):
        outside = self.home / "outside"
        outside.mkdir()
        locks = self.codex / "thread-writer-locks"
        locks.rmdir()
        locks.symlink_to(outside)
        self.steward(self.locked(self.codex))  # the process does hold <session>.lock, but not in this login folder
        self.assertIsNone(self.login())
        self.assertIsNone(self.shown())
        self.assertIn(self.UNKNOWN, self.cli("ready")[1])

    def test_a_second_login_that_cannot_be_read_is_never_ignored(self):
        self.steward(self.locked(self.codex), self.locked(self.other))
        for closed in (self.other / "thread-writer-locks", self.other):
            with self.subTest(closed=closed.name):
                closed.chmod(0)
                try:
                    self.assertIsNone(self.login())
                    self.assertIsNone(self.shown())
                    self.assertIn(self.UNKNOWN, self.cli("ready")[1])
                finally:
                    closed.chmod(0o700)

    def test_every_login_folder_must_be_a_real_one_of_ours(self):
        self.steward(self.locked(self.codex))
        odd = self.home / ".codex-odd"
        for why, make in (("a link to a login", lambda: odd.symlink_to(self.other)), ("a file", odd.touch)):
            with self.subTest(why):
                make()
                self.assertIsNone(self.shown())
                odd.unlink()
        locks = self.other / "thread-writer-locks"
        locks.rmdir()
        locks.touch()  # a file where the lock folder should be
        self.assertIsNone(self.shown())
        locks.unlink()
        self.assertEqual(self.shown(), self.codex)  # no lock folder at all is fine
        mine = os.fstat
        inode = self.other.stat().st_ino

        def foreign(fd):
            info = mine(fd)
            return SimpleNamespace(st_uid=info.st_uid + (info.st_ino == inode))

        with mock.patch.object(rc.os, "fstat", foreign):
            self.assertIsNone(self.shown())
        real = os.stat

        def foreign_file(path, **kw):
            info = real(path, **kw)
            return info if "dir_fd" not in kw else SimpleNamespace(
                st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino, st_uid=info.st_uid + 1)

        with mock.patch.object(rc.os, "stat", foreign_file):  # nobody else's lock file counts
            self.assertIsNone(rc._codex_lock_login(self.m, self.owner_row["pid"]))
        self.home.chmod(0o300)  # its login folders cannot be listed
        try:
            self.assertIsNone(rc._hidden_login(self.m, self.owner_row["pid"], "codex", SESSION))
        finally:
            self.home.chmod(0o755)

    def test_the_conversation_names_the_login_only_when_no_lock_says_anything(self):
        self.steward()
        self.assertEqual(self.shown(), self.codex)
        self.write(self.other, T0, kind="codex")
        self.assertIsNone(self.shown())  # two folders hold it
        self.steward(self.locked(self.codex, OTHER), self.locked(self.other, OTHER))
        shutil.rmtree(self.other / "sessions")
        self.assertIsNone(self.shown())  # one folder holds it, but the locks disagree

    def test_a_lock_table_that_cannot_be_read_proves_nothing(self):
        self.steward(self.locked(self.codex))
        pid = self.owner_row["pid"]
        for error in (PermissionError, FileNotFoundError, ValueError, IndexError):
            with self.subTest(error=error), mock.patch.object(rc, "_write_locks", side_effect=error):
                self.assertIsNone(self.shown())
        table = self.home / "locks"
        table.write_text(f"1: FLOCK  ADVISORY  WRITE {pid} fc:01:11 0 EOF\n1: -> FLOCK  ADVISORY  WRITE {pid} fc:01:12 0 EOF\n"
                         f"2: FLOCK  ADVISORY  READ {pid} fc:01:13 0 EOF\n3: POSIX  ADVISORY  WRITE {pid} fc:01:14 0 EOF\n"
                         f"4: FLOCK  ADVISORY  WRITE {pid}1 fc:01:15 0 EOF\n")
        self.assertEqual(rc._write_locks(self.home, pid), {(0xfc, 1, 11)})

    def test_the_doctor_sees_a_hidden_codex_on_the_wrong_login(self):
        term = self.steward(self.locked(self.other))
        term["argv"] = [herdr_recovery.ENV, "-u", "CODEX_HOME", "codex"]
        env = SimpleNamespace(paths=self.m.paths, uid=self.m.uid, environ={}, proc_root=Path("/proc"))
        self.assertEqual(rc.login_problem(term, None, rc._hook(), env),
                         "runs on the codex-second login, but it is set up for codex")
        term = self.steward(self.locked(self.codex))
        term["argv"] = [herdr_recovery.ENV, "-u", "CODEX_HOME", "codex"]
        self.assertIsNone(rc.login_problem(term, None, rc._hook(), env))

    def test_after_a_restart_it_is_back_only_when_its_login_is_proven_again(self):
        held = self.locked(self.codex)
        self.steward(held)
        self.assertEqual(self.tick(), "saved")
        self.steward()  # running, but nothing shows its login yet
        term = self.term("ops-steward", root=self.owner_row, launch=["codex"], keep=False)
        self.restart(term)
        self.assertEqual(self.tick(), "waiting")
        self.now = self.booted + rc.GIVE_UP + 1
        self.assertEqual(self.tick(), "clean")  # no Recover card, and not called a clean restart
        self.assertIn("could not be checked", self.cards()[-1]["body"])
        self.assertNotIn("Restarted cleanly", self.cards()[-1]["body"])


class AfterRestartTests(RestartFixture):
    """Two agents were saved: ops-one on the default login, ops-two on the second one with its own conversation."""

    def setUp(self):
        super().setUp()
        self.write(self.claude, T0 - 100)
        self.write(self.backup, T0 - 200, OTHER)
        self.registry(self.agent("ops-one"), self.agent("ops-two", login=self.backup, conversation=OTHER))
        self.assertEqual(self.tick(), "saved")
        self.two = self.agent("ops-two", login=self.backup, conversation=OTHER)

    def one_card(self, *parts):
        """Exactly one Recover card, pushed once, that names ops-one with these words; later ticks add nothing."""
        self.assertEqual(self.tick(), "recover card")
        self.now += 60
        self.assertIn(self.tick(), ("saved", "idle"))
        cards = self.cards()
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual((card["kind"], self.pushes), ("question", [card["code"]]))
        self.assertEqual([o["label"] for o in json.loads(card["options_json"])], ["Recover", "Leave it"])
        text = f"{card['subject']}\n{card['body']}\n{card['context']}\n{card['options_json']}"
        self.assertPlain(text)
        for part in ("ops-one", *parts):
            self.assertIn(part, card["body"])
        self.assertNotIn("ops-two", card["context"])
        self.assertEqual(self.calls, [])  # it only read
        return card

    def test_a_clean_restart_is_one_quiet_line(self):
        self.restart(self.agent("ops-one"), self.two, after=90)
        self.assertEqual(self.tick(), "waiting")
        self.assertEqual(self.cards(), [])
        self.now = self.booted + 120
        self.write(self.claude, self.now)  # it already carried on
        self.assertEqual(self.tick(), "clean")
        self.now += 60
        self.tick()
        cards = self.cards()
        self.assertEqual([(c["kind"], c["body"]) for c in cards], [("notice", "Restarted cleanly, 2 of 2 agents back.")])
        self.assertEqual((self.pushes, self.calls), ([], []))

    def test_an_agent_that_did_not_come_back(self):
        self.restart(self.two)
        self.one_card("did not come back")

    def test_an_empty_terminal(self):
        self.restart(self.shell("ops-one"), self.two)
        self.one_card("empty terminal")

    def test_another_program_in_its_terminal_is_not_called_empty(self):
        self.restart({**self.term("ops-one", root=self.owner("python3", extra=("x",))), "address": "t9"}, self.two)
        self.one_card("another program")

    def test_an_old_copy_on_the_wrong_login(self):
        """The conversation id is the same; the login folder and the last message are not."""
        self.write(self.backup, T0 - 90000)
        self.restart(self.agent("ops-one", login=self.backup), self.two)
        self.one_card("old copy", "claude-backup login instead of claude")

    def test_an_old_copy_in_the_right_folder(self):
        self.restart(self.agent("ops-one"), self.two)
        self.write(self.claude, T0 - 5000)
        self.one_card("opened an old copy of its conversation")

    def test_a_different_conversation_unless_it_had_switched_before_the_restart(self):
        self.write(self.claude, T0 + 30, OTHER, first=T0 + 10)  # begun between the last save and the restart
        self.restart(self.agent("ops-one", conversation=OTHER), self.two)
        self.assertEqual(self.tick(), "clean")

    def test_a_different_conversation(self):
        self.write(self.claude, T0 - 5000, OTHER)
        self.restart(self.agent("ops-one", conversation=OTHER), self.two)
        self.one_card("different conversation")

    def test_waiting_on_a_question(self):
        self.restart({**self.agent("ops-one"), "status": {"state": "blocked"}}, self.two)
        self.one_card("waiting for an answer")

    def test_started_but_its_conversation_is_not_open_yet(self):
        self.restart(self.agent("ops-one", record=False), self.two)
        self.one_card("has not opened its conversation")

    def test_an_unreadable_agent_is_never_counted_as_back(self):
        broken = {**self.agent("ops-one"), "pid": 2 ** 22 + 5}
        self.restart(broken, self.two)
        self.assertEqual(self.tick(), "waiting")
        self.now = self.booted + rc.GIVE_UP
        self.assertEqual(self.tick(), "clean")
        self.assertEqual(self.cards()[0]["body"], "Restarted. 1 of 2 agents back, 1 could not be checked.")
        self.assertPlain(self.cards()[0]["context"])

    def test_herdr_not_running_waits_and_then_says_nobody_came_back(self):
        self.restart()
        self.lock.unlink()
        self.assertEqual(self.tick(), "waiting")
        self.now = self.booted + rc.GIVE_UP
        self.assertEqual(self.tick(), "recover card")
        self.assertIn("2 agents need help", self.cards()[0]["subject"])

    def test_a_crash_between_card_and_state_does_not_make_a_second_card(self):
        self.restart(self.two)
        with mock.patch.object(rc, "_write", side_effect=OSError("disk")), self.assertRaises(OSError):
            self.tick()
        self.assertEqual(self.tick(), "recover card")
        self.assertEqual(len([c for c in self.cards() if c["status"] == "open"]), 1)
        self.assertEqual(len(self.pushes), 1)


class RecoverTests(RestartFixture):
    def setUp(self):
        super().setUp()
        self.write(self.backup, T0 - 100)
        self.registry(self.agent("ops-one", login=self.backup))
        self.tick()
        self.argv = [herdr_recovery.ENV, "CLAUDE_CONFIG_DIR=" + self.backup, "claude", "--resume", SESSION]

    def files(self):
        return {str(p): p.read_bytes() for d in (self.claude, Path(self.backup)) for p in d.rglob("*.jsonl")}

    def recover(self, *parts, opened=False):
        """Run --recover: ops-one's text has these words, no file changed, and hc ran only when `opened`."""
        before = self.files()
        res, text = self.cli("recover")
        for part in parts:
            self.assertIn(part, text)
        self.assertEqual(self.files(), before)
        self.assertEqual(bool(self.calls), opened, self.calls)
        return res

    def test_a_missing_agent_reopens_on_its_exact_login_and_conversation(self):
        self.restart()
        self.on_hc = lambda argv: self.registry(self.agent("ops-one", login=self.backup))
        res = self.recover("ops-one: reopened on its saved conversation", opened=True)
        self.assertEqual(rc.exit_code(res), 0)
        self.assertEqual(self.calls, [["run", "--bg", "--keep", "--no-parent", "--name", "ops-one", "--cwd", str(self.work),
                                       "--", *self.argv]])

    def test_an_empty_terminal_gets_the_command_typed_into_it(self):
        self.restart(self.shell("ops-one"))
        res = self.recover("started, but not confirmed yet", opened=True)
        self.assertEqual(rc.exit_code(res), 1)
        self.assertEqual(self.calls, [["send", "t9", f"cd {self.work} && " + " ".join(self.argv)]])

    def test_an_old_copy_is_never_opened(self):
        self.restart()
        self.write(self.backup, T0 - 5000)
        self.recover("older than the conversation it had", "Nothing was opened")

    def test_a_missing_conversation_is_never_guessed(self):
        self.restart()
        self.write(self.claude, T0 - 100)  # the same conversation, in a login it did not use
        shutil.rmtree(Path(self.backup) / "projects")
        self.recover("no longer in the claude-backup login")

    def test_two_copies_that_disagree_are_the_operators_choice(self):
        self.restart()
        self.write(self.claude, T0 + 500)
        self.recover("newer copy of its conversation is in the claude login", "Steer will not guess")

    def test_a_running_agent_is_never_closed(self):
        self.write(self.claude, T0 - 9000)
        self.restart(self.agent("ops-one"))
        self.recover("Steer never closes one", "hc attach ops-one")

    def test_a_question_is_left_to_the_operator(self):
        self.restart({**self.agent("ops-one", login=self.backup), "status": {"state": "blocked"}})
        self.recover("answer the question in its terminal")

    def test_a_conversation_already_open_elsewhere_is_not_opened_twice(self):
        self.restart(self.agent("spare", login=self.backup))
        self.recover("already open in spare")

    def test_a_changed_start_command_is_refused(self):
        for argv in (["/bin/sh", "-c", "id"], [herdr_recovery.ENV, "-u", "CLAUDE_CONFIG_DIR", "claude", "--resume", SESSION]):
            with self.subTest(argv=argv):
                with rc._state(self.db) as conn:
                    state = rc._read(conn)
                    state["snapshot"]["agents"]["ops-one"]["argv"] = argv
                    rc._write(conn, state)
                self.boot = "boot-one"
                self.restart()
                self.recover("does not match its login")

    def test_herdr_down_is_said_and_never_started_from_here(self):
        self.restart()
        self.lock.unlink()
        self.recover("Herdr is not running")

    def test_nothing_to_recover_without_a_restart(self):
        with self.assertRaisesRegex(rc.RestartCheckError, "has not restarted"):
            self.cli("recover")

    def test_another_account_gets_a_step_for_its_team_and_is_never_touched(self):
        team = system_status.GATE_WORKSPACES[0]
        self.fleet = [{"owner": team, "name": "lead", "state": "idle", "app": "codex", "role_kind": "orchestrator"}]
        self.now += 1000
        self.tick()
        self.restart(self.agent("ops-one", login=self.backup))
        self.fleet = [{**self.fleet[0], "state": "shell"}]
        self.assertEqual(self.tick(), "recover card")
        self.assertIn("lead (", self.cards()[-1]["body"])
        self.recover("runs on another account", "team to open terminal lead there", "codex resume --last")

    def test_the_card_answer_recovers_once_and_reports_it(self):
        self.restart()
        self.on_hc = lambda argv: self.registry(self.agent("ops-one", login=self.backup))
        self.assertEqual(self.tick(), "recover card")
        self.assertEqual(self.tick(), "saved" if self.meta()["snapshot"]["at"] == self.now else "idle")
        code = self.cards()[0]["code"]
        self.answer(code)
        self.now += 3
        self.tick()
        self.assertEqual(self.calls, [])  # the tap can still be undone
        self.now += 30
        self.assertEqual(self.tick(), "recovered")
        self.assertEqual(len(self.calls), 1)
        self.now += 60
        self.tick()
        self.assertEqual(len(self.calls), 1)
        notice = self.cards()[-1]
        self.assertEqual((notice["kind"], notice["subject"]), ("notice", "Recovered 1 agent"))
        self.assertPlain(notice["body"] + notice["context"])
        self.assertEqual(self.pushes, [code])

    def test_leave_it_does_nothing(self):
        self.restart()
        self.tick()
        self.answer(self.cards()[0]["code"], "B: Leave it")
        self.now += 60
        self.assertNotEqual(self.tick(), "recovered")
        self.assertEqual(self.calls, [])

    def test_no_code_path_can_close_or_remove(self):
        source = Path(rc.__file__).read_text()
        for word in ("os.kill", "unlink", "rmtree", "os.remove", '"close"', '"kill"', '"restart"', '"stop"'):
            self.assertNotIn(word, source)


class DoctorLoginTests(RestartFixture):
    def row(self, term):
        self.ready()
        self.registry(term)
        return _by_id(herdr_recovery.doctor_checks(self.env), "hc.recovery.ops-one")

    def test_the_wrong_login_fails(self):
        self.write(self.claude, T0)
        self.assertEqual(self.row(self.agent("ops-one"))["status"], "pass")
        term = self.agent("ops-one", login=self.backup)
        term["argv"] = [herdr_recovery.ENV, "-u", "CLAUDE_CONFIG_DIR", "claude"]
        row = self.row(term)
        self.assertEqual((row["status"], row["detail"]),
                         ("fail", "runs on the claude-backup login, but it is set up for claude"))
        self.assertPlain(row["detail"] + row["fix"])

    def test_a_shared_copy_without_the_module_still_reports(self):
        self.write(self.claude, T0)
        with mock.patch.dict(sys.modules, {"restart_check": None}):
            self.assertEqual(self.row(self.agent("ops-one"))["status"], "pass")

    def test_an_old_copy_open_while_a_newer_one_exists_fails(self):
        self.write(self.claude, T0 - 5000)
        self.write(self.backup, T0)
        row = self.row(self.agent("ops-one"))
        self.assertEqual(row["status"], "fail")
        self.assertIn("a newer copy is in the claude-backup login", row["detail"])
        self.write(self.claude, T0 + 5)
        self.assertEqual(self.row(self.agent("ops-one"))["status"], "pass")


class PartsTests(unittest.TestCase):
    def test_a_workspace_account_runs_ready_from_the_shared_files_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in steer_setup.SHARED_RELEASE_CLI_FILES:
                shutil.copy(ROOT / name, tmp)
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import steer_cli\n"
                    "steer_cli.resolve_caller_identity = lambda *a, **k: ('x-agent', 'x')\n"
                    "sys.exit(steer_cli.main(['restart-check', '--ready']))")
            res = subprocess.run([sys.executable, "-I", "-B", "-c", code, tmp], cwd=tmp, capture_output=True, text=True,
                                 env={"HOME": tmp, "PATH": "/usr/bin:/bin"}, timeout=30)
        self.assertEqual(res.returncode, 1)
        self.assertIn("Herdr is not running on this account", res.stdout + res.stderr)  # it got as far as looking

    def test_boot_info_on_linux_and_macos(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            mac = SimpleNamespace(stdout="{ sec = 1790000000, usec = 5 } Mon Sep 21\n")
            m = rc.Machine(proc_root=proc, clock=lambda: T0 + 500, run=lambda *a, **k: mac)
            self.assertEqual(rc.boot_info(m), ("boottime-1790000000", 1790000000.0))
            (proc / "sys/kernel/random").mkdir(parents=True)
            (proc / "sys/kernel/random/boot_id").write_text("abc-1\n")
            (proc / "uptime").write_text("120.50 900.00\n")
            self.assertEqual(rc.boot_info(m), ("abc-1", T0 + 500 - 120.5))
            (proc / "uptime").unlink()
            m.run = mock.Mock(side_effect=OSError)
            self.assertEqual(rc.boot_info(m), (None, 0.0))

    def test_the_last_message_is_found_behind_a_long_tail_and_links_are_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.jsonl"
            path.write_text(json.dumps({"type": "user", "timestamp": iso(T0)}) + "\n"
                            + (json.dumps({"type": "progress", "timestamp": iso(T0 + 900), "x": "y" * 900}) + "\n") * 900)
            self.assertEqual(rc.message_time(path, "claude"), T0)
            link = Path(tmp) / "b.jsonl"
            link.symlink_to(path)
            self.assertIsNone(rc.message_time(link, "claude"))
            path.write_text("not json\n[]\n")
            self.assertIsNone(rc.message_time(path, "claude"))

    def test_only_a_resume_option_names_the_conversation(self):
        for kind, words, want in (("claude", ["claude", "--resume", SESSION], SESSION),
                                  ("agy", ["agy", f"--conversation={SESSION}"], SESSION),
                                  ("codex", ["codex", "resume", SESSION], SESSION),
                                  ("claude", ["claude", "fix", SESSION], None),
                                  ("claude", ["claude", "--resume"], None)):
            self.assertEqual(rc._open_conversation(words, kind), want)

    def test_hidden_login_and_missing_last_message_never_pass_as_clean(self):
        before = {"own:steward": {
            "name": "steward", "account": "own", "kind": "codex", "state": "live",
            "login": "/srv/agent/.codex", "conversation": SESSION, "last_message": T0,
            "notes": False, "registered": True,
        }}
        # Simulates hidden /proc/<pid>/environ + no accepted resume record + same UUID in two login folders:
        # conversation matches, but login and last_message are None.
        after_ambiguous = {"own:steward": {
            "name": "steward", "account": "own", "kind": "codex", "state": "live",
            "login": None, "conversation": SESSION, "last_message": None,
            "notes": False, "registered": False,
        }}
        res = rc.compare(before, after_ambiguous, T0 + 60)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["problems"], [])
        self.assertFalse(res[0]["read"])
        card = rc.result_card(res)
        self.assertIn("could not be checked", card["body"])
        self.assertNotIn("Restarted cleanly", card["body"])

        # Same if login is known but last_message could not be read for a previously known last_message.
        after_no_msg = {"own:steward": {
            "name": "steward", "account": "own", "kind": "codex", "state": "live",
            "login": "/srv/agent/.codex", "conversation": SESSION, "last_message": None,
            "notes": False, "registered": False,
        }}
        res2 = rc.compare(before, after_no_msg, T0 + 60)
        self.assertFalse(res2[0]["read"])

        # An agent that starts fresh from its notes has no conversation to compare, but its login still counts.
        notes = {"own:steward": {**before["own:steward"], "notes": True}}
        for login, read in ((None, False), ("/srv/agent/.codex", True)):
            after = {"own:steward": {**after_ambiguous["own:steward"], "login": login}}
            self.assertEqual(rc.compare(notes, after, T0 + 60)[0]["read"], read)
        unknown = {"own:steward": {**notes["own:steward"], "login": None}}
        self.assertTrue(rc.compare(unknown, after_ambiguous, T0 + 60)[0]["read"])  # nothing known was lost


if __name__ == "__main__":
    unittest.main()
