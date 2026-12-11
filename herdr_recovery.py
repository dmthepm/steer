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
# A CLI is its program (the executable, or argv[0] of a launch), or a node/bun launcher whose first argument is the
# CLI's npm entry file. Argument text is never searched: `bash -c 'echo codex'` names no CLI, and an option before the
# script (a -r/--require/--import preload, an -e eval) makes the program unknown.
PROGRAMS = {"claude": "claude", "codex": "codex", "agy": "agy", "antigravity": "agy"}
LAUNCHERS = frozenset({"node", "nodejs", "bun"})
ENTRIES = {"/node_modules/@anthropic-ai/claude-code/cli.js": "claude", "/node_modules/@openai/codex/bin/codex.js": "codex"}
MANAGED_DIR = Path("/etc/claude-code")  # Claude Code's managed settings on Linux
CODEX_SYSTEM = Path("/etc/codex")  # Codex's system config layer
UNCONDITIONAL_MATCHERS = (None, "", "*")
MAX_PROC_BYTES = 1024 * 1024
_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


def hooks_disabled_fix(where: str, name: str = "", kind: str = "hooks-disabled", program: str = "claude") -> str:
    """The fix when the CLI would not run the hook: the operator changes their own setting or launch (Steer never does)."""
    shown = name if NAME_RE.fullmatch(name or "") else f"each {program.capitalize()} agent"
    fixes = CODEX_FIXES if program == "codex" else READINESS_FIXES
    return (f"{program.capitalize()} would not run the recovery hook ({where}): {fixes[kind]}, then restart the agent "
            f"in {shown} with its launch flags plus {RESTART[program]}")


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
            problem = claude_readiness(home, home / rel)[0] if kind == "claude" else None
            if problem:
                notes.append({"id": "herdr.recovery", "action": "hooks disabled",
                              "detail": f"~/{rel}: {problem[1]}; left as is, Claude will not run the hook until you "
                                        "change it"})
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
        if kind == "claude" and claude_readiness(home, home / rel)[0]:
            return "hooks-disabled"  # the operator's setting: reported, never changed
        if kind == "codex" and codex_readiness(home, home / rel)[0]:
            return "hooks-disabled"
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
    """(cli, account, explicit) of a launch argv after an optional `/usr/bin/env K=V ...` prefix; explicit says the
    account variable was given. None when the program is not a CLI."""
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
    kind = program_of(rest)
    if kind is None:
        return None
    var = ACCOUNT_VARS.get(kind, "")
    return kind, _normalize_account(kind, env.get(var), home), var in env


def launch_identity(words: Any, environ: Optional[Dict[str, str]], home: Path) -> Optional[Tuple[str, Optional[str]]]:
    ident = _launch(words, environ, home)
    return (ident[0], ident[1]) if ident else None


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


def _pgroups(proc_root: Path, pid: int) -> Tuple[int, int]:
    """(process group, terminal foreground process group) of a live process."""
    fields = (proc_root / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[2]), int(fields[5])


def exe_program(proc_root: Path, pid: int) -> Optional[str]:
    """The CLI a live process actually runs, from its executable: claude, codex, agy/antigravity (native builds,
    including Claude's versions/<n> layout), or a node/bun executable whose first argument is the npm entry file of
    Claude Code or Codex, resolved against that process's own cwd."""
    exe = os.readlink(proc_root / str(pid) / "exe")
    if exe.endswith(" (deleted)"):  # upgraded in place while running: still that program
        exe = exe[: -len(" (deleted)")]
    path = Path(exe)
    if path.name in PROGRAMS:
        return PROGRAMS[path.name]
    if path.parent.name == "versions" and path.parent.parent.name == "claude":
        return "claude"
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


def process_identity(proc_root: Path, pid: int, uid: int, home: Path,
                     root_pid: Optional[int] = None) -> Optional[Tuple[str, Optional[str]]]:
    """(cli, account) of the agent a live process of ours really runs, or None. The program comes from the executable,
    never from argument text; a shell counts only through a live agent child. With root_pid, the agent must be in that
    terminal's foreground process group. The account is that process's own account variable (nothing else is read
    out or kept)."""
    if (proc_root / str(pid)).stat().st_uid != uid:
        raise ValueError("foreign process")
    agent, kind = pid, exe_program(proc_root, pid)
    if kind is None and Path(os.readlink(proc_root / str(pid) / "exe")).name in SHELLS:
        for child in _children(proc_root, pid):
            if (proc_root / str(child)).stat().st_uid == uid:
                kind = exe_program(proc_root, child)
                if kind is not None:
                    agent = child
                    break
    if kind is None:
        return None
    if root_pid is not None and _pgroups(proc_root, agent)[0] != _pgroups(proc_root, root_pid)[1]:
        return None  # not the terminal's foreground program
    var = ACCOUNT_VARS.get(kind)
    value = None
    if var:
        for word in _proc_words(proc_root, agent, "environ"):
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


def read_settings(path: Path) -> Optional[Dict[str, Any]]:
    """A Claude settings file as a dict; None when absent. ValueError unless a bounded regular JSON object (opened
    without following a link or blocking)."""
    try:
        fd = os.open(path, _FILE)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("unreadable settings") from None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_CONFIG_BYTES:
            raise ValueError("unsafe settings")
        data = json.loads(fh.read(MAX_CONFIG_BYTES + 1).decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("settings must be an object")
    return data


SOURCES = ("user", "project", "local")
# Flags that change which settings or hooks Claude loads beyond --setting-sources. hc-osc7577 never keeps them in a
# record; if one ever appears, readiness cannot be verified.
SETTINGS_FLAGS = frozenset({"--settings", "--bare", "--safe-mode", "--restricted"})
READINESS_FIXES = {
    "hooks-disabled": "remove that setting or set it false",
    "hook-not-loaded": "drop --setting-sources from its launch, or include the layer that has the hook",
    "stale-clear": "remove that SessionEnd entry (steer init --herdr-recovery does this for account settings)",
    "unverified": "make that readable or plain",
}
CODEX_FIXES = {
    "hooks-disabled": "enable the hooks feature there or drop the flag",
    "hook-not-loaded": "steer init --herdr-recovery for that CODEX_HOME",
    "stale-clear": "steer init --herdr-recovery",
    "unverified": "make that readable or plain",
}
RESTART = {"claude": "claude --continue", "codex": "codex resume --last"}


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


def claude_readiness(home: Path, config_dir: Any, cwd: Any = None, *, sources: Optional[frozenset] = frozenset(SOURCES),
                     command: Optional[str] = None, managed: Optional[Path] = None
                     ) -> Tuple[Optional[Tuple[str, str]], Optional[str]]:
    """Whether Claude, launched with these settings sources in cwd under config_dir, would run the recovery hook.
    Returns (problem, layer): problem is None or (kind, detail) with kind hooks-disabled, hook-not-loaded or
    unverified; layer names the loaded settings layer whose SessionStart runs the command (when command is given).

    Merged the way Claude merges them: managed settings always load, the others only when their source is selected;
    disableAllHooks is a scalar from the highest loaded layer that sets it; managed allowManagedHooksOnly keeps every
    non-managed hook from running; hook lists merge, so the command counts when any loaded layer runs it
    unconditionally at SessionStart. A loaded layer that cannot be read leaves readiness unverified."""
    if sources is None:
        return ("unverified", "the launch selects settings sources that cannot be read"), None
    try:
        layers = claude_layers(home, config_dir, cwd, managed)
    except ValueError:
        return ("unverified", "managed settings unreadable"), None
    disable = only_managed = None
    hooked: List[Tuple[str, str]] = []
    elsewhere: List[str] = []
    for scope, path, label in layers:
        loaded = scope == "managed" or scope in sources
        try:
            data = read_settings(path)
        except (ValueError, UnicodeDecodeError):
            if loaded:
                return ("unverified", label + " unreadable"), None
            continue
        if data is None:
            continue
        hooks = data.get("hooks") or {}
        if command is not None and isinstance(hooks, dict):
            if unconditional_start(hooks.get("SessionStart"), command):
                if loaded:
                    hooked.append((scope, label))
                else:
                    elsewhere.append(label)
            if loaded and stale_clear(hooks, command):
                return ("stale-clear", "a SessionEnd --clear in " + label + " wipes the record at shutdown"), None
        if not loaded:
            continue
        if scope == "managed" and only_managed is None and "allowManagedHooksOnly" in data:
            only_managed = (data["allowManagedHooksOnly"] is True, label)
        if disable is None and "disableAllHooks" in data:
            disable = (data["disableAllHooks"] is True, label)
    if disable and disable[0]:
        return ("hooks-disabled", "disableAllHooks in " + disable[1]), None
    if only_managed and only_managed[0]:
        hooked = [h for h in hooked if h[0] == "managed"]
        if command is None or not hooked:
            return ("hooks-disabled", "allowManagedHooksOnly in " + only_managed[1]), None
    if command is None:
        return None, None
    if not hooked:
        detail = "no settings layer this launch loads runs the hook"
        if elsewhere:
            detail += " (it is only in " + ", ".join(elsewhere) + ", which this launch leaves out)"
        return ("hook-not-loaded", detail), None
    return None, hooked[0][1]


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


_BOOLS = {"true": True, "false": False}


def codex_launch_hooks(argv: List[str]) -> Tuple[Optional[bool], Optional[str]]:
    """What a Codex record's own flags say about the hooks feature: (True/False/None, profile name or None), the last
    flag winning. ValueError when a flag cannot be read with certainty."""
    words = list(argv)
    value: Optional[bool] = None
    profile: Optional[str] = None
    for i, word in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else None
        if word in ("--enable", "--disable") and nxt in ("hooks", "codex_hooks"):
            value = word == "--enable"
        elif word in ("-c", "--config") and isinstance(nxt, str) and nxt.split("=", 1)[0].strip() in (
                "features.hooks", "features.codex_hooks"):
            raw = nxt.split("=", 1)[1].strip() if "=" in nxt else ""
            if raw not in _BOOLS:
                raise ValueError("features.hooks in the launch is not a plain true/false")
            value = _BOOLS[raw]
        elif word in ("-p", "--profile"):
            if not isinstance(nxt, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", nxt):
                raise ValueError("the launch profile name cannot be read")
            profile = nxt
        elif word.startswith(("--enable=", "--disable=", "--config=", "--profile=")):
            raise ValueError("a launch flag in --flag=value form cannot be read")
    return value, profile


def codex_readiness(home: Path, codex_home: Any, cwd: Any = None, argv: Any = (), command: Optional[str] = None,
                    system: Optional[Path] = None) -> Tuple[Optional[Tuple[str, str]], Optional[str]]:
    """Whether Codex, resumed from this record, would run the recovery hook: (problem, layer) like claude_readiness.
    The hooks feature (on by default) comes from the first layer that sets it: the record's flags (--enable/--disable
    hooks, -c features.hooks=...), its --profile file $CODEX_HOME/<name>.config.toml, the nearest .codex/config.toml
    from the cwd up to (not including) home (project layers; loaded only for trusted projects, so a false there
    counts), the account's config.toml, then /etc/codex/config.toml. The hook must be in the account's hooks.json.
    Hook trust and managed requirements are not checked (named in the setup reference)."""
    system = CODEX_SYSTEM if system is None else Path(system)
    codex_home = Path(codex_home)
    shown = ("~/" + str(codex_home.relative_to(home))) if codex_home.is_relative_to(home) else "the CODEX_HOME"
    try:
        value, profile = codex_launch_hooks(argv)
    except ValueError as exc:
        return ("unverified", str(exc)), None
    where = "the launch flags"
    if value is None:
        layers: List[Tuple[Path, str]] = []
        if profile:
            layers.append((codex_home / f"{profile}.config.toml", f"profile {shown}/{profile}.config.toml"))
        if isinstance(cwd, str) and os.path.isabs(cwd):
            here = Path(os.path.normpath(cwd))
            for d in [here, *here.parents]:
                if d == home or not d.is_relative_to(home) and home.is_relative_to(d):
                    break
                if d / ".codex" == codex_home:
                    continue
                layers.append((d / ".codex/config.toml", "project " + (
                    "~/" + str(d.relative_to(home)) if d.is_relative_to(home) else str(d)) + "/.codex/config.toml"))
        layers += [(codex_home / "config.toml", f"user {shown}/config.toml"),
                   (system / "config.toml", "system /etc/codex/config.toml")]
        for path, label in layers:
            try:
                data = read_toml(path)
            except ValueError:
                return ("unverified", label + " unreadable"), None
            features = data.get("features") if isinstance(data, dict) else None
            if isinstance(features, dict):
                setting = features.get("hooks", features.get("codex_hooks"))
                if setting is not None:
                    if not isinstance(setting, bool):
                        return ("unverified", f"features.hooks in {label} is not true/false"), None
                    value, where = setting, label
                    break
    if value is False:
        return ("hooks-disabled", f"features.hooks is false in {where}"), None
    if command is None:
        return None, None
    try:
        data = read_settings(codex_home / "hooks.json")
    except (ValueError, UnicodeDecodeError):
        return ("unverified", f"user {shown}/hooks.json unreadable"), None
    hooks = (data or {}).get("hooks") or {}
    if not isinstance(hooks, dict) or not unconditional_start(hooks.get("SessionStart"), command):
        return ("hook-not-loaded", f"user {shown}/hooks.json does not run the hook"), None
    if stale_clear(hooks, command):
        return ("stale-clear", f"a SessionEnd --clear in user {shown}/hooks.json wipes the record at shutdown"), None
    return None, f"user {shown}/hooks.json"


def ready_for(term: Dict[str, Any], argv: List[str],
              home: Path) -> Tuple[Optional[Tuple[str, str]], Optional[str]]:
    """For a record: (problem, layer) for its next launch. Claude and Codex are checked; agy is not."""
    program, account = record_identity(argv, home)
    if program == "claude":
        return claude_ready_for(term, argv, home)
    if program == "codex":
        return codex_readiness(home, account or home / ".codex", term.get("cwd"), argv, hook_command(home, "codex"))
    return None, None


def claude_ready_for(term: Dict[str, Any], argv: List[str],
                     home: Path) -> Tuple[Optional[Tuple[str, str]], Optional[str]]:
    """For a Claude record: (problem, layer) for its next launch, from the record's own --setting-sources, the
    terminal's cwd and the record's account. Other CLIs: (None, None)."""
    program, account = record_identity(argv, home)
    if program != "claude":
        return None, None
    return claude_readiness(home, account or home / ".claude", term.get("cwd"), sources=setting_sources(argv),
                            command=hook_command(home, "claude"))


def registered(term: Dict[str, Any], accept: Any, home: Path, uid: int, proc_root: Path = Path("/proc"),
               role: Optional[Dict[str, Any]] = None) -> Optional[List[str]]:
    """The record that makes this live kept terminal recoverable, or None: exactly what the hook emits (accept), owned
    by a live process of ours inside the terminal's own tree whose executable is that CLI in the terminal's
    foreground, and matching the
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
            actual = process_identity(proc_root, owner["pid"], uid, home, root["pid"])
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
    disabled = {d: ((claude_readiness if d.startswith("~/.claude") else codex_readiness)(home, home / d[2:])[0]
                    or ("", "unknown"))[1] for d, s in states.items() if s == "hooks-disabled"}
    gaps = (["~/.local/bin (helper absent)"] if helper == "absent" else []) + [d for d, s in states.items() if s == "no"]
    if disabled and not broken:
        where = "; ".join(f"{d}: {why}" for d, why in disabled.items())
        program = "claude" if any(d.startswith("~/.claude") for d in disabled) else "codex"
        out = [check("herdr.recovery", "fail", f"{program.capitalize()} will not run the recovery hook: {where}",
                     hooks_disabled_fix(where, "", "hooks-disabled", program))]
    elif broken:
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
        problem, layer = ready_for(term, argv, home) if argv is not None else (None, None)
        if problem:
            # Its next session would not register: not ready, whatever its current record.
            program = record_identity(argv, home)[0]
            out.append(check(f"hc.recovery.{name}", "warn", f"{problem[0]}: its next session will not register",
                             hooks_disabled_fix(problem[1], name, problem[0], program)))
        elif argv is not None:
            # Describe the record that passed, never another one in the same terminal, and the layer with the hook.
            program, account = record_identity(argv, home)
            var = ACCOUNT_VARS[program] if account else ""
            out.append(check(f"hc.recovery.{name}", "pass",
                             f"kept and registered: a reboot resumes {program}" + (f" ({var})" if var else "")
                             + (f"; hook in {layer}" if layer else "")))
        else:
            out.append(check(f"hc.recovery.{name}", "warn", "kept but no resume record: a reboot brings it back as a shell",
                             fix_line(name)))
    return out
