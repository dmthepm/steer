"""Agent currency: which CLI and Steer skill versions each agent account has (`steer doctor --phase agents`).

Read-only. Steer reads and announces; it never installs, links, deletes or repairs anything here, and it runs no
program: versions come from install paths and package metadata, commits from VERSION markers and git's own files.
The phase compares, per account it can see:

- the resolved binary and version of each agent CLI against the reviewed pins (paths come from
  ``runtime.agent_currency`` in the Steer config, never from this file);
- every installed Steer skill's content hash against this Steer's own copy;
- copies without a receipt, backup files and folders, retired skills, and ``SKILL.md`` files that state a
  version or an absolute home path.

Another account is read only through what every local account could read anyway (world-readable, every directory
on the way and every link target included). That holds inside the shared release too: nothing there is exempt.
Anything else is reported as not verified, never guessed, and a result with something not verified is never
clean. The shared release is verified once (``verify_release``) and every view of it reads that result.
Stdlib only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pwd
import re
import secrets
import stat
import sys
import time
import tomllib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SCHEMA = "steer-agent-currency.v1"
RECEIPT_SCHEMA = "steer-skill-receipt.v1"
RECEIPT_DIRNAME = ".steer-receipts"
NOTE_SCHEMA = "steer-agent-note.v1"
NOTE_FILENAME = "agent-currency.json"
GUARD_META_KEY = "agent_currency_guard"
GUARD_TOPIC = "agent-currency"
STALE_SHARED_HOURS = 24

# tool -> the names a mise config or lock may pin it under (first match wins; runtime.agent_currency.pin_names adds one).
TOOLS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("claude", ("claude", "npm:@anthropic-ai/claude-code")),
    ("codex", ("codex", "npm:@openai/codex")),
    ("hc", ("hc", "herdr-core", "github:herdrdev/herdr-core")),
    ("mb", ("mb",)),
    ("steer", ()),
    ("cf", ("cf", "npm:cf")),
    ("wrangler", ("wrangler", "npm:wrangler")),
)
TOOL_NAMES = tuple(name for name, _ in TOOLS)
DEFAULT_SKILL_DIRS = (".agents/skills", ".claude/skills", ".codex/skills")
# Skills that were replaced and should no longer be installed anywhere (the old TUI `herdr` skill; agents use herdr-core).
DEFAULT_RETIRED_SKILLS = ("herdr",)

# Every read is bounded. A scan that hits a bound is marked incomplete; it is never reported as a clean result.
MAX_PIN_BYTES = 2 * 1024 * 1024
MAX_SKILL_MD_BYTES = 512 * 1024
MAX_FILE_BYTES = 512 * 1024  # one file in a skill tree; a larger one leaves the tree unhashed (as steer_setup does)
MAX_DIR_ENTRIES = 2000  # entries read from one skills directory
MAX_TREE_ENTRIES = 2000  # entries read inside one skill folder
MAX_TREE_DEPTH = 8
MAX_ACCOUNT_SKILL_FILES = 4000  # SKILL.md files read per account
MAX_ACCOUNT_BYTES = 128 * 1024 * 1024  # bytes read and hashed per account
MAX_PACKED_REFS_BYTES = 8 * 1024 * 1024
MAX_PACKAGE_JSON_BYTES = 256 * 1024
MAX_LINK_HOPS = 16
MAX_PATH_PARTS = 64
MAX_INCOMPLETE = 20
# Where the walk that proves a path is readable by everyone starts. Every directory from here down is checked.
_PUBLIC_WALK_BASE = "/"

_SETTING_STR_KEYS = ("operator_pins", "shared_pins", "steer_pin", "shared_bin_dir")
_REL_DIR_RE = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){0,3}$")
_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_WORKSPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f<>]")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_GIT_REF_RE = re.compile(r"^refs/[A-Za-z0-9._/@+-]{1,200}$")
_INSTALL_VERSION_RE = re.compile(r"/installs/[^/]+/([^/]+)/")
_VERSIONS_DIR_RE = re.compile(r"/versions/v?(\d+(?:\.\d+){1,3}(?:[-+][0-9A-Za-z.+-]{1,40})?)(?:/|$)")
_VERSION_OK_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$")
_VERSION_TOKEN_RE = re.compile(r"(?<![\w.])v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?)(?![\w]|\.\d)")
_HOME_PATH_RE = re.compile(r"(?<![\w.])/(?:home|Users)/[A-Za-z_][A-Za-z0-9._-]*")
_BACKUP_RE = re.compile(r"(?:\.bak(?:[._-].*)?|\.backup(?:[._-].*)?|\.orig|\.old|~)$|^backups?(?:[._-]\d.*)?$", re.I)

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW | _CLOEXEC
_O_FILE = os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK | _CLOEXEC
# A folder that is only passed through is opened for search alone (O_PATH on Linux, O_SEARCH where there is one):
# that needs no permission to list it, so a folder others may enter but not list (mode 0111) is walked like any
# other. Listing is asked for only where a folder is actually enumerated (_O_DIR).
# Older Python builds on macOS omit O_SEARCH. Darwin defines it as O_EXEC | O_DIRECTORY.
_DARWIN_O_EXEC = 0x40000000
_O_WALK = ((getattr(os, "O_PATH", 0) or getattr(os, "O_SEARCH", 0)
            or (_DARWIN_O_EXEC if sys.platform == "darwin" else os.O_RDONLY))
           | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW | _CLOEXEC)
# Whatever a name refers to, opened only to say what it is and where it really sits: no permission to read it.
_O_ANY = (getattr(os, "O_PATH", 0) or (os.O_RDONLY | os.O_NONBLOCK)) | _NOFOLLOW | _CLOEXEC
MAX_RELEASE_ENTRIES = 20000  # entries looked at when checking who may read a shared release
MAX_RELEASE_DEPTH = 12
MAX_CLOSED_SHOWN = 5  # closed paths named in one finding; the rest are counted


def _all_may(mode: int, want: int) -> bool:
    """Whether the owner, the group and everyone else each hold every permission in want (an rwx triplet, 0o5 = r-x).

    "Open to all" has to hold for each class: an account that owns a file, or is in its group, is judged by that
    class alone, so a mode like 0745 or 0705 shuts the group out even though everyone else may pass. Which class
    each account falls in is not looked up; a mode that withholds the permission from any class is not open to all.
    """
    return all(((mode >> shift) & want) == want for shift in (6, 3, 0))

# Findings come in two classes. "drift" is something read and found different; "unverified" is something that was
# asked for and could not be read or proved. Either one makes the result not clean.
DRIFT, UNVERIFIED = "drift", "unverified"
_WHY_TEXT = {
    "private": "not readable by every account on this machine, or reached through a path or link that is not",
    "denied": "not readable from this account",
    "missing": "not there",
    "other": "could not be opened",
    "cut": "too large to read in full",
    "rejected": "reached through a link inside the shared release, which is never followed",
    "link": "a link where a plain file is expected",
    "type": "not a folder or a plain file where one is expected",
}


# ---- Settings (runtime.agent_currency) ----


def validate_settings(raw: Any) -> Dict[str, Any]:
    """Validate ``runtime.agent_currency``. Raises ValueError naming the bad key."""
    if not isinstance(raw, dict):
        raise ValueError("runtime.agent_currency must be a JSON object")
    known = set(_SETTING_STR_KEYS) | {"skill_dirs", "retired_skills", "pin_names"}
    extra = sorted(set(raw) - known)
    if extra:
        raise ValueError(f"unknown runtime.agent_currency key: {extra[0]!r}")
    out: Dict[str, Any] = {}
    for key in _SETTING_STR_KEYS:
        val = raw.get(key)
        if val is None:
            continue
        if not isinstance(val, str) or _CONTROL_RE.search(val) or not val.strip() or len(val.strip()) > 200:
            raise ValueError(f"invalid runtime.agent_currency.{key}")
        out[key] = val.strip()
    dirs = raw.get("skill_dirs")
    if dirs is not None:
        if (not isinstance(dirs, list) or not 1 <= len(dirs) <= 8
                or any(not isinstance(d, str) or not _REL_DIR_RE.fullmatch(d) or ".." in d.split("/") for d in dirs)):
            raise ValueError("runtime.agent_currency.skill_dirs must list 1-8 home-relative directories")
        out["skill_dirs"] = list(dict.fromkeys(dirs))
    retired = raw.get("retired_skills")
    if retired is not None:
        if (not isinstance(retired, list) or len(retired) > 32
                or any(not isinstance(n, str) or not _SKILL_NAME_RE.fullmatch(n) for n in retired)):
            raise ValueError("runtime.agent_currency.retired_skills must list up to 32 skill names")
        out["retired_skills"] = list(dict.fromkeys(retired))
    names = raw.get("pin_names")
    if names is not None:
        if (not isinstance(names, dict) or any(
                k not in TOOL_NAMES or not isinstance(v, str) or _CONTROL_RE.search(v) or not 1 <= len(v) <= 80
                for k, v in names.items())):
            raise ValueError("runtime.agent_currency.pin_names must map a known tool to its pin name")
        out["pin_names"] = dict(names)
    return out


def settings(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    rt = (cfg or {}).get("runtime") or {}
    raw = rt.get("agent_currency")
    out = dict(raw) if isinstance(raw, dict) else {}
    if not out.get("shared_bin_dir") and rt.get("trusted_root_prefix"):
        out["shared_bin_dir"] = str(rt["trusted_root_prefix"]).rstrip("/") + "/bin"
    out.setdefault("skill_dirs", list(DEFAULT_SKILL_DIRS))
    out.setdefault("retired_skills", list(DEFAULT_RETIRED_SKILLS))
    out.setdefault("pin_names", {})
    return out


# ---- Small read-only helpers ----


def _expand(raw: str, home: Path) -> Path:
    return home / raw[2:] if raw.startswith("~/") else Path(raw)


def _close(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


def _read_fd(fd: int, cap: int) -> Optional[bytes]:
    """Bytes of the open regular file fd if it is no larger than cap. None if not."""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
            return None
        chunks: List[bytes] = []
        left = cap + 1
        while left > 0:
            chunk = os.read(fd, min(65536, left))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
        return data if len(data) <= cap else None
    except OSError:
        return None


def _read_bounded(path: Any, cap: int, *, nofollow: bool = False) -> Optional[bytes]:
    """Bytes of a regular file no larger than cap, opened without blocking (a FIFO or device is refused, not read).

    Links are followed unless nofollow. None if it is anything else.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | _CLOEXEC | (_NOFOLLOW if nofollow else 0))
    except OSError:
        return None
    try:
        return _read_fd(fd, cap)
    finally:
        _close(fd)


def _show(path: Any, home: Path, account: str = "") -> str:
    """A path for output: ``~`` for the running user's home, ``~account`` for another account's."""
    text = str(path)
    root = str(home)
    if text == root or text.startswith(root + "/"):
        return ("~" + account if account else "~") + text[len(root):]
    return text


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _username(uid: int) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _account_home(name: str) -> Optional[Path]:
    try:
        return Path(pwd.getpwnam(name).pw_dir)
    except KeyError:
        return None


def _under(path: str, roots: Iterable[str]) -> bool:
    return any(r and (path == r or path.startswith(r.rstrip("/") + "/")) for r in roots)


# ---- Whose access a read uses ----


class Access:
    """How one account's files may be read.

    The running user's own account uses the user's own access and follows links. A peer account (``public``) is
    read only where every local account could read too: each directory on the way must be searchable by everyone,
    each link is resolved by hand under the same rule, and the file or folder itself must be readable by everyone.
    No path is exempt. A peer's link into the shared release is read under the same checks as anything else: a
    release that is published properly is open to all anyway, and one that is not has proved nothing about the
    paths its content hash does not cover.

    ``release`` is the real folder of the shared release. Every path, for every account, is opened by the same
    descriptor walk, and that walk refuses to follow any link that sits below that folder: why is then
    'rejected'. The rule is applied at the link, while the path is being walked, so it does not depend on what
    an earlier look at the release happened to list. The link that names the release from outside (``current``)
    is above the folder and is followed like any other.
    """

    __slots__ = ("public", "release")

    def __init__(self, public: bool = False, release: str = "") -> None:
        self.public = bool(public)
        self.release = str(release or "")

    def needs_public(self, real: str) -> bool:
        return self.public


OWN = Access()


def _walk_open(path: Any, *, public: bool, release: str = "", kind: str = "file", listed: bool = True,
               final_link: bool = True) -> Tuple[Optional[int], str, str]:
    """Open path one component at a time, by descriptor, never letting the kernel follow a link.

    Returns (fd, real path, why). why is '' on success, else 'missing', 'type', 'private', 'denied', 'rejected',
    'link' or 'other'. Two of these are things that were seen: 'missing' means a component is really not there
    (every folder above it was entered), and 'type' means what is there is not the kind asked for (a plain file
    where a folder is needed, a folder where a file is). The rest mean the walk did not get to see: a folder that
    is closed is 'private' or 'denied', and a limit or an I/O error is 'other'. None of those is ever evidence
    that something is absent.

    kind is 'dir', 'file' (a plain file, opened to read) or 'any' (whatever is there, opened only to name it).
    Each link is read and resolved here, one hop at a time:
    - a link that sits below ``release`` is not followed, whoever asks: 'rejected';
    - with ``final_link=False`` a link as the last name is not followed either: 'link'.

    A ``public`` walk starts at the walk base and reads only what every account could: each folder on the way
    must let its owner, its group and everyone else through (_all_may), and what is opened must be readable by
    all three. Without ``public`` the walk uses this account's own access and starts at ``/``. Either way a
    folder on the way is opened for search only; only the folder asked for with ``listed`` is opened to list.
    """
    text = os.fspath(path)
    base = _PUBLIC_WALK_BASE.rstrip("/") if public else ""
    if public:
        if not text.startswith("/") or not _under(text, [base or "/"]):
            return None, text, "private"
    elif not text.startswith("/"):
        text = os.path.join(os.getcwd(), text)
    pending = [c for c in text[len(base):].split("/") if c]
    names: List[str] = []
    fds: List[int] = []
    hops = 0
    real = base or "/"
    try:
        fds.append(os.open(base or "/", _O_WALK))
        while True:
            real = base + "".join("/" + n for n in names) or "/"
            st = os.fstat(fds[-1])
            if not pending:
                break
            if not stat.S_ISDIR(st.st_mode):
                return None, real, "other"
            if public and not _all_may(st.st_mode, 0o1):
                return None, real, "private"
            comp = pending.pop(0)
            if comp == ".":
                continue
            if comp == "..":
                if names:
                    names.pop()
                    _close(fds.pop())
                elif public:
                    return None, real, "private"  # would climb out of the walk base
                continue
            if len(names) >= MAX_PATH_PARTS:
                return None, real, "other"
            entry = os.stat(comp, dir_fd=fds[-1], follow_symlinks=False)
            if stat.S_ISLNK(entry.st_mode):
                if release and _under(f"{real.rstrip('/')}/{comp}", [release]):
                    return None, real, "rejected"  # a link inside the shared release is never followed
                if not pending and not final_link:
                    return None, real, "link"
                hops += 1
                if hops > MAX_LINK_HOPS:
                    return None, real, "other"
                target = os.readlink(comp, dir_fd=fds[-1])
                if target.startswith("/"):
                    if not _under(target, [base or "/"]):
                        return None, real, "private"
                    while len(fds) > 1:
                        _close(fds.pop())
                    names.clear()
                    pending = [c for c in target[len(base):].split("/") if c] + pending
                else:
                    pending = [c for c in target.split("/") if c] + pending
                continue
            # What is there was just looked at, so the wrong kind of thing is a fact and not a failed open.
            if pending or kind == "dir":
                if not stat.S_ISDIR(entry.st_mode):
                    return None, real, "type"
                # O_SEARCH can reject a closed directory before we obtain a descriptor for it.
                if public and not _all_may(entry.st_mode, 0o1):
                    return None, real, "private"
            if not pending and kind == "file" and not stat.S_ISREG(entry.st_mode):
                return None, real, "type"
            flags = _O_WALK if (pending or kind == "dir") else (_O_FILE if kind == "file" else _O_ANY)
            fds.append(os.open(comp, flags, dir_fd=fds[-1]))
            names.append(comp)
        if kind == "dir":
            if not stat.S_ISDIR(st.st_mode):
                return None, real, "other"
            want = 0o5 if listed else 0o1
        elif kind == "file":
            if not stat.S_ISREG(st.st_mode):
                return None, real, "other"
            want = 0o4
        else:
            if stat.S_ISLNK(st.st_mode):
                return None, real, "other"  # it became a link between the look and the open
            want = 0
        if public and not _all_may(st.st_mode, want):
            return None, real, "private"
        if kind == "dir" and listed:
            return os.open(".", _O_DIR, dir_fd=fds[-1]), real, ""  # the one folder that will be enumerated
        if kind == "dir" and not public:
            os.stat(".", dir_fd=fds[-1])  # a search-only open succeeds on a folder that cannot be entered; this does not
        return fds.pop(), real, ""
    except FileNotFoundError:
        return None, real, "missing"
    except PermissionError:
        return None, real, "denied"
    except OSError:
        return None, real, "other"
    finally:
        for fd in fds:
            _close(fd)


def _open_path(path: Any, access: Access, *, directory: bool, listed: bool = True,
               final_link: bool = True) -> Tuple[Optional[int], str, str]:
    """(fd, real path, why) for path under access. The fd is a directory fd or a non-blocking file fd.

    A folder that will be listed is opened for reading. One that is only a place to look names up in
    (``listed=False``) is opened for search alone, so it needs no permission to list it.
    """
    return _walk_open(path, public=access.public, release=access.release, kind="dir" if directory else "file",
                      listed=listed, final_link=final_link)


def _resolve(path: Any, access: Access) -> Tuple[str, str]:
    """(real path, why) of whatever path names, walked under access without opening it to read."""
    fd, real, why = _walk_open(path, public=access.public, release=access.release, kind="any")
    if fd is not None:
        _close(fd)
    return real, why


def _read_why(path: Any, access: Access, cap: int, *,
              final_link: bool = True) -> Tuple[Optional[bytes], Optional[float], str]:
    """(bytes, mtime, why) of the plain file at path, walked under access and no larger than cap.

    why is '' when it was read. Otherwise the bytes are None and why is the walk's reason, so a caller can tell a
    file that is really not there ('missing') from one that is there and was not read. Only the first is ever a
    reason to look somewhere else for the answer.
    """
    fd, _real, why = _open_path(path, access, directory=False, final_link=final_link)
    if fd is None:
        return None, None, why
    try:
        data = _read_fd(fd, cap)
        return (data, os.fstat(fd).st_mtime, "") if data is not None else (None, None, "other")
    except OSError:
        return None, None, "other"
    finally:
        _close(fd)


def _read_at(path: Any, access: Access, cap: int, *, final_link: bool = True) -> Tuple[Optional[bytes], Optional[float]]:
    """(bytes, mtime) of the plain file at path, walked under access and no larger than cap. (None, None) if not."""
    return _read_why(path, access, cap, final_link=final_link)[:2]


def _list_dir(fd: int, cap: int) -> Tuple[List[str], bool]:
    """Up to cap entry names of the directory fd, sorted, and whether more were left unread."""
    names: List[str] = []
    cut = False
    with os.scandir(fd) as listing:
        for entry in listing:
            if len(names) >= cap:
                cut = True
                break
            names.append(entry.name)
    return sorted(names), cut


def _open_below(root_fd: int, rel: Tuple[str, ...], *, public: bool) -> Optional[int]:
    """The directory rel below root_fd, each step opened by descriptor without following a link."""
    fd = os.dup(root_fd)
    try:
        for name in rel:
            nxt = os.open(name, _O_DIR, dir_fd=fd)
            _close(fd)
            fd = nxt
            if public and not _all_may(os.fstat(fd).st_mode, 0o5):
                _close(fd)
                return None
        return fd
    except OSError:
        _close(fd)
        return None


def _hash_file(name: str, dir_fd: int, *, public: bool) -> Tuple[Optional[str], int, str]:
    """(sha256, size, why) of one regular file in dir_fd, read through its own descriptor and no further than the cap."""
    try:
        fd = os.open(name, _O_FILE, dir_fd=dir_fd)
    except OSError:
        return None, 0, "unreadable"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, 0, "unreadable"
        if public and not _all_may(st.st_mode, 0o4):
            return None, 0, "private"
        if st.st_size > MAX_FILE_BYTES:
            return None, 0, "oversized"
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                return None, 0, "oversized"
            digest.update(chunk)
        return digest.hexdigest(), total, ""
    except OSError:
        return None, 0, "unreadable"
    finally:
        _close(fd)


def scan_tree(root_fd: int, *, public: bool, budget: Dict[str, int]) -> Dict[str, Any]:
    """One bounded walk of a skill folder by descriptor: its content hash and the backup names inside it.

    The hash equals ``steer_setup._skill_tree_sha256`` for the same tree. It is None, with ``why``, when the tree
    holds a link ('links'), an oversized file ('oversized'), something that could not be read ('unreadable'),
    something not readable by everyone under a public read ('private'), or more than the bounds allow ('cut').
    """
    files: List[Tuple[Tuple[str, ...], str]] = []
    backups: List[str] = []
    why = ""
    entries = 0
    pending: List[Tuple[Tuple[str, ...], bool]] = [((), False)]
    while pending and why != "cut":
        rel, in_backup = pending.pop()
        dir_fd = _open_below(root_fd, rel, public=public)
        if dir_fd is None:
            why = why or ("private" if public else "unreadable")
            continue
        try:
            try:
                names, cut = _list_dir(dir_fd, MAX_TREE_ENTRIES - entries)
            except OSError:
                why = why or "unreadable"
                continue
            entries += len(names)
            if cut:
                why = "cut"
                break
            for name in names:
                here = rel + (name,)
                backup = bool(_BACKUP_RE.search(name))
                if backup and not in_backup:
                    backups.append("/".join(here))
                try:
                    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                except OSError:
                    why = why or "unreadable"
                    continue
                if stat.S_ISLNK(st.st_mode):
                    why = why or "links"
                elif stat.S_ISDIR(st.st_mode):
                    if len(here) > MAX_TREE_DEPTH:
                        why = "cut"
                        break
                    pending.append((here, in_backup or backup))
                elif stat.S_ISREG(st.st_mode):
                    if budget["bytes"] < min(st.st_size, MAX_FILE_BYTES):
                        why = "cut"
                        break
                    digest, size, reason = _hash_file(name, dir_fd, public=public)
                    budget["bytes"] -= size
                    if digest is None:
                        why = why or reason
                    else:
                        files.append((here, digest))
        finally:
            _close(dir_fd)
    digest_hex: Optional[str] = None
    if not why:
        tree = hashlib.sha256()
        try:
            for rel, value in sorted(files):
                tree.update(("/".join(rel) + "\0" + value + "\n").encode())
            digest_hex = tree.hexdigest()
        except UnicodeEncodeError:
            why = "unreadable"
    return {"digest": digest_hex, "why": why, "backups": sorted(backups)}


def tree_sha256(path: Any, access: Access = OWN, budget: Optional[Dict[str, int]] = None) -> Optional[str]:
    """Content hash of the skill folder at path (None if it cannot be read in full; see scan_tree)."""
    fd, real, _why = _open_path(path, access, directory=True)
    if fd is None:
        return None
    try:
        return scan_tree(fd, public=access.needs_public(real),
                         budget=budget if budget is not None else {"bytes": MAX_ACCOUNT_BYTES})["digest"]
    finally:
        _close(fd)


def _skill_names(skills_dir: Path, access: Access = OWN) -> Tuple[List[str], bool]:
    """(names of the folders in an install's own skills dir that hold a SKILL.md, whether the listing was read in full).

    False when the directory is missing, unreadable or holds more than the bound: the names are then not the
    whole answer, and nothing compared against them may be called complete. Each SKILL.md is found by the walk
    under access, so one behind a link inside the shared release is not read, and the listing is then not whole.
    """
    fd, real, _why = _open_path(skills_dir, access, directory=True)
    if fd is None:
        return [], False
    try:
        names, cut = _list_dir(fd, MAX_DIR_ENTRIES)
    except OSError:
        return [], False
    finally:
        _close(fd)
    out: List[str] = []
    complete = not cut
    for name in names:
        md_fd, _md_real, why = _open_path(os.path.join(real, name, "SKILL.md"), access, directory=False)
        if md_fd is not None:
            _close(md_fd)
            out.append(name)
        elif why not in ("missing", "type"):
            # 'missing' is really no SKILL.md, 'type' a plain file beside the skills or a SKILL.md that is a
            # folder: seen, and not a skill. Anything else (closed to this account, behind a link the walk
            # refuses, a limit, an I/O error) is a skill that was not looked at, which is not the same as not there.
            complete = False
    return out, complete


# ---- Pins ----


def read_pins(path: Path, access: Access = OWN) -> Tuple[Dict[str, str], List[str], str]:
    """Tool versions from a mise ``config.toml`` ([tools] name = "x") or ``mise.lock`` ([[tools.name]] version).

    Returns (pins, unusable, error). ``unusable`` names the entries that are listed but give no version to compare
    (``codex = {}``, an empty list, a number): such a tool is tracked, so it is never reported as simply unpinned.
    """
    data, _mtime = _read_at(path, access, MAX_PIN_BYTES)
    if data is None:
        return {}, [], "unreadable"
    try:
        doc = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}, [], "not valid TOML"
    tools = doc.get("tools")
    if not isinstance(tools, dict):
        return {}, [], "no [tools] table"
    pins: Dict[str, str] = {}
    unusable: List[str] = []
    for name, value in tools.items():
        if isinstance(value, list) and value:
            value = value[0]
        if isinstance(value, dict):
            value = value.get("version")
        if isinstance(value, str) and _VERSION_OK_RE.fullmatch(value):
            pins[str(name)] = value
        else:
            unusable.append(str(name))
    return pins, sorted(unusable), ""


def _pin_names(tool: str, pin_names: Dict[str, str]) -> Tuple[str, ...]:
    return ((pin_names[tool],) if tool in pin_names else ()) + dict(TOOLS)[tool]


def _pin_for(tool: str, pins: Dict[str, str], pin_names: Dict[str, str], unusable: Iterable[str] = ()) -> Tuple[str, str]:
    """(pin, the name of an unusable entry) for tool: the first of its names the pin file lists decides."""
    bad = set(unusable)
    for name in _pin_names(tool, pin_names):
        if name in pins:
            return pins[name], ""
        if name in bad:
            return "", name
    return "", ""


def read_commit(path: Path, access: Access = OWN, *, nofollow: bool = False) -> Tuple[str, str]:
    """(40-hex commit, error) from a one-line marker file. error is '', 'unreadable' or 'not a commit id'.

    The file is walked under access: for an answer about what every account runs, it and every folder on the way
    to it must be open to every account. With nofollow, a link where the marker should be is unreadable,
    wherever it leads.
    """
    data, _mtime = _read_at(path, access, 256, final_link=not nofollow)
    if data is None:
        return "", "unreadable"
    value = data.decode("ascii", "replace").strip().lower()
    return (value, "") if _COMMIT_RE.fullmatch(value) else ("", "not a commit id")


# ---- Versions, read passively (nothing is executed) ----


def _path_version(real: str) -> str:
    match = _INSTALL_VERSION_RE.search(real)
    value = match.group(1).split("~", 1)[0] if match else ""
    if _VERSION_OK_RE.fullmatch(value):
        return value
    match = _VERSIONS_DIR_RE.search(real)
    return match.group(1) if match else ""


def _package_version(real: str, access: Access = OWN) -> str:
    """The version of the npm package whose ``bin`` is this file: the nearest package.json that names it.

    The package.json is read under access. A version that only this account can read says nothing about a tool
    every account runs, so for a shared tool it is not used.
    """
    folder = os.path.dirname(real)
    for _ in range(4):
        data, _mtime, why = _read_why(os.path.join(folder, "package.json"), access, MAX_PACKAGE_JSON_BYTES,
                                      final_link=False)
        if data is None and why != "missing":
            # Something of that name is there and was not read (closed, a link, a folder, too large): a
            # package.json further up is not the answer in its place. Only one that is really not there is.
            return ""
        if data is not None:
            try:
                doc = json.loads(data)
            except (ValueError, UnicodeDecodeError):
                return ""
            if not isinstance(doc, dict):
                return ""
            bins = doc.get("bin")
            targets = [bins] if isinstance(bins, str) else list(bins.values()) if isinstance(bins, dict) else []
            names_it = any(isinstance(t, str) and os.path.normpath(os.path.join(folder, t)) == real for t in targets)
            version = doc.get("version")
            return version if names_it and isinstance(version, str) and _VERSION_OK_RE.fullmatch(version) else ""
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return ""


def passive_version(real: str, access: Access = OWN) -> str:
    """A tool's version from where it is installed. '' when the install does not say; the binary is never run.

    ``real`` is the path the walk under access arrived at, so a version read from that path is one the same
    audience can see. The package metadata beside it is read under access too.
    """
    return _path_version(real) or _package_version(real, access)


def _git_head(root: Path, access: Access = OWN) -> Tuple[str, Optional[float]]:
    """(commit, when it last moved) of the checkout at root, read from git's own files. git is never run.

    Every file is walked under access and a link as the file itself is not read. Git looks in several places in
    turn (the branch's own file, the shared git dir, packed-refs), and the next place is tried only when the one
    before is really not there. A file that is there and was not read under access (closed, a link, too large)
    ends the reading with no answer: an older value further down the list is not this checkout's commit.
    """

    def text(path: Path, cap: int = 4096) -> Tuple[str, Optional[float], str]:
        data, mtime, why = _read_why(path, access, cap, final_link=False)
        return (data.decode("utf-8", "replace").strip() if data is not None else "", mtime, why)

    dotgit = root / ".git"
    gitdir = dotgit
    fd, _real, why = _open_path(dotgit, access, directory=True, listed=False, final_link=False)
    if fd is not None:
        _close(fd)
    elif why != "type":
        return "", None  # no checkout here, or a .git that was not looked into
    else:
        pointer, _moved, why = text(dotgit)
        if why or not pointer.startswith("gitdir:"):
            return "", None
        gitdir = Path(pointer.split(":", 1)[1].strip())
        gitdir = gitdir if gitdir.is_absolute() else root / gitdir
    head, moved, why = text(gitdir / "HEAD", 256)
    if why:
        return "", None
    if _COMMIT_RE.fullmatch(head.lower()):
        return head.lower(), moved
    if not head.startswith("ref:"):
        return "", None
    ref = head.split(":", 1)[1].strip()
    if not _GIT_REF_RE.fullmatch(ref) or any(part in ("", ".", "..") for part in ref.split("/")):
        return "", None
    common = gitdir
    pointer, _moved, why = text(gitdir / "commondir")
    if why and why != "missing":
        return "", None
    if pointer:
        common = Path(pointer) if os.path.isabs(pointer) else gitdir / pointer
    for base in dict.fromkeys((gitdir, common)):
        value, moved, why = text(base / ref, 256)
        if not why:
            # The branch's own file wins over anything packed, whatever it holds.
            return (value.lower(), moved) if _COMMIT_RE.fullmatch(value.lower()) else ("", None)
        if why != "missing":
            return "", None
    packed, moved, why = _read_why(common / "packed-refs", access, MAX_PACKED_REFS_BYTES, final_link=False)
    for line in (packed or b"").decode("utf-8", "replace").splitlines():
        if line[41:] == ref and line[40:41] == " " and _COMMIT_RE.fullmatch(line[:40].lower()):
            return line[:40].lower(), moved
    return "", None


def install_commit(root: Path, access: Access = OWN) -> str:
    """The 40-hex commit of a Steer install: its VERSION marker, else the HEAD of a checkout (read, not asked).

    The marker is the plain file of that name in the install. A link there is not read: what it leads to is some
    other file's word about this install. Marker and checkout are both read under access, so for an install
    every account runs they count only where every account could read them. (The shared release's commit is not
    read here at all: it comes from ``verify_release``, once, for every view, including when the install
    answering is that release.)

    The checkout is asked only when the marker is really not there. A marker that is there gives the answer or
    no answer: one that was not read under access (closed to this audience, a link, not a plain file) and one
    that was read and does not hold a commit both leave the install's commit unknown, and the checkout around
    it is then not the install's word either.
    """
    return _install_marker(root, access)[0]


def _install_marker(root: Path, access: Access) -> Tuple[str, Optional[float]]:
    """(commit, when it was written) for the install at root: its VERSION marker, else its checkout's HEAD."""
    data, mtime, why = _read_why(root / "VERSION", access, 256, final_link=False)
    if data is not None:
        # The marker is there and was read. What it holds is the install's word, and a value that is not a
        # commit is no word at all: the checkout around it does not get to answer in its place.
        value = data.decode("ascii", "replace").strip().lower()
        return (value, mtime) if _COMMIT_RE.fullmatch(value) else ("", None)
    if why != "missing":
        return "", None
    return _git_head(root, access)


def _install_updated_at(root: Path, access: Access = OWN) -> Optional[float]:
    return _install_marker(root, access)[1]


# ---- Tools ----


def _tool_row(tool: str, path: str, version: str, pin: str, pin_source: str, *, shared: bool,
              pin_problem: str = "") -> Dict[str, Any]:
    """One tool's row. pin_problem says why a configured pin gave nothing to compare: its file could not be read
    ('unreadable') or its entry holds no version ('unusable'). Either way the tool is not verified, not unpinned."""
    if not path:
        status = "missing" if pin else ("unverified" if pin_problem == "unusable" else "absent")
    elif not pin:
        status = "unverified" if pin_problem else "unpinned"
    elif not version:
        status = "unknown"
    else:
        status = "ok" if version == pin else "drift"
    return {"tool": tool, "path": path, "version": version, "pin": pin, "pin_source": pin_source,
            "status": status, "shared": shared}


def _steer_row(resolved: str, commit: str, pin: str, pin_source: str, *, shared: bool, pin_error: bool) -> Dict[str, Any]:
    row = _tool_row("steer", resolved, commit, pin, pin_source, shared=shared,
                    pin_problem="unreadable" if pin_error else "")
    row["version"], row["pin"] = commit[:12], pin[:12]
    return row


def _scoped_pin(tool: str, scope: str, ctx: Dict[str, Any]) -> Tuple[str, str]:
    """(pin, pin_problem) for tool from the operator or shared pin file."""
    pin, unusable = _pin_for(tool, ctx[f"{scope}_pins"], ctx["settings"]["pin_names"], ctx[f"{scope}_pins_unusable"])
    return pin, "unusable" if unusable else ("unreadable" if ctx[f"{scope}_pins_error"] else "")


def collect_tools(account: Dict[str, Any], ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    env = ctx["env"]
    rows: List[Dict[str, Any]] = []
    if not account["self"]:
        # Another account's PATH is not readable from here. What it runs is what the shared tool directory holds,
        # and that directory was read once, on its own (collect_shared_tools).
        shared_rows = {row["tool"]: row for row in ctx["shared_tools"]["tools"]}
        # A shared tool directory that is there and was not read says nothing about what is in it: not looked at
        # is not the same as not installed.
        unread = ctx["shared_tools"]["present"] and ctx["shared_tools"]["reachable"] is not True
        for tool, _names in TOOLS:
            if tool == "steer":
                rows.append(_steer_tool(account, "", ctx))
            elif tool in shared_rows:
                rows.append(dict(shared_rows[tool]))
            else:
                row = _tool_row(tool, "", "", "", "", shared=True)
                if unread:
                    row["status"] = "unchecked"
                rows.append(row)
        return rows
    shared_roots = ctx["shared_tool_roots"]
    shared_bins: Dict[str, str] = ctx["shared_bins"]
    for tool, _names in TOOLS:
        found = env.which(tool) or ""
        # What PATH finds is resolved by the same descriptor walk as everything else, one link at a time.
        real, why = _resolve(found, account["access"]) if found else ("", "")
        if why == "rejected" or (why and tool != "steer"):
            # It leads through a link inside the shared release, which is not followed, read or compared. Or PATH
            # names something the walk could not arrive at: then nothing is known about it, its pin included,
            # because whether it is a shared binary or a private one was not seen.
            row = _tool_row(tool, found, "", "", "", shared=False)
            row["status"] = "rejected" if why == "rejected" else "unchecked"
            rows.append(row)
            continue
        resolved = bool(found) and not why
        if not resolved:
            real = found  # named, and not something this walk could arrive at: nothing is read from near it
        # The same file as an entry of the shared tool directory is that shared binary, however this PATH got to
        # it (a private link outside the shared tree included). It is shown what the shared row shows, so one
        # executable never has two answers.
        same_bin = resolved and real in shared_bins
        shared = resolved and (same_bin or _under(real, shared_roots))
        if tool == "steer":
            rows.append(_steer_tool(account, real, ctx, resolved=resolved))
            continue
        scope = "shared" if shared else "operator"
        pin, problem = _scoped_pin(tool, scope, ctx)
        if same_bin:
            version = shared_bins[real]
        elif shared:
            # A binary in the shared tool tree is everybody's: its version counts only where everybody could
            # walk to it and read it.
            _real, closed = _resolve(real, ctx["access_all"])
            version = "" if closed else passive_version(real, ctx["access_all"])
        else:
            version = passive_version(real, account["access"]) if resolved else ""
        rows.append(_tool_row(tool, real, version, pin, scope if pin else "", shared=shared, pin_problem=problem))
    return rows


def collect_shared_tools(ctx: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Every tracked tool in the shared tool directory, read from that directory itself.

    Nobody's PATH is asked, so a private copy that comes first on the operator's PATH hides nothing here. Each
    entry is absent, dangling (a link that leads nowhere), unusable (not a file every account can reach and run)
    or a binary whose version is compared with the shared pin. Returns (the rows, the findings).
    """
    cfg = ctx["settings"]
    home = ctx["env"].paths.home
    bin_dir = str(cfg.get("shared_bin_dir") or "")
    # present: not shown to be absent. reachable: True when every account can enter it, False when it is seen to
    # be closed to some account, None when that was not established. Entries are looked up only when it is True.
    out: Dict[str, Any] = {"dir": _show(bin_dir, home) if bin_dir else "", "present": False, "reachable": None,
                           "tools": []}
    findings: List[Dict[str, Any]] = []
    ctx["shared_bins"] = {}

    def finding(kind: str, subject: str, detail: str, *, cls: str = DRIFT, needs: str = "sudo", key: str = "") -> None:
        findings.append({"kind": kind, "subject": subject, "detail": detail, "needs": needs, "class": cls,
                         "key": key or f"shared-tool:{subject}:{kind}"})

    if not bin_dir:
        if ctx["shared_pins_configured"]:
            finding("shared-tools-unverified", "shared tools", cls=UNVERIFIED, needs="agent", key="shared-tools:dir",
                    detail="shared pins are configured but no shared tool directory is, so no shared tool was checked")
        return out, findings
    if not os.path.isabs(bin_dir):
        finding("shared-tools-unverified", out["dir"], cls=UNVERIFIED, needs="agent", key="shared-tools:dir",
                detail="the shared tool directory is not an absolute path, so no shared tool was checked")
        return out, findings
    # The directory is never listed: each tracked tool is looked up in it by name. So it is opened for search
    # only, and a directory accounts may enter but not list (0111, 0711) is read like any other.
    # It is found by the same walk as everything else, so a configured path that leads through a link inside the
    # shared release is refused before anything in it is looked up.
    # The directory is for every account, so it is walked as every account would walk it, and that comes first:
    # no entry is looked up, present or not, in a directory some account cannot enter. What this account alone
    # can see in there says nothing about what the others run.
    dir_fd, real_dir, why = _open_path(bin_dir, ctx["access_all"], directory=True, listed=False)
    if dir_fd is None:
        if why == "missing":
            # A directory that only the trusted-root default names, with no shared pins, is optional. Anything
            # the config asks for by name must be there to be read.
            if ctx["shared_pins_configured"] or ctx["shared_bin_explicit"]:
                finding("shared-tools-unverified", out["dir"], cls=UNVERIFIED, needs="agent", key="shared-tools:dir",
                        detail=f"the shared tool directory is {_WHY_TEXT[why]}, so no shared tool was checked")
            return out, findings
        out["present"] = True
        if why == "private":
            # Seen: the directory, or a folder or link on the way to it, is closed to some account by its mode.
            out["reachable"] = False
            finding("shared-tool-broken", out["dir"], key="shared-tools:dir",
                    detail="the shared tool directory, or a folder or link on the way to it, is closed to its owner, "
                           "its group or everyone else, so not every account can run what is in it; nothing in it "
                           "was looked up")
        else:
            finding("shared-tools-unverified", out["dir"], cls=UNVERIFIED, needs="agent", key="shared-tools:dir",
                    detail=f"the shared tool directory is {_WHY_TEXT[why]}, so no shared tool was checked")
        return out, findings
    out["present"], out["reachable"] = True, True
    try:
        for tool, _names in TOOLS:
            out["tools"].append(_shared_tool(tool, dir_fd, real_dir, ctx, finding))
    finally:
        _close(dir_fd)
    return out, findings


def _shared_tool(tool: str, dir_fd: int, real_dir: str, ctx: Dict[str, Any], finding: Any) -> Dict[str, Any]:
    entry = f"{real_dir}/{tool}"
    steer = tool == "steer"
    pin, problem = ("", "") if steer else _scoped_pin(tool, "shared", ctx)

    def row(path: str, version: str, status: str = "") -> Dict[str, Any]:
        out = _tool_row(tool, path, version, pin, "shared" if pin else "", shared=True, pin_problem=problem)
        if status:
            out["status"] = status
        return out

    try:
        os.stat(tool, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        out = row("", "")
        if out["status"] == "missing":
            finding("tool-missing", tool, f"{tool} is pinned at {pin} but is not in the shared tool directory",
                    key=f"tool:{tool}:{pin}")
        return out
    except OSError:
        finding("shared-tool-unverified", tool, f"the shared {tool} entry could not be read", cls=UNVERIFIED)
        return row(entry, "", "unchecked")
    # The way another account reaches the tool is walked as that account would walk it: from the top, through the
    # configured directory, the entry and every link hop, to the file. Each folder on that way has to let every
    # account through and the file has to be readable and runnable by all; checking only where the links end up
    # would pass a tool that sits behind a directory nobody else can enter.
    configured = str(ctx["settings"]["shared_bin_dir"]).rstrip("/") or "/"
    file_fd, real, why = _open_path(os.path.join(configured, tool), ctx["access_all"], directory=False)
    # Which file this entry is, as this account's own walk names it. Nothing is read from it: it is how a PATH
    # that reaches the same file some other way is recognised as the same shared binary, and then shown exactly
    # what is shown here.
    own_real, own_why = _resolve(os.path.join(configured, tool), ctx["access_own"])
    shown = ctx["shared_bins"]
    if not own_why:
        shown[own_real] = ""
    if file_fd is None and why == "missing":
        finding("shared-tool-broken", tool, f"the shared {tool} is a link that leads nowhere", key=f"shared-tool:{tool}:broken")
        return row(entry, "", "dangling")
    if file_fd is None and why in ("denied", "other"):
        # The walk did not get to see it (a limit, an error, a refusal the mode bits do not explain). That is
        # not the same as seeing that it is closed.
        finding("shared-tool-unverified", tool, f"the shared {tool} {_WHY_TEXT[why]}, so it was not checked",
                cls=UNVERIFIED, needs="agent")
        return row(entry, "", "unchecked")
    usable = False
    if file_fd is not None:
        try:
            usable = _all_may(os.fstat(file_fd).st_mode, 0o5)
        except OSError:
            usable = False
        finally:
            _close(file_fd)
    if not usable:
        finding("shared-tool-broken", tool,
                f"the shared {tool} is {_WHY_TEXT['rejected']}" if why == "rejected"
                else f"the shared {tool} is not a file every account can reach and run",
                key=f"shared-tool:{tool}:broken")
        return row(entry, "", "unusable")
    if steer:
        release = ctx["shared_release"]
        in_release = bool(release["present"]) and _under(real, [release["real"]])
        pin_error = bool(ctx["steer_pin_error"])
        want = ctx["steer_pin"] or ("" if pin_error else ctx["install_commit"])
        # A shared steer outside the release says what it is through its own marker or checkout, and only where
        # every account could read that.
        commit = release["commit"] if in_release else install_commit(Path(real).parent, ctx["access_all"])
        shown[real] = commit
        out = _steer_row(real, commit, want, "steer_pin" if ctx["steer_pin"] else ("this install" if want else ""),
                         shared=True, pin_error=pin_error)
        if in_release:
            return out  # judged once, as the shared release
        have, want = out["version"], out["pin"]
    else:
        out = row(real, passive_version(real, ctx["access_all"]))  # a version every account could read, or none
        shown[real] = out["version"]
        have, want = out["version"], pin
    if out["status"] == "drift":
        finding("tool-drift", tool, f"the shared {tool} {have} is not the reviewed pin {want}", key=f"tool:{real}:{want}")
    elif out["status"] == "unknown":
        finding("tool-unverified", tool, f"the shared {tool} is pinned at {want} but its installed version could not be read",
                cls=UNVERIFIED, needs="agent", key=f"tool:{real}:{want}:unknown")
    return out


def _steer_tool(account: Dict[str, Any], real: str, ctx: Dict[str, Any], *, resolved: bool = True) -> Dict[str, Any]:
    env = ctx["env"]
    shared_release = ctx["shared_release"]
    pin_error = bool(ctx["steer_pin_error"])
    if not account["self"]:
        # Another account's `steer` is the shared release: that is the only copy this user can read for it.
        if not shared_release["present"]:
            return _tool_row("steer", "", "", "", "", shared=True)
        pin = ctx["steer_pin"] or ("" if pin_error else ctx["install_commit"])
        return _steer_row(shared_release["path"], shared_release["commit"], pin,
                          "steer_pin" if ctx["steer_pin"] else ("this install" if pin else ""), shared=True,
                          pin_error=pin_error)
    root = Path(real).parent if real else env.paths.repo_dir
    same = bool(real) and root.resolve() == env.paths.repo_dir.resolve()
    in_release = bool(real) and shared_release["present"] and _under(real, [shared_release["real"]])
    # The shared tool directory's own `steer`, reached some other way, is still that shared binary.
    same_bin = bool(real) and resolved and real in ctx["shared_bins"]
    shared = in_release or same_bin
    if in_release:
        commit = shared_release["commit"]  # the one validated read of the release; its tree is not read again here
    elif same_bin:
        commit = ctx["shared_bins"][real]  # what the shared row shows for this file, and nothing else
    elif same or not real:
        commit = ctx["install_commit"]
    elif not resolved:
        commit = ""  # PATH named something the walk could not arrive at: nothing near it is read
    else:
        commit = install_commit(root, account["access"])
    pin = ctx["steer_pin"] or (ctx["install_commit"] if not same and real and not pin_error else "")
    source = "steer_pin" if ctx["steer_pin"] else ("this install" if pin else "")
    return _steer_row(real or str(env.paths.repo_dir / "steer"), commit, pin, source, shared=shared, pin_error=pin_error)


# ---- Shared release ----


def verify_release(root: Path) -> Dict[str, Any]:
    """The one verification of the shared release at root. Every view of the release reads this result.

    It holds what the release is (its commit, its skills and their hashes, whether its content matches its
    marker) and who can use it (reachable, closed, links). Nothing else reads the release's tree: the report's
    release section, the steer rows, the comparison with this install and, when the install answering is that
    same release, this install's own commit and skills all come from here. Keys that start with ``_`` are for
    those readers and are left out of the report.
    """
    import steer_setup

    out: Dict[str, Any] = {"present": False, "path": str(root), "real": "", "commit": "", "intact": None,
                           "matches_install": None, "published_at": None, "stale_hours": None,
                           "stale_skills": [], "unverified_skills": [], "missing_skills": [], "skills": [],
                           "skills_read": None,
                           "reachable": None, "readable": None, "closed": [], "links": [], "access_cut": False,
                           "dangling": False, "_skill_hashes": {}, "_published": None}
    # Only a path that is really not there means "no shared release here". A folder on the way that will not let
    # this account through (EACCES, EPERM) says nothing about what is behind it, so that is never read as absence.
    try:
        os.lstat(root)
    except (FileNotFoundError, NotADirectoryError):
        return out
    except OSError:
        pass
    out["present"] = True
    # The release is for every account, so it is walked as another account would walk it: each folder and link
    # hop from the top down to the release must be open to all, not just readable from here. Then every folder
    # and file in it is checked the same way, on its own: a file can hash correctly from here and still be closed
    # to the accounts the release is for.
    public_fd, _real, why = _walk_open(root, public=True, kind="dir", listed=True)
    root_public = public_fd is not None
    if public_fd is not None:
        _close(public_fd)
    else:
        out["dangling"] = why == "missing"  # the path is there (lstat saw it) and what it links to is not
    # Seen to be closed is one thing (a mode, a link that leads nowhere, not a folder). A walk that stopped at a
    # limit or an error did not see: then whether every account can reach the release is not known, which is
    # never reported as closed.
    root_unknown = not root_public and why in ("denied", "other")
    # The release's own folder is found by the same walk, with this account's access. Its real path is the
    # boundary every later walk enforces: no link below it is followed.
    own_fd, real, own_why = _walk_open(root, public=False, kind="dir", listed=True)
    out["real"] = real if own_fd is not None else os.path.realpath(root)
    out["readable"] = own_fd is not None
    if own_fd is None:
        if own_why == "other":
            out["access_cut"] = True  # not walked at all: nothing is known about it, closed included
            return out
        out["closed"], out["reachable"] = ["."], False
        return out  # nothing in it can be read from here either: it is reported once, as broken
    try:
        # Who may use each entry is read from its mode bits, so it is walked with this account's access, into
        # folders that are closed to others too: a closed folder is reported, and what is in it is still looked
        # at. Only a folder that would not open, or a walk that hit its limit, leaves part of the tree unseen.
        closed, out["links"], out["access_cut"] = _release_access(own_fd)
        # The marker is the plain file of that name in the release itself. A link there is not read, wherever it
        # leads. It counts only when every account could read it: one commit, the same in every view, for a
        # release that exists to be run by all of them.
        out["commit"] = _commit_in(own_fd, "VERSION") if root_public else ""
        # Its skills are listed and hashed from this same descriptor, one step at a time and never through a
        # link, so a linked skill folder (reported as broken) is not entered, listed or compared. A skill is
        # hashed only where every account could read all of it: the comparison is about what they all run.
        out["_skill_hashes"], out["skills_read"] = _release_skills(own_fd, root_public)
    finally:
        _close(own_fd)
    # False as soon as one known path is closed. True only when every path was looked at: a walk that stopped at
    # its limit, or could not open a folder, with nothing closed so far is not evidence either way (None).
    out["access_cut"] = out["access_cut"] or root_unknown
    out["closed"] = ([] if root_public or root_unknown else ["."]) + closed
    out["reachable"] = False if out["closed"] else (None if out["access_cut"] else True)
    # One inventory of names, whatever could be hashed: a skill whose hash was not finished is still a skill of
    # this release, with nothing to compare.
    out["skills"] = sorted(out["_skill_hashes"])
    marker = steer_setup._read_marker(root / "CONTENT-SHA256")
    # The hash passes over links, so a release with a link in it is not one whose content was all hashed. And a
    # walk that did not see the whole tree cannot say there is no link in it: then intact is not known (None),
    # and the tree is not walked a second time to hash it. The bounded walk above is the only one a release that
    # is too large to check ever gets.
    if not marker or out["links"]:
        out["intact"] = False
    elif out["access_cut"]:
        out["intact"] = None
    else:
        out["intact"] = steer_setup.shared_release_content_sha256(root) == marker
    try:
        out["_published"] = os.stat(root).st_mtime
        out["published_at"] = _iso(out["_published"])
    except OSError:
        pass
    return out


def is_release(repo_dir: Path, release: Dict[str, Any]) -> bool:
    """Whether the install at repo_dir is the verified shared release itself (the same folder, however it is named)."""
    if not release["present"] or not release["real"]:
        return False
    if os.path.realpath(repo_dir) == release["real"]:
        return True
    try:
        return os.path.samestat(os.stat(repo_dir), os.stat(release["real"]))
    except OSError:
        return False


def compare_release(release: Dict[str, Any], ctx: Dict[str, Any]) -> None:
    """Fill in how the verified release stands against this install: stale skills, matches_install, stale_hours."""
    reference = ctx["reference_skills"]
    hashes = release["_skill_hashes"]
    # Stale is two hashes that were both taken and differ. A skill with no hash on either side (over the size
    # limit, closed to some account, not read) was not compared: that is its own list, and never "differs".
    # Both inventories count. When this Steer's own skills were all read, a release skill that is not one of
    # them is simply not compared. When they were not (the folder would not open, the listing was cut, one
    # could not be hashed), a release skill with nothing to compare against may be one of the unread ones: it
    # was not compared, and that is said.
    whole = bool(ctx["reference_complete"])
    # First the release's own side, over its whole inventory: every skill it holds needs a full hash, whether or
    # not this Steer ships one of that name. A release skill that could not be hashed in full was not verified,
    # and being absent from this Steer does not make it so.
    unhashed = {name for name in release["skills"] if not hashes[name]}
    # Then the pairs that were measured on both sides.
    compared = [name for name in release["skills"] if name in ctx["reference_names"] or not whole]
    release["stale_skills"] = [name for name in compared
                               if hashes[name] and reference.get(name) and hashes[name] != reference[name]]
    unpaired = {name for name in compared if not (hashes[name] and reference.get(name))}
    release["unverified_skills"] = [name for name in release["skills"] if name in unhashed or name in unpaired]
    target = ctx["steer_pin"] or ("" if ctx["steer_pin_error"] else ctx["install_commit"])
    known = bool(release["commit"] and target)
    if (known and release["commit"] != target) or release["stale_skills"]:
        release["matches_install"] = False  # something was measured and is different
    elif known and not release["unverified_skills"] and release["skills_read"] and whole:
        # Equal needs both sides read in full: the release's skill list and this Steer's own.
        release["matches_install"] = True
    # Otherwise it stays None: a commit that was not read, or a skill that was not hashed, proves neither.
    if release["matches_install"] is False:
        times = [t for t in (release["_published"], ctx["install_updated_at"]) if t is not None]
        if times:
            release["stale_hours"] = round(max(0.0, ctx["now"] - max(times)) / 3600, 1)


def _commit_in(dir_fd: int, name: str) -> str:
    """The 40-hex commit in the plain file ``name`` inside dir_fd, or ''.

    A link there is never followed, and a file that its owner, its group or everyone else may not read gives
    nothing: the answer is for every account, so it has to be one every account could read.
    """
    try:
        fd = os.open(name, _O_FILE, dir_fd=dir_fd)
    except OSError:
        return ""
    try:
        data = _read_fd(fd, 256) if _all_may(os.fstat(fd).st_mode, 0o4) else None
    except OSError:
        data = None
    finally:
        _close(fd)
    value = (data or b"").decode("ascii", "replace").strip().lower()
    return value if _COMMIT_RE.fullmatch(value) else ""


def _release_skills(root_fd: int, public: bool = True) -> Tuple[Dict[str, Optional[str]], bool]:
    """(skill name -> content hash, whether the listing is whole) for the skills of the release open at root_fd.

    Everything is reached from root_fd by descriptor, one name at a time, without following a link. ``skills``
    itself, a skill folder or a ``SKILL.md`` that is a link is not a skill of this release: it is not entered,
    listed or hashed, and the access walk reports it as broken. A hash is None when the skill could not be hashed
    in full (see scan_tree). None is not a hash that differs: such a skill was not compared with anything.

    The names are an inventory, taken with this account's access. The hash of a skill is taken only where every
    account could read the whole of it: ``public`` says whether they can reach the release folder at all, and
    below it ``skills``, the skill's folder and everything in that must be open to all. A hash from a copy only
    this account can read is not a statement about the release the others run.
    """
    out: Dict[str, Optional[str]] = {}
    try:
        top = os.stat("skills", dir_fd=root_fd, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return out, False  # a release without skills was not compared with anything
    except OSError:
        return out, False
    if not stat.S_ISDIR(top.st_mode):
        return out, False
    public = public and _all_may(top.st_mode, 0o5)
    skills_fd = _open_below(root_fd, ("skills",), public=False)
    if skills_fd is None:
        return out, False
    try:
        try:
            names, cut = _list_dir(skills_fd, MAX_DIR_ENTRIES)
        except OSError:
            return out, False
        complete = not cut
        for name in names:
            try:
                entry = os.stat(name, dir_fd=skills_fd, follow_symlinks=False)
                if stat.S_ISLNK(entry.st_mode):
                    complete = False  # never followed, so whether a skill is behind it was not looked at
                    continue
                if not stat.S_ISDIR(entry.st_mode):
                    continue  # a file beside the skills: seen, and not a skill
            except OSError:
                complete = False
                continue
            fd = _open_below(skills_fd, (name,), public=False)
            if fd is None:
                complete = False  # closed to this account is not the same as not a skill
                continue
            try:
                try:
                    mode = os.stat("SKILL.md", dir_fd=fd, follow_symlinks=False).st_mode
                except FileNotFoundError:
                    continue  # really no SKILL.md: not a skill
                except OSError:
                    complete = False
                    continue
                if stat.S_ISLNK(mode):
                    complete = False  # a link where the SKILL.md should be: not read, so not known to be no skill
                elif stat.S_ISREG(mode):
                    out[name] = (scan_tree(fd, public=True, budget={"bytes": MAX_ACCOUNT_BYTES})["digest"]
                                 if public and _all_may(entry.st_mode, 0o5) else None)
            finally:
                _close(fd)
        return out, complete
    finally:
        _close(skills_fd)


def _release_access(root_fd: int) -> Tuple[List[str], List[str], bool]:
    """(paths in a shared release some account could not use, entries that are not plain, whether the walk was cut).

    This is separate from the content hash. Every folder must let its owner, its group and everyone else enter
    and list it, and every file must be readable by all three; a file that anyone may run must be runnable by all
    three. A link, or anything else that is neither a plain file nor a folder, is named and never followed: the
    content hash passes over it, so whatever it leads to was checked by nobody. (The link that names the release
    itself, such as ``current``, is above this walk and is resolved hop by hop before it.)

    Every entry within the limit is judged, including the ones read from a folder that held more than the limit
    left room for. Cut means some entries or folders were not looked at, so an empty result proves nothing.
    """
    closed: List[str] = []
    not_plain: List[str] = []
    left = MAX_RELEASE_ENTRIES
    cut = False
    pending: List[Tuple[str, ...]] = [()]
    while pending:
        if left <= 0:
            cut = True  # folders still waiting were never opened
            break
        rel = pending.pop()
        dir_fd = _open_below(root_fd, rel, public=False)
        if dir_fd is None:
            closed.append("/".join(rel) or ".")
            cut = True  # a folder that would not open: what is in it was not looked at
            continue
        try:
            try:
                names, more = _list_dir(dir_fd, left)
            except OSError:
                closed.append("/".join(rel) or ".")
                cut = True
                continue
            left -= len(names)
            cut = cut or more
            for name in names:
                here = rel + (name,)
                try:
                    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                except OSError:
                    closed.append("/".join(here))
                    cut = True
                    continue
                if stat.S_ISDIR(st.st_mode):
                    if not _all_may(st.st_mode, 0o5):
                        closed.append("/".join(here))  # closed to others, and still looked into from here
                    if len(here) > MAX_RELEASE_DEPTH:
                        cut = True  # deeper than is walked: what is below it was not looked at
                    else:
                        pending.append(here)
                elif stat.S_ISREG(st.st_mode):
                    runs = bool(st.st_mode & 0o111)
                    if not _all_may(st.st_mode, 0o5 if runs else 0o4):
                        closed.append("/".join(here))
                else:
                    not_plain.append("/".join(here))
        finally:
            _close(dir_fd)
    return sorted(set(closed)), sorted(not_plain), cut


# ---- Skills ----


def reference_skills(repo_dir: Path, access: Access = OWN) -> Tuple[Dict[str, str], List[str], bool]:
    """(name -> tree sha256 of each skill this Steer ships, every skill name found, whether all of it was read).

    For an install that is not the shared release. (When it is, the verified release inventory is the reference
    and this is not called.) The names are the inventory; a skill that could not be hashed stays in the names,
    has no hash to compare with, and makes the result incomplete. Everything is walked under access, so nothing
    is read through a link inside the shared release.
    """
    out: Dict[str, str] = {}
    names, complete = _skill_names(repo_dir / "skills", access)
    for name in names:
        digest = tree_sha256(repo_dir / "skills" / name, access)
        if digest:
            out[name] = digest
        else:
            complete = False  # a skill that cannot be hashed would otherwise drop out of every comparison
    return out, sorted(names), complete


def read_receipt(skill_real: Path, access: Access = OWN) -> Tuple[str, Dict[str, Any]]:
    """('none'|'invalid'|'ok', receipt) for the copy at skill_real: ``<skills dir>/.steer-receipts/<name>.json``."""
    fd, _real, _why = _open_path(skill_real.parent / RECEIPT_DIRNAME / f"{skill_real.name}.json", access, directory=False)
    if fd is None:
        return "none", {}
    try:
        data = _read_fd(fd, 16 * 1024)
    finally:
        _close(fd)
    if data is None:
        return "none", {}
    try:
        doc = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return "invalid", {}
    ok = (isinstance(doc, dict) and doc.get("schema") == RECEIPT_SCHEMA and doc.get("skill") == skill_real.name
          and isinstance(doc.get("tree_sha256"), str) and _SHA256_RE.fullmatch(doc["tree_sha256"]))
    return ("ok", doc) if ok else ("invalid", {})


def _scan_text(data: Optional[bytes]) -> Dict[str, Any]:
    if data is None:
        return {"readable": False, "versions": [], "home_paths": []}
    versions: List[Dict[str, Any]] = []
    homes: List[int] = []
    for lineno, line in enumerate(data.decode("utf-8", "replace").splitlines(), start=1):
        for match in _VERSION_TOKEN_RE.finditer(line):
            if len(versions) < 20:
                versions.append({"line": lineno, "version": match.group(1)})
        if _HOME_PATH_RE.search(line) and len(homes) < 20:
            homes.append(lineno)
    return {"readable": True, "versions": versions, "home_paths": homes}


def scan_statements(skill_md: Path) -> Dict[str, Any]:
    """Version numbers and absolute home paths a SKILL.md states (line numbers and the version token only)."""
    return _scan_text(_read_bounded(skill_md, MAX_SKILL_MD_BYTES))


def collect_skills(account: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    home: Path = account["home"]
    access: Access = account["access"]
    label = "" if account["self"] else account["account"]
    cfg = ctx["settings"]
    reference: Dict[str, str] = ctx["reference_skills"]
    shared_roots = ctx["shared_skill_roots"]
    retired = set(cfg["retired_skills"])
    budget = {"files": MAX_ACCOUNT_SKILL_FILES, "bytes": MAX_ACCOUNT_BYTES}
    dirs: List[Dict[str, Any]] = []
    skills: Dict[str, Dict[str, Any]] = {}  # real path -> record (one per real folder, however many dirs reach it)
    statements: Dict[str, Dict[str, Any]] = {}
    findings: List[Dict[str, Any]] = []
    incomplete: List[Dict[str, str]] = []

    def finding(kind: str, subject: str, detail: str, *, needs: str = "agent", key: str = "", cls: str = DRIFT) -> None:
        findings.append({"kind": kind, "subject": subject, "detail": detail, "needs": needs, "class": cls,
                         "key": key or f"{account['account']}:{kind}:{subject}"})

    def skipped(where: str, why: str) -> None:
        if not any(item["path"] == where for item in incomplete):
            incomplete.append({"path": where, "why": why})

    for rel in cfg["skill_dirs"]:
        root = home / rel
        shown = _show(root, home, label)
        dir_fd, real_root, why = _open_path(root, access, directory=True)
        if dir_fd is None:
            if why == "missing":
                dirs.append({"dir": shown, "present": False})
            else:
                dirs.append({"dir": shown, "present": True, "readable": False})
                skipped(shown, _WHY_TEXT[why])
            continue
        try:
            try:
                names, cut = _list_dir(dir_fd, MAX_DIR_ENTRIES)
            except OSError:
                dirs.append({"dir": shown, "present": True, "readable": False})
                skipped(shown, _WHY_TEXT["other"])
                continue
            if cut:
                skipped(shown, f"holds more than {MAX_DIR_ENTRIES} entries; the rest were not read")
            count = 0
            for name in names:
                if name == RECEIPT_DIRNAME:
                    continue
                where = f"{shown}/{name}"
                if _BACKUP_RE.search(name):
                    finding("skill-backup", where, "backup file or folder in a skill directory")
                    continue
                if name.startswith("."):
                    continue
                entry_fd, real, why = _open_path(f"{real_root}/{name}", access, directory=True)
                if entry_fd is None:
                    # A plain file beside the skills is not a skill. Anything else that would not open (a link
                    # that leads nowhere, a folder this read may not enter) is a skill that was not checked.
                    try:
                        plain = stat.S_ISREG(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
                    except OSError:
                        plain = False
                    if not plain:
                        skipped(where, "a link that leads nowhere" if why == "missing" else _WHY_TEXT[why])
                    continue
                try:
                    md_fd, md_real, why = _open_path(f"{real}/SKILL.md", access, directory=False)
                    if md_fd is None:
                        if why != "missing":  # no SKILL.md at all means this folder is not a skill
                            skipped(f"{where}/SKILL.md", _WHY_TEXT[why])
                        continue
                    try:
                        count += 1
                        if name in retired:
                            finding("skill-retired", where, "retired skill is still installed")
                        if md_real not in statements:
                            if budget["files"] <= 0 or budget["bytes"] <= 0:
                                skipped(f"{shown} (SKILL.md contents)", "read stopped at this account's size limit")
                            else:
                                data = _read_fd(md_fd, MAX_SKILL_MD_BYTES)
                                budget["files"] -= 1
                                budget["bytes"] -= len(data or b"")
                                if data is None:
                                    # Nothing was read, so nothing may be said about what it states.
                                    skipped(f"{where}/SKILL.md", f"larger than {MAX_SKILL_MD_BYTES // 1024} KiB or not a "
                                                                 "plain file, so its contents were not read")
                                else:
                                    statements[md_real] = {"skill": name, "path": f"{where}/SKILL.md", **_scan_text(data)}
                    finally:
                        _close(md_fd)
                    if name not in reference:
                        continue
                    record = skills.get(real)
                    if record is not None:
                        record["via"].append(shown)
                        continue
                    try:
                        is_link = stat.S_ISLNK(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
                    except OSError:
                        is_link = False
                    managed = _under(real, shared_roots)
                    scan = scan_tree(entry_fd, public=access.needs_public(real), budget=budget)
                    digest = scan["digest"]
                    if digest is None:
                        state = "unverified" if scan["why"] in ("cut", "private") else "unreadable"
                    else:
                        state = "current" if digest == reference[name] else "stale"
                    record = {"skill": name, "path": _show(real, home, label), "via": [shown], "state": state,
                              "why": scan["why"], "sha256": (digest or "")[:12], "want": reference[name][:12],
                              "provenance": "shared-release" if managed else ("link" if is_link else "copy"),
                              "receipt": "managed" if managed else "none"}
                    if not managed:
                        receipt_state, receipt = read_receipt(Path(real), access)
                        if receipt_state == "ok":
                            record["receipt"] = "ok" if receipt["tree_sha256"] == digest else "modified"
                        else:
                            record["receipt"] = receipt_state
                        for rel_name in scan["backups"][:20]:
                            finding("skill-backup", f"{record['path']}/{rel_name}", "backup file or folder inside a skill")
                    skills[real] = record
                finally:
                    _close(entry_fd)
            dirs.append({"dir": shown, "present": True, "readable": True, "skills": count, **({"cut": True} if cut else {})})
        finally:
            _close(dir_fd)

    for record in skills.values():
        name, where = record["skill"], record["path"]
        if record["state"] == "stale":
            finding("skill-stale", where, f"{name} {record['sha256']} differs from this Steer's {record['want']}",
                    needs="sudo" if record["provenance"] == "shared-release" else "agent",
                    key=f"shared-skill:{name}" if record["provenance"] == "shared-release" else "")
        elif record["state"] == "unreadable":
            finding("skill-unreadable", where, f"{name} could not be hashed (unreadable, oversized or holds links)")
        elif record["state"] == "unverified":
            finding("skill-unverified", where, f"{name} was not checked: part of it is {_WHY_TEXT[record['why']]}",
                    cls=UNVERIFIED)
            continue  # nothing was compared, so there is nothing to say about its receipt
        if record["receipt"] in ("none", "invalid") and record["provenance"] == "copy":
            finding("skill-unreceipted", where, f"{name} is a copy with no valid receipt")
        elif record["receipt"] == "modified":
            finding("skill-modified", where, f"{name} changed since its receipt was written")
    for item in statements.values():
        if item["versions"]:
            first = item["versions"][0]
            finding("skill-states-version", item["path"],
                    f"states version {first['version']} at line {first['line']} ({len(item['versions'])} in all)")
        if item["home_paths"]:
            finding("skill-states-home-path", item["path"],
                    f"states an absolute home path at line {item['home_paths'][0]} ({len(item['home_paths'])} in all)")
    for item in incomplete[:MAX_INCOMPLETE]:
        finding("scan-incomplete", item["path"], f"not checked: {item['why']}", cls=UNVERIFIED)
    if len(incomplete) > MAX_INCOMPLETE:
        finding("scan-incomplete", f"{len(incomplete) - MAX_INCOMPLETE} more paths", "not checked", cls=UNVERIFIED)
    return {"dirs": dirs, "skills": sorted(skills.values(), key=lambda r: (r["skill"], r["path"])),
            "skill_files_scanned": len(statements), "findings": findings, "incomplete": incomplete}


# ---- Collect ----


def list_accounts(cfg: Dict[str, Any], env: Any, *, all_accounts: bool) -> List[Dict[str, Any]]:
    """This user, plus (all_accounts) each non-system workspace's ``<id>-agent`` account that exists here. A
    single-user install runs every workspace in this account, so it has no other account to read."""
    me = _username(env.uid)
    out = [{"account": me, "self": True, "home": env.paths.home}]
    if not all_accounts or ((cfg or {}).get("runtime") or {}).get("single_user"):
        return out
    for ws in cfg.get("workspaces") or []:
        if ws.get("kind") == "system" or ws["id"] == cfg.get("local_owner"):
            continue
        name = f"{ws['id']}-agent"
        home = _account_home(name)
        if name != me and home is not None:
            out.append({"account": name, "self": False, "home": home, "workspace": ws["id"]})
    return out


def all_findings(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    return ([f for a in report["accounts"] for f in a["findings"]]
            + list(report.get("pin_findings") or []) + list(report.get("shared_findings") or []))


def collect(cfg: Dict[str, Any], env: Any, *, all_accounts: bool = False, now: Optional[float] = None) -> Dict[str, Any]:
    """The full read-only report. Never raises for a missing or unreadable path: that is itself a result."""
    now = time.time() if now is None else float(now)
    cfg_settings = settings(cfg)
    home = env.paths.home
    ctx: Dict[str, Any] = {"env": env, "settings": cfg_settings, "now": now}
    # The shared release is verified first and once. Everything below reads this result, never the release's tree.
    release_root = env.shared_release_dir
    shared_release = ctx["shared_release"] = verify_release(release_root)
    # The release's real folder is a boundary for every later open, for this account and for the others: the walk
    # that opens a path refuses to follow any link that sits below it. That is decided at the link, as the path
    # is walked, and does not depend on which links the verification happened to list.
    boundary = shared_release["real"] if shared_release["present"] else ""
    own = ctx["access_own"] = Access(False, boundary)
    ctx["access_all"] = Access(True, boundary)
    if is_release(env.paths.repo_dir, shared_release):
        # The Steer answering IS the shared release. Its skills and commit are the verified inventory, not a
        # second reading of the same folder that would follow the links the first one refused, and not what a
        # git checkout around it says. The names shown are that inventory's names, whether or not each could be
        # hashed; whether every hash is there is kept apart.
        hashes = shared_release["_skill_hashes"]
        ctx["reference_names"] = sorted(hashes)
        ctx["reference_skills"] = {name: digest for name, digest in hashes.items() if digest}
        ctx["reference_complete"] = (bool(shared_release["skills_read"]) and all(hashes.values())
                                     and not shared_release["access_cut"]
                                     and not any(rel == "skills" or rel.startswith("skills/") for rel in shared_release["links"]))
        ctx["install_commit"] = shared_release["commit"]
        ctx["install_updated_at"] = shared_release["_published"]
    else:
        ctx["reference_skills"], ctx["reference_names"], ctx["reference_complete"] = reference_skills(env.paths.repo_dir, own)
        ctx["install_commit"] = install_commit(env.paths.repo_dir, own)
        ctx["install_updated_at"] = _install_updated_at(env.paths.repo_dir, own)
    pins_report: List[Dict[str, Any]] = []
    pin_findings: List[Dict[str, Any]] = []

    def pin_problem(scope: str, shown: str, error: str) -> None:
        # A pin file that is configured and cannot be used is not the same as none configured: nothing it would
        # have pinned can be called current.
        pin_findings.append({"kind": "pins-unverified", "subject": shown, "needs": "agent", "class": UNVERIFIED,
                             "detail": f"the configured {scope} pin file is {error}; what it pins was not checked",
                             "key": f"pins:{scope}"})

    for scope in ("operator", "shared"):
        raw = cfg_settings.get(f"{scope}_pins")
        shown = _show(_expand(raw, home), home) if raw else ""
        pins, unusable, error = read_pins(_expand(raw, home), own) if raw else ({}, [], "not configured")
        ctx[f"{scope}_pins"] = pins
        ctx[f"{scope}_pins_unusable"] = unusable
        ctx[f"{scope}_pins_error"] = error if raw else ""
        # An entry for a tracked tool that gives no version is a pin that cannot be used, not a tool with no pin.
        tracked = [(tool, _pin_for(tool, pins, cfg_settings["pin_names"], unusable)[1]) for tool in TOOL_NAMES]
        tracked = [(tool, name) for tool, name in tracked if name]
        pins_report.append({"scope": scope, "path": shown, "tools": len(pins), "error": error,
                            "unusable": [name for _tool, name in tracked]})
        if raw and error:
            pin_problem(scope, shown, error)
        for tool, name in tracked:
            pin_findings.append({"kind": "pin-unusable", "subject": f"{shown}: {name}", "needs": "agent",
                                 "class": UNVERIFIED, "key": f"pins:{scope}:{name}",
                                 "detail": f"{name} is listed in the {scope} pin file with no version to compare, "
                                           f"so {tool} was not checked against it"})
    raw_block = ((cfg or {}).get("runtime") or {}).get("agent_currency")
    ctx["shared_pins_configured"] = bool(cfg_settings.get("shared_pins"))
    ctx["shared_bin_explicit"] = isinstance(raw_block, dict) and bool(raw_block.get("shared_bin_dir"))
    raw = cfg_settings.get("steer_pin")
    ctx["steer_pin"], steer_error = read_commit(_expand(raw, home), own) if raw else ("", "not configured")
    ctx["steer_pin_error"] = steer_error if raw else ""
    shown = _show(_expand(raw, home), home) if raw else ""
    pins_report.append({"scope": "steer", "path": shown, "tools": 1 if ctx["steer_pin"] else 0, "error": steer_error})
    if raw and steer_error:
        pin_problem("Steer", shown, steer_error)
    compare_release(shared_release, ctx)
    bin_dir = cfg_settings.get("shared_bin_dir") or ""
    ctx["shared_tool_roots"] = [os.path.realpath(str(Path(bin_dir).parent))] if bin_dir else []
    # Present means "not shown to be absent": a release behind a folder this account may not enter still counts.
    ctx["shared_skill_roots"] = (sorted({str(release_root.parent), os.path.realpath(release_root.parent)})
                                 if shared_release["present"] else [])
    # The shared tools are read once, from their own directory, whatever any account's PATH finds first.
    shared_tools, shared_tool_findings = collect_shared_tools(ctx)
    ctx["shared_tools"] = shared_tools
    counted_once = {tool["path"] for tool in shared_tools["tools"] if tool["path"]}
    for tool in shared_tools["tools"]:
        tool["path"] = _show(tool["path"], home) if tool["path"] else ""

    accounts: List[Dict[str, Any]] = []
    for account in list_accounts(cfg, env, all_accounts=all_accounts):
        account["access"] = ctx["access_own"] if account["self"] else ctx["access_all"]
        row: Dict[str, Any] = {"account": account["account"], "self": account["self"],
                               "home": "~" if account["self"] else f"~{account['account']}"}
        tools = collect_tools(account, ctx)
        # A shared binary is one finding for everybody (above), not one per account that happens to run it.
        once = [not account["self"] or (tool["shared"] and tool["path"] in counted_once) for tool in tools]
        for tool in tools:
            tool["path"] = _show(tool["path"], home) if tool["path"] else ""
        row["tools"] = tools
        row["tools_resolution"] = "PATH" if account["self"] else "shared tool dir (its PATH is not readable from here)"
        findings: List[Dict[str, Any]] = []
        for tool, shared_once in zip(tools, once):
            if tool["status"] == "rejected":
                findings.append({"kind": "tool-unverified", "subject": tool["tool"], "needs": "agent", "class": UNVERIFIED,
                                 "detail": f"{tool['tool']} on PATH is {_WHY_TEXT['rejected']}, so it was not read",
                                 "key": f"tool:{tool['path']}:rejected"})
                continue
            if tool["status"] == "unchecked" and account["self"]:
                findings.append({"kind": "tool-unverified", "subject": tool["tool"], "needs": "agent", "class": UNVERIFIED,
                                 "detail": f"{tool['tool']} on PATH is not something this account could walk to, "
                                           "so it was not read",
                                 "key": f"tool:{tool['path']}:unchecked"})
                continue
            if tool["status"] not in ("drift", "missing", "unknown") or shared_once:
                continue
            if tool["tool"] == "steer" and tool["shared"]:
                continue  # reported once, as the shared release finding below
            needs = "sudo" if tool["shared"] or not account["self"] else "agent"
            if tool["status"] == "unknown":
                findings.append({"kind": "tool-unverified", "subject": tool["tool"], "needs": "agent", "class": UNVERIFIED,
                                 "detail": f"{tool['tool']} is pinned at {tool['pin']} but its installed version could not be read",
                                 "key": f"tool:{tool['path'] or tool['tool']}:{tool['pin']}:unknown"})
                continue
            detail = (f"{tool['tool']} {tool['version']} is not the reviewed pin {tool['pin']}" if tool["status"] == "drift"
                      else f"{tool['tool']} is pinned at {tool['pin']} but not installed")
            findings.append({"kind": f"tool-{tool['status']}", "subject": tool["tool"], "detail": detail,
                             "needs": needs, "class": DRIFT, "key": f"tool:{tool['path'] or tool['tool']}:{tool['pin']}"})
        if account["self"]:
            readable = True
        else:
            home_fd, _real, _why = _open_path(account["home"], account["access"], directory=True, listed=False)
            readable = home_fd is not None
            if home_fd is not None:
                _close(home_fd)
        row["home_readable"] = bool(readable)
        if readable:
            skills = collect_skills(account, ctx)
            row.update(skill_dirs=skills["dirs"], skills=skills["skills"], skill_files_scanned=skills["skill_files_scanned"],
                       incomplete=skills["incomplete"])
            findings.extend(skills["findings"])
        else:
            row.update(skill_dirs=None, skills=None, skill_files_scanned=0, incomplete=[])
            findings.append({"kind": "account-unverified", "subject": row["home"], "needs": "agent", "class": UNVERIFIED,
                             "detail": "its home is not readable by every account, so its skills were not checked from here",
                             "key": f"{account['account']}:account-unverified"})
        row["findings"] = findings
        row["drift"] = len(findings)
        row["complete"] = not any(f["class"] == UNVERIFIED for f in findings)
        accounts.append(row)

    shared_findings: List[Dict[str, Any]] = list(shared_tool_findings)
    if not ctx["reference_complete"]:
        # Nothing can be called current against a reference that was not read in full.
        pin_findings.append({"kind": "install-unverified", "subject": _show(env.paths.repo_dir / "skills", home),
                             "needs": "agent", "class": UNVERIFIED, "key": "install:skills",
                             "detail": "this Steer's own skills could not all be read, so copies were not all compared"})
    if shared_release["present"]:
        if shared_release["reachable"] is False:
            closed = shared_release["closed"]
            if shared_release["dangling"]:
                detail = "its link leads nowhere"
            elif "." in closed:
                detail = ("not every account can reach it: the release folder, or a folder or link on the way to it, "
                          "is closed to its owner, its group or everyone else")
            else:
                shown = ", ".join(closed[:MAX_CLOSED_SHOWN]) + (f" and {len(closed) - MAX_CLOSED_SHOWN} more"
                                                                if len(closed) > MAX_CLOSED_SHOWN else "")
                detail = f"not every account can read all of it; closed to its owner, its group or everyone else: {shown}"
            shared_findings.append({"kind": "shared-release-broken", "subject": "shared release", "needs": "sudo",
                                    "class": DRIFT, "key": "shared-release:reach", "detail": detail})
        if shared_release["links"]:
            links = shared_release["links"]
            shown = ", ".join(links[:MAX_CLOSED_SHOWN]) + (f" and {len(links) - MAX_CLOSED_SHOWN} more"
                                                           if len(links) > MAX_CLOSED_SHOWN else "")
            shared_findings.append({"kind": "shared-release-broken", "subject": "shared release", "needs": "sudo",
                                    "class": DRIFT, "key": "shared-release:links",
                                    "detail": "it holds links or other entries that are not plain files or folders; "
                                              f"they are never followed and its content hash does not cover them: {shown}"})
        if shared_release["access_cut"]:
            shared_findings.append({"kind": "shared-release-unverified", "subject": "shared release", "needs": "agent",
                                    "class": UNVERIFIED, "key": "shared-release:access",
                                    "detail": "part of it, or the way to it, was not looked at (more entries than "
                                              "are checked, a folder that would not open, or a path that could "
                                              "not be walked), so it is not known to be readable by every "
                                              "account or free of links"})
    if shared_release["present"] and shared_release["readable"]:
        if shared_release["intact"] is False and not shared_release["links"]:  # a link is reported above, as broken
            shared_findings.append({"kind": "shared-release-unverified", "subject": "shared release", "needs": "sudo",
                                    "class": UNVERIFIED,
                                    "detail": "no valid CONTENT-SHA256 marker, or its files do not match it",
                                    "key": "shared-release:content"})
        if shared_release["skills_read"] is False:
            shared_findings.append({"kind": "shared-release-unverified", "subject": "shared release", "needs": "agent",
                                    "class": UNVERIFIED, "key": "shared-release:skills",
                                    "detail": "its skills could not be listed in full, so they were not compared"})
        want = (ctx["steer_pin"] or ("" if ctx["steer_pin_error"] else ctx["install_commit"]))[:12]
        have = shared_release["commit"][:12]
        if not (have and want):
            # Whatever else was found, the two commits were not compared. Said on its own, so that a skill that
            # differs is never worded as a version that differs.
            missing = ("its VERSION marker is not a plain file every account can read" if not have
                       else "there is no readable Steer commit or pin to compare it with")
            shared_findings.append({"kind": "shared-release-unverified", "subject": "shared release", "needs": "agent",
                                    "class": UNVERIFIED, "detail": f"not compared: {missing}",
                                    "key": "shared-release:commit"})
        if shared_release["unverified_skills"]:
            shared_findings.append({"kind": "shared-release-unverified", "subject": "shared release", "needs": "agent",
                                    "class": UNVERIFIED, "key": "shared-release:skill-hashes",
                                    "detail": "not compared: no full hash, on its side or this Steer's, for "
                                              + _join(shared_release["unverified_skills"])})
        elif have and want and shared_release["matches_install"] is None and shared_release["skills_read"]:
            # Nothing on the release's side is missing, and still it was not shown to be the same: this
            # Steer's own skills, the other side of the comparison, were not all read.
            shared_findings.append({"kind": "shared-release-unverified", "subject": "shared release", "needs": "agent",
                                    "class": UNVERIFIED, "key": "shared-release:reference",
                                    "detail": "not compared: this Steer's own skills could not all be read, so "
                                              "the release's were not shown to be the same"})
        if shared_release["matches_install"] is False:
            if not (have and want):
                parts = ["the shared release's skills are not this Steer's (its commit was not compared)"]
            elif have != want:
                parts = [f"shared release {have} is not this Steer's {want}"]
            else:  # same commit, different bytes: this Steer's skills were edited after that release was cut
                parts = [f"shared release {have} is the right commit, but its skills are not this Steer's"]
            if shared_release["stale_skills"]:
                parts.append("stale skills: " + ", ".join(shared_release["stale_skills"]))
            if shared_release["stale_hours"] is not None:
                parts.append(f"for {shared_release['stale_hours']:g} h")
            shared_findings.append({"kind": "shared-release-stale", "subject": "shared release", "needs": "sudo",
                                    "class": DRIFT, "detail": "; ".join(parts), "key": "shared-release:version"})
    shared_view = {k: v for k, v in shared_release.items() if k != "real" and not k.startswith("_")}
    shared_view["path"] = _show(shared_view["path"], home)

    everything = [f for a in accounts for f in a["findings"]] + pin_findings + shared_findings
    unverified = sum(1 for f in everything if f["class"] == UNVERIFIED)
    return {
        "schema": SCHEMA,
        "generated_at": _iso(now),
        "all_accounts": bool(all_accounts),
        # False when anything asked for could not be read or proved. A report that is not complete is never clean.
        "complete": unverified == 0,
        "steer": {"commit": ctx["install_commit"], "path": _show(env.paths.repo_dir, home),
                  "skills": list(ctx["reference_names"])},
        "pins": pins_report,
        "pin_findings": pin_findings,
        "shared_release": shared_view,
        "shared_tools": shared_tools,
        "shared_findings": shared_findings,
        "accounts": accounts,
        "drift": _tally(everything, accounts),
    }


def _tally(findings: List[Dict[str, Any]], accounts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Counts for a list of findings. total counts drift and not verified alike; `unverified` is the second kind."""
    by_kind: Dict[str, int] = {}
    unique: Dict[str, Dict[str, Any]] = {}
    for item in findings:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
        unique.setdefault(item["key"], item)
    return {"total": len(findings), "unique": len(unique), "by_kind": dict(sorted(by_kind.items())),
            "needs_sudo": len({f["key"] for f in unique.values() if f["needs"] == "sudo"}),
            "unverified": sum(1 for f in findings if f["class"] == UNVERIFIED),
            "unique_unverified": sum(1 for f in unique.values() if f["class"] == UNVERIFIED),
            "unverified_accounts": sum(1 for a in accounts if not a.get("home_readable", True))}


def shared_view(report: Dict[str, Any]) -> Dict[str, Any]:
    """The part of a report that is about what every account shares: the shared release and the shared tools.

    What is private to the account that ran the check (its own copies, its own pin files) is left out, so a note
    written for other accounts never describes somebody else's home.
    """
    accounts = [{**a, "findings": [f for f in a["findings"] if f["needs"] == "sudo"]} for a in report["accounts"]]
    view = {**report, "accounts": accounts, "pin_findings": []}
    view["drift"] = _tally(all_findings(view), accounts)
    return view


# ---- Doctor phase ----


def _join(items: List[str], limit: int = 4) -> str:
    return "; ".join(items[:limit]) + (f"; and {len(items) - limit} more" if len(items) > limit else "")


def _release_fix(findings: List[Dict[str, Any]], *, local_reference: bool) -> str:
    """The fix shown on the shared-release row, taken from what was actually found.

    Republishing is a root step, so it is offered only when a finding needs one. A release that merely could not
    be compared (this Steer's own skills were not all read, a skill is over the size that is hashed, there is no
    commit to compare) is not repaired by publishing it again: the fix is then here, in this account.
    """
    if any(f["needs"] == "sudo" for f in findings):
        return "republish the shared release from this Steer version (a root step)"
    keys = {f["key"] for f in findings}
    steps: List[str] = []
    if "shared-release:reference" in keys or (local_reference and "shared-release:skill-hashes" in keys):
        steps.append("restore this Steer's own skills folder so all of it can be read")
    if keys & {"shared-release:access", "shared-release:skills"} or (
            "shared-release:skill-hashes" in keys and not local_reference):
        steps.append("look into what is named here (a skill or a release larger than what is read and hashed)")
    if "shared-release:commit" in keys:
        steps.append("check the VERSION marker or the Steer pin it is compared with")
    return "; ".join(steps or ["look into what is named here"]) + "; then run this again (none of it needs root)"


def checks_for(report: Dict[str, Any]) -> List[Dict[str, str]]:
    """Doctor rows (pass / warn / skip) summarising a report; the JSON carries the full detail."""
    rows: List[Dict[str, str]] = []

    def row(cid: str, status: str, detail: str, fix: str = "") -> None:
        item = {"id": cid, "status": status, "detail": detail}
        if fix and status == "warn":
            item["fix"] = fix
        rows.append(item)

    pins = [p for p in report["pins"] if p["error"] != "not configured"]
    if not pins:
        row("pins", "skip", "no reviewed pin files configured (runtime.agent_currency); tools are reported unpinned")
    for pin in pins:
        if pin["error"]:
            row(f"pins.{pin['scope']}", "warn", f"{pin['path']}: {pin['error']}; what it pins was not checked",
                "point runtime.agent_currency at a readable pin file, or remove the setting")
        elif pin["scope"] == "steer":
            row("pins.steer", "pass", f"{pin['path']}: a reviewed Steer commit")
        elif pin.get("unusable"):
            row(f"pins.{pin['scope']}", "warn",
                f"{pin['path']}: no version to compare for {', '.join(pin['unusable'])}; those tools were not checked",
                "give each listed tool a version in the pin file, or remove its entry")
        else:
            row(f"pins.{pin['scope']}", "pass", f"{pin['path']}: {pin['tools']} pinned tools")
    install_bad = [f["detail"] for f in report.get("pin_findings") or [] if f["kind"] == "install-unverified"]
    if install_bad:
        row("install", "warn", _join(install_bad), "restore this Steer's skills folder from its release")
    marks = {"unpinned": " (no pin)", "unverified": " (pin not usable)", "unknown": " (version not readable)",
             "dangling": " (link leads nowhere)", "unusable": " (not runnable by every account)",
             "rejected": " (through a link inside the shared release; not read)",
             "unchecked": " (not read)"}
    shared = report["shared_release"]
    if shared["present"]:
        found = [f for f in report["shared_findings"] if f["kind"].startswith("shared-release")]
        bad = [f["detail"] for f in found]
        row("shared-release", "warn" if bad else "pass",
            _join(bad) if bad else f"{shared['path']} is this Steer ({shared['commit'][:12]}), {len(shared['skills'])} skills",
            _release_fix(found, local_reference=bool(install_bad)))
    shared_tools = report.get("shared_tools") or {}
    tool_bad = [f["detail"] for f in report["shared_findings"] if not f["kind"].startswith("shared-release")]
    if shared_tools.get("present") or tool_bad:
        there = [t for t in shared_tools.get("tools") or [] if t["status"] != "absent"]
        row("shared-tools", "warn" if tool_bad else "pass",
            _join(tool_bad) if tool_bad else (
                ", ".join(f"{t['tool']} {t['version'] or '?'}{marks.get(t['status'], '')}" for t in there)
                or f"no agent CLIs in {shared_tools.get('dir')}"),
            "run the reviewed shared tool sync so the shared binaries match their pins (a root step), or update the pin")
    for account in report["accounts"]:
        name = account["account"]
        tools = account["tools"]
        off = [f["detail"] for f in account["findings"] if f["kind"].startswith("tool-")]
        seen = [t for t in tools if t["status"] != "absent" and (t["path"] or t["status"] != "unchecked")]
        summary = ", ".join(f"{t['tool']} {t['version'] or '?'}{marks.get(t['status'], '')}" for t in seen) or "no agent CLIs found"
        if not off:
            # A shared binary behind its pin is one finding for the release, not one per account; still say it
            # here. The same for one that is missing, broken or not read: the row never passes over it.
            off = [f"{t['tool']} {t['version'] or '?'} is not the reviewed pin {t['pin']} (shared, counted once)"
                   for t in tools if t["status"] == "drift"]
            off += [f"{t['tool']} is pinned at {t['pin']} but not installed (shared, counted once)"
                    for t in tools if t["status"] == "missing"]
            off += [f"{t['tool']}{marks[t['status']]} (shared, counted once)"
                    for t in tools if t["status"] in ("unknown", "dangling", "unusable")]
            unread = [t["tool"] for t in tools if t["status"] == "unchecked"]
            if unread:
                off.append("not checked, because the shared tool directory or the entry in it was not read as every "
                           "account reads it: " + ", ".join(unread))
        row(f"{name}.tools", "warn" if off else "pass", _join(off) if off else summary,
            "move the binary to its pin through the reviewed update, or update the pin")
        if not account["home_readable"]:
            row(f"{name}.skills", "warn", "not checked: its home is not readable by every account",
                "run this phase as that account to check its skills")
            continue
        skill_bad = [f"{f['subject']}: {f['detail']}" for f in account["findings"]
                     if f["kind"] in ("skill-stale", "skill-unreadable", "skill-unreceipted", "skill-modified",
                                      "skill-unverified", "scan-incomplete")]
        if install_bad and not skill_bad:
            # With no full set of this Steer's own skills to compare against, no copy was shown to match.
            skill_bad = ["not all compared: this Steer's own skills could not all be read"]
        current = sum(1 for s in account["skills"] if s["state"] == "current")
        row(f"{name}.skills", "warn" if skill_bad else "pass",
            _join(skill_bad) if skill_bad else f"{current} Steer skill copies match this Steer",
            "replace copies with the release's skills and a receipt; never edit a shipped skill in place")
        hygiene = [f"{f['subject']}: {f['detail']}" for f in account["findings"]
                   if f["kind"] in ("skill-backup", "skill-retired", "skill-states-version", "skill-states-home-path")]
        row(f"{name}.hygiene", "warn" if hygiene else "pass",
            _join(hygiene) if hygiene else f"{account['skill_files_scanned']} SKILL.md files: no backups, retired skills, versions or home paths",
            "remove backups and retired skills; keep versions and home paths out of SKILL.md")
    return rows


def run_doctor(args: Any, env: Any) -> Dict[str, Any]:
    """`steer doctor --phase agents [--all] [--json]`. Exit 0 clean, 1 drift or not verified (doctor_exit_code)."""
    import steer_config

    config_error = ""
    try:
        cfg = steer_config.load_steer_config(user_config_path=env.paths.config, profile_dir=env.paths.repo_dir)
    except (OSError, ValueError) as exc:
        cfg = steer_config.load_steer_config(use_starter_only=True)
        config_error = str(exc)[:160]
    report = collect(cfg, env, all_accounts=bool(getattr(args, "all", False)))
    checks = checks_for(report)
    if config_error:
        checks.insert(0, {"id": "config", "status": "warn", "detail": f"Steer config could not be read: {config_error}",
                          "fix": "fix the config, then rerun"})
    counts = {s: 0 for s in ("pass", "warn", "skip", "fail", "human")}
    for item in checks:
        counts[item["status"]] += 1
    unverified = report["drift"]["unverified"] + (1 if config_error else 0)
    drifted = report["drift"]["total"] - report["drift"]["unverified"]
    verdict = "drift" if drifted else ("unverified" if unverified else "pass")
    return {"ok": verdict == "pass", "verdict": verdict, "phase": "agents", "complete": unverified == 0,
            "phases": {"agents": checks}, "counts": counts, "agents": report}


def print_human(res: Dict[str, Any]) -> None:
    report = res["agents"]
    scope = "all accounts" if report["all_accounts"] else "this account"
    print(f"steer doctor · agents ({scope})")
    width = max(len(c["id"]) for c in res["phases"]["agents"])
    for item in res["phases"]["agents"]:
        print(f"  {item['status'].upper():<5} {item['id']:<{width}}  {item['detail']}")
        if item.get("fix"):
            print(f"  {'':<5} {'':<{width}}  fix: {item['fix']}")
    drift = report["drift"]
    kinds = ", ".join(f"{k} {v}" for k, v in drift["by_kind"].items()) or "none"
    label = {"pass": "PASS", "drift": "DRIFT", "unverified": "NOT VERIFIED"}[res["verdict"]]
    print(f"Result: {label} · {drift['total'] - drift['unverified']} drift, {drift['unverified']} not verified"
          f" ({drift['unique']} unique, {drift['needs_sudo']} need root) · {kinds}")


# ---- Playbook guard (`agent-currency` preset, off by default) ----


def hands_needed(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Findings only the operator can clear: a root sync of a shared tool, or a shared copy stale for over a day."""
    out: Dict[str, Dict[str, Any]] = {}
    stale_hours = report["shared_release"].get("stale_hours")
    for item in all_findings(report):
        if item["needs"] != "sudo":
            continue
        if item["kind"] in ("shared-release-stale", "skill-stale") and not (
                stale_hours is not None and stale_hours > STALE_SHARED_HOURS):
            continue
        out.setdefault(item["key"], item)
    return [out[k] for k in sorted(out)]


def _digest(items: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(items)).encode("utf-8")).hexdigest()[:16]


def build_note(report: Dict[str, Any], hands: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The agent-facing note: at most five plain lines, no paths beyond what the doctor already shows.

    The digest covers everything a reader acts on: the findings, which of them now need the operator, and the
    words of the note. So a note that starts saying "the operator has a card" is a new note, even with the same
    findings as yesterday.
    """
    drift = report["drift"]
    unverified = drift.get("unique_unverified", 0)
    drifted = drift["unique"] - unverified
    lines: List[str] = []
    if drift["total"]:
        kinds = ", ".join(f"{k} {v}" for k, v in drift["by_kind"].items())
        lines.append(f"{drift['unique']} items: {kinds}.")
    shared = report["shared_release"]
    if shared.get("present") and shared.get("matches_install") is False:
        lines.append(f"The shared Steer release is {shared['commit'][:12] or 'unknown'}, behind the host's Steer.")
    findings = all_findings(report)
    lines.extend(sorted({f["detail"] for f in findings
                         if f["kind"] in ("tool-drift", "tool-missing", "shared-tool-broken")})[:2])
    if unverified:
        lines.append(f"{unverified} items could not be verified, so they are not called current.")
    lines = lines[:4]
    if hands:
        lines.append("The operator has a card for the root steps; agents do not run them.")
    elif drift["total"]:
        lines.append("Nothing here needs the operator. Run `steer doctor --phase agents` for the list.")
    parts = ([f"{drifted} drift items"] if drifted else []) + ([f"{unverified} items not checked"] if unverified else [])
    summary = ("agent currency: " + ", ".join(parts) + (", root steps carded to the operator" if hands else "")) if parts else ""
    keys = sorted({f["key"] for f in findings})
    content = json.dumps({"keys": keys, "hands": sorted(f["key"] for f in hands), "summary": summary, "lines": lines},
                         sort_keys=True, ensure_ascii=True)
    return {"schema": NOTE_SCHEMA, "generated_at": report["generated_at"], "digest": _digest([content]) if keys else "",
            "summary": summary, "lines": lines}


def _tmp_name(name: str) -> str:
    return f".{name}.{secrets.token_hex(8)}.tmp"


def note_targets(cfg: Dict[str, Any], state_dir: Path) -> List[Dict[str, Any]]:
    """Who gets the note: the operator (own state dir) and each workspace (its read-only snapshot dir)."""
    out: List[Dict[str, Any]] = [{"id": "operator", "base": None, "dir": os.path.abspath(state_dir), "mode": 0o600}]
    rt = cfg.get("runtime") or {}
    snapshot = str(rt.get("snapshot_dir") or "").strip()
    if snapshot.startswith("/") and not rt.get("single_user"):
        for ws in cfg.get("workspaces") or []:
            ws_id = str(ws.get("id") or "")
            if ws.get("kind") != "system" and ws_id != cfg.get("local_owner") and _WORKSPACE_ID_RE.fullmatch(ws_id):
                out.append({"id": ws_id, "base": snapshot, "dir": ws_id, "mode": 0o640})
    return out


def _folder_ok(st: Any, owner: int, *, last: bool, sticky_ok: bool = True) -> bool:
    if not stat.S_ISDIR(st.st_mode):
        return False
    if last:
        return st.st_uid == owner and not st.st_mode & 0o022
    if st.st_uid not in (0, owner):
        return False
    # A folder others may write is passed through only when it is root's and sticky (/tmp): nobody can then move
    # or replace what somebody else put in it, and what is inside still has to pass on its own.
    return not st.st_mode & 0o022 or (sticky_ok and st.st_uid == 0 and bool(st.st_mode & stat.S_ISVTX))


def _published_chain_ok(folders: List[Any], me: int) -> bool:
    """Whether a chain of folders (from ``/`` down to the last) was handed to one publisher by root.

    The publisher is whoever owns the last folder. Every folder above it must be root's or that same account's
    and writable by nobody else, so the only way the publisher came to own this place is that root, or the
    publisher itself, put it there. A sticky folder such as /tmp is passed through only when the publisher is the
    reader: anyone can make a folder of their own there, so somebody else's folder in it proves nothing.
    """
    if not folders:
        return False
    publisher = folders[-1].st_uid
    return all(_folder_ok(st, publisher, last=index == len(folders) - 1, sticky_ok=publisher == me)
               for index, st in enumerate(folders))


def open_owned_dir(path: Any, *, create: bool = False, published: bool = False) -> Tuple[Optional[int], str]:
    """A descriptor for the folder at path, reached so that nobody else could have chosen where it leads.

    Returns (fd, ''), or (None, 'absent') when it is not there, or (None, 'refused').

    The path is walked from ``/`` one component at a time, by descriptor; the kernel never follows a link. Every
    folder on the way must belong to root or to this user and be writable by no one else (a sticky folder of
    root's, such as /tmp, is the one exception). A link is followed only when root owns it and it sits in a folder
    nobody else may write, and what it points at is walked under the same rule; any other link is refused. The
    folder itself must belong to this user and be writable by no one else. Others may read it: a workspace's
    snapshot folder is the operator's, readable by that workspace's group. With ``create``, a missing folder is
    made, private to this user.

    With ``published`` the folder is one somebody else publishes into and this user only reads (a workspace
    account reading the operator's snapshot folder). The same walk applies, with the owner of the folder in the
    place of this user: see _published_chain_ok. Nothing is created.
    """
    me = os.geteuid()
    text = os.fspath(path)
    if not os.path.isabs(text) or (create and published):
        return None, "refused"
    pending = [c for c in os.path.normpath(text).split("/") if c]
    steps = hops = 0
    fd: Optional[int] = None
    walked: List[os.stat_result] = []

    def passes(st: os.stat_result, last: bool) -> bool:
        walked.append(st)
        if published:  # who the publisher is shows only at the end; the whole chain is judged then
            return stat.S_ISDIR(st.st_mode) and (not last or _published_chain_ok(walked, me))
        return _folder_ok(st, me, last=last)

    try:
        # Every folder here is only passed through or used as the place a named file is opened in, never listed:
        # search-only descriptors, so a folder that may be entered but not listed (0111) is no obstacle.
        fd = os.open("/", _O_WALK)
        if not passes(os.fstat(fd), not pending):
            return None, "refused"
        while pending:
            comp = pending.pop(0)
            steps += 1
            if comp in (".", "..") or steps > 4 * MAX_PATH_PARTS:
                return None, "refused"  # only a link's target could bring these in
            try:
                entry = os.stat(comp, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                if not create:
                    return None, "absent"
                os.mkdir(comp, 0o700, dir_fd=fd)
                entry = os.stat(comp, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(entry.st_mode):
                hops += 1
                # Root's link counts only where nobody else could have put it: not in a folder others may write.
                if entry.st_uid != 0 or hops > MAX_LINK_HOPS or os.fstat(fd).st_mode & 0o022:
                    return None, "refused"
                target = os.readlink(comp, dir_fd=fd)
                if target.startswith("/"):
                    _close(fd)
                    fd = None
                    fd = os.open("/", _O_WALK)
                pending = [c for c in target.split("/") if c] + pending
                continue
            nxt = os.open(comp, _O_WALK, dir_fd=fd)
            _close(fd)
            fd = nxt
            if not passes(os.fstat(fd), not pending):
                return None, "refused"
        out, fd = fd, None
        return out, ""
    except FileNotFoundError:
        return None, "absent"
    except OSError:
        return None, "refused"  # not a folder, not ours to open, or changed while it was walked
    finally:
        if fd is not None:
            _close(fd)


def _note_folder(target: Dict[str, Any]) -> str:
    return target["dir"] if target["base"] is None else os.path.join(target["base"], target["dir"])


def _note_there(dir_fd: int, mode: int) -> Tuple[str, Dict[str, Any]]:
    """('none' | 'blocked' | 'ours' | 'other', the note) for what sits at the note's name in the pinned folder.

    'ours' is a plain file this user owns with the note's own mode: only then is what it says taken as published.
    """
    try:
        fd = os.open(NOTE_FILENAME, _O_FILE, dir_fd=dir_fd)
    except FileNotFoundError:
        return "none", {}
    except OSError:
        return "blocked", {}  # a link sits where the note goes
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "blocked", {}
        data = _read_fd(fd, 64 * 1024)
    finally:
        _close(fd)
    doc = _parse_note(data)
    ours = bool(doc) and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == mode
    return ("ours" if ours else "other"), doc


def publish_note(target: Dict[str, Any], note: Dict[str, Any]) -> str:
    """Make one recipient's folder hold this note.

    'written'; 'current' (the folder already holds exactly this note, or there is nothing to say and nothing
    there); 'absent' (no such folder: not a recipient here); 'refused' or 'failed'. What decides is the folder
    itself, read each time, never a record of an earlier write: a note that was removed is written again.
    """
    dir_fd, why = open_owned_dir(_note_folder(target))
    if dir_fd is None:
        return why
    tmp = _tmp_name(NOTE_FILENAME)
    created = False
    try:
        state, there = _note_there(dir_fd, target["mode"])
        if state == "blocked":
            return "refused"  # a link or a folder sits where the note goes
        if state == "none" and not note["digest"]:
            return "current"
        if state == "ours" and all(there.get(k) == note[k] for k in ("digest", "summary", "lines")):
            return "current"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC, target["mode"], dir_fd=dir_fd)
        created = True  # only now is the temp file ours to remove
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(note, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fchmod(fh.fileno(), target["mode"])
            os.fsync(fh.fileno())
        os.replace(tmp, NOTE_FILENAME, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        return "written"
    except OSError:
        if created:
            try:
                os.unlink(tmp, dir_fd=dir_fd)
            except OSError:
                pass
        return "failed"
    finally:
        _close(dir_fd)


def _parse_note(data: Optional[bytes]) -> Dict[str, Any]:
    try:
        doc = json.loads(data) if data else {}
    except (ValueError, UnicodeDecodeError):
        return {}
    if not isinstance(doc, dict) or doc.get("schema") != NOTE_SCHEMA:
        return {}
    if not isinstance(doc.get("digest"), str) or not isinstance(doc.get("summary"), str):
        return {}
    return doc


def read_note(path: Path, *, own: bool = False) -> Dict[str, Any]:
    """The note at path (operator: state dir; workspace account: its snapshot dir). {} when there is none.

    A note is believed only when nobody but its publisher (and root) could have put it there. With ``own`` the
    publisher is this user: the note sits in a folder that is this user's alone. Without it the reader is a
    workspace account and the publisher is the operator, who owns that workspace's snapshot folder: the folder is
    reached by the same descriptor walk (open_owned_dir, ``published``), so a link somebody made on the way, a
    folder others may write, or a folder that root did not hand to its owner is refused. Either way the note
    itself must be one plain file, the publisher's own, with one name, that neither its group nor anyone else
    may write. The supported shape passes: the operator's folder (mode 2750) holding the operator's 0640 note.
    """
    full = os.path.abspath(os.fspath(path))
    dir_fd, _why = open_owned_dir(os.path.dirname(full), published=not own)
    if dir_fd is None:
        return {}
    try:
        publisher = os.fstat(dir_fd).st_uid
        fd = os.open(os.path.basename(full), _O_FILE, dir_fd=dir_fd)
    except OSError:
        return {}
    finally:
        _close(dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != publisher or st.st_mode & 0o022 or st.st_nlink != 1:
            return {}
        return _parse_note(_read_fd(fd, 64 * 1024))
    except OSError:
        return {}
    finally:
        _close(fd)


def _card_steps(hands: List[Dict[str, Any]]) -> List[str]:
    steps: List[str] = []
    if any(f["kind"].startswith("shared-release") or f["kind"] == "skill-stale" for f in hands):
        steps.append("Republish the shared Steer release from the Steer version running on this host (the reviewed root step).")
    tools = [f["detail"] for f in hands if f["kind"].startswith(("tool-", "shared-tool"))]
    if tools:
        steps.append("Run the reviewed shared tool sync so the shared binaries match their pins.")
    steps.append("Ask System to run the agents doctor phase again and confirm it is clean.")
    return steps


def run_guard(config: Dict[str, Any], *, db_path: Any, now: Optional[float] = None, env: Any = None) -> str:
    """One daily pass: an Action card only when the operator's hands are needed, otherwise an agent-facing note.

    It checks the account that runs it (the operator's) and what every account shares: the shared release and the
    shared tools. It never reads another account: each workspace account checks itself with its own
    ``steer doctor --phase agents``. The operator's note carries everything found; a workspace's note carries
    only the shared part.

    Returns 'quiet' (everything checked and clean) or 'checked'. Never installs or repairs; the card and the note
    only announce. Each recipient's folder is read on every pass and made to hold the current note: one that could
    not be written, or whose note has gone, is written on the next pass, and never holds back the others.
    """
    import contextlib
    import sqlite3

    import steer_cli
    import steer_guards
    import steer_paths
    import steer_setup

    now = time.time() if now is None else float(now)
    if env is None:
        env = steer_setup.Env(paths=steer_setup.Paths.default(state_dir=steer_paths.state_dir()))
    report = collect(config, env, all_accounts=False, now=now)
    hands = hands_needed(report)
    notes = {"operator": build_note(report, hands), "workspace": build_note(shared_view(report), hands)}
    path = Path(db_path)
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as conn:
        state = steer_guards._meta_read(conn, GUARD_META_KEY)
    if not isinstance(state, dict):
        state = {}
    # The card goes first: the note may only say "the operator has a card" once there is one.
    card_digest = _digest(f["key"] for f in hands) if hands else ""
    if hands and card_digest != state.get("card_digest"):
        context = "## Needs root\n" + "\n".join(f"- {f['subject']}: {f['detail']}" for f in hands[:12])
        argv = ["action", "--topic", GUARD_TOPIC, "--routine", GUARD_TOPIC, "--urgency", "routine",
                "--subject", "Your agents' tools need an update only you can run",
                "--body", "Some tools your agents share are older than the reviewed versions. Agents keep working on "
                          "the current copies. Please run the steps below when you have a minute; they need your "
                          "admin password.",
                "--unblocks", "Every agent account gets the reviewed CLI and skill versions.",
                "--hint", "sudo", "--context", context, "--owner", steer_guards.alert_owner(config),
                "--db", str(path), "--send"]
        for step in _card_steps(hands):
            argv += ["--step", step]
        args = steer_cli.build_parser().parse_args(argv)
        steer_cli.handle_ask_or_notice(args, kind="action", caller_user=steer_cli.OPERATOR_USERNAME, caller_biz=None)
    state["card_digest"] = card_digest
    # What each recipient's folder holds is read every pass (publish_note). The digests kept below are a record
    # for the operator, never a reason to skip: a note that vanished with a reboot is simply written again.
    published: Dict[str, str] = {}
    failures: List[str] = []
    for target in note_targets(config, env.paths.state_dir):
        note = notes["operator" if target["base"] is None else "workspace"]
        result = publish_note(target, note)
        if result in ("written", "current"):
            published[target["id"]] = note["digest"]
        elif result != "absent":
            failures.append(f"{target['id']}: {result}")
    state["notes"] = published
    state["note_failures"] = failures
    state.pop("note_digest", None)
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as conn:
        steer_guards._meta_write(conn, GUARD_META_KEY, state)
    for failure in failures:
        print(f"agent-currency: note not published for {failure}; it is tried again on the next pass", file=sys.stderr)
    return "checked" if report["drift"]["total"] or failures else "quiet"
