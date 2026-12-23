#!/usr/bin/env python3
"""steer_config.py: Strict external preference-config loader for the single Steer engine.

Resolution order:
  1. STEER_CONFIG environment variable (if set & non-empty; fails closed if invalid/unsafe).
  2. <state dir>/steer.config.json (STEER_STATE_DIR, default ~/.local/state/desk; strict owner-only permissions).
  3. steer.profile.json alongside steer_config.py (repo-local profile; excluded by public exporter).
  4. Built-in DEFAULT_STARTER_CONFIG (100% generic: ops, product, personal).
"""

from __future__ import annotations

import copy
import errno
import json
import os
import re
import shlex
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import steer_paths

ALLOWED_LOCAL_APPS = frozenset({"codex", "claude", "antigravity"})
LOCAL_APP_ALIASES = {
    "claude-code": "claude", "claude_code": "claude", "claude": "claude",
    "codex": "codex", "antigravity": "antigravity", "agy": "antigravity",
}
ALLOWED_LOCAL_COMMS_BY_APP = {
    "claude": frozenset({"claude", "claude-code"}),
    "codex": frozenset({"codex"}),
    "antigravity": frozenset({"agy", "antigravity"}),
}


def validate_vapid_contact(raw: str) -> str:
    """Validate an explicit public VAPID contact; legacy defaults remain loadable for repair."""
    value = str(raw or "").strip()
    if not value or len(value) > 96 or CONTROL_OR_TAG_RE.search(value) or any(c.isspace() for c in value):
        raise ValueError("VAPID contact must be mailto:ops@example.com or https://example.com")
    try:
        parts = urlsplit(value)
        if parts.scheme == "mailto":
            if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+", parts.path) or parts.query or parts.fragment:
                raise ValueError
            host = parts.path.rsplit("@", 1)[1].lower()
        elif parts.scheme == "https" and parts.hostname and not parts.username and not parts.password and not parts.fragment:
            host = parts.hostname.lower()
            parts.port
        else:
            raise ValueError
        if "." not in host or host.endswith((".local", ".invalid", ".localhost", ".")) or host == "localhost":
            raise ValueError
        if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) for label in host.split(".")) or not host.rsplit(".", 1)[1].isalpha():
            raise ValueError
    except ValueError:
        raise ValueError("VAPID contact needs a public mailto: or https:// domain; localhost, .local and .invalid are rejected") from None
    return value


def normalize_local_app(raw: str) -> str:
    value = str(raw or "").strip().lower()
    return LOCAL_APP_ALIASES.get(value, value)


MODEL_ID_RE = re.compile(r"[a-z0-9][a-z0-9._:-]{0,63}")
MODEL_APPS = {
    "claude": "claude", "codex": "codex", "gemini": "gemini",
    "gemini-cli": "gemini", "antigravity": "agy",
}


def normalize_model(raw: Any) -> str:
    return raw if isinstance(raw, str) and MODEL_ID_RE.fullmatch(raw) else ""


def strip_env(argv: Any) -> List[str]:
    """ARGV without one leading env (-i, -u VAR, -- and KEY=VAL only); [] when the program it runs cannot be told."""
    if not isinstance(argv, list) or not argv or not all(isinstance(word, str) for word in argv):
        return []
    words = list(argv)
    if words[0] in ("env", "/usr/bin/env"):
        del words[0]
        while words and words[0].startswith("-"):
            option = words.pop(0)
            if option == "--":
                break
            if option == "-u" and words:
                del words[0]
            elif option != "-i":
                return []
        while words and "=" in words[0]:
            del words[0]
    return words


def _model_argv(argv: Any) -> List[str]:
    argv = strip_env(argv)
    if not argv:
        return []
    exe = argv[0].rsplit("/", 1)[-1]
    if exe in ("sh", "bash", "dash", "zsh", "ksh"):
        if len(argv) < 3 or argv[1] not in ("-c", "-lc"):
            return []
        try:
            lexer = shlex.shlex(argv[2], posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            argv = list(lexer)
        except ValueError:
            return []
        if any(arg and all(c in lexer.punctuation_chars for c in arg) for arg in argv):
            return []
        if argv and argv[0] == "exec":
            argv = argv[1:]
        argv = strip_env(argv)
    return argv


def _hc_app(info: Dict[str, Any]) -> str:
    status = info.get("status") if isinstance(info.get("status"), dict) else {}
    fg = info.get("foreground") if isinstance(info.get("foreground"), dict) else {}
    for raw in (status.get("app"), fg.get("name"), info.get("agent")):
        app = MODEL_APPS.get(normalize_local_app(str(raw or "").rsplit("/", 1)[-1]), "")
        if app:
            return app
    return ""


def hc_launch(info: Dict[str, Any]) -> Tuple[str, List[str]]:
    """The agent runtime and its launch argv (shell wrapper unwrapped) from one hc terminal detail."""
    app = _hc_app(info)
    fg = info.get("foreground") if isinstance(info.get("foreground"), dict) else {}
    for raw in (fg.get("argv"), info.get("argv")):
        argv = _model_argv(raw)
        runtime = MODEL_APPS.get(normalize_local_app(argv[0].rsplit("/", 1)[-1]), "") if argv else ""
        if runtime and (not app or app == runtime):
            return runtime, argv
    return app, []


def _flag_values(argv: List[str], flags: Tuple[str, ...]) -> List[str]:
    out: List[str] = []
    for i, arg in enumerate(argv[1:], start=1):
        if arg == "--":
            break
        flag, eq, value = arg.partition("=")
        if flag in flags:
            out.append(value if eq else (argv[i + 1] if i + 1 < len(argv) else ""))
    return out


# Reasoning effort words the runtimes accept (Claude/agy --effort, Codex model_reasoning_effort).
EFFORT_LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")


def normalize_effort(raw: Any) -> str:
    val = raw.strip().strip("\"'").strip().lower() if isinstance(raw, str) and len(raw) <= 16 else ""
    return val if val in EFFORT_LEVELS else ""


def launch_effort(runtime: str, argv: List[str]) -> Tuple[str, str]:
    """(effort, codex profile) named on a launch argv; never guessed. The last occurrence wins, as in the CLIs."""
    if runtime in ("claude", "agy"):
        vals = _flag_values(argv, ("--effort",))
        return (normalize_effort(vals[-1]) if vals else ""), ""
    if runtime != "codex":
        return "", ""
    effort = ""
    for val in _flag_values(argv, ("-c", "--config")):
        key, eq, value = val.partition("=")
        if eq and key.strip() == "model_reasoning_effort":
            effort = normalize_effort(value)
    profiles = _flag_values(argv, ("-p", "--profile"))
    profile = profiles[-1] if profiles and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", profiles[-1]) else ""
    return effort, profile


def hc_launch_effort(info: Dict[str, Any], runtime: str) -> Tuple[str, str]:
    """(effort, codex profile) from every launch argv of `runtime` in one hc terminal detail, foreground first.

    A bare foreground argv (`claude`) must not hide the --effort or -p on the launch argv behind it, so each
    value is taken from the first matching argv that names it, before anything falls back to the environment."""
    if not runtime or not isinstance(info, dict):
        return "", ""
    app = _hc_app(info)
    fg = info.get("foreground") if isinstance(info.get("foreground"), dict) else {}
    effort = profile = ""
    for raw in (fg.get("argv"), info.get("argv")):
        argv = _model_argv(raw)
        found = MODEL_APPS.get(normalize_local_app(argv[0].rsplit("/", 1)[-1]), "") if argv else ""
        if found != runtime or (app and app != found):
            continue
        e, p = launch_effort(found, argv)
        effort, profile = effort or e, profile or p
    return effort, profile


def hc_model_identity(info: Dict[str, Any]) -> Tuple[str, str]:
    """Read the agent runtime and explicit model from one hc terminal detail."""
    fg = info.get("foreground") if isinstance(info.get("foreground"), dict) else {}
    app = _hc_app(info)
    for raw in (fg.get("argv"), info.get("argv")):
        argv = _model_argv(raw)
        if not argv:
            continue
        runtime = MODEL_APPS.get(normalize_local_app(argv[0].rsplit("/", 1)[-1]), "")
        if not runtime or (app and app != runtime):
            continue
        app = runtime
        vals = _flag_values(argv, ("--model", "-m") if runtime == "codex" else ("--model",))
        model = normalize_model(vals[-1]) if vals else ""
        if model:
            return app, model
    return app, ""


MAX_CONFIG_BYTES = 128 * 1024
DEFAULT_USER_CONFIG_PATH = steer_paths.state_dir() / "steer.config.json"
PROFILE_FILENAME = "steer.profile.json"

WORKSPACE_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
WORKSPACE_LETTER_RE = re.compile(r"^[A-Z]$")
WORKSPACE_ALIAS_RE = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
WORKSPACE_KINDS = frozenset({"system", "workspace"})
ORCHESTRATOR_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
# Herdr Core terminal addresses (t7, t1b, t1bb). `hc` resolves a target as an address or a name, so a
# configured terminal name that matches this grammar is ambiguous and must be refused.
HC_ADDRESS_RE = re.compile(r"^t[0-9a-z]{1,15}$")
ISSUE_PREFIX_RE = re.compile(r"^[A-Z]{2,8}$")
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
CONTROL_OR_TAG_RE = re.compile(r"[\x00-\x1f\x7f<>]")
VALID_ICON_PRESETS = frozenset({"heading-sweep"})
LEGACY_ICON_PRESETS = frozenset({"twilight", "forest", "obsidian", "ceramic", "paper"})

DEFAULT_STARTER_CONFIG: Dict[str, Any] = {
    "schema": "steer-config.v1",
    "app_name": "Steer",
    "owner_name": "Operator",
    "host_label": "Host",
    "default_icon": "heading-sweep",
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
        "local_apps": sorted(ALLOWED_LOCAL_APPS),
        "single_user": False,
        "host_pressure_profile": "auto",
        "agent_blocked_seconds": 300,
        "rescuers": [],
        "hc_bin": "",
        "routines": [],
        "skills_dir": "",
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
MAX_SKILLS_DIRS = 8


def _validate_path_str(val: Any, field: str) -> str:
    if not isinstance(val, str) or not val.strip() or len(val.strip()) > 200 or CONTROL_OR_TAG_RE.search(val):
        raise ValueError(f"{field} must be a path string (1..200 chars)")
    return val.strip()


def _validate_skills_dirs(raw: Any, field: str) -> List[str]:
    if not isinstance(raw, list) or len(raw) > MAX_SKILLS_DIRS:
        raise ValueError(f"{field} must be a list of at most {MAX_SKILLS_DIRS} path strings")
    out: List[str] = []
    seen = set()
    for idx, item in enumerate(raw):
        p = _validate_path_str(item, f"{field}[{idx}]")
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


POSIX_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


def _validate_routine_sources(raw: Any) -> List[Dict[str, Any]]:
    """runtime.routines: up to 20 read-only sources (server-side only). Either a direct local source
    {owner, config, db, [skills_dir], [skills_dirs]} or a snapshot source {owner, snapshot, [snapshot_user]}:
    a routine snapshot JSON another account exports, read with no-follow custody checks."""
    if not isinstance(raw, list) or len(raw) > MAX_ROUTINE_SOURCES:
        raise ValueError(f"runtime.routines must be a list of at most {MAX_ROUTINE_SOURCES} objects")
    out: List[Dict[str, Any]] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"runtime.routines[{idx}] must be an object")
        owner = entry.get("owner")
        if not isinstance(owner, str) or not WORKSPACE_ID_RE.fullmatch(owner.strip().lower()):
            raise ValueError(f"runtime.routines[{idx}].owner must be a workspace id slug")
        clean: Dict[str, Any] = {"owner": owner.strip().lower()}
        if "projects" in entry:
            # Project rows always use focus-projects.json beside the snapshot; an override is refused, not dropped.
            raise ValueError(f"runtime.routines[{idx}].projects is not supported: project rows are always "
                             "focus-projects.json beside the snapshot")
        if entry.get("snapshot") is not None:
            if any(entry.get(k) is not None for k in ("config", "db", "skills_dir", "skills_dirs")):
                raise ValueError(f"runtime.routines[{idx}].snapshot cannot be combined with config/db/skills_dir(s)")
            clean["snapshot"] = _validate_path_str(entry["snapshot"], f"runtime.routines[{idx}].snapshot")
            if os.path.basename(clean["snapshot"].rstrip("/")) == "focus-projects.json":
                raise ValueError(f"runtime.routines[{idx}].snapshot cannot be named focus-projects.json "
                                 "(that name holds the workspace's project rows)")
            user = entry.get("snapshot_user")
            if user is not None:
                if not isinstance(user, str) or not POSIX_USER_RE.fullmatch(user):
                    raise ValueError(f"runtime.routines[{idx}].snapshot_user must be a POSIX username")
                clean["snapshot_user"] = user
            out.append(clean)
            continue
        if entry.get("snapshot_user") is not None:
            raise ValueError(f"runtime.routines[{idx}].snapshot_user needs snapshot")
        for key in ("config", "db"):
            clean[key] = _validate_path_str(entry.get(key), f"runtime.routines[{idx}].{key}")
        if "skills_dir" in entry and entry["skills_dir"] is not None:
            clean["skills_dir"] = _validate_path_str(entry["skills_dir"], f"runtime.routines[{idx}].skills_dir")
        if "skills_dirs" in entry and entry["skills_dirs"] is not None:
            clean["skills_dirs"] = _validate_skills_dirs(entry["skills_dirs"], f"runtime.routines[{idx}].skills_dirs")
        out.append(clean)
    return out


def _resolve_workspace_kinds(workspaces: List[Dict[str, Any]], local_owner: str) -> None:
    """Resolve each workspace's kind in place.

    An explicit ``kind`` wins. Otherwise the ``local_owner`` workspace becomes the
    System team, but only when there are 2 or more workspaces: a single-project
    install never gets a System slot. At most one workspace may be ``system``.
    The letter stays required for every kind because it prefixes card codes.
    """
    derive = len(workspaces) >= 2
    for ws in workspaces:
        if ws.get("kind") is None:
            ws["kind"] = "system" if derive and ws["id"] == local_owner else "workspace"
    systems = [ws["id"] for ws in workspaces if ws["kind"] == "system"]
    if len(systems) > 1:
        raise ValueError(f"at most one workspace may be kind 'system', got {systems!r}")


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
    raw_icon = str(raw.get("default_icon") or "heading-sweep").strip().lower()
    if raw_icon not in VALID_ICON_PRESETS and raw_icon not in LEGACY_ICON_PRESETS:
        raise ValueError(f"default_icon {raw_icon!r} must be one of {sorted(VALID_ICON_PRESETS)}")
    default_icon = "heading-sweep"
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

        raw_kind = entry.get("kind")
        kind: Optional[str] = None
        if raw_kind is not None:
            kind = str(raw_kind).strip().lower()
            if kind not in WORKSPACE_KINDS:
                raise ValueError(f"invalid workspace kind for {wid!r}: {raw_kind!r}")
        label_default = "System" if kind == "system" else wid.title()
        label = _clean_short_str(entry.get("label"), f"workspaces[{wid}].label", label_default, 32)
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
            "kind": kind,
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
    _resolve_workspace_kinds(workspaces, local_owner)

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
            ("quota_dir", 200), ("agy_bin", 200), ("hc_bin", 200), ("trusted_root_prefix", 200), ("skills_dir", 200),
        ):
            if key_str in raw_rt and raw_rt[key_str] is not None:
                val = raw_rt[key_str]
                if not isinstance(val, str) or CONTROL_OR_TAG_RE.search(val) or len(val.strip()) > max_len:
                    raise ValueError(f"invalid runtime.{key_str}")
                rt[key_str] = val.strip()
        if "agent_blocked_seconds" in raw_rt:
            seconds = raw_rt["agent_blocked_seconds"]
            if type(seconds) is not int or not 60 <= seconds <= 86400:
                raise ValueError("runtime.agent_blocked_seconds must be an integer from 60 to 86400")
            rt["agent_blocked_seconds"] = seconds
        if "rescuers" in raw_rt:
            rescuers = raw_rt["rescuers"]
            if (not isinstance(rescuers, list) or len(rescuers) > 8
                    or any(not isinstance(name, str) or not ORCHESTRATOR_RE.fullmatch(name)
                           or HC_ADDRESS_RE.fullmatch(name) for name in rescuers)
                    or len(set(rescuers)) != len(rescuers)):
                raise ValueError("runtime.rescuers must be an ordered list of up to eight distinct local terminal names"
                                 " that cannot be read as an hc address (t followed by letters or digits)")
            rt["rescuers"] = list(rescuers)
        if "host_pressure_profile" in raw_rt:
            profile = raw_rt["host_pressure_profile"]
            if not isinstance(profile, str) or profile not in ("auto", "laptop", "workstation", "server"):
                raise ValueError("invalid runtime.host_pressure_profile")
            rt["host_pressure_profile"] = profile
        if "single_user" in raw_rt and raw_rt["single_user"] is not None:
            if not isinstance(raw_rt["single_user"], bool):
                raise ValueError("runtime.single_user must be true or false")
            rt["single_user"] = raw_rt["single_user"]
        if "local_apps" in raw_rt:
            apps = raw_rt["local_apps"]
            if not isinstance(apps, list) or not all(isinstance(a, str) and a in ALLOWED_LOCAL_APPS for a in apps):
                raise ValueError("runtime.local_apps must be a list of canonical local app names")
            rt["local_apps"] = list(dict.fromkeys(apps))
        if "local_app_roots" in raw_rt and raw_rt["local_app_roots"] is not None:
            lar = raw_rt["local_app_roots"]
            if not isinstance(lar, dict):
                raise ValueError("runtime.local_app_roots must be a JSON object")
            clean_lar: Dict[str, List[str]] = {}
            for app_k, paths_v in lar.items():
                if not isinstance(app_k, str) or app_k not in ALLOWED_LOCAL_APPS:
                    raise ValueError(f"invalid runtime.local_app_roots key: {app_k!r}")
                if not isinstance(paths_v, list) or not all(isinstance(x, str) and len(x.strip()) <= 200 and not CONTROL_OR_TAG_RE.search(x) for x in paths_v):
                    raise ValueError(f"invalid runtime.local_app_roots[{app_k}]")
                clean_lar[app_k.strip().lower()] = [x.strip() for x in paths_v if x.strip()]
            rt["local_app_roots"] = clean_lar
        if "skills_dirs" in raw_rt and raw_rt["skills_dirs"] is not None:
            rt["skills_dirs"] = _validate_skills_dirs(raw_rt["skills_dirs"], "runtime.skills_dirs")
        if "routines" in raw_rt and raw_rt["routines"] is not None:
            rt["routines"] = _validate_routine_sources(raw_rt["routines"])
        if raw_rt.get("agent_currency") is not None:
            try:
                import agent_currency
            except ImportError:  # a copy published without the module ignores the key, like any older Steer
                agent_currency = None
            if agent_currency is not None:
                rt["agent_currency"] = agent_currency.validate_settings(raw_rt["agent_currency"])

    return {
        "schema": "steer-config.v1",
        "app_name": app_name,
        "owner_name": owner_name,
        "host_label": host_label,
        "default_icon": default_icon,
        "local_owner": local_owner,
        "system_owner": local_owner if raw.get("local_owner") else None,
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
                "kind": ws.get("kind") or "workspace",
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


def workspace_label(owner: Any, config: Optional[Dict[str, Any]] = None) -> str:
    """Configured display label for a workspace id, falling back to title-casing unknown ids."""
    raw = str(owner or "").strip()
    if not raw:
        return ""
    cfg = config if isinstance(config, dict) else get_config()
    for ws in cfg.get("workspaces") or ():
        if isinstance(ws, dict) and ws.get("id") == raw:
            lbl = str(ws.get("label") or "").strip()
            if lbl:
                return lbl
    return raw.replace("-", " ").title()


ROLE_ACRONYMS: Dict[str, str] = {"qa": "QA", "cro": "CRO", "seo": "SEO", "pm": "PM", "ops": "Ops", "ui": "UI",
                                 "api": "API", "sre": "SRE"}


def role_label(role: Any, config: Optional[Dict[str, Any]] = None) -> str:
    """A role id for people, led by its workspace's label: "brightpath-orchestrator" -> "Bright Path",
    "shop-proj-ads" -> "Shop Ads", "lab-tools" -> "Lab Tools"."""
    raw = str(role or "").strip().lower()
    cfg = config if isinstance(config, dict) else get_config()
    ids = sorted((str(ws.get("id") or "") for ws in cfg.get("workspaces") or () if isinstance(ws, dict)),
                 key=len, reverse=True)
    ws_id = next((w for w in ids if w and (raw == w or raw.startswith(w + "-"))), "")
    rest = raw[len(ws_id):].lstrip("-") if ws_id else raw
    if rest.startswith("proj-"):
        rest = rest[len("proj-"):]
    if rest == "orchestrator":
        rest = ""
    words = [ROLE_ACRONYMS.get(part, part.title()) for part in re.split(r"[-_]+", rest) if part]
    head = workspace_label(ws_id, cfg) if ws_id else ""
    return " ".join([head, *words]).strip()[:80] or raw


# ---- Operator theme palettes (canonical source: shared/design-tokens.json; identical built-in fallback).
# One copy shared by desk_d.py and steer_cli.py (both import it from here). HS328: three curated themes; the CSS
# (static/css/tokens.css + themes.css) carries the same values, pinned by tests/test_theme_tokens.py.
OPERATOR_THEME_KEYS: Tuple[str, ...] = ("dither", "kyoto", "paper")
RESOLVED_THEME_KEYS: Tuple[str, ...] = ("dither-dark", "dither-light", "kyoto", "paper-dark", "paper-light")
# Themes that follow the OS scheme and resolve to "<theme>-dark" / "<theme>-light" palettes.
SCHEME_PAIRED_THEME_KEYS: Tuple[str, ...] = ("dither", "paper")
# Retired theme keys -> survivor. Applied before the allowlist so stored meta rows and stale PWAs keep working.
THEME_ALIASES: Dict[str, str] = {"classic": "dither", "forest": "kyoto", "ceramic": "paper"}
# Resolved keys written by pre-HS328 snapshots -> today's resolved key (old "paper" was always the light palette).
LEGACY_RESOLVED_THEME_KEYS: Dict[str, str] = {
    "classic-dark": "dither-dark", "classic-light": "dither-light", "forest": "kyoto",
    "paper": "paper-light", "ceramic": "paper-dark",
}
DEFAULT_OPERATOR_THEME: Tuple[str, str] = ("dither", "dark")
THEME_SCHEMES: Tuple[str, ...] = ("dark", "light")
THEME_TOKEN_KEYS: Tuple[str, ...] = (
    "bg", "card", "surface", "border", "ink", "body", "muted", "approve",
    "action", "actionRail", "actionInk", "actionBg", "actionBorder",
)
# WCAG AA+ semantic tokens layered onto every resolved palette by scheme.
THEME_SEMANTIC_TOKENS: Dict[str, Dict[str, str]] = {
    "dark": {"warn": "#E5A95C", "danger": "#F08A7B"},
    "light": {"warn": "#9A5618", "danger": "#B33A2B"},
}
THEME_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
THEME_RGBA_RE = re.compile(r"^rgba\(\d{1,3},\s*\d{1,3},\s*\d{1,3},\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\)$")
# "approve" feeds --steer-accent, the colour of data marks in visuals. It equals the PWA's --approve everywhere
# except Dither, which keeps two meanings apart on purpose: the PWA's --approve is the solid-ink Approve button,
# while visuals take the violet --dither ink (tests/test_theme_tokens.py pins that one documented exception).
_BUILTIN_THEME_PALETTES: Dict[str, Dict[str, str]] = {
    "dither-dark": {
        "scheme": "dark", "bg": "#0B0B0C", "card": "#131315", "surface": "#1B1B1E", "border": "#26262A",
        "ink": "#EDEDEA", "body": "#C9C9C5", "muted": "#8E8E93", "approve": "#9C81F7", "action": "#7AA7F9",
        "actionRail": "#6C9CF7", "actionInk": "#9CC0FF", "actionBg": "rgba(108, 156, 247, 0.13)",
        "actionBorder": "rgba(122, 167, 249, 0.34)",
    },
    "dither-light": {
        "scheme": "light", "bg": "#F4F1EA", "card": "#FBF9F4", "surface": "#E9E5DB", "border": "#DCD6C9",
        "ink": "#1C1B19", "body": "#3D3A35", "muted": "#66625A", "approve": "#5F3BBB", "action": "#275DAD",
        "actionRail": "#356EC2", "actionInk": "#1E4E96", "actionBg": "rgba(39, 93, 173, 0.08)",
        "actionBorder": "rgba(39, 93, 173, 0.26)",
    },
    "kyoto": {
        "scheme": "dark", "bg": "#121520", "card": "#1A1E2D", "surface": "#20253A", "border": "#2C3248",
        "ink": "#EEE8DC", "body": "#CFCAD8", "muted": "#A3A0BF", "approve": "#F2895B", "action": "#8AB4F8",
        "actionRail": "#78A6FA", "actionInk": "#A8C7FA", "actionBg": "rgba(120, 166, 250, 0.12)",
        "actionBorder": "rgba(138, 180, 248, 0.34)",
    },
    "paper-dark": {
        "scheme": "dark", "bg": "#191613", "card": "#231F1B", "surface": "#2A2520", "border": "#3A332B",
        "ink": "#EFE6D6", "body": "#D4C9B8", "muted": "#A89A88", "approve": "#8FB096", "action": "#82ADF2",
        "actionRail": "#73A1EE", "actionInk": "#A7C6F8", "actionBg": "rgba(115, 161, 238, 0.13)",
        "actionBorder": "rgba(130, 173, 242, 0.32)",
    },
    "paper-light": {
        "scheme": "light", "bg": "#F5F0E6", "card": "#FCF9F3", "surface": "#F3EDE2", "border": "#E2D7C5",
        "ink": "#24201B", "body": "#4A433A", "muted": "#6E6355", "approve": "#4E6B57", "action": "#275DAD",
        "actionRail": "#356EC2", "actionInk": "#1E4E96", "actionBg": "rgba(39, 93, 173, 0.08)",
        "actionBorder": "rgba(39, 93, 173, 0.26)",
    },
}


def _is_theme_token_value(value: Any) -> bool:
    return isinstance(value, str) and bool(THEME_HEX_RE.fullmatch(value) or THEME_RGBA_RE.fullmatch(value))


def load_theme_palettes(tokens_path: Optional[Path] = None) -> Dict[str, Dict[str, str]]:
    """Load the canonical palettes from shared/design-tokens.json; any missing/invalid entry -> built-in fallback."""
    path = Path(tokens_path) if tokens_path is not None else Path(__file__).resolve().parent / "shared" / "design-tokens.json"
    try:
        themes = json.loads(path.read_text(encoding="utf-8"))["themes"]
        out: Dict[str, Dict[str, str]] = {}
        for key in RESOLVED_THEME_KEYS:
            src = themes[key]
            if not isinstance(src, dict) or src.get("scheme") not in THEME_SCHEMES:
                raise ValueError(f"invalid theme {key}")
            pal = {"scheme": str(src["scheme"])}
            for tk in THEME_TOKEN_KEYS:
                if not _is_theme_token_value(src.get(tk)):
                    raise ValueError(f"invalid token {key}.{tk}")
                pal[tk] = str(src[tk])
            out[key] = pal
        return out
    except (OSError, ValueError, KeyError, TypeError):
        return {k: dict(v) for k, v in _BUILTIN_THEME_PALETTES.items()}


THEME_PALETTES: Dict[str, Dict[str, str]] = load_theme_palettes()


def resolve_operator_theme(theme_key: Any, scheme: Any = None) -> Dict[str, Any]:
    """Strictly resolve an allowlisted theme + OS scheme into {theme, scheme, resolved, tokens}.

    dither and paper follow the OS scheme (dither-dark / dither-light, paper-dark / paper-light); kyoto is always
    dark. Retired keys alias to their survivor first (classic -> dither, forest -> kyoto, ceramic -> paper, also
    in pinned form like "classic-light"). Raises ValueError on anything outside the allowlists.
    """
    if not isinstance(theme_key, str):
        raise ValueError("theme must be a string")
    key = theme_key.strip().lower()
    if scheme is None or (isinstance(scheme, str) and not scheme.strip()):
        req_scheme = "dark"
    elif isinstance(scheme, str) and scheme.strip().lower() in THEME_SCHEMES:
        req_scheme = scheme.strip().lower()
    else:
        raise ValueError("scheme must be 'dark' or 'light'")
    base, sep, pinned = key.partition("-")
    base = THEME_ALIASES.get(base, base)
    key = base + sep + pinned
    if base in SCHEME_PAIRED_THEME_KEYS and pinned in THEME_SCHEMES:
        req_scheme, key = pinned, base
    if key not in OPERATOR_THEME_KEYS:
        raise ValueError(f"unknown theme: must be one of {', '.join(OPERATOR_THEME_KEYS)}")
    resolved = f"{key}-{req_scheme}" if key in SCHEME_PAIRED_THEME_KEYS else key
    pal = THEME_PALETTES[resolved]
    final_scheme = pal["scheme"]
    tokens = {tk: pal[tk] for tk in THEME_TOKEN_KEYS}
    tokens.update(THEME_SEMANTIC_TOKENS[final_scheme])
    return {"theme": key, "scheme": final_scheme, "resolved": resolved, "tokens": tokens}


def canonical_resolved_theme_key(value: Any) -> Optional[str]:
    """Map a resolved key (today's or a pre-HS328 snapshot's) onto RESOLVED_THEME_KEYS; None if unknown."""
    if not isinstance(value, str):
        return None
    key = LEGACY_RESOLVED_THEME_KEYS.get(value, value)
    return key if key in RESOLVED_THEME_KEYS else None


OPERATOR_THEME_META_KEY = "operator_theme"
# Installed clients tag each rendered-theme report with the surface they run on. The phone's report wins
# whenever one exists, so a light-mode desktop app never flips the dark phone's agent visuals; a desktop-only
# operator still gets the desktop's theme. Untagged reports (stale cached clients) count as desktop.
OPERATOR_THEME_SURFACES: Tuple[str, ...] = ("phone", "desktop")


# HS327: FYI quiet hours. Plain FYI notices (kind 'notice', no options, no alert, not urgent) created inside the
# operator's local quiet window never buzz the phone; the card still waits on the deck. Questions, approvals,
# actions, alerts and anything urgent always ring. The window is whole local hours and may wrap past midnight.
# The scope widens what quiet hours hold: "fyi" (the default, and what a stored value without a scope means) holds
# plain FYIs only; "non_urgent" holds every push that is not urgent. Cards always land on the deck at once, and an
# urgent push always rings.
FYI_QUIET_META_KEY = "fyi_quiet_hours"
FYI_QUIET_DEFAULT_START_HOUR = 18
FYI_QUIET_DEFAULT_END_HOUR = 7
FYI_QUIET_SCOPES: Tuple[str, ...] = ("fyi", "non_urgent")
FYI_QUIET_DEFAULT_SCOPE = "fyi"
FYI_QUIET_FIELDS = frozenset({"enabled", "start_hour", "end_hour", "timezone", "scope"})
_TZ_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+){0,2}$")


def valid_timezone_name(name: Any) -> bool:
    """True only for a short IANA-style name that ZoneInfo can load."""
    if not isinstance(name, str) or len(name) > 64 or not _TZ_NAME_RE.match(name):
        return False
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(name)
    except Exception:
        return False
    return True


def system_timezone_name() -> str:
    """The operator's local IANA timezone: DESK_LOCAL_TZ, then TZ, then the host zone, else UTC."""
    candidates = [os.environ.get("DESK_LOCAL_TZ", ""), os.environ.get("TZ", "").lstrip(":")]
    try:
        link = os.readlink("/etc/localtime")
        if "zoneinfo/" in link:
            candidates.append(link.split("zoneinfo/", 1)[1])
    except OSError:
        pass
    try:
        candidates.append(Path("/etc/timezone").read_text(encoding="utf-8").strip())
    except OSError:
        pass
    return next((c for c in candidates if valid_timezone_name(c)), "UTC")


def _quiet_hour(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 23:
        raise ValueError(f"{field} must be an integer hour 0-23")
    return value


def resolve_fyi_quiet_hours(patch: Any = None, base: Any = None) -> Dict[str, Any]:
    """Strictly merge a partial {enabled, start_hour, end_hour, timezone, scope} patch over base (or the defaults).

    Default: enabled, 18 -> 7 in the operator's local timezone, scope "fyi". Raises ValueError on unknown fields or
    bad values.
    """
    out: Dict[str, Any] = {
        "enabled": True,
        "start_hour": FYI_QUIET_DEFAULT_START_HOUR,
        "end_hour": FYI_QUIET_DEFAULT_END_HOUR,
        "timezone": "",
        "scope": FYI_QUIET_DEFAULT_SCOPE,
    }
    for layer in (base, patch):
        if layer is None:
            continue
        if not isinstance(layer, dict) or set(layer) - FYI_QUIET_FIELDS:
            raise ValueError(f"fyi_quiet_hours accepts only {', '.join(sorted(FYI_QUIET_FIELDS))}")
        if "enabled" in layer:
            if not isinstance(layer["enabled"], bool):
                raise ValueError("enabled must be true or false")
            out["enabled"] = layer["enabled"]
        for field in ("start_hour", "end_hour"):
            if field in layer:
                out[field] = _quiet_hour(layer[field], field)
        if "timezone" in layer:
            if not valid_timezone_name(layer["timezone"]):
                raise ValueError("timezone must be a known IANA name such as America/New_York")
            out["timezone"] = layer["timezone"]
        if "scope" in layer:
            if layer["scope"] not in FYI_QUIET_SCOPES:  # non-strings, bools and empty strings included
                raise ValueError(f"scope must be one of {', '.join(FYI_QUIET_SCOPES)}")
            out["scope"] = layer["scope"]
    if out["start_hour"] == out["end_hour"]:
        raise ValueError("start_hour and end_hour must differ")
    out["timezone"] = out["timezone"] or system_timezone_name()
    return out


def load_fyi_quiet_hours(stored_json: Any) -> Dict[str, Any]:
    """Leniently read the stored meta value field by field; anything missing or invalid keeps its default."""
    out = resolve_fyi_quiet_hours()
    try:
        stored = json.loads(str(stored_json)) if stored_json is not None else None
    except (TypeError, ValueError):
        stored = None
    if isinstance(stored, dict):
        for field in ("enabled", "start_hour", "end_hour", "timezone", "scope"):
            if field in stored:
                try:
                    out = resolve_fyi_quiet_hours({field: stored[field]}, out)
                except ValueError:
                    pass
    return out


def in_quiet_window(local_hour: int, start_hour: int, end_hour: int) -> bool:
    """Whether a local hour falls in [start, end), wrapping past midnight when start > end."""
    if start_hour < end_hour:
        return start_hour <= local_hour < end_hour
    return local_hour >= start_hour or local_hour < end_hour


def is_plain_fyi(kind: Any, options: Any, urgency: Any, alert_key: Any = None) -> bool:
    """A plain FYI notice: kind 'notice', no options, no alert identity, and not urgent."""
    return (
        str(kind or "").lower() == "notice"
        and not options
        and not alert_key
        and str(urgency or "").lower() != "urgent"
    )


def should_hold_for_quiet_hours(
    kind: Any, options: Any, urgency: Any, alert_key: Any = None, *, scope: Any = FYI_QUIET_DEFAULT_SCOPE
) -> bool:
    """Whether quiet hours keep this card's push off the phone (the caller checks the window and the switch).

    Urgent never holds. Scope "non_urgent" holds everything else; scope "fyi" holds plain FYIs only. Any other
    scope holds nothing, so a bad value rings instead of going silent.
    """
    if str(urgency or "").strip().lower() == "urgent":
        return False
    if scope == "non_urgent":
        return True
    if scope == "fyi":
        return is_plain_fyi(kind, options, urgency, alert_key)
    return False
