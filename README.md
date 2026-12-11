# Steer

Steer is a self-hosted mobile PWA, with an optional Herdr Desktop Mission Control, for steering AI agents from your phone in five-second taps.

Zero build step · Python stdlib + SQLite WAL · Offline PWA · MIT

| Decision Deck | Live Teams | Detail & Reply Dock | Clean Reader |
| :---: | :---: | :---: | :---: |
| ![Decision Deck: an A/B/C decision card with a recommended option](docs/screenshots/demo-deck-dither.png) | ![Live Teams: Fleet Quota bar and per-team Pipeline Rails](docs/screenshots/demo-live-teams.png) | ![Card Detail with draft-reply quotes and the reply dock open](docs/screenshots/demo-detail-dock.png) | ![Clean Reader open on a sample article](docs/screenshots/demo-reader.png) |

## Try It in 10 Seconds

```bash
python3 deck_pwa.py --demo
# Open http://127.0.0.1:8787
```

Demo mode binds to loopback (`127.0.0.1`) only and runs on a throwaway SQLite database. It opens with sample cards, Pipeline Rail teams, a Clean Reader article, and simulated agent acks, so you can tap through every flow without wiring up an agent.

## What It Does

When an agent reaches a judgment call, it sends one short card to your phone. You tap an option, dictate a note, attach a screenshot, ask for a second opinion, or snooze it.

- **Short cards and one reply dock.** Four card types: Decision (`A/B/C`), Action (numbered steps with 1-tap Copy), FYI, and living Alerts that update in place. `Steer…`, `Reply`, and `Follow-up` share one bottom composer. A 6-second `Undo` and `Refine…` catch mistaken taps.
- **Live Teams and the Pipeline Rail.** The `System` pill opens `Activity | Live | Playbooks`. Each team shows a quiet `DONE → NOW → NEXT` rail, and a stalled queue reads `0 now · 3 waiting` without adding another status card. Tap a team for its Live Focus Sheet. Coding-agent quota rolls up into one bar, and undelivered replies appear inline with 1-tap `Retry` / `Dismiss`.
- **Calm when caught up.** An empty deck shows whatever mix you pick in Settings: Balance cards that nudge you away from the screen, articles from your own RSS/Atom feeds rendered in the Clean Reader (tap to read, `↗` for the original), or private photos kept on your server.
- **Reviews that escalate.** Cards show a deterministic model mark (`claude`, `codex`, `gemini`, `agy`), the model and its reasoning-effort tag (such as `Opus 5.5 [High]`), and one of five mono intent icons. `2nd opinion` escalates to `Stress-test`. Buttons such as `Show visual`, `Fix & resend`, and `Steer routine` call the owning agent's local skills directly.
- **Three themes.** Dither (the default, shown above), Kyoto, and Paper, each in light or dark. The app icon is **Heading Sweep**.

## How It Works

**Steer requires Herdr (`hc`).** Headless `hc` keeps each agent alive, reports its real `working` / `blocked` / `done` state, and routes your phone replies back to the right terminal. You need it even for a single agent. The Herdr Desktop GUI is optional, and `steer doctor` only checks for `hc`.

The server is one Python process on your own machine. Cards, replies, and votes live in a single SQLite WAL file. The phone keeps an IndexedDB mirror and a durable outbox, so taps made offline send when you reconnect, deduplicated by `X-Idempotency-Key`.

### Start small, scale when you need to

- **Day 1:** one agent on one repo, Steer on your phone.
- **Week 2:** add a `2nd opinion` reviewer or a second workspace.
- **Month 2+:** add a pinned `>_` System space if you run an always-on box with scheduled Playbooks.

## Herdr Desktop Mission Control (Optional)

![Herdr Desktop Mission Control](herdr/steer/preview.png)

Herdr Desktop puts the same deck next to your live agent terminals.

- One Job Bar (`Terminals | Deck | Activity | Live | Playbooks`) with a focused-agent terminal beside the open card.
- Dither hairline parity with the PWA, plus five native theme JSONs (`dither-dark`, `dither-light`, `kyoto`, `paper-light`, `paper-dark`) synced to Steer's CSS tokens.
- `steer init --herdr-mods` installs the mods, themes, and layout idempotently and refuses to overwrite files it does not own.
- `steer init --herdr-skill` installs Herdr's pinned `herdr-core` skill into every skill directory `steer doctor` checks, after verifying its content hash.
- `steer doctor --phase herdr` checks the installed files against the repo by content hash.

Manual install steps are in [`herdr/steer/RECIPE.md`](herdr/steer/RECIPE.md).

## Setup

The easiest path is to hand your coding agent [`skills/steer-setup/SKILL.md`](skills/steer-setup/SKILL.md). It opens with four questions about your topology (one machine or an always-on server plus a laptop; Tailscale or Caddy/nginx; which workspaces send cards first; whether you want the off-host outage watchdog), then walks the matching `steer doctor` gates.

To set up one workspace by hand:

```bash
python3 -m pip install --user cryptography   # optional: enables phone push
./steer init --workspace app:App:app-orchestrator --service
systemctl --user daemon-reload && systemctl --user enable --now steer.service steer-sync.timer   # macOS: steer init prints launchctl lines
steer doctor --phase core && steer doctor --phase service
tailscale serve --bg 8787                     # or Caddy / nginx TLS to 127.0.0.1:8787
steer doctor --phase expose
```

- `steer init` is idempotent, rootless, and single-user. It creates `~/.local/state/desk` (`0700`), a `0600` config, a one-time `0600` auth token that it never prints, and `~/.local/bin/steer`. With `--service` it also writes a loopback-only server unit and a 30-second sync timer. It never enables services for you.
- Each `--workspace id:Label:orchestrator` names the `hc` terminal that receives replies for that workspace. Repeat the flag on later `steer init` runs to add projects while preserving existing settings. Config supports 1–20 workspaces, each with a unique single A–Z letter; init assigns unused letters. Duplicate ids, invalid specs and duplicate configured letters fail explicitly.
- `steer doctor --phase preflight|core|service|expose|phone|herdr|remote|alerts|all [--json]` reports `pass` / `warn` / `fail` / `human` with a one-line fix and never prints secrets.
- Pair your phone with [`skills/steer-setup/references/phone.md`](skills/steer-setup/references/phone.md). `steer init --copy-token` copies the token to the clipboard without echoing it.
- `steer alert --key source:id --severity watch|urgent|resolved ... --send` keeps one living Alert card per issue for any monitor. See [`skills/steer-setup/references/alerts.md`](skills/steer-setup/references/alerts.md).

Use Steer in a laptop browser and as a phone Home Screen PWA against the same server; both share the deck and replies. Finish setup with `steer doctor --phase all`, then `steer doctor --test-push` to confirm phone delivery. `steer version` prints the installed release or git short SHA.

**Optional outage watchdog.** A small Cloudflare Worker that you own can push `Home offline` or `Steer not answering` to your phone when your home server goes dark, fed by a signed 60-second heartbeat. Card content never leaves home. To send pushes while home is offline, the Worker does hold your VAPID private key, the heartbeat secret, an admin token, and your phone's push subscription data. Details and key rotation are in [`edge/watchdog/README.md`](edge/watchdog/README.md).

A Steer tap authorizes only the stated work. Spend, messages to other people, deletion, publication, releases, and pricing changes require a separate explicit human approval before execution.

New installs get release updates by default: the built-in **Release updates** Playbook (System → Playbooks) checks once a day after 09:00 UTC and sends one approval card per newer release. A current install, or a failed check, sends nothing. Turning it off is remembered and wins over the default. Check by hand with `steer update-check --json`; add `--send` to receive the same card. Checks never install updates. Without the Steer server running, use the [host-scheduler recipe](skills/steer-setup/references/operator-cli.md#daily-release-cards). Follow the [release update procedure](skills/steer-setup/SKILL.md#updating-to-a-new-steer-release) after approval, keeping the server and Herdr Desktop on the same tag. The phone Home Screen PWA is the primary mobile loop; workspace design continues in [steer-workspaces](skills/steer-workspaces/SKILL.md).

## CLI and Skills

The `steer` CLI has 18 verbs: `init`, `doctor`, `ask`, `action`, `notice`, `reply`, `alert`, `fold`, `ack`, `breakdown`, `actions`, `open`, `show`, `done`, `deliveries`, `version`, `update-check`, and `visual` (`theme`, `check`, `render`). Agents use it to send and update cards; operators use `init` and `doctor`. When an open card is blocked on an agent rather than on you, the agent says so on the card itself: `steer reply <CODE> 'text' --waiting-on <agent>` posts a threaded FYI titled "Waiting on <agent>, not you: ..." that leaves the parent open. It runs locally only, as the operator or through a workspace's gate; there is no remote write path.

The CLI carries its own manual, so skills never restate commands: `steer --skill` prints it, `steer schema --json` returns the command tree as data, and `steer changelog --since <version>` lists what changed. On the first run after an update the CLI says so in one line. `steer doctor --phase agents [--all] [--json]` is a read-only report of which agent CLI and Steer skill versions each account has against the reviewed pins; it exits 1 on drift and never installs anything.

Install `steer-card` and `steer-visual` for agents sending cards, `steer-setup` for the installing agent, and `steer-workspaces` for the System agent. Claude Code discovers skills under `~/.claude/skills`; Codex and other compatible agents use `~/.agents/skills`. Copy or symlink each skill directory there. The repo ships eight skills under `skills/`. `tests/test_skill_contract.py` parses every `steer` command they document against the live `steer_cli.build_parser()`.

| Skill | Kind | What it does |
| :--- | :--- | :--- |
| [`steer-setup`](skills/steer-setup/SKILL.md) | CLI | Interview-first install, phone pairing, Herdr Desktop, and alerts, gated on `steer doctor` |
| [`steer-workspaces`](skills/steer-workspaces/SKILL.md) | CLI | Shapes orchestrators, project PMs, disposable lanes and credential boundaries |
| [`steer-card`](skills/steer-card/SKILL.md) | CLI | Writes Decision, Action, FYI, and Alert cards with `>` quotes and Copy blocks |
| [`steer-visual`](skills/steer-visual/SKILL.md) | CLI | Lints and renders 390px @3x charts and diagrams offline |
| [`balance-deck-curate`](skills/balance-deck-curate/SKILL.md) | Routine | Refreshes Balance cards from your thumbs-up/down votes |
| [`curate-reading-mix`](skills/curate-reading-mix/SKILL.md) | Routine | Builds the caught-up reading stash from your feeds and votes |
| [`evenings-back`](skills/evenings-back/SKILL.md) | Routine | Weekly read-only audit of pushes that rang during quiet hours |
| [`stale-queue-sweep`](skills/stale-queue-sweep/SKILL.md) | Routine | Bundles cards untouched for 7+ days into one cleanup approval |

Design tokens and the shared view model live in [`docs/DESIGN.md`](docs/DESIGN.md) and `shared/`.

## Why Devon Built Steer

I run coding agents in terminals all day, and they kept calling me back to my desk for yes/no questions that took five seconds to answer. Steer moves those questions to my phone.

I built it as a PWA so it installs from the iPhone Home Screen in two taps, with no App Store review, and keeps working on a flight. I kept it to plain HTML, CSS, JavaScript, and the Python standard library (plus optional `cryptography` for Web Push) so a fork can add a custom button by editing one file. Every decision stays in a SQLite file on hardware you own.

## Security Model

- **Loopback by default.** `steer init` binds to `127.0.0.1` and `--demo` refuses anything else. Normal mode rejects wildcard binds (`0.0.0.0`, `::`, empty). The recommended deployment puts loopback behind Tailscale Serve, Caddy, or nginx TLS, and `steer doctor` fails on drift.
- **Token custody.** The auth token is created once with `O_CREAT | O_EXCL | O_NOFOLLOW` as `0600` in a `0700` directory outside any git worktree. Generated services read it through `--token-file`, and `steer doctor` fails if a token shows up in running argv, env, or unit files.
- **Strict CSP.** No external CDNs and no `unsafe-eval` on `/`; `default-src 'none'` on static assets; `sandbox; default-src 'none'` on served SVG and HTML media.
- **Fail-closed file reads.** Configs and decks open with `O_DIRECTORY | O_NOFOLLOW`, UID ownership checks, group/world-writable rejection, and byte caps.
- **SSRF-safe feeds.** The RSS/Atom fetcher validates every resolved IP and redirect target, then pins the connection to the address it checked.
- **Sandboxed rendering.** `steer visual render` runs headless Chrome under `PR_SET_NO_NEW_PRIVS`, a `seccomp-BPF` filter that blocks network sockets and `io_uring`, and Landlock network isolation.
- **Secret screening.** Cards, notes, links, and Balance edits that contain API keys, bearer tokens, or capability URLs are rejected before storage.
- **Delivery fencing.** Each reply delivery holds a claim token. A send that times out before confirmation is held until you check it, and Steer does not retry it on its own.

## Running Tests

```bash
python3 -W error::SyntaxWarning -m unittest discover -s tests
node --test tests/*.mjs
node --test herdr/steer/tests/*.mjs
node --test edge/watchdog/test_watchdog.mjs
```

## License

MIT, built by Devon.

### Local delivery and phone diagnostics

Local agent app aliases share one allowlist. `runtime.local_apps` can restrict it to
canonical names (`claude`, `codex`, `antigravity`); `runtime.local_app_roots` adds
reviewed executable install directories. Shells remain refused. Doctor checks each
local workspace with the same UID, process and executable verifier as delivery.
Unverifiable targets consume delivery retries and become held; queued deliveries
older than ten minutes warn in System health.

Set a public push contact with `steer init --vapid-contact mailto:ops@example.com`.
Existing installs keep their keys and automatically sync the VAPID subject to
`mail_subject`. Apple APNs rejects the legacy localhost contact with HTTP 403
BadJwtToken. `steer doctor --phase phone` shows the latest failed push timestamp
and a bounded protocol reason. `steer doctor --phase phone --test-push` sends one
harmless notification to each active subscription and reports HTTP status and a
safe reason. Arbitrary provider response text is redacted.

### Auto routing

Without `DESK_ROUTER_CMD`, Auto routes text to the configured primary workspace.
An explicit router command receives a JSON object on stdin with `text` and an
`owners` map of workspace descriptions. Within 30 seconds it must write a JSON
array, or an object containing a `routes` array. Each route uses
`{"action":"route","owner":"ops","text":"..."}`; a `clarify` action requests
clarification instead. Failed custom commands retain that clarification behavior
and log their exit code; command output and message text stay out of logs.

### Native usage and Playbooks

Subscription usage bars use native, zero-token collection with `steer quota --write`;
enabled Playbooks run through `steer presets tick`. Follow the
[native collectors setup](skills/steer-setup/references/native-collectors.md) for
Claude statusline capture and a Linux user timer or macOS LaunchAgent. Playbooks
run read-only preflights before waking a verified local agent, and record their
last run in the existing deck database.
