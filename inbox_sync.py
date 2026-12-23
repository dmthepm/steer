#!/usr/bin/env python3
"""inbox_sync.py: Periodic background sync for Steer (run by desk-drain.timer every 30s).

1. Opt-in only (`--legacy-ledger`): syncs open items from an optional legacy ledger.json into desk.db.
2. Ingests rich `desk-card` JSON drops sent by workspace agents via `prompt-platform --file`
   under the configured inbox directory (zero sudo, preserves UID isolation).
3. Fires native iOS Web Push notifications for every brand-new card that arrives.
4. Drains queued hc/gate-prompt deliveries so busy orchestrators never miss a decision.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boxes_state
import desk_d
import focus_state
import steer_config
import steer_paths
from steer_validate import (
    MAX_CONTEXT_TEXT,
    MAX_SNAPSHOT_BYTES,
    PREFLIGHT_FIXES,
    card_kind,
    MAX_INLINE_MEDIA_ITEMS,
    MAX_INLINE_MEDIA_TOTAL_BYTES,
    decode_inline_media,
    decode_inline_raster_image,
    decode_inline_video,
    is_project_link,
    missing_linear_project_link,
    parse_card_options,
    preflight_card_problem,
    validate_action_meta,
)
try:
    import legacy_bridge
except ImportError:
    legacy_bridge = None  # Optional in standalone public Steer releases
import webpush

_RT_CFG = dict(steer_config.get_config().get("runtime") or {})
DEFAULT_INBOX_DIR = Path(
    os.environ.get("STEER_INBOX_DIR") or str(_RT_CFG.get("inbox_dir") or "~/.local/state/steer/inbox")
).expanduser()
DEFAULT_MEDIA_DIR = steer_paths.state_dir() / "media"
DEFAULT_WORKSPACE_PROJECTS_CACHE = steer_paths.state_dir() / "workspace-projects.json"
DEFAULT_SNAPSHOT_BASE_DIR = Path(
    os.environ.get("STEER_SNAPSHOT_DIR") or str(_RT_CFG.get("snapshot_dir") or "/run/steer-users")
)
SNAPSHOT_FILENAME = "steer-cards.json"
SNAPSHOT_RECENT_DAYS = 7
SNAPSHOT_MAX_CARDS = 100
SNAPSHOT_BUSINESS_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
# A gate envelope's file name: <workspace id>-<sequence>. Only the final run of ASCII digits is the sequence.
GATE_ENVELOPE_STEM_RE = re.compile(r"(.+)-[0-9]+")

WORKSPACE_PR_RE = re.compile(r"(?:\bPR\s*#?|\bApp\s+PR\s*#)(\d{3,5})\b", re.IGNORECASE)
MAX_DIAGRAM_BYTES = 6 * 1024 * 1024
MAX_CARD_JSON_BYTES = 8 * 1024 * 1024
MAX_MEDIA_FILE_BYTES = 25 * 1024 * 1024
# Self-contained diagram fields, by written extension; the short aliases are accepted under the same cap (HS57).
DIAGRAM_FIELDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = ((".svg", ("diagram_svg", "svg")), (".html", ("diagram_html", "html")))


def _write_media_bytes_atomic(media_dir: Path, filename: str, raw: bytes) -> Path:
    media_dir.mkdir(parents=True, exist_ok=True)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    w_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    dfd = os.open(str(media_dir), dir_flags)
    try:
        tmp_name = f".{filename}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
        tfd = os.open(tmp_name, w_flags, 0o600, dir_fd=dfd)
        try:
            view = memoryview(raw)
            written = 0
            while written < len(raw):
                written += os.write(tfd, view[written:])
            os.fchmod(tfd, 0o600)
            os.fsync(tfd)
        except Exception:
            os.close(tfd)
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        os.close(tfd)
        try:
            os.replace(tmp_name, filename, src_dir_fd=dfd, dst_dir_fd=dfd)
        except Exception:
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        try:
            os.fsync(dfd)
        except OSError:
            pass
    finally:
        os.close(dfd)
    return media_dir / filename


def _load_workspace_project_cache(cache_path: Path = DEFAULT_WORKSPACE_PROJECTS_CACHE) -> Dict[str, Dict[str, str]]:
    try:
        data = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_workspace_project_cache(cache: Dict[str, Dict[str, str]], cache_path: Path = DEFAULT_WORKSPACE_PROJECTS_CACHE) -> None:
    try:
        cache_path = Path(cache_path)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, cache_path)
    except OSError:
        pass


def enrich_workspace_links(
    owner: str,
    subject: str,
    body: str,
    context: str,
    links: List[Dict[str, str]],
    cache_path: Optional[Path] = None,
    cached_projects_out: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, str]]:
    """Deterministically attach configured issue tracker, GitHub PR, and cached project links for a workspace.

    With cached_projects_out, a cached project is reported there instead of being added to the links, so the write
    can rank it after the card's own project and its thread's project (it is only a fallback).
    """
    out = list(links or [])
    cfg = steer_config.get_config()
    ws_map = {ws["id"]: ws for ws in cfg["workspaces"]}
    enr = (ws_map.get(owner) or {}).get("enrichment")
    if not isinstance(enr, dict):
        return out
    issue_prefix = str(enr.get("issue_prefix") or "").strip().upper()
    linear_base = str(enr.get("linear_base_url") or "").rstrip("/")
    github_org = str(enr.get("github_org_url") or "").rstrip("/")
    default_repo = str(enr.get("default_repo") or "").strip()
    eff_cache_path = Path(cache_path) if cache_path is not None else DEFAULT_WORKSPACE_PROJECTS_CACHE

    existing_urls = {str(lk.get("url") or "").rstrip("/").lower() for lk in out if isinstance(lk, dict)}
    blob = f"{subject}\n{body}\n{context}"
    issues: List[str] = []
    if issue_prefix:
        issues = sorted(set(re.findall(rf"\b({re.escape(issue_prefix)}-\d{{3,5}})\b", blob)))
    prs = sorted(set(WORKSPACE_PR_RE.findall(blob))) if (github_org and default_repo) else []

    cache = _load_workspace_project_cache(eff_cache_path)
    projects_present = [
        lk for lk in out
        if is_project_link(lk)
    ]
    if len(projects_present) == 1 and issues:
        p = projects_present[0]
        changed = False
        for iss in issues:
            if iss not in cache:
                cache[iss] = {"label": str(p.get("label") or ""), "url": str(p.get("url") or ""), "kind": "project"}
                changed = True
        if changed:
            _save_workspace_project_cache(cache, eff_cache_path)
    elif not projects_present and issues:
        for iss in issues:
            proj = cache.get(iss)
            if proj and proj.get("url"):
                u_norm = proj["url"].rstrip("/").lower()
                if u_norm not in existing_urls:
                    cached = {"label": proj["label"], "url": proj["url"], "kind": "project"}
                    if cached_projects_out is not None:
                        cached_projects_out.append(cached)
                    else:
                        out.insert(0, cached)
                    existing_urls.add(u_norm)

    if linear_base:
        for iss in issues:
            if any(f"/issue/{iss.lower()}" in u for u in existing_urls):
                continue
            url = f"{linear_base}/{iss}"
            out.append({"label": iss, "url": url, "kind": "issue"})
            existing_urls.add(url.lower())

    if github_org and default_repo:
        for pr_num in prs:
            if any(f"/pull/{pr_num}" in u for u in existing_urls):
                continue
            url = f"{github_org}/{default_repo}/pull/{pr_num}"
            out.append({"label": f"PR #{pr_num}", "url": url, "kind": "pr"})
            existing_urls.add(url.lower())

    return out


def _already_ingested(conn: sqlite3.Connection, key: str) -> bool:
    row = conn.execute("SELECT 1 FROM meta WHERE key = ?", (key,)).fetchone()
    return row is not None


def _mark_ingested(conn: sqlite3.Connection, key: str, val: str = "1") -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, val))


def _claim_ingested(conn: sqlite3.Connection, key: str, val: str) -> bool:
    """Atomically claim META key if absent; return True iff this caller created the marker."""
    with conn:
        cur = conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (key, val))
        return cur.rowcount == 1


MAX_GATE_ENVELOPE_BYTES = 65_536


def _read_gate_envelope(meta_file: Path, inbox_root: Path, max_bytes: int = MAX_GATE_ENVELOPE_BYTES) -> Optional[Dict[str, Any]]:
    """Bounded, nonblocking, symlink-refusing regular-file JSON reader for gate-inbox envelopes."""
    try:
        if meta_file.is_symlink() or meta_file.parent.resolve() != inbox_root:
            return None
        o_rd = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(meta_file, o_rd)
    except OSError:
        return None
    fd_owned = True
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        fh = os.fdopen(fd, "rb")
        fd_owned = False
        with fh:
            raw = fh.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return None
        env = json.loads(raw.decode("utf-8"))
        return env if isinstance(env, dict) else None
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None
    finally:
        if fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass


def _mark_gate_envelope_done(meta_file: Path, inbox_root: Path) -> bool:
    """Atomically set done=true on an ingested desk-card gate-inbox envelope so pending bytes are released.

    Security invariants:
    - Refuses symlinks (O_NOFOLLOW), non-regular files (FIFOs via O_NONBLOCK), oversized files, and paths outside inbox_root.
    - Touches ONLY envelopes whose text starts with 'desk-card' (never non-Steer business messages).
    - Fails closed on unencodable Unicode (lone surrogates) without raising.
    - Writes via O_CREAT|O_EXCL|O_NOFOLLOW temp file (0600) + fsync + atomic os.replace.
    - Returns True iff the envelope is verified done=true on disk (already done or newly marked).
    """
    env = _read_gate_envelope(meta_file, inbox_root)
    if env is None:
        return False
    if not str(env.get("text") or "").strip().lower().startswith("desk-card"):
        return False
    if env.get("done") is True:
        return True
    env["done"] = True
    try:
        payload = json.dumps(env, ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, ValueError, RecursionError):
        return False
    tmp_path = meta_file.parent / f".{meta_file.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    w_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        wfd = os.open(tmp_path, w_flags, 0o600)
        try:
            view = memoryview(payload)
            written = 0
            while written < len(payload):
                written += os.write(wfd, view[written:])
            os.fsync(wfd)
        finally:
            os.close(wfd)
        os.replace(tmp_path, meta_file)
        return True
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False


# A drop field that fails a parse or conversion no explicit check names. Not OSError or sqlite3.Error: those can be
# transient, and the drop stays pending for the next tick.
DROP_FIELD_ERRORS = (ValueError, TypeError, OverflowError, KeyError, IndexError, AttributeError, RecursionError)


def ingest_business_card_drops(
    daemon: desk_d.DeskDaemon,
    inbox_dir: Path = DEFAULT_INBOX_DIR,
    *,
    rejected_out: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Ingest rich desk-card JSON files delivered by business agents via prompt-platform --file."""
    inbox_dir = Path(inbox_dir)
    if not inbox_dir.is_dir():
        return []
    inbox_root = inbox_dir.resolve()
    created: List[Dict[str, Any]] = []
    # Per drop: its bounce, and whether anything has been written yet. The field-error net below rejects a drop only
    # while ingest is still reading the sender's input; from the first write on, a fault is ours, not the sender's.
    drop_state: Dict[str, Any] = {}

    def _close_envelope(mfile: Path) -> None:
        drop_state["writing"] = True
        done_key = f"inbox_done:{mfile.name}"
        if not _already_ingested(daemon.conn, done_key) and _mark_gate_envelope_done(mfile, inbox_root):
            _mark_ingested(daemon.conn, done_key, "1")
    def _record_reject(mkey: str, fname: str, reason: str) -> bool:
        drop_state["writing"] = True
        claimed = _claim_ingested(daemon.conn, mkey, reason)
        if claimed and rejected_out is not None:
            rejected_out.append({"file": fname, "reason": reason})
        _close_envelope(inbox_root / fname)
        return claimed
    def _ingest_one(meta_file: Path) -> None:
        """One envelope. Each field check below rejects its own drop; the loop after this is the net for the rest of
        the sender's input, up to the first write (drop_state["writing"])."""
        meta_key = f"inbox_card:{meta_file.name}"
        if _already_ingested(daemon.conn, meta_key):
            # Reconcile any previously ingested desk-card envelope whose done mark failed or predates auto-done.
            _close_envelope(meta_file)
            return
        env = _read_gate_envelope(meta_file, inbox_root)
        if env is None:
            return
        try:
            json.dumps(env, ensure_ascii=False).encode("utf-8")
        except (UnicodeEncodeError, RecursionError):
            # A lone surrogate in envelope paths would fail inside pathlib; mark both keys so ticks move on safely.
            drop_state["writing"] = True
            _mark_ingested(daemon.conn, meta_key, "invalid-unicode-envelope")
            _mark_ingested(daemon.conn, f"inbox_done:{meta_file.name}", "invalid-unicode-envelope")
            return
        text = str(env.get("text") or "").strip().lower()
        file_info = env.get("file") if isinstance(env.get("file"), dict) else None
        if not file_info or not text.startswith("desk-card"):
            return
        def _finish_drop(val: str, _mf: Path = meta_file, _mk: str = meta_key) -> None:
            drop_state["writing"] = True
            _mark_ingested(daemon.conn, _mk, val)
            _close_envelope(_mf)
        payload_path = Path(str(file_info.get("path") or ""))
        # Verify payload resides strictly inside this authenticated inbox drop directory (no symlinks / traversal)
        expected_drop_dir = meta_file.with_suffix(".d").resolve()
        try:
            resolved_payload = payload_path.resolve(strict=True)
        except OSError:
            _finish_drop("missing-payload")
            return
        if (
            payload_path.is_symlink()
            or resolved_payload.parent != expected_drop_dir
            or expected_drop_dir.parent != inbox_root
            or resolved_payload.suffix.lower() != ".json"
            or not resolved_payload.is_file()
        ):
            _finish_drop("invalid-payload-path")
            return
        # Require gate-verified size and sha256 receipt fields on the card payload
        expected_size = file_info.get("size")
        expected_sha = str(file_info.get("sha256") or "").strip().lower()
        if not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size <= 0 or len(expected_sha) != 64:
            _record_reject(meta_key, meta_file.name, "missing-payload-receipt")
            return
        if expected_size > MAX_CARD_JSON_BYTES:
            _record_reject(meta_key, meta_file.name, "payload-too-large")
            return
        try:
            with resolved_payload.open("rb") as fh:
                payload_bytes = fh.read(expected_size + 1)
        except OSError:
            _record_reject(meta_key, meta_file.name, "unreadable-payload")
            return
        if len(payload_bytes) != expected_size or hashlib.sha256(payload_bytes).hexdigest() != expected_sha:
            _record_reject(meta_key, meta_file.name, "payload-digest-mismatch")
            return
        try:
            card = json.loads(payload_bytes.decode("utf-8"), object_pairs_hook=boxes_state._strict_object,
                              parse_constant=boxes_state._reject_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            _record_reject(meta_key, meta_file.name, "bad-json")
            return
        if not isinstance(card, dict):
            _record_reject(meta_key, meta_file.name, "missing-body")
            return

        # The gate writes one configured workspace id in two places: the envelope's `business` and the file name
        # (<id>-<sequence>.json; the id may itself contain hyphens, so only the final number is the sequence).
        # Both must be that id exactly and agree. This owner authorises more than a new card: it scopes focus
        # set/clear, fold, ack and the update of an existing alert, so an unknown, differently spelled or
        # mismatching owner is dropped before any of them runs.
        stem = GATE_ENVELOPE_STEM_RE.fullmatch(meta_file.stem)
        owner = desk_d.live_owner(env.get("business"))
        if owner is None or stem is None or stem.group(1) != owner:
            _finish_drop("owner-mismatch")
            return
        own_agent_re = re.compile(rf"^{re.escape(owner)}-[a-z0-9][a-z0-9-]{{0,38}}$")
        env_sender_raw = str(env.get("from") or "").strip().lower()
        verified_sender = env_sender_raw if own_agent_re.fullmatch(env_sender_raw) else None

        def _bounce(reason: str, fix: str) -> None:
            # One-shot bounce-back strictly to the gate-authenticated envelope sender (never card target_agent),
            # else the owner's own orchestrator: never another owner.
            if not _record_reject(meta_key, meta_file.name, reason):
                return
            bounce_target = verified_sender or desk_d.OWNERS[owner][1]
            bounce_msg = desk_d.sanitize_gate_prompt(f"Steer rejected desk-card drop {meta_file.name}: {fix}", max_chars=600)
            try:
                daemon.transport.deliver(owner, bounce_target, bounce_msg)
            except Exception:
                pass
        drop_state["bounce"] = _bounce

        # JSON may carry escaped lone surrogates ("\ud800") that cannot become UTF-8. Reject the whole card here,
        # before any field is encoded, written or stored, so one bad drop never aborts the rest of the run.
        try:
            json.dumps(card, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            _bounce("preflight:invalid-unicode", f"invalid-unicode. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-unicode']}.")
            return

        except RecursionError:
            _bounce("preflight:invalid-json", "JSON nesting is too deep. Supply bounded card or focus fields.")
            return

        if card.get("kind") == "focus_projects":
            # Project rows are published by the workspace account's own export file, never through the gate.
            _bounce("rejected:focus-projects-export",
                    "Project rows are not taken through the gate. Run steer focus projects --send from the workspace account.")
            return

        if card.get("kind") in ("focus_set", "focus_clear"):
            try:
                expected = {"kind", "entry"} if card["kind"] == "focus_set" else {"kind"}
                # No payload owner is authoritative, including an apparently matching one.
                if card.keys() != expected:
                    raise ValueError("invalid focus drop fields")
                drop_state["writing"] = True
                if card["kind"] == "focus_set":
                    focus_state.save_focus_entry(daemon.db_path.parent, owner, card["entry"], allowed_owners=desk_d.OWNERS)
                else:
                    focus_state.clear_focus_entry(daemon.db_path.parent, owner, allowed_owners=desk_d.OWNERS)
            except (ValueError, OSError, UnicodeError, RecursionError):
                _bounce("rejected:invalid-focus", "Focus refused. Supply bounded focus fields without credentials or paths using steer focus.")
            else:
                _finish_drop(card["kind"])  # receipt I/O stays outside the sender-input handler
            return

        # Standalone silent fold action — folds open unanswered same-owner cards into into_code
        # with ZERO new cards on the deck.
        if str(card.get("action") or "").strip().lower() == "fold":
            drop_state["writing"] = True
            try:
                fold_res = daemon.fold_items(
                    owner=owner,
                    fold_codes=card.get("fold_codes"),
                    into_code=card.get("into_code"),
                    reason=str(card.get("reason") or ""),
                    sender=verified_sender,
                )
            except ValueError as exc:
                err_txt = str(exc)
                safe_reason = (
                    "credential-like material detected"
                    if "credential" in err_txt.lower()
                    else err_txt[:80]
                )
                _bounce(
                    f"rejected:{safe_reason}",
                    f"{safe_reason}. "
                    "Fix & re-drop: supply same-owner fold_codes (non-empty list of card codes) and an existing "
                    "same-owner into_code, with optional short reason (no local paths or credentials).",
                )
            else:
                _finish_drop(f"folded:{fold_res['into_code']}")
            return

        # Standalone lightweight ack action — updates Waiting status or silently clears Waiting
        # with ZERO new cards on the deck.
        if str(card.get("action") or "").strip().lower() == "ack":
            raw_done = card.get("done", False)
            if not isinstance(raw_done, bool):
                _bounce(
                    "rejected:invalid-ack-done",
                    "ack 'done' field must be a boolean (true or false). "
                    'Fix & re-drop with steer ack <CODE> "<status>" [--done] --send.',
                )
                return
            raw_status = card.get("status")
            if raw_status is not None and not isinstance(raw_status, str):
                _bounce(
                    "rejected:invalid-ack-status",
                    "ack 'status' field must be a string (<=140 chars). "
                    'Fix & re-drop with steer ack <CODE> "<status>" [--done] --send.',
                )
                return
            raw_title = card.get("title")
            if raw_title is not None and not isinstance(raw_title, str):
                _bounce(
                    "rejected:invalid-ack-title",
                    "ack 'title' field must be a string (<=80 chars). "
                    'Fix & re-drop with steer ack <CODE> "<status>" --title "<5-6 word title>" [--done] --send.',
                )
                return
            raw_proof = card.get("proof")
            if raw_proof is not None and not isinstance(raw_proof, str):
                _bounce(
                    "rejected:invalid-ack-proof",
                    "ack 'proof' field must be a string (<=280 chars). "
                    'Fix & re-drop with steer done <CODE> --proof "<what shipped and where to check>".',
                )
                return
            raw_until = card.get("until")
            if raw_until is not None and not isinstance(raw_until, str):
                _bounce(
                    "rejected:invalid-ack-until",
                    "ack 'until' field must be an ISO time string. "
                    'Fix & re-drop with steer ack <CODE> "<next step> by <time>" --until <time> --send.',
                )
                return
            ack_provider = desk_d.normalize_provider(card.get("provider"))
            ack_model = desk_d.normalize_model(card.get("model"))
            ack_effort = desk_d.normalize_effort(card.get("effort"))
            drop_state["writing"] = True
            try:
                ack_res = daemon.ack_item(
                    owner=owner,
                    code=str(card.get("code") or ""),
                    status_text=str(raw_status or ""),
                    done=raw_done,
                    sender=verified_sender,
                    title=str(raw_title or ""),
                    provider=ack_provider,
                    model=ack_model,
                    effort=ack_effort,
                    proof=str(raw_proof or ""),
                    until=str(raw_until or ""),
                    # The success receipt commits inside the ack's own transaction: a retry of this envelope finds
                    # it at the top of the loop and only closes the envelope, never applying or validating again.
                    receipt_key=meta_key,
                )
            except desk_d.DropAlreadySettled:
                _close_envelope(meta_file)
                return
            except ValueError as exc:
                ack_error_map = {
                    "invalid card code": "invalid-code",
                    "card not found": "not-found",
                    "cross-owner ack refused": "cross-owner",
                    "cross-owner sender refused": "cross-owner",
                    "ack status contains credential-like material": "credential-like material detected",
                    "ack status contains local path": "local-path",
                    "ack status exceeds max length": "status-too-long",
                    "ack status invalid": "invalid-ack-status",
                    "ack title contains credential-like material": "credential-like material detected",
                    "ack title contains local path": "local-path",
                    "ack title exceeds max length": "title-too-long",
                    "ack title invalid": "invalid-ack-title",
                    "ack requires a status message, --title, or --done": "empty-ack",
                    "ack requires a status message or --done": "empty-ack",
                    "done must be a boolean": "invalid-ack-done",
                    "invalid sender": "invalid-sender",
                    "unknown owner": "invalid-owner",
                    "ack proof contains credential-like material": "credential-like material detected",
                    "ack proof contains local path": "local-path",
                    "ack proof exceeds max length": "proof-too-long",
                    "ack proof invalid": "invalid-ack-proof",
                }
                safe_reason = ack_error_map.get(str(exc), "invalid-ack")
                if "until" in str(exc):
                    safe_reason = "invalid-ack-until (" + str(exc)[:160] + ")"
                if str(exc).startswith("nothing to close"):
                    safe_reason = "still-open (the card still waits on the operator; nothing to close yet, send the status without --done)"
                elif str(exc).startswith("nothing owed"):
                    safe_reason = "not-owed (no agent owes this card, or it is already closed; proof closes only an owed item, once)"
                _bounce(
                    f"rejected:{safe_reason}",
                    f"{safe_reason}. "
                    'Fix & re-drop: use steer ack <CODE> "<status>" [--done] --send '
                    "with an existing same-owner card code and plain status <=140 chars (no local paths or credentials).",
                )
            else:
                _close_envelope(meta_file)
            return

        inferred_kind = card_kind(card.get("kind"))
        raw_action_meta: Optional[Dict[str, Any]] = None
        if inferred_kind == "action":
            if card.get("action_meta") is not None:
                if not isinstance(card.get("action_meta"), dict):
                    _bounce("preflight:invalid-action-meta", f"invalid-action-meta. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-action-meta']}.")
                    return
                raw_action_meta = dict(card["action_meta"])
            else:
                raw_action_meta = {}
            for ak in ("unblocks", "hint", "steps"):
                if card.get(ak) is not None and ak not in raw_action_meta:
                    raw_action_meta[ak] = card.get(ak)
            try:
                raw_action_meta = validate_action_meta(raw_action_meta)
            except ValueError:
                _bounce("preflight:invalid-action-meta", f"invalid-action-meta. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-action-meta']}.")
                return

        if not card.get("body"):
            if inferred_kind == "action" and raw_action_meta and (raw_action_meta.get("unblocks") or raw_action_meta.get("steps")):
                card["body"] = str(raw_action_meta.get("unblocks") or raw_action_meta["steps"][0])
            else:
                _record_reject(meta_key, meta_file.name, "missing-body")
                return

        # Require an explicit gate-authenticated media manifest (env["files"]) with size+sha256 per file.
        # Missing manifest is DENY-by-default (unlisted files are always rejected).
        drop_dir = expected_drop_dir
        manifest_entries: Dict[str, Tuple[int, str]] = {}
        if isinstance(env.get("files"), list):
            for f_entry in env["files"]:
                if not isinstance(f_entry, dict):
                    continue
                f_name = Path(str(f_entry.get("name") or f_entry.get("path") or "")).name
                f_size = f_entry.get("size")
                f_sha = str(f_entry.get("sha256") or "").strip().lower()
                if f_name and isinstance(f_size, int) and not isinstance(f_size, bool) and f_size > 0 and len(f_sha) == 64:
                    manifest_entries[f_name] = (f_size, f_sha)
        safe_media: List[str] = []
        if card.get("media") is not None and not isinstance(card.get("media"), list):
            _bounce("rejected:invalid-media", "media must be a list of file names sent with the card. Fix & re-drop with steer ask/notice --media.")
            return
        for raw_m in (card.get("media") or []):
            m_name = Path(str(raw_m)).name
            if not m_name or m_name in (".", "..") or m_name not in manifest_entries:
                continue
            want_size, want_sha = manifest_entries[m_name]
            if want_size > MAX_MEDIA_FILE_BYTES:
                continue
            raw_cand = drop_dir / m_name
            if raw_cand.is_symlink():
                continue
            try:
                cand = raw_cand.resolve(strict=True)
                if cand.parent != drop_dir or not cand.is_file():
                    continue
                with cand.open("rb") as mfh:
                    m_bytes = mfh.read(want_size + 1)
            except OSError:
                continue
            if len(m_bytes) == want_size and hashlib.sha256(m_bytes).hexdigest() == want_sha:
                safe_media.append(str(cand))
        # Support self-contained editorial SVG/HTML diagrams (diagram-design style) embedded in JSON drops.
        # 'svg' and 'html' alias 'diagram_svg' and 'diagram_html'; the first usable field per extension wins.
        diagrams: List[Tuple[str, str]] = []
        for ext, fields in DIAGRAM_FIELDS:
            for field in fields:
                raw_diag = card.get(field)
                if isinstance(raw_diag, str) and raw_diag.strip() and len(raw_diag.encode("utf-8")) <= MAX_DIAGRAM_BYTES:
                    diagrams.append((ext, raw_diag))
                    break
        # Support native inline raster images (image_b64 + image_mime <= 3 MiB), videos (video_b64 + video_mime
        # <= 5.5 MiB), and multi-attachment inline_media (1..4 images/videos totaling <= 5.5 MiB).
        inline_media_blobs: List[Tuple[str, str, bytes]] = []
        if card.get("image_b64") is not None or card.get("image_mime") is not None:
            try:
                res_img = decode_inline_raster_image(card)
            except ValueError as exc:
                _bounce(
                    "preflight:invalid-image",
                    f"invalid-image: {exc}. Use skill steer-visual / steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-image']}.",
                )
                return
            if res_img is not None:
                inline_media_blobs.append(("img", res_img[0], res_img[1]))
        if card.get("video_b64") is not None or card.get("video_mime") is not None:
            try:
                res_vid = decode_inline_video(card)
            except ValueError as exc:
                _bounce(
                    "preflight:invalid-video",
                    f"invalid-video: {exc}. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-video']}.",
                )
                return
            if res_vid is not None:
                inline_media_blobs.append(("vid", res_vid[0], res_vid[1]))
        if card.get("inline_media") is not None:
            try:
                for m_idx, (m_ext, m_raw) in enumerate(decode_inline_media(card)):
                    inline_media_blobs.append((f"m{m_idx}", m_ext, m_raw))
            except ValueError as exc:
                _bounce(
                    "preflight:invalid-inline-media",
                    f"invalid-inline-media: {exc}. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['invalid-inline-media']}.",
                )
                return
        if len(inline_media_blobs) > MAX_INLINE_MEDIA_ITEMS or sum(len(b) for _, _, b in inline_media_blobs) > MAX_INLINE_MEDIA_TOTAL_BYTES:
            _bounce(
                "preflight:invalid-inline-media",
                f"invalid-inline-media: combined inline media exceeds {MAX_INLINE_MEDIA_ITEMS} items or {MAX_INLINE_MEDIA_TOTAL_BYTES} bytes. "
                f"Fix & re-drop: {PREFLIGHT_FIXES['invalid-inline-media']}.",
            )
            return
        subj = (str(card.get("subject") or "").strip() or str(card.get("title") or "").strip())[:120]
        body_txt = str(card.get("body") or "")
        ctx_txt = str(card.get("context") or "")
        options, _ = parse_card_options(card.get("options"))
        # Deterministic pre-flight: bounce malformed cards before they reach the deck.
        problem = preflight_card_problem(card, subj, options, bool(safe_media or diagrams or inline_media_blobs))
        if problem is not None:
            _bounce(f"preflight:{problem}", f"{problem}. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES[problem]}.")
            return
        raw_links = card.get("links") if isinstance(card.get("links"), list) else []
        # Extract auto-links from bounded context slice only (avoids scanning huge raw dumps)
        cached_projects: List[Dict[str, str]] = []
        enriched_links = enrich_workspace_links(
            owner, subj, body_txt, ctx_txt[:MAX_CONTEXT_TEXT], raw_links, cached_projects_out=cached_projects
        )
        # Gate-side hard bounce, deliberately AFTER enrich_workspace_links() (the CLI only warns). For a new or
        # refreshed card desk_d.create_item runs it inside the write transaction (enforce_project_link) on the final
        # links, after it inherits the thread's project link; an Alert breakdown checks the supplied links.
        missing_project_bounce = (
            "preflight:missing-project-link",
            f"missing-project-link. Use skill steer-card — fix & re-drop: {PREFLIGHT_FIXES['missing-project-link']}.",
        )
        # Bind target_agent strictly within this owner's namespace (supports <biz>-proj-<slug> direct Steer replies!).
        # Keep the gate envelope's authenticated `from` separate so rejection bounces only wake the sender.
        cand_target = str(card.get("target_agent") or env_sender_raw).strip().lower()
        target_agent = cand_target if own_agent_re.fullmatch(cand_target) else None
        parent_code_norm = str(card.get("parent_code") or "").strip().upper() or None
        # `steer reply` intent: desk_d re-checks the parent (unique, same owner, open, unfolded) inside the insert
        # transaction, and a reply is always a new child card, never an in-place Alert breakdown.
        reply_to_norm: Optional[str] = None
        if card.get("reply_to") is not None:
            reply_to_norm = str(card.get("reply_to") or "").strip().upper()
            if not isinstance(card.get("reply_to"), str) or reply_to_norm != parent_code_norm:
                _bounce("rejected:invalid-reply", "invalid-reply: reply_to must equal parent_code. Use `steer reply <CODE>`.")
                return
        # HS111: Same-owner notice targeting an existing living Alert card merges in place (no stacking!).
        if parent_code_norm and reply_to_norm is None:
            # The sender's own card first, bound to its workspace; else the one other card the code names (to refuse
            # it below). A code several other rows share names no card here: never "the first match".
            try:
                parent_alert = desk_d.resolve_item_row(daemon.conn, parent_code_norm, owner) or desk_d.resolve_item_row(
                    daemon.conn, parent_code_norm
                )
            except desk_d.AmbiguousCardCode:
                parent_alert = None
            if parent_alert is not None and parent_alert["alert_key"]:
                if parent_alert["owner"] != owner:
                    _bounce(
                        "rejected:cross-owner-alert-parent",
                        "cross-owner parent_code refused: a business may only update its own Alert cards.",
                    )
                    return
                if card_kind(card.get("kind")) == "notice" and not options:
                    # An Alert breakdown has no thread step: a cached project fills in as before.
                    alert_links = cached_projects + enriched_links
                    if missing_linear_project_link(subj, body_txt, ctx_txt, alert_links):
                        _bounce(*missing_project_bounce)
                        return
                    drop_state["writing"] = True
                    try:
                        # Pass ONLY the gate-authenticated envelope sender (never payload target_agent);
                        # merge_alert_breakdown preserves the Alert card's verified target_agent untouched.
                        res = daemon.merge_alert_breakdown(
                            owner=owner,
                            parent_code=parent_code_norm,
                            subject=subj,
                            body=body_txt,
                            context=ctx_txt,
                            links=alert_links,
                            sender=verified_sender,
                        )
                    except ValueError as exc:
                        err_txt = str(exc)
                        safe_reason = (
                            "credential-like material detected"
                            if "credential" in err_txt.lower()
                            else err_txt[:80]
                        )
                        _bounce(
                            f"rejected:{safe_reason}",
                            f"{safe_reason}. "
                            "Fix & re-drop: keep body <= 2000 chars, put concise details in context (<800 chars; link GitHub PRs/blobs), "
                            "omit local filesystem paths, and never include credentials.",
                        )
                    else:
                        created.append(res)
                        _finish_drop(res["code"])
                    return
        raw_topic_key = card.get("topic_key")
        clean_topic_key: Optional[str] = None
        if raw_topic_key is not None and raw_topic_key != "":
            try:
                clean_topic_key = desk_d.validate_topic_key(raw_topic_key)
            except ValueError as exc:
                _bounce(
                    "rejected:invalid-topic-key",
                    f"{exc}. Fix & re-drop: topic_key must match ^[a-z0-9][a-z0-9:._-]{{0,63}}$ (lowercase, max 64 chars).",
                )
                return
        raw_routine_id = card.get("routine_id")
        clean_routine_id: Optional[str] = None
        if raw_routine_id is not None and raw_routine_id != "":
            try:
                clean_routine_id = desk_d.validate_routine_id(raw_routine_id)
            except ValueError as exc:
                _bounce(
                    "rejected:invalid-routine-id",
                    f"{exc}. Fix & re-drop: routine_id must match ^[a-z0-9][a-z0-9._-]{{0,63}}$ (lowercase, max 64 chars).",
                )
                return
        provider = desk_d.normalize_provider(card.get("provider"))
        model = desk_d.normalize_model(card.get("model"))
        effort = desk_d.normalize_effort(card.get("effort"))
        drop_state["writing"] = True
        written_diag_paths: List[Path] = []
        committed = False
        stem = re.sub(r"[^A-Za-z0-9_-]", "-", meta_file.stem)[:48] or "media"
        attempt_id = secrets.token_hex(4)
        # NULL records rejected attribution. The migration default is empty for legacy cards.
        rejected_model = not (provider or model) and any(card.get(key) for key in ("provider", "model"))
        try:
            for tag, r_ext, r_bytes in inline_media_blobs:
                dest_media = _write_media_bytes_atomic(DEFAULT_MEDIA_DIR, f"{stem}-{attempt_id}-{tag}{r_ext}", r_bytes)
                written_diag_paths.append(dest_media)
                safe_media.append(str(dest_media))
            for ext, raw_diag in diagrams:
                dest = _write_media_bytes_atomic(DEFAULT_MEDIA_DIR, f"{stem}-{attempt_id}-diagram{ext}", raw_diag.encode("utf-8"))
                written_diag_paths.append(dest)
                safe_media.append(str(dest))
            res = daemon.create_item(
                owner=owner,
                target_agent=target_agent,
                kind=str(card.get("kind") or "question"),
                subject=subj,
                body=body_txt,
                context=ctx_txt,
                urgency=str(card.get("urgency") or "normal").lower()
                if str(card.get("urgency") or "").lower() in ("urgent", "normal", "routine")
                else "normal",
                media_paths=safe_media,
                links=enriched_links,
                fallback_project_links=cached_projects,
                options=options,
                action_meta=raw_action_meta,
                promotion=card.get("promotion"),   # desk_d stores it only if the visible card is its rendering
                parent_code=parent_code_norm,
                closes_codes=card.get("closes_codes") if isinstance(card.get("closes_codes"), list) else None,
                topic_key=clean_topic_key,
                sender=verified_sender,
                provider=provider,
                model=None if rejected_model else model,
                effort=effort,
                routine_id=clean_routine_id,
                reply_to=reply_to_norm,
                enforce_project_link=True,
                keep_open=card.get("keep_open") is True,
            )
            committed = True
        except desk_d.MissingProjectLink:
            _bounce(*missing_project_bounce)
        except ValueError as exc:
            err_txt = str(exc)
            safe_reason = (
                "credential-like material detected"
                if "credential" in err_txt.lower()
                else err_txt[:80]
            )
            _bounce(
                f"rejected:{safe_reason}",
                f"{safe_reason}. "
                "Fix & re-drop: keep body <= 2000 chars, put concise details in context (<800 chars; link GitHub PRs/blobs), "
                "omit local filesystem paths, and never include credentials.",
            )
        else:
            created.append(res)
            _finish_drop(res["code"])
        finally:
            if not committed:
                for dpath in written_diag_paths:
                    try:
                        dpath.unlink(missing_ok=True)
                    except OSError:
                        pass

    for meta_file in sorted(inbox_dir.glob("*.json")):
        drop_state.clear()
        try:
            _ingest_one(meta_file)
        except DROP_FIELD_ERRORS as exc:
            # While ingest is still reading the sender's input, a field no check above caught (a wrong type, or a
            # value a conversion cannot carry) rejects this drop once, with a receipt, and the tick moves on: one bad
            # field never wedges the inbox. From the first write on (a receipt, a desk change, a media file) the
            # fault is internal: it is raised as before, nothing tells the sender to re-drop, and the next tick
            # retries the drop. Database and OS errors are never caught here.
            if drop_state.get("writing"):
                raise
            if daemon.conn.in_transaction:
                daemon.conn.execute("ROLLBACK")
            reason = f"rejected:invalid-field ({type(exc).__name__})"
            fix = ("a field has the wrong type or an out-of-range value. Use skill steer-card, fix & re-drop with "
                   "the steer CLI, which builds valid fields.")
            if "bounce" in drop_state:
                drop_state["bounce"](reason, fix)
            else:
                _record_reject(f"inbox_card:{meta_file.name}", meta_file.name, reason)
    return created


def _confirmed_snapshot_reply(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    biz: str,
) -> Tuple[Optional[str], Optional[str]]:
    """Export reply_text / reply_at to a cross-UID snapshot ONLY after confirmed same-owner delivery."""
    reply_text = row["reply_text"]
    if not reply_text or str(row["status"] or "") != "delivered":
        return None, None
    dec = str(row["decision_id"] or "").strip()
    if not dec:
        return None, None
    pending = conn.execute(
        "SELECT 1 FROM deliveries WHERE item_id = ? AND owner = ? AND decision_id = ? AND status != 'delivered' LIMIT 1",
        (row["id"], biz, dec),
    ).fetchone()
    if pending is not None:
        return None, None
    deliv = conn.execute(
        """
        SELECT delivered_at FROM deliveries
        WHERE item_id = ? AND owner = ? AND decision_id = ? AND status = 'delivered' AND delivered_at IS NOT NULL
        ORDER BY id DESC LIMIT 1
        """,
        (row["id"], biz, dec),
    ).fetchone()
    if deliv is None:
        return None, None
    reply_at = row["resolved_at"] or deliv["delivered_at"]
    return str(reply_text), (str(reply_at) if reply_at else None)


SNAPSHOT_OWED_MAX = 150


def _snapshot_owed(conn: sqlite3.Connection, biz: str, now: dt.datetime) -> Dict[str, Any]:
    """This workspace's owed list for `steer owed`: codes, kinds, subjects, ages and the agents' own updates.

    Like the cards above it never carries a body, context or the operator's reply text. The cap is applied by
    load_owed itself, which keeps the oldest open rows and says so (``complete`` False, ``truncated``): a list
    that was cut never reads as the whole list."""
    import deck_views

    doc = deck_views.load_owed(conn, now_dt=now, owner=biz, max_rows=SNAPSHOT_OWED_MAX)
    for row in doc["owed"]:
        row.pop("operator_said", None)
    return doc


def _encode_snapshot_json(doc: Dict[str, Any], *, compact: bool) -> bytes:
    if compact:
        return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"


def _serialize_business_snapshot(
    doc: Dict[str, Any],
    *,
    max_bytes: int = MAX_SNAPSHOT_BYTES,
) -> bytes:
    """Serialize a business snapshot strictly within max_bytes so steer_cli can always read it."""
    payload = _encode_snapshot_json(doc, compact=False)
    if len(payload) <= max_bytes:
        return payload

    trimmed: Dict[str, Any] = {
        **doc,
        "cards": [dict(c, deliveries=list(c.get("deliveries") or [])) for c in doc.get("cards") or []],
        "deliveries": list(doc.get("deliveries") or []),
        "stuck_deliveries": list(doc.get("stuck_deliveries") or []),
    }
    payload = _encode_snapshot_json(trimmed, compact=True)
    if len(payload) <= max_bytes:
        return payload

    for reply_cap in (512, 120):
        for card in trimmed["cards"]:
            rt = card.get("reply_text")
            if isinstance(rt, str) and len(rt) > reply_cap:
                card["reply_text"] = rt[:reply_cap] + "..."
        payload = _encode_snapshot_json(trimmed, compact=True)
        if len(payload) <= max_bytes:
            return payload

    for deliv_cap in (5, 1, 0):
        for card in trimmed["cards"]:
            if len(card["deliveries"]) > deliv_cap:
                card["deliveries"] = card["deliveries"][:deliv_cap]
        payload = _encode_snapshot_json(trimmed, compact=True)
        if len(payload) <= max_bytes:
            return payload

    for list_key in ("deliveries", "stuck_deliveries"):
        items_list = trimmed[list_key]
        while items_list and len(payload) > max_bytes:
            items_list = items_list[: len(items_list) // 2]
            trimmed[list_key] = items_list
            payload = _encode_snapshot_json(trimmed, compact=True)
        if len(payload) <= max_bytes:
            return payload

    # Drop oldest non-open cards first (open cards come first in query order).
    while trimmed["cards"] and trimmed["cards"][-1].get("status") != "open" and len(payload) > max_bytes:
        trimmed["cards"].pop()
        payload = _encode_snapshot_json(trimmed, compact=True)
    if len(payload) <= max_bytes:
        return payload

    for card in trimmed["cards"]:
        if card.get("reply_text") is not None:
            card["reply_text"] = None
    payload = _encode_snapshot_json(trimmed, compact=True)
    if len(payload) <= max_bytes:
        return payload

    while trimmed["cards"] and len(payload) > max_bytes:
        trimmed["cards"].pop()
        payload = _encode_snapshot_json(trimmed, compact=True)
    if len(payload) <= max_bytes:
        return payload

    trimmed["operator_theme"] = {}
    payload = _encode_snapshot_json(trimmed, compact=True)
    if len(payload) <= max_bytes:
        return payload
    raise ValueError(f"business snapshot exceeds {max_bytes} bytes even after trimming")


def export_business_card_snapshots(
    daemon: desk_d.DeskDaemon,
    base_dir: Path = DEFAULT_SNAPSHOT_BASE_DIR,
) -> Dict[str, int]:
    """Export strictly workspace-scoped read-only card metadata snapshots to <snapshot_dir>/<workspace>/steer-cards.json.

    Security invariants:
    - Iterates ONLY allowlisted non-local workspace names from desk_d.OWNERS.
    - Opens base_dir and each <biz> directory via O_RDONLY|O_DIRECTORY|O_NOFOLLOW (refuses symlinks & world-writable dirs).
    - Exports ONLY that business's own open + recent (7d, max 100) cards with strictly sanitized metadata
      (includes reply text ONLY after confirmed same-owner delivery for that exact decision; never body, context,
      attachments or tokens).
    - Enforces the shared MAX_SNAPSHOT_BYTES UTF-8 byte budget so steer_cli never rejects a written snapshot.
    - Writes atomically inside biz dir_fd via temp file + fchmod 0640 + fsync + os.replace so setgid group (<biz>-agent)
      inherits automatically with zero cross-business visibility and zero sudo.
    """
    from steer_cli import query_delivery_rows

    base_path = Path(base_dir)
    o_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        base_fd = os.open(base_path, o_flags)
    except OSError:
        return {}
    exported: Dict[str, int] = {}
    try:
        now = daemon.now_fn()
        exported_at = desk_d.iso_utc(now)
        cutoff = desk_d.iso_utc(now - dt.timedelta(days=SNAPSHOT_RECENT_DAYS))
        local_owner = steer_config.get_config()["local_owner"]
        businesses = tuple(k for k in desk_d.OWNERS if k != local_owner and SNAPSHOT_BUSINESS_RE.fullmatch(k))
        # Strictly non-secret public palette metadata so workspace agents theme visuals to the operator's PWA.
        operator_theme = daemon.get_operator_theme()
        priorities = daemon.get_team_priorities()
        wake_guard_enabled: Optional[bool] = None
        try:
            import role_contract
            import steer_presets
            wake_guard_enabled = bool(steer_presets.read_stored_presets(daemon.conn)[role_contract.WAKE_GUARD]["enabled"])
        except (OSError, sqlite3.Error, KeyError, ImportError):
            wake_guard_enabled = None
        for biz in businesses:
            try:
                biz_fd = os.open(biz, o_flags, dir_fd=base_fd)
            except OSError:
                continue
            try:
                biz_st = os.fstat(biz_fd)
                if not stat.S_ISDIR(biz_st.st_mode) or (biz_st.st_mode & 0o002):
                    continue
                rows = daemon.conn.execute(
                    """
                    SELECT id, code, status, kind, urgency, subject, body, context, topic_key, parent_code,
                           target_agent, revision_count, folded_into, created_at, updated_at,
                           options_json, promotion_json, reply_text, resolved_at, decision_id
                    FROM items
                    WHERE owner = ?
                      AND (status = 'open' OR COALESCE(updated_at, created_at) >= ? OR created_at >= ?)
                    ORDER BY CASE WHEN status = 'open' THEN 0 ELSE 1 END, id DESC
                    LIMIT ?
                    """,
                    (biz, cutoff, cutoff, SNAPSHOT_MAX_CARDS),
                ).fetchall()
                deliveries = query_delivery_rows(daemon.conn, owner=biz, same_owner=True)
                cards: List[Dict[str, Any]] = []
                open_count = 0
                for row in rows:
                    if row["status"] == "open":
                        open_count += 1
                    try:
                        parsed_opts = json.loads(row["options_json"] or "[]")
                    except (TypeError, ValueError):
                        parsed_opts = []
                    opt_keys: List[str] = []
                    if isinstance(parsed_opts, list):
                        for opt in parsed_opts:
                            if isinstance(opt, dict) and isinstance(opt.get("key"), str) and opt["key"].strip():
                                opt_keys.append(opt["key"].strip().upper()[:8])
                    reply_text, reply_at = _confirmed_snapshot_reply(daemon.conn, row, biz)
                    card_rec = {
                        "code": str(row["code"]),
                        "owner": biz,
                        "reply_text": reply_text,
                        "reply_at": reply_at,
                        "deliveries": query_delivery_rows(daemon.conn, owner=biz, code=row["code"], limit=20, same_owner=True),
                        "status": str(row["status"]),
                        "kind": str(row["kind"]),
                        "urgency": str(row["urgency"]),
                        "subject": str(row["subject"] or "")[:120],
                        "topic_key": str(row["topic_key"]) if row["topic_key"] else None,
                        "parent_code": str(row["parent_code"]) if row["parent_code"] else None,
                        "target_agent": str(row["target_agent"]) if row["target_agent"] else None,
                        "revision_count": int(row["revision_count"] or 1),
                        "folded_into": str(row["folded_into"]) if row["folded_into"] else None,
                        "created_at": str(row["created_at"]),
                        "updated_at": str(row["updated_at"] or row["created_at"]),
                        "options_keys": opt_keys,
                    }
                    if row["kind"] == "question":
                        import role_contract
                        promo = role_contract.card_promotion(
                            kind=row["kind"], subject=row["subject"], body=row["body"], context=row["context"],
                            options=parsed_opts, promotion_json=row["promotion_json"],
                        )
                        if promo is not None:
                            card_rec["promotion"] = promo
                    cards.append(card_rec)
                payload = _serialize_business_snapshot(
                    {
                        "schema": "steer-cards.v1",
                        "business": biz,
                        "exported_at": exported_at,
                        "open_count": open_count,
                        "operator_theme": operator_theme,
                        "wake_guard_enabled": wake_guard_enabled,
                        "priority": priorities.get(biz),
                        "focus": focus_state.load_focus_state(daemon.db_path.parent, allowed_owners=[biz]),
                        "owed": _snapshot_owed(daemon.conn, biz, now),
                        "cards": cards,
                        "deliveries": deliveries,
                        "stuck_deliveries": query_delivery_rows(daemon.conn, owner=biz, stuck=True, same_owner=True),
                    }
                )
                tmp_name = f".steer-cards.{os.getpid()}.{secrets.token_hex(6)}.tmp"
                w_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
                tmp_fd = os.open(tmp_name, w_flags, 0o640, dir_fd=biz_fd)
                try:
                    view = memoryview(payload)
                    written = 0
                    while written < len(payload):
                        written += os.write(tmp_fd, view[written:])
                    os.fchmod(tmp_fd, 0o640)
                    os.fsync(tmp_fd)
                except Exception:
                    os.close(tmp_fd)
                    try:
                        os.unlink(tmp_name, dir_fd=biz_fd)
                    except OSError:
                        pass
                    raise
                os.close(tmp_fd)
                try:
                    os.replace(tmp_name, SNAPSHOT_FILENAME, src_dir_fd=biz_fd, dst_dir_fd=biz_fd)
                except Exception:
                    try:
                        os.unlink(tmp_name, dir_fd=biz_fd)
                    except OSError:
                        pass
                    raise
                try:
                    os.fsync(biz_fd)
                except OSError:
                    pass
                exported[biz] = len(cards)
            except OSError:
                continue
            finally:
                os.close(biz_fd)
    finally:
        os.close(base_fd)
    return exported


def run_tick(
    db_path: Path = desk_d.DEFAULT_DB,
    *,
    ledger_path: Optional[Path] = None,
    recent_path: Optional[Path] = None,
    inbox_dir: Optional[Path] = DEFAULT_INBOX_DIR,
    vapid_path: Path = webpush.DEFAULT_VAPID_PATH,
    push_sender=webpush.send_push,
    transport: Optional[Any] = None,
    file_sender: Optional[Any] = None,
    now_fn: Optional[Any] = None,
    snapshot_base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    daemon = desk_d.DeskDaemon(
        db_path=db_path,
        transport=transport,
        now_fn=now_fn or desk_d.utc_now,
    )
    try:
        before_codes = {r["code"] for r in daemon.open_items()}
        woken_items = daemon.wake_due_snoozes()
        woken_map = {r["code"]: str(r.get("snoozed_until") or "due") for r in woken_items}
        woken_codes = set(woken_map.keys())
        legacy_res = {"imported": 0, "closed": 0}
        if legacy_bridge is not None and ledger_path and Path(ledger_path).is_file():
            legacy_res = legacy_bridge.sync_from_legacy(daemon, Path(ledger_path), recent_path)
        rejected_drops: List[Dict[str, str]] = []
        drop_res = ingest_business_card_drops(daemon, inbox_dir, rejected_out=rejected_drops) if inbox_dir else []
        # After the drops: a close, ack or taking-over card already in the inbox settles its wait before the scan.
        late_nudged = [r["code"] for r in daemon.nudge_late_waits() if not r.get("coalesced")]
        # HS146: only push once per alert cycle when merge_alert_breakdown signals notify_push=True.
        breakdown_push_by_code = {
            r["code"]: r for r in drop_res
            if r.get("updated") and r.get("alert_key") and r.get("notify_push")
        }
        silent_alert_codes = {
            r["code"] for r in drop_res
            if r.get("updated") and r.get("alert_key") and not r.get("notify_push")
        }
        updated_urgent_topic_codes = {
            r["code"] for r in drop_res
            if r.get("updated") and r.get("topic_key") and str(r.get("urgency") or "").lower() == "urgent"
        }
        after_items = daemon.open_items()
        new_items = [
            it for it in after_items
            if (
                it["code"] not in before_codes
                and it["code"] not in silent_alert_codes
            )
            or it["code"] in woken_codes
            or it["code"] in breakdown_push_by_code
            or it["code"] in updated_urgent_topic_codes
        ]

        pushed = {"sent": 0, "pruned": 0, "failed": 0}
        in_app_deferred = 0
        quiet_held = 0
        for it in new_items:
            owner_lbl = desk_d.workspace_label(it["owner"])
            is_woken = it["code"] in woken_codes
            is_alert_update = it["code"] in breakdown_push_by_code
            is_topic_urgent_update = it["code"] in updated_urgent_topic_codes and it["code"] in before_codes
            title = (
                f"Back on deck · {owner_lbl}" if is_woken
                else (
                    f"{owner_lbl} alert update" if is_alert_update
                    else (f"{owner_lbl} update" if is_topic_urgent_update else f"{owner_lbl}")
                )
            )
            body = it["subject"] or it["body"][:140]
            if is_woken:
                ev_key = f"{it['code']}:wake:{woken_map.get(it['code'], 'due')}"
            elif is_alert_update:
                cyc = int(breakdown_push_by_code[it["code"]].get("cycle") or 1)
                ev_key = f"{it['code']}:breakdown:cycle:{cyc}"
            elif is_topic_urgent_update:
                ev_key = f"{it['code']}:rev:{it.get('revision_count') or 2}"
            elif str(it["urgency"]).lower() == "urgent":
                ev_key = f"{it['code']}:urgent"
            else:
                ev_key = f"{it['code']}:new"
            p = webpush.notify_all(
                daemon.conn,
                title,
                body,
                code=it["code"],
                event_key=ev_key,
                urgency=it["urgency"],
                vapid_path=vapid_path,
                sender_fn=push_sender,
            )
            for k in pushed:
                pushed[k] += p[k]
            in_app_deferred += p.get("deferred", 0)
            quiet_held += p.get("quiet_held", 0)

        # Flush unacked foreground-deferred notifications and recover any abandoned claims
        fb = webpush.flush_due_fallbacks(
            daemon.conn,
            vapid_path=vapid_path,
            sender_fn=push_sender,
        )
        for k in pushed:
            pushed[k] += fb[k]
        quiet_held += fb.get("quiet_held", 0)

        daemon.prune_old_dumps()
        webpush.prune_old_deliveries(daemon.conn)
        drain_res = daemon.drain_deliveries(on_failure=lambda row: print(
            "steer delivery " + json.dumps(row, ensure_ascii=True, separators=(",", ":")), file=sys.stderr))
        att_recovered = daemon.recover_abandoned_attachment_claims()
        if file_sender is not None:
            effective_file_sender = file_sender
        elif transport is None:
            effective_file_sender = desk_d.send_attachments_to_business
        else:
            effective_file_sender = None
        att_drain_res = (
            daemon.drain_attachment_deliveries(file_sender=effective_file_sender)
            if effective_file_sender is not None
            else []
        )
        # Reconcile legacy ledger closures strictly from verified durable delivery receipts
        legacy_reconciled = 0
        if legacy_bridge is not None and ledger_path and Path(ledger_path).is_file():
            deliv_rows = daemon.conn.execute(
                """
                SELECT i.code, i.decision_id, i.reply_text, i.created_at
                FROM items i
                WHERE i.status = 'delivered' AND i.decision_id IS NOT NULL
                ORDER BY i.id DESC LIMIT 50
                """
            ).fetchall()
            for dr in deliv_rows:
                rcpt = daemon.has_delivered_receipt(dr["code"], dr["decision_id"])
                if rcpt is not None:
                    closed_ok = legacy_bridge.close_in_legacy(
                        dr["code"],
                        dr["reply_text"] or "",
                        Path(ledger_path),
                        decision_id=dr["decision_id"],
                        expected_asked_at=dr["created_at"] or None,
                        delivery_receipt_id=rcpt.get("delivery_id"),
                        delivered_at=rcpt.get("delivered_at"),
                    )
                    if closed_ok:
                        legacy_reconciled += 1
        effective_snapshot_dir = snapshot_base_dir
        if effective_snapshot_dir is None:
            try:
                if Path(db_path).resolve() == desk_d.DEFAULT_DB.resolve():
                    effective_snapshot_dir = DEFAULT_SNAPSHOT_BASE_DIR
            except OSError:
                effective_snapshot_dir = None
        snapshots_exported = (
            export_business_card_snapshots(daemon, effective_snapshot_dir)
            if effective_snapshot_dir is not None
            else {}
        )
        return {
            "legacy": legacy_res,
            "legacy_reconciled": legacy_reconciled,
            "drops_created": [r["code"] for r in drop_res],
            "drops_rejected": rejected_drops,
            "woken": sorted(woken_codes),
            "late_nudged": late_nudged,
            "new_notified": [it["code"] for it in new_items],
            "push": pushed,
            "in_app_deferred": in_app_deferred,
            "quiet_held": quiet_held,
            "fallbacks_sent": fb["sent"],
            "drain": drain_res,
            "attachments_drained": att_drain_res,
            "attachments_recovered_uncertain": att_recovered,
            "snapshots_exported": snapshots_exported,
        }
    finally:
        daemon.close()


def restart_check_step(db_path: Path) -> str:
    """The restart check's turn, after the cards: whatever goes wrong in it never costs a sync."""
    try:
        import restart_check

        return restart_check.tick(db_path)
    except Exception as exc:  # noqa: BLE001
        print(f"steer restart check: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
        return "error"


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="desk-sync-tick")
    p.add_argument("--db", type=Path, default=desk_d.DEFAULT_DB)
    # Legacy ledger bridge is opt-in only (disabled by default).
    p.add_argument("--legacy-ledger", type=Path, default=None,
                   help="Opt-in: legacy ledger.json to sync (default: off)")
    p.add_argument("--legacy-recent", type=Path, default=None,
                   help="Opt-in: legacy recent.jsonl for full text (used only with --legacy-ledger)")
    p.add_argument("--inbox-dir", type=Path, default=DEFAULT_INBOX_DIR)
    p.add_argument("--vapid", type=Path, default=webpush.DEFAULT_VAPID_PATH)
    p.add_argument("--snapshot-base-dir", type=Path, default=DEFAULT_SNAPSHOT_BASE_DIR)
    args = p.parse_args(argv)
    res = run_tick(
        db_path=args.db,
        ledger_path=args.legacy_ledger,
        recent_path=args.legacy_recent,
        inbox_dir=args.inbox_dir,
        vapid_path=args.vapid,
        snapshot_base_dir=args.snapshot_base_dir,
    )
    if args.db.resolve() == desk_d.DEFAULT_DB.resolve():  # it reads this machine's live agents: never for another db
        res["restart_check"] = restart_check_step(args.db)
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
