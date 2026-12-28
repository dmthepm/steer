// What the page does about its connection: time limits, noticing the signal come back, what to fetch
// first, and the strip.
const SEND_LIMIT_MS = 8000;       // one reply, snooze or thought
const READ_LIMIT_MS = 8000;       // a deck read, to its first answer
const READ_BODY_LIMIT_MS = 30000; // and for the rest of it: a slow link that is still working is left alone
const PING_LIMIT_MS = 3000;
const SENT_NOTE_MS = 4000;

// An answer that has to start within `ms` and finish its body within `bodyMs`. Past either it fails as a cut
// connection does (isFetchNetworkError), so every caller has one failure path.
async function answerWithin(request, ms, bodyMs = ms, late = () => {}) {
  const timed = (work, limit) => {
    let timer;
    return Promise.race([work, new Promise((_, reject) => {
      timer = setTimeout(() => {
        reject(Object.assign(new Error("Steer did not answer in time"), { name: "TimeoutError" }));
        late();
      }, limit);
    })]).finally(() => clearTimeout(timer));
  };
  const res = await timed(request, ms);
  for (const read of ["json", "text", "blob"]) {
    const own = res && res[read];
    if (typeof own === "function") res[read] = () => timed(Promise.resolve(own.call(res)), bodyMs);
  }
  return res;
}

// fetch() with that limit; the request itself is dropped when it runs out. No limit when ms is 0 (an upload).
function fetchWithin(url, opts = {}, ms = SEND_LIMIT_MS, bodyMs = ms) {
  if (!ms) return fetch(url, opts);
  const ctl = typeof AbortController === "function" ? new AbortController() : null;
  return answerWithin(fetch(url, ctl ? { ...opts, signal: ctl.signal } : opts), ms, bodyMs, () => ctl?.abort());
}

/* ---- Is Steer answering? ----
 * The first failed or timed-out request marks the link down. From then on small pings ask until one is answered:
 * the phone's own "online" event is often late or missing in a car. New replies queue at once meanwhile. */
let linkDownAt = 0;       // when the link went down; 0 while Steer answers
let linkUpAt = 0;
let linkAnswered = false; // a ping got through, whatever navigator.onLine says
let linkTries = 0;
let linkEpoch = null;     // the auth epoch of the last deck this open accepted
let linkPinging = false;
let linkTimer = null;

function linkIsDown() {
  return linkDownAt > 0 || isDeviceOffline();
}

function noteLinkDown() {
  offlineModeActive = true;
  linkAnswered = false;
  deckFirst = true;
  if (!linkDownAt) {
    linkDownAt = Date.now();
    // A link that keeps dropping goes on with its waits instead of asking in a tight loop.
    if (linkDownAt - linkUpAt > 10000) linkTries = 0;
    schedulePing();
  }
  syncReadOnly();
  renderOfflineStrip();
}

function noteLinkUp(epoch) {
  if (epoch !== undefined) { // a deck was accepted
    linkEpoch = epoch;
    deckFirst = false;
  }
  if (linkDownAt) linkUpAt = Date.now();
  linkDownAt = 0;
  offlineModeActive = false;
  clearTimeout(linkTimer);
  syncReadOnly();
}

function schedulePing() {
  clearTimeout(linkTimer);
  const wait = linkTries < 3 ? linkTries * 1000 : Date.now() - linkDownAt < 120000 ? 3000 : 10000;
  linkTimer = setTimeout(pingSteer, wait);
}

// Something says the signal may be back (the online event, a return to the app, a tap): ask now. False if it never left.
function wakeLink() {
  if (!linkDownAt) return false;
  linkTries = 0;
  if (!linkPinging) pingSteer(true);
  return true;
}

async function pingSteer(woken = false) {
  clearTimeout(linkTimer);
  if (!linkDownAt || linkPinging || steerSignedOut) return;
  if (document.hidden) return; // the return to the app asks again
  linkTries += 1;
  if (isDeviceOffline() && woken !== true) return schedulePing();
  linkPinging = true;
  let res = null;
  try { res = await fetchWithin("/api/ping", { cache: "no-store" }, PING_LIMIT_MS); } catch (_) {}
  linkPinging = false;
  if (!linkDownAt || steerSignedOut) return;
  if (res?.status === 401) return purgeOfflineDataOnAuthFailure();
  if (!res || res.status >= 500) return schedulePing();
  linkAnswered = true;
  await linkBack(res.ok ? res.headers?.get("X-Steer-Session") || "" : "");
}

// Steer answered. Waiting replies go first, before the deck is read, but only when this open was already confirmed
// and the answer names the very sign-in that confirmed it (D441). Any other open asks for its deck first.
async function linkBack(session) {
  noteLinkUp();
  const same = steerOpenConfirmed && session && session === confirmedSession() && linkEpoch === steerAuthEpoch();
  const out = same ? await drainOfflineOutbox().catch(() => null) : null;
  if (!linkDownAt && !(out?.sent > 0)) await loadState(true).catch(() => {}); // a drain that sent something has read the deck itself
}

// The ten-second tick: one read at a time, and none while pings are asking.
let deckTicking = false;
async function tickDeck() {
  if (linkDownAt) return renderOfflineStrip(); // its age moves on
  if (deckTicking) return;
  deckTicking = true;
  try { await loadState(false); } finally { deckTicking = false; }
}

if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("online", () => { if (!wakeLink()) loadState(true); });
  window.addEventListener("offline", noteLinkDown);
  window.addEventListener("pointerdown", wakeLink, { capture: true, passive: true });
}

/* ---- Deck first, then the reading feed, then images ----
 * An open, a resume or a reconnect asks for the deck without the feed (/api/state?feed=0). Once that is accepted the
 * next ordinary read asks for the feed by the revision held here, so it comes only if it changed. */
let deckFirst = true;

function pageHoldsCard(code) {
  return steerOpenConfirmed && [allItems, parkedActionItems, snoozedItems].some(list => list.some(i => i.code === code));
}

// An unchanged or light answer names the feed without sending it. Put back the feed this page or this device holds for
// the same sign-in, under that feed's own revision. The bare name is never painted, and never saved over a stored feed.
async function fillFeed(data, stored, session) {
  if (!data.feed_items?.unchanged) return;
  let held = !steerSession || steerSession === session ? pollSections : {};
  if (!Array.isArray(held.feed)) {
    const rec = await (stored || readStoredDeck());
    held = rec?.session === session ? { feed: rec.data.feed_items, feedRev: rec.data.feed_rev } : {};
  }
  data.feed_items = Array.isArray(held.feed) ? held.feed : null;
  data.feed_rev = data.feed_items && held.feedRev || "";
}

// The small previews Detail opens with (lightbox.js), so an open card still has its pictures offline. One at a time,
// a few per read, and nothing while a reply waits or the link is down. Only an answered URL counts as done.
const PREFETCH_IMAGES = 4;
const _prefetchedMediaUrls = new Set();
let prefetching = false;
async function prefetchCardImages(items, reqGen = offlineAuthGeneration) {
  if (prefetching) return;
  const urls = items.flatMap(i => (Array.isArray(i?.media_items) ? i.media_items : []))
    .filter(m => m?.type === "image" && typeof m.url === "string" && m.url.startsWith("/media/"))
    .map(m => `${m.url}${m.url.includes("?") ? "&" : "?"}v=preview`)
    .filter(url => !_prefetchedMediaUrls.has(url)).slice(0, PREFETCH_IMAGES);
  prefetching = true;
  try {
    for (const url of urls) {
      if (reqGen !== offlineAuthGeneration || linkIsDown() || document.hidden || offlineOutboxCache.some(r => isPendingAction(r) && dumpInSession(r))) return;
      const res = await fetchWithin(url, { credentials: "same-origin" }, READ_LIMIT_MS, READ_BODY_LIMIT_MS);
      if (res.status >= 500) return;
      await res.blob?.();
      if (reqGen === offlineAuthGeneration) _prefetchedMediaUrls.add(url);
    }
  } catch (_) {
    // The signal went: the next read tries again.
  } finally {
    prefetching = false;
  }
}

let outagePage = null; // the outage page's address, kept for when home cannot be asked; null until known
const OUTAGE_PAGE_KEY = "/__outage_page__"; // sw.js opens the same one from an alert

async function saveOutagePage(url) {
  const next = /^https:\/\/[^/?#@]+\/s\/[A-Za-z0-9_-]{43}$/.test(url || "") ? url : "";
  if (next === outagePage) return;
  outagePage = next;
  if (typeof caches === "undefined") return;
  // The sign-out fence. The check comes after the last wait before the write: a write already sent goes to the cache
  // the purge deletes, and a later one never starts.
  const live = outageFence();
  try {
    const cache = await caches.open(NAV_CACHE);
    if (!live()) return;
    if (next) await cache.put(OUTAGE_PAGE_KEY, new Response(JSON.stringify({ url: next }), { headers: { "Content-Type": "application/json" } }));
    else await cache.delete(OUTAGE_PAGE_KEY);
  } catch (_) {}
}

function outageFence() {
  const gen = offlineAuthGeneration, epoch = steerAuthEpoch();
  return () => !steerSignedOut && gen === offlineAuthGeneration && epoch === steerAuthEpoch();
}

async function loadOutagePage() {
  if (typeof caches === "undefined") return;
  const live = outageFence();
  try {
    const res = await (await caches.open(NAV_CACHE)).match(OUTAGE_PAGE_KEY);
    const saved = res ? String((await res.json()).url || "") : "";
    if (!saved || outagePage !== null || !live()) return;
    outagePage = saved;
    renderOfflineStrip();
  } catch (_) {}
}

let offlineSentNote = 0; // how many just went out, for a few seconds
let sentNoteTimer = null;
function noteSent(count) {
  offlineSentNote = count;
  clearTimeout(sentNoteTimer);
  sentNoteTimer = setTimeout(() => { offlineSentNote = 0; renderOfflineStrip(); }, SENT_NOTE_MS);
}

function renderOfflineStrip() {
  const el = document.getElementById("offlineStrip");
  if (!el) return;

  // Only a signed-in answer has this key ("" while there is no page); the boot config never does.
  if (typeof steerSignedOut !== "undefined" && steerSignedOut) outagePage = null; // the worker has dropped the saved one
  else if (typeof STEER_CONFIG !== "undefined" && STEER_CONFIG && "outage_page" in STEER_CONFIG) saveOutagePage(STEER_CONFIG.outage_page);

  const isOff = offlineModeActive || isDeviceOffline();
  const rows = offlineOutboxCache.filter(dumpInSession);
  const conflicts = rows.filter(r => r && (r.status === "conflict" || r.status === "failed"));
  const pendingCount = rows.filter(isPendingAction).length;

  if (!isOff && pendingCount === 0 && !offlineSentNote && conflicts.length === 0) {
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

  if (isOff || pendingCount > 0 || offlineSentNote) {
    const bar = document.createElement("div");
    bar.className = "offline-bar" + (offlineDraining ? " is-syncing" : (isOff ? " is-offline" : " is-ready"));

    const dot = document.createElement("span");
    dot.className = "offline-dot";
    dot.setAttribute("aria-hidden", "true");
    bar.appendChild(dot);

    const text = document.createElement("span");
    text.className = "offline-text";
    if (offlineDraining) {
      text.textContent = `Signal back · sending ${offlineSending.at} of ${offlineSending.of}…`;
    } else if (isOff) {
      const parts = [steerReadOnlyLabel() || "Offline"];
      if (pendingCount > 0) parts.push(`${pendingCount} waiting to send`);
      const age = formatOfflineAge(offlineLastSyncedAt);
      parts.push(age ? `deck from ${age}` : "no saved deck yet");
      text.textContent = parts.join(" · ");
    } else {
      text.textContent = pendingCount > 0 ? `${pendingCount} waiting to send` : `${offlineSentNote} sent ✓`;
    }
    bar.appendChild(text);

    // The phone has signal but home does not answer: the outage page can still say why.
    if (isOff && outagePage && !(typeof navigator !== "undefined" && navigator.onLine === false)) {
      const link = document.createElement("a");
      link.className = "offline-sync-btn";
      link.href = outagePage;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "What happened?";
      bar.appendChild(link);
    }

    if (!isOff && pendingCount > 0 && !offlineDraining) {
      const syncBtn = document.createElement("button");
      syncBtn.className = "offline-sync-btn";
      syncBtn.type = "button";
      syncBtn.textContent = "Send now";
      syncBtn.onclick = () => { loadState(true); };
      bar.appendChild(syncBtn);
    }
    el.appendChild(bar);
  }

  for (const row of conflicts) {
    const chip = document.createElement("div");
    chip.className = "offline-conflict";

    const msg = document.createElement("span");
    msg.className = "offline-conflict-msg";
    const reason = String(row.conflict_message || "card updated while offline");
    const prefix = conflicts.length === 1
      ? "1 offline action needs review"
      : (row.card_code ? `Offline action (${row.card_code})` : "Offline action needs review");
    msg.textContent = `${prefix}: ${reason}`;
    chip.appendChild(msg);

    const actions = document.createElement("span");
    actions.className = "offline-conflict-actions";

    if (row.endpoint === "/api/dump") {
      actions.appendChild(dumpRestoreButton(row));
    } else if (row.card_code && (typeof openDetail === "function" || typeof focusCard === "function")) {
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
