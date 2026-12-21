---
name: curate-reading-mix
kind: routine
description: "Curate a calm local reading stash into Steer's Empty-deck mix from taste.md, sources.toml, and operator feed_votes."
---

# Curate Reading Mix

Fill Steer's Empty-deck reading stash (`~/.local/state/desk/feed_items.json`) with a small, calm stream of clean articles grounded in three plain local files — no cloud reader lock-in, no infinite feed, and zero custom Steer code.

## 1. Three Local Files

Keep all configuration in one operator-editable directory (default `~/.config/steer/reading/`):

1. **`taste.md`**: 5–10 plain-English bullets describing topics to surface, tone to prefer, and topics to skip.
2. **`sources.toml`**: two explicit source lists:
   - **Following** (`[pinned]`): trusted blogs, newsletters, and RSS/Atom feeds whose new posts qualify directly.
   - **Discovery** (`[discovery]`): aggregators or exploratory feeds screened strictly against `taste.md` before entering the stash.
3. **`~/.local/state/desk/feed_items.json`** (mode `0600`, `<= 4 MiB`, max `200` items): Steer's standard stash schema. Each entry has:
   - `id` (`^[a-z0-9][a-z0-9._-]{0,63}$`), `kind` (`"news"` or `"photo"`), `title` (`<= 200` chars), `source` (`<= 80` chars)
   - `url` (strictly `http://` or `https://`), `teaser` (`<= 360` chars), `body_md` (clean Markdown `<= 40,000` chars)
   - `published_at` (UTC ISO timestamp), `read_min` (`1..120`), `tags` (up to 12 short strings)

## 2. One-Time Archive Bootstrap

If `taste.md` or `sources.toml` does not exist yet:

1. Inspect any local reading exports the operator explicitly points to (OPML, Readwise/Pocket CSV, browser bookmarks, or personal reading notes).
2. Draft a concise initial `taste.md` (5–8 bullets) and starter `sources.toml` (`[pinned]` + `[discovery]`).
3. Propose the exact diff via one `steer ask` card before writing either file:

```bash
steer ask \
  --subject "Approve starter taste.md and sources.toml for Reading Mix" \
  --body "Drafted your initial reading taste profile and starter feed list from your archive. Approve to save both files and begin curating." \
  --context-file "$W/reading-bootstrap.md" \
  --opt "A:Approve and save both files|Write taste.md and sources.toml now|rec" \
  --opt "B:Approve with edits|I will steer which sources to keep" \
  --opt "C:Skip for now" \
  --topic "reading-mix:bootstrap" \
  --routine "curate-reading-mix" \
  --send
```

Never write `taste.md` or `sources.toml` from unreviewed inference without operator approval.

## 3. Three-Layer Recurring Flow

Run on a quiet schedule (or top up whenever unseen items drop below `5`):

1. **Zero-token fetch & clean extract:**
   - Run the built-in SSRF-safe stdlib preflight & fetcher first:
     ```bash
     python3 reading_mix_fetch.py --preflight   # exit 10 -> quiet (0 work); exit 0 -> refresh
     python3 reading_mix_fetch.py --json        # fetches sources.toml, extracts clean body_md, writes 0600 feed_items.json
     ```
   - Keep the same `--min-words` setting for preflight and fetch. The default is 300 cleaned words.
   - If eligible unseen count is already healthy (`>= 10`) and fresh (`< 12h`), `--preflight` exits `10` (`0` model tokens, `0` cards).
2. **Tiny-token curation:**
   - Read `taste.md` and recent votes from SQLite read-only:
     ```bash
     sqlite3 "file:$HOME/.local/state/desk/desk.db?mode=ro" \
       "SELECT item_id, kind, vote, note, reason, quality_flag, created_at FROM feed_votes WHERE vote <> 'seen' ORDER BY id DESC LIMIT 200;"
     ```
   - Score candidate headlines/teasers against `taste.md` and recent `up`/`down` signals. Pick concise, high-signal pieces (25–30 stories/day target when News weight is active; never pad with filler).
3. **Atomic stash write:**
   - Drop downvoted items, prune oldest seen items past `200`, validate every URL is `http://` or `https://` and every field fits the schema, and write `~/.local/state/desk/feed_items.json` atomically (`0600` temp file in the same directory + rename).
   - Stay silent on normal top-ups — do not send routine FYI cards just for refilling the stash.
   - A woken run that ends without a card still leaves a receipt: replace your role's `checkpoint.md`, keeping every field and setting Progress to the current time (ISO-8601 with a zone). Otherwise Steer reports that the Playbook left no receipt.

## 4. Feedback & Source Promotion

When reading `feed_votes`:

- Use each item's latest explicit vote. A `clear` cancels the previous vote and reason.
- Use topic and custom reasons as taste signals. The fetcher applies Hide to the followed source or discovery domain. Treat Too short as evidence when tuning `--min-words`. A `quality_flag` is feedback on article extraction only.
- **2× upvote promotion:** when a `[discovery]` source earns **2 or more thumbs-ups** with zero recent downvotes, propose promoting it to `[pinned]` via one `steer ask` card:

```bash
steer ask \
  --subject "Promote <source> from Discovery to Following?" \
  --body "You upvoted 2 articles from <source> this week. Move it to [pinned] in sources.toml so new posts qualify directly?" \
  --context $'## Signal\n- Source: <source>\n- Upvotes: 2\n- Target: [pinned] in sources.toml' \
  --opt "A:Promote to Following|Add to [pinned] in sources.toml|rec" \
  --opt "B:Keep in Discovery" \
  --topic "reading-mix:promote" \
  --routine "curate-reading-mix" \
  --send
```

Only edit `sources.toml` or `taste.md` after explicit approval. If the reading stash is ever empty, Steer's Empty-deck mix automatically falls back to Balance cards.
