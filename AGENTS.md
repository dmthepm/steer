# Steer Agent & Design Engineering Guide

Steer is a zero-build mobile PWA and native Herdr Desktop decision deck built on Python's standard library, SQLite WAL, plain CSS, and plain JS. Read `docs/DESIGN.md` before changing any UI surface, token, or interaction.

## The Rule: where a new behavior goes

- Must happen when nobody is thinking about it: a small built-in check, no AI.
- A fact someone needs: a CLI command.
- Takes judgment: a few lines in a skill.
- Must be enforced: the operating system or the vendor, not Steer.

Before building any of these, check whether an existing command, skill, or vendor feature already does it.

## 1. Architecture Boundaries

- **Zero build, zero CDN:** No npm, no bundler, no external scripts/fonts/stylesheets. Every static file in `static/index.html` must be allowlisted in `static_assets.py`.
- **3-layer CSS contract (`tokens.css` → `components.css` → `themes.css`):**
  - `static/css/tokens.css`: `:root` custom properties only (surface, ink, borders, spacing, radii, z-index, motion).
  - `static/css/components.css`: all layout and component rules reading tokens; theme-specific component skins live in the closing `html[data-theme="<name>"]` block.
  - `static/css/themes.css`: variable palettes only (`--*` and `color-scheme`). Never style a component selector here. Dither is the `tokens.css` base; Kyoto and Paper live here.
- **Self-contained shared primitives:** Put reusable gestures and UI widgets in `static/js/primitives.js` (zero third-party runtime dependencies). Mirror `shared/steer_core.js` and `shared/steer_bus.js` byte-identically into `herdr/steer/`.
- **Security & privacy:** Never commit private IPs, personal emails/names, tailnet hostnames, or local home paths. Never interpolate dynamic text into inline `onclick="..."` JS strings; use `data-*` attributes or event listeners. Always keep `deck_pwa.py --demo` strictly loopback-only (`127.0.0.1`).

## 2. Modern Web Platform First

Prefer native browser primitives over brittle JS layout hacks:
- Use `position: fixed; inset: 0;` for full-screen sheets and expanded backdrops. Never use `100dvh` on fixed overlays (only `@media (display-mode: standalone) { .detail-page { height: 100vh; } }` is permitted). Never add `apple-mobile-web-app-status-bar-style=black-translucent`.
- Always preserve `env(safe-area-inset-top)` and `env(safe-area-inset-bottom)` even when `visualViewport.offsetTop > 0` (iOS keyboard open).
- Use `:has()`, `text-wrap: balance` on display titles, `font-variant-numeric: lining-nums tabular-nums` on all metrics/counters/timestamps, and compositor-only `transform`/`opacity` transitions.
- Every motion/animation must have a `@media (prefers-reduced-motion: reduce)` fallback.

## 3. Executable Craft & A11y Pass (Required Before Every UI PR)

One owner finishes the feature AND its last 10% of craft—never hand off rough states:

1. **Prototype in live `--demo` code:** Inspect `?demo_view=catalog` (tokens, all 4 card types, tiles, controls, skeleton) across **Dither, Kyoto, and Paper** in both light and dark modes.
2. **Cold start & layout stability:** Check `?demo_view=skeleton`—no blank void, no stray `.brand-status-dot` while text is empty, zero vertical header shift when state hydrates.
3. **Accessibility (`a11y`):**
   - `>= 4.5:1` contrast for body/label ink (`>= 3:1` for large text and non-text UI marks) across all 5 resolved schemes (`tests/test_theme_tokens.py`).
   - Comfortable mobile tap targets (`>= 44×44px` hit area on primary controls, `>= 30×30px` minimum with clear spacing on compact header icons).
   - Visible keyboard `:focus-visible` outlines, semantic `<button>` / ARIA labels on every icon-only control, and intact background scroll lock (`_syncBodyOverflow()`) behind sheets/modals.
4. **390px visual & behavioral proof:** Verify at `390×844` (mobile) with zero console errors, zero JS exceptions, and real optical inspection of rendered screenshots for any layout/visual change.
5. **Visual skills:** When generating charts, scorecards, or diagrams for Steer cards, follow `skills/steer-visual/SKILL.md` and pass `steer visual check` + `steer visual render` + optical inspection before attaching.

## 4. CLI & Skills Contract (New-Verb Bar)

Keep the `steer` CLI surface small and every skill verified against live `steer_cli.build_parser()`:
- **Prefer a flag on an existing verb or a `steer doctor` check** over adding a new top-level verb.
- **4-part bar for any new top-level verb:**
  1. An existing agent caller has worked around the gap 3+ times in real use.
  2. Full `--json` output support alongside human-readable output.
  3. Complete skill documentation (or `skills/steer-setup/references/operator-cli.md` for operator-only verbs), within skill line budgets (`<= 150` lines for agent-facing `SKILL.md`, `<= 120` lines for `kind: routine` skills, single-line `description`).
  4. `tests/test_skill_contract.py` stays green (every documented `steer ...` verb/subverb/flag parses against live `steer_cli.build_parser()`, and every top-level verb is documented).

## 5. Required Verification Commands

```bash
python3 -W error::SyntaxWarning -m unittest discover -s tests -p "test_*.py"
node --test herdr/steer/tests/*.mjs
node --test edge/watchdog/test_watchdog.mjs
find static/js shared herdr/steer edge -name '*.js' -o -name '*.mjs' | xargs -n1 node --check
git diff --check
```
