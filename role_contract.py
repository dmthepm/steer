"""The role contract: one stable directory per standing role, holding role.md and checkpoint.md.

A standing role outlives any one session, vendor or reboot. Its directory carries the two files a fresh session
needs to pick the work up where it stood:

- ``role.md`` (about 40 lines, no vendor instructions): role ID, workspace, mandate, authority limits, definition
  of done, idle check and escalation owner. An optional ``Work window`` turns the silent wake on (role_wake.py).
- ``checkpoint.md`` (one fixed name, never dated, replaced atomically on progress, handoff and before compaction):
  task ID, last verified result and its evidence, progress time, next action, blocker card or pause-until, and
  when the next check is due. A heartbeat never advances the progress time.

Every vendor gets the same generated instruction (LAUNCH_PROMPT). `steer doctor --phase roles` checks the files, the
identity, the wake schedule and the launch binding. Steer defines the contract; Herdr owns the process. Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import stat
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

ROLES_ENV = "STEER_ROLES_DIR"
ROLE_FILE = "role.md"
CHECKPOINT_FILE = "checkpoint.md"
ROLE_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")  # an hc terminal name
MAX_BYTES = 64 * 1024
MAX_ROLES = 64
ROLE_LINE_BUDGET = 60
LAUNCH_PROMPT = ("You are {role}. Read role.md, then checkpoint.md. Verify the last result before continuing the "
                 "next action. Respect recorded blockers and authority limits.")
WAKE_PROMPT = "Resume from checkpoint.md. Verify the next action or record when to check again."
MAX_SHOWN_DIR = 240  # a role directory longer than this is not put into a prompt
ROLE_FIELDS = ("role", "workspace", "mandate", "authority limits", "definition of done", "idle check",
               "escalation owner")
CHECKPOINT_FIELDS = ("role", "task", "last verified result", "evidence", "progress", "next action", "next check due")
NO_VALUE = frozenset({"", "none", "-", "n/a", "idle"})
# A Task that means "nothing to do" in more words than NO_VALUE, so it counts as unfinished work ("none; standing by").
# Real tasks may open with the same words: "None of the alerts fire", "Idle timeout fix", "Waiting list page".
_IDLE_TASK_RE = re.compile(r"none\b(?!\s+of\b)|standing by\b|on standby\b|(?:idle|waiting)(?:\s*(?:$|[;,.:(\u2013\u2014])|\s+(?:-|(?:on|for|until|now)\b))", re.I)
CARD_CODE_RE = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,4}")
# Silent wake defaults (minutes), each adjustable per role with `- Wake: check 15m, stall 60m, recover 15m, acked 30m`.
WAKE_DEFAULTS = {"check": 15, "stall": 60, "recover": 15, "acked": 30}
WAKE_BOUNDS = {"check": (5, 120), "stall": (15, 1440), "recover": (5, 240), "acked": (5, 480)}
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_SETS = {"daily": range(7), "always": range(7), "weekdays": range(5), "weekends": (5, 6)}
_FIELD_RE = re.compile(r"^\s*(?:[-*]\s+)?([A-Za-z][A-Za-z -]{0,31}):\s*(.*)$")
_HEADING_RE = re.compile(r"^\s*#{2,6}\s+(.+?)\s*#*\s*$")
_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)


class RoleError(ValueError):
    """A fixed, safe reason: never file content or a local path."""


def roles_root(home: Optional[Path] = None, environ: Optional[Dict[str, str]] = None) -> Path:
    """Where this account keeps its role directories: $STEER_ROLES_DIR, else ~/.config/steer/roles."""
    override = (os.environ if environ is None else environ).get(ROLES_ENV)
    if override and os.path.isabs(override):
        return Path(override)
    return (Path.home() if home is None else Path(home)) / ".config/steer/roles"


def _role_id(role_id: Any) -> str:
    if not isinstance(role_id, str) or not ROLE_ID_RE.fullmatch(role_id):
        raise RoleError("invalid role id")
    return role_id


def shown_dir(role_dir: Any, home: Optional[Path] = None) -> Optional[str]:
    """A role directory as a prompt may name it: `~/...` under the home, else the absolute path. None when it is not
    absolute, is longer than MAX_SHOWN_DIR, or holds a control, format or line-break character or a backtick, so a
    prompt never carries a line or a character the directory's name smuggled in."""
    if not isinstance(role_dir, (str, Path)) or not str(role_dir):
        return None
    path = Path(role_dir)
    if not path.is_absolute():
        return None
    try:
        rel = path.relative_to(Path.home() if home is None else Path(home))
        text = "~/" + rel.as_posix() if rel.parts else "~"
    except ValueError:
        text = path.as_posix()
    if len(text) > MAX_SHOWN_DIR or "`" in text or any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in text):
        return None
    return text


def launch_prompt(role_id: str, role_dir: Any = None, *, home: Optional[Path] = None) -> str:
    """The one instruction every vendor's session starts from. With ROLE_DIR (and a safe shown_dir), it names the
    directory both files are in; without, it is LAUNCH_PROMPT unchanged."""
    role_id = _role_id(role_id)
    shown = shown_dir(role_dir, home) if role_dir is not None else None
    if shown is None:
        return LAUNCH_PROMPT.format(role=role_id)
    return (f"You are {role_id}. Read {ROLE_FILE}, then {CHECKPOINT_FILE}, in {shown}. Verify the last result before "
            "continuing the next action. Respect recorded blockers and authority limits.")


def wake_prompt(role_id: str, role_dir: Any = None, *, home: Optional[Path] = None) -> str:
    """The silent wake. It always names the role, and with ROLE_DIR (and a safe shown_dir) the exact checkpoint, so a
    session working in another folder cannot resume from the wrong one. Without a directory it says where to look
    in words, never a guessed path."""
    role_id = _role_id(role_id)
    shown = shown_dir(role_dir, home) if role_dir is not None else None
    where = (f"{shown}/{CHECKPOINT_FILE} ({ROLE_FILE} is beside it)" if shown is not None
             else f"{CHECKPOINT_FILE} in your Steer role directory")
    return f"You are {role_id}. Resume from {where}. Verify the next action or record when to check again."


def playbook_receipt_prompt(role_id: Any, roles_dir: Any = None, *, home: Optional[Path] = None) -> str:
    """The one write a Playbook wake allows before approval, in the terms desk_d.reconcile_playbook_receipt checks:
    a run that ends with no card replaces the woken role's checkpoint.md after the wake, and the file must still pass
    read_role (every field present, times ISO-8601 with a zone) to count. With ROLES_DIR (and a safe shown_dir) it
    names the exact file; without, it says where to look in words."""
    shown = None
    if roles_dir is not None and isinstance(role_id, str) and ROLE_ID_RE.fullmatch(role_id):
        shown = shown_dir(Path(roles_dir) / role_id, home)
    where = f"{shown}/{CHECKPOINT_FILE}" if shown is not None else f"{CHECKPOINT_FILE} in your Steer role directory"
    return (f"One write needs no approval: if this run ends with no card, replace {where}, keeping every field and "
            "setting Progress to the current time (ISO-8601 with a zone). Steer counts that replaced checkpoint as "
            "the run's receipt; with neither it nor a --routine card, it reports that the Playbook left no receipt.")


def parse_fields(text: str) -> Dict[str, str]:
    """Fields of a contract file, lowercased by name. A field is a `- Name: value` line above the first `##`
    heading, or a `## Name` heading whose value is the text under it. The first one of a name wins."""
    fields: Dict[str, str] = {}
    section: Optional[str] = None
    body: List[str] = []

    def close() -> None:
        if section is not None:
            fields.setdefault(section, " ".join(part for part in body if part))

    for line in text.splitlines():
        heading = _HEADING_RE.match(line)
        if heading:
            close()
            section, body = " ".join(heading.group(1).lower().split()), []
            continue
        if section is not None:
            body.append(line.strip().lstrip("-* ").strip())
            continue
        field = _FIELD_RE.match(line)
        if field:
            fields.setdefault(" ".join(field.group(1).lower().split()), field.group(2).strip())
    close()
    return fields


def parse_stamp(value: Any) -> Optional[float]:
    """An ISO-8601 time with a zone as a timestamp, else None."""
    if not isinstance(value, str) or not value.strip() or value.strip().lower() in NO_VALUE:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.timestamp() if parsed.tzinfo is not None else None


def parse_window(value: Any) -> Optional[Dict[str, Any]]:
    """`<days> HH:MM-HH:MM [zone]` as {"days", "start", "end", "zone"} (minutes of the day; zone None means the
    operator's). Days are daily, weekdays, weekends, or names and ranges such as mon-fri or mon,wed,sat. The end may
    be 24:00, and a window whose end is not after its start runs past midnight. None when absent, `off` or
    malformed."""
    words = str(value or "").strip().lower().split()
    if words in (["always"], ["daily"]):
        words = [words[0], "00:00-24:00"]
    if not 2 <= len(words) <= 3:
        return None
    days: set = set()
    for part in words[0].split(","):
        if part in _DAY_SETS:
            days.update(_DAY_SETS[part])
            continue
        first, _, last = part.partition("-")
        if first not in _DAYS or (last and last not in _DAYS):
            return None
        a, b = _DAYS.index(first), _DAYS.index(last or first)
        days.update(range(a, b + 1) if a <= b else (*range(a, 7), *range(0, b + 1)))
    span = re.fullmatch(r"([0-2]?[0-9]):([0-5][0-9])-([0-2]?[0-9]):([0-5][0-9])", words[1])
    if not span:
        return None
    start, end = int(span.group(1)) * 60 + int(span.group(2)), int(span.group(3)) * 60 + int(span.group(4))
    if start >= 1440 or end > 1440:
        return None
    zone = None
    if len(words) == 3:
        zone = str(value).strip().split()[2]
        try:
            ZoneInfo(zone)
        except Exception:
            return None
    return {"days": sorted(days), "start": start, "end": end, "zone": zone}


def in_window(window: Dict[str, Any], now: float, default_zone: str = "UTC") -> bool:
    """Is `now` inside the role's work window? A window past midnight belongs to the day it started on."""
    try:
        zone = ZoneInfo(window["zone"] or default_zone)
    except Exception:
        zone = dt.timezone.utc
    local = dt.datetime.fromtimestamp(now, zone)
    minute, start, end = local.hour * 60 + local.minute, window["start"], window["end"]
    if start < end:
        return local.weekday() in window["days"] and start <= minute < end
    if minute >= start:
        return local.weekday() in window["days"]
    return minute < end and (local.weekday() - 1) % 7 in window["days"]


def window_label(window: Dict[str, Any]) -> str:
    days = window["days"]
    name = {(0, 1, 2, 3, 4, 5, 6): "daily", (0, 1, 2, 3, 4): "weekdays", (5, 6): "weekends"}.get(
        tuple(days), ",".join(_DAYS[d] for d in days))
    clock = lambda m: f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
    return f"{name} {clock(window['start'])}-{clock(window['end'])}" + (f" {window['zone']}" if window["zone"] else "")


def parse_wake(value: Any) -> Optional[Dict[str, int]]:
    """The ladder's minutes for one role: WAKE_DEFAULTS with any `name Nm` parts applied. None when malformed."""
    out = dict(WAKE_DEFAULTS)
    for part in (p.strip() for p in str(value or "").lower().split(",")):
        if not part:
            continue
        match = re.fullmatch(r"(check|stall|recover|acked)\s+([0-9]{1,4})\s*m(?:in)?", part)
        if not match:
            return None
        low, high = WAKE_BOUNDS[match.group(1)]
        if not low <= int(match.group(2)) <= high:
            return None
        out[match.group(1)] = int(match.group(2))
    return out


def _private_group(gid: int, uid: int) -> bool:
    """Is this the account's own exclusive primary group (neither shared as another account's primary GID nor
    listing any other supplementary member)? Group-writable is then no wider than the owner (umask 002 UPG)."""
    try:
        import grp
        import pwd

        user = pwd.getpwuid(uid)
        if user.pw_gid != gid:
            return False
        if not (set(grp.getgrgid(gid).gr_mem) <= {user.pw_name}):
            return False
        all_users = pwd.getpwall()
        primary_holders = {entry.pw_uid for entry in all_users if entry.pw_gid == gid}
        return primary_holders == {uid}
    except (ImportError, KeyError, OSError):
        return False


def _custody(fd: int, uid: int, *, directory: bool) -> os.stat_result:
    info = os.fstat(fd)
    kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not kind:
        raise RoleError("not a directory" if directory else "not a regular file")
    if info.st_uid != uid:
        raise RoleError("not owned by this account")
    if info.st_mode & 0o002 or (info.st_mode & 0o020 and not _private_group(info.st_gid, uid)):
        raise RoleError("writable by group or others")
    return info


def _open_dir(path: Path, uid: int, dir_fd: Optional[int] = None) -> int:
    try:
        fd = os.open(path if dir_fd is None else path.name, _DIR, **({} if dir_fd is None else {"dir_fd": dir_fd}))
    except FileNotFoundError:
        raise RoleError("missing") from None
    except OSError:
        raise RoleError("a symlink, not a directory, or unreadable") from None
    try:
        _custody(fd, uid, directory=True)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_file(dir_fd: int, name: str, uid: int) -> Tuple[str, float]:
    """(text, mtime) of our own bounded regular file in a directory already held open."""
    try:
        fd = os.open(name, _FILE, dir_fd=dir_fd)
    except FileNotFoundError:
        raise RoleError("missing") from None
    except OSError:
        raise RoleError("a symlink or unreadable") from None
    with os.fdopen(fd, "rb") as stream:
        info = _custody(stream.fileno(), uid, directory=False)
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise RoleError(f"larger than {MAX_BYTES} bytes")
    try:
        return raw.decode("utf-8"), info.st_mtime
    except UnicodeDecodeError:
        raise RoleError("not UTF-8") from None


def read_role(root: Path, role_id: str, uid: Optional[int] = None) -> Dict[str, Any]:
    """One role as {"id", "dir", "problems", "role", "checkpoint", ...}. Never raises for a broken role: every
    reason a session could not trust the handoff is a line in "problems", and such a role is never woken or launched.

    Parsed for the ladder: workspace, window (None: wake off), wake (minutes), task ("" for an empty queue),
    progress and next_check_due and pause_until (timestamps or None), blocker (card code or ""), digest (changes
    whenever checkpoint.md is replaced), mtime."""
    uid = os.getuid() if uid is None else uid
    out: Dict[str, Any] = {"id": role_id, "dir": Path(root) / role_id, "problems": [], "role": {}, "checkpoint": {},
                           "workspace": "", "window": None, "wake": dict(WAKE_DEFAULTS), "task": "", "progress": None,
                           "next_check_due": None, "pause_until": None, "blocker": "", "digest": "", "mtime": None,
                           "extra_checkpoints": [], "role_lines": 0, "owed": []}
    problems: List[str] = out["problems"]
    if not ROLE_ID_RE.fullmatch(role_id):
        problems.append("the directory name is not a valid role ID (lowercase letters, digits and hyphens, 32 at most)")
        return out
    try:
        root_fd = _open_dir(Path(root), uid)
    except RoleError as exc:
        problems.append(f"the roles directory is {exc}")
        return out
    try:
        try:
            role_fd = _open_dir(Path(role_id), uid, root_fd)
        except RoleError as exc:
            problems.append(f"its directory is {exc}")
            return out
        try:
            for name, key, required in ((ROLE_FILE, "role", ROLE_FIELDS), (CHECKPOINT_FILE, "checkpoint", CHECKPOINT_FIELDS)):
                try:
                    text, mtime = _read_file(role_fd, name, uid)
                except RoleError as exc:
                    problems.append(f"{name} is {exc}")
                    continue
                fields = out[key] = parse_fields(text)
                if key == "role":
                    out["role_lines"] = len(text.splitlines())
                else:
                    out["digest"], out["mtime"] = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], mtime
                    out["owed"] = parse_owed(text)
                missing = [f for f in required if not fields.get(f, "").strip()]
                if missing:
                    problems.append(f"{name} is missing {', '.join(missing)}")
                named = fields.get("role", "").strip()
                if named and named != role_id:
                    problems.append(f"{name} names another role")
            try:
                out["extra_checkpoints"] = sorted(
                    n for n in os.listdir(role_fd)
                    if n != CHECKPOINT_FILE and n.lower().startswith("checkpoint") and n.lower().endswith(".md"))[:8]
            except OSError:
                pass
        finally:
            os.close(role_fd)
    finally:
        os.close(root_fd)
    role, checkpoint = out["role"], out["checkpoint"]
    out["workspace"] = role.get("workspace", "").strip()
    window = role.get("work window", "").strip()
    if window and window.lower() != "off":
        out["window"] = parse_window(window)
        if out["window"] is None:
            problems.append("role.md has a work window Steer cannot read")
    wake = parse_wake(role.get("wake", ""))
    if wake is None:
        problems.append("role.md has wake settings Steer cannot read")
    else:
        out["wake"] = wake
    task = checkpoint.get("task", "").strip()
    out["task"] = "" if task.lower() in NO_VALUE else task
    for field, key in (("progress", "progress"), ("next check due", "next_check_due"), ("pause until", "pause_until")):
        raw = checkpoint.get(field, "").strip()
        out[key] = parse_stamp(raw)
        if raw and raw.lower() not in NO_VALUE and out[key] is None:
            problems.append(f"checkpoint.md has a {field} time that is not ISO-8601 with a zone")
    blocker = checkpoint.get("blocker", "").strip().upper()
    out["blocker"] = blocker if CARD_CODE_RE.fullmatch(blocker) else ""
    return out


def list_role_ids(root: Path, uid: Optional[int] = None) -> List[str]:
    """Directory names under the roles root (at most MAX_ROLES), sorted. RoleError when the root is missing or unsafe."""
    fd = _open_dir(Path(root), os.getuid() if uid is None else uid)
    try:
        names = sorted(n for n in os.listdir(fd) if not n.startswith("."))
    finally:
        os.close(fd)
    out = []
    for name in names:
        try:
            if stat.S_ISDIR(os.lstat(Path(root) / name).st_mode):
                out.append(name)
        except OSError:
            continue
    return out[:MAX_ROLES]


def load_roles(root: Path, uid: Optional[int] = None) -> List[Dict[str, Any]]:
    """Every role under the root, broken ones included (see read_role). [] when there is no usable root."""
    try:
        return [read_role(root, name, uid) for name in list_role_ids(root, uid)]
    except RoleError:
        return []


def launch(root: Path, role_id: str, uid: Optional[int] = None) -> Dict[str, Any]:
    """What a start, reboot, context reload or approved model swap injects: the same role directory and the one
    generated instruction, whatever the vendor. A missing or mismatched handoff stops the launch instead."""
    role = read_role(root, role_id, uid)
    if role["problems"]:
        raise RoleError(f"Check {role_id} handoff")
    return {"role": role_id, "dir": str(role["dir"]), "files": [ROLE_FILE, CHECKPOINT_FILE],
            "prompt": launch_prompt(role_id, role["dir"])}


def render_checkpoint(role_id: str, *, task: str = "none", result: str, evidence: str, progress: str,
                      next_action: str, next_check_due: str, blocker: str = "none", pause_until: str = "none",
                      owed: Sequence[str] = ()) -> str:
    """checkpoint.md in the contract's shape. Values are single lines. Owed rows (`what | owner | due | code`)
    go last, under `## Owed`, so every field above stays a `- Name: value` line; none leaves the file unchanged."""
    rows = (("Role", role_id), ("Task", task), ("Last verified result", result), ("Evidence", evidence),
            ("Progress", progress), ("Next action", next_action), ("Blocker", blocker), ("Pause until", pause_until),
            ("Next check due", next_check_due))
    text = f"# Checkpoint: {role_id}\n\n" + "".join(f"- {name}: {' '.join(str(value).split())}\n" for name, value in rows)
    owed_rows = [line for line in (_clean_text(item, OWED_LINE_MAX) for item in owed) if line][:OWED_MAX]
    if owed_rows:
        text += "\n## Owed\n\n" + "".join(f"- {line}\n" for line in owed_rows)
    return text


def write_checkpoint(role_dir: Path, text: str) -> None:
    """Replace checkpoint.md atomically: a reader sees the old handoff or the new one, never half of either."""
    role_dir = Path(role_dir)
    tmp = role_dir / f".{CHECKPOINT_FILE}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, role_dir / CHECKPOINT_FILE)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass



# ---- the owed ledger and the focus digest a session hook injects ----

OWED_MAX = 16
OWED_LINE_MAX = 400
OWED_PART_MAX = {"what": 160, "owner": 40, "due": 40, "code": 16}
OWED_KEYS = ("what", "owner", "due", "code")
DIGEST_DEFAULT_BYTES = 700
DIGEST_BYTES_MIN, DIGEST_BYTES_MAX = 120, 2000
_STRIP_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_CLAUSE_RE = re.compile(r"(?<=[.;!?])\s")


def _clean_text(value: Any, limit: int) -> str:
    """One line: control, format (bidi), surrogate and line/paragraph separators become spaces; runs of space
    collapse; at most `limit` characters."""
    text = "".join(" " if unicodedata.category(ch) in _STRIP_CATEGORIES else ch for ch in str(value))
    return " ".join(text.split())[:limit].rstrip()


def parse_owed(text: str) -> List[Dict[str, str]]:
    """The optional owed ledger of a checkpoint: bullets under a `## Owed` heading, or indented bullets under a
    bare `- Owed:` line. Each bullet is `what | owner | due | code` (1 to 4 parts; extra pipes stay in the code
    part). At most OWED_MAX items; a checkpoint without the section owes nothing."""
    items: List[Dict[str, str]] = []
    in_section = in_list = False
    for line in text.replace("\r\n", "\n").split("\n"):  # only a newline ends a row; U+2028 and kin are cleaned
        heading = _HEADING_RE.match(line)
        if heading:
            in_section, in_list = " ".join(heading.group(1).lower().split()) == "owed", False
            continue
        if not in_section:
            field = _FIELD_RE.match(line)
            if field and not line[:1].isspace():
                in_list = " ".join(field.group(1).lower().split()) == "owed" and not field.group(2).strip()
                continue
            if in_list and line.strip() and not line[:1].isspace():
                in_list = False
            if not in_list:
                continue
        bullet = _BULLET_RE.match(line)
        if not bullet:
            continue
        parts = [part.strip() for part in bullet.group(1).split("|", 3)]
        row = {key: _clean_text(parts[i], OWED_PART_MAX[key]) if i < len(parts) else ""
               for i, key in enumerate(OWED_KEYS)}
        if not row["what"] or row["what"].lower() in NO_VALUE:
            continue
        items.append(row)
        if len(items) >= OWED_MAX:
            break
    return items


def _owed_label(row: Dict[str, str]) -> str:
    label = f"{row['code']} {row['what']}" if row.get("code") else row["what"]
    return f"{label} ({row['due']})" if row.get("due") else label


def _fit_bytes(text: str, limit: int) -> str:
    """At most `limit` UTF-8 bytes, cut on a code point boundary, marked with an ellipsis when cut."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    mark = "\u2026"
    return raw[:limit - len(mark.encode("utf-8"))].decode("utf-8", "ignore").rstrip() + mark


def focus_digest(root: Path, role_id: str, *, max_bytes: int = DIGEST_DEFAULT_BYTES, uid: Optional[int] = None,
                 priority: str = "") -> str:
    """A few plain lines a session hook can inject at start or after compaction: who the role is, the team
    priority, the task, the next action, any blocker and what it owes. At most `max_bytes` UTF-8 bytes (clamped
    to 120..2000). Fields are single lines with control and format characters removed. RoleError when the role's
    files fail custody or the contract, exactly as a launch would refuse them."""
    role_id = _role_id(role_id)
    limit = max(DIGEST_BYTES_MIN, min(DIGEST_BYTES_MAX, int(max_bytes)))
    role = read_role(root, role_id, uid)
    if role["problems"]:
        raise RoleError(f"{role_id}: {role['problems'][0]}")
    mandate = _clean_text(role["role"].get("mandate", ""), 400)
    mandate = _CLAUSE_RE.split(mandate, maxsplit=1)[0][:160].rstrip()
    checkpoint = role["checkpoint"]
    lines = [f"Role: {role_id}" + (f" \u2014 {mandate}" if mandate else "")]
    priority = _clean_text(priority, 160)
    if priority:
        lines.append(f"Priority: {priority}")
    lines.append(f"Task: {_clean_text(role['task'], 160) or 'none'}")
    lines.append(f"Next: {_clean_text(checkpoint.get('next action', ''), 240) or 'none'}")
    blocker = _clean_text(checkpoint.get("blocker", ""), 160)
    if blocker and blocker.lower() not in NO_VALUE:
        lines.append(f"Blocker: {blocker}")
    if role["owed"]:
        lines.append("Owed: " + "; ".join(_owed_label(row) for row in role["owed"]))
    return _fit_bytes("\n".join(lines), limit)


# ---- promoting a durable correction into role.md ----

PROMOTE_SECTION = "Standing rules"
RULE_MAX = 240
SECTION_MAX = 60
_RESERVED_SECTIONS = frozenset({*ROLE_FIELDS, "work window", "wake"})  # a new heading must never set a contract field
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
_BULLET_RE = re.compile(r"^\s*[-*]\s+(.*)$")
_TOP_HEADING_RE = re.compile(r"^\s*#{1,2}\s")


def _norm_rule(text: str) -> str:
    return " ".join(text.split()).casefold().rstrip(".;: ")


def canonical_rule(text: Any) -> str:
    """A supplied rule as it is written into role.md: trimmed, without a leading bullet. Approval compares this
    exactly (no case, punctuation or spacing folding); _norm_rule is only the duplicate check."""
    return _BULLET_RE.sub(r"\1", str(text or "").strip()).strip()


def _role_text(root: Path, role_id: str, uid: int) -> str:
    """role.md under the same custody checks read_role applies."""
    root_fd = _open_dir(Path(root), uid)
    try:
        role_fd = _open_dir(Path(role_id), uid, root_fd)
        try:
            return _read_file(role_fd, ROLE_FILE, uid)[0]
        finally:
            os.close(role_fd)
    finally:
        os.close(root_fd)


def _role_view(text: str) -> Tuple[Dict[str, str], List[str]]:
    """(fields, contract problems) of role.md text, as read_role judges the file."""
    fields = parse_fields(text)
    problems = [f"missing {f}" for f in ROLE_FIELDS if not fields.get(f, "").strip()]
    if len(text.encode("utf-8")) > MAX_BYTES:
        problems.append(f"larger than {MAX_BYTES} bytes")
    if len(text.splitlines()) > ROLE_LINE_BUDGET:
        problems.append(f"over the {ROLE_LINE_BUDGET}-line budget")
    window = fields.get("work window", "").strip()
    if window and window.lower() != "off" and parse_window(window) is None:
        problems.append("unreadable work window")
    if parse_wake(fields.get("wake", "")) is None:
        problems.append("unreadable wake settings")
    return fields, problems


def plan_rule_promotion(root: Path, role_id: str, rule: str, *, section: str = PROMOTE_SECTION,
                        uid: Optional[int] = None) -> Dict[str, Any]:
    """Plan adding one standing rule to a role's role.md: `- <rule>` at the end of its `## <section>` block, or a
    new section at the end of the file. Nothing is written. RoleError (a ValueError) when the role is not clean,
    the rule or section is not one safe line, the rule is already there, or the result would break the contract."""
    uid = os.getuid() if uid is None else uid
    if not isinstance(role_id, str) or not ROLE_ID_RE.fullmatch(role_id):
        raise RoleError("invalid role id")
    role = read_role(root, role_id, uid)
    if role["problems"]:
        raise RoleError(f"Check {role_id} handoff: {role['problems'][0]}")
    rule = canonical_rule(rule)
    if not rule or _CONTROL_RE.search(rule) or len(rule) > RULE_MAX:
        raise RoleError(f"the rule must be one line of plain text, 1-{RULE_MAX} characters")
    section = str(section or "").strip()
    if not section or _CONTROL_RE.search(section) or len(section) > SECTION_MAX or section.startswith("#"):
        raise RoleError(f"the section must be one heading line, 1-{SECTION_MAX} characters, without #")
    key = " ".join(section.lower().split())
    if key in _RESERVED_SECTIONS:
        raise RoleError("the section must not be a role contract field")
    before = _role_text(root, role_id, uid)
    lines = before.splitlines()
    if any(_norm_rule(m.group(1)) == _norm_rule(rule) for m in map(_BULLET_RE.match, lines) if m):
        raise RoleError("role.md already has this rule")
    start = next((i for i, line in enumerate(lines)
                  if (h := _HEADING_RE.match(line)) and line.lstrip().startswith("## ")
                  and " ".join(h.group(1).lower().split()) == key), None)
    if start is None:
        updated = before.rstrip("\n") + f"\n\n## {section}\n- {rule}\n"
    else:
        end = next((i for i in range(start + 1, len(lines)) if _TOP_HEADING_RE.match(lines[i])), len(lines))
        while end - 1 > start and not lines[end - 1].strip():
            end -= 1
        updated = "\n".join([*lines[:end], f"- {rule}", *lines[end:]]) + "\n"
    old_fields, _ = _role_view(before)
    new_fields, problems = _role_view(updated)
    if problems:
        raise RoleError(f"role.md would break the role contract ({problems[0]})")
    if any(new_fields.get(k) != old_fields.get(k) for k in _RESERVED_SECTIONS):
        raise RoleError("role.md would change a role contract field")
    return {"role": role_id, "path": str(Path(root) / role_id / ROLE_FILE), "section": section, "rule": rule,
            "before_lines": len(lines), "after_lines": len(updated.splitlines()),
            "before_bytes": len(before.encode("utf-8")), "after_bytes": len(updated.encode("utf-8")),
            "base_sha256": hashlib.sha256(before.encode("utf-8")).hexdigest(), "updated_text": updated}


def apply_rule_promotion(root: Path, role_id: str, rule: str, *, section: str = PROMOTE_SECTION,
                         expected_sha256: Optional[str] = None, uid: Optional[int] = None) -> Dict[str, Any]:
    """Write a planned promotion: refused when role.md no longer matches expected_sha256 (a full digest or a
    prefix of at least 12 hex digits), replaced atomically as a 0600 file, then read back through read_role."""
    uid = os.getuid() if uid is None else uid
    plan = plan_rule_promotion(root, role_id, rule, section=section, uid=uid)
    if expected_sha256 is not None:
        want = str(expected_sha256).strip().lower()
        if not re.fullmatch(r"[0-9a-f]{12,64}", want):
            raise RoleError("the expected digest must be 12-64 hex digits")
        if not plan["base_sha256"].startswith(want):
            raise RoleError("role.md changed since the promotion was proposed; propose it again")
    root_fd = _open_dir(Path(root), uid)
    try:
        role_fd = _open_dir(Path(role_id), uid, root_fd)
    finally:
        os.close(root_fd)
    tmp = f".{ROLE_FILE}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=role_fd)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(plan["updated_text"])
            stream.flush()
            os.fsync(stream.fileno())
        current = _read_file(role_fd, ROLE_FILE, uid)[0]
        if hashlib.sha256(current.encode("utf-8")).hexdigest() != plan["base_sha256"]:
            raise RoleError("role.md changed while the promotion was written; propose it again")
        os.replace(tmp, ROLE_FILE, src_dir_fd=role_fd, dst_dir_fd=role_fd)
    finally:
        try:
            os.unlink(tmp, dir_fd=role_fd)
        except FileNotFoundError:
            pass
        os.close(role_fd)
    after = read_role(root, role_id, uid)
    if after["problems"]:
        raise RoleError(f"Check {role_id} handoff: {after['problems'][0]}")
    result = {k: v for k, v in plan.items() if k != "updated_text"}
    result.update(applied=True, sha256=hashlib.sha256(plan["updated_text"].encode("utf-8")).hexdigest())
    return result


_PROMOTE_SHA_RE = re.compile(r"--expected-sha\s+([0-9a-f]{12,64})\b", re.IGNORECASE)


def parse_promotion_binding(context: Any) -> Optional[Dict[str, str]]:
    """Legacy cards only ("Promote rule to <role> role.md?", read-only): the exact (role, section, rule,
    base_sha256) binding those cards spelled out in their visible context, or None. New cards carry a hidden
    binding instead (card_promotion)."""
    if not isinstance(context, str) or "## Rule" not in context:
        return None
    card_rule: Optional[str] = None
    card_role: Optional[str] = None
    card_section: Optional[str] = None
    card_sha: Optional[str] = None
    in_rule = False
    for line in context.splitlines():
        s = line.strip()
        if s == "## Rule":
            in_rule = True
            continue
        if s.startswith("## "):
            in_rule = False
        if in_rule and s.startswith("> ") and card_rule is None:
            card_rule = s[2:].strip()
        elif s.startswith("- Role:") and card_role is None:
            card_role = s.split(":", 1)[1].strip()
        elif s.startswith("- Section:") and card_section is None:
            card_section = s.split(":", 1)[1].strip()
        elif card_sha is None:
            m = _PROMOTE_SHA_RE.search(s)
            if m:
                card_sha = m.group(1).lower()
    if not (card_rule and card_role and card_section and card_sha):
        return None
    if not ROLE_ID_RE.fullmatch(card_role) or not re.fullmatch(r"[0-9a-f]{12,64}", card_sha):
        return None
    return {"role": card_role, "section": card_section, "rule": card_rule, "base_sha256": card_sha}


def is_promotion_card_shape(subject: Any, options: Any, role: str) -> bool:
    """Legacy cards only: confirm subject and option A literally offer adding a rule to `role`'s role.md."""
    if str(subject or "").strip() != f"Promote rule to {role} role.md?":
        return False
    if not isinstance(options, list):
        return False
    want_label = f"Add rule to {role} role.md"
    for opt in options:
        if isinstance(opt, dict) and str(opt.get("key") or "").strip().upper() == "A":
            return str(opt.get("label") or "").strip() == want_label
    return False


PROMOTION_KEYS = frozenset({"role", "role_label", "section", "rule", "base_sha256"})
PROMOTE_BODY_MAX = 320
ROLE_LABEL_MAX = 80
PROMOTE_OPTIONS = (
    {"key": "A", "label": "Save as a standing rule", "detail": "Remember this in every future session",
     "recommended": True},
    {"key": "B", "label": "Apply across the whole team", "detail": "Promote to the workspace or shared playbook instead"},
    {"key": "C", "label": "Just this once", "detail": "Keep as a one-off and leave standing rules unchanged"},
)
_PROMOTE_SHA_HEX_RE = re.compile(r"[0-9a-f]{64}")  # a hidden binding holds the whole digest; prefixes are legacy only


def promotion_binding(raw: Any) -> Optional[Dict[str, str]]:
    """The hidden binding of a promotion Decision ({role, role_label, section, rule, base_sha256}), each value a
    clean single line exactly as the card shows it and the digest the full 64-hex SHA-256, or None."""
    if not isinstance(raw, dict) or set(raw) != PROMOTION_KEYS or not all(isinstance(v, str) for v in raw.values()):
        return None
    out = {k: raw[k] for k in PROMOTION_KEYS}
    limits = {"role_label": ROLE_LABEL_MAX, "section": SECTION_MAX, "rule": RULE_MAX}
    for key, limit in limits.items():
        val = out[key]
        if not val or val != val.strip() or len(val) > limit or _CONTROL_RE.search(val):
            return None
    if not ROLE_ID_RE.fullmatch(out["role"]) or not _PROMOTE_SHA_HEX_RE.fullmatch(out["base_sha256"]):
        return None
    return out


def promotion_card(binding: Dict[str, str]) -> Dict[str, Any]:
    """The one plain-English Decision for a promotion binding: the rule on the front, no file names, digests or
    flags. Creation and every later read compare the stored card with this rendering, so the card the operator
    answered is always the binding that gets written."""
    rule, label = binding["rule"], binding["role_label"]
    tail = f"\u201d \u2014 Save this so {label} remembers it in every future session, not just this chat."
    room = PROMOTE_BODY_MAX - 1 - len(tail)
    shown = rule if len(rule) <= room else rule[:room - 1].rstrip() + "\u2026"
    return {
        "subject": f"Remember this rule for {label}?",
        "body": f"\u201c{shown}{tail}",
        "context": "\n".join(["## Rule", f"> {rule}", "", "## Applies to", f"- Agent: {label}",
                              f"- Category: {binding['section']}"]),
        "options": [dict(opt) for opt in PROMOTE_OPTIONS],
    }


def _option_signature(options: Any) -> Optional[List[Tuple[str, str, str, bool]]]:
    if not isinstance(options, list) or not all(isinstance(o, dict) for o in options):
        return None
    return [(str(o.get("key") or "").strip().upper(), str(o.get("label") or "").strip(),
             str(o.get("detail") or "").strip(), o.get("recommended") is True) for o in options]


def promotion_card_matches(binding: Dict[str, str], *, subject: Any, body: Any, context: Any, options: Any) -> bool:
    """True only when the visible card is exactly the rendering of `binding`: subject, body, context and every
    option. A card that shows one rule, role or choice and binds another never matches."""
    want = promotion_card(binding)
    return (str(subject or "").strip() == want["subject"]
            and str(body or "").strip() == want["body"]
            and str(context or "").replace("\r\n", "\n").strip() == want["context"]
            and _option_signature(options) == _option_signature(want["options"]))


def card_promotion(*, kind: Any, subject: Any, body: Any, context: Any, options: Any,
                   promotion_json: Any) -> Optional[Dict[str, str]]:
    """The promotion a stored Decision card is bound to, or None: its hidden binding when the visible card is
    exactly that binding's rendering; a card without one is read the legacy way (read-only)."""
    if kind != "question":
        return None
    if promotion_json:
        try:
            binding = promotion_binding(json.loads(promotion_json))
        except (TypeError, ValueError):
            return None
        if binding is None or not promotion_card_matches(binding, subject=subject, body=body, context=context,
                                                         options=options):
            return None
        return binding
    legacy = parse_promotion_binding(context)
    if legacy is not None and is_promotion_card_shape(subject, options, legacy["role"]):
        return legacy
    return None


# ---- steer doctor --phase roles ----

WAKE_GUARD = "agent-blocked"  # the Playbook whose every-minute tick drives the wake ladder
SETUP_FIX = "see the steer-workspaces skill, Role contract"


def standing_names(cfg: Optional[Dict[str, Any]], boot_roles: Any) -> List[str]:
    """Standing roles this account already runs: each workspace orchestrator it serves, configured rescuers, and
    enabled hc-boot roles."""
    cfg = cfg or {}
    runtime = cfg.get("runtime") or {}
    served = [w for w in cfg.get("workspaces", []) if isinstance(w, dict)
              and (runtime.get("single_user") or w.get("id") == cfg.get("local_owner"))]
    names = [str(w.get("orchestrator") or "") for w in served] + [str(n) for n in runtime.get("rescuers") or ()]
    names += sorted(str(n) for n in boot_roles or ())
    return [n for n in dict.fromkeys(names) if ROLE_ID_RE.fullmatch(n)]


def _boot_roles(env: Any) -> Dict[str, Dict[str, Any]]:
    import herdr_recovery

    try:
        fd = os.open(env.paths.home, _DIR)
    except OSError:
        return {}
    try:
        return herdr_recovery._boot_roles(fd, env.uid)
    finally:
        os.close(fd)


def _wake_guard_enabled(env: Any) -> Optional[bool]:
    """Is the Playbook that drives the ladder switched on? None when neither the DB nor workspace snapshot can say."""
    import contextlib
    import sqlite3

    import steer_presets

    try:
        with contextlib.closing(sqlite3.connect(env.paths.db.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.execute("SELECT 1 FROM meta LIMIT 1")
            return bool(steer_presets.read_stored_presets(conn)[WAKE_GUARD]["enabled"])
    except (OSError, sqlite3.Error, KeyError):
        pass
    # Workspace accounts are isolated from the operator's desk.db; read the non-secret boolean exported to their
    # own steer-cards.json snapshot (strictly O_NOFOLLOW, workspace-scoped).
    try:
        import steer_cli

        _user, caller_biz = steer_cli.resolve_caller_identity()
        if caller_biz is not None:
            raw_snap_dir = (env.environ or {}).get("STEER_SNAPSHOT_DIR")
            snap_dir = Path(raw_snap_dir) if raw_snap_dir else steer_cli.DEFAULT_SNAPSHOT_BASE_DIR
            snap = steer_cli.read_business_snapshot(caller_biz, snapshot_base_dir=snap_dir)
            val = snap.get("wake_guard_enabled") if isinstance(snap, dict) else None
            if isinstance(val, bool):
                return val
    except Exception:
        pass
    return None


def _launch_check(check: Any, role_id: str, boot: Dict[str, Dict[str, Any]], agents: Optional[Dict[str, Any]],
                  home: Path) -> Dict[str, Any]:
    import herdr_recovery

    cid = f"role.{role_id}.launch"
    manifest = boot.get(role_id)
    if manifest is not None:
        env = manifest.get("env") if isinstance(manifest.get("env"), dict) else {}
        launched = herdr_recovery._launch(manifest.get("argv"), env, home)
        if launched is None:
            return check(cid, "warn", "its hc-boot role does not launch a supported agent CLI",
                         "point the hc-boot role at claude, codex or agy")
        kind, account, _ = launched
        var = herdr_recovery.ACCOUNT_VARS.get(kind) if account else None
        return check(cid, "pass", f"hc-boot launches {kind}" + (f" ({var})" if var else ""))
    if agents is None:
        return check(cid, "warn", "unverified: no hc-boot role, and hc could not list terminals", "check hc ls, then rerun")
    live = agents.get(role_id)
    if isinstance(live, dict) and live.get("state") not in (None, "unknown"):
        return check(cid, "pass", f"live hc terminal ({live.get('app') or 'agent'}); no hc-boot role")
    return check(cid, "warn", "no launch binding: no hc-boot role and no live hc terminal with this name",
                 f"start it under this exact name (hc run --bg --name {role_id} <agent>), or add it to hc-boot")


def doctor_checks(env: Any) -> List[Dict[str, Any]]:
    """roles (the directory), then per role: role.<id> (both files readable, complete and naming this role),
    role.<id>.wake (an enabled wake schedule) and role.<id>.launch (a launch binding; its JSON row carries the
    generated prompt). A standing role without a directory is a warning. Nothing set up at all is a quiet pass:
    the contract is optional. Read only."""
    import steer_guards
    import steer_setup

    check = steer_setup.check
    root = roles_root(env.paths.home, env.environ)
    shown = env.paths.show(root)
    try:
        names = list_role_ids(root, env.uid)
    except RoleError as exc:
        if str(exc) == "missing":
            return [check("roles", "pass", f"role contract not set up (optional): no {shown}")]
        return [check("roles", "fail", f"{shown} is {exc}", f"make it your own directory: chmod go-w {shown}")]
    cfg, _ = steer_setup.load_config_for_doctor(env)
    boot = _boot_roles(env)
    try:
        agents = steer_guards.agent_states(cfg or {}, details=True)
    except (OSError, ValueError):
        agents = None
    workspaces = {str(w.get("id")) for w in (cfg or {}).get("workspaces", []) if isinstance(w, dict)}
    guard = _wake_guard_enabled(env)
    out = [check("roles", "pass", f"{len(names)} role{'' if len(names) == 1 else 's'} under {shown}")]
    for name in names:
        role = read_role(root, name, env.uid)
        cid = f"role.{name}" if ROLE_ID_RE.fullmatch(name) else "role.unnamed"
        problems = list(role["problems"])
        if not problems and cfg is not None and role["workspace"] not in workspaces:
            problems.append("role.md names a workspace that is not in the Steer config")
        if problems:
            out.append(check(cid, "fail", f"Check {name if cid != 'role.unnamed' else 'this role'} handoff: "
                             + "; ".join(problems), f"fix {ROLE_FILE} and {CHECKPOINT_FILE} in its directory ({SETUP_FIX})"))
            continue
        notes, fixes = [], []
        if role["extra_checkpoints"]:
            notes.append(f"{len(role['extra_checkpoints'])} other checkpoint file(s) beside the one fixed {CHECKPOINT_FILE}")
        if role["role_lines"] > ROLE_LINE_BUDGET:
            notes.append(f"{ROLE_FILE} is {role['role_lines']} lines (keep it near 40)")
        if notes:
            fixes.append(f"keep one {CHECKPOINT_FILE}, replaced in place, and a short {ROLE_FILE}")
        if _IDLE_TASK_RE.match(role["task"]) and not role["blocker"] and (role["pause_until"] or 0) <= time.time():
            notes.append("Task describes an empty queue in words, so Steer counts it as unfinished work and wakes the role")
            fixes.append("with nothing to do, write exactly `- Task: none`; to wait, name the card in Blocker or set Pause until")
        task = role["task"] or "empty queue"
        if notes:
            out.append(check(cid, "warn", f"handoff readable ({task}), but " + "; ".join(notes), "; ".join(fixes)))
        else:
            out.append(check(cid, "pass", f"handoff ready: {ROLE_FILE} and {CHECKPOINT_FILE} name this role ({task})"))
        if role["window"] is None:
            out.append(check(f"{cid}.wake", "warn", "wake schedule off: role.md has no work window, so a stalled session is never woken",
                             "add a line such as `- Work window: weekdays 09:00-18:00` to role.md"))
        elif guard is not True:
            out.append(check(f"{cid}.wake", "warn",
                             ("the Blocked agents Playbook is off, so no wake is sent" if guard is False
                              else "unverified: the Steer database could not say whether the wake runs"),
                             "turn on Blocked agents under System > Playbooks > Built-in playbooks"))
        else:
            wake = role["wake"]
            out.append(check(f"{cid}.wake", "pass", f"wake on: {window_label(role['window'])}, checked every "
                             f"{wake['check']}m, silent wake after {wake['stall']}m idle"))
        row = _launch_check(check, name, boot, agents, env.paths.home)
        row["prompt"] = launch_prompt(name, root / name, home=env.paths.home)
        out.append(row)
    for name in standing_names(cfg, boot):
        if name not in names:
            out.append(check(f"role.{name}", "warn", "standing role without a role directory: a restart resumes without a handoff",
                             f"create {shown}/{name} with {ROLE_FILE} and {CHECKPOINT_FILE} ({SETUP_FIX})"))
    return out
