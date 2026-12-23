// IndexedDB mirror and offline outbox.
const OFFLINE_DB_NAME = "steer_offline_v1";
const OFFLINE_DB_VERSION = 1;
const OFFLINE_STORE_SNAPSHOTS = "snapshots";
const OFFLINE_STORE_OUTBOX = "outbox";

let _offlineDbPromise = null;
let _offlineMemSnapshot = null;
let _offlineMemOutbox = [];
let _offlineMemSeq = 1;

let offlineModeActive = false;
let offlineDraining = false;
let offlineSending = { at: 0, of: 0 };
let offlineLastSyncedAt = 0;
let offlineCachedCardCount = 0;
let offlineOutboxCache = [];
// Auth fence, bumped synchronously on 401/purge: no late pre-revocation read or prefetch refills IndexedDB.
let offlineAuthGeneration = 0;
let _activeIdbPurgePromise = Promise.resolve();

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
  return typeof navigator !== "undefined" && navigator.onLine === false && !linkAnswered;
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
      ? `Offline. Couldn't reach ${label}`
      : `Couldn't reach ${label}. Try again when back online`;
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

// A successful request can still abort on commit. Never clear a draft or
// dispatch a retry until its outbox record has actually committed.
async function writeOutbox(db, method, entry) {
  const tx = db.transaction(OFFLINE_STORE_OUTBOX, "readwrite");
  const req = tx.objectStore(OFFLINE_STORE_OUTBOX)[method](entry);
  await new Promise((resolve, reject) => {
    tx.oncomplete = resolve;
    tx.onabort = reject;
  });
  return req.result;
}

async function idbAddOutbox(entry) {
  const db = await openOfflineDb();
  if (db) {
    try { return { ...entry, id: await writeOutbox(db, "add", entry) }; } catch (_) {}
  }
  if (entry.endpoint === "/api/dump") return null;
  const rec = { ...entry, id: _offlineMemSeq++ };
  _offlineMemOutbox.push(rec);
  return rec;
}

async function idbPutOutbox(entry) {
  const db = await openOfflineDb();
  if (db) {
    try { await writeOutbox(db, "put", entry); } catch (_) { return false; }
  } else {
    const idx = _offlineMemOutbox.findIndex(r => r.id === entry.id);
    if (idx >= 0) _offlineMemOutbox[idx] = { ...entry };
    else _offlineMemOutbox.push({ ...entry });
  }
  return true;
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
  // Bumped before any await, fencing in-flight pre-401 fetches.
  offlineAuthGeneration += 1;
  offlineLastSyncedAt = 0;
  offlineCachedCardCount = 0;
  offlineOutboxCache = [];
  offlineModeActive = false;
  _prefetchedMediaUrls.clear();
  if (typeof onAuthRevoked === "function") onAuthRevoked();
  notifySwClearOfflineCaches();
  const runPurge = () => idbClearAll();
  _activeIdbPurgePromise = _activeIdbPurgePromise.then(runPurge, runPurge);
  await _activeIdbPurgePromise;
  renderOfflineStrip();
}

async function refreshOfflineOutboxCache() {
  await _activeIdbPurgePromise;
  // D441: an unconfirmed open reads no queue (state.js).
  if (steerOpenConfirmed) offlineOutboxCache = await idbListOutbox();
  renderOfflineStrip();
  return offlineOutboxCache;
}

async function saveOfflineSnapshot(stateData, expectedAuthGen = null, session = "", askedAt = 0) {
  if (!stateData || typeof stateData !== "object") return false;
  const reqGen = expectedAuthGen === null ? offlineAuthGeneration : expectedAuthGen;
  if (reqGen !== offlineAuthGeneration) return false;
  await _activeIdbPurgePromise;
  if (reqGen !== offlineAuthGeneration) return false;

  const nowMs = Date.now();
  const items = Array.isArray(stateData.items) ? stateData.items : [];
  // D509: asked_at (read sent) hides cards replied after it, even saved late.
  await idbPutSnapshot({ key: "latest", data: stateData, synced_at: nowMs, session, asked_at: askedAt });
  if (reqGen !== offlineAuthGeneration) {
    await idbClearAll();
    return false;
  }
  offlineLastSyncedAt = nowMs;
  offlineCachedCardCount = items.length;
  offlineModeActive = false;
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

const BOOT_CACHE_BUDGET_MS = 250;
// Read (never paint) the stored deck, bounded so a stuck IndexedDB cannot hold up the live answer.
function readStoredDeck() {
  if (typeof loadOfflineSnapshot !== "function") return Promise.resolve(null);
  const read = (async () => {
    try {
      const rec = await loadOfflineSnapshot();
      return rec && rec.data && typeof rec.data === "object" ? rec : null;
    } catch (_) {
      return null;
    }
  })();
  return Promise.race([read, new Promise(r => setTimeout(() => r(null), BOOT_CACHE_BUDGET_MS))]);
}

function applyOutboxMaskToItems(items, outboxRows = offlineOutboxCache) {
  if (!Array.isArray(items)) return [];
  const hiddenCodes = new Set();
  for (const row of (outboxRows || [])) {
    if (!row || !row.card_code || (typeof dumpInSession === "function" && !dumpInSession(row))) continue;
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
  if (!await idbPutOutbox(entry)) return false;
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
  expectedSession = null,
  expectedEpoch = null,
  idempotency_key = null,
  first_dispatch_at = null,
  tried = false,
}) {
  const reqGen = expectedAuthGen === null ? offlineAuthGeneration : expectedAuthGen;
  const liveSession = globalThis.confirmedSession?.() || "";
  const stored = globalThis.storedSession?.();
  const liveEpoch = globalThis.steerAuthEpoch?.();
  if (reqGen !== offlineAuthGeneration || !steerOpenConfirmed) return null;
  if (expectedSession !== null && (!expectedSession || liveSession !== expectedSession || (stored && stored !== expectedSession))) return null;
  if (expectedEpoch !== null && liveEpoch !== expectedEpoch) return null;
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
  };
  const sess = expectedSession || liveSession;
  if (sess) entry.dispatch_session = sess;
  if (endpoint === "/api/dump") entry.first_dispatch_at = first_dispatch_at;
  if (tried) entry.tried = true;
  const saved = await _safeOutboxAdd(entry, reqGen);
  if (!saved) {
    if (reqGen === offlineAuthGeneration && typeof toast === "function") toast("Could not queue offline. Draft kept.", null, 4500);
    return null;
  }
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
    res = await fetchWithin("/api/item/" + encodeURIComponent(row.card_code));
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
    ? `Already ${statusLbl} (“${shortActual}”). Queued action not sent`
    : `Already ${statusLbl}. Queued action not sent`;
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
        const res = await fetchWithin("/api/item/" + encodeURIComponent(code));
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
          ? `Card ${code} is no longer available. Tap Discard to clear`
          : `Could not load ${code}. Check connection or tap Discard`,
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

// Only a row that was never sent can be taken back here. A tried one may already be on the desk.
async function cancelOfflineOutboxEntry(id) {
  await _activeIdbPurgePromise;
  const rows = await idbListOutbox();
  const target = rows.find(r => r && r.id === id);
  if (!target || target.status !== "queued" || target.tried) {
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

// A "sending" row was cut off mid-send (the app closed): its key makes a resend safe for as long as the server keeps it.
function isPendingAction(row) {
  return row?.status === "queued" || row?.status === "sending";
}

async function drainOfflineOutbox() {
  if (!steerOpenConfirmed || offlineDraining || isDeviceOffline()) {
    renderOfflineStrip();
    return { sent: 0, conflicts: 0, skipped: true };
  }
  const drainGen = offlineAuthGeneration;
  const epoch = globalThis.steerAuthEpoch?.();
  const live = () => steerOpenConfirmed && drainGen === offlineAuthGeneration && epoch === globalThis.steerAuthEpoch?.()
    && !(typeof steerSignedOut !== "undefined" && steerSignedOut);
  const ticket = globalThis.decidedTicket?.();
  await _activeIdbPurgePromise;
  if (!live()) return { sent: 0, conflicts: 0, authRevoked: true };
  const rows = await idbListOutbox();
  if (offlineDraining) return;
  if (!live()) return { sent: 0, conflicts: 0, authRevoked: true };
  const queued = rows.filter(isPendingAction).filter(dumpInSession);
  if (!queued.length) {
    offlineOutboxCache = rows;
    renderOfflineStrip();
    return { sent: 0, conflicts: 0 };
  }

  offlineDraining = true;
  offlineSending = { at: 1, of: queued.length };
  offlineOutboxCache = rows;
  renderOfflineStrip();

  let sent = 0;
  let conflicts = 0;
  let authRevoked = false;
  const update = async (row, status, fields) => {
    const saved = await _safeOutboxPut({ ...row, status, ...fields }, drainGen);
    authRevoked = !live();
    return saved && !authRevoked;
  };

  try {
    for (const row of queued) {
      if (isDeviceOffline()) break;
      offlineSending.at = queued.indexOf(row) + 1;
      const dump = row.endpoint === "/api/dump";
      if (!prepareDumpReplay(row)) {
        if (!await update(row, "conflict", { conflict_message: "Check History before resending." })) break;
        conflicts++;
        continue;
      }
      if (!await update(row, "sending")) break;
      offlineOutboxCache = await idbListOutbox();
      renderOfflineStrip();

      if (!live()) { authRevoked = true; break; }
      if (!dumpInSession(row)) break;
      const again = row.tried || row.status === "sending"; // it may already be on the desk
      if ((dump || again) && !dumpRetrySafe(row.idempotency_key, dump ? row.first_dispatch_at : row.created_at)) {
        if (!await update(row, "conflict", { conflict_message: "Check History before resending." })) break;
        conflicts++;
        continue;
      }
      const bodyObj = { ...(row.payload || {}) };
      if (dump || row.endpoint === "/api/decide") bodyObj.delay_seconds = 0;
      // A reply queued a moment ago still shows its Undo: the desk holds it for what is left of those seconds.
      if (row.endpoint === "/api/decide" && !again) {
        bodyObj.delay_seconds = Math.min(UNDO_WINDOW_SECONDS, Math.max(0, Math.ceil(UNDO_WINDOW_SECONDS - (Date.now() - row.created_at) / 1000)));
      }
      row.tried = true;

      let res, raw = "";
      try {
        res = await fetchWithin(row.endpoint, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Idempotency-Key": String(row.idempotency_key || ""),
          },
          body: JSON.stringify(bodyObj),
        });
        if (res.status !== 401) raw = await res.text();
      } catch (_) {
        if (await update(row, "queued")) noteLinkDown();
        break;
      }

      if (res.status === 401) {
        authRevoked = true;
        await purgeOfflineDataOnAuthFailure();
        try { globalThis.location?.reload(); } catch (_) {}
        break;
      }

      if (!live()) { authRevoked = true; break; }

      let data;
      try { data = JSON.parse(raw); } catch (_) {}

      if (res.ok && (!dump || dumpReceipt(data, row.payload))) {
        if (ticket && row.endpoint === "/api/decide") ackDecided(ticket, row.card_code, res, data);
        await idbDeleteOutbox(row.id);
        sent += 1;
        continue;
      }

      const review = dump && res.ok && dumpReviewMessage(data, row.payload);
      if (review || (res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429)) {
        let conflictMsg = review || String(data?.error || (res.status === 409 ? "Card updated while offline" : `Rejected (HTTP ${res.status})`));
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
        if (!await update(row, "conflict", { conflict_message: conflictMsg })) break;
        conflicts += 1;
        continue;
      }

      if (res.ok && typeof toast === "function") toast("Send not confirmed. Still queued.", null, 4500);
      await update(row, "queued");
      break;
    }
  } finally {
    offlineDraining = false;
    if (!authRevoked && drainGen === offlineAuthGeneration) {
      offlineOutboxCache = await idbListOutbox();
      renderOfflineStrip();
    } else {
      await _activeIdbPurgePromise;
      offlineOutboxCache = [];
      renderOfflineStrip();
    }
  }

  if (!authRevoked && drainGen === offlineAuthGeneration && sent > 0) {
    noteSent(sent);
    renderOfflineStrip();
    if (typeof loadState === "function" && !linkIsDown()) {
      await loadState(true).catch(() => {});
    }
  }

  return { sent, conflicts, authRevoked };
}
