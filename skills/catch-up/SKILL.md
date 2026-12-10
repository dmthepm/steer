---
name: catch-up
description: Roll up a workspace's open Steer cards, Pulse, quota, host vitals, alerts and Playbook outcomes when asked to catch up.
kind: routine
---

# Catch up

Give the operator one short account of what needs attention in the requested workspace. Use local Steer evidence only. Do not read unrelated workspaces or private agent transcripts.

1. Identify the requested workspace from the wake or current orchestrator. If scope is unknown, ask before reading card bodies.
2. Read open cards with `python3 desk_d.py open-items --owner ops`, replacing `ops` with that workspace's configured id. Use `steer show CODE --json` for the specific cards that need context. Run commands from the installed Steer checkout; use its configured database, never a guessed path.
3. Read the current System snapshot through the existing authenticated Steer status surface. Review Pulse, quota freshness/auth state, host vitals and living alerts. If only local Python access is available, use `system_status.collect_snapshot` with the configured database. Inspect its signature first. Treat unavailable or stale sources as unknown; do not infer health from missing data.
4. Read `steer playbooks list --json` for custom run outcomes and the System Playbooks view for built-ins. Distinguish quiet checks, delivered wakes, errors and ambiguous or interrupted attempts. A wake is not proof the requested work shipped.
5. Lead with the decision or action that needs the operator now. Add concise evidence for blocked requests, urgent alerts and relevant quota/host limits. Include card codes and observation times. Omit healthy detail unless it changes the operator's next step.
6. Send at most one `steer notice` card through the installed steer-card skill. If an operator decision is required, use one `steer ask` card instead. For an interactive catch-up request, a direct reply may suffice. Do not send duplicate cards for existing alerts.

Do not close cards, change settings, patch hosts, retry uncertain deliveries or run remediation. Finish when the operator has one readable rollup, or a direct explanation of the missing evidence.
