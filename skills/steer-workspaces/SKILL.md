---
name: steer-workspaces
description: Design or evolve Steer-compatible Herdr workspaces, choose persistent agent roles and disposable lanes, isolate credentials, or retire stale terminals.
---

# Steer workspaces

Use after [steer-setup](../steer-setup/SKILL.md) establishes phone replies, or when the operator's work no longer fits their current spaces. The System agent owns workspace configuration and delivery health.

## Read the workflow before changing it

Ask what work repeats, which projects share decisions and credentials, and which tasks finish in one sitting. Inspect the current Steer workspace config, `hc ls`, Herdr spaces and tabs, and `steer doctor --all`. Record a compact mapping of workspace id, orchestrator name, active projects and credential scope. List stale or duplicate terminals before proposing changes.

Choose roles by lifetime and responsibility:

| Role | Keep it when | Owns |
|---|---|---|
| Workspace orchestrator | A continuing stream of related work needs one accountable agent | Operator decisions, project priorities, routing and delivery checks |
| Project PM | A project needs continuity across multiple tasks or days | Project context, accepted scope, handoffs and lane results |
| Recovery agent | One idle agent per account can take a bounded local recovery request | One attempt within ten minutes, then the operator handles any remaining blocker |
| Disposable lane | A bounded implementation or investigation has a clear finish | One task in its own checkout; reports evidence to its PM, then exits |

Start with one workspace for a shared workflow. Add a workspace when priorities, access or routing need a separate owner. A project alone does not require another Steer workspace. Agree on a mapping with the operator before moving live delivery targets.

## Keep Herdr names compatible

- Each Steer workspace has exactly one persistent orchestrator named `<ws>-orchestrator`, where `<ws>` is its lowercase workspace id. Keep the whole name within `hc`'s 32-character limit.
- Use one Herdr space per workspace, named with the workspace id. Its orchestrator tab has the exact delivery name; each workspace maps to a different terminal. Visible tab labels do not replace live `hc` names.
- Project PM tabs can use `<ws>-proj-<slug>`; disposable tabs can use `<ws>-lane-<task>`. Keep each name unique and short enough for `hc`. PMs and lanes report to the orchestrator; cards use the workspace default unless a deliberately live `--target-agent` is needed.
- Launch the orchestrator with a supported agent, for example `hc run --bg --name ops-orchestrator claude`. Check `hc ls` and the matching Steer config entry before sending a test card.
- **Keep disposable lanes thin (zero MCPs by default):** Give standing roles only the MCP servers they actively use, and launch disposable build, test, and review lanes with zero MCP servers by default (using each CLI's native opt-in flags, such as `--strict-mcp-config` or disabled-by-default MCP profiles, plus bounded test-worker concurrency). This keeps duplicate Node servers and credential daemons from piling up inside workspace memory caps on both macOS and Linux.
- Run `steer doctor --phase herdr` and `steer doctor --all`. Resolve any missing-terminal, process identity or delivery warnings; a missing target can queue phone replies even when the phone looks healthy.

Recommend one recovery agent per account; it is opt-in, set with `steer recovery set NAME` once the operator chooses it. Prefer a subscription on an independent provider. Keep it in the account it serves. A configured fallback can take a new episode if the primary is unavailable. Follow [setup](../steer-setup/references/day-2.md#blocked-agents-and-quota) to enable the guard and verify health.

## Keep Live > Teams current

The orchestrator owns its workspace's Pipeline Rails. Refresh focus on pickup, dispatch, queue changes, shipment and stalls. Each set replaces the whole entry; include all current running, queued and shipped titles. PMs and lanes report changes to their orchestrator so competing writers do not overwrite its queue.

```bash
steer focus set --headline "Release checkout" --summary "Verification underway" --running "Verify checkout|5m|Codex" --queued "Review rollout" --shipped "Prepare release" --jobs-cap 2 --dry-run --json
steer focus set --headline "Release checkout" --stalled "Waiting for capacity" --queued "Verify checkout" --send
steer focus show --json
steer focus clear --send
```

A workspace with a tracker can publish project rows from its own collector (a plain scheduled script works; no agent or gate hop): the rail then shows PRIORITY (the headline), TODAY, NOW (live terminals grouped by the `<ws>.ticket` label; `standing` roles apart, unlabeled lanes `untracked`), NEXT and BLOCKED, each with its as-of. On the workspace account, `--send` replaces the rows in its own export file (`focus-projects.json` beside its `runtime.routines` snapshot; the name is fixed) and never touches the headline; rows older than 2 h read stale, never zero.

```bash
steer focus projects --file rows.json --send --json   # or --file - to read stdin; --dry-run validates only
steer focus projects --clear --send
```

`rows.json` is `{"schema": "steer-focus-projects.v1", "source", "as_of", "unknown"?, "projects": [...]}`, up to 12 projects of `{"id", "name", "link"?, "as_of"?, "unknown"?, "today"?: {"merged", "proven"}, "next"?: {"name", "date"?, "percent"?}, "blockers"?: [{"id", "title", "link"?, "owner"?, "state"?}], "blockers_total"?, "tickets"?: ["ABC-12"]}`. `as_of` is ISO-8601 with a zone; `date` is `YYYY-MM-DD`; links are https. Merged and proven stay separate counts. Name a section you could not read (`today`, `next`, `blocked`) in `unknown` instead of sending zero (unknown wins over any value beside it, and an omitted `today` or blocker list reads "no data"), and send `[]` for a measured zero; `tickets` lists the issue ids your lanes carry so NOW can group them.

Use short human-readable titles with no credentials or local paths. Clear focus when the goal finishes or before retiring its owner. Workspace accounts derive ownership from their UID and omit `--owner`; only the operator can write another configured owner's focus. A gate send confirms dispatch; inspect show after the next inbox sync to confirm ingestion.

## Choose isolation deliberately

Single-user mode is a practical starting point for one trusted operator and agents with the same access. Keep secrets outside repositories, cards and transcripts, with restrictive file permissions. Separate git worktrees isolate concurrent code edits; they do not isolate credentials or OS access.

As untrusted input, multiple operators, production access or distinct credential scopes grow, use separate OS users and per-workspace credentials. Give each agent only its own secret set through scoped vault service accounts or per-workspace encrypted files. Prefer read-only scopes; require operator approval for writes with lasting effects. A shared vault login gives every agent that login's reach.

Before migrating to separate users, follow [topology](../steer-setup/references/topology.md) for shared CLI/skills and delivery configuration. Verify each agent's UID, supported executable and `hc` target with doctor. Never copy the operator's whole credential store into an agent account. Test an actual phone reply under the intended account before moving more work.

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
