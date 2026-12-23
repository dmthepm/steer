---
name: catch-up
description: Roll up a workspace's open Steer cards, Pulse, quota, host vitals, alerts and Playbook outcomes when asked to catch up.
kind: routine
---

# Catch up

Give the operator one short account of what needs attention in the requested workspace. Use local Steer evidence only. Do not read unrelated workspaces or private agent transcripts.

1. Use the workspace the wake names, else the one your own orchestrator terminal serves. Ask only when neither resolves, before reading card bodies.
2. Read open cards with `python3 desk_d.py open-items --owner ops` and what agents still owe with `steer owed --workspace ops --json`, replacing `ops` with that workspace's configured id. Use `steer show CODE --json` for the specific cards that need context. Run commands from the installed Steer checkout; use its configured database, never a guessed path.
3. Read the current System snapshot through the existing authenticated Steer status surface. Review Pulse, quota freshness/auth state, host vitals and living alerts. If only local Python access is available, use `system_status.collect_snapshot` with the configured database. Inspect its signature first. Treat unavailable or stale sources as unknown; do not infer health from missing data.
4. Read `steer playbooks list --json` for custom run outcomes and the System Playbooks view for built-ins. Distinguish quiet checks, delivered wakes, errors and ambiguous or interrupted attempts. A wake is not proof the requested work shipped.
5. Lead with the decision or action that needs the operator now. Add concise evidence for blocked requests, urgent alerts and relevant quota/host limits. Include card codes and observation times. Omit healthy detail unless it changes the operator's next step.
6. Settle each Waiting item the wake lists before the rollup: finished and verified this turn -> `steer done CODE --proof "<what shipped, where to check>"`; carried on by a follow-up decision -> add it to that decision's `--closes` (10 codes at most, one kept for the catch-up request; close the rest with `steer done` or list them as still owed); still moving or waiting on someone -> leave it open and say why. Count an item settled only on its matching `closed_24h` entry in `steer owed --workspace ops --json`, or on its absence from `owed` when that output says `complete: true` and its `as_of` (the desk's snapshot time, not when you read it) is after the close was processed. If completeness or timing is unknown (`complete` false, `as_of` missing or older), report "settlement unconfirmed". Never close a card that waits on the operator, or on a wake or "On it" ack alone.
7. Send at most one card through the installed steer-card skill: a new decision is needed -> `steer ask`; only hands-on work is needed -> `steer action`; nothing new is needed -> `steer notice`. Asked in terminal chat -> reply there, no card. Link an FYI to the request with `--parent` and finish the request separately with `steer done` and proof. Do not send duplicate cards for existing alerts.

Close only what step 6 verified. Do not change settings, patch hosts, retry uncertain deliveries or run remediation. Finish when the operator has one readable rollup, or a direct explanation of the missing evidence.
