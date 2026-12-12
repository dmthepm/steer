"""workspace_retire.py: `steer workspace retire|restore`, taking one workspace out of Steer's config and back.

Retiring changes the config file and nothing that holds history: the workspace's cards, threads and History stay
readable, and become read-only once Steer restarts on the new config (desk_d.live_owner).

Everything is bound to the state Steer itself serves: the config Steer reads first (STEER_CONFIG, else
<state dir>/steer.config.json), its database <state dir>/desk.db, and the Playbooks file it runs. A check that cannot
run is a blocker, never a warning. Retire and restore hold one lock (<state dir>/retired-workspaces/.lock), so two
never interleave. `--apply` writes a pending record before it changes anything, then in one write transaction on
desk.db re-checks that nothing is owed and installs a fence: triggers that refuse any new card, answer or delivery
for the workspace from any process, including a server still running on the old config. It then resolves the
workspace's living Alerts (bound to each Alert's exact owner) and publishes the config. Any failure puts every step
back. A record left by an interrupted run is recovered by the next retire or restore. The record also tells the
fleet probe and the blocked-agent guard which leftover terminals belong to a retired workspace.
"""

from __future__ import annotations

import contextlib
import copy
import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import steer_config
import steer_paths

RECORD_SCHEMA = "steer-workspace-retire.v3"
RECORD_DIRNAME = "retired-workspaces"
LOCK_NAME = ".lock"
MAX_RECORD_BYTES = 1024 * 1024
# The full Alert rows a retire resolves are kept in desk.db (meta), written in the same transaction as the fence, so
# the record holds only ids, owners and keys and stays far below MAX_RECORD_BYTES whatever the Alerts say.
SNAPSHOT_META_PREFIX = "workspace_retire_alerts:"
LIST_MAX = 12
PENDING_DELIVERY_STATES = ("queued", "sending", "held", "uncertain")
PENDING_FILE_STATES = ("queued", "sending", "stored", "uncertain")
_RECORD_NAME_RE = re.compile(r"([a-z][a-z0-9-]{0,23})\.json")
_BLOCKED_KEY_RE = re.compile(r"agent:([a-z0-9][a-z0-9-]{0,63}):blocked")
# steer_guards.role_down_key: a verbatim role, or a readable prefix plus a 24-hex digest of a role too long to carry.
_DOWN_KEY_RE = re.compile(r"agent:([a-z][a-z0-9-]{0,23}):(?:[a-z0-9][a-z0-9._-]{0,63}|[a-z0-9._-]{1,64}:[0-9a-f]{24}):down")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)


class RetireError(ValueError):
    """A plain-words refusal."""


# ---- where things live


def config_path() -> Path:
    """The config file Steer reads first: STEER_CONFIG when set, else <state dir>/steer.config.json."""
    env = str(os.environ.get("STEER_CONFIG") or "").strip()
    return Path(env) if env else steer_paths.state_dir() / "steer.config.json"


def db_path() -> Path:
    """The database Steer serves: <state dir>/desk.db, as desk_d.DEFAULT_DB and the service units use."""
    return steer_paths.state_dir() / "desk.db"


def record_dir(state_dir: Optional[Path] = None) -> Path:
    return Path(state_dir or steer_paths.state_dir()) / RECORD_DIRNAME


def retired_ids(live: Iterable[str] = (), state_dir: Optional[Path] = None) -> frozenset:
    """Ids with a retire record and no entry in today's config. Only a private record dir owned by this account
    counts; a restored workspace's record is renamed away."""
    try:
        fd = os.open(record_dir(state_dir), _DIR_FLAGS)
    except OSError:
        return frozenset()
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            return frozenset()
        names = os.listdir(fd)
    except OSError:
        return frozenset()
    finally:
        os.close(fd)
    live_set = set(live)
    return frozenset(m.group(1) for n in names if (m := _RECORD_NAME_RE.fullmatch(n)) and m.group(1) not in live_set)


def terminal_workspace(name: str, ids: Iterable[str]) -> Optional[str]:
    """The workspace a terminal name belongs to: the longest id it equals or starts with followed by '-'."""
    low = str(name or "")
    hits = [i for i in ids if low == i or low.startswith(i + "-")]
    return max(hits, key=len) if hits else None


def retired_terminal_check(live: Iterable[str], state_dir: Optional[Path] = None):
    """A predicate: does this terminal name belong to a retired workspace (and not to a live one sharing a prefix)?"""
    live_set = set(live)
    retired = retired_ids(live_set, state_dir)
    if not retired:
        return lambda _name: False
    ids = live_set | retired
    return lambda name: terminal_workspace(name, ids) in retired


# ---- file custody: every read and write goes through a no-follow descriptor whose owner and mode were checked


def _open_dir(path: Path, label: str, *, private: bool, dir_fd: Optional[int] = None, create: bool = False,
              root_ok: bool = False) -> int:
    if create:
        try:
            os.mkdir(path, 0o700, dir_fd=dir_fd)
        except FileExistsError:
            pass
    try:
        fd = os.open(path, _DIR_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise RetireError(f"{label} does not exist") from None
        raise RetireError(f"{label} is not a plain directory ({exc.strerror})") from None
    st = os.fstat(fd)
    bad = None
    if st.st_uid != os.getuid() and not (root_ok and st.st_uid == 0):
        bad = "is not owned by this account"
    elif private and st.st_mode & 0o077:
        bad = "must be private to this account (0700)"
    elif st.st_mode & 0o022:
        bad = "must not be group- or world-writable"
    if bad:
        os.close(fd)
        raise RetireError(f"{label} {bad}; nothing was changed")
    return fd


def _read_file(dfd: int, leaf: str, label: str, *, private: bool, limit: int) -> bytes:
    try:
        fd = os.open(leaf, _READ_FLAGS, dir_fd=dfd)
    except FileNotFoundError:
        raise  # the caller's to read
    except OSError as exc:
        raise RetireError(f"{label} is not a plain file ({exc.strerror}); nothing was changed") from None
    try:
        st = os.fstat(fd)
        bad = None
        if not stat.S_ISREG(st.st_mode):
            bad = "is not a regular file"
        elif st.st_uid != os.getuid():
            bad = "is not owned by this account"
        elif private and st.st_mode & 0o077:
            bad = "must be private to this account (0600)"
        elif st.st_mode & 0o022:
            bad = "must not be group- or world-writable"
        elif not 0 < st.st_size <= limit:
            bad = f"size is out of bounds (1..{limit} bytes)"
        if bad:
            raise RetireError(f"{label} {bad}; nothing was changed")
        chunks, total = [], 0
        while chunk := os.read(fd, 65536):
            total += len(chunk)
            if total > limit:
                raise RetireError(f"{label} grew past {limit} bytes while being read")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _write_file(dfd: int, leaf: str, data: bytes, *, exclusive: bool = False,
                expect_sha: Optional[str] = None, limit: int = MAX_RECORD_BYTES) -> None:
    """Publish `data` as dfd/leaf, 0600, atomically. exclusive: fail if leaf exists (a hard link never replaces).
    expect_sha: the current file must still hash to this, checked under the same directory descriptor."""
    tmp = f".{leaf}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600,
                 dir_fd=dfd)
    try:
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        if expect_sha is not None and _sha(_read_file(dfd, leaf, leaf, private=False, limit=limit)) != expect_sha:
            raise RetireError(f"{leaf} changed while this ran; nothing was changed")
        if exclusive:
            try:
                os.link(tmp, leaf, src_dir_fd=dfd, dst_dir_fd=dfd)
            except FileExistsError:
                raise RetireError(f"{leaf} already exists; nothing was changed") from None
        else:
            os.replace(tmp, leaf, src_dir_fd=dfd, dst_dir_fd=dfd)
        os.fsync(dfd)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=dfd)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Config:
    """Steer's config file, read once through a checked descriptor of its directory."""

    def __init__(self) -> None:
        self.path = config_path()
        self.dfd = _open_dir(self.path.parent, "config directory", private=False, root_ok=True)
        try:
            self.data = _read_file(self.dfd, self.path.name, "config file", private=False,
                                   limit=steer_config.MAX_CONFIG_BYTES)
        except FileNotFoundError:
            os.close(self.dfd)
            raise RetireError(f"no config file at {self.path}; Steer is running on its built-in or repo profile config, "
                              "so there is no workspace list to change (run `steer init` first)") from None
        except BaseException:
            os.close(self.dfd)
            raise
        try:
            self.raw = json.loads(self.data.decode("utf-8"))
            if not isinstance(self.raw, dict):
                raise ValueError("config root must be a JSON object")
            self.cfg = steer_config.validate_config(copy.deepcopy(self.raw))
        except (UnicodeDecodeError, ValueError) as exc:
            os.close(self.dfd)
            raise RetireError(f"today's config does not validate ({exc}); fix it first") from None

    def sync(self) -> None:
        """Make the config directory durable: a rename in it counts only once this succeeds."""
        try:
            os.fsync(self.dfd)
        except OSError as exc:
            raise RetireError(f"the config directory could not be synced to disk ({exc.strerror or exc}); the record and "
                              "the fence are kept: run the same command again once the disk is healthy") from None

    def publish(self, new_data: bytes) -> None:
        _write_file(self.dfd, self.path.name, new_data, expect_sha=_sha(self.data), limit=steer_config.MAX_CONFIG_BYTES)

    def close(self) -> None:
        os.close(self.dfd)


@contextlib.contextmanager
def _locked() -> Iterator[int]:
    """Serialize retire and restore: yields the checked record dir descriptor while holding its lock."""
    sdfd = _open_dir(steer_paths.state_dir(), "state dir", private=False)
    try:
        rdfd = _open_dir(Path(RECORD_DIRNAME), "retire record dir", private=True, dir_fd=sdfd, create=True)
    finally:
        os.close(sdfd)
    try:
        lfd = os.open(LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=rdfd)
        try:
            try:
                fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RetireError("another workspace retire or restore is running; nothing was changed") from None
            yield rdfd
        finally:
            os.close(lfd)
    finally:
        os.close(rdfd)


def _read_record(rdfd: int, name: str) -> Optional[Dict[str, Any]]:
    try:
        data = _read_file(rdfd, f"{name}.json", f"retire record for {name}", private=True, limit=MAX_RECORD_BYTES)
    except FileNotFoundError:
        return None
    try:
        record = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RetireError(f"retire record for {name} is unreadable; nothing was changed") from None
    if (not isinstance(record, dict) or record.get("schema") != RECORD_SCHEMA or record.get("workspace") != name
            or record.get("state") not in ("pending", "applied") or not isinstance(record.get("alerts"), list)):
        raise RetireError(f"retire record for {name} is not one this Steer wrote; nothing was changed")
    if record.get("config_path") != str(config_path()):
        raise RetireError(f"retire record for {name} names another config file than the one Steer reads "
                          f"({config_path()}); nothing was changed")
    return record


def _record_bytes(record: Dict[str, Any]) -> bytes:
    return (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _retire_record(rdfd: int, name: str) -> str:
    kept = f"{name}.restored-{_now().replace(':', '')}-{secrets.token_hex(2)}.json"
    os.rename(f"{name}.json", kept, src_dir_fd=rdfd, dst_dir_fd=rdfd)
    os.fsync(rdfd)
    return kept


# ---- the config change


def _positions(raw: Dict[str, Any], name: str) -> Tuple[Optional[int], List[int]]:
    """Where `name` sits in the raw config: its workspace entry and its routine sources. Ids are matched exactly on
    the validated config, which keeps the raw file's order one for one, so the raw spelling is never folded here."""
    cfg = steer_config.validate_config(copy.deepcopy(raw))
    ws_idx = next((i for i, w in enumerate(cfg["workspaces"]) if w["id"] == name), None)
    has_routines = isinstance(raw.get("runtime"), dict) and isinstance(raw["runtime"].get("routines"), list)
    routines = [i for i, r in enumerate(cfg["runtime"].get("routines") or []) if r["owner"] == name] if has_routines else []
    return ws_idx, routines


def _without(raw: Dict[str, Any], ws_idx: int, routines: List[int]) -> Dict[str, Any]:
    out = copy.deepcopy(raw)
    del out["workspaces"][ws_idx]
    if routines:
        out["runtime"]["routines"] = [r for i, r in enumerate(out["runtime"]["routines"]) if i not in routines]
    return out


def _dump(raw: Dict[str, Any]) -> bytes:
    return (json.dumps(raw, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


# ---- the database: obligations, alerts, the fence


def _require_db() -> Path:
    path = db_path()
    if not path.is_file() or path.is_symlink():
        raise RetireError(f"Steer's database is not at {path}; owed replies and deliveries are checked there, so "
                          "nothing can be retired or restored without it")
    return path


def _obligations(conn: sqlite3.Connection, name: str) -> Dict[str, Any]:
    import deck_views  # type: ignore

    doc = deck_views.load_owed(conn, now_dt=dt.datetime.now(dt.timezone.utc), owner=name)
    out: Dict[str, Any] = {"owed": [{"code": e["code"], "kind": e["kind"], "subject": e["subject"]} for e in doc.get("owed", [])],
                           "owed_complete": doc.get("complete") is not False, "pending": []}
    for table, states in (("deliveries", PENDING_DELIVERY_STATES), ("attachment_deliveries", PENDING_FILE_STATES)):
        ph = ",".join("?" for _ in states)
        out["pending"] += [
            {"id": r["id"], "code": r["code"], "target": r["target_agent"], "status": r["status"]}
            for r in conn.execute(
                f"SELECT q.id, q.target_agent, q.status, (SELECT code FROM items WHERE id = q.item_id) AS code "
                f"FROM {table} q WHERE q.status IN ({ph}) AND (q.owner = ? OR EXISTS "
                f"(SELECT 1 FROM items i WHERE i.id = q.item_id AND i.owner = ?)) ORDER BY q.id",
                (*states, name, name))
        ]
    return out


def _alert_live(meta_json: Any) -> bool:
    try:
        meta = json.loads(meta_json or "{}")
    except ValueError:
        return True
    return not (isinstance(meta, dict) and meta.get("severity") == "resolved")


def _live_alerts(conn: sqlite3.Connection, name: str, system_owner: str, ids: Iterable[str]) -> List[sqlite3.Row]:
    """The workspace's own open living Alerts, the System-owned blocked-agent Alerts for its terminals, and the
    System-owned down Alerts for its standing roles, each with its exact owner: (owner, alert_key) is unique, so
    nothing is reselected by code or key alone."""
    rows = [r for r in conn.execute("SELECT * FROM items WHERE owner = ? AND status = 'open' AND alert_key IS NOT NULL "
                                    "ORDER BY id", (name,)) if _alert_live(r["alert_meta_json"])]
    for r in conn.execute("SELECT * FROM items WHERE owner = ? AND alert_key LIKE 'agent:%:blocked' ORDER BY id",
                          (system_owner,)):
        m = _BLOCKED_KEY_RE.fullmatch(str(r["alert_key"]))
        if m and terminal_workspace(m.group(1), ids) == name and _alert_live(r["alert_meta_json"]):
            rows.append(r)
    for r in conn.execute("SELECT * FROM items WHERE owner = ? AND alert_key LIKE 'agent:%:down' ORDER BY id",
                          (system_owner,)):
        m = _DOWN_KEY_RE.fullmatch(str(r["alert_key"]))
        if m and m.group(1) == name and _alert_live(r["alert_meta_json"]):
            rows.append(r)
    return rows


def _fence_names(name: str) -> List[str]:
    base = "steer_retire_fence_" + name.replace("-", "_")
    return [f"{base}_{part}" for part in ("items_insert", "items_owner", "items_decide", "deliveries", "files",
                                          "deliveries_requeue", "files_requeue")]


def _install_fence(conn: sqlite3.Connection, name: str) -> None:
    """Triggers that refuse every new obligation to `name` from any writer. `name` matched WORKSPACE_ID_RE, so it is a
    safe literal. Expiry, folding and reads are untouched; an operator answer, a new card or a delivery is refused.
    A delivery or file of the workspace never moves back to queued or on to sending (retry, retry-all, a claim): that
    row is skipped (RAISE(IGNORE)), so a bulk retry or a claim sweep still serves every other workspace."""
    if not steer_config.WORKSPACE_ID_RE.fullmatch(name):
        raise RetireError(f"{name!r} is not a workspace id")
    lit = f"'{name}'"
    stop = f"SELECT RAISE(ABORT, 'workspace {name} is retired from Steer; restart Steer or restore it');"
    n = _fence_names(name)
    for sql in (
        f'CREATE TRIGGER "{n[0]}" BEFORE INSERT ON items WHEN NEW.owner = {lit} BEGIN {stop} END',
        f'CREATE TRIGGER "{n[1]}" BEFORE UPDATE OF owner ON items WHEN NEW.owner = {lit} AND OLD.owner IS NOT {lit} BEGIN {stop} END',
        f'CREATE TRIGGER "{n[2]}" BEFORE UPDATE OF decision_id ON items WHEN OLD.owner = {lit} '
        f'AND OLD.decision_id IS NULL AND NEW.decision_id IS NOT NULL BEGIN {stop} END',
        f'CREATE TRIGGER "{n[3]}" BEFORE INSERT ON deliveries WHEN NEW.owner = {lit} OR EXISTS '
        f'(SELECT 1 FROM items WHERE id = NEW.item_id AND owner = {lit}) BEGIN {stop} END',
        f'CREATE TRIGGER "{n[4]}" BEFORE INSERT ON attachment_deliveries WHEN NEW.owner = {lit} OR EXISTS '
        f'(SELECT 1 FROM items WHERE id = NEW.item_id AND owner = {lit}) BEGIN {stop} END',
        f'CREATE TRIGGER "{n[5]}" BEFORE UPDATE OF status ON deliveries WHEN NEW.status IN (\'queued\', \'sending\') '
        f'AND OLD.status IS NOT NEW.status AND (NEW.owner = {lit} OR EXISTS '
        f'(SELECT 1 FROM items WHERE id = NEW.item_id AND owner = {lit})) BEGIN SELECT RAISE(IGNORE); END',
        f'CREATE TRIGGER "{n[6]}" BEFORE UPDATE OF status ON attachment_deliveries WHEN NEW.status IN (\'queued\', \'sending\') '
        f'AND OLD.status IS NOT NEW.status AND (NEW.owner = {lit} OR EXISTS '
        f'(SELECT 1 FROM items WHERE id = NEW.item_id AND owner = {lit})) BEGIN SELECT RAISE(IGNORE); END',
    ):
        conn.execute(sql)


def _drop_fence(conn: sqlite3.Connection, name: str) -> None:
    for trig in _fence_names(name):
        conn.execute(f'DROP TRIGGER IF EXISTS "{trig}"')


def _put_back_alerts(conn: sqlite3.Connection, name: str) -> None:
    """Undo a resolve: each Alert row goes back to its snapshot (kept in meta), bound to its id, exact owner and key,
    and only while it still reads resolved (an Alert a monitor raised again since is newer and is left alone)."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (SNAPSHOT_META_PREFIX + name,)).fetchone()
    snapshots = json.loads(row[0]) if row is not None else []
    for snap in snapshots:
        row = conn.execute("SELECT alert_meta_json FROM items WHERE id = ? AND owner = ? AND alert_key = ?",
                           (snap["id"], snap["owner"], snap["alert_key"])).fetchone()
        if row is None or _alert_live(row[0]):
            continue
        cols = [c for c in snap if c != "id"]
        conn.execute(f"UPDATE items SET {', '.join(f'{c} = ?' for c in cols)} WHERE id = ? AND owner = ? AND alert_key = ?",
                     [snap[c] for c in cols] + [snap["id"], snap["owner"], snap["alert_key"]])


def _undo_in_db(daemon: Any, name: str, *, put_back: bool) -> None:
    """One transaction: put the Alerts back (when the retire is being undone), lift the fence, forget the snapshots."""
    conn = daemon.conn
    conn.execute("BEGIN IMMEDIATE")
    try:
        if put_back:
            _put_back_alerts(conn, name)
        _drop_fence(conn, name)
        conn.execute("DELETE FROM meta WHERE key = ?", (SNAPSHOT_META_PREFIX + name,))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _daemon() -> Any:
    import steer_cli

    desk_d = steer_cli._import_local_desk_d()
    return desk_d.DeskDaemon(db_path=_require_db())


def _recover(rdfd: int, name: str, conf: _Config, daemon: Any) -> Optional[str]:
    """Finish or undo a run that stopped part way. Returns what was done, or None when there is no record."""
    record = _read_record(rdfd, name)
    if record is None:
        return None
    # The config visible now may come from a rename whose directory sync failed. Nothing is finished, rolled back or
    # released (record, fence, snapshots) until that directory is durable; a failing sync refuses and keeps it all.
    conf.sync()
    present = _positions(conf.raw, name)[0] is not None
    sha = _sha(conf.data)
    if present and record["state"] == "pending":
        if sha != record.get("config_before_sha256"):
            raise RetireError(f"an interrupted retire of {name} left a record, and the config has changed since; "
                              "check the config, then move the record aside by hand")
        _undo_in_db(daemon, name, put_back=True)
        os.unlink(f"{name}.json", dir_fd=rdfd)
        os.fsync(rdfd)
        return "rolled-back"
    if present:  # restored but not finished, or put back by hand: lift the fence and keep the record aside
        _undo_in_db(daemon, name, put_back=False)
        _retire_record(rdfd, name)
        return "cleared"
    if record["state"] == "pending":
        if sha != record.get("config_after_sha256"):
            raise RetireError(f"an interrupted retire of {name} left a record that does not match the config; "
                              "check the config, then move the record aside by hand")
        record["state"] = "applied"
        _write_file(rdfd, f"{name}.json", _record_bytes(record))
        _forget_snapshots(daemon, name)
        return "finished"
    return "applied"


# ---- the plan (dry run)


def plan(name: str, *, playbooks_path: Optional[Path] = None) -> Dict[str, Any]:
    """Everything retiring `name` would touch, and every reason it cannot be applied yet. Never writes."""
    name = str(name or "")
    if not steer_config.WORKSPACE_ID_RE.fullmatch(name):
        raise RetireError(f"{name!r} is not a workspace id (lowercase, e.g. studio)")
    conf = _Config()
    try:
        return _plan(name, conf, playbooks_path)
    finally:
        conf.close()


def _plan(name: str, conf: _Config, playbooks_path: Optional[Path]) -> Dict[str, Any]:
    raw, cfg = conf.raw, conf.cfg
    idx, routine_idx = _positions(raw, name)
    if idx is None:
        if name in retired_ids(()):
            raise RetireError(f"{name} is already retired; `steer workspace restore {name}` puts it back")
        raise RetireError(f"{name} is not a workspace in {conf.path}; configured: {', '.join(w['id'] for w in cfg['workspaces'])}")
    ws = cfg["workspaces"][idx]
    system_owner = cfg.get("system_owner") or cfg["local_owner"]
    ids = [w["id"] for w in cfg["workspaces"]]
    blockers: List[Dict[str, str]] = []
    if name in (cfg["local_owner"], system_owner) or ws.get("kind") == "system":
        blockers.append({"what": "primary", "detail": f"{name} is the primary (System) workspace; Steer needs it",
                         "fix": "move local_owner to another workspace first, or keep this one"})
    else:
        try:
            steer_config.validate_config(_without(raw, idx, routine_idx))
        except ValueError as exc:
            blockers.append({"what": "config", "detail": f"the config without {name} would not validate ({exc})",
                             "fix": "fix the config by hand first"})

    path = _require_db()
    import steer_cli

    steer_cli._import_local_desk_d()
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        ob = _obligations(conn, name)
        open_cards = [{"code": r["code"], "kind": r["kind"], "subject": str(r["subject"] or "")[:120]} for r in conn.execute(
            "SELECT code, kind, subject FROM items WHERE owner = ? AND status = 'open' AND alert_key IS NULL "
            "ORDER BY created_at, id", (name,))]
        alerts = [{"code": r["code"], "owner": r["owner"], "key": r["alert_key"], "subject": str(r["subject"] or "")[:120]}
                  for r in _live_alerts(conn, name, system_owner, ids)]
    finally:
        conn.close()
    if ob["owed"] or not ob["owed_complete"]:
        blockers.append({"what": "owed", "detail": f"replies still owed to {name}: "
                         + ", ".join(f"{e['code']} ({e['subject']})" for e in ob["owed"][:LIST_MAX])
                         + ("" if ob["owed_complete"] else " (list cut at its cap; more are owed)"),
                         "fix": f"let {ws['orchestrator']} close them (`steer done CODE --proof ...`), or close them yourself"})
    if ob["pending"]:
        blockers.append({"what": "deliveries", "detail": f"{len(ob['pending'])} delivery(ies) to {name} not finished: "
                         + ", ".join(f"{p['code'] or '#' + str(p['id'])} to {p['target']} ({p['status']})" for p in ob["pending"][:LIST_MAX]),
                         "fix": "let them deliver, or dismiss them in Live > Needs you; check with `steer deliveries`"})
    import user_playbooks

    playbooks: List[str] = []
    try:
        playbooks = [str(s["id"]) for s in user_playbooks.load(cfg, playbooks_path) if s.get("workspace") == name]
    except (user_playbooks.PlaybookError, OSError) as exc:
        blockers.append({"what": "playbooks", "detail": f"the Playbooks file could not be read ({exc or 'unreadable'}), "
                         f"so it is not known whether a Playbook runs in {name}",
                         "fix": "`steer playbooks check`, fix the file, then try again"})
    if playbooks:
        blockers.append({"what": "playbooks", "detail": f"Playbooks that run in {name}: {', '.join(playbooks)}",
                         "fix": "move them to another workspace or delete them in playbooks.toml; an unknown workspace "
                                "there stops every Playbook"})

    routines = [raw["runtime"]["routines"][i] for i in routine_idx]
    rescuers = [r for r in cfg["runtime"].get("rescuers") or [] if terminal_workspace(r, ids) == name]
    stops = [
        f"new cards, answers and deliveries for {name}, refused by a fence in Steer's database from the moment of --apply",
        f"{ws['label']} orchestrator down / offline / unverified alerts on the System tile ({ws['orchestrator']} is no longer probed)",
        f"{ws['label']} bare-shell role alerts, and its Live > Teams row and focus entry",
        f"blocked-agent alerts for terminals named {name}-* (the guard stops watching them)",
        f"{ws['label']} standing-role down alerts (resolved at --apply; the guard forgets them)",
    ]
    if alerts:
        stops.append(f"{len(alerts)} living Alert(s) resolved at --apply: " + ", ".join(a["code"] for a in alerts))
    if routines:
        stops.append(f"{len(routines)} routine source(s) for {name} removed from runtime.routines")
    warnings = []
    if rescuers:
        warnings.append(f"runtime.rescuers names {', '.join(rescuers)}, which looks like a {name} terminal; it stays configured")
    return {
        "ok": not blockers,
        "dry_run": True,
        "workspace": {"id": name, "label": ws["label"], "letter": ws["letter"], "orchestrator": ws["orchestrator"]},
        "config_path": str(conf.path),
        "config_sha256": _sha(conf.data),
        "db": str(path),
        "config_change": {"remove_workspace": name, "remove_routines": len(routines),
                          "remaining": [w for w in ids if w != name]},
        "open_cards": open_cards,
        "open_alerts": alerts,
        "owed": ob["owed"],
        "pending_deliveries": ob["pending"],
        "playbooks": playbooks,
        "stops": stops,
        "blockers": blockers,
        "warnings": warnings,
        "record": str(record_dir() / f"{name}.json"),
        "follow_up": _follow_up(name, ws["orchestrator"], retire=True),
        "undo": f"steer workspace restore {name}",
    }


def _follow_up(name: str, orch: str, *, retire: bool) -> List[str]:
    steps = ["Restart Steer so the server and its System tile load the new config "
             "(`systemctl --user restart steer.service` on a systemd install)"]
    if retire:
        steps += ["Verify the remaining mapping: `steer doctor --phase herdr` and `hc ls`",
                  f"Close {orch} and other {name}-* terminals once their work is collected"]
    else:
        steps += [f"Start {orch} again if it is not running, then `steer doctor --phase herdr`"]
    return steps


def _refusal(p: Dict[str, Any]) -> RetireError:
    return RetireError("not retired; nothing was changed:\n"
                       + "\n".join(f"  - {b['detail']}\n    fix: {b['fix']}" for b in p["blockers"]))


# ---- apply and restore


def apply(name: str, *, playbooks_path: Optional[Path] = None) -> Dict[str, Any]:
    name = str(name or "")
    if not steer_config.WORKSPACE_ID_RE.fullmatch(name):
        raise RetireError(f"{name!r} is not a workspace id (lowercase, e.g. studio)")
    with _locked() as rdfd:
        conf = _Config()
        daemon = _daemon()
        try:
            recovered = _recover(rdfd, name, conf, daemon)
            if recovered == "finished":
                return {"ok": True, "dry_run": False, "applied": True, "finished": True, "workspace": {"id": name},
                        "undo": f"steer workspace restore {name}"}
            if recovered == "applied":
                raise RetireError(f"{name} is already retired; `steer workspace restore {name}` puts it back")
            if recovered is not None:  # an interrupted run was put back; read the config again
                conf.close()
                conf = _Config()
            p = _plan(name, conf, playbooks_path)
            if p["blockers"]:
                raise _refusal(p)
            return _apply_locked(name, rdfd, conf, daemon, p)
        finally:
            daemon.close()
            conf.close()


def _apply_locked(name: str, rdfd: int, conf: _Config, daemon: Any, p: Dict[str, Any]) -> Dict[str, Any]:
    raw = conf.raw
    idx, routine_idx = _positions(raw, name)
    new_data = _dump(_without(raw, idx, routine_idx))
    steer_config.validate_config(json.loads(new_data.decode("utf-8")))
    cfg = conf.cfg
    system_owner = cfg.get("system_owner") or cfg["local_owner"]
    ids = [w["id"] for w in cfg["workspaces"]]
    record: Dict[str, Any] = {
        "schema": RECORD_SCHEMA, "workspace": name, "state": "pending", "retired_at": _now(),
        "config_path": str(conf.path), "config_before": conf.data.decode("utf-8"),
        "config_before_sha256": _sha(conf.data), "config_after_sha256": _sha(new_data),
        "workspace_index": idx, "workspace_entry": raw["workspaces"][idx],
        "routines": [[i, raw["runtime"]["routines"][i]] for i in routine_idx], "alerts": [],
    }
    conn = daemon.conn
    # The final check and the fence are one write transaction: no writer can add an obligation between them, and
    # after it every writer, whatever config it loaded, is refused one.
    conn.execute("BEGIN IMMEDIATE")
    try:
        ob = _obligations(conn, name)
        if ob["owed"] or ob["pending"] or not ob["owed_complete"]:
            p = {**p, "blockers": [{"what": "owed", "detail": "a reply or delivery for " + name + " appeared during the check: "
                                    + ", ".join(e["code"] for e in ob["owed"] + ob["pending"] if e.get("code")),
                                    "fix": "let it finish, then run it again"}]}
            raise _refusal(p)
        rows = [dict(r) for r in _live_alerts(conn, name, system_owner, ids)]
        record["alerts"] = [{k: r[k] for k in ("id", "owner", "alert_key", "code")} for r in rows]
        data = _record_bytes(record)
        # Both states of the record are this size; one that recovery could not read is refused before any change.
        if len(_record_bytes({**record, "state": "applied"})) > MAX_RECORD_BYTES:
            raise RetireError(f"the retire record would be {len(data)} bytes, over the {MAX_RECORD_BYTES}-byte limit "
                              "restore reads; nothing was changed")
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (SNAPSHOT_META_PREFIX + name, json.dumps(rows)))
        _write_file(rdfd, f"{name}.json", data, exclusive=True)
        try:
            _install_fence(conn, name)
            conn.execute("COMMIT")
        except BaseException:
            os.unlink(f"{name}.json", dir_fd=rdfd)
            raise
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    try:
        resolved = _resolve_alerts(daemon, rows, p["workspace"]["label"])
    except BaseException as exc:
        _roll_back(daemon, rdfd, name)
        raise RetireError(f"retire failed part way ({exc if isinstance(exc, RetireError) else type(exc).__name__}); "
                          "everything was put back") from None
    try:
        conf.publish(new_data)
    except BaseException as exc:
        # The rename may have happened even though publish failed (a directory fsync after it, say). Look at the
        # config before touching the record or the fence: only a config that is still the old one is rolled back.
        try:
            now = _Config()
            current = now.data
            now.close()
        except RetireError:
            current = None
        if current is not None and _sha(current) == record["config_before_sha256"]:
            _roll_back(daemon, rdfd, name)
            raise RetireError(f"retire failed part way ({type(exc).__name__}); everything was put back") from None
        raise RetireError(f"the config change for {name} may not be on disk yet ({type(exc).__name__}). The record, the "
                          f"fence and the resolved Alerts are kept: run `steer workspace retire {name} --apply` again to "
                          f"finish, or `steer workspace restore {name}` to undo") from None
    record["state"] = "applied"
    _write_file(rdfd, f"{name}.json", _record_bytes(record))
    _forget_snapshots(daemon, name)
    return {**p, "ok": True, "dry_run": False, "applied": True, "resolved_alerts": resolved}


def _roll_back(daemon: Any, rdfd: int, name: str) -> None:
    """Undo a retire whose config was never changed: Alerts and fence first, the record last, so a failure here
    still leaves a pending record that the next retire or restore rolls back."""
    _undo_in_db(daemon, name, put_back=True)
    os.unlink(f"{name}.json", dir_fd=rdfd)
    os.fsync(rdfd)


def _forget_snapshots(daemon: Any, name: str) -> None:
    """Once the retire is applied the Alert snapshots are not needed; a failure here leaves a harmless meta row that
    restore clears."""
    with contextlib.suppress(sqlite3.Error):
        with daemon.conn:
            daemon.conn.execute("DELETE FROM meta WHERE key = ?", (SNAPSHOT_META_PREFIX + name,))


def _resolve_alerts(daemon: Any, snapshots: List[Dict[str, Any]], label: str) -> List[str]:
    """Resolve each Alert by its exact (owner, alert_key), checking it is still the row that was snapshotted."""
    done: List[str] = []
    for snap in snapshots:
        row = daemon.conn.execute("SELECT id FROM items WHERE owner = ? AND alert_key = ?",
                                  (snap["owner"], snap["alert_key"])).fetchone()
        if row is None or row["id"] != snap["id"]:
            raise RetireError(f"Alert {snap['code']} changed during the check")
        daemon.upsert_alert_item(
            owner=snap["owner"], alert_key=snap["alert_key"], subject=str(snap["subject"] or "Alert"),
            body=f"Resolved: the {label} workspace was retired from Steer.",
            alert_meta={"alert_key": snap["alert_key"], "severity": "resolved"}, urgency="normal")
        done.append(str(snap["code"]))
    return done


def restore(name: str) -> Dict[str, Any]:
    """Put a retired workspace back. When the config is exactly what retire wrote, the prior file comes back byte for
    byte; when it has changed since, the workspace entry and its routine sources go back into today's file. An
    interrupted retire is rolled back instead. The fence comes down in every case."""
    name = str(name or "")
    if not steer_config.WORKSPACE_ID_RE.fullmatch(name):
        raise RetireError(f"{name!r} is not a workspace id")
    with _locked() as rdfd:
        conf = _Config()
        daemon = _daemon()
        try:
            record = _read_record(rdfd, name)
            if record is None:
                raise RetireError(f"no retire record for {name} in {record_dir()}; nothing to restore")
            entry = record.get("workspace_entry") or {}
            follow = _follow_up(name, str(entry.get("orchestrator") or f"{name}-orchestrator"), retire=False)
            done = _recover(rdfd, name, conf, daemon)
            if done in ("rolled-back", "cleared"):
                return {"ok": True, "workspace": name, "config_path": str(conf.path), "mode": done,
                        "record": None, "follow_up": follow}
            record = _read_record(rdfd, name) or record
            if _sha(conf.data) == record.get("config_after_sha256"):
                new_data = str(record["config_before"]).encode("utf-8")
                mode = "exact"
            else:
                merged = copy.deepcopy(conf.raw)
                idx = min(max(int(record.get("workspace_index") or 0), 0), len(merged["workspaces"]))
                merged["workspaces"].insert(idx, entry)
                if record.get("routines"):
                    rts = merged.setdefault("runtime", {}).setdefault("routines", [])
                    for i, r in record["routines"]:
                        rts.insert(min(int(i), len(rts)), r)
                new_data = _dump(merged)
                mode = "merged"
            try:
                steer_config.validate_config(json.loads(new_data.decode("utf-8")))
            except ValueError as exc:
                raise RetireError(f"the restored config would not validate ({exc}); nothing was changed") from None
            try:
                conf.publish(new_data)
            except BaseException as exc:
                # Record and fence stay until the restored config is confirmed: a second restore finishes.
                raise RetireError(f"restore of {name} stopped part way ({type(exc).__name__}); the record and the fence "
                                  f"are kept: run `steer workspace restore {name}` again") from None
            _undo_in_db(daemon, name, put_back=False)
            kept = _retire_record(rdfd, name)
        finally:
            daemon.close()
            conf.close()
    return {"ok": True, "workspace": name, "config_path": str(conf.path), "mode": mode,
            "record": str(record_dir() / kept), "follow_up": follow}


# ---- human output


def print_plan(res: Dict[str, Any]) -> None:
    ws = res["workspace"]
    if res.get("finished"):
        print(f"Finished retiring {ws['id']}: an earlier run had changed the config but not confirmed it.")
        print(f"Restart Steer. Undo: `{res['undo']}`.")
        return
    applied = res.get("applied")
    print(f"{'Retired' if applied else 'Retiring'} workspace {ws['id']} ({ws['label']}, orchestrator {ws['orchestrator']})"
          + ("" if applied else " — dry run, nothing changed"))
    print(f"\nConfig: {res['config_path']}")
    ch = res["config_change"]
    print(f"  {'removed' if applied else 'would remove'} the {ws['id']} entry"
          + (f" and {ch['remove_routines']} routine source(s)" if ch["remove_routines"] else "")
          + f"; remaining: {', '.join(ch['remaining'])}")

    def section(title: str, rows: List[str]) -> None:
        print(f"\n{title}: {len(rows) if rows else 'none'}")
        for line in rows[:LIST_MAX]:
            print(f"  {line}")
        if len(rows) > LIST_MAX:
            print(f"  ... and {len(rows) - LIST_MAX} more")

    section("Replies owed to the workspace", [f"{e['code']}  {e['kind']:<8} {e['subject']}" for e in res["owed"]])
    section("Deliveries not finished", [f"{p['code'] or '#' + str(p['id'])}  to {p['target']} ({p['status']})" for p in res["pending_deliveries"]])
    section("Open cards (stay readable, become read-only)", [f"{c['code']}  {c['kind']:<8} {c['subject']}" for c in res["open_cards"]])
    section("Living Alerts" + (" resolved" if applied else " to resolve"), [f"{a['code']}  {a['owner']:<10} {a['subject']}" for a in res["open_alerts"]])
    print("\nStops:")
    for s in res["stops"]:
        print(f"  - {s}")
    for w in res["warnings"]:
        print(f"\nNote: {w}")
    if res["blockers"]:
        print("\nCannot apply yet:")
        for b in res["blockers"]:
            print(f"  - {b['detail']}\n    fix: {b['fix']}")
    print("\nNothing is deleted: cards, History and threads stay readable.")
    print("\nNext:" if applied else "\nAfter --apply:")
    for i, step in enumerate(res["follow_up"], 1):
        print(f"  {i}. {step}")
    if applied:
        print(f"\nPrior config kept in {res['record']}")
        print(f"Undo: `{res['undo']}`, then restart Steer.")
    elif not res["blockers"]:
        print(f"\nRun `steer workspace retire {ws['id']} --apply` to make the change. Undo: `{res['undo']}`.")


def print_restore(res: Dict[str, Any]) -> None:
    how = {"exact": "the prior config, byte for byte", "merged": "today's config with the entry put back",
           "rolled-back": "an interrupted retire was rolled back; the config was never changed",
           "cleared": "it was already in the config; the fence and the record were cleared"}[res["mode"]]
    print(f"Restored workspace {res['workspace']} ({how}). Config: {res['config_path']}.")
    if res.get("record"):
        print(f"Retire record kept as {res['record']}.")
    print("Next:")
    for i, step in enumerate(res["follow_up"], 1):
        print(f"  {i}. {step}")
