"""steer recovery set|clear: change only runtime.rescuers in the config Steer serves, and nothing else.

The edit runs entirely under the lock workspace retire and restore hold, refuses while a retire waits for recovery,
reads the config through a checked descriptor (at most the size cap plus one byte), proves the new bytes with the
service's own loader, and replaces the config only if it still hashes to what was read. A refusal changes nothing.
steer init's own config writes use read_config and publish_config, so neither command can erase the other's edit.
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
import hashlib
import json
import os
import secrets
import stat
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

import steer_config
import steer_paths
import workspace_retire as wr

LOCK_WAIT_SECONDS = 5.0


class RecoveryError(ValueError):
    """A plain-words refusal; nothing was changed."""


def _read_config(dfd: int, leaf: str) -> bytes:
    limit = steer_config.MAX_CONFIG_BYTES
    try:
        fd = os.open(leaf, wr._READ_FLAGS, dir_fd=dfd)
    except FileNotFoundError:
        raise RecoveryError("there is no config file to change; run steer init first") from None
    except OSError as exc:
        raise RecoveryError(f"the config is not a plain file ({exc.strerror}); nothing was changed") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RecoveryError("the config is not a regular file; nothing was changed")
        if st.st_uid != os.getuid() or st.st_mode & 0o022:
            raise RecoveryError("the config must be owned by this account and not group- or world-writable; "
                                "nothing was changed")
        data = b""
        while len(data) <= limit:
            chunk = os.read(fd, limit + 1 - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    if not 0 < len(data) <= limit:
        raise RecoveryError(f"the config is outside 1..{limit} bytes; nothing was changed")
    return data


def _serialize(raw: Dict[str, Any]) -> bytes:
    """Indented as steer init writes it, or compact when only that fits the size Steer reads."""
    limit = steer_config.MAX_CONFIG_BYTES
    data = (json.dumps(raw, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if len(data) > limit:
        data = (json.dumps(raw, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    if len(data) > limit:
        raise RecoveryError(f"the config would be {len(data)} bytes, over the {limit}-byte limit Steer reads; "
                            "nothing was changed")
    return data


def _refuse_pending_retire(rdfd: int) -> None:
    """Every live record must read cleanly through retire's own guarded reader and be applied, never pending."""
    for leaf in sorted(os.listdir(rdfd)):
        if leaf.startswith(".") or not leaf.endswith(".json"):
            continue
        name = leaf[:-5]
        if ".restored-" in name:
            continue
        if not steer_config.WORKSPACE_ID_RE.fullmatch(name):
            raise RecoveryError(f"the retire record dir holds {leaf!r}, which Steer did not write; nothing was changed")
        record = wr._read_record(rdfd, name)
        if record is not None and record["state"] == "pending":
            raise RecoveryError(f"an interrupted retire of {name} waits for recovery; nothing was changed. Run "
                                f"steer workspace retire {name} --apply (or restore {name}) first")


@contextlib.contextmanager
def _locked(state_dir: Path) -> Iterator[int]:
    """workspace_retire's own lock file in this state dir, waited for briefly; yields the checked record dir."""
    try:
        sdfd = wr._open_dir(Path(state_dir), "state dir", private=False)
        try:
            rdfd = wr._open_dir(Path(wr.RECORD_DIRNAME), "retire record dir", private=True, dir_fd=sdfd, create=True)
        finally:
            os.close(sdfd)
    except wr.RetireError as exc:
        raise RecoveryError(str(exc)) from None
    try:
        lfd = os.open(wr.LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600,
                      dir_fd=rdfd)
        try:
            deadline = time.monotonic() + LOCK_WAIT_SECONDS
            while True:
                try:
                    fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RecoveryError("another workspace retire, restore or config change is running; "
                                            "nothing was changed") from None
                    time.sleep(0.05)
            _refuse_pending_retire(rdfd)
            yield rdfd
        finally:
            os.close(lfd)
    finally:
        os.close(rdfd)


def read_config(path: Path) -> Tuple[Dict[str, Any], str]:
    """The config as a JSON object and the sha256 of exactly the bytes it was parsed from (bounded, checked read)."""
    path = Path(path)
    try:
        dfd = wr._open_dir(path.parent, "config directory", private=False, root_ok=True)
    except wr.RetireError as exc:
        raise RecoveryError(str(exc)) from None
    try:
        data = _read_config(dfd, path.name)
    finally:
        os.close(dfd)
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RecoveryError(f"invalid JSON in config file {path}: {exc}") from None
    if not isinstance(raw, dict):
        raise RecoveryError(f"config root must be a JSON object: {path}")
    return raw, hashlib.sha256(data).hexdigest()


def publish_config(state_dir: Path, path: Path, data: bytes, expect_sha: Optional[str]) -> None:
    """Write `data` as the config under the lock, only if it still hashes to expect_sha (None: there must be none)."""
    path = Path(path)
    if len(data) > steer_config.MAX_CONFIG_BYTES:
        raise RecoveryError(f"the config would be {len(data)} bytes, over the {steer_config.MAX_CONFIG_BYTES}-byte "
                            "limit Steer reads; nothing was changed")
    with _locked(state_dir):
        try:
            dfd = wr._open_dir(path.parent, "config directory", private=False, root_ok=True)
            try:
                if expect_sha is None:
                    wr._write_file(dfd, path.name, data, exclusive=True, limit=steer_config.MAX_CONFIG_BYTES)
                else:
                    wr._write_file(dfd, path.name, data, expect_sha=expect_sha, limit=steer_config.MAX_CONFIG_BYTES)
            finally:
                os.close(dfd)
        except FileNotFoundError:
            raise RecoveryError(f"{path.name} changed while this ran; nothing was changed") from None
        except wr.RetireError as exc:
            raise RecoveryError(str(exc)) from None


def set_rescuers(names: Sequence[str]) -> Dict[str, Any]:
    names = list(names)
    path = wr.config_path()
    try:
        with _locked(steer_paths.state_dir()):
            dfd = wr._open_dir(path.parent, "config directory", private=False, root_ok=True)
            try:
                before = _read_config(dfd, path.name)
                try:
                    raw = json.loads(before.decode("utf-8"))
                    if not isinstance(raw, dict):
                        raise ValueError("config root must be a JSON object")
                    steer_config.validate_config(copy.deepcopy(raw))
                    if raw.get("runtime") is None:  # the loader reads an explicit null runtime as defaults
                        raw["runtime"] = {}
                    if not isinstance(raw["runtime"], dict):
                        raise ValueError("invalid runtime")
                    unchanged = raw["runtime"].get("rescuers") == names
                    raw["runtime"]["rescuers"] = names
                    steer_config.validate_config(copy.deepcopy(raw))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise RecoveryError(f"{exc}; nothing was changed") from None
                if not unchanged:
                    data = _serialize(raw)
                    _check_with_loader(dfd, path, data)
                    wr._write_file(dfd, path.name, data, expect_sha=hashlib.sha256(before).hexdigest(),
                                   limit=steer_config.MAX_CONFIG_BYTES)
            finally:
                os.close(dfd)
    except wr.RetireError as exc:
        raise RecoveryError(str(exc)) from None
    restart = "restart the Steer user service to load it"
    return {"ok": True, "action": "kept" if unchanged else "updated", "rescuers": names, "config": str(path),
            "next": [f"{restart}, then turn on System → Playbooks → Blocked agents", "steer doctor --phase core"]
            if names else [f"{restart}; Blocked agents now only alerts you", "steer doctor --phase core"]}


def _check_with_loader(dfd: int, path: Any, data: bytes) -> None:
    """The service loader must accept these exact bytes, read from a private file beside the config."""
    leaf = f".{path.name}.recovery.{os.getpid()}.{secrets.token_hex(4)}"
    wr._write_file(dfd, leaf, data, exclusive=True, limit=steer_config.MAX_CONFIG_BYTES)
    try:
        steer_config.load_steer_config(config_path=path.parent / leaf)
    except ValueError as exc:
        raise RecoveryError(f"the new config would not load ({exc}); nothing was changed") from None
    finally:
        try:
            os.unlink(leaf, dir_fd=dfd)
        except FileNotFoundError:
            pass


def print_result(res: Dict[str, Any]) -> None:
    names: List[str] = res["rescuers"]
    print(f"runtime.rescuers {res['action']}: {', '.join(names) if names else '[] (alerts only)'}")
    for step in res["next"]:
        print(f"next: {step}")
