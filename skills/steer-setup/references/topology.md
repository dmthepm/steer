# Steer Setup Topologies

Use the 5-question interview in `SKILL.md` to choose **one** primary topology and skip everything that does not apply.

## 1. Single Machine (Mac or Linux Workstation)

Best for Day 1 or trying Steer on one repo before dedicating an always-on host.

- **Runs here:** `desk-deck`, `desk-drain`, your `hc` orchestrator(s), and optional Herdr Desktop.
- **Phases to run:** `0 → 5`, `7 → 9`. **Skip Phase 6 (`remote`)** — there is no second machine.
- **Honest sleep limit:** when a laptop sleeps or closes its lid, Steer stops serving and delivering replies until the machine wakes. Push notifications queued while awake arrive on the phone, and replies wait until the laptop is back online. Move to Topology 2 once you want overnight routines or always-on phone triage.

## 2. Always-On Server / Mini-PC + Remote Laptop (Recommended)

Best for continuous background work, overnight playbooks, and reliable phone notifications.

- **Always-on box (Linux mini-PC or Mac Mini):** runs `desk-deck`, `desk-drain`, Tailscale Serve (or private TLS reverse proxy), and your workspace `hc` orchestrators. Run Phases **`0 → 5`, `7 → 9`** here.
- **Remote laptop:** runs **Phase 6 (`remote`)** only — clone Steer (or install the Herdr mod), pair once to the always-on box's tailnet HTTPS URL, and verify with `steer doctor --phase remote`. Do **not** start a second `desk-deck` server on the laptop.
- **Why it works better:** closing the laptop never interrupts agents, phone pushes, or reply delivery.

## 3. Optional Add-On: Off-Host Outage Watchdog

Add this only when the operator answers **yes** to Q4 (wants outage pages if the home box loses power or internet).

- **How it works:** the home host sends a signed 1-minute heartbeat (`watchdog_heartbeat.py`) to a tiny Cloudflare Worker (`edge/watchdog/`) running on separate power and network. If heartbeats stop or `/api/health` fails repeatedly, the Worker pushes an outage alert straight to the paired phone, followed by a recovery notice when the host returns.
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
