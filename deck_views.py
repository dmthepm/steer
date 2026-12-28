"""Item serialization, thread timeline assembly, and recent-activity queries for Steer."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import stat
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

import desk_d
from deck_attachments import ALLOWED_DIAGRAM_EXTS, ALLOWED_MEDIA_EXTS, ALLOWED_VIDEO_EXTS

LOCAL_TZ_NAME = os.environ.get("DESK_LOCAL_TZ", "America/Los_Angeles")
MAX_API_CONTEXT_CHARS = 12000
MAX_FEED_SUMMARY_CHARS = 180
SQLITE_MAX_INT = (1 << 63) - 1

_MD_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_MD_LINK_RE = re.compile(r"\[([^\]]{1,80})\]\((https?:\/\/[^\s)]+)\)")
_MD_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_MD_BOLD_STAR_RE = re.compile(r"\*\*([^*]+)\*\*")
_MD_BOLD_UNDER_RE = re.compile(r"__([^_]+)__")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
_MD_UL_RE = re.compile(r"^[-*+]\s+(.+)$")
_MD_OL_RE = re.compile(r"^\d+[.)]\s+(.+)$")
_MD_HR_RE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})$")
_WIRE_PREFIX_RE = re.compile(r"^(?:steer|note)\s*:\s*", re.IGNORECASE)
_WIRE_BARE_RE = re.compile(r"^(?:steer|note)$", re.IGNORECASE)
_DONE_REPLY_RE = re.compile(r"^done(?:\s*:\s*(.*))?$", re.IGNORECASE | re.DOTALL)
_ACK_REPLY_RE = re.compile(r"^(?:acknowledged|ack|got it)(?:\s*:\s*(.*))?$", re.IGNORECASE | re.DOTALL)
_YES_REPLY_RE = re.compile(r"^(?:yes|approve|approved)(?:\s*:\s*(.*))?$", re.IGNORECASE | re.DOTALL)
_NO_REPLY_RE = re.compile(r"^(?:no|reject|rejected|decline|declined)(?:\s*:\s*(.*))?$", re.IGNORECASE | re.DOTALL)
_HOLD_REPLY_RE = re.compile(r"^(?:hold|held)(?:\s*:\s*(.*))?$", re.IGNORECASE | re.DOTALL)
_OPTION_REPLY_RE = re.compile(r"^([A-Za-z]|\d{1,2})\s*:\s*(.+)$", re.DOTALL)


def strip_wire_prefix(raw: Any) -> str:
    """Strip internal wire prefixes ('steer: ', 'note: ') for human display without mutating stored wire text."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if _WIRE_BARE_RE.match(s):
        return ""
    return _WIRE_PREFIX_RE.sub("", s).strip()


def format_reply_receipt(it: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """Build first-person reply receipt {actor_label, delivery_label, clean_text} for answered/delivered items."""
    raw = str(it.get("reply_text") or "").strip()
    if not raw:
        return None

    if _WIRE_PREFIX_RE.match(raw) or _WIRE_BARE_RE.match(raw):
        actor_label = "You replied"
        clean_text = strip_wire_prefix(raw)
    else:
        m_done = _DONE_REPLY_RE.match(raw)
        m_ack = _ACK_REPLY_RE.match(raw)
        m_yes = _YES_REPLY_RE.match(raw)
        m_no = _NO_REPLY_RE.match(raw)
        m_hold = _HOLD_REPLY_RE.match(raw)
        m_opt = _OPTION_REPLY_RE.match(raw)
        if m_done:
            actor_label = "You marked Done"
            clean_text = (m_done.group(1) or "").strip()
        elif m_ack:
            actor_label = "You acknowledged"
            clean_text = (m_ack.group(1) or "").strip()
        elif m_yes:
            actor_label = "You approved"
            clean_text = (m_yes.group(1) or "").strip()
        elif m_no:
            actor_label = "You declined"
            clean_text = (m_no.group(1) or "").strip()
        elif m_hold:
            actor_label = "You held"
            clean_text = (m_hold.group(1) or "").strip()
        elif m_opt:
            actor_label = f"You chose {m_opt.group(1).upper()}"
            clean_text = m_opt.group(2).strip()
        else:
            actor_label = "You replied"
            clean_text = raw

    status = str(it.get("status") or "").strip().lower()
    deliv = str(it.get("delivery_status") or "").strip().lower()
    if status == "delivered" or deliv == "delivered":
        delivery_label = "✓ Delivered"
    elif deliv == "uncertain":
        delivery_label = "Delivery uncertain"
    elif status == "answered" or deliv in ("queued", "sending"):
        delivery_label = "Sending…"
    elif status == "held":
        delivery_label = "Held"
    elif status == "expired":
        delivery_label = "Expired"
    else:
        delivery_label = status.capitalize() if status else ""

    return {
        "actor_label": actor_label,
        "delivery_label": delivery_label,
        "clean_text": clean_text,
    }


def _clean_inline_md(raw: Any) -> str:
    s = str(raw or "")
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _MD_INLINE_CODE_RE.sub(r"\1", s)
    s = _MD_BOLD_STAR_RE.sub(r"\1", s)
    s = _MD_BOLD_UNDER_RE.sub(r"\1", s)
    s = re.sub(r"[\r\n\t]+", " ", s)
    return re.sub(r" {2,}", " ", s).strip()


def _code_block_label(lang: str, last_heading: str) -> str:
    norm_lang = lang.lower()
    if (norm_lang == "copy" or not norm_lang) and last_heading:
        return last_heading
    if norm_lang == "copy":
        return "Copy"
    if lang:
        return lang.upper()
    return "Snippet"


def parse_context_blocks(raw: Any) -> List[Dict[str, Any]]:
    """Parse Markdown context into structured blocks shared by PWA, CLI, and Herdr Desktop.

    Emits:
      - {"type": "heading", "level": 1|2|3, "text": str}
      - {"type": "paragraph", "text": str}
      - {"type": "list", "ordered": bool, "items": [str]}
      - {"type": "code", "label": str, "lang": str, "code": str}
      - {"type": "quote", "text": str}
    """
    text = str(raw or "").strip()
    if not text:
        return []
    blocks: List[Dict[str, Any]] = []
    para_buf: List[str] = []
    quote_buf: List[str] = []
    list_items: List[str] = []
    list_ordered: Optional[bool] = None
    in_code = False
    code_buf: List[str] = []
    code_lang = ""
    last_heading = ""

    def flush_para() -> None:
        if not para_buf:
            return
        cleaned = _clean_inline_md(" ".join(para_buf))
        if cleaned:
            blocks.append({"type": "paragraph", "text": cleaned})
        para_buf.clear()

    def flush_quote() -> None:
        if not quote_buf:
            return
        body = "\n".join(quote_buf).strip()
        if body:
            blocks.append({"type": "quote", "text": body})
        quote_buf.clear()

    def flush_list() -> None:
        nonlocal list_ordered
        if not list_items:
            list_ordered = None
            return
        blocks.append({"type": "list", "ordered": bool(list_ordered), "items": list(list_items)})
        list_items.clear()
        list_ordered = None

    def flush_all() -> None:
        flush_para()
        flush_quote()
        flush_list()

    for raw_line in text.splitlines():
        trimmed = raw_line.strip()
        if trimmed.startswith("```"):
            if in_code:
                code = "\n".join(code_buf).strip()
                if code:
                    norm_lang = code_lang.lower()
                    blocks.append({
                        "type": "code",
                        "label": _code_block_label(code_lang, last_heading),
                        "lang": norm_lang or "text",
                        "code": code,
                    })
                code_buf.clear()
                code_lang = ""
                in_code = False
            else:
                flush_all()
                in_code = True
                rest = trimmed[3:].strip()
                code_lang = rest.split()[0] if rest else ""
            continue
        if in_code:
            code_buf.append(raw_line)
            continue
        if not trimmed or _MD_HR_RE.match(trimmed):
            flush_all()
            continue
        mh = _MD_HEADING_RE.match(trimmed)
        if mh:
            flush_all()
            level = min(3, len(mh.group(1)))
            heading_text = _clean_inline_md(mh.group(2))
            if heading_text:
                last_heading = heading_text[:28]
                blocks.append({"type": "heading", "level": level, "text": heading_text})
            continue
        if trimmed.startswith(">"):
            flush_para()
            flush_list()
            quote_buf.append(re.sub(r"^>\s?", "", trimmed))
            continue
        mu = _MD_UL_RE.match(trimmed)
        if mu:
            flush_para()
            flush_quote()
            if list_ordered is True:
                flush_list()
            list_ordered = False
            item_text = _clean_inline_md(mu.group(1))
            if item_text:
                list_items.append(item_text)
            continue
        mo = _MD_OL_RE.match(trimmed)
        if mo:
            flush_para()
            flush_quote()
            if list_ordered is False:
                flush_list()
            list_ordered = True
            item_text = _clean_inline_md(mo.group(1))
            if item_text:
                list_items.append(item_text)
            continue
        flush_quote()
        flush_list()
        para_buf.append(trimmed)

    if in_code and code_buf:
        code = "\n".join(code_buf).strip()
        if code:
            norm_lang = code_lang.lower()
            blocks.append({
                "type": "code",
                "label": _code_block_label(code_lang, last_heading),
                "lang": norm_lang or "text",
                "code": code,
            })
    flush_all()
    return blocks


def _clean_single_line(raw: Any) -> str:
    s = str(raw or "")
    s = _MD_CODE_BLOCK_RE.sub(" ", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _MD_INLINE_CODE_RE.sub(r"\1", s)
    s = _MD_BOLD_STAR_RE.sub(r"\1", s)
    s = _MD_BOLD_UNDER_RE.sub(r"\1", s)
    s = re.sub(r"[\r\n\t]+", " ", s)
    return re.sub(r" {2,}", " ", s).strip()


def _truncate_text(text: str, max_chars: int = MAX_FEED_SUMMARY_CHARS) -> str:
    s = str(text or "").strip()
    if len(s) <= max_chars:
        return s
    return s[: max(1, max_chars - 1)].rstrip() + "…"


def extract_copy_blocks(*texts: Any) -> List[Dict[str, str]]:
    """Extract fenced code blocks from body and/or context as [{label, lang, code}]."""
    combined = "\n\n".join(str(t or "").strip() for t in texts if str(t or "").strip())
    if not combined or "```" not in combined:
        return []
    blocks: List[Dict[str, str]] = []
    in_code = False
    buf: List[str] = []
    lang = ""
    last_heading = ""
    for raw_line in combined.splitlines():
        trimmed = raw_line.strip()
        if trimmed.startswith("```"):
            if in_code:
                code = "\n".join(buf).strip()
                if code:
                    norm_lang = lang.lower()
                    if (norm_lang == "copy" or not norm_lang) and last_heading:
                        label = last_heading
                    elif norm_lang == "copy":
                        label = "Copy"
                    elif lang:
                        label = lang.upper()
                    else:
                        label = "Snippet"
                    blocks.append({"label": label, "lang": norm_lang or "text", "code": code})
                buf = []
                lang = ""
                in_code = False
            else:
                in_code = True
                rest = trimmed[3:].strip()
                lang = rest.split()[0] if rest else ""
            continue
        if in_code:
            buf.append(raw_line)
        else:
            mh = _MD_HEADING_RE.match(trimmed)
            if mh and len(mh.group(1)) <= 3:
                last_heading = mh.group(2).strip()[:28]
    return blocks


def compute_item_view_model(it: Dict[str, Any]) -> Dict[str, Any]:
    """Compute canonical pre-shaped view-model fields shared by PWA, CLI, and Herdr Desktop."""
    subject = _clean_single_line(it.get("subject"))
    body = _clean_single_line(it.get("body"))
    raw_ctx = str(it.get("context") or "").strip()
    kind = str(it.get("kind") or "question").strip().lower()
    alert_meta = it.get("alert_meta") if isinstance(it.get("alert_meta"), dict) else None
    action_meta = it.get("action_meta") if isinstance(it.get("action_meta"), dict) else None
    links = it.get("links") if isinstance(it.get("links"), list) else []
    has_media = bool(it.get("has_media") or int(it.get("media_count") or 0) > 0)

    raw_steps = action_meta.get("steps") if (action_meta and isinstance(action_meta.get("steps"), list)) else []
    steps = [_clean_single_line(s) for s in raw_steps if isinstance(s, str) and s.strip()]
    step_count = len(steps)

    copy_blocks = extract_copy_blocks(it.get("body"), it.get("context"))
    has_commands = len(copy_blocks) > 0

    unblocks = _clean_single_line(action_meta.get("unblocks")) if action_meta else ""
    hint = _clean_single_line(action_meta.get("hint")) if action_meta else ""

    if alert_meta is not None:
        bd = alert_meta.get("breakdown") if isinstance(alert_meta.get("breakdown"), dict) else None
        bd_body = _clean_single_line(bd.get("body")) if bd else ""
        feed_summary = _truncate_text(bd_body) if bd_body else _truncate_text(body if body != subject else "")
    elif kind == "action":
        if unblocks:
            feed_summary = _truncate_text(unblocks)
        elif not body or body == subject or (steps and body == steps[0]):
            feed_summary = ""
        else:
            feed_summary = _truncate_text(body)
    else:
        feed_summary = _truncate_text(body) if (body and body != subject) else ""

    has_hidden_body = bool(kind == "action" and unblocks and body and body != unblocks and body != subject)
    has_details = bool(
        step_count > 0
        or has_commands
        or raw_ctx
        or any(isinstance(lk, dict) and lk.get("url") for lk in links)
        or has_media
        or has_hidden_body
    )

    badges: List[Dict[str, str]] = []
    if alert_meta is not None:
        sev = str(alert_meta.get("severity") or "watch").strip().lower()
        tone = "urgent" if sev == "urgent" else ("resolved" if sev == "resolved" else "watch")
        lbl = "Urgent" if sev == "urgent" else ("Resolved" if sev == "resolved" else "Watch")
        badges.append({"kind": "severity", "label": lbl, "tone": tone})
        badges.append({"kind": "primitive", "label": "Alert", "tone": tone})
    elif kind == "action":
        badges.append({"kind": "primitive", "label": "Action", "tone": "action"})
        if hint:
            badges.append({"kind": "hint", "label": hint, "tone": "muted"})
    elif kind == "notice":
        badges.append({"kind": "primitive", "label": "FYI", "tone": "muted"})
    else:
        badges.append({"kind": "primitive", "label": "Decision", "tone": "decision"})

    if alert_meta is None and str(it.get("urgency") or "").strip().lower() == "urgent":
        badges.append({"kind": "urgency", "label": "Urgent", "tone": "urgent"})
    try:
        rev = int(it.get("revision_count") or 1)
    except (TypeError, ValueError):
        rev = 1
    if rev > 1:
        badges.append({"kind": "revision", "label": f"v{rev}", "tone": "muted"})

    out = {
        "feed_summary": feed_summary,
        "copy_blocks": copy_blocks,
        "context_blocks": parse_context_blocks(raw_ctx),
        "step_count": step_count,
        "has_details": has_details,
        "has_commands": has_commands,
        "badges": badges,
    }
    receipt = format_reply_receipt(it)
    if receipt is not None:
        out["reply_receipt"] = receipt
    return out

# Thread timeline subjects hide real filesystem locations only (D72): the shared FS_PATH_RE shapes, plus any
# absolute path with two or more segments and any ~word/ (stricter than a proof, which keeps web routes).
# Ordinary slash phrases such as "A/B/C", "Yes/No", "10/10" or "Workers/DO" stay readable.
THREAD_PATH_RE = re.compile(r"(?<![\w/~.:-])/[\w.@+-]+/|(?<![\w/~])~[\w.-]*/|" + desk_d.FS_PATH_RE.pattern)


def item_media_slots(item: Dict[str, Any]) -> list[Optional[Path]]:
    """Stored media slots in stable index order (None for missing, symlinked, or disallowed entries)."""
    paths: list[str] = []
    raw_json = item.get("media_paths_json")
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list):
                paths.extend(str(p) for p in parsed if p)
        except ValueError:
            pass
    if item.get("media_path") and item["media_path"] not in paths:
        paths.insert(0, item["media_path"])
    slots: list[Optional[Path]] = []
    for raw in paths:
        try:
            cand = Path(raw)
            st = os.lstat(cand)
            if stat.S_ISREG(st.st_mode) and cand.suffix.lower() in ALLOWED_MEDIA_EXTS:
                slots.append(cand)
            else:
                slots.append(None)
        except OSError:
            slots.append(None)
    return slots


def media_type(p: Path) -> str:
    """How the deck shows a stored attachment: video, diagram or image."""
    ext = p.suffix.lower()
    return "video" if ext in ALLOWED_VIDEO_EXTS else ("diagram" if ext in ALLOWED_DIAGRAM_EXTS else "image")


_UNSHOWN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def display_name(name: str) -> str:
    """A file name as it may be shown: no control, format, bidi, surrogate or line-separator character."""
    return "".join(ch for ch in str(name)
                   if ch.isprintable() and unicodedata.category(ch) not in _UNSHOWN_CATEGORIES)


def _regular_size(p: Path) -> Optional[int]:
    """Size of p if it is still a regular file (never a symlink's own length); None otherwise."""
    try:
        st = os.lstat(p)
    except OSError:
        return None
    return int(st.st_size) if stat.S_ISREG(st.st_mode) else None


def item_attachments(item: Dict[str, Any]) -> list[Dict[str, Any]]:
    """Name, type and size of each attachment the deck would serve; files that vanished or were replaced by
    anything but a regular file are left out."""
    out: list[Dict[str, Any]] = []
    for p in item_media_list(item):
        size = _regular_size(p)
        if size is None:
            continue
        att: Dict[str, Any] = {"type": media_type(p), "bytes": size}
        name = display_name(p.name)
        if name:
            att = {"name": name, **att}
        out.append(att)
    return out


def item_media_list(item: Dict[str, Any]) -> list[Path]:
    return [p for p in item_media_slots(item) if p is not None]


CATCHUP_ROLLUP_KINDS = frozenset({"notice", "question", "fyi"})
_SKILL_REF_OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SKILL_REF_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def parse_item_skill_ref(raw_val: Any, *, expected_owner: str) -> Optional[Dict[str, str]]:
    """Defensively validate a persisted execution-bound ``item_skill_ref:<item_id>`` record."""
    own = expected_owner if isinstance(expected_owner, str) else ""  # the row's owner as stored: no strip, no fold
    if not own or not _SKILL_REF_OWNER_RE.fullmatch(own):
        return None
    if isinstance(raw_val, dict):
        parsed = raw_val
    elif isinstance(raw_val, str) and raw_val.strip():
        try:
            parsed = json.loads(raw_val)
        except ValueError:
            return None
    else:
        return None
    if not isinstance(parsed, dict):
        return None
    ref_owner = parsed.get("owner")
    ref_id = str(parsed.get("id") or "").strip().lower()
    ref_label = str(parsed.get("label") or "").strip().lower()
    if ref_owner != own or ref_id != "catch-up" or not _SKILL_REF_SLUG_RE.fullmatch(ref_label):
        return None
    return {"owner": own, "id": ref_id, "label": ref_label}


def load_item_skill_ref(conn: Any, item_id: Any, *, owner: str) -> Optional[Dict[str, str]]:
    """Load immutable execution-bound provenance for one item from ``meta['item_skill_ref:<id>']``."""
    try:
        iid = int(item_id)
    except (TypeError, ValueError):
        return None
    if iid < 1:
        return None
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?",
        (f"{desk_d.ITEM_SKILL_REF_META_PREFIX}{iid}",),
    ).fetchone()
    return parse_item_skill_ref(row["value"] if row is not None else None, expected_owner=owner)


def load_item_skill_refs(conn: Any, items: List[Dict[str, Any]]) -> Dict[int, Dict[str, str]]:
    """Batch-load immutable execution-bound provenance for serialized item lists (one SQLite query)."""
    by_id: Dict[int, str] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            iid = int(it.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if iid >= 1:
            by_id[iid] = it.get("owner") if isinstance(it.get("owner"), str) else ""
    if not by_id:
        return {}
    prefix = desk_d.ITEM_SKILL_REF_META_PREFIX
    keys = [f"{prefix}{iid}" for iid in by_id]
    ph = ",".join("?" for _ in keys)
    rows = conn.execute(f"SELECT key, value FROM meta WHERE key IN ({ph})", keys).fetchall()
    out: Dict[int, Dict[str, str]] = {}
    for row in rows:
        k = str(row["key"] or "")
        if not k.startswith(prefix):
            continue
        try:
            iid = int(k[len(prefix):])
        except ValueError:
            continue
        ref = parse_item_skill_ref(row["value"], expected_owner=by_id.get(iid, ""))
        if ref is not None:
            out[iid] = ref
    return out


def validate_item_skill_ref(item: Dict[str, Any], skill_ref: Any = None) -> Optional[Dict[str, str]]:
    """Attach execution-bound ``skill_ref`` only to eligible finished non-alert rollup cards."""
    if skill_ref is None:
        return None
    kind = str(item.get("kind") or "").strip().lower()
    if kind not in CATCHUP_ROLLUP_KINDS:
        return None
    if item.get("alert_meta") is not None:
        return None
    return parse_item_skill_ref(skill_ref, expected_owner=str(item.get("owner") or ""))


def serialize_item(
    it: Dict[str, Any],
    *,
    max_context_chars: int = MAX_API_CONTEXT_CHARS,
    skill_ref: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    topic = it.pop("topic_key", None)
    if str(topic or "").startswith("steer-welcome-"):
        it["quiet_release_welcome"] = True
    raw_ctx = str(it.get("context") or "")
    if len(raw_ctx) > max_context_chars:
        it["context_total_chars"] = len(raw_ctx)
        it["context_truncated"] = True
        it["context"] = raw_ctx[:max_context_chars]
    slots = item_media_slots(it)
    valid_entries = [(idx, p) for idx, p in enumerate(slots) if p is not None]
    it["media_count"] = len(valid_entries)
    it["has_media"] = len(valid_entries) > 0
    media_items: list[Dict[str, Any]] = []
    for idx, p in valid_entries:
        entry: Dict[str, Any] = {
            "url": f"/media/{it['id']}/{idx}",
            "type": media_type(p),
            # The client converts SVG to PNG for Copy, Share and long-press (D82).
            **({"svg": True} if p.suffix.lower() == ".svg" else {}),
        }
        name = display_name(p.name)  # the file name only, never its directory
        if name:
            entry["name"] = name
        size = _regular_size(p)
        if size is not None:  # gone or replaced since the slot check: the entry keeps its url, without a size
            entry["bytes"] = size
        media_items.append(entry)
    it["media_items"] = media_items
    try:
        parsed_links = json.loads(it.get("links_json") or "[]")
        it["links"] = parsed_links if isinstance(parsed_links, list) else []
    except ValueError:
        it["links"] = []
    try:
        parsed_reply_links = json.loads(it.get("reply_links_json") or "[]")
        it["reply_links"] = parsed_reply_links if isinstance(parsed_reply_links, list) else []
    except ValueError:
        it["reply_links"] = []
    try:
        parsed_opts = json.loads(it.get("options_json") or "[]")
        it["options"] = parsed_opts if isinstance(parsed_opts, list) else []
    except ValueError:
        it["options"] = []
    raw_alert_meta = it.get("alert_meta_json")
    if raw_alert_meta:
        try:
            parsed_meta = json.loads(raw_alert_meta)
            it["alert_meta"] = parsed_meta if isinstance(parsed_meta, dict) else None
            if it["alert_meta"] and isinstance(it["alert_meta"].get("history"), list):
                it["alert_meta"]["history"] = desk_d.order_alert_history(it["alert_meta"]["history"])
        except ValueError:
            it["alert_meta"] = None
    else:
        it["alert_meta"] = None
    raw_action_meta = it.get("action_meta_json")
    if raw_action_meta:
        try:
            parsed_am = json.loads(raw_action_meta)
            it["action_meta"] = parsed_am if isinstance(parsed_am, dict) else None
        except ValueError:
            it["action_meta"] = None
    else:
        it["action_meta"] = None
    try:
        parsed_revs = json.loads(it.get("revisions_json") or "[]")
        it["revisions"] = parsed_revs if isinstance(parsed_revs, list) else []
    except ValueError:
        it["revisions"] = []
    try:
        it["revision_count"] = max(1, int(it.get("revision_count") or 1))
    except (TypeError, ValueError):
        it["revision_count"] = 1
    it.pop("media_path", None)
    it.pop("media_paths_json", None)
    it.pop("links_json", None)
    it.pop("reply_links_json", None)
    it.pop("options_json", None)
    it.pop("alert_meta_json", None)
    it.pop("action_meta_json", None)
    it.pop("promotion_json", None)   # a standing-rule card's binding: CLI-only, never sent to a client
    it.pop("revisions_json", None)
    clean_turn_meta(it, it)
    clean_routine_meta(it, it)
    it.update(compute_item_view_model(it))
    clean_ref = validate_item_skill_ref(it, skill_ref)
    if clean_ref is not None:
        it["skill_ref"] = clean_ref
    else:
        it.pop("skill_ref", None)
    return it


def clean_turn_meta(row: Dict[str, Any], out: Dict[str, Any]) -> Dict[str, Any]:
    """Copy validated provider, model, effort, decision intent and review target from ``row`` onto ``out``.

    Unknown or empty values are dropped rather than passed through, so a client can trust what it gets.
    """
    prov = desk_d.normalize_provider(row.get("provider"))
    raw_model = row.get("model", "")
    model = desk_d.normalize_model(raw_model)
    effort = desk_d.normalize_effort(row.get("effort"))
    intent = row.get("decision_intent")
    target = row.get("target_provider")
    for key in ("provider", "model", "effort", "decision_intent", "target_provider"):
        out.pop(key, None)
    if prov:
        out["provider"] = prov
    if model or raw_model is None:
        out["model"] = model if model else None
    if effort:
        out["effort"] = effort
    if isinstance(intent, str) and intent in desk_d.DECISION_INTENTS:
        out["decision_intent"] = intent
        if intent in desk_d.REVIEW_INTENTS and isinstance(target, str) and target in desk_d.TARGET_PROVIDERS:
            out["target_provider"] = target
    return out


def clean_routine_meta(row: Dict[str, Any], out: Dict[str, Any]) -> Dict[str, Any]:
    """Attach validated same-owner ``routine_id`` and ``routine_ref`` when present; fail closed otherwise."""
    rid = desk_d.normalize_routine_id(row.get("routine_id"))
    owner = row.get("owner") if isinstance(row.get("owner"), str) else ""  # as stored: 'Ops' is not 'ops'
    out.pop("routine_id", None)
    out.pop("routine_ref", None)
    if rid and _SKILL_REF_OWNER_RE.fullmatch(owner):
        out["routine_id"] = rid
        out["routine_ref"] = {"owner": owner, "id": rid}
    return out


_THREAD_COLS = (
    "id, code, parent_code, folded_into, subject, kind, status, decision_id, reply_text, created_at, resolved_at, "
    "provider, model, effort, decision_intent, target_provider, (options_json IS NOT NULL AND options_json NOT IN ('', '[]')) AS has_options"
)


def attach_thread(d: desk_d.DeskDaemon, item: Dict[str, Any]) -> Dict[str, Any]:
    item["thread"] = []
    # The thread is walked inside the card's own workspace, exactly as archived on its row (bound in every query
    # below). Today's config is not asked: a retired workspace id, or one spelled in another case, keeps its thread.
    owner = item.get("owner")
    if not isinstance(owner, str) or not HISTORY_OWNER_RE.fullmatch(owner):
        return item
    # The opened card is serialized already (its raw columns are cleaned), so read its turn metadata fresh.
    self_row = d.conn.execute(f"SELECT {_THREAD_COLS} FROM items WHERE id = ?", (item["id"],)).fetchone()
    rows = [dict(self_row) if self_row is not None else item]
    seen = {item["id"]}
    for _ in range(12):
        up_code = rows[-1]["parent_code"] or rows[-1].get("folded_into")
        if not up_code:
            break
        parent = d.conn.execute(
            f"""SELECT {_THREAD_COLS}
               FROM items WHERE UPPER(code) = UPPER(?) AND owner = ?""",
            (up_code, owner),
        ).fetchone()
        if parent is None or parent["id"] in seen:
            break
        seen.add(parent["id"])
        rows.append(dict(parent))
    # Visit the opened card's children and folded siblings first, then fill the remaining slots from its ancestors.
    # Each lookup is two index searches (an OR of the two would read the whole workspace), skips previously visited
    # rows and returns at most the remaining budget.
    for node in rows:
        remaining = 25 - len(rows)
        if remaining == 0:
            break
        visited_params = ", ".join("?" for _ in seen)
        children = d.conn.execute(
            f"""SELECT {_THREAD_COLS}
                FROM items
                WHERE id IN (
                    SELECT child.id FROM items i JOIN items child ON {desk_d.WAITING_CHILD_SQL} WHERE i.id = ?
                    UNION ALL
                    SELECT id FROM items WHERE owner = ? AND folded_into IS NOT NULL AND UPPER(folded_into) = UPPER(?))
                  AND id NOT IN ({visited_params})
                ORDER BY created_at DESC, id DESC LIMIT ?""",
            (node["id"], owner, node["code"], *seen, remaining),
        ).fetchall()
        for child in children:
            rows.append(dict(child))
            seen.add(child["id"])
    if len(rows) > 1:
        for row in sorted(rows, key=lambda r: (r["created_at"], r["id"])):
            code = row["code"].upper()
            if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,4}", code):
                continue
            subject = desk_d.CONTROL_CHAR_RE.sub("", row["subject"] or "").strip()
            if desk_d.credential_like_with_urls(subject) or desk_d.LOCAL_PATH_RE.search(subject) or THREAD_PATH_RE.search(subject):
                subject = "[redacted]"
            # Only return the small set of fields the timeline renders.
            entry: Dict[str, Any] = {
                "code": code, "subject": subject[:120], "kind": "dump" if row["kind"] == "dump" else "card",
            }
            # Turn metadata for the timeline: the link up (escalation walk), when it was written and answered,
            # which model family wrote it, and what the operator's tap meant. All allowlisted or format-checked.
            parent = str(row.get("parent_code") or "").strip().upper()
            if desk_d.CARD_CODE_RE.fullmatch(parent):
                entry["parent_code"] = parent
            for ts_key in ("created_at", "resolved_at"):
                ts = str(row.get(ts_key) or "")
                if desk_d.ALERT_ISO_RE.fullmatch(ts):
                    entry[ts_key] = ts
            if row.get("has_options"):
                entry["has_options"] = True
            clean_turn_meta(row, entry)
            if row.get("status") == "open":
                entry.pop("decision_intent", None)
                entry.pop("target_provider", None)
            folded_into = str(row.get("folded_into") or "").strip().upper()
            if folded_into:
                entry["state"] = "folded"
                if desk_d.CARD_CODE_RE.fullmatch(folded_into):
                    entry["folded_into"] = folded_into
            elif row.get("status") != "open" and row.get("kind") != "dump":
                entry["state"] = "answered" if (row.get("status") in ("answered", "delivered") or row.get("decision_id")) else str(row.get("status") or "closed")
                raw_reply = desk_d.CONTROL_CHAR_RE.sub("", str(row.get("reply_text") or "")).strip()
                raw_reply = re.sub(r"\s+", " ", raw_reply)
                if raw_reply:
                    if desk_d.credential_like_with_urls(raw_reply) or desk_d.LOCAL_PATH_RE.search(raw_reply) or THREAD_PATH_RE.search(raw_reply):
                        raw_reply = "[redacted]"
                    else:
                        stripped = strip_wire_prefix(raw_reply)
                        if stripped:
                            raw_reply = stripped
                    entry["reply"] = raw_reply if len(raw_reply) <= 80 else raw_reply[:79].rstrip() + "…"
            item["thread"].append(entry)
    return item


def local_today_start_iso(now_dt: dt.datetime, *, tz_name: str = LOCAL_TZ_NAME) -> str:
    """Return UTC ISO timestamp for midnight of today in the operator's local timezone."""
    if ZoneInfo is not None:
        try:
            tz = ZoneInfo(tz_name)
            local_now = now_dt.astimezone(tz)
            start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            return desk_d.iso_utc(start_local.astimezone(dt.timezone.utc))
        except Exception:
            pass
    start_utc = now_dt.astimezone(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return desk_d.iso_utc(start_utc)


def recent_stats(d: desk_d.DeskDaemon, *, tz_name: str = LOCAL_TZ_NAME) -> Dict[str, int]:
    """Today's counts. `cleared_today` counts cards; `threads_today` counts threads, exactly as History › Today does."""
    today_iso = local_today_start_iso(d.now_fn(), tz_name=tz_name)
    # Every state poll reads these. Two statements, so idx_items_archived_at answers both without reading the ledger.
    today = ["status != 'open'", "COALESCE(resolved_at, created_at) >= ?"]
    total = d.conn.execute("SELECT COUNT(*) FROM items WHERE status != 'open'").fetchone()[0]
    row = d.conn.execute(
        f"SELECT COUNT(*) AS cleared, COALESCE(SUM(kind = 'dump'), 0) AS dumps FROM items WHERE {' AND '.join(today)}",
        (today_iso,),
    ).fetchone()
    return {
        "total_recent": int(total),
        "cleared_today": int(row["cleared"]),
        "decisions_today": int(row["cleared"]) - int(row["dumps"]),
        "dumps_today": int(row["dumps"]),
        "threads_today": sum(_history_thread_tally(d.conn, today, [today_iso])[0].values()),
    }


HISTORY_WINDOWS = ("today", "week", "earlier", "all")
HISTORY_GROUPS = ("thread",)
HISTORY_Q_MAX_CHARS = 120
HISTORY_Q_MAX_TERMS = 6
HISTORY_THREAD_DEPTH = 12
HISTORY_WAITING_AFTER = dt.timedelta(minutes=30)
_HISTORY_DASH_OPTION_RE = re.compile(r"^([A-Z])\s*[—–-]\s+(.+)$", re.DOTALL)
_HISTORY_FOLDED_RE = re.compile(r"^folded into\b", re.IGNORECASE)


def local_day_start_iso(now_dt: dt.datetime, *, days_back: int = 0, tz_name: str = LOCAL_TZ_NAME) -> str:
    """UTC ISO for local midnight `days_back` days before today (DST-safe: steps whole local days)."""
    if ZoneInfo is not None:
        try:
            tz = ZoneInfo(tz_name)
            local_day = now_dt.astimezone(tz).date() - dt.timedelta(days=days_back)
            start_local = dt.datetime(local_day.year, local_day.month, local_day.day, tzinfo=tz)
            return desk_d.iso_utc(start_local.astimezone(dt.timezone.utc))
        except Exception:
            pass
    day = now_dt.astimezone(dt.timezone.utc).date() - dt.timedelta(days=days_back)
    return desk_d.iso_utc(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc))


def clean_history_query(raw: Any) -> str:
    """Bound a History search string: control chars out, whitespace collapsed, <= 120 chars."""
    s = str(raw or "")
    if len(s) > 4 * HISTORY_Q_MAX_CHARS:
        raise ValueError("q too long")
    s = re.sub(r"\s+", " ", desk_d.CONTROL_CHAR_RE.sub(" ", s)).strip()
    return s[:HISTORY_Q_MAX_CHARS].strip()


def _history_terms(q: str) -> List[str]:
    """Plain substring terms (no query syntax at all: quotes, *, OR, -- are just characters)."""
    terms: List[str] = []
    for t in q.lower().split(" "):
        if t and t not in terms:
            terms.append(t)
    return terms[:HISTORY_Q_MAX_TERMS]


def _history_clean_text(raw: Any, limit: int = 120) -> str:
    s = re.sub(r"\s+", " ", desk_d.CONTROL_CHAR_RE.sub(" ", str(raw or ""))).strip()
    if not s:
        return ""
    if desk_d.credential_like_with_urls(s) or desk_d.LOCAL_PATH_RE.search(s) or THREAD_PATH_RE.search(s):
        return "[redacted]"
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def _parse_iso(raw: Any) -> Optional[dt.datetime]:
    try:
        v = dt.datetime.fromisoformat(str(raw or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return v if v.tzinfo else v.replace(tzinfo=dt.timezone.utc)


def history_outcome(row: Dict[str, Any], ack: Optional[Dict[str, Any]], now_dt: dt.datetime) -> Dict[str, Any]:
    """What happened on a history turn: {type, letter?, text}. Never returns a raw wire prefix or bare 'Acknowledged'."""
    raw = desk_d.CONTROL_CHAR_RE.sub(" ", str(row.get("reply_text") or "")).strip()
    reply = strip_wire_prefix(raw)
    status = _history_clean_text((ack or {}).get("status"))
    ack_type = "done" if (ack or {}).get("done") else "working"
    folded = str(row.get("folded_into") or "").strip().upper()
    kind = str(row.get("kind") or "")
    if folded or _HISTORY_FOLDED_RE.match(reply):
        target = str(row.get("folded_title") or "").strip() or (folded if desk_d.CARD_CODE_RE.fullmatch(folded) else "")
        if not target:
            target = re.sub(r"^folded into\s*", "", reply, flags=re.IGNORECASE)
        return {"type": "folded", "text": _history_clean_text(target)}
    if kind == "dump":
        if status:
            return {"type": ack_type, "text": status}
        first = str(row.get("summary") or "").strip().split("\n", 1)[0]
        return {"type": "note", "text": _history_clean_text(strip_wire_prefix(first))}
    m_ack = _ACK_REPLY_RE.match(reply)
    if m_ack or (kind == "notice" and not reply):
        # An FYI tap: say what the agent did with it, never the stored word "Acknowledged".
        return {"type": "read", "text": status or _history_clean_text((m_ack.group(1) or "") if m_ack else "")}
    m_opt = _OPTION_REPLY_RE.match(reply)
    m_dash = _HISTORY_DASH_OPTION_RE.match(reply) if row.get("has_options") else None
    m = m_opt if (m_opt and m_opt.group(1).isalpha()) else m_dash
    if m:
        out = {"type": "chose", "letter": m.group(1).upper(), "text": _history_clean_text(m.group(2))}
        if status:
            out["status"] = status
        return out
    m_done = _DONE_REPLY_RE.match(reply)
    if m_done and not status:
        return {"type": "done", "text": _history_clean_text(m_done.group(1) or "")}
    for rx, label in ((_YES_REPLY_RE, "Approved"), (_NO_REPLY_RE, "Declined"), (_HOLD_REPLY_RE, "Held")):
        mm = rx.match(reply)
        if mm:
            detail = _history_clean_text(mm.group(1) or "")
            out = {"type": "chose", "text": f"{label} · {detail}" if detail else label}
            if status:
                out["status"] = status
            return out
    if status:
        return {"type": ack_type, "text": status}
    if reply:
        at = _parse_iso(row.get("resolved_at") or row.get("created_at"))
        # The agent answered with a follow-up card (still on the deck): that is not a dropped thread.
        late = at is not None and (now_dt - at) >= HISTORY_WAITING_AFTER and not row.get("followed")
        return {"type": "waiting" if late else "replied", "text": _history_clean_text(reply)}
    st = str(row.get("status") or "")
    return {"type": "read", "text": "Expired" if st == "expired" else ("Held" if st == "held" else "")}


# Meta keyed by a bare code (waiting_ack:<CODE>, parked_action:<CODE>) names no workspace. A normalized code that names
# more than one row cannot say whose it is, however the rows' owners are spelled ('Ops' and 'ops' are two workspaces),
# so nothing keyed by it is shown on any of them. Counted across the whole items table, never the page.
_SHARED_CODE_SQL = "SELECT UPPER(code) FROM items WHERE UPPER(code) IN ({marks}) GROUP BY UPPER(code) HAVING COUNT(*) > 1"


def _clean_codes(codes: Any) -> List[str]:
    return sorted({c for c in (str(raw or "").strip().upper() for raw in codes) if desk_d.CARD_CODE_RE.fullmatch(c)})


def shared_codes(conn: Any, codes: Any) -> set:
    """Of `codes`, the normalized ones that name more than one row (see _SHARED_CODE_SQL)."""
    clean = _clean_codes(codes)
    if not clean:
        return set()
    return {r[0] for r in conn.execute(_SHARED_CODE_SQL.format(marks=",".join("?" * len(clean))), clean).fetchall()}


def load_waiting_acks(conn: Any, codes: List[str]) -> Dict[str, Dict[str, Any]]:
    """All waiting_ack:<CODE> rows for `codes` in ONE query (no per-row SELECT). A code that names more than one
    row is omitted entirely (_SHARED_CODE_SQL)."""
    clean = _clean_codes(codes)
    if not clean:
        return {}
    marks = ",".join("?" * len(clean))
    rows = conn.execute(
        f"SELECT key, value FROM meta WHERE key IN ({marks}) AND UPPER(SUBSTR(key, 13)) NOT IN ("
        f"{_SHARED_CODE_SQL.format(marks=marks)})",
        [*(f"waiting_ack:{c}" for c in clean), *clean],
    ).fetchall()
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        parsed = _parse_waiting_ack(r["value"])
        if parsed is not None:
            out[str(r["key"]).split(":", 1)[1]] = parsed
    return out


def _drop_title_echo(outcome: Dict[str, Any], title: str) -> Dict[str, Any]:
    """A note whose title is its own first line says nothing new on the outcome line: show just `Note`."""
    head = str(title or "").rstrip("\u2026").strip().lower()
    if outcome.get("type") == "note" and head and str(outcome.get("text") or "").lower().startswith(head):
        outcome["text"] = ""
    return outcome


def load_followed_codes(conn: Any, rows: List[Dict[str, Any]]) -> set:
    """(owner, CODE) pairs that have at least one same-owner child card of any status, in ONE query."""
    want = {(str(r.get("owner") or ""), str(r.get("code") or "").strip().upper()) for r in rows}
    want = {w for w in want if desk_d.CARD_CODE_RE.fullmatch(w[1])}
    if not want:
        return set()
    clean = sorted({c for _, c in want})
    marks = ",".join("?" * len(clean))
    got = conn.execute(f"SELECT DISTINCT owner, UPPER(parent_code) AS p FROM items WHERE UPPER(parent_code) IN ({marks})", clean)
    return {(r["owner"], r["p"]) for r in got.fetchall()} & want


def _history_title(subject: Any, summary: Any) -> str:
    subj = str(subject or "").strip()
    if subj and subj != desk_d.DUMP_SUBJECT_SENTINEL and subj != "Thought dump":
        return _history_clean_text(subj)
    first = str(summary or "").strip().split("\n", 1)[0]
    return _history_clean_text(first, 80) or "Thought dump"


# Thread titles and previews share this projection. Only archived dumps can supply
# either, and History must screen their entire first line before clipping it.
_THREAD_SUMMARY = (
    "CASE WHEN kind != 'dump' THEN SUBSTR(body, 1, 140) "
    "WHEN status IN ('answered', 'delivered') THEN body END"
)


def _history_cols(*, threaded: bool = False) -> str:
    summary = _THREAD_SUMMARY if threaded else "SUBSTR(body, 1, 140)"
    return (
        f"id, code, kind, owner, status, subject, {summary} AS summary, reply_text, created_at, resolved_at, "
        "routine_id, folded_into, (options_json IS NOT NULL AND options_json NOT IN ('', '[]')) AS has_options"
    )


# A workspace id as archived on a row: the History ledger and Detail match it exactly, never through today's config.
HISTORY_OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def _history_where(owner: Optional[str], kind: Optional[str], *, exact_owner: bool = False) -> tuple:
    where = ["status != 'open'"]
    params: List[Any] = []
    # Only an omitted owner (None) means every workspace. A supplied one is used exactly as supplied: a blank or a
    # padded id names no workspace and is refused, never read as "no filter" and never trimmed into another id.
    if owner is not None and exact_owner:
        # A History card pages by the owner string its rows were archived under. No lookup in today's config and no
        # alias: a retired workspace id still owns its threads, and an id never resolves to another workspace.
        if not isinstance(owner, str) or not HISTORY_OWNER_RE.fullmatch(owner):
            raise ValueError(f"unknown owner: {owner!r}")
        where.append("owner = ?")
        params.append(owner)
    elif owner is not None:
        # The flat feed takes a workspace of today's config by its id, exactly. An alias is typed text, not an id.
        own = desk_d.live_owner(owner)
        if own is None:
            raise ValueError(f"unknown owner: {owner!r}")
        where.append("owner = ?")
        params.append(own)
    if kind:
        k = str(kind).strip().lower()
        if k == "dumps":
            where.append("kind = 'dump'")
        elif k == "decisions":
            where.append("kind != 'dump'")
        elif k == "actions":
            where.append("kind = 'action'")
        elif k == "alerts":
            where.append("alert_key IS NOT NULL AND alert_key != ''")
        else:
            raise ValueError(f"unknown kind filter: {kind!r}")
    return where, params


def _history_window(window: Optional[str], now_dt: dt.datetime, tz_name: str) -> tuple:
    w = str(window or "").strip().lower()
    if w and w not in HISTORY_WINDOWS:
        raise ValueError(f"unknown window: {window!r}")
    if w == "today":
        return w, local_day_start_iso(now_dt, tz_name=tz_name), None
    if w == "week":
        return w, local_day_start_iso(now_dt, days_back=6, tz_name=tz_name), None
    if w == "earlier":
        return w, None, local_day_start_iso(now_dt, days_back=6, tz_name=tz_name)
    return (w or "all"), None, None


def _history_text_match(alias: str, terms: List[str]) -> tuple:
    """Every term must appear (case-insensitive substring) in subject, body or reply. INSTR: no LIKE wildcards."""
    blob = f"LOWER(COALESCE({alias}.subject,'') || ' ' || COALESCE({alias}.body,'') || ' ' || COALESCE({alias}.reply_text,''))"
    return " AND ".join(f"INSTR({blob}, ?) > 0" for _ in terms), list(terms)


_HISTORY_GEN_RE = re.compile(r"[0-9a-f]{16}")


class _HistoryGen:
    """SQLite aggregate: one workspace's ledger generation, an order-free hash of every thread it holds in the
    filtered range (root, newest turn's time and id, turns). Any thread arriving, leaving, moving or growing changes it."""

    def __init__(self) -> None:
        self.acc = 0

    def step(self, root: Any, last_at: Any, last_id: Any, turns: Any) -> None:
        row = f"{root}\x1f{last_at}\x1f{last_id}\x1f{turns}".encode("utf-8")
        self.acc = (self.acc + int.from_bytes(hashlib.blake2b(row, digest_size=8).digest(), "big")) % (1 << 64)

    def finalize(self) -> str:
        return f"{self.acc:016x}"


def _history_cursor(before: Optional[str]) -> Optional[tuple]:
    """`<last_at>~<last_id>~<gen>`: the position of the last thread a page returned, and the generation of the
    workspace's ledger it was cut from. The next page is strictly older, and only served from that same ledger."""
    raw = str(before or "")
    if not raw:
        return None
    parts = raw.split("~")
    if len(parts) != 3:
        raise ValueError("bad before cursor")
    at, row_id, gen = parts
    if (not at or len(at) > 64 or not row_id.isascii() or not row_id.isdigit() or len(row_id) > 18
            or not _HISTORY_GEN_RE.fullmatch(gen)):
        raise ValueError("bad before cursor")
    return at, int(row_id), gen


@contextlib.contextmanager
def _read_snapshot(conn: Any):
    """Run several SELECTs against one database snapshot, so a page's rows, counts and `more` always agree."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN")
    try:
        yield
    finally:
        conn.rollback()


def query_recent_activity(
    d: desk_d.DeskDaemon,
    *,
    offset: int = 0,
    limit: int = 25,
    owner: Optional[str] = None,
    kind: Optional[str] = None,
    group: Optional[str] = None,
    q: Optional[str] = None,
    window: Optional[str] = None,
    before: Optional[str] = None,
    tz_name: str = LOCAL_TZ_NAME,
) -> Dict[str, Any]:
    """Paginated recent activity. Default: one row per archived card (unchanged shape plus `outcome`).
    group=thread: one row per thread root; q= plain-text search; window=today|week|earlier|all.

    group=thread is the History ledger, and the server owns every number on it:
    - `counts` {workspace: threads} for the whole filtered range; `total` is their sum.
    - `more` {workspace: {left, before}}: threads older than this page's last row, and the cursor that loads them
      (`owner=<workspace>&before=<cursor>`). A cursor is a position in one generation of that workspace's ledger.
    - `stale: true` (no rows, no `more`): the workspace's ledger changed since the cursor was cut (a thread arrived,
      grew, moved or left, or the range rolled over at midnight). The server never pages across two ledgers; the
      client drops what it holds and asks for page 1 again.
    - `owner` is matched exactly as archived, so a retired workspace id still pages."""
    with _read_snapshot(d.conn):
        return _query_recent_activity(d, offset, limit, owner, kind, group, q, window, before, tz_name)


def _query_recent_activity(
    d: desk_d.DeskDaemon, offset: int, limit: int, owner: Optional[str], kind: Optional[str], group: Optional[str],
    q: Optional[str], window: Optional[str], before: Optional[str], tz_name: str,
) -> Dict[str, Any]:
    raw_off = int(offset)
    if raw_off < 0 or raw_off > SQLITE_MAX_INT:
        raise ValueError("offset out of range")
    off = raw_off
    raw_lim = int(limit)
    if raw_lim < 1 or raw_lim > SQLITE_MAX_INT:
        raise ValueError("limit out of range")
    lim = min(50, raw_lim)
    grp = str(group or "").strip().lower()
    if grp and grp not in HISTORY_GROUPS:
        raise ValueError(f"unknown group: {group!r}")
    now_dt = d.now_fn()
    win, since, until = _history_window(window, now_dt, tz_name)
    query = clean_history_query(q)
    terms = _history_terms(query)
    cursor = _history_cursor(before)
    if cursor and (grp != "thread" or not owner):
        raise ValueError("before needs group=thread and owner")
    where, params = _history_where(owner, kind, exact_owner=grp == "thread")
    at_sql = "COALESCE(resolved_at, created_at)"
    if since:
        where.append(f"{at_sql} >= ?")
        params.append(since)
    if until:
        where.append(f"{at_sql} < ?")
        params.append(until)
    extra: Dict[str, Any] = {}
    if grp == "thread":
        items, counts, more, stale = _query_history_threads(d, where, params, terms, off, lim, now_dt, cursor)
        total = sum(counts.values())
        has_more = bool(more)
        extra.update(group="thread", counts=counts, more=more)
        if stale:
            extra["stale"] = True
    else:
        if terms:
            m_sql, m_params = _history_text_match("items", terms)
            where.append(m_sql)
            params.extend(m_params)
        where_sql = " AND ".join(where)
        total = int(d.conn.execute(f"SELECT COUNT(*) FROM items WHERE {where_sql}", params).fetchone()[0] or 0)
        rows = [dict(r) for r in d.conn.execute(
            f"SELECT {_history_cols()} FROM items WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, lim, off],
        ).fetchall()]
        acks = load_waiting_acks(d.conn, [r["code"] for r in rows])
        followed = load_followed_codes(d.conn, rows)
        items = []
        for r in rows:
            r["followed"] = (r["owner"], str(r["code"]).upper()) in followed
            out = {k: r[k] for k in ("code", "kind", "owner", "status", "subject", "summary", "reply_text", "resolved_at", "routine_id")}
            out["outcome"] = _drop_title_echo(
                history_outcome(r, acks.get(str(r["code"]).upper()), now_dt), _history_title(r["subject"], r["summary"]))
            items.append(clean_routine_meta(out, out))
        has_more = (off + len(items)) < total
    if grp == "thread":
        extra["history_range_ends_at"] = local_day_start_iso(now_dt, days_back=-1, tz_name=tz_name)
    if window:
        extra["window"] = win
    if query:
        extra["q"] = query
    return {
        "items": items,
        "total": total,
        "offset": off,
        "limit": lim,
        "has_more": has_more,
        "stats": recent_stats(d, tz_name=tz_name),
        **extra,
    }


_HISTORY_OLDER_SQL = "(last_at < ? OR (last_at = ? AND last_id < ?))"


def _history_thread_sql(where: List[str], terms: List[str]) -> tuple:
    """(ctes, conds, cond_params): `t` holds one row per thread (owner, root, turns, last_at, last_id), rolled up from
    the archived turns matching `where`. `conds` keeps the threads matching `terms` (any turn)."""
    conds, cond_params = [], []
    if terms:
        m_sql, m_params = _history_text_match("mi", terms)
        conds.append(f"EXISTS (SELECT 1 FROM rooted mr JOIN items mi ON mi.id = mr.id "
                     f"WHERE mr.root = t.root AND mi.owner = t.owner AND {m_sql})")
        cond_params = m_params
    ctes = f"""
        WITH RECURSIVE
        base AS (SELECT id, owner, code, parent_code, COALESCE(resolved_at, created_at) AS at FROM items WHERE {" AND ".join(where)}),
        up(id, owner, node, parent, depth) AS (
            SELECT id, owner, UPPER(code), UPPER(COALESCE(parent_code, '')), 0 FROM base
            UNION ALL
            SELECT up.id, up.owner, UPPER(p.code), UPPER(COALESCE(p.parent_code, '')), up.depth + 1
            FROM up JOIN items p ON UPPER(p.code) = up.parent AND p.owner = up.owner
            WHERE up.parent != '' AND up.depth < {HISTORY_THREAD_DEPTH}
        ),
        rooted AS (SELECT id, owner, node AS root, MAX(depth) AS depth FROM up GROUP BY id),
        ranked AS (
            SELECT b.owner AS owner, r.root AS root, b.at AS at, b.id AS id,
                   ROW_NUMBER() OVER (PARTITION BY b.owner, r.root ORDER BY b.at DESC, b.id DESC) AS rn,
                   COUNT(*) OVER (PARTITION BY b.owner, r.root) AS turns
            FROM base b JOIN rooted r ON r.id = b.id
        ),
        t AS (SELECT owner, root, turns, at AS last_at, id AS last_id FROM ranked WHERE rn = 1)"""
    return ctes, conds, cond_params


def _history_thread_tally(
    conn: Any, where: List[str], params: List[Any], terms: Optional[List[str]] = None, boundary: Optional[tuple] = None
) -> tuple:
    """({workspace: threads}, {workspace: threads older than `boundary`}, {workspace: generation}) for the archived
    turns matching `where`.

    The ONE definition behind every History number: a card's count, what its Load more still holds, the page total and
    today's tab count. `boundary` is a (last_at, last_id) position; without one nothing counts as older. A workspace's
    generation (_HistoryGen) names the exact set of threads these numbers were counted from."""
    ctes, conds, cond_params = _history_thread_sql(where, terms or [])
    at, row_id = boundary or ("", 0)
    conn.create_aggregate("steer_history_gen", 4, _HistoryGen)
    rows = conn.execute(
        f"{ctes} SELECT owner, COUNT(*) AS n, SUM({_HISTORY_OLDER_SQL}) AS older, "
        f"steer_history_gen(root, last_at, last_id, turns) AS gen FROM t "
        f"{'WHERE ' + ' AND '.join(conds) if conds else ''} GROUP BY owner",
        [*params, at, at, row_id, *cond_params]).fetchall()
    counts = {str(r["owner"]): int(r["n"]) for r in rows}
    older = {str(r["owner"]): int(r["older"]) for r in rows if int(r["older"] or 0) > 0}
    gens = {str(r["owner"]): str(r["gen"]) for r in rows}
    return counts, older, gens


def _history_thread_page(
    conn: Any, where: List[str], params: List[Any], terms: List[str], cursor: Optional[tuple], lim: int, off: int
) -> tuple:
    """(page rows, counts, older, gens): one page of threads and _history_thread_tally's numbers for the same range.

    One statement, so the roll-up (the whole cost, whatever the page) runs once: `hits` is read by the page and by the
    tally, and only the page's rows leave SQLite, each carrying the tally as JSON. An empty page has no row to carry it."""
    ctes, conds, cond_params = _history_thread_sql(where, terms)
    conn.create_aggregate("steer_history_gen", 4, _HistoryGen)
    rows = conn.execute(f"""{ctes},
        hits AS (SELECT owner, root, turns, last_at, last_id FROM t {'WHERE ' + ' AND '.join(conds) if conds else ''}),
        page AS (SELECT * FROM hits {'WHERE ' + _HISTORY_OLDER_SQL if cursor else ''}
                 ORDER BY last_at DESC, last_id DESC LIMIT ? OFFSET ?),
        edge AS (SELECT last_at AS at, last_id AS id FROM page ORDER BY last_at, last_id LIMIT 1),
        tally AS (SELECT owner, COUNT(*) AS n, SUM(last_at < edge.at OR (last_at = edge.at AND last_id < edge.id)) AS older,
                         steer_history_gen(root, last_at, last_id, turns) AS gen FROM hits, edge GROUP BY owner)
        SELECT page.*, (SELECT json_group_array(json_array(owner, n, older, gen)) FROM tally) AS tally
        FROM page ORDER BY last_at DESC, last_id DESC
    """, [*params, *cond_params, *((cursor[0], cursor[0], cursor[1]) if cursor else ()), lim, off]).fetchall()
    if not rows:
        return ([], *_history_thread_tally(conn, where, params, terms))
    tally = json.loads(rows[0]["tally"])
    return ([dict(r) for r in rows], {t[0]: t[1] for t in tally}, {t[0]: t[2] for t in tally if t[2]}, {t[0]: t[3] for t in tally})


def _query_history_threads(
    d: desk_d.DeskDaemon, where: List[str], params: List[Any], terms: List[str], off: int, lim: int,
    now_dt: dt.datetime, cursor: Optional[tuple] = None,
) -> tuple:
    """Roll archived turns up to their thread root (parent_code walk, same owner, bounded depth) and page by thread in SQL.

    Returns (page items, counts, more, stale): `counts` {workspace: threads} is the whole filtered range, never just
    this page; `more` {workspace: {left, before}} is what lies past this page's last row and the cursor to load it.
    A `cursor` (one workspace's, see _history_cursor) is honoured only while that workspace's ledger is still the
    generation the cursor was cut from. Otherwise the page is `stale`: no rows and no `more`, so a continuation can
    never skip, repeat or strand a thread, and never mixes two days of a range.
    Each thread's latest turn is ONE row, ranked by (at DESC, id DESC), so its time, code and outcome always agree.
    Root/fold/follow-up/ack lookups are keyed by (owner, CODE) so legacy duplicate codes never cross workspaces."""
    page, counts, older, gens = _history_thread_page(d.conn, where, params, terms, cursor, lim, off)
    # An empty page means nothing lies at or past this position, so nothing is left to load from it.
    boundary = (page[-1]["last_at"], page[-1]["last_id"]) if page else None
    if cursor and set(gens.values()) != {cursor[2]}:
        return [], counts, {}, True
    more = {own: {"left": n, "before": f"{boundary[0]}~{boundary[1]}~{gens[own]}"} for own, n in older.items()} if boundary else {}
    if not page:
        return [], counts, more, False
    last_ids = [t["last_id"] for t in page]
    marks = ",".join("?" * len(last_ids))
    last_rows = {r["id"]: dict(r) for r in d.conn.execute(
        f"SELECT {_history_cols(threaded=True)} FROM items WHERE id IN ({marks})", last_ids).fetchall()}
    want = {(t["owner"], t["root"]) for t in page}
    want |= {(r["owner"], str(r.get("folded_into") or "").upper()) for r in last_rows.values() if r.get("folded_into")}
    want = {w for w in want if w[1]}
    root_rows: Dict[tuple, Dict[str, Any]] = {}
    if want:
        pairs = sorted(want)
        pmarks = " OR ".join("(owner = ? AND UPPER(code) = ?)" for _ in pairs)
        for r in d.conn.execute(
            "SELECT UPPER(code) AS ucode, owner, kind, status, context_ref, subject, "
            f"{_THREAD_SUMMARY} AS summary FROM items "
            f"WHERE {pmarks} ORDER BY id", [v for pair in pairs for v in pair]).fetchall():
            root_rows.setdefault((r["owner"], r["ucode"]), dict(r))
    acks = load_waiting_acks(d.conn, [r["code"] for r in last_rows.values()])
    followed = load_followed_codes(d.conn, list(last_rows.values()))
    for r in last_rows.values():
        r["followed"] = (r["owner"], str(r["code"]).upper()) in followed
    items: List[Dict[str, Any]] = []
    for t in page:
        last = last_rows.get(t["last_id"])
        if last is None:
            continue
        own = t["owner"]
        root = root_rows.get((own, t["root"])) or {}
        f_code = str(last.get("folded_into") or "").upper()
        if f_code and (own, f_code) in root_rows:
            fr = root_rows[(own, f_code)]
            last["folded_title"] = _history_title(fr.get("subject"), fr.get("summary"))
        root_code = t["root"] if desk_d.CARD_CODE_RE.fullmatch(t["root"]) else str(last["code"]).upper()
        latest_title = _history_title(last.get("subject"), last.get("summary"))
        root_title = _history_title(root.get("subject"), root.get("summary")) if root else latest_title
        out = {
            "code": root_code,
            "root_code": root_code,
            "last_code": str(last["code"]).upper(),
            "owner": own,
            "kind": last.get("kind"),
            "root_kind": root.get("kind") or last.get("kind"),
            "status": last.get("status"),
            "subject": latest_title,
            "root_subject": root_title,
            "title": latest_title or root_title,
            "turns": int(t["turns"] or 1),
            "last_at": t["last_at"],
            "resolved_at": t["last_at"],
            "routine_id": last.get("routine_id"),
            "outcome": _drop_title_echo(history_outcome(last, acks.get(str(last["code"]).upper()), now_dt), latest_title),
        }
        # Acknowledgements can retitle the root. Keep the sender's words even when only a
        # descendant is in range, without exposing an open or held ancestor's body.
        if root.get("kind") == "dump" and root.get("status") in ("answered", "delivered"):
            summary = str(root.get("summary") or "")
            if root.get("context_ref"):
                summary = summary.partition("\n")[2]  # skip the generated Re: line
            out["root_note"] = _history_clean_text(strip_wire_prefix(summary.strip().split("\n", 1)[0]), limit=140)
        items.append(clean_routine_meta(out, out))
    return items, counts, more, False


def _sanitize_ack_entry(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    status = re.sub(r"[\r\n\t]+", " ", desk_d.CONTROL_CHAR_RE.sub("", str(raw.get("status") or ""))).strip()
    status = re.sub(r" {2,}", " ", status)[: desk_d.ACK_MAX_STATUS_CHARS].strip()
    if not status or desk_d.LOCAL_PATH_RE.search(status) or desk_d.credential_like_with_urls(status):
        return None
    at_val = str(raw.get("at") or "").strip()
    if at_val and not desk_d.ALERT_ISO_RE.fullmatch(at_val):
        at_val = ""
    sender_val = str(raw.get("sender") or "").strip().lower()
    if sender_val and not desk_d.ALERT_ROLE_RE.fullmatch(sender_val):
        sender_val = ""
    out: Dict[str, Any] = {"status": status, "at": at_val or None, "sender": sender_val or None}
    if isinstance(raw.get("done"), bool):
        out["done"] = raw["done"]
    # `steer done <CODE> --proof`: the evidence the agent closed with, read back with the check it was written
    # with: web routes stay, and a legacy row naming a path or secret is dropped.
    proof, cap = " ".join(desk_d.CONTROL_CHAR_RE.sub(" ", str(raw.get("proof") or "")).split()), desk_d.ACK_MAX_PROOF_CHARS
    if proof and not desk_d.has_filesystem_path(proof) and not desk_d.credential_like_with_urls(proof):
        out["proof"] = proof if len(proof) <= cap else proof[: cap - 1].rstrip() + "…"
    until = raw.get("until")
    if isinstance(until, str) and desk_d.ALERT_ISO_RE.fullmatch(until):
        out["until"] = until  # `steer ack <CODE> "..." --until <time>`: a wait, due then
    return clean_turn_meta(raw, out)


def _parse_waiting_ack(raw_val: Any) -> Optional[Dict[str, Any]]:
    """Defensively parse and re-sanitize a waiting_ack:<CODE> meta JSON payload (preserving bounded history)."""
    if not isinstance(raw_val, str) or not raw_val.strip():
        return None
    try:
        parsed = json.loads(raw_val)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    top = _sanitize_ack_entry(parsed)
    if top is None:
        return None
    history: List[Dict[str, Any]] = []
    raw_hist = parsed.get("history")
    if isinstance(raw_hist, list):
        for entry in raw_hist[-10:]:
            clean = _sanitize_ack_entry(entry)
            if clean is not None:
                history.append(clean)
    if not history:
        history = [dict(top)]
    return {**top, "history": history}


def _parse_latest_notice(raw_val: Any) -> Optional[Dict[str, Any]]:
    """The newest notice an agent sent on an owed row, re-checked on read: a status that closed nothing."""
    try:
        raw = json.loads(str(raw_val)) if raw_val else None
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    code, at = str(raw.get("code") or "").upper(), str(raw.get("at") or "")
    subject = _history_clean_text(raw.get("subject"), limit=140)
    if not desk_d.CARD_CODE_RE.fullmatch(code) or not desk_d.ALERT_ISO_RE.fullmatch(at) or subject in ("", "[redacted]"):
        return None
    return {"code": code, "subject": subject, "at": at, "read": bool(raw.get("read"))}


def _parse_context_ref(raw_val: Any) -> Optional[Dict[str, str]]:
    """A stored dump context ref, re-validated on read; anything malformed reads as no ref."""
    if not raw_val:
        return None
    try:
        return desk_d.validate_context_ref(json.loads(str(raw_val)))
    except (TypeError, ValueError):
        return None


def load_item_waiting_ack(conn: Any, code: str) -> Optional[Dict[str, Any]]:
    """Load and defensively sanitize waiting_ack:<CODE> for /api/item/<code>. None when the code names two rows."""
    return load_waiting_acks(conn, [code]).get(str(code or "").strip().upper())


def load_item_parked_at(conn: Any, code: str) -> Optional[str]:
    """Return parked ISO timestamp if parked_action:<CODE> exists in meta, else None. A code that names more than
    one row is never parked here (shared_codes): the key cannot say which row was."""
    clean = str(code or "").strip().upper()
    if not clean or not desk_d.CARD_CODE_RE.fullmatch(clean) or shared_codes(conn, [clean]):
        return None
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (f"parked_action:{clean}",)).fetchone()
    if row is None or not row["value"]:
        return None
    return str(row["value"])


def _sanitize_live_label(raw_val: Any) -> Optional[str]:
    if not isinstance(raw_val, str):
        return None
    if any(not c.isprintable() for c in raw_val):
        return None
    clean = " ".join(raw_val.split()).strip()[:80].strip()
    if not clean or desk_d.LOCAL_PATH_RE.search(clean) or desk_d.credential_like_with_urls(clean):
        return None
    return clean


def working_provider(w: Dict[str, Any]) -> Optional[str]:
    """Attach the review target separately and return the acking agent's provider."""
    intent = w.pop("decision_intent", None)
    target = w.pop("target_provider", None)
    if intent in desk_d.REVIEW_INTENTS and target in desk_d.REVIEW_PROVIDERS:
        w["review_target"] = target
    ack = w.get("waiting_ack") or {}
    return ack.get("provider")


WAITING_UI_LIMIT = 50
OWED_MAX_ROWS = 300
OWED_LEGACY_WINDOW_HOURS = 6


def _age_seconds(iso: Any, now_dt: dt.datetime) -> Optional[int]:
    try:
        return max(0, int((now_dt - desk_d.parse_iso(str(iso))).total_seconds()))
    except (TypeError, ValueError):
        return None


def wait_state(until: Any, now_dt: dt.datetime) -> str:
    """"waiting" before an ack's --until time, "late" from it on, "" when the row has no due time."""
    try:
        return "waiting" if desk_d.parse_iso(str(until)) > now_dt else "late"
    except (TypeError, ValueError):
        return ""


def load_owed(conn: Any, *, now_dt: dt.datetime, owner: Optional[str] = None, max_rows: Optional[int] = None) -> Dict[str, Any]:
    """The owed list, read-only: what waits on the operator and what agents still owe him, with ages.

    ``on_operator``: open questions, approvals and actions (living Alerts excluded), oldest first.
    ``owed``: the Waiting rows of load_waiting_items (open dumps, answered decisions, steered cards), oldest
    first, each with its last agent update. ``closed_24h``: what an agent closed while it was owed (proof or a plain
    done), or a card closed, in the last day. ``unrouted``: operator messages still in needs_clarify.
    Each list holds at most ``max_rows`` (OWED_MAX_ROWS); a cap keeps the oldest open rows and is never silent: ``complete`` is
    False and ``truncated`` names the lists that were cut, so an audit knows to read one workspace at a time.
    Never writes, so `steer owed`, the business snapshot and the promise check all read one state."""
    now_str = desk_d.iso_utc(now_dt)
    cap = max(1, int(OWED_MAX_ROWS if max_rows is None else max_rows))
    truncated: List[str] = []

    def capped(name: str, rows: List[Any]) -> List[Any]:
        if len(rows) > cap and name not in truncated:
            truncated.append(name)
        return rows[:cap]

    open_rows = conn.execute(
        f"""
        SELECT code, kind, owner, target_agent, SUBSTR(subject, 1, 120) AS subject, created_at,
               (snoozed_until IS NOT NULL AND snoozed_until > ?) AS snoozed,
               EXISTS (SELECT 1 FROM meta m WHERE m.key = {desk_d.code_meta_key_sql('parked_action:')}) AS parked
        FROM items
        WHERE status = 'open' AND alert_key IS NULL AND kind IN ('question', 'approval', 'action')
          AND (? IS NULL OR owner = ?) AND NOT ({desk_d._DUE_EXPIRY_SQL})
        ORDER BY created_at ASC, id ASC LIMIT ?
        """,
        (now_str, owner, owner, now_str, now_str, cap + 1),
    ).fetchall()
    open_rows = capped("on_operator", open_rows)
    on_operator = [
        {"code": str(r["code"]), "owner": str(r["owner"]), "kind": str(r["kind"]), "subject": str(r["subject"] or ""),
         "since": r["created_at"], "age_seconds": _age_seconds(r["created_at"], now_dt),
         "state": "saved_for_later" if r["parked"] else ("snoozed" if r["snoozed"] else "open")}
        for r in open_rows
    ]
    cutoff = desk_d.iso_utc(now_dt - dt.timedelta(hours=OWED_LEGACY_WINDOW_HOURS))
    owed: List[Dict[str, Any]] = []
    # Oldest first in the statement, so a cap drops the newest rows: the oldest obligation is the one an audit is for.
    waiting = load_waiting_items(conn, cutoff=cutoff, working_starts_provider=None, owner=owner, limit=cap + 1, oldest_first=True)
    for w in capped("owed", waiting):
        ack = w.get("waiting_ack") or {}
        since = w.get("waiting_since") or w.get("resolved_at")
        is_dump = w.get("kind") == "dump"
        entry: Dict[str, Any] = {
            "code": str(w["code"]), "owner": str(w["owner"]), "kind": "dump" if is_dump else "decision",
            "subject": str(w.get("subject") or "")[:120], "target_agent": w.get("target_agent"),
            "since": since, "age_seconds": _age_seconds(since, now_dt),
            "operator_said": _history_clean_text(w.get("summary") if is_dump else w.get("reply_text")),
            "delivery": w.get("delivery_status"),
            "last_update": ack.get("status") or None, "last_update_at": ack.get("at") or None,
        }
        if w.get("waiting_until"):
            entry["until"] = w["waiting_until"]
            entry["state"] = wait_state(w["waiting_until"], now_dt)
        owed.append(entry)
    owed.sort(key=lambda e: str(e["since"] or ""))
    # How things left the list in the last day, so a nightly check verifies closes instead of re-deriving them.
    day_ago = desk_d.iso_utc(now_dt - dt.timedelta(hours=24))
    closed: List[Dict[str, Any]] = []
    # Both keys name a bare code, so they go through the shared-code rule: a code on two rows closes neither.
    # closed_at is written once, by the ack that closed a row while it was owed (desk_d.ack_item), and never
    # rewritten: a later status on the card cannot move or erase the close, and a done on a row nobody owed has none.
    # The two kinds of close are one list: each statement returns its newest cap + 1 (enough for the newest cap of
    # both together), then they are merged newest first with a fixed tie order and cut once. A card close is dated
    # by waiting_closed_at, the moment it was recorded (desk_d._stamp_closed_by_in_tx), never by the age of the
    # card that closed it: a day-old topic card refreshed with --closes closed its row now.
    # Both start from their meta keys (CROSS JOIN keeps that order): there are far fewer closes than cards.
    for r in conn.execute(
        f"""
        SELECT i.id, i.code, i.owner, i.kind, SUBSTR(i.subject, 1, 120) AS subject, m.value AS ack_json,
               json_extract(m.value, '$.closed_at') AS closed_at
        FROM meta m CROSS JOIN items i ON {desk_d.code_meta_first_sql('waiting_ack:', 'i.code', 'm')}
        WHERE (? IS NULL OR i.owner = ?) AND json_valid(m.value)
          AND COALESCE(json_extract(m.value, '$.done'), 0) = 1 AND json_extract(m.value, '$.closed_at') >= ?
        ORDER BY json_extract(m.value, '$.closed_at') DESC, i.id DESC LIMIT ?
        """,
        (owner, owner, day_ago, cap + 1),
    ).fetchall():
        ack = _parse_waiting_ack(r["ack_json"]) or {}
        closed.append({"code": str(r["code"]), "owner": str(r["owner"]), "kind": str(r["kind"]),
                       "subject": str(r["subject"] or ""), "closed_at": str(r["closed_at"]),
                       "how": "proof" if ack.get("proof") else "done", "proof": ack.get("proof"), "_id": int(r["id"])})
    for r in conn.execute(
        f"""
        SELECT i.id, i.code, i.owner, i.kind, SUBSTR(i.subject, 1, 120) AS subject, c.code AS by_code, t.value AS at
        FROM meta t CROSS JOIN items i ON {desk_d.code_meta_first_sql(desk_d.WAITING_CLOSED_AT_META_PREFIX, 'i.code', 't')}
        JOIN meta m ON m.key = {desk_d.code_meta_key_sql('waiting_closed_by:', 'i.code')}
        JOIN items c ON UPPER(c.code) = UPPER(m.value) AND c.owner = i.owner
        WHERE (? IS NULL OR i.owner = ?) AND t.value >= ?
        ORDER BY t.value DESC, i.id DESC LIMIT ?
        """,
        (owner, owner, day_ago, cap + 1),
    ).fetchall():
        closed.append({"code": str(r["code"]), "owner": str(r["owner"]), "kind": str(r["kind"]),
                       "subject": str(r["subject"] or ""), "closed_at": str(r["at"]), "how": "card", "by": str(r["by_code"]),
                       "_id": int(r["id"])})
    closed.sort(key=lambda c: (c["closed_at"], c["_id"], c["how"]), reverse=True)
    closed = capped("closed_24h", closed)
    for c in closed:
        del c["_id"]
    unrouted = int(conn.execute(
        "SELECT COUNT(*) FROM inbound WHERE status = 'needs_clarify' AND route_method = 'clarify'"
    ).fetchone()[0]) if owner in (None, desk_d.LOCAL_OWNER) else 0
    return {"as_of": now_str, "owner": owner, "on_operator": on_operator, "owed": owed,
            "closed_24h": closed, "unrouted": unrouted, "complete": not truncated, "truncated": truncated}


def load_waiting_items(
    conn: Any,
    *,
    cutoff: str,
    working_starts_provider: Any,
    owner: Optional[str] = None,
    limit: int = WAITING_UI_LIMIT,
    oldest_first: bool = False,
) -> List[Dict[str, Any]]:
    """Waiting-on-agents rows: the owed ledger. The membership rules are desk_d.WAITING_*_SQL, the same text an ack
    closes by; ``oldest_first`` is for an audit, where a cap must cut the newest rows and never the oldest.

    Dumps and answered decisions (option taps included) resolved since meta['owed_since'] stay until an agent
    closes them (`steer done --proof` / `steer ack --done`, a card with --closes) or a newer question,
    approval, action or follow-up dump in the thread or topic takes over. A notice never hides the row:
    it closes nothing, so the row stays owed and carries the newest one as ``latest_notice`` for its label.
    Rows resolved before the ledger started keep the caller's short ``cutoff`` window and clear on any
    follow-up, as they always did.

    Every meta key read here is keyed by a bare code (nudge_sent:, waiting_ack:, fix_resend:, dismissed_waiting:,
    waiting_closed_by:) and goes through desk_d.code_meta_key_sql: a code that names more than one row reads as no
    key at all, inside the statement, so membership, the nudge cooldown, the delivery status and the status line
    are settled by the shared-code rule before LIMIT picks the rows."""
    def key(prefix: str) -> str:
        return desk_d.code_meta_key_sql(prefix, "i.code")

    waiting_rows = conn.execute(
        f"""
        SELECT i.code, i.kind, i.owner, i.target_agent, i.subject,
               SUBSTR(i.body, 1, 140) AS summary, SUBSTR(i.reply_text, 1, 600) AS reply_text, i.resolved_at, i.context_ref AS context_ref_json,
               i.decision_intent, i.target_provider,
               (SELECT del.delivered_at FROM deliveries del WHERE del.item_id = i.id AND del.status = 'delivered' ORDER BY del.id ASC LIMIT 1) AS first_delivered_at,
               (SELECT m.value FROM meta m WHERE m.key = {key('nudge_sent:')}) AS last_nudged_at,
               (SELECT m.value FROM meta m WHERE m.key = {key('waiting_ack:')}) AS waiting_ack_json,
               (SELECT json_object('code', n.code, 'subject', SUBSTR(n.subject, 1, 200), 'at', n.created_at,
                                   'read', n.status != 'open')
                FROM items n
                WHERE n.kind = 'notice' AND n.owner = i.owner AND n.created_at >= i.resolved_at
                  AND (UPPER(n.parent_code) = UPPER(i.code)
                       OR (i.topic_key IS NOT NULL AND TRIM(i.topic_key) != '' AND n.topic_key = i.topic_key AND n.id > i.id))
                ORDER BY n.id DESC LIMIT 1) AS latest_notice_json,
               CASE
                   WHEN EXISTS (SELECT 1 FROM attachment_deliveries att WHERE att.item_id = i.id AND att.status = 'uncertain') THEN 'uncertain'
                   ELSE COALESCE(
                       CASE
                           -- An active decision (the item's own, or its Fix & resend flag) is judged
                           -- strictly by its own legs, worst first; an unbound nudge cannot mask them.
                           WHEN EXISTS (
                               SELECT 1 FROM deliveries bd
                               WHERE bd.item_id = i.id AND bd.decision_id IN (
                                   i.decision_id,
                                   (SELECT json_extract(fm.value, '$.decision_id') FROM meta fm
                                    WHERE fm.key = {key('fix_resend:')})
                               )
                           ) THEN (
                               SELECT del.status FROM deliveries del
                               WHERE del.item_id = i.id AND del.decision_id IN (
                                   i.decision_id,
                                   (SELECT json_extract(fm.value, '$.decision_id') FROM meta fm
                                    WHERE fm.key = {key('fix_resend:')})
                               )
                               ORDER BY CASE del.status
                                   WHEN 'uncertain' THEN 0 WHEN 'failed' THEN 1 WHEN 'held' THEN 2
                                   WHEN 'sending' THEN 3 WHEN 'queued' THEN 4 ELSE 5 END, del.id DESC
                               LIMIT 1
                           )
                           -- No bound legs: the newest row (dumps, nudges, legacy replies).
                           ELSE (SELECT del.status FROM deliveries del WHERE del.item_id = i.id ORDER BY del.id DESC LIMIT 1)
                       END,
                       'delivered'
                   )
               END AS delivery_status
        FROM {desk_d.WAITING_FROM_SQL}
        WHERE {desk_d.WAITING_OWED_SQL}
          AND i.resolved_at >= MIN(?, owed.since)
          AND (? IS NULL OR i.owner = ?)
          AND NOT EXISTS (
              SELECT 1 FROM items child
              WHERE {desk_d.WAITING_CHILD_SQL} AND (child.kind != 'notice' OR i.resolved_at < owed.since)
          )
          AND NOT EXISTS (
              SELECT 1 FROM items child
              WHERE {desk_d.WAITING_TOPIC_SQL} AND (child.kind != 'notice' OR i.resolved_at < owed.since)
          )
          AND NOT {desk_d.WAITING_CLOSED_SQL}
        ORDER BY i.resolved_at {'ASC' if oldest_first else 'DESC'}
        LIMIT ?
        """,
        (cutoff, owner, owner, max(1, int(limit))),
    ).fetchall()

    targets = [(str(r["owner"]), str(r["target_agent"])) for r in waiting_rows]
    verified_working = working_starts_provider(targets) if (targets and working_starts_provider) else {}
    waiting_out: List[Dict[str, Any]] = []
    for r in waiting_rows:
        w = dict(r)
        first_delivered_at = w.pop("first_delivered_at", None)
        w["waiting_since"] = first_delivered_at or w.get("resolved_at")
        # The same rule as History and Detail, applied in the statement: a shared code's ack arrives as NULL.
        w["waiting_ack"] = _parse_waiting_ack(w.pop("waiting_ack_json", None))
        # The latest ack's --until: before it the row is a wait (Working's Waiting group), after it the row is late.
        w["waiting_until"] = (w["waiting_ack"] or {}).get("until")
        w["latest_notice"] = _parse_latest_notice(w.pop("latest_notice_json", None))
        w["context_ref"] = _parse_context_ref(w.pop("context_ref_json", None))
        w["provider"] = working_provider(w)
        if w["context_ref"] and w.get("kind") == "dump":
            # The stored body leads with the server's own "Re: ..." line; the preview shows the operator's words.
            w["summary"] = str(w.get("summary") or "").split("\n", 1)[-1]
        # Delivered with no agent update yet: the client shows a calm "No update yet · Nm" line once this is >= 2 minutes old.
        w["ack_pending_since"] = (
            first_delivered_at if (first_delivered_at and w["waiting_ack"] is None and w.get("delivery_status") == "delivered") else None
        )
        probe_val = verified_working.get((str(w["owner"]), str(w["target_agent"])))
        if isinstance(probe_val, dict):
            w["active_working_since"] = probe_val.get("working_since")
            st_val = str(probe_val.get("agent_state") or "").strip().lower()
            w["agent_state"] = st_val if st_val in ("working", "idle", "waiting", "done", "stopped") else None
            w["live_label"] = _sanitize_live_label(probe_val.get("live_label"))
            # What the agent on this request runs now, for the row to name before any update of its own does.
            w["agent_model"] = {k: probe_val[k] for k in ("model", "effort") if probe_val.get(k)} or None
        else:
            # Backward-compatible string ISO working_since provider
            w["active_working_since"] = probe_val
            w["agent_state"] = "working" if probe_val else None
            w["live_label"] = w["agent_model"] = None
        last_nudge = w.get("last_nudged_at")
        cooldown_until = None
        if last_nudge:
            try:
                nd = desk_d.parse_iso(str(last_nudge))
                cooldown_until = desk_d.iso_utc(nd + dt.timedelta(seconds=desk_d.NUDGE_COOLDOWN_SECONDS))
            except ValueError:
                cooldown_until = None
        w["nudge_cooldown_until"] = cooldown_until
        waiting_out.append(w)
    return waiting_out
