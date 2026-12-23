#!/usr/bin/env python3
"""deck_pwa.py: Calm, zero-dependency 1-page tailnet Decision Deck PWA backed by desk_d SQLite.

Features:
  - Mobile-first warm-paper iOS PWA (Add to Home Screen, standalone mode, dark-mode aware).
  - Full-width inline 9:19.5 visual card support (/media/<item_id>, strictly DB-allowlisted).
  - One-tap Approve / Hold / Note actions -> desk_d.decide_item() -> immediate hc delivery drain.
  - Quick Brain Dump input -> desk_d.ingest_inbound() (credential guard + fast path + router).
  - Zero npm/React/external deps; binds strictly to loopback or Tailscale IP (never 0.0.0.0).
  - Optional shared token (POST /login sets HttpOnly Secure SameSite=Lax cookie for Home Screen PWA).
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import email.parser
import email.policy
import hashlib
import hmac
import html
import http.cookies
import inspect
import json
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urlparse
try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

LOCAL_TZ_NAME = os.environ.get("DESK_LOCAL_TZ", "America/Los_Angeles")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app_icons
import desk_d
import steer_config
try:
    import legacy_bridge
except ImportError:
    legacy_bridge = None  # Optional in standalone public Steer releases
import system_status
import system_tiles
# webpush imports without `cryptography` (push signing is the only part that needs it). When it is missing the
# server and --demo still start; push routes answer 403 and startup prints one push-disabled warning.
import webpush
PUSH_AVAILABLE = bool(getattr(webpush, "CRYPTO_AVAILABLE", False))
DEFAULT_PORT = 8787
# Request threads read waiting-agent probes from a snapshot this often refreshed off-thread.
WAITING_META_REFRESH_SEC = 15.0
# A pair keeps its last verified probe value through at most this many refreshes in a row that left it
# unanswered (timed out or failed); then the row stops showing an old "working" state.
WAITING_META_MAX_MISSES = 4
PRESENCE_FLUSH_SEC = 3.0
# D279 preset toggles never queue behind a long write: wait at most this long for the lock, then 503.
PRESET_WRITE_WAIT_SEC = 1.0
# A stuck-delivery id in POST /api/deliveries/<id>/{retry,dismiss,undismiss}: a positive integer, nothing else.
DELIVERY_ID_RE = re.compile(r"^[1-9][0-9]{0,15}$")
# Heartbeats coalesce only while SQLite still holds a visible row young enough that a delayed
# flush cannot let it go stale for push suppression; otherwise they write through.
PRESENCE_COALESCE_MAX_AGE_SEC = webpush.PRESENCE_FRESH_SECONDS - 2 * PRESENCE_FLUSH_SEC
import balance_deck
import deck_attachments
import deck_views
import demo_mode
import media_preview
import mix_photos
import reading_images
import static_assets
import steer_presets
from demo_mode import (
    DEMO_LOOPBACK_HOSTS,
    DemoTransport as _DemoTransport,
    seed_demo_workspace,
    validate_demo_host,
)

from balance_deck import (
    BALANCE_CARD_ID_RE,
    BALANCE_DECK_MAX_BYTES,
    BALANCE_DECK_MAX_CARDS,
    BALANCE_DECK_REV_RE,
    BALANCE_DECK_SCHEMA,
    BALANCE_FIELD_MAX,
    BALANCE_NOTE_CONTROL_RE,
    BALANCE_NOTE_MAX,
    BALANCE_PILLAR_RE,
    BALANCE_TEXT_MAX,
    BALANCE_VOTE_REASONS,
    _balance_text,
    balance_card_id,
    balance_cards_from_notes,
    parse_balance_catalog,
    read_private_json,
)
from deck_attachments import (
    ALLOWED_DIAGRAM_EXTS,
    ALLOWED_IMAGE_EXTS,
    ALLOWED_MEDIA_EXTS,
    ALLOWED_UPLOAD_EXTS,
    ALLOWED_UPLOAD_DOC_EXTS,
    ALLOWED_UPLOAD_IMAGE_EXTS,
    ALLOWED_UPLOAD_TEXT_EXTS,
    ALLOWED_VIDEO_EXTS,
    MAX_DUMP_POST_BYTES,
    MAX_POST_BYTES,
    MAX_UPLOAD_COUNT,
    MAX_UPLOAD_FILE_BYTES,
)
from static_assets import (
    APP_CSP,
    ICON_SVG,
    MANIFEST_JSON,
    MEDIA_SANDBOX_CSP,
    STATIC_ASSET_CSP,
    STATIC_ASSETS,
    STATIC_DIR,
)

from deck_views import (
    MAX_API_CONTEXT_CHARS,
    SQLITE_MAX_INT,
    THREAD_PATH_RE,
)


def _parse_origin_tuple(raw: str, *, allow_path: bool = False) -> Optional[Tuple[str, str]]:
    """Parse an http(s) Origin or Referer into (scheme, normalized_host), failing closed on parse errors."""
    text = (raw or "").strip()
    if not text or text.lower() == "null":
        return None
    try:
        parsed = urlparse(text)
        port = parsed.port
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return None
    hostname = (parsed.hostname or "").lower()
    if not hostname or parsed.username is not None or parsed.password is not None:
        return None
    if not allow_path and (parsed.path != "" or parsed.query or parsed.fragment):
        return None
    host_fmt = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 443 if scheme == "https" else 80
    norm_host = f"{host_fmt}:{port}" if (port is not None and port != default_port) else host_fmt
    return (scheme, norm_host)


def _is_loopback_hostname(host: str) -> bool:
    if not host:
        return False
    if host.startswith("["):
        bare = host.split("]", 1)[0] + "]"
    else:
        bare = host.rsplit(":", 1)[0]
    return bare.lower() in ("127.0.0.1", "localhost", "[::1]")


class PresetWriteBusy(RuntimeError):
    """The write lock stayed busy past PRESET_WRITE_WAIT_SEC (HTTP 503; the client rolls back and retries)."""


AmbiguousCardCode = desk_d.AmbiguousCardCode  # one rule, one resolver: desk_d.resolve_item_row


def supplied_owner(query: str) -> Optional[str]:
    """A request's ?owner= exactly as it was supplied, or None when the parameter is absent. Only omission means
    "no workspace selected": `?owner=` and `?owner=%20ops` are still selectors. They are handed on untouched (no
    strip, no "blank means none"), name no workspace and are refused where the owner is bound. A parameter given
    twice names no single workspace (ValueError)."""
    values = parse_qs(query, keep_blank_values=True).get("owner")
    if values is None:
        return None
    if len(values) != 1:
        raise ValueError("invalid owner")
    return values[0]


class DeckApp:
    """Thread-safe controller wrapping DeskDaemon for the PWA HTTP server."""

    def __init__(
        self,
        db_path: Path,
        *,
        token: Optional[str] = None,
        dry_run_deliveries: bool = False,
        banner: str = "",
        transport: Optional[Any] = None,
        brain_dump_router: Optional[Any] = None,
        file_sender: Optional[Any] = None,
        working_starts_provider: Optional[Any] = None,
        legacy_ledger: Optional[Path] = None,
        legacy_recent: Optional[Path] = None,
        vapid_path: Optional[Path] = None,
        incident_watch_db: Optional[Path] = None,
        closeout_db: Optional[Path] = None,
        static_dir: Optional[Path] = None,
        now_fn: Optional[Any] = None,
        config: Optional[Dict[str, Any]] = None,
        demo_mode: bool = False,
        snapshot_base_dir: Optional[Path] = None,
        trusted_origin: Optional[str] = None,
        skills_dir: Optional[Path] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.skills_dir = Path(skills_dir) if skills_dir is not None else None
        self.snapshot_base_dir = Path(snapshot_base_dir) if snapshot_base_dir is not None else None
        raw_origin = trusted_origin if trusted_origin is not None else os.environ.get("STEER_TRUSTED_ORIGIN")
        if raw_origin and raw_origin.strip():
            parsed_origin = _parse_origin_tuple(raw_origin.strip(), allow_path=False)
            if parsed_origin is None:
                raise ValueError(f"invalid trusted_origin (expected http(s)://host[:port]): {raw_origin!r}")
            self.trusted_origin: Optional[Tuple[str, str]] = parsed_origin
        else:
            self.trusted_origin = None
        self.incident_watch_db = Path(incident_watch_db) if incident_watch_db is not None else None
        self.closeout_db = Path(closeout_db) if closeout_db is not None else None
        self.static_dir = Path(static_dir) if static_dir is not None else STATIC_DIR
        self.shared_dir = self.static_dir.parent / "shared"
        self.now_fn = now_fn or desk_d.utc_now
        self.demo_mode = bool(demo_mode)
        self.config = config if config is not None else (
            steer_config.load_steer_config(use_starter_only=True) if self.demo_mode else steer_config.get_config()
        )
        tok = (token or "").strip()
        if not tok:
            if self.demo_mode:
                tok = "demo-" + secrets.token_hex(12)
            else:
                raise ValueError("non-empty auth token is required")
        self.token = tok
        # What a client may learn about which sign-in answered it: a keyed digest, never the token.
        # A device binds its stored deck to this and shows it again only to the same session.
        self.session_id = hmac.new(tok.encode("utf-8"), b"steer-session-v1", hashlib.sha256).hexdigest()[:16]
        self.runtime_assets_dir = self.db_path.parent / "assets"
        self.runtime_notes_file = self.db_path.parent / "notes.json"
        self.balance_deck_file = self.db_path.parent / "balance-deck" / "deck.json"
        self.feed_items_file = self.db_path.parent / "feed_items.json"
        self.dry_run_deliveries = dry_run_deliveries
        self.banner = banner or ("Interactive Demo · Loopback only · Ephemeral sandbox" if self.demo_mode else "")
        self.transport = transport if transport is not None else (_DemoTransport() if self.demo_mode else None)
        if file_sender is not None:
            self.file_sender = file_sender
        elif self.transport is None:
            self.file_sender = self._send_attachments_to_business
        else:
            self.file_sender = None
        # The live provider forks hc/gate-prompt probes, so request threads only read its snapshot.
        self._async_waiting_meta = False
        if working_starts_provider is not None:
            self.working_starts_provider = working_starts_provider
        elif self.transport is None and not dry_run_deliveries and not self.demo_mode:
            self.working_starts_provider = system_status.collect_verified_waiting_meta
            self._async_waiting_meta = True
        else:
            self.working_starts_provider = lambda targets: {}
        self.brain_dump_router = brain_dump_router
        self.legacy_ledger = Path(legacy_ledger) if legacy_ledger else None
        self.legacy_recent = Path(legacy_recent) if legacy_recent else None
        self.vapid_path = None if self.demo_mode else (Path(vapid_path) if vapid_path else webpush.DEFAULT_VAPID_PATH)
        self.lock = threading.Lock()
        self._preferences_export_lock = threading.Lock()
        self._closed = False
        self._bg_lock = threading.Lock()
        self._bg_running: set = set()
        self._bg_threads: set = set()
        self._priority_notices: deque[Tuple[Any, str, str, str]] = deque()
        self._waiting_snapshot: Dict[str, Any] = {"key": None, "at": 0.0, "data": {}, "misses": {}}
        self._waiting_status = threading.local()  # the last _waiting_meta answer's freshness, per request thread
        self._presence_lock = threading.Lock()
        self._presence_db: Dict[str, Tuple[bool, float]] = {}  # what SQLite holds per endpoint
        self._presence_pending: Dict[str, float] = {}  # coalesced visible heartbeats not yet flushed
        self._presence_stop = threading.Event()
        self._presence_flusher: Optional[threading.Thread] = None
        # Schema, migrations and push tables run ONCE here; requests use light connect_db() connections.
        d = desk_d.DeskDaemon(
            db_path=self.db_path,
            transport=self.transport,
            brain_dump_router=self.brain_dump_router,
            now_fn=self.now_fn,
            config=self.config,
        )
        try:
            webpush.ensure_push_table(d.conn)
            if not self.demo_mode:
                from release_flow import welcome_after_update
                welcome_after_update(d)
            # Operator messages stuck with no team become "Which workspace?" cards (idempotent).
            d.backfill_clarify_cards()
            if self.legacy_ledger and legacy_bridge is not None:
                legacy_bridge.sync_from_legacy(d, self.legacy_ledger, self.legacy_recent)
        finally:
            d.close()
        if self.demo_mode:
            try:
                if not mix_photos.list_photos(self.db_path.parent):
                    mix_photos.store_photo(self.db_path.parent, mix_photos.make_demo_photo_bytes(), now_dt=self.now_fn())
            except Exception:
                pass

    def close(self) -> None:
        """Stop background work, wait for in-flight threads, and flush coalesced presence."""
        with self.lock:
            with self._bg_lock:
                self._closed = True
                bg_threads = [t for t in self._bg_threads if t is not threading.current_thread()]
        self._presence_stop.set()
        with self._presence_lock:
            flusher = self._presence_flusher
        if flusher is not None and flusher is not threading.current_thread():
            flusher.join(timeout=2.0)
        for t in bg_threads:
            t.join(timeout=5.0)
        system_status.wait_for_background_refresh(db_path=self.db_path, timeout=5.0)
        self.flush_presence()

    def get_client_config(self) -> Dict[str, Any]:
        return steer_config.client_config_payload(self.config, demo_mode=self.demo_mode)

    def health_check(self) -> Tuple[int, Dict[str, Any]]:
        """Readiness for the outage watchdog: cheap read-only queries against core Steer tables. No app lock, no hc probes, no counts."""
        try:
            conn = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.5)
            try:
                conn.execute("SELECT 1 FROM items LIMIT 1").fetchone()
                conn.execute("SELECT 1 FROM meta LIMIT 1").fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "db": "error"}
        return HTTPStatus.OK, {"ok": True, "db": "ok"}

    def _read_appearance_from_conn(self, conn: sqlite3.Connection) -> Dict[str, Any]:
        default_p = str(self.config.get("default_icon") or app_icons.DEFAULT_ICON_PRESET)
        return app_icons.read_appearance_state(conn, self.runtime_assets_dir, default_preset=default_p)

    def get_appearance(self) -> Dict[str, Any]:
        d = self._open(read_only=True)
        try:
            return self._read_appearance_from_conn(d.conn)
        finally:
            d.close()

    def set_icon_preset(self, preset: str) -> Dict[str, Any]:
        default_p = str(self.config.get("default_icon") or app_icons.DEFAULT_ICON_PRESET)
        with self.lock:
            d = self._open()
            try:
                return app_icons.write_appearance_preset(d.conn, self.runtime_assets_dir, preset, default_preset=default_p)
            finally:
                d.close()

    def get_preferences(self) -> Dict[str, Any]:
        d = self._open(read_only=True)
        try:
            return {"ok": True, "theme": d.get_operator_theme(), "fyi_quiet_hours": d.get_fyi_quiet_hours()}
        finally:
            d.close()

    def _preferences_snapshot_dir(self) -> Optional[Path]:
        if self.demo_mode:
            return None
        if self.snapshot_base_dir is not None:
            return self.snapshot_base_dir
        if self.transport is None and not self.dry_run_deliveries:
            import inbox_sync

            return Path(inbox_sync.DEFAULT_SNAPSHOT_BASE_DIR)
        return None

    def set_preferences(
        self, theme: Any = None, scheme: Any = None, *, surface: Any = None, fyi_quiet_hours: Any = None
    ) -> Dict[str, Any]:
        """Persist the operator's active PWA theme and/or FYI quiet hours.

        `surface` ('phone' or 'desktop'; omitted means desktop) tags the reporting client. The response carries the
        effective theme, which stays the phone's whenever a phone has reported. A theme change best-effort refreshes
        per-workspace card snapshots; quiet hours stay operator-only.
        """
        if theme is None and fyi_quiet_hours is None:
            raise ValueError("expected theme or fyi_quiet_hours")
        if surface is not None and surface not in steer_config.OPERATOR_THEME_SURFACES:
            raise ValueError(f"surface must be one of {', '.join(steer_config.OPERATOR_THEME_SURFACES)}")
        snap_dir = self._preferences_snapshot_dir()
        with self.lock:
            d = self._open()
            try:
                if fyi_quiet_hours is not None:  # validate before writing either preference
                    steer_config.resolve_fyi_quiet_hours(fyi_quiet_hours, d.get_fyi_quiet_hours())
                out: Dict[str, Any] = {"ok": True}
                if theme is not None:
                    out["theme"] = d.set_operator_theme(theme, scheme, surface)
                else:
                    out["theme"] = d.get_operator_theme()
                out["fyi_quiet_hours"] = (
                    d.set_fyi_quiet_hours(fyi_quiet_hours) if fyi_quiet_hours is not None else d.get_fyi_quiet_hours()
                )
            finally:
                d.close()
        # Snapshot export writes files per workspace, so it runs after the lock is released. Exports are serialized
        # and each reads the theme only once it holds the export lock, so the last one to publish always carries
        # the newest saved theme: a slow export from an older PUT can never overwrite a newer PUT's snapshot.
        if theme is not None:
            self._refresh_business_snapshots()
        return out

    def _refresh_business_snapshots(self) -> None:
        """Best-effort serialized refresh of per-workspace steer-cards.json snapshots outside self.lock."""
        snap_dir = self._preferences_snapshot_dir()
        if snap_dir is None or not snap_dir.is_dir():
            return
        try:
            import inbox_sync

            with self._preferences_export_lock:
                d = self._open(read_only=True)
                try:
                    inbox_sync.export_business_card_snapshots(d, snap_dir)
                finally:
                    d.close()
        except Exception:
            pass

    def reset_icon_preset(self) -> Dict[str, Any]:
        return self.set_icon_preset(str(self.config.get("default_icon") or app_icons.DEFAULT_ICON_PRESET))

    def resolve_active_icon_bytes(self, *, size: int = 180, prefer_svg: bool = False) -> Tuple[bytes, str, int]:
        ap = self.get_appearance()
        data, ctype = app_icons.resolve_active_icon(
            ap["icon_preset"],
            self.runtime_assets_dir,
            size=size,
            prefer_svg=prefer_svg,
            static_dir=self.static_dir,
        )
        return data, ctype, ap["icon_rev"]

    def _demo_system_status(self) -> Dict[str, Any]:
        return demo_mode.build_demo_system_status(self.config, self.now_fn, self.db_path)

    # ---- D279 Steer preset routines

    def _runtime_routines(self) -> List[Dict[str, Any]]:
        if self.demo_mode:
            return list(self._demo_system_status().get("routines") or [])
        return system_status.collect_routines(self.config)

    def _preset_views(self, d: desk_d.DeskDaemon, runtime_rows: Any = None) -> List[Dict[str, Any]]:
        return steer_presets.build_preset_views(
            d.conn, now_ts=desk_d.utc_now(self.now_fn()).timestamp(),
            balance_deck_path=self.balance_deck_file, runtime_rows=runtime_rows, config=self.config, demo=self.demo_mode,
        )

    def get_routine_presets(self, runtime_rows: Any = None) -> Dict[str, Any]:
        """Lock-free WAL read of every preset with its live status line, plus the six allowlisted slots."""
        rows = self._runtime_routines() if runtime_rows is None else runtime_rows
        d = self._open(read_only=True)
        try:
            return {"ok": True, "presets": self._preset_views(d, rows), "slots": steer_presets.slot_views()}
        finally:
            d.close()

    def set_routine_preset(self, preset_id: str, patch: Any, *, idempotency_key: Optional[str]) -> Dict[str, Any]:
        """Persist one validated {enabled?, slot?} patch. Fails fast (PresetWriteBusy) instead of queueing."""
        steer_presets.validate_preset_patch(preset_id, patch)
        if not self.lock.acquire(timeout=PRESET_WRITE_WAIT_SEC):
            raise PresetWriteBusy()
        try:
            d = self._open(busy_timeout_ms=int(PRESET_WRITE_WAIT_SEC * 1000))
            try:
                d.set_routine_preset(preset_id, patch, idempotency_key=idempotency_key)
            except sqlite3.OperationalError as exc:
                raise PresetWriteBusy() from exc
            finally:
                d.close()
        finally:
            self.lock.release()
        if preset_id == "agent-blocked":
            self._refresh_business_snapshots()
        out = self.get_routine_presets()
        out["preset"] = next(p for p in out["presets"] if p["id"] == preset_id)
        return out

    def set_team_priority(self, owner: str, payload: Any) -> Dict[str, Any]:
        """The operator's one-line priority for a team: {"text": "<= 80 chars"} saves ("" clears) and
        {"renew": true} keeps the words and moves the stamp. Returns the stored line as /api/system shows it."""
        if (not isinstance(payload, dict) or set(payload) not in ({"text"}, {"renew"})
                or ("renew" in payload and payload["renew"] is not True)):
            raise ValueError("expected {text} or {renew: true}")
        if not self.lock.acquire(timeout=PRESET_WRITE_WAIT_SEC):
            raise PresetWriteBusy()
        try:
            d = self._open(busy_timeout_ms=int(PRESET_WRITE_WAIT_SEC * 1000))
            try:
                stored, changed = d.set_team_priority(owner, text=payload.get("text"), renew="renew" in payload)
                if changed and not (self.demo_mode or self.dry_run_deliveries):
                    self._queue_priority_notice(d.transport, owner, stored)
            except sqlite3.OperationalError as exc:
                raise PresetWriteBusy() from exc
            finally:
                d.close()
        finally:
            self.lock.release()
        now_ts = desk_d.utc_now(self.now_fn()).timestamp()
        return {"ok": True, "owner": owner, "priority": system_status.team_priority_view(stored, now_ts)}

    def _queue_priority_notice(self, transport: Any, owner: str, stored: Optional[Dict[str, str]]) -> None:
        """Queue in commit order under self.lock. Never wait for transport or retry an uncertain send."""
        target = next((ws.get("orchestrator") for ws in self.config.get("workspaces", []) if ws.get("id") == owner), None)
        if not target:
            return
        update = (f'"{stored["text"]}". Not an approval for spending, mail to anyone else, deletion, or publication.'
                  if stored else "cleared (no active team priority set).")
        with self._bg_lock:
            if self._closed:
                return
            self._priority_notices.append((transport, owner, target, f"Desk priority update for {owner}: {update}"))
            if len(self._priority_notices) == 1:
                t = threading.Thread(target=self._send_priority_notices, name="steer-priority", daemon=True)
                self._bg_threads.add(t)
                try:
                    t.start()
                except (OSError, RuntimeError):
                    self._bg_threads.discard(t)
                    self._priority_notices.clear()

    def _send_priority_notices(self) -> None:
        try:
            while True:
                with self._bg_lock:
                    transport, owner, target, prompt = self._priority_notices[0]
                try:
                    transport.deliver(owner, target, prompt)
                except Exception:
                    pass  # Best effort only. The saved priority remains available on replies and wakes.
                with self._bg_lock:
                    self._priority_notices.popleft()
                    if not self._priority_notices:
                        return
        finally:
            with self._bg_lock:
                self._bg_threads.discard(threading.current_thread())

    def attach_routine_presets(self, snap: Dict[str, Any]) -> Dict[str, Any]:
        """/api/system with the presets section; runner rows that materialize a preset are not listed twice."""
        out = dict(snap)
        runtime = [r for r in (snap.get("routines") or []) if isinstance(r, dict)]
        out["routines"] = [r for r in runtime if not steer_presets.is_preset_runtime_row(r)]
        try:
            res = self.get_routine_presets(runtime_rows=runtime)
            out["routine_presets"], out["routine_preset_slots"] = res["presets"], res["slots"]
        except Exception as exc:  # System must render even if the presets read fails
            sys.stderr.write(f"deck: routine presets read failed ({type(exc).__name__})\n")
        return out

    def get_routine_detail(self, owner: str, rid: str) -> Optional[Dict[str, Any]]:
        """HS322 routine inspector: one routine by exact (owner, id) + its SKILL.md; None when unknown.
        Raises ValueError on a malformed reference. Paths never come from (or go back to) the client.
        D279 presets (owner ``steer``) also read Steer's bundled skills/ dir as a last fallback root."""
        if steer_presets.is_preset_ref(owner, rid):
            rows = self.get_routine_presets()["presets"]
            if self.demo_mode:
                roots = [self.skills_dir or demo_mode.demo_skills_dir(self.db_path)]
            else:
                roots = system_status.routine_skills_dirs(self.config, owner) if self.skills_dir is None else [self.skills_dir]
            return system_status.routine_detail(owner, rid, routines=rows,
                                                skills_dir=[*roots, steer_presets.BUNDLED_SKILLS_DIR])
        if self.demo_mode:
            routines = self._demo_system_status().get("routines") or []
            skills = self.skills_dir or demo_mode.demo_skills_dir(self.db_path)
            return system_status.routine_detail(owner, rid, routines=routines, skills_dir=skills)
        return system_status.routine_detail(owner, rid, cfg=self.config, skills_dir=self.skills_dir,
                                            routines=system_status.collect_routines(self.config, db_path=self.db_path))

    def _resolve_catchup_skill(self, owner: str) -> Optional[str]:
        """Validated catch-up skill slug for ``owner`` iff its playbook & SKILL.md are readable."""
        return self._resolve_hook_skill(owner, system_status.CATCHUP_ROUTINE_ID)

    def _resolve_hook_skill(self, owner: str, hook_id: str) -> Optional[str]:
        """Validated skill slug a workspace plugged into ``hook_id`` (WORKSPACE_HOOK_IDS), else None."""
        if self.demo_mode:
            routines = self._demo_system_status().get("routines") or []
            skills = self.skills_dir or demo_mode.demo_skills_dir(self.db_path)
            return system_status.resolve_workspace_hook_skill(owner, hook_id, routines=routines, skills_dir=skills)
        return system_status.resolve_workspace_hook_skill(owner, hook_id, cfg=self.config, skills_dir=self.skills_dir)

    def _resolve_review_hook_skill(self, code: str, intent: str) -> Optional[str]:
        """For a 2nd opinion / stress-test tap: the card owner's matching playbook skill, else None (built-in rubric)."""
        hook_id = desk_d.REVIEW_HOOK_IDS.get(intent)
        key = str(code or "").strip().upper()
        if not hook_id or not desk_d.CARD_CODE_RE.fullmatch(key):
            return None
        d = self._open(read_only=True)
        try:
            row = desk_d.resolve_item_row(d.conn, key)
        except desk_d.AmbiguousCardCode:
            return None  # the decide that follows refuses a shared code; no workspace's playbook is guessed here
        finally:
            d.close()
        if row is None:
            return None
        try:
            return self._resolve_hook_skill(str(row["owner"]), hook_id)
        except Exception:
            return None

    def vapid_public_key(self) -> str:
        if self.demo_mode or self.vapid_path is None:
            raise PermissionError("web push is disabled in demo mode")
        if not PUSH_AVAILABLE:
            raise PermissionError(webpush.PUSH_DISABLED_REASON)
        return webpush.ensure_vapid_keys(self.vapid_path)["public_b64u"]

    def subscribe_push(self, endpoint: str, p256dh: str, auth: str) -> Dict[str, Any]:
        if self.demo_mode or self.vapid_path is None:
            raise PermissionError("web push is disabled in demo mode")
        if not PUSH_AVAILABLE:
            raise PermissionError(webpush.PUSH_DISABLED_REASON)
        if not endpoint.startswith("https://") or not p256dh or not auth:
            raise ValueError("invalid push subscription")
        with self.lock:
            d = self._open()
            try:
                webpush.save_subscription(d.conn, endpoint, p256dh, auth, desk_d.iso_utc())
                vapid = webpush.ensure_vapid_keys(self.vapid_path)
                status, detail = webpush.send_push(
                    {"endpoint": endpoint, "p256dh": p256dh, "auth": auth},
                    {"title": "Steer", "body": "Push notifications are live.", "url": "/"},
                    vapid,
                )
                return {"ok": True, "test_push_status": status, "detail": detail}
            finally:
                d.close()

    def unsubscribe_push(self, endpoint: str) -> Dict[str, Any]:
        if self.demo_mode:
            raise PermissionError("web push is disabled in demo mode")
        with self.lock:
            d = self._open()
            try:
                webpush.delete_subscription(d.conn, endpoint)
            finally:
                d.close()
        with self._presence_lock:
            self._presence_db.pop(endpoint, None)
            self._presence_pending.pop(endpoint, None)
        return {"ok": True}

    def _routes_local(self, owner: str, *, transport: Optional[Any] = None) -> bool:
        """True when owner runs under this OS user (local_owner or runtime.single_user)."""
        eff_transport = self.transport if transport is None else transport
        return desk_d.owner_routes_local(owner, transport=eff_transport, config=self.config)

    def _open(
        self, *, read_only: bool = False, synchronous: str = "FULL", busy_timeout_ms: Optional[int] = None
    ) -> desk_d.DeskDaemon:
        """Per-request DeskDaemon on a light connection (the schema pass already ran in __init__).

        read_only=True never takes the WAL write lock, so it needs no self.lock either.
        """
        return desk_d.DeskDaemon(
            db_path=self.db_path,
            transport=self.transport,
            brain_dump_router=self.brain_dump_router,
            now_fn=self.now_fn,
            conn=desk_d.connect_db(
                self.db_path, read_only=read_only, synchronous=synchronous, busy_timeout_ms=busy_timeout_ms
            ),
            config=self.config,
        )

    def _kick_background(self, name: str, fn: Any) -> None:
        """Run fn on a daemon thread unless closed or a job with this name is already running."""
        with self._bg_lock:
            if self._closed or name in self._bg_running:
                return
            self._bg_running.add(name)

            def run() -> None:
                try:
                    fn()
                except Exception as exc:
                    print(f"desk-deck: background {name} failed: {type(exc).__name__}", file=sys.stderr, flush=True)
                finally:
                    with self._bg_lock:
                        self._bg_running.discard(name)
                        self._bg_threads.discard(threading.current_thread())

            t = threading.Thread(target=run, name=f"steer-{name}", daemon=True)
            try:
                t.start()
            except RuntimeError:
                self._bg_running.discard(name)
            else:
                self._bg_threads.add(t)

    def _waiting_meta(self, targets: List[Tuple[str, str]]) -> Dict[Tuple[str, str], Any]:
        """working_starts_provider for request threads: never forks probes on the caller's thread.

        Stale-while-revalidate: the last verified values are served whatever their age while one background
        refresh runs, and the answer's freshness ({"age_s", "fresh"}) is left for get_state to report. A row
        loses its "working" state only when a finished probe says so or after WAITING_META_MAX_MISSES refreshes
        in a row left it unanswered (see _refresh_waiting_meta).
        """
        if not self._async_waiting_meta:
            self._waiting_status.value = {"age_s": 0.0, "fresh": True}
            return self.working_starts_provider(targets)
        want = tuple(sorted(set(targets)))
        with self._bg_lock:
            snap = self._waiting_snapshot
            probed = snap["key"] is not None
            age = time.monotonic() - snap["at"]
            covered = probed and set(want) <= set(snap["key"])
            unanswered = any(snap["misses"].get(pair) for pair in want)
            data = {pair: snap["data"][pair] for pair in want if pair in snap["data"]}
        due = snap["key"] != want or age >= WAITING_META_REFRESH_SEC
        self._waiting_status.value = {
            "age_s": round(age, 1) if probed else None,
            "fresh": covered and not unanswered and age < 4 * WAITING_META_REFRESH_SEC,
        }
        if due:
            self._kick_background("waiting-meta", lambda: self._refresh_waiting_meta(want))
        return data

    def _refresh_waiting_meta(self, want: Tuple[Tuple[str, str], ...]) -> None:
        report: Dict[str, Any] = {}
        provider = self.working_starts_provider
        try:
            params = inspect.signature(provider).parameters.values()
            reports = any(p.name == "report" or p.kind is p.VAR_KEYWORD for p in params)
        except (TypeError, ValueError):
            reports = False
        try:
            data = (provider(list(want), report=report) if reports else provider(list(want))) or {}
        except Exception:
            data, report = {}, {"timed_out": True, "answered": set()}
        # A provider that reports nothing answered every pair it was asked about.
        answered = set(want) if "timed_out" not in report else set(report.get("answered") or ())
        if not report.get("timed_out"):
            answered |= set(data)
        with self._bg_lock:
            previous = self._waiting_snapshot
            misses = {pair: n for pair, n in previous["misses"].items() if pair in want}
            merged: Dict[Tuple[str, str], Any] = {}
            for pair in want:
                if pair in data:
                    merged[pair] = data[pair]
                    misses.pop(pair, None)
                elif pair in answered:
                    misses.pop(pair, None)  # a finished probe found it not working
                else:
                    misses[pair] = misses.get(pair, 0) + 1
                    if misses[pair] < WAITING_META_MAX_MISSES and pair in previous["data"]:
                        merged[pair] = previous["data"][pair]
            self._waiting_snapshot = {"key": want, "at": time.monotonic(), "data": merged, "misses": misses}

    def _last_waiting_status(self) -> Dict[str, Any]:
        """Freshness of the probe data behind this thread's last load_waiting_items; no probe needed reads fresh."""
        status = getattr(self._waiting_status, "value", None)
        self._waiting_status.value = None
        return dict(status) if status else {"age_s": None, "fresh": True}

    def _try_expire_due_items(self) -> None:
        """Expire due cards for a read path without ever waiting: one attempt with busy_timeout=0.

        Expiry is re-derivable, so synchronous=NORMAL is safe. If a writer holds the lock, the read-only
        open_items filter already hides due cards and the next poll retries.
        """
        try:
            d = self._open(synchronous="NORMAL", busy_timeout_ms=0)
            try:
                d.expire_stale_items()
            finally:
                d.close()
        except sqlite3.OperationalError:
            pass

    _item_media_list = staticmethod(deck_views.item_media_list)
    MAX_API_CONTEXT_CHARS = MAX_API_CONTEXT_CHARS
    SQLITE_MAX_INT = SQLITE_MAX_INT

    def _serialize_item(
        self,
        it: Dict[str, Any],
        *,
        skill_ref: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        return deck_views.serialize_item(
            it,
            max_context_chars=self.MAX_API_CONTEXT_CHARS,
            skill_ref=skill_ref,
        )

    _attach_thread = staticmethod(deck_views.attach_thread)

    def get_item(self, code: str, owner: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """One card for Detail. Codes match case-insensitively, so a legacy import can leave one code in two
        workspaces: `owner` (exactly as archived, as a History row carries it) picks the row, and its thread is
        walked inside that workspace only. A code that still names more than one row is never guessed at:
        AmbiguousCardCode (desk_d.resolve_item_row, the one resolver every write uses too)."""
        if owner is not None and not deck_views.HISTORY_OWNER_RE.fullmatch(owner):
            raise ValueError("invalid owner")
        d = self._open(read_only=True)
        try:
            row = desk_d.resolve_item_row(d.conn, code, owner)
            if row is None:
                return None
            raw_item = dict(row)
            skill_ref = deck_views.load_item_skill_ref(
                d.conn, raw_item.get("id"), owner=str(raw_item.get("owner") or "")
            )
            item_out = self._attach_thread(d, self._serialize_item(raw_item, skill_ref=skill_ref))
            # waiting_ack:<CODE> and parked_action:<CODE> have no workspace in their key: a code that names two rows
            # gets neither (deck_views.shared_codes), never the other row's.
            item_out["waiting_ack"] = deck_views.load_item_waiting_ack(d.conn, str(row["code"]))
            parked_at = deck_views.load_item_parked_at(d.conn, str(row["code"])) if str(row["status"]) == "open" else None
            item_out["parked"] = bool(parked_at)
            if parked_at:
                item_out["parked_at"] = parked_at
            return item_out
        finally:
            d.close()

    @staticmethod
    def _local_today_start_iso(now_dt: dt.datetime) -> str:
        return deck_views.local_today_start_iso(now_dt, tz_name=LOCAL_TZ_NAME)

    def _recent_stats(self, d: desk_d.DeskDaemon) -> Dict[str, int]:
        return deck_views.recent_stats(d, tz_name=LOCAL_TZ_NAME)

    def get_recent_activity(
        self,
        *,
        offset: int = 0,
        limit: int = 25,
        owner: Optional[str] = None,
        kind: Optional[str] = None,
        group: Optional[str] = None,
        q: Optional[str] = None,
        window: Optional[str] = None,
        before: Optional[str] = None,
    ) -> Dict[str, Any]:
        d = self._open(read_only=True)
        try:
            return deck_views.query_recent_activity(
                d, offset=offset, limit=limit, owner=owner, kind=kind, group=group, q=q, window=window,
                before=before, tz_name=LOCAL_TZ_NAME,
            )
        finally:
            d.close()

    def get_owed(self, *, owner: Optional[str] = None) -> Dict[str, Any]:
        """The owed list `steer owed` prints, read-only, for `steer owed --remote`."""
        if owner is not None and owner not in desk_d.OWNERS:
            raise ValueError("unknown workspace")
        d = self._open(read_only=True)
        try:
            return deck_views.load_owed(d.conn, now_dt=dt.datetime.now(dt.timezone.utc), owner=owner)
        finally:
            d.close()

    def _load_balance_catalog(self) -> Dict[str, Any]:
        """The operator catalog when it is present and valid, else the built-in deck from notes.json."""
        try:
            catalog = parse_balance_catalog(read_private_json(self.balance_deck_file, BALANCE_DECK_MAX_BYTES))
            if catalog is not None:
                return catalog
            notes = read_private_json(self.runtime_notes_file, BALANCE_DECK_MAX_BYTES)
            return {"pillar": "family", "cards": balance_cards_from_notes(notes)}
        except Exception:  # the feed must render even if the deck cannot
            return {"pillar": "family", "cards": []}

    def _balance_deck_state(self, d: desk_d.DeskDaemon, client_rev: Optional[str]) -> Dict[str, Any]:
        catalog = self._load_balance_catalog()
        try:
            hidden = d.balance_suppressed_ids()
        except sqlite3.Error:
            hidden = set()
        visible = [c for c in catalog["cards"] if c["id"] not in hidden]
        rev = hashlib.sha256(
            json.dumps([catalog["pillar"], len(catalog["cards"]), visible], sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        if client_rev == rev:
            return {"rev": rev, "unchanged": True}
        return {"pillar": catalog["pillar"], "total": len(catalog["cards"]), "rev": rev, "cards": visible}

    def balance_vote(self, payload: Any) -> Dict[str, Any]:
        """Record the operator's up/down vote on a Balance Deck card. Errors never echo the note."""
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object")
        card_id = payload.get("card_id")
        if not isinstance(card_id, str) or not BALANCE_CARD_ID_RE.fullmatch(card_id):
            raise ValueError("invalid card_id")
        vote = payload.get("vote")
        if vote not in ("up", "down"):
            raise ValueError("invalid vote")
        reason = payload.get("reason", "")
        if reason is None:
            reason = ""
        if not isinstance(reason, str) or reason not in BALANCE_VOTE_REASONS:
            raise ValueError("invalid reason")
        note = payload.get("note", "")
        if note is None:
            note = ""
        if not isinstance(note, str):
            raise ValueError("invalid note")
        raw_note = note
        note = " ".join(BALANCE_NOTE_CONTROL_RE.sub(" ", note).split())
        if len(note) > BALANCE_NOTE_MAX:
            raise ValueError(f"note must be {BALANCE_NOTE_MAX} characters or fewer")
        # Screen both the text as sent and as folded, before any write; record_balance_vote screens again.
        if desk_d.credential_like_with_urls(raw_note) or desk_d.credential_like_with_urls(note):
            raise ValueError(desk_d.BALANCE_NOTE_REFUSED)
        if vote == "up":
            reason, note = "", ""
        with self.lock:
            catalog = self._load_balance_catalog()
            if card_id not in {c["id"] for c in catalog["cards"]}:
                raise ValueError("unknown card_id")
            d = self._open()
            try:
                d.record_balance_vote(card_id=card_id, vote=vote, reason=reason, note=note, pillar=catalog["pillar"])
            finally:
                d.close()
        return {"ok": True, "card_id": card_id, "vote": vote, "suppressed": vote == "down"}

    def _load_feed_items(self) -> List[Dict[str, Any]]:
        """Read and sanitize the local reading stash (fail-closed to [] on any error)."""
        try:
            return balance_deck.read_feed_items(self.feed_items_file)
        except Exception:
            return []

    def _feed_items_state(self, d: desk_d.DeskDaemon) -> List[Dict[str, Any]]:
        items = self._load_feed_items()
        if not items:
            return []
        votes = d.feed_vote_summary()
        mutes = {vote["mute_key"] for vote in votes.values()} - {""}
        out: List[Dict[str, Any]] = []
        for item in items:
            meta = votes.get(item["id"])
            if balance_deck.feed_mute_key(item) in mutes and not (meta and meta["vote"] == "down"):
                continue
            row = dict(item)
            row["seen"] = bool(meta and meta.get("seen"))
            row["vote"] = meta.get("vote") if meta else None
            out.append(row)
        return out

    def set_queue_zero_mix(self, payload: Any) -> Dict[str, Any]:
        """Validate and persist Queue-Zero Mix weights."""
        clean = balance_deck.validate_queue_zero_mix(payload)
        with self.lock:
            d = self._open()
            try:
                saved = d.set_queue_zero_mix(clean)
            finally:
                d.close()
        return {"ok": True, "mix": saved}

    def list_mix_photos(self, d: Optional[desk_d.DeskDaemon] = None) -> List[Dict[str, Any]]:
        """Stored photos newest-first, each flagged hidden when its latest photo vote is a thumbs-down.

        HS630: when the votes cannot be read, every row says hidden=None ("unknown") rather than False, so a
        photo the operator hid never returns to the deck because of a transient read error.
        """
        photos = mix_photos.list_photos(self.db_path.parent)
        if not photos:
            return photos
        if d is None:
            try:
                d = self._open(read_only=True)
            except (OSError, sqlite3.Error):
                hidden = None
            else:
                try:
                    hidden = self._hidden_photo_ids(d)
                finally:
                    d.close()
        else:
            hidden = self._hidden_photo_ids(d)
        return [{**p, "hidden": None if hidden is None else p["id"] in hidden} for p in photos]

    @staticmethod
    def _hidden_photo_ids(d: desk_d.DeskDaemon) -> Optional[Set[str]]:
        """Ids whose latest photo vote is down; None when the votes could not be read."""
        latest: Dict[str, str] = {}
        try:
            for item_id, vote in d.conn.execute(
                "SELECT item_id, vote FROM feed_votes WHERE kind = 'photo' AND vote <> 'seen' ORDER BY id"
            ):
                latest[item_id] = vote
        except sqlite3.Error:
            return None
        return {item_id for item_id, vote in latest.items() if vote == "down"}

    def upload_mix_photo(self, content_type: str, raw_body: bytes) -> Dict[str, Any]:
        raw_img = mix_photos.extract_upload_bytes(content_type, raw_body)
        prepared = mix_photos.prepare_photo_upload(raw_img)
        with self.lock:
            photo, count = mix_photos.commit_prepared_photo(self.db_path.parent, prepared, now_dt=self.now_fn())
        return {"ok": True, "photo": photo, "count": count}

    def read_mix_photo(self, photo_id: str) -> Optional[Tuple[bytes, str]]:
        return mix_photos.read_photo_bytes(self.db_path.parent, photo_id)

    def delete_mix_photo(self, photo_id: str) -> Tuple[bool, int]:
        with self.lock:
            return mix_photos.delete_photo(self.db_path.parent, photo_id)

    def feed_vote(self, payload: Any) -> Dict[str, Any]:
        """Record an operator vote for an item in feed_items.json."""
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object")
        if payload.keys() - {"item_id", "kind", "vote", "note", "reason", "quality_flag"}:
            raise ValueError("unknown feedback field")
        item_id = payload.get("item_id")
        if not isinstance(item_id, str) or not balance_deck.FEED_ITEM_ID_RE.fullmatch(item_id):
            raise ValueError("invalid item_id")
        vote = payload.get("vote")
        if vote not in balance_deck.FEED_VOTE_VALUES:
            raise ValueError("invalid vote")
        raw_note = payload.get("note", "")
        if not isinstance(raw_note, str) or len(raw_note) > balance_deck.FEED_NOTE_MAX:
            raise ValueError("invalid note")
        note = " ".join(BALANCE_NOTE_CONTROL_RE.sub(" ", raw_note).split())
        if desk_d.credential_like_with_urls(raw_note) or desk_d.credential_like_with_urls(note):
            raise ValueError(desk_d.BALANCE_NOTE_REFUSED)
        reason = payload.get("reason", "")
        if "reason" in payload and reason not in balance_deck.FEED_REASONS:
            raise ValueError("invalid reason")
        quality_flag = payload.get("quality_flag", "")
        if "quality_flag" in payload and quality_flag not in balance_deck.FEED_QUALITY_FLAGS:
            raise ValueError("invalid quality_flag")
        if payload.get("kind") == "photo":
            return self._photo_vote(item_id, vote, payload)
        with self.lock:
            items = self._load_feed_items()
            match = next((it for it in items if it["id"] == item_id), None)
            if match is None:
                raise ValueError("unknown item_id")
            kind = str(match["kind"])
            req_kind = payload.get("kind")
            if req_kind is not None and req_kind != kind:
                raise ValueError("kind mismatch")
            mute_key = balance_deck.feed_mute_key(match) if reason == "hide" else ""
            d = self._open()
            try:
                d.record_feed_vote(
                    item_id=item_id, kind=kind, vote=vote, note=note, reason=reason,
                    quality_flag=quality_flag,
                    mute_key=mute_key,
                )
            finally:
                d.close()
        result = {"ok": True, "item_id": item_id, "kind": kind, "vote": vote, "seen": True}
        if mute_key:
            result["muted_item_ids"] = [it["id"] for it in items if balance_deck.feed_mute_key(it) == mute_key]
        return result

    def _photo_vote(self, photo_id: str, vote: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """HS630: a photo takes one thumbs-down ("Don't show this photo again") and its Undo, nothing else."""
        if vote not in ("down", "clear"):
            raise ValueError("invalid vote")
        if any(payload.get(k) for k in ("note", "reason", "quality_flag")):
            raise ValueError("invalid feedback for vote")
        with self.lock:
            if photo_id not in {p["id"] for p in mix_photos.list_photos(self.db_path.parent)}:
                raise ValueError("unknown item_id")
            d = self._open()
            try:
                d.record_feed_vote(item_id=photo_id, kind="photo", vote=vote)
            finally:
                d.close()
        return {"ok": True, "item_id": photo_id, "kind": "photo", "vote": vote, "hidden": vote == "down"}

    def get_state(
        self, *, endpoint: Optional[str] = None, deck_rev: Optional[str] = None, feed_rev: Optional[str] = None,
        with_feed: bool = True,
    ) -> Dict[str, Any]:
        if self.legacy_ledger and legacy_bridge is not None:
            with self.lock:
                d = self._open()
                try:
                    legacy_bridge.sync_from_legacy(d, self.legacy_ledger, self.legacy_recent)
                finally:
                    d.close()
        # WAL snapshot read: no self.lock, no write lock, so a writer can never stall the deck.
        d = self._open(read_only=True)
        try:
            if d.has_due_expiries():
                self._try_expire_due_items()
            raw_open = d.open_items()
            raw_parked = d.parked_action_items()
            raw_snoozed = d.snoozed_items()
            skill_refs = deck_views.load_item_skill_refs(d.conn, [*raw_open, *raw_parked, *raw_snoozed])
            items = [self._attach_thread(d, self._serialize_item(it, skill_ref=skill_refs.get(it["id"]))) for it in raw_open]
            parked_actions = [self._attach_thread(d, self._serialize_item(it, skill_ref=skill_refs.get(it["id"]))) for it in raw_parked]
            snoozed = [self._attach_thread(d, self._serialize_item(it, skill_ref=skill_refs.get(it["id"]))) for it in raw_snoozed]
            recent_rows = d.conn.execute(
                "SELECT code, kind, owner, status, subject, SUBSTR(body, 1, 140) AS summary, reply_text, resolved_at, routine_id FROM items "
                "WHERE status != 'open' ORDER BY id DESC LIMIT 15"
            ).fetchall()
            recent_stats = self._recent_stats(d)
            cutoff = desk_d.iso_utc(d.now_fn() - dt.timedelta(hours=6))
            self._waiting_status.value = None
            waiting_out = deck_views.load_waiting_items(
                d.conn,
                cutoff=cutoff,
                working_starts_provider=self._waiting_meta,
            )
            waiting_meta = self._last_waiting_status()
            pending_in_app = webpush.list_pending_in_app(d.conn, endpoint, _ensure=False) if endpoint else []
            from release_flow import release_update
            # Hash the visible rows so votes and mutes invalidate the revision even without a file edit.
            feed = self._feed_items_state(d)
            rev = hashlib.sha256(json.dumps(feed, sort_keys=True).encode("utf-8")).hexdigest()[:16]
            state = {
                "release_update": release_update(d),
                # D455: the shell on disk now; a page that loaded an older one reloads on its next quiet return.
                "shell_rev": static_assets.shell_rev(base_dir=self.static_dir, shared_dir=self.shared_dir),
                "items": items,
                "parked_actions": parked_actions,
                "snoozed": snoozed,
                "waiting": waiting_out,
                # Freshness of the agent probes behind waiting[]: when fresh is false the client keeps un-probed
                # rows in flight (never demoted to Paused) and asks again soon.
                "waiting_meta": waiting_meta,
                "recent": [deck_views.clean_routine_meta(r_dict, r_dict) for r_dict in (dict(r) for r in recent_rows)],
                "recent_stats": recent_stats,
                "history_range_ends_at": deck_views.local_day_start_iso(d.now_fn(), days_back=-1, tz_name=LOCAL_TZ_NAME),
                "pending_in_app": pending_in_app,
                "summary": d.status_summary(),
                "banner": self.banner,
                "balance_deck": self._balance_deck_state(d, deck_rev),
                "queue_zero_mix": d.get_queue_zero_mix(),
                "feed_rev": rev,
                "feed_items": {"rev": rev, "unchanged": True} if feed_rev == rev or not with_feed else feed,
                "mix_photos": self.list_mix_photos(d),
                "config": self.get_client_config(),
                "appearance": self._read_appearance_from_conn(d.conn),
                "catchup_cooldowns": d.workspace_catchup_cooldowns(),
            }
        finally:
            d.close()
        if self.demo_mode:
            demo_snap = self._demo_system_status()
            state["pulse"] = demo_snap["pulse"]
            alerts = (demo_snap.get("incident_watch") or {}).get("active_alerts")
            state["active_alerts"] = list(alerts) if isinstance(alerts, list) else []
        else:
            # Check _closed and admit/register any Pulse refresh atomically with DeckApp.close().
            with self._bg_lock:
                if self._closed:
                    state["pulse"] = []
                else:
                    probe = self.transport is None and not self.dry_run_deliveries
                    state["pulse"] = system_status.get_cached_pulse(self.db_path, probe_agents=probe)
                    # Incident Watch's active alerts from the same cached System snapshot: no extra I/O.
                    alerts = system_status.get_cached_active_alerts(self.db_path, probe_agents=probe)
                    if alerts is not None:
                        state["active_alerts"] = alerts
        return state

    def report_presence(self, endpoint: str, visible: bool) -> Dict[str, Any]:
        """Visibility changes write through at once; repeat visible heartbeats coalesce in memory.

        Presence and acks touch no card state, so they skip self.lock and use synchronous=NORMAL.
        """
        ep = str(endpoint or "").strip()
        if not ep:
            raise ValueError("endpoint required")
        vis = bool(visible)
        now = time.time()
        with self._presence_lock:
            known = self._presence_db.get(ep)
            coalesce = vis and known is not None and known[0] and (now - known[1]) <= PRESENCE_COALESCE_MAX_AGE_SEC
            if coalesce:
                self._presence_pending[ep] = now
        if coalesce:
            self._ensure_presence_flusher()
            ok = True
        else:
            d = self._open(synchronous="NORMAL")
            try:
                ok = webpush.update_presence(d.conn, ep, visible=vis, now_ts=now, _ensure=False)
            finally:
                d.close()
            with self._presence_lock:
                if ok:
                    self._presence_db[ep] = (vis, now)
                    if self._presence_pending.get(ep, now) <= now:
                        self._presence_pending.pop(ep, None)
                else:
                    self._presence_db.pop(ep, None)
                    self._presence_pending.pop(ep, None)
        pending: List[Dict[str, Any]] = []
        if ok and vis:
            d = self._open(read_only=True)
            try:
                pending = webpush.list_pending_in_app(d.conn, ep, _ensure=False)
            finally:
                d.close()
        return {"ok": ok, "pending_in_app": pending}

    def _ensure_presence_flusher(self) -> None:
        with self._presence_lock:
            if self._presence_flusher is not None or self._presence_stop.is_set():
                return
            t = threading.Thread(target=self._presence_flush_loop, name="steer-presence-flush", daemon=True)
            t.start()
            self._presence_flusher = t

    def _presence_flush_loop(self) -> None:
        while not self._presence_stop.wait(PRESENCE_FLUSH_SEC):
            try:
                self.flush_presence()
            except Exception as exc:  # keep pending beats; the next tick retries
                print(f"desk-deck: presence flush failed: {type(exc).__name__}", file=sys.stderr, flush=True)

    def flush_presence(self) -> int:
        """Write coalesced heartbeats to SQLite in one transaction; returns rows written."""
        with self._presence_lock:
            beats = dict(self._presence_pending)
        if not beats:
            return 0
        d = self._open(synchronous="NORMAL")
        try:
            written = webpush.flush_presence_heartbeats(d.conn, beats)
        finally:
            d.close()
        with self._presence_lock:
            for ep, ts in beats.items():
                if self._presence_pending.get(ep) == ts:
                    del self._presence_pending[ep]
                known = self._presence_db.get(ep)
                if known is not None and known[1] < ts:
                    self._presence_db[ep] = (True, ts)
        return written

    def ack_in_app(self, endpoint: str, event_keys: List[str]) -> Dict[str, Any]:
        ep = str(endpoint or "").strip()
        clean_keys = [str(k or "").strip() for k in (event_keys or []) if str(k or "").strip()]
        if not ep:
            raise ValueError("endpoint required")
        if not clean_keys:
            raise ValueError("exact event_keys required")
        d = self._open(synchronous="NORMAL")
        try:
            acked = webpush.ack_in_app(d.conn, ep, clean_keys, _ensure=False)
            return {"ok": True, "acked": acked}
        finally:
            d.close()

    def dismiss_release(self, tag: str) -> Dict[str, Any]:
        from release_flow import dismiss_release
        with self.lock:
            d = self._open()
            try:
                return dismiss_release(d, tag)
            finally:
                d.close()

    def dismiss_waiting(self, code: str) -> Dict[str, Any]:
        with self.lock:
            d = self._open()
            try:
                # One live workspace's row, checked inside the write transaction: never a missing code, a shared
                # code or a retired workspace's card.
                return d.dismiss_waiting_item(code)
            finally:
                d.close()

    # ---- Stuck deliveries (Live > Needs you): Retry / Dismiss / Undo, then drain off-thread

    def _delivery_op(self, fn: Callable[[desk_d.DeskDaemon], Dict[str, Any]], *, drain: bool = False) -> Dict[str, Any]:
        with self.lock:
            d = self._open()
            try:
                res = fn(d)
            finally:
                d.close()
        if drain and res.get("ok") and not self.dry_run_deliveries:
            t = threading.Timer(0.2, self._background_drain_nudges)
            t.daemon = True
            t.start()
        return res

    def retry_delivery(self, delivery_id: int) -> Dict[str, Any]:
        return self._delivery_op(lambda d: d.retry_delivery(delivery_id), drain=True)

    def retry_all_deliveries(self, delivery_ids: Optional[List[int]] = None) -> Dict[str, Any]:
        return self._delivery_op(lambda d: d.retry_all_deliveries(delivery_ids), drain=True)

    def dismiss_delivery(self, delivery_id: int) -> Dict[str, Any]:
        return self._delivery_op(lambda d: d.dismiss_delivery(delivery_id))

    def dismiss_all_deliveries(self) -> Dict[str, Any]:
        return self._delivery_op(lambda d: d.dismiss_all_deliveries())

    def undismiss_deliveries(self, delivery_ids: Optional[List[int]], undo_token: str) -> Dict[str, Any]:
        return self._delivery_op(lambda d: d.undismiss_deliveries(delivery_ids, undo_token))

    def _background_drain_nudges(self) -> None:
        with self.lock:
            if self._closed or self.dry_run_deliveries:
                return
            d = self._open()
            try:
                d.drain_deliveries()
            finally:
                d.close()

    def nudge_waiting(self, code: str, *, delay_seconds: int = 5) -> Dict[str, Any]:
        delay = max(0, min(30, int(delay_seconds or 0)))
        with self.lock:
            d = self._open()
            try:
                res = d.nudge_waiting_item(code, delay_seconds=delay)
                if delay == 0 and not res.get("coalesced") and not self.dry_run_deliveries:
                    res["drain"] = d.drain_deliveries()
            finally:
                d.close()
        if delay > 0 and not res.get("coalesced") and not self.dry_run_deliveries:
            t = threading.Timer(delay + 0.5, self._background_drain_nudges)
            t.daemon = True
            t.start()
        return res

    def request_workspace_catchup(self, owner: str) -> Dict[str, Any]:
        """1-tap Catch me up: one rate-limited status-rollup prompt to a workspace's orchestrator."""
        own = desk_d.live_owner(owner)
        if own is None:
            raise ValueError(f"unknown workspace: {owner!r}")
        catchup_skill = self._resolve_catchup_skill(own)
        with self.lock:
            d = self._open()
            try:
                cutoff = desk_d.iso_utc(d.now_fn() - dt.timedelta(hours=6))
                waiting = deck_views.load_waiting_items(
                    d.conn, cutoff=cutoff, working_starts_provider=self._waiting_meta,
                )
                waiting_codes = [str(w.get("code") or "") for w in waiting if str(w.get("owner") or "") == own]
                res = d.request_workspace_catchup(
                    own,
                    waiting_codes=waiting_codes,
                    catchup_skill=catchup_skill,
                )
            finally:
                d.close()
        if res.get("ok") and not self.dry_run_deliveries:
            t = threading.Timer(0.5, self._background_drain_nudges)
            t.daemon = True
            t.start()
        return res

    def fix_resend(self, code: str, note: str = "") -> Dict[str, Any]:
        """Flag an agent card back to its team and platform tools, then drain both deliveries off-thread."""
        with self.lock:
            d = self._open()
            try:
                res = d.flag_fix_resend(code, note)
            finally:
                d.close()
        if not res.get("already_flagged") and not self.dry_run_deliveries:
            t = threading.Timer(0.5, self._background_drain_nudges)
            t.daemon = True
            t.start()
        return res

    def request_sentry_closeout(self, code: str, *, closeout_kind: str = "fix_deployed",
                                expected_owner: Optional[str] = None) -> Dict[str, Any]:
        """Record an operator-originated Sentry closeout intent and wake the Alert card's verified target_agent.
        ``expected_owner``: the workspace of the alert that was tapped; the card must be exactly that workspace's."""
        with self.lock:
            d = self._open()
            try:
                res = d.request_sentry_closeout(
                    code,
                    expected_owner=expected_owner,
                    incident_watch_db=self.incident_watch_db,
                    closeout_db=self.closeout_db,
                    closeout_kind=closeout_kind,
                )
            finally:
                d.close()
        if not res.get("coalesced") and not self.dry_run_deliveries:
            t = threading.Timer(0.5, self._background_drain_nudges)
            t.daemon = True
            t.start()
        return res

    def get_system_status(self, force: bool = False) -> Dict[str, Any]:
        return system_status.collect_snapshot(
            db_path=self.db_path,
            force=force,
            probe_agents=self.transport is None and not self.dry_run_deliveries,
        )

    def park_action(self, code: str, *, parked: bool) -> Dict[str, Any]:
        with self.lock:
            d = self._open()
            try:
                return d.park_action_item(code, parked=parked)
            finally:
                d.close()

    def snooze(
        self,
        code: str,
        preset: str = "",
        until: str = "",
        *,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        idemp_key = desk_d.validate_idempotency_key(idempotency_key)
        idemp_hash = (
            desk_d.compute_idempotency_request_hash(
                "/api/snooze",
                {"code": str(code or "").strip().upper(), "preset": str(preset or "").strip().lower(), "until": str(until or "").strip()},
            )
            if idemp_key
            else None
        )
        if until:
            until_iso = until
        else:
            now_local = dt.datetime.now().astimezone()
            if preset == "1h":
                target = now_local + dt.timedelta(hours=1)
            elif preset == "3h":
                target = now_local + dt.timedelta(hours=3)
            elif preset == "tonight":
                cand = now_local.replace(hour=19, minute=0, second=0, microsecond=0)
                target = cand if cand > now_local + dt.timedelta(minutes=30) else (now_local + dt.timedelta(hours=3))
            elif preset == "tomorrow":
                target = (now_local + dt.timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
            elif preset == "2d":
                target = (now_local + dt.timedelta(days=2)).replace(hour=8, minute=0, second=0, microsecond=0)
            elif preset == "next_week":
                days_ahead = (7 - now_local.weekday()) % 7 or 7
                target = (now_local + dt.timedelta(days=days_ahead)).replace(hour=8, minute=0, second=0, microsecond=0)
            else:
                raise ValueError(f"unknown snooze preset: {preset!r}")
            until_iso = desk_d.iso_utc(target.astimezone(dt.timezone.utc))
        with self.lock:
            d = self._open()
            try:
                return d.snooze_item(code, until_iso, idempotency_key=idemp_key, idempotency_hash=idemp_hash)
            finally:
                d.close()

    def unsnooze(
        self,
        code: str,
        *,
        expected_snoozed_until: Optional[str] = None,
        expected_snooze_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock:
            d = self._open()
            try:
                return d.unsnooze_item(
                    code,
                    expected_snoozed_until=expected_snoozed_until,
                    expected_snooze_token=expected_snooze_token,
                )
            finally:
                d.close()

    def _background_finalize_decision(
        self,
        code: str,
        decision_id: str,
        reply: str,
        created_at: str,
    ) -> None:
        drained_any = False
        with self.lock:
            d = self._open()
            try:
                # Bound to the decision itself, so the row is the one that was decided whatever else shares its code.
                row = d.conn.execute(
                    "SELECT id, status, decision_id FROM items WHERE UPPER(code) = UPPER(?) AND decision_id = ?",
                    (code, decision_id),
                ).fetchone()
                if not row or row["status"] == "open" or row["decision_id"] != decision_id:
                    return  # Undone or superseded by a newer decision before delivery window elapsed!
                if not self.dry_run_deliveries:
                    drain_res = d.drain_deliveries()
                    drained_any = bool(drain_res.get("delivered"))
                    d.recover_abandoned_attachment_claims()
                    if self.legacy_ledger and legacy_bridge is not None:
                        rcpt = d.has_delivered_receipt(code, decision_id)
                        if rcpt is not None:
                            legacy_bridge.close_in_legacy(
                                code,
                                reply,
                                self.legacy_ledger,
                                decision_id=decision_id,
                                expected_asked_at=created_at or None,
                                delivery_receipt_id=rcpt.get("delivery_id"),
                                delivered_at=rcpt.get("delivered_at"),
                            )
            finally:
                d.close()
        if drained_any:
            self._refresh_business_snapshots()
        if not self.dry_run_deliveries and self.file_sender is not None:
            for _ in range(10):
                with self.lock:
                    d = self._open()
                    try:
                        claimed = d.claim_next_due_attachment_delivery()
                    finally:
                        d.close()
                if claimed is None:
                    break
                self._dispatch_claimed_attachment(claimed)

    def decide(
        self,
        code: str,
        decision: str,
        note: str = "",
        delay_seconds: int = 0,
        attachments: Optional[List[Dict[str, Any]]] = None,
        links: Optional[List[str]] = None,
        expected_revision: Optional[int] = None,
        require_revision_for_living: bool = False,
        idempotency_key: Optional[str] = None,
        intent: Optional[str] = None,
        target_provider: Optional[str] = None,
    ) -> Dict[str, Any]:
        idemp_key = desk_d.validate_idempotency_key(idempotency_key)
        clean_intent = desk_d.validate_decision_intent(intent)
        clean_target = desk_d.validate_target_provider(target_provider)
        delay = max(0, min(30, int(delay_seconds or 0)))
        if expected_revision is not None:
            if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
                raise ValueError("expected_revision must be a positive integer")
        if attachments and str(decision or "").strip().lower() != "steer":
            raise ValueError("attachments are only supported on steer replies")
        link_urls = desk_d.validate_attached_links(links)
        if link_urls and str(decision or "").strip().lower() != "steer":
            raise ValueError("links are only supported on steer replies")
        # 1. Decode & validate attachments in memory BEFORE writing anything to disk or mutating SQLite
        decoded_files, inline_notes, full_text_blobs = self._decode_dump_attachments(attachments or [])
        raw_note = str(note or "").strip()
        full_note = raw_note
        if (decoded_files or link_urls) and not full_note:
            full_note = self._attachment_summary(decoded_files, link_urls)
        if inline_notes:
            full_note = (full_note + "\n\n" + "\n\n".join(inline_notes)).strip()
        if decoded_files:
            names = ", ".join(f["name"] for f in decoded_files)
            full_note = f"{full_note}\n\n[Attached files: {names}]"
        # 2. Screen steer text AND full untruncated attached text blobs BEFORE persisting uploads to disk
        if decoded_files or raw_note or link_urls:
            cred_hit = (
                desk_d.credential_like_with_urls(raw_note)
                or desk_d.credential_like_with_urls(full_note)
                or desk_d.credential_like("\n".join(link_urls))
                or next((desk_d.credential_like_with_urls(b) for b in full_text_blobs if desk_d.credential_like_with_urls(b)), None)
                or next((desk_d.credential_like(n) for n in inline_notes if desk_d.credential_like(n)), None)
            )
            if cred_hit:
                raise ValueError("steer reply or attachment contains credential-like material")

        if idemp_key:
            idemp_payload: Dict[str, Any] = {
                "code": str(code or "").strip().upper(),
                "decision": str(decision or "").strip().lower(),
                "note": raw_note,
                "expected_revision": expected_revision,
                "links": link_urls,
                "attachments": [[f["name"], f["sha256"]] for f in decoded_files],
            }
            if clean_intent:
                idemp_payload["intent"] = clean_intent
            if clean_target:
                idemp_payload["target_provider"] = clean_target
            idemp_hash = desk_d.compute_idempotency_request_hash("/api/decide", idemp_payload)
        else:
            idemp_hash = None
        # A review tap's workspace playbook is resolved here from the card's own owner: never from the request.
        hook_skill = self._resolve_review_hook_skill(code, clean_intent)

        created_at = ""
        saved_files: List[Dict[str, Any]] = []
        att_to_send: List[Dict[str, Any]] = []
        att_receipts: List[Dict[str, Any]] = []
        replayed = False
        local_block_chars = self._local_files_block_chars(decoded_files) if decoded_files else 0
        with self.lock:
            d = self._open()
            try:
                # 3. Verify open state AND expected_revision inside BEGIN IMMEDIATE BEFORE staging any
                # attachment files to disk or writing the decision (eliminates TOCTOU stale-tab races).
                res = d.decide_item(
                    code,
                    decision,
                    full_note,
                    delay_seconds=delay,
                    enqueue_business_attachments=(not self.dry_run_deliveries and self.file_sender is not None),
                    links=link_urls,
                    expected_revision=expected_revision,
                    require_revision_for_living=require_revision_for_living,
                    stage_attachments_fn=(
                        (lambda: self._persist_dump_attachments(decoded_files)) if decoded_files else None
                    ),
                    cleanup_attachments_fn=self._cleanup_staged_files,
                    local_files_block_chars=local_block_chars,
                    idempotency_key=idemp_key,
                    idempotency_hash=idemp_hash,
                    intent=clean_intent,
                    target_provider=clean_target,
                    hook_skill=hook_skill,
                )
                replayed = bool(res.pop("_idempotent_replay", False))
                if replayed:
                    return res
                created_at = str(res.pop("created_at", "") or "")
                saved_files = res.pop("staged_attachments", [])
                dec_id = res.get("decision_id") or ""
                tracked = res.pop("tracked_attachments", [])
                if saved_files:
                    res["attachments"] = [f["name"] for f in saved_files]
                for tr in tracked:
                    if not tr.get("already_tracked") and tr.get("status") == "queued":
                        if delay > 0:
                            att_receipts.append({"id": tr["id"], "name": tr["file_name"], "status": "queued"})
                        else:
                            att_to_send.append(tr)
                    else:
                        att_receipts.append({
                            "id": tr["id"],
                            "name": tr["file_name"],
                            "status": tr["status"],
                            "stored_ok": bool(tr["stored_ok"]),
                            "notified_ok": bool(tr["notified_ok"]),
                            "duplicate": True,
                            "gate_file_id": tr.get("gate_file_id"),
                        })
                if delay == 0 and not self.dry_run_deliveries:
                    res["drain"] = d.drain_deliveries()
                    if self.legacy_ledger and legacy_bridge is None:
                        res["legacy_closed"] = False  # Retired bridge absent: nothing to close, delivery stands.
                    elif self.legacy_ledger:
                        rcpt = d.has_delivered_receipt(res["code"], dec_id)
                        if rcpt is not None:
                            res["legacy_closed"] = legacy_bridge.close_in_legacy(
                                res["code"],
                                res["reply"],
                                self.legacy_ledger,
                                decision_id=dec_id,
                                expected_asked_at=created_at or None,
                                delivery_receipt_id=rcpt.get("delivery_id"),
                                delivered_at=rcpt.get("delivered_at"),
                            )
                        else:
                            res["legacy_closed"] = False
            finally:
                d.close()
        if delay == 0 and isinstance(res.get("drain"), dict) and res["drain"].get("delivered"):
            self._refresh_business_snapshots()
        if delay == 0:
            for att_row in att_to_send:
                if self.file_sender is self._send_attachments_to_business:
                    threading.Thread(
                        target=self._run_claimed_attachment_send,
                        args=(att_row,),
                        daemon=True,
                        name="steer-send-file",
                    ).start()
                    att_receipts.append({"id": att_row["id"], "name": att_row["file_name"], "status": "queued"})
                elif self.file_sender is not None:
                    att_receipts.append(self._run_claimed_attachment_send(att_row))
        elif not self.dry_run_deliveries:
            t = threading.Timer(
                delay + 0.5,
                self._background_finalize_decision,
                args=(res["code"], res.get("decision_id") or "", res["reply"], created_at),
            )
            t.daemon = True
            t.start()
        if att_receipts:
            res["attachment_deliveries"] = att_receipts
        return res

    def undo(self, code: str, decision_id: Optional[str] = None) -> Dict[str, Any]:
        with self.lock:
            d = self._open()
            try:
                return d.undo_decision(code, decision_id=decision_id)
            finally:
                d.close()

    _resolve_explicit_attachment_owner = staticmethod(deck_attachments.resolve_explicit_attachment_owner)
    _attachment_summary = staticmethod(deck_attachments.attachment_summary)
    _decode_dump_attachments = staticmethod(deck_attachments.decode_dump_attachments)
    _local_files_block = staticmethod(deck_attachments.local_files_block)

    def _cleanup_staged_files(self, saved_files: List[Dict[str, Any]]) -> None:
        deck_attachments.cleanup_staged_files(self.db_path, saved_files)

    def _local_files_block_chars(self, decoded: List[Dict[str, Any]]) -> int:
        return deck_attachments.local_files_block_chars(self.db_path, decoded)

    def _persist_dump_attachments(self, decoded: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return deck_attachments.persist_dump_attachments(self.db_path, decoded)

    _send_attachments_to_business = staticmethod(desk_d.send_attachments_to_business)

    def _dispatch_claimed_attachment(self, claimed: Dict[str, Any]) -> Dict[str, Any]:
        """Invoke file_sender outside self.lock for an already-claimed attachment row and record durable outcome."""
        file_entry = {
            "path": claimed["file_path"],
            "name": claimed["file_name"],
            "size": claimed["file_size"],
            "sha256": claimed["file_sha256"],
        }
        try:
            res = self.file_sender(claimed["owner"], claimed["target_agent"], [file_entry])
            outcome = desk_d.parse_attachment_sender_outcome(res)
        except Exception as exc:
            outcome = {
                "status": "uncertain",
                "stored_ok": False,
                "notified_ok": False,
                "duplicate": False,
                "gate_file_id": None,
                "error": str(exc)[:200],
            }
        with self.lock:
            d = self._open()
            try:
                d.record_attachment_result(
                    int(claimed["id"]),
                    status=outcome["status"],
                    stored_ok=outcome["stored_ok"],
                    notified_ok=outcome["notified_ok"],
                    duplicate=outcome["duplicate"],
                    gate_file_id=outcome["gate_file_id"],
                    error=outcome["error"],
                )
            finally:
                d.close()
        return {
            "id": claimed["id"],
            "name": claimed["file_name"],
            "status": outcome["status"],
            "stored_ok": outcome["stored_ok"],
            "notified_ok": outcome["notified_ok"],
            "duplicate": outcome["duplicate"],
            "gate_file_id": outcome["gate_file_id"],
        }

    def _run_claimed_attachment_send(self, att_row: Dict[str, Any]) -> Dict[str, Any]:
        """Claim a queued attachment delivery, invoke file_sender once, and record durable outcome."""
        with self.lock:
            d = self._open()
            try:
                claimed = d.claim_attachment_delivery(int(att_row["id"]))
            finally:
                d.close()
        if claimed is None:
            return {"id": att_row["id"], "status": att_row.get("status"), "skipped": True}
        return self._dispatch_claimed_attachment(claimed)

    def _background_finalize_dump(self, dump_codes: List[str]) -> None:
        codes = [str(c).strip() for c in (dump_codes or []) if str(c).strip()]
        if not codes:
            return
        drained_any = False
        with self.lock:
            d = self._open()
            try:
                ph = ",".join("?" for _ in codes)
                alive = d.conn.execute(
                    f"SELECT 1 FROM items WHERE UPPER(code) IN ({ph}) AND kind = 'dump' LIMIT 1",
                    [c.upper() for c in codes],
                ).fetchone()
                if alive is None:
                    return  # Undone before delivery window elapsed!
                if not self.dry_run_deliveries:
                    drain_res = d.drain_deliveries()
                    drained_any = bool(drain_res.get("delivered"))
                    d.recover_abandoned_attachment_claims()
            finally:
                d.close()
        if drained_any:
            self._refresh_business_snapshots()
        if not self.dry_run_deliveries and self.file_sender is not None:
            for _ in range(10):
                with self.lock:
                    d = self._open()
                    try:
                        claimed = d.claim_next_due_attachment_delivery()
                    finally:
                        d.close()
                if claimed is None:
                    break
                self._dispatch_claimed_attachment(claimed)

    def undo_dump(self, codes_or_ids: List[Any], *, undo_token: Optional[str] = None) -> Dict[str, Any]:
        with self.lock:
            d = self._open()
            try:
                return d.undo_dumps(codes_or_ids, undo_token=undo_token)
            finally:
                d.close()

    def submit_dump(
        self,
        text: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
        *,
        owner: Optional[str] = None,
        parent_code: Optional[str] = None,
        links: Optional[List[str]] = None,
        delay_seconds: int = 0,
        idempotency_key: Optional[str] = None,
        context_ref: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        idemp_key = desk_d.validate_idempotency_key(idempotency_key)
        if owner is not None and (not isinstance(owner, str) or not owner):
            raise ValueError("invalid owner")  # a selector that is not a workspace id is refused, never an omission
        # A context ref is re-validated here (kind allowlist + strict id); the server writes its "Re:" line itself.
        clean_ref = desk_d.validate_context_ref(context_ref)
        if clean_ref and parent_code is not None:
            raise ValueError("context_ref cannot be combined with parent_code")
        delay = max(0, min(30, int(delay_seconds or 0)))
        # 1. Decode attachments in memory FIRST (zero disk writes before screening & recipient binding!)
        decoded_files, inline_notes, full_text_blobs = self._decode_dump_attachments(attachments or [])
        link_urls = desk_d.validate_attached_links(links)
        raw_text = text.strip()
        idemp_hash = (
            desk_d.compute_idempotency_request_hash(
                "/api/dump",
                {
                    "text": raw_text,
                    "owner": owner or "",  # exactly as sent: 'Ops' and 'ops' are two requests, never one replay
                    "parent_code": str(parent_code or "").strip().upper(),
                    "links": link_urls,
                    "attachments": [[f["name"], f["sha256"]] for f in decoded_files],
                    # Only when present, so a dump without a ref keeps the hash older clients recorded.
                    **({"context_ref": clean_ref} if clean_ref else {}),
                },
            )
            if idemp_key
            else None
        )
        if idemp_key:
            with self.lock:
                d_chk = self._open()
                try:
                    cached_dump = d_chk.lookup_idempotency("/api/dump", idemp_key, idemp_hash)
                    if cached_dump is not None:
                        return d_chk.dump_replay_response(cached_dump[1])
                finally:
                    d_chk.close()
        prefix_owner = self._resolve_explicit_attachment_owner(raw_text)
        effective_transport: Optional[Any] = None
        if parent_code is not None:
            with self.lock:
                d = self._open()
                try:
                    parent = d.resolve_dump_parent(parent_code, owner, text=raw_text)
                    effective_transport = d.transport
                finally:
                    d.close()
            explicit_owner = parent["owner"]
            parent_code = parent["code"].upper()
            if (
                decoded_files
                and self._routes_local(explicit_owner, transport=effective_transport)
                and isinstance(effective_transport, desk_d.HCTransport)
            ):
                effective_transport.validate_local_upload_target(parent["target_agent"])
        elif owner is not None:
            explicit_owner = self._resolve_explicit_attachment_owner(raw_text, explicit_owner=owner)
            if explicit_owner is None:
                raise ValueError(f"unknown owner: {owner!r}")
            # Reject disagreement between explicit owner selector and text prefix BEFORE routing or inlining!
            if prefix_owner is not None and prefix_owner != explicit_owner:
                raise ValueError(
                    f"owner selector ({explicit_owner}) disagrees with text prefix ({prefix_owner}); clarify recipient first"
                )
            if prefix_owner is None:
                raw_text = f"{explicit_owner}: {raw_text}" if raw_text else f"{explicit_owner}:"
        else:
            explicit_owner = prefix_owner
        if clean_ref and explicit_owner is None:
            raise ValueError("context_ref needs one explicit team (owner selector or 'team: ...' prefix)")

        # 2. Build full text and screen BOTH raw text and full untruncated text files BEFORE writing uploads to disk
        full_text = raw_text
        has_attached = bool(decoded_files or link_urls)
        if has_attached and not full_text and parent_code is not None:
            full_text = self._attachment_summary(decoded_files, link_urls)
        elif has_attached and parent_code is None and (not full_text or full_text.rstrip().endswith(":")):
            prefix = f"{explicit_owner}: " if explicit_owner and not full_text.lower().startswith(f"{explicit_owner}:") else (f"{full_text} " if full_text else "")
            full_text = (prefix + self._attachment_summary(decoded_files, link_urls)).strip()
        if inline_notes:
            full_text = (full_text + "\n\n" + "\n\n".join(inline_notes)).strip()
        if decoded_files:
            names = ", ".join(f["name"] for f in decoded_files)
            full_text = f"{full_text}\n\n[Attached files: {names}]"

        cred_hit = (
            desk_d.credential_like_with_urls(full_text)
            or desk_d.credential_like("\n".join(link_urls))
            or next((desk_d.credential_like_with_urls(b) for b in full_text_blobs if desk_d.credential_like_with_urls(b)), None)
            or next((desk_d.credential_like(n) for n in inline_notes if desk_d.credential_like(n)), None)
        )
        if cred_hit:
            # Zero upload files written to disk; atomically record redacted credential_hold + idempotency
            with self.lock:
                d = self._open()
                try:
                    res_held = d.submit_pwa_dump(
                        text="",
                        sender=desk_d.DEFAULT_PWA_SENDER,
                        force_credential_reason=cred_hit,
                        idempotency_key=idemp_key,
                        idempotency_hash=idemp_hash,
                    )
                    res_held.pop("_idempotent_replay", None)
                    return res_held
                finally:
                    d.close()

        # 3. Require explicit operator-confirmed single recipient owner when attachments are present
        if (decoded_files or link_urls) and explicit_owner is None:
            raise ValueError(f"attachments require a single explicit confirmed owner (e.g. '{desk_d._SAMPLE_OWNER}: ...' or owner selector)")

        # 4. The combined links + local-file suffix must fit one gate prompt; check before staging uploads
        local_files_tail = (
            bool(explicit_owner)
            and self._routes_local(explicit_owner, transport=effective_transport)
            and bool(decoded_files)
        )
        if local_files_tail:
            desk_d.check_prompt_suffix_budget(link_urls, self._local_files_block_chars(decoded_files))

        # 5. Classify an unaddressed dump BEFORE self.lock: the router may take up to 30 s.
        precomputed_routes = None
        if desk_d.dump_needs_brain_router(full_text, parent_code=parent_code):
            precomputed_routes = desk_d.run_brain_dump_router(
                self.brain_dump_router or desk_d.default_cli_brain_dump_router, full_text
            )

        # 6. Atomically persist inbound + dump items + queued text & attachment legs + client_idempotency
        #    in ONE BEGIN IMMEDIATE transaction BEFORE any drain or background dispatch!
        att_to_send: List[Dict[str, Any]] = []
        att_receipts: List[Dict[str, Any]] = []
        with self.lock:
            d = self._open()
            try:
                res = d.submit_pwa_dump(
                    text=full_text,
                    precomputed_routes=precomputed_routes,
                    sender=desk_d.DEFAULT_PWA_SENDER,
                    parent_code=parent_code,
                    owner=explicit_owner,
                    links=link_urls,
                    prompt_tail_fn=(self._local_files_block if local_files_tail else None),
                    delay_seconds=delay,
                    idempotency_key=idemp_key,
                    idempotency_hash=idemp_hash,
                    stage_attachments_fn=(
                        (lambda: self._persist_dump_attachments(decoded_files)) if decoded_files else None
                    ),
                    cleanup_attachments_fn=self._cleanup_staged_files,
                    enqueue_business_attachments=(not self.dry_run_deliveries and self.file_sender is not None),
                    context_ref=clean_ref,
                )
                if res.pop("_idempotent_replay", False):
                    return res
                tracked = res.pop("_tracked_attachments", [])
                for tr in tracked:
                    if not tr.get("already_tracked") and tr.get("status") == "queued":
                        if delay > 0:
                            att_receipts.append({"id": tr["id"], "name": tr["file_name"], "status": "queued"})
                        else:
                            att_to_send.append(tr)
                    else:
                        att_receipts.append({
                            "id": tr["id"],
                            "name": tr["file_name"],
                            "status": tr["status"],
                            "stored_ok": bool(tr["stored_ok"]),
                            "notified_ok": bool(tr["notified_ok"]),
                            "duplicate": True,
                            "gate_file_id": tr.get("gate_file_id"),
                        })
                if delay == 0 and not self.dry_run_deliveries:
                    res["drain"] = d.drain_deliveries()
            finally:
                d.close()
        if delay == 0 and isinstance(res.get("drain"), dict) and res["drain"].get("delivered"):
            self._refresh_business_snapshots()

        if delay == 0:
            for att_row in att_to_send:
                if self.file_sender is self._send_attachments_to_business:
                    threading.Thread(
                        target=self._run_claimed_attachment_send,
                        args=(att_row,),
                        daemon=True,
                        name="steer-send-file",
                    ).start()
                    att_receipts.append({"id": att_row["id"], "name": att_row["file_name"], "status": "queued"})
                elif self.file_sender is not None:
                    att_receipts.append(self._run_claimed_attachment_send(att_row))
        elif not self.dry_run_deliveries:
            dump_codes = [
                str(c) for c in (res.get("undo_codes") or []) if str(c).strip()
            ] or [
                str(r["code"]) for r in (res.get("routes") or [])
                if isinstance(r, dict) and r.get("action") == "route" and r.get("code")
            ]
            if dump_codes:
                t = threading.Timer(delay + 0.5, self._background_finalize_dump, args=(dump_codes,))
                t.daemon = True
                t.start()
        if att_receipts:
            res["attachment_deliveries"] = att_receipts
        return res

    def media_file(self, item_id: int, index: int = 0) -> Optional[Path]:
        d = self._open(read_only=True)
        try:
            row = d.conn.execute(
                "SELECT media_path, media_paths_json FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            if not row:
                return None
            slots = deck_views.item_media_slots(dict(row))
            if 0 <= index < len(slots):
                return slots[index]
            return None
        finally:
            d.close()


CLIENT_GONE_ERRORS = (BrokenPipeError, ConnectionResetError)


def log_client_disconnect(command: Any, raw_path: Any, exc: BaseException) -> None:
    """One concise journal line when a phone drops the connection mid-response (never a traceback, never a query)."""
    path = desk_d.CONTROL_CHAR_RE.sub("", urlparse(str(raw_path or "")).path)[:120] or "-"
    method = re.sub(r"[^A-Z]", "", str(command or ""))[:8] or "-"
    sys.stderr.write(f"deck: client disconnected ({type(exc).__name__}) during {method} {path}\n")


def make_handler(app: DeckApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # quiet logs
            pass

        def handle_one_request(self) -> None:
            # Safety net for writers that bypass _send (static assets, media): a vanished client is one log line.
            try:
                super().handle_one_request()
            except CLIENT_GONE_ERRORS as exc:
                self.close_connection = True
                log_client_disconnect(getattr(self, "command", None), getattr(self, "path", None), exc)

        def _cookie_header(self, token: str) -> str:
            return f"desk_token={token}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=2592000"

        def _has_bearer_auth(self) -> bool:
            if app.demo_mode:
                return False
            hdr = self.headers.get("Authorization", "")
            return bool(hdr.startswith("Bearer ") and secrets.compare_digest(hdr[7:].strip(), app.token))

        def _has_valid_cookie(self) -> bool:
            if app.demo_mode:
                return False
            raw_cookie = self.headers.get("Cookie", "")
            if not raw_cookie:
                return False
            c = http.cookies.SimpleCookie()
            try:
                c.load(raw_cookie)
            except http.cookies.CookieError:
                return False
            m = c.get("desk_token")
            return bool(m and secrets.compare_digest(m.value, app.token))

        def _delivery_route(self, rest: str, payload: Any) -> Dict[str, Any]:
            """POST /api/deliveries/{retry-all,dismiss-all,undismiss-all} and /api/deliveries/<id>/{retry,dismiss,undismiss}."""
            if not isinstance(payload, dict):
                raise ValueError("expected a JSON object")
            raw_ids = payload.get("ids")
            # retry-all: a supplied ids is an exact list, never an omission (null is refused, not read as "every row").
            if (rest == "retry-all" and "ids" in payload) or (rest == "undismiss-all" and raw_ids is not None):
                if not isinstance(raw_ids, list) or not raw_ids or not all(
                    isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in raw_ids
                ):
                    raise ValueError("ids must be a non-empty list of positive integers")
            if rest == "retry-all":
                # D496: the PWA sends the ids that were on screen at the tap; no ids keeps "every stuck row".
                return app.retry_all_deliveries(raw_ids)
            if rest == "dismiss-all":
                return app.dismiss_all_deliveries()
            if rest == "undismiss-all":
                return app.undismiss_deliveries(raw_ids, payload.get("undo_token"))
            parts = rest.split("/")
            if len(parts) != 2 or not DELIVERY_ID_RE.fullmatch(parts[0]):
                raise ValueError("invalid delivery id")
            did, verb = int(parts[0]), parts[1]
            if verb == "retry":
                return app.retry_delivery(did)
            if verb == "dismiss":
                return app.dismiss_delivery(did)
            if verb == "undismiss":
                return app.undismiss_deliveries([did], payload.get("undo_token"))
            raise KeyError("unknown endpoint")

        def _check_auth(self) -> bool:
            if app.demo_mode:
                return True
            return self._has_bearer_auth() or self._has_valid_cookie()

        def _expected_origin(self) -> Optional[Tuple[str, str]]:
            """Derive one concrete (scheme, host) origin per request (explicit config or verified loopback proxy)."""
            if app.trusted_origin is not None:
                return app.trusted_origin
            raw_host = (self.headers.get("Host") or "").strip()
            if not raw_host:
                return None
            host_http = _parse_origin_tuple(f"http://{raw_host}", allow_path=False)
            if host_http is None:
                return None
            xfh = (self.headers.get("X-Forwarded-Host") or "").split(",", 1)[0].strip()
            xfp = (self.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
            client_ip = self.client_address[0] if self.client_address else ""
            if xfh or xfp:
                # Forwarded proxy headers are accepted only from a loopback reverse proxy with a valid scheme.
                if client_ip not in ("127.0.0.1", "::1") or xfp not in ("http", "https"):
                    return None
                host_under_xfp = _parse_origin_tuple(f"{xfp}://{raw_host}", allow_path=False)
                if host_under_xfp is None:
                    return None
                is_lb_host = _is_loopback_hostname(host_http[1])
                if xfh:
                    xfh_origin = _parse_origin_tuple(f"{xfp}://{xfh}", allow_path=False)
                    if xfh_origin is None:
                        return None
                    if not is_lb_host and xfh_origin[1] != host_under_xfp[1]:
                        return None
                    return xfh_origin
                # Proxy preserved non-loopback Host (e.g. tailscale serve) without setting X-Forwarded-Host.
                if is_lb_host:
                    return None
                return host_under_xfp
            return host_http

        def _check_same_origin_mutation(self, *, require_positive: bool = False) -> bool:
            sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sfs and sfs != "same-origin":
                return False
            has_positive = sfs == "same-origin"
            origin = (self.headers.get("Origin") or "").strip()
            referer = (self.headers.get("Referer") or "").strip()
            if origin or referer:
                expected = self._expected_origin()
                if expected is None:
                    return False
                if origin:
                    parsed_origin = _parse_origin_tuple(origin, allow_path=False)
                    if parsed_origin is None or parsed_origin != expected:
                        return False
                    has_positive = True
                if referer:
                    parsed_referer = _parse_origin_tuple(referer, allow_path=True)
                    if parsed_referer is None or parsed_referer != expected:
                        return False
                    has_positive = True
            if require_positive and not has_positive:
                return False
            return True

        def _send(
            self,
            status: int,
            body: bytes,
            content_type: str,
            set_cookie: Optional[str] = None,
            extra_headers: Optional[Dict[str, str]] = None,
            compress: bool = False,
        ) -> None:
            packed = self._gzip_for_client(body, content_type) if compress else None
            if packed is not None:
                body = packed
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if compress:
                self.send_header("Vary", "Accept-Encoding")
            if packed is not None:
                self.send_header("Content-Encoding", "gzip")
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            if set_cookie:
                self.send_header("Set-Cookie", self._cookie_header(set_cookie))
            try:
                self.end_headers()
                self.wfile.write(body)
            except CLIENT_GONE_ERRORS as exc:
                # The phone locked or navigated away mid-response: nothing to retry, so log once and move on.
                self.close_connection = True
                log_client_disconnect(self.command, self.path, exc)

        def _gzip_for_client(self, body: bytes, content_type: str, memo_key: Optional[str] = None) -> Optional[bytes]:
            # D441: the shell and its static files travel gzipped (a front such as `tailscale serve` does not compress).
            if not static_assets.accepts_gzip(self.headers.get("Accept-Encoding", "")):
                return None
            return static_assets.gzip_body(body, content_type, memo_key=memo_key)

        def _send_json(
            self,
            status: int,
            obj: Any,
            set_cookie: Optional[str] = None,
            compress: bool = False,
            extra_headers: Optional[Dict[str, str]] = None,
        ) -> None:
            self._send(
                status,
                json.dumps(obj).encode("utf-8"),
                "application/json; charset=utf-8",
                set_cookie,
                extra_headers=extra_headers,
                compress=compress,
            )

        def _config_js(self) -> bytes:
            return static_assets.boot_config_js(demo_mode=app.demo_mode)

        def do_HEAD(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if not self._check_auth():
                self.send_response(HTTPStatus.UNAUTHORIZED)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path.startswith("/media/"):
                self._serve_media(path, head_only=True, query=parsed.query)
                return
            self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _serve_media(self, path: str, *, head_only: bool = False, query: str = "") -> None:
            parts = [p for p in path[len("/media/"):].split("/") if p]
            if not parts or len(parts) > 2 or not all(p.isdigit() for p in parts):
                if head_only:
                    self.send_response(HTTPStatus.NOT_FOUND)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                return
            item_id = int(parts[0])
            idx = int(parts[1]) if len(parts) == 2 else 0
            media = app.media_file(item_id, idx)
            if media is None:
                if head_only:
                    self.send_response(HTTPStatus.NOT_FOUND)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                return
            ext = media.suffix.lower()
            ctype = (
                {
                    "mp4": "video/mp4",
                    "mov": "video/quicktime",
                    "webm": "video/webm",
                    "m4v": "video/x-m4v",
                    "svg": "image/svg+xml",
                    "html": "text/html; charset=utf-8",
                    "htm": "text/html; charset=utf-8",
                }.get(ext.lstrip("."))
                or mimetypes.guess_type(str(media))[0]
                or "application/octet-stream"
            )
            is_download = ext in ALLOWED_UPLOAD_DOC_EXTS | ALLOWED_UPLOAD_TEXT_EXTS
            if is_download:
                ctype = "application/octet-stream"
            is_static_doc = ext in (".html", ".htm", ".svg")
            html_data: Optional[bytes] = None
            variant = "original"
            fd = -1
            try:
                open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
                fd = os.open(str(media), open_flags)
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise OSError("not a regular file")
                if ext in (".html", ".htm"):
                    with os.fdopen(fd, "rb", closefd=False) as mfh:
                        data = mfh.read()
                    head_l = data[:200].lstrip().lower()
                    if not (head_l.startswith(b"<!doctype") or head_l.startswith(b"<html")):
                        wrapper_head = (
                            b"<!doctype html><html><head><meta charset='utf-8'>"
                            b"<meta name='viewport' content='width=device-width,initial-scale=1'>"
                            b"<style>html,body{margin:0;padding:8px;background:#111110;color:#F2F0EC;}</style>"
                            b"</head><body>"
                        )
                        data = wrapper_head + data + b"</body></html>"
                    html_data = data
                    total = len(html_data)
                else:
                    total = st.st_size
                    # ?v=preview: a smaller WebP for a large raster; anything else (or any failure) is the original.
                    if media_preview.wants_preview(query):
                        preview_fd = media_preview.open_preview(fd, st, ext, app.db_path.parent)
                        if preview_fd is not None:
                            os.close(fd)
                            fd, ctype, variant = preview_fd, "image/webp", "preview"
                            total = os.fstat(fd).st_size
            except OSError:
                if fd >= 0:
                    os.close(fd)
                if head_only:
                    self.send_response(HTTPStatus.NOT_FOUND)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                return

            try:
                def _common_headers() -> None:
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("X-Steer-Media-Variant", variant)
                    if is_download:
                        self.send_header("Content-Disposition", "attachment")
                    if is_static_doc:
                        self.send_header("Content-Security-Policy", MEDIA_SANDBOX_CSP)
                        self.send_header("X-Frame-Options", "SAMEORIGIN")

                if head_only:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(total))
                    _common_headers()
                    self.end_headers()
                    return

                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    spec = rng[6:].split(",", 1)[0].strip()
                    s_part, _, e_part = spec.partition("-")
                    try:
                        start = int(s_part) if s_part else max(0, total - int(e_part))
                        end = int(e_part) if (s_part and e_part) else total - 1
                    except ValueError:
                        self._send(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"bad range", "text/plain")
                        return
                    end = min(end, total - 1)
                    if start < 0 or start > end or start >= total:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.end_headers()
                        return
                    want_len = end - start + 1
                    self.send_response(HTTPStatus.PARTIAL_CONTENT)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(want_len))
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    _common_headers()
                    self.end_headers()
                    if html_data is not None:
                        self.wfile.write(html_data[start:end + 1])
                    else:
                        os.lseek(fd, start, os.SEEK_SET)
                        rem = want_len
                        while rem > 0:
                            part = os.read(fd, min(rem, 262144))
                            if not part:
                                break
                            self.wfile.write(part)
                            rem -= len(part)
                    return

                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(total))
                _common_headers()
                self.end_headers()
                if html_data is not None:
                    self.wfile.write(html_data)
                else:
                    rem = total
                    while rem > 0:
                        buf = os.read(fd, min(rem, 262144))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        rem -= len(buf)
            finally:
                os.close(fd)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            # PWA static metadata allowed without cookie so iOS home-screen fetch never breaks
            if path == "/manifest.webmanifest":
                ap = app.get_appearance()
                m_json = app_icons.build_manifest_json(
                    app_name=app.config["app_name"],
                    icon_rev=ap["icon_rev"],
                )
                self._send(
                    HTTPStatus.OK,
                    m_json.encode("utf-8"),
                    "application/manifest+json",
                    extra_headers={"Cache-Control": "no-cache"},
                )
                return
            if path == "/sw.js":
                try:
                    raw_sw = static_assets.read_sw_js(base_dir=app.static_dir)
                except (FileNotFoundError, PermissionError, ValueError, OSError):
                    self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                    return
                self._send(
                    HTTPStatus.OK,
                    raw_sw,
                    "application/javascript; charset=utf-8",
                    extra_headers={"Service-Worker-Allowed": "/"},
                )
                return
            if path in ("/icon.svg", "/icon-active", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/icon-180.png", "/icon-512.png", "/favicon.ico"):
                sz = 512 if path == "/icon-512.png" else 180
                data, ctype, _ = app.resolve_active_icon_bytes(size=sz, prefer_svg=(path == "/icon.svg"))
                self._send(
                    HTTPStatus.OK,
                    data,
                    ctype,
                    extra_headers={"Content-Security-Policy": STATIC_ASSET_CSP, "Cache-Control": "no-cache"},
                )
                return
            if path == "/avatar.jpg":
                av = app_icons.load_legacy_avatar(app.runtime_assets_dir)
                if av is not None:
                    self._send(HTTPStatus.OK, av[0], av[1], extra_headers={"Content-Security-Policy": STATIC_ASSET_CSP, "Cache-Control": "no-cache"})
                    return
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                return

            if not self._check_auth():
                if path == "/":
                    try:
                        raw_login = static_assets.read_login_html(base_dir=app.static_dir)
                    except (FileNotFoundError, PermissionError, ValueError, OSError):
                        self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                        return
                    self._send(
                        HTTPStatus.UNAUTHORIZED,
                        raw_login,
                        "text/html; charset=utf-8",
                        extra_headers={"Content-Security-Policy": APP_CSP},
                    )
                    return
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return

            if path == "/":
                try:
                    raw_index = static_assets.render_shell_html(
                        base_dir=app.static_dir,
                        shared_dir=app.shared_dir,
                        config_version=static_assets.content_version(self._config_js()),
                    )
                except (FileNotFoundError, PermissionError, ValueError, OSError):
                    self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                    return
                # Sliding 30-day cookie refresh on active cookie-authenticated shell loads (never for Bearer/demo)
                refresh_cookie = app.token if (not app.demo_mode and self._has_valid_cookie()) else None
                self._send(
                    HTTPStatus.OK,
                    raw_index,
                    "text/html; charset=utf-8",
                    set_cookie=refresh_cookie,
                    extra_headers={"Content-Security-Policy": APP_CSP},
                    compress=True,
                )
                return
            if path == "/config.js":
                # Never stored by the browser: a ?v= stamp only tells the service worker which body the
                # shell was built with, and it checks the bytes itself. The body names nothing private.
                self._send(
                    HTTPStatus.OK,
                    self._config_js(),
                    "application/javascript; charset=utf-8",
                    extra_headers={"Content-Security-Policy": STATIC_ASSET_CSP},
                    compress=True,
                )
                return
            if path.startswith("/static/") or path.startswith("/shared/"):
                try:
                    asset = (
                        static_assets.read_static_asset(path, base_dir=app.static_dir)
                        if path.startswith("/static/")
                        else static_assets.read_shared_asset(path, shared_dir=app.shared_dir)
                    )
                except (FileNotFoundError, PermissionError, ValueError, OSError):
                    asset = None
                if asset is None:
                    self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                    return
                raw_asset, asset_ctype, etag = asset
                # D441: a URL stamped with this exact body's hash never changes, so it is kept for good.
                # An unstamped URL revalidates as before. A stamp for other bytes (a deploy landed between
                # the HTML and this request) still gets the current file, but nothing may keep it under
                # that URL: it is marked no-store and its ETag names the bytes actually sent.
                stamp = parse_qs(parsed.query).get("v", [""])[0]
                if not stamp:
                    cache_control = "no-cache"
                elif static_assets.is_current_asset_version(stamp, etag):
                    cache_control = static_assets.IMMUTABLE_CACHE_CONTROL
                else:
                    cache_control = "no-store"
                packed = self._gzip_for_client(raw_asset, asset_ctype, memo_key=etag)
                # One strong ETag per representation: the gzip bytes are not the identity bytes.
                sent_etag = static_assets.variant_etag(etag, gzipped=packed is not None)
                inm = self.headers.get("If-None-Match", "")
                if cache_control != "no-store" and static_assets.etag_matches(inm, sent_etag):
                    self.send_response(HTTPStatus.NOT_MODIFIED)
                    self.send_header("ETag", sent_etag)
                    self.send_header("Cache-Control", cache_control)
                    self.send_header("Vary", "Accept-Encoding")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Security-Policy", STATIC_ASSET_CSP)
                    self.end_headers()
                    return
                if packed is not None:
                    raw_asset = packed
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", asset_ctype)
                self.send_header("Content-Length", str(len(raw_asset)))
                self.send_header("ETag", sent_etag)
                self.send_header("Cache-Control", cache_control)
                self.send_header("Vary", "Accept-Encoding")
                if packed is not None:
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", STATIC_ASSET_CSP)
                self.end_headers()
                self.wfile.write(raw_asset)
                return
            if path == "/api/health":
                self._send_json(*app.health_check())
                return
            if path == "/api/ping":
                # "is Steer back, and is this still my sign-in?" in one small answer.
                self._send_json(HTTPStatus.OK, {}, extra_headers={"X-Steer-Session": app.session_id})
                return
            if path == "/api/config":
                self._send_json(HTTPStatus.OK, app.get_client_config())
                return
            if path == "/api/appearance":
                self._send_json(HTTPStatus.OK, app.get_appearance())
                return
            if path == "/api/preferences":
                self._send_json(HTTPStatus.OK, app.get_preferences())
                return
            if path in ("/api/state", "/api/deck"):
                ep_hdr = (self.headers.get("X-Steer-Push-Endpoint") or "").strip() or None
                qs = parse_qs(parsed.query)
                rev_hdr = (self.headers.get("X-Steer-Deck-Rev") or qs.get("deck_rev", [""])[0]).strip()
                feed_rev = qs.get("feed_rev", [""])[0]
                # an open, a resume or a reconnect asks for the deck alone; the reading feed is five times its size.
                with_feed = qs.get("feed", [""])[0] != "0"
                deck_rev = rev_hdr if BALANCE_DECK_REV_RE.fullmatch(rev_hdr) else None
                # Never compressed: the payload mixes private fields with text other people submitted.
                # X-Steer-Session lets the device tie its stored copy of this deck to the sign-in that fetched it.
                self._send_json(
                    HTTPStatus.OK,
                    app.get_state(endpoint=ep_hdr, deck_rev=deck_rev, feed_rev=feed_rev, with_feed=with_feed),
                    extra_headers={"X-Steer-Session": app.session_id},
                )
                return
            if path == "/api/owed":
                try:
                    self._send_json(HTTPStatus.OK, app.get_owed(owner=supplied_owner(parsed.query)))
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if path == "/api/recent":
                qs = parse_qs(parsed.query)
                try:
                    off_q = int(qs.get("offset", ["0"])[0] or "0")
                    lim_q = int(qs.get("limit", ["25"])[0] or "25")
                    own_q = supplied_owner(parsed.query)
                    kind_q = (qs.get("kind", [""])[0] or "").strip() or None
                    group_q = (qs.get("group", [""])[0] or "").strip() or None
                    q_q = qs.get("q", [""])[0] or None
                    win_q = (qs.get("window", [""])[0] or "").strip() or None
                    before_q = qs.get("before", [""])[0] or None
                    self._send_json(
                        HTTPStatus.OK,
                        app.get_recent_activity(
                            offset=off_q, limit=lim_q, owner=own_q, kind=kind_q, group=group_q, q=q_q, window=win_q,
                            before=before_q,
                        ),
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if path == "/api/system":
                # Issue #4 (S4): additive normalized tiles[] for the Machine tile grid; every
                # existing field stays as-is for older clients.
                if app.demo_mode:
                    snap = app._demo_system_status()
                else:
                    force_q = parse_qs(parsed.query).get("refresh", ["0"])[0] == "1"
                    snap = app.get_system_status(force=force_q)
                self._send_json(HTTPStatus.OK, system_tiles.attach_tiles(app.attach_routine_presets(snap)))
                return
            if path == "/api/routine-presets":
                self._send_json(HTTPStatus.OK, app.get_routine_presets())
                return
            if path.startswith("/api/routine/"):
                parts = path[len("/api/routine/"):].split("/")
                if len(parts) != 2 or not system_status.valid_routine_ref(parts[0], parts[1]):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid routine"})
                    return
                try:
                    detail = app.get_routine_detail(parts[0], parts[1])
                except Exception as exc:
                    sys.stderr.write(f"deck: routine inspector read failed ({type(exc).__name__})\n")
                    detail = None
                if detail is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    return
                self._send_json(HTTPStatus.OK, detail)
                return
            if path == "/api/notes":
                notes_file = app.runtime_notes_file
                if notes_file.is_file() and not notes_file.is_symlink():
                    self._send(HTTPStatus.OK, notes_file.read_bytes(), "application/json; charset=utf-8")
                    return
                self._send_json(HTTPStatus.OK, [])
                return
            if path == "/api/photos":
                self._send_json(HTTPStatus.OK, {"photos": app.list_mix_photos()})
                return
            if path.startswith(("/api/photos/", "/api/reading-images/")):
                is_reading_image = path.startswith("/api/reading-images/")
                image_id = path.split("/", 3)[3]
                if is_reading_image:
                    valid = reading_images.IMAGE_ID.fullmatch(image_id)
                else:
                    valid = mix_photos.valid_photo_id(image_id)
                if not valid:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid image id" if is_reading_image else "invalid photo id"})
                    return
                if is_reading_image:
                    found = reading_images.read_image(app.db_path.parent, image_id)
                else:
                    found = app.read_mix_photo(image_id)
                if found is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    return
                img_bytes, img_ctype = found
                # Authenticated figures and photos must not outlive logout or token revocation in any cache.
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", img_ctype)
                self.send_header("Content-Length", str(len(img_bytes)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("Content-Disposition", "inline")
                self.end_headers()
                self.wfile.write(img_bytes)
                return
            if path.startswith("/api/item/"):
                code = path[len("/api/item/"):].strip().strip("/")
                if not code or "/" in code:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid code"})
                    return
                # ?owner=<workspace> (a History row's own) opens that workspace's card; without it a shared code is refused.
                # A supplied owner is kept as supplied: `?owner=` is a selector that names no workspace (400), never
                # the unscoped lookup.
                try:
                    item = app.get_item(code, owner=supplied_owner(parsed.query))
                except AmbiguousCardCode:
                    self._send_json(HTTPStatus.CONFLICT, {"error": "ambiguous code"})
                    return
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid owner"})
                    return
                if item is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    return
                self._send_json(HTTPStatus.OK, item)
                return
            if path in ("/api/push/key", "/api/push/public-key"):
                if app.demo_mode:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "web push is disabled in demo mode"})
                    return
                self._send_json(HTTPStatus.OK, {"publicKey": app.vapid_public_key()})
                return
            if path.startswith("/media/"):
                self._serve_media(path, head_only=False, query=parsed.query)
                return

            self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

        def do_PUT(self) -> None:
            path = urlparse(self.path).path
            if not self._check_same_origin_mutation(require_positive=False):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "cross-site request blocked"})
                return
            if not self._check_auth():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            if not app.demo_mode and not self._has_bearer_auth() and not self._check_same_origin_mutation(require_positive=True):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "cross-site request blocked"})
                return
            preset_id = path[len("/api/routine-presets/"):] if path.startswith("/api/routine-presets/") else None
            team_owner = (path[len("/api/team/"):-len("/priority")]
                          if path.startswith("/api/team/") and path.endswith("/priority") else None)
            if path != "/api/preferences" and preset_id is None and team_owner is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "expected application/json"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad content-length"})
                return
            if length <= 0 or length > MAX_POST_BYTES:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large"})
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid json"})
                return
            if preset_id is not None:
                self._put_routine_preset(preset_id, payload)
                return
            if team_owner is not None:
                self._put_team_priority(team_owner, payload)
                return
            if (
                not isinstance(payload, dict)
                or set(payload) - {"theme", "scheme", "surface", "fyi_quiet_hours"}
                or not ({"theme", "fyi_quiet_hours"} & set(payload))
                or (({"scheme", "surface"} & set(payload)) and "theme" not in payload)
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"error": "expected {theme, scheme?, surface?} and/or {fyi_quiet_hours}"}
                )
                return
            if "theme" in payload and payload["theme"] is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "theme must be a string"})
                return
            if "surface" in payload and payload["surface"] not in steer_config.OPERATOR_THEME_SURFACES:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "surface must be 'phone' or 'desktop'"})
                return
            if "fyi_quiet_hours" in payload and not isinstance(payload["fyi_quiet_hours"], dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "fyi_quiet_hours must be an object"})
                return
            try:
                self._send_json(
                    HTTPStatus.OK,
                    app.set_preferences(
                        payload.get("theme"), payload.get("scheme"), surface=payload.get("surface"),
                        fyi_quiet_hours=payload.get("fyi_quiet_hours"),
                    ),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

        def _put_routine_preset(self, preset_id: str, payload: Any) -> None:
            """D279: only an allowlisted preset id + {enabled?: bool, slot?: <slot id>}, with an Idempotency-Key."""
            if preset_id not in steer_presets.SPECS_BY_ID:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown preset"})
                return
            try:
                key = desk_d.validate_idempotency_key(
                    self.headers.get("Idempotency-Key") or self.headers.get("X-Idempotency-Key")
                )
                if not key:
                    raise ValueError("Idempotency-Key header is required")
                self._send_json(HTTPStatus.OK, app.set_routine_preset(preset_id, payload, idempotency_key=key))
            except desk_d.IdempotencyConflictError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except PresetWriteBusy:
                self._send(HTTPStatus.SERVICE_UNAVAILABLE, json.dumps({"error": "busy, try again"}).encode("utf-8"),
                           "application/json; charset=utf-8", extra_headers={"Retry-After": "1"})

        def _put_team_priority(self, owner: str, payload: Any) -> None:
            """The operator's own line for one configured team. Nothing but this route writes it."""
            try:
                self._send_json(HTTPStatus.OK, app.set_team_priority(owner, payload))
            except KeyError:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown workspace"})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except PresetWriteBusy:
                self._send(HTTPStatus.SERVICE_UNAVAILABLE, json.dumps({"error": "busy, try again"}).encode("utf-8"),
                           "application/json; charset=utf-8", extra_headers={"Retry-After": "1"})

        def do_DELETE(self) -> None:
            path = urlparse(self.path).path
            if not self._check_same_origin_mutation(require_positive=False):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "cross-site request blocked"})
                return
            if not self._check_auth():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            if not app.demo_mode and not self._has_bearer_auth() and not self._check_same_origin_mutation(require_positive=True):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "cross-site request blocked"})
                return
            if path.startswith("/api/photos/"):
                raw_pid = path[len("/api/photos/"):]
                pid = mix_photos.valid_photo_id(raw_pid) if "/" not in raw_pid else ""
                if not pid:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid photo id"})
                    return
                try:
                    deleted, count = app.delete_mix_photo(pid)
                except mix_photos.PhotoStoreError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                if not deleted:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "deleted": pid, "count": count})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not self._check_same_origin_mutation(require_positive=False):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "cross-site request blocked"})
                return

            # Unauthenticated pairing strictly via POST /login (never query string!) -> HttpOnly; Secure; SameSite=Lax cookie
            if path == "/login":
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad content-length"})
                    return
                if length <= 0 or length > 4096:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid login body"})
                    return
                raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
                cand_tok = ""
                if ctype == "application/json":
                    try:
                        cand_tok = str((json.loads(raw_body) or {}).get("token") or "").strip()
                    except ValueError:
                        cand_tok = ""
                elif ctype == "application/x-www-form-urlencoded":
                    cand_tok = str((parse_qs(raw_body).get("token") or [""])[0]).strip()
                if not cand_tok or not secrets.compare_digest(cand_tok, app.token):
                    try:
                        raw_login = static_assets.read_login_html(base_dir=app.static_dir)
                    except (FileNotFoundError, PermissionError, ValueError, OSError):
                        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                        return
                    self._send(
                        HTTPStatus.UNAUTHORIZED,
                        raw_login,
                        "text/html; charset=utf-8",
                        extra_headers={"Content-Security-Policy": APP_CSP},
                    )
                    return
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Set-Cookie", self._cookie_header(app.token))
                self.end_headers()
                return

            if not self._check_auth():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            if not app.demo_mode and not self._has_bearer_auth() and not self._check_same_origin_mutation(require_positive=True):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "cross-site request blocked"})
                return
            if path == "/api/photos":
                if ctype not in ("application/json", "multipart/form-data", "application/octet-stream"):
                    self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "expected application/json, multipart/form-data, or application/octet-stream"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad content-length"})
                    return
                if length <= 0 or length > mix_photos.MAX_REQUEST_BYTES:
                    self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "photo exceeds 8 MiB limit"})
                    return
                raw_body = self.rfile.read(length)
                try:
                    res = app.upload_mix_photo(self.headers.get("Content-Type") or "", raw_body)
                    self._send_json(HTTPStatus.CREATED, res)
                except mix_photos.PhotoQuotaError as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                except mix_photos.PhotoUnavailableError as exc:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)})
                except mix_photos.PhotoStoreError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if ctype != "application/json":
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "expected application/json"})
                return
            max_bytes = MAX_DUMP_POST_BYTES if path in ("/api/dump", "/api/decide") else MAX_POST_BYTES
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad content-length"})
                return
            if length <= 0 or length > max_bytes:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large"})
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid json"})
                return

            try:
                hdr_idemp = self.headers.get("X-Idempotency-Key")
                body_idemp = payload.get("idempotency_key") if isinstance(payload, dict) else None
                k_hdr = desk_d.validate_idempotency_key(hdr_idemp)
                k_body = desk_d.validate_idempotency_key(body_idemp)
                if k_hdr and k_body and k_hdr != k_body:
                    raise ValueError("conflicting idempotency_key between header and body")
                req_idemp_key = k_hdr or k_body

                if path == "/api/decide":
                    code = str(payload.get("code") or "").strip()
                    decision = str(payload.get("decision") or "").strip()
                    note = str(payload.get("note") or "")
                    delay_s = int(payload.get("delay_seconds") or 0)
                    raw_rev = payload.get("expected_revision")
                    expected_rev: Optional[int] = None
                    if raw_rev is not None:
                        if isinstance(raw_rev, bool) or not isinstance(raw_rev, int) or raw_rev < 1:
                            raise ValueError("expected_revision must be a positive integer")
                        expected_rev = raw_rev
                    raw_atts = payload.get("attachments")
                    if raw_atts is not None and not isinstance(raw_atts, list):
                        raise ValueError("attachments must be a list")
                    raw_links = desk_d.validate_attached_links(payload.get("links"))
                    # Optional allowlisted intent / target_provider (unknown values -> 400 before anything is written).
                    intent = desk_d.validate_decision_intent(payload.get("intent"))
                    target_prov = desk_d.validate_target_provider(payload.get("target_provider"))
                    self._send_json(HTTPStatus.OK, app.decide(
                        code, decision, note, delay_seconds=delay_s, attachments=raw_atts or [], links=raw_links,
                        expected_revision=expected_rev, require_revision_for_living=True,
                        idempotency_key=req_idemp_key, intent=intent, target_provider=target_prov,
                    ))
                    return
                if path == "/api/undo":
                    code = str(payload.get("code") or "").strip()
                    dec_id = str(payload.get("decision_id") or "").strip()
                    if not dec_id:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "decision_id is required"})
                        return
                    self._send_json(HTTPStatus.OK, app.undo(code, decision_id=dec_id))
                    return
                if path == "/api/appearance/icon":
                    preset = str(payload.get("preset") or "").strip()
                    self._send_json(HTTPStatus.OK, app.set_icon_preset(preset))
                    return
                if path == "/api/appearance/icon/clear":
                    self._send_json(HTTPStatus.OK, app.reset_icon_preset())
                    return
                if path == "/api/balance-deck/vote":
                    self._send_json(HTTPStatus.OK, app.balance_vote(payload))
                    return
                if path == "/api/mix":
                    self._send_json(HTTPStatus.OK, app.set_queue_zero_mix(payload))
                    return
                if path == "/api/feed-vote":
                    self._send_json(HTTPStatus.OK, app.feed_vote(payload))
                    return
                if path == "/api/release-strip/dismiss":
                    self._send_json(HTTPStatus.OK, app.dismiss_release(payload.get("tag")))
                    return
                if path == "/api/waiting/dismiss":
                    code = str(payload.get("code") or "").strip()
                    self._send_json(HTTPStatus.OK, app.dismiss_waiting(code))
                    return
                if path == "/api/waiting/nudge":
                    code = str(payload.get("code") or "").strip()
                    delay_s = int(payload.get("delay_seconds", 5))
                    self._send_json(HTTPStatus.OK, app.nudge_waiting(code, delay_seconds=delay_s))
                    return
                if path == "/api/card/fix-resend":
                    code = payload.get("code")
                    note = payload.get("note", "")
                    if not isinstance(code, str) or not code.strip():
                        raise ValueError("code is required")
                    if note is None:
                        note = ""
                    if not isinstance(note, str):
                        raise ValueError("note must be text")
                    self._send_json(HTTPStatus.OK, app.fix_resend(code, note))
                    return
                if path == "/api/alert-close-request":
                    code = payload.get("code")
                    if not isinstance(code, str) or not code.strip():
                        raise ValueError("code is required")
                    if "target_agent" in payload and payload.get("target_agent") not in (None, ""):
                        raise ValueError("target_agent is not accepted; bound to alert card")
                    ckind = payload.get("closeout_kind", "fix_deployed")
                    if not isinstance(ckind, str):
                        raise ValueError("invalid closeout_kind")
                    # The tapped alert's workspace, when the client names one: a supplied value is an exact id,
                    # never an omission (false / "" / [] are refused, not read as "any workspace").
                    alert_owner = payload.get("owner") if "owner" in payload else None
                    if "owner" in payload and (not isinstance(alert_owner, str) or not alert_owner):
                        raise ValueError("invalid owner")
                    self._send_json(HTTPStatus.OK, app.request_sentry_closeout(code, closeout_kind=ckind, expected_owner=alert_owner))
                    return
                if path.startswith("/api/workspace/") and path.endswith("/catchup"):
                    ws_owner = path[len("/api/workspace/") : -len("/catchup")].strip()
                    if not ws_owner or "/" in ws_owner or not isinstance(payload, dict):
                        raise ValueError("invalid workspace")
                    res = app.request_workspace_catchup(ws_owner)
                    self._send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.TOO_MANY_REQUESTS, res)
                    return
                if path.startswith("/api/item/") and path.endswith("/park"):
                    park_code = path[len("/api/item/") : -len("/park")].strip()
                    if not park_code or "/" in park_code or not desk_d.CARD_CODE_RE.fullmatch(park_code.upper()):
                        raise ValueError("invalid card code")
                    if not isinstance(payload, dict) or not isinstance(payload.get("parked"), bool):
                        raise ValueError("parked must be a boolean")
                    self._send_json(HTTPStatus.OK, app.park_action(park_code, parked=payload["parked"]))
                    return
                if path == "/api/snooze":
                    code = str(payload.get("code") or "").strip()
                    preset = str(payload.get("preset") or "").strip()
                    until = str(payload.get("until") or "").strip()
                    self._send_json(HTTPStatus.OK, app.snooze(code, preset=preset, until=until, idempotency_key=req_idemp_key))
                    return
                if path == "/api/unsnooze":
                    code = str(payload.get("code") or "").strip()
                    raw_exp = payload.get("expected_snoozed_until")
                    exp_until: Optional[str] = None
                    if raw_exp is not None:
                        if not isinstance(raw_exp, str) or not raw_exp.strip():
                            raise ValueError("expected_snoozed_until must be a non-empty string")
                        exp_until = raw_exp.strip()
                    raw_stok = payload.get("expected_snooze_token")
                    exp_tok: Optional[str] = None
                    if raw_stok is not None:
                        if not isinstance(raw_stok, str) or not raw_stok.strip():
                            raise ValueError("expected_snooze_token must be a non-empty string")
                        exp_tok = raw_stok.strip()
                    self._send_json(
                        HTTPStatus.OK,
                        app.unsnooze(code, expected_snoozed_until=exp_until, expected_snooze_token=exp_tok),
                    )
                    return
                if path == "/api/dump":
                    text = str(payload.get("text") or "").strip()
                    # The workspace exactly as the client holds it. Absent (or null) is "no selector"; anything else
                    # is a selector and must be a workspace id: false, 0, [], {} and "" are refused, never dropped.
                    owner_arg = payload.get("owner")
                    attachments = payload.get("attachments") if isinstance(payload.get("attachments"), list) else []
                    links = desk_d.validate_attached_links(payload.get("links"))
                    raw_delay = payload.get("delay_seconds", 0)
                    if isinstance(raw_delay, bool):
                        raise ValueError("delay_seconds must be an integer")
                    delay_s = int(raw_delay or 0)
                    if not text and not attachments and not links:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "empty text"})
                        return
                    parent_code = payload.get("parent_code")
                    if "parent_code" in payload and not isinstance(parent_code, str):
                        raise ValueError("invalid parent_code")
                    ctx_ref = desk_d.validate_context_ref(payload.get("context_ref"))
                    self._send_json(HTTPStatus.OK, app.submit_dump(
                        text, attachments=attachments, owner=owner_arg, parent_code=parent_code, links=links,
                        delay_seconds=delay_s, idempotency_key=req_idemp_key, context_ref=ctx_ref,
                    ))
                    return
                if path.startswith("/api/deliveries/"):
                    self._send_json(HTTPStatus.OK, self._delivery_route(path[len("/api/deliveries/"):], payload))
                    return
                if path == "/api/dump/undo":
                    raw_codes = payload.get("codes")
                    targets: List[Any] = []
                    if raw_codes is not None:
                        if not isinstance(raw_codes, list):
                            raise ValueError("codes must be a list")
                        targets.extend(raw_codes)
                    for single_key in ("code", "item_id"):
                        val = payload.get(single_key)
                        if val is not None and str(val).strip():
                            targets.append(val)
                    if not targets:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "code or item_id is required"})
                        return
                    raw_tok = payload.get("undo_token")
                    if raw_tok is not None and not isinstance(raw_tok, str):
                        raise ValueError("undo_token must be a string")
                    self._send_json(HTTPStatus.OK, app.undo_dump(targets, undo_token=raw_tok))
                    return
                if path in ("/api/push/subscribe", "/api/push/unsubscribe", "/api/push/test"):
                    if app.demo_mode:
                        self._send_json(HTTPStatus.FORBIDDEN, {"error": "web push is disabled in demo mode"})
                        return
                    if path == "/api/push/subscribe":
                        ep = str(payload.get("endpoint") or "").strip()
                        keys = payload.get("keys") if isinstance(payload.get("keys"), dict) else {}
                        p256dh = str(keys.get("p256dh") or "").strip()
                        auth_k = str(keys.get("auth") or "").strip()
                        self._send_json(HTTPStatus.OK, app.subscribe_push(ep, p256dh, auth_k))
                        return
                    if path == "/api/push/unsubscribe":
                        ep = str(payload.get("endpoint") or "").strip()
                        self._send_json(HTTPStatus.OK, app.unsubscribe_push(ep))
                        return
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    return
                if path == "/api/presence":
                    ep = str(payload.get("endpoint") or "").strip()
                    vis = bool(payload.get("visible"))
                    self._send_json(HTTPStatus.OK, app.report_presence(ep, vis))
                    return
                if path == "/api/notify/ack":
                    ep = str(payload.get("endpoint") or "").strip()
                    event_keys = payload.get("event_keys") if isinstance(payload.get("event_keys"), list) else []
                    self._send_json(HTTPStatus.OK, app.ack_in_app(ep, event_keys))
                    return
            except desk_d.RevisionConflictError as exc:
                conflict_body: Dict[str, Any] = {
                    "error": str(exc),
                    "code": exc.code,
                    "expected_revision": exc.expected_revision,
                    "current_revision": exc.current_revision,
                    "conflict": True,
                }
                if exc.folded_into:
                    conflict_body["folded_into"] = exc.folded_into
                self._send_json(HTTPStatus.CONFLICT, conflict_body)
                return
            except (desk_d.UndoConflictError, desk_d.IdempotencyConflictError) as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc), "conflict": True})
                return
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown endpoint"})

    return Handler


class _DeckHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that closes its attached DeckApp when server_close() runs."""

    deck_app: Optional[DeckApp] = None

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            if self.deck_app is not None:
                self.deck_app.close()


def run_server(
    *,
    host: str,
    port: int,
    db_path: Path,
    token: Optional[str] = None,
    dry_run_deliveries: bool = False,
    banner: str = "",
    legacy_ledger: Optional[Path] = None,
    legacy_recent: Optional[Path] = None,
    demo_mode: bool = False,
    config: Optional[Dict[str, Any]] = None,
    trusted_origin: Optional[str] = None,
) -> ThreadingHTTPServer:
    if demo_mode:
        validate_demo_host(host)
    elif host in ("0.0.0.0", "::", ""):
        raise ValueError("refusing to bind wildcard address; bind to Tailscale IP or 127.0.0.1")
    app = DeckApp(
        db_path=db_path,
        token=token,
        dry_run_deliveries=dry_run_deliveries,
        banner=banner,
        legacy_ledger=legacy_ledger,
        legacy_recent=legacy_recent,
        demo_mode=demo_mode,
        config=config,
        trusted_origin=trusted_origin,
    )
    srv = _DeckHTTPServer((host, port), make_handler(app))
    srv.deck_app = app
    return srv


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="desk-deck", description="1-page tailnet Decision Deck PWA")
    p.add_argument("--host", default="127.0.0.1", help="Bind address (Tailscale IP or 127.0.0.1; wildcard refused)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Listen port (default {DEFAULT_PORT})")
    p.add_argument("--db", type=Path, default=desk_d.DEFAULT_DB)
    p.add_argument("--token", default=None, help="Optional auth token (also reads DESK_DECK_TOKEN)")
    p.add_argument("--token-file", type=Path, default=None, help="Read auth token from a 0600 file (never in argv)")
    p.add_argument("--legacy-ledger", type=Path, default=None, help="Opt-in: legacy ledger.json to sync (default: off)")
    p.add_argument("--legacy-recent", type=Path, default=None, help="Optional legacy recent.jsonl for full text")
    p.add_argument("--dry-run-deliveries", action="store_true", help="Do not dispatch to live agents (preview mode)")
    p.add_argument("--demo", action="store_true", help="Zero-setup loopback-only interactive demo with ephemeral DB")
    p.add_argument("--banner", default="", help="Optional subtle banner line")
    p.add_argument("--trusted-origin", default=None, help="Explicit public http(s)://host[:port] origin for CSRF checks (also reads STEER_TRUSTED_ORIGIN)")
    args = p.parse_args(argv)

    if not PUSH_AVAILABLE:
        print(f"desk-deck warning: {webpush.PUSH_DISABLED_REASON}", file=sys.stderr, flush=True)
    if args.demo:
        return demo_mode.run_demo_cli(run_server, args.host, args.port, banner=args.banner)

    token = args.token
    if token is None and args.token_file:
        tf = args.token_file
        if not tf.is_file() or tf.is_symlink():
            raise SystemExit(f"desk-deck: token file missing or symlink: {tf}")
        mode = tf.stat().st_mode & 0o777
        if mode & 0o077:
            raise SystemExit(f"desk-deck: token file {tf} must not be group/world readable (mode {oct(mode)})")
        token = tf.read_text(encoding="utf-8").strip()
    if token is None:
        token = os.environ.get("DESK_DECK_TOKEN")
    if not (token and token.strip()):
        raise SystemExit("desk-deck: non-empty auth token required (--token-file or DESK_DECK_TOKEN)")
    srv = run_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        token=token,
        dry_run_deliveries=args.dry_run_deliveries,
        banner=args.banner,
        legacy_ledger=args.legacy_ledger,
        legacy_recent=args.legacy_recent,
        trusted_origin=args.trusted_origin,
    )
    stop_sweeper = threading.Event()

    def _fallback_sweeper() -> None:
        while not stop_sweeper.wait(webpush.FALLBACK_SWEEP_INTERVAL_SECONDS):
            try:
                d = desk_d.DeskDaemon(db_path=args.db, conn=desk_d.connect_db(args.db))
                try:
                    webpush.flush_due_fallbacks(d.conn)
                finally:
                    d.close()
            except Exception as exc:
                print(f"desk-deck: fallback sweep error: {exc}", file=sys.stderr, flush=True)

    def _guard_sweeper() -> None:
        import steer_guards
        while not stop_sweeper.wait(60):
            try:
                steer_guards.tick(args.db, srv.deck_app.config)
            except Exception as exc:
                print(f"desk-deck: guard tick failed ({type(exc).__name__})", file=sys.stderr, flush=True)

    if not args.dry_run_deliveries:
        # The guard tick runs the Playbook scheduler and live guards, which wake agents: never in preview mode.
        threading.Thread(target=_guard_sweeper, name="steer-guards", daemon=True).start()
    sweeper = threading.Thread(target=_fallback_sweeper, name="steer-push-fallback", daemon=True)
    sweeper.start()
    print(f"desk-deck listening on http://{args.host}:{args.port} (db={args.db})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_sweeper.set()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
