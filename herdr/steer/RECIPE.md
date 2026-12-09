# Steer

A native GPUI decision deck for Herdr Desktop. Open agent Decisions, human Actions (numbered steps and 1-click Copy blocks in Detail), FYIs and Living Alerts sit beside your terminals; you answer with one click or one key, attach screenshots and notes, preview authenticated image attachments inline and zoom them in a full-window Lightbox, and jump straight to the live terminal of the agent that asked. It ships two ways: a standalone right-docked mod for any layout, or the full `steer` layout with Mission Control beside the focused agent.

![Steer](preview.png)

> **Preview image:** `preview.png` is a real capture from `deck_pwa.py --demo` (Mission Control open on the chart card with the loaded `/media/` thumbnail) taken via `herdr-app shot preview.png`.

> **Before you add it:** this mod reaches the network (the Steer server URL you configure: `https://`, or loopback `http://127.0.0.1` / `localhost` only), runs programs (`python3` for descriptor-safe token, media and attachment helpers; `secret-tool` on Linux or `security` on macOS for the OS credential store; `xdg-open` / `open` for links and external image viewing; `wl-copy` / `xclip` / `pbcopy` as a clipboard fallback), reads `~/.config/herdr-app/steer.json`, and reads and writes only under `~/.config/herdr-app/data/steer/` (`tokens/`, `private/` staging, `media/`). Files you attach are read from wherever you pick or drop them.

## What you see

Everything is drawn from the live `theme()` tokens, so light and dark themes switch by themselves.

- **Standalone mod (`mods/steer/`, `place: "right"`, `360px`; or a `420×680` floating window from the palette entry `Steer — Decision Deck`):**
  - **Header** (`px 12`, `py 8`, `t.chrome`, `1px` bottom border): bold `Steer`, a status pill (`N open` in `t.foreground`, `All clear` in `t.done`, `Offline` in `t.blocked`), `+ Dump`, refresh and gear buttons. Standalone (right dock), the header is one job row: `Deck · N | Activity | Live | Playbooks`, `+ Dump` and the gear. Mounted `bare: true` (the Steer layout's drawer) it has zero chrome: it shows the job picked in the top bar, whose segment gets a `2px` underline while `Terminals` stays filled.
  - **Undo bar** for `6s` after any undoable action (`t.raised`, hairline bottom): summary left, ink `Undo` right.
  - **Mini-tabs** `Deck | Activity | System`, then workspace pills (`All · N`, `<Workspace> · N`) when more than one workspace has open cards.
  - **Deck** (`p 10`, `gap 10`, scrolls): Decision cards (`DECISION` pill, stacked `A/B/C` options with a `Rec` badge, or `Yes` / `No`), Action cards (`3px` cobalt rail `t.ansi12` dark / `t.ansi4` light, hint pill, `Unblocks:` line, `3 steps · Commands & details ›` cue, `Done`, `Save for later`, `Reply`, `Open shell`), FYI cards (`Got it`, `Reply`), Living Alerts (`3px` severity rail, metrics, `Plain-English breakdown`, `Got it`, `Close in Sentry`). Cards with media show `N attachments — open card for details`. Below: collapsible `My Actions`, `Working with agents` (grouped by workspace with `↻ Catch me up`) and `Snoozed` shelves. Empty: the Balance Deck card plus the quiet one-line pulse strip.
  - **Card Detail:** `← Back to deck`, header, reply receipt or amber `● Agent update` banner, full `Unblocks:`, body, numbered steps (`1. 2. 3.`, no checkboxes), links, Copy blocks, structured Context, **Attachments gallery**, Thread, controls, Reply / Follow-up composers, `Fix & resend`.
  - **Attachments gallery (Detail):** a caption row `Attachments · N` (plus `Space · Lightbox` when any are images) over a horizontal strip, `gap 8`. Image thumbs are `132×96`, `rounded 8`, `1px t.border` (hover `t.accent`), drawn with `image("data/steer/media/<origin-hash>/<item>-<idx>.<ext>")`, each with a `i / N` badge (`10px` semibold on `t.background` at `0xcc`) in the top-left corner; while downloading they show an image icon and `Loading…`, on a network failure `Unavailable`. Diagrams (`DIAGRAM`, `t.ansi6`), videos (`VIDEO`, `t.ansi5`) and images Herdr cannot show (HEIC, unsafe SVG, too large) are `188px` cards: type pill, `i / N`, `<CODE> · attachment i`, one muted line, and `Open in browser ↗`.
  - **Lightbox** (dialog at `92%` of the window in integer px, clamped `640–1440 × 480–960`, else `1040 × 760`): `46px` header (title, caption, `←` `i / N` `→` when there are 2+ images, `−` `1×` `+`, `Open externally` for PNG / JPEG / WebP / GIF only, `×`), the image in a scroll viewport on `t.canvas`, and a `30px` footer listing the keys.
  - **Composers:** inline Reply (Quick-Steer chips `↻ Still fresh?`, `Show visual`, `2nd opinion`, `<A> + note…`; text field; attachment row; `Cancel` / `Send reply`), Follow-up on closed cards (text, attachment row, `Send follow-up`). The attachment row holds removable chips (`icon · name · size · ×`, `t.raised`), a subtle `Attach` button and `or drop files here`.
  - **Setup** (first run, a `401`/`403`, or the gear): `Server URL`, `Bearer token`, `Save & connect`, `Connect to local --demo`, `Sign out` (remote servers) and `Cancel`.
- **Quick Dump dialog (`560×280`, role `dump`):** title + target (`→ Product` / `Auto-route`), workspace pills, a multi-line field, link chips for pasted URLs, the attachment row, `Ctrl/⌘+Enter to send · 6s undo`, `Send thought`.
- **Quick Dump with a context (`560×340`):** opened from Live or Card Detail (below), titled `Ask`, with a `↳ <context> ×` line under the workspace pills and up to three starter chips (`Audit & propose fix`, `What's using swap?…`, `Why now?…`).
- **Full `steer` layout** (`layouts/steer.json`, `"title": "Steer"`, preview `layouts/steer.svg`) — based directly on Herdr's shipped `main.json` with only 3 Steer insertions (`tabs` → `steer-tabs`, `panel-body` → `steer-drawer`, `sheet` → `stage` stack + `link_handlers: ["steer"]`):
  - Left: Herdr's native `sheet-side` sidebar verbatim (`part`: `"top"`, `"spaces"`, `"agents"`, `"foot"`), `268px` (folds to a `44px` rail), keeping remote machine lists, child helper trees, `Ctrl+P` search, cluster/priority toggles, drag-resizable Spaces/Agents divider, right-click menus, and the bottom `This computer` + Settings footer across future Herdr updates.
  - Top: `mods/steer-tabs` bar, `46px`: sidebar button, the space's tabs, `+` menu; right side ONE job bar `Terminals | Deck · N | Activity · N | Live ● | Playbooks ●` (red dot on urgent cards, level dots on Live / Playbooks), `+ Dump`, `Files | Changes` and a gear. "Deck" appears once on screen. A density ladder (L0..L4: an icon-only `+` Dump first, then tighter padding, then dots for counts, then `Panel ▾`; Terminals keeps its word at every level because `>_` is the System mark) keeps every job segment whole from `1024` to `2560px` windows at `11–20px` fonts, sidebar expanded or folded.
  - **Stage (rounded `11px` sheet):** **Terminals** (Herdr's native `sheet-pane` active tab + margins, plus an optional `380px` right panel stacking Files, Changes and the `steer` drawer) or **Mission Control** (`steer` with `role: "mission"`, weight 3, min `320px`: no nav row of its own (the top bar picks the job; the old `fleet` / `machine` names still open Live / Playbooks); the queue carries its own header — an `Actions` filter chip, workspace pills (`+N` when they don't fit; two rows on narrow rails), `Pin`, `Newest | Oldest`; a compact queue that grows with the pane (`clamp(264, 28%, 380)`; drag `180–440px`, double-click to reset) beside a full Detail canvas centred in at most `760px` — collapsing automatically to single-column drill-in below `560px`; on a window under `1366px` the sidebar folds to its rail as Mission opens) next to `{ "agent": "focused" }` (weight 2, min `340px`), the live terminal of the pinned or focused agent.

## How it behaves

- **Agent status:** Herdr's native `sheet-side` sidebar and the focused-agent block use Herdr's own status (`working`, `blocked`, `done`, `idle`) and colors (`t.working`, `t.blocked`, `t.done`, `t.idle`) directly without forking sidebar code. Mission Control defaults to pinned terminal peek (`Pin · <terminal>`) so browsing cards keeps your pinned terminal steady unless you opt into `Follow` or click an explicit `<agent> ↗` jump chip.
- **Polling:** only the Steer copy on screen polls `GET /api/state` (every `poll_ms`, default `8000`, clamped `3000–60000`), coordinated by the non-secret lease `shared("steer.poller")`; `GET /api/system` loads on boot and every `45s` while visible. A hidden window pauses; coming back schedules one deferred tick. `render()` never fetches.
- **Deciding:** option / `Yes` / `No` / `Done` / `Got it` / `Reply` post `POST /api/decide` with `delay_seconds: 6` and `expected_revision`; the Undo bar offers `Undo` for `6s` (`POST /api/undo`, `/api/unsnooze`, `/api/dump/undo`, `/api/item/<code>/park`, `PUT /api/routine-presets/<id>`).
- **System = Live | Playbooks:** two jobs in the top bar, each with a level dot; the `system` alias lands on the alerting one (else the last one used, else Live).
- **Tap anything:** a Live vitals row, a Needs you pill, the words of an empty setup slot, a stuck message's `Ask System…` and the quiet `>_` beside the card code in Detail (hidden on System cards and 1-workspace installs) open Quick Dump with that context (`openContextDump`; overlay props are plain strings checked against `steer_core.CONTEXT_KINDS`). Plain starters send their fixed registry prompt with `context_ref` and the 6s Undo; `…` starters only fill the field; `×` drops the context and keeps the text. Each context keeps its own draft (`steer:dump-draft:ctx:<kind>:<id>`), and every send carries `context_ref` to one explicit workspace (System by default). Card context has no starters.
- **Stuck deliveries:** `N messages couldn't be delivered` under Needs you unfolds the list: team · age, subject, reason, `Retry`, `Dismiss` (6s Undo) and, after two failed attempts, `Ask System…`; the foot holds `Retry all · Dismiss all`. One request per message at a time; the guard is released as soon as the POST settles, before the `/api/system` refresh.
- **1-click setup / fix rows:** an empty slot (no other boxes, no watchers, no teams, no playbooks) shows one calm row, `Ask <System> to set up` (or `Copy prompt` while offline), which sends a fixed prompt from `steer_core.SETUP_PROMPTS` to the System team through `POST /api/dump` with a 6s Undo, and points the terminal peek at the System orchestrator. The pinned terminal is left alone: it stays for card handoff (`x`). A warn / crit surface (Needs you, a loud Live tile, a playbook needing care) shows `Audit & propose fix`, a fixed prompt naming only a slug-validated id. Healthy surfaces add nothing.
  - **Live** (what is happening now): a vitals band (quota pool percent + multi-tank meter on the left, `Mem` / `Disk` / `Swap` / `CPU` meters on the right; a click opens the full Capacity or Host tiles), `NEEDS YOU` only while something alerts, ONE `TEAMS` hairline list (active teams first with `N agents` and `Catch me up`, standby teams muted; a click expands live roles and the idle drawer), and a quiet one-line infra footer (Watchers · Steer service · other boxes) that opens on its own while not ok. No routines or presets on Live. Older servers without `tiles[]` keep the Pools + Host Vitals cards.
  - **Playbooks** (what runs for you): `Scheduled` / `On demand` filter toggles (none pressed = all), the `STEER PRESETS` hairline-row card pinned on top (title, schedule line, live status line, `On` / `Off` switch), then one hairline-row card per workspace with on-demand playbooks (Catch Up, a tint-only violet `On demand` badge, `Catch me up button` as its trigger line) before scheduled routines. Older servers keep the read-only Routines tiles. A switch or a schedule slot saves optimistically through `PUT /api/routine-presets/<id>` (fresh `Idempotency-Key`), rolls back with an error on failure and offers the `6s` Undo.
  - **Routine Inspector:** every row opens it in place of Playbooks (`← Back` or Esc returns): header bar with owner pill, status dot and the preset switch or `On demand` badge, quick-steer chips (`Run now`, `Change time`, `Pause`, `Edit instructions`; on-demand playbooks drop `Change time` for `Add a source`), a vertical pipeline rail (`Schedule` first, or `Trigger` · `Catch me up button` on demand), hairline facts (`Cadence`, `Schedule`, `Runner`, `Last run`, `Delivery`; on demand `Trigger` replaces cadence / schedule / next run) and `INSTRUCTIONS · <skill>/SKILL.md` as unboxed page prose, centred in at most `760px` in Mission and full width in the drawer. Chips only pre-fill Quick Dump through the same-owner-only routine prefill, except an on-demand Catch Up's `Run now`, which sends the same `POST /api/workspace/<owner>/catchup` as `Catch me up` and shares its cooldown. `GET /api/routine/<owner>/<id>` starts from the row click, never from `render()`.
- **Media previews:** opening a card (click, `j`/`k`, a terminal link, the sidebar) starts its image downloads from that handler. Each `(origin, item, idx)` downloads once (in-flight dedupe; a new `revision_count` refetches). Thumbs appear as files land. A `401` from `/media/` clears that server's cache and opens Setup.
- **Lightbox:** click a thumb (opens at exactly that image; a failed one is retried first) or press `Space` on the selected/open card (opens at the first image; if nothing is cached yet it opens as soon as the first image lands). Zoom steps `1× → 1.5× → 2× → 3× → 4×` with `+`/`=`, back with `-`, `0` resets, double-click toggles `1× ↔ 2×`. The image is laid out at the zoomed size inside a two-axis scroll area, so scrolling or dragging the scrollbars pans. `←` / `→` step (wrapping) and reset zoom; `O` / `Open externally` opens a cached raster file in the OS viewer (never an SVG, which stays inside GPUI's non-scripted renderer); `Esc` or `×` closes and Herdr hands the keyboard back to the deck.
- **Attachments:** `Attach` opens the system file picker (`pickFiles`, multiple); dropping files on the Quick Dump dialog, a Reply box or a Follow-up box adds them too. Each file is checked and encoded by a local helper before it shows as a chip; refusals appear in the row (`Symlinks can't be attached…`, `Each attachment must be 5 MB or smaller.`, `At most 4 attachments per message.`). Quick Dump requires a workspace pill (or a `team:` prefix) before it sends files. Text and attachments clear only when the server accepts the POST; a network error or `409` keeps both, and a Dump `Undo` puts text, links and files back.
- **Links in terminals:** Ctrl-click (Cmd-click on macOS) a Steer URL containing `?card=CODE` in any terminal to open that card in Mission Control (or the drawer); any other link passes through.
- **Desktop attention:** on macOS `setBadge(openCount)` shows the open count on the Dock icon. Only the lease holder clears it on close; the Quick Dump and Lightbox dialogs never touch it.
- **Dialogs own the keyboard:** while Quick Dump or the Lightbox is open, the deck behind it ignores `steer.*` actions (Esc, letters, Space) through a short non-secret modal lease on `shared("steer.modal")`; it resumes the moment the dialog closes (or after `60s` if a dialog crashed).
- **Hover:** cards, thumbs, pills and buttons lighten (`t.hover`) or sharpen their hairline (`t.input`); the selected card keeps a `1px` `t.foreground` hairline; nothing animates on a timer.

## Install

### Mode 1 — Standalone mod (any layout)

1. Copy `mods/steer/` to `~/.config/herdr-app/mods/steer/` (rename the folder and its `mods/steer/` icon paths if the name is taken).
2. `herdr-app check ~/.config/herdr-app/mods/steer` must exit `0`.
3. The first time Herdr sees the folder it docks Steer on the right (`360px`); the palette also has `Steer — Decision Deck` and `Steer: Refresh Queue`.
4. Optional keys: merge the `global` and `mod:steer` sections of `keys.json` into `~/.config/herdr-app/keys.json` (ask before replacing a key you already use).

### Mode 2 — Full `steer` personal layout

```sh
cd herdr/steer
cp layouts/steer.json layouts/steer.svg ~/.config/herdr-app/layouts/
cp -R mods/steer mods/steer-tabs ~/.config/herdr-app/mods/
mkdir -p ~/.config/herdr-app/themes && cp themes/*.json ~/.config/herdr-app/themes/
for m in steer steer-tabs; do herdr-app check ~/.config/herdr-app/mods/$m; done
herdr-app do layout.switch '{"name":"steer"}'
```

**Optional Steer themes (`themes/*.json`):** copying `herdr/steer/themes/*.json` (`dither-dark`, `dither-light`, `kyoto`, `paper-light`, `paper-dark` — derived directly from Steer's `static/css/tokens.css` and `themes.css`) into `~/.config/herdr-app/themes/` makes all five Steer palettes appear automatically in Herdr Desktop's Settings › Theme picker (without colliding with Herdr's built-in `paper` theme).

Only **2 mods** (`steer` + `steer-tabs`) are needed — the left sidebar (`sheet-side`) and pane headers (`sheet-pane`) stay 100% native Herdr so future Herdr updates never break them. Merge all three sections of `keys.json` (`global`, `layout:steer`, `mod:steer`) into your `keys.json`. Herdr's shipped layouts and mods are untouched: `ctrl-shift-l` cycles back to your previous layout at any time, and deleting the copied files removes Steer. The layout's Settings › Look card offers `pane_gaps`, `sidebar_button`, `space_marks`, `helpers`, `triage_terminal_peek`, and `steer_text_size` (`Match terminal` default vs `Compact`).

## Configuration & security

- **Connect:** Setup (gear) → `Server URL` + `Bearer token` → `Save & connect`, or `Connect to local --demo` for `python3 deck_pwa.py --demo` on `http://127.0.0.1:8787`. Non-secret settings live in `~/.config/herdr-app/steer.json` (`url`, `demo`, `poll_ms`, optional origin-bound `token_file` / `token_origin`).
- **URLs:** `https://` to any host, `http://` only to `127.0.0.1`, `localhost` or `[::1]`; embedded credentials and control characters are refused.
- **Token custody:** tokens are keyed by full canonical origin (scheme, host, explicit port + SHA-256 suffix). They go to the OS credential store (`secret-tool` / `security`, service `herdr-steer`) or a per-origin `0600` file in a verified `0700` `data/steer/tokens/`. Every read and write runs through descriptor-safe `python3` helpers (`O_DIRECTORY | O_NOFOLLOW`, `fstat` owner/mode checks, unlink-before-exec stdin). Tokens never appear in argv, environment variables, `shared()` / `shared.json`, overlay props or logs. `Sign out` clears the keyring entry and token file for that server.
- **Media cache:** `/media/<item>/<idx>` is fetched by the `PY_MEDIA` helper, which resolves the origin-bound token itself, ignores proxy environment variables (`ProxyHandler({})`), never follows redirects (a bearer token can't be forwarded to another host), caps bodies at `8 MiB` (both `Content-Length` and the streamed bytes), sniffs magic bytes against the `Content-Type` (PNG, JPEG, WebP, GIF, and static SVG only: parsed with `xml.etree.ElementTree` against an element / attribute / namespace allowlist on decoded values, declarations refused, then re-serialized), and writes `0600` files atomically (`O_EXCL | O_NOFOLLOW` temp file, `fsync`, `os.replace`) into verified `0700` `~/.config/herdr-app/data/steer/media/<origin-hash>/`. Each origin keeps at most `64` files and `64 MiB` (oldest first). The cache for a server is purged on any `401` (`/media/`, `/api/*` or Quick Dump), on `Sign out`, and when you switch to another server. Purges take an `flock` on `data/steer/media/.lock` and bump `data/steer/media/.epoch`; a download captures the epoch before its token lookup and re-checks it under that lock before it creates any file (the lock is held through the atomic rename), so a download that started before a purge discards itself and can never repopulate the cache.
- **Attachments:** the same limits as the server and the PWA: at most `4` files, `5 MB` each, `10 MB` per request; `.png .jpg .jpeg .webp .heic .md .markdown .txt` (the server refuses GIF and SVG uploads). Files are read by `PY_READ_ATTACHMENT`: absolute paths only, symlinks, folders, FIFOs and devices refused, size checked before reading, image magic bytes must match the extension, text must be UTF-8.

## Keyboard shortcuts

| Where | Key | Does |
|---|---|---|
| Anywhere (`global`) | `ctrl-shift-s` | Toggle Terminals ⇄ Mission Control |
| | `ctrl-shift-d` | Quick Dump |
| | `ctrl-shift-i` | Dock the current job as a drawer beside Terminals |
| | `ctrl-shift-a` | Deck with the `Actions` chip pressed (open + saved Actions beside pinned terminal) |
| | `ctrl-shift-y` | Live / Playbooks (smart landing) |
| Focused Steer view (`on_key_down`) | `j` / `k` | Next / previous card (Detail follows; agent peek stays pinned unless `Follow` is enabled in the queue header) |
| | `a` `b` `c`, `1`–`9` | Pick an option |
| | `y` / `n` | Yes / No |
| | `d` / `g` | Done / Got it |
| | `r` / `s` / `p` / `f` | Reply / Snooze / Park ⇄ Unpark / Fix & resend |
| | `u` | Undo |
| | `t` | Toggle the live terminal peek (Mission Control) |
| | `x` | Hand off card to pinned terminal (`Do in <pinned>` / `Send to <pinned>`) |
| | `Shift+Enter` | Coding Mode on the card's agent pane |
| | `Space` | Lightbox for the card's images |
| | `Tab` | Cycle shelves |
| | `Esc` | Back / close |
| Lightbox | `+` `=` / `-` / `0` | Zoom in / out / reset (`1×`–`4×`) |
| | double-click | `1× ↔ 2×` |
| | `←` / `→` | Previous / next image |
| | `O` | Open externally |
| | `Esc` | Close |
| Quick Dump | `Ctrl/⌘+Enter` | Send |

**Superpowers:** the `{ "agent": "focused" }` block shows your pinned (or followed) live agent terminal beside Mission Control; `Do in <pinned>` (`x`) hands a card straight to that terminal; `Open shell` on Action cards runs `steer show <code> --remote` in a terminal on the right; the terminal link handler opens `?card=` links in place; Herdr's native `sheet-side` sidebar and `sheet-pane` headers stay intact across Herdr upgrades.

## Built from

- **Layout node tree (`layouts/steer.json`):** based directly on Herdr's shipped `main.json` (`root` row, `chrome`, `titlebar: "none"`, `link_handlers: ["steer"]`, `preview: "layouts/steer.svg"`) → native `sidebar` column `268px` (min `44`, resizable divider) of four `sheet-side` blocks (`props.part`: `top` `46px`, `spaces` weight 3, `agents` weight 2, `foot` `42px`) + `work` column → `tabs` block `46px` (`steer-tabs`, `window_drag`) + `work-body` row → `sheet` row (corners `[11,11,11,11]`, outside `chrome`) → `stage` stack: `terminals` row (`main` `{ "tab": "active", "pane": { ..., "header": { "content": { "mod": "sheet-pane" }, ... } } }` + `panel` column `380px`, hidden, → `panel-body` stack `files | changes | steer-drawer` = `steer` `{ role: "drawer", bare: true }`) | `triage` row (`triage-steer` weight 3 min `320` = `steer` `{ role: "mission" }`, `triage-agent` weight 2 min `340` = `{ "agent": "focused" }`).
- **`steer` roles (`props.role`):** `drawer` (default / standalone), `mission`, `dump` (dialog `560×280`), `lightbox` (dialog, integer px, props `{ items: [{ path, caption, url }], idx, title }`).
- **Files:**
  - `mods/steer/mod.json` — right dock `360`, `focusable`, window overlay `420×680`, link rule `[?&]card=[A-Z]{1,3}[1-9][0-9]{0,4}`, palette entries.
  - `mods/steer/main.js` — the `View`: roles, lifecycle, handlers, purge triggers, Setup / Sign out.
  - `mods/steer/cards.js` — the four primitives, Detail, shelves, composers, Setup.
  - `mods/steer/media.js` — `PY_MEDIA` helper, `MediaCache` (in-flight dedupe, handler-driven), gallery strip and attachment cards, `purgeOriginCache` / `purgeAllMediaCaches`.
  - `mods/steer/lightbox.js` — prop sanitizer, overlay spec, `LightboxState` (zoom ladder, stepping, double-click), integer px dialog size, raster-only external open, renderer.
  - `mods/steer/modal.js` — modal lease (`shared("steer.modal")`) for Quick Dump and the Lightbox.
  - `mods/steer/attachments.js` — `PY_READ_ATTACHMENT`, `AttachmentSet`, picker / drop wiring, chip row.
  - `mods/steer/dump.js` — Quick Dump composer; `mods/steer/api.js` — `fetch()` client (`attachments: [{ name, mime, data_b64 }]` on `/api/dump` and steer `/api/decide`, 10 MB guard); `mods/steer/auth.js` — URL rules and token custody; `mods/steer/ui.js` — theme roles, buttons, clipboard, URL opener, agent resolver.
  - `mods/steer/mission.js`, `mods/steer/poller.js`, `mods/steer/system.js`, `mods/steer/activity.js`, `mods/steer/balance.js`, `mods/steer/badge.js`, `mods/steer/undo.js`, `mods/steer/triage.js`, `mods/steer/link.js`, `mods/steer/routines.js` — Mission Control, single poller, System, Activity, Balance Deck, badge bus, Undo, keyboard router, link handler, Playbooks (Steer presets + workspace playbooks) + Routine Inspector.
  - `mods/steer/steer_core.js` (mirror of `shared/steer_core.js`) and `mods/steer/steer_bus.js` (mirrored into `mods/steer-tabs/steer_bus.js`); `mods/steer/icons/*.svg` mirror `shared/icons/`.
  - `mods/steer/type_scale.js` (`typeScale()`, mirrored byte-for-byte into `mods/steer-tabs/type_scale.js`).
  - `mods/steer-tabs/main.js` + `mods/steer-tabs/mod.json` + `mods/steer-tabs/icons/` (`sidebar`, `plus`) — top bar (`place: "none"`). Sidebar (`sheet-side`) and pane headers (`sheet-pane`) remain native Herdr mods.
  - `layouts/steer.json`, `layouts/steer.svg`, `keys.json`, `themes/{dither-dark,dither-light,kyoto,paper-light,paper-dark}.json`.
- **Herdr API used:** `gpui-kit` (`View`, `div`, `svg`, `image`), `gpui-base` (`h_flex`, `v_flex`, `InputState`, `Input`, `TextareaState`, `ScrollHandle`), `herdr` (`agents`, `appHome`, `checking`, `closeOverlay`, `exec`, `focused`, `home`, `layout`, `layoutOptions`, `nextCommand`, `notify`, `openOverlay`, `pickFiles`, `props`, `readTextFile`, `run`, `setAgentOrder`, `setBadge`, `setShared`, `settings`, `shared`, `spaces`, `terminals`, `theme`, `window`, `writeTextFile`), element hooks `.on_drop`, `.on_size_change`, `.track_scroll`. Commands: `agent.focus`, `pane.focus`, `space.select`, `terminal.open`, `layout.select`, `layout.toggle`, `layout.resize`.
- **Programs:** `python3`, `secret-tool` / `security`, `xdg-open` / `open`, clipboard tools. **Server endpoints:** `/api/config`, `/api/state`, `/api/item/<code>`, `/api/decide`, `/api/undo`, `/api/dump`, `/api/dump/undo`, `/api/snooze`, `/api/unsnooze`, `/api/item/<code>/park`, `/api/waiting/*`, `/api/recent`, `/api/system`, `/api/routine/<owner>/<id>`, `/api/routine-presets/<id>` (`PUT`), `/api/balance-deck/vote`, `/api/card/fix-resend`, `/api/workspace/<owner>/catchup`, `/api/alert-close-request`, `/media/<item>/<idx>`.
- **Art:** `mods/steer/icons/*.svg` (`16×16`, `currentColor`, stroke `1.75`), `layouts/steer.svg`.

## Watch out

- **`herdr-app check`:** `init()` returns at `checking()` before any timer, `exec`, file read or `fetch`; `window()` is null there, so always `window()?.visible`. The Lightbox role renders `No cached image to show.` in a check.
- **QuickJS:** no `TextEncoder` / `TextDecoder` (pure-JS UTF-8 + SHA-256 in `auth.js`); every `writeTextFile(path, text, expected)` passes the third compare-and-swap argument; no `setTimeout` (use `cx.timer`); never keep a `cx` on `this`.
- **Pure `render()`:** no `localStorage` writes, no `set_value()`, no `setShared()`, no `exec` / `fetch` / file I/O in `render()`. Media downloads start in `openDetail` / `selectIndex` / `refresh`; attachment sets are created by the open handlers; `on_size_change` and key handlers own the Lightbox state.
- **Embedded Python:** `PY_MEDIA` and `PY_READ_ATTACHMENT` are `String.raw` template literals passed with `python3 -c`. They must never contain a backtick or `${`; use `chr(92)` / `chr(96)` / `bytes.fromhex(...)` instead.
- **`image()` paths** are relative to `~/.config/herdr-app` and must match `^data/steer/media/<24 hex>/<item>-<idx>.(png|jpg|webp|gif|svg)$`; anything else is dropped from Lightbox props.
- **Lightbox size:** overlays take integer px. `lightboxDialogSize()` reads `window()` width / height when the build reports them; otherwise the dialog is `1040 × 760`.
- **Dual-axis scroll:** the viewport uses `overflow_scrollbar()` when the build has it, else `overflow_scroll()`, else `overflow_x_scrollbar().overflow_y_scrollbar()`; `object_fit("contain")` is applied only when the element supports it.
- **Not yet:** no cached static thumbnail exists for diagrams or videos (they always render as cards); `Copy image` is not offered; GIF and SVG can be previewed but not uploaded (server rule).
- **Keys:** a `<mod>.<command>` reaches only shown copies and the layout keeps one `steer` copy hidden in a stack, so `layout:steer` binds the globals to `steer-tabs.*`. `mod:steer` in `keys.json` intentionally binds **only** non-printable / modifier chords (`shift-enter`, `escape`) — never bare printable keys (`a–z`, `0–9`, `space`, `tab`) — because Herdr dispatches `keys.json` before GPUI's focused `Input`/`Textarea` sees the keypress. Single-key triage runs strictly inside `on_key_down` gated by `!isTextEntryOpen()`, so typing inside Reply / Follow-up / Fix / Quick Dump / Setup never drops characters. Dialogs still hold the modal lease while open.
- **Limits:** `≤32` gallery entries per card, `64` files / `64 MiB` cache per origin, `8 MiB` per image, `4 × 5 MB` attachments in a `10 MB` request.

## Done when

- `herdr-app check` exits `0` for `mods/steer` and `mods/steer-tabs`, without network or `exec`.
- `python3 deck_pwa.py --demo` + `Connect to local --demo` shows all four card types; opening `Checkout latency: ship edge cache tonight?` downloads its chart into `~/.config/herdr-app/data/steer/media/<origin-hash>/` as a `0600` file in a `0700` folder, and the thumb appears in Detail with a `1 / 1` badge.
- `Space` on that card opens the Lightbox; `+` four times reaches `4×` and the scrollbars pan; `0` resets; double-click toggles `2×`; `Esc` closes and `j` / `k` work again at once.
- On Live, clicking the Swap row opens Quick Dump titled `Ask` with `↳ Swap … · <host>` and `Audit & propose fix`; clicking that chip posts `/api/dump` with `context_ref: { kind: "tile", id: "swap" }` and shows `Undo`. Unfolding `2 messages couldn't be delivered` and clicking `Dismiss` hides the row; `Undo` brings it back.
- Quick Dump with the `Product` pill, `Attach` → a `.png` and a dropped `.md` shows two chips; `Send thought` posts `/api/dump` with `attachments: [{ name, mime, data_b64 }]`, clears the chips, and `Undo` brings them back. Stopping the server first and sending keeps text and chips.
- `Reply` → `Attach` → `Send reply` posts a `steer` decision with the same attachment shape.
- `Sign out` in Setup (remote server) removes the keyring entry / token file and empties that server's media folder; switching servers empties the previous server's folder.
- In the `steer` layout, `ctrl-shift-s` toggles Terminals ⇄ Mission Control; the queue header defaults to `Pin · <terminal>` (`steer:peek-mode = "pinned"`, `steer:pinned-terminal`) so browsing cards with `j` / `k` keeps your pinned terminal steady (explicit `<agent> ↗` chips / Live team rows still peek on demand and light up a 1-click `↩ <label>` snap-back + `Set pin`; clicking `Pin` toggles opt-in `Follow`), and `herdr-app shot` frames look right in a dark and a light theme.
