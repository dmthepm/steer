---
name: evenings-back
kind: routine
description: "Weekly read-only audit of phone pushes that rang after the operator's quiet-hours start. Reads `desk_d.py evening-stats --days 7` (0-token preflight exits 10 when nothing rang), finds which workspaces and card types broke the evening, renders one 390px `--steer-*` visual, and sends at most one Sunday decision card. Never changes settings or other agents without a 1-tap approval."
---

# Evenings Back

Steer's **Quiet FYIs** hold phone pushes in the evening; the cards still land on the deck at once. The scope is the operator's choice: `fyi` (the default) holds plain FYI notices only, so questions, approvals, actions and alerts still ring; `non_urgent` holds everything except urgent. Urgent always rings. This skill shows the operator, once a week, which evening pushes still got through and offers one calm fix. It ships as the **Evenings Back** built-in playbook (System › Playbooks › Built-in playbooks; weekly, default Sunday 5:30 PM in the quiet-hours timezone).

## 0. Zero-Token Preflight

```bash
python3 desk_d.py evening-stats --days 7 --preflight
# exit 10 -> no phone push rang inside the quiet window: stop (no model, no card, 0 tokens)
# exit 0  -> at least one did: the JSON on stdout feeds step 1
```

The command opens `desk.db` strictly read-only (`?mode=ro`). Its JSON carries `timezone`, `start_hour`, `end_hour` (the operator's live Quiet FYIs window), `scope`, `total_pushes`, `evening_pushes`, `evening_fyi_pushes`, `evening_urgent_pushes`, `quiet_held` and `by_workspace`. Counts are notification events, not devices. If `evening_pushes == 0`, stop: send nothing.

A woken run that ends without a card still leaves a receipt: replace your role's `checkpoint.md`, keeping every field and setting Progress to the current time (ISO-8601 with a zone). Otherwise Steer reports that the Playbook left no receipt.

Under `scope: non_urgent` only urgent pushes should ring after hours, so read `evening_urgent_pushes` per workspace: a workspace that rings urgent most evenings is overusing `urgent`, and that is the finding.

## 1. Read What Rang (Read-Only)

List the week's pushed events with their cards. Never open the database read-write:

```bash
python3 -I - <<'PY'
from contextlib import closing
from pathlib import Path
import json, os, sqlite3, time

state = Path(os.getenv("STEER_STATE_DIR", "").strip() or "~/.local/state/desk").expanduser()
uri = (state / "desk.db").absolute().as_uri() + "?mode=ro"
now = time.time()
with closing(sqlite3.connect(uri, uri=True)) as db:
    db.row_factory = sqlite3.Row
    for row in db.execute("""
        SELECT d.code, i.owner, i.kind, i.urgency, i.subject, MIN(COALESCE(d.pushed_at, d.created_at)) AS at
        FROM push_deliveries d LEFT JOIN items i ON i.code = d.code
        WHERE d.state = 'pushed' AND COALESCE(d.pushed_at, d.created_at) BETWEEN ? AND ?
        GROUP BY d.event_key ORDER BY at
    """, (now - 7 * 86400, now)):
        print(json.dumps(dict(row)))
PY
```

`at` is a Unix timestamp. Convert each to the stats `timezone` and keep only events whose local hour is inside the quiet window (`start_hour` up to `end_hour`, wrapping past midnight). Group them by workspace (`owner`), by kind (`question`, `approval`, `action`, `notice`) and by evening.

## 2. Diagnose in Three Lines

- **Who:** the workspace that rang most after the quiet start, with its count.
- **What:** the card kinds behind it. Non-urgent questions and status-style asks are the usual leak; a real urgent alert is not.
- **When:** the evenings and hours that were hit (for example "Tue and Thu, 8–9 PM").

**Send or stay quiet:** a push was avoidable if it could have waited until the window ended. None avoidable: send no card and leave the receipt. Otherwise the card names the workspace with the most avoidable pushes.

Never quote card text the operator has not already seen, and never guess at private reasons.

## 3. One 390px Visual

Follow skill **`steer-visual`**: one self-contained HTML or SVG file in a private temp dir, colours only from `var(--steer-*)` tokens, the headline is the conclusion (for example "Ops rang 4 of your 5 evenings"), bars per workspace or per evening with `tabular-nums` counts. Then:

```bash
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
# write "$W/evenings.html", then:
steer visual check "$W/evenings.html"
steer visual render "$W/evenings.html" --out "$W/evenings.png"
```

Inspect the rendered PNG yourself before attaching it. Skip the visual rather than ship one that fails the check.

## 4. One Sunday Decision Card

Send **one** `steer ask` per run on a stable topic, so next week's card supersedes this one:

```bash
steer ask \
  --subject "Ops rang 4 evenings this week" \
  --body "5 phone pushes landed after 6 PM. 4 were non-urgent Ops questions; 1 was a real alert." \
  --context-file "$W/evenings.md" \
  --attach "$W/evenings.png" \
  --opt "A:Hold Ops' non-urgent evening asks until morning|Ask Ops to queue them for 7 AM|rec" \
  --opt "B:Start quiet hours an hour earlier|I'll change it in Settings" \
  --opt "C:Evenings were fine, skip this week" \
  --topic "evenings-back:weekly" \
  --send
```

`"$W/evenings.md"` holds `## This week` (counts per workspace and kind) and `## Evenings hit` (one bullet per evening). Keep it under 1,600 characters. Nothing changes until the operator taps an option.

## 5. After Approval Only

- **A:** send the named workspace's orchestrator one plain request through your normal agent channel: send non-urgent evening updates as `steer notice` (Quiet FYIs keep them off the phone) and queue non-urgent questions until the quiet window ends. Under `non_urgent`, ask instead that `urgent` be kept for what cannot wait until the window ends. Then send a short `steer notice` confirming it went out.
- **B:** do nothing yourself. Quiet FYIs hours and scope are the operator's own setting in Steer (Settings › Quiet FYIs).
- **C:** do nothing.

Never edit Steer's database, quiet-hours preference, or another workspace's configuration directly.
