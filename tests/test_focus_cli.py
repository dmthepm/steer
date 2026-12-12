"""Focus write custody, CLI routing, authenticated ingestion and Live snapshot contracts."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import boxes_state
import desk_d
import focus_state as focus
import inbox_sync
import steer_cli
import steer_setup
import system_status


class FocusTests(unittest.TestCase):
    def setUp(self):
        # The writer intentionally refuses world-writable ancestors, including TMPDIR.
        tmp = tempfile.TemporaryDirectory(prefix="steer-focus-test-", dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.file = self.state / "focus.json"
        self.owners = sorted(steer_cli.ALL_OWNERS)
        self.owner = steer_cli.LOCAL_OWNER
        self.biz = next(iter(sorted(steer_cli.ALLOWLISTED_BUSINESSES)))
        self.stamp = dt.datetime(2026, 12, 9, 8, tzinfo=dt.timezone.utc)

    def save(self, owner=None, entry=None):
        return focus.save_focus_entry(self.state, owner or self.owner,
                                      entry if entry is not None else {"headline": "Release checkout"},
                                      allowed_owners=self.owners, now=self.stamp)

    def load(self):
        return focus.load_focus_state(self.state, allowed_owners=self.owners)

    def write_raw(self, data, mode=0o600):
        self.file.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        self.file.chmod(mode)

    def cli(self, args, *, user=None, runner=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = steer_cli.main(["focus", *args], override_user=user or steer_cli.OPERATOR_USERNAME,
                                    db_path=self.state / "desk.db", snapshot_base_dir=self.root / "snaps",
                                    runner=runner or subprocess.run)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def test_atomic_merge_stamp_and_clear_preserve_peers(self):
        self.save(self.biz)
        peer = self.load()[self.biz]
        self.save(entry={"headline": "  Current\n goal  ", "running": [{"title": "Verify", "elapsed": "5m", "model": "Codex"}],
                         "queued": [{"title": "Review"}], "shipped": [{"title": "Prepare", "age": "2m"}],
                         "jobs_cap": 3, "progress_pct": 50, "updated_at": "old"})
        entries = self.load()
        self.assertEqual(entries[self.biz], peer)
        self.assertEqual(entries[self.owner]["headline"], "Current goal")
        self.assertEqual(entries[self.owner]["updated_at"], "2026-12-09T08:00:00Z")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        focus.clear_focus_entry(self.state, self.owner, allowed_owners=self.owners)
        self.assertEqual(self.load(), {self.biz: peer})
        focus.clear_focus_entry(self.state, self.owner, allowed_owners=self.owners)
        self.assertEqual(self.load(), {self.biz: peer})
        focus.clear_focus_entry(self.state, self.biz, allowed_owners=self.owners)
        self.assertEqual(json.loads(self.file.read_text()), {"owners": {}})

    def test_concurrent_owners_do_not_lose_updates(self):
        with ThreadPoolExecutor(max_workers=len(self.owners)) as pool:
            list(pool.map(self.save, self.owners))
        self.assertEqual(set(self.load()), set(self.owners))

    def test_first_save_uses_lock_created_by_competing_writer(self):
        real_open = os.open
        lock = self.state / ".focus.lock"
        winner = None

        def racing_open(path, flags, *args, **kwargs):
            nonlocal winner
            if path == lock.name and flags & os.O_CREAT and winner is None:
                os.close(real_open(lock, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
                winner = lock.stat()
                # Darwin can report ENOENT to the losing nonexclusive openat.
                if not flags & os.O_EXCL:
                    raise FileNotFoundError(path)
            return real_open(path, flags, *args, **kwargs)

        with mock.patch("focus_state.os.open", side_effect=racing_open):
            self.save()
        self.assertTrue(os.path.samestat(winner, lock.stat()))
        self.assertIn(self.owner, self.load())

    def test_atomic_failure_preserves_original_and_cleans_temp(self):
        self.save()
        before = self.file.read_bytes()
        with mock.patch("focus_state.os.replace", side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                self.save(entry={"headline": "New"})
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(self.state.glob(".focus-*")), [])
        with mock.patch("focus_state.os.fsync", side_effect=OSError("sync failed")):
            with self.assertRaises(OSError):
                self.save()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(self.state.glob(".focus-*")), [])

    def test_fsync_replace_uses_pinned_directory_and_lock(self):
        with mock.patch("focus_state.os.replace", wraps=os.replace) as replace, \
             mock.patch("focus_state.os.fsync", wraps=os.fsync) as sync, \
             mock.patch("focus_state.fcntl.flock", wraps=focus.fcntl.flock) as lock:
            self.save()
        self.assertEqual(sync.call_count, 2)
        self.assertEqual(lock.call_args.args[1], focus.fcntl.LOCK_EX)
        self.assertEqual(replace.call_args.kwargs["src_dir_fd"], replace.call_args.kwargs["dst_dir_fd"])
        self.assertEqual(replace.call_args.args[1], "focus.json")

    def test_file_custody_refuses_symlink_fifo_bad_modes_and_owner(self):
        other = self.root / "other.json"
        other.write_text("untouched")
        self.file.symlink_to(other)
        with self.assertRaises((OSError, ValueError)):
            self.save()
        self.assertEqual(other.read_text(), "untouched")
        self.file.unlink()
        os.mkfifo(self.file, 0o600)
        with self.assertRaises(ValueError):
            self.save()
        self.file.unlink()
        for mode in (0o620, 0o602):
            self.write_raw({"owners": {}}, mode)
            with self.assertRaises(ValueError):
                self.save()
        self.file.unlink()
        self.save()
        with mock.patch("focus_state.os.getuid", return_value=os.getuid() + 1):
            with self.assertRaises(ValueError):
                self.save()

    def test_directory_and_lock_custody(self):
        alias = self.root / "alias"
        alias.symlink_to(self.state, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            focus.save_focus_entry(alias, self.owner, {"headline": "Goal"}, allowed_owners=self.owners)
        self.state.chmod(0o770)
        with self.assertRaises(ValueError):
            self.save()
        self.state.chmod(0o700)
        lock = self.state / ".focus.lock"
        lock.symlink_to(self.root / "target")
        with self.assertRaises(OSError):
            self.save()
        lock.unlink()
        lock.write_text("")
        lock.chmod(0o640)
        with self.assertRaises(ValueError):
            self.save()
        lock.unlink()
        os.mkfifo(lock, 0o600)
        with self.assertRaises(ValueError):
            self.save()
        unsafe = self.root / "unsafe"
        unsafe.mkdir()
        unsafe.chmod(0o777)
        with self.assertRaises(ValueError):
            boxes_state.open_state_dir(unsafe)

    def test_corrupt_oversize_duplicate_and_nonfinite_input_fail_closed(self):
        for raw in (b'{bad', b'{"owners":[]}', b'{"owners":{},"owners":{}}',
                    b'{"owners":{},"extra":NaN}', b' ' * (focus.FOCUS_MAX_BYTES + 1)):
            with self.subTest(raw=raw[:40]):
                self.write_raw(raw)
                with self.assertRaises(ValueError):
                    self.save()
                self.assertEqual(self.file.read_bytes(), raw)

    def test_output_bound_and_invalid_peer_removal(self):
        self.save()
        before = self.file.read_bytes()
        with mock.patch.object(focus, "FOCUS_MAX_BYTES", len(before) + 1):
            with self.assertRaises(ValueError):
                self.save(self.biz)
        self.assertEqual(self.file.read_bytes(), before)
        self.write_raw({"owners": {self.biz: {"headline": "Peer"}, "unknown": {"headline": "Unknown"},
                                   self.owner: {"headline": "password=unsafe"}}})
        focus.clear_focus_entry(self.state, self.biz, allowed_owners=self.owners)
        self.assertEqual(self.load(), {})

    def test_strict_field_validation(self):
        with self.assertRaises(ValueError):
            focus.validate_focus_entry(None)
        invalid = [{}, {"headline": ""}, {"headline": " "}, {"headline": 12},
                   {"headline": "x" * 121}, {"headline": "Goal", "extra": "x"}]
        for field, value in (("summary", "x" * 161), ("stall_reason", "x" * 101), ("updated_at", "x" * 41),
                             ("jobs_cap", True), ("jobs_cap", 0), ("jobs_cap", 65), ("progress_pct", -1),
                             ("running", "Job"), ("running", ["Job"]), ("queued", [{"title": " "}]),
                             ("shipped", [{"title": "Job", "age": "x" * 21}]),
                             ("running", [{"title": "Job", "model": "x" * 25}]),
                             ("running", [{"title": "Job", "elapsed": "x" * 21}]),
                             ("queued", [{"title": "Job", "extra": "x"}]),
                             ("running", [{"title": "x" * 81}]), ("summary", "\ud800")):
            invalid.append({"headline": "Goal", field: value})
        for key, count in (("running", 11), ("queued", 21), ("shipped", 11)):
            invalid.append({"headline": "Goal", key: [{"title": "Job"}] * count})
        for entry in invalid:
            with self.subTest(entry=entry):
                with self.assertRaises(ValueError):
                    self.save(entry=entry)
        for owner in ("unknown", "../ops", self.owner.upper()):
            with self.assertRaises(ValueError):
                self.save(owner)
        self.assertFalse(self.file.exists())

    def test_credentials_refused_in_every_text_field_and_no_error_echo(self):
        secret = "password=example-secret"
        self.assertTrue(desk_d.credential_like(secret))
        self.assertIs(focus.credential_like, desk_d.credential_like)
        entries = [{"headline": secret}]
        for key in ("summary", "stall_reason", "updated_at"):
            entries.append({"headline": "Goal", key: secret})
        for key, fields in (("running", ("title", "elapsed", "model")), ("queued", ("title",)),
                            ("shipped", ("title", "age"))):
            for field in fields:
                entries.append({"headline": "Goal", key: [{"title": "Job", field: secret}]})
        self.save()
        before = self.file.read_bytes()
        for entry in entries:
            with self.subTest(entry=entry):
                with self.assertRaises(ValueError) as error:
                    self.save(entry=entry)
                self.assertNotIn(secret, str(error.exception))
                self.assertEqual(self.file.read_bytes(), before)
        # Screen the original and sanitized string, rather than truncating away a secret.
        with self.assertRaises(ValueError):
            self.save(entry={"headline": "x" * 120 + secret})

    def test_cli_local_lifecycle_dry_run_bare_and_human_output(self):
        args = ["set", "--headline", "Release checkout", "--summary", "In progress", "--running", "Verify|5m|Codex",
                "--running", "Prepare", "--queued", "Review", "--shipped", "Design", "--jobs-cap", "2"]
        for flag in ([], ["--dry-run"]):
            rc, out, err = self.cli([*args, *flag, "--json"])
            self.assertEqual(rc, 0, err)
            self.assertTrue(json.loads(out)["dry_run"])
            self.assertFalse(self.file.exists())
        rc, out, err = self.cli([*args, "--send", "--json"])
        self.assertEqual(rc, 0, out + err)
        entry = self.load()[self.owner]
        self.assertEqual(entry["running"], [{"title": "Verify", "elapsed": "5m", "model": "Codex"}, {"title": "Prepare"}])
        rc, out, err = self.cli(["show", "--json"])
        self.assertEqual(json.loads(out)["owners"], self.load())
        rc, out, err = self.cli(["show"])
        self.assertIn("Release checkout", out)
        self.assertIn("Verify", out)
        self.assertEqual(self.cli(["clear", "--dry-run"])[0], 0)
        self.assertIn(self.owner, self.load())
        self.assertEqual(self.cli(["clear", "--send"])[0], 0)
        self.assertEqual(self.load(), {})

    def test_cli_invalid_fields_flags_owners_and_conflicting_modes(self):
        cases = [["set"], ["set", "--headline", "x" * 121], ["set", "--headline", "Goal", "--jobs-cap", "0"],
                 ["set", "--headline", "Goal", "--running", "Job|5m"],
                 ["set", "--headline", "password=unsafe"], ["clear", "--owner", "unknown"],
                 ["clear", "--send", "--dry-run"], ["set", "--headline", "Goal", "--send", "--dry-run"]]
        for args in cases:
            with self.subTest(args=args):
                rc, out, err = self.cli([*args, "--json"])
                self.assertNotEqual(rc, 0, out + err)
        self.assertFalse(self.file.exists())
        self.assertNotEqual(self.cli(["clear", "--json"], user="unconfigured-agent")[0], 0)
        self.state.chmod(0o770)
        rc, out, err = self.cli(["clear", "--send", "--json"])
        self.assertEqual(rc, 1)
        self.assertFalse(json.loads(out)["ok"])

    def test_cli_business_dispatch_cleanup_owner_binding_and_no_local_write(self):
        sent = []
        def runner(argv, **kwargs):
            path = Path(argv[argv.index("--file") + 1])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            sent.append((json.loads(path.read_text()), path, argv))
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        user = self.biz + "-agent"
        for args in (["set", "--headline", "Goal", "--running", "Job"], ["clear"]):
            rc, out, err = self.cli([*args, "--send", "--json"], user=user, runner=runner)
            self.assertEqual(rc, 0, out + err)
        self.assertEqual(sent[0][0]["kind"], "focus_set")
        self.assertEqual(sent[1][0], {"kind": "focus_clear"})
        for payload, path, argv in sent:
            self.assertNotIn("owner", payload)
            self.assertFalse(path.exists())
            self.assertTrue(argv[-1].startswith("desk-card"))
        self.assertFalse(self.file.exists())
        for owner in (self.owner, self.biz):
            self.assertEqual(self.cli(["clear", "--owner", owner, "--send", "--json"], user=user, runner=runner)[0], 1)
        self.assertEqual(len(sent), 2)

    def daemon(self):
        daemon = desk_d.DeskDaemon(self.state / "desk.db", transport=mock.Mock())
        self.addCleanup(daemon.close)
        return daemon

    def drop(self, card, *, index=1, business=None, prefix=None):
        inbox = self.root / "inbox"
        inbox.mkdir(mode=0o700, exist_ok=True)
        business = business or self.biz
        name = f"{prefix or business}-{index:04}"
        directory = inbox / (name + ".d")
        directory.mkdir(mode=0o700)
        raw = card if isinstance(card, bytes) else json.dumps(card).encode()
        payload = directory / "focus.json"
        payload.write_bytes(raw)
        env = inbox / (name + ".json")
        env.write_text(json.dumps({"business": business, "from": business + "-orchestrator", "text": "desk-card focus",
                                  "file": {"path": str(payload), "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}}))
        env.chmod(0o600)
        return inbox, env

    def test_ingestion_set_clear_and_idempotency_without_new_cards(self):
        daemon = self.daemon()
        self.save()
        peer = self.load()[self.owner]
        inbox, env = self.drop({"kind": "focus_set", "entry": {"headline": "Business goal", "running": [{"title": "Verify"}]}})
        self.assertEqual(inbox_sync.ingest_business_card_drops(daemon, inbox), [])
        self.assertEqual(self.load()[self.biz]["headline"], "Business goal")
        self.assertEqual(self.load()[self.owner], peer)
        self.assertTrue(json.loads(env.read_text())["done"])
        before = self.file.read_bytes()
        inbox_sync.ingest_business_card_drops(daemon, inbox)
        self.assertEqual(self.file.read_bytes(), before)
        self.drop({"kind": "focus_clear"}, index=2)
        inbox_sync.ingest_business_card_drops(daemon, inbox)
        self.assertEqual(self.load(), {self.owner: peer})
        self.assertEqual(daemon.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)

    def test_ingestion_spoof_credentials_and_malformed_drops_fail_closed(self):
        daemon = self.daemon()
        self.save()
        before = self.file.read_bytes()
        bad = [{"kind": "focus_set", "owner": self.owner, "entry": {"headline": "Spoof"}},
               {"kind": "focus_clear", "owner": self.owner},
               {"kind": "focus_set", "entry": {"headline": "password=unsafe"}},
               {"kind": "focus_set", "entry": {"headline": "Goal", "running": ["malformed"]}},
               {"kind": "focus_set", "entry": {"headline": "Goal", "summary": "\ud800"}},
               {"kind": "focus_set"}, {"kind": "focus_clear", "extra": "password=unsafe"}]
        for index, payload in enumerate(bad, 1):
            inbox, env = self.drop(payload, index=index)
        rejected = []
        inbox_sync.ingest_business_card_drops(daemon, inbox, rejected_out=rejected)
        self.assertEqual(len(rejected), len(bad))
        self.assertEqual(self.file.read_bytes(), before)
        self.assertNotIn("password=unsafe", json.dumps(rejected))
        inbox_sync.ingest_business_card_drops(daemon, inbox)
        self.assertEqual(self.file.read_bytes(), before)
        self.drop({"kind": "focus_clear"}, index=50, prefix=self.owner)
        inbox_sync.ingest_business_card_drops(daemon, inbox)
        self.assertEqual(self.file.read_bytes(), before)
        self.drop({"kind": "focus_set", "entry": {"headline": "Valid after failures"}}, index=51)
        inbox_sync.ingest_business_card_drops(daemon, inbox)
        self.assertEqual(self.load()[self.biz]["headline"], "Valid after failures")

    def test_business_cli_to_gate_to_live_and_snapshot_round_trip(self):
        daemon = self.daemon()
        drops = []
        def runner(argv, **kwargs):
            drops.append(json.loads(Path(argv[argv.index("--file") + 1]).read_text()))
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        user = self.biz + "-agent"
        rc, out, err = self.cli(["set", "--headline", "Release checkout", "--running", "Verify|5m|Codex",
                                 "--jobs-cap", "2", "--send", "--json"], user=user, runner=runner)
        self.assertEqual(rc, 0, out + err)
        inbox, _ = self.drop(drops.pop())
        inbox_sync.ingest_business_card_drops(daemon, inbox)
        snap = system_status.collect_snapshot(db_path=daemon.db_path, force=True, probe_agents=False)
        self.assertEqual(self.load()[self.biz]["running"], [{"title": "Verify", "elapsed": "5m", "model": "Codex"}])
        self.assertEqual(snap["focus"][self.biz]["running"], [])
        self.assertEqual(snap["focus"][self.biz]["headline"], "Release checkout")
        self.assertEqual(self.cli(["clear", "--send", "--json"], user=user, runner=runner)[0], 0)
        self.drop(drops.pop(), index=2)
        inbox_sync.ingest_business_card_drops(daemon, inbox)
        self.assertNotIn(self.biz, self.load())

    def test_ingestion_bad_receipt_deep_json_and_unsafe_state_are_contained(self):
        daemon = self.daemon()
        self.save()
        before = self.file.read_bytes()
        inbox, env = self.drop({"kind": "focus_clear"})
        envelope = json.loads(env.read_text())
        envelope["file"]["sha256"] = "0" * 64
        env.write_text(json.dumps(envelope))
        self.drop(b'{"kind":"focus_set","entry":' + b'[' * 1100 + b'0' + b']' * 1100 + b'}', index=2)
        rejected = []
        inbox_sync.ingest_business_card_drops(daemon, inbox, rejected_out=rejected)
        self.assertEqual(len(rejected), 2)
        self.assertEqual(rejected[0]["reason"], "payload-digest-mismatch")
        self.assertIn(rejected[1]["reason"], ("bad-json", "rejected:invalid-focus"))
        self.assertEqual(self.file.read_bytes(), before)
        self.drop({"kind": "focus_clear"}, index=3)
        self.state.chmod(0o770)
        inbox_sync.ingest_business_card_drops(daemon, inbox, rejected_out=rejected)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(rejected[-1]["reason"], "rejected:invalid-focus")
        deep_envelope = inbox / "deep-envelope.json"
        deep_envelope.write_bytes(b'{"nested":' + b'[' * 20000 + b'0' + b']' * 20000 + b'}')
        with mock.patch("inbox_sync.json.loads", side_effect=RecursionError):
            self.assertIsNone(inbox_sync._read_gate_envelope(deep_envelope, inbox.resolve()))
        inbox_sync.ingest_business_card_drops(daemon, inbox)

    def test_business_show_uses_only_own_exported_snapshot(self):
        daemon = self.daemon()
        self.save()
        self.save(self.biz, {"headline": "Business goal"})
        base = self.root / "snaps"
        base.mkdir(mode=0o755)
        (base / self.biz).mkdir(mode=0o750)
        inbox_sync.export_business_card_snapshots(daemon, base)
        snap = json.loads((base / self.biz / inbox_sync.SNAPSHOT_FILENAME).read_text())
        self.assertEqual(set(snap["focus"]), {self.biz})
        rc, out, err = self.cli(["show", "--json"], user=self.biz + "-agent")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(set(json.loads(out)["owners"]), {self.biz})
        self.assertEqual(self.cli(["show", "--owner", self.owner, "--json"], user=self.biz + "-agent")[0], 1)
        self.assertEqual(self.cli(["show", "--owner", self.biz, "--json"], user=self.biz + "-agent")[0], 0)
        self.assertEqual(set(json.loads(self.cli(["show", "--owner", self.owner, "--json"])[1])["owners"]), {self.owner})

    def test_live_snapshot_reads_saved_focus_then_clear(self):
        daemon = self.daemon()
        self.save(entry={"headline": "Release checkout", "running": [{"title": "Verify", "model": "Codex"}], "jobs_cap": 2})
        snap = system_status.collect_snapshot(db_path=daemon.db_path, force=True, probe_agents=False)
        self.assertEqual(snap["focus"][self.owner]["headline"], "Release checkout")
        self.assertEqual(snap["focus"][self.owner]["jobs_cap"], 2)
        self.assertEqual(snap["focus"][self.owner]["running"], [])
        for row in snap.get("pulse", []):
            if row.get("owner") == self.owner:
                self.assertEqual(row["focus"], snap["focus"][self.owner])
        focus.clear_focus_entry(self.state, self.owner, allowed_owners=self.owners)
        snap = system_status.collect_snapshot(db_path=daemon.db_path, force=True, probe_agents=False)
        self.assertNotIn(self.owner, snap["focus"])

    def test_shared_release_imports_without_operator_modules(self):
        release = self.root / "release"
        release.mkdir(mode=0o755)
        self.assertIn("focus_state.py", steer_setup.SHARED_RELEASE_CLI_FILES)
        for name in steer_setup.SHARED_RELEASE_CLI_FILES:
            shutil.copyfile(ROOT / name, release / name)
        code = "import sys; sys.path.insert(0, sys.argv[1]); import focus_state; print(focus_state.validate_focus_entry({'headline':'Goal'})['headline'])"
        proc = subprocess.run([sys.executable, "-I", "-c", code, str(release)], cwd=release,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "Goal")


if __name__ == "__main__":
    unittest.main()
