#!/usr/bin/env python3
"""Canonical icon kit, byte-parity, zero-missing-icon, and design-token contract tests."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHARED_ICONS = ROOT / "shared" / "icons"
HERDR_MOD = ROOT / "herdr" / "steer" / "mods" / "steer"
HERDR_ICONS = HERDR_MOD / "icons"

REQUIRED_ICONS = sorted([
    "action-bolt", "decision-branch", "alert-triangle", "fyi-info",
    "snooze-clock", "snooze-moon", "dump-plus", "check", "copy",
    "external-link", "bookmark", "refresh", "undo", "gear",
    "chevron-right", "chevron-down", "terminal", "image", "zoom-in",
    "thumbs-up", "thumbs-down", "trash", "bell", "x",
    "provider-claude", "provider-codex", "provider-agy", "provider-jev",
])


class SharedIconsAndTokensTests(unittest.TestCase):
    def test_canonical_icon_kit_geometry_and_safety(self) -> None:
        actual = sorted(p.stem for p in SHARED_ICONS.glob("*.svg"))
        self.assertEqual(actual, REQUIRED_ICONS)
        for name in REQUIRED_ICONS:
            raw = (SHARED_ICONS / f"{name}.svg").read_text(encoding="utf-8")
            self.assertIn('viewBox="0 0 16 16"', raw, f"{name}.svg wrong viewBox")
            self.assertIn('stroke="currentColor"', raw, f"{name}.svg missing currentColor")
            self.assertIn('stroke-width="1.75"', raw, f"{name}.svg wrong stroke-width")
            self.assertNotIn("<script", raw.lower(), f"{name}.svg must not contain script")
            self.assertNotIn("<foreignobject", raw.lower(), f"{name}.svg must not contain foreignObject")
            self.assertNotIn("http://www.w3.org/1999/xlink", raw.lower())
            self.assertNotRegex(raw, r"\bon[a-z]+\s*=", f"{name}.svg must not contain event handlers")

    def test_byte_parity_between_shared_and_herdr_mod(self) -> None:
        shared_names = sorted(p.name for p in SHARED_ICONS.glob("*.svg"))
        herdr_names = sorted(p.name for p in HERDR_ICONS.glob("*.svg"))
        self.assertEqual(herdr_names, shared_names, "Herdr mod icons drifted from shared/icons/")
        for fname in shared_names:
            self.assertEqual(
                (HERDR_ICONS / fname).read_bytes(),
                (SHARED_ICONS / fname).read_bytes(),
                f"Byte mismatch on {fname} between shared/icons/ and herdr/steer/mods/steer/icons/",
            )
        self.assertEqual(
            (HERDR_MOD / "steer_core.js").read_bytes(),
            (ROOT / "shared" / "steer_core.js").read_bytes(),
            "herdr/steer/mods/steer/steer_core.js drifted from shared/steer_core.js",
        )

    def test_zero_missing_icons_referenced_in_code_and_tokens(self) -> None:
        available = {p.stem for p in SHARED_ICONS.glob("*.svg")}
        missing = []
        icon_call_re = re.compile(r'iconEl\(\s*["\']([a-z0-9-]+)["\']|\bicon:\s*["\']([a-z0-9-]+)["\']')
        for js_file in sorted(HERDR_MOD.glob("*.js")):
            txt = js_file.read_text(encoding="utf-8")
            for m in icon_call_re.finditer(txt):
                name = m.group(1) or m.group(2)
                if name and name not in available:
                    missing.append(f"{js_file.name}: missing icon {name!r}")

        tokens = json.loads((ROOT / "shared" / "design-tokens.json").read_text(encoding="utf-8"))
        for prim_name, prim in tokens["primitives"].items():
            icon_name = prim.get("icon")
            if icon_name and icon_name not in available:
                missing.append(f"design-tokens.json primitive {prim_name}: missing icon {icon_name!r}")
        self.assertEqual(missing, [], "Referenced icons missing from shared/icons/:\n" + "\n".join(missing))

        # Validate 6 themes (8 resolved palettes) + 4 primitives present in design-tokens.json
        for theme_key in ("classic-dark", "classic-light", "forest", "kyoto", "paper", "ceramic", "dither-dark", "dither-light"):
            self.assertIn(theme_key, tokens["themes"])
        for prim_key in ("decision", "action", "alert", "fyi"):
            self.assertIn(prim_key, tokens["primitives"])


if __name__ == "__main__":
    unittest.main()
