---
name: steer-card
description: "Create, update, fold, ack, and inspect Steer cards cleanly via the shared `steer` CLI (`steer ask`, `steer action`, `steer notice`, `steer reply`, `steer fold`, `steer ack`, `steer done`, `steer owed`, `steer breakdown`, `steer actions`, `steer open`, `steer show`). Use whenever posting a decision card, human action card, or FYI to Steer, reading open or parked Action cards locally or over read-only HTTPS, updating or clearing a Waiting item silently, responding to a 'Fix & resend' flag or pre-flight bounce, updating a living Alert, or consolidating duplicate open cards."
---

# Steer Card

Use the shared **`steer`** CLI for local pre-flight and security checks. On single-user multi-workspace installs, pass `--owner <workspace>` on cards and acks to route to that workspace. For inbound replies, catch-up, nudges, Fix & resend, batches or rejections, read [references/replies.md](references/replies.md).

## 1. Commands

| Verb | Use it when |
|---|---|
| `steer ask` | The operator must decide or approve: 2–4 options (`A/B/C`) or a genuine Yes/No. |
| `steer action` | Only human hands can do it (token, OAuth sign-in, dashboard setting, `sudo`): numbered steps, Done / Save for later. |
| `steer notice` | Non-blocking FYI, status or shipped recap (`Got it`); never a question. |
| `steer reply` | Blocked on an agent, not the operator? `steer reply <CODE> 'text' --waiting-on <agent>` threads "Waiting on <agent>, not you: ..." onto the open card; the parent stays open. |
| `steer ack` | You picked up a card: update its Working row in place with live progress. When finished, close it with `steer done <CODE> --proof "..."`. |
| `steer fold` | Older open, unanswered cards are superseded by one active card: fold them silently. |
| `steer alert` | A monitor found a problem: one living Alert per `--key`, updated or resolved in place. |

Every command validates locally and sends **only with `--send`**; without `--send`, `--dry-run` or `--out` it prints `NOT SENT — add --send` first. `steer reply` is the exception: it sends at once (preview with `--dry-run`), refuses unknown or closed codes, and is local only (`--remote` is refused; `ssh` to the desk host).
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
Never fake A/B/C choices with `steer ask` or bury required human steps in a `steer notice` (pre-flight bounces `action-as-notice`). The operator gets numbered steps, **Done** (notifies you to verify and resume), **Save for later** (parks into **My Actions**), and **Reply**; `--hint` is a short effort tag such as `~60s` or `sudo`.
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
### FYI / status update (`steer notice`)
Renders a slim 1-tap `✓ Got it`; **never** send a status update as `steer ask` unless something in it needs the operator (see the catch-up recipe below).
```bash
steer notice \
  --subject "Wave C Phase 1 merged" \
  --body "All 5 PRs landed cleanly and production checks are green." \
  --context $'## Shipped\n- PR #410: New accounts always get a trial\n- PR #412: Settings shell unblocked' \
  --link "Settings=https://linear.app/acme/project/settings-revamp" \
  --topic "wave-c:status" \
  --send
```
### Catch-up / status card recipe
**Freshness rule:** re-read live state (PRs, tracker, deadlines, prod health, latest acks, teammate pings) before any status card, and stamp `As of HH:MMZ`; drop or tag `unverified` anything you did not re-check.
Send **one** card (never one per item) on the workspace's `--topic` (`--parent` the previous catch-up), in this order:
1. **As of HH:MMZ · since last catch-up** — one line.
2. **On you** — each item in words: what you need + your recommended choice. Teammate-owned waits never go here.
3. **Shipped / Moving vs plan** — outcomes against project, milestone and deadline; ticket/PR numbers only as secondary labels.
4. **Next / Watch** — what lands next, who else we wait on, what teammates raised and how we answered.

Anything on the operator → `steer ask` with A/B/C options (`rec` on the first), or link the existing decision cards by code. Nothing on them → `steer notice` whose body starts `Nothing needs you.` Parts 1–2 go in the body; 3–4 in `context` under `## Shipped`, `## Moving`, `## Next`, `## Waiting on others`. Attach a `steer-visual` **Status rollup**.

### Team focus (`steer focus`)
Running Now comes from live Herdr panes; Queued Next lists what the workspace still owes (`steer owed`) ahead of any `--queued` entries, and Shipped Today is only what was closed today with `steer done <CODE> --proof`. Run `steer focus set --headline "Release checkout" --queued "Review rollout" --send` when the goal or queue changes. Add `--summary` or `--stalled` for context: hand-set text shows its age, dims after 2 h, and a `--stalled` reason is dropped after 4 h unless you set it again. Use `steer focus clear --send` when work ends and `steer focus show --json` to inspect saved focus. Workspace accounts omit `--owner`. Keep every field free of credentials and local paths.
### Silent fold (`steer fold`)
Consolidate superseded open unanswered cards into one active card with **zero** `"Folded into X"` clutter cards:
```bash
steer fold --codes PS8,PS9 --into PS12 --reason "Superseded by consolidated evening plan" --send
```

### Silent Working ack (`steer ack`)
Update a **Working** row in place with a short, plain-English progress line (`<= 140` chars, no local paths or credentials) — **zero** new cards. Ack as soon as you pick a card up: the operator's Working row shows `No update yet` until you do.
- **Plain English only (enforced by `steer ack`):** write 1–2 short, human-readable sentences someone can scan on their phone in a second. Never put git commit hashes (`0b2bbbc`), source filenames (`ui_helpers.js`), code syntax (`bare:true`, `<= 2`), test ratios (`97/97 tests`), or internal lane/terminal IDs (`Lane 1`, `t12b`) in an ack — `steer ack` rejects them.
  - *Bad:* `Lane 1 done (0b2bbbc, 97/97 tests, bare:true); starting Lane 2.`
  - *Good:* `Cleaned up desktop colors and card borders. Now fixing how it resizes on smaller laptop screens.`
- **While work or worker lanes are running:** omit `--done` so the row stays in **Working** with your latest line (re-run `steer ack` as milestones advance).
- **Owed until closed:** a thought dump or an answered decision stays in **Working**, with its age, until you close it. When completely finished run `steer done <CODE> --proof "<what shipped, where to check>"` (`<= 280` chars; commit ids and links are welcome; it sends at once). A close needs something owed: `--proof` and `--done` are both refused while the card still waits on the operator, and proof is also refused on a card nobody owes or one already closed. Proof is written once; a later ack never changes it. A workspace account gets `queued`; the item is closed when `steer owed` lists it under `closed_24h`. `steer ack ... --done` closes with no evidence. Never close on an initial `"On it"` ack.
- When acknowledging a Thought Dump, add `--title "<5-6 word title>"` (`<= 80` chars) so Working, Detail, and Recent Activity show a crisp scannable title:
```bash
steer ack PS12 "Fixing the sign-in redirect bug and verifying on staging." --send
steer ack D12 "Giving thought dumps cleaner titles in Activity." --title "Cleaner thought dump titles" --send
# Only once the work is genuinely finished:
steer done PS12 --proof "Sign-in redirect fixed in 0b2bbbc; verified on staging and live"
```
One topic shows one card: a follow-up `ask` or `action` with `--parent <CODE>` (or the same `--topic <slug>`) takes the thread over, replacing a parent that is still open and clearing an answered one from Working. A `notice` closes nothing unless it carries `--closes <CODE>`, and `--closes` counts as a close only for a code that is owed when the card is sent (an open card is replaced instead; a read FYI or an already closed item is left alone). An ack on a replaced code lands on the card that took over.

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

### Read-only lookup (`steer owed` / `steer actions` / `steer open` / `steer show`)
`steer owed` is the owed list: what waits on the operator, and every dump and answered decision no agent has closed, with ages, oldest first (`complete: false` means a list was cut and `truncated` names it). Print it at every checkpoint instead of hand-writing "Waiting on ..." lists. The others inspect open cards, parked **My Actions**, or one card or `D<n>` thought, including its reply, timestamp and delivery state. Use `steer deliveries --stuck --owner ops --limit 20 --json` for safe delivery diagnostics. Workspace UIDs read only their own workspace snapshot; cross-workspace reads are refused. Operator-only commands (`steer done --note`, remote `--remote` / `--url` / `--token-file` lookups) live in the `steer-setup` skill (`references/operator-cli.md`).
```bash
steer owed --workspace ops --json
steer actions
steer open --all --json
steer show PS14
```

## 2. Writing & Structure Rules (Pre-Flight Enforced)

1. **Subject:** Short plain-English headline or question the operator reads first (`<= 120` chars). Name the thing in words, never a bare ticket ID.
2. **Body (`<= 320` chars target, `2000` hard cap):** 2–3 crisp plain-English sentences. No bullet walls, no internal pane IDs (`t2`, `worker-6788`), no backtick confetti on normal words/numbers.
3. **Options (`--opt 'KEY:Label|detail|rec'`):**
   - Options are the 2–4 things you will actually execute next, each with a unique key and a plain label (omit `--opt` only for a genuine Yes/No; never prose `Option A / Option B`).
   - Re-check live state right before composing, and stamp `as of HH:MMZ` in the context so a stale card is obvious.
   - When you need open direction rather than a choice, send one sharp question the operator can answer in a sentence; open-ended `how/which/what should we` wording still needs `--opt`.
4. **Rich scannable `context` (real newlines — never literal `\n` or a wall of text!):**
   - **Budget:** keep context under `1,600` chars (longer cards draw free-text replies; the CLI tips) — `4,000` is a hard error. Move detail to `--link` or `--attach`.
   - **Always pass real line breaks** via `--context-file /tmp/ctx.md` or bash `$'...\n...'` (NEVER double-quoted `"## Heading\n- item"`, which passes literal `\n` and bounces with `escaped-newlines-context`!).
   - `## Headings` must be `<= 160` chars; plain paragraph lines `<= 320` chars; bullet and `>` quote lines `<= 420` chars (URLs are normalized; fenced ```` ``` ```` code blocks are exempt).
   - Use **`## Headings`** to separate sections, **`- Key: Value`** bullets for structured facts, **`> quote`** blocks for ready-to-approve draft replies, fenced triple-backtick blocks (```` ```copy ````, ```` ```bash ````, ```` ```json ````, etc.) whenever giving the operator text/commands/snippets to copy in 1 tap (Steer renders a clean header bar with a 1-tap **Copy** button; `copy`/`text` fences wrap cleanly, code fences scroll horizontally), and blank lines between sections.
   - **Fenced block size caps (pre-flight enforced):** always tag copy-ready emails, messages, or drafts with ```` ```copy ```` (or ```` ```text ````) — those are allowed up to `3,500` chars (within the `4,000`-char context hard cap). Code, JSON, and unlabeled ```` ``` ```` blocks cap at `1,200` chars; longer code/JSON bounces with `oversized-code-block` — link a PR or doc instead.
5. **Project links & threads:**
   - **Always attach the Linear project link** via `--link "<Project Name>=https://linear.app/<org>/project/<slug>"` whenever a card references project tracks, milestones (`M1`, `M2`, ...), or Linear issues — so the operator can click straight through to project milestones (cards mentioning milestones + issues without a project link bounce at the gate with `missing-project-link`; the CLI warns first).
   - Set `--topic <slug>` (`topic_key`, `^[a-z0-9][a-z0-9:._-]{0,63}$`) on root cards for evolving topics so refreshes supersede cleanly without card clutter.
   - Set `--parent <CODE>` on follow-ups and `--closes <CODE>` when replacing a flagged card (`Fix & resend`).
   - Persistent Project PMs (`<workspace>-proj-<slug>`) pass `--target-agent <workspace>-proj-<slug>` and attach their project link so the reply routes straight back to the PM.
6. **Visuals:** Whenever a visual communicates faster than text (or the operator tapped `Show visual`), follow skill **`steer-visual`**, verify with `steer visual check` + `steer visual render` + `read_file`, and attach via `--attach`.

## 3. Hard Security Rules

- **Zero credentials or capability URLs:** Never include API keys, passwords, bearer tokens, `.env` values, raw or `%5C`-encoded backslashes in URLs, or `/v/<token>` capability URLs in any field.
- **Zero local filesystem paths:** Never put `/home/<user>/...`, `/Users/...`, or `~/.local/...` paths in cards or fold reasons.
- A Steer tap authorizes only the stated work. Spend, messages to other people, deletion, publication, releases, and pricing changes require a separate explicit human approval before execution.
- **Quiet hours never pause work:** Steer holds plain FYI phone pushes automatically during quiet hours; never pause overnight execution or invent manual "hold until morning" send queues.
