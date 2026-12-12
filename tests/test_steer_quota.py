"""Behavioral tests for native subscription capture and private cache writes."""
import argparse
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

import steer_quota as quota


class QuotaTests(unittest.TestCase):
    def payload(self):
        return {"rate_limits": {"five_hour": {"used_percentage": 25.5, "resets_at": 1800000000},
                                "seven_day": {"used_percentage": 40, "resets_at": 1800600000}},
                "session_id": "discard-me", "cost": {"credential": "discard-me"}}

    def test_claude_fields_and_private_atomic_write(self):
        value = quota.parse_claude(json.dumps(self.payload()).encode())
        self.assertEqual(value["accounts"]["claude-primary"]["used_pct"], 40)
        self.assertEqual(value["accounts"]["claude-primary"]["five_hour_pct"], 25.5)
        self.assertEqual(value["accounts"]["claude-primary"]["window_end"], "2027-01-22T06:40:00Z")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "quota/claude.v1.json"
            quota.write_cache(path, value)
            before = path.stat().st_ino
            quota.write_cache(path, value)
            self.assertNotEqual(path.stat().st_ino, before)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertNotIn("discard-me", path.read_text())
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_claude_refuses_malformed_oversize_and_nonfinite(self):
        for raw in (b"{", b"[]", b" " * (quota.MAX_STDIN + 1), b'{"a": NaN}'):
            with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                quota.parse_claude(raw)
        for field in ("used_percentage", "resets_at"):
            for bad in (None, True, "32", [], {}, float("nan"), float("inf"), -1):
                obj = self.payload()
                obj["rate_limits"]["five_hour"][field] = bad
                with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                    quota.parse_claude(json.dumps(obj).encode())
        for pct in (100.1, 101):
            obj = self.payload()
            obj["rate_limits"]["five_hour"]["used_percentage"] = pct
            with self.assertRaises(ValueError):
                quota.parse_claude(json.dumps(obj).encode())

    def test_unavailable_and_single_window(self):
        self.assertIsNone(quota.parse_claude(b'{}'))
        self.assertIsNone(quota.parse_claude(b'{"rate_limits": {}}'))
        obj = self.payload()
        del obj["rate_limits"]["seven_day"]
        self.assertEqual(quota.parse_claude(json.dumps(obj))["accounts"]["claude-primary"]["used_pct"], 25.5)

    def test_oversize_stdin_is_bounded_and_does_not_replace_cache(self):
        args = argparse.Namespace(claude_statusline_stdin=True, write=True)
        stream = mock.Mock()
        stream.read.return_value = b" " * (quota.MAX_STDIN + 1)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "claude.v1.json"
            path.write_text("keep")
            with self.assertRaises(ValueError):
                quota.run(args, {"runtime": {"quota_dir": td}}, stream)
            stream.read.assert_called_once_with(65537)
            self.assertEqual(path.read_text(), "keep")

    def test_write_failure_keeps_previous_cache_and_cleans_temp(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "codex.v1.json"
            path.write_text("keep")
            with mock.patch.object(quota.os, "replace", side_effect=OSError), self.assertRaises(OSError):
                quota.write_cache(path, {"used_pct": 20})
            self.assertEqual(path.read_text(), "keep")
            self.assertEqual(list(Path(td).iterdir()), [path])

    def codex_result(self):
        return {"rateLimits": {"primary": {"usedPercent": 15, "resetsAt": 1800000000, "windowDurationMins": 300},
                               "secondary": {"usedPercent": 40, "resetsAt": 1800600000, "windowDurationMins": 10080},
                               "credits": {"secret": "discard-me"}}}

    def test_codex_schema_and_secret_elision(self):
        result = quota.parse_codex(self.codex_result())
        self.assertEqual(result["used_pct"], 40)
        self.assertEqual(result["primary"]["used_pct"], 15)
        self.assertNotIn("discard-me", json.dumps(result))
        for obj in ({}, {"rateLimits": []}, {"rateLimits": {"primary": {}}}):
            with self.assertRaises(ValueError):
                quota.parse_codex(obj)
        self.assertIsNone(quota.parse_codex({"rateLimits": {"primary": None, "secondary": None}}))

    def fake_binary(self, root, body):
        path = Path(root) / "codex"
        path.write_text(f"#!{sys.executable}\n" + body)
        path.chmod(0o700)
        return str(path)

    def test_codex_native_handshake_only_reads_rate_limits(self):
        body = '''import json, sys
first = json.loads(sys.stdin.readline())
assert first['method'] == 'initialize'
print(json.dumps({'id': first['id'], 'result': {}}), flush=True)
assert json.loads(sys.stdin.readline())['method'] == 'initialized'
request = json.loads(sys.stdin.readline())
assert request['method'] == 'account/rateLimits/read'
print(json.dumps({'method': 'notification', 'params': {}}), flush=True)
print(json.dumps({'id': request['id'], 'result': RESULT}), flush=True)
sys.stdin.read()
'''.replace("RESULT", repr(self.codex_result()))
        with tempfile.TemporaryDirectory() as td:
            result = quota.collect_codex(binary=self.fake_binary(td, body))
        self.assertEqual(result["used_pct"], 40)

    def test_codex_timeout_kills_and_reaps(self):
        with tempfile.TemporaryDirectory() as td:
            binary = self.fake_binary(td, "import time\ntime.sleep(60)\n")
            start = time.monotonic()
            self.assertIsNone(quota.collect_codex(binary=binary, timeout=0.1))
            self.assertLess(time.monotonic() - start, 2)

    def test_codex_missing_binary_and_signed_out(self):
        with mock.patch.object(quota.shutil, "which", return_value=None):
            self.assertIsNone(quota.collect_codex())
        self.assertIsNone(quota.collect_codex(binary="/nonexistent/codex"))
        body = '''import json, sys
sys.stdin.readline()
print(json.dumps({'id': 1, 'error': {'message': 'discard-me'}}), flush=True)
'''
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(quota.collect_codex(binary=self.fake_binary(td, body)))

    def test_codex_bad_json_and_oversize(self):
        for output in ("invalid", "x" * (quota.MAX_RPC + 1)):
            with tempfile.TemporaryDirectory() as td:
                binary = self.fake_binary(td, "import sys\nsys.stdin.readline()\nprint(" + repr(output) + ", flush=True)\n")
                self.assertIsNone(quota.collect_codex(binary=binary))

    def test_native_caches_feed_existing_usage_bars(self):
        import system_status
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            quota.write_cache(root / "claude.v1.json", quota.parse_claude(json.dumps(self.payload())))
            quota.write_cache(root / "codex.v1.json", quota.parse_codex(self.codex_result()))
            pools = {p["id"]: p for p in system_status.collect_pools(root, allow_bg_refresh=False, probe_jev=False)}
            self.assertEqual(pools["claude-primary"]["used_pct"], 40)
            self.assertEqual(pools["codex"]["used_pct"], 40)
            self.assertEqual(pools["codex"]["producer"], "steer-quota")

    def test_inspection_does_not_write(self):
        args = argparse.Namespace(claude_statusline_stdin=False, write=False)
        with tempfile.TemporaryDirectory() as td, mock.patch.object(quota, "collect_codex", return_value=quota.parse_codex(self.codex_result())):
            result = quota.run(args, {"runtime": {"quota_dir": td}}, io.BytesIO())
            self.assertFalse(result["written"])
            self.assertTrue(result["available"])
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_huge_numbers_fail_with_value_error(self):
        for validate in (quota.timestamp, quota.percentage):
            with self.assertRaises(ValueError):
                validate(10 ** 1000)

    def test_agy_path_local_bin_and_mise_discovery(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td).resolve()
            for relative in (".local/bin/agy", ".local/share/mise/shims/agy", ".local/share/mise/installs/agy/1/bin/agy"):
                path = home / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                for parent in path.parents:
                    if parent == home.parent:
                        break
                    parent.chmod(0o700)
                path.write_text("#!/bin/sh\nexit 0\n")
                path.chmod(0o700)
                with mock.patch.object(quota.Path, "home", return_value=home), mock.patch.object(quota.shutil, "which", return_value=None):
                    self.assertEqual(quota.discover_agy(), str(path))
                with mock.patch.object(quota.shutil, "which", return_value=str(path)):
                    self.assertEqual(quota.discover_agy(), str(path))
                path.unlink()

    def test_agy_rejects_relative_or_writable_binary(self):
        with mock.patch.object(quota.shutil, "which", return_value="agy"), mock.patch.object(quota.Path, "home", return_value=Path("/nonexistent")):
            self.assertEqual(quota.discover_agy(), "")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "agy"
            path.write_text("#!/bin/sh\n")
            path.chmod(0o777)
            with mock.patch.object(quota.shutil, "which", return_value=str(path)), mock.patch.object(quota.Path, "home", return_value=Path("/nonexistent")):
                self.assertEqual(quota.discover_agy(), "")

    def test_agy_returns_resolved_path_not_symlink_in_writable_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            root.chmod(0o700)
            safe_dir = root / "safe"
            safe_dir.mkdir(mode=0o700)
            target = safe_dir / "agy"
            target.write_text("#!/bin/sh\nexit 0\n")
            target.chmod(0o700)
            writable_dir = root / "writable"
            writable_dir.mkdir(mode=0o777)
            writable_dir.chmod(0o777)
            alias = writable_dir / "agy"
            alias.symlink_to(target)
            with mock.patch.object(quota.shutil, "which", return_value=str(alias)), mock.patch.object(quota.Path, "home", return_value=Path("/nonexistent")):
                self.assertEqual(quota.discover_agy(), str(target.resolve()))


if __name__ == "__main__":
    unittest.main()
