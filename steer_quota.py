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


def discover_agy(configured="", *, tool="agy"):
    """Find an executable in configured/PATH, local-bin or mise installations."""
    home = Path.home()
    candidates = ([str(Path(configured).expanduser())] if configured else [])
    candidates += [shutil.which(tool) or "", str(home / f".local/bin/{tool}"),
                   str(home / f".local/share/mise/shims/{tool}"), f"/usr/local/bin/{tool}"]
    candidates += [str(p) for p in sorted((home / ".local/share/mise/installs").glob(f"{tool}/*/bin/{tool}"), reverse=True)]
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


def remaining_fraction(raw, used_pct=None):
    if type(raw) in (int, float) and 0 <= raw <= 1:
        return raw
    if type(used_pct) in (int, float) and 0 <= used_pct <= 100:
        return (100 - used_pct) / 100
    return None


def quota_window(raw, *, fraction="remaining_fraction", used="used_pct", reset="window_end",
                 limit="limit_reached"):
    return {
        "remaining_fraction": remaining_fraction(raw.get(fraction), raw.get(used)),
        "window_end": raw.get(reset),
        "limit_reached": raw.get(limit) is True,
    }


def reported_limit(raw):
    return (raw.get("limit_reached") is True or raw.get("allowed") is False
            or raw.get("limitReached") is True or raw.get("rateLimitReached") is True
            or raw.get("rate_limit_reached") is True
            or raw.get("status") in ("quota_exhausted", "rate_limit_exceeded"))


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
    if obj.get("rate_limits_available") is False or obj.get("auth_state") == "signed_out":
        return {"auth_state": "signed_out"}
    limits = obj.get("rate_limits")
    if limits is None:
        return None
    if not isinstance(limits, dict):
        raise ValueError("invalid rate limits")
    acc = {"label": "Claude", "taken_at": now_iso()}
    for name, pct, end in (("seven_day", "used_pct", "window_end"),
                           ("five_hour", "five_hour_pct", "five_hour_end")):
        if limits.get(name) is not None:
            raw_window = limits[name]
            acc[pct], acc[end] = window(raw_window, "used_percentage", "resets_at")
            prefix = "five_hour_" if name == "five_hour" else ""
            acc[prefix + "remaining_fraction"] = remaining_fraction(raw_window.get("remaining_fraction"), acc[pct])
            acc[prefix + "limit_reached"] = reported_limit(raw_window)
    if "used_pct" not in acc and "five_hour_pct" not in acc:
        return None
    # A five-hour-only reading still supplies a useful headline bar.
    acc.setdefault("used_pct", acc.get("five_hour_pct"))
    acc.setdefault("window_end", acc.get("five_hour_end"))
    acc.setdefault("remaining_fraction", acc.get("five_hour_remaining_fraction"))
    acc.setdefault("limit_reached", acc.get("five_hour_limit_reached", False))
    acc["headline_window"] = "weekly" if limits.get("seven_day") is not None else "5h"
    return {"version": 1, "producer": "steer-quota", "auth_state": "ok", "stale": False, "taken_at": acc["taken_at"],
            "accounts": {"claude-primary": acc}}


def parse_codex(obj):
    if not isinstance(obj, dict) or not isinstance(obj.get("rateLimits"), dict):
        raise ValueError("invalid Codex rate limits")
    limits = obj["rateLimits"]
    primary, secondary = limits.get("primary"), limits.get("secondary")
    if primary is None and secondary is None:
        return None
    result = {"version": 1, "producer": "steer-quota", "auth_state": "ok", "stale": False, "taken_at": now_iso()}
    for name, raw in (("primary", primary), ("secondary", secondary)):
        if raw is not None:
            pct, end = window(raw, "usedPercent", "resetsAt")
            minutes = raw.get("windowDurationMins")
            if type(minutes) is not int or minutes <= 0:
                raise ValueError("invalid Codex window duration")
            result[name] = {"used_pct": pct, "window_end": end, "window_minutes": minutes,
                            "remaining_fraction": remaining_fraction(raw.get("remainingFraction"), pct),
                            "limit_reached": reported_limit(raw)}
    if reported_limit(limits) or reported_limit(obj):
        # A pool-wide limit without a window attribution belongs to the headline window.
        if not any(w.get("limit_reached") or w["remaining_fraction"] == 0
                   for w in (result.get("primary", {}), result.get("secondary", {})) if w):
            (result.get("secondary") or result["primary"])["limit_reached"] = True
    headline = result.get("secondary") or result["primary"]
    result.update(quota_window(headline), used_pct=headline["used_pct"])
    return result


class SignedOut(Exception):
    """Provider explicitly reported missing authentication."""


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
                                error = obj.get("error")
                                if isinstance(error, dict) and (error.get("code") == 401 or
                                        any(word in str(error.get("message", "")).lower() for word in
                                            ("not authenticated", "unauthenticated", "signed out", "not logged in", "authentication required"))):
                                    raise SignedOut()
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
    except SignedOut:
        return {"auth_state": "signed_out"}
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


def run(args, config, stdin, *, db_path=None):
    import steer_paths
    root = Path(config.get("runtime", {}).get("quota_dir") or steer_paths.state_dir() / "quota").expanduser()
    if args.claude_statusline_stdin:
        value = parse_claude(stdin.read(MAX_STDIN + 1))
        provider = "claude"
    else:
        value = collect_codex()
        provider = "codex"
    state = value.get("auth_state", "ok") if value else "unknown"
    available = state == "ok" and value is not None
    path = root / f"{provider}.v1.json"
    if args.write:
        if not available:
            try:
                previous = loads(path.read_bytes()[:MAX_RPC + 1])
            except (OSError, ValueError):
                previous = {}
            value = {**previous, "auth_state": state, "stale": True, "checked_at": now_iso()}
        else:
            value["checked_at"] = now_iso()
        write_cache(path, value)
        if state != "unknown":
            import steer_guards
            steer_guards.living_alert(config, db_path, f"auth:{provider}",
                                      f"{provider.title()} authentication", state == "ok",
                                      "Authentication restored." if state == "ok" else
                                      "Provider reports signed out. Sign in to restore agent access.")
    return {"ok": True, "provider": provider, "available": available, "auth_state": state,
            "written": bool(args.write), "quota": value}
