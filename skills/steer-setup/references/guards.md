# Automatic guards

During the setup tour, open System → Playbooks. Host pressure watch starts off. Release updates starts on for an install that has never saved a choice for it; once you turn it off (or on), that stored choice wins. Their switches enable the server's built-in timers. The Off-host outage watchdog row reports local configuration and the age of the last accepted heartbeat. It is read-only because its independent timer and Worker must keep running when Steer is down. Configure it using [the watchdog guide](../../../edge/watchdog/README.md).

Host pressure watch samples once per minute using the standard library. Healthy checks use zero tokens. When the same signal breaches in two consecutive samples, the watch updates one living alert and queues a triage request for System. Notifications have a 30-minute cooldown. The alert and request include numeric metrics and up to three processes each by CPU and RSS, with PID and sanitized short process name. The watch asks System to report what it finds and seek approval before changing workloads. On macOS it sees only load and disk use today; its memory, swap, memory-pressure, thermal and per-process readings come from Linux `/proc` and `/sys`.

Set `runtime.host_pressure_profile` in the Steer config to `auto`, `laptop`, `workstation`, or `server`. Auto chooses laptop for battery/portable chassis, server for server/rack chassis, and workstation otherwise, including headless mini-PCs and macOS without Linux sensors. Missing sensors remain unavailable and cannot breach. Select the profile explicitly when auto does not match the host's duty. The Inspector shows the active profile and thresholds.

| Profile | RAM available | Swap used | Memory full PSI | Other triggers |
|---|---|---|---|---|
| laptop | below 20% | at least 50% |  | load above 0.85 per core; thermal limit/throttle |
| workstation | below 12% | at least 85% | above 20% | disk above 90%; thermal limit/throttle |
| server | below 8% | at least 90% | above 30% | disk above 92%; thermal limit/throttle |

Swap counts only with memory stall of at least 5% or available RAM at or below 1.5 times the profile's RAM threshold, capped at 25%. The available RAM check also works when PSI is unavailable.

For an independent cron or user timer, run once per minute:

```sh
steer host-pressure --wake --json
```

Inspect without delivery using `steer host-pressure --json`. Both `--send` and `--wake` update the `host-pressure` alert and request System triage. If Steer cannot queue triage, the card asks you to review the host. Leave the built-in toggle off when using an external timer. The private state file stores threshold history, numeric process counters and cooldown. A sample under a minute apart is ignored. A gap over three minutes resets continuity.

Agent tools and skills (`agent-currency`) starts off. It runs the read-only `steer doctor --phase agents` report at 09:00 UTC for the operator's account and what every account shares (it never reads another account; each one checks itself), sends one Action card only when a root step is needed, and otherwise leaves a note agents read on their next command. It never installs anything; see [operator-cli.md](operator-cli.md#what-version-each-agent-has-steer-doctor---phase-agents).

Release updates runs at 09:00 UTC through `steer update-check --send`, checks the trusted release source and sends at most one approval card per release: a card already sent for that repository, tag and commit, whether open, answered or expired, is never sent again, an open approval for any other target is folded away, and when the verified latest release is not newer than the install, open release approvals are withdrawn without a new card. A current install sends nothing, and a network or GitHub failure sends nothing and waits for the next day's check. It does not automatically wake System. An operator's release approval uses the existing update flow. The off-host watchdog sends outage pushes and never wakes System. Weekly presets keep their existing behavior, invoking their skill only after their zero-token preflight finds work.
