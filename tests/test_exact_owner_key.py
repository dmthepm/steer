#!/usr/bin/env python3
"""D422 round 5: the exact owner is the only key, and this file keeps it so.

A workspace id is compared exactly as a row carries it. `Ops` beside today's `ops` is another workspace, and a card
code is never used bare once it can name two rows. Every earlier finding in this lane was one more place that
lowercased an owner or joined on a bare code, so the rule is pinned at the source: each line that still lowercases
something near an owner, and each SQL lookup by code that binds no owner, is listed below with the reason it is
safe. A new one fails this test until it is either made exact or argued for here.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d  # noqa: E402
import steer_validate  # noqa: E402

FOLD = re.compile(r"\.lower\(\)|LOWER\(|toLowerCase|toLocaleLowerCase|casefold|NOCASE")
OWNERISH = re.compile(r"owner|\bown\b|own\(|own\)|biz|business|workspace|\bws\b|\bwid\b|team|alias|prefix", re.IGNORECASE)
CODE_LOOKUP = re.compile(r"UPPER\((?:[a-z]+\.)?code\)\s*(?:=|!=|IN\b)")
META_KEY_CONCAT = re.compile(r"\|\|\s*UPPER\(")

SOURCE_SUFFIXES = (".py", ".js", ".mjs")
PRUNED_DIRS = ("__pycache__", "node_modules")
# Aliases are for typed text only. These are the only lines that may name the alias table: where it is declared and
# filled from config, the one typed-prefix lookup, and the demo's own copy of the fill.
ALIAS_TABLE_LINES = {
    ("desk_d.py", "PREFIX_TO_OWNER: Dict[str, str] = {}"),
    ("desk_d.py", "PREFIX_TO_OWNER[_alias] = _owner"),
    ("desk_d.py", "return PREFIX_TO_OWNER.get(match.group(1).lower()) if match else None"),
    ("demo_mode.py", "desk_d.PREFIX_TO_OWNER[al] = k"),
}

# The Herdr copies of the shared modules are byte-identical mirrors (asserted below); edge/ has no card or owner.
SKIP = ("tests/", "herdr/steer/tests/", "edge/", "herdr/steer/mods/steer/steer_core.js",
        "herdr/steer/mods/steer/steer_bus.js", "herdr/steer/mods/steer-tabs/steer_bus.js")

# (file, text the line contains) -> why lowercasing there can never fold one workspace into another.
FOLD_SURVIVORS = {
    # -- Typed text. A word the operator typed is matched against today's config; it is never a stored owner.
    ("desk_d.py", "return PREFIX_TO_OWNER.get(match.group(1).lower()) if match else None"):
        "typed_prefix_owner: THE one place a typed 'Ops: ...' prefix becomes a workspace id. Phones capitalise the "
        "first word; the result is an id of today's config or None, and is never compared with a row's owner.",
    ("desk_d.py", "for _name in sorted({*_aliases, str(WORKSPACE_LABELS.get(_owner) or \"\").strip().lower()} - {\"\"}):"):
        "TYPED_NAME_TO_OWNERS: a config label, lowercased once to be matched against a word the operator typed on a "
        "routing card (workspace_named). The result is an id of today's config or None; no row's owner is compared.",
    ("deck_pwa.py", "not full_text.lower().startswith(f\"{explicit_owner}:\")"):
        "Checks whether typed text already starts with the selected (already exact) workspace's prefix, to avoid "
        "writing it twice. Text, not an owner.",
    ("shared/steer_core.js", "aliases.some(a => String(a ?? \"\").trim().toLowerCase() === tok)"):
        "explicitPrefixOwner: the client's copy of the typed-prefix rule (config aliases against a typed token).",
    ("herdr/steer/mods/steer/dump.js", "w.aliases.map((a) => String(a || \"\").toLowerCase())"):
        "The dump composer's typed '@team' name, matched against config ids, labels and aliases; yields a config id.",
    ("herdr/steer/mods/steer/dump.js", "String(w?.label || \"\").toLowerCase() === key"):
        "Same typed name against a config label.",
    # -- Config parsing. This is where the canonical lowercase ids are made; nothing stored is compared here.
    ("steer_config.py", "WORKSPACE_ID_RE.fullmatch(owner.strip().lower())"): "Config file parsing (enrichment owner).",
    ("steer_config.py", "clean: Dict[str, Any] = {\"owner\": owner.strip().lower()}"): "Config file parsing.",
    ("steer_config.py", "wid = str(entry.get(\"id\") or \"\").strip().lower()"):
        "Config file parsing: defines a workspace id (then WORKSPACE_ID_RE, lowercase only).",
    ("steer_config.py", "orch = str(entry.get(\"orchestrator\") or f\"{wid}-orchestrator\").strip().lower()"):
        "Config file parsing: an orchestrator's agent name.",
    ("steer_config.py", "local_owner = str(raw.get(\"local_owner\") or workspaces[0][\"id\"]).strip().lower()"):
        "Config file parsing: must then equal a configured id.",
    ("steer_config.py", "\"dump_subject_sentinel\": f\"{str(cfg['owner_name']).strip().lower() or 'operator'}-dump\""):
        "owner_name is the operator's display name, not a workspace.",
    ("desk_d.py", "DEFAULT_PWA_SENDER = f\"{OWNER_NAME.lower()}-pwa\""): "The operator's name, not a workspace.",
    ("desk_d.py", "DUMP_SUBJECT_SENTINEL = f\"{OWNER_NAME.lower()}-dump\""): "The operator's name, not a workspace.",
    ("desk_d.py", "sender: str = OWNER_NAME.lower(),"): "The operator's name, not a workspace.",
    ("focus_state.py", "str(o or \"\").strip().lower()"):
        "Focus file, two lines: the allowed set is today's config ids (already lowercase); it builds the filter.",
    ("focus_state.py", "owner = str(raw_owner or \"\").strip().lower()"):
        "A key of the operator's own focus.json, kept only if it is a config id. A headline per live team; no card, "
        "no routing.",
    ("focus_state.py", "wid = str((ws or {}).get(\"id\") or \"\").strip().lower()"): "Config ids again.",
    # -- System status. Live agents and panes reported by Herdr, shown in System; never an items row.
    ("system_status.py", "own = str(owner or \"\").strip().lower()"):
        "format_role_display: a readable label for a live agent's name.",
    ("system_status.py", "owner_key = str(owner or \"\").strip().lower()"):
        "Ticket enrichment for a live agent pane, looked up in config by the fleet row's team.",
    ("system_status.py", "issue_prefix.lower()"): "A ticket prefix (ENG-123) in a pane title.",
    ("system_status.py", "own = str(row.get(\"owner\") or \"\").strip().lower()"):
        "Pulse rows (live teams from the fleet probe) matched to focus headlines keyed by config id.",
    ("shared/steer_core.js", "String(ownValue(row, \"owner\") ?? ownValue(row, \"id\") ?? \"\").trim().toLowerCase()"):
        "Badge counts over System pulse rows (live teams), not cards.",
    ("shared/steer_core.js", "const own = String(raw ?? \"\").trim().toLowerCase();"):
        "teamOwner: normalises a System fleet / pulse / routine row's team, then TEAM_OWNER_RE. Never an items row.",
    ("shared/steer_core.js", "orch[1].trim().toLowerCase().replace("):
        "Builds an audit id from the text of a System alert ('Ops orchestrator offline').",
    # -- Herdr space names. Free text the operator typed in Herdr, matched to a config workspace for a badge.
    ("shared/steer_bus.js", "const name = String(own(space, \"name\") ?? \"\").trim().toLowerCase();"):
        "ownerKeyForSpace: a Herdr space's name (free text) against config id / label / alias, for the sidebar badge.",
    ("shared/steer_bus.js", "const label = String(own(w, \"label\") ?? \"\").trim().toLowerCase();"): "Same.",
    ("shared/steer_bus.js", "own(w, \"aliases\").map((a) => String(a || \"\").toLowerCase())"): "Same.",
    ("shared/steer_bus.js", "String(own(o, \"pulseState\") ?? \"\").toLowerCase()"): "A state word; `own` is hasOwn.",
    # -- Not an owner at all; the words only look like one.
    ("static/js/deck.js", "const ws = String((meta && meta.wake_status) || \"\").toLowerCase();"): "wake_status.",
    ("static/js/reply_dock.js", "sendLabel: `Send ${word.toLowerCase()} to ${owner}`"): "The word Reply / Steer.",
    ("deck_views.py", "blob = f\"LOWER(COALESCE({alias}.subject,'')"): "History search over subject, body and reply.",
    ("balance_deck.py", "hostname or \"\").lower().removeprefix(\"www.\")"): "A URL's host.",
    ("steer_setup.py", "_existing_alert(daemon, owner, str(args.key or \"\").strip().lower())"): "An alert key.",
    ("steer_setup.py", "target_agent=(args.target_agent or \"\").strip().lower() or None"): "An agent name.",
    ("steer_guards.py", "prefix = re.sub(r\"[^a-z0-9._-]+\", \"-\", name.lower())"):
        "role_down_key: a readable key prefix for a role name; the digest of the exact name is the identity.",
}

# SQL that looks a card up by code without binding its owner in the same line.
CODE_LOOKUP_SURVIVORS = {
    ("desk_d.py", "sql, params = \"SELECT * FROM items WHERE UPPER(code) = UPPER(?)\", [key]"):
        "resolve_item_row itself: binds the owner when given one and raises AmbiguousCardCode on a second row.",
    ("steer_validate.py", "SELECT COUNT(*) FROM items sc WHERE UPPER(sc.code) = UPPER({code_col})"):
        "code_meta_key_sql itself: the count that makes a shared code's key NULL.",
    ("deck_views.py", "_SHARED_CODE_SQL ="): "The shared-code rule for batches of codes (History, Detail).",
    ("desk_d.py", "\"SELECT code, owner, status, folded_into, target_agent FROM items WHERE UPPER(code) = ?\", (reply_parent,)"):
        "`steer reply`: fetches every row, refuses unless exactly one, then requires its owner to be the caller's.",
    ("desk_d.py", "\"AND UPPER(code) != ? AND folded_into IS NULL ORDER BY id DESC LIMIT 1\""):
        "Second line of a statement whose first line binds owner = ? and topic_key = ?.",
    ("deck_pwa.py", "WHERE UPPER(code) = UPPER(?) AND decision_id = ?"):
        "Bound to the decision id, a random token one row holds.",
    ("deck_pwa.py", "WHERE UPPER(code) IN ({ph}) AND kind = 'dump' LIMIT 1"):
        "After the Undo window: is any of the dumps just created still there? Only gates a queue drain.",
    ("steer_cli.py", "clauses.append(\"UPPER(i.code) = UPPER(?)\")"):
        "`steer deliveries --code`: lists every matching delivery with its owner; picks nothing.",
    ("steer_cli.py", "clauses.append(\"UPPER(code) = UPPER(?)\")"):
        "`steer show`: lists every match; more than one without --owner is refused.",
}


def source_files():
    """Every .py / .js / .mjs file of the tree, as a sorted list of POSIX paths relative to ROOT, read from the tree
    itself. A release is built and tested from a `git archive` export, where there is no repository to ask (git
    exits 128 there), so nothing here runs git. Caches and dot-directories are not source."""
    found = []
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in PRUNED_DIRS and not d.startswith("."))
        for name in names:
            if name.endswith(SOURCE_SUFFIXES):
                found.append((Path(base) / name).relative_to(ROOT).as_posix())
    return sorted(found)


def source_lines():
    for rel in source_files():
        if rel.startswith(SKIP):
            continue
        for line in (ROOT / rel).read_text(encoding="utf-8", errors="replace").splitlines():
            yield rel, line.strip()


def unexplained(lines, pattern, also, survivors):
    hits = [(rel, line) for rel, line in lines if pattern.search(line) and (also is None or also.search(line))]
    used = set()
    loose = []
    for rel, line in hits:
        match = next((key for key in survivors if key[0] == rel and key[1] in line), None)
        if match is None:
            loose.append(f"{rel}: {line}")
        else:
            used.add(match)
    return loose, sorted(set(survivors) - used)


class ExactOwnerSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.lines = list(source_lines())

    def test_no_line_lowercases_an_owner_without_a_stated_reason(self) -> None:
        loose, stale = unexplained(self.lines, FOLD, OWNERISH, FOLD_SURVIVORS)
        self.assertEqual(loose, [], "an owner is lowercased here: compare it exactly, or add the line and its reason to FOLD_SURVIVORS")
        self.assertEqual(stale, [], "these survivors are gone: drop them from FOLD_SURVIVORS")

    def test_every_lookup_by_code_binds_the_owner_or_states_why_not(self) -> None:
        unbound = [(rel, line) for rel, line in self.lines if CODE_LOOKUP.search(line) and "owner = " not in line and ".owner" not in line]
        loose, stale = unexplained(unbound, CODE_LOOKUP, None, CODE_LOOKUP_SURVIVORS)
        self.assertEqual(loose, [], "a card is looked up by bare code here: use desk_d.resolve_item_row or bind owner = ?")
        self.assertEqual(stale, [], "these survivors are gone: drop them from CODE_LOOKUP_SURVIVORS")

    def test_meta_is_joined_by_code_through_one_helper_only(self) -> None:
        concat = sorted({rel for rel, line in self.lines if META_KEY_CONCAT.search(line)})
        self.assertEqual(concat, ["steer_validate.py"], "a meta key is built from a code in SQL outside code_meta_key_sql")
        self.assertIs(desk_d.code_meta_key_sql, steer_validate.code_meta_key_sql)

    def test_the_herdr_copies_are_the_shared_files(self) -> None:
        for name in ("steer_core.js", "steer_bus.js"):
            self.assertEqual((ROOT / "shared" / name).read_bytes(), (ROOT / "herdr/steer/mods/steer" / name).read_bytes(), name)

    def test_the_source_listing_comes_from_the_tree_and_never_from_git(self) -> None:
        # D422 round 6: on 2614033 this listing ran `git ls-files`, so setUpClass died with git's exit 128 in a clean
        # `git archive` export, which is how a release is tested. Any subprocess at all fails here.
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("the source listing ran a subprocess")), \
             mock.patch.object(subprocess, "Popen", side_effect=AssertionError("the source listing ran a subprocess")):
            files = source_files()
            listed = {rel for rel, _line in source_lines()}
        for rel in ("desk_d.py", "inbox_sync.py", "shared/steer_core.js", "static/js/detail.js",
                    "herdr/steer/mods/steer/ui.js", "tests/test_exact_owner_key.py", "edge/watchdog/test_watchdog.mjs"):
            self.assertIn(rel, files)
        self.assertEqual(files, sorted(set(files)))
        self.assertFalse([rel for rel in files if "__pycache__" in rel or rel.startswith(".") or "/." in rel], "caches are not source")
        self.assertFalse([rel for rel in listed if rel.startswith(SKIP)])
        self.assertLessEqual({"desk_d.py", "shared/steer_core.js", "herdr/steer/mods/steer/ui.js"}, listed)

    def test_aliases_are_read_for_typed_text_only(self) -> None:
        # D422 round 6: on 2614033 a structured owner (the dump selector, a router route, the flat History filter)
        # was looked up in the alias table, so owner=infra was routed to ops. The table is typed text's alone.
        named = {(rel, line) for rel, line in self.lines if "PREFIX_TO_OWNER" in line}
        self.assertEqual(named, ALIAS_TABLE_LINES, "an owner id is resolved through the alias table: use desk_d.live_owner")

    def test_live_owner_is_exact(self) -> None:
        live = next(iter(desk_d.OWNERS))
        self.assertEqual(desk_d.live_owner(live), live)
        for other in (live.upper(), live.title(), f" {live}", f"{live} ", "", None, 7, [live]):
            self.assertIsNone(desk_d.live_owner(other), repr(other))


if __name__ == "__main__":
    unittest.main()
