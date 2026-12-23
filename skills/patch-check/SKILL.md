---
name: patch-check
kind: routine
description: Review local patch evidence and request one maintenance decision when attention or fresh evidence is needed.
---

# Patch check

1. Run `steer host-updates --json` for current evidence. The built-in preflight uses the stored `boxes.json` sample when it is at most 30 minutes old, else it measures once without saving. It skips only when security updates and failed units are both zero and reboot is explicitly false.
2. Report missing, unsupported, stale or failed measurements as unknown. Scope is local patches; peer reachability does not measure remote updates. The command reads cached package-manager evidence without refreshing package indexes, so say when the index itself looks old.
3. On Debian or Ubuntu, add the patch policy to the evidence. Read only, without `sudo`:
   - Reboot age, if one is pending: `stat -c %y /var/run/reboot-required`
   - Automatic patching: `apt-config dump APT::Periodic::Unattended-Upgrade Unattended-Upgrade::Automatic-Reboot Unattended-Upgrade::Allowed-Origins`
   - Its timer: `systemctl is-enabled apt-daily-upgrade.timer`
   - Ubuntu Pro, only if `pro` is installed: from `pro status`, report `esm-infra`, `esm-apps` and `livepatch` as enabled, disabled or unknown, and nothing else it prints. Pro is optional: absent or not entitled is information, not a problem.
4. Nothing pending, failed or unknown: send no card. Otherwise send one `steer ask` approval card with the evidence and one recommendation, from the first match. List the rest in the same card.
   - Evidence unknown: repair collection first.
   - A failed unit: find its cause before patching.
   - Security updates or a pending reboot: patch, then reboot if needed, in the next quiet window.
   - Policy only: propose the setting change; no window needed.
5. Wait for approval. Never refresh package indexes, upgrade packages, reboot, change settings or close other cards during this review.
6. A woken run that ends without a card still leaves a receipt: replace your role's `checkpoint.md`, keeping every field and setting Progress to the current time (ISO-8601 with a zone). Otherwise Steer reports that the Playbook left no receipt.
