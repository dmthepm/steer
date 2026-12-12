---
name: steer-card
description: "Create, update, fold, ack, and inspect Steer cards cleanly via the shared `steer` CLI (`steer ask`, `steer action`, `steer notice`, `steer reply`, `steer fold`, `steer ack`, `steer done`, `steer owed`, `steer breakdown`, `steer actions`, `steer open`, `steer show`). Use whenever posting a decision card, human action card, or FYI to Steer, reading open or parked Action cards locally or over read-only HTTPS, updating or clearing a Waiting item silently, responding to a 'Fix & resend' flag or pre-flight bounce, updating a living Alert, or consolidating duplicate open cards."
---

# Steer Card

This skill is the judgment: which card to send and how to write it. The syntax lives in the CLI, so it cannot go stale:

- `steer --skill` prints the full manual, with an example of every verb and every pre-flight limit.
- `steer <verb> --help` lists one verb's flags; `steer schema --json` gives the command tree as data.
- `steer changelog --since <version>` says what changed. On the first run after Steer changes, the CLI prints one line starting "steer note:" (a `notice` field in `--json` output); read the changelog when you see it.

For inbound replies, catch-up, nudges, Fix & resend, batches or rejections, read [references/replies.md](references/replies.md).

## 1. Which card

| Verb | Use it when |
|---|---|
| `steer ask` | The operator must decide or approve: 2–4 options or a genuine Yes/No. |
| `steer action` | Only human hands can do it (token, OAuth sign-in, dashboard setting, `sudo`). |
| `steer notice` | Non-blocking FYI, status or shipped recap; never a question, never a close. |
| `steer reply` | You are blocked on an agent, not the operator: thread "Waiting on <agent>, not you" onto the open card. |
| `steer ack` | You picked up a card: update its Working row with live progress; add `--until <time>` for a wait. |
| `steer done` | The work a dump or an answered decision asked for is finished: close it with `--proof`. |
| `steer fold` | Older open, unanswered cards are superseded by one active card. |
| `steer alert` | A monitor found a problem: one living Alert per `--key`; `steer breakdown` updates it in place. |
| `steer focus` | The workspace's goal or queue changed: `steer focus set`, and `steer focus clear` when work ends. |
| `steer owed` | You need the owed list: what waits on the operator and what no agent has closed, with ages. |
| `steer actions`, `steer open`, `steer show` | Read open cards, parked My Actions, or one card with its reply and delivery state. |

- Nothing sends without `--send`; a bare run prints `NOT SENT` first. `steer reply` and `steer done` are the exceptions and send at once.
- Never fake A/B/C choices with `steer ask`, and never bury required human steps in a `steer notice`.
- Never send a status update as `steer ask` unless something in it needs the operator.
- One topic shows one card: a follow-up `steer ask` or `steer action` with `--parent` (or the same `--topic`) takes the thread over. Fold what a new card supersedes.
- Print `steer owed` at every checkpoint instead of hand-writing "Waiting on" lists. Queued Next in Team focus comes from it, and Shipped Today is only what was closed with `steer done`.
- Use `steer deliveries --stuck --json` before claiming an agent received a reply.

## 2. Catch-up and status cards

**Freshness rule:** re-read live state (PRs, tracker, deadlines, prod health, latest acks, teammate pings) before any status card, and stamp `As of HH:MMZ`; drop or tag `unverified` anything you did not re-check.

Send **one** card (never one per item) on the workspace's `--topic`, with `--parent` set to the previous catch-up, in this order:

1. **As of HH:MMZ · since last catch-up**: one line.
2. **On you**: each item in words, with what you need and your recommended choice. Teammate-owned waits never go here.
3. **Shipped / Moving vs plan**: outcomes against project, milestone and deadline; ticket and PR numbers only as secondary labels.
4. **Next / Watch**: what lands next, who else we wait on, what teammates raised and how we answered.

Anything on the operator → `steer ask` with A/B/C options (`rec` on the first), or link the existing decision cards by code. Nothing on them → `steer notice` whose body starts `Nothing needs you.` Parts 1–2 go in the body as two sentences; 3–4 in context under `## Shipped`, `## Moving`, `## Next`, `## Waiting on others`, each item in words, codes last. Attach a `steer-visual` **Status rollup** (required from four items).

## 3. Acks and closing

Ack as soon as you pick a card up: the operator's Working row shows `No update yet` until you do.

**Close rule:** every card the operator replied to ends with `steer done <CODE> --proof "<what shipped, where to check>"` or a card sent with `--closes <CODE>`. A notice never closes it, even with `--parent`. For a wait: `steer ack <CODE> "<next step> by <time>" --until <time> --send` (ISO, `2h`, `tomorrow 9am`, `Monday`); past it, the row reads late and you get one nudge.

- **Plain English only (enforced):** one or two short sentences someone can scan on a phone in a second. No commit hashes, source file names, code syntax, test ratios or lane and terminal ids.
  - *Bad:* `Lane 1 done (0b2bbbc, 97/97 tests, bare:true); starting Lane 2.`
  - *Good:* `Cleaned up desktop colors and card borders. Now fixing how it resizes on smaller laptop screens.`
- **While work or worker lanes are running:** re-ack as milestones advance; the row stays in Working.
- **Closing:** only when completely finished; commit ids and links are welcome in `--proof`, written once. A close is refused while the card still waits on the operator. `steer ack <CODE> "..." --done` closes with no evidence. Never close on an "On it" ack.
- Acknowledging a Thought Dump: add `--title` with a five or six word title.

## 4. Writing

1. **Subject:** a short plain-English headline or question the operator reads first. Name the thing in words, never a bare ticket id.
2. **Body:** two or three crisp sentences. Lists and sections belong in context; no internal pane ids, no backticks on normal words and numbers.
3. **Options:** the 2–4 things you will actually execute next, each with a unique key and a plain label. Omit options only for a genuine Yes/No. When you need open direction, ask one sharp question the operator can answer in a sentence.
4. **Context:** `## Headings` for sections, `- Key: Value` bullets for facts, `> quote` blocks for ready-to-approve drafts, and fenced `copy` blocks for text the operator will copy in one tap. Always pass real line breaks (a context file or bash `$'...'`), never a double-quoted string with a literal backslash-n. Long detail belongs in `--link` or `--attach`.
5. **Tracker links:** `--link` the project and each issue a card is about, follow-ups too, so the operator can tap through. Persistent Project PMs pass `--target-agent` with their own terminal name so the reply routes straight back.
6. **Visuals:** when a visual communicates faster than text, or the operator tapped `Show visual`, follow the `steer-visual` skill: `steer visual check`, `steer visual render`, look at the PNG, then `--attach`.

When pre-flight bounces a card, the message names the rule. The limits are listed in `steer --skill`; fix the card and rerun, never work around the check.

## 5. Hard security rules

- **Zero credentials or capability URLs:** never include API keys, passwords, bearer tokens, env-file values, raw or encoded backslashes in URLs, or tokenized capability links in any field.
- **Zero local filesystem paths:** never put a home-directory path or a private state path in cards or fold reasons.
- A Steer tap authorizes only the stated work. Spend, messages to other people, deletion, publication, releases, and pricing changes require a separate explicit human approval before execution.
- **Quiet hours never pause work:** Steer holds plain FYI phone pushes automatically during quiet hours; never pause overnight execution or invent manual "hold until morning" send queues.

Remote lookups and the operator's own Done on an Action card live in the `steer-setup` skill (`references/operator-cli.md`).
