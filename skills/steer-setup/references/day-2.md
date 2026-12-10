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

Schedule the write every 15 minutes using a user timer or LaunchAgent as below,
substituting the host-updates command. Enable the opt-in patch-check Playbook for
weekly review. Its preflight skips with zero tokens only when evidence is at most
30 minutes old, security updates and failed units are zero, and reboot is false.
Peer reachability never proves remote patch status. Choose one scheduler owner for
built-in presets; external runners with independent claims can duplicate wakes.

The opt-in agent-blocked guard samples verified local `hc ls --json` every minute.
It opens one living alert per pane after five sustained minutes in blocked/error,
and resolves on a known clear state. Missing/unknown observations do not resolve.
Set `runtime.agent_blocked_seconds` to 60..86400 to change the threshold. Sampling
gaps over three minutes restart the sustained timer. The guard spends zero tokens.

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

Copy-ready invocations after substituting marker paths and installing the script:

```sh
WATCH_STATE="$HOME/.local/state/desk/backup-age.active" python3 /absolute/path/to/watch-age.py backup-age "$HOME/.local/state/desk/backup-success" 86400
WATCH_STATE="$HOME/.local/state/desk/timer-overdue.active" python3 /absolute/path/to/watch-age.py timer-overdue "$HOME/.local/state/desk/reading-fetch-success" 43200
```

The second Watch alerts after two 12-hour periods without useful work. Update the
marker only after success; use separate keys/state files for additional jobs.
Run the Watch independently of the job it monitors. Linux timer inspection with
`systemctl --user show UNIT.timer -p LastTriggerUSec -p NextElapseUSecRealtime`
and macOS `launchctl print gui/$(id -u)/LABEL` establish trigger/exit evidence,
not successful useful work. Inspect the job's receipt too.

## Consistent SQLite backup and restore proof

From the installed release, run the bundled helper with an existing private output
directory whose ancestors are owner/root-owned and not group/world writable:

```sh
umask 077
mkdir -p "$HOME/.local/state/steer-backups"
python3 /absolute/path/to/sqlite_backup.py "$HOME/.local/state/desk/desk.db" "$HOME/.local/state/steer-backups/desk.db"
touch "$HOME/.local/state/desk/backup-success"
```

The helper uses `sqlite3.Connection.backup()`, verifies `PRAGMA integrity_check`,
and atomically publishes mode 0600. Never copy a live database and WAL separately.
Copy config, keys and attachments separately with private permissions and external
retention/encryption. Track capture, off-host pull, backup and restore timestamps
separately. A successful local backup does not prove off-host coverage or restore.
Restore into an isolated private directory, run integrity_check and inspect a known
card before recording a restore-success marker. Never overwrite a running deck.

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

Choose disk-backed private scratch for large tests/builds/browser profiles. Check
`findmnt -T PATH`, `df -h PATH`, `df -i PATH` and applicable quotas. Set TMPDIR only
for the heavy command. A tmpfs temp directory consumes memory even when disk has
space. Mount setup, quotas and cleanup policy remain outside Steer core.
