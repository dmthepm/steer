---
name: balance-deck-curate
description: "Curate and refresh the Steer Balance Deck (the calm empty-state cards that help an operator step away from screens when the queue is clear). Reads thumbs-up/down votes and notes from SQLite balance_votes + current deck.json, drafts grounded replacement cards in the operator's real voice, and proposes the diff via a 1-tap `steer ask` approval card before writing deck.json."
---

# Balance Deck Curate

When Steer's decision queue hits zero, the Balance Deck shows one quiet, grounded card to help the operator switch back out of work mode and into real life. This skill teaches an agent how to curate that deck cleanly over time using the operator's own votes — **without ever guessing private details or overwriting `deck.json` without approval**.

## 1. Read Current Deck & Vote Signals

Read both inputs before drafting anything:

1. **Current deck file:** `~/.local/state/desk/balance-deck/deck.json` (schema `balance-deck.v1`).
   - If the operator hasn't customized it yet, start from `balance-deck.starter.json`.
   - Every card has `{ "id": "<slug>", "pillar": "<pillar>", "text": "<1-2 crisp sentences>", "author": "<short attribution>" }`.
2. **Vote log in SQLite (`desk.db`):**
   ```sql
   SELECT card_id, vote, reason, note, voted_at
   FROM balance_votes
   ORDER BY voted_at DESC
   LIMIT 200;
   ```
   - `vote = 'up'` means **"More like this"** — study the rhythm, length, concrete detail, and pillar.
   - `vote = 'down'` hides the card immediately and may carry a structured `reason` (`Too generic`, `Wrong tone`, `Not my season`) plus an optional free-text `note` from the operator.

## 2. Diagnose Before Drafting

Summarize the signal in 3–5 bullet points:
- **Keep & echo:** Which pillars and phrasings earned thumbs-ups?
- **Prune & retire:** Which cards were downvoted, and what pattern drove the downvotes (`Too generic`, `Wrong tone`, `Not my season`, or specific notes)?
- **Gaps:** Is the active (non-hidden) pool running low (`< 10` visible cards) or skewed toward one pillar?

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

Always send the proposed additions/removals as a **1-tap `steer ask` approval card** before modifying `~/.local/state/desk/balance-deck/deck.json`:

```bash
steer ask \
  --subject "Balance Deck weekly refresh (4 new, 2 retired)" \
  --body "Reviewed this week's Balance Deck votes. Retire 2 downvoted cards and add 4 grounded replacements matching your thumbs-ups." \
  --context-file /tmp/balance-deck-diff.md \
  --opt "A:Approve all 4 replacements|Write updated deck.json now|rec" \
  --opt "B:Approve with edits|I will steer which cards to keep" \
  --opt "C:Skip this week" \
  --topic "balance-deck:weekly-curate" \
  --send
```

Format `/tmp/balance-deck-diff.md` cleanly using `## Headings`, `- bullets`, and `> quote` blocks for each proposed card so the operator can read the exact phrasing on mobile before tapping **A**.

Only **after** receiving explicit approval (`A` or edited steer):
1. Validate the updated JSON against `balance_deck.parse_balance_catalog()` (schema `balance-deck.v1`, `<= 128 KiB`, unique IDs).
2. Write atomically (`0600`, temp file + rename) to `~/.local/state/desk/balance-deck/deck.json`.
3. Send a brief `steer notice` confirming the new active card count.

## 5. Weekly Automation Recipe

Run once a week (for example Sunday evening when the operator is winding down) via `cron` or an `agent-cron` job:

```cron
# Every Sunday at 18:00 — review Balance Deck votes and propose a refresh if >= 2 downvotes or < 12 visible cards
0 18 * * 0 /usr/local/bin/your-agent-runner --skill balance-deck-curate --prompt "Check balance_votes since last week; if there are new downvotes or fewer than 12 active cards, draft a concise steer ask approval card. Otherwise stay quiet."
```

If there are zero new downvotes and the visible deck is healthy (`>= 12` active cards), stay completely quiet — do not spam empty curation cards.
