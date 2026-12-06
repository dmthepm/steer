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
SQLITE_MAX_INT = (1 << 63) - 1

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


def serialize_item(it: Dict[str, Any], *, max_context_chars: int = MAX_API_CONTEXT_CHARS) -> Dict[str, Any]:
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
    it.pop("revisions_json", None)
    return it


def attach_thread(d: desk_d.DeskDaemon, item: Dict[str, Any]) -> Dict[str, Any]:
    item["thread"] = []
    owner = item.get("owner")
    if owner not in desk_d.OWNERS:
        return item
    rows = [item]
    seen = {item["id"]}
    for _ in range(12):
        up_code = rows[-1]["parent_code"] or rows[-1].get("folded_into")
        if not up_code:
            break
        parent = d.conn.execute(
            """SELECT id, code, parent_code, folded_into, subject, kind, status, decision_id, reply_text, created_at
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
            f"""SELECT id, code, parent_code, folded_into, subject, kind, status, decision_id, reply_text, created_at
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
        own = str(owner).strip().lower()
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
        else:
            raise ValueError(f"unknown kind filter: {kind!r}")
    where_sql = " AND ".join(where)
    total = int(
        d.conn.execute(f"SELECT COUNT(*) FROM items WHERE {where_sql}", params).fetchone()[0] or 0
    )
    rows = d.conn.execute(
        f"SELECT code, kind, owner, status, subject, SUBSTR(body, 1, 140) AS summary, reply_text, resolved_at "
        f"FROM items WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
        [*params, lim, off],
    ).fetchall()
    items = [dict(r) for r in rows]
    return {
        "items": items,
        "total": total,
        "offset": off,
        "limit": lim,
        "has_more": (off + len(items)) < total,
        "stats": recent_stats(d, tz_name=tz_name),
    }
