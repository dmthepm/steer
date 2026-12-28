"""Wave 1 failure, freshness, custody and living-alert lifecycle contracts."""
import argparse
from contextlib import closing
import datetime as dt
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import boxes_state
import desk_d
import host_updates
import preset_runner
import sqlite_backup
import steer_cli
import steer_config
import steer_guards
import steer_presets
import steer_quota
import steer_setup
import system_status
import system_tiles

NOW = 1800000000
STAMP = dt.datetime.fromtimestamp(NOW, dt.timezone.utc).isoformat()
CONFIG = {"local_owner": steer_cli.LOCAL_OWNER, "runtime": {"single_user": True},
          "workspaces": [{"id": steer_cli.LOCAL_OWNER, "label": "Ops", "letter": "O", "orchestrator": "system-agent"}]}


def clean_row(**changes):
    return {"name": "local-host", "is_local": True, "status": "online", "probed_at": STAMP,
            "upgradable_count": 3, "security_upgradable_count": 0,
            "reboot_required": False, "failed_units": 0, **changes}


def state(row=None, **changes):
    return {"schema_version": 1, "probed_at": STAMP, "scope": "local_patches",
            "boxes": [row or clean_row()], **changes}


class PrivateFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "desk.db"
        # These tests set their own clock; how long ago the test machine started must not change them.
        patch = mock.patch.object(steer_guards, "_just_restarted", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)

    def daemon(self):
        daemon = desk_d.DeskDaemon(self.db)
        self.addCleanup(daemon.close)
        return daemon


class HostUpdatesTests(PrivateFixture):
    def collect(self, outputs):
        with mock.patch.object(host_updates.platform, "system", return_value="Linux"), \
             mock.patch.object(host_updates.platform, "freedesktop_os_release", return_value={"ID": "debian"}), \
             mock.patch.object(host_updates.Path, "is_file", return_value=True), \
             mock.patch.object(host_updates, "command", side_effect=outputs):
            return host_updates.collect(now=NOW)

    def test_unsupported_os_and_distro_are_explicit_unknown(self):
        for system, distro in (("Darwin", ""), ("Linux", "fedora"), ("Windows", "")):
            with self.subTest(system=system, distro=distro), \
                 mock.patch.object(host_updates.platform, "system", return_value=system), \
                 mock.patch.object(host_updates.platform, "freedesktop_os_release", return_value={"ID": distro}), \
                 mock.patch.object(host_updates, "command") as command:
                row = host_updates.collect(now=NOW)
                for key in ("upgradable_count", "security_upgradable_count", "reboot_required", "failed_units"):
                    self.assertIsNone(row[key])
                command.assert_not_called()

    def test_apt_check_and_failed_unit_counts(self):
        row = self.collect(["8;2\n", "broken.service loaded failed failed Example\n"])
        self.assertEqual((row["upgradable_count"], row["security_upgradable_count"], row["failed_units"]), (8, 2, 1))

    def test_simulation_fallback_keeps_security_unknown_and_not_quiet(self):
        row = self.collect([None, "Inst a [1] (2 Debian-Security:stable-security [amd64])\n2 upgraded, 0 newly installed, 0 to remove and 3 not upgraded.\n", ""])
        self.assertEqual((row["upgradable_count"], row["security_upgradable_count"], row["failed_units"]), (5, None, 0))
        ev = host_updates.local_evidence(state(row=row), NOW)
        self.assertFalse(ev["complete"])
        self.assertFalse(ev["clean"])
        row = self.collect(["invalid", None, None])
        self.assertIsNone(row["upgradable_count"])
        self.assertIsNone(row["security_upgradable_count"])
        self.assertIsNone(row["failed_units"])
        incomplete = clean_row(upgradable_count=None, security_upgradable_count=0, failed_units=0, reboot_required=False)
        self.assertFalse(host_updates.local_evidence(state(row=incomplete), NOW)["clean"])

    def test_bounded_readonly_command_with_clean_environment(self):
        with mock.patch.object(host_updates.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "0;0")) as run:
            self.assertEqual(host_updates.command(["/usr/lib/update-notifier/apt-check"]), "0;0")
            self.assertEqual(run.call_args.kwargs["timeout"], 15)
            self.assertEqual(run.call_args.kwargs["env"], host_updates.ENV)
            self.assertNotIn("HOME", run.call_args.kwargs["env"])
        for error in (OSError(), subprocess.TimeoutExpired("apt", 15)):
            with mock.patch.object(host_updates.subprocess, "run", side_effect=error):
                self.assertIsNone(host_updates.command(["/usr/bin/apt-get", "-s", "upgrade"]))

    def test_reboot_required_and_permission_error(self):
        # Isolate stat so only the reboot flag observation changes.
        real_stat = host_updates.os.stat
        for error, expected in ((None, True), (FileNotFoundError(), False), (PermissionError(), None)):
            def flag_stat(path, *args, **kwargs):
                if str(path) == "/var/run/reboot-required":
                    if error:
                        raise error
                    return mock.Mock()
                return real_stat(path, *args, **kwargs)
            with mock.patch.object(host_updates.os, "stat", side_effect=flag_stat):
                self.assertIs(self.collect(["0;0", ""])["reboot_required"], expected)

    def test_safe_atomic_merge_keeps_peer_age_and_discovery(self):
        peer = {"name": "peer", "status": "online", "upgradable_count": 10}
        previous = state(boxes=[clean_row(), peer], scope="local_patches_and_peer_reachability",
                         discovery_status="ok", discovery={"status": "ok", "ok": True})
        path = self.root / "boxes.json"
        path.write_text(json.dumps(previous))
        path.chmod(0o600)
        before = path.stat().st_ino
        boxes_state.write_local_box(self.root, clean_row(probed_at=dt.datetime.fromtimestamp(NOW + 3600, dt.timezone.utc).isoformat()))
        result = boxes_state.load_boxes_state(self.root)
        self.assertEqual(result["scope"], "local_patches")
        self.assertEqual(result["discovery_status"], "ok")
        self.assertEqual(result["discovery"], {"status": "ok", "ok": True})
        self.assertEqual(result["boxes"][1]["upgradable_count"], 10)
        self.assertEqual(result["boxes"][1]["probed_at"], STAMP)
        self.assertNotEqual(path.stat().st_ino, before)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertFalse(any(p.name.startswith(".boxes-") for p in self.root.iterdir()))

    def test_writer_rejects_symlinks_unsafe_parent_and_invalid_existing(self):
        target = self.root / "target"
        target.write_text("keep")
        path = self.root / "boxes.json"
        path.symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            boxes_state.write_local_box(self.root, clean_row())
        self.assertEqual(target.read_text(), "keep")
        path.unlink()
        path.write_text("corrupt")
        with self.assertRaises(ValueError):
            boxes_state.write_local_box(self.root, clean_row())
        self.assertEqual(path.read_text(), "corrupt")
        self.root.chmod(0o777)
        with self.assertRaises(ValueError):
            boxes_state.write_local_box(self.root, clean_row())
        self.root.chmod(0o700)
        link = self.root / "link"
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises((OSError, ValueError)):
            boxes_state.write_local_box(link, clean_row())

    def test_failed_replace_preserves_previous_file(self):
        path = self.root / "boxes.json"
        path.write_text(json.dumps(state()))
        path.chmod(0o600)
        before = path.read_bytes()
        with mock.patch.object(boxes_state.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            boxes_state.write_local_box(self.root, clean_row(upgradable_count=8))
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(any(p.name.startswith(".boxes-") for p in self.root.iterdir()))

    def test_preflight_requires_every_clean_field_and_fresh_local_stamp(self):
        with mock.patch.object(boxes_state, "load_boxes_state", return_value=state()):
            self.assertEqual(host_updates.preflight(self.root, NOW), 10)
        for row in (clean_row(security_upgradable_count=1), clean_row(reboot_required=True),
                    clean_row(failed_units=1), clean_row(failed_units=None), clean_row(reboot_required=None),
                    clean_row(probed_at="invalid"), clean_row(is_local=False)):
            with self.subTest(row=row), mock.patch.object(boxes_state, "load_boxes_state", return_value=state(row)):
                self.assertEqual(host_updates.preflight(self.root, NOW), 0)
        for when in (NOW + 1801, NOW - 301):
            self.assertFalse(host_updates.local_evidence(state(), when)["clean"])

    def test_scope_reaches_existing_updates_detail(self):
        parsed = boxes_state.parse_boxes_state(state(discovery_status="failed"))
        self.assertEqual(parsed["scope"], "local_patches")
        tiles = system_tiles.box_tiles({"boxes": parsed}, NOW)
        self.assertIn("Local patch evidence only; remote updates unknown", tiles[0]["more"])
        self.assertIn("Peer discovery: failed", tiles[0]["more"])
        unknown = system_tiles.box_tiles({"boxes": state(clean_row(upgradable_count=None, security_upgradable_count=None, failed_units=None, reboot_required=None))}, NOW)
        self.assertEqual(unknown[0]["value"], "Unknown")

    def test_cli_write_is_opt_in(self):
        args = steer_cli.build_parser().parse_args(["host-updates", "--json"])
        with mock.patch.object(host_updates, "collect", return_value=clean_row()), mock.patch.object(boxes_state, "write_local_box") as write:
            self.assertFalse(host_updates.run(args)["written"])
            write.assert_not_called()
            args.write = True
            host_updates.run(args)
            write.assert_called_once()


class AuthenticationTests(PrivateFixture):
    def test_signed_out_unknown_recovery_living_alert_keeps_identity(self):
        daemon = self.daemon()
        args = argparse.Namespace(claude_statusline_stdin=True, write=True)
        config = {**CONFIG, "runtime": {"quota_dir": str(self.root)}}
        path = self.root / "claude.v1.json"
        reading = {"rate_limits": {"seven_day": {"used_percentage": 30, "resets_at": NOW}}}
        with mock.patch.object(steer_cli, "push_new_local_card", return_value={}) as push:
            steer_quota.run(args, config, io.BytesIO(json.dumps(reading).encode()), db_path=self.db)
            steer_quota.run(args, config, io.BytesIO(b'{"rate_limits_available":false}'), db_path=self.db)
            cached = json.loads(path.read_text())
            self.assertEqual(cached["auth_state"], "signed_out")
            self.assertTrue(cached["stale"])
            self.assertEqual(cached["accounts"]["claude-primary"]["used_pct"], 30)
            row = daemon.conn.execute("SELECT code, alert_meta_json FROM items WHERE alert_key='auth:claude'").fetchone()
            code = row[0]
            self.assertEqual(json.loads(row[1])["severity"], "watch")
            steer_quota.run(args, config, io.BytesIO(b'{"rate_limits_available":false}'), db_path=self.db)
            self.assertEqual(push.call_count, 1)
            steer_quota.run(args, config, io.BytesIO(b'{}'), db_path=self.db)
            self.assertEqual(json.loads(path.read_text())["auth_state"], "unknown")
            self.assertEqual(json.loads(daemon.conn.execute("SELECT alert_meta_json FROM items WHERE code=?", (code,)).fetchone()[0])["severity"], "watch")
            steer_quota.run(args, config, io.BytesIO(json.dumps(reading).encode()), db_path=self.db)
            row = daemon.conn.execute("SELECT code, alert_meta_json FROM items WHERE alert_key='auth:claude'").fetchone()
            self.assertEqual(row[0], code)
            self.assertEqual(json.loads(row[1])["severity"], "resolved")
            self.assertFalse(json.loads(path.read_text())["stale"])

    def test_inspection_never_writes_or_alerts(self):
        args = argparse.Namespace(claude_statusline_stdin=True, write=False)
        with mock.patch.object(steer_guards, "living_alert") as alert, mock.patch.object(steer_quota, "write_cache") as write:
            result = steer_quota.run(args, CONFIG, io.BytesIO(b'{"rate_limits_available":false}'))
            self.assertEqual(result["auth_state"], "signed_out")
            self.assertFalse(result["available"])
            alert.assert_not_called()
            write.assert_not_called()

    def test_codex_auth_rpc_error_is_distinct_from_unavailable(self):
        binary = self.root / "codex"
        for error, expected in (({"code": 401, "message": "unauthenticated"}, "signed_out"),
                                ({"code": -32603, "message": "service unavailable"}, None)):
            binary.write_text('#!/usr/bin/python3\nimport sys,json\nrequest=json.loads(sys.stdin.readline())\nprint(json.dumps({"id":request["id"],"result":{}}),flush=True)\nsys.stdin.readline()\nrequest=json.loads(sys.stdin.readline())\nprint(json.dumps({"id":request["id"],"error":' + repr(error) + '}),flush=True)\nsys.stdin.read()\n')
            binary.chmod(0o700)
            result = steer_quota.collect_codex(binary=str(binary))
            self.assertEqual(result.get("auth_state") if result else None, expected)

    def test_provider_stale_flag_survives_pool_projection(self):
        for provider, reading in (("claude", {"accounts": {"claude-primary": {"used_pct": 20, "taken_at": STAMP}}}),
                                  ("codex", {"used_pct": 20, "taken_at": STAMP})):
            (self.root / f"{provider}.v1.json").write_text(json.dumps({**reading, "auth_state": "signed_out", "stale": True}))
        with mock.patch.object(system_status, "_freshness", return_value=(1, False)):
            pools = system_status.collect_pools(self.root, allow_bg_refresh=False, probe_jev=False)
        for pool in pools:
            if pool["id"] in ("claude-primary", "codex"):
                self.assertTrue(pool["stale"])
                self.assertEqual(pool["auth_state"], "signed_out")
                self.assertIn("signed out", pool["note"])


class AgentGuardTests(PrivateFixture):
    def sample(self, states, now):
        with mock.patch.object(steer_guards, "agent_states", return_value=states):
            return steer_guards.check_agent_blocked(CONFIG, db_path=self.db, now=now)

    def test_threshold_one_alert_and_clear_in_place(self):
        daemon = self.daemon()
        with mock.patch.object(steer_cli, "push_new_local_card", return_value={}) as push:
            for offset in range(0, 300, 60):
                self.sample({"worker": "blocked"}, NOW + offset)
            self.assertEqual(daemon.conn.execute("SELECT COUNT(*) FROM items WHERE alert_key='agent:worker:blocked'").fetchone()[0], 0)
            self.sample({"worker": "error"}, NOW + 300)
            self.sample({"worker": "blocked"}, NOW + 360)
            code = daemon.conn.execute("SELECT code FROM items WHERE alert_key='agent:worker:blocked'").fetchone()[0]
            self.assertEqual(push.call_count, 1)
            self.sample({"worker": "unknown"}, NOW + 420)
            self.sample({}, NOW + 480)
            self.sample({"worker": "idle"}, NOW + 540)
            row = daemon.conn.execute("SELECT code, alert_meta_json FROM items WHERE alert_key='agent:worker:blocked'").fetchone()
            self.assertEqual(row[0], code)
            self.assertEqual(json.loads(row[1])["severity"], "resolved")

    def test_gaps_and_unknown_observations_cannot_prove_sustained_block(self):
        self.daemon()
        with mock.patch.object(steer_guards, "living_alert") as alert:
            self.sample({"worker": "blocked"}, NOW)
            self.sample(None, NOW + 100)
            self.sample({"worker": "blocked"}, NOW + 600)
            alert.assert_not_called()
            self.sample({"worker": "idle"}, NOW + 660)
            self.sample({"worker": "blocked"}, NOW + 720)
            alert.assert_not_called()

    def test_validated_hc_path_clean_env_and_unknown_failure(self):
        run = mock.Mock()
        with mock.patch.object(steer_quota, "discover_agy", return_value="") as discover:
            self.assertIsNone(steer_guards.agent_states(CONFIG, runner=run))
            run.assert_not_called()
            discover.assert_called_once_with("", tool="hc")
        term = {"name": "worker", "state": "live", "status": {"state": "blocked"}}
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps({"terminals": [term]}), "")
        with mock.patch.object(steer_quota, "discover_agy", return_value="/usr/bin/hc"), \
             mock.patch.dict(os.environ, {"HC_SOCKET": "discard"}):
            self.assertEqual(steer_guards.agent_states(CONFIG, runner=run), {"worker": "blocked"})
            self.assertEqual(run.call_args.args[0], ["/usr/bin/hc", "ls", "--json"])
            self.assertNotIn("HC_SOCKET", run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
        self.assertIsNone(steer_guards.parse_agent_states([term, term]))
        self.assertEqual(steer_guards.parse_agent_states([{**term, "name": "unsafe/name"}]), {})

    def test_guard_opt_in_dry_run_and_threshold_validation(self):
        daemon = self.daemon()
        for pid in steer_presets.PRESET_IDS:
            if not steer_presets.SPECS_BY_ID[pid].get("read_only"):
                daemon.set_routine_preset(pid, {"enabled": False})
        with mock.patch.object(steer_guards, "check_agent_blocked", return_value="checked") as check, \
             mock.patch.object(steer_guards, "check_roles_down", return_value="checked") as down:
            preset_runner.tick(self.db, CONFIG, now=NOW, only="agent-blocked")
            check.assert_not_called()
            daemon.set_routine_preset("agent-blocked", {"enabled": True})
            preset_runner.tick(self.db, CONFIG, now=NOW, only="agent-blocked", dry_run=True)
            check.assert_not_called()
            preset_runner.tick(self.db, CONFIG, now=NOW, only="agent-blocked")
            check.assert_called_once()
            down.assert_called_once()
        for bad in (True, "300", -1, float("nan")):
            self.assertEqual(steer_guards.blocked_threshold({"runtime": {"agent_blocked_seconds": bad}}), 300)


@unittest.skipUnless(Path("/proc/self/exe").exists(), "needs /proc")
class AgentExeReasonTests(unittest.TestCase):
    """HS665 security hold 1: only an executable that passes every other check and sits outside every allowed
    folder is a root mismatch; inside the allowed folder, a wrong name or mode is never one."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.allowed = self.tmp / "allowed"
        (self.allowed / "bin").mkdir(parents=True)
        (self.tmp / "elsewhere/bin").mkdir(parents=True)
        self.python = Path(os.path.realpath(sys.executable))

    def reason(self, exe, mode=0o755, *, roots=None, trusted=""):
        exe.write_bytes(self.python.read_bytes())
        exe.chmod(mode)
        proc = subprocess.Popen([str(exe), "-c", "import time; time.sleep(30)"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        for _ in range(100):  # until the kernel shows the new image
            if os.path.realpath(f"/proc/{proc.pid}/exe") == str(exe):
                break
            time.sleep(0.01)
        return desk_d._check_local_agent_exe(proc.pid, "codex", {"codex": roots or (self.allowed,)},
                                             trusted_root_prefix=trusted)

    def test_each_refusal_names_its_own_check(self):
        good, why = self.reason(self.allowed / "bin/codex")
        self.assertEqual((good[0], why), (str(self.allowed / "bin/codex"), ""))
        self.assertEqual(self.reason(self.tmp / "elsewhere/bin/codex"), (None, desk_d.EXE_OUTSIDE_ROOTS))
        self.assertEqual(self.reason(self.allowed / "bin/codex-helper"), (None, "executable name is not codex"))
        self.assertEqual(self.reason(self.allowed / "bin/codex2", 0o757)[1], "executable is world-writable")
        # HS665 round 2: the add-folder hint only when trusting that folder would then let the binary through.
        # A 0775 binary of ours under the configured trusted prefix would still fail there, so name that instead.
        def outside(name, mode=0o755, **kwargs):
            (self.tmp / name / "bin").mkdir(parents=True)
            return self.reason(self.tmp / name / "bin/codex", mode, **kwargs)

        trusted_why = "executable under the trusted root must be root's and not group- or world-writable"
        self.assertEqual(outside("shared", 0o775, trusted=str(self.tmp / "shared")), (None, trusted_why))
        self.assertEqual(outside("shared2", 0o775, trusted=str(self.tmp / "shared2"),
                                 roots=(self.allowed, self.tmp / "shared2/bin")), (None, trusted_why))
        # A missing allowed folder is a conclusive miss; an unreadable one is not, so no hint.
        self.assertEqual(outside("ext", roots=(self.tmp / "gone",))[1], desk_d.EXE_OUTSIDE_ROOTS)
        if os.geteuid() != 0:
            locked = self.tmp / "locked"
            (locked / "root").mkdir(parents=True)
            locked.chmod(0)
            self.addCleanup(locked.chmod, 0o755)
            why = outside("ext2", roots=(locked / "root",))[1]
            self.assertNotEqual(why, desk_d.EXE_OUTSIDE_ROOTS)
            self.assertIn("could not be read", why)
        with mock.patch("os.getuid", return_value=os.getuid() + 1):
            if os.getuid() != 0:
                self.assertEqual(self.reason(self.allowed / "bin/codex3")[1], "executable is owned by another user")


class RecoveryGuardTests(PrivateFixture):
    def setUp(self):
        super().setUp()
        self.desk = self.daemon()
        self.config = {**CONFIG, "runtime": {"rescuers": ["backup-agent", "recovery-agent"],
                                              "quota_dir": str(self.root)}}
        self.agents = {
            "worker": {"state": "blocked", "app": "codex", "address": "t1"},
            "backup-agent": {"state": "idle", "app": "codex", "address": "t2"},
            "recovery-agent": {"state": "idle", "app": "claude", "address": "t3"},
        }
        self.availability = {}
        self.transport = mock.Mock()
        self.transport._lookup_local_term.side_effect = self.lookup
        self.transport._verify_local_term.side_effect = self.verify
        self.transport._deliver_local_hc.return_value = ("delivered", "")
        for name, value in (("agent_states", self.agents), ("recovery_transport", self.transport),
                            ("provider_availability", self.availability)):
            patch = mock.patch.object(steer_guards, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        self.push = mock.Mock(return_value={})
        patch = mock.patch.object(steer_cli, "push_new_local_card", self.push)
        patch.start()
        self.addCleanup(patch.stop)

    def lookup(self, address, _env, *, timeout):
        return next(({"name": name, **agent} for name, agent in self.agents.items()
                     if agent["address"] == address), None), ("ok", "")

    def verify(self, name, term, **_kwargs):
        if term["name"] != name or term.get("wrong_uid"):
            return None, ("error", "uid mismatch")
        return (term["address"], None, None, None, None, term.get("app_drift", term["app"]), term["state"]), ("ok", "")

    def tick(self, offset):
        steer_guards.check_agent_blocked(self.config, db_path=self.db, now=NOW + offset)

    def stuck(self, offset=0):
        for step in range(offset, offset + 301, 60):
            self.tick(step)

    def alert(self, name="worker"):
        return self.desk.conn.execute("SELECT code, body, alert_meta_json FROM items WHERE alert_key=?",
                                      (f"agent:{name}:blocked",)).fetchone()

    def test_preferred_provider_one_try_quiet_receipt_and_flap(self):
        self.stuck()
        send = self.transport._deliver_local_hc
        self.assertEqual(send.call_args.args[0], "recovery-agent")
        self.assertIn("worker has been blocked for 300 seconds", send.call_args.args[1])
        self.assertIn("steer alert --key agent:worker:blocked", send.call_args.args[1])
        self.assertIn(str(self.db), send.call_args.args[1])
        self.tick(360)
        send.assert_called_once()
        self.assertIsNone(self.alert())
        self.agents["worker"]["state"] = "idle"
        self.tick(420)
        receipt = steer_guards._meta_read(self.desk.conn, "agent_blocked")["rescue_receipts"][0]
        self.assertEqual((receipt["agent"], receipt["rescuer"], receipt["outcome"]),
                         ("worker", "recovery-agent", "recovered"))
        self.assertIsNone(self.alert())
        self.push.assert_not_called()

        self.agents["worker"]["state"] = "blocked"
        self.stuck(480)
        send.assert_called_once()
        self.assertIn("within the past hour", self.alert()["body"])
        self.push.assert_called_once()

    def test_uncertain_send_expires_even_if_worker_disappears(self):
        send = self.transport._deliver_local_hc
        send.return_value = ("uncertain", "")
        self.stuck()
        del self.agents["worker"]
        self.tick(899)
        self.assertIsNone(self.alert())
        self.tick(900)
        code = self.alert()["code"]
        self.assertIn("within ten minutes", self.alert()["body"])
        self.tick(960)
        self.assertEqual(self.alert()["code"], code)
        self.push.assert_called_once()
        send.assert_called_once()

    def test_finding_is_preserved_on_existing_card(self):
        self.stuck()
        steer_guards.living_alert(self.config, self.db, "agent:worker:blocked", "Agent needs attention",
                                  False, "Recovery agent found a login dialog.")
        self.tick(900)
        self.assertEqual(self.alert()["body"], "Recovery agent found a login dialog.")
        self.push.assert_called_once()
        self.agents["worker"]["state"] = "done"
        self.tick(960)
        self.assertEqual(json.loads(self.alert()["alert_meta_json"])["severity"], "resolved")
        self.push.assert_called_once()

    def test_same_uid_required_for_both_panes(self):
        self.agents["recovery-agent"]["wrong_uid"] = True
        self.stuck()
        self.assertEqual(self.transport._deliver_local_hc.call_args.args[0], "backup-agent")
        self.agents["worker"]["state"] = "done"
        self.tick(360)
        self.agents["off-account"] = {"state": "blocked", "app": "codex", "address": "other/t7"}
        self.stuck(420)
        self.transport._deliver_local_hc.assert_called_once()
        self.assertIn("could not confirm that it runs in this account", self.alert("off-account")["body"])

    def test_no_chain_or_quota_dead_rescuer(self):
        self.availability["codex"] = "out"
        self.agents["recovery-agent"]["state"] = "error"
        self.stuck()
        self.transport._deliver_local_hc.assert_not_called()
        self.assertIn("normally helps the others", self.alert("recovery-agent")["body"])
        self.assertIn("No helper agent is free", self.alert()["body"])

    def test_hourly_budget_skips_to_backup_and_daily_budget_escalates(self):
        earlier = [{"at": NOW - 120 * idx, "agent": f"earlier-{idx}", "rescuer": "recovery-agent"}
                   for idx in range(3)]
        steer_guards._meta_write(self.desk.conn, "agent_blocked", {"rescue_attempts": earlier})
        self.stuck()
        send = self.transport._deliver_local_hc
        self.assertEqual(send.call_args.args[0], "backup-agent")
        self.agents["worker"]["state"] = "idle"
        self.tick(360)
        data = steer_guards._meta_read(self.desk.conn, "agent_blocked")
        data["rescue_attempts"].extend({"at": NOW - 7200, "agent": f"prior-{idx}", "rescuer": "backup-agent"}
                                       for idx in range(8))
        steer_guards._meta_write(self.desk.conn, "agent_blocked", data)
        self.agents["new-worker"] = {"state": "blocked", "app": "codex", "address": "t7"}
        self.stuck(420)
        self.assertIn("used up the help it may ask for today", self.alert("new-worker")["body"])
        send.assert_called_once()

    def test_delivery_failure_escalates_without_asking_backup(self):
        send = self.transport._deliver_local_hc
        send.return_value = ("error", "")
        self.stuck()
        self.assertIn("could not reach it", self.alert()["body"])
        send.assert_called_once()
        self.push.assert_called_once()

    def test_doctor_checks_live_health_without_dispatch(self):
        self.assertEqual(steer_guards.rescuer_report(CONFIG), (0, 0, {}))
        self.agents["recovery-agent"]["wrong_uid"] = True
        self.assertEqual(steer_guards.rescuer_report(self.config), (2, 1, {"recovery-agent": ("verify", "uid mismatch")}))
        self.transport._deliver_local_hc.assert_not_called()

    def test_doctor_report_keeps_the_reason_each_rescuer_failed(self):
        self.availability["codex"] = "out"
        self.agents["recovery-agent"]["app_drift"] = "codex"
        _, healthy, problems = steer_guards.rescuer_report(self.config)
        self.assertEqual((healthy, problems), (0, {
            "backup-agent": ("quota", "codex is signed out or out of quota"),
            "recovery-agent": ("verify", "hc now reports app=codex, listed as claude")}))
        self.availability.clear()
        del self.agents["recovery-agent"]
        self.agents["backup-agent"]["state"] = "blocked"
        self.assertEqual(steer_guards.rescuer_report(self.config)[2], {
            "backup-agent": ("state", "agent state=blocked"),
            "recovery-agent": ("missing", "no hc terminal with this name")})
        self.transport._lookup_local_term.side_effect = lambda *_a, **_k: (None, ("error", "terminal not found"))
        self.agents["backup-agent"]["state"] = "idle"
        self.assertEqual(steer_guards.rescuer_report(self.config)[2]["backup-agent"], ("verify", "terminal not found"))
        self.transport._lookup_local_term.side_effect = self.lookup
        prefix = "foreground pid 41 executable failed verification for codex: "
        for why, kind in ((desk_d.EXE_OUTSIDE_ROOTS, "root"), ("executable name is not codex", "verify"),
                          ("executable is owned by another user", "verify"), ("executable is world-writable", "verify"),
                          ("executable unreadable", "verify")):
            with self.subTest(why=why):
                self.transport._verify_local_term.side_effect = lambda *_a, why=why, **_k: (None, ("error", prefix + why))
                self.assertEqual(steer_guards.rescuer_report(self.config)[2]["backup-agent"], (kind, prefix + why))
        with mock.patch.object(steer_guards, "agent_states", return_value=None):
            self.assertEqual(steer_guards.rescuer_report(self.config)[:2], (2, 0))
        self.transport._deliver_local_hc.assert_not_called()

    def test_rescuer_config_is_an_ordered_list_of_names(self):
        source = json.loads(Path("steer.config.example.json").read_text())
        for names in ("recovery-agent", {"*": ["recovery-agent"]}, ["Recovery-Agent"], ["remote/t2"],
                      ["t2"], ["t2b1"], ["recovery-agent", "recovery-agent"], [5], [""]):
            source["runtime"]["rescuers"] = names
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, "runtime.rescuers"):
                steer_config.validate_config(source)
        source["runtime"]["rescuers"] = ["recovery-agent", "backup-agent"]
        self.assertEqual(steer_config.validate_config(source)["runtime"]["rescuers"],
                         ["recovery-agent", "backup-agent"])


class QuotaGuardTests(PrivateFixture):
    def test_quota_display_boundaries(self):
        for fraction, used, left in ((0.00033, "99.9%", "<1% left"), (0, "100%", "exhausted"),
                                     (0.995, "0.5%", "99% left"), (0.01, "99%", "1% left"),
                                     (0.29, "71%", "29% left"), (1e-200, "99.9%", "<1% left")):
            with self.subTest(fraction=fraction):
                display = system_tiles.quota_display(fraction)
                self.assertEqual((display["used"], display["left"]), (used, left))
        self.assertTrue(system_tiles.quota_display(0.25, limit_reached=True)["exhausted"])
        self.assertEqual(system_tiles.quota_display(0.25, limit_reached=True)["used"], "75%")
        self.assertEqual(steer_guards.quota_state({"remaining_fraction": .05, "limit_reached": False}), "low")

    def test_agy_placeholder_requires_configuration_or_installation(self):
        binary = self.root / "agy"
        with mock.patch.object(system_status, "PINNED_AGY_BIN", binary), \
             mock.patch.dict(system_status._RT_CFG, agy_bin=""):
            def agy_pools():
                pools = system_status.collect_pools(self.root, allow_bg_refresh=False, probe_jev=False)
                return [p for p in pools if p["id"].startswith("antigravity")]

            self.assertEqual(agy_pools(), [])
            with mock.patch.dict(system_status._RT_CFG, agy_bin=str(binary)):
                self.assertTrue(agy_pools()[0]["stale"])
            binary.touch(mode=0o700)
            self.assertTrue(agy_pools()[0]["stale"])

    def test_agy_probe_preserves_raw_and_sign_out_evidence(self):
        payload = {"command": {"data": {"groups": [{"name": "Gemini", "buckets": [
            {"window": "weekly", "remaining_fraction": 0.00033126},
            {"window": "5h", "remaining_fraction": 0.25, "limit_reached": True},
        ]}]}}}
        raw = [subprocess.CompletedProcess([], 0, json.dumps(payload), ""),
               subprocess.CompletedProcess([], 1, "", "Not logged in"),
               subprocess.CompletedProcess([], 1, "", "temporary network failure")]
        with mock.patch.object(system_status, "PINNED_AGY_BIN", Path(__file__)), \
             mock.patch.object(system_status.subprocess, "run", side_effect=raw):
            agy = system_status.probe_antigravity_quota(self.root)
            self.assertEqual(agy["groups"]["gemini"]["weekly_remaining_fraction"], 0.00033126)
            self.assertTrue(agy["groups"]["gemini"]["five_hour_limit_reached"])
            pools = system_status.collect_pools(self.root, allow_bg_refresh=False, probe_jev=False)
            pool = next(pool for pool in pools if pool["id"] == "antigravity-gemini")
            tile = system_tiles.pool_tiles([pool], NOW)[0]
            self.assertEqual((tile["value"], tile["subvalue"]), ("99.9%", "<1% left"))
            self.assertTrue(any("exhausted" in entry for entry in tile["more"]))
            self.assertEqual(system_status.probe_antigravity_quota(self.root)["auth_state"], "signed_out")
            self.assertIsNone(system_status.probe_antigravity_quota(self.root))

    def test_claude_and_codex_readers_keep_both_window_fractions(self):
        claude = steer_quota.parse_claude(json.dumps({"rate_limits": {
            "seven_day": {"used_percentage": 99.967, "resets_at": NOW},
            "five_hour": {"used_percentage": 100, "resets_at": NOW, "remaining_fraction": 0.00033},
        }}).encode())
        account = claude["accounts"]["claude-primary"]
        self.assertAlmostEqual(account["remaining_fraction"], 0.00033)
        self.assertEqual(account["five_hour_remaining_fraction"], 0.00033)
        codex = steer_quota.parse_codex({"rateLimits": {
            "limitReached": True,
            "primary": {"usedPercent": 99.967, "windowDurationMins": 300, "resetsAt": NOW},
            "secondary": {"usedPercent": 100, "remainingFraction": 0.00033, "windowDurationMins": 10080, "resetsAt": NOW},
        }})
        self.assertAlmostEqual(codex["primary"]["remaining_fraction"], 0.00033)
        self.assertEqual(codex["remaining_fraction"], 0.00033)
        self.assertTrue(codex["limit_reached"])

    def test_quota_transitions_deduplicate_resolve_and_reopen_at_new_window(self):
        daemon = self.daemon()
        end = NOW + 600
        config = {**CONFIG, "runtime": {"quota_dir": str(self.root)}}
        key = "quota:codex:weekly"

        def tick(offset, remaining, *, reset=end, credits=0, hit=False, stale=False):
            stamp = dt.datetime.fromtimestamp(reset, dt.timezone.utc).isoformat()
            steer_quota.write_cache(self.root / "codex.v1.json",
                                   {"taken_at": dt.datetime.now(dt.timezone.utc).isoformat(),  # fresh by the wall clock
                                    "used_pct": (1 - remaining) * 100,
                                    "remaining_fraction": remaining, "limit_reached": hit, "window_end": stamp,
                                    "stale": stale, "reset_credits": {"available_count": credits}})
            steer_guards.check_quota(config, db_path=self.db, now=NOW + offset)
            return daemon.conn.execute("SELECT code, subject, body, context, alert_meta_json FROM items WHERE alert_key=?", (key,)).fetchone()

        with mock.patch.object(system_status, "_maybe_refresh_antigravity_async"), \
             mock.patch.object(steer_cli, "push_new_local_card", return_value={}) as push:
            self.assertIsNone(tick(0, 0.051))
            first = tick(60, 0.05)
            self.assertEqual(json.loads(first["alert_meta_json"])["severity"], "watch")
            self.assertTrue(json.loads(first["alert_meta_json"])["quiet"])
            self.assertIn("Nothing for you to do.", first["body"])
            push.assert_not_called()  # running low needs nothing from the operator
            row = tick(120, 0.00033)
            self.assertIn("<1% left", row["context"])
            self.assertNotRegex(row["subject"] + row["body"], r"\d")
            self.assertEqual(json.loads(row["alert_meta_json"])["severity"], "urgent")
            self.assertEqual(tick(180, 0.04)["body"], row["body"])
            self.assertIn("exhausted", tick(240, 0.02, hit=True)["context"])
            self.assertIn("Reset credits", tick(300, 0, credits=1)["body"])
            self.assertEqual(push.call_count, 1)
            self.assertEqual(json.loads(tick(360, 0.5)["alert_meta_json"])["severity"], "resolved")
            self.assertEqual(json.loads(tick(420, 0)["alert_meta_json"])["severity"], "resolved")
            self.assertEqual(push.call_count, 1)
            reopened = tick(600, 0, reset=end + 600)
            self.assertEqual(reopened["code"], first["code"])
            self.assertEqual(push.call_count, 2)
            self.assertEqual(json.loads(tick(1200, 0, reset=end + 600, stale=True)["alert_meta_json"])["severity"], "resolved")
            self.assertEqual(push.call_count, 2)

    def test_agy_sign_out_and_restore_reuse_one_alert(self):
        daemon = self.daemon()
        config = {**CONFIG, "runtime": {"quota_dir": str(self.root)}}
        with mock.patch.object(system_status, "_maybe_refresh_antigravity_async"), \
             mock.patch.object(steer_cli, "push_new_local_card", return_value={}) as push:
            for offset, state in enumerate(("signed_out", "signed_out", "unknown", "ok")):
                # Auth evidence is judged by the wall clock, so the sample is fresh now, not dated at NOW.
                steer_quota.write_cache(self.root / "antigravity.v1.json", {
                    "auth_state": state, "taken_at": dt.datetime.now(dt.timezone.utc).isoformat()})
                steer_guards.check_quota(config, db_path=self.db, now=NOW + 60 * offset)
            rows = daemon.conn.execute("SELECT alert_meta_json FROM items WHERE alert_key='auth:agy'").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(json.loads(rows[0][0])["severity"], "resolved")
            push.assert_called_once()

    def test_scheduler_checks_quota_while_blocked_guard_disabled(self):
        daemon = self.daemon()
        for pid in steer_presets.PRESET_IDS:
            if not steer_presets.SPECS_BY_ID[pid].get("read_only"):
                daemon.set_routine_preset(pid, {"enabled": False})
        config = {**CONFIG, "runtime": {"quota_dir": str(self.root)}}
        steer_quota.write_cache(self.root / "antigravity.v1.json", {
            "auth_state": "signed_out", "taken_at": dt.datetime.now(dt.timezone.utc).isoformat()})
        with mock.patch.object(system_status, "_maybe_refresh_antigravity_async"), \
             mock.patch.object(steer_guards, "agent_states") as agents, \
             mock.patch.object(steer_cli, "push_new_local_card", return_value={}) as push:
            self.assertTrue(preset_runner.tick(self.db, config, now=NOW)["ok"])
            self.assertTrue(preset_runner.tick(self.db, config, now=NOW)["ok"])
            agents.assert_not_called()
            push.assert_called_once()
        self.assertEqual(daemon.conn.execute("SELECT count(*) FROM items WHERE alert_key='auth:agy'").fetchone()[0], 1)


class BackupTests(PrivateFixture):
    def test_wal_snapshot_integrity_private_atomic_and_source_unchanged(self):
        with closing(sqlite3.connect(self.db)) as source:
            source.execute("PRAGMA journal_mode=WAL")
            source.execute("CREATE TABLE evidence(value TEXT)")
            source.execute("INSERT INTO evidence VALUES('committed')")
            source.commit()
            source.execute("INSERT INTO evidence VALUES('uncommitted')")
            output = self.root / "backup.db"
            sqlite_backup.backup(self.db, output)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            with closing(sqlite3.connect(output)) as target:
                self.assertEqual(target.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(target.execute("SELECT * FROM evidence").fetchall(), [("committed",)])
            source.rollback()
        self.assertFalse(any(p.name.startswith(".backup-") for p in self.root.iterdir()))

    def test_backup_refuses_existing_destination_sidecars_and_symlinks(self):
        with closing(sqlite3.connect(self.db)) as source:
            source.execute("CREATE TABLE example(id INTEGER)")
        output = self.root / "backup.db"
        output.write_text("keep")
        with self.assertRaises(FileExistsError):
            sqlite_backup.backup(self.db, output)
        self.assertEqual(output.read_text(), "keep")
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar_target = self.root / f"with{suffix}.db"
            (self.root / f"with{suffix}.db{suffix}").write_text("stale")
            with self.assertRaises(FileExistsError):
                sqlite_backup.backup(self.db, sidecar_target)
            self.assertFalse(sidecar_target.exists())
        link = self.root / "link.db"
        link.symlink_to(output)
        with self.assertRaises(FileExistsError):
            sqlite_backup.backup(self.db, link)
        with self.assertRaises(ValueError):
            sqlite_backup.backup(self.db, self.db)
        fresh = self.root / "race.db"
        with mock.patch.object(sqlite_backup.os, "link", side_effect=FileExistsError), self.assertRaises(FileExistsError):
            sqlite_backup.backup(self.db, fresh)
        self.assertFalse(any(p.name.startswith(".backup-") for p in self.root.iterdir()))


class DoctorReadinessTests(PrivateFixture):
    def env(self):
        repo = self.root / "release"
        repo.mkdir(exist_ok=True)
        return steer_setup.Env(steer_setup.Paths(home=self.root, state_dir=self.root, repo_dir=repo))

    def checks(self, env, config=CONFIG):
        with mock.patch.object(steer_setup, "check_routes", return_value=[]):
            return {row["id"]: row for row in steer_setup.check_optional_readiness(env, config)}

    def test_copied_version_quota_and_host_freshness(self):
        env = self.env()
        first = self.checks(env)
        self.assertEqual(first["release.version"]["status"], "warn")
        self.assertEqual(first["quota.codex"]["status"], "warn")
        (env.paths.repo_dir / "VERSION").write_text("v1.2.3")
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        (self.root / "quota").mkdir()
        path = self.root / "quota/codex.v1.json"
        path.write_text(json.dumps({"taken_at": now, "auth_state": "ok"}))
        boxes_state.write_local_box(self.root, clean_row(probed_at=now))
        ready = self.checks(env)
        self.assertEqual(ready["release.version"]["status"], "pass")
        self.assertEqual(ready["quota.codex"]["status"], "pass")
        self.assertEqual(ready["host-updates.freshness"]["status"], "pass")
        path.write_text(json.dumps({"taken_at": now, "auth_state": "signed_out", "stale": True}))
        self.assertEqual(self.checks(env)["quota.codex"]["status"], "warn")

    def test_fresh_host_sample_content_warns_apart_from_its_freshness(self):
        env = self.env()
        now = dt.datetime.now(dt.timezone.utc)

        def rows(expect=None, age=0, **changes):
            boxes_state.write_local_box(self.root, clean_row(probed_at=(now - dt.timedelta(seconds=age)).isoformat(), **changes))
            with mock.patch.object(steer_setup, "check_routes", return_value=[]):
                found = steer_setup.check_optional_readiness(env, CONFIG, now=now.timestamp(), expect=expect)
            by_id = {row["id"]: row for row in found}
            return by_id["host-updates.freshness"], by_id.get("host-updates.attention")

        self.assertNotIn("host-updates.attention", self.checks(env), "no sample is not a clean box")
        fresh, attention = rows()
        self.assertEqual((fresh["status"], attention["status"]), ("pass", "pass"))
        for changes, want in (({"reboot_required": True}, "reboot pending"),
                              ({"security_upgradable_count": 1}, "1 security update"),
                              ({"failed_units": 3}, "3 failed units"),
                              ({"reboot_required": True, "security_upgradable_count": 2, "failed_units": 1},
                               "reboot pending; 2 security updates; 1 failed unit")):
            for expect in (None, ["host-updates.freshness"]):
                with self.subTest(changes=changes, expect=expect):
                    dirty, attention = rows(expect, **changes)
                    self.assertEqual((attention["status"], attention["detail"]), ("warn", want))
                    self.assertEqual((dirty["status"], dirty["state"], dirty["detail"]),
                                     ("pass", "verified", fresh["detail"]), "freshness judges age and completeness only")
        # Stale evidence says nothing either way; incomplete evidence reports what it knows and is never clean.
        self.assertIsNone(rows(age=1801)[1])
        self.assertIsNone(rows(age=1801, reboot_required=True)[1])
        self.assertIsNone(rows(security_upgradable_count=None)[1])
        self.assertEqual(rows(security_upgradable_count=None, reboot_required=True)[1]["detail"], "reboot pending")
        with self.assertRaises(argparse.ArgumentTypeError):
            steer_setup.expect_check_id("host-updates.attention")

    def test_interrupted_running_never_replayed_and_last_useful_outcome(self):
        daemon = self.daemon()
        for pid in steer_presets.PRESET_IDS:
            if not steer_presets.SPECS_BY_ID[pid].get("read_only"):
                daemon.set_routine_preset(pid, {"enabled": False})
        daemon.set_routine_preset("patch-check", {"enabled": True})
        row = {"status": "running", "last_run_at": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).isoformat()}
        preset_runner.save_runs(daemon.conn, {"patch-check": row})
        daemon.conn.commit()
        env = self.env()
        before = self.db.read_bytes()
        check = self.checks(env)["preset.patch-check"]
        self.assertIn("interrupted", check["detail"])
        self.assertEqual(check["status"], "warn")
        self.assertEqual(self.db.read_bytes(), before)
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        preset_runner.save_runs(daemon.conn, {"patch-check": {"status": "quiet", "last_result": "quiet", "last_run_at": now, "last_useful_at": now}})
        daemon.conn.commit()
        self.assertEqual(self.checks(env)["preset.patch-check"]["status"], "pass")

    def test_route_probe_is_readonly_and_verified(self):
        env = self.env()
        import hc_transport
        verified = hc_transport.ProbeResult("local", hc_transport.AgentIdentity("local", "w1:p1", "claude", 4242),
                                            "idle", True, True, "ready", "")
        refused = hc_transport.ProbeResult("local", None, None, False, False, "error", "unverified foreground=bash")
        with mock.patch.object(steer_quota, "discover_agy", return_value="/usr/bin/hc"), \
                mock.patch.object(hc_transport.HCTransport, "deliver", side_effect=AssertionError("sent")), \
                mock.patch.object(hc_transport.HCTransport, "probe", return_value=verified) as probe:
            self.assertEqual(steer_setup.check_routes(env, CONFIG)[0]["status"], "pass")
            probe.return_value = refused
            row = steer_setup.check_routes(env, CONFIG)[0]
            self.assertEqual(row["status"], "warn")
            self.assertIn("unverified foreground=bash", row["detail"])


class MoreReadinessTests(PrivateFixture):
    def test_configuration_preserves_validated_block_threshold_and_hc_path(self):
        import steer_config
        config = {**CONFIG, "runtime": {"agent_blocked_seconds": 600, "hc_bin": "/usr/local/bin/hc"}}
        validated = steer_config.validate_config(config)
        self.assertEqual(validated["runtime"]["agent_blocked_seconds"], 600)
        self.assertEqual(validated["runtime"]["hc_bin"], "/usr/local/bin/hc")
        for bad in (True, "300", -1, 1.5, 86401):
            config["runtime"]["agent_blocked_seconds"] = bad
            with self.assertRaises(ValueError):
                steer_config.validate_config(config)

    def test_all_bundled_skill_references_are_checked(self):
        repo = self.root / "repo"
        installed = self.root / ".agents/skills"
        import shutil
        for name in ("steer-card", "patch-check", "curate-reading-mix"):
            source = repo / "skills" / name
            source.mkdir(parents=True)
            (source / "SKILL.md").write_text("skill")
            (source / "reference.md").write_text("recipe")
            shutil.copytree(source, installed / name)
        env = steer_setup.Env(steer_setup.Paths(home=self.root, state_dir=self.root, repo_dir=repo))
        self.assertEqual(steer_setup.check_skills_sync(env)["status"], "pass")
        (installed / "patch-check/reference.md").write_text("old recipe")
        result = steer_setup.check_skills_sync(env)
        self.assertEqual(result["status"], "warn")
        self.assertIn("patch-check stale", result["detail"])

    def test_patch_preflight_unknown_wakes_system_but_clean_skips(self):
        daemon = self.daemon()
        for pid in steer_presets.PRESET_IDS:
            if not steer_presets.SPECS_BY_ID[pid].get("read_only"):
                daemon.set_routine_preset(pid, {"enabled": False})
        daemon.set_routine_preset("patch-check", {"enabled": True, "slot": "mon_0800"})
        monday = dt.datetime(2026, 12, 7, 8, tzinfo=dt.timezone.utc).timestamp()
        with mock.patch.object(steer_presets, "preset_timezone", return_value="UTC"), \
             mock.patch.object(host_updates, "collect", return_value=clean_row(security_upgradable_count=None)), \
             mock.patch.object(preset_runner, "wake", return_value="woken") as wake:
            result = preset_runner.tick(self.db, CONFIG, now=monday, only="patch-check")
            self.assertEqual(result["runs"][0]["last_result"], "woken")
            self.assertEqual(result["runs"][0]["last_useful_at"], result["runs"][0]["last_run_at"])
            preset_runner.tick(self.db, CONFIG, now=monday + 60, only="patch-check")
            wake.assert_called_once()
        with mock.patch.object(steer_presets, "preset_timezone", return_value="UTC"), \
             mock.patch.object(host_updates, "collect", side_effect=self.live()), mock.patch.object(preset_runner, "wake") as wake:
            result = preset_runner.tick(self.db, CONFIG, now=monday + 7*86400, only="patch-check")
            self.assertEqual(result["runs"][0]["last_result"], "quiet")
            wake.assert_not_called()

    def live(self, **changes):
        """host_updates.collect as it stamps a sample, asserting that the runner holds no write lock meanwhile."""
        def collect(*, now):
            with closing(sqlite3.connect(self.db, timeout=0)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.rollback()
            return clean_row(probed_at=dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(), **changes)
        return collect

    def test_patch_preflight_trusts_a_fresh_stored_sample_without_measuring(self):
        self.daemon()
        for row, rc in ((clean_row(), 10), (clean_row(reboot_required=True), 0), (clean_row(failed_units=None), 0)):
            with self.subTest(row=row), mock.patch.object(host_updates, "collect") as collect:
                boxes_state.write_local_box(self.root, row)
                self.assertEqual(preset_runner.preflight("patch-check", None, self.db, NOW + 1800), rc)
                collect.assert_not_called()

    def test_patch_preflight_measures_in_memory_when_the_sample_is_missing_or_stale(self):
        self.daemon()
        stale = clean_row(security_upgradable_count=9)
        for stored in (None, stale):
            if stored:
                boxes_state.write_local_box(self.root, stored)
            before = {p.name: p.read_bytes() for p in self.root.glob("*boxes*")}
            self.assertEqual(len(before) > 0, stored is not None)
            for collect, rc in ((self.live(), 10),
                                (self.live(security_upgradable_count=1), 0),
                                (self.live(failed_units=1), 0),
                                (self.live(reboot_required=True), 0),
                                (self.live(security_upgradable_count=None), 0),  # incomplete
                                (self.live(reboot_required=None), 0),
                                (OSError("probe failed"), 0)):
                with self.subTest(stored=stored is not None, rc=rc), \
                     mock.patch.object(boxes_state, "write_local_box") as write, \
                     mock.patch.object(host_updates, "collect", side_effect=collect) as probe:
                    self.assertEqual(preset_runner.preflight("patch-check", None, self.db, NOW + 1801), rc)
                    probe.assert_called_once_with(now=NOW + 1801)
                    write.assert_not_called()
                    self.assertEqual({p.name: p.read_bytes() for p in self.root.glob("*boxes*")}, before)

    def test_the_system_view_preflight_never_measures(self):
        with mock.patch.object(host_updates, "collect") as collect:
            self.assertEqual(host_updates.preflight(self.root, NOW), 0)
            boxes_state.write_local_box(self.root, clean_row())
            self.assertEqual(host_updates.preflight(self.root, NOW), 10)
            collect.assert_not_called()

    def test_doctor_json_contains_optional_readiness_without_sending(self):
        from contextlib import redirect_stdout
        daemon = self.daemon()
        env = steer_setup.Env(steer_setup.Paths(home=self.root, state_dir=self.root, repo_dir=self.root / "copied-release"))
        env.paths.repo_dir.mkdir()
        with mock.patch.object(steer_setup, "env_from_args", return_value=env), mock.patch.object(steer_setup, "check_routes", return_value=[]), \
             mock.patch.object(steer_guards, "living_alert") as alert, redirect_stdout(io.StringIO()) as out:
            steer_cli.main(["doctor", "--phase", "core", "--json"], override_user=steer_cli.OPERATOR_USERNAME, db_path=self.db)
            result = json.loads(out.getvalue())
            ids = {row["id"] for row in result["phases"]["core"]}
            self.assertTrue({"quota.claude", "quota.codex", "release.version", "host-updates.freshness"} <= ids)
            alert.assert_not_called()
