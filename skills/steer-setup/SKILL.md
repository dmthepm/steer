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

For stuck agents, recommend alerts plus one idle recovery agent (opt-in): after `steer init`, run `steer recovery set NAME` and turn on the Blocked agents Playbook ([the blocked-agent guard](references/day-2.md#blocked-agents-and-quota)). Alerts only (`steer recovery clear` empties the list) and off are the alternatives. For backup-age and timer-overdue Watches, consistent SQLite backups, local patch collection, blocked-agent alerts, and recovery/resource boundaries, use [references/day-2.md](references/day-2.md). For an opt-in Reading Mix fetch timer or LaunchAgent, use [references/reading-fetch.md](references/reading-fetch.md).

For custom schedules, argv preflights, validation and run receipts, use [references/playbooks.md](references/playbooks.md).

Daily release approval cards are on by default (System → Playbooks → Release updates); a stored off stays off. The host-scheduler alternative is in [references/operator-cli.md](references/operator-cli.md#daily-release-cards).

## Start with a 5-question setup interview

Before `steer init`, ask in **one short message**. On upgrades, read config and past choices first, ask only about gaps, keep explicit offs.

1. **Devices:** Where will Steer and the agents run, what sleeps, and which devices only view the deck? *(Recommend an always-on box so pushes and replies survive a sleeping laptop. Phone replies reach agents on Linux only today; on macOS the deck works without them.)*
2. **Process owners:** Do all agents run under your OS account, or must workspaces be isolated in separate accounts? Name the first workspaces, their exact `hc` orchestrator terminals, and the local System terminal for scheduled work.
3. **Private HTTPS:** Tailscale Serve, or Caddy/nginx on a private LAN/VPN, and which clients? Ask about Herdr Desktop only if they use it.
4. **Watch and maintain:** Just the deck, or also stuck agents, usage, host health, backups, existing incident monitors or reading? Ask about providers, jobs, timers only for picks.
5. **What may wake an agent or leave this host:** alerts only, a named idle rescuer *(ideally another AI provider)*, or off-host outage pushes from the Cloudflare Worker watchdog? *(Disclose before consent: Watchdog keeps card content at home but stores the VAPID private key, heartbeat secret, admin token and push subscription data in your own Worker secrets and D1.)*

Answer with one plan from [references/topology.md](references/topology.md): each item **already on / recommended / needs a prerequisite / skipped**, with reason and undo; only the operator approves changes. Separate accounts need its administrator recipe before init; never silently collapse them. Add [edge/watchdog/README.md](../../edge/watchdog/README.md) only if chosen in Q5.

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
| 0 | preflight | detect OS and tools; confirm the plan from the interview | answers in chat | `steer doctor --phase preflight` |
| 1 | core | `python3 -m pip install --user cryptography`; `steer init --workspace id:Label:orchestrator ... --service`, then `steer recovery set NAME` if a rescuer was chosen | — | `steer doctor --phase core` |
| 2 | service | run the enable lines `steer init` printed (and optional Linux load isolation from [references/topology.md](references/topology.md)) | `loginctl enable-linger` only if it asks for a password | `steer doctor --phase service` |
| 3 | expose | `tailscale serve --bg 8787`, or a proxy from [references/expose.md](references/expose.md) | Tailscale login, tailnet HTTPS | `steer doctor --phase expose` |
| 4 | phone | hand off the pairing steps in [references/phone.md](references/phone.md) | pair, Add to Home Screen, Enable notifications | `steer doctor --phase phone`, then one test `steer notice` the human confirms |
| 5 | herdr | install Herdr's `herdr-core` agent skill and the mod or layout, see [references/herdr.md](references/herdr.md) | approve key merges, look at the screenshot | `steer doctor --phase herdr` |
| 6 | remote (client only) | clone on the laptop, run its gate | paste the token once in Herdr Setup | `steer doctor --phase remote` |
| 7 | alerts | pick monitors with the human, schedule `steer alert`, see [references/alerts.md](references/alerts.md); watchdog only if chosen in Q5 | only for adapters that need an account token | `steer doctor --phase alerts` |
| 8 | tour | send one Decision, Action, FYI and Alert about the setup itself, see [references/playbook.md](references/playbook.md) | answers each on the phone | every reply reaches you through `hc` |
| 9 | verify | gate each applicable phase by name | — | Done when, below |

Install `steer-card` and `steer-visual` for sending agents, `steer-setup` for setup, and `steer-workspaces` for the System agent. Use `~/.claude/skills` for Claude Code or `~/.agents/skills` for Codex and compatible agents. Finish with `steer doctor --test-push`.

Workspace limit: 1–20 entries, each with a unique A–Z letter. Init assigns unused letters and later `--workspace` flags add entries without replacing settings. Invalid or duplicate ids, letters or specs fail. Workspace names: `id` is short lowercase (`ops`, `shop`, `studio`); the orchestrator name must equal the live `hc` terminal name exactly, or replies wait in the queue.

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
- Each applicable phase passes its gate by name: always `preflight`, `core`, `service`, `expose`, `phone`; `herdr` with Desktop; `remote` per client; `alerts` once a monitor runs. Explain each `WARN`.
- Token, binding and exposure checks always run; `alerts.secrets` must read `pass` in `steer doctor --phase alerts --json`, even with no monitors.
- The human has answered one card of each kind from the phone and you received each reply through `hc`.
- At least one real monitor runs `steer alert` on a schedule, or the human chose to skip alerts. `steer doctor --all` stays a broad audit, where skipped phases may read `HUMAN` or `FAIL`.

Card syntax and writing rules live in the `steer-card` skill; charts and diagrams in `steer-visual`.
Operator-only CLI (`steer done`, remote `--remote` / `--url` / `--token-file` lookups, the shared-release check, and the read-only `steer doctor --phase agents` version report) lives in [references/operator-cli.md](references/operator-cli.md).
