# Role contract

A standing role is a job that outlives any one session: an orchestrator, a recovery agent, a merger, a keeper. The contract is two small files in one stable directory, one launch instruction, and an optional silent wake. Steer defines the files and checks them; Herdr owns the process.

## The directory

```
~/.config/steer/roles/<role>/
  role.md         who this role is (stable, about 40 lines)
  checkpoint.md   where the work stands (replaced in place)
```

`<role>` is the role ID and the exact `hc` terminal name: lowercase letters, digits and hyphens, 32 characters at most. Set `STEER_ROLES_DIR` to keep the directories somewhere else. Both files must be regular files owned by the account, not symlinks, not writable by anyone else, and under 64 KiB.

A field is a `- Name: value` line above the first `##` heading, or a `## Name` heading with its text underneath. Names are case-insensitive.

## role.md

No vendor instructions, no model names, no tool syntax: the same file serves any agent CLI.

```markdown
# shop-merger

- Role: shop-merger
- Workspace: shop
- Escalation owner: the operator, through a Steer Decision card
- Idle check: every 4 hours inside the work window
- Work window: weekdays 09:00-18:00
- Wake: check 15m, stall 60m, recover 15m, acked 30m

## Mandate
Take approved work from merged to verified in production.

## Authority limits
- No force pushes and no history rewrites.
- No production credentials, payments or account changes without a card.

## Definition of done
Merged, deployed, and checked against the live result with evidence recorded.
```

| Field | Required | Meaning |
| :--- | :--- | :--- |
| Role | yes | Must equal the directory name |
| Workspace | yes | A workspace id in the Steer config, exactly as written there |
| Mandate, Authority limits, Definition of done | yes | What the role is for, what it may not do, when a task is finished |
| Idle check | yes | How often the role looks for work when its queue is empty |
| Escalation owner | yes | Who decides when the role is stuck |
| Work window | no | `<days> HH:MM-HH:MM [zone]`. Days: `daily`, `weekdays`, `weekends`, or names and ranges (`mon-fri`, `mon,wed`). An end before the start runs past midnight. Without it the silent wake is off |
| Wake | no | Minutes for the ladder below; any part may be left out |

## checkpoint.md

One fixed filename. Never date it, never keep copies beside it. Write a temp file in the same directory and rename it over `checkpoint.md`, on progress, on handoff and before compaction.

```markdown
# Checkpoint: shop-merger

- Role: shop-merger
- Task: SHOP-212
- Last verified result: Export job merged and deployed
- Evidence: checks green on the merge; live export returned 1,204 rows
- Progress: 2027-03-02T15:40:00Z
- Next action: Run the refund dry run and compare totals
- Blocker: none
- Pause until: none
- Next check due: 2027-03-02T19:40:00Z
```

- **Progress** moves only when verified work moved. A heartbeat, a wake or a reread never advances it.
- **Task** is exactly `none` when the queue is empty. Then **Next check due** is the only deadline. Anything more, such as `none; standing by`, counts as unfinished work and gets the role woken; `steer doctor` warns about it.
- **Blocker** is the code of the open Steer card, in the role's own workspace, that it waits on. **Pause until** is a time. Either one stops the wake.
- Times are ISO-8601 with a zone.

## The launch instruction

Every start, reboot, context reload or approved model swap injects the same sentence, whatever the vendor:

> You are `<role>`. Read role.md, then checkpoint.md. Verify the last result before continuing the next action. Respect recorded blockers and authority limits.

When Steer knows the role directory (`steer doctor --phase roles`, a recovery request), the sentence names it: `Read role.md, then checkpoint.md, in ~/.config/steer/roles/<role>.`

A missing or mismatched handoff stops the launch with `Check <role> handoff`. Fix the files; do not launch around them.

## The doctor gate

```bash
steer doctor --phase roles
steer doctor --phase roles --json
```

| Check | Passes when |
| :--- | :--- |
| `roles` | The directory is yours, or does not exist yet (the contract is optional) |
| `role.<id>` | Both files are readable, complete, and name this role and a configured workspace |
| `role.<id>.wake` | A work window is set and the Blocked agents Playbook is on |
| `role.<id>.launch` | An hc-boot role with this name launches a supported agent CLI, or a live `hc` terminal carries the name. The JSON row holds the generated instruction in `prompt` |

A standing role Steer already knows (a workspace orchestrator, a recovery agent, an hc-boot role) without a directory is a warning, once you have set up at least one.

## The silent wake

The Blocked agents Playbook drives it, once a minute, for every role with a work window. No queue count is involved.

| Step | When | What happens |
| :--- | :--- | :--- |
| Check | Every 15 minutes inside the work window | Liveness and the checkpoint are read. Nothing is sent |
| Wake | 60 in-window minutes idle with no advance of Progress on unfinished work, or 60 past Next check due on an empty queue | One message to the live session: `You are <role>. Resume from ~/.config/steer/roles/<role>/checkpoint.md (role.md is beside it). Verify the next action or record when to check again.` It names the exact path (`$STEER_ROLES_DIR/<role>` when set) only to a session in this account; a wake through another account's gate says `checkpoint.md in your Steer role directory`. No toast, no push, no card. It is stored, so a restart never repeats it |
| Recover | 15 minutes after the wake with `checkpoint.md` untouched, or 30 minutes after it was rewritten without progress | The configured recovery agent is asked once, under the same hourly and daily limits as a blocked agent |
| Card | The recovery brought no progress within ten minutes and work is unfinished | One Decision card for the incident: Restart, or Pause until next shift. An open one is reused; progress closes it |

Skipped entirely: a role with an open Blocker card, a Pause until in the future, outside its work window, busy, down, or unknown to `hc`. When `hc` cannot list terminals, nothing is inferred and nothing is sent. An empty queue never gets a card: after one wake and one recovery request Steer waits for a new Next check due.

On the card, **Restart** asks the workspace orchestrator to start a fresh session from the two files with the launch instruction. **Pause until next shift** holds the ladder until the work window next opens.
