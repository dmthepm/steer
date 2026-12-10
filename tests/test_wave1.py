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
import tempfile
import unittest
from unittest import mock

import boxes_state
import desk_d
import host_updates
import preset_runner
import sqlite_backup
import steer_cli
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
        with mock.patch.object(steer_quota, "discover_agy", return_value="") as discover, mock.patch.object(subprocess, "run") as run:
            self.assertIsNone(steer_guards.agent_states(CONFIG))
            run.assert_not_called()
            discover.assert_called_once_with("", tool="hc")
        term = {"name": "worker", "state": "live", "status": {"state": "blocked"}}
        with mock.patch.object(steer_quota, "discover_agy", return_value="/usr/bin/hc"), mock.patch.dict(os.environ, {"HC_SOCKET": "discard"}), \
             mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps({"terminals": [term]}), "")) as run:
            self.assertEqual(steer_guards.agent_states(CONFIG), {"worker": "blocked"})
            self.assertNotIn("HC_SOCKET", run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
        self.assertIsNone(steer_guards.parse_agent_states([term, term]))
        self.assertEqual(steer_guards.parse_agent_states([{**term, "name": "unsafe/name"}]), {})

    def test_guard_opt_in_dry_run_and_threshold_validation(self):
        daemon = self.daemon()
        for pid in steer_presets.PRESET_IDS:
            if not steer_presets.SPECS_BY_ID[pid].get("read_only"):
                daemon.set_routine_preset(pid, {"enabled": False})
        with mock.patch.object(steer_guards, "check_agent_blocked", return_value="checked") as check:
            preset_runner.tick(self.db, CONFIG, now=NOW, only="agent-blocked")
            check.assert_not_called()
            daemon.set_routine_preset("agent-blocked", {"enabled": True})
            preset_runner.tick(self.db, CONFIG, now=NOW, only="agent-blocked", dry_run=True)
            check.assert_not_called()
            preset_runner.tick(self.db, CONFIG, now=NOW, only="agent-blocked")
            check.assert_called_once()
        for bad in (True, "300", -1, float("nan")):
            self.assertEqual(steer_guards.blocked_threshold({"runtime": {"agent_blocked_seconds": bad}}), 300)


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
        with mock.patch.object(steer_quota, "discover_agy", return_value="/usr/bin/hc"), mock.patch.object(desk_d, "HCTransport") as transport:
            transport.return_value.single_user = True
            transport.return_value._lookup_local_term.return_value = ({"state": "live"}, ("ok", ""))
            transport.return_value._verify_local_term.return_value = (("verified",), ("ok", ""))
            self.assertEqual(steer_setup.check_routes(env, CONFIG)[0]["status"], "pass")
            transport.return_value.deliver.assert_not_called()
            transport.return_value._verify_local_term.return_value = (None, ("error", ""))
            self.assertEqual(steer_setup.check_routes(env, CONFIG)[0]["status"], "warn")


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
             mock.patch.object(host_updates, "preflight", return_value=0), \
             mock.patch.object(preset_runner, "wake", return_value="woken") as wake:
            result = preset_runner.tick(self.db, CONFIG, now=monday, only="patch-check")
            self.assertEqual(result["runs"][0]["last_result"], "woken")
            self.assertEqual(result["runs"][0]["last_useful_at"], result["runs"][0]["last_run_at"])
            preset_runner.tick(self.db, CONFIG, now=monday + 60, only="patch-check")
            wake.assert_called_once()
        with mock.patch.object(steer_presets, "preset_timezone", return_value="UTC"), \
             mock.patch.object(host_updates, "preflight", return_value=10), mock.patch.object(preset_runner, "wake") as wake:
            result = preset_runner.tick(self.db, CONFIG, now=monday + 7*86400, only="patch-check")
            self.assertEqual(result["runs"][0]["last_result"], "quiet")
            wake.assert_not_called()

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
