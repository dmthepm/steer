"""Herdr reboot recovery for agent terminals: `steer init --herdr-recovery` and `steer doctor --phase herdr`.

Herdr core (`hc keep`) brings a lost terminal back in place with the program's OSC 7577 resume command, or a shell
when the program never reported one. Claude Code, Codex and Antigravity do not report it themselves, so Steer
installs one reviewed native start hook, `hc-osc7577` (vendored next to this file, pinned by sha256 like
`--herdr-skill`), into every config dir in use, and doctor reports per kept terminal whether Herdr holds a record.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
HOOK_NAME = "hc-osc7577"
# The reviewed hook (pinned like --herdr-skill). A different file is never installed or run.
HOOK_SHA256 = "d9c1b8092668dd699a521cf8f3cb37e2f74f737a08056e79cf7fe829398f6d63"
MAX_CONFIG_BYTES = 256 * 1024
MAX_REGISTRY_BYTES = 8 * 1024 * 1024
ACCOUNT_DIR = {"claude": re.compile(r"\.claude(-[a-z0-9]{1,32})?\Z"), "codex": re.compile(r"\.codex(-[a-z0-9]{1,32})?\Z")}
ACCOUNT_VARS = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
HOOK_FILE = {"claude": "settings.json", "codex": "hooks.json", "agy": "hooks.json"}
NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,32}\Z")
ENV = "/usr/bin/env"
SHELLS = frozenset({"sh", "bash", "dash", "zsh", "fish", "ksh", "mksh", "tcsh", "csh", "nu", "pwsh"})
# CLI names as the hook recognizes them (a node/bun interpreter may come first).
CLI_NAMES = {"claude": "claude", "cli.js": "claude", "codex": "codex", "agy": "agy", "antigravity": "agy",
             "agy.js": "agy", "agy.mjs": "agy"}
UNCONDITIONAL_MATCHERS = (None, "", "*")
MAX_PROC_BYTES = 1024 * 1024
_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


def fix_line(name: str) -> str:
    """The one fix for a kept terminal with no resume record, or one already back at a bare shell."""
    shown = name if NAME_RE.fullmatch(name or "") else "that terminal"
    return (f"steer init --herdr-recovery, then restart the agent in {shown} with its launch flags plus "
            "claude --continue (codex resume --last, agy --continue)")


def _error(message: str) -> Exception:
    import steer_setup
    return steer_setup.SetupError("herdr recovery: " + message)


def hook_bytes(repo_dir: Path = _HERE) -> bytes:
    """The vendored hook, only when it is a regular file matching the pin."""
    path = repo_dir / HOOK_NAME
    try:
        fd = os.open(path, _FILE)  # nonblocking: a FIFO under the name cannot stall init or doctor
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise OSError("not a regular file")
            body = fh.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        raise _error(f"{HOOK_NAME} missing from this Steer release; nothing installed") from None
    if hashlib.sha256(body).hexdigest() != HOOK_SHA256:
        raise _error(f"{HOOK_NAME} does not match the pinned sha256; nothing installed")
    return body


def hook_validator(body: bytes) -> Dict[str, Any]:
    """The hook's functions from exactly these verified bytes (never a second lookup of the file)."""
    if hashlib.sha256(body).hexdigest() != HOOK_SHA256:
        raise _error(f"{HOOK_NAME} does not match the pinned sha256")
    namespace: Dict[str, Any] = {"__name__": "hc_osc7577_reviewed"}
    exec(compile(body, HOOK_NAME, "exec"), namespace)  # noqa: S102  (pinned, reviewed bytes)
    return namespace


def hook_command(home: Path, kind: str) -> str:
    return shlex.quote(str(home / ".local/bin" / HOOK_NAME)) + " --hook " + kind


def merge_hooks(data: Any, kind: str, command: str) -> Dict[str, Any]:
    """Add our start hook, keep every unrelated hook (same contract as the reviewed native-recovery installer)."""
    if not isinstance(data, dict):
        raise _error("a hooks file is not a JSON object; left untouched")
    if kind == "agy":
        entry = [{"type": "command", "command": command, "timeout": 5}]
        desired = {"SessionStart": entry, "PreInvocation": entry}
        if "hc-native-recovery" in data and data["hc-native-recovery"] not in (desired, {"SessionStart": entry}):
            raise _error("an existing Antigravity hc-native-recovery hook differs; review it first")
        data["hc-native-recovery"] = desired
        return data
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.setdefault("SessionStart", []), list):
        raise _error("a hooks file has an unexpected shape; left untouched")
    # A copy limited by a matcher or condition does not run on every start: keep it and add an unconditional one.
    if not unconditional_start(hooks["SessionStart"], command):
        hooks["SessionStart"].append({"hooks": [{"type": "command", "command": command, "timeout": 5}]})
    # An earlier setup's SessionEnd `--clear` wipes the record when the agent exits at shutdown: remove exactly that
    # handler, keep every other SessionEnd hook.
    if isinstance(hooks.get("SessionEnd"), list):
        cleaned = []
        for group in hooks["SessionEnd"]:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                kept = [h for h in group["hooks"] if not (isinstance(h, dict) and h.get("command") == command + " --clear")]
                if kept:
                    cleaned.append(dict(group, hooks=kept))
            else:
                cleaned.append(group)
        if cleaned:
            hooks["SessionEnd"] = cleaned
        else:
            hooks.pop("SessionEnd")
    return data


def unconditional_start(groups: Any, command: str) -> bool:
    """True when a SessionStart group runs exactly this command on every start: no matcher (or an all-matching one)
    and no other key on the group or the handler (any unknown key may be a condition)."""
    if not isinstance(groups, list):
        return False
    for group in groups:
        if (not isinstance(group, dict) or set(group) - {"hooks", "matcher"}
                or group.get("matcher") not in UNCONDITIONAL_MATCHERS or not isinstance(group.get("hooks"), list)):
            continue
        for handler in group["hooks"]:
            if (isinstance(handler, dict) and not set(handler) - {"type", "command", "timeout"}
                    and handler.get("type", "command") == "command" and handler.get("command") == command):
                return True
    return False


def stale_clear(hooks: Any, command: str) -> bool:
    """True when a SessionEnd handler still runs this command with --clear."""
    groups = hooks.get("SessionEnd") if isinstance(hooks, dict) else None
    return isinstance(groups, list) and any(
        isinstance(h, dict) and h.get("command") == command + " --clear"
        for g in groups if isinstance(g, dict) and isinstance(g.get("hooks"), list) for h in g["hooks"])


def config_targets(home: Path) -> List[Tuple[str, str]]:
    """Every config dir in use: ~/.claude, ~/.codex, ~/.gemini/config, plus each existing real directory directly under
    home named .claude-<name> or .codex-<name> (another account, selected with CLAUDE_CONFIG_DIR or CODEX_HOME)."""
    extra: List[Tuple[str, str]] = []
    try:
        names = sorted(os.listdir(home))
    except OSError:
        names = []
    for name in names:
        for kind in ("claude", "codex"):
            if name != "." + kind and ACCOUNT_DIR[kind].fullmatch(name):
                try:
                    if stat.S_ISDIR(os.lstat(home / name).st_mode):
                        extra.append((kind, name))
                except OSError:
                    pass
    return [("claude", ".claude"), *[e for e in extra if e[0] == "claude"], ("codex", ".codex"),
            *[e for e in extra if e[0] == "codex"], ("agy", ".gemini/config")]


def _custody(fd: int, shown: str, uid: int) -> None:
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid or st.st_mode & 0o022:
        raise _error(f"{shown} must be your own directory, not group- or world-writable (chmod go-w); nothing installed")


def _walk(home_fd: int, rel: str, uid: int, *, create: bool) -> Optional[int]:
    """fd for home/rel, one component at a time with O_NOFOLLOW; each one ours and not group/world-writable.
    Missing components: None, or created 0700 when create is set."""
    fd = os.dup(home_fd)
    shown = "~"
    try:
        for part in rel.split("/"):
            shown += "/" + part
            try:
                nfd = os.open(part, _DIR, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    os.close(fd)
                    return None
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                nfd = os.open(part, _DIR, dir_fd=fd)
            except OSError as exc:
                raise _error(f"{shown} is a symlink, not a directory, or unreadable ({exc.strerror}); nothing installed") from None
            os.close(fd)
            fd = nfd
            _custody(fd, shown, uid)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read_mode(dfd: int, name: str, shown: str, uid: int, cap: int = MAX_CONFIG_BYTES) -> Tuple[Optional[bytes], int]:
    """(bytes, permission bits) of our own regular file, opened without blocking and read bounded; (None, 0) if absent."""
    try:
        fd = os.open(name, _FILE, dir_fd=dfd)
    except FileNotFoundError:
        return None, 0
    except OSError as exc:
        raise _error(f"cannot read {shown} ({exc.strerror}); nothing installed") from None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != uid or st.st_mode & 0o022 or st.st_size > cap:
            raise _error(f"{shown} must be your own regular file, not group- or world-writable (chmod go-w); "
                         "nothing installed")
        body = fh.read(cap + 1)
    if len(body) > cap:
        raise _error(f"{shown} is larger than {cap} bytes; nothing installed")
    return body, stat.S_IMODE(st.st_mode)


def _read(dfd: int, name: str, shown: str, uid: int, cap: int = MAX_CONFIG_BYTES) -> Optional[bytes]:
    return _read_mode(dfd, name, shown, uid, cap)[0]


def _write(dfd: int, name: str, body: bytes, mode: int) -> None:
    tmp = f".{name}.{os.getpid()}.{os.urandom(6).hex()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                 0o600, dir_fd=dfd)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
            fh.flush()
            os.fchmod(fh.fileno(), mode)
            os.fsync(fh.fileno())
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        os.fsync(dfd)
    finally:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except FileNotFoundError:
            pass


def install(env: Any) -> List[Dict[str, str]]:
    """Install the pinned hook into ~/.local/bin and merge its start hook into every config dir in use. Everything
    is read and checked before anything is written; unchanged files are left alone. Never restarts anything."""
    import steer_setup
    body = hook_bytes(env.paths.repo_dir)
    home = env.paths.home
    uid = env.uid
    home_fd = steer_setup._open_custody_chain(home, home, uid, create=False)
    if home_fd is None:
        raise _error("home directory is missing; nothing installed")
    fds: List[int] = []
    try:
        _custody(home_fd, "~", uid)
        targets = config_targets(home)
        plan: List[Tuple[str, str, bytes, int, Optional[bytes], int]] = []
        bin_fd = _walk(home_fd, ".local/bin", uid, create=False)
        if bin_fd is not None:
            fds.append(bin_fd)
        old, old_mode = (_read_mode(bin_fd, HOOK_NAME, "~/.local/bin/" + HOOK_NAME, uid) if bin_fd is not None
                         else (None, 0))
        plan.append((".local/bin", HOOK_NAME, body, 0o755, old, old_mode))
        for kind, rel in targets:
            dfd = _walk(home_fd, rel, uid, create=False)
            if dfd is not None:
                fds.append(dfd)
            name = HOOK_FILE[kind]
            shown = f"~/{rel}/{name}"
            raw, raw_mode = _read_mode(dfd, name, shown, uid) if dfd is not None else (None, 0)
            try:
                data = json.loads(raw.decode("utf-8")) if raw is not None else {}
            except (UnicodeDecodeError, ValueError):
                raise _error(f"{shown} is not valid JSON; nothing installed") from None
            new = (json.dumps(merge_hooks(data, kind, hook_command(home, kind)), indent=2) + "\n").encode("utf-8")
            plan.append((rel, name, new, 0o600, raw, raw_mode))
        steps: List[Dict[str, str]] = []
        for rel, name, new, mode, raw, raw_mode in plan:  # write phase
            shown = f"~/{rel}/{name}"
            # The helper must also be executable; a config file only needs the right content.
            if raw == new and (mode != 0o755 or raw_mode == mode):
                steps.append({"id": "herdr.recovery", "action": "kept", "detail": shown})
                continue
            dfd = _walk(home_fd, rel, uid, create=True)
            try:
                # Planned from an earlier read: never replace a file someone changed since (their edit would be lost).
                if _read(dfd, name, shown, uid) != raw:
                    raise _error(f"{shown} changed while installing; rerun steer init --herdr-recovery")
                _write(dfd, name, new, mode)
            finally:
                os.close(dfd)
            action = "updated" if raw is not None and raw != new else "mode fixed" if raw is not None else "created"
            steps.append({"id": "herdr.recovery", "action": action, "detail": shown})
        return steps
    finally:
        for fd in fds:
            os.close(fd)
        os.close(home_fd)


# ---- doctor ----


def _hook_state(home_fd: int, home: Path, kind: str, rel: str, uid: int) -> str:
    """yes, no, stale-clear, absent (that CLI is not set up under this account) or unsafe. Read through the same
    no-follow walk as init, nonblocking and bounded."""
    try:
        dfd = _walk(home_fd, rel, uid, create=False)
        if dfd is None:
            return "absent"
        try:
            raw = _read(dfd, HOOK_FILE[kind], f"~/{rel}/{HOOK_FILE[kind]}", uid)
        finally:
            os.close(dfd)
        data = json.loads(raw.decode("utf-8")) if raw is not None else {}
        command = hook_command(home, kind)
        if kind == "agy":
            want = merge_hooks({}, "agy", command)["hc-native-recovery"]
            return "yes" if data.get("hc-native-recovery") == want else "no"
        hooks = data.get("hooks", {})
        if stale_clear(hooks, command):
            return "stale-clear"
        return "yes" if unconditional_start(hooks.get("SessionStart"), command) else "no"
    except Exception:  # noqa: BLE001  (SetupError from the walk, OSError, JSON and shape errors: all unusable)
        return "unsafe"


def _helper_state(home_fd: int, uid: int, body: bytes) -> str:
    """yes when ~/.local/bin/hc-osc7577 is our regular 0755 file with the pinned bytes; else absent, not-executable,
    stale (other bytes) or unsafe."""
    try:
        dfd = _walk(home_fd, ".local/bin", uid, create=False)
        if dfd is None:
            return "absent"
        try:
            raw, mode = _read_mode(dfd, HOOK_NAME, "~/.local/bin/" + HOOK_NAME, uid)
        finally:
            os.close(dfd)
    except Exception:  # noqa: BLE001  (SetupError from the walk or the read, OSError)
        return "unsafe"
    if raw is None:
        return "absent"
    if raw != body:
        return "stale"
    return "yes" if mode == 0o755 else "not-executable"


def _process(proc_root: Path, pid: Any, uid: int) -> Tuple[int, int]:
    """(start time, parent pid) of a live process owned by uid."""
    if type(pid) is not int or pid <= 0:
        raise ValueError("bad pid")
    path = proc_root / str(pid)
    if path.stat().st_uid != uid:
        raise ValueError("foreign process")
    fields = (path / "stat").read_text().rsplit(")", 1)[1].split()
    if fields[0] in ("Z", "X"):
        raise ValueError("dead process")
    return int(fields[19]), int(fields[1])


def _normalize_account(kind: str, value: Any, home: Path) -> Optional[str]:
    """An account dir as a record spells it, or None for the CLI's default account."""
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("~/"):
        value = str(home) + value[1:]
    value = value.rstrip("/") or "/"
    return None if value == f"{home}/.{kind}" else value


def launch_identity(words: Any, environ: Optional[Dict[str, str]], home: Path, *,
                    allow_shell: bool = False) -> Optional[Tuple[str, Optional[str]]]:
    """(cli, account) a launch argv runs: after an optional `/usr/bin/env K=V ...` prefix and a node/bun
    interpreter, the CLI it names and its account variable. None for a shell or anything naming no CLI."""
    if not isinstance(words, list) or not words or not all(isinstance(w, str) for w in words):
        return None
    env = dict(environ or {})
    rest = list(words)
    if rest[0] == ENV:
        rest = rest[1:]
        while rest and "=" in rest[0] and not rest[0].startswith("-"):
            key, _, value = rest[0].partition("=")
            env[key] = value
            rest = rest[1:]
    if not rest or (Path(rest[0]).name in SHELLS and not allow_shell):
        return None
    kind = next((CLI_NAMES[Path(w).name] for w in rest[:4] if Path(w).name in CLI_NAMES), None)
    if kind is None:
        return None
    return kind, _normalize_account(kind, env.get(ACCOUNT_VARS.get(kind, "")), home)


def record_identity(argv: List[str], home: Path) -> Tuple[str, Optional[str]]:
    if argv[0] == ENV:
        return argv[2], _normalize_account(argv[2], argv[1].partition("=")[2], home)
    return argv[0], None


def _proc_words(proc_root: Path, pid: int, name: str) -> List[str]:
    fd = os.open(proc_root / str(pid) / name, _FILE)
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(MAX_PROC_BYTES + 1)
    if len(data) > MAX_PROC_BYTES:
        raise ValueError("oversized process field")
    return [w.decode("utf-8") for w in data.rstrip(b"\0").split(b"\0")]


def process_identity(proc_root: Path, pid: int, uid: int, home: Path) -> Optional[Tuple[str, Optional[str]]]:
    """(cli, account) of a live process of ours: its command line, and only its own account variable from its
    environment (nothing else is read out or kept)."""
    if (proc_root / str(pid)).stat().st_uid != uid:
        raise ValueError("foreign process")
    ident = launch_identity(_proc_words(proc_root, pid, "cmdline"), {}, home, allow_shell=True)
    if ident is None:
        return None
    var = ACCOUNT_VARS.get(ident[0])
    value = None
    if var:
        for word in _proc_words(proc_root, pid, "environ"):
            key, equal, val = word.partition("=")
            if equal and key == var:
                value = val
    return ident[0], _normalize_account(ident[0], value, home)


def expected_identity(term: Dict[str, Any], role: Optional[Dict[str, Any]],
                      home: Path) -> Tuple[Optional[Tuple[str, Optional[str]]], Optional[str]]:
    """What this terminal is meant to run, known without its record: its launch argv, or once that has become a
    shell after a recovery, its hc-boot manifest role. (None, None) when neither names a CLI."""
    ident = launch_identity(term.get("argv"), {}, home)
    if ident is not None:
        return ident, "launch"
    if isinstance(role, dict):
        env = role.get("env") if isinstance(role.get("env"), dict) else {}
        ident = launch_identity(role.get("argv"), env, home)
        if ident is not None:
            return ident, "manifest"
    return None, None


def registered(term: Dict[str, Any], accept: Any, home: Path, uid: int, proc_root: Path = Path("/proc"),
               role: Optional[Dict[str, Any]] = None) -> Optional[List[str]]:
    """The record that makes this live kept terminal recoverable, or None: exactly what the hook emits (accept), owned
    by a live process of ours inside the terminal's own tree whose command line is that CLI, and matching the
    terminal's CLI and account (default included) from its launch argv, its manifest role, or with neither, the live
    owner. The same rule as the reviewed native-recovery installer."""
    if not isinstance(term, dict) or term.get("state") != "live" or term.get("keep") is not True:
        return None
    resume = term.get("resume")
    if not isinstance(resume, dict) or not isinstance(resume.get("words"), dict):
        return None
    try:
        root = resume["root"]
        if root["pid"] != term["pid"] or _process(proc_root, root["pid"], uid)[0] != root["start"]:
            return None
        expected, _ = expected_identity(term, role, home)
        for word in resume["words"].values():
            record = word.get("record") if isinstance(word, dict) else None
            if not isinstance(record, dict) or record.get("gone_since") is not None:
                continue
            argv, owner = record["argv"], record["owner"]
            if not accept(argv):
                continue
            if _process(proc_root, owner["pid"], uid)[0] != owner["start"]:
                continue
            actual = process_identity(proc_root, owner["pid"], uid, home)
            want = expected if expected is not None else actual
            if want is None or record_identity(argv, home) != want or actual != want:
                continue
            pid = owner["pid"]
            for _ in range(128):
                if pid == root["pid"]:
                    return argv
                if pid <= 1:
                    break
                pid = _process(proc_root, pid, uid)[1]
    except (KeyError, TypeError, ValueError, OSError, IndexError, UnicodeDecodeError):
        return None
    return None


def _boot_roles(home_fd: int, uid: int) -> Dict[str, Dict[str, Any]]:
    """Enabled roles of an hc-boot manifest (~/.config/herdr-core/boot.json) by name; {} when there is none or it is
    unreadable (the launch argv or the live owner then decides)."""
    try:
        dfd = _walk(home_fd, ".config/herdr-core", uid, create=False)
        if dfd is None:
            return {}
        try:
            raw = _read(dfd, "boot.json", "~/.config/herdr-core/boot.json", uid)
        finally:
            os.close(dfd)
        roles = json.loads(raw.decode("utf-8"))["roles"] if raw is not None else []
        return {r["name"]: r for r in roles
                if isinstance(r, dict) and isinstance(r.get("name"), str) and r.get("enabled", True) is True}
    except Exception:  # noqa: BLE001
        return {}


def _registry(env: Any) -> Optional[List[Dict[str, Any]]]:
    """Herdr's private terminal registry (owner-only state dir), parsed; never printed. None when unreadable."""
    environ = getattr(env, "environ", {}) or {}
    state = Path(environ.get("XDG_STATE_HOME") or env.paths.home / ".local/state")
    session = environ.get("HC_SESSION") or "default"
    if not state.is_absolute() or not re.fullmatch(r"[A-Za-z0-9_-]+", session):
        return None
    directory = state / "herdr-core" / session
    try:
        st = os.lstat(directory)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != env.uid or st.st_mode & 0o077:
            return None
        dfd = os.open(directory, _DIR)
        try:
            raw = _read(dfd, "terminals.json", "the Herdr registry", env.uid, cap=MAX_REGISTRY_BYTES)
        finally:
            os.close(dfd)
        terms = json.loads(raw.decode("utf-8"))["terminals"] if raw is not None else None
    except Exception:  # noqa: BLE001  (SetupError from _read, OSError, JSON and shape errors)
        return None
    if isinstance(terms, dict):
        terms = list(terms.values())
    return [t for t in terms if isinstance(t, dict)] if isinstance(terms, list) else None


def doctor_checks(env: Any) -> List[Dict[str, str]]:
    """herdr.recovery (helper and an unconditional start hook in every config dir in use) and hc.recovery.<terminal>
    for every live kept terminal. Never executes anything but the pinned bytes it verified."""
    import steer_setup
    check = steer_setup.check
    home = env.paths.home
    try:
        body = hook_bytes(env.paths.repo_dir)
        validator = hook_validator(body)  # the bytes just hashed, never a second open
    except steer_setup.SetupError as exc:
        return [check("herdr.recovery", "warn", str(exc), "update this Steer checkout to a release that ships hc-osc7577")]
    try:
        home_fd = steer_setup._open_custody_chain(home, home, env.uid, create=False)
    except steer_setup.SetupError as exc:  # a report, never a crash: init refuses the same home with its fix
        return [check("herdr.recovery", "warn", f"cannot check the recovery hook: {exc}", "chmod go-w ~")]
    if home_fd is None:
        return [check("herdr.recovery", "warn", "home directory is missing", "steer init --herdr-recovery")]
    try:
        _custody(home_fd, "~", env.uid)
    except steer_setup.SetupError as exc:
        os.close(home_fd)
        return [check("herdr.recovery", "warn", f"cannot check the recovery hook: {exc}", "chmod go-w ~")]
    try:
        helper = _helper_state(home_fd, env.uid, body)
        states = {f"~/{rel}": _hook_state(home_fd, home, kind, rel, env.uid) for kind, rel in config_targets(home)}
        roles = _boot_roles(home_fd, env.uid)
    finally:
        os.close(home_fd)
    broken = ([f"~/.local/bin/{HOOK_NAME} {helper}"] if helper in ("not-executable", "stale", "unsafe") else []) + \
        [f"{d} {s}" for d, s in states.items() if s in ("stale-clear", "unsafe")]
    gaps = (["~/.local/bin (helper absent)"] if helper == "absent" else []) + [d for d, s in states.items() if s == "no"]
    if broken:
        # Installed but unusable: a 0600 or altered helper never runs, a stale --clear wipes the record at shutdown.
        out = [check("herdr.recovery", "fail", "recovery hook unusable: " + ", ".join(broken), "steer init --herdr-recovery")]
    elif gaps:
        out = [check("herdr.recovery", "warn", f"recovery hook missing in {', '.join(gaps)}: kept agents come back as a "
                     "shell after a reboot", "steer init --herdr-recovery")]
    else:
        out = [check("herdr.recovery", "pass", "recovery hook in " + ", ".join(d for d, s in states.items() if s == "yes"))]
    terms = _registry(env)
    if terms is None:
        out.append(check("hc.recovery", "warn", "cannot read Herdr's terminal registry (missing, not private, or unknown format)",
                         "hc server status; the registry dir must be yours and mode 0700"))
        return out
    accept_fn = validator["accepted_record"]
    accept = lambda argv: accept_fn(argv, str(home))  # noqa: E731
    proc_root = getattr(env, "proc_root", Path("/proc"))
    for term in sorted((t for t in terms if t.get("state") == "live" and t.get("keep") is True),
                       key=lambda t: str(t.get("name"))):
        name = term.get("name") if isinstance(term.get("name"), str) and NAME_RE.fullmatch(term["name"]) else "unnamed"
        argv = registered(term, accept, home, env.uid, proc_root, roles.get(name))
        if argv is not None:
            # Describe the record that passed, never another one in the same terminal.
            program, account = record_identity(argv, home)
            var = ACCOUNT_VARS[program] if account else ""
            out.append(check(f"hc.recovery.{name}", "pass",
                             f"kept and registered: a reboot resumes {program}" + (f" ({var})" if var else "")))
        else:
            out.append(check(f"hc.recovery.{name}", "warn", "kept but no resume record: a reboot brings it back as a shell",
                             fix_line(name)))
    return out
