#!/usr/bin/env python3
"""steer_setup.py: `steer init`, `steer doctor` and `steer alert` (Python standard library only).

  steer init     Create the single-user state dir, config, token and (optionally) user service files. Idempotent.
  steer doctor   Check one setup phase (or all) and print pass / warn / fail / human, each with a one-line fix.
  steer alert    Create, update or resolve one living Alert card in place, keyed by --key (provider-agnostic).

Security invariants this module creates and `steer doctor` enforces:
  - The server binds loopback only (127.0.0.1 / ::1); TLS ends at Tailscale Serve, Caddy or nginx; Funnel stays off.
  - The token is created once with O_CREAT|O_EXCL|O_NOFOLLOW at 0600 in a 0700 dir outside any git worktree.
  - The token reaches the server only through --token-file; never argv, environment, stdout, stderr or logs.
  - No root, and no third-party credentials stored by Steer.
  - Doctor output reports modes, owners, byte lengths and HTTP status codes, never secret values.
"""

from __future__ import annotations

import argparse
import dataclasses
import contextlib
import errno
import hashlib
import datetime as dt
import importlib.util
import json
import os
import platform
import plistlib
import re
import shlex
import shutil
import sqlite3
import ssl
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import steer_config  # noqa: E402
from steer_quota import discover_agy  # noqa: E402

DEFAULT_PORT = 8787
MIN_PYTHON = (3, 11)
MIN_TOKEN_BYTES = 32
SYNC_INTERVAL_SECONDS = 30
HTTP_TIMEOUT_SECONDS = 6
SYSTEMD_DECK_UNIT = "steer.service"
SYSTEMD_SYNC_SERVICE = "steer-sync.service"
SYSTEMD_SYNC_TIMER = "steer-sync.timer"
LAUNCHD_DECK_LABEL = "local.steer.deck"
LAUNCHD_SYNC_LABEL = "local.steer.sync"
PHASES = ("preflight", "core", "service", "expose", "phone", "herdr", "remote", "alerts", "roles")
# Opt-in and read-only: never part of `--phase all`, because drift in agent tools is not a broken Steer setup.
AGENTS_PHASE = "agents"
STATUSES = ("pass", "warn", "fail", "human")
SYNCED_SKILLS = ("steer-card", "steer-visual")
MAX_SKILL_BYTES = 512 * 1024
HERDR_MOD_NAMES = ("steer", "steer-tabs")
# Herdr's own agent skill (it points agents at `hc --skill`), pinned upstream; skills/steer-setup/references/herdr.md
# installs it. Doctor only reports whether it is present: it never fails a fresh install.
HERDR_CORE_SKILL_COMMIT = "659a754703124dea701df9d4a2b9b3852006723f"
HERDR_CORE_SKILL_SHA256 = "677e9f2e21f13a3ecf11708fc50211373fda7e50251e7e0cb303707ac8eed70a"
HERDR_LAYOUT_FILES = ("steer.json", "steer.svg")
HERDR_MANIFEST_REL = ("data", "steer", "herdr-mods-manifest.json")
HERDR_MANIFEST_SCHEMA = "steer-herdr-mods-manifest.v1"
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_HERDR_ASSET_BYTES = 2 * 1024 * 1024
MAX_HERDR_FILES = 256
# Multi-UID installs publish a read-only shared release (CLI + skills) for every agent UID. VERSION holds the Steer
# commit; CONTENT-SHA256 is sha256 over "<sha256>  <path>\n" lines (path-sorted) of every file under the roots below.
DEFAULT_SHARED_RELEASE_DIR = Path("/usr/local/share/steer/current")
SHARED_RELEASE_CLI_FILES = (
    "steer", "steer_cli.py", "steer_config.py", "steer_paths.py", "steer_setup.py", "steer_validate.py", "steer_quota.py",
    "host_updates.py", "boxes_state.py", "focus_state.py", "sqlite_backup.py", "preset_runner.py", "user_playbooks.py", "steer_presets.py", "steer_guards.py",
    "agent_currency.py", "steer_manual.py", "workspace_retire.py", "steer_recovery.py", "release-notes.json", "herdr_recovery.py", "hc-osc7577",
    "host_pressure.py", "agent_sessions.py", "restart_check.py", "steer_readiness.py", "hc_transport.py", "role_contract.py", "role_wake.py",
)
SHARED_RELEASE_SKILLS = (
    "steer-card", "steer-visual", "steer-setup", "steer-workspaces", "balance-deck-curate", "evenings-back", "stale-queue-sweep", "curate-reading-mix", "patch-check", "product-council", "catch-up", "promise-check",
)
SHARED_RELEASE_CONTENT_ROOTS = SHARED_RELEASE_CLI_FILES + ("steer.profile.json", "shared", "skills")
MAX_RELEASE_FILE_BYTES = 8 * 1024 * 1024
MAX_RELEASE_FILES = 2000
WORKSPACE_SPEC_RE = re.compile(r"^([a-z][a-z0-9-]{0,23})(?::([^:]{1,32}))?(?::([a-z0-9][a-z0-9-]{0,63}))?$")
METRIC_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 _.%/-]{0,31}$")
TOKEN_ARGV_RE = re.compile(r"--token(?![-\w])")
LOOPBACK_V4_PREFIX = "127."


class SetupError(ValueError):
    """User-facing setup error (printed as `steer error: ...`)."""


# ---- Paths & environment (injectable for tests) ----


@dataclasses.dataclass
class Paths:
    home: Path
    state_dir: Path
    repo_dir: Path = _HERE
    token_override: Optional[Path] = None

    @classmethod
    def default(cls, state_dir: Optional[Path] = None, home: Optional[Path] = None) -> "Paths":
        h = Path(home) if home is not None else Path.home()
        sd = Path(state_dir).expanduser() if state_dir is not None else h / ".local/state/desk"
        return cls(home=h, state_dir=sd)

    @property
    def config(self) -> Path:
        return self.state_dir / "steer.config.json"

    @property
    def token(self) -> Path:
        return self.token_override or (self.state_dir / "token")

    @property
    def db(self) -> Path:
        return self.state_dir / "desk.db"

    @property
    def vapid(self) -> Path:
        return self.state_dir / "vapid.json"

    @property
    def bin_dir(self) -> Path:
        return self.home / ".local/bin"

    @property
    def systemd_dir(self) -> Path:
        return self.home / ".config/systemd/user"

    @property
    def launchd_dir(self) -> Path:
        return self.home / "Library/LaunchAgents"

    @property
    def is_default_state_dir(self) -> bool:
        return self.state_dir == self.home / ".local/state/desk"

    def show(self, p: Path) -> str:
        """Render a path with ~ for the home dir (paste-safe output)."""
        try:
            return "~/" + str(Path(p).relative_to(self.home))
        except ValueError:
            return str(p)


def _default_http_status(url: str, bearer: Optional[str] = None) -> Tuple[int, str]:
    """GET url with no proxies and no redirects. Returns (status, error). The bearer is never echoed."""

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a: Any, **k: Any) -> None:  # noqa: D401
            return None

    handlers: List[Any] = [urllib.request.ProxyHandler({}), _NoRedirect()]
    if url.startswith("https://"):
        handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    opener = urllib.request.build_opener(*handlers)
    headers = {"Accept": "application/json", "User-Agent": "steer-doctor"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
            return int(resp.status), ""
    except urllib.error.HTTPError as exc:
        exc.close()
        return int(exc.code), ""
    except Exception as exc:  # connection refused, TLS, DNS
        reason = getattr(exc, "reason", exc)
        msg = str(reason)
        if bearer:
            msg = msg.replace(bearer, "[redacted]")
        return 0, msg[:160]


@dataclasses.dataclass
class Env:
    paths: Paths
    system: str = dataclasses.field(default_factory=platform.system)
    which: Callable[[str], Optional[str]] = shutil.which
    run: Callable[..., Any] = subprocess.run
    http_status: Callable[..., Tuple[int, str]] = _default_http_status
    find_spec: Callable[[str], Any] = importlib.util.find_spec
    uid: int = dataclasses.field(default_factory=os.getuid)
    proc_root: Path = Path("/proc")
    py_version: Tuple[int, ...] = tuple(sys.version_info[:3])
    environ: Dict[str, str] = dataclasses.field(default_factory=lambda: dict(os.environ))
    path_env: Optional[str] = None
    shared_release_dir: Path = DEFAULT_SHARED_RELEASE_DIR
    interactive: bool = False
    # Herdr app profile override (steer_cli.main's herdr_app_home); None selects it the way `steer --remote` does.
    herdr_app_home: Optional[Path] = None

    def run_quiet(self, argv: List[str], timeout: int = 10) -> Tuple[int, str]:
        try:
            proc = self.run(argv, capture_output=True, text=True, timeout=timeout, shell=False)
        except (OSError, subprocess.SubprocessError) as exc:
            return 127, str(exc)[:200]
        return int(getattr(proc, "returncode", 1)), str(getattr(proc, "stdout", "") or "")


def check(cid: str, status: str, detail: str, fix: str = "") -> Dict[str, str]:
    assert status in STATUSES, status
    out = {"id": cid, "status": status, "detail": detail}
    if fix and status != "pass":
        out["fix"] = fix
    return out


# ---- Safe file helpers ----


def inside_git_worktree(path: Path) -> Optional[Path]:
    """Return the worktree root if path (or any parent) holds a .git entry."""
    p = Path(path).resolve() if Path(path).exists() else Path(path).absolute()
    for cand in [p, *p.parents]:
        if (cand / ".git").exists():
            return cand
    return None


def _lstat(path: Path) -> Optional[os.stat_result]:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def read_token_safe(path: Path, uid: int) -> str:
    """Read the token file (regular, not a symlink, owned by uid, no group/other bits). Never logged."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise SetupError(f"cannot open token file ({exc.strerror or exc})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != uid or (st.st_mode & 0o077):
            raise SetupError("token file must be a regular 0600 file owned by you")
        raw = os.read(fd, 4097)
    finally:
        os.close(fd)
    try:
        tok = raw.decode("utf-8", errors="strict").strip()
    except UnicodeDecodeError:
        raise SetupError("token file is not valid UTF-8") from None
    if not tok or len(raw) > 4096:
        raise SetupError("token file is empty or too large")
    return tok


def token_file_privacy(path: Path, uid: int) -> Tuple[bool, str]:
    """(private?, what was measured) for a token file, from ONE fstat of ONE descriptor: the verdict and its wording
    can never describe two different observations. The token itself is never read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOCTTY", 0))
    except OSError as exc:
        return False, f"cannot be opened ({exc.strerror or exc})"
    try:
        st = os.fstat(fd)
    except OSError as exc:
        return False, f"cannot be inspected ({exc.strerror or exc})"
    finally:
        os.close(fd)
    mode = stat.S_IMODE(st.st_mode)
    if not stat.S_ISREG(st.st_mode):
        return False, "is not a regular file"
    if st.st_uid != uid:
        return False, f"is owned by uid {st.st_uid}, not you"
    if mode & 0o077:
        return False, f"has mode {mode:04o}: group or other access (want 0600)"
    if st.st_size == 0:
        return False, "is empty"
    return True, f"is yours, mode {mode:04o}: no group or other access"


def create_token_exclusive(path: Path) -> int:
    """Create the token atomically at 0600 (O_CREAT|O_EXCL|O_NOFOLLOW). Returns its byte length. Never prints it."""
    import secrets

    tok = secrets.token_urlsafe(32).encode("ascii")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(tok)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    finally:
        os.close(fd)
    return len(tok)


def write_bytes_atomic(path: Path, data: bytes, mode: int) -> None:
    if path.is_symlink():
        raise SetupError(f"refusing to overwrite symlink {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(tmp, flags, mode)
    try:
        os.fchmod(fd, mode)
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def write_text_atomic(path: Path, text: str, mode: int) -> None:
    write_bytes_atomic(path, text.encode("utf-8"), mode)


# ---- Config generation (single-user default, G4) ----


def parse_workspace_specs(specs: Sequence[str], *, existing: Sequence[Dict[str, Any]] = ()) -> List[Dict[str, Any]]:
    """Parse `id[:Label[:orchestrator]]` specs into workspace objects with unique letters."""
    out: List[Dict[str, Any]] = []
    used_letters: set[str] = {w["letter"] for w in existing}
    used_ids = {w["id"] for w in existing}
    for raw in specs or []:
        m = WORKSPACE_SPEC_RE.fullmatch(str(raw).strip())
        if not m:
            raise SetupError(f"invalid --workspace {raw!r}: use id[:Label[:orchestrator]], e.g. ops:Ops:ops-orchestrator")
        wid, label, orch = m.group(1), (m.group(2) or "").strip(), m.group(3)
        if wid in used_ids:
            raise SetupError(f"duplicate workspace id: {wid!r}")
        used_ids.add(wid)
        if len(used_ids) > 20:
            raise SetupError("workspaces must contain 1..20 entries")
        label = label or wid.replace("-", " ").title()
        letter = next(
            (c for c in (label + wid + "ABCDEFGHIJKLMNOPQRSTUVWXYZ").upper() if c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" and c not in used_letters),
            None,
        )
        if letter is None:
            raise SetupError("too many workspaces for unique letters")
        used_letters.add(letter)
        out.append({
            "id": wid,
            "label": label,
            "letter": letter,
            "orchestrator": orch or f"{wid}-orchestrator",
            "aliases": [wid],
            "description": label,
            "pulse": True,
            "full_team": False,
        })
    return out


def single_user_runtime(paths: Paths) -> Dict[str, Any]:
    """Runtime block for one operator account: no shared /run dirs, no platform gate, replies via local hc."""
    sd = str(paths.state_dir)
    return {
        "tools_role": "platform-tools",
        "tools_label": "Platform Tools",
        "snapshot_dir": f"{sd}/snapshots",
        "inbox_dir": f"{sd}/inbox",
        "gate_policy_path": f"{sd}/gate-policy.disabled.json",
        "gate_cmd": "",
        "quota_dir": f"{sd}/quota",
        "agy_bin": discover_agy(),
        "trusted_root_prefix": "",
        "local_app_roots": {},
        "rescuers": [],
        "single_user": True,
    }


def build_init_config(paths: Paths, workspaces: List[Dict[str, Any]], owner_name: str) -> Dict[str, Any]:
    ws = workspaces or parse_workspace_specs(["ops:Ops:ops-orchestrator"])
    cfg = {
        "schema": "steer-config.v1",
        "app_name": "Steer",
        "owner_name": owner_name or "Operator",
        "host_label": "Host",
        "default_icon": "heading-sweep",
        "local_owner": ws[0]["id"],
        "mail_subject": "mailto:steer@localhost",
        "role_labels": {},
        "runtime": single_user_runtime(paths),
        "workspaces": ws,
    }
    try:
        steer_config.validate_config(cfg)  # fail before writing anything invalid
    except ValueError as exc:
        raise SetupError(f"generated config is invalid: {exc}") from None
    return cfg


# ---- Service files (G6) ----


def deck_argv(paths: Paths, port: int, python: str) -> List[str]:
    return [
        python, str(paths.repo_dir / "deck_pwa.py"),
        "--host", "127.0.0.1", "--port", str(int(port)),
        "--db", str(paths.db), "--token-file", str(paths.token),
    ]


def sync_argv(paths: Paths, python: str) -> List[str]:
    return [python, str(paths.repo_dir / "inbox_sync.py"), "--db", str(paths.db)]


def _validate_unit_value(val: str) -> None:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in val):
        raise SetupError("service unit value must not contain control characters or line breaks")


def _systemd_quote(arg: str, *, exec_start: bool = False) -> str:
    _validate_unit_value(arg)
    escaped = arg.replace("%", "%%")
    if exec_start:
        escaped = escaped.replace("$", "$$")
    if re.fullmatch(r"[A-Za-z0-9_./:=@+-]+", escaped):
        return escaped
    return '"' + escaped.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_systemd_units(paths: Paths, port: int, python: str) -> Dict[str, str]:
    env_line = (
        ""
        if paths.is_default_state_dir
        else f"Environment={_systemd_quote(f'STEER_CONFIG={paths.config}', exec_start=False)}\n"
    )
    deck = (
        "[Unit]\n"
        "Description=Steer decision deck (loopback only)\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={' '.join(_systemd_quote(a, exec_start=True) for a in deck_argv(paths, port, python))}\n"
        f"{env_line}"
        "UMask=0077\n"
        "NoNewPrivileges=yes\n"
        "Restart=on-failure\n"
        "RestartSec=3\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    sync = (
        "[Unit]\n"
        "Description=Steer sync tick (push notifications, agent reply delivery, snoozes)\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={' '.join(_systemd_quote(a, exec_start=True) for a in sync_argv(paths, python))}\n"
        f"{env_line}"
        "UMask=0077\n"
        "NoNewPrivileges=yes\n"
    )
    timer = (
        "[Unit]\n"
        "Description=Run the Steer sync tick every 30 seconds\n\n"
        "[Timer]\n"
        "OnBootSec=30s\n"
        f"OnUnitActiveSec={SYNC_INTERVAL_SECONDS}s\n"
        "AccuracySec=5s\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return {SYSTEMD_DECK_UNIT: deck, SYSTEMD_SYNC_SERVICE: sync, SYSTEMD_SYNC_TIMER: timer}


def _plist(label: str, argv: List[str], *, keepalive: bool, interval: Optional[int], env: Dict[str, str]) -> str:
    from xml.sax.saxutils import escape

    _validate_unit_value(label)
    for a in argv:
        _validate_unit_value(a)
    for k, v in env.items():
        _validate_unit_value(k)
        _validate_unit_value(v)

    args_xml = "".join(f"\n    <string>{escape(a)}</string>" for a in argv)
    env_xml = ""
    if env:
        pairs = "".join(f"\n    <key>{escape(k)}</key><string>{escape(v)}</string>" for k, v in env.items())
        env_xml = f"\n  <key>EnvironmentVariables</key>\n  <dict>{pairs}\n  </dict>"
    extra = "\n  <key>KeepAlive</key>\n  <true/>" if keepalive else ""
    if interval:
        extra += f"\n  <key>StartInterval</key>\n  <integer>{int(interval)}</integer>"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n<dict>\n'
        f"  <key>Label</key>\n  <string>{escape(label)}</string>\n"
        f"  <key>ProgramArguments</key>\n  <array>{args_xml}\n  </array>\n"
        "  <key>RunAtLoad</key>\n  <true/>\n"
        "  <key>Umask</key>\n  <integer>63</integer>"
        f"{extra}{env_xml}\n"
        "</dict>\n</plist>\n"
    )


def render_launchd_plists(paths: Paths, port: int, python: str) -> Dict[str, str]:
    env = {} if paths.is_default_state_dir else {"STEER_CONFIG": str(paths.config)}
    return {
        f"{LAUNCHD_DECK_LABEL}.plist": _plist(LAUNCHD_DECK_LABEL, deck_argv(paths, port, python), keepalive=True, interval=None, env=env),
        f"{LAUNCHD_SYNC_LABEL}.plist": _plist(LAUNCHD_SYNC_LABEL, sync_argv(paths, python), keepalive=False, interval=SYNC_INTERVAL_SECONDS, env=env),
    }


def service_files(env: Env, port: int, python: str) -> Dict[Path, str]:
    if env.system == "Darwin":
        return {env.paths.launchd_dir / n: t for n, t in render_launchd_plists(env.paths, port, python).items()}
    return {env.paths.systemd_dir / n: t for n, t in render_systemd_units(env.paths, port, python).items()}


def service_enable_commands(env: Env) -> List[str]:
    if env.system == "Darwin":
        d = env.paths.show(env.paths.launchd_dir)
        return [
            f"launchctl bootstrap gui/$(id -u) {d}/{LAUNCHD_DECK_LABEL}.plist",
            f"launchctl bootstrap gui/$(id -u) {d}/{LAUNCHD_SYNC_LABEL}.plist",
        ]
    return [
        "systemctl --user daemon-reload",
        f"systemctl --user enable --now {SYSTEMD_DECK_UNIT} {SYSTEMD_SYNC_TIMER}",
        "loginctl enable-linger \"$USER\"   # keeps Steer running after logout; needed to start at boot; use sudo if asked",
    ]


# HS622: an install may name its units differently (an older install runs the deck as desk-deck.service).
# Doctor reads the command each user unit actually runs (its effective ExecStart) instead of assuming the names
# steer init writes.
_PYTHON_RE = re.compile(r"python(?:\d+(?:\.\d+)*)?")
_UNIT_NAME_RE = re.compile(r"[A-Za-z0-9:_.@\\-]+\.service")
_UNRESOLVED = "\0"  # marks a systemd word doctor cannot expand (an unknown %-specifier or $VARIABLE)
_UNIT_READ_MAX = 64 * 1024
_DROPIN_SCAN_MAX = 32


def _read_unit_file(path: Path) -> Optional[str]:
    """A unit file's text, or None. Only a regular file is read (a FIFO or device could block doctor), at most
    64 KiB, opened non-blocking; undecodable bytes are replaced (and make the caller's result incomplete)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOCTTY", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _UNIT_READ_MAX:
            return None
        data = os.read(fd, _UNIT_READ_MAX + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    return None if len(data) > _UNIT_READ_MAX else data.decode("utf-8", errors="replace")


def _absent(path: Path) -> bool:
    """True only when the path is known not to exist; any other error leaves coverage unknown (False)."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _unit_files(env: Env, name: str) -> Tuple[List[Path], bool]:
    """A user unit's file and its ``name.d/*.conf`` drop-ins in systemd order, and whether the list is complete.
    Only a drop-in directory known to be absent counts as empty: one that cannot be listed (permissions, not a
    directory, any other error) leaves the list incomplete, and so does a base file whose existence is unknown."""
    base = env.paths.systemd_dir
    complete = _absent(base / name) or os.path.isfile(base / name)
    dropins: List[Path] = []
    try:
        with os.scandir(base / f"{name}.d") as entries:
            for entry in entries:
                if entry.name.endswith(".conf"):
                    dropins.append(Path(entry.path))
    except FileNotFoundError:
        pass
    except OSError:
        complete = False
    dropins.sort()
    return [base / name, *dropins[:_DROPIN_SCAN_MAX]], complete and len(dropins) <= _DROPIN_SCAN_MAX


def _unit_exec_starts(env: Env, name: str) -> Tuple[List[str], bool]:
    """(effective ExecStart commands, complete) of a user unit: its file, then its drop-ins in order. As in systemd,
    an empty ``ExecStart=`` clears the list and later lines append. ``complete`` is False when any part could not be
    read within the limits (unreadable, not a regular file, oversized, undecodable, too many drop-ins): callers
    must not trust the commands then."""
    paths, complete = _unit_files(env, name)
    cmds: List[str] = []
    for path in paths:
        text = _read_unit_file(path)
        if text is None:
            complete = complete and _absent(path)
            continue
        if "�" in text:
            complete = False
        section = ""
        for line in re.sub(r"\\\r?\n", " ", text).splitlines():
            item = line.strip()
            if not item or item[0] in "#;":
                continue
            if item.startswith("["):
                section = item
                continue
            key, sep, value = item.partition("=")
            if section != "[Service]" or not sep or key.strip() != "ExecStart":
                continue
            value = value.strip()
            if value:
                cmds.append(value)
            else:
                cmds = []
    return cmds, complete


def _systemd_word(word: str, home: Path) -> str:
    """One ExecStart word as the process sees it: ``%%``, ``%h`` and ``$$`` expanded; anything else doctor cannot
    expand (another specifier, a ``$VARIABLE``) leaves an _UNRESOLVED marker so the word never matches."""
    out, i = [], 0
    while i < len(word):
        c, nxt = word[i], word[i + 1:i + 2]
        if c == "%" and nxt in ("%", "h"):
            out.append("%" if nxt == "%" else str(home))
            i += 2
        elif c == "$" and nxt == "$":
            out.append("$")
            i += 2
        elif c in "%$":
            out.append(_UNRESOLVED)
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _exec_argv(cmd: str, home: Path) -> Optional[List[str]]:
    """A systemd ExecStart command as the argv it runs, or None when it cannot be read with certainty."""
    try:
        words = shlex.split(cmd)
    except ValueError:
        return None
    if not words:
        return None
    prefix = re.match(r"[-+!:@]*", words[0]).group(0)
    if "@" in prefix:  # argv[0] differs from the binary: not worth guessing
        return None
    words[0] = words[0][len(prefix):]
    return [_systemd_word(w, home) for w in words]


def _script_args(argv: List[str], script: str) -> Optional[List[str]]:
    """The arguments after ``script`` when argv really runs it (``[env VAR=x ...] [pythonX [flags]] .../script``),
    else None. A command that only mentions the file (``stat deck_pwa.py``, ``python -c ...``) is not a run."""
    i = 0
    if i < len(argv) and os.path.basename(argv[i]) == "env":
        i += 1
        while i < len(argv) and "=" in argv[i] and not argv[i].startswith("-"):
            i += 1
    if i < len(argv) and _PYTHON_RE.fullmatch(os.path.basename(argv[i])):
        i += 1
        while i < len(argv) and argv[i].startswith("-"):
            if argv[i] in ("-c", "-m", "-", "--"):
                return None
            i += 2 if argv[i] in ("-W", "-X") else 1
    if i < len(argv) and os.path.basename(argv[i]) == script:
        return argv[i + 1:]
    return None


def _flag_value(args: List[str], flag: str) -> Tuple[bool, Optional[str]]:
    """(given, value) of a long option, last one winning as in argparse."""
    given, value = False, None
    for i, a in enumerate(args):
        if a == flag:
            given, value = True, (args[i + 1] if i + 1 < len(args) else None)
        elif a.startswith(flag + "="):
            given, value = True, a[len(flag) + 1:]
    return given, value


@dataclasses.dataclass
class DeckRun:
    """What one Deck invocation listens on and authenticates with, and why doctor cannot rely on it ("" = it can)."""

    port: Optional[int]
    token_file: Optional[Path]
    demo: bool
    doubt: str = ""
    host: Optional[str] = "127.0.0.1"


def _deck_run(argv: Optional[List[str]]) -> Optional[DeckRun]:
    """The Deck invocation argv describes (deck_pwa.py's own --host / --port / --token-file rules), or None if argv
    is not one. The host must be a loopback IP literal: doctor never sends the token anywhere else."""
    args = _script_args(argv or [], "deck_pwa.py")
    if args is None:
        return None
    run = DeckRun(port=DEFAULT_PORT, token_file=None, demo="--demo" in args)
    flags = ("--host", "--port", "--token-file")
    for a in args:
        name = a.split("=", 1)[0]
        if len(name) > 2 and name.startswith("--") and name not in flags and any(f.startswith(name) for f in flags):
            run.doubt = f"its argv abbreviates {name}"
    given, value = _flag_value(args, "--host")
    if given:
        run.host = _loopback_literal(value or "")
        if run.host is None:
            run.doubt = run.doubt or "its --host is not a loopback address"
    given, value = _flag_value(args, "--port")
    if given:
        run.port = int(value) if value and value.isdigit() and 0 < int(value) < 65536 else None
        if run.port is None:
            run.doubt = run.doubt or "its --port is not a port number doctor can read"
    given, value = _flag_value(args, "--token-file")
    if given:
        if value and _UNRESOLVED not in value and os.path.isabs(value):
            run.token_file = Path(value)
        else:
            run.doubt = run.doubt or "its --token-file is not an absolute path doctor can read"
    return run


def _loopback_literal(value: str) -> Optional[str]:
    """The canonical form of a loopback IP literal (127.0.0.0/8 or ::1), else None (names and other addresses)."""
    import ipaddress

    try:
        addr = ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return None
    return str(addr) if addr.is_loopback else None


def _deck_url(host: str, port: int) -> str:
    return f"http://{'[' + host + ']' if ':' in host else host}:{port}/api/state"


def _unit_runs(env: Env, name: str, identify: Callable[[List[str]], bool]) -> bool:
    """Whether a user unit's effective ExecStart (read completely) runs a command ``identify`` recognises."""
    cmds, complete = _unit_exec_starts(env, name)
    return complete and any(identify(a) for a in (_exec_argv(c, env.paths.home) for c in cmds) if a)


def _is_sync_run(argv: List[str]) -> bool:
    return _script_args(argv, "inbox_sync.py") is not None


def _is_alert_run(argv: List[str]) -> bool:
    """``steer alert ...`` or the built-in producer ``steer host-pressure ... --send`` (a dry run sends nothing)."""
    for script in ("steer", "steer.py", "steer_cli.py"):
        args = _script_args(argv, script)
        if args:
            return args[0] == "alert" or (args[0] == "host-pressure" and "--send" in args[1:])
    return False


def _proc_unit(env: Env, pid: int) -> str:
    """The user service a process runs in, from its cgroup ("" outside a user unit)."""
    text = _read_unit_file(env.proc_root / str(pid) / "cgroup") if env.proc_root.is_dir() else None
    for line in (text or "").splitlines():
        parts = line.split(":", 2)[-1].split("/")
        if any(p.startswith("user@") and p.endswith(".service") for p in parts[:-1]):
            last = parts[-1]
            if _UNIT_NAME_RE.fullmatch(last) and not last.startswith("user@"):
                return last
    return ""


@dataclasses.dataclass
class DeckTarget:
    """The Deck doctor checks: its unit, loopback host, port and token file, and why that reading is not verified
    ("" only for a running current-user Deck process whose own argv names them, matching its unit). Doctor never
    sends the token, so this only decides which unit, address and token file it reports on."""

    unit: str
    port: Optional[int]
    token_file: Optional[Path]
    source: str
    doubt: str
    host: Optional[str] = "127.0.0.1"


def _launchd_deck_run(env: Env) -> Tuple[Optional[DeckRun], bool]:
    text = _read_unit_file(env.paths.launchd_dir / f"{LAUNCHD_DECK_LABEL}.plist")
    if text is None:
        return None, not (env.paths.launchd_dir / f"{LAUNCHD_DECK_LABEL}.plist").exists()
    try:
        argv = plistlib.loads(text.encode("utf-8")).get("ProgramArguments")
    except Exception:  # noqa: BLE001 - any malformed plist only means "cannot verify"
        return None, False
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        return None, False
    return _deck_run(argv), True


def deck_target(env: Env, want_port: Optional[int] = None) -> DeckTarget:
    """Bind doctor to the Deck that actually runs: a live ``deck_pwa.py`` process (not --demo) owned by this user,
    with the port and token file from its own argv and the unit from its cgroup. With none running, only the
    configured unit's effective ExecStart (steer.service, or the launchd plist) is read, and nothing is verified."""
    default_unit = LAUNCHD_DECK_LABEL if env.system == "Darwin" else SYSTEMD_DECK_UNIT
    runs = []
    for pid, argv, _environ in deck_processes(env):
        run = _deck_run(argv)
        if run is not None and not run.demo:
            runs.append((pid, run))
    if want_port is not None and any(r.port == want_port for _, r in runs):
        runs = [(p, r) for p, r in runs if r.port == want_port]
    if runs:
        pid, run = runs[0]
        unit = _proc_unit(env, pid) if env.system == "Linux" else ""
        doubt = run.doubt
        if not doubt and len({(r.host, r.port, r.token_file) for _, r in runs}) > 1:
            doubt = f"{len(runs)} Deck processes run with different addresses or token files"
        if not doubt and unit:
            cmds, complete = _unit_exec_starts(env, unit)
            planned = _deck_run(_exec_argv(cmds[0], env.paths.home)) if len(cmds) == 1 else None
            if not complete:
                doubt = f"{unit} cannot be read within doctor's limits"
            elif cmds and (planned is None or (planned.host, planned.port, planned.token_file) != (run.host, run.port, run.token_file)):
                doubt = f"{unit} no longer runs what pid {pid} was started with (restart it)"
        if not doubt and run.token_file is None:
            doubt = f"pid {pid} takes its token from argv or the environment, not --token-file"
        return DeckTarget(unit or default_unit, run.port, run.token_file, f"pid {pid}", doubt, run.host)
    if env.system == "Darwin":
        planned, complete = _launchd_deck_run(env)
    else:
        cmds, complete = _unit_exec_starts(env, SYSTEMD_DECK_UNIT)
        planned = _deck_run(_exec_argv(cmds[0], env.paths.home)) if len(cmds) == 1 else None
    if not complete:
        return DeckTarget(default_unit, None, None, default_unit, f"{default_unit} cannot be read within doctor's limits")
    if planned is None or planned.demo or planned.doubt:
        return DeckTarget(default_unit, None, None, default_unit, f"no running Deck, and {default_unit} does not run one")
    return DeckTarget(default_unit, planned.port, planned.token_file, default_unit, "no running Deck process to verify", planned.host)


def _timer_services(env: Env, listing: Optional[str] = None) -> List[Tuple[str, str]]:
    """(timer, service) pairs systemd lists for this user (from ``listing`` when the caller already has it)."""
    if listing is None:
        rc, listing = env.run_quiet(["systemctl", "--user", "list-timers", "--all", "--no-legend"])
        listing = listing if rc == 0 else ""
    pairs: List[Tuple[str, str]] = []
    for line in (listing or "").splitlines():
        words = line.split()
        timer = next((w for w in words if w.endswith(".timer")), "")
        service = next((w for w in words if w.endswith(".service")), "")
        if service and _UNIT_NAME_RE.fullmatch(service):
            pairs.append((timer, service))
    return pairs


def systemd_sync_timer(env: Env) -> str:
    """The sync timer service.unit checks is active: steer-sync.timer when systemd lists it, else a listed timer whose
    service's effective ExecStart runs inbox_sync.py (read in full), else steer-sync.timer. Names only: the
    service.argv audit does not use it."""
    pairs = [(t, svc) for t, svc in _timer_services(env) if t]
    if any(t == SYSTEMD_SYNC_TIMER for t, _svc in pairs):
        return SYSTEMD_SYNC_TIMER
    return next((t for t, svc in pairs if _unit_runs(env, svc, _is_sync_run)), SYSTEMD_SYNC_TIMER)


def existing_service_texts(env: Env) -> Dict[Path, str]:
    out: Dict[Path, str] = {}
    cands = (
        [env.paths.launchd_dir / f"{LAUNCHD_DECK_LABEL}.plist", env.paths.launchd_dir / f"{LAUNCHD_SYNC_LABEL}.plist"]
        if env.system == "Darwin"
        else [env.paths.systemd_dir / n for n in (SYSTEMD_DECK_UNIT, SYSTEMD_SYNC_SERVICE, SYSTEMD_SYNC_TIMER)]
    )
    for p in cands:
        try:
            out[p] = p.read_text(encoding="utf-8")
        except OSError:
            continue
    return out


def port_from_service(env: Env) -> Optional[int]:
    """The port of the Deck that runs (or, with none running, steer.service's effective port)."""
    return deck_target(env).port


# ---- steer init ----


def _saved_vapid_contact(paths: "Paths") -> Optional[str]:
    """The config's saved VAPID contact when it validates, else None (no config, unreadable, or the legacy default)."""
    if _lstat(paths.config) is None:
        return None
    import steer_recovery
    try:
        raw, _ = steer_recovery.read_config(paths.config)
        return steer_config.validate_vapid_contact(raw.get("mail_subject"))
    except (OSError, ValueError):
        return None


def _serves_steer_here(env: Env) -> bool:
    """Whether this account has a desk database or a Deck service file."""
    return any(_lstat(p) is not None for p in (
        env.paths.db, env.paths.systemd_dir / SYSTEMD_DECK_UNIT, env.paths.launchd_dir / f"{LAUNCHD_DECK_LABEL}.plist"))


def is_remote_client(env: Env) -> bool:
    """True when this computer only controls a Steer that runs elsewhere: its Herdr app points at another machine's
    Steer, and nothing here serves one (no desk database, no Deck service). Any doubt means it is not a client."""
    import steer_cli

    if _serves_steer_here(env):
        return False
    try:
        home = env.herdr_app_home or steer_cli.default_herdr_app_home(environ=env.environ, home=env.paths.home)
        url = (steer_cli.load_herdr_remote_config(herdr_app_home=home) or {}).get("url")
        return bool(url) and not steer_cli.validate_remote_url(str(url))["is_loopback"]
    except Exception:  # an unreadable or unsafe profile proves nothing
        return False


def _hooks_only_client(args: argparse.Namespace, env: Env) -> bool:
    """True when init was asked only for Herdr hooks, mods or the skill, on an account that uses a Steer served elsewhere:
    a remote laptop, or a workspace account on the shared release or behind the gate. Nothing of a single-user install
    belongs there: a steer.config.json would replace the shared one and a steer link would pin one version."""
    import steer_cli

    if not any(getattr(args, name, False) for name in ("herdr_recovery", "herdr_mods", "herdr_skill")):
        return False
    if any(getattr(args, name, None) for name in ("service", "workspace", "owner_name", "copy_token", "host_pressure")) \
            or getattr(args, "vapid_contact", None) is not None:
        return False
    if _serves_steer_here(env) or _lstat(env.paths.config) is not None:
        return False
    return (is_remote_client(env) or _same_dir(env.paths.repo_dir, env.shared_release_dir)
            or steer_cli.resolve_caller_identity()[1] is not None)


def _init_herdr(args: argparse.Namespace, env: Env, cfg: Optional[Dict[str, Any]], *,
                skip_recovery: bool) -> Tuple[List[Dict[str, str]], List[str]]:
    """Install the Herdr parts init was asked for: (steps, next steps)."""
    steps: List[Dict[str, str]] = []
    next_steps: List[str] = []
    if getattr(args, "herdr_mods", False):
        steps.extend(install_herdr_mods(env))
    if getattr(args, "herdr_skill", False):
        steps.extend(install_herdr_core_skill(env, cfg))
    if skip_recovery:
        steps.append({"id": "herdr.recovery", "action": "skipped", "detail": f"not needed on {env.system}: the hook is Linux-only"})
    elif getattr(args, "herdr_recovery", False):
        import herdr_recovery
        installed = herdr_recovery.install(env)
        steps.extend(installed)
        if any(s["action"] in ("created", "updated", "mode fixed") for s in installed):
            next_steps.append("Codex: approve the new hc-osc7577 hook in Codex's hook-trust prompt (hooks feature on)")
            next_steps.append("restart each running agent once (its next session start registers it); nothing was restarted")
    if getattr(args, "herdr_mods", False) or getattr(args, "herdr_skill", False) or getattr(args, "herdr_recovery", False):
        next_steps.append("steer doctor --phase herdr")
    return steps, next_steps


def _host_pressure_chosen(env: Env) -> bool:
    """Whether the operator already turned Host pressure watch on or off. An unreadable database counts as chosen."""
    import steer_presets

    if _lstat(env.paths.db) is None:
        return False
    try:
        with contextlib.closing(sqlite3.connect(f"file:{env.paths.db}?mode=ro", uri=True, timeout=2)) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (steer_presets.ROUTINE_PRESETS_META_KEY,)).fetchone()
        stored = json.loads(row[0]) if row else {}
        return bool((stored.get("host-pressure") or {}).get("updated_at"))
    except (sqlite3.Error, OSError, ValueError, AttributeError):
        return True


def offer_host_pressure(args: argparse.Namespace, env: Env) -> Optional[bool]:
    """The operator's choice for Host pressure watch: --host-pressure means on, a terminal is asked once (Enter means
    on), and a script or an earlier choice changes nothing (None)."""
    if getattr(args, "host_pressure", False):
        return True
    if not env.interactive or getattr(args, "json", False) or is_remote_client(env) or _host_pressure_chosen(env):
        return None
    try:
        answer = input("Have your agents deal with it early when this computer runs low on memory or storage? [Y/n]: ")
    except EOFError:
        return None
    return answer.strip().lower() not in ("n", "no")


def run_init(args: argparse.Namespace, env: Env) -> Dict[str, Any]:
    paths = env.paths
    contact = getattr(args, "vapid_contact", None)
    hooks_only = _hooks_only_client(args, env)
    # A saved contact that already validates is kept without asking; --vapid-contact still replaces it.
    if contact is None and not hooks_only and env.interactive and not getattr(args, "json", False) and not _saved_vapid_contact(paths):
        contact = input("VAPID contact (mailto:ops@example.com or https://example.com; blank to keep): ").strip() or None
    if contact is not None:
        try:
            contact = steer_config.validate_vapid_contact(contact)
        except ValueError as exc:
            raise SetupError(str(exc)) from None
    steps: List[Dict[str, str]] = []
    port = int(args.port or DEFAULT_PORT)
    if not (1024 <= port <= 65535):
        raise SetupError("--port must be between 1024 and 65535 (no root)")
    if env.uid == 0:
        raise SetupError("run steer init as your normal user, not root")
    # The one update command is the same on every machine: with --herdr-mods, a non-Linux machine skips the hook.
    skip_recovery = (getattr(args, "herdr_recovery", False) and env.system != "Linux"
                     and bool(getattr(args, "herdr_mods", False)))
    if getattr(args, "herdr_recovery", False) and env.system != "Linux" and not skip_recovery:
        import herdr_recovery  # refused before anything is written
        raise SetupError("herdr recovery: " + herdr_recovery.LINUX_ONLY.format(system=env.system))

    if hooks_only:
        steps, next_steps = _init_herdr(args, env, None, skip_recovery=skip_recovery)
        steps.insert(0, {"id": "client", "action": "skipped",
                         "detail": "this account uses a Steer that runs elsewhere: no config, token or steer link created"})
        if is_remote_client(env):
            next_steps.append("steer doctor --phase remote")
        return {"ok": True, "steps": steps, "next": next_steps, "port": port}

    wt = inside_git_worktree(paths.state_dir.parent if not paths.state_dir.exists() else paths.state_dir)
    if wt is not None:
        raise SetupError(f"state dir {paths.show(paths.state_dir)} is inside a git worktree; pick a dir outside any repo")

    # 1. State dir 0700
    if paths.state_dir.is_symlink():
        raise SetupError(f"refusing symlinked state dir {paths.show(paths.state_dir)}")
    if not paths.state_dir.exists():
        paths.state_dir.mkdir(parents=True, mode=0o700)
        os.chmod(paths.state_dir, 0o700)
        steps.append({"id": "state.dir", "action": "created", "detail": f"{paths.show(paths.state_dir)} (0700)"})
    else:
        st = os.stat(paths.state_dir)
        if st.st_uid != env.uid:
            raise SetupError(f"{paths.show(paths.state_dir)} is not owned by you")
        if st.st_mode & 0o077:
            os.chmod(paths.state_dir, 0o700)
            steps.append({"id": "state.dir", "action": "updated", "detail": "tightened to 0700"})
        else:
            steps.append({"id": "state.dir", "action": "kept", "detail": f"{paths.show(paths.state_dir)} (0700)"})
    for sub in ("inbox", "snapshots", "quota"):
        (paths.state_dir / sub).mkdir(mode=0o700, exist_ok=True)

    # 2. Preserve settings; merge only explicitly requested new workspaces.
    import steer_recovery  # shares its lock and compare-and-swap for every config write below
    if paths.config.exists() or paths.config.is_symlink():
        try:
            cfg, cfg_sha = steer_recovery.read_config(paths.config)
            steer_config.validate_config(cfg)
            added = parse_workspace_specs(args.workspace or [], existing=cfg["workspaces"])
            if added:
                cfg["workspaces"].extend(added)
                steer_config.validate_config(cfg)
                # Same lock and compare-and-swap as steer recovery: a config changed since it was read is refused.
                steer_recovery.publish_config(paths.state_dir, paths.config,
                                              (json.dumps(cfg, indent=2) + "\n").encode("utf-8"), cfg_sha)
        except ValueError as exc:
            raise SetupError(str(exc)) from None
        steps.append({"id": "config", "action": "updated" if added else "kept",
                      "detail": f"{paths.show(paths.config)}; added {len(added)} workspaces"})
    else:
        cfg = build_init_config(paths, parse_workspace_specs(args.workspace or []), args.owner_name or "")
        try:
            steer_recovery.publish_config(paths.state_dir, paths.config,
                                          (json.dumps(cfg, indent=2) + "\n").encode("utf-8"), None)
        except ValueError as exc:
            raise SetupError(str(exc)) from None
        ws_names = ", ".join(f"{w['id']}→{w['orchestrator']}" for w in cfg["workspaces"])
        steps.append({"id": "config", "action": "created", "detail": f"{paths.show(paths.config)} (0600, single-user; {ws_names})"})

    if contact is not None or _lstat(paths.vapid) is not None:
        cfg = steer_config.load_steer_config(config_path=paths.config)
        if contact is not None:
            # Preserve raw optional preferences rather than rewriting normalized defaults.
            try:
                raw_cfg, raw_sha = steer_recovery.read_config(paths.config)
                raw_cfg["mail_subject"] = contact
                steer_recovery.publish_config(paths.state_dir, paths.config,
                                              (json.dumps(raw_cfg, indent=2) + "\n").encode("utf-8"), raw_sha)
            except ValueError as exc:
                raise SetupError(str(exc)) from None
            cfg["mail_subject"] = contact
            steps.append({"id": "push.contact", "action": "updated", "detail": "VAPID contact saved"})
        if _lstat(paths.vapid) is not None:
            import webpush
            webpush.ensure_vapid_keys(paths.vapid, subject=cfg["mail_subject"], sync_subject=True)

    # 3. Token 0600, O_EXCL, never printed
    if paths.token.exists() or paths.token.is_symlink():
        st = _lstat(paths.token)
        if st is None or not stat.S_ISREG(st.st_mode):
            raise SetupError(f"{paths.show(paths.token)} is not a regular file; remove it and rerun steer init")
        if st.st_mode & 0o077:
            os.chmod(paths.token, 0o600)
            steps.append({"id": "token", "action": "updated", "detail": "tightened to 0600 (value unchanged)"})
        else:
            steps.append({"id": "token", "action": "kept", "detail": f"{paths.show(paths.token)} (0600, {st.st_size} bytes)"})
    else:
        n = create_token_exclusive(paths.token)
        steps.append({"id": "token", "action": "created", "detail": f"{paths.show(paths.token)} (0600, {n} bytes; never printed)"})

    # 4. steer on PATH (G3)
    link = paths.bin_dir / "steer"
    target = paths.repo_dir / "steer"
    if link.is_symlink() and Path(os.readlink(link)) == target:
        steps.append({"id": "steer.path", "action": "kept", "detail": f"{paths.show(link)} -> repo"})
    elif link.exists() or link.is_symlink():
        steps.append({"id": "steer.path", "action": "skipped", "detail": f"{paths.show(link)} already exists and points elsewhere; left untouched"})
    else:
        paths.bin_dir.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)
        steps.append({"id": "steer.path", "action": "created", "detail": f"{paths.show(link)} -> repo"})

    # 5. Service files (written, never enabled)
    next_steps: List[str] = []
    if args.service:
        python = sys.executable or "/usr/bin/python3"
        for p, text in service_files(env, port, python).items():
            old = p.read_text(encoding="utf-8") if p.is_file() else None
            if old == text:
                steps.append({"id": "service", "action": "kept", "detail": paths.show(p)})
                continue
            write_text_atomic(p, text, 0o644)
            steps.append({"id": "service", "action": "updated" if old is not None else "created", "detail": paths.show(p)})
        next_steps.extend(service_enable_commands(env))
    herdr_steps, herdr_next = _init_herdr(args, env, cfg, skip_recovery=skip_recovery)
    steps.extend(herdr_steps)
    next_steps.extend(herdr_next)

    watch = offer_host_pressure(args, env)
    if watch is not None:
        import desk_d

        with contextlib.closing(desk_d.DeskDaemon(paths.db)) as daemon:
            daemon.set_routine_preset("host-pressure", {"enabled": watch})
        steps.append({"id": "host-pressure", "action": "updated",
                      "detail": "on: agents are asked first, you only hear when none can help" if watch else
                                "off: turn it on any time in System > Playbooks"})
    client = is_remote_client(env)
    if not client and not _host_pressure_chosen(env):
        next_steps.append("optional: steer init --host-pressure (agents deal with low memory or storage early)")
    next_steps.append("steer doctor --phase remote" if client else "steer doctor --phase core")

    if args.copy_token:
        steps.append(copy_token_to_clipboard(env))

    return {"ok": True, "steps": steps, "next": next_steps, "port": port}


def _ensure_safe_dir(base: Path, rel_parts: Sequence[str], mode: int = 0o755) -> Path:
    """Create or verify base/<rel_parts> with zero symlinks along the created suffix."""
    cur = base
    if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
        raise SetupError(f"refusing symlinked or non-directory path {cur}")
    if not cur.exists():
        cur.mkdir(parents=True, mode=mode)
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise SetupError(f"refusing symlinked directory {cur}")
        if cur.exists() and not cur.is_dir():
            raise SetupError(f"refusing non-directory path {cur}")
        if not cur.exists():
            cur.mkdir(mode=mode)
    return cur


def _herdr_dir_files(root: Path, mod_name: str) -> Tuple[Optional[List[str]], str]:
    """Return sorted relative POSIX file paths inside root/mod_name, failing closed on symlinks."""
    mod_dir = root / mod_name
    st = _lstat(mod_dir)
    if st is None:
        return None, f"missing {mod_name}"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return None, f"{mod_name} is not a real directory"
    found: List[str] = []
    for dirpath, dirnames, filenames in os.walk(mod_dir, followlinks=False):
        dirnames.sort()
        for dn in dirnames:
            dp = Path(dirpath) / dn
            if dp.is_symlink():
                return None, f"symlinked directory in {mod_name}"
        for fn in filenames:
            fp = Path(dirpath) / fn
            fst = _lstat(fp)
            if fst is None or stat.S_ISLNK(fst.st_mode) or not stat.S_ISREG(fst.st_mode):
                return None, f"unsafe non-regular entry in {mod_name}"
            if fst.st_size > MAX_HERDR_ASSET_BYTES:
                return None, f"oversized file in {mod_name}"
            found.append(fp.relative_to(root).as_posix())
            if len(found) > MAX_HERDR_FILES:
                return None, f"too many files in {mod_name}"
    return sorted(found, key=lambda rel: rel.encode("utf-8")), ""


def _normalize_herdr_manifest_rel(rel: Any) -> Optional[str]:
    """Validate and normalize a manifest key relative to ~/.config/herdr-app/ (mods/..., themes/..., layouts/...)."""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        return None
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    # Backwards-compatible normalization for pre-unification mod-only keys (`steer/...` -> `mods/steer/...`).
    if parts[0] in HERDR_MOD_NAMES and len(parts) >= 2:
        return "mods/" + rel
    if parts[0] == "mods" and len(parts) >= 3 and parts[1] in HERDR_MOD_NAMES:
        return rel
    if parts[0] == "themes" and len(parts) == 2 and parts[1].endswith(".json"):
        return rel
    if parts[0] == "layouts" and len(parts) == 2 and parts[1] in HERDR_LAYOUT_FILES:
        return rel
    return None


def _has_symlink_ancestor(base: Path, rel: str) -> bool:
    cur = base
    if cur.is_symlink():
        return True
    for part in rel.split("/"):
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _herdr_manifest_path(herdr_home: Path) -> Path:
    return herdr_home.joinpath(*HERDR_MANIFEST_REL)


def _read_herdr_manifest(manifest_path: Path, *, strict_symlink: bool = True) -> Dict[str, str]:
    st = _lstat(manifest_path)
    if st is None:
        return {}
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        if strict_symlink:
            raise SetupError(f"refusing symlinked or non-regular herdr mods manifest {manifest_path}")
        return {}
    if st.st_size > MAX_HERDR_ASSET_BYTES:
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    raw_files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(raw_files, dict):
        return {}
    out: Dict[str, str] = {}
    for rel, digest in raw_files.items():
        norm = _normalize_herdr_manifest_rel(rel)
        if norm is not None and isinstance(digest, str) and SHA256_HEX_RE.fullmatch(digest):
            out[norm] = digest
    return out


def _herdr_all_mod_files(mods_root: Path) -> Tuple[Optional[List[str]], str]:
    st = _lstat(mods_root)
    if st is None or stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return None, "mods directory missing or symlinked"
    all_rels: List[str] = []
    for name in HERDR_MOD_NAMES:
        rels, err = _herdr_dir_files(mods_root, name)
        if rels is None:
            return None, err
        all_rels.extend(rels)
    return sorted(all_rels, key=lambda r: r.encode("utf-8")), ""


def herdr_mods_content_sha256(
    mods_root: Path,
    *,
    only_rels: Optional[Sequence[str]] = None,
) -> Tuple[Optional[str], str]:
    """Deterministic SHA-256 over HERDR_MOD_NAMES under mods_root; fails closed on missing/symlinked entries."""
    st = _lstat(mods_root)
    if st is None or stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return None, "mods directory missing or symlinked"
    if only_rels is None:
        rels, err = _herdr_all_mod_files(mods_root)
        if rels is None:
            return None, err
    else:
        for name in HERDR_MOD_NAMES:
            mst = _lstat(mods_root / name)
            if mst is None:
                return None, f"missing {name}"
            if stat.S_ISLNK(mst.st_mode) or not stat.S_ISDIR(mst.st_mode):
                return None, f"{name} is not a real directory"
        rels = sorted(only_rels, key=lambda r: r.encode("utf-8"))
    lines: List[str] = []
    for rel in rels:
        if _has_symlink_ancestor(mods_root, rel):
            return None, f"symlinked path {rel}"
        digest = _regular_file_sha256(mods_root / rel, cap=MAX_HERDR_ASSET_BYTES)
        if digest is None:
            return None, f"missing or unreadable {rel}"
        lines.append(f"{digest}  {rel}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest(), ""


def _find_stale_installer_files(
    mods_dir: Path,
    want_rels: Sequence[str],
    manifest_files: Dict[str, str],
) -> List[str]:
    """Return manifest-owned mod files removed upstream whose on-disk SHA-256 still matches the installer manifest."""
    want_set = set(want_rels)
    stale: List[str] = []
    for old_app_rel in sorted(manifest_files):
        if not old_app_rel.startswith("mods/"):
            continue
        old_rel = old_app_rel[len("mods/"):]
        if old_rel in want_set:
            continue
        if _has_symlink_ancestor(mods_dir, old_rel):
            continue
        fp = mods_dir / old_rel
        disk_sha = _regular_file_sha256(fp, cap=MAX_HERDR_ASSET_BYTES)
        if disk_sha is not None and disk_sha == manifest_files[old_app_rel]:
            stale.append(old_rel)
    return stale


def _read_regular_bytes(path: Path, cap: int = MAX_HERDR_ASSET_BYTES) -> bytes:
    st = _lstat(path)
    if st is None or stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise SetupError(f"refusing missing or non-regular source file {path}")
    if st.st_size > cap:
        raise SetupError(f"refusing oversized source file {path}")
    return path.read_bytes()


def _sync_regular_file(src: Path, dst: Path) -> str:
    """Copy src -> dst atomically if changed; refuses symlinks on either side. Returns created/updated/kept."""
    data = _read_regular_bytes(src)
    st = _lstat(dst)
    if st is not None:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise SetupError(f"refusing symlinked or non-regular destination {dst}")
        if dst.read_bytes() == data:
            return "kept"
        write_bytes_atomic(dst, data, 0o644)
        return "updated"
    write_bytes_atomic(dst, data, 0o644)
    return "created"


def _check_existing_dir_chain(base: Path, rel_parts: Sequence[str]) -> Path:
    """Verify any already-existing segments of base/<rel_parts> are real directories (never symlinks) without creating them."""
    cur = base
    if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
        raise SetupError(f"refusing symlinked or non-directory path {cur}")
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise SetupError(f"refusing symlinked directory {cur}")
        if cur.exists() and not cur.is_dir():
            raise SetupError(f"refusing non-directory path {cur}")
    return cur


def install_herdr_mods(env: Env) -> List[Dict[str, str]]:
    """Idempotently install repo herdr/steer mods, themes and layouts into ~/.config/herdr-app/."""
    src_root = env.paths.repo_dir / "herdr" / "steer"
    src_mods = src_root / "mods"
    src_themes = src_root / "themes"
    src_layouts = src_root / "layouts"
    want_sha, want_err = herdr_mods_content_sha256(src_mods)
    if want_sha is None:
        raise SetupError(f"herdr/steer mods missing or unreadable in repo ({want_err})")
    if not src_themes.is_dir() or src_themes.is_symlink():
        raise SetupError("herdr/steer/themes missing or symlinked in repo")
    if not src_layouts.is_dir() or src_layouts.is_symlink():
        raise SetupError("herdr/steer/layouts missing or symlinked in repo")
    theme_files = sorted(
        (p for p in src_themes.iterdir() if p.name.endswith(".json")),
        key=lambda p: p.name,
    )
    if not theme_files:
        raise SetupError("no theme JSON files found in herdr/steer/themes")

    # Unified preflight validation & collision scan across mods, themes, and layouts BEFORE any disk mutation.
    herdr_home_probe = _check_existing_dir_chain(env.paths.home, (".config", "herdr-app"))
    dst_mods_probe = _check_existing_dir_chain(herdr_home_probe, ("mods",))
    _check_existing_dir_chain(herdr_home_probe, ("themes",))
    _check_existing_dir_chain(herdr_home_probe, ("layouts",))
    manifest_dir_probe = _check_existing_dir_chain(herdr_home_probe, HERDR_MANIFEST_REL[:-1])
    manifest_path_probe = manifest_dir_probe / HERDR_MANIFEST_REL[-1]
    prior_manifest = _read_herdr_manifest(manifest_path_probe, strict_symlink=True)

    mod_rels: Dict[str, List[str]] = {}
    all_targets: List[Tuple[str, Path]] = []
    for mod_name in HERDR_MOD_NAMES:
        rels, err = _herdr_dir_files(src_mods, mod_name)
        if rels is None:
            raise SetupError(f"herdr/steer/mods/{mod_name} unreadable ({err})")
        mod_rels[mod_name] = rels
        _check_existing_dir_chain(dst_mods_probe, (mod_name,))
        for rel in rels:
            all_targets.append((f"mods/{rel}", src_mods / rel))
    for src in theme_files:
        all_targets.append((f"themes/{src.name}", src))
    for fname in HERDR_LAYOUT_FILES:
        all_targets.append((f"layouts/{fname}", src_layouts / fname))

    src_hashes: Dict[str, str] = {}
    collisions: List[str] = []
    unowned_identical: set = set()
    for app_rel, src_file in all_targets:
        digest = _regular_file_sha256(src_file, cap=MAX_HERDR_ASSET_BYTES)
        if digest is None:
            raise SetupError(f"herdr/steer/{app_rel} unreadable or symlinked")
        src_hashes[app_rel] = digest
        dst_file = herdr_home_probe / app_rel
        if _has_symlink_ancestor(herdr_home_probe, app_rel):
            raise SetupError(f"refusing symlinked path {dst_file}")
        fst = _lstat(dst_file)
        if fst is None:
            continue
        if stat.S_ISLNK(fst.st_mode) or not stat.S_ISREG(fst.st_mode):
            raise SetupError(f"refusing symlinked or non-regular destination {dst_file}")
        if app_rel not in prior_manifest:
            disk_sha = _regular_file_sha256(dst_file, cap=MAX_HERDR_ASSET_BYTES)
            if disk_sha != digest:
                collisions.append(app_rel)
            else:
                unowned_identical.add(app_rel)

    if collisions:
        raise SetupError(
            f"refusing to overwrite unowned file(s) in {env.paths.show(herdr_home_probe)}: "
            f"{', '.join(collisions)}; back up or remove them before rerunning steer init --herdr-mods"
        )

    herdr_home = _ensure_safe_dir(env.paths.home, (".config", "herdr-app"))
    dst_mods = _ensure_safe_dir(herdr_home, ("mods",))
    dst_themes = _ensure_safe_dir(herdr_home, ("themes",))
    dst_layouts = _ensure_safe_dir(herdr_home, ("layouts",))
    manifest_dir = _ensure_safe_dir(herdr_home, HERDR_MANIFEST_REL[:-1], mode=0o700)
    manifest_path = manifest_dir / HERDR_MANIFEST_REL[-1]

    steps: List[Dict[str, str]] = []
    new_manifest_files: Dict[str, str] = {}

    def _prune_owned(prefix: str, want_app_rels: set, stop_dir: Path) -> int:
        pruned = 0
        for old_app_rel in sorted(r for r in prior_manifest if r.startswith(prefix) and r not in want_app_rels):
            if _has_symlink_ancestor(herdr_home, old_app_rel):
                continue
            fp = herdr_home / old_app_rel
            disk_sha = _regular_file_sha256(fp, cap=MAX_HERDR_ASSET_BYTES)
            if disk_sha is None or disk_sha != prior_manifest[old_app_rel]:
                continue
            fp.unlink()
            pruned += 1
            parent = fp.parent
            while parent != stop_dir:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
        return pruned

    for mod_name in HERDR_MOD_NAMES:
        rels = mod_rels[mod_name]
        existed = (dst_mods / mod_name).exists()
        dst_mod_dir = _ensure_safe_dir(dst_mods, (mod_name,))
        want_app_mod = {f"mods/{rel}" for rel in rels}
        changed = 0
        for rel in rels:
            app_rel = f"mods/{rel}"
            # Pre-existing identical unowned files are kept untouched and never claimed in the installer manifest.
            if app_rel in unowned_identical:
                continue
            sub = Path(rel).relative_to(mod_name)
            if sub.parent != Path("."):
                _ensure_safe_dir(dst_mod_dir, sub.parent.parts)
            status = _sync_regular_file(src_mods / rel, dst_mod_dir / sub)
            new_manifest_files[app_rel] = src_hashes[app_rel]
            if status != "kept":
                changed += 1
        changed += _prune_owned(f"mods/{mod_name}/", want_app_mod, dst_mod_dir)
        action = "kept" if changed == 0 else ("updated" if existed else "created")
        steps.append({
            "id": f"herdr.{mod_name}",
            "action": action,
            "detail": f"{env.paths.show(dst_mod_dir)} ({len(rels)} files)",
        })

    theme_changed = 0
    theme_created = 0
    want_app_themes = {f"themes/{src.name}" for src in theme_files}
    for src in theme_files:
        app_rel = f"themes/{src.name}"
        if app_rel in unowned_identical:
            continue
        st = _sync_regular_file(src, dst_themes / src.name)
        new_manifest_files[app_rel] = src_hashes[app_rel]
        if st == "created":
            theme_created += 1
            theme_changed += 1
        elif st == "updated":
            theme_changed += 1
    theme_changed += _prune_owned("themes/", want_app_themes, dst_themes)
    theme_action = "kept" if theme_changed == 0 else ("created" if theme_created == len(theme_files) else "updated")
    steps.append({
        "id": "herdr.themes",
        "action": theme_action,
        "detail": f"{env.paths.show(dst_themes)} ({len(theme_files)} themes)",
    })

    layout_changed = 0
    layout_created = 0
    want_app_layouts = {f"layouts/{fname}" for fname in HERDR_LAYOUT_FILES}
    for fname in HERDR_LAYOUT_FILES:
        app_rel = f"layouts/{fname}"
        if app_rel in unowned_identical:
            continue
        st = _sync_regular_file(src_layouts / fname, dst_layouts / fname)
        new_manifest_files[app_rel] = src_hashes[app_rel]
        if st == "created":
            layout_created += 1
            layout_changed += 1
        elif st == "updated":
            layout_changed += 1
    layout_changed += _prune_owned("layouts/", want_app_layouts, dst_layouts)
    layout_action = "kept" if layout_changed == 0 else ("created" if layout_created == len(HERDR_LAYOUT_FILES) else "updated")
    steps.append({
        "id": "herdr.layouts",
        "action": layout_action,
        "detail": f"{env.paths.show(dst_layouts)} ({', '.join(HERDR_LAYOUT_FILES)})",
    })

    write_text_atomic(
        manifest_path,
        json.dumps({"schema": HERDR_MANIFEST_SCHEMA, "files": new_manifest_files}, indent=2, sort_keys=True) + "\n",
        0o600,
    )

    if env.which("herdr-app"):
        for mod_name in HERDR_MOD_NAMES:
            rc, _ = env.run_quiet(["herdr-app", "check", str(dst_mods / mod_name)], timeout=60)
            if rc != 0:
                raise SetupError(f"herdr-app check {mod_name} failed (exit {rc})")
        steps.append({
            "id": "herdr.check",
            "action": "passed",
            "detail": f"herdr-app check passed ({', '.join(HERDR_MOD_NAMES)})",
        })
    return steps


def copy_token_to_clipboard(env: Env) -> Dict[str, str]:
    """Pipe the token into the OS clipboard (pbcopy / wl-copy / xclip). Prints only the byte count."""
    tok = read_token_safe(env.paths.token, env.uid)
    for tool, argv in (("pbcopy", ["pbcopy"]), ("wl-copy", ["wl-copy"]), ("xclip", ["xclip", "-selection", "clipboard"])):
        if env.which(tool):
            try:
                proc = env.run(argv, input=tok, text=True, capture_output=True, timeout=10, shell=False)
            except (OSError, subprocess.SubprocessError):
                continue
            if getattr(proc, "returncode", 1) == 0:
                return {"id": "token.copy", "action": "copied", "detail": f"{len(tok)} bytes copied with {tool}; paste it on the phone, then copy something else"}
    raise SetupError("no clipboard tool found (pbcopy, wl-copy or xclip); open the token file yourself on this machine")


# ---- steer doctor: phases ----


def phase_preflight(env: Env) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if env.system == "Darwin":
        # Replies reach local agents here too (libproc proves the process). Only the Linux /proc and /sys readers
        # degrade: Host pressure sees load and disk alone, and hc.recovery cannot inspect terminals after a reboot.
        out.append(check("os", "pass", "Darwin: replies reach local agents; Host memory pressure and reboot "
                                       "recovery checks need Linux. Great to try today; an always-on Linux box "
                                       "keeps agents up while this Mac sleeps (references/topology.md)"))
    elif env.system == "Linux":
        out.append(check("os", "pass", env.system))
    else:
        out.append(check("os", "fail", f"{env.system} is not supported", "run Steer on Linux or macOS (WSL2 counts as Linux)"))
    ver = ".".join(str(x) for x in env.py_version)
    if tuple(env.py_version[:2]) >= MIN_PYTHON:
        out.append(check("py.version", "pass", f"Python {ver}"))
    else:
        out.append(check("py.version", "fail", f"Python {ver}", f"install Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+"))
    if env.find_spec("cryptography") is not None:
        out.append(check("py.cryptography", "pass", "installed (web push enabled)"))
    else:
        out.append(check(
            "py.cryptography", "fail",
            "missing: the server runs but phone push notifications stay off",
            "python3 -m pip install --user cryptography",
        ))
    if env.which("hc"):
        out.append(check("hc", "pass", "Herdr (hc) found"))
    else:
        out.append(check(
            "hc", "fail",
            "Herdr (hc) not found: Steer requires it to deliver your replies to agents",
            "install Herdr (hc) and put it on PATH, then rerun steer doctor --phase preflight",
        ))
    if env.which("tailscale"):
        out.append(check("tailscale", "pass", "found"))
    else:
        out.append(check("tailscale", "warn", "not found", "install Tailscale for the default phone path, or plan Caddy/nginx TLS (references/expose.md)"))
    chrome = next((b for b in ("google-chrome", "chromium", "chromium-browser", "google-chrome-stable") if env.which(b)), None)
    if chrome or (env.system == "Darwin" and Path("/Applications/Google Chrome.app").exists()):
        out.append(check("chrome", "pass", "found (steer visual render works)"))
    else:
        out.append(check("chrome", "warn", "not found: steer visual render is off", "optional: install Chrome or Chromium"))
    if env.which("herdr-app"):
        out.append(check("herdr-app", "pass", "Herdr Desktop found"))
    else:
        out.append(check("herdr-app", "warn", "Herdr Desktop not found (optional Mission Control)", "optional: see references/herdr.md"))
    return out


def _mode_owner_check(cid: str, p: Path, env: Env, *, want_dir: bool, fix: str) -> Tuple[Dict[str, str], Optional[os.stat_result]]:
    st = _lstat(p)
    show = env.paths.show(p)
    if st is None:
        return check(cid, "fail", f"{show} missing", fix), None
    if stat.S_ISLNK(st.st_mode):
        return check(cid, "fail", f"{show} is a symlink", f"replace the symlink with a real {'dir' if want_dir else 'file'}"), None
    if want_dir and not stat.S_ISDIR(st.st_mode):
        return check(cid, "fail", f"{show} is not a directory", fix), None
    if not want_dir and not stat.S_ISREG(st.st_mode):
        return check(cid, "fail", f"{show} is not a regular file", fix), None
    mode = stat.S_IMODE(st.st_mode)
    if st.st_uid != env.uid:
        return check(cid, "fail", f"{show} owned by uid {st.st_uid}, not you", f"chown it back to your user"), None
    if mode & 0o077:
        want = "0700" if want_dir else "0600"
        return check(cid, "fail", f"{show} mode {mode:04o} (want {want})", f"chmod {want[1:]} {show}"), None
    return check(cid, "pass", f"{show} mode {mode:04o}, owned by you"), st


def load_config_for_doctor(env: Env) -> Tuple[Optional[Dict[str, Any]], str]:
    try:
        return steer_config.load_steer_config(config_path=env.paths.config), ""
    except FileNotFoundError:
        return None, "missing"
    except ValueError as exc:
        return None, str(exc)


RESCUER_FIXES = {
    "missing": "start an idle agent in an hc terminal with exactly this name (hc ls), or steer recovery set <idle hc terminal>",
    "state": "let it finish or restart it so hc shows it idle, or steer recovery set <idle hc terminal>",
    "quota": "sign that app in or wait for its quota, or add a rescuer on another app",
    "root": ("only if this is your real install of that agent: add the narrow folder that holds it "
             "(readlink -f /proc/<pid>/exe) to runtime.local_app_roots.<app>; "
             "it must be root's or yours and not group- or world-writable"),
    "verify": ("fix what the reason names (the terminal's foreground agent, or its binary's name, owner or mode); "
               "do not widen runtime.local_app_roots for it"),
}


def check_recovery(cfg: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
    """PASS only for a readable config whose rescuers include one verified healthy now; everything else warns.
    Each configured rescuer that is not healthy gets its own row with the reason and a fix, as hc.<id> does."""
    if cfg is None:
        return [check("agents.recovery", "warn", "unverified: the config could not be read", "fix the config check above, then rerun")]
    if not (cfg.get("runtime") or {}).get("rescuers"):
        return [check("agents.recovery", "warn", "no recovery agent; Blocked agents can only alert you",
                      "steer recovery set <idle hc terminal> (recommended), or keep alerts only")]
    import steer_guards
    try:
        configured, healthy, problems = steer_guards.rescuer_report(cfg)
    except (OSError, ValueError):
        return [check("agents.recovery", "warn", "unverified: recovery agent health unavailable", "check hc ls, then rerun")]
    detail = f"{configured} configured, {healthy} healthy"
    rows = [check(f"agents.recovery.{name}", "warn", reason, RESCUER_FIXES[kind])
            for name, (kind, reason) in problems.items()]
    if not healthy:
        return [check("agents.recovery", "warn", detail, "see the agents.recovery.<name> rows below"), *rows]
    return [check("agents.recovery", "pass", detail), *rows]


def phase_core(env: Env, *, expect: Optional[Sequence[str]] = None) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    paths = env.paths
    c, _ = _mode_owner_check("state.dir", paths.state_dir, env, want_dir=True, fix="steer init")
    out.append(c)

    c, cst = _mode_owner_check("config", paths.config, env, want_dir=False, fix="steer init")
    cfg: Optional[Dict[str, Any]] = None
    if cst is not None:
        cfg, err = load_config_for_doctor(env)
        if cfg is None:
            c = check("config", "fail", f"invalid config: {err}", f"fix {paths.show(paths.config)} (schema steer-config.v1)")
        else:
            rt = cfg.get("runtime") or {}
            multi = [k for k in ("snapshot_dir", "gate_policy_path") if str(rt.get(k) or "").startswith(("/run/", "/etc/"))]
            if not rt.get("single_user"):
                c = check(
                    "config", "warn",
                    "valid, but runtime is multi-user (replies to non-primary workspaces need a platform gate)",
                    'set "runtime": {"single_user": true, ...} as written by steer init, unless you run one OS user per workspace',
                )
            elif multi:
                c = check("config", "warn", f"single-user, but runtime still points at shared paths ({', '.join(multi)})",
                          "point snapshot_dir and gate_policy_path inside your state dir (see steer init)")
    out.append(c)

    out.extend(check_recovery(cfg))

    tc, tst = _mode_owner_check("token", paths.token, env, want_dir=False, fix="steer init")
    if tst is not None:
        size = tst.st_size
        wt = inside_git_worktree(paths.token)
        if wt is not None:
            tc = check("token", "fail", "token file sits inside a git worktree", "move the state dir outside every repo and rerun steer init")
        elif size < MIN_TOKEN_BYTES:
            tc = check("token", "fail", f"token is {size} bytes (want >= {MIN_TOKEN_BYTES})", f"rm {paths.show(paths.token)} && steer init")
        else:
            tc = check("token", "pass", f"0600, owned by you, {size} bytes, outside any git worktree")
    out.append(tc)
    out.append(check_config_secrets(env))

    found = shutil.which("steer", path=env.path_env) if env.path_env is not None else env.which("steer")
    if found:
        out.append(check("steer.path", "pass", f"steer on PATH ({env.paths.show(Path(found))})"))
    else:
        link = paths.bin_dir / "steer"
        if link.exists():
            out.append(check("steer.path", "warn", f"{paths.show(link)} exists but that dir is not on PATH",
                             f'add  export PATH="$HOME/.local/bin:$PATH"  to your shell profile'))
        else:
            out.append(check("steer.path", "fail", "steer is not on PATH", "steer init (links ~/.local/bin/steer)"))

    if cfg is not None:
        ws = cfg["workspaces"]
        names = ", ".join(f"{w['id']}→{w['orchestrator']}" for w in ws)
        out.append(check("workspaces", "pass", f"{len(ws)}: {names}"))
    else:
        out.append(check("workspaces", "fail", "no readable config", "steer init --workspace id:Label:orchestrator"))
    sync = check_skills_sync(env)
    if sync is not None:
        out.append(sync)
    release = check_shared_release(env)
    if release is not None:
        out.append(release)
    out.extend(check_optional_readiness(env, cfg or {}, expect=expect))
    return out


def _skill_sha256(p: Path) -> Optional[str]:
    try:
        if not p.is_file() or p.stat().st_size > MAX_SKILL_BYTES:
            return None
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def _installed_skill_dir(env: Env, name: str) -> Path:
    """The installed copy of a skill. A symlink is followed only when it lands exactly on that skill's own folder inside
    the shared release (check_shared_release verifies its content); any other link stays one, which reads as missing."""
    installed = env.paths.home / ".agents/skills" / name
    if installed.is_symlink():
        try:
            target = installed.resolve(strict=True)
            if target == env.shared_release_dir.resolve(strict=True) / "skills" / name:
                return target
        except (OSError, RuntimeError):  # Python 3.11/3.12 raise RuntimeError on a symlink loop
            pass
    return installed


def check_skills_sync(env: Env) -> Optional[Dict[str, str]]:
    """Compare every bundled skill and its references with installed agent copies."""
    canon_dir = env.paths.repo_dir / "skills"
    installed_dir = env.paths.home / ".agents/skills"
    if not canon_dir.is_dir():
        return None  # No bundled skill sources available.
    drift: List[str] = []
    matched: List[str] = []
    for name in sorted(p.name for p in canon_dir.iterdir() if (p / "SKILL.md").is_file()):
        want = _skill_tree_sha256(canon_dir / name)
        if want is None:
            continue
        have = _skill_tree_sha256(_installed_skill_dir(env, name))
        if have is None:
            drift.append(f"{name} missing")
        elif have != want:
            drift.append(f"{name} stale (sha256 {have[:12]} != canonical {want[:12]})")
        else:
            matched.append(name)
    if drift:
        return check(
            "skills.sync", "warn",
            "agent skills out of date: " + "; ".join(drift),
            f"sync the complete skill directories from {env.paths.show(canon_dir)} into {env.paths.show(installed_dir)}",
        )
    if not matched:
        return None
    return check("skills.sync", "pass", f"{', '.join(matched)} match the canonical skills")


def _regular_file_sha256(p: Path, cap: int = MAX_RELEASE_FILE_BYTES) -> Optional[str]:
    """sha256 of a regular, non-symlink file no larger than cap, else None (read-only, never follows links)."""
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
            return None
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def _release_files(root: Path) -> Optional[List[str]]:
    """Regular files under the shared-release content roots, as sorted POSIX paths (`find -type f | LC_ALL=C sort`)."""
    found: List[str] = []
    folders = 0
    for name in SHARED_RELEASE_CONTENT_ROOTS:
        p = root / name
        if p.is_symlink():
            continue
        if p.is_file():
            found.append(name)
        elif p.is_dir():
            for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
                # Folders count against the same bound as files, so a tree of empty folders ends the walk too.
                folders += 1
                if folders > MAX_RELEASE_FILES:
                    return None
                dirnames.sort()
                for fn in filenames:
                    fp = Path(dirpath) / fn
                    if fp.is_file() and not fp.is_symlink():
                        found.append(fp.relative_to(root).as_posix())
                if len(found) > MAX_RELEASE_FILES:
                    return None
    return sorted(found, key=lambda rel: rel.encode("utf-8"))


def shared_release_content_sha256(root: Path) -> Optional[str]:
    """Recompute a shared release's CONTENT-SHA256 exactly as the publisher writes it (None if unreadable)."""
    rels = _release_files(root)
    if rels is None:
        return None
    lines: List[str] = []
    for rel in rels:
        digest = _regular_file_sha256(root / rel)
        if digest is None:
            return None
        lines.append(f"{digest}  {rel}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def _read_marker(p: Path) -> str:
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 256:
            return ""
        val = p.read_text(encoding="utf-8").strip().lower()
    except (OSError, UnicodeDecodeError):
        return ""
    return val if re.fullmatch(r"[0-9a-f]{40,64}", val) else ""


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def check_shared_release(env: Env) -> Optional[Dict[str, str]]:
    """Read-only drift check of the multi-UID shared release against the Steer running here.

    Skipped (None) when the shared release dir does not exist (single-user installs). Otherwise compares the release's
    VERSION / CONTENT-SHA256 markers with its files, and its CLI modules and skills with this install's copies, so a
    stale agent bundle shows up in `steer doctor` instead of in a confused agent.
    """
    shared = env.shared_release_dir
    if not shared.is_dir():
        return None
    shown = env.paths.show(shared)
    fix = "republish the shared release from this Steer version (bundle, then the printed root apply line)"
    version = _read_marker(shared / "VERSION")
    content = _read_marker(shared / "CONTENT-SHA256")
    if not version or not content:
        missing = [n for n, v in (("VERSION", version), ("CONTENT-SHA256", content)) if not v]
        return check("shared.release", "warn", f"{shown} has no valid {' / '.join(missing)} marker", fix)
    label = f"shared release {version[:12]} (content {content[:12]})"
    actual = shared_release_content_sha256(shared)
    if actual != content:
        return check(
            "shared.release", "warn",
            f"{label}: files do not match its CONTENT-SHA256 (now {actual[:12] if actual else 'unreadable'})",
            fix,
        )
    if _same_dir(env.paths.repo_dir, shared):
        return check("shared.release", "pass", f"{label}: this steer runs from the shared release")
    drift: List[str] = []
    compared = 0
    for name in SHARED_RELEASE_CLI_FILES:
        mine = _regular_file_sha256(env.paths.repo_dir / name)
        if mine is None:
            continue
        compared += 1
        theirs = _regular_file_sha256(shared / name)
        if theirs is None:
            drift.append(f"{name} missing")
        elif theirs != mine:
            drift.append(f"{name} differs")
    for skill in SHARED_RELEASE_SKILLS:
        theirs_path = shared / "skills" / skill / "SKILL.md"
        mine_path = env.paths.repo_dir / "skills" / skill / "SKILL.md"
        if not mine_path.is_file():
            mine_path = env.paths.home / ".agents/skills" / skill / "SKILL.md"
        if not mine_path.is_file() or _same_dir(mine_path, theirs_path):
            continue
        mine = _regular_file_sha256(mine_path, MAX_SKILL_BYTES) if not mine_path.is_symlink() else _skill_sha256(mine_path)
        if mine is None:
            continue
        compared += 1
        theirs = _regular_file_sha256(theirs_path, MAX_SKILL_BYTES)
        if theirs is None:
            drift.append(f"skills/{skill} missing")
        elif theirs != mine:
            drift.append(f"skills/{skill} stale")
    if drift:
        return check("shared.release", "warn", f"{label} has drifted from this install: " + ", ".join(drift), fix)
    if not compared:
        return check("shared.release", "pass", f"{label}: markers match its files (no local copy to compare)")
    return check("shared.release", "pass", f"{label} matches this install ({compared} files compared)")


def _parse_proc_net(text: str, v6: bool, port: int) -> Tuple[List[str], bool]:
    """Local addresses LISTENing on port from /proc/net/tcp{,6}, and whether every row could be read."""
    addrs: List[str] = []
    lines = text.splitlines()
    complete = bool(lines)  # the kernel always writes a header line
    local_re = re.compile(r"([0-9A-Fa-f]{%d}):([0-9A-Fa-f]{4})" % (32 if v6 else 8))
    for line in lines[1:]:
        parts = line.split()
        local = local_re.fullmatch(parts[1]) if len(parts) >= 4 else None
        if local is None or not re.fullmatch(r"[0-9A-Fa-f]{2}", parts[3]):
            complete = False
            continue
        hexaddr, hexport = local.groups()
        if parts[3].upper() != "0A" or int(hexport, 16) != port:
            continue
        if not v6:
            b = bytes.fromhex(hexaddr)[::-1]
            addrs.append(".".join(str(x) for x in b))
        else:
            raw = bytes.fromhex(hexaddr)
            words = b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4))
            import ipaddress

            addrs.append(str(ipaddress.IPv6Address(words)))
    return addrs, complete


def listening_addresses(env: Env, port: int) -> Tuple[Optional[List[str]], List[str]]:
    """Addresses bound to port (None if they cannot be listed on this OS), and the /proc/net tables that exist but
    could not be read in full. A table that is absent (IPv6 turned off) has no listeners to miss."""
    if env.system == "Linux":
        addrs: List[str] = []
        unread: List[str] = []
        for name, v6 in (("net/tcp", False), ("net/tcp6", True)):
            try:
                text = (env.proc_root / name).read_text(encoding="utf-8", errors="replace")
            except FileNotFoundError:
                if not v6:
                    break  # no /proc/net here: list the listeners with lsof instead
                continue
            except OSError:
                unread.append(name)
                continue
            found, complete = _parse_proc_net(text, v6, port)
            addrs += found
            if not complete:
                unread.append(name)
        else:
            return addrs, unread
    if env.which("lsof"):
        rc, outp = env.run_quiet(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"])
        if rc not in (0, 1):
            return None, []
        addrs = []
        for line in outp.splitlines()[1:]:
            m = re.search(r"\s(\S+):(\d+)\s+\(LISTEN\)", line)
            if m and int(m.group(2)) == port:
                addrs.append(m.group(1).strip("[]").replace("*", "0.0.0.0"))
        return addrs, []
    return None, []


def is_loopback_addr(addr: str) -> bool:
    a = addr.lower()
    return a.startswith(LOOPBACK_V4_PREFIX) or a in ("::1", "localhost") or a.startswith("::ffff:127.")


def deck_processes(env: Env) -> List[Tuple[int, List[str], Optional[Dict[str, str]]]]:
    """(pid, argv, environ-or-None) for running deck_pwa.py servers owned by this user."""
    procs: List[Tuple[int, List[str], Optional[Dict[str, str]]]] = []
    if env.system == "Linux" and env.proc_root.is_dir():
        for d in env.proc_root.iterdir():
            if not d.name.isdigit():
                continue
            try:
                if d.stat().st_uid != env.uid:
                    continue
                argv = [a for a in (d / "cmdline").read_bytes().decode("utf-8", "replace").split("\0") if a]
            except OSError:
                continue
            if not any(a.endswith("deck_pwa.py") for a in argv):
                continue
            environ: Optional[Dict[str, str]] = None
            try:
                raw = (d / "environ").read_bytes().decode("utf-8", "replace").split("\0")
                environ = dict(kv.split("=", 1) for kv in raw if "=" in kv)
            except OSError:
                environ = None
            procs.append((int(d.name), argv, environ))
        return procs
    rc, outp = env.run_quiet(["ps", "-axww", "-o", "pid=,uid=,command="])
    if rc == 0:
        for line in outp.splitlines():
            parts = line.strip().split(None, 2)
            # Only this user's processes, as on Linux: the uid column must parse and match.
            if len(parts) == 3 and parts[0].isdigit() and parts[1] == str(env.uid) and "deck_pwa.py" in parts[2]:
                procs.append((int(parts[0]), parts[2].split(), None))
    return procs


def check_linger(env: Env) -> Optional[Dict[str, str]]:
    """Does this account's systemd manager, and so Steer's user units, start at boot and outlive a logout? Asks about
    the current account only; None without loginctl. Never prints loginctl's output or the account name."""
    if not env.which("loginctl"):
        return None
    rc, outp = env.run_quiet(["loginctl", "show-user", str(env.uid), "-p", "Linger", "--value"], timeout=5)
    linger = outp.strip() if rc == 0 else ""
    if linger == "yes":
        return check("service.linger", "pass", "linger on: user services start at boot and survive logout")
    fix = "sudo loginctl enable-linger <user>, for the account that runs Steer (docs/HOME-LAB.md)"
    if linger == "no":
        return check("service.linger", "warn", "linger off: Steer stops at logout and does not start at boot", fix)
    return check("service.linger", "warn", "linger unknown: loginctl gave no usable answer for this account", fix)


def phase_service(env: Env, port: int, target: Optional[DeckTarget] = None) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    target = target or deck_target(env, port)
    deck_unit = target.unit
    sync_timer = systemd_sync_timer(env) if env.system != "Darwin" else SYSTEMD_SYNC_TIMER
    texts = existing_service_texts(env)
    deck_file = (
        env.paths.launchd_dir / f"{LAUNCHD_DECK_LABEL}.plist" if env.system == "Darwin" else env.paths.systemd_dir / deck_unit
    )
    # A Deck running under a unit outside the user unit dir (its cgroup names it) is not "missing".
    if not os.path.isfile(deck_file) and not (target.source.startswith("pid ") and deck_unit != SYSTEMD_DECK_UNIT):
        out.append(check("service.unit", "fail", f"{env.paths.show(deck_file)} missing", "steer init --service"))
    elif env.system == "Darwin":
        rc, _ = env.run_quiet(["launchctl", "print", f"gui/{env.uid}/{LAUNCHD_DECK_LABEL}"])
        out.append(check("service.unit", "pass" if rc == 0 else "fail", "LaunchAgent loaded" if rc == 0 else "LaunchAgent not loaded",
                         service_enable_commands(env)[0]))
    else:
        rc_en, en = env.run_quiet(["systemctl", "--user", "is-enabled", deck_unit])
        rc_ac, ac = env.run_quiet(["systemctl", "--user", "is-active", deck_unit])
        rc_t, _ = env.run_quiet(["systemctl", "--user", "is-active", sync_timer])
        if rc_en == 0 and rc_ac == 0 and rc_t == 0:
            out.append(check("service.unit", "pass", f"{deck_unit} enabled + active, {sync_timer} active"))
        else:
            state = f"{deck_unit}: {en.strip() or 'unknown'}/{ac.strip() or 'unknown'}; {sync_timer} {'active' if rc_t == 0 else 'inactive'}"
            out.append(check("service.unit", "fail", state, f"systemctl --user daemon-reload && systemctl --user enable --now {deck_unit} {sync_timer}"))
        linger = check_linger(env)
        if linger is not None:
            out.append(linger)

    # argv/env hygiene: token only via --token-file
    leaks: List[str] = []
    for p, txt in texts.items():
        if TOKEN_ARGV_RE.search(txt) or "DESK_DECK_TOKEN" in txt:
            leaks.append(env.paths.show(p))
    procs = deck_processes(env)
    for pid, argv, environ in procs:
        if any(a == "--token" or a.startswith("--token=") for a in argv):
            leaks.append(f"pid {pid} argv has --token")
        if environ is not None and "DESK_DECK_TOKEN" in environ:
            leaks.append(f"pid {pid} environment has DESK_DECK_TOKEN")
    if leaks:
        out.append(check("service.argv", "fail", "token passed outside --token-file: " + "; ".join(leaks),
                         "use --token-file only (steer init --service writes this), restart the server, and rotate the token"))
    else:
        # Say exactly what was inspected: steer init's own unit files (as on 815f90f9) and the processes scanned above.
        files = ", ".join(env.paths.show(p) for p in texts) or "none of steer init's unit files present"
        envs = sum(1 for _pid, _argv, environ in procs if environ is not None)
        out.append(check("service.argv", "pass", f"no --token or DESK_DECK_TOKEN in: {files}; argv of {len(procs)} "
                         f"deck_pwa.py process(es); environment of {envs}"))

    addrs, unread = listening_addresses(env, port)
    if addrs is None:
        out.append(check("service.listen", "warn", f"cannot list listeners on port {port} here", "check the server binds 127.0.0.1 only"))
    elif unread and all(is_loopback_addr(a) for a in addrs):
        seen = f"only loopback seen ({', '.join(sorted(set(addrs)))})" if addrs else "no listener seen"
        out.append(check("service.listen", "warn", f"port {port} unverified: {seen}, but /proc/{' and /proc/'.join(unread)} "
                         "could not be read in full", f"check the server binds 127.0.0.1 only: ss -Hltn 'sport = :{port}'"))
    elif not addrs:
        out.append(check("service.listen", "fail", f"nothing listening on port {port}", "start the service (see service.unit)"))
    elif all(is_loopback_addr(a) for a in addrs):
        out.append(check("service.listen", "pass", f"port {port} on loopback only ({', '.join(sorted(set(addrs)))})"))
    else:
        bad = sorted({a for a in addrs if not is_loopback_addr(a)})
        out.append(check("service.listen", "fail", f"port {port} also listens on {', '.join(bad)}",
                         "run the server with --host 127.0.0.1 only; expose it through Tailscale Serve, Caddy or nginx"))

    host = target.host if target.host and target.port == port else "127.0.0.1"
    base = _deck_url(host, port)
    st_noauth, err = env.http_status(base, None)
    if st_noauth == 401:
        out.append(check("service.auth", "pass", "GET /api/state without token -> 401"))
    elif st_noauth == 0:
        out.append(check("service.auth", "fail", f"server unreachable on {host}:{port} ({err})", "start the service (see service.unit)"))
    else:
        out.append(check("service.auth", "fail", f"GET /api/state without token -> {st_noauth} (want 401)",
                         "the server must run with --token-file; demo mode is for trying Steer only"))
    # Doctor never sends the token: it checks the token file the Deck uses is private, and leaves authenticated
    # connectivity unverified (by design) rather than trust that the listener it would reach is the Deck.
    token_file = target.token_file or env.paths.token
    origin = f"{target.source}'s --token-file" if target.token_file and target.source.startswith("pid ") else (
        "steer.service" if target.token_file else "steer init's default")
    ok, finding = token_file_privacy(token_file, env.uid)
    if ok:
        out.append(check("service.token", "pass", f"{env.paths.show(token_file)} ({origin}) {finding}; "
                         "authenticated connectivity unverified (by design: doctor never sends the token)"))
    else:
        out.append(check("service.token", "fail", f"{env.paths.show(token_file)} ({origin}) {finding}", "steer init"))
    return out


def tailscale_serve_status(env: Env) -> Optional[Dict[str, Any]]:
    rc, outp = env.run_quiet(["tailscale", "serve", "status", "--json"])
    if rc != 0 or not (outp or "").strip():
        return None
    try:
        data = json.loads(outp)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    allow_funnel = data.get("AllowFunnel")
    if allow_funnel is not None:
        if not isinstance(allow_funnel, dict) or not all(isinstance(v, bool) for v in allow_funnel.values()):
            return None
    web = data.get("Web")
    if web is not None:
        if not isinstance(web, dict):
            return None
        for cfg in web.values():
            if cfg is not None and not isinstance(cfg, dict):
                return None
            if isinstance(cfg, dict):
                handlers = cfg.get("Handlers")
                if handlers is not None and not isinstance(handlers, dict):
                    return None
    return data


def tailscale_url_for_port(serve: Dict[str, Any], port: int) -> Optional[str]:
    targets = {f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"127.0.0.1:{port}", f"localhost:{port}", f"http://[::1]:{port}"}
    for hostport, cfg in (serve.get("Web") or {}).items():
        if not isinstance(cfg, dict):
            continue
        for h in (cfg.get("Handlers") or {}).values():
            if not isinstance(h, dict):
                continue
            proxy = str(h.get("Proxy") or "").rstrip("/")
            if proxy in targets:
                host, _, p = hostport.rpartition(":")
                return f"https://{host}" if p == "443" else f"https://{host}:{p}"
    return None


def phase_expose(env: Env, port: int, url: Optional[str]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    target = url
    if env.which("tailscale"):
        rc, _ = env.run_quiet(["tailscale", "status"])
        if rc != 0:
            out.append(check("tailscale.login", "human", "Tailscale is not logged in on this machine",
                             "you run: tailscale up  (browser login), then enable HTTPS certificates in the tailnet admin console"))
        else:
            out.append(check("tailscale.login", "pass", "logged in"))
        serve = tailscale_serve_status(env)
        if serve is None:
            out.append(check("tailscale.funnel", "fail", "could not verify Tailscale Serve/Funnel status (command failed, empty, or malformed JSON)",
                             "verify `tailscale serve status --json` succeeds and Funnel is off"))
            ts_url = None
        else:
            funnel_on = any(bool(v) for v in (serve.get("AllowFunnel") or {}).values())
            if funnel_on:
                out.append(check("tailscale.funnel", "fail", "Funnel is ON: Steer is reachable from the public internet",
                                 "tailscale funnel --https=443 off  (or tailscale funnel reset), then rerun"))
            else:
                out.append(check("tailscale.funnel", "pass", "Funnel off (tailnet only)"))
            ts_url = tailscale_url_for_port(serve, port)
        if ts_url and not target:
            target = ts_url
        if ts_url:
            out.append(check("tailscale.serve", "pass", f"serves {ts_url} -> 127.0.0.1:{port}"))
        elif not url:
            out.append(check("tailscale.serve", "fail", f"no Tailscale Serve route to 127.0.0.1:{port}",
                             f"tailscale serve --bg {port}  (first run may print an approval URL for the human)"))
    elif not url:
        out.append(check("expose.method", "human", "Tailscale not installed and no --url given",
                         "follow references/expose.md (Caddy or nginx TLS -> 127.0.0.1), then rerun with --url https://..."))
    if target:
        if not target.startswith("https://"):
            out.append(check("expose.https", "fail", f"{target} is not https", "expose Steer over HTTPS only"))
        else:
            st_code, err = env.http_status(target.rstrip("/") + "/api/state", None)
            if st_code == 401:
                out.append(check("expose.https", "pass", f"{target}/api/state without token -> 401"))
            elif st_code == 200:
                out.append(check("expose.https", "fail", f"{target} answers 200 without a token", "restart the server with --token-file"))
            else:
                out.append(check("expose.https", "fail", f"{target}/api/state -> {st_code or err}",
                                 "check the proxy points at 127.0.0.1 and the tailnet HTTPS certificate is enabled"))
    return out


def _db_ro(path: Path) -> Optional[sqlite3.Connection]:
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        return None


def _scalar(conn: Optional[sqlite3.Connection], sql: str, params: Tuple[Any, ...] = ()) -> Optional[int]:
    if conn is None:
        return None
    try:
        row = conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return None


def test_push(env: Env, cfg: Dict[str, Any]) -> List[Dict[str, str]]:
    import webpush
    conn = _db_ro(env.paths.db)
    try:
        if conn is None:
            return [check("push.test", "fail", "no subscription database", "enable phone notifications first")]
        subs = conn.execute("SELECT endpoint, p256dh, auth FROM push_subs").fetchall()
        if not subs:
            return [check("push.test", "human", "no active push subscriptions", "enable phone notifications first")]
        vapid = webpush.ensure_vapid_keys(env.paths.vapid)
        out = []
        for idx, sub in enumerate(subs, 1):
            try:
                status, detail = webpush.send_push(dict(sub), {"title": "Steer", "body": "Test notification from steer doctor.", "url": "/"}, vapid)
            except Exception:
                status, detail = 0, "push request failed"
            out.append(check(f"push.test.{idx}", "pass" if 200 <= status < 300 else "fail",
                             f"HTTP {status}: {webpush.safe_push_detail(detail)}", "steer doctor --phase phone"))
        return out
    except (OSError, ValueError, sqlite3.Error, webpush.PushUnavailableError):
        return [check("push.test", "fail", "push setup or subscription data unreadable", "steer doctor --phase phone")]
    finally:
        if conn is not None:
            conn.close()


def phase_phone(env: Env) -> List[Dict[str, str]]:
    try:
        import webpush
    except ModuleNotFoundError:
        return [check("phone.webpush", "warn", "webpush module not installed on this account (operator server only)",
                      "run steer doctor --phase roles on workspace accounts")]
    out: List[Dict[str, str]] = []
    cfg, _ = load_config_for_doctor(env)
    cfg_subject = cfg["mail_subject"] if cfg else ""
    vapid_present = _lstat(env.paths.vapid) is not None
    vapid_subject: Any = None
    if vapid_present and env.paths.vapid.is_file() and not env.paths.vapid.is_symlink():
        try:
            data = json.loads(env.paths.vapid.read_text())
            vapid_subject = data.get("subject") if isinstance(data, dict) else None
        except (OSError, ValueError):
            vapid_subject = None
    try:
        steer_config.validate_vapid_contact(cfg_subject)
        if vapid_present:
            if not isinstance(vapid_subject, str):
                raise ValueError("VAPID file subject missing or invalid")
            steer_config.validate_vapid_contact(vapid_subject)
            if vapid_subject != cfg_subject:
                raise ValueError("VAPID file subject out of sync with config")
        out.append(check("push.contact", "pass", "public VAPID contact configured"))
    except ValueError:
        out.append(check("push.contact", "fail", "invalid or out-of-sync VAPID contact; Apple APNs rejects mailto:steer@localhost with HTTP 403 BadJwtToken",
                         "steer init --vapid-contact mailto:ops@example.com; then steer doctor --test-push"))
    if env.find_spec("cryptography") is None:
        out.append(check("push.crypto", "fail", "cryptography missing: push is off", "python3 -m pip install --user cryptography, then restart the service"))
    if _lstat(env.paths.vapid) is None:
        out.append(check("push.vapid", "human", "push keys not created yet",
                         "on the phone: open Steer from the Home Screen icon and tap Enable notifications"))
    else:
        c, _ = _mode_owner_check("push.vapid", env.paths.vapid, env, want_dir=False, fix="chmod 600 the vapid file")
        out.append(c)
    conn = _db_ro(env.paths.db)
    try:
        subs = _scalar(conn, "SELECT COUNT(*) FROM push_subs")
        if subs:
            out.append(check("push.subscriptions", "pass", f"{subs} device(s) subscribed"))
        else:
            out.append(check("push.subscriptions", "human", "no phone subscribed to push yet",
                             "on the phone: Share -> Add to Home Screen, open Steer from that icon, tap Enable notifications, allow"))
        if conn is not None:
            try:
                failed = conn.execute("SELECT last_error, created_at FROM push_deliveries WHERE state = 'failed' ORDER BY created_at DESC LIMIT 1").fetchone()
            except sqlite3.Error:
                failed = None
            if failed:
                try:
                    stamp = dt.datetime.fromtimestamp(float(failed["created_at"]), dt.timezone.utc).isoformat()
                except (ValueError, TypeError, OverflowError, OSError):
                    stamp = "unknown time"
                out.append(check("push.last_failure", "warn", f"{stamp}: {webpush.safe_push_detail(failed['last_error'])}", "steer doctor --test-push"))
        pushed = _scalar(conn, "SELECT COUNT(*) FROM push_deliveries WHERE state IN ('pushed', 'in_app_acked')")
        if pushed:
            out.append(check("push.delivered", "pass", f"{pushed} notification(s) delivered"))
        else:
            out.append(check("push.delivered", "human", "no push delivered yet",
                             "steer doctor --test-push; confirm it arrived on the phone"))
    finally:
        if conn is not None:
            conn.close()
    return out


def check_hc_boot(env: Env) -> Optional[Dict[str, str]]:
    """Is the operator's own hc-boot.service (references/multi-user.md) set to start Herdr at boot? Reads its settings
    and last result only, which never proves a cold boot. None without systemctl."""
    if not env.which("systemctl"):
        return None
    rc, outp = env.run_quiet(["systemctl", "--user", "show", "hc-boot.service",
                              "-p", "LoadState", "-p", "UnitFileState", "-p", "Result"])
    props = dict(line.split("=", 1) for line in outp.splitlines() if "=" in line) if rc == 0 else {}
    load, enabled, result = (props.get(k, "").strip() for k in ("LoadState", "UnitFileState", "Result"))
    # LoadState first: systemd reports Result=success for a unit that does not exist.
    if not load:
        detail = "hc-boot.service could not be read"
    elif load == "not-found":
        detail = "no hc-boot.service: after a reboot nothing here starts Herdr before you open it"
    elif load != "loaded":
        detail = "hc-boot.service exists but systemd cannot load it"
    elif enabled != "enabled":  # enabled-runtime is gone after a reboot
        detail = "hc-boot.service is not enabled, so it does not run at boot"
    elif result != "success":
        detail = "hc-boot.service failed the last time it ran" if result else "hc-boot.service has no readable result"
    else:
        return check("hc.boot", "pass", "hc-boot.service enabled, no failure recorded (only a real reboot, checked "
                                        "before any hc command, proves a cold boot)")
    return check("hc.boot", "warn", detail, "ignore if your own unit starts hc; otherwise follow "
                                            "references/multi-user.md section 2 (checklist: docs/HOME-LAB.md)")


def phase_herdr(env: Env) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    client = is_remote_client(env)
    if client:
        out.append(check("herdr.client", "pass", "this computer controls a Steer that runs on another machine; replies "
                                                 "reach agents there, so none need to run here"))
    if not env.which("hc"):
        if client:
            return out + _herdr_app_checks(env)
        out.append(check("hc", "fail", "Herdr (hc) not found: replies cannot reach agents", "install Herdr (hc) and put it on PATH"))
        return out
    rc, status_out = env.run_quiet(["hc", "server", "status", "--json"])
    if rc != 0 and client:
        pass  # no agents run here, so there is no local server to miss
    elif rc != 0:
        out.append(check("hc.server", "fail", "hc server not running", "hc server start"))
    else:
        keeps_after_logout: Optional[bool] = None
        linger_user = ""
        try:
            st_obj = json.loads(status_out)
            if isinstance(st_obj, dict):
                raw_keep = st_obj.get("keeps_running_after_logout")
                if isinstance(raw_keep, bool):
                    keeps_after_logout = raw_keep
                raw_user = st_obj.get("logout_linger_user")
                if isinstance(raw_user, str) and re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", raw_user):
                    linger_user = raw_user
        except (TypeError, ValueError):
            pass
        if keeps_after_logout is False:
            target = linger_user or "<user>"
            out.append(check("hc.server", "warn",
                             "hc server running, but Herdr reports it stops after logout (keeps_running_after_logout=false)",
                             f"enable linger if you want agents to survive logout: sudo loginctl enable-linger {target}"))
        elif keeps_after_logout is True:
            out.append(check("hc.server", "pass", "hc server running (survives logout; cold-boot startup is managed by the host)"))
        else:
            out.append(check("hc.server", "warn",
                             "hc server running, but whether it survives logout could not be confirmed",
                             "update hc, then check keeps_running_after_logout in hc server status --json"))
    if env.system == "Linux" and not client:
        boot = check_hc_boot(env)
        if boot is not None:
            out.append(boot)
    cfg, err = load_config_for_doctor(env)
    if client:
        pass  # every workspace's orchestrator lives on the machine that serves Steer; its own doctor checks them
    elif cfg is None:
        out.append(check("hc.orchestrators", "fail", f"no readable config ({err})", "steer init"))
    else:
        import hc_transport
        transport = _doctor_transport(env, cfg, hc_bin=env.which("hc"))
        local_fix = ("check runtime.local_apps, runtime.local_app_roots and the terminal foreground agent"
                     if transport.verify_local_exe else
                     "check runtime.local_apps and the terminal foreground agent (a shell is never one)")
        for ws in cfg["workspaces"]:
            name = ws["orchestrator"]
            if transport._routes_local(ws["id"]):
                try:
                    proc = env.run([transport.hc_bin, "get", name, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15, env=hc_transport._clean_hc_env())
                    term = json.loads(proc.stdout) if proc.returncode == 0 else None
                    binding, reason = transport._verify_local_term(name, term, oldest_age_sec=0, require_ready=False) if term is not None else (None, ("error", "hc get failed or terminal not found"))
                except (OSError, subprocess.SubprocessError, ValueError):
                    binding, reason = None, ("error", "hc get failed or invalid JSON")
                if binding is not None:
                    agent_state = binding[6]
                    if agent_state in ("idle", "done"):
                        out.append(check(f"hc.{ws['id']}", "pass", "local agent verified"))
                    elif agent_state == "working":
                        out.append(check(f"hc.{ws['id']}", "pass", "local agent verified (working)"))
                    else:
                        detail = f"agent is {agent_state}" if agent_state in ("blocked", "error", "offline") else f"agent state={agent_state}"
                        out.append(check(f"hc.{ws['id']}", "fail", detail, local_fix))
                else:
                    out.append(check(f"hc.{ws['id']}", "fail", reason[1], local_fix))
            else:
                # An isolated workspace is reached only through its business gate: a local terminal that merely
                # shares the name proves nothing about it.
                try:
                    probe = transport.probe(ws["id"], name)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    probe = None
                    why = f"gate probe failed ({type(exc).__name__})"
                if probe is not None and probe.reachable and probe.identity is not None and probe.state in ROUTE_LIVE_STATES:
                    out.append(check(f"hc.{ws['id']}", "pass", f"{name} verified through its business gate (state={probe.state})"))
                else:
                    if probe is not None:
                        why = (f"state={probe.state}; " if probe.state else "") + (probe.detail or probe.status)
                    out.append(check(f"hc.{ws['id']}", "warn", f"{name} not verified through its business gate: {why}"[:300],
                                     f"start that workspace's orchestrator with exactly this hc name in its own account: {name}, and check its gate (replies queue until it exists)"))
    out.append(check_herdr_core_skill(env, cfg))
    if env.system == "Linux":
        import herdr_recovery
        rows = herdr_recovery.doctor_checks(env)
        # Without a local server a client has no terminal list to read; a hook problem still shows.
        out.extend(r for r in rows if not (client and rc != 0 and r["id"] == "hc.recovery"))
    else:
        # The reboot-recovery hook finds the agent's terminal through Linux /proc: nothing to install or check here.
        out.append(check("herdr.recovery", "pass", f"not used on {env.system}: the reboot-recovery hook is Linux-only; "
                                                   "hc keep restores the terminal, and the agent resumes only if it "
                                                   "recorded how"))
    return out + _herdr_app_checks(env)


def _herdr_app_checks(env: Env) -> List[Dict[str, str]]:
    """Herdr Desktop's Steer mods against this checkout; nothing when the app is not installed."""
    out: List[Dict[str, str]] = []
    if env.which("herdr-app"):
        mods_dir = env.paths.home / ".config/herdr-app/mods"
        installed = [m for m in HERDR_MOD_NAMES if (mods_dir / m).is_dir() and not (mods_dir / m).is_symlink()]
        if not installed:
            out.append(check("herdr-app.mods", "warn", "Steer mod not installed in Herdr Desktop (optional)", "steer init --herdr-mods"))
        else:
            src_mods = env.paths.repo_dir / "herdr/steer/mods"
            if src_mods.is_dir() and not src_mods.is_symlink():
                want_rels, _ = _herdr_all_mod_files(src_mods)
                want_sha, _ = herdr_mods_content_sha256(src_mods, only_rels=want_rels) if want_rels is not None else (None, "")
                if want_rels is not None and want_sha is not None:
                    have_sha, have_err = herdr_mods_content_sha256(mods_dir, only_rels=want_rels)
                    manifest_files = _read_herdr_manifest(
                        _herdr_manifest_path(env.paths.home / ".config/herdr-app"),
                        strict_symlink=False,
                    )
                    stale_owned = _find_stale_installer_files(mods_dir, want_rels, manifest_files)
                    if have_sha == want_sha and not stale_owned:
                        out.append(check("herdr-app.mods", "pass", f"installed mods match repo ({have_sha[:12]})"))
                    else:
                        if stale_owned and have_sha == want_sha:
                            detail = f"herdr-app.mods stale ({len(stale_owned)} removed installer file(s) still present)"
                        elif have_sha:
                            detail = f"herdr-app.mods stale (sha256 {have_sha[:12]} != repo {want_sha[:12]})"
                        else:
                            detail = f"herdr-app.mods stale ({have_err})"
                        out.append(check("herdr-app.mods", "warn", detail, "steer init --herdr-mods"))
        for m in installed:
            rc, _ = env.run_quiet(["herdr-app", "check", str(mods_dir / m)], timeout=60)
            out.append(check(f"herdr-app.{m}", "pass" if rc == 0 else "fail", f"herdr-app check {m} -> {rc}",
                             f"herdr-app check ~/.config/herdr-app/mods/{m} and fix what it reports"))
    return out


def herdr_skill_dirs(env: Env, cfg: Optional[Dict[str, Any]]) -> List[Path]:
    """The agent skill dirs Steer targets: runtime.skills_dirs, then runtime.skills_dir, else ~/.agents/skills."""
    rt = (cfg or {}).get("runtime") or {}
    raw = list(rt.get("skills_dirs") or []) + [rt.get("skills_dir") or ""]
    out: List[Path] = []
    for item in raw:
        s = item.strip() if isinstance(item, str) else ""
        if not s:
            continue
        p = env.paths.home / s[2:] if s.startswith("~/") else Path(s)
        if p not in out:
            out.append(p)
    return out or [env.paths.home / ".agents/skills"]


def check_herdr_core_skill(env: Env, cfg: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Informational: is Herdr's own herdr-core skill in each targeted skill dir (pass), or not (warn, optional)?"""
    found, missing, other = [], [], []
    for d in herdr_skill_dirs(env, cfg):
        sha = _skill_sha256(d / "herdr-core" / "SKILL.md")
        (missing if sha is None else found if sha == HERDR_CORE_SKILL_SHA256 else other).append(env.paths.show(d))
    if missing:
        return check("herdr.skill", "warn", f"Herdr's herdr-core agent skill not installed in {', '.join(missing)} (optional)",
                     "steer init --herdr-skill (see skills/steer-setup/references/herdr.md)")
    detail = f"herdr-core skill present in {', '.join(found + other)}"
    if other:
        detail += f" ({', '.join(other)}: not the pinned {HERDR_CORE_SKILL_SHA256[:12]})"
    return check("herdr.skill", "pass", detail)


HERDR_CORE_SKILL_URL = (f"https://raw.githubusercontent.com/herdrdev/herdr-core/{HERDR_CORE_SKILL_COMMIT}"
                        "/skills/herdr-core/SKILL.md")
_DIR_OPEN = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


def fetch_herdr_core_skill() -> bytes:
    """Download the pinned upstream herdr-core SKILL.md (no proxies, no redirects). The caller verifies its hash."""

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a: Any, **k: Any) -> None:  # noqa: D401
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                                         urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(urllib.request.Request(HERDR_CORE_SKILL_URL, headers={"User-Agent": "steer-setup"}),
                         timeout=HTTP_TIMEOUT_SECONDS) as resp:
            return resp.read(MAX_SKILL_BYTES + 1)
    except Exception as exc:  # HTTP status, DNS, TLS, timeout
        raise SetupError(f"herdr-core skill: download failed ({type(exc).__name__}); nothing installed") from None


class _WritableDir(SetupError):
    """A directory on a skill path that other users can write: refused, with a chmod line where we can fix it."""


def _writable_dirs(dirs: Sequence[Path], home: Path, uid: int,
                   show: Callable[[Path], str] = str) -> Tuple[List[Path], List[str]]:
    """The folders of ours that a chmod would have to fix before the installer accepts these herdr-core dirs,
    canonical (HOME resolved as _open_custody_chain resolves it). A target the installer would still refuse
    after that chmod (not absolute, a '..', a symlink or non-directory on the way, a folder of another user's,
    or one only root could make safe) contributes nothing, so the line never changes a folder that would not
    become an install target. Same rules as _open_custody_chain, _open_skill_dir and _custody; read only.
    An existing herdr-core dir is judged as the preflight judges it (_skill_state): one that would still be
    refused (a different skill, other files, unreadable) adds no operand, and its refusal is returned instead,
    so the operator hears what really blocks it. Returns (operands, blocking refusals)."""
    found: List[Path] = []
    blocked: List[str] = []
    for d in dirs:
        if not d.is_absolute() or ".." in d.parts:
            continue
        try:
            parts = [*Path(os.path.realpath(home)).parts[1:], *d.relative_to(home).parts]
        except ValueError:
            parts = list(d.parts[1:])
        chain = [Path("/")]
        for part in (*parts, "herdr-core"):
            chain.append(chain[-1] / part)
        fix: List[Path] = []
        for index, path in enumerate(chain):
            try:
                st = os.lstat(path)
            except FileNotFoundError:
                break  # the installer creates the rest itself (0755, ours)
            except OSError:
                fix = []
                break
            ours = index >= len(chain) - 2  # the skill dir and its herdr-core must be ours alone
            if not stat.S_ISDIR(st.st_mode) or (st.st_uid != uid and (ours or st.st_uid != 0)):
                fix = []
                break
            if st.st_mode & 0o022 and (ours or not st.st_mode & stat.S_ISVTX):
                if st.st_uid != uid:
                    fix = []
                    break
                fix.append(path)
        else:
            # Every component exists: herdr-core is there, so its contents decide as they would in the preflight.
            try:
                sfd = os.open(chain[-1], _DIR_OPEN)
            except OSError as exc:
                blocked.append(f"{show(chain[-1])} is unreadable ({exc.strerror})")
                continue
            try:
                _skill_state(sfd, show(chain[-1]), uid)
            except SetupError as exc:
                blocked.append(str(exc).removeprefix("herdr-core skill: "))
                continue
            finally:
                os.close(sfd)
        found.extend(path for path in fix if path not in found)
    return found, blocked


def _chmod_line(paths: Sequence[Path]) -> str:
    """The one command that clears the write bits _custody refuses: g-w, or go-w when any is world-writable."""
    world = any(os.lstat(p).st_mode & 0o002 for p in paths)
    return f"chmod {'go-w' if world else 'g-w'} " + " ".join(shlex.quote(str(p)) for p in paths)


def _custody(fd: int, shown: str, uid: int, *, ours: bool) -> None:
    """Refuse a directory that is not ours (or root's, for an ancestor), or that is group- or world-writable.
    Only a sticky ancestor (like /tmp) may be shared, since others cannot replace what we create inside it."""
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode):
        raise SetupError(f"herdr-core skill: {shown} is not a directory; nothing installed")
    if st.st_uid != uid and (ours or st.st_uid != 0):
        raise SetupError(f"herdr-core skill: {shown} is owned by another user; nothing installed")
    if st.st_mode & 0o022 and (ours or not st.st_mode & stat.S_ISVTX):
        raise _WritableDir(f"herdr-core skill: {shown} is writable by other users; nothing installed")


def _open_custody_chain(path: Path, home: Path, uid: int, *, create: bool) -> Optional[int]:
    """Open the configured path itself one component at a time with O_NOFOLLOW, and check custody of each
    directory held. Only HOME is resolved, so a symlinked home still works; below HOME, and anywhere on a path
    outside HOME, a symlink in the chain is refused. Returns None when a component is missing and create is
    False; otherwise creates missing components (0755, ours), never HOME itself, and returns an fd for path."""
    if not path.is_absolute() or ".." in path.parts:
        raise SetupError(f"herdr-core skill: {path} is not an absolute path without '..'; nothing installed")
    try:
        rel = path.relative_to(home).parts
        anchor = Path(os.path.realpath(home)).parts[1:]
    except ValueError:
        rel, anchor = path.parts[1:], ()
    parts = [*anchor, *rel]
    fd = os.open("/", _DIR_OPEN)
    cur = Path("/")
    try:
        _custody(fd, "/", uid, ours=False)
        for index, part in enumerate(parts):
            cur = cur / part
            made = False
            try:
                nfd = os.open(part, _DIR_OPEN, dir_fd=fd)
            except FileNotFoundError:
                if index < len(anchor):
                    raise SetupError(f"herdr-core skill: home {cur} is missing; nothing installed") from None
                if not create:
                    os.close(fd)
                    return None
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                    made = True
                except FileExistsError:
                    pass
                nfd = os.open(part, _DIR_OPEN, dir_fd=fd)
            os.close(fd)
            fd = nfd
            _custody(fd, str(cur), uid, ours=made or index == len(parts) - 1)
        return fd
    except SetupError:
        os.close(fd)
        raise
    except OSError as exc:
        os.close(fd)
        raise SetupError(f"herdr-core skill: {cur} is a symlink, not a directory, or unreadable "
                         f"({exc.strerror}); nothing installed") from None


def _open_skill_dir(dfd: int, shown: str, uid: int, *, create: bool) -> Optional[int]:
    try:
        sfd = os.open("herdr-core", _DIR_OPEN, dir_fd=dfd)
    except FileNotFoundError:
        if not create:
            return None
        try:
            os.mkdir("herdr-core", 0o755, dir_fd=dfd)
        except FileExistsError:
            pass
        sfd = os.open("herdr-core", _DIR_OPEN, dir_fd=dfd)
    except OSError as exc:
        raise SetupError(f"herdr-core skill: {shown} is a symlink, not a directory, or unreadable ({exc.strerror}); "
                         "nothing installed") from None
    try:
        _custody(sfd, shown, uid, ours=True)
    except SetupError:
        os.close(sfd)
        raise
    return sfd


def _skill_state(sfd: int, shown: str, uid: int) -> str:
    """"empty" or "current" for this herdr-core dir; anything else, or a failed listing, refuses."""
    try:
        names = os.listdir(sfd)
    except OSError as exc:
        raise SetupError(f"herdr-core skill: cannot list {shown} ({exc.strerror}); nothing installed") from None
    if not names:
        return "empty"
    if names != ["SKILL.md"]:
        raise SetupError(f"herdr-core skill: {shown} holds other files; left untouched")
    try:
        st = os.stat("SKILL.md", dir_fd=sfd, follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode):
            raise SetupError(f"herdr-core skill: {shown}/SKILL.md is a symlink or not a file; left untouched")
        ffd = os.open("SKILL.md", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
                      | getattr(os, "O_NONBLOCK", 0), dir_fd=sfd)
        with os.fdopen(ffd, "rb") as fh:
            # Judge the file actually opened: ours, a regular file, and writable by no one else.
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SKILL_BYTES:
                raise SetupError(f"herdr-core skill: {shown}/SKILL.md is not a regular file; left untouched")
            if st.st_uid != uid:
                raise SetupError(f"herdr-core skill: {shown}/SKILL.md is not yours; left untouched")
            if st.st_mode & 0o022:
                raise SetupError(f"herdr-core skill: {shown}/SKILL.md is writable by other users; left untouched")
            body = fh.read(MAX_SKILL_BYTES + 1)
    except OSError as exc:
        raise SetupError(f"herdr-core skill: cannot read {shown}/SKILL.md ({exc.strerror}); left untouched") from None
    if hashlib.sha256(body).hexdigest() != HERDR_CORE_SKILL_SHA256:
        raise SetupError(f"herdr-core skill: {shown}/SKILL.md differs from the pinned file; left untouched")
    return "current"


def _write_skill_temp(sfd: int, body: bytes) -> str:
    """Write body to a fresh temp file in the verified herdr-core dir and return its name."""
    name = f".SKILL.md.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    tfd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                  0o600, dir_fd=sfd)
    try:
        with os.fdopen(tfd, "wb") as fh:
            fh.write(body)
            fh.flush()
            os.fchmod(fh.fileno(), 0o644)
            os.fsync(fh.fileno())
    except BaseException:
        os.unlink(name, dir_fd=sfd)
        raise
    return name


def install_herdr_core_skill(env: Env, cfg: Optional[Dict[str, Any]], *,
                             fetch: Callable[[], bytes] = fetch_herdr_core_skill) -> List[Dict[str, str]]:
    """Install Herdr's pinned herdr-core SKILL.md into every targeted skill dir (herdr_skill_dirs, as doctor
    checks them). Verify the download's hash, then check every destination before writing anything: each
    directory on the configured path must be ours or root's and not group- or world-writable, nothing below
    HOME may be a symlink, a listing must succeed, and an existing herdr-core dir must be empty or hold the
    identical pinned file, ours and writable by no one else. A preflight refusal writes nothing; a failure in
    the write phase can leave earlier dirs installed (herdr.md says what the operator does then). Each
    install writes a temp file in the verified dir and publishes it with an exclusive link, so a destination
    that appears meanwhile is never overwritten and no partial SKILL.md is ever visible."""
    body = fetch()
    if len(body) > MAX_SKILL_BYTES or hashlib.sha256(body).hexdigest() != HERDR_CORE_SKILL_SHA256:
        raise SetupError("herdr-core skill: hash mismatch with the pinned file; nothing installed")
    uid = env.uid
    dirs = herdr_skill_dirs(env, cfg)
    todo: List[Path] = []
    steps: List[Dict[str, str]] = []
    try:
        for d in dirs:  # preflight: no writes
            shown = env.paths.show(d / "herdr-core")
            dfd = _open_custody_chain(d, env.paths.home, uid, create=False)
            if dfd is None:
                todo.append(d)
                continue
            try:
                sfd = _open_skill_dir(dfd, shown, uid, create=False)
            finally:
                os.close(dfd)
            if sfd is None:
                todo.append(d)
                continue
            try:
                state = _skill_state(sfd, shown, uid)
            finally:
                os.close(sfd)
            if state == "current":
                steps.append({"id": "herdr.skill", "action": "kept", "detail": f"{shown}/SKILL.md (pinned)"})
            else:
                todo.append(d)
    except _WritableDir as exc:
        # Keep refusing, but name every folder of ours that needs it in one command (Ubuntu makes them 0775).
        loose, blocked = _writable_dirs(dirs, env.paths.home, uid, env.paths.show)
        # Diagnostics first; the complete quoted command alone on the last line, so it can be run as printed.
        still = f". A chmod will not help: {'; '.join(blocked)}" if blocked else ""
        fix = f". Fix the folders a chmod can fix with the command on the next line:\n{_chmod_line(loose)}" if loose else ""
        raise SetupError(f"{exc}{still}{fix}") from None
    for d in todo:
        shown = env.paths.show(d / "herdr-core")
        dfd = _open_custody_chain(d, env.paths.home, uid, create=True)
        assert dfd is not None
        try:
            sfd = _open_skill_dir(dfd, shown, uid, create=True)
        finally:
            os.close(dfd)
        assert sfd is not None
        try:
            if _skill_state(sfd, shown, uid) == "current":
                steps.append({"id": "herdr.skill", "action": "kept", "detail": f"{shown}/SKILL.md (pinned)"})
                continue
            tmp = None
            try:
                tmp = _write_skill_temp(sfd, body)
                os.link(tmp, "SKILL.md", src_dir_fd=sfd, dst_dir_fd=sfd)
            except FileExistsError:
                raise SetupError(f"herdr-core skill: {shown}/SKILL.md appeared during install; left untouched") from None
            except OSError as exc:
                raise SetupError(f"herdr-core skill: install into {shown} failed ({exc.strerror})") from None
            finally:
                if tmp is not None:
                    try:
                        os.unlink(tmp, dir_fd=sfd)
                    except OSError:
                        pass
            if _skill_state(sfd, shown, uid) != "current":
                raise SetupError(f"herdr-core skill: install into {shown} did not verify")
            os.fsync(sfd)
        finally:
            os.close(sfd)
        steps.append({"id": "herdr.skill", "action": "created", "detail": f"{shown}/SKILL.md (pinned)"})
    return steps


def phase_remote(env: Env) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if env.environ.get("STEER_TOKEN"):
        out.append(check("remote.env", "warn", "STEER_TOKEN is set in this shell (Steer ignores it)", "unset STEER_TOKEN; keep tokens out of the environment"))
    else:
        out.append(check("remote.env", "pass", "no STEER_TOKEN in environment"))
    import steer_cli

    # The profile `steer --remote` reads ($STEER_HERDR_APP_HOME, else ~/.config/herdr-app), for config and token alike.
    app_home = env.herdr_app_home or steer_cli.default_herdr_app_home(environ=env.environ, home=env.paths.home)
    cfg_shown = env.paths.show(app_home / "steer.json")
    try:
        rcfg = steer_cli.load_herdr_remote_config(herdr_app_home=app_home)
    except Exception as exc:  # SteerError and friends
        out.append(check("remote.config", "fail", f"remote config unreadable: {exc}", f"fix {cfg_shown}"))
        return out
    if not rcfg or not rcfg.get("url"):
        out.append(check("remote.config", "human", f"no remote Steer URL in {cfg_shown}",
                         "in Herdr Desktop: Steer -> Setup (gear) -> Server URL + Bearer token -> Save & connect"))
        return out
    url = str(rcfg["url"])
    out.append(check("remote.config", "pass", f"url {url} ({cfg_shown})"))
    try:
        # The same lookup `steer --remote` makes: origin-bound keyring, then the per-origin and config token files.
        url_info = steer_cli.validate_remote_url(url)
        tok, source = steer_cli.resolve_remote_token(url_info, remote_cfg=rcfg, herdr_app_home=app_home, runner=env.run)
    except Exception as exc:
        out.append(check("remote.token", "fail", f"token lookup failed: {steer_cli.scrub_remote_secret(exc)}", "paste the token once in Herdr Setup"))
        return out
    if source == "demo":
        out.append(check("remote.token", "pass", "loopback demo server; no token needed"))
    elif not tok:
        out.append(check("remote.token", "human", "no token stored for this origin", "paste the token once in Herdr Desktop Setup (it goes to the OS keyring)"))
        return out
    else:
        out.append(check("remote.token", "pass", f"token found for this origin ({source}, {len(tok)} bytes)"))
    st_code, err = env.http_status(url.rstrip("/") + "/api/state", tok)
    out.append(check("remote.http", "pass" if st_code == 200 else "fail", f"GET /api/state -> {st_code or err}",
                     "check the URL, the tailnet connection and that the token matches the server"))
    return out


def _alert_schedule_present(env: Env) -> str:
    """What schedules alerts ("" when nothing does): a timer whose service's effective ExecStart runs `steer alert`
    or the built-in producer `steer host-pressure --send`, else an alert-named timer, a cron line, or a LaunchAgent."""
    if env.system == "Linux" and env.which("systemctl"):
        rc, outp = env.run_quiet(["systemctl", "--user", "list-timers", "--all", "--no-legend"])
        if rc == 0:
            for timer, service in _timer_services(env, outp):
                if _unit_runs(env, service, _is_alert_run):
                    return f"{timer or service} runs {service}"
            hit = re.search(r"\S*alert\S*\.timer", outp, re.IGNORECASE)
            if hit:
                return f"{hit.group(0)} (named for alerts; its command is not verified)"
    if env.which("crontab"):
        rc, outp = env.run_quiet(["crontab", "-l"])
        if rc == 0 and "steer alert" in outp:
            return "a cron entry runs steer alert"
    if env.system == "Darwin" and env.paths.launchd_dir.is_dir():
        for p in env.paths.launchd_dir.glob("*.plist"):
            try:
                if "steer" in p.read_text(encoding="utf-8") and "alert" in p.read_text(encoding="utf-8"):
                    return f"{p.name} runs steer alert"
            except OSError:
                continue
    return ""


def phase_alerts(env: Env) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    conn = _db_ro(env.paths.db)
    n_alerts = n_resolved = 0
    try:
        rows = conn.execute("SELECT alert_meta_json FROM items WHERE alert_key IS NOT NULL").fetchall() if conn else []
        for r in rows:
            n_alerts += 1
            try:
                meta = json.loads(r[0] or "{}")
            except ValueError:
                meta = {}
            hist = meta.get("history") if isinstance(meta, dict) else None
            if isinstance(hist, list) and any(isinstance(h, dict) and h.get("event") == "resolved" for h in hist):
                n_resolved += 1
        dups = _scalar(conn, "SELECT COUNT(*) FROM (SELECT owner, alert_key FROM items WHERE alert_key IS NOT NULL GROUP BY 1, 2 HAVING COUNT(*) > 1)")
    except sqlite3.Error:
        dups = None
    finally:
        if conn is not None:
            conn.close()
    if not n_alerts:
        out.append(check("alerts.roundtrip", "fail", "no living Alert card yet",
                         "steer alert --key setup:test --severity watch --subject 'Setup test alert' --body 'Fires, then resolves in place.' --send"
                         " && steer alert --key setup:test --resolve --send"))
    elif not n_resolved:
        out.append(check("alerts.roundtrip", "fail", f"{n_alerts} alert(s) but none resolved in place yet",
                         "steer alert --key setup:test --resolve --send"))
    else:
        out.append(check("alerts.roundtrip", "pass", f"{n_alerts} alert(s), {n_resolved} resolved in place"))
    if dups:
        out.append(check("alerts.unique", "fail", f"{dups} alert key(s) stacked as duplicates", "report this as a Steer bug"))
    else:
        out.append(check("alerts.unique", "pass", "one card per alert key"))
    producer = _alert_schedule_present(env)
    if producer:
        out.append(check("alerts.schedule", "pass", producer))
    else:
        out.append(check("alerts.schedule", "warn", "no timer or cron entry runs steer alert yet",
                         "schedule your monitor checks (references/alerts.md), or skip if alerts come from another agent"))
    out.append(check_config_secrets(env))
    return out


MAX_CONFIG_SCAN_BYTES = 4 * 1024 * 1024


def check_config_secrets(env: Env) -> Dict[str, str]:
    """alerts.secrets: Steer stores no third-party credentials. Core runs it unconditionally; alerts repeats it.

    Passes only after the whole config was read and scanned; a scan that cannot finish fails as unverified."""
    path = env.paths.config
    fix_read = f"make {env.paths.show(path)} a regular UTF-8 file readable by you, then rerun steer doctor"

    def unverified(why: str) -> Dict[str, str]:
        return check("alerts.secrets", "fail", f"the Steer config {why}; credential scan unverified", fix_read)
    try:
        os.lstat(path)
    except FileNotFoundError:
        return check("alerts.secrets", "pass", "no Steer config, so no third-party credentials in it")
    except OSError as exc:
        return unverified(f"could not be read ({type(exc).__name__})")
    # The entry exists: open it without following a link or blocking on a FIFO, and read it only if it is a
    # regular file. A dangling link, a FIFO, a socket or a folder is a config that cannot be scanned, not an absent one.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except OSError as exc:
        return unverified("is a link" if exc.errno == errno.ELOOP else f"could not be read ({type(exc).__name__})")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return unverified("is not a regular file")
        if st.st_size > MAX_CONFIG_SCAN_BYTES:
            return unverified("is too large to scan")
        chunks, size = [], 0
        while size <= MAX_CONFIG_SCAN_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > MAX_CONFIG_SCAN_BYTES:
            return unverified("is too large to scan")
        raw = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        return unverified("is not valid UTF-8")
    except OSError as exc:
        return unverified(f"could not be read ({type(exc).__name__})")
    finally:
        os.close(fd)
    import steer_validate

    if raw and (steer_validate.credential_like_with_urls(raw) or re.search(r"(?i)sentry[_-]?(auth[_-]?)?token", raw)):
        return check("alerts.secrets", "fail", "the Steer config holds credential-like text",
                     "remove it; monitor credentials live with the monitoring agent (SOPS+age or a password-manager service account)")
    return check("alerts.secrets", "pass", "no third-party credentials in the Steer config")


def token_path_in_use(env: Env) -> Optional[Path]:
    """The --token-file the running Deck (or, with none running, steer.service / the launchd plist) actually uses."""
    return deck_target(env).token_file


def run_doctor(args: argparse.Namespace, env: Env) -> Dict[str, Any]:
    if args.phase == AGENTS_PHASE and getattr(args, "expect", None):
        raise SetupError(f"--expect checks optional readiness in --phase core (or all), not --phase {AGENTS_PHASE}")
    if args.phase == AGENTS_PHASE:
        import agent_currency

        return agent_currency.run_doctor(args, env)
    phases = list(PHASES) if (args.all or args.phase in (None, "all")) else [args.phase]
    expect = list(getattr(args, "expect", None) or [])
    if expect:
        if "core" not in phases:
            raise SetupError("--expect checks optional readiness, which runs in --phase core (or all)")
        validate_expect(env, expect)
    if getattr(args, "test_push", False) and "phone" not in phases:
        phases.append("phone")
    if env.paths.token_override is None and not env.paths.token.exists():
        env.paths.token_override = token_path_in_use(env)
    target = deck_target(env, int(args.port) if args.port else None)
    port = int(args.port or target.port or DEFAULT_PORT)
    results: Dict[str, List[Dict[str, str]]] = {}
    for ph in phases:
        if ph == "preflight":
            results[ph] = phase_preflight(env)
        elif ph == "core":
            results[ph] = phase_core(env, expect=expect or None)
        elif ph == "service":
            results[ph] = phase_service(env, port, target)
        elif ph == "expose":
            results[ph] = phase_expose(env, port, args.url)
        elif ph == "phone":
            results[ph] = phase_phone(env)
            if getattr(args, "test_push", False):
                cfg, _ = load_config_for_doctor(env)
                results[ph].extend(test_push(env, cfg or {"mail_subject": "mailto:steer@localhost"}))
        elif ph == "herdr":
            results[ph] = phase_herdr(env)
        elif ph == "remote":
            results[ph] = phase_remote(env)
        elif ph == "alerts":
            results[ph] = phase_alerts(env)
        elif ph == "roles":
            import role_contract

            results[ph] = role_contract.doctor_checks(env)
    counts = {s: 0 for s in STATUSES}
    for checks in results.values():
        for c in checks:
            counts[c["status"]] += 1
    verdict = "fail" if counts["fail"] else ("human" if counts["human"] else "pass")
    res = {"ok": verdict == "pass", "verdict": verdict, "port": port, "phases": results, "counts": counts}
    if expect:
        res["expect"] = sorted(set(expect))
    return res


def doctor_exit_code(res: Dict[str, Any]) -> int:
    return {"pass": 0, "fail": 1, "human": 2, "drift": 1, "unverified": 1}[res["verdict"]]


# ---- steer alert ----


def parse_metric(raw: str) -> Tuple[str, str]:
    if "=" not in raw:
        raise SetupError(f"invalid --metric {raw!r}: use key=value, e.g. used=92%")
    k, v = (s.strip() for s in raw.split("=", 1))
    if not METRIC_KEY_RE.fullmatch(k) or not v or len(v) > 80 or any(ord(c) < 32 for c in v):
        raise SetupError(f"invalid --metric {raw!r}: key <=32 chars, value 1..80 plain chars")
    return k, v


def build_alert(args: argparse.Namespace, *, existing: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    import steer_cli
    import steer_validate

    key = str(args.key or "").strip().lower()
    if not re.fullmatch(r"^[a-z0-9][a-z0-9._:-]{1,95}$", key):
        raise SetupError("--key must look like source:id (lowercase a-z 0-9 . _ : -, 2..96 chars), e.g. disk:root or shop:checkout-errors")
    severity = "resolved" if args.resolve else (args.severity or "watch")
    subject = (args.subject or (existing or {}).get("subject") or "").strip()
    if not subject:
        raise SetupError("--subject is required for a new alert" if not args.resolve else f"no open alert with key {key!r} to resolve")
    body = (args.body or ("Resolved." if severity == "resolved" else "")).strip()
    if not body:
        raise SetupError("--body is required (1-2 plain sentences: what is wrong and what it affects)")
    metrics = [parse_metric(m) for m in (args.metric or [])]
    ctx_parts: List[str] = []
    if metrics:
        ctx_parts.append("## Metrics\n" + "\n".join(f"- {k}: {v}" for k, v in metrics))
    user_ctx = steer_cli._resolve_context(args)
    if user_ctx:
        ctx_parts.append(user_ctx)
    context = "\n\n".join(ctx_parts)
    if not context and severity == "resolved" and existing:
        context = str(existing.get("context") or "")  # resolving keeps the facts that were on the card
    links = [steer_cli.parse_link_flag(raw) for raw in (args.link or [])]
    for field_name, text in (("subject", subject), ("body", body), ("context", context)):
        if steer_validate.credential_like_with_urls(text):
            raise SetupError(f"alert {field_name} contains credential-like text; never put secrets in cards")
        if steer_validate.LOCAL_PATH_RE.search(text):
            raise SetupError(f"alert {field_name} contains a local filesystem path; describe the resource instead")
    if len(subject) > 120:
        raise SetupError("--subject must be <= 120 chars")
    if len(body) > steer_validate.MAX_OUTBOUND_TEXT:
        raise SetupError(f"--body must be <= {steer_validate.MAX_OUTBOUND_TEXT} chars")
    meta: Dict[str, Any] = {"alert_key": key, "severity": severity, "source": "monitor"}
    if getattr(args, "quiet", False):
        meta["quiet"] = True
    for k, v in metrics:
        if k in ("events", "users") and v.isdigit():
            meta[k] = int(v)
    return {
        "alert_key": key,
        "severity": severity,
        "subject": subject,
        "body": body,
        "context": context,
        "links": links,
        "urgency": "urgent" if severity == "urgent" else "normal",
        "alert_meta": meta,
    }


def _existing_alert(daemon: Any, owner: str, key: str) -> Optional[Dict[str, Any]]:
    row = daemon.conn.execute("SELECT code, subject, context, alert_meta_json FROM items WHERE owner = ? AND alert_key = ?", (owner, key)).fetchone()
    return dict(row) if row is not None else None


def send_local_alert(daemon: Any, *, owner: str, alert: Dict[str, Any], target_agent: Optional[str] = None) -> Dict[str, Any]:
    import steer_cli

    try:
        res = daemon.upsert_alert_item(
            owner=owner,
            alert_key=alert["alert_key"],
            subject=alert["subject"],
            body=alert["body"],
            context=alert["context"],
            urgency=alert["urgency"],
            links=alert["links"],
            alert_meta=alert["alert_meta"],
            target_agent=target_agent,
        )
    except (ValueError, KeyError) as exc:
        raise SetupError(f"alert rejected: {exc}") from None
    if (not res.get("updated") or res.get("escalated")) and not alert["alert_meta"].get("quiet"):
        # One push per open or escalation; in-place updates never re-notify, and a quiet alert never pushes.
        row = daemon.conn.execute("SELECT updated_at FROM items WHERE code = ?", (res["code"],)).fetchone()
        res["push"] = steer_cli.push_new_local_card(
            daemon,
            code=res["code"],
            owner=owner,
            subject=alert["subject"],
            urgency=alert["urgency"],
            event_key=f"{res['code']}:alert:{alert['severity']}:{row[0] if row else ''}",
        )
    return res


def run_alert(args: argparse.Namespace, *, caller_biz: Optional[str]) -> Dict[str, Any]:
    import steer_cli

    if caller_biz is not None:
        raise SetupError("steer alert runs on the operator account (single-user installs); workspace agent accounts cannot create alerts")
    # A workspace id exactly as configured. Only an omitted --owner means the primary workspace; a blank names none.
    owner = steer_cli.LOCAL_OWNER if args.owner is None else args.owner
    if owner not in steer_cli.ALL_OWNERS:
        raise SetupError(f"unknown owner: {owner!r}")
    if args.send and args.dry_run:
        raise SetupError("cannot combine --send and --dry-run")

    desk_d = steer_cli._import_local_desk_d() if (args.send or args.resolve) else None
    daemon = desk_d.DeskDaemon(db_path=Path(args.db) if args.db else desk_d.DEFAULT_DB) if desk_d else None
    try:
        existing = _existing_alert(daemon, owner, str(args.key or "").strip().lower()) if daemon else None
        alert = build_alert(args, existing=existing)
        out: Dict[str, Any] = {"ok": True, "dry_run": not bool(args.send), "alert": alert}
        if not args.send:
            return out
        res = send_local_alert(daemon, owner=owner, alert=alert, target_agent=(args.target_agent or "").strip().lower() or None)
        out["delivery"] = {"sent": True, "transport": "local-db", "result": res}
        return out
    finally:
        if daemon is not None:
            daemon.close()


# ---- argparse wiring (called from steer_cli.build_parser) ----


def add_subparsers(sub: Any, *, owner_action: Any = "store") -> None:
    p_init = sub.add_parser("init", help="Create the single-user state dir, config, token and user service files (idempotent)")
    p_init.add_argument("--workspace", action="append", default=[], help="id[:Label[:orchestrator]] (repeatable; first is primary)")
    p_init.add_argument("--owner-name", default="", help="Your first name, shown in the app (default Operator)")
    p_init.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Loopback port (default {DEFAULT_PORT})")
    p_init.add_argument("--service", action="store_true", help="Write systemd --user units (Linux) or LaunchAgents (macOS); never enables them")
    p_init.add_argument("--herdr-mods", action="store_true", help="Install Steer mods, themes and layout into ~/.config/herdr-app/ (idempotent)")
    p_init.add_argument("--herdr-skill", action="store_true", help="Install Herdr's pinned herdr-core agent skill into every targeted skill dir (idempotent; refuses to overwrite)")
    p_init.add_argument("--herdr-recovery", action="store_true", help="Linux only: install the pinned hc-osc7577 reboot-recovery hook for Claude (every config dir), Codex and Antigravity (idempotent; restarts nothing). With --herdr-mods it is skipped, not refused, on other systems, so one update command fits every machine")
    p_init.add_argument("--host-pressure", action="store_true", help="Turn on Host pressure watch: agents are asked to act early when this computer runs low on memory or storage (off until you choose it)")
    p_init.add_argument("--copy-token", action="store_true", help="Copy the token to the clipboard for phone pairing (human-run; never printed)")
    p_init.add_argument("--vapid-contact", default=None, help="Public mailto: or https:// contact for Web Push; also repairs existing installs")
    p_init.add_argument("--state-dir", default=None, help="State dir (default ~/.local/state/desk)")
    p_init.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="Check setup health; --test-push sends a diagnostic notification")
    p_doc.add_argument("--test-push", action="store_true", help="Send one harmless test Web Push per active subscription; print HTTP status and safe reason")
    p_doc.add_argument("--phase", choices=(*PHASES, "all", AGENTS_PHASE), default="all",
                       help=f"One setup phase, all of them, or the read-only {AGENTS_PHASE} report (agent CLI and skill versions; exit 1 on drift or on anything it could not verify)")
    p_doc.add_argument("--all", action="store_true", help=f"Same as --phase all; with --phase {AGENTS_PHASE}, every workspace account too, read only where every account can read")
    p_doc.add_argument("--port", type=int, default=None, help=f"Server port (default: from the service file, else {DEFAULT_PORT})")
    p_doc.add_argument("--url", default=None, help="Public HTTPS URL to check when not using Tailscale Serve")
    p_doc.add_argument("--expect", action="append", default=[], type=expect_check_id, metavar="CHECK_ID",
                       help="Require this optional capability in core (repeatable): quota.claude, quota.codex, "
                            "host-updates.freshness, preset.<id>, playbook.<id> or route.<workspace>. Any --expect "
                            "also requires every enabled preset and Playbook, and skips collectors not expected and absent")
    p_doc.add_argument("--state-dir", default=None, help="State dir (default ~/.local/state/desk)")
    p_doc.add_argument("--json", action="store_true")

    p_al = sub.add_parser("alert", help="Create, update or resolve one living Alert card in place (any monitor, any business)")
    p_al.add_argument("--key", "--topic", dest="key", required=True, help="Stable source:id (--topic is an alias), e.g. disk:root, backup:nightly, shop:checkout-errors")
    p_al.add_argument("--severity", choices=("watch", "urgent", "resolved"), default="watch")
    p_al.add_argument("--resolve", action="store_true", help="Mark this key resolved in place (same as --severity resolved)")
    p_al.add_argument("--quiet", action="store_true", help="Nothing is needed from the operator: update the card, never push it to the phone")
    p_al.add_argument("--subject", default=None, help="Plain headline (required when the key is new)")
    p_al.add_argument("--body", default=None, help="1-2 sentences: what is wrong and what it affects")
    p_al.add_argument("--metric", action="append", default=[], help="key=value shown under ## Metrics (repeatable)")
    p_al.add_argument("--context", default=None)
    p_al.add_argument("--context-file", default=None)
    p_al.add_argument("--link", action="append", default=[], help="Label=https://... (repeatable)")
    p_al.add_argument("--target-agent", default=None, help="Agent woken by replies (default: the workspace orchestrator)")
    p_al.add_argument("--owner", action=owner_action, default=None, help="Workspace id (default: primary workspace)")
    p_al.add_argument("--db", default=None)
    p_al.add_argument("--dry-run", action="store_true")
    p_al.add_argument("--send", action="store_true")
    p_al.add_argument("--json", action="store_true")


def env_from_args(args: argparse.Namespace) -> Env:
    return Env(
        paths=Paths.default(state_dir=Path(args.state_dir) if getattr(args, "state_dir", None) else None),
        interactive=sys.stdin.isatty() and sys.stdout.isatty() and not getattr(args, "json", False),
    )


def print_human(cmd: str, res: Dict[str, Any]) -> None:
    if cmd == "init":
        for s in res["steps"]:
            print(f"  {s['action'].upper():<8} {s['id']:<11} {s['detail']}")
        print("Next:")
        for n in res["next"]:
            print(f"  {n}")
        return
    if cmd == "doctor" and res.get("phase") == AGENTS_PHASE:
        import agent_currency

        agent_currency.print_human(res)
        return
    if cmd == "doctor":
        for ph, checks in res["phases"].items():
            print(f"steer doctor · {ph}")
            for c in checks:
                print(f"  {c['status'].upper():<6} {c['id']:<20} {c['detail']}")
                if c.get("fix"):
                    print(f"  {'':<6} {'':<20} fix: {c['fix']}")
        n = res["counts"]
        print(f"Result: {res['verdict'].upper()} · {n['fail']} fail · {n['human']} human · {n['warn']} warn · {n['pass']} pass")
        return
    if cmd == "alert":
        a = res["alert"]
        if res.get("dry_run"):
            sys.stderr.write("steer note: dry-run only (nothing sent — add --send to dispatch)\n")
            print(json.dumps(a, ensure_ascii=False, indent=2))
            return
        r = res["delivery"]["result"]
        verb = "updated" if r.get("updated") else "created"
        print(f"OK alert {a['alert_key']} {verb} as {r['code']} ({a['severity']})")


EXPECT_COLLECTORS = ("quota.claude", "quota.codex", "host-updates.freshness")
EXPECT_ID_RE = re.compile(r"^(?:preset\.(?P<preset>[a-z0-9-]{1,64})|playbook\.(?P<playbook>[a-z][a-z0-9-]{0,31})"
                          r"|route\.(?P<route>[a-z][a-z0-9-]{0,23}))$")


def expect_check_id(value: str) -> str:
    """argparse type for --expect: an existing readiness check ID, else a usage error (nothing is checked)."""
    import steer_presets

    match = EXPECT_ID_RE.fullmatch(value or "")
    if value in EXPECT_COLLECTORS or (match and not match.group("preset")):
        return value
    if match and match.group("preset") in steer_presets.SPECS_BY_ID and not steer_presets.SPECS_BY_ID[match.group("preset")].get("read_only"):
        return value
    raise argparse.ArgumentTypeError(
        f"unknown check {value[:80]!r}: use quota.claude, quota.codex, host-updates.freshness, preset.<id> "
        "(a scheduled built-in preset), playbook.<id> or route.<workspace>")


def validate_expect(env: Env, expect: Sequence[str]) -> None:
    """Refuse an expectation doctor cannot judge: a route to a workspace the config does not name."""
    for cid in expect:
        try:
            expect_check_id(cid if isinstance(cid, str) else "")
        except argparse.ArgumentTypeError as exc:
            raise SetupError(str(exc)) from None
        match = EXPECT_ID_RE.fullmatch(cid)
        if match and match.group("route"):
            cfg, err = load_config_for_doctor(env)
            if cfg is None:
                raise SetupError(f"--expect {cid} needs a readable config ({err})")
            if match.group("route") not in {w["id"] for w in cfg["workspaces"]}:
                raise SetupError(f"--expect {cid}: no workspace {match.group('route')!r} in the config")


def _readiness_row(cid: str, r: Any, *, required: bool, setting: str, detail: str, fix: str) -> Dict[str, Any]:
    status = "pass" if r.verified else ("fail" if required and r.blocks() else "warn")
    row: Dict[str, Any] = check(cid, status, detail, fix)
    row.update(state=r.state, required=required, setting=setting, age_seconds=r.age_seconds,
               last_outcome=r.last_outcome, due_at=r.due_at)
    return row


def _not_after(now: float, *stamps: Optional[float]) -> Optional[float]:
    """The latest of these times that is not after now (a change time from a stepped clock is no evidence)."""
    return max((t for t in stamps if t is not None and t <= now), default=None)


def check_optional_readiness(env, cfg, *, now=None, expect=None):
    """Read-only capability receipts. Never collect, send, retry a claim or repair state.

    With expect None every capability is reported and only verified evidence passes; the rest warn. With expect a
    collection of check IDs (steer doctor --expect) the result is scoped: every expected ID and every enabled preset
    (SQLite) and Playbook (TOML) is required, and a required capability fails unless verified, awaiting its first
    due run or still in flight. A collector that is neither expected nor present is skipped; a present broken one
    still warns.
    """
    import boxes_state
    import host_updates
    import preset_runner
    import steer_presets
    import steer_readiness as rd
    import user_playbooks

    now = dt.datetime.now(dt.timezone.utc).timestamp() if now is None else float(now)
    scoped = expect is not None
    expect = frozenset(expect or ())
    out: List[Dict[str, Any]] = []
    repo = env.paths.repo_dir
    if inside_git_worktree(repo) is None:
        present = bool(_read_version(repo / "VERSION"))
        out.append(check("release.version", "pass" if present else "warn",
                         "VERSION marker present" if present else "copied deployment has no VERSION marker",
                         "install a VERSION marker from the verified source revision"))
    root = Path(cfg.get("runtime", {}).get("quota_dir") or env.paths.state_dir / "quota").expanduser()
    for provider in ("claude", "codex"):
        cid = f"quota.{provider}"
        auth = "unknown"
        missing = object()
        try:
            value = json.loads((root / f"{provider}.v1.json").read_bytes()[:1048577])
        except FileNotFoundError:
            value = missing
        except (OSError, ValueError, RecursionError):
            value = "unreadable"
        if value is missing:
            r = rd.assess_sample(present=False, taken_at=None, now=now, max_age=1800)
        elif not isinstance(value, dict):
            r = rd.Readiness("failed", "sample unreadable")
        else:
            auth = value.get("auth_state", "unknown")
            if auth not in ("ok", "signed_out", "unknown"):
                auth = "unknown"
            r = rd.assess_sample(present=True, taken_at=value.get("taken_at"), now=now, max_age=1800, ok=auth == "ok",
                                 stale_flag=value.get("stale") is True, problem=f"auth_state={auth}")
        if scoped and cid not in expect and r.state == "absent":
            continue
        fresh = r.state in ("verified", "failed") and r.age_seconds is not None
        out.append(_readiness_row(
            cid, r, required=cid in expect, setting=f"quota sample in {provider}.v1.json",
            detail=f"auth_state={auth}; {'fresh' if fresh else 'stale or missing'}; age_seconds={r.age_seconds if r.age_seconds is not None else 'unknown'}",
            fix="configure native quota capture and its timer; sign in if signed out"))
    evidence = host_updates.local_evidence(boxes_state.load_boxes_state(env.paths.state_dir), now)
    age = int(evidence["age_seconds"]) if evidence["age_seconds"] is not None else None
    if age is None:
        r = rd.Readiness("absent", "no dated local patch sample")
    elif not evidence["fresh"]:
        r = rd.Readiness("stale", "local patch evidence stale", age)
    elif not evidence["complete"]:
        r = rd.Readiness("failed", "local patch evidence incomplete", age)
    else:
        r = rd.Readiness("verified", "local patch evidence fresh and complete", age)
    if not (scoped and "host-updates.freshness" not in expect and r.state == "absent"):
        out.append(_readiness_row(
            "host-updates.freshness", r, required="host-updates.freshness" in expect, setting="local patch sample",
            detail=("local patch evidence fresh and complete" if r.verified
                    else "local patch evidence stale, missing or unknown") + f" ({r.state})",
            fix="schedule steer host-updates --write every 15 minutes"))
    # What a fresh sample says, apart from how fresh it is. A stale or incomplete one is never called clean.
    if evidence["fresh"] and evidence["attention"]:
        out.append(check("host-updates.attention", "warn", "; ".join(evidence["attention"]),
                         "review with steer host-updates --json, then patch or reboot in a window you choose"))
    elif evidence["clean"]:
        out.append(check("host-updates.attention", "pass", "no reboot pending, security updates or failed units"))
    unreadable_fix = "restore read access to the Steer database (desk.db) and rerun steer doctor"
    db_present = os.path.lexists(env.paths.db)
    conn = _db_ro(env.paths.db)
    installed: Optional[float] = None
    definitions: Dict[str, Dict[str, str]] = {}
    if conn is None and db_present:
        out.append(check("presets.readiness", "fail" if scoped else "warn",
                         "enabled presets could not be read: the Steer database cannot be opened", unreadable_fix))
    if conn is not None:
        try:
            installed_row = conn.execute("SELECT value FROM meta WHERE key=?", (rd.INSTALLED_SINCE_META_KEY,)).fetchone()
            installed = rd.parse_time(installed_row[0]) if installed_row else None
            definitions = user_playbooks.read_definitions(conn)
        except sqlite3.Error:
            installed, definitions = None, {}
    try:
        runs = preset_runner.read_runs(conn) if conn else {}
        stored, problem = {}, None
        if conn is not None:
            # One read, judged and normalized from the same value, so a repair committed meanwhile cannot hide both
            # this row and the preset's own. The scheduler reads corrupt settings as disabled and skips them;
            # doctor cannot tell which presets the operator meant to run, so it says so. An absent row means the
            # shipped defaults.
            raw_settings = conn.execute("SELECT value FROM meta WHERE key=?",
                                        (steer_presets.ROUTINE_PRESETS_META_KEY,)).fetchone()
            settings_value = raw_settings[0] if raw_settings else None
            problem = steer_presets.stored_presets_problem(settings_value)
            stored = steer_presets.resolve_routine_presets(settings_value)
        zone = steer_presets.preset_timezone(conn) if conn else "UTC"
        if conn is not None:
            if problem:
                out.append(check("presets.readiness", "fail" if scoped else "warn",
                                 f"enabled presets could not be read: {problem}",
                                 "re-save the presets in Steer's System view; do not replay a possibly delivered slot"))
        for pid, entry in stored.items():
            spec = steer_presets.SPECS_BY_ID[pid]
            if not entry["enabled"] or spec.get("read_only"):
                continue
            cron, cron_zone = preset_runner.schedule(spec, entry, zone)
            row = runs.get(pid, {})
            r = rd.assess_job(schedule=cron, zone=cron_zone, receipt=row, now=now,
                              changed_at=_not_after(now, rd.parse_time(entry.get("updated_at")), installed))
            missed = row.get("missed_runs") if type(row.get("missed_runs")) is int else 0
            out.append(_readiness_row(
                f"preset.{pid}", r, required=scoped, setting=f"enabled; due {cron} ({cron_zone})",
                detail=(f"{r.state}: {r.detail}; last outcome={r.last_outcome}; last useful age_seconds="
                        f"{r.age_seconds if r.age_seconds is not None else 'unknown'}"
                        + (f"; due at {r.due_at}" if r.due_at else "") + (f"; missed runs={missed}" if missed else "")),
                fix="inspect the runner and verified System route; do not replay a possibly delivered slot"))
    except (sqlite3.Error, ValueError, KeyError, TypeError, RecursionError):
        out.append(check("presets.readiness", "fail" if scoped else "warn",
                         "enabled presets could not be read: preset settings or receipts are unreadable",
                         "inspect the runner database; do not replay a possibly delivered slot"))
    finally:
        if conn:
            conn.close()
    custom = user_playbooks.inspect(cfg, env.paths.db, now=now)
    for warning in custom["warnings"]:
        out.append(check("playbooks.readiness", "fail" if scoped else "warn", warning, "run steer playbooks check --json"))
    for row in custom["playbooks"]:
        if not row["enabled"]:
            continue
        if row["status"] == "missing-skill":
            r = rd.Readiness("failed", "its skill is not installed", last_outcome="missing-skill")
        elif row["status"] == "unreadable":
            r = rd.Readiness("failed", f"its receipt is unreadable ({row['receipt_problem']})", last_outcome="unreadable")
        else:
            # inspect() reports a long-running slot as "interrupted" and no receipt as "pending"; judge the receipt.
            receipt = {"last_run_at": row["last_run_at"], "last_useful_at": row["last_useful_at"],
                       "last_result": row["last_result"],
                       "status": {"interrupted": "running", "pending": ""}.get(row["status"], row["status"])}
            # A receipt counts only for the definition that earned it: the runner stamps each claim and outcome with
            # the digest of the whole definition (skill, schedule, owner, preflight command and arguments...).
            # When this definition first held comes from the runner's record; a file edit alone (a comment) never
            # resets it, and a definition it has not recorded is judged from the install (fail closed).
            earned = row.get("receipt_definition") == row["definition"]
            if not earned:
                receipt = {}
            noted = definitions.get(row["id"])
            since = rd.parse_time(noted["since"]) if noted and noted["key"] == row["definition"] else None
            try:
                r = rd.assess_job(schedule=row["schedule"], zone=row["timezone"], receipt=receipt, now=now,
                                  changed_at=_not_after(now, since, installed))
                if not earned and row["last_run_at"]:
                    r = dataclasses.replace(r, detail=r.detail + "; its last run was of an earlier definition and "
                                                      "does not count")
            except (ValueError, KeyError):
                r = rd.Readiness("failed", "its schedule could not be read")
        out.append(_readiness_row(
            f"playbook.{row['id']}", r, required=scoped, setting=f"enabled; due {row['schedule']} ({row['timezone']})",
            detail=f"{r.state}: {r.detail}; last outcome={r.last_outcome}" + (f"; due at {r.due_at}" if r.due_at else ""),
            fix="inspect Playbook receipts and the verified workspace route; do not replay a possibly delivered slot"))
    routes = check_routes(env, cfg)
    for row in routes:
        if row["id"] in expect and row["status"] != "pass":
            row.update(check(row["id"], "fail", row["detail"], row.get("fix", "")))
    out.extend(routes)
    reported = {row["id"] for row in out}
    for cid in sorted(expect - reported):
        kind = cid.split(".", 1)[0]
        detail = {"preset": "expected preset is disabled, or its settings are unreadable",
                  "playbook": "expected Playbook is not configured or is disabled",
                  "route": "expected workspace route was not checked"}.get(kind, "expected check did not run")
        fix = {"preset": "enable it in Steer's System view (or run doctor without this --expect)",
               "playbook": "add or enable it in playbooks.toml and run steer playbooks check --json"}.get(
                   kind, "check the config and rerun steer doctor")
        out.append(_readiness_row(cid, rd.Readiness("absent", detail), required=True, setting="not enabled",
                                  detail=detail, fix=fix))
    return out


# A verified agent in one of these states can take a send now or once it settles (a blocked agent is reachable).
ROUTE_LIVE_STATES = frozenset({"idle", "done", "working", "blocked", "error", "running"})


def _doctor_transport(env, cfg, hc_bin=None):
    """The delivery transport as the selected config sets it up: its local owner, user mode, apps and gate policy.
    A multi-user Linux config also gets its install folders (hc_transport.local_exe_roots under env's home plus
    runtime.local_app_roots); a single-user one checks no installer layout, exactly like delivery."""
    import hc_transport
    from steer_quota import discover_agy

    rt = cfg.get("runtime", {}) or {}
    single_user = bool(rt.get("single_user", False))
    roots, versioned = hc_transport.local_exe_roots(env.paths.home, rt.get("local_app_roots"))
    policy = Path(rt.get("gate_policy_path") or hc_transport.GATE_POLICY_PATH).expanduser()
    return hc_transport.HCTransport(
        hc_bin=hc_bin or discover_agy(rt.get("hc_bin", ""), tool="hc") or None,
        single_user=single_user, local_apps=rt.get("local_apps"),
        verify_local_exe=not single_user and env.system == "Linux",
        local_exe_prefixes=roots, versioned_exe_roots=versioned,
        trusted_root_prefix=rt.get("trusted_root_prefix") or "", local_owner=cfg.get("local_owner"),
        gate_policy_path=policy, use_gate_socket=policy.is_file())


def check_routes(env, cfg):
    """route.<workspace>: the transport's read-only probe (nothing is sent). Pass only when the configured agent's
    identity is verified on its route (the terminal's foreground process locally; the gate's own name, address and
    app check for a business) and it is in a live state."""
    out = []
    transport = _doctor_transport(env, cfg)
    for workspace in cfg.get("workspaces", []):
        target = workspace["orchestrator"]
        try:
            probe = transport.probe(workspace["id"], target)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            probe, why = None, f"probe failed ({type(exc).__name__})"
        if probe is not None:
            why = probe.detail or probe.status
        if probe is not None and probe.reachable and probe.identity is not None and probe.state in ROUTE_LIVE_STATES:
            row = check(f"route.{workspace['id']}", "pass",
                        f"{target} verified on the {probe.route} route (state={probe.state})")
        else:
            state = f"state={probe.state}; " if probe is not None and probe.state else ""
            row = check(f"route.{workspace['id']}", "warn",
                        f"configured route unavailable or unverified: {state}{why}"[:300],
                        "check the configured terminal, native agent registration and gate; test sends remain explicit")
        out.append(row)
    return out


def _read_version(path):
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > 256:
            return ""
        value = path.read_text().strip()
        return value if re.fullmatch(r"[A-Za-z0-9.+_-]{1,64}", value) else ""
    except (OSError, UnicodeError):
        return ""


def _skill_tree_sha256(directory):
    if not directory.is_dir() or directory.is_symlink():
        return None
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            return None
        if path.is_file():
            value = _skill_sha256(path)
            if value is None:
                return None
            digest.update((path.relative_to(directory).as_posix() + "\0" + value + "\n").encode())
    return digest.hexdigest()
