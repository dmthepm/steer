"""Read-only host pressure probes and a persisted, zero-token sustained-pressure gate."""
from __future__ import annotations

from contextlib import closing
import json
import os
try:
    import pwd
except ImportError:  # pragma: no cover - non-POSIX
    pwd = None
import re
import shutil
import time
from pathlib import Path

import steer_paths
from steer_validate import credential_like

# Memory warns early, while an agent can still close finished sessions before anything stalls or is killed.
PROFILES = {
    "laptop": {"ram_free_pct": 25, "swap_used_pct": 50, "load_per_core": .85},
    "workstation": {"ram_free_pct": 18, "swap_used_pct": 85, "memory_full_psi_pct": 10, "disk_used_pct": 90},
    "server": {"ram_free_pct": 12, "swap_used_pct": 90, "memory_full_psi_pct": 15, "disk_used_pct": 92},
}
MEMORY_SIGNALS = frozenset({"ram_free_pct", "memory_full_psi_pct", "swap_used_pct"})
SAMPLE_SECONDS = 60
COOLDOWN_SECONDS = 1800
SWAP_PSI_THRESHOLD = 5.0
SLICE_WARN_PCT = 70.0
HEAVY_OWNER_MIN_BYTES = 2**30  # below this no one team's sessions explain the pressure
CGROUP_USER_SLICE_ROOT = Path("/sys/fs/cgroup/user.slice")
METRIC_TEXT = {
    "ram_free_pct": "RAM free",
    "memory_full_psi_pct": "Memory stall (PSI)",
    "swap_used_pct": "Swap used",
    "disk_used_pct": "Disk used",
    "load_per_core": "CPU load/core",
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
    return PROFILES[profile]["ram_free_pct"]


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


SWAP_STRESS_CHANNELS = ("ram_free_pct", "memory_full_psi_pct")


def swap_triggers_in(metrics, profile):
    """Which stress channels (`ram_free_pct`, `memory_full_psi_pct`) triggered `swap_used_pct` in `metrics`."""
    swap = metrics.get("swap_used_pct")
    if swap is None or swap < PROFILES[profile]["swap_used_pct"]:
        return []
    out = []
    psi = metrics.get("memory_full_psi_pct")
    ram = metrics.get("ram_free_pct")
    if psi is not None and psi >= SWAP_PSI_THRESHOLD:
        out.append("memory_full_psi_pct")
    if ram is not None and ram <= swap_ram_threshold(profile):
        out.append("ram_free_pct")
    return sorted(out)


def signal_observed(signal, metrics, profile, swap_triggers=()):
    """True when `metrics` genuinely observed `signal` (missing readings never count as calm)."""
    if signal == "swap_used_pct":
        swap = metrics.get("swap_used_pct")
        if swap is None:
            return False
        if swap < PROFILES[profile]["swap_used_pct"]:
            return True
        needed = swap_triggers or SWAP_STRESS_CHANNELS
        return all(metrics.get(channel) is not None for channel in needed)
    return metrics.get(signal) is not None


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
    cur_swap_triggers = swap_triggers_in(metrics, profile) if "swap_used_pct" in current else []
    prior_swap_triggers = set(previous.get("breached_swap_triggers", []))
    sustained_swap_triggers = sorted(set(cur_swap_triggers) | (prior_swap_triggers if continuous and "swap_used_pct" in sustained else set())) if "swap_used_pct" in sustained else []
    alert_open = previous.get("alert_open", False)
    active_signals = sorted(set(previous.get("active_signals", [])) | (set(sustained) if alert_open else set())) if alert_open else []
    active_swap_triggers = sorted(set(previous.get("active_swap_triggers", [])) | (set(sustained_swap_triggers) if alert_open else set())) if alert_open else []
    if alert_open and continuous and not current:
        if active_signals:
            observed_calm = all(signal_observed(s, metrics, profile, active_swap_triggers) for s in active_signals)
        else:
            observed_calm = any(signal_observed(s, metrics, profile, active_swap_triggers) for s in (*PROFILES[profile], "thermal_limit"))
        clear_streak = previous.get("clear_streak", 0) + 1 if observed_calm else 0
    else:
        clear_streak = 0
    state = {"profile": profile, "sampled_at": now, "breached_signals": current,
             "sustained_signals": sustained, "breached_swap_triggers": cur_swap_triggers,
             "sustained_swap_triggers": sustained_swap_triggers,
             "last_sent_at": previous.get("last_sent_at", 0),
             "swap_requires_memory_stress": True, "alert_open": alert_open,
             "active_signals": active_signals, "active_swap_triggers": active_swap_triggers,
             "clear_streak": clear_streak}
    due = bool(sustained) and (not state["last_sent_at"] or now - state["last_sent_at"] >= COOLDOWN_SECONDS)
    return state, due


def read_state(path):
    try:
        value = json.loads(read_text(path, limit=1048576))
        if not isinstance(value, dict):
            return {}
        if type(value.get("alert_open", False)) is not bool:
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
        if not isinstance(value.get("active_signals", []), list) or not all(isinstance(s, str) for s in value.get("active_signals", [])):
            return {}
        for field in ("breached_swap_triggers", "active_swap_triggers"):
            if not isinstance(value.get(field, []), list) or not all(s in SWAP_STRESS_CHANNELS for s in value.get(field, [])):
                return {}
        if type(value.get("clear_streak", 0)) is not int or value.get("clear_streak", 0) < 0:
            return {}
        slices = value.get("slices", {})
        if not isinstance(slices, dict):
            return {}
        for owner, entry in slices.items():
            if not isinstance(owner, str) or not isinstance(entry, dict):
                return {}
            if type(entry.get("breached")) is not bool:
                return {}
            sent_at = entry.get("last_sent_at", 0)
            if type(sent_at) not in (int, float) or not 0 <= sent_at < 1e12:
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


def alert_front(signals):
    """(subject, what it affects), in everyday words. Every number belongs in alert_details."""
    if set(signals) <= MEMORY_SIGNALS:
        return "Your computer is running low on memory", "Agents may be slow until some of it is freed."
    if signals == ["disk_used_pct"]:
        return "Your computer is running out of storage", "Agents, backups and Steer stop working if it fills up."
    if signals == ["load_per_core"]:
        return "Your computer is very busy", "Agents may answer slowly until the current work finishes."
    if signals == ["thermal_limit"]:
        return "Your computer is running hot", "It has slowed itself down to cool off, so agents may be slow."
    return "Your computer is under strain", "Agents may be slow until it eases."


def operator_step(signals):
    """The one thing the operator can do about this cause, when no agent could be asked."""
    if signals == ["disk_used_pct"]:
        return "Please delete or move files you do not need."
    if signals == ["thermal_limit"]:
        return "Please check that its fans and vents are clear."
    return "Please check what is running and close what you do not need."


def alert_details(result, proc_root=Path("/proc"), *, processes=True):
    """The numbers behind the alert, for the card's Details and for the agent asked to act."""
    profile = result["profile"]
    metrics = result["metrics"]
    signals = result["sustained_signals"]
    thresholds = PROFILES[profile]
    breach_lines = []
    for signal in signals:
        if signal == "thermal_limit":
            breach_lines.append("- Thermal limit active (hardware trip point or CPU throttling reported).")
            continue
        label = METRIC_TEXT[signal]
        value = metric_value(signal, metrics[signal], snapshot=True)
        limit = metric_value(signal, thresholds[signal])
        if signal == "swap_used_pct":
            rule = (f"at least {limit} with either memory stall of {SWAP_PSI_THRESHOLD:g}% or more "
                    f"or free RAM of {swap_ram_threshold(profile):g}% or less")
        else:
            comparison = "below" if signal == "ram_free_pct" else "above"
            rule = f"{comparison} {limit}"
        breach_lines.append(f"- {label}: {value} (alerts {rule}).")

    snapshot = [f"- {label}: {metric_value(signal, metrics[signal], snapshot=True)}"
                for signal, label in METRIC_TEXT.items() if metrics.get(signal) is not None]
    snapshot.append(f"- Profile: {profile}")

    sections = ["\n".join(["## Details", *breach_lines]), "\n".join(["## Computer now", *snapshot])]
    if processes:
        rows, seen = [], set()
        top = result.get("top_processes", {})
        for group in ("cpu", "rss"):
            for row in top.get(group, [])[:3]:
                pid = row["pid"]
                if pid in seen:
                    continue
                seen.add(pid)
                name = process_name(proc_root, pid)
                rows.append(f"- PID {pid} · {name} · {row['cpu_pct']:.0f}% CPU · {row['rss_bytes'] / 2**20:.0f} MiB RAM")
        sections.append("\n".join(["## Top processes", *(rows or ["- Process data unavailable."])]))
    return "\n\n".join(sections)


def _business_accounts(config):
    """(owner, uid, orchestrator) for each workspace the gate policy maps to its own OS account.

    Fail-closed: single-user setups, a missing gate policy and unknown OS users yield nothing.
    """
    rt = (config or {}).get("runtime") or {}
    policy_raw = rt.get("gate_policy_path")
    if rt.get("single_user") or not policy_raw:
        return
    policy_path = Path(policy_raw).expanduser()
    if not policy_path.is_file():
        return

    import hc_transport

    local_owners = {str(x) for x in (config.get("local_owner"), config.get("system_owner")) if x}
    for ws in config.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        owner = str(ws.get("id") or "").strip()
        if not owner or owner in local_owners or ws.get("kind") == "system":
            continue
        biz_cfg = hc_transport._load_gate_business_cfg(owner, policy_path)
        if not isinstance(biz_cfg, dict):
            continue
        uid = biz_cfg.get("agent_uid")
        if type(uid) is not int or uid <= 0:
            uid = None
            if isinstance(biz_cfg.get("agent_user"), str) and biz_cfg["agent_user"] and pwd is not None:
                try:
                    uid = pwd.getpwnam(biz_cfg["agent_user"]).pw_uid
                except KeyError:
                    pass
        if uid is None or uid <= 0:
            continue
        yield owner, uid, str(ws.get("orchestrator") or biz_cfg.get("orchestrator_name") or f"{owner}-orchestrator")


def heaviest_owner(config, *, cgroup_root=CGROUP_USER_SLICE_ROOT, rows=None):
    """The team whose sessions hold the most memory: {"owner", "orchestrator", "memory_bytes", "sessions"}, or None
    when nothing is measured or no team holds enough to matter. sessions is None for another OS account."""
    import agent_sessions
    import restart_check

    found = []
    for owner, uid, orchestrator in _business_accounts(config):
        stat = read_text(Path(cgroup_root) / f"user-{uid}.slice/memory.stat")
        anon = re.search(r"^anon (\d{1,18})$", stat, re.M)  # what its programs hold, without the disk cache
        if anon:
            found.append({"owner": owner, "orchestrator": orchestrator, "memory_bytes": int(anon[1]), "sessions": None})
    if rows is None:
        try:
            rows = [] if steer_paths.ISOLATE_AGENTS else agent_sessions.sessions(config)
        except (restart_check.RestartCheckError, OSError, ValueError):
            rows = []
    names = {w["id"]: w.get("orchestrator") for w in config.get("workspaces") or [] if isinstance(w, dict) and w.get("id")}
    for owner, use in agent_sessions.by_owner(rows).items():
        if names.get(owner):
            found.append({"owner": owner, "orchestrator": names[owner], **use})
    top = max(found, key=lambda r: r["memory_bytes"], default=None)
    return top if top and top["memory_bytes"] >= HEAVY_OWNER_MIN_BYTES else None


def _transport(config):
    import hc_transport

    rt = (config or {}).get("runtime") or {}
    policy_raw = rt.get("gate_policy_path")
    return hc_transport.HCTransport(
        local_owner=(config or {}).get("local_owner"),
        single_user=bool(rt.get("single_user")),
        gate_policy_path=Path(policy_raw).expanduser() if policy_raw else None,
    )


def ask_heaviest(heavy, result, *, config, transport=None):
    """Ask the heaviest team's own orchestrator to close what is finished. True once it was (or may have been) asked."""
    text = (
        "This computer is running low on memory, and your workspace's sessions use the most "
        f"({heavy['memory_bytes'] / 2**30:.1f} GiB). Run `steer sessions stale`, check which of your sessions are "
        "finished, save their results and close them. Hold new heavy work until this clears. Never close a session "
        "that is still working, and ask the operator before stopping anything you are unsure about.\n\n"
        + alert_details(result, processes=False)
    )
    delivery = (transport or _transport(config)).deliver(heavy["owner"], heavy["orchestrator"], text)
    return getattr(delivery, "status", None) in ("delivered", "uncertain")


def deliver(result, *, config, db_path, heavy=None, transport=None):
    """Route the warning to whoever can act: the heaviest team for memory, else System. The operator's card stays
    quiet unless no agent could be asked. Returns the team asked directly, or None."""
    import desk_d
    import steer_guards
    import steer_setup

    owner = config.get("system_owner") or config["local_owner"]
    signals = result["sustained_signals"]
    subject, effect = alert_front(signals)
    context = alert_details(result)
    asked = None
    if heavy and heavy["owner"] != owner and set(signals) <= MEMORY_SIGNALS \
            and ask_heaviest(heavy, result, config=config, transport=transport):
        asked = heavy["owner"]
    with closing(desk_d.DeskDaemon(db_path=Path(db_path))) as daemon:
        if heavy and set(signals) <= MEMORY_SIGNALS:
            who = desk_d.workspace_label(heavy["owner"])
            count = f" with {heavy['sessions']} sessions open" if (heavy["sessions"] or 0) > 1 else ""
            effect += f" {who} is using the most{count}."
            context += "\n\n" + steer_guards.details(
                ("Using the most", who), ("Its memory", f"{heavy['memory_bytes'] / 2**30:.1f} GiB"),
            ).replace("## Details", "## Who is using it")
        queued = False
        if not asked and desk_d.dump_prefix_owner(f"{owner}: ") == owner:
            key = f"host-pressure-{int(result['sampled_at'] // COOLDOWN_SECONDS)}"
            response = daemon.submit_pwa_dump(
                owner=owner,
                idempotency_key=key,
                idempotency_hash=desk_d.compute_idempotency_request_hash("/api/dump", {"watch": key, "owner": owner}),
                text=(f"{owner}: Investigate sustained host pressure and report what you find. "
                      f"Ask for approval before changing workloads. `steer sessions stale` lists sessions that look "
                      f"finished.\n\n{effect}\n\n{context}"),
            )
            queued = response.get("status") == "routed"
        if asked:
            action = "It has been asked to close finished sessions. Nothing for you to do."
        elif queued:
            action = "System is looking into it and will ask before changing anything. Nothing for you to do."
        else:
            action = f"No agent could be asked to help. {operator_step(signals)}"
        quiet = bool(asked or queued)
        alert = {
            "alert_key": "host-pressure", "severity": "watch", "urgency": "normal",
            "subject": subject, "body": f"{effect} {action}", "context": context, "links": [],
            "alert_meta": {"alert_key": "host-pressure", "severity": "watch", "source": "monitor", "quiet": quiet,
                           "owner_label": desk_d.workspace_label(asked) if asked else "System",
                           "wake_status": "queued" if quiet else "action_needed"},
        }
        steer_setup.send_local_alert(daemon, owner=owner, alert=alert)
    return asked


def sample_business_slices(config, *, cgroup_root=CGROUP_USER_SLICE_ROOT):
    """Read each non-local workspace's cgroup v2 user slice memory.current/memory.high.

    current_bytes is the working memory: file cache nobody has used lately (memory.stat inactive_file) is left out,
    since the kernel takes it back before it slows anyone. Without a readable memory.stat nothing is left out.

    Fail-closed: single-user setups, missing gate policy, unknown OS users, and slices without a
    positive numeric memory.high (e.g. 'max' or unreadable) are omitted cleanly.
    """
    out = {}
    for owner, uid, orchestrator in _business_accounts(config):
        sdir = Path(cgroup_root) / f"user-{uid}.slice"
        cur_raw = read_text(sdir / "memory.current")
        high_raw = read_text(sdir / "memory.high")
        if not (cur_raw.isascii() and cur_raw.isdigit() and high_raw.isascii() and high_raw.isdigit()):
            continue
        high = int(high_raw)
        if high <= 0:
            continue
        raw = int(cur_raw)
        cold = re.search(r"^inactive_file ([0-9]{1,18})$", read_text(sdir / "memory.stat"), re.M)
        inactive_file = min(int(cold[1]), raw) if cold else 0
        cur = raw - inactive_file
        out[owner] = {
            "uid": uid,
            "orchestrator": orchestrator,
            "current_bytes": cur,
            "raw_current_bytes": raw,
            "inactive_file_bytes": inactive_file,
            "high_bytes": high,
            "used_pct": round(100.0 * cur / high, 1),
        }
    return out


def advance_slices(previous_slices, slices, now, *, continuous, threshold=SLICE_WARN_PCT):
    """Per-business sustained >=threshold check across two continuous samples with per-business cooldown."""
    prev_map = previous_slices if isinstance(previous_slices, dict) else {}
    next_state = {}
    due_owners = []
    for owner, info in slices.items():
        prev = prev_map.get(owner) if isinstance(prev_map.get(owner), dict) else {}
        breached = info["used_pct"] >= threshold
        sustained = bool(continuous and breached and prev.get("breached") is True)
        last_sent = prev.get("last_sent_at", 0)
        if sustained and (not last_sent or now - last_sent >= COOLDOWN_SECONDS):
            due_owners.append(owner)
        next_state[owner] = {"breached": breached, "last_sent_at": last_sent}
    # Preserve cooldown timestamps for recently warned slices even if transiently absent.
    for owner, prev in prev_map.items():
        if owner not in next_state and isinstance(prev, dict):
            last_sent = prev.get("last_sent_at", 0)
            if last_sent and now - last_sent < COOLDOWN_SECONDS:
                next_state[owner] = {"breached": False, "last_sent_at": last_sent}
    return next_state, sorted(due_owners)


def slice_warning_text(owner, info):
    cur_gib = info["current_bytes"] / 2**30
    high_gib = info["high_bytes"] / 2**30
    return (
        f"Workspace memory warning: {owner} is at {info['used_pct']:.0f}% of its soft limit "
        f"({cur_gib:.1f} GiB of {high_gib:.1f} GiB) across two samples. Run `steer sessions stale`, "
        f"confirm which open lanes are finished and close them, and hold new heavy builds until usage drops below {SLICE_WARN_PCT:g}%."
    )


def deliver_slice_warnings(due_owners, slices, *, config, transport=None):
    """Warn each affected workspace's orchestrator directly via its gate; never alert the operator."""
    if not due_owners:
        return []
    transport = transport or _transport(config)
    sent = []
    for owner in due_owners:
        info = slices.get(owner)
        if not info:
            continue
        delivery = transport.deliver(owner, info["orchestrator"], slice_warning_text(owner, info))
        if getattr(delivery, "status", None) in ("delivered", "uncertain"):
            sent.append(owner)
    return sent


def run(config, *, db_path, wake=False, send=False, now=None, cgroup_root=CGROUP_USER_SLICE_ROOT):
    import watchdog_heartbeat as private_state

    now = time.time() if now is None else now
    root = steer_paths.state_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / "host-pressure.json"
    with private_state.state_lock(root / "host-pressure.lock"):
        old = read_state(path)
        profile = active_profile(config)
        metrics = sample()
        slices = sample_business_slices(config, cgroup_root=cgroup_root)
        state, due = advance(old, metrics, profile, now)
        slice_due = []
        slice_delivered = []
        if state is not old:
            last = old.get("sampled_at", 0)
            continuous = SAMPLE_SECONDS <= now - last <= SAMPLE_SECONDS * 3 and old.get("profile") == profile
            slice_state, slice_due = advance_slices(old.get("slices", {}), slices, now, continuous=continuous)
            counters = process_counters()
            if due:
                result_top = top_processes(counters, old.get("processes", {}), now - old.get("sampled_at", now))
            else:
                result_top = None
            result = {"ok": True, "sampled_at": now, "profile": profile, "thresholds": PROFILES[profile], "metrics": metrics,
                      "breached_signals": breaches(metrics, profile), "sustained_signals": state.get("sustained_signals", []),
                      "notification_due": due, "delivered": False,
                      "slices": slices, "slice_warnings_due": slice_due, "slice_warnings_delivered": slice_delivered}
            if due:
                result["top_processes"] = result_top
                if wake or send:
                    heavy = heaviest_owner(config, cgroup_root=cgroup_root)
                    asked = deliver(result, config=config, db_path=db_path, heavy=heavy)
                    state["last_sent_at"] = now
                    state["alert_open"] = True
                    state["active_signals"] = sorted(set(state.get("active_signals", [])) | set(state["sustained_signals"]))
                    state["active_swap_triggers"] = sorted(
                        set(state.get("active_swap_triggers", [])) | set(state.get("sustained_swap_triggers", []))
                    )
                    state["clear_streak"] = 0
                    result["delivered"] = True
                    if asked in slice_due:  # one request per team, not the same one twice
                        slice_due.remove(asked)
                        slice_state[asked]["last_sent_at"] = now
            elif state["alert_open"] and (wake or send) and state.get("clear_streak", 0) >= 2:
                import steer_guards
                steer_guards.living_alert(config, db_path, "host-pressure", "Your computer is running normally again",
                                          True, "The strain has passed. Nothing for you to do.")
                state["alert_open"] = False
                state["active_signals"] = []
                state["active_swap_triggers"] = []
                state["clear_streak"] = 0
            if slice_due and (wake or send):
                slice_delivered = deliver_slice_warnings(slice_due, slices, config=config)
                for owner in slice_delivered:
                    slice_state[owner]["last_sent_at"] = now
                result["slice_warnings_delivered"] = slice_delivered
            state["slices"] = slice_state
            state["processes"] = counters
            private_state.write_private_json(path, state)
            return result
        return {"ok": True, "sampled_at": now, "profile": profile, "thresholds": PROFILES[profile], "metrics": metrics,
                "breached_signals": breaches(metrics, profile), "sustained_signals": state.get("sustained_signals", []),
                "notification_due": due, "delivered": False,
                "slices": slices, "slice_warnings_due": [], "slice_warnings_delivered": []}
