# Multi-User Linux Workspaces & Unattended Reboot Recovery

Use this guide when an operator isolates workspaces into separate Linux accounts (for example, `ops` under their main login and `shop` under `shop-agent`), or wants agents to start automatically after a cold reboot without opening Herdr Desktop.

> **Stop before creating any account.** Steer does not ship a gate listener, so phone replies to agents in other logins wait in the queue until you build and review one (section 3). One login with a Herdr space per business is the default and works today. Continue only if the operator passed the [login rubric](topology.md#one-login-or-several) and chose to build the gate. Section 2 is safe on its own for one login.

For single-user setups where every workspace runs under one OS account, use only section 2 (reboot startup) and follow [topology.md](topology.md).

## 1. Reaching an isolated workspace user in Herdr Desktop

Each Linux account owns its own `herdr-core` (`hc`) server and terminals. Do not use the retired legacy Herdr TUI.

1. Make sure `hc` (`herdr-core`) is installed for the workspace account (or shared read-only on `/usr/local/bin/hc`).
2. Start the workspace's orchestrator under that account with `--keep`, matching the exact `orchestrator` name in `steer.config.json`:
   ```bash
   hc run --bg --keep --name shop-orchestrator claude
   ```
3. On your remote laptop (macOS or Linux), open Herdr Desktop and add `<workspace-user>@<server>` as a separate saved machine (or run `hc machine add <workspace-user>@<server>`). Keep your main login and each isolated workspace user as separate saved machines; never save a root or full-sudo admin SSH alias in Herdr Desktop.

## 2. Unattended cold-boot startup (without opening Herdr Desktop)

Herdr Core (`hc`) restores `--keep` terminals that hold a valid OSC 7577 resume record **once Core is running**, and `loginctl enable-linger <user>` starts the user's systemd manager at boot. However, neither `herdr-core` nor `herdr-app` installs a persistent boot unit on Linux or macOS (`hc-serve-*` units are transient `systemd-run` units).

For an unattended Linux box that must bring agents back after a reboot before anyone opens Herdr Desktop:

1. **Enable systemd linger** for each account that runs agents (one-time admin step):
   ```bash
   sudo loginctl enable-linger <operator-user> <workspace-user>
   ```
   Verify `steer doctor --phase herdr` reports `hc.server` passing with logout survival (`keeps_running_after_logout=true` from `hc server status --json`), and `steer doctor --phase service` reports `service.linger` passing.
2. **Add a minimal persistent user boot unit** in each account at `~/.config/systemd/user/hc-boot.service`:
   ```ini
   # Omit After=default.target to avoid an ordering cycle with WantedBy=default.target.
   [Unit]
   Description=Start Herdr Core on boot for kept terminals

   [Service]
   Type=oneshot
   ExecStart=%h/.local/bin/hc server status
   RemainAfterExit=yes

   [Install]
   WantedBy=default.target
   ```
   `%h/.local/bin/hc` is the per-user install. For a shared install, use the absolute path you verified (for example `/usr/local/bin/hc`). Do not use `/usr/bin/env hc`: a boot service does not search `~/.local/bin`, so it exits 127.

   Enable it as that user:
   ```bash
   systemctl --user daemon-reload && systemctl --user enable hc-boot.service
   ```
   `steer doctor --phase herdr` then reports `hc.boot` passing. It reads the unit's settings and last result, which is not proof of a cold boot: step 4 is.
   (If you also keep a manifest launcher for missing roles such as Codex or Antigravity terminals that cannot be proven read-only, point `ExecStart` at that launcher instead; leave existing terminals alone and never kill a live shell.)
3. **Opt into the resume hook once per account** (for Claude Code and Codex `--keep` terminals):
   ```bash
   steer init --herdr-recovery
   ```
   Then restart each agent once (`claude --resume <session-id>` or `codex resume --last`) so the hook emits an OSC 7577 resume record. Name the Claude session: in a folder several agents share, `--continue` can pick the wrong conversation. Antigravity readiness is not modelled in Steer yet, and Codex effective hooks cannot be proven read-only — ignore those informational warnings rather than re-running `steer init --herdr-recovery`.
4. **Verify cold boot passively:** On Unix, running `hc server status` or opening Herdr Desktop auto-starts a stopped Core. After a planned reboot, inspect `systemctl --user status hc-boot.service` and `systemctl --user list-units 'hc-serve-*'` **before** running any `hc` command or opening Desktop, then confirm a disposable kept role resumed with the same account and conversation.

## 3. Cross-user Steer delivery (peer-checked Unix-socket gate)

> **You build this part.** The public repo has the gate client and the protocol below, not a program that answers it. Your own Unix-socket listener must verify the peer's UID and be reviewed before you rely on it; until it runs, replies to the other accounts wait in the queue.

When `steer.service` runs under the operator's Linux account (`runtime.single_user: false`), Steer never delivers directly to another user's `hc`. Instead, each isolated workspace user runs a small Unix-socket listener (its platform gate) that accepts JSON-RPC calls only from the operator's UID (`SO_PEERCRED`), and Steer verifies the socket's peer UID matches that workspace's Linux user before every call.

### Steer config (`~/.local/state/desk/steer.config.json`)

```json
{
  "local_owner": "ops",
  "runtime": {
    "single_user": false,
    "gate_policy_path": "/etc/steer/gate-policy.json"
  }
}
```

### Gate policy (`/etc/steer/gate-policy.json`, root-owned `0644`)

Each non-local workspace maps to its Linux account and platform socket path:

```json
{
  "businesses": {
    "shop": {
      "user": "shop-agent",
      "platform_socket": "/run/steer-gate/shop/platform.sock"
    }
  }
}
```

### Minimal gate JSON-RPC contract (newline-delimited JSON over Unix stream socket)

Prompt bytes never travel in process argv. Steer's `hc_transport.py` sends one JSON-RPC line per connection and expects one JSON line back:

- **`ping`** (`{"id": "...", "method": "ping", "params": {}}`):
  Reply `{"id": "...", "result": {"type": "pong", "backend": "hc", "gate": "hc-platform-gate"}}`.
- **`agent.get`** (`{"id": "...", "method": "agent.get", "params": {"target": "shop-orchestrator"}}`):
  Gate queries its own user's `hc get <target> --json`, verifies the foreground agent process, and replies:
  `{"id": "...", "result": {"agent": {"name": "shop-orchestrator", "pane_id": "t1", "agent": "claude", "agent_status": "done"}}}`.
- **`agent.prompt`** (`{"id": "...", "method": "agent.prompt", "params": {"target": "shop-orchestrator", "text": "...", "allowed_states": ["idle", "done"], "expected_addr": "t1"}}`):
  Gate re-checks `pane_id` and state, delivers `text` via `hc connect` stdin (zero prompt bytes in argv), and replies:
  `{"id": "...", "result": {"type": "agent_prompted", "agent": {"name": "shop-orchestrator", "pane_id": "t1"}}}`.
  On refusal, return `{"id": "...", "error": {"code": "<busy|gate_denied|gate_uncertain|gate_timeout>", "message": "..."}}`.

### Shared read-only CLI & verification

1. Publish the pinned Steer CLI files and skills read-only (root-owned `0755`/`0644`) under `/usr/local/share/steer/current` (see [operator-cli.md](operator-cli.md#shared-release-for-agent-accounts)), so every workspace account runs the same `steer` binary and `steer-card` skill without writable access to the operator's state.
2. Confirm `steer doctor --phase core --json` shows multi-user mode (`single_user` false) and `shared.release` passing.
3. Confirm `steer doctor --phase herdr` shows `PASS hc.<workspace>` verified through its business gate, then send one test card from the workspace user and confirm your phone reply arrives in its `hc` terminal.
