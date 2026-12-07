#!/usr/bin/env python3
"""steer_config.py: Strict external preference-config loader for the single Steer engine.

Resolution order:
  1. STEER_CONFIG environment variable (if set & non-empty; fails closed if invalid/unsafe).
  2. ~/.local/state/desk/steer.config.json (if present; strict owner-only permissions).
  3. steer.profile.json alongside steer_config.py (repo-local profile; excluded by public exporter).
  4. Built-in DEFAULT_STARTER_CONFIG (100% generic: ops, product, personal).
"""

from __future__ import annotations

import copy
import errno
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

MAX_CONFIG_BYTES = 128 * 1024
DEFAULT_USER_CONFIG_PATH = Path.home() / ".local/state/desk/steer.config.json"
PROFILE_FILENAME = "steer.profile.json"

WORKSPACE_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
WORKSPACE_LETTER_RE = re.compile(r"^[A-Z]$")
WORKSPACE_ALIAS_RE = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
ORCHESTRATOR_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ISSUE_PREFIX_RE = re.compile(r"^[A-Z]{2,8}$")
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
CONTROL_OR_TAG_RE = re.compile(r"[\x00-\x1f\x7f<>]")
VALID_ICON_PRESETS = frozenset({"twilight", "forest", "obsidian", "ceramic", "paper"})

DEFAULT_STARTER_CONFIG: Dict[str, Any] = {
    "schema": "steer-config.v1",
    "app_name": "Steer",
    "owner_name": "Operator",
    "host_label": "Host",
    "default_icon": "obsidian",
    "local_owner": "ops",
    "mail_subject": "mailto:steer@localhost",
    "role_labels": {},
    "runtime": {
        "tools_role": "platform-tools",
        "tools_label": "Platform Tools",
        "snapshot_dir": "/run/steer-users",
        "inbox_dir": "~/.local/state/steer/inbox",
        "gate_policy_path": "/etc/steer/gate-policy.json",
        "gate_cmd": "prompt-platform",
        "quota_dir": "~/.local/state/steer/quota",
        "agy_bin": "",
        "trusted_root_prefix": "",
        "local_app_roots": {},
        "single_user": False,
        "routines": [],
    },
    "workspaces": [
        {
            "id": "ops",
            "label": "Ops",
            "letter": "O",
            "orchestrator": "ops-orchestrator",
            "aliases": ["ops", "infra", "platform"],
            "description": "Operations, infrastructure, and shared tooling",
            "pulse": True,
            "full_team": False,
        },
        {
            "id": "product",
            "label": "Product",
            "letter": "P",
            "orchestrator": "product-orchestrator",
            "aliases": ["product", "app", "eng"],
            "description": "Product engineering, design, releases, and QA",
            "pulse": True,
            "full_team": True,
        },
        {
            "id": "personal",
            "label": "Personal",
            "letter": "L",
            "orchestrator": "personal-orchestrator",
            "aliases": ["personal", "me", "life"],
            "description": "Personal notes, family, and daily reminders",
            "pulse": False,
            "full_team": False,
        },
    ],
}


def _read_config_file_safe(path: Path, *, strict_uid: bool) -> Dict[str, Any]:
    """Read a JSON config file strictly via parent dir_fd (O_DIRECTORY|O_NOFOLLOW + O_NONBLOCK + fstat)."""
    p = Path(path)
    if p.is_symlink():
        raise ValueError(f"refusing symlink config file: {p}")
    parent = p.parent
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    leaf_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        pfd = os.open(str(parent), dir_flags)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise FileNotFoundError(str(p)) from None
        raise ValueError(f"cannot open config directory {parent}: {exc.strerror or exc}") from None
    try:
        pst = os.fstat(pfd)
        if not stat.S_ISDIR(pst.st_mode) or (pst.st_mode & 0o002):
            raise ValueError(f"unsafe config directory permissions on {parent}")
        try:
            fd = os.open(p.name, leaf_flags, dir_fd=pfd)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                raise FileNotFoundError(str(p)) from None
            raise ValueError(f"cannot open config file {p}: {exc.strerror or exc}") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"config file is not a regular file: {p}")
            if st.st_size <= 0 or st.st_size > MAX_CONFIG_BYTES:
                raise ValueError(f"config file size out of bounds (1..{MAX_CONFIG_BYTES} bytes): {p}")
            my_uid = os.getuid()
            if strict_uid:
                if st.st_uid != my_uid:
                    raise ValueError(f"config file {p} must be owned by current UID {my_uid}")
                if st.st_mode & 0o022:
                    raise ValueError(f"config file {p} must not be group- or world-writable")
            else:
                if st.st_uid not in (my_uid, 0):
                    raise ValueError(f"profile file {p} has untrusted owner UID {st.st_uid}")
                if st.st_mode & 0o002:
                    raise ValueError(f"profile file {p} must not be world-writable")
            chunks: List[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, min(65536, MAX_CONFIG_BYTES - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_CONFIG_BYTES:
                    raise ValueError(f"config file exceeds {MAX_CONFIG_BYTES} bytes: {p}")
                chunks.append(chunk)
            raw = b"".join(chunks)
        finally:
            os.close(fd)
    finally:
        os.close(pfd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"invalid JSON in config file {p}: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError(f"config root must be a JSON object: {p}")
    return data


def _clean_short_str(raw: Any, field: str, default: str, max_len: int = 48) -> str:
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a string")
    val = raw.strip()
    if not val or len(val) > max_len or CONTROL_OR_TAG_RE.search(val):
        raise ValueError(f"{field} is invalid or exceeds {max_len} chars")
    return val


def _validate_https_url(raw: Any, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{field} must be a non-empty https:// URL")
    u = raw.strip()
    parts = urlsplit(u)
    if parts.scheme != "https" or not parts.netloc or any(c.isspace() for c in u) or "\\" in u:
        raise ValueError(f"{field} must be a clean https:// URL")
    return u


MAX_ROUTINE_SOURCES = 20


def _validate_routine_sources(raw: Any) -> List[Dict[str, str]]:
    """runtime.routines: up to 20 read-only {owner, config, db} sources (server-side only)."""
    if not isinstance(raw, list) or len(raw) > MAX_ROUTINE_SOURCES:
        raise ValueError(f"runtime.routines must be a list of at most {MAX_ROUTINE_SOURCES} objects")
    out: List[Dict[str, str]] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"runtime.routines[{idx}] must be an object")
        owner = entry.get("owner")
        if not isinstance(owner, str) or not WORKSPACE_ID_RE.fullmatch(owner.strip().lower()):
            raise ValueError(f"runtime.routines[{idx}].owner must be a workspace id slug")
        clean: Dict[str, str] = {"owner": owner.strip().lower()}
        for key in ("config", "db"):
            val = entry.get(key)
            if not isinstance(val, str) or not val.strip() or len(val.strip()) > 200 or CONTROL_OR_TAG_RE.search(val):
                raise ValueError(f"runtime.routines[{idx}].{key} must be a path string (1..200 chars)")
            clean[key] = val.strip()
        out.append(clean)
    return out


def validate_config(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and normalize a Steer config dict into canonical shape."""
    if not isinstance(raw, dict):
        raise ValueError("config must be a JSON object")
    schema = str(raw.get("schema") or "steer-config.v1").strip()
    if schema != "steer-config.v1":
        raise ValueError(f"unsupported config schema: {schema!r}")

    app_name = _clean_short_str(raw.get("app_name"), "app_name", "Steer", 32)
    owner_name = _clean_short_str(raw.get("owner_name"), "owner_name", "Operator", 32)
    host_label = _clean_short_str(raw.get("host_label"), "host_label", "Host", 32)
    default_icon = str(raw.get("default_icon") or "obsidian").strip().lower()
    if default_icon not in VALID_ICON_PRESETS:
        raise ValueError(f"default_icon {default_icon!r} must be one of {sorted(VALID_ICON_PRESETS)}")
    mail_subject = _clean_short_str(raw.get("mail_subject"), "mail_subject", "mailto:steer@localhost", 96)
    if not mail_subject.startswith(("mailto:", "https://")):
        raise ValueError("mail_subject must start with mailto: or https://")

    raw_ws = raw.get("workspaces")
    if not isinstance(raw_ws, list) or not (1 <= len(raw_ws) <= 20):
        raise ValueError("workspaces must be a list of 1..20 workspace objects")

    seen_ids: set[str] = set()
    seen_letters: set[str] = set()
    workspaces: List[Dict[str, Any]] = []
    for entry in raw_ws:
        if not isinstance(entry, dict):
            raise ValueError("each workspace must be a JSON object")
        wid = str(entry.get("id") or "").strip().lower()
        if not WORKSPACE_ID_RE.fullmatch(wid):
            raise ValueError(f"invalid workspace id: {wid!r}")
        if wid in seen_ids:
            raise ValueError(f"duplicate workspace id: {wid!r}")
        seen_ids.add(wid)

        letter = str(entry.get("letter") or "").strip().upper()
        if not WORKSPACE_LETTER_RE.fullmatch(letter):
            raise ValueError(f"invalid workspace letter for {wid!r}: {letter!r}")
        if letter in seen_letters:
            raise ValueError(f"duplicate workspace letter: {letter!r}")
        seen_letters.add(letter)

        label = _clean_short_str(entry.get("label"), f"workspaces[{wid}].label", wid.title(), 32)
        orch = str(entry.get("orchestrator") or f"{wid}-orchestrator").strip().lower()
        if not ORCHESTRATOR_RE.fullmatch(orch):
            raise ValueError(f"invalid orchestrator for {wid!r}: {orch!r}")

        raw_aliases = entry.get("aliases")
        aliases: List[str] = [wid]
        if raw_aliases is not None:
            if not isinstance(raw_aliases, list):
                raise ValueError(f"aliases for {wid!r} must be a list")
            for al in raw_aliases:
                if not isinstance(al, str):
                    raise ValueError(f"alias for {wid!r} must be a string")
                a = al.strip().lower()
                if not WORKSPACE_ALIAS_RE.fullmatch(a):
                    raise ValueError(f"invalid alias {a!r} for {wid!r}")
                if a not in aliases:
                    aliases.append(a)

        desc = _clean_short_str(entry.get("description"), f"workspaces[{wid}].description", label, 120)
        pulse = bool(entry.get("pulse", False))
        full_team = bool(entry.get("full_team", False))
        ws_norm: Dict[str, Any] = {
            "id": wid,
            "label": label,
            "letter": letter,
            "orchestrator": orch,
            "aliases": aliases,
            "description": desc,
            "pulse": pulse,
            "full_team": full_team,
        }

        enr = entry.get("enrichment")
        if enr is not None:
            if not isinstance(enr, dict):
                raise ValueError(f"enrichment for {wid!r} must be an object")
            enr_norm: Dict[str, Any] = {}
            if enr.get("issue_prefix") is not None:
                pref = str(enr["issue_prefix"]).strip().upper()
                if not ISSUE_PREFIX_RE.fullmatch(pref):
                    raise ValueError(f"invalid issue_prefix for {wid!r}: {pref!r}")
                enr_norm["issue_prefix"] = pref
            if enr.get("linear_base_url") is not None:
                enr_norm["linear_base_url"] = _validate_https_url(enr["linear_base_url"], f"workspaces[{wid}].linear_base_url")
            if enr.get("github_org_url") is not None:
                enr_norm["github_org_url"] = _validate_https_url(enr["github_org_url"], f"workspaces[{wid}].github_org_url")
            if enr.get("default_repo") is not None:
                repo = str(enr["default_repo"]).strip()
                if not REPO_NAME_RE.fullmatch(repo):
                    raise ValueError(f"invalid default_repo for {wid!r}: {repo!r}")
                enr_norm["default_repo"] = repo
            if enr.get("trusted_repos") is not None:
                if not isinstance(enr["trusted_repos"], list):
                    raise ValueError(f"trusted_repos for {wid!r} must be a list")
                repos = []
                for r in enr["trusted_repos"]:
                    rs = str(r).strip()
                    if not REPO_NAME_RE.fullmatch(rs):
                        raise ValueError(f"invalid trusted_repo {rs!r} for {wid!r}")
                    if rs not in repos:
                        repos.append(rs)
                enr_norm["trusted_repos"] = repos
            if enr_norm:
                ws_norm["enrichment"] = enr_norm

        workspaces.append(ws_norm)

    local_owner = str(raw.get("local_owner") or workspaces[0]["id"]).strip().lower()
    if local_owner not in seen_ids:
        raise ValueError(f"local_owner {local_owner!r} is not in workspaces")

    role_labels: Dict[str, str] = {}
    raw_roles = raw.get("role_labels")
    if raw_roles is not None:
        if not isinstance(raw_roles, dict):
            raise ValueError("role_labels must be a JSON object")
        for rk, rv in raw_roles.items():
            if not isinstance(rk, str) or not ORCHESTRATOR_RE.fullmatch(rk.strip().lower()):
                raise ValueError(f"invalid role_labels key: {rk!r}")
            role_labels[rk.strip().lower()] = _clean_short_str(rv, f"role_labels[{rk}]", rk, 48)

    default_rt = copy.deepcopy(DEFAULT_STARTER_CONFIG["runtime"])
    raw_rt = raw.get("runtime")
    rt: Dict[str, Any] = dict(default_rt)
    if raw_rt is not None:
        if not isinstance(raw_rt, dict):
            raise ValueError("runtime must be a JSON object")
        for key_str, max_len in (
            ("tools_role", 48), ("tools_label", 48), ("snapshot_dir", 200),
            ("inbox_dir", 200), ("gate_policy_path", 200), ("gate_cmd", 200),
            ("quota_dir", 200), ("agy_bin", 200), ("trusted_root_prefix", 200),
        ):
            if key_str in raw_rt and raw_rt[key_str] is not None:
                val = raw_rt[key_str]
                if not isinstance(val, str) or CONTROL_OR_TAG_RE.search(val) or len(val.strip()) > max_len:
                    raise ValueError(f"invalid runtime.{key_str}")
                rt[key_str] = val.strip()
        if "single_user" in raw_rt and raw_rt["single_user"] is not None:
            if not isinstance(raw_rt["single_user"], bool):
                raise ValueError("runtime.single_user must be true or false")
            rt["single_user"] = raw_rt["single_user"]
        if "local_app_roots" in raw_rt and raw_rt["local_app_roots"] is not None:
            lar = raw_rt["local_app_roots"]
            if not isinstance(lar, dict):
                raise ValueError("runtime.local_app_roots must be a JSON object")
            clean_lar: Dict[str, List[str]] = {}
            for app_k, paths_v in lar.items():
                if not isinstance(app_k, str) or not ORCHESTRATOR_RE.fullmatch(app_k.strip().lower()):
                    raise ValueError(f"invalid runtime.local_app_roots key: {app_k!r}")
                if not isinstance(paths_v, list) or not all(isinstance(x, str) and len(x.strip()) <= 200 and not CONTROL_OR_TAG_RE.search(x) for x in paths_v):
                    raise ValueError(f"invalid runtime.local_app_roots[{app_k}]")
                clean_lar[app_k.strip().lower()] = [x.strip() for x in paths_v if x.strip()]
            rt["local_app_roots"] = clean_lar
        if "routines" in raw_rt and raw_rt["routines"] is not None:
            rt["routines"] = _validate_routine_sources(raw_rt["routines"])

    return {
        "schema": "steer-config.v1",
        "app_name": app_name,
        "owner_name": owner_name,
        "host_label": host_label,
        "default_icon": default_icon,
        "local_owner": local_owner,
        "mail_subject": mail_subject,
        "role_labels": role_labels,
        "runtime": rt,
        "workspaces": workspaces,
    }


def load_steer_config(
    *,
    config_path: Optional[Path] = None,
    user_config_path: Optional[Path] = None,
    profile_dir: Optional[Path] = None,
    use_starter_only: bool = False,
) -> Dict[str, Any]:
    """Load Steer configuration following the strict 4-step precedence chain."""
    if use_starter_only:
        return validate_config(copy.deepcopy(DEFAULT_STARTER_CONFIG))

    env_path = str(os.environ.get("STEER_CONFIG") or "").strip()
    if config_path is not None:
        return validate_config(_read_config_file_safe(Path(config_path), strict_uid=True))
    if env_path:
        return validate_config(_read_config_file_safe(Path(env_path), strict_uid=True))

    ucp = Path(user_config_path) if user_config_path is not None else DEFAULT_USER_CONFIG_PATH
    try:
        return validate_config(_read_config_file_safe(ucp, strict_uid=True))
    except FileNotFoundError:
        pass

    pdir = Path(profile_dir) if profile_dir is not None else Path(__file__).resolve().parent
    profile_path = pdir / PROFILE_FILENAME
    try:
        return validate_config(_read_config_file_safe(profile_path, strict_uid=False))
    except FileNotFoundError:
        pass

    return validate_config(copy.deepcopy(DEFAULT_STARTER_CONFIG))


def owners_table(cfg: Dict[str, Any]) -> Dict[str, Tuple[str, str, Tuple[str, ...], str]]:
    """Build DeskDaemon OWNERS dict: id -> (letter, orchestrator, aliases_tuple, description)."""
    out: Dict[str, Tuple[str, str, Tuple[str, ...], str]] = {}
    for ws in cfg["workspaces"]:
        out[ws["id"]] = (ws["letter"], ws["orchestrator"], tuple(ws["aliases"]), ws["description"])
    return out


def client_config_payload(cfg: Dict[str, Any], *, demo_mode: bool = False) -> Dict[str, Any]:
    """Return the safe client-facing config payload served on GET /api/config and /api/state."""
    rt = cfg.get("runtime") or {}
    return {
        "app_name": cfg["app_name"],
        "owner_name": cfg["owner_name"],
        "host_label": cfg["host_label"],
        "default_icon": cfg["default_icon"],
        "local_owner": cfg["local_owner"],
        "tools_role": str(rt.get("tools_role") or "platform-tools"),
        "tools_label": str(rt.get("tools_label") or "Platform Tools"),
        "dump_subject_sentinel": f"{str(cfg['owner_name']).strip().lower() or 'operator'}-dump",
        "demo_mode": bool(demo_mode),
        "workspaces": [
            {
                "id": ws["id"],
                "label": ws["label"],
                "letter": ws["letter"],
                "aliases": list(ws["aliases"]),
                "pulse": bool(ws["pulse"]),
                **({"enrichment": dict(ws["enrichment"])} if ws.get("enrichment") else {}),
            }
            for ws in cfg["workspaces"]
        ],
    }


_ACTIVE_CONFIG: Optional[Dict[str, Any]] = None


def get_config(*, reload: bool = False) -> Dict[str, Any]:
    global _ACTIVE_CONFIG
    if _ACTIVE_CONFIG is None or reload:
        _ACTIVE_CONFIG = load_steer_config()
    return _ACTIVE_CONFIG
