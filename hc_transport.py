"""Verified delivery to a workspace's agents: local hc (same OS account) or the workspace's business gate.

One route rule (routes_to_local_hc) picks the path. The local path proves the target terminal's foreground process
(owner UID, start time, executable inside an allowed install folder) and proves it again immediately before the
send; the gate path talks JSON-RPC over a Unix socket whose peer UID must be the workspace's agent account. Prompt
bytes never travel in argv on either path.

HCTransport.probe() reports identity and readiness without sending; HCTransport.deliver() sends and returns a
Delivery. Queue claims, retries and holds stay with the caller (desk_d.DeskDaemon). desk_d re-exports this
module's names, so existing imports keep working.
"""

from __future__ import annotations

import dataclasses
import json
import os
import pwd
import re
import socket
import stat
import struct
import subprocess
from pathlib import Path
from typing import Any, Collection, Dict, List, NamedTuple, Optional, Tuple

import steer_config
import steer_paths
from steer_config import ALLOWED_LOCAL_APPS, ALLOWED_LOCAL_COMMS_BY_APP, normalize_local_app
from steer_validate import CONTROL_CHAR_RE

_STEER_CFG = steer_config.get_config()
LOCAL_OWNER = str(_STEER_CFG["local_owner"])
# desk_d re-exports this same dict object, so an update through either name is seen by both.
_RUNTIME_CFG: Dict[str, Any] = dict(_STEER_CFG.get("runtime") or {})
TRUSTED_ROOT_PREFIX: str = str(_RUNTIME_CFG.get("trusted_root_prefix") or "")
_EXTRA_APP_ROOTS: Dict[str, List[str]] = dict(_RUNTIME_CFG.get("local_app_roots") or {})
# Single-user mode (written by `steer init`): every workspace's agents run as this UID, so replies to any
# workspace go through local `hc` with the same-UID process checks. Multi-UID installs leave this off and keep
# non-local workspaces behind the platform gate.
SINGLE_USER_MODE: bool = bool(_RUNTIME_CFG.get("single_user", False))


def routes_to_local_hc(owner: str, single_user: bool) -> bool:
    """The one route rule for reaching a workspace's agents: this login's verified local hc.

    True for the local workspace, and for every workspace when the install is single-user (all agents under one
    OS account). Otherwise the workspace runs under its own account and only its business gate reaches it: an
    isolated account is never collapsed onto local hc.
    """
    return owner == LOCAL_OWNER or bool(single_user)


WORKING_MAX_DEFER_SECONDS = 90
MAX_GATE_PROMPT_CHARS = 3800

# Claude's native installer keeps each build at ~/.local/share/claude/versions/<version>, symlinked from
# ~/.local/bin/claude, so hc names that foreground by its version ("2.1.346"), not "claude".
CLAUDE_NATIVE_VERSIONS_ROOT = Path.home() / ".local/share/claude/versions"
# Install folders whose builds are named by version alone. A version-named executable is accepted only directly
# inside one of these (see _versioned_exe_refusal), and only when the process check is on.
VERSIONED_LOCAL_AGENT_EXE_ROOTS: Dict[str, Tuple[Path, ...]] = {"claude": (CLAUDE_NATIVE_VERSIONS_ROOT,)}
VERSIONED_EXE_BASENAME_RE = re.compile(r"^\d+\.\d+\.\d+$")
BUILTIN_LOCAL_AGENT_EXE_PREFIXES: Dict[str, Tuple[Path, ...]] = {
    "claude": (Path.home() / ".local/share/mise/installs/claude", CLAUDE_NATIVE_VERSIONS_ROOT),
    "codex": (Path.home() / ".local/share/mise/installs/codex",),
    "antigravity": (Path.home() / ".local/share/mise/installs/antigravity-cli",),
}
DEFAULT_LOCAL_AGENT_EXE_PREFIXES: Dict[str, Tuple[Path, ...]] = {
    "claude": (
        *BUILTIN_LOCAL_AGENT_EXE_PREFIXES["claude"],
        *(Path(p) for p in _EXTRA_APP_ROOTS.get("claude", [])),
    ),
    "codex": (
        *BUILTIN_LOCAL_AGENT_EXE_PREFIXES["codex"],
        *(Path(p) for p in _EXTRA_APP_ROOTS.get("codex", [])),
    ),
    "antigravity": (
        *BUILTIN_LOCAL_AGENT_EXE_PREFIXES["antigravity"],
        *(Path(p) for p in _EXTRA_APP_ROOTS.get("antigravity", [])),
    ),
}
LOCAL_AGENT_EXE_BASENAME_RE: Dict[str, re.Pattern[str]] = {
    "claude": re.compile(r"^claude$"),
    "codex": re.compile(r"^codex$"),
    "antigravity": re.compile(r"^(?:antigravity|agy)(?:\.[0-9]+\.old)?$"),
}
SHELL_COMMS = frozenset({"sh", "bash", "zsh", "dash", "fish"})
GATE_POLICY_PATH = Path(
    os.environ.get("STEER_GATE_POLICY")
    or os.environ.get("AGENT_GATE_POLICY")
    or str(_RUNTIME_CFG.get("gate_policy_path") or "/etc/steer/gate-policy.json")
)


def sanitize_gate_prompt(text: str, max_chars: int = MAX_GATE_PROMPT_CHARS) -> str:
    cleaned = CONTROL_CHAR_RE.sub("", text or "")
    if len(cleaned) <= max_chars:
        return cleaned
    suffix = "\n[truncated to fit gate limit; read full text in Steer]"
    return cleaned[: max(1, max_chars - len(suffix))] + suffix


def _clean_hc_env() -> Dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("HC_")}


def _proc_uid_and_start(pid: int) -> Optional[Tuple[int, str]]:
    """Return (uid, starttime_field) for a local process, or None if unavailable."""
    try:
        st_path = Path(f"/proc/{pid}/status")
        uid = None
        for line in st_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("Uid:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    uid = int(parts[1])
                break
        if uid is None:
            return None
        stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        rparen = stat_txt.rfind(")")
        if rparen < 0:
            return None
        fields = stat_txt[rparen + 2 :].split()
        if len(fields) < 20:
            return None
        return uid, fields[19]
    except (OSError, ValueError):
        return None


EXE_OUTSIDE_ROOTS = "executable is outside every allowed install folder"


def _verify_local_agent_exe(
    pid: int,
    app: str,
    prefixes: Optional[Dict[str, Tuple[Path, ...]]] = None,
    *,
    trusted_root_prefix: Optional[str] = None,
    versioned_roots: Optional[Dict[str, Tuple[Path, ...]]] = None,
) -> Optional[Tuple[str, Tuple[int, int]]]:
    """Verify /proc/<pid>/exe resolves inside a reviewed install prefix for APP with matching basename."""
    return _check_local_agent_exe(pid, app, prefixes, trusted_root_prefix=trusted_root_prefix,
                                  versioned_roots=versioned_roots)[0]


def _versioned_exe_refusal(
    app: str,
    exe_resolved: Path,
    exe_mode: int,
    allowed_roots: Tuple[Path, ...],
    versioned_roots: Optional[Dict[str, Tuple[Path, ...]]],
    *,
    named: bool,
) -> str:
    """The versioned-folder rule for APP's executable, '' when it passes, else the reason.

    A versioned install folder holds only direct, version-named builds (e.g. "2.1.346"): anything else at any depth
    below it is refused, even an executable named like the app (`named`) that another allowed folder would cover.
    A version-named executable passes only directly inside such a folder that is also an allowed folder, owned by
    the user or root and not group- or world-writable, and only when the executable itself is not group- or
    world-writable. Never EXE_OUTSIDE_ROOTS: trusting the executable's own folder would not let it through."""
    roots = (VERSIONED_LOCAL_AGENT_EXE_ROOTS if versioned_roots is None else versioned_roots).get(app) or ()
    version_named = not named and bool(VERSIONED_EXE_BASENAME_RE.fullmatch(exe_resolved.name))
    if not roots:
        return "" if named else f"executable name is not {app}"
    containing: List[Tuple[Path, Optional[os.stat_result]]] = []
    for root in roots:
        try:
            rr = root.resolve(strict=True)
            st_root: Optional[os.stat_result] = os.stat(rr)
        except FileNotFoundError:
            continue  # a versioned folder that does not exist holds nothing
        except (OSError, RuntimeError):  # Python 3.11/3.12 raise RuntimeError on a symlink loop
            # Unusable (unreadable, a loop): it authorizes nothing; judge by its own path and fail closed below.
            rr, st_root = root.absolute(), None
        if rr in exe_resolved.parents:
            containing.append((rr, st_root))
    if not containing:
        return "" if named else (f"a version-named executable must sit directly in {app}'s versioned install folder"
                                 if version_named else f"executable name is not {app}")
    rr, st_root = containing[0]
    if not version_named or exe_resolved.parent != rr:
        return f"{app}'s versioned install folder accepts only version-named builds directly inside it"
    if st_root is None:
        return "versioned install folder could not be read"
    allowed_resolved = set()
    for root in allowed_roots:
        try:
            allowed_resolved.add(root.resolve(strict=True))
        except (OSError, RuntimeError):  # an unusable allowed folder allows nothing
            continue
    if rr not in allowed_resolved:
        return "versioned install folder is not an allowed install folder"
    if not stat.S_ISDIR(st_root.st_mode):
        return "versioned install folder is not a folder"
    if st_root.st_uid not in (0, os.getuid()):
        return "versioned install folder is owned by another user"
    if st_root.st_mode & 0o022:
        return "versioned install folder is group- or world-writable"
    if exe_mode & 0o022:
        return "version-named executable is group- or world-writable"
    return ""


def _check_local_agent_exe(
    pid: int,
    app: str,
    prefixes: Optional[Dict[str, Tuple[Path, ...]]] = None,
    *,
    trusted_root_prefix: Optional[str] = None,
    versioned_roots: Optional[Dict[str, Tuple[Path, ...]]] = None,
) -> Tuple[Optional[Tuple[str, Tuple[int, int]]], str]:
    """_verify_local_agent_exe's checks, in order, with the one that refused: (result, "") or (None, reason).
    Only EXE_OUTSIDE_ROOTS means every allowed folder was read and none holds it, every other check passed, and
    trusting the executable's own folder would let it through; an unreadable allowed folder is inconclusive."""
    if app not in ALLOWED_LOCAL_APPS:
        return None, "app not allowed"
    allowed_roots = (prefixes or DEFAULT_LOCAL_AGENT_EXE_PREFIXES).get(app) or ()
    name_re = LOCAL_AGENT_EXE_BASENAME_RE.get(app)
    if not allowed_roots or name_re is None:
        return None, "no install folder allowed for this app"
    exe_link = Path(f"/proc/{pid}/exe")
    try:
        raw_target = os.readlink(exe_link)
        st_exe = os.stat(exe_link)
    except OSError:
        return None, "executable unreadable"
    if not stat.S_ISREG(st_exe.st_mode) or not (st_exe.st_mode & 0o111):
        return None, "executable is not a regular executable file"
    if st_exe.st_uid not in (0, os.getuid()):
        return None, "executable is owned by another user"
    if st_exe.st_mode & 0o002:
        return None, "executable is world-writable"
    deleted = raw_target.endswith(" (deleted)")
    clean_target = raw_target[:-10] if deleted else raw_target
    try:
        target_path = Path(clean_target)
        exe_resolved = target_path if deleted else target_path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, "executable path unresolvable"
    version_refusal = _versioned_exe_refusal(app, exe_resolved, st_exe.st_mode, allowed_roots, versioned_roots,
                                             named=bool(name_re.fullmatch(exe_resolved.name)))
    if version_refusal:
        return None, version_refusal
    trusted_prefix = TRUSTED_ROOT_PREFIX if trusted_root_prefix is None else trusted_root_prefix

    def shared_install_refusal(root: Path) -> str:
        # Under configured system-wide trusted tool root, enforce root-owned non-group/world-writable binaries
        if trusted_prefix and str(root).startswith(trusted_prefix):
            if st_exe.st_uid != 0 or bool(st_exe.st_mode & 0o022):
                return "executable under the trusted root must be root's and not group- or world-writable"
        return ""

    matched_root: Optional[Path] = None
    inconclusive = False
    for root in allowed_roots:
        try:
            rr = root.resolve(strict=True)
        except FileNotFoundError:
            continue  # an allowed folder that does not exist holds nothing: still a conclusive miss
        except (OSError, RuntimeError):  # Python 3.11/3.12 raise RuntimeError on a symlink loop
            inconclusive = True  # unreadable (EACCES, a loop): it might hold the executable
            continue
        if rr in exe_resolved.parents:
            matched_root = rr
            break
    if matched_root is None:
        if inconclusive:
            return None, "an allowed install folder could not be read, so the executable's folder is unproven"
        # Name the root mismatch only if trusting the executable's own folder would then let it through.
        return None, shared_install_refusal(exe_resolved.parent) or EXE_OUTSIDE_ROOTS
    refusal = shared_install_refusal(matched_root)
    if refusal:
        return None, refusal
    return (str(exe_resolved), (st_exe.st_dev, st_exe.st_ino)), ""


def _load_gate_business_cfg(owner: str, policy_path: Path = GATE_POLICY_PATH) -> Optional[Dict[str, Any]]:
    try:
        raw = json.loads(policy_path.read_text(encoding="utf-8"))
        entry = (raw.get("businesses") or {}).get(owner)
        if not isinstance(entry, dict):
            return None
        merged = dict(raw.get("defaults") or {}, **entry)
        return json.loads(json.dumps(merged).replace("<biz>", owner))
    except (OSError, ValueError):
        return None


def _call_platform_socket(cfg: Dict[str, Any], method: str, params: Dict[str, Any], timeout: float = 30.0) -> Optional[Dict[str, Any]]:
    """JSON-RPC over the business Unix socket with SO_PEERCRED UID verification (no prompt on argv)."""
    if steer_paths.ISOLATE_AGENTS:
        return {"error": {"code": "gate_unreachable", "message": "agent delivery disabled in tests"}}
    sock_path = cfg.get("platform_socket")
    if not sock_path:
        return {"error": {"code": "gate_unreachable", "message": "missing platform_socket"}}
    try:
        want_uid = cfg.get("agent_uid") or pwd.getpwnam(cfg["agent_user"]).pw_uid
    except KeyError:
        return {"error": {"code": "gate_unreachable", "message": "unknown agent_user"}}
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sent_request = False
    try:
        sock.connect(sock_path)
        peer_uid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]
        if peer_uid != want_uid:
            return {"error": {"code": "gate_foreign_server", "message": f"socket peer uid {peer_uid} != {want_uid}"}}
        sock.sendall((json.dumps({"id": "steer-desk", "method": method, "params": params}) + "\n").encode("utf-8"))
        sent_request = True
        line = sock.makefile("rb").readline(16 * 1024 * 1024)
    except socket.timeout:
        return None
    except OSError as exc:
        code = "gate_uncertain" if sent_request else "gate_unreachable"
        return {"error": {"code": code, "message": str(exc)}}
    finally:
        sock.close()
    if not line:
        return {"error": {"code": "gate_uncertain" if sent_request else "gate_upstream", "message": "empty reply from platform gate"}}
    try:
        return json.loads(line)
    except ValueError:
        return {"error": {"code": "gate_uncertain" if sent_request else "gate_upstream", "message": "invalid json from platform gate"}}


LOCAL_ROUTE = "local"
GATE_ROUTE = "gate"
# Delivery statuses. delivered: accepted. busy: not sent, retry later. error: not sent and will not succeed as
# is. uncertain: may have been sent (a timeout or an ambiguous reply after dispatch): hold for reconciliation.
DELIVERY_STATUSES = ("delivered", "busy", "uncertain", "error")


class Delivery(NamedTuple):
    """deliver()'s outcome: a (status, detail) tuple, status one of DELIVERY_STATUSES."""

    status: str
    detail: str


@dataclasses.dataclass(frozen=True)
class AgentIdentity:
    """Who a probe verified. Local: the hc terminal address, its app and the foreground process (pid, kernel start
    time, resolved executable and its (dev, inode)). Gate: the gate's checked pane address and app."""

    route: str
    address: str
    app: str
    pid: Optional[int] = None
    process_start: Optional[str] = None
    exe_path: Optional[str] = None
    exe_id: Optional[Tuple[int, int]] = None


@dataclasses.dataclass(frozen=True)
class ProbeResult:
    """probe()'s outcome. reachable: identity verified on its route in any state (blocked included). ready: a send
    now would be accepted (status "ready"); otherwise status/detail are what deliver() would answer."""

    route: str
    identity: Optional[AgentIdentity]
    state: Optional[str]
    reachable: bool
    ready: bool
    status: str
    detail: str


def _foreground_name(term: Dict[str, Any]) -> str:
    fg = term.get("foreground") if isinstance(term.get("foreground"), dict) else {}
    return str(fg.get("name") or "").strip().lower()


class HCTransport:
    """Default delivery transport using verified local hc and SO_PEERCRED Unix socket (or gate-prompt)."""

    accepts_age = True

    def __init__(
        self,
        hc_bin: Optional[str] = None,
        gate_prompt_bin: Optional[str] = None,
        *,
        use_gate_socket: Optional[bool] = None,
        verify_local_proc: bool = True,
        local_exe_prefixes: Optional[Dict[str, Tuple[Path, ...]]] = None,
        single_user: Optional[bool] = None,
        local_apps: Optional[List[str]] = None,
        trusted_root_prefix: Optional[str] = None,
        versioned_exe_roots: Optional[Dict[str, Tuple[Path, ...]]] = None,
        local_owner: Optional[str] = None,
        gate_policy_path: Optional[Path] = None,
    ) -> None:
        """local_owner and gate_policy_path default to this process's Steer config; a caller judging another
        config (steer doctor with --state-dir) passes that config's."""
        import shutil
        self.local_owner = LOCAL_OWNER if local_owner is None else str(local_owner)
        self.gate_policy_path = gate_policy_path
        self.single_user = SINGLE_USER_MODE if single_user is None else bool(single_user)
        if steer_paths.ISOLATE_AGENTS:
            # No PATH search, fallback or explicit override can reach an executable.
            # Mock runners still exercise the lookup, verification and JSON-RPC code.
            self.hc_bin = f"{os.devnull}/hc"
            self.gate_prompt_bin = f"{os.devnull}/gate-prompt"
            self.use_gate_socket = False
        else:
            self.hc_bin = hc_bin or shutil.which("hc") or str(Path.home() / ".local/bin/hc")
            self.gate_prompt_bin = gate_prompt_bin or shutil.which("gate-prompt") or "/usr/local/bin/gate-prompt"
            # Use the verified socket unless the caller supplied a custom gate.
            self.use_gate_socket = (gate_prompt_bin is None and Path(gate_policy_path or GATE_POLICY_PATH).is_file()) if use_gate_socket is None else use_gate_socket
        self.verify_local_proc = verify_local_proc
        self.local_exe_prefixes = local_exe_prefixes
        self.trusted_root_prefix = trusted_root_prefix
        self.versioned_exe_roots = versioned_exe_roots
        self.local_apps = frozenset(_RUNTIME_CFG.get("local_apps", ALLOWED_LOCAL_APPS) if local_apps is None else local_apps) & ALLOWED_LOCAL_APPS

    def deliver(
        self,
        owner: str,
        target_agent: str,
        prompt_text: str,
        *,
        oldest_age_sec: float = 0.0,
    ) -> Delivery:
        """Send prompt_text to owner's target_agent: Delivery(status, detail), status one of DELIVERY_STATUSES.

        The local route re-verifies the foreground immediately before the send; the gate route sends only after the
        gate's peer UID and the agent's state check out. An uncertain result may have been delivered: the caller
        holds it for reconciliation and never resends it blindly.
        """
        env = _clean_hc_env()
        safe_prompt = sanitize_gate_prompt(prompt_text)
        if self._routes_local(owner):
            return Delivery(*self._deliver_local_hc(target_agent, safe_prompt, env, oldest_age_sec=oldest_age_sec))
        return Delivery(*self._deliver_business_gate(owner, target_agent, safe_prompt, env,
                                                     oldest_age_sec=oldest_age_sec))

    def probe(self, owner: str, target_agent: str, *, oldest_age_sec: float = 0.0) -> ProbeResult:
        """Check owner's target_agent without sending anything.

        `reachable` means its identity verified on its route, whatever its state (a blocked agent is reachable);
        `ready` means a send now would be accepted (`status` is "ready"), else `status`/`detail` are what deliver()
        would answer before sending. deliver() repeats every check, so a probe never stands in for one.
        """
        if self._routes_local(owner):
            term, err = self._lookup_local_term(target_agent, _clean_hc_env())
            if term is None:
                return ProbeResult(LOCAL_ROUTE, None, None, False, False, *err)
            binding, err = self._verify_local_term(target_agent, term, oldest_age_sec=oldest_age_sec,
                                                   require_ready=False)
            if binding is None:
                return ProbeResult(LOCAL_ROUTE, None, None, False, False, *err)
            addr, fg_pid, fg_start, exe_path, exe_id, app, state = binding
            identity = AgentIdentity(LOCAL_ROUTE, addr, app, fg_pid, fg_start, exe_path, exe_id)
            refusal = self._readiness_refusal(app, _foreground_name(term), state, oldest_age_sec)
        else:
            gate, err = self._gate_agent(owner, target_agent, oldest_age_sec=oldest_age_sec)
            if gate is None:
                return ProbeResult(GATE_ROUTE, None, None, False, False, *err)
            state = gate["state"]
            identity = AgentIdentity(GATE_ROUTE, gate["address"], gate["app"])
            refusal = self._gate_readiness_refusal(state, gate["allow_working"])
        if refusal is not None:
            return ProbeResult(identity.route, identity, state, True, False, *refusal)
        return ProbeResult(identity.route, identity, state, True, True, "ready", "")

    def _routes_local(self, owner: str) -> bool:
        """routes_to_local_hc for this transport's own local owner."""
        return owner == self.local_owner or bool(self.single_user)

    def _verify_local_term(
        self,
        target_agent: str,
        term: Dict[str, Any],
        *,
        oldest_age_sec: float,
        require_ready: bool = True,
    ) -> Tuple[Optional[Tuple[str, Optional[int], Optional[str], Optional[str], Optional[Tuple[int, int]], str, str]], Tuple[str, str]]:
        if not isinstance(term, dict) or term.get("state") != "live":
            return None, ("error", "terminal not live")
        if term.get("name") != target_agent:
            return None, ("error", "hc name mismatch")
        addr = term.get("address")
        if not isinstance(addr, str) or not addr.strip():
            return None, ("error", "missing hc address")
        fg = term.get("foreground") if isinstance(term.get("foreground"), dict) else {}
        fg_name = _foreground_name(term)
        fg_pid = fg.get("pid") if isinstance(fg.get("pid"), int) else None
        status_obj = term.get("status") if isinstance(term.get("status"), dict) else {}
        state = str(status_obj.get("state") or "").lower()
        app = normalize_local_app(status_obj.get("app"))
        if app not in self.local_apps:
            return None, ("error", f"unverified agent app={app if re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', app) else 'unknown'}")
        allowed_comms = ALLOWED_LOCAL_COMMS_BY_APP[app]
        versioned = (VERSIONED_LOCAL_AGENT_EXE_ROOTS if self.versioned_exe_roots is None
                     else self.versioned_exe_roots).get(app)
        # A version-shaped name ("2.1.346": Claude's native install) is never proof by itself. It passes only when
        # the process check is on and the executable it names is proven below. hc's argv[0] is a hint for the log.
        version_named = bool(versioned) and bool(VERSIONED_EXE_BASENAME_RE.fullmatch(fg_name))
        shown_fg = fg_name if (re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', fg_name) or version_named) else 'unknown'
        fg_argv = fg.get("argv") if isinstance(fg.get("argv"), list) else []
        argv0 = str(fg_argv[0]).rsplit("/", 1)[-1] if fg_argv and isinstance(fg_argv[0], str) else ""
        hint = f" (argv[0] {argv0})" if version_named and argv0 in allowed_comms else ""
        if not fg_name or fg_name in SHELL_COMMS or (fg_name not in allowed_comms and not version_named):
            return None, ("error", f"unverified foreground={shown_fg} for app={app}")
        if version_named and not self.verify_local_proc:
            return None, ("error", f"unverified foreground={shown_fg} for app={app}{hint}: "
                                   "a version-named foreground needs the process check")
        fg_start: Optional[str] = None
        exe_path: Optional[str] = None
        exe_id: Optional[Tuple[int, int]] = None
        if self.verify_local_proc:
            if fg_pid is None or fg_pid <= 1:
                return None, ("error", "missing foreground pid")
            proc_info = _proc_uid_and_start(fg_pid)
            if proc_info is None or proc_info[0] != os.getuid():
                return None, ("error", f"foreground pid {fg_pid} uid check failed")
            fg_start = proc_info[1]
            exe_res, exe_why = _check_local_agent_exe(fg_pid, app, self.local_exe_prefixes,
                                                      trusted_root_prefix=self.trusted_root_prefix,
                                                      versioned_roots=self.versioned_exe_roots)
            if exe_res is None:
                return None, ("error", f"foreground pid {fg_pid} executable failed verification for {app}: {exe_why}{hint}")
            exe_path, exe_id = exe_res
            if version_named and Path(exe_path).name != fg_name:
                return None, ("error", f"foreground pid {fg_pid} name {shown_fg} is not its executable's name{hint}")
            recheck = _proc_uid_and_start(fg_pid)
            if recheck is None or recheck != (os.getuid(), fg_start):
                return None, ("error", f"foreground pid {fg_pid} changed during verification")
        if require_ready:
            refusal = self._readiness_refusal(app, fg_name, state, oldest_age_sec)
            if refusal is not None:
                return None, refusal
        return (addr, fg_pid, fg_start, exe_path, exe_id, app, state), ("ok", "")

    @staticmethod
    def _readiness_refusal(app: str, fg_name: str, state: str, oldest_age_sec: float) -> Optional[Tuple[str, str]]:
        """Why a verified local agent cannot take a send now, as (status, detail); None when it can."""
        if state in ("blocked", "error", "offline"):
            return "error", f"agent is {state}"
        if state not in ("idle", "done"):
            verified_agy = app == "antigravity" and fg_name in ("agy", "antigravity")
            can_queue_working = state == "working" and (verified_agy or oldest_age_sec >= WORKING_MAX_DEFER_SECONDS)
            if not can_queue_working:
                return ("busy" if state in ("working", "busy") else "error", f"agent state={state}")
        return None

    def _hc_connect_send(
        self,
        addr: str,
        prompt_text: str,
        *,
        if_idle: bool,
        env: Dict[str, str],
        if_working: bool = False,
    ) -> Tuple[str, str]:
        """Deliver prompt bytes strictly over `hc connect` stdin/stdout JSON-RPC (zero prompt bytes in argv)."""
        params: Dict[str, Any] = {"terminal": addr, "text": prompt_text}
        if if_idle:
            params["if"] = "idle"
        elif if_working:
            params["if"] = "working"
        req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "terminal.send", "params": params}) + "\n"
        try:
            send_proc = subprocess.run(
                [self.hc_bin, "connect"],
                input=req,
                capture_output=True,
                text=True,
                timeout=20,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return "uncertain", "hc connect send timed out; hold for reconciliation"
        except OSError as exc:
            return "error", f"cannot execute hc connect: {exc.strerror}"
        first_line = next((ln for ln in (send_proc.stdout or "").splitlines() if ln.strip()), "")
        if not first_line:
            msg = (send_proc.stderr or "").strip()[:200] or f"hc connect exited {send_proc.returncode} with empty output"
            return "uncertain", f"ambiguous hc connect reply: {msg}"
        try:
            resp = json.loads(first_line)
        except json.JSONDecodeError:
            return "uncertain", "non-json hc connect reply; hold for reconciliation"
        if isinstance(resp, dict) and "error" in resp:
            err = resp.get("error") or {}
            data = err.get("data") if isinstance(err.get("data"), dict) else {}
            kind = str(data.get("kind") or "").lower()
            msg = str(err.get("message") or kind or "hc connect error")[:200]
            if kind in ("status_mismatch", "blocked", "unavailable") or "not idle" in msg.lower() or "busy" in msg.lower():
                return "busy", msg
            if kind in ("not_found", "finished", "invalid_params"):
                return "error", msg
            return "uncertain", msg
        if send_proc.returncode != 0 or not isinstance(resp, dict) or "result" not in resp:
            return "uncertain", f"ambiguous hc connect status rc={send_proc.returncode}"
        return "delivered", addr

    def _lookup_local_term(
        self,
        target_agent: str,
        env: Dict[str, str],
        *, timeout: float = 15,
    ) -> Tuple[Optional[Dict[str, Any]], Tuple[str, str]]:
        try:
            get_proc = subprocess.run(
                [self.hc_bin, "get", target_agent, "--json"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, env=env,
            )
        except subprocess.TimeoutExpired:
            return None, ("error", "hc get timed out")
        except OSError:
            return None, ("error", "cannot execute hc get")
        if get_proc.returncode != 0:
            reason = (get_proc.stderr or get_proc.stdout).strip().lower()
            return None, ("error", "terminal not found" if any(x in reason for x in ("not_found", "not found", "no such")) else "hc get failed")
        try:
            term = json.loads(get_proc.stdout)
        except json.JSONDecodeError:
            return None, ("error", "invalid json from hc get")
        if not isinstance(term, dict):
            return None, ("error", "invalid terminal from hc get")
        return term, ("ok", "")

    def validate_local_upload_target(self, target_agent: str) -> None:
        term, _ = self._lookup_local_term(target_agent, _clean_hc_env())
        if term is not None:
            binding, _ = self._verify_local_term(target_agent, term, oldest_age_sec=0, require_ready=False)
            if binding is not None:
                return
        raise ValueError("could not verify the follow-up's local role for attachments")

    def _deliver_local_hc(
        self,
        target_agent: str,
        prompt_text: str,
        env: Dict[str, str],
        *,
        oldest_age_sec: float = 0.0,
        allowed_states: Optional[Collection[str]] = None,
        expected_agent: Optional[Tuple[str, str]] = None,
    ) -> Tuple[str, str]:
        term, lookup_err = self._lookup_local_term(target_agent, env)
        if term is None:
            return lookup_err
        binding, err = self._verify_local_term(target_agent, term, oldest_age_sec=oldest_age_sec,
                                               require_ready=allowed_states is None)
        if binding is None:
            return err
        if allowed_states is not None and binding[6] not in allowed_states:
            return "busy", "agent is unavailable"
        if expected_agent is not None and (binding[0], binding[5]) != expected_agent:
            return "busy", "agent address or provider changed"
        addr = binding[0]

        # Re-verify immediately before send to defeat foreground/pane swap races
        try:
            reget = subprocess.run(
                [self.hc_bin, "get", addr, "--json"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, env=env,
            )
        except subprocess.TimeoutExpired:
            return "error", "hc re-verify timed out"
        except OSError:
            return "error", "cannot execute hc re-verify"
        if reget.returncode != 0:
            return "error", "hc re-verify failed"
        try:
            fresh_term = json.loads(reget.stdout)
        except json.JSONDecodeError:
            return "error", "invalid json from hc re-verify"
        fresh_binding, fresh_err = self._verify_local_term(target_agent, fresh_term, oldest_age_sec=oldest_age_sec,
                                                          require_ready=allowed_states is None)
        if fresh_binding is None:
            return fresh_err
        if fresh_binding[:6] != binding[:6]:
            return "busy", "agent foreground binding changed before send"
        if allowed_states is not None and fresh_binding[6] not in allowed_states:
            return "busy", "agent is unavailable"

        if allowed_states is not None and fresh_binding[6] == "working":
            return self._hc_connect_send(addr, prompt_text, if_idle=False, if_working=True, env=env)
        return self._hc_connect_send(addr, prompt_text, if_idle=(fresh_binding[6] == "idle"), env=env)

    def _deliver_business_gate(
        self,
        owner: str,
        target_agent: str,
        prompt_text: str,
        env: Dict[str, str],
        *,
        oldest_age_sec: float = 0.0,
    ) -> Tuple[str, str]:
        gate, err = self._gate_agent(owner, target_agent, oldest_age_sec=oldest_age_sec)
        if gate is None:
            return err
        refusal = self._gate_readiness_refusal(gate["state"], gate["allow_working"])
        if refusal is not None:
            return refusal
        cfg, is_hc_gate, allow_working, checked_addr = gate["cfg"], gate["is_hc_gate"], gate["allow_working"], gate["address"]
        prompt_params: Dict[str, Any] = {
            "target": target_agent,
            "text": prompt_text,
        }
        if is_hc_gate:
            allowed_states = ["idle", "done", "working"] if allow_working else ["idle", "done"]
            prompt_params["allowed_states"] = allowed_states
            if checked_addr:
                prompt_params["expected_addr"] = checked_addr
        # Carry checked address + allowed ready-state condition on hc-platform-gate;
        # keep strict {target, text} schema on legacy TUI platform-gate (zero prompt in argv on either!)
        send_resp = _call_platform_socket(cfg, "agent.prompt", prompt_params, timeout=25.0)
        if send_resp is None:
            return "uncertain", "platform gate prompt timed out; hold for reconciliation"
        if not isinstance(send_resp, dict):
            return "uncertain", "malformed platform gate prompt response; hold for reconciliation"
        has_result = "result" in send_resp
        has_error = "error" in send_resp
        if has_result and has_error:
            return "uncertain", "contradictory platform gate prompt response; hold for reconciliation"
        if has_result:
            res_obj = send_resp.get("result")
            if not isinstance(res_obj, dict) or res_obj.get("type") != "agent_prompted":
                res_type = res_obj.get("type") if isinstance(res_obj, dict) else None
                detail = f"platform gate prompt unconfirmed ({res_type})" if isinstance(res_type, str) and res_type else "unconfirmed platform gate prompt acknowledgement"
                return "uncertain", f"{detail[:160]}; hold for reconciliation"
            res_agent = res_obj.get("agent")
            if is_hc_gate:
                if not isinstance(res_agent, dict):
                    return "uncertain", "missing or malformed HC gate prompt agent; hold for reconciliation"
                if res_agent.get("name") != target_agent:
                    return "uncertain", "mismatched HC gate prompt target; hold for reconciliation"
                ack_addr = res_agent.get("pane_id")
                if not isinstance(ack_addr, str) or ack_addr.strip() != checked_addr:
                    return "uncertain", "mismatched HC gate prompt pane_id; hold for reconciliation"
            elif res_agent is not None:
                if not isinstance(res_agent, dict):
                    return "uncertain", "malformed platform gate prompt agent; hold for reconciliation"
                res_name = res_agent.get("name")
                if res_name is not None and res_name != target_agent:
                    return "uncertain", "mismatched platform gate prompt target; hold for reconciliation"
            return "delivered", target_agent
        if not has_error:
            return "uncertain", "empty platform gate prompt response; hold for reconciliation"
        err_obj = send_resp.get("error")
        if not isinstance(err_obj, dict):
            return "uncertain", "malformed platform gate prompt error; hold for reconciliation"
        raw_code = err_obj.get("code")
        if not isinstance(raw_code, str) or not raw_code.strip():
            return "uncertain", "missing platform gate prompt error code; hold for reconciliation"
        err_code = raw_code.strip()
        err_msg = str(err_obj.get("message") or err_code)[:200]
        # Post-dispatch ambiguous/invalid/timeout errors MUST be held as uncertain, NEVER retried as busy
        if err_code in ("gate_uncertain", "gate_timeout", "gate_upstream"):
            return "uncertain", err_msg
        if err_code in ("gate_unreachable", "busy", "not_idle", "blocked") or (
            err_code == "gate_denied" and any(w in err_msg.lower() for w in ("busy", "blocked", "changed", "state="))
        ):
            return "busy", err_msg
        if err_code in ("gate_denied", "bad_params", "bad_request", "unknown_method",
                        "gate_foreign_server", "gate_bad_socket", "gate_config"):
            return "error", err_msg
        return "uncertain", f"unrecognized platform gate error ({err_code[:40]}); hold for reconciliation"

    @staticmethod
    def _gate_error_result(resp: Dict[str, Any], default_msg: str) -> Tuple[str, str]:
        err_obj = resp.get("error")
        if isinstance(err_obj, dict):
            err_code = str(err_obj.get("code") or "")
            err_msg = str(err_obj.get("message") or err_code or default_msg)
        else:
            err_code = ""
            err_msg = str(err_obj or default_msg)
        if err_code in ("gate_unreachable", "gate_upstream", "gate_uncertain"):
            return "busy", err_msg[:200]
        return "error", err_msg[:200]

    def _gate_agent(
        self,
        owner: str,
        target_agent: str,
        *,
        oldest_age_sec: float,
    ) -> Tuple[Optional[Dict[str, Any]], Tuple[str, str]]:
        """The gate's checks before any send: (agent, ("ok", "")) or (None, (status, detail)).

        The socket's peer UID is checked on every call (_call_platform_socket). agent holds cfg, is_hc_gate, state,
        app, address (the gate's checked pane) and allow_working.
        """
        if not self.use_gate_socket:
            return None, ("error", "business gate socket required; refusing private prompt on argv")
        cfg = (_load_gate_business_cfg(owner) if self.gate_policy_path is None
               else _load_gate_business_cfg(owner, self.gate_policy_path))
        if cfg is None:
            return None, ("busy", f"no gate config for {owner}")
        ping_resp = _call_platform_socket(cfg, "ping", {}, timeout=5.0)
        if ping_resp is None:
            return None, ("busy", "platform gate ping timed out")
        if not isinstance(ping_resp, dict):
            return None, ("error", "malformed platform gate ping response")
        if "error" in ping_resp:
            return None, self._gate_error_result(ping_resp, "platform gate ping failed")
        ping_res = ping_resp.get("result")
        if not isinstance(ping_res, dict):
            return None, ("error", "malformed platform gate ping response")
        ping_type = ping_res.get("type")
        if ping_type is not None and ping_type != "pong":
            return None, ("error", "unexpected platform gate ping type")
        if ping_res.get("backend") == "hc" or ping_res.get("gate") == "hc-platform-gate":
            is_hc_gate = True
        elif ping_res.get("gate") == "platform-gate" and ping_type == "pong":
            is_hc_gate = False
        else:
            return None, ("error", "unrecognized platform gate backend")
        info_resp = _call_platform_socket(cfg, "agent.get", {"target": target_agent}, timeout=15.0)
        if info_resp is None:
            return None, ("busy", "platform gate get timed out")
        if not isinstance(info_resp, dict):
            return None, ("error", "malformed platform gate get response")
        if "error" in info_resp:
            return None, self._gate_error_result(info_resp, "platform gate get failed")
        info_res = info_resp.get("result")
        if not isinstance(info_res, dict):
            return None, ("error", "malformed platform gate get response")
        info = info_res.get("agent")
        if not isinstance(info, dict) or not info:
            return None, ("error", "missing or malformed gate agent record")
        returned_name = info.get("name")
        if not isinstance(returned_name, str) or returned_name != target_agent:
            return None, ("error", "gate agent name mismatch")
        raw_addr = info.get("pane_id")
        if not isinstance(raw_addr, str) or not raw_addr.strip():
            return None, ("error", "missing gate agent address")
        raw_app = info.get("agent") if info.get("agent") is not None else info.get("agent_app")
        if not isinstance(raw_app, str) or not raw_app.strip():
            return None, ("error", "missing gate agent app")
        raw_state = info.get("agent_status")
        if not isinstance(raw_state, str) or not raw_state.strip():
            return None, ("error", "missing gate agent state")
        app = raw_app.strip().lower()
        state = raw_state.strip().lower()
        if state not in ("idle", "done", "working", "blocked", "error", "offline", "running"):
            return None, ("error", f"gate agent not live (state={state[:32]})")
        return {
            "cfg": cfg,
            "is_hc_gate": is_hc_gate,
            "state": state,
            "app": app,
            "address": raw_addr.strip(),
            "allow_working": (app == "antigravity") or (oldest_age_sec >= WORKING_MAX_DEFER_SECONDS),
        }, ("ok", "")

    @staticmethod
    def _gate_readiness_refusal(state: str, allow_working: bool) -> Optional[Tuple[str, str]]:
        """Why a gate agent cannot take a send now, as (status, detail); None when it can."""
        if state in ("idle", "done"):
            return None
        if state == "working" and allow_working:
            return None
        return "busy", f"business agent state={state}"
