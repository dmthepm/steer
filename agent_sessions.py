"""This account's Herdr sessions with age, last activity, memory and owner. Read only: it never closes, stops or
changes a session, and never starts Herdr (it reads Herdr's own list only while Herdr is already running)."""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import herdr_recovery
import restart_check

# Done with its turn, or a bare shell with nothing left in it. Working, blocked and unknown sessions never count.
FINISHED_STATES = ("idle", "done", "ready", "shell")
DEFAULT_HOURS = 12.0


def _memory_by_pid(proc_root: Any) -> Dict[int, tuple]:
    """{pid: (parent pid, resident bytes)} for every process; empty where there is no /proc."""
    import host_pressure

    page, out = os.sysconf("SC_PAGE_SIZE"), {}
    for entry in proc_root.glob("[0-9]*"):
        try:
            fields = host_pressure.read_text(entry / "stat").rsplit(")", 1)[1].split()
            out[int(entry.name)] = (int(fields[1]), max(0, int(fields[21])) * page)
        except (ValueError, IndexError):
            continue
    return out


def _tree_bytes(pid: Any, procs: Dict[int, tuple], children: Dict[int, List[int]]) -> Optional[int]:
    if type(pid) is not int or pid not in procs:
        return None
    total, todo, seen = 0, [pid], set()
    while todo:
        cur = todo.pop()
        if cur not in seen:
            seen.add(cur)
            total += procs[cur][1]
            todo.extend(children.get(cur, ()))
    return total


def _owner(name: str, config: Dict[str, Any], account_owner: Optional[str]) -> str:
    """The workspace a session belongs to: its account's, or on a one-account install the one its name carries."""
    local = str(config.get("local_owner") or "")
    if account_owner or not (config.get("runtime") or {}).get("single_user"):
        return account_owner or local
    workspaces = config.get("workspaces") or []
    exact = next((w["id"] for w in workspaces if w.get("orchestrator") == name), None)
    return exact or max((w["id"] for w in workspaces if name.startswith(f"{w['id']}-")), key=len, default=local)


def _standing_names(config: Dict[str, Any], m: Any) -> set:
    """Roles meant to stay open while idle: orchestrators, rescuers, boot roles and roles with a role directory."""
    import role_contract

    names = {str(w.get("orchestrator") or "") for w in config.get("workspaces") or []}
    names |= {str(n) for n in (config.get("runtime") or {}).get("rescuers") or ()}
    names |= herdr_recovery.boot_role_names(m.home)
    try:
        names |= {p.name for p in role_contract.roles_root().iterdir()}
    except OSError:
        pass
    return names


def sessions(config: Dict[str, Any], *, account_owner: Optional[str] = None, m: Any = None) -> List[Dict[str, Any]]:
    """Every live session of this account, heaviest first. RestartCheckError when Herdr is not running or its list
    cannot be read: an unreadable list is never an empty one."""
    m = m or restart_check.Machine()
    if not restart_check._herdr_running(m):
        raise restart_check.RestartCheckError("Herdr is not running on this account; open Herdr, then try again")
    terms = herdr_recovery._registry(m)
    if terms is None:
        raise restart_check.RestartCheckError("cannot read the list of sessions on this account; open Herdr, then try again")
    now, standing = m.clock(), _standing_names(config, m)
    procs = _memory_by_pid(m.proc_root)
    children: Dict[int, List[int]] = {}
    for pid, (parent, _rss) in procs.items():
        children.setdefault(parent, []).append(pid)

    def ago(value: Any) -> Optional[int]:
        return max(0, int(now - value / 1000)) if type(value) is int and value > 0 else None

    rows = []
    for term in terms:
        name, pid = term.get("name"), term.get("pid")
        if term.get("state") != "live" or not isinstance(name, str) or not herdr_recovery.NAME_RE.fullmatch(name):
            continue
        status = term.get("status")
        state = status.get("state") if isinstance(status, dict) else None
        if state is None and type(pid) is int and pid in procs and not children.get(pid):
            try:
                state = "shell" if herdr_recovery._exe_name(m.proc_root, pid) in herdr_recovery.SHELLS else None
            except OSError:
                pass  # it ended while we looked
        rows.append({"name": name, "owner": _owner(name, config, account_owner),
                     "state": state if isinstance(state, str) else "unknown",
                     "standing": name in standing or term.get("keep") is True,
                     "age_seconds": ago(term.get("created_ms")), "idle_seconds": ago(term.get("status_ms")),
                     "memory_bytes": _tree_bytes(pid, procs, children)})
    return sorted(rows, key=lambda r: (-(r["memory_bytes"] or 0), r["name"]))


def stale(rows: List[Dict[str, Any]], hours: float = DEFAULT_HOURS) -> List[Dict[str, Any]]:
    """The rows that look finished: nothing running, quiet for `hours`, and not a role meant to stay open."""
    return [r for r in rows if r["state"] in FINISHED_STATES and not r["standing"]
            and r["idle_seconds"] is not None and r["idle_seconds"] >= hours * 3600]


def by_owner(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    """{owner: {"memory_bytes", "sessions"}}."""
    out: Dict[str, Dict[str, int]] = {}
    for r in rows:
        entry = out.setdefault(r["owner"], {"memory_bytes": 0, "sessions": 0})
        entry["memory_bytes"] += r["memory_bytes"] or 0
        entry["sessions"] += 1
    return out


def _span(seconds: Optional[int]) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h" if seconds < 48 * 3600 else f"{seconds // 86400}d"


def _size(value: Optional[int]) -> str:
    if value is None:
        return "unknown"
    return f"{value / 2**30:.1f} GB" if value >= 2**30 else f"{value / 2**20:.0f} MB"


def text(found: List[Dict[str, Any]], total: int, hours: float) -> str:
    if not found:
        return f"No session looks finished ({total} open, none quiet for {hours:g}h)."
    cells = [("SESSION", "OWNER", "STATE", "AGE", "LAST ACTIVITY", "MEMORY")]
    cells += [(r["name"], r["owner"], r["state"], _span(r["age_seconds"]), f"{_span(r['idle_seconds'])} ago",
               _size(r["memory_bytes"])) for r in found]
    widths = [max(len(row[i]) for row in cells) for i in range(6)]
    lines = ["  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in cells]
    return "\n".join([*lines, f"{len(found)} of {total} open sessions look finished. Nothing was closed: check with "
                              "each owner, then close your own."])
