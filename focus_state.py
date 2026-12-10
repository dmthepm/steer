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
        lock = os.open(".focus.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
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
