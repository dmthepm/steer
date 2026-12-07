# Steer

A right-docked native GPUI decision deck for Herdr Desktop that surfaces open agent Decisions, compact human Actions (with numbered steps and 1-click copy blocks in Detail), FYIs, Living Alerts, and collapsible shelves (My Actions, Waiting on agents, Snoozed) right beside your terminals, with 1-click jump to the originating live agent pane.

![Steer](preview.png)

> **Before you add it:** This mod talks over HTTP(S) to the Steer server URL you configure (`https://` for remote servers, or loopback `http://127.0.0.1` / `localhost` for local runs), reads `~/.config/herdr-app/steer.json`, stores or reads origin-bound bearer tokens via your OS credential store (`secret-tool` on Linux, `security` on macOS) or per-origin `0600` files inside `~/.config/herdr-app/data/steer/tokens/` using descriptor-safe `python3` helpers, and runs the OS URL opener (`open` / `xdg-open` / `rundll32`) when you click card links.

## What you see

A single vertical column (`place: "right"`, default width `360px`; also openable as a `420x680` floating window via Command Palette `Steer — Decision Deck`), styled strictly from Herdr's active `theme()` tokens so light and dark themes switch automatically:

- **Header bar** (`px: 12`, `py: 9`, `bg: t.chrome`, `1px` bottom border `t.border`): bold `14px` `Steer` title, pill status badge (`6px` dot + `N open` in `t.accent`, `All clear` in `t.done`, or `Offline` in `t.blocked`), and two `26x26` icon buttons on the right (`refresh.svg`, `gear.svg`).
- **Undo bar** (shown for `6s` after recording a decision, `bg: t.accent` at `0x20` alpha): `11.5px` summary on the left, primary `Undo` button (`h: 28`) on the right.
- **Workspace filter row** (shown when more than one workspace has open cards, `px: 10`, `pt: 8`, `gap: 5`): rounded pills (`All · N`, `<Workspace> · N`), active pill tinted with `t.accent`.
- **Scrollable deck** (`flex_1`, `min_h(0)`, `p: 10`, `gap: 10`, `overflow_y_scrollbar` with `ScrollHandle`):
  - **Decision card** (`rounded: 9`, `bg: t.background`, `border: t.border`, `p: 10`): `DECISION` pill (`t.accent`), workspace label, card code, optional live agent jump chip (`<tab> ↗`), relative age, `13px` semibold subject, `12px` muted summary, and either a stacked A/B/C option list (with `t.accent` border/tint and `Rec` badge on the recommended option) plus `Reply` and `Snooze`, or `Yes` / `No` / `Reply` / `Snooze`.
  - **Action card (Tier 1 feed):** `3px` cobalt left rail (`t.ansi12` on dark themes, `t.ansi4` on light themes), `ACTION` pill + optional hint pill (e.g. `~60s`, `sudo`), single-line `Unblocks:` callout (or `feed_summary`), compact tappable detail cue (`3 steps · Commands & details ›`), and three `28px`-tall buttons: `Done` (cobalt fill), `Save for later` / `Move to deck`, and `Reply`. Numbered steps, links, and fenced Copy blocks live strictly in Card Detail.
  - **FYI card:** `FYI` pill (`t.muted`), subject, body, and equal-height `Got it` + `Reply` buttons.
  - **Living Alert card:** `3px` severity left rail (`t.blocked` for `URGENT`, `t.ansi3`/`t.ansi11` for `WATCH`, `t.done` for `RESOLVED`), event/user/time metrics, tinted `Plain-English breakdown` box, and `Got it`, `Reply`, plus `Close in Sentry` on unresolved Sentry alerts.
- **Collapsible shelves** below the active cards (`My Actions` expanded by default; `Waiting on agents` and `Snoozed` collapsed by default):
  - `My Actions`: cobalt count badge, `Do anywhere` subtitle, parked action rows with `3px` cobalt rail, step count (`3 steps`), hint pill, and `To deck` button.
  - `Waiting on agents`: watch-colored count badge, subject, relative age, `waiting_ack.status` line, `Nudge` and `Hide` buttons.
  - `Snoozed`: muted count badge, wake timestamp, and `Wake` button.
- **Card Detail view (Tier 2):** replaces the deck list when any card or shelf row is clicked. Shows `← Back to deck`, card metadata, full multi-line `Agent update` banner when `waiting_ack.status` is present, Markdown `Context` rendered via `TextView.markdown(...).raw_html(false).selectable(true)`, clean numbered Action steps (`1`, `2`, `3` — zero checkboxes), external link chips, 1-click Copy blocks (`copy_blocks[]`), `Thread` history, and full action controls.
- **Setup form** (shown on first run, HTTP `401`/`403`, or clicking the gear icon): native `Input` fields for `Server URL` and `Bearer token`, `Save & connect`, and a 1-click `Connect to local --demo` button.

## How it behaves

- **Polling and visibility:** Polls `GET /api/state` every `8000ms` (configurable in `steer.json` between `3000ms` and `60000ms`). When `window()?.visible === false`, the timer skips the request; when the window is back, `render(cx)` schedules one deferred tick with `cx.timer.after` (render itself never fetches). In the Steer layout only the copy on screen polls, coordinated by the non-secret `shared("steer.poller")` lease.
- **Steer layout (optional):** `layouts/steer.json` adds a sidebar with Steer badges (`mods/steer-side`), a top bar with `Terminals | Steer · N`, `+ Dump` and `Files | Changes | Deck · N` (`mods/steer-tabs`), the Deck as a right drawer, and Mission Control (`340px` queue, live Detail, System, Activity) beside the focused agent's terminal. Ctrl/Cmd-click a `?card=CODE` link in any terminal to open that card.
- **Decisions and 6s Undo:** Clicking `A/B/C`, `Yes`, `No`, `Done`, `Got it`, or submitting a `Reply` posts to `POST /api/decide` with `delay_seconds: 6` and `expected_revision`, then displays the Undo bar for `6000ms`. Clicking `Undo` posts `POST /api/undo` with `{ code, decision_id }` and refreshes.
- **Action parking & numbered steps:** Clicking an Action card opens Card Detail showing clean numbered steps (`1. 2. 3.`), links, and 1-click Copy blocks (no local checkboxes). Clicking `Save for later` or `To deck` posts `{ parked: true | false }` to `POST /api/item/<code>/park`.
- **Copy blocks:** Clicking `Copy` writes the snippet via `cx.write_to_clipboard(text)` (falling back to `pbcopy` / `wl-copy` / `xclip` fed over stdin) and switches the button label to `Copied` for `1800ms`.
- **Inline replies & snooze:** Clicking `Reply` opens an inline `Input` composer and restores any draft saved in `localStorage` under `steer:reply-draft:<CODE>`. Clicking `Snooze` reveals `1h`, `3h`, `Tonight`, and `Tomorrow` presets that post to `POST /api/snooze`.
- **Jump to live agent:** Each card header resolves `(owner, target_agent)` against live `agents()` and `spaces()`: exact `target_agent` match on `tab_name`/`title` -> `run("pane.focus", { terminal })`, then space + role suffix match -> `run("pane.focus", { terminal })`, then matching space -> `run("space.select", { id })`.
- **Keyboard & commands:** `"focusable": true` responds to `nextCommand()` (`"focus"` focuses the root handle; `"refresh"` triggers `refresh(cx)`). Pressing `Escape` in Detail returns to the deck. On macOS, `setBadge(openCount)` updates the Dock icon badge and clears it in `close()`.

## Built from

- **Folder layout:**
  - `mods/steer/mod.json` — right-dock default (`size: 360`), `focusable: true`, floating `window` overlay (`420x680`), and Command Palette entries (`Steer — Decision Deck`, `Steer: Refresh Queue`).
  - `mods/steer/main.js` — `SteerMod extends View` lifecycle, `checking()` guard, visibility-paused poll loop, `close()`, Undo timer, workspace filters, `localStorage` reply drafts.
  - `mods/steer/api.js` — thin `fetch()` client for `GET /api/config`, `GET /api/deck`, `GET /api/item/<code>`, `POST /api/decide`, `POST /api/undo`, `POST /api/item/<code>/park`, `POST /api/snooze`, `POST /api/unsnooze`, `POST /api/waiting/nudge`, `POST /api/waiting/dismiss`, `POST /api/alert-close-request`.
  - `mods/steer/auth.js` — URL scheme validator, `${appHome()}/steer.json` loader/writer, OS keyring (`secret-tool` / `security`) and `0600` token file custody, secret scrubbing.
  - `mods/steer/steer_core.js` — byte-identical mirror of `shared/steer_core.js` (pure ES module helpers for `feed_summary`, `copy_blocks`, `buildActionFeedCue`, `formatAge`).
  - `mods/steer/cards.js` — pure GPUI renderers for Decision, Action, FYI, Alert, Card Detail, shelves, and Setup form.
  - `mods/steer/ui.js` — `theme()` semantic palette, alpha tinting, reusable buttons/pills, clipboard copy, safe URL opener, and agent-jump resolver.
  - `mods/steer/icons/*.svg` — uniform `16x16` `currentColor` icons mirrored byte-for-byte from `shared/icons/`.
  - `mods/steer/{mission,poller,system,activity,link,triage}.js` — Mission Control, the single poller, System and Activity views, the terminal link handler, and the keyboard router; `mods/steer/steer_bus.js` (mirrored into `steer-tabs/` and `steer-side/` from `shared/steer_bus.js`) holds the shared-bus readers and pure layout command planners.
  - `mods/steer-tabs/`, `mods/steer-side/` — the Steer layout's top bar and sidebar (`place: "none"`).
  - `layouts/steer.json` + `layouts/steer.svg` — the Steer layout and its picker preview; `keys.json` — optional key snippet to merge into `~/.config/herdr-app/keys.json`.
- **GPUI & Herdr APIs used:** `gpui-kit` (`View`, `div`, `svg`), `gpui-base` (`h_flex`, `v_flex`, `InputState`, `Input`, `TextView`, `ScrollHandle`), `herdr` (`agents`, `appHome`, `checking`, `exec`, `home`, `nextCommand`, `notify`, `readTextFile`, `run`, `setBadge`, `settings`, `spaces`, `theme`, `window`, `writeTextFile`).

## Watch out

- **`herdr-app check` safety:** `init()` returns immediately when `checking()` is `true`, so no timers, `exec()`, file reads, or `fetch()` calls run during validation. Always access `window()?.visible` with optional chaining because `window()` is `null` during checks.
- **URL and secret rules:** `auth.js` rejects cleartext `http://` to any non-loopback host, embedded `user:pass@` credentials, and control characters. Tokens are keyed by full normalized origin (scheme, host, and explicit port), never shared across servers, and no installation-wide token path is ever probed implicitly (an explicit `token_file` in `steer.json` is read only when `token_origin` matches `url`'s canonical origin). Blank-token Setup refuses any unconfigured remote or loopback origin with zero HTTP probes. All token reads, atomic `0600` token writes, keyring stores, and clipboard fallbacks run through descriptor-safe `python3` helpers (`O_DIRECTORY | O_NOFOLLOW`, `fstat` uid/mode verification, unlink-before-exec stdin FD, zero shell interpolation, zero argv secrets, zero `shared()` usage).
- **QuickJS runtime & CAS file writes:** Herdr's QuickJS runtime does not expose global `TextEncoder` / `TextDecoder`, so `auth.js` encodes UTF-8 (including surrogate pairs) in pure JS before hashing origins with SHA-256. Every `writeTextFile(path, text, expected)` call must pass the 3rd compare-and-swap argument (`null` when creating a new staged file, or the exact prior file content string when updating `steer.json`).
- **Every clickable element needs `.id(...)`:** GPUI requires a unique `.id(...)` before `.on_click(...)` and `.hover(...)`; keep IDs unique across deck cards, Detail view, and shelves.
- **Scroll containers:** The deck uses plain `.flex_1().min_h(0).overflow_y_scrollbar().track_scroll(this.scrollHandle)` rather than `v_virtual_list` so variable-height cards never collapse to `0px`.
- **Key routing:** a `<mod>.<command>` key reaches only shown copies, and the Steer layout always keeps one `steer` copy hidden in a stack, so `keys.json` binds the layout's global keys to `steer-tabs.*` (always on screen). The `mod:steer` letter keys apply only while a Steer view has keyboard focus and are ignored while a text field is open.
- **Out of scope:** inline authenticated `/media/` image rendering inside Detail.

## Done when

- `herdr-app check ~/.config/herdr-app/mods/steer` exits `0` with zero warnings and renders the offline check state without touching network or `exec`.
- Connecting to `deck_pwa.py --demo` via `Connect to local --demo` loads all 4 card types (Decision, Action, FYI, Alert) plus shelves in both light and dark Herdr themes with zero hardcoded colors.
- Clicking an Action card opens Detail with clean numbered steps (`1`, `2`, `3`) and 1-click Copy blocks; `Save for later` moves the card into `My Actions` and `To deck` moves it back.
- Clicking a Decision option or `Done` posts to `POST /api/decide` (`delay_seconds: 6`), shows the Undo bar, and clicking `Undo` restores the card via `POST /api/undo`.
- Clicking a live agent chip focuses that terminal pane via `run("pane.focus", { terminal })`, and minimizing/hiding the window stops polling until the window becomes visible again.
- `herdr-app shot /tmp/steer-preview.png` captures a clean rendered frame with legible contrast in the active Herdr theme.
- `herdr-app check` on `mods/steer-tabs` and `mods/steer-side` exits `0`, and switching to the Steer layout shows badges in both the expanded sidebar and the folded `44px` rail.
