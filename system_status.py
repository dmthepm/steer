#!/usr/bin/env python3
"""system_status.py: Read-only machine, subscription pool, and fleet health collector for Steer.

Reads strictly local state (no external API calls, no credential reads):
  - Subscription pools from configured quota cache directory + optional local classifier status
  - Host telemetry from /proc/meminfo, /proc/loadavg, /proc/uptime, os.statvfs
  - Live agent health from `hc ls --json` and `gate-prompt <biz> --get <orch>` (short-cached)
  - Steer delivery queue depth from desk.db
  - Incident Watch health from ~/.local/state/incident-watch/state.db (SQLite read-only, schema v2)
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import tomllib
import urllib.parse
from collections.abc import Container
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from boxes_state import load_boxes_state
import focus_state
import steer_config
import workspace_retire
from system_tiles import memory_pressure_signal, swap_is_cold
from steer_quota import discover_agy, quota_window, remaining_fraction, reported_limit, write_cache
from steer_config import ALLOWED_LOCAL_COMMS_BY_APP, LOCAL_APP_ALIASES, normalize_local_app
from hc_transport import (HCTransport, VERSIONED_EXE_BASENAME_RE, VERSIONED_LOCAL_AGENT_EXE_ROOTS,
                          _foreground_unreported, is_shell_name)

_STEER_CFG = steer_config.get_config()
HOST_LABEL = str(_STEER_CFG["host_label"])
LOCAL_OWNER = str(_STEER_CFG["local_owner"])
_WORKSPACES_BY_ID: Dict[str, Dict[str, Any]] = {ws["id"]: ws for ws in _STEER_CFG["workspaces"]}

from desk_d import SENDING_STALE_SEC, STALE_DELIVERY_ERROR, DeskDaemon, credential_like, routes_to_local_hc
from steer_validate import code_meta_key_sql

_RT_CFG: Dict[str, Any] = dict(_STEER_CFG.get("runtime") or {})
QUOTA_DIR = Path(str(_RT_CFG.get("quota_dir") or "~/.local/state/steer/quota")).expanduser()
PINNED_AGY_BIN = Path(discover_agy(_RT_CFG.get("agy_bin") or "") or "/nonexistent/agy")
POOL_STALE_AFTER_SEC = 900.0
STEWARD_POOL_STALE_AFTER_SEC = 9000.0  # 150m matches 2h steward cadence + 30m grace
POOL_CLOCK_SKEW_SEC = 300  # the one future-skew bound; observation_age applies it for pools, refresh and auth
# D248: every non-local workspace has its live roles discovered via `gate-prompt <ws> --list` (falling back
# to the configured orchestrator). `full_team` no longer decides who is visible on System -> Fleet.
GATE_WORKSPACES = tuple(ws["id"] for ws in _STEER_CFG["workspaces"] if ws["id"] != LOCAL_OWNER)

_CACHE_TTL_SEC = 20.0
_CACHE_LOCK = threading.Lock()
_CACHE: Dict[str, Any] = {"at": 0.0, "data": None}
_BG_REFRESH_LOCK = threading.Lock()
_BG_REFRESH_THREAD: Optional[threading.Thread] = None
_BG_REFRESH_DB_PATH: Optional[Path] = None
_WORK_CACHE_TTL_SEC = 15.0
_WORK_CACHE: Dict[str, Any] = {"at": 0.0, "data": {}}
_WAIT_META_CACHE: Dict[str, Any] = {"at": 0.0, "data": {}}
_WAITING_ALLOWED_STATES = frozenset({"working", "idle", "waiting", "done", "stopped"})
_WAITING_LABEL_MAX_CHARS = 80
_AGY_REFRESH_TTL_SEC = 300.0
_AGY_LOCK = threading.Lock()
_AGY_STATE: Dict[str, Any] = {"running": False, "last_attempt": 0.0}

TEAM_LABELS: Dict[str, str] = {ws["id"]: ws["label"] for ws in _STEER_CFG["workspaces"]}

EXACT_ROLE_LABELS: Dict[str, str] = {
    "linear-ops": "Linear Ops",
    "m2d": "M2D",
    "copywriter": "Copywriter",
    "cro": "CRO",
    "data-seo": "Data SEO",
    **dict(_STEER_CFG.get("role_labels") or {}),
}

ROLE_ACRONYMS = frozenset({"seo", "cro", "pm", "qa", "ui", "ux", "pr", "api", "hc", "m2d", "ops", "ios"})
TRACKER_STATUS_RE = re.compile(r"^[A-Za-z0-9 .:/()_-]{1,40}$")
TRACKER_PR_RE = re.compile(r"^(?P<repo>[a-zA-Z0-9._-]+)#(?P<num>[1-9][0-9]{0,6})$")
LINEAR_STALE_AFTER_SEC = 1800  # 30 minutes


def _humanize_slug(raw: str) -> str:
    parts = [p for p in re.split(r"[-_.\s]+", raw.strip()) if p]
    if not parts:
        return "Role"
    out: List[str] = []
    for p in parts:
        low = p.lower()
        if low in ROLE_ACRONYMS:
            out.append(low.upper())
        elif re.fullmatch(r"cak\d+", low):
            out.append(f"CAK {low[3:]}")
        else:
            out.append(p[:1].upper() + p[1:].lower())
    return " ".join(out)


def format_role_display(name: str, owner: str) -> tuple[str, str]:
    """Return (readable_display_label, role_kind) with zero raw slug punctuation while preserving logical name."""
    raw = str(name or "").strip()
    low = raw.lower()
    own = str(owner or "").strip().lower()
    if low == f"{own}-orchestrator" or low == "orchestrator":
        return "Orchestrator", "orchestrator"
    proj_prefix = f"{own}-proj-"
    if low.startswith(proj_prefix) and len(low) > len(proj_prefix):
        slug = low[len(proj_prefix):]
        return f"{_humanize_slug(slug)} PM", "project_pm"
    if low in EXACT_ROLE_LABELS:
        return EXACT_ROLE_LABELS[low], "standing"
    trimmed = raw[len(own) + 1:] if low.startswith(f"{own}-") and len(raw) > len(own) + 1 else raw
    if trimmed.lower() in EXACT_ROLE_LABELS:
        return EXACT_ROLE_LABELS[trimmed.lower()], "standing"
    if trimmed.lower() in ("orchestrator", "architect", "checks", "train", "growth", "seo", "designer", "security", "steward"):
        return _humanize_slug(trimmed), "standing"
    if re.match(r"^(?:cak\d+|[bfg]\d{3,5})", trimmed.lower()):
        return _humanize_slug(trimmed), "task"
    return _humanize_slug(trimmed), "standing"


def extract_ticket_meta(
    owner: str,
    labels: Optional[Dict[str, Any]],
    *,
    pane_name: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Validate owner-scoped ticket/PR labels from workspace enrichment config and build trusted links only.

    When a configured workspace pane has no valid <owner>.ticket label (and is not labelled standing),
    the ticket is inferred from an explicit issue prefix in pane_name; inferred entries carry no
    status/PR/verification metadata.
    """
    owner_key = str(owner or "").strip().lower()
    enr = (_WORKSPACES_BY_ID.get(owner_key) or {}).get("enrichment")
    if not isinstance(enr, dict) or not enr.get("issue_prefix"):
        return None
    issue_prefix = str(enr["issue_prefix"]).strip().upper()
    linear_base = str(enr.get("linear_base_url") or "")
    github_org_base = str(enr.get("github_org_url") or "")
    trusted_repos = frozenset(enr.get("trusted_repos") or ())
    ticket_re = re.compile(rf"^{re.escape(issue_prefix)}-[1-9][0-9]{{0,5}}$")

    if not isinstance(labels, dict):
        labels = {}
    raw_ticket = labels.get(f"{owner_key}.ticket")
    ticket_val = raw_ticket.strip() if isinstance(raw_ticket, str) else ""
    if ticket_val == "standing":
        return {"standing": True, "ticket": None, "ticket_url": None, "status": None, "verified_at": None, "stale": False, "verified_label": "", "pr": None, "pr_url": None}
    if not ticket_re.fullmatch(ticket_val):
        return _infer_ticket_from_pane_name(pane_name, issue_prefix=issue_prefix, linear_base=linear_base, ticket_re=ticket_re)

    now = time.time() if now_ts is None else float(now_ts)
    status_val: Optional[str] = None
    raw_status = labels.get(f"{owner_key}.linear_status")
    if isinstance(raw_status, str):
        cand_st = raw_status.strip()
        if TRACKER_STATUS_RE.fullmatch(cand_st):
            status_val = cand_st

    verified_at: Optional[str] = None
    age_sec: Optional[int] = None
    stale = False
    verified_label = ""
    raw_ver = labels.get(f"{owner_key}.linear_verified_at")
    if isinstance(raw_ver, str) and raw_ver.strip():
        v_ts = _parse_iso_ts(raw_ver.strip())
        if v_ts is not None and (v_ts - now) <= 300:
            verified_at = raw_ver.strip()
            age_sec = max(0, int(now - v_ts))
            stale = age_sec > LINEAR_STALE_AFTER_SEC
            mins = age_sec // 60
            if stale:
                verified_label = f"stale {mins}m" if mins < 120 else f"stale {mins // 60}h"
            else:
                verified_label = f"{mins}m ago" if mins > 0 else "just now"
    if status_val and verified_at is None:
        stale = True
        verified_label = "unverified"

    pr_val: Optional[str] = None
    pr_url: Optional[str] = None
    raw_pr = labels.get(f"{owner_key}.pr")
    if isinstance(raw_pr, str) and github_org_base:
        m_pr = TRACKER_PR_RE.fullmatch(raw_pr.strip())
        if m_pr:
            repo = m_pr.group("repo")
            num = m_pr.group("num")
            if repo in trusted_repos:
                pr_val = f"{repo}#{num}"
                pr_url = f"{github_org_base.rstrip('/')}/{repo}/pull/{num}"

    return {
        "standing": False,
        "ticket": ticket_val,
        "ticket_url": f"{linear_base.rstrip('/')}/{ticket_val}" if linear_base else None,
        "status": status_val,
        "verified_at": verified_at,
        "age_sec": age_sec,
        "stale": stale,
        "verified_label": verified_label,
        "pr": pr_val,
        "pr_url": pr_url,
    }


def _infer_ticket_from_pane_name(
    pane_name: Optional[str],
    *,
    issue_prefix: str = "",
    linear_base: str = "",
    ticket_re: Optional[re.Pattern] = None,
) -> Optional[Dict[str, Any]]:
    """Deterministic ticket fallback from a pane name carrying an explicit configured issue prefix."""
    if not isinstance(pane_name, str) or not pane_name or not issue_prefix:
        return None
    pane_re = re.compile(rf"(?<![a-z0-9]){re.escape(issue_prefix.lower())}[-_ ]?(\d{{3,5}})(?![a-z0-9])", re.IGNORECASE)
    m = pane_re.search(pane_name)
    if not m:
        return None
    ticket_val = f"{issue_prefix}-{m.group(1)}"
    if ticket_re is not None and not ticket_re.fullmatch(ticket_val):
        return None
    return {
        "standing": False,
        "ticket": ticket_val,
        "ticket_url": f"{linear_base.rstrip('/')}/{ticket_val}" if linear_base else None,
        "status": None,
        "verified_at": None,
        "age_sec": None,
        "stale": False,
        "verified_label": "",
        "pr": None,
        "pr_url": None,
        "inferred": True,
    }


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _clean_env() -> Dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("HC_")}


def collect_memory_pressure(path: Path = Path("/proc/pressure/memory")) -> Optional[Dict[str, Any]]:
    """Read Linux memory stall averages. Missing or malformed PSI is unknown."""
    averages: Dict[str, Dict[str, float]] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            kind, _, metrics = line.strip().partition(" ")
            if kind not in ("some", "full"):
                continue
            values = dict(field.split("=", 1) for field in metrics.split())
            windows = {key: float(values[key]) for key in ("avg10", "avg60", "avg300")}
            if not all(0 <= value <= 100 for value in windows.values()):
                return None
            averages[kind] = windows
        some, full = averages["some"], averages["full"]
    except (OSError, ValueError, KeyError):
        return None

    level, _ = memory_pressure_signal(some["avg60"], full["avg60"])
    return {
        "some_avg10": some["avg10"], "some_avg60": some["avg60"],
        "full_avg10": full["avg10"], "full_avg60": full["avg60"],
        "level": level,
    }


def collect_io_pressure(path: Path = Path("/proc/pressure/io")) -> Optional[Dict[str, Any]]:
    """Read Linux IO stall averages with the memory parser. Missing or malformed PSI is unknown (None).

    Memory's levels do not apply to IO: host_tiles judges IO together with Load, so ``level`` is dropped.
    """
    io = collect_memory_pressure(path)
    if io is None:
        return None
    io.pop("level", None)
    return io


def collect_machine(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Host vitals. ``host`` stays the raw OS nodename; ``label`` is the operator's host_label."""
    label_cfg = _STEER_CFG if cfg is None else cfg
    mem: Dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                parts = v.strip().split()
                if parts and parts[0].isdigit():
                    mem[k.strip()] = int(parts[0]) * 1024  # bytes
    except OSError:
        pass

    mem_total = mem.get("MemTotal", 0)
    mem_avail = mem.get("MemAvailable")
    mem_used = max(0, mem_total - mem_avail) if mem_avail is not None else 0
    avail_gb = round(mem_avail / (1 << 30), 1) if mem_avail is not None else None
    # No SwapTotal (no /proc/meminfo: a Mac, or a failed read) is unknown, never a calm 0%.
    swap_known = "SwapTotal" in mem
    swap_total = mem.get("SwapTotal", 0)
    swap_free = mem.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)
    swap_pct: Optional[float] = (round((swap_used / swap_total) * 100, 1) if swap_total else 0.0) if swap_known else None
    psi = collect_memory_pressure()
    psi_io = collect_io_pressure()

    load_vals: Optional[List[float]] = None
    try:
        parts = Path("/proc/loadavg").read_text(encoding="utf-8").split()
        load_vals = [round(float(parts[0]), 2), round(float(parts[1]), 2), round(float(parts[2]), 2)]
    except (OSError, ValueError, IndexError):
        # No /proc (macOS): the kernel's own load average, still one cheap read with no sampling.
        try:
            load_vals = [round(float(v), 2) for v in os.getloadavg()[:3]]
        except (OSError, AttributeError, ValueError):
            load_vals = None

    uptime_sec = 0
    try:
        uptime_sec = int(float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0]))
    except (OSError, ValueError, IndexError):
        pass

    disks: List[Dict[str, Any]] = []
    for mount in ("/", "/scratch"):
        if os.path.exists(mount):
            try:
                st = os.statvfs(mount)
                total = st.f_blocks * st.f_frsize
                avail = st.f_bavail * st.f_frsize
                used = max(0, total - (st.f_bfree * st.f_frsize))
                pct = round((used / total) * 100, 1) if total else 0.0
                disks.append({
                    "mount": mount,
                    "used_gb": round(used / (1 << 30), 1),
                    "total_gb": round(total / (1 << 30), 1),
                    "free_gb": round(avail / (1 << 30), 1),
                    "used_pct": pct,
                })
            except OSError:
                pass

    return {
        "host": os.uname().nodename,
        "label": str(label_cfg.get("host_label") or ""),
        "cores": os.cpu_count() or 0,
        "load": load_vals,
        "uptime_days": round(uptime_sec / 86400, 1),
        "ram": {
            "used_gb": round(mem_used / (1 << 30), 1),
            "total_gb": round(mem_total / (1 << 30), 1),
            "avail_gb": avail_gb,
            "used_pct": round((mem_used / mem_total) * 100, 1) if mem_total else 0.0,
        },
        "psi": psi,
        "psi_io": psi_io,
        "swap": {
            "used_gb": round(swap_used / (1 << 30), 1),
            "total_gb": round(swap_total / (1 << 30), 1),
            "used_pct": swap_pct,
            "cold": swap_is_cold(swap_pct, psi["level"] if psi else ""),
        },
        "disks": disks,
    }


# ---- Routines (HS231): read-only view of routine_tick TOML + state DB -------------------------

MAX_ROUTINES = 48
_ROUTINE_TOML_MAX_BYTES = 256 * 1024
_ROUTINE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_ROUTINE_SKILL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_ROUTINE_TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$")
_ROUTINE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ROUTINE_STATUS_RE = re.compile(r"^[a-z][a-z-]{0,23}$")
_ROUTINE_CRON_RE = re.compile(r"^[0-9*/,\- ]{1,64}$")
# HS322: inspector display fields. Each is a bounded slug or basename, never a path, flag or argv.
_ROUTINE_OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_ROUTINE_TEMPLATE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_ROUTINE_SCRIPT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ROUTINE_SCRIPT_EXTS = (".py", ".sh", ".bash", ".js", ".mjs", ".ts", ".rb", ".pl")
ROUTINE_KINDS = ("cli_skill", "skill", "watch")
ROUTINE_TRIGGERS = ("schedule", "on-demand")
_ROUTINE_TRIGGER_ALIASES = {"catchup-button": "on-demand"}
_ROUTINE_TRIGGER_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .,_()+-]{0,63}$")
_ROUTINE_TITLE_MAX = 96
_ROUTINE_TITLE_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_ROUTINE_TITLE_PATH_RE = re.compile(r"(?:^|\s)(?:/|~/|\.\.?/|[A-Za-z]:\\)|/(?:home|Users|root|etc|var|tmp|srv|opt|usr|mnt|run|private)/")
_ROUTINE_TITLE_SECRET_RE = re.compile(r"(?:sk-[A-Za-z0-9]{10,}|gh[po]_[A-Za-z0-9]{10,}|xox[baprs]-[A-Za-z0-9-]{10,}|\bbearer\s+\S+|\b(?:api[_-]?key|token|password|secret)\s*[:=]\s*\S+)", re.IGNORECASE)
CATCHUP_ROUTINE_ID = "catch-up"
# Playbook ids a workspace can plug into Steer's own buttons: Catch me up, and the 2nd opinion / Stress-test
# review taps. The server picks the id; a request never names a skill or a path.
WORKSPACE_HOOK_IDS = ("catch-up", "second-opinion", "stress-test")


def _routine_title(raw: Any) -> str:
    """Sanitize optional TOML display title: single-line, <=96 chars, no HTML/controls/paths/secrets."""
    if not isinstance(raw, str):
        return ""
    if _ROUTINE_TITLE_CTRL_RE.search(raw) or "<" in raw or ">" in raw:
        return ""
    cleaned = " ".join(raw.strip().split())
    if not cleaned or len(cleaned) > _ROUTINE_TITLE_MAX:
        return ""
    if _ROUTINE_TITLE_PATH_RE.search(cleaned) or _ROUTINE_TITLE_SECRET_RE.search(cleaned):
        return ""
    return cleaned


def _routine_trigger(raw_trigger: Any, raw_label: Any) -> Tuple[str, str]:
    """Normalize TOML trigger/trigger_label into strictly allowlisted display fields."""
    trig_raw = raw_trigger.strip().lower() if isinstance(raw_trigger, str) else ""
    default_label = ""
    if trig_raw in _ROUTINE_TRIGGER_ALIASES:
        trigger = _ROUTINE_TRIGGER_ALIASES[trig_raw]
        if trig_raw == "catchup-button":
            default_label = "Catch me up button"
    elif trig_raw in ROUTINE_TRIGGERS:
        trigger = trig_raw
    else:
        trigger = "schedule"
    if trigger != "on-demand":
        return trigger, ""
    label = ""
    if isinstance(raw_label, str):
        cleaned = " ".join(raw_label.strip().split())
        if cleaned and _ROUTINE_TRIGGER_LABEL_RE.fullmatch(cleaned):
            label = cleaned
    return trigger, (label or default_label)


def _routine_argv(value: Any) -> List[str]:
    if isinstance(value, str):
        return value.split()[:32]
    if isinstance(value, list):
        return [v for v in value[:32] if isinstance(v, str)]
    return []


def routine_script_name(value: Any) -> str:
    """Basename of the script a preflight/watch command runs: the first ``*.py``/``*.sh``/... argument,
    else argv[0]. Never a directory, flag, value or full argv; ``""`` when nothing clean is left."""
    argv = _routine_argv(value)
    names = [a.strip().replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] for a in argv]
    pick = next((n for a, n in zip(argv, names) if not a.startswith("-") and n.lower().endswith(_ROUTINE_SCRIPT_EXTS)),
                names[0] if names else "")
    return pick if _ROUTINE_SCRIPT_RE.match(pick) else ""


def _routine_kind(mode: str, has_preflight: bool) -> str:
    if mode == "watch":
        return "watch"
    if mode == "routine":
        return "cli_skill" if has_preflight else "skill"
    return ""


def _routine_max_minutes(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 1440:
        return None
    return value


def _routine_toml(path: Path) -> Dict[str, Any]:
    """Parse one routine TOML read-only; {} when missing, oversized, not a regular file, or invalid."""
    try:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > _ROUTINE_TOML_MAX_BYTES:
            return {}
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
    table = data.get("routine") if isinstance(data, dict) else None
    return table if isinstance(table, dict) else {}


def _routine_db_rows(path: Path) -> Dict[str, Dict[str, Any]]:
    """routine_tick state rows by id, read-only (mode=ro, 0.5s). {} when absent or unreadable."""
    if not path.is_file():
        return {}
    uri = f"file:{urllib.parse.quote(str(path))}?mode=ro"
    rows: Dict[str, Dict[str, Any]] = {}
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=0.5)) as conn:
            for rid, nxt, last, status in conn.execute(
                "SELECT id, next_run_at, last_run_at, status FROM routines LIMIT 512"
            ):
                if isinstance(rid, str):
                    rows[rid] = {"next_run_at": nxt, "last_run_at": last, "status": status}
    except sqlite3.Error:
        return {}
    return rows


def _routine_iso(value: Any) -> Optional[str]:
    if not isinstance(value, str) or len(value) > 40 or _parse_iso_ts(value) is None:
        return None
    return value


def _routine_tz(value: Any) -> str:
    tz = value if isinstance(value, str) else "UTC"
    if not _ROUTINE_TZ_RE.match(tz):
        return ""
    try:
        ZoneInfo(tz)
    except Exception:
        return ""
    return tz


def _routine_expires(value: Any) -> Optional[str]:
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, str) and _ROUTINE_DATE_RE.match(value):
        try:
            return dt.date.fromisoformat(value).isoformat()
        except ValueError:
            return None
    return None


# ---- Routine snapshots (HS431): read-only JSON another account exports for its own playbooks --------
# Contract (schema_version 1), written by routine_tick's exporter in the peer account:
#   {"schema_version": 1, "owner": <workspace slug>, "generated_at": <ISO-8601 UTC>, "routines": [<= 40 of
#    {id, title, kind: watch|routine, enabled, cron, timezone, expires, on_demand, trigger_label, preflight,
#     skill, summary, last_run_at, last_status, last_duration_ms, next_run_at, consecutive_failures}]}
# Any other key is ignored; a routine whose allowlisted field is present but invalid is dropped whole.

ROUTINE_SNAPSHOT_MAX_BYTES = 128 * 1024
ROUTINE_SNAPSHOT_MAX_ROUTINES = 40
ROUTINE_SNAPSHOT_MAX_AGE_S = 3600
ROUTINE_SNAPSHOT_MAX_SKEW_S = 300
_ROUTINE_SUMMARY_MAX = 600
_ROUTINE_SNAPSHOT_STATUSES = frozenset((
    "pending", "on-demand", "scheduled", "launching", "running", "busy", "done", "quiet", "ok", "missed",
    "reaped", "disabled", "expired", "error", "ambiguous", "timeout", "kill-failed", "mismatch",
))
_ROUTINE_PREFLIGHT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ROUTINE_SNAPSHOT_COUNT_MAX = 10**9


def _snapshot_dir_ok(st: os.stat_result, operator_uid: int) -> bool:
    """An ancestor directory: owned by root or the operator, and not writable by others unless it is a
    root-owned sticky directory such as /tmp."""
    if st.st_uid not in (0, operator_uid):
        return False
    return (st.st_mode & 0o022) == 0 or (st.st_uid == 0 and bool(st.st_mode & stat.S_ISVTX))


def _read_routine_snapshot_bytes(path: str, expected_uid: int) -> Optional[bytes]:
    """The snapshot's bytes, or None (missing, symlinked anywhere, not a regular file, wrong owner,
    group/world-writable, oversized). Every step is opened by descriptor with O_NOFOLLOW from ``/``."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_dir = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not o_dir or os.open not in os.supports_dir_fd:
        return None
    parts = [c for c in path.split("/") if c]
    if not path.startswith("/") or not parts or any(c in (".", "..") for c in parts):
        return None
    cloexec = getattr(os, "O_CLOEXEC", 0)
    operator_uid = os.getuid()
    fds: List[int] = []
    try:
        fds.append(os.open("/", os.O_RDONLY | o_dir | nofollow | cloexec))
        for comp in parts[:-1]:
            if not _snapshot_dir_ok(os.fstat(fds[-1]), operator_uid):
                return None
            fds.append(os.open(comp, os.O_RDONLY | o_dir | nofollow | cloexec, dir_fd=fds[-1]))
        parent = os.fstat(fds[-1])
        if parent.st_uid != expected_uid or (parent.st_mode & 0o022):
            return None
        fds.append(os.open(parts[-1], os.O_RDONLY | nofollow | cloexec | getattr(os, "O_NONBLOCK", 0), dir_fd=fds[-1]))
        st = os.fstat(fds[-1])
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != expected_uid
                or (st.st_mode & 0o022) or st.st_size > ROUTINE_SNAPSHOT_MAX_BYTES):
            return None
        chunks: List[bytes] = []
        left = ROUTINE_SNAPSHOT_MAX_BYTES + 1
        while left > 0:
            chunk = os.read(fds[-1], min(left, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
        return None if len(data) > ROUTINE_SNAPSHOT_MAX_BYTES else data
    except OSError:
        return None
    finally:
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError:
                pass


def _snapshot_text(raw: Any, max_len: int) -> Optional[str]:
    """Single-line plain text: controls stripped, whitespace collapsed, bounded; None on wrong type."""
    if not isinstance(raw, str):
        return None
    cleaned = " ".join(_ROUTINE_TITLE_CTRL_RE.sub(" ", raw).split())
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len - 1].rstrip() + "…"
    return cleaned


def _snapshot_summary(raw: Any) -> str:
    text = _snapshot_text(raw, _ROUTINE_SUMMARY_MAX) or ""
    if _ROUTINE_TITLE_PATH_RE.search(text) or _ROUTINE_TITLE_SECRET_RE.search(text):
        return ""
    return text


def _snapshot_count(raw: Any) -> None:
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= _ROUTINE_SNAPSHOT_COUNT_MAX:
        raise ValueError("count")


def _snapshot_routine(r: Any, owner: str, stale: bool, ts: float) -> Optional[Dict[str, Any]]:
    """One snapshot entry as a collect_routines() record, or None when anything present is invalid."""
    if not isinstance(r, dict):
        return None
    def opt(key: str, check) -> Any:
        val = r.get(key)
        if val is None:
            return None
        if not check(val):
            raise ValueError(key)
        return val
    try:
        rid = r.get("id")
        if not isinstance(rid, str) or not _ROUTINE_ID_RE.match(rid):
            return None
        mode = r.get("kind")
        if not isinstance(mode, str) or mode not in ("watch", "routine"):
            return None
        enabled = opt("enabled", lambda v: isinstance(v, bool))
        on_demand = opt("on_demand", lambda v: isinstance(v, bool)) is True
        cron = opt("cron", lambda v: isinstance(v, str) and bool(_ROUTINE_CRON_RE.match(v.strip())))
        tz_raw = opt("timezone", lambda v: isinstance(v, str) and bool(_routine_tz(v)))
        expires = opt("expires", lambda v: _routine_expires(v) is not None)
        label = opt("trigger_label", lambda v: isinstance(v, str))
        preflight = opt("preflight", lambda v: isinstance(v, str) and bool(_ROUTINE_PREFLIGHT_RE.match(v)) and v not in (".", ".."))
        skill = opt("skill", lambda v: isinstance(v, str) and bool(_ROUTINE_SKILL_RE.match(v)))
        title = opt("title", lambda v: isinstance(v, str))
        summary = opt("summary", lambda v: isinstance(v, str))
        last_run = opt("last_run_at", lambda v: _routine_iso(v) is not None)
        next_run = opt("next_run_at", lambda v: _routine_iso(v) is not None)
        status = opt("last_status", lambda v: isinstance(v, str) and v in _ROUTINE_SNAPSHOT_STATUSES)
        for key in ("last_duration_ms", "consecutive_failures"):  # validated; no renderer shows them yet
            if r.get(key) is not None:
                _snapshot_count(r[key])
    except (ValueError, TypeError):  # one malformed row never drops its siblings
        return None
    trigger, trigger_label = _routine_trigger("on-demand" if on_demand else "schedule", label)
    tz = tz_raw or "UTC"
    enabled = enabled is not False
    status = status or ""
    if expires:
        today = dt.datetime.fromtimestamp(ts, ZoneInfo(tz)).date().isoformat()
        if today >= expires:
            status = "expired"
    if not enabled and status not in ("expired", "running"):
        status = "disabled"
    has_preflight = bool(preflight) and mode == "routine"
    return {
        "id": rid,
        "owner": owner,
        "mode": mode,
        "schedule": "" if trigger == "on-demand" else (" ".join(cron.split()) if cron else ""),
        "timezone": tz,
        "skill": (skill or "") if mode == "routine" else "",
        "enabled": enabled,
        "expires": expires,
        "status": status or ("on-demand" if trigger == "on-demand" else "pending"),
        # A stale snapshot never shows a countdown it cannot vouch for.
        "next_run_at": None if trigger == "on-demand" or stale else next_run,
        "last_run_at": last_run,
        "kind": _routine_kind(mode, has_preflight),
        "has_preflight": has_preflight,
        "script_name": preflight or "",
        "template": "",
        "on_change": False,
        "max_minutes": None,
        "trigger": trigger,
        "trigger_label": trigger_label,
        "title": _routine_title(_snapshot_text(title, _ROUTINE_TITLE_MAX) if title else ""),
        "source": "snapshot",
        "summary": _snapshot_summary(summary),
        "snapshot_stale": stale,
    }


def collect_routine_snapshot(src: Dict[str, Any], *, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Routines from one ``{owner, snapshot, [snapshot_user]}`` source; ``[]`` when missing or untrusted."""
    owner = str(src.get("owner") or "")
    path = src.get("snapshot")
    if not _ROUTINE_OWNER_RE.match(owner) or not isinstance(path, str):
        return []
    user = src.get("snapshot_user")
    if user is None:
        expected_uid = os.getuid()
    else:
        try:
            expected_uid = pwd.getpwnam(str(user)).pw_uid
        except (KeyError, TypeError, ValueError):
            return []
    raw = _read_routine_snapshot_bytes(os.path.expanduser(path.strip()), expected_uid)
    if raw is None:
        return []
    def no_constants(_name: str) -> Any:
        raise ValueError("non-finite number")
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=no_constants)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return []
    if not isinstance(doc, dict) or type(doc.get("schema_version")) is not int or doc["schema_version"] != 1:
        return []
    if doc.get("owner") != owner or not isinstance(doc.get("routines"), list):
        return []  # one account can never publish another workspace's playbooks
    ts = time.time() if now is None else float(now)
    gen = doc.get("generated_at")
    gen_ts = _parse_iso_ts(gen) if isinstance(gen, str) and len(gen) <= 40 else None
    if gen_ts is not None:
        try:
            utc = dt.datetime.fromisoformat(gen.replace("Z", "+00:00")).utcoffset() == dt.timedelta(0)
        except ValueError:
            utc = False
        gen_ts = gen_ts if utc else None
    stale = gen_ts is None or ts - gen_ts > ROUTINE_SNAPSHOT_MAX_AGE_S or gen_ts - ts > ROUTINE_SNAPSHOT_MAX_SKEW_S
    out: List[Dict[str, Any]] = []
    for r in doc["routines"][:ROUTINE_SNAPSHOT_MAX_ROUTINES]:
        try:
            row = _snapshot_routine(r, owner, stale, ts)
        except Exception:  # defense in depth: a bad row is dropped alone, never the whole source
            row = None
        if row is not None:
            out.append(row)
    return out


def _catchup_last_runs(db_path: Path) -> Dict[str, str]:
    """Read last Catch me up tap timestamp per owner from desk.db meta (read-only, bounded)."""
    if not isinstance(db_path, Path) or db_path.is_symlink() or not db_path.is_file():
        return {}
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
        try:
            rows = conn.execute(
                "SELECT key, value FROM meta WHERE key LIKE 'workspace_catchup_at:%' LIMIT 64"
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return {}
    out: Dict[str, str] = {}
    for key, val in rows:
        if isinstance(key, str) and key.startswith("workspace_catchup_at:"):
            own = key[len("workspace_catchup_at:"):]
            ts_iso = _routine_iso(val)
            if _ROUTINE_OWNER_RE.match(own) and ts_iso:
                out[own] = ts_iso
    return out


def collect_routines(cfg: Optional[Dict[str, Any]] = None, *, now: Optional[float] = None, db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Read-only routine list from runtime.routines sources. Never raises; never exposes paths,
    commands, argv, prompts or working directories (only slugs and a script basename)."""
    conf = _STEER_CFG if cfg is None else cfg
    if not isinstance(conf, dict):
        conf = {}
    sources = (conf.get("runtime") or {}).get("routines") if isinstance(conf, dict) else None
    if not isinstance(sources, list):
        sources = []
    ts = time.time() if now is None else float(now)
    import user_playbooks
    import steer_paths
    resolved_db = db_path or steer_paths.state_dir() / "desk.db"
    custom = user_playbooks.inspect(conf, resolved_db, now=ts)
    out: List[Dict[str, Any]] = custom["playbooks"]
    for row in out:
        row["title"] = _routine_title(row["title"])
        if row["status"] in ("missing-skill", "interrupted"):
            row["summary"] = row["status"]
            row["status"] = "error"
    configuration_warnings = [w for w in custom["warnings"] if not w.endswith(": missing skill")]
    if configuration_warnings:
        out.append({"id": "user_playbooks_config", "owner": conf.get("system_owner") or conf.get("local_owner") or "steer",
                    "title": "User Playbooks need attention", "mode": "routine", "kind": "playbook", "skill": "",
                    "enabled": True, "status": "error", "summary": "; ".join(configuration_warnings),
                    "source": "user-playbook", "schedule": "", "timezone": "", "has_preflight": False,
                    "last_run_at": None, "next_run_at": None, "expires": None, "script_name": "",
                    "template": "", "on_change": False, "max_minutes": None, "trigger": "schedule",
                    "trigger_label": "", "snapshot_stale": False})
    seen: set = {(r["owner"], r["id"]) for r in out}
    for src in sources[:20]:
        try:
            if not isinstance(src, dict):
                continue
            src_owner = str(src.get("owner") or "")
            if "snapshot" in src:
                for row in collect_routine_snapshot(src, now=ts):
                    if len(out) >= MAX_ROUTINES:
                        return out
                    if (src_owner, row["id"]) not in seen:
                        seen.add((src_owner, row["id"]))
                        out.append(row)
                continue
            table = _routine_toml(Path(str(src.get("config") or "")).expanduser())
            if not table:
                continue
            state = _routine_db_rows(Path(str(src.get("db") or "")).expanduser())
            for rid, r in table.items():
                if len(out) >= MAX_ROUTINES:
                    return out
                if not isinstance(rid, str) or not _ROUTINE_ID_RE.match(rid) or not isinstance(r, dict):
                    continue
                # HS322: one TOML may tag routines for other workspaces with a strict owner slug.
                r_owner = r.get("owner")
                owner = r_owner if isinstance(r_owner, str) and _ROUTINE_OWNER_RE.match(r_owner) else src_owner
                if (owner, rid) in seen:
                    continue
                seen.add((owner, rid))
                mode = r.get("mode") if r.get("mode") in ("watch", "routine") else ""
                has_preflight = bool(r.get("preflight"))
                template = r.get("template") if isinstance(r.get("template"), str) and _ROUTINE_TEMPLATE_RE.match(r["template"]) else ""
                trigger, trigger_label = _routine_trigger(r.get("trigger"), r.get("trigger_label"))
                sched = r.get("schedule")
                schedule = (
                    ""
                    if trigger == "on-demand"
                    else (" ".join(sched.split()) if isinstance(sched, str) and _ROUTINE_CRON_RE.match(sched.strip()) else "")
                )
                skill = r.get("skill") if isinstance(r.get("skill"), str) and _ROUTINE_SKILL_RE.match(r["skill"]) else ""
                tz = _routine_tz(r.get("timezone", "UTC"))
                enabled = r.get("enabled", True) is True
                expires = _routine_expires(r.get("expires"))
                row = state.get(rid) or {}
                raw_status = row.get("status")
                status = raw_status if isinstance(raw_status, str) and _ROUTINE_STATUS_RE.match(raw_status) else ""
                if expires and tz:
                    today = dt.datetime.fromtimestamp(ts, ZoneInfo(tz)).date().isoformat()
                    if today >= expires:
                        status = "expired"
                if not enabled and status not in ("expired", "running"):
                    status = "disabled"
                default_status = "on-demand" if trigger == "on-demand" else "pending"
                out.append({
                    "id": rid,
                    "owner": owner,
                    "mode": mode,
                    "schedule": schedule,
                    "timezone": tz,
                    "skill": skill,
                    "enabled": enabled,
                    "expires": expires,
                    "status": status or default_status,
                    "next_run_at": None if trigger == "on-demand" else _routine_iso(row.get("next_run_at")),
                    "last_run_at": _routine_iso(row.get("last_run_at")),
                    "kind": _routine_kind(mode, has_preflight),
                    "has_preflight": has_preflight,
                    "script_name": routine_script_name(r.get("command") if mode == "watch" else r.get("preflight")),
                    "template": template,
                    "on_change": r.get("on_change") is True,
                    "max_minutes": _routine_max_minutes(r.get("max_minutes")),
                    "trigger": trigger,
                    "trigger_label": trigger_label,
                    "title": _routine_title(r.get("title")),
                    "source": "config",
                    "summary": "",
                    "snapshot_stale": False,
                })
        except Exception:
            logging.getLogger(__name__).warning("Routine source unreadable; skipped")
            continue
    catchup_ts = _catchup_last_runs(resolved_db)
    if catchup_ts:
        for row in out:
            if row.get("id") == CATCHUP_ROUTINE_ID:
                ts_iso = catchup_ts.get(str(row.get("owner") or ""))
                if ts_iso and (not row.get("last_run_at") or ts_iso > str(row["last_run_at"])):
                    row["last_run_at"] = ts_iso
    return out


# ---- Routine inspector (HS322): one routine + its SKILL.md, read under the trusted skills dir ------

SKILL_MD_MAX_BYTES = 32 * 1024
_ROUTINE_DETAIL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_SKILL_FRONTMATTER_MAX_LINES = 60
_SKILL_DESCRIPTION_MAX = 400
# Controls except \t and \n, C1 controls and bidi overrides never reach the browser.
_SKILL_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def default_skills_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    """``runtime.skills_dir`` when configured, else ``~/.agents/skills``. Server-side only."""
    conf = _STEER_CFG if cfg is None else cfg
    rt = conf.get("runtime") if isinstance(conf, dict) else None
    raw = rt.get("skills_dir") if isinstance(rt, dict) else ""
    return Path(raw).expanduser() if isinstance(raw, str) and raw.strip() else Path.home() / ".agents" / "skills"


_MAX_SKILLS_DIRS = 8


def _append_skills_dirs(out: List[Path], seen: set, raw_dirs: Any, raw_single: Any = None) -> None:
    items: List[Any] = []
    if isinstance(raw_dirs, list):
        items.extend(raw_dirs[:_MAX_SKILLS_DIRS])
    if raw_single is not None:
        items.append(raw_single)
    for item in items:
        if len(out) >= _MAX_SKILLS_DIRS:
            return
        if not isinstance(item, str) or not item.strip():
            continue
        p = Path(item.strip()).expanduser()
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)


def routine_skills_dirs(cfg: Optional[Dict[str, Any]] = None, owner: str = "") -> List[Path]:
    """Ordered server-configured real skill roots for ``owner``.

    Reads only server-side ``runtime.routines[]`` (entries matching ``owner``), ``runtime.skills_dirs``,
    and ``default_skills_dir``; never reads paths from client input or routine TOML files. Every root is
    still opened strictly with ``O_NOFOLLOW | O_DIRECTORY``.
    """
    conf = _STEER_CFG if cfg is None else cfg
    rt = conf.get("runtime") if isinstance(conf, dict) else None
    out: List[Path] = []
    seen: set = set()
    if isinstance(rt, dict):
        sources = rt.get("routines")
        if owner and isinstance(sources, list):
            for src in sources[:20]:
                if isinstance(src, dict) and str(src.get("owner") or "") == owner:
                    _append_skills_dirs(out, seen, src.get("skills_dirs"), src.get("skills_dir"))
        _append_skills_dirs(out, seen, rt.get("skills_dirs"), rt.get("skills_dir"))
    fallback = default_skills_dir(cfg)
    if len(out) < _MAX_SKILLS_DIRS and str(fallback) not in seen:
        out.append(fallback)
    return out


def _read_skill_bytes(skills_dir: Path, skill: str) -> Optional[tuple]:
    """``(bytes, truncated)`` for ``<skills_dir>/<skill>/SKILL.md``, else None.

    Each step (the configured root, the skill directory, SKILL.md) is opened with O_NOFOLLOW, the last
    two relative to the parent fd, so a symlinked root/skill dir/file, a FIFO, a device, a hard link
    (nlink != 1) or anything that is not a regular file is refused unread. Point ``runtime.skills_dir``
    at the real directory, not a symlink to it.
    """
    if not _ROUTINE_SKILL_RE.match(skill):
        return None
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_dir = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not o_dir or os.open not in os.supports_dir_fd:
        return None
    cloexec = getattr(os, "O_CLOEXEC", 0)
    fds: List[int] = []
    try:
        fds.append(os.open(str(skills_dir), os.O_RDONLY | o_dir | nofollow | cloexec))
        fds.append(os.open(skill, os.O_RDONLY | o_dir | nofollow | cloexec, dir_fd=fds[-1]))
        fds.append(os.open("SKILL.md", os.O_RDONLY | nofollow | cloexec | getattr(os, "O_NONBLOCK", 0), dir_fd=fds[-1]))
        st = os.fstat(fds[-1])
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return None
        chunks: List[bytes] = []
        left = SKILL_MD_MAX_BYTES + 1
        while left > 0:
            chunk = os.read(fds[-1], min(left, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
        return data[:SKILL_MD_MAX_BYTES], len(data) > SKILL_MD_MAX_BYTES
    except OSError:
        return None
    finally:
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError:
                pass


def _unquote(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1].strip()
    return v


def parse_skill_md(text: str) -> Dict[str, str]:
    """Split optional ``---`` YAML frontmatter (simple ``key: value`` lines, folded ``>``/``|`` blocks)
    from the Markdown body. Never evaluates YAML."""
    clean = _SKILL_CTRL_RE.sub("", text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n"))
    meta: Dict[str, str] = {}
    body = clean
    lines = clean.split("\n")
    if lines and lines[0].strip() == "---":
        end = next((i for i, ln in enumerate(lines[1:_SKILL_FRONTMATTER_MAX_LINES + 1], 1) if ln.strip() == "---"), None)
        if end is not None:
            key = ""
            for ln in lines[1:end]:
                m = re.match(r"^([A-Za-z][A-Za-z0-9_-]{0,31}):(.*)$", ln)
                if m:
                    key = m.group(1).lower()
                    val = m.group(2).strip()
                    meta[key] = "" if val in (">", "|", ">-", "|-") else _unquote(val)
                elif key and ln[:1] in (" ", "\t") and ln.strip():
                    meta[key] = f"{meta[key]} {ln.strip()}".strip()
            body = "\n".join(lines[end + 1:])
    desc = " ".join(meta.get("description", "").split())
    if len(desc) > _SKILL_DESCRIPTION_MAX:
        desc = desc[:_SKILL_DESCRIPTION_MAX - 1].rstrip() + "…"
    return {"description": desc, "body": body.strip("\n")}


def read_skill_md(skills_dir: Any, skill: str) -> Dict[str, Any]:
    """``{skill_status, skill_markdown, skill_description, skill_truncated}``; ``unavailable`` hides why.

    Accepts either a single real root ``Path`` or an ordered sequence of real roots; every candidate root
    is checked strictly via ``_read_skill_bytes`` (``O_NOFOLLOW`` at every step).
    """
    if not isinstance(skill, str):
        return {"skill_status": "unavailable", "skill_markdown": None, "skill_description": "", "skill_truncated": False}
    if isinstance(skills_dir, (Path, str)):
        roots = [Path(skills_dir)]
    else:
        roots = [Path(p) for p in list(skills_dir)[:_MAX_SKILLS_DIRS]]
    got = None
    for root in roots:
        got = _read_skill_bytes(root, skill)
        if got is not None:
            break
    if got is None:
        return {"skill_status": "unavailable", "skill_markdown": None, "skill_description": "", "skill_truncated": False}
    raw, truncated = got
    parsed = parse_skill_md(raw.decode("utf-8", errors="replace"))
    return {"skill_status": "ok", "skill_markdown": parsed["body"], "skill_description": parsed["description"],
            "skill_truncated": truncated}


def valid_routine_ref(owner: Any, rid: Any) -> bool:
    return (isinstance(owner, str) and bool(_ROUTINE_OWNER_RE.match(owner))
            and isinstance(rid, str) and bool(_ROUTINE_DETAIL_ID_RE.match(rid)))


def routine_detail(owner: str, rid: str, *, routines: Optional[List[Dict[str, Any]]] = None,
                   cfg: Optional[Dict[str, Any]] = None, skills_dir: Any = None,
                   now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """One routine by exact ``(owner, id)`` plus its SKILL.md, or None when unknown.

    The skill slug comes only from the server's own routine list, never from the request; watches carry
    no instructions (their 0-token command is described by ``script_name`` alone)."""
    if not valid_routine_ref(owner, rid):
        raise ValueError("invalid routine reference")
    rows = collect_routines(cfg, now=now) if routines is None else routines
    match = next((r for r in rows if isinstance(r, dict) and r.get("owner") == owner and r.get("id") == rid), None)
    if match is None:
        return None
    out = dict(match)
    out.update({"skill_status": "none", "skill_markdown": None, "skill_description": "", "skill_truncated": False})
    skill = out.get("skill")
    if out.get("source") == "snapshot":
        # Its SKILL.md lives in another account; show only the summary that account chose to share.
        out.update({"skill_status": "snapshot", "skill_description": str(out.get("summary") or "")})
    elif out.get("kind") != "watch" and isinstance(skill, str) and _ROUTINE_SKILL_RE.match(skill):
        if skills_dir is None:
            if out.get("source") == "user-playbook":
                import steer_presets
                roots: Any = [Path.home() / ".agents/skills", steer_presets.BUNDLED_SKILLS_DIR]
            else:
                roots = routine_skills_dirs(cfg, owner)
        else:  # one server-side root, or an ordered list of them
            roots = Path(skills_dir) if isinstance(skills_dir, (str, Path)) else [Path(p) for p in skills_dir]
        out.update(read_skill_md(roots, skill))
    return out


def resolve_workspace_hook_skill(
    owner: str,
    hook_id: str,
    *,
    routines: Optional[List[Dict[str, Any]]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    skills_dir: Any = None,
    now: Optional[float] = None,
) -> Optional[str]:
    """Return the validated skill slug a workspace plugged into ``hook_id``, or None (fail closed).

    ``hook_id`` must be one of WORKSPACE_HOOK_IDS. The playbook ``(owner, hook_id)`` must exist, be enabled,
    unexpired and not a watch, and its SKILL.md must be safely readable under the workspace skills roots
    (``O_NOFOLLOW`` at every step). Review hooks must also be on-demand playbooks; catch-up keeps its
    original rule. Anything else returns None and the caller uses its built-in default.
    """
    if hook_id not in WORKSPACE_HOOK_IDS or not valid_routine_ref(owner, hook_id):
        return None
    try:
        detail = routine_detail(owner, hook_id, routines=routines, cfg=cfg, skills_dir=skills_dir, now=now)
    except ValueError:
        return None
    if not isinstance(detail, dict):
        return None
    if not detail.get("enabled") or detail.get("status") == "expired" or detail.get("kind") == "watch":
        return None
    if hook_id != CATCHUP_ROUTINE_ID and detail.get("trigger") != "on-demand":
        return None
    if detail.get("skill_status") != "ok":
        return None
    skill = detail.get("skill")
    return skill if isinstance(skill, str) and _ROUTINE_SKILL_RE.match(skill) else None


def resolve_workspace_catchup_skill(owner: str, **kw: Any) -> Optional[str]:
    """The catch-up hook (see resolve_workspace_hook_skill)."""
    return resolve_workspace_hook_skill(owner, CATCHUP_ROUTINE_ID, **kw)


def _parse_iso_ts(val: Optional[str]) -> Optional[float]:
    if not val or not isinstance(val, str):
        return None
    try:
        return dt.datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _norm_reset(val: Optional[str]) -> Optional[str]:
    if not val or not isinstance(val, str) or val.startswith("1970-01-01") or val.startswith("1969-12-31"):
        return None
    return val


def probe_antigravity_quota(
    quota_dir: Path = QUOTA_DIR,
    write_file: bool = True,
    *,
    producer: str = "desk-deck",
) -> Optional[Dict[str, Any]]:
    # Use the discovered absolute executable, never a shell command.
    if not PINNED_AGY_BIN.is_file():
        return None
    try:
        proc = subprocess.run(
            [str(PINNED_AGY_BIN), "usage", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=25,
            env=_clean_env(),
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None

    if len(proc.stdout or "") > 1024 * 1024:
        return None
    try:
        raw = json.loads(proc.stdout or "{}")
    except (ValueError, RecursionError):
        raw = {}
    command = raw.get("command") if isinstance(raw, dict) else None
    data = command.get("data") if isinstance(command, dict) else None
    data = data if isinstance(data, dict) else {}
    groups_raw = data.get("groups")
    evidence = ((proc.stderr or "")[:4096] + " " + (proc.stdout or "")[:4096]).lower()
    signed_out = data.get("auth_state") == "signed_out" or (
        (proc.returncode or not groups_raw) and any(marker in evidence for marker in (
            "signed out", "signed_out", "not authenticated", "not logged in", "unauthenticated",
            "authentication required", "no active login",
        ))
    )
    if not signed_out and (proc.returncode or not isinstance(groups_raw, list) or not groups_raw):
        return None

    groups: Dict[str, Any] = {}
    for g in groups_raw if not signed_out else []:
        if not isinstance(g, dict):
            continue
        name = str(g.get("name") or "")
        low = name.lower()
        key = "gemini" if "gemini" in low else ("third_party" if ("claude" in low or "gpt" in low) else low.replace(" ", "_"))
        label = "Antigravity · Gemini" if key == "gemini" else ("Antigravity · Claude/GPT" if key == "third_party" else f"Antigravity · {name}")
        entry: Dict[str, Any] = {
            "label": label,
            "description": str(g.get("description") or ""),
            "weekly_used_pct": None,
            "weekly_remaining_pct": None,
            "weekly_reset": None,
            "five_hour_used_pct": None,
            "five_hour_remaining_pct": None,
            "five_hour_reset": None,
        }
        buckets = g.get("buckets")
        for b in buckets if isinstance(buckets, list) else []:
            if not isinstance(b, dict):
                continue
            win = str(b.get("window") or "")
            rem_f = remaining_fraction(_pulse_number(b.get("remaining_fraction")))
            hit = reported_limit(b)
            if win not in ("weekly", "5h") or (rem_f is None and not hit):
                continue
            prefix = "weekly" if win == "weekly" else "five_hour"
            entry[f"{prefix}_remaining_fraction"] = rem_f
            entry[f"{prefix}_limit_reached"] = hit
            entry[f"{prefix}_remaining_pct"] = None if rem_f is None else rem_f * 100
            entry[f"{prefix}_used_pct"] = None if rem_f is None else 100 - rem_f * 100
            entry[f"{prefix}_reset"] = _norm_reset(b.get("reset_time"))
        groups[key] = entry

    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "schema_version": 1,
        "taken_at": now_iso,
        "source": "agy usage --json",
        "producer": producer,
        "producer_uid": os.geteuid(),
        "pool": "antigravity",
        "groups": groups,
        "auth_state": "signed_out" if signed_out else "ok",
        "written_at": now_iso,
    }
    if write_file:
        try:
            write_cache(quota_dir / "antigravity.v1.json", payload)
        except OSError:
            pass
    return payload


def observation_age(stamp: Optional[str]) -> Optional[float]:
    """Seconds since an ISO observation time by the wall clock, floored at zero, or None when the time is missing,
    unparseable or more than POOL_CLOCK_SKEW_SEC in the future: a future-dated reading proves nothing about now.
    Pool freshness, the Antigravity refresh schedule and auth evidence all judge time through this one helper."""
    ts = _parse_iso_ts(stamp)
    if ts is None:
        return None
    age = time.time() - ts
    return None if age < -POOL_CLOCK_SKEW_SEC else max(0.0, age)


def _maybe_refresh_antigravity_async(quota_dir: Path, taken_at: Optional[str], *, force: bool = False) -> None:
    now_mono = time.monotonic()
    stale = force
    if not stale:
        age = observation_age(taken_at)
        stale = age is None or age >= _AGY_REFRESH_TTL_SEC
    if not stale:
        return
    min_gap = 15.0 if force else 60.0
    with _AGY_LOCK:
        if _AGY_STATE["running"] or (now_mono - _AGY_STATE["last_attempt"]) < min_gap:
            return
        _AGY_STATE["running"] = True
        _AGY_STATE["last_attempt"] = now_mono

    def _run() -> None:
        try:
            probe_antigravity_quota(quota_dir=quota_dir, write_file=True)
            _CACHE["at"] = 0.0
        finally:
            with _AGY_LOCK:
                _AGY_STATE["running"] = False

    threading.Thread(target=_run, daemon=True, name="agy-quota-probe").start()


def _freshness(taken_at: Optional[str], *, max_age_sec: float = POOL_STALE_AFTER_SEC) -> tuple[Optional[int], bool]:
    """(age_sec, stale). A missing timestamp, or one more than POOL_CLOCK_SKEW_SEC in the future, is stale with
    no age: a future-dated reading proves nothing about now."""
    age = observation_age(taken_at)
    if age is None:
        return None, True
    age = int(age)
    return age, age > max_age_sec


def _cache_attribution(payload: Optional[Dict[str, Any]], path: Path) -> tuple[Optional[int], str]:
    """Return (producer_uid, producer_name) from the cache payload itself or file stat — never reader UID."""
    prod_uid: Optional[int] = None
    prod_name = "unknown"
    if isinstance(payload, dict):
        raw_uid = payload.get("producer_uid")
        if raw_uid is None:
            raw_uid = payload.get("source_uid")
        if isinstance(raw_uid, int) and not isinstance(raw_uid, bool):
            prod_uid = raw_uid
        raw_prod = payload.get("producer") or payload.get("cache_writer") or payload.get("writer")
        if isinstance(raw_prod, str) and raw_prod.strip():
            prod_name = raw_prod.strip()
    if prod_uid is None:
        try:
            prod_uid = path.stat().st_uid
        except OSError:
            prod_uid = None
    return prod_uid, prod_name


CODEX_RESET_CREDITS_MAX = 12


def codex_credit_fields(used_pct: Any, reset_credits: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """HS262: structured, non-secret Codex tank fields from ``codex.v1.json`` ``reset_credits``.

    Available unexpired credits are sorted by expiry (soonest first) and capped. When the cache only
    carries ``available_count`` (no ``credits[]``), the count survives with an empty expiry list.
    ``used_pct`` stays the current cycle; ``effective_*`` treat each reset credit as one more 100% tank.
    """
    now_ts = time.time() if now is None else float(now)
    rc = reset_credits if isinstance(reset_credits, dict) else {}
    credits = rc.get("credits")
    expires: List[tuple[float, str]] = []
    if isinstance(credits, list) and credits:
        for c in credits:
            if not isinstance(c, dict) or c.get("status") != "available":
                continue
            raw = c.get("expires_at")
            if not isinstance(raw, str) or len(raw) > 40:
                continue
            try:
                parsed = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt.timezone.utc)
                utc_dt = parsed.astimezone(dt.timezone.utc)
                epoch = utc_dt.timestamp()
                # Confirm representable round-trip UTC timestamp before accepting.
                dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc)
            except (ValueError, OverflowError, OSError):
                continue
            if epoch > now_ts:
                expires.append((epoch, utc_dt.isoformat().replace("+00:00", "Z")))
        expires.sort()
        expires = expires[:CODEX_RESET_CREDITS_MAX]
        count = len(expires)
    else:
        n = rc.get("available_count")
        count = min(CODEX_RESET_CREDITS_MAX, n) if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
    used = _pulse_number(used_pct)
    total = (1 + count) * 100
    iso = [e[1] for e in expires]
    return {
        "cycle_used_pct": used,
        "cycle_remaining_pct": None if used is None else round(max(0.0, 100.0 - used), 1),
        "reset_credits_count": count,
        "reset_credits_expires": iso,
        "next_credit_expires": iso[0] if iso else None,
        "effective_total_pct": total,
        "effective_used_pct": None if used is None else round(used / (1 + count), 1),
        "effective_remaining_pct": None if used is None else round(max(0.0, total - used), 1),
    }


def quota_cache_path(quota_dir: Path, app: str) -> Path:
    """The one cache file collect_pools reads for an app: the v1 file, else the legacy name if the app has one."""
    path = quota_dir / f"{app}.v1.json"
    if app in ("claude", "codex") and not path.is_file():
        return quota_dir / f"{app}.json"
    return path


def collect_pools(quota_dir: Path = QUOTA_DIR, *, allow_bg_refresh: bool = True, force_agy: bool = False, probe_jev: bool = True) -> List[Dict[str, Any]]:
    from system_tiles import quota_display

    pools: List[Dict[str, Any]] = []
    claude_path = quota_cache_path(quota_dir, "claude")
    claude = _read_json(claude_path)
    if claude and isinstance(claude.get("accounts"), dict):
        c_uid, c_writer = _cache_attribution(claude, claude_path)
        labels = {"claude-primary": "Claude Primary", "claude-backup": "Claude Backup"}
        for key, acc in claude["accounts"].items():
            if isinstance(acc, dict):
                label = labels.get(key, str(acc.get("label") or "Claude"))
                used = acc.get("used_pct")
                taken = acc.get("taken_at") or claude.get("taken_at")
                age_s, is_stale = _freshness(taken, max_age_sec=STEWARD_POOL_STALE_AFTER_SEC)
                is_stale = is_stale or claude.get("stale") is True or claude.get("auth_state", "ok") != "ok"
                headline = quota_window(acc)
                five = quota_window(acc, fraction="five_hour_remaining_fraction", used="five_hour_pct",
                                    reset="five_hour_end", limit="five_hour_limit_reached")
                pools.append({
                    "auth_state": claude.get("auth_state", "unknown"),
                    "id": key,
                    "pool": str(acc.get("pool") or key),
                    "provider": "anthropic",
                    "pool_kind": "agent_quota",
                    "label": label,
                    "used_pct": _pulse_number(used),
                    "remaining_fraction": headline["remaining_fraction"],
                    "limit_reached": headline["limit_reached"],
                    "five_hour_used_pct": _pulse_number(acc.get("five_hour_pct")),
                    "five_hour_remaining_fraction": five["remaining_fraction"],
                    "five_hour_limit_reached": five["limit_reached"],
                    "quota_windows": {**({"weekly": headline} if acc.get("headline_window") != "5h" else {}), "5h": five},
                    "window_end": acc.get("window_end"),
                    "cooldown": acc.get("cooldown") is True,
                    "cooldown_until": _pulse_timestamp(acc.get("cooldown_until")),
                    "taken_at": taken,
                    "age_sec": age_s,
                    "stale": is_stale,
                    "source_uid": c_uid,
                    "producer": c_writer,
                    "cache_writer": c_writer,
                    "note": "signed out" if claude.get("auth_state") == "signed_out" else "stale cache" if is_stale else "",
                })

    codex_path = quota_cache_path(quota_dir, "codex")
    codex = _read_json(codex_path)
    if codex:
        cx_uid, cx_writer = _cache_attribution(codex, codex_path)
        used = codex.get("used_pct")
        credit = codex_credit_fields(used, codex.get("reset_credits"))
        taken = codex.get("taken_at")
        age_s, is_stale = _freshness(taken, max_age_sec=STEWARD_POOL_STALE_AFTER_SEC)
        is_stale = is_stale or codex.get("stale") is True or codex.get("auth_state", "ok") != "ok"
        n_rc = credit["reset_credits_count"]
        note_parts = [f"{n_rc} reset credit{'s' if n_rc != 1 else ''} available"] if n_rc else []
        if codex.get("auth_state") == "signed_out":
            note_parts.append("signed out")
        if is_stale:
            note_parts.append("stale cache")
        headline = quota_window(codex)
        windows = {}
        for name in ("primary", "secondary"):
            window = codex.get(name)
            if isinstance(window, dict):
                key = {300: "5h", 10080: "weekly"}.get(window.get("window_minutes"), name)
                windows[key] = quota_window(window)
        pools.append({
            "id": "codex",
            "auth_state": codex.get("auth_state", "unknown"),
            "pool": str(codex.get("pool") or "codex"),
            "provider": "openai",
            "pool_kind": "agent_quota",
            "label": "Codex",
            "used_pct": _pulse_number(used),
            "remaining_fraction": headline["remaining_fraction"],
            "limit_reached": headline["limit_reached"],
            "quota_windows": windows or {"weekly": headline},
            "window_end": codex.get("window_end"),
            "taken_at": taken,
            "age_sec": age_s,
            "stale": is_stale,
            "source_uid": cx_uid,
            "producer": cx_writer,
            "cache_writer": cx_writer,
            "note": " · ".join(note_parts),
            **credit,
        })

    # Antigravity (pinned agy binary usage --json, cached in antigravity.v1.json)
    agy_path = quota_cache_path(quota_dir, "antigravity")
    agy = _read_json(agy_path)
    if allow_bg_refresh and quota_dir == QUOTA_DIR:
        _maybe_refresh_antigravity_async(quota_dir, agy.get("taken_at") if agy else None, force=force_agy)
    if agy and agy.get("groups") and isinstance(agy["groups"], dict):
        a_uid, a_writer = _cache_attribution(agy, agy_path)
        taken = agy.get("taken_at")
        age_s, is_stale = _freshness(taken)
        is_stale = is_stale or agy.get("auth_state", "ok") != "ok"
        for key, g in agy["groups"].items():
            if not isinstance(g, dict) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,49}", key):
                continue
            windows = {}
            for prefix, name in (("weekly", "weekly"), ("five_hour", "5h")):
                used = f"{prefix}_used_pct"
                # Older agy caches rounded sub-percent headroom to 100%.
                windows[name] = quota_window(g, fraction=f"{prefix}_remaining_fraction",
                                             used=used if g.get(used) != 100 else "",
                                             reset=f"{prefix}_reset", limit=f"{prefix}_limit_reached")
            weekly, five = windows["weekly"], windows["5h"]
            wr, hr = weekly["remaining_fraction"], five["remaining_fraction"]
            note_parts: List[str] = []
            if hr is not None or five["limit_reached"]:
                note_parts.append(f"5h {quota_display(hr, limit_reached=five['limit_reached'])['used']}")
            if is_stale:
                note_parts.append("stale cache")
            pools.append({
                "id": f"antigravity-{key}",
                "pool": f"antigravity-{key}",
                "provider": "google",
                "pool_kind": "agent_quota",
                "label": g.get("label") or f"Antigravity · {key}",
                "auth_state": agy.get("auth_state", "ok"),
                "used_pct": None if wr is None else 100 - wr * 100,
                "remaining_fraction": wr,
                "limit_reached": weekly["limit_reached"],
                "five_hour_used_pct": None if hr is None else 100 - hr * 100,
                "five_hour_remaining_fraction": hr,
                "five_hour_limit_reached": five["limit_reached"],
                "quota_windows": windows,
                "window_end": g.get("weekly_reset"),
                "five_hour_reset": g.get("five_hour_reset"),
                "taken_at": taken,
                "age_sec": age_s,
                "stale": is_stale,
                "source_uid": a_uid,
                "producer": a_writer,
                "cache_writer": a_writer,
                "note": " · ".join(note_parts),
            })
    elif _RT_CFG.get("agy_bin") or PINNED_AGY_BIN.is_file():
        pools.append({
            "id": "antigravity",
            "pool": "antigravity",
            "provider": "google",
            "auth_state": (agy or {}).get("auth_state", "unknown"),
            "pool_kind": "agent_quota",
            "label": "Antigravity (Gemini 4 Neon)",
            "used_pct": None,
            "window_end": None,
            "taken_at": None,
            "age_sec": None,
            "stale": True,
            "source_uid": None,
            "producer": "none",
            "cache_writer": "none",
            "note": "No cached agy usage reading yet",
        })

    # Jev broker monthly spend
    jev_bin = shutil.which("jev") or str(Path.home() / ".local/bin/jev")
    if probe_jev and Path(jev_bin).is_file():
        try:
            proc = subprocess.run([jev_bin, "status", "--json"], capture_output=True, text=True, timeout=4, env=_clean_env())
            if proc.returncode == 0:
                js = json.loads(proc.stdout or "{}")
                sp = js.get("spend") or {}
                used_usd = (float(sp.get("settled_nusd") or 0) + float(sp.get("unresolved_nusd") or 0)) / 1e9
                cap_usd = float(sp.get("cap_nusd") or 50e9) / 1e9
                pct = round((used_usd / cap_usd) * 100, 2) if cap_usd > 0 else 0.0
                pools.append({
                    "id": "jev",
                    "pool": "jev",
                    "provider": "typesafe",
                    "pool_kind": "spend_cap",
                    "label": "Jev (System One)",
                    "used_pct": pct,
                    "window_end": None,
                    "taken_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "note": f"${used_usd:.3f} / ${cap_usd:.0f} this month · {js.get('status', 'unknown')}",
                })
        except Exception:
            pass
    return pools


# D248: Pulse rows (and forwarded biz.* labels) cover EVERY configured workspace, so System -> Fleet never
# hides a working team. `pulse: true` survives only as a priority hint: an offline orchestrator is crit
# (not warn) for those teams, and they lead their tier when Pulse rows are ordered.
_FLEET_TEAMS = tuple(ws["id"] for ws in _STEER_CFG["workspaces"])
_PULSE_TEAMS = tuple(ws["id"] for ws in _STEER_CFG["workspaces"] if ws.get("pulse"))
_PULSE_TEXT_LIMITS = {"outcome_line": 80, "outcome_counts": 40, "shipped_today": 40}
# The card grammar as a row may store it: ASCII letters in either case, no padding, nothing else.
_STORED_CARD_CODE = re.compile(r"[A-Za-z]{1,3}[1-9][0-9]{0,4}")


def _stored_card_code(stored: Any) -> Optional[str]:
    """The one reading of a stored card code that a link or an action may be built from: the RAW value is
    checked against the ASCII card grammar and only then uppercased. None for anything else.

    desk_d finds a card by comparing codes through SQLite's UPPER(), which maps ASCII letters only and trims
    nothing. So "a1" is the card "A1" (a legacy twin of another workspace's "A1"), but a padded " a1" or a
    non-ASCII look-alike is another row: trimming or Unicode-uppercasing it would put one card's subject on a
    link that opens a different card. Every code this module hands a client goes through here
    (shared/steer_core.js storedCardCode is the same rule on the clients)."""
    return stored.upper() if isinstance(stored, str) and _STORED_CARD_CODE.fullmatch(stored) else None


_PULSE_SUBJECT_LIMIT = 80  # the blocking card's subject on a Pulse row; the pill clips it further to fit
# A subject is screened whole (_pulse_text) before it is clipped, so it is never cut first: one longer than this is
# left out altogether, and the row keeps its code.
_PULSE_SUBJECT_SOURCE_MAX = 400
_PULSE_PRIVATE_TEXT = re.compile(
    r"[/\\%<>]|\b(?:token|secret|credential)s?\s*[:=]|\b[A-Za-z0-9_-]{24,}\b"
    r"|\b[A-Za-z]:[A-Za-z0-9_.-]|\$[A-Za-z_{]",
    re.IGNORECASE,
)
_PULSE_TZ = ZoneInfo("America/Los_Angeles")
_PULSE_REPO = Path(__file__).resolve().parents[2]
_SPINNING_SECONDS = 90 * 60
_STALLED_SECONDS = 60 * 60


def _pulse_text(value: Any, limit: int) -> Optional[str]:
    if not isinstance(value, str):
        return None
    # Check the full value before clipping. Drop paths and credential-like values wholesale.
    clean = " ".join(value.split())
    if (credential_like(clean) or _PULSE_PRIVATE_TEXT.search(clean)
            or any(not c.isprintable() for c in clean)):
        return None
    return clean[:limit].rstrip() or None


def _pulse_number(value: Any) -> Optional[float]:
    if type(value) not in (int, float, str):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _pulse_timestamp(value: Any) -> Optional[float]:
    number = _pulse_number(value)
    if number is None and isinstance(value, str):
        try:
            timestamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            if timestamp.tzinfo is not None:
                number = timestamp.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return number if number is not None and number > 0 else None


def _pulse_labels(owner: str, raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    # The existing gate forwards only owner-prefixed keys.
    def read(key: str) -> Any:
        return raw.get(f"biz.{key}", raw.get(f"{owner}.{key}"))

    labels: Dict[str, Any] = {}
    ready = read("queue_ready")
    if isinstance(ready, str) and re.fullmatch(r"[0-9]{1,15}", ready):
        ready = int(ready)
    if type(ready) is int and 0 <= ready < 10**15:
        labels["biz.queue_ready"] = ready
    progress = _pulse_number(read("progress_ts"))
    if progress is not None and progress > 0:
        labels["biz.progress_ts"] = progress
    for key, limit in _PULSE_TEXT_LIMITS.items():
        value = _pulse_text(read(key), limit)
        if value:
            labels[f"biz.{key}"] = value
    return labels


def _fleet_state_since(terminal: Dict[str, Any]) -> Dict[str, Any]:
    """Since when the role has held its current state, for every team (HS202 / D184 idle recency).

    Both timestamps are epoch seconds. Only forward timestamps reported by Herdr.
    """
    fields = {}
    status_ms = _pulse_number(terminal.get("status_ms"))
    if status_ms is not None and status_ms > 0:
        fields["state_since_ts"] = status_ms / 1000
    working_start = _pulse_timestamp(terminal.get("working_started_at"))
    if working_start is not None:
        fields["working_started_at"] = working_start
    return fields


def _fleet_pulse_fields(owner: str, terminal: Dict[str, Any]) -> Dict[str, Any]:
    fields = _fleet_state_since(terminal)
    status = terminal.get("status")
    model = _pulse_text(terminal.get("model"), focus_state.FOCUS_MODEL_MAX)
    if not model and isinstance(status, dict):
        model = _pulse_text(status.get("model"), focus_state.FOCUS_MODEL_MAX)
    if model:
        fields["model"] = model
    if owner in _FLEET_TEAMS:
        labels = _pulse_labels(owner, terminal.get("labels"))
        if labels:
            fields["labels"] = labels
    return fields


def _launch_model(detail: Dict[str, Any]) -> Dict[str, str]:
    """The `model` and `effort` named on a terminal's launch argv; each key only when argv names one."""
    runtime, model = steer_config.hc_model_identity(detail)
    effort = steer_config.hc_launch_effort(detail, runtime)[0]
    return {k: v for k, v in (("model", model), ("effort", effort)) if v}


def _pulse_cards(db_path: Optional[Path], cutoff: float,
                 owners: Optional[tuple] = None) -> Optional[List[tuple]]:
    """Today's cards for `owners` (default: every configured workspace). None when the DB is unreadable.

    Open Decision (question / approval) and Action cards are always returned, whatever their age: they are what
    a team is waiting on the operator for. Column 10 is 1 for a Living Alert (its own primitive, never a blocker);
    the last is 1 for an Action the operator saved for later (parked_action:<CODE>, read through
    code_meta_key_sql like Later does), which lives in Later and is not waiting on them. The owner filter is
    built from one bound placeholder per owner, so any number of workspaces works; zero owners needs no query.
    """
    if db_path is None:
        return None
    team_ids = tuple(_FLEET_TEAMS if owners is None else owners)
    if not team_ids:
        return []
    marks = ", ".join("?" for _ in team_ids)
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(items)")}
            is_alert = "alert_meta_json IS NOT NULL" if "alert_meta_json" in columns else "0"
            has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
            is_parked = (f"kind = 'action' AND EXISTS (SELECT 1 FROM meta m WHERE m.key = "
                         f"{code_meta_key_sql('parked_action:')})" if has_meta else "0")
            return conn.execute(
                f"""
                SELECT owner, code, status, kind, created_at, resolved_at, expires_at, snoozed_until,
                       CASE WHEN status = 'open' AND kind IN ('question', 'approval', 'action')
                                 AND LENGTH(subject) <= {_PULSE_SUBJECT_SOURCE_MAX:d} THEN subject END,
                       {is_alert}, {is_parked}
                FROM items
                WHERE owner IN ({marks}) AND (
                    (status = 'open' AND kind IN ('question', 'approval', 'action'))
                    OR julianday(created_at) >= julianday(?, 'unixepoch')
                    OR julianday(resolved_at) >= julianday(?, 'unixepoch')
                )
                ORDER BY CASE urgency WHEN 'urgent' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END, id
                """, (*team_ids, cutoff, cutoff),
            ).fetchall()
    except (sqlite3.Error, OSError, ValueError):
        return None


def _pulse_git(repo_path: Path, cutoff: dt.datetime, now: float) -> Optional[List[tuple]]:
    try:
        result = subprocess.run(
            ["git", "--no-pager", "log", f"--since-as-filter={cutoff.isoformat()}",
             "--format=%ct%x1f%s", "refs/heads/main", "--"],
            cwd=repo_path, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, errors="replace", timeout=2,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"},
            check=True,
        )
        commits = []
        for line in result.stdout.splitlines():
            stamp, sep, subject = line.partition("\x1f")
            if not sep or not stamp.isascii() or not stamp.isdigit():
                return None
            ts = int(stamp)
            if cutoff.timestamp() <= ts <= now:
                commits.append((ts, _pulse_text(subject, 80)))
        return sorted(commits, key=lambda commit: commit[0], reverse=True)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


# HS86 (D108): a role whose agent exited or was OOM-killed leaves its pane at a bare shell. The pane still
# reports "running", so Steer used to call a dead fleet ready. A shell foreground is never a live agent.
# Issue #4: every System alert belongs to exactly one job. Fleet = "what are my agents doing, who needs
# me"; Machine = "is my box (and Steer's own service) healthy". Additive to alerts / alert_levels.
SCOPE_FLEET = "fleet"
SCOPE_MACHINE = "machine"
ALERT_SCOPES = (SCOPE_FLEET, SCOPE_MACHINE)


def max_alert_level(levels: Any) -> str:
    """"crit" > "warn" > "ok" over an iterable of alert levels (unknown values count as "warn")."""
    out = "ok"
    for level in levels:
        if level == "crit":
            return "crit"
        out = "warn"
    return out


def apply_alert_scopes(snap: Dict[str, Any], scopes: List[str]) -> Dict[str, Any]:
    """Attach alert_scopes, level_fleet and level_machine next to alerts / alert_levels (in place)."""
    levels = list(snap.get("alert_levels") or [])
    clean = [s if s in ALERT_SCOPES else SCOPE_MACHINE for s in scopes]
    if len(clean) != len(levels):
        raise ValueError("alert_scopes must be parallel to alert_levels")
    snap["alert_scopes"] = clean
    snap["level_fleet"] = max_alert_level(lv for lv, sc in zip(levels, clean) if sc == SCOPE_FLEET)
    snap["level_machine"] = max_alert_level(lv for lv, sc in zip(levels, clean) if sc == SCOPE_MACHINE)
    return snap


SHELL_APPS = frozenset({"bash", "sh", "zsh", "dash", "fish", "ksh"})
DOWN_STATES = frozenset({"shell", "offline"})


def _app_is_shell(app: Any) -> bool:
    raw = str(app or "").strip().lower()
    return raw.rsplit("/", 1)[-1].lstrip("-") in SHELL_APPS if raw else False


def normalize_role_state(state: Any, app: Any) -> str:
    """Retain the legacy shell-app mapping for gate and fleet rows."""
    st = str(state or "unknown")
    if _app_is_shell(app) and st.lower() != "offline":
        return "shell"
    return st


def normalize_fleet(fleet: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Copy-on-change pass that maps bare-shell panes to state "shell"; idempotent."""
    out: List[Dict[str, Any]] = []
    for agent in fleet:
        st = normalize_role_state(agent.get("state"), agent.get("app"))
        out.append(agent if st == agent.get("state") else {**agent, "state": st})
    return out


def _is_orchestrator(agent: Dict[str, Any], owner: str) -> bool:
    """The team's orchestrator. For a configured workspace that is its `orchestrator`, by exact name and nothing else:
    another terminal (an idle leftover named <owner>-orchestrator, which format_role_display marks role_kind
    orchestrator, or a task lane such as <owner>-orchestrator-runner) never stands in for it. Only an unconfigured
    owner falls back to <owner>-orchestrator or a row whose role_kind says so."""
    name = str(agent.get("name") or "")
    if owner in _WORKSPACES_BY_ID:
        return name == _gate_orchestrator(owner)
    return name == f"{owner}-orchestrator" or agent.get("role_kind") == "orchestrator"


# States that prove a role's agent is running: hc's own OSC 7501 statuses (HC_AGENT_STATUSES), plus gate-prompt's
# "waiting". Only one of these resolves a down alert; unknown, missing or unrecognized states never do.
LIVE_ROLE_STATES = frozenset({"idle", "working", "done", "blocked", "error", "waiting"})


def down_word(state: Any) -> Optional[str]:
    """How a role is down, or None: a bare shell, a finished terminal (hc's own word, which gate-prompt passes
    through as agent_status), or offline (no live terminal answered). "unknown" is never down."""
    st = str(state or "").lower()
    if st == "shell":
        return "bare shell"
    return "finished" if st in HC_FINISHED_STATES else ("offline" if st == "offline" else None)


def team_health(fleet: List[Dict[str, Any]], owner: str) -> Dict[str, Any]:
    """Orchestrator liveness and standing-role counts, including task lanes with a verified local shell."""
    agents = [a for a in normalize_fleet(fleet) if a.get("owner") == owner]
    orchs = [a for a in agents if _is_orchestrator(a, owner)]
    orch_states = [str(a.get("state") or "").lower() for a in orchs]
    down = bool(orchs) and all(down_word(st) for st in orch_states)
    orch_state = None
    if down:
        orch_state = ("shell" if "shell" in orch_states
                      else "finished" if any(down_word(st) == "finished" for st in orch_states) else "offline")
    standing = [a for a in agents if a.get("role_kind") != "task"]
    return {
        "orchestrator_down": down,
        "orchestrator_state": orch_state,
        "shell_count": sum(str(a.get("state")).lower() == "shell" and
                           (a.get("role_kind") != "task" or a.get("shell_verified") is True) for a in agents),
        "offline_count": sum(str(a.get("state")).lower() == "offline" for a in standing),
        "unverified_count": sum(str(a.get("state") or "unknown").lower() == "unknown" for a in standing),
        "orchestrator_unverified": bool(orchs) and not down and all(down_word(st) or st in ("unknown", "")
                                                                    for st in orch_states),
    }


def standing_roles_down(fleet: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Standing roles that are down, one row each: a team's orchestrator (all its terminals down) and every
    configured rescuer (runtime.rescuers) at a bare shell, finished or offline. Both are picked by owner and exact
    name together: a team's configured orchestrator, and a rescuer only on the local owner hc gives that terminal
    (_rescuer_ids), so another business's row that shares a rescuer's name never counts. Never a name prefix or
    keyword. Lanes are never listed: a lane that finished its work is done, not down. Rows carry owner, name, kind,
    word, who (business and role) and the alert line."""
    fleet = normalize_fleet(fleet)
    rescuers = _rescuer_ids()
    out: List[Dict[str, str]] = []
    for own in dict.fromkeys(a.get("owner") for a in fleet if a.get("owner")):
        label = TEAM_LABELS.get(own, _humanize_slug(own))
        health = team_health(fleet, own)
        if health["orchestrator_down"]:
            orch = next(a for a in fleet if a.get("owner") == own and _is_orchestrator(a, own)
                        and down_word(a.get("state")))
            word = {"shell": "bare shell"}.get(health["orchestrator_state"], health["orchestrator_state"])
            out.append({"owner": own, "name": str(orch.get("name") or ""), "kind": "orchestrator", "word": word,
                        "who": f"{label} orchestrator", "text": f"{label} orchestrator down ({word})"})
        for a in fleet:
            word = down_word(a.get("state"))
            if (a.get("owner") == own and word and (own, a.get("name")) in rescuers
                    and not _is_orchestrator(a, own)):
                role = a.get("display_label") or format_role_display(str(a["name"]), own)[0]
                out.append({"owner": own, "name": str(a["name"]), "kind": "rescuer", "word": word,
                            "who": f"{label} {role}", "text": f"{label} {role} down ({word})"})
    return out


def fleet_health_alerts(fleet: List[Dict[str, Any]]) -> List[tuple[str, str]]:
    """(level, text) System alerts for dead orchestrators and bare-shell roles, orchestrator alerts first.

    A bare-shell or finished orchestrator is always crit. An offline orchestrator is crit for Pulse teams (always
    staffed) and warn for the orchestrator-only businesses, whose gate probe can legitimately miss. A down
    configured rescuer is warn. A finished lane raises nothing.
    """
    owners: List[str] = []
    for agent in fleet:
        own = agent.get("owner")
        if own and own not in owners:
            owners.append(own)
    orch_alerts: List[tuple[str, str]] = []
    shell_alerts: List[tuple[str, str]] = []
    down = standing_roles_down(fleet)
    for own in owners:
        label = TEAM_LABELS.get(own, _humanize_slug(own))
        health = team_health(fleet, own)
        others = health["shell_count"]
        rescuers_down = [r for r in down if r["owner"] == own and r["kind"] == "rescuer"]
        others -= sum(r["word"] == "bare shell" for r in rescuers_down)
        if health["orchestrator_down"]:
            if health["orchestrator_state"] == "finished":
                orch_alerts.append(("crit", f"{label} orchestrator down (finished)"))
            elif health["orchestrator_state"] == "shell":
                orch = next((a for a in normalize_fleet(fleet) if a.get("owner") == own and _is_orchestrator(a, own)
                             and a.get("state") == "shell"), {})
                import herdr_recovery
                fix = herdr_recovery.fix_line(str(orch.get("name") or ""))
                orch_alerts.append(("crit", f"{label} orchestrator down (bare shell). Fix: {fix}"))
                others -= 1
            else:
                orch_alerts.append(("crit" if own in _PULSE_TEAMS else "warn", f"{label} orchestrator offline"))
        elif health["orchestrator_unverified"]:
            orch_alerts.append(("warn", f"{label} orchestrator unverified"))
        orch_alerts.extend(("warn", r["text"]) for r in rescuers_down)
        if others > 0:
            shell_alerts.append(("warn", f"{label}: {others} role{'s' if others != 1 else ''} at bare shell"))
    return orch_alerts + shell_alerts


# ---- The five team states (docs/DESIGN.md "Team status"): one derivation for Pulse, Teams and both clients.
# First match wins, and that order is also the sort order (worst first). A team nobody has observed has no
# status at all (None): silence is never read as quiet or down.
TEAM_STATUSES = ("waiting_on_you", "down", "stalled", "working", "quiet")
TEAM_WAITING_CARDS_MAX = 8
# When each team's roles last answered a probe (epoch seconds), kept for the life of the process: an unobserved
# team shows how long ago it was last seen.
_TEAM_SEEN: Dict[str, float] = {}


def team_waiting_cards(card_rows: Optional[List[tuple]], owner: str, now: float) -> tuple[int, List[Dict[str, Any]]]:
    """(count, first cards) of what `owner` is waiting on the operator for: every open Decision or Action card,
    read from the desk itself (never a field an agent has to fill). A snoozed card still waits, so it stays
    listed (marked snoozed) and raises nothing new; an expired card, a Living Alert and an Action the operator
    saved for later (it lives in Later) are not blockers."""
    count = 0
    cards: List[Dict[str, Any]] = []
    for row in card_rows or []:
        card_owner, code, status, kind, _created, _closed, expires, snoozed_until, subject, is_alert, is_parked = row
        expiry = _pulse_timestamp(expires)
        if (card_owner != owner or status != "open" or kind not in ("question", "approval", "action") or is_alert
                or is_parked or (expiry is not None and expiry <= now)):
            continue
        count += 1
        listed = _stored_card_code(code)
        if listed is None or len(cards) >= TEAM_WAITING_CARDS_MAX:
            continue
        card: Dict[str, Any] = {"code": listed, "kind": "action" if kind == "action" else "decision",
                                "subject": _pulse_text(subject, _PULSE_SUBJECT_LIMIT)}
        wake = _pulse_timestamp(snoozed_until)
        if wake is not None and wake > now:
            card["snoozed"] = True
        cards.append(card)
    return count, cards


def with_team_waiting(row: Dict[str, Any], card_rows: Optional[List[tuple]], now: float) -> Dict[str, Any]:
    """A copy of one Pulse row with its open cards re-read: Pulse is cached for a few seconds, and an answered card
    must release "waiting on you" on the very next snapshot. The state under the cards is `fleet_status`."""
    count, cards = team_waiting_cards(card_rows, str(row.get("owner") or ""), now)
    return {**row, "waiting_count": count, "waiting_cards": cards,
            "status": "waiting_on_you" if count else row.get("fleet_status")}


def team_status(*, waiting: int, observed: bool, down: bool, stalled: bool, working: int) -> Optional[str]:
    """One team's state: waiting on you (any open Decision or Action card), then down, stalled, working, quiet.

    Open cards come from the desk, so they hold whether or not the fleet answered. Every other state needs an
    observation: with none, the answer is None and the clients show a dash with the last-seen age."""
    if waiting > 0:
        return "waiting_on_you"
    if not observed:
        return None
    if down:
        return "down"
    if stalled:
        return "stalled"
    return "working" if working > 0 else "quiet"


def collect_business_pulse(
    fleet: List[Dict[str, Any]], pools: List[Dict[str, Any]], db_path: Optional[Path],
    *, repo_path: Path = _PULSE_REPO, now_ts: Optional[float] = None,
) -> List[Dict[str, Any]]:
    fleet = normalize_fleet(fleet)
    now = time.time() if now_ts is None else now_ts
    midnight = dt.datetime.fromtimestamp(now, _PULSE_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    day_start = midnight.timestamp()
    cutoff = min(day_start, now - _SPINNING_SECONDS)
    card_rows = _pulse_cards(db_path, cutoff)
    git_rows = _pulse_git(repo_path, dt.datetime.fromtimestamp(cutoff, _PULSE_TZ), now)

    quota_blocked = False
    for pool in pools:
        if pool.get("id") != "claude-primary" or pool.get("stale"):
            continue
        reset = _pulse_timestamp(pool.get("window_end"))
        cooldown = _pulse_timestamp(pool.get("cooldown_until"))
        used = _pulse_number(pool.get("used_pct"))
        if ((cooldown is not None and cooldown > now)
                or (cooldown is None and pool.get("cooldown") is True)
                or (used is not None and used >= 100 and (reset is None or reset > now))):
            quota_blocked = True
            break

    pulse = []
    for owner in _FLEET_TEAMS:
        agents = [agent for agent in fleet if agent.get("owner") == owner]
        working = [agent for agent in agents if agent.get("state") in ("working", "running")]
        starts = [
            ts for agent in working
            if (ts := _pulse_timestamp(agent.get("state_since_ts"))
                or _pulse_timestamp(agent.get("working_started_at"))) is not None and ts <= now
        ]
        oldest = min(starts, default=None)
        # Prefer the orchestrator's team-wide labels, then use role name to resolve ties.
        labels: Dict[str, Any] = {}
        progress_ts = None
        for agent in sorted(agents, key=lambda a: (a.get("name") != f"{owner}-orchestrator", a.get("name", ""))):
            meta = _pulse_labels(owner, agent.get("labels"))
            progress = meta.pop("biz.progress_ts", None)
            if progress is not None and progress <= now:
                progress_ts = max(progress_ts or 0, progress)
            for key, value in meta.items():
                labels.setdefault(key, value)
        ready = labels.get("biz.queue_ready")

        opened = resolved = open_cards = 0
        blocking_code = blocking_subject = None
        waiting_count, waiting_cards = team_waiting_cards(card_rows, owner, now)
        latest_card_ts = 0
        for card_owner, code, status, kind, created, closed, expires, snoozed_until, subject, *_flags in card_rows or []:
            if card_owner != owner:
                continue
            expiry = _pulse_timestamp(expires)
            # A card snoozed by the operator raises no pill or nudge until it wakes. desk_d stores
            # snoozed_until as UTC "%Y-%m-%dT%H:%M:%SZ" and treats snoozed_until <= now as awake.
            wake = _pulse_timestamp(snoozed_until)
            snoozed = wake is not None and wake > now
            if (status == "open" and kind in ("question", "approval") and not snoozed
                    and (expiry is None or expiry > now)):
                open_cards += 1
                # A legacy card's code can be stored in another spelling ("a1"): _stored_card_code reads it.
                card_code = _stored_card_code(code)
                if blocking_code is None and card_code is not None:
                    # The subject is that same card's, so the pill can say what is waiting, not only that
                    # something is. A subject _pulse_text will not pass leaves the pill with the code alone.
                    blocking_code, blocking_subject = card_code, _pulse_text(subject, _PULSE_SUBJECT_LIMIT)
            created_ts = _pulse_timestamp(created) or 0
            closed_ts = _pulse_timestamp(closed) or 0
            opened += day_start <= created_ts <= now
            resolved += day_start <= closed_ts <= now
            latest_card_ts = max([latest_card_ts] + [ts for ts in (created_ts, closed_ts) if ts <= now])

        commits = (git_rows or []) if owner == LOCAL_OWNER else []
        today = [commit for commit in commits if commit[0] >= day_start]
        latest_win_ts, headline = today[0] if today else (None, None)
        if today and not headline:
            headline = "Commit landed"
        if len(today) > 1:
            headline += f" (+{len(today) - 1} more)"
        latest_transition = max(progress_ts or 0, latest_card_ts, commits[0][0] if commits else 0)
        transitions_known = card_rows is not None and (owner != LOCAL_OWNER or git_rows is not None)
        work_transitions_known = transitions_known and (owner == LOCAL_OWNER or progress_ts is not None)
        idle_starts = [
            ts for agent in agents
            if agent.get("state") in ("idle", "done", "blocked")
            and (ts := _pulse_timestamp(agent.get("state_since_ts"))) is not None and ts <= now
        ]
        all_idle = bool(agents) and all(a.get("state") in ("idle", "done", "blocked") for a in agents)
        idle_evidence = None
        if all_idle:
            idle_evidence = max(idle_starts) if len(idle_starts) == len(agents) else progress_ts
        # HS77 (D100): a team that is actively working shows its momentum (or that it is spinning);
        # an open card only reads as "waiting on you" while nobody on the team is working.
        # open_cards and blocking_code stay on the row either way.
        # HS86 (D108): a dead orchestrator (bare shell or offline) outranks every other signal.
        health = team_health(agents, owner)
        # A live role is stalled when it is working with no progress past the deadline, when it is blocked or
        # in error, or when the team sits idle on a ready queue. Stalled never needs a published queue count:
        # most teams publish none, and that gate kept the state from ever firing.
        spinning = bool(working) and (oldest is not None and oldest <= now - _SPINNING_SECONDS
                                      and work_transitions_known and latest_transition < now - _SPINNING_SECONDS)
        held_up = sum(a.get("state") in ("blocked", "error") for a in agents)
        idle_on_queue = (ready is not None and ready > 0 and transitions_known and idle_evidence is not None
                         and max(idle_evidence, latest_transition) <= now - _STALLED_SECONDS)
        if health["orchestrator_down"]:
            state = "down"
        elif working:
            state = "spinning" if spinning else "moving"
        elif open_cards:
            state = "waiting_on_you"
        elif quota_blocked and (owner in _PULSE_TEAMS or (ready is not None and ready > 0)):
            # A blocked pool only reads as "quota" for a team with work it cannot start: a priority
            # team, or one reporting ready work. Idle teams with nothing queued stay calm.
            state = "quota"
        elif idle_on_queue or held_up:
            state = "stalled"
        elif card_rows is not None and (ready == 0 or (today and ready is None)):
            state = "caught_up"
        else:
            state = "quiet"
        # The five-word status every surface shows. A role counts as observed once Herdr answered for it
        # ("unknown" is a probe that did not answer); an expected role is any role that is not a task lane.
        observed = any(str(a.get("state") or "unknown").lower() != "unknown" for a in agents)
        if observed:
            _TEAM_SEEN[owner] = now
        role_down = any(a.get("role_kind") != "task" and not _is_orchestrator(a, owner) and down_word(a.get("state"))
                        for a in agents)
        fleet_status = team_status(waiting=0, observed=observed, down=health["orchestrator_down"] or role_down,
                                   stalled=spinning or idle_on_queue or held_up > 0, working=len(working))

        pulse.append({
            "owner": owner, "team_label": TEAM_LABELS.get(owner, _humanize_slug(owner)), "state": state,
            "status": "waiting_on_you" if waiting_count else fleet_status, "fleet_status": fleet_status,
            "roster_count": len(agents), "seen_ts": _TEAM_SEEN.get(owner),
            "waiting_count": waiting_count, "waiting_cards": waiting_cards,
            "active_count": len(working), "blocked_count": sum(a.get("state") == "blocked" for a in agents),
            "oldest_working_ts": oldest, "queue_ready": ready, "progress_ts": progress_ts,
            "quota_blocked": quota_blocked, "open_cards": open_cards, "blocking_code": blocking_code,
            "blocking_subject": blocking_subject,
            "opened_today": opened, "resolved_today": resolved,
            "wins_today": len(today), "latest_win_ts": latest_win_ts, "headline": headline,
            **health,
            **{key: labels.get(f"biz.{key}") for key in _PULSE_TEXT_LIMITS},
        })
    return order_pulse_rows(pulse)


# D248: alerting / active teams lead, then caught-up teams, then quiet ones. Within a tier, priority
# (`pulse: true`) workspaces come first, then workspace config order. Never a filter.
PULSE_ACTIVE_STATES = frozenset({"down", "waiting_on_you", "spinning", "stalled", "moving", "quota"})


def pulse_row_tier(row: Dict[str, Any]) -> int:
    """0 = alerting or active (or an active incident badge), 1 = caught up, 2 = quiet / unknown."""
    if row.get("state") in PULSE_ACTIVE_STATES or row.get("incident"):
        return 0
    return 1 if row.get("state") == "caught_up" else 2


def order_pulse_rows(pulse: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Stable in-place ordering of Pulse rows by tier, then priority hint, then workspace config order."""
    config_rank = {owner: i for i, owner in enumerate(_FLEET_TEAMS)}
    pulse.sort(key=lambda row: (
        pulse_row_tier(row),
        0 if row.get("owner") in _PULSE_TEAMS else 1,
        config_rank.get(row.get("owner"), len(config_rank)),
    ))
    return pulse


INCIDENT_WATCH_DB = Path.home() / ".local/state/incident-watch/state.db"
INCIDENT_WATCH_SCHEMA_VERSION = "2"  # ops/incident-watch/incident_watch.py SCHEMA_VERSION
INCIDENT_WATCH_STALE_AFTER_SEC = 900  # the timer polls every 5 min; >15 min without a finished run is stale
_INCIDENT_BIZ_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")  # incident_watch.py BIZ_RE
_INCIDENT_ISSUE_ID_RE = re.compile(r"^[0-9]{1,20}$")
_INCIDENT_SHORT_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{1,40}$")
_INCIDENT_ISO_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})$")
_INCIDENT_ACTIVE_ISSUES_CAP = 25


def _safe_alert_permalink(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or len(val) > 512 or any(ord(ch) < 32 or ord(ch) == 127 for ch in val) or "\\" in val:
        return None
    parts = urllib.parse.urlsplit(val)
    if parts.scheme not in ("https", "http") or not parts.netloc or parts.username or parts.password:
        return None
    if credential_like(val):
        return None
    return val


def _incident_iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _incident_watch_business(conn: sqlite3.Connection, key: str, now: float) -> Dict[str, Any]:
    """One business, with incident_watch.py `status` semantics (counts, wake windows, uncertain sends, breaker)."""
    def one(sql: str, *args: Any) -> Any:
        return conn.execute(sql, args).fetchone()[0]

    last = conn.execute("SELECT finished_at, ok FROM runs WHERE business = ? ORDER BY id DESC LIMIT 1",
                        (key,)).fetchone()
    finished = _pulse_number(last[0]) if last else None
    age = None if finished is None else max(0, int(now - finished))
    muted_ids = {r[0] for r in conn.execute("SELECT short_id FROM mutes WHERE business = ?", (key,))}
    issue_cols = {r[1] for r in conn.execute("PRAGMA table_info(issues)").fetchall()}
    has_rich_cols = {"issue_id", "user_count", "count", "last_seen", "permalink", "steer_card_code"}.issubset(issue_cols)
    open_counts = {"P0": 0, "P1": 0, "P2": 0}
    active = {"P0": 0, "P1": 0}
    active_issues: List[Dict[str, Any]] = []
    if has_rich_cols:
        rows = conn.execute(
            """
            SELECT issue_id, short_id, severity, status, user_count, count, last_seen, permalink, steer_card_code
            FROM issues
            WHERE business = ? AND status IN ('open', 'unknown')
            ORDER BY CASE severity WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END, last_seen DESC, issue_id DESC
            """,
            (key,),
        ).fetchall()
    else:
        rows = [
            (r[0], r[1], r[2], r[3], 0, 0, "", "", None)
            for r in conn.execute(
                "SELECT issue_id, short_id, severity, status FROM issues WHERE business = ? AND status IN ('open', 'unknown')",
                (key,),
            ).fetchall()
        ]
    for issue_id, short_id, severity, status, user_count, count, last_seen, permalink, steer_card_code in rows:
        if status == "open" and severity in open_counts:
            open_counts[severity] += 1  # incident_watch.py `status` open_issues: status = 'open' only
        # Active = unresolved and unmuted, as incident_watch.py _steer_escalation sees it: an 'unknown' issue
        # (absent from a poll, not proven resolved) still escalates until a lookup or `resolve` marks it
        # 'resolved'. Muted issues never wake or card, so they never raise a Steer alert or badge.
        if severity in active and short_id not in muted_ids:
            active[severity] += 1
            iid = str(issue_id or "").strip()
            sid = str(short_id or "").strip().upper()
            if (
                len(active_issues) < _INCIDENT_ACTIVE_ISSUES_CAP
                and _INCIDENT_ISSUE_ID_RE.fullmatch(iid)
                and _INCIDENT_SHORT_ID_RE.fullmatch(sid)
            ):
                sc = _stored_card_code(steer_card_code)  # the issue's card, by the same one reading
                ls_raw = str(last_seen or "").strip()
                ls = ls_raw if _INCIDENT_ISO_RE.fullmatch(ls_raw) else ""
                try:
                    uc = max(0, int(user_count or 0))
                except (TypeError, ValueError):
                    uc = 0
                try:
                    ev = max(0, int(count or 0))
                except (TypeError, ValueError):
                    ev = 0
                active_issues.append({
                    "business": key,
                    "business_label": TEAM_LABELS.get(key, _humanize_slug(key)),
                    "issue_id": iid,
                    "short_id": sid,
                    "severity_label": "urgent" if severity == "P0" else "watch",
                    "status": str(status),
                    "user_count": uc,
                    "count": ev,
                    "last_seen": ls,
                    "permalink": _safe_alert_permalink(permalink),
                    "steer_card_code": sc,
                })
    breaker = conn.execute("SELECT tripped, reset_at FROM breaker_state WHERE business = ?", (key,)).fetchone()
    reset_at = (_pulse_number(breaker[1]) if breaker else None) or 0.0

    def wakes(window: int) -> int:
        return one("SELECT COUNT(*) FROM wakes WHERE business = ? AND ts > ?"
                   " AND status IN ('pending', 'delivered', 'uncertain')", key, max(now - window, reset_at))

    return {
        "business": key,
        "label": TEAM_LABELS.get(key, key),
        "last_run_at": _incident_iso(finished) if finished is not None else None,
        "last_run_age_sec": age,
        "last_run_ok": bool(last[1]) if last else None,
        "stale": age is None or age > INCIDENT_WATCH_STALE_AFTER_SEC,
        "open_p0": open_counts["P0"],
        "open_p1": open_counts["P1"],
        "open_p2": open_counts["P2"],
        "active_p0": active["P0"],
        "active_p1": active["P1"],
        "active_issues": active_issues,
        "unknown_issues": one("SELECT COUNT(*) FROM issues WHERE business = ? AND status = 'unknown'", key),
        "muted": one("SELECT COUNT(*) FROM mutes WHERE business = ?", key),
        "wakes_1h": wakes(3600),
        "wakes_24h": wakes(86400),
        "uncertain_sends_24h": one(
            "SELECT (SELECT COUNT(*) FROM wakes WHERE business = ? AND status = 'uncertain' AND ts > ?)"
            " + (SELECT COUNT(*) FROM steer_intents WHERE business = ? AND status = 'uncertain' AND ts > ?)",
            key, now - 86400, key, now - 86400),
        "breaker_tripped": bool(breaker and breaker[0]),
    }


def collect_incident_watch(db_path: Optional[Path] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """Read-only summary of the incident-watch ledger (schema v2). Never creates, writes or locks it for long.

    Error strings are fixed phrases: no filesystem path or SQLite message reaches Steer.
    """
    path = Path(INCIDENT_WATCH_DB if db_path is None else db_path)
    now = time.time() if now is None else now
    out: Dict[str, Any] = {"present": False, "ok": True, "error": None, "businesses": [],
                           "active_alerts": [], "last_run_at": None, "last_run_age_sec": None}
    try:
        if not os.path.lexists(path):
            return out
        out["present"] = True
        before = os.lstat(path)
        if not stat.S_ISREG(before.st_mode):
            out.update(ok=False, error="Incident watch state is not a regular file")
            return out
        uri = "file:" + urllib.parse.quote(str(path.absolute())) + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.5)) as conn:
            conn.execute("PRAGMA query_only = ON")
            after = os.lstat(path)
            if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino) or not stat.S_ISREG(after.st_mode):
                out.update(ok=False, error="Incident watch state changed while reading")
                return out
            version = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            if version is None or str(version[0]) != INCIDENT_WATCH_SCHEMA_VERSION:
                out.update(ok=False, error="Incident watch state has an unexpected schema version")
                return out
            keys = sorted({r[0] for r in conn.execute(
                "SELECT business FROM runs UNION SELECT business FROM issues UNION SELECT business FROM breaker_state")
                if isinstance(r[0], str) and _INCIDENT_BIZ_RE.match(r[0])})
            out["businesses"] = [_incident_watch_business(conn, key, now) for key in keys]
            flat_alerts: List[Dict[str, Any]] = []
            for biz_entry in out["businesses"]:
                flat_alerts.extend(biz_entry.get("active_issues") or [])
            flat_alerts.sort(
                key=lambda a: (0 if a.get("severity_label") == "urgent" else 1, a.get("last_seen") or ""),
            )
            # Keep urgent alerts sorted newest-first inside each severity bucket.
            urg = sorted([a for a in flat_alerts if a.get("severity_label") == "urgent"],
                         key=lambda a: (a.get("last_seen") or "", a.get("issue_id") or ""), reverse=True)
            wtc = sorted([a for a in flat_alerts if a.get("severity_label") != "urgent"],
                         key=lambda a: (a.get("last_seen") or "", a.get("issue_id") or ""), reverse=True)
            out["active_alerts"] = (urg + wtc)[:_INCIDENT_ACTIVE_ISSUES_CAP]
            last_any = _pulse_number(conn.execute("SELECT MAX(finished_at) FROM runs").fetchone()[0])
            if last_any is not None:
                out["last_run_at"] = _incident_iso(last_any)
                out["last_run_age_sec"] = max(0, int(now - last_any))
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        out.update(ok=False, error="Incident watch state is unreadable", businesses=[],
                   active_alerts=[], last_run_at=None, last_run_age_sec=None)
    return out


def incident_watch_alerts_scoped(iw: Optional[Dict[str, Any]]) -> List[tuple[str, str, str]]:
    """(level, text, scope) System alerts. Healthy or absent ledgers raise none.

    Issue #4: a business incident is a Fleet job ("who needs me"): urgent alerts are crit, Watch alerts warn, so
    every Fleet dot agrees with Needs you. Everything about the watcher itself (unreadable ledger, breaker,
    failed or stale poll, uncertain sends) is Machine health.
    """
    if not iw or not iw.get("present"):
        return []
    if iw.get("error"):
        return [("warn", str(iw["error"]), SCOPE_MACHINE)]
    alerts: List[tuple[str, str, str]] = []
    for biz in iw.get("businesses") or []:
        label = biz.get("label") or biz.get("business") or "Unknown"
        if biz.get("active_p0"):
            n = biz["active_p0"]
            alerts.append(("crit", f"{label}: {n} urgent alert{'s' if n != 1 else ''}", SCOPE_FLEET))
        if biz.get("active_p1"):
            n = biz["active_p1"]
            alerts.append(("warn", f"{label}: {n} watch alert{'s' if n != 1 else ''}", SCOPE_FLEET))
        if biz.get("breaker_tripped"):
            alerts.append(("warn", f"{label} incident breaker tripped", SCOPE_MACHINE))
        if biz.get("last_run_ok") is False:
            alerts.append(("warn", f"{label} incident watch poll failed", SCOPE_MACHINE))
        if biz.get("stale"):
            age = biz.get("last_run_age_sec")
            alerts.append(("warn", f"{label} incident watch stale ({age // 60}m)" if age is not None
                           else f"{label} incident watch has no finished poll", SCOPE_MACHINE))
        if biz.get("uncertain_sends_24h"):
            n = biz["uncertain_sends_24h"]
            alerts.append(("warn", f"{label} incident watch: {n} uncertain send{'s' if n != 1 else ''}", SCOPE_MACHINE))
    return alerts


def incident_watch_alerts(iw: Optional[Dict[str, Any]]) -> List[tuple[str, str]]:
    """(level, text) System alerts for anomalies only (unscoped view of incident_watch_alerts_scoped)."""
    return [(level, text) for level, text, _scope in incident_watch_alerts_scoped(iw)]


def incident_badge(biz: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Compact Pulse badge data: only an urgent alert, a tripped breaker or a watch alert. None when clear."""
    p0, p1, tripped = biz.get("active_p0") or 0, biz.get("active_p1") or 0, bool(biz.get("breaker_tripped"))
    if not (p0 or p1 or tripped):
        return None
    issues = biz.get("active_issues") or []
    first_code = next((i.get("steer_card_code") for i in issues if i.get("steer_card_code")), None)
    out: Dict[str, Any] = {"p0": p0, "p1": p1, "breaker_tripped": tripped}
    if first_code:
        out["first_steer_code"] = first_code
    return out


def attach_incident_badges(pulse: List[Dict[str, Any]], iw: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_key = {b["business"]: b for b in (iw or {}).get("businesses") or []}
    for row in pulse:
        badge = incident_badge(by_key[row["owner"]]) if row.get("owner") in by_key else None
        if badge:
            row["incident"] = badge
        else:
            row.pop("incident", None)
    return pulse


# Summary apps that put an hc row on the System page. Matches every runtime HC_RUNTIME_FOREGROUNDS can
# verify (D248: `claude-code` and `agy` rows used to be dropped from the local team).

HC_FLEET_APPS = frozenset(LOCAL_APP_ALIASES)
HC_STANDING_KEYWORDS = ("orchestrator", "steward", "security", "keeper")
HC_GET_TIMEOUT_SEC = 2.0
HC_GET_MAX = 12  # bounded: at most this many `hc get` probes per System refresh (2 s each, in parallel)
WAIT_META_BUDGET_SEC = 3.0  # request-wide wall-clock budget for collect_verified_waiting_meta()
GATE_LIST_TIMEOUT_SEC = 4.0  # per-workspace `gate-prompt <ws> --list`, run in parallel across workspaces
GATE_GET_TIMEOUT_SEC = 3.0
GATE_LIST_BUDGET_SEC = 4.0   # refresh-wide wall-clock budget for the `--list` phase
GATE_TOTAL_BUDGET_SEC = 10.0  # refresh-wide wall-clock budget for `--list` + `--get` combined
GATE_LIST_MAX_ROLES = 16  # bounded: roles probed per workspace per refresh (orchestrator always reserved first)
GATE_MAX_WORKERS = 12
_GATE_ROLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_HC_ADDRESS_RE = steer_config.HC_ADDRESS_RE


def _process_name(raw: Any) -> str:
    return str(raw or "").strip().lower().rsplit("/", 1)[-1].lstrip("-")


# Foreground process names that prove each runtime is really running:
# codex -> codex, Antigravity -> its `agy` launcher or `antigravity` binary, Claude Code -> `claude`).
HC_RUNTIME_FOREGROUNDS = ALLOWED_LOCAL_COMMS_BY_APP


def _foreground_runs(app: str, fg_name: str) -> bool:
    """Whether FG_NAME in the foreground proves APP is running, by the rule local delivery applies: a shell never;
    the app's own name always; a version-named build ("2.1.347") for an app with a versioned install folder (Claude's
    native installer); and on a single-user install any other foreground hc reports for a supported app."""
    if is_shell_name(fg_name) or app not in HC_RUNTIME_FOREGROUNDS:
        return False
    if fg_name in HC_RUNTIME_FOREGROUNDS[app] or _RT_CFG.get("single_user"):
        return True
    return app in VERSIONED_LOCAL_AGENT_EXE_ROOTS and bool(VERSIONED_EXE_BASENAME_RE.fullmatch(fg_name))


def _hidden_codex_runs(app: str, name: Optional[str], detail: Dict[str, Any]) -> bool:
    """Whether DETAIL is a Codex that hides its executable, so hc names no foreground. Local delivery's own check
    decides, unchanged: anything it cannot prove (another app, uid, process group, program or a macOS host) is False."""
    if app != "codex" or not _foreground_unreported(detail):
        return False
    transport = HCTransport(single_user=bool(_RT_CFG.get("single_user")))
    return transport._verify_local_term(name, detail, oldest_age_sec=0.0, require_ready=False)[0] is not None


HC_AGENT_STATUSES = frozenset({"idle", "working", "done", "blocked", "error"})  # hc OSC 7501 statuses
HC_FINISHED_STATES = frozenset({"finished", "exited", "dead", "stopped"})  # hc reports live | finished


def _is_idle_shell(argv: List[Any]) -> bool:
    """Require shell argv with no command, script, or stdin script."""
    return bool(argv and _app_is_shell(argv[0]) and all(
        isinstance(arg, str) and (arg in {"--login", "--noprofile", "--norc", "--no-config"}
                                 or re.fullmatch(r"[-+][filmr]+", arg))
        for arg in argv[1:]
    ))


def _hc_get_foreground(
    hc_bin: str,
    address: Any,
    name: Optional[str],
    env: Dict[str, str],
    *,
    standing: bool = False,
    timeout: Optional[float] = None,
    timed_out_ev: Optional[threading.Event] = None,
) -> tuple[str, str, Dict[str, Any]]:
    """Resolve one summary-only hc row via `hc get <address> --json` (bounded, address-bound).

    "shell" requires an idle shell foreground and a standing role or agent launch argv;
    "offline" only for an explicit finished terminal;
    an agent state only when status.app names a supported runtime AND the foreground proves it (_foreground_runs),
    or the terminal's own process does for a Codex that hides its executable (_hidden_codex_runs);
    "unknown" for everything else (failure, mismatch, missing or unrecognized state/foreground).
    """
    unknown: tuple[str, str, Dict[str, Any]] = ("unknown", "", {})
    addr = str(address or "")
    if not _HC_ADDRESS_RE.fullmatch(addr):
        return unknown
    eff_timeout = HC_GET_TIMEOUT_SEC if timeout is None else min(HC_GET_TIMEOUT_SEC, float(timeout))
    if eff_timeout <= 0.0:
        if timed_out_ev is not None:
            timed_out_ev.set()
        return unknown
    try:
        proc = subprocess.run([hc_bin, "get", addr, "--json"], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=eff_timeout, env=env)
        if proc.returncode != 0:
            return unknown
        detail = json.loads(proc.stdout or "{}")
    except subprocess.TimeoutExpired:
        if timed_out_ev is not None:
            timed_out_ev.set()
        return unknown
    except (OSError, subprocess.SubprocessError, ValueError):
        return unknown
    # Addresses are reused: the detail must still be the same terminal the summary named.
    if not isinstance(detail, dict) or detail.get("address") != addr or detail.get("name") != name:
        return unknown
    term_state = detail.get("state")
    if isinstance(term_state, str) and term_state.lower() in HC_FINISHED_STATES:
        return "offline", "", {}
    if term_state != "live":
        return unknown
    fg = detail.get("foreground") if isinstance(detail.get("foreground"), dict) else {}
    fg_argv = fg.get("argv") if isinstance(fg.get("argv"), list) else []
    fg_name = _process_name(fg.get("name")) or (_process_name(fg_argv[0]) if fg_argv else "")
    if (_app_is_shell(fg_name) and _is_idle_shell(fg_argv)
            and (standing or steer_config.hc_launch({"argv": detail.get("argv")})[0])):
        return "shell", fg_name, detail
    st = detail.get("status") if isinstance(detail.get("status"), dict) else {}
    app = normalize_local_app(_process_name(st.get("app") or detail.get("agent")))
    status = str(st.get("state") or "").lower()
    if status in HC_AGENT_STATUSES and (_foreground_runs(app, fg_name) or _hidden_codex_runs(app, name, detail)):
        return status, _process_name(st.get("app") or detail.get("agent")), detail
    return unknown


def _hc_probe_priority(name: str, *, standing: bool = False) -> tuple[int, str]:
    """Probe configured orchestrators and rescuers first, then other boot roles, then the remaining rows."""
    owner = _local_fleet_owner(name)
    if (owner, name) in _local_standing_ids():
        return 0, name
    if standing:
        return 1, name
    _, kind = format_role_display(name, owner)
    rank = {"orchestrator": 2, "standing": 3, "project_pm": 3}.get(kind, 4)
    orchestrator = _WORKSPACES_BY_ID.get(owner, {}).get("orchestrator") or f"{owner}-orchestrator"
    if name.startswith(f"{orchestrator}-"):
        rank = 2
    return rank, name


def _routes_local(owner: str) -> bool:
    """Whether this host's local hc reaches owner's agents (desk_d's delivery rule, this module's runtime config)."""
    return routes_to_local_hc(owner, bool(_RT_CFG.get("single_user")))


def _local_fleet_owner(name: str) -> str:
    if _RT_CFG.get("single_user"):
        for ws in _WORKSPACES_BY_ID.values():
            if name == ws["orchestrator"]:
                return ws["id"]
        return max((owner for owner in _WORKSPACES_BY_ID if name.startswith(f"{owner}-")),
                   key=len, default=LOCAL_OWNER)
    return LOCAL_OWNER


def _local_standing_names() -> List[str]:
    """Roles this host's hc must list: the orchestrator of every workspace it serves, then every rescuer."""
    served = _WORKSPACES_BY_ID.values() if _RT_CFG.get("single_user") else [_WORKSPACES_BY_ID.get(LOCAL_OWNER, {})]
    names = [str(ws.get("orchestrator") or "") for ws in served] + [str(n) for n in _RT_CFG.get("rescuers") or ()]
    return [n for n in dict.fromkeys(names) if n]


def _local_standing_ids() -> set:
    """(owner, name) of every role in _local_standing_names(), the owner being the one this host's hc gives it."""
    return {(_local_fleet_owner(n), n) for n in _local_standing_names()}


def _rescuer_ids() -> set:
    """runtime.rescuers are this host's own hc terminals: each is (the local owner hc gives it, its exact name). A row
    of another business (a gate-prompt row) never counts as a rescuer, whatever it is called."""
    return {(_local_fleet_owner(str(n)), str(n)) for n in _RT_CFG.get("rescuers") or () if n}


def _missing_local_role(name: str) -> Dict[str, Any]:
    """A configured standing role with no terminal in a complete `hc ls` answer: offline, like a gate miss."""
    owner = _local_fleet_owner(name)
    disp, rkind = format_role_display(name, owner)
    return {"name": name, "display_label": disp, "role_kind": rkind, "owner": owner,
            "team_label": TEAM_LABELS.get(owner, owner.title()), "state": "offline", "app": "", "ticket_meta": None}


def _resolve_hc_rows(hc_bin: str, rows: List[Dict[str, Any]], env: Dict[str, str]) -> List[Dict[str, Any]]:
    """Build local workspace fleet entries. Every state comes from bounded, address-bound `hc get` evidence.

    The `hc ls` summary (its agent, status and terminal state) only selects which rows to show; it is never
    reported. Rows are probed orchestrator first; rows beyond HC_GET_MAX are "unknown".
    """
    order = sorted(range(len(rows)), key=lambda i: (
        rows[i].get("shell_candidate", False),
        _hc_probe_priority(rows[i]["name"], standing=rows[i].get("standing", False)),
    ))
    probe = order[:HC_GET_MAX]
    resolved: Dict[int, tuple[str, str, Dict[str, Any]]] = {i: ("unknown", "", {}) for i in range(len(rows))}
    if probe:
        with ThreadPoolExecutor(max_workers=len(probe)) as ex:
            for i, res in zip(probe, ex.map(
                    lambda i: _hc_get_foreground(hc_bin, rows[i]["term"].get("address"),
                                                 rows[i]["term"].get("name"), env,
                                                 standing=rows[i].get("standing", False)), probe)):
                resolved[i] = res
    out: List[Dict[str, Any]] = []
    for i, r in enumerate(rows):
        name = r["name"]
        state, app, detail = resolved[i]
        if r.get("shell_candidate") and state == "unknown":
            continue
        owner = _local_fleet_owner(name)
        disp, rkind = format_role_display(name, owner)
        out.append({
            "model": "",
            **_fleet_pulse_fields(owner, detail if detail.get("state") == "live" else {}),
            **({"shell_verified": True} if state == "shell" else {}),
            "name": name,
            "display_label": disp,
            "role_kind": rkind,
            "owner": owner,
            "team_label": TEAM_LABELS.get(owner, owner.title()),
            "state": state,
            "app": app,
            **(_launch_model(detail) if state != "shell" else {"model": ""}),
            "ticket_meta": extract_ticket_meta(owner, detail.get("labels") or r["term"].get("labels"),
                                               pane_name=name),
        })
    return out


def _gate_orchestrator(biz: str) -> str:
    ws = _WORKSPACES_BY_ID.get(biz) or {}
    return str(ws.get("orchestrator") or f"{biz}-orchestrator")


def _gate_unknown_role(biz: str, name: str) -> Dict[str, Any]:
    disp, rkind = format_role_display(name, biz)
    tlabel = TEAM_LABELS.get(biz, _humanize_slug(biz))
    return {
        "name": name, "display_label": disp, "role_kind": rkind,
        "owner": biz, "team_label": tlabel, "state": "unknown", "app": "", "ticket_meta": None,
    }


def _gate_list_roles(
    gp_bin: str, biz: str, env: Dict[str, str], deadline: Optional[float] = None,
) -> List[str]:
    """Live role names for one workspace via `gate-prompt <biz> --list`, orchestrator always reserved first.

    Always includes the configured orchestrator in slot 0 so a dead orchestrator can never be hidden
    behind surviving worker roles. Falls back to `[orch]` when the list fails, times out, exceeds
    `deadline`, is malformed, or is empty.
    """
    orch = _gate_orchestrator(biz)
    timeout = GATE_LIST_TIMEOUT_SEC
    if deadline is not None:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return [orch]
        timeout = min(timeout, max(0.05, rem))
    names: List[str] = []
    try:
        proc = subprocess.run([gp_bin, biz, "--list"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout, env=env)
        if proc.returncode == 0:
            parsed = json.loads(proc.stdout or "{}")
            result = parsed.get("result") if isinstance(parsed, dict) else None
            raw_agents = result.get("agents") if isinstance(result, dict) else None
            for agent in raw_agents if isinstance(raw_agents, list) else []:
                name = agent.get("name") if isinstance(agent, dict) else None
                if isinstance(name, str) and _GATE_ROLE_RE.fullmatch(name) and name not in names:
                    names.append(name)
    except (OSError, subprocess.SubprocessError, ValueError):
        names = []
    extras = sorted(n for n in names if n != orch)
    return [orch, *extras][:GATE_LIST_MAX_ROLES]


def _gate_fleet_targets(
    gp_bin: str, env: Dict[str, str], list_deadline: Optional[float] = None,
) -> List[tuple[str, str]]:
    """(workspace, role) pairs for every non-local workspace, orchestrators first, bounded by `list_deadline`."""
    if not GATE_WORKSPACES:
        return []
    deadline = (time.monotonic() + GATE_LIST_BUDGET_SEC) if list_deadline is None else list_deadline
    # Priority workspaces first, then config order.
    ordered_ws = sorted(GATE_WORKSPACES, key=lambda b: (0 if b in _PULSE_TEAMS else 1, GATE_WORKSPACES.index(b)))
    ex = ThreadPoolExecutor(max_workers=min(GATE_MAX_WORKERS, len(ordered_ws)))
    futs = [(biz, ex.submit(_gate_list_roles, gp_bin, biz, env, deadline)) for biz in ordered_ws]
    rem = max(0.0, deadline - time.monotonic())
    futures_wait([f for _, f in futs], timeout=rem)
    per_ws: List[tuple[str, List[str]]] = []
    for biz, fut in futs:
        if fut.done() and not fut.cancelled():
            try:
                per_ws.append((biz, fut.result()))
                continue
            except Exception:
                pass
        fut.cancel()
        per_ws.append((biz, [_gate_orchestrator(biz)]))
    ex.shutdown(wait=False, cancel_futures=True)

    # Probe every workspace's configured orchestrator BEFORE any other worker role. runtime.rescuers name local
    # terminals, so a gate row that shares a rescuer's name gets no priority.
    orchs: List[tuple[str, str]] = []
    workers: List[tuple[str, str]] = []
    for biz, names in per_ws:
        orch = _gate_orchestrator(biz)
        for name in names:
            if name == orch:
                orchs.append((biz, name))
            else:
                workers.append((biz, name))
    return orchs + workers


def _gate_probe_role(
    gp_bin: str, pair: tuple[str, str], env: Dict[str, str], deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """One workspace role's fleet entry from `gate-prompt <biz> --get <name>` (offline on non-zero, unknown on budget/error)."""
    biz, name = pair
    timeout = GATE_GET_TIMEOUT_SEC
    if deadline is not None:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return _gate_unknown_role(biz, name)
        timeout = min(timeout, max(0.05, rem))
    disp, rkind = format_role_display(name, biz)
    tlabel = TEAM_LABELS.get(biz, _humanize_slug(biz))
    try:
        proc = subprocess.run([gp_bin, biz, "--get", name], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout, env=env)
        if proc.returncode == 0:
            parsed = json.loads(proc.stdout or "{}")
            result = parsed.get("result") if isinstance(parsed, dict) else None
            ag = result.get("agent") if isinstance(result, dict) else None
            ag = ag if isinstance(ag, dict) else {}
            tmeta = extract_ticket_meta(biz, ag.get("labels"), pane_name=name)
            if tmeta and tmeta.get("ticket"):
                rkind = "task" if rkind == "standing" and not name.startswith(f"{biz}-proj-") else rkind
            app = ag.get("agent") or ag.get("agent_app") or ag.get("backend") or ""
            state = normalize_role_state(ag.get("agent_status") or "unknown", app)
            orchestrator = _WORKSPACES_BY_ID.get(biz, {}).get("orchestrator")
            if state.lower() == "shell" and name != orchestrator and pair not in _rescuer_ids():
                # The gate omits foreground argv. Its shell report can also describe a running command.
                state, app = "unknown", ""
            return {
                "model": "",
                **_fleet_pulse_fields(biz, ag),
                "name": name,
                "display_label": disp,
                "role_kind": rkind,
                "owner": biz,
                "team_label": tlabel,
                "state": state,
                "app": app,
                **_launch_model(ag),
                "ticket_meta": tmeta,
            }
        return {
            "name": name, "display_label": disp, "role_kind": rkind,
            "owner": biz, "team_label": tlabel, "state": "offline", "app": "", "ticket_meta": None,
        }
    except Exception:
        return _gate_unknown_role(biz, name)


def collect_fleet(probe_agents: bool = True) -> List[Dict[str, Any]]:
    if not probe_agents:
        return []
    fleet: List[Dict[str, Any]] = []
    env = _clean_env()

    # Local hc roles
    hc_bin = shutil.which("hc") or str(Path.home() / ".local/bin/hc")
    if Path(hc_bin).is_file():
        try:
            proc = subprocess.run([hc_bin, "ls", "--json"], capture_output=True, text=True, timeout=5, env=env)
            if proc.returncode == 0:
                parsed = json.loads(proc.stdout or "{}")
                terms = parsed.get("terminals") if isinstance(parsed, dict) else parsed
                # Only a well-formed terminal list proves a configured role is absent: `{}`, a missing or
                # malformed list, or an unnamed entry infers nothing.
                complete = isinstance(terms, list) and all(
                    isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"] for t in terms)
                terms = terms if isinstance(terms, list) else []
                import herdr_recovery
                standing = _local_standing_names()
                boot_roles = herdr_recovery.boot_role_names(Path.home())
                rows: List[Dict[str, Any]] = []
                # A leftover terminal of a retired workspace (`steer workspace retire`) is not a role of any team:
                # it raises no orchestrator or bare-shell alert under the workspace it would otherwise fold into.
                retired = workspace_retire.retired_terminal_check(_WORKSPACES_BY_ID)
                for t in terms:
                    if not isinstance(t, dict):
                        continue
                    name = t.get("name") or t.get("address")
                    if not isinstance(name, str) or not name or retired(name):
                        continue
                    raw_st = t.get("status")
                    app = t.get("agent") or (raw_st.get("app") if isinstance(raw_st, dict) else "") or ""
                    # The summary only selects rows; every reported state comes from `hc get` evidence. A configured
                    # orchestrator or rescuer is always probed, whatever its summary app (a bare `bash`) or name.
                    named_role = name in standing or name in boot_roles
                    selected = (named_role or normalize_local_app(_process_name(app)) in HC_FLEET_APPS
                                or any(k in name for k in HC_STANDING_KEYWORDS))
                    if selected or not app or _app_is_shell(app):
                        rows.append({"term": t, "name": name,
                                     "standing": named_role, "shell_candidate": not selected})
                fleet.extend(_resolve_hc_rows(hc_bin, rows, env))
                if complete:
                    listed = {t["name"] for t in terms}
                    fleet.extend(_missing_local_role(name) for name in standing
                                 if name not in listed and not retired(name))
        except Exception:
            pass

    # Workspace agents via gate-prompt: live roles of EVERY non-local workspace (D248),
    # orchestrators prioritized first under a refresh-wide wall-clock deadline.
    gp_bin = shutil.which("gate-prompt") or "/usr/local/bin/gate-prompt"
    if not _RT_CFG.get("single_user") and Path(gp_bin).is_file():
        now_mono = time.monotonic()
        gate_deadline = now_mono + GATE_TOTAL_BUDGET_SEC
        list_deadline = min(gate_deadline, now_mono + GATE_LIST_BUDGET_SEC)
        targets = _gate_fleet_targets(gp_bin, env, list_deadline=list_deadline)
        if targets:
            ex = ThreadPoolExecutor(max_workers=min(GATE_MAX_WORKERS, len(targets)))
            futs = [(pair, ex.submit(_gate_probe_role, gp_bin, pair, env, gate_deadline)) for pair in targets]
            rem = max(0.0, gate_deadline - time.monotonic())
            futures_wait([f for _, f in futs], timeout=rem)
            for pair, fut in futs:
                if fut.done() and not fut.cancelled():
                    try:
                        fleet.append(fut.result())
                        continue
                    except Exception:
                        pass
                fut.cancel()
                fleet.append(_gate_unknown_role(pair[0], pair[1]))
            ex.shutdown(wait=False, cancel_futures=True)
    return fleet


def guard_fleet(max_age: float = 90.0) -> List[Dict[str, Any]]:
    """The fleet for Steer's down-role guard: System's own probed fleet while it is fresh, else one fleet probe."""
    cached = _CACHE
    key, snap = cached.get("key"), cached.get("data")
    if key and key[1] and snap and time.monotonic() - cached["at"] < max_age:
        return list(snap["fleet"])
    return normalize_fleet(collect_fleet())


def _sanitize_waiting_label(value: Any) -> Optional[str]:
    """Strictly sanitize a short structured hc/gate label for Waiting rows (never raw scrollback)."""
    if not isinstance(value, str):
        return None
    if any(not c.isprintable() for c in value):
        return None
    clean = " ".join(value.split()).strip()
    if not clean:
        return None
    if credential_like(clean) or _PULSE_PRIVATE_TEXT.search(clean):
        return None
    return clean[:_WAITING_LABEL_MAX_CHARS].rstrip() or None


def _extract_waiting_live_label(owner: str, labels: Any) -> Optional[str]:
    """Extract a short sanitized task/status/ticket label strictly from explicit structured labels."""
    if not isinstance(labels, dict):
        return None
    owner_key = owner if isinstance(owner, str) else ""  # the Working row's owner as stored: no fold
    for key in (
        f"{owner_key}.task",
        "biz.task",
        f"{owner_key}.outcome_line",
        "biz.outcome_line",
        f"{owner_key}.status",
        "biz.status",
    ):
        cand = _sanitize_waiting_label(labels.get(key))
        if cand:
            return cand
    raw_ticket = labels.get(f"{owner_key}.ticket")
    if isinstance(raw_ticket, str) and raw_ticket.strip().lower() not in ("", "standing"):
        ticket_clean = _sanitize_waiting_label(raw_ticket)
        if ticket_clean:
            raw_pr = labels.get(f"{owner_key}.pr")
            pr_clean = _sanitize_waiting_label(raw_pr) if isinstance(raw_pr, str) else None
            return f"{ticket_clean} · {pr_clean}"[:_WAITING_LABEL_MAX_CHARS] if pr_clean else ticket_clean
    return None


def collect_verified_waiting_meta(
    targets: List[tuple[str, str]],
    *,
    probe_agents: bool = True,
    report: Optional[Dict[str, Any]] = None,
) -> Dict[tuple[str, str], Dict[str, Any]]:
    """Return {(owner, target_agent): {working_since, agent_state, live_label, model?, effort?}} from verified hc/gate probes.

    Never infers active working time from queue age, and NEVER reads raw scrollback or status.msg.
    When `report` is a dict it receives `timed_out` (the snapshot is partial) and `answered`: the pairs whose
    probe finished with a verdict. A pair missing from the result but in `answered` is known not to be working;
    a pair in neither timed out or failed, and the caller may keep its previous value.
    """
    if report is not None:
        report.update(timed_out=False, answered=set())
    if not probe_agents or not targets:
        return {}
    now_mono = time.monotonic()
    unique_targets = sorted(set(targets))
    cache_key = tuple(unique_targets)
    if _WAIT_META_CACHE.get("key") == cache_key and (now_mono - _WAIT_META_CACHE["at"]) < _WORK_CACHE_TTL_SEC:
        if report is not None:
            # Only the pairs whose probes gave a verdict when this was cached: a failed probe stays unanswered.
            report["answered"] = set(_WAIT_META_CACHE.get("answered") or ()) & set(unique_targets)
        return {k: dict(v) for k, v in _WAIT_META_CACHE["data"].items()}

    env = _clean_env()
    hc_bin = shutil.which("hc") or str(Path.home() / ".local/bin/hc")
    gp_bin = shutil.which("gate-prompt") or "/usr/local/bin/gate-prompt"
    result: Dict[tuple[str, str], Dict[str, Any]] = {}
    deadline = now_mono + WAIT_META_BUDGET_SEC
    # Thread-safe incomplete/timeout latch: set on ANY discovery/probe timeout, budget exhaustion,
    # or unfinished future so incomplete/empty snapshots are NEVER published into _WAIT_META_CACHE.
    timed_out_ev = threading.Event()

    def _remaining() -> float:
        return max(0.0, deadline - time.monotonic())

    # Remote pairs need no local addresses: their gate probes start now and run alongside `hc ls` below,
    # so a remote workspace never gets only what is left of the budget after local discovery.
    remote_targets = [pair for pair in unique_targets if not _routes_local(pair[0])]
    local_targets = [pair for pair in unique_targets if _routes_local(pair[0])]
    ex = ThreadPoolExecutor(max_workers=min(6, len(unique_targets)))
    futs: List[Any] = []
    ls_ok = False

    # Request-scoped single-flight probe cache: each (addr, name) is probed at most once across all
    # targets and parent-chain hops, strictly respecting the shared request-wide deadline.
    probe_lock = threading.Lock()
    probe_cache: Dict[tuple[str, str], tuple[str, str, Dict[str, Any]]] = {}
    probe_inflight: Dict[tuple[str, str], threading.Event] = {}

    def _cached_hc_get(addr: str, name: str) -> tuple[str, str, Dict[str, Any]]:
        key = (addr, name)
        while True:
            with probe_lock:
                if key in probe_cache:
                    return probe_cache[key]
                ev = probe_inflight.get(key)
                if ev is None:
                    ev = threading.Event()
                    probe_inflight[key] = ev
                    is_owner = True
                else:
                    is_owner = False
            if is_owner:
                val: tuple[str, str, Dict[str, Any]] = ("unknown", "", {})
                try:
                    rem = _remaining()
                    if rem <= 0.0:
                        timed_out_ev.set()
                    else:
                        val = _hc_get_foreground(
                            hc_bin, addr, name, env,
                            timeout=min(HC_GET_TIMEOUT_SEC, rem),
                            timed_out_ev=timed_out_ev,
                        )
                except subprocess.TimeoutExpired:
                    timed_out_ev.set()
                finally:
                    with probe_lock:
                        probe_cache[key] = val
                        probe_inflight.pop(key, None)
                        ev.set()
                return val
            rem = _remaining()
            if rem <= 0.0 or not ev.wait(timeout=rem):
                timed_out_ev.set()
                return ("unknown", "", {})

    def _verify_live_parent_chain(child_addr: str, child_detail: Dict[str, Any], root_addr: str) -> bool:
        """Verify EVERY hop from `child_addr` back to `root_addr` using live `hc get` `detail['parent']`.

        Fails closed on missing/invalid/mismatched parent, cycles, unverified intermediate hops, or deadline expiry.
        """
        visited = {child_addr}
        cur_addr = child_addr
        cur_detail = child_detail
        for _ in range(16):
            if "address" in cur_detail and cur_detail.get("address") != cur_addr:
                return False
            if "state" in cur_detail and cur_detail.get("state") != "live":
                return False
            live_parent = cur_detail.get("parent")
            if not isinstance(live_parent, str) or not _HC_ADDRESS_RE.fullmatch(live_parent):
                return False
            expected_parent = local_ls_parent_by_addr.get(cur_addr)
            if not expected_parent or live_parent != expected_parent:
                return False
            if live_parent in visited:
                return False
            if live_parent == root_addr:
                return True
            visited.add(live_parent)
            parent_name = local_name_by_addr.get(live_parent)
            if not parent_name:
                return False
            if _remaining() <= 0.0:
                timed_out_ev.set()
                return False
            p_state, _p_app, p_detail = _cached_hc_get(live_parent, parent_name)
            if p_state not in HC_AGENT_STATUSES or not isinstance(p_detail, dict):
                return False
            cur_addr = live_parent
            cur_detail = p_detail
        return False

    def _probe_working_descendant_ms(root_addr: str) -> Optional[float]:
        """Return earliest verified working `status_ms` among live descendant terminals of `root_addr`, else None.

        Thin orchestrators go idle/done while delegated child lanes are actively working; every candidate
        descendant AND every parent hop back to `root_addr` must pass live `_hc_get_foreground` verification
        within the shared request-wide deadline.
        """
        candidates: List[tuple[str, str, bool]] = []
        seen = {root_addr}
        queue = [root_addr]
        while queue and len(candidates) < 16:
            cur = queue.pop(0)
            for c_addr, c_name, summary_working in local_children_by_parent.get(cur, ()):
                if c_addr in seen or not local_name_by_addr.get(c_addr):
                    continue
                seen.add(c_addr)
                candidates.append((c_addr, c_name, summary_working))
                queue.append(c_addr)
                if len(candidates) >= 16:
                    break
        if not candidates:
            return None
        # Probe summary-working descendants first (bounded to 8 foreground checks and shared deadline).
        candidates.sort(key=lambda item: (0 if item[2] else 1))
        earliest_ms: Optional[float] = None
        for c_addr, c_name, _ in candidates[:8]:
            if _remaining() <= 0.0:
                timed_out_ev.set()
                break
            c_state, _c_app, c_detail = _cached_hc_get(c_addr, c_name)
            if c_state == "working" and isinstance(c_detail, dict):
                cms = c_detail.get("status_ms")
                if isinstance(cms, (int, float)) and not isinstance(cms, bool) and cms > 0:
                    if not _verify_live_parent_chain(c_addr, c_detail, root_addr):
                        continue
                    if earliest_ms is None or float(cms) < earliest_ms:
                        earliest_ms = float(cms)
        return earliest_ms

    def _probe(pair: tuple[str, str]) -> tuple[tuple[str, str], Optional[Dict[str, Any]], bool]:
        """(pair, meta or None, answered): answered is False when the probe timed out or failed without a verdict."""
        owner, name = pair
        try:
            if _remaining() <= 0.0:
                timed_out_ev.set()
                return (pair, None, False)
            if _routes_local(owner):
                if not Path(hc_bin).is_file():
                    return (pair, None, False)
                addr = local_addr_by_name.get(name)
                if not addr or local_name_by_addr.get(addr) != name:
                    return (pair, None, ls_ok)  # a completed `hc ls` without this live role is a verdict
                fg_state, _fg_app, detail = _cached_hc_get(addr, name)
                # Suppress working_since, agent_state, AND live_label whenever foreground or identity is unverified or a bare shell.
                if fg_state not in HC_AGENT_STATUSES or not isinstance(detail, dict):
                    return (pair, None, fg_state != "unknown")
                agent_state = fg_state if fg_state in _WAITING_ALLOWED_STATES else None
                status_ms = detail.get("status_ms")
                working_since: Optional[str] = None
                if fg_state == "working" and isinstance(status_ms, (int, float)) and not isinstance(status_ms, bool) and status_ms > 0:
                    working_since = dt.datetime.fromtimestamp(float(status_ms) / 1000.0, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                elif fg_state != "working":
                    child_ms = _probe_working_descendant_ms(addr)
                    if child_ms is not None:
                        agent_state = "working"
                        working_since = dt.datetime.fromtimestamp(child_ms / 1000.0, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                live_label = _extract_waiting_live_label(owner, detail.get("labels"))
                if working_since or agent_state or live_label:
                    return (pair, {"working_since": working_since, "agent_state": agent_state, "live_label": live_label, **_launch_model(detail)}, True)
                return (pair, None, True)
            if not Path(gp_bin).is_file():
                return (pair, None, False)
            rem_gp = _remaining()
            if rem_gp <= 0.0:
                timed_out_ev.set()
                return (pair, None, False)
            proc = subprocess.run(
                [gp_bin, owner, "--get", name],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=min(GATE_GET_TIMEOUT_SEC, rem_gp), env=env,
            )
            if proc.returncode != 0:
                return (pair, None, False)
            ag = json.loads(proc.stdout or "{}").get("result", {}).get("agent", {})
            st = str(ag.get("agent_status") or "").strip().lower()
            agent_state = st if st in _WAITING_ALLOWED_STATES else None
            working_since = None
            if agent_state == "working":
                status_ms = ag.get("status_ms")
                if isinstance(status_ms, (int, float)) and not isinstance(status_ms, bool) and status_ms > 0:
                    working_since = dt.datetime.fromtimestamp(float(status_ms) / 1000.0, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                else:
                    started_iso = ag.get("working_started_at")
                    if isinstance(started_iso, str) and _parse_iso_ts(started_iso) is not None:
                        working_since = started_iso
            live_label = _extract_waiting_live_label(owner, ag.get("labels"))
            if working_since or agent_state or live_label:
                return (pair, {"working_since": working_since, "agent_state": agent_state, "live_label": live_label, **_launch_model(ag)}, True)
            return (pair, None, True)
        except subprocess.TimeoutExpired:
            timed_out_ev.set()
            return (pair, None, False)
        except Exception:
            return (pair, None, False)

    # Discover live local terminal addresses via `hc ls --json` strictly for address binding;
    # NEVER trust summary status, labels, or parent edges without live `_hc_get_foreground` verification.
    local_addr_by_name: Dict[str, Optional[str]] = {}
    local_name_by_addr: Dict[str, Optional[str]] = {}
    local_ls_parent_by_addr: Dict[str, str] = {}
    local_children_by_parent: Dict[str, List[tuple[str, str, bool]]] = {}
    has_local_targets = bool(local_targets)
    if remote_targets and _remaining() > 0.0:
        futs.extend(ex.submit(_probe, pair) for pair in remote_targets)
    if has_local_targets and Path(hc_bin).is_file():
        rem_ls = _remaining()
        if rem_ls <= 0.0:
            timed_out_ev.set()
        else:
            try:
                ls_proc = subprocess.run(
                    [hc_bin, "ls", "--json"],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    timeout=min(HC_GET_TIMEOUT_SEC, rem_ls), env=env,
                )
                if ls_proc.returncode == 0:
                    parsed = json.loads(ls_proc.stdout or "{}")
                    terms = parsed.get("terminals", []) if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
                    ls_ok = True
                    for t in terms:
                        if not isinstance(t, dict) or t.get("state") != "live":
                            continue
                        tname = t.get("name")
                        taddr = str(t.get("address") or "")
                        if not isinstance(tname, str) or not tname or not _HC_ADDRESS_RE.fullmatch(taddr):
                            continue
                        # Ambiguous duplicate live names or addresses fail closed (None)
                        if tname in local_addr_by_name:
                            local_addr_by_name[tname] = None
                        else:
                            local_addr_by_name[tname] = taddr
                        if taddr in local_name_by_addr:
                            local_name_by_addr[taddr] = None
                            local_ls_parent_by_addr.pop(taddr, None)
                            continue
                        local_name_by_addr[taddr] = tname
                        paddr = str(t.get("parent") or "")
                        if paddr and _HC_ADDRESS_RE.fullmatch(paddr):
                            local_ls_parent_by_addr[taddr] = paddr
                            st_obj = t.get("status")
                            summary_working = isinstance(st_obj, dict) and str(st_obj.get("state") or "").strip().lower() == "working"
                            local_children_by_parent.setdefault(paddr, []).append((taddr, tname, summary_working))
            except subprocess.TimeoutExpired:
                timed_out_ev.set()
                ls_ok = False
                local_addr_by_name = {}
                local_name_by_addr = {}
                local_ls_parent_by_addr = {}
                local_children_by_parent = {}
            except (OSError, subprocess.SubprocessError, ValueError):
                ls_ok = False
                local_addr_by_name = {}
                local_name_by_addr = {}
                local_ls_parent_by_addr = {}
                local_children_by_parent = {}

    answered: set = set()
    if local_targets and _remaining() > 0.0:
        futs.extend(ex.submit(_probe, pair) for pair in local_targets)
    if len(futs) < len(unique_targets):
        timed_out_ev.set()  # the budget ran out before every pair could start
    futures_wait(futs, timeout=max(0.0, deadline - time.monotonic()))
    for fut in futs:
        if fut.done() and not fut.cancelled():
            try:
                pair, meta, verdict = fut.result()
            except Exception:
                continue
            if meta is not None:
                result[pair] = meta
            if verdict:
                answered.add(pair)
        else:
            timed_out_ev.set()
            fut.cancel()
    ex.shutdown(wait=False, cancel_futures=True)
    if report is not None:
        report.update(timed_out=timed_out_ev.is_set(), answered=answered)

    if not timed_out_ev.is_set():
        _WAIT_META_CACHE["key"] = cache_key
        _WAIT_META_CACHE["at"] = now_mono
        _WAIT_META_CACHE["data"] = {k: dict(v) for k, v in result.items()}
        _WAIT_META_CACHE["answered"] = set(answered)
    return result


def _collect_system_snapshot(
    cache_key: tuple[Optional[Path], bool, Path],
    *,
    force: bool = False,
    allow_bg_refresh: bool = True,
) -> Dict[str, Any]:
    """Collect or reuse system telemetry while the caller holds _CACHE_LOCK."""
    global _CACHE
    db_path, probe_agents, quota_dir = cache_key
    cached = _CACHE
    if not force and cached.get("key") == cache_key and (time.monotonic() - cached["at"]) < _CACHE_TTL_SEC:
        snap = cached["data"]
        if allow_bg_refresh and probe_agents and quota_dir == QUOTA_DIR:
            agy = next((p for p in snap["pools"] if p["id"].startswith("antigravity")), {})
            _maybe_refresh_antigravity_async(quota_dir, agy.get("taken_at"))
        return snap

    machine = collect_machine(_STEER_CFG)
    pools = collect_pools(quota_dir=quota_dir, force_agy=force,
                          allow_bg_refresh=allow_bg_refresh and probe_agents, probe_jev=probe_agents)
    fleet = normalize_fleet(collect_fleet(probe_agents=probe_agents))
    snap = {
        "collected_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "machine": machine,
        "pools": pools,
        "fleet": fleet,
        "pulse": collect_business_pulse(fleet, pools, db_path),
        "incident_watch": collect_incident_watch(),
        "routines": collect_routines(_STEER_CFG, db_path=db_path),
    }
    order_pulse_rows(attach_incident_badges(snap["pulse"], snap["incident_watch"]))
    _CACHE = {"key": cache_key, "at": time.monotonic(), "data": snap}
    return snap


def get_cached_pulse(db_path: Optional[Path], *, probe_agents: bool = True) -> List[Dict[str, Any]]:
    """Return the last Pulse immediately and refresh expired telemetry in the background."""
    global _BG_REFRESH_THREAD, _BG_REFRESH_DB_PATH
    cache_key = (db_path, probe_agents, QUOTA_DIR)
    cached = _CACHE
    same_source = cached.get("key") == cache_key
    pulse = cached["data"].get("pulse", []) if same_source else []
    if same_source and (time.monotonic() - cached["at"]) < _CACHE_TTL_SEC:
        return pulse
    _kick_snapshot_refresh(cache_key)
    return pulse


def get_cached_active_alerts(db_path: Optional[Path], *, probe_agents: bool = True) -> Optional[List[Dict[str, Any]]]:
    """Incident Watch's active alerts from the same cached System snapshot as get_cached_pulse(): no I/O, no lock,
    no refresh of its own (get_cached_pulse starts that). None while no snapshot for this source exists (the caller
    then says nothing, rather than clearing alerts /api/system showed); [] when the ledger is absent or unreadable."""
    cached = _CACHE
    if cached.get("key") != (db_path, probe_agents, QUOTA_DIR):
        return None
    iw = cached["data"].get("incident_watch")
    alerts = iw.get("active_alerts") if isinstance(iw, dict) and not iw.get("error") else None
    return [a for a in alerts if isinstance(a, dict)] if isinstance(alerts, list) else []


def _kick_snapshot_refresh(cache_key: tuple[Optional[Path], bool, Path]) -> bool:
    """Start one background System snapshot refresh unless one (or a foreground collect) holds the lock."""
    global _BG_REFRESH_THREAD, _BG_REFRESH_DB_PATH
    db_path = cache_key[0]
    # Share the System lock so an existing foreground probe also counts as a refresh.
    if _CACHE_LOCK.acquire(blocking=False):
        def refresh() -> None:
            global _BG_REFRESH_THREAD, _BG_REFRESH_DB_PATH
            try:
                _collect_system_snapshot(cache_key, allow_bg_refresh=False)
            except Exception:
                logging.getLogger(__name__).warning("Background Desk Pulse refresh failed")
            finally:
                with _BG_REFRESH_LOCK:
                    if _BG_REFRESH_THREAD is threading.current_thread():
                        _BG_REFRESH_THREAD = None
                        _BG_REFRESH_DB_PATH = None
                _CACHE_LOCK.release()

        t = threading.Thread(target=refresh, name="desk-pulse-refresh", daemon=True)
        with _BG_REFRESH_LOCK:
            try:
                t.start()
            except RuntimeError:
                _CACHE_LOCK.release()
            else:
                _BG_REFRESH_THREAD = t
                _BG_REFRESH_DB_PATH = db_path
                return True
    return False


def wait_for_background_refresh(db_path: Optional[Path] = None, *, timeout: float = 5.0) -> None:
    """Wait for an active background pulse refresh touching db_path (or any DB when None) to exit."""
    with _BG_REFRESH_LOCK:
        thread = _BG_REFRESH_THREAD
        target_db = _BG_REFRESH_DB_PATH
    if thread is None or thread is threading.current_thread():
        return
    if db_path is not None and target_db is not None and target_db != db_path:
        return
    thread.join(timeout=timeout)


# ---- Stuck deliveries (Live > Needs you)
# One plain-English alert line, plus a bounded, non-secret list the client expands in place for Retry / Dismiss.
# The list never carries prompt text, raw transport errors, tokens or paths: the reason is a fixed phrase.
MAX_HELD_DELIVERIES = 20
HELD_PREVIEW_CHARS = 80


def stuck_deliveries_alert_text(count: int) -> str:
    n = int(count)
    return f"{n} message couldn't be delivered" if n == 1 else f"{n} messages couldn't be delivered"


def _held_delivery_reason(status: str, last_error: str, attempts: int) -> str:
    if status == "sending" or last_error == STALE_DELIVERY_ERROR:
        return "Delivery unconfirmed. Check if it arrived before retrying."
    err = (last_error or "").lower()
    if "expired" in err:
        return "Expired before it could be sent"
    if "timeout" in err or "timed out" in err:
        return "The agent didn't answer in time"
    if "blocked" in err or "agent is error" in err or "state=error" in err:
        return "The agent is stuck on a question or error. Open it, then tap Retry."
    if "not_found" in err or "not found" in err or "no such" in err or "unknown" in err:
        return "The agent is not running. Start it, then tap Retry."
    if "busy" in err:
        return "The agent stayed busy"
    if status == "failed":
        return "Sending failed"
    return f"Still not delivered after {int(attempts)} tries" if attempts > 1 else "Not delivered yet"


def _held_preview(raw: Any) -> str:
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    return (text[: HELD_PREVIEW_CHARS - 1] + "…") if len(text) > HELD_PREVIEW_CHARS else text


def _deliveries_columns(conn: sqlite3.Connection) -> set:
    try:
        return {str(r[1]) for r in conn.execute("PRAGMA table_info(deliveries)").fetchall()}
    except sqlite3.Error:
        return set()


def _count_stale_sending_deliveries(
    conn: sqlite3.Connection,
    *,
    now_ts: float,
    stale_seconds: int = SENDING_STALE_SEC,
) -> int:
    cols = _deliveries_columns(conn)
    if "claimed_at" not in cols and "created_at" not in cols:
        return 0
    now_dt = dt.datetime.fromtimestamp(now_ts, tz=dt.timezone.utc)
    claimed_col = "claimed_at" if "claimed_at" in cols else "NULL"
    created_col = "created_at" if "created_at" in cols else "NULL"
    rows = conn.execute(
        f"SELECT {claimed_col}, {created_col} FROM deliveries WHERE status = 'sending'"
    ).fetchall()
    return sum(
        1
        for claimed_at, created_at in rows
        if DeskDaemon.is_stale_sending_row("sending", claimed_at, created_at, now=now_dt, stale_seconds=stale_seconds)
    )


def load_held_deliveries(
    conn: sqlite3.Connection,
    *,
    now_ts: float,
    limit: int = MAX_HELD_DELIVERIES,
    stale_seconds: int = SENDING_STALE_SEC,
) -> List[Dict[str, Any]]:
    """Oldest-first held / failed / stale-sending deliveries: id, code, owner, subject_preview, reason, attempts, age_s, status."""
    cap = max(0, min(MAX_HELD_DELIVERIES, int(limit)))
    if cap == 0:
        return []
    now_dt = dt.datetime.fromtimestamp(now_ts, tz=dt.timezone.utc)
    cols = _deliveries_columns(conn)
    claimed_col = "d.claimed_at" if "claimed_at" in cols else "NULL"
    rows = conn.execute(
        f"""
        SELECT d.id, d.owner, d.status, d.attempts, d.last_error, d.created_at, {claimed_col}, i.code, i.subject
        FROM deliveries d LEFT JOIN items i ON i.id = d.item_id
        WHERE d.status IN ('held', 'failed', 'sending')
        ORDER BY d.id ASC
        """
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for did, owner, status, attempts, last_error, created_at, claimed_at, code, subject in rows:
        if status == "sending" and not DeskDaemon.is_stale_sending_row(
            status, claimed_at, created_at, now=now_dt, stale_seconds=stale_seconds
        ):
            continue
        try:
            created = dt.datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
            age_s = max(0, int(now_ts - created.timestamp()))
        except (TypeError, ValueError):
            age_s = 0
        subj = "" if str(subject or "") == "[expired past retention]" else _held_preview(subject)
        out.append({
            "id": int(did),
            "code": str(code or "") if re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,4}", str(code or "")) else "",
            "owner": str(owner or "") if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", str(owner or "")) else "",
            "subject_preview": subj,
            "reason": _held_delivery_reason(str(status), str(last_error or ""), int(attempts or 0))[:HELD_PREVIEW_CHARS],
            "attempts": int(attempts or 0),
            "age_s": age_s,
            "status": str(status),
        })
        if len(out) >= cap:
            break
    return out


def working_fleet(fleet: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [agent for agent in fleet if normalize_role_state(agent.get("state"), agent.get("app")) in ("working", "running")]


# One age rule for a hand-set line, in whole days: it dims after a week and leaves the closed row after two.
# A sentence meant for the week never reads as stale within hours of being written.
FOCUS_DIM_AFTER_SECONDS = 7 * 86400
FOCUS_HIDE_AFTER_SECONDS = 14 * 86400
FOCUS_STALL_DROP_AFTER_SECONDS = 4 * 3600


def load_team_priorities(db_path: Optional[Path]) -> Dict[str, Dict[str, str]]:
    """The operator's one-line priority per team ({owner: {"text", "set_at"}}), read-only from the desk's meta
    table. Only the operator's own API writes it (desk_d.set_team_priority); {} when nothing is readable."""
    if not db_path or not Path(db_path).is_file():
        return {}
    try:
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            return focus_state.read_priorities(conn)
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return {}


def team_priority_view(record: Optional[Dict[str, str]], now: float) -> Optional[Dict[str, Any]]:
    """One team's priority as the clients read it: {"text", "set_at", "age_seconds"}; None when unset. A stamp
    that cannot be read (or sits in the future past the skew bound) carries no age, and the line then reads as
    old, so nothing hand-written outlives its evidence."""
    if not record or not record.get("text"):
        return None
    view: Dict[str, Any] = {"text": record["text"], "set_at": record.get("set_at") or ""}
    stamp = _pulse_timestamp(record.get("set_at"))
    if stamp is not None and stamp <= now + POOL_CLOCK_SKEW_SEC:
        view["age_seconds"] = max(0, int(now - stamp))
    return view


def with_team_priority(row: Dict[str, Any], priorities: Dict[str, Dict[str, str]], now: float) -> Dict[str, Any]:
    """A copy of one Pulse row carrying its team's `priority` (team_priority_view), or without the key when unset."""
    view = team_priority_view(priorities.get(str(row.get("owner") or "")), now)
    out = {key: value for key, value in row.items() if key != "priority"}
    if view is not None:
        out["priority"] = view
    return out


def _focus_age_label(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    return f"{hours}h" if hours < 24 else f"{hours // 24}d"


def age_hand_set_focus(entry: Dict[str, Any], *, now: float) -> Dict[str, Any]:
    """Hand-set focus text carries its age: stale (dimmed) after 7 days, and a stall reason older than 4 h is dropped.

    An entry with no readable stamp is treated as old, so nothing hand-written outlives its evidence."""
    out = dict(entry)
    stamp = _pulse_timestamp(entry.get("updated_at"))
    age = max(0, int(now - stamp)) if stamp is not None and stamp <= now + 300 else None
    if age is not None:
        out["set_age_seconds"] = age
    if age is None or age >= FOCUS_DIM_AFTER_SECONDS:
        out["stale"] = True
    if out.get("stall_reason") and (age is None or age >= FOCUS_STALL_DROP_AFTER_SECONDS):
        del out["stall_reason"]
        out["stall_expired"] = True
    return out


def derive_owed_focus(db_path: Optional[Path], *, now: float) -> Optional[Dict[str, Dict[str, List[Dict[str, str]]]]]:
    """Per workspace, straight from the owed list: what it still owes (oldest first) and what it closed
    today with proof. Read-only; None when the desk cannot be read, so callers keep the hand-set lists."""
    if not db_path or not Path(db_path).is_file():
        return None
    import deck_views

    now_dt = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    day_start = dt.datetime.fromtimestamp(now, _PULSE_TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    try:
        # as_uri() percent-encodes the path: a '#' or '?' in a file name must stay part of the name, never start a
        # fragment or a query that would open (or create) some other database without mode=ro.
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3.0)) as conn:
            conn.row_factory = sqlite3.Row
            doc = deck_views.load_owed(conn, now_dt=now_dt)
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        return None
    out: Dict[str, Dict[str, List[Dict[str, str]]]] = {}
    for row in doc["owed"]:
        title = _pulse_text(row.get("subject"), focus_state.FOCUS_TITLE_MAX)
        if not title:
            continue
        queued = {"title": title, "code": str(row["code"])}
        if isinstance(row.get("age_seconds"), int):
            queued["age"] = _focus_age_label(row["age_seconds"])
        out.setdefault(str(row["owner"]), {"queued": [], "shipped": []})["queued"].append(queued)
    for row in doc["closed_24h"]:
        closed_ts = _pulse_timestamp(row.get("closed_at"))
        title = _pulse_text(row.get("subject"), focus_state.FOCUS_TITLE_MAX)
        if row.get("how") != "proof" or not title or closed_ts is None or not day_start <= closed_ts <= now:
            continue
        out.setdefault(str(row["owner"]), {"queued": [], "shipped": []})["shipped"].append(
            {"title": title, "code": str(row["code"]), "age": f"{_focus_age_label(now - closed_ts)} ago"})
    return out


PROJECTS_STALE_AFTER_SECONDS = 2 * 3600
_LANE_NAME_RE = re.compile(r"(?:^|-)lane(?:-|$)")


def _now_group(agent: Dict[str, Any]) -> tuple[str, Optional[str]]:
    """(kind, ticket) for one working terminal: ("ticket", id), ("standing", None) or ("untracked", None).

    The workspace's own ticket label (or a pane name carrying its issue prefix) is the only join key. A role
    labelled standing, the orchestrator, a Project PM, or a named standing role is standing work, not a gap;
    any other terminal with no ticket is untracked."""
    meta = agent.get("ticket_meta") or {}
    ticket = meta.get("ticket") if isinstance(meta.get("ticket"), str) else None
    if ticket:
        return "ticket", ticket.upper()
    owner = str(agent.get("owner") or "")
    name = str(agent.get("name") or "").lower()
    trimmed = name[len(owner) + 1:] if owner and name.startswith(owner + "-") else name
    if meta.get("standing") is True or agent.get("role_kind") in ("orchestrator", "project_pm"):
        return "standing", None
    if agent.get("role_kind") == "standing" and not _LANE_NAME_RE.search(trimmed):
        return "standing", None
    return "untracked", None


def project_feed_view(feed: Dict[str, Any], working: List[Dict[str, Any]], *,
                      priority_set: bool, now: float) -> Dict[str, Any]:
    """The rail's project sections for one workspace, each carrying its own as-of.

    TODAY, NEXT and BLOCKED come from the workspace's feed and are dropped whole when it is stale or unreadable
    (the renderer then reads "stale", never zero). NOW is live and always present; ON YOU is the existing
    for-you count the page already holds."""
    # The feed is only as fresh as its oldest project row; any unrepresentable instant makes it unreadable.
    parsed = focus_state.parse_feed_time(feed.get("as_of")) if isinstance(feed, dict) else None
    rows_at = [focus_state.parse_feed_time(row.get("as_of")) for row in (feed.get("projects") or []) if row.get("as_of")] \
        if parsed is not None else []
    stamp = None if parsed is None or None in rows_at else min([parsed, *rows_at]).timestamp()
    if stamp is not None and max([parsed, *rows_at]).timestamp() - now > focus_state.PROJECTS_FUTURE_SKEW_SECONDS:
        stamp = None  # stamped in the future: unreadable, never fresh with age zero
    state = "unreadable" if stamp is None or feed.get("unreadable") else (
        "stale" if now - stamp >= PROJECTS_STALE_AFTER_SECONDS else "fresh")
    view: Dict[str, Any] = {"state": state, "priority_set": priority_set,
                            "unknown": list(feed.get("unknown") or []) if state != "unreadable" else []}
    if stamp is not None:
        view["as_of"] = focus_state._utc_text(min([parsed, *rows_at]))
        view["age_seconds"] = max(0, int(now - stamp))
        view["source"] = feed.get("source") or ""
    today = dt.datetime.fromtimestamp(now, _PULSE_TZ).date().isoformat()
    rows: List[Dict[str, Any]] = []
    by_ticket: Dict[str, int] = {}
    for index, project in enumerate((feed.get("projects") or []) if state != "unreadable" else []):
        row: Dict[str, Any] = {"id": project["id"], "name": project["name"]}
        if project.get("link"):
            row["link"] = project["link"]
        if state == "fresh":
            # Unknown is authoritative: a section named unknown (for the feed or this project) carries no facts
            # at all, so a stale milestone can never read as overdue and an unread count never as zero.
            unknown = [k for k in focus_state.PROJECT_SECTIONS if k in view["unknown"] or k in (project.get("unknown") or [])]
            if unknown:
                row["unknown"] = unknown
            if "today" in project and "today" not in unknown:
                row["today"] = project["today"]
            if "blocked" not in unknown:
                for key in ("blockers", "blockers_total"):
                    if key in project:
                        row[key] = project[key]
            if "next" in project and "next" not in unknown:
                row["next"] = dict(project["next"])
                if project["next"].get("date") and project["next"]["date"] < today:
                    row["next"]["overdue"] = True
        for ticket in project.get("tickets") or []:
            by_ticket.setdefault(ticket, index)
        rows.append(row)
    view["rows"] = rows
    groups: Dict[tuple, Dict[str, Any]] = {}
    for agent in working:
        kind, ticket = _now_group(agent)
        if kind == "ticket" and ticket in by_ticket:
            key: tuple = ("project", by_ticket[ticket])
            label = rows[by_ticket[ticket]]["name"]
        elif kind == "ticket":
            key, label = ("other", None), "no project"
        else:
            key, label = (kind, None), kind
        group = groups.setdefault(key, {"group": key[0], "name": label, "count": 0, "tickets": []})
        if key[0] == "project":
            group["id"] = rows[key[1]]["id"]
        group["count"] += 1
        if ticket and ticket not in group["tickets"]:
            group["tickets"].append(ticket)
    order = {"project": 0, "other": 1, "standing": 2, "untracked": 3}
    view["now"] = sorted(groups.values(), key=lambda g: (order[g["group"]], next(
        (i for i, r in enumerate(rows) if r["id"] == g.get("id")), 0)))
    return view


def project_live_focus(fleet: List[Dict[str, Any]], manual: Dict[str, Dict[str, Any]],
                       workspace_ids: Container[str], *, now: float,
                       owed: Optional[Dict[str, Dict[str, List[Dict[str, str]]]]] = None,
                       projects: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Dict[str, Any]]:
    """Replace saved running rows with verified work in the current fleet snapshot.

    With ``owed`` (derive_owed_focus), Queued is the workspace's open owed items followed by its hand-set
    entries, and Shipped is exactly what it closed today with proof, so neither list can go stale.

    With ``projects`` (focus_state.load_projects_state), a workspace that publishes project rows gets
    ``entry["projects"]`` (project_feed_view): its DONE and NEXT come from its own feed, so Steer proof-closes
    and its oldest owed card are no longer read as its shipments and its next step: those lists stay as hand-set."""
    focus = {owner: {**age_hand_set_focus(entry, now=now), "running": []} for owner, entry in manual.items()}
    for agent in working_fleet(fleet):
        owner = agent.get("owner")
        if owner not in workspace_ids:
            continue
        entry = focus.setdefault(owner, {"headline": "Live work", "queued": [], "shipped": [], "running": []})
        role = _pulse_text(agent.get("display_label"), focus_state.FOCUS_TITLE_MAX) or "Agent"
        ticket = _pulse_text((agent.get("ticket_meta") or {}).get("ticket"), 20)
        title = f"{ticket} · {role}" if ticket else role
        row = {"title": title[:focus_state.FOCUS_TITLE_MAX].rstrip()}
        for key in ("working_started_at", "state_since_ts"):
            started = _pulse_timestamp(agent.get(key))
            if started is not None and started <= now:
                hours, minutes = divmod(int((now - started) // 60), 60)
                row["elapsed"] = f"{hours}h {minutes}m" if hours else f"{minutes}m"
                break
        model = steer_config.normalize_model(agent.get("model"))
        if model:
            row["model"] = model
        app = _process_name(agent.get("app"))
        if app in steer_config.MODEL_APPS or normalize_local_app(app) in steer_config.MODEL_APPS:
            row["app"] = app
        entry["running"].append(row)
    # A readable ledger is the authority for every workspace, the ones it has no rows for included: "nothing closed
    # today" clears a hand-set Shipped list exactly as three closes would replace it. Only an unreadable desk
    # (owed is None) leaves the hand-set lists alone.
    nothing: Dict[str, List[Dict[str, str]]] = {"queued": [], "shipped": []}
    feeds = projects or {}
    for owner, feed in feeds.items():
        if owner not in workspace_ids:
            continue
        entry = focus.setdefault(owner, {"headline": "Projects", "queued": [], "shipped": [], "running": []})
        working = [a for a in working_fleet(fleet) if a.get("owner") == owner]
        try:
            entry["projects"] = project_feed_view(feed, working, priority_set=owner in manual, now=now)
        except Exception:  # defense in depth: one feed can never take the snapshot down, and it reads stale
            entry["projects"] = project_feed_view(focus_state.UNREADABLE, working, priority_set=owner in manual, now=now)
    for owner in ([] if owed is None else list(dict.fromkeys([*focus, *owed]))):
        if owner in feeds:
            continue
        rows = owed.get(owner) or nothing
        if owner not in workspace_ids or (owner not in focus and not rows["queued"] and not rows["shipped"]):
            continue
        entry = focus.setdefault(owner, {"headline": "Owed work", "queued": [], "shipped": [], "running": []})
        derived = {row["title"].casefold() for row in rows["queued"]}
        hand_set = [row for row in entry.get("queued") or [] if str(row.get("title") or "").casefold() not in derived]
        entry["queued"] = (rows["queued"] + hand_set)[:focus_state.FOCUS_QUEUED_MAX]
        entry["shipped"] = rows["shipped"][:focus_state.FOCUS_SHIPPED_MAX]
    return focus


def collect_snapshot(
    db_path: Optional[Path] = None,
    *,
    force: bool = False,
    probe_agents: bool = True,
    quota_dir: Path = QUOTA_DIR,
    allow_bg_refresh: bool = True,
) -> Dict[str, Any]:
    cache_key = (db_path, probe_agents, quota_dir)
    cached = _CACHE
    if not force and cached.get("key") == cache_key and (
        time.monotonic() - cached["at"] >= _CACHE_TTL_SEC or _CACHE_LOCK.locked()
    ):
        # Stale-while-revalidate: a dated snapshot now (its collected_at stays honest) and at most one
        # background refresh. Only a first collect or an explicit refresh (force) waits for probes.
        if time.monotonic() - cached["at"] >= _CACHE_TTL_SEC:
            _kick_snapshot_refresh(cache_key)
        snap = dict(cached["data"])
    else:
        with _CACHE_LOCK:
            snap = dict(_collect_system_snapshot(cache_key, force=force, allow_bg_refresh=allow_bg_refresh))

    snap["boxes"] = load_boxes_state()
    snap["system_owner"] = _STEER_CFG.get("system_owner")

    # Always read fresh delivery, attachment & push receipt counts from SQLite (<1ms)
    queue = {
        "queued": 0,
        "stale_queued": 0,
        "held": 0,
        "failed": 0,
        "stale_sending": 0,
        "push_uncertain": 0,
        "push_failed": 0,
        "att_uncertain": 0,
        "att_failed": 0,
    }
    held_rows: List[Dict[str, Any]] = []
    steer_counts: Dict[str, int] = {}
    if db_path and Path(db_path).is_file():
        try:
            now_ts = time.time()
            with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3.0)) as conn:
                for st, cnt in conn.execute("SELECT status, COUNT(*) FROM deliveries WHERE status IN ('queued','held','failed') GROUP BY status"):
                    queue[st] = cnt
                try:
                    queue["stale_queued"] = conn.execute(
                        "SELECT COUNT(*) FROM deliveries WHERE status = 'queued' AND julianday(created_at) < julianday(?, 'unixepoch') - 10.0/1440",
                        (now_ts,),
                    ).fetchone()[0]
                except sqlite3.Error:
                    pass
                try:
                    queue["stale_sending"] = _count_stale_sending_deliveries(conn, now_ts=now_ts)
                except sqlite3.Error:
                    queue["stale_sending"] = 0
                try:
                    has_items = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'"
                    ).fetchone()
                    if has_items:
                        for own, cnt in conn.execute(
                            "SELECT owner, COUNT(*) FROM items WHERE status = 'open' GROUP BY owner"
                        ):
                            k = str(own or "")  # as stored: a retired `Ops` is never counted into today's `ops`
                            if k:
                                steer_counts[k] = int(cnt or 0)
                except sqlite3.Error:
                    steer_counts = {}
                has_push = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='push_deliveries'"
                ).fetchone()
                if has_push:
                    push_cols = {
                        str(r[1])
                        for r in conn.execute("PRAGMA table_info(push_deliveries)")
                    }
                    if {"endpoint", "created_at", "pushed_at"} <= push_cols:
                        push_rows = conn.execute(
                            """
                            SELECT d.state, COUNT(*)
                            FROM push_deliveries d
                            LEFT JOIN (
                                SELECT endpoint, MAX(COALESCE(pushed_at, created_at)) AS last_ok
                                FROM push_deliveries
                                WHERE state = 'pushed'
                                GROUP BY endpoint
                            ) ok ON ok.endpoint = d.endpoint
                            WHERE d.state IN ('uncertain', 'failed')
                              AND (ok.last_ok IS NULL OR d.created_at >= ok.last_ok)
                            GROUP BY d.state
                            """
                        )
                    else:
                        push_rows = conn.execute(
                            "SELECT state, COUNT(*) FROM push_deliveries WHERE state IN ('uncertain','failed') GROUP BY state"
                        )
                    for st, cnt in push_rows:
                        if st == "uncertain":
                            queue["push_uncertain"] = cnt
                        elif st == "failed":
                            queue["push_failed"] = cnt
                has_att = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachment_deliveries'"
                ).fetchone()
                if has_att:
                    for st, cnt in conn.execute("SELECT status, COUNT(*) FROM attachment_deliveries WHERE status IN ('uncertain','failed') GROUP BY status"):
                        if st == "uncertain":
                            queue["att_uncertain"] = cnt
                        elif st == "failed":
                            queue["att_failed"] = cnt
                if queue["held"] or queue["failed"] or queue["stale_sending"]:
                    try:
                        held_rows = load_held_deliveries(conn, now_ts=now_ts)
                    except sqlite3.Error:
                        held_rows = []  # an older schema never hides the counts above
        except sqlite3.Error:
            pass
    snap["queue"] = queue
    snap["held_deliveries"] = held_rows
    snap["steer_counts"] = steer_counts
    manual_focus = focus_state.load_focus_state(
        Path(db_path).parent if db_path else None,
        allowed_owners=list(_WORKSPACES_BY_ID.keys()),
    )
    focus_now = time.time()
    # The operator's local store, then each workspace account's own export (which wins for its owner). Either
    # one that exists but cannot be trusted maps its owner to unreadable, so the team never drops back silently.
    project_feeds = focus_state.load_all_projects(Path(db_path).parent if db_path else None, _RT_CFG.get("routines"),
                                                  allowed_owners=list(_WORKSPACES_BY_ID.keys()))
    focus_map = project_live_focus(snap["fleet"], manual_focus, _WORKSPACES_BY_ID, now=focus_now,
                                   owed=derive_owed_focus(db_path, now=focus_now), projects=project_feeds)
    snap["focus"] = focus_map
    if isinstance(snap.get("pulse"), list):
        fresh_cards = _pulse_cards(db_path, focus_now) if db_path else None
        priorities = load_team_priorities(db_path)
        snap["pulse"] = [
            with_team_priority(row if fresh_cards is None else with_team_waiting(row, fresh_cards, focus_now),
                               priorities, focus_now) if isinstance(row, dict) else row
            for row in snap["pulse"]]
    if focus_map and isinstance(snap.get("pulse"), list):
        enriched_pulse = []
        for row in snap["pulse"]:
            if isinstance(row, dict):
                own = str(row.get("owner") or "").strip().lower()
                if own in focus_map:
                    copy_row = dict(row)
                    copy_row["focus"] = focus_map[own]
                    enriched_pulse.append(copy_row)
                    continue
            enriched_pulse.append(row)
        snap["pulse"] = enriched_pulse

    alerts: List[str] = []
    scopes: List[str] = []
    machine = snap["machine"]
    psi = machine.get("psi") or {}
    avail_gb = machine.get("ram", {}).get("avail_gb")
    swap_pct = machine["swap"]["used_pct"]
    if psi.get("level") in ("warn", "crit"):
        _, metric = memory_pressure_signal(psi["some_avg60"], psi.get("full_avg60") or 0.0)
        suffix = " (full stall)" if metric == "full" else ""
        alerts.append(f"{HOST_LABEL} memory pressure {psi[metric + '_avg60']:.1f}%{suffix}")
    elif avail_gb is not None and avail_gb < 4.0:
        alerts.append(f"{HOST_LABEL} RAM low ({avail_gb:.1f} GB free)")
    elif not (psi.get("level") == "ok" and avail_gb is not None and avail_gb >= 4.0):
        if swap_pct is not None and swap_pct >= 95 and ((avail_gb is not None and avail_gb < 6.0) or (psi.get("some_avg60") or 0) >= 1.0):
            alerts.append(f"{HOST_LABEL} swap under pressure ({swap_pct:.0f}%)")
    for dk in machine["disks"]:
        if dk["used_pct"] >= 85:
            alerts.append(f"Disk {dk['mount']} at {dk['used_pct']:.0f}%")
    scopes.extend([SCOPE_MACHINE] * (len(alerts) - len(scopes)))
    # Pool usage meters already display exact limits & red/amber bars; keep top alerts for distinct actionable issues only
    blocked = [
        f"{a.get('team_label') or a.get('owner', '').title()} {a.get('display_label') or a['name']}"
        for a in snap["fleet"]
        if a["state"] == "blocked"
    ]
    if blocked:
        alerts.append(f"Blocked: {', '.join(blocked)}")
        scopes.append(SCOPE_FLEET)
    stuck_total = queue["held"] + queue["failed"] + queue["stale_sending"]
    if stuck_total:
        alerts.append(stuck_deliveries_alert_text(stuck_total))
    if queue["stale_queued"]:
        alerts.append(f"{queue['stale_queued']} queued delivery(s) waiting over 10 minutes")
    if queue["push_uncertain"]:
        alerts.append(f"{queue['push_uncertain']} uncertain push receipt(s)")
    if queue["att_uncertain"]:
        alerts.append(f"{queue['att_uncertain']} uncertain attachment receipt(s)")
    if queue["att_failed"]:
        alerts.append(f"{queue['att_failed']} failed attachment(s)")
    scopes.extend([SCOPE_MACHINE] * (len(alerts) - len(scopes)))

    incident_watch = snap.get("incident_watch")
    if incident_watch is None:
        incident_watch = snap["incident_watch"] = collect_incident_watch()
    alert_levels = ["warn"] * len(alerts)
    # Spend-cap pools are excluded from the headline agent-quota bar, so surface warn/crit directly in Needs you.
    for p in snap.get("pools") or []:
        if not isinstance(p, dict) or p.get("stale") is True:
            continue
        is_spend = (
            str(p.get("pool_kind") or "").strip().lower() == "spend_cap"
            or p.get("rollup") is False
            or str(p.get("unit") or "").strip().lower() in ("usd", "$", "currency")
        )
        if not is_spend:
            continue
        pct = _pulse_number(p.get("used_pct") if p.get("used_pct") is not None else p.get("pct"))
        if pct is not None and pct >= 80.0:
            p_label = str(p.get("label") or p.get("name") or p.get("id") or "Spend cap").strip()
            alerts.append(f"{p_label} spend cap at {pct:.0f}%")
            alert_levels.append("crit" if pct >= 95.0 else "warn")
            scopes.append(SCOPE_MACHINE)
    # HS86 (D108): dead orchestrators and bare-shell roles lead the alert list.
    fleet_alerts = fleet_health_alerts(snap["fleet"])
    alerts[:0] = [text for _, text in fleet_alerts]
    alert_levels[:0] = [level for level, _ in fleet_alerts]
    scopes[:0] = [SCOPE_FLEET] * len(fleet_alerts)
    for level, text, scope in incident_watch_alerts_scoped(incident_watch):
        alerts.append(text)
        alert_levels.append(level)
        scopes.append(scope)

    snap["alerts"] = alerts
    snap["alert_levels"] = alert_levels
    snap["level"] = "crit" if "crit" in alert_levels else ("warn" if alerts else "ok")
    apply_alert_scopes(snap, scopes)
    return snap


if __name__ == "__main__":
    import sys
    if "--refresh-agy" in sys.argv:
        res = probe_antigravity_quota(write_file=True)
        print(json.dumps(res or {"error": "agy usage probe failed"}, indent=2))
    else:
        print(json.dumps(collect_snapshot(force=True), indent=2))
