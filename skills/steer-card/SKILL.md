---
name: steer-card
description: "Create, update, fold, and inspect Steer cards cleanly via the shared `steer` CLI (`steer ask`, `steer notice`, `steer fold`, `steer breakdown`, `steer open`, `steer show`). Use whenever posting a decision card or FYI to Steer, responding to a 'Fix & resend' flag or pre-flight bounce, updating a living Alert, or consolidating duplicate open cards."
---

# Steer Card

Use the shared **`steer`** CLI instead of hand-assembling raw JSON drops. `steer` runs the exact Steer pre-flight and security checks locally before anything touches the gate.

## 1. Commands

### Decision or question card (`steer ask`)
```bash
steer ask \
  --subject "Teammate replies + tonight lane split" \
  --body "Pick how we split tonight and confirm both draft replies to unblock the team." \
  --context-file /tmp/ctx.md \
  --opt "A:Post both replies + split Settings & checkout PRs|Hand #408 back to her lane|rec" \
  --opt "B:Post both replies + Settings rooms first" \
  --topic "priority:sprint-split" \
  --parent PS12 \
  --link "ENG-214=https://linear.app/acme/issue/ENG-214" \
  --target-agent product-orchestrator \
  --send
```

### FYI / status update (`steer notice`)
Use `steer notice` (renders slim 1-tap `✓ Got it`) for status updates, shipped recaps, and non-blocking FYIs — **never** send status updates as `steer ask`.
```bash
steer notice \
  --subject "Wave C Phase 1 merged" \
  --body "All 5 PRs landed cleanly and production checks are green." \
  --context $'## Shipped\n- PR #410: New accounts always get a trial\n- PR #412: Settings shell unblocked' \
  --link "Settings=https://linear.app/acme/project/settings-revamp" \
  --topic "wave-c:status" \
  --send
```

### Silent fold (`steer fold`)
Consolidate superseded open unanswered cards into one active card with **zero** `"Folded into X"` clutter cards:
```bash
steer fold --codes CS208,CS209 --into CS212 --reason "Superseded by consolidated evening plan" --send
```

### Living Alert breakdown (`steer breakdown`)
Update an active Sentry/System Alert card **in place** without stacking a duplicate card:
```bash
steer breakdown OS10 \
  --body "Root cause isolated to nil trial payload on legacy signup; PR #412 in CI." \
  --context $'- Fix PR: https://github.com/example/app/pull/412\n- ETA: 15 min after merge' \
  --link "PR #412=https://github.com/example/app/pull/412" \
  --send
```

### Read-only lookup (`steer open` / `steer show`)
Inspect your own workspace's open or recent cards (workspace UIDs read their own `<snapshot_dir>/<workspace>/steer-cards.json` snapshot; cross-workspace reads are refused):
```bash
steer open
steer open --all --json
steer show PS14
```

## 2. Writing & Structure Rules (Pre-Flight Enforced)

1. **Subject:** Short plain-English headline or question the operator reads first (`<= 120` chars). Name the thing in words, never a bare ticket ID.
2. **Body (`<= 320` chars target, `2000` hard cap):** 2–3 crisp plain-English sentences. No bullet walls, no internal pane IDs (`t2`, `worker-6788`), no backtick confetti on normal words/numbers.
3. **Options (`--opt 'KEY:Label|detail|rec'`):**
   - Required (`>= 2` unique keys) for every multi-choice or open-ended (`how/which/what/where/who`) question.
   - Omit `--opt` **only** for genuine Yes/No questions (never for `"How should we split...?"` or prose `Option A / Option B`).
   - Every entry must have a valid unique `key` + non-empty `label` (any malformed or duplicate entry rejects the entire card with `invalid-options`).
4. **Rich scannable `context` (real newlines — never literal `\n` or a wall of text!):**
   - **Always pass real line breaks** via `--context-file /tmp/ctx.md` or bash `$'...\n...'` (NEVER double-quoted `"## Heading\n- item"`, which passes literal `\n` and bounces with `escaped-newlines-context`!).
   - `## Headings` must be `<= 160` chars; plain paragraph lines `<= 320` chars; bullet and `>` quote lines `<= 420` chars (URLs are normalized; fenced ```` ``` ```` code blocks are exempt).
   - Use **`## Headings`** to separate sections, **`- Key: Value`** bullets for structured facts, **`> quote`** blocks for ready-to-approve draft replies, and blank lines between sections.
5. **Project links & threads:**
   - **Always attach the Linear project link** via `--link "<Project Name>=https://linear.app/<org>/project/<slug>"` whenever a card references project tracks, milestones (`M1`, `M2`, ...), or Linear issues — so the operator can click straight through to project milestones (cards mentioning milestones + issues without a project link bounce with `missing-project-link`).
   - Set `--topic <slug>` (`topic_key`, `^[a-z0-9][a-z0-9:._-]{0,63}$`) for evolving topics so refreshes supersede cleanly without card clutter.
   - Set `--parent <CODE>` on follow-ups and `--closes <CODE>` when replacing a flagged card (`Fix & resend`).
   - Persistent Project PMs (`<workspace>-proj-<slug>`) pass `--target-agent <workspace>-proj-<slug>` and attach their project link so the reply routes straight back to the PM.
6. **Visuals:** Whenever a visual communicates faster than text (or the operator tapped `Show visual`), follow skill **`steer-visual`**, verify with `steer visual check` + `steer visual render` + `read_file`, and attach via `--attach`.

## 3. Hard Security Rules

- **Zero credentials or capability URLs:** Never include API keys, passwords, bearer tokens, `.env` values, raw or `%5C`-encoded backslashes in URLs, or `/v/<token>` capability URLs in any field.
- **Zero local filesystem paths:** Never put `/home/<user>/...`, `/Users/...`, or `~/.local/...` paths in cards or fold reasons.
- **Gates stay with the operator:** Spend, external messages/emails to people, deletions, publication, releases, and pricing always require explicit operator approval.
