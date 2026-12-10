# Reading Mix fetch schedule

Fetching sources is separate from the weekly taste-curation Playbook. Configure
sources.toml and taste.md as described in the [curation skill](../../curate-reading-mix/SKILL.md).
Run the fetcher once and inspect feed_items.json before enabling either schedule.
Replace executable paths with installed absolute paths. Both schedules are opt-in.

## Linux user timer

Save `~/.config/systemd/user/steer-reading-fetch.service`:

```ini
[Unit]
Description=Refresh Steer Reading Mix
[Service]
Type=oneshot
Environment=PATH=/usr/local/bin:/usr/bin:/bin
UMask=0077
ExecStart=/usr/bin/python3 /absolute/path/to/reading_mix_fetch.py --config-dir %h/.config/steer/reading --state-dir %h/.local/state/desk --json
ExecStartPost=/usr/bin/touch %h/.local/state/desk/reading-fetch-success
```

Save `~/.config/systemd/user/steer-reading-fetch.timer`:

```ini
[Unit]
Description=Refresh Reading Mix twice daily
[Timer]
OnCalendar=*-*-* 06,18:30:00
Persistent=true
[Install]
WantedBy=timers.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now steer-reading-fetch.timer
systemctl --user start steer-reading-fetch.service
journalctl --user -u steer-reading-fetch.service -n 20
```

## macOS LaunchAgent

Save a mode 0700 shell wrapper at the installed absolute path used below:

```sh
#!/bin/sh
umask 077
/usr/bin/python3 /absolute/path/to/reading_mix_fetch.py --config-dir "$HOME/.config/steer/reading" --state-dir "$HOME/.local/state/desk" --json || exit 1
touch "$HOME/.local/state/desk/reading-fetch-success"
```

Save `~/Library/LaunchAgents/local.steer.reading-fetch.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.steer.reading-fetch</string>
  <key>ProgramArguments</key><array><string>/absolute/path/to/reading-fetch-wrapper</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>43200</integer>
  <key>Umask</key><integer>63</integer>
</dict></plist>
```

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.steer.reading-fetch.plist
launchctl print gui/$(id -u)/local.steer.reading-fetch
```

LaunchAgents require login and resume after sleep. Inspect the last exit and stash
freshness. Add the [timer-overdue Watch](day-2.md) from an independent schedule;
fetch failure must leave the success marker untouched. A healthy timer does not
prove fresh articles. Avoid scheduling both recipes against the same stash.
