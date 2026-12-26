"""Machine tile adapter (Issue #4, slice S4).

Turns today's System readers (pools, host vitals, Incident Watch health, Steer's own delivery
queue) into one normalized, additive ``tiles[]`` list for ``/api/system``. Every surface renders
the same tile anatomy, so a later Glass-in producer (``POST /api/tiles``) becomes a data change,
not a UI change. Existing ``/api/system`` fields are never removed or rewritten here.

Tile shape (all strings bounded, every key always present)::

    { id, group, source, label, value, unit, pct, level, detail, more, reset_at, provider,
      stale, age_sec, action }

- ``group``: one of TILE_GROUPS (``capacity``, ``host``, ``routines``, ``watchers``, ``service``,
  ``other``).
- ``level``: one of TILE_LEVELS (``ok``, ``warn``, ``crit``, ``unknown``). A stale tile is always
  ``unknown``: Steer never shows a stale green.
- ``pct``: ``None`` or a float clamped to 0..100.
- ``more``: up to 4 short lines shown when a tile is tapped open.
- ``action``: ``None`` or ``{kind: "steer", label, owner, prefill}``: a read-only nudge that only
  pre-fills the Brain Dump composer for a workspace; Steer never writes routine state.

Optional keys, present only when set (HS262 multi-tank Codex tile):

- ``subvalue``: a short quiet readout beside the value (<= 40 chars).
- ``segments``: 2..6 tanks ``{kind: "active"|"reserve", pct, pace_pct, label, sub}`` drawn as one
  segmented bar instead of the single ``pct`` bar.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

TILE_GROUPS = (
    ("capacity", "Capacity"),
    ("host", "Host"),
    ("routines", "Routines"),
    ("watchers", "Watchers"),
    ("service", "Steer service"),
    ("other", "Other boxes"),
)
TILE_GROUP_IDS = tuple(g for g, _ in TILE_GROUPS)
TILE_LEVELS = ("ok", "warn", "crit", "unknown")
TILE_PROVIDERS = ("claude", "codex", "agy", "jev")
POOL_KINDS = ("agent_quota", "spend_cap")
LOCAL_SOURCE = "local"

_LABEL_MAX = 40
_VALUE_MAX = 32
_DETAIL_MAX = 80
_MORE_MAX = 4
_SUBVALUE_MAX = 40
_VITAL_MAX = 12
_SEG_MAX = 6
_SEG_TEXT_MAX = 32
_SEG_RESERVE_MAX = 4
_ID_RE = re.compile(r"[^a-z0-9]+")
_OWNER_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
_PREFILL_MAX = 200
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")


def _text(value: Any, limit: int) -> str:
    s = _CTRL_RE.sub(" ", str(value if value is not None else "")).strip()
    s = re.sub(r" {2,}", " ", s)
    return s if len(s) <= limit else s[: max(1, limit - 1)].rstrip() + "…"


def _slug(value: Any) -> str:
    s = _ID_RE.sub("-", str(value or "").lower()).strip("-")
    return s[:48] or "x"


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _pct(value: Any) -> Optional[float]:
    n = _num(value)
    return None if n is None else round(min(100.0, max(0.0, n)), 1)


def _fmt_pct(p: float) -> str:
    return f"{p:.1f}%" if p % 1 else f"{p:.0f}%"


def quota_display(remaining, *, limit_reached=False):
    if type(remaining) not in (int, float) or not 0 <= remaining <= 1:
        return {"used_pct": None, "used": "Exhausted", "left": "exhausted", "exhausted": True} if limit_reached else None
    exhausted = limit_reached or remaining == 0
    used = 100.0 if remaining == 0 else (1000 - max(1, math.ceil(remaining * 1000 - 1e-12))) / 10
    left = "exhausted" if exhausted else "<1% left" if remaining < 0.01 else f"{math.floor(remaining * 100 + 1e-13)}% left"
    return {"used_pct": used, "used": _fmt_pct(used), "left": left, "exhausted": exhausted}


def _duration(secs: float) -> str:
    s = max(0, int(secs))
    if s < 60:
        return "<1m"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        h, m = divmod(s // 60, 60)
        return f"{h}h {m}m" if m and h < 10 else f"{h}h"
    d, h = divmod(s // 3600, 24)
    return f"{d}d {h}h" if h and d < 10 else f"{d}d"


def _parse_iso(value: Any) -> Optional[float]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        ts = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=dt.timezone.utc)
        utc_dt = ts.astimezone(dt.timezone.utc)
        epoch = utc_dt.timestamp()
        dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    return epoch


def _action(raw: Any) -> Optional[Dict[str, str]]:
    """Strict tile action: only ``{"kind": "steer", label, owner, prefill}`` survives, else None."""
    if not isinstance(raw, dict) or raw.get("kind") != "steer":
        return None
    owner = raw.get("owner")
    prefill = raw.get("prefill")
    if not isinstance(owner, str) or not _OWNER_RE.match(owner) or not isinstance(prefill, str):
        return None
    clean = re.sub(r" {2,}", " ", _CTRL_RE.sub(" ", prefill)).lstrip()[:_PREFILL_MAX]
    if not clean.strip():
        return None
    label = _text(raw.get("label") or "Steer routine", 24) or "Steer routine"
    return {"kind": "steer", "label": label, "owner": owner, "prefill": clean}


def pct_level(p: Optional[float], *, warn: float = 80.0, crit: float = 95.0) -> str:
    if p is None:
        return "ok"
    return "crit" if p >= crit else ("warn" if p >= warn else "ok")


def _segments(raw: Any) -> List[Dict[str, Any]]:
    """Bounded tank segments; fewer than 2 valid segments means "no segmented bar"."""
    out: List[Dict[str, Any]] = []
    for seg in raw if isinstance(raw, (list, tuple)) else []:
        if not isinstance(seg, dict) or seg.get("kind") not in ("active", "reserve"):
            continue
        out.append({
            "kind": seg["kind"],
            "pct": _pct(seg.get("pct")) or 0.0,
            "pace_pct": _pct(seg.get("pace_pct")),
            "label": _text(seg.get("label"), _SEG_TEXT_MAX),
            "sub": _text(seg.get("sub"), _SEG_TEXT_MAX),
        })
        if len(out) >= _SEG_MAX:
            break
    return out if len(out) > 1 else []


def make_tile(
    *,
    id: str,
    group: str,
    label: str,
    value: Any,
    level: str = "ok",
    unit: str = "",
    pct: Any = None,
    pace_pct: Any = None,
    detail: str = "",
    more: Iterable[Any] = (),
    reset_at: Any = None,
    provider: str = "",
    stale: bool = False,
    age_sec: Any = None,
    source: str = LOCAL_SOURCE,
    action: Optional[Dict[str, str]] = None,
    subvalue: str = "",
    segments: Optional[List[Dict[str, Any]]] = None,
    pool_kind: Optional[str] = None,
    vital: str = "",
) -> Dict[str, Any]:
    """One normalized tile. Unknown groups/levels/providers fall back to safe values."""
    age = _num(age_sec)
    stale = bool(stale)
    clean_level = level if level in TILE_LEVELS else "unknown"
    if stale:
        clean_level = "unknown"
    reset_iso = reset_at if isinstance(reset_at, str) and _parse_iso(reset_at) is not None else None
    tile: Dict[str, Any] = {
        "id": _slug(id),
        "group": group if group in TILE_GROUP_IDS else "other",
        "source": _slug(source),
        "label": _text(label, _LABEL_MAX),
        "value": _text(value, _VALUE_MAX),
        "unit": _text(unit, 12),
        "pct": _pct(pct),
        "pace_pct": _pct(pace_pct),
        "level": clean_level,
        "detail": _text(detail, _DETAIL_MAX),
        "more": [_text(m, _DETAIL_MAX) for m in more if _text(m, _DETAIL_MAX)][:_MORE_MAX],
        "reset_at": reset_iso,
        "provider": provider if provider in TILE_PROVIDERS else "",
        "stale": stale,
        "age_sec": None if age is None else int(max(0.0, age)),
        "action": _action(action),
    }
    sub = _text(subvalue, _SUBVALUE_MAX)
    if sub:
        tile["subvalue"] = sub
    segs = _segments(segments)
    if segs:
        tile["segments"] = segs
    pk = str(pool_kind or "").strip().lower()
    if pk in POOL_KINDS:
        tile["pool_kind"] = pk
    # HS622: the Live band's one-word reading for a host row ("Stalled") where the bar still shows the percentage.
    word = _text(vital, _VITAL_MAX)
    if word:
        tile["vital"] = word
    return tile


# ---- Capacity (subscription pools) ------------------------------------------------------------

def pool_provider(pool: Dict[str, Any]) -> str:
    pid = str(pool.get("id") or "").lower()
    prov = str(pool.get("provider") or "").lower()
    if prov == "anthropic" or pid.startswith("claude"):
        return "claude"
    if prov == "openai" or pid == "codex":
        return "codex"
    if prov == "google" or pid.startswith("antigravity"):
        return "agy"
    if prov == "typesafe" or pid == "jev":
        return "jev"
    return ""


def pool_kind(pool: Dict[str, Any]) -> str:
    """Classify a capacity pool as a rolling ``agent_quota`` window or a dollar/utility ``spend_cap``.

    Honours explicit allowlisted ``pool_kind`` or ``rollup: false``, and classifies dollar-denominated
    budget caps (``unit`` in usd/$/currency or monthly spend-cap providers) as ``spend_cap``.
    """
    explicit = str(pool.get("pool_kind") or "").strip().lower()
    if explicit in POOL_KINDS:
        return explicit
    if pool.get("rollup") is False:
        return "spend_cap"
    unit = str(pool.get("unit") or "").strip().lower()
    if unit in ("usd", "$", "currency"):
        return "spend_cap"
    if pool_provider(pool) == "jev":
        return "spend_cap"
    return "agent_quota"


def pool_label(pool: Dict[str, Any]) -> str:
    pid = str(pool.get("id") or "").lower()
    provider = pool_provider(pool)
    if provider == "claude":
        return "Claude · Backup" if "backup" in pid else "Claude · Primary"
    if provider == "codex":
        return "Codex"
    if provider == "agy":
        tier = "Claude / GPT" if "third_party" in pid else ("Gemini" if "gemini" in pid else "")
        return f"AGY · {tier}" if tier else "AGY"
    if provider == "jev":
        return "Jev"
    return str(pool.get("label") or pool.get("name") or pool.get("id") or "Pool")


_WEEKLY_WINDOW_SEC = 7.0 * 86400.0


def pool_pace_pct(pool: Dict[str, Any], now: float) -> Optional[float]:
    """Elapsed percentage (0..100) through this subscription's current billing/quota cycle."""
    provider = pool_provider(pool)
    end_ts = _parse_iso(pool.get("window_end"))
    win_sec = _num(pool.get("window_sec"))
    if win_sec is not None and win_sec > 0 and end_ts is not None:
        return _pct((1.0 - (end_ts - now) / win_sec) * 100.0)
    if provider in ("claude", "codex", "agy") and end_ts is not None:
        return _pct((1.0 - (end_ts - now) / _WEEKLY_WINDOW_SEC) * 100.0)
    if provider == "jev":
        now_dt = dt.datetime.fromtimestamp(now, tz=dt.timezone.utc)
        month_start = now_dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if month_start.month == 12:
            next_month = month_start.replace(year=month_start.year + 1, month=1)
        else:
            next_month = month_start.replace(month=month_start.month + 1)
        span = (next_month - month_start).total_seconds()
        if span > 0:
            return _pct(((now - month_start.timestamp()) / span) * 100.0)
    return None


def _short_date(ts: float) -> str:
    d = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)
    return f"{d:%b} {d.day}"


def _codex_tanks(pool: Dict[str, Any], pct: float, pace: Optional[float], now: float) -> Optional[Dict[str, Any]]:
    """HS262: one active cycle tank plus one reserve tank per available reset credit, or None."""
    n = pool.get("reset_credits_count")
    if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
        return None
    from steer_quota import remaining_fraction

    active = quota_display(remaining_fraction(pool.get("remaining_fraction"), pct),
                           limit_reached=pool.get("limit_reached") is True)
    active_left = active["left"].replace("% left", "% to reset") if not active["left"].startswith("<") else active["left"]
    eff_used = _num(pool.get("effective_used_pct"))
    eff_used = round(pct / (1 + n), 1) if eff_used is None else max(0.0, eff_used)
    eff_left = _num(pool.get("effective_remaining_pct"))
    eff_left = round(max(0.0, (1 + n) * 100.0 - pct), 1) if eff_left is None else max(0.0, eff_left)
    raw_exp = pool.get("reset_credits_expires")
    exp = sorted(t for t in (_parse_iso(e) for e in (raw_exp if isinstance(raw_exp, list) else [])) if t is not None and t > now)
    segs: List[Dict[str, Any]] = [{
        "kind": "active", "pct": active["used_pct"], "pace_pct": pace,
        "label": f"Tank 1 · {active['used']}", "sub": active_left,
    }]
    shown = min(n, _SEG_RESERVE_MAX)
    for i in range(1, shown + 1):
        last_more = n > _SEG_RESERVE_MAX and i == shown
        segs.append({
            "kind": "reserve", "pct": 0.0, "pace_pct": None,
            "label": f"+{n - _SEG_RESERVE_MAX + 1} more" if last_more else f"Reset {i}",
            "sub": f"exp {_short_date(exp[i - 1])}" if (i - 1) < len(exp) and not last_more else "available",
        })
    plural = "s" if n != 1 else ""
    more = [
        f"Current tank: {active['used']} used ({active_left})"
        + (f" · Cycle {_fmt_pct(pace)} elapsed" if pace is not None else ""),
        f"Total pool: {_fmt_pct(eff_left)} left (1 cycle + {n} reset{plural})",
    ]
    if exp:
        dates = " · ".join(f"{_short_date(t)} ({_duration(t - now)})" for t in exp[:3])
        more.append(f"Resets expire: {dates}" + (f" · +{len(exp) - 3}" if len(exp) > 3 else ""))
    return {
        "value": _fmt_pct(eff_used),
        "level": pct_level(eff_used),
        "subvalue": f"+{n} reset{plural}",
        "segments": segs,
        "more": more,
    }


def pool_tiles(pools: Any, now: float) -> List[Dict[str, Any]]:
    from steer_quota import remaining_fraction

    out: List[Dict[str, Any]] = []
    for idx, pool in enumerate(pools if isinstance(pools, list) else []):
        if not isinstance(pool, dict):
            continue
        used = pool.get("used_pct") if pool.get("used_pct") is not None else pool.get("pct")
        kind = pool_kind(pool)
        remaining = remaining_fraction(pool.get("remaining_fraction"), _num(used))
        display = quota_display(remaining, limit_reached=pool.get("limit_reached") is True) if kind == "agent_quota" else None
        pct = display["used_pct"] if display else _pct(used)
        quota_subvalue = display["left"] if display and (display["exhausted"] or remaining < 0.01) else ""
        pace = pool_pace_pct(pool, now)
        stale = pool.get("stale") is True
        age = _num(pool.get("age_sec"))
        end_ts = _parse_iso(pool.get("window_end"))
        detail_parts: List[str] = []
        if stale:
            detail_parts.append(f"stale {_duration(age)}" if age is not None else "stale")
        if end_ts is not None:
            left = end_ts - now
            detail_parts.append(f"resets {_duration(left)}" if left > 0 else "resetting")
        elif isinstance(pool.get("reset"), str) and pool["reset"].strip():
            detail_parts.append(f"resets {_text(pool['reset'], 24)}")
        tanks = _codex_tanks(pool, pct, pace, now) if pct is not None and pool_provider(pool) == "codex" else None
        more: List[str] = list(tanks["more"]) if tanks else []
        if pace is not None and not tanks:
            if pct is not None:
                delta = round(pct - pace, 1)
                rel = f"{delta:+.0f}% vs pace" if abs(delta) >= 1.0 else "right on pace"
                more.append(f"Cycle {_fmt_pct(pace)} elapsed · {rel}")
            else:
                more.append(f"Cycle {_fmt_pct(pace)} elapsed")
        note = _text(pool.get("note"), _DETAIL_MAX)
        if note and note != "stale cache" and not tanks and not (pool_provider(pool) == "agy" and note.startswith("5h ")):
            more.append(note)
        five = quota_display(remaining_fraction(pool.get("five_hour_remaining_fraction"),
                                                _num(pool.get("five_hour_used_pct"))),
                             limit_reached=pool.get("five_hour_limit_reached") is True)
        if five:
            if five["used_pct"] is None:
                more.append("5h window exhausted")
            else:
                suffix = f" · {five['left']}" if five["exhausted"] or five["used_pct"] >= 99 else ""
                more.append(f"5h window {five['used']} used{suffix}")
        if display and not tanks and not quota_subvalue:
            more.append(display["left"])
        if age is not None:
            more.append(f"Read {_duration(age)} ago")
        if pool.get("cooldown") is True:
            more.append("Cooling down")
        pid = pool.get("id") or pool.get("pool") or pool.get("name") or idx
        tile = make_tile(
            id=f"pool-{pid}",
            group="capacity",
            label=pool_label(pool),
            value=tanks["value"] if tanks else display["used"] if display else (_fmt_pct(pct) if pct is not None else "active"),
            pct=pct,
            pace_pct=pace,
            level=tanks["level"] if tanks else "crit" if display and display["exhausted"] else pct_level(pct),
            detail=" · ".join(detail_parts),
            more=more,
            reset_at=pool.get("window_end"),
            provider=pool_provider(pool),
            stale=stale,
            age_sec=age,
            subvalue=tanks["subvalue"] if tanks else quota_subvalue,
            segments=tanks["segments"] if tanks else None,
            pool_kind=kind,
        )
        if display and not tanks:
            tile["remaining_fraction"] = remaining
            tile["limit_reached"] = display["exhausted"]
        out.append(tile)
    return out


# ---- Host vitals -------------------------------------------------------------------------------

def _gb(value: Any) -> str:
    n = _num(value)
    return f"{n:.1f}" if n is not None else "?"


# HS622: Load is the 1-minute load average as a multiple of logical CPUs. It says how backed up the host is,
# never why, so it never turns red by itself: neutral below 1.5x, amber from 1.5x. Red belongs to the row
# that names the cause: "Mem Stalled" (memory PSI crit) or "Disk Stalled" (IO PSI while Load is backed up).
LOAD_WARN_MULTIPLE = 1.5
# IO thresholds are a starting guess (HS617), tune against sar history. Raw IO pressure alone false-alarms
# (one big copy on an idle box), so it only counts while Load is at least 1.0x.
IO_STALL_FULL_AVG60 = 20.0
IO_SLOW_FULL_AVG60 = 5.0
IO_LOAD_GATE = 1.0
PRESSURE_WORDS = {"warn": "Slowing", "crit": "Stalled"}
_LEVEL_RANK = {"unknown": 0, "ok": 1, "warn": 2, "crit": 3}


def memory_pressure_signal(some: float, full: float) -> tuple[str, str]:
    """Return the highest avg60 level and its metric. Prefer some on ties."""
    for level, some_limit, full_limit in (("crit", 20.0, 5.0), ("warn", 5.0, 1.0)):
        if some >= some_limit:
            return level, "some"
        if full >= full_limit:
            return level, "full"
    return "ok", "some"


def swap_is_cold(swap_pct: Optional[float], psi_level: str) -> bool:
    """High swap alone is harmless while PSI is healthy."""
    return swap_pct is not None and swap_pct >= 50 and psi_level == "ok"


def _low_ram(ram: dict, avail: Optional[float], used_pct: Optional[float]) -> bool:
    """A large machine can be short on RAM even with several GB available."""
    if avail is not None and avail < 4.0:
        return True
    avail_pct = _num(ram.get("avail_pct"))
    if avail_pct is not None:
        return avail_pct < 15
    if used_pct is not None:
        return used_pct > 85
    total = _num(ram.get("total_gb"))
    return avail is not None and total is not None and avail < 0.15 * total


def load_multiple_text(ratio: float) -> str:
    """``0.2×`` / ``2.9×`` with one decimal below 10x, whole numbers from 10x (``12×``)."""
    r = max(0.0, ratio)
    return f"{r:.1f}×" if round(r, 1) < 10 else f"{r:.0f}×"


def io_pressure_level(psi_io: Any, load_ratio: Optional[float]) -> str:
    """``crit`` / ``warn`` when IO stalls while Load is backed up, ``ok`` otherwise, ``unknown`` with no reading."""
    io = psi_io if isinstance(psi_io, dict) else None
    full60 = _num(io.get("full_avg60")) if io else None
    if full60 is None or load_ratio is None:
        return "unknown"
    if load_ratio < IO_LOAD_GATE:
        return "ok"
    return "crit" if full60 >= IO_STALL_FULL_AVG60 else ("warn" if full60 >= IO_SLOW_FULL_AVG60 else "ok")


def host_tiles(machine: Any) -> List[Dict[str, Any]]:
    m = machine if isinstance(machine, dict) else {}
    ram = m.get("ram") if isinstance(m.get("ram"), dict) else {}
    swap = m.get("swap") if isinstance(m.get("swap"), dict) else {}
    psi = m.get("psi") if isinstance(m.get("psi"), dict) else None
    out: List[Dict[str, Any]] = []

    load = m.get("load")
    cores = _num(m.get("cores"))
    load1 = _num(load[0]) if isinstance(load, list) and load else None
    if load1 is not None and load1 < 0:
        load1 = None  # a negative load average is a broken sample, never calm (JS parity)
    ratio = load1 / cores if load1 is not None and cores and cores > 0 else None

    psi_level = str(psi.get("level") or "") if psi else ""
    mem_word = PRESSURE_WORDS.get(psi_level, "")
    # Memory wins when both trip: swap thrash is IO caused by memory.
    io_level = io_pressure_level(m.get("psi_io"), ratio)
    io_word = PRESSURE_WORDS.get(io_level, "") if not mem_word else ""

    avail = _num(ram.get("avail_gb"))
    used_pct = _pct(ram.get("used_pct"))
    if avail is None:
        out.append(make_tile(id="memory", group="host", label="Memory", value="Unavailable", level="unknown"))
    else:
        low = avail < 4.0
        occupancy = "warn" if low or (used_pct or 0) >= 88 else "ok"
        # No PSI (a Mac, or a failed read) cannot tell calm from stalled: unknown, never green.
        level = psi_level if mem_word else (occupancy if occupancy == "warn" or psi is not None else "unknown")
        psi_more = ([f"Memory {mem_word.lower()}: PSI some {(_num(psi.get('some_avg60')) or 0.0):.1f}% · "
                     f"full {(_num(psi.get('full_avg60')) or 0.0):.1f}% (avg60)"] if mem_word
                    else ([] if psi is not None else ["Memory pressure unavailable on this host"]))
        out.append(make_tile(
            id="memory", group="host", label="Memory",
            value=f"{_gb(ram.get('used_gb'))} / {_gb(ram.get('total_gb'))} GB",
            pct=used_pct,
            level=level,
            detail=f"{avail:.1f} GB free",
            more=psi_more,
            vital=mem_word,
        ))

    if psi is None:
        out.append(make_tile(id="pressure", group="host", label="Pressure", value="Unavailable", level="unknown"))
    else:
        some = _num(psi.get("some_avg60")) or 0.0
        full = _num(psi.get("full_avg60"))
        _, metric = memory_pressure_signal(some, full or 0.0)
        avg = full if metric == "full" else some
        level = psi_level if psi_level in ("warn", "crit") else "ok"
        detail = "Healthy"
        if level != "ok":
            detail = f"{metric.title()} stall · {'high' if level == 'crit' else 'early'}"
        full_text = f"{full:.1f}%" if full is not None else "—"
        out.append(make_tile(
            id="pressure", group="host", label="Pressure",
            value=f"{avg:.1f}%",
            pct=avg,
            level=level,
            detail=detail,
            more=[f"Memory PSI full avg60: {full_text} · some avg60: {some:.1f}%",
                  "Live warns early · host-pressure needs sustained stalls"],
        ))

    raw_swap_pct = _pct(swap.get("used_pct"))
    cold = swap.get("cold") is True or swap_is_cold(raw_swap_pct, psi_level)
    swap_total = _num(swap.get("total_gb"))
    if raw_swap_pct is None and not cold:
        out.append(make_tile(id="swap", group="host", label="Swap", value="Unavailable", level="unknown"))
    elif swap_total == 0 and not cold:
        # A host with no swap configured has nothing to fill: "Off", not a 0% bar that reads as headroom.
        out.append(make_tile(id="swap", group="host", label="Swap", value="Off", level="ok", detail="no swap configured"))
    else:
        swap_pct = raw_swap_pct if raw_swap_pct is not None else 0.0
        usage = f"{_gb(swap.get('used_gb'))} / {_gb(swap.get('total_gb'))} GB"
        stress = psi_level == "crit" or _low_ram(ram, avail, used_pct)
        mild = not cold and not stress and psi_level == "warn" and swap_pct >= 85
        level = pct_level(swap_pct) if stress and not cold else "ok"
        out.append(make_tile(
            id="swap", group="host", label="Swap",
            value="Cold" if cold else _fmt_pct(swap_pct),
            pct=swap_pct if raw_swap_pct is not None else None,
            level="warn" if mild else level,
            detail="no pressure" if cold else ("mild stall" if mild else usage),
            more=[usage] if mild else [],
        ))

    # The tile id stays "cpu" so existing context refs and legacy ids survive; it is labelled Load.
    if load1 is None:
        out.append(make_tile(id="cpu", group="host", label="Load", value="Unavailable", level="unknown"))
    else:
        load_vals = [v for v in (_num(x) for x in load[:3]) if v is not None and v >= 0]
        raw_line = " · ".join(f"{v:.2f}" for v in load_vals)
        if ratio is not None:
            # Fill to 1x; past it the bar is full and the pace tick marks where 1x sits on a 0..ratio scale.
            out.append(make_tile(
                id="cpu", group="host", label="Load",
                value=load_multiple_text(ratio),
                pct=min(1.0, ratio) * 100.0,
                pace_pct=(100.0 / ratio) if ratio > 1.0 else None,
                # Judged on the shown multiple, so a "1.5×" never reads neutral beside another amber "1.5×".
                level="warn" if round(ratio, 1) >= LOAD_WARN_MULTIPLE else "ok",
                detail=f"{load1:.1f} on {int(cores)} CPUs",
                more=[f"Load avg (1m/5m/15m): {raw_line}",
                      "Work running or waiting per logical CPU (1m avg), not CPU busy %"],
            ))
        else:
            out.append(make_tile(
                id="cpu", group="host", label="Load",
                value=f"{load1:.2f}", level="ok",
                detail="1m load avg",
                more=[f"Load avg (1m/5m/15m): {raw_line}"],
            ))

    disk_tiles: List[Dict[str, Any]] = []
    for dk in m.get("disks") if isinstance(m.get("disks"), list) else []:
        if not isinstance(dk, dict):
            continue
        mount = _text(dk.get("mount") or "?", 24)
        p = _pct(dk.get("used_pct"))
        disk_tiles.append(make_tile(
            id=f"disk-{mount if mount != '/' else 'root'}", group="host", label=f"Disk {mount}",
            value=_fmt_pct(p) if p is not None else "?",
            pct=p,
            level=pct_level(p, warn=85.0) if p is not None else "unknown",
            detail=f"{_gb(dk.get('free_gb'))} GB free",
            more=[f"{_gb(dk.get('used_gb'))} / {_gb(dk.get('total_gb'))} GB used"]
            if dk.get("used_gb") is not None and dk.get("total_gb") is not None else [],
        ))
    if io_level == "unknown":
        # No IO PSI (or no Load to gate it) cannot tell a calm disk from a stalled one: keep the measured
        # occupancy and its own warn / crit, but never paint the row calm.
        for d in disk_tiles:
            if d["level"] == "ok":
                d["level"] = "unknown"
            d["more"] = [*d["more"], "Disk pressure unavailable on this host"][:_MORE_MAX]
    if io_word and disk_tiles:
        # IO PSI is host-wide: it names the disk row the Live band shows (root first).
        t = next((d for d in disk_tiles if d["id"] == "disk-root"), disk_tiles[0])
        io = m.get("psi_io") or {}
        t["vital"] = io_word
        if _LEVEL_RANK.get(io_level, 0) > _LEVEL_RANK.get(t["level"], 0):
            t["level"] = io_level
        t["more"] = [*t["more"], _text(f"Disk {io_word.lower()}: IO PSI full {(_num(io.get('full_avg60')) or 0.0):.1f}% (avg60)"
                                       f" with Load {load_multiple_text(ratio or 0.0)}", _DETAIL_MAX)][:_MORE_MAX]
    out.extend(disk_tiles)
    return out


# ---- Routines (HS231: read-only; the only action pre-fills a Steer note) ------------------------

ROUTINE_CARE_STATUSES = ("error", "ambiguous", "timeout", "kill-failed", "mismatch", "no_receipt")
_SIMPLE_DAILY_CRON_RE = re.compile(r"^(\d{1,2}) (\d{1,2}) \* \* \*$")
_US_TZ_ABBR_RE = re.compile(r"^([A-Z]{1,2})[SD]T$")


def routine_label(rid: Any) -> str:
    """``midnight-architect`` -> ``Midnight Architect``."""
    words = [w for w in re.split(r"[-_\s]+", str(rid or "")) if w]
    return " ".join(w[:1].upper() + w[1:] for w in words) or "Routine"


def _tz_short(tz: str, now: float) -> str:
    """Short zone name at ``now``: US PST/PDT -> PT, EST/EDT -> ET; UTC/CET/IST stay; offsets drop."""
    try:
        abbr = dt.datetime.fromtimestamp(now, ZoneInfo(tz)).tzname() or ""
    except Exception:
        return ""
    m = _US_TZ_ABBR_RE.match(abbr) if tz.startswith(("America/", "US/")) else None
    if m:
        return f"{m.group(1)}T"
    return abbr if re.fullmatch(r"[A-Z]{2,5}", abbr) else ""


def routine_schedule_value(schedule: Any, tz: Any, now: float) -> str:
    """``0 8 * * *`` in America/Los_Angeles -> ``08:00 PT``; other cron -> ``Scheduled``."""
    sched = str(schedule or "").strip()
    m = _SIMPLE_DAILY_CRON_RE.match(sched)
    if not m:
        return "Scheduled" if sched else "Active"
    minute, hour = int(m.group(1)), int(m.group(2))
    if minute > 59 or hour > 23:
        return "Scheduled"
    zone = _tz_short(str(tz or "UTC"), now)
    return f"{hour:02d}:{minute:02d} {zone}".strip()


def routine_tiles(routines: Any, now: float) -> List[Dict[str, Any]]:
    rows = [r for r in (routines if isinstance(routines, list) else []) if isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"].strip()]
    rid_counts: Dict[str, int] = {}
    for r in rows:
        rid = r["id"].strip()
        rid_counts[rid] = rid_counts.get(rid, 0) + 1
    out: List[Dict[str, Any]] = []
    for r in rows:
        rid = r["id"].strip()
        owner = str(r.get("owner") or "").strip()
        status = str(r.get("status") or "")
        enabled = r.get("enabled") is True
        expires = r.get("expires") if isinstance(r.get("expires"), str) else ""
        skill = str(r.get("skill") or "")
        mode = str(r.get("mode") or "")
        schedule = str(r.get("schedule") or "")
        tz = str(r.get("timezone") or "")
        trigger = str(r.get("trigger") or "schedule")
        trigger_label = str(r.get("trigger_label") or "")
        next_ts = _parse_iso(r.get("next_run_at"))

        if status == "expired":
            value, level = "Expired", "unknown"
            detail = f"Expired {expires}" if expires else "Expired"
        elif not enabled:
            value, level, detail = "Off", "unknown", "Disabled"
        elif status == "running":
            value, level, detail = "Running", "ok", "Running now"
        elif status in ROUTINE_CARE_STATUSES:
            value, level, detail = "Needs care", "warn", f"Last run: {status}"
        elif trigger == "on-demand":
            value, level = "On demand", "ok"
            detail = trigger_label or "On demand"
        else:
            value, level = routine_schedule_value(schedule, tz, now), "ok"
            detail = f"Next in {_duration(next_ts - now)}" if next_ts is not None and next_ts > now else "Active"

        more: List[str] = []
        if skill:
            more.append(f"Skill: {skill}")
        elif mode == "watch":
            more.append("Mode: watch (0 tokens quiet)")
        elif mode:
            more.append(f"Mode: {mode}")
        if trigger == "on-demand":
            more.append(f"Trigger: {trigger_label or 'On demand'}")
        elif schedule:
            more.append(f"Schedule: {schedule}{f' ({tz})' if tz else ''}")
        if status:
            more.append(f"Status: {status}")
        if expires:
            more.append(f"Expires: {expires}")

        tile_id = f"routine-{owner}-{rid}" if (rid_counts.get(rid, 0) > 1 and owner) else f"routine-{rid}"
        title = str(r.get("title") or "").strip()
        out.append(make_tile(
            id=tile_id,
            group="routines",
            label=title or routine_label(rid),
            value=value,
            level=level,
            detail=detail,
            more=more,
            action={
                "kind": "steer",
                "label": "Steer routine",
                "owner": owner,
                "prefill": f"Routine {rid} ({skill or mode or 'routine'}): ",
            },
        ))
    return out


# ---- Watchers (Incident Watch health only; business incidents live in Fleet) ------------------

def watcher_tiles(iw: Any) -> List[Dict[str, Any]]:
    if not isinstance(iw, dict) or iw.get("present") is False or not iw:
        return [make_tile(id="incident-watch", group="watchers", label="Incident Watch",
                          value="Off", level="unknown", detail="Not enabled")]
    if iw.get("error"):
        return [make_tile(id="incident-watch", group="watchers", label="Incident Watch",
                          value="Unreadable", level="warn", detail=_text(iw["error"], _DETAIL_MAX))]
    businesses = [b for b in (iw.get("businesses") or []) if isinstance(b, dict)]
    age = _num(iw.get("last_run_age_sec"))
    problems: List[str] = []
    for b in businesses:
        label = _text(b.get("label") or b.get("business") or "", 24)
        if b.get("breaker_tripped") is True:
            problems.append(f"{label} breaker tripped")
        if b.get("last_run_ok") is False:
            problems.append(f"{label} poll failed")
        if b.get("stale") is True:
            b_age = _num(b.get("last_run_age_sec"))
            problems.append(f"{label} stale {_duration(b_age)}" if b_age is not None else f"{label} never polled")
        n = int(_num(b.get("uncertain_sends_24h")) or 0)
        if n:
            problems.append(f"{label} {n} uncertain")
    wakes = sum(int(_num(b.get("wakes_24h")) or 0) for b in businesses)
    last = f"last run {_duration(age)} ago" if age is not None else ""
    if problems:
        return [make_tile(id="incident-watch", group="watchers", label="Incident Watch",
                          value="Needs care", level="warn", detail=problems[0],
                          more=problems[1:] + ([last] if last else []))]
    if not businesses and str(iw.get("status") or "") != "ok":
        return [make_tile(id="incident-watch", group="watchers", label="Incident Watch",
                          value="Waiting", level="unknown", detail="No polls yet")]
    return [make_tile(id="incident-watch", group="watchers", label="Incident Watch",
                      value="OK", level="ok", detail=last or "Healthy",
                      more=[f"{wakes} wake{'s' if wakes != 1 else ''} in 24h"] if wakes else [],
                      age_sec=age)]


# ---- Steer service (Steer's own delivery health) ----------------------------------------------

def service_tiles(queue: Any) -> List[Dict[str, Any]]:
    q = queue if isinstance(queue, dict) else {}

    def n(key: str) -> int:
        v = _num(q.get(key))
        return int(v) if v is not None and v > 0 else 0

    queued, held, failed = n("queued"), n("held"), n("failed")
    push_unc, push_fail = n("push_uncertain"), n("push_failed")
    att_unc, att_fail = n("att_uncertain"), n("att_failed")
    return [
        make_tile(id="deliveries", group="service", label="Deliveries",
                  value=f"{queued} · {held} · {failed}", detail="sending · held · failed",
                  level="warn" if held or failed else "ok"),
        make_tile(id="push", group="service", label="Push",
                  value=f"{push_unc} uncertain" if push_unc else (f"{push_fail} failed" if push_fail else "OK"),
                  detail=f"{push_fail} failed" if (push_fail or push_unc) else "0 uncertain",
                  level="warn" if push_unc or push_fail else "ok"),
        make_tile(id="attachments", group="service", label="Attachments",
                  value=f"{att_unc + att_fail} need care" if att_unc or att_fail else "OK",
                  detail=f"{att_unc} uncertain · {att_fail} failed",
                  level="warn" if att_unc or att_fail else "ok"),
    ]


def box_tiles(snap: Dict[str, Any], now: float) -> List[Dict[str, Any]]:
    """Adapt optional boxes telemetry into the existing Host and Other boxes groups."""
    from boxes_state import parse_boxes_state

    state = parse_boxes_state(snap.get("boxes"))
    if state is None:
        return []
    stamp = _parse_iso(state["probed_at"])
    age = None if stamp is None else now - stamp
    stale = age is None or age > 1800 or age < -300
    owner = snap.get("system_owner")
    if not isinstance(owner, str) or not _OWNER_RE.fullmatch(owner):
        owner = None
    out = []
    for index, box in enumerate(state["boxes"]):
        name = box["name"]
        local = box.get("is_local") is True
        box_stamp = _parse_iso(box.get("probed_at")) if box.get("probed_at") else stamp
        age = None if box_stamp is None else now - box_stamp
        stale = age is None or age > 1800 or age < -300
        updates = box.get("upgradable_count")
        security = box.get("security_upgradable_count")
        failed = box.get("failed_units")
        reboot = box.get("reboot_required") is True
        more = []
        if local and state.get("scope") in ("local_patches", "local_patches_and_peer_reachability"):
            more.append("Local patch evidence only; remote updates unknown")
        discovery_status = state.get("discovery_status") or state.get("discovery", {}).get("status")
        if local and discovery_status:
            more.append("Peer discovery: " + str(discovery_status))
        if not local and box.get("role"):
            more.append(box["role"])
        resources = []
        for field, label in (("disk", "Disk"), ("mem", "Memory")):
            pieces = []
            if box.get(field + "_pct") is not None:
                pieces.append(f"{label} {_fmt_pct(box[field + '_pct'])}")
            if box.get(field + "_free_gb") is not None:
                prefix = "" if pieces else f"{label} "
                pieces.append(f"{prefix}{box[field + '_free_gb']:.1f} GB free")
            if pieces:
                resources.append(" · ".join(pieces))
        if resources and not local:
            more.append(" · ".join(resources))
        counts = []
        if updates is not None:
            counts.append(f"{updates} updates")
        if security is not None:
            counts.append(f"{security} security")
        if counts:
            more.append(" · ".join(counts))
        if local and (box.get("running_kernel") or box.get("pending_kernel")):
            more.append("Kernel: " + " → ".join(box[k] for k in ("running_kernel", "pending_kernel") if box.get(k)))
        care = []
        if reboot:
            care.append("reboot pending")
        if failed is not None:
            care.append(f"{failed} failed units")
        elif local:
            care.append("Unit status unavailable")
        if care:
            more.append(" · ".join(care))
        if local:
            if not any(k in box for k in ("upgradable_count", "security_upgradable_count", "reboot_required", "failed_units")) and not state.get("scope"):
                continue
            if reboot:
                value, level = "Reboot needed", "warn"
            elif (security or 0) > 0:
                value, level = f"{security} security", "warn"
            elif (failed or 0) > 0:
                value, level = f"{failed} failed units", "warn"
            elif updates is None or security is None:
                value, level = "Unknown", "unknown"
            elif updates:
                value, level = f"{updates} updates", "ok"
            else:
                value, level = "Up to date", "ok"
            summary = ([f"{security} security updates"] if security else [])
            if reboot:
                summary.append("reboot pending")
            if failed:
                summary.append(f"{failed} failed units")
            detail = " · ".join(summary) or ("No security updates" if security == 0 else "")
            if level == "unknown":
                detail = ("Patch status unavailable" if updates is None and security is None
                          else "Patch status incomplete")
        elif box["status"] == "sleeping" or (box.get("expected_offline") and box["status"] != "online"):
            value, level, detail = "Sleeping", "ok", "Expected offline"
        elif box["status"] == "offline":
            value, level, detail = "Offline", "crit", "Unexpectedly offline"
        elif box["status"] == "online":
            disk = box.get("disk_pct")
            level = "crit" if disk is not None and disk >= 92 else (
                "warn" if box.get("needs_attention") or reboot or security or failed or
                (disk is not None and disk >= 85) else "ok")
            value = "Needs attention" if level in ("warn", "crit") else "Online"
            # The detail carries its noun: the infra alert reads "edge-relay: 2 security updates".
            summary = ([f"{security} security updates"] if security else []) + (["reboot pending"] if reboot else [])
            if failed:
                summary.append(f"{failed} failed units")
            detail = " · ".join(summary) or " · ".join(resources) or box.get("role", "")
        else:
            value, level, detail = "Unknown", "unknown", "Status unavailable"
        action = None
        if not stale and level in ("warn", "crit") and owner:
            if local:
                context = f" ({detail})" if detail else ""
                action = {"kind": "steer", "label": "Plan update", "owner": owner,
                          "prefill": f"Review pending updates and reboot plan for {name}{context}."}
            else:
                action = {"kind": "steer", "label": "Review box", "owner": owner,
                          "prefill": f"Check status and pending updates for {name}."}
        out.append(make_tile(id=f"box-{index}-{name}", group="host" if local else "other",
                             label="Updates" if local else name, value=value, level=level,
                             detail=detail, more=more, stale=stale, age_sec=age, action=action))
    return out


def build_tiles(snap: Dict[str, Any], *, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Every tile in canonical group order, including optional boxes telemetry."""
    ts = dt.datetime.now(dt.timezone.utc).timestamp() if now is None else float(now)
    boxes = box_tiles(snap, ts)
    return [
        *pool_tiles(snap.get("pools"), ts),
        *host_tiles(snap.get("machine")),
        *(tile for tile in boxes if tile["group"] == "host"),
        *routine_tiles(snap.get("routines"), ts),
        *watcher_tiles(snap.get("incident_watch")),
        *service_tiles(snap.get("queue")),
        *(tile for tile in boxes if tile["group"] == "other"),
    ]


def attach_tiles(snap: Dict[str, Any], *, now: Optional[float] = None) -> Dict[str, Any]:
    """Return a shallow copy of a /api/system payload with additive ``tiles`` + ``tile_groups``."""
    out = dict(snap)
    out["tiles"] = build_tiles(snap, now=now)
    out["tile_groups"] = [{"id": gid, "label": label} for gid, label in TILE_GROUPS]
    return out
