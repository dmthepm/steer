#!/usr/bin/env python3
"""inbox_sync.py: Periodic background sync for Steer (run by desk-drain.timer every 30s).

1. Opt-in only (`--legacy-ledger`): syncs open items from an optional legacy ledger.json into desk.db.
2. Ingests rich `desk-card` JSON drops sent by workspace agents via `prompt-platform --file`
   under the configured inbox directory (zero sudo, preserves UID isolation).
3. Fires native iOS Web Push notifications for every brand-new card that arrives.
4. Drains queued hc/gate-prompt deliveries so busy orchestrators never miss a decision.
"""

from __future__ import annotations

import argparse
import datetime as dt
import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desk_d
import steer_config
try:
    import legacy_bridge
except ImportError:
    legacy_bridge = None  # Optional in standalone public Steer releases
import webpush

_RT_CFG = dict(steer_config.get_config().get("runtime") or {})
DEFAULT_INBOX_DIR = Path(
    os.environ.get("STEER_INBOX_DIR") or str(_RT_CFG.get("inbox_dir") or "~/.local/state/steer/inbox")
).expanduser()
DEFAULT_MEDIA_DIR = Path.home() / ".local/state/desk/media"
DEFAULT_WORKSPACE_PROJECTS_CACHE = Path.home() / ".local/state/desk/workspace-projects.json"
DEFAULT_SNAPSHOT_BASE_DIR = Path(
    os.environ.get("STEER_SNAPSHOT_DIR") or str(_RT_CFG.get("snapshot_dir") or "/run/steer-users")
)
SNAPSHOT_FILENAME = "steer-cards.json"
SNAPSHOT_RECENT_DAYS = 7
SNAPSHOT_MAX_CARDS = 100
SNAPSHOT_BUSINESS_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")

WORKSPACE_PR_RE = re.compile(r"(?:\bPR\s*#?|\bApp\s+PR\s*#)(\d{3,5})\b", re.IGNORECASE)
MAX_DIAGRAM_BYTES = 6 * 1024 * 1024
MAX_INLINE_IMAGE_BYTES = 3 * 1024 * 1024
MAX_CARD_JSON_BYTES = 8 * 1024 * 1024
MAX_MEDIA_FILE_BYTES = 25 * 1024 * 1024
ALLOWED_INLINE_IMAGE_MIMES: Dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}
PNG_SIG = b"\x89PNG\r\n\x1a\n"
JPEG_SIG = b"\xff\xd8\xff"
# Self-contained diagram fields, by written extension; the short aliases are accepted under the same cap (HS57).
DIAGRAM_FIELDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = ((".svg", ("diagram_svg", "svg")), (".html", ("diagram_html", "html")))
# Visual keys Steer cannot render. With no verified media they would vanish silently, so the card bounces (D73).
UNRECOGNIZED_MEDIA_KEYS = ("image_base64", "png_base64", "jpg_base64", "image", "images", "attachments", "diagram")
# Status/FYI subject prefixes that should render [Got it] (kind='notice'), not [Yes]/[No], when no question/approval is asked (CS158/CS159).
STATUS_SUBJECT_RE = re.compile(r"^(?:status[ \t]+update|fyi|update|locked[ \t]+in)[ \t]*[:\-–—]", re.IGNORECASE)
ACTION_APPROVAL_RE = re.compile(
    r"\b(?:approve|approval|confirm|revoke|deploy|delete|publish|spend|merge|ship|proceed|authorize|allow"
    r"|push|restart|rotate|enable|disable|sign[- ]off|permission|consent|reply|please)\b",
    re.IGNORECASE,
)
# Single-line prefix matchers (applied per stripped line; strictly O(N), zero multiline backtracking).
PROSE_OPTION_LINE_A_RE = re.compile(
    r"^(?:[-*•][ \t]+)?(?:\*\*)?option[ \t]+A(?:\*\*)?(?:[ \t]*\([^)\n]{1,40}\))?[ \t]*[:\-–—\)]",
    re.IGNORECASE,
)
PROSE_OPTION_LINE_B_RE = re.compile(
    r"^(?:[-*•][ \t]+)?(?:\*\*)?option[ \t]+B(?:\*\*)?(?:[ \t]*\([^)\n]{1,40}\))?[ \t]*[:\-–—\)]",
    re.IGNORECASE,
)
PROSE_AB_CTA_RE = re.compile(
    r"\b(?:tap|pick|choose|select|reply(?:[ \t]+with)?)[ \t]+(?:option[ \t]+)?A[ \t]*(?:/|or)[ \t]*(?:option[ \t]+)?B\b",
    re.IGNORECASE,
)
# Open-ended WH-interrogative clauses that cannot be answered [Yes]/[No] when options=[] (CS222).
# Applied per short stripped clause; strictly O(N) with zero nested quantifiers.
OPEN_ENDED_QUESTION_RE = re.compile(
    r"^(?:"
    r"(?:how|what|where|who)[ \t]+(?:should|would|shall)[ \t]+(?:we|i|you|they|our|the|this|it)\b"
    r"|(?:how|what|where|who)[ \t]+do[ \t]+(?:you|we)[ \t]+(?:want|prefer|recommend|think[ \t]+we[ \t]+should)\b"
    r"|which[ \t]+[^?\n]{1,120}\?"
    r")",
    re.IGNORECASE,
)
# Wall-of-text context guard (HS134 / CS236): strictly linear per-line check outside fenced ``` blocks.
MAX_CONTEXT_HEADING_LINE_CHARS = 160
MAX_CONTEXT_PARAGRAPH_LINE_CHARS = 320
MAX_CONTEXT_BULLET_LINE_CHARS = 420
CONTEXT_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+", re.IGNORECASE)
CONTEXT_HEADING_RE = re.compile(r"^#{1,3}[ \t]+")
CONTEXT_BULLET_RE = re.compile(r"^[•\-*][ \t]+")
CONTEXT_QUOTE_RE = re.compile(r"^>[ \t]?")
ESCAPED_NEWLINE_MD_RE = re.compile(r"\\n(?:#{1,3}[ \t]|[•\-*][ \t]|>[ \t]?|\\n)")
MILESTONE_REF_RE = re.compile(r"\b(?:milestones?|M[1-9])\b", re.IGNORECASE)
PREFLIGHT_FIXES = {
    "missing-subject": "add a short 'subject' (the question or headline read first)",
    "invalid-options": "every item in 'options' must be a unique-key {'key':'A','label':'Short choice','recommended':true} "
    "(optional 'detail' string; do not put the letter in 'label' or use 'title'/'summary')",
    "single-option": "a question with one button is an FYI: send kind='notice', or give at least 2 options "
    "(or 0 options for a plain Yes/No question)",
    "prose-options": "do not list Option A/B choices as prose with options=[]: pass structured "
    "options=[{'key':'A','label':'...'},{'key':'B','label':'...'}] for selectable choices, "
    "or use kind='notice' only if purely informational",
    "status-as-question": "status-only updates with no question or approval needed should use "
    "kind='notice' (renders [Got it] instead of [Yes]/[No]); if a decision or approval is needed, "
    "phrase it as a clear question or pass structured options=[...]",
    "open-ended-question": "open-ended 'how/which/what' questions cannot be answered with [Yes]/[No]: "
    "pass >=2 structured options=[{'key':'A','label':'...','recommended':true},{'key':'B','label':'...'}]",
    "escaped-newlines-context": "context/body contains literal '\\n' characters instead of real line breaks: "
    "pass --context-file /tmp/ctx.md or bash $'...\\n...' so headings and bullets render cleanly",
    "wall-of-text-context": "break up long unbroken lines in 'context': use ## Headings (<=160 chars), - Key: Value bullets, "
    "> quote blocks for draft replies, and blank lines between short paragraphs "
    "(<=320 chars per paragraph line; <=420 chars per bullet/quote)",
    "missing-project-link": "card references Linear milestones/issues without a Linear project link: "
    "attach the Linear project URL via --link '<Project Name>=https://linear.app/<org>/project/<slug>'",
    "missing-context": "questions and decisions need real 'context' (the facts needed to decide, <800 chars)",
    "action-no-options": "action cards use native Done / Save for later / Reply controls — omit 'options'",
    "invalid-action-meta": "action_meta fields must be plain text with no local paths or credentials "
    "(unblocks <=240c, hint <=40c, steps <=12 items each <=220c)",
    "invalid-unicode": "the card JSON holds text that is not valid UTF-8 (an unpaired surrogate escape such as "
    "\\ud800); write plain UTF-8 text",
    "invalid-image": "image_b64/image_mime must be a valid base64-encoded PNG, JPEG, or WebP raster <= 3 MiB "
    "with matching magic bytes (never SVG or HTML)",
    "unrendered-media": "Steer cannot render image_base64/png_base64/jpg_base64/image/images/attachments/diagram: "
    "send native raster images via 'image_b64'+'image_mime' or gate-verified files listed in 'media', or diagrams via 'diagram_svg'/'diagram_html'",
}


def _has_prose_options(card: Dict[str, Any]) -> bool:
    has_a = False
    has_b = False
    for raw in (card.get("body"), card.get("context")):
        if not raw:
            continue
        for line in str(raw).splitlines():
            stripped = line.lstrip(" \t")
            if not stripped:
                continue
            if not has_a and PROSE_OPTION_LINE_A_RE.match(stripped):
                has_a = True
            elif not has_b and PROSE_OPTION_LINE_B_RE.match(stripped):
                has_b = True
            if has_a and has_b:
                return True
            if PROSE_AB_CTA_RE.search(stripped):
                return True
    return False


def _is_status_only_question(card: Dict[str, Any], subject: str) -> bool:
    subj = subject.strip()
    if not STATUS_SUBJECT_RE.match(subj):
        return False
    body = str(card.get("body") or "").strip()
    ctx = str(card.get("context") or "").strip()
    for text in (subj, body, ctx):
        if "?" in text or ACTION_APPROVAL_RE.search(text):
            return False
    return True


def _clause_is_open_ended(clause: str) -> bool:
    text = clause.strip()
    if "?" not in text:
        return False
    head = text.lstrip(" \t-*•([\"'“‘")
    if OPEN_ENDED_QUESTION_RE.match(head):
        return True
    for sep in (":", "—", "–", " - "):
        idx = head.rfind(sep)
        if idx != -1:
            after = head[idx + len(sep) :].lstrip(" \t\"'“‘")
            if "?" in after and OPEN_ENDED_QUESTION_RE.match(after):
                return True
    return False


def _is_open_ended_question(card: Dict[str, Any], subject: str) -> bool:
    subj = subject.strip()
    if "?" in subj:
        return _clause_is_open_ended(subj)
    body = str(card.get("body") or "").strip()
    if "?" not in body:
        return False
    q_pos = body.rfind("?")
    prefix = body[: q_pos + 1]
    start = 0
    for boundary in ("\n", ".", "!", "?"):
        pos = prefix.rfind(boundary, 0, q_pos)
        if pos + 1 > start:
            start = pos + 1
    return _clause_is_open_ended(prefix[start:])


def card_kind(raw_kind: Any) -> str:
    """Normalize a card kind exactly as DeskDaemon.create_item stores it (missing or unknown -> question)."""
    kind = str(raw_kind or "question").strip().lower()
    if kind in ("fyi", "ack"):
        return "notice"
    return kind if kind in ("question", "approval", "dump", "notice", "action") else "question"


def parse_card_options(raw_options: Any) -> Tuple[List[Dict[str, Any]], bool]:
    """Parse and validate card 'options'; return (valid_options, had_invalid).

    Fail-closed: ANY non-list value, malformed entry, missing/blank key or label,
    invalid recommended/detail type, or duplicate normalized key sets had_invalid=True
    so callers never silently drop or alter decision choices.
    """
    if raw_options is None:
        return [], False
    if not isinstance(raw_options, list):
        return [], True
    options: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    had_invalid = False
    for opt in raw_options:
        if not isinstance(opt, dict):
            had_invalid = True
            continue
        key = opt.get("key") or opt.get("id")
        if not isinstance(key, str) or not key.strip():
            had_invalid = True
            continue
        norm_key = key.strip().upper()[:8]
        if not norm_key or norm_key in seen_keys:
            had_invalid = True
            continue
        label = opt.get("label")
        if not isinstance(label, str) or not label.strip() or not isinstance(opt.get("recommended", False), bool):
            had_invalid = True
            continue
        if opt.get("detail") is not None and not isinstance(opt.get("detail"), str):
            had_invalid = True
            continue
        seen_keys.add(norm_key)
        options.append({**opt, "key": key})
    return options, had_invalid


def _has_escaped_newlines(card: Dict[str, Any]) -> bool:
    for field in ("context", "body"):
        raw = card.get(field)
        if not raw:
            continue
        text = str(raw)
        if "\\n" not in text:
            continue
        has_real_nl = "\n" in text
        in_code = False
        literal_nl_count = 0
        for raw_line in text.splitlines():
            trimmed = raw_line.strip()
            if trimmed.startswith("```"):
                in_code = not in_code
                continue
            if in_code:
                continue
            if ESCAPED_NEWLINE_MD_RE.search(trimmed):
                return True
            literal_nl_count += trimmed.count("\\n")
        if not has_real_nl and literal_nl_count >= 2:
            return True
    return False


def _has_wall_of_text_context(card: Dict[str, Any]) -> bool:
    raw_ctx = card.get("context")
    if not raw_ctx:
        return False
    in_code = False
    for raw_line in str(raw_ctx).splitlines():
        trimmed = raw_line.strip()
        if trimmed.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not trimmed:
            continue
        readable = CONTEXT_URL_RE.sub("https://link", trimmed)
        if CONTEXT_HEADING_RE.match(trimmed):
            if len(readable) > MAX_CONTEXT_HEADING_LINE_CHARS:
                return True
            continue
        if CONTEXT_BULLET_RE.match(trimmed) or CONTEXT_QUOTE_RE.match(trimmed):
            if len(readable) > MAX_CONTEXT_BULLET_LINE_CHARS:
                return True
        elif len(readable) > MAX_CONTEXT_PARAGRAPH_LINE_CHARS:
            return True
    return False


def decode_inline_raster_image(card: Dict[str, Any]) -> Optional[Tuple[str, bytes]]:
    """Validate optional native image_b64 + image_mime fields (PNG/JPEG/WebP <= 3 MiB, exact magic bytes)."""
    raw_b64 = card.get("image_b64")
    raw_mime = card.get("image_mime")
    if raw_b64 is None and raw_mime is None:
        return None
    if not isinstance(raw_b64, str) or not raw_b64.strip() or not isinstance(raw_mime, str) or not raw_mime.strip():
        raise ValueError("image_b64 and image_mime must both be non-empty strings")
    mime = raw_mime.strip().lower()
    ext = ALLOWED_INLINE_IMAGE_MIMES.get(mime)
    if not ext:
        raise ValueError(f"unsupported image_mime {mime!r}; allowed: image/png, image/jpeg, image/webp")
    b64_clean = "".join(raw_b64.split())
    max_b64_len = ((MAX_INLINE_IMAGE_BYTES + 2) // 3) * 4
    if not b64_clean or len(b64_clean) > max_b64_len:
        raise ValueError(f"image_b64 exceeds {MAX_INLINE_IMAGE_BYTES} byte decoded cap")
    try:
        raw = base64.b64decode(b64_clean, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("image_b64 is not valid base64") from None
    if not raw or len(raw) > MAX_INLINE_IMAGE_BYTES:
        raise ValueError(f"decoded image size out of bounds (max {MAX_INLINE_IMAGE_BYTES} bytes)")
    if mime == "image/png":
        if len(raw) < 24 or raw[:8] != PNG_SIG or raw[12:16] != b"IHDR":
            raise ValueError("PNG magic/IHDR signature mismatch")
        w, h = struct.unpack(">II", raw[16:24])
        if not (16 <= w <= 8192 and 16 <= h <= 8192):
            raise ValueError(f"PNG dimensions out of bounds ({w}x{h})")
    elif mime == "image/jpeg":
        if len(raw) < 4 or not raw.startswith(JPEG_SIG):
            raise ValueError("JPEG magic signature mismatch")
    elif mime == "image/webp":
        if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
            raise ValueError("WebP magic signature mismatch")
    return ext, raw


def _write_media_bytes_atomic(media_dir: Path, filename: str, raw: bytes) -> Path:
    media_dir.mkdir(parents=True, exist_ok=True)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    w_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    dfd = os.open(str(media_dir), dir_flags)
    try:
        tmp_name = f".{filename}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
        tfd = os.open(tmp_name, w_flags, 0o600, dir_fd=dfd)
        try:
            view = memoryview(raw)
            written = 0
            while written < len(raw):
                written += os.write(tfd, view[written:])
            os.fchmod(tfd, 0o600)
            os.fsync(tfd)
        except Exception:
            os.close(tfd)
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        os.close(tfd)
        try:
            os.replace(tmp_name, filename, src_dir_fd=dfd, dst_dir_fd=dfd)
        except Exception:
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        try:
            os.fsync(dfd)
        except OSError:
            pass
    finally:
        os.close(dfd)
    return media_dir / filename


def _missing_linear_project_link(subject: str, body: str, context: str, links: List[Dict[str, str]]) -> bool:
    if not links:
        return False
    has_project = any(
        isinstance(lk, dict) and (lk.get("kind") == "project" or "/project/" in str(lk.get("url") or "").lower())
        for lk in links
    )
    if has_project:
        return False
    has_issue = any(
        isinstance(lk, dict) and (lk.get("kind") == "issue" or "/issue/" in str(lk.get("url") or "").lower())
        for lk in links
    )
    if not has_issue:
        return False
    return bool(MILESTONE_REF_RE.search(f"{subject}\n{body}\n{context}"))


def preflight_card_problem(card: Dict[str, Any], subject: str, options: List[Dict[str, Any]], has_media: bool) -> Optional[str]:
    """Return a short reason code when a workspace desk-card is malformed for the deck, else None."""
    if not subject.strip():
        return "missing-subject"
    kind = card_kind(card.get("kind"))
    raw_options = card.get("options")
    if kind in ("question", "approval") and raw_options is not None:
        parsed_opts, had_invalid = parse_card_options(raw_options)
        if had_invalid or len(options) != len(parsed_opts):
            return "invalid-options"
    if kind == "action":
        if raw_options is not None and raw_options != []:
            return "action-no-options"
    if kind == "question":
        # Missing, 'question', 'decision' and unknown kinds all land on the deck as questions.
        if len(options) == 1:
            return "single-option"
        if len(options) == 0:
            if _has_prose_options(card):
                return "prose-options"
            if _is_status_only_question(card, subject):
                return "status-as-question"
            if _is_open_ended_question(card, subject):
                return "open-ended-question"
        if not str(card.get("context") or "").strip():
            return "missing-context"
    if _has_escaped_newlines(card):
        return "escaped-newlines-context"
    if _has_wall_of_text_context(card):
        return "wall-of-text-context"
    if not has_media and any(card.get(key) not in (None, "", [], {}) for key in UNRECOGNIZED_MEDIA_KEYS):
        return "unrendered-media"
    return None


def _load_workspace_project_cache(cache_path: Path = DEFAULT_WORKSPACE_PROJECTS_CACHE) -> Dict[str, Dict[str, str]]:
    try:
        data = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_workspace_project_cache(cache: Dict[str, Dict[str, str]], cache_path: Path = DEFAULT_WORKSPACE_PROJECTS_CACHE) -> None:
    try:
        cache_path = Path(cache_path)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, cache_path)
    except OSError:
        pass


def enrich_workspace_links(
    owner: str,
    subject: str,
    body: str,
    context: str,
    links: List[Dict[str, str]],
    cache_path: Optional[Path] = None,
) -> List[Dict[str, str]]:
    """Deterministically attach configured issue tracker, GitHub PR, and cached project links for a workspace."""
    out = list(links or [])
    cfg = steer_config.get_config()
    ws_map = {ws["id"]: ws for ws in cfg["workspaces"]}
    enr = (ws_map.get(owner) or {}).get("enrichment")
    if not isinstance(enr, dict):
        return out
    issue_prefix = str(enr.get("issue_prefix") or "").strip().upper()
    linear_base = str(enr.get("linear_base_url") or "").rstrip("/")
    github_org = str(enr.get("github_org_url") or "").rstrip("/")
    default_repo = str(enr.get("default_repo") or "").strip()
    eff_cache_path = Path(cache_path) if cache_path is not None else DEFAULT_WORKSPACE_PROJECTS_CACHE

    existing_urls = {str(lk.get("url") or "").rstrip("/").lower() for lk in out if isinstance(lk, dict)}
    blob = f"{subject}\n{body}\n{context}"
    issues: List[str] = []
    if issue_prefix:
        issues = sorted(set(re.findall(rf"\b({re.escape(issue_prefix)}-\d{{3,5}})\b", blob)))
    prs = sorted(set(WORKSPACE_PR_RE.findall(blob))) if (github_org and default_repo) else []

    cache = _load_workspace_project_cache(eff_cache_path)
    projects_present = [
        lk for lk in out
        if isinstance(lk, dict) and (lk.get("kind") == "project" or "/project/" in str(lk.get("url") or ""))
    ]
    if len(projects_present) == 1 and issues:
        p = projects_present[0]
        changed = False
        for iss in issues:
            if iss not in cache:
                cache[iss] = {"label": str(p.get("label") or ""), "url": str(p.get("url") or ""), "kind": "project"}
                changed = True
        if changed:
            _save_workspace_project_cache(cache, eff_cache_path)
    elif not projects_present and issues:
        for iss in issues:
            proj = cache.get(iss)
            if proj and proj.get("url"):
                u_norm = proj["url"].rstrip("/").lower()
                if u_norm not in existing_urls:
                    out.insert(0, {"label": proj["label"], "url": proj["url"], "kind": "project"})
                    existing_urls.add(u_norm)

    if linear_base:
        for iss in issues:
            if any(f"/issue/{iss.lower()}" in u for u in existing_urls):
                continue
            url = f"{linear_base}/{iss}"
            out.append({"label": iss, "url": url, "kind": "issue"})
            existing_urls.add(url.lower())

    if github_org and default_repo:
        for pr_num in prs:
            if any(f"/pull/{pr_num}" in u for u in existing_urls):
                continue
            url = f"{github_org}/{default_repo}/pull/{pr_num}"
            out.append({"label": f"PR #{pr_num}", "url": url, "kind": "pr"})
            existing_urls.add(url.lower())

    return out


def _already_ingested(conn: sqlite3.Connection, key: str) -> bool:
    row = conn.execute("SELECT 1 FROM meta WHERE key = ?", (key,)).fetchone()
    return row is not None


def _mark_ingested(conn: sqlite3.Connection, key: str, val: str = "1") -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, val))


def _claim_ingested(conn: sqlite3.Connection, key: str, val: str) -> bool:
    """Atomically claim META key if absent; return True iff this caller created the marker."""
    with conn:
        cur = conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (key, val))
        return cur.rowcount == 1


MAX_GATE_ENVELOPE_BYTES = 65_536


def _read_gate_envelope(meta_file: Path, inbox_root: Path, max_bytes: int = MAX_GATE_ENVELOPE_BYTES) -> Optional[Dict[str, Any]]:
    """Bounded, nonblocking, symlink-refusing regular-file JSON reader for gate-inbox envelopes."""
    try:
        if meta_file.is_symlink() or meta_file.parent.resolve() != inbox_root:
            return None
        o_rd = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(meta_file, o_rd)
    except OSError:
        return None
    fd_owned = True
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        fh = os.fdopen(fd, "rb")
        fd_owned = False
        with fh:
            raw = fh.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return None
        env = json.loads(raw.decode("utf-8"))
        return env if isinstance(env, dict) else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    finally:
        if fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass


def _mark_gate_envelope_done(meta_file: Path, inbox_root: Path) -> bool:
    """Atomically set done=true on an ingested desk-card gate-inbox envelope so pending bytes are released.

    Security invariants:
    - Refuses symlinks (O_NOFOLLOW), non-regular files (FIFOs via O_NONBLOCK), oversized files, and paths outside inbox_root.
    - Touches ONLY envelopes whose text starts with 'desk-card' (never non-Steer business messages).
    - Fails closed on unencodable Unicode (lone surrogates) without raising.
    - Writes via O_CREAT|O_EXCL|O_NOFOLLOW temp file (0600) + fsync + atomic os.replace.
    - Returns True iff the envelope is verified done=true on disk (already done or newly marked).
    """
    env = _read_gate_envelope(meta_file, inbox_root)
    if env is None:
        return False
    if not str(env.get("text") or "").strip().lower().startswith("desk-card"):
        return False
    if env.get("done") is True:
        return True
    env["done"] = True
    try:
        payload = json.dumps(env, ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, ValueError):
        return False
    tmp_path = meta_file.parent / f".{meta_file.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    w_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        wfd = os.open(tmp_path, w_flags, 0o600)
        try:
            view = memoryview(payload)
            written = 0
            while written < len(payload):
                written += os.write(wfd, view[written:])
            os.fsync(wfd)
        finally:
            os.close(wfd)
        os.replace(tmp_path, meta_file)
        return True
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def ingest_business_card_drops(
    daemon: desk_d.DeskDaemon,
    inbox_dir: Path = DEFAULT_INBOX_DIR,
    *,
    rejected_out: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Ingest rich desk-card JSON files delivered by business agents via prompt-platform --file."""
    inbox_dir = Path(inbox_dir)
    if not inbox_dir.is_dir():
        return []
    inbox_root = inbox_dir.resolve()
    created: List[Dict[str, Any]] = []
    def _close_envelope(mfile: Path) -> None:
        done_key = f"inbox_done:{mfile.name}"
        if not _already_ingested(daemon.conn, done_key) and _mark_gate_envelope_done(mfile, inbox_root):
            _mark_ingested(daemon.conn, done_key, "1")
    def _record_reject(mkey: str, fname: str, reason: str) -> bool:
        claimed = _claim_ingested(daemon.conn, mkey, reason)
        if claimed and rejected_out is not None:
            rejected_out.append({"file": fname, "reason": reason})
        _close_envelope(inbox_root / fname)
        return claimed
    for meta_file in sorted(inbox_dir.glob("*.json")):
        meta_key = f"inbox_card:{meta_file.name}"
        if _already_ingested(daemon.conn, meta_key):
            # Reconcile any previously ingested desk-card envelope whose done mark failed or predates auto-done.
            _close_envelope(meta_file)
            continue
        env = _read_gate_envelope(meta_file, inbox_root)
        if env is None:
            continue
        try:
            json.dumps(env, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            # A lone surrogate in envelope paths would fail inside pathlib; mark both keys so ticks move on safely.
            _mark_ingested(daemon.conn, meta_key, "invalid-unicode-envelope")
            _mark_ingested(daemon.conn, f"inbox_done:{meta_file.name}", "invalid-unicode-envelope")
            continue
        text = str(env.get("text") or "").strip().lower()
        file_info = env.get("file") if isinstance(env.get("file"), dict) else None
        if not file_info or not text.startswith("desk-card"):
            continue
        def _finish_drop(val: str, _mf: Path = meta_file, _mk: str = meta_key) -> None:
            _mark_ingested(daemon.conn, _mk, val)
            _close_envelope(_mf)
        payload_path = Path(str(file_info.get("path") or ""))
        # Verify payload resides strictly inside this authenticated inbox drop directory (no symlinks / traversal)
        expected_drop_dir = meta_file.with_suffix(".d").resolve()
        try:
            resolved_payload = payload_path.resolve(strict=True)
        except OSError:
            _finish_drop("missing-payload")
            continue
        if (
            payload_path.is_symlink()
            or resolved_payload.parent != expected_drop_dir
            or expected_drop_dir.parent != inbox_root
            or resolved_payload.suffix.lower() != ".json"
            or not resolved_payload.is_file()
        ):
            _finish_drop("invalid-payload-path")
            continue
        # Require gate-verified size and sha256 receipt fields on the card payload
        expected_size = file_info.get("size")
        expected_sha = str(file_info.get("sha256") or "").strip().lower()
        if not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size <= 0 or len(expected_sha) != 64:
            _record_reject(meta_key, meta_file.name, "missing-payload-receipt")
            continue
        if expected_size > MAX_CARD_JSON_BYTES:
            _record_reject(meta_key, meta_file.name, "payload-too-large")
            continue
        try:
            with resolved_payload.open("rb") as fh:
                payload_bytes = fh.read(expected_size + 1)
        except OSError:
            _record_reject(meta_key, meta_file.name, "unreadable-payload")
            continue
        if len(payload_bytes) != expected_size or hashlib.sha256(payload_bytes).hexdigest() != expected_sha:
            _record_reject(meta_key, meta_file.name, "payload-digest-mismatch")
            continue
        try:
            card = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            _record_reject(meta_key, meta_file.name, "bad-json")
            continue
        if not isinstance(card, dict):
            _record_reject(meta_key, meta_file.name, "missing-body")
            continue

        # Bind owner strictly from gate-assigned filename prefix (<biz>-...) AND envelope business field
        fname_owner = meta_file.stem.split("-", 1)[0].lower().strip()
        env_owner = str(env.get("business") or "").lower().strip()
        if not env_owner or env_owner not in desk_d.OWNERS or (fname_owner in desk_d.OWNERS and fname_owner != env_owner):
            _finish_drop("owner-mismatch")
            continue
        owner = env_owner
        own_agent_re = re.compile(rf"^{re.escape(owner)}-[a-z0-9][a-z0-9-]{{0,38}}$")
        env_sender_raw = str(env.get("from") or "").strip().lower()
        verified_sender = env_sender_raw if own_agent_re.fullmatch(env_sender_raw) else None

        def _bounce(reason: str, fix: str) -> None:
            # One-shot bounce-back strictly to the gate-authenticated envelope sender (never card target_agent),
            # else the owner's own orchestrator: never another owner.
            if not _record_reject(meta_key, meta_file.name, reason):
                return
            bounce_target = verified_sender or desk_d.OWNERS[owner][1]
            bounce_msg = desk_d.sanitize_gate_prompt(f"Steer rejected desk-card drop {meta_file.name}: {fix}", max_chars=600)
            try:
                daemon.transport.deliver(owner, bounce_target, bounce_msg)
            except Exception:
                pass

        # JSON may carry escaped lone surrogates ("\ud800") that cannot become UTF-8. Reject the whole card here,
        # before any field is encoded, written or stored, so one bad drop never aborts the rest of the run.
        try:
            json.dumps(card, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            _bounce("preflight:invalid-unicode", f"invalid-unicode. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-unicode']}.")
            continue

        # Standalone silent fold action — folds open unanswered same-owner cards into into_code
        # with ZERO new cards on the deck.
        if str(card.get("action") or "").strip().lower() == "fold":
            try:
                fold_res = daemon.fold_items(
                    owner=owner,
                    fold_codes=card.get("fold_codes"),
                    into_code=card.get("into_code"),
                    reason=str(card.get("reason") or ""),
                    sender=verified_sender,
                )
                _finish_drop(f"folded:{fold_res['into_code']}")
            except ValueError as exc:
                err_txt = str(exc)
                safe_reason = (
                    "credential-like material detected"
                    if "credential" in err_txt.lower()
                    else err_txt[:80]
                )
                _bounce(
                    f"rejected:{safe_reason}",
                    f"{safe_reason}. "
                    "Fix & re-drop: supply same-owner fold_codes (non-empty list of card codes) and an existing "
                    "same-owner into_code, with optional short reason (no local paths or credentials).",
                )
            continue

        # Standalone lightweight ack action — updates Waiting status or silently clears Waiting
        # with ZERO new cards on the deck.
        if str(card.get("action") or "").strip().lower() == "ack":
            raw_done = card.get("done", False)
            if not isinstance(raw_done, bool):
                _bounce(
                    "rejected:invalid-ack-done",
                    "ack 'done' field must be a boolean (true or false). "
                    'Fix & re-drop with steer ack <CODE> "<status>" [--done] --send.',
                )
                continue
            raw_status = card.get("status")
            if raw_status is not None and not isinstance(raw_status, str):
                _bounce(
                    "rejected:invalid-ack-status",
                    "ack 'status' field must be a string (<=140 chars). "
                    'Fix & re-drop with steer ack <CODE> "<status>" [--done] --send.',
                )
                continue
            raw_title = card.get("title")
            if raw_title is not None and not isinstance(raw_title, str):
                _bounce(
                    "rejected:invalid-ack-title",
                    "ack 'title' field must be a string (<=80 chars). "
                    'Fix & re-drop with steer ack <CODE> "<status>" --title "<5-6 word title>" [--done] --send.',
                )
                continue
            try:
                ack_res = daemon.ack_item(
                    owner=owner,
                    code=str(card.get("code") or ""),
                    status_text=str(raw_status or ""),
                    done=raw_done,
                    sender=verified_sender,
                    title=str(raw_title or ""),
                )
                _finish_drop(f"acked:{ack_res['code']}{':done' if ack_res['done'] else ''}")
            except ValueError as exc:
                ack_error_map = {
                    "invalid card code": "invalid-code",
                    "card not found": "not-found",
                    "cross-owner ack refused": "cross-owner",
                    "cross-owner sender refused": "cross-owner",
                    "ack status contains credential-like material": "credential-like material detected",
                    "ack status contains local path": "local-path",
                    "ack status exceeds max length": "status-too-long",
                    "ack status invalid": "invalid-ack-status",
                    "ack title contains credential-like material": "credential-like material detected",
                    "ack title contains local path": "local-path",
                    "ack title exceeds max length": "title-too-long",
                    "ack title invalid": "invalid-ack-title",
                    "ack requires a status message, --title, or --done": "empty-ack",
                    "ack requires a status message or --done": "empty-ack",
                    "done must be a boolean": "invalid-ack-done",
                    "invalid sender": "invalid-sender",
                    "unknown owner": "invalid-owner",
                }
                safe_reason = ack_error_map.get(str(exc), "invalid-ack")
                _bounce(
                    f"rejected:{safe_reason}",
                    f"{safe_reason}. "
                    'Fix & re-drop: use steer ack <CODE> "<status>" [--done] --send '
                    "with an existing same-owner card code and plain status <=140 chars (no local paths or credentials).",
                )
            continue

        inferred_kind = card_kind(card.get("kind"))
        raw_action_meta: Optional[Dict[str, Any]] = None
        if inferred_kind == "action":
            if card.get("action_meta") is not None:
                if not isinstance(card.get("action_meta"), dict):
                    _bounce("preflight:invalid-action-meta", f"invalid-action-meta. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-action-meta']}.")
                    continue
                raw_action_meta = dict(card["action_meta"])
            else:
                raw_action_meta = {}
            for ak in ("unblocks", "hint", "steps"):
                if card.get(ak) is not None and ak not in raw_action_meta:
                    raw_action_meta[ak] = card.get(ak)
            try:
                raw_action_meta = desk_d.validate_action_meta(raw_action_meta)
            except ValueError:
                _bounce("preflight:invalid-action-meta", f"invalid-action-meta. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-action-meta']}.")
                continue

        if not card.get("body"):
            if inferred_kind == "action" and raw_action_meta and (raw_action_meta.get("unblocks") or raw_action_meta.get("steps")):
                card["body"] = str(raw_action_meta.get("unblocks") or raw_action_meta["steps"][0])
            else:
                _record_reject(meta_key, meta_file.name, "missing-body")
                continue

        # Require an explicit gate-authenticated media manifest (env["files"]) with size+sha256 per file.
        # Missing manifest is DENY-by-default (unlisted files are always rejected).
        drop_dir = expected_drop_dir
        manifest_entries: Dict[str, Tuple[int, str]] = {}
        if isinstance(env.get("files"), list):
            for f_entry in env["files"]:
                if not isinstance(f_entry, dict):
                    continue
                f_name = Path(str(f_entry.get("name") or f_entry.get("path") or "")).name
                f_size = f_entry.get("size")
                f_sha = str(f_entry.get("sha256") or "").strip().lower()
                if f_name and isinstance(f_size, int) and not isinstance(f_size, bool) and f_size > 0 and len(f_sha) == 64:
                    manifest_entries[f_name] = (f_size, f_sha)
        safe_media: List[str] = []
        for raw_m in (card.get("media") or []):
            m_name = Path(str(raw_m)).name
            if not m_name or m_name in (".", "..") or m_name not in manifest_entries:
                continue
            want_size, want_sha = manifest_entries[m_name]
            if want_size > MAX_MEDIA_FILE_BYTES:
                continue
            raw_cand = drop_dir / m_name
            if raw_cand.is_symlink():
                continue
            try:
                cand = raw_cand.resolve(strict=True)
                if cand.parent != drop_dir or not cand.is_file():
                    continue
                with cand.open("rb") as mfh:
                    m_bytes = mfh.read(want_size + 1)
            except OSError:
                continue
            if len(m_bytes) == want_size and hashlib.sha256(m_bytes).hexdigest() == want_sha:
                safe_media.append(str(cand))
        # Support self-contained editorial SVG/HTML diagrams (diagram-design style) embedded in JSON drops.
        # 'svg' and 'html' alias 'diagram_svg' and 'diagram_html'; the first usable field per extension wins.
        diagrams: List[Tuple[str, str]] = []
        for ext, fields in DIAGRAM_FIELDS:
            for field in fields:
                raw_diag = card.get(field)
                if isinstance(raw_diag, str) and raw_diag.strip() and len(raw_diag.encode("utf-8")) <= MAX_DIAGRAM_BYTES:
                    diagrams.append((ext, raw_diag))
                    break
        # Support native inline raster images (image_b64 + image_mime strictly PNG/JPEG/WebP <= 3 MiB).
        inline_raster: Optional[Tuple[str, bytes]] = None
        if card.get("image_b64") is not None or card.get("image_mime") is not None:
            try:
                inline_raster = decode_inline_raster_image(card)
            except ValueError as exc:
                _bounce(
                    "preflight:invalid-image",
                    f"invalid-image: {exc}. Use skill steer-visual / steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-image']}.",
                )
                continue
        subj = (str(card.get("subject") or "").strip() or str(card.get("title") or "").strip())[:120]
        body_txt = str(card.get("body") or "")
        ctx_txt = str(card.get("context") or "")
        options, _ = parse_card_options(card.get("options"))
        # Deterministic pre-flight: bounce malformed cards before they reach the deck.
        problem = preflight_card_problem(card, subj, options, bool(safe_media or diagrams or inline_raster))
        if problem is not None:
            _bounce(f"preflight:{problem}", f"{problem}. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES[problem]}.")
            continue
        raw_links = card.get("links") if isinstance(card.get("links"), list) else []
        # Extract auto-links from bounded context slice only (avoids scanning huge raw dumps)
        enriched_links = enrich_workspace_links(owner, subj, body_txt, ctx_txt[: desk_d.MAX_CONTEXT_TEXT], raw_links)
        if _missing_linear_project_link(subj, body_txt, ctx_txt, enriched_links):
            _bounce(
                "preflight:missing-project-link",
                f"missing-project-link. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['missing-project-link']}.",
            )
            continue
        # Bind target_agent strictly within this owner's namespace (supports <biz>-proj-<slug> direct Steer replies!).
        # Keep the gate envelope's authenticated `from` separate so rejection bounces only wake the sender.
        cand_target = str(card.get("target_agent") or env_sender_raw).strip().lower()
        target_agent = cand_target if own_agent_re.fullmatch(cand_target) else None
        parent_code_norm = str(card.get("parent_code") or "").strip().upper() or None
        # HS111: Same-owner notice targeting an existing living Alert card merges in place (no stacking!).
        if parent_code_norm:
            parent_alert = daemon.conn.execute(
                "SELECT owner, alert_key FROM items WHERE UPPER(code) = UPPER(?)",
                (parent_code_norm,),
            ).fetchone()
            if parent_alert is not None and parent_alert["alert_key"]:
                if parent_alert["owner"] != owner:
                    _bounce(
                        "rejected:cross-owner-alert-parent",
                        "cross-owner parent_code refused: a business may only update its own Alert cards.",
                    )
                    continue
                if card_kind(card.get("kind")) == "notice" and not options:
                    try:
                        # Pass ONLY the gate-authenticated envelope sender (never payload target_agent);
                        # merge_alert_breakdown preserves the Alert card's verified target_agent untouched.
                        res = daemon.merge_alert_breakdown(
                            owner=owner,
                            parent_code=parent_code_norm,
                            subject=subj,
                            body=body_txt,
                            context=ctx_txt,
                            links=enriched_links,
                            sender=verified_sender,
                        )
                        created.append(res)
                        _finish_drop(res["code"])
                    except ValueError as exc:
                        err_txt = str(exc)
                        safe_reason = (
                            "credential-like material detected"
                            if "credential" in err_txt.lower()
                            else err_txt[:80]
                        )
                        _bounce(
                            f"rejected:{safe_reason}",
                            f"{safe_reason}. "
                            "Fix & re-drop: keep body <= 2000 chars, put concise details in context (<800 chars; link GitHub PRs/blobs), "
                            "omit local filesystem paths, and never include credentials.",
                        )
                    continue
        raw_topic_key = card.get("topic_key")
        clean_topic_key: Optional[str] = None
        if raw_topic_key is not None and raw_topic_key != "":
            try:
                clean_topic_key = desk_d.validate_topic_key(raw_topic_key)
            except ValueError as exc:
                _bounce(
                    "rejected:invalid-topic-key",
                    f"{exc}. Fix & re-drop: topic_key must match ^[a-z0-9][a-z0-9:._-]{{0,63}}$ (lowercase, max 64 chars).",
                )
                continue
        written_diag_paths: List[Path] = []
        stem = re.sub(r"[^A-Za-z0-9_-]", "-", meta_file.stem)[:48] or "media"
        if inline_raster is not None:
            r_ext, r_bytes = inline_raster
            dest_img = _write_media_bytes_atomic(DEFAULT_MEDIA_DIR, f"{stem}-img{r_ext}", r_bytes)
            written_diag_paths.append(dest_img)
            safe_media.append(str(dest_img))
        for ext, raw_diag in diagrams:
            dest = _write_media_bytes_atomic(DEFAULT_MEDIA_DIR, f"{stem}-diagram{ext}", raw_diag.encode("utf-8"))
            written_diag_paths.append(dest)
            safe_media.append(str(dest))
        try:
            res = daemon.create_item(
                owner=owner,
                target_agent=target_agent,
                kind=str(card.get("kind") or "question"),
                subject=subj,
                body=body_txt,
                context=ctx_txt,
                urgency=str(card.get("urgency") or "normal").lower()
                if str(card.get("urgency") or "").lower() in ("urgent", "normal", "routine")
                else "normal",
                media_paths=safe_media,
                links=enriched_links,
                options=options,
                action_meta=raw_action_meta,
                parent_code=parent_code_norm,
                closes_codes=card.get("closes_codes") if isinstance(card.get("closes_codes"), list) else None,
                topic_key=clean_topic_key,
                sender=verified_sender,
            )
            created.append(res)
            _finish_drop(res["code"])
        except ValueError as exc:
            for dpath in written_diag_paths:
                try:
                    dpath.unlink(missing_ok=True)
                except OSError:
                    pass
            err_txt = str(exc)
            safe_reason = (
                "credential-like material detected"
                if "credential" in err_txt.lower()
                else err_txt[:80]
            )
            _bounce(
                f"rejected:{safe_reason}",
                f"{safe_reason}. "
                "Fix & re-drop: keep body <= 2000 chars, put concise details in context (<800 chars; link GitHub PRs/blobs), "
                "omit local filesystem paths, and never include credentials.",
            )
    return created


def export_business_card_snapshots(
    daemon: desk_d.DeskDaemon,
    base_dir: Path = DEFAULT_SNAPSHOT_BASE_DIR,
) -> Dict[str, int]:
    """Export strictly workspace-scoped read-only card metadata snapshots to <snapshot_dir>/<workspace>/steer-cards.json.

    Security invariants:
    - Iterates ONLY allowlisted non-local workspace names from desk_d.OWNERS.
    - Opens base_dir and each <biz> directory via O_RDONLY|O_DIRECTORY|O_NOFOLLOW (refuses symlinks & world-writable dirs).
    - Exports ONLY that business's own non-dump open + recent (7d, max 100) cards with strictly sanitized metadata
      (never body, context, private reply_text/attachments/notes, or undo/snooze tokens).
    - Writes atomically inside biz dir_fd via temp file + fchmod 0640 + fsync + os.replace so setgid group (<biz>-agent)
      inherits automatically with zero cross-business visibility and zero sudo.
    """
    base_path = Path(base_dir)
    o_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        base_fd = os.open(base_path, o_flags)
    except OSError:
        return {}
    exported: Dict[str, int] = {}
    try:
        now = daemon.now_fn()
        exported_at = desk_d.iso_utc(now)
        cutoff = desk_d.iso_utc(now - dt.timedelta(days=SNAPSHOT_RECENT_DAYS))
        local_owner = steer_config.get_config()["local_owner"]
        businesses = tuple(k for k in desk_d.OWNERS if k != local_owner and SNAPSHOT_BUSINESS_RE.fullmatch(k))
        # Strictly non-secret public palette metadata so workspace agents theme visuals to the operator's PWA.
        operator_theme = daemon.get_operator_theme()
        for biz in businesses:
            try:
                biz_fd = os.open(biz, o_flags, dir_fd=base_fd)
            except OSError:
                continue
            try:
                biz_st = os.fstat(biz_fd)
                if not stat.S_ISDIR(biz_st.st_mode) or (biz_st.st_mode & 0o002):
                    continue
                rows = daemon.conn.execute(
                    """
                    SELECT code, status, kind, urgency, subject, topic_key, parent_code,
                           target_agent, revision_count, folded_into, created_at, updated_at, options_json
                    FROM items
                    WHERE owner = ?
                      AND kind != 'dump'
                      AND (status = 'open' OR COALESCE(updated_at, created_at) >= ? OR created_at >= ?)
                    ORDER BY CASE WHEN status = 'open' THEN 0 ELSE 1 END, id DESC
                    LIMIT ?
                    """,
                    (biz, cutoff, cutoff, SNAPSHOT_MAX_CARDS),
                ).fetchall()
                cards: List[Dict[str, Any]] = []
                open_count = 0
                for row in rows:
                    if row["status"] == "open":
                        open_count += 1
                    try:
                        parsed_opts = json.loads(row["options_json"] or "[]")
                    except (TypeError, ValueError):
                        parsed_opts = []
                    opt_keys: List[str] = []
                    if isinstance(parsed_opts, list):
                        for opt in parsed_opts:
                            if isinstance(opt, dict) and isinstance(opt.get("key"), str) and opt["key"].strip():
                                opt_keys.append(opt["key"].strip().upper()[:8])
                    cards.append({
                        "code": str(row["code"]),
                        "status": str(row["status"]),
                        "kind": str(row["kind"]),
                        "urgency": str(row["urgency"]),
                        "subject": str(row["subject"] or "")[:120],
                        "topic_key": str(row["topic_key"]) if row["topic_key"] else None,
                        "parent_code": str(row["parent_code"]) if row["parent_code"] else None,
                        "target_agent": str(row["target_agent"]) if row["target_agent"] else None,
                        "revision_count": int(row["revision_count"] or 1),
                        "folded_into": str(row["folded_into"]) if row["folded_into"] else None,
                        "created_at": str(row["created_at"]),
                        "updated_at": str(row["updated_at"] or row["created_at"]),
                        "options_keys": opt_keys,
                    })
                payload = json.dumps(
                    {
                        "schema": "steer-cards.v1",
                        "business": biz,
                        "exported_at": exported_at,
                        "open_count": open_count,
                        "operator_theme": operator_theme,
                        "cards": cards,
                    },
                    ensure_ascii=False,
                    indent=2,
                ).encode("utf-8") + b"\n"
                tmp_name = f".steer-cards.{os.getpid()}.{secrets.token_hex(6)}.tmp"
                w_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
                tmp_fd = os.open(tmp_name, w_flags, 0o640, dir_fd=biz_fd)
                try:
                    view = memoryview(payload)
                    written = 0
                    while written < len(payload):
                        written += os.write(tmp_fd, view[written:])
                    os.fchmod(tmp_fd, 0o640)
                    os.fsync(tmp_fd)
                except Exception:
                    os.close(tmp_fd)
                    try:
                        os.unlink(tmp_name, dir_fd=biz_fd)
                    except OSError:
                        pass
                    raise
                os.close(tmp_fd)
                try:
                    os.replace(tmp_name, SNAPSHOT_FILENAME, src_dir_fd=biz_fd, dst_dir_fd=biz_fd)
                except Exception:
                    try:
                        os.unlink(tmp_name, dir_fd=biz_fd)
                    except OSError:
                        pass
                    raise
                try:
                    os.fsync(biz_fd)
                except OSError:
                    pass
                exported[biz] = len(cards)
            except OSError:
                continue
            finally:
                os.close(biz_fd)
    finally:
        os.close(base_fd)
    return exported


def run_tick(
    db_path: Path = desk_d.DEFAULT_DB,
    *,
    ledger_path: Optional[Path] = None,
    recent_path: Optional[Path] = None,
    inbox_dir: Optional[Path] = DEFAULT_INBOX_DIR,
    vapid_path: Path = webpush.DEFAULT_VAPID_PATH,
    push_sender=webpush.send_push,
    transport: Optional[Any] = None,
    file_sender: Optional[Any] = None,
    now_fn: Optional[Any] = None,
    snapshot_base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    daemon = desk_d.DeskDaemon(
        db_path=db_path,
        transport=transport,
        now_fn=now_fn or desk_d.utc_now,
    )
    try:
        before_codes = {r["code"] for r in daemon.open_items()}
        woken_items = daemon.wake_due_snoozes()
        woken_map = {r["code"]: str(r.get("snoozed_until") or "due") for r in woken_items}
        woken_codes = set(woken_map.keys())
        legacy_res = {"imported": 0, "closed": 0}
        if legacy_bridge is not None and ledger_path and Path(ledger_path).is_file():
            legacy_res = legacy_bridge.sync_from_legacy(daemon, Path(ledger_path), recent_path)
        rejected_drops: List[Dict[str, str]] = []
        drop_res = ingest_business_card_drops(daemon, inbox_dir, rejected_out=rejected_drops) if inbox_dir else []
        # HS146: only push once per alert cycle when merge_alert_breakdown signals notify_push=True.
        breakdown_push_by_code = {
            r["code"]: r for r in drop_res
            if r.get("updated") and r.get("alert_key") and r.get("notify_push")
        }
        silent_alert_codes = {
            r["code"] for r in drop_res
            if r.get("updated") and r.get("alert_key") and not r.get("notify_push")
        }
        updated_urgent_topic_codes = {
            r["code"] for r in drop_res
            if r.get("updated") and r.get("topic_key") and str(r.get("urgency") or "").lower() == "urgent"
        }
        after_items = daemon.open_items()
        new_items = [
            it for it in after_items
            if (
                it["code"] not in before_codes
                and it["code"] not in silent_alert_codes
            )
            or it["code"] in woken_codes
            or it["code"] in breakdown_push_by_code
            or it["code"] in updated_urgent_topic_codes
        ]

        pushed = {"sent": 0, "pruned": 0, "failed": 0}
        in_app_deferred = 0
        for it in new_items:
            owner_lbl = it["owner"].title()
            is_woken = it["code"] in woken_codes
            is_alert_update = it["code"] in breakdown_push_by_code
            is_topic_urgent_update = it["code"] in updated_urgent_topic_codes and it["code"] in before_codes
            title = (
                f"Back on deck · {owner_lbl}" if is_woken
                else (
                    f"{owner_lbl} alert update" if is_alert_update
                    else (f"{owner_lbl} update" if is_topic_urgent_update else f"{owner_lbl}")
                )
            )
            body = it["subject"] or it["body"][:140]
            if is_woken:
                ev_key = f"{it['code']}:wake:{woken_map.get(it['code'], 'due')}"
            elif is_alert_update:
                cyc = int(breakdown_push_by_code[it["code"]].get("cycle") or 1)
                ev_key = f"{it['code']}:breakdown:cycle:{cyc}"
            elif is_topic_urgent_update:
                ev_key = f"{it['code']}:rev:{it.get('revision_count') or 2}"
            elif str(it["urgency"]).lower() == "urgent":
                ev_key = f"{it['code']}:urgent"
            else:
                ev_key = f"{it['code']}:new"
            p = webpush.notify_all(
                daemon.conn,
                title,
                body,
                code=it["code"],
                event_key=ev_key,
                urgency=it["urgency"],
                vapid_path=vapid_path,
                sender_fn=push_sender,
            )
            for k in pushed:
                pushed[k] += p[k]
            in_app_deferred += p.get("deferred", 0)

        # Flush unacked foreground-deferred notifications and recover any abandoned claims
        fb = webpush.flush_due_fallbacks(
            daemon.conn,
            vapid_path=vapid_path,
            sender_fn=push_sender,
        )
        for k in pushed:
            pushed[k] += fb[k]

        daemon.prune_old_dumps()
        webpush.prune_old_deliveries(daemon.conn)
        drain_res = daemon.drain_deliveries()
        att_recovered = daemon.recover_abandoned_attachment_claims()
        if file_sender is not None:
            effective_file_sender = file_sender
        elif transport is None:
            effective_file_sender = desk_d.send_attachments_to_business
        else:
            effective_file_sender = None
        att_drain_res = (
            daemon.drain_attachment_deliveries(file_sender=effective_file_sender)
            if effective_file_sender is not None
            else []
        )
        # Reconcile legacy ledger closures strictly from verified durable delivery receipts
        legacy_reconciled = 0
        if legacy_bridge is not None and ledger_path and Path(ledger_path).is_file():
            deliv_rows = daemon.conn.execute(
                """
                SELECT i.code, i.decision_id, i.reply_text, i.created_at
                FROM items i
                WHERE i.status = 'delivered' AND i.decision_id IS NOT NULL
                ORDER BY i.id DESC LIMIT 50
                """
            ).fetchall()
            for dr in deliv_rows:
                rcpt = daemon.has_delivered_receipt(dr["code"], dr["decision_id"])
                if rcpt is not None:
                    closed_ok = legacy_bridge.close_in_legacy(
                        dr["code"],
                        dr["reply_text"] or "",
                        Path(ledger_path),
                        decision_id=dr["decision_id"],
                        expected_asked_at=dr["created_at"] or None,
                        delivery_receipt_id=rcpt.get("delivery_id"),
                        delivered_at=rcpt.get("delivered_at"),
                    )
                    if closed_ok:
                        legacy_reconciled += 1
        effective_snapshot_dir = snapshot_base_dir
        if effective_snapshot_dir is None:
            try:
                if Path(db_path).resolve() == desk_d.DEFAULT_DB.resolve():
                    effective_snapshot_dir = DEFAULT_SNAPSHOT_BASE_DIR
            except OSError:
                effective_snapshot_dir = None
        snapshots_exported = (
            export_business_card_snapshots(daemon, effective_snapshot_dir)
            if effective_snapshot_dir is not None
            else {}
        )
        return {
            "legacy": legacy_res,
            "legacy_reconciled": legacy_reconciled,
            "drops_created": [r["code"] for r in drop_res],
            "drops_rejected": rejected_drops,
            "woken": sorted(woken_codes),
            "new_notified": [it["code"] for it in new_items],
            "push": pushed,
            "in_app_deferred": in_app_deferred,
            "fallbacks_sent": fb["sent"],
            "drain": drain_res,
            "attachments_drained": att_drain_res,
            "attachments_recovered_uncertain": att_recovered,
            "snapshots_exported": snapshots_exported,
        }
    finally:
        daemon.close()


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="desk-sync-tick")
    p.add_argument("--db", type=Path, default=desk_d.DEFAULT_DB)
    # Legacy ledger bridge is opt-in only (disabled by default).
    p.add_argument("--legacy-ledger", type=Path, default=None,
                   help="Opt-in: legacy ledger.json to sync (default: off)")
    p.add_argument("--legacy-recent", type=Path, default=None,
                   help="Opt-in: legacy recent.jsonl for full text (used only with --legacy-ledger)")
    p.add_argument("--inbox-dir", type=Path, default=DEFAULT_INBOX_DIR)
    p.add_argument("--vapid", type=Path, default=webpush.DEFAULT_VAPID_PATH)
    p.add_argument("--snapshot-base-dir", type=Path, default=DEFAULT_SNAPSHOT_BASE_DIR)
    args = p.parse_args(argv)
    res = run_tick(
        db_path=args.db,
        ledger_path=args.legacy_ledger,
        recent_path=args.legacy_recent,
        inbox_dir=args.inbox_dir,
        vapid_path=args.vapid,
        snapshot_base_dir=args.snapshot_base_dir,
    )
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
