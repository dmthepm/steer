# Steer (v0.4.0)

Steer is a mobile PWA and native **Herdr Desktop** decision deck for people running AI agents across software, self-hosted servers, or business ops. When an agent hits a judgment call, it sends one short card to your phone or desktop Mission Control: tap an option, dictate a note, attach a screenshot, or snooze it in five seconds.

**Steer requires Herdr (`hc`).** Replies route back to each workspace's named `hc` orchestrator terminal. `steer doctor` fails preflight without `hc`.

## Mobile PWA (`v0.4.0`)

| 3-Layer Decision Deck | Fleet & Machine Tiles | Settings & Themes | Balance Deck |
| :---: | :---: | :---: | :---: |
| ![Decision Deck](docs/screenshots/demo-deck.png) | ![Machine & Routines](docs/screenshots/demo-system-machine.png) | ![Settings & Themes](docs/screenshots/demo-appearance-icons.png) | ![Balance Deck](docs/screenshots/demo-balance-deck.png) |

Also included: [Rich Context & Draft-Reply Quotes](docs/screenshots/demo-detail-quotes.png), a unified **Activity** sheet (`Working | Later | History`), a **Live | Playbooks** System sheet (vitals band, one Teams list, scoped alerts with Capacity pacing; Steer presets, scheduled routines and on-demand Catch Up playbooks with an Inspector), a zero-jump cold-start skeleton, and a **6-second Undo** bar on decisions, dumps, and agent nudges.

## Herdr Desktop Mission Control

![Herdr Desktop Mission Control](herdr/steer/preview.png)

Install the standalone right-docked mod or the full `steer` layout (`Deck | Actions | Activity | Live | Playbooks` + gear, live focused-agent terminal peek, collapsed `44px` and expanded sidebar badges, Quick Dump, authenticated `/media/` cache, native Lightbox, attachment picker, and deferred Nudge Undo) from [`herdr/steer/RECIPE.md`](herdr/steer/RECIPE.md).

## Try It in 10 Seconds

```bash
python3 deck_pwa.py --demo
# Open http://127.0.0.1:8787
```

Demo mode binds strictly to loopback (`127.0.0.1`) on a temporary SQLite database. It seeds five sample cards (an A/B/C decision with a 390px chart, a device-neutral Action card with numbered steps and 1-tap Copy blocks, a living Alert with a root-cause breakdown, a threaded card with `>` draft-reply quotes, and an FYI notice), sample Capacity/Host/Routines tiles, the starter Balance Deck, and simulated agent acks.

## Why Devon Built Steer

I'm Devon. Running autonomous agents in terminals kept pulling me back to a desk for five-second yes/no calls. Steer puts those calls into a small mobile queue backed by Python's standard library and SQLite WAL (plus optional `cryptography` for Web Push).

- **PWA over native app:** Two-tap iPhone Home Screen install with no App Store review. Works offline on flights via an IndexedDB mirror and durable FIFO outbox with server-side `X-Idempotency-Key` deduplication. Every decision stays in a plain SQLite file on your hardware.
- **Zero-build design system:** Plain HTML, CSS (`tokens.css` → `components.css` → variable-only `themes.css`), JavaScript, and Python stdlib with no npm, no build step, and no external CDNs, guarded by automated UI contract tests. Forking Steer to add custom buttons takes a few lines in one file.
- **Buttons trigger agent skills:** `Show visual`, `Fix & resend`, `Ask agent to close in Sentry`, and `Steer routine` send structured triggers directly to the owning agent's local skills (`steer-visual`, `steer-card`, or your own).
- **Readable output:** Agents render 390px @3x diagrams and charts on demand, and custom buttons can trigger audio briefs, morning digests, or printable PDFs.
- **Balance Deck:** At Queue Zero, Steer shows one calm card reminding you to step away from screens. Votes save to SQLite (`balance_votes`) for the weekly `balance-deck-curate` skill.

## CLI, Skills, and Appearance

The repo ships the `steer` CLI (`init`, `doctor`, `ask`, `action`, `notice`, `alert`, `fold`, `ack`, `breakdown`, `actions --remote`, `open --remote`, `show --remote`, `done --remote`, `visual check|render`), shared view-model/design tokens (`docs/DESIGN.md`, `shared/`), Herdr Desktop mods (`herdr/steer/`), and four skills under `skills/`:

- `skills/steer-setup/SKILL.md` — phased install and verification from first clone to phone push, Herdr Desktop, and living alerts.
- `skills/steer-card/SKILL.md` — formatting Decision, Action, FYI, and Alert cards (`##` headings, `>` quotes, 1-tap Copy blocks, agent-named Thought Dump titles via `steer ack --title`).
- `skills/steer-visual/SKILL.md` — offline 390px @3x mobile chart and diagram linting and rendering.
- `skills/balance-deck-curate/SKILL.md` — weekly Balance Deck curation from SQLite votes.

Tap **⚙ Settings** to switch between **3 themes** (Dither, Kyoto, Paper) and **5 app icons** (Obsidian, Twilight, Forest, Ceramic, Paper).

## Setup for Your Own Workspaces

Hand your coding agent `skills/steer-setup/SKILL.md` to walk through setup gated on `steer doctor`, or run it directly:

```bash
python3 -m pip install --user cryptography   # optional: enables phone push
./steer init --workspace ops:Ops:ops-orchestrator --workspace shop:Shop:shop-orchestrator --service
systemctl --user daemon-reload && systemctl --user enable --now steer.service steer-sync.timer   # macOS: steer init prints launchctl lines
steer doctor --phase core && steer doctor --phase service
tailscale serve --bg 8787                     # or Caddy / nginx TLS to 127.0.0.1:8787
steer doctor --phase expose
```

- `steer init` is idempotent, rootless, and single-user: it creates `~/.local/state/desk` (`0700`), a `0600` config, a one-time `0600` auth token (never printed), `~/.local/bin/steer`, and with `--service` a loopback-only server unit plus a 30-second sync timer (push + reply delivery). It never enables services for you.
- Each `--workspace id:Label:orchestrator` names the `hc` terminal that receives replies for that workspace.
- `steer doctor --phase preflight|core|service|expose|phone|herdr|remote|alerts|all [--json]` reports `pass`/`warn`/`fail`/`human` with a one-line fix and never prints secrets.
- Pair your phone via `skills/steer-setup/references/phone.md` (`steer init --copy-token` copies the token without echoing it).
- `steer alert --key source:id --severity watch|urgent|resolved ... --send` keeps one living Alert card per issue for any monitor (disk, backups, billing, store, ads, cron); see `skills/steer-setup/references/alerts.md`.
- Point `STEER_CONFIG=/path/to/steer.config.json` at any `0600` config based on `steer.config.example.json`.
- Optional outage watchdog: a tiny Cloudflare Worker you own pushes **Home offline** / **Steer not answering** to your phone when home goes dark, fed by a signed 60-second heartbeat (`watchdog_heartbeat.py`). No card content leaves home; see `edge/watchdog/README.md`.

## Security Model

- **Loopback default:** `steer init` configures loopback binding (`127.0.0.1`) and `--demo` enforces loopback strictly; normal mode refuses wildcard addresses (`0.0.0.0`, `::`, empty) while allowing an explicit bind host (such as a Tailscale IP). Recommended deployment keeps loopback behind Tailscale Serve, Caddy, or nginx TLS with Tailscale Funnel off; `steer doctor` fails on drift.
- **Token custody:** `steer init` creates the auth token once with `O_CREAT | O_EXCL | O_NOFOLLOW` (`0600`) in a `0700` directory outside any git worktree and wires generated services to `--token-file`. Legacy `--token` and `DESK_DECK_TOKEN` remain supported by the server for manual runs, while `steer doctor` fails if either appears in running argv, env, or unit files.
- **Zero third-party credentials:** Rootless; monitors hold their own tokens (SOPS + age by default).
- **Strict CSP:** Self-hosted CSP on `/` (no external CDNs, no `unsafe-eval`), `default-src 'none'` on static assets and icons, and `sandbox; default-src 'none'` on served SVG/HTML media.
- **Fail-closed file reads:** Configs and Balance Decks open with `O_DIRECTORY | O_NOFOLLOW`, UID ownership checks, group/world-writable rejection, and byte caps.
- **Sandboxed visual rendering:** `steer visual render` runs headless Chrome with sandbox enabled under `PR_SET_NO_NEW_PRIVS`, `seccomp-BPF` (blocking `AF_INET`, `AF_INET6`, `AF_PACKET`, compat syscalls, and `io_uring`), and Linux Landlock network isolation.
- **Secret screening:** Inbound cards, notes, links, and Balance Deck edits reject API keys, bearer tokens, and capability URLs before storage.

## Running Tests

```bash
python3 -W error::SyntaxWarning -m unittest discover -s tests
node --test herdr/steer/tests/*.mjs
node --test edge/watchdog/test_watchdog.mjs
```

## License

MIT, built by Devon.
