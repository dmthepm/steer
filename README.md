# Steer (v0.3.0)

Steer is a mobile PWA and native **Herdr Desktop** decision deck for anyone running AI agents across software, self-hosted servers, or business ops. When an agent hits a judgment call, it sends one short card to your phone or desktop Mission Control so you can tap an option, dictate a note, attach a screenshot, or snooze it in five seconds and move on.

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
# Open http://127.0.0.1:8765 in your browser or mobile preview
```

Demo mode binds strictly to loopback (`127.0.0.1`) and runs against a temporary SQLite database. It seeds five sample cards (an A/B/C decision with a 390px chart, a device-neutral Action card with numbered steps and a 1-tap Copy block, a living Alert card with a root-cause breakdown, a threaded card with `>` draft-reply callouts, and an FYI notice), loads the starter Balance Deck with quiet team pulse & idle recency, and simulates instant agent acknowledgements.

## Why Devon Built Steer

I'm Devon. Running multiple autonomous agents from terminal windows kept pulling me back to a desk even when an agent only needed a quick yes/no or A/B/C call. Steer puts those calls into a small mobile queue backed by Python's standard library and SQLite WAL.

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

The repo ships the `steer` CLI (`steer ask`, `steer action`, `steer notice`, `steer fold`, `steer ack`, `steer breakdown`, `steer actions --remote`, `steer open --remote`, `steer show --remote`, `steer done --remote`, and `steer visual check|render`), shared design tokens/icons/view-model (`docs/DESIGN.md`, `shared/`), the Herdr Desktop layout & mods (`herdr/steer/`), and three agent skills under `skills/`:

- `skills/steer-card/SKILL.md` for formatting Decision, Action (`My Actions` shelf + numbered Detail steps), FYI, and Alert cards with `##` headings, `>` draft-reply quotes, and 1-tap Copy blocks that pass pre-flight checks.
- `skills/steer-visual/SKILL.md` for linting and rendering 390px @3x mobile charts and diagrams offline.
- `skills/balance-deck-curate/SKILL.md` for refreshing `balance-deck.json` weekly from your vote history.

Under System -> Appearance you can switch between five themes (Classic, Forest Sanctuary, Kyoto Twilight, Studio Paper, and Sunlit Ceramic) and five curated app icons (Obsidian by default, plus Twilight, Forest, Ceramic, and Paper).

## Setup for Your Own Workspaces

1. Copy the starter config and edit your workspaces:
   ```bash
   mkdir -p ~/.local/state/desk
   cp steer.config.example.json ~/.local/state/desk/steer.config.json
   chmod 600 ~/.local/state/desk/steer.config.json
   ```
   You can also point `STEER_CONFIG=/path/to/steer.config.json` at any `0600` JSON config file.

2. Generate a private auth token and run on loopback behind Tailscale Serve, Caddy, or nginx TLS:
   ```bash
   python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.local/state/desk/token
   chmod 600 ~/.local/state/desk/token
   python3 deck_pwa.py --host 127.0.0.1 --port 8765 --token-file ~/.local/state/desk/token
   ```

3. Point your agents at the three skill files in `skills/` and wire their replies through `steer`.

## Security Model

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
