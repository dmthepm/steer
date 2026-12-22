"""Read local cached OS patch evidence. Never refresh, install packages or reboot."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
import platform
import re
import subprocess
import time

import boxes_state
import steer_paths

ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "LANG": "C"}
MAX_AGE = 1800


def command(argv):
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=15, env=ENV)
        return (proc.stdout + proc.stderr)[:1024 * 1024] if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def collect(*, now=None):
    now = time.time() if now is None else now
    row = {"name": "local-host", "is_local": True, "status": "online",
           "probed_at": dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(),
           "upgradable_count": None, "security_upgradable_count": None,
           "reboot_required": None, "failed_units": None}
    try:
        distro = platform.freedesktop_os_release().get("ID", "")
    except OSError:
        distro = ""
    if platform.system() != "Linux" or distro not in ("debian", "ubuntu"):
        return row
    raw = command(["/usr/lib/update-notifier/apt-check"]) if Path("/usr/lib/update-notifier/apt-check").is_file() else None
    match = re.fullmatch(r"\s*(\d+);(\d+)\s*", raw or "")
    if match:
        row["upgradable_count"], row["security_upgradable_count"] = map(int, match.groups())
    else:
        raw = command(["/usr/bin/apt-get", "-s", "upgrade"])
        summary = re.search(r"^(\d+) upgraded,\s*\d+ newly installed,\s*\d+ to remove and (\d+) not upgraded\.", raw or "", re.M)
        if summary:
            row["upgradable_count"] = int(summary.group(1)) + int(summary.group(2))
        # Without authoritative apt-check coverage, security count stays unknown.
    # Missing flag on supported Debian-family systems means no reboot is requested.
    try:
        os.stat("/var/run/reboot-required")
        row["reboot_required"] = True
    except FileNotFoundError:
        row["reboot_required"] = False
    except OSError:
        pass
    raw = command(["/usr/bin/systemctl", "--failed", "--no-legend", "--plain"])
    if raw is not None:
        row["failed_units"] = len([line for line in raw.splitlines() if line.strip()])
    return row


def local_evidence(state, now):
    """Only a fresh local measurement can justify a quiet patch check."""
    rows = state.get("boxes", []) if isinstance(state, dict) else []
    row = next((r for r in rows if r.get("is_local") is True), {})
    try:
        stamp = dt.datetime.fromisoformat(row.get("probed_at") or state.get("probed_at") or "")
        age = now - stamp.timestamp() if stamp.tzinfo else None
    except (ValueError, TypeError, AttributeError, OverflowError):
        age = None
    fresh = age is not None and -300 <= age <= MAX_AGE
    complete = all(type(row.get(k)) is int for k in ("upgradable_count", "security_upgradable_count", "failed_units")) and type(row.get("reboot_required")) is bool
    clean = fresh and complete and row["security_upgradable_count"] == 0 and row["failed_units"] == 0 and row["reboot_required"] is False
    return {"fresh": fresh, "age_seconds": age, "clean": clean, "complete": complete, "attention": attention(row)}


def attention(row):
    """What a sample says needs the operator, as short phrases. Unknown values say nothing; they are not clean."""
    items = ["reboot pending"] if row.get("reboot_required") is True else []
    for key, noun in (("security_upgradable_count", "security update"), ("failed_units", "failed unit")):
        count = row.get(key)
        if type(count) is int and count > 0:
            items.append(f"{count} {noun}{'' if count == 1 else 's'}")
    return items


def preflight(directory, now):
    return 10 if local_evidence(boxes_state.load_boxes_state(directory), now)["clean"] else 0


def run(args):
    row = collect()
    if args.write:
        boxes_state.write_local_box(steer_paths.state_dir(), row)
    return {"ok": True, "scope": "local_patches", "written": args.write, "box": row}
