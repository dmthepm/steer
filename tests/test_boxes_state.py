"""Custody, bounded parsing, and tile behavior for optional boxes telemetry."""

import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from boxes_state import BOXES_MAX_BYTES, load_boxes_state, parse_boxes_state
from system_tiles import build_tiles

NOW = 1800000000
STAMP = dt.datetime.fromtimestamp(NOW, dt.timezone.utc).isoformat()


def payload(*boxes, stamp=STAMP):
    return {"schema_version": 1, "probed_at": stamp, "boxes": list(boxes)}


class BoxesReaderTests(unittest.TestCase):
    def setUp(self):
        # A system temporary directory is normally world-writable and intentionally untrusted.
        self.tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.path = self.directory / "boxes.json"

    def write(self, raw=None):
        self.path.write_text(json.dumps(raw if raw is not None else payload({"name": "worker", "status": "online"})))
        self.path.chmod(0o644)

    def test_missing(self):
        self.assertIsNone(load_boxes_state(self.directory))

    def test_valid_and_default_path(self):
        self.write()
        with patch("steer_paths.state_dir", return_value=self.directory):
            self.assertEqual(load_boxes_state()["boxes"][0]["name"], "worker")

    def test_symlink_file(self):
        self.write()
        self.path.rename(self.directory / "actual")
        self.path.symlink_to("actual")
        self.assertIsNone(load_boxes_state(self.directory))

    def test_symlink_directory_and_ancestor(self):
        real = self.directory / "real"
        real.mkdir()
        (real / "boxes.json").write_text(json.dumps(payload()))
        link = self.directory / "link"
        link.symlink_to(real, target_is_directory=True)
        self.assertIsNone(load_boxes_state(link))
        (real / "child").mkdir()
        self.assertIsNone(load_boxes_state(link / "child"))

    def test_writable_directory_file_and_ancestor(self):
        self.write()
        for mode in (0o664, 0o646):
            with self.subTest(file_mode=mode):
                self.path.chmod(mode)
                self.assertIsNone(load_boxes_state(self.directory))
        self.path.chmod(0o644)
        child = self.directory / "child"
        child.mkdir()
        (child / "boxes.json").write_text(json.dumps(payload()))
        for mode in (0o770, 0o707):
            with self.subTest(dir_mode=mode):
                self.directory.chmod(mode)
                self.assertIsNone(load_boxes_state(self.directory))
                self.assertIsNone(load_boxes_state(child))
        self.directory.chmod(0o700)

    def test_wrong_file_or_directory_owner(self):
        self.write()
        original = os.fstat
        for target in (self.path, self.directory):
            inode = target.stat().st_ino
            def fstat(fd):
                st = original(fd)
                if st.st_ino == inode:
                    values = list(st)
                    values[4] = os.getuid() + 1
                    return os.stat_result(values)
                return st
            with self.subTest(target=target.name), patch("boxes_state.os.fstat", side_effect=fstat):
                self.assertIsNone(load_boxes_state(self.directory))

    def test_oversize_corrupt_and_nonregular(self):
        for value in (" " * (BOXES_MAX_BYTES + 1), "{", '{"schema_version":1,"schema_version":1,"boxes":[]}',
                      '{"schema_version":1,"boxes":[],"extra":NaN}'):
            self.path.write_text(value)
            self.assertIsNone(load_boxes_state(self.directory))
        self.path.unlink()
        os.mkfifo(self.path)
        self.assertIsNone(load_boxes_state(self.directory))

    def test_probe_fields_reach_memory_and_kernel_lines(self):
        self.write(payload(
            {"name": "worker", "status": "online", "role": "Backups", "mem_avail_mb": 8192,
             "disk_pct": 81, "upgradable_count": 3, "security_upgradable_count": 0,
             "reboot_required": False, "failed_units": 0, "needs_attention": False,
             "expected_offline": False, "is_local": False},
            {"name": "host", "status": "online", "is_local": True, "upgradable_count": 2,
             "kernel_running": "6.1", "kernel_pending": "6.2", "reboot_required": True},
        ))
        loaded = load_boxes_state(self.directory)
        self.assertEqual(loaded["boxes"][0]["mem_free_gb"], 8)
        self.assertEqual(loaded["boxes"][1]["running_kernel"], "6.1")
        self.assertEqual(loaded["boxes"][1]["pending_kernel"], "6.2")
        tiles = [t for t in build_tiles({"boxes": loaded}, now=NOW) if t["id"].startswith("box-")]
        local, remote = tiles
        self.assertEqual(local["group"], "host")
        self.assertIn("Kernel: 6.1 → 6.2", local["more"])
        self.assertIn("Memory 8.0 GB free", remote["detail"])
        self.assertTrue(any("8.0 GB free" in line for line in remote["more"]))
        canonical = parse_boxes_state(payload({"name": "worker", "mem_free_gb": 4, "mem_avail_mb": 8192,
                                               "running_kernel": "6.3", "kernel_running": "6.1"}))
        self.assertEqual(canonical["boxes"][0]["mem_free_gb"], 4)
        self.assertEqual(canonical["boxes"][0]["running_kernel"], "6.3")

    def test_strict_schema_and_cap(self):
        for raw in ({}, payload(*([{"name": "worker"}] * 33)), {"schema_version": True, "boxes": []}):
            self.assertIsNone(parse_boxes_state(raw))

    def test_sanitization_and_allowlist(self):
        raw = payload({"name": " worker\x00\n\u202ewest ", "role": "r" * 100,
                       "ip": "private address", "token": "secret", "unknown": {},
                       "disk_pct": 101, "failed_units": True})
        raw["secret"] = "hidden"
        result = parse_boxes_state(raw)
        self.assertEqual(set(result), {"schema_version", "probed_at", "boxes"})
        self.assertEqual(result["boxes"], [{"name": "worker west", "role": "r" * 60, "status": "unknown"}])


class BoxesTileTests(unittest.TestCase):
    def tiles(self, *boxes, stamp=STAMP, **snap):
        return [t for t in build_tiles({"boxes": payload(*boxes, stamp=stamp), **snap}, now=NOW)
                if t["id"].startswith("box-")]

    def test_remote_status_and_thresholds(self):
        for fields, value, level in (
            ({"status": "sleeping"}, "Sleeping", "ok"),
            ({"status": "offline", "expected_offline": True}, "Sleeping", "ok"),
            ({"status": "offline"}, "Offline", "crit"),
            ({"status": "online", "expected_offline": True}, "Online", "ok"),
            ({"status": "online", "disk_pct": 85}, "Needs attention", "warn"),
            ({"status": "online", "disk_pct": 92}, "Needs attention", "crit"),
            ({"status": "online", "security_upgradable_count": 2}, "Needs attention", "warn"),
            ({"status": "online", "failed_units": 1}, "Needs attention", "warn"),
            ({"status": "online", "needs_attention": True}, "Needs attention", "warn"),
            ({}, "Unknown", "unknown"),
        ):
            with self.subTest(fields=fields):
                tile, = self.tiles({"name": "worker", **fields})
                self.assertEqual((tile["group"], tile["value"], tile["level"]), ("other", value, level))

    def test_freshness_never_stale_green(self):
        for age, stale in ((1800, False), (1801, True), (-300, False), (-301, True)):
            stamp = dt.datetime.fromtimestamp(NOW - age, dt.timezone.utc).isoformat()
            for status in ("online", "sleeping", "offline"):
                tile, = self.tiles({"name": "worker", "status": status}, stamp=stamp)
                self.assertEqual(tile["stale"], stale)
                if stale:
                    self.assertEqual(tile["level"], "unknown")
        for stamp in (None, "invalid", "2026-01-01T00:00:00", "2026-01-01T00:00:00+01:00"):
            tile, = self.tiles({"name": "worker", "status": "online"}, stamp=stamp)
            self.assertTrue(tile["stale"])
            self.assertEqual(tile["level"], "unknown")

    def test_local_update_precedence_and_presence(self):
        self.assertEqual(self.tiles({"name": "host", "is_local": True}), [])
        for fields, value, level in (
            ({"upgradable_count": 0, "security_upgradable_count": 0}, "Up to date", "ok"),
            ({"upgradable_count": 4, "security_upgradable_count": 0}, "4 updates", "ok"),
            ({"upgradable_count": 4, "failed_units": 1}, "1 failed units", "warn"),
            ({"failed_units": 1, "security_upgradable_count": 2}, "2 security", "warn"),
            ({"security_upgradable_count": 2, "reboot_required": True}, "Reboot needed", "warn"),
        ):
            tile, = self.tiles({"name": "host", "is_local": True, **fields})
            self.assertEqual((tile["group"], tile["label"], tile["value"], tile["level"]),
                             ("host", "Updates", value, level))
        tile, = self.tiles({"name": "host", "is_local": True, "upgradable_count": 0}, stamp=None)
        self.assertEqual(tile["level"], "unknown")

    def test_details_actions_and_bounds(self):
        box = {"name": "worker", "status": "online", "role": "Backups", "disk_pct": 81,
               "disk_free_gb": 8.4, "mem_pct": 50, "upgradable_count": 5,
               "security_upgradable_count": 2, "reboot_required": True, "failed_units": 1}
        tile, = self.tiles(box, system_owner="ops", pulse=[{"owner": "product"}])
        self.assertEqual(tile["detail"], "2 security updates · reboot pending · 1 failed units")
        self.assertEqual(len(tile["more"]), 4)
        self.assertEqual(tile["action"], {"kind": "steer", "label": "Review box", "owner": "ops",
                                          "prefill": "Check status and pending updates for worker."})
        for snap in ({}, {"pulse": [{"owner": "invalid owner"}]}):
            tile, = self.tiles(box, **snap)
            self.assertIsNone(tile["action"])
        tile, = self.tiles(box, stamp=None, system_owner="ops")
        self.assertIsNone(tile["action"])
        local, = self.tiles({**box, "is_local": True, "running_kernel": "6.1", "pending_kernel": "6.2"})
        self.assertIn("Kernel: 6.1 → 6.2", local["more"])

    def test_box_action_requires_explicit_system_owner(self):
        box = {"name": "worker", "status": "offline"}
        rows = {key: [{"owner": "product"}] for key in ("pulse", "fleet", "routines")}
        for owner in (None, "", "invalid owner", 1):
            with self.subTest(owner=owner):
                tile, = self.tiles(box, system_owner=owner, **rows)
                self.assertIsNone(tile["action"])
        tile, = self.tiles(box, **rows)
        self.assertIsNone(tile["action"])
        tile, = self.tiles(box, system_owner="ops", **rows)
        self.assertEqual(tile["action"]["owner"], "ops")
        self.assertEqual(tile["action"]["label"], "Review box")

    def test_local_update_action_targets_explicit_system_owner(self):
        box = {"name": "host", "is_local": True, "reboot_required": True,
               "security_upgradable_count": 2}
        tile, = self.tiles(box, system_owner="ops")
        self.assertEqual(tile["action"], {
            "kind": "steer", "label": "Plan update", "owner": "ops",
            "prefill": "Review pending updates and reboot plan for host (2 security updates · reboot pending).",
        })

    def test_local_update_action_never_falls_back_to_business_owner(self):
        box = {"name": "host", "is_local": True, "reboot_required": True}
        rows = {key: [{"owner": "product"}] for key in ("pulse", "fleet", "routines")}
        for snap in ({}, {"system_owner": None}, {"system_owner": ""},
                     {"system_owner": "invalid owner"}, {"system_owner": 1}):
            with self.subTest(snap=snap):
                tile, = self.tiles(box, **rows, **snap)
                self.assertIsNone(tile["action"])

    def test_local_update_action_requires_fresh_warning(self):
        base = {"name": "host", "is_local": True}
        for fields, stamp, level in (
            ({"upgradable_count": 0, "security_upgradable_count": 0}, STAMP, "ok"),
            ({"reboot_required": False}, STAMP, "unknown"),
            ({"reboot_required": True}, None, "unknown"),
            ({"reboot_required": True},
             dt.datetime.fromtimestamp(NOW - 1801, dt.timezone.utc).isoformat(), "unknown"),
        ):
            with self.subTest(fields=fields, stamp=stamp):
                tile, = self.tiles({**base, **fields}, stamp=stamp, system_owner="ops")
                self.assertEqual(tile["level"], level)
                self.assertIsNone(tile["action"])

    def test_local_patch_status_requires_measured_counts(self):
        base = {"name": "host", "is_local": True, "reboot_required": False, "failed_units": 0}
        tile, = self.tiles({**base, "upgradable_count": None, "security_upgradable_count": None})
        self.assertEqual((tile["value"], tile["level"], tile["detail"]),
                         ("Unknown", "unknown", "Patch status unavailable"))
        for updates, security, value, level, detail, count in (
            (0, None, "Unknown", "unknown", "Patch status incomplete", "0 updates"),
            (None, 0, "Unknown", "unknown", "Patch status incomplete", "0 security"),
            (5, None, "Unknown", "unknown", "Patch status incomplete", "5 updates"),
            (None, 2, "2 security", "warn", "2 security updates", "2 security"),
            (0, 0, "Up to date", "ok", "No security updates", "0 updates · 0 security"),
            (5, 0, "5 updates", "ok", "No security updates", "5 updates · 0 security"),
        ):
            with self.subTest(updates=updates, security=security):
                tile, = self.tiles({**base, "upgradable_count": updates,
                                    "security_upgradable_count": security})
                self.assertEqual((tile["value"], tile["level"], tile["detail"]),
                                 (value, level, detail))
                self.assertIn(count, tile["more"])
        tile, = self.tiles({**base, "upgradable_count": 0, "security_upgradable_count": 0,
                            "failed_units": None})
        self.assertTrue(any("Unit status unavailable" in line for line in tile["more"]))

    def test_system_snapshot_attaches_fresh_boxes(self):
        import system_status

        base = {"machine": {"ram": {"avail_gb": 8}, "swap": {"used_pct": 0}, "disks": []},
                "fleet": [], "pulse": [], "pools": [], "incident_watch": {"status": "ok"}}
        boxes = payload({"name": "worker", "status": "online"})
        with patch.object(system_status, "_collect_system_snapshot", return_value=base), \
                patch.object(system_status, "load_boxes_state", return_value=boxes) as load:
            result = system_status.collect_snapshot(db_path=None, probe_agents=False)
        load.assert_called_once_with()
        self.assertEqual(result["boxes"], boxes)
        self.assertEqual(result["machine"], base["machine"])
        self.assertNotIn("boxes", base)
        self.assertEqual(result["system_owner"], system_status._STEER_CFG.get("system_owner"))
        self.assertNotIn("system_owner", base)

    def test_system_owner_requires_explicit_server_config(self):
        import steer_config
        import system_status

        raw = {"workspaces": [{"id": "product", "letter": "P", "kind": "workspace"}]}
        base = {"machine": {"ram": {"avail_gb": 8}, "swap": {"used_pct": 0}, "disks": []},
                "fleet": [], "pulse": [{"owner": "product"}], "pools": [],
                "incident_watch": {"status": "ok"}}
        boxes = payload({"name": "worker", "status": "offline"})
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                cfg = steer_config.validate_config({**raw, **({"local_owner": "product"} if explicit else {})})
                with patch.object(system_status, "_STEER_CFG", cfg), \
                        patch.object(system_status, "_collect_system_snapshot", return_value=base), \
                        patch.object(system_status, "load_boxes_state", return_value=boxes):
                    result = system_status.collect_snapshot(db_path=None, probe_agents=False)
                tile, = [t for t in build_tiles(result, now=NOW) if t["id"].startswith("box-")]
                if explicit:
                    self.assertEqual(tile["action"]["owner"], "product")
                else:
                    self.assertIsNone(result["system_owner"])
                    self.assertIsNone(tile["action"])

    def test_missing_state_is_additive(self):
        self.assertFalse(any(t["group"] == "other" for t in build_tiles({}, now=NOW)))


if __name__ == "__main__":
    unittest.main()
