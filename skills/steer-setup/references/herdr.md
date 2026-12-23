# Herdr and Herdr Desktop (phase 5)

Steer requires Herdr (`hc`): it is how replies reach agents. Herdr Desktop (`herdr-app`) is optional and adds Mission Control next to your terminals.

Gate: `steer doctor --phase herdr`.

## Workspaces and orchestrator names

Each workspace in the Steer config has one `orchestrator` name. A reply to any card in that workspace goes to the live `hc` terminal with exactly that name, unless the card set `--target-agent`.

- Start each orchestrator under its exact name, for example `hc run --bg --name ops-orchestrator claude`, and keep names within `hc`'s 32-character limit. Check with `hc ls`.
- A missing or renamed terminal shows as `WARN hc.<workspace>` in doctor; replies wait in the queue and deliver once the terminal exists.
- Several orchestrators on one box: one workspace each, one `hc` name each. Renaming a terminal means editing `steer.config.json` to match, then restarting the service.
- Single-user mode (written by `steer init`) delivers every workspace's replies through local `hc` after verifying the agent process runs as your user. For separate Linux accounts per workspace (and how to reach them in Herdr Desktop), see [multi-user.md](multi-user.md).

## Herdr's own agent skill

Herdr ships an agent skill, `herdr-core`, that tells agents when to use `hc` and to read `hc --skill` (and `herdr-app --skill`) for exact commands. When the operator uses Herdr, install it with:

```bash
steer init --herdr-skill
```

The download goes straight to `raw.githubusercontent.com` and ignores `HTTPS_PROXY` and other proxy settings, so a network that only allows traffic through a proxy cannot fetch it.

It targets the same skill dirs doctor checks: every `runtime.skills_dirs` entry and `runtime.skills_dir` in `steer.config.json`, else `~/.agents/skills` (add `~/.claude/skills` to `runtime.skills_dirs` for Claude Code). It downloads the file pinned in this Steer release and verifies its hash, then checks every destination before it writes anything: each directory on the configured path must be yours (or root's, above the skill dir) and not group- or world-writable (only a sticky ancestor such as `/tmp` may be shared), nothing below your home may be a symlink, and the existing `herdr-core` dir must list cleanly and be empty or hold the identical pinned file, owned by you and writable by no one else. It writes each copy to a temp file in the verified dir and publishes it without overwriting, so a file that appears meanwhile is never replaced and no partial `SKILL.md` is ever visible.

It exits nonzero, and says why, on a failed download, a hash mismatch, an unsafe or unreadable directory, a failed write, or any destination that already holds a different `herdr-core` skill. A preflight refusal (download, hash, safety or a differing skill) changes nothing; an identical install is left untouched. A folder of yours that others can write (Ubuntu's default 0775) is still refused, and the refusal's last line is one complete, quoted `chmod g-w <folders>` command (`go-w` if any is world-writable), alone on that line, naming every such folder on the skill paths it would then accept (a relative, `..` or symlinked path adds none, nor a destination that already holds a different skill, other files or is unreadable; those are named after `A chmod will not help:`): run it and re-run. A failure in the later write phase (disk full, a file that appears mid-install, a dir that changes underneath it) can leave the dirs before it installed and new empty dirs behind: fix the cause and re-run, which keeps the identical copies and finishes the rest, or remove the new `herdr-core` dirs by hand (`steer doctor --phase herdr` lists which skill dirs now hold the skill). Tell the operator what it refused and do not overwrite their skill. `steer doctor --phase herdr` then shows `PASS herdr.skill`; a missing skill is a `WARN`, never a failure. Upstream updates it rarely; a newer pin comes with a Steer release, and then the install refuses the older file until the operator approves removing it.

## Reboot recovery for agent terminals

Linux only: the hook finds the agent's terminal through `/proc`. On macOS skip this section (`steer init --herdr-recovery` alone refuses there and writes nothing; with `--herdr-mods` it is skipped); `steer doctor --phase herdr` shows `PASS herdr.recovery` as not used, and a kept terminal that comes back as a shell needs its agent restarted by hand (`claude --continue`, `codex resume --last`, `agy --continue`).

`hc keep <name>` (or `hc run --keep`) brings a terminal back in place **once Herdr Core is running**, and restarts the agent only if the agent reported how to resume itself (Herdr's OSC 7577 record). Neither Herdr Core nor Herdr Desktop installs a persistent boot unit on Linux or macOS: for unattended cold-boot startup (without opening Herdr Desktop), add a small host boot unit alongside systemd linger as documented in [multi-user.md](multi-user.md#2-unattended-cold-boot-startup-without-opening-herdr-desktop). Claude Code, Codex and Antigravity do not emit OSC 7577 on their own, so without a hook a kept orchestrator comes back as a bare shell. Install the reviewed hook with:

```bash
steer init --herdr-recovery
```

It installs `hc-osc7577` (shipped in this Steer release, pinned by sha256) into `~/.local/bin` and adds its start hook to every config dir in use: `~/.claude/settings.json`, every `~/.claude-<name>/settings.json` (another Claude account, used with `CLAUDE_CONFIG_DIR`), `~/.codex/hooks.json` and every `~/.codex-<name>/hooks.json` (`CODEX_HOME`), and `~/.gemini/config/hooks.json` (Antigravity). Unrelated hooks stay; a re-run changes nothing. Only an unconditional start hook counts (no `matcher` and no condition): a conditional copy stays and an unconditional entry is added beside it. A leftover SessionEnd `hc-osc7577 --hook <cli> --clear` from an older setup is removed, and the helper is put back to 0755 if its mode changed. A settings file someone edits while init runs is refused, not overwritten; rerun. Every dir and file must be yours and not group- or world-writable: it refuses otherwise and names the `chmod go-w` fix. The record keeps the account (`/usr/bin/env CLAUDE_CONFIG_DIR=<dir> claude --resume <id>`), so a second account resumes as itself.

The record always names the login: `CLAUDE_CONFIG_DIR=<dir>` or `CODEX_HOME=<dir>` as the agent has it, or `/usr/bin/env -u <VAR>` when the agent runs without one, so a login shell that exports another folder cannot open an old copy. Records from an older hook stay valid. Before a planned restart run `steer restart-check --ready` ([operator-cli.md](operator-cli.md#restart-check-steer-restart-check)).

It restarts nothing. A running agent registers at its next session start: restart each one once, in the daytime. Claude registers at start; Codex and Antigravity at their first prompt. Codex asks once to trust the new hook. `steer doctor --phase herdr` then shows `PASS herdr.recovery` (`WARN` when a dir lacks the hook, `FAIL` when the helper is not the pinned 0755 file, a stale `--clear` remains, or an account runs no hooks at all: `disableAllHooks`/`allowManagedHooksOnly` not false, or Codex `features.hooks` not true; init reports that and leaves the setting alone). For every kept terminal it shows `PASS hc.recovery.<name>` only when recovery is proven, which always includes the installed helper being the pinned 0755 file in your custody (otherwise every row warns `unverified: the installed helper ~/.local/bin/hc-osc7577 is absent|stale|not-executable|unsafe`), and otherwise `WARN hc.recovery.<name>` with `unverified: <why>` and the one fix line; there is no other outcome. Proven means all of: the record herdr-core would resume (its choice: the outermost record with the highest offset; a tie is unverified) is exactly what the pinned hook emits, owned by the terminal's live agent (identified by its executable, `claude`, `codex`, or `node`/`bun` whose first argument is the CLI's npm entry file, in the terminal's foreground; a shell counts only with a live agent child) with the CLI and account the terminal is meant to run (its launch command, its hc-boot role in `~/.config/herdr-core/boot.json`, or else the live agent); core resumes it in the record's own reported folder, which exists and is its own project root; the CLI has trusted that folder (Claude's `hasTrustDialogAccepted` in the account's `.claude.json`, Codex's `trust_level = "trusted"`); for Claude, every settings layer that launch loads (managed, then local and project in that folder and the account's `settings.json`, as `--setting-sources` selects them) is readable, the highest that sets `disableAllHooks` sets it false, none sets `allowManagedHooksOnly`, none has a SessionEnd `--clear`, and one runs the hook at every start, which the passing row names (`hook in user ~/.claude/settings.json`), and each loaded layer decodes strictly (UTF-8, no duplicate keys, no `NaN`, no lone surrogate) with its whole `hooks` in a conservative subset (known events, groups of an optional string matcher and `command` handlers with only a non-empty command and an integer timeout from 1 to 2^31-1); Codex readiness is never a pass: Codex shows its effective hooks only by starting, which writes its state into the account doctor would be inspecting, so a Codex terminal warns `unverified` and hc-boot keeps restarting it, and doctor starts nothing. Antigravity readiness is not modelled, so its terminals stay unverified (leave that warning alone; re-running `steer init --herdr-recovery` will not clear it). Doctor runs only the pinned hook bytes it has just verified, and `hc.server` reports Herdr's own `keeps_running_after_logout` status directly without managing linger or boot units. A System alert for an orchestrator already down at a bare shell carries the recovery fix.

## Herdr Desktop Mission Control

Follow `herdr/steer/RECIPE.md` in this repo. It has two install modes (the right-docked mod, or the full `steer` layout) and its own "Done when" list. The one-command install (or refresh when `steer doctor --phase herdr` warns `herdr-app.mods stale`):
```bash
steer init --herdr-mods --herdr-recovery   # the one update step on every machine, remote laptops included
```
This idempotently copies `herdr/steer/mods/{steer,steer-tabs}`, `herdr/steer/themes/*.json`, and `herdr/steer/layouts/steer.{json,svg}` into `~/.config/herdr-app/` and runs `herdr-app check` when `herdr-app` is on PATH.

Human: in Steer's Setup (gear), enter the Server URL and paste the token once (it goes to the OS keyring), and approve any `keys.json` merge that would replace a key they already use. Take a `herdr-app shot` and show it.

## Remote laptop (phase 6)

A laptop on the same tailnet can run Herdr Desktop against the Steer server.

1. Clone this repo on the laptop.
2. Human: Herdr Desktop → Steer → Setup → Server URL + token → Save & connect.
3. Agent: `steer init --herdr-mods --herdr-recovery`, `steer doctor --phase remote`, then `steer actions --remote`. `steer doctor --phase herdr` passes there without a local `hc` server: the agents run on the server. The init step writes no config, token or `steer` link on a laptop: with no `steer` on PATH, run it as `./steer` from this checkout.
4. After each Steer release, check out the same tag here and rerun that one `steer init` line.

Remote reads are origin-bound: the token comes from the OS keyring or a 0600 per-origin file, `STEER_TOKEN` is ignored, proxies and redirects are refused, and the only write is `steer done`.
