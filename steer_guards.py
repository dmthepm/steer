"""Built-in watch metadata, local watchdog disclosure and the server's quiet timer tick."""
import math
import time
from pathlib import Path

import host_pressure
import steer_paths

LABELS = {"ram_free_pct": "RAM available", "swap_used_pct": "Swap used", "memory_full_psi_pct": "Memory full PSI", "disk_used_pct": "Disk used", "load_per_core": "Load per core"}

GUARD_SPECS = (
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
        elif pid == "release-updates":
            status = "One release approval card · does not wake System"
        else:
            status = "Configured" if enabled else "Off · not configured"
            if watchdog["heartbeat_age_seconds"] is not None:
                status += f" · last accepted heartbeat {watchdog['heartbeat_age_seconds']}s ago"
        row = {**spec, "owner": "steer", "mode": "watch", "kind": "watch", "preset": True,
               "enabled": enabled, "status": "scheduled" if enabled else "disabled", "timezone": "UTC",
               "slot_label": spec["cadence"], "skill": "", "script_name": {"host-pressure": "steer host-pressure --wake", "release-updates": "steer update-check --send", "off-host-watchdog": "watchdog_heartbeat.py"}[pid],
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
