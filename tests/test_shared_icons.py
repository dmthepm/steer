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
    "chevron-right", "chevron-down", "terminal", "playbook", "image", "zoom-in",
    "thumbs-up", "thumbs-down", "trash", "bell", "x",
    "provider-claude", "provider-codex", "provider-agy", "provider-jev", "provider-gemini",
    "link-instagram", "link-facebook",
])
# The five intent shapes are their own family: a 24-unit grid with a 2.1 stroke, the same bodies as
# steer_core.js INTENT_ICONS (so the PWA's inline SVG and Herdr's icon files draw one shape).
INTENT_ICONS = sorted(["intent-freshness", "intent-visual", "intent-second-opinion", "intent-stress-test", "intent-steer"])


class SharedIconsAndTokensTests(unittest.TestCase):
    def test_canonical_icon_kit_geometry_and_safety(self) -> None:
        actual = sorted(p.stem for p in SHARED_ICONS.glob("*.svg"))
        self.assertEqual(actual, sorted(REQUIRED_ICONS + INTENT_ICONS))
        for name in REQUIRED_ICONS + INTENT_ICONS:
            raw = (SHARED_ICONS / f"{name}.svg").read_text(encoding="utf-8")
            grid, stroke = ("24", "2.1") if name in INTENT_ICONS else ("16", "1.75")
            self.assertIn(f'viewBox="0 0 {grid} {grid}"', raw, f"{name}.svg wrong viewBox")
            self.assertIn('stroke="currentColor"', raw, f"{name}.svg missing currentColor")
            self.assertIn(f'stroke-width="{stroke}"', raw, f"{name}.svg wrong stroke-width")
            self.assertNotRegex(raw, r"#[0-9a-fA-F]{3,6}\b", f"{name}.svg must stay mono")
            self.assertNotIn("<script", raw.lower(), f"{name}.svg must not contain script")
            self.assertNotIn("<foreignobject", raw.lower(), f"{name}.svg must not contain foreignObject")
            self.assertNotIn("http://www.w3.org/1999/xlink", raw.lower())
            self.assertNotRegex(raw, r"\bon[a-z]+\s*=", f"{name}.svg must not contain event handlers")

    def test_intent_icon_files_match_the_core_shapes(self) -> None:
        core = (ROOT / "shared" / "steer_core.js").read_text(encoding="utf-8")
        block = re.search(r"export const INTENT_ICONS = Object\.freeze\(lookupTable\(\{(.*?)\}\)\);", core, re.S)
        self.assertIsNotNone(block)
        bodies = dict(re.findall(r"^\s*([a-z_]+): '([^']+)',$", block.group(1), re.M))
        self.assertEqual(sorted(f"intent-{k.replace('_', '-')}" for k in bodies), INTENT_ICONS)
        for key, body in bodies.items():
            raw = (SHARED_ICONS / f"intent-{key.replace('_', '-')}.svg").read_text(encoding="utf-8")
            self.assertIn(f'stroke-linejoin="round">{body}</svg>', raw, f"intent-{key} drifted from INTENT_ICONS")

    def test_link_marks_match_the_pwa_inline_shapes(self) -> None:
        helpers = (ROOT / "static" / "js" / "ui_helpers.js").read_text(encoding="utf-8")
        for const, name in (("IG_ICON", "link-instagram"), ("FB_ICON", "link-facebook")):
            inline = re.search(rf"^const {const} = `<svg [^>]*>(.*)</svg>`;$", helpers, re.M)
            self.assertIsNotNone(inline, const)
            raw = (SHARED_ICONS / f"{name}.svg").read_text(encoding="utf-8")
            self.assertIn(f'stroke-linejoin="round">{inline.group(1)}</svg>', raw, f"{name} drifted from {const}")
            self.assertNotRegex(raw.replace("http://www.w3.org/2000/svg", ""), r"https?:|href|url\(", name)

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

        # Validate 3 themes (5 resolved palettes) + 4 primitives present in design-tokens.json
        self.assertEqual(set(tokens["themes"]), {"dither-dark", "dither-light", "kyoto", "paper-dark", "paper-light"})
        for prim_key in ("decision", "action", "alert", "fyi"):
            self.assertIn(prim_key, tokens["primitives"])


if __name__ == "__main__":
    unittest.main()
