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

### Tier 1B — Mission Control Master-List Row (Herdr `340px` Left Rail beside Live Detail)
- Tight `~68–76px` scannable row: `3px` semantic rail, Owner + Kind/Hint pill + age on line 1, single-line truncated Subject on line 2, single-line `feed_summary` or `N steps` cue on line 3. Full Detail updates immediately in the adjacent pane as selection moves.

### Tier 2 — Card Detail View (`GET /api/item/<code>`)
- Full unclamped `Unblocks:` callout and full `body`.
- **Numbered Action Steps (`1. 2. 3.`) — Detail Only, Zero Checkboxes:**
  - Interactive `localStorage` step checkboxes (`steer:action-steps:*`) are intentionally removed everywhere (PWA and Herdr). Action cards are fast human steering nudges, not a local-only checklist app.
  - Render `action_meta.steps` as crisp numbered steps (`1`, `2`, `3` circular typographic badges) inside Card Detail only.
  - The **My Actions** shelf shows concise metadata (`3 steps · ~60s`), never checked counts.
- All links (Project links separated above child issues), inline `/media/` gallery + Lightbox, structured Context blocks rendered natively at sidebar type scale (never oversized GPUI `TextView.markdown()`), 1-tap Copy blocks (rendered once inline — never duplicated above Context), styled `>` draft-reply Copy callouts, collapsible Revisions, clickable Thread history, Follow-up composer, and `Fix & resend`.
- **First-Person Reply Receipt vs. Agent Update:** Closed/answered Detail cards render an unmistakable first-person receipt (`You replied`, `You chose A`, `You marked Done`, `You acknowledged`, `You approved`, `You declined`, `You held`) with a muted secondary delivery suffix (`✓ Delivered · 2:41 PM` / `Sending…`) and internal wire prefixes (`steer: `, `note: `) stripped from display text (never mutating stored wire text). Visually distinct from the amber `● Agent update · <sender>` banner so the operator never confuses their own reply with an agent status update.
- **Herdr GPUI Sidebar Type Scale:** `12.5px` semibold section headings, `12px` body/bullets/draft-reply quotes, `11.5px` mono code snippets, `10.5px` uppercase/label micro-captions, tight `6px` vertical rhythm.

### Herdr Left-Sidebar Badges (`mods/steer-side/`, Slice 2)
Herdr's left workspace sidebar can run either expanded (`>=160px`) or collapsed in **icon-only rail mode** (`<160px` / `44px` rail). `mods/steer-side/` badges must render cleanly in BOTH states:
- **Expanded sidebar (`>=160px`):** right-aligned compact numeric pill (`N` open, colored by highest severity — Urgent red, Action cobalt, Decision accent).
- **Collapsed icon-only rail (`<160px` / `44px`):** compact corner status dot or tiny numeric badge overlaid cleanly on the space/agent icon — zero text truncation and zero horizontal overflow.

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

## 5. Five-Theme Semantic Tokens (`shared/design-tokens.json`)

The PWA ships five themes (`classic` light/dark, `forest`, `kyoto`, `paper`, `ceramic`). Herdr Desktop maps the exact same semantic roles onto live `theme()` tokens so every user theme works automatically:

- **Decision:** `--approve` / `t.accent` (`--on-approve` / `t.solid_foreground`)
- **Action:** `--action`, `--action-rail`, `--action-bg`, `--action-border`, `--action-ink` / `t.ansi4` (light) or `t.ansi12` (dark)
- **Alert Urgent / Watch / Resolved:** `--alert-{urgent,watch,resolved}-*` / `t.blocked`, `t.ansi3`/`t.ansi11`, `t.done`
- **FYI:** `--border`, `--muted` / `t.border`, `t.muted`

---

## 6. Keyboard Triage Contract (Desktop)

- **Global shortcuts (optional `keys.json`):** `ctrl-shift-s` (toggle Mission Control), `ctrl-shift-d` (Quick Dump), `ctrl-shift-i` (toggle right drawer), `ctrl-shift-y` (System).
- **Focused Steer view (`focusable: true`):** `j`/`k` navigate cards, `a`/`b`/`c`/`1`–`9` pick option, `y`/`n` Yes/No, `d` Done, `g` Got it, `r` Reply, `s` Snooze, `p` Park/Unpark, `f` Fix & resend, `u` Undo, `t` toggle live agent peek, `Space` Lightbox, `Esc` back/close.

---

## 7. Universal 6-Second Undo

Destructive or state-changing actions (`decide`, `done`, `ack`, `steer`, `snooze`, `dump`, `park`, `waiting dismiss`) default to a `6s` undo window (`delay_seconds: 6`) surfaced in a single top Undo bar. Tapping **Undo** invokes the matching inverse route (`/api/undo`, `/api/unsnooze`, `/api/dump/undo`, `/api/item/<code>/park`) and restores the card immediately.

---

## 8. Workspace "Catch me up" (Status Rollup)

- `POST /api/workspace/<owner>/catchup` (authenticated, `application/json` CSRF guard, body `{}`) queues **one** structured prompt to that workspace's orchestrator listing the exact Waiting codes the operator sees plus open Alert codes, asking for ONE concise status card (390px visual when helpful) that clears resolved items with `--closes`.
- Per-workspace cooldown of `300s` (`meta` `workspace_catchup_at:<owner>`). Inside the cooldown the route returns `429` with `{ ok: false, reason: "cooldown", cooldown_until }` and queues nothing.
- `/api/state` and `/api/deck` expose `catchup_cooldowns: { [owner]: cooldown_until }`.
- **Waiting on agents** groups rows by workspace. Each group header carries one `↻ Catch me up` button that turns into a calm `✓ Requested · <age>` during the cooldown (PWA, Herdr, and the PWA System Team cards share `steer_core.catchupButtonState`).

## 9. Closing Action Cards from a Terminal (`steer done`)

- `steer done <CODE> [--remote | --url URL --token-file PATH] [--note TEXT | --note-file PATH | --note-file -] [--json]` marks one open Action card Done with an optional proof note, stored in Activity, and wakes the originating orchestrator once.
- Action-only twice over: the CLI fetches `GET /api/item/<CODE>` first and refuses non-zero (posting nothing) unless `kind == "action"` and `status == "open"`; the server rejects `decision: "done"` on every other kind with HTTP 400.
- Same custody as `steer actions --remote`: origin-bound keyring / `0600` token, zero ambient `STEER_TOKEN`, zero proxies, zero redirects, bearer scrubbed from errors, refused for workspace agent accounts.

## 10. Herdr Shared Badge Bus

`mods/steer/badge.js` is the only writer of `shared("steer.badge")` and publishes `steer_core.buildSteerBadge(...)` only: `{ total, urgent, actions, sysLevel, offline, byOwner: { [owner]: { open, urgent, actions, pulseState } }, byAgent: { [agent]: { count, urgent, topCode } } }`. It never carries tokens, server URLs, subjects, or card bodies, and it skips identical republishes.
