"""Fail-closed Current Focus reads and atomic writes for Live > Teams (focus.json)."""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import secrets
import stat
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

import boxes_state
from steer_validate import LOCAL_PATH_RE, credential_like, credential_like_with_urls
import steer_config

FOCUS_FILENAME = "focus.json"
FOCUS_MAX_BYTES = 256 * 1024
FOCUS_HEADLINE_MAX = 120
FOCUS_SUMMARY_MAX = 160
FOCUS_STALL_REASON_MAX = 100
FOCUS_TITLE_MAX = 80
FOCUS_ELAPSED_MAX = 20
FOCUS_MODEL_MAX = 24
FOCUS_AGE_MAX = 20
FOCUS_UPDATED_AT_MAX = 40
FOCUS_RUNNING_MAX = 10
FOCUS_QUEUED_MAX = 20
FOCUS_SHIPPED_MAX = 10
FOCUS_JOBS_CAP_MIN = 1
FOCUS_JOBS_CAP_MAX = 64

_OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")


def _clean_str(raw: Any, max_len: int) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = _CTRL_RE.sub(" ", raw).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if len(cleaned) > max_len:
        return cleaned[:max_len].rstrip()
    return cleaned


def _clean_int_range(raw: Any, lo: int, hi: int) -> Optional[int]:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    if lo <= raw <= hi:
        return raw
    return None


def _clean_running(raw: Any) -> List[Dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, str]] = []
    for item in raw:
        if len(out) >= FOCUS_RUNNING_MAX:
            break
        if not isinstance(item, dict):
            continue
        title = _clean_str(item.get("title"), FOCUS_TITLE_MAX)
        if not title:
            continue
        row: Dict[str, str] = {"title": title}
        elapsed = _clean_str(item.get("elapsed"), FOCUS_ELAPSED_MAX)
        if elapsed:
            row["elapsed"] = elapsed
        model = _clean_str(item.get("model"), FOCUS_MODEL_MAX)
        if model:
            row["model"] = model
        out.append(row)
    return out


def _clean_queued(raw: Any) -> List[Dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, str]] = []
    for item in raw:
        if len(out) >= FOCUS_QUEUED_MAX:
            break
        if not isinstance(item, dict):
            continue
        title = _clean_str(item.get("title"), FOCUS_TITLE_MAX)
        if not title:
            continue
        out.append({"title": title})
    return out


def _clean_shipped(raw: Any) -> List[Dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, str]] = []
    for item in raw:
        if len(out) >= FOCUS_SHIPPED_MAX:
            break
        if not isinstance(item, dict):
            continue
        title = _clean_str(item.get("title"), FOCUS_TITLE_MAX)
        if not title:
            continue
        row: Dict[str, str] = {"title": title}
        age = _clean_str(item.get("age"), FOCUS_AGE_MAX)
        if age:
            row["age"] = age
        out.append(row)
    return out


def parse_focus_entry(raw: Any) -> Optional[Dict[str, Any]]:
    """Validate and sanitize one workspace's focus entry; returns None if headline is missing."""
    if not isinstance(raw, dict):
        return None
    headline = _clean_str(raw.get("headline"), FOCUS_HEADLINE_MAX)
    if not headline:
        return None
    entry: Dict[str, Any] = {
        "headline": headline,
        "running": _clean_running(raw.get("running")),
        "queued": _clean_queued(raw.get("queued")),
        "shipped": _clean_shipped(raw.get("shipped")),
    }
    summary = _clean_str(raw.get("summary"), FOCUS_SUMMARY_MAX)
    if summary:
        entry["summary"] = summary
    stall_reason = _clean_str(raw.get("stall_reason"), FOCUS_STALL_REASON_MAX)
    if stall_reason:
        entry["stall_reason"] = stall_reason
    progress_pct = _clean_int_range(raw.get("progress_pct"), 0, 100)
    if progress_pct is not None:
        entry["progress_pct"] = progress_pct
    jobs_cap = _clean_int_range(raw.get("jobs_cap"), FOCUS_JOBS_CAP_MIN, FOCUS_JOBS_CAP_MAX)
    if jobs_cap is not None:
        entry["jobs_cap"] = jobs_cap
    updated_at = _clean_str(raw.get("updated_at"), FOCUS_UPDATED_AT_MAX)
    if updated_at:
        entry["updated_at"] = updated_at
    return entry


def parse_focus_payload(
    raw: Any,
    *,
    allowed_owners: Iterable[str],
) -> Dict[str, Dict[str, Any]]:
    """Validate a focus.json payload and keep only entries belonging to allowed_owners."""
    if not isinstance(raw, dict):
        return {}
    owners_raw = raw.get("owners")
    if not isinstance(owners_raw, dict):
        return {}
    allowed: Set[str] = {
        str(o or "").strip().lower()
        for o in allowed_owners
        if _OWNER_RE.fullmatch(str(o or "").strip().lower())
    }
    if not allowed:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for raw_owner, raw_entry in owners_raw.items():
        owner = str(raw_owner or "").strip().lower()
        if owner not in allowed:
            continue
        clean = parse_focus_entry(raw_entry)
        if clean is not None:
            out[owner] = clean
    return out


def configured_workspace_ids(cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    active = cfg if cfg is not None else steer_config.get_config()
    ids: List[str] = []
    for ws in active.get("workspaces") or []:
        wid = str((ws or {}).get("id") or "").strip().lower()
        if _OWNER_RE.fullmatch(wid) and wid not in ids:
            ids.append(wid)
    return ids


def load_focus_state(
    state_dir: Optional[Path],
    *,
    allowed_owners: Optional[Iterable[str]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Fail-closed read of <state_dir>/focus.json; returns {} on missing, symlink, bad mode, oversize, or malformed JSON."""
    if state_dir is None:
        return {}
    try:
        directory_fd = os.open(Path(state_dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            raw = _read_focus(directory_fd)
        finally:
            os.close(directory_fd)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return {}
    owners = allowed_owners if allowed_owners is not None else configured_workspace_ids(cfg)
    return parse_focus_payload(raw, allowed_owners=owners)


def _focus_text(raw: Any, limit: int) -> str:
    if not isinstance(raw, str) or len(raw) > limit:
        raise ValueError("invalid focus text length or type")
    clean = _clean_str(raw, limit)
    # credential_like is the same detector re-exported by desk_d; keep shared CLI imports stdlib-only.
    for text in (raw, clean):
        if credential_like(text) or credential_like_with_urls(text) or LOCAL_PATH_RE.search(text):
            raise ValueError("focus text contains credentials or local paths")
    try:
        clean.encode("utf-8")
    except UnicodeError:
        raise ValueError("invalid focus text encoding") from None
    return clean


def validate_focus_entry(raw: Any) -> Dict[str, Any]:
    """Strict write boundary; reject invalid fields before the tolerant display parser runs."""
    text_limits = {"headline": FOCUS_HEADLINE_MAX, "summary": FOCUS_SUMMARY_MAX,
                   "stall_reason": FOCUS_STALL_REASON_MAX, "updated_at": FOCUS_UPDATED_AT_MAX}
    lists = {"running": (FOCUS_RUNNING_MAX, {"title": FOCUS_TITLE_MAX, "elapsed": FOCUS_ELAPSED_MAX, "model": FOCUS_MODEL_MAX}),
             "queued": (FOCUS_QUEUED_MAX, {"title": FOCUS_TITLE_MAX}),
             "shipped": (FOCUS_SHIPPED_MAX, {"title": FOCUS_TITLE_MAX, "age": FOCUS_AGE_MAX})}
    if not isinstance(raw, dict) or raw.keys() - (text_limits.keys() | lists.keys() | {"jobs_cap", "progress_pct"}):
        raise ValueError("invalid focus fields")
    for key, limit in text_limits.items():
        if key in raw:
            _focus_text(raw[key], limit)
    for key, (limit, fields) in lists.items():
        if key not in raw:
            continue
        rows = raw[key]
        if not isinstance(rows, list) or len(rows) > limit:
            raise ValueError("invalid focus list")
        for row in rows:
            if not isinstance(row, dict) or row.keys() - fields.keys() or not row.get("title"):
                raise ValueError("invalid focus row")
            for field, value in row.items():
                if not _focus_text(value, fields[field]) and field == "title":
                    raise ValueError("empty focus title")
    for key, lo, hi in (("jobs_cap", 1, 64), ("progress_pct", 0, 100)):
        if key in raw and _clean_int_range(raw[key], lo, hi) is None:
            raise ValueError("invalid focus numeric field")
    entry = parse_focus_entry(raw)
    if entry is None:
        raise ValueError("focus headline is required")
    return entry


def _read_focus(directory_fd: int, filename: str = FOCUS_FILENAME) -> Dict[str, Any]:
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    except FileNotFoundError:
        return {"owners": {}}
    with os.fdopen(fd, "rb") as source:
        st = os.fstat(source.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
            raise ValueError("unsafe focus file")
        raw = source.read(FOCUS_MAX_BYTES + 1)
    if len(raw) > FOCUS_MAX_BYTES:
        raise ValueError("focus file too large")
    try:
        result = json.loads(raw, object_pairs_hook=boxes_state._strict_object, parse_constant=boxes_state._reject_constant)
    except RecursionError:
        raise ValueError("invalid focus file nesting") from None
    if not isinstance(result, dict) or not isinstance(result.get("owners"), dict):
        raise ValueError("invalid focus file")
    return result


def _update_focus(
    state_dir: Path, owner: str, entry: Optional[Dict[str, Any]], *, allowed_owners: Iterable[str],
    filename: str = FOCUS_FILENAME, validate: Any = None,
) -> Dict[str, Any]:
    validate = validate or validate_focus_entry
    allowed = set(allowed_owners)
    if not isinstance(owner, str) or not _OWNER_RE.fullmatch(owner) or owner not in allowed:
        raise ValueError("unknown focus owner")
    _focus_text(owner, 32)
    with contextlib.ExitStack() as stack:
        directory_fd = boxes_state.open_state_dir(state_dir)
        stack.callback(os.close, directory_fd)
        lock = os.open(".focus.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
        stack.callback(os.close, lock)
        st = os.fstat(lock)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("unsafe focus lock")
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = _read_focus(directory_fd, filename)
        owners = {}
        for peer, value in previous["owners"].items():
            if peer == owner or peer not in allowed or not _OWNER_RE.fullmatch(peer):
                continue
            try:
                _focus_text(peer, 32)
                owners[peer] = validate(value)
            except ValueError:
                continue
        if entry is not None:
            owners[owner] = entry
        result = {"owners": owners}
        raw = (json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        if len(raw) > FOCUS_MAX_BYTES:
            raise ValueError("focus file too large")
        tmp = ".focus-" + secrets.token_hex(8)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
        try:
            with os.fdopen(fd, "wb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, filename, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
            os.fsync(directory_fd)
        finally:
            try:
                os.unlink(tmp, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
        return result


def save_focus_entry(
    state_dir: Path, owner: str, entry: Dict[str, Any], *, allowed_owners: Iterable[str],
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    """Validate, stamp and atomically merge one owner's focus under exclusive custody."""
    clean = validate_focus_entry(entry)
    stamp = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if not isinstance(stamp, dt.datetime) or stamp.tzinfo is None:
        raise ValueError("focus timestamp must be timezone-aware")
    clean["updated_at"] = stamp.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    return _update_focus(state_dir, owner, clean, allowed_owners=allowed_owners)


def clear_focus_entry(
    state_dir: Path, owner: str, *, allowed_owners: Iterable[str],
) -> Dict[str, Any]:
    """Atomically remove one owner, preserving valid configured peers."""
    return _update_focus(state_dir, owner, None, allowed_owners=allowed_owners)


# ---- Project rows: a business's own collector publishes facts per project, beside (never inside) the headline ----

PROJECTS_FILENAME = "focus_projects.json"
PROJECTS_SCHEMA = "steer-focus-projects.v1"
PROJECTS_MAX = 12
PROJECT_ID_MAX = 40
PROJECT_NAME_MAX = 60
PROJECT_LINK_MAX = 300
PROJECT_SOURCE_MAX = 40
PROJECT_COUNT_MAX = 999
PROJECT_MILESTONE_MAX = 80
PROJECT_BLOCKERS_MAX = 20
PROJECT_BLOCKER_STATE_MAX = 24
PROJECT_BLOCKER_TITLE_MAX = 80
PROJECT_BLOCKER_OWNER_MAX = 40
PROJECT_TICKETS_MAX = 40
PROJECT_SECTIONS = ("today", "next", "blocked")
PROJECTS_FUTURE_SKEW_SECONDS = 300

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,39}$")
_TICKET_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,9}-[1-9][0-9]{0,5}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _feed_keys(raw: Any, required: Set[str], optional: Set[str], what: str) -> Dict[str, Any]:
    if not isinstance(raw, dict) or not required <= raw.keys() or raw.keys() - required - optional:
        raise ValueError(f"invalid {what} fields")
    return raw


def _feed_text(raw: Any, limit: int, what: str) -> str:
    clean = _focus_text(raw, limit)
    if not clean:
        raise ValueError(f"empty {what}")
    return clean


def _feed_id(raw: Any, pattern: "re.Pattern[str]", what: str) -> str:
    if not isinstance(raw, str) or not pattern.fullmatch(raw):
        raise ValueError(f"invalid {what}")
    return _feed_text(raw, PROJECT_ID_MAX, what)


def _feed_link(raw: Any) -> str:
    from urllib.parse import urlsplit

    if not isinstance(raw, str) or len(raw) > PROJECT_LINK_MAX or _CTRL_RE.search(raw) or re.search(r"\s", raw):
        raise ValueError("invalid project link")
    parts = urlsplit(raw)
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc:
        raise ValueError("project links must be https without credentials")
    if credential_like(raw) or credential_like_with_urls(raw) or LOCAL_PATH_RE.search(raw):
        raise ValueError("project link contains credentials or local paths")
    return raw


def _feed_count(raw: Any) -> int:
    value = _clean_int_range(raw, 0, PROJECT_COUNT_MAX)
    if value is None:
        raise ValueError("invalid project count")
    return value


def parse_feed_time(raw: Any) -> Optional[dt.datetime]:
    """An aware ISO-8601 instant, or None. A naive time has no meaning across hosts, so it is refused."""
    if not isinstance(raw, str) or len(raw) > FOCUS_UPDATED_AT_MAX:
        return None
    try:
        stamp = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None


def _feed_sections(raw: Any) -> List[str]:
    if not isinstance(raw, list) or any(s not in PROJECT_SECTIONS for s in raw):
        raise ValueError("unknown must list sections from: " + ", ".join(PROJECT_SECTIONS))
    return [s for s in PROJECT_SECTIONS if s in raw]


def _validate_project(raw: Any) -> Dict[str, Any]:
    row = _feed_keys(raw, {"id", "name"}, {"link", "as_of", "unknown", "today", "next", "blockers", "blockers_total", "tickets"}, "project")
    out: Dict[str, Any] = {"id": _feed_id(row["id"], _PROJECT_ID_RE, "project id"),
                           "name": _feed_text(row["name"], PROJECT_NAME_MAX, "project name")}
    if "as_of" in row:
        stamp = parse_feed_time(row["as_of"])
        if stamp is None:
            raise ValueError("project as_of must be an ISO-8601 time with a zone")
        out["as_of"] = stamp.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    if "unknown" in row:
        out["unknown"] = _feed_sections(row["unknown"])
    if "link" in row:
        out["link"] = _feed_link(row["link"])
    if "today" in row:
        # Merged and proven stay two numbers: a merge is not a verified outcome, and nothing here ever adds them.
        today = _feed_keys(row["today"], {"merged", "proven"}, set(), "project today")
        out["today"] = {"merged": _feed_count(today["merged"]), "proven": _feed_count(today["proven"])}
    if "next" in row:
        nxt = _feed_keys(row["next"], {"name"}, {"date", "percent"}, "project next")
        milestone: Dict[str, Any] = {"name": _feed_text(nxt["name"], PROJECT_MILESTONE_MAX, "milestone name")}
        if "date" in nxt:
            if not isinstance(nxt["date"], str) or not _DATE_RE.fullmatch(nxt["date"]):
                raise ValueError("milestone date must be YYYY-MM-DD")
            dt.date.fromisoformat(nxt["date"])
            milestone["date"] = nxt["date"]
        if "percent" in nxt:
            pct = nxt["percent"]
            if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 <= pct <= 100:
                raise ValueError("milestone percent must be 0..100")
            milestone["percent"] = int(pct)  # floor: 99.6 never reads as done
        out["next"] = milestone
    if "blockers" in row:
        if not isinstance(row["blockers"], list) or len(row["blockers"]) > PROJECT_BLOCKERS_MAX:
            raise ValueError("invalid project blockers")
        blockers = []
        for item in row["blockers"]:
            b = _feed_keys(item, {"id", "title"}, {"link", "owner", "state"}, "blocker")
            clean = {"id": _feed_id(b["id"], _PROJECT_ID_RE, "blocker id"),
                     "title": _feed_text(b["title"], PROJECT_BLOCKER_TITLE_MAX, "blocker title")}
            if "link" in b:
                clean["link"] = _feed_link(b["link"])
            if "owner" in b:
                clean["owner"] = _feed_text(b["owner"], PROJECT_BLOCKER_OWNER_MAX, "blocker owner")
            if "state" in b:
                clean["state"] = _feed_text(b["state"], PROJECT_BLOCKER_STATE_MAX, "blocker state")
            blockers.append(clean)
        out["blockers"] = blockers
    if "blockers_total" in row:
        # The true open count when the listed blockers were capped; never below what is listed.
        total = _feed_count(row["blockers_total"])
        if total < len(out.get("blockers", [])):
            raise ValueError("blockers_total is below the listed blockers")
        out["blockers_total"] = total
    if "tickets" in row:
        tickets = row["tickets"]
        if not isinstance(tickets, list) or len(tickets) > PROJECT_TICKETS_MAX:
            raise ValueError("invalid project tickets")
        out["tickets"] = list(dict.fromkeys(_feed_id(t, _TICKET_ID_RE, "ticket id").upper() for t in tickets))
    return out


def validate_projects_feed(raw: Any, *, now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """Strict write boundary for one owner's project rows (schema steer-focus-projects.v1).

    Sections the collector could not read are named in ``unknown`` so they render as unknown, never as zero."""
    feed = _feed_keys(raw, {"schema", "source", "as_of", "projects"}, {"unknown", "received_at"}, "projects feed")
    if feed["schema"] != PROJECTS_SCHEMA:
        raise ValueError(f"projects feed schema must be {PROJECTS_SCHEMA}")
    stamp = parse_feed_time(feed["as_of"])
    current = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if stamp is None:
        raise ValueError("projects feed as_of must be an ISO-8601 time with a zone")
    if (stamp - current).total_seconds() > PROJECTS_FUTURE_SKEW_SECONDS:
        raise ValueError("projects feed as_of is in the future")
    out: Dict[str, Any] = {"schema": PROJECTS_SCHEMA,
                           "source": _feed_text(feed["source"], PROJECT_SOURCE_MAX, "projects source"),
                           "as_of": stamp.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")}
    out["unknown"] = _feed_sections(feed.get("unknown", []))
    rows = feed["projects"]
    if not isinstance(rows, list) or len(rows) > PROJECTS_MAX:
        raise ValueError(f"projects must be a list of at most {PROJECTS_MAX}")
    out["projects"] = [_validate_project(row) for row in rows]
    if len({row["id"] for row in out["projects"]}) != len(out["projects"]):
        raise ValueError("duplicate project id")
    for row in out["projects"]:
        if "as_of" in row and (parse_feed_time(row["as_of"]) - current).total_seconds() > PROJECTS_FUTURE_SKEW_SECONDS:
            raise ValueError("project as_of is in the future")
    if "received_at" in feed:
        received = parse_feed_time(feed["received_at"])
        if received is None:
            raise ValueError("invalid projects received_at")
        out["received_at"] = feed["received_at"]
    return out


def load_projects_state(
    state_dir: Optional[Path], *, allowed_owners: Iterable[str],
) -> Optional[Dict[str, Dict[str, Any]]]:
    """Fail-closed read of focus_projects.json: {} when absent; None when the file exists but cannot be trusted.

    An owner whose stored feed no longer validates maps to {"unreadable": True}, so it reads stale, never zero."""
    if state_dir is None:
        return {}
    try:
        directory_fd = os.open(Path(state_dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            raw = _read_focus(directory_fd, PROJECTS_FILENAME)
        finally:
            os.close(directory_fd)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None
    allowed = {str(o) for o in allowed_owners if _OWNER_RE.fullmatch(str(o))}
    out: Dict[str, Dict[str, Any]] = {}
    for owner, feed in raw["owners"].items():
        if owner not in allowed:
            continue
        try:
            out[owner] = validate_projects_feed(feed, now=dt.datetime.max.replace(tzinfo=dt.timezone.utc))
        except (ValueError, TypeError):
            out[owner] = {"unreadable": True}
    return out


def save_projects_feed(
    state_dir: Path, owner: str, feed: Dict[str, Any], *, allowed_owners: Iterable[str],
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    """Validate and atomically replace one owner's project rows; the headline in focus.json is never read or written."""
    stamp = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if not isinstance(stamp, dt.datetime) or stamp.tzinfo is None:
        raise ValueError("projects timestamp must be timezone-aware")
    clean = validate_projects_feed({k: v for k, v in feed.items() if k != "received_at"} if isinstance(feed, dict) else feed,
                                   now=stamp)
    clean["received_at"] = stamp.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    lenient = lambda value: validate_projects_feed(value, now=dt.datetime.max.replace(tzinfo=dt.timezone.utc))
    return _update_focus(state_dir, owner, clean, allowed_owners=allowed_owners,
                         filename=PROJECTS_FILENAME, validate=lenient)


def clear_projects_feed(state_dir: Path, owner: str, *, allowed_owners: Iterable[str]) -> Dict[str, Any]:
    """Atomically remove one owner's project rows, preserving valid peers; the headline is untouched."""
    lenient = lambda value: validate_projects_feed(value, now=dt.datetime.max.replace(tzinfo=dt.timezone.utc))
    return _update_focus(state_dir, owner, None, allowed_owners=allowed_owners,
                         filename=PROJECTS_FILENAME, validate=lenient)
