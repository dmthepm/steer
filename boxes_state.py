"""Fail-closed, descriptor-safe reader for optional local boxes.json telemetry."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import stat
import unicodedata
from typing import Any, Optional

import steer_paths

BOXES_MAX_BYTES = 256 * 1024
BOXES_MAX_ENTRIES = 32


def _text(raw: Any, limit: int) -> str:
    if not isinstance(raw, str):
        return ""
    clean = "".join(" " if unicodedata.category(c).startswith("C") else c for c in raw)
    return re.sub(r"\s+", " ", clean).strip()[:limit].rstrip()


def parse_boxes_state(raw: Any) -> Optional[dict]:
    """Keep only bounded display fields; invalid timestamps remain unknown freshness."""
    if not isinstance(raw, dict) or type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        return None
    rows = raw.get("boxes")
    if not isinstance(rows, list) or len(rows) > BOXES_MAX_ENTRIES:
        return None
    stamp = raw.get("probed_at")
    probed_at = None
    if isinstance(stamp, str) and len(stamp) <= 40:
        try:
            parsed = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is not None and parsed.utcoffset() == dt.timedelta(0):
                probed_at = parsed.isoformat()
        except (ValueError, OverflowError):
            pass
    boxes = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = _text(row.get("name"), 40)
        if not name:
            continue
        box: dict = {"name": name}
        for key, limit in (("role", 60), ("running_kernel", 40), ("pending_kernel", 40)):
            value = _text(row.get(key), limit)
            if not value and key in ("running_kernel", "pending_kernel"):
                alias = "kernel_running" if key == "running_kernel" else "kernel_pending"
                value = _text(row.get(alias), limit)
            if value:
                box[key] = value
        status = row.get("status")
        box["status"] = status if status in ("online", "offline", "sleeping") else "unknown"
        for key in ("is_local", "expected_offline", "needs_attention", "reboot_required"):
            if type(row.get(key)) is bool:
                box[key] = row[key]
        for key in ("upgradable_count", "security_upgradable_count", "failed_units"):
            value = row.get(key)
            if type(value) is int and 0 <= value <= 1_000_000:
                box[key] = value
        for key in ("disk_pct", "disk_free_gb", "mem_pct", "mem_free_gb"):
            value = row.get(key)
            if type(value) in (int, float) and 0 <= value <= (100 if key.endswith("_pct") else 1_000_000_000) and math.isfinite(value):
                box[key] = value
        if "mem_free_gb" not in box:
            available = row.get("mem_avail_mb")
            if type(available) in (int, float) and 0 <= available <= 1_024_000_000_000 and math.isfinite(available):
                box["mem_free_gb"] = available / 1024
        boxes.append(box)
    return {"schema_version": 1, "probed_at": probed_at, "boxes": boxes}


def _strict_object(pairs: list) -> dict:
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("Duplicate key")
        out[key] = value
    return out


def _reject_constant(value: str) -> None:
    raise ValueError("Non-JSON number")


def load_boxes_state(state_dir: Optional[Path] = None) -> Optional[dict]:
    """Read boxes.json without following any symlink, trusting only sealed directories."""
    directory = Path(state_dir if state_dir is not None else steer_paths.state_dir())
    if not directory.is_absolute():
        directory = Path.cwd() / directory
    if ".." in directory.parts:
        return None
    dir_fd = None
    file_fd = None
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        dir_fd = os.open("/", flags)
        parts = directory.parts[1:]
        for index in range(len(parts) + 1):
            st = os.fstat(dir_fd)
            allowed = (os.getuid(),) if index == len(parts) else (0, os.getuid())
            if st.st_uid not in allowed or st.st_mode & 0o022:
                return None
            if index < len(parts):
                next_fd = os.open(parts[index], flags, dir_fd=dir_fd)
                os.close(dir_fd)
                dir_fd = next_fd
        file_fd = os.open("boxes.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022 or st.st_size > BOXES_MAX_BYTES:
            return None
        chunks = []
        total = 0
        while True:
            chunk = os.read(file_fd, min(65536, BOXES_MAX_BYTES + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > BOXES_MAX_BYTES:
                return None
            chunks.append(chunk)
        return parse_boxes_state(json.loads(b"".join(chunks).decode("utf-8"),
                                          object_pairs_hook=_strict_object, parse_constant=_reject_constant))
    except (OSError, ValueError, UnicodeError, RecursionError, OverflowError):
        return None
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if dir_fd is not None:
            os.close(dir_fd)
