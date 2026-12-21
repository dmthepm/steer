---
name: product-council
kind: routine
description: "Weekly read-only council that looks for one thing to remove. Reads `desk_d.py product-council-stats --days 7` (0-token preflight exits 10 when the week has no operator dumps and no silent-wake failures), the week's commits and the dumps themselves, and sends a card ONLY when it can propose one concrete removal that needs approval. Most weeks it sends nothing."
---

# Product Council

A system gets heavy one reasonable addition at a time. Once a week this skill reads what the operator actually said, what actually shipped and which wakes actually failed, and asks one question: **what can we remove?** It ships as the opt-in **Product Council** Steer preset (System > Playbooks > Built-in playbooks, default Sunday evening).

The council guarantees zero cards. A week with nothing worth removing ends in silence, and that is a good result.

## 0. Zero-Token Preflight

```bash
python3 desk_d.py product-council-stats --days 7 --preflight
# exit 10 -> no operator dumps and no wake failures this week: stop (no model, no card, 0 tokens)
# exit 0  -> there is a week to read: the JSON on stdout feeds step 1
```

The command opens `desk.db` strictly read-only (`?mode=ro`) and prints:

- `dump_count`, `dumps_by_workspace` and `dumps[]` (newest first, at most 30): `code`, `owner`, `subject` (trimmed), `created_at`, and `parent` when the dump continues an earlier one.
- `wake_failures`: silent role wakes that brought no progress, and `wake_events` per role (`wake`, `recovery`, `failed`, `card`, `resumed`).
- `has_signal`: false when both are zero. Then stop: send nothing.

## 1. Read The Week

Read only. Change nothing in this step.

1. **Dumps.** Open the ones that matter with `steer show <CODE>`. Look for the same complaint twice, a feature the operator works around, a card type they keep dismissing, and anything they said they never use.
2. **Commits.** In each repository this workspace owns, run `git log --since="7 days ago" --stat --no-merges`. Look for work that kept patching the same surface, and for code added to support something no dump or card asked for.
3. **Wake failures.** A role that needed recovery, or a card, more than once this week has a mandate, a work window or a checkpoint habit that does not fit. Read its `role.md` and `checkpoint.md` before judging it.

## 2. Decide Whether There Is A Removal

Propose a removal only when **all** of these hold:

- It is one named thing: a Playbook, a card type, a role, a schedule, a setting, a file or a feature.
- The week's evidence points at it at least twice (two dumps, a dump and a wake failure, or repeated commits against it).
- Removing it is cheaper to live with than keeping it, and it can be put back.
- It needs the operator's approval. Anything you may remove on your own authority, remove through your normal work instead; do not send a card for it.

If any of these fails, **stop and send nothing**. Do not send a summary, a "nothing to remove" notice, a list of ideas or an addition dressed as a removal. A better week is not a card.

A woken run that ends without a card still leaves a receipt: replace your role's `checkpoint.md`, keeping every field and setting Progress to the current time (ISO-8601 with a zone). Otherwise Steer reports that the Playbook left no receipt.

## 3. One Removal Card

Write the context in a private temp dir that is always removed:

```bash
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
```

`"$W/removal.md"` holds, under 1,600 characters: `## What goes` (the one thing, in the operator's words), `## Evidence this week` (dump codes, commit subjects, wake counts), `## What changes for you`, and `## How to put it back`.

```bash
steer ask \
  --subject "Remove the Friday digest?" \
  --body "You dismissed it unread 3 weeks running and asked twice for fewer Friday cards. Nothing changes until you tap A." \
  --context-file "$W/removal.md" \
  --opt "A:Remove it|Turn it off and delete its schedule|rec" \
  --opt "B:Keep it|Do not ask about this one again" \
  --topic "product-council:weekly" \
  --send
```

Send at most one card per run, for the single strongest removal. Never one card per idea.

## 4. After Approval Only

- **A:** remove exactly what the card named, the way the card said, then send one short `steer notice` saying it is gone and how to restore it.
- **B:** do nothing, and do not propose the same removal again unless new evidence appears.

Never remove anything before the tap, never widen the removal past what the card named, and never edit the database directly.
