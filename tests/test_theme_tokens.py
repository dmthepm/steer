"""HS328: three curated themes (Dither default, Kyoto, Paper) and one palette source.

Pins four things the PWA and agent visuals must agree on:
  1. shared/design-tokens.json == steer_config's built-in palettes == the CSS each theme actually paints.
  2. WCAG AA for text tokens and 3:1 for UI marks in every resolved scheme (dither-dark/light, kyoto,
     paper-dark/light), measured on the CSS the operator sees.
  3. The layer contract: Dither is the tokens.css base, Kyoto and Paper declare every token they rely on.
  4. Retired keys (classic, forest, ceramic) migrate everywhere a saved preference can live.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d  # noqa: E402
import steer_config  # noqa: E402

CSS_DIR = ROOT / "static" / "css"
RESOLVED = {  # resolved key -> (data-theme, dark?)
    "dither-dark": ("dither", True),
    "dither-light": ("dither", False),
    "kyoto": ("kyoto", True),
    "paper-dark": ("paper", True),
    "paper-light": ("paper", False),
}
# design-tokens.json key -> CSS custom property.
PALETTE_CSS_VARS = {
    "bg": "--bg", "card": "--card", "surface": "--surface", "border": "--border", "ink": "--ink", "body": "--body",
    "muted": "--muted", "approve": "--approve", "action": "--action", "actionRail": "--action-rail",
    "actionInk": "--action-ink", "actionBg": "--action-bg", "actionBorder": "--action-border",
}
# The one documented exception: Dither's Approve button is solid ink, but visuals (--steer-accent) draw data in
# the violet --dither ink. Every other palette entry equals the CSS variable of the same role.
VISUAL_ACCENT_OVERRIDES = {"dither-dark": {"approve": "--dither"}, "dither-light": {"approve": "--dither"}}
# Tokens Kyoto and Paper may inherit from the Dither base: Dither-only ink, plus --opt-shadow whose base
# value (none) is what both themes always rendered.
BASE_ONLY_TOKENS = {"--dither", "--dither-tint", "--dither-field", "--on-dither", "--opt-shadow"}


def _strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def _blocks(text: str):
    """Yield (in_dark_media, selector, {custom-property: value}) for a flat variables-only stylesheet."""
    text = _strip_comments(text)
    dark = False
    for m in re.finditer(r"(@media[^{]*\{)|([^{}]+)\{([^{}]*)\}|(\})", text):
        if m.group(1):
            dark = "prefers-color-scheme: dark" in m.group(1)
        elif m.group(2) is not None:
            decls = {}
            for decl in re.split(r";(?![^(]*\))", m.group(3)):
                if ":" in decl:
                    prop, val = decl.split(":", 1)
                    decls[prop.strip()] = " ".join(val.split())
            yield dark, " ".join(m.group(2).split()), decls
        else:
            dark = False


def css_tokens(theme: str, dark: bool) -> dict:
    """The custom properties html[data-theme=<theme>] resolves to in the given OS scheme."""
    out: dict = {}
    layers = [(CSS_DIR / "tokens.css", ":root"), (CSS_DIR / "themes.css", f'html[data-theme="{theme}"]')]
    for path, selector in layers:
        blocks = list(_blocks(path.read_text(encoding="utf-8")))
        for want_dark in (False, True):
            if want_dark and not dark:
                continue
            for in_dark, sel, decls in blocks:
                if sel == selector and in_dark == want_dark:
                    out.update(decls)
    return out


def _rgb(value: str, tokens: dict, under=(255, 255, 255)) -> tuple:
    value = value.strip()
    ref = re.fullmatch(r"var\((--[a-z-]+)\)", value)
    if ref:
        return _rgb(tokens[ref.group(1)], tokens, under)
    if value.startswith("#"):
        return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
    m = re.fullmatch(r"rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)", value)
    if not m:
        raise AssertionError(f"not a colour: {value}")
    a = float(m.group(4))
    return tuple(round(int(m.group(i + 1)) * a + under[i] * (1 - a)) for i in range(3))


def _lum(rgb: tuple) -> float:
    ch = [c / 255 for c in rgb]
    ch = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]


def contrast(fg: tuple, bg: tuple) -> float:
    hi, lo = sorted((_lum(fg), _lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# (foreground, [grounds]) the PWA actually paints. "tint/ground" composites a translucent token over a ground.
TEXT_PAIRS = [
    ("--ink", ["--bg", "--card", "--surface"]),
    ("--body", ["--bg", "--card", "--surface"]),
    ("--muted", ["--bg", "--card", "--surface", "--pill"]),
    ("--on-approve", ["--approve", "--approve-press"]),
    ("--on-action", ["--action"]),
    ("--hold-ink", ["--hold"]),
    ("--pulse-warn-ink", ["--pulse-warn-bg", "--bg", "--card"]),
    ("--info", ["--bg", "--card", "--pill"]),
    ("--approve", ["--bg", "--card", "--accent-tint/--card"]),
    ("--urgent-ink", ["--urgent-bg"]),
    ("--alert-urgent-ink", ["--alert-urgent-bg"]),
    ("--alert-watch-ink", ["--alert-watch-bg"]),
    ("--alert-resolved-ink", ["--alert-resolved-bg"]),
    ("--alert-pill-ink", ["--card"]),
    ("--action-ink", ["--card", "--action-bg/--card"]),
    ("--code-ink", ["--card"]),
    ("--kicker", ["--empty-solid"]),
    ("--author-ink", ["--empty-solid"]),
    ("--quote-ink", ["--empty-solid"]),
]
UI_PAIRS = [
    ("--warn", ["--bg", "--card"]),
    ("--ok", ["--bg", "--card"]),
    ("--urgent-bar", ["--card"]),
    ("--action-rail", ["--card"]),
    ("--approve", ["--bg", "--card"]),  # focus ring and selected-chip outline
]


class PaletteParityTests(unittest.TestCase):
    def test_json_builtin_and_loaded_palettes_are_one_source(self) -> None:
        tokens = json.loads((ROOT / "shared" / "design-tokens.json").read_text(encoding="utf-8"))["themes"]
        self.assertEqual(set(tokens), set(RESOLVED))
        self.assertEqual(set(steer_config.RESOLVED_THEME_KEYS), set(RESOLVED))
        self.assertEqual(steer_config._BUILTIN_THEME_PALETTES, tokens)
        self.assertEqual(steer_config.THEME_PALETTES, tokens)

    def test_server_palettes_match_the_css_each_theme_paints(self) -> None:
        drift = []
        for key, (theme, dark) in RESOLVED.items():
            css = css_tokens(theme, dark)
            pal = steer_config.THEME_PALETTES[key]
            self.assertEqual(pal["scheme"], "dark" if dark else "light", key)
            for tk, var in PALETTE_CSS_VARS.items():
                var = VISUAL_ACCENT_OVERRIDES.get(key, {}).get(tk, var)
                if pal[tk] != css.get(var):
                    drift.append(f"{key}.{tk}: design-tokens {pal[tk]} != CSS {var} {css.get(var)}")
        self.assertEqual(drift, [], "\n".join(drift))

    def test_dither_keeps_ink_approve_in_css_and_violet_accent_in_visuals(self) -> None:
        for key, (violet, ink) in {"dither-dark": ("#9C81F7", "#EDEDEA"), "dither-light": ("#5F3BBB", "#1C1B19")}.items():
            css = css_tokens("dither", key.endswith("dark"))
            self.assertEqual((css["--approve"], css["--dither"]), (ink, violet), key)
            self.assertEqual(steer_config.resolve_operator_theme(key)["tokens"]["approve"], violet, key)


class ContrastTests(unittest.TestCase):
    def _check(self, tokens: dict, pairs, need: float, key: str, failures: list) -> None:
        card = _rgb(tokens["--card"], tokens)
        for fg, grounds in pairs:
            for ground in grounds:
                if "/" in ground:
                    tint, base = ground.split("/")
                    bg = _rgb(tokens[tint], tokens, _rgb(tokens[base], tokens))
                else:
                    bg = _rgb(tokens[ground], tokens, card)
                ratio = contrast(_rgb(tokens[fg], tokens, bg), bg)
                if ratio < need:
                    failures.append(f"{key}: {fg} on {ground} = {ratio:.2f}:1 (needs {need}:1)")

    def test_css_tokens_meet_wcag_aa_in_all_five_schemes(self) -> None:
        failures: list = []
        for key, (theme, dark) in RESOLVED.items():
            tokens = css_tokens(theme, dark)
            self._check(tokens, TEXT_PAIRS, 4.5, key, failures)
            self._check(tokens, UI_PAIRS, 3.0, key, failures)
        kyoto = css_tokens("kyoto", True)
        self._check(kyoto, [("--fuji-ink", ["--card", "--surface"]), ("--fuji-ink-strong", ["--card", "--surface"])],
                    4.5, "kyoto", failures)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_server_palettes_meet_wcag_aa_for_agent_visuals(self) -> None:
        failures = []
        for key in RESOLVED:
            t = steer_config.resolve_operator_theme(key)["tokens"]
            for fg in ("ink", "body", "muted", "approve", "action", "actionInk"):
                for bg in ("bg", "card", "surface"):
                    r = contrast(_rgb(t[fg], {}), _rgb(t[bg], {}))
                    if r < 4.5:
                        failures.append(f"{key}: {fg} on {bg} = {r:.2f}")
            for fg in ("warn", "danger"):
                for bg in ("bg", "card"):
                    r = contrast(_rgb(t[fg], {}), _rgb(t[bg], {}))
                    if r < 4.5:
                        failures.append(f"{key}: {fg} on {bg} = {r:.2f}")
        self.assertEqual(failures, [], "\n".join(failures))


class ThemeLayerTests(unittest.TestCase):
    def test_dither_is_the_base_and_themes_css_only_holds_kyoto_and_paper(self) -> None:
        themes = _strip_comments((CSS_DIR / "themes.css").read_text(encoding="utf-8"))
        named = set(re.findall(r'html\[data-theme="([a-z]+)"\]', themes))
        self.assertEqual(named, {"dither", "kyoto", "paper"})
        dither_blocks = [d for _, sel, d in _blocks(themes) if sel == 'html[data-theme="dither"]']
        self.assertEqual(dither_blocks, [{"color-scheme": "light dark"}])
        for dark in (False, True):
            self.assertEqual(css_tokens("dither", dark)["--bg"], "#0B0B0C" if dark else "#F4F1EA")

    def test_kyoto_and_paper_declare_every_token_they_rely_on(self) -> None:
        themes = (CSS_DIR / "themes.css").read_text(encoding="utf-8")
        base = (CSS_DIR / "tokens.css").read_text(encoding="utf-8")
        base_tokens = {k for _, sel, d in _blocks(base) if sel == ":root" for k in d if k.startswith("--")}
        rhythm = {k for k in base_tokens if re.match(r"--(space|safe|page|header|r-pill|r-row|z-|ease|dur)", k)}
        for theme in ("kyoto", "paper"):
            declared = {k for _, sel, d in _blocks(themes) if sel == f'html[data-theme="{theme}"]' for k in d}
            inherited = base_tokens - declared - rhythm
            self.assertEqual(inherited, BASE_ONLY_TOKENS & inherited, f"{theme} falls through to Dither for {inherited}")
        components = _strip_comments((CSS_DIR / "components.css").read_text(encoding="utf-8"))
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", components):
            uses = set(re.findall(r"var\((--(?:dither|on-dither)[a-z-]*)", m.group(2)))
            if uses:
                self.assertTrue(all('html[data-theme="dither"]' in s for s in m.group(1).split(",")),
                                f"{m.group(1).strip()} reads {uses} outside a Dither-scoped rule")

    def test_retired_themes_and_the_remap_layer_are_gone(self) -> None:
        css = _strip_comments((CSS_DIR / "components.css").read_text(encoding="utf-8"))
        for gone in ('data-theme="classic"', 'data-theme="forest"', 'data-theme="ceramic"',
                     ".theme-sw-classic", ".theme-sw-forest", ".theme-sw-ceramic"):
            self.assertNotIn(gone, css)
        self.assertIsNone(re.search(r"html\[data-theme\]\s", css), "the shared remap layer is retired (HS328)")
        # Fix 3: the low-contrast Classic literals and white-on-approve text are tokens now.
        # The lightbox sits on a fixed dark photo scrim, so its controls keep their own literal palette.
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
            if m.group(1).strip().startswith(".lightbox"):
                continue
            for literal in ("#D99B38", "#6AA7F5", "rgba(36, 143, 136"):
                self.assertNotIn(literal, m.group(2), m.group(1).strip())
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
            body = m.group(2)
            if re.search(r"background:\s*var\(--approve\)", body):
                self.assertNotRegex(body, r"(?<![-\w])color:\s*#(?:FFF|FFFFFF|fff)\b", m.group(1).strip())
        self.assertNotRegex(css, r"var\(--(?:on-approve|warn|accent-line|accent-tint|ok),")

    def test_system_surfaces_share_home_shape_and_one_focus_ring(self) -> None:
        css = _strip_comments((CSS_DIR / "components.css").read_text(encoding="utf-8"))
        rules: dict = {}
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
            sel = " ".join(m.group(1).split())
            rules[sel] = rules.get(sel, "") + m.group(2)
        for sel in (".tile", ".routine-list", ".preset-list", ".sys-card", ".tile-empty"):
            self.assertIn("border-radius: var(--r-sys)", rules[sel], sel)
        for sel in (".tile", ".routine-list", ".preset-list", ".sys-card"):
            self.assertIn("box-shadow: var(--shadow)", rules[sel], sel)
        # The Routine Inspector is one unboxed editorial column: hairlines, never a card or scroll box.
        for sel in (".routine-facts", ".routine-md", ".routine-pipe", ".preset-sched"):
            self.assertNotRegex(rules[sel], r"box-shadow|background:|max-height|overflow-y", sel)
        ring = next(body for sel, body in rules.items() if ".opt-btn:focus-visible" in sel)
        ring_sel = next(sel for sel in rules if ".opt-btn:focus-visible" in sel)
        self.assertIn("outline: 2px solid var(--approve); outline-offset: 2px;", " ".join(ring.split()))
        for control in (".opt-btn", ".btn", ".btn-ack", ".chip", ".qsteer-chip", ".tile", ".routine-row"):
            self.assertIn(f"{control}:focus-visible", [s.strip() for s in ring_sel.split(",")], control)


class RetiredThemeMigrationTests(unittest.TestCase):
    def test_stored_meta_rows_with_retired_keys_read_back_as_the_survivor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                for old, scheme, want in (("classic", "light", ("dither", "dither-light")),
                                          ("classic", "dark", ("dither", "dither-dark")),
                                          ("forest", "light", ("kyoto", "kyoto")),
                                          ("ceramic", "light", ("paper", "paper-light")),
                                          ("ceramic", "dark", ("paper", "paper-dark"))):
                    d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('operator_theme', ?)",
                                   (json.dumps({"theme": old, "scheme": scheme}),))
                    d.conn.commit()
                    got = d.get_operator_theme()
                    self.assertEqual((got["theme"], got["resolved"]), want, old)
                # The next write stores the survivor, so the row migrates for good.
                d.set_operator_theme("forest", "dark")
                stored = json.loads(d.conn.execute("SELECT value FROM meta WHERE key = 'operator_theme'").fetchone()[0])
                self.assertEqual(stored["theme"], "kyoto")
            finally:
                d.close()

    def test_alias_map_is_identical_in_js_and_python(self) -> None:
        boot = (ROOT / "static" / "js" / "theme_boot.js").read_text(encoding="utf-8")
        m = re.search(r"STEER_THEME_ALIASES = \{([^}]*)\}", boot)
        js = dict(re.findall(r'(\w+):\s*"(\w+)"', m.group(1)))
        self.assertEqual(js, steer_config.THEME_ALIASES)
        self.assertEqual(steer_config.THEME_ALIASES, {"classic": "dither", "forest": "kyoto", "ceramic": "paper"})
        settings = (ROOT / "static" / "js" / "settings.js").read_text(encoding="utf-8")
        paired = re.search(r"SCHEME_PAIRED_THEME_KEYS = \[([^\]]*)\]", settings).group(1)
        self.assertEqual(tuple(re.findall(r'"(\w+)"', paired)), steer_config.SCHEME_PAIRED_THEME_KEYS)


if __name__ == "__main__":
    unittest.main()
