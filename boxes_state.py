"""Fail-closed, descriptor-safe reader for optional local boxes.json telemetry."""

from __future__ import annotations

import contextlib
import fcntl
import secrets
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
        if isinstance(row.get("probed_at"), str):
            box["probed_at"] = _text(row["probed_at"], 40)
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
    result = {"schema_version": 1, "probed_at": probed_at, "boxes": boxes}
    for key in ("scope", "discovery_status"):
        if isinstance(raw.get(key), str):
            result[key] = _text(raw[key], 80)
    discovery = raw.get("discovery")
    if isinstance(discovery, dict):
        result["discovery"] = {k: _text(discovery[k], 80) if isinstance(discovery[k], str) else discovery[k]
                               for k in ("status", "ok") if isinstance(discovery.get(k), (str, bool))}
    return result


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
        dir_fd = open_state_dir(directory)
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


def open_state_dir(directory):
    """Return a pinned directory descriptor after checking every ancestor."""
    directory = Path(directory).absolute()
    if ".." in directory.parts:
        raise ValueError("unsafe boxes directory")
    dir_fd = None
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        dir_fd = os.open("/", flags)
        parts = directory.parts[1:]
        for index in range(len(parts) + 1):
            st = os.fstat(dir_fd)
            allowed = (os.getuid(),) if index == len(parts) else (0, os.getuid())
            if st.st_uid not in allowed or st.st_mode & 0o022:
                raise ValueError("unsafe boxes directory")
            if index < len(parts):
                next_fd = os.open(parts[index], flags, dir_fd=dir_fd)
                os.close(dir_fd)
                dir_fd = next_fd
        result, dir_fd = dir_fd, None
        return result
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def write_local_box(directory, box):
    """Merge under a lock and atomically replace through the validated directory fd."""
    if not isinstance(box, dict) or box.get("is_local") is not True or not isinstance(box.get("probed_at"), str):
        raise ValueError("invalid local box")
    with contextlib.ExitStack() as stack:
        directory_fd = open_state_dir(directory)
        stack.callback(os.close, directory_fd)
        lock = os.open(".boxes.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                       0o600, dir_fd=directory_fd)
        stack.callback(os.close, lock)
        st = os.fstat(lock)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("unsafe boxes lock")
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = {"schema_version": 1, "boxes": []}
        try:
            fd = os.open("boxes.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        else:
            with os.fdopen(fd, "rb") as source:
                st = os.fstat(source.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
                    raise ValueError("unsafe boxes file")
                raw = source.read(BOXES_MAX_BYTES + 1)
            if len(raw) > BOXES_MAX_BYTES:
                raise ValueError("boxes file too large")
            previous = json.loads(raw, object_pairs_hook=_strict_object, parse_constant=_reject_constant)
            if parse_boxes_state(previous) is None or any(not isinstance(row, dict) for row in previous["boxes"]):
                raise ValueError("invalid boxes file")
        peers = [{**row, "probed_at": row.get("probed_at") or previous.get("probed_at") or "unknown"}
                 for row in previous["boxes"] if row.get("is_local") is not True]
        if len(peers) >= BOXES_MAX_ENTRIES:
            raise ValueError("too many boxes")
        result = {**previous, "schema_version": 1, "probed_at": box["probed_at"],
                  "scope": "local_patches", "boxes": [box, *peers]}
        raw = json.dumps(result, allow_nan=False).encode()
        if len(raw) > BOXES_MAX_BYTES:
            raise ValueError("boxes file too large")
        tmp = ".boxes-" + secrets.token_hex(8)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, "boxes.json", src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
            os.fsync(directory_fd)
        finally:
            try:
                os.unlink(tmp, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
        return result
