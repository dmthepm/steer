#!/usr/bin/env python3
"""desk-d: Boring SQLite Desk router and outbox/inbox daemon for the Steer agent fleet.

Replaces legacy ad-hoc relay scripts with:
  1. One SQLite WAL database (~/.local/state/desk/desk.db) with idempotent chat.db ROWID cursor.
  2. Deterministic credential hard-hold guard (zero tokens, runs before any routing or LLM call).
  3. Deterministic fast path (0 tokens): exact code replies (including multi-line), inline reply/tapback
     GUID matching, explicit business prefixes, and single-open-item short approvals.
  4. Thin stateless brain-dump router (pluggable callable or CLI command): splits free-form voice/text
     dumps into schema-validated SQLite rows without conversation history or model side effects.
  5. Reliable hc delivery queue (agent-prompt / gate-prompt) that defers cleanly when agents are working.
  6. Urgency split: urgent -> iMessage (imsg), normal/routine -> Morning Paper / Decision Deck (quiet).
"""

from __future__ import annotations

import argparse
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
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, unquote, urlsplit

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import steer_config

_STEER_CFG = steer_config.get_config()
OWNER_NAME = str(_STEER_CFG["owner_name"])
LOCAL_OWNER = str(_STEER_CFG["local_owner"])
DEFAULT_PWA_SENDER = f"{OWNER_NAME.lower()}-pwa"
DUMP_SUBJECT_SENTINEL = f"{OWNER_NAME.lower()}-dump"
WORKSPACE_LABELS: Dict[str, str] = {ws["id"]: ws["label"] for ws in _STEER_CFG["workspaces"]}

SCHEMA_VERSION = "2"
DEFAULT_DB = Path.home() / ".local/state/desk/desk.db"

# ---- Operator theme palettes (canonical source: shared/design-tokens.json; identical built-in fallback)
OPERATOR_THEME_KEYS: Tuple[str, ...] = ("classic", "forest", "kyoto", "paper", "ceramic")
RESOLVED_THEME_KEYS: Tuple[str, ...] = ("classic-dark", "classic-light", "forest", "kyoto", "paper", "ceramic")
THEME_SCHEMES: Tuple[str, ...] = ("dark", "light")
THEME_TOKEN_KEYS: Tuple[str, ...] = (
    "bg", "card", "surface", "border", "ink", "body", "muted", "approve",
    "action", "actionRail", "actionInk", "actionBg", "actionBorder",
)
# WCAG AA+ semantic tokens layered onto every resolved palette by scheme.
THEME_SEMANTIC_TOKENS: Dict[str, Dict[str, str]] = {
    "dark": {"warn": "#E5A95C", "danger": "#F08A7B"},
    "light": {"warn": "#9A5618", "danger": "#B33A2B"},
}
THEME_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
THEME_RGBA_RE = re.compile(r"^rgba\(\d{1,3},\s*\d{1,3},\s*\d{1,3},\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\)$")
_BUILTIN_THEME_PALETTES: Dict[str, Dict[str, str]] = {
    "classic-dark": {
        "scheme": "dark", "bg": "#111110", "card": "#1A1A18", "surface": "#222220", "border": "#2E2E2B",
        "ink": "#F2F1ED", "body": "#D3D2CC", "muted": "#8F8E87", "approve": "#248F88", "action": "#5B93F5",
        "actionRail": "#6EA3FF", "actionInk": "#9EC2FF", "actionBg": "rgba(91, 147, 245, 0.14)",
        "actionBorder": "rgba(110, 163, 255, 0.34)",
    },
    "classic-light": {
        "scheme": "light", "bg": "#F7F6F2", "card": "#FFFFFF", "surface": "#F0EFEA", "border": "#E3E1D9",
        "ink": "#181816", "body": "#3D3C38", "muted": "#6E6D66", "approve": "#1C7C76", "action": "#2563EB",
        "actionRail": "#2563EB", "actionInk": "#1D4ED8", "actionBg": "rgba(37, 99, 235, 0.08)",
        "actionBorder": "rgba(37, 99, 235, 0.24)",
    },
    "forest": {
        "scheme": "dark", "bg": "#0F1916", "card": "#15231E", "surface": "#1C2E28", "border": "#283E36",
        "ink": "#ECE6D6", "body": "#CBD4CC", "muted": "#8FA69A", "approve": "#8CC3A6", "action": "#60A5FA",
        "actionRail": "#74B2FC", "actionInk": "#A5CDFD", "actionBg": "rgba(96, 165, 250, 0.13)",
        "actionBorder": "rgba(116, 178, 252, 0.32)",
    },
    "kyoto": {
        "scheme": "dark", "bg": "#121520", "card": "#1A1E2D", "surface": "#20253A", "border": "#2C3248",
        "ink": "#EEE8DC", "body": "#CFCAD8", "muted": "#A3A0BF", "approve": "#F2895B", "action": "#78A6FA",
        "actionRail": "#78A6FA", "actionInk": "#A8C6FF", "actionBg": "rgba(120, 166, 250, 0.12)",
        "actionBorder": "rgba(138, 180, 248, 0.34)",
    },
    "paper": {
        "scheme": "light", "bg": "#EFE6D6", "card": "#FBF7EE", "surface": "#F3EBDC", "border": "#DFD3BC",
        "ink": "#191613", "body": "#3D362E", "muted": "#726758", "approve": "#2F6F5E", "action": "#2457C5",
        "actionRail": "#2457C5", "actionInk": "#1E47A3", "actionBg": "rgba(36, 87, 197, 0.08)",
        "actionBorder": "rgba(36, 87, 197, 0.25)",
    },
    "ceramic": {
        "scheme": "dark", "bg": "#1B1614", "card": "#251E1B", "surface": "#2E2521", "border": "#40342E",
        "ink": "#F3EAE1", "body": "#D6C8BC", "muted": "#A39184", "approve": "#E8946C", "action": "#6EA3F7",
        "actionRail": "#6EA3F7", "actionInk": "#A8C8FC", "actionBg": "rgba(110, 163, 247, 0.13)",
        "actionBorder": "rgba(110, 163, 247, 0.32)",
    },
}


def _is_theme_token_value(value: Any) -> bool:
    return isinstance(value, str) and bool(THEME_HEX_RE.fullmatch(value) or THEME_RGBA_RE.fullmatch(value))


def load_theme_palettes(tokens_path: Optional[Path] = None) -> Dict[str, Dict[str, str]]:
    """Load the 6 canonical palettes from shared/design-tokens.json; any missing/invalid entry -> built-in fallback."""
    path = Path(tokens_path) if tokens_path is not None else Path(__file__).resolve().parent / "shared" / "design-tokens.json"
    try:
        themes = json.loads(path.read_text(encoding="utf-8"))["themes"]
        out: Dict[str, Dict[str, str]] = {}
        for key in RESOLVED_THEME_KEYS:
            src = themes[key]
            if not isinstance(src, dict) or src.get("scheme") not in THEME_SCHEMES:
                raise ValueError(f"invalid theme {key}")
            pal = {"scheme": str(src["scheme"])}
            for tk in THEME_TOKEN_KEYS:
                if not _is_theme_token_value(src.get(tk)):
                    raise ValueError(f"invalid token {key}.{tk}")
                pal[tk] = str(src[tk])
            out[key] = pal
        return out
    except (OSError, ValueError, KeyError, TypeError):
        return {k: dict(v) for k, v in _BUILTIN_THEME_PALETTES.items()}


THEME_PALETTES: Dict[str, Dict[str, str]] = load_theme_palettes()


def resolve_operator_theme(theme_key: Any, scheme: Any = None) -> Dict[str, Any]:
    """Strictly resolve an allowlisted theme + OS scheme into {theme, scheme, resolved, tokens}.

    classic follows the OS scheme (classic-dark / classic-light); forest, kyoto and ceramic are always dark,
    paper is always light. Raises ValueError on anything outside the allowlists.
    """
    if not isinstance(theme_key, str):
        raise ValueError("theme must be a string")
    key = theme_key.strip().lower()
    if scheme is None or (isinstance(scheme, str) and not scheme.strip()):
        req_scheme = "dark"
    elif isinstance(scheme, str) and scheme.strip().lower() in THEME_SCHEMES:
        req_scheme = scheme.strip().lower()
    else:
        raise ValueError("scheme must be 'dark' or 'light'")
    if key in ("classic-dark", "classic-light"):
        req_scheme = key.split("-", 1)[1]
        key = "classic"
    if key not in OPERATOR_THEME_KEYS:
        raise ValueError(f"unknown theme: must be one of {', '.join(OPERATOR_THEME_KEYS)}")
    resolved = f"classic-{req_scheme}" if key == "classic" else key
    pal = THEME_PALETTES[resolved]
    final_scheme = pal["scheme"]
    tokens = {tk: pal[tk] for tk in THEME_TOKEN_KEYS}
    tokens.update(THEME_SEMANTIC_TOKENS[final_scheme])
    return {"theme": key, "scheme": final_scheme, "resolved": resolved, "tokens": tokens}


OPERATOR_THEME_META_KEY = "operator_theme"

MAX_OUTBOUND_TEXT = 2000
MAX_CONTEXT_TEXT = 4000
MAX_CONTEXT_CODE_BLOCK_CHARS = 1200
MAX_RAW_CONTEXT_CHARS = 250000
MAX_INBOUND_DUMP_TEXT = 16000
MAX_TEXT = MAX_OUTBOUND_TEXT
MAX_GATE_PROMPT_CHARS = 3800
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
RETRY_BACKOFF_SECONDS = 30
WORKING_MAX_DEFER_SECONDS = 90
ATTACHMENT_CLAIM_STALE_SECONDS = 90
BURST_COALESCE_CAP_SECONDS = 15
NUDGE_COOLDOWN_SECONDS = 600
WORKSPACE_CATCHUP_COOLDOWN_SECONDS = 300
WORKSPACE_CATCHUP_META_PREFIX = "workspace_catchup_at:"
_RUNTIME_CFG: Dict[str, Any] = dict(_STEER_CFG.get("runtime") or {})
TOOLS_ROLE: str = str(_RUNTIME_CFG.get("tools_role") or "platform-tools")
TOOLS_LABEL: str = str(_RUNTIME_CFG.get("tools_label") or "Platform Tools")
TRUSTED_ROOT_PREFIX: str = str(_RUNTIME_CFG.get("trusted_root_prefix") or "")
_EXTRA_APP_ROOTS: Dict[str, List[str]] = dict(_RUNTIME_CFG.get("local_app_roots") or {})
# Single-user mode (written by `steer init`): every workspace's agents run as this UID, so replies to any
# workspace go through local `hc` with the same-UID process checks. Multi-UID installs leave this off and keep
# non-local workspaces behind the platform gate.
SINGLE_USER_MODE: bool = bool(_RUNTIME_CFG.get("single_user", False))
# Fix & resend: operator flags a malformed card to its team and to platform tools.
FIX_RESEND_TOOLS = (LOCAL_OWNER, TOOLS_ROLE)
FIX_RESEND_REPLY = "Fix & resend"
MAX_FIX_NOTE_CHARS = 500
DEFAULT_EXPIRY_HOURS = 48
DUMP_RETENTION_DAYS = 30
ALLOWED_LOCAL_APPS = frozenset({"codex", "claude", "antigravity"})
ALLOWED_LOCAL_COMMS_BY_APP: Dict[str, frozenset[str]] = {
    "codex": frozenset({"codex"}),
    "claude": frozenset({"claude"}),
    "antigravity": frozenset({"agy", "antigravity"}),
}
DEFAULT_LOCAL_AGENT_EXE_PREFIXES: Dict[str, Tuple[Path, ...]] = {
    "claude": (
        Path.home() / ".local/share/mise/installs/claude",
        *(Path(p) for p in _EXTRA_APP_ROOTS.get("claude", [])),
    ),
    "codex": (
        Path.home() / ".local/share/mise/installs/codex",
        *(Path(p) for p in _EXTRA_APP_ROOTS.get("codex", [])),
    ),
    "antigravity": (
        Path.home() / ".local/share/mise/installs/antigravity-cli",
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
CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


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


class UndoConflictError(ValueError):
    """Raised when undo cannot proceed because a delivery leg already entered sending/delivered (HTTP 409 Conflict)."""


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


def compute_idempotency_request_hash(endpoint: str, canonical_payload: Dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hex digest over normalized endpoint + payload (excluding transient delay_seconds)."""
    blob = json.dumps(
        {"endpoint": str(endpoint), "payload": canonical_payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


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

FORBIDDEN_ATTACHMENT_EXTS = frozenset({".txt", ".md", ".csv"})
LOCAL_PATH_RE = re.compile(r"(?:/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|~/\.local/|/etc/(?:passwd|shadow|sudoers)\b)")
CODE_LINE_RE = re.compile(r"^\s*([A-Z]{1,3}[1-9][0-9]{0,4})\b(?:\s*[:.\-]\s*|\s+)(.+?)\s*$", re.IGNORECASE)
CODE_ONLY_RE = re.compile(r"^\s*([A-Z][1-9][0-9]{0,4})\s*$", re.IGNORECASE)
PREFIX_RE = re.compile(r"^\s*([a-z][a-z0-9_-]{1,15})\s*:\s*(.+?)\s*$", re.IGNORECASE | re.DOTALL)
PREFIX_HEADER_RE = re.compile(r"^\s*([a-z][a-z0-9_-]{1,15})\s*:", re.IGNORECASE)
LOCAL_ROLE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")

APPROVAL_WORDS = frozenset({"yes", "go", "send", "ok", "okay", "do", "it", "approve", "approved", "yep", "yup", "ship"})
REJECT_WORDS = frozenset({"no", "nope", "hold", "wait", "skip", "cancel", "stop", "drop", "pass"})

# Credential hard-hold patterns (deterministic, 0 tokens, runs before any LLM or routing).
# Matches real secret values/prefixes/assignments/codes without blocking normal English prose about credentials or .env.
CREDENTIAL_KEYWORD_RE = re.compile(
    r"(?im)(?:"
    r"-----BEGIN\s+[A-Z0-9 ]*PRIVATE KEY-----|"
    r"\bbearer\s+[A-Za-z0-9._\-]{12,}|"
    r"(?:postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?|amqps?)://[^\s:/@]+:[^\s/@]+@|"
    r"(?<![A-Za-z0-9])(?:password|passwd|passphrase|api[\s_-]?key|secret[\s_-]?key|client[\s_-]?secret|"
    r"access[\s_-]?token|refresh[\s_-]?token|auth[\s_-]?token|private[\s_-]?key|"
    r"service[\s_-]?account[\s_-]?token|op_service_account_token)\b[\"'`]?[ \t]*[:=][ \t]*"
    r"(?:\"[ \t]*[^\"\s][^\"\r\n]*\"|'[ \t]*[^'\s][^'\r\n]*'|`[ \t]*[^`\s][^`\r\n]*`|[^\s\"'`,}\]\r\n]+)|"
    r"(?<![A-Za-z0-9])(?:one[\s_-]?time[\s_-]?code|2fa[\s_-]?code|otp[\s_-]?code|totp|recovery[\s_-]?code)\b[\"'`]?"
    r"(?:[ \t]*[:=#][ \t]*|[ \t]+(?:is[ \t]+)?)[\"'`]?(?=[A-Z0-9\-]*\d)[A-Z0-9\-]{5,}|"
    r"(?<![A-Za-z0-9_])(?-i:[A-Z][A-Z0-9_]{1,}(?:KEY|SECRET|TOKEN|PASS|PASSWORD|PASSWD|CREDENTIAL|AUTH|DSN))[\"'`]?"
    r"[ \t]*[:=][ \t]*(?:\"[ \t]*[^\"\s][^\"\r\n]*\"|'[ \t]*[^'\s][^'\r\n]*'|`[ \t]*[^`\s][^`\r\n]*`|[^\s\"'`#,}\]\r\n]+)|"
    r"(?<![A-Za-z0-9])(?:"
    r"sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|"
    r"(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{12,}|whsec_[A-Za-z0-9]{12,}|"
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"xox[abposr]-[A-Za-z0-9\-]{16,}|xapp-[A-Za-z0-9\-]{16,}|"
    r"AIza[0-9A-Za-z\-_]{25,}|(?:AKIA|ASIA)[0-9A-Z]{16}|"
    r"ops_[A-Za-z0-9_\-]{20,}|re_[A-Za-z0-9_]{20,}|"
    r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"
    r")\b)"
)
TOKEN_RUN_RE = re.compile(r"(?<![A-Za-z0-9/._-])([A-Za-z0-9_\-]{24,})(?![A-Za-z0-9/._-])")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

NON_AUTH_HEADER = (
    "Not an approval for spending, mail to anyone else, deletion, or publication: "
    f"confirm those with {OWNER_NAME} first."
)

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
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
    folded_into TEXT
);

CREATE INDEX IF NOT EXISTS idx_items_status_owner ON items(status, owner);
CREATE INDEX IF NOT EXISTS idx_items_outbound_guid ON items(outbound_guid);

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
    routed_at TEXT
);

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

CREATE INDEX IF NOT EXISTS idx_outbound_status_channel ON outbound(status, channel);

CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER REFERENCES items(id),
    inbound_rowid INTEGER REFERENCES inbound(rowid),
    owner TEXT NOT NULL,
    target_agent TEXT NOT NULL,
    prompt_text TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued', 'sending', 'delivered', 'held', 'failed', 'uncertain')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    next_attempt_at TEXT,
    created_at TEXT NOT NULL,
    delivered_at TEXT,
    claimed_at TEXT,
    decision_id TEXT,
    continue_after_reopen INTEGER NOT NULL DEFAULT 0,
    after_delivery_id INTEGER
);

CREATE INDEX IF NOT EXISTS idx_deliveries_status_next ON deliveries(status, next_attempt_at);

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

CREATE INDEX IF NOT EXISTS idx_att_deliv_item ON attachment_deliveries(item_id, status);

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

CREATE INDEX IF NOT EXISTS idx_balance_votes_card_vote ON balance_votes(card_id, vote);
CREATE INDEX IF NOT EXISTS idx_balance_votes_created ON balance_votes(created_at);

-- Durable operator-originated Sentry closeout intents (never alters existing tables before columns exist).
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

CREATE INDEX IF NOT EXISTS idx_sentry_closeout_biz_issue ON sentry_closeout_intents(business, issue_id, requested_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentry_closeout_code ON sentry_closeout_intents(UPPER(steer_card_code), requested_at DESC);
"""


def utc_now(now: Optional[dt.datetime] = None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.timezone.utc)
    return now.astimezone(dt.timezone.utc)


def iso_utc(ts: Optional[dt.datetime] = None) -> str:
    return utc_now(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def _char_class(ch: str) -> str:
    if ch.isupper():
        return "U"
    if ch.islower():
        return "L"
    if ch.isdigit():
        return "D"
    return "S"


def _looks_like_random_secret(token: str) -> bool:
    if UUID_RE.fullmatch(token):
        return False
    classes = {_char_class(c) for c in token if c.isalnum()}
    if len(classes) < 3:
        return False
    alnum = [c for c in token if c.isalnum()]
    if len(alnum) < 20:
        return False
    switches = sum(1 for a, b in zip(alnum, alnum[1:]) if _char_class(a) != _char_class(b))
    return (switches / (len(alnum) - 1)) >= 0.35


def credential_like(text: str) -> Optional[str]:
    """Return a short reason string if TEXT looks like a credential or secret, else None."""
    if not text:
        return None
    if CREDENTIAL_KEYWORD_RE.search(text):
        return "credential_keyword"
    # Strip URLs before checking random token runs so normal links aren't falsely held
    stripped = re.sub(r"https?://\S+", " ", text)
    for match in TOKEN_RUN_RE.finditer(stripped):
        if _looks_like_random_secret(match.group(1)):
            return "high_entropy_token"
    return None


def dump_prefix_owner(text: str) -> Optional[str]:
    match = PREFIX_HEADER_RE.match(text)
    return PREFIX_TO_OWNER.get(match.group(1).lower()) if match else None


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
        # 1. Fenced code blocks (``` ... ```)
        if stripped.startswith("```"):
            fence_lines = [line]
            i += 1
            while i < n_lines:
                fence_lines.append(lines[i])
                if lines[i].strip().startswith("```"):
                    i += 1
                    break
                i += 1
            block_text = "\n".join(fence_lines)
            if len(block_text) > max_block_chars:
                out.append(
                    f"[Omitted oversized code block ({len(block_text):,} chars) — link a GitHub PR/blob instead.]"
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


# D116 security: a link can itself be the credential (capability URL, signed URL, token parameter).
LINK_SECRET_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}|whsec_[A-Za-z0-9]{8,}|"
    r"gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{16,}|"
    r"lin_(?:api|oauth)_[A-Za-z0-9]{16,}|xox[abposr]-[A-Za-z0-9-]{8,}|xapp-[A-Za-z0-9-]{8,}|"
    r"AIza[0-9A-Za-z_-]{20,}|sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|"
    r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r")"
)
LINK_CREDENTIAL_PARAMS = frozenset({
    "token", "access_token", "refresh_token", "id_token", "auth_token", "api_key", "apikey", "api-key", "key",
    "secret", "client_secret", "password", "passwd", "pwd", "pass", "auth", "authorization", "bearer",
    "sig", "signature", "x-amz-signature", "x-amz-security-token", "x-amz-credential", "x-goog-signature",
    "x-goog-credential", "session", "session_id", "sessionid", "sid", "jwt", "cookie", "private_key", "pat",
    "webhook_secret", "signing_secret", "otp", "magic", "magic_link", "invite_token", "reset_token",
})
LINK_CREDENTIAL_PARAM_SUFFIXES = ("_token", "-token", "_secret", "-secret", "_password", "_signature", "_apikey", "_api_key")
LINK_CAPABILITY_SEGMENTS = frozenset({"v"})


def _fully_unquote(value: str) -> str:
    out = value
    for _ in range(3):
        nxt = unquote(out)
        if nxt == out:
            break
        out = nxt
    return out


# Hosts are plain DNS labels (IDN allowed), an IPv6 literal, and an optional port: no '\\', '%', ';', ',' or other
# separators that a browser and urlsplit could split differently.
LINK_AUTHORITY_RE = re.compile(r"(?:\[[0-9A-Fa-f:.]+\]|(?:[A-Za-z0-9._~-]|[^\x00-\x7f])+)(?::[0-9]{1,5})?")


def _has_backslash(url: str) -> bool:
    """WHATWG URL parsing turns '\\' into '/' in http(s) URLs; urlsplit does not. Raw or %5C-encoded, any depth."""
    return "\\" in url or "\\" in _fully_unquote(url)


def screen_link_url(url: str) -> Optional[str]:
    """Return a reason when URL carries a credential (capability path, secret prefix, token parameter), else None.

    Checks the parsed and percent-decoded path, query and fragment. Plain anchors such as
    Linear #comment-18d27d25 or GitHub #issuecomment-123 are not parameters and pass.
    A backslash anywhere (raw or encoded) is screened: browsers read https://example.com\\v\\<token> as /v/<token>.
    """
    if _has_backslash(url):
        return "backslash_url"
    try:
        parts = urlsplit(url.replace("\\", "/"))
    except ValueError:
        return "malformed_url"
    if "@" in parts.netloc:
        return "url_userinfo"
    if not LINK_AUTHORITY_RE.fullmatch(parts.netloc):
        return "ambiguous_authority"
    path = _fully_unquote(parts.path).replace("\\", "/")
    query = parts.query
    fragment = parts.fragment
    segs = [sg for sg in path.split("/") if sg]
    for idx, sg in enumerate(segs[:-1]):
        if sg.lower() in LINK_CAPABILITY_SEGMENTS and segs[idx + 1].strip():
            return "capability_path"
    for blob in (path, _fully_unquote(query), _fully_unquote(fragment)):
        if LINK_SECRET_PREFIX_RE.search(blob):
            return "secret_prefix"
    param_sources = [query]
    if "=" in fragment:
        # "#token=..." and "#/route?access_token=..." both carry parameters.
        param_sources.extend([fragment, fragment.split("?", 1)[1] if "?" in fragment else ""])
    for src in param_sources:
        if not src:
            continue
        try:
            pairs = parse_qsl(src, keep_blank_values=True)
        except ValueError:
            return "malformed_url"
        for raw_name, raw_value in pairs:
            name = _fully_unquote(raw_name).strip().lower()
            value = _fully_unquote(raw_value).strip()
            if not value:
                continue
            if name in LINK_CREDENTIAL_PARAMS or name.endswith(LINK_CREDENTIAL_PARAM_SUFFIXES):
                return "credential_parameter"
            if name == "code" and (len(value) >= 16 or _looks_like_random_secret(value)):
                return "credential_parameter"
            if _looks_like_random_secret(value) and len(value) >= 32:
                return "high_entropy_parameter"
    return None


# Also catches "https:\\\\host\\v\\..." and "https:/host" forms a browser would still open.
URL_IN_TEXT_RE = re.compile(r"https?:[/\\]+[^\s<>\"'`]+", re.IGNORECASE)
# HS94: generic refusal for a Balance Deck note that looks like it carries a credential (never echoes the note).
BALANCE_NOTE_REFUSED = f"note refused: it looks like it carries a credential; send secrets through {LOCAL_OWNER} directly"
CREDENTIAL_HELD_MSG = f"Held: credentials go through {LOCAL_OWNER} directly (not Desk)."


def credential_like_with_urls(text: str) -> Optional[str]:
    """credential_like plus screen_link_url on every URL in TEXT (operator-originated dumps and replies)."""
    reason = credential_like(text)
    if reason:
        return reason
    for match in URL_IN_TEXT_RE.finditer(text or ""):
        url_reason = screen_link_url(match.group(0).rstrip(".,;:!?)]}"))
        if url_reason:
            return f"credential_url:{url_reason}"
    return None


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
# HS117: Living Topic Key & Silent Fold validation constants.
TOPIC_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9:._-]{0,63}$")
CARD_CODE_RE = re.compile(r"^[A-Z]{1,3}[1-9][0-9]{0,4}$")
TOPIC_MAX_REVISIONS = 10
FOLD_MAX_CODES = 20
FOLD_MAX_REASON_CHARS = 240
ACK_MAX_STATUS_CHARS = 140
ACK_MAX_TITLE_CHARS = 80


def format_steer_reply_hint(code: str, *, is_dump: bool = False) -> str:
    """Concise 1-line Steer CLI footer appended to outbound agent reply/dump/nudge envelopes."""
    clean_code = str(code or "").strip().upper()
    c = clean_code if CARD_CODE_RE.fullmatch(clean_code) else "<CODE>"
    ack_cmd = (
        f'steer ack {c} "<live progress>" --title "<5-6 word title>" --send'
        if is_dump
        else f'steer ack {c} "<live progress>" --send'
    )
    return (
        f"Steer: reply with steer ask|notice --parent {c} --topic <slug> --send "
        f"(add --closes for bundled items); while working, post live progress via "
        f"{ack_cmd} (use --done only when finished)."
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
        label = _validate_alert_plain_str(entry.get("label"), "history.label", 120, forbid_html=True)
        if not label:
            raise ValueError("alert_meta.history.label is required")
        item: Dict[str, Any] = {"at": at, "event": event, "label": label}
        if "severity" in entry and entry["severity"] is not None:
            sev = entry["severity"]
            if not isinstance(sev, str) or sev not in ALERT_SEVERITIES:
                raise ValueError("invalid alert_meta.history.severity")
            item["severity"] = sev
        out.append(item)
    return out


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


ACTION_UNBLOCKS_MAX = 240
ACTION_HINT_MAX = 40
ACTION_MAX_STEPS = 12
ACTION_STEP_MAX = 220
ACTION_META_ALLOWED_KEYS = frozenset({"unblocks", "hint", "steps"})


def _clean_action_str(val: Any, *, field: str, max_len: int) -> str:
    if not isinstance(val, str):
        raise ValueError(f"action_meta.{field} must be a string")
    clean = re.sub(r"[\r\n\t]+", " ", CONTROL_CHAR_RE.sub("", val)).strip()
    clean = re.sub(r" {2,}", " ", clean)
    if len(clean) > max_len:
        raise ValueError(f"action_meta.{field} exceeds {max_len} chars")
    if clean and LOCAL_PATH_RE.search(clean):
        raise ValueError(f"action_meta.{field} contains local path")
    if clean and credential_like_with_urls(clean):
        raise ValueError(f"action_meta.{field} contains credential-like material")
    return clean


def validate_action_meta(raw: Any) -> Dict[str, Any]:
    """Strictly validate and normalize action_meta ({unblocks, hint, steps}) for kind='action' cards."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("action_meta must be an object")
    extra = set(raw.keys()) - ACTION_META_ALLOWED_KEYS
    if extra:
        raise ValueError("unexpected action_meta keys")
    out: Dict[str, Any] = {}
    if raw.get("unblocks") is not None:
        unblocks = _clean_action_str(raw.get("unblocks"), field="unblocks", max_len=ACTION_UNBLOCKS_MAX)
        if unblocks:
            out["unblocks"] = unblocks
    if raw.get("hint") is not None:
        hint = _clean_action_str(raw.get("hint"), field="hint", max_len=ACTION_HINT_MAX)
        if hint:
            out["hint"] = hint
    if raw.get("steps") is not None:
        raw_steps = raw.get("steps")
        if not isinstance(raw_steps, list):
            raise ValueError("action_meta.steps must be a list")
        if len(raw_steps) > ACTION_MAX_STEPS:
            raise ValueError(f"action_meta.steps exceeds max {ACTION_MAX_STEPS} items")
        clean_steps: List[str] = []
        for entry in raw_steps:
            step = _clean_action_str(entry, field="steps", max_len=ACTION_STEP_MAX)
            if not step:
                raise ValueError("action_meta.steps entries must be non-empty strings")
            clean_steps.append(step)
        if clean_steps:
            out["steps"] = clean_steps
    return out


ITEMS_INDEX_DDL: Tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_items_status_owner ON items(status, owner)",
    "CREATE INDEX IF NOT EXISTS idx_items_outbound_guid ON items(outbound_guid)",
    "CREATE INDEX IF NOT EXISTS idx_items_code_upper ON items(UPPER(code))",
    "CREATE INDEX IF NOT EXISTS idx_items_thread_children ON items(owner, UPPER(parent_code), created_at DESC, id DESC)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_items_owner_alert_key ON items(owner, alert_key) WHERE alert_key IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_items_owner_topic_key ON items(owner, topic_key) WHERE topic_key IS NOT NULL AND status = 'open'",
    "CREATE INDEX IF NOT EXISTS idx_items_owner_folded_into ON items(owner, UPPER(folded_into)) WHERE folded_into IS NOT NULL",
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
            CREATE TABLE items_migrated (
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
                snooze_token TEXT
            )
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


def open_db(db_path: Path = DEFAULT_DB) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(db_path.parent, 0o700)
    except OSError:
        pass
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    _migrate_items_kind_check_if_needed(conn)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(items)").fetchall()}
    if "context" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN context TEXT NOT NULL DEFAULT ''")
    if "media_paths_json" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN media_paths_json TEXT NOT NULL DEFAULT '[]'")
    if "links_json" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN links_json TEXT NOT NULL DEFAULT '[]'")
    if "reply_links_json" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN reply_links_json TEXT NOT NULL DEFAULT '[]'")
    if "options_json" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN options_json TEXT NOT NULL DEFAULT '[]'")
    if "snoozed_until" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN snoozed_until TEXT")
    if "parent_code" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN parent_code TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_items_code_upper ON items(UPPER(code))")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_items_thread_children "
        "ON items(owner, UPPER(parent_code), created_at DESC, id DESC)"
    )
    if "decision_id" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN decision_id TEXT")
    if "alert_key" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN alert_key TEXT")
    if "alert_meta_json" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN alert_meta_json TEXT")
    if "action_meta_json" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN action_meta_json TEXT")
    if "updated_at" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN updated_at TEXT")
    if "topic_key" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN topic_key TEXT")
    if "revision_count" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN revision_count INTEGER NOT NULL DEFAULT 1")
    if "revisions_json" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN revisions_json TEXT NOT NULL DEFAULT '[]'")
    if "folded_into" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN folded_into TEXT")
    if "undo_token" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN undo_token TEXT")
    if "snooze_token" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN snooze_token TEXT")
    inb_cols = {r["name"] for r in conn.execute("PRAGMA table_info(inbound)").fetchall()}
    if "undo_token" not in inb_cols:
        conn.execute("ALTER TABLE inbound ADD COLUMN undo_token TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_items_owner_alert_key "
        "ON items(owner, alert_key) WHERE alert_key IS NOT NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_items_owner_topic_key "
        "ON items(owner, topic_key) WHERE topic_key IS NOT NULL AND status = 'open'"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_items_owner_folded_into "
        "ON items(owner, UPPER(folded_into)) WHERE folded_into IS NOT NULL"
    )
    sci_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sentry_closeout_intents)").fetchall()}
    if "closeout_kind" not in sci_cols:
        conn.execute(
            "ALTER TABLE sentry_closeout_intents ADD COLUMN closeout_kind TEXT NOT NULL DEFAULT 'fix_deployed'"
        )
    if "incident_generation" not in sci_cols:
        conn.execute(
            "ALTER TABLE sentry_closeout_intents ADD COLUMN incident_generation TEXT NOT NULL DEFAULT ''"
        )
    if "expires_at" not in sci_cols:
        conn.execute(
            "ALTER TABLE sentry_closeout_intents ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sentry_closeout_biz_issue_gen "
        "ON sentry_closeout_intents(business, issue_id, incident_generation, requested_at DESC)"
    )
    del_cols = {r["name"] for r in conn.execute("PRAGMA table_info(deliveries)").fetchall()}
    if "claimed_at" not in del_cols:
        conn.execute("ALTER TABLE deliveries ADD COLUMN claimed_at TEXT")
    if "decision_id" not in del_cols:
        conn.execute("ALTER TABLE deliveries ADD COLUMN decision_id TEXT")
    if "continue_after_reopen" not in del_cols:
        conn.execute("ALTER TABLE deliveries ADD COLUMN continue_after_reopen INTEGER NOT NULL DEFAULT 0")
    if "after_delivery_id" not in del_cols:
        conn.execute("ALTER TABLE deliveries ADD COLUMN after_delivery_id INTEGER")
    att_cols = {r["name"] for r in conn.execute("PRAGMA table_info(attachment_deliveries)").fetchall()}
    if "decision_id" not in att_cols:
        conn.execute("ALTER TABLE attachment_deliveries ADD COLUMN decision_id TEXT")
    if "next_attempt_at" not in att_cols:
        conn.execute("ALTER TABLE attachment_deliveries ADD COLUMN next_attempt_at TEXT")
    if "continue_after_reopen" not in att_cols:
        conn.execute("ALTER TABLE attachment_deliveries ADD COLUMN continue_after_reopen INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_att_deliv_status_next ON attachment_deliveries(status, next_attempt_at)"
    )
    # Migrate older deliveries table CHECK constraint if it lacks 'sending'/'uncertain'
    tbl_sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='deliveries'").fetchone()
    if tbl_sql and "'sending'" not in (tbl_sql[0] or ""):
        conn.executescript(
            """
            CREATE TABLE deliveries_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER REFERENCES items(id),
                inbound_rowid INTEGER REFERENCES inbound(rowid),
                owner TEXT NOT NULL,
                target_agent TEXT NOT NULL,
                prompt_text TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('queued', 'sending', 'delivered', 'held', 'failed', 'uncertain')),
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                next_attempt_at TEXT,
                created_at TEXT NOT NULL,
                delivered_at TEXT,
                claimed_at TEXT,
                decision_id TEXT,
                continue_after_reopen INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO deliveries_v2(id, item_id, inbound_rowid, owner, target_agent, prompt_text, status,
                                      attempts, last_error, next_attempt_at, created_at, delivered_at, claimed_at, decision_id, continue_after_reopen)
            SELECT id, item_id, inbound_rowid, owner, target_agent, prompt_text, status,
                   attempts, last_error, next_attempt_at, created_at, delivered_at, claimed_at, decision_id, continue_after_reopen
            FROM deliveries;
            DROP TABLE deliveries;
            ALTER TABLE deliveries_v2 RENAME TO deliveries;
            CREATE INDEX IF NOT EXISTS idx_deliveries_status_next ON deliveries(status, next_attempt_at);
            """
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS client_idempotency (
            endpoint TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            status_code INTEGER NOT NULL,
            response_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (endpoint, idempotency_key)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_client_idempotency_created ON client_idempotency(created_at)"
    )
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    conn.commit()
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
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


def _verify_local_agent_exe(
    pid: int,
    app: str,
    prefixes: Optional[Dict[str, Tuple[Path, ...]]] = None,
) -> Optional[Tuple[str, Tuple[int, int]]]:
    """Verify /proc/<pid>/exe resolves inside a reviewed install prefix for APP with matching basename."""
    if app not in ALLOWED_LOCAL_APPS:
        return None
    allowed_roots = (prefixes or DEFAULT_LOCAL_AGENT_EXE_PREFIXES).get(app) or ()
    name_re = LOCAL_AGENT_EXE_BASENAME_RE.get(app)
    if not allowed_roots or name_re is None:
        return None
    exe_link = Path(f"/proc/{pid}/exe")
    try:
        raw_target = os.readlink(exe_link)
        st_exe = os.stat(exe_link)
    except OSError:
        return None
    if not stat.S_ISREG(st_exe.st_mode) or not (st_exe.st_mode & 0o111):
        return None
    if st_exe.st_uid not in (0, os.getuid()) or bool(st_exe.st_mode & 0o002):
        return None
    deleted = raw_target.endswith(" (deleted)")
    clean_target = raw_target[:-10] if deleted else raw_target
    try:
        target_path = Path(clean_target)
        exe_resolved = target_path if deleted else target_path.resolve(strict=True)
    except OSError:
        return None
    if not name_re.fullmatch(exe_resolved.name):
        return None
    matched_root: Optional[Path] = None
    for root in allowed_roots:
        try:
            rr = root.resolve(strict=True)
        except OSError:
            continue
        if rr in exe_resolved.parents:
            matched_root = rr
            break
    if matched_root is None:
        return None
    # Under configured system-wide trusted tool root, enforce root-owned non-group/world-writable binaries
    if TRUSTED_ROOT_PREFIX and str(matched_root).startswith(TRUSTED_ROOT_PREFIX):
        if st_exe.st_uid != 0 or bool(st_exe.st_mode & 0o022):
            return None
    return str(exe_resolved), (st_exe.st_dev, st_exe.st_ino)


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
    ) -> None:
        import shutil
        self.single_user = SINGLE_USER_MODE if single_user is None else bool(single_user)
        self.hc_bin = hc_bin or shutil.which("hc") or str(Path.home() / ".local/bin/hc")
        self.gate_prompt_bin = gate_prompt_bin or shutil.which("gate-prompt") or "/usr/local/bin/gate-prompt"
        # Use direct SO_PEERCRED Unix socket by default when no custom gate_prompt_bin override is injected
        self.use_gate_socket = (gate_prompt_bin is None and GATE_POLICY_PATH.is_file()) if use_gate_socket is None else use_gate_socket
        self.verify_local_proc = verify_local_proc
        self.local_exe_prefixes = local_exe_prefixes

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
        if owner == LOCAL_OWNER or self.single_user:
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
            return None, ("busy", f"terminal state={term.get('state') if isinstance(term, dict) else 'unknown'}")
        if term.get("name") != target_agent:
            return None, ("error", f"hc name mismatch: expected {target_agent}, got {term.get('name')}")
        addr = term.get("address")
        if not isinstance(addr, str) or not addr.strip():
            return None, ("error", "missing hc address")
        fg = term.get("foreground") if isinstance(term.get("foreground"), dict) else {}
        fg_name = str(fg.get("name") or "").strip().lower()
        fg_pid = fg.get("pid") if isinstance(fg.get("pid"), int) else None
        status_obj = term.get("status") if isinstance(term.get("status"), dict) else {}
        state = str(status_obj.get("state") or "").lower()
        app = str(status_obj.get("app") or "").lower()
        if app not in ALLOWED_LOCAL_APPS:
            return None, ("busy", f"unverified agent app={app or 'none'}")
        allowed_comms = ALLOWED_LOCAL_COMMS_BY_APP[app]
        if not fg_name or fg_name in SHELL_COMMS or fg_name not in allowed_comms:
            return None, ("busy", f"unverified foreground={fg_name or 'none'} for app={app}")
        fg_start: Optional[str] = None
        exe_path: Optional[str] = None
        exe_id: Optional[Tuple[int, int]] = None
        if self.verify_local_proc:
            if fg_pid is None or fg_pid <= 1:
                return None, ("busy", "missing foreground pid")
            proc_info = _proc_uid_and_start(fg_pid)
            if proc_info is None or proc_info[0] != os.getuid():
                return None, ("busy", f"foreground pid {fg_pid} uid check failed")
            fg_start = proc_info[1]
            exe_res = _verify_local_agent_exe(fg_pid, app, self.local_exe_prefixes)
            if exe_res is None:
                return None, ("busy", f"foreground pid {fg_pid} executable failed verification for {app}")
            exe_path, exe_id = exe_res
            recheck = _proc_uid_and_start(fg_pid)
            if recheck is None or recheck != (os.getuid(), fg_start):
                return None, ("busy", f"foreground pid {fg_pid} changed during verification")
        if require_ready:
            if state in ("blocked", "error", "offline"):
                return None, ("busy", f"agent is {state}")
            if state not in ("idle", "done"):
                verified_agy = app == "antigravity" and fg_name in ("agy", "antigravity")
                can_queue_working = state == "working" and (verified_agy or oldest_age_sec >= WORKING_MAX_DEFER_SECONDS)
                if not can_queue_working:
                    return None, ("busy", f"agent state={state}")
        return (addr, fg_pid, fg_start, exe_path, exe_id, app, state), ("ok", "")

    def _hc_connect_send(
        self,
        addr: str,
        prompt_text: str,
        *,
        if_idle: bool,
        env: Dict[str, str],
    ) -> Tuple[str, str]:
        """Deliver prompt bytes strictly over `hc connect` stdin/stdout JSON-RPC (zero prompt bytes in argv)."""
        params: Dict[str, Any] = {"terminal": addr, "text": prompt_text}
        if if_idle:
            params["if"] = "idle"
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
    ) -> Tuple[Optional[Dict[str, Any]], Tuple[str, str]]:
        try:
            get_proc = subprocess.run(
                [self.hc_bin, "get", target_agent, "--json"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15, env=env,
            )
        except subprocess.TimeoutExpired:
            return None, ("busy", "hc get timed out")
        except OSError:
            return None, ("error", "cannot execute hc get")
        if get_proc.returncode != 0:
            return None, ("error", (get_proc.stderr or get_proc.stdout).strip()[:200])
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
    ) -> Tuple[str, str]:
        term, lookup_err = self._lookup_local_term(target_agent, env)
        if term is None:
            return lookup_err
        binding, err = self._verify_local_term(target_agent, term, oldest_age_sec=oldest_age_sec)
        if binding is None:
            return err
        addr = binding[0]

        # Re-verify immediately before send to defeat foreground/pane swap races
        try:
            reget = subprocess.run(
                [self.hc_bin, "get", addr, "--json"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, env=env,
            )
        except subprocess.TimeoutExpired:
            return "busy", "hc re-verify timed out"
        if reget.returncode != 0:
            return "busy", "hc re-verify failed"
        try:
            fresh_term = json.loads(reget.stdout)
        except json.JSONDecodeError:
            return "error", "invalid json from hc re-verify"
        fresh_binding, fresh_err = self._verify_local_term(target_agent, fresh_term, oldest_age_sec=oldest_age_sec)
        if fresh_binding is None:
            return fresh_err
        if fresh_binding[:6] != binding[:6]:
            return "busy", "agent foreground binding changed before send"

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
    """Invoke a stateless external router command (DESK_ROUTER_CMD) if configured, else ask to clarify."""
    cmd_str = os.environ.get("DESK_ROUTER_CMD", "").strip()
    if not cmd_str:
        return [{"action": "clarify", "text": payload["text"]}]
    proc = subprocess.run(
        cmd_str,
        shell=True,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=30,
        env=_clean_hc_env(),
    )
    if proc.returncode != 0:
        return [{"action": "clarify", "text": payload["text"]}]
    parsed = json.loads(proc.stdout)
    if isinstance(parsed, dict) and isinstance(parsed.get("routes"), list):
        return parsed["routes"]
    if isinstance(parsed, list):
        return parsed
    return [{"action": "clarify", "text": payload["text"]}]


def send_attachments_to_business(owner: str, target_agent: str, files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Send files via gate-prompt and return structured durable receipt status per file."""
    gp_bin = shutil.which("gate-prompt") or "/usr/local/bin/gate-prompt"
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


class DeskDaemon:
    """Core state machine for Desk items, inbound routing, and reliable hc delivery."""

    def __init__(
        self,
        db_path: Path = DEFAULT_DB,
        transport: Optional[Any] = None,
        brain_dump_router: Optional[Callable[[Dict[str, Any]], List[Dict[str, Any]]]] = None,
        imsg_sender: Optional[Callable[[str, Optional[str]], Tuple[bool, str]]] = None,
        now_fn: Callable[[], dt.datetime] = utc_now,
    ) -> None:
        self.db_path = Path(db_path)
        self.conn = open_db(self.db_path)
        self.transport = transport or HCTransport()
        self.brain_dump_router = brain_dump_router or default_cli_brain_dump_router
        self.imsg_sender = imsg_sender
        self.now_fn = now_fn

    def close(self) -> None:
        self.conn.close()

    # ---- Operator active PWA theme (non-secret palette metadata for agent visuals)

    def get_operator_theme(self) -> Dict[str, Any]:
        """Return the operator's resolved active theme; anything missing or invalid falls back to classic-dark."""
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (OPERATOR_THEME_META_KEY,)).fetchone()
        if row is not None:
            try:
                stored = json.loads(str(row["value"]))
                if isinstance(stored, dict):
                    return resolve_operator_theme(stored.get("theme"), stored.get("scheme"))
            except (TypeError, ValueError):
                pass
        return resolve_operator_theme("classic", "dark")

    def set_operator_theme(self, theme_key: Any, scheme: Any = None) -> Dict[str, Any]:
        """Strictly validate, persist {theme, scheme} to meta, and return the resolved palette dict."""
        resolved = resolve_operator_theme(theme_key, scheme)
        record = json.dumps(
            {"theme": resolved["theme"], "scheme": resolved["scheme"], "updated_at": iso_utc(self.now_fn())},
            sort_keys=True,
        )
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (OPERATOR_THEME_META_KEY, record)
            )
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return resolved

    # ---- Agent -> Operator (create item + urgency-based channel selection)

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
        tcode = str(target_code or "").strip().upper()
        icode = str(into_code or "").strip().upper()
        if not CARD_CODE_RE.fullmatch(tcode) or not CARD_CODE_RE.fullmatch(icode):
            return False, "invalid_code"
        if tcode == icode:
            return False, "self"
        row = self.conn.execute(
            "SELECT id, code, owner, status, decision_id, resolved_at, alert_key FROM items WHERE UPPER(code) = UPPER(?)",
            (tcode,),
        ).fetchone()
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
        reply_note = f"Folded into {icode}: {reason}" if reason else f"Folded into {icode}"
        cur = self.conn.execute(
            """
            UPDATE items
            SET status = 'delivered', folded_into = ?, reply_text = ?, resolved_at = ?,
                snoozed_until = NULL, updated_at = ?
            WHERE id = ? AND status = 'open' AND decision_id IS NULL AND resolved_at IS NULL
            """,
            (icode, reply_note[:300], now_str, now_str, row["id"]),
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
        return True, "folded"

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
            into_row = self.conn.execute(
                "SELECT id, code, owner FROM items WHERE UPPER(code) = UPPER(?)",
                (into_norm,),
            ).fetchone()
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
    ) -> Dict[str, Any]:
        """Lightweight silent Waiting ack: updates waiting_ack:<CODE> (and optional dump title / dismiss) with ZERO new cards."""
        if owner not in OWNERS:
            raise ValueError("unknown owner")
        code_norm = str(code or "").strip().upper()
        if not CARD_CODE_RE.fullmatch(code_norm):
            raise ValueError("invalid card code")
        if not isinstance(done, bool):
            raise ValueError("done must be a boolean")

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

        now_str = iso_utc(self.now_fn())
        title_applied = False
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute(
                "SELECT id, code, owner, kind, status FROM items WHERE UPPER(code) = UPPER(?)",
                (code_norm,),
            ).fetchone()
            if row is None:
                raise ValueError("card not found")
            if row["owner"] != owner:
                raise ValueError("cross-owner ack refused")
            canonical = str(row["code"]).upper()
            if clean_title and str(row["kind"] or "").strip().lower() == "dump":
                self.conn.execute(
                    "UPDATE items SET subject = ?, updated_at = ? WHERE id = ?",
                    (clean_title, now_str, row["id"]),
                )
                title_applied = True
            if clean_status or done:
                prev_row = self.conn.execute(
                    "SELECT value FROM meta WHERE key = ?",
                    (f"waiting_ack:{canonical}",),
                ).fetchone()
                history: List[Dict[str, Any]] = []
                if prev_row is not None and prev_row["value"]:
                    try:
                        prev_obj = json.loads(prev_row["value"])
                    except ValueError:
                        prev_obj = None
                    if isinstance(prev_obj, dict):
                        raw_hist = prev_obj.get("history")
                        if isinstance(raw_hist, list):
                            for h in raw_hist:
                                if isinstance(h, dict) and str(h.get("status") or "").strip():
                                    history.append({
                                        "status": str(h.get("status")).strip(),
                                        "at": h.get("at"),
                                        "sender": h.get("sender"),
                                        "done": bool(h.get("done")),
                                    })
                        elif str(prev_obj.get("status") or "").strip():
                            history.append({
                                "status": str(prev_obj.get("status")).strip(),
                                "at": prev_obj.get("at"),
                                "sender": prev_obj.get("sender"),
                                "done": bool(prev_obj.get("done")),
                            })
                if clean_status:
                    if (
                        not history
                        or history[-1].get("status") != clean_status
                        or history[-1].get("sender") != effective_sender
                    ):
                        history.append({
                            "status": clean_status,
                            "at": now_str,
                            "sender": effective_sender,
                            "done": bool(done),
                        })
                    else:
                        history[-1]["at"] = now_str
                        history[-1]["done"] = bool(done)
                history = history[-10:]
                payload = {
                    "status": clean_status,
                    "at": now_str,
                    "sender": effective_sender,
                    "done": bool(done),
                    "history": history,
                }
                self.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (f"waiting_ack:{canonical}", json.dumps(payload, ensure_ascii=False)),
                )
            if done:
                self.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')",
                    (f"dismissed_waiting:{canonical}",),
                )
            self.conn.execute("COMMIT")
        except BaseException:
            try:
                self.conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        return {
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
    ) -> Dict[str, Any]:
        if owner not in OWNERS:
            raise ValueError(f"unknown owner: {owner!r}")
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
                        stored_rev = new_rev if is_pure_notice_refresh else int(existing_live["revision_count"] or 1)
                        stored_revs_json = (
                            json.dumps(revisions_trimmed)
                            if is_pure_notice_refresh
                            else (existing_live["revisions_json"] or "[]")
                        )
                        # Never mutate items.target_agent, status, decision_id, resolved_at, or snoozed_until!
                        self.conn.execute(
                            """
                            UPDATE items
                            SET urgency = ?, subject = ?, body = ?, context = ?,
                                media_path = ?, media_paths_json = ?, links_json = ?,
                                updated_at = ?, expires_at = ?, revision_count = ?, revisions_json = ?
                            WHERE id = ? AND status = 'open' AND decision_id IS NULL
                              AND resolved_at IS NULL AND snoozed_until IS NULL
                            """,
                            (
                                urgency, subject, body, context,
                                primary_media, json.dumps(all_media), json.dumps(clean_links),
                                created, expires, stored_rev,
                                stored_revs_json, existing_live["id"],
                            ),
                        )
                        folded_codes: List[str] = []
                        if isinstance(closes_codes, list):
                            seen_c: set[str] = set()
                            for raw_c in closes_codes[:10]:
                                cand_c = str(raw_c or "").strip().upper()
                                if not cand_c or cand_c in seen_c or cand_c == existing_live["code"].upper() or not CARD_CODE_RE.fullmatch(cand_c):
                                    continue
                                seen_c.add(cand_c)
                                c_row = self.conn.execute(
                                    "SELECT 1 FROM items WHERE UPPER(code) = ? AND owner = ?",
                                    (cand_c, owner),
                                ).fetchone()
                                if c_row is None:
                                    continue
                                self.conn.execute(
                                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')",
                                    (f"dismissed_waiting:{cand_c}",),
                                )
                                self.conn.execute(
                                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                                    (f"waiting_closed_by:{cand_c}", str(existing_live["code"]).upper()),
                                )
                                ok_fold, _ = self._fold_open_unanswered_in_tx(
                                    owner=owner, target_code=cand_c, into_code=existing_live["code"], now_str=created,
                                )
                                if ok_fold:
                                    folded_codes.append(cand_c)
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

            verified_closes: List[str] = []
            if isinstance(closes_codes, list):
                seen_c = set()
                for raw_c in closes_codes[:10]:
                    cand_c = str(raw_c or "").strip().upper()
                    if not cand_c or cand_c in seen_c or not CARD_CODE_RE.fullmatch(cand_c):
                        continue
                    exists = self.conn.execute(
                        "SELECT 1 FROM items WHERE UPPER(code) = ? AND owner = ?",
                        (cand_c, owner),
                    ).fetchone()
                    if exists:
                        seen_c.add(cand_c)
                        verified_closes.append(cand_c)

            # Generated Steer codes use disjoint <LETTER>S prefix (e.g. OS1, PS1) so they never collide with legacy IDs
            assigned_code = (code or _next_code(self.conn, f"{letter}S")).upper()
            if resolved_parent == assigned_code:
                resolved_parent = None
            cur = self.conn.execute(
                """
                INSERT INTO items(code, kind, owner, target_agent, urgency, status, subject, body,
                                  context, media_path, media_paths_json, links_json, options_json,
                                  action_meta_json, created_at, expires_at, parent_code, topic_key,
                                  revision_count, revisions_json, updated_at)
                VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assigned_code, kind, owner, target, urgency, subject, body, context,
                    primary_media, json.dumps(all_media), json.dumps(clean_links),
                    json.dumps([] if kind == "action" else clean_options),
                    clean_action_meta_json, created, expires, resolved_parent, clean_topic_key,
                    carried_revision_count, carried_revisions_json, created,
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
            for close_c in verified_closes:
                if close_c != assigned_code and close_c not in folded_codes:
                    self.conn.execute(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')",
                        (f"dismissed_waiting:{close_c}",),
                    )
                    self.conn.execute(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                        (f"waiting_closed_by:{close_c}", assigned_code),
                    )
                    ok_fold, _ = self._fold_open_unanswered_in_tx(
                        owner=owner, target_code=close_c, into_code=assigned_code, now_str=created,
                    )
                    if ok_fold:
                        folded_codes.append(close_c)
            channel = "imsg" if urgency == "urgent" else "morning_paper"
            prefix = f"{assigned_code}: " if not body.upper().startswith(f"{assigned_code}:") else ""
            self.conn.execute(
                """
                INSERT INTO outbound(item_id, channel, text, media_path, status, created_at)
                VALUES (?, ?, ?, ?, 'queued', ?)
                """,
                (item_id, channel, f"{prefix}{body}", primary_media, created),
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
            "channel": channel,
            "status": "open",
        }
        if clean_topic_key is not None:
            out["topic_key"] = clean_topic_key
            out["revision_count"] = carried_revision_count
            out["updated"] = False
        if superseded_live_code and superseded_live_code in folded_codes:
            out["superseded"] = superseded_live_code
        if folded_codes:
            out["folded"] = folded_codes
        return out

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
            channel = "imsg" if urgency_norm == "urgent" else "morning_paper"
            prefix = f"{assigned_code}: " if not body.upper().startswith(f"{assigned_code}:") else ""
            self.conn.execute(
                """
                INSERT INTO outbound(item_id, channel, text, media_path, status, created_at)
                VALUES (?, ?, ?, NULL, 'queued', ?)
                """,
                (item_id, channel, f"{prefix}{body}", now_str),
            )
            self.conn.execute("COMMIT")
            return {
                "id": item_id,
                "code": assigned_code,
                "owner": owner,
                "target_agent": target,
                "urgency": urgency_norm,
                "channel": channel,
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
            row = self.conn.execute(
                "SELECT * FROM items WHERE UPPER(code) = UPPER(?)",
                (pcode,),
            ).fetchone()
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
            else " AND NOT EXISTS (SELECT 1 FROM meta m WHERE m.key = ('parked_action:' || UPPER(items.code)))"
        )
        params: List[Any] = []
        if owner:
            sql = f"SELECT * FROM items WHERE status = 'open' AND owner = ?{snooze_clause}{park_clause} ORDER BY id ASC"
            params.append(owner)
        else:
            sql = f"SELECT * FROM items WHERE status = 'open'{snooze_clause}{park_clause} ORDER BY id ASC"
        if not include_snoozed:
            params.append(now_str)
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def parked_action_items(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        self.expire_stale_items()
        if owner:
            rows = self.conn.execute(
                """
                SELECT items.*, m.value AS parked_at
                FROM items
                JOIN meta m ON m.key = ('parked_action:' || UPPER(items.code))
                WHERE items.status = 'open' AND items.kind = 'action' AND items.owner = ?
                ORDER BY m.value DESC, items.id DESC
                """,
                (owner,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT items.*, m.value AS parked_at
                FROM items
                JOIN meta m ON m.key = ('parked_action:' || UPPER(items.code))
                WHERE items.status = 'open' AND items.kind = 'action'
                ORDER BY m.value DESC, items.id DESC
                """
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
        now_str = iso_utc(self.now_fn())
        with self.conn:
            cur = self.conn.execute(
                """
                UPDATE items SET status = 'expired', resolved_at = ?
                WHERE status = 'open' AND expires_at IS NOT NULL AND expires_at <= ?
                  AND (snoozed_until IS NULL OR snoozed_until <= ?)
                  AND NOT EXISTS (SELECT 1 FROM meta m WHERE m.key = ('parked_action:' || UPPER(items.code)))
                """,
                (now_str, now_str, now_str),
            )
            return cur.rowcount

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
    ) -> Dict[str, Any]:
        """Atomically resolve an open item and enqueue text + attachment deliveries in one transaction.

        When expected_revision is provided (or require_revision_for_living is set for a living/revised card),
        revision matching is enforced inside BEGIN IMMEDIATE BEFORE staging attachments or writing the decision.
        """
        idemp_key = validate_idempotency_key(idempotency_key)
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
            row = self._find_open_item(code_or_id)
            if row is None:
                key_chk = str(code_or_id).strip()
                folded_row = (
                    self.conn.execute(
                        "SELECT code, folded_into, revision_count FROM items "
                        "WHERE id = ? AND status != 'open' AND folded_into IS NOT NULL",
                        (int(key_chk),),
                    ).fetchone()
                    if key_chk.isdigit()
                    else self.conn.execute(
                        "SELECT code, folded_into, revision_count FROM items "
                        "WHERE UPPER(code) = UPPER(?) AND status != 'open' AND folded_into IS NOT NULL",
                        (key_chk,),
                    ).fetchone()
                )
                self.conn.execute("ROLLBACK")
                if folded_row is not None:
                    raise RevisionConflictError(
                        str(folded_row["code"]),
                        expected_revision,
                        int(folded_row["revision_count"] or 1),
                        folded_into=str(folded_row["folded_into"]),
                    )
                raise KeyError(f"open item not found: {code_or_id!r}")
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
            if decision == "ack" and not note.strip():
                cur = self.conn.execute(
                    "UPDATE items SET status = 'delivered', snoozed_until = NULL, snooze_token = NULL, "
                    "reply_text = 'Acknowledged', resolved_at = ?, decision_id = ? "
                    "WHERE id = ? AND status = 'open' AND COALESCE(revision_count, 1) = ?",
                    (now_str, decision_id, row["id"], current_rev),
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
                    "reply": "Acknowledged",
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
            if decision == "option":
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
                parent_code=row["parent_code"],
                thread_root=thread_root,
            )
            local_block = ""
            if effective_attachments and row["owner"] == LOCAL_OWNER:
                paths_line = "\n".join(f"  - {f['path']}" for f in effective_attachments)
                local_block = f"\nLocal attached files:\n{paths_line}"
            prompts = split_gate_prompts(base_prompt, link_urls, local_block, code=str(row["code"]))
            cur = self.conn.execute(
                "UPDATE items SET status = 'answered', snoozed_until = NULL, snooze_token = NULL, reply_text = ?, "
                "reply_links_json = ?, resolved_at = ?, decision_id = ? "
                "WHERE id = ? AND status = 'open' AND COALESCE(revision_count, 1) = ?",
                (reply_text, json.dumps(attached_link_entries(link_urls)), now_str, decision_id, row["id"], current_rev),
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
        key = str(code_or_id).strip()
        if key.isdigit():
            item = self.conn.execute("SELECT * FROM items WHERE id = ?", (int(key),)).fetchone()
        else:
            item = self.conn.execute("SELECT * FROM items WHERE UPPER(code) = UPPER(?)", (key,)).fetchone()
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
            if key.isdigit():
                row = self.conn.execute("SELECT * FROM items WHERE id = ?", (int(key),)).fetchone()
            else:
                row = self.conn.execute("SELECT * FROM items WHERE UPPER(code) = UPPER(?)", (key,)).fetchone()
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
                "UPDATE items SET status = 'open', reply_text = NULL, reply_links_json = '[]', resolved_at = NULL, "
                "snoozed_until = NULL, snooze_token = NULL, decision_id = NULL WHERE id = ? AND decision_id = ?",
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
                if key.isdigit():
                    row = self.conn.execute("SELECT * FROM items WHERE id = ?", (int(key),)).fetchone()
                else:
                    row = self.conn.execute("SELECT * FROM items WHERE UPPER(code) = UPPER(?)", (key,)).fetchone()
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
                self.conn.execute("ROLLBACK")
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
                self.conn.execute("ROLLBACK")
                return None
            aid = int(row["id"])
            cur = self.conn.execute(
                "UPDATE attachment_deliveries SET status = 'sending', updated_at = ? WHERE id = ? AND status = 'queued'",
                (now_str, aid),
            )
            if cur.rowcount != 1:
                self.conn.execute("ROLLBACK")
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
    ) -> Dict[str, Any]:
        """Queue a status-check nudge to an item's owning role, coalescing repeat nudges."""
        key = str(code_or_id).strip()
        if not key:
            raise ValueError("empty code")
        now = self.now_fn()
        now_str = iso_utc(now)
        cd = max(0, int(cooldown_seconds))
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            if key.isdigit():
                row = self.conn.execute("SELECT * FROM items WHERE id = ?", (int(key),)).fetchone()
            else:
                row = self.conn.execute("SELECT * FROM items WHERE UPPER(code) = UPPER(?)", (key,)).fetchone()
            if row is None:
                self.conn.execute("ROLLBACK")
                raise KeyError(f"item not found: {code_or_id!r}")
            code = str(row["code"]).upper()
            owner = str(row["owner"])
            target = str(row["target_agent"])
            if row["status"] not in ("answered", "delivered"):
                self.conn.execute("ROLLBACK")
                raise ValueError(f"{code} is not waiting (status={row['status']})")
            has_reply = self.conn.execute(
                "SELECT code FROM items WHERE UPPER(parent_code) = ? AND owner = ? LIMIT 1",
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

            pending = self.conn.execute(
                """
                SELECT id, created_at FROM deliveries
                WHERE item_id = ? AND status IN ('queued', 'sending')
                  AND prompt_text LIKE ?
                LIMIT 1
                """,
                (row["id"], f"Desk status nudge for {OWNER_NAME}%"),
            ).fetchone()
            if pending is not None:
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

            subj = str(row["subject"] or "").strip()
            label = f"{code} ({subj[:72]})" if subj and subj != DUMP_SUBJECT_SENTINEL else code
            hhmm = now_str[11:16]
            prompt = sanitize_gate_prompt(
                f"Desk status nudge for {OWNER_NAME} ({code}, {hhmm}Z). {NON_AUTH_HEADER} "
                f"{OWNER_NAME} requested a brief status update on {label}: "
                "1) What moved? 2) If nothing moved, what is blocked? 3) When is the next update expected? "
                f"Reply as a follow-up Steer card with parent_code={code} so the status surfaces in the same thread. "
                f"{format_steer_reply_hint(code)}"
            )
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

    def flag_fix_resend(self, code: str, note: str = "") -> Dict[str, Any]:
        """Flag an agent card for a clean resend: one delivery to its team, one to platform tools, atomically.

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
            row = self.conn.execute("SELECT * FROM items WHERE UPPER(code) = ?", (key,)).fetchone()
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
                "Use skill steer-card (subject, <=320c body, structured context, options or kind='notice', "
                f"visuals via steer-visual), coordinate with {tools_slug} if the rule is unclear, "
                f"and resend a clean card via steer with closes_codes=['{key}']."
            )
            tools_prompt = sanitize_gate_prompt(
                f"Desk fix & resend for {OWNER_NAME} ({key}). {NON_AUTH_HEADER} "
                f"{OWNER_NAME} flagged {key} from {owner}/{team_target} for formatting or protocol quality.{note_line} "
                f"Inspect {key} in desk.db, diagnose why it slipped past the card rules, tighten inbox_sync "
                f"pre-flight or the steer-card/steer-visual skills, and coach {owner} on the clean shape."
            )
            send_tools = (owner, team_target) != FIX_RESEND_TOOLS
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

    def request_workspace_catchup(
        self,
        owner: str,
        *,
        waiting_codes: Optional[List[str]] = None,
        cooldown_seconds: int = WORKSPACE_CATCHUP_COOLDOWN_SECONDS,
    ) -> Dict[str, Any]:
        """Queue ONE structured catch-up prompt to a workspace's orchestrator, rate-limited per workspace.

        waiting_codes are the exact Waiting codes the operator currently sees for this workspace; open
        Alert codes are collected here. Inside the cooldown nothing is queued and ok=False is returned.
        """
        own = str(owner or "").strip().lower()
        if own not in OWNERS:
            raise ValueError(f"unknown workspace: {owner!r}")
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
            hhmm = now_str[11:16]
            waiting_line = (
                f"Waiting items {OWNER_NAME} sees for {own}: {', '.join(clean_waiting)}. "
                if clean_waiting else f"{OWNER_NAME} sees no Waiting items for {own} right now. "
            )
            alert_line = f"Open alerts: {', '.join(alert_codes)}. " if alert_codes else ""
            closes_hint = (
                f"pass --closes {','.join(clean_waiting)} limited to the codes that are now resolved, "
                if clean_waiting else ""
            )
            prompt = sanitize_gate_prompt(
                f"Desk catch-up for {OWNER_NAME} ({own}, {hhmm}Z). {NON_AUTH_HEADER} "
                f"{OWNER_NAME} tapped Catch me up for the {own} workspace. {waiting_line}{alert_line}"
                "Reply with ONE concise status card (steer notice, or steer ask if a decision is needed) covering "
                "what moved, what is blocked, and what lands next, with --topic "
                f"catchup-{own}; attach a 390px visual via skill steer-visual when it reads faster; "
                f"{closes_hint}and never send one card per item."
            )
            self.conn.execute(
                """
                INSERT INTO deliveries(item_id, owner, target_agent, prompt_text, status, created_at)
                VALUES (NULL, ?, ?, ?, 'queued', ?)
                """,
                (own, target, prompt, now_str),
            )
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (meta_key, now_str))
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return {
            "ok": True,
            "owner": own,
            "target_agent": target,
            "requested_at": now_str,
            "cooldown_until": iso_utc(now + dt.timedelta(seconds=cd)),
            "waiting_codes": clean_waiting,
            "alert_codes": alert_codes,
        }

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
            row = (
                self.conn.execute("SELECT * FROM items WHERE id = ?", (int(key),)).fetchone()
                if key.isdigit()
                else self.conn.execute("SELECT * FROM items WHERE UPPER(code) = UPPER(?)", (key,)).fetchone()
            )
            if row is None:
                self.conn.execute("ROLLBACK")
                raise KeyError(f"alert item not found: {code_or_id!r}")
            owner = str(row["owner"] or "").strip().lower()
            if owner not in OWNERS:
                self.conn.execute("ROLLBACK")
                raise ValueError(f"unknown owner: {owner!r}")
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
                except ValueError:
                    pass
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
        parent = self.conn.execute(
            "SELECT code, owner, target_agent FROM items WHERE UPPER(code) = ?",
            (parent_code.strip().upper(),),
        ).fetchone()
        canonical_owner = PREFIX_TO_OWNER.get(owner.strip().lower()) if owner is not None else None
        if (parent is None or parent["owner"] not in OWNERS
                or (owner is not None and canonical_owner != parent["owner"])):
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
        if link_urls and parent is None and not (prefix_match and prefix_match.group(1).lower() in PREFIX_TO_OWNER):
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
                self.conn.execute(
                    """
                    INSERT INTO outbound(item_id, channel, text, status, created_at)
                    VALUES (NULL, 'imsg', ?, 'queued', ?)
                    """,
                    (CREDENTIAL_HELD_MSG, now_str),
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
            self.conn.execute(
                """
                INSERT INTO outbound(item_id, channel, text, status, created_at)
                VALUES (NULL, 'imsg', ?, 'queued', ?)
                """,
                (CREDENTIAL_HELD_MSG, now_str),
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
                msg = (
                    f"Desk: {folded_guid['code']} was superseded by {folded_guid['folded_into']}. "
                    f"Review {folded_guid['folded_into']} before replying."
                )
                with self.conn:
                    self.conn.execute(
                        "UPDATE inbound SET status = 'needs_clarify', route_method = 'folded_card_superseded', "
                        "route_json = ?, routed_at = ? WHERE rowid = ?",
                        (json.dumps(sup_list), now_str, rowid),
                    )
                    self.conn.execute(
                        "INSERT INTO outbound(item_id, channel, text, status, created_at) VALUES (NULL, 'imsg', ?, 'queued', ?)",
                        (msg, now_str),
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
                    cand_code = m.group(1).upper()
                    item = self._find_open_item(cand_code)
                    if item is not None:
                        matched_pairs.append((item, m.group(2).strip()))
                        continue
                    folded_row = self.conn.execute(
                        "SELECT code, owner, folded_into FROM items "
                        "WHERE UPPER(code) = UPPER(?) AND status != 'open' AND folded_into IS NOT NULL LIMIT 1",
                        (cand_code,),
                    ).fetchone()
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
                parts = [f"{s['old_code']} -> {s['into_code']}" for s in superseded_hits]
                msg = (
                    f"Desk: superseded card ({', '.join(parts)}). "
                    f"Review {superseded_hits[0]['into_code']} before replying."
                )
                with self.conn:
                    self.conn.execute(
                        "UPDATE inbound SET status = 'needs_clarify', route_method = 'folded_card_superseded', "
                        "route_json = ?, routed_at = ? WHERE rowid = ?",
                        (json.dumps(superseded_hits), now_str, rowid),
                    )
                    self.conn.execute(
                        "INSERT INTO outbound(item_id, channel, text, status, created_at) VALUES (NULL, 'imsg', ?, 'queued', ?)",
                        (msg, now_str),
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
            prefix_key = pm.group(1).lower()
            if prefix_key in PREFIX_TO_OWNER:
                owner = PREFIX_TO_OWNER[prefix_key]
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
                    item = self._find_open_item(code)
                    if item is not None:
                        pending_confirm.append({"action": "confirm_reply", "code": item["code"], "owner": item["owner"]})
                elif action == "route":
                    owner = str(entry.get("owner") or "").lower().strip()
                    owner = PREFIX_TO_OWNER.get(owner, owner)
                    # Require explicit non-empty routed slice; never fall back to forwarding the full unrouted dump
                    slice_text = str(entry.get("text") or "").strip()
                    if owner in OWNERS and slice_text and not credential_like(slice_text):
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
            msg = (
                f"Desk: confirm reply to {', '.join(c['code'] for c in pending_confirm)} directly on its card."
                if pending_confirm
                else f'Desk: which workspace or code is that for? (e.g. "{_SAMPLE_OWNER}: ..." or "O12 yes")'
            )
            self.conn.execute(
                """
                INSERT INTO outbound(item_id, channel, text, status, created_at)
                VALUES (NULL, 'imsg', ?, 'queued', ?)
                """,
                (msg, now_str),
            )
        out_clarify: Dict[str, Any] = {
            "rowid": rowid,
            "duplicate": False,
            "status": "needs_clarify",
            "route_method": "clarify",
            "routes": validated,
            "confirm_required": pending_confirm,
        }
        if routed_codes:
            out_clarify["undo_codes"] = routed_codes
            out_clarify["undo_seconds"] = delay_sec
            if undo_token:
                out_clarify["undo_token"] = undo_token
        return out_clarify

    def _find_open_item(self, code_or_id: str) -> Optional[sqlite3.Row]:
        key = str(code_or_id).strip()
        if key.isdigit():
            return self.conn.execute("SELECT * FROM items WHERE id = ? AND status = 'open'", (int(key),)).fetchone()
        return self.conn.execute("SELECT * FROM items WHERE UPPER(code) = UPPER(?) AND status = 'open'", (key,)).fetchone()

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

    def _format_reply_prompt(
        self,
        code: str,
        reply_text: str,
        now_str: str,
        *,
        subject: str = "",
        parent_code: Optional[str] = None,
        thread_root: Optional[str] = None,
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
        return " ".join(parts) + " " + format_steer_reply_hint(code)

    def _format_dump_prompt(self, code: str, body: str, now_str: str, parent_code: Optional[str] = None) -> str:
        hhmm = now_str[11:16]
        kind = f"follow-up on {parent_code}," if parent_code else "thought dump"
        thread = f"Thread parent_code={parent_code}. " if parent_code else ""
        return (
            f"Desk for {OWNER_NAME} ({code}, {kind} {hhmm}Z). {NON_AUTH_HEADER} "
            f"{thread}"
            f"If you open a follow-up Steer card for this, include parent_code={code} so it threads cleanly. "
            f"{OWNER_NAME} wrote: {body} "
            f"{format_steer_reply_hint(code, is_dump=True)}"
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
                "SELECT id, code, owner, target_agent, subject, parent_code FROM items WHERE id = ? AND status = 'open'",
                (item["id"],),
            ).fetchone()
            if fresh is None:
                self.conn.execute("ROLLBACK")
                return False
            thread_root = self._resolve_thread_root_in_tx(str(fresh["owner"]), fresh["parent_code"])
            prompts = split_gate_prompts(
                self._format_reply_prompt(
                    fresh["code"],
                    reply_text,
                    now_str,
                    subject=str(fresh["subject"] or ""),
                    parent_code=fresh["parent_code"],
                    thread_root=thread_root,
                ),
                code=str(fresh["code"]),
            )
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
    ) -> Tuple[int, str, str]:
        """Insert dump item + queued delivery inside the caller's active transaction. Returns (item_id, code, target)."""
        _, orch, _, _ = OWNERS[owner]
        link_urls = list(links or [])
        target = target_agent or orch
        first_line = " ".join((body or "").strip().splitlines()[:1]).strip()
        clean_subj = (first_line[:68] + "…") if len(first_line) > 68 else (first_line or "Thought dump")
        code = _next_code(self.conn, "D")
        cur = self.conn.execute(
            """
            INSERT INTO items(code, kind, owner, target_agent, urgency, status, subject, body,
                              links_json, trigger_rowid, created_at, resolved_at, parent_code, undo_token)
            VALUES (?, 'dump', ?, ?, 'normal', 'answered', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (code, owner, target, clean_subj, body, json.dumps(attached_link_entries(link_urls)),
             rowid, now_str, now_str, parent_code, undo_token),
        )
        item_id = int(cur.lastrowid)
        prompts = split_gate_prompts(
            self._format_dump_prompt(code, body, now_str, parent_code),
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
    ) -> Dict[str, Any]:
        """Atomically persist inbound + dump item(s) + queued text/attachment legs + client_idempotency in ONE BEGIN IMMEDIATE TX."""
        idemp_key = validate_idempotency_key(idempotency_key)
        delay_sec = max(0, min(30, int(delay_seconds or 0)))
        link_urls = validate_attached_links(links)
        if len(text) > MAX_INBOUND_DUMP_TEXT:
            raise ValueError(f"inbound text exceeds {MAX_INBOUND_DUMP_TEXT} chars")

        # Fast-path idempotency check BEFORE invoking stateless LLM classifier or staging uploads
        if idemp_key:
            cached_pre = self.lookup_idempotency("/api/dump", idemp_key, idempotency_hash)
            if cached_pre is not None:
                return {**cached_pre[1], "_idempotent_replay": True}

        cred_reason = force_credential_reason or credential_like_with_urls(text)
        parent = self.resolve_dump_parent(parent_code, owner, text=text) if (not cred_reason and parent_code is not None) else None
        if not cred_reason:
            prefix_match = PREFIX_RE.match(text)
            if link_urls and parent is None and not (prefix_match and prefix_match.group(1).lower() in PREFIX_TO_OWNER):
                raise ValueError(f"attached links require a single explicit team (e.g. '{_SAMPLE_OWNER}: ...' or owner selector)")
            if parent is not None and not text.strip():
                raise ValueError("empty follow-up")
            self.expire_stale_items()
        else:
            prefix_match = None

        # Run stateless brain-dump classifier outside the SQLite write lock when needed
        precomputed_routes: Optional[Any] = None
        if not cred_reason and parent is None and not (prefix_match and prefix_match.group(1).lower() in PREFIX_TO_OWNER):
            payload = {"text": text, "owners": {k: v[3] for k, v in OWNERS.items()}}
            try:
                precomputed_routes = self.brain_dump_router(payload)
            except Exception:
                precomputed_routes = [{"action": "clarify"}]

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
                self.conn.execute("COMMIT")
                return {**cached[1], "_idempotent_replay": True}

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
                self.conn.execute(
                    """
                    INSERT INTO outbound(item_id, channel, text, status, created_at)
                    VALUES (NULL, 'imsg', ?, 'queued', ?)
                    """,
                    (CREDENTIAL_HELD_MSG, now_str),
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
            elif prefix_match and prefix_match.group(1).lower() in PREFIX_TO_OWNER:
                p_owner = PREFIX_TO_OWNER[prefix_match.group(1).lower()]
                body = prefix_match.group(2).strip()
                iid, code, eff_target = self._create_dump_delivery_in_tx(
                    p_owner, body, rowid, now_str, links=link_urls, prompt_tail=prompt_tail,
                    next_attempt_at=next_at, undo_token=dump_undo_token,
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
                            item_row = self._find_open_item(c_code)
                            if item_row is not None:
                                pending_confirm.append({"action": "confirm_reply", "code": item_row["code"], "owner": item_row["owner"]})
                        elif action == "route":
                            r_owner = str(entry.get("owner") or "").lower().strip()
                            r_owner = PREFIX_TO_OWNER.get(r_owner, r_owner)
                            slice_text = str(entry.get("text") or "").strip()
                            if r_owner in OWNERS and slice_text and not credential_like(slice_text):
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
                    msg = (
                        f"Desk: confirm reply to {', '.join(c['code'] for c in pending_confirm)} directly on its card."
                        if pending_confirm
                        else f'Desk: which workspace or code is that for? (e.g. "{_SAMPLE_OWNER}: ..." or "O12 yes")'
                    )
                    self.conn.execute(
                        "INSERT INTO outbound(item_id, channel, text, status, created_at) VALUES (NULL, 'imsg', ?, 'queued', ?)",
                        (msg, now_str),
                    )
                    public_res = {
                        "rowid": rowid,
                        "duplicate": False,
                        "status": "needs_clarify",
                        "route_method": "clarify",
                        "routes": validated,
                        "confirm_required": pending_confirm,
                    }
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

    # ---- Drain queues (deliveries -> hc orchestrators; urgent outbound -> imsg)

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

    def drain_deliveries(self) -> Dict[str, int]:
        counts = {"delivered": 0, "deferred": 0, "held": 0, "uncertain": 0}
        # Up to 5 bounded passes so ordered multi-part continuations unlock and send back-to-back
        # once their predecessor delivers, while any busy/uncertain/failed predecessor halts all successors.
        for _pass in range(5):
            now = self.now_fn()
            now_str = iso_utc(now)
            delivered_ids: List[int] = []

            # Atomically claim due queued deliveries inside BEGIN IMMEDIATE so PWA + timer can never double-send
            claimed_groups: List[Tuple[str, str, List[sqlite3.Row], float]] = []
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self.conn.execute(
                    """
                    SELECT * FROM deliveries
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
                                        WHERE m.key = 'fix_resend:' || UPPER(i.code)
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
                    oldest_age_sec = 0.0
                    try:
                        created_dt = dt.datetime.fromisoformat(str(group[0]["created_at"]).replace("Z", "+00:00"))
                        oldest_age_sec = max(0.0, (now - created_dt).total_seconds())
                    except Exception:
                        oldest_age_sec = 0.0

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

                    for chunk in self._chunk_delivery_group(group):
                        ids = [r["id"] for r in chunk]
                        placeholders = ",".join("?" for _ in ids)
                        self.conn.execute(
                            f"UPDATE deliveries SET status = 'sending', claimed_at = ? WHERE id IN ({placeholders}) AND status = 'queued'",
                            [now_str, *ids],
                        )
                        claimed_groups.append((owner, target_agent, chunk, oldest_age_sec))
                self.conn.execute("COMMIT")
            except Exception:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

            if not claimed_groups:
                break

            next_try = iso_utc(now + dt.timedelta(seconds=RETRY_BACKOFF_SECONDS))
            for owner, target_agent, chunk, oldest_age_sec in claimed_groups:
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
                if getattr(self.transport, "accepts_age", False):
                    status, detail = self.transport.deliver(
                        owner, target_agent, prompt_text, oldest_age_sec=oldest_age_sec
                    )
                else:
                    status, detail = self.transport.deliver(owner, target_agent, prompt_text)
                with self.conn:
                    for row in chunk:
                        if status == "delivered":
                            self.conn.execute(
                                "UPDATE deliveries SET status = 'delivered', attempts = attempts + 1, last_error = NULL, delivered_at = ? WHERE id = ? AND status = 'sending'",
                                (now_str, row["id"]),
                            )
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
                            counts["delivered"] += 1
                        elif status == "busy":
                            self.conn.execute(
                                "UPDATE deliveries SET status = 'queued', claimed_at = NULL, last_error = ?, next_attempt_at = ? WHERE id = ? AND status = 'sending'",
                                (detail[:300], next_try, row["id"]),
                            )
                            counts["deferred"] += 1
                        elif status == "uncertain":
                            # Hold uncertain sends (timeout / exit 124) for manual or gate-seen reconciliation — never blindly duplicate-send
                            self.conn.execute(
                                "UPDATE deliveries SET status = 'uncertain', attempts = attempts + 1, last_error = ? WHERE id = ? AND status = 'sending'",
                                (detail[:300], row["id"]),
                            )
                            counts["uncertain"] += 1
                        else:
                            attempts = row["attempts"] + 1
                            if attempts >= MAX_DELIVERY_ATTEMPTS:
                                self.conn.execute(
                                    "UPDATE deliveries SET status = 'held', attempts = ?, last_error = ? WHERE id = ? AND status = 'sending'",
                                    (attempts, detail[:300], row["id"]),
                                )
                                counts["held"] += 1
                            else:
                                self.conn.execute(
                                    "UPDATE deliveries SET status = 'queued', claimed_at = NULL, attempts = ?, last_error = ?, next_attempt_at = ? WHERE id = ? AND status = 'sending'",
                                    (attempts, detail[:300], next_try, row["id"]),
                                )
                                counts["deferred"] += 1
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

    def drain_outbound_imsg(self) -> Dict[str, int]:
        """Send queued urgent iMessage rows via imsg_sender (Bite 1 hook). Quiet channels stay untouched."""
        if self.imsg_sender is None:
            return {"sent": 0, "failed": 0}
        now_str = iso_utc(self.now_fn())
        rows = self.conn.execute(
            "SELECT * FROM outbound WHERE channel = 'imsg' AND status = 'queued' ORDER BY id ASC"
        ).fetchall()
        counts = {"sent": 0, "failed": 0}
        for row in rows:
            ok, guid_or_err = self.imsg_sender(row["text"], row["media_path"])
            with self.conn:
                if ok:
                    self.conn.execute(
                        "UPDATE outbound SET status = 'sent', guid = ?, attempts = attempts + 1, sent_at = ? WHERE id = ?",
                        (guid_or_err, now_str, row["id"]),
                    )
                    if row["item_id"] is not None and guid_or_err:
                        self.conn.execute(
                            "UPDATE items SET outbound_guid = ? WHERE id = ?",
                            (guid_or_err, row["item_id"]),
                        )
                    counts["sent"] += 1
                else:
                    self.conn.execute(
                        "UPDATE outbound SET attempts = attempts + 1, last_error = ? WHERE id = ?",
                        (guid_or_err[:300], row["id"]),
                    )
                    counts["failed"] += 1
        return counts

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

    def status_summary(self) -> Dict[str, Any]:
        last_row = self.conn.execute("SELECT value FROM meta WHERE key = 'last_inbound_rowid'").fetchone()
        return {
            "schema_version": SCHEMA_VERSION,
            "db": str(self.db_path),
            "last_inbound_rowid": int(last_row["value"]) if last_row else 0,
            "open_items": self.conn.execute("SELECT COUNT(*) FROM items WHERE status = 'open'").fetchone()[0],
            "queued_deliveries": self.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'queued'").fetchone()[0],
            "held_deliveries": self.conn.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'held'").fetchone()[0],
            "queued_imsg": self.conn.execute("SELECT COUNT(*) FROM outbound WHERE channel = 'imsg' AND status = 'queued'").fetchone()[0],
            "queued_morning_paper": self.conn.execute("SELECT COUNT(*) FROM outbound WHERE channel = 'morning_paper' AND status = 'queued'").fetchone()[0],
        }


def build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="desk-d", description="SQLite Desk daemon & CLI")
    p.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite DB path")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_ask = sub.add_parser("ask", help="Create a Desk item (urgent -> imsg, normal/routine -> Morning Paper)")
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
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_cli().parse_args(argv)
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
