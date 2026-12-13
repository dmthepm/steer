#!/usr/bin/env python3
"""desk-d: Boring SQLite Desk router and outbox/inbox daemon for the Steer agent fleet.

Replaces legacy ad-hoc relay scripts with:
  1. One SQLite WAL database (<state dir>/desk.db, see steer_paths) with idempotent chat.db ROWID cursor.
  2. Deterministic credential hard-hold guard (zero tokens, runs before any routing or LLM call).
  3. Deterministic fast path (0 tokens): exact code replies (including multi-line), inline reply/tapback
     GUID matching, explicit business prefixes, and single-open-item short approvals.
  4. Thin stateless brain-dump router (pluggable callable or CLI command): splits free-form voice/text
     dumps into schema-validated SQLite rows without conversation history or model side effects.
  5. Reliable hc delivery queue (agent-prompt / gate-prompt) that defers cleanly when agents are working.
  6. Cards land on the Decision Deck (PWA) with Web Push; nothing is queued for iMessage or a Morning Paper any more.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import os
import pwd
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any, Callable, Collection, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, unquote, urlsplit
from zoneinfo import ZoneInfo

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import steer_config
from steer_config import ALLOWED_LOCAL_APPS, ALLOWED_LOCAL_COMMS_BY_APP, normalize_effort, normalize_local_app, normalize_model
import steer_paths
import steer_presets
from steer_presets import PREFLIGHT_EXIT_QUIET
from steer_config import (
    DEFAULT_OPERATOR_THEME,
    FYI_QUIET_META_KEY,
    OPERATOR_THEME_META_KEY,
    OPERATOR_THEME_SURFACES,
    resolve_operator_theme,
)
from steer_validate import (
    CARD_CODE_RE,
    delivery_reason,
    CONTROL_CHAR_RE,
    COPY_PROSE_FENCE_LANGS,
    FORBIDDEN_ATTACHMENT_EXTS,
    LINK_AUTHORITY_RE,
    LOCAL_PATH_RE,
    MAX_CONTEXT_CODE_BLOCK_CHARS,
    MAX_CONTEXT_COPY_BLOCK_CHARS,
    MAX_CONTEXT_TEXT,
    MAX_OUTBOUND_TEXT,
    ROUTINE_ID_RE,
    TOPIC_KEY_RE,
    _has_backslash,
    code_meta_key_sql,
    credential_like,
    credential_like_with_urls,
    fenced_block_lang,
    fenced_block_limit,
    is_project_link,
    missing_linear_project_link,
    screen_link_url,
    validate_action_meta,
    WAIT_UNTIL_MAX_DAYS,
)

_STEER_CFG = steer_config.get_config()
OWNER_NAME = str(_STEER_CFG["owner_name"])
LOCAL_OWNER = str(_STEER_CFG["local_owner"])
DEFAULT_PWA_SENDER = f"{OWNER_NAME.lower()}-pwa"
DUMP_SUBJECT_SENTINEL = f"{OWNER_NAME.lower()}-dump"
WORKSPACE_LABELS: Dict[str, str] = {ws["id"]: ws["label"] for ws in _STEER_CFG["workspaces"]}

SCHEMA_VERSION = "2"
DEFAULT_DB = steer_paths.state_dir() / "desk.db"

# MAX_OUTBOUND_TEXT, MAX_CONTEXT_TEXT, and fenced-block limits live in steer_validate.py, shared with CLI + gate.
MAX_RAW_CONTEXT_CHARS = 250000
MAX_INBOUND_DUMP_TEXT = 16000
MAX_TEXT = MAX_OUTBOUND_TEXT
MAX_GATE_PROMPT_CHARS = 3800
# A card acts on at most this many --closes codes; the rest are ignored.
MAX_CLOSES_CODES = 10
# Links pasted into a Steer composer travel as attachments, never as body text.
MAX_ATTACHED_LINKS = 10
MAX_ATTACHED_LINK_CHARS = 2048
# The full URL block is appended after the gate prompt is fitted, so it is never truncated;
# this cap keeps every block inside one gate delivery with room left for operator words.
MAX_ATTACHED_LINKS_BLOCK_CHARS = 3000
# Operator words always keep at least this much of the gate budget after link/file suffixes.
MIN_PROMPT_BODY_CHARS = 400
MAX_BRAIN_DUMP_SPLITS = 8
MAX_DELIVERY_ATTEMPTS = 30
SENDING_STALE_SEC = 600
STALE_DELIVERY_ERROR = "Uncertain delivery. The send timed out before confirmation. Check if it was received before retrying."
STUCK_DELIVERY_STATUSES = ("held", "failed")
CHAIN_DISMISSIBLE_STATUSES = ("queued", "held", "failed", "uncertain")
DELIVERY_DISMISS_META_PREFIX = "delivery_dismissed:"
DELIVERY_DISMISS_BATCH_META_PREFIX = "delivery_dismiss_batch:"
DELIVERY_UNDO_SECONDS = 6
# Server-side grace for the client's 6s Undo (slow networks, a queued offline replay).
DELIVERY_UNDO_GRACE_SECONDS = 60
MAX_STUCK_DELIVERY_BATCH = 500
EXPIRED_PROMPT_TEXT = "[expired past retention]"
RETRY_BACKOFF_SECONDS = 30
WORKING_MAX_DEFER_SECONDS = 90
ATTACHMENT_CLAIM_STALE_SECONDS = 90
BURST_COALESCE_CAP_SECONDS = 15
NUDGE_COOLDOWN_SECONDS = 600
WORKSPACE_CATCHUP_COOLDOWN_SECONDS = 300
WORKSPACE_CATCHUP_META_PREFIX = "workspace_catchup_at:"
CATCHUP_EXEC_META_PREFIX = "catchup_exec:"
ITEM_SKILL_REF_META_PREFIX = "item_skill_ref:"
# Owed ledger: dumps and answered decisions resolved at or after this instant stay in Waiting until an agent
# closes them (`steer done <CODE> --proof`, `--closes`, or a newer card in the thread). Older rows keep the
# short legacy window, so turning the ledger on never floods Waiting with history.
OWED_SINCE_META_KEY = "owed_since"
# When waiting_closed_by:<CODE> was first written: the time a card closed the row, kept beside who closed it.
WAITING_CLOSED_AT_META_PREFIX = "waiting_closed_at:"
ACK_MAX_PROOF_CHARS = 280
# "Which workspace?" cards for operator messages the router could not place (inbound.status = 'needs_clarify').
CLARIFY_TOPIC_PREFIX = "steer-clarify-"
CLARIFY_CARD_META_PREFIX = "clarify_inbound:"
CLARIFY_PICK_META_PREFIX = "clarify_pick:"
CLARIFY_SUBJECT = "Which workspace is this for?"
CLARIFY_DISMISS_KEY = "X"
CLARIFY_DISMISS_LABEL = "Dismiss, already handled"
CATCHUP_ROLLUP_KINDS = frozenset({"notice", "question", "fyi"})
_RUNTIME_CFG: Dict[str, Any] = dict(_STEER_CFG.get("runtime") or {})
TOOLS_ROLE: str = str(_RUNTIME_CFG.get("tools_role") or "platform-tools")
TOOLS_LABEL: str = str(_RUNTIME_CFG.get("tools_label") or "Platform Tools")
TRUSTED_ROOT_PREFIX: str = str(_RUNTIME_CFG.get("trusted_root_prefix") or "")
_EXTRA_APP_ROOTS: Dict[str, List[str]] = dict(_RUNTIME_CFG.get("local_app_roots") or {})
# Single-user mode (written by `steer init`): every workspace's agents run as this UID, so replies to any
# workspace go through local `hc` with the same-UID process checks. Multi-UID installs leave this off and keep
# non-local workspaces behind the platform gate.
SINGLE_USER_MODE: bool = bool(_RUNTIME_CFG.get("single_user", False))


def routes_to_local_hc(owner: str, single_user: bool) -> bool:
    """The one route rule for reaching a workspace's agents: this login's verified local hc.

    True for the local workspace, and for every workspace when the install is single-user (all agents under one
    OS account). Otherwise the workspace runs under its own account and only its business gate reaches it: an
    isolated account is never collapsed onto local hc.
    """
    return owner == LOCAL_OWNER or bool(single_user)
# Fix & resend: operator flags a malformed card to its team and to platform tools.
FIX_RESEND_TOOLS = (LOCAL_OWNER, TOOLS_ROLE)
FIX_RESEND_REPLY = "Fix & resend"
MAX_FIX_NOTE_CHARS = 500
DEFAULT_EXPIRY_HOURS = 48
DUMP_RETENTION_DAYS = 30
# Claude's native installer keeps each build at ~/.local/share/claude/versions/<version>, symlinked from
# ~/.local/bin/claude, so hc names that foreground by its version ("2.1.346"), not "claude".
CLAUDE_NATIVE_VERSIONS_ROOT = Path.home() / ".local/share/claude/versions"
# Install folders whose builds are named by version alone. A version-named executable is accepted only directly
# inside one of these (see _versioned_exe_refusal), and only when the process check is on.
VERSIONED_LOCAL_AGENT_EXE_ROOTS: Dict[str, Tuple[Path, ...]] = {"claude": (CLAUDE_NATIVE_VERSIONS_ROOT,)}
VERSIONED_EXE_BASENAME_RE = re.compile(r"^\d+\.\d+\.\d+$")
BUILTIN_LOCAL_AGENT_EXE_PREFIXES: Dict[str, Tuple[Path, ...]] = {
    "claude": (Path.home() / ".local/share/mise/installs/claude", CLAUDE_NATIVE_VERSIONS_ROOT),
    "codex": (Path.home() / ".local/share/mise/installs/codex",),
    "antigravity": (Path.home() / ".local/share/mise/installs/antigravity-cli",),
}
DEFAULT_LOCAL_AGENT_EXE_PREFIXES: Dict[str, Tuple[Path, ...]] = {
    "claude": (
        *BUILTIN_LOCAL_AGENT_EXE_PREFIXES["claude"],
        *(Path(p) for p in _EXTRA_APP_ROOTS.get("claude", [])),
    ),
    "codex": (
        *BUILTIN_LOCAL_AGENT_EXE_PREFIXES["codex"],
        *(Path(p) for p in _EXTRA_APP_ROOTS.get("codex", [])),
    ),
    "antigravity": (
        *BUILTIN_LOCAL_AGENT_EXE_PREFIXES["antigravity"],
        *(Path(p) for p in _EXTRA_APP_ROOTS.get("antigravity", [])),
    ),
}
LOCAL_AGENT_EXE_BASENAME_RE: Dict[str, re.Pattern[str]] = {
    "claude": re.compile(r"^claude$"),
    "codex": re.compile(r"^codex$"),
    "antigravity": re.compile(r"^(?:antigravity|agy)(?:\.[0-9]+\.old)?$"),
}
SHELL_COMMS = frozenset({"sh", "bash", "zsh", "dash", "fish"})
GATE_POLICY_PATH = Path(
    os.environ.get("STEER_GATE_POLICY")
    or os.environ.get("AGENT_GATE_POLICY")
    or str(_RUNTIME_CFG.get("gate_policy_path") or "/etc/steer/gate-policy.json")
)


class RevisionConflictError(Exception):
    """Raised when a decision targets a stale or superseded card revision (HTTP 409 Conflict)."""

    def __init__(
        self,
        code: str,
        expected_revision: Optional[int],
        current_revision: int,
        *,
        folded_into: Optional[str] = None,
    ) -> None:
        self.code = code
        self.expected_revision = expected_revision
        self.current_revision = current_revision
        self.folded_into = folded_into
        super().__init__("Card updated — refreshed with latest details")


class TopicCollisionError(ValueError):
    """A new card would revise or fold an open card on a reserved topic that is not the same kind of card."""


# The living topic of Steer's own release approval card (steer update-check --send).
RELEASE_TOPIC_KEY = "steer-release-update"


class UndoConflictError(ValueError):
    """Raised when undo cannot proceed because a delivery leg already entered sending/delivered (HTTP 409 Conflict)."""


class AmbiguousCardCode(ValueError):
    """A card code names more than one row and nothing says which one is meant. Nothing is read or written by guess:
    Detail's read answers HTTP 409 and a write is refused (400)."""


def resolve_item_row(
    conn: sqlite3.Connection, code_or_id: Any, owner: Optional[str] = None, *, by_id: bool = False
) -> Optional[sqlite3.Row]:
    """THE lookup of one card by its code. Every read or write that starts from a code goes through here.

    Codes match case-insensitively, so a legacy import can leave one code on two rows (Q1 in one workspace, q1 in
    another). `owner` is the row's workspace exactly as stored (no alias, no case folding, no lookup in today's
    config) and is bound in the query, so the code is only ever looked up inside that workspace. A code that still
    names more than one row raises AmbiguousCardCode: no caller is ever handed "the first match". `by_id` also
    accepts a numeric row id. An id is a shorthand for that row's code, not a way around the rule: what a write
    leaves behind is keyed by the code (parked_action:<CODE>, waiting_ack:<CODE>, fix_resend:<CODE>), so the code
    must still name one row."""
    key = str(code_or_id if code_or_id is not None else "").strip()
    row_id: Optional[int] = None
    if by_id and key.isascii() and key.isdigit():
        row_id = int(key)
        by_row = conn.execute("SELECT code FROM items WHERE id = ?", (row_id,)).fetchone()
        if by_row is None:
            return None
        key = str(by_row["code"])
    sql, params = "SELECT * FROM items WHERE UPPER(code) = UPPER(?)", [key]
    if owner is not None:
        sql += " AND owner = ?"
        params.append(owner)
    rows = conn.execute(sql + " ORDER BY id LIMIT 2", params).fetchall()
    if len(rows) > 1:
        raise AmbiguousCardCode(f"card code {key.upper()!r} names more than one card; it cannot be used by itself")
    if not rows or (row_id is not None and rows[0]["id"] != row_id):
        return None  # an id never resolves to another row that carries its code
    return rows[0]


def live_owner(owner: Any) -> Optional[str]:
    """`owner` when it is exactly a workspace id in today's config, else None. Exact means exact: no strip, no case
    fold, no alias. A row archived under a retired id, or under a live id in another case ('Ops' beside 'ops'), has
    no live owner: a write for it is refused before anything is routed, never handed to the workspace it folds to."""
    return owner if isinstance(owner, str) and owner in OWNERS else None


RETIRED_OWNER_ERROR = "{code} belongs to a workspace that is not in today's config ({owner!r}); nothing was sent"
RETIRED_OWNER_READ_ONLY = "{code} belongs to a workspace that is not in today's config ({owner!r}); it is read-only"
# A queued text or file outlives the config it was queued under. It is stopped here, before any sender is called.
RETIRED_OWNER_QUEUE_ERROR = "workspace is not in today's config; not sent"


IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
IDEMPOTENCY_RETENTION_DAYS = 7


class IdempotencyConflictError(ValueError):
    """Raised when an idempotency_key is reused with a different request payload (HTTP 409 Conflict)."""


def validate_idempotency_key(raw: Any) -> Optional[str]:
    """Validate optional client idempotency key against ^[A-Za-z0-9_-]{8,64}$ (raise ValueError on malformed)."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("idempotency_key must be a string")
    val = raw.strip()
    if not val:
        return None
    if not IDEMPOTENCY_KEY_RE.fullmatch(val):
        raise ValueError("idempotency_key must match ^[A-Za-z0-9_-]{8,64}$")
    return val


# ---- Context refs (tap-anything composer): what a dump is about, as one allowlisted kind + one validated id.
# The server builds the one "Re: ..." line from these two values only; a client display label is never accepted.
CONTEXT_REF_KINDS: Dict[str, str] = {
    "tile": "Live tile",
    "needs": "Live alert",
    "setup": "Setup",
    "routine": "Playbook",
    "outbox": "Undelivered message",
    "team": "Team",
    "card": "Card",
}
CONTEXT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
CONTEXT_OUTBOX_ID_RE = re.compile(r"^[1-9][0-9]{0,15}$")
# Mirrors SETUP_PROMPTS in shared/steer_core.js (a test keeps the two in step).
SETUP_SLUGS = frozenset({"other_boxes", "playbooks", "teams", "watchers"})
CONTEXT_FORBIDDEN_IDS = frozenset({"__proto__", "constructor", "prototype"})


def validate_context_ref(raw: Any) -> Optional[Dict[str, str]]:
    """Strictly validate an optional {kind, id} context ref (ValueError on anything else); None passes through."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw.keys()) != {"kind", "id"}:
        raise ValueError("context_ref must be exactly {kind, id}")
    kind, cid = raw.get("kind"), raw.get("id")
    if not isinstance(kind, str) or kind not in CONTEXT_REF_KINDS or not isinstance(cid, str):
        raise ValueError("invalid context_ref kind")
    if kind == "card":
        ok = bool(CARD_CODE_RE.fullmatch(cid))
    elif kind == "setup":
        ok = cid in SETUP_SLUGS
    elif kind == "outbox":
        ok = bool(CONTEXT_OUTBOX_ID_RE.fullmatch(cid))
    else:
        ok = bool(CONTEXT_SLUG_RE.fullmatch(cid)) and cid not in CONTEXT_FORBIDDEN_IDS
    if not ok:
        raise ValueError("invalid context_ref id")
    return {"kind": kind, "id": cid}


def context_ref_line(ref: Optional[Dict[str, str]]) -> str:
    """The one fixed line a context ref prepends to a dump ("Re: Live tile swap"), or "" without a ref."""
    clean = validate_context_ref(ref)
    return f"Re: {CONTEXT_REF_KINDS[clean['kind']]} {clean['id']}" if clean else ""


def compute_idempotency_request_hash(endpoint: str, canonical_payload: Dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hex digest over normalized endpoint + payload (excluding transient delay_seconds)."""
    blob = json.dumps(
        {"endpoint": str(endpoint), "payload": canonical_payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


MAX_INHERITED_PROJECT_LINKS = 2


class DropAlreadySettled(Exception):
    """An inbox drop whose result is already recorded (its receipt key exists): nothing is applied again. Not a
    ValueError, so no sender-input handler can mistake it for a bad drop."""


class MissingProjectLink(ValueError):
    """The gate's missing-project-link rule failed on a card's final links inside the write transaction."""


def inherit_project_links(links: List[Dict[str, str]], source_links: Any) -> List[Dict[str, str]]:
    """A follow-up with no project link keeps the tracker project link(s) of the card it follows.

    Only project links move (issues are card-specific), classified by the parsed URL path. Each inherited link is
    screened in full (URL and whole label) exactly as a supplied link is, and only then clipped for display.
    A card that already carries a project link is returned unchanged.
    """
    out = list(links or [])
    if any(is_project_link(lk) for lk in out) or not isinstance(source_links, list):
        return out
    seen = {str(lk.get("url") or "").rstrip("/").lower() for lk in out if isinstance(lk, dict)}
    inherited: List[Dict[str, str]] = []
    for lk in source_links:
        if len(inherited) >= MAX_INHERITED_PROJECT_LINKS:
            break
        if not is_project_link(lk):
            continue
        url = str(lk.get("url") or "").strip()
        full_label = str(lk.get("label") or url).strip()
        if not url.startswith(("https://", "http://")) or url.rstrip("/").lower() in seen:
            continue
        if screen_link_url(url) or credential_like_with_urls(full_label):
            continue
        inherited.append({"label": full_label[:80], "url": url, "kind": "project"})
        seen.add(url.rstrip("/").lower())
    return inherited + out


def card_project_links(conn: sqlite3.Connection, owner: str, code: Optional[str]) -> List[Dict[str, str]]:
    """Project links stored on one same-owner card, or [] when the code names no single such card."""
    norm = str(code or "").strip().upper()
    if not norm:
        return []
    rows = conn.execute("SELECT links_json FROM items WHERE UPPER(code) = ? AND owner = ?", (norm, owner)).fetchall()
    if len(rows) != 1:
        return []
    try:
        links = json.loads(rows[0]["links_json"] or "[]")
    except (ValueError, TypeError):
        return []
    return [lk for lk in links if is_project_link(lk)] if isinstance(links, list) else []


def _canonical_options_signature(options: Any) -> Tuple[Tuple[str, str, bool, str], ...]:
    """Return a canonical comparable tuple for card options (key, label, recommended, detail)."""
    if not isinstance(options, list):
        return ()
    sig: List[Tuple[str, str, bool, str]] = []
    for opt in options:
        if not isinstance(opt, dict):
            continue
        key = str(opt.get("key") or "").strip().upper()[:8]
        label = str(opt.get("label") or key).strip()[:160]
        if not (key and label):
            continue
        detail = str(opt.get("detail") or "").strip()[:300]
        sig.append((key, label, bool(opt.get("recommended")), detail))
    return tuple(sig)

# Workspace ownership table loaded from steer_config: canonical owner -> (letter, orchestrator, aliases, desc)
OWNERS: Dict[str, Tuple[str, str, Tuple[str, ...], str]] = steer_config.owners_table(_STEER_CFG)
_SAMPLE_OWNER = next(iter(OWNERS))

PREFIX_TO_OWNER: Dict[str, str] = {}
LETTER_TO_OWNER: Dict[str, str] = {}
for _owner, (_letter, _orch, _aliases, _desc) in OWNERS.items():
    LETTER_TO_OWNER[_letter] = _owner
    for _alias in _aliases:
        PREFIX_TO_OWNER[_alias] = _owner

# A workspace's typed names beyond its id (its label and its aliases, lowercase) -> every workspace that has the
# name. Read through workspace_named, which is what decides whether a name two of them share names either.
TYPED_NAME_TO_OWNERS: Dict[str, List[str]] = {}
for _owner, (_letter, _orch, _aliases, _desc) in OWNERS.items():
    for _name in sorted({*_aliases, str(WORKSPACE_LABELS.get(_owner) or "").strip().lower()} - {""}):
        TYPED_NAME_TO_OWNERS.setdefault(_name, []).append(_owner)

CODE_LINE_RE = re.compile(r"^\s*([A-Z]{1,3}[1-9][0-9]{0,4})\b(?:\s*[:.\-]\s*|\s+)(.+?)\s*$", re.IGNORECASE)
CODE_ONLY_RE = re.compile(r"^\s*([A-Z][1-9][0-9]{0,4})\s*$", re.IGNORECASE)
PREFIX_RE = re.compile(r"^\s*([a-z][a-z0-9_-]{1,15})\s*:\s*(.+?)\s*$", re.IGNORECASE | re.DOTALL)
PREFIX_HEADER_RE = re.compile(r"^\s*([a-z][a-z0-9_-]{1,15})\s*:", re.IGNORECASE)
LOCAL_ROLE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")

APPROVAL_WORDS = frozenset({"yes", "go", "send", "ok", "okay", "do", "it", "approve", "approved", "yep", "yup", "ship"})
REJECT_WORDS = frozenset({"no", "nope", "hold", "wait", "skip", "cancel", "stop", "drop", "pass"})

NON_AUTH_HEADER = (
    "Not an approval for spending, mail to anyone else, deletion, or publication: "
    f"confirm those with {OWNER_NAME} first."
)

# Schema: TABLES_SQL (tables only, every column current) -> _migrate_items_kind_check_if_needed -> additive
# ADDITIVE_COLUMNS ALTERs for older databases -> INDEXES_SQL. Indexes run last, so an index on a column that an old
# database only gains through ALTER TABLE can never fail with "no such column". ITEMS_COLUMNS_SQL is the one items
# column list, shared by TABLES_SQL and the kind-check rebuild, so the two cannot drift.
ITEMS_COLUMNS_SQL = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('question', 'approval', 'dump', 'notice', 'action')),
    owner TEXT NOT NULL,
    target_agent TEXT NOT NULL,
    urgency TEXT NOT NULL CHECK(urgency IN ('urgent', 'normal', 'routine')),
    status TEXT NOT NULL CHECK(status IN ('open', 'answered', 'delivered', 'held', 'expired')),
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    context TEXT NOT NULL DEFAULT '',
    media_path TEXT,
    media_paths_json TEXT NOT NULL DEFAULT '[]',
    links_json TEXT NOT NULL DEFAULT '[]',
    reply_links_json TEXT NOT NULL DEFAULT '[]',
    options_json TEXT NOT NULL DEFAULT '[]',
    outbound_guid TEXT,
    trigger_rowid INTEGER,
    reply_text TEXT,
    hold_reason TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    resolved_at TEXT,
    snoozed_until TEXT,
    parent_code TEXT,
    decision_id TEXT,
    alert_key TEXT,
    alert_meta_json TEXT,
    action_meta_json TEXT,
    updated_at TEXT,
    topic_key TEXT,
    revision_count INTEGER NOT NULL DEFAULT 1,
    revisions_json TEXT NOT NULL DEFAULT '[]',
    folded_into TEXT,
    undo_token TEXT,
    snooze_token TEXT,
    context_ref TEXT,
    provider TEXT DEFAULT '',
    model TEXT DEFAULT '',
    effort TEXT DEFAULT '',
    decision_intent TEXT DEFAULT '',
    target_provider TEXT DEFAULT '',
    routine_id TEXT DEFAULT ''
"""

# The one deliveries column list, shared by TABLES_SQL and the status-check rebuild. 'dismissed' is the operator
# setting a held / failed message aside from Live > Needs you; it never drains and can be restored inside the undo window.
DELIVERIES_COLUMNS_SQL = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER REFERENCES items(id),
    inbound_rowid INTEGER REFERENCES inbound(rowid),
    owner TEXT NOT NULL,
    target_agent TEXT NOT NULL,
    prompt_text TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued', 'sending', 'delivered', 'held', 'failed', 'uncertain', 'dismissed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    next_attempt_at TEXT,
    created_at TEXT NOT NULL,
    delivered_at TEXT,
    claimed_at TEXT,
    claim_token TEXT NOT NULL DEFAULT '',
    decision_id TEXT,
    continue_after_reopen INTEGER NOT NULL DEFAULT 0,
    after_delivery_id INTEGER
"""

FEED_VOTES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS feed_votes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('news', 'photo')),
    vote TEXT NOT NULL CHECK(vote IN ('up', 'down', 'clear', 'seen')),
    note TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '' CHECK(reason IN ('', 'topic', 'hide', 'too_short', 'other')),
    quality_flag TEXT NOT NULL DEFAULT '' CHECK(quality_flag IN ('', 'broken_text')),
    mute_key TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""

TABLES_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS items (""" + ITEMS_COLUMNS_SQL + """);

CREATE TABLE IF NOT EXISTS inbound (
    rowid INTEGER PRIMARY KEY,
    guid TEXT UNIQUE,
    sender TEXT NOT NULL,
    text TEXT NOT NULL,
    reply_to_guid TEXT,
    is_tapback_yes INTEGER NOT NULL DEFAULT 0,
    media_path TEXT,
    received_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('new', 'routed', 'held', 'needs_clarify')),
    route_method TEXT,
    route_json TEXT,
    routed_at TEXT,
    undo_token TEXT
);

-- Retired: nothing writes or drains outbound any more. Kept (never dropped) so old databases and rollbacks stay safe.
CREATE TABLE IF NOT EXISTS outbound (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER REFERENCES items(id),
    channel TEXT NOT NULL CHECK(channel IN ('imsg', 'morning_paper', 'deck')),
    text TEXT NOT NULL,
    media_path TEXT,
    status TEXT NOT NULL CHECK(status IN ('queued', 'sent', 'failed', 'skipped')),
    guid TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT
);

CREATE TABLE IF NOT EXISTS deliveries (""" + DELIVERIES_COLUMNS_SQL + """);

CREATE TABLE IF NOT EXISTS attachment_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER REFERENCES items(id),
    owner TEXT NOT NULL,
    target_agent TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    gate_file_id TEXT,
    status TEXT NOT NULL CHECK(status IN ('queued', 'sending', 'stored', 'notified', 'uncertain', 'failed')),
    stored_ok INTEGER NOT NULL DEFAULT 0,
    notified_ok INTEGER NOT NULL DEFAULT 0,
    duplicate INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    decision_id TEXT,
    next_attempt_at TEXT,
    continue_after_reopen INTEGER NOT NULL DEFAULT 0,
    UNIQUE(owner, target_agent, file_sha256)
);

-- HS94 (D118 Slice 1): Balance Deck feedback; a 'down' row hides that card on every device.
CREATE TABLE IF NOT EXISTS balance_votes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id TEXT NOT NULL,
    vote TEXT NOT NULL CHECK(vote IN ('up', 'down')),
    reason TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    pillar TEXT NOT NULL DEFAULT 'family',
    created_at TEXT NOT NULL
);

-- Queue-Zero Mix reading/photo feed feedback and seen tracking.
""" + FEED_VOTES_TABLE_SQL + """

-- Durable operator-originated Sentry closeout intents.
CREATE TABLE IF NOT EXISTS sentry_closeout_intents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    intent_id TEXT UNIQUE NOT NULL,
    owner TEXT NOT NULL,
    business TEXT NOT NULL,
    issue_id TEXT NOT NULL,
    short_id TEXT NOT NULL,
    steer_card_code TEXT NOT NULL,
    target_agent TEXT NOT NULL,
    closeout_kind TEXT NOT NULL DEFAULT 'fix_deployed' CHECK(closeout_kind IN ('fix_deployed', 'confirmed_noise')),
    incident_generation TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK(status IN ('requested', 'completed', 'expired', 'failed')),
    requested_at TEXT NOT NULL,
    cooldown_until TEXT NOT NULL,
    expires_at TEXT NOT NULL DEFAULT '',
    delivery_id INTEGER REFERENCES deliveries(id),
    completed_at TEXT,
    close_note TEXT
);

CREATE TABLE IF NOT EXISTS client_idempotency (
    endpoint TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (endpoint, idempotency_key)
);
"""

# Every index, created after all tables exist and every additive column migration has run.
INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_items_status_owner ON items(status, owner);
CREATE INDEX IF NOT EXISTS idx_items_outbound_guid ON items(outbound_guid);
CREATE INDEX IF NOT EXISTS idx_items_code_upper ON items(UPPER(code));
CREATE INDEX IF NOT EXISTS idx_items_thread_children ON items(owner, UPPER(parent_code), created_at DESC, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_items_owner_alert_key ON items(owner, alert_key) WHERE alert_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_items_owner_topic_key ON items(owner, topic_key) WHERE topic_key IS NOT NULL AND status = 'open';
CREATE INDEX IF NOT EXISTS idx_items_owner_folded_into ON items(owner, UPPER(folded_into)) WHERE folded_into IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_outbound_status_channel ON outbound(status, channel);
CREATE INDEX IF NOT EXISTS idx_deliveries_status_next ON deliveries(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_att_deliv_item ON attachment_deliveries(item_id, status);
CREATE INDEX IF NOT EXISTS idx_att_deliv_status_next ON attachment_deliveries(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_balance_votes_card_vote ON balance_votes(card_id, vote);
CREATE INDEX IF NOT EXISTS idx_balance_votes_created ON balance_votes(created_at);
CREATE INDEX IF NOT EXISTS idx_feed_votes_item ON feed_votes(item_id, created_at);
CREATE INDEX IF NOT EXISTS idx_sentry_closeout_biz_issue ON sentry_closeout_intents(business, issue_id, requested_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentry_closeout_code ON sentry_closeout_intents(UPPER(steer_card_code), requested_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentry_closeout_biz_issue_gen ON sentry_closeout_intents(business, issue_id, incident_generation, requested_at DESC);
CREATE INDEX IF NOT EXISTS idx_client_idempotency_created ON client_idempotency(created_at);
"""

# Columns added after a table first shipped: (table, column, declaration). TABLES_SQL already carries every one of
# them, so these ALTERs only run on databases created by older releases.
ADDITIVE_COLUMNS: Tuple[Tuple[str, str, str], ...] = (
    ("items", "context", "TEXT NOT NULL DEFAULT ''"),
    ("items", "media_paths_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("items", "links_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("items", "reply_links_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("items", "options_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("items", "snoozed_until", "TEXT"),
    ("items", "parent_code", "TEXT"),
    ("items", "decision_id", "TEXT"),
    ("items", "alert_key", "TEXT"),
    ("items", "alert_meta_json", "TEXT"),
    ("items", "action_meta_json", "TEXT"),
    ("items", "updated_at", "TEXT"),
    ("items", "topic_key", "TEXT"),
    ("items", "revision_count", "INTEGER NOT NULL DEFAULT 1"),
    ("items", "revisions_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("items", "folded_into", "TEXT"),
    ("items", "undo_token", "TEXT"),
    ("items", "snooze_token", "TEXT"),
    ("items", "context_ref", "TEXT"),
    ("items", "provider", "TEXT DEFAULT ''"),
    ("items", "model", "TEXT DEFAULT ''"),
    ("items", "effort", "TEXT DEFAULT ''"),
    ("items", "decision_intent", "TEXT DEFAULT ''"),
    ("items", "target_provider", "TEXT DEFAULT ''"),
    ("items", "routine_id", "TEXT DEFAULT ''"),
    ("inbound", "undo_token", "TEXT"),
    ("sentry_closeout_intents", "closeout_kind", "TEXT NOT NULL DEFAULT 'fix_deployed'"),
    ("sentry_closeout_intents", "incident_generation", "TEXT NOT NULL DEFAULT ''"),
    ("sentry_closeout_intents", "expires_at", "TEXT NOT NULL DEFAULT ''"),
    ("deliveries", "claimed_at", "TEXT"),
    ("deliveries", "claim_token", "TEXT NOT NULL DEFAULT ''"),
    ("deliveries", "decision_id", "TEXT"),
    ("deliveries", "continue_after_reopen", "INTEGER NOT NULL DEFAULT 0"),
    ("deliveries", "after_delivery_id", "INTEGER"),
    ("attachment_deliveries", "decision_id", "TEXT"),
    ("attachment_deliveries", "next_attempt_at", "TEXT"),
    ("attachment_deliveries", "continue_after_reopen", "INTEGER NOT NULL DEFAULT 0"),
)


def utc_now(now: Optional[dt.datetime] = None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.timezone.utc)
    return now.astimezone(dt.timezone.utc)


def iso_utc(ts: Optional[dt.datetime] = None) -> str:
    return utc_now(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def dump_prefix_owner(text: str) -> Optional[str]:
    """The workspace a dump is addressed to by its typed "ops: ..." prefix. The prefix is a word the operator typed
    (a phone capitalises it: "Ops: ..."), matched against today's config aliases; it is not an owner. It can only
    name a workspace in today's config and is never compared with a stored row's owner."""
    return typed_prefix_owner(PREFIX_HEADER_RE.match(text))


def typed_prefix_owner(match: Optional["re.Match[str]"]) -> Optional[str]:
    """The one place a typed prefix (PREFIX_RE / PREFIX_HEADER_RE group 1) becomes a workspace id."""
    return PREFIX_TO_OWNER.get(match.group(1).lower()) if match else None


def workspace_named(name: str) -> Optional[str]:
    """The workspace a typed name stands for, by the rule Herdr Jump reads a space's name with (ownerKeyForSpace in
    shared/steer_bus.js): a configured id wins outright; otherwise a label or an alias counts only when exactly one
    workspace has it. A name two workspaces share, or none has, names nothing."""
    claimed = workspaces_named(name)
    return claimed[0] if len(claimed) == 1 else None


def workspaces_named(name: str) -> List[str]:
    """Every workspace a typed name can mean: the one whose id it is (an id wins outright), otherwise each one
    that has it as its label or an alias. Two or more is a shared name. workspace_named reads that as nobody;
    a reader that must not overlook an alternative (typed_workspace_pick) counts every one of them."""
    key = str(name or "").strip().lower()
    return [key] if key in OWNERS else list(TYPED_NAME_TO_OWNERS.get(key) or ())


# What must follow a workspace's name for the name to stand alone at the head of a typed reply: the end of the
# reply, a line break, or exactly ONE separator that is itself followed by whitespace or the end. The match is
# the separator and nothing more, so the note keeps whatever comes next ("Product: .env is missing"). A hyphen
# counts only when spaced on both sides ("Ops - they own it"); "Product.example", "Product..." and "B—FYI" are
# not picks.
_TYPED_PICK_AFTER_NAME_RE = re.compile(r"[ \t]*(?:\Z|\n)|[.,:;!?)](?=\s|\Z)|[ \t]*[–—](?=\s|\Z)|[ \t]+-(?=\s|\Z)")
# The same for a card's option letter, without the comma and its kin: "A." and "A: ..." answer the card, while
# "A, B or C?" and "I, for one, ..." are sentences.
_TYPED_PICK_AFTER_KEY_RE = re.compile(r"[ \t]*(?:\Z|\n)|[.:)](?=\s|\Z)|[ \t]*[–—](?=\s|\Z)|[ \t]+-(?=\s|\Z)")
# Where the first clause of the note ends: sentence punctuation followed by whitespace or the end, or a line break.
_TYPED_PICK_CLAUSE_END_RE = re.compile(r"[.!?;](?=\s|\Z)|\n")


def typed_workspace_pick(text: str, offered: Dict[str, str]) -> Tuple[Optional[str], str]:
    """A typed reply on a "Which workspace?" card, read as a tap when it clearly is one: (workspace, the rest of
    the reply). ``offered`` is the card's option letter -> workspace. (None, the whole reply) for anything less
    clear, which the caller keeps where it is today. A pick needs all of:

    - the reply opens with a workspace's name (workspace_named: id, label, or an alias only it has) or with the
      card's letter for one, and the card offers that workspace;
    - the name stands alone (_TYPED_PICK_AFTER_NAME_RE): "Product. Only they have the list", "product",
      "B: for the launch"; never "Product or ops?", "Product.example is down" or "B—FYI";
    - the first clause of what follows refers to no other workspace, whether the card offers it or not:
      "Product, or Personal?" and "Product, Personal." pick nothing. Neither does a second explicit pick by
      letter ("B. C."). A reference there is any name the head would read, found anywhere in the clause: the
      longest configured name (id, label or alias, also one with a symbol such as "#Sales") that is not part
      of a longer word (a hyphenated word is one word, so "product-ops" is not Ops). Its workspaces are
      workspaces_named: an id wins over another workspace's alias of the same word, and a name two workspaces
      share is an alternative for each of them ("Product, or crew?" picks nothing). Names are matched before
      the clause is ended, so punctuation inside a label ("! Support") never cuts the clause short of it.

    Only the separator is dropped from the note. Every offset is found in the reply as typed, never in a
    lowercased copy: lowercasing can change a string's length ("İ" becomes two code points)."""
    whole = str(text or "").strip()
    owner: Optional[str] = None
    after: Optional["re.Match[str]"] = None
    for end in _typed_name_ends(whole, 0):
        stands_alone = _TYPED_PICK_AFTER_NAME_RE.match(whole, end)
        if stands_alone:  # the longest name that stands alone is the one that was typed
            owner, after = workspace_named(whole[:end]), stands_alone
    if after is None:
        for key, key_owner in offered.items():
            end = _typed_letter_end(whole, 0, key)
            stands_alone = _TYPED_PICK_AFTER_KEY_RE.match(whole, end) if end is not None else None
            if stands_alone:
                owner, after = key_owner, stands_alone
                break
    if after is None or owner is None or owner not in offered.values():
        return None, whole
    note = whole[after.end():].strip()
    in_token = lambda i: 0 <= i < len(note) and _TYPED_TOKEN_CHAR_RE.match(note[i]) is not None  # noqa: E731
    # A name is complete where it is not part of a longer word: an end of it that is a word character must not
    # touch another one. An end that is a symbol ("#" in "#Sales") is its own edge, so the same labels are
    # found here as at the head.
    complete = lambda start, end: not (in_token(start) and in_token(start - 1)) and not (in_token(end - 1) and in_token(end))  # noqa: E731
    # Names are matched before the clause is ended: punctuation inside a matched label ("! Support") is part of
    # the label, and only punctuation outside one ends the first clause.
    pos = 0
    while pos < len(note):
        ends = [end for end in _typed_name_ends(note, pos) if complete(pos, end)]
        if ends:
            if set(workspaces_named(note[pos:ends[-1]])) - {owner}:
                return None, whole  # another workspace, or a name the picked one shares with another
            pos = ends[-1]
            continue
        if _TYPED_PICK_CLAUSE_END_RE.match(note, pos):
            break
        for key, key_owner in offered.items() if in_token(pos) and not in_token(pos - 1) else ():
            end = _typed_letter_end(note, pos, key)
            if end is not None and key_owner != owner and _TYPED_PICK_AFTER_KEY_RE.match(note, end):
                return None, whole  # a second explicit pick, by this card's letter and its separator
        pos += 1
    return owner, note


_TYPED_TOKEN_CHAR_RE = re.compile(r"[\w-]")


def _typed_letter_end(text: str, start: int, letter: str) -> Optional[int]:
    """Where a card's option ``letter`` ends when it is typed at ``text[start]`` (in either case), else None."""
    end = start + len(letter)
    return end if letter and text[start:end].lower() == letter.lower() else None


def _typed_name_ends(text: str, start: int) -> List[int]:
    """Where each configured workspace name (id, label or alias) that begins at ``text[start]`` ends, shortest
    first. The offsets are positions in ``text`` as typed: every candidate prefix is lowercased on its own and
    looked up, so a name whose lowercase form has another length is still found where it really ends."""
    names = {*OWNERS, *TYPED_NAME_TO_OWNERS}
    last = min(len(text), start + max(map(len, names), default=0))
    return [end for end in range(start + 1, last + 1) if text[start:end].lower() in names]


def router_route_owner(entry: Dict[str, Any]) -> Optional[str]:
    """The workspace a classifier route names: an id of today's config, exactly. The router is handed those ids, so
    its `owner` is a structured id and not typed text: an alias ('infra' for ops), another spelling or a value of
    another type routes nothing and the operator is asked instead."""
    return live_owner(entry.get("owner"))


def normalize_short_decision(text: str) -> Optional[str]:
    """Classify a short <=20-char reply as 'approve' or 'reject' (or None)."""
    cleaned = re.sub(r"[^a-zA-Z\s]", " ", text or "").lower()
    words = [w for w in cleaned.split() if w]
    if not words or len(" ".join(words)) > 20:
        return None
    if all(w in APPROVAL_WORDS for w in words):
        return "approve"
    if all(w in REJECT_WORDS for w in words):
        return "reject"
    return None


def validate_outbound_payload(text: str, media_path: Optional[str] = None) -> None:
    if not text or not text.strip():
        raise ValueError("text must be non-empty")
    if len(text) > MAX_OUTBOUND_TEXT:
        raise ValueError(f"text exceeds {MAX_OUTBOUND_TEXT} chars")
    if LOCAL_PATH_RE.search(text):
        raise ValueError("outbound text must not contain local filesystem paths")
    if media_path:
        ext = Path(media_path).suffix.lower()
        if ext in FORBIDDEN_ATTACHMENT_EXTS:
            raise ValueError(f"raw text attachment {ext!r} is disallowed; render a visual sheet image instead")


def _json_brace_delta(line: str) -> int:
    """Return net {/[ minus }/] delta on a line, ignoring characters inside double-quoted strings."""
    delta = 0
    in_str = False
    esc = False
    for ch in line:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            delta += 1
        elif ch in "}]":
            delta -= 1
    return delta


def normalize_context(
    context: str,
    *,
    max_chars: int = MAX_CONTEXT_TEXT,
    max_block_chars: int = MAX_CONTEXT_CODE_BLOCK_CHARS,
) -> str:
    """Strip/bound oversized raw code or JSON dumps and cap Steer card context cleanly."""
    raw = CONTROL_CHAR_RE.sub("", str(context or "")).strip()
    if not raw:
        return ""
    orig_len = len(raw)
    lines = raw.splitlines()
    out: List[str] = []
    i = 0
    n_lines = len(lines)
    while i < n_lines:
        line = lines[i]
        stripped = line.strip()
        # 1. Fenced code / copy blocks (``` ... ```)
        if stripped.startswith("```"):
            lang = fenced_block_lang(line)
            fence_lines = [line]
            i += 1
            while i < n_lines:
                fence_lines.append(lines[i])
                if lines[i].strip().startswith("```"):
                    i += 1
                    break
                i += 1
            block_text = "\n".join(fence_lines)
            block_limit = fenced_block_limit(
                lang,
                code_limit=max_block_chars,
                copy_limit=max(max_block_chars, MAX_CONTEXT_COPY_BLOCK_CHARS),
            )
            if len(block_text) > block_limit:
                if lang in COPY_PROSE_FENCE_LANGS:
                    out.append(
                        f"[Omitted oversized copy block ({len(block_text):,} chars) — keep under {block_limit:,} chars or link a doc instead.]"
                    )
                else:
                    out.append(
                        f"[Omitted oversized code block ({len(block_text):,} chars) — use ```copy for copy-ready prose or link a PR/doc instead.]"
                    )
            else:
                out.extend(fence_lines)
            continue

        # 2. Unfenced raw JSON object/array blocks (e.g., pasted manifest.json).
        # Strict single forward pass: every scanned line is consumed (i = j), preventing
        # quadratic rescanning on pathological unmatched openers.
        if (stripped.startswith("{") or (stripped.startswith("[") and "](" not in stripped)):
            depth = _json_brace_delta(stripped)
            json_lines = [line]
            j = i + 1
            if depth > 0:
                while j < n_lines and depth > 0:
                    nxt = lines[j].strip()
                    if nxt and nxt[0] not in '{}[]"0123456789-' and not nxt.startswith(("true", "false", "null")):
                        break
                    json_lines.append(lines[j])
                    depth += _json_brace_delta(lines[j])
                    j += 1
            block_text = "\n".join(json_lines)
            looks_json = ('":' in block_text or '": ' in block_text) or (
                stripped.startswith("{") and block_text.rstrip().endswith("}")
            ) or (stripped.startswith("[") and block_text.rstrip().endswith("]"))
            if len(block_text) > max_block_chars and looks_json:
                out.append(
                    f"[Omitted oversized JSON payload ({len(block_text):,} chars) — link a GitHub PR/blob instead.]"
                )
            else:
                out.extend(json_lines)
            i = j
            continue
        out.append(line)
        i += 1

    cleaned = "\n".join(out).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    suffix = (
        f"\n\n[Truncated from {orig_len:,} chars — keep Steer context under 800 chars "
        "and link GitHub PRs/blobs for full payloads.]"
    )
    budget = max(80, max_chars - len(suffix))
    head = cleaned[:budget]
    nl = head.rfind("\n")
    if nl >= int(budget * 0.6):
        head = head[:nl]
    else:
        sp = head.rfind(" ")
        if sp >= int(budget * 0.75):
            head = head[:sp]
    return (head.rstrip() + suffix)[:max_chars]


def sanitize_gate_prompt(text: str, max_chars: int = MAX_GATE_PROMPT_CHARS) -> str:
    cleaned = CONTROL_CHAR_RE.sub("", text or "")
    if len(cleaned) <= max_chars:
        return cleaned
    suffix = "\n[truncated to fit gate limit; read full text in Steer]"
    return cleaned[: max(1, max_chars - len(suffix))] + suffix


# HS94: generic refusal for a Balance Deck note that looks like it carries a credential (never echoes the note).
BALANCE_NOTE_REFUSED = f"note refused: it looks like it carries a credential; send secrets through {LOCAL_OWNER} directly"
CREDENTIAL_HELD_MSG = f"Held: credentials go through {LOCAL_OWNER} directly (not Desk)."


def validate_attached_links(raw: Any) -> List[str]:
    """Validate links attached in Steer; return exact URLs in order (deduped) or raise ValueError."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("links must be a list of URLs")
    if len(raw) > MAX_ATTACHED_LINKS:
        raise ValueError(f"at most {MAX_ATTACHED_LINKS} links allowed")
    urls: List[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            raise ValueError("each link must be a URL string")
        url = entry
        if not url or len(url) > MAX_ATTACHED_LINK_CHARS:
            raise ValueError(f"each link must be 1-{MAX_ATTACHED_LINK_CHARS} characters")
        if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in url):
            raise ValueError("links must not contain whitespace or control characters")
        if _has_backslash(url):
            raise ValueError("links must not contain a backslash (raw or %5C-encoded)")
        try:
            parts = urlsplit(url)
            hostname = parts.hostname
            parts.port  # noqa: B018 - raises ValueError on a malformed port
        except ValueError:
            raise ValueError("malformed link") from None
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc or not hostname:
            raise ValueError("links must be http:// or https:// URLs with a host")
        if "@" in parts.netloc:
            raise ValueError("links must not embed a username or password")
        if not LINK_AUTHORITY_RE.fullmatch(parts.netloc):
            raise ValueError("link host contains characters that are not allowed")
        secret_reason = screen_link_url(url)
        if secret_reason:
            # The URL is the secret: refuse before anything is stored or queued, and never echo it back.
            raise ValueError(f"link refused: it looks like it carries a credential ({secret_reason}); send it through {LOCAL_OWNER} directly")
        if url not in urls:
            urls.append(url)
    if urls and len(format_links_block(urls)) > MAX_ATTACHED_LINKS_BLOCK_CHARS:
        raise ValueError(f"attached links exceed {MAX_ATTACHED_LINKS_BLOCK_CHARS} characters in total")
    return urls


def attached_link_label(url: str) -> str:
    """Short chip label for an attached link (mirrors the Steer client's linkChipInfo)."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "Link"
    segs = [unquote(s) for s in parts.path.split("/") if s]
    frag = parts.fragment or ""
    if host == "linear.app" or host.endswith(".linear.app"):
        if len(segs) >= 3 and segs[1] == "issue" and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,9}-\d{1,7}", segs[2]):
            return segs[2].upper() + (" · comment" if frag.startswith("comment-") else "")
        if len(segs) >= 3 and segs[1] == "project":
            return "Project " + re.sub(r"-[0-9a-f]{8,}$", "", segs[2]).replace("-", " ")[:40]
        return "Linear"
    if host in ("github.com", "www.github.com"):
        if len(segs) >= 4 and segs[2] == "pull" and segs[3].isdigit():
            return f"PR #{segs[3]}"
        if len(segs) >= 4 and segs[2] == "issues" and segs[3].isdigit():
            return f"#{segs[3]}"
        if len(segs) >= 4 and segs[2] == "commit" and re.fullmatch(r"[0-9a-fA-F]{7,40}", segs[3]):
            return f"{segs[1]}@{segs[3][:7].lower()}"
        return "/".join(segs[:2]) or "GitHub"
    if host == "sentry.io" or host.endswith(".sentry.io"):
        if "issues" in segs:
            idx = segs.index("issues")
            if idx + 1 < len(segs):
                return f"Issue {segs[idx + 1][:24]}"
        return host
    bare = host[4:] if host.startswith("www.") else host
    tail = segs[-1] if segs else ""
    if not tail:
        return bare
    return f"{bare}/{'…/' if len(segs) > 1 else ''}{tail[:32]}"


def attached_link_entries(urls: List[str]) -> List[Dict[str, str]]:
    return [{"label": attached_link_label(u)[:80], "url": u, "kind": "link"} for u in urls]


def format_links_block(urls: List[str]) -> str:
    if not urls:
        return ""
    return "\nAttached links (full URLs):\n" + "\n".join(f"- {u}" for u in urls)


def attached_links_summary(urls: List[str]) -> str:
    """Concise body for a link-only dump or reply, e.g. 'Attached link CAK-2928 · comment'."""
    labels = [attached_link_label(u) for u in urls]
    noun = "link" if len(labels) == 1 else "links"
    return f"Attached {noun} " + ", ".join(labels)


def check_prompt_suffix_budget(urls: List[str], tail_chars: int = 0) -> None:
    """Raise ValueError when the link block plus TAIL_CHARS (local file paths) would crowd out the gate prompt."""
    suffix = len(format_links_block(urls)) + max(0, int(tail_chars))
    if suffix > MAX_GATE_PROMPT_CHARS - MIN_PROMPT_BODY_CHARS:
        raise ValueError("attached links and files are too long for one delivery; send fewer links or files")


def fit_prompt_with_links(prompt: str, urls: List[str], tail: str = "") -> str:
    """Fit PROMPT to the gate limit, then append the full-URL block (and TAIL) so links are never cut.

    The result never exceeds MAX_GATE_PROMPT_CHARS: an oversize suffix is refused, not squeezed.
    """
    block = format_links_block(urls)
    if not block and not tail:
        return sanitize_gate_prompt(prompt)
    check_prompt_suffix_budget(urls, len(tail))
    return sanitize_gate_prompt(prompt, max_chars=MAX_GATE_PROMPT_CHARS - len(block) - len(tail)) + block + tail


def split_gate_prompts(
    prompt: str,
    urls: Optional[List[str]] = None,
    tail: str = "",
    *,
    code: str = "",
    max_chars: int = MAX_GATE_PROMPT_CHARS,
    max_parts: int = 5,
) -> List[str]:
    """Split a long operator prompt cleanly across ordered gate-safe parts (<= max_chars each).

    - Short prompts (<= max_chars with links/tail) stay a single message, identical to fit_prompt_with_links.
    - Long prompts split on paragraph/line/word boundaries into up to max_parts ordered deliveries so
      business agents never lose the tail of long voice replies past the 3,800-char gate prompt cap.
    - Attached links and local file paths append to the final part (validated against suffix budget).
    """
    url_list = list(urls or [])
    block = format_links_block(url_list)
    tail_clean = CONTROL_CHAR_RE.sub("", tail or "")
    if block or tail_clean:
        check_prompt_suffix_budget(url_list, len(tail_clean))
    suffix_all = block + tail_clean
    cleaned = CONTROL_CHAR_RE.sub("", prompt or "")
    if len(cleaned) + len(suffix_all) <= max_chars:
        return [cleaned + suffix_all]

    max_parts = max(1, min(10, int(max_parts)))
    code_prefix = f"{code}, " if code else ""
    cont_prefix = f"Desk for {OWNER_NAME} ({code_prefix}continuation "
    hdr_cap = len(f"{cont_prefix}{max_parts}/{max_parts}):\n")
    ftr_cap = len(f"\n[continued in part {max_parts}/{max_parts}]")

    raw_parts: List[str] = []
    pos = 0
    total_len = len(cleaned)
    while pos < total_len and len(raw_parts) < max_parts:
        is_first = not raw_parts
        hdr_need = 0 if is_first else hdr_cap
        final_budget = max(80, max_chars - hdr_need - len(suffix_all))
        remaining = total_len - pos
        if len(raw_parts) == max_parts - 1:
            if remaining <= final_budget:
                raw_parts.append(cleaned[pos:])
            else:
                raw_parts.append(sanitize_gate_prompt(cleaned[pos:], max_chars=final_budget))
            pos = total_len
            break
        if remaining <= final_budget:
            raw_parts.append(cleaned[pos:])
            pos = total_len
            break
        part_budget = max(80, max_chars - hdr_need - ftr_cap)
        window = cleaned[pos : pos + part_budget]
        cut = window.rfind("\n\n")
        if cut < int(part_budget * 0.6):
            cut = window.rfind("\n")
        if cut < int(part_budget * 0.6):
            cut = window.rfind(" ")
        if cut < int(part_budget * 0.5):
            cut = len(window)
        piece = cleaned[pos : pos + cut].rstrip()
        if not piece:
            cut = len(window)
            piece = cleaned[pos : pos + cut]
        raw_parts.append(piece)
        pos += cut
        while pos < total_len and cleaned[pos] in (" ", "\t", "\n"):
            pos += 1

    total = len(raw_parts)
    if total == 1:
        return [raw_parts[0] + suffix_all]
    out: List[str] = []
    for idx, body in enumerate(raw_parts, 1):
        head = "" if idx == 1 else f"{cont_prefix}{idx}/{total}):\n"
        foot = suffix_all if idx == total else f"\n[continued in part {idx + 1}/{total}]"
        out.append(sanitize_gate_prompt(f"{head}{body}{foot}", max_chars=max_chars))
    return out


# HS111: Living Alert Card validation constants and helpers.
ALERT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{1,95}$")
TOPIC_MAX_REVISIONS = 10
FOLD_MAX_CODES = 20
FOLD_MAX_REASON_CHARS = 240
ACK_MAX_STATUS_CHARS = 140
ACK_MAX_TITLE_CHARS = 80

# Model families Steer can name. A card or ack carries the family of the agent that wrote it (stamped by the
# `steer` CLI from its own environment); anything else stores as "" and renders with no mark.
REVIEW_PROVIDERS = ("claude", "codex", "gemini")
PROVIDER_KEYS = (*REVIEW_PROVIDERS, "agy")
PROVIDER_LABELS: Dict[str, str] = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini"}
# What a /api/decide tap meant. The client sends one of these; the server stores it with the reply.
DECISION_INTENTS: Tuple[str, ...] = ("freshness", "visual", "second_opinion", "stress_test", "steer", "decision")
REVIEW_INTENTS: Tuple[str, ...] = ("second_opinion", "stress_test")
TARGET_PROVIDERS: Tuple[str, ...] = ("auto", "claude", "codex", "gemini", "all")
REVIEW_INTENT_WORDS: Dict[str, str] = {"second_opinion": "2nd opinion", "stress_test": "Stress-test"}
# Review intent -> workspace playbook id (system_status.WORKSPACE_HOOK_IDS) an operator can plug in.
REVIEW_HOOK_IDS: Dict[str, str] = {"second_opinion": "second-opinion", "stress_test": "stress-test"}
# Built-in rubrics used when the workspace has no playbook for the hook. The client never sends these.
REVIEW_HOOK_PROMPTS: Dict[str, str] = {
    "second_opinion": (
        "2nd opinion: run an independent pass on {who}. Weigh the tradeoffs from scratch without anchoring "
        "on the earlier rationale, then send ONE updated card (--parent {code}) with a clear rec and a short "
        "note on what changed and why."
    ),
    "stress_test": (
        "Stress-test: have {who} attack the current rec. Verify its claims against the live repo, docs or "
        "sources (cite file:line or a link; tag anything unverified), steelman it, then hunt failure modes, "
        "edge cases and rollback gaps. Send ONE upgraded card (--parent {code}) with the durable rec and a "
        "crisp delta, or say \"this holds\" if there are no blockers. Never manufacture findings."
    ),
}


def normalize_provider(raw: Any) -> str:
    """An allowlisted provider key or an empty string."""
    val = raw.strip().lower() if isinstance(raw, str) else ""
    return val if val in PROVIDER_KEYS else ""


def normalize_routine_id(raw: Any) -> str:
    """A valid playbook/routine slug (^[a-z0-9][a-z0-9._-]{0,63}$) or ""; never raises."""
    if not isinstance(raw, str):
        return ""
    val = raw.strip()
    return val if ROUTINE_ID_RE.fullmatch(val) else ""


def validate_routine_id(raw: Any) -> str:
    """Validate an optional routine_id slug; empty/None -> '', invalid -> ValueError."""
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str) or not ROUTINE_ID_RE.fullmatch(raw):
        raise ValueError("invalid routine_id")
    return raw


def validate_decision_intent(raw: Any) -> str:
    """"" for none, else an allowlisted DECISION_INTENTS value; ValueError on anything else."""
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str) or raw not in DECISION_INTENTS:
        raise ValueError("invalid intent")
    return raw


def validate_target_provider(raw: Any) -> str:
    """"" for none, else an allowlisted TARGET_PROVIDERS value; ValueError on anything else."""
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str) or raw not in TARGET_PROVIDERS:
        raise ValueError("invalid target_provider")
    return raw


def default_review_provider(chain: List[Dict[str, Any]], intent: str) -> str:
    """Server twin of SteerCore.defaultReviewProvider for target_provider "auto".

    ``chain`` is the card first, then its ancestors, each with provider / decision_intent / target_provider.
    A 2nd opinion goes to the first family that did not write the latest card; a stress-test goes to the
    first family not yet seen in the chain (the 3rd model), else again to one that did not write the latest.
    """
    latest = normalize_provider(chain[0].get("provider")) if chain else ""
    fallback = next((p for p in REVIEW_PROVIDERS if p != latest), REVIEW_PROVIDERS[0])
    if intent != "stress_test":
        return fallback
    seen = set()
    for row in chain:
        seen.add(normalize_provider(row.get("provider")))
        if row.get("decision_intent") in REVIEW_INTENTS:
            seen.add(normalize_provider(row.get("target_provider")))
    return next((p for p in REVIEW_PROVIDERS if p not in seen), fallback)


def review_reply_label(intent: str, target_provider: str) -> str:
    """The clean Thread text for a review tap: "2nd opinion (Claude)" or "Stress-test (all 3)"."""
    word = REVIEW_INTENT_WORDS.get(intent, "Steer")
    who = "all 3" if target_provider == "all" else PROVIDER_LABELS.get(target_provider, "")
    return f"{word} ({who})" if who else word


def review_prompt_line(code: str, intent: str, target_provider: str, hook_skill: Optional[str] = None) -> str:
    """The delivery-only review instructions: a validated workspace playbook, else the built-in rubric."""
    if intent not in REVIEW_INTENTS:
        return ""
    clean_code = str(code or "").strip().upper()
    c = clean_code if CARD_CODE_RE.fullmatch(clean_code) else "<CODE>"
    if target_provider == "all":
        who = "Claude, Codex and Gemini independently, then synthesize the three into one card"
    else:
        who = f"a {PROVIDER_LABELS.get(target_provider, 'different')} model (not the one that wrote {c})"
    hook = REVIEW_HOOK_IDS[intent]
    if isinstance(hook_skill, str) and REVIEW_SKILL_RE.fullmatch(hook_skill):
        return (
            f"Review hook `{hook}`: use the workspace `{hook_skill}` skill (SKILL.md) on {who}. "
            f"Send ONE card back with --parent {c}."
        )
    return REVIEW_HOOK_PROMPTS[intent].format(who=who, code=c)


REVIEW_SKILL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def format_steer_reply_hint(code: str, *, owner: Optional[str] = None, include_owner: bool = False, is_dump: bool = False) -> str:
    """Concise 1-line Steer CLI footer appended to outbound agent reply/dump/nudge envelopes."""
    clean_code = str(code or "").strip().upper()
    c = clean_code if CARD_CODE_RE.fullmatch(clean_code) else "<CODE>"
    ack_cmd = (
        f'steer ack {c} "<plain 1-line update>" --title "<5-6 word title>" --send'
        if is_dump
        else f'steer ack {c} "<plain 1-line update>" --send'
    )
    owner_flag = f" --owner {owner}" if include_owner and owner and re.fullmatch(r"[a-z][a-z0-9-]{0,23}", owner) else ""
    ack_cmd += owner_flag
    # ACK first: the cheapest useful move is a live progress line on the Working row, before any reply card.
    return (
        f"ACK: {ack_cmd} (plain English, max 140 chars, no SHAs/jargon; use --done only when finished). "
        f"Steer reply: steer ask|action|notice --parent {c} --topic <slug> --send{owner_flag} (add --closes for bundled items). "
        f'Owed until closed: steer done {c} --proof "<what shipped, where to check>"{owner_flag} or a card with --closes {c}.'
    )


def format_status_nudge(code: str, *, owner_flag: str = "") -> str:
    """The ask at the end of every status nudge: close it with proof now, or record a wait with its due time.

    A nudge once asked "what moved?" and for a follow-up card, and agents answered with a notice that closed nothing.
    It asks for a close or a wait instead, never for a notice. Each command is whole and runnable as printed once
    its <...> slots are filled: `steer done --proof` sends at once, the ack carries --send, and both keep the
    owner flag."""
    clean_code = str(code or "").strip().upper()
    c = clean_code if CARD_CODE_RE.fullmatch(clean_code) else "<CODE>"
    return (
        f'If finished, close it now: `steer done {c} --proof "<what shipped, where to check>"{owner_flag}`. '
        f'If not, record the wait: `steer ack {c} "<next step> by <time>" --until "<time>" --send{owner_flag}`. '
        f"A notice never closes {c}."
    )


def validate_topic_key(topic_key: Any) -> str:
    if not isinstance(topic_key, str) or not TOPIC_KEY_RE.fullmatch(topic_key):
        raise ValueError("invalid topic_key")
    return topic_key
ALERT_SHORT_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,47}$")
ALERT_ROLE_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
ALERT_STATUS_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
ALERT_ISO_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})$")
ALERT_HTML_TAG_RE = re.compile(r"<\s*/?\s*[a-zA-Z!/?]")
ALERT_SEVERITIES = ("urgent", "watch", "resolved")
ALERT_SEV_RANK = {"resolved": 0, "watch": 1, "urgent": 2}
# "monitor" = any provider-agnostic living alert sent with `steer alert` (disk, backups, billing, store, ads, cron).
ALERT_SOURCES = frozenset({"sentry", "incident-watch", "monitor"})
ALERT_HISTORY_EVENTS = frozenset({
    "opened", "escalated", "updated", "woke", "breakdown", "resolved", "reopened", "quota_skipped", "breaker",
    "closeout_requested",
})
ALERT_META_ALLOWED_KEYS = frozenset({
    "alert_key", "severity", "short_id", "events", "users", "first_seen", "last_seen",
    "owner_role", "owner_label", "wake_status", "woke_at", "source",
    "issue_count", "issue_ids", "breakdown", "history",
    "cycle", "breakdown_notified_cycle",
})
ALERT_BREAKDOWN_ALLOWED_KEYS = frozenset({
    "body", "context", "links", "sender", "sender_label", "updated_at", "subject",
})
ALERT_HISTORY_ALLOWED_KEYS = frozenset({"at", "event", "label", "severity"})
ALERT_MAX_HISTORY = 10
ALERT_MAX_LINKS = 10
ALERT_MAX_COUNT = 10**15
_ALERT_ACRONYMS = {"qa": "QA", "cro": "CRO", "seo": "SEO", "pm": "PM", "ops": "Ops", "ui": "UI", "api": "API", "sre": "SRE"}


def humanize_alert_role(role: str, owner: str = "") -> str:
    """Turn a role slug like 'product-proj-code-quality' into 'Code Quality'."""
    raw = CONTROL_CHAR_RE.sub("", str(role or "")).strip().lower()
    if not raw:
        return owner.title() if owner else "Team"
    biz_label = WORKSPACE_LABELS.get(owner, owner.replace("-", " ").title() if owner else "")
    if owner and raw == f"{owner}-orchestrator":
        return f"{biz_label} Orchestrator"
    slug = raw
    if owner and slug.startswith(f"{owner}-proj-"):
        slug = slug[len(f"{owner}-proj-"):]
    elif owner and slug.startswith(f"{owner}-"):
        slug = slug[len(f"{owner}-"):]
    elif "-proj-" in slug:
        slug = slug.split("-proj-", 1)[1]
    parts = [p for p in re.split(r"[-_]+", slug) if p]
    if not parts:
        return biz_label or "Team"
    words = [_ALERT_ACRONYMS.get(p, p.title()) for p in parts]
    return " ".join(words)[:80]


def validate_alert_key(alert_key: Any) -> str:
    if not isinstance(alert_key, str) or not ALERT_KEY_RE.fullmatch(alert_key):
        raise ValueError("invalid alert_key")
    return alert_key


def _validate_alert_plain_str(val: Any, name: str, max_len: int, *, forbid_html: bool = True) -> str:
    if not isinstance(val, str):
        raise ValueError(f"alert_meta.{name} must be a string")
    cleaned = CONTROL_CHAR_RE.sub("", val).strip()
    if len(cleaned) > max_len:
        raise ValueError(f"alert_meta.{name} exceeds {max_len} chars")
    if forbid_html and ALERT_HTML_TAG_RE.search(cleaned):
        raise ValueError(f"alert_meta.{name} must not contain raw HTML")
    return cleaned


def _validate_alert_int(val: Any, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < 0 or val > ALERT_MAX_COUNT:
        raise ValueError(f"alert_meta.{name} must be a non-negative integer")
    return val


def _validate_alert_iso(val: Any, name: str) -> Optional[str]:
    if val is None or val == "":
        return None
    if not isinstance(val, str) or len(val) > 40 or not ALERT_ISO_RE.fullmatch(val):
        raise ValueError(f"alert_meta.{name} must be a valid ISO-8601 timestamp")
    return val


def _validate_alert_links(raw_links: Any, *, field_name: str = "links") -> List[Dict[str, str]]:
    if raw_links is None:
        return []
    if not isinstance(raw_links, list):
        raise ValueError(f"{field_name} must be a list")
    if len(raw_links) > ALERT_MAX_LINKS:
        raise ValueError(f"{field_name} exceeds {ALERT_MAX_LINKS} entries")
    urls_to_check: List[str] = []
    entries: List[Dict[str, str]] = []
    seen: set[str] = set()
    for lk in raw_links:
        if not isinstance(lk, dict):
            raise ValueError(f"each entry in {field_name} must be an object")
        url = str(lk.get("url") or "").strip()
        if not url:
            raise ValueError(f"link url in {field_name} must be non-empty")
        urls_to_check.append(url)
        label = CONTROL_CHAR_RE.sub("", str(lk.get("label") or attached_link_label(url))).strip()[:80]
        kind_lk = str(lk.get("kind") or "link").strip().lower()
        if kind_lk not in ("project", "issue", "pr", "link"):
            kind_lk = "link"
        norm = url.rstrip("/").lower()
        if norm in seen:
            continue
        seen.add(norm)
        entries.append({"label": label or "Link", "url": url, "kind": kind_lk})
    # Enforce full URL + credential/capability screening on every link
    validate_attached_links(urls_to_check)
    return entries


def _merge_validated_links(existing: List[Dict[str, str]], incoming: List[Dict[str, str]]) -> List[Dict[str, str]]:
    merged: List[Dict[str, str]] = []
    seen: set[str] = set()
    for lk in list(existing or []) + list(incoming or []):
        if not isinstance(lk, dict):
            continue
        url = str(lk.get("url") or "").strip()
        if not url:
            continue
        norm = url.rstrip("/").lower()
        if norm in seen:
            continue
        seen.add(norm)
        merged.append({
            "label": str(lk.get("label") or attached_link_label(url)).strip()[:80] or "Link",
            "url": url,
            "kind": lk.get("kind") if lk.get("kind") in ("project", "issue", "pr", "link") else "link",
        })
        if len(merged) >= ALERT_MAX_LINKS:
            break
    return merged


def _best_effort_stderr(message: str) -> None:
    """A diagnostic that can never raise: a closed or broken stderr must not roll back the work it reports on."""
    try:
        print(message, file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001 - diagnostics are best-effort by contract
        pass


ALERT_WOKE_BEFORE_OPEN_SUFFIX = " (before this card opened)"
ALERT_HISTORY_LABEL_MAX = 120


def _alert_history_ts(entry: Any) -> Optional[dt.datetime]:
    at = entry.get("at") if isinstance(entry, dict) else None
    if not isinstance(at, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _woke_before_open_label(label: str) -> str:
    """The wake label plus the pre-open note, clipping the original label so the note always fits the cap."""
    if label.endswith(ALERT_WOKE_BEFORE_OPEN_SUFFIX):
        return label
    room = ALERT_HISTORY_LABEL_MAX - len(ALERT_WOKE_BEFORE_OPEN_SUFFIX)
    if len(label) > room:
        label = label[:room - 1].rstrip() + "\u2026"
    return label + ALERT_WOKE_BEFORE_OPEN_SUFFIX


def order_alert_history(entries: List[Any]) -> List[Any]:
    """A living Alert's timeline in true time order (stable for equal times; unparseable times keep their slot).

    A producer can wake the owner for the same issue before the card itself opens (a Sentry alert is woken at
    once but only carded once it is still active 15m later), so that wake sorts above "Opened" and says so.
    """
    stamped = [(_alert_history_ts(e), i, e) for i, e in enumerate(entries)]
    known = sorted((t, i) for t, i, _ in stamped if t is not None)
    slots = iter(known)
    order = [i if t is None else next(slots)[1] for t, i, _ in stamped]
    out = [entries[i] for i in order]
    opened_at = next((_alert_history_ts(e) for e in out
                      if isinstance(e, dict) and e.get("event") == "opened" and _alert_history_ts(e)), None)
    if opened_at is not None:
        for idx, e in enumerate(out):
            if not isinstance(e, dict) or e.get("event") != "woke" or not isinstance(e.get("label"), str):
                continue
            woke_at = _alert_history_ts(e)
            if woke_at is not None and woke_at < opened_at:
                out[idx] = {**e, "label": _woke_before_open_label(e["label"])}
    return out


def _validate_alert_history(raw: Any) -> List[Dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("alert_meta.history must be a list")
    out: List[Dict[str, Any]] = []
    for entry in raw[-ALERT_MAX_HISTORY:]:
        if not isinstance(entry, dict):
            raise ValueError("alert_meta.history entries must be objects")
        extra = set(entry.keys()) - ALERT_HISTORY_ALLOWED_KEYS
        if extra:
            raise ValueError(f"unexpected alert_meta.history keys: {sorted(extra)}")
        at = _validate_alert_iso(entry.get("at"), "history.at")
        if not at:
            raise ValueError("alert_meta.history.at is required")
        event = entry.get("event")
        if not isinstance(event, str) or event not in ALERT_HISTORY_EVENTS:
            raise ValueError("invalid alert_meta.history.event")
        label = _validate_alert_plain_str(entry.get("label"), "history.label", ALERT_HISTORY_LABEL_MAX, forbid_html=True)
        if not label:
            raise ValueError("alert_meta.history.label is required")
        item: Dict[str, Any] = {"at": at, "event": event, "label": label}
        if "severity" in entry and entry["severity"] is not None:
            sev = entry["severity"]
            if not isinstance(sev, str) or sev not in ALERT_SEVERITIES:
                raise ValueError("invalid alert_meta.history.severity")
            item["severity"] = sev
        out.append(item)
    return order_alert_history(out)


def _validate_alert_breakdown(raw: Any) -> Optional[Dict[str, Any]]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("alert_meta.breakdown must be an object")
    extra = set(raw.keys()) - ALERT_BREAKDOWN_ALLOWED_KEYS
    if extra:
        raise ValueError(f"unexpected alert_meta.breakdown keys: {sorted(extra)}")
    body = str(raw.get("body") or "")
    validate_outbound_payload(body)
    if credential_like_with_urls(body):
        raise ValueError("breakdown body contains credential-like material")
    ctx_raw = str(raw.get("context") or "")
    if len(ctx_raw) > MAX_RAW_CONTEXT_CHARS:
        raise ValueError(f"breakdown context exceeds {MAX_RAW_CONTEXT_CHARS} chars")
    if ctx_raw and LOCAL_PATH_RE.search(ctx_raw):
        raise ValueError("breakdown context must not contain local filesystem paths")
    if credential_like_with_urls(ctx_raw):
        raise ValueError("breakdown context contains credential-like material")
    ctx = normalize_context(ctx_raw) if ctx_raw.strip() else ""
    links = _validate_alert_links(raw.get("links"), field_name="alert_meta.breakdown.links")
    out: Dict[str, Any] = {"body": body.strip(), "context": ctx, "links": links}
    if "sender" in raw and raw["sender"] is not None:
        sender = str(raw["sender"]).strip().lower()
        if sender and not ALERT_ROLE_RE.fullmatch(sender):
            raise ValueError("invalid alert_meta.breakdown.sender")
        out["sender"] = sender
    if "sender_label" in raw and raw["sender_label"] is not None:
        out["sender_label"] = _validate_alert_plain_str(raw["sender_label"], "breakdown.sender_label", 80, forbid_html=True)
    if "subject" in raw and raw["subject"] is not None:
        subj = CONTROL_CHAR_RE.sub("", str(raw["subject"])).strip()[:120]
        if credential_like_with_urls(subj):
            raise ValueError("breakdown subject contains credential-like material")
        if subj and LOCAL_PATH_RE.search(subj):
            raise ValueError("breakdown subject must not contain local filesystem paths")
        out["subject"] = subj
    updated_at = _validate_alert_iso(raw.get("updated_at"), "breakdown.updated_at")
    if updated_at:
        out["updated_at"] = updated_at
    return out


def validate_alert_meta(raw: Any, *, expected_key: Optional[str] = None) -> Dict[str, Any]:
    """Validate structured alert metadata with strict key allowlist, types, bounds and no raw HTML in structural fields."""
    if not isinstance(raw, dict):
        raise ValueError("alert_meta must be an object")
    extra = set(raw.keys()) - ALERT_META_ALLOWED_KEYS
    if extra:
        raise ValueError(f"unexpected alert_meta keys: {sorted(extra)}")
    key = validate_alert_key(raw.get("alert_key"))
    if expected_key is not None and key != expected_key:
        raise ValueError("alert_meta.alert_key must match alert_key")
    sev = raw.get("severity")
    if not isinstance(sev, str) or sev not in ALERT_SEVERITIES:
        raise ValueError("alert_meta.severity must be one of urgent, watch, resolved")
    out: Dict[str, Any] = {"alert_key": key, "severity": sev}
    if "short_id" in raw and raw["short_id"] is not None:
        sid = raw["short_id"]
        if not isinstance(sid, str) or (sid != "" and not ALERT_SHORT_ID_RE.fullmatch(sid)):
            raise ValueError("invalid alert_meta.short_id")
        out["short_id"] = sid
    if "events" in raw and raw["events"] is not None:
        out["events"] = _validate_alert_int(raw["events"], "events")
    if "users" in raw and raw["users"] is not None:
        out["users"] = _validate_alert_int(raw["users"], "users")
    if "issue_count" in raw and raw["issue_count"] is not None:
        out["issue_count"] = _validate_alert_int(raw["issue_count"], "issue_count")
    if "issue_ids" in raw and raw["issue_ids"] is not None:
        if not isinstance(raw["issue_ids"], list) or len(raw["issue_ids"]) > 10:
            raise ValueError("alert_meta.issue_ids must be a list of at most 10 short ids")
        clean_ids: List[str] = []
        for sid in raw["issue_ids"]:
            if not isinstance(sid, str) or not ALERT_SHORT_ID_RE.fullmatch(sid):
                raise ValueError("invalid entry in alert_meta.issue_ids")
            clean_ids.append(sid)
        out["issue_ids"] = clean_ids
    for ts_field in ("first_seen", "last_seen", "woke_at"):
        if ts_field in raw:
            out[ts_field] = _validate_alert_iso(raw[ts_field], ts_field)
    if "owner_role" in raw and raw["owner_role"] is not None:
        role = raw["owner_role"]
        if not isinstance(role, str) or (role != "" and not ALERT_ROLE_RE.fullmatch(role)):
            raise ValueError("invalid alert_meta.owner_role")
        out["owner_role"] = role
    if "owner_label" in raw and raw["owner_label"] is not None:
        out["owner_label"] = _validate_alert_plain_str(raw["owner_label"], "owner_label", 80, forbid_html=True)
    if "wake_status" in raw and raw["wake_status"] is not None:
        ws = raw["wake_status"]
        if not isinstance(ws, str) or (ws != "" and not ALERT_STATUS_RE.fullmatch(ws)):
            raise ValueError("invalid alert_meta.wake_status")
        out["wake_status"] = ws
    source = raw.get("source", "sentry")
    if not isinstance(source, str) or source not in ALERT_SOURCES:
        raise ValueError("invalid alert_meta.source")
    out["source"] = source
    if "breakdown" in raw and raw["breakdown"] is not None:
        out["breakdown"] = _validate_alert_breakdown(raw["breakdown"])
    if "history" in raw and raw["history"] is not None:
        out["history"] = _validate_alert_history(raw["history"])
    if "cycle" in raw and raw["cycle"] is not None:
        cyc = _validate_alert_int(raw["cycle"], "cycle")
        if cyc < 1:
            raise ValueError("alert_meta.cycle must be >= 1")
        out["cycle"] = cyc
    else:
        out["cycle"] = 1
    if "breakdown_notified_cycle" in raw and raw["breakdown_notified_cycle"] is not None:
        out["breakdown_notified_cycle"] = _validate_alert_int(
            raw["breakdown_notified_cycle"], "breakdown_notified_cycle"
        )
    else:
        out["breakdown_notified_cycle"] = 0
    return out


# The items indexes, recreated inside the kind-check rebuild transaction (same statements as INDEXES_SQL).
ITEMS_INDEX_DDL: Tuple[str, ...] = tuple(
    stmt.strip() for stmt in INDEXES_SQL.split(";") if stmt.strip() and " ON items(" in stmt
)


def _migrate_items_kind_check_if_needed(conn: sqlite3.Connection) -> bool:
    """Safely migrate legacy items tables lacking 'action' in CHECK(kind IN (...)).

    Runs atomically under BEGIN IMMEDIATE with a recheck under the write lock,
    preserves sqlite_sequence high-water mark even when max-id rows were deleted,
    recreates ALL items indexes (including living-alert uniqueness) inside the
    same transaction before COMMIT, and verifies PRAGMA foreign_key_check.
    Returns True if migration ran, False if already migrated.
    """
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='items'").fetchone()
    if row is None or "'action'" in str(row["sql"] or ""):
        return False
    prev_fk = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    migrated = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        # Recheck schema UNDER the write lock so concurrent openers cannot race or double-migrate.
        row_locked = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='items'").fetchone()
        if row_locked is None or "'action'" in str(row_locked["sql"] or ""):
            conn.execute("ROLLBACK")
            return False

        # Preserve AUTOINCREMENT high-water mark before dropping items (even if highest prior row was deleted).
        old_seq = 0
        has_seq_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
        ).fetchone()
        if has_seq_tbl is not None:
            seq_row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'items'").fetchone()
            if seq_row is not None and seq_row["seq"] is not None:
                old_seq = int(seq_row["seq"])
        max_id_row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM items").fetchone()
        max_id = int(max_id_row["max_id"]) if max_id_row is not None else 0
        target_seq = max(old_seq, max_id)

        existing_cols = [r["name"] for r in conn.execute("PRAGMA table_info(items)").fetchall()]
        conn.execute(
            """
            CREATE TABLE items_migrated (""" + ITEMS_COLUMNS_SQL + """)
            """
        )
        new_cols = {r["name"] for r in conn.execute("PRAGMA table_info(items_migrated)").fetchall()}
        shared = [c for c in existing_cols if c in new_cols]
        col_list = ", ".join(shared)
        conn.execute(f"INSERT INTO items_migrated ({col_list}) SELECT {col_list} FROM items")
        conn.execute("DROP TABLE items")
        conn.execute("ALTER TABLE items_migrated RENAME TO items")

        # Restore sqlite_sequence high-water mark atomically BEFORE COMMIT so AUTOINCREMENT never rewinds.
        if target_seq > 0:
            cur_seq_row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'items'").fetchone()
            if cur_seq_row is not None:
                if int(cur_seq_row["seq"] or 0) < target_seq:
                    conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'items'", (target_seq,))
            else:
                conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('items', ?)", (target_seq,))

        # Recreate ALL items indexes (including living-alert uniqueness) INSIDE the same tx before COMMIT.
        for idx_sql in ITEMS_INDEX_DDL:
            conn.execute(idx_sql)

        # Verify FK integrity for items (outgoing + every table referencing items) inside the tx before COMMIT.
        # Note: avoids database-wide PRAGMA foreign_key_check choking on pre-HS117 inbound(rowid) schema mismatch.
        fk_violations = conn.execute("PRAGMA foreign_key_check(items)").fetchall()
        if fk_violations:
            raise RuntimeError(f"foreign_key_check(items) failed during migration ({len(fk_violations)} violation(s))")
        tbl_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for t_row in tbl_rows:
            t_name = str(t_row["name"])
            if t_name == "items":
                continue
            q_tbl = '"' + t_name.replace('"', '""') + '"'
            for fk in conn.execute(f"PRAGMA foreign_key_list({q_tbl})").fetchall():
                if str(fk["table"] or "").lower() != "items":
                    continue
                from_col = '"' + str(fk["from"]).replace('"', '""') + '"'
                to_col = '"' + str(fk["to"] or "id").replace('"', '""') + '"'
                orphan = conn.execute(
                    f"SELECT 1 FROM {q_tbl} WHERE {from_col} IS NOT NULL "
                    f"AND {from_col} NOT IN (SELECT {to_col} FROM items) LIMIT 1"
                ).fetchone()
                if orphan is not None:
                    raise RuntimeError(f"foreign key integrity violation in {t_name}.{fk['from']} -> items")

        conn.execute("COMMIT")
        migrated = True
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.execute(f"PRAGMA foreign_keys = {'ON' if prev_fk else 'OFF'}")
    return migrated


DELIVERIES_INDEX_DDL: Tuple[str, ...] = tuple(
    stmt.strip() for stmt in INDEXES_SQL.split(";") if stmt.strip() and " ON deliveries(" in stmt
)


def _migrate_deliveries_status_check_if_needed(conn: sqlite3.Connection) -> bool:
    """Rebuild a legacy deliveries table whose CHECK(status) lacks 'dismissed' (or 'sending'), in one transaction.

    Idempotent: a table that already allows 'dismissed' is left alone. Runs under BEGIN IMMEDIATE with a recheck
    under the write lock, copies every shared column, keeps the AUTOINCREMENT sqlite_sequence high-water mark even
    when the highest prior delivery row was deleted (so after_delivery_id bindings never collide with recycled IDs),
    and recreates the deliveries indexes before COMMIT. Rows are copied as they are (no foreign-key pruning), so an old
    orphaned row is preserved rather than blocking the daemon from opening its database.
    """
    tbl_sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='deliveries'").fetchone()
    if tbl_sql is None or "'dismissed'" in str(tbl_sql[0] or ""):
        return False
    prev_fk = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    migrated = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        # Recheck schema and read columns UNDER the write lock so concurrent openers cannot race.
        row_locked = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='deliveries'").fetchone()
        if row_locked is None or "'dismissed'" in str(row_locked[0] or ""):
            conn.execute("ROLLBACK")
            return False

        # Preserve AUTOINCREMENT high-water mark before dropping deliveries (even if max-id row was deleted).
        old_seq = 0
        has_seq_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
        ).fetchone()
        if has_seq_tbl is not None:
            seq_row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'deliveries'").fetchone()
            if seq_row is not None and seq_row["seq"] is not None:
                old_seq = int(seq_row["seq"])
        max_id_row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM deliveries").fetchone()
        max_id = int(max_id_row["max_id"]) if max_id_row is not None else 0
        target_seq = max(old_seq, max_id)

        old_cols = [r["name"] for r in conn.execute("PRAGMA table_info(deliveries)").fetchall()]
        conn.execute("CREATE TABLE deliveries_v2 (" + DELIVERIES_COLUMNS_SQL + ")")
        new_cols = {r["name"] for r in conn.execute("PRAGMA table_info(deliveries_v2)").fetchall()}
        col_list = ", ".join(c for c in old_cols if c in new_cols)
        conn.execute(f"INSERT INTO deliveries_v2({col_list}) SELECT {col_list} FROM deliveries")
        conn.execute("DROP TABLE deliveries")
        conn.execute("ALTER TABLE deliveries_v2 RENAME TO deliveries")

        # Restore sqlite_sequence high-water mark atomically BEFORE COMMIT so AUTOINCREMENT never rewinds.
        if target_seq > 0:
            cur_seq_row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'deliveries'").fetchone()
            if cur_seq_row is not None:
                if int(cur_seq_row["seq"] or 0) < target_seq:
                    conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'deliveries'", (target_seq,))
            else:
                conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('deliveries', ?)", (target_seq,))

        # DROP TABLE took the deliveries indexes with it; recreate them inside the same transaction.
        for idx_sql in DELIVERIES_INDEX_DDL:
            conn.execute(idx_sql)

        conn.execute("COMMIT")
        migrated = True
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.execute(f"PRAGMA foreign_keys = {'ON' if prev_fk else 'OFF'}")
    return migrated


def _migrate_feed_votes(conn: sqlite3.Connection) -> None:
    def needs_migration() -> bool:
        return not any(row["name"] == "quality_flag" for row in conn.execute("PRAGMA table_info(feed_votes)"))

    if not needs_migration():
        return
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        if not needs_migration():
            return
        conn.execute("ALTER TABLE feed_votes RENAME TO feed_votes_legacy")
        conn.execute(FEED_VOTES_TABLE_SQL)
        conn.execute("""
            INSERT INTO feed_votes(id, item_id, kind, vote, note, created_at)
            SELECT id, item_id, kind, vote, note, created_at FROM feed_votes_legacy
        """)
        conn.execute("DROP TABLE feed_votes_legacy")


def open_db(db_path: Path = DEFAULT_DB) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(db_path.parent, 0o700)
    except OSError:
        pass
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    # 1. Tables only: every column current, no indexes (see TABLES_SQL / INDEXES_SQL).
    conn.executescript(TABLES_SQL)
    # 2. Table rebuilds for old CHECK constraints (they copy shared columns only).
    _migrate_items_kind_check_if_needed(conn)
    _migrate_deliveries_status_check_if_needed(conn)
    _migrate_feed_votes(conn)
    # 3. Additive columns for databases created by older releases.
    cols_by_table: Dict[str, set] = {}
    for table, column, decl in ADDITIVE_COLUMNS:
        if table not in cols_by_table:
            cols_by_table[table] = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols_by_table[table]:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            except sqlite3.OperationalError as exc:
                if str(exc) != f"duplicate column name: {column}":
                    raise
            cols_by_table[table].add(column)
    # 4. Indexes last, once every column they name exists.
    conn.executescript(INDEXES_SQL)
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (OWED_SINCE_META_KEY, iso_utc()))
    conn.commit()
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
    return conn


READ_BUSY_TIMEOUT_MS = 2000
# Writers fail fast instead of hanging 30 s, so the PWA offline queue takes over cleanly.
WRITE_BUSY_TIMEOUT_MS = 4000


def connect_db(
    db_path: Path = DEFAULT_DB,
    *,
    read_only: bool = False,
    synchronous: str = "FULL",
    busy_timeout_ms: Optional[int] = None,
) -> sqlite3.Connection:
    """Light per-request connection to a DB that open_db() already initialized: zero DDL, zero INSERTs.

    Read-only connections set query_only and never take the WAL write lock. Write connections keep
    synchronous=FULL by default (dumps, decisions, card mutations); pass "NORMAL" only for presence/ack.
    """
    if synchronous not in ("FULL", "NORMAL"):
        raise ValueError(f"unsupported synchronous mode: {synchronous!r}")
    if busy_timeout_ms is None:
        busy_ms = READ_BUSY_TIMEOUT_MS if read_only else WRITE_BUSY_TIMEOUT_MS
    else:
        busy_ms = max(0, int(busy_timeout_ms))
    # mode=rw: a missing DB is an error here, never a silently created empty file.
    uri = Path(db_path).resolve().as_uri() + "?mode=rw"
    conn = sqlite3.connect(uri, uri=True, timeout=busy_ms / 1000.0)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {busy_ms}")
    conn.execute("PRAGMA foreign_keys = ON")
    if read_only:
        conn.execute("PRAGMA query_only = ON")
    else:
        conn.execute(f"PRAGMA synchronous = {synchronous}")
    return conn


def _next_code(conn: sqlite3.Connection, letter: str) -> str:
    rows = conn.execute(
        "SELECT code FROM items WHERE code LIKE ? ",
        (f"{letter}%",),
    ).fetchall()
    highest = 0
    for r in rows:
        suffix = r["code"][len(letter):]
        if suffix.isdigit():
            highest = max(highest, int(suffix))
    seq_key = f"code_seq:{letter}"
    seq_row = conn.execute("SELECT value FROM meta WHERE key = ?", (seq_key,)).fetchone()
    if seq_row is not None:
        try:
            highest = max(highest, int(str(seq_row["value"]).strip()))
        except ValueError:
            pass
    nxt = highest + 1
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = CAST(MAX(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER)) AS TEXT)",
        (seq_key, str(nxt)),
    )
    return f"{letter}{nxt}"


def _clean_hc_env() -> Dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("HC_")}


def _proc_uid_and_start(pid: int) -> Optional[Tuple[int, str]]:
    """Return (uid, starttime_field) for a local process, or None if unavailable."""
    try:
        st_path = Path(f"/proc/{pid}/status")
        uid = None
        for line in st_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("Uid:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    uid = int(parts[1])
                break
        if uid is None:
            return None
        stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        rparen = stat_txt.rfind(")")
        if rparen < 0:
            return None
        fields = stat_txt[rparen + 2 :].split()
        if len(fields) < 20:
            return None
        return uid, fields[19]
    except (OSError, ValueError):
        return None


EXE_OUTSIDE_ROOTS = "executable is outside every allowed install folder"


def _verify_local_agent_exe(
    pid: int,
    app: str,
    prefixes: Optional[Dict[str, Tuple[Path, ...]]] = None,
    *,
    trusted_root_prefix: Optional[str] = None,
    versioned_roots: Optional[Dict[str, Tuple[Path, ...]]] = None,
) -> Optional[Tuple[str, Tuple[int, int]]]:
    """Verify /proc/<pid>/exe resolves inside a reviewed install prefix for APP with matching basename."""
    return _check_local_agent_exe(pid, app, prefixes, trusted_root_prefix=trusted_root_prefix,
                                  versioned_roots=versioned_roots)[0]


def _versioned_exe_refusal(
    app: str,
    exe_resolved: Path,
    exe_mode: int,
    allowed_roots: Tuple[Path, ...],
    versioned_roots: Optional[Dict[str, Tuple[Path, ...]]],
    *,
    named: bool,
) -> str:
    """The versioned-folder rule for APP's executable, '' when it passes, else the reason.

    A versioned install folder holds only direct, version-named builds (e.g. "2.1.346"): anything else at any depth
    below it is refused, even an executable named like the app (`named`) that another allowed folder would cover.
    A version-named executable passes only directly inside such a folder that is also an allowed folder, owned by
    the user or root and not group- or world-writable, and only when the executable itself is not group- or
    world-writable. Never EXE_OUTSIDE_ROOTS: trusting the executable's own folder would not let it through."""
    roots = (VERSIONED_LOCAL_AGENT_EXE_ROOTS if versioned_roots is None else versioned_roots).get(app) or ()
    version_named = not named and bool(VERSIONED_EXE_BASENAME_RE.fullmatch(exe_resolved.name))
    if not roots:
        return "" if named else f"executable name is not {app}"
    containing: List[Tuple[Path, Optional[os.stat_result]]] = []
    for root in roots:
        try:
            rr = root.resolve(strict=True)
            st_root: Optional[os.stat_result] = os.stat(rr)
        except FileNotFoundError:
            continue  # a versioned folder that does not exist holds nothing
        except (OSError, RuntimeError):  # Python 3.11/3.12 raise RuntimeError on a symlink loop
            # Unusable (unreadable, a loop): it authorizes nothing; judge by its own path and fail closed below.
            rr, st_root = root.absolute(), None
        if rr in exe_resolved.parents:
            containing.append((rr, st_root))
    if not containing:
        return "" if named else (f"a version-named executable must sit directly in {app}'s versioned install folder"
                                 if version_named else f"executable name is not {app}")
    rr, st_root = containing[0]
    if not version_named or exe_resolved.parent != rr:
        return f"{app}'s versioned install folder accepts only version-named builds directly inside it"
    if st_root is None:
        return "versioned install folder could not be read"
    allowed_resolved = set()
    for root in allowed_roots:
        try:
            allowed_resolved.add(root.resolve(strict=True))
        except (OSError, RuntimeError):  # an unusable allowed folder allows nothing
            continue
    if rr not in allowed_resolved:
        return "versioned install folder is not an allowed install folder"
    if not stat.S_ISDIR(st_root.st_mode):
        return "versioned install folder is not a folder"
    if st_root.st_uid not in (0, os.getuid()):
        return "versioned install folder is owned by another user"
    if st_root.st_mode & 0o022:
        return "versioned install folder is group- or world-writable"
    if exe_mode & 0o022:
        return "version-named executable is group- or world-writable"
    return ""


def _check_local_agent_exe(
    pid: int,
    app: str,
    prefixes: Optional[Dict[str, Tuple[Path, ...]]] = None,
    *,
    trusted_root_prefix: Optional[str] = None,
    versioned_roots: Optional[Dict[str, Tuple[Path, ...]]] = None,
) -> Tuple[Optional[Tuple[str, Tuple[int, int]]], str]:
    """_verify_local_agent_exe's checks, in order, with the one that refused: (result, "") or (None, reason).
    Only EXE_OUTSIDE_ROOTS means every allowed folder was read and none holds it, every other check passed, and
    trusting the executable's own folder would let it through; an unreadable allowed folder is inconclusive."""
    if app not in ALLOWED_LOCAL_APPS:
        return None, "app not allowed"
    allowed_roots = (prefixes or DEFAULT_LOCAL_AGENT_EXE_PREFIXES).get(app) or ()
    name_re = LOCAL_AGENT_EXE_BASENAME_RE.get(app)
    if not allowed_roots or name_re is None:
        return None, "no install folder allowed for this app"
    exe_link = Path(f"/proc/{pid}/exe")
    try:
        raw_target = os.readlink(exe_link)
        st_exe = os.stat(exe_link)
    except OSError:
        return None, "executable unreadable"
    if not stat.S_ISREG(st_exe.st_mode) or not (st_exe.st_mode & 0o111):
        return None, "executable is not a regular executable file"
    if st_exe.st_uid not in (0, os.getuid()):
        return None, "executable is owned by another user"
    if st_exe.st_mode & 0o002:
        return None, "executable is world-writable"
    deleted = raw_target.endswith(" (deleted)")
    clean_target = raw_target[:-10] if deleted else raw_target
    try:
        target_path = Path(clean_target)
        exe_resolved = target_path if deleted else target_path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, "executable path unresolvable"
    version_refusal = _versioned_exe_refusal(app, exe_resolved, st_exe.st_mode, allowed_roots, versioned_roots,
                                             named=bool(name_re.fullmatch(exe_resolved.name)))
    if version_refusal:
        return None, version_refusal
    trusted_prefix = TRUSTED_ROOT_PREFIX if trusted_root_prefix is None else trusted_root_prefix

    def shared_install_refusal(root: Path) -> str:
        # Under configured system-wide trusted tool root, enforce root-owned non-group/world-writable binaries
        if trusted_prefix and str(root).startswith(trusted_prefix):
            if st_exe.st_uid != 0 or bool(st_exe.st_mode & 0o022):
                return "executable under the trusted root must be root's and not group- or world-writable"
        return ""

    matched_root: Optional[Path] = None
    inconclusive = False
    for root in allowed_roots:
        try:
            rr = root.resolve(strict=True)
        except FileNotFoundError:
            continue  # an allowed folder that does not exist holds nothing: still a conclusive miss
        except (OSError, RuntimeError):  # Python 3.11/3.12 raise RuntimeError on a symlink loop
            inconclusive = True  # unreadable (EACCES, a loop): it might hold the executable
            continue
        if rr in exe_resolved.parents:
            matched_root = rr
            break
    if matched_root is None:
        if inconclusive:
            return None, "an allowed install folder could not be read, so the executable's folder is unproven"
        # Name the root mismatch only if trusting the executable's own folder would then let it through.
        return None, shared_install_refusal(exe_resolved.parent) or EXE_OUTSIDE_ROOTS
    refusal = shared_install_refusal(matched_root)
    if refusal:
        return None, refusal
    return (str(exe_resolved), (st_exe.st_dev, st_exe.st_ino)), ""


def _load_gate_business_cfg(owner: str, policy_path: Path = GATE_POLICY_PATH) -> Optional[Dict[str, Any]]:
    try:
        raw = json.loads(policy_path.read_text(encoding="utf-8"))
        entry = (raw.get("businesses") or {}).get(owner)
        if not isinstance(entry, dict):
            return None
        merged = dict(raw.get("defaults") or {}, **entry)
        return json.loads(json.dumps(merged).replace("<biz>", owner))
    except (OSError, ValueError):
        return None


def _call_platform_socket(cfg: Dict[str, Any], method: str, params: Dict[str, Any], timeout: float = 30.0) -> Optional[Dict[str, Any]]:
    """JSON-RPC over the business Unix socket with SO_PEERCRED UID verification (no prompt on argv)."""
    if steer_paths.ISOLATE_AGENTS:
        return {"error": {"code": "gate_unreachable", "message": "agent delivery disabled in tests"}}
    sock_path = cfg.get("platform_socket")
    if not sock_path:
        return {"error": {"code": "gate_unreachable", "message": "missing platform_socket"}}
    try:
        want_uid = cfg.get("agent_uid") or pwd.getpwnam(cfg["agent_user"]).pw_uid
    except KeyError:
        return {"error": {"code": "gate_unreachable", "message": "unknown agent_user"}}
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sent_request = False
    try:
        sock.connect(sock_path)
        peer_uid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]
        if peer_uid != want_uid:
            return {"error": {"code": "gate_foreign_server", "message": f"socket peer uid {peer_uid} != {want_uid}"}}
        sock.sendall((json.dumps({"id": "steer-desk", "method": method, "params": params}) + "\n").encode("utf-8"))
        sent_request = True
        line = sock.makefile("rb").readline(16 * 1024 * 1024)
    except socket.timeout:
        return None
    except OSError as exc:
        code = "gate_uncertain" if sent_request else "gate_unreachable"
        return {"error": {"code": code, "message": str(exc)}}
    finally:
        sock.close()
    if not line:
        return {"error": {"code": "gate_uncertain" if sent_request else "gate_upstream", "message": "empty reply from platform gate"}}
    try:
        return json.loads(line)
    except ValueError:
        return {"error": {"code": "gate_uncertain" if sent_request else "gate_upstream", "message": "invalid json from platform gate"}}


# Scheduled Playbook wakes (built-in presets and user Playbooks) ride the card delivery queue: the same
# drain, busy deferral, retry backoff and held-after-MAX_DELIVERY_ATTEMPTS. A wake row has no card
# (item_id NULL); its decision_id is "wake:<runner>:<id>:<slot>", which keys it to one scheduled slot.
SCHEDULED_WAKE_PREFIX = "wake:"
# What a run receipt records for each queue state of its wake. A missing row is unknown, never "missed".
SCHEDULED_WAKE_OUTCOMES = {"queued": "queued", "sending": "busy-retrying", "delivered": "woken",
                           "uncertain": "uncertain", "held": "gave-up", "failed": "gave-up", "dismissed": "gave-up"}


def scheduled_wake_key(runner: str, run_id: str, slot: str) -> str:
    return f"{SCHEDULED_WAKE_PREFIX}{runner}:{run_id}:{slot}"


def is_scheduled_wake_row(row: Any) -> bool:
    return row["item_id"] is None and str(row["decision_id"] or "").startswith(SCHEDULED_WAKE_PREFIX)


def enqueue_scheduled_wake(conn: sqlite3.Connection, owner: str, target_agent: str, prompt_text: str,
                           key: str, now_ts: float) -> int:
    """Queue one wake inside the caller's write transaction. One row per slot key, so a repeat call
    returns the existing row and can never queue a second wake for the same slot."""
    if not key.startswith(SCHEDULED_WAKE_PREFIX):
        raise ValueError("invalid scheduled wake key")
    row = conn.execute("SELECT id FROM deliveries WHERE item_id IS NULL AND decision_id = ? ORDER BY id LIMIT 1",
                       (key,)).fetchone()
    if row is not None:
        return int(row[0])
    cur = conn.execute(
        "INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at, decision_id) "
        "VALUES (NULL, ?, ?, ?, 'queued', ?, ?)",
        (owner, target_agent, sanitize_gate_prompt(prompt_text),
         iso_utc(dt.datetime.fromtimestamp(now_ts, dt.timezone.utc)), key),
    )
    return int(cur.lastrowid)


def scheduled_wake_outcome(conn: sqlite3.Connection, delivery_id: int) -> str:
    row = conn.execute("SELECT status, last_error FROM deliveries WHERE id = ? AND item_id IS NULL",
                       (delivery_id,)).fetchone()
    if row is None:
        return "uncertain"
    outcome = SCHEDULED_WAKE_OUTCOMES.get(str(row[0]), "uncertain")
    # A queued row that already has an error was tried and deferred (busy) or is waiting out a retry.
    return "busy-retrying" if outcome == "queued" and row[1] else outcome


def settle_scheduled_wake(conn: sqlite3.Connection, receipt: Dict[str, Any], *, still_due: bool) -> bool:
    """Update a run receipt whose wake is queued, inside the caller's write transaction. The slot counts as
    done only once the wake is delivered. A wake still queued when its slot stops being due (window closed,
    a newer slot, or the Playbook turned off) is taken off the queue and counted in missed_runs. True when
    the receipt changed."""
    did = receipt.get("delivery_id")
    if receipt.get("status") != "busy" or type(did) is not int:
        return False
    outcome = scheduled_wake_outcome(conn, did)
    if outcome in ("queued", "busy-retrying") and not still_due:
        cur = conn.execute("DELETE FROM deliveries WHERE id = ? AND item_id IS NULL AND status = 'queued'", (did,))
        outcome = "gave-up" if cur.rowcount == 1 else scheduled_wake_outcome(conn, did)
    if outcome in ("queued", "busy-retrying"):
        if receipt.get("last_result") == outcome:
            return False
        receipt["last_result"] = outcome
        return True
    receipt["last_result"] = outcome
    receipt["status"] = {"woken": "woken", "uncertain": "ambiguous"}.get(outcome, "missed")
    if outcome == "woken":
        receipt["last_useful_at"] = receipt.get("last_run_at")
    elif outcome == "gave-up":
        receipt["missed_runs"] = int(receipt.get("missed_runs") or 0) + 1
    return True


def _scheduled_wake_runner(decision_id: Any) -> Optional[Tuple[Any, str, str]]:
    """(runner module, run id, slot) for a wake key; None for a key no runner owns."""
    parts = str(decision_id or "").split(":", 3)
    if len(parts) != 4 or parts[0] + ":" != SCHEDULED_WAKE_PREFIX:
        return None
    if parts[1] == "preset":
        import preset_runner as module
    elif parts[1] == "playbook":
        import user_playbooks as module
    else:
        return None
    return module, parts[2], parts[3]


def scheduled_wake_waiting_receipt(conn: sqlite3.Connection, row: Any) -> Optional[Tuple[Any, str, str, Dict[str, Any], Dict[str, Any]]]:
    """(module, run id, slot, all receipts, receipt) when the run receipt is still waiting on this exact wake row
    (status busy, same delivery id, same slot), else None. Raises when the receipts can't be read."""
    parsed = _scheduled_wake_runner(row["decision_id"])
    if parsed is None:
        return None
    module, run_id, slot = parsed
    state = module.read_runs(conn)
    receipt = state.get(run_id)
    if (isinstance(receipt, dict) and receipt.get("status") == "busy" and receipt.get("slot") == slot
            and type(receipt.get("delivery_id")) is int and receipt["delivery_id"] == int(row["id"])):
        return module, run_id, slot, state, receipt
    return None


def dispatch_scheduled_wake(conn: sqlite3.Connection, row: Any, now_ts: float,
                            config_fn: Callable[[], Dict[str, Any]]) -> Optional[bool]:
    """Re-check a queued wake at drain dispatch, inside the drain's write transaction. True: its receipt still
    waits on it, its slot is still due under the current schedule and it still goes to the configured workspace
    and target, so send it. False: it was withdrawn (the slot closed, the schedule was turned off, removed or
    reassigned to another workspace or target, or no receipt waits on this row any more); a receipt
    that was waiting is counted missed. None: it can't be told now (unreadable receipts or Playbooks file), so
    it stays queued unsent."""
    try:
        waiting = scheduled_wake_waiting_receipt(conn, row)
        if waiting is None:
            conn.execute("DELETE FROM deliveries WHERE id = ? AND item_id IS NULL AND status = 'queued'",
                         (int(row["id"]),))
            return False
        module, run_id, slot, state, receipt = waiting
        still_due = module.wake_slot_still_due(conn, run_id, slot, now_ts, config_fn,
                                               owner=row["owner"], target=row["target_agent"])
    except Exception:
        return None
    if still_due is None:
        return None
    if still_due:
        return True
    if settle_scheduled_wake(conn, receipt, still_due=False):
        module.save_runs(conn, state)
    return False


class HCTransport:
    """Default delivery transport using verified local hc and SO_PEERCRED Unix socket (or gate-prompt)."""

    accepts_age = True

    def __init__(
        self,
        hc_bin: Optional[str] = None,
        gate_prompt_bin: Optional[str] = None,
        *,
        use_gate_socket: Optional[bool] = None,
        verify_local_proc: bool = True,
        local_exe_prefixes: Optional[Dict[str, Tuple[Path, ...]]] = None,
        single_user: Optional[bool] = None,
        local_apps: Optional[List[str]] = None,
        trusted_root_prefix: Optional[str] = None,
        versioned_exe_roots: Optional[Dict[str, Tuple[Path, ...]]] = None,
    ) -> None:
        import shutil
        self.single_user = SINGLE_USER_MODE if single_user is None else bool(single_user)
        if steer_paths.ISOLATE_AGENTS:
            # No PATH search, fallback or explicit override can reach an executable.
            # Mock runners still exercise the lookup, verification and JSON-RPC code.
            self.hc_bin = f"{os.devnull}/hc"
            self.gate_prompt_bin = f"{os.devnull}/gate-prompt"
            self.use_gate_socket = False
        else:
            self.hc_bin = hc_bin or shutil.which("hc") or str(Path.home() / ".local/bin/hc")
            self.gate_prompt_bin = gate_prompt_bin or shutil.which("gate-prompt") or "/usr/local/bin/gate-prompt"
            # Use the verified socket unless the caller supplied a custom gate.
            self.use_gate_socket = (gate_prompt_bin is None and GATE_POLICY_PATH.is_file()) if use_gate_socket is None else use_gate_socket
        self.verify_local_proc = verify_local_proc
        self.local_exe_prefixes = local_exe_prefixes
        self.trusted_root_prefix = trusted_root_prefix
        self.versioned_exe_roots = versioned_exe_roots
        self.local_apps = frozenset(_RUNTIME_CFG.get("local_apps", ALLOWED_LOCAL_APPS) if local_apps is None else local_apps) & ALLOWED_LOCAL_APPS

    def deliver(
        self,
        owner: str,
        target_agent: str,
        prompt_text: str,
        *,
        oldest_age_sec: float = 0.0,
    ) -> Tuple[str, str]:
        """Return (status, detail) where status is 'delivered' | 'busy' | 'uncertain' | 'error'."""
        env = _clean_hc_env()
        safe_prompt = sanitize_gate_prompt(prompt_text)
        if routes_to_local_hc(owner, self.single_user):
            return self._deliver_local_hc(target_agent, safe_prompt, env, oldest_age_sec=oldest_age_sec)
        return self._deliver_business_gate(owner, target_agent, safe_prompt, env, oldest_age_sec=oldest_age_sec)

    def _verify_local_term(
        self,
        target_agent: str,
        term: Dict[str, Any],
        *,
        oldest_age_sec: float,
        require_ready: bool = True,
    ) -> Tuple[Optional[Tuple[str, Optional[int], Optional[str], Optional[str], Optional[Tuple[int, int]], str, str]], Tuple[str, str]]:
        if not isinstance(term, dict) or term.get("state") != "live":
            return None, ("error", "terminal not live")
        if term.get("name") != target_agent:
            return None, ("error", "hc name mismatch")
        addr = term.get("address")
        if not isinstance(addr, str) or not addr.strip():
            return None, ("error", "missing hc address")
        fg = term.get("foreground") if isinstance(term.get("foreground"), dict) else {}
        fg_name = str(fg.get("name") or "").strip().lower()
        fg_pid = fg.get("pid") if isinstance(fg.get("pid"), int) else None
        status_obj = term.get("status") if isinstance(term.get("status"), dict) else {}
        state = str(status_obj.get("state") or "").lower()
        app = normalize_local_app(status_obj.get("app"))
        if app not in self.local_apps:
            return None, ("error", f"unverified agent app={app if re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', app) else 'unknown'}")
        allowed_comms = ALLOWED_LOCAL_COMMS_BY_APP[app]
        versioned = (VERSIONED_LOCAL_AGENT_EXE_ROOTS if self.versioned_exe_roots is None
                     else self.versioned_exe_roots).get(app)
        # A version-shaped name ("2.1.346": Claude's native install) is never proof by itself. It passes only when
        # the process check is on and the executable it names is proven below. hc's argv[0] is a hint for the log.
        version_named = bool(versioned) and bool(VERSIONED_EXE_BASENAME_RE.fullmatch(fg_name))
        shown_fg = fg_name if (re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', fg_name) or version_named) else 'unknown'
        fg_argv = fg.get("argv") if isinstance(fg.get("argv"), list) else []
        argv0 = str(fg_argv[0]).rsplit("/", 1)[-1] if fg_argv and isinstance(fg_argv[0], str) else ""
        hint = f" (argv[0] {argv0})" if version_named and argv0 in allowed_comms else ""
        if not fg_name or fg_name in SHELL_COMMS or (fg_name not in allowed_comms and not version_named):
            return None, ("error", f"unverified foreground={shown_fg} for app={app}")
        if version_named and not self.verify_local_proc:
            return None, ("error", f"unverified foreground={shown_fg} for app={app}{hint}: "
                                   "a version-named foreground needs the process check")
        fg_start: Optional[str] = None
        exe_path: Optional[str] = None
        exe_id: Optional[Tuple[int, int]] = None
        if self.verify_local_proc:
            if fg_pid is None or fg_pid <= 1:
                return None, ("error", "missing foreground pid")
            proc_info = _proc_uid_and_start(fg_pid)
            if proc_info is None or proc_info[0] != os.getuid():
                return None, ("error", f"foreground pid {fg_pid} uid check failed")
            fg_start = proc_info[1]
            exe_res, exe_why = _check_local_agent_exe(fg_pid, app, self.local_exe_prefixes,
                                                      trusted_root_prefix=self.trusted_root_prefix,
                                                      versioned_roots=self.versioned_exe_roots)
            if exe_res is None:
                return None, ("error", f"foreground pid {fg_pid} executable failed verification for {app}: {exe_why}{hint}")
            exe_path, exe_id = exe_res
            if version_named and Path(exe_path).name != fg_name:
                return None, ("error", f"foreground pid {fg_pid} name {shown_fg} is not its executable's name{hint}")
            recheck = _proc_uid_and_start(fg_pid)
            if recheck is None or recheck != (os.getuid(), fg_start):
                return None, ("error", f"foreground pid {fg_pid} changed during verification")
        if require_ready:
            if state in ("blocked", "error", "offline"):
                return None, ("error", f"agent is {state}")
            if state not in ("idle", "done"):
                verified_agy = app == "antigravity" and fg_name in ("agy", "antigravity")
                can_queue_working = state == "working" and (verified_agy or oldest_age_sec >= WORKING_MAX_DEFER_SECONDS)
                if not can_queue_working:
                    return None, ("busy" if state in ("working", "busy") else "error", f"agent state={state}")
        return (addr, fg_pid, fg_start, exe_path, exe_id, app, state), ("ok", "")

    def _hc_connect_send(
        self,
        addr: str,
        prompt_text: str,
        *,
        if_idle: bool,
        env: Dict[str, str],
        if_working: bool = False,
    ) -> Tuple[str, str]:
        """Deliver prompt bytes strictly over `hc connect` stdin/stdout JSON-RPC (zero prompt bytes in argv)."""
        params: Dict[str, Any] = {"terminal": addr, "text": prompt_text}
        if if_idle:
            params["if"] = "idle"
        elif if_working:
            params["if"] = "working"
        req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "terminal.send", "params": params}) + "\n"
        try:
            send_proc = subprocess.run(
                [self.hc_bin, "connect"],
                input=req,
                capture_output=True,
                text=True,
                timeout=20,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return "uncertain", "hc connect send timed out; hold for reconciliation"
        except OSError as exc:
            return "error", f"cannot execute hc connect: {exc.strerror}"
        first_line = next((ln for ln in (send_proc.stdout or "").splitlines() if ln.strip()), "")
        if not first_line:
            msg = (send_proc.stderr or "").strip()[:200] or f"hc connect exited {send_proc.returncode} with empty output"
            return "uncertain", f"ambiguous hc connect reply: {msg}"
        try:
            resp = json.loads(first_line)
        except json.JSONDecodeError:
            return "uncertain", "non-json hc connect reply; hold for reconciliation"
        if isinstance(resp, dict) and "error" in resp:
            err = resp.get("error") or {}
            data = err.get("data") if isinstance(err.get("data"), dict) else {}
            kind = str(data.get("kind") or "").lower()
            msg = str(err.get("message") or kind or "hc connect error")[:200]
            if kind in ("status_mismatch", "blocked", "unavailable") or "not idle" in msg.lower() or "busy" in msg.lower():
                return "busy", msg
            if kind in ("not_found", "finished", "invalid_params"):
                return "error", msg
            return "uncertain", msg
        if send_proc.returncode != 0 or not isinstance(resp, dict) or "result" not in resp:
            return "uncertain", f"ambiguous hc connect status rc={send_proc.returncode}"
        return "delivered", addr

    def _lookup_local_term(
        self,
        target_agent: str,
        env: Dict[str, str],
        *, timeout: float = 15,
    ) -> Tuple[Optional[Dict[str, Any]], Tuple[str, str]]:
        try:
            get_proc = subprocess.run(
                [self.hc_bin, "get", target_agent, "--json"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, env=env,
            )
        except subprocess.TimeoutExpired:
            return None, ("error", "hc get timed out")
        except OSError:
            return None, ("error", "cannot execute hc get")
        if get_proc.returncode != 0:
            reason = (get_proc.stderr or get_proc.stdout).strip().lower()
            return None, ("error", "terminal not found" if any(x in reason for x in ("not_found", "not found", "no such")) else "hc get failed")
        try:
            term = json.loads(get_proc.stdout)
        except json.JSONDecodeError:
            return None, ("error", "invalid json from hc get")
        if not isinstance(term, dict):
            return None, ("error", "invalid terminal from hc get")
        return term, ("ok", "")

    def validate_local_upload_target(self, target_agent: str) -> None:
        term, _ = self._lookup_local_term(target_agent, _clean_hc_env())
        if term is not None:
            binding, _ = self._verify_local_term(target_agent, term, oldest_age_sec=0, require_ready=False)
            if binding is not None:
                return
        raise ValueError("could not verify the follow-up's local role for attachments")

    def _deliver_local_hc(
        self,
        target_agent: str,
        prompt_text: str,
        env: Dict[str, str],
        *,
        oldest_age_sec: float = 0.0,
        allowed_states: Optional[Collection[str]] = None,
        expected_agent: Optional[Tuple[str, str]] = None,
    ) -> Tuple[str, str]:
        term, lookup_err = self._lookup_local_term(target_agent, env)
        if term is None:
            return lookup_err
        binding, err = self._verify_local_term(target_agent, term, oldest_age_sec=oldest_age_sec,
                                               require_ready=allowed_states is None)
        if binding is None:
            return err
        if allowed_states is not None and binding[6] not in allowed_states:
            return "busy", "agent is unavailable"
        if expected_agent is not None and (binding[0], binding[5]) != expected_agent:
            return "busy", "agent address or provider changed"
        addr = binding[0]

        # Re-verify immediately before send to defeat foreground/pane swap races
        try:
            reget = subprocess.run(
                [self.hc_bin, "get", addr, "--json"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, env=env,
            )
        except subprocess.TimeoutExpired:
            return "error", "hc re-verify timed out"
        except OSError:
            return "error", "cannot execute hc re-verify"
        if reget.returncode != 0:
            return "error", "hc re-verify failed"
        try:
            fresh_term = json.loads(reget.stdout)
        except json.JSONDecodeError:
            return "error", "invalid json from hc re-verify"
        fresh_binding, fresh_err = self._verify_local_term(target_agent, fresh_term, oldest_age_sec=oldest_age_sec,
                                                          require_ready=allowed_states is None)
        if fresh_binding is None:
            return fresh_err
        if fresh_binding[:6] != binding[:6]:
            return "busy", "agent foreground binding changed before send"
        if allowed_states is not None and fresh_binding[6] not in allowed_states:
            return "busy", "agent is unavailable"

        if allowed_states is not None and fresh_binding[6] == "working":
            return self._hc_connect_send(addr, prompt_text, if_idle=False, if_working=True, env=env)
        return self._hc_connect_send(addr, prompt_text, if_idle=(fresh_binding[6] == "idle"), env=env)

    def _deliver_business_gate(
        self,
        owner: str,
        target_agent: str,
        prompt_text: str,
        env: Dict[str, str],
        *,
        oldest_age_sec: float = 0.0,
    ) -> Tuple[str, str]:
        if not self.use_gate_socket:
            return "error", "business gate socket required; refusing private prompt on argv"
        cfg = _load_gate_business_cfg(owner)
        if cfg is None:
            return "busy", f"no gate config for {owner}"
        ping_resp = _call_platform_socket(cfg, "ping", {}, timeout=5.0)
        if ping_resp is None:
            return "busy", "platform gate ping timed out"
        if "error" in ping_resp:
            err_code = str((ping_resp.get("error") or {}).get("code") or "")
            err_msg = str((ping_resp.get("error") or {}).get("message") or err_code)
            if err_code in ("gate_unreachable", "gate_upstream", "gate_uncertain"):
                return "busy", err_msg[:200]
            return "error", err_msg[:200]
        ping_res = ping_resp.get("result") or {}
        is_hc_gate = (ping_res.get("backend") == "hc") or (ping_res.get("gate") == "hc-platform-gate")
        info_resp = _call_platform_socket(cfg, "agent.get", {"target": target_agent}, timeout=15.0)
        if info_resp is None:
            return "busy", "platform gate get timed out"
        if "error" in info_resp:
            err_code = str((info_resp.get("error") or {}).get("code") or "")
            err_msg = str((info_resp.get("error") or {}).get("message") or err_code)
            if err_code in ("gate_unreachable", "gate_upstream", "gate_uncertain"):
                return "busy", err_msg[:200]
            return "error", err_msg[:200]
        info = (info_resp.get("result") or {}).get("agent") or {}
        state = str(info.get("agent_status") or "").lower()
        app = str(info.get("agent") or info.get("agent_app") or "").lower()
        checked_addr = str(info.get("pane_id") or "").strip()
        if state in ("blocked", "error", "offline"):
            return "busy", f"business agent state={state}"
        allow_working = (app == "antigravity") or (oldest_age_sec >= WORKING_MAX_DEFER_SECONDS)
        if state == "working" and not allow_working:
            return "busy", f"business agent state={state}"
        prompt_params: Dict[str, Any] = {
            "target": target_agent,
            "text": prompt_text,
        }
        if is_hc_gate:
            allowed_states = ["idle", "done", "working"] if allow_working else ["idle", "done"]
            prompt_params["allowed_states"] = allowed_states
            if checked_addr:
                prompt_params["expected_addr"] = checked_addr
        # Carry checked address + allowed ready-state condition on hc-platform-gate;
        # keep strict {target, text} schema on legacy TUI platform-gate (zero prompt in argv on either!)
        send_resp = _call_platform_socket(cfg, "agent.prompt", prompt_params, timeout=25.0)
        if send_resp is None:
            return "uncertain", "platform gate prompt timed out; hold for reconciliation"
        if "result" in send_resp:
            return "delivered", target_agent
        err_obj = send_resp.get("error") or {}
        err_code = str(err_obj.get("code") or "")
        err_msg = str(err_obj.get("message") or err_code)[:200]
        # Post-dispatch ambiguous/invalid/timeout errors MUST be held as uncertain, NEVER retried as busy
        if err_code in ("gate_uncertain", "gate_timeout", "gate_upstream"):
            return "uncertain", err_msg
        if err_code in ("gate_unreachable", "busy", "not_idle", "blocked") or (
            err_code == "gate_denied" and any(w in err_msg.lower() for w in ("busy", "blocked", "changed", "state="))
        ):
            return "busy", err_msg
        return "error", err_msg


def default_cli_brain_dump_router(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Invoke a stateless external router command (DESK_ROUTER_CMD) if configured, else route to the primary workspace."""
    cmd_str = os.environ.get("DESK_ROUTER_CMD", "").strip()
    if not cmd_str:
        return [{"action": "route", "owner": LOCAL_OWNER, "text": payload["text"]}]
    try:
        proc = subprocess.run(
            cmd_str,
            shell=True,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=30,
            env=_clean_hc_env(),
        )
    except (OSError, subprocess.SubprocessError):
        print("Steer router failed: command unavailable or timed out", file=sys.stderr)
        return [{"action": "clarify", "text": payload["text"]}]
    if proc.returncode != 0:
        print(f"Steer router failed: exit code {int(proc.returncode)}", file=sys.stderr)
        return [{"action": "clarify", "text": payload["text"]}]
    try:
        parsed = json.loads(proc.stdout)
    except ValueError:
        print("Steer router failed: invalid JSON response (exit code 0)", file=sys.stderr)
        return [{"action": "clarify", "text": payload["text"]}]
    if isinstance(parsed, dict) and isinstance(parsed.get("routes"), list):
        return parsed["routes"]
    if isinstance(parsed, list):
        return parsed
    print("Steer router failed: invalid routes (exit code 0)", file=sys.stderr)
    return [{"action": "clarify", "text": payload["text"]}]


def dump_needs_brain_router(text: str, *, parent_code: Optional[str] = None) -> bool:
    """True when submit_pwa_dump would classify this dump: no credential hold, no parent, no owner prefix."""
    if parent_code is not None or credential_like_with_urls(text):
        return False
    prefix_match = PREFIX_RE.match(text)
    return typed_prefix_owner(prefix_match) is None


def run_brain_dump_router(router: Callable[[Dict[str, Any]], List[Dict[str, Any]]], text: str) -> Any:
    """Run the stateless brain-dump classifier; any failure asks the operator to clarify."""
    payload = {"text": text, "owners": {k: v[3] for k, v in OWNERS.items()}}
    try:
        return router(payload)
    except Exception:
        return [{"action": "clarify"}]


def send_attachments_to_business(owner: str, target_agent: str, files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Send files via gate-prompt and return structured durable receipt status per file."""
    gp_bin = os.devnull if steer_paths.ISOLATE_AGENTS else shutil.which("gate-prompt") or "/usr/local/bin/gate-prompt"
    receipts: List[Dict[str, Any]] = []
    if not Path(gp_bin).is_file():
        for f in files:
            receipts.append({
                "sha256": f.get("sha256"),
                "status": "failed",
                "stored_ok": False,
                "notified_ok": False,
                "duplicate": False,
                "gate_file_id": None,
                "error": "gate-prompt binary missing",
            })
        return receipts
    env = _clean_hc_env()
    for f in files:
        try:
            proc = subprocess.run(
                [gp_bin, owner, "--send-file", f["path"], "--to", target_agent, "--from", "steer"],
                capture_output=True, text=True, timeout=35, env=env,
            )
        except subprocess.TimeoutExpired:
            receipts.append({
                "sha256": f.get("sha256"),
                "status": "uncertain",
                "stored_ok": False,
                "notified_ok": False,
                "duplicate": False,
                "gate_file_id": None,
                "error": "gate-prompt --send-file timed out",
            })
            continue
        except OSError as exc:
            receipts.append({
                "sha256": f.get("sha256"),
                "status": "failed",
                "stored_ok": False,
                "notified_ok": False,
                "duplicate": False,
                "gate_file_id": None,
                "error": f"cannot execute gate-prompt: {exc.strerror}",
            })
            continue
        parsed_objs: List[Dict[str, Any]] = []
        for ln in (proc.stdout or "").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    parsed_objs.append(obj)
            except ValueError:
                pass
        file_res = next(
            (o.get("result") for o in parsed_objs if isinstance(o.get("result"), dict) and o["result"].get("type") == "file_received"),
            None,
        )
        notify_res = next(
            (o.get("result") for o in parsed_objs if isinstance(o.get("result"), dict) and o["result"].get("type") == "file_notified"),
            None,
        )
        gate_file_id = str((file_res or {}).get("id") or "") or None
        is_dup = bool((file_res or {}).get("duplicate"))
        if proc.returncode == 0 and file_res is not None:
            notified = True if (notify_res is None and is_dup) else bool((notify_res or {}).get("delivered"))
            receipts.append({
                "sha256": f.get("sha256"),
                "status": "notified" if notified else "stored",
                "stored_ok": True,
                "notified_ok": notified,
                "duplicate": is_dup,
                "gate_file_id": gate_file_id,
                "error": None if notified else "stored without confirmed notification",
            })
        elif proc.returncode == 3 and file_res is not None:
            is_uncertain = bool((notify_res or {}).get("uncertain"))
            receipts.append({
                "sha256": f.get("sha256"),
                "status": "uncertain" if is_uncertain else "stored",
                "stored_ok": True,
                "notified_ok": False,
                "duplicate": is_dup,
                "gate_file_id": gate_file_id,
                "error": str((notify_res or {}).get("reason") or ("notification uncertain" if is_uncertain else "stored; notification deferred")),
            })
        elif proc.returncode == 124 or (proc.returncode == 0 and file_res is None):
            receipts.append({
                "sha256": f.get("sha256"),
                "status": "uncertain",
                "stored_ok": bool(file_res is not None),
                "notified_ok": False,
                "duplicate": is_dup,
                "gate_file_id": gate_file_id,
                "error": (proc.stderr or proc.stdout or f"ambiguous gate-prompt exit {proc.returncode}").strip()[:200],
            })
        else:
            err_txt = (proc.stderr or proc.stdout or f"gate-prompt exit {proc.returncode}").strip()[:200]
            receipts.append({
                "sha256": f.get("sha256"),
                "status": "failed",
                "stored_ok": bool(file_res is not None),
                "notified_ok": False,
                "duplicate": is_dup,
                "gate_file_id": gate_file_id,
                "error": err_txt,
            })
    return receipts


def parse_attachment_sender_outcome(res: Any) -> Dict[str, Any]:
    """Normalize a file_sender return value into a durable attachment_deliveries receipt."""
    status = "uncertain"
    stored_ok = False
    notified_ok = False
    duplicate = False
    gate_file_id: Optional[str] = None
    err_msg: Optional[str] = None
    if isinstance(res, list) and res and isinstance(res[0], dict):
        r0 = res[0]
        status = str(r0.get("status") or "uncertain")
        stored_ok = bool(r0.get("stored_ok"))
        notified_ok = bool(r0.get("notified_ok"))
        duplicate = bool(r0.get("duplicate"))
        gate_file_id = r0.get("gate_file_id")
        err_msg = r0.get("error")
    elif isinstance(res, dict):
        status = str(res.get("status") or "uncertain")
        stored_ok = bool(res.get("stored_ok"))
        notified_ok = bool(res.get("notified_ok"))
        duplicate = bool(res.get("duplicate"))
        gate_file_id = res.get("gate_file_id")
        err_msg = res.get("error")
    else:
        # Simple void test spy succeeded without raising
        status = "notified"
        stored_ok = True
        notified_ok = True
    if status not in ("stored", "notified", "uncertain", "failed"):
        status = "uncertain"
    return {
        "status": status,
        "stored_ok": stored_ok,
        "notified_ok": notified_ok,
        "duplicate": duplicate,
        "gate_file_id": gate_file_id,
        "error": err_msg,
    }


# Open items expire_stale_items() expires; binds (now, now).
_DUE_EXPIRY_SQL = (
    "expires_at IS NOT NULL AND expires_at <= ? AND (snoozed_until IS NULL OR snoozed_until <= ?)"
    f" AND NOT EXISTS (SELECT 1 FROM meta m WHERE m.key = {code_meta_key_sql('parked_action:')})"
)

# "An agent owes the operator row i", written once: Working (deck_views.load_waiting_items) lists by these fragments
# and ack_item closes by them, so a close can only succeed on a row the list holds and a status always lands on the
# row the list shows. Aliases: i = the row, owed.since = the ledger's start, child = a later card.
WAITING_FROM_SQL = "items i, (SELECT COALESCE((SELECT value FROM meta WHERE key = 'owed_since'), '9999') AS since) owed"
WAITING_OWED_SQL = f"""i.status IN ('answered', 'delivered')
          AND i.folded_into IS NULL
          AND (
              i.kind = 'dump'
              OR LOWER(COALESCE(i.reply_text, '')) LIKE 'steer:%'
              -- An option tap that was sent to an agent is owed until that agent closes it.
              OR (
                  i.kind IN ('question', 'approval')
                  AND i.resolved_at >= owed.since
                  AND EXISTS (SELECT 1 FROM deliveries od WHERE od.item_id = i.id AND od.decision_id = i.decision_id)
              )
              OR EXISTS (
                  SELECT 1 FROM meta m
                  WHERE m.key = {code_meta_key_sql('waiting_ack:', 'i.code')}
                    AND json_valid(m.value)
                    AND COALESCE(json_extract(m.value, '$.done'), 0) = 0
              )
              OR EXISTS (SELECT 1 FROM meta m WHERE m.key = {code_meta_key_sql('fix_resend:', 'i.code')})
              OR EXISTS (SELECT 1 FROM deliveries del WHERE del.item_id = i.id AND del.status IN ('queued', 'sending', 'uncertain'))
              OR EXISTS (SELECT 1 FROM attachment_deliveries att WHERE att.item_id = i.id AND att.status IN ('queued', 'sending', 'uncertain'))
          )"""
# A later card of the same workspace that stands where row i stood: its --parent child, or a newer card on its topic.
WAITING_CHILD_SQL = "UPPER(child.parent_code) = UPPER(i.code) AND child.owner = i.owner"
WAITING_TOPIC_SQL = (
    "i.topic_key IS NOT NULL AND TRIM(i.topic_key) != '' AND child.owner = i.owner AND child.topic_key = i.topic_key"
    " AND child.id > i.id AND child.created_at >= i.resolved_at"
)
WAITING_CLOSED_SQL = (
    "EXISTS (SELECT 1 FROM meta m WHERE m.key IN "
    f"({code_meta_key_sql('dismissed_waiting:', 'i.code')}, {code_meta_key_sql('waiting_closed_by:', 'i.code')}))"
)
# The later card that carries row i's obligation on. A notice closes nothing and never covers an owed row,
# so it is never the card an ack moves to.
WAITING_TAKEOVER_SQL = f"child.kind != 'notice' AND (({WAITING_CHILD_SQL}) OR ({WAITING_TOPIC_SQL}))"


class DeskDaemon:
    """Core state machine for Desk items, inbound routing, and reliable hc delivery."""

    def __init__(
        self,
        db_path: Path = DEFAULT_DB,
        transport: Optional[Any] = None,
        brain_dump_router: Optional[Callable[[Dict[str, Any]], List[Dict[str, Any]]]] = None,
        now_fn: Callable[[], dt.datetime] = utc_now,
        conn: Optional[sqlite3.Connection] = None,
    ) -> None:
        self.db_path = Path(db_path)
        # A caller-supplied connect_db() connection skips the per-open schema/migration pass.
        self.conn = conn if conn is not None else open_db(self.db_path)
        self.read_only = bool(self.conn.execute("PRAGMA query_only").fetchone()[0])
        self.transport = transport or HCTransport()
        self.brain_dump_router = brain_dump_router or default_cli_brain_dump_router
        self.now_fn = now_fn

    def close(self) -> None:
        self.conn.close()

    # ---- Operator active PWA theme (non-secret palette metadata for agent visuals)

    def get_operator_theme(self) -> Dict[str, Any]:
        """Return the operator's resolved active theme; anything missing or invalid falls back to dither-dark.

        Rows saved before HS328 may hold a retired key (classic, forest, ceramic); resolve_operator_theme aliases
        them to the survivor, and the next set_operator_theme rewrites the row.
        """
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (OPERATOR_THEME_META_KEY,)).fetchone()
        if row is not None:
            try:
                stored = json.loads(str(row["value"]))
                if isinstance(stored, dict):
                    return resolve_operator_theme(stored.get("theme"), stored.get("scheme"))
            except (TypeError, ValueError):
                pass
        return resolve_operator_theme(*DEFAULT_OPERATOR_THEME)

    def set_operator_theme(self, theme_key: Any, scheme: Any = None, surface: Any = None) -> Dict[str, Any]:
        """Strictly validate and persist one surface's rendered theme; return the effective resolved palette.

        The row keeps each surface's last report under `surfaces` and mirrors the effective one (phone if it
        has reported, else desktop) into the top-level {theme, scheme, updated_at} that steer_cli and workspace
        snapshots read. A missing surface counts as desktop.
        """
        resolved = resolve_operator_theme(theme_key, scheme)
        surf = "desktop" if surface is None else surface
        if surf not in OPERATOR_THEME_SURFACES:
            raise ValueError(f"surface must be one of {', '.join(OPERATOR_THEME_SURFACES)}")
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            surfaces = self._operator_theme_surfaces()
            surfaces[surf] = {"theme": resolved["theme"], "scheme": resolved["scheme"], "updated_at": iso_utc(self.now_fn())}
            effective = next(surfaces[k] for k in OPERATOR_THEME_SURFACES if k in surfaces)
            record = json.dumps(dict(effective, surfaces=surfaces), sort_keys=True)
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (OPERATOR_THEME_META_KEY, record)
            )
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return resolve_operator_theme(effective["theme"], effective["scheme"])

    def _operator_theme_surfaces(self) -> Dict[str, Dict[str, Any]]:
        """Valid per-surface reports from the stored row; untagged legacy rows and corrupt entries contribute nothing."""
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (OPERATOR_THEME_META_KEY,)).fetchone()
        try:
            stored = json.loads(str(row["value"])) if row is not None else None
        except (TypeError, ValueError):
            stored = None
        raw = stored.get("surfaces") if isinstance(stored, dict) else None
        out: Dict[str, Dict[str, Any]] = {}
        for surf in OPERATOR_THEME_SURFACES:
            entry = raw.get(surf) if isinstance(raw, dict) else None
            if not isinstance(entry, dict):
                continue
            try:
                res = resolve_operator_theme(entry.get("theme"), entry.get("scheme"))
            except ValueError:
                continue
            out[surf] = {"theme": res["theme"], "scheme": res["scheme"], "updated_at": str(entry.get("updated_at") or "")}
        return out

    # ---- HS327 FYI quiet hours (operator preference; webpush.fyi_quiet_hold reads the same meta row)

    def get_fyi_quiet_hours(self) -> Dict[str, Any]:
        """Return {enabled, start_hour, end_hour, timezone}; missing or invalid fields keep their defaults."""
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (FYI_QUIET_META_KEY,)).fetchone()
        return steer_config.load_fyi_quiet_hours(row["value"] if row is not None else None)

    def set_fyi_quiet_hours(self, patch: Any) -> Dict[str, Any]:
        """Strictly validate a partial patch over the current value, persist it to meta, and return the result."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            resolved = steer_config.resolve_fyi_quiet_hours(patch, self.get_fyi_quiet_hours())
            record = json.dumps({**resolved, "updated_at": iso_utc(self.now_fn())}, sort_keys=True)
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (FYI_QUIET_META_KEY, record))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return resolved

    # ---- D279 Steer preset routines (meta['routine_presets'], read by the external routine runner)

    def get_routine_presets(self) -> Dict[str, Dict[str, Any]]:
        """Every allowlisted preset as {enabled, slot, updated_at}; missing or invalid fields keep their defaults."""
        return steer_presets.read_stored_presets(self.conn)

    def set_routine_preset(
        self, preset_id: Any, patch: Any, *, idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Strictly validate one preset patch ({enabled?, slot?}), persist the whole map, and return that preset.

        With an idempotency key, a replay of the same patch writes nothing and returns the stored preset; the same
        key with a different patch raises IdempotencyConflictError.
        """
        clean = steer_presets.validate_preset_patch(preset_id, patch)
        key = validate_idempotency_key(idempotency_key)
        endpoint = f"/api/routine-presets/{preset_id}"
        req_hash = compute_idempotency_request_hash(endpoint, clean) if key else None
        now = self.now_fn()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            presets = self.get_routine_presets()
            if self._lookup_idempotency_in_tx(endpoint, key, req_hash, now=now) is not None:
                self.conn.execute("COMMIT")
                return dict(presets[preset_id])
            presets[preset_id] = {**presets[preset_id], **clean, "updated_at": iso_utc(now)}
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (steer_presets.ROUTINE_PRESETS_META_KEY, json.dumps(presets, sort_keys=True)),
            )
            self._record_idempotency_in_tx(endpoint, key, req_hash, 200, {"preset": preset_id}, iso_utc(now))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return dict(presets[preset_id])

    def balance_deck_stats(self, *, days: int = 7, deck_path: Optional[Path] = None) -> Dict[str, Any]:
        """Read-only Balance Deck signal; the deck defaults to balance-deck/deck.json beside the DB."""
        path = deck_path if deck_path is not None else self.db_path.parent / "balance-deck" / "deck.json"
        return balance_deck_stats(self.conn, days=days, deck_path=path, now_ts=utc_now(self.now_fn()).timestamp())

    def stale_queue_stats(self, *, days: int = 7) -> Dict[str, Any]:
        return stale_queue_stats(self.conn, days=days, now_ts=utc_now(self.now_fn()).timestamp())

    # ---- Agent -> Operator

    def _fold_open_unanswered_in_tx(
        self,
        *,
        owner: str,
        target_code: str,
        into_code: str,
        now_str: str,
        reason: str = "",
    ) -> Tuple[bool, str]:
        """Atomically fold ONE open, unanswered, same-owner card into into_code inside an active BEGIN IMMEDIATE tx.

        Returns (folded_ok, status_reason). Never touches answered/closed cards, cross-owner cards,
        or cards with active delivery legs.
        """
        icode = str(into_code or "").strip().upper()
        if not CARD_CODE_RE.fullmatch(icode):
            return False, "invalid_code"
        if str(target_code or "").strip().upper() == icode:
            return False, "self"
        note = f"Folded into {icode}: {reason}" if reason else f"Folded into {icode}"
        return self._close_open_unanswered_in_tx(owner=owner, target_code=target_code, folded_into=icode,
                                                 note=note, now_str=now_str)

    def _close_open_unanswered_in_tx(self, *, owner: str, target_code: str, folded_into: Optional[str],
                                     note: str, now_str: str) -> Tuple[bool, str]:
        """Close ONE open, unanswered, same-owner card with no active delivery leg (folded into a card, or withdrawn
        when ``folded_into`` is None) inside an active BEGIN IMMEDIATE tx. Returns (closed_ok, status_reason)."""
        tcode = str(target_code or "").strip().upper()
        if not CARD_CODE_RE.fullmatch(tcode):
            return False, "invalid_code"
        row = resolve_item_row(self.conn, tcode)
        if row is None:
            return False, "not_found"
        if row["owner"] != owner:
            raise ValueError("cross-owner fold_code refused")
        if row["alert_key"]:
            return False, "alert_card"
        if row["status"] != "open" or row["decision_id"] is not None or row["resolved_at"] is not None:
            return False, "not_open_unanswered"
        active_deliv = self.conn.execute(
            "SELECT 1 FROM deliveries WHERE item_id = ? AND status IN ('queued', 'sending', 'uncertain') LIMIT 1",
            (row["id"],),
        ).fetchone()
        if active_deliv is not None:
            return False, "active_delivery"
        active_att = self.conn.execute(
            "SELECT 1 FROM attachment_deliveries WHERE item_id = ? AND status IN ('queued', 'sending', 'uncertain') LIMIT 1",
            (row["id"],),
        ).fetchone()
        if active_att is not None:
            return False, "active_delivery"
        cur = self.conn.execute(
            """
            UPDATE items
            SET status = 'delivered', folded_into = ?, reply_text = ?, resolved_at = ?,
                snoozed_until = NULL, updated_at = ?
            WHERE id = ? AND status = 'open' AND decision_id IS NULL AND resolved_at IS NULL
            """,
            (folded_into, note[:300], now_str, now_str, row["id"]),
        )
        if cur.rowcount != 1:
            return False, "not_open_unanswered"
        self.conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')",
            (f"dismissed_waiting:{row['code'].upper()}",),
        )
        self.conn.execute(
            "DELETE FROM meta WHERE key = ?",
            (f"parked_action:{row['code'].upper()}",),
        )
        return True, "folded" if folded_into else "withdrawn"

    def withdraw_items(self, *, owner: str, codes: List[str], reason: str) -> Dict[str, Any]:
        """Close open, unanswered same-owner cards that no longer ask anything, with no replacement card.

        Same guards as a fold (never an answered card, another owner's card, an alert or a card with a live
        delivery leg); the card keeps ``reason`` as its reply text and no decision is recorded."""
        if owner not in OWNERS:
            raise ValueError(f"unknown owner: {owner!r}")
        if not isinstance(codes, list) or len(codes) > FOLD_MAX_CODES:
            raise ValueError(f"at most {FOLD_MAX_CODES} codes allowed")
        note = re.sub(r"\s+", " ", CONTROL_CHAR_RE.sub("", str(reason or ""))).strip()[:FOLD_MAX_REASON_CHARS] or "Withdrawn"
        now_str = iso_utc(self.now_fn())
        withdrawn: List[str] = []
        skipped: List[Dict[str, str]] = []
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            for code in codes:
                ok, st = self._close_open_unanswered_in_tx(owner=owner, target_code=code, folded_into=None,
                                                           note=note, now_str=now_str)
                if ok:
                    withdrawn.append(str(code).upper())
                else:
                    skipped.append({"code": str(code), "reason": st})
            self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {"action": "withdraw", "owner": owner, "withdrawn": withdrawn, "skipped": skipped}

    def fold_items(
        self,
        *,
        owner: str,
        fold_codes: List[str],
        into_code: str,
        reason: str = "",
        sender: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Standalone silent fold: folds open unanswered same-owner cards into into_code with ZERO new cards."""
        if owner not in OWNERS:
            raise ValueError(f"unknown owner: {owner!r}")
        into_norm = str(into_code or "").strip().upper()
        if not CARD_CODE_RE.fullmatch(into_norm):
            raise ValueError("invalid into_code")
        if not isinstance(fold_codes, list) or not fold_codes:
            raise ValueError("fold_codes must be a non-empty list")
        if len(fold_codes) > FOLD_MAX_CODES:
            raise ValueError(f"at most {FOLD_MAX_CODES} fold_codes allowed")
        norm_codes: List[str] = []
        seen: set[str] = set()
        for raw_c in fold_codes:
            if not isinstance(raw_c, str):
                raise ValueError("each fold_code must be a string")
            c = raw_c.strip().upper()
            if not CARD_CODE_RE.fullmatch(c):
                raise ValueError(f"invalid fold_code: {raw_c!r}")
            if c not in seen:
                seen.add(c)
                norm_codes.append(c)
        reason_clean = re.sub(r"[\r\n\t]+", " ", CONTROL_CHAR_RE.sub("", str(reason or ""))).strip()
        reason_clean = re.sub(r" {2,}", " ", reason_clean)[:FOLD_MAX_REASON_CHARS].strip()
        if reason_clean and LOCAL_PATH_RE.search(reason_clean):
            raise ValueError("fold reason must not contain local filesystem paths")
        if credential_like_with_urls(reason_clean):
            raise ValueError("fold reason contains credential-like material")
        _ = sender  # kept for audit parity; never mutates target_agent

        now_str = iso_utc(self.now_fn())
        folded: List[str] = []
        skipped: List[Dict[str, str]] = []
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            into_row = resolve_item_row(self.conn, into_norm)
            if into_row is None:
                raise ValueError(f"into_code not found: {into_norm}")
            if into_row["owner"] != owner:
                raise ValueError("cross-owner into_code refused")
            into_canonical = str(into_row["code"]).upper()
            for c in norm_codes:
                ok, st = self._fold_open_unanswered_in_tx(
                    owner=owner,
                    target_code=c,
                    into_code=into_canonical,
                    now_str=now_str,
                    reason=reason_clean,
                )
                if ok:
                    folded.append(c)
                else:
                    skipped.append({"code": c, "reason": st})
            self.conn.execute("COMMIT")
        except BaseException:
            try:
                self.conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        return {
            "action": "fold",
            "owner": owner,
            "into_code": into_canonical,
            "folded": folded,
            "skipped": skipped,
        }

    def ack_item(
        self,
        *,
        owner: str,
        code: str,
        status_text: str = "",
        done: bool = False,
        sender: str = "",
        title: str = "",
        provider: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        proof: str = "",
        until: str = "",
        receipt_key: str = "",
    ) -> Dict[str, Any]:
        """Lightweight silent Waiting ack: updates waiting_ack:<CODE> (and optional dump title / dismiss) with ZERO new cards.

        ``provider`` is the acking agent's model family; an allowlisted value rides in the ack payload so
        Working can show its mark, anything else is dropped silently.

        ``proof`` (`steer done <CODE> --proof`) closes an owed dump or answered decision with its evidence; it
        implies done and is refused while the card still waits on the operator. An ack for a card that was
        folded into or replaced by a newer card lands on that newer card (``threaded_to``) instead of
        updating a row nobody can see.

        ``until`` (`steer ack <CODE> "..." --until <time>`, an ISO UTC time the CLI resolved) makes the row a wait:
        Working lists it under Waiting until then, and after it the row is late until the next ack, close or
        taking-over card. Each ack replaces the due time, so an ack without --until ends the wait.

        ``receipt_key`` (the inbox's inbox_card:<envelope>) binds a gate drop to its result: the success receipt
        "acked:<CODE>[:done]" is written in this ack's own transaction, so the ack and its receipt commit together or
        not at all, and a drop whose receipt already exists raises DropAlreadySettled with nothing applied again."""
        if owner not in OWNERS:
            raise ValueError("unknown owner")
        code_norm = str(code or "").strip().upper()
        if not CARD_CODE_RE.fullmatch(code_norm):
            raise ValueError("invalid card code")
        if not isinstance(done, bool):
            raise ValueError("done must be a boolean")
        raw_proof = str(proof or "")
        if CONTROL_CHAR_RE.search(raw_proof.replace("\n", " ").replace("\t", " ")):
            raise ValueError("ack proof invalid")
        clean_proof = " ".join(raw_proof.split())
        if clean_proof and LOCAL_PATH_RE.search(clean_proof):
            raise ValueError("ack proof contains local path")
        if clean_proof and credential_like_with_urls(clean_proof):
            raise ValueError("ack proof contains credential-like material")
        if len(clean_proof) > ACK_MAX_PROOF_CHARS:
            raise ValueError("ack proof exceeds max length")
        if clean_proof:
            done = True

        raw_sender = str(sender or "")
        if raw_sender and CONTROL_CHAR_RE.search(raw_sender):
            raise ValueError("invalid sender")
        sender_clean = re.sub(r"[\r\n\t]+", " ", raw_sender).strip().lower()
        if sender_clean:
            if not ALERT_ROLE_RE.fullmatch(sender_clean) or LOCAL_PATH_RE.search(sender_clean) or credential_like_with_urls(sender_clean):
                raise ValueError("invalid sender")
            if owner != LOCAL_OWNER and not sender_clean.startswith(f"{owner}-"):
                raise ValueError("cross-owner sender refused")
            effective_sender = sender_clean
        else:
            effective_sender = OWNERS[owner][1]

        raw_status = str(status_text or "")
        if CONTROL_CHAR_RE.search(raw_status):
            raise ValueError("ack status invalid")
        if raw_status and LOCAL_PATH_RE.search(raw_status):
            raise ValueError("ack status contains local path")
        if raw_status and credential_like_with_urls(raw_status):
            raise ValueError("ack status contains credential-like material")
        clean_status = re.sub(r"[\r\n\t]+", " ", raw_status).strip()
        clean_status = re.sub(r" {2,}", " ", clean_status)
        if len(clean_status) > ACK_MAX_STATUS_CHARS:
            raise ValueError("ack status exceeds max length")

        raw_title = str(title or "")
        if CONTROL_CHAR_RE.search(raw_title):
            raise ValueError("ack title invalid")
        if raw_title and LOCAL_PATH_RE.search(raw_title):
            raise ValueError("ack title contains local path")
        if raw_title and credential_like_with_urls(raw_title):
            raise ValueError("ack title contains credential-like material")
        clean_title = re.sub(r"[\r\n\t]+", " ", raw_title).strip()
        clean_title = re.sub(r" {2,}", " ", clean_title)
        if len(clean_title) > ACK_MAX_TITLE_CHARS:
            raise ValueError("ack title exceeds max length")

        if not clean_status and not done and not clean_title:
            raise ValueError("ack requires a status message, --title, or --done")
        now_dt = self.now_fn()
        clean_until = self._wait_until(until, now_dt, status=clean_status, done=done)

        now_str = iso_utc(now_dt)
        title_applied = False
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            if receipt_key and self.conn.execute("SELECT 1 FROM meta WHERE key = ?", (receipt_key,)).fetchone():
                raise DropAlreadySettled(receipt_key)
            row = resolve_item_row(self.conn, code_norm)
            if row is None:
                raise ValueError("card not found")
            if row["owner"] != owner:
                raise ValueError(f"cross-owner ack refused: card belongs to workspace {row['owner']}; caller workspace {owner}; use --owner {row['owner']}")
            asked_code = str(row["code"]).upper()
            row = self._live_thread_row_in_tx(owner, row)
            canonical = str(row["code"]).upper()
            if done and row["status"] == "open":
                # Nothing is owed on a card the operator has yet to answer, and a close written now would hide
                # the work his later tap starts.
                raise ValueError(f"nothing to close: {canonical} still waits on {OWNER_NAME}; send the status without --done")
            prev_row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (f"waiting_ack:{canonical}",)).fetchone()
            try:
                prev_obj = json.loads(prev_row["value"]) if prev_row is not None and prev_row["value"] else None
            except ValueError:
                prev_obj = None
            # A close is written once, with its evidence, by the ack that closed the row while it was owed
            # (closed_at). After that the record only grows: later statuses join the history, nothing replaces it.
            closed = prev_obj if isinstance(prev_obj, dict) and prev_obj.get("closed_at") else None
            closes = bool(done and closed is None and self._owed_in_tx(row))
            replay = bool(clean_proof and closed is not None and closed.get("proof") == clean_proof)
            if clean_proof and not closes and not replay:
                # A plain status ack is itself an owed marker, so a thank-you sent after this refusal would put the card
                # back in Working with nobody owing it. The refusal names the reply that leaves it closed.
                raise ValueError(
                    f"nothing owed on {canonical}: " + ("it is already closed" if closed is not None else "no agent owes this card")
                    + f"; to reply without reopening it in Working: steer ack {canonical} \"<reply>\" --done --send"
                )
            if clean_title and str(row["kind"] or "").strip().lower() == "dump":
                self.conn.execute(
                    "UPDATE items SET subject = ?, updated_at = ? WHERE id = ?",
                    (clean_title, now_str, row["id"]),
                )
                title_applied = True
            if (clean_status or done) and not replay:
                history: List[Dict[str, Any]] = []
                if isinstance(prev_obj, dict):
                    raw_hist = prev_obj.get("history")
                    for h in raw_hist[-10:] if isinstance(raw_hist, list) else [prev_obj]:
                        if not isinstance(h, dict) or not str(h.get("status") or "").strip():
                            continue
                        entry = {
                            "status": str(h["status"]).strip(),
                            "at": h.get("at"),
                            "sender": h.get("sender"),
                            "done": bool(h.get("done")),
                        }
                        if old_provider := normalize_provider(h.get("provider")):
                            entry["provider"] = old_provider
                        if old_model := normalize_model(h.get("model")):
                            entry["model"] = old_model
                        if old_effort := normalize_effort(h.get("effort")):
                            entry["effort"] = old_effort
                        if isinstance(h.get("proof"), str) and h["proof"]:
                            entry["proof"] = h["proof"]
                        history.append(entry)
                payload = {
                    "status": clean_status,
                    "at": now_str,
                    "sender": effective_sender,
                    "done": bool(done),
                }
                if clean_provider := normalize_provider(provider):
                    payload["provider"] = clean_provider
                if clean_model := normalize_model(model):
                    payload["model"] = clean_model
                if clean_effort := normalize_effort(effort):
                    payload["effort"] = clean_effort
                if clean_proof:
                    payload["proof"] = clean_proof
                    payload["status"] = clean_status = clean_status or "Done"
                if clean_until:
                    payload["until"] = clean_until
                if clean_status:
                    same = history and history[-1]["status"] == clean_status and history[-1]["sender"] == effective_sender
                    if same and closed is None:
                        history[-1] = dict(payload)
                    else:
                        history.append(dict(payload))
                if closed is not None:
                    # Already closed: the close and its proof stay as written; this status only joins the history.
                    payload = {k: v for k, v in closed.items() if k != "history"}
                elif closes:
                    payload["closed_at"] = now_str
                payload["history"] = history[-10:]
                self.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (f"waiting_ack:{canonical}", json.dumps(payload, ensure_ascii=False)),
                )
            if done and not replay:
                self.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')",
                    (f"dismissed_waiting:{canonical}",),
                )
            if receipt_key:
                self.conn.execute(
                    "INSERT INTO meta(key, value) VALUES (?, ?)", (receipt_key, f"acked:{canonical}{':done' if done else ''}")
                )
            self.conn.execute("COMMIT")
        except BaseException:
            try:
                self.conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        out: Dict[str, Any] = {
            "action": "ack",
            "owner": owner,
            "code": canonical,
            "status": clean_status,
            "title": clean_title if title_applied else "",
            "title_applied": title_applied,
            "at": now_str,
            "sender": effective_sender,
            "done": bool(done),
            "dismissed": bool(done),
        }
        if clean_proof:
            out["proof"] = clean_proof
        if clean_until:
            out["until"] = clean_until
        if closes:
            out["closed"] = True  # this ack closed a row that was owed; closed_24h lists it from now on
        elif closed is not None:
            out["already_closed"] = True
            out["closed_at"] = closed.get("closed_at")
        if canonical != asked_code:
            out["threaded_to"] = canonical
            out["asked_code"] = asked_code
        return out

    @staticmethod
    def _wait_until(until: Any, now: dt.datetime, *, status: str, done: bool) -> str:
        """The stored form of an ack's --until: an ISO UTC time ahead of now and at most WAIT_UNTIL_MAX_DAYS out."""
        raw = str(until or "").strip()
        if not raw:
            return ""
        if done:
            raise ValueError("--until is for a wait; a close (--done or --proof) takes no due time")
        if not status:
            raise ValueError('--until needs a status that says what you are waiting for: steer ack CODE "<next step> by <time>" --until <time>')
        if not ALERT_ISO_RE.fullmatch(raw):
            raise ValueError("ack until must be an ISO time")
        try:
            at = parse_iso(raw)
        except (ValueError, OverflowError):  # month 13, or a year-1/9999 time an offset pushes past UTC's range
            raise ValueError("ack until must be a real ISO time within range") from None
        if at <= now or at - now > dt.timedelta(days=WAIT_UNTIL_MAX_DAYS):
            raise ValueError(f"ack until must be in the future and at most {WAIT_UNTIL_MAX_DAYS} days away")
        return iso_utc(at)

    def _owed_in_tx(self, row: sqlite3.Row) -> bool:
        """Is ``row`` an obligation an agent can close right now: owed by Working's own rule (WAITING_OWED_SQL), not
        closed or dismissed, and not carried on by a later card."""
        return self.conn.execute(
            f"SELECT 1 FROM {WAITING_FROM_SQL} WHERE i.id = ? AND {WAITING_OWED_SQL} AND NOT {WAITING_CLOSED_SQL} "
            f"AND NOT EXISTS (SELECT 1 FROM items child WHERE {WAITING_TAKEOVER_SQL})",
            (row["id"],),
        ).fetchone() is not None

    def _close_mode_in_tx(self, owner: str, code: Any) -> Optional[str]:
        """What a new card may do to the card ``code`` that it names with --closes or --parent. Judged once, at the
        start of the new card's transaction, before that card exists and can itself stand in for a row; both
        flags read this one answer, and each target gets exactly one outcome. None when the code does not name
        exactly one row of this workspace (a code two rows share is touched by nothing). Otherwise:

        - ``close``: the row was owed. The new card may be recorded as what closed it (_stamp_closed_by_in_tx);
          this is the only outcome the ledger lists as completed.
        - ``replace``: the row is in Working only because the operator flagged it Fix & resend before answering
          it (the flag is its decision). The corrected card takes its Working row away; no work was completed.
        - ``fold``: anything else. If it is still an open, unanswered card the new card may replace it (a fold);
          a read FYI, an answered card nobody owes and a row already closed are left exactly as they are."""
        try:
            row = resolve_item_row(self.conn, code)
        except AmbiguousCardCode:
            return None
        if row is None or row["owner"] != owner:
            return None
        if not self._owed_in_tx(row):
            return "fold"
        flag = self.conn.execute(
            "SELECT value FROM meta WHERE key = ?", (f"fix_resend:{str(row['code']).upper()}",)
        ).fetchone()
        try:
            flag_decision = json.loads(flag["value"]).get("decision_id") if flag is not None else None
        except (ValueError, AttributeError):
            flag_decision = None
        return "replace" if flag_decision and flag_decision == row["decision_id"] else "close"

    def _closes_plan_in_tx(self, owner: str, closes_codes: Any) -> List[Tuple[str, str]]:
        """--closes as (code, _close_mode_in_tx) for each of the first MAX_CLOSES_CODES codes that names exactly one
        row of this workspace."""
        plan: List[Tuple[str, str]] = []
        for raw in (closes_codes[:MAX_CLOSES_CODES] if isinstance(closes_codes, list) else []):
            cand = str(raw or "").strip().upper()
            if not cand or any(cand == c for c, _ in plan) or not CARD_CODE_RE.fullmatch(cand):
                continue
            mode = self._close_mode_in_tx(owner, cand)
            if mode is not None:
                plan.append((cand, mode))
        return plan

    def _apply_closes_in_tx(self, owner: str, plan: List[Tuple[str, str]], into_code: str, now_str: str, skip: Collection[str]) -> List[str]:
        """Carry out a _closes_plan_in_tx for the card ``into_code``; returns the codes it folded. ``skip``: codes
        the caller has already dealt with (the card itself, a card it just superseded)."""
        folded: List[str] = []
        for code, mode in plan:
            if code == str(into_code).upper() or code in skip:
                continue
            if mode == "close":
                self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')", (f"dismissed_waiting:{code}",))
                self._stamp_closed_by_in_tx(code, into_code, now_str)
            elif mode == "replace":
                self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')", (f"dismissed_waiting:{code}",))
            else:
                ok_fold, _ = self._fold_open_unanswered_in_tx(owner=owner, target_code=code, into_code=into_code, now_str=now_str)
                if ok_fold:
                    folded.append(code)
        return folded

    def _stamp_closed_by_in_tx(self, code: str, closer_code: str, now_str: str) -> None:
        """The ledger's "closed by a card" entry, for a row that was owed when the closing card's transaction
        began: who closed it and when, written together and once. The first closure stands: a later card, or a
        later refresh of the same card, rewrites neither. closed_24h dates the close by this time, never by the
        age of the card that did it."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (f"waiting_closed_by:{code}", str(closer_code).upper())
        )
        if cur.rowcount == 1:
            self.conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (f"{WAITING_CLOSED_AT_META_PREFIX}{code}", now_str)
            )

    def _live_thread_row_in_tx(self, owner: str, row: sqlite3.Row) -> sqlite3.Row:
        """The card that now stands for ``row``'s topic: follow same-owner folded_into, then the card that
        replaced its Waiting row (waiting_closed_by), then the later card Working lists in its place (a follow-up
        dump or a newer card on the topic: WAITING_TAKEOVER_SQL), at most 12 hops and cycle-safe."""
        seen = {str(row["code"]).upper()}
        for _ in range(12):
            nxt = str(row["folded_into"] or "").strip().upper()
            if not nxt:
                closer = self.conn.execute(
                    "SELECT value FROM meta WHERE key = ?", (f"waiting_closed_by:{str(row['code']).upper()}",)
                ).fetchone()
                nxt = str(closer["value"] if closer is not None else "").strip().upper()
            if not nxt:
                later = self.conn.execute(
                    f"SELECT child.code FROM {WAITING_FROM_SQL} JOIN items child ON {WAITING_TAKEOVER_SQL} "
                    "WHERE i.id = ? AND i.status IN ('answered', 'delivered') ORDER BY child.id DESC LIMIT 1",
                    (row["id"],),
                ).fetchone()
                nxt = str(later["code"] if later is not None else "").strip().upper()
            if not nxt or nxt in seen or not CARD_CODE_RE.fullmatch(nxt):
                break
            try:
                # Unbound on purpose: the ack is stored under the bare code (waiting_ack:<CODE>), so a code two
                # workspaces share stands for neither and the ack stays on the card it named.
                nxt_row = resolve_item_row(self.conn, nxt)
            except AmbiguousCardCode:
                break
            if nxt_row is None or nxt_row["owner"] != owner:
                break
            seen.add(nxt)
            row = nxt_row
        return row

    @staticmethod
    def _enforce_project_link(subject: str, body: str, context: str, links: List[Dict[str, str]]) -> None:
        """The gate's missing-project-link rule on the links this write will store (enrichment + inheritance)."""
        if missing_linear_project_link(subject, body, context, links):
            raise MissingProjectLink("missing-project-link")

    def create_item(
        self,
        *,
        owner: str,
        body: str,
        context: str = "",
        kind: str = "question",
        urgency: str = "normal",
        subject: str = "",
        target_agent: Optional[str] = None,
        media_path: Optional[str] = None,
        media_paths: Optional[List[str]] = None,
        links: Optional[List[Dict[str, str]]] = None,
        options: Optional[List[Dict[str, str]]] = None,
        action_meta: Optional[Dict[str, Any]] = None,
        code: Optional[str] = None,
        parent_code: Optional[str] = None,
        closes_codes: Optional[List[str]] = None,
        topic_key: Optional[str] = None,
        sender: Optional[str] = None,
        expiry_hours: int = DEFAULT_EXPIRY_HOURS,
        provider: Optional[str] = None,
        model: Optional[str] = "",
        effort: Optional[str] = "",
        routine_id: Optional[str] = None,
        reply_to: Optional[str] = None,
        enforce_project_link: bool = False,
        fallback_project_links: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        if owner not in OWNERS:
            raise ValueError(f"unknown owner: {owner!r}")
        # `steer reply`: a plain threaded child of one open card. The parent is re-checked inside the insert
        # transaction below, and nothing here may revise, fold, consume or close another card.
        reply_parent: Optional[str] = None
        if reply_to is not None:
            reply_parent = str(reply_to or "").strip().upper()
            if not CARD_CODE_RE.fullmatch(reply_parent):
                raise ValueError("reply parent code is invalid")
            if str(kind or "").strip().lower() != "notice" or options or topic_key is not None or closes_codes or code is not None:
                raise ValueError("a reply is a plain notice: no options, topic, closes or explicit code")
            if parent_code is not None and str(parent_code).strip().upper() != reply_parent:
                raise ValueError("reply parent does not match parent_code")
            parent_code = reply_parent
        clean_provider = normalize_provider(provider)
        clean_model = normalize_model(model) if model is not None else None
        clean_effort = normalize_effort(effort)
        clean_routine_id = validate_routine_id(routine_id)
        clean_topic_key: Optional[str] = None
        if topic_key is not None:
            clean_topic_key = validate_topic_key(topic_key)
        kind_norm = str(kind or "question").strip().lower()
        if kind_norm in ("fyi", "ack"):
            kind_norm = "notice"
        if kind_norm not in ("question", "approval", "dump", "notice", "action"):
            kind_norm = "question"
        kind = kind_norm
        clean_action_meta: Optional[Dict[str, Any]] = None
        if kind == "action":
            validated_am = validate_action_meta(action_meta)
            clean_action_meta = validated_am or None
            if not str(body or "").strip():
                fallback_body = (
                    (validated_am.get("unblocks") or "")
                    or ((validated_am.get("steps") or [""])[0] if validated_am.get("steps") else "")
                    or str(subject or "").strip()
                )
                body = fallback_body
        clean_action_meta_json = json.dumps(clean_action_meta) if clean_action_meta else None
        all_media: List[str] = []
        if media_path:
            all_media.append(media_path)
        for mp in (media_paths or []):
            if mp and mp not in all_media:
                all_media.append(mp)
        validate_outbound_payload(body, all_media[0] if all_media else None)
        for mp in all_media[1:]:
            validate_outbound_payload(body, mp)
        ctx_raw = str(context or "")
        if len(ctx_raw) > MAX_RAW_CONTEXT_CHARS:
            raise ValueError(f"context exceeds {MAX_RAW_CONTEXT_CHARS} chars")
        if credential_like_with_urls(subject) or credential_like_with_urls(body) or credential_like_with_urls(ctx_raw):
            raise ValueError("outbound text contains credential-like material")
        context = normalize_context(ctx_raw)
        clean_links: List[Dict[str, str]] = []
        for lk in (links or []):
            if isinstance(lk, dict):
                url = str(lk.get("url") or "").strip()
                label = str(lk.get("label") or url).strip()
                kind_lk = str(lk.get("kind") or "link").strip().lower()
                if url.startswith(("https://", "http://")):
                    if screen_link_url(url) or credential_like_with_urls(label):
                        raise ValueError("outbound link contains credential-like material")
                    entry_lk = {"label": label[:80], "url": url}
                    if kind_lk in ("project", "issue", "pr", "link"):
                        entry_lk["kind"] = kind_lk
                    clean_links.append(entry_lk)
        clean_options: List[Dict[str, Any]] = []
        for opt in (options or []):
            if isinstance(opt, dict):
                key = str(opt.get("key") or "").strip().upper()[:8]
                label = str(opt.get("label") or key).strip()[:160]
                if key and label:
                    detail = str(opt.get("detail") or "").strip()[:300]
                    if credential_like_with_urls(label) or (detail and credential_like_with_urls(detail)):
                        raise ValueError("outbound option contains credential-like material")
                    entry_opt: Dict[str, Any] = {"key": key, "label": label}
                    if detail:
                        entry_opt["detail"] = detail
                    if opt.get("recommended"):
                        entry_opt["recommended"] = True
                    clean_options.append(entry_opt)
        letter, default_orch, _, _ = OWNERS[owner]
        target = target_agent or default_orch
        now = self.now_fn()
        created = iso_utc(now)
        expires = iso_utc(now + dt.timedelta(hours=expiry_hours)) if expiry_hours > 0 else None
        primary_media = all_media[0] if all_media else None

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            closes_plan = self._closes_plan_in_tx(owner, closes_codes)
            if reply_parent is not None:
                parents = self.conn.execute(
                    "SELECT code, owner, status, folded_into, target_agent FROM items WHERE UPPER(code) = ?", (reply_parent,)
                ).fetchall()
                if len(parents) != 1:
                    raise ValueError("reply parent not found" if not parents else "reply parent code is ambiguous")
                prow = parents[0]
                if prow["owner"] != owner:
                    raise ValueError("reply parent not found")
                if prow["status"] != "open" or prow["folded_into"] is not None:
                    raise ValueError("reply parent is closed; a reply only threads onto an open card")
                parent_code = str(prow["code"])
                # Address the reply to the parent's target as it stands now (an Alert may have been reassigned
                # since the caller looked). The authenticated sender never becomes the target.
                target = prow["target_agent"] or default_orch
            # 1. Living Topic Key (HS117):
            # - Same-code in-place update is allowed ONLY for pure non-decision notices
            #   (existing.kind == 'notice' AND kind == 'notice' with no options) OR truly identical
            #   decision-bearing content (no change to kind/subject/body/context/options/links/media).
            # - For ANY decision-bearing card whose content changes (or notice <-> decision transition),
            #   ALWAYS issue a FRESH card code AND atomically silently fold the old unanswered card
            #   (folded_into = new_code, status = 'delivered', dismissed_waiting) in this same
            #   BEGIN IMMEDIATE transaction, carrying forward revision_count + revisions_json and
            #   preserving items.target_agent immutably so the operator still sees strictly 1 active card
            #   while NO stale code-only/iMessage reply can ever authorize revised text/context/options!
            superseded_live_code: Optional[str] = None
            superseded_live_parent: Optional[str] = None
            carried_revision_count = 1
            carried_revisions_json = "[]"
            if clean_topic_key is not None and code is None:
                existing_live = self.conn.execute(
                    """
                    SELECT * FROM items
                    WHERE owner = ? AND topic_key = ?
                      AND status = 'open'
                      AND decision_id IS NULL
                      AND resolved_at IS NULL
                      AND snoozed_until IS NULL
                      AND alert_key IS NULL
                    ORDER BY id DESC LIMIT 1
                    """,
                    (owner, clean_topic_key),
                ).fetchone()
                if existing_live is not None and clean_topic_key == RELEASE_TOPIC_KEY:
                    # Release approvals revise or fold only each other. Any other card on this topic is
                    # someone's open question: refuse the collision here, in the same transaction, untouched.
                    from steer_cli import is_release_approval
                    if not (is_release_approval(kind, context)
                            and is_release_approval(existing_live["kind"], existing_live["context"])):
                        raise TopicCollisionError(
                            f"topic {RELEASE_TOPIC_KEY} already holds open card {existing_live['code']}, "
                            "which is not a release approval of the same kind; nothing was changed")
                if existing_live is not None:
                    existing_kind = str(existing_live["kind"] or "question").strip().lower()
                    try:
                        existing_opts = json.loads(existing_live["options_json"] or "[]")
                        if not isinstance(existing_opts, list):
                            existing_opts = []
                    except ValueError:
                        existing_opts = []
                    try:
                        existing_links = json.loads(existing_live["links_json"] or "[]")
                        if not isinstance(existing_links, list):
                            existing_links = []
                    except ValueError:
                        existing_links = []
                    # Precedence, one rule for every route: the live topic card this write refreshes or replaces
                    # is the thread source; only without one does the resolved parent supply the project link below.
                    clean_links = inherit_project_links(clean_links, existing_links)
                    try:
                        existing_media = json.loads(existing_live["media_paths_json"] or "[]")
                        if not isinstance(existing_media, list):
                            existing_media = []
                    except ValueError:
                        existing_media = []

                    is_pure_notice_refresh = (
                        existing_kind == "notice"
                        and kind == "notice"
                        and not existing_opts
                        and not clean_options
                    )
                    is_identical_content = (
                        existing_kind == kind
                        and str(existing_live["subject"] or "") == subject
                        and str(existing_live["body"] or "") == body
                        and str(existing_live["context"] or "") == context
                        and _canonical_options_signature(existing_opts) == _canonical_options_signature(clean_options)
                        and existing_links == clean_links
                        and existing_media == all_media
                        and str(existing_live["action_meta_json"] or "") == str(clean_action_meta_json or "")
                    )

                    new_rev = int(existing_live["revision_count"] or 1) + 1
                    try:
                        prev_revs = json.loads(existing_live["revisions_json"] or "[]")
                        if not isinstance(prev_revs, list):
                            prev_revs = []
                    except ValueError:
                        prev_revs = []
                    sender_raw = str(sender or "").strip().lower()
                    rev_sender = sender_raw if (sender_raw and ALERT_ROLE_RE.fullmatch(sender_raw)) else ""
                    rev_sender_label = (
                        humanize_alert_role(rev_sender, owner)
                        if rev_sender
                        else humanize_alert_role(existing_live["target_agent"] or owner, owner)
                    )
                    prev_subj = CONTROL_CHAR_RE.sub("", str(existing_live["subject"] or "")).strip()[:120]
                    prev_revs.append({
                        "rev": new_rev,
                        "at": created,
                        "sender": rev_sender,
                        "sender_label": rev_sender_label,
                        "prev_subject": prev_subj,
                    })
                    revisions_trimmed = prev_revs[-TOPIC_MAX_REVISIONS:]

                    if is_pure_notice_refresh or is_identical_content:
                        # Same card code, updated in place: after the card's own links, its stored parent is its
                        # thread; the workspace cache is only the last resort.
                        clean_links = inherit_project_links(
                            clean_links, card_project_links(self.conn, owner, existing_live["parent_code"])
                        )
                        clean_links = inherit_project_links(clean_links, fallback_project_links)
                        if enforce_project_link:
                            self._enforce_project_link(subject, body, context, clean_links)
                    if is_pure_notice_refresh or is_identical_content:
                        stored_rev = new_rev if is_pure_notice_refresh else int(existing_live["revision_count"] or 1)
                        stored_revs_json = (
                            json.dumps(revisions_trimmed)
                            if is_pure_notice_refresh
                            else (existing_live["revisions_json"] or "[]")
                        )
                        stored_routine_id = (
                            clean_routine_id
                            if (is_pure_notice_refresh and not is_identical_content)
                            else (clean_routine_id or normalize_routine_id(existing_live["routine_id"]))
                        )
                        # Never mutate items.target_agent, status, decision_id, resolved_at, or snoozed_until!
                        self.conn.execute(
                            """
                            UPDATE items
                            SET urgency = ?, subject = ?, body = ?, context = ?,
                                media_path = ?, media_paths_json = ?, links_json = ?,
                                updated_at = ?, expires_at = ?, revision_count = ?, revisions_json = ?,
                                provider = CASE WHEN model = '' AND ? IS NOT NULL THEN COALESCE(NULLIF(?, ''), provider) ELSE ? END,
                                model = ?,
                                effort = ?,
                                routine_id = ?
                            WHERE id = ? AND status = 'open' AND decision_id IS NULL
                              AND resolved_at IS NULL AND snoozed_until IS NULL
                            """,
                            (
                                urgency, subject, body, context,
                                primary_media, json.dumps(all_media), json.dumps(clean_links),
                                created, expires, stored_rev,
                                stored_revs_json, clean_model, clean_provider, clean_provider, clean_model, clean_effort, stored_routine_id, existing_live["id"],
                            ),
                        )
                        verified_live_closes: List[str] = [c for c, _ in closes_plan if c != existing_live["code"].upper()]
                        folded_codes: List[str] = self._apply_closes_in_tx(owner, closes_plan, existing_live["code"], created, ())
                        consumed_ref = self._consume_catchup_exec_in_tx(
                            owner=owner,
                            kind=kind,
                            target_item_id=int(existing_live["id"]),
                            parent_code=(parent_code or "").strip().upper() or None,
                            closes_codes=verified_live_closes,
                            now_str=created,
                            allow_update=True,
                        )
                        if is_pure_notice_refresh and consumed_ref is None:
                            # Content was replaced without consuming a skill-backed catch-up execution:
                            # clear any prior persisted skill_ref so a non-skill update cannot inherit it.
                            self.conn.execute(
                                "DELETE FROM meta WHERE key = ?",
                                (f"{ITEM_SKILL_REF_META_PREFIX}{int(existing_live['id'])}",),
                            )
                        self.conn.execute("COMMIT")
                        return {
                            "id": existing_live["id"],
                            "code": existing_live["code"],
                            "owner": owner,
                            "target_agent": existing_live["target_agent"],
                            "urgency": urgency,
                            "status": "open",
                            "updated": True,
                            "revision_count": stored_rev,
                            "topic_key": clean_topic_key,
                            "folded": folded_codes,
                        }
                    else:
                        superseded_live_code = str(existing_live["code"]).upper()
                        superseded_live_parent = (
                            str(existing_live["parent_code"]).strip().upper()
                            if existing_live["parent_code"]
                            else None
                        )
                        carried_revision_count = new_rev
                        carried_revisions_json = json.dumps(revisions_trimmed)
                        # Preserve the living topic's verified target_agent immutably across revisions!
                        if existing_live["target_agent"]:
                            target = str(existing_live["target_agent"])

            resolved_parent = (parent_code or "").strip().upper() or None
            if resolved_parent:
                # Bind parent strictly to same owner so one business cannot attach to or suppress another's cards
                exists = self.conn.execute(
                    "SELECT 1 FROM items WHERE UPPER(code) = ? AND owner = ?",
                    (resolved_parent, owner),
                ).fetchone()
                if not exists:
                    resolved_parent = None
            # Only an explicit, verified --parent may replace its parent below (never an inferred one).
            given_parent = resolved_parent
            if not resolved_parent and subject:
                m_par = re.match(r"^(?:re:\s*)?([A-Z]{1,3}\d{1,5})\b", subject.strip())
                if m_par:
                    cand_par = m_par.group(1).upper()
                    exists = self.conn.execute(
                        "SELECT 1 FROM items WHERE UPPER(code) = ? AND owner = ?",
                        (cand_par, owner),
                    ).fetchone()
                    if exists:
                        resolved_parent = cand_par
            if not resolved_parent and superseded_live_parent:
                exists = self.conn.execute(
                    "SELECT 1 FROM items WHERE UPPER(code) = ? AND owner = ?",
                    (superseded_live_parent, owner),
                ).fetchone()
                if exists:
                    resolved_parent = superseded_live_parent
            explicit_parent = resolved_parent
            # If topic_key already has an answered/closed/snoozed card, auto-thread this fresh card onto it.
            if not resolved_parent and clean_topic_key is not None:
                if superseded_live_code is not None:
                    prior_topic = self.conn.execute(
                        "SELECT code FROM items WHERE owner = ? AND topic_key = ? AND alert_key IS NULL "
                        "AND UPPER(code) != ? AND folded_into IS NULL ORDER BY id DESC LIMIT 1",
                        (owner, clean_topic_key, superseded_live_code),
                    ).fetchone()
                else:
                    prior_topic = self.conn.execute(
                        "SELECT code FROM items WHERE owner = ? AND topic_key = ? AND alert_key IS NULL "
                        "ORDER BY id DESC LIMIT 1",
                        (owner, clean_topic_key),
                    ).fetchone()
                if prior_topic is not None:
                    resolved_parent = str(prior_topic["code"]).upper()

            verified_closes: List[str] = [c for c, _ in closes_plan]
            # --parent reads the same classification as --closes, for the same reason before the child row exists.
            # A code named by both gets its one outcome from closes_plan; the takeover below then leaves it alone.
            parent_mode = None if not given_parent or given_parent in verified_closes else self._close_mode_in_tx(owner, given_parent)

            # Generated Steer codes use disjoint <LETTER>S prefix (e.g. OS1, PS1) so they never collide with legacy IDs
            assigned_code = (code or _next_code(self.conn, f"{letter}S")).upper()
            if resolved_parent == assigned_code:
                resolved_parent = None
            # A follow-up (explicit, inferred or topic parent) keeps the thread's tracker project link.
            if resolved_parent:
                clean_links = inherit_project_links(clean_links, card_project_links(self.conn, owner, resolved_parent))
            # The workspace cache (issue -> project) is the last resort, after the card and its thread.
            clean_links = inherit_project_links(clean_links, fallback_project_links)
            if enforce_project_link:
                self._enforce_project_link(subject, body, context, clean_links)
            cur = self.conn.execute(
                """
                INSERT INTO items(code, kind, owner, target_agent, urgency, status, subject, body,
                                  context, media_path, media_paths_json, links_json, options_json,
                                  action_meta_json, created_at, expires_at, parent_code, topic_key,
                                  revision_count, revisions_json, updated_at, provider, model, effort, routine_id)
                VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assigned_code, kind, owner, target, urgency, subject, body, context,
                    primary_media, json.dumps(all_media), json.dumps(clean_links),
                    json.dumps([] if kind == "action" else clean_options),
                    clean_action_meta_json, created, expires, resolved_parent, clean_topic_key,
                    carried_revision_count, carried_revisions_json, created, clean_provider, clean_model, clean_effort, clean_routine_id,
                ),
            )
            item_id = cur.lastrowid
            folded_codes = []
            if superseded_live_code and superseded_live_code != assigned_code:
                ok_sup, _ = self._fold_open_unanswered_in_tx(
                    owner=owner,
                    target_code=superseded_live_code,
                    into_code=assigned_code,
                    now_str=created,
                    reason="Updated card details",
                )
                if ok_sup:
                    folded_codes.append(superseded_live_code)
            folded_codes.extend(self._apply_closes_in_tx(owner, closes_plan, assigned_code, created, tuple(folded_codes)))
            replaced_parent = None
            if reply_parent is None and parent_mode and given_parent != assigned_code and given_parent not in folded_codes:
                replaced_parent = self._take_over_parent_in_tx(owner, given_parent, assigned_code, kind, created, parent_mode)
                if replaced_parent:
                    folded_codes.append(replaced_parent)
            if reply_parent is None:
                self._consume_catchup_exec_in_tx(
                    owner=owner,
                    kind=kind,
                    target_item_id=int(item_id),
                    parent_code=explicit_parent,
                    closes_codes=verified_closes,
                    now_str=created,
                )
            self.conn.execute("COMMIT")
        except BaseException:
            try:
                self.conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        out: Dict[str, Any] = {
            "id": item_id,
            "code": assigned_code,
            "owner": owner,
            "target_agent": target,
            "urgency": urgency,
            "status": "open",
        }
        if clean_topic_key is not None:
            out["topic_key"] = clean_topic_key
            out["revision_count"] = carried_revision_count
            out["updated"] = False
        if superseded_live_code and superseded_live_code in folded_codes:
            out["superseded"] = superseded_live_code
        if replaced_parent:
            out["replaced_parent"] = replaced_parent
        if folded_codes:
            out["folded"] = folded_codes
        return out

    def _take_over_parent_in_tx(
        self, owner: str, parent_code: str, child_code: str, child_kind: str, now_str: str, mode: str,
    ) -> Optional[str]:
        """One topic, one card: a new card with an explicit --parent takes over from that parent. ``mode`` is the
        parent's _close_mode_in_tx, judged before the child existed (the same answer --closes reads), and the
        parent gets that one outcome:

        - ``fold`` and still open on the deck: it folds into the child (returned), so the operator sees one card.
          A notice only replaces another notice; it never removes a question or action he must answer. A parent
          nobody owes (a read FYI, a row already closed) is left as it is.
        - ``close`` (answered and owed): a question, approval or action child becomes the card for the topic, and
          the parent's Waiting row is recorded as closed by it.
        - ``replace`` (in Working only through a Fix & resend flag): the same child takes the flagged card's
          Working row away, and nothing is recorded as closed.
        A notice child never closes or replaces an answered parent (that takes --closes or `steer done`);
        Waiting only hides the parent while that notice is unread.
        """
        try:
            # Unbound on purpose: the takeover is recorded under the bare code (waiting_closed_by:<CODE>), so a
            # code that names two rows is taken over by nothing.
            prow = resolve_item_row(self.conn, parent_code)
        except AmbiguousCardCode:
            return None
        if prow is None or prow["owner"] != owner or prow["alert_key"] or child_kind == "dump":
            return None  # the operator's own follow-up thought never removes a card he has yet to answer
        pcode = str(prow["code"]).upper()
        if prow["status"] == "open":
            if mode != "fold" or (child_kind == "notice" and prow["kind"] != "notice"):
                return None
            ok_fold, _ = self._fold_open_unanswered_in_tx(
                owner=owner, target_code=pcode, into_code=child_code, now_str=now_str, reason="Replaced by a follow-up card",
            )
            return pcode if ok_fold else None
        if prow["status"] in ("answered", "delivered") and child_kind != "notice":
            if mode == "close":
                self._stamp_closed_by_in_tx(pcode, child_code, now_str)
            elif mode == "replace":
                self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')", (f"dismissed_waiting:{pcode}",))
        return None

    def upsert_alert_item(
        self,
        *,
        owner: str,
        alert_key: str,
        subject: str,
        body: str,
        alert_meta: Dict[str, Any],
        context: str = "",
        urgency: str = "normal",
        target_agent: Optional[str] = None,
        links: Optional[List[Dict[str, str]]] = None,
        expiry_hours: int = DEFAULT_EXPIRY_HOURS,
        history_entry: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Create or update a single living Alert card in place for (owner, alert_key). Never stacks duplicates."""
        if owner not in OWNERS:
            raise ValueError(f"unknown owner: {owner!r}")
        key = validate_alert_key(alert_key)
        urgency_norm = str(urgency or "normal").strip().lower()
        if urgency_norm not in ("urgent", "normal", "routine"):
            raise ValueError(f"invalid urgency: {urgency!r}")
        subj_clean = CONTROL_CHAR_RE.sub("", str(subject or "")).strip()[:120]
        if not subj_clean:
            raise ValueError("alert subject must be non-empty")
        validate_outbound_payload(body)
        if LOCAL_PATH_RE.search(subj_clean):
            raise ValueError("alert subject must not contain local filesystem paths")
        ctx_raw = str(context or "")
        if len(ctx_raw) > MAX_RAW_CONTEXT_CHARS:
            raise ValueError(f"context exceeds {MAX_RAW_CONTEXT_CHARS} chars")
        if ctx_raw and LOCAL_PATH_RE.search(ctx_raw):
            raise ValueError("alert context must not contain local filesystem paths")
        if credential_like_with_urls(subj_clean) or credential_like_with_urls(body) or credential_like_with_urls(ctx_raw):
            raise ValueError("outbound text contains credential-like material")
        ctx_clean = normalize_context(ctx_raw) if ctx_raw.strip() else ""
        clean_links = _validate_alert_links(links, field_name="links")
        clean_meta = validate_alert_meta(alert_meta, expected_key=key)
        extra_hist = _validate_alert_history([history_entry]) if history_entry is not None else []

        letter, default_orch, _, _ = OWNERS[owner]
        target = target_agent or clean_meta.get("owner_role") or default_orch
        now = self.now_fn()
        now_str = iso_utc(now)
        expires = iso_utc(now + dt.timedelta(hours=expiry_hours)) if expiry_hours > 0 else None

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            existing = self.conn.execute(
                "SELECT * FROM items WHERE owner = ? AND alert_key = ?",
                (owner, key),
            ).fetchone()
            if existing is not None:
                prev_meta: Dict[str, Any] = {}
                try:
                    parsed_prev = json.loads(existing["alert_meta_json"] or "{}")
                    if isinstance(parsed_prev, dict):
                        prev_meta = parsed_prev
                except ValueError:
                    prev_meta = {}
                prev_sev = str(prev_meta.get("severity") or "watch")
                if prev_sev not in ALERT_SEV_RANK:
                    prev_sev = "watch"
                new_sev = clean_meta["severity"]

                # HS146: track alert cycle; increment cycle whenever a resolved Alert reopens to active severity.
                old_cycle = max(1, int(prev_meta.get("cycle") or 1))
                old_notified_cycle = max(0, int(prev_meta.get("breakdown_notified_cycle") or 0))
                if prev_sev == "resolved" and new_sev != "resolved":
                    clean_meta["cycle"] = old_cycle + 1
                    clean_meta["breakdown_notified_cycle"] = old_notified_cycle
                else:
                    clean_meta["cycle"] = old_cycle
                    clean_meta["breakdown_notified_cycle"] = old_notified_cycle

                # Preserve any existing PM plain-English breakdown unless explicitly replaced
                if "breakdown" not in clean_meta and isinstance(prev_meta.get("breakdown"), dict):
                    clean_meta["breakdown"] = prev_meta["breakdown"]
                    if new_sev == "resolved":
                        clean_meta["wake_status"] = "resolved"
                    elif clean_meta.get("wake_status") in (None, "", "woken", "delivered", "uncertain", "investigating"):
                        clean_meta["wake_status"] = "breakdown_posted"

                # Preserve & append chronological history (capped at ALERT_MAX_HISTORY)
                history = list(prev_meta.get("history") or []) if isinstance(prev_meta.get("history"), list) else []
                if extra_hist:
                    history.extend(extra_hist)
                else:
                    if new_sev != prev_sev:
                        if new_sev == "resolved":
                            history.append({"at": now_str, "event": "resolved", "label": "Marked resolved", "severity": "resolved"})
                        elif ALERT_SEV_RANK[new_sev] > ALERT_SEV_RANK[prev_sev]:
                            ev = "reopened" if prev_sev == "resolved" else "escalated"
                            lbl = f"{'Reopened as' if ev == 'reopened' else 'Escalated to'} {new_sev.title()}"
                            history.append({"at": now_str, "event": ev, "label": lbl, "severity": new_sev})
                        else:
                            history.append({"at": now_str, "event": "updated", "label": f"Severity changed to {new_sev.title()}", "severity": new_sev})
                    else:
                        ev_cnt = clean_meta.get("events")
                        usr_cnt = clean_meta.get("users")
                        if ev_cnt != prev_meta.get("events") or usr_cnt != prev_meta.get("users"):
                            parts = []
                            if ev_cnt is not None:
                                parts.append(f"{ev_cnt} {'event' if ev_cnt == 1 else 'events'}")
                            if usr_cnt is not None:
                                parts.append(f"{usr_cnt} {'user' if usr_cnt == 1 else 'users'}")
                            lbl = f"Updated ({' · '.join(parts)})" if parts else "Alert updated"
                            history.append({"at": now_str, "event": "updated", "label": lbl, "severity": new_sev})
                        elif clean_meta.get("woke_at") and clean_meta.get("woke_at") != prev_meta.get("woke_at"):
                            who = clean_meta.get("owner_label") or humanize_alert_role(target, owner)
                            history.append({"at": clean_meta["woke_at"], "event": "woke", "label": f"Woke {who}", "severity": new_sev})
                clean_meta["history"] = history[-ALERT_MAX_HISTORY:]
                clean_meta = validate_alert_meta(clean_meta, expected_key=key)

                try:
                    prev_links = json.loads(existing["links_json"] or "[]")
                    if not isinstance(prev_links, list):
                        prev_links = []
                except ValueError:
                    prev_links = []
                merged_links = _merge_validated_links(prev_links, clean_links)

                escalated = ALERT_SEV_RANK[new_sev] > ALERT_SEV_RANK[prev_sev]
                if escalated:
                    reopened = (existing["status"] != "open") or bool(existing["snoozed_until"])
                    new_status = "open"
                    prev_dec = existing["decision_id"]
                    if prev_dec:
                        # Reconcile the superseded decision's delivery legs atomically inside this BEGIN IMMEDIATE
                        # transaction so a pending reply can NEVER split text vs. attachment:
                        #   - If NO leg (text or attachment) has started sending yet, cancel/delete ALL queued
                        #     legs for prev_dec together (matching undo_decision).
                        #   - If ANY leg is already in-flight or dispatched, persist continue_after_reopen = 1
                        #     atomically onto ALL legs of prev_dec so both text and attachment remain durably
                        #     authorized even if a 'sending' leg retries back to 'queued' on busy/error.
                        in_flight_text = self.conn.execute(
                            "SELECT 1 FROM deliveries WHERE item_id = ? AND decision_id = ? "
                            "AND status IN ('sending', 'delivered', 'uncertain') LIMIT 1",
                            (existing["id"], prev_dec),
                        ).fetchone()
                        in_flight_att = self.conn.execute(
                            "SELECT 1 FROM attachment_deliveries WHERE item_id = ? AND (decision_id = ? OR decision_id IS NULL) "
                            "AND status IN ('sending', 'stored', 'notified', 'uncertain') LIMIT 1",
                            (existing["id"], prev_dec),
                        ).fetchone()
                        if in_flight_text is None and in_flight_att is None:
                            self.conn.execute(
                                "DELETE FROM deliveries WHERE item_id = ? AND decision_id = ? AND status = 'queued'",
                                (existing["id"], prev_dec),
                            )
                            self.conn.execute(
                                "DELETE FROM attachment_deliveries WHERE item_id = ? AND (decision_id = ? OR decision_id IS NULL) "
                                "AND status = 'queued'",
                                (existing["id"], prev_dec),
                            )
                            flag = self.conn.execute(
                                "SELECT value FROM meta WHERE key = ?",
                                (f"fix_resend:{str(existing['code']).upper()}",),
                            ).fetchone()
                            if flag is not None:
                                try:
                                    flag_dec = json.loads(flag["value"]).get("decision_id")
                                except (ValueError, AttributeError):
                                    flag_dec = None
                                if flag_dec == prev_dec:
                                    self.conn.execute(
                                        "DELETE FROM meta WHERE key = ?",
                                        (f"fix_resend:{str(existing['code']).upper()}",),
                                    )
                        else:
                            self.conn.execute(
                                "UPDATE deliveries SET continue_after_reopen = 1 WHERE item_id = ? AND decision_id = ?",
                                (existing["id"], prev_dec),
                            )
                            self.conn.execute(
                                "UPDATE attachment_deliveries SET continue_after_reopen = 1 "
                                "WHERE item_id = ? AND (decision_id = ? OR decision_id IS NULL)",
                                (existing["id"], prev_dec),
                            )
                    self.conn.execute(
                        """
                        UPDATE items
                        SET target_agent = ?, urgency = ?, status = 'open', subject = ?, body = ?, context = ?,
                            links_json = ?, alert_meta_json = ?, updated_at = ?, resolved_at = NULL,
                            decision_id = NULL, reply_text = NULL, reply_links_json = '[]',
                            snoozed_until = NULL, expires_at = ?
                        WHERE id = ?
                        """,
                        (
                            target, urgency_norm, subj_clean, body, ctx_clean,
                            json.dumps(merged_links), json.dumps(clean_meta), now_str,
                            expires, existing["id"],
                        ),
                    )
                else:
                    reopened = False
                    new_status = existing["status"]
                    self.conn.execute(
                        """
                        UPDATE items
                        SET target_agent = ?, urgency = ?, subject = ?, body = ?, context = ?,
                            links_json = ?, alert_meta_json = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            target, urgency_norm, subj_clean, body, ctx_clean,
                            json.dumps(merged_links), json.dumps(clean_meta), now_str,
                            existing["id"],
                        ),
                    )
                self.conn.execute("COMMIT")
                return {
                    "id": existing["id"],
                    "code": existing["code"],
                    "owner": owner,
                    "target_agent": target,
                    "urgency": urgency_norm,
                    "status": new_status,
                    "updated": True,
                    "reopened": reopened,
                    "escalated": escalated,
                    "alert_key": key,
                }

            # Insert single new living Alert card
            history: List[Dict[str, Any]] = list(clean_meta.get("history") or [])
            if extra_hist:
                history.extend(extra_hist)
            elif not history:
                sev_lbl = clean_meta["severity"].title()
                history.append({"at": now_str, "event": "opened", "label": f"Opened ({sev_lbl})", "severity": clean_meta["severity"]})
                if clean_meta.get("woke_at") and clean_meta.get("wake_status") in ("woken", "delivered", "uncertain", "investigating"):
                    who = clean_meta.get("owner_label") or humanize_alert_role(target, owner)
                    history.append({"at": clean_meta["woke_at"], "event": "woke", "label": f"Woke {who}", "severity": clean_meta["severity"]})
            clean_meta["history"] = history[-ALERT_MAX_HISTORY:]
            clean_meta = validate_alert_meta(clean_meta, expected_key=key)

            assigned_code = _next_code(self.conn, f"{letter}S").upper()
            cur = self.conn.execute(
                """
                INSERT INTO items(code, kind, owner, target_agent, urgency, status, subject, body,
                                  context, media_path, media_paths_json, links_json, options_json,
                                  created_at, expires_at, parent_code, alert_key, alert_meta_json, updated_at)
                VALUES (?, 'notice', ?, ?, ?, 'open', ?, ?, ?, NULL, '[]', ?, '[]', ?, ?, NULL, ?, ?, ?)
                """,
                (
                    assigned_code, owner, target, urgency_norm, subj_clean, body, ctx_clean,
                    json.dumps(clean_links), now_str, expires, key, json.dumps(clean_meta), now_str,
                ),
            )
            item_id = cur.lastrowid
            self.conn.execute("COMMIT")
            return {
                "id": item_id,
                "code": assigned_code,
                "owner": owner,
                "target_agent": target,
                "urgency": urgency_norm,
                "status": "open",
                "updated": False,
                "reopened": False,
                "escalated": False,
                "alert_key": key,
            }
        except BaseException:
            try:
                self.conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    def merge_alert_breakdown(
        self,
        *,
        owner: str,
        parent_code: str,
        body: str,
        subject: str = "",
        context: str = "",
        links: Optional[List[Dict[str, str]]] = None,
        sender: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Merge a same-owner PM plain-English breakdown directly into an existing living Alert card.

        Preserves the Alert card's verified target_agent and decision/snooze/resolved state untouched;
        only updates breakdown, links, timeline, subject/body, and updated_at inside BEGIN IMMEDIATE.
        """
        if owner not in OWNERS:
            raise ValueError(f"unknown owner: {owner!r}")
        pcode = str(parent_code or "").strip().upper()
        if not pcode:
            raise ValueError("parent_code is required")
        # Screen ALL prose and link URLs BEFORE touching SQLite (zero persistence on secrets/bearer URLs).
        validate_outbound_payload(body)
        subj_clean = CONTROL_CHAR_RE.sub("", str(subject or "")).strip()[:120]
        if subj_clean and LOCAL_PATH_RE.search(subj_clean):
            raise ValueError("breakdown subject must not contain local filesystem paths")
        ctx_raw = str(context or "")
        if len(ctx_raw) > MAX_RAW_CONTEXT_CHARS:
            raise ValueError(f"context exceeds {MAX_RAW_CONTEXT_CHARS} chars")
        if ctx_raw and LOCAL_PATH_RE.search(ctx_raw):
            raise ValueError("breakdown context must not contain local filesystem paths")
        if credential_like_with_urls(subj_clean) or credential_like_with_urls(body) or credential_like_with_urls(ctx_raw):
            raise ValueError("outbound text contains credential-like material")
        clean_links = _validate_alert_links(links, field_name="links")
        ctx_clean = normalize_context(ctx_raw) if ctx_raw.strip() else ""

        now = self.now_fn()
        now_str = iso_utc(now)

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = resolve_item_row(self.conn, pcode)
            if row is None or not row["alert_key"]:
                raise KeyError(f"alert item not found: {pcode!r}")
            if row["owner"] != owner:
                raise ValueError("cross-owner parent_code refused")

            try:
                meta = json.loads(row["alert_meta_json"] or "{}")
                if not isinstance(meta, dict):
                    meta = {}
            except ValueError:
                meta = {}
            if "alert_key" not in meta:
                meta["alert_key"] = row["alert_key"]
            if meta.get("severity") not in ALERT_SEVERITIES:
                meta["severity"] = "urgent" if row["urgency"] == "urgent" else "watch"

            # Breakdown author comes strictly from the authenticated envelope sender (fallback to existing
            # alert owner label only for direct local tests with no envelope; never payload target_agent).
            sender_raw = str(sender or "").strip().lower()
            sender_clean = sender_raw if (sender_raw and ALERT_ROLE_RE.fullmatch(sender_raw)) else ""
            if sender_clean:
                sender_label = humanize_alert_role(sender_clean, owner)
            else:
                existing_owner_label = str(meta.get("owner_label") or "").strip()
                sender_label = existing_owner_label or humanize_alert_role(row["target_agent"] or owner, owner)

            breakdown_obj: Dict[str, Any] = {
                "body": body.strip(),
                "context": ctx_clean,
                "links": clean_links,
                "sender": sender_clean,
                "sender_label": sender_label,
                "updated_at": now_str,
            }
            if subj_clean:
                breakdown_obj["subject"] = subj_clean
            meta["breakdown"] = _validate_alert_breakdown(breakdown_obj)
            if meta["severity"] != "resolved":
                meta["wake_status"] = "breakdown_posted"

            # HS146: first breakdown per active alert cycle resurfaces a 'delivered' (unsnoozed) Alert to 'open'
            # and emits 1 deduped push; subsequent breakdowns in the same cycle update silently in-place.
            cycle = max(1, int(meta.get("cycle") or 1))
            notified_cycle = max(0, int(meta.get("breakdown_notified_cycle") or 0))
            meta["cycle"] = cycle
            is_active = meta["severity"] != "resolved"
            is_snoozed = bool(row["snoozed_until"])
            resurfaced = False
            notify_push = False
            new_status = row["status"]
            if is_active and notified_cycle < cycle:
                meta["breakdown_notified_cycle"] = cycle
                if not is_snoozed:
                    notify_push = True
                    if row["status"] == "delivered":
                        new_status = "open"
                        resurfaced = True
            else:
                meta["breakdown_notified_cycle"] = notified_cycle

            history = list(meta.get("history") or []) if isinstance(meta.get("history"), list) else []
            history.append({
                "at": now_str,
                "event": "breakdown",
                "label": f"{sender_label} posted breakdown",
                "severity": meta["severity"],
            })
            meta["history"] = history[-ALERT_MAX_HISTORY:]
            meta = validate_alert_meta(meta, expected_key=row["alert_key"])

            try:
                existing_links = json.loads(row["links_json"] or "[]")
                if not isinstance(existing_links, list):
                    existing_links = []
            except ValueError:
                existing_links = []
            merged_links = _merge_validated_links(existing_links, clean_links)

            new_subject = subj_clean or row["subject"]
            # Preserve items.target_agent, owner, alert_key, severity, decision_id, reply_text, snoozed_until untouched.
            if resurfaced:
                self.conn.execute(
                    """
                    UPDATE items
                    SET status = 'open', subject = ?, body = ?, links_json = ?, alert_meta_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_subject, body.strip(), json.dumps(merged_links), json.dumps(meta),
                        now_str, row["id"],
                    ),
                )
            else:
                self.conn.execute(
                    """
                    UPDATE items
                    SET subject = ?, body = ?, links_json = ?, alert_meta_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_subject, body.strip(), json.dumps(merged_links), json.dumps(meta),
                        now_str, row["id"],
                    ),
                )
            self.conn.execute("COMMIT")
            return {
                "id": row["id"],
                "code": row["code"],
                "owner": owner,
                "target_agent": row["target_agent"],
                "urgency": row["urgency"],
                "status": new_status,
                "updated": True,
                "reopened": False,
                "resurfaced": resurfaced,
                "notify_push": notify_push,
                "cycle": cycle,
                "breakdown_notified_cycle": meta["breakdown_notified_cycle"],
                "alert_key": row["alert_key"],
            }
        except BaseException:
            try:
                self.conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    def open_items(
        self,
        owner: Optional[str] = None,
        include_snoozed: bool = False,
        include_parked: bool = False,
    ) -> List[Dict[str, Any]]:
        self.expire_stale_items()
        now_str = iso_utc(self.now_fn())
        snooze_clause = "" if include_snoozed else " AND (snoozed_until IS NULL OR snoozed_until <= ?)"
        park_clause = (
            ""
            if include_parked
            else f" AND NOT EXISTS (SELECT 1 FROM meta m WHERE m.key = {code_meta_key_sql('parked_action:')})"
        )
        # A read-only connection cannot run expire_stale_items, so hide exactly the rows it would expire.
        expiry_clause = f" AND NOT ({_DUE_EXPIRY_SQL})" if self.read_only else ""
        params: List[Any] = []
        if owner:
            sql = f"SELECT * FROM items WHERE status = 'open' AND owner = ?{snooze_clause}{park_clause}{expiry_clause} ORDER BY id ASC"
            params.append(owner)
        else:
            sql = f"SELECT * FROM items WHERE status = 'open'{snooze_clause}{park_clause}{expiry_clause} ORDER BY id ASC"
        if not include_snoozed:
            params.append(now_str)
        if self.read_only:
            params.extend([now_str, now_str])
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def parked_action_items(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        """Later: open actions parked by parked_action:<CODE>. The Deck (open_items), Later and Detail read that key
        through one rule (code_meta_key_sql / deck_views.shared_codes), so a card is in exactly one of Deck and
        Later and its Detail agrees. A code two rows share parks neither."""
        self.expire_stale_items()
        rows = self.conn.execute(
            f"""
            SELECT items.*, m.value AS parked_at
            FROM items
            JOIN meta m ON m.key = {code_meta_key_sql('parked_action:')}
            WHERE items.status = 'open' AND items.kind = 'action'{' AND items.owner = ?' if owner else ''}
            ORDER BY m.value DESC, items.id DESC
            """,
            (owner,) if owner else (),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["parked"] = True
            out.append(d)
        return out

    def park_action_item(self, code_or_id: str, parked: bool) -> Dict[str, Any]:
        """Toggle an open action item's parked state in the My Actions shelf atomically."""
        if not isinstance(parked, bool):
            raise ValueError("parked must be a boolean")
        now_str = iso_utc(self.now_fn())
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._find_open_item(code_or_id)
            if row is None:
                self.conn.execute("ROLLBACK")
                raise KeyError("open item not found")
            if str(row["kind"] or "").strip().lower() != "action":
                self.conn.execute("ROLLBACK")
                raise ValueError("only open action items can be parked")
            canonical = str(row["code"]).strip().upper()
            meta_key = f"parked_action:{canonical}"
            if parked:
                self.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (meta_key, now_str),
                )
                self.conn.execute(
                    "UPDATE items SET snoozed_until = NULL, snooze_token = NULL WHERE id = ?",
                    (row["id"],),
                )
            else:
                self.conn.execute("DELETE FROM meta WHERE key = ?", (meta_key,))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {
            "code": row["code"],
            "owner": row["owner"],
            "parked": parked,
            "parked_at": now_str if parked else None,
        }

    def snoozed_items(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        self.expire_stale_items()
        now_str = iso_utc(self.now_fn())
        if owner:
            rows = self.conn.execute(
                "SELECT * FROM items WHERE status = 'open' AND owner = ? AND snoozed_until IS NOT NULL AND snoozed_until > ? ORDER BY snoozed_until ASC",
                (owner, now_str),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM items WHERE status = 'open' AND snoozed_until IS NOT NULL AND snoozed_until > ? ORDER BY snoozed_until ASC",
                (now_str,),
            ).fetchall()
        return [dict(r) for r in rows]

    def _prune_idempotency_in_tx(self, now: dt.datetime) -> None:
        cutoff = iso_utc(now - dt.timedelta(days=IDEMPOTENCY_RETENTION_DAYS))
        self.conn.execute("DELETE FROM client_idempotency WHERE created_at < ?", (cutoff,))

    def _lookup_idempotency_in_tx(
        self,
        endpoint: str,
        idempotency_key: Optional[str],
        request_hash: Optional[str],
        *,
        now: dt.datetime,
    ) -> Optional[Tuple[int, Dict[str, Any]]]:
        if not idempotency_key:
            return None
        if not request_hash:
            raise ValueError("idempotency request_hash is required")
        self._prune_idempotency_in_tx(now)
        row = self.conn.execute(
            "SELECT request_hash, status_code, response_json FROM client_idempotency "
            "WHERE endpoint = ? AND idempotency_key = ?",
            (endpoint, idempotency_key),
        ).fetchone()
        if row is None:
            return None
        if not secrets.compare_digest(str(row["request_hash"]), str(request_hash)):
            raise IdempotencyConflictError("idempotency_key_reuse_mismatch")
        try:
            parsed = json.loads(str(row["response_json"] or "{}"))
            if not isinstance(parsed, dict):
                parsed = {}
        except ValueError:
            parsed = {}
        return int(row["status_code"]), parsed

    def _record_idempotency_in_tx(
        self,
        endpoint: str,
        idempotency_key: Optional[str],
        request_hash: Optional[str],
        status_code: int,
        response_obj: Dict[str, Any],
        now_str: str,
    ) -> None:
        if not idempotency_key or not request_hash:
            return
        if not (200 <= int(status_code) < 300):
            return
        self.conn.execute(
            """
            INSERT INTO client_idempotency(endpoint, idempotency_key, request_hash, status_code, response_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(endpoint, idempotency_key) DO UPDATE SET
                status_code = excluded.status_code,
                response_json = excluded.response_json
            WHERE client_idempotency.request_hash = excluded.request_hash
            """,
            (endpoint, idempotency_key, request_hash, int(status_code), json.dumps(response_obj), now_str),
        )

    def lookup_idempotency(
        self,
        endpoint: str,
        idempotency_key: Optional[str],
        request_hash: Optional[str],
    ) -> Optional[Tuple[int, Dict[str, Any]]]:
        key = validate_idempotency_key(idempotency_key)
        if not key:
            return None
        now = self.now_fn()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            hit = self._lookup_idempotency_in_tx(endpoint, key, request_hash, now=now)
            self.conn.execute("COMMIT")
            return hit
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def record_idempotency(
        self,
        endpoint: str,
        idempotency_key: Optional[str],
        request_hash: Optional[str],
        status_code: int,
        response_obj: Dict[str, Any],
    ) -> None:
        key = validate_idempotency_key(idempotency_key)
        if not key or not request_hash or not (200 <= int(status_code) < 300):
            return
        now = self.now_fn()
        now_str = iso_utc(now)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._prune_idempotency_in_tx(now)
            self._record_idempotency_in_tx(endpoint, key, request_hash, status_code, response_obj, now_str)
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def snooze_item(
        self,
        code_or_id: str,
        until_iso: str,
        *,
        idempotency_key: Optional[str] = None,
        idempotency_hash: Optional[str] = None,
    ) -> Dict[str, Any]:
        idemp_key = validate_idempotency_key(idempotency_key)
        now = self.now_fn()
        now_str = iso_utc(now)
        snooze_token = secrets.token_hex(16)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            cached = self._lookup_idempotency_in_tx("/api/snooze", idemp_key, idempotency_hash, now=now)
            if cached is not None:
                self.conn.execute("COMMIT")
                return cached[1]
            row = self._find_open_item(code_or_id)
            if row is None:
                self.conn.execute("ROLLBACK")
                raise KeyError(f"open item not found: {code_or_id!r}")
            # Extend expires_at past snooze time so snoozed items never silently expire while asleep
            new_exp = row["expires_at"]
            if new_exp and new_exp <= until_iso:
                try:
                    wake_dt = dt.datetime.fromisoformat(until_iso.replace("Z", "+00:00"))
                    new_exp = iso_utc(wake_dt + dt.timedelta(hours=DEFAULT_EXPIRY_HOURS))
                except ValueError:
                    pass
            self.conn.execute(
                "UPDATE items SET snoozed_until = ?, snooze_token = ?, expires_at = ? WHERE id = ?",
                (until_iso, snooze_token, new_exp, row["id"]),
            )
            self.conn.execute(
                "DELETE FROM meta WHERE key = ?",
                (f"parked_action:{str(row['code']).upper()}",),
            )
            out = {
                "code": row["code"],
                "owner": row["owner"],
                "snoozed_until": until_iso,
                "snooze_token": snooze_token,
            }
            self._record_idempotency_in_tx("/api/snooze", idemp_key, idempotency_hash, 200, out, now_str)
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return out

    def unsnooze_item(
        self,
        code_or_id: str,
        *,
        expected_snoozed_until: Optional[str] = None,
        expected_snooze_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Clear snoozed_until atomically; compare-and-clear on expected_snooze_token / expected_snoozed_until (409 on mismatch)."""
        exp_val = str(expected_snoozed_until).strip() if expected_snoozed_until is not None else None
        if expected_snoozed_until is not None and not exp_val:
            raise ValueError("expected_snoozed_until must be a non-empty timestamp")
        exp_tok = str(expected_snooze_token).strip() if expected_snooze_token is not None else None
        if expected_snooze_token is not None and not exp_tok:
            raise ValueError("expected_snooze_token must be a non-empty token")
        has_cas = (exp_val is not None) or (exp_tok is not None)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._find_open_item(code_or_id)
            if row is None:
                self.conn.execute("ROLLBACK")
                if has_cas:
                    raise UndoConflictError(f"{code_or_id} is no longer open/snoozed")
                raise KeyError(f"open item not found: {code_or_id!r}")
            if exp_tok is not None:
                cur_tok = str(row["snooze_token"] or "").strip()
                if not row["snoozed_until"] or not cur_tok or not secrets.compare_digest(cur_tok, exp_tok):
                    self.conn.execute("ROLLBACK")
                    raise UndoConflictError(f"{row['code']} snooze changed — refusing stale undo")
            if exp_val is not None:
                cur_until = str(row["snoozed_until"] or "").strip()
                if not cur_until or cur_until != exp_val:
                    self.conn.execute("ROLLBACK")
                    raise UndoConflictError(f"{row['code']} snooze changed — refusing stale undo")
            self.conn.execute(
                "UPDATE items SET snoozed_until = NULL, snooze_token = NULL WHERE id = ?",
                (row["id"],),
            )
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {"code": row["code"], "owner": row["owner"], "snoozed_until": None}

    def wake_due_snoozes(self) -> List[Dict[str, Any]]:
        now_str = iso_utc(self.now_fn())
        rows = self.conn.execute(
            "SELECT * FROM items WHERE status = 'open' AND snoozed_until IS NOT NULL AND snoozed_until <= ?",
            (now_str,),
        ).fetchall()
        if not rows:
            return []
        with self.conn:
            for r in rows:
                self.conn.execute(
                    "UPDATE items SET snoozed_until = NULL, snooze_token = NULL WHERE id = ?",
                    (r["id"],),
                )
        return [dict(r) for r in rows]

    def expire_stale_items(self) -> int:
        if self.read_only:  # read paths filter due rows in SQL instead (see open_items)
            return 0
        now_str = iso_utc(self.now_fn())
        with self.conn:
            cur = self.conn.execute(
                f"UPDATE items SET status = 'expired', resolved_at = ? WHERE status = 'open' AND {_DUE_EXPIRY_SQL}",
                (now_str, now_str, now_str),
            )
            return cur.rowcount

    def has_due_expiries(self) -> bool:
        now_str = iso_utc(self.now_fn())
        row = self.conn.execute(
            f"SELECT 1 FROM items WHERE status = 'open' AND {_DUE_EXPIRY_SQL} LIMIT 1", (now_str, now_str)
        ).fetchone()
        return row is not None

    # ---- Decision Deck / CLI direct action (Bite 3 hook)

    def decide_item(
        self,
        code_or_id: str,
        decision: str,
        note: str = "",
        delay_seconds: int = 0,
        attached_files: Optional[List[Dict[str, Any]]] = None,
        enqueue_business_attachments: bool = False,
        links: Optional[List[str]] = None,
        expected_revision: Optional[int] = None,
        require_revision_for_living: bool = False,
        stage_attachments_fn: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        cleanup_attachments_fn: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
        local_files_block_chars: int = 0,
        idempotency_key: Optional[str] = None,
        idempotency_hash: Optional[str] = None,
        intent: Optional[str] = None,
        target_provider: Optional[str] = None,
        hook_skill: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Atomically resolve an open item and enqueue text + attachment deliveries in one transaction.

        When expected_revision is provided (or require_revision_for_living is set for a living/revised card),
        revision matching is enforced inside BEGIN IMMEDIATE BEFORE staging attachments or writing the decision.

        ``intent`` (DECISION_INTENTS) is stored with the reply. A review intent (2nd opinion / stress-test) is a
        steer whose ``target_provider`` ("auto" by default) resolves here from the card's ancestor chain; its
        rubric, or the validated workspace ``hook_skill``, goes into the delivery prompt only, so reply_text
        stays a clean "Stress-test (Codex)" for the Thread.
        """
        idemp_key = validate_idempotency_key(idempotency_key)
        clean_intent = validate_decision_intent(intent)
        clean_target = validate_target_provider(target_provider)
        is_review = clean_intent in REVIEW_INTENTS
        if clean_target and not is_review:
            raise ValueError("target_provider is only supported on review intents")
        if is_review and decision != "steer":
            raise ValueError("review intents are steer replies")
        if is_review and not clean_target:
            clean_target = "auto"
        if expected_revision is not None:
            if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
                raise ValueError("expected_revision must be a positive integer")
        link_urls = validate_attached_links(links)
        if link_urls and decision != "steer":
            raise ValueError("links are only supported on steer replies")
        if decision not in ("approve", "yes", "no", "hold", "steer", "note", "option", "ack", "done"):
            raise ValueError(f"invalid decision: {decision!r}")
        if credential_like_with_urls(note):
            raise ValueError("note contains credential-like material")
        if decision == "option" and not note.strip():
            raise ValueError("option decision requires selected option text")
        if (attached_files or stage_attachments_fn is not None) and decision != "steer":
            raise ValueError("attachments are only supported on steer replies")
        now = self.now_fn()
        now_str = iso_utc(now)
        decision_id = secrets.token_hex(8)
        next_at = iso_utc(now + dt.timedelta(seconds=int(delay_seconds))) if delay_seconds > 0 else None
        tracked_attachments: List[Dict[str, Any]] = []
        staged_here: List[Dict[str, Any]] = []
        effective_attachments: List[Dict[str, Any]] = list(attached_files or [])

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            cached = self._lookup_idempotency_in_tx("/api/decide", idemp_key, idempotency_hash, now=now)
            if cached is not None:
                self.conn.execute("COMMIT")
                replayed = dict(cached[1])
                replayed["_idempotent_replay"] = True
                return replayed
            # One resolver read: the folded card named in a conflict is the row the tap resolved to, never a second
            # lookup by code.
            folded_row = self._card_row(code_or_id)
            row = folded_row if folded_row is not None and folded_row["status"] == "open" else None
            if row is None:
                if folded_row is not None and folded_row["folded_into"] is None:
                    folded_row = None
                self.conn.execute("ROLLBACK")
                if folded_row is not None:
                    raise RevisionConflictError(
                        str(folded_row["code"]),
                        expected_revision,
                        int(folded_row["revision_count"] or 1),
                        folded_into=str(folded_row["folded_into"]),
                    )
                raise KeyError(f"open item not found: {code_or_id!r}")
            if live_owner(row["owner"]) is None:
                self.conn.execute("ROLLBACK")
                raise ValueError(RETIRED_OWNER_ERROR.format(code=row["code"], owner=row["owner"]))
            if decision == "done" and str(row["kind"] or "") != "action":
                # "Done" closes Action cards only; never let it silently close a Decision, FYI, or Alert.
                self.conn.execute("ROLLBACK")
                raise ValueError(
                    f"decision 'done' is only allowed on action cards ({row['code']} is kind={row['kind']!r})"
                )
            current_rev = int(row["revision_count"] or 1)
            if expected_revision is not None and current_rev != expected_revision:
                self.conn.execute("ROLLBACK")
                raise RevisionConflictError(str(row["code"]), expected_revision, current_rev)
            if expected_revision is None and require_revision_for_living and (
                current_rev > 1 or row["topic_key"] is not None
            ):
                self.conn.execute("ROLLBACK")
                raise RevisionConflictError(str(row["code"]), None, current_rev)
            from release_flow import welcome_choice
            welcome_pick = welcome_choice(row, decision, note)
            clarify_out = self._decide_clarify_in_tx(row, decision, note, decision_id, now_str, next_at, current_rev)
            if clarify_out is not None:
                if link_urls or attached_files or stage_attachments_fn is not None:
                    raise ValueError("a routing card takes a workspace pick or a short note, no attachments")
                self._record_idempotency_in_tx("/api/decide", idemp_key, idempotency_hash, 200, clarify_out, now_str)
                self.conn.execute("COMMIT")
                return {**clarify_out, "created_at": str(row["created_at"] or "")}
            if (decision == "ack" and not note.strip()) or welcome_pick == "B":
                ack_reply = note.strip() if welcome_pick == "B" else "Acknowledged"
                cur = self.conn.execute(
                    "UPDATE items SET status = 'delivered', snoozed_until = NULL, snooze_token = NULL, "
                    "reply_text = ?, resolved_at = ?, decision_id = ? "
                    "WHERE id = ? AND status = 'open' AND COALESCE(revision_count, 1) = ?",
                    (ack_reply, now_str, decision_id, row["id"], current_rev),
                )
                if cur.rowcount != 1:
                    self.conn.execute("ROLLBACK")
                    raise KeyError(f"open item already decided: {code_or_id!r}")
                self.conn.execute(
                    "DELETE FROM meta WHERE key = ?",
                    (f"parked_action:{str(row['code']).upper()}",),
                )
                ack_out = {
                    "code": row["code"],
                    "owner": row["owner"],
                    "status": "delivered",
                    "reply": ack_reply,
                    "decision_id": decision_id,
                    "revision_count": current_rev,
                }
                self._record_idempotency_in_tx("/api/decide", idemp_key, idempotency_hash, 200, ack_out, now_str)
                self.conn.execute("COMMIT")
                return {**ack_out, "created_at": str(row["created_at"] or "")}
            if stage_attachments_fn is not None:
                if row["owner"] == LOCAL_OWNER and local_files_block_chars > 0:
                    check_prompt_suffix_budget(link_urls, local_files_block_chars)
                staged_here = stage_attachments_fn()
                effective_attachments = staged_here
            if is_review and clean_target == "auto":
                clean_target = default_review_provider(self._review_chain_in_tx(row), clean_intent)
            if is_review:
                label = review_reply_label(clean_intent, clean_target)
                reply_text = f"steer: {label}" + (f" — {note.strip()}" if note.strip() else "")
            elif decision == "option":
                reply_text = note.strip()
            elif decision == "done":
                reply_text = "Done" if not note.strip() else f"Done: {note.strip()}"
            else:
                label = "steer" if decision in ("note", "ack") else decision
                reply_text = label if not note.strip() else f"{label}: {note.strip()}"
            thread_root = self._resolve_thread_root_in_tx(str(row["owner"]), row["parent_code"])
            base_prompt = self._format_reply_prompt(
                row["code"],
                reply_text,
                now_str,
                subject=str(row["subject"] or ""),
                owner=str(row["owner"]),
                parent_code=row["parent_code"],
                thread_root=thread_root,
                review_line=review_prompt_line(str(row["code"]), clean_intent, clean_target, hook_skill) if is_review else "",
            )
            if welcome_pick == "A":
                from release_flow import WELCOME_PROMPT
                base_prompt = WELCOME_PROMPT
            local_block = ""
            if effective_attachments and row["owner"] == LOCAL_OWNER:
                paths_line = "\n".join(f"  - {f['path']}" for f in effective_attachments)
                local_block = f"\nLocal attached files:\n{paths_line}"
            prompts = split_gate_prompts(base_prompt, link_urls, local_block, code=str(row["code"]))
            cur = self.conn.execute(
                "UPDATE items SET status = 'answered', snoozed_until = NULL, snooze_token = NULL, reply_text = ?, "
                "reply_links_json = ?, resolved_at = ?, decision_id = ?, decision_intent = ?, target_provider = ? "
                "WHERE id = ? AND status = 'open' AND COALESCE(revision_count, 1) = ?",
                (reply_text, json.dumps(attached_link_entries(link_urls)), now_str, decision_id,
                 clean_intent, clean_target, row["id"], current_rev),
            )
            if cur.rowcount != 1:
                if staged_here and cleanup_attachments_fn is not None:
                    cleanup_attachments_fn(staged_here)
                self.conn.execute("ROLLBACK")
                raise KeyError(f"open item already decided: {code_or_id!r}")
            self.conn.execute(
                "DELETE FROM meta WHERE key = ?",
                (f"parked_action:{str(row['code']).upper()}",),
            )
            prev_deliv_id: Optional[int] = None
            for prompt_part in prompts:
                cur_d = self.conn.execute(
                    """
                    INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, next_attempt_at, created_at, decision_id, after_delivery_id)
                    VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)
                    """,
                    (row["id"], row["owner"], row["target_agent"], prompt_part, next_at, now_str, decision_id, prev_deliv_id),
                )
                prev_deliv_id = int(cur_d.lastrowid)
            if effective_attachments and row["owner"] != LOCAL_OWNER and enqueue_business_attachments:
                tracked_attachments = self._enqueue_attachment_deliveries_in_tx(
                    int(row["id"]),
                    str(row["owner"]),
                    str(row["target_agent"]),
                    effective_attachments,
                    now_str=now_str,
                    decision_id=decision_id,
                    next_attempt_at=next_at,
                )
            public_out: Dict[str, Any] = {
                "code": row["code"],
                "owner": row["owner"],
                "status": "answered",
                "reply": reply_text,
                "decision_id": decision_id,
                "revision_count": current_rev,
            }
            if clean_intent:
                public_out["intent"] = clean_intent
            if clean_target:
                public_out["target_provider"] = clean_target
            if staged_here:
                public_out["attachments"] = [f["name"] for f in staged_here]
            if link_urls:
                public_out["links"] = link_urls
            self._record_idempotency_in_tx("/api/decide", idemp_key, idempotency_hash, 200, public_out, now_str)
            self.conn.execute("COMMIT")
        except Exception:
            if staged_here and cleanup_attachments_fn is not None:
                cleanup_attachments_fn(staged_here)
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        out: Dict[str, Any] = {
            "code": row["code"],
            "owner": row["owner"],
            "status": "answered",
            "reply": reply_text,
            "decision_id": decision_id,
            "created_at": str(row["created_at"] or ""),
            "revision_count": current_rev,
        }
        if clean_intent:
            out["intent"] = clean_intent
        if clean_target:
            out["target_provider"] = clean_target
        if staged_here:
            out["staged_attachments"] = staged_here
        if link_urls:
            out["links"] = link_urls
        if tracked_attachments:
            out["tracked_attachments"] = tracked_attachments
        return out

    def has_delivered_receipt(self, code_or_id: str, decision_id: str) -> Optional[Dict[str, Any]]:
        """Return durable delivery receipt metadata ONLY when DECISION_ID is actually delivered (never deferred/uncertain)."""
        dec = str(decision_id or "").strip()
        if not dec:
            return None
        try:
            item = self._card_row(code_or_id)
        except AmbiguousCardCode:
            return None  # no receipt is ever read off a card picked by guess
        if item is None or item["decision_id"] != dec or item["status"] != "delivered":
            return None
        # Every leg bound to this exact decision must have delivered; unbound rows (status nudges) are ignored.
        pending_leg = self.conn.execute(
            "SELECT 1 FROM deliveries WHERE item_id = ? AND decision_id = ? AND status != 'delivered' LIMIT 1",
            (item["id"], dec),
        ).fetchone()
        if pending_leg is not None:
            return None
        deliv = self.conn.execute(
            "SELECT id, delivered_at FROM deliveries WHERE item_id = ? AND decision_id = ? AND status = 'delivered' AND delivered_at IS NOT NULL ORDER BY id DESC LIMIT 1",
            (item["id"], dec),
        ).fetchone()
        if deliv is not None:
            return {
                "item_id": item["id"],
                "code": item["code"],
                "decision_id": dec,
                "delivery_id": deliv["id"],
                "delivered_at": deliv["delivered_at"],
                "created_at": item["created_at"],
                "reply_text": item["reply_text"] or "",
            }
        # Quick-ack notice has no agent delivery row by design
        any_deliv = self.conn.execute(
            "SELECT id FROM deliveries WHERE item_id = ? AND decision_id = ? LIMIT 1",
            (item["id"], dec),
        ).fetchone()
        if any_deliv is None and item["reply_text"] == "Acknowledged":
            return {
                "item_id": item["id"],
                "code": item["code"],
                "decision_id": dec,
                "delivery_id": None,
                "delivered_at": item["resolved_at"],
                "created_at": item["created_at"],
                "reply_text": item["reply_text"] or "",
            }
        return None

    def undo_decision(self, code_or_id: str, decision_id: Optional[str] = None) -> Dict[str, Any]:
        """Atomically re-open a recently decided item ONLY with the exact decision_id and before delivery claim/send."""
        key = str(code_or_id).strip()
        req_dec = str(decision_id or "").strip()
        if not req_dec:
            raise ValueError("exact decision_id is required for undo")
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._writable_row(key)
            if row is None:
                self.conn.execute("ROLLBACK")
                raise KeyError(f"item not found: {code_or_id!r}")
            if row["status"] == "open":
                self.conn.execute("COMMIT")
                return {"code": row["code"], "status": "open", "undone": True}
            if row["decision_id"] != req_dec:
                self.conn.execute("ROLLBACK")
                raise ValueError(f"{row['code']} decision_id mismatch (expected exact active decision_id)")
            in_flight = self.conn.execute(
                "SELECT status FROM deliveries WHERE item_id = ? AND decision_id = ? AND status IN ('sending', 'delivered', 'uncertain') LIMIT 1",
                (row["id"], req_dec),
            ).fetchone()
            if in_flight is not None:
                self.conn.execute("ROLLBACK")
                raise UndoConflictError(f"{row['code']} is already {in_flight['status']} for {row['target_agent']}")
            in_flight_att = self.conn.execute(
                """
                SELECT status FROM attachment_deliveries
                WHERE item_id = ? AND (decision_id = ? OR decision_id IS NULL)
                  AND status IN ('sending', 'stored', 'notified', 'uncertain')
                LIMIT 1
                """,
                (row["id"], req_dec),
            ).fetchone()
            if in_flight_att is not None:
                self.conn.execute("ROLLBACK")
                raise UndoConflictError(f"{row['code']} attachment is already {in_flight_att['status']} for {row['target_agent']}")
            self._undo_clarify_in_tx(row, req_dec)
            self.conn.execute(
                "DELETE FROM deliveries WHERE item_id = ? AND decision_id = ? AND status = 'queued'",
                (row["id"], req_dec),
            )
            self.conn.execute(
                """
                DELETE FROM attachment_deliveries
                WHERE item_id = ? AND (decision_id = ? OR decision_id IS NULL) AND status = 'queued'
                """,
                (row["id"], req_dec),
            )
            self.conn.execute(
                # Clearing the intent keeps an undone 2nd opinion / stress-test from advancing the review stage.
                "UPDATE items SET status = 'open', reply_text = NULL, reply_links_json = '[]', resolved_at = NULL, "
                "snoozed_until = NULL, snooze_token = NULL, decision_id = NULL, decision_intent = '', "
                "target_provider = '' WHERE id = ? AND decision_id = ?",
                (row["id"], req_dec),
            )
            # Undoing a Fix & resend flag also drops its idempotency marker, so a later flag sends afresh.
            flag = self.conn.execute(
                "SELECT value FROM meta WHERE key = ?", (f"fix_resend:{str(row['code']).upper()}",)
            ).fetchone()
            if flag is not None:
                try:
                    flag_dec = json.loads(flag["value"]).get("decision_id")
                except (ValueError, AttributeError):
                    flag_dec = None
                if flag_dec == req_dec:
                    self.conn.execute("DELETE FROM meta WHERE key = ?", (f"fix_resend:{str(row['code']).upper()}",))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {"code": row["code"], "status": "open", "undone": True}

    def undo_dump(self, item_id_or_code: Any, *, undo_token: Optional[str] = None) -> Dict[str, Any]:
        """Atomically cancel one dump item (by id or code) strictly with matching immutable undo_token."""
        return self.undo_dumps([item_id_or_code], undo_token=undo_token)

    def undo_dumps(self, items_or_codes: List[Any], *, undo_token: Optional[str] = None) -> Dict[str, Any]:
        """Atomically cancel one or more dump items and ALL their queued text+attachment legs inside BEGIN IMMEDIATE.

        Requires matching server-generated undo_token and fails closed with UndoConflictError (HTTP 409 Conflict)
        if undo_token is missing/mismatched, a target dump was already cancelled, or ANY delivery leg (text or
        attachment) for any target dump has already entered sending/delivered/stored/notified/uncertain.
        """
        raw_keys = [str(k).strip() for k in (items_or_codes or []) if str(k).strip()]
        if not raw_keys:
            raise ValueError("dump code or id is required for undo")
        if len(raw_keys) > MAX_BRAIN_DUMP_SPLITS:
            raise ValueError(f"too many dump codes for undo (max {MAX_BRAIN_DUMP_SPLITS})")
        req_token = str(undo_token or "").strip()
        if not req_token:
            raise UndoConflictError("undo_token is required for dump undo")

        staged_paths: List[str] = []
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            rows: List[sqlite3.Row] = []
            seen_ids: set[int] = set()
            for key in raw_keys:
                # Every member is checked before anything is deleted: a dump of a retired workspace is read-only
                # even with its token, and one such member refuses the whole batch (nothing of it is cancelled).
                row = self._writable_row(key)
                if row is None:
                    self.conn.execute("ROLLBACK")
                    raise UndoConflictError(f"dump item already cancelled or missing: {key!r}")
                if str(row["kind"] or "") != "dump":
                    self.conn.execute("ROLLBACK")
                    raise ValueError(f"{row['code']} is not a thought dump")
                row_token = str(row["undo_token"] or "").strip()
                if not row_token or not secrets.compare_digest(row_token, req_token):
                    self.conn.execute("ROLLBACK")
                    raise UndoConflictError(f"{row['code']} undo_token mismatch — refusing stale undo")
                rid = int(row["id"])
                if rid not in seen_ids:
                    seen_ids.add(rid)
                    rows.append(row)

            item_ids = [int(r["id"]) for r in rows]
            codes = [str(r["code"]) for r in rows]
            ph = ",".join("?" for _ in item_ids)

            in_flight = self.conn.execute(
                f"SELECT item_id, target_agent, status FROM deliveries "
                f"WHERE item_id IN ({ph}) AND status IN ('sending', 'delivered', 'uncertain') LIMIT 1",
                item_ids,
            ).fetchone()
            if in_flight is not None:
                self.conn.execute("ROLLBACK")
                raise UndoConflictError(
                    f"dump delivery is already {in_flight['status']} for {in_flight['target_agent']}"
                )

            in_flight_att = self.conn.execute(
                f"SELECT item_id, target_agent, status FROM attachment_deliveries "
                f"WHERE item_id IN ({ph}) AND status IN ('sending', 'stored', 'notified', 'uncertain') LIMIT 1",
                item_ids,
            ).fetchone()
            if in_flight_att is not None:
                self.conn.execute("ROLLBACK")
                raise UndoConflictError(
                    f"dump attachment is already {in_flight_att['status']} for {in_flight_att['target_agent']}"
                )

            # Collect staged upload paths strictly for post-commit cleanup
            for r in rows:
                if r["media_path"]:
                    staged_paths.append(str(r["media_path"]))
                if r["media_paths_json"]:
                    try:
                        parsed_m = json.loads(r["media_paths_json"])
                        if isinstance(parsed_m, list):
                            staged_paths.extend(str(p) for p in parsed_m if p)
                    except ValueError:
                        pass
            for ar in self.conn.execute(
                f"SELECT file_path FROM attachment_deliveries WHERE item_id IN ({ph})",
                item_ids,
            ).fetchall():
                if ar["file_path"]:
                    staged_paths.append(str(ar["file_path"]))

            cur_del = self.conn.execute(
                f"DELETE FROM deliveries WHERE item_id IN ({ph}) AND status = 'queued'",
                item_ids,
            )
            cur_att = self.conn.execute(
                f"DELETE FROM attachment_deliveries WHERE item_id IN ({ph}) AND status = 'queued'",
                item_ids,
            )
            self.conn.execute(
                f"DELETE FROM items WHERE id IN ({ph}) AND kind = 'dump'",
                item_ids,
            )

            trigger_rowids = sorted({int(r["trigger_rowid"]) for r in rows if r["trigger_rowid"] is not None})
            for trowid in trigger_rowids:
                still_ref = self.conn.execute(
                    "SELECT 1 FROM items WHERE trigger_rowid = ? LIMIT 1",
                    (trowid,),
                ).fetchone()
                if still_ref is None:
                    self.conn.execute(
                        "UPDATE inbound SET status = 'held', route_method = 'undone', "
                        "text = '[cancelled by undo]', route_json = '[]', undo_token = NULL WHERE rowid = ?",
                        (trowid,),
                    )
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

        # Best-effort post-commit cleanup of staged upload files strictly inside uploads/
        if staged_paths and self.db_path:
            uploads_root = (self.db_path.parent / "uploads").resolve()
            parents: set[Path] = set()
            for raw_p in set(staged_paths):
                try:
                    p = Path(raw_p)
                    if p.is_symlink():
                        continue
                    resolved = p.resolve(strict=False)
                    if uploads_root in resolved.parents:
                        if resolved.is_file():
                            resolved.unlink(missing_ok=True)
                        parents.add(resolved.parent)
                except OSError:
                    pass
            for parent in parents:
                if parent != uploads_root and uploads_root in parent.parents:
                    try:
                        parent.rmdir()
                    except OSError:
                        pass

        return {
            "code": codes[0],
            "codes": codes,
            "undone": True,
            "cancelled_deliveries": int(cur_del.rowcount or 0),
            "cancelled_attachments": int(cur_att.rowcount or 0),
        }

    # ---- Durable attachment delivery custody

    def _enqueue_attachment_deliveries_in_tx(
        self,
        item_id: int,
        owner: str,
        target_agent: str,
        files: List[Dict[str, Any]],
        *,
        now_str: str,
        decision_id: Optional[str] = None,
        next_attempt_at: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Insert per-(owner, target_agent, sha256) attachment deliveries inside an active write transaction."""
        results: List[Dict[str, Any]] = []
        for f in files:
            sha = str(f.get("sha256") or "").strip().lower()
            if not sha:
                continue
            existing = self.conn.execute(
                "SELECT * FROM attachment_deliveries WHERE owner = ? AND target_agent = ? AND file_sha256 = ?",
                (owner, target_agent, sha),
            ).fetchone()
            if existing is not None:
                d = dict(existing)
                d["already_tracked"] = True
                results.append(d)
                continue
            cur = self.conn.execute(
                """
                INSERT INTO attachment_deliveries(
                    item_id, owner, target_agent, file_name, file_path, file_sha256, file_size,
                    status, created_at, updated_at, decision_id, next_attempt_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)
                """,
                (
                    item_id,
                    owner,
                    target_agent,
                    str(f["name"]),
                    str(f["path"]),
                    sha,
                    int(f.get("size") or 0),
                    now_str,
                    now_str,
                    decision_id,
                    next_attempt_at,
                ),
            )
            row = self.conn.execute("SELECT * FROM attachment_deliveries WHERE id = ?", (cur.lastrowid,)).fetchone()
            d = dict(row)
            d["already_tracked"] = False
            results.append(d)
        return results

    def enqueue_attachment_deliveries(
        self,
        item_id: int,
        owner: str,
        target_agent: str,
        files: List[Dict[str, Any]],
        *,
        decision_id: Optional[str] = None,
        next_attempt_at: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Insert per-(owner, target_agent, sha256) attachment deliveries idempotently; never duplicate-queue."""
        now_str = iso_utc(self.now_fn())
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            exists = self.conn.execute("SELECT 1 FROM items WHERE id = ? LIMIT 1", (int(item_id),)).fetchone()
            if exists is None:
                self.conn.execute("ROLLBACK")
                return []
            results = self._enqueue_attachment_deliveries_in_tx(
                item_id,
                owner,
                target_agent,
                files,
                now_str=now_str,
                decision_id=decision_id,
                next_attempt_at=next_attempt_at,
            )
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return results

    def claim_attachment_delivery(self, delivery_id: int) -> Optional[Dict[str, Any]]:
        """Atomically claim one due queued attachment delivery whose decision still matches."""
        now_str = iso_utc(self.now_fn())
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._hold_retired_owner_queue_in_tx("attachment_deliveries")
            cur = self.conn.execute(
                """
                UPDATE attachment_deliveries
                SET status = 'sending', updated_at = ?
                WHERE id = ?
                  AND status = 'queued'
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                  AND (
                      (
                          decision_id IS NULL
                          AND EXISTS (SELECT 1 FROM items i WHERE i.id = attachment_deliveries.item_id)
                      )
                      OR EXISTS (
                          SELECT 1 FROM items i
                          WHERE i.id = attachment_deliveries.item_id
                            AND i.status IN ('answered', 'delivered')
                            AND i.decision_id = attachment_deliveries.decision_id
                      )
                  )
                """,
                (now_str, int(delivery_id), now_str),
            )
            if cur.rowcount != 1:
                self.conn.execute("COMMIT")  # nothing claimed; the hold above (the only write so far) is kept
                return None
            row = self.conn.execute("SELECT * FROM attachment_deliveries WHERE id = ?", (int(delivery_id),)).fetchone()
            self.conn.execute("COMMIT")
            return dict(row) if row is not None else None
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def recover_abandoned_attachment_claims(
        self,
        *,
        stale_seconds: int = ATTACHMENT_CLAIM_STALE_SECONDS,
    ) -> int:
        """Transition abandoned 'sending' attachment claims into visible 'uncertain' receipts without replay."""
        now = self.now_fn()
        now_str = iso_utc(now)
        cutoff_str = iso_utc(now - dt.timedelta(seconds=max(1, int(stale_seconds))))
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self.conn.execute(
                """
                UPDATE attachment_deliveries
                SET status = 'uncertain',
                    last_error = COALESCE(
                        last_error,
                        'abandoned attachment claim recovered; verify gate receipt before resending'
                    ),
                    updated_at = ?
                WHERE status = 'sending'
                  AND updated_at <= ?
                """,
                (now_str, cutoff_str),
            )
            recovered = cur.rowcount
            self.conn.execute("COMMIT")
            return recovered
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def claim_next_due_attachment_delivery(self) -> Optional[Dict[str, Any]]:
        """Atomically claim strictly ONE due queued attachment delivery whose decision still matches."""
        now_str = iso_utc(self.now_fn())
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._hold_retired_owner_queue_in_tx("attachment_deliveries")
            row = self.conn.execute(
                """
                SELECT id FROM attachment_deliveries
                WHERE status = 'queued'
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                  AND (
                      (
                          decision_id IS NULL
                          AND EXISTS (SELECT 1 FROM items i WHERE i.id = attachment_deliveries.item_id)
                      )
                      OR continue_after_reopen = 1
                      OR EXISTS (
                          SELECT 1 FROM items i
                          WHERE i.id = attachment_deliveries.item_id
                            AND i.status IN ('answered', 'delivered')
                            AND i.decision_id = attachment_deliveries.decision_id
                      )
                  )
                ORDER BY id ASC
                LIMIT 1
                """,
                (now_str,),
            ).fetchone()
            if row is None:
                self.conn.execute("COMMIT")  # nothing due; the hold above (the only write so far) is kept
                return None
            aid = int(row["id"])
            cur = self.conn.execute(
                "UPDATE attachment_deliveries SET status = 'sending', updated_at = ? WHERE id = ? AND status = 'queued'",
                (now_str, aid),
            )
            if cur.rowcount != 1:
                self.conn.execute("COMMIT")
                return None
            full = self.conn.execute("SELECT * FROM attachment_deliveries WHERE id = ?", (aid,)).fetchone()
            self.conn.execute("COMMIT")
            return dict(full) if full is not None else None
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def drain_attachment_deliveries(
        self,
        *,
        file_sender: Optional[Callable[[str, str, List[Dict[str, Any]]], Any]] = None,
        limit: int = 10,
        claim_stale_seconds: int = ATTACHMENT_CLAIM_STALE_SECONDS,
    ) -> List[Dict[str, Any]]:
        """Recover abandoned claims to 'uncertain', then claim and dispatch due attachments one file at a time."""
        self.recover_abandoned_attachment_claims(stale_seconds=claim_stale_seconds)
        sender = file_sender if file_sender is not None else send_attachments_to_business
        results: List[Dict[str, Any]] = []
        for _ in range(max(1, int(limit))):
            claimed = self.claim_next_due_attachment_delivery()
            if claimed is None:
                break
            file_entry = {
                "path": claimed["file_path"],
                "name": claimed["file_name"],
                "size": claimed["file_size"],
                "sha256": claimed["file_sha256"],
            }
            try:
                raw_res = sender(claimed["owner"], claimed["target_agent"], [file_entry])
                outcome = parse_attachment_sender_outcome(raw_res)
            except Exception as exc:
                outcome = {
                    "status": "uncertain",
                    "stored_ok": False,
                    "notified_ok": False,
                    "duplicate": False,
                    "gate_file_id": None,
                    "error": str(exc)[:200],
                }
            self.record_attachment_result(
                int(claimed["id"]),
                status=outcome["status"],
                stored_ok=outcome["stored_ok"],
                notified_ok=outcome["notified_ok"],
                duplicate=outcome["duplicate"],
                gate_file_id=outcome["gate_file_id"],
                error=outcome["error"],
            )
            results.append({
                "id": claimed["id"],
                "name": claimed["file_name"],
                "status": outcome["status"],
                "stored_ok": outcome["stored_ok"],
                "notified_ok": outcome["notified_ok"],
                "duplicate": outcome["duplicate"],
                "gate_file_id": outcome["gate_file_id"],
            })
        return results

    def record_attachment_result(
        self,
        delivery_id: int,
        *,
        status: str,
        stored_ok: bool,
        notified_ok: bool,
        duplicate: bool = False,
        gate_file_id: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        if status not in ("stored", "notified", "uncertain", "failed"):
            raise ValueError(f"invalid attachment delivery status: {status!r}")
        now_str = iso_utc(self.now_fn())
        with self.conn:
            self.conn.execute(
                """
                UPDATE attachment_deliveries
                SET status = ?, stored_ok = ?, notified_ok = ?, duplicate = ?,
                    gate_file_id = COALESCE(?, gate_file_id), last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    int(bool(stored_ok)),
                    int(bool(notified_ok)),
                    int(bool(duplicate)),
                    gate_file_id,
                    (error[:300] if error else None),
                    now_str,
                    int(delivery_id),
                ),
            )

    def list_attachment_deliveries(self, item_id: Optional[int] = None) -> List[Dict[str, Any]]:
        if item_id is not None:
            rows = self.conn.execute(
                "SELECT * FROM attachment_deliveries WHERE item_id = ? ORDER BY id ASC",
                (int(item_id),),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM attachment_deliveries ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def nudge_waiting_item(
        self,
        code_or_id: str,
        *,
        cooldown_seconds: int = NUDGE_COOLDOWN_SECONDS,
        delay_seconds: int = 5,
        late_due: str = "",
    ) -> Dict[str, Any]:
        """Queue a status-check nudge to an item's owning role, coalescing repeat nudges.

        ``late_due`` (nudge_late_waits) is the --until time a wait went late at. Inside this transaction the row
        must still be owed (not closed, dismissed or taken over) and its ack must still carry exactly that due
        time, which has passed; otherwise nothing is queued or marked ("late_stale"), so a close or a new --until
        that lands after the scan wins. late_nudged:<CODE> = that time is written only together with a queued
        delivery that carries the late notice: a plain nudge still queued is rewritten to carry it, and one already
        being sent leaves the deadline unmarked for the next tick. Each due time gets one automatic nudge."""
        key = str(code_or_id).strip()
        if not key:
            raise ValueError("empty code")
        now = self.now_fn()
        now_str = iso_utc(now)
        cd = max(0, int(cooldown_seconds))
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._card_row(key)
            if row is None:
                self.conn.execute("ROLLBACK")
                raise KeyError(f"item not found: {code_or_id!r}")
            code = str(row["code"]).upper()
            owner = str(row["owner"])
            target = str(row["target_agent"])
            if live_owner(row["owner"]) is None:
                self.conn.execute("ROLLBACK")
                raise ValueError(RETIRED_OWNER_ERROR.format(code=code, owner=owner))
            if row["status"] not in ("answered", "delivered"):
                self.conn.execute("ROLLBACK")
                raise ValueError(f"{code} is not waiting (status={row['status']})")
            # A notice is a status, not a reply that carries the row on: nudging past it is the point.
            has_reply = self.conn.execute(
                "SELECT code FROM items WHERE UPPER(parent_code) = ? AND owner = ? AND kind != 'notice' LIMIT 1",
                (code, owner),
            ).fetchone()
            if has_reply is not None:
                self.conn.execute("ROLLBACK")
                return {
                    "code": code,
                    "owner": owner,
                    "target_agent": target,
                    "coalesced": True,
                    "reason": "already_replied",
                    "reply_code": has_reply["code"],
                }

            late_key = f"late_nudged:{code}"
            if late_due:
                seen = self.conn.execute("SELECT value FROM meta WHERE key = ?", (late_key,)).fetchone()
                if seen is not None and seen["value"] == late_due:
                    self.conn.execute("ROLLBACK")
                    return {"code": code, "owner": owner, "target_agent": target, "coalesced": True, "reason": "late_already_nudged"}
                ack_row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (f"waiting_ack:{code}",)).fetchone()
                try:
                    ack_obj = json.loads(ack_row["value"]) if ack_row is not None and ack_row["value"] else None
                except ValueError:
                    ack_obj = None
                due_now = ack_obj.get("until") if isinstance(ack_obj, dict) else None
                if due_now != late_due or late_due > now_str or not self._owed_in_tx(row):
                    self.conn.execute("ROLLBACK")
                    return {"code": code, "owner": owner, "target_agent": target, "coalesced": True, "reason": "late_stale"}
            meta_key = f"nudge_sent:{code}"
            prev_meta = self.conn.execute("SELECT value FROM meta WHERE key = ?", (meta_key,)).fetchone()
            if prev_meta and prev_meta["value"] and cd > 0:
                try:
                    prev_dt = parse_iso(str(prev_meta["value"]))
                    next_allowed = prev_dt + dt.timedelta(seconds=cd)
                    if now < next_allowed:
                        self.conn.execute("COMMIT")
                        return {
                            "code": code,
                            "owner": owner,
                            "target_agent": target,
                            "coalesced": True,
                            "reason": "cooldown",
                            "nudged_at": str(prev_meta["value"]),
                            "next_allowed_at": iso_utc(next_allowed),
                        }
                except ValueError:
                    pass

            subj = str(row["subject"] or "").strip()
            label = f"{code} ({subj[:72]})" if subj and subj != DUMP_SUBJECT_SENTINEL else code
            hhmm = now_str[11:16]
            prompt = sanitize_gate_prompt(
                f"Desk status nudge for {OWNER_NAME} ({code}, {hhmm}Z). {NON_AUTH_HEADER} "
                + (f"{label} was due {late_due[:16]}Z and is late; " if late_due else f"{OWNER_NAME} is checking on {label}; ")
                + "it is still owed in Working. "
                + format_status_nudge(code, owner_flag=self._owner_flag(owner))
            )
            late_line = f"was due {late_due[:16]}Z and is late" if late_due else ""
            pending = self.conn.execute(
                """
                SELECT id, created_at, status, prompt_text FROM deliveries
                WHERE item_id = ? AND status IN ('queued', 'sending')
                  AND prompt_text LIKE ?
                ORDER BY id LIMIT 1
                """,
                (row["id"], f"Desk status nudge for {OWNER_NAME}%"),
            ).fetchone()
            if pending is not None and late_due and late_line not in str(pending["prompt_text"] or ""):
                if pending["status"] != "queued":
                    # Already on its way without the late notice: leave the deadline unmarked for the next tick.
                    self.conn.execute("ROLLBACK")
                    return {"code": code, "owner": owner, "target_agent": target, "coalesced": True, "reason": "already_sending"}
                self.conn.execute("UPDATE deliveries SET prompt_text = ? WHERE id = ? AND status = 'queued'", (prompt, pending["id"]))
            if pending is not None:
                if late_due:
                    self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (late_key, late_due))
                self.conn.execute("COMMIT")
                return {
                    "code": code,
                    "owner": owner,
                    "target_agent": target,
                    "coalesced": True,
                    "reason": "already_queued",
                    "nudged_at": str(pending["created_at"]),
                    "next_allowed_at": iso_utc(now + dt.timedelta(seconds=cd)),
                }

            next_at = iso_utc(now + dt.timedelta(seconds=max(0, int(delay_seconds)))) if delay_seconds > 0 else None
            self.conn.execute(
                """
                INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, next_attempt_at, created_at)
                VALUES (?, ?, ?, ?, 'queued', ?, ?)
                """,
                (row["id"], owner, target, prompt, next_at, now_str),
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (meta_key, now_str),
            )
            if late_due:
                self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (late_key, late_due))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {
            "code": code,
            "owner": owner,
            "target_agent": target,
            "coalesced": False,
            "nudged_at": now_str,
            "next_allowed_at": iso_utc(now + dt.timedelta(seconds=cd)),
        }

    def nudge_late_waits(self) -> List[Dict[str, Any]]:
        """One automatic nudge per late wait: an owed row whose latest ack's --until has passed with no new
        ack, close or taking-over card. Read under the shared-code rule; a row already nudged for this due time
        (late_nudged:<CODE>) is skipped, and a fresh --until earns its own nudge when it, too, passes."""
        if self.read_only:
            return []
        now_str = iso_utc(self.now_fn())
        rows = self.conn.execute(
            f"""
            SELECT i.code, json_extract(m.value, '$.until') AS due
            FROM {WAITING_FROM_SQL} JOIN meta m ON m.key = {code_meta_key_sql('waiting_ack:', 'i.code')}
            WHERE json_valid(m.value) AND json_extract(m.value, '$.until') <= ?
              AND {WAITING_OWED_SQL} AND NOT {WAITING_CLOSED_SQL}
              AND NOT EXISTS (SELECT 1 FROM items child WHERE {WAITING_TAKEOVER_SQL})
              AND NOT EXISTS (SELECT 1 FROM meta lm WHERE lm.key = {code_meta_key_sql('late_nudged:', 'i.code')}
                              AND lm.value = json_extract(m.value, '$.until'))
            ORDER BY i.id LIMIT 50
            """,
            (now_str,),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            due = str(r["due"] or "")
            if not ALERT_ISO_RE.fullmatch(due):
                continue
            try:
                res = self.nudge_waiting_item(str(r["code"]), cooldown_seconds=0, delay_seconds=0, late_due=due)
            except (KeyError, ValueError, sqlite3.Error):
                continue  # a retired owner or a code two rows share: Working still shows it late
            out.append({**res, "due": due})
        return out

    def _fix_tools_available(self) -> bool:
        role = str(_RUNTIME_CFG.get("tools_role") or "").strip()
        if not role or role != TOOLS_ROLE:
            return False
        transport = self.transport if isinstance(self.transport, HCTransport) else HCTransport()
        term, _ = transport._lookup_local_term(role, _clean_hc_env(), timeout=2)
        return bool(term and term.get("name") == role and term.get("state") == "live")

    def flag_fix_resend(self, code: str, note: str = "") -> Dict[str, Any]:
        """Flag a card for resend: queue its team and, when live, the optional tools role atomically.

        Unknown codes raise KeyError and operator dumps or bad notes raise ValueError. A repeat flag
        returns the first flag's record with already_flagged=True and queues nothing new.
        """
        key = str(code or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,4}", key):
            raise KeyError(f"item not found: {code!r}")
        if not isinstance(note, str):
            raise ValueError("note must be text")
        note_clean = " ".join(CONTROL_CHAR_RE.sub("", note).split())
        if len(note_clean) > MAX_FIX_NOTE_CHARS:
            raise ValueError(f"note exceeds {MAX_FIX_NOTE_CHARS} chars")
        if credential_like(note_clean):
            raise ValueError("note contains credential-like material")
        now_str = iso_utc(self.now_fn())
        meta_key = f"fix_resend:{key}"
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._card_row(key)
            if row is None:
                self.conn.execute("ROLLBACK")
                raise KeyError(f"item not found: {code!r}")
            if row["kind"] == "dump":
                self.conn.execute("ROLLBACK")
                raise ValueError(f"thought dumps are {OWNER_NAME}'s own notes; only agent cards can be flagged")
            owner = str(row["owner"])
            if owner not in OWNERS:
                self.conn.execute("ROLLBACK")
                raise ValueError(f"unknown owner: {owner!r}")
            prev = self.conn.execute("SELECT value FROM meta WHERE key = ?", (meta_key,)).fetchone()
            if prev is not None:
                self.conn.execute("ROLLBACK")
                try:
                    record = json.loads(prev["value"])
                except ValueError:
                    record = {}
                return {**(record if isinstance(record, dict) else {}), "code": key, "already_flagged": True}
            # Verified routing only: the stored target inside its owner's namespace, else the owner's orchestrator.
            stored_target = str(row["target_agent"] or "").strip()
            if owner == LOCAL_OWNER:
                verified = LOCAL_ROLE_RE.fullmatch(stored_target) is not None
            else:
                verified = re.fullmatch(rf"{re.escape(owner)}-[a-z0-9][a-z0-9-]{{0,38}}", stored_target) is not None
            team_target = stored_target if verified else OWNERS[owner][1]
            subj = CONTROL_CHAR_RE.sub("", str(row["subject"] or "")).strip()
            label = f"{key} ({subj[:72]})" if subj else key
            note_line = f' {OWNER_NAME}\'s note: "{note_clean}".' if note_clean else ""
            tools_slug = TOOLS_LABEL.lower().replace(" ", "-")
            team_prompt = sanitize_gate_prompt(
                f"Desk fix & resend for {OWNER_NAME} ({key}). {NON_AUTH_HEADER} "
                f"{OWNER_NAME} flagged {label} for formatting or protocol quality.{note_line} "
                "Use skill steer-card (subject, <=320c body, structured context, options, kind='action', or kind='notice', "
                f"visuals via steer-visual), coordinate with {tools_slug} if the rule is unclear, "
                f"and resend a clean card via steer with closes_codes=['{key}']."
            )
            tools_prompt = sanitize_gate_prompt(
                f"Desk fix & resend for {OWNER_NAME} ({key}). {NON_AUTH_HEADER} "
                f"{OWNER_NAME} flagged {key} from {owner}/{team_target} for formatting or protocol quality.{note_line} "
                f"Inspect {key} in desk.db, diagnose why it slipped past the card rules, tighten inbox_sync "
                f"pre-flight or the steer-card/steer-visual skills, and coach {owner} on the clean shape."
            )
            send_tools = (owner, team_target) != FIX_RESEND_TOOLS and self._fix_tools_available()
            decision_id = secrets.token_hex(8)
            # Tools first, team last: Waiting shows an item's newest delivery, which should be its own team's.
            queued = ([FIX_RESEND_TOOLS + (tools_prompt,)] if send_tools else []) + [(owner, team_target, team_prompt)]
            for d_owner, d_target, d_prompt in queued:
                self.conn.execute(
                    """
                    INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at, decision_id)
                    VALUES (?, ?, ?, ?, 'queued', ?, ?)
                    """,
                    (row["id"], d_owner, d_target, d_prompt, now_str, decision_id),
                )
            cleared = row["status"] == "open"
            if cleared:
                self.conn.execute(
                    "UPDATE items SET status = 'answered', snoozed_until = NULL, reply_text = ?, "
                    "resolved_at = ?, decision_id = ? WHERE id = ? AND status = 'open'",
                    (FIX_RESEND_REPLY, now_str, decision_id, row["id"]),
                )
            record = {
                "code": key,
                "owner": owner,
                "target_agent": team_target,
                "tools_notified": send_tools,
                "cleared_from_deck": cleared,
                "flagged_at": now_str,
                "decision_id": decision_id,
            }
            self.conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?)", (meta_key, json.dumps(record, sort_keys=True))
            )
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {**record, "already_flagged": False}

    # ---- 1-tap workspace "Catch me up" status rollup

    def workspace_catchup_cooldowns(
        self, *, cooldown_seconds: int = WORKSPACE_CATCHUP_COOLDOWN_SECONDS
    ) -> Dict[str, str]:
        """Map each configured workspace still inside its catch-up cooldown to its cooldown_until timestamp."""
        now = self.now_fn()
        out: Dict[str, str] = {}
        rows = self.conn.execute(
            "SELECT key, value FROM meta WHERE key LIKE ?", (f"{WORKSPACE_CATCHUP_META_PREFIX}%",)
        ).fetchall()
        for row in rows:
            owner = str(row["key"])[len(WORKSPACE_CATCHUP_META_PREFIX):]
            if owner not in OWNERS:
                continue
            try:
                until = parse_iso(str(row["value"])) + dt.timedelta(seconds=max(0, int(cooldown_seconds)))
            except ValueError:
                continue
            if until > now:
                out[owner] = iso_utc(until)
        return out

    _CATCHUP_SKILL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

    def request_workspace_catchup(
        self,
        owner: str,
        *,
        waiting_codes: Optional[List[str]] = None,
        cooldown_seconds: int = WORKSPACE_CATCHUP_COOLDOWN_SECONDS,
        catchup_skill: Optional[str] = None,
        catchup_skill_provider: Optional[Callable[[str], Optional[str]]] = None,
    ) -> Dict[str, Any]:
        """Queue ONE structured catch-up prompt to a workspace's orchestrator, rate-limited per workspace.

        waiting_codes are the exact Waiting codes the operator currently sees for this workspace; open
        Alert codes are collected here. Inside the cooldown nothing is queued and ok=False is returned.
        When a validated per-workspace catch-up skill is supplied (via ``catchup_skill`` or
        ``catchup_skill_provider``), the prompt points the agent at that skill for sources and structure
        while keeping all Steer plumbing lines intact; otherwise it falls back to the built-in prompt.
        """
        own = live_owner(owner)
        if own is None:
            raise ValueError(f"unknown workspace: {owner!r}")
        raw_skill = catchup_skill
        if raw_skill is None and callable(catchup_skill_provider):
            try:
                raw_skill = catchup_skill_provider(own)
            except Exception:
                raw_skill = None
        skill_slug = (
            raw_skill.strip()
            if isinstance(raw_skill, str) and self._CATCHUP_SKILL_RE.fullmatch(raw_skill.strip())
            else None
        )
        clean_waiting: List[str] = []
        for raw in waiting_codes or []:
            c = str(raw or "").strip().upper()
            if CARD_CODE_RE.fullmatch(c) and c not in clean_waiting:
                clean_waiting.append(c)
        now = self.now_fn()
        now_str = iso_utc(now)
        cd = max(0, int(cooldown_seconds))
        meta_key = f"{WORKSPACE_CATCHUP_META_PREFIX}{own}"
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            alert_rows = self.conn.execute(
                "SELECT code FROM items WHERE owner = ? AND status = 'open' AND alert_meta_json IS NOT NULL "
                "ORDER BY id ASC LIMIT 20",
                (own,),
            ).fetchall()
            alert_codes = [str(r["code"]).upper() for r in alert_rows]
            prev = self.conn.execute("SELECT value FROM meta WHERE key = ?", (meta_key,)).fetchone()
            if prev is not None and cd > 0:
                try:
                    until = parse_iso(str(prev["value"])) + dt.timedelta(seconds=cd)
                except ValueError:
                    until = None
                if until is not None and now < until:
                    self.conn.execute("COMMIT")
                    return {
                        "ok": False,
                        "owner": own,
                        "reason": "cooldown",
                        "requested_at": str(prev["value"]),
                        "cooldown_until": iso_utc(until),
                        "waiting_codes": clean_waiting,
                        "alert_codes": alert_codes,
                    }
            target = OWNERS[own][1]
            owner_label = next(
                (str(ws.get("label") or "").strip() for ws in _STEER_CFG.get("workspaces", []) if str(ws.get("id") or "") == own),
                "",
            ) or own.title()
            hhmm = now_str[11:16]
            catchup_topic = f"catchup-{own}"
            # Exclude any prior catch-up request dump from waiting_codes; the new request supersedes it via topic_key.
            if clean_waiting:
                ph = ",".join("?" for _ in clean_waiting)
                old_catchup = {
                    str(r["code"]).upper()
                    for r in self.conn.execute(
                        f"SELECT code FROM items WHERE UPPER(code) IN ({ph}) AND owner = ? AND kind = 'dump' AND topic_key = ?",
                        (*clean_waiting, own, catchup_topic),
                    ).fetchall()
                }
                if old_catchup:
                    clean_waiting = [c for c in clean_waiting if c not in old_catchup]
            # Anchor strictly to the latest validated same-owner prior catch-up rollup card
            # (kind != 'dump' so request cards never hijack the rollup anchor; both code and full UTC
            # timestamp come from that same card, never from the request cooldown meta).
            prev_row = self.conn.execute(
                "SELECT code, created_at FROM items WHERE owner = ? AND topic_key = ? AND kind != 'dump' "
                "ORDER BY id DESC LIMIT 1",
                (own, catchup_topic),
            ).fetchone()
            prev_code = ""
            prev_ts = ""
            if prev_row is not None:
                cand_code = str(prev_row["code"] or "").upper()
                if CARD_CODE_RE.fullmatch(cand_code):
                    try:
                        prev_ts = iso_utc(parse_iso(str(prev_row["created_at"] or "")))
                        prev_code = cand_code
                    except ValueError:
                        prev_code = ""
                        prev_ts = ""
            if prev_code and prev_ts:
                since_line = f"Last catch-up: {prev_code} at {prev_ts}; report only what changed since then. "
                parent_flag = f" --parent {prev_code}"
            else:
                since_line = "No earlier catch-up (first catch-up: last 24h). "
                parent_flag = ""
            waiting_line = (
                f"Waiting items {OWNER_NAME} sees for {own}: {', '.join(clean_waiting)}. "
                if clean_waiting else f"{OWNER_NAME} sees no Waiting items for {own} right now. "
            )
            alert_line = f"Open alerts: {', '.join(alert_codes)}. " if alert_codes else ""
            # Record a real Waiting item (kind='dump', topic_key=catchup-<owner>) so Catch me up appears
            # immediately on Activity > Working with live ack/Nudge support and auto-clears when the
            # orchestrator posts its --topic catchup-<owner> rollup card.
            code = _next_code(self.conn, "D")
            subj = f"Catch me up · {owner_label}"
            # Settling the Waiting items is the catch-up's first step, not a trailing hint, so a tap of Catch me up
            # also clears what is already handled. The rollup's --closes keeps one slot for this request's own code,
            # so it offers at most MAX_CLOSES_CODES - 1 candidates; anything past that is closed with its own proof
            # or stays listed as owed, never reported as settled.
            closes_room = MAX_CLOSES_CODES - 1
            settle_cands = clean_waiting[:closes_room]
            settle_over = clean_waiting[closes_room:]
            settle_step = (
                "0) Settle each Waiting item before the rollup: finished and verified this turn -> "
                "steer done CODE --proof \"<what shipped, where to check>\"; carried on by a later card -> add it to "
                f"the rollup's --closes after {code} (at most {MAX_CLOSES_CODES} codes in all; candidates: "
                f"{','.join(settle_cands)})"
                + (
                    f"; {', '.join(settle_over)} do not fit there: close each with steer done CODE --proof or list it "
                    "under Next / Watch as still owed"
                    if settle_over else ""
                )
                + f"; still moving, or waiting on {OWNER_NAME} or someone else -> leave it open and say why under "
                f"Next / Watch. Close nothing you did not check. Count an item settled only on its matching closed_24h "
                f"entry in steer owed --workspace {own} --json, or on its absence from owed when that output says "
                "complete: true and its as_of (the desk's snapshot time, not when you read it) is after the close was "
                "processed. If completeness or timing is unknown (complete false, as_of missing or older), put "
                "\"settlement unconfirmed\" under Next / Watch.\n"
                if clean_waiting else ""
            )
            body = f"Requested status catch-up for {owner_label}."
            # Supersede any prior unconsumed skill-backed catch-up execution for this owner so a
            # later fallback (no-skill) catch-up can never inherit an older execution's provenance.
            prior_dumps = self.conn.execute(
                "SELECT code FROM items WHERE owner = ? AND kind = 'dump' AND topic_key = ?",
                (own, catchup_topic),
            ).fetchall()
            for pd in prior_dumps:
                self.conn.execute(
                    "DELETE FROM meta WHERE key = ?",
                    (f"{CATCHUP_EXEC_META_PREFIX}{str(pd['code']).upper()}",),
                )
            cur_item = self.conn.execute(
                """
                INSERT INTO items(code, kind, owner, target_agent, urgency, status, subject, body,
                                  reply_text, created_at, resolved_at, updated_at, topic_key)
                VALUES (?, 'dump', ?, ?, 'normal', 'answered', ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, own, target, subj, body, "Catch me up", now_str, now_str, now_str, catchup_topic),
            )
            item_id = int(cur_item.lastrowid)
            if skill_slug:
                exec_payload = json.dumps(
                    {"owner": own, "id": "catch-up", "label": skill_slug, "dump_id": item_id},
                    separators=(",", ":"),
                )
                self.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (f"{CATCHUP_EXEC_META_PREFIX}{code.upper()}", exec_payload),
                )
            if skill_slug:
                prompt = sanitize_gate_prompt(
                    f"Desk catch-up for {OWNER_NAME} ({code}, {own}, {hhmm}Z). {NON_AUTH_HEADER} "
                    f"{OWNER_NAME} tapped Catch me up for {own}. {since_line}{waiting_line}{alert_line}\n"
                    f"{settle_step}1) Follow your workspace `{skill_slug}` skill (SKILL.md) for which sources to check, "
                    "how to structure the status rollup, and what visual to attach.\n"
                    f"2) Send ONE card with --topic {catchup_topic}{parent_flag} --closes {code}. "
                    f"If anything is on {OWNER_NAME}: steer ask with A/B/C options (rec marked) or link existing "
                    "decision cards by code. If nothing: steer notice whose body starts \"Nothing needs you.\"\n"
                    f"ACK: steer ack {code} \"<plain 1-sentence update>\" --send while checking (plain English — no commit SHAs or jargon). "
                    "Never one card per item."
                )
            else:
                prompt = sanitize_gate_prompt(
                    f"Desk catch-up for {OWNER_NAME} ({code}, {own}, {hhmm}Z). {NON_AUTH_HEADER} "
                    f"{OWNER_NAME} tapped Catch me up for {own}. {since_line}{waiting_line}{alert_line}\n"
                    f"{settle_step}1) Re-check live state now (PRs, project tracker and deadlines, prod health, your leads' latest "
                    "acks, teammate pings). Drop or mark \"unverified\" anything you did not re-check this turn.\n"
                    f"2) Send ONE card, --topic {catchup_topic}{parent_flag}, in this order: \"As of HH:MMZ\" -> "
                    "On you (each item: what you need + your recommended choice) -> Shipped / Moving vs plan "
                    "(project, milestone, deadline) -> Next / Watch (what lands next, who else we wait on, what "
                    "teammates raised and how we answered).\n"
                    f"3) If anything is on {OWNER_NAME}: steer ask with A/B/C options, rec marked, or link the existing "
                    "decision cards by code. If nothing: steer notice whose body starts \"Nothing needs you.\" "
                    "Teammate-owned waits go in Next / Watch, never On you.\n"
                    "4) Attach a 390px status-rollup visual (skill steer-visual, Status rollup blueprint): marks "
                    "against plan and real UI where relevant, never a text recap rendered to PNG.\n"
                    "Plain English: name things in words; ticket and PR numbers only as secondary labels. "
                    f"ACK: steer ack {code} \"<plain 1-sentence update>\" --send while checking (plain English — no commit SHAs or jargon). "
                    "Never one card per item."
                )
            self.conn.execute(
                """
                INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at)
                VALUES (?, ?, ?, ?, 'queued', ?)
                """,
                (item_id, own, target, prompt, now_str),
            )
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (meta_key, now_str))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        out = {
            "ok": True,
            "code": code,
            "owner": own,
            "target_agent": target,
            "requested_at": now_str,
            "cooldown_until": iso_utc(now + dt.timedelta(seconds=cd)),
            "waiting_codes": clean_waiting,
            "alert_codes": alert_codes,
        }
        if skill_slug:
            out["skill"] = skill_slug
        return out

    def _consume_catchup_exec_in_tx(
        self,
        *,
        owner: str,
        kind: str,
        target_item_id: int,
        parent_code: Optional[str],
        closes_codes: List[str],
        now_str: str,
        allow_update: bool = False,
    ) -> Optional[Dict[str, str]]:
        """Atomically bind an unconsumed skill-backed catch-up execution to its finished rollup card.

        Requires an explicit ``parent_code`` or ``closes_codes`` reference to the exact server-created
        same-owner catch-up dump code (never bare ``topic_key`` alone), so an unrelated same-owner card
        posted while a catch-up is pending cannot consume the marker ahead of the genuine rollup.
        Fails closed (returns None) for ordinary cards, fallback catch-ups, alerts, actions, and dumps.
        """
        if str(kind or "").strip().lower() not in CATCHUP_ROLLUP_KINDS:
            return None
        own = live_owner(owner)
        if own is None:
            return None
        catchup_topic = f"catchup-{own}"

        # Explicit link ONLY: parent_code or closes_codes referencing an unconsumed same-owner catch-up dump.
        matched_code: Optional[str] = None
        matched_raw: Optional[str] = None
        explicit_codes: List[str] = []
        for raw_c in [parent_code, *(closes_codes or [])]:
            c = str(raw_c or "").strip().upper()
            if c and c not in explicit_codes and CARD_CODE_RE.fullmatch(c):
                explicit_codes.append(c)
        for cand_c in explicit_codes:
            row = self.conn.execute(
                f"""
                SELECT i.code, m.value AS exec_json
                FROM items i
                JOIN meta m ON m.key = {code_meta_key_sql(CATCHUP_EXEC_META_PREFIX, 'i.code')}
                WHERE UPPER(i.code) = ? AND i.owner = ? AND i.kind = 'dump'
                  AND i.topic_key = ? AND i.id != ? AND i.created_at <= ?
                LIMIT 1
                """,
                (cand_c, own, catchup_topic, target_item_id, now_str),
            ).fetchone()
            if row is not None:
                matched_code = str(row["code"]).upper()
                matched_raw = str(row["exec_json"] or "")
                break

        if not matched_code or not matched_raw:
            return None

        # Single-use consumption: delete the pending execution token inside the transaction.
        self.conn.execute(
            "DELETE FROM meta WHERE key = ?",
            (f"{CATCHUP_EXEC_META_PREFIX}{matched_code}",),
        )
        try:
            parsed = json.loads(matched_raw)
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        ref_owner = parsed.get("owner")  # compared as stored: the marker names this workspace exactly, or it is not ours
        ref_id = str(parsed.get("id") or "").strip().lower()
        ref_label = str(parsed.get("label") or "").strip().lower()
        if ref_owner != own or ref_id != "catch-up" or not self._CATCHUP_SKILL_RE.fullmatch(ref_label):
            return None

        clean_ref = {"owner": ref_owner, "id": ref_id, "label": ref_label}
        verb = "INSERT OR REPLACE" if allow_update else "INSERT OR IGNORE"
        self.conn.execute(
            f"{verb} INTO meta(key, value) VALUES (?, ?)",
            (f"{ITEM_SKILL_REF_META_PREFIX}{target_item_id}", json.dumps(clean_ref, separators=(",", ":"))),
        )
        return clean_ref

    # ---- Operator-originated Sentry closeout intent -> verified Alert target_agent

    SENTRY_CLOSEOUT_COOLDOWN_SECONDS = 300
    SENTRY_CLOSEOUT_INTENT_TTL_SECONDS = 7200  # 2h expiry window per intent
    SENTRY_CLOSEOUT_KINDS = frozenset({"fix_deployed", "confirmed_noise"})
    _SENTRY_ISSUE_ID_RE = re.compile(r"^[0-9]{1,20}$")
    _SENTRY_URL_ISSUE_ID_RE = re.compile(
        r"^https://sentry\.io/organizations/[a-z0-9][a-z0-9_.-]{0,63}/issues/([0-9]{1,20})/?$"
    )
    DEFAULT_INCIDENT_WATCH_DB = Path.home() / ".local/state/incident-watch/state.db"
    DEFAULT_CLOSEOUT_DB = Path.home() / ".local/state/incident-watch/closeout.db"

    @classmethod
    def _lookup_incident_watch_issue_ro(
        cls,
        iw_db: Path,
        *,
        business: str,
        steer_card_code: Optional[str] = None,
        short_id: Optional[str] = None,
    ) -> Optional[Dict[str, str]]:
        """Read-only lookup in incident-watch/state.db (?mode=ro) for an active open/unknown issue."""
        if not os.path.lexists(iw_db):
            return None
        before = os.lstat(iw_db)
        if not stat.S_ISREG(before.st_mode):
            return None
        uri = "file:" + quote(str(iw_db.absolute())) + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            after = os.lstat(iw_db)
            if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino) or not stat.S_ISREG(after.st_mode):
                return None
            sc = str(steer_card_code or "").strip().upper()
            sid = str(short_id or "").strip().upper()
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(issues)").fetchall()}
            has_gen_col = "generation" in cols
            gen_select = ", generation" if has_gen_col else ""
            row = conn.execute(
                f"""
                SELECT business, issue_id, short_id, status, severity, steer_card_code{gen_select}
                FROM issues
                WHERE business = ? AND status IN ('open', 'unknown')
                  AND (
                    (? != '' AND UPPER(COALESCE(steer_card_code, '')) = ?)
                    OR (? != '' AND UPPER(short_id) = ?)
                  )
                ORDER BY CASE WHEN (? != '' AND UPPER(COALESCE(steer_card_code, '')) = ?) THEN 0 ELSE 1 END,
                         last_seen DESC, issue_id DESC
                LIMIT 1
                """,
                (business, sc, sc, sid, sid, sc, sc),
            ).fetchone()
            if row is None:
                return None
            iid = str(row["issue_id"] or "").strip()
            s_id = str(row["short_id"] or "").strip().upper()
            if not cls._SENTRY_ISSUE_ID_RE.fullmatch(iid) or not ALERT_SHORT_ID_RE.fullmatch(s_id):
                return None
            gen_num = max(1, int(row["generation"] or 1)) if has_gen_col else 1
            gen = f"gen:{gen_num}"
            return {
                "business": str(row["business"]),
                "issue_id": iid,
                "short_id": s_id,
                "status": str(row["status"]),
                "severity": str(row["severity"]),
                "incident_generation": gen,
            }
        except (sqlite3.Error, OSError, ValueError):
            return None
        finally:
            conn.close()

    @classmethod
    def _lookup_closeout_status_ro(
        cls,
        closeout_db: Path,
        *,
        business: str,
        issue_id: str,
        incident_generation: str,
    ) -> Optional[str]:
        """Read-only lookup in sentry-close closeout.db (?mode=ro) for an existing non-failed closeout."""
        if not os.path.lexists(closeout_db):
            return None
        before = os.lstat(closeout_db)
        if not stat.S_ISREG(before.st_mode):
            return None
        uri = "file:" + quote(str(closeout_db.absolute())) + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            after = os.lstat(closeout_db)
            if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino) or not stat.S_ISREG(after.st_mode):
                return None
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='closeouts'"
            ).fetchone()
            if has_tbl is None:
                return None
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(closeouts)").fetchall()}
            if "incident_generation" in cols:
                row = conn.execute(
                    """
                    SELECT status FROM closeouts
                    WHERE business = ? AND issue_id = ? AND incident_generation = ?
                      AND status IN ('pending_comment', 'commented', 'pending_resolve', 'held_for_reconciliation', 'resolved')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (business, issue_id, incident_generation),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT status FROM closeouts
                    WHERE business = ? AND issue_id = ?
                      AND status IN ('pending_comment', 'commented', 'pending_resolve', 'held_for_reconciliation', 'resolved')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (business, issue_id),
                ).fetchone()
            return str(row["status"]) if row is not None else None
        except (sqlite3.Error, OSError, ValueError):
            return None
        finally:
            conn.close()

    def request_sentry_closeout(
        self,
        code_or_id: str,
        *,
        expected_owner: Optional[str] = None,
        incident_watch_db: Optional[Path] = None,
        closeout_db: Optional[Path] = None,
        closeout_kind: str = "fix_deployed",
        cooldown_seconds: int = SENTRY_CLOSEOUT_COOLDOWN_SECONDS,
        intent_ttl_seconds: int = SENTRY_CLOSEOUT_INTENT_TTL_SECONDS,
        delay_seconds: int = 0,
    ) -> Dict[str, Any]:
        """Record a durable operator-originated Sentry closeout intent and wake the Alert card's verified target_agent.

        Never accepts caller-supplied target_agent, business, or issue_id: binds strictly to the DB Alert item,
        read-only incident-watch/state.db (including incident_generation), and read-only closeout.db inside
        BEGIN IMMEDIATE with expiry (+2h) and per-generation active/held gating.

        ``expected_owner`` is the workspace of the alert the operator tapped (a System alert row names one). It
        never selects a card: the code must still name exactly one row, and that row must be exactly that
        workspace's, checked in the transaction before anything is queued. Without it, an Ops alert that
        references a code only Product has would close out Product's issue.
        """
        key = str(code_or_id or "").strip()
        if not key:
            raise ValueError("code is required")
        kind_norm = str(closeout_kind or "fix_deployed").strip().lower()
        if kind_norm not in self.SENTRY_CLOSEOUT_KINDS:
            raise ValueError("closeout_kind must be fix_deployed or confirmed_noise")
        cooldown_sec = max(30, min(3600, int(cooldown_seconds or self.SENTRY_CLOSEOUT_COOLDOWN_SECONDS)))
        ttl_sec = max(300, min(86400, int(intent_ttl_seconds or self.SENTRY_CLOSEOUT_INTENT_TTL_SECONDS)))
        delay_sec = max(0, min(30, int(delay_seconds or 0)))
        iw_path = Path(self.DEFAULT_INCIDENT_WATCH_DB if incident_watch_db is None else incident_watch_db)
        co_path = Path(self.DEFAULT_CLOSEOUT_DB if closeout_db is None else closeout_db)

        now = self.now_fn()
        now_str = iso_utc(now)
        cooldown_until = iso_utc(now + dt.timedelta(seconds=cooldown_sec))
        expires_at = iso_utc(now + dt.timedelta(seconds=ttl_sec))
        next_at = iso_utc(now + dt.timedelta(seconds=delay_sec)) if delay_sec > 0 else None

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._card_row(key)
            if row is None or (expected_owner is not None and row["owner"] != expected_owner):
                self.conn.execute("ROLLBACK")
                raise KeyError(f"alert item not found: {code_or_id!r}")
            owner = live_owner(row["owner"])
            if owner is None:
                self.conn.execute("ROLLBACK")
                raise ValueError(f"unknown owner: {row['owner']!r}")
            card_code = str(row["code"]).strip().upper()
            meta: Dict[str, Any] = {}
            if row["alert_meta_json"]:
                try:
                    parsed_m = json.loads(row["alert_meta_json"])
                    if isinstance(parsed_m, dict):
                        meta = parsed_m
                except ValueError:
                    meta = {}
            meta_sid = str(meta.get("short_id") or "").strip().upper()
            if meta_sid and not ALERT_SHORT_ID_RE.fullmatch(meta_sid):
                meta_sid = ""
            if not meta_sid and row["alert_key"] and ":" in str(row["alert_key"]):
                cand_sid = str(row["alert_key"]).split(":", 1)[1].strip().upper()
                if ALERT_SHORT_ID_RE.fullmatch(cand_sid):
                    meta_sid = cand_sid

            iw_issue: Optional[Dict[str, str]] = None
            if not row["alert_key"] and str(row["kind"] or "").lower() != "notice":
                self.conn.execute("ROLLBACK")
                raise ValueError("item is not a Sentry alert")
            if os.path.lexists(iw_path):
                iw_issue = self._lookup_incident_watch_issue_ro(
                    iw_path, business=owner, steer_card_code=card_code, short_id=meta_sid or None,
                )
                if iw_issue is None:
                    self.conn.execute("ROLLBACK")
                    raise ValueError("no active Sentry issue found for this alert")
                if iw_issue["business"] != owner:
                    self.conn.execute("ROLLBACK")
                    raise ValueError("alert business mismatch")
                business = iw_issue["business"]
                issue_id = iw_issue["issue_id"]
                short_id = iw_issue["short_id"]
                incident_generation = iw_issue["incident_generation"]
            else:
                if not row["alert_key"]:
                    self.conn.execute("ROLLBACK")
                    raise ValueError("item is not a Sentry alert")
                short_id = meta_sid
                issue_id = ""
                try:
                    for lk in json.loads(row["links_json"] or "[]"):
                        if isinstance(lk, dict):
                            m_url = self._SENTRY_URL_ISSUE_ID_RE.fullmatch(str(lk.get("url") or "").strip())
                            if m_url:
                                issue_id = m_url.group(1)
                                break
                except ValueError:
                    issue_id = ""
                if not short_id or not issue_id:
                    self.conn.execute("ROLLBACK")
                    raise ValueError("no active Sentry issue found for this alert")
                business = owner
                incident_generation = "gen:1"

            # Refuse minting a fresh intent if closeout.db shows an existing in-flight, held, or resolved
            # closeout for this exact (business, issue_id, incident_generation)!
            existing_close_status = self._lookup_closeout_status_ro(
                co_path,
                business=business,
                issue_id=issue_id,
                incident_generation=incident_generation,
            )
            if existing_close_status is not None:
                self.conn.execute("ROLLBACK")
                raise ValueError(
                    f"closeout for {short_id} is already {existing_close_status}; reconcile before requesting a new intent"
                )

            # Bind strictly to the Alert card's immutable verified target_agent (never caller-supplied!)
            raw_target = str(row["target_agent"] or "").strip().lower()
            if owner == LOCAL_OWNER:
                verified_target = raw_target if LOCAL_ROLE_RE.fullmatch(raw_target) else OWNERS[owner][1]
            else:
                own_re = re.compile(rf"^{re.escape(owner)}-[a-z0-9][a-z0-9-]{{0,38}}$")
                verified_target = raw_target if own_re.fullmatch(raw_target) else OWNERS[owner][1]

            # Active unexpired intent / cooldown window per (business, issue_id, incident_generation)
            existing_intent = self.conn.execute(
                """
                SELECT intent_id, requested_at, cooldown_until, expires_at, closeout_kind, delivery_id
                FROM sentry_closeout_intents
                WHERE business = ? AND issue_id = ? AND incident_generation = ?
                  AND status = 'requested'
                  AND (
                    (expires_at != '' AND expires_at > ?)
                    OR (expires_at = '' AND cooldown_until > ?)
                  )
                ORDER BY id DESC LIMIT 1
                """,
                (business, issue_id, incident_generation, now_str, now_str),
            ).fetchone()
            if existing_intent is not None:
                self.conn.execute("COMMIT")
                return {
                    "intent_id": existing_intent["intent_id"],
                    "code": card_code,
                    "owner": owner,
                    "business": business,
                    "issue_id": issue_id,
                    "short_id": short_id,
                    "incident_generation": incident_generation,
                    "closeout_kind": existing_intent["closeout_kind"] or kind_norm,
                    "target_agent": verified_target,
                    "coalesced": True,
                    "requested_at": existing_intent["requested_at"],
                    "cooldown_until": existing_intent["cooldown_until"],
                    "expires_at": existing_intent["expires_at"] or existing_intent["cooldown_until"],
                    "delivery_id": existing_intent["delivery_id"],
                }

            intent_id = f"sc-{secrets.token_hex(8)}"
            prompt = sanitize_gate_prompt(
                f"Desk Sentry closeout request for {OWNER_NAME} ({card_code}, intent {intent_id}). {NON_AUTH_HEADER} "
                f"Use skill sentry-closeout for {business} issue {short_id} "
                f"(issue_id={issue_id}, steer_card_code={card_code}, intent_id={intent_id}, "
                f"closeout_kind={kind_norm}, expires_at={expires_at}). "
                f"Verify the fix is deployed live (deployed commit SHA + zero post-deploy recurrences) "
                f"or confirm why it is noise, gather PR URL, deployed SHA, Linear ticket, and a plain-English "
                f"root-cause summary (<=500 chars, zero secrets/PII), then invoke/request the narrow {LOCAL_OWNER.title()} "
                f"sentry-closeout verb with intent_id={intent_id} (or report the closeout packet ready if "
                f"the live write token is not yet provisioned)."
            )
            cur = self.conn.execute(
                """
                INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, next_attempt_at, created_at)
                VALUES (?, ?, ?, ?, 'queued', ?, ?)
                """,
                (row["id"], owner, verified_target, prompt, next_at, now_str),
            )
            delivery_id = cur.lastrowid
            self.conn.execute(
                """
                INSERT INTO sentry_closeout_intents(
                    intent_id, owner, business, issue_id, short_id, steer_card_code, target_agent,
                    closeout_kind, incident_generation, status, requested_at, cooldown_until, expires_at, delivery_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'requested', ?, ?, ?, ?)
                """,
                (
                    intent_id, owner, business, issue_id, short_id, card_code, verified_target,
                    kind_norm, incident_generation, now_str, cooldown_until, expires_at, delivery_id,
                ),
            )
            # Record timeline note on alert_meta_json if present (never mutates status/target_agent/decision_id)
            if row["alert_key"] and meta:
                try:
                    who = str(meta.get("owner_label") or humanize_alert_role(verified_target, owner))
                    hist = list(meta.get("history") or []) if isinstance(meta.get("history"), list) else []
                    hist.append({
                        "at": now_str,
                        "event": "closeout_requested",
                        "label": f"Asked {who} to close in Sentry",
                        "severity": meta.get("severity") if meta.get("severity") in ALERT_SEVERITIES else "watch",
                    })
                    meta["history"] = hist[-ALERT_MAX_HISTORY:]
                    clean_meta = validate_alert_meta(meta, expected_key=row["alert_key"])
                    self.conn.execute(
                        "UPDATE items SET alert_meta_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(clean_meta), now_str, row["id"]),
                    )
                except ValueError as exc:
                    # The closeout itself is queued either way; only the timeline note is lost, so say so.
                    _best_effort_stderr(f"Steer closeout: timeline note not recorded on {card_code}: {exc}")
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {
            "intent_id": intent_id,
            "code": card_code,
            "owner": owner,
            "business": business,
            "issue_id": issue_id,
            "short_id": short_id,
            "incident_generation": incident_generation,
            "closeout_kind": kind_norm,
            "target_agent": verified_target,
            "coalesced": False,
            "requested_at": now_str,
            "cooldown_until": cooldown_until,
            "expires_at": expires_at,
            "delivery_id": delivery_id,
        }

    # ---- Operator -> Agents (idempotent inbound ingestion + deterministic fast path + brain-dump router)

    def resolve_dump_parent(self, parent_code: str, owner: Optional[str] = None, *, text: str = "") -> sqlite3.Row:
        if not isinstance(parent_code, str) or not re.fullmatch(
            r"[A-Z]{1,3}[1-9][0-9]{0,4}", parent_code.strip(), re.IGNORECASE | re.ASCII
        ):
            raise ValueError("invalid parent_code")
        # The team is the card's workspace exactly as its row carries it (live_owner: no alias, no case fold). A card
        # archived under a retired id, 'Ops' beside today's 'ops' included, is refused here, before anything is
        # routed: its follow-up is never handed to the workspace its id folds to.
        if owner is not None and live_owner(owner) is None:
            raise ValueError("parent_code does not belong to the selected team")
        # The selected team is bound in the lookup itself: a code two workspaces share is that team's card, never the
        # first row by code. With no team selected, a shared code is refused (AmbiguousCardCode).
        parent = self._card_row(parent_code.strip().upper(), owner)
        if parent is None or live_owner(parent["owner"]) is None:
            raise ValueError("parent_code does not belong to the selected team")
        prefix_owner = dump_prefix_owner(text)
        if prefix_owner is not None and prefix_owner != parent["owner"]:
            raise ValueError("text prefix disagrees with the parent_code team")
        if parent["owner"] == LOCAL_OWNER and not LOCAL_ROLE_RE.fullmatch(parent["target_agent"]):
            raise ValueError("invalid local follow-up target")
        return parent

    def ingest_inbound(
        self,
        *,
        rowid: int,
        text: str,
        sender: str = OWNER_NAME.lower(),
        guid: Optional[str] = None,
        reply_to_guid: Optional[str] = None,
        is_tapback_yes: bool = False,
        media_path: Optional[str] = None,
        allow_fast_path: bool = True,
        force_credential_reason: Optional[str] = None,
        parent_code: Optional[str] = None,
        owner: Optional[str] = None,
        links: Optional[List[str]] = None,
        prompt_tail: str = "",
        delay_seconds: int = 0,
    ) -> Dict[str, Any]:
        """Idempotently ingest one inbound message/dump and route it.

        PROMPT_TAIL (local host file paths) is appended to the dump's delivery prompt inside the gate budget.
        """
        delay_sec = max(0, min(30, int(delay_seconds or 0)))
        parent = self.resolve_dump_parent(parent_code, owner, text=text) if parent_code is not None else None
        link_urls = validate_attached_links(links)
        prefix_match = PREFIX_RE.match(text)
        if link_urls and parent is None and typed_prefix_owner(prefix_match) is None:
            # Links bind to one operator-confirmed team (prefix or thread), never to a classifier's split.
            raise ValueError(f"attached links require a single explicit team (e.g. '{_SAMPLE_OWNER}: ...' or owner selector)")
        existing = self.conn.execute("SELECT * FROM inbound WHERE rowid = ?", (rowid,)).fetchone()
        if existing is not None:
            return {"rowid": rowid, "duplicate": True, "status": existing["status"], "route_method": existing["route_method"]}

        if len(text) > MAX_INBOUND_DUMP_TEXT:
            raise ValueError(f"inbound text exceeds {MAX_INBOUND_DUMP_TEXT} chars")
        if parent is not None and not text.strip():
            raise ValueError("empty follow-up")

        now = self.now_fn()
        now_str = iso_utc(now)
        next_at = iso_utc(now + dt.timedelta(seconds=delay_sec)) if delay_sec > 0 else None
        dump_undo_token = secrets.token_hex(16)
        # 1. Hard credential guard BEFORE persisting raw inbound text to SQLite
        cred_reason = force_credential_reason or credential_like_with_urls(text)
        if cred_reason:
            with self.conn:
                self.conn.execute(
                    """
                    INSERT INTO inbound(rowid, guid, sender, text, reply_to_guid, is_tapback_yes,
                                        media_path, received_at, status, route_method, route_json, routed_at)
                    VALUES (?, ?, ?, '[held: potential credential redacted]', ?, ?, NULL, ?, 'held', 'credential_hold', ?, ?)
                    """,
                    (
                        rowid, guid, sender, reply_to_guid, int(bool(is_tapback_yes)),
                        now_str, json.dumps({"reason": cred_reason}), now_str,
                    ),
                )
                self.conn.execute(
                    "INSERT INTO meta(key, value) VALUES ('last_inbound_rowid', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = MAX(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER))",
                    (str(rowid),),
                )
            return {
                "rowid": rowid,
                "duplicate": False,
                "status": "held",
                "route_method": "credential_hold",
                "reason": cred_reason,
            }

        with self.conn:
            self.conn.execute(
                """
                INSERT INTO inbound(rowid, guid, sender, text, reply_to_guid, is_tapback_yes,
                                    media_path, received_at, status, undo_token)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'new', ?)
                """,
                (rowid, guid, sender, text, reply_to_guid, int(bool(is_tapback_yes)), media_path, now_str, dump_undo_token),
            )
            self.conn.execute(
                "INSERT INTO meta(key, value) VALUES ('last_inbound_rowid', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = MAX(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER))",
                (str(rowid),),
            )

        self.expire_stale_items()

        if parent is not None:
            owner = parent["owner"]
            target = parent["target_agent"]
            if owner != LOCAL_OWNER and not re.fullmatch(rf"{owner}-[a-z0-9][a-z0-9-]{{0,38}}", target):
                target = None
            code = self._create_dump_delivery(
                owner, text, rowid, now_str, parent["code"].upper(), target, links=link_urls, prompt_tail=prompt_tail,
                next_attempt_at=next_at, undo_token=dump_undo_token,
            )
            routes = [{"action": "route", "code": code, "owner": owner}]
            self._mark_inbound_routed(rowid, "follow_up", routes, now_str)
            return {
                "rowid": rowid,
                "duplicate": False,
                "status": "routed",
                "route_method": "follow_up",
                "routes": routes,
                "undo_codes": [code],
                "undo_token": dump_undo_token,
                "undo_seconds": delay_sec,
            }

        # 2. Deterministic fast path (0 tokens); dump composer sets allow_fast_path=False so short words never auto-approve open cards
        fast = self._try_fast_path(
            rowid, text, reply_to_guid, is_tapback_yes, allow_decision_fast_path=allow_fast_path, links=link_urls,
            prompt_tail=prompt_tail, next_attempt_at=next_at, undo_token=dump_undo_token, delay_sec=delay_sec,
        )
        if fast is not None:
            return fast

        # 3. Thin stateless brain-dump router
        return self._route_brain_dump(rowid, text, next_attempt_at=next_at, undo_token=dump_undo_token, delay_sec=delay_sec)

    def _hold_inbound_credential(self, rowid: int, reason: str) -> Dict[str, Any]:
        now_str = iso_utc(self.now_fn())
        with self.conn:
            self.conn.execute(
                """
                UPDATE inbound SET status = 'held', route_method = 'credential_hold',
                                   route_json = ?, routed_at = ?
                WHERE rowid = ?
                """,
                (json.dumps({"reason": reason}), now_str, rowid),
            )
        return {"rowid": rowid, "duplicate": False, "status": "held", "route_method": "credential_hold", "reason": reason}

    def _try_fast_path(
        self,
        rowid: int,
        text: str,
        reply_to_guid: Optional[str],
        is_tapback_yes: bool,
        *,
        allow_decision_fast_path: bool = True,
        links: Optional[List[str]] = None,
        prompt_tail: str = "",
        next_attempt_at: Optional[str] = None,
        undo_token: Optional[str] = None,
        delay_sec: int = 0,
    ) -> Optional[Dict[str, Any]]:
        now_str = iso_utc(self.now_fn())

        # Rule A: Tapback 👍 or inline reply to a known outbound message GUID
        if allow_decision_fast_path and reply_to_guid:
            item = self.conn.execute(
                "SELECT * FROM items WHERE outbound_guid = ? AND status = 'open'",
                (reply_to_guid,),
            ).fetchone()
            if item is not None:
                method = "tapback_yes" if is_tapback_yes else "reply_guid"
                reply_text = "yes (tapback)" if is_tapback_yes else text.strip()
                if reply_text and self._apply_item_reply(item, rowid, reply_text, method, now_str):
                    return {
                        "rowid": rowid,
                        "duplicate": False,
                        "status": "routed",
                        "route_method": method,
                        "routes": [{"action": "reply", "code": item["code"], "owner": item["owner"]}],
                    }
            folded_guid = self.conn.execute(
                "SELECT code, owner, folded_into FROM items "
                "WHERE outbound_guid = ? AND status != 'open' AND folded_into IS NOT NULL LIMIT 1",
                (reply_to_guid,),
            ).fetchone()
            if folded_guid is not None:
                sup_list = [{"old_code": folded_guid["code"], "into_code": folded_guid["folded_into"], "owner": folded_guid["owner"]}]
                with self.conn:
                    self.conn.execute(
                        "UPDATE inbound SET status = 'needs_clarify', route_method = 'folded_card_superseded', "
                        "route_json = ?, routed_at = ? WHERE rowid = ?",
                        (json.dumps(sup_list), now_str, rowid),
                    )
                return {
                    "rowid": rowid,
                    "duplicate": False,
                    "status": "needs_clarify",
                    "route_method": "folded_card_superseded",
                    "superseded": sup_list,
                }

        # Rule B: Exact code match (single-line or multi-line "C12 yes\nK4 no")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if allow_decision_fast_path and lines:
            matched_pairs: List[Tuple[sqlite3.Row, str]] = []
            superseded_hits: List[Dict[str, str]] = []
            all_lines_coded = True
            for ln in lines:
                m = CODE_LINE_RE.match(ln)
                if m:
                    # One resolver read for the open card and for the folded one: a code two rows share names no
                    # card in typed text, so it is neither decided nor quoted back in a clarification.
                    typed = self._typed_card(m.group(1).upper())
                    if typed is not None and typed["status"] == "open":
                        matched_pairs.append((typed, m.group(2).strip()))
                        continue
                    folded_row = typed if typed is not None and typed["folded_into"] is not None else None
                    if folded_row is not None:
                        superseded_hits.append({
                            "old_code": folded_row["code"],
                            "into_code": folded_row["folded_into"],
                            "owner": folded_row["owner"],
                        })
                        continue
                all_lines_coded = False
                break
            if superseded_hits:
                with self.conn:
                    self.conn.execute(
                        "UPDATE inbound SET status = 'needs_clarify', route_method = 'folded_card_superseded', "
                        "route_json = ?, routed_at = ? WHERE rowid = ?",
                        (json.dumps(superseded_hits), now_str, rowid),
                    )
                return {
                    "rowid": rowid,
                    "duplicate": False,
                    "status": "needs_clarify",
                    "route_method": "folded_card_superseded",
                    "superseded": superseded_hits,
                }
            if all_lines_coded and matched_pairs:
                routes = []
                for item, reply_body in matched_pairs:
                    if self._apply_item_reply(item, rowid, reply_body, "exact_code", now_str, update_inbound=False):
                        routes.append({"action": "reply", "code": item["code"], "owner": item["owner"]})
                if routes:
                    self._mark_inbound_routed(rowid, "exact_code", routes, now_str)
                    return {"rowid": rowid, "duplicate": False, "status": "routed", "route_method": "exact_code", "routes": routes}

        # Rule C: Explicit workspace prefix ("ops: check the deploy")
        pm = PREFIX_RE.match(text)
        if pm:
            owner = typed_prefix_owner(pm)
            if owner is not None:
                body = pm.group(2).strip()
                item_code = self._create_dump_delivery(
                    owner, body, rowid, now_str, links=links, prompt_tail=prompt_tail,
                    next_attempt_at=next_attempt_at, undo_token=undo_token,
                )
                routes = [{"action": "route", "code": item_code, "owner": owner}]
                self._mark_inbound_routed(rowid, "prefix", routes, now_str)
                out_prefix: Dict[str, Any] = {
                    "rowid": rowid,
                    "duplicate": False,
                    "status": "routed",
                    "route_method": "prefix",
                    "routes": routes,
                    "undo_codes": [item_code],
                    "undo_seconds": delay_sec,
                }
                if undo_token:
                    out_prefix["undo_token"] = undo_token
                return out_prefix

        # Rule D: Single open item + short approval/rejection word ("yes", "yes go", "no", "hold")
        if allow_decision_fast_path:
            decision = normalize_short_decision(text)
            if decision is not None:
                opens = self.conn.execute("SELECT * FROM items WHERE status = 'open' ORDER BY id ASC").fetchall()
                if len(opens) == 1:
                    item = opens[0]
                    if self._apply_item_reply(item, rowid, text.strip(), "single_open_decision", now_str):
                        return {
                            "rowid": rowid,
                            "duplicate": False,
                            "status": "routed",
                            "route_method": "single_open_decision",
                            "routes": [{"action": "reply", "code": item["code"], "owner": item["owner"]}],
                        }

        return None

    def _route_brain_dump(
        self,
        rowid: int,
        text: str,
        *,
        next_attempt_at: Optional[str] = None,
        undo_token: Optional[str] = None,
        delay_sec: int = 0,
    ) -> Dict[str, Any]:
        now_str = iso_utc(self.now_fn())
        # Minimize classifier context: send ONLY the text and owner routing metadata (never open card bodies/secrets)
        payload = {
            "text": text,
            "owners": {k: v[3] for k, v in OWNERS.items()},
        }
        try:
            raw_routes = self.brain_dump_router(payload)
        except Exception:
            raw_routes = [{"action": "clarify"}]

        validated: List[Dict[str, Any]] = []
        pending_confirm: List[Dict[str, Any]] = []
        if isinstance(raw_routes, list):
            for entry in raw_routes[:MAX_BRAIN_DUMP_SPLITS]:
                if not isinstance(entry, dict):
                    continue
                action = entry.get("action")
                if action == "reply":
                    # Inferred decision replies from free-form dumps require explicit operator confirmation (never auto-approve!)
                    code = str(entry.get("code") or "").upper()
                    item = self._typed_open_item(code)
                    if item is not None:
                        pending_confirm.append({"action": "confirm_reply", "code": item["code"], "owner": item["owner"]})
                elif action == "route":
                    owner = router_route_owner(entry)
                    # Require explicit non-empty routed slice; never fall back to forwarding the full unrouted dump
                    slice_text = str(entry.get("text") or "").strip()
                    if owner is not None and slice_text and not credential_like(slice_text):
                        item_code = self._create_dump_delivery(
                            owner, slice_text, rowid, now_str, next_attempt_at=next_attempt_at, undo_token=undo_token
                        )
                        validated.append({"action": "route", "code": item_code, "owner": owner})

        routed_codes = [str(v["code"]) for v in validated if v.get("action") == "route" and v.get("code")]

        if validated and not pending_confirm:
            self._mark_inbound_routed(rowid, "brain_dump_llm", validated, now_str)
            out_llm: Dict[str, Any] = {
                "rowid": rowid,
                "duplicate": False,
                "status": "routed",
                "route_method": "brain_dump_llm",
                "routes": validated,
                "undo_codes": routed_codes,
                "undo_seconds": delay_sec,
            }
            if undo_token:
                out_llm["undo_token"] = undo_token
            return out_llm

        # Fallback or inferred decision reply: ask operator to confirm/route explicitly
        clarify_payload = pending_confirm if pending_confirm else [{"action": "clarify"}]
        with self.conn:
            self.conn.execute(
                """
                UPDATE inbound SET status = 'needs_clarify', route_method = 'clarify',
                                   route_json = ?, routed_at = ?
                WHERE rowid = ?
                """,
                (json.dumps(clarify_payload), now_str, rowid),
            )
            clarify_code = None if validated else self._create_clarify_card_in_tx(rowid, text, now_str)
        out_clarify: Dict[str, Any] = {
            "rowid": rowid,
            "duplicate": False,
            "status": "needs_clarify",
            "route_method": "clarify",
            "routes": validated,
            "confirm_required": pending_confirm,
        }
        if clarify_code:
            out_clarify["clarify_code"] = clarify_code
        if routed_codes:
            out_clarify["undo_codes"] = routed_codes
            out_clarify["undo_seconds"] = delay_sec
            if undo_token:
                out_clarify["undo_token"] = undo_token
        return out_clarify

    def _card_row(self, code_or_id: Any, owner: Optional[str] = None) -> Optional[sqlite3.Row]:
        """One card by code (or row id), through resolve_item_row: `owner` binds the workspace, and a code that names
        more than one row raises AmbiguousCardCode."""
        return resolve_item_row(self.conn, code_or_id, owner, by_id=True)

    def _writable_row(self, code_or_id: Any) -> Optional[sqlite3.Row]:
        """The one card a write may change, read inside the caller's write transaction: the code names exactly one
        row (AmbiguousCardCode otherwise) and that row's workspace is exactly an id of today's config. A card of a
        retired workspace is read-only: parking, snoozing, dismissing or undoing it is refused, never applied to
        a row nobody can act on. None when no row carries the code."""
        row = self._card_row(code_or_id)
        if row is not None and live_owner(row["owner"]) is None:
            raise ValueError(RETIRED_OWNER_READ_ONLY.format(code=row["code"], owner=row["owner"]))
        return row

    # ---- "Which workspace?" cards: an unrouted operator message becomes one question he answers with a tap

    def _create_clarify_card_in_tx(self, rowid: int, text: str, now_str: str, *, created_only: bool = False) -> Optional[str]:
        """Card one needs_clarify inbound row on the local workspace: one option per workspace plus Dismiss.

        One card per message: a row that already has a card gets none, and a double send (a stored message
        identical to one an open routing card already asks about, compared whole, never by the preview) joins
        that card's rows instead of making a second. The card's meta lists exactly the inbound rows it stands for;
        the tap acts on those rows and no others. The card never expires; the tap routes the stored inbound text,
        and the preview in its body is redacted with that text (prune_old_dumps)."""
        body = CONTROL_CHAR_RE.sub("", str(text or "")).strip()
        if not body or body == EXPIRED_PROMPT_TEXT:
            return None
        preview = body if len(body) <= 600 else body[:600].rstrip() + "…"
        topic = f"{CLARIFY_TOPIC_PREFIX}{'n' if rowid < 0 else 'p'}{abs(int(rowid))}"
        if self.conn.execute(
            "SELECT 1 FROM items WHERE owner = ? AND topic_key = ? LIMIT 1", (LOCAL_OWNER, topic)
        ).fetchone():
            return None
        stored = self.conn.execute("SELECT text FROM inbound WHERE rowid = ?", (int(rowid),)).fetchone()
        whole = str(stored["text"]) if stored is not None and stored["text"] is not None else str(text or "")
        for card in self.conn.execute(
            "SELECT code FROM items WHERE owner = ? AND status = 'open' AND topic_key LIKE ? ORDER BY id ASC",
            (LOCAL_OWNER, CLARIFY_TOPIC_PREFIX + "%"),
        ).fetchall():
            info = self._clarify_info_in_tx(card["code"])
            if info is None:
                continue
            if int(rowid) in info["rows"]:
                return None
            marks = ",".join("?" for _ in info["rows"])
            if self.conn.execute(
                f"SELECT 1 FROM inbound WHERE rowid IN ({marks}) AND text = ? AND status = 'needs_clarify' LIMIT 1",
                (*info["rows"], whole),
            ).fetchone():
                info["rows"].append(int(rowid))
                self.conn.execute(
                    "UPDATE meta SET value = ? WHERE key = ?",
                    (json.dumps(info), f"{CLARIFY_CARD_META_PREFIX}{str(card['code']).upper()}"),
                )
                # A live submission needs the shared card in its receipt. Backfill
                # reports only cards it actually created.
                return None if created_only else str(card["code"])
        letter, target, _, _ = OWNERS[LOCAL_OWNER]
        keys = [k for k in "ABCDEFGHIJKLMNOPQRSTUVWYZ" if k != CLARIFY_DISMISS_KEY]
        owners = dict(zip(keys, OWNERS))
        options = [{"key": k, "label": WORKSPACE_LABELS.get(o) or o.title()} for k, o in owners.items()]
        options.append({"key": CLARIFY_DISMISS_KEY, "label": CLARIFY_DISMISS_LABEL})
        code = _next_code(self.conn, f"{letter}S")
        self.conn.execute(
            "INSERT INTO items(code, kind, owner, target_agent, urgency, status, subject, body, options_json, "
            "created_at, updated_at, topic_key) VALUES (?, 'question', ?, ?, 'normal', 'open', ?, ?, ?, ?, ?, ?)",
            (code, LOCAL_OWNER, target, CLARIFY_SUBJECT, preview, json.dumps(options), now_str, now_str, topic),
        )
        self.conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            (f"{CLARIFY_CARD_META_PREFIX}{code}", json.dumps({"rowid": int(rowid), "rows": [int(rowid)], "owners": owners})),
        )
        return code

    def _clarify_info_in_tx(self, code: Any) -> Optional[Dict[str, Any]]:
        """A routing card's meta: {"rowid": the message it was made for, "rows": every inbound row it stands for
        (that one first), "owners": option key -> workspace}. None when ``code`` is not a routing card."""
        meta = self.conn.execute(
            "SELECT value FROM meta WHERE key = ?", (f"{CLARIFY_CARD_META_PREFIX}{str(code).upper()}",)
        ).fetchone()
        try:
            info = json.loads(meta["value"]) if meta is not None else None
            rowid, owners = int(info["rowid"]), dict(info["owners"])
        except (ValueError, TypeError, KeyError):
            return None
        listed = info.get("rows") if isinstance(info.get("rows"), list) else []
        rows = [rowid] + [r for r in listed if isinstance(r, int) and not isinstance(r, bool) and r != rowid]
        return {"rowid": rowid, "rows": list(dict.fromkeys(rows)), "owners": owners}

    def _redact_expired_clarify_previews_in_tx(self) -> int:
        """A routing card's body is a preview of the message it asks about. Once retention has redacted (or removed)
        every inbound row the card stands for, the preview goes too, answered or not."""
        redacted = 0
        for card in self.conn.execute(
            "SELECT id, code FROM items WHERE owner = ? AND topic_key LIKE ? AND body != ?",
            (LOCAL_OWNER, CLARIFY_TOPIC_PREFIX + "%", EXPIRED_PROMPT_TEXT),
        ).fetchall():
            info = self._clarify_info_in_tx(card["code"])
            if info is None:
                continue
            marks = ",".join("?" for _ in info["rows"])
            if self.conn.execute(
                f"SELECT 1 FROM inbound WHERE rowid IN ({marks}) AND text != ? LIMIT 1", (*info["rows"], EXPIRED_PROMPT_TEXT)
            ).fetchone() is None:
                redacted += self.conn.execute(
                    "UPDATE items SET body = ?, context = '' WHERE id = ?", (EXPIRED_PROMPT_TEXT, card["id"])
                ).rowcount
        return redacted

    def backfill_clarify_cards(self) -> List[str]:
        """Card every operator message still stuck in needs_clarify with nothing routed from it (newest first,
        so a double send shows once). Idempotent; run once at server start."""
        created: List[str] = []
        now_str = iso_utc(self.now_fn())
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            rows = self.conn.execute(
                "SELECT rowid, text FROM inbound b WHERE status = 'needs_clarify' AND route_method = 'clarify' "
                "AND NOT EXISTS (SELECT 1 FROM items i WHERE i.trigger_rowid = b.rowid) "
                "ORDER BY received_at DESC, rowid ASC"
            ).fetchall()
            for r in rows:
                code = self._create_clarify_card_in_tx(int(r["rowid"]), r["text"], now_str, created_only=True)
                if code:
                    created.append(code)
            self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return created

    def _decide_clarify_in_tx(
        self, row: sqlite3.Row, decision: str, note: str, decision_id: str, now_str: str,
        next_at: Optional[str], current_rev: int,
    ) -> Optional[Dict[str, Any]]:
        """Resolve a routing card inside decide_item's transaction; None when ``row`` is not one.

        A workspace option routes the stored message there as a dump; Dismiss sets it aside. A typed reply that
        opens with one offered workspace's name (typed_workspace_pick) routes there as that tap would, with the
        rest of the reply as a routing note; any other typed reply sends the message to the local workspace with
        the whole reply as the note. Zero tokens."""
        code = str(row["code"]).upper()
        info = self._clarify_info_in_tx(code) if row["owner"] == LOCAL_OWNER else None
        if info is None:
            return None
        owners = info["owners"]
        note_clean = note.strip()
        pick_key = note_clean.split(":", 1)[0].strip().upper() if decision == "option" else ""
        pick_owner = owners.get(pick_key)
        extra = ""
        if pick_owner is None and pick_key != CLARIFY_DISMISS_KEY:
            if decision == "option" or not note_clean:
                raise ValueError("pick a workspace or Dismiss on this card")
            # A typed reply that opens with one offered workspace's name is that workspace's tap, and the rest of
            # it is the routing note. Anything less clear stays here, whole, for the local team to read.
            named, rest = typed_workspace_pick(note_clean, owners)
            pick_owner, extra = (named, rest) if named is not None else (LOCAL_OWNER, note_clean)
        if pick_owner is not None and live_owner(pick_owner) is None:
            # The card outlived the config it listed: nothing is routed to a workspace that is not live today.
            raise ValueError("that workspace is not in today's config; pick another or Dismiss")
        # Exactly the rows this card stands for, by id. Never by text: after retention every expired message reads
        # the same, and one tap must not sweep up messages that belong to other cards.
        marks = ",".join("?" for _ in info["rows"])
        pending = {int(r["rowid"]): str(r["text"] or "").strip() for r in self.conn.execute(
            f"SELECT rowid, text FROM inbound WHERE rowid IN ({marks}) AND status = 'needs_clarify' AND route_method = 'clarify'",
            info["rows"],
        ).fetchall()}
        same = [r for r in info["rows"] if r in pending]
        # The words are routed from any of the card's rows that still waits and still has them: retention may have
        # redacted an older copy of a double send while a newer one is intact. With no such row there is nothing to
        # route, and a workspace tap is refused rather than answered as if the message had gone somewhere.
        source = next((r for r in same if pending[r] and pending[r] != EXPIRED_PROMPT_TEXT), None)
        if pick_owner is not None and source is None:
            raise ValueError("this message expired or was already handled, so nothing can be routed; Dismiss the card")
        dump_code: Optional[str] = None
        if pick_owner is not None:
            text = pending[source]
            body = f"{text}\n\nRouting note: {extra}" if extra else text
            _, dump_code, _ = self._create_dump_delivery_in_tx(pick_owner, body, source, now_str, next_attempt_at=next_at)
            reply = WORKSPACE_LABELS.get(pick_owner) or pick_owner.title()
            routes = [{"action": "route", "code": dump_code, "owner": pick_owner}]
            new_state = ("routed", "clarify_pick", json.dumps(routes))
        else:
            reply = "Dismissed"
            new_state = ("held", "clarify_dismissed", "[]")
        for rid in same:
            self.conn.execute(
                "UPDATE inbound SET status = ?, route_method = ?, route_json = ?, routed_at = ? WHERE rowid = ?",
                (*new_state, now_str, rid),
            )
        cur = self.conn.execute(
            "UPDATE items SET status = 'delivered', snoozed_until = NULL, snooze_token = NULL, reply_text = ?, "
            "resolved_at = ?, decision_id = ? WHERE id = ? AND status = 'open' AND COALESCE(revision_count, 1) = ?",
            (reply, now_str, decision_id, row["id"], current_rev),
        )
        if cur.rowcount != 1:
            raise KeyError(f"open item already decided: {code!r}")
        self.conn.execute("DELETE FROM meta WHERE key = ?", (f"parked_action:{code}",))
        self.conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            (f"{CLARIFY_PICK_META_PREFIX}{code}",
             json.dumps({"decision_id": decision_id, "dump_code": dump_code, "dump_owner": pick_owner, "rows": same})),
        )
        out: Dict[str, Any] = {
            "code": row["code"], "owner": row["owner"], "status": "delivered", "reply": reply,
            "decision_id": decision_id, "revision_count": current_rev,
        }
        if dump_code:
            out["routed"] = {"code": dump_code, "owner": pick_owner}
        return out

    def _undo_clarify_in_tx(self, row: sqlite3.Row, decision_id: str) -> None:
        """Take back a routing-card tap: drop its still-queued dump and put the message back in needs_clarify."""
        key = f"{CLARIFY_PICK_META_PREFIX}{str(row['code']).upper()}"
        meta = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        if meta is None:
            return
        try:
            pick = json.loads(meta["value"])
        except ValueError:
            return
        if not isinstance(pick, dict) or pick.get("decision_id") != decision_id:
            return
        # The routed dump is found inside the workspace it was routed to, never by its bare code.
        dump_owner = pick.get("dump_owner")
        dump = resolve_item_row(self.conn, pick.get("dump_code"), dump_owner) if isinstance(dump_owner, str) and pick.get("dump_code") else None
        if dump is not None and dump["kind"] == "dump":
            sent = self.conn.execute(
                "SELECT status FROM deliveries WHERE item_id = ? AND status IN ('sending', 'delivered', 'uncertain') LIMIT 1",
                (dump["id"],),
            ).fetchone()
            if sent is not None:
                raise UndoConflictError(f"{row['code']} was already sent on ({sent['status']})")
            self.conn.execute("DELETE FROM deliveries WHERE item_id = ?", (dump["id"],))
            self.conn.execute("DELETE FROM items WHERE id = ? AND kind = 'dump'", (dump["id"],))
        for rid in pick.get("rows") or []:
            if isinstance(rid, int) and not isinstance(rid, bool):
                self.conn.execute(
                    "UPDATE inbound SET status = 'needs_clarify', route_method = 'clarify', "
                    "route_json = '[{\"action\": \"clarify\"}]' WHERE rowid = ? AND route_method IN ('clarify_pick', 'clarify_dismissed')",
                    (rid,),
                )
        self.conn.execute("DELETE FROM meta WHERE key = ?", (key,))

    def _find_open_item(self, code_or_id: str) -> Optional[sqlite3.Row]:
        """The open card a write acts on. Ambiguity is judged over every row the code names, open or not: an archived
        twin's Detail must never land its tap on the other workspace's open card."""
        row = self._writable_row(code_or_id)
        return row if row is not None and row["status"] == "open" else None

    def dismiss_waiting_item(self, code: str) -> Dict[str, Any]:
        """Take a card off the Working list. dismissed_waiting:<CODE> names no workspace, so the key is written only
        for a code that names exactly one row, of a live workspace, checked in the same transaction as the write.
        A code no row carries writes nothing (KeyError). Only a card code is taken: a row id is not a code, and
        both keys and the answer are spelled from the row that was found, never from what was typed."""
        key = str(code or "").strip().upper()
        if not key:
            raise ValueError("empty code")
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._writable_row(key)
            if row is None:
                raise KeyError(f"item not found: {key!r}")
            canonical = str(row["code"]).strip().upper()
            if canonical != key:
                # The resolver also finds a row by its numeric id; dismiss is keyed by code and takes nothing else.
                raise ValueError(f"{key!r} is a row id, not a card code")
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')", (f"dismissed_waiting:{canonical}",))
            self.conn.execute("DELETE FROM meta WHERE key = ?", (f"{CATCHUP_EXEC_META_PREFIX}{canonical}",))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {"code": canonical, "dismissed": True}

    def _typed_card(self, code: str) -> Optional[sqlite3.Row]:
        """The card named by a code inside free text (a dump line, a router guess), open or not. A code two rows
        share names no card there: the text is routed as text, never as a decision and never as a clarification
        about one of them."""
        try:
            return resolve_item_row(self.conn, code)
        except AmbiguousCardCode:
            return None

    def _typed_open_item(self, code: str) -> Optional[sqlite3.Row]:
        row = self._typed_card(code)
        return row if row is not None and row["status"] == "open" else None

    def _resolve_thread_root_in_tx(self, owner: str, parent_code: Optional[str]) -> Optional[str]:
        """Walk same-owner parent_code chain (max 12 hops, cycle-safe) to find the thread root code."""
        cur = str(parent_code or "").strip().upper()
        if not cur or not CARD_CODE_RE.fullmatch(cur):
            return None
        seen: set[str] = set()
        root = cur
        for _ in range(12):
            if cur in seen:
                break
            seen.add(cur)
            row = self.conn.execute(
                "SELECT code, parent_code FROM items WHERE UPPER(code) = UPPER(?) AND owner = ?",
                (cur, owner),
            ).fetchone()
            if row is None:
                break
            root = str(row["code"]).upper()
            nxt = str(row["parent_code"] or "").strip().upper()
            if not nxt or not CARD_CODE_RE.fullmatch(nxt):
                break
            cur = nxt
        return root

    def _reply_hint(self, code: str, owner: Optional[str] = None, *, is_dump: bool = False) -> str:
        include_owner = isinstance(self.transport, HCTransport) and self.transport.single_user and bool(owner) and owner != LOCAL_OWNER
        return format_steer_reply_hint(code, owner=owner, include_owner=include_owner, is_dump=is_dump)

    def _owner_flag(self, owner: Optional[str]) -> str:
        """" --owner <workspace>" where a single-user host runs every workspace's agents (as in _reply_hint)."""
        single = isinstance(self.transport, HCTransport) and self.transport.single_user
        ok = single and bool(owner) and owner != LOCAL_OWNER and re.fullmatch(r"[a-z][a-z0-9-]{0,23}", str(owner))
        return f" --owner {owner}" if ok else ""

    def _format_reply_prompt(
        self,
        code: str,
        reply_text: str,
        now_str: str,
        *,
        subject: str = "",
        owner: Optional[str] = None,
        parent_code: Optional[str] = None,
        thread_root: Optional[str] = None,
        review_line: str = "",
    ) -> str:
        hhmm = now_str[11:16]
        parts = [f"Desk for {OWNER_NAME} ({code}, reply {hhmm}Z). {NON_AUTH_HEADER}"]
        subj_line = re.sub(r"[\r\n\t]+", " ", CONTROL_CHAR_RE.sub("", str(subject or ""))).strip()
        subj_line = re.sub(r" {2,}", " ", subj_line)[:120].strip()
        if subj_line and not credential_like_with_urls(subj_line):
            parts.append(f"Re: {subj_line}.")
        par = str(parent_code or "").strip().upper()
        root = str(thread_root or "").strip().upper()
        if par and CARD_CODE_RE.fullmatch(par):
            if root and CARD_CODE_RE.fullmatch(root) and root != par and root != str(code or "").strip().upper():
                parts.append(f"Thread parent_code={par} (root={root}).")
            else:
                parts.append(f"Thread parent_code={par}.")
        parts.append(f"{OWNER_NAME} replied: {reply_text}")
        if review_line:
            parts.append(review_line)
        return " ".join(parts) + " " + self._reply_hint(code, owner)

    def _review_chain_in_tx(self, row: Any) -> List[Dict[str, Any]]:
        """The card then its same-owner ancestors (parent_code, else folded_into), for review routing."""
        chain: List[Dict[str, Any]] = [
            {k: row[k] for k in ("provider", "decision_intent", "target_provider")} | {"code": str(row["code"]).upper()}
        ]
        seen = {chain[0]["code"]}
        up = str(row["parent_code"] or row["folded_into"] or "").strip().upper()
        for _ in range(12):
            if not up or up in seen or not CARD_CODE_RE.fullmatch(up):
                break
            par = self.conn.execute(
                "SELECT code, parent_code, folded_into, provider, decision_intent, target_provider "
                "FROM items WHERE UPPER(code) = ? AND owner = ?",
                (up, row["owner"]),
            ).fetchone()
            if par is None:
                break
            seen.add(up)
            chain.append({k: par[k] for k in ("provider", "decision_intent", "target_provider")} | {"code": up})
            up = str(par["parent_code"] or par["folded_into"] or "").strip().upper()
        return chain

    def _format_dump_prompt(self, code: str, body: str, now_str: str, parent_code: Optional[str] = None, *, owner: Optional[str] = None) -> str:
        hhmm = now_str[11:16]
        kind = f"follow-up on {parent_code}," if parent_code else "thought dump"
        thread = f"Thread parent_code={parent_code}. " if parent_code else ""
        return (
            f"Desk for {OWNER_NAME} ({code}, {kind} {hhmm}Z). {NON_AUTH_HEADER} "
            f"{thread}"
            f"If you open a follow-up Steer card for this, include parent_code={code} so it threads cleanly. "
            f"{OWNER_NAME} wrote: {body} "
            f"{self._reply_hint(code, owner, is_dump=True)}"
        )

    def _apply_item_reply(
        self,
        item: sqlite3.Row,
        rowid: int,
        reply_text: str,
        method: str,
        now_str: str,
        update_inbound: bool = True,
    ) -> bool:
        """Atomically apply a coded/tapback reply ONLY while the item is still open (matches decide_item)."""
        decision_id = secrets.token_hex(8)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            fresh = self.conn.execute(
                "SELECT id, code, owner, target_agent, subject, parent_code, topic_key FROM items WHERE id = ? AND status = 'open'",
                (item["id"],),
            ).fetchone()
            if fresh is None or live_owner(fresh["owner"]) is None:
                # A card of a retired workspace is never answered from typed text: nothing is routed for it.
                self.conn.execute("ROLLBACK")
                return False
            thread_root = self._resolve_thread_root_in_tx(str(fresh["owner"]), fresh["parent_code"])
            prompts = split_gate_prompts(
                self._format_reply_prompt(
                    fresh["code"],
                    reply_text,
                    now_str,
                    subject=str(fresh["subject"] or ""),
                    owner=str(fresh["owner"]),
                    parent_code=fresh["parent_code"],
                    thread_root=thread_root,
                ),
                code=str(fresh["code"]),
            )
            from release_flow import welcome_choice, WELCOME_PROMPT
            pick = welcome_choice(fresh, "option", reply_text)
            if pick == "A":
                prompts = [WELCOME_PROMPT]
            elif pick == "B":
                prompts = []
            cur = self.conn.execute(
                "UPDATE items SET status = 'answered', snoozed_until = NULL, reply_text = ?, "
                "trigger_rowid = ?, resolved_at = ?, decision_id = ? WHERE id = ? AND status = 'open'",
                (reply_text, rowid, now_str, decision_id, fresh["id"]),
            )
            if cur.rowcount != 1:
                self.conn.execute("ROLLBACK")
                return False
            prev_deliv_id: Optional[int] = None
            for prompt_part in prompts:
                cur_d = self.conn.execute(
                    """
                    INSERT INTO deliveries(item_id, inbound_rowid, owner, target_agent, prompt_text, status, created_at, decision_id, after_delivery_id)
                    VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)
                    """,
                    (fresh["id"], rowid, fresh["owner"], fresh["target_agent"], prompt_part, now_str, decision_id, prev_deliv_id),
                )
                prev_deliv_id = int(cur_d.lastrowid)
            if update_inbound:
                self.conn.execute(
                    "UPDATE inbound SET status = 'routed', route_method = ?, route_json = ?, routed_at = ? WHERE rowid = ?",
                    (method, json.dumps([{"action": "reply", "code": fresh["code"], "owner": fresh["owner"]}]), now_str, rowid),
                )
            self.conn.execute("COMMIT")
            return True
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def _create_dump_delivery_in_tx(
        self, owner: str, body: str, rowid: int, now_str: str,
        parent_code: Optional[str] = None, target_agent: Optional[str] = None,
        links: Optional[List[str]] = None,
        prompt_tail: str = "",
        next_attempt_at: Optional[str] = None,
        undo_token: Optional[str] = None,
        context_ref: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, str, str]:
        """Insert dump item + queued delivery inside the caller's active transaction. Returns (item_id, code, target).

        A validated context_ref prepends its one fixed "Re: ..." line to the body the agent receives and is stored
        on the item for Activity > Working; the subject still comes from the operator's own words.
        """
        _, orch, _, _ = OWNERS[owner]
        link_urls = list(links or [])
        target = target_agent or orch
        clean_ref = validate_context_ref(context_ref)
        first_line = " ".join((body or "").strip().splitlines()[:1]).strip()
        clean_subj = (first_line[:68] + "…") if len(first_line) > 68 else (first_line or "Thought dump")
        if clean_ref:
            body = f"{context_ref_line(clean_ref)}\n{body}"
        code = _next_code(self.conn, "D")
        cur = self.conn.execute(
            """
            INSERT INTO items(code, kind, owner, target_agent, urgency, status, subject, body,
                              links_json, trigger_rowid, created_at, resolved_at, parent_code, undo_token, context_ref)
            VALUES (?, 'dump', ?, ?, 'normal', 'answered', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (code, owner, target, clean_subj, body, json.dumps(attached_link_entries(link_urls)),
             rowid, now_str, now_str, parent_code, undo_token,
             json.dumps(clean_ref, sort_keys=True) if clean_ref else None),
        )
        item_id = int(cur.lastrowid)
        prompts = split_gate_prompts(
            self._format_dump_prompt(code, body, now_str, parent_code, owner=owner),
            link_urls,
            prompt_tail,
            code=code,
        )
        prev_deliv_id: Optional[int] = None
        for prompt_part in prompts:
            cur_d = self.conn.execute(
                """
                INSERT INTO deliveries(item_id, inbound_rowid, owner, target_agent, prompt_text, status, next_attempt_at, created_at, after_delivery_id)
                VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)
                """,
                (item_id, rowid, owner, target, prompt_part, next_attempt_at, now_str, prev_deliv_id),
            )
            prev_deliv_id = int(cur_d.lastrowid)
        return item_id, code, target

    def _create_dump_delivery(
        self, owner: str, body: str, rowid: int, now_str: str,
        parent_code: Optional[str] = None, target_agent: Optional[str] = None,
        links: Optional[List[str]] = None,
        prompt_tail: str = "",
        next_attempt_at: Optional[str] = None,
        undo_token: Optional[str] = None,
    ) -> str:
        with self.conn:
            _, code, _ = self._create_dump_delivery_in_tx(
                owner, body, rowid, now_str, parent_code=parent_code, target_agent=target_agent,
                links=links, prompt_tail=prompt_tail, next_attempt_at=next_attempt_at, undo_token=undo_token,
            )
        return code

    def dump_replay_response(self, cached: Dict[str, Any]) -> Dict[str, Any]:
        """The answer for a replayed dump key. Once Undo cancelled that message, its stored receipt is no evidence of delivery."""
        rowid = cached.get("rowid") if isinstance(cached, dict) else None
        if isinstance(rowid, int) and not isinstance(rowid, bool):
            row = self.conn.execute("SELECT route_method FROM inbound WHERE rowid = ?", (rowid,)).fetchone()
            if row is not None and row[0] == "undone":
                return {"status": "undone", "undone": True, "rowid": rowid, "routes": []}
        return dict(cached)

    def submit_pwa_dump(
        self,
        *,
        text: str,
        sender: str = DEFAULT_PWA_SENDER,
        force_credential_reason: Optional[str] = None,
        parent_code: Optional[str] = None,
        owner: Optional[str] = None,
        links: Optional[List[str]] = None,
        prompt_tail_fn: Optional[Callable[[List[Dict[str, Any]]], str]] = None,
        delay_seconds: int = 0,
        idempotency_key: Optional[str] = None,
        idempotency_hash: Optional[str] = None,
        stage_attachments_fn: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        cleanup_attachments_fn: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
        enqueue_business_attachments: bool = False,
        precomputed_routes: Optional[Any] = None,
        context_ref: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Atomically persist inbound + dump item(s) + queued text/attachment legs + client_idempotency in ONE BEGIN IMMEDIATE TX.

        Callers holding a process-wide lock pass precomputed_routes (from run_brain_dump_router) so the
        slow classifier never runs under that lock. A context_ref needs one explicit team ("owner: ..." prefix)
        and no parent_code: the ref and its "Re: ..." line are bound to exactly one new dump.
        """
        clean_ref = validate_context_ref(context_ref)
        idemp_key = validate_idempotency_key(idempotency_key)
        delay_sec = max(0, min(30, int(delay_seconds or 0)))
        link_urls = validate_attached_links(links)
        if len(text) > MAX_INBOUND_DUMP_TEXT:
            raise ValueError(f"inbound text exceeds {MAX_INBOUND_DUMP_TEXT} chars")

        # Fast-path idempotency check BEFORE invoking stateless LLM classifier or staging uploads
        if idemp_key:
            cached_pre = self.lookup_idempotency("/api/dump", idemp_key, idempotency_hash)
            if cached_pre is not None:
                return {**self.dump_replay_response(cached_pre[1]), "_idempotent_replay": True}

        cred_reason = force_credential_reason or credential_like_with_urls(text)
        parent = self.resolve_dump_parent(parent_code, owner, text=text) if (not cred_reason and parent_code is not None) else None
        if not cred_reason:
            prefix_match = PREFIX_RE.match(text)
            if link_urls and parent is None and typed_prefix_owner(prefix_match) is None:
                raise ValueError(f"attached links require a single explicit team (e.g. '{_SAMPLE_OWNER}: ...' or owner selector)")
            if clean_ref and (parent is not None or typed_prefix_owner(prefix_match) is None):
                raise ValueError("context_ref needs one explicit team and no parent_code")
            if parent is not None and not text.strip():
                raise ValueError("empty follow-up")
            self.expire_stale_items()
        else:
            prefix_match = None

        # Run stateless brain-dump classifier outside the SQLite write lock when needed
        needs_router = not cred_reason and parent is None and typed_prefix_owner(prefix_match) is None
        if needs_router and precomputed_routes is None:
            precomputed_routes = run_brain_dump_router(self.brain_dump_router, text)

        now = self.now_fn()
        now_str = iso_utc(now)
        next_at = iso_utc(now + dt.timedelta(seconds=delay_sec)) if delay_sec > 0 else None
        dump_undo_token = secrets.token_hex(16)
        staged_here: List[Dict[str, Any]] = []
        tracked_attachments: List[Dict[str, Any]] = []

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            cached = self._lookup_idempotency_in_tx("/api/dump", idemp_key, idempotency_hash, now=now)
            if cached is not None:
                replay = {**self.dump_replay_response(cached[1]), "_idempotent_replay": True}
                self.conn.execute("COMMIT")
                return replay

            min_row = self.conn.execute("SELECT MIN(rowid) FROM inbound").fetchone()[0]
            rowid = min(0, min_row or 0) - 1

            if cred_reason:
                self.conn.execute(
                    """
                    INSERT INTO inbound(rowid, guid, sender, text, reply_to_guid, is_tapback_yes,
                                        media_path, received_at, status, route_method, route_json, routed_at)
                    VALUES (?, NULL, ?, '[held: potential credential redacted]', NULL, 0, NULL, ?, 'held', 'credential_hold', ?, ?)
                    """,
                    (rowid, sender, now_str, json.dumps({"reason": cred_reason}), now_str),
                )
                self.conn.execute(
                    "INSERT INTO meta(key, value) VALUES ('last_inbound_rowid', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = MAX(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER))",
                    (str(rowid),),
                )
                held_res: Dict[str, Any] = {
                    "rowid": rowid,
                    "duplicate": False,
                    "status": "held",
                    "route_method": "credential_hold",
                    "reason": cred_reason,
                }
                self._record_idempotency_in_tx("/api/dump", idemp_key, idempotency_hash, 200, held_res, now_str)
                self.conn.execute("COMMIT")
                return held_res

            if stage_attachments_fn is not None:
                staged_here = stage_attachments_fn()
            prompt_tail = prompt_tail_fn(staged_here) if (staged_here and prompt_tail_fn is not None) else ""

            self.conn.execute(
                """
                INSERT INTO inbound(rowid, guid, sender, text, reply_to_guid, is_tapback_yes,
                                    media_path, received_at, status, undo_token)
                VALUES (?, NULL, ?, ?, NULL, 0, NULL, ?, 'new', ?)
                """,
                (rowid, sender, text, now_str, dump_undo_token),
            )
            self.conn.execute(
                "INSERT INTO meta(key, value) VALUES ('last_inbound_rowid', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = MAX(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER))",
                (str(rowid),),
            )

            created_dumps: List[Dict[str, Any]] = []
            public_res: Dict[str, Any]
            if parent is not None:
                p_owner = parent["owner"]
                target = parent["target_agent"]
                if p_owner != LOCAL_OWNER and not re.fullmatch(rf"{p_owner}-[a-z0-9][a-z0-9-]{{0,38}}", target):
                    target = None
                iid, code, eff_target = self._create_dump_delivery_in_tx(
                    p_owner, text, rowid, now_str, parent_code=parent["code"].upper(), target_agent=target,
                    links=link_urls, prompt_tail=prompt_tail, next_attempt_at=next_at, undo_token=dump_undo_token,
                )
                created_dumps.append({"id": iid, "code": code, "owner": p_owner, "target_agent": eff_target})
                routes = [{"action": "route", "code": code, "owner": p_owner}]
                self.conn.execute(
                    "UPDATE inbound SET status = 'routed', route_method = 'follow_up', route_json = ?, routed_at = ? WHERE rowid = ?",
                    (json.dumps(routes), now_str, rowid),
                )
                public_res = {
                    "rowid": rowid,
                    "duplicate": False,
                    "status": "routed",
                    "route_method": "follow_up",
                    "routes": routes,
                    "undo_codes": [code],
                    "undo_token": dump_undo_token,
                    "undo_seconds": delay_sec,
                }
            elif typed_prefix_owner(prefix_match) is not None:
                p_owner = typed_prefix_owner(prefix_match)
                body = prefix_match.group(2).strip()
                iid, code, eff_target = self._create_dump_delivery_in_tx(
                    p_owner, body, rowid, now_str, links=link_urls, prompt_tail=prompt_tail,
                    next_attempt_at=next_at, undo_token=dump_undo_token, context_ref=clean_ref,
                )
                created_dumps.append({"id": iid, "code": code, "owner": p_owner, "target_agent": eff_target})
                routes = [{"action": "route", "code": code, "owner": p_owner}]
                self.conn.execute(
                    "UPDATE inbound SET status = 'routed', route_method = 'prefix', route_json = ?, routed_at = ? WHERE rowid = ?",
                    (json.dumps(routes), now_str, rowid),
                )
                public_res = {
                    "rowid": rowid,
                    "duplicate": False,
                    "status": "routed",
                    "route_method": "prefix",
                    "routes": routes,
                    "undo_codes": [code],
                    "undo_token": dump_undo_token,
                    "undo_seconds": delay_sec,
                }
                if clean_ref:
                    public_res["context_ref"] = dict(clean_ref)
            else:
                validated: List[Dict[str, Any]] = []
                pending_confirm: List[Dict[str, Any]] = []
                if isinstance(precomputed_routes, list):
                    for entry in precomputed_routes[:MAX_BRAIN_DUMP_SPLITS]:
                        if not isinstance(entry, dict):
                            continue
                        action = entry.get("action")
                        if action == "reply":
                            c_code = str(entry.get("code") or "").upper()
                            item_row = self._typed_open_item(c_code)
                            if item_row is not None:
                                pending_confirm.append({"action": "confirm_reply", "code": item_row["code"], "owner": item_row["owner"]})
                        elif action == "route":
                            r_owner = router_route_owner(entry)
                            slice_text = str(entry.get("text") or "").strip()
                            if r_owner is not None and slice_text and not credential_like(slice_text):
                                iid, code, eff_target = self._create_dump_delivery_in_tx(
                                    r_owner, slice_text, rowid, now_str, next_attempt_at=next_at, undo_token=dump_undo_token,
                                )
                                created_dumps.append({"id": iid, "code": code, "owner": r_owner, "target_agent": eff_target})
                                validated.append({"action": "route", "code": code, "owner": r_owner})
                routed_codes = [str(v["code"]) for v in validated if v.get("action") == "route" and v.get("code")]
                if validated and not pending_confirm:
                    self.conn.execute(
                        "UPDATE inbound SET status = 'routed', route_method = 'brain_dump_llm', route_json = ?, routed_at = ? WHERE rowid = ?",
                        (json.dumps(validated), now_str, rowid),
                    )
                    public_res = {
                        "rowid": rowid,
                        "duplicate": False,
                        "status": "routed",
                        "route_method": "brain_dump_llm",
                        "routes": validated,
                        "undo_codes": routed_codes,
                        "undo_token": dump_undo_token,
                        "undo_seconds": delay_sec,
                    }
                else:
                    clarify_payload = pending_confirm if pending_confirm else [{"action": "clarify"}]
                    self.conn.execute(
                        "UPDATE inbound SET status = 'needs_clarify', route_method = 'clarify', route_json = ?, routed_at = ? WHERE rowid = ?",
                        (json.dumps(clarify_payload), now_str, rowid),
                    )
                    public_res = {
                        "rowid": rowid,
                        "duplicate": False,
                        "status": "needs_clarify",
                        "route_method": "clarify",
                        "routes": validated,
                        "confirm_required": pending_confirm,
                    }
                    clarify_code = None if validated else self._create_clarify_card_in_tx(rowid, text, now_str)
                    if clarify_code:
                        public_res["clarify_code"] = clarify_code
                    if routed_codes:
                        public_res["undo_codes"] = routed_codes
                        public_res["undo_token"] = dump_undo_token
                        public_res["undo_seconds"] = delay_sec

            if staged_here:
                img_paths = [f["path"] for f in staged_here if f["is_image"]]
                confirmed_rows = [dr for dr in created_dumps if dr["owner"] == owner]
                if len(confirmed_rows) == 1:
                    dr = confirmed_rows[0]
                    if img_paths:
                        self.conn.execute(
                            "UPDATE items SET media_path = ?, media_paths_json = ? WHERE id = ?",
                            (img_paths[0], json.dumps(img_paths), dr["id"]),
                        )
                    if dr["owner"] != LOCAL_OWNER and enqueue_business_attachments:
                        tracked_attachments = self._enqueue_attachment_deliveries_in_tx(
                            dr["id"], dr["owner"], dr["target_agent"], staged_here,
                            now_str=now_str, next_attempt_at=next_at,
                        )
                public_res["attachments"] = [f["name"] for f in staged_here]
            if delay_sec > 0:
                public_res["delay_seconds"] = delay_sec
            if link_urls:
                public_res["links"] = link_urls

            # Commit inbound + dump items + queued text & attachment legs + client_idempotency ATOMICALLY BEFORE any drain!
            self._record_idempotency_in_tx("/api/dump", idemp_key, idempotency_hash, 200, public_res, now_str)
            self.conn.execute("COMMIT")
        except Exception:
            if staged_here and cleanup_attachments_fn is not None:
                cleanup_attachments_fn(staged_here)
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

        out = dict(public_res)
        if tracked_attachments:
            out["_tracked_attachments"] = tracked_attachments
        return out

    def _mark_inbound_routed(self, rowid: int, method: str, routes: List[Dict[str, Any]], now_str: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE inbound SET status = 'routed', route_method = ?, route_json = ?, routed_at = ? WHERE rowid = ?",
                (method, json.dumps(routes), now_str, rowid),
            )

    def prune_old_dumps(self, retention_days: int = DUMP_RETENTION_DAYS) -> int:
        """Redact old thought-dump bodies, queued/delivered prompt copies, inbound text, and expired uploads."""
        now_dt = self.now_fn()
        cutoff_dt = now_dt - dt.timedelta(days=max(1, int(retention_days)))
        cutoff = iso_utc(cutoff_dt)
        uploads_root = (self.db_path.parent / "uploads").resolve() if self.db_path else None

        expired_rows = self.conn.execute(
            """
            SELECT id, trigger_rowid, media_path, media_paths_json
            FROM items
            WHERE kind = 'dump' AND created_at < ?
            """,
            (cutoff,),
        ).fetchall()
        expired_item_ids = [int(r["id"]) for r in expired_rows]
        expired_rowids = [int(r["trigger_rowid"]) for r in expired_rows if r["trigger_rowid"] is not None]

        # Collect upload paths from expired items and attachment_deliveries
        paths_to_unlink: set[str] = set()
        for r in expired_rows:
            if r["media_path"]:
                paths_to_unlink.add(str(r["media_path"]))
            try:
                for p in json.loads(r["media_paths_json"] or "[]"):
                    if isinstance(p, str) and p:
                        paths_to_unlink.add(p)
            except (ValueError, TypeError):
                pass
        if expired_item_ids:
            ph = ",".join("?" for _ in expired_item_ids)
            att_rows = self.conn.execute(
                f"SELECT file_path FROM attachment_deliveries WHERE item_id IN ({ph})",
                expired_item_ids,
            ).fetchall()
            for ar in att_rows:
                if ar["file_path"] and ar["file_path"] != "[expired past retention]":
                    paths_to_unlink.add(str(ar["file_path"]))

        if uploads_root is not None and uploads_root.is_dir():
            for raw_p in paths_to_unlink:
                try:
                    cand = Path(raw_p)
                    if cand.is_symlink():
                        continue
                    resolved = cand.resolve(strict=True)
                    if uploads_root in resolved.parents and resolved.is_file():
                        resolved.unlink(missing_ok=True)
                        parent = resolved.parent
                        if parent != uploads_root and uploads_root in parent.parents:
                            try:
                                parent.rmdir()
                            except OSError:
                                pass
                except OSError:
                    pass
            # Also sweep orphaned upload files whose mtime is older than retention cutoff
            cutoff_epoch = cutoff_dt.timestamp()
            try:
                for batch in list(uploads_root.iterdir()):
                    if batch.is_symlink() or not batch.is_dir():
                        continue
                    for child in list(batch.iterdir()):
                        if child.is_symlink() or not child.is_file():
                            continue
                        try:
                            if child.stat().st_mtime < cutoff_epoch:
                                child.unlink(missing_ok=True)
                        except OSError:
                            pass
                    try:
                        batch.rmdir()
                    except OSError:
                        pass
            except OSError:
                pass

        with self.conn:
            cur = self.conn.execute(
                """
                UPDATE items
                SET subject = '[expired past retention]', body = '[expired past retention]',
                    context = '', media_path = NULL, media_paths_json = '[]', links_json = '[]'
                WHERE kind = 'dump' AND created_at < ?
                  AND (subject != '[expired past retention]' OR body != '[expired past retention]'
                       OR media_path IS NOT NULL OR media_paths_json != '[]' OR links_json != '[]')
                """,
                (cutoff,),
            )
            self.conn.execute(
                """
                UPDATE inbound SET text = '[expired past retention]', media_path = NULL
                WHERE received_at < ? AND (text != '[expired past retention]' OR media_path IS NOT NULL)
                """,
                (cutoff,),
            )
            self._redact_expired_clarify_previews_in_tx()
            if expired_item_ids:
                ph = ",".join("?" for _ in expired_item_ids)
                self.conn.execute(
                    f"""
                    UPDATE deliveries
                    SET prompt_text = '[expired past retention]',
                        status = CASE WHEN status IN ('queued', 'held') THEN 'failed' ELSE status END,
                        last_error = CASE WHEN status IN ('queued', 'held') THEN 'expired past retention' ELSE last_error END,
                        next_attempt_at = CASE WHEN status IN ('queued', 'held') THEN NULL ELSE next_attempt_at END
                    WHERE item_id IN ({ph})
                      AND (prompt_text != '[expired past retention]' OR status IN ('queued', 'held'))
                    """,
                    expired_item_ids,
                )
                self.conn.execute(
                    f"""
                    UPDATE attachment_deliveries
                    SET file_path = '[expired past retention]',
                        status = CASE WHEN status = 'queued' THEN 'failed' ELSE status END,
                        last_error = CASE WHEN status = 'queued' THEN 'expired past retention' ELSE last_error END
                    WHERE item_id IN ({ph})
                      AND (file_path != '[expired past retention]' OR status = 'queued')
                    """,
                    expired_item_ids,
                )
            if expired_rowids:
                ph = ",".join("?" for _ in expired_rowids)
                self.conn.execute(
                    f"""
                    UPDATE deliveries
                    SET prompt_text = '[expired past retention]',
                        status = CASE WHEN status IN ('queued', 'held') THEN 'failed' ELSE status END,
                        last_error = CASE WHEN status IN ('queued', 'held') THEN 'expired past retention' ELSE last_error END,
                        next_attempt_at = CASE WHEN status IN ('queued', 'held') THEN NULL ELSE next_attempt_at END
                    WHERE inbound_rowid IN ({ph})
                      AND (prompt_text != '[expired past retention]' OR status IN ('queued', 'held'))
                    """,
                    expired_rowids,
                )
            return cur.rowcount

    # ---- Drain queues (deliveries -> hc orchestrators)

    @staticmethod
    def _chunk_delivery_group(group: List[sqlite3.Row], max_chars: int = MAX_GATE_PROMPT_CHARS) -> List[List[sqlite3.Row]]:
        """Split a coalesced group into batches each fitting within the business gate prompt limit."""
        chunks: List[List[sqlite3.Row]] = []
        current: List[sqlite3.Row] = []
        overhead = 180
        cur_len = overhead
        for row in group:
            item_len = len(sanitize_gate_prompt(row["prompt_text"], max_chars=max_chars)) + 8
            if current and (cur_len + item_len) > max_chars:
                chunks.append(current)
                current = [row]
                cur_len = overhead + item_len
            else:
                current.append(row)
                cur_len += item_len
        if current:
            chunks.append(current)
        return chunks

    @staticmethod
    def is_stale_sending_row(
        status: Any,
        claimed_at: Any,
        created_at: Any,
        *,
        now: dt.datetime,
        stale_seconds: int = SENDING_STALE_SEC,
    ) -> bool:
        """True when a delivery row is stuck in 'sending' for >= stale_seconds (never True for fresh in-flight sends)."""
        if str(status or "") != "sending":
            return False
        ref_raw = str(claimed_at or "").strip() or str(created_at or "").strip()
        if not ref_raw:
            return True
        try:
            ref_dt = parse_iso(ref_raw)
        except ValueError:
            return True
        return (utc_now(now) - ref_dt).total_seconds() >= max(1, int(stale_seconds))

    def _reclaim_stale_sending_in_tx(
        self,
        now: dt.datetime,
        *,
        stale_seconds: int = SENDING_STALE_SEC,
    ) -> int:
        held = 0
        rows = self.conn.execute(
            "SELECT id, claim_token, claimed_at, created_at FROM deliveries WHERE status = 'sending' ORDER BY id ASC"
        ).fetchall()
        for row in rows:
            if not self.is_stale_sending_row("sending", row["claimed_at"], row["created_at"], now=now, stale_seconds=stale_seconds):
                continue
            cur = self.conn.execute(
                """
                UPDATE deliveries
                SET status = 'held', claim_token = '', claimed_at = NULL, next_attempt_at = NULL,
                    attempts = attempts + 1, last_error = ?
                WHERE id = ? AND status = 'sending' AND claim_token = ?
                """,
                (STALE_DELIVERY_ERROR, row["id"], row["claim_token"]),
            )
            if cur.rowcount == 1:
                held += 1
        return held

    def _hold_retired_owner_queue_in_tx(self, table: str) -> List[sqlite3.Row]:
        """Stop every queued row of `table` (deliveries or attachment_deliveries) whose workspace is not exactly an
        id of today's config, and every queued row of a card whose own workspace is not. Runs inside the claiming
        transaction, so no sender is ever handed such a row: the row's stored owner and terminal are not proof
        that the workspace still exists (a single-user hc reaches a stored terminal by name). Text is held for
        the operator (Live > Needs you); a file, which has no held state, fails with the same reason."""
        live = sorted(OWNERS)
        ph = ",".join("?" for _ in live)
        rows = self.conn.execute(
            f"""
            SELECT q.id, q.owner, (SELECT code FROM items WHERE id = q.item_id) AS code FROM {table} q
            WHERE q.status = 'queued'
              AND (q.owner NOT IN ({ph})
                   OR EXISTS (SELECT 1 FROM items i WHERE i.id = q.item_id AND i.owner NOT IN ({ph})))
            ORDER BY q.id ASC
            """,
            live + live,
        ).fetchall()
        if table == "deliveries":
            sql = "UPDATE deliveries SET status = 'held', next_attempt_at = NULL, last_error = ? WHERE id = ? AND status = 'queued'"
            params = [(RETIRED_OWNER_QUEUE_ERROR, row["id"]) for row in rows]
        else:
            sql = ("UPDATE attachment_deliveries SET status = 'failed', last_error = ?, updated_at = ? "
                   "WHERE id = ? AND status = 'queued'")
            now_str = iso_utc(self.now_fn())
            params = [(RETIRED_OWNER_QUEUE_ERROR, now_str, row["id"]) for row in rows]
        if params:
            self.conn.executemany(sql, params)
        return rows

    def reclaim_stale_sending_deliveries(self, *, stale_seconds: int = SENDING_STALE_SEC) -> Dict[str, int]:
        """Hold stale sends for operator reconciliation."""
        now = self.now_fn()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            held = self._reclaim_stale_sending_in_tx(now, stale_seconds=stale_seconds)
            self.conn.execute("COMMIT")
            return {"requeued": 0, "held": held, "failed": 0}
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def _scheduled_wake_transport(self) -> Any:
        """A scheduled wake always takes the same-UID local path with the foreground-process proof, also on a
        multi-user install whose replies go through the business gate."""
        transport = self.transport
        if isinstance(transport, HCTransport) and not (transport.single_user and transport.verify_local_proc):
            transport = copy.copy(transport)
            transport.single_user = True
            transport.verify_local_proc = True
        return transport

    @staticmethod
    def scheduled_wake_config_fn() -> Dict[str, Any]:
        """The Steer config a scheduled wake's Playbook is re-checked against at dispatch."""
        return steer_config.get_config()

    @staticmethod
    def _delivery_age_sec(row: sqlite3.Row, now: dt.datetime) -> float:
        try:
            created_dt = dt.datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
            return max(0.0, (now - created_dt).total_seconds())
        except Exception:
            return 0.0

    def _claim_scheduled_wake_turn(self, delivery_id: int, counts: Dict[str, int]
                                   ) -> Optional[Tuple[dt.datetime, List[sqlite3.Row], float, Dict[int, str]]]:
        """Check and claim one queued wake at its own turn to send, in one write transaction. The clock is read
        once the write lock is held, so time spent waiting for the lock counts against the slot's deadline, and
        that one reading serves the due check, the slot check and the claim. Returns (now, chunk, age, claim
        tokens), or None when it was withdrawn, is not due yet (another drain deferred it), can't be told now
        (left queued; counted deferred) or is no longer queued."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            now = self.now_fn()
            row = self.conn.execute(
                "SELECT *, NULL AS code FROM deliveries WHERE id = ? AND status = 'queued' AND item_id IS NULL",
                (delivery_id,),
            ).fetchone()
            verdict = None
            if row is not None and row["next_attempt_at"] is not None and row["next_attempt_at"] > iso_utc(now):
                counts["deferred"] += 1  # a concurrent drain backed it off (busy): wait for its retry time
            elif row is not None and is_scheduled_wake_row(row):
                verdict = dispatch_scheduled_wake(self.conn, row, now.timestamp(), self.scheduled_wake_config_fn)
                if verdict is None:
                    counts["deferred"] += 1
            claim_tokens = {}
            if verdict:
                claim_tokens = {int(row["id"]): secrets.token_hex(12)}
                cur = self.conn.execute(
                    "UPDATE deliveries SET status = 'sending', claimed_at = ?, claim_token = ? "
                    "WHERE id = ? AND status = 'queued' AND (next_attempt_at IS NULL OR next_attempt_at <= ?)",
                    (iso_utc(now), claim_tokens[int(row["id"])], int(row["id"]), iso_utc(now)),
                )
                if cur.rowcount != 1:
                    raise RuntimeError("scheduled wake changed while claiming")
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        if not verdict:
            return None
        return now, [row], self._delivery_age_sec(row, now), claim_tokens

    def drain_deliveries(self, *, on_failure: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, int]:
        counts = {"delivered": 0, "deferred": 0, "held": 0, "uncertain": 0}
        # Up to 5 bounded passes so ordered multi-part continuations unlock and send back-to-back
        # once their predecessor delivers, while any busy/uncertain/failed predecessor halts all successors.
        for _pass in range(5):
            now = self.now_fn()
            now_str = iso_utc(now)
            delivered_ids: List[int] = []

            # claim_tokens None marks a scheduled wake still to be checked and claimed at its own turn.
            claimed_groups: List[Tuple[str, str, List[sqlite3.Row], float, Optional[Dict[int, str]]]] = []
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                if _pass == 0:
                    counts["held"] += self._reclaim_stale_sending_in_tx(now)
                retired = self._hold_retired_owner_queue_in_tx("deliveries")
                counts["held"] += len(retired)
                retired_failures = [
                    {"code": row["code"], "owner": row["owner"], "status": "held",
                     "reason": delivery_reason(RETIRED_OWNER_QUEUE_ERROR)}
                    for row in retired
                ]
                rows = self.conn.execute(
                    f"""
                    SELECT *, (SELECT code FROM items WHERE id = deliveries.item_id) AS code FROM deliveries
                    WHERE status = 'queued' AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                      AND (
                          deliveries.after_delivery_id IS NULL
                          OR EXISTS (
                              SELECT 1 FROM deliveries prev
                              WHERE prev.id = deliveries.after_delivery_id
                                AND prev.status = 'delivered'
                          )
                      )
                      AND (
                          item_id IS NULL
                          OR decision_id IS NULL
                          OR continue_after_reopen = 1
                          OR EXISTS (
                              SELECT 1 FROM items i
                              WHERE i.id = deliveries.item_id
                                AND i.status != 'open'
                                AND (
                                    i.decision_id = deliveries.decision_id
                                    OR EXISTS (
                                        SELECT 1 FROM meta m
                                        WHERE m.key = {code_meta_key_sql('fix_resend:', 'i.code')}
                                          AND m.value LIKE '%"decision_id": "' || deliveries.decision_id || '"%'
                                    )
                                )
                          )
                      )
                    ORDER BY id ASC
                    """,
                    (now_str,),
                ).fetchall()
                groups: Dict[Tuple[str, str], List[sqlite3.Row]] = {}
                for row in rows:
                    groups.setdefault((row["owner"], row["target_agent"]), []).append(row)

                for (owner, target_agent), group in groups.items():
                    oldest_age_sec = max(self._delivery_age_sec(row, now) for row in group)

                    if oldest_age_sec < BURST_COALESCE_CAP_SECONDS:
                        pending_peer = self.conn.execute(
                            """
                            SELECT next_attempt_at FROM deliveries
                            WHERE status = 'queued' AND owner = ? AND target_agent = ? AND next_attempt_at > ?
                            ORDER BY next_attempt_at DESC LIMIT 1
                            """,
                            (owner, target_agent, now_str),
                        ).fetchone()
                        if pending_peer is not None:
                            counts["deferred"] += len(group)
                            continue

                    # A scheduled wake is never batched into a reply bundle: it goes alone, after the replies.
                    # It is not claimed here: it is checked and claimed with a fresh clock at its own turn to send.
                    replies = [row for row in group if not is_scheduled_wake_row(row)]
                    wake_turns = [(owner, target_agent, [row], 0.0, None) for row in group if is_scheduled_wake_row(row)]
                    for chunk in self._chunk_delivery_group(replies):
                        claim_tokens = {row["id"]: secrets.token_hex(12) for row in chunk}
                        cur = self.conn.executemany(
                            "UPDATE deliveries SET status = 'sending', claimed_at = ?, claim_token = ? "
                            "WHERE id = ? AND status = 'queued'",
                            ((now_str, token, did) for did, token in claim_tokens.items()),
                        )
                        if cur.rowcount != len(chunk):
                            raise RuntimeError("delivery group changed while claiming")
                        # The working-agent rule reads the age of what this prompt carries, never a peer's.
                        chunk_age_sec = max(self._delivery_age_sec(row, now) for row in chunk)
                        claimed_groups.append((owner, target_agent, chunk, chunk_age_sec, claim_tokens))
                    claimed_groups.extend(wake_turns)
                self.conn.execute("COMMIT")
            except Exception:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

            if on_failure is not None:
                for failure in retired_failures:
                    on_failure(failure)
            if not claimed_groups:
                break

            for owner, target_agent, chunk, oldest_age_sec, claim_tokens in claimed_groups:
                if claim_tokens is None:
                    # A wake's turn comes after earlier transports finished: check and claim it under the write
                    # lock with a clock read there, so a slot that closed (or a Playbook removed or reassigned)
                    # meanwhile, or a backoff another drain set, is respected.
                    claimed = self._claim_scheduled_wake_turn(int(chunk[0]["id"]), counts)
                    if claimed is None:
                        continue
                    now, chunk, oldest_age_sec, claim_tokens = claimed
                    now_str = iso_utc(now)
                next_try = iso_utc(now + dt.timedelta(seconds=RETRY_BACKOFF_SECONDS))
                if len(chunk) == 1:
                    prompt_text = sanitize_gate_prompt(chunk[0]["prompt_text"])
                else:
                    numbered = "\n\n".join(
                        f"{idx}. {sanitize_gate_prompt(r['prompt_text'])}" for idx, r in enumerate(chunk, 1)
                    )
                    prompt_text = sanitize_gate_prompt(
                        f"{OWNER_NAME} sent {len(chunk)} batched replies via Steer:\n\n"
                        f"{numbered}\n\n"
                        "Handle each item cleanly in one pass; send follow-up Steer cards with parent_code where needed."
                    )
                transport = (self._scheduled_wake_transport() if len(chunk) == 1 and is_scheduled_wake_row(chunk[0])
                             else self.transport)
                if getattr(transport, "accepts_age", False):
                    status, detail = transport.deliver(
                        owner, target_agent, prompt_text, oldest_age_sec=oldest_age_sec
                    )
                else:
                    status, detail = transport.deliver(owner, target_agent, prompt_text)
                failures = []
                with self.conn:
                    for row in chunk:
                        attempts = row["attempts"] + (status != "busy")
                        if status in ("delivered", "uncertain"):
                            result = status
                        elif status == "busy" or attempts < MAX_DELIVERY_ATTEMPTS:
                            result = "queued"
                        else:
                            result = "held"
                        cur = self.conn.execute(
                            """
                            UPDATE deliveries
                            SET status = ?, claim_token = '', claimed_at = NULL, attempts = ?, last_error = ?,
                                next_attempt_at = ?, delivered_at = COALESCE(?, delivered_at)
                            WHERE id = ? AND status = 'sending' AND claim_token = ?
                            """,
                            (
                                result, attempts, None if result == "delivered" else detail[:300],
                                next_try if result == "queued" else None, now_str if result == "delivered" else None,
                                row["id"], claim_tokens[row["id"]],
                            ),
                        )
                        if cur.rowcount != 1:
                            continue
                        counts["deferred" if result == "queued" else result] += 1
                        if result != "delivered":
                            failures.append({"code": row["code"], "owner": owner, "status": result,
                                             "reason": delivery_reason(detail)})
                        if result == "delivered":
                            delivered_ids.append(int(row["id"]))
                            if row["item_id"] is not None:
                                # A decision can have several legs (Fix & resend: team + platform tools). The item
                                # counts as delivered, and its receipt as proven, only once every leg has delivered.
                                if row["decision_id"]:
                                    self.conn.execute(
                                        """
                                        UPDATE items SET status = 'delivered'
                                        WHERE id = ? AND status = 'answered' AND decision_id = ?
                                          AND NOT EXISTS (
                                              SELECT 1 FROM deliveries leg
                                              WHERE leg.item_id = ? AND leg.decision_id = ? AND leg.status != 'delivered'
                                          )
                                        """,
                                        (row["item_id"], row["decision_id"], row["item_id"], row["decision_id"]),
                                    )
                                else:
                                    # An unbound row (a status nudge) can only complete an item with no decision;
                                    # it must never finish a decision whose own legs are still pending.
                                    self.conn.execute(
                                        """
                                        UPDATE items SET status = 'delivered'
                                        WHERE id = ? AND status = 'answered' AND decision_id IS NULL
                                          AND NOT EXISTS (
                                              SELECT 1 FROM deliveries leg
                                              WHERE leg.item_id = ? AND leg.decision_id IS NULL
                                                AND leg.status IN ('queued', 'sending', 'uncertain')
                                          )
                                        """,
                                        (row["item_id"], row["item_id"]),
                                    )
                if on_failure is not None:
                    for failure in failures:
                        on_failure(failure)
            if not delivered_ids:
                break
            ph = ",".join("?" for _ in delivered_ids)
            has_unlocked = self.conn.execute(
                f"SELECT 1 FROM deliveries WHERE status = 'queued' AND after_delivery_id IN ({ph}) LIMIT 1",
                delivered_ids,
            ).fetchone()
            if has_unlocked is None:
                break
        return counts

    # ---- Stuck deliveries (Live > Needs you): Retry / Dismiss with a short Undo window

    def _stuck_delivery_row(self, delivery_id: int, *, now: Optional[dt.datetime] = None) -> sqlite3.Row:
        row = self.conn.execute(
            "SELECT id, status, prompt_text, next_attempt_at, after_delivery_id, claimed_at, created_at, claim_token, "
            "item_id, decision_id FROM deliveries WHERE id = ?",
            (int(delivery_id),),
        ).fetchone()
        ref_now = now if now is not None else self.now_fn()
        if row is None or (
            row["status"] not in STUCK_DELIVERY_STATUSES
            and not self.is_stale_sending_row(row["status"], row["claimed_at"], row["created_at"], now=ref_now)
        ):
            raise KeyError("no stuck message with that id")
        return row

    def _scheduled_wake_retryable_in_tx(self, row: sqlite3.Row) -> bool:
        """A card delivery is always retryable here. A scheduled wake only while its run receipt still waits on
        it: once a tick settled the run (missed, woken, ambiguous) or a newer slot claimed it, Retry must not
        revive the wake. The drain still re-checks the slot's deadline before it sends."""
        if not is_scheduled_wake_row(row):
            return True
        try:
            return scheduled_wake_waiting_receipt(self.conn, row) is not None
        except Exception:
            return False

    def retry_delivery(self, delivery_id: int) -> Dict[str, Any]:
        """Re-queue one held / failed / stale-sending delivery now with a fresh attempt budget. KeyError when not stuck."""
        now = self.now_fn()
        now_str = iso_utc(now)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._stuck_delivery_row(delivery_id, now=now)
            if row["prompt_text"] == EXPIRED_PROMPT_TEXT:
                raise ValueError("this message expired and can't be resent; dismiss it instead")
            if not self._scheduled_wake_retryable_in_tx(row):
                raise ValueError("this scheduled run is already settled and can't be resent; its next slot runs")
            cur = self.conn.execute(
                "UPDATE deliveries SET status = 'queued', attempts = 0, last_error = NULL, claimed_at = NULL, "
                "claim_token = '', next_attempt_at = ? WHERE id = ? AND status = ? AND claim_token = ?",
                (now_str, int(delivery_id), row["status"], row["claim_token"]),
            )
            if cur.rowcount != 1:
                raise KeyError("no stuck message with that id")
            self.conn.execute("DELETE FROM meta WHERE key = ?", (f"{DELIVERY_DISMISS_META_PREFIX}{int(delivery_id)}",))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {"ok": True, "id": int(delivery_id), "status": "queued"}

    def retry_all_deliveries(self, delivery_ids: Optional[List[int]] = None) -> Dict[str, Any]:
        """Re-queue every current held / failed / stale-sending delivery that still has its text (expired ones stay put).

        With delivery_ids (D496: the rows the operator saw when they tapped Retry all), only those of them that are
        still stuck: a delivery that became stuck after the tap is never resent by it.
        """
        now = self.now_fn()
        now_str = iso_utc(now)
        wanted = None if delivery_ids is None else {int(x) for x in delivery_ids}
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            candidates = [
                row for row in self.conn.execute(
                    "SELECT id, status, claimed_at, created_at, claim_token, item_id, decision_id FROM deliveries "
                    "WHERE status IN ('held', 'failed', 'sending') AND prompt_text != ? ORDER BY id ASC",
                    (EXPIRED_PROMPT_TEXT,),
                ).fetchall()
                if (wanted is None or int(row["id"]) in wanted) and self._scheduled_wake_retryable_in_tx(row)
            ]
            cur = self.conn.executemany(
                "UPDATE deliveries SET status = 'queued', attempts = 0, last_error = NULL, claimed_at = NULL, "
                "claim_token = '', next_attempt_at = ? WHERE id = ? AND status = ? AND claim_token = ?",
                (
                    (now_str, row["id"], row["status"], row["claim_token"])
                    for row in candidates
                    if row["status"] in STUCK_DELIVERY_STATUSES
                    or self.is_stale_sending_row(row["status"], row["claimed_at"], row["created_at"], now=now)
                ),
            )
            count = cur.rowcount
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {"ok": True, "count": count}

    def _collect_dependent_chain_in_tx(self, root_row: sqlite3.Row, claimed: set) -> List[sqlite3.Row]:
        root_id = int(root_row["id"])
        if root_id in claimed:
            return []
        claimed.add(root_id)
        chain: List[sqlite3.Row] = [root_row]
        queue: List[int] = [root_id]
        while queue:
            parent_id = queue.pop(0)
            children = self.conn.execute(
                "SELECT id, status, next_attempt_at, after_delivery_id, claim_token FROM deliveries "
                "WHERE after_delivery_id = ? AND status IN ('queued', 'held', 'failed', 'uncertain') "
                "ORDER BY id ASC",
                (parent_id,),
            ).fetchall()
            for child in children:
                cid = int(child["id"])
                if cid not in claimed:
                    claimed.add(cid)
                    chain.append(child)
                    queue.append(cid)
        return chain

    def _dismiss_deliveries_in_tx(self, rows: List[sqlite3.Row], token: str, now_str: str) -> List[int]:
        root_ids = {int(r["id"]) for r in rows}
        ordered_roots = [r for r in rows if r["after_delivery_id"] not in root_ids] + [
            r for r in rows if r["after_delivery_id"] in root_ids
        ]
        claimed: set = set()
        ids: List[int] = []
        for root in ordered_roots:
            chain = self._collect_dependent_chain_in_tx(root, claimed)
            if not chain:
                continue
            chain_ids = [int(r["id"]) for r in chain]
            for row in chain:
                did = int(row["id"])
                cur = self.conn.execute(
                    "UPDATE deliveries SET status = 'dismissed', claim_token = '', next_attempt_at = NULL "
                    "WHERE id = ? AND status = ? AND claim_token = ?",
                    (did, row["status"], row["claim_token"]),
                )
                if cur.rowcount != 1:
                    raise RuntimeError("delivery chain changed while dismissing")
                self.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (
                        f"{DELIVERY_DISMISS_META_PREFIX}{did}",
                        json.dumps({
                            "token": token,
                            "prev": row["status"],
                            "next_attempt_at": row["next_attempt_at"],
                            "chain_ids": chain_ids,
                            "at": now_str,
                        }),
                    ),
                )
                ids.append(did)
        if ids:
            expires_at = iso_utc(parse_iso(now_str) + dt.timedelta(seconds=DELIVERY_UNDO_GRACE_SECONDS))
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (
                    f"{DELIVERY_DISMISS_BATCH_META_PREFIX}{token}",
                    json.dumps({"ids": ids, "at": now_str, "expires_at": expires_at}),
                ),
            )
        return ids

    def dismiss_delivery(self, delivery_id: int) -> Dict[str, Any]:
        """Set one held / failed / stale-sending delivery (and any dependent multipart successors) aside ('dismissed')."""
        now = self.now_fn()
        now_str = iso_utc(now)
        token = secrets.token_hex(16)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._stuck_delivery_row(delivery_id, now=now)
            ids = self._dismiss_deliveries_in_tx([row], token, now_str)
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {"ok": True, "id": ids[0], "ids": ids, "undo_token": token, "undo_seconds": DELIVERY_UNDO_SECONDS}

    def dismiss_all_deliveries(self) -> Dict[str, Any]:
        """Dismiss every current held / failed / stale-sending delivery (and dependent successors) under one undo_token."""
        now = self.now_fn()
        now_str = iso_utc(now)
        token = secrets.token_hex(16)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            candidates = self.conn.execute(
                "SELECT id, status, next_attempt_at, after_delivery_id, claimed_at, created_at, claim_token FROM deliveries "
                "WHERE status IN ('held', 'failed', 'sending') ORDER BY id ASC"
            ).fetchall()
            rows = [
                r
                for r in candidates
                if r["status"] in STUCK_DELIVERY_STATUSES
                or self.is_stale_sending_row(r["status"], r["claimed_at"], r["created_at"], now=now)
            ]
            ids = self._dismiss_deliveries_in_tx(rows, token, now_str)
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        out: Dict[str, Any] = {"ok": True, "count": len(ids), "ids": ids, "undo_seconds": DELIVERY_UNDO_SECONDS}
        if ids:
            out["undo_token"] = token
        return out

    def undismiss_deliveries(self, delivery_ids: Optional[List[int]], undo_token: str) -> Dict[str, Any]:
        """Restore dismissed deliveries (including any cascaded multipart chain) when the token matches and window is open.

        Resolves the full server-recorded batch from `undo_token` so bulk undo matches bulk dismiss regardless of size.
        KeyError for an unknown id; UndoConflictError (409) for a wrong token, an expired window, or a row
        that is no longer dismissed. All-or-nothing.
        """
        if not isinstance(undo_token, str) or not undo_token.strip():
            raise ValueError("undo_token is required")
        tok = undo_token.strip()
        caller_ids: Optional[List[int]] = None
        if delivery_ids is not None:
            caller_ids = [int(x) for x in delivery_ids]
        now = self.now_fn()
        batch_key = f"{DELIVERY_DISMISS_BATCH_META_PREFIX}{tok}"
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            batch_row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (batch_key,)).fetchone()
            batch_ids: Optional[List[int]] = None
            if batch_row is not None:
                try:
                    binfo = json.loads(batch_row["value"])
                except (TypeError, ValueError):
                    binfo = {}
                raw_batch = binfo.get("ids") if isinstance(binfo, dict) else None
                if not isinstance(raw_batch, list) or not raw_batch or not all(
                    isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in raw_batch
                ):
                    raise UndoConflictError("undo batch record is invalid")
                try:
                    batch_age = (utc_now(now) - parse_iso(str(binfo.get("at") or ""))).total_seconds()
                except ValueError:
                    batch_age = float("inf")
                if batch_age > DELIVERY_UNDO_GRACE_SECONDS:
                    raise UndoConflictError("the undo window has closed")
                batch_ids = list(dict.fromkeys(raw_batch))
                if caller_ids is not None:
                    if not caller_ids:
                        raise ValueError("ids must not be empty")
                    batch_set = set(batch_ids)
                    if any(cid not in batch_set for cid in caller_ids):
                        raise UndoConflictError("undo token does not match")
                seed_ids = batch_ids
            else:
                if caller_ids is None:
                    raise UndoConflictError("undo token does not match")
                if not caller_ids or len(caller_ids) > MAX_STUCK_DELIVERY_BATCH:
                    raise ValueError("ids must list 1 to %d deliveries" % MAX_STUCK_DELIVERY_BATCH)
                seed_ids = list(dict.fromkeys(caller_ids))

            def _load_verified(did: int) -> Dict[str, Any]:
                row = self.conn.execute("SELECT status FROM deliveries WHERE id = ?", (did,)).fetchone()
                if row is None:
                    raise KeyError("no message with that id")
                meta = self.conn.execute(
                    "SELECT value FROM meta WHERE key = ?", (f"{DELIVERY_DISMISS_META_PREFIX}{did}",)
                ).fetchone()
                try:
                    info = json.loads(meta["value"]) if meta is not None else {}
                except (TypeError, ValueError):
                    info = {}
                if row["status"] != "dismissed" or not isinstance(info, dict):
                    raise UndoConflictError("that message is no longer dismissed")
                if not secrets.compare_digest(str(info.get("token") or ""), tok):
                    raise UndoConflictError("undo token does not match")
                try:
                    age = (utc_now(now) - parse_iso(str(info.get("at") or ""))).total_seconds()
                except ValueError:
                    age = float("inf")
                if age > DELIVERY_UNDO_GRACE_SECONDS:
                    raise UndoConflictError("the undo window has closed")
                return info

            expanded: List[int] = []
            verified: Dict[int, Dict[str, Any]] = {}
            queue: List[int] = list(seed_ids)
            while queue:
                did = queue.pop(0)
                if did in verified:
                    continue
                info = _load_verified(did)
                verified[did] = info
                expanded.append(did)
                raw_chain = info.get("chain_ids")
                if isinstance(raw_chain, list):
                    for cid in raw_chain:
                        if isinstance(cid, int) and not isinstance(cid, bool) and cid > 0 and cid not in verified:
                            queue.append(cid)
                children = self.conn.execute(
                    "SELECT id FROM deliveries WHERE after_delivery_id = ? AND status = 'dismissed' ORDER BY id ASC",
                    (did,),
                ).fetchall()
                for child in children:
                    cid = int(child["id"])
                    if cid in verified:
                        continue
                    cmeta = self.conn.execute(
                        "SELECT value FROM meta WHERE key = ?", (f"{DELIVERY_DISMISS_META_PREFIX}{cid}",)
                    ).fetchone()
                    try:
                        cinfo = json.loads(cmeta["value"]) if cmeta is not None else {}
                    except (TypeError, ValueError):
                        cinfo = {}
                    if isinstance(cinfo, dict) and secrets.compare_digest(str(cinfo.get("token") or ""), tok):
                        queue.append(cid)

            for did in expanded:
                info = verified[did]
                prev = info.get("prev") if info.get("prev") in CHAIN_DISMISSIBLE_STATUSES else "held"
                if info.get("prev") == "sending":
                    self.conn.execute(
                        "UPDATE deliveries SET status = 'held', claimed_at = NULL, next_attempt_at = NULL, last_error = ? "
                        "WHERE id = ? AND status = 'dismissed'",
                        (STALE_DELIVERY_ERROR, did),
                    )
                elif "next_attempt_at" in info:
                    self.conn.execute(
                        "UPDATE deliveries SET status = ?, next_attempt_at = ? WHERE id = ? AND status = 'dismissed'",
                        (prev, info["next_attempt_at"], did),
                    )
                else:
                    self.conn.execute(
                        "UPDATE deliveries SET status = ? WHERE id = ? AND status = 'dismissed'",
                        (prev, did),
                    )
                self.conn.execute("DELETE FROM meta WHERE key = ?", (f"{DELIVERY_DISMISS_META_PREFIX}{did}",))
            if batch_row is not None:
                self.conn.execute("DELETE FROM meta WHERE key = ?", (batch_key,))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {"ok": True, "ids": expanded, "restored": len(expanded)}

    # ---- Balance Deck feedback (HS94 / D118 Slice 1)

    def record_balance_vote(self, *, card_id: str, vote: str, reason: str = "", note: str = "", pillar: str = "family") -> int:
        """Store one already-validated Balance Deck vote; returns the row id. Callers validate input.

        Free text is screened here too, so no caller can store a credential: a refusal writes no row
        (the card stays unhidden) and its message never echoes the text.
        """
        if vote not in ("up", "down"):
            raise ValueError("invalid vote")
        if any(credential_like_with_urls(text) for text in (note, reason) if text):
            raise ValueError(BALANCE_NOTE_REFUSED)
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO balance_votes(card_id, vote, reason, note, pillar, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (card_id, vote, reason, note, pillar, iso_utc(self.now_fn())),
            )
        return int(cur.lastrowid)

    def balance_suppressed_ids(self) -> set:
        """Card ids the operator has hidden with a downvote; they never show again on any device."""
        rows = self.conn.execute("SELECT DISTINCT card_id FROM balance_votes WHERE vote = 'down'").fetchall()
        return {str(r["card_id"]) for r in rows}

    def get_queue_zero_mix(self) -> Dict[str, int]:
        """Return validated Queue-Zero Mix weights from meta['queue_zero_mix'], or default 100/0/0."""
        import balance_deck  # lazy: balance_deck imports desk_d
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key = ?",
            (balance_deck.QUEUE_ZERO_MIX_META_KEY,),
        ).fetchone()
        return balance_deck.parse_queue_zero_mix(row["value"] if row else None)

    def set_queue_zero_mix(self, raw: Any) -> Dict[str, int]:
        """Validate and persist Queue-Zero Mix weights into meta['queue_zero_mix']."""
        import balance_deck  # lazy: balance_deck imports desk_d
        clean = balance_deck.validate_queue_zero_mix(raw)
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (balance_deck.QUEUE_ZERO_MIX_META_KEY, json.dumps(clean, separators=(",", ":"))),
            )
        return clean

    def record_feed_vote(
        self, *, item_id: str, kind: str, vote: str, note: str = "",
        reason: str = "", quality_flag: str = "", mute_key: str = "",
    ) -> int:
        """Store a validated feed_items vote or seen mark; returns row id."""
        import balance_deck  # lazy: balance_deck imports desk_d
        if not isinstance(item_id, str) or not balance_deck.FEED_ITEM_ID_RE.fullmatch(item_id):
            raise ValueError("invalid item_id")
        if kind not in balance_deck.FEED_ITEM_KINDS:
            raise ValueError("invalid kind")
        if vote not in balance_deck.FEED_VOTE_VALUES:
            raise ValueError("invalid vote")
        if not isinstance(note, str) or len(note) > balance_deck.FEED_NOTE_MAX:
            raise ValueError("invalid note")
        if reason and reason not in balance_deck.FEED_REASONS:
            raise ValueError("invalid reason")
        if quality_flag and quality_flag not in balance_deck.FEED_QUALITY_FLAGS:
            raise ValueError("invalid quality_flag")
        if (
            (vote != "down" and (note or reason or quality_flag or mute_key))
            or (quality_flag and (note or reason))
            or (reason == "other" and not note)
            or (note and reason not in ("", "other"))
            or bool(mute_key) != (reason == "hide")
        ):
            raise ValueError("invalid feedback for vote")
        if note and credential_like_with_urls(note):
            raise ValueError(BALANCE_NOTE_REFUSED)
        with self.conn:
            cur = self.conn.execute(
                """INSERT INTO feed_votes(item_id, kind, vote, note, reason, quality_flag, mute_key, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (item_id, kind, vote, note, reason, quality_flag, mute_key, iso_utc(self.now_fn())),
            )
        return int(cur.lastrowid)

    def feed_vote_summary(self) -> Dict[str, Dict[str, Any]]:
        """Map item IDs to their latest vote and whether they have been seen."""
        import balance_deck  # lazy: balance_deck imports desk_d
        try:
            return balance_deck.feed_vote_summary(self.conn)
        except sqlite3.Error:
            return {}

    def status_summary(self) -> Dict[str, Any]:
        last_row = self.conn.execute("SELECT value FROM meta WHERE key = 'last_inbound_rowid'").fetchone()
        return {
            "schema_version": SCHEMA_VERSION,
            "db": str(self.db_path),
            "last_inbound_rowid": int(last_row["value"]) if last_row else 0,
            "open_items": self.conn.execute("SELECT COUNT(*) FROM items WHERE status = 'open'").fetchone()[0],
            "queued_deliveries": self.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'queued'").fetchone()[0],
            "held_deliveries": self.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'held'").fetchone()[0],
        }


def evening_push_stats(
    conn: sqlite3.Connection,
    *,
    days: int = 7,
    now_ts: Optional[float] = None,
    start_hour: Optional[int] = None,
    end_hour: Optional[int] = None,
    tz_name: Optional[str] = None,
) -> Dict[str, Any]:
    """HS327 read-only "Evenings back" audit over the last `days` days of push_deliveries + items. Never writes.

    Counts notification events (distinct event_key), not devices: one card buzzing two phones is one push.
    - evening_pushes: events that buzzed a phone ('pushed') at a local hour inside the quiet window.
    - evening_fyi_pushes: the subset that were plain FYI notices (what quiet hours exists to stop).
    - quiet_held: FYI events quiet hours kept off the phone ('quiet_held' on every device).
    - total_pushes: every event that buzzed a phone in the range, for scale.
    The window defaults to the stored FYI quiet-hours preference; arguments override it. Workspace is the card's
    owner ('unknown' once the card row is gone). push_deliveries keeps 7 days, so days > 7 under-counts.
    """
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90:
        raise ValueError("days must be an integer 1-90")
    try:
        meta = conn.execute("SELECT value FROM meta WHERE key = ?", (FYI_QUIET_META_KEY,)).fetchone()
    except sqlite3.Error:
        meta = None
    prefs = steer_config.load_fyi_quiet_hours(meta[0] if meta is not None else None)
    override = {k: v for k, v in (("start_hour", start_hour), ("end_hour", end_hour), ("timezone", tz_name)) if v is not None}
    window = steer_config.resolve_fyi_quiet_hours(override, {k: prefs[k] for k in ("start_hour", "end_hour", "timezone")})
    tz = ZoneInfo(window["timezone"])
    now = dt.datetime.now(dt.timezone.utc).timestamp() if now_ts is None else float(now_ts)
    since = now - days * 86400.0
    try:
        rows = conn.execute(
            """
            SELECT d.event_key, d.state, COALESCE(d.pushed_at, d.created_at),
                   i.kind, i.urgency, i.options_json, i.alert_key, i.owner
            FROM push_deliveries d
            LEFT JOIN items i ON i.code = d.code
            WHERE d.state IN ('pushed', 'quiet_held') AND COALESCE(d.pushed_at, d.created_at) BETWEEN ? AND ?
            """,
            (since, now),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    # One record per event: pushed if any device buzzed (at its earliest push), held only if no device did.
    events: Dict[str, Dict[str, Any]] = {}
    for evk, state, ts, kind, urgency, options_json, alert_key, owner in rows:
        ev = events.setdefault(evk, {"pushed_at": None, "held": False})
        if state == "pushed":
            ev["pushed_at"] = ts if ev["pushed_at"] is None else min(ev["pushed_at"], ts)
        else:
            ev["held"] = True
        try:
            options = json.loads(options_json or "[]")
        except (TypeError, ValueError):
            options = ["?"]
        ev["fyi"] = kind is not None and steer_config.is_plain_fyi(kind, options, urgency, alert_key)
        ev["owner"] = str(owner or "unknown")
    totals = {"evening_pushes": 0, "evening_fyi_pushes": 0, "quiet_held": 0}
    by_workspace: Dict[str, Dict[str, int]] = {}
    total_pushes = 0
    for ev in events.values():
        bucket = by_workspace.setdefault(ev["owner"], dict.fromkeys(totals, 0))
        hits = []
        if ev["pushed_at"] is not None:
            total_pushes += 1
            local_hour = dt.datetime.fromtimestamp(ev["pushed_at"], tz).hour
            if steer_config.in_quiet_window(local_hour, window["start_hour"], window["end_hour"]):
                hits.append("evening_pushes")
                if ev["fyi"]:
                    hits.append("evening_fyi_pushes")
        elif ev["held"]:
            hits.append("quiet_held")
        for key in hits:
            totals[key] += 1
            bucket[key] += 1
    return {
        "days": days,
        "since": iso_utc(dt.datetime.fromtimestamp(since, dt.timezone.utc)),
        "until": iso_utc(dt.datetime.fromtimestamp(now, dt.timezone.utc)),
        "timezone": window["timezone"],
        "start_hour": window["start_hour"],
        "end_hour": window["end_hour"],
        "total_pushes": total_pushes,
        **totals,
        "by_workspace": {k: by_workspace[k] for k in sorted(by_workspace) if any(by_workspace[k].values())},
    }


READ_ONLY_STATS_COMMANDS = ("evening-stats", "balance-deck-stats", "stale-queue-stats")
BALANCE_FRESH_MIN_CARDS = 12
BALANCE_FRESH_MAX_AGE_DAYS = 30


def _stats_days(days: Any) -> int:
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90:
        raise ValueError("days must be an integer 1-90")
    return days


def _iso_ts(value: Any) -> Optional[float]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)).timestamp()


def balance_deck_stats(
    conn: sqlite3.Connection,
    *,
    days: int = 7,
    deck_path: Optional[Path] = None,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """D279 read-only Balance Deck signal for the weekly curator preflight. Never writes.

    - votes_7d / up_7d / down_7d: balance_votes rows by created_at inside the window.
    - hidden_7d: distinct cards downvoted inside the window; hidden_total: every card ever hidden.
    - total_cards / visible_cards: the operator's deck.json (balance-deck.v1) minus hidden cards; 0 when absent.
    - deck_age_days: whole days since the deck's updated_at (else the file's mtime); None without a valid deck.
    needs_curate is False only when nothing was voted, at least 12 cards still show and the deck is under 30 days old.
    """
    import balance_deck  # lazy: balance_deck imports desk_d

    days = _stats_days(days)
    now = dt.datetime.now(dt.timezone.utc).timestamp() if now_ts is None else float(now_ts)
    since = iso_utc(dt.datetime.fromtimestamp(now - days * 86400.0, dt.timezone.utc))
    try:
        up, down, hidden_7d = conn.execute(
            "SELECT COALESCE(SUM(vote = 'up'), 0), COALESCE(SUM(vote = 'down'), 0),"
            " COUNT(DISTINCT CASE WHEN vote = 'down' THEN card_id END)"
            " FROM balance_votes WHERE created_at >= ?",
            (since,),
        ).fetchone()
        hidden_ids = {str(r[0]) for r in conn.execute("SELECT DISTINCT card_id FROM balance_votes WHERE vote = 'down'")}
    except sqlite3.Error:
        up, down, hidden_7d, hidden_ids = 0, 0, 0, set()
    total = visible = 0
    age_days: Optional[int] = None
    if deck_path is not None:
        path = Path(deck_path)
        raw = balance_deck.read_private_json(path, balance_deck.BALANCE_DECK_MAX_BYTES)
        catalog = balance_deck.parse_balance_catalog(raw)
        if catalog is not None:
            total = len(catalog["cards"])
            visible = sum(1 for c in catalog["cards"] if c["id"] not in hidden_ids)
            stamp = _iso_ts(raw.get("updated_at"))
            if stamp is None:
                try:
                    stamp = os.lstat(path).st_mtime
                except OSError:
                    stamp = None
            if stamp is not None:
                age_days = max(0, int((now - stamp) // 86400))
    votes = int(up) + int(down)
    fresh = (
        votes == 0
        and visible >= BALANCE_FRESH_MIN_CARDS
        and age_days is not None
        and age_days < BALANCE_FRESH_MAX_AGE_DAYS
    )
    return {
        "days": days,
        "since": since,
        "votes_7d": votes,
        "up_7d": int(up),
        "down_7d": int(down),
        "hidden_7d": int(hidden_7d),
        "hidden_total": len(hidden_ids),
        "total_cards": total,
        "visible_cards": visible,
        "deck_age_days": age_days,
        "needs_curate": not fresh,
    }


STALE_QUEUE_ITEM_LIMIT = 50


def stale_queue_stats(
    conn: sqlite3.Connection,
    *,
    days: int = 7,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """D279 read-only stale-queue signal for the weekly sweep preflight. Never writes.

    Counts cards nobody has touched for `days` days (updated_at, else created_at):
    - open: open cards on the deck (parked My Actions included, flagged `parked`).
    - snoozed: open cards snoozed past now.
    - waiting: answered cards whose agent ack is still not done (and not dismissed), by the ack's last update.
    Living Alert cards are left to their incident watchers and never counted. `items` lists the oldest first,
    capped at 50; subjects are trimmed to 80 characters.
    """
    days = _stats_days(days)
    now = dt.datetime.now(dt.timezone.utc).timestamp() if now_ts is None else float(now_ts)
    now_iso = iso_utc(dt.datetime.fromtimestamp(now, dt.timezone.utc))
    cutoff = iso_utc(dt.datetime.fromtimestamp(now - days * 86400.0, dt.timezone.utc))
    try:
        rows = conn.execute(
            f"""
            SELECT code, owner, kind, SUBSTR(subject, 1, 80), touched,
                   CASE WHEN snoozed_until IS NOT NULL AND snoozed_until > ? THEN 'snoozed' ELSE 'open' END,
                   EXISTS (SELECT 1 FROM meta m WHERE m.key = {code_meta_key_sql('parked_action:', 'o.code')})
            FROM (SELECT *, COALESCE(updated_at, created_at) AS touched FROM items
                  WHERE status = 'open' AND alert_key IS NULL) o
            WHERE touched <= ?
            UNION ALL
            SELECT i.code, i.owner, i.kind, SUBSTR(i.subject, 1, 80),
                   COALESCE(json_extract(m.value, '$.at'), i.updated_at, i.resolved_at, i.created_at) AS touched,
                   'waiting', 0
            FROM items i
            JOIN meta m ON m.key = {code_meta_key_sql('waiting_ack:', 'i.code')}
            WHERE i.status IN ('answered', 'delivered') AND i.folded_into IS NULL AND i.alert_key IS NULL
              AND json_valid(m.value) AND COALESCE(json_extract(m.value, '$.done'), 0) = 0
              AND NOT EXISTS (SELECT 1 FROM meta d WHERE d.key IN
                    ({code_meta_key_sql('dismissed_waiting:', 'i.code')}, {code_meta_key_sql('waiting_closed_by:', 'i.code')}))
              AND COALESCE(json_extract(m.value, '$.at'), i.updated_at, i.resolved_at, i.created_at) <= ?
            ORDER BY touched ASC
            """,
            (now_iso, cutoff, cutoff),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    by_state = {"open": 0, "snoozed": 0, "waiting": 0}
    by_workspace: Dict[str, int] = {}
    items: List[Dict[str, Any]] = []
    for code, owner, kind, subject, touched, state, parked in rows:
        by_state[state] += 1
        by_workspace[str(owner)] = by_workspace.get(str(owner), 0) + 1
        if len(items) < STALE_QUEUE_ITEM_LIMIT:
            ts = _iso_ts(touched)
            items.append({
                "code": str(code), "owner": str(owner), "kind": str(kind), "state": state,
                "parked": bool(parked), "subject": str(subject or ""),
                "age_days": int((now - ts) // 86400) if ts is not None else None,
            })
    return {
        "days": days,
        "cutoff": cutoff,
        "stale_count": len(rows),
        "by_state": by_state,
        "by_workspace": dict(sorted(by_workspace.items())),
        "items": items,
    }


def build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="desk-d", description="SQLite Desk daemon & CLI")
    p.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite DB path")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_ask = sub.add_parser("ask", help="Create a Desk item on the Decision Deck")
    p_ask.add_argument("--owner", required=True, choices=sorted(OWNERS))
    p_ask.add_argument("--urgency", default="normal", choices=("urgent", "normal", "routine"))
    p_ask.add_argument("--kind", default="question", choices=("question", "approval", "notice"))
    p_ask.add_argument("--subject", default="")
    p_ask.add_argument("--context", default="")
    p_ask.add_argument("--target-agent", default=None)
    p_ask.add_argument("--file", dest="media_paths", action="append", default=[], help="Attach image or video (repeatable)")
    p_ask.add_argument("--option", dest="options", action="append", default=[], help="Option as 'A: Short label' (repeatable)")
    p_ask.add_argument("--project", dest="projects", action="append", default=[], help="Linear/project link as 'Name|https://...' (repeatable)")
    p_ask.add_argument("--link", dest="links", action="append", default=[], help="Issue/PR link as 'Label|https://...' (repeatable)")
    p_ask.add_argument("body")

    p_in = sub.add_parser("ingest-inbound", help="Ingest one inbound message row idempotently")
    p_in.add_argument("--rowid", type=int, required=True)
    p_in.add_argument("--guid", default=None)
    p_in.add_argument("--reply-to-guid", default=None)
    p_in.add_argument("--tapback-yes", action="store_true")
    p_in.add_argument("text")

    p_open = sub.add_parser("open-items", help="List open items (for Morning Paper / Decision Deck)")
    p_open.add_argument("--owner", default=None)

    p_dec = sub.add_parser("decide", help="Resolve an open item (Decision Deck / CLI)")
    p_dec.add_argument("code")
    p_dec.add_argument("decision", choices=("approve", "hold", "steer", "note"))
    p_dec.add_argument("note", nargs="?", default="")

    sub.add_parser("drain", help="Drain queued deliveries to hc orchestrators")
    sub.add_parser("status", help="Show SQLite queue counts and cursor")
    p_ev = sub.add_parser("evening-stats", help="Read-only count of evening phone pushes and quiet-held FYIs")
    p_ev.add_argument("--days", type=int, default=7)
    p_ev.add_argument("--tz", default=None, help="IANA timezone (default: the stored FYI quiet-hours zone)")
    p_ev.add_argument("--start-hour", type=int, default=None)
    p_ev.add_argument("--end-hour", type=int, default=None)
    p_ev.add_argument("--preflight", action="store_true", help="Exit 10 when no evening push rang (0-token skip)")
    p_bd = sub.add_parser("balance-deck-stats", help="Read-only Balance Deck votes and deck freshness")
    p_bd.add_argument("--days", type=int, default=7)
    p_bd.add_argument("--deck", type=Path, default=None, help="deck.json (default: balance-deck/deck.json beside --db)")
    p_bd.add_argument("--preflight", action="store_true", help="Exit 10 when the deck needs no curation")
    p_sq = sub.add_parser("stale-queue-stats", help="Read-only count of open, snoozed and waiting cards untouched N days")
    p_sq.add_argument("--days", type=int, default=7)
    p_sq.add_argument("--preflight", action="store_true", help="Exit 10 when nothing is stale")
    return p


def _read_only_stats_cli(args: argparse.Namespace, collect: Callable[[sqlite3.Connection], Dict[str, Any]],
                         quiet: Callable[[Dict[str, Any]], bool]) -> int:
    """Open the DB strictly read-only (no schema creation, no WAL writes) and print the stats JSON.

    With --preflight the exit code is the 0-token routine gate: 10 when quiet (skip the skill), 0 when there is work.
    """
    db = Path(args.db)
    if not db.is_file():
        print(json.dumps({"error": "database not found"}), file=sys.stderr)
        return 1
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    try:
        res = collect(conn)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    finally:
        conn.close()
    print(json.dumps(res, indent=2))
    return PREFLIGHT_EXIT_QUIET if getattr(args, "preflight", False) and quiet(res) else 0


def _stats_cli(args: argparse.Namespace) -> int:
    if args.cmd == "evening-stats":
        return _read_only_stats_cli(
            args,
            lambda conn: evening_push_stats(
                conn, days=args.days, start_hour=args.start_hour, end_hour=args.end_hour, tz_name=args.tz,
            ),
            lambda res: res["evening_pushes"] == 0,
        )
    if args.cmd == "balance-deck-stats":
        deck = args.deck if args.deck is not None else Path(args.db).parent / "balance-deck" / "deck.json"
        return _read_only_stats_cli(
            args, lambda conn: balance_deck_stats(conn, days=args.days, deck_path=deck), lambda res: not res["needs_curate"],
        )
    return _read_only_stats_cli(
        args, lambda conn: stale_queue_stats(conn, days=args.days), lambda res: res["stale_count"] == 0,
    )


def main(argv: Optional[List[str]] = None) -> int:
    args = build_cli().parse_args(argv)
    if args.cmd in READ_ONLY_STATS_COMMANDS:
        return _stats_cli(args)
    daemon = DeskDaemon(db_path=args.db)
    try:
        if args.cmd == "ask":
            parsed_opts = []
            for raw_o in args.options:
                if ":" in raw_o:
                    k, v = raw_o.split(":", 1)
                    parsed_opts.append({"key": k.strip(), "label": v.strip()})
            parsed_links = []
            for raw_p in args.projects:
                lbl, _, url = raw_p.partition("|")
                if url:
                    parsed_links.append({"label": lbl.strip(), "url": url.strip(), "kind": "project"})
            for raw_l in args.links:
                lbl, _, url = raw_l.partition("|")
                if url:
                    parsed_links.append({"label": lbl.strip(), "url": url.strip(), "kind": "link"})
            res = daemon.create_item(
                owner=args.owner,
                body=args.body,
                context=args.context,
                kind=args.kind,
                urgency=args.urgency,
                subject=args.subject,
                target_agent=args.target_agent,
                media_paths=args.media_paths,
                links=parsed_links,
                options=parsed_opts,
            )
            try:
                import webpush
                res["push"] = webpush.notify_all(
                    daemon.conn,
                    f"{args.owner.title()} · {res['code']}",
                    args.subject or args.body[:140],
                    code=res["code"],
                    urgency=args.urgency,
                )
            except Exception:
                pass
        elif args.cmd == "ingest-inbound":
            res = daemon.ingest_inbound(
                rowid=args.rowid,
                text=args.text,
                guid=args.guid,
                reply_to_guid=args.reply_to_guid,
                is_tapback_yes=args.tapback_yes,
            )
        elif args.cmd == "open-items":
            res = {"items": daemon.open_items(owner=args.owner)}
        elif args.cmd == "decide":
            res = daemon.decide_item(args.code, args.decision, args.note)
        elif args.cmd == "drain":
            res = daemon.drain_deliveries()
        elif args.cmd == "status":
            res = daemon.status_summary()
        else:
            raise AssertionError(args.cmd)
        print(json.dumps(res, indent=2))
        return 0
    finally:
        daemon.close()


if __name__ == "__main__":
    raise SystemExit(main())
