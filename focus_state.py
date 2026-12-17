"""Fail-closed Current Focus reads and atomic writes for Live > Teams (focus.json)."""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import secrets
import sqlite3
import stat
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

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


def _read_focus(directory_fd: int) -> Dict[str, Any]:
    try:
        fd = os.open(FOCUS_FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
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
) -> Dict[str, Any]:
    allowed = set(allowed_owners)
    if not isinstance(owner, str) or not _OWNER_RE.fullmatch(owner) or owner not in allowed:
        raise ValueError("unknown focus owner")
    _focus_text(owner, 32)
    with contextlib.ExitStack() as stack:
        directory_fd = boxes_state.open_state_dir(state_dir)
        stack.callback(os.close, directory_fd)
        # On macOS, concurrent openat(O_CREAT) can return ENOENT on first use.
        # Create exclusively so other writers can open the winner's persistent lock.
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            lock = os.open(".focus.lock", flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory_fd)
        except FileExistsError:
            lock = os.open(".focus.lock", flags, dir_fd=directory_fd)
        stack.callback(os.close, lock)
        st = os.fstat(lock)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("unsafe focus lock")
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = _read_focus(directory_fd)
        owners = {}
        for peer, value in previous["owners"].items():
            if peer == owner or peer not in allowed or not _OWNER_RE.fullmatch(peer):
                continue
            try:
                _focus_text(peer, 32)
                owners[peer] = validate_focus_entry(value)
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
            os.replace(tmp, FOCUS_FILENAME, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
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


# ---- Team priority: the operator's one optional line per team ----
# Written only by the operator's own HTTP API (desk_d.set_team_priority) into the desk's meta table. No agent,
# CLI verb or scheduled prompt writes it, and it never touches the focus entry above.

TEAM_PRIORITY_MAX = 80
TEAM_PRIORITY_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def validate_team_priority(raw: Any) -> str:
    """One line of at most TEAM_PRIORITY_MAX characters, or "" to clear. Line breaks, credentials and local
    paths are refused rather than cleaned, so what is saved is what was typed."""
    if not isinstance(raw, str) or len(raw) > TEAM_PRIORITY_MAX * 4 or "\n" in raw or "\r" in raw:
        raise ValueError("priority must be one line of text")
    clean = _clean_str(raw, TEAM_PRIORITY_MAX * 4)
    if len(clean) > TEAM_PRIORITY_MAX:
        raise ValueError(f"priority is at most {TEAM_PRIORITY_MAX} characters")
    return _focus_text(clean, TEAM_PRIORITY_MAX) if clean else ""


def priority_record(record: Any) -> Optional[Dict[str, str]]:
    """Keep only the one-line text and server stamp from a stored or published priority."""
    if not isinstance(record, dict):
        return None
    try:
        text = validate_team_priority(record.get("text"))
    except ValueError:
        return None
    if not text:
        return None
    stamp = record.get("set_at")
    return {"text": text, "set_at": stamp if isinstance(stamp, str) and TEAM_PRIORITY_STAMP_RE.fullmatch(stamp) else ""}


def parse_team_priorities(raw: Any) -> Dict[str, Dict[str, str]]:
    """Tolerant read of the stored map: {owner: {"text", "set_at"}}; anything malformed is dropped."""
    out: Dict[str, Dict[str, str]] = {}
    for owner, record in (raw.items() if isinstance(raw, dict) else []):
        if not isinstance(owner, str) or not _OWNER_RE.fullmatch(owner):
            continue
        if clean := priority_record(record):
            out[owner] = clean
    return out


def read_priorities(conn: sqlite3.Connection) -> Dict[str, Dict[str, str]]:
    """Read in the caller's transaction. Let SQLite errors reach the writer to prevent a blind overwrite."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'team_priorities'").fetchone()
    try:
        return parse_team_priorities(json.loads(row[0]) if row else None)
    except (ValueError, TypeError, RecursionError):
        return {}


def priority_suffix(record: Optional[Dict[str, str]]) -> str:
    return f"\nCurrent team priority: {record['text']}" if record else ""


# ---- Freshness: a 0-token check that each workspace's Current Focus was set recently ----

FOCUS_STALE_HOURS = 24.0


def stale_focus_owners(
    focus_path: Path,
    *,
    max_age_hours: float = FOCUS_STALE_HOURS,
    owners: Optional[Sequence[str]] = None,
    now: Optional[dt.datetime] = None,
) -> List[Dict[str, Any]]:
    """Owners whose focus `updated_at` is missing, unparseable or older than max_age_hours, oldest first, as
    {"owner", "updated_at", "age_hours", "stale_days"} (age and days are None when there is no usable time).
    Read-only, through the fail-closed reader. `focus_path` is the state directory or its focus.json. Named
    owners are each checked, so one with no entry at all is stale; otherwise every owner with an entry is."""
    path = Path(focus_path)
    directory = path.parent if path.name == FOCUS_FILENAME else path
    named = None if owners is None else sorted({str(o or "").strip().lower() for o in owners} - {""})
    entries = load_focus_state(directory, allowed_owners=named) if named is not None else load_focus_state(directory)
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    limit = max(0.0, float(max_age_hours))
    stale: List[Dict[str, Any]] = []
    for owner in (named if named is not None else sorted(entries)):
        if not _OWNER_RE.fullmatch(owner):
            continue
        raw = (entries.get(owner) or {}).get("updated_at")
        stamp = parse_feed_time(raw)
        if stamp is None:
            stale.append({"owner": owner, "updated_at": raw or None, "age_hours": None, "stale_days": None})
            continue
        age = max(0.0, (now - stamp).total_seconds() / 3600)
        if age > limit:
            stale.append({"owner": owner, "updated_at": raw, "age_hours": round(age, 1), "stale_days": int(age // 24)})
    return sorted(stale, key=lambda row: (row["age_hours"] is not None, -(row["age_hours"] or 0), row["owner"]))


# ---- Project rows: a business's own collector publishes facts per project, beside (never inside) the headline ----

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


PROJECTS_YEAR_MIN, PROJECTS_YEAR_MAX = 2000, 2200


def parse_feed_time(raw: Any) -> Optional[dt.datetime]:
    """An aware ISO-8601 instant in UTC, or None. A naive time has no meaning across hosts, and an instant
    outside 2000..2200 (or one whose offset cannot be represented in UTC) is refused here, never later."""
    if not isinstance(raw, str) or len(raw) > FOCUS_UPDATED_AT_MAX:
        return None
    try:
        stamp = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        stamp = stamp.astimezone(dt.timezone.utc)
        stamp.timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return stamp if PROJECTS_YEAR_MIN <= stamp.year <= PROJECTS_YEAR_MAX else None


def _utc_text(stamp: dt.datetime) -> str:
    return stamp.isoformat().replace("+00:00", "Z")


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
        out["as_of"] = _utc_text(stamp)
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
            if not PROJECTS_YEAR_MIN <= dt.date.fromisoformat(nxt["date"]).year <= PROJECTS_YEAR_MAX:
                raise ValueError("milestone date out of range")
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

    Sections the collector could not read are named in ``unknown`` so they render as unknown, never as zero.
    Every failure is a ValueError: no input value can raise anything else out of here."""
    try:
        return _validate_projects_feed(raw, now=now)
    except (TypeError, OverflowError, OSError, RecursionError, UnicodeError) as exc:
        raise ValueError("invalid projects feed") from exc


def _validate_projects_feed(raw: Any, *, now: Optional[dt.datetime]) -> Dict[str, Any]:
    feed = _feed_keys(raw, {"schema", "source", "as_of", "projects"}, {"unknown", "received_at"}, "projects feed")
    if feed["schema"] != PROJECTS_SCHEMA:
        raise ValueError(f"projects feed schema must be {PROJECTS_SCHEMA}")
    stamp = parse_feed_time(feed["as_of"])
    current = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if stamp is None:
        raise ValueError("projects feed as_of must be an ISO-8601 time with a zone, years 2000..2200")
    if (stamp - current).total_seconds() > PROJECTS_FUTURE_SKEW_SECONDS:
        raise ValueError("projects feed as_of is in the future")
    out: Dict[str, Any] = {"schema": PROJECTS_SCHEMA,
                           "source": _feed_text(feed["source"], PROJECT_SOURCE_MAX, "projects source"),
                           "as_of": _utc_text(stamp)}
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
        out["received_at"] = _utc_text(received)
    return out


UNREADABLE: Dict[str, Any] = {"unreadable": True}


def _stored_feed(raw: bytes, now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """A stored feed's bytes as a clean feed, or UNREADABLE (it reads stale, never zero and never absent).

    Read back against the real clock: a feed or row stamped beyond the five-minute allowance is refused,
    whoever wrote the file, so a far-future as_of can never read as fresh."""
    try:
        doc = json.loads(raw, object_pairs_hook=boxes_state._strict_object, parse_constant=boxes_state._reject_constant)
        return validate_projects_feed(doc, now=now)
    except (ValueError, UnicodeError, RecursionError):
        return dict(UNREADABLE)


# ---- Local store: one file per owner (<state>/focus-projects/<owner>.json), so a corrupt file costs only its
# own owner, who stays visible as unreadable; a missing file is "no feed". The operator writes it directly.

PROJECTS_DIRNAME = "focus-projects"


def _projects_dir(state_dir: Path, *, create: bool, strict: bool = True) -> int:
    # Writes pin a fully checked state directory; reads open it as load_focus_state does, so only a
    # focus-projects directory that exists and fails its own checks can turn owners unreadable.
    parent = boxes_state.open_state_dir(state_dir) if strict else \
        os.open(Path(state_dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if create:
            try:
                os.mkdir(PROJECTS_DIRNAME, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
        fd = os.open(PROJECTS_DIRNAME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    finally:
        os.close(parent)
    st = os.fstat(fd)
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        os.close(fd)
        raise ValueError("unsafe focus projects directory")
    return fd


def _read_owned(directory_fd: int, name: str, expected_uid: int) -> bytes:
    """A regular, single-link file owned by expected_uid and writable by no one else; FileNotFoundError if absent."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0), dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as source:
        st = os.fstat(source.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != expected_uid or st.st_mode & 0o022:
            raise ValueError("unsafe focus projects file")
        raw = source.read(FOCUS_MAX_BYTES + 1)
    if len(raw) > FOCUS_MAX_BYTES:
        raise ValueError("focus projects file too large")
    return raw


def load_projects_state(state_dir: Optional[Path], *, allowed_owners: Iterable[str],
                        now: Optional[dt.datetime] = None) -> Dict[str, Dict[str, Any]]:
    """{owner: feed} for owners with a local file; an owner whose file cannot be trusted maps to UNREADABLE.

    If the store directory itself exists but cannot be trusted, every allowed owner reads unreadable: an
    absent feed can no longer be told apart from a hidden one."""
    owners = [str(o) for o in allowed_owners if _OWNER_RE.fullmatch(str(o))]
    if state_dir is None:
        return {}
    try:
        state_fd = os.open(Path(state_dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {}  # no state directory at all: no local feeds
    except OSError:
        # A symlinked, inaccessible or non-directory root cannot be inspected: hide nothing.
        return {owner: dict(UNREADABLE) for owner in owners}
    os.close(state_fd)
    try:
        directory_fd = _projects_dir(Path(state_dir), create=False, strict=False)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {owner: dict(UNREADABLE) for owner in owners}
    out: Dict[str, Dict[str, Any]] = {}
    try:
        for owner in owners:
            try:
                out[owner] = _stored_feed(_read_owned(directory_fd, owner + ".json", os.getuid()), now)
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                out[owner] = dict(UNREADABLE)
    finally:
        os.close(directory_fd)
    return out


def _write_atomic(directory_fd: int, name: str, raw: bytes, mode: int) -> None:
    tmp = ".focus-projects-" + secrets.token_hex(8)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=directory_fd)
    try:
        with os.fdopen(fd, "wb") as out:
            os.fchmod(out.fileno(), mode)
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    finally:
        try:
            os.unlink(tmp, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def _stamp_feed(feed: Any, now: Optional[dt.datetime]) -> Dict[str, Any]:
    stamp = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if not isinstance(stamp, dt.datetime) or stamp.tzinfo is None:
        raise ValueError("projects timestamp must be timezone-aware")
    clean = validate_projects_feed({k: v for k, v in feed.items() if k != "received_at"} if isinstance(feed, dict) else feed,
                                   now=stamp)
    clean["received_at"] = _utc_text(stamp.astimezone(dt.timezone.utc))
    return clean


def _check_owner(owner: str, allowed_owners: Iterable[str]) -> None:
    if not isinstance(owner, str) or not _OWNER_RE.fullmatch(owner) or owner not in set(allowed_owners):
        raise ValueError("unknown focus owner")


def save_projects_feed(
    state_dir: Path, owner: str, feed: Dict[str, Any], *, allowed_owners: Iterable[str],
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    """Validate and atomically replace one owner's local project rows; the headline in focus.json is never touched."""
    _check_owner(owner, allowed_owners)
    clean = _stamp_feed(feed, now)
    raw = (json.dumps(clean, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    directory_fd = _projects_dir(Path(state_dir), create=True)
    try:
        _write_atomic(directory_fd, owner + ".json", raw, 0o600)
    finally:
        os.close(directory_fd)
    return clean


def clear_projects_feed(state_dir: Path, owner: str, *, allowed_owners: Iterable[str]) -> None:
    """Remove one owner's local project rows; peers and the headline are untouched."""
    _check_owner(owner, allowed_owners)
    try:
        directory_fd = _projects_dir(Path(state_dir), create=False)
    except FileNotFoundError:
        return
    try:
        os.unlink(owner + ".json", dir_fd=directory_fd)
        os.fsync(directory_fd)
    except FileNotFoundError:
        pass
    finally:
        os.close(directory_fd)


# ---- Business export: a workspace account (an agent or a plain scheduled script, no gate attribution needed)
# writes its own rows into the export directory the operator configured for it; Steer reads that file by
# descriptor, requiring the configured account to own both the directory and the file. The owner comes from
# configuration, never from the file, and the export carries project rows only, so it cannot touch a headline.

PROJECTS_EXPORT_FILENAME = "focus-projects.json"


def projects_export_path(source: Dict[str, Any]) -> Optional[str]:
    """Where one runtime.routines source's account publishes project rows: always focus-projects.json beside its
    routine ``snapshot`` (no override, so a write or clear can never replace the snapshot itself). None when the
    source is not a peer account export."""
    if not isinstance(source, dict) or not isinstance(source.get("snapshot_user"), str):
        return None
    snapshot = source.get("snapshot")
    if not isinstance(snapshot, str):
        return None
    snapshot = os.path.expanduser(snapshot.strip())
    if os.path.basename(snapshot) == PROJECTS_EXPORT_FILENAME:
        return None
    path = os.path.join(os.path.dirname(snapshot), PROJECTS_EXPORT_FILENAME)
    return path if path.startswith("/") and ".." not in path.split("/") else None


def write_projects_export(path: str, owner: str, feed: Any, *, now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """The workspace account's own write: validate, then atomically replace its export file (0640, so the
    operator's group can read it). The directory must belong to this account and be writable by no one else."""
    clean = _stamp_feed(feed, now)
    raw = (json.dumps({"owner": owner, **clean}, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > FOCUS_MAX_BYTES:
        raise ValueError("projects feed too large")
    directory_fd = boxes_state.open_state_dir(Path(path).parent)
    try:
        _write_atomic(directory_fd, Path(path).name, raw, 0o640)
    finally:
        os.close(directory_fd)
    return clean


def clear_projects_export(path: str) -> None:
    directory_fd = boxes_state.open_state_dir(Path(path).parent)
    try:
        os.unlink(Path(path).name, dir_fd=directory_fd)
    except FileNotFoundError:
        pass
    finally:
        os.close(directory_fd)


def _peer_dir_ok(st: os.stat_result) -> bool:
    if st.st_uid not in (0, os.getuid()):
        return False
    return (st.st_mode & 0o022) == 0 or (st.st_uid == 0 and bool(st.st_mode & stat.S_ISVTX))


def read_projects_export(path: str, owner: str, expected_uid: int,
                         now: Optional[dt.datetime] = None) -> Optional[Dict[str, Any]]:
    """The export's feed; None when there is no export (no feed); UNREADABLE when one exists but cannot be
    trusted (wrong owner, a symlink anywhere, writable by others, malformed, or naming another workspace)."""
    parts = [c for c in str(path).split("/") if c]
    if not str(path).startswith("/") or not parts or any(c in (".", "..") for c in parts):
        return dict(UNREADABLE)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fds: List[int] = []
    try:
        fds.append(os.open("/", flags))
        for comp in parts[:-1]:
            if not _peer_dir_ok(os.fstat(fds[-1])):
                return dict(UNREADABLE)
            fds.append(os.open(comp, flags, dir_fd=fds[-1]))
        parent = os.fstat(fds[-1])
        if parent.st_uid != expected_uid or parent.st_mode & 0o022:
            return dict(UNREADABLE)
        raw = _read_owned(fds[-1], parts[-1], expected_uid)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return dict(UNREADABLE)
    finally:
        for fd in reversed(fds):
            os.close(fd)
    try:
        doc = json.loads(raw, object_pairs_hook=boxes_state._strict_object, parse_constant=boxes_state._reject_constant)
    except (ValueError, UnicodeError, RecursionError):
        return dict(UNREADABLE)
    if not isinstance(doc, dict) or doc.get("owner") != owner:
        return dict(UNREADABLE)  # one account can never publish another workspace's rows
    try:
        return validate_projects_feed({k: v for k, v in doc.items() if k != "owner"}, now=now)
    except ValueError:
        return dict(UNREADABLE)


def load_projects_exports(sources: Any, *, allowed_owners: Iterable[str],
                          now: Optional[dt.datetime] = None) -> Dict[str, Dict[str, Any]]:
    """Project rows from every configured workspace account export (runtime.routines peer sources)."""
    import pwd

    allowed = set(allowed_owners)
    out: Dict[str, Dict[str, Any]] = {}
    for source in sources if isinstance(sources, list) else []:
        owner = source.get("owner") if isinstance(source, dict) else None
        path = projects_export_path(source)
        if owner not in allowed or path is None:
            continue
        try:
            uid = pwd.getpwnam(source["snapshot_user"]).pw_uid
        except (KeyError, TypeError, ValueError):
            out[owner] = dict(UNREADABLE)
            continue
        feed = read_projects_export(path, owner, uid, now)
        if feed is not None:
            out[owner] = feed
    return out


def load_all_projects(state_dir: Optional[Path], sources: Any, *, allowed_owners: Iterable[str],
                      now: Optional[dt.datetime] = None) -> Dict[str, Dict[str, Any]]:
    """The one selection the rail and `steer focus show` both use: the operator's local rows, then each
    workspace account's own export, which wins for its owner."""
    owners = list(allowed_owners)
    feeds = load_projects_state(state_dir, allowed_owners=owners, now=now)
    feeds.update(load_projects_exports(sources, allowed_owners=owners, now=now))
    return feeds
