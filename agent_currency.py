"""Agent currency: which CLI and Steer skill versions each agent account has (`steer doctor --phase agents`).

Read-only. Steer reads and announces; it never installs, links, deletes or repairs anything here. The phase
compares, per account it can see:

- the resolved binary and version of each agent CLI against the reviewed pins (paths come from
  ``runtime.agent_currency`` in the Steer config, never from this file);
- every installed Steer skill's content hash against this Steer's own copy;
- copies without a receipt, backup files and folders, retired skills, and ``SKILL.md`` files that state a
  version or an absolute home path.

Other accounts are read only through paths this user can already read (a shared tool dir, the shared release);
a home it cannot read is reported as not verified, never guessed. Stdlib only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pwd
import re
import stat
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

MAX_PIN_BYTES = 2 * 1024 * 1024
MAX_SKILL_MD_BYTES = 512 * 1024
MAX_DIR_ENTRIES = 2000
MAX_WALK_FILES = 400
MAX_WALK_DEPTH = 4
MAX_FINDINGS_PER_KIND = 200

_SETTING_STR_KEYS = ("operator_pins", "shared_pins", "steer_pin", "shared_bin_dir")
_REL_DIR_RE = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){0,3}$")
_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f<>]")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_INSTALL_VERSION_RE = re.compile(r"/installs/[^/]+/([^/]+)/")
_VERSION_OK_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$")
_VERSION_TOKEN_RE = re.compile(r"(?<![\w.])v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?)(?![\w]|\.\d)")
_HOME_PATH_RE = re.compile(r"(?<![\w.])/(?:home|Users)/[A-Za-z_][A-Za-z0-9._-]*")
_BACKUP_RE = re.compile(r"(?:\.bak(?:[._-].*)?|\.backup(?:[._-].*)?|\.orig|\.old|~)$|^backups?(?:[._-]\d.*)?$", re.I)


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


def _read_bounded(path: Path, cap: int) -> Optional[bytes]:
    """Bytes of a regular file no larger than cap (links are followed: skill dirs are often links). None if not."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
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
    finally:
        os.close(fd)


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


# ---- Pins ----


def read_pins(path: Path) -> Tuple[Dict[str, str], str]:
    """Tool versions from a mise ``config.toml`` ([tools] name = "x") or ``mise.lock`` ([[tools.name]] version)."""
    data = _read_bounded(path, MAX_PIN_BYTES)
    if data is None:
        return {}, "unreadable"
    try:
        doc = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}, "not valid TOML"
    tools = doc.get("tools")
    if not isinstance(tools, dict):
        return {}, "no [tools] table"
    pins: Dict[str, str] = {}
    for name, value in tools.items():
        if isinstance(value, list) and value:
            value = value[0]
        if isinstance(value, dict):
            value = value.get("version")
        if isinstance(value, str) and _VERSION_OK_RE.fullmatch(value):
            pins[str(name)] = value
    return pins, ""


def _pin_for(tool: str, pins: Dict[str, str], pin_names: Dict[str, str]) -> str:
    names = ((pin_names[tool],) if tool in pin_names else ()) + dict(TOOLS)[tool]
    return next((pins[n] for n in names if n in pins), "")


def _read_commit(path: Path) -> str:
    data = _read_bounded(path, 256)
    value = data.decode("ascii", "replace").strip().lower() if data else ""
    return value if _COMMIT_RE.fullmatch(value) else ""


# ---- Tools ----


def _path_version(real: str) -> str:
    match = _INSTALL_VERSION_RE.search(real)
    value = match.group(1).split("~", 1)[0] if match else ""
    return value if _VERSION_OK_RE.fullmatch(value) else ""


def _exec_version(env: Any, path: str) -> str:
    rc, out = env.run_quiet([path, "--version"], timeout=5)
    match = _VERSION_TOKEN_RE.search(out[:400]) if rc == 0 else None
    return match.group(1) if match else ""


def install_commit(root: Path, env: Any) -> str:
    """The 40-hex commit of a Steer install: its VERSION marker, else the git HEAD of a checkout."""
    marker = _read_commit(root / "VERSION")
    if marker:
        return marker
    rc, out = env.run_quiet(["git", "-C", str(root), "rev-parse", "HEAD"], timeout=5)
    value = out.strip().lower() if rc == 0 else ""
    return value if _COMMIT_RE.fullmatch(value) else ""


def _install_updated_at(root: Path, env: Any) -> Optional[float]:
    try:
        return os.stat(root / "VERSION").st_mtime
    except OSError:
        pass
    rc, out = env.run_quiet(["git", "-C", str(root), "log", "-1", "--format=%ct"], timeout=5)
    return float(out.strip()) if rc == 0 and out.strip().isdigit() else None


def _tool_row(tool: str, path: str, version: str, pin: str, pin_source: str, *, shared: bool) -> Dict[str, Any]:
    if not path:
        status = "missing" if pin else "absent"
    elif not pin:
        status = "unpinned"
    elif not version:
        status = "unknown"
    else:
        status = "ok" if version == pin else "drift"
    return {"tool": tool, "path": path, "version": version, "pin": pin, "pin_source": pin_source,
            "status": status, "shared": shared}


def _steer_row(resolved: str, commit: str, pin: str, pin_source: str, *, shared: bool) -> Dict[str, Any]:
    row = _tool_row("steer", resolved, commit, pin, pin_source, shared=shared)
    row["version"], row["pin"] = commit[:12], pin[:12]
    return row


def collect_tools(account: Dict[str, Any], ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    env, cfg = ctx["env"], ctx["settings"]
    shared_roots = ctx["shared_tool_roots"]
    rows: List[Dict[str, Any]] = []
    for tool, _names in TOOLS:
        if account["self"]:
            found = env.which(tool) or ""
        else:
            candidate = Path(cfg["shared_bin_dir"]) / tool if cfg.get("shared_bin_dir") else None
            found = str(candidate) if candidate is not None and os.path.lexists(candidate) else ""
        real = os.path.realpath(found) if found else ""
        shared = bool(real) and _under(real, shared_roots)
        if tool == "steer":
            rows.append(_steer_tool(account, found, real, ctx))
            continue
        pins, source = (ctx["shared_pins"], "shared") if (shared or not account["self"]) else (ctx["operator_pins"], "operator")
        pin = _pin_for(tool, pins, cfg["pin_names"])
        version = _path_version(real) if real else ""
        if real and not version and account["self"]:
            version = _exec_version(env, found)
        rows.append(_tool_row(tool, real, version, pin, source if pin else "", shared=shared))
    return rows


def _steer_tool(account: Dict[str, Any], found: str, real: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
    env = ctx["env"]
    shared_release = ctx["shared_release"]
    if not account["self"]:
        # Another account's `steer` is the shared release: that is the only copy this user can read for it.
        if not shared_release["present"]:
            return _tool_row("steer", "", "", "", "", shared=True)
        pin = ctx["steer_pin"] or ctx["install_commit"]
        return _steer_row(shared_release["path"], shared_release["commit"], pin,
                          "steer_pin" if ctx["steer_pin"] else "this install", shared=True)
    root = Path(real).parent if real else env.paths.repo_dir
    same = bool(real) and root.resolve() == env.paths.repo_dir.resolve()
    commit = ctx["install_commit"] if (same or not real) else (_read_commit(root / "VERSION") or install_commit(root, env))
    shared = bool(real) and shared_release["present"] and _under(real, [shared_release["real"]])
    pin = ctx["steer_pin"] or (ctx["install_commit"] if not same and real else "")
    source = "steer_pin" if ctx["steer_pin"] else ("this install" if pin else "")
    return _steer_row(real or str(env.paths.repo_dir / "steer"), commit, pin, source, shared=shared)


# ---- Shared release ----


def shared_release_state(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """The multi-user shared release next to the Steer answering (nothing here when the dir is absent)."""
    import steer_setup

    env = ctx["env"]
    root = env.shared_release_dir
    out: Dict[str, Any] = {"present": root.is_dir(), "path": str(root), "real": "", "commit": "", "intact": None,
                           "matches_install": None, "published_at": None, "stale_hours": None,
                           "stale_skills": [], "missing_skills": [], "skills": []}
    if not out["present"]:
        return out
    out["real"] = os.path.realpath(root)
    out["commit"] = _read_commit(root / "VERSION")
    marker = steer_setup._read_marker(root / "CONTENT-SHA256")
    actual = steer_setup.shared_release_content_sha256(root)
    out["intact"] = bool(marker) and actual == marker
    try:
        out["published_at"] = _iso(os.stat(root).st_mtime)
        published = os.stat(root).st_mtime
    except OSError:
        published = None
    reference = ctx["reference_skills"]
    try:
        names = sorted(p.name for p in (root / "skills").iterdir() if (p / "SKILL.md").is_file())
    except OSError:
        names = []
    out["skills"] = names
    for name in names:
        have = steer_setup._skill_tree_sha256(root / "skills" / name)
        if name in reference and have != reference[name]:
            out["stale_skills"].append(name)
    mine = ctx["install_commit"]
    target = ctx["steer_pin"] or mine
    if out["commit"] and target:
        out["matches_install"] = out["commit"] == target and not out["stale_skills"]
    elif out["stale_skills"]:
        out["matches_install"] = False
    if out["matches_install"] is False:
        since = max(t for t in (published, ctx["install_updated_at"]) if t is not None) if (
            published is not None or ctx["install_updated_at"] is not None) else None
        if since is not None:
            out["stale_hours"] = round(max(0.0, ctx["now"] - since) / 3600, 1)
    return out


# ---- Skills ----


def reference_skills(repo_dir: Path) -> Dict[str, str]:
    """name -> tree sha256 of every skill this Steer ships."""
    import steer_setup

    out: Dict[str, str] = {}
    try:
        names = sorted(p.name for p in (repo_dir / "skills").iterdir() if (p / "SKILL.md").is_file())
    except OSError:
        return out
    for name in names:
        digest = steer_setup._skill_tree_sha256(repo_dir / "skills" / name)
        if digest:
            out[name] = digest
    return out


def read_receipt(skill_real: Path) -> Tuple[str, Dict[str, Any]]:
    """('none'|'invalid'|'ok', receipt) for the copy at skill_real: ``<skills dir>/.steer-receipts/<name>.json``."""
    data = _read_bounded(skill_real.parent / RECEIPT_DIRNAME / f"{skill_real.name}.json", 16 * 1024)
    if data is None:
        return "none", {}
    try:
        doc = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return "invalid", {}
    ok = (isinstance(doc, dict) and doc.get("schema") == RECEIPT_SCHEMA and doc.get("skill") == skill_real.name
          and isinstance(doc.get("tree_sha256"), str) and _SHA256_RE.fullmatch(doc["tree_sha256"]))
    return ("ok", doc) if ok else ("invalid", {})


def _backup_names(root: Path) -> List[str]:
    """Backup-looking files and folders inside one real skill folder (bounded walk, links never followed)."""
    found: List[str] = []
    seen = 0
    base_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        depth = len(Path(dirpath).parts) - base_depth
        for name in sorted(dirnames) + sorted(filenames):
            seen += 1
            if _BACKUP_RE.search(name):
                found.append((Path(dirpath) / name).relative_to(root).as_posix())
        dirnames[:] = [d for d in dirnames if not _BACKUP_RE.search(d)] if depth < MAX_WALK_DEPTH else []
        if seen > MAX_WALK_FILES:
            break
    return found


def scan_statements(skill_md: Path) -> Dict[str, Any]:
    """Version numbers and absolute home paths a SKILL.md states (line numbers and the version token only)."""
    data = _read_bounded(skill_md, MAX_SKILL_MD_BYTES)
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


def collect_skills(account: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    import steer_setup

    home: Path = account["home"]
    label = "" if account["self"] else account["account"]
    cfg = ctx["settings"]
    reference: Dict[str, str] = ctx["reference_skills"]
    shared_roots = ctx["shared_skill_roots"]
    retired = set(cfg["retired_skills"])
    dirs: List[Dict[str, Any]] = []
    skills: Dict[str, Dict[str, Any]] = {}  # real path -> record (one per real folder, however many dirs reach it)
    statements: Dict[str, Dict[str, Any]] = {}
    findings: List[Dict[str, Any]] = []

    def finding(kind: str, subject: str, detail: str, *, needs: str = "agent", key: str = "") -> None:
        findings.append({"kind": kind, "subject": subject, "detail": detail, "needs": needs,
                         "key": key or f"{account['account']}:{kind}:{subject}"})

    for rel in cfg["skill_dirs"]:
        root = home / rel
        shown = _show(root, home, label)
        try:
            with os.scandir(root) as listing:
                entries = sorted(listing, key=lambda e: e.name)[:MAX_DIR_ENTRIES]
        except FileNotFoundError:
            dirs.append({"dir": shown, "present": False})
            continue
        except OSError:
            dirs.append({"dir": shown, "present": True, "readable": False})
            continue
        count = 0
        for entry in entries:
            name = entry.name
            if name == RECEIPT_DIRNAME:
                continue
            if _BACKUP_RE.search(name):
                finding("skill-backup", f"{shown}/{name}", "backup file or folder in a skill directory")
                continue
            if name.startswith("."):
                continue
            skill_md = Path(entry.path) / "SKILL.md"
            if not skill_md.is_file():
                continue
            count += 1
            real = os.path.realpath(entry.path)
            if name in retired:
                finding("skill-retired", f"{shown}/{name}", "retired skill is still installed")
            md_real = os.path.realpath(skill_md)
            if md_real not in statements:
                statements[md_real] = {"skill": name, "path": f"{shown}/{name}/SKILL.md", **scan_statements(skill_md)}
            if name not in reference:
                continue
            record = skills.get(real)
            if record is not None:
                record["via"].append(shown)
                continue
            is_link = entry.is_symlink()
            managed = _under(real, shared_roots)
            digest = steer_setup._skill_tree_sha256(Path(real))
            state = "unreadable" if digest is None else ("current" if digest == reference[name] else "stale")
            record = {"skill": name, "path": _show(real, home, label), "via": [shown], "state": state,
                      "sha256": (digest or "")[:12], "want": reference[name][:12],
                      "provenance": "shared-release" if managed else ("link" if is_link else "copy"),
                      "receipt": "managed" if managed else "none"}
            if not managed:
                receipt_state, receipt = read_receipt(Path(real))
                if receipt_state == "ok":
                    record["receipt"] = "ok" if receipt["tree_sha256"] == digest else "modified"
                else:
                    record["receipt"] = receipt_state
                if os.path.isdir(real):
                    for rel_name in _backup_names(Path(real))[:20]:
                        finding("skill-backup", f"{record['path']}/{rel_name}", "backup file or folder inside a skill")
            skills[real] = record
        dirs.append({"dir": shown, "present": True, "readable": True, "skills": count})

    for record in skills.values():
        name, where = record["skill"], record["path"]
        if record["state"] == "stale":
            finding("skill-stale", where, f"{name} {record['sha256']} differs from this Steer's {record['want']}",
                    needs="sudo" if record["provenance"] == "shared-release" else "agent",
                    key=f"shared-skill:{name}" if record["provenance"] == "shared-release" else "")
        elif record["state"] == "unreadable":
            finding("skill-unreadable", where, f"{name} could not be hashed (unreadable, oversized or holds links)")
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
    return {"dirs": dirs, "skills": sorted(skills.values(), key=lambda r: (r["skill"], r["path"])),
            "skill_files_scanned": len(statements), "findings": findings}


# ---- Collect ----


def list_accounts(cfg: Dict[str, Any], env: Any, *, all_accounts: bool) -> List[Dict[str, Any]]:
    """This user, plus (all_accounts) each non-system workspace's ``<id>-agent`` account that exists here."""
    me = _username(env.uid)
    out = [{"account": me, "self": True, "home": env.paths.home}]
    if not all_accounts:
        return out
    for ws in cfg.get("workspaces") or []:
        if ws.get("kind") == "system" or ws["id"] == cfg.get("local_owner"):
            continue
        name = f"{ws['id']}-agent"
        home = _account_home(name)
        if name != me and home is not None:
            out.append({"account": name, "self": False, "home": home, "workspace": ws["id"]})
    return out


def collect(cfg: Dict[str, Any], env: Any, *, all_accounts: bool = False, now: Optional[float] = None) -> Dict[str, Any]:
    """The full read-only report. Never raises for a missing or unreadable path: that is itself a result."""
    now = time.time() if now is None else float(now)
    cfg_settings = settings(cfg)
    home = env.paths.home
    ctx: Dict[str, Any] = {"env": env, "settings": cfg_settings, "now": now,
                           "reference_skills": reference_skills(env.paths.repo_dir)}
    pins_report: List[Dict[str, Any]] = []
    for scope in ("operator", "shared"):
        raw = cfg_settings.get(f"{scope}_pins")
        pins, error = read_pins(_expand(raw, home)) if raw else ({}, "not configured")
        ctx[f"{scope}_pins"] = pins
        pins_report.append({"scope": scope, "path": _show(_expand(raw, home), home) if raw else "",
                            "tools": len(pins), "error": error})
    ctx["steer_pin"] = _read_commit(_expand(cfg_settings["steer_pin"], home)) if cfg_settings.get("steer_pin") else ""
    ctx["install_commit"] = install_commit(env.paths.repo_dir, env)
    ctx["install_updated_at"] = _install_updated_at(env.paths.repo_dir, env)
    bin_dir = cfg_settings.get("shared_bin_dir") or ""
    ctx["shared_tool_roots"] = [os.path.realpath(str(Path(bin_dir).parent))] if bin_dir else []
    release_root = env.shared_release_dir
    ctx["shared_skill_roots"] = sorted({str(release_root.parent), os.path.realpath(release_root.parent)}) if release_root.is_dir() else []
    shared_release = ctx["shared_release"] = shared_release_state(ctx)

    accounts: List[Dict[str, Any]] = []
    for account in list_accounts(cfg, env, all_accounts=all_accounts):
        row: Dict[str, Any] = {"account": account["account"], "self": account["self"],
                               "home": "~" if account["self"] else f"~{account['account']}"}
        tools = collect_tools(account, ctx)
        for tool in tools:
            tool["path"] = _show(tool["path"], home) if tool["path"] else ""
        row["tools"] = tools
        row["tools_resolution"] = "PATH" if account["self"] else "shared tool dir (its PATH is not readable from here)"
        findings: List[Dict[str, Any]] = []
        for tool in tools:
            if tool["status"] not in ("drift", "missing"):
                continue
            if tool["tool"] == "steer" and tool["shared"]:
                continue  # reported once, as the shared release finding below
            detail = (f"{tool['tool']} {tool['version']} is not the reviewed pin {tool['pin']}" if tool["status"] == "drift"
                      else f"{tool['tool']} is pinned at {tool['pin']} but not installed")
            findings.append({"kind": f"tool-{tool['status']}", "subject": tool["tool"], "detail": detail,
                             "needs": "sudo" if tool["shared"] or not account["self"] else "agent",
                             "key": f"tool:{tool['path'] or tool['tool']}:{tool['pin']}"})
        readable = account["self"] or os.access(account["home"], os.R_OK | os.X_OK)
        row["home_readable"] = bool(readable)
        if readable:
            skills = collect_skills(account, ctx)
            row.update(skill_dirs=skills["dirs"], skills=skills["skills"], skill_files_scanned=skills["skill_files_scanned"])
            findings.extend(skills["findings"])
        else:
            row.update(skill_dirs=None, skills=None, skill_files_scanned=0)
        row["findings"] = findings
        row["drift"] = len(findings)
        accounts.append(row)

    shared_findings: List[Dict[str, Any]] = []
    if shared_release["present"]:
        if shared_release["intact"] is False:
            shared_findings.append({"kind": "shared-release-unverified", "subject": "shared release", "needs": "sudo",
                                    "detail": "no valid CONTENT-SHA256 marker, or its files do not match it",
                                    "key": "shared-release:content"})
        if shared_release["matches_install"] is False:
            have = shared_release["commit"][:12] or "unknown"
            want = (ctx["steer_pin"] or ctx["install_commit"])[:12] or "unknown"
            if have != want:
                parts = [f"shared release {have} is not this Steer's {want}"]
            else:  # same commit, different bytes: this Steer's skills were edited after that release was cut
                parts = [f"shared release {have} is the right commit, but its skills are not this Steer's"]
            if shared_release["stale_skills"]:
                parts.append("stale skills: " + ", ".join(shared_release["stale_skills"]))
            if shared_release["stale_hours"] is not None:
                parts.append(f"for {shared_release['stale_hours']:g} h")
            shared_findings.append({"kind": "shared-release-stale", "subject": "shared release", "needs": "sudo",
                                    "detail": "; ".join(parts), "key": "shared-release:version"})
    shared_view = {k: v for k, v in shared_release.items() if k != "real"}
    shared_view["path"] = _show(shared_view["path"], home)

    by_kind: Dict[str, int] = {}
    unique: Dict[str, Dict[str, Any]] = {}
    for item in [f for a in accounts for f in a["findings"]] + shared_findings:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
        unique.setdefault(item["key"], item)
    needs_sudo = sorted({f["key"] for f in unique.values() if f["needs"] == "sudo"})
    return {
        "schema": SCHEMA,
        "generated_at": _iso(now),
        "all_accounts": bool(all_accounts),
        "steer": {"commit": ctx["install_commit"], "path": _show(env.paths.repo_dir, home),
                  "skills": sorted(ctx["reference_skills"])},
        "pins": pins_report,
        "shared_release": shared_view,
        "shared_findings": shared_findings,
        "accounts": accounts,
        "drift": {"total": sum(by_kind.values()), "unique": len(unique), "by_kind": dict(sorted(by_kind.items())),
                  "needs_sudo": len(needs_sudo), "unverified_accounts": sum(1 for a in accounts if not a["home_readable"])},
    }


# ---- Doctor phase ----


def _join(items: List[str], limit: int = 4) -> str:
    return "; ".join(items[:limit]) + (f"; and {len(items) - limit} more" if len(items) > limit else "")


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
            row(f"pins.{pin['scope']}", "warn", f"{pin['path']}: {pin['error']}", "point runtime.agent_currency at a readable pin file")
        else:
            row(f"pins.{pin['scope']}", "pass", f"{pin['path']}: {pin['tools']} pinned tools")
    shared = report["shared_release"]
    if shared["present"]:
        bad = [f["detail"] for f in report["shared_findings"]]
        row("shared-release", "warn" if bad else "pass",
            _join(bad) if bad else f"{shared['path']} is this Steer ({shared['commit'][:12]}), {len(shared['skills'])} skills",
            "republish the shared release from this Steer version (a root step)")
    for account in report["accounts"]:
        name = account["account"]
        tools = account["tools"]
        off = [f["detail"] for f in account["findings"] if f["kind"].startswith("tool-")]
        seen = [t for t in tools if t["status"] != "absent"]
        summary = ", ".join(f"{t['tool']} {t['version'] or '?'}{' (no pin)' if t['status'] == 'unpinned' else ''}"
                            for t in seen) or "no agent CLIs found"
        if not off:
            # A shared binary behind its pin is one finding for the release, not one per account; still say it here.
            off = [f"{t['tool']} {t['version'] or '?'} is not the reviewed pin {t['pin']} (shared, counted once)"
                   for t in tools if t["status"] == "drift"]
        row(f"{name}.tools", "warn" if off else "pass", _join(off) if off else summary,
            "move the binary to its pin through the reviewed update, or update the pin")
        if not account["home_readable"]:
            row(f"{name}.skills", "skip", "home is not readable from this account; run this phase as that account to check its skills")
            continue
        skill_bad = [f"{f['subject']}: {f['detail']}" for f in account["findings"]
                     if f["kind"] in ("skill-stale", "skill-unreadable", "skill-unreceipted", "skill-modified")]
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
    """`steer doctor --phase agents [--all] [--json]`. Exit 0 clean, 1 drift (see doctor_exit_code)."""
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
    drift = report["drift"]["total"] + (1 if config_error else 0)
    return {"ok": drift == 0, "verdict": "drift" if drift else "pass", "phase": "agents",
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
    print(f"Result: {res['verdict'].upper()} · {drift['total']} drift ({drift['unique']} unique, {drift['needs_sudo']} need root)"
          f" · {drift['unverified_accounts']} accounts not verified · {kinds}")


# ---- Playbook guard (`agent-currency` preset, off by default) ----


def hands_needed(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Findings only the operator can clear: a root sync of a shared tool, or a shared copy stale for over a day."""
    out: Dict[str, Dict[str, Any]] = {}
    stale_hours = report["shared_release"].get("stale_hours")
    for item in [f for a in report["accounts"] for f in a["findings"]] + report["shared_findings"]:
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
    """The agent-facing note: at most five plain lines, no paths beyond what the doctor already shows."""
    drift = report["drift"]
    lines: List[str] = []
    if drift["total"]:
        kinds = ", ".join(f"{k} {v}" for k, v in drift["by_kind"].items())
        lines.append(f"{drift['unique']} drift items: {kinds}.")
    shared = report["shared_release"]
    if shared.get("present") and shared.get("matches_install") is False:
        lines.append(f"The shared Steer release is {shared['commit'][:12] or 'unknown'}, behind the host's Steer.")
    tool_lines = sorted({f["detail"] for a in report["accounts"] for f in a["findings"] if f["kind"].startswith("tool-")})
    lines.extend(tool_lines[:2])
    if hands:
        lines.append("The operator has a card for the root steps; agents do not run them.")
    elif drift["total"]:
        lines.append("Nothing here needs the operator. Run `steer doctor --phase agents` for the list.")
    lines = lines[:5]
    summary = (f"agent currency: {drift['unique']} drift items" + (", root steps carded to the operator" if hands else "")
               if drift["total"] else "")
    keys = sorted({f["key"] for a in report["accounts"] for f in a["findings"]} | {f["key"] for f in report["shared_findings"]})
    return {"schema": NOTE_SCHEMA, "generated_at": report["generated_at"], "digest": _digest(keys) if keys else "",
            "summary": summary, "lines": lines}


def _write_json_atomic(path: Path, value: Dict[str, Any], mode: int) -> bool:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(value, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def note_paths(cfg: Dict[str, Any], state_dir: Path) -> List[Tuple[Path, int]]:
    """Where the note goes: the operator's state dir, and each workspace's existing read-only snapshot dir."""
    out: List[Tuple[Path, int]] = [(state_dir / NOTE_FILENAME, 0o600)]
    rt = cfg.get("runtime") or {}
    snapshot = str(rt.get("snapshot_dir") or "").strip()
    if snapshot and not rt.get("single_user"):
        for ws in cfg.get("workspaces") or []:
            if ws.get("kind") != "system" and ws["id"] != cfg.get("local_owner") and (Path(snapshot) / ws["id"]).is_dir():
                out.append((Path(snapshot) / ws["id"] / NOTE_FILENAME, 0o640))
    return out


def read_note(path: Path) -> Dict[str, Any]:
    """The note at path (operator: state dir; workspace account: its snapshot dir). {} when there is none."""
    data = _read_bounded(path, 64 * 1024)
    try:
        doc = json.loads(data) if data else {}
    except (ValueError, UnicodeDecodeError):
        return {}
    if not isinstance(doc, dict) or doc.get("schema") != NOTE_SCHEMA:
        return {}
    if not isinstance(doc.get("digest"), str) or not isinstance(doc.get("summary"), str):
        return {}
    return doc


def _card_steps(hands: List[Dict[str, Any]]) -> List[str]:
    steps: List[str] = []
    if any(f["kind"].startswith("shared-release") or f["kind"] == "skill-stale" for f in hands):
        steps.append("Republish the shared Steer release from the Steer version running on this host (the reviewed root step).")
    tools = [f["detail"] for f in hands if f["kind"].startswith("tool-")]
    if tools:
        steps.append("Run the reviewed shared tool sync so the shared binaries match their pins.")
    steps.append("Ask System to run the agents doctor phase for all accounts and confirm it is clean.")
    return steps


def run_guard(config: Dict[str, Any], *, db_path: Any, now: Optional[float] = None, env: Any = None) -> str:
    """One daily pass: an Action card only when the operator's hands are needed, otherwise an agent-facing note.

    Returns 'quiet' (no drift) or 'checked'. Never installs or repairs; the card and the note only announce.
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
    report = collect(config, env, all_accounts=True, now=now)
    hands = hands_needed(report)
    note = build_note(report, hands)
    path = Path(db_path)
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as conn:
        state = steer_guards._meta_read(conn, GUARD_META_KEY)
    if not isinstance(state, dict):
        state = {}
    if note["digest"] != (state.get("note_digest") or ""):
        for target, mode in note_paths(config, env.paths.state_dir):
            _write_json_atomic(target, note, mode)
        state["note_digest"] = note["digest"]
    card_digest = _digest(f["key"] for f in hands) if hands else ""
    if hands and card_digest != state.get("card_digest"):
        context = "## Needs root\n" + "\n".join(f"- {f['subject']}: {f['detail']}" for f in hands[:12])
        argv = ["action", "--topic", GUARD_TOPIC, "--routine", GUARD_TOPIC, "--urgency", "routine",
                "--subject", "Agent tools and skills need a root sync",
                "--body", "Shared agent tools or the shared Steer release are behind what was reviewed. "
                          "Only you can run the root sync; agents keep working on the current copies until then.",
                "--unblocks", "Every agent account gets the reviewed CLI and skill versions.",
                "--hint", "sudo", "--context", context, "--owner", steer_guards.alert_owner(config),
                "--db", str(path), "--send"]
        for step in _card_steps(hands):
            argv += ["--step", step]
        args = steer_cli.build_parser().parse_args(argv)
        steer_cli.handle_ask_or_notice(args, kind="action", caller_user=steer_cli.OPERATOR_USERNAME, caller_biz=None)
    state["card_digest"] = card_digest
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as conn:
        steer_guards._meta_write(conn, GUARD_META_KEY, state)
    return "checked" if report["drift"]["total"] else "quiet"
