#!/usr/bin/env python3
"""watchdog_heartbeat.py: send one signed heartbeat to the Steer outage watchdog Worker (stdlib only).

Run it from its own 60-second user timer, never from inbox_sync, so a slow tick cannot look like an outage.
Each run:
  1. checks local Steer readiness: GET /api/health on loopback with the deck token (2s; never runs hc probes)
  2. advances a monotonic seq under a session boot_id kept in a 0600 state file (persisted before sending)
  3. signs {host_id, boot_id, seq, deck_ok, sent_at, nonce} with HMAC-SHA256
  4. POSTs it to $WATCHDOG_URL/heartbeat over verified HTTPS (5s, no proxies, no redirects)

After an accepted beat it also looks after the alerts themselves (every 10 minutes, after a gap, or when this
host's phone list changed): it reads the Worker's status, re-registers phones that changed, and leaves what it
found in the state file for Steer to show. That never delays, repeats or fails a beat, and phones are only ever
sent to the Worker once the operator has opted in with --sync-subscriptions.

Transient transport failures and conflicts get up to two retries with a new seq and signature.
The command has a 25-second wall-clock limit, including the readiness check and retry delays.

Only those six fields leave the host. No card content, workspace names or tokens are ever sent.

Configuration comes from the environment, or from KEY=VALUE lines in the 0600 file <state>/watchdog.env:
  WATCHDOG_URL                   https://steer-watchdog.<account>.workers.dev (required)
  WATCHDOG_HOST_ID               must equal the Worker's WATCHDOG_HOST_ID (default: home)
  WATCHDOG_HEARTBEAT_SECRET      prefer the 0600 file instead: WATCHDOG_HEARTBEAT_SECRET_FILE
                                 (default <state>/watchdog-heartbeat.secret). Never accepted on argv.
  WATCHDOG_ADMIN_TOKEN_FILE      0600 file used only by --sync-subscriptions (default <state>/watchdog-admin.token)
  STEER_HEALTH_URL               default http://127.0.0.1:8787/api/health (loopback only)
  STEER_TOKEN_FILE               deck token for the readiness check (default <state>/token)
  STEER_STATE_DIR                default ~/.local/state/desk

Usage:
  watchdog_heartbeat.py                       send one beat
  watchdog_heartbeat.py --status [--json]     doctor: fingerprints (never secrets), last beat, Worker status
  watchdog_heartbeat.py --init-secrets        create the 0600 heartbeat secret and admin token files
  watchdog_heartbeat.py --sync-subscriptions  copy this host's phone push subscriptions to the Worker

Exit codes: 0 ok, 1 network/server error, 2 configuration error, 3 clock skew, 4 rejected credentials.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import errno
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import random
import secrets
import socket
import sqlite3
import ssl
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, Tuple
from urllib.parse import urlparse

import steer_paths

SIG_PREFIX = b"steer-watchdog-v1\n"
USER_AGENT = "steer-watchdog/1.0"
DEFAULT_HOST_ID = "home"
DEFAULT_HEALTH_URL = "http://127.0.0.1:8787/api/health"
READINESS_TIMEOUT_SEC = 2.0
POST_TIMEOUT_SEC = 5.0
HEARTBEAT_BUDGET_SEC = 25.0
RETRY_DELAYS_SEC = (1.0, 3.0)
CARE_INTERVAL_SEC = 600.0
CARE_BUDGET_SEC = 8.0  # with the beat's 25 s this stays inside the unit's 35 s
GAP_SEC = 240.0
RESYNC_SAME_LIST_SEC = 86400.0
MIN_SECRET_CHARS = 32
MAX_PRIVATE_FILE_BYTES = 4096
MAX_RESPONSE_BYTES = 4096
MAX_SYNC_SUBSCRIPTIONS = 4
KERNEL_BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
CONFIG_KEYS = (
    "WATCHDOG_URL", "WATCHDOG_HOST_ID", "WATCHDOG_HEARTBEAT_SECRET", "WATCHDOG_HEARTBEAT_SECRET_FILE",
    "WATCHDOG_ADMIN_TOKEN_FILE", "STEER_HEALTH_URL", "STEER_TOKEN_FILE",
)
EXIT_OK, EXIT_NETWORK, EXIT_CONFIG, EXIT_CLOCK_SKEW, EXIT_AUTH = 0, 1, 2, 3, 4
TRANSPORT_ERRORS = (OSError, http.client.HTTPException)
BEAT_ERRORS = frozenset({"bad_json", "bad_request", "bad_sig", "clock_skew", "conflict", "misconfigured",
                         "replay", "stale_seq", "storage_unavailable", "too_large", "unknown_host"})
WATCHDOG_STATES = ("up", "down", "unhealthy")


class ConfigError(Exception):
    """Local misconfiguration; the message never contains secret material."""


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * ((4 - len(text) % 4) % 4))


def iso(ts: Optional[float]) -> str:
    if not ts:
        return "never"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str) -> None:
    sys.stderr.write(f"watchdog: {msg}\n")


# ---------------------------------------------------------------------------------------------
# Private files

def read_private_file(path: Path) -> str:
    """Read a small secret file: regular, not a symlink, owned by us, mode 0600 or stricter."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ConfigError(f"cannot open {path.name} ({exc.strerror or exc})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o077):
            raise ConfigError(f"{path.name} must be a regular 0600 file owned by you")
        raw = os.read(fd, MAX_PRIVATE_FILE_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_PRIVATE_FILE_BYTES:
        raise ConfigError(f"{path.name} is too large")
    try:
        return raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ConfigError(f"{path.name} is not valid UTF-8") from None


def write_private_json(path: Path, obj: Dict[str, Any]) -> None:
    """Atomic 0600 write (temp file + fsync + rename) so a crash never leaves a torn or reused seq."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def create_secret_file(path: Path) -> bool:
    """Create PATH exclusively at 0600 with 256 random bits. Returns False if it already exists. Never prints it."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    except FileExistsError:
        return False
    try:
        # No trailing newline, so `wrangler secret put NAME < file` stores exactly the same bytes.
        os.write(fd, secrets.token_urlsafe(32).encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    return True


def secret_fingerprint(secret: str) -> str:
    """Safe to print: a 64-bit, domain-separated digest of a 256-bit secret."""
    return "sha256:" + hashlib.sha256(b"steer-watchdog-fingerprint\n" + secret.encode("utf-8")).hexdigest()[:16]


def vapid_fingerprint(public_b64u: str) -> str:
    """Same id the Worker derives from its VAPID key (webpush_cf.js vapidFingerprint)."""
    return "sha256:" + hashlib.sha256(b64u_decode(public_b64u)).hexdigest()[:16]


# ---------------------------------------------------------------------------------------------
# Configuration

def _parse_env_file(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in read_private_file(path).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key in CONFIG_KEYS:
            out[key] = value.strip().strip('"').strip("'")
    return out


def load_config(environ: Optional[Dict[str, str]] = None, *, need_secret: bool = True) -> Dict[str, Any]:
    env = dict(os.environ if environ is None else environ)
    state_dir = steer_paths.state_dir(env)
    merged: Dict[str, str] = {}
    env_file = state_dir / "watchdog.env"
    if env_file.exists():
        merged.update(_parse_env_file(env_file))
    merged.update({k: v for k, v in env.items() if k in CONFIG_KEYS and v})

    url = merged.get("WATCHDOG_URL", "").rstrip("/")
    try:
        parsed = urlparse(url)
        parsed.port  # Validate the optional port before the sender can retry it.
    except ValueError:
        raise ConfigError("WATCHDOG_URL is invalid") from None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        raise ConfigError("WATCHDOG_URL must be a bare https://host origin")
    host_id = merged.get("WATCHDOG_HOST_ID") or DEFAULT_HOST_ID
    if not (1 <= len(host_id) <= 63) or not all(c.islower() or c.isdigit() or c == "-" for c in host_id) or host_id[0] == "-":
        raise ConfigError("WATCHDOG_HOST_ID must be lowercase letters, digits and dashes")
    try:
        health = urlparse(merged.get("STEER_HEALTH_URL") or DEFAULT_HEALTH_URL)
        health.port
    except ValueError:
        raise ConfigError("STEER_HEALTH_URL is invalid") from None
    if health.scheme != "http" or health.hostname not in LOOPBACK_HOSTS or health.username or health.password:
        raise ConfigError("STEER_HEALTH_URL must be http:// on loopback (127.0.0.1, ::1 or localhost)")

    secret_file = Path(merged.get("WATCHDOG_HEARTBEAT_SECRET_FILE") or state_dir / "watchdog-heartbeat.secret").expanduser()
    secret = merged.get("WATCHDOG_HEARTBEAT_SECRET", "")
    secret_source = "environment"
    if not secret and need_secret:
        secret = read_private_file(secret_file)
        secret_source = str(secret_file.name)
    if need_secret and len(secret) < MIN_SECRET_CHARS:
        raise ConfigError(f"heartbeat secret must be at least {MIN_SECRET_CHARS} characters")
    return {
        "url": url,
        "host_id": host_id,
        "secret": secret,
        "secret_source": secret_source,
        "health_url": health,
        "token_file": Path(merged.get("STEER_TOKEN_FILE") or state_dir / "token").expanduser(),
        "admin_token_file": Path(merged.get("WATCHDOG_ADMIN_TOKEN_FILE") or state_dir / "watchdog-admin.token").expanduser(),
        "secret_file": secret_file,
        "state_dir": state_dir,
        "state_path": state_dir / "watchdog-heartbeat.json",
        "lock_path": state_dir / "watchdog-heartbeat.lock",
    }


# ---------------------------------------------------------------------------------------------
# Readiness

def check_readiness(cfg: Dict[str, Any], *, timeout: float = READINESS_TIMEOUT_SEC) -> Tuple[bool, str]:
    """Authenticated loopback GET /api/health. Returns (deck_ok, short local-only detail)."""
    health = cfg["health_url"]
    try:
        token = read_private_file(cfg["token_file"])
    except ConfigError:
        return False, "deck token unreadable"
    conn = http.client.HTTPConnection(health.hostname, health.port or 80, timeout=timeout)
    try:
        conn.request("GET", health.path or "/api/health", headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        resp = conn.getresponse()
        raw = resp.read(MAX_RESPONSE_BYTES)
        if resp.status != 200:
            return False, f"health http {resp.status}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False, "health response not json"
        if isinstance(body, dict) and body.get("ok") is True and body.get("db") == "ok":
            return True, "ok"
        return False, "health reported not ok"
    except TRANSPORT_ERRORS as exc:
        if isinstance(exc, TimeoutError):
            return False, "health timeout"
        if isinstance(exc, ConnectionRefusedError):
            return False, "deck not listening"
        return False, "health error"
    finally:
        conn.close()


# ---------------------------------------------------------------------------------------------
# Session state: boot_id + monotonic seq

def kernel_boot_id() -> Optional[str]:
    """Linux kernel boot id, used only locally to notice reboots (it is never sent)."""
    try:
        val = KERNEL_BOOT_ID_PATH.read_text(encoding="ascii").strip()
    except OSError:
        return None
    return val or None


def load_state(path: Path) -> Dict[str, Any]:
    try:
        raw = read_private_file(path)
    except ConfigError:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def next_session(state: Dict[str, Any], kernel_id: Optional[str]) -> Dict[str, Any]:
    """Advance seq; start a fresh random boot_id after a reboot or if the state file was lost or corrupt.

    The transmitted boot_id is random, not the kernel id: a restored or wiped state file can never get
    stuck behind the Worker's last_seq, and the Worker learns nothing about the machine.
    """
    new = dict(state)
    seq = state.get("seq")
    boot_ok = isinstance(state.get("boot_id"), str) and isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0
    rebooted = kernel_id is not None and state.get("kernel_boot_id") != kernel_id
    if not boot_ok or rebooted:
        new["boot_id"] = str(uuid.uuid4())
        new["seq"] = 0
    new["kernel_boot_id"] = kernel_id
    new["seq"] = int(new["seq"]) + 1
    return new


@contextlib.contextmanager
def state_lock(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                raise ConfigError("another heartbeat run holds the lock") from None
            raise
        yield
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------------------------
# Signing and transport

def sign(secret: str, head: str, tail: bytes) -> str:
    """HMAC-SHA256 over "steer-watchdog-v1\\n" + head + tail. Mirrors signMessage() in edge/watchdog/worker.js."""
    return b64u(hmac.new(secret.encode("utf-8"), SIG_PREFIX + head.encode("utf-8") + tail, hashlib.sha256).digest())


def build_beat(cfg: Dict[str, Any], state: Dict[str, Any], deck_ok: bool, now: float, *, retry: int = 0) -> bytes:
    nonce = secrets.token_urlsafe(18)
    if retry:
        # The Worker subtracts this offset from seq to identify the readiness sample.
        nonce = f"r{retry}_{nonce}"
    beat = {
        "host_id": cfg["host_id"],
        "boot_id": state["boot_id"],
        "seq": state["seq"],
        "deck_ok": bool(deck_ok),
        "sent_at": int(now),
        "nonce": nonce,
    }
    return json.dumps(beat, separators=(",", ":"), sort_keys=True).encode("utf-8")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


TCP_CODES = {
    errno.ECONNREFUSED: "tcp_refused",
    errno.ENETUNREACH: "tcp_unreachable",
    errno.EHOSTUNREACH: "tcp_unreachable",
    errno.ECONNRESET: "tcp_reset",
    errno.ETIMEDOUT: "tcp_timeout",
}
DNS_CODES = {socket.EAI_NONAME: "dns_nxdomain", socket.EAI_AGAIN: "dns_tempfail"}
if hasattr(socket, "EAI_NODATA") and socket.EAI_NODATA != socket.EAI_NONAME:
    DNS_CODES[socket.EAI_NODATA] = "dns_nodata"
ADDRESS_FAMILIES = {socket.AF_INET: "v4", socket.AF_INET6: "v6"}


class _ConnectError(OSError):
    def __init__(self, diagnostic: str):
        self.diagnostic = diagnostic


def _tcp_code(exc: OSError) -> str:
    if isinstance(exc, TimeoutError):
        return "tcp_timeout"
    if isinstance(exc, ConnectionRefusedError):
        return "tcp_refused"
    if isinstance(exc, ConnectionResetError):
        return "tcp_reset"
    return TCP_CODES.get(exc.errno, "tcp_err")


class _HeartbeatHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, report, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = self._connect_addresses
        self._report = report

    def _connect_addresses(self, address, timeout, source_address):
        failure = None
        for family, kind, proto, _, sockaddr in socket.getaddrinfo(*address, 0, socket.SOCK_STREAM):
            if failure is not None:
                self._report(failure)
            sock = None
            try:
                sock = socket.socket(family, kind, proto)
                sock.settimeout(timeout)
                if source_address:
                    sock.bind(source_address)
                sock.connect(sockaddr)
                return sock
            except OSError as exc:
                if sock is not None:
                    sock.close()
                version = ADDRESS_FAMILIES.get(family)
                failure = _tcp_code(exc) + (f" family={version}" if version else "")
        raise _ConnectError(failure or "tcp_err")

    def connect(self) -> None:
        try:
            super().connect()
        except (ssl.SSLCertVerificationError, ssl.SSLEOFError):
            raise
        except (ssl.SSLError, TimeoutError):
            raise _ConnectError("tls_handshake") from None


class _HeartbeatHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context, report):
        super().__init__(context=context)
        self._report = report

    def https_open(self, req):
        def connect(*args, **kwargs):
            return _HeartbeatHTTPSConnection(*args, report=self._report, **kwargs)

        return self.do_open(connect, req, context=self._context)


def _opener(report: Optional[Callable[[str], None]] = None) -> urllib.request.OpenerDirector:
    # Verified TLS, no environment proxies, no redirects.
    context = ssl.create_default_context()
    https = _HeartbeatHTTPSHandler(context, report) if report else urllib.request.HTTPSHandler(context=context)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), https, _NoRedirect())


Transport = Callable[[urllib.request.Request, float], Tuple[int, Dict[str, Any]]]


def _response_body(raw: bytes) -> Dict[str, Any]:
    try:
        body = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}


def _error_response(exc: urllib.error.HTTPError) -> Tuple[int, Dict[str, Any]]:
    with exc:
        if exc.fp and exc.code in (401, 409):
            try:
                return exc.code, _response_body(exc.read(MAX_RESPONSE_BYTES))
            except TRANSPORT_ERRORS:
                pass  # The known status still controls whether this response can be retried.
    return exc.code, {}


def default_transport(
    req: urllib.request.Request, timeout: float, *, report: Optional[Callable[[str], None]] = None
) -> Tuple[int, Dict[str, Any]]:
    try:
        with _opener(report).open(req, timeout=timeout) as resp:
            return resp.status, _response_body(resp.read(MAX_RESPONSE_BYTES))
    except urllib.error.HTTPError as exc:
        if report is not None:
            return _error_response(exc)
        with exc:
            return exc.code, _response_body(exc.read(MAX_RESPONSE_BYTES)) if exc.fp else {}


def _transport_failure(exc: BaseException) -> Tuple[str, bool]:
    if isinstance(exc, urllib.error.URLError):
        exc = exc.reason
    if isinstance(exc, _ConnectError):
        return exc.diagnostic, True
    if isinstance(exc, socket.gaierror):
        return DNS_CODES.get(exc.errno, "dns_fail"), True
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "tls_cert", False
    if isinstance(exc, ssl.SSLEOFError):
        return "tls_eof", True
    if isinstance(exc, ssl.SSLError):
        return "tls_err", True
    if isinstance(exc, TimeoutError):
        return "read_timeout", True
    if isinstance(exc, OSError):
        return _tcp_code(exc), True
    return "transport_err", True


def _classify_response(status: int, body: Dict[str, Any], sent_at: int) -> Tuple[int, str, str, bool]:
    error = body.get("error")
    result = error if isinstance(error, str) and error in BEAT_ERRORS else f"http_{status}"
    if status == 200 and body.get("ok") is True:
        state = body.get("state")
        accepted = state if state in WATCHDOG_STATES else "unknown"
        extra = " (new session accepted)" if body.get("reboot") is True else ""
        return EXIT_OK, "ok", f"beat accepted, watchdog state {accepted}{extra}", False
    if error == "clock_skew":
        server = body.get("server_time")
        offset = f"{sent_at - server:+d}s" if type(server) is int and 0 <= server < 10**11 else "unknown"
        return EXIT_CLOCK_SKEW, result, f"CLOCK SKEW: fix NTP. Worker refused the beat ({offset}).", False
    if status == 401:
        return EXIT_AUTH, result, "REJECTED: bad signature; check WATCHDOG_HEARTBEAT_SECRET", False
    if status == 403:
        return EXIT_AUTH, result, "REJECTED: check WATCHDOG_HOST_ID", False
    if status == 409 and error == "conflict":
        return EXIT_NETWORK, result, "http_409_conflict", True
    if 300 <= status < 400:
        return EXIT_NETWORK, "redirect_refused", "redirect_refused", False
    if 500 <= status < 600:
        return EXIT_NETWORK, result, "http_5xx", False
    return EXIT_NETWORK, result, result, False


def send_heartbeat(
    cfg: Dict[str, Any],
    *,
    transport: Transport = default_transport,
    readiness: Callable[[Dict[str, Any]], Tuple[bool, str]] = check_readiness,
    now: Callable[[], float] = time.time,
    boot_id_fn: Callable[[], Optional[str]] = kernel_boot_id,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    deadline = monotonic() + HEARTBEAT_BUDGET_SEC
    cfg["state_dir"].mkdir(parents=True, exist_ok=True, mode=0o700)
    with state_lock(cfg["lock_path"]):
        deck_ok, detail = readiness(cfg)
        kernel_id = boot_id_fn()
        state = load_state(cfg["state_path"])
        code = EXIT_NETWORK
        max_attempts = 1 + len(RETRY_DELAYS_SEC)
        for attempt in range(1, max_attempts + 1):
            started = monotonic()
            if started >= deadline:
                log("heartbeat budget exhausted")
                break

            def report(diagnostic: str) -> None:
                elapsed_ms = int((monotonic() - started) * 1000)
                log(f"attempt={attempt}/{max_attempts} elapsed_ms={elapsed_ms} {diagnostic}")

            state = next_session(state, kernel_id)
            t = now()
            state.update(last_attempt_at=t, last_deck_ok=deck_ok, last_deck_detail=detail, last_result="pending")
            # Reserve the sequence before I/O, including when a previous attempt may have committed.
            write_private_json(cfg["state_path"], state)
            body = build_beat(cfg, state, deck_ok, t, retry=attempt - 1)
            req = urllib.request.Request(
                cfg["url"] + "/heartbeat",
                data=body,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": USER_AGENT,
                    "X-Watchdog-Signature": sign(cfg["secret"], "POST\n/heartbeat\n", body),
                },
            )
            timeout = min(POST_TIMEOUT_SEC, deadline - monotonic())
            resp = {}
            if timeout <= 0:
                code, result, diagnostic, retry = EXIT_NETWORK, "budget_exhausted", "heartbeat budget exhausted", False
            else:
                try:
                    try:
                        if transport is default_transport:
                            status, resp = default_transport(req, timeout, report=report)
                        else:
                            status, resp = transport(req, timeout)
                    except urllib.error.HTTPError as exc:
                        status, resp = _error_response(exc)
                except (ConfigError, ValueError, http.client.InvalidURL):
                    code, result, diagnostic, retry = EXIT_CONFIG, "config_error", "config_error", False
                except TRANSPORT_ERRORS as exc:
                    diagnostic, retry = _transport_failure(exc)
                    code, result = EXIT_NETWORK, diagnostic.split()[0]
                else:
                    code, result, diagnostic, retry = _classify_response(status, resp, int(t))
            report(diagnostic)
            state["last_result"] = result
            if code == EXIT_OK:
                state["last_ok_at"] = t
                state["last_state"] = resp.get("state") if resp.get("state") in WATCHDOG_STATES else None
                state.pop("clock_skew_sec", None)
            elif code == EXIT_CLOCK_SKEW and type(resp.get("server_time")) is int and 0 <= resp["server_time"] < 10**11:
                state["clock_skew_sec"] = int(t) - resp["server_time"]
            write_private_json(cfg["state_path"], state)
            if not retry or attempt == max_attempts:
                break
            delay = RETRY_DELAYS_SEC[attempt - 1] * random.uniform(1.0, 1.2)
            if monotonic() + delay >= deadline:
                log("heartbeat budget exhausted")
                break
            sleep_fn(delay)
    deck = "deck ok" if deck_ok else "deck NOT ok"
    log(f"seq={state.get('seq', 0)} {deck}")
    return code


def _expire_heartbeat() -> None:
    # The CLI must also stop if a resolver call or a slow HTTP response outlives its socket timeout.
    try:
        os.write(2, b"watchdog: heartbeat budget exhausted\n")
    finally:
        os._exit(EXIT_NETWORK)


# ---------------------------------------------------------------------------------------------
# Doctor and admin helpers

def page_url(cfg: Dict[str, Any]) -> str:
    """The Worker page an outage alert opens. Mirrors pagePath() in edge/watchdog/worker.js."""
    return f"{cfg['url']}/s/{sign(cfg['secret'], 'GET' + chr(10) + '/s' + chr(10), b'v1')}"


def fetch_worker_status(cfg: Dict[str, Any], *, transport: Transport = default_transport, now: Callable[[], float] = time.time) -> Tuple[int, Dict[str, Any]]:
    ts = str(int(now()))
    req = urllib.request.Request(
        cfg["url"] + "/status",
        method="GET",
        headers={
            "User-Agent": USER_AGENT,
            "X-Watchdog-Timestamp": ts,
            "X-Watchdog-Signature": sign(cfg["secret"], "GET\n/status\n", ts.encode("ascii")),
        },
    )
    try:
        return transport(req, POST_TIMEOUT_SEC)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        return 0, {"error": type(exc).__name__}


def local_vapid_fingerprint(state_dir: Path) -> Optional[str]:
    try:
        data = json.loads((state_dir / "vapid.json").read_text(encoding="utf-8"))
        return vapid_fingerprint(str(data["public_b64u"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def build_status(cfg: Dict[str, Any], *, transport: Transport = default_transport, now: Callable[[], float] = time.time) -> Dict[str, Any]:
    state = load_state(cfg["state_path"])
    t = now()
    status, worker = fetch_worker_status(cfg, transport=transport, now=now)
    local_vapid = local_vapid_fingerprint(cfg["state_dir"])
    out: Dict[str, Any] = {
        "host_id": cfg["host_id"],
        "worker_url": cfg["url"],
        "heartbeat_secret": {"fingerprint": secret_fingerprint(cfg["secret"]), "source": cfg["secret_source"]},
        "vapid_fingerprint_local": local_vapid,
        "session": {"boot_id": state.get("boot_id"), "seq": state.get("seq")},
        "last_attempt_at": iso(state.get("last_attempt_at")),
        "last_ok_at": iso(state.get("last_ok_at")),
        "last_result": state.get("last_result"),
        "last_deck": state.get("last_deck_detail"),
        "clock_skew_sec": state.get("clock_skew_sec"),
        "worker": None,
        "problems": [],
    }
    if status == 200:
        safe_keys = ("state", "last_beat_at", "deck_ok", "last_cron_at", "vapid_fingerprint", "vapid_ok", "active_subscriptions", "pending_pushes", "server_time")
        out["worker"] = {k: worker.get(k) for k in safe_keys}
        for key in ("last_beat_at", "last_cron_at"):
            if isinstance(worker.get(key), int):
                out["worker"][key + "_age_sec"] = int(t) - worker[key]
        if local_vapid and worker.get("vapid_fingerprint") and worker["vapid_fingerprint"] != local_vapid:
            out["problems"].append("VAPID key mismatch: the Worker signs with a different key than this host's vapid.json")
        if not worker.get("vapid_ok"):
            out["problems"].append("Worker VAPID key missing or invalid")
        out["last_outage"] = _outage(worker.get("last_outage"))
        # A Worker from before the outage page has neither the page nor this field.
        out["page_ready"] = "last_outage" in worker
        if not worker.get("active_subscriptions"):
            out["problems"].append("no active push subscriptions on the Worker (run --sync-subscriptions)")
        age = out["worker"].get("last_cron_at_age_sec")
        if age is None or age > 300:
            out["problems"].append("Worker cron has not run in the last 5 minutes")
    elif status == 401 and worker.get("error") == "unauthorized":
        out["problems"].append("Worker rejected the status signature (secret mismatch or clock skew)")
    else:
        out["problems"].append(f"Worker status unavailable ({worker.get('error') or 'http ' + str(status)})")
    if state.get("clock_skew_sec") is not None:
        out["problems"].append(f"last beat refused for clock skew ({state['clock_skew_sec']:+d}s); fix NTP")
    return out


def _outage(raw: Any) -> Optional[Dict[str, Any]]:
    """The Worker's last outage, or None when it is missing or misshapen."""
    if not isinstance(raw, dict) or raw.get("kind") not in ("down", "unhealthy"):
        return None
    start, end = raw.get("started_at"), raw.get("ended_at")
    if type(start) is not int or not 0 < start < 10**11 or (end is not None and (type(end) is not int or not start <= end < 10**11)):
        return None
    return {"kind": raw["kind"], "started_at": start, "ended_at": end}


def print_status(report: Dict[str, Any]) -> None:
    w = report.get("worker") or {}
    lines = [
        f"host_id            {report['host_id']}",
        f"worker             {report['worker_url']}",
        f"heartbeat secret   {report['heartbeat_secret']['fingerprint']} (from {report['heartbeat_secret']['source']})",
        f"vapid (local)      {report['vapid_fingerprint_local'] or 'not found'}",
        f"vapid (worker)     {w.get('vapid_fingerprint') or 'unknown'}",
        f"session            boot_id={report['session']['boot_id']} seq={report['session']['seq']}",
        f"last attempt       {report['last_attempt_at']} ({report['last_result'] or 'none'}; deck: {report['last_deck'] or '-'})",
        f"last accepted      {report['last_ok_at']}",
    ]
    if w:
        lines.append(
            f"worker state       {w.get('state')}; beat {w.get('last_beat_at_age_sec', '?')}s ago; deck_ok={w.get('deck_ok')}; "
            f"cron {w.get('last_cron_at_age_sec', '?')}s ago; subscriptions={w.get('active_subscriptions')}; pending pushes={w.get('pending_pushes')}"
        )
    for p in report["problems"]:
        lines.append(f"PROBLEM            {p}")
    print("\n".join(lines))


def subscriptions_digest(subs: list) -> str:
    return hashlib.sha256(json.dumps(sorted((s["endpoint"], s["p256dh"], s["auth"]) for s in subs)).encode("utf-8")).hexdigest()[:16]


def care(cfg: Dict[str, Any], *, transport: Transport = default_transport, now: Callable[[], float] = time.time,
         previous_ok: Optional[float] = None) -> bool:
    """Keep the outage alerts themselves working; True when a check ran. Called after an accepted beat."""
    path = cfg["state_path"].with_name("outage-alerts.json")
    old = load_state(path)
    t = now()
    subs = read_local_subscriptions(cfg["state_dir"] / "desk.db", strict=True)
    digest = subscriptions_digest(subs)
    checked = old.get("checked_at")
    recent = type(checked) in (int, float) and 0 <= t - checked < CARE_INTERVAL_SEC
    gap = type(previous_ok) in (int, float) and t - previous_ok >= GAP_SEC
    if recent and not gap and digest == old.get("seen_digest"):
        return False
    report = build_status(cfg, transport=transport, now=now)
    worker = report["worker"] or {}
    active = worker.get("active_subscriptions")
    synced = old.get("synced_digest")
    # Opting in is an explicit --sync-subscriptions; a phone already on the Worker proves one happened earlier.
    opted_in = bool(old.get("opted_in")) or bool(active)
    changed = digest != synced
    lost = active == 0 and t - (old.get("synced_at") or 0) >= RESYNC_SAME_LIST_SEC
    resynced = False
    if opted_in and subs and report["worker"] and (changed or lost):
        try:
            resynced = _post_subscriptions(cfg, subs, transport=transport)[0] == 200
        except (ConfigError, *TRANSPORT_ERRORS, ValueError):
            log("subscription sync failed")
        if resynced:
            report = build_status(cfg, transport=transport, now=now)
    problems = list(report["problems"])
    if opted_in and not subs:
        problems.append("Steer on this host has no phone registered for notifications")
    new = {
        "checked_at": t, "seen_digest": digest, "opted_in": opted_in,
        "synced_digest": digest if resynced else synced, "synced_at": t if resynced else old.get("synced_at"),
        "problems": problems,
        # Consecutive checks, so one bad minute never becomes a card.
        "problem_checks": (old.get("problem_checks") or 0) + 1 if problems else 0,
        "last_outage": report.get("last_outage") or old.get("last_outage"),
        "page_ready": report["page_ready"] if "page_ready" in report else bool(old.get("page_ready")),
    }
    write_private_json(path, new)
    return True


def read_local_subscriptions(db_path: Path, *, strict: bool = False) -> list:
    """This host's phones, newest first. strict: a failed read raises instead of looking like an empty list."""
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    try:
        rows = conn.execute(
            "SELECT endpoint, p256dh, auth FROM push_subs ORDER BY created_at DESC LIMIT ?", (MAX_SYNC_SUBSCRIPTIONS,)
        ).fetchall()
    except sqlite3.Error:
        if strict:
            raise
        rows = []
    finally:
        conn.close()
    return [{"endpoint": e, "p256dh": p, "auth": a} for e, p, a in rows]


def _post_subscriptions(cfg: Dict[str, Any], subs: list, *, transport: Transport) -> Tuple[int, Dict[str, Any]]:
    """Replace the Worker's phones with exactly this list."""
    admin = read_private_file(cfg["admin_token_file"])
    if len(admin) < MIN_SECRET_CHARS:
        raise ConfigError(f"admin token must be at least {MIN_SECRET_CHARS} characters")
    key_id = local_vapid_fingerprint(cfg["state_dir"])
    if not key_id:
        raise ConfigError("vapid.json not found; enable push in Steer first")
    body = json.dumps({"vapid_key_id": key_id, "subscriptions": subs}, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        cfg["url"] + "/admin/subscriptions",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {admin}",
        },
    )
    return transport(req, POST_TIMEOUT_SEC)


def sync_subscriptions(cfg: Dict[str, Any], *, transport: Transport = default_transport) -> int:
    """Explicit operator action (cloud-push consent): send this host's push subscriptions to the Worker."""
    subs = read_local_subscriptions(cfg["state_dir"] / "desk.db")
    status, resp = _post_subscriptions(cfg, subs, transport=transport)
    if status == 200:
        path = cfg["state_path"].with_name("outage-alerts.json")
        write_private_json(path, {**load_state(path), "opted_in": True, "synced_digest": subscriptions_digest(subs), "synced_at": time.time()})
        print(f"synced {resp.get('active_subscriptions')} subscription(s); Worker VAPID {resp.get('vapid_fingerprint')}")
        return EXIT_OK
    log(f"subscription sync failed: HTTP {status} {resp.get('error', '')}".rstrip())
    return EXIT_AUTH if status in (401, 403, 409) else EXIT_NETWORK


def init_secrets(state_dir: Path) -> int:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ("watchdog-heartbeat.secret", "watchdog-admin.token"):
        created = create_secret_file(state_dir / name)
        print(f"{name}: {'created (0600, never printed)' if created else 'kept existing'}")
    print("Load them into the Worker without echoing:")
    print(f"  wrangler secret put WATCHDOG_HEARTBEAT_SECRET < {state_dir / 'watchdog-heartbeat.secret'}")
    print(f"  wrangler secret put WATCHDOG_ADMIN_TOKEN < {state_dir / 'watchdog-admin.token'}")
    return EXIT_OK


def _care_after_beat(cfg: Dict[str, Any], previous_ok: Optional[float]) -> None:
    # The beat is already accepted: whatever happens here must not change its result or outlive the unit's limit.
    timer = threading.Timer(CARE_BUDGET_SEC, os._exit, (EXIT_OK,))
    timer.daemon = True
    timer.start()
    try:
        with state_lock(cfg["lock_path"]):
            care(cfg, previous_ok=previous_ok)
    except Exception as exc:  # noqa: BLE001 - upkeep only
        log(f"alert check skipped ({type(exc).__name__})")
    finally:
        timer.cancel()


def main(argv: Optional[list] = None) -> int:
    p = argparse.ArgumentParser(description="Send one signed heartbeat to the Steer outage watchdog Worker.")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--status", action="store_true", help="doctor: fingerprints, last beat, Worker status (never secrets)")
    g.add_argument("--init-secrets", action="store_true", help="create the 0600 heartbeat secret and admin token files")
    g.add_argument("--sync-subscriptions", action="store_true", help="send this host's push subscriptions to the Worker")
    p.add_argument("--json", action="store_true", help="with --status: machine-readable output")
    args = p.parse_args(argv)
    try:
        if args.init_secrets:
            sd = steer_paths.state_dir()
            return init_secrets(sd)
        cfg = load_config()
        if args.status:
            report = build_status(cfg)
            if args.json:
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                print_status(report)
            return EXIT_OK if not report["problems"] else EXIT_NETWORK
        if args.sync_subscriptions:
            return sync_subscriptions(cfg)
        previous_ok = load_state(cfg["state_path"]).get("last_ok_at")
        timer = threading.Timer(HEARTBEAT_BUDGET_SEC, _expire_heartbeat)
        timer.daemon = True
        timer.start()
        try:
            code = send_heartbeat(cfg)
        except (OSError, ValueError):
            log("config_error")
            return EXIT_CONFIG
        finally:
            timer.cancel()
        if code == EXIT_OK:
            _care_after_beat(cfg, previous_ok)
        return code
    except ConfigError as exc:
        log(f"config: {exc}")
        return EXIT_CONFIG


if __name__ == "__main__":
    sys.exit(main())
