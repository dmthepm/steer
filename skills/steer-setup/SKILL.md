---
name: steer-setup
description: "Set up, extend, or verify a self-hosted Steer install: first-time setup, phone pairing and push, Herdr Desktop, remote laptop, alerts. Use when installing Steer, adding a device or workspace, or when steer doctor is red."
---

# Steer setup

Steer puts an agent's judgment calls on the operator's phone as short cards. This skill walks a fresh Linux or macOS box from clone to a phone that buzzes, then to living alerts. Agents do the deterministic work with `steer init` and `steer doctor`; the human does only the taps no agent can do.

**Steer requires Herdr (`hc`).** Replies reach agents only through `hc`, so every workspace orchestrator runs as a named `hc` terminal. Without `hc` the phone works but agents never hear back, and preflight fails.

## Day-one guided mission

Complete this journey with the operator, checking each result before moving on:

1. Install Steer on the chosen host using the interview and doctor gates below.
2. Pair the phone, then **Add to Home Screen**. The Home Screen PWA is the primary mobile loop: open it, enable notifications there, answer a test card, and verify the reply reaches the agent through `hc`. A browser tab alone does not finish phone setup.
3. Install the Herdr Desktop Steer skin from the **same release tag as the server**, using `steer init --herdr-mods` in that checkout. On a second machine, check out the server's tag first. Follow [references/herdr.md](references/herdr.md) and verify the herdr gate.
4. Give a two-minute tour in the Home Screen app: open Live, inspect Host vitals, open Settings, and point out notifications and appearance. Ask whether they have other machines; configure remote access only for machines they choose. Have the operator return to the deck and answer a card.
5. Hand off to [steer-workspaces](../steer-workspaces/SKILL.md) with the chosen topology and live terminal names. Shape persistent orchestrators, project PMs and disposable lanes; finish with a green delivery check.

## Updating to a new Steer release

1. After the operator chooses A on a release card, confirm `origin` matches the card's approved `Repository`, check for local changes, fetch tags from `origin`, verify `git rev-parse "refs/tags/<tag>^{commit}"` equals the exact approved 40-char `Commit` (abort on any mismatch), and check out that verified tag/commit; stop if local changes would be lost.
2. Restart the installed user service using its existing Linux systemd or macOS launchctl command; confirm the server responds and `steer version` reports that tag.
3. Run `steer doctor --all`; fix failures and explain warnings before declaring the server ready.
4. From that same verified commit/tag run `steer init --herdr-mods`, refresh any remote Desktop checkout (re-verifying the same 40-char commit) and shared CLI/skills release, reload Herdr Desktop, then run `steer doctor --phase herdr` and verify a reply through `hc`.
5. On the next server start after an upgrade, a quiet turn-on-and-verify card appears. A asks System to run doctor, sync installed Desktop mods, review new opt-in features and Playbooks with the operator, and verify the chosen features live. B closes it quietly. Fresh installs stay silent.

For Host pressure profiles, Playbooks guard toggles, and which guards wake System, follow [references/guards.md](references/guards.md).

For automatic subscription usage bars, Claude statusline capture, and enabled Playbooks, follow [references/native-collectors.md](references/native-collectors.md) after core setup.

For stuck agents, recommend alerts plus one idle recovery agent. It is opt-in: once the operator chooses it, run `steer recovery set NAME` after `steer init` and turn on the Blocked agents Playbook ([the blocked-agent guard](references/day-2.md#blocked-agents-and-quota)). Alerts only (`steer recovery clear` empties an existing list) and off (preset left off) are the alternatives. For backup-age and timer-overdue Watches, consistent SQLite backups, local patch collection, blocked-agent alerts, and recovery/resource boundaries, use [references/day-2.md](references/day-2.md). For an opt-in Reading Mix fetch timer or LaunchAgent, use [references/reading-fetch.md](references/reading-fetch.md).

For custom schedules, argv preflights, validation and run receipts, use [references/playbooks.md](references/playbooks.md).

Daily release approval cards are on by default (System → Playbooks → Release updates); a stored off stays off. The host-scheduler alternative is in [references/operator-cli.md](references/operator-cli.md#daily-release-cards).

## Start with a 5-question topology interview

Before running `steer init`, ask these five questions in **one short message**:

1. **Machines:** One laptop/desktop, or an always-on server/mini-PC plus a laptop? *(Recommend the always-on box so pushes and phone replies work while the laptop sleeps; if laptop-only, note sleep limits honestly. Agents that receive phone replies need Linux today; on macOS the deck works but replies are not delivered.)*
2. **Exposure:** Already on Tailscale, or prefer Caddy/nginx on a private LAN/VPN?
3. **Workspaces:** Which 1–3 workspaces or projects will send cards first, and what are their exact `hc` orchestrator terminal names?
4. **Off-host outage alerts:** Start local-only (all keys and push subscriptions stay on your home box), or opt into the Cloudflare Worker watchdog so your phone still buzzes if home loses power or internet? *(Disclose upfront: Watchdog keeps card content at home, but stores the VAPID private key, heartbeat secret, admin token, and push subscription data in your own Cloudflare Worker secrets/D1 so outage pushes can fire while home is offline.)*

5. **Stuck agents:** A) alerts plus one idle recovery agent *(recommended)*, B) alerts only, or C) off? For A, which idle `hc` terminal, ideally on a different AI provider? With one provider, a rescuer can still clear local dialogs or restart a pane when safe; a provider outage can affect both agents, and quota alerts go directly to you.

From the answers, pick the single matching path in [references/topology.md](references/topology.md) and **skip irrelevant phases** (skip Phase 6 `remote` on 1-box setups; include the off-host watchdog handoff in [edge/watchdog/README.md](../../edge/watchdog/README.md) only if requested).

## Mental model (say this to the human in five lines)

- **Decision** (`steer ask`): a choice only they can make, with A/B/C buttons.
- **Action** (`steer action`): a step only human hands can do, with Done / Save for later.
- **FYI** (`steer notice`): news that needs no reply, with Got it.
- **Alert** (`steer alert`): one living card per problem that updates and resolves in place.
- Replies travel phone → Steer → `hc` → the agent that asked.

## The gate loop

Every phase ends on `steer doctor --phase <phase>`. Treat the gate as **red** until the result line says `PASS`.

1. Run the phase's agent steps.
2. Run the gate. Exit `0` = pass, `1` = fail, `2` = waiting on the human.
3. On `FAIL`, apply that check's `fix:` line and rerun. On `HUMAN`, run the handoff below.
4. Move on only when the gate is green. `WARN` lines may stay; tell the human what each one means.

`steer --skill` prints the full manual and `steer <verb> --help` lists one verb's flags: they are the source of truth, not this page. Use `--json` when you need to parse.

## Phases (agent checklist — run only what matches the interview)

| # | Phase | Agent does | Human does | Gate |
|---|---|---|---|---|
| 0 | preflight | detect OS and tools; confirm answers from the 5-question interview | answers in chat | `steer doctor --phase preflight` |
| 1 | core | `python3 -m pip install --user cryptography`; `steer init --workspace id:Label:orchestrator ... --service`, then `steer recovery set NAME` if the operator chose a recovery agent | — | `steer doctor --phase core` |
| 2 | service | run the enable lines `steer init` printed (and optional Linux load isolation from [references/topology.md](references/topology.md)) | `loginctl enable-linger` only if it asks for a password | `steer doctor --phase service` |
| 3 | expose | `tailscale serve --bg 8787`, or a proxy from [references/expose.md](references/expose.md) | Tailscale login, tailnet HTTPS | `steer doctor --phase expose` |
| 4 | phone | hand off the pairing steps in [references/phone.md](references/phone.md) | pair, Add to Home Screen, Enable notifications | `steer doctor --phase phone`, then one test `steer notice` the human confirms |
| 5 | herdr | install Herdr's `herdr-core` agent skill and the mod or layout, see [references/herdr.md](references/herdr.md) | approve key merges, look at the screenshot | `steer doctor --phase herdr` |
| 6 | remote (2-box only) | clone on the laptop, run its gate | paste the token once in Herdr Setup | `steer doctor --phase remote` |
| 7 | alerts | pick monitors with the human, schedule `steer alert`, see [references/alerts.md](references/alerts.md); add [edge/watchdog/README.md](../../edge/watchdog/README.md) if chosen in Q4 | only for adapters that need an account token | `steer doctor --phase alerts` |
| 8 | tour | send one Decision, Action, FYI and Alert about the setup itself, see [references/playbook.md](references/playbook.md) | answers each on the phone | every reply reaches you through `hc` |
| 9 | verify | `steer doctor --all` | — | verdict `PASS` |

Install `steer-card` and `steer-visual` for sending agents, `steer-setup` for setup, and `steer-workspaces` for the System agent. Use `~/.claude/skills` for Claude Code or `~/.agents/skills` for Codex and compatible agents. Use the same server in a laptop browser and phone Home Screen PWA. Finish with `steer doctor --phase all` and `steer doctor --test-push`.

Workspace limit: 1–20 entries, each with a unique A–Z letter. Init assigns unused letters and later `--workspace` flags add entries without replacing settings. Duplicate ids, duplicate configured letters and invalid specs fail. Workspace names: `id` is short lowercase (`ops`, `shop`, `studio`); the orchestrator name must equal the live `hc` terminal name exactly, or replies wait in the queue.

## Handoff protocol

Some steps belong to the human. For each one:

1. Stop working.
2. Give at most five numbered steps with the exact URL or button names.
3. Say what the gate will check.
4. Wait for "done".
5. Run the gate.
6. If it is still red, show the `fix:` line and repeat.

Before phase 4 the handoff is chat text. **From phase 4 on, once the gate shows push delivered, send every remaining handoff as a `steer action` card** (`--step` per step, `--hint`, `--unblocks`), and wait for Done to arrive through `hc`. The setup then runs on Steer itself.

## Security invariants

Doctor enforces these; keep them true while you work.

1. The server binds `127.0.0.1` or `::1` only. TLS ends at Tailscale Serve, Caddy or nginx. Tailscale Funnel stays off.
2. The token lives at 0600 in a 0700 dir outside any git worktree, created once by `steer init`.
3. The token reaches the server only through `--token-file`. Keep it out of argv, environment, chat, cards, logs and git. You never read or print it; the human runs `! steer init --copy-token` to put it on the clipboard.
4. Steer runs as user services with no root, and stores no third-party credentials. Monitor credentials live with the monitoring agent (SOPS + age by default).
5. Doctor output is safe to paste: modes, owners, byte lengths and HTTP codes only.

## Done when
- `steer doctor --all` ends in `PASS`, with every `WARN` explained to the human.
- The human has answered one card of each kind from the phone and you received each reply through `hc`.
- At least one real monitor runs `steer alert` on a schedule, or the human chose to skip alerts.

Card syntax and writing rules live in the `steer-card` skill; charts and diagrams in `steer-visual`.
Operator-only CLI (`steer done`, remote `--remote` / `--url` / `--token-file` lookups, the shared-release check, and the read-only `steer doctor --phase agents` report of what version each agent has) lives in [references/operator-cli.md](references/operator-cli.md).
