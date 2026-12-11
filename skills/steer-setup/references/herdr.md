# Herdr and Herdr Desktop (phase 5)

Steer requires Herdr (`hc`): it is how replies reach agents. Herdr Desktop (`herdr-app`) is optional and adds Mission Control next to your terminals.

Gate: `steer doctor --phase herdr`.

## Workspaces and orchestrator names

Each workspace in the Steer config has one `orchestrator` name. A reply to any card in that workspace goes to the live `hc` terminal with exactly that name, unless the card set `--target-agent`.

- Start each orchestrator under its exact name, for example `hc run --bg --name ops-orchestrator claude`, and keep names within `hc`'s 32-character limit. Check with `hc ls`.
- A missing or renamed terminal shows as `WARN hc.<workspace>` in doctor; replies wait in the queue and deliver once the terminal exists.
- Several orchestrators on one box: one workspace each, one `hc` name each. Renaming a terminal means editing `steer.config.json` to match, then restarting the service.
- Single-user mode (written by `steer init`) delivers every workspace's replies through local `hc` after verifying the agent process runs as your user.

## Herdr's own agent skill

Herdr ships an agent skill, `herdr-core`, that tells agents when to use `hc` and to read `hc --skill` (and `herdr-app --skill`) for exact commands. When the operator uses Herdr, install it with:

```bash
steer init --herdr-skill
```

It targets the same skill dirs doctor checks: every `runtime.skills_dirs` entry and `runtime.skills_dir` in `steer.config.json`, else `~/.agents/skills` (add `~/.claude/skills` to `runtime.skills_dirs` for Claude Code). It downloads the file pinned in this Steer release and verifies its hash, then checks every destination before it writes anything: each directory on the configured path must be yours (or root's, above the skill dir) and not group- or world-writable (only a sticky ancestor such as `/tmp` may be shared), nothing below your home may be a symlink, and the existing `herdr-core` dir must list cleanly and be empty or hold the identical pinned file, owned by you and writable by no one else. It writes each copy to a temp file in the verified dir and publishes it without overwriting, so a file that appears meanwhile is never replaced and no partial `SKILL.md` is ever visible.

It exits nonzero, and says why, on a failed download, a hash mismatch, an unsafe or unreadable directory, a failed write, or any destination that already holds a different `herdr-core` skill. A preflight refusal (download, hash, safety or a differing skill) changes nothing; an identical install is left untouched. A failure in the later write phase (disk full, a file that appears mid-install, a dir that changes underneath it) can leave the dirs before it installed and new empty dirs behind: fix the cause and re-run, which keeps the identical copies and finishes the rest, or remove the new `herdr-core` dirs by hand (`steer doctor --phase herdr` lists which skill dirs now hold the skill). Tell the operator what it refused and do not overwrite their skill. `steer doctor --phase herdr` then shows `PASS herdr.skill`; a missing skill is a `WARN`, never a failure. Upstream updates it rarely; a newer pin comes with a Steer release, and then the install refuses the older file until the operator approves removing it.

## Reboot recovery for agent terminals

`hc keep <name>` (or `hc run --keep`) brings a terminal back in place after a reboot, but it restarts the agent only if the agent reported how to resume itself (Herdr's OSC 7577 record). Claude Code, Codex and Antigravity do not report it on their own, so without a hook a kept orchestrator comes back as a bare shell. Install the reviewed hook with:

```bash
steer init --herdr-recovery
```

It installs `hc-osc7577` (shipped in this Steer release, pinned by sha256) into `~/.local/bin` and adds its start hook to every config dir in use: `~/.claude/settings.json`, every `~/.claude-<name>/settings.json` (another Claude account, used with `CLAUDE_CONFIG_DIR`), `~/.codex/hooks.json` and every `~/.codex-<name>/hooks.json` (`CODEX_HOME`), and `~/.gemini/config/hooks.json` (Antigravity). Unrelated hooks stay; a re-run changes nothing. Only an unconditional start hook counts (no `matcher` and no condition): a conditional copy stays and an unconditional entry is added beside it. A leftover SessionEnd `hc-osc7577 --hook <cli> --clear` from an older setup is removed, and the helper is put back to 0755 if its mode changed. A settings file someone edits while init runs is refused, not overwritten; rerun. Every dir and file must be yours and not group- or world-writable: it refuses otherwise and names the `chmod go-w` fix. The record keeps the account (`/usr/bin/env CLAUDE_CONFIG_DIR=<dir> claude --resume <id>`), so a second account resumes as itself.

It restarts nothing. A running agent registers at its next session start: restart each one once, in the daytime. Claude registers at start; Codex and Antigravity at their first prompt. Codex asks once to trust the new hook. `steer doctor --phase herdr` then shows `PASS herdr.recovery` (`WARN` when a dir lacks the hook, `FAIL` when the helper is not the pinned 0755 file or a stale `--clear` remains) and, for every kept terminal, `PASS hc.recovery.<name>` or `WARN hc.recovery.<name>` with the exact fix. A terminal passes only when its record resumes the same CLI and account the terminal runs: from its launch command (with the account from its hc-boot role in `~/.config/herdr-core/boot.json` when the launch names only the CLI), or after a recovery from that role, or else the live agent process. The live agent is identified by its executable (`claude`, `codex`, `agy`, or `node`/`bun` whose first argument is the CLI's npm entry file; a preload or other option before it means unknown) in the terminal's foreground, never by argument text; a shell counts only with a live agent child. If Claude would run no hooks (`disableAllHooks: true` in the account's `settings.json`, the session's `.claude/settings.json` or `.claude/settings.local.json`, or managed settings in `/etc/claude-code`, the higher scope winning; or managed `allowManagedHooksOnly`), init leaves the setting alone and says so, `herdr.recovery` fails and each affected terminal warns with the setting to change. The hook must also be in a settings layer the record's next launch loads: with `--setting-sources project` a hook only in user settings is `hook-not-loaded`, and a source list doctor cannot read is `unverified`. A passing Claude terminal names the layer that has the hook, and a SessionEnd `--clear` in any loaded layer is `stale-clear`. A Codex record is checked the same way: `features.hooks = false` in its launch flags, its `--profile` file, a `.codex/config.toml` between its cwd and home, the account's `config.toml` or `/etc/codex/config.toml` (the first that sets it wins) is `hooks-disabled`, and the hook must be in the account's `hooks.json`. Doctor cannot see whether Codex has trusted the hook; Codex asks at the first prompt after init. Doctor runs only the pinned hook bytes it has just verified. A System alert for an orchestrator already down at a bare shell carries the same fix.

## Herdr Desktop Mission Control

Follow `herdr/steer/RECIPE.md` in this repo. It has two install modes (the right-docked mod, or the full `steer` layout) and its own "Done when" list. The one-command install (or refresh when `steer doctor --phase herdr` warns `herdr-app.mods stale`):
```bash
steer init --herdr-mods
```
This idempotently copies `herdr/steer/mods/{steer,steer-tabs}`, `herdr/steer/themes/*.json`, and `herdr/steer/layouts/steer.{json,svg}` into `~/.config/herdr-app/` and runs `herdr-app check` when `herdr-app` is on PATH.

Human: in Steer's Setup (gear), enter the Server URL and paste the token once (it goes to the OS keyring), and approve any `keys.json` merge that would replace a key they already use. Take a `herdr-app shot` and show it.

## Remote laptop (phase 6)

A laptop on the same tailnet can run Herdr Desktop against the Steer server.

1. Clone this repo on the laptop.
2. Human: Herdr Desktop → Steer → Setup → Server URL + token → Save & connect.
3. Agent: `steer doctor --phase remote`, then `steer actions --remote`.

Remote reads are origin-bound: the token comes from the OS keyring or a 0600 per-origin file, `STEER_TOKEN` is ignored, proxies and redirects are refused, and the only write is `steer done`.
