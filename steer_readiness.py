"""Read-only readiness of Steer's optional capabilities, judged from selected evidence and a clock.

A scheduled job (a built-in preset or a custom Playbook) is judged against its own schedule: only a useful run at
or after the latest due time can prove it, so an old quiet result never proves today's run. A collected sample
(quota, patch evidence) is judged by its age. Nothing here reads files, opens the database, sends, claims a slot
or repairs state: callers pass the evidence and the time in.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import user_playbooks

# verified: the evidence proves the capability now. awaiting: its first due run since it was set has not come yet.
# pending: the run for the latest due time is still in flight. overdue: no run covers the latest due time.
# interrupted: a run died mid-slot. failed: the run or sample says it is broken. stale: a sample is too old.
# absent: there is no evidence at all.
STATES = ("verified", "awaiting", "pending", "overdue", "interrupted", "failed", "stale", "absent")
# States that do not block a required capability: it is set up correctly and its proof is not yet due or still
# in flight. Every other state but verified does.
NOT_YET_STATES = ("awaiting", "pending")
USEFUL_OUTCOMES = ("quiet", "checked", "woken", "receipt-ok")
# A delivered Playbook wake is still in flight until its agent leaves a receipt (or the receipt times out).
IN_FLIGHT_STATUSES = ("running", "busy", "awaiting_receipt")
# A running slot older than this was interrupted (the runner's own rule).
INTERRUPTED_AFTER_SECONDS = 900
# How long after a due time its run may take before the due time must be proven: three periods, at most this.
MAX_GRACE_SECONDS = 900
CLOCK_SKEW_SECONDS = 300
# How far back or ahead a due time is searched: 28 years (one Gregorian weekday cycle), so a valid sparse schedule
# such as 29 February, or 29 February on a Monday, always finds its latest and next due times.
MAX_SCAN_DAYS = 28 * 366
# Written once when the Desk database is created (desk_d.OWED_SINCE_META_KEY): the floor for "since it was set".
INSTALLED_SINCE_META_KEY = "owed_since"


@dataclasses.dataclass(frozen=True)
class Readiness:
    state: str
    detail: str
    age_seconds: Optional[int] = None  # age of the evidence that counts
    last_outcome: str = ""
    due_at: Optional[str] = None  # the due time this judgment is about (ISO UTC)

    @property
    def verified(self) -> bool:
        return self.state == "verified"

    def blocks(self) -> bool:
        """Whether this blocks a capability that is required."""
        return not self.verified and self.state not in NOT_YET_STATES


def parse_time(value: Any) -> Optional[float]:
    """An aware ISO-8601 time as a timestamp, else None."""
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.timestamp() if stamp.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _age(now: float, ts: Optional[float]) -> Optional[int]:
    return None if ts is None else int(now - ts)


def _day_candidates(parsed, tz: ZoneInfo, day: dt.date, reverse: bool) -> List[float]:
    """Every timestamp on local DAY whose wall clock matches the cron, both folds of a repeated hour included."""
    _parts, (minutes, hours, _dom, months, _dow) = parsed
    probe = dt.datetime(day.year, day.month, day.day, min(hours), min(minutes))
    if day.month not in months or not user_playbooks.cron_matches(parsed, probe):
        return []
    found = set()
    for hour in hours:
        for minute in minutes:
            for fold in (0, 1):
                ts = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz, fold=fold).timestamp()
                wall = dt.datetime.fromtimestamp(ts, tz)
                if (wall.hour, wall.minute, wall.date()) == (hour, minute, day):  # a wall time in a gap never runs
                    found.add(ts)
    return sorted(found, reverse=reverse)


def occurrences_before(schedule: str, zone: str, before: float, count: int = 2, *,
                       not_before: Optional[float] = None) -> List[float]:
    """The newest COUNT due times at or before BEFORE, newest first (cron in ZONE, as the runners read it).

    The search stops at NOT_BEFORE when given (earlier due times are not wanted), else after MAX_SCAN_DAYS."""
    parsed, tz = user_playbooks.cron_fields(schedule), ZoneInfo(zone)
    day = dt.datetime.fromtimestamp(before, tz).date()
    stop = dt.datetime.fromtimestamp(not_before, tz).date() if not_before is not None else None
    out: List[float] = []
    for _ in range(MAX_SCAN_DAYS):
        if stop is not None and day < stop:
            break
        out.extend(ts for ts in _day_candidates(parsed, tz, day, reverse=True)
                   if ts <= before and (not_before is None or ts >= not_before))
        if len(out) >= count:
            return out[:count]
        day -= dt.timedelta(days=1)
    return out


def next_occurrence(schedule: str, zone: str, after: float) -> Optional[float]:
    """The first due time strictly after AFTER."""
    parsed, tz = user_playbooks.cron_fields(schedule), ZoneInfo(zone)
    day = dt.datetime.fromtimestamp(after, tz).date()
    for _ in range(MAX_SCAN_DAYS):
        later = [ts for ts in _day_candidates(parsed, tz, day, reverse=False) if ts > after]
        if later:
            return later[0]
        day += dt.timedelta(days=1)
    return None


def assess_job(
    *,
    schedule: str,
    zone: str,
    receipt: Dict[str, Any],
    changed_at: Optional[float],
    now: float,
) -> Readiness:
    """Judge a scheduled job from its run receipt. The runners set last_useful_at only for USEFUL_OUTCOMES.

    The job must prove its latest due time once that time is older than the grace (three periods, at most
    MAX_GRACE_SECONDS). A due time before changed_at (when its setting last changed, or the install) is not owed:
    the job is awaiting its first due run since then. The newest run decides: a run that ended without a useful
    result after the last useful one is failed, and so is a first run since changed_at that ended without one. A
    receipt whose fields are not text, or one dated in the future (past the clock skew), proves nothing and fails.
    """
    problem = user_playbooks.receipt_problem(receipt)
    if problem:
        return Readiness("failed", f"its receipt is unreadable ({problem})", last_outcome="unreadable")
    if changed_at is not None and changed_at > now + CLOCK_SKEW_SECONDS:
        changed_at = None  # a change time after now (a clock step) proves nothing about which due times are owed
    run_at = parse_time(receipt.get("last_run_at"))
    useful_at = parse_time(receipt.get("last_useful_at"))
    status = str(receipt.get("status") or "")
    outcome = str(receipt.get("last_result") or status or "never run")
    useful_age = _age(now, useful_at)
    latest = occurrences_before(schedule, zone, now, 2)
    grace = min(MAX_GRACE_SECONDS, 3 * (latest[0] - latest[1])) if len(latest) == 2 else MAX_GRACE_SECONDS
    owed = occurrences_before(schedule, zone, now - grace, 1, not_before=changed_at)
    required = owed[0] if owed else None
    if changed_at is not None and required is not None and required < changed_at:
        required = None
    floor = max((t for t in (required, changed_at) if t is not None), default=None)

    def result(state: str, detail: str, due: Optional[float]) -> Readiness:
        return Readiness(state, detail, useful_age, outcome, iso(due))

    future = [t for t in (run_at, useful_at) if t is not None and t > now + CLOCK_SKEW_SECONDS]
    if future:
        return result("failed", "a receipt is dated in the future (a clock step?); it proves nothing", required)
    if status == "running" and (run_at is None or now - run_at > INTERRUPTED_AFTER_SECONDS):
        return result("interrupted", "interrupted running slot; do not replay it", required)
    in_flight = status == "running" or status in IN_FLIGHT_STATUSES
    if run_at is not None and useful_at is not None and run_at > useful_at and not in_flight:
        return result("failed", f"the newest run ended {outcome} after the last useful one", required)
    # Receipts, due times and change times all come from this host's clock: no skew is allowed below the floor.
    if useful_at is not None and (floor is None or useful_at >= floor):
        return result("verified", "a useful run covers the latest due time", required)
    if (required is None and run_at is not None and useful_at is None and not in_flight
            and (changed_at is None or run_at >= changed_at)):
        # Its first run since it was set already ended without a useful result: that is known now, not awaited.
        return result("failed", f"its first run since it was set ended {outcome}", None)
    if required is None:
        due = next_occurrence(schedule, zone, max(now - grace, changed_at or now - grace))
        return result("awaiting", "awaiting its first due run since it was set", due)
    if run_at is not None and run_at >= required:
        if status in IN_FLIGHT_STATUSES:
            return result("pending", "the run for the latest due time is still in flight", required)
        return result("failed", f"the run for the latest due time ended {outcome}", required)
    return result("overdue", "no run covers the latest due time", required)


def assess_sample(
    *,
    present: bool,
    taken_at: Any,
    now: float,
    max_age: float,
    ok: bool = True,
    stale_flag: bool = False,
    problem: str = "",
) -> Readiness:
    """Judge a collected sample: absent, stale (too old or marked stale), failed (ok is False) or verified."""
    ts = parse_time(taken_at)
    age = _age(now, ts)
    if not present:
        return Readiness("absent", "no sample yet", None)
    if ts is None or stale_flag or not -CLOCK_SKEW_SECONDS <= now - ts <= max_age:
        return Readiness("stale", "sample stale or undated", age)
    if not ok:
        return Readiness("failed", problem or "sample reports a problem", age)
    return Readiness("verified", "fresh sample", age)
