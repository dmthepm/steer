---
name: steer-card
description: "Create, update, fold, ack, and inspect Steer cards cleanly via the shared `steer` CLI (`steer ask`, `steer action`, `steer notice`, `steer fold`, `steer ack`, `steer breakdown`, `steer actions`, `steer open`, `steer show`, `steer done`). Use whenever posting a decision card, human action card, or FYI to Steer, reading open or parked Action cards locally or over read-only HTTPS, updating or clearing a Waiting item silently, responding to a 'Fix & resend' flag or pre-flight bounce, updating a living Alert, or consolidating duplicate open cards."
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

### Human action card (`steer action`)
Use `steer action` when a task genuinely requires human hands (creating an API token, approving an OAuth sign-in, updating a dashboard setting, or running a privileged `sudo` step). Action cards are **device-neutral** — never fake A/B/C choices with `steer ask` and never bury required human steps in a `steer notice`. The operator gets numbered steps in Detail, **Done** (notifies you to verify and resume), **Save for later** (parks into **My Actions** so the swipe deck still reaches All Clear), and **Reply**.
```bash
steer action \
  --subject "Create API token for issue tracker" \
  --unblocks "Lets agents inspect and resolve issues natively via MCP." \
  --hint "~60s" \
  --step "Open Custom Integrations settings" \
  --step "Create internal integration with required scopes" \
  --step "Store token in secret manager" \
  --link "Open dashboard|https://example.com/settings" \
  --context $'## Scopes\n```copy\nIssue & Event: Read & Write · Project: Read & Write · Release: Admin\n```' \
  --topic "ops:tracker-mcp-token" \
  --send
```
- **When to pick which primitive:** `steer ask` = operator decision or approval (`A/B/C` or `Yes/No`); `steer action` = human execution step (`Done` / `Save for later` / `Reply`, optional `--hint` like `~60s`, `sudo`, or `sentry.io`); `steer notice` = non-blocking FYI (`Got it`); `steer alert` = create/update/resolve a living Alert by key; `steer breakdown` = agent root-cause update on an existing living Alert.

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
steer fold --codes PS08,PS09 --into PS12 --reason "Superseded by consolidated evening plan" --send
```

### Silent Working ack (`steer ack`)
Update a **Working** row in place with a short live progress line (`<= 140` chars, no local paths or credentials) — **zero** new notice cards on the deck.
- **While work or worker lanes are running:** omit `--done` so the card stays visible in the operator's **Working** tab with your latest progress line (re-run `steer ack` as milestones advance).
- **Only when completely finished (and no follow-up card is coming):** add `--done` to clear it out of **Working** into **History**. Never pass `--done` on an initial `"On it / launched lane"` ack.
- When acknowledging a Thought Dump, add `--title "<5-6 word title>"` (`<= 80` chars) so Working, Detail, and Recent Activity show a crisp scannable title:
```bash
steer ack PS12 "Codex lane running: auth fix + 14 unit tests" --send
steer ack D12 "Adding --title to steer ack" --title "Agent-named Thought Dump titles" --send
# Only once the work is genuinely finished:
steer ack PS12 "Shipped and verified live" --done --send
```
Follow-up cards with `--parent <CODE>`, `--closes <CODE>`, or the same `--topic <slug>` also auto-clear matching Waiting rows automatically.

### Living Alert from any monitor (`steer alert`)
Create, update, or resolve one living Alert card per problem, keyed by a stable `--key source:id` (disk, backups, billing, store, ads, cron; any business). Re-running with the same key updates the card in place and never stacks duplicates; `--resolve` marks it resolved in place. Scheduling monitors is covered in the `steer-setup` skill (`references/alerts.md`).
```bash
steer alert --key backup:nightly --severity urgent --subject "Nightly backup failed" \
  --body "Last night's backup did not finish; restores fall back to two days ago." --metric age=26h --send
steer alert --key backup:nightly --resolve --send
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

### Read-only lookup (`steer actions` / `steer open` / `steer show`)
Inspect open cards, parked **My Actions**, or one card's full details (steps, Unblocks, links, and copyable commands). Local workspace UIDs read their own `<snapshot_dir>/<workspace>/steer-cards.json` snapshot; cross-workspace reads are refused. On a remote laptop, pass `--remote` (reads `~/.config/herdr-app/steer.json` + shared origin-keyed `herdr-steer` OS keyring or per-origin `0600` token file) or `--url https://... --token-file <0600-path>` — these lookups are strictly read-only:
```bash
steer actions
steer actions --remote
steer actions --url https://steer.example.ts.net --json
steer show PS14 --remote
steer open --all --json
```

### Operator-only: mark an Action card Done (`steer done`)
After the operator finishes an Action card's steps on their own machine (often from the Herdr `Open shell` handoff), `steer done <CODE>` clears it with optional proof text. Steer stores the proof in Activity and wakes the originating orchestrator once. It uses the same origin-bound custody as `steer actions --remote` (zero ambient `STEER_TOKEN`, zero proxies, zero redirects, bearer scrubbed from errors) and is refused for workspace agent accounts — agents never close the operator's cards.
- **Action cards only, enforced twice:** the CLI fetches `GET /api/item/<CODE>` first and refuses (non-zero exit, nothing posted) unless `kind == "action"` and `status == "open"`; the server also rejects `decision="done"` on Decision, FYI, and Alert cards with HTTP 400.
```bash
steer done A12 --remote --note "Rotated staging key; smoke tests green"
steer done A12 --url https://steer.example.ts.net --token-file <0600-path> --note-file proof.md
printf 'Rotated key\nSmoke tests: 14/14 green\n' | steer done A12 --remote --note-file - --json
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
   - Use **`## Headings`** to separate sections, **`- Key: Value`** bullets for structured facts, **`> quote`** blocks for ready-to-approve draft replies, fenced triple-backtick blocks (```` ```copy ````, ```` ```bash ````, ```` ```json ````, etc.) whenever giving the operator text/commands/snippets to copy in 1 tap (Steer renders a clean header bar with a 1-tap **Copy** button; `copy`/`text` fences wrap cleanly, code fences scroll horizontally), and blank lines between sections.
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
