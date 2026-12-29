/**
 * D441, Security round: the shell opens from the device before the server is asked, so nothing private
 * may paint on the device's word alone.
 *
 * These run the real theme_boot.js, offline.js and api.js as one page (several pages share one origin's
 * localStorage, as tabs do) against a server the test answers by hand:
 * - a reopen shows only the shell until this open's own /api/state answer names the session, and the
 *   stored deck paints only for the session that stored it (a revoked or replaced session never sees it);
 * - the same holds for everything else the device kept: the offline strip with its queued actions and
 *   conflicts, and the unsent draft, stay out of sight until the open is confirmed;
 * - round 5: that gate is this open's own successful /api/state answer and nothing else. What the device
 *   kept stays in the keys and shapes deployed main wrote (no session tags, nothing deleted or rewritten):
 *   held, offline and refused opens show no draft, replay nothing and write over nothing; a valid open gets
 *   its draft back and sends its queue once, with the payload and key it was queued with;
 * - round 6: until then the page is read-only. The composer is inert and the stored draft wins over whatever
 *   reached the field; decisions, Send and the queue are refused and the queue is not even read; an offline
 *   open says "Offline: read only" and a pending one "Waiting for Steer…". And only a recognizable Steer
 *   state answer confirms: a 200 sign-in page, a 204 and a body that does not parse leave the open sealed;
 * - two-tab revoke: a 401 in one tab blanks every other open tab at once, and fences what they have in flight;
 * - revoke-during-prefetch: the request theme_boot.js sent is bound to the auth epoch at dispatch, so an
 *   answer from before a sign-out can never refill the UI or IndexedDB.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = rel => fs.readFileSync(path.join(ROOT, rel), "utf8");
const settle = async (rounds = 12) => { for (let i = 0; i < rounds; i++) await new Promise(r => setImmediate(r)); };
const card = code => ({ code, subject: `card ${code}` });

// bootDeck() lives in app.js, which needs the whole app to load. What it does to open the deck is
// reproduced here from app.js itself, so these tests follow whatever app.js really does on open.
const APP_JS = read("static/js/app.js");
const BOOT_BODY = APP_JS.slice(APP_JS.indexOf("async function bootDeck()"));
const HYDRATE_SRC = (APP_JS.match(/const BOOT_CACHE_BUDGET_MS = \d+;\nasync function hydrateFromOfflineSnapshot\(\) \{[\s\S]*?\n\}\n/) || [""])[0];
// Likewise the offline strip: if bootDeck() reads the outbox itself, so does the open here.
const BOOT_PRELUDE = BOOT_BODY.slice(0, BOOT_BODY.indexOf("await loadState(true);"));
const OPEN_SRC = `${HYDRATE_SRC}
async function openDeckLikeApp() {
  ${/refreshOfflineOutboxCache\(\)/.test(BOOT_PRELUDE) ? "refreshOfflineOutboxCache().catch(() => {});" : ""}
  ${/await hydrateFromOfflineSnapshot\(\);/.test(BOOT_BODY) ? "await hydrateFromOfflineSnapshot();" : ""}
  await loadState(true);
}`;
// The composer, reduced to what decides whether a stored draft is shown or overwritten: app.js's own restore
// (at load before D441 round 3, on confirmation since) and the line of syncComposer() that stores the draft.
const fnSrc = (src, name) => (src.match(new RegExp(`\\nfunction ${name}\\(\\) \\{[\\s\\S]*?\\n\\}\\n`)) || [""])[0];
const UI_JS = read("static/js/ui_helpers.js");
const DRAFT_STORE_LINE = (UI_JS.match(/^.*localStorage\.setItem\(DRAFT_KEY, inp\.value\).*$/m)
  || UI_JS.match(/^  try \{\n    if \(typeof steerOpenSession[\s\S]*?\n  \} catch \(_\) \{\}$/m) || [""])[0];
const DRAFT_LOAD_LINE = (APP_JS.match(/^try \{ const saved = localStorage\.getItem\(DRAFT_KEY\);.*$/m) || [""])[0];
const COMPOSER_SRC = `
const DRAFT_KEY = "desk_dump_draft_v1";
const dumpInput = document.getElementById("dumpInput");
function syncComposer() { const inp = dumpInput; ${DRAFT_STORE_LINE} }
${fnSrc(APP_JS, "restoreDumpDraft")}
${DRAFT_LOAD_LINE}
${/\nsyncReadOnly\(\);\n/.test(APP_JS) ? "syncReadOnly();" : "syncComposer();"}`;
// state.js owns the gate: one flag, set by a live answer. (Round 4 kept a session name instead, and before
// round 3 there was none; the stand-ins keep those older scripts loadable.)
const STATE_JS = read("static/js/state.js");
const GATE_SRC = (STATE_JS.match(/\nlet steerOpenConfirmed = false;\n[\s\S]*?\nfunction confirmOpen\(\) \{[\s\S]*?\n\}\n/)
  || STATE_JS.match(/\nconst STEER_TAB_SESSION_KEY = [\s\S]*?\nfunction confirmOpen\(session\) \{[\s\S]*?\n\}\n/) || ["let steerOpenConfirmed = true;"])[0];

// A Storage whose keys are its own enumerable properties, as in a browser (Object.keys(sessionStorage)).
function makeStorage() {
  const s = {};
  const hide = (name, fn) => Object.defineProperty(s, name, { value: fn, enumerable: false });
  hide("getItem", k => (Object.prototype.hasOwnProperty.call(s, k) ? s[k] : null));
  hide("setItem", (k, v) => { s[k] = String(v); });
  hide("removeItem", k => { delete s[k]; });
  return s;
}

function makeOrigin() {
  const store = new Map();
  const tabs = [];
  const storageFor = self => ({
    getItem: k => (store.has(k) ? store.get(k) : null),
    setItem(k, v) {
      const oldValue = store.has(k) ? store.get(k) : null;
      store.set(k, String(v));
      // A storage event reaches every OTHER tab of the origin, never the one that wrote.
      for (const tab of tabs) if (tab !== self.tab && !tab.deaf) tab.fire("storage", { key: k, newValue: String(v), oldValue });
    },
    removeItem(k) { store.delete(k); },
  });
  return { store, tabs, storageFor };
}

function makeEl(id) {
  const attrs = new Map();
  const classes = new Set();
  const children = [];
  return {
    id, hidden: id === "signedOut" || id === "headerRefresh", offsetHeight: id === "filters" ? 43 : 0, textContent: "", style: { setProperty() {} }, attrs, classes, children,
    appendChild(child) { children.push(child); return child; },
    replaceChildren() { children.length = 0; },
    // What a person reads in it: its own text, then its children's, in order.
    text() { return [this.textContent, ...children.map(c => c.text())].filter(Boolean).join(" | "); },
    setAttribute(k, v) { attrs.set(k, String(v)); },
    removeAttribute(k) { attrs.delete(k); },
    toggleAttribute(k, on) { if (on) attrs.set(k, ""); else attrs.delete(k); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    hasAttribute(k) { return attrs.has(k); },
    classList: { contains: c => classes.has(c), add: c => classes.add(c), remove: c => classes.delete(c) },
  };
}

// With `timed`, the page's clock and timers move only by tab.elapse(ms).
function openTab(origin, { onLine = true, stored = null, now = 40, outbox = [], tabStore = makeStorage(), idb = null, timed = false } = {}) {
  let ahead = 0, timers = [];
  class PageDate extends Date {
    constructor(...args) { super(...(args.length ? args : [Date.now() + ahead])); }
    static now() { return Date.now() + ahead; }
  }
  const els = {};
  for (const id of ["deck", "filters", "headerStatusText", "headerRefresh", "composer", "modeBanner", "signedOut", "detailPage", "offlineStrip", "dumpInput"]) els[id] = makeEl(id);
  els.dumpInput.value = "";
  const root = makeEl("html");
  const listeners = {};
  const self = { tab: null };
  const requests = [];
  const replaced = [];
  const toasts = [];
  let clock = now;
  const ctx = {
    console, Date: timed ? PageDate : Date, Promise, Object, String, Math, Number, Boolean, Array, Set, Map, JSON, Error, TypeError,
    setTimeout: (fn, ms) => {
      if (timed) { const t = { fn, at: ahead + (ms || 0) }; timers.push(t); return t; }
      const t = setTimeout(fn, ms); if (t.unref) t.unref(); return t;
    },
    clearTimeout: t => { if (timed) timers = timers.filter(x => x !== t); else clearTimeout(t); },
    AbortController, UNDO_WINDOW_SECONDS: 12,
    performance: { now: () => clock },
    navigator: { onLine },
    document: {
      hidden: false,
      documentElement: root,
      getElementById: id => els[id] || null,
      createElement: () => makeEl(""),
      querySelector: () => null,
      querySelectorAll: sel => (sel.includes("#deck") ? [els.deck, els.filters, els.headerStatusText, els.detailPage] : []),
    },
    localStorage: origin.storageFor(self),
    sessionStorage: tabStore,
    location: { search: "", href: "https://steer.test/?from=tab", replace: url => replaced.push(url), reload() {} },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    // Every /api/state request waits for the test to answer it.
    fetch: (url, opts = {}) => new Promise((resolve, reject) => {
      const req = {
        url, opts,
        fail: () => reject(new TypeError("Failed to fetch")),
        // answer() delivers the status line and headers; with bodyLater the JSON body arrives on finishBody().
        // `data` replaces the whole parsed body; `unparsable` is a body that is not JSON at all (HTML, or none).
        // `type` is the Content-Type: JSON unless the body is not JSON.
        answer({ status = 200, session: sid = "", items = [], bodyLater = false, data = { items }, unparsable = false, type = unparsable ? "text/html" : "application/json" } = {}) {
          let finish;
          const body = bodyLater ? new Promise(r => { finish = () => r(data); }) : Promise.resolve(data);
          req.finishBody = finish || (() => {});
          const json = () => (unparsable ? Promise.reject(new SyntaxError("Unexpected token '<'")) : body);
          const head = { "X-Steer-Session": sid || null, "Content-Type": type };
          resolve({ status, ok: status >= 200 && status < 300, headers: { get: k => head[k] ?? null }, json, text: async () => (unparsable ? "<!doctype html><title>Sign in</title>" : JSON.stringify(await body)) });
        },
        resolveWith: resolve,
      };
      requests.push(req);
    }),
    toast(msg) { toasts.push(msg); },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const tab = {
    ctx, els, root, requests, replaced, toasts, tabStore, deaf: false,
    // Requests by kind: the deck asks (/api/state) and everything the page sent as an action.
    asks: () => requests.filter(r => r.url.startsWith("/api/state")),
    sent: () => requests.filter(r => !/^\/(api\/(state|ping)|media\/)/.test(r.url)),
    media: () => requests.filter(r => r.url.startsWith("/media/")).map(r => r.url),
    pings: () => requests.filter(r => r.url === "/api/ping"),
    fire(type, ev) { for (const fn of listeners[type] || []) fn(ev); },
    val: expr => vm.runInContext(expr, ctx),
    advance(ms) { clock += ms; },
    async elapse(ms) {
      const end = ahead + ms;
      for (;;) {
        await settle();
        const next = timers.filter(t => t.at <= end).sort((a, b) => a.at - b.at)[0];
        if (!next) break;
        timers = timers.filter(t => t !== next);
        ahead = Math.max(ahead, next.at);
        next.fn();
      }
      ahead = end;
    },
    // What a person would see: the codes in the deck, or "" for a blank deck.
    deck: () => els.deck.textContent,
    // The offline strip's words ("" while it is hidden), and whether it shows anything the device kept: a
    // bare "Offline: read only" bar with the age of the stored deck is not that.
    stripText: () => (els.offlineStrip.style.display === "flex" ? els.offlineStrip.text() : ""),
    strip: () => !/^(Offline: read only · (deck from .*|no saved deck yet))?$/.test(tab.stripText()),
    // Why the page is read-only ("" once it is not), and whether the Home composer can be used at all.
    readOnly: () => vm.runInContext("steerReadOnlyLabel()", ctx),
    composerInert: () => els.composer.inert === true,
    draft: () => vm.runInContext("dumpInput.value", ctx),
    signedOut: () => root.attrs.has("data-signed-out"),
    storedSnapshot: () => vm.runInContext("_offlineMemSnapshot", ctx),
  };
  self.tab = tab;
  origin.tabs.push(tab);

  // The globals the other static scripts own, reduced to what a deck open reads. The render stubs write
  // what they were given into the DOM, so a test can see exactly what was painted.
  vm.runInContext(`
    let knownCodes = null, allItems = [], snoozedItems = [], parkedActionItems = [], businessPulse = [], recentStatsCache = null;
    let pushEndpoint = "", balanceDeckRev = "";
    const newlyArrivedCodes = new Set();
    function ingestReleaseUpdate() {} function ingestBalanceDeck() {}
    function renderFilters() { document.getElementById("filters").textContent = allItems.length ? "All · " + allItems.length : ""; }
    function renderDeck() {
      document.getElementById("deck").textContent = allItems.map(i => i.code).join(",");
      document.getElementById("headerStatusText").textContent = allItems.length ? allItems.length + " open" : "";
    }
    async function handlePendingInApp() { return []; }
    let viewEpoch = 0;
    function maybeResetWaitingDrawerOnResume() {} function hideLiveBanner() {} function reportPresence() {}
    async function consumePendingNotificationNav() { return null; }
  `, ctx);
  vm.runInContext(read("static/js/theme_boot.js"), ctx, { filename: "theme_boot.js" });
  vm.runInContext(GATE_SRC, ctx, { filename: "state_gate.js" });
  vm.runInContext(read("static/js/decided.js"), ctx, { filename: "decided.js" });
  vm.runInContext(read("static/js/dump_delivery.js"), ctx);
  vm.runInContext(read("static/js/offline.js"), ctx, { filename: "offline.js" });
  vm.runInContext(read("static/js/link.js"), ctx, { filename: "link.js" });
  vm.runInContext(read("static/js/api.js"), ctx, { filename: "api.js" });
  vm.runInContext(OPEN_SRC, ctx, { filename: "open_like_app.js" });
  // The device's IndexedDB: rows given here, or a whole store handed on from an earlier page of the same device.
  if (idb) vm.runInContext("_offlineMemOutbox = __idb.outbox; _offlineMemSnapshot = __idb.snapshot; _offlineMemSeq = __idb.seq", Object.assign(ctx, { __idb: idb }));
  else if (outbox.length) vm.runInContext("_offlineMemOutbox = __outbox", Object.assign(ctx, { __outbox: outbox.map(row => ({ ...row })) }));
  tab.idb = () => vm.runInContext("({ outbox: _offlineMemOutbox, snapshot: _offlineMemSnapshot, seq: _offlineMemSeq })", ctx);
  vm.runInContext(COMPOSER_SRC, ctx, { filename: "composer_like_app.js" });
  if (stored) {
    vm.runInContext("_offlineMemSnapshot = __stored", Object.assign(ctx, {
      __stored: { key: "latest", data: { items: stored.items }, synced_at: 1, ...(stored.session === undefined ? {} : { session: stored.session }) },
    }));
  }
  tab.open = () => { const p = vm.runInContext("openDeckLikeApp()", ctx); p.catch(() => {}); return p; };
  tab.poll = () => { const p = ctx.loadState(true); p.catch(() => {}); return p; };
  // What app.js does when the worker posts steer-auth-revoked.
  tab.workerSaysRevoked = () => ctx.purgeOfflineDataOnAuthFailure();
  return tab;
}

// A tab that has opened and painted a live deck for `session`.
async function liveTab(origin, session, codes) {
  const tab = openTab(origin);
  const opened = tab.open();
  await settle();
  tab.requests[0].answer({ session, items: codes.map(card) });
  await opened;
  assert.equal(tab.deck(), codes.join(","));
  return tab;
}

test("app.js opens the deck through loadState() alone: no private paint ahead of the session check", () => {
  assert.doesNotMatch(APP_JS, /hydrateFromOfflineSnapshot/);
  assert.doesNotMatch(APP_JS, /loadOfflineSnapshot\(/, "app.js never reads the stored deck itself");
  assert.doesNotMatch(APP_JS, /fromCache: true/);
  assert.match(BOOT_BODY, /await loadState\(true\);/);
  // Nor the offline strip or the unsent draft: bootDeck() reads no outbox, and no script restores a draft at load.
  assert.doesNotMatch(BOOT_PRELUDE, /refreshOfflineOutboxCache|renderOfflineStrip/);
  assert.equal(DRAFT_LOAD_LINE, "");
  assert.match(fnSrc(APP_JS, "restoreDumpDraft"), /localStorage\.getItem\(DRAFT_KEY\)/);
  // And in api.js every paint of stored data sits behind a session comparison.
  const api = read("static/js/api.js");
  const paints = [...api.matchAll(/await _applyStatePayload\((\w+)\.data, \{ fromCache: true[^}]*\}\);/g)];
  assert.equal(paints.length, 2);
  for (const m of paints) {
    const guard = api.slice(api.lastIndexOf("if (", m.index), m.index);
    assert.match(guard, /rec\.session === session/, "a stored deck paints only for the session that stored it");
  }
});

test("what the device kept (offline strip, queued conflicts, unsent draft) stays out of sight until the open is confirmed", async () => {
  const conflict = { id: 1, status: "conflict", card_code: "OLD1", conflict_message: "card updated while offline", kind: "decide" };
  const DRAFT = "note to self: call the bank about OLD1";
  const device = () => {
    const origin = makeOrigin();
    origin.store.set("steer_session_v1", "5e55aaaaaaaaaaaa");
    origin.store.set("desk_dump_draft_v1", DRAFT);
    return origin;
  };
  // Everything that was ever on screen, sampled every millisecond for the whole open.
  const watching = tab => {
    const seen = { strip: false, draft: false, deck: false, samples: 0 };
    const timer = setInterval(() => { seen.samples += 1; seen.strip ||= tab.strip(); seen.draft ||= tab.draft() !== ""; seen.deck ||= tab.deck() !== ""; }, 1);
    timer.unref();
    seen.stop = () => clearInterval(timer);
    return seen;
  };

  // 1. The server holds its answer, then refuses the sign-in: none of it was ever painted.
  const origin = device();
  const tab = openTab(origin, { stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] }, outbox: [conflict] });
  const seen = watching(tab);
  const opened = tab.open();
  await settle();
  await new Promise(r => setTimeout(r, 300));
  // While the answer is pending, everything that redraws the strip runs: the network flaps, the outbox is re-read.
  tab.val("offlineModeActive = true");
  tab.ctx.renderOfflineStrip();
  await tab.ctx.refreshOfflineOutboxCache();
  tab.val("offlineModeActive = false");
  tab.ctx.renderOfflineStrip();
  assert.deepEqual([tab.strip(), tab.draft(), tab.deck()], [false, "", ""], "a pending open shows the shell and nothing the device kept");
  assert.equal(origin.store.get("desk_dump_draft_v1"), DRAFT, "the stored draft is not overwritten by the empty composer");
  tab.requests[0].answer({ status: 401 });
  await opened;
  await settle();
  seen.stop();
  assert.ok(seen.samples > 50);
  assert.deepEqual([seen.strip, seen.draft, seen.deck], [false, false, false], "nothing private was painted at any point");
  assert.equal(tab.signedOut(), true);
  assert.deepEqual(tab.replaced, ["/"]);

  // 2. The server confirms the sign-in: the strip and the draft come back with the deck.
  const again = device();
  const ok = openTab(again, { stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] }, outbox: [conflict] });
  const okOpen = ok.open();
  await settle();
  assert.deepEqual([ok.strip(), ok.draft()], [false, ""]);
  ok.requests[0].answer({ session: "5e55aaaaaaaaaaaa", items: [card("NEW1")] });
  await okOpen;
  await settle();
  assert.deepEqual([ok.strip(), ok.draft(), ok.deck()], [true, DRAFT, "NEW1"]);
  assert.equal(ok.val("offlineOutboxCache.length"), 1);
  assert.equal(again.store.get("desk_dump_draft_v1"), DRAFT);

  // 3. With no network nothing confirms this open: the last-known session's own deck may paint, and only that.
  const mine = openTab(device(), { onLine: false, stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] }, outbox: [conflict] });
  await mine.open();
  await settle();
  assert.deepEqual([mine.strip(), mine.draft(), mine.deck()], [false, "", "OLD1"]);
  const nobody = makeOrigin();
  nobody.store.set("desk_dump_draft_v1", DRAFT);
  const unknown = openTab(nobody, { onLine: false, stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] }, outbox: [conflict] });
  await unknown.open();
  await settle();
  assert.deepEqual([unknown.strip(), unknown.draft(), unknown.deck()], [false, "", ""], "no confirmed session on this device");
});

// ---- Round 5: the gate is this open's own live answer; storage stays as deployed main wrote it ---------------

// Records exactly as deployed main (00002c1c) writes them: queueOfflineAction() rows and the snapshot record
// (offline.js), the composer autosave (ui_helpers.js, one key), reply drafts with their revision (reply_dock.js).
const MAIN_DRAFT = "ask the bank about OLD1 before Friday";
const MAIN_ROW = {
  id: 1, idempotency_key: "mp_3f9a1c07b2d84e6a5c10f7e2", endpoint: "/api/decide",
  payload: { code: "OLD1", decision: "steer", note: "ship the smaller fix first", expected_revision: 3 },
  label: "Steered OLD1", card_code: "OLD1",
  restore_draft: { note: "ship the smaller fix first", attachments: [], links: [], rev: 3, key: "mp_3f9a1c07b2d84e6a5c10f7e2" },
  created_at: 1765432100000, status: "queued", conflict_message: "",
};
const MAIN_CONFLICT = {
  id: 2, idempotency_key: "mp_a41be09c7d2f4c3e8b6a5d10", endpoint: "/api/snooze", payload: { code: "OLD2", preset: "1h" },
  label: "Snoozed OLD2", card_code: "OLD2", restore_draft: null, created_at: 1765432000000, status: "conflict",
  conflict_message: "Card updated while offline",
};
const MAIN_TAB = { "steer_reply_draft:OLD2": "only the first half", "steer_reply_draft:OLD2@": "4", "steer_ctx_draft:machine:m1": "restart after the backup" };
const MAIN_SNAPSHOT = { key: "latest", data: { items: [card("OLD1"), card("OLD2")] }, synced_at: 1765432000000 };

// A device that ran deployed main: it has never heard of a session name.
function mainDevice({ snapshot = MAIN_SNAPSHOT } = {}) {
  const origin = makeOrigin();
  origin.store.set("desk_dump_draft_v1", MAIN_DRAFT);
  const tabStore = makeStorage();
  for (const [k, v] of Object.entries(MAIN_TAB)) tabStore.setItem(k, v);
  const idb = { outbox: [{ ...MAIN_ROW }, { ...MAIN_CONFLICT }], snapshot: snapshot && JSON.parse(JSON.stringify(snapshot)), seq: 3 };
  return { origin, tabStore, idb };
}
const openOn = (dev, opts = {}) => openTab(dev.origin, { tabStore: dev.tabStore, idb: dev.idb, ...opts });
// Everything the device holds for the operator, read back from where it is kept.
const kept = tab => ({
  draft: tab.ctx.localStorage.getItem("desk_dump_draft_v1"),
  tab: { ...tab.tabStore },
  rows: JSON.parse(tab.val("JSON.stringify(_offlineMemOutbox.slice().sort((a, b) => a.id - b.id))")),
  snapshot: JSON.parse(tab.val("JSON.stringify(_offlineMemSnapshot)")),
});
const AS_MAIN_LEFT_IT = { draft: MAIN_DRAFT, tab: MAIN_TAB, rows: [MAIN_ROW, MAIN_CONFLICT], snapshot: MAIN_SNAPSHOT };
// Everything that could put stored work on screen, send it, or write over it, short of a live answer.
async function tryEverything(tab) {
  await tab.ctx.drainOfflineOutbox();
  await tab.ctx.refreshOfflineOutboxCache();
  tab.val("offlineModeActive = true");
  tab.ctx.renderOfflineStrip();
  tab.val("offlineModeActive = false");
  tab.ctx.renderOfflineStrip();
  tab.val("syncComposer()"); // the empty composer's autosave
  // The controls themselves: a decision, Send on the Home composer, and a write to the queue.
  await tab.ctx.decide("OLD1", "yes");
  await tab.ctx.submitDump();
  assert.equal(await tab.ctx.queueOfflineAction({ endpoint: "/api/decide", payload: { code: "OLD2", decision: "yes" }, label: "Approved OLD2", card_code: "OLD2" }), null);
  assert.equal(tab.val("offlineOutboxCache.length"), 0, "an unconfirmed open has not read the queue");
}
const shown = tab => [tab.strip(), tab.draft(), tab.sent().map(r => r.url)];
const S_A = "5e55aaaaaaaaaaaa";
const S_B = "5e55bbbbbbbbbbbb";

test("deployed-format storage, held open: read-only (Waiting for Steer…), no draft, no strip, no replay, nothing written over", async () => {
  const tab = openOn(mainDevice());
  const opened = tab.open();
  await settle();
  await tryEverything(tab);
  tab.ctx.handleForegroundResume(); // a return to the app asks again; it does not replay
  await new Promise(r => setTimeout(r, 300));
  await tryEverything(tab);
  assert.deepEqual(shown(tab), [false, "", []]);
  assert.equal(tab.stripText(), "");
  assert.equal(tab.deck(), "");
  assert.deepEqual([tab.readOnly(), tab.composerInert()], ["Waiting for Steer…", true]);
  assert.ok(tab.toasts.length >= 4 && tab.toasts.every(t => t === "Waiting for Steer…"), "each refused control says why");
  assert.deepEqual(kept(tab), AS_MAIN_LEFT_IT, "stored work is exactly as it was");
  // Even text that reaches the composer of a pending open is not saved over the stored draft.
  tab.val(`dumpInput.value = "typed while pending"; syncComposer()`);
  assert.equal(kept(tab).draft, MAIN_DRAFT);
  assert.ok(tab.asks().length >= 2 && tab.sent().length === 0);
  opened.catch(() => {});
});

test("deployed-format storage, offline open: a matching stored deck may be read (Offline: read only); drafts and the queue wait for a live answer", async () => {
  // Main's own snapshot names no session, so there is nothing for the last-known identity to match.
  const legacy = openOn(mainDevice(), { onLine: false });
  await legacy.open();
  await settle();
  await tryEverything(legacy);
  assert.deepEqual(shown(legacy), [false, "", []]);
  assert.equal(legacy.deck(), "");
  assert.deepEqual(kept(legacy), AS_MAIN_LEFT_IT);

  // A deck this lane stored for the session the device last confirmed does paint. Nothing else follows it.
  const dev = mainDevice({ snapshot: { ...MAIN_SNAPSHOT, session: S_A } });
  dev.origin.store.set("steer_session_v1", S_A);
  const mine = openOn(dev, { onLine: false });
  await mine.open();
  await settle();
  assert.equal(mine.deck(), "OLD1,OLD2", "the stored deck as it was fetched: the queue is not read, so it hides no card");
  assert.match(mine.stripText(), /^Offline: read only · deck from \S+ ago$/, "the strip says so, and names no queued action");
  assert.deepEqual([mine.readOnly(), mine.composerInert(), mine.root.attrs.has("data-read-only")], ["Offline: read only", true, true]);
  await tryEverything(mine);
  mine.val("offlineModeActive = true"); mine.ctx.renderOfflineStrip();
  assert.deepEqual(shown(mine), [false, "", []], "an offline open is not a confirmed one");
  assert.ok(mine.toasts.length >= 2 && mine.toasts.every(t => /^(Offline: read only|Waiting for Steer…)$/.test(t)));
  assert.deepEqual(kept(mine), { ...AS_MAIN_LEFT_IT, snapshot: { ...MAIN_SNAPSHOT, session: S_A } });
});

test("deployed-format storage, refused open: nothing was shown or sent, and the 401 takes the existing purge", async () => {
  const tab = openOn(mainDevice());
  const seen = { strip: false, draft: false, deck: false, samples: 0 };
  const timer = setInterval(() => { seen.samples += 1; seen.strip ||= tab.strip(); seen.draft ||= tab.draft() !== ""; seen.deck ||= tab.deck() !== ""; }, 1);
  const opened = tab.open();
  await settle();
  await tryEverything(tab);
  await new Promise(r => setTimeout(r, 200));
  tab.asks()[0].answer({ status: 401 });
  await opened;
  await settle();
  clearInterval(timer);
  assert.ok(seen.samples > 50);
  assert.deepEqual([seen.strip, seen.draft, seen.deck], [false, false, false]);
  assert.deepEqual(tab.sent().map(r => r.url), [], "no replay under a sign-in the server refused");
  // The purge is the one deployed main runs on a 401: the offline database goes, the page leaves for sign-in.
  assert.equal(tab.signedOut(), true);
  assert.deepEqual(tab.replaced, ["/"]);
  assert.deepEqual([kept(tab).rows, kept(tab).snapshot], [[], null]);
  assert.equal(kept(tab).draft, MAIN_DRAFT, "which never touched the composer draft, and still does not");
  await tryEverything(tab);
  assert.deepEqual(shown(tab), [false, "", []], "and a signed-out page confirms nothing afterwards");
  assert.equal(tab.composerInert(), true);
});

test("deployed-format storage, valid open: the original draft survives a typing attempt and the queue is sent once, with its payload and key", async () => {
  const dev = mainDevice();
  const tab = openOn(dev);
  const opened = tab.open();
  await settle();
  await tryEverything(tab);
  assert.deepEqual(shown(tab), [false, "", []]);
  // A typing attempt while the answer is held: the composer is inert, and even text that does reach the
  // field (an older browser, a restored form) must not replace the stored draft when the answer arrives.
  assert.equal(tab.composerInert(), true);
  tab.val(`dumpInput.value = "typed while pending"; syncComposer()`);
  assert.equal(kept(tab).draft, MAIN_DRAFT);

  tab.asks()[0].answer({ session: S_A, items: [card("OLD1"), card("OLD2")] });
  await opened;
  await settle();
  await new Promise(r => setTimeout(r, 50));
  assert.equal(tab.draft(), MAIN_DRAFT, "the draft as it was typed before, not what was typed while pending");
  assert.equal(kept(tab).draft, MAIN_DRAFT, "and the stored copy is the original still");
  assert.deepEqual([tab.readOnly(), tab.composerInert(), tab.root.attrs.has("data-read-only")], ["", false, false]);
  assert.equal(tab.strip(), true);
  assert.match(tab.stripText(), /needs review/);
  // One replay: the queued row, with the body and the idempotency key it was queued with. The conflict waits for a person.
  assert.equal(tab.sent().length, 1);
  const [post] = tab.sent();
  assert.equal(post.url, "/api/decide");
  assert.deepEqual(JSON.parse(post.opts.body), { ...MAIN_ROW.payload, delay_seconds: 0 });
  assert.deepEqual({ ...post.opts.headers }, { "Content-Type": "application/json", "X-Idempotency-Key": MAIN_ROW.idempotency_key });
  // More answers while that POST is out (a poll, a return to the app, Sync now) do not send it again.
  const poll = tab.poll();
  tab.ctx.handleForegroundResume();
  await settle();
  for (const ask of tab.asks().slice(1)) ask.answer({ session: S_A, items: [card("OLD1"), card("OLD2")] });
  await poll;
  await settle();
  await new Promise(r => setTimeout(r, 50));
  assert.equal(tab.sent().length, 1, "sent once");
  post.answer({ status: 200 });
  await settle();
  await new Promise(r => setTimeout(r, 50));
  for (const ask of tab.asks()) ask.answer({ session: S_A, items: [card("OLD2")] });
  await settle();
  await new Promise(r => setTimeout(r, 50));
  assert.equal(tab.sent().length, 1, "and not again once the server has taken it");
  const after = kept(tab);
  assert.deepEqual(after.rows, [MAIN_CONFLICT], "the sent row is gone; the conflict is as it was");
  assert.deepEqual(after.tab, MAIN_TAB, "this tab's reply and context drafts are untouched");
  assert.equal(after.draft, MAIN_DRAFT);
  // D509 adds asked_at (when that read was sent), which deployed main's reader ignores.
  assert.deepEqual(Object.keys(after.snapshot).sort(), ["asked_at", "data", "key", "session", "synced_at"], "the snapshot gained only the session that fetched it and when it was asked for");

  // What this page writes is what main wrote: same keys for a draft, same fields for a queued row.
  tab.val(`dumpInput.value = "a newer note"; syncComposer()`);
  assert.equal(tab.ctx.localStorage.getItem("desk_dump_draft_v1"), "a newer note");
  const row = await tab.ctx.queueOfflineAction({ endpoint: "/api/decide", payload: { code: "OLD2", decision: "approve" }, label: "Approved OLD2", card_code: "OLD2" });
  // Outbox actions bind dispatch_session at enqueue so a direct A->B sign-in switch can never replay A's action into B.
  assert.deepEqual(Object.keys(row).sort(), [...Object.keys(MAIN_ROW), "dispatch_session"].sort());
  assert.equal(row.dispatch_session, S_A);
  const NEW_KEYS = ["steer_session_v1", "steer_boot_v1", "steer_auth_epoch_v1", "steer_decided_v1"]; // the lane's own, beside main's
  assert.deepEqual([...dev.origin.store.keys()].filter(k => !NEW_KEYS.includes(k)), ["desk_dump_draft_v1"]);
  assert.deepEqual(Object.keys(dev.tabStore).sort(), Object.keys(MAIN_TAB).sort());
});

test("only a recognizable Steer state answer confirms an open: a 200 sign-in page, a 204 and a body that does not parse stay sealed", async () => {
  const deck = [card("OLD1"), card("OLD2")];
  const NOT_STEER = {
    "a sign-in page served as 200": { status: 200, unparsable: true },
    "an empty 204": { status: 204, unparsable: true },
    "a body from Steer that does not parse": { session: S_A, unparsable: true },
    "JSON with no deck in it": { session: S_A, data: { ok: true } },
    "JSON that is not an object": { session: S_A, data: null },
    "a deck that is not a list": { session: S_A, data: { items: "OLD1" } },
    "a deck with no session header": { items: deck },
    "a session header of another shape": { session: "<!doctype html>", items: deck },
  };
  for (const [what, answer] of Object.entries(NOT_STEER)) {
    const tab = openOn(mainDevice());
    const opened = tab.open();
    await settle();
    tab.asks()[0].answer(answer);
    await opened; // and the open does not throw on it
    await settle();
    await tryEverything(tab);
    assert.deepEqual(shown(tab), [false, "", []], what);
    assert.deepEqual([tab.deck(), tab.readOnly(), tab.composerInert()], ["", "Waiting for Steer…", true], what);
    assert.deepEqual(kept(tab), AS_MAIN_LEFT_IT, `${what}: stored work, the stored deck included, is as it was`);
    assert.equal(tab.ctx.localStorage.getItem("steer_session_v1"), null, `${what}: and names no session for this device`);

    // The same page, once Steer itself answers: confirmed, like any other open.
    const poll = tab.poll();
    await settle();
    tab.asks()[1].answer({ session: S_A, items: deck });
    await poll;
    await settle();
    await new Promise(r => setTimeout(r, 20));
    assert.deepEqual([tab.draft(), tab.readOnly(), tab.sent().map(r => r.url)], [MAIN_DRAFT, "", ["/api/decide"]], what);
  }
});

test("the read-only rule is the first thing every deck control asks, and the shell ships its composer inert", () => {
  const src = f => read(`static/js/${f}`);
  for (const [file, fn] of [["api.js", "decide"], ["api.js", "submitDump"], ["api.js", "parkActionCard"], ["detail.js", "openSnooze"], ["detail.js", "confirmSnooze"], ["detail.js", "unsnoozeCard"], ["system.js", "requestSentryCloseout"]]) {
    assert.match(src(file), new RegExp(`\\n(async )?function ${fn}\\([^\\n]*\\) \\{\\n  if \\(steerReadOnly\\(\\)\\) return;\\n`), `${fn}()`);
  }
  // Reply and Ask open no composer (so restore no tab draft); a silent reopen of the reply dock says nothing.
  assert.match(src("reply_dock.js"), /function openReplyDock\([^\n]*\n  const item = _rdItem\(code\);\n  if \([^\n]*\|\| steerReadOnly\(!focus\)\) return false;/);
  assert.match(src("context_composer.js"), /function openContextComposer\([^\n]*\n  const ref = [^\n]*\n  const page = [^\n]*\n  if \([^\n]*\|\| steerReadOnly\(\)\) return false;/);
  assert.match(src("api.js"), /btn\.onclick = \(\) => \{\n    if \(steerReadOnly\(\)\) return;\n    const open = form\.hidden;/, "Fix and resend");
  // Detail: no conflict label, message or Discard without a confirmed open.
  assert.match(src("detail.js"), /const conflictRow = !steerOpenConfirmed \? null : /);
  // The queue: not read and not written.
  const offline = src("offline.js");
  assert.match(offline, /if \(steerOpenConfirmed\) offlineOutboxCache = await idbListOutbox\(\);/);
  assert.match(offline, /if \(reqGen !== offlineAuthGeneration \|\| !steerOpenConfirmed\) return null;/);
  assert.equal(offline.match(/offlineOutboxCache = await idbListOutbox\(\)/g).length, 3, "the other two reads are inside the drain, which an unconfirmed open cannot start");
  // The shell: inert before any script has run, and it already says why.
  const html = read("static/index.html");
  assert.match(html, /<div class="composer" id="composer" inert>/);
  assert.match(html, /<textarea id="dumpInput" rows="1" placeholder="Waiting for Steer…" aria-label="Message"><\/textarea>/);
  assert.match(read("static/css/components.css"), /html\[data-read-only\] :is\([^)]*\.actions[^)]*\) \{\n  opacity: 0\.45;\n\}/);
  // The stored draft wins at confirmation; nothing else calls the restore.
  assert.match(APP_JS, /if \(saved\) dumpInput\.value = saved;/);
  assert.equal((APP_JS + src("api.js") + STATE_JS).match(/restoreDumpDraft\(\)/g).length, 2, "its definition and confirmOpen()'s call");
});

test("every replay trigger asks the server first, and only a live answer confirms an open", () => {
  const api = read("static/js/api.js"), offline = read("static/js/offline.js") + read("static/js/link.js");
  // Reconnect: a small ping first. Its answer may send the queue only for an open already confirmed, under the very
  // sign-in that confirmed it, with no sign-out since; any other open asks for its deck, as before.
  assert.doesNotMatch(APP_JS, /drainOfflineOutbox/);
  const back = offline.match(/\nasync function linkBack\(session\) \{[\s\S]*?\n\}\n/)[0];
  assert.match(back, /const same = steerOpenConfirmed && session && session === confirmedSession\(\) && linkEpoch === steerAuthEpoch\(\);\n  const out = same \? await drainOfflineOutbox\(\)/);
  assert.equal(api.match(/noteLinkUp\(reqEpoch\)/g).length, 1, "the epoch is remembered only beside a confirmed deck");
  assert.doesNotMatch(api.match(/\nasync function handleForegroundResume\([\s\S]*?\n\}\n/)[0], /drainOfflineOutbox/, "resume");
  assert.doesNotMatch(offline, /onclick = \(\) => \{ drainOfflineOutbox/, "Sync now");
  assert.match(offline, /syncBtn\.onclick = \(\) => \{ loadState\(true\); \};/);
  const callers = (api + APP_JS + read("static/js/state.js") + offline).match(/drainOfflineOutbox\(/g).length;
  assert.equal(callers, 3, "the definition, loadState()'s one call and linkBack()'s");
  assert.match(offline, /async function drainOfflineOutbox\(\) \{\n  if \(!steerOpenConfirmed \|\| /);
  // confirmOpen() is called in one place: after this open's own request came back 200 and still current.
  assert.equal(api.match(/confirmOpen\(/g).length, 1);
  const load = api.slice(api.indexOf("async function loadState("));
  assert.ok(load.indexOf("if (!res.ok) {") < load.indexOf("confirmOpen();"));
  // ...named its session and parsed into a deck: the three checks sit directly above the call.
  assert.ok(load.indexOf("if (!/^[0-9a-f]{16}$/.test(session) || !data || !Array.isArray(data.items)) return;\n  await confirmOpen();\n  if (!current()) return;") > load.indexOf("data = await res.json()"));
  const hydrate = load.slice(load.indexOf("const hydrateOffline = async"), load.indexOf("if (isDeviceOffline())"));
  assert.doesNotMatch(hydrate, /confirmOpen/, "an offline open is never a confirmed one");
  // No session tags anywhere in what the device keeps for the operator.
  assert.doesNotMatch(api + offline + APP_JS + UI_JS + STATE_JS, /steerOpenSession|steer_tab_session|DRAFT_KEY \+ "@"|session: steer|X-Steer-Session": /);
});

test("a reopen shows only the shell until the server names the session, then its own stored deck", async () => {
  const origin = makeOrigin();
  origin.store.set("steer_session_v1", "5e55aaaaaaaaaaaa");
  const tab = openTab(origin, { stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1"), card("OLD2")] } });
  assert.equal(tab.requests.length, 1, "theme_boot.js already asked for live state");

  const opened = tab.open();
  await settle();
  await new Promise(r => setTimeout(r, 300)); // well past the stored-deck read budget
  assert.equal(tab.deck(), "", "a pending online open paints nothing private");
  assert.equal(tab.els.headerStatusText.textContent, "");
  assert.equal(tab.requests.length, 1, "and asks the server once");

  // Status line and headers arrive first; the body is still on the wire.
  tab.requests[0].answer({ session: "5e55aaaaaaaaaaaa", items: [card("NEW1")], bodyLater: true });
  await settle();
  assert.equal(tab.deck(), "OLD1,OLD2", "the session is confirmed: its stored deck paints while the body arrives");
  assert.equal(tab.val("knownCodes"), null, "still a cold boot for the live payload");

  tab.requests[0].finishBody();
  await opened;
  assert.equal(tab.deck(), "NEW1");
  assert.equal(tab.storedSnapshot().session, "5e55aaaaaaaaaaaa");
  assert.deepEqual(tab.storedSnapshot().data.items.map(i => i.code), ["NEW1"]);
});

test("a replaced session never sees the prior session's deck", async () => {
  const origin = makeOrigin();
  origin.store.set("steer_session_v1", "5e55aaaaaaaaaaaa");
  const tab = openTab(origin, { stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] } });
  const painted = [];
  const watch = setInterval(() => painted.push(tab.deck()), 1);
  watch.unref();
  const opened = tab.open();
  await settle();
  // Someone else has signed in on this device since: the server answers as another session.
  tab.requests[0].answer({ session: "5e55bbbbbbbbbbbb", items: [card("MINE1")], bodyLater: true });
  await settle();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(tab.deck(), "", "the stored deck belongs to another session");
  tab.requests[0].finishBody();
  await opened;
  clearInterval(watch);
  assert.equal(tab.deck(), "MINE1");
  assert.ok(!painted.some(text => text.includes("OLD1")), "the prior deck was never on screen");
  assert.equal(tab.storedSnapshot().session, "5e55bbbbbbbbbbbb", "the stored deck is rebound to the session that fetched it");
  assert.equal(origin.store.get("steer_session_v1"), "5e55bbbbbbbbbbbb");

  // A deck stored before decks were bound to a session, or by a server that names none, is never painted.
  // And an answer that names no session is not a Steer state answer at all: that open stays read-only.
  for (const stored of [{ items: [card("OLD1")] }, { session: "", items: [card("OLD1")] }]) {
    const legacy = openTab(makeOrigin(), { stored });
    const p = legacy.open();
    await settle();
    legacy.requests[0].answer({ session: stored.session === "" ? "" : "5e55aaaaaaaaaaaa", items: [card("NEW1")], bodyLater: true });
    await settle();
    assert.equal(legacy.deck(), "");
    legacy.requests[0].finishBody();
    await p;
    assert.deepEqual([legacy.deck(), legacy.readOnly()], stored.session === "" ? ["", "Waiting for Steer…"] : ["NEW1", ""]);
  }
});

test("a revoked session never sees the prior deck: the open blanks, purges and leaves for sign-in", async () => {
  const origin = makeOrigin();
  origin.store.set("steer_session_v1", "5e55aaaaaaaaaaaa");
  origin.store.set("steer_boot_v1", "43,1");
  const tab = openTab(origin, { stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] } });
  const painted = [];
  const watch = setInterval(() => painted.push(tab.deck()), 1);
  watch.unref();
  const opened = tab.open();
  await settle();
  await new Promise(r => setTimeout(r, 30));
  tab.requests[0].answer({ status: 401 });
  await opened;
  await settle();
  clearInterval(watch);
  assert.ok(painted.length > 5 && painted.every(text => text === ""), "nothing private was painted at any point");
  assert.equal(tab.signedOut(), true);
  assert.equal(tab.els.signedOut.hidden, false);
  assert.equal(tab.storedSnapshot(), null, "the stored deck is gone");
  assert.equal(origin.store.has("steer_session_v1"), false);
  assert.equal(origin.store.has("steer_boot_v1"), false);
  assert.deepEqual(tab.replaced, ["/"], "the sign-in page is next");

  // The page is finished: later polls ask nothing and paint nothing, and it never loops to sign-in.
  await tab.poll();
  await tab.ctx._applyStatePayload({ items: [card("LATE1")] }, { fromCache: false });
  assert.equal(tab.requests.length, 1);
  assert.equal(tab.deck(), "");
  assert.deepEqual(tab.replaced, ["/"]);
});

test("with no network the stored deck paints only for the session this device last confirmed", async () => {
  const mine = makeOrigin();
  mine.store.set("steer_session_v1", "5e55aaaaaaaaaaaa");
  const tab = openTab(mine, { onLine: false, stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] } });
  assert.equal(tab.requests.length, 0, "no request while the device says it is offline");
  await tab.open();
  assert.equal(tab.deck(), "OLD1");
  assert.equal(tab.val("offlineModeActive"), true);

  const cases = {
    "no confirmed session on this device": o => {},
    "another session was confirmed since": o => o.store.set("steer_session_v1", "5e55bbbbbbbbbbbb"),
  };
  for (const [name, prepare] of Object.entries(cases)) {
    const other = makeOrigin();
    prepare(other);
    const t = openTab(other, { onLine: false, stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] } });
    await t.open();
    assert.equal(t.deck(), "", name);
  }

  // The network drops mid-request: same rule.
  const dropped = openTab(makeOrigin(), { stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] } });
  const p = dropped.open();
  await settle();
  dropped.requests[0].fail();
  await p;
  assert.equal(dropped.deck(), "", "no confirmed session, no paint");
});

test("opening a stored card (Inspect on a queued action) follows the same rule", async () => {
  const row = { card_code: "OLD1" };
  const opened = [];
  const prepare = (origin, opts) => {
    const t = openTab(origin, { onLine: false, stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] }, ...opts });
    t.ctx.openDetail = (code, item) => opened.push(item.code);
    return t;
  };
  const mine = makeOrigin();
  mine.store.set("steer_session_v1", "5e55aaaaaaaaaaaa");
  assert.equal(await prepare(mine).ctx.inspectOfflineConflict(row), true);
  assert.deepEqual(opened, ["OLD1"]);

  const other = makeOrigin();
  other.store.set("steer_session_v1", "5e55bbbbbbbbbbbb");
  assert.equal(await prepare(other).ctx.inspectOfflineConflict(row), false, "another session's stored card is not opened");
  assert.equal(await prepare(makeOrigin()).ctx.inspectOfflineConflict(row), false, "no confirmed session, no card");
  assert.deepEqual(opened, ["OLD1"]);
});

test("two-tab revoke: a 401 in one tab blanks the other at once and fences what it has in flight", async () => {
  const origin = makeOrigin();
  const a = await liveTab(origin, "5e55aaaaaaaaaaaa", ["AB1", "AB2"]);
  const b = await liveTab(origin, "5e55aaaaaaaaaaaa", ["AB1", "AB2"]);
  b.els.detailPage.textContent = "card AB1, opened";
  assert.ok(b.storedSnapshot(), "tab B holds a stored deck");

  // Tab B has a poll in flight, dispatched while the session was still good.
  const bPoll = b.poll();
  await settle();
  assert.equal(b.requests.length, 2);

  // Tab A polls and is refused: the sign-in was revoked.
  const aPoll = a.poll();
  await settle();
  a.requests[1].answer({ status: 401 });
  await aPoll;
  assert.equal(a.signedOut(), true);
  assert.equal(a.deck(), "");
  assert.deepEqual(a.replaced, ["/"]);

  // Tab B heard it without asking the server anything, before its own request came back.
  assert.equal(b.signedOut(), true, "the other open tab is blanked at once");
  assert.equal(b.deck(), "");
  assert.equal(b.els.filters.textContent, "");
  assert.equal(b.els.headerStatusText.textContent, "");
  assert.equal(b.els.detailPage.textContent, "", "an open card is blanked too");
  assert.equal(b.els.signedOut.hidden, false);
  assert.equal(b.val("allItems.length"), 0);
  assert.deepEqual(b.replaced, ["/"]);

  // B's in-flight request now answers 200 with the deck as it was before the revocation.
  b.requests[1].answer({ session: "5e55aaaaaaaaaaaa", items: [card("AB1"), card("AB2"), card("AB3")] });
  await bPoll;
  await settle();
  assert.equal(b.deck(), "", "a pre-revocation answer never repaints");
  assert.equal(b.storedSnapshot(), null, "and never refills the stored deck");
  assert.equal(origin.store.has("steer_session_v1"), false);

  // The same when the news comes from the service worker (app.js calls the purge on steer-auth-revoked).
  const c = await liveTab(makeOrigin(), "5e55aaaaaaaaaaaa", ["CD1"]);
  await c.workerSaysRevoked();
  assert.equal(c.signedOut(), true);
  assert.equal(c.deck(), "");
  assert.equal(c.storedSnapshot(), null);
  assert.deepEqual(c.replaced, ["/"]);
});

test("two-tab revoke: a stored-deck read that is pending when the sign-out lands is never painted", async () => {
  const origin = makeOrigin();
  origin.store.set("steer_session_v1", "5e55aaaaaaaaaaaa");
  const a = await liveTab(origin, "5e55aaaaaaaaaaaa", ["AB1"]);
  // Tab B is offline-opening from its stored deck: the read has started, nothing is painted yet.
  const b = openTab(origin, { onLine: false, stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] } });
  const opening = b.open();
  assert.equal(b.deck(), "");
  // Tab A is refused before B's read completes.
  const aPoll = a.poll();
  await settle(1);
  a.requests[1].answer({ status: 401 });
  await aPoll;
  await opening;
  await settle();
  assert.equal(b.deck(), "", "the pending read is discarded");
  assert.equal(b.signedOut(), true);
  assert.equal(b.storedSnapshot(), null);
});

test("revoke-during-prefetch: the boot request is bound to the auth epoch at dispatch", async () => {
  // 1. Another tab signs out while this tab's boot request is on the wire and its scripts are still
  //    loading, so this tab has not heard about it by any event: the moved epoch alone discards the answer.
  const origin = makeOrigin();
  const other = await liveTab(origin, "5e55aaaaaaaaaaaa", ["AB1"]);
  const tab = openTab(origin, { stored: null });
  tab.deaf = true;
  assert.equal(tab.requests.length, 1, "dispatched by theme_boot.js under the epoch of that moment");
  const otherPoll = other.poll();
  await settle();
  other.requests[1].answer({ status: 401 });
  await otherPoll;

  // The boot request was answered 200 by the server just before the revocation took effect.
  tab.requests[0].answer({ session: "5e55aaaaaaaaaaaa", items: [card("AB1"), card("AB2")] });
  const opened = tab.open();
  await settle();
  assert.equal(tab.deck(), "", "an answer from before the sign-out is not painted");
  assert.equal(tab.storedSnapshot(), null, "nor written to IndexedDB");
  assert.equal(origin.store.has("steer_session_v1"), false, "nor taken as a confirmed session");
  assert.notEqual(origin.store.get("steer_auth_epoch") || "", "", "the sign-out moved the shared epoch");
  assert.equal(tab.requests.length, 2, "the open asks again under the current epoch");
  tab.requests[1].answer({ status: 401 });
  await opened;
  assert.equal(tab.signedOut(), true);
  assert.equal(tab.deck(), "");
  assert.equal(tab.storedSnapshot(), null);

  // 2. The sign-out lands in this tab (a 401 on another request) while the open is awaiting the boot answer.
  const solo = openTab(makeOrigin(), { stored: { session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] } });
  const soloOpen = solo.open();
  await settle();
  await solo.ctx.purgeOfflineDataOnAuthFailure();
  assert.equal(solo.val("steerBootState"), null);
  solo.requests[0].answer({ session: "5e55aaaaaaaaaaaa", items: [card("AB1")] });
  await soloOpen;
  await settle();
  assert.equal(solo.deck(), "", "the boot answer is discarded after a revocation in this tab");
  assert.equal(solo.storedSnapshot(), null);
  assert.equal(solo.signedOut(), true);

  // 3. The sign-out lands before the open even starts (the purge ran while the scripts loaded).
  const early = openTab(makeOrigin(), { stored: null });
  early.requests[0].answer({ session: "5e55aaaaaaaaaaaa", items: [card("AB1")] });
  await early.ctx.purgeOfflineDataOnAuthFailure();
  await early.open();
  await settle();
  assert.equal(early.deck(), "");
  assert.equal(early.storedSnapshot(), null);
});

test("the boot answer is used once, and only while it is fresh", async () => {
  const tab = openTab(makeOrigin());
  const opened = tab.open();
  await settle();
  tab.requests[0].answer({ session: "5e55aaaaaaaaaaaa", items: [card("ZZ9")] });
  await opened;
  assert.equal(tab.deck(), "ZZ9");
  assert.equal(tab.requests.length, 1, "no second request for the first payload");
  assert.equal(tab.val("steerBootState"), null);
  const poll = tab.poll();
  await settle();
  assert.equal(tab.requests.length, 2, "later calls ask again");
  tab.requests[1].answer({ session: "5e55aaaaaaaaaaaa", items: [card("ZZ9")] });
  await poll;

  // An answer nobody collected for ten seconds is too old to paint as live.
  const stale = openTab(makeOrigin());
  stale.requests[0].answer({ session: "5e55aaaaaaaaaaaa", items: [card("OLD1")] });
  stale.advance(15000);
  const p = stale.open();
  await settle();
  assert.equal(stale.requests.length, 2);
  assert.equal(stale.deck(), "");
  stale.requests[1].answer({ session: "5e55aaaaaaaaaaaa", items: [card("NEW1")] });
  await p;
  assert.equal(stale.deck(), "NEW1");

  // The boot request failed: a network error like any other, without asking twice.
  const failed = openTab(makeOrigin());
  failed.requests[0].fail();
  await failed.open();
  assert.equal(failed.requests.length, 1);
  assert.equal(failed.val("offlineModeActive"), true);
});

// HS630 round 5: photo eligibility through the real loadState. Each /api/state read is numbered and bound to
// the session its answer names; once a newer read is accepted an older one confirms, saves and applies nothing.
const SA = "aaaaaaaaaaaaaaaa", SB = "bbbbbbbbbbbbbbbb";
const PID = "a1".repeat(12);
const photoState = (codes, hidden) => ({ items: codes.map(card), mix_photos: [{ id: PID, width: 800, height: 1000, hidden }] });
async function photoTab(origin = makeOrigin()) {
  const tab = openTab(origin);
  vm.runInContext(read("static/js/mix_photos.js"), tab.ctx, { filename: "mix_photos.js" });
  tab.ctx.showLiveBanner = () => {}; // later polls bring new codes; the banner's DOM is not part of this harness
  tab.photos = () => tab.val("visibleMixPhotos().map(p => p.id).join(',')");
  tab.session = () => tab.val("confirmedSession()");
  const opened = tab.open();
  await settle();
  tab.requests[0].answer({ session: SA, data: photoState(["A0"], false) });
  await opened;
  assert.equal(tab.photos(), PID, "A's live hidden:false: in rotation for A");
  return tab;
}

for (const first of ["A", "B"]) {
  test(`HS630 r5: A's snapshot save finishing after B was confirmed applies nothing (${first}'s save finishes first)`, async () => {
    const tab = await photoTab();
    const realSave = tab.ctx.saveOfflineSnapshot;
    const held = {};
    tab.ctx.saveOfflineSnapshot = (data, gen, session) => {
      const done = realSave(data, gen, session); // the write itself keeps its order, as IndexedDB does
      return new Promise(r => { held[session === SA ? "A" : "B"] = () => r(done); });
    };
    const pa = tab.poll(), pb = tab.poll();
    await settle();
    tab.asks()[1].answer({ session: SA, data: photoState(["A1"], false) });
    await settle();
    assert.equal(typeof held.A, "function", "A's read is held in its snapshot save");
    tab.asks()[2].answer({ session: SB, data: photoState(["B1"], true) });
    await settle();
    assert.equal(tab.session(), SB);
    for (const who of first === "A" ? ["A", "B"] : ["B", "A"]) {
      held[who]();
      await settle();
      assert.equal(tab.session(), SB, `after ${who}'s save: B stays confirmed`);
      assert.equal(tab.photos(), "", `after ${who}'s save: A's hidden:false is not eligible under B`);
    }
    await Promise.all([pa, pb]);
    assert.equal(tab.deck(), "B1", "the older read painted nothing");
  });

  test(`HS630 r5: an older A response never resets the page to A or supplies B's photo rows (${first} answers first)`, async () => {
    const tab = await photoTab();
    const pa = tab.poll(), pb = tab.poll();
    await settle();
    const [askA, askB] = [tab.asks()[1], tab.asks()[2]];
    const answerA = () => askA.answer({ session: SA, data: photoState(["A1"], false) });
    const answerB = () => askB.answer({ session: SB, data: photoState(["B1"], true) });
    if (first === "A") { answerA(); await pa; answerB(); await pb; }
    else { answerB(); await pb; answerA(); await pa; } // A's earlier request arrives after B's read completed
    await settle();
    assert.equal(tab.session(), SB);
    assert.equal(tab.ctx.localStorage.getItem("steer_session_v1"), SB);
    assert.equal(tab.deck(), "B1");
    assert.equal(tab.photos(), "", "B's own live hidden:true decides");
    assert.equal(tab.storedSnapshot().session, SB, "the device keeps B's deck");
  });
}

test("HS630 r5: a newer live answer without a photo list leaves nothing eligible, and a cached paint cannot bring it back", async () => {
  const tab = await photoTab();
  const p = tab.poll();
  await settle();
  tab.asks()[1].answer({ session: SA, data: { items: [], mix_photos: null } });
  await p;
  assert.equal(tab.photos(), "", "mix_photos:null is an unknown inventory for that live read");
  // The network fails and the stored deck (with the old hidden:false row) paints from the device.
  vm.runInContext("_offlineMemSnapshot = __rec", Object.assign(tab.ctx, { __rec: { key: "latest", data: photoState(["A0"], false), synced_at: 1, session: SA } }));
  const q = tab.poll();
  await settle();
  tab.asks()[2].fail();
  await q;
  assert.equal(tab.deck(), "A0", "the stored deck did paint");
  assert.equal(tab.photos(), "", "a cached hidden:false authorizes nothing");
  const r = tab.poll();
  await settle();
  tab.asks()[3].answer({ session: SA, data: photoState(["A2"], false) });
  await r;
  assert.equal(tab.photos(), PID, "a fresh live hidden:false does");
});

test("HS630 r6: after another tab stores B, A's delayed hidden:false makes nothing eligible and authorizes no vote; B's own read does", async () => {
  const origin = makeOrigin();
  const tab = await photoTab(origin);
  const p = tab.poll();
  await settle();
  origin.storageFor({ tab: null }).setItem("steer_session_v1", SB); // another tab confirmed B; no 401 here
  tab.asks()[1].answer({ session: SA, data: photoState(["A1"], false) });
  await p;
  assert.equal(tab.photos(), "", "a read under page A / device B makes no photo eligible");
  assert.equal(await tab.ctx.hideMixPhoto(PID), false);
  assert.equal(tab.sent().length, 0, "and authorizes no vote");
  // The valid replacement: this page's next live answer confirms B, and B's own row decides.
  const q = tab.poll();
  await settle();
  tab.asks()[2].answer({ session: SB, data: photoState(["B1"], false) });
  await q;
  assert.equal(tab.session(), SB);
  assert.equal(tab.photos(), PID);
  tab.ctx.hideMixPhoto(PID);
  await settle();
  assert.deepEqual(tab.sent().map(r => JSON.parse(r.opts.body)), [{ item_id: PID, kind: "photo", vote: "down" }]);
});

test("HS630 r6: A waiting on its notification ack never makes its photo row count after B's read", async () => {
  const tab = await photoTab();
  let ackA;
  tab.ctx.handlePendingInApp = () => new Promise(r => { ackA = () => r([]); });
  const pa = tab.poll();
  await settle();
  tab.asks()[1].answer({ session: SA, data: photoState(["A1"], false) });
  await settle();
  assert.equal(typeof ackA, "function", "A is held in handlePendingInApp");
  tab.ctx.handlePendingInApp = async () => [];
  const pb = tab.poll();
  await settle();
  tab.asks()[2].answer({ session: SB, data: photoState(["B1"], true) });
  await pb;
  assert.equal(tab.photos(), "");
  ackA();
  await pa;
  await settle();
  assert.equal(tab.session(), SB);
  assert.equal(tab.photos(), "", "B's live hidden:true still decides");
});

for (const boot of [true, false]) {
  test(`HS630 r7: a cold open whose A answer lands after another tab stored B counts for no photo and sends no vote (${boot ? "boot fetch" : "loadState's own fetch"})`, async () => {
    const origin = makeOrigin();
    origin.store.set("steer_session_v1", SA); // the device starts at A; this page has no session in memory
    const tab = openTab(origin, { now: boot ? 40 : 20000 });
    vm.runInContext(read("static/js/mix_photos.js"), tab.ctx, { filename: "mix_photos.js" });
    tab.ctx.showLiveBanner = () => {};
    const photos = () => tab.val("visibleMixPhotos().map(p => p.id).join(',')");
    const opened = tab.open();
    await settle();
    assert.equal(tab.val("steerSession"), "");
    origin.storageFor({ tab: null }).setItem("steer_session_v1", SB); // another tab confirms B, no 401 here
    tab.asks().at(-1).answer({ session: SA, data: photoState(["A1"], false) });
    await opened;
    assert.equal(photos(), "", "the superseded open makes no photo eligible");
    assert.equal(await tab.ctx.hideMixPhoto(PID), false);
    assert.equal(tab.sent().length, 0, "and sends no vote");
    // The genuine replacement: a fresh read whose answer is B confirms B, and B's own row decides.
    const q = tab.poll();
    await settle();
    tab.asks().at(-1).answer({ session: SB, data: photoState(["B1"], false) });
    await q;
    assert.equal(tab.val("confirmedSession()"), SB);
    assert.equal(photos(), PID);
    tab.ctx.hideMixPhoto(PID);
    await settle();
    assert.deepEqual(tab.sent().map(r => JSON.parse(r.opts.body)), [{ item_id: PID, kind: "photo", vote: "down" }]);
  });
}

test("HS630 r8: a warm tab's B answer after another tab confirmed C counts for no photo and sends no vote", async () => {
  const SC = "cccccccccccccccc";
  const origin = makeOrigin();
  const tab = await photoTab(origin); // A in memory and in the device slot
  const p = tab.poll();
  await settle();
  origin.storageFor({ tab: null }).setItem("steer_session_v1", SC); // another tab confirms C, no 401 here
  tab.asks()[1].answer({ session: SB, data: photoState(["B1"], false) });
  await p;
  assert.equal(tab.photos(), "", "the device slot moved to C while B was in flight: no photo counts");
  assert.equal(await tab.ctx.hideMixPhoto(PID), false);
  assert.equal(tab.sent().length, 0, "and no vote is sent");
  // A fresh read whose answer matches the device slot it started with decides.
  const q = tab.poll();
  await settle();
  tab.asks()[2].answer({ session: tab.ctx.localStorage.getItem("steer_session_v1"), data: photoState(["B2"], false) });
  await q;
  assert.equal(tab.photos(), PID);
  tab.ctx.hideMixPhoto(PID);
  await settle();
  assert.deepEqual(tab.sent().map(r => JSON.parse(r.opts.body)), [{ item_id: PID, kind: "photo", vote: "down" }]);
});

// ---- D509: a replied card never comes back from a read sent before the server took the reply --------------

const SD = "d509aaaaaaaaaaaa";
// /api/decide's answer for a taken reply, exactly as desk_d.decide_item() shapes it (an ack, then a steer).
const realAck = (code, over = {}) => ({ code, owner: "personal", status: "delivered", reply: "Acknowledged", decision_id: "1781bfdc52d10dc9", revision_count: 1, ...over });
const realAnswered = (code, over = {}) => realAck(code, { status: "answered", reply: "A: Publish it", decision_id: "2419378c7917c362", ...over });
// The clock moves on between a reply and a later read (past the harness boot clock, which reads 40 ms).
const tick = () => new Promise(r => setTimeout(r, 60));

// decide()'s neighbours from other scripts, reduced to no-ops (the real decide(), loadState() and offline.js run).
async function decidingTab(origin, codes, opts = {}) {
  const tab = opts.idb ? openTab(origin, opts) : await liveTab(origin, SD, codes);
  vm.runInContext(`
    var activeDetailItem = null, lastTapPos = null, steerAttachments = {}, steerLinks = {};
    const UNDO_WINDOW_SECONDS = 12;
    function steerReadOnly() { return false; } function triggerHaptic() {} function spawnBurst() {}
    function clearShownNotification() {} function closeDetail() {} function formatDecisionUndoSummary() { return ""; }
    function showDecisionUndo() {}
  `, tab.ctx);
  tab.ctx.showLiveBanner = () => {};
  tab.decide = (code, decision) => { const p = tab.ctx.decide(code, decision); p.catch(() => {}); return p; };
  tab.post = () => tab.sent().filter(r => r.url === "/api/decide").at(-1);
  tab.confirm = code => tab.post().answer({ data: realAck(code) });
  return tab;
}
const pollAnswered = async (tab, codes) => {
  const p = tab.poll();
  await settle();
  tab.asks().at(-1).answer({ session: SD, items: codes.map(card) });
  await p;
  await settle();
};

for (const when of ["before the tap", "while the reply is in flight"]) {
  test(`D509: a replied card stays gone when a read sent ${when} lands after the reply`, async () => {
    const tab = await decidingTab(makeOrigin(), ["A1", "B1"]);
    let stale = when === "before the tap" ? tab.poll() : null;
    const sent = tab.decide("A1", "ack");
    await settle();
    assert.equal(tab.deck(), "B1", "the tap clears the card at once");
    if (!stale) { stale = tab.poll(); await settle(); }
    const staleAsk = tab.asks().at(-1);
    tab.confirm("A1");
    await settle();
    const freshAsk = tab.asks().at(-1);
    assert.notEqual(freshAsk, staleAsk, "decide() asks for a fresh deck after the server took the reply");
    // The server read for the older ask predates the reply: it still lists A1.
    staleAsk.answer({ session: SD, items: [card("A1"), card("B1")] });
    await stale;
    await settle();
    assert.equal(tab.deck(), "B1", "an answer from before the reply never paints the replied card back");
    freshAsk.answer({ session: SD, items: [card("B1")] });
    await sent;
    assert.equal(tab.deck(), "B1");
    // Later, an agent reopens A1: a read sent after the reply shows it again.
    await tick();
    await pollAnswered(tab, ["A1", "B1"]);
    assert.equal(tab.deck(), "A1,B1");
  });
}

for (const order of ["after the fresh deck painted", "before the fresh deck lands"]) {
  test(`D509 Security 1: an older read held in its notification ack paints nothing stale when it resumes ${order}`, async () => {
    const tab = await decidingTab(makeOrigin(), ["A1", "B1"]);
    let release;
    tab.ctx.handlePendingInApp = () => { tab.ctx.handlePendingInApp = async () => []; return new Promise(r => { release = () => r([]); }); };
    const old = tab.poll();
    await settle();
    tab.asks().at(-1).answer({ session: SD, items: [card("A1"), card("B1")] });
    await settle();
    assert.equal(typeof release, "function", "the older read is held inside handlePendingInApp, already filtered");
    const sent = tab.decide("A1", "ack");
    await settle();
    tab.confirm("A1");
    await settle();
    const freshAsk = tab.asks().at(-1);
    if (order === "after the fresh deck painted") {
      freshAsk.answer({ session: SD, items: [card("B1")] });
      await sent;
      assert.equal(tab.deck(), "B1");
    }
    release();
    await old;
    await settle();
    assert.equal(tab.deck(), "B1", "the resumed older read never paints A1 back");
    if (order === "before the fresh deck lands") {
      freshAsk.answer({ session: SD, items: [card("B1")] });
      await sent;
      assert.equal(tab.deck(), "B1");
    }
    await tick();
    await pollAnswered(tab, ["A1", "B1"]);
    assert.equal(tab.deck(), "A1,B1", "a read sent after the reply may still reopen A1");
  });
}

test("D509 Security 2: a deck an older read saved after the reply never shows the replied card on a reopen", async () => {
  const origin = makeOrigin();
  const tab = await decidingTab(origin, ["A1", "B1"]);
  const old = tab.poll();
  await settle();
  const oldAsk = tab.asks().at(-1);
  const sent = tab.decide("A1", "ack");
  await settle();
  tab.confirm("A1");
  await settle();
  // The fresh read stays pending; the older answer lands now and is the last deck saved on the device.
  oldAsk.answer({ session: SD, items: [card("A1"), card("B1")] });
  await old;
  await settle();
  assert.equal(tab.deck(), "B1");
  assert.deepEqual(tab.storedSnapshot().data.items.map(i => i.code), ["A1", "B1"], "the late save still holds the older answer");
  const reopenFrom = async (src, live) => {
    const page = await decidingTab(origin, [], { idb: src.idb() });
    const opened = page.open();
    await settle();
    page.requests[0].answer({ session: SD, items: live.map(card), bodyLater: true });
    await settle();
    const painted = page.deck();
    page.requests[0].finishBody();
    await opened;
    await settle();
    return [painted, page.deck()];
  };
  assert.deepEqual(await reopenFrom(tab, ["B1"]), ["B1", "B1"], "the stored deck paints without A1 while the live body is held");
  tab.asks().at(-1).answer({ session: SD, items: [card("B1")] });
  await sent;
  // Control: a live read sent after the reply reopens A1, and a reopen from the deck it saved shows A1.
  await tick();
  await pollAnswered(tab, ["A1", "B1"]);
  assert.equal(tab.deck(), "A1,B1");
  assert.deepEqual(await reopenFrom(tab, ["A1", "B1"]), ["A1,B1", "A1,B1"]);
});

test("D509: the replied-card marks are kept on the device only until sign-out", async () => {
  const origin = makeOrigin();
  const tab = await decidingTab(origin, ["A1", "B1"]);
  const sent = tab.decide("A1", "ack");
  await settle();
  tab.confirm("A1");
  await settle();
  tab.asks().at(-1).answer({ session: SD, items: [card("B1")] });
  await sent;
  assert.deepEqual(JSON.parse(origin.store.get("steer_decided_v1")), { session: SD, marks: { A1: tab.val("_decidedMem.get('A1').at") } });
  await tab.workerSaysRevoked();
  assert.equal(origin.store.has("steer_decided_v1"), false);
});

// ---- D509 Security r2: a mark is made only by this card's acknowledgement, for this sign-in, and holds in memory ----

const marks = origin => origin.store.get("steer_decided_v1") ?? null;

test("D509 Security r2-1: a reply answered after sign-out writes no mark, and a later sign-in inherits none", async () => {
  const origin = makeOrigin();
  const tab = await decidingTab(origin, ["A1", "B1"]);
  const sent = tab.decide("A1", "ack");
  await settle();
  await tab.workerSaysRevoked(); // sign-out purges the device while the reply is still out
  tab.confirm("A1"); // a valid answer for A1, arriving late
  await sent;
  await settle();
  assert.equal(marks(origin), null, "the purged record is not recreated");
  assert.equal(tab.val("_decidedMem.size"), 0, "and the old page keeps no mark either");
  // A fresh sign-in on the device paints A1 from its first live read.
  const next = await decidingTab(origin, ["A1", "B1"]);
  assert.equal(next.deck(), "A1,B1");
});

test("D509 Security r2-2: when the device copy cannot be written, this tab still never repaints the replied card", async () => {
  const origin = makeOrigin();
  const tab = await decidingTab(origin, ["A1", "B1"]);
  const setItem = tab.ctx.localStorage.setItem;
  tab.ctx.localStorage.setItem = (k, v) => {
    if (k === "steer_decided_v1") throw Object.assign(new Error("QuotaExceededError"), { name: "QuotaExceededError" });
    return setItem(k, v);
  };
  const stale = tab.poll();
  const sent = tab.decide("A1", "ack");
  await settle();
  const staleAsk = tab.asks().at(-1);
  tab.confirm("A1");
  await settle();
  const freshAsk = tab.asks().at(-1);
  assert.equal(marks(origin), null, "the write failed");
  staleAsk.answer({ session: SD, items: [card("A1"), card("B1")] });
  await stale;
  await settle();
  assert.equal(tab.deck(), "B1", "the in-memory mark keeps A1 off Home");
  freshAsk.answer({ session: SD, items: [card("B1")] });
  await sent;
  await tick();
  await pollAnswered(tab, ["A1", "B1"]);
  assert.equal(tab.deck(), "A1,B1", "a read sent after the reply still reopens A1");
});

const withoutDecisionId = ({ decision_id, ...rest }) => rest;
for (const [why, reply] of [
  ["a 200 sign-in page", { unparsable: true }],
  ["JSON served as HTML", { data: realAck("A1"), type: "text/html" }],
  ["another card's answer", { data: realAck("B1") }],
  ["a JSON body without the card", { data: withoutDecisionId({ ...realAck("A1"), code: undefined }) }],
  // Security r3: the answer must say the reply was taken, in the server's own shape.
  ["a card still open", { data: realAck("A1", { status: "open" }) }],
  ["an array-valued code", { data: realAck("A1", { code: ["A1"] }) }],
  ["a missing decision_id", { data: withoutDecisionId(realAck("A1")) }],
  ["an empty decision_id", { data: realAck("A1", { decision_id: "" }) }],
]) {
  test(`D509 Security r2-3: ${why} marks nothing, sent directly or replayed from the offline queue`, async () => {
    // Direct send.
    const origin = makeOrigin();
    const tab = await decidingTab(origin, ["A1", "B1"]);
    const stale = tab.poll();
    const sent = tab.decide("A1", "ack");
    await settle();
    const staleAsk = tab.asks().at(-1);
    tab.post().answer(reply);
    await settle();
    assert.equal(marks(origin), null);
    assert.equal(tab.val("_decidedMem.size"), 0);
    staleAsk.answer({ session: SD, items: [card("A1"), card("B1")] });
    await stale;
    tab.asks().at(-1).answer({ session: SD, items: [card("A1"), card("B1")] });
    await sent;
    await settle();
    assert.equal(tab.deck(), "A1,B1", "no confirmed reply, so nothing hides A1");
    // Replay of a queued reply.
    for (const [answer, marked] of [[reply, false], [{ data: realAck("A1") }, true], [{ data: realAnswered("A1") }, true]]) {
      const dev = makeOrigin();
      const row = { ...MAIN_ROW, card_code: "A1", payload: { ...MAIN_ROW.payload, code: "A1" }, restore_draft: null };
      const page = openTab(dev, { outbox: [row] });
      const opened = page.open();
      await settle();
      page.requests[0].answer({ session: SD, items: [card("A1"), card("B1")] });
      await opened;
      await settle();
      await new Promise(r => setTimeout(r, 50));
      const post = page.sent().find(r => r.url === "/api/decide");
      assert.ok(post, "the queued reply is replayed");
      post.answer(answer);
      await settle();
      await new Promise(r => setTimeout(r, 50));
      const got = marks(dev) ? Object.keys(JSON.parse(marks(dev)).marks) : [];
      assert.deepEqual(got, marked ? ["A1"] : [], marked ? "Steer's JSON acknowledgement of A1 marks it" : "the replay marks nothing");
    }
  });
}

for (const [shape, data] of [["an ack (delivered)", realAck("A1")], ["a steer (answered)", realAnswered("A1")]]) {
  test(`D509 Security r3: the server's real answer for ${shape} marks the card on a direct send`, async () => {
    const origin = makeOrigin();
    const tab = await decidingTab(origin, ["A1", "B1"]);
    const stale = tab.poll();
    const sent = tab.decide("A1", "ack");
    await settle();
    const staleAsk = tab.asks().at(-1);
    tab.post().answer({ data });
    await settle();
    assert.deepEqual(Object.keys(JSON.parse(marks(origin)).marks), ["A1"]);
    staleAsk.answer({ session: SD, items: [card("A1"), card("B1")] });
    await stale;
    await settle();
    assert.equal(tab.deck(), "B1", "the older read never paints A1 back");
    tab.asks().at(-1).answer({ session: SD, items: [card("B1")] });
    await sent;
  });
}

const queuedDump = { id: 23, endpoint: "/api/dump", idempotency_key: "retry-dump-test", dispatch_session: S_A,
  payload: { text: "Check the build", owner: "product" }, created_at: Date.now(), status: "sending" };
async function openWithDump(row, session = S_A) {
  const origin = makeOrigin();
  origin.store.set("steer_session_v1", S_A);
  const tab = openTab(origin, { outbox: [row] });
  const opened = tab.open();
  await settle();
  assert.equal(tab.sent().length, 0, "no replay before the open is confirmed");
  tab.asks()[0].answer({ session, items: [] });
  await opened;
  await settle();
  return tab;
}

test("loadState resumes a lone interrupted dump with its key and a genuine receipt removes it", async () => {
  const tab = await openWithDump(queuedDump);
  assert.equal(tab.sent().length, 1);
  const [post] = tab.sent();
  assert.equal(post.opts.headers["X-Idempotency-Key"], queuedDump.idempotency_key);
  post.answer({ data: { status: "routed", rowid: -3, routes: [{ action: "route", owner: "product", code: "D13" }] } });
  await settle();
  assert.equal(tab.idb().outbox.length, 0);
});

for (const lost of [false, true]) test(`loadState never sends an expired dump after a ${lost ? "lost" : "status-only"} reply`, async () => {
  const old = Date.now() - 8 * 86400000;
  const tab = await openWithDump({ ...queuedDump, created_at: old, status: "queued", dispatch_session: undefined, first_dispatch_at: null });
  const [post] = tab.sent();
  assert.ok(post, "old but never dispatched");
  assert.equal(tab.idb().outbox[0].dispatch_session, S_A);
  const first = tab.idb().outbox[0].first_dispatch_at;
  assert.ok(first > old, "timestamp committed before transport");
  if (lost) post.fail();
  else post.answer({ data: { status: "routed" } });
  await settle();
  const [pending] = tab.idb().outbox;
  assert.equal(pending.first_dispatch_at, first);
  const later = await openWithDump({ ...pending, first_dispatch_at: old });
  assert.equal(later.sent().length, 0);
  assert.equal(later.idb().outbox[0].status, "conflict");
  assert.match(later.stripText(), /Restore/);
});

test("An interrupted send stays with its dispatch session across a direct account switch", async () => {
  const other = await openWithDump(queuedDump, S_B);
  assert.equal(other.sent().length, 0);
  assert.doesNotMatch(other.stripText(), /Restore|Check the build/);
  const [kept] = other.idb().outbox;
  assert.equal(kept.dispatch_session, S_A);
  const original = await openWithDump(kept);
  assert.equal(original.sent().length, 1);
  assert.equal(original.sent()[0].opts.headers["X-Idempotency-Key"], queuedDump.idempotency_key);
});

test("A legacy interrupted send without a dispatch session requires deliberate local recovery", async () => {
  const tab = await openWithDump({ ...queuedDump, dispatch_session: undefined });
  assert.equal(tab.sent().length, 0);
  assert.match(tab.stripText(), /Restore/);
  assert.equal(tab.idb().outbox[0].payload.text, queuedDump.payload.text);
});

// B1: the app closed while a queued reply or snooze was on the wire, so its row was left as "sending".
for (const [endpoint, payload, sentBody, reply] of [
  ["/api/decide", { code: "A1", decision: "approve", note: "", expected_revision: 2 }, { delay_seconds: 0 }, realAck("A1")],
  ["/api/snooze", { code: "A1", preset: "tomorrow" }, {}, { code: "A1", status: "open", snoozed_until: "2026-12-23T08:00:00Z" }],
]) {
  const cutOff = { id: 31, endpoint, payload, idempotency_key: "cut-off-mid-send", dispatch_session: S_A,
    label: "Reply to A1", card_code: "A1", restore_draft: null, created_at: Date.now() - 60000, status: "sending", conflict_message: "" };
  const reopen = async (row, session = S_A) => {
    const origin = makeOrigin();
    origin.store.set("steer_session_v1", S_A);
    const tab = openTab(origin, { outbox: [row] });
    const opened = tab.open();
    await settle();
    assert.equal(tab.sent().length, 0, "no replay before the open is confirmed");
    tab.asks()[0].answer({ session, items: [card("A1"), card("B1")] });
    await opened;
    await settle();
    return tab;
  };

  test(`An interrupted ${endpoint} is sent again once, with its own key and session, and never stranded`, async () => {
    const tab = await reopen(cutOff);
    assert.equal(tab.deck(), "B1", "the card stays put away while its reply is on the wire");
    assert.equal(tab.sent().length, 1);
    const [post] = tab.sent();
    assert.equal(post.url, endpoint);
    assert.equal(post.opts.headers["X-Idempotency-Key"], cutOff.idempotency_key);
    assert.deepEqual(JSON.parse(post.opts.body), { ...payload, ...sentBody });
    // The signal drops again: the row waits as an ordinary queued one, keeping its dispatch_session.
    post.fail();
    await settle();
    assert.equal(tab.idb().outbox[0].status, "queued");
    assert.equal(tab.idb().outbox[0].dispatch_session, S_A);
    const poll = tab.poll();
    await settle();
    tab.asks().at(-1).answer({ session: S_A, items: [card("A1"), card("B1")] });
    await poll;
    await settle();
    assert.equal(tab.sent().length, 2);
    assert.equal(tab.sent()[1].opts.headers["X-Idempotency-Key"], cutOff.idempotency_key);
    tab.sent()[1].answer({ data: reply });
    await settle();
    assert.equal(tab.idb().outbox.length, 0);
  });

  test(`An interrupted ${endpoint} stays bound to session A across a direct A->B sign-in switch`, async () => {
    const other = await reopen(cutOff, S_B);
    assert.equal(other.sent().length, 0, "session B must never replay A's action");
    assert.equal(other.deck(), "A1,B1", "A's outbox row must not hide B's matching card code");
    assert.doesNotMatch(other.stripText(), /Reply to A1|Check History/);
    const [kept] = other.idb().outbox;
    assert.equal(kept.dispatch_session, S_A);
    const back = await reopen(kept, S_A);
    assert.equal(back.sent().length, 1);
    assert.equal(back.sent()[0].url, endpoint);
    assert.equal(back.sent()[0].opts.headers["X-Idempotency-Key"], cutOff.idempotency_key);
  });

  test(`A legacy interrupted ${endpoint} without a dispatch_session refuses automatic replay`, async () => {
    const tab = await reopen({ ...cutOff, dispatch_session: undefined }, S_A);
    assert.equal(tab.sent().length, 0);
    assert.equal(tab.idb().outbox[0].status, "conflict");
    assert.match(tab.stripText(), /Check History before resending/);
  });

  test(`An interrupted ${endpoint} older than the server's key lifetime asks for review and shows its card`, async () => {
    const tab = await reopen({ ...cutOff, created_at: Date.now() - 8 * 86400000 });
    assert.equal(tab.sent().length, 0);
    assert.equal(tab.idb().outbox[0].status, "conflict");
    assert.match(tab.stripText(), /Check History before resending/);
    tab.val("showLiveBanner = () => {}"); // the returning card's banner needs the Detail page
    const poll = tab.poll();
    await settle();
    tab.asks().at(-1).answer({ session: S_A, items: [card("A1"), card("B1")] });
    await poll;
    assert.equal(tab.deck(), "A1,B1");
  });
}

// ---- Short-burst offline sync: a ten-second burst of signal -----------------------------------------------------------------------------
const queuedReply = (over = {}) => ({ id: 41, endpoint: "/api/decide", payload: { code: "A1", decision: "approve", note: "" }, idempotency_key: "burst-reply-A1",
  label: "Approved A1", card_code: "A1", restore_draft: null, created_at: Date.now() - 60000, status: "queued", conflict_message: "", ...over });
// A confirmed open whose link has since gone down, with these rows waiting. Pings start at once.
async function droppedTab(outbox, { origin = makeOrigin() } = {}) {
  const tab = openTab(origin, { timed: true });
  const opened = tab.open();
  await settle();
  tab.asks()[0].answer({ session: S_A, items: [card("A1"), card("B1")] });
  await opened;
  tab.val("showLiveBanner = () => {}");
  Object.assign(tab.ctx, { __rows: outbox.map(r => ({ ...r })) });
  tab.val("_offlineMemOutbox = __rows; offlineOutboxCache = __rows.slice(); noteLinkDown()");
  await tab.elapse(0);
  return tab;
}

test("signal back sends the queue before the deck is asked for, and the strip says each step", async () => {
  const tab = await droppedTab([queuedReply(), queuedReply({ id: 42, card_code: "B1", payload: { code: "B1", decision: "approve", note: "" }, idempotency_key: "burst-reply-B1" })]);
  assert.match(tab.stripText(), /^Offline · 2 waiting to send · deck from just now$/);
  assert.deepEqual([tab.pings().length, tab.asks().length], [1, 1]);
  tab.pings()[0].answer({ session: S_A, data: {} });
  await settle();
  assert.equal(tab.stripText(), "Signal back · sending 1 of 2…");
  assert.deepEqual(tab.sent().map(r => r.opts.headers["X-Idempotency-Key"]), ["burst-reply-A1"]);
  assert.equal(tab.asks().length, 1, "no deck read yet");
  tab.sent()[0].answer({ data: realAck("A1") });
  await settle();
  assert.equal(tab.stripText(), "Signal back · sending 2 of 2…");
  tab.sent()[1].answer({ data: realAck("B1") });
  await settle();
  assert.equal(tab.asks().length, 2, "then the deck, once");
  assert.equal(tab.asks()[1].url, "/api/state?feed=0", "without the feed");
  assert.equal(tab.stripText(), "2 sent ✓");
  tab.asks()[1].answer({ session: S_A, items: [] });
  await tab.elapse(5000);
  assert.equal(tab.stripText(), "", "and the strip leaves");
  assert.equal(tab.idb().outbox.length, 0);
});

test("a ping under another sign-in, after a sign-out elsewhere, or on an unconfirmed open sends nothing", async () => {
  const other = await droppedTab([queuedReply()]);
  other.pings()[0].answer({ session: "0123456789abcdef", data: {} });
  await settle();
  assert.deepEqual([other.sent().length, other.asks().length], [0, 2], "another session: the deck is asked first");

  const origin = makeOrigin();
  const moved = await droppedTab([queuedReply()], { origin });
  origin.store.set("steer_auth_epoch", "moved-while-asleep"); // the storage event has not reached this page yet
  moved.pings()[0].answer({ session: S_A, data: {} });
  await settle();
  assert.deepEqual([moved.sent().length, moved.asks().length], [0, 2]);

  const cold = openTab(makeOrigin(), { timed: true, outbox: [queuedReply()] });
  cold.open();
  await settle();
  cold.asks()[0].fail();
  await cold.elapse(0);
  cold.pings()[0].answer({ session: S_A, data: {} });
  await settle();
  assert.deepEqual([cold.sent().length, cold.asks().length], [0, 2]);
  cold.asks()[1].answer({ session: S_A, items: [card("A1")] });
  await settle();
  assert.equal(cold.sent().length, 1, "its own deck answer confirms it, then the queue goes");

  const out = await droppedTab([queuedReply()]);
  out.pings()[0].answer({ status: 401 });
  await settle();
  assert.equal(out.signedOut(), true);
  assert.equal(out.sent().length, 0);
});

test("pings wait 0, 1, 2 then 3 seconds, give up after 3, ease to 10 after two minutes, and stop while hidden", async () => {
  const tab = await droppedTab([]);
  const at = async (ms, count, what) => { await tab.elapse(ms); assert.equal(tab.pings().length, count, what); };
  assert.equal(tab.pings().length, 1);
  await at(2999, 1, "one at a time: the first is still out");
  await at(1, 1);
  assert.equal(tab.pings()[0].opts.signal.aborted, true, "dropped at 3 s");
  await at(1000, 2);
  await at(3000 + 1999, 2);
  await at(1, 3);
  await at(6000, 4, "3 s limit, 3 s wait");
  await tab.elapse(120000);
  const eased = tab.pings().length;
  await at(13000, eased + 1, "10 s apart after two minutes");
  tab.ctx.document.hidden = true;
  await tab.elapse(60000);
  const asleep = tab.pings().length;
  await at(60000, asleep, "none in the background");
  tab.ctx.document.hidden = false;
  tab.ctx.handleForegroundResume();
  await settle();
  assert.equal(tab.pings().length, asleep + 1, "the return to the app asks at once");
  assert.equal(tab.asks().length, 1, "with a ping, not a whole deck");
});

test("a tap or the online event asks at once, even while the phone still says it is offline", async () => {
  const tab = await droppedTab([queuedReply()]);
  tab.ctx.navigator.onLine = false;
  tab.pings()[0].fail();
  await tab.elapse(20000);
  assert.equal(tab.pings().length, 1, "timed pings are skipped while the phone says offline");
  tab.fire("pointerdown", {});
  await settle();
  assert.equal(tab.pings().length, 2);
  tab.pings()[1].answer({ session: S_A, data: {} });
  await settle();
  assert.equal(tab.sent().length, 1, "and an answered ping is believed over the phone");
  const quiet = await liveTab(makeOrigin(), S_A, ["A1"]);
  quiet.fire("pointerdown", {});
  await settle();
  assert.equal(quiet.pings().length, 0, "taps ask nothing while Steer answers");
});

test("a reply left hanging is queued at 8 seconds under its own key, with no Undo, and goes out on the next signal", async () => {
  const tab = await droppedTab([]);
  tab.pings()[0].answer({ session: S_A, data: {} });
  await settle();
  tab.asks().at(-1).answer({ session: S_A, items: [card("A1"), card("B1")] });
  await settle();
  const undos = [];
  Object.assign(tab.ctx, { UNDO_WINDOW_SECONDS: 12, UNDO_WINDOW_MS: 12000, triggerHaptic() {}, clearShownNotification() {}, closeDetail() {},
    formatDecisionUndoSummary: () => "Approved", showUndoToast: (msg, undo) => undos.push({ msg, undo }), lastTapPos: null });
  tab.val("var activeDetailItem = null;");
  const sending = tab.ctx.decide("A1", "approve");
  await tab.elapse(7999);
  assert.equal(tab.idb().outbox.length, 0);
  await tab.elapse(1);
  await sending;
  const [first] = tab.sent();
  assert.equal(first.opts.signal.aborted, true);
  const [row] = tab.idb().outbox;
  assert.deepEqual([row.idempotency_key, row.tried, undos.length, tab.toasts.at(-1)],
    [first.opts.headers["X-Idempotency-Key"], true, 0, "Not confirmed. Steer will retry"]);
  assert.equal(await tab.ctx.cancelOfflineOutboxEntry(row.id), null, "nothing can take it back quietly");

  // While the link is known to be down the next reply does not wait 8 seconds: it queues at once, with its Undo.
  const known = tab.sent().length;
  await tab.ctx.decide("B1", "approve");
  assert.equal(tab.sent().length, known);
  assert.equal(undos.at(-1).msg, "Approved · queued offline");

  await tab.elapse(1000); // it dropped again soon after coming back, so the first ping waits a second
  assert.equal(tab.pings().length, 2);
  tab.pings()[1].answer({ session: S_A, data: {} });
  await settle();
  assert.equal(tab.sent()[1].opts.headers["X-Idempotency-Key"], row.idempotency_key);
  assert.equal(JSON.parse(tab.sent()[1].opts.body).delay_seconds, 0);
  tab.sent()[1].answer({ data: realAck("A1") });
  await settle();
  const fresh = JSON.parse(tab.sent()[2].opts.body);
  assert.equal(fresh.code, "B1");
  assert.ok(fresh.delay_seconds >= 11 && fresh.delay_seconds <= 12, "the desk holds a just-queued reply for the rest of its Undo");
  tab.sent()[2].answer({ data: realAck("B1") });
  await settle();
  undos.at(-1).undo();
  await settle();
  assert.equal(tab.sent()[3].url, "/api/undo", "so its Undo still works after it has gone out");
});

test("a queued reply that went out and was not answered can no longer be taken back as if it never left", async () => {
  const tab = await droppedTab([queuedReply({ created_at: Date.now() })]);
  tab.pings()[0].answer({ session: S_A, data: {} });
  await settle();
  assert.equal(tab.sent().length, 1);
  await tab.elapse(8000);
  assert.deepEqual([tab.idb().outbox[0].status, tab.stripText().split(" · ")[1]], ["queued", "1 waiting to send"]);
  assert.equal(await tab.ctx.cancelOfflineOutboxEntry(41), null);
  assert.equal(tab.idb().outbox.length, 1, "it is kept, and retried under its key");
  // One that never left is still the operator's to take back.
  const kept = await droppedTab([queuedReply()]);
  assert.equal((await kept.ctx.cancelOfflineOutboxEntry(41)).id, 41);
  assert.equal(kept.idb().outbox.length, 0);
});

test("a deck read gets 8 seconds to answer and 30 for its body; ticks never pile up", async () => {
  const tab = await droppedTab([]);
  tab.pings()[0].answer({ session: S_A, data: {} });
  await settle();
  tab.asks()[1].answer({ session: S_A, items: [card("A1")], bodyLater: true });
  await tab.elapse(29000);
  assert.equal(tab.val("linkDownAt"), 0, "a slow body is left alone");
  tab.asks()[1].finishBody();
  await settle();
  tab.ctx.tickDeck();
  tab.ctx.tickDeck();
  await settle();
  assert.equal(tab.asks().length, 3, "one tick at a time");
  await tab.elapse(8000);
  assert.ok(tab.val("linkDownAt") > 0);
  assert.equal(tab.pings().length, 2);
  tab.ctx.tickDeck();
  await settle();
  assert.equal(tab.asks().length, 3, "and none while pings are asking");
});

// The deck answers as the server gives them: feed=0 names the feed, a matching feed_rev says unchanged, else it is sent.
const FEED = [{ id: "story-1", title: "A calm read" }], FEED_REV = "feedfeed00000001";
const stub = { rev: FEED_REV, unchanged: true };
const pic = n => ({ ...card("P" + n), media_items: [{ type: "image", url: `/media/${n}/0` }] });

test("an open asks for the deck alone; the next ordinary read asks for the feed", async () => {
  const tab = openTab(makeOrigin(), { timed: true });
  tab.val("var fed = []; ingestQueueZeroMix = (_, items) => { fed.push(items); }");
  const opened = tab.open();
  await settle();
  assert.equal(tab.asks()[0].url, "/api/state?feed=0");
  tab.asks()[0].answer({ session: S_A, data: { items: [pic(1)], feed_rev: FEED_REV, feed_items: stub } });
  await opened;
  assert.equal(tab.deck(), "P1");
  assert.equal(tab.val("fed.at(-1)"), null, "a first-ever open has no feed yet, and is never handed the bare name");
  assert.equal(tab.storedSnapshot().data.feed_items, null);
  assert.deepEqual(tab.media(), [], "no picture before the feed");

  tab.ctx.tickDeck();
  await settle();
  assert.equal(tab.asks()[1].url, "/api/state");
  tab.asks()[1].answer({ session: S_A, data: { items: [pic(1)], feed_rev: FEED_REV, feed_items: FEED } });
  await settle();
  assert.deepEqual(tab.val("fed.at(-1)"), FEED);
  assert.deepEqual(tab.media(), ["/media/1/0?v=preview"], "pictures last");

  // Back in the app: the deck alone again, and the feed this page holds is neither emptied nor saved as a name.
  tab.ctx.handleForegroundResume();
  await settle();
  assert.equal(tab.asks()[2].url, "/api/state?feed=0");
  tab.asks()[2].answer({ session: S_A, data: { items: [pic(1)], feed_rev: "feedfeed00000002", feed_items: { rev: "feedfeed00000002", unchanged: true } } });
  await settle();
  assert.deepEqual([tab.val("fed.at(-1)"), tab.storedSnapshot().data.feed_items, tab.storedSnapshot().data.feed_rev], [FEED, FEED, FEED_REV]);
  tab.ctx.tickDeck();
  await settle();
  assert.equal(tab.asks()[3].url, "/api/state?feed_rev=" + FEED_REV, "asked by the revision really held, so a changed feed comes");
});

test("a cold open fills the feed from this sign-in's stored deck, and never from another's", async () => {
  for (const [who, want] of [[S_A, FEED], ["0123456789abcdef", null]]) {
    const origin = makeOrigin();
    origin.store.set("steer_session_v1", S_A);
    const tab = openTab(origin);
    Object.assign(tab.ctx, { __snap: { key: "latest", session: S_A, synced_at: 1, asked_at: 1, data: { items: [card("A1")], feed_items: FEED, feed_rev: FEED_REV } } });
    tab.val("_offlineMemSnapshot = __snap; var fed = []; ingestQueueZeroMix = (_, items) => { fed.push(items); }");
    const opened = tab.open();
    await settle();
    tab.asks()[0].answer({ session: who, data: { items: [card("B1")], feed_rev: "feedfeed00000002", feed_items: { rev: "feedfeed00000002", unchanged: true } } });
    await opened;
    assert.deepEqual(tab.val("fed.at(-1)"), want, who);
    assert.deepEqual(tab.storedSnapshot().data.feed_items, want);
    assert.equal(tab.storedSnapshot().data.feed_rev, want ? FEED_REV : "");
  }
});

test("pictures come one at a time, four to a read, stop when the link drops, and a failed one is tried again", async () => {
  const tab = await liveTab(makeOrigin(), S_A, ["A1"]);
  const items = [1, 2, 3, 4, 5].map(pic);
  const reqs = () => tab.requests.filter(r => r.url.startsWith("/media/"));
  tab.ctx.prefetchCardImages(items);
  tab.ctx.prefetchCardImages(items);
  await settle();
  assert.deepEqual(tab.media(), ["/media/1/0?v=preview"]);
  reqs()[0].answer({});
  await settle();
  assert.equal(tab.media().length, 2);
  reqs()[1].fail();
  await settle();
  assert.equal(tab.media().length, 2, "the link went: no more now");
  tab.ctx.prefetchCardImages(items);
  await settle();
  assert.equal(tab.media()[2], "/media/2/0?v=preview", "the failed one first, the finished one not again");
  for (let i = 2; i < 6; i++) { reqs()[i]?.answer({}); await settle(); }
  assert.deepEqual(tab.media().slice(2), [2, 3, 4, 5].map(n => `/media/${n}/0?v=preview`));
  const waiting = await liveTab(makeOrigin(), S_A, ["A1"]);
  waiting.val('offlineOutboxCache = [{ status: "queued" }]');
  await waiting.ctx.prefetchCardImages(items);
  assert.deepEqual(waiting.media(), [], "never ahead of a waiting reply");
});

test("a notification opens a card this page holds at once, and still waits for one it does not", async () => {
  const tab = await liveTab(makeOrigin(), S_A, ["A1"]);
  const seen = [];
  Object.assign(tab.ctx, { CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]*$/, userChangedView: false, composerExpanded: false, activeOwner: "all", _hideSystemPage() {}, _syncBodyOverflow() {},
    closeLightbox() {}, closeSnooze() {}, _hideDetailPage() {}, _hideYouPage() {}, requestAnimationFrame: () => seen.push("landed") });
  let opened = null;
  tab.ctx.focusCard("A1").then(ok => { opened = ok; });
  await settle();
  assert.equal(opened, true, "before the deck has answered");
  assert.deepEqual([seen, tab.asks().length], [["landed"], 2]);
  let done = false;
  tab.val("showLiveBanner = () => {}");
  tab.ctx.focusCard("B1").then(() => { done = true; });
  await settle();
  assert.equal(done, false);
  tab.asks()[2].answer({ session: S_A, items: [card("A1"), card("B1")] });
  await settle();
  assert.equal(done, true);
});

test("Session switch: A pending POST /api/decide -> B state accepted -> A fails leaves zero B replay, masking, or draft restore", async () => {
  const tab = await decidingTab(makeOrigin(), ["A1", "B1"]);
  const restored = [];
  const toasts = [];
  Object.assign(tab.ctx, {
    restoreReplyDraft: (code, draft) => restored.push({ code, draft }),
    toast: msg => toasts.push(msg),
    showUndoToast: msg => toasts.push(msg),
  });
  // Start A's POST /api/decide with a note draft while confirmed on SD.
  const pending = tab.ctx.decide("A1", "steer", "secret note from A");
  await settle();
  const [postA] = tab.sent();
  assert.equal(postA.url, "/api/decide");

  // Direct A -> B sign-in switch (no 401): B's state is accepted while A's POST is still in flight.
  const pollB = tab.poll();
  await settle();
  tab.asks().at(-1).answer({ session: S_B, items: [card("A1"), card("B2")] });
  await pollB;
  await settle();
  assert.equal(tab.ctx.confirmedSession(), S_B);
  assert.equal(tab.deck(), "A1,B2");

  // Now A's pending POST fails with a network error (timeout/drop).
  postA.fail();
  await pending;
  await settle();

  // Zero outbox row bound to B, zero replay into B, zero B masking, zero A draft restored into B, zero B toast.
  assert.equal(tab.idb().outbox.length, 0, "A's late failure must never bind an outbox row to session B");
  assert.equal(tab.sent().length, 1, "no retry POST may go out under session B");
  assert.equal(tab.deck(), "A1,B2", "B's matching A1 card must not be masked or overwritten");
  assert.deepEqual(restored, [], "A's reply draft must never restore into session B");
  assert.deepEqual(toasts, [], "A's delayed failure must not toast or show Undo in session B");
});

test("Session switch: A pending POST /api/snooze -> B state accepted -> A fails leaves zero B replay or masking", async () => {
  const tab = await decidingTab(makeOrigin(), ["A1", "B1"]);
  const toasts = [];
  Object.assign(tab.ctx, {
    snoozeTargetCode: "A1",
    captureTap() {},
    closeSnooze() {},
    formatSnoozeUndoSummary: (p, l) => `Snoozed ${l || p}`,
    toast: msg => toasts.push(msg),
    showUndoToast: msg => toasts.push(msg),
  });
  const detailSrc = fs.readFileSync(path.join(ROOT, "static/js/detail.js"), "utf8");
  vm.runInContext(detailSrc.slice(detailSrc.indexOf("async function confirmSnooze("), detailSrc.indexOf("// Kept for older cached markup")), tab.ctx);

  const pending = tab.ctx.confirmSnooze(null, "tomorrow", "Tomorrow");
  await settle();
  const [postA] = tab.sent();
  assert.equal(postA.url, "/api/snooze");

  // Direct A -> B sign-in switch (no 401) while A's snooze POST is pending.
  const pollB = tab.poll();
  await settle();
  tab.asks().at(-1).answer({ session: S_B, items: [card("A1"), card("B2")] });
  await pollB;
  await settle();
  assert.equal(tab.ctx.confirmedSession(), S_B);
  assert.equal(tab.deck(), "A1,B2");

  // A's snooze POST fails after B is live.
  postA.fail();
  await pending;
  await settle();

  assert.equal(tab.idb().outbox.length, 0, "A's late snooze failure must never queue under session B");
  assert.equal(tab.sent().length, 1, "no snooze retry may go out under session B");
  assert.equal(tab.deck(), "A1,B2", "B's A1 card must remain visible");
  assert.deepEqual(toasts, [], "A's delayed snooze failure must not toast in session B");
});

test("Undo session guard: undoServerDecision succeeds cleanly and restores draft on same session; A->B before click or response blocks Undo", async () => {
  const ccSrc = fs.readFileSync(path.join(ROOT, "static/js/context_composer.js"), "utf8");
  const showUndoFnSrc = ccSrc.slice(ccSrc.indexOf("function showDecisionUndo("), ccSrc.indexOf("function _ctxTrigger("));
  const setupUndoTab = async () => {
    const tab = await decidingTab(makeOrigin(), ["A1", "B1"]);
    const restored = [];
    const toasts = [];
    let undoCb = null;
    Object.assign(tab.ctx, {
      UNDO_WINDOW_MS: 12000,
      restoreReplyDraft: (code, draft) => restored.push({ code, draft }),
      toast: msg => toasts.push(msg),
      showUndoToast: (msg, cb) => { toasts.push(msg); undoCb = cb; },
    });
    vm.runInContext(showUndoFnSrc, tab.ctx);
    return { tab, restored, toasts, getUndoCb: () => undoCb };
  };

  // 1. Successful actual undoServerDecision on the same session: returns true, toasts "Undone", restores draft.
  {
    const { tab, restored, toasts, getUndoCb } = await setupUndoTab();
    const draft = { note: "keep my text", attachments: [], links: [], rev: 1, key: "k1" };
    tab.ctx.showDecisionUndo("A1", card("A1"), { decision_id: "dec-1" }, draft, "Replied", {});
    const p = getUndoCb()();
    await settle();
    const undoPost = tab.sent().find(r => r.url === "/api/undo");
    assert.ok(undoPost, "POST /api/undo must be sent");
    undoPost.answer({ status: 200, data: { ok: true } });
    await settle();
    tab.asks().at(-1).answer({ session: SD, items: [card("A1"), card("B1")] });
    const ok = await p;
    assert.equal(ok, true, "undoServerDecision must succeed without ReferenceError");
    assert.ok(toasts.includes("Undone"), "must toast Undone");
    assert.equal(restored.length, 1);
    assert.deepEqual(restored[0], { code: "A1", draft });
  }

  // 2. Direct A -> B switch BEFORE Undo click: callback must send zero POST /api/undo and restore nothing.
  {
    const { tab, restored, toasts, getUndoCb } = await setupUndoTab();
    tab.ctx.showDecisionUndo("A1", card("A1"), { decision_id: "dec-2" }, { note: "from A" }, "Replied", {});
    toasts.length = 0;
    const pollB = tab.poll();
    await settle();
    tab.asks().at(-1).answer({ session: S_B, items: [card("A1"), card("B2")] });
    await pollB;
    const ok = await getUndoCb()();
    assert.equal(ok, false);
    assert.equal(tab.sent().filter(r => r.url === "/api/undo").length, 0, "no /api/undo after A->B switch");
    assert.deepEqual(restored, []);
    assert.deepEqual(toasts, []);
  }

  // 3. Direct A -> B switch WHILE POST /api/undo is in flight: response must not toast or restore A's draft into B.
  {
    const { tab, restored, toasts, getUndoCb } = await setupUndoTab();
    tab.ctx.showDecisionUndo("A1", card("A1"), { decision_id: "dec-3" }, { note: "from A" }, "Replied", {});
    toasts.length = 0;
    const p = getUndoCb()();
    await settle();
    const undoPost = tab.sent().find(r => r.url === "/api/undo");
    assert.ok(undoPost);
    const pollB = tab.poll();
    await settle();
    tab.asks().at(-1).answer({ session: S_B, items: [card("A1"), card("B2")] });
    await pollB;
    undoPost.answer({ status: 200, data: { ok: true } });
    const ok = await p;
    await settle();
    assert.equal(ok, false);
    assert.deepEqual(restored, [], "A's undone draft must never restore into B");
    assert.deepEqual(toasts, [], "A's late undo response must not toast in B");
  }
});
