# User Playbooks

Built-in Playbooks keep their own switches under System › Playbooks › Built-in playbooks. Custom Playbooks are opt-in, operator-owned TOML. Create `~/.config/steer` with mode 0700 and `playbooks.toml` with mode 0600. `STEER_PLAYBOOKS_PATH` can select another file. An absent file is healthy. Every ancestor must be safe and non-symlink; group/world writable files or directories are refused. Limits are 64 KiB and 32 entries.

A minimal six-line entry:

```toml
[playbooks.morning-brief]
title = "Morning brief"
schedule = "0 8 * * 1-5"
skill = "catch-up"
workspace = "ops"
enabled = true
```

Replace `ops` with a configured workspace id. Omit `workspace` to use `system_owner`, falling back to `local_owner`. The id is a lowercase slug up to 32 characters and cannot reuse a built-in id. Titles are printable single lines up to 80 characters. `skill` is a lowercase slug up to 64 characters, resolved only inside installed `~/.agents/skills` or bundled `skills`, never an arbitrary path. Missing skills appear in System and doctor.

Schedules have five fields: minute, hour, day of month, month, day of week. Use `*`, numeric values, comma lists, `*/N` or ascending ranges. Sunday is 0 or 7. Restricted day-of-month and weekday fields use cron's OR rule. Times use the operator's quiet-hours timezone. Spring DST gaps are skipped; repeated fall minutes are distinct UTC slots. Optional `catchup_minutes = 60` accepts 0 through 1440. Only the newest matching minute is considered; older missed runs are not replayed. With zero catch-up, only the current minute is eligible.

Other opt-in recipes:

```toml
[playbooks.architect-review]
title = "Review recent architecture"
schedule = "0 18 * * 1-5"
skill = "architect-review"
workspace = "ops"
enabled = false

[playbooks.promise-check]
title = "Check unfinished requests"
schedule = "0 19 * * *"
skill = "promise-check"
workspace = "ops"
enabled = true

[playbooks.catch-up]
title = "Catch up on open work"
schedule = "0 12 * * 1-5"
skill = "catch-up"
workspace = "ops"
enabled = true

[playbooks.quota-pace]
title = "Review quota pacing"
schedule = "0 9 * * 1-5"
skill = "quota-pace"
workspace = "ops"
enabled = false
```

`catch-up` and `promise-check` are bundled. Install your own `architect-review` and `quota-pace` skills before enabling those examples. Keep repository selection, review budget, trial expiry and quota reserve policy in those skills. Quota advice must never redeem credits or change paid accounts automatically.

An optional `preflight` is an argv array of 1–16 printable strings, each at most 1024 characters. Its first argument must be an existing absolute, non-symlink executable file owned by the operator or root, with no group/world write bits. Ancestors must also be safe. Use a dedicated read-only collector, never a shell interpreter or a command string. Steer invokes it with `shell=False`, a clean environment, closed stdin, discarded output and a 30-second timeout. Exit 10 means quiet skip; 0 means actionable; other exits/timeouts mean error. Output never enters the agent prompt. Preflights are trusted operator-installed code, not a sandbox.

Executing a preflight requires Linux's executable `/proc/self/fd` paths. A playbook with a preflight reports an error on hosts without that capability.

Validate before enabling:

```bash
steer playbooks list --json
steer playbooks check --json
steer playbooks tick --dry-run --only morning-brief --json
steer playbooks tick --json
```

All three subcommands accept `--only`, `--json` and `--dry-run`. List/check never execute preflights. A dry tick runs read-only preflights but neither claims nor wakes. The deck server's minute preset tick also evaluates custom Playbooks. External timers must use the same database. Run tick only as the operator.

Each attempt claims its monotonic UTC slot transactionally in `desk.db` before executing. Failed, interrupted and uncertain attempts are not retried in that slot. This prevents duplicate wakes at the cost of possibly missing work after a crash. Doctor and System expose receipts and configuration errors. Do not delete claims to replay a possibly delivered wake. A malformed custom file does not stop built-in presets.
