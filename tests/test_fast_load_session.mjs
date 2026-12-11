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
 * - session provenance (round 4): the draft, the queued rows and this tab's reply drafts belong to the sign-in
 *   they were written under; a valid replacement session (no 401 in between) is shown none of them and
 *   sends none of them, and nothing is replayed before the server has named the session;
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
const DRAFT_STORE_LINE = (UI_JS.match(/^  try \{\n    if \(typeof steerOpenSession[\s\S]*?\n  \} catch \(_\) \{\}$/m)
  || UI_JS.match(/^.*localStorage\.setItem\(DRAFT_KEY, inp\.value\).*$/m) || [""])[0];
const DRAFT_LOAD_LINE = (APP_JS.match(/^try \{ const saved = localStorage\.getItem\(DRAFT_KEY\);.*$/m) || [""])[0];
const COMPOSER_SRC = `
const DRAFT_KEY = "desk_dump_draft_v1";
const dumpInput = document.getElementById("dumpInput");
function syncComposer() { const inp = dumpInput; ${DRAFT_STORE_LINE} }
${fnSrc(APP_JS, "restoreDumpDraft")}
${DRAFT_LOAD_LINE}
syncComposer();`;
// state.js owns the gate (round 3: one flag; round 4: the confirmed session). Before round 3 there was none;
// the stand-ins keep the older scripts loadable.
const STATE_JS = read("static/js/state.js");
const GATE_SRC = (STATE_JS.match(/\nconst STEER_TAB_SESSION_KEY = [\s\S]*?\nfunction confirmOpen\(session\) \{[\s\S]*?\n\}\n/)
  || STATE_JS.match(/\nlet steerOpenConfirmed = false;\nfunction confirmOpen\(\) \{[\s\S]*?\n\}\n/) || ["let steerOpenConfirmed = true;"])[0];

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
  return {
    id, hidden: id === "signedOut" || id === "headerRefresh", offsetHeight: id === "filters" ? 43 : 0, textContent: "", style: { setProperty() {} }, attrs, classes,
    setAttribute(k, v) { attrs.set(k, String(v)); },
    removeAttribute(k) { attrs.delete(k); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    hasAttribute(k) { return attrs.has(k); },
    classList: { contains: c => classes.has(c), add: c => classes.add(c), remove: c => classes.delete(c) },
  };
}

function openTab(origin, { onLine = true, stored = null, now = 40, outbox = [], tabStore = makeStorage(), idb = null } = {}) {
  const els = {};
  for (const id of ["deck", "filters", "headerStatusText", "headerRefresh", "composer", "modeBanner", "signedOut", "detailPage", "offlineStrip", "dumpInput"]) els[id] = makeEl(id);
  els.dumpInput.value = "";
  const root = makeEl("html");
  const listeners = {};
  const self = { tab: null };
  const requests = [];
  const replaced = [];
  let clock = now;
  const ctx = {
    console, Date, Promise, Object, String, Math, Number, Boolean, Array, Set, Map, JSON, Error, TypeError,
    setTimeout: (fn, ms) => { const t = setTimeout(fn, ms); if (t.unref) t.unref(); return t; },
    clearTimeout,
    performance: { now: () => clock },
    navigator: { onLine },
    document: {
      hidden: false,
      documentElement: root,
      getElementById: id => els[id] || null,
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
        answer({ status = 200, session: sid = "", items = [], bodyLater = false } = {}) {
          let finish;
          const body = bodyLater ? new Promise(r => { finish = () => r({ items }); }) : Promise.resolve({ items });
          req.finishBody = finish || (() => {});
          resolve({ status, ok: status >= 200 && status < 300, headers: { get: k => (k === "X-Steer-Session" ? sid : null) }, json: () => body, text: async () => JSON.stringify(await body) });
        },
        resolveWith: resolve,
      };
      requests.push(req);
    }),
    toast() {},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const tab = {
    ctx, els, root, requests, replaced, tabStore, deaf: false,
    // Requests by kind: the deck asks (/api/state) and everything the page sent as an action.
    asks: () => requests.filter(r => r.url === "/api/state"),
    sent: () => requests.filter(r => r.url !== "/api/state"),
    fire(type, ev) { for (const fn of listeners[type] || []) fn(ev); },
    val: expr => vm.runInContext(expr, ctx),
    advance(ms) { clock += ms; },
    // What a person would see: the codes in the deck, or "" for a blank deck.
    deck: () => els.deck.textContent,
    // The offline strip is on screen (renderOfflineStrip shows it as a flex row), and the composer's text.
    strip: () => els.offlineStrip.style.display === "flex",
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
  vm.runInContext(read("static/js/offline.js"), ctx, { filename: "offline.js" });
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
  const paints = [...api.matchAll(/await _applyStatePayload\((\w+)\.data, \{ fromCache: true \}\);/g)];
  assert.equal(paints.length, 2);
  for (const m of paints) {
    const guard = api.slice(api.lastIndexOf("if (", m.index), m.index);
    assert.match(guard, /rec\.session === session/, "a stored deck paints only for the session that stored it");
  }
});

test("what the device kept (offline strip, queued conflicts, unsent draft) stays out of sight until the open is confirmed", async () => {
  const conflict = { id: 1, status: "conflict", card_code: "OLD1", conflict_message: "card updated while offline", kind: "decide", session: "sessAAAA" };
  const DRAFT = "note to self: call the bank about OLD1";
  const device = () => {
    const origin = makeOrigin();
    origin.store.set("steer_session_v1", "sessAAAA");
    origin.store.set("desk_dump_draft_v1", DRAFT);
    origin.store.set("desk_dump_draft_v1@", "sessAAAA");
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
  const tab = openTab(origin, { stored: { session: "sessAAAA", items: [card("OLD1")] }, outbox: [conflict] });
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
  const ok = openTab(again, { stored: { session: "sessAAAA", items: [card("OLD1")] }, outbox: [conflict] });
  const okOpen = ok.open();
  await settle();
  assert.deepEqual([ok.strip(), ok.draft()], [false, ""]);
  ok.requests[0].answer({ session: "sessAAAA", items: [card("NEW1")] });
  await okOpen;
  await settle();
  assert.deepEqual([ok.strip(), ok.draft(), ok.deck()], [true, DRAFT, "NEW1"]);
  assert.equal(ok.val("offlineOutboxCache.length"), 1);
  assert.equal(again.store.get("desk_dump_draft_v1"), DRAFT);

  // 3. With no network: for the session this device last confirmed, and for no one else.
  const mine = openTab(device(), { onLine: false, stored: { session: "sessAAAA", items: [card("OLD1")] }, outbox: [conflict] });
  await mine.open();
  await settle();
  assert.deepEqual([mine.strip(), mine.draft(), mine.deck()], [true, DRAFT, "OLD1"]);
  const nobody = makeOrigin();
  nobody.store.set("desk_dump_draft_v1", DRAFT);
  const unknown = openTab(nobody, { onLine: false, stored: { session: "sessAAAA", items: [card("OLD1")] }, outbox: [conflict] });
  await unknown.open();
  await settle();
  assert.deepEqual([unknown.strip(), unknown.draft(), unknown.deck()], [false, "", ""], "no confirmed session on this device");
});

// ---- Round 4: session provenance ---------------------------------------------------------------------------

const A = "sessAAAA", B = "sessBBBB";
const A_DRAFT = "ask the bank about A1 before Friday";
const A_REPLY = "approve, but only the first half";

// Session A used this device: it typed a draft, left a reply draft in its tab, and queued a decision while
// offline. Returns the device (origin, tab storage, IndexedDB) exactly as that page left it.
async function deviceUsedBy(session) {
  const origin = makeOrigin();
  const tab = await liveTab(origin, session, ["A1", "A2"]);
  await settle();
  tab.val(`dumpInput.value = ${JSON.stringify(A_DRAFT)}; syncComposer()`);
  tab.tabStore.setItem("steer_reply_draft:A1", A_REPLY);
  tab.tabStore.setItem("steer_ctx_draft:machine:m1", "also private");
  tab.ctx.navigator.onLine = false;
  const row = await tab.ctx.queueOfflineAction({ endpoint: "/api/decide", payload: { code: "A1", decision: "approve" }, label: "Approve A1", card_code: "A1" });
  assert.equal(row.session, session, "a queued row carries the sign-in it was queued under");
  assert.deepEqual([origin.store.get("desk_dump_draft_v1"), origin.store.get("desk_dump_draft_v1@")], [A_DRAFT, session], "and so does the draft");
  tab.deaf = true;
  return { origin, tabStore: tab.tabStore, idb: tab.idb(), page: tab };
}
const rawRows = tab => JSON.parse(tab.val("JSON.stringify(_offlineMemOutbox.map(r => [r.card_code, r.status, r.session]))"));
const draftKeys = store => Object.keys(store).filter(k => /_draft:/.test(k));

test("A then B with no 401 in between: a replacement session is shown none of A's draft, queue or reply drafts, and sends none of it", async () => {
  // Boot: the next page of the same tab, same device, answered by a server now signed in as B.
  const dev = await deviceUsedBy(A);
  const tab = openTab(dev.origin, { tabStore: dev.tabStore, idb: dev.idb });
  const opened = tab.open();
  await settle();
  await new Promise(r => setTimeout(r, 300));
  assert.deepEqual([tab.strip(), tab.draft(), tab.deck(), tab.sent().length], [false, "", "", 0], "nothing while the answer is pending");
  tab.asks()[0].answer({ session: B, items: [card("B1")] });
  await opened;
  await settle();
  await new Promise(r => setTimeout(r, 50));
  assert.equal(tab.deck(), "B1");
  assert.deepEqual([tab.strip(), tab.draft()], [false, ""], "B sees no strip and no draft");
  assert.equal(tab.val("offlineOutboxCache.length"), 0, "A's row is not in the queue B's page works from");
  assert.equal(tab.val("applyOutboxMaskToItems([{ code: 'A1' }]).length"), 1, "nor does it hide a card from B");
  assert.deepEqual(tab.sent().map(r => r.url), [], "and B sends nothing of A's");
  assert.deepEqual(draftKeys(dev.tabStore), [], "this tab's reply and context drafts were typed under A: gone");
  // A's own things are still on the device, untouched, for the sign-out purge (or for A).
  assert.deepEqual(rawRows(tab), [["A1", "queued", A]]);
  assert.deepEqual([dev.origin.store.get("desk_dump_draft_v1"), dev.origin.store.get("desk_dump_draft_v1@")], [A_DRAFT, A]);
  // B cannot reach A's row by its id either, and nothing B does replays it.
  assert.equal(await tab.ctx.cancelOfflineOutboxEntry(1), null);
  await tab.ctx.drainOfflineOutbox(B);
  await tab.ctx.drainOfflineOutbox(A);
  await tab.ctx.drainOfflineOutbox();
  await settle();
  assert.deepEqual(tab.sent().map(r => r.url), []);
  assert.deepEqual(rawRows(tab), [["A1", "queued", A]]);
  // B's own draft takes the one slot once B types; B's own queued work is B's.
  tab.val(`dumpInput.value = "from B"; syncComposer()`);
  assert.deepEqual([dev.origin.store.get("desk_dump_draft_v1"), dev.origin.store.get("desk_dump_draft_v1@")], ["from B", B]);
});

test("A then B on reconnect and on resume: a page still open under A asks first, sends nothing, and starts over", async () => {
  const online = APP_JS.slice(APP_JS.indexOf('window.addEventListener("online"'), APP_JS.indexOf('window.addEventListener("offline"'));
  assert.match(online, /loadState\(true\);/);
  assert.doesNotMatch(online, /drainOfflineOutbox/, "reconnect asks the server before anything is replayed");
  const resume = read("static/js/api.js").match(/\nasync function handleForegroundResume\([\s\S]*?\n\}\n/)[0];
  assert.doesNotMatch(resume, /drainOfflineOutbox/, "and so does a return to the app");
  assert.doesNotMatch(read("static/js/offline.js"), /onclick = \(\) => \{ drainOfflineOutbox/, "and Sync now");

  for (const how of ["reconnect", "resume"]) {
    const { page } = await deviceUsedBy(A);
    const before = page.asks().length;
    page.ctx.navigator.onLine = true;
    const asked = how === "reconnect" ? page.poll() : page.ctx.handleForegroundResume();
    await settle();
    await new Promise(r => setTimeout(r, 100));
    assert.equal(page.asks().length, before + 1, how);
    assert.deepEqual(page.sent().map(r => r.url), [], `${how}: nothing is replayed while the answer is pending`);
    page.asks().at(-1).answer({ session: B, items: [card("B1")] });
    await asked;
    await settle();
    await new Promise(r => setTimeout(r, 50));
    assert.deepEqual(page.sent().map(r => r.url), [], `${how}: nothing of A's is sent under B`);
    assert.deepEqual(page.replaced, ["https://steer.test/?from=tab"], `${how}: the page starts over rather than carry A's state into B`);
    assert.equal(page.draft(), "", `${how}: A's draft is out of the field`);
    assert.equal(page.deck(), "A1,A2", `${how}: B's deck is not painted into A's page`);
    assert.deepEqual(rawRows(page), [["A1", "queued", A]], `${how}: the row waits as it was`);
    assert.equal(page.val("steerOpenSession"), "", how);
    // Whatever runs before the new page loads has no confirmed session to act for.
    page.val(`dumpInput.value = "typed in the gap"; syncComposer()`);
    assert.equal(await page.ctx.queueOfflineAction({ endpoint: "/api/dump", payload: { text: "x" }, label: "x" }), null);
    assert.equal(page.ctx.localStorage.getItem("desk_dump_draft_v1"), A_DRAFT);
  }
});

test("a held state request replays nothing; the same session's answer brings its draft back and sends its queue once, named", async () => {
  const dev = await deviceUsedBy(A);
  const tab = openTab(dev.origin, { tabStore: dev.tabStore, idb: dev.idb });
  const opened = tab.open();
  await settle();
  // Everything that used to replay on its own runs while the server holds its answer.
  await tab.ctx.drainOfflineOutbox();
  await tab.ctx.drainOfflineOutbox(A);
  tab.ctx.handleForegroundResume();
  tab.fire("online", {});
  await tab.ctx.refreshOfflineOutboxCache();
  await new Promise(r => setTimeout(r, 300));
  assert.deepEqual(tab.sent().map(r => r.url), [], "zero replay before the session is confirmed");
  assert.deepEqual([tab.strip(), tab.draft()], [false, ""]);
  assert.equal(await tab.ctx.queueOfflineAction({ endpoint: "/api/dump", payload: { text: "x" }, label: "x" }), null, "and nothing is queued under no one");
  assert.deepEqual(rawRows(tab), [["A1", "queued", A]]);

  for (const ask of tab.asks()) {
    ask.answer({ session: A, items: [card("A1"), card("A2")] });
    await settle();
    await new Promise(r => setTimeout(r, 50));
  }
  await opened;
  assert.equal(tab.draft(), A_DRAFT);
  assert.deepEqual(draftKeys(dev.tabStore).sort(), ["steer_ctx_draft:machine:m1", "steer_reply_draft:A1"], "the same sign-in keeps its tab drafts");
  assert.deepEqual(tab.sent().map(r => [r.url, r.opts.headers["X-Steer-Session"]]), [["/api/decide", A]], "one replay, naming the sign-in it was queued under");

  // The server has meanwhile become B: it refuses the replay, and the row waits as it was (no conflict to show).
  const other = openTab(makeOrigin(), { outbox: [{ id: 7, status: "queued", card_code: "A9", endpoint: "/api/decide", payload: { code: "A9" }, session: A, idempotency_key: "k" }] });
  const otherOpen = other.open();
  await settle();
  other.asks()[0].answer({ session: A, items: [card("A9")] });
  await otherOpen;
  await settle();
  await new Promise(r => setTimeout(r, 50));
  assert.equal(other.sent().length, 1);
  other.sent()[0].resolveWith({ status: 409, ok: false, headers: { get: () => null }, text: async () => JSON.stringify({ error: "queued under another sign-in", session_changed: true }) });
  await settle();
  await new Promise(r => setTimeout(r, 50));
  assert.deepEqual(rawRows(other), [["A9", "queued", A]], "refused for the session: still queued, not a conflict");
  assert.equal(other.val("offlineOutboxCache.filter(r => r.status === 'conflict').length"), 0);
});

test("a reopen shows only the shell until the server names the session, then its own stored deck", async () => {
  const origin = makeOrigin();
  origin.store.set("steer_session_v1", "sessAAAA");
  const tab = openTab(origin, { stored: { session: "sessAAAA", items: [card("OLD1"), card("OLD2")] } });
  assert.equal(tab.requests.length, 1, "theme_boot.js already asked for live state");

  const opened = tab.open();
  await settle();
  await new Promise(r => setTimeout(r, 300)); // well past the stored-deck read budget
  assert.equal(tab.deck(), "", "a pending online open paints nothing private");
  assert.equal(tab.els.headerStatusText.textContent, "");
  assert.equal(tab.requests.length, 1, "and asks the server once");

  // Status line and headers arrive first; the body is still on the wire.
  tab.requests[0].answer({ session: "sessAAAA", items: [card("NEW1")], bodyLater: true });
  await settle();
  assert.equal(tab.deck(), "OLD1,OLD2", "the session is confirmed: its stored deck paints while the body arrives");
  assert.equal(tab.val("knownCodes"), null, "still a cold boot for the live payload");

  tab.requests[0].finishBody();
  await opened;
  assert.equal(tab.deck(), "NEW1");
  assert.equal(tab.storedSnapshot().session, "sessAAAA");
  assert.deepEqual(tab.storedSnapshot().data.items.map(i => i.code), ["NEW1"]);
});

test("a replaced session never sees the prior session's deck", async () => {
  const origin = makeOrigin();
  origin.store.set("steer_session_v1", "sessAAAA");
  const tab = openTab(origin, { stored: { session: "sessAAAA", items: [card("OLD1")] } });
  const painted = [];
  const watch = setInterval(() => painted.push(tab.deck()), 1);
  watch.unref();
  const opened = tab.open();
  await settle();
  // Someone else has signed in on this device since: the server answers as another session.
  tab.requests[0].answer({ session: "sessBBBB", items: [card("MINE1")], bodyLater: true });
  await settle();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(tab.deck(), "", "the stored deck belongs to another session");
  tab.requests[0].finishBody();
  await opened;
  clearInterval(watch);
  assert.equal(tab.deck(), "MINE1");
  assert.ok(!painted.some(text => text.includes("OLD1")), "the prior deck was never on screen");
  assert.equal(tab.storedSnapshot().session, "sessBBBB", "the stored deck is rebound to the session that fetched it");
  assert.equal(origin.store.get("steer_session_v1"), "sessBBBB");

  // A deck stored before decks were bound to a session, or by a server that names none, is never painted.
  for (const stored of [{ items: [card("OLD1")] }, { session: "", items: [card("OLD1")] }]) {
    const legacy = openTab(makeOrigin(), { stored });
    const p = legacy.open();
    await settle();
    legacy.requests[0].answer({ session: stored.session === "" ? "" : "sessAAAA", items: [card("NEW1")], bodyLater: true });
    await settle();
    assert.equal(legacy.deck(), "");
    legacy.requests[0].finishBody();
    await p;
    assert.equal(legacy.deck(), "NEW1");
  }
});

test("a revoked session never sees the prior deck: the open blanks, purges and leaves for sign-in", async () => {
  const origin = makeOrigin();
  origin.store.set("steer_session_v1", "sessAAAA");
  origin.store.set("steer_boot_v1", "43,1");
  const tab = openTab(origin, { stored: { session: "sessAAAA", items: [card("OLD1")] } });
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
  mine.store.set("steer_session_v1", "sessAAAA");
  const tab = openTab(mine, { onLine: false, stored: { session: "sessAAAA", items: [card("OLD1")] } });
  assert.equal(tab.requests.length, 0, "no request while the device says it is offline");
  await tab.open();
  assert.equal(tab.deck(), "OLD1");
  assert.equal(tab.val("offlineModeActive"), true);

  const cases = {
    "no confirmed session on this device": o => {},
    "another session was confirmed since": o => o.store.set("steer_session_v1", "sessBBBB"),
  };
  for (const [name, prepare] of Object.entries(cases)) {
    const other = makeOrigin();
    prepare(other);
    const t = openTab(other, { onLine: false, stored: { session: "sessAAAA", items: [card("OLD1")] } });
    await t.open();
    assert.equal(t.deck(), "", name);
  }

  // The network drops mid-request: same rule.
  const dropped = openTab(makeOrigin(), { stored: { session: "sessAAAA", items: [card("OLD1")] } });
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
    const t = openTab(origin, { onLine: false, stored: { session: "sessAAAA", items: [card("OLD1")] }, ...opts });
    t.ctx.openDetail = (code, item) => opened.push(item.code);
    return t;
  };
  const mine = makeOrigin();
  mine.store.set("steer_session_v1", "sessAAAA");
  assert.equal(await prepare(mine).ctx.inspectOfflineConflict(row), true);
  assert.deepEqual(opened, ["OLD1"]);

  const other = makeOrigin();
  other.store.set("steer_session_v1", "sessBBBB");
  assert.equal(await prepare(other).ctx.inspectOfflineConflict(row), false, "another session's stored card is not opened");
  assert.equal(await prepare(makeOrigin()).ctx.inspectOfflineConflict(row), false, "no confirmed session, no card");
  assert.deepEqual(opened, ["OLD1"]);
});

test("two-tab revoke: a 401 in one tab blanks the other at once and fences what it has in flight", async () => {
  const origin = makeOrigin();
  const a = await liveTab(origin, "sessAAAA", ["AB1", "AB2"]);
  const b = await liveTab(origin, "sessAAAA", ["AB1", "AB2"]);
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
  b.requests[1].answer({ session: "sessAAAA", items: [card("AB1"), card("AB2"), card("AB3")] });
  await bPoll;
  await settle();
  assert.equal(b.deck(), "", "a pre-revocation answer never repaints");
  assert.equal(b.storedSnapshot(), null, "and never refills the stored deck");
  assert.equal(origin.store.has("steer_session_v1"), false);

  // The same when the news comes from the service worker (app.js calls the purge on steer-auth-revoked).
  const c = await liveTab(makeOrigin(), "sessAAAA", ["CD1"]);
  await c.workerSaysRevoked();
  assert.equal(c.signedOut(), true);
  assert.equal(c.deck(), "");
  assert.equal(c.storedSnapshot(), null);
  assert.deepEqual(c.replaced, ["/"]);
});

test("two-tab revoke: a stored-deck read that is pending when the sign-out lands is never painted", async () => {
  const origin = makeOrigin();
  origin.store.set("steer_session_v1", "sessAAAA");
  const a = await liveTab(origin, "sessAAAA", ["AB1"]);
  // Tab B is offline-opening from its stored deck: the read has started, nothing is painted yet.
  const b = openTab(origin, { onLine: false, stored: { session: "sessAAAA", items: [card("OLD1")] } });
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
  const other = await liveTab(origin, "sessAAAA", ["AB1"]);
  const tab = openTab(origin, { stored: null });
  tab.deaf = true;
  assert.equal(tab.requests.length, 1, "dispatched by theme_boot.js under the epoch of that moment");
  const otherPoll = other.poll();
  await settle();
  other.requests[1].answer({ status: 401 });
  await otherPoll;

  // The boot request was answered 200 by the server just before the revocation took effect.
  tab.requests[0].answer({ session: "sessAAAA", items: [card("AB1"), card("AB2")] });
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
  const solo = openTab(makeOrigin(), { stored: { session: "sessAAAA", items: [card("OLD1")] } });
  const soloOpen = solo.open();
  await settle();
  await solo.ctx.purgeOfflineDataOnAuthFailure();
  assert.equal(solo.val("steerBootState"), null);
  solo.requests[0].answer({ session: "sessAAAA", items: [card("AB1")] });
  await soloOpen;
  await settle();
  assert.equal(solo.deck(), "", "the boot answer is discarded after a revocation in this tab");
  assert.equal(solo.storedSnapshot(), null);
  assert.equal(solo.signedOut(), true);

  // 3. The sign-out lands before the open even starts (the purge ran while the scripts loaded).
  const early = openTab(makeOrigin(), { stored: null });
  early.requests[0].answer({ session: "sessAAAA", items: [card("AB1")] });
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
  tab.requests[0].answer({ session: "sessAAAA", items: [card("ZZ9")] });
  await opened;
  assert.equal(tab.deck(), "ZZ9");
  assert.equal(tab.requests.length, 1, "no second request for the first payload");
  assert.equal(tab.val("steerBootState"), null);
  const poll = tab.poll();
  await settle();
  assert.equal(tab.requests.length, 2, "later calls ask again");
  tab.requests[1].answer({ session: "sessAAAA", items: [card("ZZ9")] });
  await poll;

  // An answer nobody collected for ten seconds is too old to paint as live.
  const stale = openTab(makeOrigin());
  stale.requests[0].answer({ session: "sessAAAA", items: [card("OLD1")] });
  stale.advance(15000);
  const p = stale.open();
  await settle();
  assert.equal(stale.requests.length, 2);
  assert.equal(stale.deck(), "");
  stale.requests[1].answer({ session: "sessAAAA", items: [card("NEW1")] });
  await p;
  assert.equal(stale.deck(), "NEW1");

  // The boot request failed: a network error like any other, without asking twice.
  const failed = openTab(makeOrigin());
  failed.requests[0].fail();
  await failed.open();
  assert.equal(failed.requests.length, 1);
  assert.equal(failed.val("offlineModeActive"), true);
});
