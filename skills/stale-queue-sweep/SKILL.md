---
name: stale-queue-sweep
kind: routine
description: "Weekly read-only sweep of Steer cards nobody has touched for 7+ days (open, snoozed, or waiting on an agent ack). Reads `desk_d.py stale-queue-stats --days 7` (0-token preflight exits 10 when nothing is clearable) and bundles every stale card into ONE 1-tap cleanup approval card. Never closes, folds or archives anything until the operator taps approve."
---

# Stale Queue Sweep

Cards that sit untouched for a week stop being decisions and start being noise. Once a week this skill gathers them into a single approval card so the operator can clear the lot with one tap, or keep them. It ships as the **Stale Queue Sweep** built-in playbook (System › Playbooks › Built-in playbooks; off by default, Monday 8:00 AM when enabled).

## 0. Zero-Token Preflight

```bash
python3 desk_d.py stale-queue-stats --days 7 --preflight
# exit 10 -> nothing to clear (none stale, or only saved My Actions): stop (no model, no card, 0 tokens)
# exit 0  -> clearable stale cards exist: the JSON on stdout feeds step 1
```

The command opens `desk.db` strictly read-only (`?mode=ro`). A card is stale when its last touch (`updated_at`, else `created_at`; for waiting cards the agent's last ack) is at least 7 days old. Living Alert cards are left to their incident watchers and never counted. `waiting` counts only the rows the live Working queue (and `steer owed`) lists as owed, by the same rules: a row resolved before the owed ledger began (`meta['owed_since']`) is not owed and never counted. The JSON carries:

- `stale_count`, `by_state` (`open`, `snoozed`, `waiting`) and `by_workspace`.
- `actionable_count` (what option A could clear) and `parked_count` (saved My Actions, kept); `stale_count` is their sum.
- `items[]` (oldest first, at most 50): `code`, `owner`, `kind`, `state`, `parked` (saved to My Actions), `subject` (trimmed) and `age_days`.

If `actionable_count == 0`, stop: send nothing. Saved My Actions alone never earn a card.

A woken run that ends without a card still leaves a receipt: replace your role's `checkpoint.md`, keeping every field and setting Progress to the current time (ISO-8601 with a zone). Otherwise Steer reports that the Playbook left no receipt.

## 1. Check Before You Bundle

For each item, confirm it is still what the stats say with `steer show <CODE>` (read-only). Drop anything that changed since the preflight ran. Keep `parked` My Actions in a separate "You saved these" group: the operator chose to keep them, so they are listed but not cleared by option A.

## 2. One Cleanup Approval Card

Write the context in a private temp dir that is always removed:

```bash
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
```

`"$W/stale.md"` lists the cards grouped by workspace under `## <Workspace>` headings, one bullet each: `CODE · subject · 12d`, then `## You saved these` for parked actions. Keep it under 1,600 characters; past that, show the 20 oldest and say how many more.

```bash
steer ask \
  --subject "Clear 6 cards untouched for 7+ days?" \
  --body "6 cards across 2 workspaces have sat a week or more with no update. Nothing changes until you tap A." \
  --context-file "$W/stale.md" \
  --opt "A:Clear all 6|Close them and tell each agent|rec" \
  --opt "B:Keep them|Ask again next week" \
  --opt "C:Let me pick|I'll reply with the codes to keep" \
  --topic "stale-queue:weekly" \
  --send
```

Send exactly one card per run, never one per stale item.

## 3. After Approval Only

- **A (clear all):** for every listed card that is not parked and still matches step 1:
  - `open` or `snoozed`: `python3 desk_d.py decide <CODE> hold "Cleared by the weekly stale sweep"`. The owning agent hears that the operator set it aside.
  - `waiting`: `steer ack <CODE> --done --owner <workspace> --send` clears it from Fleet › Agents (In flight) without a new card.
  Then send one short `steer notice` with the count cleared.
- **B:** do nothing. Next week's run asks again if they are still stale.
- **C:** wait for the operator's reply, then clear only the codes they did not ask to keep, exactly as in A.

Never delete rows, edit the database directly, or clear a card the operator did not approve.
