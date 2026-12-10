# Automatic guards

During the setup tour, open System → Playbooks. Host pressure watch and Release updates start off. Their switches enable the server's built-in timers. The Off-host outage watchdog row reports local configuration and the age of the last accepted heartbeat. It is read-only because its independent timer and Worker must keep running when Steer is down. Configure it using [the watchdog guide](../../../edge/watchdog/README.md).

Host pressure watch samples once per minute using the standard library. Healthy checks use zero tokens. Only the same signal breaching in two consecutive samples wakes the local System agent. Wakes have a 30-minute cooldown. System receives numeric metrics and top-three RSS/CPU summaries with PID numbers only, never process names, arguments, or environments. The watch asks System to propose a fix and leaves process changes for approval.

Set `runtime.host_pressure_profile` in the Steer config to `auto`, `laptop`, `workstation`, or `server`. Auto chooses laptop for battery/portable chassis, server for server/rack chassis, and workstation otherwise, including headless mini-PCs and macOS without Linux sensors. Missing sensors remain unavailable and cannot breach. Select the profile explicitly when auto does not match the host's duty. The Inspector shows the active profile and thresholds.

| Profile | RAM available | Swap used | Memory full PSI | Other triggers |
|---|---|---|---|---|
| laptop | below 20% | above 50% | unavailable | load above 0.85 per core; thermal limit/throttle |
| workstation | below 12% | above 85% | above 20% | disk above 90%; thermal limit/throttle |
| server | below 8% | above 90% | above 30% | disk above 92%; thermal limit/throttle |

For an independent cron or user timer, run once per minute:

```sh
steer host-pressure --wake --json
```

Inspect without delivery using `steer host-pressure --json`. To send one living Alert instead of waking System, schedule `steer host-pressure --send --json`; it updates the `host-pressure` topic. Leave the built-in toggle off when using an external timer. The state file is private and contains numeric sample history, counters and cooldown only. A sample under a minute apart is ignored; a gap over three minutes resets continuity.

Release updates runs at 09:00 UTC through `steer update-check --send`, checks the trusted release source and sends at most one approval card per release. It does not automatically wake System. An operator's release approval uses the existing update flow. The off-host watchdog sends outage pushes and never wakes System. Weekly presets keep their existing behavior, invoking their skill only after their zero-token preflight finds work.
