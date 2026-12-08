# Steer Design System

Canonical UI, data-shaping, and interaction contract shared by the **Mobile PWA** (`static/`), **CLI** (`steer_cli.py`), and **Herdr Desktop Mod** (`herdr/steer/`). Every surface consumes the same server-computed view model (`deck_views.py`), pure-JS helpers (`shared/steer_core.js`), icon kit (`shared/icons/*.svg`), and semantic tokens (`shared/design-tokens.json`).

---

## 1. The Four Core Primitives

Every open card on the deck belongs to exactly one primitive:

| Primitive | Backend `kind` / Signal | Left Rail & Accent | Primary Operator Actions |
|---|---|---|---|
| **Decision** | `question` (or `approval`) | Accent token (`--approve` / `t.accent`) | Stacked `A/B/C` options (recommended highlighted) or `Yes` / `No`, plus `Reply` / `Steer…` and `Snooze` |
| **Action** | `action` | `3.5px` cobalt rail (`--action-rail` / `t.ansi4` light, `t.ansi12` dark) | `✓ Done`, `Save for later` / `Move to deck`, `Reply` (and desktop `Open shell`) |
| **Living Alert** | `alert_meta` present | `3.5px` severity rail (`urgent` red, `watch` amber, `resolved` green) | `✓ Got it`, `Reply`, and `Ask agent to close in Sentry` (unresolved Sentry alerts) |
| **FYI** | `notice` | Neutral border (`--border` / `t.border`) | `✓ Got it` and `Reply` (equal-height row) |

Rules:
- Action cards are **device-neutral** — describe effort or context with optional `--hint` (`~60s`, `sudo`, `sentry.io`), never hardcoded device routing.
- Action card borders never inherit warm Decision flash colors (`.card.is-action.is-new-flash` and `.is-focus-flash` stay cobalt across all 5 themes).
- Detail navbars keep only `Owner` + primary kind badge (`ACTION` / `ALERT`); optional hints render on the timestamp/meta row below the navbar with `white-space: nowrap; flex-shrink: 0` so badges never wrap onto 2 lines.

---

## 2. Strict 2-Tier Progressive Disclosure

Never duplicate Detail content onto the Feed. Each tier has a strict vertical budget:

### Tier 1A — Feed / Queue Card (Mobile PWA & Herdr `380px` Drawer)
- **Header:** Workspace owner, kind pill, optional single-line hint pill, relative age.
- **Subject:** Bold headline (1–2 lines).
- **Summary:** Either a 1–2 line clamped `Unblocks:` box (Action), a 1–2 line `feed_summary` (Decision/FYI), or the compact severity metrics + `Plain-English breakdown` (Alert). Omit `body` when `Unblocks` or `subject` already covers it.
- **Detail cue (Action):** Single compact tappable pill summarizing hidden content (`3 steps · Commands & details ›`, `2 steps · Details ›`, or `Commands & details ›`). **Never** render step lists, link chip rows, or fenced code blocks on the feed card.
- **Action row:** Primary tactile buttons (`46px` mobile / `28px` GPUI) always visible above the fold without scrolling.

### Tier 1B — Mission Control Master-List Row (Herdr Resizable Left Rail beside Live Detail)
- Tight `~68–76px` scannable row with instant 50ms primitive contrast:
  - **Action:** `3px` cobalt left rail + outlined cobalt `ACTION` pill + neutral hint pill (`~4m`) + cobalt-tinted stacked `Unblocks:` in Detail.
  - **Decision:** clean border (no cobalt rail; crimson rail only if urgent) + distinct teal/emerald `DECISION` pill (`ansi6`/`done`, never the same blue as Action).
  - **Alert:** `3px` crimson/amber/green left rail + colored severity pill + neutral `ALERT` pill.
  - **FYI:** clean border + quiet neutral `FYI` pill.
- Left rail defaults to `264px`, drags smoothly between `180px` and `440px` (persisted in `localStorage` on drag-end, double-click resets), and auto-clamps on narrow windows so Detail keeps `>=300px`. Full Detail updates immediately in the adjacent pane as selection moves.

### Tier 2 — Card Detail View (`GET /api/item/<code>`)
- Full unclamped `Unblocks:` callout and full `body`.
- **Numbered Action Steps (`1. 2. 3.`) — Detail Only, Zero Checkboxes:**
  - Interactive `localStorage` step checkboxes (`steer:action-steps:*`) are intentionally removed everywhere (PWA and Herdr). Action cards are fast human steering nudges, not a local-only checklist app.
  - Render `action_meta.steps` as crisp numbered steps (`1`, `2`, `3` circular typographic badges) inside Card Detail only.
  - The **My Actions** shelf shows concise metadata (`3 steps · ~60s`), never checked counts.
- All links (Project links separated above child issues), inline `/media/` gallery + Lightbox, structured Context blocks rendered natively at sidebar type scale (never oversized GPUI `TextView.markdown()`), 1-tap Copy blocks (rendered once inline — never duplicated above Context), styled `>` draft-reply Copy callouts, collapsible Revisions, clickable Thread history, Follow-up composer, and `Fix & resend`.
- **First-Person Reply Receipt vs. Agent Update:** Closed/answered Detail cards render an unmistakable first-person receipt (`You replied`, `You chose A`, `You marked Done`, `You acknowledged`, `You approved`, `You declined`, `You held`) with a muted secondary delivery suffix (`✓ Delivered · 2:41 PM` / `Sending…`) and internal wire prefixes (`steer: `, `note: `) stripped from display text (never mutating stored wire text). Visually distinct from the amber `● Agent update · <sender>` banner so the operator never confuses their own reply with an agent status update.
- **Herdr GPUI Sidebar Type Scale:** `12.5px` semibold section headings, `12px` body/bullets/draft-reply quotes, `11.5px` mono code snippets, `10.5px` uppercase/label micro-captions, tight `6px` vertical rhythm.

### Herdr Native Sidebar & Pane Durability
Steer's personal layout (`herdr/steer/layouts/steer.json`) keeps Herdr's shipped `sheet-side` (`part: "top" | "spaces" | "agents" | "foot"`) and `sheet-pane` verbatim rather than forking sidebar or pane-header mods, so remote machine lists, child helper trees, `Ctrl+P` search, drag-resizable dividers, right-click menus, and footer controls stay intact as Herdr evolves (only 2 custom mods install: `steer` and `steer-tabs`). Full contract: §12–§13.

---

## 3. Server-Computed View Model

`deck_views.py` enriches every serialized item in `/api/state`, `/api/deck`, and `/api/item/<code>` with canonical read-ready fields while preserving all raw fields for backwards compatibility:

- `feed_summary`: `str` — pre-deduped plain-text 1-line summary (omits body when `unblocks` or `subject` already conveys it).
- `copy_blocks`: `[{ label, lang, code }]` — fenced code blocks extracted from `body` and `context`.
- `context_blocks`: structured blocks parsed from `context` (`{ type: "heading", level: 1|2|3, text }`, `{ type: "paragraph", text }`, `{ type: "list", ordered: bool, items: [str] }`, `{ type: "code", label, lang, code }`, `{ type: "quote", text }`) so native GPUI surfaces render crisp sidebar typography with inline Copy buttons on both `code` and `quote` blocks without duplicating fenced code blocks.
- `step_count`: `int` — `len(action_meta.steps)` (0 for non-actions).
- `has_details`: `bool` — true when Detail has steps, body beyond `feed_summary`, context, links, or media.
- `has_commands`: `bool` — `len(copy_blocks) > 0`.
- `badges`: `[{ kind, label, tone }]` — normalized ordered badge descriptors (`kind`, `hint`, `urgency`, `revision`).
- `reply_receipt` (when `reply_text` is present): `{ actor_label, delivery_label, clean_text }` — first-person attribution (`You replied`, `You chose A`, `You marked Done`, `You acknowledged`, `You approved`, `You declined`, `You held`), crisp delivery suffix (`✓ Delivered`, `Sending…`), and display text with internal `steer: ` / `note: ` wire prefixes stripped.

`shared/steer_core.js` mirrors these exact pure functions (zero DOM, zero GPUI, zero `TextEncoder`/`TextDecoder`) as a safe client fallback for older payloads.

---

## 4. Shared Icon Kit (`shared/icons/*.svg`)

- 24 monochrome UI icons + 4 provider marks (`provider-claude`, `provider-codex`, `provider-agy`, `provider-jev`).
- Uniform geometry: `viewBox="0 0 16 16"`, `width="16"`, `height="16"`, `fill="none"`, `stroke="currentColor"`, `stroke-width="1.75"`, `stroke-linecap="round"`, `stroke-linejoin="round"`.
- Zero scripts, zero `<foreignObject>`, zero external `href`/`url()` references.
- Served to PWA at `/shared/icons/<name>.svg` (`^[a-z0-9-]+\.svg$` allowlist, `Content-Security-Policy: default-src 'none'`, `X-Content-Type-Options: nosniff`) and mirrored byte-for-byte into `herdr/steer/mods/steer/icons/` (verified by automated parity test).

---

## 5. Six-Theme Semantic Tokens (`shared/design-tokens.json`)

The PWA ships six themes (`classic` light/dark, `forest`, `kyoto`, `paper`, `ceramic`, `dither` Carbon dark / Riso paper light). Herdr Desktop maps the exact same semantic roles onto live `theme()` tokens so every user theme works automatically:

- **Decision:** `--approve` / `t.accent` (`--on-approve` / `t.solid_foreground`)
- **Action:** `--action`, `--action-rail`, `--action-bg`, `--action-border`, `--action-ink` / `t.ansi4` (light) or `t.ansi12` (dark)
- **Alert Urgent / Watch / Resolved:** `--alert-{urgent,watch,resolved}-*` / `t.blocked`, `t.ansi3`/`t.ansi11`, `t.done`
- **FYI:** `--border`, `--muted` / `t.border`, `t.muted`

**Dither** follows the OS scheme like Classic (`dither-dark` Carbon, `dither-light` Riso paper). Its chrome is neutral ink: `--approve` is the solid-ink Approve button and Hold is a hairline. Violet (`--dither`, also the palette's `approve` field, so `--steer-accent` in visuals) appears only in data and selection: 2px 8×8 ordered-Bayer fills on `.tile-fill`, the Balance horizon under the quote, the recommended option square, and square status pixels. No glow, shadow or gradient.

---

## 6. Keyboard Triage Contract (Desktop)

- **Global shortcuts (optional `herdr/steer/keys.json`):** `ctrl-shift-s` (toggle Terminals ⇄ Mission Control), `ctrl-shift-d` (Quick Dump), `ctrl-shift-i` (toggle the right Deck drawer), `ctrl-shift-a` (Open Actions focus mode), `ctrl-shift-y` (Open System on its smart segment, §19).
- **Focused Steer view (`focusable: true`):** `j`/`k` navigate cards, `a`/`b`/`c`/`1`–`9` pick option, `y`/`n` Yes/No, `d` Done, `g` Got it, `r` Reply, `s` Snooze, `p` Park/Unpark, `f` Fix & resend, `u` Undo, `t` toggle live agent peek (Mission Control), `x` hand off card to pinned terminal (`steer.handoff`), `Shift+Enter` Coding Mode on the card's agent pane, `Tab` cycle shelves, `Space` Lightbox, `Esc` back/close.
- **Palette:** the layout-level entries (Toggle Mission Control, Quick Dump, System, Toggle Deck drawer) live only in `steer-tabs/mod.json` (always shown in the Steer layout); `steer/mod.json` keeps `Steer — Decision Deck` and `Refresh Queue`, and still handles `steer.toggle_mode` / `open_dump` / `toggle_drawer` / `open_system` for `keys.json` `global` bindings without duplicate palette rows.
- **Routing (deviation from a literal `steer.*` global map, by Herdr design):** a `<mod>.<command>` key action reaches only *shown* copies of that mod, and the Steer layout keeps one of the two `steer` copies hidden in a stack at all times (drawer in `terminals`, Mission Control in `triage`). The `layout:steer` section therefore binds the four globals to the always-visible top bar (`steer-tabs.toggle_mode` …), which plans the layout commands; the `global` section keeps `steer.*` for the standalone right-dock mod, which handles the same names. `mod:steer` single keys arrive as `steer.<name>` via `nextCommand()` and share one router with `on_key_down` (same command from both sources within `150ms` runs once; ignored while a text field is open except `back`).

---

## 7. Universal 6-Second Undo

Destructive or state-changing actions (`decide`, `done`, `ack`, `steer`, `snooze`, `dump`, `park`, `waiting dismiss`) default to a `6s` undo window (`delay_seconds: 6`) surfaced in a single top Undo bar. Tapping **Undo** invokes the matching inverse route (`/api/undo`, `/api/unsnooze`, `/api/dump/undo`, `/api/item/<code>/park`) and restores the card immediately.

---

## 8. Workspace "Catch me up" (Status Rollup)

- `POST /api/workspace/<owner>/catchup` (authenticated, `application/json` CSRF guard, body `{}`) queues **one** structured prompt to that workspace's orchestrator listing the exact Waiting codes the operator sees plus open Alert codes, plus the previous catch-up card code and time (threaded with `--parent`; first catch-up covers the last 24h), asking for ONE live-re-checked status card in the 4-part order *As of → On you → Shipped / Moving vs plan → Next / Watch* (`steer ask` when anything is on the operator, else a `steer notice` starting "Nothing needs you.") with a `steer-visual` Status rollup, clearing resolved items with `--closes`.
- Per-workspace cooldown of `300s` (`meta` `workspace_catchup_at:<owner>`). Inside the cooldown the route returns `429` with `{ ok: false, reason: "cooldown", cooldown_until }` and queues nothing.
- `/api/state` and `/api/deck` expose `catchup_cooldowns: { [owner]: cooldown_until }`.
- **Waiting on agents** groups rows by workspace. Each group header carries one `↻ Catch me up` button that turns into a calm `✓ Requested · <age>` during the cooldown (PWA, Herdr, and the PWA System Team cards share `steer_core.catchupButtonState`).

## 9. Closing Action Cards from a Terminal (`steer done`)

- `steer done <CODE> [--remote | --url URL --token-file PATH] [--note TEXT | --note-file PATH | --note-file -] [--json]` marks one open Action card Done with an optional proof note, stored in Activity, and wakes the originating orchestrator once.
- Action-only twice over: the CLI fetches `GET /api/item/<CODE>` first and refuses non-zero (posting nothing) unless `kind == "action"` and `status == "open"`; the server rejects `decision: "done"` on every other kind with HTTP 400.
- Same custody as `steer actions --remote`: origin-bound keyring / `0600` token, zero ambient `STEER_TOKEN`, zero proxies, zero redirects, bearer scrubbed from errors, refused for workspace agent accounts.

## 10. Herdr Shared Badge Bus

`mods/steer/badge.js` is the only writer of `shared("steer.badge")` and publishes `steer_core.buildSteerBadge(...)` only: `{ total, urgent, actions, sysLevel, offline, byOwner: { [owner]: { open, urgent, actions, pulseState } }, byAgent: { [agent]: { count, urgent, topCode } } }`. It never carries tokens, server URLs, subjects, or card bodies, and it skips identical republishes.

## 11. Mission Control (`role: "mission"`)

- **Sub-header (`40px`):** `Deck | Activity | Fleet | Machine` segmented tabs (Settings opens from the gear only — there is no Settings tab, §19), workspace pills (`All · N`, then `<Workspace> · N` only for workspaces with open cards; the active filter stays visible at `0` so it can be cleared; `mission.missionPillKeys`), `Newest | Oldest`, and a connection dot + gear. No `+ Dump` here (the `steer-tabs` bar right above has it; the standalone drawer header keeps its own). No second title bar.
- **Deck:** `340px` compact master rail (Tier 1B rows `68–76px` + My Actions / Waiting / Snoozed shelves) beside a `flex_1` Detail canvas (Tier 2, embedded: no `← Back to deck`). Selecting a row opens its Detail immediately.
- **Agent peek:** selecting a card resolves `findAgentTarget(card, agents() + agent terminals())` and runs `agent.focus {terminal}` **only when the target changed**, from the selection handler (never inside `render()`), so the `{agent: "focused"}` `triage-agent` block follows the card. `t` toggles that block with `layout.toggle` unless Settings › Look › Terminal peek is `off` (the option *sets* `hidden`, so toggles would be rejected; Steer shows a calm toast instead). `Shift+Enter` selects the `terminals` stage and `pane.focus`es the card's agent.
- **Detail (Mission, Activity and drawer):** `renderDetailView` returns a `size_full` column: a scrolling `detail-body` (`flex_1`, `min_h(0)`: header, receipts, prose, steps, links, media, Decision A/B/C options above Context, thread, the closed Fix toggle) over a pinned `detail-cta` bar (`flex_none`, `border_t(1)` `t.border`, `t.chrome` fill, `px 14`, `py 10`). The bar holds the primary controls — Action: `Done`, `Save for later` / `Move to deck`, `Open shell`, `Reply`; Alert: `Got it`, `Reply`, `Close in Sentry`; FYI: `Got it`, `Reply` — plus any open Reply, Follow-up (closed cards) or Fix composer, so one-click triage never scrolls off a long card. Decisions show no bar until a composer opens. Hosts give Detail a bounded slot and never wrap it in another scroll.
- **Activity (Unified `Working | Later | History`):** matches the phone PWA's unified Activity grammar. **Working** shows workspace-grouped Waiting-on-agents with `All | Working | Acked` filters, `Catch me up`, `Nudge` (6s deferred Undo), and `Hide`; **Later** shows parked `My Actions` and `Snoozed` cards; **History** shows paginated `GET /api/recent` (`25`/page, `Load more`) with daily cleared stats, kind chips (`All | Decisions | Actions | Alerts | Dumps`), and workspace chips. Clicking any row opens its durable Detail with the Follow-up composer (preserving held drafts on credential-filter holds and restoring/stashing drafts on Undo).
- **Fleet / Machine:** parity with the PWA System sheet (§19). **Fleet** — fleet-scoped alert pills, Active Alerts card (`Open card`, `Sentry ↗`, `Ask agent to close` → `POST /api/alert-close-request`), Team Pulse with `↻ Catch me up`, team cards with an Inactive drawer (click an agent → `agent.focus`); two columns in Mission Control. **Machine** — clean host pill + uptime strip, machine-scoped alert pills, and the uniform tile grid (3 columns, 4 at `≥1200px` layout width from `on_size_change ÷ zoom`), including segmented multi-tank Codex capacity tiles with reset-credit expiry captions on expand, capacity pacing markers, and read-only Routines tiles with `Steer routine` Quick Dump prefill; servers without `tiles[]` get the legacy Pools + Host Vitals cards. Both carry `Refresh` (`/api/system?refresh=1`). Every pre-#4 `sys-*` id survives (`sys-pools`, `sys-pool-N`, `sys-vitals`, `sys-memory`, `sys-psi`, `sys-swap`, `sys-disk-N`, `sys-incident-watch`, `sys-col-a/b`, …). The drawer's mini-tabs stay `Deck | Activity | System`; its System tab shows one segment above a pinned `Fleet | Machine` bar (`flex_none`, `border_t(1)`).
- **Single poller:** both Steer copies stay alive, but only the copy on screen polls (`/api/state` every `poll_ms`; `/api/system` on boot and every `45s`, as in the PWA, so the top bar's system dot and the quiet strip's Incident Watch alerts stay live). The initial load also goes through the poller (it claims the lease when on screen); a copy hidden at boot loads on first show. Lease expiries beyond one TTL + `5s` skew count as expired, and nav signals older than `60s` or more than `5s` in the future are ignored, so a bad clock or persisted state can never suppress refresh or replay navigation. Closing a copy clears the Dock badge only if it held the lease and the other Steer role is not on screen, coordinated by the non-secret lease `shared("steer.poller") = { holder, role, until, seq }`. A hidden window (`window()?.visible === false`) pauses polling; coming back, a stack switch, or a lease `seq` bump schedules **one** deferred tick via `cx.timer.after` — `render()` itself never fetches.

## 12. Steer Layout (`herdr/steer/layouts/steer.json`)

Based directly on Herdr's shipped `main.json` with only **3 Steer insertions** (`tabs` → `steer-tabs`, `panel-body` → `steer-drawer`, `sheet` → `stage` stack + `link_handlers: ["steer"]`), keeping `sheet-side` and `sheet-pane` 100% native:

```
root row (chrome, titlebar none, link_handlers ["steer"], preview layouts/steer.svg)
├─ sidebar column 268px (min 44, resizable): native sheet-side top 46px · spaces (w3) · agents (w2) · foot 42px
└─ work column
   ├─ tabs block 46px (steer-tabs, window_drag)
   └─ work-body row → sheet row (corners [11,11,11,11], outside chrome)
      └─ stage stack: terminals | triage
         ├─ terminals row: main {tab: "active", pane: sheet-pane + margins} + panel column 380px (hidden)
         │    └─ panel-body stack: files | changes | steer-drawer (steer {role: "drawer", bare})
         └─ triage row (resizable): triage-steer w3 (min 320, steer {role: "mission"}) + triage-agent w2 (min 340, {agent: "focused"})
```

- **Options (Settings › Look):** `pane_gaps` (off/4/8/12), `sidebar_button` (fold to rail / hide), `space_marks` (dot / letter), `helpers` (shown / folded), `triage_terminal_peek` (on / off → sets `triage-agent.hidden`), `steer_text_size` (`match_terminal` default / `compact`).
- **Centralized Typography & Zoom Lock (`ui.js:typeScale()`):** every Steer GPUI renderer reads semantic sizes from `typeScale()` — zero raw `.text_size(number)` literals. `termBase = clamp(roundHalf(settings().font_size), 11, 20)` (default `14`; `settings().font_size` is already unzoomed in Herdr JS and GPUI scales `text_size` by zoom automatically). In `match_terminal` (default), reading prose (`body = termBase`) locks 1:1 to the terminal at every `Ctrl+`/`Ctrl-` zoom step (`title = +2`, `heading = +0.5`, `cardTitle = code = -1`, `sub = -2`, `pill = max(11.5, -2.5)` floor so micro-text never shrinks illegible at 0.7× zoom). `compact` applies a `0.86×` factor (~12px body / 10px pill) for live 1-click A/B comparison in Settings › Look. All `on_size_change` and splitter drag measurements normalize window px via `logicalPx()` (`windowPx / zoom`).
- **Sticky Terminal Peek (`Pin` default vs `Follow`):** Mission Control defaults `steer:peek-mode` to `"pinned"` and records `steer:pinned-terminal` (`{ terminal, label }`, prioritizing `focused()?.terminal` ahead of `focused()?.agent` on boot or when a saved terminal closes) so browsing cards (`j`/`k`, clicks, shelf switches, refresh) never yanks the right-hand `triage-agent` block or active Herdr Space. Explicit `<agent> ↗` card jump chips and Fleet rows still focus that agent on demand without overwriting the pinned terminal; when focus drifts away from the pinned terminal, the sub-header highlights a 1-click `↩ <label>` snap-back button (`agent.focus`) alongside `Set pin` (Shift-click or right-click on `Pin` also updates the pin). Clicking `Pin` / `Follow` toggles opt-in auto-follow. All storage reads/writes run in `init()` and handlers — never inside `render()`.
- **Terminal Focus Restoration:** switching stage back to `"terminals"` (`Terminals` button or `ctrl-shift-s`), hiding `steer-drawer`, pressing top-level `Esc` in Steer (when no composer/overlay is open), or re-activating the Herdr window (`window()?.focused` / `active` transitioning `false → true` with no Steer text input/modal open) runs `pane.focus { terminal }` (or `{ pane }`) so keyboard focus never stays stranded on Steer. `applyNav()` never steals focus; explicit `focus` (`pane.go`) and modal dialogs still claim focus intentionally.
- **1-Click Card Handoff (`Do in <pinned>` / `Send to <pinned>` + `x`):** Detail CTAs on Action, Decision, Alert, and FYI cards offer a 1-click button (`x` via `on_key_down` when no text input is open) that sends a fixed, code-only prompt (zero untrusted subject/body/context interpolation, strict card-code and terminal-address allowlists) directly to the pinned (or focused) terminal via `exec("env", ["-u", "HC_TERMINAL_ID", "-u", "HC_SCOPE", "hc", "send", terminal, message])` (zero shell), guards against in-flight double-clicks, focuses the target terminal via `pane.focus`, and shows a confirmation toast.
- **Keymap Safety & Clean GPUI Inputs:** `herdr/steer/keys.json` `mod:steer` binds ONLY non-printable / modifier chords (`shift-enter`, `escape`) — never bare printable keys (`a–z`, `0–9`, `space`, `tab`) — because Herdr's global keymap intercepts `keys.json` before GPUI `Input`/`Textarea` elements see the keystroke. Single-key triage runs strictly inside `on_key_down` gated by `!isTextEntryOpen()` (covering Reply, Follow-up, Fix, Downvote, Setup, and Mission Settings). All text fields render via `ui.js:styledInputField()` matching shipped Herdr `mods/prompt/main.js` — styling `Input.new(...)` / `Textarea.new(...)` directly (`w_full().h(34).px(10).rounded(7).bg(t.background).border_1().border_color(t.input || t.border).text_size(ts.body).text_color(t.foreground)`, or `min_h(96).py(8)` for multi-line Quick Dump) with zero outer wrapper `div()` so GPUI never draws double borders or clips text.
- **Progressive Single-Column Collapse (`< 600px`, half-screen tiling):** `triage-steer` (`min: 320`, `weight: 3`) and `triage-agent` (`min: 340`, `weight: 2`) share ~340–380px each on a half-screen tiled window so the live terminal is never crushed. When `triage-steer` measures `< 600px` (`isCompactMissionWidth`), `Deck`, `Actions`, and `Activity` automatically collapse from 2-pane (`Queue | Detail`) into single-column drill-in (full-width list → click card → `← Back to Deck/Actions/Activity` + full-width Detail; `Esc` returns to the list, second `Esc` hands focus to the terminal), and the sub-header condenses into a zero-clipping 2-row header (`All · N` + active workspace pill if filtered, compact Pin/Follow + icon-only sort). Widening back to `≥ 600px` unfolds seamlessly back to 2-pane keeping the selected card open.
- **Top bar (`mods/steer-tabs`):** left — sidebar button (when the option is `hide` or the sidebar is hidden), the shown space's tabs (status dot, `×` on the active tab), `+` menu (New tab, installed agents via `knownAgents()`, New space); right — `Terminals | Steer · N` (`layout.select stage`) with a red dot on urgent cards / `crit` system or amber on `warn`, `+ Dump` (`openOverlay({mod: "steer", kind: "dialog", width: 560, height: 280, props: {role: "dump"}})`), and `Files | Changes | Deck · N` (clicking the shown child hides the panel). The panel choice is remembered per space (`localStorage` `steer-tabs:panel:<space>`) and restored from a deferred timer after a space switch. Window buttons are drawn on Linux/Windows because `titlebar` is `none`.
- **Navigation bus:** `steer-tabs` toggles, the System/Actions keys, and terminal card links publish one allowlisted `shared("steer.nav") = { action: open_card | open_workspace | open_view, owner, code, view, target, seq, at }` (`view` ∈ `deck · actions · activity · fleet · machine`, plus the accepted aliases `system` → smart segment and `settings` → gear view; both `steer_bus.js` copies in `mods/steer/` and `mods/steer-tabs/` plus `shared/steer_bus.js` stay byte-identical) (slug / `^[A-Z]{1,4}[0-9]{1,6}$` / enum validated, `60s` freshness) and select the `triage` stage; the addressed view applies it from `cx.timer.after`, never inside `render()`.
- **Actions Focus Mode (`Actions · N` tab / `ctrl-shift-a`):** Mission Control's top-level `Actions` tab combines open Actions first followed by `parked_actions` ("Saved for later" from mobile), tagging parked rows with a subtle `Saved` pill while keeping the 3px cobalt Action left rail on every row. Decisions, FYIs, Alerts, and Waiting/Snoozed/Parked shelves are hidden; workspace pills count and filter open + parked Actions only; clicking any row opens full Action Detail (`Unblocks:`, steps, Copy blocks, pinned CTA bar) beside the pinned terminal. When 0 actions remain, a calm `All actions clear` card offers a 1-click `Back to Deck` button.
- **Terminal links:** `mods/steer/mod.json` registers `{ "kind": "url", "pattern": "[?&]card=[A-Z]{1,3}[1-9][0-9]{0,4}" }`; `link.js` re-validates (http(s) only, no credentials, no control characters, `≤2048` chars, one consistent `card=`), opens the card in Mission Control (or the drawer outside this layout) and returns `"pass"` for everything else. The URL never enters `shared()`.

## 13. Native Sidebar & Pane Contract (`sheet-side` + `sheet-pane`)

- `mods/steer-side/` is retired in favor of Herdr's shipped `sheet-side` (`part`: `top`, `spaces`, `agents`, `foot`) and `sheet-pane`, so users install only **2 mods** (`steer` + `steer-tabs`) + `layouts/steer.json` + `keys.json`.
- `steer-tabs` continues to respect `sidebar_button` (`rail` vs `hide`) and `sidebar` width (`< 160px` macOS traffic-light padding / toggle button) by reading the live layout tree (`nodeHidden(tree, "sidebar")`, `sidebarWidth(tree)`), remaining decoupled from sidebar internals.
- `shared("steer.badge")` remains sanitized on publish and read (`steer_bus.readSteerBadge`: null-prototype maps, slug keys, `__proto__` / `constructor` / `prototype` rejected) for `steer-tabs` counts and urgent/system status dots.

## 14. Quiet Balance Deck Strip (HS199=A / D182, PWA + Herdr)

- Replaces the `Daily Pulse` bar under the Balance Deck card. **Collapsed:** one tone dot + one calm line from `steer_core.summarizeQuietPulseStrip({ pulse, alerts, parkedCount, waitingCount, completedToday })` (e.g. `All calm · 2 parked`, `1 alert · All else calm`, `1 alert · 3 active · 2 parked`) + per-team micro-dots + chevron. No section label.
- **Tone:** `urgent` (urgent alert or a team down) › `watch` (any alert, stalled/quota) › `active` › `calm`.
- **Expanded:** `Active Alerts` (alert cards + Incident Watch alerts via `steer_core.quietAlertRows`, deduped by code; a row with a card opens it, otherwise System), `Parked Actions` (`N parked in My Actions` → opens the shelf), `Live Teams` (state badge + one-line summary + `↻ Catch me up` → `POST /api/workspace/<owner>/catchup` with the §8 cooldown).
- **Spacing:** generous room under the author line (`26px` PWA / `10px` + divider in Herdr) before the strip; the strip keeps a `1px` top border and `42px` summary row.

## 15. Media Gallery & Lightbox (Slice 3, Herdr)

- **Source of truth:** `media_items[]` from the server view model (`{ url: "/media/<item_id>/<idx>", type: "image" | "diagram" | "video", svg? }`). Clients accept only `^/media/[0-9]{1,10}/[0-9]{1,10}$`, at most `32` entries per card, prototype-safe.
- **Fetcher (`mods/steer/media.js` → `PY_MEDIA`, run as `python3 -c`):** argv carries only `appHome()`, the normalized base URL, its canonical origin (`scheme://host:port`), the origin hash (`sha256(canonical)[:24]`), `item_id`, `idx`, the keyring account key, the platform and the demo flag — never a token. The helper re-validates all of it (strict integers, origin ↔ hash ↔ account binding, https or loopback http, no credentials / query / fragment) before building any URL or path, then resolves the token itself (OS keyring → verified `0600` per-origin file → origin-matched `token_file`; none on loopback demo).
- **Transport:** `urllib.request.build_opener(ProxyHandler({}), NoRedirect())` — ambient proxy variables ignored, every `3xx` refused (exit `43`), so a bearer token can never reach another host. `401`/`403` purge that origin's cache and exit `41`.
- **Body rules:** hard cap `8 MiB` (`8 * 1024 * 1024`): a larger `Content-Length` or more streamed bytes abort before anything is written (exit `45`). Magic bytes must match the declared type: PNG `89 50 4E 47 0D 0A 1A 0A` → `.png`, JPEG `FF D8 FF` → `.jpg`, WebP `RIFF….WEBP` → `.webp`, GIF `GIF87a`/`GIF89a` → `.gif`; `application/octet-stream` is accepted only for those raster signatures. SVG is admitted only as **static** SVG, checked on the parsed tree (`xml.etree.ElementTree`), never by text matching: any `<!` declaration other than a comment (`<!DOCTYPE`, `<!ENTITY`, `<!ATTLIST`, `<!ELEMENT`, CDATA) and any processing instruction (`<?xml-stylesheet`, …) after the XML declaration are refused before parsing; every element must be in the SVG namespace (or none) and in the static allowlist `svg g defs title desc path rect circle ellipse line polyline polygon text tspan linearGradient radialGradient stop clipPath mask pattern marker symbol` (so no `script`, `foreignObject`, `a`, `use`, `image`, `style`, `animate*`, `set`, `fe*`); attribute namespaces are limited to none / SVG / XLink / XML; on the **decoded** attribute values (so `&#106;avascript:` is caught) any `on*` handler, any `javascript:` / `vbscript:` / `data:` / `http:` / `https:` / `file:`, any `href` / `xlink:href` / `src` / `data` that is not `#[A-Za-z0-9_-]+`, any `url()` that is not a local fragment, and any `style` with `url(`, `expression`, `@import` or a backslash escape are refused. The cache stores the tree **re-serialized** (comments dropped, unprefixed elements moved into the SVG namespace), not the server's bytes. Anything else is exit `46` and the client shows an attachment card instead. The Lightbox never hands an SVG to the OS viewer or a browser.
- **Cache layout:** `${appHome()}/data/steer/media/<origin-hash>/<item_id>-<idx>.<ext>`, every level opened one component at a time with `O_DIRECTORY | O_NOFOLLOW` and `fstat`-verified (owner = euid, `0700` from `steer/` down). Files are written to an `O_EXCL | O_NOFOLLOW` `0600` temp file, `fsync`ed, and `os.replace`d; a symlinked or non-regular target is refused (exit `47`). After each write the folder is LRU-pruned by `mtime` to `64` files and `64 MiB`.
- **Purge fence:** `data/steer/media/.lock` (verified `0600` regular file, `fcntl.flock`) and `data/steer/media/.epoch` (verified `0600` counter, replaced atomically). A purge takes the exclusive lock, bumps `.epoch`, then removes files. A fetch reads `.epoch` before any credential lookup or request; to commit it takes the same lock, re-reads `.epoch` before creating the origin folder or any temp file, and keeps the lock through write, `fsync` and `os.replace()`. If a purge ran meanwhile it exits `48` (`purged`) without touching disk, so a download that started before a `401` / Sign out / origin switch can never repopulate the cache. In JS, `MediaCache.forget()` (called on every purge) bumps a generation and stale completions are dropped.
- **Purge triggers:** any `401` (from `/media/` inside the helper, or `/api/*` in `main.js`), Settings › `Sign out` (also clears the keyring entry / token file), and saving a different server origin (Setup or `Connect to local --demo`). `purgeAllMediaCaches()` wipes every origin. A Quick Dump `401`/`403` purges too.
- **Coordinator (`MediaCache`):** one per view; dedupes in-flight downloads per `(origin-hash, item_id, idx)`; refetches only when `revision_count` changes or after a transient error; never refetches `unsupported`. Downloads start only from handlers (`openDetail`, `selectIndex`, `refresh`); `render()` reads the map.
- **Gallery (Detail):** caption `Attachments · N` (+ `Space · Lightbox`), horizontal strip `gap 8`; image thumbs `132×96`, `rounded 8`, `image("data/steer/media/…")` with a `i / N` corner badge, placeholder `Loading…` / `Unavailable`; diagram / video / unsupported image cards `188px` with type pill, `i / N`, and `Open in browser ↗` (strict same-origin `http(s)` URL via the OS opener, argv only).
- **Lightbox (`role: "lightbox"`):** `openOverlay({ kind: "dialog", width, height, mod: "steer", props: { role: "lightbox", items: [{ path, caption, url }], idx, title } })`. Props are re-sanitized on both sides (paths must match `^data/steer/media/[0-9a-f]{24}/[0-9]{1,10}-[0-9]{1,10}\.(png|jpg|webp|gif|svg)$`, no `..`; URLs http(s) without credentials). The image is laid out at `viewport × zoom` inside a two-axis `ScrollHandle` area so scrolling pans. Zoom ladder `1× → 1.5× → 2× → 3× → 4×` (`+`/`=`, `-`, `0`, double-click `1× ↔ 2×`), `←`/`→` stepping (wraps, resets zoom), `O` / `Open externally` (cached raster only — hidden and ignored for `.svg`), `Esc`. `width` / `height` are integer px: `round(window px ÷ settings().zoom × 0.92)`, clamped to `640–1440` × `480–960`, else `1040 × 760` (fractional sizes are never passed). The Lightbox never polls or fetches (its only `nextCommand` listener maps `steer.back` to close and `focus` to refocus), and never clears the Dock badge (`close()` guards `role !== "dump" && role !== "lightbox"`). `Space` in triage opens it for the target card (queued until the first image is cached; ignored while a text field is open). A thumb click opens exactly that image: if it is still loading or failed, it is retried and opened when it lands, never a different image.
- **Modal lease (`shared("steer.modal")`, `steer_bus.js`):** Herdr delivers `steer.<command>` to every shown copy, so while Quick Dump or the Lightbox is open it publishes `{ holder, role: "dump" | "lightbox", until }` (TTL `60s`, renewed every `20s`, cleared in `close()` only by its holder). Drawer / Mission ignore keys.json triage actions while a valid lease exists; expired leases and leases beyond TTL + `MAX_FUTURE_SKEW_MS` (`5s`) are ignored, so a crashed dialog can lock the deck for at most a minute. Globals (`toggle_mode`, `open_dump`, …) still work.

## 16. Attachments (Composer Contract, PWA + Herdr)

- **Wire format (identical across `static/js/api.js` and `herdr/steer/mods/steer/api.js`):** JSON body field `attachments: [{ name, mime, data_b64 }]` on `POST /api/dump` (Quick Dump, Follow-ups with `parent_code`) and on `POST /api/decide` for `decision: "steer"` only (the server refuses attachments on other decisions).
- **Server limits (`deck_attachments.py`):** `MAX_UPLOAD_COUNT = 4`, `MAX_UPLOAD_FILE_BYTES = 5 MiB` decoded, `MAX_DUMP_POST_BYTES = 10 MiB` per request body, extensions `.png .jpg .jpeg .webp .heic .md .markdown .txt`. Clients refuse anything else before sending; the Herdr client also refuses bodies over `10 MiB` (`Upload too large (max 10 MB total)`), like the PWA.
- **Herdr intake:** `Attach` (`pickFiles({ prompt, multiple: true })`) and `.on_drop((event, cx) => …)` (`event.paths`) on the Quick Dump dialog, the inline Reply box, and the Follow-up box. Each path is prechecked in JS (absolute, no control characters, allowed extension) and then read by `PY_READ_ATTACHMENT`: `lstat` refuses symlinks, folders, FIFOs and devices; the file is opened `O_NOFOLLOW | O_NONBLOCK` and must be the same inode; size is checked before and while reading; image magic bytes must match the extension (PNG, JPEG, WebP, HEIC `ftyp`); text must be strict UTF-8 without NUL. Names are normalized exactly like the server (`[^A-Za-z0-9._-]+ → _`).
- **Chips:** `icon · name · size · ×` (removable), subtle `Attach` button, `or drop files here`; refusal reasons show inline.
- **Lifecycle:** attachment sets are created by the composer open handlers (never in `render()`), cleared only after the server accepts the POST, and kept on network errors and `409`. Quick Dump requires a workspace pill (or `team:` prefix) before sending files and stores them in the Undo draft, so `Undo` restores text, links and files.

## 17. Idle Agent Recency (HS202 = Option C / D184, PWA + Herdr)

The System view's `N idle / ready` drawer tells recently active roles from ones untouched since yesterday without repeating a `DONE` pill on every row.

- **Data:** `system_status.py` emits `state_since_ts` (epoch seconds, `status_ms / 1000`) for **every** team whenever `status_ms` is a finite number `> 0` (booleans rejected); otherwise a parsable `working_started_at` is forwarded. Pulse `labels` flow for every configured workspace (never for unknown owners; D248). `normalize_fleet()` keeps the field. `--demo` seeds every tier.
- **Pure logic (`shared/steer_core.js`, mirrored byte-for-byte to `herdr/steer/mods/steer/steer_core.js`):** `formatShortIdleAge` (`<1m`, `18m`, `3h`, `4d`, `2w`), `classifyIdleRecency(agent, nowSec)` → `{ tier, ageSec, label, activeToday }`, and `prepareIdleAgents(agents, nowSec)` → `{ rows, activeTodayCount, hasRecencyData }`.
- **Tiers:** `fresh` `< 2h` (solid accent dot, bright age) · `today` `2h–<24h` (solid muted dot, bright age) · `cold` `≥ 24h` (hollow muted ring, muted age, name dimmed) · `unknown` (missing / non-numeric / `≤ 0` / more than `300s` in the future: faint hollow ring + `—`, never a fake `0m`). Forward skew up to `300s` clamps to age `0`.
- **Order:** most recently active first (`ageSec` ascending), `unknown` last, ties by display label.
- **Header:** `N idle / ready` on the left; on the right `M active today` (accent when `M > 0`, muted at `0`) once any idle role has a valid timestamp, otherwise the old `tap to expand` (PWA) / `show`·`hide` (Herdr).
- **Rows:** name + muted engine label (`claude`, `codex`, `agy`) left; `7px` dot + tabular short age right (`font-variant-numeric: lining-nums tabular-nums` in the PWA; a fixed-width right-aligned age box in Herdr, whose ring is GPUI's `border_1`). Live rows outside the drawer (`WORKING`, `BLOCKED`, `SHELL`, `OFFLINE`, ticket lanes) keep their state pills. Herdr `render()` reads `Date.now()` only (or a passed `nowSec`) and writes no state.

## 18. Mod Props in Real Herdr GPUI

Real Herdr GPUI calls a mod's `init(p, cx)` with `p === undefined`; layout-block and overlay props are read from `props()` in `"herdr"`. Both Steer mods resolve them with `steer_bus.resolveModProps(p, props)`: a non-empty plain `p` (unit tests, older builds) wins, otherwise `props()`, and anything that throws or is not a plain object reads as `{}`. That carries `steer`'s `role` (`drawer` · `mission` · `dump` · `lightbox` with `items` / `idx` / `title`) and `overlay`, and `steer-tabs`' `role` (`bar` · `new-menu`), `space` and `overlay`. Tests cover `init(undefined, cx)` for each.

## 19. Information Architecture: Deck · Activity · Fleet · Machine · ⚙ Settings (Issue #4, Option B)

```
Deck · Activity · Fleet · Machine · ⚙ Settings
Phone / 380px:        Deck (+ Activity pill) · [Activity ▸ Working | Later | History] · ⚙ · [System ▸ Fleet | Machine]
Mission Control:      Deck | Activity | Fleet | Machine            · ⚙
```

Navigation weight follows frequency: Deck is constant (home, no permanent bottom bar), Fleet and Machine are occasional, Settings is rare.

- **Jobs.** **Fleet** — "what are my agents doing, who needs me?" (fleet alerts, Active Alerts, Active teams, Live roles, Standby teams). **Machine** — "is my box (and Steer's own service) healthy, how is capacity pacing?" (machine alerts + tile grid). **Settings** — Notifications, Appearance (5 themes), App icon (5 presets + Reset), About; plus Herdr's Setup / Look / Connection.
- **Fleet speaks Machine's grammar (D248).** Strip = people icon · `N teams` pill · muted `X working · Y down` · `Updated <age>` (`steer_core.fleetStripParts`; `N` is exactly the Active + Standby tile count). **Active teams** = 2-column `.tile-grid`, one `.team-tile` per team with any live / down role (working, blocked, error, bare shell, ticket, dead orchestrator) or an active Pulse row (`down`, `waiting_on_you`, `spinning`, `stalled`, `quota`, `moving`, active incident), ordered crit → warn → ok. Tile = dot · uppercase team · letter monogram / bold value + subvalue / one-line detail (`steer_core.teamTileModel`). The face is a real `<button aria-expanded>` (`data-tile-key="team:<owner>"`, `openSystemTiles`); expanded (`is-open`, full width) it shows live roles with 15px provider marks, the `N idle / ready` drawer, and `↻ Catch me up` (+ `Open <code>` / `View alerts`) in `.tile-act-row`. `#sys-team-<owner>` deep links open that tile. **Live roles** (`fleetLiveRoles`) lists every working / blocked / shell / ticketed (plus offline) role with provider mark, team tag, ticket / PR chips and a status dot. **Standby teams** = calm `.tile.is-unknown` tiles. `/api/system` `pulse` covers every configured workspace, active tiers first; `pulse: true` is only a priority hint (offline orchestrator crit, tie-break order, Balance Deck strip membership via `steer_core.quietStripRows`).
- **Scoped alerts (server, additive).** `/api/system` keeps `alerts` / `alert_levels` / `level` and adds a parallel `alert_scopes: ["fleet" | "machine", …]`, `level_fleet` and `level_machine`. Fleet: dead / bare-shell orchestrators and roles (`fleet_health_alerts`), `Blocked:` agents, Incident Watch business incidents (urgent alerts). Machine: memory pressure / RAM / swap / disks, held or failed deliveries, push and attachment receipts, and Incident Watch *watcher health* (unreadable ledger, breaker, failed or stale poll, uncertain sends). Clients use `steer_core.scopeAlerts(data)`, which classifies alert text the same way for older payloads without scopes.
- **Header (PWA).** `[bell nudge] [Activity] [⚙] [● System]` (Activity: §20). The pill names the louder job (`● Fleet` / `● Machine`, amber `warn`, red `crit`) and reads `System` when calm or tied (`steer_core.systemPillState`). The push bell lives in Settings › Notifications; the header shows it only as a dashed nudge while push is off, or amber after a failed attempt. Settings › Notifications also holds **Quiet FYIs (6 PM – 7 AM)** (HS327, on by default): plain FYI notices created in that local window never buzz the phone (recorded `quiet_held`, never sent later) but still wait on the deck; questions, approvals, actions, alerts and anything urgent always ring. `desk_d.py evening-stats --days 7` prints the read-only "Evenings back" counts.
- **System sheet (PWA `#sysPage`, Herdr drawer).** One segment at a time, switched by a segmented control pinned in the bottom thumb zone (`40px` targets, safe-area inset; the sheet has no composer). **Smart landing** (`steer_core.systemLandingSegment(data, last)`): the segment that owns the worst alert, else the last explicitly chosen segment, else Fleet. Left-edge swipe back is unchanged.
- **Deep links stay compatible.** `openSystemPage(force, team, segment)`: `"__alerts__"` and team anchors always open Fleet. `VIEW_KEY` (`steer_active_view_v1`) accepts `system` (legacy → smart segment), `system:fleet` and `system:machine`; a notification target still overrides it. The last explicit pick is `steer_system_segment_v1`.
- **Machine tile grid.** One tile anatomy on every surface, fed by `/api/system` `tiles[]` (`system_tiles.py`, additive; existing fields untouched): `{ id, group, source, label, value, unit, pct, level, detail, more[], reset_at, provider, stale, age_sec, action }`, groups `capacity · host · routines · watchers · service · other` (`Capacity`, `Host`, `Routines`, `Watchers`, `Steer service`, `Other boxes`). `level` ∈ `ok · warn · crit · unknown`; a stale tile is always `unknown` (hollow ring, muted value) — never a stale green. Tap expands a tile in place to show `more[]`. The only tile action is HS231's read-only `{ kind: "steer", label, owner, prefill }` on Routines tiles (from `runtime.routines` TOML + state DB, read with `mode=ro`): the expanded tile shows **Steer routine**, which pre-fills the Brain Dump / Quick Dump for that workspace and sends nothing; an empty Routines group stays hidden. The Machine strip reads `{host} · up Nd` (`steer_core.formatMachineHost`: `host_label` unless generic, else a prettified hostname); CPU load lives only in the CPU tile. Clients re-validate with `steer_core.normalizeTile` / `machineTileGroups` (slug ids, bounded strings, prototype-safe) and append their own service tile (PWA `Offline cache`, Herdr `Media cache`). `Other boxes` shows a calm empty state until Glass-in producers exist. Columns (`steer_core.tileGridColumns`): 2 on the phone and in the drawer, 3 in Mission Control, 4 when it is `≥1200px` wide.
- **Routines rows + Routine Inspector (HS322, PWA).** When `/api/system` carries `routines[]`, the PWA Machine segment renders the Routines group as full-width rows instead of tiles (Herdr keeps the tiles): one sub-group per workspace in `WORKSPACE_LIST` order (`OPS · 2 active · 1 off`), each row a `<button>` with status dot, the full wrapping title (`routine_label` rule), a kind badge (`CLI → Skill` = `routine` + `preflight`, `Skill`, `0-tok CLI` = `watch`), and a second line `Weekdays 5:00 PM PT · in 5h 25m` / `Off · Disabled` on the left and the last-run outcome (`✓ done`, `✓ quiet`, `⚠ timeout`, `ran 12h ago`) plus `›` on the right (`static/js/routines.js`). Tapping opens `#routinePage`, a stacked detail page (Back, Escape, edge swipe; focus returns to the row; it never outlives System): title + workspace pill + status badge, a pipeline strip (`Schedule → CLI preflight (script) → SKILL.md (skill) → Steer card`, `Schedule → SKILL.md → Steer card`, or `Schedule → 0-tok CLI (script) → Event on change`), a facts list (schedule in words + raw cron + zone, next run, last run, expires, runner template · max minutes), and the instructions: `GET /api/routine/<owner>/<id>` (authenticated; strict slugs → `400`, unknown `(owner, id)` → `404`) returns the routine plus `skill_markdown` / `skill_description` / `skill_truncated` / `skill_status` (`ok · unavailable · none`), rendered through `renderContextHtml` inside a scrollable `<skill> / SKILL.md` block; watches show a plain 0-token explainer instead. The server resolves the skill slug from its own routine list only and reads `<runtime.skills_dir or ~/.agents/skills>/<skill>/SKILL.md` with `O_NOFOLLOW` at every step from the configured root down (symlinks, FIFOs, hard links and non-regular files read as `unavailable`), capped at 32 KiB; `collect_routines()` adds only slugs, booleans and a script basename (`kind`, `has_preflight`, `script_name`, `template`, `on_change`, `max_minutes`, optional per-routine `owner`) — never paths, flags or argv. A pinned Steer bar offers `Run now · Change time · Pause|Enable · Edit instructions` chips that only prefill the input; **Send ↑** posts `POST /api/dump` `{ owner, text: "Routine <id> (<skill|watch>): …", delay_seconds: 6 }` with the composer's idempotency key, offline outbox and 6s Undo (`Sent to Ops ✓`), refusing owners outside `WORKSPACE_LIST`, and keeps the operator on the inspector.
- **Herdr parity.** Mission sub-header tabs `Deck | Activity | Fleet | Machine` + gear (no Settings tab). `setMissionView` accepts `fleet` / `machine` and the aliases `system` (smart landing; re-lands once when the first payload arrives) and `settings` (gear view). `steer-tabs.open_system` / `ctrl-shift-y` publish `open_view system`, i.e. the smart segment.
- **Demo helpers (loopback `--demo` only).** `?demo_view=system|fleet|machine|settings|appearance|activity|working|later|history` opens the matching sheet for 390px visual checks.

---

## 20. Three Calm Layers on the Phone (HS228)

Home mirrors Herdr's `Deck | Activity | Fleet | Machine` model instead of stacking seven bands.

1. **Header.** `[bell nudge if needed] [Activity] [⚙] [● System]`. `#activityBtn` is a 30px pulse glyph with a 7px accent dot while anything is waiting on an agent. `#headerStatusText` starts empty and paints from real state (no placeholder `All clear`).
2. **Home stage.** `#deck` only: Decisions / Alerts / Actions / Notices, or the Balance Deck at Queue Zero, always first. Under it, one whisper-quiet pill `#homeActivityPill` (`● 3 working · 2 later ›`, `● 2 working ›`, `2 later ›`), hidden when `waiting + parked + snoozed == 0`; it opens Activity on **Working** when anything is waiting, else **Later**. No `<details>` drawers on Home.
3. **Activity sheet (`#activityPage`, `static/js/activity.js`).** A `.detail-page` (pure `inset: 0`) with the System thumb-zone segment bar: **Working** (live count) = Waiting on agents rows grouped by workspace with `↻ Catch me up`, elapsed time, Nudge (6s Undo, D213) and tap → Detail; **Later** (`parked + snoozed`) = parked My Actions (badged `Action`, `Move to deck`) and Snoozed (wake time, `Wake`), with section headers only when both are present; **History** (today count) = Recent activity, tap → archived Detail. It sits under `#detailPage` in the DOM, so Back from a row returns to Activity. Left-edge swipe back, `_syncBodyOverflow()`, `focusCard()` (parked / snoozed → `Later`, scrolled to the row), `openMyActionsShelf()` (→ `Later`) and `collapseHomeDrawersAndFocusQuote()` (deferred while Detail or Activity is open) all know about it. After 5+ minutes in the background the app reopens on Home.
4. **Cold boot (D212 / D225).** `theme_boot.js` applies the saved theme and `html.is-booting` before first paint while static `.boot-skeleton` markup inside `#deck` paints a clean, light 2-card skeleton (no stray status dot while `#headerStatusText` is empty, dimmed header/composer, gentle reduced-motion-safe opacity breathe). The app paints Frame 1 from the IndexedDB offline snapshot (bounded at 250ms) before `/api/state` answers, replaces `.boot-skeleton` with zero layout shift, and calls `steerBootReveal()` (1500ms fail-safe).
5. **Nudge Undo (D213).** `nudgeWaiting()` paints `Nudged` at once and shows `Nudged <owner> · Undo`; `POST /api/waiting/nudge` is sent only when the 6s window closes (`scheduleUndoable` in `undo.js`; `visibilitychange`/`pagehide`/`pageshow` only commit entries whose 6s deadline has elapsed, never early). Undo sends nothing and restores the button. Herdr uses the same deferred `nudge` undo kind.

---

## 21. Zero-Build CSS & Primitives Contract (HS226)

No npm, no build step. Three CSS layers, loaded in this order:

| Layer | File | Owns | Never |
|---|---|---|---|
| 1. Tokens | `static/css/tokens.css` | `:root` (+ dark) defaults for Classic: surfaces, ink, borders, semantic accents, shadows, `--radius`; theme-independent rhythm `--space-*`, `--safe-top/bottom`, `--r-pill`, z-index scale `--z-dock … --z-ripple`, motion | selectors other than `:root` |
| 2. Components | `static/css/components.css` | every layout and component rule, read through tokens; the closing section holds the theme-aware skins (`html[data-theme] …`) moved out of `themes.css` | `:root` token definitions |
| 3. Themes | `static/css/themes.css` | `html[data-theme="forest|kyoto|paper|ceramic|dither"] { --vars; color-scheme }`, optionally under `@media (prefers-color-scheme: dark)` | component selectors, borders, layout (D193) |

Classic has no `data-theme` attribute, so it is exactly the tokens.css defaults. Theme-specific component tweaks (Kyoto's persimmon rail, Paper's margin rule) live in components.css and read the theme's own variables (`--approve`, `--kicker`, `--ok`), so a theme can never silently repaint a component border or give two different cards the same accent.

**Shared primitives (`static/js/primitives.js`).** `bindSheetSwipeDown(panel, opts)` (Settings sheet; spring timer and `touchcancel` cleanup; returns `{ reset }`), `bindSwipeUpDismiss(el, onDismiss, opts)` + `resetSwipeUp(el)` (toast and Undo bar), `renderReceiptCard({ actor, meta, text, extraHtml })` + `toggleReceiptCard(el)` (Detail's neutral `You sent` / `You replied` card with a 3-line clamp). `bindEdgeSwipeBack(page, onClose)` (detail.js) serves Detail, System and Activity.

**Guardrails (`tests/test_ui_contract.py`, part of the normal unittest run, fail closed).**
1. No `100dvh` and no full-screen `height` on `.detail-page` or any `position: fixed; inset: 0` overlay; the only exception is `.detail-page { height: 100vh }` inside `@media (display-mode: standalone), (display-mode: fullscreen)` (D207 / D212).
2. `themes.css` is variable-only; `tokens.css` only declares `:root` custom properties; stylesheets load tokens → components → themes.
3. `shared/steer_core.js` and `shared/steer_bus.js` are byte-identical to the Herdr mod copies.
4. Every `/static/` script and stylesheet in `index.html` exists, is in the `static_assets.py` allowlist, and matches its route order.
5. Soft size budget per `static/js/*.js` (HS226 baseline + 25%; new files cap at 24 KB). Growing past it is a deliberate, reviewed baseline bump.
6. Privacy: no private IPs (except the refused-host fixtures), non-example emails or tailnet hosts, or personal home paths in tracked files, plus an optional local denylist (`STEER_PRIVACY_DENYLIST` or `~/.config/steer/privacy-denylist.txt`) so names are checked without ever being written into the repo.
7. No `apple-mobile-web-app-status-bar-style` `black-translucent` meta (the iOS standalone 59px bottom chin, D212); `viewport-fit=cover` stays.
8. Expanded composer (`.composer-dock.is-expanded`) uses opaque `inset: 0` (no `100dvh`) and never strips `env(safe-area-inset-top)` when `visualViewport.offsetTop > 0` (D226).

---

## 22. Design Engineering Craft & A11y Bar (HS242)

Executable rules mirrored in `AGENTS.md` and verified in loopback `--demo` (`?demo_view=catalog`, `?demo_view=skeleton`):

- **Live-code prototyping:** Never iterate from static mockups alone. Open `python3 deck_pwa.py --demo` at `/?demo_view=catalog` to inspect live semantic tokens, all 4 card primitives, system/routine tiles, controls, and the cold-start skeleton across all 6 themes (`Classic`, `Forest`, `Kyoto`, `Paper`, `Ceramic`, `Dither`) in light and dark schemes.
- **Typography & numerals:** Max 2 font families (system UI sans + monospace for code); `text-wrap: balance` on display titles; `font-variant-numeric: lining-nums tabular-nums` on every counter, percentage, metric, and timestamp; `>= 12px` minimum legible text.
- **Accessibility & touch:** `>= 4.5:1` contrast for text (`>= 3:1` for large text and non-text indicators) in every theme; semantic `<button>` elements with `aria-label` on icon-only controls; visible `:focus-visible` states; `prefers-reduced-motion: reduce` disables animations and transitions cleanly.
- **Motion discipline:** Compositor-only `transform` and `opacity` transitions (`150–260ms`, `var(--ease-out)`). Never animate `height`, `top`, or layout-thrashing properties.
- **Native 390px card visuals:** `skills/steer-visual/SKILL.md` + `steer visual check` enforce the same craft bar on agent-generated charts, scorecards, and diagrams (native Steer palette tokens, declarative conclusion headline, `tabular-nums`, WCAG AA contrast check, zero drop shadows, zero external CDNs).
