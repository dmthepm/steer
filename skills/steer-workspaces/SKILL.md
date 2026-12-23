---
name: steer-workspaces
description: Design or evolve Steer-compatible Herdr workspaces, choose persistent agent roles and disposable lanes, isolate credentials, or retire stale terminals.
---

# Steer workspaces

Use after [steer-setup](../steer-setup/SKILL.md) establishes phone replies, or when the operator's work no longer fits their current spaces. The System agent owns workspace configuration and delivery health.

## Read the workflow before changing it

Ask what work repeats, which projects share decisions and credentials, and which tasks finish in one sitting. Inspect the current Steer workspace config, `hc ls`, Herdr spaces and tabs, and `steer doctor --all`. Record a compact mapping of workspace id, orchestrator name, active projects and credential scope. List stale or duplicate terminals before proposing changes.

Pick the tier with three questions; stop at the first yes:

1. Will this duty outlive every current project, with no live role that owns it? **Standing role** (each workspace has one orchestrator).
2. Will one project need its context kept across several tasks or days? **Project PM**.
3. Is it one task with a clear finish? **Disposable lane**.

All no: start nothing; the agent you have does it.

| Role | Owns |
|---|---|
| Workspace orchestrator (standing) | Operator decisions, project priorities, routing and delivery checks |
| Project PM | Project context, accepted scope, handoffs and lane results |
| Recovery agent (standing) | One local recovery attempt within ten minutes, then the operator handles any remaining blocker |
| Disposable lane | One task in its own checkout; reports evidence to its PM, then exits |

**Close a session when its work is done.** Before starting more, run `steer sessions stale`: it lists sessions that look finished, with age, last activity, memory and owner, and changes nothing. Confirm with the owner, save the result, then close your own. Where a new behavior belongs (check, command, skill, or the OS): "The Rule" in Steer's `AGENTS.md`.

Start with one workspace for a shared workflow. Add a workspace when priorities, access or routing need a separate owner. A project alone does not require another Steer workspace. Agree on a mapping with the operator before moving live delivery targets.

## Keep Herdr names compatible

- Each Steer workspace has exactly one persistent orchestrator named `<ws>-orchestrator`, where `<ws>` is its lowercase workspace id. Keep the whole name within `hc`'s 32-character limit.
- Use one Herdr space per workspace, named with the workspace id. Its orchestrator tab has the exact delivery name; each workspace maps to a different terminal. Visible tab labels do not replace live `hc` names.
- Project PM tabs can use `<ws>-proj-<slug>`; disposable tabs can use `<ws>-lane-<task>`. Keep each name unique and short enough for `hc`. PMs and lanes report to the orchestrator; cards use the workspace default unless a deliberately live `--target-agent` is needed.
- Launch the orchestrator with a supported agent, for example `hc run --bg --name ops-orchestrator claude`. Check `hc ls` and the matching Steer config entry before sending a test card.
- **Keep disposable lanes thin (zero MCPs by default):** Give standing roles only the MCP servers they actively use, and launch disposable build, test, and review lanes with zero MCP servers by default (using each CLI's native opt-in flags, such as `--strict-mcp-config` or disabled-by-default MCP profiles, plus bounded test-worker concurrency).
- Run `steer doctor --phase herdr` and `steer doctor --all`. Resolve any missing-terminal, process identity or delivery warnings; a missing target can queue phone replies even when the phone looks healthy.

Recommend one recovery agent per account; it is opt-in, set with `steer recovery set NAME` once the operator chooses it. Prefer a subscription on an independent provider. A configured fallback can take a new episode if the primary is unavailable. Follow [setup](../steer-setup/references/day-2.md#blocked-agents-and-quota) to enable the guard and verify health.

## Live > Teams needs no upkeep

Live > Teams is drawn from evidence, never from a report. A team reads `waiting on you` while it has any open Decision or Action card, otherwise `down`, `stalled`, `working` or `quiet` from Herdr role state, and a dash when nothing fresh is known. The one priority line under a team is the operator's: they type it in Steer. No agent sets it, and no card should ask for it.

`steer focus` still records a workspace's goal and queue for `steer focus show` and the workspace snapshot; Live > Teams no longer draws it. If your workspace keeps one, the orchestrator owns it. Each set replaces the whole entry; PMs and lanes report changes to their orchestrator so competing writers do not overwrite its queue.

```bash
steer focus set --headline "Release checkout" --summary "Verification underway" --running "Verify checkout|5m|Codex" --queued "Review rollout" --shipped "Prepare release" --jobs-cap 2 --dry-run --json
steer focus set --headline "Release checkout" --stalled "Waiting for capacity" --queued "Verify checkout" --send
steer focus show --json
steer focus clear --send
```

A workspace with a tracker can publish project rows from its own collector (a plain scheduled script works; no agent or gate hop) for the same readers:

```bash
steer focus projects --file rows.json --send --json   # or --file - to read stdin; --dry-run validates only
steer focus projects --clear --send
```

`rows.json` is `{"schema": "steer-focus-projects.v1", "source", "as_of", "unknown"?, "projects": [...]}`, up to 12 projects of `{"id", "name", "link"?, "as_of"?, "unknown"?, "today"?: {"merged", "proven"}, "next"?: {"name", "date"?, "percent"?}, "blockers"?: [{"id", "title", "link"?, "owner"?, "state"?}], "blockers_total"?, "tickets"?: ["ABC-12"]}`. `as_of` is ISO-8601 with a zone; `date` is `YYYY-MM-DD`; links are https. Merged and proven stay separate counts. Name a section you could not read (`today`, `next`, `blocked`) in `unknown` instead of sending zero (unknown wins over any value beside it, and an omitted `today` or blocker list reads "no data"), and send `[]` for a measured zero; `tickets` lists the issue ids your lanes carry so NOW can group them.

Clear focus when the goal finishes or before retiring its owner. Workspace accounts derive ownership from their UID and omit `--owner`; only the operator can write another configured owner's focus. A gate send confirms dispatch; inspect show after the next inbox sync to confirm ingestion.

## Choose isolation deliberately

**Default: one Linux login, with one Herdr space and Steer workspace per business** (up to 20, no gate needed) when all agents share the same trust level. Agents share the login and can read each other's files; spaces and git worktrees separate work, not access.

**Exception: separate Linux logins**, when workspaces need OS-level walls: separate credential or production trust boundaries, untrusted agents, multiple operators, regulated or client data, or separate legal entities. More businesses alone is not a reason.

**Hard stop:** before creating any account, tell the operator that Steer does not ship a gate listener, so phone replies to other logins wait until they build and review one. They either do that first, or keep Steer inside the one login that needs it. Use the [login rubric](../steer-setup/references/topology.md#one-login-or-several) and its administrator recipe, then prove a real phone reply under that login before moving more work.

Either way, keep secrets out of repositories, cards and transcripts. Give each workspace its own scoped credentials, read-only where possible; require operator approval for writes with lasting effects. A shared vault login gives every agent its full reach. Never copy the operator's whole credential store into an agent account.

## Role contract

A standing role outlives its session, vendor and host reboot. Give each one a stable directory, `~/.config/steer/roles/<role>/` (named for its exact `hc` terminal), holding two files:

- `role.md`: about 40 lines, no vendor instructions. Role, Workspace, Mandate, Authority limits, Definition of done, Idle check, Escalation owner. An optional `Work window` turns the silent wake on.
- `checkpoint.md`: one fixed name, never dated, replaced atomically on progress, on handoff and before compaction. Task, Last verified result, Evidence, Progress, Next action, Blocker or Pause until, Next check due. A heartbeat never advances Progress.

Every start, reboot, context reload or approved model swap gets one instruction, whatever the vendor: "You are <role>. Read role.md, then checkpoint.md. Verify the last result before continuing the next action. Respect recorded blockers and authority limits." A missing or mismatched handoff stops the launch with "Check <role> handoff". Steer defines the files; Herdr owns the process.

`steer doctor --phase roles` checks each role's files, identity, wake schedule and launch binding, and passes quietly when no role directory exists. With a work window and the Blocked agents Playbook on, a role that sits alive and idle for 60 in-window minutes without progress gets one silent wake, then one recovery request, then at most one Decision card (never for an empty queue). On that card, A means restart the session with the instruction above. Templates and timings: [references/role-contract.md](references/role-contract.md).

When the operator gives a role a durable correction, propose it as a standing rule: `steer role promote <role> --rule "<rule>" --send` sends one plain 1-tap Decision (the rule on its front) and writes nothing. On A, run `steer role promote <role> --rule "<rule>" --apply --closes <CODE>`: the card carries the role.md digest it was proposed against, so every restart and reload starts from the rule.

## Evolve without losing replies

1. Add a workspace with `steer init --workspace studio:Studio:studio-orchestrator`. Init adds entries without replacing existing settings. Start its matching terminal, then confirm config and `hc ls` agree.
2. Sync `steer-card`, `steer-visual`, `steer-setup` and this skill from the same installed release into each agent's discovery directory. Refresh the shared read-only CLI/skills release on multi-user installs; `steer doctor --phase core` checks for drift.
3. Give the workspace a small real task. Send a card using the installed steer-card skill, answer on the Home Screen PWA, and confirm the intended orchestrator receives it through `hc`.
4. Before retiring a PM or lane, collect its result, preserve useful context in project files, and check open cards and pending deliveries for its explicit target. Keep that target alive until replies are handled or deliberately redirected.
5. To rename a workspace, add the new one, move its work, then remove the old one as below.

## Remove a workspace

Rare; agree it with the operator first. On the operator account:

```bash
steer workspace retire studio
steer workspace retire studio --apply
steer workspace restore studio
```

The first line is a dry run. It lists replies still owed, unfinished deliveries, open cards and living Alerts, the config change, and the alerts that stop (orchestrator down, bare-shell roles, blocked-agent alerts for `studio-*` terminals). It reads the config, database and Playbooks Steer serves, and blocks if it cannot read one. `--apply` refuses while a reply is owed, a delivery is unfinished or a Playbook runs there, naming each one. It then refuses new cards, answers and deliveries for the workspace in Steer's database, keeps the prior config under `retired-workspaces/` in the state dir, resolves the workspace's Alerts, and prints the undo. A failed or interrupted run is put back; the next retire or restore finishes the cleanup. Nothing is deleted: its cards, threads and History stay readable and become read-only. Restart Steer, verify the remaining mapping with `steer doctor --phase herdr` and `hc ls`, then close the workspace's terminals once their work is collected. `restore` puts the config back; restart again.

Finish when every active workspace has one live matching orchestrator, skills match the installed release, doctor has no unexplained warnings, and a phone reply reaches each changed workspace. Give the operator the final mapping and any remaining access decisions.
