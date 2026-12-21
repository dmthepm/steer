"""Operator-owned TOML Playbooks: bounded schedules, argv gates and fenced local wakes."""
from __future__ import annotations

from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import subprocess
import time
import tomllib
from zoneinfo import ZoneInfo

from boxes_state import open_state_dir
import steer_paths
import steer_presets as presets

RUNS_KEY = "user_playbook_runs"
# The runner records, per Playbook, the digest of its definition and since when that definition holds, so a
# readiness check never mistakes a comment-only edit of the file for a new setting. Each receipt also carries the
# digest of the definition it ran (DEFINITION_FIELD), so a run is credited only to the definition that earned it.
DEFINITIONS_KEY = "user_playbook_definitions"
DEFINITION_FIELD = "definition"
MAX_BYTES = 64 * 1024
ID_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
SKILL_RE = re.compile(r"[a-z][a-z0-9-]{0,63}")
FIELDS = {"title", "schedule", "skill", "workspace", "preflight", "enabled", "catchup_minutes"}


class PlaybookError(ValueError):
    """Safe diagnostic codes, never raw TOML, subprocess output or local paths."""


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and all(c.isprintable() for c in value))


def cron_fields(schedule):
    """Strict numeric cron. DOM/DOW use cron's OR rule when both are restricted."""
    if not isinstance(schedule, str) or len(schedule) > 256:
        raise PlaybookError("invalid schedule")
    parts = schedule.split()
    if len(parts) != 5:
        raise PlaybookError("invalid schedule")
    result = []
    for part, low, high in zip(parts, (0, 0, 1, 1, 0), (59, 23, 31, 12, 7)):
        values = set()
        for item in part.split(","):
            if item == "*":
                values.update(range(low, high + 1))
            elif re.fullmatch(r"\*/[0-9]+", item):
                step = int(item[2:])
                if not 1 <= step <= high - low + 1:
                    raise PlaybookError("invalid schedule")
                values.update(range(low, high + 1, step))
            elif re.fullmatch(r"[0-9]+(?:-[0-9]+)?", item):
                bounds = [int(v) for v in item.split("-")]
                first, last = bounds[0], bounds[-1]
                if not low <= first <= last <= high:
                    raise PlaybookError("invalid schedule")
                values.update(range(first, last + 1))
            else:
                raise PlaybookError("invalid schedule")
        result.append(values)
    return parts, result


def cron_matches(parsed, local):
    parts, fields = parsed
    minute, hour, dom, month, dow = fields
    day = local.day in dom
    weekday = (local.weekday() + 1) % 7 in {v % 7 for v in dow}
    day_match = (day or weekday) if parts[2] != "*" and parts[4] != "*" else (day and weekday)
    return local.minute in minute and local.hour in hour and local.month in month and day_match


def due_slot(spec, zone, now):
    """Newest matching UTC minute within the real elapsed catch-up window.

    Gaps have no occurrence; both folds are distinct UTC slots. Clock rollback never
    replays a slot because claims compare these fixed-width UTC strings monotonically.
    """
    if not spec["enabled"]:
        return None
    parsed = cron_fields(spec["schedule"])
    tz = ZoneInfo(zone)
    minute = int(now // 60) * 60
    for offset in range(spec["catchup_minutes"] + 1):
        candidate = minute - offset * 60
        if now - candidate > spec["catchup_minutes"] * 60 and offset:
            continue
        local = dt.datetime.fromtimestamp(candidate, tz)
        if cron_matches(parsed, local):
            return dt.datetime.fromtimestamp(candidate, dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    return None


def _is_exec_by_me(st):
    if st.st_uid == os.getuid():
        return bool(st.st_mode & 0o100)
    if st.st_gid in {os.getgid(), *os.getgroups()}:
        return bool(st.st_mode & 0o010)
    return bool(st.st_mode & 0o001)


def _open_trusted_file(path, *, need_exec=False):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or len(path.parts) < 2:
        raise PlaybookError("unsafe path")
    # Pin every ancestor without symlink traversal; root or current user only, never group/world writable.
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in path.parts[1:-1]:
            st = os.fstat(fd)
            if st.st_uid not in (0, os.getuid()) or st.st_mode & 0o022:
                raise PlaybookError("unsafe path custody")
            nxt = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        st = os.fstat(fd)
        if st.st_uid not in (0, os.getuid()) or st.st_mode & 0o022:
            raise PlaybookError("unsafe path custody")
        leaf = os.open(path.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        os.close(fd)
        fd = leaf
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, os.getuid()) or st.st_mode & 0o022:
            raise PlaybookError("unsafe file custody")
        if need_exec and not _is_exec_by_me(st):
            raise PlaybookError("unsafe preflight executable")
        result, fd = fd, None
        return result
    except PlaybookError:
        raise
    except OSError:
        raise PlaybookError("unsafe path custody") from None
    finally:
        if fd is not None:
            os.close(fd)


def _binary_fd(argv):
    if (not isinstance(argv, list) or not 1 <= len(argv) <= 16
            or any(not _text(v, 1024) for v in argv)):
        raise PlaybookError("invalid preflight argv")
    try:
        return _open_trusted_file(Path(argv[0]), need_exec=True)
    except PlaybookError:
        raise PlaybookError("unsafe preflight executable") from None


def resolve_skill(skill):
    if not isinstance(skill, str) or not SKILL_RE.fullmatch(skill):
        raise PlaybookError("invalid skill slug")
    for root in (Path.home() / ".agents/skills", presets.BUNDLED_SKILLS_DIR):
        candidate = root / skill / "SKILL.md"
        # Stay within the allowed root and verify trusted non-writable ancestry and file custody.
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root.resolve())
            if not _text(str(resolved), 4096):
                continue
            os.close(_open_trusted_file(resolved, need_exec=False))
            return resolved
        except (OSError, ValueError, RuntimeError, PlaybookError):
            continue
    return None


def config_path(path=None):
    """The Playbooks file load() reads, or None when there is none to read (tests without a fixture)."""
    if path is None:
        path = os.environ.get("STEER_PLAYBOOKS_PATH")
        # Only explicit fixtures may supply executable preflights in tests.
        if not path and steer_paths.ISOLATE_AGENTS:
            return None
        path = path or Path.home() / ".config/steer/playbooks.toml"
    return Path(path).expanduser().absolute()


def load(config, path=None):
    """Absent config is healthy; any present invalid file fails the entire document closed."""
    path = config_path(path)
    if path is None:
        return []
    try:
        path.lstat()
    except FileNotFoundError:
        return []
    directory = fd = None
    try:
        directory = open_state_dir(path.parent)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_mode & 0o022 or st.st_size > MAX_BYTES):
            raise PlaybookError("unsafe playbooks file")
        with os.fdopen(fd, "rb") as source:
            fd = None
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise PlaybookError("playbooks file too large")
        data = tomllib.loads(raw.decode("utf-8"))
    except PlaybookError:
        raise
    except tomllib.TOMLDecodeError:
        raise PlaybookError("invalid playbooks TOML") from None
    except UnicodeError:
        raise PlaybookError("invalid playbooks encoding") from None
    except RecursionError:
        raise PlaybookError("playbooks TOML nesting too deep") from None
    except (OSError, ValueError):
        raise PlaybookError("unsafe playbooks custody") from None
    finally:
        if fd is not None:
            os.close(fd)
        if directory is not None:
            os.close(directory)
    if set(data) - {"playbooks"} or not isinstance(data.get("playbooks", {}), dict):
        raise PlaybookError("invalid playbooks table")
    table = data.get("playbooks", {})
    if len(table) > 32:
        raise PlaybookError("too many playbooks")
    owner = config.get("system_owner") or config.get("local_owner")
    workspaces = {w["id"] for w in config.get("workspaces", [])}
    result = []
    for pid, entry in table.items():
        if not ID_RE.fullmatch(pid) or pid in presets.PRESET_IDS:
            raise PlaybookError("invalid or reserved playbook id")
        if not isinstance(entry, dict) or set(entry) - FIELDS:
            raise PlaybookError("invalid playbook fields")
        if not _text(entry.get("title"), 80):
            raise PlaybookError("invalid playbook title")
        cron_fields(entry.get("schedule"))
        skill = entry.get("skill")
        if not isinstance(skill, str) or not SKILL_RE.fullmatch(skill):
            raise PlaybookError("invalid skill slug")
        workspace = entry.get("workspace", owner)
        if not isinstance(workspace, str) or workspace not in workspaces:
            raise PlaybookError("unknown playbook workspace")
        enabled = entry.get("enabled", True)
        catchup = entry.get("catchup_minutes", 60)
        if type(enabled) is not bool or type(catchup) is not int or not 0 <= catchup <= 1440:
            raise PlaybookError("invalid playbook options")
        if "preflight" in entry:
            os.close(_binary_fd(entry["preflight"]))
        result.append({**entry, "id": pid, "workspace": workspace, "enabled": enabled,
                       "catchup_minutes": catchup})
    return result


def read_runs(conn):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (RUNS_KEY,)).fetchone()
    try:
        raw = json.loads(row[0]) if row else {}
    except RecursionError:
        raise PlaybookError("invalid playbook receipts") from None
    if not isinstance(raw, dict) or any(not isinstance(v, dict) for v in raw.values()):
        raise PlaybookError("invalid playbook receipts")
    return raw


RECEIPT_TEXT_FIELDS = ("status", "last_run_at", "last_useful_at", "last_result", "slot", DEFINITION_FIELD)


def receipt_problem(receipt):
    """None when the fields readiness reads from a run receipt have their types (text or absent), else why not."""
    if not isinstance(receipt, dict):
        return "not an object"
    bad = [f for f in RECEIPT_TEXT_FIELDS if receipt.get(f) is not None and not isinstance(receipt.get(f), str)]
    return f"{', '.join(bad)} not text" if bad else None


def _receipt_time(value):
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.timestamp() if stamp.tzinfo else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def definition_digest(spec):
    """SHA-256 of a Playbook's whole definition as load() normalizes it: every field (title, schedule, skill,
    workspace, the preflight command and each of its arguments, enabled, catch-up) and nothing of the file's
    comments or layout."""
    import hashlib
    body = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def read_definitions(conn):
    """{playbook id: {"key": definition_digest, "since": ISO UTC}}; anything malformed is dropped, never trusted."""
    row = conn.execute("SELECT value FROM meta WHERE key=?", (DEFINITIONS_KEY,)).fetchone()
    try:
        raw = json.loads(row[0]) if row else {}
    except (TypeError, ValueError, RecursionError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {pid: entry for pid, entry in raw.items()
            if isinstance(entry, dict) and isinstance(entry.get("key"), str) and isinstance(entry.get("since"), str)}


def _record_definitions(conn, specs, now, path, *, only=None):
    """Note each Playbook whose definition is new or changed, and since when it was active: the earliest of the
    file's modification, a run this same definition already made (a targeted run before any ordinary tick), and
    now. A targeted tick (ONLY) notes its own Playbook and keeps every other record as it is. Returns True when
    the record changed. Called inside the runner's write transaction."""
    try:
        edited = min(float(now), config_path(path).stat().st_mtime)
    except (OSError, AttributeError, TypeError, ValueError):
        edited = float(now)
    try:
        runs = read_runs(conn)
    except PlaybookError:
        runs = {}
    current = read_definitions(conn)
    updated = dict(current) if only is not None else {}
    for spec in specs:
        if only is not None and spec["id"] != only:
            continue
        key = definition_digest(spec)
        kept = current.get(spec["id"])
        if kept is not None and kept["key"] == key:
            updated[spec["id"]] = kept
            continue
        first = edited
        receipt = runs.get(spec["id"], {})
        if receipt.get(DEFINITION_FIELD) == key:
            ran = _receipt_time(receipt.get("last_run_at"))
            first = min(first, ran) if ran is not None else first
        updated[spec["id"]] = {"key": key, "since": presets._iso(dt.datetime.fromtimestamp(first, dt.timezone.utc))}
    if updated == current:
        return False
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (DEFINITIONS_KEY, json.dumps(updated, sort_keys=True)))
    return True


def save_runs(conn, runs):
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (RUNS_KEY, json.dumps(runs, allow_nan=False)))


def wake_slot_still_due(conn, playbook_id, slot, now, config_fn, *, owner, target):
    """For the delivery drain at dispatch: is this Playbook still configured, enabled and assigned to the queued
    wake's workspace and target, and its slot still the due one? False when it was removed or reassigned (a new
    assignment is woken only by a claim of its own); None when the Playbooks file can't be read now."""
    config = config_fn()
    try:
        specs = load(config)
    except (PlaybookError, OSError):
        return None
    spec = next((s for s in specs if s["id"] == playbook_id), None)
    if spec is None or due_slot(spec, presets.preset_timezone(conn), now) != slot:
        return False
    workspace = next((w for w in config["workspaces"] if w["id"] == spec["workspace"]), None)
    return workspace is not None and (workspace["id"], workspace["orchestrator"]) == (owner, target)


def preflight(spec):
    argv = spec.get("preflight")
    if argv is None:
        return "actionable"
    fd = _binary_fd(argv)
    try:
        # macOS /dev/fd duplicates descriptors for open(), but cannot exec the verified file.
        # Where the kernel does not expose executable descriptor paths, fail closed.
        if not os.path.isdir("/proc/self/fd"):
            return "error"
        fd_exec = f"/proc/self/fd/{fd}"
        result = subprocess.run(argv, executable=fd_exec, pass_fds=(fd,), shell=False,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=30, cwd="/",
                                env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"})
        return {0: "actionable", 10: "quiet"}.get(result.returncode, "error")
    except (OSError, subprocess.TimeoutExpired):
        return "error"
    finally:
        os.close(fd)


def wake(spec, skill, config, priorities=None):
    """The wake request for tick() to queue with its claim. The delivery queue sends it over the same-UID,
    foreground-process-verified local path (desk_d.DeskDaemon._scheduled_wake_transport). The card it asks for
    carries the Playbook as its routine (the run's completion receipt); a run that sends none replaces the woken
    role's checkpoint.md instead (role_contract.playbook_receipt_prompt). The workspace's team priority rides along."""
    import focus_state
    import role_contract

    workspace = next(w for w in config["workspaces"] if w["id"] == spec["workspace"])
    prompt = (f"Run the Steer Playbook {spec['id']}. Read SKILL.md at {json.dumps(str(skill))}. "
              f"Send at most one card, with --routine {spec['id']}. "
              "Propose changes only; obtain operator approval before mutations. "
              + role_contract.playbook_receipt_prompt(workspace["orchestrator"], role_contract.roles_root()))
    prompt += focus_state.priority_suffix((priorities or {}).get(workspace["id"]))
    return {"owner": workspace["id"], "target": workspace["orchestrator"], "prompt": prompt}


def tick(db_path, config, *, now=None, dry_run=False, only=None, path=None):
    """Same claim, queue and settle rules as preset_runner.tick; a slot stays due for catchup_minutes."""
    import desk_d
    now = time.time() if now is None else now
    try:
        specs = load(config, path)
    except PlaybookError as exc:
        return {"ok": False, "runs": [], "warnings": [f"playbooks configuration invalid: {exc}"], "dry_run": dry_run}
    except OSError:
        return {"ok": False, "runs": [], "warnings": ["playbooks configuration invalid: unreadable file"], "dry_run": dry_run}
    if only is not None and only not in {s["id"] for s in specs}:
        raise PlaybookError("unknown user playbook")
    runs = []
    if not specs and (dry_run or not Path(db_path).exists()):
        return {"ok": True, "runs": [], "warnings": [], "dry_run": dry_run}
    import preset_runner
    import role_contract
    roles_root = role_contract.roles_root()
    verdicts = []
    uri = Path(db_path).resolve().as_uri() + ("?mode=ro" if dry_run else "?mode=rw")
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
        gate = preset_runner.gate_status(conn, config, now, alert=not dry_run)
        if not dry_run:
            # Every tick notes the definitions it sees (a targeted one, its own). An ordinary tick also settles a
            # wake a Playbook removed from the file still waits on: it never comes due again.
            conn.execute("BEGIN IMMEDIATE")
            try:
                removed = []
                if only is None:
                    state = read_runs(conn)
                    configured = {s["id"] for s in specs}
                    removed = [receipt for pid, receipt in state.items()
                               if pid not in configured and desk_d.settle_scheduled_wake(conn, receipt, still_due=False)]
                    if removed:
                        save_runs(conn, state)
                        runs.extend(dict(receipt) for receipt in removed)
                if _record_definitions(conn, specs, now, path, only=only) or removed:
                    conn.commit()
                else:
                    conn.rollback()
            except Exception:
                conn.rollback()
                raise
        for spec in specs:
            if only and spec["id"] != only:
                continue
            if not dry_run:
                conn.execute("BEGIN IMMEDIATE")
            try:
                slot = due_slot(spec, presets.preset_timezone(conn), now)
                state = read_runs(conn)
                previous = state.get(spec["id"], {})
                settled = not dry_run and desk_d.settle_scheduled_wake(
                    conn, previous, still_due=slot == previous.get("slot"))
                verdict = None if dry_run else desk_d.reconcile_playbook_receipt(
                    conn, previous, routine_id=spec["id"], owner=previous.get("owner"),
                    target_role=previous.get("target"), roles_root=roles_root, now_ts=now)
                if settled or verdict:
                    settled = True
                    save_runs(conn, state)
                    runs.append(dict(previous))
                    if verdict:
                        verdicts.append((spec["id"], verdict))
                if (slot is None or (isinstance(previous.get("slot"), str) and slot <= previous["slot"])
                        or (not dry_run and previous.get("status") in ("busy", "awaiting_receipt"))):
                    # Not due, already claimed, or a wake still mid-send or awaiting its receipt: one wake per
                    # Playbook at a time.
                    if not dry_run:
                        conn.commit() if settled else conn.rollback()
                    continue
                claim_id = secrets.token_hex(8)
                digest = definition_digest(spec)
                same_definition = previous.get(DEFINITION_FIELD) == digest
                row = {"id": spec["id"], "slot": slot, "claim_id": claim_id, "status": "running",
                       DEFINITION_FIELD: digest,
                       "last_run_at": presets._iso(dt.datetime.fromtimestamp(now, dt.timezone.utc)),
                       "last_useful_at": previous.get("last_useful_at") if same_definition else None,
                       "missed_runs": int(previous.get("missed_runs") or 0)}
                if not dry_run:
                    state[spec["id"]] = row
                    save_runs(conn, state)
                    conn.commit()
            except Exception:
                if not dry_run:
                    conn.rollback()
                raise
            request = None
            try:
                skill = resolve_skill(spec["skill"])
                outcome = "missing-skill" if skill is None else preflight(spec)
                if outcome == "actionable" and not dry_run:
                    if gate.get("blocked"):
                        outcome = "quota_skipped"  # over today's quota cap: the slot is recorded, no wake is queued
                    else:
                        outcome = wake(spec, skill, config, preset_runner.read_priorities(conn))
                        if isinstance(outcome, dict):
                            request, outcome = outcome, "queued"
            except Exception:
                outcome = "error"
            row.update(last_result="quota-cap" if outcome == "quota_skipped" else outcome,
                       status={"uncertain": "ambiguous", "busy": "error", "queued": "busy"}.get(outcome, outcome))
            if outcome in ("quiet", "woken"):
                row["last_useful_at"] = row["last_run_at"]
            if not dry_run:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    state = read_runs(conn)
                    current = state.get(spec["id"], {})
                    if current.get("claim_id") == claim_id and current.get("slot") == slot:
                        if request is not None:
                            # Queued with the claim it belongs to, so a superseded claim never leaves a wake behind.
                            row["delivery_id"] = desk_d.enqueue_scheduled_wake(
                                conn, request["owner"], request["target"], request["prompt"],
                                desk_d.scheduled_wake_key("playbook", spec["id"], slot), now)
                            row["owner"], row["target"] = request["owner"], request["target"]
                        state[spec["id"]] = row
                        save_runs(conn, state)
                        conn.commit()
                        if outcome == "quiet":
                            verdicts.append((spec["id"], "quiet"))
                    else:
                        conn.rollback()
                except Exception:
                    conn.rollback()
                    raise
            runs.append(row)
    if not dry_run:
        preset_runner.settle_receipt_alerts(config, db_path, verdicts)
    return {"ok": all(r["status"] in ("quiet", "woken", "actionable", "busy", "awaiting_receipt", "done", "quota_skipped")
                      for r in runs),
            "runs": runs, "warnings": [], "dry_run": dry_run}


def inspect(config, db_path=None, *, path=None, now=None, only=None):
    """Safe public projections shared by CLI, System and doctor; no executable argv or paths."""
    now = time.time() if now is None else now
    warnings, rows = [], []
    try:
        specs = load(config, path)
    except PlaybookError as exc:
        return {"ok": False, "playbooks": [], "warnings": [f"playbooks configuration invalid: {exc}"]}
    except OSError:
        return {"ok": False, "playbooks": [], "warnings": ["playbooks configuration invalid: unreadable file"]}
    if only is not None and only not in {s["id"] for s in specs}:
        raise PlaybookError("unknown user playbook")
    runs, zone = {}, "UTC"
    if db_path is not None:
        try:
            with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                runs, zone = read_runs(conn), presets.preset_timezone(conn)
        except (OSError, ValueError, RecursionError, sqlite3.Error):
            if specs:
                warnings.append("playbook receipts unreadable")
    for spec in specs:
        if only and spec["id"] != only:
            continue
        receipt = runs.get(spec["id"], {})
        problem = receipt_problem(receipt)
        if problem:
            receipt = {}
        status = "unreadable" if problem else receipt.get("status") or "pending"
        if status == "running":
            raw_run = receipt.get("last_run_at")
            if isinstance(raw_run, str):
                try:
                    age = now - dt.datetime.fromisoformat(raw_run.replace("Z", "+00:00")).timestamp()
                except (ValueError, TypeError):
                    age = 901
            else:
                age = 901
            if age > 900:
                status = "interrupted"
        missing = resolve_skill(spec["skill"]) is None
        if missing and spec["enabled"]:
            # A disabled entry's missing skill is shown on its row (skill_missing) and never fails the file.
            warnings.append(f"{spec['id']}: missing skill")
            status = "missing-skill"
        if not spec["enabled"]:
            status = "disabled"
        rows.append({"id": spec["id"], "title": spec["title"], "owner": spec["workspace"],
                     "definition": definition_digest(spec),
                     "receipt_definition": receipt.get(DEFINITION_FIELD) if isinstance(receipt.get(DEFINITION_FIELD), str) else None,
                     "schedule": spec["schedule"], "timezone": zone, "skill": spec["skill"],
                     "enabled": spec["enabled"], "has_preflight": "preflight" in spec, "status": status,
                     "skill_missing": missing, "receipt_problem": problem,
                     "last_run_at": receipt.get("last_run_at"), "last_result": receipt.get("last_result"),
                     "last_useful_at": receipt.get("last_useful_at"),
                     "missed_runs": receipt["missed_runs"] if type(receipt.get("missed_runs")) is int else 0,
                     "mode": "routine", "kind": "cli_skill" if "preflight" in spec else "skill",
                     "trigger": "schedule", "source": "user-playbook", "summary": "", "next_run_at": None,
                     "expires": None, "script_name": "", "template": "", "on_change": False,
                     "max_minutes": None, "trigger_label": "", "snapshot_stale": False})
    return {"ok": not warnings, "playbooks": rows, "warnings": warnings}
