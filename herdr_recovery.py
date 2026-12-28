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
import tomllib
import shlex
import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
HOOK_NAME = "hc-osc7577"
# The reviewed hook (pinned like --herdr-skill). A different file is never installed or run.
HOOK_SHA256 = "36accd4e09f5a2df2a515946d9f4731ac101c79793e33a49f9dad5f5c43caec6"
MAX_CONFIG_BYTES = 256 * 1024
MAX_REGISTRY_BYTES = 8 * 1024 * 1024
ACCOUNT_DIR = {"claude": re.compile(r"\.claude(-[a-z0-9]{1,32})?\Z"), "codex": re.compile(r"\.codex(-[a-z0-9]{1,32})?\Z")}
ACCOUNT_VARS = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
HOOK_FILE = {"claude": "settings.json", "codex": "hooks.json", "agy": "hooks.json"}
NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,32}\Z")
ENV = "/usr/bin/env"
SHELLS = frozenset({"sh", "bash", "dash", "zsh", "fish", "ksh", "mksh", "tcsh", "csh", "nu", "pwsh"})
# A CLI is its program (the executable, or argv[0] of a launch), or a node/bun launcher whose first argument is the
# CLI's npm entry file. Argument text is never searched: `bash -c 'echo codex'` names no CLI, and an option before the
# script (a -r/--require/--import preload, an -e eval) makes the program unknown.
PROGRAMS = {"claude": "claude", "codex": "codex", "agy": "agy", "antigravity": "agy"}
LAUNCHERS = frozenset({"node", "nodejs", "bun"})
ENTRIES = {"/node_modules/@anthropic-ai/claude-code/cli.js": "claude", "/node_modules/@openai/codex/bin/codex.js": "codex"}
MANAGED_DIR = Path("/etc/claude-code")  # Claude Code's managed settings on Linux
UNCONDITIONAL_MATCHERS = (None, "", "*")
MAX_PROC_BYTES = 1024 * 1024
_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


LINUX_ONLY = ("--herdr-recovery installs a hook that finds the agent's terminal through Linux /proc, so it is Linux-only; "
              "on {system} Steer installs no CLI hooks: Herdr's --keep restores the terminal, and the agent resumes only "
              "if it recorded how. Nothing installed")


def fix_line(name: str, system: str = sys.platform) -> str:
    """The one fix for a kept terminal that is not provably ready (doctor names why), or one already at a bare shell.
    Off Linux the recovery hook does not apply, so the fix is the restart alone."""
    shown = name if NAME_RE.fullmatch(name or "") else "that terminal"
    restart = (f"restart the agent in {shown} with its launch flags plus "
               "claude --continue (codex resume --last, agy --continue)")
    return f"steer init --herdr-recovery, then {restart}" if system.startswith("linux") else restart


CLAUDE_TRUST_UNVERIFIED = "Claude has not trusted the resume folder"


def _display_path(path: Path, home: Path) -> str:
    """Shorten a path under home to ~/..., stripping control characters and bounding length."""
    try:
        rel = path.relative_to(home)
        raw = "~" if str(rel) == "." else f"~/{rel}"
    except ValueError:
        raw = str(path)
    clean = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in raw)
    return clean if len(clean) <= 120 else "..." + clean[-117:]


def doctor_fix_line(name: str, why: str, *, helper: str) -> str:
    """Targeted doctor hint for an unverified kept terminal — avoids suggesting steer init --herdr-recovery when it cannot help."""
    shown = name if NAME_RE.fullmatch(name or "") else "that terminal"
    if why.endswith("readiness is not modelled"):
        return "no action needed: Steer does not model this CLI's resume readiness yet"
    if why == CODEX_UNVERIFIED:
        return "expected: Codex hook readiness cannot be proven read-only; keep a host boot fallback if unattended startup is required"
    if why.startswith(CLAUDE_TRUST_UNVERIFIED):
        return (f"once {shown} is idle, confirm its resume folder and Claude profile match your intent, then resume "
                "that session in that folder and accept Claude's trust prompt (do not hand-edit .claude.json)")
    if helper == "yes" and why == "no resume record":
        return f"hook is installed; start a fresh session in {shown} (claude --continue / codex resume --last) so it emits a resume record"
    return fix_line(name)


def _error(message: str, *, reason: str = "", target: str = "") -> Exception:
    import steer_setup
    exc = steer_setup.SetupError("herdr recovery: " + message)
    exc.recovery_reason = reason
    exc.recovery_target = target
    return exc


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
    if not stat.S_ISDIR(st.st_mode):
        raise _error(f"{shown} must be your own directory, not group- or world-writable (chmod go-w); nothing installed",
                     reason="not a directory", target=shown)
    if st.st_uid != uid:
        raise _error(f"{shown} must be your own directory, not group- or world-writable (chmod go-w); nothing installed",
                     reason="wrong owner", target=shown)
    if st.st_mode & 0o022:
        raise _error(f"{shown} must be your own directory, not group- or world-writable (chmod go-w); nothing installed",
                     reason="group/world-writable", target=shown)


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
                raise _error(f"{shown} is a symlink, not a directory, or unreadable ({exc.strerror}); nothing installed",
                             reason="symlink or unreadable", target=shown) from None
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
        raise _error(f"cannot read {shown} ({exc.strerror}); nothing installed",
                     reason="symlink or unreadable", target=shown) from None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise _error(f"{shown} must be your own regular file, not group- or world-writable (chmod go-w); "
                         "nothing installed", reason="not a regular file", target=shown)
        if st.st_uid != uid:
            raise _error(f"{shown} must be your own regular file, not group- or world-writable (chmod go-w); "
                         "nothing installed", reason="wrong owner", target=shown)
        if st.st_mode & 0o022:
            raise _error(f"{shown} must be your own regular file, not group- or world-writable (chmod go-w); "
                         "nothing installed", reason="group/world-writable", target=shown)
        if st.st_size > cap:
            raise _error(f"{shown} is larger than {cap} bytes; nothing installed",
                         reason="file too large", target=shown)
        body = fh.read(cap + 1)
    if len(body) > cap:
        raise _error(f"{shown} is larger than {cap} bytes; nothing installed",
                     reason="file too large", target=shown)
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
    if env.system != "Linux":
        raise _error(LINUX_ONLY.format(system=env.system))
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
        notes: List[Dict[str, str]] = []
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
            off = profile_off(kind, home, home / rel) if kind in ("claude", "codex") else None
            if off:
                notes.append({"id": "herdr.recovery", "action": "hooks disabled",
                              "detail": f"~/{rel}: {off}; left as is, hooks will not run until you change it"})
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
        return steps + notes
    finally:
        for fd in fds:
            os.close(fd)
        os.close(home_fd)


# ---- doctor ----


def _unsafe_info(exc: Exception, scope: str, default_target: str) -> Tuple[str, Optional[str]]:
    """Safe, fixed reason suffix and optional chmod go-w target for an unsafe hook or helper check."""
    reason = getattr(exc, "recovery_reason", "")
    target = getattr(exc, "recovery_target", "") or default_target
    if not reason:
        if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError)):
            reason = "invalid JSON"
        elif isinstance(exc, (AttributeError, TypeError, ValueError)):
            reason = "unexpected hook format"
        else:
            reason = "unreadable"
    chmod_target = target if reason == "group/world-writable" else None
    note = f"{reason}" if target == scope else f"{target}: {reason}"
    return f" ({note})", chmod_target


def _hook_state_detail(home_fd: int, home: Path, kind: str, rel: str, uid: int) -> Tuple[str, str, Optional[str]]:
    """(state, unsafe_note, chmod_target). Reads through the same no-follow walk as init, nonblocking and bounded."""
    scope = f"~/{rel}"
    file_target = f"{scope}/{HOOK_FILE[kind]}"
    try:
        dfd = _walk(home_fd, rel, uid, create=False)
        if dfd is None:
            return "absent", "", None
        try:
            raw = _read(dfd, HOOK_FILE[kind], file_target, uid)
        finally:
            os.close(dfd)
        data = json.loads(raw.decode("utf-8")) if raw is not None else {}
        if not isinstance(data, dict):
            raise ValueError("root not object")
        command = hook_command(home, kind)
        if kind == "agy":
            want = merge_hooks({}, "agy", command)["hc-native-recovery"]
            return ("yes" if data.get("hc-native-recovery") == want else "no"), "", None
        hooks = data.get("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError("hooks not object")
        if stale_clear(hooks, command):
            return "stale-clear", "", None
        has_hook = unconditional_start(hooks.get("SessionStart"), command)
        if kind in ("claude", "codex") and profile_off(kind, home, home / rel):
            return ("installed-disabled" if has_hook else "uninstalled-disabled"), "", None  # never changed by Steer
        return ("yes" if has_hook else "no"), "", None
    except Exception as exc:  # noqa: BLE001  (SetupError from the walk, OSError, JSON and shape errors: all unusable)
        note, chmod_target = _unsafe_info(exc, scope, file_target)
        return "unsafe", note, chmod_target


def _helper_state_detail(home_fd: int, uid: int, body: bytes) -> Tuple[str, str, Optional[str]]:
    """(state, unsafe_note, chmod_target) for ~/.local/bin/hc-osc7577."""
    scope = "~/.local/bin/" + HOOK_NAME
    try:
        dfd = _walk(home_fd, ".local/bin", uid, create=False)
        if dfd is None:
            return "absent", "", None
        try:
            raw, mode = _read_mode(dfd, HOOK_NAME, scope, uid)
        finally:
            os.close(dfd)
    except Exception as exc:  # noqa: BLE001  (SetupError from the walk or the read, OSError)
        note, chmod_target = _unsafe_info(exc, scope, scope)
        return "unsafe", note, chmod_target
    if raw is None:
        return "absent", "", None
    if raw != body:
        return "stale", "", None
    return ("yes" if mode == 0o755 else "not-executable"), "", None


def _helper_state(home_fd: int, uid: int, body: bytes) -> str:
    """yes when ~/.local/bin/hc-osc7577 is our regular 0755 file with the pinned bytes; else absent, not-executable,
    stale (other bytes) or unsafe."""
    return _helper_state_detail(home_fd, uid, body)[0]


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


def entry_of(script: Any) -> Optional[str]:
    """The CLI an npm entry path belongs to, or None."""
    return next((kind for suffix, kind in ENTRIES.items() if isinstance(script, str) and script.endswith(suffix)), None)


def program_of(words: List[str]) -> Optional[str]:
    """The CLI a command line runs: its program's name, or a node/bun launcher whose first argument is a known npm
    entry. None for anything else: shells, other scripts, and any option before the script."""
    if not words:
        return None
    name = Path(words[0]).name
    if name in PROGRAMS:
        return PROGRAMS[name]
    if name in LAUNCHERS and len(words) > 1 and not words[1].startswith("-"):
        return entry_of(words[1])
    return None


def _launch(words: Any, environ: Optional[Dict[str, str]], home: Path) -> Optional[Tuple[str, Optional[str], bool]]:
    """(cli, account, explicit) of a launch argv after an optional `/usr/bin/env [-u K ...] [K=V ...]` prefix; explicit
    says the account variable was given or cleared. None when the program is not a CLI."""
    if not isinstance(words, list) or not words or not all(isinstance(w, str) for w in words):
        return None
    env = dict(environ or {})
    rest = list(words)
    if rest[0] == ENV:
        rest = rest[1:]
        while len(rest) > 1 and rest[0] == "-u":
            env[rest[1]] = ""  # cleared: the default account, said explicitly
            rest = rest[2:]
        while rest and "=" in rest[0] and not rest[0].startswith("-"):
            key, _, value = rest[0].partition("=")
            env[key] = value
            rest = rest[1:]
    kind = program_of(rest)
    if kind is None:
        return None
    var = ACCOUNT_VARS.get(kind, "")
    return kind, _normalize_account(kind, env.get(var), home), var in env


def record_identity(argv: List[str], home: Path) -> Tuple[str, Optional[str]]:
    """(cli, account) of an accepted record, whatever its env prefix also carries (a role name)."""
    kind, account, _ = _launch(argv, {}, home)
    return kind, account


def _proc_words(proc_root: Path, pid: int, name: str) -> List[str]:
    fd = os.open(proc_root / str(pid) / name, _FILE)
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(MAX_PROC_BYTES + 1)
    if len(data) > MAX_PROC_BYTES:
        raise ValueError("oversized process field")
    return [w.decode("utf-8") for w in data.rstrip(b"\0").split(b"\0")]


def _pgroups(proc_root: Path, pid: int) -> Tuple[int, int]:
    """(process group, terminal foreground process group) of a live process."""
    fields = (proc_root / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[2]), int(fields[5])


def _hidden_name(proc_root: Path, pid: int) -> Optional[str]:
    """The program name of a process whose executable the kernel hides from its own user: the basename of argv[0],
    only when the kernel's own name for the process (comm, at most 15 characters) agrees with it. None otherwise.

    A process that sets PR_SET_DUMPABLE=0 (Codex 0.177.3 does) answers EACCES for /proc/<pid>/exe, cwd, environ and
    fd even to the same user, while cmdline, comm and stat stay readable. Both names can be set by the process
    itself, so this is weaker evidence than the executable: it is read only after that EACCES, and callers still
    require the process to be ours and the name to be an allowlisted CLI."""
    words = _proc_words(proc_root, pid, "cmdline")
    name = Path(words[0]).name if words and words[0] else ""
    comm = _proc_words(proc_root, pid, "comm")[0].rstrip("\n")
    return name if name and comm == name[:15] else None


def _exe_name(proc_root: Path, pid: int) -> Optional[str]:
    """The basename of a live process's executable; for a process that hides it (EACCES), _hidden_name."""
    try:
        exe = os.readlink(proc_root / str(pid) / "exe")
    except PermissionError:
        return _hidden_name(proc_root, pid)
    return Path(exe[: -len(" (deleted)")] if exe.endswith(" (deleted)") else exe).name


def exe_program(proc_root: Path, pid: int) -> Optional[str]:
    """The CLI a live process actually runs, from its executable: claude, codex, agy/antigravity (native builds,
    including Claude's versions/<n> layout and an Antigravity binary its updater renamed aside while it ran), or a
    node/bun executable whose first argument is the npm entry file of Claude Code or Codex, resolved against that
    process's own cwd. A process that hides its executable (EACCES) is named by _hidden_name instead, and then only
    as a native CLI: a launcher's script cannot be resolved without its cwd, which the kernel hides too."""
    try:
        exe = os.readlink(proc_root / str(pid) / "exe")
    except PermissionError:
        return PROGRAMS.get(_hidden_name(proc_root, pid) or "")
    deleted = exe.endswith(" (deleted)")
    if deleted:  # upgraded in place while running: still that program
        exe = exe[: -len(" (deleted)")]
    path = Path(exe)
    if path.name in PROGRAMS:
        return PROGRAMS[path.name]
    if path.parent.name == "versions" and path.parent.parent.name == "claude":
        return "claude"
    # Antigravity's updater renames the running binary to antigravity.<digits>.old in its versioned install dir
    # (antigravity-cli/<version>/); only that live, deleted file counts, never an .old file still on disk.
    if (deleted and re.fullmatch(r"antigravity\.[0-9]{10,20}\.old", path.name)
            and path.parent.parent.name == "antigravity-cli"):
        return "agy"
    if path.name in LAUNCHERS:
        words = _proc_words(proc_root, pid, "cmdline")
        if len(words) < 2 or words[1].startswith("-"):
            return None  # an option first (a preload, an eval): what runs is not identifiable
        script = os.path.realpath(os.path.join(os.readlink(proc_root / str(pid) / "cwd"), words[1]))
        return entry_of(script) if os.path.isfile(script) else None
    return None


def _children(proc_root: Path, pid: int) -> List[int]:
    try:
        return [int(c) for c in (proc_root / str(pid) / "task" / str(pid) / "children").read_text().split()]
    except (OSError, ValueError):
        return []


_NO_ACCOUNT: Any = object()


def agent_process(proc_root: Path, pid: int, uid: int) -> Optional[Tuple[int, str]]:
    """(pid, cli) of the agent a live process of ours really runs: itself, or for a shell its live agent child."""
    if (proc_root / str(pid)).stat().st_uid != uid:
        raise ValueError("foreign process")
    kind = exe_program(proc_root, pid)
    if kind is not None:
        return pid, kind
    if _exe_name(proc_root, pid) in SHELLS:
        for child in _children(proc_root, pid):
            if (proc_root / str(child)).stat().st_uid == uid:
                kind = exe_program(proc_root, child)
                if kind is not None:
                    return child, kind
    return None


def process_identity(proc_root: Path, pid: int, uid: int, home: Path, root_pid: Optional[int] = None, *,
                     hidden_account: Any = _NO_ACCOUNT) -> Optional[Tuple[str, Optional[str]]]:
    """(cli, account) of the agent a live process of ours really runs, or None. The program comes from the executable,
    never from argument text; a shell counts only through a live agent child. With root_pid, the agent must be in that
    terminal's foreground process group. The account is that process's own account variable (nothing else is read
    out or kept). When the agent hides its environment from its own user (EACCES, see _hidden_name), the account is
    hidden_account when the caller gives one, else the PermissionError stands."""
    found = agent_process(proc_root, pid, uid)
    if found is None:
        return None
    agent, kind = found
    if root_pid is not None and _pgroups(proc_root, agent)[0] != _pgroups(proc_root, root_pid)[1]:
        return None  # not the terminal's foreground program
    var = ACCOUNT_VARS.get(kind)
    value = None
    if var:
        try:
            words = _proc_words(proc_root, agent, "environ")
        except PermissionError:
            if hidden_account is _NO_ACCOUNT:
                raise
            return kind, hidden_account
        for word in words:
            key, equal, val = word.partition("=")
            if equal and key == var:
                value = val
    return kind, _normalize_account(kind, value, home)


def expected_identity(term: Dict[str, Any], role: Optional[Dict[str, Any]],
                      home: Path) -> Tuple[Optional[Tuple[str, Optional[str]]], Optional[str]]:
    """What this terminal is meant to run, known without its record: its launch argv (with the account from its
    hc-boot role when the launch names the CLI but not the account), or once that has become a shell after a recovery,
    the role itself. (None, None) when neither names a CLI."""
    env = role.get("env") if isinstance(role, dict) and isinstance(role.get("env"), dict) else {}
    manifest = _launch(role.get("argv"), env, home) if isinstance(role, dict) else None
    launch = _launch(term.get("argv"), {}, home)
    if launch is not None:
        kind, account, explicit = launch
        if not explicit and manifest is not None and manifest[0] == kind and manifest[2]:
            account = manifest[1]  # hc-boot may pass the account in its env rather than on the argv
        return (kind, account), "launch"
    if manifest is not None:
        return (manifest[0], manifest[1]), "manifest"
    return None, None


def read_settings(path: Path, cap: int = MAX_CONFIG_BYTES) -> Optional[Dict[str, Any]]:
    """A JSON settings file as a dict; None when absent. ValueError unless a bounded regular JSON object (opened
    without following a link or blocking)."""
    try:
        fd = os.open(path, _FILE)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("unreadable settings") from None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
            raise ValueError("unsafe settings")
        data = strict_json(fh.read(cap + 1))
    if not isinstance(data, dict):
        raise ValueError("settings must be an object")
    return data


def _unique_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("a duplicate key")  # the CLI may reject the file, or keep the other value
    return dict(pairs)


def _no_constant(name: str) -> Any:
    raise ValueError("a non-JSON constant " + name)


def _scalar_strings(value: Any) -> None:
    """ValueError (UnicodeEncodeError) when any key or string holds a lone surrogate, not a Unicode scalar."""
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, dict):
        for key, item in value.items():
            _scalar_strings(key)
            _scalar_strings(item)
    elif isinstance(value, list):
        for item in value:
            _scalar_strings(item)


def strict_json(raw: bytes) -> Any:
    """JSON decoded strictly: UTF-8, no duplicate keys, no NaN/Infinity, every string a run of Unicode scalars.
    ValueError otherwise (deep nesting included)."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_no_constant)
        _scalar_strings(data)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    return data


SOURCES = ("user", "project", "local")
# Flags that change which settings or hooks Claude loads beyond --setting-sources. hc-osc7577 never keeps them in a
# record; if one ever appears, readiness cannot be verified.
SETTINGS_FLAGS = frozenset({"--settings", "--bare", "--safe-mode", "--restricted"})
def setting_sources(argv: List[str]) -> Optional[frozenset]:
    """The settings sources the next launch from this Claude record loads (managed settings always load), or None when
    that cannot be read with certainty: a repeated or empty --setting-sources, an unknown source, or another flag that
    changes what loads."""
    words = list(argv)
    if any(w.partition("=")[0] in SETTINGS_FLAGS for w in words):
        return None
    found = [words[i + 1] if i + 1 < len(words) else "" for i, w in enumerate(words) if w == "--setting-sources"]
    if any(w.startswith("--setting-sources=") for w in words) or len(found) > 1:
        return None
    if not found:
        return frozenset(SOURCES)
    names = [n.strip() for n in found[0].split(",")]
    if not found[0] or not all(n in SOURCES for n in names):
        return None
    return frozenset(names)


def claude_layers(home: Path, config_dir: Any, cwd: Any = None,
                  managed: Optional[Path] = None) -> List[Tuple[str, Path, str]]:
    """Claude's settings layers, highest precedence first, as (scope, path, label): managed (managed-settings.d/*.json
    with the later file first, then managed-settings.json), the session cwd's .claude/settings.local.json (local) and
    .claude/settings.json (project), then the account's settings.json (user). ValueError when managed is unlistable."""
    managed = MANAGED_DIR if managed is None else Path(managed)
    drop = managed / "managed-settings.d"
    try:
        names = sorted(n for n in os.listdir(drop) if n.endswith(".json"))
    except FileNotFoundError:
        names = []
    except OSError:
        raise ValueError("managed settings unreadable") from None
    layers = [("managed", drop / n, "managed managed-settings.d/" + n) for n in reversed(names)]
    layers.append(("managed", managed / "managed-settings.json", "managed managed-settings.json"))
    if isinstance(cwd, str) and os.path.isabs(cwd):
        layers += [("local", Path(cwd) / ".claude/settings.local.json", "local .claude/settings.local.json"),
                   ("project", Path(cwd) / ".claude/settings.json", "project .claude/settings.json")]
    user = Path(config_dir) / "settings.json"
    shown = "~/" + str(user.relative_to(home)) if user.is_relative_to(home) else "the account settings.json"
    layers.append(("user", user, "user " + shown))
    return layers


def read_toml(path: Path) -> Optional[Dict[str, Any]]:
    """A TOML file as a dict; None when absent. ValueError when unreadable, not bounded and regular, or not TOML."""
    try:
        fd = os.open(path, _FILE)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("unreadable config") from None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CONFIG_BYTES:
            raise ValueError("unsafe config")
        try:
            return tomllib.loads(stream.read(MAX_CONFIG_BYTES + 1).decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            raise ValueError("invalid config") from None


class Unverified(Exception):
    """Readiness cannot be proven; the message says why."""


STATE_BYTES = 16 * 1024 * 1024  # Claude's .claude.json (trust entries) grows with use
_SHAPE_ERRORS = (KeyError, TypeError, ValueError, OSError, IndexError, UnicodeError, AttributeError, RecursionError)


def _ident(value: Any) -> Tuple[int, int]:
    if not isinstance(value, dict) or type(value.get("pid")) is not int or type(value.get("start")) is not int:
        raise Unverified("a resume record has an unknown shape")
    return value["pid"], value["start"]


def core_choice(resume: Any) -> Optional[Dict[str, Any]]:
    """The record herdr-core v0.1.23 would resume (resume.rs choice): among all records, drop any whose ancestors
    include another record's owner, then take the highest offset. None when there is no record; Unverified when a word
    has an unknown shape or two candidates tie."""
    words = resume.get("words") if isinstance(resume, dict) else None
    if not isinstance(words, dict):
        raise Unverified("the resume state has an unknown shape")
    records = []
    for word in words.values():
        if not isinstance(word, dict):
            raise Unverified("a resume record has an unknown shape")
        record = word.get("record")
        if record is None:
            continue
        if not isinstance(record, dict) or type(word.get("offset")) is not int or not isinstance(
                record.get("ancestors"), list):
            raise Unverified("a resume record has an unknown shape")
        records.append((word["offset"], record, {_ident(a) for a in record["ancestors"]}, _ident(record["owner"])))
    if not records:
        return None
    owners = {owner for _, _, _, owner in records}
    candidates = [(offset, record) for offset, record, ancestors, _ in records if not ancestors & owners]
    if not candidates:
        raise Unverified("no resume record is outermost")
    top = max(offset for offset, _ in candidates)
    chosen = [record for offset, record in candidates if offset == top]
    if len(chosen) != 1:
        raise Unverified("two resume records tie for the one core would resume")
    return chosen[0]


def resume_dir(record: Dict[str, Any]) -> str:
    """The folder core would resume this record in (resume/launch.rs): its reported_cwd, which must exist (core refuses
    a missing one) and be its own project root. Without one core falls back to other folders: not provable."""
    cwd = record.get("reported_cwd")
    if not isinstance(cwd, str) or not os.path.isabs(cwd) or os.path.normpath(cwd) != cwd:
        raise Unverified("the record has no plain absolute reported folder, so core would resume in another one")
    if not os.path.isdir(cwd):
        raise Unverified("the record's reported folder is missing, so core will not resume it")
    for parent in Path(cwd).parents:
        if os.path.lexists(parent / ".git"):
            raise Unverified("the resume folder is inside a project rooted above it")
    return cwd


def claude_ready(home: Path, account: Optional[str], cwd: str, argv: List[str], command: str) -> str:
    """The loaded settings layer that runs the hook for this Claude launch; Unverified otherwise. Proven only when the
    folder is trusted, every layer the launch loads is readable, the highest layer that sets disableAllHooks sets it
    false, nothing sets allowManagedHooksOnly, no loaded layer has a SessionEnd --clear, and one runs the hook at every
    SessionStart."""
    sources = setting_sources(argv)
    if sources is None:
        raise Unverified("its settings flags cannot be read")
    # Claude keeps its trust file beside ~/.claude only while CLAUDE_CONFIG_DIR is unset (see hc-osc7577).
    explicit_default = f"{ACCOUNT_VARS['claude']}={home}/.claude" in argv
    state = Path(account) / ".claude.json" if account else home / (".claude/.claude.json" if explicit_default else ".claude.json")
    state_label = _display_path(state, home)
    cwd_label = _display_path(Path(cwd), home)
    try:
        data = read_settings(state, STATE_BYTES)
    except (ValueError, UnicodeDecodeError):
        raise Unverified("Claude's trust file is unreadable") from None
    if data is None:
        raise Unverified(f"{CLAUDE_TRUST_UNVERIFIED} ({cwd_label}; {state_label} is absent)")
    projects = data.get("projects")
    entry = projects.get(cwd) if isinstance(projects, dict) else None
    if not isinstance(entry, dict):
        raise Unverified(f"{CLAUDE_TRUST_UNVERIFIED} ({cwd_label} not listed in {state_label})")
    if entry.get("hasTrustDialogAccepted") is not True:
        raise Unverified(f"{CLAUDE_TRUST_UNVERIFIED} ({cwd_label} not accepted in {state_label})")
    try:
        layers = claude_layers(home, Path(account) if account else home / ".claude", cwd)
    except ValueError:
        raise Unverified("managed settings unreadable") from None
    hooked: Optional[str] = None
    decided = False
    elsewhere: List[str] = []
    for scope, path, label in layers:
        loaded = scope == "managed" or scope in sources
        try:
            data = read_settings(path)
        except (ValueError, UnicodeDecodeError):
            if loaded:
                raise Unverified(label + " unreadable") from None
            continue
        if data is None:
            continue
        hooks = data.get("hooks", {})
        if not loaded:
            if isinstance(hooks, dict) and unconditional_start(hooks.get("SessionStart"), command):
                elsewhere.append(label)
            continue
        if "allowManagedHooksOnly" in data and data["allowManagedHooksOnly"] is not False:
            raise Unverified("allowManagedHooksOnly in " + label)
        if "disableAllHooks" in data and not decided:
            if data["disableAllHooks"] is not False:
                raise Unverified("disableAllHooks in " + label)
            decided = True
        if not supported_hooks(hooks, CLAUDE_EVENTS):
            raise Unverified("hooks in " + label + " are not all in the shape doctor can prove Claude accepts")
        if stale_clear(hooks, command):
            raise Unverified("a SessionEnd --clear in " + label + " wipes the record at shutdown")
        if hooked is None and unconditional_start(hooks.get("SessionStart"), command):
            hooked = label
    if hooked is None:
        raise Unverified("no settings layer this launch loads runs the hook" + (
            f" (it is only in {', '.join(elsewhere)}, which this launch leaves out)" if elsewhere else ""))
    return hooked


# Hook events each CLI defines (Codex 0.173 protocol/src/hooks.rs HookEventsToml; Claude Code's documented events).
CLAUDE_EVENTS = frozenset({"PreToolUse", "PostToolUse", "Notification", "UserPromptSubmit", "Stop", "SubagentStop",
                           "PreCompact", "SessionStart", "SessionEnd"})


TIMEOUT_MAX = 2 ** 31 - 1


def supported_hooks(hooks: Any, events: frozenset) -> bool:
    """True only when a whole (strictly decoded) hooks object is in a conservative subset the CLI accepts: known
    events, each a list of groups with only an optional string matcher and a list of command handlers, each handler
    only a non-empty string command and an optional integer timeout from 1 to 2**31-1. Anything else anywhere in it
    is not provable: the CLI may drop the whole file."""
    if not isinstance(hooks, dict) or set(hooks) - events:
        return False
    for groups in hooks.values():
        if not isinstance(groups, list):
            return False
        for group in groups:
            if (not isinstance(group, dict) or set(group) - {"matcher", "hooks"}
                    or not isinstance(group.get("matcher", ""), str) or not isinstance(group.get("hooks", []), list)):
                return False
            for handler in group.get("hooks", []):
                if (not isinstance(handler, dict) or set(handler) - {"type", "command", "timeout"}
                        or handler.get("type") != "command" or not isinstance(handler.get("command"), str)
                        or not handler["command"]
                        or ("timeout" in handler and (type(handler["timeout"]) is not int
                                                     or not 1 <= handler["timeout"] <= TIMEOUT_MAX))):
                    return False
    return True


def chosen_record(term: Any, accept: Any, home: Path, uid: int, proc_root: Path,
                  role: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], Tuple[str, Optional[str]]]:
    """(record, (cli, account)) for the record core would resume, when it is exactly what the hook emits (accept),
    owned by a live process of ours inside the terminal's own tree whose executable is that CLI in the terminal's
    foreground, and matching the terminal's CLI and account from its launch argv, its manifest role, or with neither,
    the live owner. Unverified (or a shape error) otherwise. The same rule as the reviewed native-recovery installer."""
    if not isinstance(term, dict) or term.get("state") != "live" or term.get("keep") is not True:
        raise Unverified("not a live kept terminal")
    resume = term.get("resume")
    if not isinstance(resume, dict):
        raise Unverified("no resume record")
    root = resume["root"]
    if root["pid"] != term["pid"] or _process(proc_root, root["pid"], uid)[0] != root["start"]:
        raise Unverified("the terminal is not the live process its resume state names")
    record = core_choice(resume)
    if record is None:
        raise Unverified("no resume record")
    argv, owner = record["argv"], record["owner"]
    if not accept(argv):
        raise Unverified("the record core would resume is not one hc-osc7577 emits")
    if record.get("gone_since") is not None or _process(proc_root, owner["pid"], uid)[0] != owner["start"]:
        raise Unverified("the record core would resume has no live owner")
    expected, _ = expected_identity(term, role, home)
    # An owner that hides its environment (PR_SET_DUMPABLE=0) cannot show its account. The record can: it is exactly
    # what hc-osc7577 emits, and the hook takes the account from the environment it inherited from that owner. A
    # launch argv or manifest role that names another account still refuses the record below.
    actual = process_identity(proc_root, owner["pid"], uid, home, root["pid"],
                              hidden_account=record_identity(argv, home)[1])
    want = expected if expected is not None else actual
    if want is None or record_identity(argv, home) != want or actual != want:
        raise Unverified("the record core would resume is not this terminal's agent and account")
    pid = owner["pid"]
    for _ in range(128):
        if pid == root["pid"]:
            return record, want
        if pid <= 1:
            break
        pid = _process(proc_root, pid, uid)[1]
    raise Unverified("the record's owner is not inside this terminal")


def registered(term: Dict[str, Any], accept: Any, home: Path, uid: int, proc_root: Path = Path("/proc"),
               role: Optional[Dict[str, Any]] = None) -> Optional[List[str]]:
    """The argv of the record core would resume, when it is provably this terminal's agent and account; else None.
    Identity only: readiness is verdict()."""
    try:
        return chosen_record(term, accept, home, uid, proc_root, role)[0]["argv"]
    except (Unverified, *_SHAPE_ERRORS):
        return None


# Codex shows its effective hooks only by starting (codex app-server hooks/list), which writes state into the account
# it is asked about; a read-only doctor cannot prove them, so a Codex terminal is never a pass and keeps hc-boot.
CODEX_UNVERIFIED = ("Codex readiness cannot be proven read-only (only starting Codex on the account shows its hooks), "
                    "so hc-boot keeps this role")


def verdict(term: Dict[str, Any], accept: Any, home: Path, uid: int, proc_root: Path = Path("/proc"),
            role: Optional[Dict[str, Any]] = None, *,
            helper: str) -> Tuple[Optional[List[str]], Optional[str], Optional[str]]:
    """(argv, layer, None) only when this terminal's next resume provably registers again: the installed helper the
    hook runs is the pinned 0755 file (helper == "yes", from _helper_state), core's chosen record is this terminal's
    agent, resumed in its own reported folder, and that CLI's settings there run the hook. Otherwise (None, None, why):
    unverified, never a pass."""
    try:
        if helper != "yes":
            raise Unverified(f"the installed helper ~/.local/bin/{HOOK_NAME} is {helper}")
        record, (program, account) = chosen_record(term, accept, home, uid, proc_root, role)
        cwd = resume_dir(record)
        if program == "claude":
            layer = claude_ready(home, account, cwd, record["argv"], hook_command(home, "claude"))
        elif program == "codex":
            raise Unverified(CODEX_UNVERIFIED)
        else:
            raise Unverified(f"{program} readiness is not modelled")
        return record["argv"], layer, None
    except Unverified as exc:
        return None, None, str(exc)
    except _SHAPE_ERRORS:
        return None, None, "the registry, a process or a settings file has an unknown shape"


def profile_off(kind: str, home: Path, config_dir: Path) -> Optional[str]:
    """Account-level: why this CLI would run no user hooks at all (disableAllHooks/allowManagedHooksOnly not false in
    managed or account settings; Codex features.hooks not true in the account config), or None. Never changed."""
    try:
        if kind == "claude":
            for _, path, label in claude_layers(home, config_dir):
                data = read_settings(path) or {}
                for key in ("allowManagedHooksOnly", "disableAllHooks"):
                    if key in data and data[key] is not False:
                        return f"{key} in {label}"
        elif kind == "codex":
            features = (read_toml(Path(config_dir) / "config.toml") or {}).get("features", {})
            if isinstance(features, dict) and features.get("hooks", features.get("codex_hooks", True)) is not True:
                return "features.hooks in ~/" + str(Path(config_dir).relative_to(home)) + "/config.toml"
    except (ValueError, OSError, AttributeError, UnicodeDecodeError):
        return "settings unreadable"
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


def boot_roles(home: Path) -> Dict[str, Dict[str, Any]]:
    """The enabled roles in the local user's hc-boot manifest, by name."""
    try:
        fd = os.open(home, _DIR)
    except OSError:
        return {}
    try:
        return _boot_roles(fd, os.getuid())
    finally:
        os.close(fd)


def boot_list(home: Path) -> Optional[set[str]]:
    """The names hc-boot starts on this account: empty without a manifest, None when there is one that cannot be read.
    boot_roles calls both of those empty, so a check that must not guess uses this. Whether hc-boot accepts the rest of
    the manifest is for hc-boot to say."""
    try:
        fd = os.open(home, _DIR)
        try:
            dfd = _walk(fd, ".config/herdr-core", os.getuid(), create=False)
        finally:
            os.close(fd)
        if dfd is None:
            return set()
        try:
            raw = _read(dfd, "boot.json", "~/.config/herdr-core/boot.json", os.getuid())
        finally:
            os.close(dfd)
        if raw is None:
            return set()
        roles = json.loads(raw.decode("utf-8"))["roles"]
        names = [r["name"] for r in roles]
        if not isinstance(roles, list) or len(set(names)) != len(names) or not all(
                isinstance(r["name"], str) and r["name"] and type(r.get("enabled", True)) is bool for r in roles):
            return None
        return {r["name"] for r in roles if r.get("enabled", True)}
    except Exception:  # noqa: BLE001  (SetupError, OSError, JSON and shape errors)
        return None


def boot_role_names(home: Path) -> set[str]:
    return set(boot_roles(home))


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
    try:
        import restart_check
    except ImportError:  # a shared copy published without the module skips the login check, like any older Steer
        restart_check = None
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
        helper, helper_note, helper_chmod = _helper_state_detail(home_fd, env.uid, body)
        state_rows = {f"~/{rel}": _hook_state_detail(home_fd, home, kind, rel, env.uid) for kind, rel in config_targets(home)}
        roles = _boot_roles(home_fd, env.uid)
    finally:
        os.close(home_fd)
    states = {d: row[0] for d, row in state_rows.items()}
    # An unsafe helper or ~/.local/bin cannot prove absence, so only a confirmed absent helper with no installed
    # hooks qualifies for the optional uninstalled warning.
    installed = (helper != "absent") or any(
        s in ("yes", "stale-clear", "installed-disabled") for s in states.values()
    )
    broken: List[str] = []
    writable_paths: List[str] = []
    has_unsafe = False
    has_non_writable_unsafe = False
    if helper in ("not-executable", "stale", "unsafe"):
        broken.append(f"~/.local/bin/{HOOK_NAME} {helper}{helper_note}")
        if helper == "unsafe":
            has_unsafe = True
            if helper_chmod:
                writable_paths.append(helper_chmod)
            else:
                has_non_writable_unsafe = True
    for d, (s, note, chmod_target) in state_rows.items():
        if s in ("stale-clear", "unsafe"):
            broken.append(f"{d} {s}{note}")
            if s == "unsafe":
                has_unsafe = True
                if chmod_target:
                    if chmod_target not in writable_paths:
                        writable_paths.append(chmod_target)
                else:
                    has_non_writable_unsafe = True
    disabled_installed = {
        d: profile_off("claude" if d.startswith("~/.claude") else "codex", home, home / d[2:]) or "unknown"
        for d, s in states.items() if s == "installed-disabled"
    }
    disabled_uninstalled = {
        d: profile_off("claude" if d.startswith("~/.claude") else "codex", home, home / d[2:]) or "unknown"
        for d, s in states.items() if s == "uninstalled-disabled"
    }
    gaps = (["~/.local/bin (helper absent)"] if helper == "absent" else []) + [d for d, s in states.items() if s == "no"]
    if disabled_installed and not broken:
        where = "; ".join(f"{d}: {why}" for d, why in disabled_installed.items())
        out = [check("herdr.recovery", "fail", f"hooks will not run: {where}",
                     "change that setting (Steer never does), then restart each affected agent with its launch flags "
                     "plus claude --continue (codex resume --last)")]
    elif broken:
        if not has_unsafe:
            fix = "steer init --herdr-recovery"
        elif writable_paths and not has_non_writable_unsafe:
            paths = " ".join(writable_paths)
            if installed:
                fix = f"verify ownership, run chmod go-w {paths}, then rerun steer init --herdr-recovery"
            else:
                fix = f"optional unless you want reboot recovery: verify ownership, run chmod go-w {paths}, then steer init --herdr-recovery"
        else:
            if installed:
                fix = "inspect and fix the unsafe paths above (Steer never auto-fixes permissions, symlinks, or invalid JSON), then rerun steer init --herdr-recovery"
            else:
                fix = "optional unless you want reboot recovery: inspect and fix the unsafe paths above (Steer never auto-fixes permissions, symlinks, or invalid JSON)"
        if installed:
            # Installed or helper-custody-unsafe: a 0600/altered/unsafe helper or broken installed hook fails doctor.
            out = [check("herdr.recovery", "fail", "recovery hook unusable: " + ", ".join(broken), fix)]
        else:
            out = [check("herdr.recovery", "warn", "recovery hook not installed (unsafe paths): " + ", ".join(broken), fix)]
    elif disabled_uninstalled and not installed:
        where = "; ".join(f"{d}: {why}" for d, why in disabled_uninstalled.items())
        out = [check("herdr.recovery", "warn", f"recovery hook not installed (hooks disabled): {where}",
                     "optional unless you want reboot recovery: enable hooks in that CLI setting if desired, then steer init --herdr-recovery")]
    elif gaps or disabled_uninstalled:
        missing = gaps + [f"{d} (hooks disabled)" for d in disabled_uninstalled]
        out = [check("herdr.recovery", "warn", f"recovery hook missing in {', '.join(missing)}: kept agents come back as a "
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
        argv, layer, why = verdict(term, accept, home, env.uid, proc_root, roles.get(name), helper=helper)
        wrong = restart_check.login_problem(term, roles.get(name), validator, env) if restart_check else None
        if wrong:
            out.append(check(f"hc.recovery.{name}", "fail", wrong, "close that agent yourself, then reopen the newest copy "
                             "of its conversation on the login it is set up for; steer restart-check --recover does it "
                             "after a restart"))
        elif argv is not None:
            # Describe the record core would resume and the settings layer that runs its hook.
            program, account = record_identity(argv, home)
            var = ACCOUNT_VARS[program] if account else ""
            out.append(check(f"hc.recovery.{name}", "pass", f"kept and registered: resumes {program}"
                             + (f" ({var})" if var else "") + f"; hook in {layer} (once Core starts)"))
        else:
            # Anything not proven is unverified, never a pass.
            out.append(check(f"hc.recovery.{name}", "warn", f"unverified: {why}",
                             doctor_fix_line(name, why, helper=helper)))
    return out
