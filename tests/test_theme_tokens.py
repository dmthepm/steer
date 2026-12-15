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
    ("--alert-urgent-ink", ["--alert-urgent-bg", "--card"]),  # HS622: Live "Mem Stalled" word on the band card
    ("--alert-watch-ink", ["--alert-watch-bg", "--card"]),  # HS622: "Slowing" word and the stale "4m old" host age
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
    # Live > Teams status marks (.team-status-mark): diamond and pause, cross, working square, quiet outline and dash.
    ("--alert-watch-bar", ["--card"]),
    ("--alert-urgent-bar", ["--card"]),
    ("--meter", ["--card"]),
    ("--muted", ["--card"]),
]

# HS825: component inks the in-page probe caught below AA. Each row: (selector, CSS property that must hold
# the fg token, fg token, ground stack top -> opaque bottom, needed ratio). The CSS rule is read too, so a
# later edit that swaps the token (or fades it with opacity) fails here, not on the operator's phone.
COMPONENT_INKS = [
    (".door-count", "color", "--ink", ["--accent-tint", "--pill", "--bg"], 4.5),          # #youCount, 11px
    (".alert-metrics", "color", "--alert-pill-ink", ["--alert-pill-bg", "--card"], 4.5),  # "14 events · 3 users"
    (".btn-alert-closeout", "color", "--ink", ["--accent-tint", "--card"], 4.5),          # 12px pill label
    (".hap-chev", "color", "--muted", ["--accent-wash", "--bg"], 3.0),                     # non-text mark
]


def _css_rule(selector: str) -> dict:
    """Declarations of the first top-level rule whose selector is exactly `selector` in components.css."""
    text = _strip_comments((CSS_DIR / "components.css").read_text(encoding="utf-8"))
    m = re.search(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^{}]*)\}", text)
    if not m:
        raise AssertionError(f"components.css has no rule for {selector}")
    decls = {}
    for decl in m.group(1).split(";"):
        if ":" in decl:
            prop, val = decl.split(":", 1)
            decls[prop.strip()] = " ".join(val.split())
    return decls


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

    def test_component_inks_meet_aa_in_all_five_schemes(self) -> None:
        failures: list = []
        for selector, prop, fg, stack, need in COMPONENT_INKS:
            rule = _css_rule(selector)
            self.assertEqual(rule.get(prop), f"var({fg})", f"{selector} paints {prop} with {fg}")
            self.assertNotIn("opacity", rule, f"{selector} must not fade its ink with opacity")
            for key, (theme, dark) in RESOLVED.items():
                tokens = css_tokens(theme, dark)
                under = _rgb(tokens[stack[-1]], tokens)
                for ground in reversed(stack[:-1]):
                    under = _rgb(tokens[ground], tokens, under)
                ratio = contrast(_rgb(tokens[fg], tokens, under), under)
                if ratio < need:
                    failures.append(f"{key}: {selector} {fg} on {'/'.join(stack)} = {ratio:.2f}:1 (needs {need}:1)")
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


HERDR_THEMES_DIR = ROOT / "herdr" / "steer" / "themes"
HERDR_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
HERDR_THEME_TOP_KEYS = frozenset({"background", "foreground", "selection", "cursor", "ansi", "colors"})
HERDR_THEME_REQUIRED_KEYS = frozenset({"background", "foreground", "selection", "ansi"})
HERDR_THEME_COLOR_KEYS = frozenset({
    "background", "canvas", "chrome", "surface", "popover", "raised", "hover", "selected",
    "border", "input", "foreground", "muted", "dim", "accent", "accent_foreground",
    "solid", "solid_foreground", "selection", "working", "blocked", "done", "idle", "unknown",
})
HERDR_RESERVED_NAMES = frozenset({"graphite", "ink", "moss", "paper", "steer", "main", "terminals", "win98"})


class HerdrThemeParityTests(unittest.TestCase):
    def test_herdr_themes_match_schema_and_resolved_css_tokens(self) -> None:
        files = {p.stem: p for p in HERDR_THEMES_DIR.glob("*.json")}
        self.assertEqual(set(files), set(RESOLVED))
        self.assertEqual(set(files) & HERDR_RESERVED_NAMES, set(), "themes must not collide with built-ins or layouts")

        for key, (theme, dark) in RESOLVED.items():
            css = css_tokens(theme, dark)
            data = json.loads(files[key].read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict, key)
            self.assertTrue(HERDR_THEME_REQUIRED_KEYS.issubset(data), key)
            self.assertEqual(set(data) - HERDR_THEME_TOP_KEYS, set(), f"{key}: unknown top-level keys")

            for top_hex in ("background", "foreground", "selection", "cursor"):
                if top_hex in data:
                    self.assertRegex(str(data[top_hex]), HERDR_HEX_RE, f"{key}.{top_hex}")

            ansi = data["ansi"]
            self.assertIsInstance(ansi, list, f"{key}.ansi")
            self.assertEqual(len(ansi), 16, f"{key}.ansi must have 16 colors")
            for idx, val in enumerate(ansi):
                self.assertRegex(str(val), HERDR_HEX_RE, f"{key}.ansi[{idx}]")

            colors = data.get("colors") or {}
            self.assertIsInstance(colors, dict, f"{key}.colors")
            self.assertEqual(set(colors) - HERDR_THEME_COLOR_KEYS, set(), f"{key}: unknown colors keys")
            for cname, cval in colors.items():
                self.assertRegex(str(cval), HERDR_HEX_RE, f"{key}.colors.{cname}")

            accent_var = "--dither" if theme == "dither" else "--approve"
            on_accent_var = "--on-dither" if theme == "dither" else "--on-approve"
            self.assertEqual(data["background"].upper(), css["--card"].upper(), f"{key}.background")
            self.assertEqual(data["foreground"].upper(), css["--ink"].upper(), f"{key}.foreground")
            self.assertEqual(data["cursor"].upper(), css[accent_var].upper(), f"{key}.cursor")

            expected_colors = {
                "background": "--card",
                "canvas": "--bg",
                "chrome": "--bg",
                "surface": "--card",
                "popover": "--card",
                "border": "--border",
                "input": "--alert-callout-border",
                "foreground": "--ink",
                "muted": "--muted",
                "accent": accent_var,
                "accent_foreground": on_accent_var,
                "solid": "--approve",
                "solid_foreground": "--on-approve",
                "working": "--ok",
                "blocked": "--alert-urgent-bar",
                "done": "--alert-resolved-bar",
                "idle": "--muted",
                "unknown": "--muted",
            }
            for cname, css_var in expected_colors.items():
                self.assertEqual(
                    colors[cname].upper(),
                    css[css_var].upper(),
                    f"{key}.colors.{cname} != CSS {css_var}",
                )

            # Matte surface + hover step (ui.js secondary buttons / option rows / chips hover): raised is
            # the PWA --surface, and hover steps further from the card than raised in every scheme.
            self.assertEqual(colors["raised"].upper(), css["--surface"].upper(), f"{key}.colors.raised != CSS --surface")
            card = _rgb(data["background"], css)
            self.assertGreater(
                contrast(_rgb(colors["hover"], css), card),
                contrast(_rgb(colors["raised"], css), card),
                f"{key}: hover must step beyond raised",
            )
            self.assertEqual(colors["selected"].upper(), colors["hover"].upper(), f"{key}.colors.selected")

            # ANSI semantic slots consumed by herdr/steer/mods/steer/ui.js semanticColors(): normal
            # slots carry the bar hues, bright slots 9 / 10 / 11 carry the AA ink steps for badge text.
            self.assertEqual(ansi[1].upper(), css["--alert-urgent-bar"].upper(), f"{key}.ansi[1]")
            self.assertEqual(ansi[2].upper(), css["--alert-resolved-bar"].upper(), f"{key}.ansi[2]")
            self.assertEqual(ansi[3].upper(), css["--warn"].upper(), f"{key}.ansi[3] (watch bar)")
            for slot, step in ((9, "urgent"), (10, "resolved"), (11, "watch")):
                ink_var, bg_var = f"--alert-{step}-ink", f"--alert-{step}-bg"
                self.assertEqual(ansi[slot].upper(), css[ink_var].upper(), f"{key}.ansi[{slot}] != CSS {ink_var}")
                ink = _rgb(ansi[slot], css)
                self.assertGreaterEqual(contrast(ink, card), 4.5, f"{key}: {ink_var} on the card")
                self.assertGreaterEqual(contrast(ink, _rgb(css[bg_var], css)), 4.5, f"{key}: {ink_var} on {bg_var}")
            self.assertEqual(ansi[12 if dark else 4].upper(), css["--action"].upper(), f"{key}.ansi[action]")
            if theme in ("dither", "kyoto"):
                rec_var = "--dither" if theme == "dither" else "--ok"
                self.assertEqual(ansi[13 if dark else 5].upper(), css[rec_var].upper(), f"{key}.ansi[rec]")

            # Lightness classification (Herdr assigns dark/light half from background luminance) + AA contrast.
            bg_lum = _lum(_rgb(data["background"], css))
            self.assertEqual(bg_lum < 0.25, dark, f"{key}: background luminance mismatch for dark={dark}")
            self.assertGreaterEqual(contrast(_rgb(data["foreground"], css), _rgb(data["background"], css)), 7.0, key)
            self.assertGreaterEqual(contrast(_rgb(colors["muted"], css), _rgb(colors["background"], css)), 4.5, key)
            self.assertGreaterEqual(contrast(_rgb(colors["solid_foreground"], css), _rgb(colors["solid"], css)), 4.5, key)
            self.assertGreaterEqual(contrast(_rgb(colors["accent_foreground"], css), _rgb(colors["accent"], css)), 4.5, key)


if __name__ == "__main__":
    unittest.main()
