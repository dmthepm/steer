"""Did every agent come back after a restart, on the conversation it had? `steer restart-check` and the sync tick.

Every 15 minutes the sync tick saves what each agent runs: its program, saved login folder, open conversation and the
time of that conversation's last message. Two minutes after the machine restarts it compares the live agents with the
last save, once per restart. A clean restart is one quiet Feed notice. Anything else is one Recover card.

The check only reads. Recover runs only when the operator asks (the card, or `steer restart-check --recover`). It
opens a conversation only from the exact login folder that was saved, only when that copy is at least as new as the
save and no newer copy exists elsewhere, and it never closes an agent or removes anything.

A conversation is judged by the time of its last message, never by its file time: opening an old copy touches it.
State is one meta row in desk.db (private to the operator), written in one transaction.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import hc_transport
import herdr_recovery as hr
import role_contract
import steer_paths

META_KEY = "restart_check"
SAVE_EVERY = 15 * 60
SETTLE = 120  # how long after the machine starts before agents are judged
GIVE_UP = 600  # how long an agent Steer cannot read yet may stay unjudged
UNDO_WINDOW = 10  # a tap on the card can be undone for a few seconds
NOTES_FRESH = 3600
BACKUP_FRESH = 36 * 3600  # one daily backup plus the time the next one takes
BACKUP_MARKER = "offsite-backup-success"
CONFIRM_SECONDS = 20
BOOT_LIST_SECONDS = 15
TEAM_READY_SECONDS = 45  # a little more than the team gate allows itself
SLACK = 1.0  # two clocks for one message differ by less than this
MAX_TAIL = 32 * 1024 * 1024
UUID_RE = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
MESSAGE_ROWS = {"claude": ("user", "assistant"), "codex": ("response_item", "event_msg")}
CONTINUE = {"claude": "claude --continue", "codex": "codex resume --last", "agy": "agy --continue"}

Row = Dict[str, Any]


class RestartCheckError(ValueError):
    """A plain-words refusal."""


@dataclass
class Machine:
    """Where the check looks, and what it may run. Tests replace the parts."""
    home: Path = field(default_factory=Path.home)
    uid: int = field(default_factory=os.getuid)
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    proc_root: Path = Path("/proc")
    state_dir: Path = field(default_factory=steer_paths.state_dir)
    fleet: Optional[Callable[[], List[Row]]] = None  # agents on other accounts; None reads Steer's own fleet
    team_ready: Optional[Callable[[str], Any]] = None  # one team's own Ready answer; None asks through its gate
    run: Callable[..., Any] = subprocess.run
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time

    @property
    def paths(self) -> Any:  # the shape herdr_recovery reads
        return SimpleNamespace(home=self.home)


def boot_info(m: Machine) -> Tuple[Optional[str], float]:
    """(an id that changes with every start of this machine, when it started). (None, 0) when neither can be read."""
    try:
        boot = (m.proc_root / "sys/kernel/random/boot_id").read_text().strip()
        return boot or None, m.clock() - float((m.proc_root / "uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        pass
    try:
        out = m.run(["/usr/sbin/sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=5).stdout
        started = int(re.search(r"\bsec = (\d+)", out).group(1))
        return f"boottime-{started}", float(started)
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        return None, 0.0


# ---- conversations ----


def conversation_files(kind: str, login: Path, conversation: str) -> List[Path]:
    """Every file under one login folder that holds this conversation."""
    if not UUID_RE.fullmatch(conversation or ""):
        return []
    base = glob.escape(str(login))
    pattern = {"claude": f"{base}/projects/*/{conversation}.jsonl",
               "codex": f"{base}/sessions/*/*/*/rollout-*-{conversation}.jsonl",
               "agy": f"{base}/antigravity-cli/conversations/{conversation}.*"}[kind]
    return [Path(p) for p in glob.glob(pattern)]


def _message_time(line: bytes, kind: str) -> Optional[float]:
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(row, dict) or row.get("type") not in MESSAGE_ROWS[kind]:
        return None
    return role_contract.parse_stamp(row.get("timestamp"))


def message_time(path: Path, kind: str, *, first: bool = False) -> Optional[float]:
    """When the last (or first) message in a conversation file was written. Antigravity keeps a database, not lines
    of messages, so its file time stands in for the last one."""
    try:
        fd = os.open(path, hr._FILE)
        with os.fdopen(fd, "rb") as fh:
            info = os.fstat(fh.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None
            if kind == "agy":
                return None if first else info.st_mtime
            window = 256 * 1024
            while True:
                start = 0 if first else max(0, info.st_size - window)
                fh.seek(start)
                lines = fh.read(window).splitlines()
                for line in lines if first else reversed(lines[1:] if start else lines):
                    found = _message_time(line, kind)
                    if found is not None:
                        return found
                if window >= min(info.st_size, MAX_TAIL):
                    return None
                window *= 8
    except OSError:
        return None


def find_copy(kind: str, login: Path, conversation: str) -> Optional[Tuple[Path, Optional[float]]]:
    """The newest copy of a conversation in one login folder, with the time of its last message."""
    found = [(path, message_time(path, kind)) for path in conversation_files(kind, login, conversation)]
    return max(found, key=lambda pair: pair[1] or 0.0) if found else None


def login_dirs(kind: str, home: Path) -> List[Path]:
    if kind == "agy":
        return [home / ".gemini"]
    return [home / rel for k, rel in hr.config_targets(home) if k == kind]


def newer_copy(kind: str, home: Path, login: Path, conversation: str, last: Optional[float]) -> Optional[Path]:
    """Another login folder that holds a newer copy of this conversation, if any."""
    for other in login_dirs(kind, home):
        found = find_copy(kind, other, conversation) if other != login else None
        if found and found[1] is not None and found[1] > (last or 0.0) + SLACK:
            return other
    return None


def login_name(login: Any) -> str:
    """A login folder as people read it: ~/.claude-backup is "claude-backup"."""
    return Path(str(login)).name.lstrip(".") or "unknown"


# ---- what runs now ----


def _hook() -> Dict[str, Any]:
    return hr.hook_validator(hr.hook_bytes())


def _split_record(argv: List[str]) -> Tuple[Dict[str, str], List[str]]:
    """({variable: value}, [program, ...]) of an accepted resume record; a cleared variable is left out."""
    rest = argv[1:] if argv[:1] == [hr.ENV] else list(argv)
    if rest[:1] == ["-u"]:
        rest = rest[2:]
    env: Dict[str, str] = {}
    while rest and "=" in rest[0]:
        key, _, env[key] = rest[0].partition("=")
        rest = rest[1:]
    return env, rest


def _open_conversation(words: List[str], kind: str) -> Optional[str]:
    """The conversation a command line opens, from its resume option only."""
    for i, word in enumerate(words):
        key, equal, value = word.partition("=")
        if key in ("--resume", "-r", "--conversation", "--session-id") or (kind == "codex" and word == "resume"):
            value = value if equal else (words[i + 1] if i + 1 < len(words) else "")
            if UUID_RE.fullmatch(value):
                return value
    return None


_HIDDEN: Any = object()
THREAD_LOCK_RE = re.compile(UUID_RE.pattern + r"\.lock")


def _write_locks(proc_root: Path, pid: int) -> set:
    """{(device major, minor, inode)} of every file this process holds a whole-file write lock on, from the kernel's
    own table. A process that hides its open files cannot hide these."""
    held = set()
    for line in (proc_root / "locks").read_text(encoding="utf-8").splitlines():
        words = line.split()  # "7: FLOCK ADVISORY WRITE <pid> <major>:<minor>:<inode> 0 EOF"; a waiting one has "->"
        if words[1:5] == ["FLOCK", "ADVISORY", "WRITE", str(pid)]:
            major, minor, inode = words[5].split(":")
            held.add((int(major, 16), int(minor, 16), int(inode)))
    return held


def _own_dir(name: str, uid: int, parent: Optional[int] = None) -> int:
    """An open handle on a real directory of ours. OSError or ValueError for a link, another file or another owner."""
    fd = os.open(name, hr._DIR, dir_fd=parent)
    if os.fstat(fd).st_uid != uid:
        os.close(fd)
        raise ValueError("another user's folder")
    return fd


def _holds_lock(home: int, login: str, uid: int, held: set) -> bool:
    """Whether a login folder has a conversation lock file that is one of these held files. Raises when the folder
    cannot be fully read; one without a lock folder has none."""
    with contextlib.ExitStack() as stack:
        folder = _own_dir(login, uid, home)
        stack.callback(os.close, folder)
        try:
            locks = _own_dir("thread-writer-locks", uid, folder)
        except FileNotFoundError:
            return False
        stack.callback(os.close, locks)
        for name in os.listdir(locks):
            if THREAD_LOCK_RE.fullmatch(name):
                info = os.stat(name, dir_fd=locks, follow_symlinks=False)
                if (stat.S_ISREG(info.st_mode) and info.st_uid == uid
                        and (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino) in held):
                    return True
        return False


def _codex_lock_login(m: Machine, pid: int) -> Optional[Path]:
    """The login folder a Codex that hides its settings (0.177.3 and later on Linux) runs on, from the lock it keeps
    on thread-writer-locks/<conversation>.lock there. Delivery's own check proves the process is this user's
    foreground Codex, before and after. None when every login folder was read and none holds its lock. Raises when the
    process is not proven, two folders match, or any login folder is a link, not ours or unreadable."""
    seen = hc_transport._hidden_codex_proc(pid, m.proc_root)[0]
    held = _write_locks(m.proc_root, pid)
    home = os.open(m.home, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        found = [name for name in os.listdir(home) if hr.ACCOUNT_DIR["codex"].fullmatch(name)
                 and _holds_lock(home, name, m.uid, held)]
    finally:
        os.close(home)
    if seen is None or len(found) > 1 or hc_transport._hidden_codex_proc(pid, m.proc_root)[0] != seen:
        raise ValueError("not one proven login")
    return m.home / found[0] if found else None


def _hidden_login(m: Machine, pid: int, kind: str, conversation: Optional[str]) -> Optional[Path]:
    """The login folder of a program that hides its own settings, or None when it cannot be told. Without any lock
    evidence, the one folder that holds the conversation it was started on names it; unclear evidence never does."""
    if kind == "codex":
        try:
            login = _codex_lock_login(m, pid)
        except (OSError, ValueError, IndexError):
            return None
        if login:
            return login
    holders = [d for d in login_dirs(kind, m.home) if conversation and conversation_files(kind, d, conversation)]
    return holders[0] if len(holders) == 1 else None


def _boot_problems(names: set, m: Machine) -> List[Row]:
    """What would stop hc-boot from starting the start list, as hc-boot itself reads it: one invalid entry makes it
    refuse them all. Its own error text stays out, because it may quote the file."""
    def gap(why: str) -> List[Row]:
        return [{"what": "Start list", "why": why}]

    path = os.pathsep.join([m.environ.get("PATH") or os.defpath, str(m.home / ".local/bin")])
    tool = shutil.which("hc-boot", path=path)
    if tool is None:
        return gap("there is one (~/.config/herdr-core/boot.json), but hc-boot, which starts it, was not found")
    try:
        out = m.run([tool, "status", "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    timeout=BOOT_LIST_SECONDS, env={**m.environ, "HOME": str(m.home)})
        rows = {r["name"]: r for r in json.loads(out.stdout)["roles"]}
        if out.returncode != 0 or not names <= {n for n, r in rows.items() if r["state"] != "DISABLED"}:
            raise ValueError("not this start list")
        return [{"what": n, "why": "the folder it starts in is missing"} for n in sorted(names)
                if not os.path.isdir(os.path.join(m.home, rows[n]["cwd"]))]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return gap("hc-boot does not accept it, so it would start none of these agents. To see why: hc-boot status")


def _notes_folder_problem(name: str, m: Machine) -> Optional[str]:
    """hc-boot reads the notes in the home folder only, and refuses them when a folder on the way there is open to
    others or a file is empty."""
    fds: List[int] = []
    try:
        fds.append(os.open(m.home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
        hr._custody(fds[0], "~", m.uid)
        folder = hr._walk(fds[0], f".config/steer/roles/{name}", m.uid, create=False)
        if folder is None:
            return "they are not in the folder they are read from at start"
        fds.append(folder)
        if any(os.stat(f, dir_fd=folder, follow_symlinks=False).st_size == 0 for f in ("role.md", "checkpoint.md")):
            return "one of its two files is empty"
    except Exception:  # noqa: BLE001  (SetupError from the walk, OSError)
        return "a folder on the way to them is not only yours to write (chmod go-w), or cannot be read"
    finally:
        for fd in fds:
            os.close(fd)
    return None


def _notes_problem(problems: List[str]) -> Optional[str]:
    """The first problem that stops a start from saved notes, in plain words. An unfilled or misread line inside a good
    file does not: the agent still starts and reads it."""
    for text in problems:
        if not re.match(r"(role|checkpoint)\.md (is missing \S|has )", text):
            return text.replace("role.md", "its instructions file").replace("checkpoint.md", "its notes file") \
                .replace("another role", "another agent").replace("the roles directory", "the notes folder")
    return None


def _was_agent(term: Row, role: Optional[Row], m: Machine) -> bool:
    """Whether this terminal is meant to run an agent, also when only a shell is left in it: its start command, its
    place on the start list or a saved agent session says so, and so does a name someone gave a shell that is kept."""
    try:
        if role is not None or hr.expected_identity(term, None, m.home)[0] or (term.get("resume") or {}).get("words"):
            return True
        return bool(term.get("name")) and hr._exe_name(m.proc_root, term["pid"]) in hr.SHELLS
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return True


def _agent_row(term: Row, role: Optional[Row], hook: Dict[str, Any], m: Machine) -> Row:
    """One terminal of this account: what it runs, on which login, with which conversation open."""
    name = str(term.get("name") or term.get("address") or "")
    labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
    row: Row = {"name": name, "account": "own", "address": term.get("address"), "state": "running", "kind": None,
                "login": None, "conversation": None, "last_message": None, "argv": None, "registered": False,
                "cwd": term.get("last_cwd") or term.get("cwd"), "boot": role is not None,
                "kept": term.get("keep") is True, "boot_opens": None,
                "labels": {str(k): str(v) for k, v in labels.items() if k != "herdr.seen"},
                "notes": bool(role) and role.get("steer_checkpoint_boot") is True, "notes_at": None, "notes_problem": None,
                "signed_out": False, "agent": _was_agent(term, role, m), "notes_only": bool(role) and role.get("keep") is False}
    if row["notes"]:
        saved = role_contract.read_role(role_contract.roles_root(m.home, m.environ), name, m.uid)
        row.update(notes_at=saved["mtime"], notes_problem=_notes_problem(saved["problems"]) or _notes_folder_problem(name, m))
    if role and isinstance(role.get("argv"), list):
        row["boot_opens"] = _open_conversation([str(w) for w in role["argv"]], hr.program_of([str(w) for w in role["argv"]]) or "")
    status = term.get("status") if isinstance(term.get("status"), dict) else {}
    row["busy"] = status.get("state") == "working"
    try:
        found = hr.agent_process(m.proc_root, term["pid"], m.uid)
        if found is None:  # only a shell with nothing running in it is empty, and only that may be typed into
            empty = hr._exe_name(m.proc_root, term["pid"]) in hr.SHELLS and not hr._children(m.proc_root, term["pid"])
            return {**row, "state": "shell" if empty else "other"}
        pid, row["kind"] = found
        kind = row["kind"]
        words = hr._proc_words(m.proc_root, pid, "cmdline")
        login = hr.process_identity(m.proc_root, pid, m.uid, m.home, hidden_account=_HIDDEN)[1]
    except (OSError, ValueError, KeyError, TypeError):
        return {**row, "state": "unknown"}
    if status.get("state") == "blocked":
        row.update(state="asking", signed_out=status.get("kind") == "auth")
    environ: Dict[str, str] = {}
    try:
        record, (_, account) = hr.chosen_record(term, lambda a: hook["accepted_record"](a, str(m.home)), m.home, m.uid,
                                                m.proc_root, role)
        environ, words = _split_record(record["argv"])
        row.update(registered=record["owner"]["pid"] == pid, cwd=record.get("reported_cwd") or row["cwd"])
        login = account if login is _HIDDEN else login
    except (hr.Unverified, *hr._SHAPE_ERRORS):
        pass
    row["conversation"] = _open_conversation(words, kind)
    if login is _HIDDEN:
        login = _hidden_login(m, pid, kind, row["conversation"]) or _HIDDEN
    if login is not _HIDDEN:
        row["login"] = str(login or (m.home / (".gemini" if kind == "agy" else f".{kind}")))
    if row["login"] and row["conversation"]:
        copy = find_copy(kind, Path(row["login"]), row["conversation"])
        row["last_message"] = copy[1] if copy else None
        row["found"] = copy is not None
        var = hr.ACCOUNT_VARS.get(kind)
        if var and var not in environ and row["login"] != str(m.home / f".{kind}"):
            environ[var] = row["login"]
        with contextlib.suppress(ValueError):
            row["argv"] = hook["record_argv"](words, kind, row["conversation"], environ, str(m.home))
    return row


def _herdr_running(m: Machine) -> bool:
    """Whether Herdr answers on this account. Asked of its socket: any `hc` command would start a second one here,
    inside Steer's own service, and it would end with that service."""
    session = m.environ.get("HC_SESSION") or "default"
    state = Path(m.environ.get("XDG_STATE_HOME") or m.home / ".local/state")
    try:
        address = (state / "herdr-core" / session / "core.lock").read_text().strip()
        with contextlib.closing(socket.socket(socket.AF_UNIX)) as sock:
            sock.settimeout(2)
            sock.connect(address)
        return True
    except (OSError, ValueError):
        return False


def own_agents(m: Machine) -> Dict[str, Row]:
    """Every live terminal of this account by name. RestartCheckError when Herdr is not running (its list is then
    from before, not now) or the list cannot be read."""
    if not _herdr_running(m):
        raise RestartCheckError("Herdr is not running on this account; open Herdr, then try again")
    terms = hr._registry(m)
    if terms is None:
        raise RestartCheckError("cannot read the list of terminals on this account; open Herdr, then try again")
    hook, roles = _hook(), hr.boot_roles(m.home)
    rows = [_agent_row(t, roles.get(str(t.get("name"))), hook, m) for t in terms if t.get("state") == "live"]
    return {r["name"]: r for r in rows if r["name"]}


def _other_agents(m: Machine) -> Dict[str, Row]:
    """Standing agents on other accounts, as far as Steer can see them: running, asking, stopped or unknown."""
    import system_status

    if m.fleet is not None:
        fleet = m.fleet()
    elif system_status._RT_CFG.get("single_user") or not system_status.GATE_WORKSPACES:
        return {}
    else:
        fleet = system_status.collect_fleet()
    out: Dict[str, Row] = {}
    for a in system_status.normalize_fleet(fleet):
        if a.get("owner") not in system_status.GATE_WORKSPACES or a.get("role_kind") == "task" or not a.get("name"):
            continue
        state = str(a.get("state") or "")
        word = ("asking" if state in ("blocked", "waiting") else "running" if state in system_status.LIVE_ROLE_STATES
                else "shell" if state == "shell" else "stopped" if system_status.down_word(state) else "unknown")
        app = hr.PROGRAMS.get(str(a.get("app") or "")) or ("claude" if a.get("app") == "claude-code" else None)
        out[f"{a['owner']}/{a['name']}"] = {"name": str(a["name"]), "account": "other", "team": a.get("team_label") or a["owner"],
                                            "state": word, "kind": app}
    return out


def standing(rows: Dict[str, Row]) -> Dict[str, Row]:
    """The agents a restart should bring back: running now, and kept, started at boot, or another team's."""
    return {k: r for k, r in rows.items() if r["state"] in ("running", "asking")
            and (r["account"] == "other" or r["kept"] or r["boot"])}


def live_agents(m: Machine) -> Dict[str, Row]:
    return {**own_agents(m), **_other_agents(m)}  # own first: reading the others runs hc, which needs a running Herdr


def _live_or_down(before: Dict[str, Row], m: Machine) -> Dict[str, Row]:
    """live_agents, or when Herdr cannot tell: this account's agents are gone if Herdr is, the rest are unread."""
    try:
        return live_agents(m)
    except RestartCheckError:
        up = _herdr_running(m)
        return {k: {**b, "state": "unknown"} for k, b in before.items() if up or b["account"] == "other"}


def backup_time(m: Machine) -> Optional[float]:
    """When the operator's own backup last finished copying off this machine: the time on the marker file it touches.
    None when there is none. Steer never guesses this from a copy that stayed on the machine."""
    try:
        info = os.lstat(m.state_dir / BACKUP_MARKER)
    except OSError:
        return None
    return info.st_mtime if stat.S_ISREG(info.st_mode) and info.st_uid == m.uid else None


def shutting_down(m: Machine) -> bool:
    """True while the system stops: agents are already going away, and saving that would lose the real list."""
    try:
        res = m.run(["systemctl", "is-system-running"], capture_output=True, text=True, timeout=5)
        return str(res.stdout or "").strip() == "stopping"
    except (OSError, subprocess.SubprocessError):
        return False


# ---- compare ----


SIGNED_OUT = "is signed out and needs you to sign it in, in its terminal"


def _problems(b: Row, a: Optional[Row], booted: float) -> Tuple[List[str], bool]:
    """(what is wrong with this agent in plain words, whether it could be read at all)."""
    if a is None or a["state"] == "stopped":
        return ["did not come back"], True
    if a["state"] == "shell":
        return ["came back as an empty terminal with no agent in it"], True
    if a["state"] == "other":
        return ["came back with another program in its terminal"], True
    if a["state"] == "unknown":
        return [], False
    out: List[str] = []
    if a["state"] == "asking":
        out.append(SIGNED_OUT if a.get("signed_out") else "is waiting for an answer in its terminal")
    if b["account"] == "other":
        return out, True
    if a["kind"] != b["kind"]:
        return [*out, "came back as a different program"], True
    same = a["conversation"] == b["conversation"]
    older = same and None not in (a["last_message"], b["last_message"]) and a["last_message"] < b["last_message"] - SLACK
    if b["login"] and a["login"] and a["login"] != b["login"]:
        out.append(("opened an old copy of its conversation from" if older else "opened on")
                   + f" the {login_name(a['login'])} login instead of {login_name(b['login'])}")
    elif older:
        out.append("opened an old copy of its conversation")
    if b["notes"] or not b["conversation"]:
        # Starts fresh from its notes, or there was no conversation to compare with. A login that was known before and
        # cannot be read now is not a clean return.
        return out, bool(out or a["login"] or not b["login"])
    if not a["conversation"]:
        out.append("came back without its conversation")
    elif not same and not _moved_on(b, a, booted):
        out.append("opened a different conversation")
    elif b["registered"] and not a["registered"] and a["kind"] == "claude" and not out:
        # Claude reports its conversation the moment it opens it; Codex and Antigravity only at the next prompt.
        out.append("started but has not opened its conversation; it may be waiting for an answer in its terminal")
    elif same and not out and (
        (b.get("login") and not a.get("login"))
        or (b.get("last_message") is not None and a.get("last_message") is None)
    ):
        # Prior snapshot knew the login or last-message time, but post-restart inspection could not verify it
        # (e.g. hidden process environ + no accepted record + duplicate UUID across login folders): never pass as clean.
        return [], False
    return out, True


def _moved_on(b: Row, a: Row, booted: float) -> bool:
    """True when the agent had already switched to this other conversation between the last save and the restart."""
    copy = find_copy(a["kind"], Path(a["login"]), a["conversation"]) if a["login"] else None
    started = message_time(copy[0], a["kind"], first=True) if copy else None
    return started is not None and (b["last_message"] or 0.0) - SLACK <= started < booted


def compare(before: Dict[str, Row], after: Dict[str, Row], booted: float) -> List[Row]:
    out = []
    for key, b in sorted(before.items()):
        problems, read = _problems(b, after.get(key), booted)
        out.append({"key": key, "name": b["name"], "team": b.get("team"), "problems": problems, "read": read,
                    "fresh": bool(b.get("notes")), "other": b["account"] == "other"})
    return out


def _how_back(results: List[Row]) -> List[str]:
    """How the agents that are back came back. "Back" is not always the same conversation, so it is never implied."""
    back = [r for r in results if r["read"] and not r["problems"]]
    fresh = sorted(_who(r) for r in back if r.get("fresh"))
    other = sum(1 for r in back if r.get("other"))
    out = []
    if fresh:
        out.append(f"New conversation, started from saved notes: {', '.join(fresh)}.")
    if other:
        out.append(f"{_count(other)} on other accounts {'is' if other == 1 else 'are'} running. Steer cannot see from here "
                   "whether that is the same conversation or a new one.")
    return out


def _who(row: Row) -> str:
    return f"{row['name']} ({row['team']})" if row.get("team") else row["name"]


def _count(n: int, noun: str = "agent") -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def result_card(results: List[Row]) -> Row:
    """The one card a restart may raise: a quiet notice, or Recover with every affected agent by name."""
    bad = [r for r in results if r["problems"]]
    unread = [r for r in results if not r["read"]]
    lines = [f"- {_who(r)}: {' and '.join(r['problems'])}" for r in bad]
    lines += [f"- {_who(r)}: Steer could not check it" for r in unread]
    if not bad:
        total, back, how = len(results), len(results) - len(unread), _how_back(results)
        text = (f"Restarted cleanly, {back} of {_count(total)} back." if not unread
                else f"Restarted. {back} of {_count(total)} back, {len(unread)} could not be checked.")
        return {"kind": "notice", "subject": text.rstrip("."), "body": text,
                "context": "\n".join([*(["## Not checked", *lines] if unread else []),
                                      *(["## How they came back", *(f"- {t}" for t in how)] if how else [])])}
    shown = [f"{_who(r)} {' and '.join(r['problems'])}." for r in bad[:3]]
    if len(bad) > 3:
        shown.append(f"{len(bad) - 3} more are listed below.")
    return {
        "kind": "question", "urgency": "normal",
        "subject": f"{_count(len(bad))} need{'s' if len(bad) == 1 else ''} help after the restart",
        "body": " ".join(shown),
        "context": "\n".join(["## What Steer found", *lines, "", "## What Recover does",
                              "- Steer: Reopens each saved conversation on its own login, only when that copy is the newest",
                              "- Never: Closes an agent, removes anything or opens an old copy",
                              "- Agents: Nothing to do here, Steer acts on this answer itself"]),
        "options": [{"key": "A", "label": "Recover", "recommended": True,
                     "detail": "Reopen what is safe to reopen, and tell me the step for the rest"},
                    {"key": "B", "label": "Leave it", "detail": "I will look at these agents myself"}],
    }


# ---- readiness ----


def _ago(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    if minutes < 90:
        return f"{_count(minutes, 'minute')} ago"
    return f"{_count(round(minutes / 60), 'hour')} ago" if minutes < 48 * 60 else f"{minutes // 1440} days ago"


def _unready(r: Row, m: Machine) -> Optional[str]:
    if r["state"] == "unknown":
        return "Steer cannot read what runs in it"
    if r["state"] not in ("running", "asking"):
        return ("its agent is not running, only its terminal is open. Start it again, or if it is no longer needed, "
                f"turn off reopening with: hc keep {r['name']} --off" if r["kept"] and not r["boot"] else
                "its agent is not running, only its terminal is open; start it again")
    if r.get("signed_out"):
        return SIGNED_OUT
    if r["notes"]:  # judged first: these need no login or conversation to be found again
        if r["notes_at"] is None:
            return "it restarts from its notes, and it has none that can be read"
        if r.get("notes_problem"):
            return f"it restarts from its notes, and they cannot be used: {r['notes_problem']}"
        if r["kept"] and r.get("notes_only"):
            return ("it is set both to reopen in its terminal and to start from its notes, and after a restart the first "
                    f"can stop the second. Turn the first off with: hc keep {r['name']} --off")
        age = m.clock() - r["notes_at"]
        if age > NOTES_FRESH:
            return f"its notes were last saved {_ago(age)}; ask it to save them first"
    if not r["login"]:
        return "Steer cannot tell which saved login it uses"
    if not Path(r["login"]).is_dir():
        return f"its {login_name(r['login'])} login folder is missing"
    if r["notes"]:
        return None
    if not r["conversation"]:
        return "Steer cannot tell which conversation it has open"
    if not r.get("found"):
        return f"its conversation is not saved in the {login_name(r['login'])} login"
    newer = newer_copy(r["kind"], m.home, Path(r["login"]), r["conversation"], r["last_message"])
    if newer:
        return f"it has an old copy open; a newer one is in the {login_name(newer)} login"
    if not r["registered"] and r["boot_opens"] != r["conversation"]:
        return "nothing is set to reopen its conversation after a restart"
    return None


def readiness(rows: Dict[str, Row], m: Machine, *, operator: bool = True) -> Row:
    """Ready only when every agent this account should have is here and can come back as it is, and a second copy of
    the history is proven to be off the machine. Should have: everyone on the start list, plus every kept agent. An
    account with none is not ready either, because then nothing shows that Steer saw its agents. Agents on other accounts are listed as not checked, never as ready. The proof of the second
    copy is the operator's file, so a workspace account says who checks it instead of reporting a gap it cannot see."""
    start_list = hr.boot_list(m.home)
    own = {k: r for k, r in rows.items() if r["account"] == "own"}
    due = {k: r for k, r in own.items() if k in (start_list or ()) or r["boot"]
           or r["kept"] and (r["agent"] or r["state"] in ("running", "asking", "unknown"))}
    mine = standing(due)
    missing = [{"what": r["name"], "why": why} for r in due.values() for why in [_unready(r, m)] if why]
    missing += [{"what": name, "why": "it should start with this machine, but it is not running now"}
                for name in sorted((start_list or set()) - set(own))]
    if start_list is None:
        missing.append({"what": "Start list", "why": "Steer cannot read which agents should start with this machine "
                        "(~/.config/herdr-core/boot.json)"})
    elif start_list:
        missing += _boot_problems(start_list, m)
    if start_list is not None and not mine and not missing:
        missing.append({"what": "Agents", "why": "Steer found none on this account that would come back"})
    at = backup_time(m)
    backup = "operator" if not operator else "not checked" if at is None else "ok" if m.clock() - at <= BACKUP_FRESH else "old"
    if backup == "not checked":
        missing.append({"what": "Second copy", "why": "not checked. Steer has no proof that a copy of the history is off "
                        f"this machine; have your backup touch {BACKUP_MARKER} in Steer's state folder when it finishes"})
    elif backup == "old":
        missing.append({"what": "Second copy", "why": f"the last copy off this machine finished {_ago(m.clock() - at)}"})
    return {"ready": not missing, "missing": missing, "agents": len(mine), "backup": {"status": backup, "at": at},
            "not_checked": sorted(_who(r) for r in standing(rows).values() if r["account"] == "other"),
            "working": sorted(r["name"] for r in mine.values() if r.get("busy")),
            "temporary": sorted(r["name"] for r in rows.values() if r["account"] == "own" and r["kind"]
                                and not (r["kept"] or r["boot"]))}


def _ask_team(team: str) -> Any:
    """One team's own `restart-check --ready`, through its gate: the result it gave, or None when it gave none."""
    import system_status

    gate = shutil.which("gate-prompt") or "/usr/local/bin/gate-prompt"
    try:
        out = subprocess.run([gate, team, "--ready"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                             timeout=TEAM_READY_SECONDS, env=system_status._clean_env())
        reply = json.loads(out.stdout) if out.returncode == 0 else None
        return reply["result"] if isinstance(reply, dict) and not reply.get("error") else None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def _check_answer(answer: Any) -> None:
    """ValueError unless this is exactly the answer a team's gate gives, and it agrees with itself."""
    if not isinstance(answer, dict) or answer.get("type") != "restart_ready":
        raise ValueError("not a Ready answer")
    ready, agents, missing, working = (answer.get(k) for k in ("ready", "agents", "missing", "working"))
    if type(ready) is not bool or type(agents) is not int or agents < 0 or type(missing) is not list or type(working) is not list:
        raise ValueError("a field of the wrong kind")
    if not all(isinstance(w, str) for w in working) or not all(
            isinstance(g, dict) and isinstance(g.get("what"), str) and isinstance(g.get("why"), str) for g in missing):
        raise ValueError("a row of the wrong kind")
    if ready is bool(missing) or ready and not agents:
        raise ValueError("an answer that contradicts itself")


def readiness_all(own: Row, m: Machine) -> Row:
    """This account's answer with every team's own answer added. Ready only when all of them say Ready: a team that
    does not answer, or answers in a shape Steer does not know, is Not ready."""
    import system_status

    teams = [] if system_status._RT_CFG.get("single_user") else list(system_status.GATE_WORKSPACES)
    with ThreadPoolExecutor(max_workers=max(1, len(teams))) as pool:
        answers = list(pool.map(m.team_ready or _ask_team, teams))
    missing, working, agents, rows = list(own["missing"]), list(own["working"]), own["agents"], []
    for team, answer in zip(teams, answers):
        label = system_status.TEAM_LABELS.get(team, team)
        try:
            _check_answer(answer)
            gaps = [{"what": f"{label}, {g['what']}", "why": g["why"]} for g in answer["missing"]]
            count, busy, ready = answer["agents"], [f"{w} ({label})" for w in answer["working"]], answer["ready"]
        except (KeyError, TypeError, ValueError):
            gaps, count, busy, ready = [{"what": label, "why": "did not give a Ready answer"}], 0, [], False
        missing += gaps
        working += busy
        agents += count
        rows.append({"team": label, "ready": ready})
    return {**own, "ready": not missing, "missing": missing, "working": working, "agents": agents, "not_checked": [],
            "teams": rows}


# ---- recover ----


def _refusal(b: Row, a: Optional[Row], problems: List[str], after: Dict[str, Row], m: Machine, hook: Dict[str, Any]) -> Optional[str]:
    """Why Steer will not reopen this agent, with the operator's next step; None when it is safe."""
    name = b["name"]
    if b["account"] == "other" and a is not None and a["state"] == "unknown":
        return f"Steer cannot see it from this account. Ask the {b['team']} team to check terminal {name}"
    if b["account"] == "other":
        how = CONTINUE.get(b["kind"] or "", "its own continue command")
        return (f"it runs on another account. Ask the {b['team']} team to open terminal {name} there, run {how}, and "
                "check that the last message is the newest one")
    if a is not None and a["state"] == "unknown":
        return f"Steer cannot tell what runs in it. Look at it with: hc attach {name}"
    if a is not None and a["state"] == "other":
        return f"another program is running in its terminal. Look at it with: hc attach {name}"
    if a is not None and a["state"] in ("running", "asking"):
        if problems == [SIGNED_OUT]:
            return f"sign it in again in its terminal: hc attach {name}"
        if all("waiting for an answer" in p for p in problems):
            return f"answer the question in its terminal: hc attach {name}"
        return (f"an agent is still running there, and Steer never closes one. Close it with: hc attach {name}, then run "
                "steer restart-check --recover again")
    if b["notes"]:
        return f"it restarts from its notes. Start it in terminal {name} and have it read them first"
    if not (b["login"] and b["conversation"] and b["argv"]):
        return "Steer did not have its login and conversation saved, so it will not guess. Reopen it yourself"
    login = Path(b["login"])
    copy = find_copy(b["kind"], login, b["conversation"])
    if copy is None:
        return f"its conversation is no longer in the {login_name(login)} login. Nothing was opened"
    if b["last_message"] is None or copy[1] is None or copy[1] < b["last_message"] - SLACK:
        return f"the copy in the {login_name(login)} login is older than the conversation it had. Nothing was opened"
    newer = newer_copy(b["kind"], m.home, login, b["conversation"], copy[1])
    if newer:
        return (f"a newer copy of its conversation is in the {login_name(newer)} login. Choose which one to open; "
                "Steer will not guess")
    twin = next((r["name"] for r in after.values() if r["account"] == "own" and r.get("conversation") == b["conversation"]
                 and r["name"] != name), None)
    if twin:
        return f"its conversation is already open in {twin}"
    default = str(m.home / (".gemini" if b["kind"] == "agy" else f".{b['kind']}"))
    want = (b["kind"], None if b["login"] == default else b["login"])
    if not hook["accepted_record"](b["argv"], str(m.home)) or hr.record_identity(b["argv"], m.home) != want:
        return "its saved start command does not match its login, so Steer will not run it. Reopen it yourself"
    if not isinstance(b["cwd"], str) or not os.path.isabs(b["cwd"]) or not os.path.isdir(b["cwd"]):
        return "the folder it worked in is gone. Reopen it yourself"
    return None


def _reopen(b: Row, a: Optional[Row], m: Machine) -> bool:
    """Open the saved conversation through hc: in the agent's own empty terminal, or in a new one with its name."""
    hc = shutil.which("hc", path=m.environ.get("PATH")) or str(m.home / ".local/bin/hc")
    if a is not None:
        argv = [hc, "send", str(a["address"]), f"cd {shlex.quote(b['cwd'])} && {shlex.join(b['argv'])}"]
    else:
        labels = [word for k, v in sorted(b["labels"].items()) for word in ("--label", f"{k}={v}")]
        argv = [hc, "run", "--bg", "--keep", "--no-parent", "--name", b["name"], "--cwd", b["cwd"], *labels, "--", *b["argv"]]
    env = {k: v for k, v in m.environ.items() if not k.startswith("HC_") or k == "HC_SESSION"}
    try:
        return m.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, env=env).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def recover(before: Dict[str, Row], booted: float, m: Machine) -> List[Row]:
    """Try each agent that is still wrong now, once. Rows: name, status (reopened, started or needs you) and text."""
    after = _live_or_down(before, m)
    out: List[Row] = []
    opened: List[Tuple[str, Row]] = []
    hook = _hook()
    for r in compare(before, after, booted):
        if not r["problems"] and r["read"]:
            continue
        b, a = before[r["key"]], after.get(r["key"])
        why = _refusal(b, a, r["problems"], after, m, hook)
        if why is None and not _herdr_running(m):
            why = "Herdr is not running on this account. Open Herdr, then run steer restart-check --recover again"
        if why is None and not _reopen(b, a, m):
            why = f"Herdr did not start it. Look at it with: hc attach {b['name']}"
        row = {"key": r["key"], "name": _who(r), "status": "needs you" if why else "started", "text": why or ""}
        out.append(row)
        if not why:
            opened.append((r["key"], row))
    waited = 0
    while opened and waited < CONFIRM_SECONDS:
        m.sleep(2)
        waited += 2
        now = own_agents(m)
        for key, row in list(opened):
            check = compare({key: before[key]}, now, booted)[0]
            if check["read"] and not check["problems"]:
                row.update(status="reopened", text="reopened on its saved conversation")
                opened.remove((key, row))
    for _, row in opened:
        row["text"] = f"started, but not confirmed yet. Look at it with: hc attach {row['name']}"
    return out


def recover_text(results: List[Row]) -> Row:
    """The notice that reports what Recover did."""
    done = [r for r in results if r["status"] == "reopened"]
    rest = [r for r in results if r["status"] != "reopened"]
    if not results:
        subject = "Nothing left to recover"
        body = "Every agent is running again."
    elif not rest:
        subject = f"Recovered {_count(len(done))}"
        body = f"{', '.join(r['name'] for r in done)} reopened on the saved conversation."
    else:
        subject = f"{_count(len(rest))} still need{'s' if len(rest) == 1 else ''} you after the restart"
        body = (f"Reopened {len(done)} of {len(results)}. " if done else "") + "The step for each one is below."
    return {"kind": "notice", "subject": subject, "body": body,
            "context": "## After Recover\n" + "\n".join(f"- {r['name']}: {r['text']}" for r in results) if results else ""}


# ---- state and the sync tick ----


def _read(conn: sqlite3.Connection) -> Row:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (META_KEY,)).fetchone()
    try:
        state = json.loads(row[0]) if row else {}
    except ValueError:
        state = {}
    return state if isinstance(state, dict) else {}


def _write(conn: sqlite3.Connection, state: Row) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (META_KEY, json.dumps(state, allow_nan=False)))
    conn.commit()


@contextlib.contextmanager
def _state(db: Path) -> Any:
    """The open database, held by one check at a time. RestartCheckError when another one is running."""
    import watchdog_heartbeat

    if not Path(db).is_file():
        raise RestartCheckError("Steer has no saved state on this account yet; start Steer first")
    try:
        with watchdog_heartbeat.state_lock(Path(db).parent / "restart-check.lock"), \
                contextlib.closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=rw", uri=True, timeout=10)) as conn:
            yield conn
    except watchdog_heartbeat.ConfigError:
        raise RestartCheckError("another restart check is running; try again in a minute") from None


def _pending(state: Row, boot: str) -> bool:
    """The machine restarted since the last save, and that restart has not been judged."""
    saved = state.get("snapshot") or {}
    return bool(saved) and saved.get("boot") != boot and (state.get("report") or {}).get("boot") != boot


def _save(conn: sqlite3.Connection, state: Row, rows: Dict[str, Row], boot: str, now: float) -> bool:
    """Save the standing agents. An empty list never replaces a real one that is under an hour old."""
    agents = standing(rows)
    old = state.get("snapshot") or {}
    if not agents and old.get("agents") and now - old.get("at", 0) < 3600:
        return False
    state["snapshot"] = {"boot": boot, "at": now, "agents": agents}
    _write(conn, state)
    return True


def _post(config: Row, db: Path, card: Row, *, push: bool) -> str:
    import desk_d
    import steer_cli
    import steer_guards

    owner = steer_guards.alert_owner(config)
    if push:
        return str(steer_cli.send_via_local_desk(card, owner=owner, db_path=db)["result"].get("code") or "")
    daemon = desk_d.DeskDaemon(db_path=db)
    try:
        return str(daemon.create_item(owner=owner, **card).get("code") or "")
    finally:
        daemon.close()


def _judge(conn: sqlite3.Connection, state: Row, config: Row, db: Path, m: Machine, boot: str, booted: float) -> str:
    """Compare once for this restart, tell the operator once, and remember it."""
    now, before = m.clock(), state["snapshot"]["agents"]
    settled = now - booted >= GIVE_UP
    if not settled and not _herdr_running(m):
        return "waiting"
    after = _live_or_down(before, m)
    results = compare(before, after, booted)
    bad = any(r["problems"] for r in results)
    if not settled and not bad and any(not r["read"] for r in results):
        return "waiting"
    code = ""
    if results:
        # One topic per restart: if Steer stops between posting and saving, the next tick refreshes this same card.
        code = _post(config, db, {**result_card(results), "topic_key": f"restart-check:{boot[:36].lower()}"}, push=bad)
    state["report"] = {"boot": boot, "booted": booted, "at": now, "code": code if bad else "", "results": results,
                       "before": before}
    _write(conn, state)
    return "recover card" if bad else "clean"


def _answered(conn: sqlite3.Connection, code: str, now: float) -> bool:
    """True once the operator picked Recover on this card and can no longer undo the tap."""
    row = conn.execute("SELECT status, decision_id, reply_text, resolved_at FROM items WHERE code = ? "
                       "ORDER BY id DESC LIMIT 1", (code,)).fetchone()
    if row is None or row[0] == "open" or not row[1] or not re.match(r"A\s*(:|$)", str(row[2] or "")):
        return False
    at = role_contract.parse_stamp(row[3])
    return at is not None and now - at >= UNDO_WINDOW


def tick(db: Path, config: Optional[Row] = None, m: Optional[Machine] = None) -> str:
    """One step from Steer's sync tick: judge a restart, act on a Recover answer, or save when 15 minutes have passed.
    Every other call costs one small read. Returns a word for the tick's own log."""
    m = m or Machine()
    boot, booted = boot_info(m)
    if boot is None:
        return "unsupported"
    if config is None:
        import steer_config
        config = steer_config.get_config()
    with _state(db) as conn:
        state, now = _read(conn), m.clock()
        if _pending(state, boot):
            return "waiting" if now - booted < SETTLE else _judge(conn, state, config, db, m, boot, booted)
        report = state.get("report") or {}
        if report.get("boot") == boot and report.get("code") and "recovered_at" not in report \
                and _answered(conn, report["code"], now):
            report["recovered_at"] = now  # claimed first: an answer is carried out once, even if this run stops half way
            _write(conn, state)
            results = recover(report["before"], booted, m)
            _post(config, db, recover_text(results), push=any(r["status"] != "reopened" for r in results))
            return "recovered"
        if 0 <= now - (state.get("snapshot") or {}).get("at", 0) < SAVE_EVERY or shutting_down(m):
            return "idle"
        try:
            rows = live_agents(m)
        except RestartCheckError:
            return "idle"  # the last save stands until Herdr answers again
        return "saved" if _save(conn, state, rows, boot, now) else "idle"


# ---- steer restart-check ----


def run(args: Any, db: Optional[Path], *, operator: bool = True, m: Optional[Machine] = None) -> Row:
    m = m or Machine()
    if getattr(args, "all", False) and not (args.ready and operator):
        raise RestartCheckError("--all goes with --ready, on the operator account")
    boot, booted = boot_info(m)
    if boot is None:
        raise RestartCheckError("this system does not say when it started, so there is nothing to compare")
    if args.ready and not operator:
        return {"ok": True, "mode": "ready", "saved": False, **readiness(own_agents(m), m, operator=False)}
    if not operator:
        raise RestartCheckError("this account can only run steer restart-check --ready; the operator runs the rest")
    with _state(db) as conn:
        state, now = _read(conn), m.clock()
        pending = _pending(state, boot)
        if args.snapshot or args.ready:
            rows = live_agents(m)
            saved = not pending and _save(conn, state, rows, boot, now)
            if args.ready:
                own = readiness(rows, m)
                return {"ok": True, "mode": "ready", "saved": saved,
                        **(readiness_all(own, m) if getattr(args, "all", False) else own)}
            if pending:
                raise RestartCheckError("Steer is still checking the last restart; try again in a few minutes")
            if not saved:
                raise RestartCheckError("no agents are running, so the last save was kept")
            return {"ok": True, "mode": "snapshot", "agents": list(standing(rows).values())}
        report = state.get("report") or {}
        if args.recover:
            if not pending and report.get("boot") != boot:
                raise RestartCheckError("this machine has not restarted since Steer's last save; there is nothing to recover")
            before = state["snapshot"]["agents"] if pending else report["before"]
            if not pending:
                report["recovered_at"] = now
                _write(conn, state)
            return {"ok": True, "mode": "recover", "results": recover(before, booted, m)}
        saved_at = (state.get("snapshot") or {}).get("at")
        return {"ok": True, "mode": "status", "pending": pending, "started": booted, "saved_at": saved_at,
                "agents": len((state.get("snapshot") or {}).get("agents") or {}),
                "report": {k: report[k] for k in ("at", "code", "results")} if report.get("boot") == boot else None,
                "now": compare(report["before"], _live_or_down(report["before"], m), booted)
                if report.get("boot") == boot and not pending else None}


def exit_code(res: Row) -> int:
    if res["mode"] == "ready":
        return 0 if res["ready"] else 1
    if res["mode"] == "recover":
        return 1 if any(r["status"] != "reopened" for r in res["results"]) else 0
    return 0


def print_human(res: Row) -> None:
    if res["mode"] == "ready":
        scope = " for the agents on this account" if res["not_checked"] else ""
        copy = "" if res["backup"]["status"] == "operator" else ", and a second copy of the history is off this machine"
        print(f"Ready to restart{scope}. {_count(res['agents'])} can reopen where they are{copy}."
              if res["ready"] else "Not ready to restart.")
        if "teams" in res:
            print(f"Asked {_count(len(res['teams']), 'team')}: {sum(t['ready'] for t in res['teams'])} ready.")
        for row in res["missing"]:
            print(f"  {row['what']}: {row['why']}")
        if res["backup"]["status"] == "operator":
            print("Second copy of the history: the operator's own check covers it, not this one.")
        if res["not_checked"]:
            print(f"Not checked, on other accounts: {', '.join(res['not_checked'])}. "
                  "Each team can run steer restart-check --ready.")
        if res["working"]:
            print(f"Working right now: {', '.join(res['working'])}")
        if res["temporary"]:
            print(f"Temporary, will not come back: {', '.join(res['temporary'])}")
    elif res["mode"] == "snapshot":
        print(f"Saved {_count(len(res['agents']))}: {', '.join(sorted(_who(r) for r in res['agents']))}")
    elif res["mode"] == "recover":
        if not res["results"]:
            print("Nothing to recover. Every agent is running again.")
        for r in res["results"]:
            print(f"{r['name']}: {r['text']}")
    else:
        now = time.time()
        if res["saved_at"]:
            print(f"Last saved {_ago(now - res['saved_at'])}: {_count(res['agents'])}.")
        else:
            print("Nothing saved yet. Steer saves every 15 minutes, or run steer restart-check --snapshot.")
        report = res["report"]
        if res["pending"]:
            print("The machine restarted. Steer checks the agents two minutes after it starts.")
        elif report:
            first = sum(1 for r in report["results"] if r["problems"] or not r["read"])
            bad = [r for r in res["now"] if r["problems"] or not r["read"]]
            print(f"First check after the restart, {_ago(now - report['at'])}: {len(report['results']) - first} of "
                  f"{_count(len(report['results']))} back.")
            print(f"Now: {len(res['now']) - len(bad)} of {len(res['now'])} back.")
            for r in bad:
                print(f"  {_who(r)}: {' and '.join(r['problems']) or 'could not be checked'}")
            for line in _how_back(res["now"]):
                print(line)


# ---- doctor ----


def login_problem(term: Row, role: Optional[Row], hook: Dict[str, Any], m: Any) -> Optional[str]:
    """Why a running agent is on the wrong login or an old copy of its conversation; None when neither shows.
    `m` is doctor's own environment: home, uid and proc_root are all this reads."""
    machine = Machine(home=m.paths.home, uid=m.uid, environ=dict(getattr(m, "environ", {}) or {}),
                      proc_root=getattr(m, "proc_root", Path("/proc")), state_dir=m.paths.home)
    row = _agent_row(term, role, hook, machine)
    if row["state"] not in ("running", "asking") or not row["login"]:
        return None
    kind = row["kind"]
    launch = hr._launch(term.get("argv"), {}, machine.home)
    if launch is None or not launch[2]:
        env = role.get("env") if isinstance(role, dict) and isinstance(role.get("env"), dict) else {}
        launch = hr._launch(role.get("argv"), env, machine.home) if isinstance(role, dict) else None
    if launch is not None and launch[0] == kind and launch[2]:
        want = launch[1] or str(machine.home / f".{kind}")
        if want != row["login"]:
            return f"runs on the {login_name(row['login'])} login, but it is set up for {login_name(want)}"
    if row["conversation"]:
        newer = newer_copy(kind, machine.home, Path(row["login"]), row["conversation"], row["last_message"])
        if newer:
            return (f"has an old copy of its conversation open from the {login_name(row['login'])} login; a newer copy is "
                    f"in the {login_name(newer)} login")
    return None
