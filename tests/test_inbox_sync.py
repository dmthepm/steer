#!/usr/bin/env python3
"""Per-workspace steer-cards.json snapshots carry the operator's non-secret active theme palette."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import inbox_sync
import steer_config


class SnapshotOperatorThemeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.snap_base = self.root / "snaps"
        self.snap_base.mkdir(mode=0o755)
        local = steer_config.get_config()["local_owner"]
        self.businesses = [k for k in desk_d.OWNERS if k != local and inbox_sync.SNAPSHOT_BUSINESS_RE.fullmatch(k)]
        self.assertTrue(self.businesses)
        for biz in self.businesses:
            (self.snap_base / biz).mkdir(mode=0o750)
        self.daemon = desk_d.DeskDaemon(self.root / "desk.db")
        self.addCleanup(self.daemon.close)

    def _snap(self, biz: str) -> dict:
        return json.loads((self.snap_base / biz / inbox_sync.SNAPSHOT_FILENAME).read_text(encoding="utf-8"))

    def test_every_workspace_snapshot_includes_resolved_operator_theme(self) -> None:
        inbox_sync.export_business_card_snapshots(self.daemon, self.snap_base)
        for biz in self.businesses:
            self.assertEqual(self._snap(biz)["operator_theme"], desk_d.resolve_operator_theme("classic", "dark"))
        self.daemon.set_operator_theme("ceramic", "light")
        inbox_sync.export_business_card_snapshots(self.daemon, self.snap_base)
        for biz in self.businesses:
            ot = self._snap(biz)["operator_theme"]
            self.assertEqual((ot["theme"], ot["scheme"], ot["resolved"]), ("ceramic", "dark", "ceramic"))

    def test_operator_theme_block_is_palette_metadata_only(self) -> None:
        self.daemon.set_operator_theme("paper")
        inbox_sync.export_business_card_snapshots(self.daemon, self.snap_base)
        ot = self._snap(self.businesses[0])["operator_theme"]
        self.assertEqual(set(ot), {"theme", "scheme", "resolved", "tokens"})
        for k, v in ot["tokens"].items():
            self.assertTrue(desk_d.THEME_HEX_RE.fullmatch(v) or desk_d.THEME_RGBA_RE.fullmatch(v), (k, v))
        self.assertNotIn("updated_at", json.dumps(ot))


if __name__ == "__main__":
    unittest.main()
