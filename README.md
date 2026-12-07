# Steer (v0.3.0)

Steer is a mobile PWA and native **Herdr Desktop** decision deck for anyone running AI agents across software, self-hosted servers, or business ops. When an agent hits a judgment call, it sends one short card to your phone or desktop Mission Control so you can tap an option, dictate a note, attach a screenshot, or snooze it in five seconds and move on.

**Steer requires Herdr (`hc`).** Your replies reach agents through `hc`, so each workspace's orchestrator runs as a named `hc` terminal. `steer doctor` fails preflight without it.

## Herdr Desktop Mission Control

![Herdr Desktop Mission Control](herdr/steer/preview.png)

Install the standalone right-docked mod or the full `steer` personal layout (Mission Control 2-pane queue + live focused agent terminal peek, top bar mode toggle + Quick Dump, collapsed `44px` & expanded sidebar badges, System/Activity views, authenticated `/media/` cache, native Lightbox, and attachment picker) directly from [`herdr/steer/RECIPE.md`](herdr/steer/RECIPE.md).

## Mobile PWA Screenshots

| Decision Deck | Rich Context & Quotes | App Icon Picker | Balance Deck |
| :---: | :---: | :---: | :---: |
| ![Decision Deck](docs/screenshots/demo-deck.png) | ![Rich Context & Quotes](docs/screenshots/demo-detail-quotes.png) | ![App Icon Picker](docs/screenshots/demo-appearance-icons.png) | ![Balance Deck](docs/screenshots/demo-balance-deck.png) |

## Try It in 10 Seconds

```bash
python3 deck_pwa.py --demo
# Open http://127.0.0.1:8787 in your browser or mobile preview
```

Demo mode binds strictly to loopback (`127.0.0.1`) and runs against a temporary SQLite database. It seeds five sample cards (an A/B/C decision with a 390px chart, a device-neutral Action card with numbered steps and a 1-tap Copy block, a living Alert card with a root-cause breakdown, a threaded card with `>` draft-reply callouts, and an FYI notice), loads the starter Balance Deck with quiet team pulse & idle recency, and simulates instant agent acknowledgements.

## Why Devon Built Steer

I'm Devon. Running multiple autonomous agents from terminal windows kept pulling me back to a desk even when an agent only needed a quick yes/no or A/B/C call. Steer puts those calls into a small mobile queue backed by Python's standard library and SQLite WAL (plus the `cryptography` package for phone push).

### A PWA instead of a native app

Steer installs to an iPhone Home Screen in two taps with no App Store review cycle. It stays fast, works offline on flights through an IndexedDB mirror and a durable FIFO outbox with server-side `X-Idempotency-Key` deduplication, and keeps every decision in a plain SQLite file you own on your own hardware.

### Button clicks invoke agent skills

Buttons on a card do more than log text. Actions like `Show visual`, `Fix & resend`, and `Ask agent to close in Sentry` send structured triggers that invoke local skills (`steer-visual`, `steer-card`, and your own workflow skills) directly on the agent that sent the card.

### Output you actually want to read

Work should feel good to look at. Steer turns agent output into something you actually enjoy reading and reviewing so you can make sharper calls, whether you are building software or running another kind of business. Looking at a sharp visual beats digging through terminal logs. Today a button tap tells an agent to render a mobile diagram or chart; as you add skills, those same buttons can turn a thread into a short spoken audio brief, a morning paper digest, or a clean PDF you can print.

### Fork it and add your own buttons

The entire app is plain HTML, CSS, JavaScript, and Python stdlib with no build step and no external CDNs. Forking Steer to add custom buttons that dispatch into your own agent skills takes a few lines in one file and is how the project is meant to be used.

### Balance Deck

Tech sucks me in, so when the queue hits zero Steer shows one short card to remind me to switch back to family and real life. Thumbs-up and thumbs-down votes save to SQLite (`balance_votes`) and feed the weekly `balance-deck-curate` skill, which lets your agents propose fresh cards based on what you actually liked and hid.

## Included CLI, Skills, and Appearance

The repo ships the `steer` CLI (`steer init`, `steer doctor`, `steer ask`, `steer action`, `steer notice`, `steer alert`, `steer fold`, `steer ack`, `steer breakdown`, `steer actions --remote`, `steer open --remote`, `steer show --remote`, `steer done --remote`, and `steer visual check|render`), shared design tokens/icons/view-model (`docs/DESIGN.md`, `shared/`), the Herdr Desktop layout & mods (`herdr/steer/`), and four agent skills under `skills/`:

- `skills/steer-setup/SKILL.md` for installing, extending and verifying Steer phase by phase, from first clone to phone push, Herdr Desktop and living alerts.

- `skills/steer-card/SKILL.md` for formatting Decision, Action (`My Actions` shelf + numbered Detail steps), FYI, and Alert cards with `##` headings, `>` draft-reply quotes, and 1-tap Copy blocks that pass pre-flight checks.
- `skills/steer-visual/SKILL.md` for linting and rendering 390px @3x mobile charts and diagrams offline.
- `skills/balance-deck-curate/SKILL.md` for refreshing `balance-deck.json` weekly from your vote history.

Under System -> Appearance you can switch between five themes (Classic, Forest Sanctuary, Kyoto Twilight, Studio Paper, and Sunlit Ceramic) and five curated app icons (Obsidian by default, plus Twilight, Forest, Ceramic, and Paper).

## Setup for Your Own Workspaces

Hand your coding agent `skills/steer-setup/SKILL.md`: it runs these steps phase by phase, gates each one on `steer doctor`, and tells you exactly which taps are yours. By hand:

```bash
python3 -m pip install --user cryptography   # phone push (the server runs without it, push stays off)
./steer init --workspace ops:Ops:ops-orchestrator --workspace shop:Shop:shop-orchestrator --service
systemctl --user daemon-reload && systemctl --user enable --now steer.service steer-sync.timer   # macOS: steer init prints launchctl lines
steer doctor --phase core && steer doctor --phase service
tailscale serve --bg 8787                     # or Caddy / nginx TLS to 127.0.0.1:8787
steer doctor --phase expose
```

- `steer init` is idempotent and single-user: it creates `~/.local/state/desk` (0700), a config (0600) with your workspaces, an auth token created once at 0600 and never printed, a `~/.local/bin/steer` link, and with `--service` a loopback-only server unit plus a 30-second sync timer (push notifications and reply delivery). It never enables services or needs root.
- Each `--workspace id:Label:orchestrator` names the `hc` terminal that receives your replies for that workspace; start that orchestrator with exactly that name.
- `steer doctor --phase preflight|core|service|expose|phone|herdr|remote|alerts|all [--json]` prints pass / warn / fail / human with a one-line fix for each check, and never prints secret values.
- Pair the phone from `skills/steer-setup/references/phone.md`; `steer init --copy-token` puts the token on your clipboard without echoing it.
- `steer alert --key source:id --severity watch|urgent|resolved ... --send` keeps one living Alert card per problem for any monitor (disk, backups, billing, store, ads, cron); see `skills/steer-setup/references/alerts.md`.

You can also point `STEER_CONFIG=/path/to/steer.config.json` at any `0600` JSON config file, using `steer.config.example.json` as a template.

## Security Model

- The server binds loopback only (`127.0.0.1` / `::1`) and refuses wildcard binds; TLS ends at Tailscale Serve, Caddy, or nginx, and Tailscale Funnel stays off. `steer doctor` fails if any of this drifts.
- The auth token is created once with `O_CREAT | O_EXCL | O_NOFOLLOW` at `0600` in a `0700` dir outside any git worktree, and reaches the server only through `--token-file`; doctor fails on `--token` or `DESK_DECK_TOKEN` in a running server's argv/environment or a service file.
- No root, and Steer stores no third-party credentials: monitors keep their own tokens (SOPS + age by default).
- Self-hosted CSP on `/` with no external CDNs or `unsafe-eval`, `default-src 'none'` on static assets and icons, and `sandbox; default-src 'none'` on served SVG and HTML media.
- Fail-closed private file reads for configs and Balance Decks using `O_DIRECTORY | O_NOFOLLOW`, ownership checks against the current UID, rejection of group/world-writable modes, and byte caps.
- Offline visual rendering in `steer visual render` runs headless Chrome with its sandbox enabled under `PR_SET_NO_NEW_PRIVS`, `seccomp-BPF` (blocking `AF_INET`, `AF_INET6`, `AF_PACKET`, compat syscalls, and `io_uring`), and Linux Landlock network isolation.
- Inbound cards, notes, links, and Balance Deck edits are screened for API keys, bearer tokens, and capability URLs before being stored.

## Running Tests

```bash
python3 -W error::SyntaxWarning -m unittest discover -s tests
node --test herdr/steer/tests/*.mjs
```

## License

MIT, built by Devon.
