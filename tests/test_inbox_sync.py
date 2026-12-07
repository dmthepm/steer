#!/usr/bin/env python3
"""Per-workspace steer-cards.json snapshots carry the operator's non-secret active theme palette."""

from __future__ import annotations

import hashlib
import json
import os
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


class GateEnvelopeAutoDoneTests(unittest.TestCase):
    def test_ingested_and_rejected_desk_cards_auto_mark_done_without_touching_plain_messages(self) -> None:
        local = steer_config.get_config()["local_owner"]
        biz = next(k for k in desk_d.OWNERS if k != local)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox = root / "inbox"
            inbox.mkdir(mode=0o700)
            d = desk_d.DeskDaemon(root / "desk.db")
            try:
                # 1. Valid desk-card drop
                ok_dir = inbox / f"{biz}-101.d"
                ok_dir.mkdir(mode=0o700)
                ok_payload = json.dumps({
                    "kind": "notice",
                    "subject": "Build green",
                    "body": "All checks passed cleanly.",
                    "context": "## Details\n- Suite green",
                }).encode("utf-8")
                ok_file = ok_dir / "steer-card-ok.json"
                ok_file.write_bytes(ok_payload)
                ok_env = inbox / f"{biz}-101.json"
                ok_env.write_text(json.dumps({
                    "id": f"{biz}-101",
                    "business": biz,
                    "from": f"{biz}-orchestrator",
                    "text": "desk-card",
                    "file": {
                        "path": str(ok_file),
                        "size": len(ok_payload),
                        "sha256": hashlib.sha256(ok_payload).hexdigest(),
                    },
                }), encoding="utf-8")

                # 2. Rejected desk-card drop (bad JSON)
                bad_dir = inbox / f"{biz}-102.d"
                bad_dir.mkdir(mode=0o700)
                bad_payload = b"{not valid json"
                bad_file = bad_dir / "steer-card-bad.json"
                bad_file.write_bytes(bad_payload)
                bad_env = inbox / f"{biz}-102.json"
                bad_env.write_text(json.dumps({
                    "id": f"{biz}-102",
                    "business": biz,
                    "from": f"{biz}-orchestrator",
                    "text": "desk-card",
                    "file": {
                        "path": str(bad_file),
                        "size": len(bad_payload),
                        "sha256": hashlib.sha256(bad_payload).hexdigest(),
                    },
                }), encoding="utf-8")

                # 3. Non-desk-card business message MUST remain untouched (done not set)
                plain_env = inbox / f"{biz}-103.json"
                plain_env.write_text(json.dumps({
                    "id": f"{biz}-103",
                    "business": biz,
                    "from": f"{biz}-orchestrator",
                    "text": "Human message to platform orchestrator",
                }), encoding="utf-8")

                # 4. Symlink envelope MUST be refused by _mark_gate_envelope_done
                outside = root / "outside.json"
                outside.write_text(json.dumps({"text": "desk-card"}), encoding="utf-8")
                sym = inbox / f"{biz}-104.json"
                sym.symlink_to(outside)
                self.assertFalse(inbox_sync._mark_gate_envelope_done(sym, inbox.resolve()))
                self.assertNotIn("done", json.loads(outside.read_text(encoding="utf-8")))
                sym.unlink()

                rejected: list[dict] = []
                created = inbox_sync.ingest_business_card_drops(d, inbox, rejected_out=rejected)
                self.assertEqual(len(created), 1)
                self.assertEqual(len(rejected), 1)
                self.assertTrue(json.loads(ok_env.read_text(encoding="utf-8")).get("done"))
                self.assertTrue(json.loads(bad_env.read_text(encoding="utf-8")).get("done"))
                self.assertNotIn("done", json.loads(plain_env.read_text(encoding="utf-8")))

                # 5. Pre-ingested backlog reconciliation (already in meta inbox_card:* without done=true)
                #    is safely reconciled on the next tick and recorded in inbox_done:* without duplicating cards.
                legacy_env = inbox / f"{biz}-105.json"
                legacy_env.write_text(json.dumps({
                    "id": f"{biz}-105",
                    "business": biz,
                    "from": f"{biz}-orchestrator",
                    "text": "desk-card",
                }), encoding="utf-8")
                inbox_sync._mark_ingested(d.conn, f"inbox_card:{legacy_env.name}", "P99")
                created2 = inbox_sync.ingest_business_card_drops(d, inbox)
                self.assertEqual(created2, [])
                self.assertTrue(json.loads(legacy_env.read_text(encoding="utf-8")).get("done"))
                self.assertTrue(inbox_sync._already_ingested(d.conn, f"inbox_done:{legacy_env.name}"))

                # 6. Non-regular FIFO in inbox does not block (O_NONBLOCK) and cleanly returns False
                fifo = inbox / f"{biz}-106.json"
                os.mkfifo(fifo)
                self.assertFalse(inbox_sync._mark_gate_envelope_done(fifo, inbox.resolve()))
                fifo.unlink()
            finally:
                d.close()


if __name__ == "__main__":
    unittest.main()
