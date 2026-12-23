---
name: steer-card
description: "Create, update, fold, ack and inspect Steer cards and read team priorities via the shared `steer` CLI. Use whenever posting a decision card, human action card, or FYI to Steer, reading open or parked Action cards locally or over read-only HTTPS, updating or clearing a Waiting item silently, responding to a 'Fix & resend' flag or pre-flight bounce, updating a living Alert, or consolidating duplicate open cards."
---

# Steer Card

This skill is the judgment; the syntax lives in the CLI:

- `steer --skill` prints the full manual, with an example of every verb and every pre-flight limit.
- `steer <verb> --help` lists one verb's flags; `steer schema --json` gives the command tree as data.
- `steer changelog --since <version>` says what changed; read it when a command prints a "steer note:" line (`notice` in `--json`).

For inbound replies, catch-up, nudges, Fix & resend, batches or rejections, read [references/replies.md](references/replies.md).

## 1. Which card

In the first five rows, first match wins.

| Verb | Use it when |
|---|---|
| No card | Routine progress, a check that passed, or a reversible choice within your authority: make it and move on. If a card is owed, `steer ack` or `steer done` it. |
| `steer alert` | A monitor found a problem: one living Alert per `--key`; `steer breakdown` updates it in place. |
| `steer action` | Only human hands can do it: a token, secret or webhook saved to a password manager, OAuth sign-in, dashboard, billing or DNS setting, `sudo`. |
| `steer ask` | The operator must decide or approve: 2–4 options or a genuine Yes/No. |
| `steer notice` | FYI: news they want, nothing to do. Never closes an owed card. |
| `steer reply` | You are blocked on an agent, not the operator: thread "Waiting on <agent>, not you" onto the open card. |
| `steer ack` | At kickoff and for progress, with `--until <time>`. |
| `steer done` | The work a dump or an answered decision asked for is finished: close it with `--proof`. |
| `steer fold` | Older open, unanswered cards are superseded by one active card. |
| `steer focus` | The workspace's goal or queue changed: `steer focus set`, and `steer focus clear` when work ends. |
| `steer priority --owner ops --json` | The operator's priority for your workspace (`ops` is its ID). Only they edit it. |
| `steer owed` | The owed list: what waits on the operator and what no agent has closed, with ages. Print it instead of hand-writing "Waiting on" lists. |
| `steer actions`, `steer open`, `steer show` | Read open cards, parked My Actions, or one card with its reply and delivery state. |
| `steer role promote` | The operator gave a lasting correction: propose it for your role.md; `--apply` it on A. |

- Nothing sends without `--send`; a bare run prints `NOT SENT` first. `steer reply` and `steer done` are the exceptions and send at once.
- Never fake A/B/C choices with `steer ask`. Never bury a required hands-on step in an ask or notice body or context: send a `steer action` with `--unblocks` and numbered `--step` items. Save for later parks it in My Actions.
- One topic shows one card: a follow-up `steer ask` or `steer action` with `--parent` (or the same `--topic`) takes the thread over. Fold what a new card supersedes; with `--closes`, say in one line what carries over and what drops, so no request vanishes.
- Use `steer deliveries --stuck --json` before claiming an agent got a reply.

## 2. Catch-up and status cards

**Freshness rule:** re-read live state (PRs, tracker, deadlines, prod health, latest acks, teammate pings) before any status card, and stamp `As of HH:MMZ`; drop or tag `unverified` anything you did not re-check.

Send **one** card (never one per item) on the workspace's `--topic`, using `--parent` for the request on an FYI or the prior catch-up on an ask, in this order:

1. **As of HH:MMZ · since last catch-up**: one line.
2. **On you**: each item in words, with what you need and your recommended choice. Teammate-owned waits never go here.
3. **Shipped / Moving vs plan**: outcomes against project, milestone and deadline; ticket and PR numbers only as secondary labels.
4. **Next / Watch**: what lands next, who else we wait on, what teammates raised and how we answered.

A decision on the operator → `steer ask` with A/B/C options (`rec` on the first), or the open decision's code. A hands-on step → `steer action`, or the open Action card's code. Nothing on them → `steer notice` whose body starts `Nothing needs you.` Parts 1–2 go in the body as two sentences; 3–4 in context under `## Shipped`, `## Moving`, `## Next`, `## Waiting on others`, each item in words, codes last. Attach a `steer-visual` **Status rollup** (required from four items).

## 3. Acks and closing

**Close rule:** Finish owed work with `steer done <CODE> --proof "<what shipped, where to check>"` or a follow-up ask/action with `--closes <CODE>`. A notice never closes it. For progress, use `steer ack <CODE> "<next step> by <time>" --until <time> --send`. A missed deadline triggers one nudge.

- **Plain English only (enforced):** 1–2 short sentences scannable on a phone. No SHAs, filenames, code syntax, test counts or lane/terminal ids.
  - *Bad:* `Lane 1 done (0b2bbbc, 97/97 tests, bare:true); starting Lane 2.`
  - *Good:* `Cleaned up desktop colors and card borders. Now fixing laptop sizes.`
- **While work, PRs, CI or lanes run:** keep it in Working and re-ack at milestones.
- **Closing:** only after promised work ships; SHAs/links are welcome in `--proof`. Refused while waiting on the operator or if `--proof` describes active work. Locking a plan or starting builds is never `steer done`. `steer ack ... --done` closes without evidence.
- Acknowledging a Thought Dump: add a five or six word `--title`.

## 4. Writing

1. **Subject:** a short plain-English headline or question the operator reads first. Name the thing in words, never a bare ticket id.
2. **Body:** two or three crisp sentences. Lists and sections belong in context; no internal pane ids, no backticks on normal words and numbers.
3. **Options:** the 2–4 things you will actually execute next, each with a unique key and a plain label. Omit options only for a genuine Yes/No. When you need open direction, ask one sharp question the operator can answer in a sentence. PR, deploy and release decisions add `steer ask --risk` (all 4 axes).
4. **Context:** `## Headings` for sections, `- Key: Value` bullets for facts, `> quote` blocks for ready-to-approve drafts, and fenced `copy` blocks for text the operator will copy in one tap. Line breaks and `$` amounts go in a context file or `$'...'`, never double quotes. Long detail goes in `--link` or `--attach`.
5. **Tracker links:** `--link` the project and each issue a card is about, follow-ups too, named in words, so the operator can tap through. A card about a Doc links the doc itself, its content in place as it will be presented; a project link is not the doc (`missing-doc-link`). Persistent Project PMs pass `--target-agent` with their own terminal name so replies route back.
6. **Visuals:** when a visual communicates faster than text, or the operator tapped `Show visual`, follow the `steer-visual` skill: check, render, look at the PNG, then `--attach`.

A pre-flight bounce names its rule. Fix the card and rerun, never work around the check.

## 5. Hard security rules

- **Zero credentials or capability URLs:** never include API keys, passwords, bearer tokens, env-file values, raw or encoded backslashes in URLs, or tokenized capability links.
- **Zero local filesystem paths:** never put a home-directory path or a private state path in cards or fold reasons.
- A Steer tap authorizes only the stated work. Spend, messages to other people, deletion, publication, releases, and pricing changes require a separate explicit human approval before execution.
- **Quiet hours never pause work:** Steer holds FYI pushes itself; never invent "hold until morning" queues.

Operator-only commands (remote lookups, an Action card's Done, `steer respond <CODE> 'text' [--remote]` to answer in an open card, not a `--parent` notice): `steer-setup` (`references/operator-cli.md`).
