"""Read-only host pressure probes and a persisted, zero-token sustained-pressure gate."""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import steer_paths

PROFILES = {
    "laptop": {"ram_free_pct": 20, "swap_used_pct": 50, "load_per_core": .85},
    "workstation": {"ram_free_pct": 12, "swap_used_pct": 85, "memory_full_psi_pct": 20, "disk_used_pct": 90},
    "server": {"ram_free_pct": 8, "swap_used_pct": 90, "memory_full_psi_pct": 30, "disk_used_pct": 92},
}
SAMPLE_SECONDS = 60
COOLDOWN_SECONDS = 1800


def read_text(path, limit=65536):
    try:
        with Path(path).open(encoding="utf-8") as source:
            return source.read(limit).strip()
    except (OSError, UnicodeError):
        return ""


def detect_profile(sys_root=Path("/sys")):
    """Battery/portable chassis wins; explicit server chassis wins; AC desktops default to workstation."""
    supplies = sys_root / "class/power_supply"
    if any(read_text(p / "type") == "Battery" for p in supplies.glob("*")):
        return "laptop"
    chassis = read_text(sys_root / "class/dmi/id/chassis_type")
    if chassis in {"8", "9", "10", "11", "14", "30", "31", "32"}:
        return "laptop"
    if chassis in {"17", "23", "28", "29"}:
        return "server"
    # Absence of a display alone also describes headless mini-PC workstations.
    return "workstation"


def active_profile(config, sys_root=Path("/sys")):
    selected = (config.get("runtime") or {}).get("host_pressure_profile", "auto")
    return detect_profile(sys_root) if selected == "auto" else selected


def sample(proc_root=Path("/proc"), sys_root=Path("/sys")):
    metrics = {}
    mem = {}
    for line in read_text(proc_root / "meminfo").splitlines():
        key, _, value = line.partition(":")
        try:
            mem[key] = float(value.split()[0])
        except (ValueError, IndexError):
            continue
    if mem.get("MemTotal"):
        metrics["ram_free_pct"] = 100 * mem.get("MemAvailable", mem.get("MemFree", 0)) / mem["MemTotal"]
    if mem.get("SwapTotal"):
        metrics["swap_used_pct"] = 100 * (1 - mem.get("SwapFree", 0) / mem["SwapTotal"])
    for line in read_text(proc_root / "pressure/memory").splitlines():
        if line.startswith("full "):
            for field in line.split()[1:]:
                if field.startswith("avg10="):
                    try:
                        metrics["memory_full_psi_pct"] = float(field[6:])
                    except ValueError:
                        pass
    try:
        metrics["load_per_core"] = os.getloadavg()[0] / (os.cpu_count() or 1)
    except (OSError, AttributeError):
        pass
    try:
        disk = shutil.disk_usage("/")
        metrics["disk_used_pct"] = 100 * disk.used / disk.total
    except OSError:
        pass
    # Thermal trip points report actual hardware limits, rather than guessed CPU temperatures.
    thermal_limit = False
    for zone in (sys_root / "class/thermal").glob("thermal_zone*"):
        try:
            current = int(read_text(zone / "temp"))
        except ValueError:
            continue
        for trip in zone.glob("trip_point_*_type"):
            if read_text(trip) in {"hot", "critical", "passive"}:
                try:
                    thermal_limit |= current >= int(read_text(trip.with_name(trip.name.replace("_type", "_temp")))) > 0
                except ValueError:
                    pass
    for device in (sys_root / "class/thermal").glob("cooling_device*"):
        if read_text(device / "type").lower().startswith(("processor", "cpufreq")):
            try:
                thermal_limit |= int(read_text(device / "cur_state")) > 0
            except ValueError:
                pass
    metrics["thermal_limit"] = thermal_limit
    return metrics


def breaches(metrics, profile):
    out = [key for key, limit in PROFILES[profile].items() if key in metrics and
           (metrics[key] < limit if key == "ram_free_pct" else metrics[key] > limit)]
    if metrics.get("thermal_limit"):
        out.append("thermal_limit")
    return sorted(out)


def process_counters(proc_root=Path("/proc")):
    """Only numeric PID, start time, CPU ticks and RSS. Never read cmdline, comm or environ."""
    out = {}
    for entry in proc_root.glob("[0-9]*"):
        try:
            fields = read_text(entry / "stat").rsplit(")", 1)[1].split()
            out[entry.name] = {"start": int(fields[19]), "ticks": int(fields[11]) + int(fields[12]),
                               "rss_bytes": max(0, int(fields[21])) * os.sysconf("SC_PAGE_SIZE")}
        except (ValueError, IndexError, OSError):
            continue
    return out


def top_processes(current, previous, elapsed):
    hz = os.sysconf("SC_CLK_TCK")
    rows = []
    for pid, values in current.items():
        before = previous.get(pid, {})
        delta = max(0, values["ticks"] - before.get("ticks", values["ticks"])) if before.get("start") == values["start"] else 0
        rows.append({"pid": int(pid), "rss_bytes": values["rss_bytes"],
                     "cpu_pct": round(100 * delta / hz / elapsed, 1) if elapsed > 0 else 0})
    return {"rss": sorted(rows, key=lambda r: r["rss_bytes"], reverse=True)[:3],
            "cpu": sorted(rows, key=lambda r: r["cpu_pct"], reverse=True)[:3]}


def advance(previous, metrics, profile, now):
    """Same signal on two samples at least a minute apart, with bounded continuity and cooldown."""
    last = previous.get("sampled_at", 0)
    if now - last < SAMPLE_SECONDS:
        return previous, False
    current = breaches(metrics, profile)
    continuous = SAMPLE_SECONDS <= now - last <= SAMPLE_SECONDS * 3 and previous.get("profile") == profile
    sustained = sorted(set(current) & set(previous.get("breached_signals", []))) if continuous else []
    state = {"profile": profile, "sampled_at": now, "breached_signals": current,
             "sustained_signals": sustained, "last_sent_at": previous.get("last_sent_at", 0)}
    due = bool(sustained) and (not state["last_sent_at"] or now - state["last_sent_at"] >= COOLDOWN_SECONDS)
    return state, due


def read_state(path):
    try:
        value = json.loads(read_text(path, limit=1048576))
        if not isinstance(value, dict):
            return {}
        for field in ("sampled_at", "last_sent_at"):
            if field in value and (type(value[field]) not in (int, float) or not 0 <= value[field] < 1e12):
                return {}
        processes = value.get("processes", {})
        if not isinstance(processes, dict):
            return {}
        for pid, counters in processes.items():
            if not pid.isdigit() or not isinstance(counters, dict) or any(type(counters.get(k)) is not int or counters[k] < 0 for k in ("ticks", "start", "rss_bytes")):
                return {}
        if not isinstance(value.get("breached_signals", []), list) or not all(isinstance(s, str) for s in value.get("breached_signals", [])):
            return {}
        return value
    except (ValueError, TypeError):
        return {}


def deliver(result, *, config, db_path, wake=False, send=False):
    import desk_d
    import steer_cli
    import steer_setup

    owner = config.get("system_owner") or config["local_owner"]
    if send:
        args = steer_cli.build_parser().parse_args([
            "alert", "--topic", "host-pressure", "--subject", "Sustained host pressure",
            "--body", "Host resources are under sustained pressure. Review before changing workloads.",
            "--context", "## Pressure\n" + json.dumps(result, sort_keys=True),
            "--owner", owner, "--db", str(db_path), "--send", "--json",
        ])
        steer_setup.run_alert(args, caller_biz=None)
    if wake:
        daemon = desk_d.DeskDaemon(db_path=Path(db_path))
        try:
            response = daemon.submit_pwa_dump(owner=owner, idempotency_key=f"host-pressure-{int(result['sampled_at'] // COOLDOWN_SECONDS)}", text=f"{owner}: Review sustained host pressure and propose a fix. Ask for approval before changing processes.\n" + json.dumps(result, sort_keys=True))
            if response.get("status") == "held":
                raise ValueError("host pressure wake held")
        finally:
            daemon.close()


def run(config, *, db_path, wake=False, send=False, now=None):
    import watchdog_heartbeat as private_state

    now = time.time() if now is None else now
    root = steer_paths.state_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / "host-pressure.json"
    with private_state.state_lock(root / "host-pressure.lock"):
        old = read_state(path)
        profile = active_profile(config)
        metrics = sample()
        state, due = advance(old, metrics, profile, now)
        result = {"ok": True, "sampled_at": now, "profile": profile, "thresholds": PROFILES[profile], "metrics": metrics,
                  "breached_signals": breaches(metrics, profile), "sustained_signals": state.get("sustained_signals", []),
                  "notification_due": due, "delivered": False}
        if state is not old:
            counters = process_counters()
            if due:
                result["top_processes"] = top_processes(counters, old.get("processes", {}), now - old.get("sampled_at", now))
                if wake or send:
                    deliver(result, config=config, db_path=db_path, wake=wake, send=send)
                    state["last_sent_at"] = now
                    result["delivered"] = True
            state["processes"] = counters
            private_state.write_private_json(path, state)
        return result
