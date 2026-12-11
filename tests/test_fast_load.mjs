/**
 * D441 fast open:
 * - the service worker answers the shell from Cache Storage and reconciles in the background
 *   (a changed shell is stored only once whole, and never mixes two releases in one open);
 * - theme_boot.js asks for live state early and holds the deck's last frame (no layout shift);
 * - the deck painted from the local copy is marked "Updating…" until a live answer lands.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ORIGIN = "https://steer.example";
const read = rel => fs.readFileSync(path.join(ROOT, rel), "utf8");

/* ---------- service worker harness ---------- */

function shellHtml(stamps) {
  const tags = Object.entries(stamps).map(([route, v]) => (route.endsWith(".css")
    ? `<link rel="stylesheet" href="${route}?v=${v}" />`
    : route.startsWith("/shared/")
      ? `<link rel="modulepreload" href="${route}?v=${v}" id="steerCoreLink" />`
      : `<script src="${route}?v=${v}"></script>`));
  // The served shell names itself (<html data-shell>, D455); here a release is named by its app.js stamp.
  return `<!doctype html><html lang="en" data-shell="${stamps["/static/js/app.js"]}"><head>${tags.join("")}</head><body>shell</body></html>`;
}

const V1 = { "/static/css/components.css": "1111aaaa1111aaaa", "/static/js/app.js": "1111bbbb1111bbbb", "/shared/steer_core.js": "1111cccc1111cccc" };
const V2 = { "/static/css/components.css": "1111aaaa1111aaaa", "/static/js/app.js": "2222bbbb2222bbbb", "/shared/steer_core.js": "2222cccc2222cccc" };
const keysOf = stamps => Object.entries(stamps).map(([route, v]) => `${route}?v=${v}`);

function makeWorker({ routes = {} } = {}) {
  const stores = new Map();
  const keyOf = key => (typeof key === "string" ? key : new URL(key.url).pathname + new URL(key.url).search);
  const caches = {
    async open(name) {
      if (!stores.has(name)) stores.set(name, new Map());
      const m = stores.get(name);
      return {
        async match(key) { const hit = m.get(keyOf(key)); return hit ? hit.clone() : undefined; },
        async put(key, res) { m.set(keyOf(key), res); },
        async delete(key) { return m.delete(keyOf(key)); },
        async keys() { return [...m.keys()].map(k => ({ url: ORIGIN + k })); },
      };
    },
    async keys() { return [...stores.keys()]; },
    async delete(name) { return stores.delete(name); },
  };
  const net = [];
  const posted = [];
  const handlers = {};
  const server = { routes: { ...routes } };
  const ctx = {
    URL, Response, Promise, Set, Map, Date, JSON, String, Boolean, Object, Array, Error, console,
    caches,
    fetch: async input => {
      const url = new URL(typeof input === "string" ? input : input.url, ORIGIN);
      const key = url.pathname + url.search;
      net.push(key);
      const hit = server.routes[key];
      if (hit === undefined) return new Response("not found", { status: 404 });
      if (hit instanceof Error) throw hit;
      const { status = 200, body = "" } = typeof hit === "string" ? { body: hit } : hit;
      return new Response(body, { status });
    },
    location: { origin: ORIGIN },
    clients: { async matchAll() { return [{ postMessage: msg => posted.push(JSON.parse(JSON.stringify(msg))) }]; }, async claim() {} },
    registration: {},
    skipWaiting() {},
    addEventListener(type, fn) { handlers[type] = fn; },
  };
  ctx.self = ctx;
  vm.createContext(ctx);
  vm.runInContext(read("static/sw.js"), ctx, { filename: "sw.js" });
  const shellCacheName = vm.runInContext("SHELL_CACHE", ctx);

  async function get(pathAndQuery, { mode = "no-cors" } = {}) {
    let answer;
    const background = [];
    handlers.fetch({
      request: { method: "GET", url: ORIGIN + pathAndQuery, mode },
      respondWith(p) { answer = Promise.resolve(p); },
      waitUntil(p) { background.push(Promise.resolve(p)); },
    });
    assert.ok(answer, `worker did not answer ${pathAndQuery}`);
    const res = await answer;
    return { res, settle: () => Promise.all(background) };
  }
  // With `told`, the message carries a port and every reply sent on it is pushed there.
  async function message(data, told = null) {
    const background = [];
    const ports = told ? [{ postMessage: msg => told.push(JSON.parse(JSON.stringify(msg))) }] : [];
    handlers.message({ data, ports, waitUntil(p) { background.push(Promise.resolve(p)); } });
    await Promise.all(background);
  }
  async function seed(entries) {
    const cache = await caches.open(shellCacheName);
    for (const [key, body] of Object.entries(entries)) await cache.put(key, new Response(body));
  }
  const cached = () => [...(stores.get(shellCacheName) || new Map()).keys()].sort();
  const cachedText = async key => { const hit = (stores.get(shellCacheName) || new Map()).get(key); return hit ? hit.clone().text() : null; };
  return { ctx, get, message, seed, cached, cachedText, net, posted, server, stores };
}

function seedV1() {
  const entries = { "/": shellHtml(V1), "/config.js": "window.__STEER_BOOT_CONFIG__ = {};" };
  for (const key of keysOf(V1)) entries[key] = `body of ${key}`;
  return entries;
}
const FRESH_CONFIG = "window.__STEER_BOOT_CONFIG__ = {\"fresh\":true};";
function serveRelease(stamps, extra = {}) {
  const routes = { "/": shellHtml(stamps), "/config.js": FRESH_CONFIG };
  for (const key of keysOf(stamps)) routes[key] = `body of ${key}`;
  return { ...routes, ...extra };
}

test("a stored shell answers the open with no network in front of it", async () => {
  const w = makeWorker({ routes: serveRelease(V1, { "/config.js": "window.__STEER_BOOT_CONFIG__ = {};" }) });
  await w.seed(seedV1());

  const nav = await w.get("/?card=AB12", { mode: "navigate" });
  assert.equal(await nav.res.text(), shellHtml(V1));
  for (const key of keysOf(V1)) {
    const asset = await w.get(key);
    assert.equal(await asset.res.text(), `body of ${key}`);
  }
  assert.equal(await (await w.get("/config.js")).res.text(), "window.__STEER_BOOT_CONFIG__ = {};");
  // Only the background check touched the network, and it asked for nothing the device already held.
  await nav.settle();
  assert.deepEqual(w.net.sort(), ["/", "/config.js"]);
  assert.deepEqual(w.posted, [], "an unchanged shell tells the page nothing");
});

test("a new release is stored whole in the background and takes over on the next open", async () => {
  const w = makeWorker({ routes: serveRelease(V2) });
  await w.seed(seedV1());

  const first = await w.get("/", { mode: "navigate" });
  assert.equal(await first.res.text(), shellHtml(V1), "this open still runs the shell it started with");
  await first.settle();

  assert.equal(await w.cachedText("/"), shellHtml(V2));
  for (const key of keysOf(V2)) assert.ok(w.cached().includes(key), `${key} stored before the shell that names it`);
  // The open page still runs release 1: its files stay until the next open.
  for (const key of keysOf(V1)) assert.ok(w.cached().includes(key), `${key} kept for the open page`);
  assert.deepEqual(w.posted, [], "the worker reloads no page: the page's own shell guard decides (D455)");
  assert.equal(await w.cachedText("/config.js"), FRESH_CONFIG, "boot config for the next open rides along");

  w.net.length = 0;
  const second = await w.get("/", { mode: "navigate" });
  assert.equal(await second.res.text(), shellHtml(V2));
  for (const key of keysOf(V2)) await w.get(key);
  await second.settle();
  assert.deepEqual(w.net.sort(), ["/", "/config.js"], "release 2 opens from the device too");
  const gone = keysOf(V1).filter(key => !keysOf(V2).includes(key));
  for (const key of gone) assert.ok(!w.cached().includes(key), `${key} from the old release is dropped`);
});

test("a release that cannot be stored whole leaves the old shell intact", async () => {
  const broken = serveRelease(V2, { "/static/js/app.js?v=2222bbbb2222bbbb": { status: 500, body: "boom" } });
  const w = makeWorker({ routes: broken });
  await w.seed(seedV1());

  const nav = await w.get("/", { mode: "navigate" });
  await nav.settle();
  assert.equal(await w.cachedText("/"), shellHtml(V1), "the shell is not swapped while a file it names is missing");
  for (const key of keysOf(V1)) assert.ok(w.cached().includes(key));
  assert.deepEqual(w.posted, []);

  // Offline: the background check fails quietly and the open still works.
  const offline = makeWorker({ routes: { "/": new TypeError("Failed to fetch") } });
  await offline.seed(seedV1());
  const nav2 = await offline.get("/", { mode: "navigate" });
  assert.equal(await nav2.res.text(), shellHtml(V1));
  await nav2.settle();
  assert.equal(await offline.cachedText("/"), shellHtml(V1));
});

test("a stamped file is fetched once and then kept; an unstamped one still asks the network", async () => {
  const stamped = "/static/js/app.js?v=1111bbbb1111bbbb";
  const w = makeWorker({ routes: { [stamped]: "app v1", "/static/js/app.js": "app latest", "/static/icons/heading-sweep-180.png": "png" } });

  assert.equal(await (await w.get(stamped)).res.text(), "app v1");
  assert.equal(await (await w.get(stamped)).res.text(), "app v1");
  assert.deepEqual(w.net, [stamped], "the second read came from the device");

  w.net.length = 0;
  await w.get("/static/js/app.js");
  await w.get("/static/js/app.js");
  assert.deepEqual(w.net, ["/static/js/app.js", "/static/js/app.js"], "an unstamped URL may change, so it is checked");
  // A query that is not a content stamp is not treated as one.
  assert.equal(vm.runInContext('fastShellKey(new URL("https://steer.example/static/js/app.js?v=../../x"))', w.ctx), "");
  assert.equal(vm.runInContext('fastShellKey(new URL("https://steer.example/media/1/0?v=1111bbbb1111bbbb"))', w.ctx), "");
});

test("a lapsed sign-in seen by the background check drops every cache and tells the page", async () => {
  const w = makeWorker({ routes: { "/": { status: 401, body: "login" } } });
  await w.seed(seedV1());
  const nav = await w.get("/", { mode: "navigate" });
  assert.equal(await nav.res.text(), shellHtml(V1));
  await nav.settle();
  assert.deepEqual(w.cached(), []);
  assert.deepEqual(w.posted, [{ type: "steer-auth-revoked" }]);

  // With nothing stored, the sign-in page itself comes straight from the server.
  w.net.length = 0;
  const again = await w.get("/", { mode: "navigate" });
  assert.equal(again.res.status, 401);
  await again.settle();
  assert.deepEqual(w.cached(), [], "a 401 is never stored");
});

test("a page the worker did not serve can ask for the shell to be stored", async () => {
  const w = makeWorker({ routes: serveRelease(V1) });
  await w.message({ type: "STEER_WARM_SHELL" });
  assert.equal(await w.cachedText("/"), shellHtml(V1));
  for (const key of keysOf(V1)) assert.ok(w.cached().includes(key));
  assert.deepEqual(w.posted, [], "a first install is not an update");
});

test("a page about to reload is told which shell the worker holds once it has checked", async () => {
  const w = makeWorker({ routes: serveRelease(V2) });
  await w.seed(seedV1());
  const told = [];
  await w.message({ type: "STEER_WARM_SHELL" }, told);
  assert.equal(await w.cachedText("/"), shellHtml(V2), "the new shell is stored whole before the answer");
  assert.deepEqual(told, [{ shell: V2["/static/js/app.js"] }]);

  // A release that cannot be stored whole: the worker still holds the old shell, and says so.
  const broken = makeWorker({ routes: serveRelease(V2, { "/static/js/app.js?v=2222bbbb2222bbbb": { status: 500, body: "boom" } }) });
  await broken.seed(seedV1());
  const toldBroken = [];
  await broken.message({ type: "STEER_WARM_SHELL" }, toldBroken);
  assert.deepEqual(toldBroken, [{ shell: V1["/static/js/app.js"] }]);

  // Nothing held and nothing to fetch: no shell to reload onto.
  const empty = makeWorker({ routes: { "/": new TypeError("Failed to fetch") } });
  const toldEmpty = [];
  await empty.message({ type: "STEER_WARM_SHELL" }, toldEmpty);
  assert.deepEqual(toldEmpty, [{ shell: "" }]);
});

test("/api is never answered from or written to the shell cache", async () => {
  const w = makeWorker({ routes: { "/api/state": "{\"items\":[]}" } });
  await w.get("/api/state");
  await w.get("/api/state");
  assert.deepEqual(w.net, ["/api/state", "/api/state"]);
  assert.deepEqual(w.cached(), []);
});

/* ---------- theme_boot.js ---------- */

function bootTheme({ hint = null, search = "", onLine = true, failing = false } = {}) {
  const attrs = new Map();
  const styles = new Map();
  const classes = new Set();
  const asked = [];
  const ctx = {
    setTimeout: () => 1, clearTimeout() {}, Object, String, Promise,
    document: {
      documentElement: {
        setAttribute: (k, v) => attrs.set(k, v),
        classList: { add: c => classes.add(c), remove: c => classes.delete(c) },
        style: { setProperty: (k, v) => styles.set(k, v) },
      },
      querySelectorAll: () => [],
    },
    localStorage: { getItem: key => (key === "steer_boot_v1" ? hint : null), setItem() {}, removeItem() {} },
    location: { search },
    navigator: { onLine },
    fetch: url => { asked.push(url); return failing ? Promise.reject(new TypeError("Failed to fetch")) : Promise.resolve({ ok: true }); },
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/theme_boot.js"), ctx, { filename: "theme_boot.js" });
  return { attrs, styles, asked, early: vm.runInContext("steerBootState", ctx) };
}

test("theme_boot asks for live state before the app scripts and holds the last deck frame", async () => {
  const stored = bootTheme({ hint: "43,1" });
  assert.equal(stored.attrs.get("data-boot"), "tags");
  assert.equal(stored.styles.get("--boot-filters-h"), "43px");
  assert.deepEqual(stored.asked, ["/api/state"]);
  assert.ok(stored.early && typeof stored.early.then === "function");

  const empty = bootTheme({ hint: "14,0" });
  assert.equal(empty.attrs.get("data-boot"), "plain");
  assert.equal(empty.styles.get("--boot-filters-h"), "14px");

  // Nothing stored yet, or a value that is not the two small numbers this file writes: the skeleton frame.
  for (const hint of [null, "", "999,1", "43,2", "43", "<img src=x>,1", "43px,1"]) {
    const fresh = bootTheme({ hint });
    assert.equal(fresh.attrs.get("data-boot"), "new", `hint ${JSON.stringify(hint)}`);
    assert.equal(fresh.styles.size, 0);
  }

  assert.deepEqual(bootTheme({ hint: "43,1", onLine: false }).asked, [], "no request while the device says it is offline");
  // A request that fails keeps its rejection for loadState() and never surfaces as an unhandled one.
  await assert.rejects(bootTheme({ failing: true }).early, /Failed to fetch/);
  const preview = bootTheme({ hint: "43,1", search: "?demo_view=skeleton" });
  assert.deepEqual(preview.asked, []);
  assert.equal(preview.attrs.get("data-boot"), "new", "the skeleton preview always shows the skeleton");
});

/* ---------- api.js: early answer, refresh mark, boot frame ---------- */

function makeEl() {
  const attrs = new Map();
  const classes = new Set();
  return {
    hidden: true, offsetHeight: 0, textContent: "", style: {}, attrs, classes,
    setAttribute(k, v) { attrs.set(k, String(v)); },
    removeAttribute(k) { attrs.delete(k); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    classList: { contains: c => classes.has(c) },
  };
}

function loadApi({ early = null, offline = false } = {}) {
  const els = { headerRefresh: makeEl(), deck: makeEl(), filters: makeEl(), composer: makeEl(), modeBanner: makeEl() };
  els.filters.offsetHeight = 43;
  els.composer.classes.add("has-text");
  const root = makeEl();
  root.attrs.set("data-boot", "tags");
  const timers = [];
  const store = new Map();
  const session = new Map();
  const fetched = [];
  const replaced = [];
  let reloads = 0;
  let now = 120;
  const ctx = {
    Date, Promise, Object, String, Math, Number, Boolean, Array, Set, JSON,
    setTimeout: (fn, ms) => { timers.push({ fn, ms, live: true }); return timers.length; },
    clearTimeout: id => { if (timers[id - 1]) timers[id - 1].live = false; },
    performance: { now: () => now },
    document: { hidden: false, documentElement: root, getElementById: id => els[id] || null },
    localStorage: { getItem: k => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k) },
    sessionStorage: { getItem: k => (session.has(k) ? session.get(k) : null), setItem: (k, v) => session.set(k, String(v)) },
    location: { replace: url => replaced.push(url), reload: () => { reloads += 1; } },
    fetch: async url => { fetched.push(url); return ctx.__next(); },
    toast() {},
  };
  ctx.__next = () => ({ status: 200, ok: true, json: async () => ({ items: [{ code: "AB1" }] }) });
  vm.createContext(ctx);
  // The globals the other static scripts own, reduced to what loadState() and _applyStatePayload() read.
  vm.runInContext(`
    const STEER_BOOT_HINT_KEY = "steer_boot_v1";
    let steerBootState = null;
    let knownCodes = null, allItems = [], snoozedItems = [], parkedActionItems = [], businessPulse = [], recentStatsCache = null;
    let pushEndpoint = "", balanceDeckRev = "", offlineModeActive = ${offline ? "true" : "false"}, offlineOutboxCache = [], offlineDraining = false;
    const newlyArrivedCodes = new Set();
    let reveals = 0, purges = 0;
    function ingestReleaseUpdate() {} function ingestBalanceDeck() {} function renderFilters() {} function renderDeck() {}
    async function handlePendingInApp() { return []; }
    function steerBootReveal() { reveals += 1; }
    function isDeviceOffline() { return false; }
    function getOfflineAuthGeneration() { return 0; }
    async function saveOfflineSnapshot() { return true; }
    async function loadOfflineSnapshot() { return null; }
    async function purgeOfflineDataOnAuthFailure() { purges += 1; }
  `, ctx);
  vm.runInContext(read("static/js/api.js"), ctx, { filename: "api.js" });
  if (early) vm.runInContext("steerBootState = __early", Object.assign(ctx, { __early: early }));
  const runTimers = () => { for (const t of timers) if (t.live) { t.live = false; t.fn(); } };
  const val = expr => vm.runInContext(expr, ctx);
  return { ctx, els, root, timers, runTimers, store, fetched, replaced, val, reloads: () => reloads, setNow: v => { now = v; } };
}

test("the first loadState takes the answer asked for at boot; later calls ask again", async () => {
  const live = { status: 200, ok: true, json: async () => ({ items: [{ code: "ZZ9" }] }) };
  const a = loadApi({ early: Promise.resolve(live) });
  await a.ctx.loadState(true);
  assert.deepEqual(a.fetched, [], "no second request for the first payload");
  assert.equal(a.val("allItems[0].code"), "ZZ9");
  assert.equal(a.val("steerBootState"), null);
  a.ctx.__next = () => live;
  await a.ctx.loadState(true);
  assert.deepEqual(a.fetched, ["/api/state"]);

  // The early request failed: that is a network error, so the offline copy takes over without asking twice.
  const failed = Promise.reject(new TypeError("Failed to fetch"));
  failed.catch(() => {});
  const b = loadApi({ early: failed });
  await b.ctx.loadState(true);
  assert.deepEqual(b.fetched, []);
  assert.equal(b.val("offlineModeActive"), true);
  await b.ctx.loadState(true);
  assert.deepEqual(b.fetched, ["/api/state"], "the next poll asks the network again");
  assert.equal(b.val("allItems[0].code"), "AB1");

  // An answer nobody collected for ten seconds is too old to paint as live.
  const c = loadApi({ early: Promise.resolve(live) });
  c.setNow(15000);
  await c.ctx.loadState(true);
  assert.deepEqual(c.fetched, ["/api/state"]);
  assert.equal(c.val("allItems[0].code"), "AB1");
});

test("a deck painted from the local copy is marked Updating until the live one lands", async () => {
  const a = loadApi();
  await a.ctx._applyStatePayload({ items: [{ code: "AB1" }] }, { fromCache: true });
  assert.equal(a.els.headerRefresh.hidden, true, "a quick answer never flashes the label");
  assert.equal(a.timers.filter(t => t.live).length, 1);
  assert.equal(a.timers.find(t => t.live).ms, a.val("REFRESH_MARK_DELAY_MS"));
  a.runTimers();
  assert.equal(a.els.headerRefresh.hidden, false);
  assert.equal(a.els.deck.attrs.get("aria-busy"), "true");

  await a.ctx._applyStatePayload({ items: [{ code: "AB1" }] }, { fromCache: false });
  assert.equal(a.els.headerRefresh.hidden, true);
  assert.equal(a.els.deck.attrs.get("aria-busy"), "false");

  // Live lands inside the delay: the label never shows.
  const b = loadApi();
  await b.ctx._applyStatePayload({ items: [] }, { fromCache: true });
  await b.ctx._applyStatePayload({ items: [] }, { fromCache: false });
  b.runTimers();
  assert.equal(b.els.headerRefresh.hidden, true);

  // Offline: the offline strip explains the cached deck, so nothing claims to be updating.
  const c = loadApi({ offline: true });
  await c.ctx._applyStatePayload({ items: [] }, { fromCache: true });
  c.runTimers();
  assert.equal(c.els.headerRefresh.hidden, true);
});

test("the first render releases the boot frame and remembers the one it settled into", async () => {
  const a = loadApi();
  assert.equal(a.root.attrs.get("data-boot"), "tags");
  await a.ctx._applyStatePayload({ items: [{ code: "AB1" }] }, { fromCache: true });
  assert.equal(a.root.attrs.has("data-boot"), false);
  assert.equal(a.store.get("steer_boot_v1"), "43,1");
  assert.equal(a.val("reveals"), 1);

  a.els.filters.offsetHeight = 14;
  a.els.composer.classes.delete("has-text");
  await a.ctx._applyStatePayload({ items: [] }, { fromCache: false });
  assert.equal(a.store.get("steer_boot_v1"), "14,0");
});

test("a lapsed sign-in on a cold open goes to the sign-in page once; mid-session it does not navigate", async () => {
  const a = loadApi();
  a.ctx.__next = () => ({ status: 401, ok: false });
  await a.ctx.loadState(true);
  assert.equal(a.val("purges"), 1);
  assert.deepEqual(a.replaced, ["/"]);
  await a.ctx.loadState(true);
  assert.deepEqual(a.replaced, ["/"], "never a redirect loop");

  const b = loadApi();
  await b.ctx.loadState(true);
  b.ctx.__next = () => ({ status: 401, ok: false });
  await b.ctx.loadState(true);
  assert.equal(b.val("purges"), 1);
  assert.deepEqual(b.replaced, [], "an open session keeps its screen");
});

test("the one shell reload (D455) asks a controlling worker to store the new shell first", async () => {
  const MINE = "aaaa0000aaaa0000", NEXT = "bbbb1111bbbb1111";
  // A page on shell MINE, at rest, back in the app; `worker` is the controlling service worker, if any.
  const page = ({ worker = true } = {}) => {
    const p = loadApi();
    p.root.attrs.set("data-shell", MINE);
    p.asked = [];
    p.ctx.MessageChannel = class {
      constructor() { this.port1 = {}; this.port2 = { reply: data => this.port1.onmessage({ data }) }; }
    };
    p.ctx.navigator = { serviceWorker: { controller: worker ? { postMessage: (msg, ports) => p.asked.push({ type: msg.type, port: ports[0] }) } : null } };
    p.val("steerAtRest = () => true; shellReturnQuiet = true");
    return p;
  };
  const settle = () => new Promise(r => setImmediate(r));

  const plain = page({ worker: false });
  plain.ctx.noteServerShell(NEXT);
  assert.equal(plain.reloads(), 1, "no worker in front of the page: the reload is D455's own");

  const a = page();
  a.ctx.noteServerShell(NEXT);
  assert.equal(a.reloads(), 0, "a reload now would land on the worker's stored copy of this same shell");
  assert.deepEqual(a.asked.map(x => x.type), ["STEER_WARM_SHELL"]);
  a.asked[0].port.reply({ shell: NEXT });
  await settle();
  assert.equal(a.reloads(), 1);
  assert.equal(a.val('sessionStorage.getItem("steer_shell_tried_from")'), MINE, "the attempt is the loaded shell's one");
  a.val("shellReturnQuiet = true");
  a.ctx.noteServerShell(NEXT);
  assert.deepEqual([a.reloads(), a.asked.length], [1, 1], "one attempt per loaded shell: the worker is not asked again");

  const holds = {
    "the worker could not store the new shell": p => p.asked[0].port.reply({ shell: MINE }),
    "the worker holds no shell": p => p.asked[0].port.reply({ shell: "" }),
    "the page was touched while the worker worked": p => { p.val("shellReturnQuiet = false"); p.asked[0].port.reply({ shell: NEXT }); },
    "the page is no longer at rest": p => { p.val("steerAtRest = () => false"); p.asked[0].port.reply({ shell: NEXT }); },
  };
  for (const [name, answer] of Object.entries(holds)) {
    const p = page();
    p.ctx.noteServerShell(NEXT);
    answer(p);
    await settle();
    assert.equal(p.reloads(), 0, name);
    assert.equal(p.val('sessionStorage.getItem("steer_shell_tried_from")'), null, name + ": the attempt is not spent");
  }

  // An open is a return to the app: the first live answer of a page opened from the worker's store decides.
  assert.equal(loadApi().val("shellReturnQuiet"), true);
  assert.ok(!/applyStoredShellIfIdle|steer-shell-updated|steer_shell_swap_at/.test(read("static/js/api.js") + read("static/sw.js")), "no second reload path");
});

test("the core is imported by the stamped URL the shell preloads", () => {
  const a = loadApi();
  assert.equal(a.ctx.steerCoreUrl(), "/shared/steer_core.js");
  const link = makeEl();
  link.attrs.set("href", "/shared/steer_core.js?v=1111cccc1111cccc");
  a.els.steerCoreLink = link;
  assert.equal(a.ctx.steerCoreUrl(), "/shared/steer_core.js?v=1111cccc1111cccc");
  assert.match(read("static/js/app.js"), /import\(steerCoreUrl\(\)\)\.then\(startSteer, showSteerBootError\);/);
  assert.match(read("static/index.html"), /<link rel="modulepreload" href="\/shared\/steer_core\.js" id="steerCoreLink" \/>/);
});
