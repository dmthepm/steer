"""workspace_retire.py: `steer workspace retire|restore`, taking one workspace out of Steer's config and back.

Retiring changes the config file and nothing else that holds history: the workspace's cards, threads and History stay
readable, and become read-only once Steer restarts on the new config (desk_d.live_owner). The default is a dry run.
`--apply` refuses while any reply is still owed to the workspace, keeps the prior config byte for byte in a record
under <state dir>/retired-workspaces/<id>.json, resolves the workspace's living Alerts, and only then rewrites the
config. `restore` puts the config back from that record. The record also tells the fleet probe and the blocked-agent
guard which leftover terminals belong to a retired workspace, so those terminals raise nothing.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import steer_config
import steer_paths

RECORD_SCHEMA = "steer-workspace-retire.v1"
RECORD_DIRNAME = "retired-workspaces"
LIST_MAX = 12
PENDING_DELIVERY_STATES = ("queued", "sending", "held", "uncertain")
PENDING_FILE_STATES = ("queued", "sending", "stored", "uncertain")
_RECORD_NAME_RE = re.compile(r"([a-z][a-z0-9-]{0,23})\.json")
_BLOCKED_KEY_RE = re.compile(r"agent:([a-z0-9][a-z0-9-]{0,63}):blocked")


class RetireError(ValueError):
    """A plain-words refusal; nothing was changed."""


# ---- where things live


def config_path() -> Path:
    """The config file Steer reads first: STEER_CONFIG when set, else <state dir>/steer.config.json."""
    env = str(os.environ.get("STEER_CONFIG") or "").strip()
    return Path(env) if env else steer_paths.state_dir() / "steer.config.json"


def record_dir(state_dir: Optional[Path] = None) -> Path:
    return Path(state_dir or steer_paths.state_dir()) / RECORD_DIRNAME


def record_path(name: str, state_dir: Optional[Path] = None) -> Path:
    return record_dir(state_dir) / f"{name}.json"


def retired_ids(live: Iterable[str] = (), state_dir: Optional[Path] = None) -> frozenset:
    """Ids with a retire record and no entry in today's config. A restored workspace's record is renamed away."""
    try:
        names = os.listdir(record_dir(state_dir))
    except OSError:
        return frozenset()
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


# ---- reading and writing the config


def _read_config(path: Path) -> tuple[bytes, Dict[str, Any]]:
    """The config's exact bytes and its parsed JSON, through steer_config's custody checks."""
    try:
        parsed = steer_config._read_config_file_safe(path, strict_uid=True)
    except FileNotFoundError:
        raise RetireError(f"no config file at {path}; Steer is running on its built-in or repo profile config, "
                          "so there is no workspace list to change (run `steer init` first)") from None
    except ValueError as exc:
        raise RetireError(f"config not readable: {exc}") from None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    try:
        data = b""
        while chunk := os.read(fd, 65536):
            data += chunk
            if len(data) > steer_config.MAX_CONFIG_BYTES:
                raise RetireError("config file grew past its size limit while being read")
    finally:
        os.close(fd)
    if json.loads(data.decode("utf-8")) != parsed:
        raise RetireError("config file changed while being read; try again")
    return data, parsed


def _write_atomic(path: Path, data: bytes, mode: int = 0o600, *, exclusive: bool = False) -> None:
    import steer_setup

    if exclusive and (path.exists() or path.is_symlink()):
        raise RetireError(f"{path} already exists; nothing was changed")
    steer_setup.write_bytes_atomic(path, data, mode)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _positions(raw: Dict[str, Any], name: str) -> tuple[Optional[int], List[int]]:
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


# ---- what the workspace still holds


def _db_facts(db_path: Path, name: str, system_owner: str, ids: Iterable[str]) -> Dict[str, Any]:
    facts: Dict[str, Any] = {"db": str(db_path), "open_cards": [], "open_alerts": [], "guard_alerts": [],
                             "owed": [], "pending_deliveries": [], "pending_files": []}
    if not db_path.is_file():
        facts["db"] = None
        return facts
    import steer_cli

    steer_cli._import_local_desk_d()
    import deck_views  # type: ignore

    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        for r in conn.execute("SELECT code, kind, SUBSTR(subject, 1, 120) AS subject, alert_key, alert_meta_json "
                              "FROM items WHERE owner = ? AND status = 'open' ORDER BY created_at, id", (name,)):
            if r["alert_key"]:
                if _alert_live(r["alert_meta_json"]):
                    facts["open_alerts"].append({"code": r["code"], "key": r["alert_key"], "subject": r["subject"]})
            else:
                facts["open_cards"].append({"code": r["code"], "kind": r["kind"], "subject": r["subject"]})
        for r in conn.execute("SELECT code, SUBSTR(subject, 1, 120) AS subject, alert_key, alert_meta_json FROM items "
                              "WHERE owner = ? AND alert_key LIKE 'agent:%:blocked'", (system_owner,)):
            m = _BLOCKED_KEY_RE.fullmatch(str(r["alert_key"]))
            if m and terminal_workspace(m.group(1), ids) == name and _alert_live(r["alert_meta_json"]):
                facts["guard_alerts"].append({"code": r["code"], "key": r["alert_key"], "subject": r["subject"],
                                              "terminal": m.group(1)})
        doc = deck_views.load_owed(conn, now_dt=dt.datetime.now(dt.timezone.utc), owner=name)
        facts["owed"] = [{"code": e["code"], "kind": e["kind"], "subject": e["subject"]} for e in doc.get("owed", [])]
        facts["owed_complete"] = bool(doc.get("complete", True))
        for table, states, key in (("deliveries", PENDING_DELIVERY_STATES, "pending_deliveries"),
                                   ("attachment_deliveries", PENDING_FILE_STATES, "pending_files")):
            ph = ",".join("?" for _ in states)
            facts[key] = [
                {"id": r["id"], "code": r["code"], "target": r["target_agent"], "status": r["status"]}
                for r in conn.execute(
                    f"SELECT q.id, q.target_agent, q.status, (SELECT code FROM items WHERE id = q.item_id) AS code "
                    f"FROM {table} q WHERE q.status IN ({ph}) AND (q.owner = ? OR EXISTS "
                    f"(SELECT 1 FROM items i WHERE i.id = q.item_id AND i.owner = ?)) ORDER BY q.id",
                    (*states, name, name))
            ]
    finally:
        conn.close()
    return facts


def _alert_live(meta_json: Any) -> bool:
    try:
        meta = json.loads(meta_json or "{}")
    except ValueError:
        return True
    return not (isinstance(meta, dict) and meta.get("severity") == "resolved")


def _playbooks(cfg: Dict[str, Any], name: str, playbooks_path: Optional[Path]) -> tuple[List[str], Optional[str]]:
    import user_playbooks

    try:
        specs = user_playbooks.load(cfg, playbooks_path)
    except (user_playbooks.PlaybookError, OSError) as exc:
        return [], str(exc) or "unreadable"
    return [str(s["id"]) for s in specs if s.get("workspace") == name], None


# ---- the plan (dry run)


def plan(name: str, *, db_path: Path, cfg_path: Optional[Path] = None, state_dir: Optional[Path] = None,
         playbooks_path: Optional[Path] = None) -> Dict[str, Any]:
    """Everything retiring `name` would touch, and every reason it cannot be applied yet. Never writes."""
    name = str(name or "")
    if not steer_config.WORKSPACE_ID_RE.fullmatch(name):
        raise RetireError(f"{name!r} is not a workspace id (lowercase, e.g. studio)")
    path = Path(cfg_path) if cfg_path else config_path()
    data, raw = _read_config(path)
    try:
        cfg = steer_config.validate_config(raw)
    except ValueError as exc:
        raise RetireError(f"today's config does not validate ({exc}); fix it before retiring anything") from None
    idx, routine_idx = _positions(raw, name)
    if idx is None:
        if record_path(name, state_dir).exists():
            raise RetireError(f"{name} is already retired; `steer workspace restore {name}` puts it back")
        raise RetireError(f"{name} is not a workspace in {path}; configured: {', '.join(w['id'] for w in cfg['workspaces'])}")
    ws = next(w for w in cfg["workspaces"] if w["id"] == name)
    system_owner = cfg.get("system_owner") or cfg["local_owner"]
    blockers: List[Dict[str, str]] = []
    if name in (cfg["local_owner"], system_owner) or ws.get("kind") == "system":
        blockers.append({"what": "primary", "detail": f"{name} is the primary (System) workspace; Steer needs it",
                         "fix": "move local_owner to another workspace first, or keep this one"})
    if record_path(name, state_dir).exists():
        blockers.append({"what": "stale-record", "detail": f"an older retire record for {name} exists at {record_path(name, state_dir)}",
                         "fix": "move that file aside after checking it, then try again"})
    after = _without(raw, idx, routine_idx)
    try:
        steer_config.validate_config(after)
    except ValueError as exc:
        if not blockers:
            blockers.append({"what": "config", "detail": f"the config without {name} would not validate ({exc})",
                             "fix": "fix the config by hand first"})

    ids = [w["id"] for w in cfg["workspaces"]]
    facts = _db_facts(Path(db_path), name, system_owner, ids)
    if facts["owed"]:
        blockers.append({"what": "owed", "detail": "replies still owed to " + name + ": "
                         + ", ".join(f"{e['code']} ({e['subject']})" for e in facts["owed"][:LIST_MAX]),
                         "fix": f"let {ws['orchestrator']} close them (`steer done CODE --proof ...`), or close them yourself"})
    pending = facts["pending_deliveries"] + facts["pending_files"]
    if pending:
        blockers.append({"what": "deliveries", "detail": f"{len(pending)} delivery(ies) to {name} not finished: "
                         + ", ".join(f"{p['code'] or '#' + str(p['id'])} to {p['target']} ({p['status']})" for p in pending[:LIST_MAX]),
                         "fix": "let them deliver, or dismiss them in Live > Needs you; check with `steer deliveries`"})
    playbooks, pb_error = _playbooks(cfg, name, playbooks_path)
    if playbooks:
        blockers.append({"what": "playbooks", "detail": f"Playbooks that run in {name}: {', '.join(playbooks)}",
                         "fix": "move them to another workspace or delete them in playbooks.toml; an unknown workspace "
                                "there stops every Playbook"})

    routines = [raw["runtime"]["routines"][i] for i in routine_idx]
    rescuers = [r for r in cfg["runtime"].get("rescuers") or [] if terminal_workspace(r, ids) == name]
    stops = [
        f"{ws['label']} orchestrator down / offline / unverified alerts on the System tile ({ws['orchestrator']} is no longer probed)",
        f"{ws['label']} bare-shell role alerts, and its Live > Teams row and focus entry",
        f"blocked-agent alerts for terminals named {name}-* (the guard stops watching them)",
    ]
    if facts["open_alerts"] or facts["guard_alerts"]:
        stops.append(f"{len(facts['open_alerts']) + len(facts['guard_alerts'])} living Alert(s) resolved now: "
                     + ", ".join(a["code"] for a in facts["open_alerts"] + facts["guard_alerts"]))
    if routines:
        stops.append(f"{len(routines)} routine source(s) for {name} removed from runtime.routines")
    warnings = []
    if rescuers:
        warnings.append(f"runtime.rescuers names {', '.join(rescuers)}, which looks like a {name} terminal; it stays configured")
    if pb_error:
        warnings.append(f"playbooks.toml could not be read ({pb_error}); check it names no {name} Playbook")
    if not facts["db"]:
        warnings.append(f"no desk.db at {db_path}; cards and deliveries were not checked")
    elif not facts.get("owed_complete", True):
        warnings.append("the owed list was cut at its row cap; more may be owed than listed")
    return {
        "ok": not blockers,
        "dry_run": True,
        "workspace": {"id": name, "label": ws["label"], "letter": ws["letter"], "orchestrator": ws["orchestrator"]},
        "config_path": str(path),
        "config_sha256": _sha(data),
        "config_change": {"remove_workspace": name, "remove_routines": len(routines),
                          "remaining": [w for w in ids if w != name]},
        "open_cards": facts["open_cards"],
        "open_alerts": facts["open_alerts"] + facts["guard_alerts"],
        "owed": facts["owed"],
        "pending_deliveries": pending,
        "playbooks": playbooks,
        "stops": stops,
        "blockers": blockers,
        "warnings": warnings,
        "record": str(record_path(name, state_dir)),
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


# ---- apply and restore


def apply(name: str, *, db_path: Path, cfg_path: Optional[Path] = None, state_dir: Optional[Path] = None,
          playbooks_path: Optional[Path] = None) -> Dict[str, Any]:
    p = plan(name, db_path=db_path, cfg_path=cfg_path, state_dir=state_dir, playbooks_path=playbooks_path)
    if p["blockers"]:
        raise RetireError("not retired; nothing was changed:\n" + "\n".join(f"  - {b['detail']}\n    fix: {b['fix']}" for b in p["blockers"]))
    path = Path(p["config_path"])
    data, raw = _read_config(path)
    if _sha(data) != p["config_sha256"]:
        raise RetireError("config changed during the check; run it again")
    idx, routine_idx = _positions(raw, name)
    if idx is None:
        raise RetireError(f"{name} left the config during the check; nothing was changed")
    after = _without(raw, idx, routine_idx)
    steer_config.validate_config(after)
    new_data = (json.dumps(after, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    record = {
        "schema": RECORD_SCHEMA, "workspace": name, "retired_at": _now(), "config_path": str(path),
        "config_before": data.decode("utf-8"), "config_after_sha256": _sha(new_data),
        "workspace_index": idx, "workspace_entry": raw["workspaces"][idx],
        "routines": [[i, raw["runtime"]["routines"][i]] for i in routine_idx],
    }
    resolved = _resolve_alerts(p, db_path)
    rdir = record_dir(state_dir)
    rdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    rpath = record_path(name, state_dir)
    _write_atomic(rpath, (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8"), exclusive=True)
    _write_atomic(path, new_data, 0o600)
    return {**p, "ok": True, "dry_run": False, "applied": True, "record": str(rpath), "resolved_alerts": resolved}


def _resolve_alerts(p: Dict[str, Any], db_path: Path) -> List[str]:
    """Resolve the workspace's living Alerts while it is still live, so none stays raised once it is read-only."""
    if not p["open_alerts"]:
        return []
    import steer_cli

    desk_d = steer_cli._import_local_desk_d()
    name = p["workspace"]["id"]
    daemon = desk_d.DeskDaemon(db_path=Path(db_path))
    done: List[str] = []
    try:
        for a in p["open_alerts"]:
            row = daemon.conn.execute("SELECT owner, subject FROM items WHERE code = ? AND alert_key = ?",
                                      (a["code"], a["key"])).fetchone()
            if row is None:
                continue
            owner = str(row["owner"])
            if owner not in desk_d.OWNERS:
                continue
            daemon.upsert_alert_item(
                owner=owner, alert_key=a["key"], subject=str(row["subject"] or a["subject"] or "Alert"),
                body=f"Resolved: the {p['workspace']['label']} workspace was retired from Steer.",
                alert_meta={"alert_key": a["key"], "severity": "resolved"}, urgency="normal")
            done.append(a["code"])
    finally:
        daemon.close()
    return done


def restore(name: str, *, cfg_path: Optional[Path] = None, state_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Put a retired workspace back. When the config is exactly what retire wrote, the prior file comes back byte for
    byte; when it has changed since, the workspace entry and its routine sources are put back into today's file."""
    if not steer_config.WORKSPACE_ID_RE.fullmatch(str(name or "")):
        raise RetireError(f"{name!r} is not a workspace id")
    rpath = record_path(name, state_dir)
    try:
        record = json.loads(rpath.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RetireError(f"no retire record for {name} at {rpath}; nothing to restore") from None
    except (OSError, ValueError) as exc:
        raise RetireError(f"retire record unreadable ({type(exc).__name__}); nothing was changed") from None
    if not isinstance(record, dict) or record.get("schema") != RECORD_SCHEMA or record.get("workspace") != name:
        raise RetireError("retire record is not one this Steer wrote; nothing was changed")
    path = Path(cfg_path) if cfg_path else Path(record.get("config_path") or config_path())
    data, raw = _read_config(path)
    try:
        present = _positions(raw, name)[0] is not None
    except ValueError as exc:
        raise RetireError(f"today's config does not validate ({exc}); nothing was changed") from None
    if present:
        raise RetireError(f"{name} is already in {path}; nothing was changed")
    if _sha(data) == record.get("config_after_sha256"):
        new_data = str(record["config_before"]).encode("utf-8")
        mode = "exact"
    else:
        merged = copy.deepcopy(raw)
        idx = min(max(int(record.get("workspace_index") or 0), 0), len(merged["workspaces"]))
        merged["workspaces"].insert(idx, record["workspace_entry"])
        if record.get("routines"):
            rt = merged.setdefault("runtime", {})
            rts = rt.setdefault("routines", [])
            for i, r in record["routines"]:
                rts.insert(min(int(i), len(rts)), r)
        new_data = (json.dumps(merged, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        mode = "merged"
    try:
        steer_config.validate_config(json.loads(new_data.decode("utf-8")))
    except ValueError as exc:
        raise RetireError(f"the restored config would not validate ({exc}); nothing was changed") from None
    _write_atomic(path, new_data, 0o600)
    kept = rpath.with_name(f"{name}.restored-{_now().replace(':', '')}.json")
    os.replace(rpath, kept)
    entry = record.get("workspace_entry") or {}
    return {"ok": True, "workspace": name, "config_path": str(path), "mode": mode, "record": str(kept),
            "follow_up": _follow_up(name, str(entry.get("orchestrator") or f"{name}-orchestrator"), retire=False)}


# ---- human output


def print_plan(res: Dict[str, Any]) -> None:
    ws = res["workspace"]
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
    section("Living Alerts" + (" resolved" if applied else " to resolve"), [f"{a['code']}  {a['subject']}" for a in res["open_alerts"]])
    print("\nStops after the restart:")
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
    how = "the prior config, byte for byte" if res["mode"] == "exact" else "today's config with the entry put back"
    print(f"Restored workspace {res['workspace']} into {res['config_path']} ({how}).")
    print(f"Retire record kept as {res['record']}.")
    print("Next:")
    for i, step in enumerate(res["follow_up"], 1):
        print(f"  {i}. {step}")
