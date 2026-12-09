"""Item serialization, thread timeline assembly, and recent-activity queries for Steer."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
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

# Thread timeline subjects hide real filesystem locations only (D72): absolute paths with two or more
# segments, home-relative (~/, ~user/) and dot-relative (./, ../) paths, file: URLs, Windows drive and UNC
# paths. Ordinary slash phrases such as "A/B/C", "Yes/No", "10/10" or "Workers/DO" stay readable.
THREAD_PATH_RE = re.compile(
    r"(?<![\w/~.:-])/[\w.@+-]+/"
    r"|(?<![\w/~.:-])/(?:home|Users|root|etc|var|tmp|scratch|opt|srv|mnt|run|usr|private|proc|dev|sys|"
    r"Volumes|media|bin|sbin|lib|boot|nix)\b"
    r"|(?<![\w/~])~[\w.-]*/"
    r"|(?<![\w/.])\.{1,2}/"
    r"|\bfile:/"
    r"|\b[A-Za-z]:[\\/]"
    r"|\\\\[\w.$-]+"
    r"|(?<![\w\\])[\w.-]+\\[\w.-]"
)


def item_media_list(item: Dict[str, Any]) -> list[Path]:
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
    valid: list[Path] = []
    for raw in paths:
        try:
            p = Path(raw).resolve(strict=True)
            if p.is_file() and p.suffix.lower() in ALLOWED_MEDIA_EXTS:
                valid.append(p)
        except OSError:
            continue
    return valid


CATCHUP_ROLLUP_KINDS = frozenset({"notice", "question", "fyi"})
_SKILL_REF_OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SKILL_REF_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def parse_item_skill_ref(raw_val: Any, *, expected_owner: str) -> Optional[Dict[str, str]]:
    """Defensively validate a persisted execution-bound ``item_skill_ref:<item_id>`` record."""
    own = str(expected_owner or "").strip().lower()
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
    ref_owner = str(parsed.get("owner") or "").strip().lower()
    ref_id = str(parsed.get("id") or "").strip().lower()
    ref_label = str(parsed.get("label") or "").strip().lower()
    if ref_owner != own or ref_id != "catch-up" or not _SKILL_REF_SLUG_RE.fullmatch(ref_label):
        return None
    return {"owner": ref_owner, "id": ref_id, "label": ref_label}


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
            by_id[iid] = str(it.get("owner") or "").strip().lower()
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
    it.pop("topic_key", None)
    raw_ctx = str(it.get("context") or "")
    if len(raw_ctx) > max_context_chars:
        it["context_total_chars"] = len(raw_ctx)
        it["context_truncated"] = True
        it["context"] = raw_ctx[:max_context_chars]
    valid_media = item_media_list(it)
    it["media_count"] = len(valid_media)
    it["has_media"] = len(valid_media) > 0
    it["media_items"] = [
        {
            "url": f"/media/{it['id']}/{idx}",
            "type": (
                "video" if p.suffix.lower() in ALLOWED_VIDEO_EXTS
                else ("diagram" if p.suffix.lower() in ALLOWED_DIAGRAM_EXTS else "image")
            ),
            # The client converts SVG to PNG for Copy, Share and long-press (D82).
            **({"svg": True} if p.suffix.lower() == ".svg" else {}),
        }
        for idx, p in enumerate(valid_media)
    ]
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
    """Copy only allowlisted provider / decision_intent / target_provider from ``row`` onto ``out``.

    Unknown or empty values are dropped rather than passed through, so a client can trust what it gets.
    """
    prov = desk_d.normalize_provider(row.get("provider"))
    intent = row.get("decision_intent")
    target = row.get("target_provider")
    for key in ("provider", "decision_intent", "target_provider"):
        out.pop(key, None)
    if prov:
        out["provider"] = prov
    if isinstance(intent, str) and intent in desk_d.DECISION_INTENTS:
        out["decision_intent"] = intent
        if intent in desk_d.REVIEW_INTENTS and isinstance(target, str) and target in desk_d.TARGET_PROVIDERS:
            out["target_provider"] = target
    return out


def clean_routine_meta(row: Dict[str, Any], out: Dict[str, Any]) -> Dict[str, Any]:
    """Attach validated same-owner ``routine_id`` and ``routine_ref`` when present; fail closed otherwise."""
    rid = desk_d.normalize_routine_id(row.get("routine_id"))
    owner = str(row.get("owner") or "").strip().lower()
    out.pop("routine_id", None)
    out.pop("routine_ref", None)
    if rid and _SKILL_REF_OWNER_RE.fullmatch(owner):
        out["routine_id"] = rid
        out["routine_ref"] = {"owner": owner, "id": rid}
    return out


_THREAD_COLS = (
    "id, code, parent_code, folded_into, subject, kind, status, decision_id, reply_text, created_at, resolved_at, "
    "provider, decision_intent, target_provider, (options_json IS NOT NULL AND options_json NOT IN ('', '[]')) AS has_options"
)


def attach_thread(d: desk_d.DeskDaemon, item: Dict[str, Any]) -> Dict[str, Any]:
    item["thread"] = []
    owner = item.get("owner")
    if owner not in desk_d.OWNERS:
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
    # Each indexed lookup reads at most the remaining budget and skips previously visited rows.
    for node in rows:
        remaining = 25 - len(rows)
        if remaining == 0:
            break
        visited_params = ", ".join("?" for _ in seen)
        children = d.conn.execute(
            f"""SELECT {_THREAD_COLS}
                FROM items
                WHERE owner = ?
                  AND (UPPER(parent_code) = UPPER(?) OR UPPER(folded_into) = UPPER(?))
                  AND id NOT IN ({visited_params})
                ORDER BY created_at DESC, id DESC LIMIT ?""",
            (owner, node["code"], node["code"], *seen, remaining),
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
                    entry["reply"] = raw_reply[:80]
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
    today_iso = local_today_start_iso(d.now_fn(), tz_name=tz_name)
    row = d.conn.execute(
        """
        SELECT
            COUNT(*) AS total_recent,
            SUM(CASE WHEN COALESCE(resolved_at, created_at) >= ? THEN 1 ELSE 0 END) AS cleared_today,
            SUM(CASE WHEN COALESCE(resolved_at, created_at) >= ? AND kind != 'dump' THEN 1 ELSE 0 END) AS decisions_today,
            SUM(CASE WHEN COALESCE(resolved_at, created_at) >= ? AND kind = 'dump' THEN 1 ELSE 0 END) AS dumps_today
        FROM items
        WHERE status != 'open'
        """,
        (today_iso, today_iso, today_iso),
    ).fetchone()
    return {
        "total_recent": int((row["total_recent"] if row else 0) or 0),
        "cleared_today": int((row["cleared_today"] if row else 0) or 0),
        "decisions_today": int((row["decisions_today"] if row else 0) or 0),
        "dumps_today": int((row["dumps_today"] if row else 0) or 0),
    }


def query_recent_activity(
    d: desk_d.DeskDaemon,
    *,
    offset: int = 0,
    limit: int = 25,
    owner: Optional[str] = None,
    kind: Optional[str] = None,
    tz_name: str = LOCAL_TZ_NAME,
) -> Dict[str, Any]:
    """Return paginated truncated recent-activity summaries plus daily cleared counts."""
    raw_off = int(offset)
    if raw_off < 0 or raw_off > SQLITE_MAX_INT:
        raise ValueError("offset out of range")
    off = raw_off
    raw_lim = int(limit)
    if raw_lim < 1 or raw_lim > SQLITE_MAX_INT:
        raise ValueError("limit out of range")
    lim = min(50, raw_lim)
    where = ["status != 'open'"]
    params: List[Any] = []
    if owner:
        raw_own = str(owner).strip().lower()
        own = raw_own if raw_own in desk_d.OWNERS else desk_d.PREFIX_TO_OWNER.get(raw_own, "")
        if own not in desk_d.OWNERS:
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
    where_sql = " AND ".join(where)
    total = int(
        d.conn.execute(f"SELECT COUNT(*) FROM items WHERE {where_sql}", params).fetchone()[0] or 0
    )
    rows = d.conn.execute(
        f"SELECT code, kind, owner, status, subject, SUBSTR(body, 1, 140) AS summary, reply_text, resolved_at, routine_id "
        f"FROM items WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
        [*params, lim, off],
    ).fetchall()
    items = [clean_routine_meta(r_dict, r_dict) for r_dict in (dict(r) for r in rows)]
    return {
        "items": items,
        "total": total,
        "offset": off,
        "limit": lim,
        "has_more": (off + len(items)) < total,
        "stats": recent_stats(d, tz_name=tz_name),
    }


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
    return {"status": status, "at": at_val or None, "sender": sender_val or None}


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
    out = {
        "status": top["status"],
        "at": top["at"],
        "sender": top["sender"],
        "history": history,
    }
    prov = desk_d.normalize_provider(parsed.get("provider"))
    if prov:
        out["provider"] = prov
    return out


def _parse_context_ref(raw_val: Any) -> Optional[Dict[str, str]]:
    """A stored dump context ref, re-validated on read; anything malformed reads as no ref."""
    if not raw_val:
        return None
    try:
        return desk_d.validate_context_ref(json.loads(str(raw_val)))
    except (TypeError, ValueError):
        return None


def load_item_waiting_ack(conn: Any, code: str) -> Optional[Dict[str, Any]]:
    """Load and defensively sanitize waiting_ack:<CODE> for /api/item/<code>."""
    clean = str(code or "").strip().upper()
    if not clean or not desk_d.CARD_CODE_RE.fullmatch(clean):
        return None
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (f"waiting_ack:{clean}",)).fetchone()
    return _parse_waiting_ack(row["value"] if row is not None else None)


def load_item_parked_at(conn: Any, code: str) -> Optional[str]:
    """Return parked ISO timestamp if parked_action:<CODE> exists in meta, else None."""
    clean = str(code or "").strip().upper()
    if not clean or not desk_d.CARD_CODE_RE.fullmatch(clean):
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
    """Who is doing the work on a Working row: the acking agent's family, else a review's concrete target,
    else the family that wrote the card. Pops the raw columns; returns an allowlisted key or None."""
    card_prov = desk_d.normalize_provider(w.pop("card_provider", None))
    intent = w.pop("decision_intent", None)
    target = desk_d.normalize_provider(w.pop("target_provider", None))
    ack = w.get("waiting_ack") if isinstance(w.get("waiting_ack"), dict) else {}
    review_target = target if intent in desk_d.REVIEW_INTENTS else ""
    return desk_d.normalize_provider(ack.get("provider")) or review_target or card_prov or None


def load_waiting_items(
    conn: Any,
    *,
    cutoff: str,
    working_starts_provider: Any,
) -> List[Dict[str, Any]]:
    """Query Waiting-on-agents rows with auto-clear on parent_code, closes/fold, and matching topic_key."""
    waiting_rows = conn.execute(
        """
        SELECT i.code, i.kind, i.owner, i.target_agent, i.subject,
               SUBSTR(i.body, 1, 140) AS summary, i.reply_text, i.resolved_at, i.context_ref AS context_ref_json,
               i.provider AS card_provider, i.decision_intent, i.target_provider,
               (SELECT del.delivered_at FROM deliveries del WHERE del.item_id = i.id AND del.status = 'delivered' ORDER BY del.id ASC LIMIT 1) AS first_delivered_at,
               (SELECT m.value FROM meta m WHERE m.key = ('nudge_sent:' || UPPER(i.code))) AS last_nudged_at,
               (SELECT m.value FROM meta m WHERE m.key = ('waiting_ack:' || UPPER(i.code))) AS waiting_ack_json,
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
                                    WHERE fm.key = ('fix_resend:' || UPPER(i.code)))
                               )
                           ) THEN (
                               SELECT del.status FROM deliveries del
                               WHERE del.item_id = i.id AND del.decision_id IN (
                                   i.decision_id,
                                   (SELECT json_extract(fm.value, '$.decision_id') FROM meta fm
                                    WHERE fm.key = ('fix_resend:' || UPPER(i.code)))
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
        FROM items i
        WHERE i.status IN ('answered', 'delivered')
          AND i.folded_into IS NULL
          AND i.resolved_at >= ?
          AND (
              i.kind = 'dump'
              OR LOWER(COALESCE(i.reply_text, '')) LIKE 'steer:%'
              OR EXISTS (
                  SELECT 1 FROM meta m
                  WHERE m.key = ('waiting_ack:' || UPPER(i.code))
                    AND json_valid(m.value)
                    AND COALESCE(json_extract(m.value, '$.done'), 0) = 0
              )
              OR EXISTS (SELECT 1 FROM meta m WHERE m.key = ('fix_resend:' || UPPER(i.code)))
              OR EXISTS (SELECT 1 FROM deliveries del WHERE del.item_id = i.id AND del.status IN ('queued', 'sending', 'uncertain'))
              OR EXISTS (SELECT 1 FROM attachment_deliveries att WHERE att.item_id = i.id AND att.status IN ('queued', 'sending', 'uncertain'))
          )
          AND NOT EXISTS (
              SELECT 1 FROM items child
              WHERE UPPER(child.parent_code) = UPPER(i.code)
                AND child.owner = i.owner
          )
          AND NOT EXISTS (
              SELECT 1 FROM items child
              WHERE i.topic_key IS NOT NULL
                AND TRIM(i.topic_key) != ''
                AND child.owner = i.owner
                AND child.topic_key = i.topic_key
                AND child.id > i.id
                AND child.created_at >= i.resolved_at
          )
          AND NOT EXISTS (
              SELECT 1 FROM meta m WHERE m.key IN (
                  'dismissed_waiting:' || UPPER(i.code),
                  'waiting_closed_by:' || UPPER(i.code)
              )
          )
        ORDER BY i.resolved_at DESC
        LIMIT 12
        """,
        (cutoff,),
    ).fetchall()

    targets = [(str(r["owner"]), str(r["target_agent"])) for r in waiting_rows]
    verified_working = working_starts_provider(targets) if (targets and working_starts_provider) else {}
    waiting_out: List[Dict[str, Any]] = []
    for r in waiting_rows:
        w = dict(r)
        first_delivered_at = w.pop("first_delivered_at", None)
        w["waiting_since"] = first_delivered_at or w.get("resolved_at")
        w["waiting_ack"] = _parse_waiting_ack(w.pop("waiting_ack_json", None))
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
        else:
            # Backward-compatible string ISO working_since provider
            w["active_working_since"] = probe_val
            w["agent_state"] = "working" if probe_val else None
            w["live_label"] = None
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
