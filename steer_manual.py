"""The Steer manual, command schema, changelog and once-per-change notice, all served from inside the CLI.

`steer --skill` prints the full manual: the hand-written reference below plus a command reference generated from
the live argument parser, so the manual cannot trail the commands. `steer schema` is the same tree as data.
`steer changelog --since <version>` reads the release notes shipped beside the CLI (release-notes.json), adding
commit subjects when the install is a git checkout. The CLI also stamps the last version each account saw in
that account's own state dir and says one line on the first run after a change. Stdlib only.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import secrets
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

SCHEMA_ID = "steer-cli-schema.v1"
NOTES_SCHEMA = "steer-release-notes.v1"
NOTES_FILENAME = "release-notes.json"
SEEN_FILENAME = "cli-seen.json"
UNRELEASED = "unreleased"
MAX_NOTES_BYTES = 256 * 1024
# The notice rides on commands an agent or the operator runs by hand, never on timer-driven collectors.
# `doctor` is not here on purpose: it is read-only, so it neither reads nor writes the stamp and never uses up a line.
NOTICE_VERBS = frozenset({
    "ask", "notice", "action", "reply", "fold", "ack", "done", "owed", "breakdown", "actions", "open", "show", "focus",
    "alert", "deliveries", "version", "visual", "schema", "changelog",
})
MAX_SEEN_BYTES = 4096
_VERSION_ARG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_NOTE_DIGEST_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_UNPRINTABLE_RE = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
_HERE = Path(__file__).resolve().parent

MANUAL = r"""# Steer manual

Printed by `steer --skill`. This text ships inside the CLI, so it always matches the commands this install can run.

- One verb's flags: `steer <verb> --help`.
- The whole command tree as data: `steer schema --json`, or one verb with `steer schema ask --json`.
- What changed: `steer changelog --since <version>`.

The `steer-card` skill holds the judgment calls (which card, how to write it). This manual holds the syntax.

## 1. Card verbs

| Verb | Sends |
|---|---|
| `steer ask` | A decision: 2-4 options (`A/B/C`) or a real Yes/No. |
| `steer action` | Steps only human hands can do: it appears on the deck with Done and Save for later, and Save for later parks it in My Actions. |
| `steer notice` | An FYI with one `Got it` tap. Never a question. |
| `steer reply` | A threaded "Waiting on <agent>, not you" status on an open card. |
| `steer respond` | Operator only: a Steer reply inside one open card, local or `--remote`. No new card. |
| `steer ack` | A progress line on a Working row. No new card. |
| `steer done` | Closes an owed dump or answered decision with proof. No new card. |
| `steer fold` | Nothing visible: folds superseded open cards into one active card. |
| `steer alert` | One living Alert per `--key`, updated or resolved in place. |
| `steer breakdown` | An update on an existing Alert card, in place. |

Every card verb validates locally and sends only with `--send`. Without `--send`, `--dry-run` or `--out` it prints `NOT SENT - add --send` first. `steer reply` and `steer respond` are the exceptions: they send at once (preview with `--dry-run`) and refuse unknown or closed codes; `steer reply` is local only. On single-user multi-workspace installs, pass `--owner <workspace>` on cards and acks.

### Decision (`steer ask`)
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
`--opt` is `KEY:Label|detail|rec`; `rec` marks the recommended option.

PR, deploy and release decisions add `--risk` (all four axes; comma-separated or repeatable). It writes a `## Risk` block at the top of context, which Steer draws as a 4-cell Risk Strip:
```bash
steer ask --subject "Merge the auth PR?" --body "Ready to merge." --context-file /tmp/ctx.md \
  --opt "A:Merge|rec" --opt "B:Hold" --risk "undo=easy,blast=team,prod=live,deps=few" --send
```
Axes: `undo=easy|hard|none`, `blast=local|team|public`, `prod=no|staging|live`, `deps=none|few|many`.

### Human action (`steer action`)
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
Hands-on human steps (a token or secret saved to a password manager, a webhook, a sign-in, a dashboard setting, `sudo`) always go in `steer action`, which appears on the deck: never bury them in a `steer ask` or `steer notice`; pre-flight warns when it sees one. `--hint` is a short effort tag such as `~60s` or `sudo`. Done notifies the sender; Save for later parks the card in My Actions.

### FYI (`steer notice`)
```bash
steer notice \
  --subject "Wave C Phase 1 merged" \
  --body "All 5 PRs landed cleanly and production checks are green." \
  --context $'## Shipped\n- PR #410: New accounts always get a trial\n- PR #412: Settings shell unblocked' \
  --link "Settings=https://linear.app/acme/project/settings-revamp" \
  --topic "wave-c:status" \
  --send
```

### Waiting on an agent (`steer reply`)
`steer reply <CODE> 'text' --waiting-on <agent>` threads the status onto the open card. The parent stays open.

### Answering inside a card as the operator (`steer respond`)
`steer respond <CODE> 'text'` (or `--file PATH`, `--file -`) is the operator's Steer reply on one open card of any kind, from the desk host or `--remote`: the card is answered in place and the reply goes to its agent, with no new card and no card-front limits (at most 4000 characters). It never picks an option or marks a card done. Workspace accounts are refused, as are closed or folded cards.

### Progress on a Working row, and closing it (`steer ack`, `steer done`)
```bash
steer ack PS12 "Fixing the sign-in redirect bug and verifying on staging." --until 2h --send
steer ack D12 "Giving thought dumps cleaner titles in Activity." --title "Cleaner thought dump titles" --until 45m --send
steer ack PS12 "Vendor signs the renewal tomorrow; checking back at 9am." --until "tomorrow 9am" --send
steer done PS12 --proof "Sign-in redirect fixed in 0b2bbbc; verified on staging and live"
```
The status is at most 140 characters. `--title` (at most 80) names a Thought Dump. A thought dump or an answered decision stays owed in Working, with its age, until an agent closes it. `steer done <CODE> --proof "..."` (at most 280 characters; commit ids and links are welcome) sends at once. A close needs something owed: `--proof` and `--done` are both refused while the card still waits on the operator, and proof is also refused on a card nobody owes or one already closed. Proof is written once; a later ack never changes it. A workspace account gets `queued`; the item is closed when `steer owed` lists it under `closed_24h`. `steer ack <CODE> "..." --done` closes with no evidence.

A wait is an ack with `--until <time>` (ISO, `2h`, `45m`, `5pm`, `tomorrow 9am`, `Monday`, `Monday 14:00`; local time, at most 30 days out). In the PWA, Working lists the row under Waiting until then and the pill reads `N working · M waiting` (Herdr Desktop lists it as an ordinary row for now). Each ack replaces the due time, so an ack without `--until` ends the wait. If the time passes with no new ack, close or taking-over card, the owner gets one automatic nudge and the PWA marks the row Late in its workspace; `steer owed` prints `waiting until` or `LATE`.

One topic shows one card: a follow-up `steer ask` or `steer action` with `--parent <CODE>` (or the same `--topic <slug>`) takes the thread over, replacing a parent that is still open and clearing an answered one from Working. A `steer notice` never closes owed work. Use `steer ack` with `--until` for kickoff and progress. Link an FYI with `--parent` and close finished work separately with proof. `--closes` counts as a close only for a code that is owed when the card is sent (an open card is replaced instead; a read FYI or an already closed item is left alone). An ack on a replaced code lands on the card that took over. A card sent on a follow-up dump (a dump whose parent is a dump) also replaces your earlier open card on the first dump, so one conversation never splits into two cards; pass `--keep-open` when both must stay.

### Silent fold (`steer fold`)
```bash
steer fold --codes PS8,PS9 --into PS12 --reason "Superseded by consolidated evening plan" --send
```

### Living Alert (`steer alert`, `steer breakdown`)
```bash
steer alert --key backup:nightly --severity urgent --subject "Nightly backup failed" \
  --body "Last night's backup did not finish; restores fall back to two days ago." --metric age=26h --send
steer alert --key backup:nightly --resolve --send
steer breakdown OS10 \
  --body "Root cause isolated to nil trial payload on legacy signup; PR #412 in CI." \
  --context $'- Fix PR: https://github.com/example/app/pull/412\n- ETA: 15 min after merge' \
  --link "PR #412=https://github.com/example/app/pull/412" \
  --send
```
Re-running `steer alert` with the same `--key source:id` updates the card in place.

### Team focus (`steer focus`)
`steer focus set --headline "Release checkout" --queued "Review rollout" --send` replaces the workspace's recorded goal and queue. `steer focus show --json` reads it back with what the workspace still owes (`steer owed`) and what it closed today with `steer done <CODE> --proof "..."`. Add `--summary` or `--stalled` for context: a `--stalled` reason is dropped after 4 h unless you set it again. `steer focus clear --send` ends it. Workspace accounts omit `--owner`. Live > Teams does not draw this record: it shows each team's live status and the one priority line the operator types in Steer.

### Standing rules (`steer role promote`)

```bash
steer role promote ops-builder --rule "Run the dry run before every deploy" --send
steer role promote ops-builder --rule "Run the dry run before every deploy" --apply --closes Q12
```

A durable correction becomes a standing rule of a role under the role contract. The first form checks the role reads clean and the rule is one new line (at most 240 characters) that keeps role.md within its line budget, then sends one plain Decision, "Remember this rule for <agent>?", with the rule on its front: A saves it as a standing rule, B applies it across the whole team instead, C keeps it to this once. The card shows no file name, digest or flag: the role, section, rule and the role.md digest it was proposed against travel as hidden card data, which the desk stores only when the card shows exactly that rule, agent and those choices, and which never reaches the deck. Nothing is written. On A, the second form checks that binding again, writes the rule under `--section` (default "Standing rules"; created at the end if absent), refuses if role.md changed since the card (`--expected-sha` is optional: the card carries its digest), and closes the card with proof.

### Lookups (`steer priority`, `steer owed`, `steer actions`, `steer open`, `steer show`, `steer deliveries`)
```bash
steer priority --owner ops --json
steer owed --workspace ops --json
steer actions
steer open --all --json
steer show PS14
steer deliveries --stuck --owner ops --limit 20 --json
```
`steer priority` shows active priorities. Use `--owner` for one workspace. The JSON `priorities` map holds text and set_at by workspace ID. Workspace accounts see only their own snapshot. Only the operator can change the line in Live > Teams. A priority grants no approval.

`steer owed` is the owed list: what waits on the operator, and every dump and answered decision no agent has closed, with ages, oldest first (`complete: false` means a list was cut and `truncated` names it). Workspace accounts read only their own workspace. Operator-only forms (the operator's Done on an Action card, `--remote`, `--url`, `--token-file`) are in the steer-setup skill.

## 2. Limits enforced before sending

| Field | Limit |
|---|---|
| Subject | 120 characters |
| Body | 320 target, 2,000 hard cap; 3 or more list lines bounce (`body-holds-sections`) |
| Context | 1,600 target, 4,000 hard error |
| `## Heading` line | 160 characters |
| Paragraph line | 320 characters |
| Bullet or `>` quote line | 420 characters |
| `copy` or `text` fenced block | 3,500 characters |
| Code, JSON or unlabeled fenced block | 1,200 characters (`oversized-code-block`) |
| `--topic` | `^[a-z0-9][a-z0-9:._-]{0,63}$` |
| Action steps | 12 steps, 220 characters each |
| `--unblocks` / `--hint` | 240 / 40 characters |
| Ack status / `--title` | 140 / 80 characters |
| Fold `--reason` | 240 characters |

Context needs real line breaks: pass `--context-file <path>` or bash `$'...\n...'`. A double-quoted `"## Heading\n- item"` passes a literal `\n` and bounces with `escaped-newlines-context`. Money goes in `--context-file` or single quotes too: inside double quotes the shell eats `$0`, `$1` and the rest, so `"$0.74"` prints as `bash.74` and `"$2.58"` as `.58`, and the card bounces with `shell-ate-dollars`. A bare `--link https://...` is labelled like its chip (`ENG-214`, `PR #12`); give `Label=https://...` to name it in words. A card that names milestones and issues without a project `--link` bounces with `missing-project-link`; a follow-up (`--parent`, or the same `--topic`) with no project link keeps its thread's project link, but issue links are always yours to add. A card whose subject or body names a Doc ("the doc", a Linear doc) bounces with `missing-doc-link` unless it links the document itself, such as a Linear `/document/` page: a project or pull request link is not the document. Required human steps inside a notice bounce with `action-as-notice`. Lists and section headings belong in context: a body with three or more list lines, or at least two labels or headings plus at least two list items, bounces with `body-holds-sections`. A catch-up with four or more items and no attached picture bounces with `catchup-needs-visual`. `steer ack` rejects commit hashes, source file names, code syntax, test ratios and lane or terminal ids.

## 3. Visuals

`steer visual theme` prints the active `--steer-*` tokens (`--css` or `--json`). `steer visual check <file>` lints a self-contained HTML or SVG file; `steer visual render <file> --out <png>` renders it at 390px @3x. Attach the PNG with `--attach`. The steer-visual skill has the design rules.

## 4. Staying current

- `steer version` prints this install's release tag or commit.
- The built-in Release updates Playbook checks Steer and any locally installed Herdr Desktop once a day after 09:00 UTC unless you turn it off. Each newer release gets its own approval card. A failed Desktop check leaves the Steer check unaffected. `steer update-check --json` checks by hand and never installs.
- `steer changelog --since <version>` lists what changed after that version. Add `--json` to parse it.
- On the first run after Steer changes, the CLI prints one line starting "steer note:" on stderr and adds a `notice` field to `--json` output. It says it once per account. What was said is remembered in your state dir, which must be yours alone: owned by you, writable by nobody else, and not reached through a link. Otherwise nothing is remembered and no line is said.
- `steer doctor --phase core --expect <check>` makes an optional capability required (repeatable): `quota.claude`, `quota.codex`, `host-updates.freshness`, `preset.<id>`, `playbook.<id>` or `route.<workspace>`. With any `--expect`, every enabled preset and Playbook is required too, and each is judged against its own schedule: it passes once a useful run covers its latest due time, warns with `"state": "awaiting"` until its first due run after it was set (or `"pending"` while that run is in flight), and fails when overdue, interrupted, failed, stale or absent. A collector neither expected nor present is skipped. An unknown check is refused. Doctor never runs, claims or repairs a job.
- `steer doctor --phase agents` is a read-only report of the agent CLIs and Steer skills this account has against the reviewed pins and this Steer's own skills. Add `--all` for every workspace account (a single-user install has only its own), and `--json` to parse. Exit 0 is clean; exit 1 is drift, or something it could not verify (`"verdict": "unverified"`). It never installs, repairs or runs a tool, and it leaves the "steer note:" line for your next command. A tool's version is read from its install path or package metadata; a pinned tool installed in a way that does not say its version is reported as not verified. With `--all`, another account is read only where the file mode bits open it to every account (access lists are not read); anything else is not verified. Check your own account without `--all`. The shared tool directory is always read on its own (`shared_tools`), so a current private copy on your PATH never hides a stale shared one. A shared tool or shared release counts as open only when its owner, its group and everyone else can each use it, all the way down from `/`. A pin entry with no version, a link that leads nowhere and a `SKILL.md` too large to read are not verified, never passed over.

### Removing a workspace (operator)

`steer workspace retire <id>` is a dry run: what the workspace still holds and what would stop. `--apply` refuses while a reply is owed, fences the workspace's new cards, answers and deliveries in Steer's database, keeps the prior config, resolves its Alerts and prints the undo, `steer workspace restore <id>`. Cards and History stay readable. Restart Steer after either. Details: the steer-workspaces skill.

Skills hold no version numbers and no home paths. If a skill and this manual disagree, the manual is right.
"""


# ---- Command tree (schema and generated reference) ----


def _json_default(value: Any) -> Any:
    return value if isinstance(value, (str, int, float, bool)) else None


def _option(action: argparse.Action) -> Optional[Dict[str, Any]]:
    if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction)) or action.help == argparse.SUPPRESS:
        return None
    out: Dict[str, Any] = {"name": action.dest, "help": (action.help or "").replace("%%", "%")}
    if action.option_strings:
        out["flags"] = list(action.option_strings)
        out["required"] = bool(action.required)
        out["takes_value"] = action.nargs != 0
        out["repeatable"] = isinstance(action, argparse._AppendAction)
    else:
        out["required"] = action.nargs not in ("?", "*")
        if action.nargs in ("*", "+"):
            out["repeatable"] = True
    if action.choices is not None:
        out["choices"] = [str(c) for c in action.choices]
    if action.type in (int, float):
        out["type"] = "integer" if action.type is int else "number"
    default = _json_default(action.default)
    if default not in (None, False, "") and action.default is not argparse.SUPPRESS:
        out["default"] = default
    return out


def command_node(parser: argparse.ArgumentParser, help_text: str = "") -> Dict[str, Any]:
    """One parser as data: its help, options, positionals, exclusive groups and subcommands."""
    node: Dict[str, Any] = {"help": help_text or parser.description or "", "options": [], "positionals": []}
    commands: Dict[str, Any] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {choice.dest: choice.help or "" for choice in action._choices_actions}
            for name, sub in action.choices.items():
                commands[name] = command_node(sub, helps.get(name, ""))
            continue
        item = _option(action)
        if item is not None:
            node["options" if action.option_strings else "positionals"].append(item)
    exclusive = [[a.option_strings[0] for a in group._group_actions if a.option_strings]
                 for group in parser._mutually_exclusive_groups]
    if any(exclusive):
        node["exclusive"] = [g for g in exclusive if g]
    if commands:
        node["commands"] = commands
    return node


def _resolve(tree: Dict[str, Any], path: Sequence[str]) -> Dict[str, Any]:
    node = tree
    for part in path:
        node = (node.get("commands") or {}).get(part)
        if node is None:
            raise ValueError(f"unknown command: steer {' '.join(path)}")
    return node


def _signature(item: Dict[str, Any]) -> str:
    if "flags" not in item:
        return f"<{item['name']}>"
    text = ", ".join(item["flags"])
    if item.get("takes_value"):
        text += " <" + ("|".join(item["choices"]) if item.get("choices") else "value") + ">"
    return text


def _node_lines(command: str, node: Dict[str, Any], *, markdown: bool) -> List[str]:
    tick = "`" if markdown else ""
    lines = [f"### {tick}{command}{tick}" if markdown else command]
    if node["help"]:
        lines.append(node["help"])
    if markdown and (node["positionals"] or node["options"]):
        lines.append("")
    for item in node["positionals"] + node["options"]:
        marks = [m for m, on in (("required", item.get("required") and "flags" in item),
                                 ("optional", not item.get("required") and "flags" not in item),
                                 ("repeatable", item.get("repeatable"))) if on]
        tail = (f" ({', '.join(marks)})" if marks else "") + (f": {item['help']}" if item["help"] else "")
        lines.append(f"- {tick}{_signature(item)}{tick}{tail}" if markdown else f"  {_signature(item)}{tail}")
    for group in node.get("exclusive") or []:
        lines.append(("- " if markdown else "  ") + "Use only one of: " + ", ".join(f"{tick}{f}{tick}" for f in group))
    for name, sub in (node.get("commands") or {}).items():
        if markdown:
            lines.append("")
        lines.extend(_node_lines(f"{command} {name}", sub, markdown=markdown))
    return lines


def manual_text(parser: argparse.ArgumentParser) -> str:
    tree = command_node(parser)
    lines = [MANUAL.rstrip("\n"), "", "## 5. Command reference (generated from this CLI)", ""]
    for name, node in tree["commands"].items():
        lines.extend(_node_lines(f"steer {name}", node, markdown=True))
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


class SkillAction(argparse.Action):
    """`steer --skill`: print the manual and exit 0, like --help."""

    def __init__(self, option_strings: Sequence[str], dest: str = argparse.SUPPRESS, **kwargs: Any) -> None:
        super().__init__(option_strings, dest=dest, default=argparse.SUPPRESS, nargs=0,
                         help=kwargs.get("help") or "Print the full Steer manual and exit")

    def __call__(self, parser: argparse.ArgumentParser, namespace: Any, values: Any, option_string: Optional[str] = None) -> None:
        sys.stdout.write(manual_text(parser))
        parser.exit(0)


def add_arguments(parser: argparse.ArgumentParser, sub: Any) -> None:
    """Wire `--skill`, `schema` and `changelog` into the top-level parser."""
    parser.add_argument("--skill", action=SkillAction)
    p_schema = sub.add_parser("schema", help="Print the command tree generated from this CLI's argument parser")
    p_schema.add_argument("path", nargs="*", help="Narrow to one command, e.g. ask or focus set")
    p_schema.add_argument("--json", action="store_true")
    p_log = sub.add_parser("changelog", help="List what changed in Steer after a version, from the shipped release notes")
    p_log.add_argument("--since", default=None, help="Release tag or commit you last saw (default: the latest releases)")
    p_log.add_argument("--limit", type=int, default=5, help="Maximum releases when --since is omitted or unknown, 1-50 (default 5)")
    p_log.add_argument("--json", action="store_true")


# ---- Release notes and changelog ----


def load_release_notes(root: Path = _HERE) -> List[Dict[str, Any]]:
    """Validated entries from release-notes.json, newest first ('unreleased' leads). [] when absent or malformed."""
    import steer_cli

    path = root / NOTES_FILENAME
    try:
        if path.is_symlink() or path.stat().st_size > MAX_NOTES_BYTES:
            return []
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(doc, dict) or doc.get("schema") != NOTES_SCHEMA or not isinstance(doc.get("releases"), list):
        return []
    out: List[Dict[str, Any]] = []
    for raw in doc["releases"]:
        if not isinstance(raw, dict):
            continue
        version = raw.get("version")
        if not isinstance(version, str) or not (version == UNRELEASED or steer_cli.release_semver(version)):
            continue
        highlights = [h.strip()[:240] for h in raw.get("highlights") or [] if isinstance(h, str) and h.strip()][:12]
        date = raw.get("date") if isinstance(raw.get("date"), str) and _DATE_RE.fullmatch(raw["date"]) else ""
        title = raw["title"].strip()[:160] if isinstance(raw.get("title"), str) else ""
        out.append({"version": version, "date": date, "title": title, "highlights": highlights})
    out.sort(key=lambda e: (e["version"] == UNRELEASED, steer_cli.release_semver(e["version"]) or (0, 0, 0)), reverse=True)
    return out


def _git(root: Path, runner: Callable[..., Any], *argv: str) -> Tuple[int, str]:
    try:
        proc = runner(["git", "-C", str(root), *argv], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return 127, ""
    return int(getattr(proc, "returncode", 1)), str(getattr(proc, "stdout", "") or "")


def changelog(since: Optional[str], *, limit: int = 5, root: Path = _HERE,
              runner: Callable[..., Any] = subprocess.run, current: Optional[str] = None) -> Dict[str, Any]:
    import steer_cli

    if since is not None and not _VERSION_ARG_RE.fullmatch(since):
        raise steer_cli.SteerError("--since must be a release tag or commit, e.g. v0.9.1")
    if not 1 <= limit <= 50:
        raise steer_cli.SteerError("--limit must be 1-50")
    current = steer_cli.installed_version(runner=runner) if current is None else current
    entries = load_release_notes(root)
    if steer_cli.release_semver(current) is not None:
        # An install exactly on a release tag has nothing unreleased.
        entries = [e for e in entries if e["version"] != UNRELEASED]
    commits: List[str] = []
    base = steer_cli.release_semver(since) if since else None
    since_known: Optional[bool] = None if since is None else base is not None
    if since is not None and (root / ".git").exists():
        if base is None:
            rc, out = _git(root, runner, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", since)
            base = steer_cli.release_semver(out.strip()) if rc == 0 else None
            since_known = base is not None
        rc, out = _git(root, runner, "log", "--no-merges", "--format=%s", "-n", "60", f"{since}..HEAD")
        if rc == 0:
            commits = [re.sub(r"[\x00-\x1f\x7f]", " ", line).strip()[:160] for line in out.splitlines() if line.strip()]
            since_known = True if since_known is None else since_known
    if base is not None:
        releases = [e for e in entries if e["version"] == UNRELEASED or steer_cli.release_semver(e["version"]) > base]
    else:
        releases = entries[:limit]
    return {"ok": True, "current_version": current, "since": since, "since_known": since_known,
            "releases": releases, "commits": commits,
            "source": NOTES_FILENAME + (" + git log" if commits else "") if entries or commits else "none"}


def run(args: argparse.Namespace, build_parser: Callable[[], argparse.ArgumentParser],
        *, runner: Callable[..., Any] = subprocess.run) -> Dict[str, Any]:
    import steer_cli

    if args.cmd == "changelog":
        return changelog(args.since, limit=args.limit, runner=runner)
    tree = command_node(build_parser())
    try:
        node = _resolve(tree, args.path)
    except ValueError as exc:
        raise steer_cli.SteerError(str(exc)) from None
    return {"ok": True, "schema": SCHEMA_ID, "version": steer_cli.installed_version(runner=runner),
            "command": " ".join(["steer", *args.path]), **node}


def print_human(cmd: str, res: Dict[str, Any]) -> None:
    if cmd == "schema":
        print("\n".join(_node_lines(res["command"], res, markdown=False)))
        return
    if res["since"]:
        print(f"Steer changes since {res['since']} (now {res['current_version']})")
        if res["since_known"] is False:
            print(f"  {res['since']} is not a version this copy can place; showing the latest releases instead.")
    else:
        print(f"Steer {res['current_version']}: latest releases")
    for entry in res["releases"]:
        print(" · ".join(p for p in (entry["version"], entry["date"], entry["title"]) if p))
        for line in entry["highlights"]:
            print(f"  - {line}")
    if res["commits"]:
        print(f"Commits since {res['since']}:")
        for subject in res["commits"]:
            print(f"  - {subject}")
    if not res["releases"] and not res["commits"]:
        print("No recorded changes.")


# ---- Last version each account saw, and the one-line notice ----


def _git_key(root: Path) -> str:
    """A cheap fingerprint of a checkout's HEAD (no subprocess): changes when HEAD moves."""
    try:
        dotgit = root / ".git"
        gitdir = dotgit
        if not dotgit.is_dir():
            text = _read_small(dotgit, 4096)
            if text is None or not text.startswith("gitdir:"):
                return ""
            gitdir = Path(text.split(":", 1)[1].strip())
            gitdir = gitdir if gitdir.is_absolute() else root / gitdir
        head = _read_small(gitdir / "HEAD", 256)
        if not head:
            return ""
        if not head.startswith("ref:"):
            return head
        ref = head.split(":", 1)[1].strip()
        common = gitdir
        pointer = _read_small(gitdir / "commondir", 4096)
        if pointer:
            common = (gitdir / pointer).resolve()
        for base in (gitdir, common):
            value = _read_small(base / ref, 64)
            if value is not None:
                return head + "@" + value
        return head + "@packed:" + str(os.lstat(common / "packed-refs").st_mtime_ns)
    except OSError:
        return ""


def _read_small(path: Any, cap: int, *, dir_fd: Optional[int] = None) -> Optional[str]:
    """Text of a small regular file, stripped. None for anything else.

    The open never follows a link and never blocks, so a link, a FIFO or a device where the file should be is
    refused instead of read or waited on, and no more than cap bytes are taken. With dir_fd, path is a name
    inside that already open folder.
    """
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
            return None
        data = b""
        while len(data) <= cap:
            chunk = os.read(fd, cap + 1 - len(data))
            if not chunk:
                break
            data += chunk
        return data.decode("utf-8", "replace").strip() if len(data) <= cap else None
    except OSError:
        return None
    finally:
        os.close(fd)


def version_key(root: Path = _HERE) -> str:
    text = (_read_small(root / "VERSION", 4096) or "")[:64]
    if text:
        extra = (_read_small(root / "RELEASE-TAG", 4096) or "")[:128]
        return f"marker:{text}:{extra}"
    key = _git_key(root)
    return f"git:{key}" if key else ""


def _own_state_dir(state_dir: Path, *, create: bool = False) -> Tuple[Optional[int], str]:
    """The account's state dir as a pinned descriptor (agent_currency.open_owned_dir), or (None, 'absent' | 'refused').

    The stamp is read and written only through it: every folder on the way is root's or this account's and
    writable by no one else, no link anybody else made is followed, and the state dir is this account's alone.
    """
    import agent_currency

    return agent_currency.open_owned_dir(os.path.abspath(state_dir), create=create)


def _seen_state(state_dir: Path) -> Tuple[Dict[str, Any], bool]:
    """(the stamp, whether the state dir is a place this account can keep one).

    False means the dir is there but is not this account's alone (a link, a folder others may write): nothing
    in it is believed and nothing is written to it.
    """
    dir_fd, why = _own_state_dir(state_dir)
    if dir_fd is None:
        return {}, why == "absent"
    try:
        text = _read_small(SEEN_FILENAME, MAX_SEEN_BYTES, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    try:
        doc = json.loads(text) if text else None
    except ValueError:
        return {}, True
    return (doc if isinstance(doc, dict) else {}), True


def read_seen(state_dir: Path) -> Dict[str, Any]:
    """The account's stamp, or {} when it is missing, oversized, not a plain file (a link, a FIFO), not JSON, or
    not in a state dir that is this account's alone."""
    return _seen_state(state_dir)[0]


def write_seen(state_dir: Path, seen: Dict[str, Any]) -> bool:
    """Atomically stamp the account's own state dir. Failure (read-only home, sandbox, a state dir that is not
    this account's alone) is silent by design."""
    dir_fd, _why = _own_state_dir(state_dir, create=True)
    if dir_fd is None:
        return False
    tmp = f".{SEEN_FILENAME}.{secrets.token_hex(8)}.tmp"
    created = False
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(tmp, flags, 0o600, dir_fd=dir_fd)
        created = True  # only a temp file this call made is ever removed
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(seen, fh, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, SEEN_FILENAME, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        return True
    except OSError:
        if created:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=dir_fd)
        return False
    finally:
        os.close(dir_fd)


def pending_notice(state_dir: Path, *, root: Path = _HERE, note_path: Optional[Path] = None,
                   version_fn: Optional[Callable[[], str]] = None, own_note: bool = False) -> Optional[Dict[str, Any]]:
    """The one line this account has not seen yet, with the stamp to write once it has been shown.

    A first-ever run stamps silently (fresh installs stay quiet). A version change wins over a new note; the note
    then shows on the next run, so each run says at most one line. A state dir that is not this account's alone
    cannot remember what was shown, so nothing is said at all: a line that could never be marked seen would
    repeat on every command. ``own_note`` says the note sits in this account's own folder (the operator's).
    """
    key = version_key(root)
    if not key:
        return None
    seen, usable = _seen_state(state_dir)
    if not usable:
        return None
    if seen.get("key") != key:
        if version_fn is None:
            import steer_cli
            version_fn = steer_cli.installed_version
        version = version_fn()
        previous = seen.get("version")
        stamp = {**seen, "key": key, "version": version}
        if not isinstance(previous, str) or not _VERSION_ARG_RE.fullmatch(previous) or previous == version:
            if not write_seen(state_dir, stamp):
                return None  # nowhere to remember what was shown, so nothing is shown
            seen = stamp
        else:
            return {"kind": "version", "stamp": stamp,
                    "line": f"Steer changed {previous} -> {version}. Run `steer changelog --since {previous}` to see what is new."}
    if note_path is not None:
        import agent_currency

        note = agent_currency.read_note(note_path, own=own_note)
        # Even a trusted publisher's words go to a terminal as one plain line: no control characters, no newlines.
        digest = note.get("digest")
        summary = " ".join(_UNPRINTABLE_RE.sub(" ", str(note.get("summary") or "")).split())
        if isinstance(digest, str) and _NOTE_DIGEST_RE.fullmatch(digest) and summary and digest != seen.get("note"):
            return {"kind": "note", "stamp": {**seen, "note": digest},
                    "line": f"{summary[:200]}. Run `steer doctor --phase agents` for the list."}
    return None


def _verb(args_list: Sequence[str]) -> str:
    return next((a for a in args_list if not a.startswith("-")), "")


def run_with_notice(main: Callable[..., int], argv: Optional[Sequence[str]] = None) -> int:
    """Run the CLI, then say the pending line once: on stderr, and as a `notice` field when stdout is a JSON object."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    notice: Optional[Dict[str, Any]] = None
    state_dir: Optional[Path] = None
    if _verb(args_list) in NOTICE_VERBS:
        try:
            import agent_currency
            import steer_cli
            import steer_paths

            state_dir = steer_paths.state_dir()
            _user, biz = steer_cli.resolve_caller_identity()
            note_path = (steer_cli.DEFAULT_SNAPSHOT_BASE_DIR / biz if biz else state_dir) / agent_currency.NOTE_FILENAME
            notice = pending_notice(state_dir, note_path=note_path, own_note=not biz)
        except Exception:  # the notice is a courtesy: it never breaks or delays a command
            notice = None
    if notice is None or state_dir is None:
        return main(argv)
    if "--json" not in args_list:
        rc = main(argv)
    else:
        buffer = io.StringIO()
        emitted = False
        try:
            with contextlib.redirect_stdout(buffer):
                rc = main(argv)
            text = buffer.getvalue()
            try:
                doc = json.loads(text)
            except ValueError:
                doc = None
            if isinstance(doc, dict) and "notice" not in doc:
                doc["notice"] = notice["line"]
                text = json.dumps(doc, ensure_ascii=False, indent=2 if "\n" in text.strip() else None) + "\n"
            sys.stdout.write(text)
            emitted = True
        finally:
            if not emitted:
                sys.stdout.write(buffer.getvalue())
    sys.stderr.write(f"steer note: {notice['line']}\n")
    write_seen(state_dir, notice["stamp"])
    return rc
