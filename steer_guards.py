"""Built-in watch metadata, local watchdog disclosure and the server's quiet timer tick."""
import contextlib
import sqlite3
import math
import time
from pathlib import Path

import host_pressure
import steer_paths

LABELS = {"ram_free_pct": "RAM available", "swap_used_pct": "Swap used", "memory_full_psi_pct": "Memory full PSI", "disk_used_pct": "Disk used", "load_per_core": "Load per core"}

GUARD_SPECS = (
    {"id": "agent-blocked", "title": "Blocked agents", "subtitle": "Alerts after five minutes blocked or in error", "schedule": "* * * * *", "cadence": "Every minute"},
    {"id": "host-pressure", "title": "Host pressure watch", "subtitle": "Wakes System only after sustained pressure", "schedule": "* * * * *", "cadence": "Every minute"},
    {"id": "release-updates", "title": "Release updates", "subtitle": "Sends one approval card per release", "schedule": "0 9 * * *", "cadence": "Daily"},
    {"id": "off-host-watchdog", "title": "Off-host outage watchdog", "subtitle": "Outage pushes from your own Worker", "schedule": "* * * * *", "cadence": "Every minute", "read_only": True},
)


def watchdog_view(now=None):
    import watchdog_heartbeat

    root = steer_paths.state_dir()
    configured = False
    try:
        watchdog_heartbeat.load_config(need_secret=False)
        configured = True
    except (watchdog_heartbeat.ConfigError, OSError):
        pass
    state = host_pressure.read_state(root / "watchdog-heartbeat.json")
    last = state.get("last_ok_at")
    age = max(0, int((time.time() if now is None else now) - last)) if type(last) in (int, float) and math.isfinite(last) and last > 0 else None
    return {"configured": configured, "heartbeat_age_seconds": age}


def rows(stored, config, now, *, demo=False):
    profile = "workstation" if demo else host_pressure.active_profile(config)
    thresholds = host_pressure.PROFILES[profile]
    watchdog = {"configured": False, "heartbeat_age_seconds": None} if demo else watchdog_view(now)
    out = []
    for spec in GUARD_SPECS:
        pid = spec["id"]
        enabled = watchdog["configured"] if spec.get("read_only") else stored[pid]["enabled"]
        status = "Healthy runs use zero tokens"
        if pid == "host-pressure":
            status = f"{profile} · 2 consecutive samples · 30m cooldown · wakes System"
        elif pid == "agent-blocked":
            status = f"Sustained {blocked_threshold(config):g}s · living alerts · zero tokens"
        elif pid == "release-updates":
            status = "One release approval card · does not wake System"
        else:
            status = "Configured" if enabled else "Off · not configured"
            if watchdog["heartbeat_age_seconds"] is not None:
                status += f" · last accepted heartbeat {watchdog['heartbeat_age_seconds']}s ago"
        row = {**spec, "owner": "steer", "mode": "watch", "kind": "watch", "preset": True,
               "enabled": enabled, "status": "scheduled" if enabled else "disabled", "timezone": "UTC",
               "slot_label": spec["cadence"], "skill": "", "script_name": {"agent-blocked": "steer presets tick --only agent-blocked", "host-pressure": "steer host-pressure --wake", "release-updates": "steer update-check --send", "off-host-watchdog": "watchdog_heartbeat.py"}[pid],
               "has_preflight": False, "status_line": status, "would_skip": None, "on_change": True,
               "updated_at": stored[pid]["updated_at"], "next_run_at": None, "last_run_at": None}
        row["guard_details"] = status
        if pid == "host-pressure":
            row.update(profile=profile, thresholds={**thresholds, "thermal_limit": True},
                       guard_details=" · ".join(f"{LABELS[k]} {'<' if k == 'ram_free_pct' else '>'} {v}{'' if k == 'load_per_core' else '%'}" for k, v in thresholds.items()) + " · thermal limit/throttle · read-only; proposes fixes")
        elif pid == "off-host-watchdog":
            row.update(watchdog, guard_details="Configured outside Steer · outage push only · does not wake System · heartbeat age is local acknowledgement, not a live Worker probe")
        out.append(row)
    return out


def tick(db_path, config, *, now=None):
    """Run the native scheduler from the server timer; disabled presets do no probe work."""
    import preset_runner
    return preset_runner.tick(db_path, config, now=now)


def living_alert(config, db_path, key, subject, resolved, body):
    """Use the normal alert lifecycle and escalation-only push path."""
    import desk_d
    import steer_cli
    import steer_setup

    owner = config.get("system_owner") or config["local_owner"]
    path = Path(db_path) if db_path else desk_d.DEFAULT_DB
    if resolved:
        if not path.exists():
            return
        with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as conn:
            if conn.execute("SELECT 1 FROM items WHERE owner=? AND alert_key=?", (owner, key)).fetchone() is None:
                return
    argv = ["alert", "--key", key, "--subject", subject, "--body", body,
            "--owner", owner, "--db", str(path), "--send", "--json"]
    if resolved:
        argv.append("--resolve")
    args = steer_cli.build_parser().parse_args(argv)
    steer_setup.run_alert(args, caller_biz=None)


def agent_states(config):
    """Read bounded HC metadata from an owner-validated executable, without routed HC env."""
    import json
    import subprocess
    import desk_d
    from steer_quota import discover_agy

    binary = discover_agy(config.get("runtime", {}).get("hc_bin", ""), tool="hc")
    if not binary:
        return None
    try:
        proc = subprocess.run([binary, "ls", "--json"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=5, env=desk_d._clean_hc_env())
        if proc.returncode or len(proc.stdout) > 1024 * 1024:
            return None
        raw = json.loads(proc.stdout)
        terms = raw.get("terminals") if isinstance(raw, dict) else raw
        if not isinstance(terms, list) or len(terms) > 4096:
            return None
        return parse_agent_states(terms)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def parse_agent_states(terms):
    import re
    states = {}
    for term in terms:
        if not isinstance(term, dict):
            continue
        slug = term.get("name")
        if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug):
            continue
        if slug in states:
            return None
        status = term.get("status")
        state = status.get("state") if isinstance(status, dict) else status
        states[slug] = state if term.get("state", "live") == "live" else "unknown"
    return states


def blocked_threshold(config):
    value = config.get("runtime", {}).get("agent_blocked_seconds", 300)
    return value if type(value) in (int, float) and math.isfinite(value) and 60 <= value <= 86400 else 300


def check_agent_blocked(config, *, db_path, now):
    """Unknown or missing panes never imply recovery; gaps restart the sustained timer."""
    import json
    import watchdog_heartbeat

    states = agent_states(config)
    path = Path(db_path)
    with watchdog_heartbeat.state_lock(path.parent / "agent-blocked.lock"):
        with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key='agent_blocked'").fetchone()
            old = json.loads(row[0]) if row else {}
            tracked = old.get("agents", {})
            continuous = 0 <= now - old.get("sampled_at", now) <= 180
            for slug, state in (states or {}).items():
                previous = tracked.get(slug, {})
                key = f"agent:{slug}:blocked"
                if state in ("blocked", "error"):
                    since = previous.get("since", now) if continuous else now
                    if type(since) not in (int, float) or not math.isfinite(since) or since > now:
                        since = now
                    active = bool(previous.get("active"))
                    if now - since >= blocked_threshold(config):
                        living_alert(config, path, key, "Agent needs attention", False,
                                     f"Agent {slug} has remained blocked or in error. Review its terminal.")
                        active = True
                    tracked[slug] = {"since": since, "active": active}
                elif state in ("idle", "working", "ready", "busy", "done"):
                    if previous.get("active"):
                        living_alert(config, path, key, "Agent needs attention", True,
                                     f"Agent {slug} cleared its blocked state.")
                    tracked.pop(slug, None)
                elif previous:
                    tracked[slug] = {"since": None, "active": bool(previous.get("active"))}
            # Keep unresolved episodes, but discard timers for panes absent from this sample.
            tracked = {slug: value if states is not None and slug in states else {"since": None, "active": True}
                       for slug, value in tracked.items() if slug in (states or {}) or value.get("active")}
            conn.execute("INSERT INTO meta(key,value) VALUES('agent_blocked',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (json.dumps({"sampled_at": now, "agents": tracked}),))
            conn.commit()
    return "unknown" if states is None else "checked"
