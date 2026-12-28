# Steer Setup Topologies

Use the 5-question interview in `SKILL.md` to choose **one** situation below, then answer with one short plan. Skip everything that does not apply.

## What each machine is for

Ask about every machine the operator names: **"For each machine, do agents need to work here?"**

| Machine | Put on it |
| --- | --- |
| Agents work here | Herdr Core |
| You sit at it | the Herdr app, as a screen onto the others |
| It keeps things you cannot lose, or runs one service (backups, NAS, router, smart home) | no Herdr Core; it only sends Steer a health report, from a scheduled check that ends in `steer alert` ([alerts.md](alerts.md)) |

Tie-breaker: **"If an agent ran the worst possible command here, could you recover from somewhere else?"** If not, report only.

With one machine, start there. Keep one backup copy somewhere agents cannot delete it.

## One login or several

| Choose | When |
| --- | --- |
| **One Linux login** (default) | Equally trusted agents and businesses. One Herdr space and one Steer workspace per business, up to 20. Works today with no gate. Agents share the login, so they can read each other's files. |
| **Separate Linux logins** (exception) | One workspace's agents must be walled off from another's at the OS level: separate credential or production trust boundaries, untrusted agents, multiple operators, regulated or client data, or separate legal entities. |

More businesses, projects or agents is not a reason to split logins. Neither is tidiness: a Herdr space already does that.

**Hard stop before creating any account.** Tell the operator: "Steer does not ship a gate listener yet. Phone replies to agents in other logins will wait until you build and review one." Then they pick one:

1. Build and review the gate first, then create the accounts.
2. Keep Steer and its agents inside the one login that needs it.
3. Stay on one login.

No answer means one login. Never start an account, linger or `hc` step for a second login before they have seen this and chosen.

## Pick the situation

| Situation | Offer and limit |
| --- | --- |
| Solo Mac | The full loop to try today: the deck, push, and phone replies to local agents (delivery refuses shells and checks the foreground process's owner and start time through macOS `libproc`). Explain the sleep limit, that host pressure reads only load and disk on macOS, and that the reboot-recovery hook is Linux-only. Recommend it as a try-it-now setup; once it clicks, a Linux agent host with the Mac as a thin client. Never waive the process check that delivery makes. |
| Solo Linux, even with many workspaces | Rootless `steer init --service`, private state and local `hc` under one login. Verify each workspace's route with a real reply the operator approves. Offer continuous monitoring only on a box with suitable uptime. |
| Separate Linux accounts | Only after the [hard stop](#one-login-or-several). **Steer ships the gate client and protocol, not a gate listener.** The operator must build and review their own peer-UID-verified Unix-socket listener; without one, use one account (the working default). Run the administrator recipe below **before** `steer init`. Missing infrastructure blocks isolated delivery: say so, and never silently collapse accounts that already exist into one. |
| Remote client | Pair to the one server and never start a second server. Run `steer doctor --phase remote` only on a client that uses the Herdr remote profile; a browser-only client just opens the server's HTTPS URL. Desktop is optional; delivery still goes through `hc` on the server. |

**Administrator recipe for separate accounts.** Follow the step-by-step guide in [multi-user.md](multi-user.md) (Herdr Desktop multi-user access, unattended cold-boot linger + user systemd unit, and the concrete `gate-policy.json` + peer-checked Unix-socket JSON-RPC contract). An administrator provides, before init: a map from each workspace to its OS account; a gate policy naming each workspace's account and platform socket; a Unix socket per workspace account whose peer UID Steer checks before delivering; private state for each account; and one verified read-only shared CLI and skills release that every agent account runs (see [operator-cli.md](operator-cli.md#shared-release-for-agent-accounts)). The administrator also supplies the validated multi-user Steer configuration: `runtime.single_user` false, the intended `local_owner`, and `runtime.gate_policy_path` naming the active gate policy. Do not rely on `steer init` defaults here: with two workspaces it writes a single-user runtime with the gate policy off, which routes every workspace to local `hc`.

Before enabling the service or sending any test card, read the effective `steer.config.json` and run `steer doctor --phase core --json`: its `config` row must report the multi-user runtime, not single-user. Then send a test card per workspace and confirm each non-local reply reached the agent under its intended account. The operator-side `shared.release` row from `steer doctor --phase core` (run from the operator's own checkout, not the shared release) must read `pass`. Run `steer doctor --phase agents` per account if the operator asks.

**Scheduled wakes need local `hc`.** Built-in Playbooks and custom skill wakes always wake a verified `hc` terminal under the server's own account, even where card replies to a workspace go through a gate. A gate that delivers replies does not certify scheduled wakes: offer them only for a verified local target, usually the System terminal named in Q2.

## Example plans

Mark each item **already on / recommended / needs a prerequisite / skipped**, with its reason and how to undo it.

**Solo Mac** (laptop, Tailscale, agents on this Mac, trying it today):

- Already on: Release updates Playbook (undo: System → Playbooks).
- Recommended: Tailscale Serve for private HTTPS (undo: `tailscale serve reset` when Steer is its only route); Home Screen app and push (undo: remove the app); `herdr` so phone replies reach the agents on this Mac.
- Needs a prerequisite: always-on replies and overnight wakes need a machine that does not sleep; offer the Linux box plan once the loop clicks.
- Skipped: `remote` (no second machine), `alerts` (no monitor yet), watchdog (not chosen).
- Finish: the deck, private HTTPS, the push path and `herdr` are verified; each test card's reply reached its agent through `hc`; the sleep limit and the thin-client plan were explained.

**Solo Linux, two projects under one login** (always-on box):

- Already on: both workspaces from `steer init --workspace` with local `hc` replies; the default Playbooks.
- Recommended: Codex usage through `steer quota --write --json` on a timer you own (undo: remove the timer); a backup-age Watch on your existing backup's success marker, from [day-2.md](day-2.md#watch-templates-backup-age-and-timer-overdue) (undo: remove its timer); one idle rescuer with `steer recovery set NAME` (undo: `steer recovery clear`).
- Needs a prerequisite: none.
- Skipped: `remote` (no client with a Herdr remote profile yet), watchdog (not chosen).
- Finish: `herdr` passes (hc server and both orchestrators), and a real reply reaches each workspace's agent through `hc`.

**Separate Linux accounts** (one workspace per OS account):

- Already on: nothing until the operator has passed the hard stop and the administrator recipe above is in place.
- Recommended: one gate per workspace account, each proved with a real reply; the shared release checked by `steer doctor --phase core` (undo: the administrator removes that account's gate entry and release links).
- Needs a prerequisite: the account map, gate policy, peer-checked sockets and shared release; isolated delivery stays blocked until they exist.
- Skipped: scheduled wakes into workspace accounts (they need local `hc`); System wakes stay on the server's account.

## 1. Single Machine (Mac or Linux Workstation)

Best for Day 1 or trying Steer on one repo before dedicating an always-on host.

- **Runs here:** `desk-deck`, `desk-drain`, your `hc` orchestrator(s), and optional Herdr Desktop.
- **Phases to run:** follow the applicable-phase checklist in `SKILL.md` (Done when): `preflight`, `core`, `service`, `expose`, and `phone`; add `herdr` when agents on this machine receive replies (Linux or macOS; Desktop mods only if used); add `alerts` once a monitor runs (always verify `alerts.secrets` via `steer doctor --phase alerts --json`); finish with `tour` and `verify`. **Skip Phase 6 (`remote`)** — there is no second machine.
- **Honest sleep limit:** when a laptop sleeps or closes its lid, Steer stops serving and delivering replies until the machine wakes. Push notifications queued while awake arrive on the phone, and replies wait until the laptop is back online. Keeping a laptop awake around the clock for agents fights lid sleep, heat, battery and Wi-Fi drops. A Mac is a great try-it-today host; once the loop clicks, move to Topology 2 with a dedicated Linux box (a USD 200 to 400 mini PC on Ubuntu and Tailscale) and keep the MacBook as a thin client (Herdr Desktop and the phone app). The laptop stays cool and quiet, the agents stay up, and there is room to self-host.

## 2. Always-On Server / Mini-PC + Remote Laptop (Recommended)

Best for continuous background work, overnight playbooks, and reliable phone notifications.

- **Always-on box (Linux mini-PC or Mac Mini):** runs `desk-deck`, `desk-drain`, Tailscale Serve (or private TLS reverse proxy), and your workspace `hc` orchestrators (Linux recommended: host pressure and reboot recovery checks need it). Follow the applicable-phase checklist in `SKILL.md`: `preflight`, `core`, `service`, `expose`, and `phone`; add `herdr` on a server delivering to agents (Desktop mods only if used); add `alerts` once a monitor runs (always verify `alerts.secrets` via `steer doctor --phase alerts --json`); finish with `tour` and `verify`.
- **Remote laptop:** with the Herdr remote profile, runs **Phase 6 (`remote`)** only — clone Steer (or install the Herdr mod), pair once to the always-on box's tailnet HTTPS URL, and verify with `steer doctor --phase remote` (`--phase herdr` also passes there: the agents live on the box). A browser-only laptop opens that URL and runs no gate. Do **not** start a second `desk-deck` server on the laptop.
- **Why it works better:** closing the laptop never interrupts agents, phone pushes, or reply delivery.
- **Before relying on it:** work through [Is my Ubuntu home lab strong?](../../../docs/HOME-LAB.md#is-my-ubuntu-home-lab-strong) (disk, patches, network, accounts, boot, restores, power).

## 3. Optional Add-On: Off-Host Outage Watchdog

Add this only when the operator chooses it in Q5 (wants outage pages if the home box loses power or internet).

- **How it works:** the home host sends a signed 1-minute heartbeat (`watchdog_heartbeat.py`) to a tiny Cloudflare Worker (`edge/watchdog/`) running on separate power and network. If heartbeats stop or `/api/health` fails repeatedly, the Worker pushes an outage alert straight to the paired phone, followed by a recovery notice when the host returns. The alert opens a status page on the Worker, and Steer raises one card if alerts could not reach the phone.
- **Data & secret boundary:**
  - **Local-only (default):** all keys, tokens, and push subscriptions stay exclusively on your home host.
  - **Opt-in Watchdog:** zero card content or decisions leave home, but enabling Watchdog stores the VAPID private key, heartbeat secret, and admin token as Cloudflare Worker secrets and your phone push subscription data in Worker D1 on your own Cloudflare account so outage pushes can fire while home is offline.
- **Full setup & security checks:** [edge/watchdog/README.md](../../../edge/watchdog/README.md).

## Optional: Linux Host-Load Protection (`systemd --user`)

If heavy builds, test suites, or multiple coding agents share the always-on Linux box with Steer, protect Steer's user services from CPU, memory, and I/O starvation with a small drop-in under `~/.config/systemd/user/<unit>.d/50-platform-protect.conf` for `desk-deck.service`, `desk-drain.service`, and `steer-heartbeat.service`:

```ini
[Service]
MemoryLow=512M
CPUWeight=500
IOWeight=500
```

- Use smaller `MemoryLow` budgets for one-shot helpers (`256M` for `desk-drain.service`, `64M` for `steer-heartbeat.service`).
- `MemoryLow` and `CPUWeight` take effect immediately in unprivileged `systemd --user` when `memory` and `cpu` controllers are delegated to the user slice.
- `IOWeight` is valid syntax in user drop-ins and takes effect once the system-level user slice delegates the cgroup v2 `io` controller (`IOAccounting=yes`).
- Avoid negative `Nice` or negative `OOMScoreAdjust` in unprivileged user units — they require elevated capabilities and are clamped or ignored without them.

## Workspace entries

A config holds 1–20 workspaces, each with a unique A–Z letter. Init assigns unused letters, and a later `steer init --workspace` adds entries without replacing settings. Invalid or duplicate ids, letters or specs fail.
