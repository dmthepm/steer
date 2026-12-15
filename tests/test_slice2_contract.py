#!/usr/bin/env python3
"""Slice 2: /api/recent kind filters, steer_bus mirrors, and the Steer layout / keys contract."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_views
import desk_d

HERDR = ROOT / "herdr" / "steer"
MODS = HERDR / "mods"


def _walk(node):
    yield node
    for c in node.get("children", []) or []:
        yield from _walk(c)


class RecentKindFilterTests(unittest.TestCase):
    def test_all_decisions_actions_alerts_dumps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                q = d.create_item(owner="product", target_agent="product-orchestrator", kind="question",
                                  subject="Ship?", body="b", options=[{"key": "A", "label": "Yes"}])
                a = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="action",
                                  subject="Rotate key", body="b", action_meta={"steps": ["one"]})
                n = d.create_item(owner="ops", target_agent="ops-orchestrator", kind="notice",
                                  subject="Alert: error spike", body="b")
                codes = {it["code"] for it in (q, a, n)}
                d.conn.execute("UPDATE items SET status='answered', resolved_at='2026-01-01T00:00:00Z' WHERE code IN (?,?,?)",
                               tuple(codes))
                d.conn.execute("UPDATE items SET alert_key='sentry:demo-1' WHERE code=?", (n["code"],))
                d.conn.commit()

                def got(kind):
                    out = deck_views.query_recent_activity(d, kind=kind)
                    return {r["code"] for r in out["items"]}

                self.assertEqual(got(None), codes)
                self.assertEqual(got("decisions"), codes)
                self.assertEqual(got("actions"), {a["code"]})
                self.assertEqual(got("alerts"), {n["code"]})
                self.assertEqual(got("dumps"), set())
                with self.assertRaises(ValueError):
                    deck_views.query_recent_activity(d, kind="1 OR 1=1")
            finally:
                d.close()


class Slice2MirrorAndLayoutTests(unittest.TestCase):
    def test_steer_bus_is_byte_identical_everywhere(self) -> None:
        src = (ROOT / "shared" / "steer_bus.js").read_bytes()
        for mod in ("steer", "steer-tabs"):
            self.assertEqual((MODS / mod / "steer_bus.js").read_bytes(), src, f"{mod}/steer_bus.js drifted")
        self.assertFalse((MODS / "steer-side").exists(), "mods/steer-side is retired in favor of native sheet-side")

    def test_extra_mods_import_only_local_or_host_modules(self) -> None:
        allowed = {"gpui-kit", "gpui-base", "herdr"}
        for mod in ("steer-tabs",):
            for js in (MODS / mod).glob("*.js"):
                for spec in re.findall(r'^import[^;]*?from\s+"([^"]+)"', js.read_text(encoding="utf-8"), re.M):
                    self.assertTrue(spec in allowed or spec.startswith("./"), f"{js.name}: bad import {spec}")
            meta = json.loads((MODS / mod / "mod.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["place"], "none")

    def test_layout_tree_matches_brief(self) -> None:
        tree = json.loads((HERDR / "layouts" / "steer.json").read_text(encoding="utf-8"))
        self.assertEqual(tree["title"], "Steer")
        self.assertEqual(tree["preview"], "layouts/steer.svg")
        self.assertEqual(tree["titlebar"], "none")
        self.assertEqual(tree["link_handlers"], ["steer"])
        self.assertTrue((HERDR / "layouts" / "steer.svg").is_file())
        for opt in ("pane_gaps", "sidebar_button", "space_marks", "helpers", "triage_terminal_peek", "steer_text_size"):
            self.assertIn(opt, tree["options"])
        # Option A (HS812): peek is applied by the stage planner, never a static set (it would hide Terminals too).
        self.assertNotIn("set", tree["options"]["triage_terminal_peek"])
        nodes = {n["id"]: n for n in _walk(tree)}
        self.assertEqual(len(nodes), sum(1 for _ in _walk(tree)), "ids must be unique")
        self.assertEqual(nodes["sidebar"]["size"], {"px": 268})
        self.assertEqual(nodes["tabs"]["size"], {"px": 46})
        self.assertEqual(nodes["tabs"]["content"], {"mod": "steer-tabs"})
        self.assertTrue(nodes["tabs"]["window_drag"])
        self.assertEqual(nodes["sheet"]["corners"], {"radii": [11, 11, 11, 11], "outside": "chrome"})
        # No stage stack: Mission (hidden = Terminals) sits beside the always-mounted terminals row,
        # which holds the layout's only { "tab": "active" } block, so tabs stay live in Deck.
        self.assertNotIn("stage", nodes)
        self.assertNotIn("triage", nodes)
        self.assertNotIn("triage-agent", nodes)
        self.assertEqual([c["id"] for c in nodes["sheet"]["children"]], ["triage-steer", "terminals"])
        self.assertEqual([c["id"] for c in nodes["terminals"]["children"]], ["main", "panel"])
        self.assertEqual([n["id"] for n in nodes.values() if n.get("content", {}).get("tab") == "active"], ["main"])
        self.assertNotIn("hidden", nodes["terminals"])
        self.assertEqual(nodes["main"]["content"]["tab"], "active")
        self.assertIn("pane", nodes["main"]["content"])
        self.assertEqual(nodes["main"]["content"]["pane"]["header"]["content"], {"mod": "sheet-pane"})
        self.assertEqual(nodes["panel"]["size"], {"px": 380})
        self.assertTrue(nodes["panel"]["hidden"])
        self.assertEqual([c["id"] for c in nodes["panel-body"]["children"]], ["files", "changes", "steer-drawer"])
        self.assertEqual(nodes["steer-drawer"]["content"], {"mod": "steer", "props": {"role": "drawer", "bare": True}})
        self.assertNotEqual(nodes["sheet"].get("resizable"), False)
        self.assertEqual(nodes["triage-steer"]["size"], {"weight": 3})
        self.assertEqual(nodes["triage-steer"]["min"], 320)
        self.assertIs(nodes["triage-steer"]["hidden"], True)
        self.assertEqual(nodes["triage-steer"]["content"], {"mod": "steer", "props": {"role": "mission"}})
        self.assertEqual(nodes["terminals"]["size"], {"weight": 2})
        self.assertEqual(nodes["terminals"]["min"], 340)
        for part in ("top", "spaces", "agents", "foot"):
            self.assertTrue(any(n.get("content", {}).get("mod") == "sheet-side" and n["content"]["props"]["part"] == part
                                for n in nodes.values()), f"missing native sheet-side part={part}")

    def test_keys_snippet(self) -> None:
        keys = json.loads((HERDR / "keys.json").read_text(encoding="utf-8"))
        for k, cmd in {"ctrl-shift-s": "toggle_mode", "ctrl-shift-d": "open_dump",
                       "ctrl-shift-i": "toggle_drawer", "ctrl-shift-y": "open_system"}.items():
            self.assertEqual(keys["global"][k], f"steer.{cmd}")
            self.assertEqual(keys["layout:steer"][k], f"steer-tabs.{cmd}")
        ms = keys["mod:steer"]
        self.assertEqual(ms, {"shift-enter": "steer.coding", "escape": "steer.back"})
        for k in ms:
            # Bare printable keys (a-z, 0-9, space, tab) MUST NEVER be bound in keys.json mod:steer,
            # because Herdr intercepts them before GPUI Input/Textarea receives keystrokes.
            self.assertIsNone(re.fullmatch(r"[a-z0-9]|space|tab", k, re.I), f"bare printable key {k!r} in mod:steer breaks typing")
            self.assertTrue(ms[k].startswith("steer."))
        mod = json.loads((MODS / "steer" / "mod.json").read_text(encoding="utf-8"))
        self.assertEqual(mod["link_handlers"], [{"kind": "url", "pattern": "[?&]card=[A-Z]{1,3}[1-9][0-9]{0,4}"}])
        tabs = json.loads((MODS / "steer-tabs" / "mod.json").read_text(encoding="utf-8"))
        titles = [e["title"] for e in mod["palette"] + tabs["palette"]]
        self.assertEqual(len(titles), len(set(titles)), "duplicate palette titles")
        for e in mod["palette"]:
            self.assertNotIn(e["command"], ("steer.toggle_mode", "steer.open_dump", "steer.toggle_drawer", "steer.open_system"))


if __name__ == "__main__":
    unittest.main()
