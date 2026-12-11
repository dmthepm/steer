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
const DRAFT_STORE_LINE = (read("static/js/ui_helpers.js").match(/^.*localStorage\.setItem\(DRAFT_KEY, inp\.value\).*$/m) || [""])[0];
const DRAFT_LOAD_LINE = (APP_JS.match(/^try \{ const saved = localStorage\.getItem\(DRAFT_KEY\);.*$/m) || [""])[0];
const COMPOSER_SRC = `
const DRAFT_KEY = "desk_dump_draft_v1";
const dumpInput = { value: "" };
function syncComposer() { const inp = dumpInput; ${DRAFT_STORE_LINE} }
${fnSrc(APP_JS, "restoreDumpDraft")}
${DRAFT_LOAD_LINE}
syncComposer();`;
// state.js owns the gate; before round 3 there was none (the stand-in keeps the older scripts loadable).
const GATE_SRC = (read("static/js/state.js").match(/\nlet steerOpenConfirmed = false;\nfunction confirmOpen\(\) \{[\s\S]*?\n\}\n/) || ["let steerOpenConfirmed = true;"])[0];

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

function openTab(origin, { onLine = true, stored = null, now = 40, outbox = [] } = {}) {
  const els = {};
  for (const id of ["deck", "filters", "headerStatusText", "headerRefresh", "composer", "modeBanner", "signedOut", "detailPage", "offlineStrip"]) els[id] = makeEl(id);
  const root = makeEl("html");
  const listeners = {};
  const self = { tab: null };
  const requests = [];
  const replaced = [];
  const session = new Map();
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
    sessionStorage: { getItem: k => (session.has(k) ? session.get(k) : null), setItem: (k, v) => session.set(k, String(v)) },
    location: { search: "", replace: url => replaced.push(url), reload() {} },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    // Every /api/state request waits for the test to answer it.
    fetch: url => new Promise((resolve, reject) => {
      const req = {
        url,
        fail: () => reject(new TypeError("Failed to fetch")),
        // answer() delivers the status line and headers; with bodyLater the JSON body arrives on finishBody().
        answer({ status = 200, session: sid = "", items = [], bodyLater = false } = {}) {
          let finish;
          const body = bodyLater ? new Promise(r => { finish = () => r({ items }); }) : Promise.resolve({ items });
          req.finishBody = finish || (() => {});
          resolve({ status, ok: status >= 200 && status < 300, headers: { get: k => (k === "X-Steer-Session" ? sid : null) }, json: () => body });
        },
      };
      requests.push(req);
    }),
    toast() {},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const tab = {
    ctx, els, root, requests, replaced, deaf: false,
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
  `, ctx);
  vm.runInContext(read("static/js/theme_boot.js"), ctx, { filename: "theme_boot.js" });
  vm.runInContext(GATE_SRC, ctx, { filename: "state_gate.js" });
  vm.runInContext(read("static/js/offline.js"), ctx, { filename: "offline.js" });
  vm.runInContext(read("static/js/api.js"), ctx, { filename: "api.js" });
  vm.runInContext(OPEN_SRC, ctx, { filename: "open_like_app.js" });
  if (outbox.length) vm.runInContext("_offlineMemOutbox = __outbox", Object.assign(ctx, { __outbox: outbox.map(row => ({ ...row })) }));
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
  const conflict = { id: 1, status: "conflict", card_code: "OLD1", conflict_message: "card updated while offline", kind: "decide" };
  const DRAFT = "note to self: call the bank about OLD1";
  const device = () => {
    const origin = makeOrigin();
    origin.store.set("steer_session_v1", "sessAAAA");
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
