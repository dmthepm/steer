# Herdr and Herdr Desktop (phase 5)

Steer requires Herdr (`hc`): it is how replies reach agents. Herdr Desktop (`herdr-app`) is optional and adds Mission Control next to your terminals.

Gate: `steer doctor --phase herdr`.

## Workspaces and orchestrator names

Each workspace in the Steer config has one `orchestrator` name. A reply to any card in that workspace goes to the live `hc` terminal with exactly that name, unless the card set `--target-agent`.

- Start each orchestrator under its exact name, for example `hc run --bg --name ops-orchestrator claude`, and keep names within `hc`'s 32-character limit. Check with `hc ls`.
- A missing or renamed terminal shows as `WARN hc.<workspace>` in doctor; replies wait in the queue and deliver once the terminal exists.
- Several orchestrators on one box: one workspace each, one `hc` name each. Renaming a terminal means editing `steer.config.json` to match, then restarting the service.
- Single-user mode (written by `steer init`) delivers every workspace's replies through local `hc` after verifying the agent process runs as your user.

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
