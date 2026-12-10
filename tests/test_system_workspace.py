#!/usr/bin/env python3
"""System workspace: `kind` resolution, letter-prefixed card codes, and alias-aware history filters."""

from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_views
import desk_d
import steer_config


def _cfg(workspaces, **extra):
    return {"schema": "steer-config.v1", "workspaces": workspaces, **extra}


OPS = {"id": "ops", "label": "Ops", "letter": "O", "aliases": ["ops", "infra", "platform"]}
PRODUCT = {"id": "product", "label": "Product", "letter": "P", "aliases": ["product", "app"]}


class WorkspaceKindTests(unittest.TestCase):
    def kinds(self, cfg):
        return {w["id"]: w["kind"] for w in cfg["workspaces"]}

    def test_local_owner_derives_system_with_two_or_more_workspaces(self) -> None:
        cfg = steer_config.validate_config(_cfg([copy.deepcopy(OPS), copy.deepcopy(PRODUCT)], local_owner="ops"))
        self.assertEqual(self.kinds(cfg), {"ops": "system", "product": "workspace"})
        # An explicit label is kept: the starter config shows ">_ Ops", not "System".
        self.assertEqual(cfg["workspaces"][0]["label"], "Ops")

    def test_starter_config_marks_ops_as_system(self) -> None:
        cfg = steer_config.load_steer_config(use_starter_only=True)
        self.assertEqual(self.kinds(cfg), {"ops": "system", "product": "workspace", "personal": "workspace"})

    def test_single_workspace_never_gets_a_system_slot(self) -> None:
        cfg = steer_config.validate_config(_cfg([copy.deepcopy(OPS)], local_owner="ops"))
        self.assertEqual(self.kinds(cfg), {"ops": "workspace"})

    def test_explicit_kind_wins_over_derivation(self) -> None:
        ops = dict(OPS, kind="workspace")
        cfg = steer_config.validate_config(_cfg([ops, copy.deepcopy(PRODUCT)], local_owner="ops"))
        self.assertEqual(self.kinds(cfg), {"ops": "workspace", "product": "workspace"})
        prod = dict(PRODUCT, kind="system")
        cfg = steer_config.validate_config(_cfg([ops, prod], local_owner="ops"))
        self.assertEqual(self.kinds(cfg), {"ops": "workspace", "product": "system"})

    def test_two_system_workspaces_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "at most one workspace"):
            steer_config.validate_config(_cfg([dict(OPS, kind="system"), dict(PRODUCT, kind="system")]))
        # Derived + explicit also collide.
        with self.assertRaisesRegex(ValueError, "at most one workspace"):
            steer_config.validate_config(_cfg([copy.deepcopy(OPS), dict(PRODUCT, kind="system")], local_owner="ops"))

    def test_invalid_kind_is_rejected(self) -> None:
        for bad in ("host", "", 3, ["system"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                steer_config.validate_config(_cfg([dict(OPS, kind=bad), copy.deepcopy(PRODUCT)]))

    def test_label_defaults_to_system_only_for_kind_system(self) -> None:
        ops = {k: v for k, v in OPS.items() if k != "label"}
        cfg = steer_config.validate_config(_cfg([dict(ops, kind="system"), copy.deepcopy(PRODUCT)]))
        self.assertEqual(cfg["workspaces"][0]["label"], "System")
        cfg = steer_config.validate_config(_cfg([copy.deepcopy(ops), copy.deepcopy(PRODUCT)], local_owner="ops"))
        self.assertEqual(cfg["workspaces"][0]["label"], "Ops", "derived kind keeps the id-based default label")

    def test_letter_stays_required_for_the_system_workspace(self) -> None:
        ops = {k: v for k, v in OPS.items() if k != "letter"}
        with self.assertRaisesRegex(ValueError, "invalid workspace letter"):
            steer_config.validate_config(_cfg([dict(ops, kind="system"), copy.deepcopy(PRODUCT)]))
        cfg = steer_config.validate_config(_cfg([dict(OPS, kind="system"), copy.deepcopy(PRODUCT)]))
        self.assertEqual(steer_config.owners_table(cfg)["ops"][0], "O", "the card-code prefix letter is unchanged")

    def test_client_config_emits_kind(self) -> None:
        cfg = steer_config.validate_config(_cfg([copy.deepcopy(OPS), copy.deepcopy(PRODUCT)], local_owner="ops"))
        pub = steer_config.client_config_payload(cfg)
        self.assertEqual([(w["id"], w["kind"], w["letter"]) for w in pub["workspaces"]],
                         [("ops", "system", "O"), ("product", "workspace", "P")])


class SystemCardCodeAndHistoryTests(unittest.TestCase):
    def test_system_card_codes_keep_the_letter_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                it = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice", subject="s", body="b")
                self.assertTrue(it["code"].startswith(desk_d.OWNERS["ops"][0]), it["code"])
            finally:
                d.close()

    def test_recent_owner_filter_takes_a_configured_id_exactly_and_no_alias(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                a = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice", subject="a", body="b")
                b = d.create_item(owner="product", target_agent="product-orchestrator", kind="notice", subject="b", body="b")
                d.conn.execute("UPDATE items SET status='answered', resolved_at='2026-01-01T00:00:00Z' WHERE code IN (?,?)",
                               (a["code"], b["code"]))
                d.conn.commit()

                def got(owner):
                    return {r["code"] for r in deck_views.query_recent_activity(d, owner=owner)["items"]}

                self.assertEqual(got("ops"), {a["code"]})
                self.assertEqual(got("product"), {b["code"]})
                # D422 r6: the filter is a structured owner, so it is an id of today's config, exactly. An alias
                # (infra, platform, app) is typed text and names no workspace here; nor does another case or a
                # stray space (r5). This test used to pin the alias lookup that routed owner=infra to ops.
                for bad in ("infra", "platform", "app", "nope", "ops' OR 1=1", "__proto__", " PLATFORM ", "Ops", "OPS", " ops"):
                    with self.subTest(bad=bad), self.assertRaises(ValueError):
                        deck_views.query_recent_activity(d, owner=bad)
            finally:
                d.close()


if __name__ == "__main__":
    unittest.main()
