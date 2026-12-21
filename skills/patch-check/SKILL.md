---
name: patch-check
kind: routine
description: Review local patch evidence and request one maintenance decision when attention or fresh evidence is needed.
---

# Patch check

1. Read `boxes.json` from the configured Steer state directory. The built-in preflight uses a maximum age of 30 minutes and skips only when local security updates and failed units are both zero and reboot is explicitly false.
2. Report missing, unsupported, stale or failed measurements as unknown. Scope is local patches; peer reachability does not measure remote updates. `steer host-updates --json` reads cached package-manager evidence without refreshing package indexes.
3. Send at most one `steer ask` approval card describing the evidence and a proposed maintenance window. For unknown evidence, ask to repair collection first.
4. Wait for approval. Never refresh package indexes, upgrade packages, reboot, change settings or close other cards during this review.
5. A woken run that ends without a card still leaves a receipt: replace your role's `checkpoint.md`, keeping every field and setting Progress to the current time (ISO-8601 with a zone). Otherwise Steer reports that the Playbook left no receipt.
