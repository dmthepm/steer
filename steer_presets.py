"""Steer preset routines: built-in weekly routines with six allowlisted schedule slots.

Each weekly preset has a 0-token read-only preflight (exit 10 when quiet) in front of
a bundled skill that sends at most one card per run and never mutates without a 1-tap approval. The PWA sends only
a preset id from ``PRESET_SPECS`` plus ``{enabled: bool, slot: <PRESET_SLOTS id>}``: never a cron string, command,
path, prompt or skill name. The native runner reads the same ``meta['routine_presets']`` row:
``{"<id>": {"enabled": bool, "slot": "<slot_id>", "updated_at": "<ISO>"}}``. Stdlib only.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import steer_config
from steer_guards import GUARD_SPECS

ROUTINE_PRESETS_META_KEY = "routine_presets"
# Preset rows use this pseudo-owner in the Routine Inspector (`GET /api/routine/steer/<id>`).
PRESET_OWNER = "steer"
PRESET_PATCH_FIELDS = frozenset({"enabled", "slot"})
# Steer's own bundled skills: a server-side fallback root for the allowlisted preset skills only.
BUNDLED_SKILLS_DIR = Path(__file__).resolve().parent / "skills"

# Display order matters: the PWA lists slots and presets exactly in this order.
PRESET_SLOTS: tuple = (
    {"id": "sun_1730", "cron": "30 17 * * 0", "label": "Sun 5:30 PM"},
    {"id": "sun_1800", "cron": "0 18 * * 0", "label": "Sun 6:00 PM"},
    {"id": "sun_1900", "cron": "0 19 * * 0", "label": "Sun 7:00 PM"},
    {"id": "mon_0800", "cron": "0 8 * * 1", "label": "Mon 8:00 AM"},
    {"id": "fri_1700", "cron": "0 17 * * 5", "label": "Fri 5:00 PM"},
    {"id": "sat_1000", "cron": "0 10 * * 6", "label": "Sat 10:00 AM"},
)

PRESET_SPECS: tuple = (
    {
        "id": "balance-deck-curate",
        "title": "Refresh balance cards based on feedback",
        "subtitle": "Refreshes homescreen cards from your votes",
        "default_enabled": True,
        "default_slot": "sun_1800",
        "skill": "balance-deck-curate",
        "preflight": ("balance-deck-stats", "--preflight"),
    },
    {
        "id": "evenings-back",
        "title": "Audit pushes that interrupted your evening",
        "subtitle": "Audits phone pushes after quiet hours",
        "default_enabled": True,
        "default_slot": "sun_1730",
        "skill": "evenings-back",
        "preflight": ("evening-stats", "--days", "7", "--preflight"),
    },
    {
        "id": "stale-queue-sweep",
        "title": "Bundle cards untouched for a week",
        "subtitle": "Bundles items untouched 7+ days for cleanup",
        "default_enabled": False,
        "default_slot": "mon_0800",
        "skill": "stale-queue-sweep",
        "preflight": ("stale-queue-stats", "--days", "7", "--preflight"),
    },
    {
        "id": "curate-reading-mix",
        "title": "Refresh Reading Mix",
        "subtitle": "Proposes a reading refresh when the stash runs low",
        "default_enabled": False,
        "default_slot": "sun_1900",
        "skill": "curate-reading-mix",
        "preflight": ("reading-mix", "--preflight"),
    },
    {"id": "patch-check", "title": "Review local OS patches",
     "subtitle": "Skips only with fresh clean local evidence", "default_enabled": False,
     "default_slot": "mon_0800", "skill": "patch-check", "preflight": ("host-updates", "--json")},
    {"id": "product-council", "title": "Review the week for one thing to remove",
     "subtitle": "Sends a card only to propose a removal", "default_enabled": False,
     "default_slot": "sun_1900", "skill": "product-council",
     "preflight": ("product-council-stats", "--days", "7", "--preflight")},
)

SLOTS_BY_ID: Dict[str, Dict[str, str]] = {s["id"]: s for s in PRESET_SLOTS}
WEEKLY_SPECS = PRESET_SPECS
# Guards start off, except the daily release check: a new install should hear about a newer release.
# Any stored choice for a guard (on or off) wins over this default.
GUARDS_ON_BY_DEFAULT = frozenset({"release-updates"})
PRESET_SPECS = PRESET_SPECS + tuple({**s, "default_enabled": s["id"] in GUARDS_ON_BY_DEFAULT, "default_slot": "mon_0800",
                                     "skill": "", "preflight": ()} for s in GUARD_SPECS)

SPECS_BY_ID: Dict[str, Dict[str, Any]] = {s["id"]: s for s in PRESET_SPECS}
PRESET_IDS: tuple = tuple(s["id"] for s in PRESET_SPECS)
SLOT_IDS: tuple = tuple(s["id"] for s in PRESET_SLOTS)
PREFLIGHT_EXIT_QUIET = 10


def is_preset_ref(owner: Any, rid: Any) -> bool:
    return owner == PRESET_OWNER and isinstance(rid, str) and rid in SPECS_BY_ID


def slot_views() -> List[Dict[str, str]]:
    return [dict(s) for s in PRESET_SLOTS]


def _default_entry(spec: Dict[str, Any]) -> Dict[str, Any]:
    return {"enabled": spec["default_enabled"], "slot": spec["default_slot"], "updated_at": None}


def _is_valid_updated_at(ts: Any) -> bool:
    if not isinstance(ts, str) or len(ts) != 20:
        return False
    try:
        dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def resolve_routine_presets(stored: Any) -> Dict[str, Dict[str, Any]]:
    """Read the stored meta value (JSON text or dict) into the full ``{id: {enabled, slot, updated_at}}``
    map for every allowlisted preset, failing closed on malformed persisted data without raising.

    - Absent row (``stored is None``) or absent preset/field: uses that preset's shipped default.
    - An explicit null timestamp marks an untouched guard snapshot. A missing timestamp has no such meaning.
    - Corrupt top-level row or malformed preset entry (non-dict, non-bool ``enabled``, non-str or unknown
      ``slot`` including unhashable JSON types like ``[]``/``{}``): forces ``enabled=False`` (aligned with
      the scheduler's fail-closed skip) and safe default slot so reads and authenticated PUT repair never crash.
    """
    if stored is None:
        return {spec["id"]: _default_entry(spec) for spec in PRESET_SPECS}
    raw: Any = stored
    if isinstance(stored, (str, bytes)):
        try:
            raw = json.loads(stored)
        except (TypeError, ValueError, RecursionError):
            raw = None
    if not isinstance(raw, dict):
        return {spec["id"]: {**_default_entry(spec), "enabled": False} for spec in PRESET_SPECS}
    out: Dict[str, Dict[str, Any]] = {}
    for spec in PRESET_SPECS:
        pid = spec["id"]
        entry = _default_entry(spec)
        if pid not in raw:
            out[pid] = entry
            continue
        got = raw[pid]
        if not isinstance(got, dict):
            entry["enabled"] = False
            out[pid] = entry
            continue
        malformed = False
        if "enabled" in got:
            if type(got["enabled"]) is bool:
                entry["enabled"] = got["enabled"]
            else:
                malformed = True
        if "slot" in got:
            slot_val = got["slot"]
            if isinstance(slot_val, str) and slot_val in SLOTS_BY_ID:
                entry["slot"] = slot_val
            else:
                malformed = True
        ts = got.get("updated_at")
        if ts is not None:
            if _is_valid_updated_at(ts):
                entry["updated_at"] = ts
            else:
                malformed = True
        elif "updated_at" in got and pid in GUARDS_ON_BY_DEFAULT:
            # Saving another preset also saved the old shipped default for this untouched guard.
            entry["enabled"] = spec["default_enabled"]
        if malformed:
            entry["enabled"] = False
        out[pid] = entry
    return out


def validate_preset_patch(preset_id: Any, patch: Any) -> Dict[str, Any]:
    """Strict PWA patch: a known preset id and a non-empty ``{enabled?: bool, slot?: <slot id>}``. Raises ValueError."""
    if not isinstance(preset_id, str) or preset_id not in SPECS_BY_ID:
        raise ValueError("unknown preset")
    if SPECS_BY_ID[preset_id].get("read_only"):
        raise ValueError("guard is configured outside Steer")
    if preset_id in {s["id"] for s in GUARD_SPECS} and isinstance(patch, dict) and "slot" in patch:
        raise ValueError("guard schedule is fixed")
    if not isinstance(patch, dict) or not patch:
        raise ValueError("expected {enabled?, slot?}")
    extra = set(patch) - PRESET_PATCH_FIELDS
    if extra:
        raise ValueError("preset patch accepts only enabled and slot")
    clean: Dict[str, Any] = {}
    if "enabled" in patch:
        if not isinstance(patch["enabled"], bool):
            raise ValueError("enabled must be true or false")
        clean["enabled"] = patch["enabled"]
    if "slot" in patch:
        if not isinstance(patch["slot"], str) or patch["slot"] not in SLOTS_BY_ID:
            raise ValueError("unknown slot")
        clean["slot"] = patch["slot"]
    return clean


def stored_presets_problem(stored: Any) -> Optional[str]:
    """Why a stored routine_presets value is not well formed, else None. An absent row (None) is well formed: it
    means the shipped defaults. resolve_routine_presets still reads a malformed value as disabled (the scheduler's
    fail-closed skip); this lets a readiness check say the enabled set could not be determined instead."""
    if stored is None:
        return None
    raw: Any = stored
    if isinstance(stored, (str, bytes)):
        try:
            raw = json.loads(stored)
        except (TypeError, ValueError, RecursionError):
            return "preset settings are not valid JSON"
    if not isinstance(raw, dict):
        return "preset settings are not an object"
    for pid in sorted(set(raw) & set(SPECS_BY_ID)):
        got = raw[pid]
        if not isinstance(got, dict):
            return f"settings for {pid} are not an object"
        if "enabled" in got and type(got["enabled"]) is not bool:
            return f"settings for {pid} have a malformed enabled flag"
        if "slot" in got and not (isinstance(got["slot"], str) and got["slot"] in SLOTS_BY_ID):
            return f"settings for {pid} name an unknown slot"
        if got.get("updated_at") is not None and not _is_valid_updated_at(got["updated_at"]):
            return f"settings for {pid} have a malformed updated_at timestamp"
    return None


def read_stored_presets(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (ROUTINE_PRESETS_META_KEY,)).fetchone()
    except sqlite3.Error:
        row = None
    return resolve_routine_presets(row[0] if row is not None else None)


def preset_timezone(conn: sqlite3.Connection) -> str:
    """The FYI quiet-hours timezone (the operator's evening clock), else the host zone."""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (steer_config.FYI_QUIET_META_KEY,)).fetchone()
    except sqlite3.Error:
        row = None
    try:
        return steer_config.load_fyi_quiet_hours(row[0] if row is not None else None)["timezone"]
    except Exception:
        return steer_config.system_timezone_name()


def _iso(ts: dt.datetime) -> str:
    return ts.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def next_slot_run(slot_id: str, tz_name: str, now_ts: float) -> Optional[str]:
    """Next weekly occurrence of an allowlisted slot in ``tz_name``, as ISO UTC."""
    slot = SLOTS_BY_ID.get(slot_id)
    if slot is None:
        return None
    minute, hour, _dom, _mon, dow = slot["cron"].split()
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = dt.timezone.utc
    now_local = dt.datetime.fromtimestamp(now_ts, tz)
    ahead = ((int(dow) - 1) % 7 - now_local.weekday()) % 7  # cron 0=Sun; Python Monday=0
    day = now_local.date() + dt.timedelta(days=ahead)
    cand = dt.datetime(day.year, day.month, day.day, int(hour), int(minute), tzinfo=tz)
    if cand <= now_local:
        day += dt.timedelta(days=7)
        cand = dt.datetime(day.year, day.month, day.day, int(hour), int(minute), tzinfo=tz)
    return _iso(cand)


def _runtime_match(spec: Dict[str, Any], runtime_rows: Any) -> Dict[str, Any]:
    """The native or external runner's state row for this preset (same id, same or no skill), if it reports one."""
    for r in runtime_rows if isinstance(runtime_rows, list) else []:
        if isinstance(r, dict) and r.get("id") == spec["id"] and r.get("skill") in ("", None, spec["skill"]):
            return r
    return {}


def is_preset_runtime_row(row: Any) -> bool:
    """A runner row that materializes a preset (shown in Steer presets, so not repeated in Routines)."""
    spec = SPECS_BY_ID.get(row.get("id")) if isinstance(row, dict) else None
    return bool(spec) and row.get("skill") in ("", None, spec["skill"])


def preset_routine_rows(stored: Dict[str, Dict[str, Any]], *, tz_name: str, now_ts: Optional[float] = None,
                        runtime_rows: Any = None) -> List[Dict[str, Any]]:
    """Every preset as a row in the exact ``collect_routines()`` shape (owner ``steer``) plus its preset fields,
    so the Routine Inspector reads presets like any other routine."""
    now = dt.datetime.now(dt.timezone.utc).timestamp() if now_ts is None else float(now_ts)
    rows: List[Dict[str, Any]] = []
    for spec in WEEKLY_SPECS:
        entry = stored.get(spec["id"]) or _default_entry(spec)
        slot = SLOTS_BY_ID[entry["slot"]]
        rt = _runtime_match(spec, runtime_rows)
        status = rt.get("status") if isinstance(rt.get("status"), str) and rt.get("status") != "disabled" else ""
        rows.append({
            "id": spec["id"],
            "owner": PRESET_OWNER,
            "mode": "routine",
            "schedule": slot["cron"],
            "timezone": tz_name,
            "skill": spec["skill"],
            "enabled": entry["enabled"],
            "expires": None,
            "status": (status or "scheduled") if entry["enabled"] else "disabled",
            "next_run_at": next_slot_run(slot["id"], tz_name, now) if entry["enabled"] else None,
            "last_run_at": rt.get("last_run_at") if isinstance(rt.get("last_run_at"), str) else None,
            "kind": "cli_skill",
            "has_preflight": True,
            "script_name": {"curate-reading-mix": "reading_mix_fetch.py", "patch-check": "host_updates.py"}.get(spec["id"], "desk_d.py"),
            "template": "",
            "on_change": False,
            "max_minutes": None,
            "preset": True,
            "title": spec["title"],
            "subtitle": spec["subtitle"],
            "slot": slot["id"],
            "slot_label": slot["label"],
            "cadence": "Weekly",
            "preflight": "host_updates.preflight" if spec["id"] == "patch-check" else "reading_mix_fetch.py --preflight" if spec["id"] == "curate-reading-mix" else " ".join(("desk_d.py",) + spec["preflight"]),
            "updated_at": entry["updated_at"],
        })
    return rows


def _plural(n: int, word: str, plural: str = "") -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _hour_label(hour: int) -> str:
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def _balance_status(s: Dict[str, Any]) -> tuple:
    if not s["needs_curate"]:
        return "Deck is fresh · skips quietly", True
    if s["votes_7d"]:
        lead = f"{_plural(s['votes_7d'], 'vote')} this week, {s['hidden_7d']} hidden"
    elif s["deck_age_days"] is None:
        lead = "No custom deck yet"
    elif s["visible_cards"] < 12:
        lead = f"Only {_plural(s['visible_cards'], 'card')} showing"
    else:
        lead = f"Deck is {s['deck_age_days']} days old"
    return f"{lead} · next run proposes 1 refresh", False


def _evening_status(s: Dict[str, Any]) -> tuple:
    n = s["evening_pushes"]
    if not n:
        return f"Skips when no phone push rang after {_hour_label(s['start_hour'])}", True
    return f"{_plural(n, 'evening push', 'evening pushes')} in 7d", False


def _council_status(s: Dict[str, Any]) -> tuple:
    if not s["has_signal"]:
        return "No dumps or wake failures this week, so it would skip", True
    parts = [_plural(s["dump_count"], "dump")] if s["dump_count"] else []
    if s["wake_failures"]:
        parts.append(_plural(s["wake_failures"], "wake failure"))
    return f"{' and '.join(parts)} in {s['days']}d to review", False


def _stale_status(s: Dict[str, Any]) -> tuple:
    n = s.get("actionable_count", s["stale_count"])
    if not n:
        kept = s.get("parked_count", 0)
        if kept:
            return f"Nothing to clear ({_plural(kept, 'saved action')} kept), so it would skip", True
        return f"Nothing older than {s['days']} days today, so it would skip", True
    return f"{_plural(n, 'item')} untouched {s['days']}+ days", False


def build_preset_views(conn: sqlite3.Connection, *, now_ts: Optional[float] = None,
                       balance_deck_path: Optional[Path] = None, runtime_rows: Any = None, config=None, demo=False) -> List[Dict[str, Any]]:
    """Preset rows plus a live, grounded one-line status from the same read-only stats the preflights use.

    ``status_line`` is what the next run would do today; ``would_skip`` is True when its preflight would exit 10.
    A stats failure degrades to a neutral line and never breaks the list.
    """
    import desk_d  # lazy: desk_d imports this module for its meta validators

    import preset_runner
    if not demo:
        try:
            runtime_rows = list(preset_runner.read_runs(conn).values()) + list(runtime_rows or [])
        except (sqlite3.Error, ValueError):
            pass
    now = dt.datetime.now(dt.timezone.utc).timestamp() if now_ts is None else float(now_ts)
    rows = preset_routine_rows(read_stored_presets(conn), tz_name=preset_timezone(conn), now_ts=now,
                               runtime_rows=runtime_rows)
    import reading_mix_fetch
    db_file = conn.execute("PRAGMA database_list").fetchone()[2]
    reading_root = Path(db_file).parent if db_file else Path(".")
    import host_updates
    probes = {
        "patch-check": (lambda: {"rc": host_updates.preflight(reading_root, now)},
                        lambda s: ("Local evidence clean · skips quietly", True) if s["rc"] == 10
                        else ("Local patches need review or fresh evidence", False)),
        "curate-reading-mix": (lambda: {"rc": reading_mix_fetch.preflight_status(reading_root)[0]},
                               lambda s: ("Stash is fresh · skips quietly", True) if s["rc"] == 10
                               else ("Reading refresh available", False)),
        "balance-deck-curate": (lambda: desk_d.balance_deck_stats(conn, days=7, deck_path=balance_deck_path,
                                                                  now_ts=now), _balance_status),
        "evenings-back": (lambda: desk_d.evening_push_stats(conn, days=7, now_ts=now), _evening_status),
        "stale-queue-sweep": (lambda: desk_d.stale_queue_stats(conn, days=7, now_ts=now), _stale_status),
        "product-council": (lambda: desk_d.product_council_stats(conn, days=7, now_ts=now), _council_status),
    }
    for row in rows:
        probe, summarize = probes[row["id"]]
        try:
            row["status_line"], row["would_skip"] = summarize(probe())
        except Exception:
            row["status_line"], row["would_skip"] = "Status unavailable right now", None
    import steer_guards
    rows.extend(steer_guards.rows(read_stored_presets(conn), config or steer_config.get_config(), now, demo=demo))
    for row in rows:
        rt = _runtime_match(SPECS_BY_ID[row["id"]], runtime_rows)
        if rt:
            row["last_run_at"] = rt.get("last_run_at")
            row["last_result"] = rt.get("last_result")
            if row["enabled"]:
                row["status"] = rt.get("status", row["status"])
    return rows
