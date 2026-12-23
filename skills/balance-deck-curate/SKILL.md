---
name: balance-deck-curate
kind: routine
description: "Curate and refresh the Steer Balance Deck (the calm empty-state cards that help an operator step away from screens when the queue is clear). Reads thumbs-up/down votes and notes from SQLite balance_votes + current deck.json, drafts grounded replacement cards in the operator's real voice, and proposes the diff via a 1-tap `steer ask` approval card before writing deck.json."
---

# Balance Deck Curate

When Steer's decision queue hits zero, the Balance Deck shows one quiet, grounded card to help the operator switch back out of work mode and into real life. This skill teaches an agent how to curate that deck cleanly over time using the operator's own votes — **without ever guessing private details or overwriting `deck.json` without approval**.

## 0. Zero-Token Preflight (Built-in Playbook Contract)

This skill ships as the **Balance Deck Curator** built-in playbook (System › Playbooks › Built-in playbooks; weekly, default Sunday 6:00 PM in the operator's quiet-hours timezone). The runner always runs the read-only preflight first and only wakes a model when it exits `0`:

```bash
python3 desk_d.py balance-deck-stats --days 7 --preflight
# exit 10 -> quiet: no model, no card, 0 tokens
# exit 0  -> curate: JSON on stdout feeds step 2
```

The preflight opens `desk.db` strictly read-only (`?mode=ro`) and exits `10` only when **all** of these hold: `votes_7d == 0`, `visible_cards >= 12`, and `deck_age_days < 30` (a missing or invalid deck counts as stale). Its JSON carries `votes_7d`, `up_7d`, `down_7d`, `hidden_7d`, `hidden_total`, `total_cards`, `visible_cards`, `deck_age_days` and `needs_curate`. Run it yourself first when invoked by hand; if it exits `10`, stop.

A woken run that ends without a card still leaves a receipt: replace your role's `checkpoint.md`, keeping every field and setting Progress to the current time (ISO-8601 with a zone). Otherwise Steer reports that the Playbook left no receipt.

## 1. Read Current Deck & Vote Signals

Read both inputs before drafting anything:

1. **Current deck file:** `~/.local/state/desk/balance-deck/deck.json` (schema `balance-deck.v1`).
   - If the operator hasn't customized it yet, start from `balance-deck.starter.json`.
   - Every card has `{ "id": "<slug>", "text": "<1-2 crisp sentences>", "author": "<short attribution>" }` plus an optional `kicker`; the deck-level `pillar` names its theme.
2. **Vote log in SQLite (`desk.db`), read-only:**
   ```bash
   sqlite3 "file:$HOME/.local/state/desk/desk.db?mode=ro" \
     "SELECT card_id, vote, reason, note, pillar, created_at
      FROM balance_votes
      ORDER BY created_at DESC
      LIMIT 200;"
   ```
   - `vote = 'up'` means **"More like this"** — study the rhythm, length, concrete detail, and pillar.
   - `vote = 'down'` hides the card immediately and may carry a structured `reason` (`Too generic`, `Wrong tone`, `Not my season`) plus an optional free-text `note` from the operator.

## 2. Diagnose Before Drafting

Summarize the signal in 3–5 bullet points:
- **Keep & echo:** Which pillars and phrasings earned thumbs-ups?
- **Prune & retire:** Which cards were downvoted, and what pattern drove the downvotes (`Too generic`, `Wrong tone`, `Not my season`, or specific notes)?
- **Gaps:** Is the active (non-hidden) pool under 12 visible cards (the preflight line) or skewed toward one pillar?
- **How many:** one replacement per retired card, plus enough to reach 12 visible.

## 3. Writing Rules for Replacement Cards

1. **Concrete, never generic:** Replace vague self-help clichés with physical, real-world cues the operator can actually do in the next 10 minutes (putting the phone in another room, stepping outside, making tea, sitting on the floor to play, taking a slow walk).
2. **Short enough for one breath:** 1–2 sentences (`<= 220` chars target; hard cap `280` chars). Reads calmly on a 390px phone screen.
3. **Match the operator's voice & season:** Respect every `Not my season` and `Wrong tone` note. Never invent family names, quotes, or personal memories the operator did not explicitly supply in their notes or personal context files.
4. **Honest attribution:** Set `author` to a concise label (`"House note"`, `"Evening reminder"`, `"Sunday habit"`, or a verified quote author — never fabricate quotes).
5. **Valid schema (`balance-deck.v1`):**
   - `id`: unique lowercase slug (`^[a-z0-9][a-z0-9._-]{0,47}$`), never reusing an already-downvoted `card_id`.
   - `pillar`: short lowercase slug (`presence`, `family`, `craft`, `rest`, `nature`, `body`, `home`).
   - No credentials, no URLs, no control characters, no markdown soup.

## 4. Mandatory Approval Gate (Never Write `deck.json` Unasked)

Send **one** card per run: the proposed additions/removals as a **1-tap `steer ask` approval card** before modifying `~/.local/state/desk/balance-deck/deck.json`. Keep scratch files in a private temp dir that is always removed:

```bash
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
# write the diff to "$W/balance-deck-diff.md", then:
steer ask \
  --subject "Retire 2 hidden cards, add 2 like your thumbs-ups" \
  --body "Reviewed this week's Balance Deck votes. Retire 2 downvoted cards and add 2 grounded replacements matching your thumbs-ups." \
  --context-file "$W/balance-deck-diff.md" \
  --opt "A:Approve and write the deck|Write updated deck.json now|rec" \
  --opt "B:Approve with edits|I will steer which cards to keep" \
  --opt "C:Skip this week" \
  --topic "balance-deck:weekly-curate" \
  --send
```

Format `"$W/balance-deck-diff.md"` cleanly using `## Headings`, `- bullets`, and `> quote` blocks for each proposed card so the operator can read the exact phrasing on mobile before tapping **A**. Nothing changes until they do.

Only **after** receiving explicit approval (`A` or edited steer):
1. Validate the updated JSON against `balance_deck.parse_balance_catalog()` (schema `balance-deck.v1`, `<= 512 KiB`, unique IDs) and set the deck's `updated_at` to now (UTC ISO).
2. Write atomically (`0600`, temp file in the same directory + rename) to `~/.local/state/desk/balance-deck/deck.json`.
3. Send a brief `steer notice` confirming the new active card count.

## 5. Schedule

Turn the **Balance Deck Curator** playbook on or off, or move its slot, in Steer under System › Playbooks › Built-in playbooks. Steer stores the choice in `desk.db` `meta['routine_presets']` (`{"balance-deck-curate": {"enabled": true, "slot": "sun_1800", ...}}`); a routine runner reads that row, runs the preflight above, and invokes this skill only on exit `0`.

Without Steer's runner, the equivalent cron line is:

```cron
# Sunday 18:00: 0-token preflight; the skill runs only when the deck needs curating
0 18 * * 0 python3 /path/to/steer/desk_d.py balance-deck-stats --preflight >/dev/null && your-agent-runner --skill balance-deck-curate
```

If the preflight is quiet, stay completely quiet — never send an empty curation card.
