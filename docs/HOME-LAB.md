# Try It on Your Mac. Live on a Home Lab.

Steer now delivers phone replies directly to local coding agents on macOS, so you can try the whole loop on your MacBook today with zero extra hardware.

That is the trial run, not the setup we want you to live in. Once the workflow clicks, move the always-on agents to a small Ubuntu box at home (roughly USD 200 to 400 used) and turn your laptop into a calm, cool thin client.

## Why a laptop is only the trial

Running agents directly on your MacBook is great for a weekend test because there is nothing to buy or wire up. Run it for more than a few days and the tradeoffs show up fast:

- **Lid sleep breaks continuity.** Close the laptop, walk away, and every agent session, scheduled check, and queued reply pauses until you open it again.
- **Thermals, battery, and RAM.** Coding agents, language servers, test suites, and headless browsers chew through memory and spin fans. A laptop built for portability is a bad 24/7 server.
- **Network churn.** Moving between Wi-Fi networks interrupts background watchers, push delivery, and long-running builds.

If you are trying Steer on your MacBook first, treat it as a bounded trial:

- Keep 1 or 2 workspaces active instead of a whole fleet.
- Leave comfortable headroom on your laptop: try to keep agent processes well below a quarter of your machine's RAM and stop heavy workers when you step away.
- Expect replies made while the lid is shut to wait until the Mac wakes.

## Why the thin-client home-lab model feels completely different

A USD 200 to 400 used mini PC (a Dell OptiPlex Micro, Beelink, Intel NUC, or similar small x86 box with 16 to 32 GB of RAM and an NVMe drive) sitting quietly on Ethernet in a closet changes how the entire system feels:

- **Your MacBook stays cool, quiet, and fast.** You barely tap into local CPU or memory. Herdr Desktop on the laptop connects over SSH and Tailscale to the Linux box, and Steer on your phone talks to the same box. Your laptop battery lasts all day because the heavy work happens elsewhere.
- **True 24/7 reliability.** Agents keep working while your laptop lid is closed, while you commute, or overnight. Reboot recovery (`hc-core-boot`), scheduled Playbooks, and background watchers run continuously without waiting on a laptop wake.
- **Full Linux host depth.** On Linux, Steer reads `/proc` and `/sys` directly for memory pressure (PSI), swap health, thermal headroom, per-user UID isolation across separate projects, and verified reboot recovery.
- **A place to self-host more.** Once you have a reliable Ubuntu box on your tailnet, you stop cramming tools onto your laptop or paying SaaS fees for simple internal services. Backups, local archives, dashboards, and background workers all have a home.

## What works on macOS today

On macOS, Steer runs the same core loop as Linux:

- The mobile PWA deck, SQLite WAL ledger, offline outbox, and Web Push notifications.
- Native reply delivery to local agents in Herdr (`hc`): Herdr must report the agent, the foreground must not be a shell, and macOS `libproc` (`proc_pidinfo`) proves the foreground process is yours and unchanged. No installer layout is read, so agent updates do not break delivery. Gate sockets check the peer with `LOCAL_PEERCRED`.
- `steer init --service`, which writes rootless `launchd` LaunchAgents for the server and sync timer.
- Optional Herdr Desktop Mission Control (`steer init --herdr-mods`).

Two platform checks stay Linux-only and degrade quietly on macOS:

- Host health reports load and disk usage, while memory pressure (PSI), swap, thermal, and per-process checks require Linux `/proc` and `/sys`.
- `steer doctor` cannot prove unattended reboot recovery for kept terminals on macOS.

## Two-step path

### Step 1: Feel the loop on your MacBook today (10 minutes)

1. Install [Herdr](https://github.com/herdrdev/herdr-core) (`hc`) and clone Steer:
   ```bash
   git clone https://github.com/dmthepm/steer.git
   cd steer
   python3 -m pip install --user cryptography
   ./steer init --workspace app:App:app-orchestrator --service
   ```
2. Load the LaunchAgents printed by `steer init`, expose loopback over Tailscale (`tailscale serve --bg 8787`), and run `steer doctor --phase all`.
3. Pair your phone from [`skills/steer-setup/references/phone.md`](../skills/steer-setup/references/phone.md) and answer a card from across the room.

### Step 2: Graduate to an always-on Linux box (30 minutes)

1. Put Ubuntu and Tailscale on a small mini PC plugged into Ethernet.
2. Hand [`skills/steer-setup/SKILL.md`](../skills/steer-setup/SKILL.md) to a coding agent on that box and choose the always-on server plus thin-client laptop path in [`skills/steer-setup/references/topology.md`](../skills/steer-setup/references/topology.md).
3. Point Herdr Desktop on your MacBook and the Steer PWA on your phone at the Linux box, unload the temporary Mac LaunchAgents (`launchctl bootout`), and let your laptop go back to being a laptop.
