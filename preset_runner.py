"""Deterministic scheduler for Steer's allowlisted Playbooks, with zero-token gates."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
from pathlib import Path
import secrets
import sqlite3
import time
from zoneinfo import ZoneInfo

import steer_presets as presets

RUNS_KEY = "routine_preset_runs"


def read_runs(conn):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (RUNS_KEY,)).fetchone()
    if row is None:
        return {}
    try:
        raw = json.loads(row[0])
    except RecursionError:
        raise ValueError("invalid preset run state") from None
    if not isinstance(raw, dict) or any(not isinstance(v, dict) for v in raw.values()):
        raise ValueError("invalid preset run state")
    return raw


def save_runs(conn, runs):
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (RUNS_KEY, json.dumps(runs, allow_nan=False)))


def due_slot(spec, entry, zone, now):
    if not entry["enabled"] or spec.get("read_only"):
        return None
    utc = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    if spec["id"] in ("host-pressure", "agent-blocked"):
        return utc.strftime("%Y-%m-%dT%H:%M")
    if spec["id"] in ("release-updates", "agent-currency"):
        return utc.strftime("%Y-%m-%d") if utc.hour >= 9 else None
    local = utc.astimezone(ZoneInfo(zone))
    minute, hour, _, _, dow = presets.SLOTS_BY_ID[entry["slot"]]["cron"].split()
    if local.weekday() != (int(dow) - 1) % 7 or (local.hour, local.minute) < (int(hour), int(minute)):
        return None
    return local.strftime("%Y-%m-%d")


def schedule(spec, entry, zone):
    """When due_slot first makes this preset due, as (cron, timezone); None for a read-only preset.

    Doctor reads it to judge a receipt against the latest due time. Kept beside due_slot, which stays the
    runner's own rule (a test holds the two together)."""
    if spec.get("read_only"):
        return None
    if spec["id"] in ("host-pressure", "agent-blocked"):
        return "* * * * *", "UTC"
    if spec["id"] in ("release-updates", "agent-currency"):
        return "0 9 * * *", "UTC"
    return presets.SLOTS_BY_ID[entry["slot"]]["cron"], zone


def wake_slot_still_due(conn, preset_id, slot, now, config_fn, *, owner, target):
    """For the delivery drain at dispatch: is this preset's queued wake slot still the due one, and does the
    wake still go to the configured system workspace and target? A reassigned wake is withdrawn; the new
    assignment is woken only by a claim of its own."""
    spec = presets.SPECS_BY_ID.get(preset_id)
    if spec is None:
        return False
    entry = presets.read_stored_presets(conn).get(preset_id)
    if entry is None or due_slot(spec, entry, presets.preset_timezone(conn), now) != slot:
        return False
    request = wake(spec, config_fn())
    return isinstance(request, dict) and (request["owner"], request["target"]) == (owner, target)


def preflight(pid, conn, db_path, now):
    import desk_d
    if pid == "evenings-back":
        return 0 if desk_d.evening_push_stats(conn, days=7, now_ts=now)["evening_pushes"] > 0 else 10
    if pid == "stale-queue-sweep":
        return 0 if desk_d.stale_queue_stats(conn, days=7, now_ts=now)["stale_count"] > 0 else 10
    if pid == "product-council":
        return 0 if desk_d.product_council_stats(conn, days=7, now_ts=now)["has_signal"] else 10
    if pid == "balance-deck-curate":
        stats = desk_d.balance_deck_stats(conn, days=7, now_ts=now,
                                        deck_path=Path(db_path).parent / "balance-deck/deck.json")
        return 0 if stats["needs_curate"] else 10
    if pid == "curate-reading-mix":
        import reading_mix_fetch
        return reading_mix_fetch.preflight_status(Path(db_path).parent,
                   now=dt.datetime.fromtimestamp(now, dt.timezone.utc))[0]
    if pid == "patch-check":
        import host_updates
        return host_updates.preflight(Path(db_path).parent, now)
    raise ValueError("unknown preflight")


def wake(spec, config):
    """The wake request for tick() to queue with its claim. The delivery queue sends it over the same-UID,
    foreground-process-verified local path (desk_d.DeskDaemon._scheduled_wake_transport)."""
    owner = config.get("system_owner") or config.get("local_owner")
    ws = next((w for w in config.get("workspaces", []) if w["id"] == owner), None)
    if ws is None:
        return "error"
    skill = presets.BUNDLED_SKILLS_DIR / spec["skill"] / "SKILL.md"
    if not skill.is_file():
        return "error"
    prompt = (f"Run the Steer {spec['id']} Playbook. Its read-only preflight found work. "
              f"Read {skill}. Send at most one approval card for this run. "
              "Propose changes only; do not mutate settings, files or close cards before operator approval.")
    return {"owner": owner, "target": ws["orchestrator"], "prompt": prompt}


def execute(spec, conn, db_path, config, now, dry_run):
    pid = spec["id"]
    if pid == "agent-blocked":
        if dry_run:
            return "due"
        import steer_guards
        status = steer_guards.check_agent_blocked(config, db_path=db_path, now=now)
        steer_guards.check_roles_down(config, db_path=db_path, now=now)
        import role_wake
        role_wake.check(config, db_path=db_path, now=now)  # a no-op until a role directory exists
        return status
    if pid == "host-pressure":
        if not dry_run:
            import host_pressure
            host_pressure.run(config, db_path=db_path, wake=True, now=now)
        return "due" if dry_run else "checked"
    if pid == "release-updates":
        if not dry_run:
            import steer_cli
            args = steer_cli.build_parser().parse_args(["update-check", "--send", "--json"])
            res = steer_cli.handle_update_check(args, caller_user=steer_cli.OPERATOR_USERNAME,
                                                caller_biz=None, db_path=Path(db_path))
            if isinstance(res, dict) and res.get("ok") is False:
                return "error"  # a release approval could not be reconciled; doctor shows it
        return "due" if dry_run else "checked"
    if pid == "agent-currency":
        if dry_run:
            return "due"
        import agent_currency
        return agent_currency.run_guard(config, db_path=db_path, now=now)
    rc = preflight(pid, conn, db_path, now)
    if rc == 10:
        return "quiet"
    if rc != 0:
        return "error"
    return "actionable" if dry_run else wake(spec, config)


def tick(db_path, config, *, now=None, dry_run=False, only=None):
    """Claim before execution so overlapping ticks/crashes cannot repeat a wake in one slot.

    A wake is queued with its claim in one transaction (one queue row per slot) and the card delivery
    queue sends it, deferring while the agent is busy. Later ticks settle the receipt from that row:
    the slot is done once the wake is delivered; a wake still queued when the slot stops being due
    (weekly: the end of its scheduled local day) is withdrawn and counted in missed_runs. Uncertain
    and held sends stay recorded until the next slot; nothing re-sends a possibly delivered wake.
    Dry runs read preflights but never claim slots, sample guards, send or write state.
    """
    if only is not None and only not in presets.SPECS_BY_ID:
        raise ValueError("unknown preset")
    import desk_d
    now = time.time() if now is None else now
    path = Path(db_path).resolve()
    runs = []
    quota_warning = []
    if only is None and not dry_run:
        import steer_guards
        import watchdog_heartbeat
        try:
            steer_guards.check_quota(config, db_path=path, now=now)
        except watchdog_heartbeat.ConfigError:
            pass  # Another scheduled tick owns the quota watch.
        except (OSError, ValueError, sqlite3.Error):
            quota_warning.append("quota watch unavailable")
    # closing() closes the connection; the inner `conn` context keeps sqlite3's commit-or-rollback on exit.
    with contextlib.closing(sqlite3.connect(path.as_uri() + ("?mode=ro" if dry_run else "?mode=rw"), uri=True, timeout=2)) as conn, conn:
        for spec in presets.PRESET_SPECS:
            if only and spec["id"] != only:
                continue
            if not dry_run:
                conn.execute("BEGIN IMMEDIATE")
            try:
                stored = presets.read_stored_presets(conn)
                slot = due_slot(spec, stored[spec["id"]], presets.preset_timezone(conn), now)
                state = read_runs(conn)
                prev = state.get(spec["id"], {})
                prev_slot = prev.get("slot")
                settled = not dry_run and desk_d.settle_scheduled_wake(conn, prev, still_due=slot == prev_slot)
                if settled:
                    save_runs(conn, state)
                    runs.append(dict(prev))
                if (slot is None or (isinstance(prev_slot, str) and slot <= prev_slot)
                        or (not dry_run and prev.get("status") == "busy")):
                    # Not due, already claimed, or a wake still mid-send: one wake per Playbook at a time.
                    if not dry_run:
                        conn.commit() if settled else conn.rollback()
                    continue
                claim_id = secrets.token_hex(8)
                row = {"id": spec["id"], "skill": spec["skill"], "slot": slot, "claim_id": claim_id,
                       "last_run_at": presets._iso(dt.datetime.fromtimestamp(now, dt.timezone.utc)),
                       "status": "running", "last_useful_at": prev.get("last_useful_at"),
                       "missed_runs": int(prev.get("missed_runs") or 0)}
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
                row["status"] = execute(spec, conn, path, config, now, dry_run)
                if isinstance(row["status"], dict):
                    request, row["status"] = row["status"], "queued"
                if row["status"] in ("quiet", "checked", "woken"):
                    row["last_useful_at"] = row["last_run_at"]
            except Exception:
                # Do not store exception text: external errors can contain paths or credentials.
                row["status"] = "error"
            row["last_result"] = row["status"]
            # Use the existing UI care states while retaining the exact delivery outcome.
            row["status"] = {"uncertain": "ambiguous", "busy": "error", "queued": "busy"}.get(row["status"], row["status"])
            if not dry_run:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    state = read_runs(conn)
                    cur = state.get(spec["id"])
                    if isinstance(cur, dict) and cur.get("claim_id") == claim_id and cur.get("slot") == slot:
                        if request is not None:
                            # Queued with the claim it belongs to, so a superseded claim never leaves a wake behind.
                            row["delivery_id"] = desk_d.enqueue_scheduled_wake(
                                conn, request["owner"], request["target"], request["prompt"],
                                desk_d.scheduled_wake_key("preset", spec["id"], slot), now)
                        state[spec["id"]] = row
                        save_runs(conn, state)
                        conn.commit()
                    else:
                        conn.rollback()
                except Exception:
                    conn.rollback()
                    raise
            runs.append(row)
    import user_playbooks
    try:
        custom = user_playbooks.tick(db_path, config, now=now, dry_run=dry_run) if only is None else {
            "ok": True, "runs": [], "warnings": []}
    except (OSError, ValueError, sqlite3.Error):
        custom = {"ok": False, "runs": [], "warnings": ["playbooks runner unavailable"]}
    return {"ok": all(r["status"] not in ("error", "ambiguous", "missed") for r in runs) and custom["ok"] and not quota_warning,
            "runs": runs + custom["runs"], "warnings": custom["warnings"] + quota_warning, "dry_run": dry_run}
