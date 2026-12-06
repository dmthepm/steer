---
name: steer-visual
description: "Design, lint, and render crisp native 390px @3x mobile visuals for Steer cards using Observable Plot or hand inline SVG plus `steer visual check` / `steer visual render`. Use whenever the operator taps 'Show visual', when attaching a chart, architecture diagram, state machine, timeline, or UI diff to a Steer card, or before shipping any visual to Steer."
---

# Steer Visual

A pass/fail checklist for visuals read on a phone at **390 CSS px** in dark and light themes. Every rule below is testable; ship nothing that fails `steer visual check` or your own optical inspection.

## 1. Pick the Right Tool

Two tools cover ~95% of Steer visuals — pick one:
- **Observable Plot** (bundled locally, zero CDN): metrics, comparisons, horizontal bar charts, slopes (2–3 points), sparklines, and data timelines.
- **Hand-written inline SVG** (one self-contained HTML or SVG file, zero CDN): architecture diagrams, data flows, state machines, event timelines, and before/after UI diffs.
- **Tasteful Mermaid** (permitted with style check): allowed for small flow/state diagrams **only** when theme-styled to match Steer at `390px` with `>= 12px` type, `<= 9` nodes, zero external CDNs, and clear hierarchy (`steer visual check` emits a non-blocking `mermaid-style-check` reminder; still prefer Observable Plot for charts and hand inline SVG for custom layouts).

Render every HTML/SVG visual natively at **390 CSS px @3x (`1170px` wide PNG)** using headless offline Chrome via:
```bash
steer visual check visual.html
steer visual render visual.html --out visual.png --height 640
```
Then **always inspect the rendered PNG with `read_file`** before attaching it with `steer ask --attach visual.png` (or `--attach visual.svg` for pure inline SVG).

## 2. Global Pass/Fail Rules

1. **Native 390px full-bleed square canvas:** Design at `390px` (`viewBox="0 0 360 H"` or `390 H`, `width: 390px`). Paint a **full-bleed square root background** with **zero outer `border-radius` or `rx`** on the root container/background rect (Steer's card frame handles rounding cleanly; rounded root corners cause white corner artifacts). Leave ~`44px` of top canvas breathing room in the visual's own background color so edge-to-edge full-screen iPhone lightbox view flows seamlessly behind the status bar with zero bars. Never draw a desktop diagram and shrink it down.
2. **Minimum type:** `>= 12px` for labels/annotations, `>= 14px` for titles. Regular/semibold sans-serif, sentence case, high-contrast ink. No thin or ultra-condensed weights.
3. **Tabular numerals:** Set `font-variant-numeric: lining-nums tabular-nums` on all numbers, KPIs, and axes.
4. **Hairlines, not boxes:** Use `0.5px`–`1px` hairlines for rules and ticks. Drop heavy grids, nested card frames, and decorative borders.
5. **Direct labels, not detached legends:** Put category names and values directly beside marks. Never rotate axis labels; never center-align prose.
6. **One accent, muted rest:** Highlight at most 1–2 focal series or nodes with one accent color; keep everything else neutral/muted.
7. **Zero external network / CDN:** Bundle local fonts and code inside the file. **Zero** Google Fonts, jsDelivr, esm.sh, or external `http(s)://` `src`/`href`/`@import`/`url()`.
8. **Light & dark parity:** Derive dark and light variants from the same data — invert ground and ink, keep the single accent, verify contrast.

## 3. Rules by Content Type

- **Metrics & comparisons:** Horizontal bar chart. Put the category label **above** the bar and the value **at the end** in `>=12px` tabular numerals (never overlay labels on short bars). Use a slope chart only for 2–3 points.
- **Architecture & data flows:** Stack **top to bottom**. Keep `<= 9` nodes, one idea per node, 1–2 accent focal nodes, edge labels in `>=12px` sans directly on lines, zero shadows.
- **State machines & timelines:** Run time/state **top to bottom** (or numbered markers with a crisp key below). Plain labeled nodes and edges — never pill soup. If a spec/statechart exists, match it verbatim.
- **Before/after UI diffs:** Use **real screenshots**, stacked vertically (side-by-side only if each half remains crisp at ~190px). Call out the exact changed pixels with a short caption — never a prose wall inside a card.

## 4. Hard Bans (Auto-Reject)

- **Unstyled Mermaid box soup & generic AI clutter** (default gray rounded boxes, random arrows, multi-hue clutter, `> 9` nodes).
- **Desktop-shrunk D2 or wide SVGs** (`viewBox` width `> 420px` scaled into 390px).
- **Drop shadows (`<feDropShadow>`, `drop-shadow()`), 3D effects, and rainbow gradients.**
- **Dual-axis charts** (use small multiples or an indexed series instead).
- **Pie charts with `> 5` slices** or near-equal slices.
- **Rotated labels, `< 12px` type, or walls of prose inside rounded cards.**

## 5. Mandatory Pre-Attach Gate

1. Run `steer visual check visual.html` (passes with zero errors).
2. Run `steer visual render visual.html --out visual.png --height <H>` (produces verified `1170px`-wide PNG offline).
3. Visually inspect `visual.png` via `read_file` to confirm zero clipped labels, zero overlapping text, legible type at phone scale, and clear focal hierarchy.
4. Attach with `steer ask ... --attach visual.png --send` (delivers a true native PNG directly into Steer's `<img>` card preview & edge-to-edge native lightbox — never an iframe wrapper!) or `--attach visual.svg` for pure inline SVG.
