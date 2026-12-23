/**
 * D441 fast open (the sign-in / session rules are in test_fast_load_session.mjs):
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
import { createHash, webcrypto } from "node:crypto";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ORIGIN = "https://steer.example";
const read = rel => fs.readFileSync(path.join(ROOT, rel), "utf8");

/* ---------- service worker harness ---------- */

// A stamp is the first 16 hex of the body's SHA-256, exactly as static_assets.content_version() writes it.
const stampOf = body => createHash("sha256").update(body).digest("hex").slice(0, 16);
const BODIES = {
  css: "/* components */ .card { display: block }",
  app1: "/* app, release 1 */ let release = 1;",
  app2: "/* app, release 2 */ let release = 2;",
  core1: "export const release = 1;",
  core2: "export const release = 2;",
  cfg1: "window.__STEER_BOOT_CONFIG__ = {\"app_name\":\"Steer\"};",
  cfg2: "window.__STEER_BOOT_CONFIG__ = {\"app_name\":\"Steer\",\"fresh\":true};",
};
// A release: route -> body. Its keys are the stamped URLs the shell names.
const R1 = { "/static/css/components.css": BODIES.css, "/static/js/app.js": BODIES.app1, "/shared/steer_core.js": BODIES.core1, "/config.js": BODIES.cfg1 };
const R2 = { "/static/css/components.css": BODIES.css, "/static/js/app.js": BODIES.app2, "/shared/steer_core.js": BODIES.core2, "/config.js": BODIES.cfg2 };
const keyOf = (route, body) => `${route}?v=${stampOf(body)}`;
const keysOf = release => Object.entries(release).map(([route, body]) => keyOf(route, body));

const shellName = release => stampOf(JSON.stringify(release));
function shellHtml(release) {
  const tags = Object.entries(release).map(([route, body]) => {
    const url = keyOf(route, body);
    if (route.endsWith(".css")) return `<link rel="stylesheet" href="${url}" />`;
    if (route.startsWith("/shared/")) return `<link rel="modulepreload" href="${url}" id="steerCoreLink" />`;
    return `<script src="${url}"></script>`;
  });
  // The served shell names itself (<html data-shell>, D455); here a release is named by a hash of its files.
  return `<!doctype html><html lang="en" data-shell="${shellName(release)}"><head>${tags.join("")}</head><body>shell</body></html>`;
}

// What the server answers: the shell, and for every route its CURRENT body whatever stamp was asked for
// (deck_pwa.py serves the current file on an out-of-date stamp). `extra` overrides by exact URL.
function serveRelease(release, extra = {}) {
  const routes = { "/": shellHtml(release) };
  for (const [route, body] of Object.entries(release)) routes[route] = body;
  return { ...routes, ...extra };
}

// mediaClock: how fast the worker's own timers run (0.01: its three seconds take thirty milliseconds).
function makeWorker({ routes = {}, mediaClock = 1 } = {}) {
  const stores = new Map();
  const cacheKey = key => (typeof key === "string" ? key : new URL(key.url).pathname + new URL(key.url).search);
  const failPut = new Set();
  const caches = {
    async open(name) {
      if (!stores.has(name)) stores.set(name, new Map());
      const m = stores.get(name);
      return {
        async match(key) { const hit = m.get(cacheKey(key)); return hit ? hit.clone() : undefined; },
        async put(key, res) { if (failPut.has(cacheKey(key))) throw new Error("QuotaExceededError"); m.set(cacheKey(key), res); },
        async delete(key) { return m.delete(cacheKey(key)); },
        async keys() { return [...m.keys()].map(k => ({ url: ORIGIN + k })); },
      };
    },
    async keys() { return [...stores.keys()]; },
    async delete(name) { return stores.delete(name); },
  };
  const net = [];
  const posted = [];
  const navigated = []; // every page the worker moved itself: [client id, url] (round 4: never)
  const toldPages = []; // what the worker told one page: [client id, message]
  const handlers = {};
  const server = { routes: { ...routes } };
  const ctx = {
    URL, Response, Promise, Set, Map, Date, JSON, String, Boolean, Object, Array, Error, RegExp, console,
    setTimeout: (fn, ms, arg) => setTimeout(fn, ms * mediaClock, arg), clearTimeout,
    crypto: webcrypto,
    caches,
    fetch: async input => {
      const url = new URL(typeof input === "string" ? input : input.url, ORIGIN);
      const key = url.pathname + url.search;
      net.push(key);
      // Exact URL first; a stamped URL otherwise gets the route's current body.
      let hit = Object.prototype.hasOwnProperty.call(server.routes, key) ? server.routes[key] : server.routes[url.pathname];
      if (typeof hit === "function") hit = hit();
      if (hit === undefined) return new Response("not found", { status: 404 });
      if (hit instanceof Error) throw hit;
      if (hit && hit.response) return hit.response;
      const { status = 200, body = "" } = typeof hit === "string" ? { body: hit } : hit;
      return new Response(body, { status });
    },
    location: { origin: ORIGIN },
    clients: {
      async matchAll() { return [{ postMessage: msg => posted.push(JSON.parse(JSON.stringify(msg))) }]; },
      async get(id) {
        return {
          id, url: `${ORIGIN}/?page=${id}`,
          async navigate(url) { navigated.push([id, url]); },
          postMessage: msg => toldPages.push([id, JSON.parse(JSON.stringify(msg))]),
        };
      },
      async claim() {},
    },
    registration: {},
    skipWaiting() {},
    addEventListener(type, fn) { handlers[type] = fn; },
  };
  ctx.self = ctx;
  vm.createContext(ctx);
  vm.runInContext(read("static/sw.js"), ctx, { filename: "sw.js" });
  const shellCacheName = vm.runInContext("SHELL_CACHE", ctx);

  async function get(pathAndQuery, { mode = "no-cors", client = "page-1" } = {}) {
    let answer;
    const background = [];
    handlers.fetch({
      clientId: mode === "navigate" ? "" : client,
      request: { method: "GET", url: ORIGIN + pathAndQuery, mode },
      respondWith(p) { answer = Promise.resolve(p); },
      waitUntil(p) { background.push(Promise.resolve(p)); },
    });
    assert.ok(answer, `worker did not answer ${pathAndQuery}`);
    const res = await answer;
    return { res, settle: () => Promise.all(background) };
  }
  // Fetch and wait for everything the worker does after answering.
  async function load(pathAndQuery, opts) {
    const got = await get(pathAndQuery, opts);
    const text = await got.res.clone().text();
    await got.settle();
    return { status: got.res.status, text };
  }
  // With `told`, the message carries a port and every reply sent on it is pushed there.
  async function message(data, told = null) {
    const background = [];
    const ports = told ? [{ postMessage: msg => told.push(JSON.parse(JSON.stringify(msg))) }] : [];
    handlers.message({ data, ports, waitUntil(p) { background.push(Promise.resolve(p)); } });
    await Promise.all(background);
  }
  async function seed(release) {
    const cache = await caches.open(shellCacheName);
    await cache.put("/", new Response(shellHtml(release)));
    for (const [route, body] of Object.entries(release)) await cache.put(keyOf(route, body), new Response(body));
  }
  const cached = () => [...(stores.get(shellCacheName) || new Map()).keys()].sort();
  const cachedText = async key => { const hit = (stores.get(shellCacheName) || new Map()).get(key); return hit ? hit.clone().text() : null; };
  return { ctx, get, load, message, seed, cached, cachedText, net, posted, navigated, toldPages, server, stores, failPut };
}

// Everything held under a stamp must be the body that stamp names: the invariant behind every test below.
async function assertCacheIsHonest(w) {
  for (const key of w.cached()) {
    if (!key.includes("?v=")) continue;
    assert.equal(stampOf(await w.cachedText(key)), key.split("?v=")[1], `${key} holds another body`);
  }
  const html = await w.cachedText("/");
  if (html === null) return;
  const named = [...html.matchAll(/(?:src|href)="([^"]+\?v=[0-9a-f]{16})"/g)].map(m => m[1]);
  assert.ok(named.some(key => key.startsWith("/config.js?v=")), "a published shell names its boot config by content");
  for (const key of named) assert.ok(w.cached().includes(key), `published shell names ${key}, which is not held`);
}

test("a stored shell answers the open with no network in front of it", async () => {
  const w = makeWorker({ routes: serveRelease(R1) });
  await w.seed(R1);

  const nav = await w.get("/?card=AB12", { mode: "navigate" });
  assert.equal(await nav.res.text(), shellHtml(R1));
  for (const [route, body] of Object.entries(R1)) {
    const asset = await w.get(keyOf(route, body));
    assert.equal(await asset.res.text(), body);
  }
  // Only the background check touched the network, and it asked for nothing the device already held.
  await nav.settle();
  assert.deepEqual(w.net, ["/"]);
  assert.deepEqual(w.posted, [], "an unchanged shell tells the page nothing");
  await assertCacheIsHonest(w);
});

test("a new release is stored whole in the background and takes over on the next open", async () => {
  const w = makeWorker({ routes: serveRelease(R2) });
  await w.seed(R1);

  const first = await w.get("/", { mode: "navigate" });
  assert.equal(await first.res.text(), shellHtml(R1), "this open still runs the shell it started with");
  await first.settle();

  assert.equal(await w.cachedText("/"), shellHtml(R2));
  for (const key of keysOf(R2)) assert.ok(w.cached().includes(key), `${key} stored before the shell that names it`);
  // The open page still runs release 1: its files stay until the next open.
  for (const key of keysOf(R1)) assert.ok(w.cached().includes(key), `${key} kept for the open page`);
  assert.deepEqual(w.posted, [], "the worker reloads no page: the page's own shell guard decides (D455)");
  await assertCacheIsHonest(w);

  w.net.length = 0;
  const second = await w.get("/", { mode: "navigate" });
  assert.equal(await second.res.text(), shellHtml(R2));
  for (const [route, body] of Object.entries(R2)) assert.equal(await (await w.get(keyOf(route, body))).res.text(), body);
  await second.settle();
  assert.deepEqual(w.net, ["/"], "release 2 opens from the device too");
  const gone = keysOf(R1).filter(key => !keysOf(R2).includes(key));
  assert.equal(gone.length, 3);
  for (const key of gone) assert.ok(!w.cached().includes(key), `${key} from the old release is dropped`);
});

test("a release that cannot be stored whole leaves the old shell intact", async () => {
  const app2 = keyOf("/static/js/app.js", BODIES.app2);
  const cfg2 = keyOf("/config.js", BODIES.cfg2);
  const cases = {
    "a script answers 500": w => { w.server.routes[app2] = { status: 500, body: "boom" }; },
    "a script cannot be fetched": w => { w.server.routes[app2] = new TypeError("Failed to fetch"); },
    "the boot config cannot be fetched": w => { w.server.routes[cfg2] = new TypeError("Failed to fetch"); },
    "the boot config answers 503": w => { w.server.routes[cfg2] = { status: 503, body: "busy" }; },
    "the boot config cannot be written": w => { w.failPut.add(cfg2); },
    "a script cannot be written": w => { w.failPut.add(app2); },
    "the shell itself cannot be written": w => { w.failPut.add("/"); },
  };
  for (const [name, breakIt] of Object.entries(cases)) {
    const w = makeWorker({ routes: serveRelease(R2) });
    await w.seed(R1);
    breakIt(w);
    await w.load("/", { mode: "navigate" });
    assert.equal(await w.cachedText("/"), shellHtml(R1), `${name}: the shell is not swapped while a file it names is missing`);
    for (const key of keysOf(R1)) assert.ok(w.cached().includes(key), `${name}: ${key} kept`);
    assert.deepEqual(w.posted, [], name);
    await assertCacheIsHonest(w);
  }

  // Offline: the background check fails quietly and the open still works.
  const offline = makeWorker({ routes: { "/": new TypeError("Failed to fetch") } });
  await offline.seed(R1);
  const nav = await offline.load("/", { mode: "navigate" });
  assert.equal(nav.text, shellHtml(R1));
  assert.equal(await offline.cachedText("/"), shellHtml(R1));
});

test("a shell is published only by the background check: a first answer from the network is never stored as it is", async () => {
  // Nothing stored yet and the release cannot be completed (one script is failing).
  const app1 = keyOf("/static/js/app.js", BODIES.app1);
  const w = makeWorker({ routes: serveRelease(R1, { [app1]: { status: 500, body: "boom" } }) });
  const nav = await w.load("/", { mode: "navigate" });
  assert.equal(nav.text, shellHtml(R1), "the page still gets the server's answer");
  assert.ok(!w.cached().includes("/"), "an unverified shell is not kept");
  await assertCacheIsHonest(w);

  // A shell that does not name its boot config by content cannot be published at all.
  const bare = { "/static/css/components.css": BODIES.css, "/static/js/app.js": BODIES.app1 };
  const w2 = makeWorker({ routes: serveRelease(bare) });
  await w2.load("/", { mode: "navigate" });
  assert.ok(!w2.cached().includes("/"));

  // Once the release is whole, the same open path publishes it.
  delete w.server.routes[app1];
  await w.load("/", { mode: "navigate" });
  assert.equal(await w.cachedText("/"), shellHtml(R1));
  await assertCacheIsHonest(w);
});

test("a stamped file is fetched once and then kept; an unstamped one still asks the network", async () => {
  const stamped = keyOf("/static/js/app.js", BODIES.app1);
  const w = makeWorker({ routes: { "/static/js/app.js": BODIES.app1, "/static/icons/heading-sweep-180.png": "png" } });

  assert.equal((await w.load(stamped)).text, BODIES.app1);
  assert.equal((await w.load(stamped)).text, BODIES.app1);
  assert.deepEqual(w.net, [stamped], "the second read came from the device");

  w.net.length = 0;
  await w.load("/static/js/app.js");
  await w.load("/static/js/app.js");
  assert.deepEqual(w.net, ["/static/js/app.js", "/static/js/app.js"], "an unstamped URL may change, so it is checked");
  // A query that is not a content stamp is not treated as one, and an unstamped config is never kept.
  const key = url => vm.runInContext(`fastShellKey(new URL(${JSON.stringify(ORIGIN + url)}))`, w.ctx);
  assert.equal(key("/static/js/app.js?v=../../x"), "");
  assert.equal(key("/static/js/app.js?v=1111bbbb"), "", "a stamp is exactly 16 hex");
  assert.equal(key("/media/1/0?v=1111bbbb1111bbbb"), "");
  assert.equal(key("/config.js"), "");
  assert.equal(key(keyOf("/config.js", BODIES.cfg1)), keyOf("/config.js", BODIES.cfg1));
});

test("mid-rollout: a page is never handed a body its stamp does not name; the worker stores a whole shell and tells the page, never moves it", async () => {
  // The page holds release-1 HTML; the deploy lands before it fetches its files. The server answers every
  // release-1 URL with the release-2 file (deck_pwa.py: current bytes, no-store).
  const app1 = keyOf("/static/js/app.js", BODIES.app1);
  const core1 = keyOf("/shared/steer_core.js", BODIES.core1);
  const cfg1 = keyOf("/config.js", BODIES.cfg1);
  const w = makeWorker({ routes: serveRelease(R2) });

  // 1. The page's own requests (the worker holds nothing). Release-2 code never reaches the release-1 page.
  const answers = await Promise.all([app1, core1, cfg1].map(key => w.get(key)));
  for (const [i, key] of [app1, core1, cfg1].entries()) {
    assert.equal(answers[i].res.status, 409, `${key} is refused`);
    assert.equal(await answers[i].res.text(), "", "with no body to run");
    assert.equal(answers[i].res.headers.get("Cache-Control"), "no-store");
  }
  // A file both releases share is the body its stamp names: served, and kept.
  const css = keyOf("/static/css/components.css", BODIES.css);
  const shared = await w.get(css);
  assert.equal(await shared.res.text(), BODIES.css);
  await Promise.all([...answers, shared].map(a => a.settle()));
  for (const key of [app1, core1, cfg1]) assert.ok(!w.cached().includes(key), `nothing is stored under ${key}`);
  await assertCacheIsHonest(w);
  // The worker stored the current release whole, then told that page which shell it holds. It moved no one:
  // whether the page reloads is the page's decision (noteStaleShell, api.js).
  const STALE = { type: "steer-shell-stale", shell: shellName(R2) };
  assert.equal(await w.cachedText("/"), shellHtml(R2));
  assert.deepEqual(w.navigated, []);
  assert.deepEqual(w.toldPages, [["page-1", STALE], ["page-1", STALE], ["page-1", STALE]], "once per refused file, to the page that asked");
  assert.deepEqual(w.posted, []);
  // A page that does reload opens release 2 from the device, coherent, and is told nothing more.
  w.net.length = 0;
  const reopened = await w.get("/?page=page-1", { mode: "navigate" });
  assert.equal(await reopened.res.text(), shellHtml(R2));
  for (const [route, body] of Object.entries(R2)) assert.equal(await (await w.get(keyOf(route, body), { client: "page-1b" })).res.text(), body);
  await reopened.settle();
  assert.deepEqual(w.net, ["/"]);
  assert.equal(w.toldPages.length, 3);
  // Another stale page is told the same; the worker keeps no count and bounds nothing (the page does).
  await w.load(app1, { client: "page-2" });
  assert.deepEqual(w.toldPages.at(-1), ["page-2", STALE]);
  assert.deepEqual(w.navigated, []);
  assert.doesNotMatch(read("static/sw.js").slice(read("static/sw.js").indexOf("function respondFromShell"), read("static/sw.js").indexOf("async function storedShellRev")), /\.navigate\(/);
  const told = [];
  await w.message({ type: "STEER_WARM_SHELL" }, told);
  assert.deepEqual(told, [{ shell: shellName(R2) }]);

  // 2. No whole shell to land on (a release-2 file is failing): the stale file is still refused, and the
  //    page is left where it is rather than reloaded into another mixed load.
  const broken = makeWorker({ routes: serveRelease(R2, { [keyOf("/shared/steer_core.js", BODIES.core2)]: { status: 500, body: "boom" } }) });
  assert.equal((await broken.load(app1)).status, 409);
  assert.ok(!broken.cached().includes("/"));
  assert.deepEqual([broken.navigated, broken.toldPages], [[], []], "no whole shell to offer: the page is told nothing");
  await assertCacheIsHonest(broken);
  // An answer that is not a 200 was never a body to run: it passes through as it is.
  assert.equal((await broken.load(keyOf("/shared/steer_core.js", BODIES.core2))).status, 500);

  // 3. The background check racing the same deploy: it fetched release-1 HTML, the files are release 2.
  const racing = makeWorker({ routes: { ...serveRelease(R2), "/": shellHtml(R1) } });
  await racing.seed({ "/static/css/components.css": BODIES.css, "/config.js": BODIES.cfg1 });
  const before = racing.cached();
  const toldRacing = [];
  await racing.message({ type: "STEER_WARM_SHELL" }, toldRacing);
  assert.deepEqual(racing.cached(), before, "nothing new is stored and the shell is not replaced");
  assert.ok(!racing.cached().includes(app1));
  assert.deepEqual(toldRacing, [{ shell: "" }], "a check that did not finish names no shell, however one is held");
  await assertCacheIsHonest(racing);
  // The server's HTML catches up: the next check publishes release 2 whole.
  racing.server.routes["/"] = shellHtml(R2);
  await racing.message({ type: "STEER_WARM_SHELL" });
  assert.equal(await racing.cachedText("/"), shellHtml(R2));
  await assertCacheIsHonest(racing);
});

test("a stamped file is served only as the whole body its stamp names: a partial or unreadable success is refused", async () => {
  const app2 = keyOf("/static/js/app.js", BODIES.app2);
  const refusedAs = async (name, answer) => {
    const w = makeWorker({ routes: { ...serveRelease(R2), [app2]: answer } });
    const got = await w.get(app2);
    assert.equal(got.res.status, 409, name);
    assert.equal(await got.res.text(), "", name + ": no body to run");
    await got.settle();
    assert.ok(!w.cached().includes(app2) || (await w.cachedText(app2)) === BODIES.app2, name + ": never stored as it came");
    await assertCacheIsHonest(w);
    return w;
  };
  // A 206 is a success to the browser. Part of the right file, or even all of it, is not a verified whole file.
  await refusedAs("a 206 with part of the body", { status: 206, body: BODIES.app2.slice(0, 5) });
  await refusedAs("a 206 with the whole body", { status: 206, body: BODIES.app2 });
  await refusedAs("a 200 cut short", { status: 200, body: BODIES.app2.slice(0, -1) });
  await refusedAs("another 2xx", { status: 203, body: BODIES.app2 });
  // A body the worker cannot read (an opaque answer after a cross-site redirect) would still run in a page.
  const opaque = { ok: false, status: 0, type: "opaque", clone() { return this; }, async arrayBuffer() { return new ArrayBuffer(0); } };
  await refusedAs("an opaque answer", { response: opaque });
  // Errors the page can read carry nothing to run, and pass as they are; the whole body is served and kept.
  const w = makeWorker({ routes: { ...serveRelease(R2), [app2]: { status: 503, body: "busy" } } });
  assert.equal((await w.load(app2)).status, 503);
  w.server.routes[app2] = BODIES.app2;
  assert.deepEqual(await w.load(app2), { status: 200, text: BODIES.app2 });
  assert.ok(w.cached().includes(app2));
});

test("mid-rollout: a check already running when the deploy lands is followed by one that publishes the new release", async () => {
  // The open and the check it starts both read release-1 HTML; every file request after that is release 2.
  let htmlReads = 0;
  const w = makeWorker({ routes: { ...serveRelease(R2), "/": () => (++htmlReads <= 2 ? shellHtml(R1) : shellHtml(R2)) } });
  const app1 = keyOf("/static/js/app.js", BODIES.app1);
  const nav = await w.get("/", { mode: "navigate" });
  assert.equal(await nav.res.text(), shellHtml(R1));
  const script = await w.get(app1); // the page's own request, while the first check is still running
  assert.equal(script.res.status, 409, "the page is not handed the release-2 file");
  assert.equal(await script.res.text(), "");
  await Promise.all([nav.settle(), script.settle()]);
  assert.ok(!w.cached().includes(app1));
  assert.equal(await w.cachedText("/"), shellHtml(R2), "the follow-up check published release 2 whole");
  await assertCacheIsHonest(w);
  assert.deepEqual(w.toldPages, [["page-1", { type: "steer-shell-stale", shell: shellName(R2) }]], "and only then is the page told");
  assert.deepEqual(w.navigated, []);
  assert.ok(htmlReads >= 3);
});

test("a lapsed sign-in seen by the background check drops every cache and tells the page", async () => {
  const w = makeWorker({ routes: { "/": { status: 401, body: "login" } } });
  await w.seed(R1);
  const nav = await w.get("/", { mode: "navigate" });
  assert.equal(await nav.res.text(), shellHtml(R1));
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

test("config-only 401: the worker's own boot-config request is a lapsed sign-in like any other", async () => {
  // The shell and every static file still answer 200; only /config.js says the sign-in has lapsed.
  const cfg2 = keyOf("/config.js", BODIES.cfg2);
  const w = makeWorker({ routes: serveRelease(R2, { [cfg2]: { status: 401, body: "{\"error\":\"unauthorized\"}" } }) });
  await w.seed(R1);
  await w.load("/", { mode: "navigate" });
  assert.deepEqual(w.cached(), [], "every cache is dropped, the held shell included");
  assert.deepEqual(w.posted, [{ type: "steer-auth-revoked" }], "open pages are told to blank");

  // The same on a first install, and for a static file the worker fetches itself.
  for (const refused of [keyOf("/config.js", BODIES.cfg1), keyOf("/static/js/app.js", BODIES.app1)]) {
    const fresh = makeWorker({ routes: serveRelease(R1, { [refused]: { status: 401, body: "no" } }) });
    await fresh.message({ type: "STEER_WARM_SHELL" });
    assert.deepEqual(fresh.cached(), [], refused);
    assert.deepEqual(fresh.posted, [{ type: "steer-auth-revoked" }], refused);
  }

  // A page's own stamped request that comes back 401 purges too, and is never stored.
  const page = makeWorker({ routes: serveRelease(R1, { [cfg2]: { status: 401, body: "no" } }) });
  await page.seed(R1);
  assert.equal((await page.load(cfg2)).status, 401);
  assert.deepEqual(page.cached(), []);
  assert.deepEqual(page.posted, [{ type: "steer-auth-revoked" }]);
});

test("a page the worker did not serve can ask for the shell to be stored", async () => {
  const w = makeWorker({ routes: serveRelease(R1) });
  await w.message({ type: "STEER_WARM_SHELL" });
  assert.equal(await w.cachedText("/"), shellHtml(R1));
  for (const key of keysOf(R1)) assert.ok(w.cached().includes(key));
  assert.deepEqual(w.posted, [], "a first install is not an update");
  await assertCacheIsHonest(w);
});

test("a page about to reload is told which shell the worker's check stored whole, or none", async () => {
  const w = makeWorker({ routes: serveRelease(R2) });
  await w.seed(R1);
  const told = [];
  await w.message({ type: "STEER_WARM_SHELL" }, told);
  assert.equal(await w.cachedText("/"), shellHtml(R2), "the new shell is stored whole before the answer");
  assert.deepEqual(told, [{ shell: shellName(R2) }]);
  await assertCacheIsHonest(w);

  // A release that cannot be stored whole: the worker still holds the old shell, and does not call it current.
  const broken = makeWorker({ routes: serveRelease(R2, { [keyOf("/static/js/app.js", BODIES.app2)]: { status: 500, body: "boom" } }) });
  await broken.seed(R1);
  const toldBroken = [];
  await broken.message({ type: "STEER_WARM_SHELL" }, toldBroken);
  assert.equal(await broken.cachedText("/"), shellHtml(R1));
  assert.deepEqual(toldBroken, [{ shell: "" }]);
  // The same when the server could not be reached at all.
  const away = makeWorker({ routes: { "/": new TypeError("Failed to fetch") } });
  await away.seed(R1);
  const toldAway = [];
  await away.message({ type: "STEER_WARM_SHELL" }, toldAway);
  assert.deepEqual(toldAway, [{ shell: "" }]);
  // Nothing new on the server: the check finished, and the shell held is the current one.
  const same = makeWorker({ routes: serveRelease(R1) });
  await same.seed(R1);
  const toldSame = [];
  await same.message({ type: "STEER_WARM_SHELL" }, toldSame);
  assert.deepEqual(toldSame, [{ shell: shellName(R1) }]);

  // Nothing held and nothing to fetch: no shell to reload onto.
  const empty = makeWorker({ routes: { "/": new TypeError("Failed to fetch") } });
  const toldEmpty = [];
  await empty.message({ type: "STEER_WARM_SHELL" }, toldEmpty);
  assert.deepEqual(toldEmpty, [{ shell: "" }]);

  // A lapsed sign-in found by that check: every cache is dropped and there is no shell to name.
  const lapsed = makeWorker({ routes: { "/": { status: 401, body: "login" } } });
  await lapsed.seed(R1);
  const toldLapsed = [];
  await lapsed.message({ type: "STEER_WARM_SHELL" }, toldLapsed);
  assert.deepEqual(toldLapsed, [{ shell: "" }]);
  assert.deepEqual(lapsed.posted, [{ type: "steer-auth-revoked" }]);
});

test("/api is never answered from or written to the shell cache", async () => {
  const w = makeWorker({ routes: { "/api/state": "{\"items\":[]}" } });
  await w.get("/api/state");
  await w.get("/api/state");
  assert.deepEqual(w.net, ["/api/state", "/api/state"]);
  assert.deepEqual(w.cached(), []);
});

/* ---------- theme_boot.js ---------- */

function bootTheme({ hint = null, search = "", onLine = true, failing = false, epoch = null } = {}) {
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
    localStorage: { getItem: key => (key === "steer_boot_v1" ? hint : key === "steer_auth_epoch" ? epoch : null), setItem() {}, removeItem() {} },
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
  assert.deepEqual(stored.asked, ["/api/state?feed=0"], "the deck first, without the reading feed");
  // The request is bound, at dispatch, to the auth epoch every tab shares.
  assert.ok(stored.early && typeof stored.early.res.then === "function");
  assert.equal(stored.early.epoch, "");
  assert.equal(bootTheme({ hint: "43,1", epoch: "1765400000000.k3x9aa" }).early.epoch, "1765400000000.k3x9aa");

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
  await assert.rejects(bootTheme({ failing: true }).early.res, /Failed to fetch/);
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

function loadApi({ early = null, offline = false, session = new Map() } = {}) {
  const els = { headerRefresh: makeEl(), deck: makeEl(), filters: makeEl(), composer: makeEl(), modeBanner: makeEl() };
  els.filters.offsetHeight = 43;
  els.composer.classes.add("has-text");
  const root = makeEl();
  root.attrs.set("data-boot", "tags");
  const timers = [];
  const store = new Map();
  const fetched = [];
  const replaced = [];
  const swListeners = [];
  let reloads = 0;
  let now = 120;
  const ctx = {
    Date, Promise, Object, String, Math, Number, Boolean, Array, Set, JSON,
    setTimeout: (fn, ms) => { timers.push({ fn, ms, live: true }); return timers.length; },
    clearTimeout: id => { if (timers[id - 1]) timers[id - 1].live = false; },
    performance: { now: () => now },
    document: { hidden: false, documentElement: root, getElementById: id => els[id] || null },
    localStorage: { getItem: k => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k) },
    sessionStorage: { getItem: k => (session.has(k) ? session.get(k) : null), setItem: (k, v) => session.set(k, String(v)), removeItem: k => session.delete(k) },
    location: { replace: url => replaced.push(url), reload: () => { reloads += 1; } },
    fetch: async url => { fetched.push(url); return ctx.__next(); },
    toast() {},
    // What the service worker posts to this page reaches the listeners the page registered.
    navigator: { serviceWorker: { controller: null, addEventListener: (type, fn) => { if (type === "message") swListeners.push(fn); } } },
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
    let reveals = 0, purges = 0, steerOpenConfirmed = false, viewEpoch = 0;
    function confirmOpen() { steerOpenConfirmed = true; }
    async function readStoredDeck() { return null; } async function drainOfflineOutbox() {}
    function isFetchNetworkError() { return false; } function isPendingAction(row) { return row.status === "queued"; }
    function syncReadOnly() {} const dumpInSession = () => true, offlineAuthGeneration = 0;
    function hideLiveBanner() {} function reportPresence() {}
    async function consumePendingNotificationNav() { return ""; }
    function ingestReleaseUpdate() {} function ingestBalanceDeck() {} function renderFilters() {} function renderDeck() {}
    async function handlePendingInApp() { return []; }
    function steerBootReveal() { reveals += 1; }
    function isDeviceOffline() { return false; }
    function getOfflineAuthGeneration() { return 0; }
    async function saveOfflineSnapshot() { return true; }
    async function loadOfflineSnapshot() { return null; }
    async function purgeOfflineDataOnAuthFailure() { purges += 1; }
  `, ctx);
  vm.runInContext(read("static/js/link.js"), ctx, { filename: "link.js" });
  vm.runInContext(read("static/js/api.js"), ctx, { filename: "api.js" });
  if (early) vm.runInContext("steerBootState = __early", Object.assign(ctx, { __early: early }));
  const runTimers = () => { for (const t of timers) if (t.live) { t.live = false; t.fn(); } };
  const val = expr => vm.runInContext(expr, ctx);
  const workerSays = data => { for (const fn of swListeners) fn({ data }); };
  return { ctx, els, root, timers, runTimers, store, fetched, replaced, val, workerSays, reloads: () => reloads, setNow: v => { now = v; } };
}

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

test("the one shell reload (D455) asks a controlling worker to store the new shell first", async () => {
  const MINE = "aaaa0000aaaa0000", NEXT = "bbbb1111bbbb1111", OTHER = "cccc2222cccc2222";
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
  const marks = p => [p.val('sessionStorage.getItem("steer_shell_tried_from")'), p.val('sessionStorage.getItem("steer_shell_auto")')];

  const plain = page({ worker: false });
  plain.ctx.noteServerShell(NEXT);
  assert.equal(plain.reloads(), 1, "no worker in front of the page: the reload is D455's own");
  assert.deepEqual(marks(plain), [MINE, NEXT]);

  const a = page();
  a.ctx.noteServerShell(NEXT);
  assert.equal(a.reloads(), 0, "a reload now would land on the worker's stored copy of this same shell");
  assert.deepEqual(a.asked.map(x => x.type), ["STEER_WARM_SHELL"]);
  assert.deepEqual(marks(a), [null, null], "nothing is spent while the worker works");
  a.asked[0].port.reply({ shell: NEXT });
  await settle();
  assert.equal(a.reloads(), 1);
  assert.deepEqual(marks(a), [MINE, NEXT], "the attempt is the loaded shell's one, spent on the advertised shell");
  a.val("shellReturnQuiet = true");
  a.ctx.noteServerShell(NEXT);
  assert.deepEqual([a.reloads(), a.asked.length], [1, 1], "one attempt per loaded shell: the worker is not asked again");

  const holds = {
    "the worker's check did not finish": p => p.asked[0].port.reply({ shell: "" }),
    "the worker stored a shell, but not the advertised one": p => p.asked[0].port.reply({ shell: OTHER }),
    "the worker names the shell this page already runs": p => p.asked[0].port.reply({ shell: MINE }),
    "the page was touched while the worker worked": p => { p.val("shellReturnQuiet = false"); p.asked[0].port.reply({ shell: NEXT }); },
    "the page is no longer at rest": p => { p.val("steerAtRest = () => false"); p.asked[0].port.reply({ shell: NEXT }); },
    "the sign-in was revoked while the worker worked": p => { p.val("steerSignedOut = true"); p.asked[0].port.reply({ shell: NEXT }); },
  };
  for (const [name, answer] of Object.entries(holds)) {
    const p = page();
    p.ctx.noteServerShell(NEXT);
    answer(p);
    await settle();
    assert.equal(p.reloads(), 0, name);
    assert.deepEqual(marks(p), [null, null], name + ": the attempt is not spent");
    assert.equal(p.val("shellReturnQuiet"), false, name + ": and this return's decision is over");
  }

  // An open is a return to the app: the first live answer of a page opened from the worker's store decides.
  assert.equal(loadApi().val("shellReturnQuiet"), true);
  assert.ok(!/applyStoredShellIfIdle|steer-shell-updated|steer_shell_swap_at|shellWorkerTold/.test(read("static/js/api.js") + read("static/sw.js")), "no second reload path");
});

test("an automatic reload is not a return: opens that keep disagreeing with the server buy one reload, not a chain", async () => {
  const A = "aaaa0000aaaa0000", B = "bbbb1111bbbb1111";
  // One tab: every reload is a fresh page (new script state) over the same sessionStorage. No worker, no touch.
  const tab = new Map();
  let reloads = 0;
  const open = (loaded, { worker = null } = {}) => {
    const p = loadApi({ session: tab });
    p.root.attrs.set("data-shell", loaded);
    p.val("steerAtRest = () => true");
    if (worker !== null) {
      p.ctx.MessageChannel = class { constructor() { this.port1 = {}; this.port2 = { reply: data => this.port1.onmessage({ data }) }; } };
      p.ctx.navigator = { serviceWorker: { controller: { postMessage: (msg, ports) => ports[0].reply({ shell: worker }) } } };
    }
    return p;
  };
  // The first live answer of an open: the server advertises `advertised`. True when the page reloaded.
  const answer = (p, advertised) => { const was = p.reloads(); p.ctx.noteServerShell(advertised); reloads += p.reloads() - was; return p.reloads() > was; };

  // Loaded and advertised keep swapping (a cache or a front that flips between two releases).
  assert.equal(answer(open(A), B), true, "the first open may reload once");
  assert.equal(tab.get("steer_shell_auto"), B, "the attempt is remembered across the reload, by the shell it asked for");
  let last;
  for (const [loaded, advertised] of [[B, A], [A, B], [B, A]]) {
    last = open(loaded);
    assert.equal(answer(last, advertised), false, `the open that loaded ${loaded} is itself that reload: no second one`);
    last.val("shellReturnQuiet = true"); // later polls of the same page decide nothing either
    assert.equal(answer(last, advertised), false);
  }
  assert.equal(reloads, 1, "four opens, one automatic reload");

  // Only a real return to the app re-arms, and for one reload again.
  await last.ctx.handleForegroundResume();
  assert.equal(tab.has("steer_shell_auto"), false);
  assert.equal(answer(last, A), true, "a genuine return buys the next attempt");
  assert.equal(answer(open(A), B), false, "which the page it loads cannot spend again");
  assert.equal(reloads, 2);

  // Worker-controlled pages: the attempt is spent only on a shell the worker's check stored whole.
  tab.clear();
  const held = open(A, { worker: "" });
  assert.equal(answer(held, B), false);
  await new Promise(r => setImmediate(r));
  assert.deepEqual([held.reloads(), tab.size], [0, 0], "an unfinished warm spends nothing");
  const warm = open(A, { worker: B });
  warm.ctx.noteServerShell(B);
  await new Promise(r => setImmediate(r));
  assert.equal(warm.reloads(), 1);
  assert.equal(tab.get("steer_shell_auto"), B);
  const next = open(A, { worker: B }); // the reload still landed on A (the worker lost its store, say)
  next.ctx.noteServerShell(B);
  await new Promise(r => setImmediate(r));
  assert.equal(next.reloads(), 0, "the page it loads does not reload again");
});

test("a stale-file notice from the worker reloads the page only if the page says so: at rest, and inside the one automatic reload", async () => {
  const R1 = "aaaa0000aaaa0000", R2 = "bbbb1111bbbb1111", R3 = "cccc2222cccc2222";
  const tab = new Map(); // one tab: every document shares its sessionStorage
  const open = (loaded, { atRest = true } = {}) => {
    const p = loadApi({ session: tab });
    p.root.attrs.set("data-shell", loaded);
    p.val(`steerAtRest = () => ${atRest}`);
    return p;
  };
  const stale = shell => ({ type: "steer-shell-stale", shell });

  // A warm is pending in the worker while the person opens a draft: when the notice lands the page is busy.
  const busy = open(R1);
  busy.val("steerAtRest = () => false"); // the draft opened before the worker finished
  busy.workerSays(stale(R2));
  assert.deepEqual([busy.reloads(), tab.size], [0, 0], "no reload under a hand, and the allowance is not spent");
  busy.val("steerAtRest = () => true");
  busy.workerSays({ type: "focus-card", code: "AB1" });
  busy.workerSays(stale("not a shell name"));
  busy.workerSays(stale(""));
  assert.equal(busy.reloads(), 0, "only a notice that names a whole shell counts");
  const out = open(R1);
  out.val("steerSignedOut = true");
  out.workerSays(stale(R2));
  assert.equal(out.reloads(), 0, "a signed-out page is leaving for sign-in, not reloading");

  // At rest: one reload, remembered across it by the shell it asked for.
  const first = open(R1);
  first.workerSays(stale(R2));
  first.workerSays(stale(R2)); // one notice per refused file
  first.workerSays(stale(R2));
  assert.equal(first.reloads(), 1, "three refused files, one reload");
  assert.equal(tab.get("steer_shell_auto"), R2);
  // The replacement document meets a second mismatch (another deploy landed while it loaded): no loop.
  const second = open(R2);
  second.workerSays(stale(R3));
  assert.equal(second.reloads(), 0, "the document that reload produced does not reload again");
  // Nor through the other path: the same allowance covers the D455 reload.
  second.ctx.noteServerShell(R3);
  assert.equal(second.reloads(), 0);
  // And a replacement that lands on the very same shell (a worker that lost its store) stays put too.
  const same = open(R1);
  same.workerSays(stale(R2));
  assert.equal(same.reloads(), 0);
  // Only a real return to the app buys the next one: the notice was kept, and the return acts on it.
  await second.ctx.handleForegroundResume();
  assert.equal(second.reloads(), 1);
  assert.equal(tab.get("steer_shell_auto"), R3);
  second.workerSays(stale(R3));
  assert.equal(second.reloads(), 1);
  // The page that was busy when its notice came: still busy on its return, it stays; at rest on a later one, it reloads.
  tab.clear();
  busy.val("steerAtRest = () => false");
  busy.workerSays(stale(R2));
  await busy.ctx.handleForegroundResume();
  assert.equal(busy.reloads(), 0);
  busy.val("steerAtRest = () => true");
  assert.equal(busy.reloads(), 0, "nothing happens between returns");
  await busy.ctx.handleForegroundResume();
  assert.equal(busy.reloads(), 1);
  // A page that was never told its files were refused has nothing to act on.
  tab.clear();
  const calm = open(R1);
  await calm.ctx.handleForegroundResume();
  assert.equal(calm.reloads(), 0);

  // The allowance is one for both paths: a page that spent it on the D455 reload ignores a stale notice.
  tab.clear();
  const d455 = open(R1);
  d455.ctx.noteServerShell(R2);
  assert.equal(d455.reloads(), 1);
  const after = open(R2);
  after.workerSays(stale(R3));
  assert.equal(after.reloads(), 0);
  // A page that cannot keep the mark (storage refused) does not reload at all.
  const sealed = loadApi({ session: { has: () => false, get: () => null, set() { throw new Error("denied"); }, delete() {} } });
  sealed.root.attrs.set("data-shell", R1);
  sealed.val("steerAtRest = () => true");
  sealed.workerSays(stale(R2));
  assert.equal(sealed.reloads(), 0);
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

test("state polls send both revisions and keep full offline and live sections through edits", async () => {
  const { ctx, val } = loadApi();
  const calls = [], saved = [];
  vm.runInContext("let familyNotes = [], balanceDeckTotal = 0;" +
    read("static/js/app.js").split("function visibleFamilyNotes")[0], ctx);
  ctx.ingestQueueZeroMix = (_, items) => { ctx.feed = items; };
  ctx.saveOfflineSnapshot = async data => { saved.push(data); };
  let payload;
  ctx.fetch = async (url, { headers }) => {
    calls.push({ url, headers });
    return { ok: true, headers: { get: () => "0123456789abcdef" }, json: async () => ({ items: [], ...payload }) };
  };
  for (const label of ["first", "edited"]) {
    const deck = { rev: stampOf(label), total: 1, cards: [{ id: "note", text: label }] };
    const feed = [{ id: "story", title: label }];
    const rev = stampOf("feed-" + label);
    payload = { balance_deck: deck, feed_items: feed, feed_rev: rev };
    await ctx.loadState();
    payload = { balance_deck: { rev: deck.rev, unchanged: true }, feed_items: { rev, unchanged: true }, feed_rev: rev };
    await ctx.loadState();
    assert.equal(calls.at(-1).headers["X-Steer-Deck-Rev"], deck.rev);
    assert.equal(calls.at(-1).url, "/api/state?feed_rev=" + rev);
    assert.equal(saved.at(-1).balance_deck, deck);
    assert.equal(saved.at(-1).feed_items, feed);
    assert.equal(val("balanceDeckTotal"), 1);
    assert.equal(val("familyNotes[0].text"), label);
    assert.equal(ctx.feed[0].title, label);
  }
});

test("a picture gets three seconds of network, then this device's copy; a revised one is kept for next time", async () => {
  const URL_ = "/media/7/0?v=preview";
  const w = makeWorker({ routes: { [URL_]: "first" }, mediaClock: 0.01 });
  assert.equal((await w.load(URL_)).text, "first");
  // The card was revised under the same address and the link is quick: the new picture shows, never the old copy.
  w.server.routes[URL_] = "second";
  assert.equal((await w.load(URL_)).text, "second");

  // Now the network hangs: the held copy shows, and the late answer replaces it for the next look.
  let arrive;
  w.server.routes[URL_] = () => ({ response: new Promise(r => { arrive = () => r(new Response("third")); }) });
  const slow = await w.get(URL_);
  assert.equal(await slow.res.text(), "second");
  arrive();
  await slow.settle();
  w.server.routes[URL_] = () => new TypeError("Failed to fetch");
  assert.equal((await w.load(URL_)).text, "third", "and a dead link shows it at once");

  // Nothing held: only the network can answer, however long it takes; and a dead link stays an error.
  w.server.routes["/media/8/0"] = () => ({ response: new Promise(r => setTimeout(r, 90, new Response("late"))) });
  assert.equal((await w.load("/media/8/0")).text, "late");
  w.server.routes["/media/9/0"] = () => new TypeError("Failed to fetch");
  await assert.rejects(w.get("/media/9/0"), /Failed to fetch/);

  // A refused sign-in still drops every copy, also when it is heard after the held one was shown.
  w.server.routes[URL_] = () => ({ response: new Promise(r => { arrive = () => r(new Response("", { status: 401 })); }) });
  const last = await w.get(URL_);
  assert.equal(await last.res.text(), "third");
  arrive();
  await last.settle();
  assert.deepEqual([...w.stores.keys()], []);
  assert.deepEqual(w.posted, [{ type: "steer-auth-revoked" }]);
});
