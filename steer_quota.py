"""Native, read-only subscription quota capture. No prompts or credentials persisted."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
from pathlib import Path
import selectors
import shutil
import stat
import subprocess
import tempfile
import time

MAX_STDIN = 64 * 1024
MAX_RPC = 1024 * 1024


def discover_agy(configured=""):
    """Find an executable in configured/PATH, local-bin or mise installations."""
    home = Path.home()
    candidates = ([str(Path(configured).expanduser())] if configured else [])
    candidates += [shutil.which("agy") or "", str(home / ".local/bin/agy"),
                   str(home / ".local/share/mise/shims/agy"), "/usr/local/bin/agy"]
    candidates += [str(p) for p in sorted((home / ".local/share/mise/installs").glob("agy/*/bin/agy"), reverse=True)]
    for raw in candidates:
        if not raw or not Path(raw).is_absolute():
            continue
        try:
            path = Path(raw).resolve(strict=True)
            # Only the operator or root may own installed tools; reject writable tool paths.
            if path.is_file() and os.access(path, os.X_OK) and all(
                p.stat().st_uid in (0, os.getuid()) and (not p.stat().st_mode & 0o022 or
                    (p != path and p.stat().st_uid == 0 and p.stat().st_mode & stat.S_ISVTX))
                for p in (path, *path.parents) if p != Path("/")
            ):
                return str(path)
        except OSError:
            continue
    return ""


def loads(raw):
    def reject(_):
        raise ValueError("non-finite JSON")
    try:
        result = json.loads(raw, parse_constant=reject)
    except RecursionError:
        raise ValueError("JSON nesting exceeds limit") from None
    if not isinstance(result, dict):
        raise ValueError("expected object")
    return result


def percentage(value):
    if type(value) not in (int, float) or not 0 <= value <= 100 or not math.isfinite(value):
        raise ValueError("invalid percentage")
    return value


def timestamp(value):
    if type(value) not in (int, float) or not 0 < value <= 253402300799 or not math.isfinite(value):
        raise ValueError("invalid reset timestamp")
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def window(raw, used, reset):
    if not isinstance(raw, dict):
        raise ValueError("invalid quota window")
    return percentage(raw.get(used)), timestamp(raw.get(reset))


def parse_claude(raw):
    if len(raw) > MAX_STDIN:
        raise ValueError("statusline exceeds 64 KiB")
    obj = loads(raw)
    limits = obj.get("rate_limits")
    if limits is None:
        return None
    if not isinstance(limits, dict):
        raise ValueError("invalid rate limits")
    acc = {"label": "Claude", "taken_at": now_iso()}
    for name, pct, end in (("seven_day", "used_pct", "window_end"),
                           ("five_hour", "five_hour_pct", "five_hour_end")):
        if limits.get(name) is not None:
            acc[pct], acc[end] = window(limits[name], "used_percentage", "resets_at")
    if "used_pct" not in acc and "five_hour_pct" not in acc:
        return None
    # A five-hour-only reading still supplies a useful headline bar.
    acc.setdefault("used_pct", acc.get("five_hour_pct"))
    acc.setdefault("window_end", acc.get("five_hour_end"))
    return {"version": 1, "producer": "steer-quota", "taken_at": acc["taken_at"],
            "accounts": {"claude-primary": acc}}


def parse_codex(obj):
    if not isinstance(obj, dict) or not isinstance(obj.get("rateLimits"), dict):
        raise ValueError("invalid Codex rate limits")
    limits = obj["rateLimits"]
    primary, secondary = limits.get("primary"), limits.get("secondary")
    if primary is None and secondary is None:
        return None
    result = {"version": 1, "producer": "steer-quota", "taken_at": now_iso()}
    for name, raw in (("primary", primary), ("secondary", secondary)):
        if raw is not None:
            pct, end = window(raw, "usedPercent", "resetsAt")
            minutes = raw.get("windowDurationMins")
            if type(minutes) is not int or minutes <= 0:
                raise ValueError("invalid Codex window duration")
            result[name] = {"used_pct": pct, "window_end": end, "window_minutes": minutes}
    headline = result.get("secondary") or result["primary"]
    result.update(used_pct=headline["used_pct"], window_end=headline["window_end"])
    return result


def collect_codex(timeout=10, binary=None):
    """Bounded JSONL RPC; only initialize and the read-only rate-limit method are sent."""
    binary = binary or shutil.which("codex")
    if not binary:
        return None
    proc = None
    try:
        deadline = time.monotonic() + min(timeout, 10)
        proc = subprocess.Popen([binary, "app-server"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            buffer = b""
            total = 0

            def send(obj):
                proc.stdin.write((json.dumps(obj) + "\n").encode())
                proc.stdin.flush()

            def response(rid):
                nonlocal buffer, total
                while True:
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        obj = loads(line)
                        if type(obj.get("id")) is int and obj["id"] == rid:
                            if "error" in obj or not isinstance(obj.get("result"), dict):
                                raise ValueError("RPC unavailable")
                            return obj["result"]
                    left = deadline - time.monotonic()
                    if left <= 0 or not sel.select(left):
                        raise TimeoutError("quota timeout")
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        raise ValueError("RPC closed")
                    total += len(chunk)
                    if total > MAX_RPC:
                        raise ValueError("RPC exceeds limit")
                    buffer += chunk

            send({"id": 1, "method": "initialize", "params": {
                "clientInfo": {"name": "steer-quota", "version": "1"}, "capabilities": {}}})
            response(1)
            send({"method": "initialized", "params": {}})
            send({"id": 2, "method": "account/rateLimits/read", "params": {}})
            return parse_codex(response(2))
    except (OSError, ValueError, TimeoutError):
        return None
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()


def write_cache(path, value):
    """Replace the cache atomically; no source payload, account identity or credentials."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=".quota-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(value, out, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def run(args, config, stdin):
    import steer_paths
    root = Path(config.get("runtime", {}).get("quota_dir") or steer_paths.state_dir() / "quota").expanduser()
    if args.claude_statusline_stdin:
        value = parse_claude(stdin.read(MAX_STDIN + 1))
        provider = "claude"
    else:
        value = collect_codex()
        provider = "codex"
    if value is not None and args.write:
        write_cache(root / f"{provider}.v1.json", value)
    return {"ok": True, "provider": provider, "available": value is not None,
            "written": value is not None and args.write, "quota": value}
