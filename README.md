# Steer (v0.1)

Steer is a mobile decision deck for anyone running AI agents across software, self-hosted servers, or business ops. When an agent hits a judgment call, it sends one short card to your phone so you can tap an option, dictate a note, or snooze it in five seconds and move on.

## Screenshots

| Decision Deck | Rich Context & Quotes | App Icon Picker | Balance Deck |
| :---: | :---: | :---: | :---: |
| ![Decision Deck](docs/screenshots/demo-deck.png) | ![Rich Context & Quotes](docs/screenshots/demo-detail-quotes.png) | ![App Icon Picker](docs/screenshots/demo-appearance-icons.png) | ![Balance Deck](docs/screenshots/demo-balance-deck.png) |

## Try It in 10 Seconds

```bash
python3 deck_pwa.py --demo
# Open http://127.0.0.1:8765 in your browser or mobile preview
```

Demo mode binds strictly to loopback (`127.0.0.1`) and runs against a temporary SQLite database. It seeds four sample cards (an A/B/C decision with a 390px chart, a living Alert card with a root-cause breakdown, a threaded card with `>` draft-reply callouts, and an FYI notice), loads the starter Balance Deck, and simulates instant agent acknowledgements.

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

The repo ships the `steer` CLI (`steer ask`, `steer notice`, `steer fold`, `steer breakdown`, `steer open`, `steer show`, and `steer visual check|render`) alongside three agent skills under `skills/`:

- `skills/steer-card/SKILL.md` for formatting cards, `##` headings, bullets, and `>` draft-reply quotes that pass pre-flight checks.
- `skills/steer-visual/SKILL.md` for linting and rendering 390px @3x mobile charts and diagrams offline.
- `skills/balance-deck-curate/SKILL.md` for refreshing `balance-deck.json` weekly from your vote history.

Under System -> Appearance you can switch between five themes (Classic, Forest Sanctuary, Kyoto Twilight, Studio Paper, and Sunlit Ceramic) and five app icons (Obsidian by default, plus Twilight, Forest, Ceramic, and Paper), or upload a custom PNG, JPEG, or WebP icon.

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
- Fail-closed private file reads for configs, custom icons, and Balance Decks using `O_DIRECTORY | O_NOFOLLOW`, ownership checks against the current UID, rejection of group/world-writable modes, and byte caps.
- Raster-only icon uploads (`<= 2 MB` PNG, JPEG, or WebP) that reject SVG, HTML, XML, and polyglots, fail closed if Pillow is unavailable, and re-encode pixels from a fresh RGBA buffer so caller metadata (`iCCP`, `eXIf`, `tEXt`) is stripped.
- Offline visual rendering in `steer visual render` runs headless Chrome with its sandbox enabled under `PR_SET_NO_NEW_PRIVS`, `seccomp-BPF` (blocking `AF_INET`, `AF_INET6`, `AF_PACKET`, compat syscalls, and `io_uring`), and Linux Landlock network isolation.
- Inbound cards, notes, links, and Balance Deck edits are screened for API keys, bearer tokens, and capability URLs before being stored.

## Running Tests

```bash
python3 -W error::SyntaxWarning -m unittest -v tests/test_steer_public.py
```

## License

MIT, built by Devon.
