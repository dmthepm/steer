"""Tests that Web Push notification titles use configured workspace labels."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import inbox_sync
import steer_cli
import steer_config
import webpush


class PushWorkspaceLabelTests(unittest.TestCase):
    def test_steer_config_workspace_label_prefers_configured_label(self) -> None:
        cfg = {
            "workspaces": [
                {"id": "northstar", "label": "North Star"},
                {"id": "ops", "label": "System"},
                {"id": "westcoast", "label": "WestCoast"},
            ]
        }
        self.assertEqual(steer_config.workspace_label("northstar", cfg), "North Star")
        self.assertEqual(steer_config.workspace_label("NORTHSTAR", cfg), "North Star")
        self.assertEqual(steer_config.workspace_label("ops", cfg), "System")
        self.assertEqual(steer_config.workspace_label("westcoast", cfg), "WestCoast")
        self.assertEqual(steer_config.workspace_label("new-team", cfg), "New Team")
        self.assertEqual(steer_config.workspace_label("", cfg), "")

    def test_push_new_local_card_uses_configured_workspace_label(self) -> None:
        cfg = {"workspaces": [{"id": "northstar", "label": "North Star"}, {"id": "ops", "label": "System"}]}
        with tempfile.TemporaryDirectory() as tmp:
            daemon = desk_d.DeskDaemon(db_path=Path(tmp) / "desk.db")
            self.addCleanup(daemon.close)
            captured = []
            with mock.patch.object(steer_config, "get_config", return_value=cfg), \
                    mock.patch.object(webpush, "CRYPTO_AVAILABLE", True), \
                    mock.patch.object(webpush, "notify_all", side_effect=lambda conn, title, body, **kw: captured.append((title, body, kw)) or {"sent": 1}):
                steer_cli.push_new_local_card(daemon, code="NS1", owner="northstar", subject="Release order")
                steer_cli.push_new_local_card(daemon, code="OS1", owner="ops", subject="Server healthy")
            self.assertEqual([c[0] for c in captured], ["North Star", "System"])

    def test_inbox_sync_run_tick_uses_configured_workspace_label_for_pushes(self) -> None:
        own = desk_d.LOCAL_OWNER
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "desk.db"
            daemon = desk_d.DeskDaemon(db_path=db_path)
            try:
                daemon.create_item(
                    owner=own,
                    subject="Approve print batch",
                    body="Two orders need release.",
                    kind="question",
                    options=[{"key": "A", "label": "Release"}, {"key": "B", "label": "Hold"}],
                )
            finally:
                daemon.close()
            # Re-open fresh tick that wakes a snoozed card so inbox_sync formats its push title
            daemon = desk_d.DeskDaemon(db_path=db_path)
            try:
                code = daemon.conn.execute("SELECT code FROM items WHERE owner=?", (own,)).fetchone()[0]
                daemon.conn.execute(
                    "UPDATE items SET status='open', snoozed_until='2020-01-01T00:00:00Z' WHERE code=?",
                    (code,),
                )
                daemon.conn.commit()
            finally:
                daemon.close()

            captured = []
            with mock.patch.dict(desk_d.WORKSPACE_LABELS, {own: "North Star"}, clear=False), \
                    mock.patch.object(webpush, "notify_all", side_effect=lambda conn, title, body, **kw: captured.append((title, body)) or {"sent": 1, "pruned": 0, "failed": 0}):
                inbox_sync.run_tick(db_path=db_path, inbox_dir=Path(tmp) / "inbox")
            self.assertTrue(captured, "expected push notification for woken card")
            self.assertEqual(captured[0][0], "Back on deck · North Star")

    def test_humanize_alert_role_empty_role_uses_configured_workspace_label(self) -> None:
        with mock.patch.dict(desk_d.WORKSPACE_LABELS, {"northstar": "North Star"}, clear=False):
            self.assertEqual(desk_d.humanize_alert_role("", "northstar"), "North Star")
            self.assertEqual(desk_d.humanize_alert_role("northstar-orchestrator", "northstar"), "North Star Orchestrator")


if __name__ == "__main__":
    unittest.main()
