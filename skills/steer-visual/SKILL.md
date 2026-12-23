---
name: steer-visual
description: "Build, lint, and render useful native 390px @3x visuals for Steer cards: real screenshots, measured numbers and before/after comparisons the operator can decide from, as self-contained HTML/CSS or inline SVG themed with the live `--steer-*` tokens via `steer visual theme` / `steer visual check` / `steer visual render`. Use whenever the operator taps 'Show visual', when attaching a UI diff, design study, chart, architecture diagram, state machine or timeline to a Steer card, or before shipping any visual to Steer."
---

# Steer Visual

A visual earns its place when the operator can decide from it on a phone without rereading the card. It is evidence, not a prettier summary. Ship nothing that fails `steer visual check` or your own look at the rendered PNG.

**Skip it** when words already settle the card (a plain Yes/No, one number, a step to do) or you have nothing real to show. Always draw when the operator taps `Show visual`. Pick the form by the question:

| Question | Form |
|---|---|
| What does it look like, or what changed on screen? | Real screenshot, `Today` above `Proposed` |
| Which is bigger, or how far from the limit? (3+ values) | Bars on one scale |
| Which option wins on 2+ criteria, or what are the exact values? | Table, short cells |
| What connects to what, or in which order? | Diagram, only if no screenshot can show it |

## 1. Usefulness Bar (Pass Before You Draw)

1. **Ask first.** The top 830 CSS px (the first phone screen) hold the card's question in one line, the options as short labels and the recommended one marked. Evidence comes after, and every section must help answer that question: cut any that would not change the choice.
2. **Show the real thing before any abstraction.** The actual screen (a real screenshot, or the screen rebuilt at true size with its real copy and labelled `reconstructed`), the actual output, the numbers you measured. Boxes and arrows come second, and only for structure nobody can photograph.
3. **Placeholders are not real.** Stand-in art, sample text and invented figures do not pass rule 2. Use the real one, or label it `placeholder` on the frame itself.
4. **Numbers are measured and carry a denominator.** `9 of 24 pass`, never "some". Run the audit or command, say what you counted and what you left out. When the claim is "this touches N things", chart all N on one zero-based scale, not a sample.
5. **Anything that changes gets a comparison.** `Today` above `Proposed`: same content, same frame, same scale. Draw Today from the live thing, including the failure the operator actually hits (the real error text, the clipped field, the red number).
6. **Point at what to look at.** Each exhibit carries a tag (state, viewport or unit) and a one or two line caption naming the thing to notice with its number (`44px target`, `3 of 12 fail`). Several things in one frame → numbered callouts keyed below it.
7. **Mark what is not real yet.** Stamp `Proposal · not shipped`. Say which values are proposed and which are live, what still needs proof. Close with a provenance line: source, date, commit.
8. **Say each finding once, inside a length budget.** A decision visual runs about 1,500 CSS px. A headline, tiles, a chart and a table that all make the same point are three too many. Go longer only when every extra section is evidence the decision needs.
9. **The words test.** Cover every frame, mark and number. If what is left still tells the whole story, it is a text recap and belongs in the card's `context`. No section may be only rows of label plus sentence, quoted text in a box is still text, and the options appear once (rule 1), never again as a list of sentences.

## 2. Tools and Render

- **Self-contained HTML/CSS or inline SVG** (one file, zero CDN, zero JS, works offline on every UID). Steer ships no charting library: draw marks with `<rect>`, `<line>`, `<path>` and `<text>`.
- **Real screenshots** embedded as `data:` URIs (the renderer reads no sibling files). Capture phone screens at 390px: Steer's own UI from `python3 deck_pwa.py --demo` + `?demo_view=catalog|skeleton|...`, other products from their dev or preview build. Desktop screens: a reduced full frame tagged with its true size, then a crop of the changed region at readable scale.
- **Mermaid** only for small flow/state diagrams, theme-styled with `--steer-*` tokens, `>= 12px` type, `<= 9` nodes (`steer visual check` emits a non-blocking `mermaid-style-check` reminder; prefer inline SVG).

Render natively at **390 CSS px @3x (`1170px` wide PNG)** in headless offline Chrome:
```bash
steer visual check visual.html
steer visual render visual.html --out visual.png
```
The height fits the content, up to 4,000. A `--height` that would cut it off is refused with the height it needs.

## 3. Native Steer Palette Tokens

`steer visual render` auto-injects the operator's **active PWA theme** (Dither, Kyoto or Paper, light or dark) as `--steer-*` custom properties. Write colours as variables and every visual matches the deck it lands in:

| Variable | Use |
|---|---|
| `var(--steer-bg)` | full-bleed ground |
| `var(--steer-card)` / `var(--steer-surface)` | panels, row bands, screen frames |
| `var(--steer-border)` | `0.5–1px` hairlines |
| `var(--steer-ink)` / `var(--steer-body)` | headline / primary text |
| `var(--steer-muted)` | secondary labels (check contrast on `--steer-bg`) |
| `var(--steer-accent)` | the single focal accent: the proposed or recommended thing |
| `var(--steer-action)` | info / action marks |
| `var(--steer-warn)` / `var(--steer-danger)` | watch / fail states only: Today's failure, a pending stamp |

- `steer visual theme` prints the active theme (`--css` for a `:root {}` block, `--json` for tools); `--theme kyoto` (or `dither-light`, `paper-dark`, …) previews another. `steer visual check` resolves the same theme, so contrast linting sees through `var(--steer-*)`.
- Do not redefine `--steer-*` yourself. Pass `--no-auto-theme` to `steer visual render` only for a visual that must keep fixed colours; fixed hex values for raster tools are in [references/static-palette.md](references/static-palette.md).
- A screenshot keeps its own colours. Never tint or re-theme the real thing.

## 4. Craft Rules (Pass/Fail)

1. **Headline IS the conclusion:** a declarative takeaway in `>= 18px` bold with `text-wrap: balance` (*"Steer runs at 50 MB RSS — 3× under ceiling"*, never *"Resource Usage Chart"*), optionally under a `12px` muted eyebrow. Section heads are conclusions too (*"Half the fields already grow"*).
2. **Native 390px full-bleed square canvas:** design at `390px` (`viewBox="0 0 390 H"`, `width: 390px`). Full-bleed root background with **zero outer `border-radius` or `rx`** (Steer's card frame rounds the corners). Leave ~`44px` of ground above the first line so the full-screen Lightbox clears the status bar.
3. **Type and contrast:** `>= 13px` primary labels, `>= 12px` for anything else. At most 2 font families (system sans + mono for code and IDs), no thin weights. `>= 4.5:1` text contrast against its ground.
4. **Tabular numerals:** `font-variant-numeric: lining-nums tabular-nums` on every number, KPI, axis and timestamp.
5. **Frames are for real things:** a border or panel means "this is a screen, an output or a callout". Everything else separates with `0.5–1px` hairlines and space; no nested cards, heavy grids or decorative borders.
6. **Direct labels:** names and values sit beside their marks, no detached legend beyond a two-colour key. Never rotate labels; never centre multi-line prose.
7. **Zero external network:** fonts and images inline. No external `http(s)://` in `src`, `href`, `@import` or `url()`.

## 5. Blueprints

- **Decision study (any card that asks the operator to choose a design, behaviour or policy):** about 1,500px. First screen: stamp, the ask with its options and the recommended one marked, verdict headline, the one number or exhibit that most justifies it. Then one `Today` / `Proposed` pair, tagged and captioned, and a provenance line. A card with several questions may run to 4,000px, one section of evidence per question, drawn from: audited KPI tiles, the full inventory as bars on one scale, what is kept, proposed values against live ones, an options × criteria table, build shape (`<= 4` real component names) and rollout. Template: [references/decision-study.md](references/decision-study.md).
- **Before/after UI diffs:** real 390px screenshots stacked vertically (side by side only if each half stays crisp at ~190px), `Today` first. Numbered callouts on the changed pixels, keyed in a line each below the frame.
- **Metrics & comparisons:** horizontal bars, category label **above** the bar, value **at the end** (never overlaid on a short bar), every bar 0-anchored on one shared scale. Slope chart only for 2–3 points.
- **Scorecard (health and audits, never a decision by itself):** every item checked as a row with its measured value, its limit, and a bar or pass/fail mark against that limit; totals on top. A row with no measurement is prose.
- **Architecture, state machines, timelines:** top to bottom, `<= 9` nodes named after real components, one idea per node, 1–2 accent focal nodes, edge labels directly on lines. Match specs and statecharts verbatim. These explain the evidence; they do not replace it.
- **Status rollup (catch-ups, status cards):** one scroll, as long as its items need (up to ~3,200px), four blocks in the card's order:
  1. **Header:** muted eyebrow `WORKSPACE · AS OF HH:MMZ · SINCE HH:MMZ` → conclusion headline → 3–4 `tabular-nums` KPIs (shipped since last, on you, prod errors, open → done).
  2. **On you:** one row per item — status dot, the thing named in words, 1-line ask, recommended choice in the accent, and a real 390px UI or email thumbnail wherever the decision is about something visible. Empty → *"Nothing needs you."*
  3. **Progress against plan:** one bar per active project, **0-anchored** % done with milestone name and a deadline tick; below it a gate matrix (CI → review → gate → live) for in-flight work, rows named in words.
  4. **Next / Watch:** timeline of what lands next with expected times → *Waiting on others* (who, what they raised, how we answered) → 24h health in one line.

## 6. Hard Bans (Auto-Reject)

- **Text recaps rendered to PNG:** anything that fails the words test. Step lists, option lists, "names and jobs" rows and boxes that hold sentences are still lists; dots, numerals and hairlines do not turn them into a visual.
- **Grey-box wireframes or placeholder art** where the real screen or output exists; unlabelled reconstructions or placeholders.
- **Unmeasured claims:** "faster", "most", a total with no denominator, a `Today` state you did not look at.
- **Unstyled Mermaid box soup** (default grey rounded boxes, random arrows, `> 9` nodes) and desktop-shrunk SVGs (`viewBox` wider than `420px`).
- **Drop shadows, 3D effects, rainbow gradients, dual-axis charts, pies with `> 5` or near-equal slices, bars that do not start at 0.**
- **Rotated labels, `< 12px` type, `< 4.5:1` text, rounded root backgrounds.**
- **Bare-ID rows** (labelled only by a ticket, PR or card code); name the thing in words, IDs second.
- **More than one accent colour** (warn/danger only for semantic states).

## 7. Mandatory Pre-Attach Gate

1. `steer visual check visual.html` passes with zero errors; resolve its contrast, `tabular-nums`, font-count and `root-border-radius` warnings.
2. `steer visual render visual.html --out visual.png` produces the `1170px`-wide PNG offline.
3. Open `visual.png` and look at it: zero clipped labels, zero overlapping text, screenshots crisp, comfortable phone legibility.
4. Re-run the usefulness bar against the PNG alone: the ask and the recommended option are in the top 830px, nothing is said twice, and you can name its real exhibit, its comparison and its measured numbers. If you cannot, fix the visual, not the caption.
5. Attach with `steer ask ... --attach visual.png --send` (or `--attach visual.svg` for pure inline SVG).
