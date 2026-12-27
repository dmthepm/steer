#!/usr/bin/env python3
"""webpush.py: Zero-extra-dependency RFC 8291 (aes128gcm) + RFC 8292 (VAPID ES256) Web Push sender.

Uses only Python stdlib + `cryptography` to push directly
to Apple Push Notification Service (iOS 16.4+ Home Screen PWAs) and desktop browsers.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import base64
import json
import os
import re
import sqlite3
import struct
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

# `cryptography` is needed only to sign and encrypt pushes. Without it this module still imports, so the
# push tables, presence and in-app fallbacks keep working and the server and `--demo` start with push off.
try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    CRYPTO_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised by a subprocess test with cryptography blocked
    CRYPTO_AVAILABLE = False

PUSH_DISABLED_REASON = "web push disabled: python package 'cryptography' is not installed (python3 -m pip install --user cryptography)"

import steer_config
import steer_paths

DEFAULT_VAPID_PATH = steer_paths.state_dir() / "vapid.json"
DEFAULT_SUBJECT = steer_config.get_config()["mail_subject"]
PRESENCE_FRESH_SECONDS = 25.0
IN_APP_FALLBACK_SECONDS = 18.0
FALLBACK_SWEEP_INTERVAL_SECONDS = 5.0
RETRY_BACKOFF_SECONDS = 15.0
CLAIM_STALE_SECONDS = 45.0
MAX_PUSH_ATTEMPTS = 3
DELIVERY_RETENTION_DAYS = 7


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(text + pad)


class PushUnavailableError(RuntimeError):
    """Raised when a push needs `cryptography` and it is not installed."""


def _require_crypto() -> None:
    if not CRYPTO_AVAILABLE:
        raise PushUnavailableError(PUSH_DISABLED_REASON)


def ensure_vapid_keys(
    vapid_path: Path = DEFAULT_VAPID_PATH,
    *,
    subject: Optional[str] = None,
    sync_subject: bool = False,
) -> Dict[str, str]:
    """Load or generate a P-256 VAPID keypair stored 0600 at VAPID_PATH.

    Ordinary reads never mutate an existing VAPID file (so a long-lived process with
    stale cached config cannot revert a repaired contact). Pass sync_subject=True
    with an explicit subject only from explicit repair paths such as `steer init`.
    """
    vapid_path = Path(vapid_path)
    if vapid_path.is_symlink():
        raise ValueError("refusing symlink VAPID file")
    if vapid_path.is_file():
        data = json.loads(vapid_path.read_text(encoding="utf-8"))
        if sync_subject and subject is not None and data.get("subject") != subject:
            from steer_setup import write_text_atomic
            data["subject"] = subject
            write_text_atomic(vapid_path, json.dumps(data, indent=2) + "\n", 0o600)
        return data
    _require_crypto()
    initial_subject = steer_config.get_config()["mail_subject"] if subject is None else subject
    vapid_path.parent.mkdir(parents=True, exist_ok=True)
    priv = ec.generate_private_key(ec.SECP256R1())
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    pub_raw = priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    data = {"private_pem": priv_pem, "public_b64u": b64u_encode(pub_raw), "subject": initial_subject}
    fd = os.open(str(vapid_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    return data


def build_vapid_jwt(endpoint: str, vapid: Dict[str, str], exp_seconds: int = 43200) -> str:
    parsed = urlparse(endpoint)
    aud = f"{parsed.scheme}://{parsed.netloc}"
    header = b64u_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
    claims = b64u_encode(
        json.dumps(
            {"aud": aud, "exp": int(time.time()) + exp_seconds, "sub": vapid.get("subject", DEFAULT_SUBJECT)},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{claims}".encode("ascii")
    priv = serialization.load_pem_private_key(vapid["private_pem"].encode("ascii"), password=None)
    der_sig = priv.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header}.{claims}.{b64u_encode(raw_sig)}"


def encrypt_payload_aes128gcm(payload: bytes, ua_p256dh_b64u: str, ua_auth_b64u: str) -> bytes:
    """Encrypt PAYLOAD per RFC 8291 (aes128gcm content coding)."""
    ua_pub_bytes = b64u_decode(ua_p256dh_b64u)
    auth_secret = b64u_decode(ua_auth_b64u)
    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)

    as_priv = ec.generate_private_key(ec.SECP256R1())
    as_pub_bytes = as_priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    ecdh_secret = as_priv.exchange(ec.ECDH(), ua_pub)

    key_info = b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth_secret, info=key_info).derive(ecdh_secret)

    salt = os.urandom(16)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)

    # RFC 8188 final record delimiter 0x02
    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    header = salt + struct.pack("!I", 4096) + bytes([len(as_pub_bytes)]) + as_pub_bytes
    return header + ciphertext


def safe_push_detail(raw: Any) -> str:
    text = str(raw or "")[:4096]
    reasons = ("BadJwtToken", "BadVapidPublicKey", "VapidPkHashMismatch", "ExpiredToken", "Unregistered", "BadDeviceToken", "TooManyRequests", "UnauthorizedRegistration", "InvalidRegistration", "NotRegistered")
    codes = re.findall(r"(?<![A-Za-z0-9])[45][0-9]{2}(?![A-Za-z0-9])", text)
    reason = next((r for r in reasons if re.search(r"\b" + r + r"\b", text)), "")
    if reason:
        return " ".join(([codes[0]] if codes else []) + [reason])
    if text == "ok":
        return "ok"
    if text == PUSH_DISABLED_REASON:
        return PUSH_DISABLED_REASON
    return "push request failed (response details redacted)"


def send_push(
    subscription: Dict[str, str],
    payload_obj: Dict[str, Any],
    vapid: Dict[str, str],
    *,
    urgency: str = "normal",
    ttl: int = 86400,
    timeout: int = 12,
) -> Tuple[int, str]:
    """Send one encrypted Web Push notification. Returns (http_status, detail)."""
    if not CRYPTO_AVAILABLE:
        return 0, PUSH_DISABLED_REASON
    endpoint = subscription["endpoint"]
    raw_payload = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    body = encrypt_payload_aes128gcm(raw_payload, subscription["p256dh"], subscription["auth"])
    jwt = build_vapid_jwt(endpoint, vapid)
    urg_hdr = "high" if str(urgency or "").strip().lower() in ("urgent", "high") else "normal"
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Encoding": "aes128gcm",
            "TTL": str(ttl),
            "Urgency": urg_hdr,
            "Authorization": f"vapid t={jwt}, k={vapid['public_b64u']}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, "ok"
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:160]
        except Exception:
            pass
        return exc.code, detail or str(exc)
    except Exception as exc:
        return 0, str(exc)[:160]


# 'quiet_held' (HS327) is terminal: a push quiet hours hold (see fyi_quiet_hold) is recorded and never sent.
PUSH_DELIVERY_STATES = (
    "deferred_in_app", "in_app_acked", "sending", "sending_fallback", "pushed", "failed", "uncertain", "quiet_held",
)
_PUSH_DELIVERY_COLUMNS = (
    "event_key, code, endpoint, title, body, urgency, state, created_at, "
    "fallback_after, claimed_at, attempts, last_error, acked_at, pushed_at"
)


def _push_deliveries_ddl(table: str, *, if_not_exists: bool = False) -> str:
    states = ", ".join(f"'{st}'" for st in PUSH_DELIVERY_STATES)
    return f"""
        CREATE TABLE {"IF NOT EXISTS " if if_not_exists else ""}{table} (
            event_key TEXT NOT NULL,
            code TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            urgency TEXT NOT NULL DEFAULT 'normal',
            state TEXT NOT NULL CHECK(state IN ({states})),
            created_at REAL NOT NULL,
            fallback_after REAL,
            claimed_at REAL,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            acked_at REAL,
            pushed_at REAL,
            PRIMARY KEY (event_key, endpoint)
        )
    """


def ensure_push_table(conn: sqlite3.Connection) -> None:
    """Create and atomically migrate push tables under a serialized IMMEDIATE transaction."""
    own_tx = not conn.in_transaction
    if own_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS push_subs (
                endpoint TEXT PRIMARY KEY,
                p256dh TEXT NOT NULL,
                auth TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS push_presence (
                endpoint TEXT PRIMARY KEY,
                visible INTEGER NOT NULL DEFAULT 0,
                last_seen_at REAL NOT NULL
            )
            """
        )
        conn.execute(_push_deliveries_ddl("push_deliveries", if_not_exists=True))
        # Re-check inside BEGIN IMMEDIATE so concurrent startup (desk-deck + desk-drain) migrates atomically once
        pd_sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='push_deliveries'").fetchone()
        old_sql = (pd_sql[0] or "") if pd_sql else ""
        if old_sql and any(f"'{st}'" not in old_sql for st in PUSH_DELIVERY_STATES):
            conn.execute("DROP TABLE IF EXISTS push_deliveries_v2")
            conn.execute(_push_deliveries_ddl("push_deliveries_v2"))
            if "event_key" in old_sql:
                # Only the state CHECK grew (e.g. HS327 'quiet_held'): copy every row exactly.
                conn.execute(f"INSERT INTO push_deliveries_v2({_PUSH_DELIVERY_COLUMNS}) SELECT {_PUSH_DELIVERY_COLUMNS} FROM push_deliveries")
            else:
                conn.execute(
                    f"""
                    INSERT INTO push_deliveries_v2({_PUSH_DELIVERY_COLUMNS})
                    SELECT
                        CASE WHEN urgency = 'urgent' THEN code || ':urgent' ELSE code || ':new' END,
                        code, endpoint, title, body, urgency, state, created_at,
                        fallback_after, NULL, CASE WHEN state IN ('pushed', 'failed', 'sending_fallback') THEN 1 ELSE 0 END,
                        NULL, acked_at, pushed_at
                    FROM push_deliveries
                    """
                )
            conn.execute("DROP TABLE push_deliveries")
            conn.execute("ALTER TABLE push_deliveries_v2 RENAME TO push_deliveries")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_push_deliveries_state_fb ON push_deliveries(state, fallback_after)")
        if own_tx:
            conn.execute("COMMIT")
    except Exception:
        if own_tx and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def make_event_key(code: str, urgency: str = "normal", event_key: str = "") -> str:
    explicit = str(event_key or "").strip()
    if explicit:
        return explicit[:120]
    norm = str(code or "").strip().upper()
    if not norm:
        return ""
    return f"{norm}:urgent" if str(urgency or "").lower() == "urgent" else f"{norm}:new"


def prune_old_deliveries(
    conn: sqlite3.Connection,
    *,
    retention_days: int = DELIVERY_RETENTION_DAYS,
    now_ts: Optional[float] = None,
) -> int:
    """Expire old terminal notification delivery records and stale presence rows."""
    ensure_push_table(conn)
    now = time.time() if now_ts is None else float(now_ts)
    cutoff = now - max(1, int(retention_days)) * 86400.0
    with conn:
        cur = conn.execute(
            """
            DELETE FROM push_deliveries
            WHERE state IN ('pushed', 'in_app_acked', 'failed', 'uncertain', 'quiet_held')
              AND created_at < ?
            """,
            (cutoff,),
        )
        conn.execute("DELETE FROM push_presence WHERE last_seen_at < ?", (cutoff,))
    return cur.rowcount


def save_subscription(conn: sqlite3.Connection, endpoint: str, p256dh: str, auth: str, now_iso: str) -> None:
    ensure_push_table(conn)
    with conn:
        conn.execute(
            """
            INSERT INTO push_subs(endpoint, p256dh, auth, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(endpoint) DO UPDATE SET p256dh = excluded.p256dh, auth = excluded.auth
            """,
            (endpoint, p256dh, auth, now_iso),
        )


def delete_subscription(conn: sqlite3.Connection, endpoint: str) -> None:
    ensure_push_table(conn)
    with conn:
        conn.execute("DELETE FROM push_subs WHERE endpoint = ?", (endpoint,))
        conn.execute("DELETE FROM push_presence WHERE endpoint = ?", (endpoint,))
        conn.execute("DELETE FROM push_deliveries WHERE endpoint = ? AND state = 'deferred_in_app'", (endpoint,))


def update_presence(
    conn: sqlite3.Connection,
    endpoint: str,
    *,
    visible: bool,
    now_ts: Optional[float] = None,
    _ensure: bool = True,
) -> bool:
    """Record per-device authenticated foreground presence (strictly scoped to one subscribed endpoint)."""
    if _ensure:
        ensure_push_table(conn)
    ep = str(endpoint or "").strip()
    if not ep:
        return False
    exists = conn.execute("SELECT 1 FROM push_subs WHERE endpoint = ?", (ep,)).fetchone()
    if exists is None:
        return False
    now = time.time() if now_ts is None else float(now_ts)
    with conn:
        conn.execute(
            """
            INSERT INTO push_presence(endpoint, visible, last_seen_at)
            VALUES (?, ?, ?)
            ON CONFLICT(endpoint) DO UPDATE SET visible = excluded.visible, last_seen_at = excluded.last_seen_at
            """,
            (ep, int(bool(visible)), now),
        )
        # If this device just left foreground, make any unacked deferred items eligible for immediate fallback push
        if not visible:
            conn.execute(
                "UPDATE push_deliveries SET fallback_after = ? WHERE endpoint = ? AND state = 'deferred_in_app' AND (fallback_after IS NULL OR fallback_after > ?)",
                (now, ep, now),
            )
    return True


def flush_presence_heartbeats(conn: sqlite3.Connection, beats: Dict[str, float]) -> int:
    """Write coalesced visible=1 heartbeats {endpoint: last_seen_at} in one transaction.

    A row only moves forward in time, so a late flush can never overwrite a newer write-through
    (e.g. a hidden report), and endpoints unsubscribed meanwhile get no presence row.
    """
    if not beats:
        return 0
    written = 0
    with conn:
        for ep, ts in beats.items():
            cur = conn.execute(
                """
                INSERT INTO push_presence(endpoint, visible, last_seen_at)
                SELECT ?, 1, ? WHERE EXISTS (SELECT 1 FROM push_subs WHERE endpoint = ?)
                ON CONFLICT(endpoint) DO UPDATE SET visible = excluded.visible, last_seen_at = excluded.last_seen_at
                WHERE excluded.last_seen_at > push_presence.last_seen_at
                """,
                (ep, float(ts), ep),
            )
            written += cur.rowcount
    return written


def is_endpoint_foreground(
    conn: sqlite3.Connection,
    endpoint: str,
    *,
    now_ts: Optional[float] = None,
    fresh_seconds: float = PRESENCE_FRESH_SECONDS,
    _ensure: bool = True,
) -> bool:
    """Return True ONLY if THIS exact endpoint reported visible=1 within fresh_seconds (stale -> False)."""
    if _ensure:
        ensure_push_table(conn)
    row = conn.execute(
        "SELECT visible, last_seen_at FROM push_presence WHERE endpoint = ?",
        (str(endpoint or "").strip(),),
    ).fetchone()
    if row is None or int(row[0]) != 1:
        return False
    now = time.time() if now_ts is None else float(now_ts)
    age = now - float(row[1])
    return -5.0 <= age <= float(fresh_seconds)


def list_pending_in_app(
    conn: sqlite3.Connection,
    endpoint: str,
    *,
    limit: int = 5,
    _ensure: bool = True,
) -> List[Dict[str, Any]]:
    """Return unacked foreground-deferred ordinary notifications for THIS exact endpoint."""
    if _ensure:
        ensure_push_table(conn)
    ep = str(endpoint or "").strip()
    if not ep:
        return []
    rows = conn.execute(
        """
        SELECT event_key, code, title, body, urgency, created_at
        FROM push_deliveries
        WHERE endpoint = ? AND state = 'deferred_in_app'
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (ep, max(1, int(limit))),
    ).fetchall()
    return [
        {"event_key": r[0], "code": r[1], "title": r[2], "body": r[3], "urgency": r[4], "created_at": r[5]}
        for r in rows
    ]


def ack_in_app(
    conn: sqlite3.Connection,
    endpoint: str,
    event_keys: List[str],
    *,
    now_ts: Optional[float] = None,
    _ensure: bool = True,
) -> int:
    """Acknowledge in-app toast display strictly by exact (event_key, endpoint) so newer events are never cancelled."""
    if _ensure:
        ensure_push_table(conn)
    ep = str(endpoint or "").strip()
    clean_keys = [str(k or "").strip() for k in (event_keys or []) if str(k or "").strip()]
    if not ep or not clean_keys:
        return 0
    now = time.time() if now_ts is None else float(now_ts)
    acked = 0
    with conn:
        for evk in clean_keys:
            cur = conn.execute(
                """
                UPDATE push_deliveries
                SET state = 'in_app_acked', acked_at = ?
                WHERE event_key = ? AND endpoint = ? AND state = 'deferred_in_app'
                """,
                (now, evk, ep),
            )
            acked += cur.rowcount
    return acked


def _dispatch_batch(
    jobs: List[Tuple[Dict[str, str], Dict[str, Any], str]],
    vapid: Dict[str, str],
    sender_fn,
) -> List[Tuple[int, str, Optional[str]]]:
    """Dispatch claimed push jobs with bounded concurrency (synchronous for single job)."""
    def _one(job: Tuple[Dict[str, str], Dict[str, Any], str]) -> Tuple[int, str, Optional[str]]:
        sub, payload, urgency = job
        try:
            st, detail = sender_fn(sub, payload, vapid, urgency=urgency)
            return int(st), str(detail or ""), None
        except Exception as exc:
            return 0, "", f"send exception: {str(exc)[:160]}"

    if len(jobs) <= 1:
        return [_one(j) for j in jobs]
    with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
        return list(pool.map(_one, jobs))


def flush_due_fallbacks(
    conn: sqlite3.Connection,
    *,
    vapid_path: Path = DEFAULT_VAPID_PATH,
    sender_fn=send_push,
    now_ts: Optional[float] = None,
    claim_stale_seconds: float = CLAIM_STALE_SECONDS,
    max_attempts: int = MAX_PUSH_ATTEMPTS,
) -> Dict[str, int]:
    """Send due foreground fallbacks, retry due known HTTP failures (bounded), and recover abandoned claims.

    Timing: foreground rows become eligible after IN_APP_FALLBACK_SECONDS (18s); live desk-deck checks
    every FALLBACK_SWEEP_INTERVAL_SECONDS (5s) while idle (desk-drain.timer 30s backup), and actual
    delivery time also includes the push gateway request (bounded by send_push timeout=15s).
    Abandoned in-flight claims (sending/sending_fallback older than claim_stale_seconds) move to visible
    'uncertain' receipts instead of hanging forever or blindly double-sending.
    """
    ensure_push_table(conn)
    if not CRYPTO_AVAILABLE and sender_fn is send_push:
        return {"sent": 0, "pruned": 0, "failed": 0, "uncertain": 0, "recovered_uncertain": 0}
    now = time.time() if now_ts is None else float(now_ts)
    stale_cutoff = now - float(claim_stale_seconds)
    cap_attempts = max(1, int(max_attempts))
    claimed: List[Tuple[str, str, str, str, str, str, str, str, int]] = []
    recovered_uncertain = 0
    quiet_held = 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        # 1. Recover abandoned claims from crashed workers into visible 'uncertain' receipts
        rec_cur = conn.execute(
            """
            UPDATE push_deliveries
            SET state = 'uncertain',
                last_error = COALESCE(last_error, 'abandoned push claim recovered; delivery uncertain')
            WHERE state IN ('sending', 'sending_fallback')
              AND (claimed_at IS NULL OR claimed_at <= ?)
            """,
            (stale_cutoff,),
        )
        recovered_uncertain = rec_cur.rowcount

        # 2. Atomically claim due foreground-deferred rows AND due retryable HTTP failures before network I/O
        rows = conn.execute(
            """
            SELECT d.event_key, d.code, d.endpoint, d.title, d.body, d.urgency, s.p256dh, s.auth, d.state, d.attempts
            FROM push_deliveries d
            JOIN push_subs s ON s.endpoint = d.endpoint
            WHERE (
                d.state = 'deferred_in_app' AND d.fallback_after IS NOT NULL AND d.fallback_after <= ?
            ) OR (
                d.state = 'failed' AND d.attempts < ? AND (d.fallback_after IS NULL OR d.fallback_after <= ?)
            )
            ORDER BY d.created_at ASC
            """,
            (now, cap_attempts, now),
        ).fetchall()
        for r in rows:
            if fyi_quiet_hold(conn, r[1], r[5], now_ts=now):
                cur = conn.execute(
                    """
                    UPDATE push_deliveries
                    SET state = 'quiet_held', claimed_at = NULL, fallback_after = NULL, last_error = NULL
                    WHERE event_key = ? AND endpoint = ? AND state = ?
                    """,
                    (r[0], r[2], r[8]),
                )
                if cur.rowcount == 1:
                    quiet_held += 1
                continue
            next_state = "sending_fallback" if r[8] == "deferred_in_app" else "sending"
            next_attempts = int(r[9] or 0) + 1
            cur = conn.execute(
                """
                UPDATE push_deliveries
                SET state = ?, claimed_at = ?, attempts = ?
                WHERE event_key = ? AND endpoint = ? AND state = ?
                """,
                (next_state, now, next_attempts, r[0], r[2], r[8]),
            )
            if cur.rowcount == 1:
                claimed.append((r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], next_attempts))
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise

    sent = pruned = failed = uncertain = 0
    if claimed:
        vapid = ensure_vapid_keys(vapid_path)
        jobs = [
            (
                {"endpoint": ep, "p256dh": p256dh, "auth": auth},
                {"title": title[:100], "body": body[:200], "code": code, "url": f"/?card={code}" if code else "/"},
                _transport_urgency(conn, code, urgency),
            )
            for _evk, code, ep, title, body, urgency, p256dh, auth, _att in claimed
        ]
        outcomes = _dispatch_batch(jobs, vapid, sender_fn)
        for (evk, _code, ep, _t, _b, _u, _p, _a, att), (status, detail, exc_err) in zip(claimed, outcomes):
            if exc_err is not None or status == 0:
                # Transport exceptions / timeouts (status == 0) have ambiguous delivery outcome -> uncertain (no blind replay)
                err_txt = exc_err or f"transport error/timeout: {detail[:140]}"
                with conn:
                    conn.execute(
                        "UPDATE push_deliveries SET state = 'uncertain', claimed_at = NULL, last_error = ? WHERE event_key = ? AND endpoint = ?",
                        (err_txt, evk, ep),
                    )
                uncertain += 1
            elif 200 <= status < 300:
                with conn:
                    conn.execute(
                        "UPDATE push_deliveries SET state = 'pushed', pushed_at = ?, claimed_at = NULL, fallback_after = NULL, last_error = NULL WHERE event_key = ? AND endpoint = ?",
                        (now, evk, ep),
                    )
                sent += 1
            elif status in (404, 410):
                delete_subscription(conn, ep)
                with conn:
                    conn.execute("DELETE FROM push_deliveries WHERE event_key = ? AND endpoint = ?", (evk, ep))
                pruned += 1
            else:
                next_retry = now + RETRY_BACKOFF_SECONDS * max(1, att) if att < cap_attempts else None
                with conn:
                    conn.execute(
                        "UPDATE push_deliveries SET state = 'failed', claimed_at = NULL, fallback_after = ?, last_error = ? WHERE event_key = ? AND endpoint = ?",
                        (next_retry, f"HTTP {status}: {detail[:140]}", evk, ep),
                    )
                failed += 1
    prune_old_deliveries(conn, now_ts=now)
    return {
        "sent": sent,
        "pruned": pruned,
        "failed": failed,
        "uncertain": uncertain,
        "recovered_uncertain": recovered_uncertain,
        "quiet_held": quiet_held,
    }


def _is_urgent(value: Any) -> bool:
    return str(value or "").strip().lower() == "urgent"


def _transport_urgency(conn: sqlite3.Connection, code: str, urgency: str = "normal") -> str:
    """Resolve the Web Push HTTP Urgency value without changing stored card urgency or quiet-hours rules.

    Urgent pushes stay 'urgent' (Urgency: high). Decision and Action cards also use 'high' transport
    urgency so push gateways deliver them right away instead of batching them as 'normal'. Plain FYI
    notices, non-urgent alerts without options, and unknown cards keep the caller's urgency.
    """
    if _is_urgent(urgency):
        return "urgent"
    norm_code = str(code or "").strip().upper()
    if not norm_code:
        return urgency
    try:
        row = conn.execute(
            "SELECT kind, urgency, options_json, alert_key FROM items WHERE code = ?",
            (norm_code,),
        ).fetchone()
    except sqlite3.Error:
        return urgency
    if row is None:
        return urgency
    kind = str(row[0] or "").strip().lower()
    try:
        options = json.loads(row[2] or "[]")
    except (TypeError, ValueError):
        options = []
    if steer_config.is_plain_fyi(kind, options, row[1], row[3]):
        return urgency
    if kind in ("question", "decision", "approval", "action") or bool(options):
        return "high"
    return urgency


def fyi_quiet_hold(conn: sqlite3.Connection, code: str, urgency: str = "normal", *, now_ts: Optional[float] = None) -> bool:
    """HS327: True when quiet hours hold this card's push: now is inside the window and the card is in scope.

    Scope "fyi" holds plain FYI notices only; scope "non_urgent" holds every card that is not urgent. The push is
    urgent, and never held, when the caller's urgency, the card's urgency or an alert card's severity says so.
    Fails open: an unknown card, a missing items/meta table, unreadable options or a bad timezone means push
    normally.
    """
    norm_code = str(code or "").strip().upper()
    if not norm_code or _is_urgent(urgency):
        return False
    try:
        row = conn.execute(
            "SELECT kind, urgency, options_json, alert_key, alert_meta_json FROM items WHERE code = ?", (norm_code,)
        ).fetchone()
        meta = conn.execute("SELECT value FROM meta WHERE key = ?", (steer_config.FYI_QUIET_META_KEY,)).fetchone()
    except sqlite3.Error:
        return False
    if row is None:
        return False
    try:
        options = json.loads(row[2] or "[]")
        alert_meta = json.loads(row[4] or "{}")
    except (TypeError, ValueError):
        return False
    if not isinstance(alert_meta, dict) or _is_urgent(alert_meta.get("severity")):
        return False
    prefs = steer_config.load_fyi_quiet_hours(meta[0] if meta else None)
    if not prefs["enabled"]:
        return False
    if not steer_config.should_hold_for_quiet_hours(row[0], options, row[1], row[3], scope=prefs["scope"]):
        return False
    try:
        from zoneinfo import ZoneInfo

        local = datetime.fromtimestamp(time.time() if now_ts is None else float(now_ts), ZoneInfo(prefs["timezone"]))
    except Exception:
        return False
    return steer_config.in_quiet_window(local.hour, prefs["start_hour"], prefs["end_hour"])


def notify_all(
    conn: sqlite3.Connection,
    title: str,
    body: str,
    *,
    code: str = "",
    event_key: str = "",
    urgency: str = "normal",
    vapid_path: Path = DEFAULT_VAPID_PATH,
    sender_fn=send_push,
    now_ts: Optional[float] = None,
    fallback_seconds: float = IN_APP_FALLBACK_SECONDS,
    max_attempts: int = MAX_PUSH_ATTEMPTS,
) -> Dict[str, int]:
    """Deliver per-device notifications keyed by notification event with atomic claim-before-send.

    - Ordinary events defer to in-app toast when THAT device is freshly foregrounded (Apple compliance).
    - Urgent events, backgrounded/stale devices, and retryable failures claim a 'sending' row BEFORE
      network I/O so concurrent callers cannot double-send.
    - Completed deliveries ('pushed', 'in_app_acked'), active/in-flight rows, and 'uncertain' rows
      dedupe for that event_key; retryable 'failed' rows retry up to max_attempts.
    - HS327: a card quiet hours hold (a plain FYI, or anything not urgent under scope "non_urgent") records a
      terminal 'quiet_held' row per device and sends nothing, now or later; the card itself stays on the deck
      (see fyi_quiet_hold).
    """
    ensure_push_table(conn)
    if not CRYPTO_AVAILABLE and sender_fn is send_push:
        return {"sent": 0, "pruned": 0, "failed": 0, "deferred": 0, "deduped": 0, "uncertain": 0, "quiet_held": 0, "disabled": 1}
    rows = conn.execute("SELECT endpoint, p256dh, auth FROM push_subs").fetchall()
    if not rows:
        return {"sent": 0, "pruned": 0, "failed": 0, "deferred": 0, "deduped": 0, "uncertain": 0, "quiet_held": 0}
    now = time.time() if now_ts is None else float(now_ts)
    norm_code = str(code or "").strip().upper()
    evk = make_event_key(norm_code, urgency=urgency, event_key=event_key)
    payload = {
        "title": title[:100],
        "body": body[:200],
        "code": norm_code,
        "url": f"/?card={norm_code}" if norm_code else "/",
    }
    sent = pruned = failed = deferred = deduped = uncertain = quiet_held = 0
    cap_attempts = max(1, int(max_attempts))
    to_send: List[Tuple[Dict[str, str], str, int]] = []

    # 1. Atomically decide/claim EVERY target endpoint BEFORE performing any Web Push network call
    conn.execute("BEGIN IMMEDIATE")
    try:
        hold = bool(evk) and fyi_quiet_hold(conn, norm_code, urgency, now_ts=now)
        for r in rows:
            sub = {"endpoint": r[0], "p256dh": r[1], "auth": r[2]}
            ep = sub["endpoint"]
            if evk:
                existing = conn.execute(
                    "SELECT state, attempts FROM push_deliveries WHERE event_key = ? AND endpoint = ?",
                    (evk, ep),
                ).fetchone()
                if existing is not None:
                    ex_state, ex_attempts = existing[0], int(existing[1] or 0)
                    if ex_state == "failed" and ex_attempts < cap_attempts:
                        if hold:
                            cur = conn.execute(
                                """
                                UPDATE push_deliveries
                                SET state = 'quiet_held', claimed_at = NULL, fallback_after = NULL, last_error = NULL
                                WHERE event_key = ? AND endpoint = ? AND state = 'failed'
                                """,
                                (evk, ep),
                            )
                            if cur.rowcount == 1:
                                quiet_held += 1
                            else:
                                deduped += 1
                            continue
                        next_att = ex_attempts + 1
                        cur = conn.execute(
                            """
                            UPDATE push_deliveries
                            SET state = 'sending', claimed_at = ?, attempts = ?,
                                title = ?, body = ?, urgency = ?
                            WHERE event_key = ? AND endpoint = ? AND state = 'failed'
                            """,
                            (now, next_att, title[:100], body[:200], urgency, evk, ep),
                        )
                        if cur.rowcount == 1:
                            to_send.append((sub, evk, next_att))
                        else:
                            deduped += 1
                    elif ex_state == "deferred_in_app" and hold:
                        cur = conn.execute(
                            """
                            UPDATE push_deliveries
                            SET state = 'quiet_held', claimed_at = NULL, fallback_after = NULL, last_error = NULL
                            WHERE event_key = ? AND endpoint = ? AND state = 'deferred_in_app'
                            """,
                            (evk, ep),
                        )
                        if cur.rowcount == 1:
                            quiet_held += 1
                        else:
                            deduped += 1
                    else:
                        deduped += 1
                    continue

                if hold:
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO push_deliveries(
                            event_key, code, endpoint, title, body, urgency, state, created_at, attempts
                        ) VALUES (?, ?, ?, ?, ?, ?, 'quiet_held', ?, 0)
                        """,
                        (evk, norm_code, ep, title[:100], body[:200], urgency, now),
                    )
                    if cur.rowcount == 1:
                        quiet_held += 1
                    else:
                        deduped += 1
                    continue

                if urgency != "urgent" and is_endpoint_foreground(conn, ep, now_ts=now, _ensure=False):
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO push_deliveries(
                            event_key, code, endpoint, title, body, urgency, state, created_at, fallback_after, attempts
                        ) VALUES (?, ?, ?, ?, ?, ?, 'deferred_in_app', ?, ?, 0)
                        """,
                        (evk, norm_code, ep, title[:100], body[:200], urgency, now, now + float(fallback_seconds)),
                    )
                    if cur.rowcount == 1:
                        deferred += 1
                    else:
                        deduped += 1
                    continue

                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO push_deliveries(
                        event_key, code, endpoint, title, body, urgency, state, created_at, claimed_at, attempts
                    ) VALUES (?, ?, ?, ?, ?, ?, 'sending', ?, ?, 1)
                    """,
                    (evk, norm_code, ep, title[:100], body[:200], urgency, now, now),
                )
                if cur.rowcount == 1:
                    to_send.append((sub, evk, 1))
                else:
                    deduped += 1
            else:
                to_send.append((sub, "", 1))
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise

    # 2. Dispatch network pushes strictly for rows we atomically claimed (bounded concurrency across devices)
    if to_send:
        vapid = ensure_vapid_keys(vapid_path)
        transport_urg = _transport_urgency(conn, norm_code, urgency)
        jobs = [(sub, payload, transport_urg) for sub, _evk, _att in to_send]
        outcomes = _dispatch_batch(jobs, vapid, sender_fn)
        for (sub, row_evk, att), (status, detail, exc_err) in zip(to_send, outcomes):
            ep = sub["endpoint"]
            if exc_err is not None or status == 0:
                if row_evk:
                    err_txt = exc_err or f"transport error/timeout: {detail[:140]}"
                    with conn:
                        conn.execute(
                            "UPDATE push_deliveries SET state = 'uncertain', claimed_at = NULL, last_error = ? WHERE event_key = ? AND endpoint = ?",
                            (err_txt, row_evk, ep),
                        )
                uncertain += 1
            elif 200 <= status < 300:
                if row_evk:
                    with conn:
                        conn.execute(
                            "UPDATE push_deliveries SET state = 'pushed', pushed_at = ?, claimed_at = NULL, fallback_after = NULL, last_error = NULL WHERE event_key = ? AND endpoint = ?",
                            (now, row_evk, ep),
                        )
                sent += 1
            elif status in (404, 410):
                delete_subscription(conn, ep)
                if row_evk:
                    with conn:
                        conn.execute("DELETE FROM push_deliveries WHERE event_key = ? AND endpoint = ?", (row_evk, ep))
                pruned += 1
            else:
                if row_evk:
                    next_retry = now + RETRY_BACKOFF_SECONDS * max(1, att) if att < cap_attempts else None
                    with conn:
                        conn.execute(
                            "UPDATE push_deliveries SET state = 'failed', claimed_at = NULL, fallback_after = ?, last_error = ? WHERE event_key = ? AND endpoint = ?",
                            (next_retry, f"HTTP {status}: {detail[:140]}", row_evk, ep),
                        )
                failed += 1
    return {
        "sent": sent,
        "pruned": pruned,
        "failed": failed,
        "deferred": deferred,
        "deduped": deduped,
        "uncertain": uncertain,
        "quiet_held": quiet_held,
    }
