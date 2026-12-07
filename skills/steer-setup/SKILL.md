---
name: steer-setup
description: "Set up, extend, or verify a self-hosted Steer install: first-time setup, phone pairing and push, Herdr Desktop, remote laptop, alerts. Use when installing Steer, adding a device or workspace, or when steer doctor is red."
---

# Steer Setup

Steer puts an agent's judgment calls on the operator's phone as short cards. This skill walks a fresh Linux or macOS box from clone to a phone that buzzes, then to living alerts. Agents do the deterministic work with `steer init` and `steer doctor`; the human does only the taps no agent can do.

**Steer requires Herdr (`hc`).** Replies reach agents only through `hc`, so every workspace orchestrator runs as a named `hc` terminal. Without `hc` the phone works but agents never hear back, and preflight fails.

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

`steer doctor --help` and `steer init --help` are the source of truth for flags. Use `--json` when you need to parse.

## Phases

| # | Phase | Agent does | Human does | Gate |
|---|---|---|---|---|
| 0 | preflight | detect OS and tools; ask which workspaces exist and each orchestrator's `hc` name | answers in chat | `doctor --phase preflight` |
| 1 | core | `python3 -m pip install --user cryptography`; `./steer init --workspace id:Label:orchestrator ... --service` | — | `doctor --phase core` |
| 2 | service | run the enable lines `steer init` printed | `loginctl enable-linger` only if it asks for a password | `doctor --phase service` |
| 3 | expose | `tailscale serve --bg 8787`, or a proxy from [references/expose.md](references/expose.md) | Tailscale login, tailnet HTTPS | `doctor --phase expose` |
| 4 | phone | hand off the pairing steps in [references/phone.md](references/phone.md) | pair, Add to Home Screen, Enable notifications | `doctor --phase phone`, then one test `steer notice` the human confirms |
| 5 | herdr | install the mod or layout, see [references/herdr.md](references/herdr.md) | approve key merges, look at the screenshot | `doctor --phase herdr` |
| 6 | remote (optional) | clone on the laptop, run its gate | paste the token once in Herdr Setup | `doctor --phase remote` |
| 7 | alerts | pick monitors with the human, schedule `steer alert`, see [references/alerts.md](references/alerts.md) | only for adapters that need an account token | `doctor --phase alerts` |
| 8 | tour | send one Decision, Action, FYI and Alert about the setup itself, see [references/playbook.md](references/playbook.md) | answers each on the phone | every reply reaches you through `hc` |
| 9 | verify | `steer doctor --all` | — | verdict `PASS` |

Workspace names: `id` is short lowercase (`ops`, `shop`, `studio`); the orchestrator name must equal the live `hc` terminal name exactly, or replies wait in the queue.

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
Operator-only CLI (`steer done`, remote `--remote` / `--url` / `--token-file` lookups, the shared-release check) lives in [references/operator-cli.md](references/operator-cli.md).
