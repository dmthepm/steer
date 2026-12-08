---
name: steer-visual
description: "Design, lint, and render crisp native 390px @3x mobile visuals for Steer cards using hand-written inline SVG or self-contained HTML/CSS themed with the operator's live `--steer-*` tokens, plus `steer visual theme` / `steer visual check` / `steer visual render`. Use whenever the operator taps 'Show visual', when attaching a chart, architecture diagram, state machine, timeline, or UI diff to a Steer card, or before shipping any visual to Steer."
---

# Steer Visual

A studio-grade pass/fail playbook for visuals read on a phone at **390 CSS px** in dark and light themes. Every rule below is testable; ship nothing that fails `steer visual check` or your own optical inspection.

## 1. Pick the Right Tool

One tool covers ~95% of Steer visuals:
- **Hand-written inline SVG & self-contained HTML/CSS** (one file, zero CDN, zero JS bundles, works 100% offline on every UID): metrics, horizontal bar charts, slopes (2–3 points), sparklines, scorecards, architecture diagrams, data flows, state machines, event timelines, and before/after UI diffs. Steer ships no charting library — draw marks directly with `<rect>`, `<line>`, `<path>` and `<text>`.
- **Tasteful Mermaid** (permitted with style check): allowed for small flow/state diagrams **only** when theme-styled with the `--steer-*` tokens at `390px` with `>= 12px` type, `<= 9` nodes, zero external CDNs, and clear hierarchy (`steer visual check` emits a non-blocking `mermaid-style-check` reminder; still prefer hand-written inline SVG).

Render every HTML/SVG visual natively at **390 CSS px @3x (`1170px` wide PNG)** using headless offline Chrome via:
```bash
steer visual check visual.html
steer visual render visual.html --out visual.png --height 640
```
Then **always inspect the rendered PNG with `read_file`** before attaching with `steer ask --attach visual.png --send` (or `--attach visual.svg` for pure inline SVG).

## 2. Native Steer Palette Tokens (Use These First)

`steer visual render` auto-injects the operator's **active PWA theme** (Classic, Forest, Kyoto, Paper, Ceramic or Dither, light or dark) as `--steer-*` CSS custom properties before Chrome renders. Write colours as variables and every visual matches the deck it lands in:

| Variable | Use |
|---|---|
| `var(--steer-bg)` | full-bleed ground |
| `var(--steer-card)` / `var(--steer-surface)` | panels, row bands |
| `var(--steer-border)` | `0.5–1px` hairlines |
| `var(--steer-ink)` / `var(--steer-body)` | headline / primary text |
| `var(--steer-muted)` | secondary labels (check contrast on `--steer-bg`) |
| `var(--steer-accent)` | the single focal accent |
| `var(--steer-action)` | info / action marks |
| `var(--steer-warn)` / `var(--steer-danger)` | watch / fail states only (WCAG AA on their scheme) |

- `steer visual theme` prints the active theme and its values (`--css` for a `:root {}` block, `--json` for tools); `--theme kyoto` (or `classic-light`, `paper`, …) previews another one.
- `steer visual check` resolves the same theme, so WCAG contrast linting sees through `var(--steer-*)`.
- Do not redefine `--steer-*` yourself (your own `:root` rule would override the operator's theme). Pass `--no-auto-theme` to `steer visual render` only for a visual that must keep fixed colours.

Static fallback (raster tools or anywhere CSS variables cannot reach):

| Role | Dark (Kyoto / Classic Dark) | Light (Classic) | Min Contrast |
|---|---|---|---|
| Ground (full-bleed) | `#121520` / `#111110` | `#FAF7F2` | — |
| Surface / row band | `#1A1E2D` / `#20201E` | `#F3EEE5` | subtle separation |
| Hairline rule (`0.5–1px`) | `#2B3146` / `#2D2D2A` | `#E6DFD3` | structural only |
| Primary ink | `#F2F0EC` | `#1A1816` | `>= 13:1` (AAA) |
| Secondary / muted ink | `#A9A59D` | `#5E584F` | `>= 5.5:1` (AA+) |
| Single focal accent (Teal) | `#2FA89F` | `#1B7570` | `>= 4.5:1` |
| Watch / warn (Amber) | `#E5A95C` | `#9A5618` | `>= 4.5:1` |
| Urgent / fail (Coral) | `#F08A7B` | `#B33A2B` | `>= 4.5:1` |
| Action / info (Cobalt) | `#8AB4FA` | `#1D4ED8` | `>= 4.5:1` |

Use **at most one focal accent** plus neutral ink/muted tones (add coral/amber only for semantic pass/warn/fail states).

## 3. Global Pass/Fail Rules

1. **Headline IS the conclusion:** Lead with a declarative 1-line takeaway in `>= 18px` bold (`text-wrap: balance`, e.g., *"Steer runs at 50 MB RSS — 3× under ceiling"*, never *"Resource Usage Chart"*), optionally paired with a `12px` muted eyebrow/context line.
2. **Native 390px full-bleed square canvas:** Design at `390px` (`viewBox="0 0 360 H"` or `390 H`, `width: 390px`). Paint a **full-bleed square root background** with **zero outer `border-radius` or `rx`** (Steer's card frame rounds corners; rounded roots cause white corner artifacts). Leave ~`44px` top canvas breathing room in the visual's ground color so full-screen iPhone Lightbox flows cleanly behind the status bar.
3. **Typography & contrast (WCAG AA enforced):**
   - `>= 18px` bold title, `>= 13px` primary labels, `>= 12px` minimum for any label/annotation/tick.
   - Max **2 font families** (system UI sans + monospace for code/IDs). No thin or ultra-condensed weights.
   - `>= 4.5:1` text contrast against ground (`steer visual check` warns on low-contrast hex text pairs).
4. **Tabular numerals everywhere:** Set `font-variant-numeric: lining-nums tabular-nums` on every number, KPI, percentage, axis, and timestamp (`steer visual check` flags missing `tabular-nums` on numeric visuals).
5. **Hairlines, not boxes:** Use `0.5px`–`1px` hairlines for rules and dividers. Drop heavy grids, nested card frames, and decorative borders.
6. **Direct labels, not detached legends:** Place category names and values directly beside marks. Never rotate axis labels; never center-align multi-line prose.
7. **Zero external network / CDN:** Bundle local fonts and code inline. **Zero** Google Fonts, jsDelivr, esm.sh, or external `http(s)://` `src`/`href`/`@import`/`url()`.

## 4. Six Proven 390px Blueprints

- **Scorecard (decisions, audits, health):** Conclusion headline → 3–5 hairline rows (`status dot + label` left, bold `tabular-nums` value + compact delta right) → 1-line recommendation strip.
- **Metrics & comparisons:** Horizontal bar chart. Category label **above** the bar, value **at the end** in `>= 12px` tabular numerals (never overlay labels on short bars). Use a slope chart only for 2–3 points.
- **Architecture & data flows:** Stack **top to bottom**. `<= 9` nodes, one idea per node, 1–2 accent focal nodes, edge labels in `>= 12px` sans directly on lines, zero shadows.
- **State machines & timelines:** Run time/state **top to bottom** (or numbered markers with a crisp key below). Plain labeled nodes and edges — never pill soup. Match specs/statecharts verbatim.
- **Before/after UI diffs:** Use **real 390px screenshots** (`python3 deck_pwa.py --demo` + `?demo_view=catalog|skeleton|...`), stacked vertically (side-by-side only if each half remains crisp at ~190px). Call out the exact changed pixels with a short caption — never a prose wall.
- **Status rollup (catch-ups, status cards):** One tall 390px @3x Kyoto-style scroll in `var(--steer-*)` tokens (~1,800–3,200px), four blocks in the card's order:
  1. **Header:** muted eyebrow `WORKSPACE · AS OF HH:MMZ · SINCE HH:MMZ` → conclusion headline (*"2 calls need you; Settings ships tonight"*) → 3–4 `tabular-nums` KPIs (shipped since last, on you, prod errors, open → done).
  2. **On you:** one row per item — status dot, the thing named in words, 1-line ask, recommended choice in the accent. Embed a real 390px UI or email thumbnail where the decision is visual. Empty list → one calm line: *"Nothing needs you."*
  3. **Progress against plan:** one bar per active project, label above, **0-anchored** % done with milestone name and a deadline tick on the bar; below it a gate matrix (CI → review → gate → live) for in-flight work, rows named in words.
  4. **Next / Watch:** top-to-bottom timeline of what lands next with expected times → *Waiting on others* (who, what they raised, how we answered) → 24h health in one line.

## 5. Hard Bans (Auto-Reject)

- **Unstyled Mermaid box soup & generic AI clutter** (default gray rounded boxes, random arrows, multi-hue clutter, `> 9` nodes).
- **Desktop-shrunk D2 or wide SVGs** (`viewBox` width `> 420px` scaled into 390px).
- **Drop shadows (`<feDropShadow>`, `drop-shadow()`), 3D effects, and rainbow gradients.**
- **Dual-axis charts** (use small multiples or an indexed series instead).
- **Pie charts with `> 5` slices** or near-equal slices.
- **Rotated labels, `< 12px` type, low-contrast muted text (`< 4.5:1`), or rounded root backgrounds.**
- **Text recaps rendered to PNG** (a bullet list or paragraph screenshotted as a "visual"); put prose in `context` and draw marks instead.
- **Bars that do not start at 0** (truncated or distorted scales).
- **Bare-ID rows** (a row labelled only by a ticket, PR or card code); name the thing in words, IDs only as secondary labels.
- **More than one accent colour** (warn/danger only for semantic states).

## 6. Mandatory Pre-Attach Gate

1. Run `steer visual check visual.html` (themed with the operator's active palette; passes with zero errors; resolve any WCAG contrast, `tabular-nums`, font-count, or `root-border-radius` warnings).
2. Run `steer visual render visual.html --out visual.png --height <H>` (produces verified `1170px`-wide PNG offline).
3. Visually inspect `visual.png` via `read_file` to confirm zero clipped labels, zero overlapping text, crisp focal hierarchy, and comfortable phone legibility.
4. Attach with `steer ask ... --attach visual.png --send` (delivers a true native PNG directly into Steer's `<img>` preview & edge-to-edge native Lightbox) or `--attach visual.svg` for pure inline SVG.
