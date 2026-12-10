"""Read-only host pressure probes and a persisted, zero-token sustained-pressure gate."""
from __future__ import annotations

from contextlib import closing
import json
import os
import re
import shutil
import time
from pathlib import Path

import steer_paths
from steer_validate import credential_like

PROFILES = {
    "laptop": {"ram_free_pct": 20, "swap_used_pct": 50, "load_per_core": .85},
    "workstation": {"ram_free_pct": 12, "swap_used_pct": 85, "memory_full_psi_pct": 20, "disk_used_pct": 90},
    "server": {"ram_free_pct": 8, "swap_used_pct": 90, "memory_full_psi_pct": 30, "disk_used_pct": 92},
}
SAMPLE_SECONDS = 60
COOLDOWN_SECONDS = 1800
SWAP_PSI_THRESHOLD = 5.0
METRIC_TEXT = {
    "ram_free_pct": ("RAM free", "free RAM was {value}"),
    "memory_full_psi_pct": ("Memory stall (PSI)", "memory stall reached {value}"),
    "swap_used_pct": ("Swap used", "swap was {value} full"),
    "disk_used_pct": ("Disk used", "the disk was {value} full"),
    "load_per_core": ("CPU load/core", "CPU load was {value} per core"),
}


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


def swap_ram_threshold(profile):
    return min(25.0, PROFILES[profile]["ram_free_pct"] * 1.5)


def breaches(metrics, profile):
    thresholds = PROFILES[profile]
    ram = metrics.get("ram_free_pct")
    psi = metrics.get("memory_full_psi_pct")
    swap = metrics.get("swap_used_pct")
    out = [key for key, limit in thresholds.items()
           if key not in ("ram_free_pct", "swap_used_pct")
           and metrics.get(key) is not None and metrics[key] > limit]
    if ram is not None and ram < thresholds["ram_free_pct"]:
        out.append("ram_free_pct")
    if swap is not None and swap >= thresholds["swap_used_pct"] and (
        (psi is not None and psi >= SWAP_PSI_THRESHOLD)
        or (ram is not None and ram <= swap_ram_threshold(profile))
    ):
        out.append("swap_used_pct")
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
    prior_breaches = set(previous.get("breached_signals", []))
    if not previous.get("swap_requires_memory_stress"):
        prior_breaches.discard("swap_used_pct")
    sustained = sorted(set(current) & prior_breaches) if continuous else []
    state = {"profile": profile, "sampled_at": now, "breached_signals": current,
             "sustained_signals": sustained, "last_sent_at": previous.get("last_sent_at", 0),
             "swap_requires_memory_stress": True}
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


def metric_value(signal, value, *, snapshot=False):
    if signal == "load_per_core":
        return f"{value:.2f}"
    return f"{value:.1f}%" if snapshot else f"{value:g}%"


def process_name(proc_root, pid):
    # Read the kernel's short process name only. Some processes set it themselves.
    name, _, _ = read_text(proc_root / str(pid) / "comm", limit=256).partition(" ")
    name = name.rsplit("/", 1)[-1]
    if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,31}", name) and not credential_like(name):
        return name
    return "unknown"


def alert_content(result, proc_root=Path("/proc")):
    profile = result["profile"]
    metrics = result["metrics"]
    signals = result["sustained_signals"]
    thresholds = PROFILES[profile]
    memory_signals = {"ram_free_pct", "memory_full_psi_pct", "swap_used_pct"}
    subject = "Sustained host pressure"
    if set(signals) <= memory_signals:
        subject = "Host memory pressure"
    elif signals == ["disk_used_pct"]:
        subject = f"Host disk pressure ({metrics['disk_used_pct']:.0f}% full)"
    elif signals == ["load_per_core"]:
        subject = "Host CPU pressure"
    elif signals == ["thermal_limit"]:
        subject = "Host thermal pressure"

    breach_lines = []
    summary = []
    for signal in signals:
        if signal == "thermal_limit":
            breach_lines.append("- Thermal limit active (hardware trip point or CPU throttling reported).")
            summary.append("the host hit a thermal limit")
            continue
        label, description = METRIC_TEXT[signal]
        value = metric_value(signal, metrics[signal], snapshot=True)
        limit = metric_value(signal, thresholds[signal])
        if signal == "swap_used_pct":
            rule = (f"at least {limit} with either memory stall of {SWAP_PSI_THRESHOLD:g}% or more "
                    f"or free RAM of {swap_ram_threshold(profile):g}% or less")
        else:
            comparison = "below" if signal == "ram_free_pct" else "above"
            rule = f"{comparison} {limit}"
        breach_lines.append(f"- {label}: {value} (alerts {rule}).")
        rounded = value if signal == "load_per_core" else f"{metrics[signal]:.0f}%"
        summary.append(description.format(value=rounded))

    snapshot = [f"- {label}: {metric_value(signal, metrics[signal], snapshot=True)}"
                for signal, (label, _) in METRIC_TEXT.items() if metrics.get(signal) is not None]
    snapshot.append(f"- Profile: {profile}")

    processes = []
    seen = set()
    top = result.get("top_processes", {})
    for group in ("cpu", "rss"):
        for row in top.get(group, [])[:3]:
            pid = row["pid"]
            if pid in seen:
                continue
            seen.add(pid)
            name = process_name(proc_root, pid)
            processes.append(f"- PID {pid} · {name} · {row['cpu_pct']:.0f}% CPU · {row['rss_bytes'] / 2**20:.0f} MiB RAM")

    context = "\n\n".join((
        "\n".join(["## What breached", *breach_lines]),
        "\n".join(["## Host snapshot", *snapshot]),
        "\n".join(["## Top processes", *(processes or ["- Process data unavailable."])]),
    ))
    observed = " and ".join(filter(None, (", ".join(summary[:-1]), summary[-1])))
    body = f"{observed[0].upper()}{observed[1:]} across two consecutive samples."
    return subject, body, context


def deliver(result, *, config, db_path):
    import desk_d
    import steer_setup

    owner = config.get("system_owner") or config["local_owner"]
    subject, body, context = alert_content(result)
    with closing(desk_d.DeskDaemon(db_path=Path(db_path))) as daemon:
        queued = False
        if desk_d.dump_prefix_owner(f"{owner}: ") == owner:
            key = f"host-pressure-{int(result['sampled_at'] // COOLDOWN_SECONDS)}"
            response = daemon.submit_pwa_dump(
                owner=owner,
                idempotency_key=key,
                idempotency_hash=desk_d.compute_idempotency_request_hash("/api/dump", {"watch": key, "owner": owner}),
                text=(f"{owner}: Investigate sustained host pressure and report what you find. "
                      f"Ask for approval before changing workloads.\n\n{body}\n\n{context}"),
            )
            queued = response.get("status") == "routed"
        if queued:
            action = "System has been asked to investigate and will follow up if you need to act."
        else:
            action = "Review the host now because Steer could not request System triage."
        alert = {
            "alert_key": "host-pressure", "severity": "watch", "urgency": "normal",
            "subject": subject, "body": f"{body} {action}", "context": context, "links": [],
            "alert_meta": {"alert_key": "host-pressure", "severity": "watch", "source": "monitor",
                           "owner_label": "System", "wake_status": "queued" if queued else "action_needed"},
        }
        steer_setup.send_local_alert(daemon, owner=owner, alert=alert)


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
                    deliver(result, config=config, db_path=db_path)
                    state["last_sent_at"] = now
                    result["delivered"] = True
            state["processes"] = counters
            private_state.write_private_json(path, state)
        return result
