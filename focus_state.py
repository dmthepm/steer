"""Fail-closed Current Focus loader for Live > Teams (focus.json)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

import balance_deck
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
    raw = balance_deck.read_private_json(Path(state_dir) / FOCUS_FILENAME, FOCUS_MAX_BYTES)
    if raw is None:
        return {}
    owners = allowed_owners if allowed_owners is not None else configured_workspace_ids(cfg)
    return parse_focus_payload(raw, allowed_owners=owners)
