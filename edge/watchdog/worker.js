// Steer outage watchdog: a thin Cloudflare Worker that notices when a home Steer host goes quiet.
//
// The home host POSTs a signed heartbeat every 60s: {host_id, boot_id, seq, deck_ok, sent_at, nonce}.
// A 1-minute cron marks the host `down` after OUTAGE_THRESHOLD_SEC of silence; a live host reporting
// deck_ok=false for long enough becomes `unhealthy`. Each state transition commits its Web Push rows in
// the same D1 batch as the state change, and the cron drains them with retries. No card content, ever.
//
// Routes:
//   POST /heartbeat            HMAC-signed beat from the one configured host
//   GET  /status               safe metadata; admin bearer token or HMAC-signed timestamp
//   POST /admin/subscriptions  admin bearer token; replace the push subscription set (max 4)
//   POST /admin/test-push      admin bearer token; queue a fixed test notification

import {
  WebPushError,
  b64uDecode,
  b64uEncode,
  buildPushRequest,
  concatBytes,
  decodeSubscriptionKeys,
  importVapidKeys,
  sha256,
  topicForTag,
} from "./webpush_cf.js";

const ENC = new TextEncoder();
const SIG_PREFIX = "steer-watchdog-v1\n";

export const LIMITS = Object.freeze({
  heartbeatBytes: 4096,
  adminBytes: 8192,
  clockSkewSec: 90,
  nonceTtlSec: 300,
  maxSubscriptions: 4,
  maxEndpointChars: 1024,
  maxPushesPerTick: 8,
  maxAttempts: 5,
  pushTimeoutMs: 4000,
  pushResponseBytes: 2048,
  leaseSec: 60,
  inFlightGuardSec: 10,
  backoffBaseSec: 60,
  backoffMaxSec: 900,
  retentionSec: 7 * 86400,
  minUnhealthyBeats: 2,
});

export const PUSH_TTL = Object.freeze({ down: 300, unhealthy: 300, up: 600, test: 60 });

// Exact host or dot-boundary subdomain of a real Web Push service. Nothing else is ever fetched.
export const PUSH_HOST_SUFFIXES = Object.freeze([
  "push.apple.com",
  "fcm.googleapis.com",
  "updates.push.services.mozilla.com",
  "push.services.mozilla.com",
  "notify.windows.com",
]);

const HOST_ID_RE = /^[a-z0-9][a-z0-9-]{0,62}$/;
const BOOT_ID_RE = /^[A-Za-z0-9-]{8,64}$/;
const NONCE_RE = /^[A-Za-z0-9_-]{16,64}$/;
const RETRY_NONCE_RE = /^r([12])_[A-Za-z0-9_-]{24}$/;
const SIG_RE = /^[A-Za-z0-9_-]{43}$/;
const KEY_ID_RE = /^sha256:[0-9a-f]{16}$/;
const BEAT_KEYS = ["boot_id", "deck_ok", "host_id", "nonce", "sent_at", "seq"];

class HttpError extends Error {
  constructor(status, code, extra) {
    super(code);
    this.status = status;
    this.code = code;
    this.extra = extra;
  }
}

class ConfigError extends Error {}

function json(status, obj) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

function randomId(bytes = 8) {
  return Array.from(crypto.getRandomValues(new Uint8Array(bytes)), b => b.toString(16).padStart(2, "0")).join("");
}

function intVar(raw, fallback, min, max) {
  if (raw === undefined || raw === null || raw === "") return fallback;
  const n = Number(raw);
  if (!Number.isInteger(n) || n < min || n > max) throw new ConfigError("threshold out of range");
  return n;
}

export function loadConfig(env) {
  const hostId = String(env.WATCHDOG_HOST_ID || "");
  if (!HOST_ID_RE.test(hostId)) throw new ConfigError("WATCHDOG_HOST_ID missing or invalid");
  const heartbeatSecret = String(env.WATCHDOG_HEARTBEAT_SECRET || "");
  const adminToken = String(env.WATCHDOG_ADMIN_TOKEN || "");
  if (heartbeatSecret.length < 32) throw new ConfigError("WATCHDOG_HEARTBEAT_SECRET must be >= 32 chars");
  if (adminToken.length < 32) throw new ConfigError("WATCHDOG_ADMIN_TOKEN must be >= 32 chars");
  if (adminToken === heartbeatSecret) throw new ConfigError("admin token and heartbeat secret must differ");
  if (!env.DB) throw new ConfigError("D1 binding DB missing");
  return {
    db: env.DB,
    hostId,
    heartbeatSecret,
    adminToken,
    outageSec: intVar(env.OUTAGE_THRESHOLD_SEC, 300, 120, 3600),
    unhealthySec: intVar(env.UNHEALTHY_THRESHOLD_SEC, 120, 60, 3600),
  };
}

// One parsed+self-checked VAPID key per isolate: warm cron ticks skip the import (about 0.6 ms of CPU).
let vapidCache = null;

function loadVapid(env) {
  const cacheKey = [env.VAPID_PRIVATE_KEY, env.VAPID_PUBLIC_KEY, env.VAPID_SUBJECT].join("\n");
  if (!vapidCache || vapidCache.key !== cacheKey) {
    const entry = {
      key: cacheKey,
      promise: importVapidKeys({
        privateKey: env.VAPID_PRIVATE_KEY,
        publicKey: env.VAPID_PUBLIC_KEY || undefined,
        subject: env.VAPID_SUBJECT,
      }),
    };
    entry.promise.catch(() => {
      if (vapidCache === entry) vapidCache = null;
    });
    vapidCache = entry;
  }
  return vapidCache.promise;
}

// ---------------------------------------------------------------------------------------------
// Auth primitives

async function hmacKey(secret, usage) {
  return crypto.subtle.importKey("raw", ENC.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, [usage]);
}

// Signed bytes: "steer-watchdog-v1\n" + METHOD + "\n" + PATH + "\n" + (raw body | timestamp).
function signedBytes(head, tail) {
  return concatBytes(ENC.encode(SIG_PREFIX + head), typeof tail === "string" ? ENC.encode(tail) : tail);
}

/** HMAC-SHA256 over the domain-separated message; base64url, 43 chars. Mirrored by watchdog_heartbeat.py. */
export async function signMessage(secret, head, tail) {
  const sig = await crypto.subtle.sign("HMAC", await hmacKey(secret, "sign"), signedBytes(head, tail));
  return b64uEncode(new Uint8Array(sig));
}

async function verifySignature(secret, head, tail, sigB64u) {
  if (typeof sigB64u !== "string" || !SIG_RE.test(sigB64u)) return false;
  // crypto.subtle.verify compares the MAC in constant time.
  return crypto.subtle.verify("HMAC", await hmacKey(secret, "verify"), b64uDecode(sigB64u), signedBytes(head, tail));
}

/** Constant-time string equality: compare SHA-256 digests so neither content nor length leaks via timing. */
export async function safeEqual(a, b) {
  const [ha, hb] = await Promise.all([sha256(ENC.encode(String(a))), sha256(ENC.encode(String(b)))]);
  let diff = 0;
  for (let i = 0; i < ha.length; i++) diff |= ha[i] ^ hb[i];
  return diff === 0;
}

async function hasAdminBearer(request, cfg) {
  const hdr = request.headers.get("Authorization") || "";
  if (!hdr.startsWith("Bearer ")) return false;
  return safeEqual(hdr.slice(7).trim(), cfg.adminToken);
}

async function readBounded(request, max) {
  const len = request.headers.get("Content-Length");
  if (len !== null && (!/^\d{1,9}$/.test(len) || Number(len) > max)) throw new HttpError(413, "too_large");
  if (!request.body) return new Uint8Array(0);
  const reader = request.body.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.length;
    if (total > max) {
      await reader.cancel().catch(() => {});
      throw new HttpError(413, "too_large");
    }
    chunks.push(value);
  }
  const out = new Uint8Array(total);
  let off = 0;
  for (const c of chunks) {
    out.set(c, off);
    off += c.length;
  }
  return out;
}

function parseJsonBytes(bytes) {
  try {
    return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    throw new HttpError(400, "bad_json");
  }
}

export function parseBeat(bytes) {
  const obj = parseJsonBytes(bytes);
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) throw new HttpError(400, "bad_request");
  const keys = Object.keys(obj).sort();
  if (keys.length !== BEAT_KEYS.length || keys.some((k, i) => k !== BEAT_KEYS[i])) throw new HttpError(400, "bad_request");
  const ok =
    typeof obj.host_id === "string" && HOST_ID_RE.test(obj.host_id) &&
    typeof obj.boot_id === "string" && BOOT_ID_RE.test(obj.boot_id) &&
    Number.isSafeInteger(obj.seq) && obj.seq >= 1 &&
    typeof obj.deck_ok === "boolean" &&
    Number.isSafeInteger(obj.sent_at) && obj.sent_at > 1e9 && obj.sent_at < 1e11 &&
    typeof obj.nonce === "string" && NONCE_RE.test(obj.nonce);
  if (!ok) throw new HttpError(400, "bad_request");
  return obj;
}

// ---------------------------------------------------------------------------------------------
// Push endpoint allowlist (SSRF guard). Applied on subscription sync AND again before every fetch.

export function validatePushEndpoint(raw) {
  if (typeof raw !== "string" || raw.length === 0 || raw.length > LIMITS.maxEndpointChars) return null;
  let u;
  try {
    u = new URL(raw);
  } catch {
    return null;
  }
  if (u.protocol !== "https:" || u.username || u.password || u.port !== "" || u.hash) return null;
  const host = u.hostname.toLowerCase();
  if (!host || host.endsWith(".") || host.startsWith("[") || /^[0-9.]+$/.test(host)) return null;
  const suffix = PUSH_HOST_SUFFIXES.find(d => host === d || host.endsWith("." + d));
  if (!suffix) return null;
  if (u.search) {
    // Windows Notification Service is the one provider that carries its channel token in the query.
    const params = [...u.searchParams.keys()];
    if (suffix !== "notify.windows.com" || params.length !== 1 || params[0] !== "token") return null;
  }
  return u;
}

async function validateSubscription(entry) {
  if (!entry || typeof entry !== "object" || Array.isArray(entry)) return null;
  const url = validatePushEndpoint(entry.endpoint);
  if (!url || typeof entry.p256dh !== "string" || typeof entry.auth !== "string") return null;
  try {
    const { uaPublic } = decodeSubscriptionKeys(entry.p256dh, entry.auth);
    // Rejects points that are not on the curve.
    await crypto.subtle.importKey("raw", uaPublic, { name: "ECDH", namedCurve: "P-256" }, false, []);
  } catch {
    return null;
  }
  const subId = Array.from(await sha256(ENC.encode(url.href)), b => b.toString(16).padStart(2, "0")).join("").slice(0, 32);
  return { subId, endpoint: url.href, p256dh: entry.p256dh, auth: entry.auth };
}

// ---------------------------------------------------------------------------------------------
// Notification copy and queueing

function minutes(sec) {
  return Math.max(1, Math.round(sec / 60));
}

export function tagFor(hostId, incidentId) {
  return `steer-watchdog-${hostId}-${incidentId}`;
}

function copyFor(kind, sec, fromState) {
  const m = minutes(sec);
  if (kind === "down") return { title: "Your Steer computer is not answering", body: `Nothing heard from it for ${m} min, so your agents and cards are out of reach. Please check its power and internet.` };
  if (kind === "unhealthy") return { title: "Steer has stopped answering", body: `The computer is online, but Steer has not worked for ${m} min, so new cards cannot reach you. Please restart Steer on it.` };
  if (kind === "up" && fromState === "unhealthy") return { title: "Steer is working again", body: `It was out for ${m} min. Nothing for you to do.` };
  if (kind === "up") return { title: "Your Steer computer is back", body: `It was out of reach for ${m} min. Nothing for you to do.` };
  return { title: "Watchdog test", body: "Outage alerts can reach this device." };
}

const GUARD = "EXISTS (SELECT 1 FROM hosts h WHERE h.host_id = ?2 AND h.transition_id = ?10)";

/** Outage rows: one per active subscription, committed only if this writer's transition won the CAS. */
function queueOutageStmt(db, { pushPrefix, hostId, incidentId, kind, copy, now, transitionId }) {
  return db
    .prepare(
      `INSERT INTO pending_pushes (push_id, host_id, incident_id, kind, sub_id, tag, title, body, ttl_sec, attempts, next_attempt_at, created_at)
       SELECT ?1 || '-' || s.sub_id, ?2, ?3, ?4, s.sub_id, ?5, ?6, ?7, ?8, 0, ?9, ?9
       FROM subscriptions s
       WHERE s.disabled_at IS NULL AND ${GUARD}
       ORDER BY s.created_at LIMIT ?11`,
    )
    .bind(pushPrefix, hostId, incidentId, kind, tagFor(hostId, incidentId), copy.title, copy.body, PUSH_TTL[kind], now, transitionId, LIMITS.maxSubscriptions);
}

/**
 * Recovery rows go only to subscriptions that may have seen an alert for this incident (accepted or at
 * least attempted). An outage that was never announced is not followed by a confusing "back online".
 */
function queueRecoveryStmt(db, { pushPrefix, hostId, incidentId, copy, now, transitionId }) {
  return db
    .prepare(
      `INSERT INTO pending_pushes (push_id, host_id, incident_id, kind, sub_id, tag, title, body, ttl_sec, attempts, next_attempt_at, created_at)
       SELECT ?1 || '-' || p.sub_id, ?2, ?3, 'up', p.sub_id, ?5, ?6, ?7, ?8, 0, ?9, ?9
       FROM pending_pushes p JOIN subscriptions s ON s.sub_id = p.sub_id
       WHERE p.host_id = ?2 AND p.incident_id = ?3 AND p.kind IN ('down', 'unhealthy')
         AND (p.accepted_at IS NOT NULL OR p.attempts > 0) AND s.disabled_at IS NULL AND ${GUARD}
       GROUP BY p.sub_id`,
    )
    .bind(pushPrefix, hostId, incidentId, null, tagFor(hostId, incidentId), copy.title, copy.body, PUSH_TTL.up, now, transitionId);
}

/** Obsolete unsent alerts of KINDS for this incident stop being retried once state moves on. */
function supersedeStmt(db, { hostId, incidentId, kinds, now, transitionId }) {
  const kindList = kinds.map(k => `'${k}'`).join(", ");
  return db
    .prepare(
      `UPDATE pending_pushes SET superseded_at = ?1, next_attempt_at = NULL
       WHERE host_id = ?2 AND incident_id = ?3 AND kind IN (${kindList})
         AND accepted_at IS NULL AND superseded_at IS NULL AND ${GUARD}`,
    )
    .bind(now, hostId, incidentId, null, null, null, null, null, null, transitionId);
}

// ---------------------------------------------------------------------------------------------
// Heartbeat

/** Pure state decision for one authenticated, fresh beat against the stored host row. */
export function planBeat(row, beat, now, cfg) {
  if (row) {
    if (row.boot_id === beat.boot_id) {
      if (beat.seq <= row.last_seq) return { reject: "stale_seq" };
    } else if (beat.sent_at <= row.last_sent_at) {
      // A new session must also be newer than the last accepted beat; an old session's beat cannot win.
      return { reject: "stale_seq" };
    }
  }
  const wasDown = !row || row.state === "down";
  let failSince = null;
  let failBeats = 0;
  if (!beat.deck_ok) {
    failSince = !wasDown && row.deck_fail_since !== null ? row.deck_fail_since : now;
    const retryOffset = Number(RETRY_NONCE_RE.exec(beat.nonce)?.[1] || 0);
    const sampleSeq = beat.seq - retryOffset;
    // A lost reply can leave this invocation's sample already committed under an earlier seq.
    const counted = !wasDown && row.boot_id === beat.boot_id && sampleSeq > 0 && row.last_seq >= sampleSeq;
    failBeats = (!wasDown ? row.deck_fail_beats : 0) + (counted ? 0 : 1);
  }
  const unhealthy = !beat.deck_ok && failBeats >= LIMITS.minUnhealthyBeats && now - failSince >= cfg.unhealthySec;
  const target = unhealthy ? "unhealthy" : "up";
  return {
    from: row ? row.state : null,
    target,
    reboot: Boolean(row && row.boot_id !== beat.boot_id),
    failSince,
    failBeats,
  };
}

async function handleHeartbeat(request, cfg, now) {
  const raw = await readBounded(request, LIMITS.heartbeatBytes);
  const beat = parseBeat(raw);
  if (!(await verifySignature(cfg.heartbeatSecret, "POST\n/heartbeat\n", raw, request.headers.get("X-Watchdog-Signature")))) {
    throw new HttpError(401, "bad_sig");
  }
  if (beat.host_id !== cfg.hostId) throw new HttpError(403, "unknown_host");
  if (Math.abs(now - beat.sent_at) > LIMITS.clockSkewSec) {
    // Authenticated but out of the window: report it distinctly so the sender blames its clock, not power.
    throw new HttpError(401, "clock_skew", { server_time: now });
  }

  const db = cfg.db;
  const row = await db.prepare("SELECT * FROM hosts WHERE host_id = ?").bind(cfg.hostId).first();
  const plan = planBeat(row, beat, now, cfg);
  if (plan.reject) throw new HttpError(409, plan.reject);

  const stmts = [db.prepare("INSERT INTO nonces (nonce, expires_at) VALUES (?, ?)").bind(beat.nonce, now + LIMITS.nonceTtlSec)];
  const deckOk = beat.deck_ok ? 1 : 0;
  if (!row) {
    // First verified beat arms the watchdog. A fresh deploy never alerts before this.
    stmts.push(
      db
        .prepare(
          `INSERT INTO hosts (host_id, boot_id, last_seq, last_sent_at, last_beat_at, deck_ok, deck_fail_since, deck_fail_beats,
                              state, incident_id, state_changed_at, transition_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'up', NULL, ?, ?)`,
        )
        .bind(cfg.hostId, beat.boot_id, beat.seq, beat.sent_at, now, deckOk, plan.failSince, plan.failBeats, now, randomId()),
    );
    return commitBeat(db, stmts, 1, { state: "up", armed: true });
  }

  const changed = plan.target !== row.state;
  const transitionId = changed ? randomId() : row.transition_id;
  let incidentId = row.incident_id;
  if (changed && plan.target === "unhealthy") incidentId = randomId();
  stmts.push(
    db
      .prepare(
        `UPDATE hosts SET boot_id = ?, last_seq = ?, last_sent_at = ?, last_beat_at = ?, deck_ok = ?, deck_fail_since = ?,
                          deck_fail_beats = ?, state = ?, incident_id = ?, state_changed_at = ?, transition_id = ?
         WHERE host_id = ? AND state = ? AND transition_id = ? AND boot_id = ? AND last_seq = ?`,
      )
      .bind(
        beat.boot_id, beat.seq, beat.sent_at, now, deckOk, plan.failSince, plan.failBeats, plan.target, incidentId,
        changed ? now : row.state_changed_at, transitionId,
        cfg.hostId, row.state, row.transition_id, row.boot_id, row.last_seq,
      ),
  );
  if (changed) {
    const base = { pushPrefix: transitionId, hostId: cfg.hostId, incidentId, now, transitionId };
    if (plan.target === "unhealthy") {
      stmts.push(queueOutageStmt(db, { ...base, kind: "unhealthy", copy: copyFor("unhealthy", now - plan.failSince) }));
    } else if (incidentId) {
      // Recovery (down|unhealthy -> up): queue "back" for whoever may have been told, then retire unsent alerts.
      const copy = copyFor("up", now - row.state_changed_at, row.state);
      stmts.push(queueRecoveryStmt(db, { ...base, copy }));
      stmts.push(supersedeStmt(db, { ...base, kinds: ["down", "unhealthy"] }));
    }
  }
  return commitBeat(db, stmts, 1, { state: plan.target, reboot: plan.reboot || undefined });
}

async function commitBeat(db, stmts, casIndex, body) {
  let results;
  try {
    results = await db.batch(stmts);
  } catch (err) {
    const msg = String((err && err.message) || err);
    if (/UNIQUE constraint failed: nonces\.nonce/.test(msg)) throw new HttpError(409, "replay");
    if (/UNIQUE constraint failed: hosts\.host_id/.test(msg)) throw new HttpError(409, "conflict");
    throw err;
  }
  // A lost CAS race (cron transition or a concurrent beat) leaves the row untouched; the next beat retries.
  if (!results[casIndex] || results[casIndex].meta.changes !== 1) throw new HttpError(409, "conflict");
  return json(200, { ok: true, ...body });
}

// ---------------------------------------------------------------------------------------------
// Cron: silence detection, push drain, pruning

async function detectSilence(cfg, now, vapidKeyId) {
  const db = cfg.db;
  const row = await db.prepare("SELECT * FROM hosts WHERE host_id = ?").bind(cfg.hostId).first();
  if (!row) return { armed: false };
  const silent = now - row.last_beat_at;
  if ((row.state === "up" || row.state === "unhealthy") && silent >= cfg.outageSec) {
    const transitionId = randomId();
    // unhealthy -> down escalates the same incident (same tag, so the phone shows one notification).
    const incidentId = row.state === "unhealthy" && row.incident_id ? row.incident_id : randomId();
    const base = { pushPrefix: transitionId, hostId: cfg.hostId, incidentId, now, transitionId };
    const results = await db.batch([
      db
        .prepare(
          `UPDATE hosts SET state = 'down', incident_id = ?, state_changed_at = ?, transition_id = ?, last_cron_at = ?,
                            vapid_key_id = COALESCE(?, vapid_key_id), deck_fail_since = NULL, deck_fail_beats = 0
           WHERE host_id = ? AND state = ? AND transition_id = ? AND last_beat_at = ?`,
        )
        .bind(incidentId, now, transitionId, now, vapidKeyId, cfg.hostId, row.state, row.transition_id, row.last_beat_at),
      supersedeStmt(db, { ...base, kinds: ["unhealthy"] }),
      queueOutageStmt(db, { ...base, kind: "down", copy: copyFor("down", silent) }),
    ]);
    if (results[0].meta.changes === 1) return { armed: true, transition: `${row.state}->down`, queued: results[2].meta.changes };
  }
  await db
    .prepare("UPDATE hosts SET last_cron_at = ?, vapid_key_id = COALESCE(?, vapid_key_id) WHERE host_id = ?")
    .bind(now, vapidKeyId, cfg.hostId)
    .run();
  return { armed: true };
}

function backoffSec(attempts, retryAfter) {
  const base = Math.min(LIMITS.backoffBaseSec * 2 ** Math.max(0, attempts - 1), LIMITS.backoffMaxSec);
  if (Number.isFinite(retryAfter) && retryAfter > 0) return Math.max(base, Math.min(retryAfter, LIMITS.backoffMaxSec));
  return base;
}

async function discardBounded(resp) {
  if (!resp.body) return;
  const reader = resp.body.getReader();
  let n = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      n += value.length;
      if (n >= LIMITS.pushResponseBytes) {
        await reader.cancel();
        return;
      }
    }
  } catch {
    // Body errors do not change the push outcome; the status line already arrived.
  }
}

function classifyPushFetchError(err) {
  const name = err && typeof err.name === "string" ? err.name : "";
  if (name === "AbortError" || name === "TimeoutError") return "timeout";
  if (name === "TypeError") return "network";
  return "fetch_error";
}

async function sendOne(fetchImpl, row, vapid, nowSec, jwtCache, remainingTtl) {
  if (!validatePushEndpoint(row.endpoint)) return { status: 0, terminal: true };
  const ttl = Number.isFinite(remainingTtl) ? Math.floor(remainingTtl) : Math.floor(row.created_at + row.ttl_sec - nowSec);
  if (ttl <= 0) return { status: 0, terminal: true };
  const payload = { title: row.title, body: row.body, url: "/", code: row.tag };
  const urgency = row.kind === "down" || row.kind === "unhealthy" ? "high" : "normal";
  const { url, init } = await buildPushRequest(row, payload, vapid, {
    ttl: Math.max(1, ttl),
    urgency,
    topic: await topicForTag(row.tag),
    nowSec,
    jwtCache,
  });
  try {
    const resp = await fetchImpl(url, { ...init, signal: AbortSignal.timeout(LIMITS.pushTimeoutMs) });
    await discardBounded(resp);
    if (resp.status >= 300 && resp.status < 400) return { status: resp.status, terminal: true };
    const retryAfter = Number(resp.headers.get("Retry-After"));
    return { status: resp.status, retryAfter };
  } catch (err) {
    console.error("watchdog: push fetch failed:", classifyPushFetchError(err));
    return { status: 0 }; // timeout, DNS, TLS, or a redirect (redirect: "error")
  }
}

export async function drainPushes(cfg, now, vapid, fetchImpl) {
  const db = cfg.db;
  const { results: due } = await db
    .prepare(
      `SELECT p.push_id, p.kind, p.sub_id, p.tag, p.title, p.body, p.ttl_sec, p.attempts, p.created_at,
              s.endpoint, s.p256dh, s.auth, s.vapid_key_id AS sub_key_id, s.disabled_at
       FROM pending_pushes p JOIN subscriptions s ON s.sub_id = p.sub_id
       WHERE p.accepted_at IS NULL AND p.superseded_at IS NULL AND p.failed_at IS NULL
         AND p.next_attempt_at <= ?1
         AND NOT (p.kind = 'up' AND EXISTS (
           SELECT 1 FROM pending_pushes o
           WHERE o.host_id = p.host_id AND o.incident_id = p.incident_id AND o.sub_id = p.sub_id
             AND o.kind IN ('down', 'unhealthy') AND o.accepted_at IS NULL AND o.last_attempt_at > ?1 - ?2))
       ORDER BY p.next_attempt_at, p.created_at
       LIMIT ?3`,
    )
    .bind(now, LIMITS.inFlightGuardSec, LIMITS.maxPushesPerTick)
    .all();
  if (!due.length) return { sent: 0, accepted: 0 };

  const finals = [];
  const sendable = [];
  for (const row of due) {
    const remainingTtl = Math.floor(row.created_at + row.ttl_sec - now);
    if (row.disabled_at !== null || row.sub_key_id !== vapid.fingerprint) {
      // Subscription removed, or bound to a different VAPID key: a provider would reject it anyway.
      finals.push(
        db
          .prepare("UPDATE pending_pushes SET failed_at = ?, last_status = 0, next_attempt_at = NULL WHERE push_id = ? AND accepted_at IS NULL AND superseded_at IS NULL AND failed_at IS NULL")
          .bind(now, row.push_id),
      );
    } else if (remainingTtl <= 0 || row.attempts >= LIMITS.maxAttempts) {
      // Event age past ttl_sec, or a prior claimed lease already exhausted maxAttempts before finalization.
      finals.push(
        db
          .prepare("UPDATE pending_pushes SET failed_at = ?, last_status = COALESCE(last_status, 0), next_attempt_at = NULL WHERE push_id = ? AND accepted_at IS NULL AND superseded_at IS NULL AND failed_at IS NULL")
          .bind(now, row.push_id),
      );
    } else {
      sendable.push({ row, remainingTtl: Math.max(1, remainingTtl) });
    }
  }
  // Claim atomically with a lease, pre-dispatch attempt cap, and event-age guard so interrupted
  // finalization or overlapping cron ticks can never exceed maxAttempts or dispatch expired rows.
  const claims = sendable.length
    ? await db.batch(
        sendable.map(({ row }) =>
          db
            .prepare(
              `UPDATE pending_pushes SET attempts = attempts + 1, last_attempt_at = ?1, next_attempt_at = ?1 + ?2
               WHERE push_id = ?3 AND attempts = ?4 AND attempts < ?5
                 AND accepted_at IS NULL AND superseded_at IS NULL AND failed_at IS NULL
                 AND next_attempt_at IS NOT NULL AND (created_at + ttl_sec) > ?1`,
            )
            .bind(now, LIMITS.leaseSec, row.push_id, row.attempts, LIMITS.maxAttempts),
        ),
      )
    : [];
  const claimed = sendable.filter((_, i) => claims[i].meta.changes === 1);
  const jwtCache = new Map();
  const outcomes = await Promise.all(
    claimed.map(({ row, remainingTtl }) => sendOne(fetchImpl, row, vapid, now, jwtCache, remainingTtl)),
  );

  let accepted = 0;
  claimed.forEach(({ row }, i) => {
    const { status, retryAfter, terminal } = outcomes[i];
    const attempts = row.attempts + 1;
    if (status === 201 || status === 202) {
      accepted++;
      finals.push(db.prepare("UPDATE pending_pushes SET accepted_at = ?, last_status = ?, next_attempt_at = NULL WHERE push_id = ?").bind(now, status, row.push_id));
    } else if (status === 404 || status === 410) {
      finals.push(db.prepare("UPDATE pending_pushes SET failed_at = ?, last_status = ?, next_attempt_at = NULL WHERE push_id = ?").bind(now, status, row.push_id));
      finals.push(db.prepare("UPDATE subscriptions SET disabled_at = ? WHERE sub_id = ? AND disabled_at IS NULL").bind(now, row.sub_id));
    } else if (
      !terminal
      && (status === 0 || status === 429 || status >= 500)
      && attempts < LIMITS.maxAttempts
      && now + backoffSec(attempts, retryAfter) < row.created_at + row.ttl_sec
    ) {
      finals.push(
        db
          .prepare("UPDATE pending_pushes SET last_status = ?, next_attempt_at = ? WHERE push_id = ? AND accepted_at IS NULL AND superseded_at IS NULL AND failed_at IS NULL")
          .bind(status, now + backoffSec(attempts, retryAfter), row.push_id),
      );
    } else {
      finals.push(db.prepare("UPDATE pending_pushes SET failed_at = ?, last_status = ?, next_attempt_at = NULL WHERE push_id = ?").bind(now, status, row.push_id));
    }
  });
  if (finals.length) await db.batch(finals);
  return { sent: claimed.length, accepted };
}

async function prune(cfg, now) {
  const db = cfg.db;
  await db.batch([
    db.prepare("DELETE FROM nonces WHERE expires_at < ?").bind(now),
    db.prepare("DELETE FROM pending_pushes WHERE created_at < ? AND next_attempt_at IS NULL").bind(now - LIMITS.retentionSec),
  ]);
}

// ---------------------------------------------------------------------------------------------
// Admin + status

async function handleSubscriptions(request, cfg, env, now) {
  if (!(await hasAdminBearer(request, cfg))) throw new HttpError(401, "unauthorized");
  const body = parseJsonBytes(await readBounded(request, LIMITS.adminBytes));
  if (!body || typeof body !== "object" || !Array.isArray(body.subscriptions) || typeof body.vapid_key_id !== "string") {
    throw new HttpError(400, "bad_request");
  }
  if (body.subscriptions.length > LIMITS.maxSubscriptions) throw new HttpError(400, "too_many_subscriptions");
  if (!KEY_ID_RE.test(body.vapid_key_id)) throw new HttpError(400, "bad_vapid_key_id");
  const vapid = await loadVapid(env).catch(() => null);
  if (!vapid) throw new HttpError(503, "vapid_unavailable");
  // Subscriptions minted under another key would be rejected by providers: refuse the half-rotated sync.
  if (body.vapid_key_id !== vapid.fingerprint) throw new HttpError(409, "vapid_mismatch", { vapid_fingerprint: vapid.fingerprint });
  const subs = [];
  for (const entry of body.subscriptions) {
    const sub = await validateSubscription(entry);
    if (!sub) throw new HttpError(400, "invalid_subscription", { index: subs.length });
    if (!subs.some(s => s.subId === sub.subId)) subs.push(sub);
  }
  const db = cfg.db;
  const keep = subs.map(s => s.subId);
  const stmts = [
    db
      .prepare(`UPDATE subscriptions SET disabled_at = ? WHERE disabled_at IS NULL${keep.length ? ` AND sub_id NOT IN (${keep.map(() => "?").join(", ")})` : ""}`)
      .bind(now, ...keep),
    ...subs.map(s =>
      db
        .prepare(
          `INSERT INTO subscriptions (sub_id, endpoint, p256dh, auth, vapid_key_id, created_at, disabled_at)
           VALUES (?, ?, ?, ?, ?, ?, NULL)
           ON CONFLICT (sub_id) DO UPDATE SET p256dh = excluded.p256dh, auth = excluded.auth,
             vapid_key_id = excluded.vapid_key_id, disabled_at = NULL`,
        )
        .bind(s.subId, s.endpoint, s.p256dh, s.auth, vapid.fingerprint, now),
    ),
  ];
  await db.batch(stmts);
  return json(200, { ok: true, active_subscriptions: subs.length, vapid_fingerprint: vapid.fingerprint });
}

async function handleTestPush(request, cfg, now) {
  if (!(await hasAdminBearer(request, cfg))) throw new HttpError(401, "unauthorized");
  const incidentId = "test-" + randomId(4);
  const copy = copyFor("test", 0);
  const res = await cfg.db
    .prepare(
      `INSERT INTO pending_pushes (push_id, host_id, incident_id, kind, sub_id, tag, title, body, ttl_sec, attempts, next_attempt_at, created_at)
       SELECT ?1 || '-' || sub_id, ?2, ?1, 'test', sub_id, ?3, ?4, ?5, ?6, 0, ?7, ?7
       FROM subscriptions WHERE disabled_at IS NULL ORDER BY created_at LIMIT ?8`,
    )
    .bind(incidentId, cfg.hostId, tagFor(cfg.hostId, "test"), copy.title, copy.body, PUSH_TTL.test, now, LIMITS.maxSubscriptions)
    .run();
  return json(200, { ok: true, queued: res.meta.changes });
}

async function handleStatus(request, cfg, env, now) {
  let authed = await hasAdminBearer(request, cfg);
  if (!authed) {
    const ts = request.headers.get("X-Watchdog-Timestamp") || "";
    if (/^\d{10,11}$/.test(ts) && Math.abs(now - Number(ts)) <= LIMITS.clockSkewSec) {
      authed = await verifySignature(cfg.heartbeatSecret, "GET\n/status\n", ts, request.headers.get("X-Watchdog-Signature"));
    }
  }
  if (!authed) throw new HttpError(401, "unauthorized");
  const db = cfg.db;
  const [row, subs, pending, vapid] = await Promise.all([
    db.prepare("SELECT state, last_beat_at, deck_ok, last_cron_at FROM hosts WHERE host_id = ?").bind(cfg.hostId).first(),
    db.prepare("SELECT COUNT(*) AS n FROM subscriptions WHERE disabled_at IS NULL").first(),
    db.prepare("SELECT COUNT(*) AS n FROM pending_pushes WHERE accepted_at IS NULL AND superseded_at IS NULL AND next_attempt_at IS NOT NULL").first(),
    loadVapid(env).catch(() => null),
  ]);
  return json(200, {
    host_id: cfg.hostId,
    state: row ? row.state : "unarmed",
    last_beat_at: row ? row.last_beat_at : null,
    deck_ok: row ? row.deck_ok === 1 : null,
    last_cron_at: row ? row.last_cron_at : null,
    vapid_fingerprint: vapid ? vapid.fingerprint : null,
    vapid_ok: Boolean(vapid),
    active_subscriptions: subs ? subs.n : 0,
    pending_pushes: pending ? pending.n : 0,
    server_time: now,
  });
}

// ---------------------------------------------------------------------------------------------
// Entry points

/** `now` returns Unix ms (Date.now by default); `fetchImpl` is the outbound push fetch. Tests inject both. */
export function createWatchdog({ now = () => Date.now(), fetchImpl = (url, init) => fetch(url, init) } = {}) {
  const nowSec = () => Math.floor(now() / 1000);

  async function runCron(env) {
    const cfg = loadConfig(env);
    const t = nowSec(); // The Worker's clock, never controller.scheduledTime: a late tick must not invent silence.
    const vapid = await loadVapid(env).catch(err => {
      console.error("watchdog: VAPID unavailable:", err instanceof WebPushError ? err.message : "invalid key");
      return null;
    });
    const summary = { silence: null, drain: null, errors: [] };
    try {
      summary.silence = await detectSilence(cfg, t, vapid ? vapid.fingerprint : null);
    } catch (err) {
      summary.errors.push("silence");
      console.error("watchdog: silence check failed:", String(err && err.message).slice(0, 200));
    }
    if (vapid) {
      try {
        summary.drain = await drainPushes(cfg, t, vapid, fetchImpl);
      } catch (err) {
        summary.errors.push("drain");
        console.error("watchdog: drain failed:", err instanceof WebPushError ? "webpush_error" : "drain_error");
      }
    }
    try {
      await prune(cfg, t);
    } catch (err) {
      summary.errors.push("prune");
      console.error("watchdog: prune failed:", String(err && err.message).slice(0, 200));
    }
    return summary;
  }

  async function handle(request, env) {
    let cfg;
    try {
      cfg = loadConfig(env);
    } catch (err) {
      console.error("watchdog: misconfigured:", err.message);
      return json(500, { error: "misconfigured" });
    }
    const { pathname } = new URL(request.url);
    const t = nowSec();
    try {
      if (pathname === "/heartbeat") {
        if (request.method !== "POST") throw new HttpError(405, "method_not_allowed");
        return await handleHeartbeat(request, cfg, t);
      }
      if (pathname === "/status") {
        if (request.method !== "GET") throw new HttpError(405, "method_not_allowed");
        return await handleStatus(request, cfg, env, t);
      }
      if (pathname === "/admin/subscriptions") {
        if (request.method !== "POST") throw new HttpError(405, "method_not_allowed");
        return await handleSubscriptions(request, cfg, env, t);
      }
      if (pathname === "/admin/test-push") {
        if (request.method !== "POST") throw new HttpError(405, "method_not_allowed");
        return await handleTestPush(request, cfg, t);
      }
      throw new HttpError(404, "not_found");
    } catch (err) {
      if (err instanceof HttpError) return json(err.status, { error: err.code, ...(err.extra || {}) });
      console.error("watchdog: request failed:", String(err && err.message).slice(0, 200));
      return json(503, { error: "storage_unavailable" });
    }
  }

  return {
    fetch: (request, env) => handle(request, env),
    async scheduled(_controller, env, ctx) {
      ctx.waitUntil(runCron(env));
    },
    runCron,
  };
}

export default createWatchdog();
