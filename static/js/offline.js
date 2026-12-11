/* ---- HS130 (Phase 4): Marco Polo Offline Mode — IndexedDB Mirror + Durable FIFO Outbox ---- */
const OFFLINE_DB_NAME = "steer_offline_v1";
const OFFLINE_DB_VERSION = 1;
const OFFLINE_STORE_SNAPSHOTS = "snapshots";
const OFFLINE_STORE_OUTBOX = "outbox";
const OFFLINE_PREFETCH_IMAGE_LIMIT = 12;

let _offlineDbPromise = null;
let _offlineMemSnapshot = null;
let _offlineMemOutbox = [];
let _offlineMemSeq = 1;

let offlineModeActive = false;
let offlineDraining = false;
let offlineLastSyncedAt = 0;
let offlineCachedCardCount = 0;
let offlineOutboxCache = [];
// Monotonic auth-generation fence: incremented synchronously on 401/purge so delayed pre-revocation
// /api/state 200 responses and image prefetches can NEVER repopulate IndexedDB after purge.
let offlineAuthGeneration = 0;
let _activeIdbPurgePromise = Promise.resolve();
const _prefetchedMediaUrls = new Set();

function getOfflineAuthGeneration() {
  return offlineAuthGeneration;
}

function makeIdempotencyKey() {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
      const bytes = new Uint8Array(12);
      crypto.getRandomValues(bytes);
      let hex = "";
      for (let i = 0; i < bytes.length; i++) {
        hex += bytes[i].toString(16).padStart(2, "0");
      }
      return `mp_${hex}`;
    }
  } catch (_) {}
  const rand = Math.random().toString(36).slice(2, 12) + Math.random().toString(36).slice(2, 12);
  return `mp_${Date.now().toString(36)}_${rand}`.replace(/[^A-Za-z0-9_-]/g, "").slice(0, 40);
}

function isDeviceOffline() {
  return typeof navigator !== "undefined" && navigator.onLine === false;
}

function isFetchNetworkError(err) {
  if (!err) return false;
  if (isDeviceOffline()) return true;
  if (err.name === "TypeError" || err.name === "AbortError" || err.name === "TimeoutError") return true;
  const msg = String(err.message || "").toLowerCase();
  return (
    msg.includes("failed to fetch") ||
    msg.includes("networkerror") ||
    msg.includes("load failed") ||
    msg.includes("network request failed") ||
    msg.includes("offline")
  );
}

function formatCatchupError(label, err) {
  const net = !err || (!err.httpStatus && isFetchNetworkError(err));
  if (net) {
    return isDeviceOffline()
      ? `Offline — couldn't reach ${label}`
      : `Couldn't reach ${label} — try again when back online`;
  }
  return `Couldn't ask ${label}: ${err.message || `HTTP ${err.httpStatus}`}`;
}

function formatOfflineAge(ms) {
  if (!ms || !Number.isFinite(ms)) return "";
  const sec = Math.max(0, Math.floor((Date.now() - ms) / 1000));
  if (sec < 60) return "just now";
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m ago`;
  const hrs = Math.floor(min / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

function getOfflineCacheSummary() {
  if (!offlineLastSyncedAt) {
    return { cardCount: 0, syncedAt: 0, label: "Not cached yet" };
  }
  const n = Number(offlineCachedCardCount) || 0;
  const age = formatOfflineAge(offlineLastSyncedAt);
  const cardsText = `${n} card${n === 1 ? "" : "s"} ready`;
  return {
    cardCount: n,
    syncedAt: offlineLastSyncedAt,
    label: age ? `${cardsText} · synced ${age}` : cardsText,
  };
}

function openOfflineDb() {
  if (typeof indexedDB === "undefined" || !indexedDB || typeof indexedDB.open !== "function") {
    return Promise.resolve(null);
  }
  if (_offlineDbPromise) return _offlineDbPromise;
  _offlineDbPromise = new Promise(resolve => {
    try {
      const req = indexedDB.open(OFFLINE_DB_NAME, OFFLINE_DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(OFFLINE_STORE_SNAPSHOTS)) {
          db.createObjectStore(OFFLINE_STORE_SNAPSHOTS, { keyPath: "key" });
        }
        if (!db.objectStoreNames.contains(OFFLINE_STORE_OUTBOX)) {
          db.createObjectStore(OFFLINE_STORE_OUTBOX, { keyPath: "id", autoIncrement: true });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
    } catch (_) {
      resolve(null);
    }
  });
  return _offlineDbPromise;
}

function _idbReq(req) {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error("IndexedDB error"));
  });
}

async function idbGetSnapshot() {
  const db = await openOfflineDb();
  if (!db) return _offlineMemSnapshot;
  try {
    const tx = db.transaction(OFFLINE_STORE_SNAPSHOTS, "readonly");
    const rec = await _idbReq(tx.objectStore(OFFLINE_STORE_SNAPSHOTS).get("latest"));
    return rec || null;
  } catch (_) {
    return _offlineMemSnapshot;
  }
}

async function idbPutSnapshot(record) {
  _offlineMemSnapshot = record;
  const db = await openOfflineDb();
  if (!db) return;
  try {
    const tx = db.transaction(OFFLINE_STORE_SNAPSHOTS, "readwrite");
    await _idbReq(tx.objectStore(OFFLINE_STORE_SNAPSHOTS).put(record));
  } catch (_) {}
}

async function idbListOutbox() {
  const db = await openOfflineDb();
  if (!db) {
    return _offlineMemOutbox.slice().sort((a, b) => (a.id || 0) - (b.id || 0));
  }
  try {
    const tx = db.transaction(OFFLINE_STORE_OUTBOX, "readonly");
    const rows = await _idbReq(tx.objectStore(OFFLINE_STORE_OUTBOX).getAll());
    const list = Array.isArray(rows) ? rows : [];
    list.sort((a, b) => (a.id || 0) - (b.id || 0));
    return list;
  } catch (_) {
    return _offlineMemOutbox.slice().sort((a, b) => (a.id || 0) - (b.id || 0));
  }
}

async function idbAddOutbox(entry) {
  const db = await openOfflineDb();
  if (!db) {
    const rec = { ...entry, id: _offlineMemSeq++ };
    _offlineMemOutbox.push(rec);
    return rec;
  }
  try {
    const tx = db.transaction(OFFLINE_STORE_OUTBOX, "readwrite");
    const id = await _idbReq(tx.objectStore(OFFLINE_STORE_OUTBOX).add(entry));
    return { ...entry, id };
  } catch (_) {
    const rec = { ...entry, id: _offlineMemSeq++ };
    _offlineMemOutbox.push(rec);
    return rec;
  }
}

async function idbPutOutbox(entry) {
  const db = await openOfflineDb();
  if (!db) {
    const idx = _offlineMemOutbox.findIndex(r => r.id === entry.id);
    if (idx >= 0) _offlineMemOutbox[idx] = { ...entry };
    else _offlineMemOutbox.push({ ...entry });
    return;
  }
  try {
    const tx = db.transaction(OFFLINE_STORE_OUTBOX, "readwrite");
    await _idbReq(tx.objectStore(OFFLINE_STORE_OUTBOX).put(entry));
  } catch (_) {}
}

async function idbDeleteOutbox(id) {
  _offlineMemOutbox = _offlineMemOutbox.filter(r => r.id !== id);
  const db = await openOfflineDb();
  if (!db) return;
  try {
    const tx = db.transaction(OFFLINE_STORE_OUTBOX, "readwrite");
    await _idbReq(tx.objectStore(OFFLINE_STORE_OUTBOX).delete(id));
  } catch (_) {}
}

async function idbClearAll() {
  _offlineMemSnapshot = null;
  _offlineMemOutbox = [];
  const db = await openOfflineDb();
  if (!db) return;
  try {
    const tx = db.transaction([OFFLINE_STORE_SNAPSHOTS, OFFLINE_STORE_OUTBOX], "readwrite");
    await Promise.all([
      _idbReq(tx.objectStore(OFFLINE_STORE_SNAPSHOTS).clear()),
      _idbReq(tx.objectStore(OFFLINE_STORE_OUTBOX).clear()),
    ]);
  } catch (_) {}
}

function notifySwClearOfflineCaches() {
  try {
    if (typeof navigator === "undefined" || !("serviceWorker" in navigator)) return;
    if (navigator.serviceWorker.controller && typeof navigator.serviceWorker.controller.postMessage === "function") {
      navigator.serviceWorker.controller.postMessage({ type: "STEER_CLEAR_OFFLINE_CACHES" });
    }
    if (navigator.serviceWorker.ready && typeof navigator.serviceWorker.ready.then === "function") {
      navigator.serviceWorker.ready.then(reg => {
        if (reg && reg.active && typeof reg.active.postMessage === "function") {
          reg.active.postMessage({ type: "STEER_CLEAR_OFFLINE_CACHES" });
        }
      }).catch(() => {});
    }
  } catch (_) {}
}

async function purgeOfflineDataOnAuthFailure() {
  // Increment authGeneration synchronously BEFORE any await to fence off in-flight pre-401 fetches.
  offlineAuthGeneration += 1;
  offlineLastSyncedAt = 0;
  offlineCachedCardCount = 0;
  offlineOutboxCache = [];
  offlineModeActive = false;
  _prefetchedMediaUrls.clear();
  if (typeof onAuthRevoked === "function") onAuthRevoked();
  notifySwClearOfflineCaches();
  const runPurge = async () => {
    await idbClearAll();
  };
  _activeIdbPurgePromise = _activeIdbPurgePromise.then(runPurge, runPurge);
  await _activeIdbPurgePromise;
  renderOfflineStrip();
}

function _prefetchOpenCardImages(items, reqGen = offlineAuthGeneration) {
  if (reqGen !== offlineAuthGeneration) return;
  if (isDeviceOffline() || typeof fetch !== "function" || !Array.isArray(items)) return;
  let count = 0;
  for (const item of items) {
    if (reqGen !== offlineAuthGeneration) return;
    const media = (item && Array.isArray(item.media_items)) ? item.media_items : [];
    for (const m of media) {
      if (reqGen !== offlineAuthGeneration) return;
      if (count >= OFFLINE_PREFETCH_IMAGE_LIMIT) return;
      if (!m || m.type !== "image" || typeof m.url !== "string" || !m.url.startsWith("/media/")) continue;
      if (_prefetchedMediaUrls.has(m.url)) continue;
      _prefetchedMediaUrls.add(m.url);
      count++;
      try {
        Promise.resolve(fetch(m.url, { credentials: "same-origin" })).catch(() => {});
      } catch (_) {}
    }
  }
}

// D441: the queue as this open may see and send it: only rows written under the sign-in it has confirmed
// (steerOpenSession, state.js). Another sign-in's rows stay stored, unseen and unsent, until the sign-out purge.
async function listOwnOutbox() {
  const rows = await idbListOutbox();
  return rows.filter(r => r && steerOpenSession && r.session === steerOpenSession);
}

async function refreshOfflineOutboxCache() {
  await _activeIdbPurgePromise;
  offlineOutboxCache = await listOwnOutbox();
  renderOfflineStrip();
  return offlineOutboxCache;
}

async function saveOfflineSnapshot(stateData, expectedAuthGen = null, session = "") {
  if (!stateData || typeof stateData !== "object") return false;
  const reqGen = expectedAuthGen === null ? offlineAuthGeneration : expectedAuthGen;
  if (reqGen !== offlineAuthGeneration) return false;
  await _activeIdbPurgePromise;
  if (reqGen !== offlineAuthGeneration) return false;

  const nowMs = Date.now();
  const items = Array.isArray(stateData.items) ? stateData.items : [];
  await idbPutSnapshot({ key: "latest", data: stateData, synced_at: nowMs, session });
  // Re-check immediately after write: if a 401/purge raced during IDB put, clear again!
  if (reqGen !== offlineAuthGeneration) {
    await idbClearAll();
    return false;
  }
  offlineLastSyncedAt = nowMs;
  offlineCachedCardCount = items.length;
  offlineModeActive = false;
  _prefetchOpenCardImages(items, reqGen);
  await refreshOfflineOutboxCache();
  return true;
}

async function loadOfflineSnapshot() {
  await _activeIdbPurgePromise;
  const rec = await idbGetSnapshot();
  if (!rec || !rec.data || typeof rec.data !== "object") {
    await refreshOfflineOutboxCache();
    return null;
  }
  offlineLastSyncedAt = Number(rec.synced_at) || 0;
  const items = Array.isArray(rec.data.items) ? rec.data.items : [];
  offlineCachedCardCount = items.length;
  await refreshOfflineOutboxCache();
  return rec;
}

function applyOutboxMaskToItems(items, outboxRows = offlineOutboxCache) {
  if (!Array.isArray(items)) return [];
  const hiddenCodes = new Set();
  for (const row of (outboxRows || [])) {
    if (!row || !row.card_code) continue;
    if (row.status === "queued" || row.status === "sending") {
      if (row.endpoint === "/api/decide" || row.endpoint === "/api/snooze") {
        hiddenCodes.add(String(row.card_code).toUpperCase());
      }
    }
  }
  if (!hiddenCodes.size) return items;
  return items.filter(it => !it || !hiddenCodes.has(String(it.code || "").toUpperCase()));
}

async function _safeOutboxAdd(entry, reqGen) {
  if (reqGen !== offlineAuthGeneration) return null;
  await _activeIdbPurgePromise;
  if (reqGen !== offlineAuthGeneration) return null;
  const saved = await idbAddOutbox(entry);
  if (reqGen !== offlineAuthGeneration) {
    await idbClearAll();
    return null;
  }
  return saved;
}

async function _safeOutboxPut(entry, reqGen) {
  if (reqGen !== offlineAuthGeneration) return false;
  await _activeIdbPurgePromise;
  if (reqGen !== offlineAuthGeneration) return false;
  await idbPutOutbox(entry);
  if (reqGen !== offlineAuthGeneration) {
    await idbClearAll();
    return false;
  }
  return true;
}

async function queueOfflineAction({
  endpoint,
  payload,
  label,
  card_code = null,
  restore_draft = null,
  expectedAuthGen = null,
  idempotency_key = null,
}) {
  const reqGen = expectedAuthGen === null ? offlineAuthGeneration : expectedAuthGen;
  // A row is written under the sign-in this open confirmed, or not at all.
  if (reqGen !== offlineAuthGeneration || !steerOpenSession) return null;
  const suppliedKey = (typeof idempotency_key === "string" && idempotency_key.trim()) ? idempotency_key.trim() : "";
  const entry = {
    idempotency_key: suppliedKey || makeIdempotencyKey(),
    endpoint: String(endpoint || ""),
    payload: payload && typeof payload === "object" ? { ...payload } : {},
    label: String(label || "Queued offline"),
    card_code: card_code ? String(card_code).toUpperCase() : null,
    restore_draft: restore_draft || null,
    created_at: Date.now(),
    status: "queued",
    conflict_message: "",
    session: steerOpenSession,
  };
  const saved = await _safeOutboxAdd(entry, reqGen);
  if (!saved) return null;
  await refreshOfflineOutboxCache();
  return saved;
}

function expectedDecisionReplyText(payload) {
  if (!payload || typeof payload !== "object") return "";
  const dec = String(payload.decision || "").trim().toLowerCase();
  const note = String(payload.note || "").trim();
  if (!dec) return "";
  if (dec === "done") return note ? `Done: ${note}` : "Done";
  if (dec === "ack") return note ? `steer: ${note}` : "Acknowledged";
  if (dec === "option") return note;
  if (dec === "steer" || dec === "note") return note ? `steer: ${note}` : "steer";
  return note ? `${dec}: ${note}` : dec;
}

async function _reconcileClosedDecideConflict(row, drainGen) {
  if (!row || row.endpoint !== "/api/decide" || !row.card_code || typeof fetch !== "function") {
    return { reconciled: false, authRevoked: false, message: null };
  }
  let res;
  try {
    res = await fetch("/api/item/" + encodeURIComponent(row.card_code));
  } catch (_) {
    return { reconciled: false, authRevoked: false, message: null };
  }
  if (res.status === 401) {
    return { reconciled: false, authRevoked: true, message: null };
  }
  if (drainGen !== offlineAuthGeneration) {
    return { reconciled: false, authRevoked: true, message: null };
  }
  if (!res.ok) return { reconciled: false, authRevoked: false, message: null };
  let item = null;
  try { item = await res.json(); } catch (_) { return { reconciled: false, authRevoked: false, message: null }; }
  if (!item || typeof item !== "object" || item.status === "open" || item.folded_into) {
    return { reconciled: false, authRevoked: false, message: null };
  }
  const expected = expectedDecisionReplyText(row.payload).trim().toLowerCase();
  const actual = String(item.reply_text || "").trim();
  if (expected && actual && expected === actual.toLowerCase()) {
    return { reconciled: true, authRevoked: false, message: null };
  }
  const shortActual = actual.length > 48 ? `${actual.slice(0, 47)}…` : actual;
  const statusLbl = String(item.status || "closed");
  const msg = shortActual
    ? `Already ${statusLbl} (“${shortActual}”) — queued action not sent`
    : `Already ${statusLbl} — queued action not sent`;
  return { reconciled: false, authRevoked: false, message: msg };
}

async function inspectOfflineConflict(row, btn = null) {
  const code = String((row && row.card_code) || "").trim().toUpperCase();
  if (!code) return false;
  const origLabel = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Opening…";
  }
  const openWith = (item) => {
    if (typeof _hideSystemPage === "function") _hideSystemPage(true);
    if (typeof closeLightbox === "function") closeLightbox();
    if (typeof closeSnooze === "function") closeSnooze();
    if (typeof openDetail === "function") {
      openDetail(item.code || code, item, { offlineConflict: row });
      return true;
    }
    if (typeof focusCard === "function") {
      focusCard(code);
      return true;
    }
    return false;
  };
  const findLocalItem = async () => {
    const pools = [
      typeof allItems !== "undefined" ? allItems : null,
      typeof parkedActionItems !== "undefined" ? parkedActionItems : null,
      typeof snoozedItems !== "undefined" ? snoozedItems : null,
    ];
    for (const arr of pools) {
      if (Array.isArray(arr)) {
        const hit = arr.find(i => i && String(i.code || "").toUpperCase() === code);
        if (hit) return hit;
      }
    }
    try {
      const snap = await idbGetSnapshot();
      // A stored deck is shown only to the session that fetched it.
      const mine = snap && snap.session && typeof confirmedSession === "function" && snap.session === confirmedSession();
      const d = mine && snap.data && typeof snap.data === "object" ? snap.data : null;
      if (d) {
        for (const k of ["items", "parked_actions", "snoozed", "waiting", "recent"]) {
          const arr = d[k];
          if (Array.isArray(arr)) {
            const hit = arr.find(i => i && String(i.code || "").toUpperCase() === code);
            if (hit) return hit;
          }
        }
      }
    } catch (_) {}
    return null;
  };
  try {
    let notFound = false;
    if (!isDeviceOffline() && typeof fetch === "function") {
      try {
        const res = await fetch("/api/item/" + encodeURIComponent(code));
        if (res.status === 401) {
          await purgeOfflineDataOnAuthFailure();
          try { if (typeof location !== "undefined" && typeof location.reload === "function") location.reload(); } catch (_) {}
          return false;
        }
        if (res.ok) {
          const item = await res.json();
          if (item && typeof item === "object") return openWith(item);
        } else if (res.status === 404) {
          notFound = true;
        }
      } catch (_) {}
    }
    const localHit = await findLocalItem();
    if (localHit) return openWith(localHit);
    if (typeof toast === "function") {
      toast(
        notFound
          ? `Card ${code} is no longer available — tap Discard to clear`
          : `Could not load ${code} — check connection or tap Discard`,
        null,
        4500,
      );
    }
    return false;
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origLabel || "Inspect";
    }
  }
}

async function cancelOfflineOutboxEntry(id) {
  await _activeIdbPurgePromise;
  const rows = await listOwnOutbox();
  const target = rows.find(r => r && r.id === id);
  if (!target || target.status !== "queued") {
    await refreshOfflineOutboxCache();
    return null;
  }
  await idbDeleteOutbox(id);
  await refreshOfflineOutboxCache();
  return target;
}

async function discardOfflineConflict(id) {
  await _activeIdbPurgePromise;
  await idbDeleteOutbox(id);
  await refreshOfflineOutboxCache();
}

// D441: `session` is the sign-in a live /api/state answer has just named; loadState() is the only caller, so
// boot, reconnect and resume all ask the server first. Without it, or if it is not the sign-in this open
// confirmed, nothing is sent. Each replay names the sign-in its row was queued under; the server refuses another's.
async function drainOfflineOutbox(session = "") {
  if (!session || session !== steerOpenSession || offlineDraining || isDeviceOffline()) {
    renderOfflineStrip();
    return { sent: 0, conflicts: 0, skipped: true };
  }
  const drainGen = offlineAuthGeneration;
  await _activeIdbPurgePromise;
  if (drainGen !== offlineAuthGeneration) {
    return { sent: 0, conflicts: 0, authRevoked: true };
  }
  const rows = await listOwnOutbox();
  if (drainGen !== offlineAuthGeneration) {
    return { sent: 0, conflicts: 0, authRevoked: true };
  }
  const queued = rows.filter(r => r && r.status === "queued");
  if (!queued.length) {
    offlineOutboxCache = rows;
    renderOfflineStrip();
    return { sent: 0, conflicts: 0 };
  }

  offlineDraining = true;
  offlineOutboxCache = rows;
  renderOfflineStrip();

  let sent = 0;
  let conflicts = 0;
  let authRevoked = false;

  try {
    for (const row of queued) {
      if (isDeviceOffline()) break;
      if (drainGen !== offlineAuthGeneration) {
        authRevoked = true;
        break;
      }
      const sendingRow = { ...row, status: "sending" };
      const wroteSending = await _safeOutboxPut(sendingRow, drainGen);
      if (!wroteSending || drainGen !== offlineAuthGeneration) {
        authRevoked = true;
        break;
      }
      offlineOutboxCache = await listOwnOutbox();
      renderOfflineStrip();

      if (drainGen !== offlineAuthGeneration) {
        authRevoked = true;
        break;
      }
      const bodyObj = { ...(row.payload || {}) };
      if (row.endpoint === "/api/decide" || row.endpoint === "/api/dump") {
        bodyObj.delay_seconds = 0;
      }

      let res;
      try {
        res = await fetch(row.endpoint, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Idempotency-Key": String(row.idempotency_key || ""),
            "X-Steer-Session": row.session,
          },
          body: JSON.stringify(bodyObj),
        });
      } catch (netErr) {
        if (drainGen !== offlineAuthGeneration) {
          authRevoked = true;
          break;
        }
        const wroteQueued = await _safeOutboxPut({ ...row, status: "queued" }, drainGen);
        if (!wroteQueued || drainGen !== offlineAuthGeneration) {
          authRevoked = true;
          break;
        }
        offlineModeActive = true;
        break;
      }

      if (res.status === 401) {
        authRevoked = true;
        await purgeOfflineDataOnAuthFailure();
        try {
          if (typeof location !== "undefined" && typeof location.reload === "function") {
            location.reload();
          }
        } catch (_) {}
        break;
      }

      if (drainGen !== offlineAuthGeneration) {
        authRevoked = true;
        break;
      }

      let data = {};
      try {
        const raw = typeof res.text === "function" ? await res.text() : "";
        if (raw) data = JSON.parse(raw);
      } catch (_) {}

      if (drainGen !== offlineAuthGeneration) {
        authRevoked = true;
        break;
      }

      if (res.ok) {
        await idbDeleteOutbox(row.id);
        sent += 1;
        continue;
      }

      if (res.status === 409 && data.session_changed) {
        // The server is signed in as someone else: the row waits as it was, and the next answer says who.
        if (!(await _safeOutboxPut({ ...row, status: "queued" }, drainGen))) authRevoked = true;
        break;
      }

      if (res.status === 409) {
        const wroteConflict = await _safeOutboxPut({
          ...row,
          status: "conflict",
          conflict_message: String(data.error || "Card updated while offline"),
        }, drainGen);
        if (!wroteConflict || drainGen !== offlineAuthGeneration) {
          authRevoked = true;
          break;
        }
        conflicts += 1;
        continue;
      }

      if (res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429) {
        let conflictMsg = String(data.error || `Rejected (HTTP ${res.status})`);
        if (res.status === 404 && row.endpoint === "/api/decide" && row.card_code) {
          const rec = await _reconcileClosedDecideConflict(row, drainGen);
          if (rec.authRevoked || drainGen !== offlineAuthGeneration) {
            authRevoked = true;
            if (rec.authRevoked) await purgeOfflineDataOnAuthFailure();
            break;
          }
          if (rec.reconciled) {
            await idbDeleteOutbox(row.id);
            sent += 1;
            continue;
          }
          if (rec.message) conflictMsg = rec.message;
        }
        const wroteErr = await _safeOutboxPut({
          ...row,
          status: "conflict",
          conflict_message: conflictMsg,
        }, drainGen);
        if (!wroteErr || drainGen !== offlineAuthGeneration) {
          authRevoked = true;
          break;
        }
        conflicts += 1;
        continue;
      }

      // Transient 5xx / 408 / 429 -> keep queued for next reconnect (unless revoked)
      const wroteRetry = await _safeOutboxPut({ ...row, status: "queued" }, drainGen);
      if (!wroteRetry || drainGen !== offlineAuthGeneration) {
        authRevoked = true;
      }
      break;
    }
  } finally {
    offlineDraining = false;
    if (!authRevoked && drainGen === offlineAuthGeneration) {
      offlineOutboxCache = await listOwnOutbox();
      renderOfflineStrip();
    } else {
      await _activeIdbPurgePromise;
      offlineOutboxCache = [];
      renderOfflineStrip();
    }
  }

  if (!authRevoked && drainGen === offlineAuthGeneration && sent > 0) {
    const remainingQueued = offlineOutboxCache.filter(r => r && (r.status === "queued" || r.status === "sending")).length;
    if (remainingQueued === 0 && typeof toast === "function") {
      toast(sent === 1 ? "1 offline action sent ✓" : `All ${sent} offline actions sent ✓`);
    }
    if (typeof loadState === "function") {
      await loadState(true).catch(() => {});
    }
  }

  return { sent, conflicts, authRevoked };
}

function renderOfflineStrip() {
  const el = document.getElementById("offlineStrip");
  if (!el) return;

  // D441: hidden until this open's sign-in is confirmed (steerOpenSession, state.js).
  const isOff = steerOpenSession && (offlineModeActive || isDeviceOffline());
  const rows = steerOpenSession && Array.isArray(offlineOutboxCache) ? offlineOutboxCache : [];
  const queued = rows.filter(r => r && r.status === "queued");
  const sending = rows.filter(r => r && r.status === "sending");
  const conflicts = rows.filter(r => r && (r.status === "conflict" || r.status === "failed"));
  const pendingCount = queued.length + sending.length;

  if (!isOff && pendingCount === 0 && conflicts.length === 0) {
    el.hidden = true;
    if (el.style) el.style.display = "none";
    if (typeof el.replaceChildren === "function") el.replaceChildren();
    else el.innerHTML = "";
    return;
  }

  el.hidden = false;
  if (el.style) el.style.display = "flex";
  if (typeof el.appendChild !== "function" || typeof document.createElement !== "function") {
    return;
  }
  if (typeof el.replaceChildren === "function") el.replaceChildren();
  else el.innerHTML = "";

  // 1. Primary calm status bar (when offline or pending actions exist)
  if (isOff || pendingCount > 0) {
    const bar = document.createElement("div");
    bar.className = "offline-bar" + (offlineDraining ? " is-syncing" : (isOff ? " is-offline" : " is-ready"));

    const dot = document.createElement("span");
    dot.className = "offline-dot";
    dot.setAttribute("aria-hidden", "true");
    bar.appendChild(dot);

    const text = document.createElement("span");
    text.className = "offline-text";
    if (offlineDraining) {
      text.textContent = `Syncing ${pendingCount} offline action${pendingCount === 1 ? "" : "s"}…`;
    } else if (isOff) {
      const parts = ["Offline"];
      if (pendingCount > 0) parts.push(`${pendingCount} queued to send`);
      const age = formatOfflineAge(offlineLastSyncedAt);
      parts.push(age ? `Cached ${age}` : "No cached deck yet");
      text.textContent = parts.join(" · ");
    } else {
      text.textContent = `${pendingCount} offline action${pendingCount === 1 ? "" : "s"} ready to send`;
    }
    bar.appendChild(text);

    if (!isOff && pendingCount > 0 && !offlineDraining) {
      const syncBtn = document.createElement("button");
      syncBtn.className = "offline-sync-btn";
      syncBtn.type = "button";
      syncBtn.textContent = "Sync now";
      syncBtn.onclick = () => { loadState(true); };
      bar.appendChild(syncBtn);
    }
    el.appendChild(bar);
  }

  // 2. Dismissible conflict chips (100% XSS-safe DOM; operator stays in control)
  for (const row of conflicts) {
    const chip = document.createElement("div");
    chip.className = "offline-conflict";

    const msg = document.createElement("span");
    msg.className = "offline-conflict-msg";
    const reason = String(row.conflict_message || "card updated while offline");
    const prefix = conflicts.length === 1
      ? "1 offline action needs review"
      : (row.card_code ? `Offline action (${row.card_code})` : "Offline action needs review");
    msg.textContent = `${prefix} — ${reason}`;
    chip.appendChild(msg);

    const actions = document.createElement("span");
    actions.className = "offline-conflict-actions";

    if (row.card_code && (typeof openDetail === "function" || typeof focusCard === "function")) {
      const inspectBtn = document.createElement("button");
      inspectBtn.className = "offline-conflict-btn is-inspect";
      inspectBtn.type = "button";
      inspectBtn.textContent = "Inspect";
      inspectBtn.onclick = () => { inspectOfflineConflict(row, inspectBtn); };
      actions.appendChild(inspectBtn);
    }

    const discardBtn = document.createElement("button");
    discardBtn.className = "offline-conflict-btn";
    discardBtn.type = "button";
    discardBtn.textContent = "Discard";
    discardBtn.onclick = () => { discardOfflineConflict(row.id); };
    actions.appendChild(discardBtn);

    chip.appendChild(actions);
    el.appendChild(chip);
  }
}
