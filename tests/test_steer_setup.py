#!/usr/bin/env python3
"""Tests for steer_setup.py (`steer init`, `steer doctor`, `steer alert`) and the bundled setup fixes."""

from __future__ import annotations

import argparse
import hashlib
import io
import contextlib
import json
import os
import re
import sqlite3
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import desk_d
import steer_cli
import steer_config
import steer_setup
import webpush


def _proc(rc: int = 0, out: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=rc, stdout=out, stderr="")


def _init_args(**kw):
    base = dict(workspace=[], owner_name="", port=steer_setup.DEFAULT_PORT, service=False, herdr_mods=False, copy_token=False, state_dir=None, json=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _doctor_args(**kw):
    base = dict(phase="all", all=False, port=None, url=None, state_dir=None, json=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _by_id(checks, cid):
    return next(c for c in checks if c["id"] == cid)


class SetupTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.home.chmod(0o755)
        self.paths = steer_setup.Paths.default(home=self.home)
        self.proc_root = Path(self.tmp.name) / "proc"
        (self.proc_root / "net").mkdir(parents=True)
        (self.proc_root / "net/tcp").write_text("  sl  local_address rem_address   st\n")
        (self.proc_root / "net/tcp6").write_text("  sl  local_address rem_address   st\n")
        self.calls = []

    def make_env(self, *, tools=("hc", "tailscale", "steer"), run=None, http=None, system="Linux", crypto=True, **kw):
        def which(name):
            return f"/usr/bin/{name}" if name in tools else None

        def default_run(argv, **_k):
            self.calls.append(list(argv))
            return _proc(0, "")

        # Hermetic by default: never read a real host's shared release from unit tests.
        kw.setdefault("shared_release_dir", Path(self.tmp.name) / "no-shared-release")
        kw.setdefault("environ", {})

        return steer_setup.Env(
            paths=self.paths,
            system=system,
            which=which,
            run=run or default_run,
            http_status=http or (lambda url, bearer=None: (0, "unreachable")),
            find_spec=(lambda name: object()) if crypto else (lambda name: None),
            proc_root=self.proc_root,
            **kw,
        )

    def init(self, env=None, **kw):
        return steer_setup.run_init(_init_args(**kw), env or self.make_env())


class InitTests(SetupTestBase):
    def test_init_creates_private_state_config_token_link(self) -> None:
        res = self.init(workspace=["ops:Ops:ops-orchestrator", "shop:Shop:shop-orchestrator"], owner_name="Sam")
        self.assertTrue(res["ok"])
        sd = self.paths.state_dir
        self.assertEqual(stat.S_IMODE(os.stat(sd).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.config).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.token).st_mode), 0o600)
        cfg = steer_config.load_steer_config(config_path=self.paths.config)
        self.assertEqual([w["id"] for w in cfg["workspaces"]], ["ops", "shop"])
        self.assertEqual(cfg["local_owner"], "ops")
        self.assertEqual(cfg["owner_name"], "Sam")
        link = self.home / ".local/bin/steer"
        self.assertTrue(link.is_symlink())
        self.assertEqual(Path(os.readlink(link)), ROOT / "steer")

    def test_single_user_runtime_has_no_shared_paths(self) -> None:
        self.init()
        cfg = steer_config.load_steer_config(config_path=self.paths.config)
        rt = cfg["runtime"]
        self.assertIs(rt["single_user"], True)
        for key in ("snapshot_dir", "inbox_dir", "gate_policy_path", "quota_dir"):
            self.assertTrue(rt[key].startswith(str(self.paths.state_dir)), key)
        raw = self.paths.config.read_text()
        self.assertNotIn("/run/", raw)
        self.assertNotIn("/etc/", raw)
        self.assertNotIn("-agent", raw)

    def test_token_is_never_printed_and_never_rotated(self) -> None:
        res = self.init()
        tok = self.paths.token.read_bytes()
        self.assertGreaterEqual(len(tok), 32)
        self.assertNotIn(b"\n", tok)
        self.assertNotIn(tok.decode(), json.dumps(res))
        res2 = self.init()
        self.assertEqual(self.paths.token.read_bytes(), tok)
        self.assertTrue(all(s["action"] in ("kept", "skipped") for s in res2["steps"]), res2["steps"])
        self.assertNotIn(tok.decode(), json.dumps(res2))

    def test_token_creation_is_exclusive_and_refuses_symlinks(self) -> None:
        d = Path(self.tmp.name) / "t"
        d.mkdir(mode=0o700)
        n = steer_setup.create_token_exclusive(d / "token")
        self.assertGreaterEqual(n, 32)
        self.assertEqual(stat.S_IMODE(os.stat(d / "token").st_mode), 0o600)
        with self.assertRaises(FileExistsError):
            steer_setup.create_token_exclusive(d / "token")
        (d / "victim").write_text("x")
        (d / "link").symlink_to(d / "victim")
        with self.assertRaises(OSError):
            steer_setup.create_token_exclusive(d / "link")
        self.assertEqual((d / "victim").read_text(), "x")

    def test_existing_loose_token_is_tightened_not_replaced(self) -> None:
        self.paths.state_dir.mkdir(parents=True, mode=0o700)
        self.paths.token.write_text("a" * 40)
        os.chmod(self.paths.token, 0o644)
        res = self.init()
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.token).st_mode), 0o600)
        self.assertEqual(self.paths.token.read_text(), "a" * 40)
        self.assertEqual(_by_id(res["steps"], "token")["action"], "updated")

    def test_explicit_vapid_contact_repairs_config_and_keys_without_rotation(self) -> None:
        self.init()
        original = json.loads(self.paths.config.read_text())
        self.paths.vapid.write_text(json.dumps({"private_pem": "fixture", "public_b64u": "fixture", "subject": "mailto:steer@localhost"}))
        self.paths.vapid.chmod(0o600)
        self.init(vapid_contact="mailto:ops@example.com")
        current = json.loads(self.paths.config.read_text())
        original["mail_subject"] = "mailto:ops@example.com"
        self.assertEqual(current, original)
        keys = json.loads(self.paths.vapid.read_text())
        self.assertEqual(keys["subject"], current["mail_subject"])
        self.assertEqual(keys["private_pem"], "fixture")
        with self.assertRaises(steer_setup.SetupError):
            self.init(vapid_contact="mailto:steer@localhost")
        self.assertEqual(json.loads(self.paths.config.read_text()), original)

    def test_interactive_init_asks_for_contact_only_when_none_valid_is_saved(self) -> None:
        env = self.make_env(interactive=True)
        with mock.patch("builtins.input", return_value="") as ask:
            self.init(env)  # fresh install: the starter contact is the legacy default, so it asks
        self.assertEqual(ask.call_count, 2)  # the contact, then Host pressure watch; both are asked once
        self.init(vapid_contact="mailto:ops@example.com")
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")) as ask:
            self.init(env)
        ask.assert_not_called()
        self.assertEqual(json.loads(self.paths.config.read_text())["mail_subject"], "mailto:ops@example.com")
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
            self.init(env, vapid_contact="https://example.com")  # the flag still replaces a saved contact
        self.assertEqual(json.loads(self.paths.config.read_text())["mail_subject"], "https://example.com")

    def test_existing_config_merges_workspaces_and_preserves_settings(self) -> None:
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        original = json.loads(self.paths.config.read_text())
        original["custom_preference"] = {"keep": True}
        self.paths.config.write_text(json.dumps(original))
        self.init(workspace=["ocean:Ocean:ocean-orchestrator"])
        merged = json.loads(self.paths.config.read_text())
        self.assertEqual(merged["workspaces"][0], original["workspaces"][0])
        self.assertEqual(merged["custom_preference"], {"keep": True})
        self.assertEqual(merged["runtime"], original["runtime"])
        self.assertEqual(merged["workspaces"][1]["id"], "ocean")
        self.assertNotEqual(merged["workspaces"][0]["letter"], merged["workspaces"][1]["letter"])
        for spec in ("ops", "Bad Spec", "ocean"):
            with self.assertRaises(steer_setup.SetupError):
                self.init(workspace=[spec])
            self.assertEqual(json.loads(self.paths.config.read_text()), merged)
        merged["workspaces"][1]["letter"] = merged["workspaces"][0]["letter"]
        self.paths.config.write_text(json.dumps(merged))
        with self.assertRaisesRegex(steer_setup.SetupError, "duplicate workspace letter"):
            self.init(workspace=["shop"])
        self.assertEqual(json.loads(self.paths.config.read_text()), merged)

    def test_refuses_state_dir_inside_git_worktree(self) -> None:
        repo = Path(self.tmp.name) / "repo"
        (repo / ".git").mkdir(parents=True)
        self.paths = steer_setup.Paths(home=self.home, state_dir=repo / "state")
        with self.assertRaises(steer_setup.SetupError):
            self.init()
        self.assertFalse((repo / "state").exists())

    def test_refuses_root_and_privileged_ports(self) -> None:
        with self.assertRaises(steer_setup.SetupError):
            self.init(env=self.make_env(uid=0))
        with self.assertRaises(steer_setup.SetupError):
            self.init(port=80)

    def test_workspace_specs(self) -> None:
        ws = steer_setup.parse_workspace_specs(["ops", "ocean:Ocean Co", "shop:Shop:shop-pm"])
        self.assertEqual([w["orchestrator"] for w in ws], ["ops-orchestrator", "ocean-orchestrator", "shop-pm"])
        self.assertEqual(len({w["letter"] for w in ws}), 3)
        for bad in ("Ops", "a b", "ops:Ops:Bad Name", ""):
            with self.assertRaises(steer_setup.SetupError):
                steer_setup.parse_workspace_specs([bad])

    def test_systemd_units_use_token_file_and_loopback(self) -> None:
        self.init(service=True, port=18001)
        units = {p.name: p.read_text() for p in (self.home / ".config/systemd/user").iterdir()}
        self.assertEqual(set(units), {"steer.service", "steer-sync.service", "steer-sync.timer"})
        deck = units["steer.service"]
        self.assertIn("--host 127.0.0.1 --port 18001", deck)
        self.assertIn(f"--token-file {self.paths.token}", deck)
        self.assertIsNone(steer_setup.TOKEN_ARGV_RE.search(deck))
        self.assertNotIn("DESK_DECK_TOKEN", deck)
        self.assertNotIn("User=root", deck)
        self.assertIn("inbox_sync.py", units["steer-sync.service"])
        self.assertIn("OnUnitActiveSec=30s", units["steer-sync.timer"])
        env = self.make_env()
        self.assertEqual(steer_setup.port_from_service(env), 18001)
        self.assertEqual(steer_setup.token_path_in_use(env), self.paths.token)

    def test_launchd_plists_on_macos(self) -> None:
        env = self.make_env(system="Darwin")
        res = self.init(env=env, service=True)
        names = sorted(p.name for p in (self.home / "Library/LaunchAgents").iterdir())
        self.assertEqual(names, ["local.steer.deck.plist", "local.steer.sync.plist"])
        deck = (self.home / "Library/LaunchAgents/local.steer.deck.plist").read_text()
        self.assertIn("<string>--token-file</string>", deck)
        self.assertIn("<string>127.0.0.1</string>", deck)
        self.assertIsNone(steer_setup.TOKEN_ARGV_RE.search(deck))
        self.assertTrue(any("launchctl bootstrap" in n for n in res["next"]))
        self.assertEqual(steer_setup.port_from_service(env), steer_setup.DEFAULT_PORT)

    def test_copy_token_pipes_stdin_and_reports_length_only(self) -> None:
        self.init()
        seen = {}

        def run(argv, **kw):
            seen["argv"], seen["input"] = argv, kw.get("input")
            return _proc(0)

        env = self.make_env(tools=("wl-copy",), run=run)
        res = steer_setup.copy_token_to_clipboard(env)
        tok = self.paths.token.read_text()
        self.assertEqual(seen["argv"], ["wl-copy"])
        self.assertEqual(seen["input"], tok)
        self.assertNotIn(tok, json.dumps(res))
        with self.assertRaises(steer_setup.SetupError):
            steer_setup.copy_token_to_clipboard(self.make_env(tools=()))

    def test_cli_init_and_doctor_json_through_steer(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}), redirect_stdout(out), redirect_stderr(err):
            rc = steer_cli.main(["init", "--workspace", "ops:Ops:ops-orchestrator", "--json"], override_user=steer_cli.OPERATOR_USERNAME)
        self.assertEqual(rc, 0, err.getvalue())
        tok = self.paths.token.read_text()
        self.assertNotIn(tok, out.getvalue() + err.getvalue())
        self.assertTrue(json.loads(out.getvalue())["ok"])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}), redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = steer_cli.main(["doctor", "--phase", "core", "--json"], override_user=steer_cli.OPERATOR_USERNAME)
        res = json.loads(out.getvalue())
        self.assertIn(rc, (0, 1))
        self.assertEqual(_by_id(res["phases"]["core"], "token")["status"], "pass")
        self.assertNotIn(tok, out.getvalue())


class DoctorPreflightCoreTests(SetupTestBase):
    def test_core_no_longer_warns_about_stale_focus(self) -> None:
        """Live > Teams stopped drawing `steer focus` in v0.13, so an old entry is not a setup problem: doctor
        neither reports it nor probes the fleet for it."""
        self.init()
        cfg, _ = steer_setup.load_config_for_doctor(self.make_env())
        owner = cfg["local_owner"]
        path = self.paths.state_dir / "focus.json"
        path.write_text(json.dumps({"owners": {owner: {"headline": "Goal", "updated_at": "2020-01-01T00:00:00Z"}}}))
        path.chmod(0o600)
        run = mock.Mock(return_value=_proc(0, json.dumps([owner])))
        checks = steer_setup.phase_core(self.make_env(run=run))
        self.assertFalse([c for c in checks if c["id"].startswith("focus.")])
        self.assertFalse([call for call in run.call_args_list if "-c" in call.args[0]], "no fleet probe")
        self.assertFalse(hasattr(steer_setup, "check_focus_freshness"))

    def test_preflight_requires_hc_and_flags_cryptography(self) -> None:
        checks = steer_setup.phase_preflight(self.make_env(tools=(), crypto=False))
        self.assertEqual(_by_id(checks, "hc")["status"], "fail")
        self.assertIn("requires", _by_id(checks, "hc")["detail"])
        self.assertIn("fix", _by_id(checks, "hc"))
        self.assertEqual(_by_id(checks, "py.cryptography")["status"], "fail")
        self.assertIn("pip install --user cryptography", _by_id(checks, "py.cryptography")["fix"])
        self.assertEqual(_by_id(checks, "tailscale")["status"], "warn")
        ok = steer_setup.phase_preflight(self.make_env(tools=("hc", "tailscale", "herdr-app", "chromium")))
        self.assertTrue(all(c["status"] == "pass" for c in ok), ok)

    def test_preflight_rejects_old_python_and_windows(self) -> None:
        checks = steer_setup.phase_preflight(self.make_env(system="Windows", py_version=(3, 9, 1)))
        self.assertEqual(_by_id(checks, "os")["status"], "fail")
        self.assertEqual(_by_id(checks, "py.version")["status"], "fail")

    def test_preflight_tells_a_mac_what_works_and_what_stays_linux_only(self) -> None:
        row = _by_id(steer_setup.phase_preflight(self.make_env(system="Darwin")), "os")
        self.assertEqual(row["status"], "pass")
        self.assertIn("replies reach local agents", row["detail"])
        self.assertIn("Host memory pressure and reboot recovery checks need Linux", row["detail"])
        self.assertIn("always-on Linux box", row["detail"])
        self.assertEqual(_by_id(steer_setup.phase_preflight(self.make_env(system="Linux")), "os")["detail"], "Linux")

    def test_core_passes_after_init(self) -> None:
        self.init()
        checks = steer_setup.phase_core(self.make_env())
        self.assertTrue(all(c["status"] == "pass" for c in checks if c["id"] in
                            ("state.dir", "config", "token", "steer.path", "workspaces")), checks)
        self.assertEqual(_by_id(checks, "quota.codex")["status"], "warn")
        tok = self.paths.token.read_text()
        self.assertNotIn(tok, json.dumps(checks))
        self.assertIn(f"{len(tok)} bytes", _by_id(checks, "token")["detail"])

    def test_core_fails_on_loose_modes_short_token_and_missing(self) -> None:
        checks = steer_setup.phase_core(self.make_env(tools=()))
        self.assertEqual(_by_id(checks, "state.dir")["status"], "fail")
        self.assertEqual(_by_id(checks, "token")["status"], "fail")
        self.assertEqual(_by_id(checks, "steer.path")["status"], "fail")
        self.init()
        os.chmod(self.paths.config, 0o644)
        os.chmod(self.paths.token, 0o640)
        os.chmod(self.paths.state_dir, 0o755)
        checks = steer_setup.phase_core(self.make_env())
        for cid in ("state.dir", "config", "token"):
            self.assertEqual(_by_id(checks, cid)["status"], "fail", cid)
            self.assertIn("chmod", _by_id(checks, cid)["fix"])
        os.chmod(self.paths.config, 0o600)
        os.chmod(self.paths.state_dir, 0o700)
        self.paths.token.unlink()
        fd = os.open(self.paths.token, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, b"short")
        os.close(fd)
        self.assertEqual(_by_id(steer_setup.phase_core(self.make_env()), "token")["status"], "fail")

    def test_core_fails_on_symlinked_token_and_warns_on_multi_user_runtime(self) -> None:
        self.init()
        real = Path(self.tmp.name) / "elsewhere"
        self.paths.token.rename(real)
        self.paths.token.symlink_to(real)
        self.assertEqual(_by_id(steer_setup.phase_core(self.make_env()), "token")["status"], "fail")
        cfg = json.loads(self.paths.config.read_text())
        cfg["runtime"] = {"snapshot_dir": "/run/steer-users"}
        self.paths.config.write_text(json.dumps(cfg))
        self.assertEqual(_by_id(steer_setup.phase_core(self.make_env()), "config")["status"], "warn")

    def test_doctor_verdicts_and_exit_codes(self) -> None:
        self.init()
        res = steer_setup.run_doctor(_doctor_args(phase="core"), self.make_env())
        self.assertEqual((res["verdict"], steer_setup.doctor_exit_code(res)), ("pass", 0))
        res = steer_setup.run_doctor(_doctor_args(phase="phone"), self.make_env())
        self.assertEqual((res["verdict"], steer_setup.doctor_exit_code(res)), ("fail", 1))
        res = steer_setup.run_doctor(_doctor_args(phase="preflight"), self.make_env(tools=()))
        self.assertEqual((res["verdict"], steer_setup.doctor_exit_code(res)), ("fail", 1))
        res = steer_setup.run_doctor(_doctor_args(all=True), self.make_env())
        self.assertEqual(list(res["phases"]), list(steer_setup.PHASES))


class DoctorServiceTests(SetupTestBase):
    def _listen(self, v4=(), v6=()) -> None:
        def rows(entries):
            return "".join(f"   {i}: {a}:{p:04X} 00000000:0000 {st} 0\n" for i, (a, p, st) in enumerate(entries))

        (self.proc_root / "net/tcp").write_text("  sl  local_address rem_address   st\n" + rows(v4))
        (self.proc_root / "net/tcp6").write_text("  sl  local_address rem_address   st\n" + rows(v6))

    def _fake_proc(self, pid: int, argv, environ=b"HOME=/x\0", unit: str = "") -> None:
        d = self.proc_root / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        (d / "environ").write_bytes(environ)
        if unit:
            manager = "user@" + "1000.service"  # systemd's per-user manager unit (split: not an address)
            (d / "cgroup").write_text(f"0::/user.slice/user-1000.slice/{manager}/app.slice/{unit}\n")

    def _systemctl_ok(self, argv, **_k):
        return _proc(0, "enabled\n" if "is-enabled" in argv else "active\n")

    def test_proc_net_parsing(self) -> None:
        self.assertEqual(steer_setup._parse_proc_net("h\n 0: 0100007F:2253 0:0 0A\n 1: 00000000:2253 0:0 0A\n 2: 0100007F:2253 0:0 01\n", False, 8787),
                         (["127.0.0.1", "0.0.0.0"], True))
        v6 = "h\n 0: 00000000000000000000000001000000:2253 0:0 0A\n 1: 00000000000000000000000000000000:2253 0:0 0A\n"
        self.assertEqual(steer_setup._parse_proc_net(v6, True, 8787), (["::1", "::"], True))
        self.assertTrue(steer_setup.is_loopback_addr("::1"))
        self.assertFalse(steer_setup.is_loopback_addr("0.0.0.0"))
        self.assertFalse(steer_setup.is_loopback_addr("100.64.1.2"))

    def test_proc_net_malformed_rows_are_reported_and_good_rows_kept(self) -> None:
        good = " 0: 00000000:2253 0:0 0A\n"
        for bad in (" 1: 0100007F:2253\n", " 1: 0100007F-2253 0:0 0A\n", " 1: 0100007F:XYZW 0:0 0A\n",
                    " 1: 01:2253 0:0 0A\n", " 1: 0100007F:2253 0:0 LISTEN\n", "\n"):
            with self.subTest(row=bad):
                self.assertEqual(steer_setup._parse_proc_net("h\n" + bad + good, False, 8787), (["0.0.0.0"], False))
        self.assertEqual(steer_setup._parse_proc_net("", False, 8787), ([], False))

    LOOP4 = ("0100007F", 8787, "0A")
    LOOP6 = ("00000000000000000000000001000000", 8787, "0A")

    def _listen_row(self, unreadable=(), **kw):
        """The service.listen row, with some /proc/net tables raising the given error on read."""
        real = Path.read_text

        def read_text(path, *a, **k):
            if path.parent == self.proc_root / "net" and path.name in unreadable:
                raise unreadable[path.name]
            return real(path, *a, **k)

        with mock.patch.object(Path, "read_text", read_text):
            return _by_id(steer_setup.phase_service(self.make_env(run=self._systemctl_ok, **kw), 8787), "service.listen")

    def test_listen_passes_only_when_every_present_table_was_read(self) -> None:
        self._listen(v4=[self.LOOP4], v6=[self.LOOP6])
        row = self._listen_row()
        self.assertEqual((row["status"], row["detail"]), ("pass", "port 8787 on loopback only (127.0.0.1, ::1)"))
        # IPv6 turned off: the table does not exist, so there is nothing to miss.
        (self.proc_root / "net/tcp6").unlink()
        row = self._listen_row()
        self.assertEqual((row["status"], row["detail"]), ("pass", "port 8787 on loopback only (127.0.0.1)"))

    def test_listen_warns_when_a_present_table_cannot_be_read(self) -> None:
        self._listen(v4=[self.LOOP4])
        for name, error in (("tcp6", PermissionError(13, "SECRET-PATH")), ("tcp6", OSError(5, "SECRET-PATH")),
                            ("tcp", PermissionError(13, "SECRET-PATH"))):
            with self.subTest(table=name, error=type(error).__name__):
                row = self._listen_row({name: error})
                self.assertEqual(row["status"], "warn")
                self.assertIn(f"/proc/net/{name} could not be read in full", row["detail"])
                self.assertNotIn("SECRET-PATH", json.dumps(row))
        self.assertIn("no listener seen", row["detail"], "an unread table is not proof that nothing listens")
        (self.proc_root / "net/tcp6").write_text("  sl  local_address rem_address   st\n   0: garbage\n")
        row = self._listen_row()
        self.assertEqual(row["status"], "warn")
        self.assertIn("only loopback seen (127.0.0.1)", row["detail"])

    def test_listen_still_fails_on_a_public_listener_beside_an_unread_table(self) -> None:
        self._listen(v4=[("00000000", 8787, "0A")])
        row = self._listen_row({"tcp6": PermissionError()})
        self.assertEqual(row["status"], "fail")
        self.assertIn("0.0.0.0", row["detail"])
        # A public row beside a malformed one in the same table counts too.
        (self.proc_root / "net/tcp").write_text("h\n 0: garbage\n 1: 00000000:2253 0:0 0A\n")
        self.assertEqual(self._listen_row()["status"], "fail")

    def test_listen_falls_back_to_lsof_without_proc_net(self) -> None:
        listing = "COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME\npython 1 me 3u IPv4 0 0t0 TCP {}:8787 (LISTEN)\n"
        for system in ("Darwin", "Linux"):
            if system == "Linux":
                (self.proc_root / "net/tcp").unlink()
            for address, status in (("127.0.0.1", "pass"), ("*", "fail")):
                with self.subTest(system=system, address=address):
                    env = self.make_env(system=system, tools=("lsof",), run=lambda argv, **_k: _proc(0, listing.format(address)))
                    self.assertEqual(_by_id(steer_setup.phase_service(env, 8787), "service.listen")["status"], status)
        self.assertEqual(steer_setup.listening_addresses(self.make_env(tools=()), 8787), (None, []))

    def _linger_rows(self, reply, *, tools=("loginctl",), system="Linux"):
        seen = []

        def run(argv, **kw):
            if argv[0] != "loginctl":
                return self._systemctl_ok(argv)
            seen.append((list(argv), kw.get("timeout")))
            if isinstance(reply, Exception):
                raise reply
            return reply

        checks = steer_setup.phase_service(self.make_env(run=run, tools=tools, system=system, uid=4321), 8787)
        return [c for c in checks if c["id"] == "service.linger"], seen

    def test_service_linger_yes_no_and_unknown(self) -> None:
        self._write_unit("steer.service", "[Service]\nExecStart=/bin/true\n")
        (row,), seen = self._linger_rows(_proc(0, "yes\n"))
        self.assertEqual(row["status"], "pass")
        self.assertEqual(seen, [(["loginctl", "show-user", "4321", "-p", "Linger", "--value"], 5)])
        (row,), _ = self._linger_rows(_proc(0, "no\n"))
        self.assertEqual(row["status"], "warn")
        self.assertIn("linger off", row["detail"])
        self.assertIn("sudo loginctl enable-linger <user>", row["fix"])
        self.assertIn("docs/HOME-LAB.md", row["fix"])
        for reply in (_proc(1, "yes\n"), _proc(0, ""), _proc(0, "alice-private maybe\n"),
                      subprocess.TimeoutExpired("loginctl alice-private", 5), OSError("alice-private")):
            with self.subTest(reply=reply):
                (row,), _ = self._linger_rows(reply)
                self.assertEqual(row["status"], "warn")
                self.assertIn("linger unknown", row["detail"])
                self.assertNotIn("alice-private", json.dumps(row))

    def test_service_linger_is_skipped_where_it_does_not_apply(self) -> None:
        # No systemd user unit, then no loginctl, then macOS: no row and no probe.
        self.assertEqual(self._linger_rows(_proc(0, "no\n")), ([], []))
        self._write_unit("steer.service", "[Service]\nExecStart=/bin/true\n")
        self.assertEqual(self._linger_rows(_proc(0, "no\n"), tools=()), ([], []))
        self.assertEqual(self._linger_rows(_proc(0, "no\n"), system="Darwin"), ([], []))

    def test_service_passes_against_live_loopback_server(self) -> None:
        self.init(service=True, port=18002)
        tok = self.paths.token.read_text()
        srv = deck_pwa.run_server(host="127.0.0.1", port=0, db_path=self.paths.db, token=tok, dry_run_deliveries=True,
                                  config=steer_config.load_steer_config(use_starter_only=True))
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self._listen(v4=[("0100007F", port, "0A")])
        self._fake_proc(4242, ["python3", str(ROOT / "deck_pwa.py"), "--port", str(port), "--token-file", str(self.paths.token)])
        env = self.make_env(run=self._systemctl_ok, http=steer_setup._default_http_status)
        checks = steer_setup.phase_service(env, port)
        self.assertTrue(all(c["status"] == "pass" for c in checks), checks)
        self.assertIn("401", _by_id(checks, "service.auth")["detail"])
        self.assertIn("unverified (by design", _by_id(checks, "service.token")["detail"])
        self.assertNotIn(tok, json.dumps(checks))

    def test_service_fails_on_wildcard_bind_and_token_in_argv_or_env(self) -> None:
        self.init(service=True)
        self._listen(v4=[("0100007F", 8787, "0A"), ("00000000", 8787, "0A")])
        self._fake_proc(5001, ["python3", "deck_pwa.py", "--token", "SUPERSECRETVALUE123"])
        self._fake_proc(5002, ["python3", "deck_pwa.py"], environ=b"DESK_DECK_TOKEN=OTHERSECRET456\0")
        env = self.make_env(run=self._systemctl_ok, http=lambda u, b=None: (401, "") if b is None else (200, ""))
        checks = steer_setup.phase_service(env, 8787)
        self.assertEqual(_by_id(checks, "service.listen")["status"], "fail")
        self.assertIn("0.0.0.0", _by_id(checks, "service.listen")["detail"])
        argv_c = _by_id(checks, "service.argv")
        self.assertEqual(argv_c["status"], "fail")
        self.assertIn("pid 5001", argv_c["detail"])
        self.assertIn("pid 5002", argv_c["detail"])
        dumped = json.dumps(checks)
        self.assertNotIn("SUPERSECRETVALUE123", dumped)
        self.assertNotIn("OTHERSECRET456", dumped)

    def test_service_fails_on_token_in_unit_file(self) -> None:
        self.init(service=True)
        unit = self.home / ".config/systemd/user/steer.service"
        unit.write_text(unit.read_text().replace("UMask=0077", "Environment=DESK_DECK_TOKEN=abc\nUMask=0077"))
        env = self.make_env(run=self._systemctl_ok)
        self.assertEqual(_by_id(steer_setup.phase_service(env, 8787), "service.argv")["status"], "fail")
        self.assertIsNotNone(steer_setup.TOKEN_ARGV_RE.search("ExecStart=x --token abc"))
        self.assertIsNotNone(steer_setup.TOKEN_ARGV_RE.search("<string>--token</string>"))
        self.assertIsNotNone(steer_setup.TOKEN_ARGV_RE.search("--token=abc"))
        self.assertIsNone(steer_setup.TOKEN_ARGV_RE.search("--token-file /x"))

    def _write_unit(self, name: str, text: str) -> Path:
        unit = self.paths.systemd_dir / name
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(text)
        return unit

    def _token(self, name: str, value: str) -> Path:
        path = Path(self.tmp.name) / name
        path.write_text(value + "\n")
        path.chmod(0o600)
        return path

    def _http_log(self, noauth: int = 401):
        """A recording HTTP stub that fails the test the moment doctor sends any bearer token."""
        calls = []

        def http(url, bearer=None):
            calls.append(url)
            if bearer is not None:
                raise AssertionError(f"doctor sent a bearer token to {url}")
            return noauth, ""

        return calls, http

    def _timers_run(self, listing: str):
        seen = []

        def run(argv, **_k):
            seen.append(list(argv))
            if "list-timers" in argv:
                return _proc(0, listing)
            return self._systemctl_ok(argv)

        return seen, run

    DECK = "/usr/bin/python3 /opt/steer/deck_pwa.py --host 127.0.0.1"

    def _deck(self, pid: int, *extra: str, unit: str = "", host: str = "127.0.0.1") -> None:
        self._fake_proc(pid, ["/usr/bin/python3", "/opt/steer/deck_pwa.py", "--host", host, *extra], unit=unit)

    def test_doctor_never_sends_the_token_and_checks_the_file_the_deck_uses(self) -> None:
        # Security: no authenticated probe at all; the token file is checked locally and connectivity is unverified.
        tok = self._token("deck.token", "LIVE-DECK-TOKEN")
        self._write_unit("desk-deck.service", f"[Service]\nExecStart={self.DECK} --port 8787 --token-file {tok}\n")
        self._deck(4100, "--port", "8787", "--token-file", str(tok), unit="desk-deck.service")
        self._listen(v4=[("0100007F", 8787, "0A")])
        for noauth in (401, 404, 200, 0):
            calls, http = self._http_log(noauth)
            checks = steer_setup.phase_service(self.make_env(run=self._systemctl_ok, http=http), 8787)
            self.assertEqual(calls, ["http://127.0.0.1:8787/api/state"], noauth)
            token = _by_id(checks, "service.token")
            self.assertEqual(token["status"], "pass", noauth)
            self.assertIn("pid 4100's --token-file", token["detail"])
            self.assertIn("authenticated connectivity unverified (by design", token["detail"])
            self.assertNotIn("LIVE-DECK-TOKEN", json.dumps(checks))
        self.assertIn("mode 0600: no group or other access", token["detail"])
        # The measured mode is reported, never assumed (a 0700 file is private too, but it is not 0600).
        tok.chmod(0o700)
        calls, http = self._http_log()
        token = _by_id(steer_setup.phase_service(self.make_env(run=self._systemctl_ok, http=http), 8787), "service.token")
        self.assertEqual(token["status"], "pass")
        self.assertIn("mode 0700: no group or other access", token["detail"])
        self.assertNotIn("0600", token["detail"])
        # The permission check still bites: a group-readable token file fails, and nothing is sent either way.
        tok.chmod(0o640)
        calls, http = self._http_log()
        self.assertEqual(_by_id(steer_setup.phase_service(self.make_env(run=self._systemctl_ok, http=http), 8787), "service.token")["status"], "fail")
        # The whole doctor run (every phase that touches the Deck) sends no token either.
        tok.chmod(0o600)
        calls, http = self._http_log()
        steer_setup.run_doctor(argparse.Namespace(phase="service", all=False, port=None, url=None),
                               self.make_env(run=self._systemctl_ok, http=http))
        self.assertEqual(calls, ["http://127.0.0.1:8787/api/state"])

    def test_service_binds_to_the_running_deck_its_unit_and_the_timer_that_really_syncs(self) -> None:
        # HS622: an install whose Deck runs as desk-deck.service (sync on desk-drain.timer) is found from the process.
        tok = self._token("deck.token", "LIVE-DECK-TOKEN")
        self._write_unit("desk-deck.service", f"[Service]\nExecStart={self.DECK} --port 8787 --token-file {tok}\n")
        self._write_unit("desk-drain.service", "[Service]\nExecStart=/usr/bin/python3 /opt/steer/inbox_sync.py --db /opt/steer/desk.db\n")
        self._write_unit("desk-drain.timer", "[Timer]\nOnUnitActiveSec=30s\n")
        # A file-inventory job only mentions inbox_sync.py; it is not the sync timer.
        self._write_unit("inventory.service", "[Service]\nExecStart=/usr/bin/stat /opt/steer/inbox_sync.py /opt/steer/deck_pwa.py\n")
        self._write_unit("inventory.timer", "[Timer]\nOnCalendar=daily\n")
        self._deck(4100, "--port", "8787", "--token-file", str(tok), unit="desk-deck.service")
        self._fake_proc(4101, ["/usr/bin/python3", "/opt/steer/deck_pwa.py", "--demo", "--port", "9999"], unit="demo.service")
        self._listen(v4=[("0100007F", 8787, "0A")])
        seen, run = self._timers_run("Fri x inventory.timer inventory.service\nFri y desk-drain.timer desk-drain.service\n")
        calls, http = self._http_log()
        env = self.make_env(run=run, http=http)
        checks = steer_setup.phase_service(env, steer_setup.port_from_service(env))
        unit = _by_id(checks, "service.unit")
        self.assertEqual((unit["status"], unit["detail"]), ("pass", "desk-deck.service enabled + active, desk-drain.timer active"))
        self.assertIn(["systemctl", "--user", "is-enabled", "desk-deck.service"], seen)
        # service.argv is 815f90f9's check: steer init's own unit files plus the running deck_pwa.py processes, and its
        # pass names exactly that (here no steer init units; the Deck and the demo process, both with environments).
        argv = _by_id(checks, "service.argv")
        self.assertEqual((argv["status"], argv["detail"]), ("pass", "no --token or DESK_DECK_TOKEN in: none of steer init's unit "
                                                                    "files present; argv of 2 deck_pwa.py process(es); environment of 2"))
        self.assertEqual(steer_setup.token_path_in_use(env), tok)

    def test_token_privacy_verdict_and_wording_come_from_one_fstat(self) -> None:
        tok = self._token("race.token", "T")
        real_fstat = steer_setup.os.fstat

        def loosen_then_fstat(fd):
            tok.chmod(0o644)
            return real_fstat(fd)

        with mock.patch.object(steer_setup.os, "fstat", loosen_then_fstat):
            ok, finding = steer_setup.token_file_privacy(tok, os.getuid())
        self.assertEqual((ok, finding), (False, "has mode 0644: group or other access (want 0600)"))
        tok.chmod(0o600)

        def fstat_then_loosen(fd):
            st = real_fstat(fd)
            tok.chmod(0o644)
            return st

        with mock.patch.object(steer_setup.os, "fstat", fstat_then_loosen):
            ok, finding = steer_setup.token_file_privacy(tok, os.getuid())
        self.assertEqual((ok, finding), (True, "is yours, mode 0600: no group or other access"),
                         "what was observed is what is reported, even if the file changes afterwards")
        with mock.patch.object(steer_setup, "read_token_safe", side_effect=AssertionError("the token is never read")):
            self.assertEqual(steer_setup.token_file_privacy(tok, os.getuid())[0], False)
        tok.chmod(0o700)
        self.assertEqual(steer_setup.token_file_privacy(tok, os.getuid()), (True, "is yours, mode 0700: no group or other access"))
        self.assertEqual(steer_setup.token_file_privacy(Path(self.tmp.name), os.getuid())[1], "is not a regular file")
        link = Path(self.tmp.name) / "link.token"
        link.symlink_to(tok)
        self.assertFalse(steer_setup.token_file_privacy(link, os.getuid())[0], "a symlink is not followed")

    def test_service_follows_a_dropin_port_and_token_override_without_sending_the_token(self) -> None:
        # Security recheck: a drop-in moves the Deck from 8787 to 9898 with a new token file.
        old, new = self._token("old.token", "OLD-TOKEN"), self._token("new.token", "NEW-TOKEN")
        self._write_unit("steer.service", f"[Service]\nExecStart={self.DECK} --port 8787 --token-file {old}\n")
        self._write_unit("steer.service.d/20-move.conf",
                         f"[Service]\nExecStart=\nExecStart={self.DECK} \\\n  --port 9898 --token-file {new}\n")
        self._listen(v4=[("0100007F", 8787, "0A"), ("0100007F", 9898, "0A")])
        args = argparse.Namespace(phase="service", all=False, port=None, url=None)

        def doctor():
            calls, http = self._http_log()
            res = steer_setup.run_doctor(args, self.make_env(run=self._systemctl_ok, http=http))
            return calls, res["phases"]["service"] if "phases" in res else res["service"]

        # Nothing running: steer.service's effective port and token file.
        target = steer_setup.deck_target(self.make_env())
        self.assertEqual((target.port, target.token_file), (9898, new))
        self.assertEqual(steer_setup.token_path_in_use(self.make_env()), new)
        calls, checks = doctor()
        self.assertEqual(calls, ["http://127.0.0.1:9898/api/state"])
        self.assertIn("new.token (steer.service)", _by_id(checks, "service.token")["detail"])
        # The old process still runs on 8787 with the old token file: that is what doctor checks.
        self._deck(4200, "--port", "8787", "--token-file", str(old), unit="steer.service")
        calls, checks = doctor()
        self.assertEqual(calls, ["http://127.0.0.1:8787/api/state"])
        self.assertIn("old.token (pid 4200's --token-file)", _by_id(checks, "service.token")["detail"])
        self.assertIn("restart it", steer_setup.deck_target(self.make_env()).doubt)
        # Restarted on 9898.
        shutil.rmtree(self.proc_root / "4200")
        self._deck(4201, "--port", "9898", "--token-file", str(new), unit="steer.service")
        calls, checks = doctor()
        self.assertEqual(calls, ["http://127.0.0.1:9898/api/state"])
        self.assertIn("new.token (pid 4201's --token-file)", _by_id(checks, "service.token")["detail"])

    def test_service_ignores_a_stat_job_and_a_retired_unit_running_sleep(self) -> None:
        tok = self._token("deck.token", "REAL-DECK-TOKEN")
        # steer.service was retired by a drop-in that swaps in sleep; an inventory job only stats deck_pwa.py.
        self._write_unit("steer.service", f"[Service]\nExecStart={self.DECK} --port 8787 --token-file {tok}\n")
        self._write_unit("steer.service.d/90-retire.conf", "[Service]\nExecStart=\nExecStart=/usr/bin/sleep infinity\n")
        self._write_unit("inventory.service", "[Service]\nExecStart=/usr/bin/stat -c %%s /opt/steer/deck_pwa.py\n")
        self._fake_proc(4300, ["/usr/bin/stat", "-c", "%s", "/opt/steer/deck_pwa.py"], unit="inventory.service")
        self._fake_proc(4301, ["/usr/bin/tail", "-f", "/opt/steer/deck_pwa.py"], unit="inventory.service")
        self._fake_proc(4302, ["/usr/bin/python3", "-c", "open('/opt/steer/deck_pwa.py')"], unit="inventory.service")
        self._fake_proc(4303, ["/usr/bin/sleep", "infinity"], unit="steer.service")
        self._listen(v4=[("0100007F", 8787, "0A")])
        target = steer_setup.deck_target(self.make_env())
        self.assertEqual((target.unit, target.port, target.token_file), ("steer.service", None, None))
        self.assertIn("does not run one", target.doubt)
        # The real Deck runs as desk-deck.service: that unit and its token file, and nothing else.
        self._write_unit("desk-deck.service", f"[Service]\nExecStart={self.DECK} --port 8787 --token-file {tok}\n")
        self._deck(4304, "--port", "8787", "--token-file", str(tok), unit="desk-deck.service")
        seen, run = self._timers_run("")
        calls, http = self._http_log()
        checks = steer_setup.phase_service(self.make_env(run=run, http=http), 8787)
        self.assertEqual(_by_id(checks, "service.unit")["detail"], "desk-deck.service enabled + active, steer-sync.timer active")
        self.assertNotIn(["systemctl", "--user", "is-enabled", "steer.service"], seen)
        self.assertNotIn(["systemctl", "--user", "is-enabled", "inventory.service"], seen)
        self.assertIn("pid 4304's --token-file", _by_id(checks, "service.token")["detail"])

    def test_deck_identity_needs_a_real_run_and_a_loopback_host(self) -> None:
        run = steer_setup._deck_run
        self.assertIsNone(run(["/usr/bin/stat", "/opt/steer/deck_pwa.py"]))
        self.assertIsNone(run(["/usr/bin/python3", "-c", "import runpy; runpy.run_path('deck_pwa.py')"]))
        self.assertIsNone(run(["/usr/bin/python3", "-m", "deck_pwa.py"]))
        self.assertIsNone(run(["/usr/bin/sleep", "infinity"]))
        r = run(["/usr/bin/env", "PYTHONUNBUFFERED=1", "python3.12", "-u", "-X", "dev", "/opt/s/deck_pwa.py", "--port=9898", "--token-file=/t/a"])
        self.assertEqual((r.host, r.port, r.token_file, r.demo, r.doubt), ("127.0.0.1", 9898, Path("/t/a"), False, ""))
        self.assertEqual((run(["/opt/s/deck_pwa.py"]).port, run(["/opt/s/deck_pwa.py"]).token_file), (8787, None))
        self.assertEqual(run(["python3", "deck_pwa.py", "--port", "1", "--port", "9898"]).port, 9898, "last --port wins, as in argparse")
        self.assertIn("abbreviates --po", run(["python3", "deck_pwa.py", "--po", "9898"]).doubt)
        self.assertIn("not a port number", run(["python3", "deck_pwa.py", "--port", "$PORT"]).doubt)
        self.assertIn("not an absolute path", run(["python3", "deck_pwa.py", "--token-file", "deck.token"]).doubt)
        self.assertEqual(run(["python3", "deck_pwa.py", "--host", "::1"]).host, "::1")
        for host in ("localhost", "192.0.2.5", "0.0.0.0"):
            self.assertIn("not a loopback address", run(["python3", "deck_pwa.py", "--host", host]).doubt, host)
        home = self.home
        self.assertEqual(steer_setup._exec_argv("-/usr/bin/python3 %h/s/deck_pwa.py --token-file %h/t%%1 --x $$y", home),
                         ["/usr/bin/python3", f"{home}/s/deck_pwa.py", "--token-file", f"{home}/t%1", "--x", "$y"])
        self.assertIn("--token-file is not an absolute path",
                      run(steer_setup._exec_argv("python3 deck_pwa.py --token-file ${STATE}/t", home)).doubt)
        self.assertIsNone(steer_setup._exec_argv("@/usr/bin/python3 python3 deck_pwa.py", home))
        self.assertIsNone(steer_setup._exec_argv('python3 "deck_pwa.py', home))
        # Two Decks that disagree: doctor reports doubt unless asked about one of them.
        a, b = self._token("a.token", "A"), self._token("b.token", "B")
        self._fake_proc(4400, ["python3", "/opt/s/deck_pwa.py", "--port", "8787", "--token-file", str(a)])
        self._fake_proc(4401, ["python3", "/opt/s/deck_pwa.py", "--port", "9898", "--token-file", str(b)])
        self.assertIn("2 Deck processes", steer_setup.deck_target(self.make_env()).doubt)
        picked = steer_setup.deck_target(self.make_env(), 9898)
        self.assertEqual((picked.port, picked.token_file, picked.doubt), (9898, b, ""))
        shutil.rmtree(self.proc_root / "4400")
        shutil.rmtree(self.proc_root / "4401")
        self._fake_proc(4402, ["python3", "/opt/s/deck_pwa.py", "--port", "8787"])
        self.assertIn("not --token-file", steer_setup.deck_target(self.make_env()).doubt)

    def test_anonymous_probe_uses_the_decks_own_address(self) -> None:
        # Security recheck: the Deck binds 127.0.0.2; something else listens on 127.0.0.1 at the same port.
        tok = self._token("deck.token", "DECK-TOKEN")
        self._listen(v4=[("0200007F", 8787, "0A"), ("0100007F", 8787, "0A")])
        self._deck(4600, "--port", "8787", "--token-file", str(tok), host="127.0.0.2")
        for noauth in (404, 401):
            calls, http = self._http_log(noauth)
            checks = steer_setup.phase_service(self.make_env(run=self._systemctl_ok, http=http), 8787)
            self.assertEqual(calls, ["http://127.0.0.2:8787/api/state"], "nothing goes to 127.0.0.1, and no token anywhere")
        shutil.rmtree(self.proc_root / "4600")
        self._deck(4601, "--port", "8787", "--token-file", str(tok), host="::1")
        calls, http = self._http_log()
        steer_setup.phase_service(self.make_env(run=self._systemctl_ok, http=http), 8787)
        self.assertEqual(calls, ["http://[::1]:8787/api/state"])

    def test_unit_reads_are_bounded_and_an_unreadable_deck_unit_warns(self) -> None:
        tok = self._token("deck.token", "T")
        sd = self.paths.systemd_dir
        self._write_unit("aaa.service", "[Service]\nExecStart=/bin/true\n")
        (sd / "aab-binary.service").write_bytes(b"[Service]\n# caf\xe9 \xff\nExecStart=/bin/true\n")
        os.mkfifo(sd / "aac-fifo.service")
        (sd / "aad-dir.service").mkdir()
        self._write_unit("aae-huge.service", "[Service]\nExecStart=/bin/true\n" + "#" * (70 * 1024))
        self._write_unit("aaf.service", "[Unit]\nExecStart=/usr/bin/python3 deck_pwa.py\n[Service]\n# ExecStart=/x\nExecStart=/bin/true\n")
        env = self.make_env()
        self.assertEqual(steer_setup._unit_exec_starts(env, "aaa.service"), (["/bin/true"], True))
        self.assertEqual(steer_setup._unit_exec_starts(env, "aab-binary.service"), (["/bin/true"], False))
        self.assertEqual(steer_setup._unit_exec_starts(env, "aac-fifo.service"), ([], False))
        self.assertEqual(steer_setup._unit_exec_starts(env, "aad-dir.service"), ([], False))
        self.assertEqual(steer_setup._unit_exec_starts(env, "aae-huge.service"), ([], False))
        self.assertEqual(steer_setup._unit_exec_starts(env, "aaf.service"), (["/bin/true"], True))
        self.assertEqual(steer_setup._unit_exec_starts(env, "absent.service"), ([], True))
        for i in range(33):
            self._write_unit(f"aaa.service.d/{i:02d}.conf", "[Service]\n")
        self.assertEqual(steer_setup._unit_exec_starts(env, "aaa.service"), (["/bin/true"], False), "more drop-ins than the scan limit")
        # The running Deck's own unit cannot be read in full: its reading is not verified.
        self._write_unit("desk-deck.service", f"[Service]\nExecStart={self.DECK} --port 8787 --token-file {tok}\n" + "#" * (70 * 1024))
        self._deck(4500, "--port", "8787", "--token-file", str(tok), unit="desk-deck.service")
        self._listen(v4=[("0100007F", 8787, "0A")])
        calls, http = self._http_log()
        env = self.make_env(run=self._systemctl_ok, http=http)
        self.assertIn("cannot be read within doctor's limits", steer_setup.deck_target(env).doubt)
        # An unlistable drop-in directory is not an empty one.
        if os.geteuid() != 0:
            (sd / "aaf.service.d").mkdir()
            (sd / "aaf.service.d").chmod(0)
            self.addCleanup((sd / "aaf.service.d").chmod, 0o755)
            self.assertEqual(steer_setup._unit_exec_starts(env, "aaf.service"), (["/bin/true"], False))

    def test_darwin_only_trusts_this_users_deck(self) -> None:
        tok = self._token("deck.token", "MAC-TOKEN")
        me, other = os.getuid(), os.getuid() + 1
        cmd = f"/usr/bin/python3 /opt/s/deck_pwa.py --port 8787 --token-file {tok}"

        def mac(ps_rows):
            def run(argv, **_k):
                if argv[0] == "ps":
                    return _proc(0, "".join(f"{r}\n" for r in ps_rows))
                return _proc(1, "")

            calls, http = self._http_log()
            env = self.make_env(system="Darwin", tools=(), run=run, http=http)
            return steer_setup.phase_service(env, 8787), calls, steer_setup.deck_target(env)

        checks, calls, target = mac([f"  812 {me} {cmd}"])
        self.assertEqual((target.source, target.token_file, target.doubt), ("pid 812", tok, ""))
        self.assertEqual(calls, ["http://127.0.0.1:8787/api/state"])
        self.assertIn("pid 812's --token-file", _by_id(checks, "service.token")["detail"])
        # Another user's Deck, or a row without a numeric uid, is never this user's.
        for rows in ([f"  812 {other} {cmd}"], [f"  812 nobody {cmd}", f"  813 {cmd}"]):
            _checks, _calls, target = mac(rows)
            self.assertFalse(target.source.startswith("pid "), rows)
            self.assertIsNone(target.token_file, rows)

    def test_service_unit_missing_and_unauthenticated_200(self) -> None:
        self.init()
        self._listen(v4=[("0100007F", 8787, "0A")])
        env = self.make_env(http=lambda u, b=None: (200, ""))
        checks = steer_setup.phase_service(env, 8787)
        self.assertEqual(_by_id(checks, "service.unit")["status"], "fail")
        self.assertIn("steer init --service", _by_id(checks, "service.unit")["fix"])
        self.assertEqual(_by_id(checks, "service.auth")["status"], "fail")
        env = self.make_env(http=lambda u, b=None: (0, "connection refused"))
        self._listen()
        checks = steer_setup.phase_service(env, 8787)
        self.assertEqual(_by_id(checks, "service.listen")["status"], "fail")
        self.assertEqual(_by_id(checks, "service.auth")["status"], "fail")


class HostPressureOfferTests(SetupTestBase):
    def watch(self):
        import desk_d
        with contextlib.closing(desk_d.DeskDaemon(self.paths.db)) as daemon:
            return daemon.get_routine_presets()["host-pressure"]["enabled"]

    def answer(self, reply, **kw):
        self.init(vapid_contact="mailto:ops@example.com")
        with mock.patch("builtins.input", side_effect=[reply]) as ask:
            self.init(self.make_env(interactive=True), **kw)
        return ask

    def test_a_script_is_never_asked_and_changes_nothing(self) -> None:
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
            res = self.init()
            self.init(self.make_env(interactive=True), json=True)
        self.assertFalse(self.paths.db.exists())
        self.assertTrue(any("steer init --host-pressure" in n for n in res["next"]))

    def test_enter_turns_it_on_and_the_choice_is_asked_once(self) -> None:
        self.assertIn("[Y/n]", self.answer("").call_args.args[0])
        self.assertTrue(self.watch())
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
            res = self.init(self.make_env(interactive=True))
        self.assertFalse(any("--host-pressure" in n for n in res["next"]))

    def test_no_is_remembered_and_the_flag_still_turns_it_on(self) -> None:
        self.answer("n")
        self.assertFalse(self.watch())
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
            self.init(self.make_env(interactive=True))
            self.init(host_pressure=True)
        self.assertTrue(self.watch())

    def test_a_closed_terminal_leaves_it_undecided(self) -> None:
        self.init(vapid_contact="mailto:ops@example.com")
        with mock.patch("builtins.input", side_effect=EOFError):
            self.init(self.make_env(interactive=True))
        self.assertFalse(self.paths.db.exists())


class RemoteClientAndOneStepUpdateTests(SetupTestBase):
    """A laptop whose Herdr app points at a Steer on another machine, and the one update command for every machine."""

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o022))  # a group-writable ~/.local is its own, separate finding

    def client_env(self, *, url="https://steer.example.com", hc_rc=1, **kw):
        app = self.home / ".config/herdr-app"
        app.mkdir(parents=True, exist_ok=True)
        app.chmod(0o700)
        (app / "steer.json").write_text(json.dumps({"url": url}))
        (app / "steer.json").chmod(0o600)
        return self.make_env(run=lambda argv, **_k: _proc(hc_rc, ""), herdr_app_home=app, **kw)

    def test_a_remote_laptop_does_not_fail_for_agents_that_live_elsewhere(self) -> None:
        self.init(workspace=["ops:Ops:ops-orchestrator"])  # the update command leaves a config behind here too
        for system in ("Linux", "Darwin"):
            for tools in (("hc", "steer"), ("steer",)):
                with self.subTest(system=system, tools=tools):
                    checks = steer_setup.phase_herdr(self.client_env(system=system, tools=tools))
                    self.assertEqual([c for c in checks if c["status"] == "fail"], [])
                    ids = {c["id"] for c in checks}
                    self.assertEqual(ids & {"hc", "hc.server", "hc.boot", "hc.ops", "hc.orchestrators", "hc.recovery"}, set())
                    self.assertEqual(_by_id(checks, "herdr.client")["status"], "pass")

    def test_a_local_server_on_the_laptop_is_still_reported(self) -> None:
        checks = steer_setup.phase_herdr(self.client_env(hc_rc=0))
        self.assertIn("hc.server", {c["id"] for c in checks})

    def test_a_machine_that_serves_steer_still_fails_when_its_agents_are_down(self) -> None:
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        unit = self.paths.systemd_dir / steer_setup.SYSTEMD_DECK_UNIT
        plist = self.paths.launchd_dir / f"{steer_setup.LAUNCHD_DECK_LABEL}.plist"
        for marker in (self.paths.db, unit, plist):
            with self.subTest(marker=marker.name):
                env = self.client_env()
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("")
                checks = steer_setup.phase_herdr(env)
                self.assertEqual(_by_id(checks, "hc.server")["status"], "fail")
                self.assertEqual(_by_id(checks, "hc.ops")["status"], "fail")
                marker.unlink()
        for url in ("http://127.0.0.1:8769", "not a url", ""):
            with self.subTest(url=url):
                self.assertFalse(steer_setup.is_remote_client(self.client_env(url=url)))
        self.assertFalse(steer_setup.is_remote_client(self.make_env(herdr_app_home=self.home / "none")))

    def test_one_update_command_works_on_linux_and_on_a_mac_laptop(self) -> None:
        with mock.patch.object(steer_setup, "install_herdr_mods", return_value=[]) as mods:
            mac = self.init(self.client_env(system="Darwin"), herdr_mods=True, herdr_recovery=True)
            self.assertEqual(_by_id(mac["steps"], "herdr.recovery")["action"], "skipped")
            self.assertIn("steer doctor --phase remote", mac["next"])
            self.assertNotIn("steer doctor --phase core", mac["next"])
            first = self.init(herdr_mods=True, herdr_recovery=True)
            again = self.init(herdr_mods=True, herdr_recovery=True)
        self.assertEqual(mods.call_count, 3)
        self.assertTrue(any("restart each running agent" in n for n in first["next"]))
        self.assertFalse(any("restart each running agent" in n for n in again["next"]))  # nothing changed, nothing to do

    def assert_hooks_only(self, env, **flags) -> None:
        with mock.patch("builtins.input", side_effect=AssertionError("asked a question")):
            res = self.init(env, **flags)
        self.assertTrue(res["ok"])
        self.assertEqual(res["steps"][0]["id"], "client")
        self.assertLessEqual({s["id"] for s in res["steps"]}, {"client", "herdr.recovery"})
        self.assertTrue((self.home / ".local/bin/hc-osc7577").is_file())
        for path in (self.paths.config, self.paths.token, self.home / ".local/bin/steer", self.paths.state_dir):
            self.assertFalse(os.path.lexists(path), path)
        self.assertNotIn("steer doctor --phase core", res["next"])
        self.assertFalse(any("host-pressure" in n for n in res["next"]))

    def test_recovery_on_a_client_account_installs_only_the_hook(self) -> None:
        release = Path(self.tmp.name) / "release"
        release.symlink_to(ROOT)  # the shared release this account runs from
        for label, make in (("remote laptop", self.client_env),
                            ("shared release", lambda **kw: self.make_env(shared_release_dir=release, **kw))):
            with self.subTest(account=label):
                self.assert_hooks_only(make(interactive=True), herdr_recovery=True)
                self.assert_hooks_only(make(), herdr_recovery=True)  # a rerun stays a client
                shutil.rmtree(self.home)
                self.home.mkdir(mode=0o755)
        with mock.patch.object(steer_cli, "resolve_caller_identity", return_value=("shop-agent", "shop")):
            self.assert_hooks_only(self.make_env(), herdr_recovery=True)

    def test_a_first_single_user_init_with_recovery_still_creates_the_install(self) -> None:
        res = self.init(herdr_recovery=True)
        self.assertNotIn("client", {s["id"] for s in res["steps"]})
        for path in (self.paths.config, self.paths.token, self.home / ".local/bin/steer", self.home / ".local/bin/hc-osc7577"):
            self.assertTrue(os.path.lexists(path), path)

    def test_a_setup_flag_or_a_local_install_is_never_a_hooks_only_client(self) -> None:
        def client(**flags):
            return steer_setup._hooks_only_client(_init_args(**flags), self.client_env())
        for flag in ("herdr_recovery", "herdr_mods", "herdr_skill"):
            self.assertTrue(client(**{flag: True}), flag)
        self.assertFalse(client(), "a plain init sets this account up")
        for flags in (dict(service=True), dict(workspace=["ops"]), dict(owner_name="Sam"), dict(copy_token=True),
                      dict(vapid_contact="mailto:ops@example.com"), dict(host_pressure=True)):
            with self.subTest(flags=flags):
                self.assertFalse(client(herdr_recovery=True, **flags))
        for marker in (self.paths.db, self.paths.config, self.paths.systemd_dir / steer_setup.SYSTEMD_DECK_UNIT,
                       self.paths.launchd_dir / f"{steer_setup.LAUNCHD_DECK_LABEL}.plist"):
            with self.subTest(marker=marker.name):
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("")
                self.assertFalse(client(herdr_recovery=True))
                marker.unlink()


class DoctorExposePhoneHerdrTests(SetupTestBase):
    def _ts_run(self, serve):
        def run(argv, **_k):
            if argv[:3] == ["tailscale", "serve", "status"]:
                return _proc(0, json.dumps(serve))
            return _proc(0, "")
        return run

    def test_expose_tailscale_serve_and_funnel(self) -> None:
        serve = {"Web": {"box.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8787"}}}}}
        seen = []
        env = self.make_env(run=self._ts_run(serve), http=lambda u, b=None: (seen.append((u, b)) or (401, "")))
        checks = steer_setup.phase_expose(env, 8787, None)
        self.assertTrue(all(c["status"] == "pass" for c in checks), checks)
        self.assertEqual(seen, [("https://box.example.ts.net/api/state", None)])
        serve["AllowFunnel"] = {"box.example.ts.net:443": True}
        checks = steer_setup.phase_expose(self.make_env(run=self._ts_run(serve), http=lambda u, b=None: (401, "")), 8787, None)
        self.assertEqual(_by_id(checks, "tailscale.funnel")["status"], "fail")

    def test_expose_missing_route_open_url_and_proxy_branch(self) -> None:
        checks = steer_setup.phase_expose(self.make_env(run=self._ts_run({})), 8787, None)
        self.assertEqual(_by_id(checks, "tailscale.serve")["status"], "fail")
        self.assertIn("tailscale serve --bg 8787", _by_id(checks, "tailscale.serve")["fix"])
        checks = steer_setup.phase_expose(self.make_env(tools=(), http=lambda u, b=None: (200, "")), 8787, "https://steer.example.com")
        self.assertEqual(_by_id(checks, "expose.https")["status"], "fail")
        checks = steer_setup.phase_expose(self.make_env(tools=()), 8787, None)
        self.assertEqual(_by_id(checks, "expose.method")["status"], "human")
        checks = steer_setup.phase_expose(self.make_env(tools=()), 8787, "http://steer.example.com")
        self.assertEqual(_by_id(checks, "expose.https")["status"], "fail")
        self.assertEqual(steer_setup.tailscale_url_for_port(
            {"Web": {"h.ts.net:8443": {"Handlers": {"/": {"Proxy": "http://localhost:9000"}}}}}, 9000), "https://h.ts.net:8443")

    def test_expose_fails_closed_when_tailscale_serve_status_fails_empty_or_malformed(self) -> None:
        # Regression (t8): failed, empty, or schema-invalid `tailscale serve status --json` must NEVER pass tailscale.funnel,
        # even when an explicit --url answers HTTPS 401.
        cases = [
            _proc(1, ""),
            _proc(0, ""),
            _proc(0, "   "),
            _proc(0, "not-json"),
            _proc(0, "[]"),
            _proc(0, '{"AllowFunnel": "no"}'),
            _proc(0, '{"AllowFunnel": {"h:443": "yes"}}'),
            _proc(0, '{"Web": "bad"}'),
        ]
        for proc_res in cases:
            def _run(argv, _r=proc_res, **_k):
                if argv[:3] == ["tailscale", "serve", "status"]:
                    return _r
                return _proc(0, "")
            env = self.make_env(run=_run, http=lambda u, b=None: (401, ""))
            checks = steer_setup.phase_expose(env, 8787, "https://box.example.ts.net")
            self.assertEqual(_by_id(checks, "tailscale.funnel")["status"], "fail", f"case={proc_res} checks={checks}")

    def test_systemd_unit_rejects_controls_and_escapes_percent_and_dollar(self) -> None:
        # Regression (t8): reject line breaks/control chars; preserve literal % specifiers and ExecStart $ expansion.
        bad_paths = steer_setup.Paths(home=self.home, state_dir=self.home / "bad\ndir")
        with self.assertRaises(steer_setup.SetupError):
            steer_setup.render_systemd_units(bad_paths, 8787, "/usr/bin/python3")
        with self.assertRaises(steer_setup.SetupError):
            steer_setup.render_systemd_units(self.paths, 8787, "/usr/bin/python3\nExecStartPost=/bin/evil")

        tricky = self.home / "s%u $HOME ${X} dir"
        tricky_paths = steer_setup.Paths(home=self.home, state_dir=tricky)
        units = steer_setup.render_systemd_units(tricky_paths, 8787, "/usr/bin/python3")
        deck_unit = units[steer_setup.SYSTEMD_DECK_UNIT]
        # ExecStart must double both % and $ and quote whitespace
        exec_line = next(l for l in deck_unit.splitlines() if l.startswith("ExecStart="))
        self.assertIn("s%%u $$HOME $${X} dir", exec_line)
        self.assertNotIn("s%u ", exec_line)
        self.assertNotIn(" $HOME ", exec_line)
        # Environment line must double % (no specifier expansion) and quote cleanly
        env_line = next(l for l in deck_unit.splitlines() if l.startswith("Environment="))
        self.assertIn('Environment="STEER_CONFIG=', env_line)
        self.assertIn("s%%u $HOME ${X} dir", env_line)

    def test_phone_human_until_subscribed_and_delivered(self) -> None:
        self.init(vapid_contact="mailto:ops@example.com")
        checks = steer_setup.phase_phone(self.make_env())
        self.assertEqual(_by_id(checks, "push.vapid")["status"], "human")
        self.assertEqual(_by_id(checks, "push.subscriptions")["status"], "human")
        d = desk_d.DeskDaemon(db_path=self.paths.db)
        try:
            webpush.ensure_push_table(d.conn)
            webpush.save_subscription(d.conn, "https://push.example/ep1", "p", "a", desk_d.iso_utc())
            d.conn.execute("INSERT INTO push_deliveries(event_key, code, endpoint, state, attempts, title, body, urgency, created_at) "
                           "VALUES ('X1:new', 'X1', 'https://push.example/ep1', 'pushed', 1, 't', 'b', 'normal', 0)")
            d.conn.commit()
        finally:
            d.close()
        fd = os.open(self.paths.vapid, os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, b'{"subject": "mailto:ops@example.com"}')
        os.close(fd)
        checks = steer_setup.phase_phone(self.make_env())
        self.assertTrue(all(c["status"] == "pass" for c in checks), checks)
        os.chmod(self.paths.vapid, 0o644)
        self.assertEqual(_by_id(steer_setup.phase_phone(self.make_env()), "push.vapid")["status"], "fail")
        self.assertEqual(_by_id(steer_setup.phase_phone(self.make_env(crypto=False)), "push.crypto")["status"], "fail")

    def test_herdr_requires_hc_and_checks_orchestrator_names(self) -> None:
        self.init(workspace=["ops:Ops:ops-orchestrator", "shop:Shop:shop-orchestrator"])
        self.assertEqual(steer_setup.phase_herdr(self.make_env(tools=()))[0]["status"], "fail")

        def run(argv, **_k):
            if argv[:2] == ["hc", "get"]:
                return _proc(0 if argv[2] == "ops-orchestrator" else 1)
            return _proc(0, json.dumps({"keeps_running_after_logout": True}))

        checks = steer_setup.phase_herdr(self.make_env(run=run))
        self.assertEqual(_by_id(checks, "hc.server")["status"], "pass")
        self.assertEqual(_by_id(checks, "hc.ops")["status"], "fail")
        self.assertEqual(_by_id(checks, "hc.shop")["status"], "fail")
        self.assertIn("foreground agent", _by_id(checks, "hc.shop")["fix"])

    def test_macos_herdr_doctor_judges_like_single_user_delivery(self) -> None:
        # A native Claude build named by version (any installer layout), a shell, and no Linux-only advice.
        self.init(workspace=["ops:Ops:ops-orchestrator", "shop:Shop:shop-orchestrator"])
        fg = {"ops-orchestrator": "2.1.347", "shop-orchestrator": "zsh"}

        def run(argv, **_k):
            if len(argv) >= 3 and Path(argv[0]).name == "hc" and argv[1] == "get":
                return _proc(0, json.dumps({"address": "t1", "name": argv[2], "state": "live",
                                            "foreground": {"name": fg[argv[2]], "pid": os.getpid()},
                                            "status": {"app": "claude", "state": "idle"}}))
            return _proc(0)

        checks = steer_setup.phase_herdr(self.make_env(run=run, system="Darwin"))
        self.assertEqual(_by_id(checks, "hc.ops")["status"], "pass", _by_id(checks, "hc.ops"))
        shop = _by_id(checks, "hc.shop")
        self.assertEqual((shop["status"], shop["detail"]), ("fail", "unverified foreground=zsh for app=claude"))
        recovery = _by_id(checks, "herdr.recovery")
        self.assertEqual(recovery["status"], "pass")
        self.assertIn("Linux-only", recovery["detail"])
        # Keep restores the terminal; the agent comes back only if it recorded how (a kept terminal can be a shell).
        self.assertIn("hc keep restores the terminal, and the agent resumes only if it recorded how", recovery["detail"])
        self.assertNotIn("brings", recovery["detail"])
        self.assertFalse([c for c in checks if c["id"].startswith("hc.recovery")])
        for row in checks:
            self.assertNotIn("local_app_roots", row.get("fix", ""), row)
            self.assertNotIn("--herdr-recovery", row.get("fix", ""), row)
        # A multi-user Linux config keeps its install-folder advice.
        cfg = json.loads(self.paths.config.read_text())
        cfg["runtime"]["single_user"] = False
        self.paths.config.write_text(json.dumps(cfg))
        checks = steer_setup.phase_herdr(self.make_env(run=run))
        self.assertIn("runtime.local_app_roots", _by_id(checks, "hc.ops")["fix"])

    def test_herdr_doctor_passes_verified_working_local_agent_and_fails_blocked(self) -> None:
        self.init(workspace=["ops:Ops:ops-orchestrator", "shop:Shop:shop-orchestrator"])
        terms = {
            "ops-orchestrator": {"address": "t1", "name": "ops-orchestrator", "state": "live", "agent": "claude-code", "agent_status": "working"},
            "shop-orchestrator": {"address": "t2", "name": "shop-orchestrator", "state": "live", "agent": "claude-code", "agent_status": "blocked"},
        }

        def run(argv, **_k):
            if len(argv) >= 3 and Path(argv[0]).name == "hc" and argv[1] == "get":
                return _proc(0, json.dumps(terms[argv[2]]))
            return _proc(0)

        def fake_verify(self_tr, name, term, *, oldest_age_sec=0, require_ready=True):
            self.assertFalse(require_ready)
            st = term["agent_status"]
            return ("t1", 100, 1, 200, 2, "claude-code", st, "claude"), ("ok", "")

        import hc_transport
        with mock.patch.object(hc_transport.HCTransport, "_verify_local_term", fake_verify):
            checks = steer_setup.phase_herdr(self.make_env(run=run))
        ops_row = _by_id(checks, "hc.ops")
        shop_row = _by_id(checks, "hc.shop")
        self.assertEqual(ops_row["status"], "pass")
        self.assertEqual(ops_row["detail"], "local agent verified (working)")
        self.assertEqual(shop_row["status"], "fail")
        self.assertEqual(shop_row["detail"], "agent is blocked")

    def test_hc_server_reuses_herdr_keeps_running_after_logout_status(self) -> None:
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        for payload, want_status, want_substr in (
            (json.dumps({"keeps_running_after_logout": True, "logout_linger_user": "alice"}), "pass", "survives logout"),
            (json.dumps({"keeps_running_after_logout": False, "logout_linger_user": "alice"}), "warn", "stops after logout"),
            (json.dumps({"keeps_running_after_logout": None}), "warn", "could not be confirmed"),
            (json.dumps({"version": "0.0.1"}), "warn", "could not be confirmed"),
            ("running", "warn", "could not be confirmed"),
        ):
            with self.subTest(payload=payload):
                def run(argv, _p=payload, **_k):
                    if argv[:3] == ["hc", "server", "status"]:
                        return _proc(0, _p)
                    return _proc(1)
                row = _by_id(steer_setup.phase_herdr(self.make_env(run=run)), "hc.server")
                self.assertEqual(row["status"], want_status)
                self.assertIn(want_substr, row["detail"])
                if "stops after logout" in want_substr:
                    self.assertIn("loginctl enable-linger alice", row["fix"])

    def _boot_rows(self, reply, *, tools=("hc", "systemctl"), system="Linux"):
        seen = []

        def run(argv, **_k):
            if argv[0] != "systemctl":
                return _proc(0, json.dumps({"keeps_running_after_logout": True}))
            seen.append(list(argv))
            if isinstance(reply, Exception):
                raise reply
            return reply

        checks = steer_setup.phase_herdr(self.make_env(run=run, tools=tools, system=system))
        return [c for c in checks if c["id"] == "hc.boot"], seen

    def test_hc_boot_unit_is_judged_by_load_state_before_result(self) -> None:
        self.init(workspace=["ops:Ops:ops-orchestrator"])

        def show(load, enabled, result):
            return _proc(0, f"LoadState={load}\nUnitFileState={enabled}\nResult={result}\n")

        (row,), seen = self._boot_rows(show("loaded", "enabled", "success"))
        self.assertEqual(row["status"], "pass")
        self.assertIn("only a real reboot", row["detail"])
        self.assertEqual(seen, [["systemctl", "--user", "show", "hc-boot.service",
                                 "-p", "LoadState", "-p", "UnitFileState", "-p", "Result"]])
        for reply, want in ((show("not-found", "", "success"), "no hc-boot.service"),  # what systemd says when missing
                            (show("not-found", "enabled", "success"), "no hc-boot.service"),
                            (show("masked", "masked", "success"), "cannot load"),
                            (show("loaded", "disabled", "success"), "not enabled"),
                            (show("loaded", "enabled-runtime", "success"), "not enabled"),
                            (show("loaded", "enabled", "exit-code"), "failed the last time"),
                            (_proc(0, "LoadState=loaded\nUnitFileState=enabled\n"), "no readable result"),
                            (_proc(0, "garbage"), "could not be read"),
                            (_proc(1, "LoadState=loaded\nUnitFileState=enabled\nResult=success\n"), "could not be read"),
                            (subprocess.TimeoutExpired("SECRET", 10), "could not be read")):
            with self.subTest(want=want, reply=reply):
                (row,), _ = self._boot_rows(reply)
                self.assertEqual(row["status"], "warn")
                self.assertIn(want, row["detail"])
                self.assertIn("ignore if your own unit starts hc", row["fix"])
                self.assertIn("references/multi-user.md", row["fix"])
                self.assertNotIn("SECRET", json.dumps(row))

    def test_hc_boot_is_skipped_without_systemd(self) -> None:
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        bad = _proc(0, "LoadState=not-found\nUnitFileState=\nResult=success\n")
        self.assertEqual(self._boot_rows(bad, system="Darwin"), ([], []))
        self.assertEqual(self._boot_rows(bad, tools=("hc",)), ([], []))

    def test_multi_user_reference_doc_exists_and_is_linked(self) -> None:
        ref = ROOT / "skills/steer-setup/references/multi-user.md"
        self.assertTrue(ref.is_file())
        text = ref.read_text(encoding="utf-8")
        self.assertIn("hc-boot.service", text)
        self.assertIn("gate-policy.json", text)
        self.assertIn("hc-platform-gate", text)
        self.assertIn("multi-user.md", (ROOT / "skills/steer-setup/references/topology.md").read_text(encoding="utf-8"))
        self.assertIn("multi-user.md", (ROOT / "skills/steer-setup/references/herdr.md").read_text(encoding="utf-8"))

    def test_herdr_core_skill_check_is_informational(self) -> None:
        self.init(workspace=["ops:Ops:ops-orchestrator"])
        env = self.make_env()
        chk = _by_id(steer_setup.phase_herdr(env), "herdr.skill")
        self.assertEqual(chk["status"], "warn")
        self.assertIn("~/.agents/skills", chk["detail"])
        self.assertIn("references/herdr.md", chk["fix"])

        pinned = self.home / ".agents/skills/herdr-core/SKILL.md"
        pinned.parent.mkdir(parents=True)
        pinned.write_bytes(b"x")
        with mock.patch.object(steer_setup, "HERDR_CORE_SKILL_SHA256", hashlib.sha256(b"x").hexdigest()):
            chk = steer_setup.check_herdr_core_skill(env, None)
        self.assertEqual(chk["status"], "pass", chk)
        self.assertNotIn("not the pinned", chk["detail"])
        chk = steer_setup.check_herdr_core_skill(env, None)
        self.assertEqual(chk["status"], "pass")
        self.assertIn("not the pinned", chk["detail"])

        cfg = {"runtime": {"skills_dirs": ["~/.agents/skills", "~/.claude/skills"]}}
        self.assertEqual(steer_setup.herdr_skill_dirs(env, cfg), [self.home / ".agents/skills", self.home / ".claude/skills"])
        chk = steer_setup.check_herdr_core_skill(env, cfg)
        self.assertEqual(chk["status"], "warn")
        self.assertIn("~/.claude/skills", chk["detail"])
        self.assertNotIn("~/.agents/skills", chk["detail"])

    def test_herdr_core_skill_install_matches_pin_and_doc(self) -> None:
        self.assertIn(f"/{steer_setup.HERDR_CORE_SKILL_COMMIT}/", steer_setup.HERDR_CORE_SKILL_URL)
        ref = (Path(steer_setup.__file__).parent / "skills/steer-setup/references/herdr.md").read_text()
        self.assertIn("steer init --herdr-skill", ref)
        self.assertNotIn("```bash\n(", ref)  # the install is the tested helper, not a shell recipe
        for key in ("runtime.skills_dirs", "runtime.skills_dir`"):
            self.assertIn(key, ref)

    def test_remote_flags_env_token_and_missing_config(self) -> None:
        env = self.make_env()
        env.environ = {"STEER_TOKEN": "zzz-secret-zzz"}
        checks = steer_setup.phase_remote(env)
        self.assertEqual(_by_id(checks, "remote.env")["status"], "warn")
        self.assertEqual(_by_id(checks, "remote.config")["status"], "human")
        self.assertNotIn("zzz-secret-zzz", json.dumps(checks))

    def _remote_config(self, url: str = "https://steer.example.test", app_home: Optional[Path] = None) -> Path:
        app_home = app_home or self.home / ".config/herdr-app"
        app_home.mkdir(parents=True, mode=0o700)
        cfg = app_home / "steer.json"
        cfg.write_text(json.dumps({"url": url}))
        os.chmod(cfg, 0o600)
        return app_home

    def test_remote_token_check_runs_the_real_lookup(self) -> None:
        # Regression (D446): doctor called resolve_remote_token(url, rcfg) against its (url_info, *, remote_cfg) signature
        # and every remote phase failed at remote.token. This drives the real lookup, keyring first.
        self._remote_config()
        secret = "kr-secret-token-0123456789"
        keyring_calls, bearers = [], []

        def run(argv, **_k):
            keyring_calls.append(list(argv))
            return _proc(0, secret + "\n")

        def http(url, bearer=None):
            bearers.append(bearer)
            return 200, ""

        checks = steer_setup.phase_remote(self.make_env(run=run, http=http))
        tok = _by_id(checks, "remote.token")
        self.assertEqual(tok["status"], "pass", checks)
        self.assertIn("keyring", tok["detail"])
        self.assertEqual(_by_id(checks, "remote.http")["status"], "pass")
        self.assertEqual(bearers, [secret])
        acct = steer_cli.account_key_for_url("https://steer.example.test")
        self.assertTrue(keyring_calls and all(acct in c for c in keyring_calls), keyring_calls)
        self.assertNotIn(secret, json.dumps(checks))

    def test_remote_token_check_reads_the_per_origin_file_and_reports_none(self) -> None:
        app_home = self._remote_config()
        no_keyring = lambda argv, **_k: _proc(1, "")  # noqa: E731
        checks = steer_setup.phase_remote(self.make_env(run=no_keyring))
        self.assertEqual(_by_id(checks, "remote.token")["status"], "human", checks)
        self.assertIsNone(next((c for c in checks if c["id"] == "remote.http"), None))

        secret = "file-secret-token-0123456789"
        tok_dir = app_home / "data/steer/tokens"
        tok_dir.mkdir(parents=True, mode=0o700)
        tok_file = tok_dir / f"{steer_cli.account_key_for_url('https://steer.example.test')}.token"
        tok_file.write_text(secret)
        os.chmod(tok_file, 0o600)
        checks = steer_setup.phase_remote(self.make_env(run=no_keyring))
        tok = _by_id(checks, "remote.token")
        self.assertEqual(tok["status"], "pass", checks)
        self.assertIn("origin-file", tok["detail"])
        self.assertNotIn(secret, json.dumps(checks))

    def _two_profiles(self) -> Path:
        # Default profile under ~/.config/herdr-app and an alternate one that STEER_HERDR_APP_HOME selects, each with its
        # own URL and its own per-origin token file.
        alt = Path(self.tmp.name) / "alt-herdr-app"
        for url, app_home, secret in (("https://default.example.test", None, "default-secret-0123456789"),
                                      ("https://alternate.example.test", alt, "alternate-secret-0123456789")):
            home = self._remote_config(url, app_home)
            tok_dir = home / "data/steer/tokens"
            tok_dir.mkdir(parents=True, mode=0o700)
            tok_file = tok_dir / f"{steer_cli.account_key_for_url(url)}.token"
            tok_file.write_text(secret)
            os.chmod(tok_file, 0o600)
        return alt

    def _probe(self, **env_kw):
        probed = []

        def http(url, bearer=None):
            probed.append((url, bearer))
            return 200, ""

        no_keyring = lambda argv, **_k: _proc(1, "")  # noqa: E731
        checks = steer_setup.phase_remote(self.make_env(run=no_keyring, http=http, **env_kw))
        return checks, probed

    def test_remote_phase_probes_the_profile_steer_remote_selects(self) -> None:
        # Security HOLD on d5d135c8: doctor hardcoded ~/.config/herdr-app, so with STEER_HERDR_APP_HOME set the CLI talked to
        # the alternate origin while doctor reported success against the default one.
        alt = self._two_profiles()
        environ = {"STEER_HERDR_APP_HOME": str(alt)}
        checks, probed = self._probe(environ=environ)
        self.assertEqual(_by_id(checks, "remote.token")["status"], "pass", checks)
        self.assertEqual(probed, [("https://alternate.example.test/api/state", "alternate-secret-0123456789")])
        self.assertIn("alternate.example.test", _by_id(checks, "remote.config")["detail"])
        self.assertNotIn("default.example.test", json.dumps(checks))

        # The same origin steer --remote resolves under the same environment.
        no_keyring = lambda argv, **_k: _proc(1, "")  # noqa: E731
        with mock.patch.dict(os.environ, environ):
            url_info, token, _src = steer_cli._resolve_remote_context(
                argparse.Namespace(remote=True, url=None, token_file=None), runner=no_keyring)
        self.assertEqual(url_info["origin"] + "/api/state", probed[0][0])
        self.assertEqual(token, probed[0][1])

        # Without the override both pick the default profile.
        checks, probed = self._probe()
        self.assertEqual(probed, [("https://default.example.test/api/state", "default-secret-0123456789")])

    def test_remote_phase_honours_the_main_herdr_app_home_override(self) -> None:
        alt = self._two_profiles()
        checks, probed = self._probe(herdr_app_home=alt)
        self.assertEqual(probed, [("https://alternate.example.test/api/state", "alternate-secret-0123456789")])

    def test_steer_setup_calls_into_steer_cli_match_live_signatures(self) -> None:
        # Every steer_cli.<fn>(...) call in steer_setup binds against the real signature, so drift fails here, not on a user's doctor run.
        import ast
        import inspect

        tree = ast.parse((ROOT / "steer_setup.py").read_text(encoding="utf-8"))
        seen = set()
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "steer_cli"):
                continue
            fn = getattr(steer_cli, node.func.attr, None)
            self.assertTrue(callable(fn), f"steer_cli.{node.func.attr} (line {node.lineno}) is missing")
            if any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords):
                continue
            try:
                inspect.signature(fn).bind(*([None] * len(node.args)), **{k.arg: None for k in node.keywords})
            except TypeError as exc:
                self.fail(f"steer_setup.py:{node.lineno} steer_cli.{node.func.attr}: {exc}")
            seen.add(node.func.attr)
        self.assertIn("resolve_remote_token", seen)


class AlertTests(SetupTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.db = Path(self.tmp.name) / "desk.db"

    def _alert(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = steer_cli.main(["alert", *argv, "--db", str(self.db), "--json"], override_user=steer_cli.OPERATOR_USERNAME)
        return rc, json.loads(out.getvalue() or "{}"), err.getvalue()

    def test_alert_opens_escalates_and_resolves_in_place(self) -> None:
        rc, r1, _ = self._alert("--key", "disk:root", "--severity", "watch", "--subject", "Root disk at 91%",
                                "--body", "The root disk is filling up.", "--metric", "used=91%", "--send")
        self.assertEqual(rc, 0, r1)
        code = r1["delivery"]["result"]["code"]
        self.assertFalse(r1["delivery"]["result"]["updated"])
        self.assertIn("push", r1["delivery"]["result"])
        rc, r2, _ = self._alert("--key", "disk:root", "--severity", "urgent", "--subject", "Root disk at 97%",
                                "--body", "Writes will fail soon.", "--metric", "used=97%", "--send")
        self.assertEqual(r2["delivery"]["result"]["code"], code)
        self.assertTrue(r2["delivery"]["result"]["escalated"])
        rc, r3, _ = self._alert("--key", "disk:root", "--resolve", "--send")
        self.assertEqual(rc, 0, r3)
        self.assertEqual(r3["alert"]["subject"], "Root disk at 97%")
        conn = sqlite3.connect(self.db)
        rows = conn.execute("SELECT code, urgency, context, alert_meta_json FROM items WHERE alert_key = 'disk:root'").fetchall()
        conn.close()
        self.assertEqual(len(rows), 1)
        meta = json.loads(rows[0][3])
        self.assertEqual(meta["source"], "monitor")
        self.assertEqual(meta["severity"], "resolved")
        self.assertEqual([h["event"] for h in meta["history"]], ["opened", "escalated", "resolved"])
        self.assertIn("- used: 97%", rows[0][2])  # resolving keeps the card's facts

    def test_alert_validation(self) -> None:
        rc, res, _ = self._alert("--key", "Bad Key!", "--subject", "x", "--body", "y")
        self.assertEqual(rc, 1)
        self.assertIn("--key", res["error"])
        rc, res, _ = self._alert("--key", "nothing:here", "--resolve", "--send")
        self.assertEqual(rc, 1)
        rc, res, _ = self._alert("--key", "a:b", "--subject", "x", "--body", "y", "--metric", "novalue")
        self.assertEqual(rc, 1)
        rc, res, _ = self._alert("--key", "bill:card", "--subject", "Charge failed",
                                 "--body", "key ghp_aB3dE5gH7jK9mN1pQ3sT5vX7zA9cE1gH3jK5 leaked", "--send")
        self.assertEqual(rc, 1)
        self.assertIn("credential", res["error"])
        rc, res, _ = self._alert("--key", "bill:card", "--subject", "Charge failed", "--body", "see ~/.local/x/log", "--send")
        self.assertEqual(rc, 1)
        rc, res, _ = self._alert("--key", "a:b", "--subject", "x", "--body", "y", "--send", "--dry-run")
        self.assertEqual(rc, 1)

    def test_alert_dry_run_writes_nothing_and_counts_map_to_meta(self) -> None:
        rc, res, _ = self._alert("--key", "shop:checkout-errors", "--severity", "urgent", "--subject", "Checkout errors",
                                 "--body", "Orders are failing at payment.", "--metric", "events=14", "--metric", "users=9")
        self.assertEqual(rc, 0)
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["alert"]["alert_meta"]["events"], 14)
        self.assertEqual(res["alert"]["urgency"], "urgent")
        self.assertFalse(self.db.exists())

    def test_business_agent_accounts_cannot_create_alerts(self) -> None:
        with self.assertRaises(steer_setup.SetupError):
            steer_setup.run_alert(SimpleNamespace(owner=None, send=True, dry_run=False, resolve=False, key="a:b", db=None),
                                  caller_biz="shop")

    def test_doctor_alerts_phase(self) -> None:
        self.paths = steer_setup.Paths(home=self.home, state_dir=self.db.parent)
        checks = steer_setup.phase_alerts(self.make_env())
        self.assertEqual(_by_id(checks, "alerts.roundtrip")["status"], "fail")
        self._alert("--key", "setup:test", "--subject", "Setup test alert", "--body", "Fires then resolves.", "--send")
        self.assertEqual(_by_id(steer_setup.phase_alerts(self.make_env()), "alerts.roundtrip")["status"], "fail")
        self._alert("--key", "setup:test", "--resolve", "--send")
        checks = steer_setup.phase_alerts(self.make_env())
        self.assertEqual(_by_id(checks, "alerts.roundtrip")["status"], "pass")
        self.assertEqual(_by_id(checks, "alerts.unique")["status"], "pass")
        self.assertEqual(_by_id(checks, "alerts.schedule")["status"], "warn")
        cron = self.make_env(tools=("crontab",), run=lambda argv, **k: _proc(0, "*/5 * * * * steer alert --key x"))
        self.assertEqual(_by_id(steer_setup.phase_alerts(cron), "alerts.schedule")["status"], "pass")
        # HS622: the built-in host-pressure timer is an alert producer, recognised by what its service runs.
        timers = ("Fri 2026-12-11 09:53:08 PST 1min 41s Fri 2026-12-11 09:48:08 PST 3min ago steer-host-pressure.timer"
                  " steer-host-pressure.service\nFri 2026-12-11 09:51:36 PST 9s Fri 2026-12-11 09:51:06 PST 20s ago"
                  " desk-drain.timer desk-drain.service\n")
        systemd = self.make_env(tools=("systemctl",), run=lambda argv, **k: _proc(0, timers))
        self.assertEqual(_by_id(steer_setup.phase_alerts(systemd), "alerts.schedule")["status"], "warn",
                         "a timer that runs something else is not an alert producer")
        unit = self.paths.systemd_dir / "steer-host-pressure.service"
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text("[Service]\nType=oneshot\nExecStart=%h/.local/share/desk/steer host-pressure --send --json\n"
                        "ExecStart=/usr/bin/sleep 65\n")
        sched = _by_id(steer_setup.phase_alerts(systemd), "alerts.schedule")
        self.assertEqual((sched["status"], sched["detail"]), ("pass", "steer-host-pressure.timer runs steer-host-pressure.service"))
        unit.write_text("[Service]\nExecStart=%h/.local/share/desk/steer host-pressure --json\n")
        self.assertEqual(_by_id(steer_setup.phase_alerts(systemd), "alerts.schedule")["status"], "warn",
                         "a dry host-pressure run sends nothing")
        unit.write_text("[Service]\nExecStart=/usr/bin/echo steer host-pressure --send\n")
        self.assertEqual(_by_id(steer_setup.phase_alerts(systemd), "alerts.schedule")["status"], "warn",
                         "a command that only mentions the producer is not one")
        # The effective command decides: a drop-in that turns sending on counts, one that resets it away does not.
        dropin = self.paths.systemd_dir / "steer-host-pressure.service.d" / "20-send.conf"
        dropin.parent.mkdir()
        dropin.write_text("[Service]\nExecStart=\nExecStart=%h/.local/share/desk/steer host-pressure --send --json\n")
        self.assertEqual(_by_id(steer_setup.phase_alerts(systemd), "alerts.schedule")["status"], "pass")
        unit.write_text("[Service]\nExecStart=%h/.local/share/desk/steer host-pressure --send --json\n")
        dropin.write_text("[Service]\nExecStart=\nExecStart=/usr/bin/true\n")
        self.assertEqual(_by_id(steer_setup.phase_alerts(systemd), "alerts.schedule")["status"], "warn",
                         "a drop-in that resets ExecStart overrides the file's alert command")
        dropin.write_bytes(b"[Service]\n# \xff\xfe\nExecStart=\nExecStart=/usr/bin/true\n")
        self.assertEqual(_by_id(steer_setup.phase_alerts(systemd), "alerts.schedule")["status"], "warn")
        self.paths.config.write_text('{"sentry_auth_token": "x"}')
        self.assertEqual(_by_id(steer_setup.phase_alerts(self.make_env()), "alerts.secrets")["status"], "fail")


class BundledFixTests(unittest.TestCase):
    def test_server_and_demo_run_without_cryptography(self) -> None:
        script = (
            "import sys, json, threading, urllib.request, urllib.error, tempfile, pathlib\n"
            "sys.modules['cryptography'] = None\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "import webpush, deck_pwa, demo_mode, steer_config\n"
            "assert webpush.CRYPTO_AVAILABLE is False and deck_pwa.PUSH_AVAILABLE is False\n"
            "assert webpush.send_push({'endpoint': 'https://x', 'p256dh': 'a', 'auth': 'b'}, {}, {})[0] == 0\n"
            "try:\n    deck_pwa.main(['--help'])\nexcept SystemExit as e:\n    assert e.code == 0\n"
            "td = pathlib.Path(tempfile.mkdtemp())\n"
            "demo_mode.seed_demo_workspace(td / 'd.db', td / 'assets', td / 'bd' / 'deck.json')\n"
            "srv = deck_pwa.run_server(host='127.0.0.1', port=0, db_path=td / 'd.db', demo_mode=True,"
            " config=steer_config.load_steer_config(use_starter_only=True))\n"
            "threading.Thread(target=srv.serve_forever, daemon=True).start()\n"
            "base = f'http://127.0.0.1:{srv.server_address[1]}'\n"
            "assert urllib.request.urlopen(base + '/api/state').status == 200\n"
            "try:\n    urllib.request.urlopen(base + '/api/push/key'); raise SystemExit('push key served')\n"
            "except urllib.error.HTTPError as e:\n    assert e.code == 403\n"
            "import desk_d\n"
            "d = desk_d.DeskDaemon(db_path=td / 'd.db')\n"
            "r = webpush.notify_all(d.conn, 't', 'b', code='X1')\n"
            "assert r.get('sent') == 0, r\n"
            "srv.shutdown(); print('OK')\n"
        )
        proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("OK", proc.stdout)

    def test_push_disabled_warning_on_startup(self) -> None:
        script = (
            "import sys\nsys.modules['cryptography'] = None\n"
            f"sys.path.insert(0, {str(ROOT)!r})\nimport deck_pwa\n"
            "try:\n    deck_pwa.main(['--host', '0.0.0.0'])\nexcept (SystemExit, ValueError):\n    pass\n"
        )
        proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
        self.assertIn("web push disabled", proc.stderr)
        self.assertIn("pip install --user cryptography", proc.stderr)

    def test_default_port_is_8787_everywhere(self) -> None:
        self.assertEqual(deck_pwa.DEFAULT_PORT, 8787)
        self.assertEqual(steer_setup.DEFAULT_PORT, 8787)
        for rel in ("README.md", "herdr/steer/RECIPE.md", "herdr/steer/mods/steer/auth.js",
                    "herdr/steer/mods/steer/main.js", "herdr/steer/mods/steer/cards.js"):
            self.assertNotIn("8765", (ROOT / rel).read_text(encoding="utf-8"), rel)
        self.assertIn('DEFAULT_DEMO_URL = "http://127.0.0.1:8787"', (ROOT / "herdr/steer/mods/steer/auth.js").read_text())

    def test_single_user_mode_routes_every_workspace_through_local_hc(self) -> None:
        cfg = steer_config.load_steer_config(use_starter_only=True)
        self.assertIs(cfg["runtime"]["single_user"], False)
        with self.assertRaises(ValueError):
            steer_config.validate_config({**cfg, "runtime": {"single_user": "yes"}})
        other = next(w["id"] for w in cfg["workspaces"] if w["id"] != desk_d.LOCAL_OWNER)
        seen = []
        t = desk_d.HCTransport(hc_bin="/bin/false", single_user=True, use_gate_socket=False)
        with mock.patch.object(t, "_deliver_local_hc", side_effect=lambda *a, **k: seen.append(a[0]) or ("delivered", "ok")):
            self.assertEqual(t.deliver(other, f"{other}-orchestrator", "hi")[0], "delivered")
        self.assertEqual(seen, [f"{other}-orchestrator"])
        t2 = desk_d.HCTransport(hc_bin="/bin/false", single_user=False, use_gate_socket=False)
        status, detail = t2.deliver(other, f"{other}-orchestrator", "hi")
        self.assertEqual(status, "error")
        self.assertIn("gate socket required", detail)

    def test_monitor_alert_source_and_sentry_button_gating(self) -> None:
        meta = desk_d.validate_alert_meta({"alert_key": "disk:root", "severity": "watch", "source": "monitor"})
        self.assertEqual(meta["source"], "monitor")
        deck_js = (ROOT / "static/js/deck.js").read_text()
        detail_js = (ROOT / "static/js/detail.js").read_text()
        self.assertIn("function isSentryAlert(meta)", deck_js)
        self.assertIn('isSentryAlert(meta) && canAskAlertCloseout(item) ? `<div class="alert-closeout-bar"', deck_js)
        self.assertIn('isSentryAlert(alertMeta) && canAskAlertCloseout(item) ? `<div class="alert-closeout-bar"', detail_js)

    def test_local_send_pushes_new_cards_best_effort(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "desk.db"
            captured = []
            with mock.patch.object(webpush, "notify_all", side_effect=lambda *a, **k: captured.append(k) or {"sent": 1}):
                res = steer_cli.send_via_local_desk(
                    {"kind": "notice", "subject": "Push test", "body": "Tap Got it.", "urgency": "normal"},
                    owner=steer_cli.LOCAL_OWNER, db_path=db,
                )
            self.assertEqual(res["push"], {"sent": 1})
            self.assertEqual(captured[0]["event_key"], f"{res['result']['code']}:new")
            with mock.patch.object(webpush, "CRYPTO_AVAILABLE", False):
                d = desk_d.DeskDaemon(db_path=db)
                try:
                    r = steer_cli.push_new_local_card(d, code="X1", owner="ops", subject="s")
                finally:
                    d.close()
            self.assertIn("skipped", r)


class SkillDocsTests(unittest.TestCase):
    SKILL = ROOT / "skills/steer-setup/SKILL.md"

    def test_router_skill_shape_and_references(self) -> None:
        text = self.SKILL.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: steer-setup\ndescription: "))
        self.assertLessEqual(len(text.splitlines()), 120)
        for ref in ("expose", "phone", "herdr", "alerts", "playbook"):
            self.assertTrue((ROOT / f"skills/steer-setup/references/{ref}.md").is_file(), ref)
            self.assertIn(f"references/{ref}.md", text)
        self.assertIn("Steer requires Herdr (`hc`)", text)
        self.assertIn("steer action", text)
        for phase in steer_setup.PHASES:
            self.assertIn(phase, text)

    def test_docs_state_herdr_required_and_alerts_provider_agnostic(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Steer requires Herdr (`hc`)", readme)
        self.assertIn("steer init", readme)
        self.assertIn("steer doctor", readme)
        alerts = (ROOT / "skills/steer-setup/references/alerts.md").read_text(encoding="utf-8")
        self.assertIn("Optional adapter: Sentry", alerts)
        self.assertIn("any business", alerts)
        core = alerts.split("## Optional adapter")[0]
        self.assertNotIn("Sentry", core)

    def test_doctor_fix_lines_never_reference_missing_flags(self) -> None:
        parser = steer_cli.build_parser()
        sub = next(a for a in parser._actions if a.dest == "cmd").choices
        flags = {opt for name in ("init", "doctor", "alert") for a in sub[name]._actions for opt in a.option_strings}
        src = (ROOT / "steer_setup.py").read_text(encoding="utf-8")
        for m in re.finditer(r"steer (?:init|doctor|alert)((?: --[a-z][a-z-]*)+)", src):
            for f in m.group(1).split():
                self.assertIn(f, flags, m.group(0))



class DoctorSkillsSyncTests(SetupTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.repo = Path(self.tmp.name) / "repo"
        for name in ("steer-card", "steer-visual"):
            (self.repo / "skills" / name).mkdir(parents=True)
            (self.repo / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\ncanonical\n")
        self.paths.repo_dir = self.repo
        self.installed = self.home / ".agents/skills"

    def _install(self, name: str, text: str) -> None:
        (self.installed / name).mkdir(parents=True, exist_ok=True)
        (self.installed / name / "SKILL.md").write_text(text)

    def test_skipped_without_agents_skills_dir_or_canonical_checkout(self) -> None:
        self.assertEqual(steer_setup.check_skills_sync(self.make_env())["status"], "warn")
        self.installed.mkdir(parents=True)
        self.paths.repo_dir = Path(self.tmp.name) / "no-repo"
        self.assertIsNone(steer_setup.check_skills_sync(self.make_env()))

    def test_pass_when_installed_skills_match_canonical(self) -> None:
        for name in ("steer-card", "steer-visual"):
            self._install(name, (self.repo / "skills" / name / "SKILL.md").read_text())
        c = steer_setup.check_skills_sync(self.make_env())
        self.assertEqual(c["status"], "pass", c)
        self.assertEqual(c["id"], "skills.sync")
        self.assertIn("steer-card, steer-visual", c["detail"])
        self.init()
        self.assertEqual(_by_id(steer_setup.phase_core(self.make_env()), "skills.sync")["status"], "pass")

    def test_warn_with_drift_details_when_stale_or_missing(self) -> None:
        self._install("steer-visual", "---\nname: steer-visual\n---\nold copy\n")
        c = steer_setup.check_skills_sync(self.make_env())
        self.assertEqual(c["status"], "warn", c)
        self.assertIn("steer-card missing", c["detail"])
        self.assertIn("steer-visual stale (sha256 ", c["detail"])
        self.assertIn("~/.agents/skills", c["fix"])

    def _link_release(self):
        """Install every skill as a symlink into a shared release reached through its own `current` symlink."""
        release = Path(self.tmp.name) / "releases/v1"
        shutil.copytree(self.repo / "skills", release / "skills")
        current = Path(self.tmp.name) / "current"
        current.symlink_to(release)
        self.installed.mkdir(parents=True)
        for name in ("steer-card", "steer-visual"):
            (self.installed / name).symlink_to(current / "skills" / name)
        return release, self.make_env(shared_release_dir=current)

    def test_a_symlink_to_the_same_skill_in_the_shared_release_passes(self) -> None:
        release, env = self._link_release()
        self.assertEqual(steer_setup.check_skills_sync(env)["status"], "pass")
        (release / "skills/steer-card/SKILL.md").write_text("older\n")
        self.assertIn("steer-card stale", steer_setup.check_skills_sync(env)["detail"])

    def test_any_other_skill_symlink_warns(self) -> None:
        release, env = self._link_release()
        link = self.installed / "steer-card"
        copy = Path(self.tmp.name) / "copy/steer-card"
        shutil.copytree(self.repo / "skills/steer-card", copy)
        shutil.copytree(copy, release / "skills/steer-extra")
        for label, target in (("outside", copy), ("the checkout itself", self.repo / "skills/steer-card"),
                              ("another folder of the release", release / "skills/steer-extra"),
                              ("dangling", release / "skills/none"), ("loop", link)):
            with self.subTest(target=label):
                link.unlink()
                link.symlink_to(target)
                c = steer_setup.check_skills_sync(env)
                self.assertEqual(c["status"], "warn")
                self.assertIn("steer-card missing", c["detail"])
        link.unlink()
        link.symlink_to(release / "skills/steer-card")
        self.assertEqual(steer_setup.check_skills_sync(env)["status"], "pass")
        self.assertEqual(steer_setup.check_skills_sync(self.make_env())["status"], "warn", "no shared release here")
        (release / "skills/steer-card/notes.md").symlink_to(copy / "SKILL.md")  # a link inside the skill
        self.assertIn("steer-card missing", steer_setup.check_skills_sync(env)["detail"])
        shutil.rmtree(release / "skills/steer-card")
        (release / "skills/steer-card").symlink_to(copy)  # the release's own folder leads outside
        self.assertIn("steer-card missing", steer_setup.check_skills_sync(env)["detail"])


class DoctorSharedReleaseTests(SetupTestBase):
    """Read-only drift check of the multi-UID shared release against the Steer running here."""

    FILES = ("steer", "steer_cli.py", "steer_config.py", "steer_paths.py", "steer_setup.py", "steer_validate.py", "steer_quota.py")

    def setUp(self) -> None:
        super().setUp()
        base = Path(self.tmp.name)
        self.repo = base / "install"
        self.shared = base / "release" / "current"
        for root in (self.repo, self.shared):
            for name in self.FILES:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(f"# {name} v1\n")
            (root / "skills/steer-card").mkdir(parents=True)
            (root / "skills/steer-card/SKILL.md").write_text("---\nname: steer-card\n---\nv1\n")
        (self.shared / "shared").mkdir()
        (self.shared / "shared/design-tokens.json").write_text("{}\n")
        (self.shared / "steer.profile.json").write_text("{}\n")
        self.paths.repo_dir = self.repo
        self._seal()

    def _seal(self, version: str = "a" * 40) -> None:
        (self.shared / "VERSION").write_text(version + "\n")
        (self.shared / "CONTENT-SHA256").write_text(steer_setup.shared_release_content_sha256(self.shared) + "\n")

    def _check(self):
        return steer_setup.check_shared_release(self.make_env(shared_release_dir=self.shared))

    def test_skipped_when_no_shared_release_exists(self) -> None:
        self.assertIsNone(steer_setup.check_shared_release(self.make_env()))
        self.assertNotIn("shared.release", [c["id"] for c in steer_setup.phase_core(self.make_env())])

    def test_pass_when_release_matches_this_install(self) -> None:
        c = self._check()
        self.assertEqual(c["status"], "pass", c)
        self.assertIn("shared release aaaaaaaaaaaa", c["detail"])
        self.assertIn("matches this install (8 files compared)", c["detail"])
        self.assertIn("shared.release", [x["id"] for x in steer_setup.phase_core(self.make_env(shared_release_dir=self.shared))])

    def test_warns_on_stale_cli_missing_module_and_stale_skill(self) -> None:
        (self.repo / "steer_cli.py").write_text("# steer_cli.py v2\n")
        (self.repo / "skills/steer-card/SKILL.md").write_text("---\nname: steer-card\n---\nv2\n")
        (self.shared / "steer_validate.py").unlink()
        self._seal()
        c = self._check()
        self.assertEqual(c["status"], "warn", c)
        for needle in ("steer_cli.py differs", "steer_validate.py missing", "skills/steer-card stale"):
            self.assertIn(needle, c["detail"])
        self.assertIn("republish the shared release", c["fix"])

    def test_skill_falls_back_to_installed_agent_skill_when_install_has_none(self) -> None:
        shutil.rmtree(self.repo / "skills")
        installed = self.home / ".agents/skills/steer-card"
        installed.mkdir(parents=True)
        (installed / "SKILL.md").write_text("---\nname: steer-card\n---\nnewer\n")
        c = self._check()
        self.assertEqual(c["status"], "warn", c)
        self.assertIn("skills/steer-card stale", c["detail"])

    def test_warns_when_files_do_not_match_content_marker_or_markers_missing(self) -> None:
        (self.shared / "steer_setup.py").write_text("# hand edited\n")
        c = self._check()
        self.assertEqual(c["status"], "warn", c)
        self.assertIn("files do not match its CONTENT-SHA256", c["detail"])
        (self.shared / "VERSION").unlink()
        c = self._check()
        self.assertEqual(c["status"], "warn", c)
        self.assertIn("no valid VERSION marker", c["detail"])

    def test_pass_when_running_from_the_shared_release_itself(self) -> None:
        self.paths.repo_dir = self.shared
        c = self._check()
        self.assertEqual(c["status"], "pass", c)
        self.assertIn("runs from the shared release", c["detail"])

    @unittest.skipUnless(shutil.which("bash") and shutil.which("sha256sum"), "needs bash + coreutils")
    def test_content_hash_matches_the_publishers_shell_pipeline(self) -> None:
        script = (
            'cd "$1" && find steer steer_cli.py steer_config.py steer_paths.py steer_setup.py steer_validate.py steer_quota.py steer.profile.json shared skills '
            "-type f | LC_ALL=C sort | while IFS= read -r f; do "
            'printf "%s  %s\\n" "$(sha256sum < "$f" | cut -d\' \' -f1)" "$f"; done | sha256sum | cut -d\' \' -f1'
        )
        proc = subprocess.run(["bash", "-c", script, "_", str(self.shared)], capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), steer_setup.shared_release_content_sha256(self.shared))


class HerdrModsSetupAndDoctorTests(SetupTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / "herdr/steer/mods/steer").mkdir(parents=True)
        (self.repo / "herdr/steer/mods/steer-tabs").mkdir(parents=True)
        (self.repo / "herdr/steer/themes").mkdir(parents=True)
        (self.repo / "herdr/steer/layouts").mkdir(parents=True)
        (self.repo / "steer").write_text("#!/bin/sh\n")
        (self.repo / "herdr/steer/mods/steer/mod.json").write_text('{"name":"steer"}\n')
        (self.repo / "herdr/steer/mods/steer/main.js").write_text("export default {};\n")
        (self.repo / "herdr/steer/mods/steer-tabs/mod.json").write_text('{"name":"steer-tabs"}\n')
        (self.repo / "herdr/steer/mods/steer-tabs/main.js").write_text("export default {};\n")
        (self.repo / "herdr/steer/themes/dither-dark.json").write_text('{"name":"dither-dark"}\n')
        (self.repo / "herdr/steer/themes/paper-light.json").write_text('{"name":"paper-light"}\n')
        (self.repo / "herdr/steer/layouts/steer.json").write_text('{"layout":"steer"}\n')
        (self.repo / "herdr/steer/layouts/steer.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>\n')
        self.paths.repo_dir = self.repo

    def test_init_herdr_mods_installs_idempotently_with_ownership_safe_pruning(self) -> None:
        env = self.make_env(tools=("hc", "tailscale", "steer", "herdr-app"))
        herdr_home = self.home / ".config/herdr-app"

        # Pre-existing user file inside mods/steer MUST be preserved across install & updates.
        (herdr_home / "mods/steer").mkdir(parents=True)
        (herdr_home / "mods/steer/user-custom.js").write_text("// operator custom helper\n")

        # Add two repo files that will later disappear upstream: one stays unmodified, one is edited by the user.
        (self.repo / "herdr/steer/mods/steer/old-clean.js").write_text("// old installer file\n")
        (self.repo / "herdr/steer/mods/steer/old-edited.js").write_text("// old installer file 2\n")

        res1 = self.init(env=env, herdr_mods=True)
        self.assertTrue(res1["ok"])
        self.assertEqual((herdr_home / "mods/steer/main.js").read_text(), "export default {};\n")
        self.assertEqual((herdr_home / "mods/steer-tabs/mod.json").read_text(), '{"name":"steer-tabs"}\n')
        self.assertEqual((herdr_home / "themes/dither-dark.json").read_text(), '{"name":"dither-dark"}\n')
        self.assertEqual((herdr_home / "layouts/steer.json").read_text(), '{"layout":"steer"}\n')
        self.assertEqual((herdr_home / "layouts/steer.svg").read_text(), '<svg xmlns="http://www.w3.org/2000/svg"/>\n')
        self.assertEqual((herdr_home / "mods/steer/user-custom.js").read_text(), "// operator custom helper\n")
        self.assertIn("steer doctor --phase herdr", res1["next"])
        check_calls = [c for c in self.calls if c[:2] == ["herdr-app", "check"]]
        self.assertEqual(len(check_calls), 2)

        # Ownership manifest lives outside mods/ and records only installer-owned files.
        manifest_path = herdr_home / "data/steer/herdr-mods-manifest.json"
        self.assertTrue(manifest_path.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(manifest_path).st_mode), 0o600)
        manifest = json.loads(manifest_path.read_text())
        self.assertIn("mods/steer/old-clean.js", manifest["files"])
        self.assertIn("mods/steer/old-edited.js", manifest["files"])
        self.assertIn("themes/dither-dark.json", manifest["files"])
        self.assertIn("layouts/steer.json", manifest["files"])
        self.assertNotIn("mods/steer/user-custom.js", manifest["files"])

        # Doctor passes cleanly even with preserved user-custom.js present.
        self.assertEqual(_by_id(steer_setup.phase_herdr(env), "herdr-app.mods")["status"], "pass")

        # Upstream removes old-clean.js and old-edited.js; user edits old-edited.js and adds a custom theme.
        (self.repo / "herdr/steer/mods/steer/old-clean.js").unlink()
        (self.repo / "herdr/steer/mods/steer/old-edited.js").unlink()
        (herdr_home / "mods/steer/old-edited.js").write_text("// locally modified by user\n")
        (herdr_home / "themes/custom-user.json").write_text('{"name":"custom"}\n')

        # Before re-running init, doctor surfaces the unmodified removed installer file as stale.
        stale_chk = _by_id(steer_setup.phase_herdr(env), "herdr-app.mods")
        self.assertEqual(stale_chk["status"], "warn", stale_chk)
        self.assertIn("herdr-app.mods stale", stale_chk["detail"])
        self.assertEqual(stale_chk["fix"], "steer init --herdr-mods")

        # Re-run init: unmodified installer-owned old-clean.js is pruned; user-custom.js & locally-modified old-edited.js stay!
        res2 = self.init(env=env, herdr_mods=True)
        by_step = {s["id"]: s for s in res2["steps"]}
        self.assertEqual(by_step["herdr.steer"]["action"], "updated")
        self.assertEqual(by_step["herdr.steer-tabs"]["action"], "kept")
        self.assertEqual(by_step["herdr.themes"]["action"], "kept")
        self.assertEqual(by_step["herdr.layouts"]["action"], "kept")
        self.assertFalse((herdr_home / "mods/steer/old-clean.js").exists())
        self.assertEqual((herdr_home / "mods/steer/old-edited.js").read_text(), "// locally modified by user\n")
        self.assertEqual((herdr_home / "mods/steer/user-custom.js").read_text(), "// operator custom helper\n")
        self.assertTrue((herdr_home / "themes/custom-user.json").is_file())
        self.assertEqual(_by_id(steer_setup.phase_herdr(env), "herdr-app.mods")["status"], "pass")

        # Third run is completely idempotent (`kept`) and preserves both user files.
        res3 = self.init(env=env, herdr_mods=True)
        by_step3 = {s["id"]: s for s in res3["steps"]}
        for sid in ("herdr.steer", "herdr.steer-tabs", "herdr.themes", "herdr.layouts"):
            self.assertEqual(by_step3[sid]["action"], "kept", sid)
        self.assertTrue((herdr_home / "mods/steer/user-custom.js").is_file())
        self.assertTrue((herdr_home / "mods/steer/old-edited.js").is_file())

    def test_init_herdr_mods_fails_closed_on_unowned_collision_without_mutating_disk(self) -> None:
        env = self.make_env(tools=("hc", "steer", "herdr-app"))
        herdr_home = self.home / ".config/herdr-app"
        (herdr_home / "mods/steer").mkdir(parents=True)
        colliding = herdr_home / "mods/steer/main.js"
        colliding.write_text("// user-written custom main.js\n")

        with self.assertRaises(steer_setup.SetupError) as ctx:
            self.init(env=env, herdr_mods=True)
        self.assertIn("mods/steer/main.js", str(ctx.exception))
        # Zero disk mutations under ~/.config/herdr-app: user file untouched, no other files/manifest written.
        self.assertEqual(colliding.read_text(), "// user-written custom main.js\n")
        self.assertFalse((herdr_home / "mods/steer/mod.json").exists())
        self.assertFalse((herdr_home / "mods/steer-tabs").exists())
        self.assertFalse((herdr_home / "themes").exists())
        self.assertFalse((herdr_home / "layouts").exists())
        self.assertFalse((herdr_home / "data/steer/herdr-mods-manifest.json").exists())

    def test_init_herdr_mods_fails_closed_on_unowned_theme_or_layout_collision_before_any_writes(self) -> None:
        env = self.make_env(tools=("hc", "steer", "herdr-app"))
        herdr_home = self.home / ".config/herdr-app"

        # 1. Unowned differing theme file fails closed before writing ANY mod, theme, layout, or manifest.
        (herdr_home / "themes").mkdir(parents=True)
        user_theme = herdr_home / "themes/dither-dark.json"
        user_theme.write_text('{"name":"dither-dark","custom":true}\n')
        with self.assertRaises(steer_setup.SetupError) as ctx1:
            self.init(env=env, herdr_mods=True)
        self.assertIn("themes/dither-dark.json", str(ctx1.exception))
        self.assertEqual(user_theme.read_text(), '{"name":"dither-dark","custom":true}\n')
        self.assertFalse((herdr_home / "mods").exists())
        self.assertFalse((herdr_home / "layouts").exists())
        self.assertFalse((herdr_home / "themes/paper-light.json").exists())
        self.assertFalse((herdr_home / "data/steer/herdr-mods-manifest.json").exists())
        user_theme.unlink()

        # 2. Unowned differing layout file fails closed before writing ANY mod, theme, layout, or manifest.
        (herdr_home / "layouts").mkdir(parents=True)
        user_layout = herdr_home / "layouts/steer.json"
        user_layout.write_text('{"layout":"custom-user"}\n')
        with self.assertRaises(steer_setup.SetupError) as ctx2:
            self.init(env=env, herdr_mods=True)
        self.assertIn("layouts/steer.json", str(ctx2.exception))
        self.assertEqual(user_layout.read_text(), '{"layout":"custom-user"}\n')
        self.assertFalse((herdr_home / "mods").exists())
        self.assertFalse((herdr_home / "themes/dither-dark.json").exists())
        self.assertFalse((herdr_home / "layouts/steer.svg").exists())
        self.assertFalse((herdr_home / "data/steer/herdr-mods-manifest.json").exists())

    def test_init_herdr_mods_never_claims_or_prunes_preexisting_identical_unowned_file(self) -> None:
        env = self.make_env(tools=("hc", "steer", "herdr-app"))
        herdr_home = self.home / ".config/herdr-app"
        (self.repo / "herdr/steer/mods/steer/shared-helper.js").write_text("export const v = 1;\n")
        (herdr_home / "mods/steer").mkdir(parents=True)
        (herdr_home / "themes").mkdir(parents=True)
        (herdr_home / "layouts").mkdir(parents=True)
        preexisting_mod = herdr_home / "mods/steer/shared-helper.js"
        preexisting_mod.write_text("export const v = 1;\n")
        preexisting_theme = herdr_home / "themes/dither-dark.json"
        preexisting_theme.write_text('{"name":"dither-dark"}\n')
        preexisting_layout = herdr_home / "layouts/steer.json"
        preexisting_layout.write_text('{"layout":"steer"}\n')

        res1 = self.init(env=env, herdr_mods=True)
        self.assertTrue(res1["ok"])
        manifest = json.loads((herdr_home / "data/steer/herdr-mods-manifest.json").read_text())
        self.assertIn("mods/steer/main.js", manifest["files"])
        self.assertIn("themes/paper-light.json", manifest["files"])
        self.assertIn("layouts/steer.svg", manifest["files"])
        self.assertNotIn("mods/steer/shared-helper.js", manifest["files"])
        self.assertNotIn("themes/dither-dark.json", manifest["files"])
        self.assertNotIn("layouts/steer.json", manifest["files"])

        # Upstream later removes shared-helper.js & dither-dark.json -> neither is pruned (unowned!).
        (self.repo / "herdr/steer/mods/steer/shared-helper.js").unlink()
        (self.repo / "herdr/steer/themes/dither-dark.json").unlink()
        res2 = self.init(env=env, herdr_mods=True)
        self.assertTrue(res2["ok"])
        self.assertEqual(preexisting_mod.read_text(), "export const v = 1;\n")
        self.assertEqual(preexisting_theme.read_text(), '{"name":"dither-dark"}\n')
        self.assertEqual(preexisting_layout.read_text(), '{"layout":"steer"}\n')

    def test_init_herdr_mods_refuses_symlinks_and_surfaces_check_failure(self) -> None:
        cfg_dir = self.home / ".config"
        cfg_dir.mkdir(parents=True)
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (cfg_dir / "herdr-app").symlink_to(outside)
        with self.assertRaises(steer_setup.SetupError):
            self.init(env=self.make_env(tools=("hc", "steer", "herdr-app")), herdr_mods=True)

        # Replace symlink with real dir, verify non-zero `herdr-app check` raises SetupError.
        (cfg_dir / "herdr-app").unlink()
        env_fail = self.make_env(
            tools=("hc", "steer", "herdr-app"),
            run=lambda argv, **_k: _proc(1 if argv[:2] == ["herdr-app", "check"] else 0),
        )
        with self.assertRaises(steer_setup.SetupError):
            self.init(env=env_fail, herdr_mods=True)

    def test_init_herdr_mods_cli_json_output(self) -> None:
        env = self.make_env(tools=("hc", "steer"))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(steer_setup, "env_from_args", return_value=env):
            with redirect_stdout(out), redirect_stderr(err):
                rc = steer_cli.main(["init", "--herdr-mods", "--json"], override_user=steer_cli.OPERATOR_USERNAME)
        self.assertEqual(rc, 0, err.getvalue())
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        ids = {s["id"] for s in payload["steps"]}
        self.assertTrue({"herdr.steer", "herdr.steer-tabs", "herdr.themes", "herdr.layouts"} <= ids)

    def test_doctor_herdr_mod_drift_matching_drifted_and_absent(self) -> None:
        self.init(env=self.make_env(tools=("hc", "steer")))

        # 1. Without herdr-app on PATH, mod drift check is skipped cleanly.
        checks_no_app = steer_setup.phase_herdr(self.make_env(tools=("hc", "steer")))
        self.assertNotIn("herdr-app.mods", [c["id"] for c in checks_no_app])

        # 2. With herdr-app installed but no mods installed -> warn with `steer init --herdr-mods`.
        env_app = self.make_env(tools=("hc", "steer", "herdr-app"))
        checks_uninstalled = steer_setup.phase_herdr(env_app)
        mod_chk = _by_id(checks_uninstalled, "herdr-app.mods")
        self.assertEqual(mod_chk["status"], "warn")
        self.assertEqual(mod_chk["fix"], "steer init --herdr-mods")

        # 3. Install mods -> matching content hash emits PASS.
        self.init(env=env_app, herdr_mods=True)
        checks_match = steer_setup.phase_herdr(env_app)
        mod_chk = _by_id(checks_match, "herdr-app.mods")
        self.assertEqual(mod_chk["status"], "pass", mod_chk)
        self.assertEqual(_by_id(checks_match, "herdr-app.steer")["status"], "pass")
        self.assertEqual(_by_id(checks_match, "herdr-app.steer-tabs")["status"], "pass")

        # 4. Edit installed mod file -> emits WARN `herdr-app.mods stale` with exact fix.
        (self.home / ".config/herdr-app/mods/steer/main.js").write_text("export default { drifted: true };\n")
        checks_drifted = steer_setup.phase_herdr(env_app)
        mod_chk = _by_id(checks_drifted, "herdr-app.mods")
        self.assertEqual(mod_chk["status"], "warn", mod_chk)
        self.assertIn("herdr-app.mods stale", mod_chk["detail"])
        self.assertEqual(mod_chk["fix"], "steer init --herdr-mods")

        # 5. Missing source repo mods dir -> skips drift check cleanly while still running herdr-app check.
        shutil.rmtree(self.repo / "herdr/steer/mods")
        checks_no_src = steer_setup.phase_herdr(env_app)
        self.assertNotIn("herdr-app.mods", [c["id"] for c in checks_no_src])
        self.assertEqual(_by_id(checks_no_src, "herdr-app.steer")["status"], "pass")


if __name__ == "__main__":
    unittest.main()
