# Day-2 reliability

Use these recipes after core setup. All schedules are opt-in and run as the operator.
Substitute installed absolute paths. Keep config and state outside checkouts at 0700;
files containing state, backup contents or keys must be 0600.

## Local OS updates

`steer host-updates --json` inspects local cached Debian/Ubuntu package evidence,
reboot-required and failed system units. `steer host-updates --write --json` atomically
merges the local row into boxes.json, preserving peers. It never refreshes package
indexes, upgrades or reboots. Cached package indexes can themselves be old; index
refresh policy belongs to the OS. Unsupported platforms report null measurements.

Enable the opt-in patch-check Playbook for weekly review. Its preflight uses a stored
sample at most 30 minutes old, else it measures once in memory and saves nothing. It
skips with zero tokens only when security updates and failed units are zero and reboot
is false. For the System view and `steer doctor`, also schedule the write every 15
minutes using a user timer or LaunchAgent as below, substituting the host-updates command.
Peer reachability never proves remote patch status. Choose one scheduler owner for
built-in Playbooks; external runners with independent claims can duplicate wakes.

## Blocked agents and quota

Recommend alerts plus one idle recovery agent; it is opt-in, so ask first.
Alerts only (no rescuer) and off (Blocked agents playbook left off) are the
alternatives. Once chosen and after `steer init`, name the rescuers with
`steer recovery set ops-recovery ops-fallback`: exact local `hc` terminal names,
in order. It replaces only `runtime.rescuers`, keeps every other config key,
refuses names that `hc` could read as an address (`t` followed by letters or
digits, such as `t1bb`), and refuses while a workspace retire or restore is
running or waits for recovery; a refused command changes nothing.
`steer recovery clear` empties the list for alerts only. Use a dedicated idle agent with an independent
provider if available. Restart the Steer user service to load the config,
turn on System → Playbooks → Blocked agents, and check the recovery-agent count
with `steer doctor --phase core`, which warns while no rescuer is set. On a multi-user
Linux install, set `runtime.local_app_roots` for tools installed outside the default
roots; a single-user install (every Mac) never checks install folders.

After five sustained minutes in blocked or error, Steer prefers a healthy rescuer
on a different provider in the same account. It requests one attempt with a
ten-minute window. Backups are candidates for future episodes. Steer skips rescue
for a configured rescuer, a repeat episode within an hour, or after three requests
per rescuer per hour or twelve requests per account in 24 hours. A provider counts
as unavailable only after a sign-out observed in the last 150 minutes, or when every
fresh account or pool it can use is exhausted in its current window; reset credits
keep a window usable. Stale accounts and older sign-outs count for nothing: a provider
with no fresh observation reads as unknown and ranks behind measured healthy ones. A clear
resolves quietly only when Steer verifies the rescued terminal itself, bound by
address and identity, or a same-name replacement terminal created after the
request was confirmed delivered; a failed or ambiguous send admits no replacement,
and list state alone never closes a rescue. An unavailable rescuer, an out-of-account agent listed by local
HC, or an expired attempt produces the operator's existing living alert. With
`runtime.rescuers` empty (alerts only), the playbook alerts the operator after the threshold.

Claude may stop once to offer auto-mode setup after auto mode blocks several actions. Suggest the
operator run `/auto-mode-setup` once, or turn the offer off for the whole account with
`"skillOverrides": {"auto-mode-setup": "off"}` in `~/.claude/settings.json`. Both are the
operator's choice; Steer never sets that key.

Use `runtime.agent_blocked_seconds` to adjust the 300-second threshold
(60–86400). Sampling gaps over three minutes restart the sustained timer, and
missing or unknown observations never count as a clear.

The server's quota watch runs independently of the Blocked agents playbook. It
uses the local collector caches and the existing Antigravity CLI probe. Each
pool and window gets a watch alert at 5% remaining, an urgent escalation below
1%, and an exhausted update at zero or a provider limit. Sign-out alerts go
directly to the operator when the provider reports authentication failure.
Updates reuse the same card, and a reset or recovery resolves it without a push,
including a reset first reported after it has already passed, or reported
without a usage reading before samples stop.

## Watch templates: backup-age and timer-overdue

Save this as an executable `watch-age.py`. It uses successful-work marker mtimes,
not invocation time. Run an independent timer every five minutes. Missing/future
markers are unknown and alert. The two Watch keys stay stable across recovery.

```python
#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys
import time

kind, marker, period = sys.argv[1:]
if kind not in ('backup-age', 'timer-overdue'):
    raise SystemExit('unknown watch')
limit = float(period) * (2 if kind == 'timer-overdue' else 1)
if limit <= 0:
    raise SystemExit('period must be positive seconds')
try:
    age = time.time() - Path(marker).stat().st_mtime
    healthy = 0 <= age <= limit
except OSError:
    healthy = False
args = ['/absolute/path/to/steer', 'alert', '--key', kind + ':local',
        '--subject', kind + ' needs attention', '--body',
        'Evidence is fresh.' if healthy else 'Evidence is missing or overdue. Inspect the job.',
        '--send']
# Avoid creating a resolved card before this Watch has observed a problem.
state = Path(os.environ['WATCH_STATE'])
if healthy:
    if not state.exists():
        raise SystemExit(0)
    args.append('--resolve')
subprocess.run(args, check=True, timeout=30)
if healthy:
    state.unlink(missing_ok=True)
else:
    state.touch(mode=0o600, exist_ok=True)
```

Install the script and replace the example paths below. Give the backup job and
its Watch the same `STEER_STATE_DIR` setting, including when both use the default.

```sh
state_dir="${STEER_STATE_DIR:-$HOME/.local/state/desk}"
WATCH_STATE="$state_dir/backup-age.active" python3 /absolute/path/to/watch-age.py backup-age "$state_dir/backup-success" 129600
WATCH_STATE="$HOME/.local/state/desk/timer-overdue.active" python3 /absolute/path/to/watch-age.py timer-overdue "$HOME/.local/state/desk/reading-fetch-success" 43200
```

The first Watch allows a daily backup 36 hours, so it does not trip while the next
backup is still running. The second alerts after two 12-hour periods without useful work. Update the
marker only after success; use separate keys/state files for additional jobs.
Run the Watch independently of the job it monitors. Linux timer inspection with
`systemctl --user show UNIT.timer -p LastTriggerUSec -p NextElapseUSecRealtime`
and macOS `launchctl print gui/$(id -u)/LABEL` establish trigger/exit evidence,
not successful useful work. Inspect the job's receipt too.

## Consistent SQLite backup and restore proof

Run the bundled helper from the installed release. Use a private output directory
whose ancestors are owner/root-owned and not group/world writable.

```sh
umask 077
state_dir="${STEER_STATE_DIR:-$HOME/.local/state/desk}"
backup_dir="$HOME/.local/state/steer-backups"
mkdir -p "$backup_dir" &&
stamp=$(date -u +%Y%m%dT%H%M%SZ) &&
python3 /absolute/path/to/sqlite_backup.py "$state_dir/desk.db" "$backup_dir/desk-$stamp.db" &&
touch "$state_dir/backup-success"
```

The helper uses `sqlite3.Connection.backup()`, verifies `PRAGMA integrity_check`,
and atomically publishes mode 0600. It refuses an existing destination. Only a
successful database backup updates the marker. Never copy a live database and WAL
separately.

This checklist covers the database, configuration, keys and media listed below.
The helper captures only the database. Copy the other files separately from the
state directory or their configured locations, preserving private permissions.

- The dated database snapshot from the helper
- The active configuration (`steer.config.json`)
- The deck token and push keys (`token` and `vapid.json`)
- Imported card rasters and diagrams (`media/`)
- User photos and their index (all of `photos/`, including `photos/index.json`)
- Uploaded attachments (`uploads/`)
- Any external media locations referenced by the active configuration or cards

Encrypt and retain the set off host. When that copy has finished, `touch "$state_dir/offsite-backup-success"`:
`steer restart-check --ready` reads it as the only proof of a second copy. Track capture, off-host pull, backup and
restore timestamps separately. Never overwrite a running deck.

1. Restore the set into an isolated private directory. Point media references at
   the restored copies so the test cannot read the originals.
2. Run `PRAGMA integrity_check` on the restored database and confirm it returns `ok`.
3. Open a known restored card and its visual. Open a restored photo from the photo
   library and check a restored attachment if present. Confirm the files display
   correctly before recording a restore-success marker.

## Native recovery, memory and scratch

Herdr owns session recovery. Use its supported keep/native-registration controls,
verify session registration with supported hc metadata, and perform an attended
recovery drill on a disposable kept agent. Restored screen text is not proof that
the original agent session resumed. Drain pending replies before retiring lanes.

The OS and Herdr own per-lane cgroup placement and OOM caps. On Linux, launch heavy
lanes in separate systemd scopes with operator-chosen MemoryHigh/MemoryMax; inspect
actual ControlGroup and effective limits. A standing role's OOM preference alone
cannot protect it when every agent shares one killable cgroup. Keep admission and
heavy-build serialization outside Steer core. Host pressure alerts are advisory.

An OOM drop-in (`ManagedOOMPreference=avoid` in
`~/.config/systemd/user/hc-hold-.service.d/10-oom.conf`) helps only when all three hold:

- `systemctl is-active systemd-oomd` prints `active`. A default Ubuntu Server does not
  install it.
- Heavy jobs run under their own memory caps. The setting is a preference, so the only
  candidate left can still be killed.
- Herdr was recreated after the change, with `hc server stop` then `hc server start`, or a
  reboot. `hc server restart` keeps the old unit. Stopping ends running programs, so
  drain agents first.

Choose disk-backed private scratch for large tests/builds/browser profiles. Check
`findmnt -T PATH`, `df -h PATH`, `df -i PATH` and applicable quotas. Set TMPDIR only
for the heavy command. A tmpfs temp directory consumes memory even when disk has
space. Mount setup, quotas and cleanup policy remain outside Steer core.
