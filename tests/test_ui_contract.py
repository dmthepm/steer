"""HS226 zero-dependency UI contract guardrails (fail closed).

Runs with the normal suite: python3 -W error::SyntaxWarning -m unittest discover -s tests -p "test_*.py"

  1. No 100dvh / full-screen height on .detail-page or fixed inset: 0 overlays (D207); the only allowed
     height is the 100vh guard inside @media (display-mode: standalone) (D212).
  2. themes.css is variable-only; tokens.css only declares :root custom properties.
  3. shared/ and the Herdr mod copies of the shared JS modules are byte-identical.
  4. Every /static/ script and stylesheet in index.html exists on disk and is served by static_assets.
  5. Soft per-file size budget for static/js/*.js (baseline + headroom).
  6. Privacy: no private IPs, personal home paths, non-example emails or tailnet hosts in tracked files,
     plus an optional local denylist (STEER_PRIVACY_DENYLIST or ~/.config/steer/privacy-denylist.txt)
     so personal names never have to be written into the repo to be checked for.
  7. No apple-mobile-web-app-status-bar-style black-translucent meta in index.html (D212).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Iterator, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import static_assets  # noqa: E402

STATIC = ROOT / "static"
CSS_DIR = STATIC / "css"
JS_DIR = STATIC / "js"
INDEX_HTML = STATIC / "index.html"

Rule = Tuple[Tuple[str, ...], str, List[Tuple[str, str]]]


def _strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


def _declarations(body: str) -> List[Tuple[str, str]]:
    out = []
    for part in body.split(";"):
        if ":" not in part:
            continue
        prop, value = part.split(":", 1)
        out.append((prop.strip().lower(), " ".join(value.split())))
    return out


def css_rules(text: str) -> List[Rule]:
    """Flat list of (at-rule context, selector, declarations). Small, but enough for our own CSS."""
    src = _strip_comments(text)
    rules: List[Rule] = []

    def skip_block(i: int) -> int:
        depth = 1
        while i < len(src) and depth:
            if src[i] == "{":
                depth += 1
            elif src[i] == "}":
                depth -= 1
            i += 1
        return i

    def parse(i: int, ctx: Tuple[str, ...]) -> int:
        while i < len(src):
            open_i = src.find("{", i)
            close_i = src.find("}", i)
            if close_i != -1 and (open_i == -1 or close_i < open_i):
                return close_i + 1
            if open_i == -1:
                return len(src)
            prelude = " ".join(src[i:open_i].split())
            if prelude.startswith(("@media", "@supports")):
                i = parse(open_i + 1, ctx + (prelude,))
            elif prelude.startswith("@"):
                i = skip_block(open_i + 1)
            else:
                end = src.find("}", open_i)
                rules.append((ctx, prelude, _declarations(src[open_i + 1:end])))
                i = end + 1
        return i

    parse(0, ())
    return rules


def _all_css_rules() -> Iterator[Tuple[str, Rule]]:
    for path in sorted(CSS_DIR.glob("*.css")):
        for rule in css_rules(path.read_text(encoding="utf-8")):
            yield path.name, rule


def _selectors(prelude: str) -> List[str]:
    return [s.strip() for s in prelude.split(",") if s.strip()]


def _is_standalone_ctx(ctx: Tuple[str, ...]) -> bool:
    return any("display-mode:standalone" in c.replace(" ", "") for c in ctx)


class ViewportContractTests(unittest.TestCase):
    """Rule 1 (D207 + D212)."""

    def test_detail_page_never_uses_dvh_or_unguarded_full_height(self) -> None:
        for name, (ctx, prelude, decls) in _all_css_rules():
            if ".detail-page" not in prelude:
                continue
            for prop, value in decls:
                self.assertNotIn("100dvh", value, f"{name}: {prelude} {{ {prop}: {value} }} uses 100dvh (D207)")
                if prop in ("height", "min-height", "max-height") and "100vh" in value:
                    self.assertTrue(
                        _is_standalone_ctx(ctx) and prop == "height" and value == "100vh",
                        f"{name}: {prelude} sets {prop}: {value} outside the display-mode: standalone guard",
                    )

    def test_fixed_inset_overlays_have_no_full_screen_height(self) -> None:
        for name, (ctx, prelude, decls) in _all_css_rules():
            d = dict(decls)
            if d.get("position") != "fixed" or d.get("inset") != "0":
                continue
            for prop, value in decls:
                if prop == "height":
                    self.assertFalse(
                        re.search(r"100d?vh", value),
                        f"{name}: fixed inset: 0 overlay {prelude} sets height: {value} (D207)",
                    )

    def test_detail_page_base_is_pure_inset_and_standalone_guard_exists(self) -> None:
        rules = [r for _, r in _all_css_rules()]
        base = [d for ctx, sel, d in rules if not ctx and ".detail-page" in _selectors(sel)]
        self.assertTrue(base, "missing base .detail-page rule")
        merged = dict(kv for d in base for kv in d)
        self.assertEqual(merged.get("position"), "fixed")
        self.assertEqual(merged.get("inset"), "0")
        self.assertNotIn("height", merged)
        guard = [
            d for ctx, sel, d in rules
            if _is_standalone_ctx(ctx) and ".detail-page" in _selectors(sel) and ("height", "100vh") in d
        ]
        self.assertTrue(guard, "missing @media (display-mode: standalone) { .detail-page { height: 100vh } } guard (D212)")

    def test_body_spans_viewport_so_theme_art_never_cuts_off(self) -> None:
        rules = [r for _, r in _all_css_rules()]
        self.assertTrue(any(not ctx and "body" in _selectors(sel) and ("min-height", "100vh") in d for ctx, sel, d in rules))
        # HS328: the theme art paints on the base body rule (every theme, Dither included, sets --theme-art).
        self.assertTrue(any(not ctx and _selectors(sel) == ["body"] and ("background-image", "var(--theme-art)") in d for ctx, sel, d in rules))

    def test_expanded_composer_keeps_safe_top_and_opaque_inset_backdrop(self) -> None:
        """D226: expanded composer covers full viewport (no peeking cards, no 100dvh) and never drops safe-area-inset-top."""
        rules = [r for _, r in _all_css_rules()]
        exp = [d for ctx, sel, d in rules if not ctx and ".composer-dock.is-expanded" in _selectors(sel)]
        self.assertTrue(exp, "missing .composer-dock.is-expanded rule")
        merged = dict(kv for d in exp for kv in d)
        self.assertEqual(merged.get("inset"), "0")
        self.assertNotIn("height", merged)
        self.assertIn("env(safe-area-inset-top)", merged.get("padding", ""))
        self.assertIn("var(--vv-top", merged.get("padding", ""))
        ui_js = (JS_DIR / "ui_helpers.js").read_text(encoding="utf-8")
        self.assertNotIn("--vv-safe-top", ui_js, "D226: never strip env(safe-area-inset-top) when visualViewport.offsetTop > 0")

    def test_horizontal_chip_strips_are_one_axis_and_detail_kb_seals_below_dock(self) -> None:
        rules = [r for _, r in _all_css_rules()]
        for sel in (".ctx-chips", ".routine-chips", ".quick-tags"):
            matches = [d for ctx, prelude, d in rules if not ctx and sel in _selectors(prelude)]
            self.assertTrue(matches, f"missing {sel} rule")
            merged = dict(kv for d in matches for kv in d)
            self.assertEqual(merged.get("overflow-x"), "auto", sel)
            self.assertEqual(merged.get("overflow-y"), "hidden", sel)
            self.assertEqual(merged.get("touch-action"), "pan-x", sel)
            self.assertEqual(merged.get("overscroll-behavior-x"), "contain", sel)
        self.assertFalse(
            any(".ctx-chips .qsteer-chip::before" in prelude for _, prelude, _ in rules),
            "no negative vertical ::before overhang inside horizontal scroll strip",
        )
        detail_base = dict(kv for ctx, sel, d in rules if not ctx and ".detail-page" in _selectors(sel) for kv in d)
        self.assertEqual(detail_base.get("overflow"), "hidden")
        kb_sheet = dict(
            kv
            for ctx, sel, d in rules
            if not ctx and "html.kb-open .detail-page.open:has(.composer-dock)" in _selectors(sel)
            for kv in d
        )
        self.assertEqual(kb_sheet.get("overflow"), "hidden")
        self.assertEqual(kb_sheet.get("bottom"), "auto")
        self.assertIn("var(--bg)", kb_sheet.get("box-shadow", ""))


THEME_SELECTOR_RE = re.compile(r'^html\[data-theme="[a-z]+"\]$')
FORBIDDEN_THEME_TARGETS = (".closed-banner", ".agent-update-banner", ".detail-page", ".card", ".drawer", ".empty")


class ThemeLayerContractTests(unittest.TestCase):
    """Rule 2: tokens.css -> components.css -> themes.css, with themes setting variables only."""

    def test_themes_css_is_variable_only(self) -> None:
        text = (CSS_DIR / "themes.css").read_text(encoding="utf-8")
        for target in FORBIDDEN_THEME_TARGETS:
            self.assertNotIn(target, _strip_comments(text), f"themes.css must not style {target} (D193)")
        rules = css_rules(text)
        self.assertTrue(rules)
        for ctx, prelude, decls in rules:
            for c in ctx:
                self.assertEqual(c, "@media (prefers-color-scheme: dark)", f"themes.css: unexpected at-rule {c}")
            for sel in _selectors(prelude):
                self.assertRegex(sel, THEME_SELECTOR_RE, f"themes.css: selector {sel!r} is not a theme palette")
            for prop, _ in decls:
                self.assertTrue(
                    prop.startswith("--") or prop == "color-scheme",
                    f"themes.css: {prelude} sets {prop}; only custom properties belong in a theme",
                )

    def test_every_named_theme_has_a_palette(self) -> None:
        boot = (JS_DIR / "theme_boot.js").read_text(encoding="utf-8")
        names = re.search(r"STEER_THEMES = \[([^\]]+)\]", boot).group(1)
        themes = (CSS_DIR / "themes.css").read_text(encoding="utf-8")
        # Dither's palette is the tokens.css base; its themes.css block only declares color-scheme.
        self.assertEqual(re.findall(r'"([a-z]+)"', names), ["dither", "kyoto", "paper"])
        for name in re.findall(r'"([a-z]+)"', names):
            self.assertIn(f'html[data-theme="{name}"]', themes)

    def test_tokens_css_only_declares_root_custom_properties(self) -> None:
        for ctx, prelude, decls in css_rules((CSS_DIR / "tokens.css").read_text(encoding="utf-8")):
            self.assertEqual(prelude, ":root")
            for c in ctx:
                self.assertEqual(c, "@media (prefers-color-scheme: dark)")
            for prop, _ in decls:
                self.assertTrue(prop.startswith("--"), f"tokens.css sets {prop}")

    def test_components_css_declares_no_root_tokens(self) -> None:
        for ctx, prelude, _ in css_rules((CSS_DIR / "components.css").read_text(encoding="utf-8")):
            self.assertNotIn(":root", prelude, "base tokens belong in tokens.css")

    def test_stylesheets_load_in_layer_order(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        order = [html.index(f'href="/static/css/{n}.css"') for n in ("tokens", "components", "themes")]
        self.assertEqual(order, sorted(order))


class SharedModuleParityTests(unittest.TestCase):
    """Rule 3: the PWA and the Herdr mod import the exact same shared modules."""

    def test_shared_modules_are_byte_identical(self) -> None:
        for name in ("steer_core.js", "steer_bus.js"):
            a = (ROOT / "shared" / name).read_bytes()
            b = (ROOT / "herdr/steer/mods/steer" / name).read_bytes()
            self.assertEqual(a, b, f"shared/{name} drifted from herdr/steer/mods/steer/{name}")


class IndexAssetTests(unittest.TestCase):
    """Rules 4 and 7."""

    def test_every_static_asset_in_index_exists_and_is_served(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        routes = re.findall(r'<script[^>]+src="(/static/js/[^"]+)"', html)
        routes += re.findall(r'<link[^>]+href="(/static/css/[^"]+)"', html)
        self.assertGreater(len(routes), 10)
        for route in routes:
            rel = route[len("/static/"):]
            self.assertTrue((STATIC / rel).is_file(), f"{route} referenced by index.html is missing")
            self.assertIsNotNone(static_assets.read_static_asset(route, base_dir=STATIC), f"{route} not in the static allowlist")
        body = [r for r in re.findall(r'<script src="(/static/js/[^"]+)"', html) if not r.endswith("theme_boot.js")]
        self.assertEqual(tuple(body), static_assets.STATIC_BODY_JS_ROUTES)
        css = re.findall(r'<link rel="stylesheet" href="(/static/css/[^"]+)"', html)
        self.assertEqual(tuple(css), static_assets.STATIC_CSS_ROUTES)

    def test_no_black_translucent_status_bar(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"apple-mobile-web-app-status-bar-style[^>]*black-translucent", html), "D212: 59px chin")
        self.assertIn("viewport-fit=cover", html)

    def test_cold_boot_has_no_placeholder_text_and_reveals_with_failsafe(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn('<span id="headerStatusText"></span>', html)
        self.assertNotIn("All clear</span>", html)
        self.assertIn('class="boot-skeleton"', html)
        boot = (JS_DIR / "theme_boot.js").read_text(encoding="utf-8")
        self.assertIn('classList.add("is-booting")', boot)
        self.assertRegex(boot, r"STEER_BOOT_FAILSAFE_MS = \d+\b")
        css = (CSS_DIR / "components.css").read_text(encoding="utf-8")
        self.assertIn(".brand-status:has(#headerStatusText:empty) .brand-status-dot { display: none; }", css)
        self.assertIn(".boot-skeleton", css)
        # D215: the header lines reserve their populated height (zero layout shift on cold open).
        rules = css_rules(css)
        for sel, height in ((".brand-date-line", "calc(18px * 1.15)"), (".brand-status", "calc(12px * 1.25)")):
            self.assertTrue(any(not ctx and p == sel and ("min-height", height) in d for ctx, p, d in rules), sel)
        # The date paints first; the deck (stored, then live) paints inside loadState() before the reveal.
        # D441: app.js no longer paints the stored deck itself: that waits for the session check in api.js.
        app = (JS_DIR / "app.js").read_text(encoding="utf-8")
        boot = app[app.index("async function bootDeck()"):]
        self.assertLess(boot.index("updateHeaderDate();"), boot.index("await loadState(true);"))
        self.assertLess(boot.index("await loadState(true);"), boot.index("steerBootReveal()"))
        self.assertNotIn("hydrateFromOfflineSnapshot", app)

    def test_home_is_three_calm_layers(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        for drawer in ("waitingDrawer", "actionsDrawer", "snoozedDrawer", "recentDrawer"):
            self.assertNotIn(f'id="{drawer}"', html)
        wrap = html[html.index('<div class="wrap">'):html.index("<!-- Pinned Bottom Dock Composer -->")]
        self.assertNotIn("<details", wrap)
        self.assertLess(wrap.index('id="deck"'), wrap.index('id="homeActivityPill"'))
        header = html[html.index('<div class="header-right">'):html.index("</header>")]
        # Two fixed doors on Home after the push nudge (hidden while push is healthy): You, then Fleet.
        self.assertLess(header.index('id="pushBtn"'), header.index('id="youBtn"'))
        self.assertLess(header.index('id="youBtn"'), header.index('id="fleetBtn"'))
        for gone in ("activityBtn", "gearBtn", "sysBtn"):
            self.assertNotIn(f'id="{gone}"', header)
        self.assertNotIn('id="activityPage"', html)
        # You and Fleet sit under Detail so Back from a row returns to the page it was opened from.
        self.assertLess(html.index('id="youPage"'), html.index('id="detailPage"'))
        self.assertLess(html.index('id="sysPage"'), html.index('id="detailPage"'))
        you_page = html[html.index('id="youPage"'):html.index('id="sysPage"')]
        for row in ("youHistoryRow", "youSettingsRow", "actionsList", "snoozedList", "recentList"):
            self.assertIn(f'id="{row}"', you_page)

    def test_agents_craft_bar_and_demo_catalog_exist(self) -> None:
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in ("tokens.css", "themes.css", "?demo_view=catalog", "?demo_view=skeleton", "4.5:1", "tabular-nums"):
            self.assertIn(needle, agents)
        app = (JS_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn('dView === "catalog"', app)
        self.assertIn("function renderDemoCatalog()", app)
        self.assertIn("if (!(STEER_CONFIG && STEER_CONFIG.demo_mode)) return;", app)


# Rule 5: bytes at the HS226 baseline, rounded up. Growth past +25% (or a new file past the default cap)
# fails until someone reviews it and moves the baseline on purpose.
JS_SIZE_BASELINE_BYTES = {
    "activity.js": 23_200,  # moved on review for v0.16.0: a nudge stops at 10s, retries a dropped connection once, says why
    "api.js": 54_000,  # moved on review for v0.14.1: feed_rev/deck_rev unchanged-poll caching + platform-aware push toast
    "app.js": 20_100,  # moved on review for v0.13: one line that places the catalog's Team Status sample (teams.js draws it)
    "context_composer.js": 20_000,  # moved on review for D477: Undo-recovered ask text kept per team + context
    "deck.js": 54_000,
    "detail.js": 34_000,
    "lightbox.js": 46_000,
    "offline.js": 20_000,  # the strip and image prefetch moved to link.js
    "primitives.js": 15_000,  # moved on review for HS825: the one shared Escape router and dialog focus hand-off
    "routines.js": 26_000,  # D279: Steer presets (switch rows, Undo, inspector slot select) joined the routine rows
    "settings.js": 17_500,  # moved on review: the quiet-hours scope select (FYIs only / everything except urgent)
    "state.js": 17_000,
    "system.js": 49_000,
    "theme_boot.js": 3_000,
    "ui_helpers.js": 43_500,  # moved on review for v0.14.2: visual-viewport keyboard pinning and long-input re-sync
    "undo.js": 8_400,  # moved on review for HS825: the option toast names the choice ("Chose B · Hold until Friday")
}
JS_SIZE_HEADROOM = 1.25
JS_NEW_FILE_CAP_BYTES = 24_000


class JsSizeBudgetTests(unittest.TestCase):
    def test_static_js_files_stay_within_budget(self) -> None:
        for path in sorted(JS_DIR.glob("*.js")):
            size = path.stat().st_size
            base = JS_SIZE_BASELINE_BYTES.get(path.name)
            cap = int(base * JS_SIZE_HEADROOM) if base else JS_NEW_FILE_CAP_BYTES
            self.assertLessEqual(size, cap, f"static/js/{path.name} is {size} bytes (cap {cap}); review, then move the baseline")


PRIVATE_IP_RE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})\b"
)
# Reserved fixtures used by tests that prove private hosts are refused.
ALLOWED_FIXTURE_IPS = {"192.168.1.50", "192.168.1.5", "10.0.0.2", "100.64.0.10", "100.64.1.2"}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
ALLOWED_EMAIL_DOMAIN_RE = re.compile(r"(?:^|\.)(?:example(?:\.com|\.org|\.net)?|example\.ts\.net|steer\.local|anthropic\.com)$", re.I)
TAILNET_RE = re.compile(r"\b([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)\.ts\.net\b")
ALLOWED_TAILNET_RE = re.compile(r"(?:^|\.)example$|^h$", re.I)
HOME_PATH_RE = re.compile(r"(?:/home|/Users)/([a-z][a-z0-9_-]*)")
ALLOWED_HOME_USERS = {"user", "steer", "runner", "me"}
DENYLIST_FILE = Path.home() / ".config" / "steer" / "privacy-denylist.txt"


def _tracked_text_files() -> List[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
        names = [n for n in out.decode("utf-8").split("\0") if n]
    except (OSError, subprocess.CalledProcessError):
        names = [str(p.relative_to(ROOT)) for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]
    files = []
    for name in names:
        path = ROOT / name
        if not path.is_file() or path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2"}:
            continue
        files.append(path)
    return files


def _local_denylist() -> List[str]:
    terms = [t.strip() for t in os.environ.get("STEER_PRIVACY_DENYLIST", "").split(",")]
    if DENYLIST_FILE.is_file():
        terms += [ln.strip() for ln in DENYLIST_FILE.read_text(encoding="utf-8").splitlines() if not ln.startswith("#")]
    return sorted({t for t in terms if len(t) >= 3})


class PrivacyTests(unittest.TestCase):
    """Rule 6."""

    def test_tracked_files_carry_no_personal_hosts_paths_or_contacts(self) -> None:
        deny = [re.compile(r"\b" + re.escape(t) + r"\b", re.I) for t in _local_denylist()]
        problems = []
        for path in _tracked_text_files():
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            rel = path.relative_to(ROOT)
            for ip in PRIVATE_IP_RE.findall(text):
                if ip not in ALLOWED_FIXTURE_IPS:
                    problems.append(f"{rel}: private IP {ip}")
            for domain in EMAIL_RE.findall(text):
                if not ALLOWED_EMAIL_DOMAIN_RE.search(domain):
                    problems.append(f"{rel}: email at {domain}")
            for host in TAILNET_RE.findall(text):
                if not ALLOWED_TAILNET_RE.search(host):
                    problems.append(f"{rel}: tailnet host {host}.ts.net")
            for user in HOME_PATH_RE.findall(text):
                if user not in ALLOWED_HOME_USERS:
                    problems.append(f"{rel}: home path for {user!r}")
            for rx in deny:
                if rx.search(text):
                    problems.append(f"{rel}: local denylist term")
        self.assertEqual(problems, [])


class ActivitySafetyTests(unittest.TestCase):
    """D213 + XSS safety on moved Activity handlers and deferred Undo lifecycle."""

    def test_activity_onclick_never_interpolates_html_escaped_strings(self) -> None:
        text = (ROOT / "static/js/activity.js").read_text(encoding="utf-8")
        bad = [m for m in re.findall(r'onclick="([^"]*)"', text) if "${" in m]
        self.assertEqual(bad, [], "pass values via data-* attributes instead of inline onclick string interpolation")

    def test_deferred_undo_preserves_deadline_across_visibilitychange_and_clears_toast_on_commit(self) -> None:
        app_js = (ROOT / "static/js/app.js").read_text(encoding="utf-8")
        undo_js = (ROOT / "static/js/undo.js").read_text(encoding="utf-8")
        vis = re.search(r'addEventListener\("visibilitychange",\s*\(\)\s*=>\s*\{.*?\}\);', app_js, re.S)
        ph = re.search(r'addEventListener\("pagehide",\s*\(\)\s*=>\s*\{.*?\}\);', app_js, re.S)
        self.assertIsNotNone(vis)
        self.assertIsNotNone(ph)
        self.assertNotIn("flushPendingUndoables", vis.group(0))
        self.assertNotIn("flushPendingUndoables", ph.group(0))
        self.assertIn("syncPendingUndoables", vis.group(0))
        self.assertIn("syncPendingUndoables", ph.group(0))
        self.assertIn("cancelActiveUndoToast()", undo_js)
        # Behavioral check in Node: returning before 12s sends 0 commits & allows Undo; past 12s commits once & hides Undo bar.
        probe = r"""
const fs = require('fs'), vm = require('vm');
let now = 1000000, commits = 0, undos = 0, undoBtn = null, activeTimers = new Map(), nextTid = 1;
const toastEl = {
  classList: { s: new Set(), add(...a){a.forEach(x=>this.s.add(x))}, remove(...a){a.forEach(x=>this.s.delete(x))}, contains(x){return this.s.has(x)} },
  replaceChildren(){ undoBtn = null; },
  appendChild(c){ if (c && c.className === 'toast-undo') undoBtn = c; },
  setAttribute(){},
};
const ctx = vm.createContext({
  Date: { now: () => now },
  steerSession: 'A', storedSession: () => 'A',  // a confirmed sign-in, the same on the page and the device
  setTimeout: (fn, ms) => { const id = nextTid++; activeTimers.set(id, { fn, at: now + ms }); return id; },
  clearTimeout: (id) => { activeTimers.delete(id); },
  Promise,
  document: {
    getElementById: (id) => (id === 'toast' ? toastEl : null),
    createElement: (tag) => ({ tag, className: '', textContent: '', style: { setProperty(){} }, setAttribute(){}, appendChild(){} }),
  },
});
vm.runInContext(fs.readFileSync('static/js/undo.js', 'utf8'), ctx);
// Case 1: hide/pagehide & return at +2s -> 0 commits, Undo cancels cleanly
ctx.scheduleUndoable('Nudged Ops', { onCommit: () => { commits++; }, onUndo: () => { undos++; }, durationMs: 6000 });
now += 2000;
ctx.syncPendingUndoables(); // simulates pagehide + pageshow before deadline
if (commits !== 0) throw new Error('committed early: ' + commits);
if (!toastEl.classList.contains('has-undo') || !undoBtn) throw new Error('undo bar missing before deadline');
undoBtn.onclick();
now += 10000;
ctx.syncPendingUndoables();
if (commits !== 0 || undos !== 1) throw new Error(`expected 0 commits / 1 undo, got ${commits}/${undos}`);
// Case 2: hide & return at +7s -> commits once and clears Undo bar
ctx.scheduleUndoable('Nudged Ops', { onCommit: () => { commits++; }, onUndo: () => { undos++; }, durationMs: 6000 });
now += 7000;
ctx.syncPendingUndoables();
Promise.resolve().then(() => {
  if (commits !== 1) throw new Error('expected 1 commit after deadline, got ' + commits);
  if (toastEl.classList.contains('has-undo')) throw new Error('stale undo bar remained visible after commit');
  console.log('UNDO_BEHAVIOR_OK');
});
"""
        res = subprocess.run(["node", "-e", probe], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertIn("UNDO_BEHAVIOR_OK", res.stdout)

    def test_ios_link_chip_paste_and_followup_undo_draft_behavior(self) -> None:
        """D230 / HS248: text/uri-list fallback, inline insertFromPaste URL promotion, secret rejection, and race-free follow-up Undo."""
        api_js = (JS_DIR / "api.js").read_text(encoding="utf-8")
        dock_js = (JS_DIR / "reply_dock.js").read_text(encoding="utf-8")
        self.assertIn("_applyFollowUpUndoInPlace", api_js)
        self.assertIn("_cancelledFollowUpDrafts", api_js)
        self.assertIn("d._followUpState", dock_js)
        # Undo must never rebuild Detail via openArchivedCard (would race with edits added during the network await).
        undo_block = dock_js[dock_js.index('fetch("/api/dump/undo"'):dock_js.index("/** The Follow-up dock's draft API")]
        self.assertNotIn("openArchivedCard", undo_block)
        probe = r"""
const fs = require('fs'), vm = require('vm');
const toasts = [];
const ctx = vm.createContext({
  URL, URLSearchParams,
  LOCAL_OWNER: 'ops',
  setTimeout: () => 0,
  clearTimeout: () => {},
  triggerHaptic: () => {},
  document: { getElementById: () => null, querySelectorAll: () => [] },
  window: {},
});
// Link screening lives in the shared core; the deck boots with it loaded.
import(require('path').resolve('shared/steer_core.js')).then((core) => {
ctx.window.SteerCore = core;
vm.runInContext(fs.readFileSync('static/js/ui_helpers.js', 'utf8'), ctx);
vm.runInContext(fs.readFileSync('static/js/api.js', 'utf8'), ctx);
ctx.toast = (m) => toasts.push(m);
// 1. text/uri-list fallback when text/plain is empty
let prevented = false;
const links1 = [];
const ok1 = ctx.interceptLinkPaste({
  clipboardData: { getData: (t) => (t === 'text/uri-list' ? '# comment\nhttps://github.com/Infisical/infisical\n' : '') },
  preventDefault: () => { prevented = true; },
}, links1);
if (!ok1 || !prevented || links1[0] !== 'https://github.com/Infisical/infisical') {
  throw new Error('uri-list fallback failed: ' + JSON.stringify({ ok1, prevented, links1 }));
}
// 2. Inline iOS insertFromPaste promotes standalone GitHub URL and keeps prose
const ta = { value: 'So https://github.com/Infisical/infisical' };
const links2 = [];
const ok2 = ctx.promoteInlinePastedLinks(ta, links2, { inputType: 'insertFromPaste' });
if (!ok2 || links2[0] !== 'https://github.com/Infisical/infisical' || ta.value.trim() !== 'So') {
  throw new Error('inline paste promotion failed: ' + JSON.stringify({ ok2, links2, val: ta.value }));
}
// 3. Manual typing (insertText) leaves prose untouched
const ta3 = { value: 'Check https://example.com/docs' };
const links3 = [];
if (ctx.promoteInlinePastedLinks(ta3, links3, { inputType: 'insertText' }) || links3.length) {
  throw new Error('insertText should not auto-promote');
}
// 4. Credential-bearing URL pasted inline is stripped and refused (never added as chip)
const ta4 = { value: 'Look https://example.com/app?token=supersecretvalue123' };
const links4 = [];
const ok4 = ctx.promoteInlinePastedLinks(ta4, links4, { inputType: 'insertFromPaste' });
if (!ok4 || links4.length !== 0 || ta4.value.includes('supersecretvalue123')) {
  throw new Error('secret URL was not stripped/refused: ' + JSON.stringify({ ok4, links4, val: ta4.value }));
}
// 5. Follow-up Undo: empty live composer restores cancelled text + attachments + links synchronously in place and removes thread row
function makeLiveForm(code, initial) {
  const state = {
    text: initial.text || '',
    attachments: (initial.attachments || []).slice(),
    links: (initial.links || []).slice(),
    busy: Boolean(initial.busy),
    stashedRenders: 0,
  };
  return {
    state,
    _followUpState: {
      code,
      isOccupied: () => Boolean(state.busy || state.text.trim() || state.attachments.length || state.links.length),
      getDraft: () => ({ text: state.text, attachments: state.attachments.slice(), links: state.links.slice() }),
      loadDraft: (d) => {
        state.text = d.text;
        state.attachments = d.attachments.slice();
        state.links = d.links.slice();
      },
      renderStashed: () => { state.stashedRenders++; },
    },
  };
}
let removedRow = false;
const fakeDoc = {
  querySelectorAll: () => [{ dataset: { threadCode: 'D299' }, remove: () => { removedRow = true; } }],
};
const cancelled = { text: 'Old note', attachments: [{ name: 'a.png' }], links: ['https://example.com/a'] };
const cancelled2 = { text: 'Second cancelled', attachments: [], links: ['https://example.com/a2'] };
const emptyForm = makeLiveForm('HS245', { text: '', attachments: [], links: [] });
const rEmpty = ctx._applyFollowUpUndoInPlace(emptyForm, 'HS245', cancelled, ['D299'], fakeDoc);
if (!rEmpty.restoredInPlace || !removedRow || emptyForm.state.text !== 'Old note' || emptyForm.state.attachments[0].name !== 'a.png' || emptyForm.state.links[0] !== 'https://example.com/a') {
  throw new Error('empty in-place undo failed: ' + JSON.stringify({ rEmpty, removedRow, state: emptyForm.state }));
}
// 6. In-flight addFiles (busy=true on otherwise empty composer) must NOT merge cancelled draft into live composer
const busyForm = makeLiveForm('HS245', { text: '', attachments: [], links: [], busy: true });
const rBusy = ctx._applyFollowUpUndoInPlace(busyForm, 'HS245', cancelled, ['D299'], fakeDoc);
if (rBusy.restoredInPlace || !rBusy.preservedNewer || !rBusy.stashedCancelled || busyForm.state.text !== '') {
  throw new Error('busy guard failed during in-flight addFiles: ' + JSON.stringify({ rBusy, state: busyForm.state }));
}
// 7. Second cancellation on same card appends (never overwrites first stashed draft) + concurrent edits survive delayed reload
const liveForm = makeLiveForm('HS245', { text: 'Newer draft', attachments: [{ name: 'b.png' }], links: ['https://example.com/b'] });
let finishReload;
const delayedReload = new Promise(resolve => { finishReload = resolve; });
const rNewer = ctx._applyFollowUpUndoInPlace(liveForm, 'HS245', cancelled2, ['D300'], fakeDoc);
liveForm.state.text += ' + typed during await';
liveForm.state.attachments.push({ name: 'added-during-await.png' });
finishReload();
delayedReload.then(() => {
  const stashed = ctx.getCancelledFollowUpDrafts('HS245');
  if (!rNewer.preservedNewer || stashed.length !== 2 || stashed[0].text !== 'Old note' || stashed[1].text !== 'Second cancelled') {
    throw new Error('expected both stashed cancelled drafts preserved in order: ' + JSON.stringify(stashed));
  }
  if (liveForm.state.text !== 'Newer draft + typed during await' || liveForm.state.attachments.length !== 2 || liveForm.state.links[0] !== 'https://example.com/b') {
    throw new Error('concurrent edits during reload were lost: ' + JSON.stringify(liveForm.state));
  }
  // 8. Explicit Restore refuses while occupied (never overwrites newer draft), succeeds once cleared, and Discard works
  const refused = ctx._restoreStashedFollowUpDraft(liveForm, 'HS245', 0);
  if (refused.ok || refused.reason !== 'occupied' || liveForm.state.text !== 'Newer draft + typed during await') {
    throw new Error('restore should refuse while occupied: ' + JSON.stringify(refused));
  }
  if (!ctx._discardStashedFollowUpDraft(liveForm, 'HS245', 1) || ctx.getCancelledFollowUpDrafts('HS245').length !== 1) {
    throw new Error('discard failed');
  }
  liveForm.state.text = ''; liveForm.state.attachments = []; liveForm.state.links = [];
  const restored = ctx._restoreStashedFollowUpDraft(liveForm, 'HS245', 0);
  if (!restored.ok || liveForm.state.text !== 'Old note' || liveForm.state.attachments[0].name !== 'a.png' || ctx.getCancelledFollowUpDrafts('HS245').length !== 0) {
    throw new Error('explicit restore into empty composer failed: ' + JSON.stringify({ restored, state: liveForm.state }));
  }
  console.log('LINK_PASTE_OK');
});
}).catch((e) => { console.error(e); process.exit(1); });
"""
        res = subprocess.run(["node", "-e", probe], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertIn("LINK_PASTE_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
