# Native usage bars and Playbooks

After core setup, run `steer quota --write --json` and `steer presets tick --dry-run --json`.
Quota reads Codex's local app-server protocol without starting a model turn. Missing binaries,
signed-out accounts and unavailable limits preserve the last measurement labeled stale.
Caches record auth_state as ok, signed_out or unknown. Explicit sign-out raises one
auth:<provider> living alert; a confirmed authenticated quota reading resolves it.
Unknown/unreachable providers never resolve an authentication alert. Requests time out
within ten seconds. Output and caches contain usage numbers and reset times, never source
session JSON or credentials. `steer quota --json` inspects without writing.

`agy` is discovered from PATH, the user's local bin, mise shims or mise's agy install.
Init records the discovered executable in `runtime.agy_bin`; existing empty settings discover
it at server startup. Restart Steer after installing agy. The existing native probe fills its bar.
Use absolute executable paths and an explicit PATH in service managers, which do not load
interactive shell configuration. For mise-managed Codex, include the mise shims directory.

## Claude Code statusline capture

Claude supplies `rate_limits.five_hour` and `rate_limits.seven_day` to statusline scripts on
supported subscription accounts. Each window has `used_percentage` and epoch `resets_at`.
The collector accepts at most 64 KiB, rejects malformed/non-finite values and writes
`claude.v1.json` atomically at 0600. No scraping, model prompts or credential reads occur.
An absent rate-limit field leaves the previous reading intact; bars become stale when no
session has supplied a fresh reading. One local subscription is stored as `claude-primary`.
Independent installations should use separate Steer configurations and quota directories.

If no statusline is configured, merge this field into Claude's existing settings JSON,
preserving every other setting. Replace the command path with the installed absolute path:

```json
{"statusLine":{"type":"command","command":"/absolute/path/to/steer quota --claude-statusline-stdin --write >/dev/null 2>&1"}}
```

If a statusline already exists, keep its settings and displayed output. In its existing script,
after it reads JSON into its input variable, add the capture below, then continue the original
rendering code. Substitute the script's actual variable name for `input`:

```sh
printf '%s' "$input" | /absolute/path/to/steer quota --claude-statusline-stdin --write >/dev/null 2>&1 || true
```

For an inline command, move that exact command into an executable script first, then use a
Bash wrapper to feed both consumers without saving the session payload to disk:

```bash
#!/bin/bash
tee >( /absolute/path/to/steer quota --claude-statusline-stdin --write >/dev/null 2>&1 ) | /absolute/path/to/original-statusline
```

Point `statusLine.command` at the wrapper, preserving `type`, `padding` and other settings.
Verify the original statusline output still renders and the Claude bar appears after a turn.
Vendor contracts: [Claude statusline](https://code.claude.com/docs/en/statusline) and
[Codex app-server](https://developers.openai.com/codex/app-server/).

## Automatic schedule on Linux

The running deck server evaluates Playbooks every minute. Enable its user service through
`steer init --service`, then use the printed enable commands. The following optional combined
timer also works when the server's tick is unavailable. Claims in desk.db prevent duplicate
runs across the server and external timer. Use the same operator account, STEER_CONFIG and
quota directory as the server. Never run these jobs as root.

Create `~/.config/systemd/user/steer-native.service`, replacing executable paths and PATH:

```ini
[Unit]
Description=Steer native quota and Playbooks
[Service]
Type=oneshot
Environment=PATH=/usr/local/bin:/usr/bin:/bin
ExecStart=/absolute/path/to/steer quota --write
ExecStart=/absolute/path/to/steer presets tick
UMask=0077
NoNewPrivileges=yes
```

Create `~/.config/systemd/user/steer-native.timer`:

```ini
[Unit]
Description=Collect Steer subscription usage and evaluate due Playbooks
[Timer]
OnBootSec=60s
OnUnitActiveSec=60s
AccuracySec=5s
[Install]
WantedBy=timers.target
```

Enable both collectors in one step after saving the files:

```sh
systemctl --user daemon-reload && systemctl --user enable --now steer-native.timer
```

## Automatic schedule on macOS

Save this as `~/Library/LaunchAgents/local.steer.native.plist`. Replace all executable paths
and set PATH to include the installed Codex/mise tools. For a custom server config, add
STEER_CONFIG to EnvironmentVariables with its absolute filename.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.steer.native</string>
  <key>ProgramArguments</key><array>
    <string>/bin/sh</string><string>-c</string>
    <string>/absolute/path/to/steer quota --write; /absolute/path/to/steer presets tick</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>60</integer>
  <key>Umask</key><integer>63</integer>
</dict></plist>
```

Load it in one step with `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.steer.native.plist`.
LaunchAgents run while logged in; sleeping hosts collect on their next wake.

## Playbooks execution and verification

`steer presets tick --json` evaluates enabled built-ins and operator-defined Playbooks.
For custom TOML schedules, skill resolution and argv gates, see [playbooks.md](playbooks.md).
`steer presets tick --only evenings-back --dry-run --json`
checks that playbook without sending, sampling guards or changing scheduler state. `--only` still
respects its toggle and schedule; it does not force execution. Quiet human output is empty.

Weekly built-in Playbooks use the quiet-hours timezone and their selected schedule slot. A missed run
catches up later on the same local day. Host pressure runs each minute. Release updates (on by
default unless a choice is stored) run once per day after 09:00 UTC. Off-host watchdog remains independently configured and is never
run by this scheduler. Balance Deck remains in the catalog; Reading Mix is a separate opt-in.

Evenings Back, stale queue, Balance Deck and Reading Mix first run their public read-only
stats/preflight functions. Exit 10 means quiet and spends zero model tokens. Only actionable
results wake the configured local System orchestrator through verified HC delivery. No live,
verified agent means no send. Each wake requests at most one approval card and prohibits
changes before approval, including stash writes when run as a Playbook. Deterministic guards
run the existing host-pressure and update-check modules directly.

Slots are claimed transactionally before delivery; overlapping timer/server ticks cannot
repeat a run. Failed, busy or uncertain sends remain recorded until the next scheduled slot,
preventing duplicate approval requests. Playbooks and its Inspector show last run and status
from `routine_preset_runs` in desk.db. Review failures there and verify the configured terminal
is live. Toggle changes stay in the existing `routine_presets` row.
