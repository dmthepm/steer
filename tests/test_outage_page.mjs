// Tapping an outage alert opens the outage page saved by the signed-in app, and Steer's own offline view otherwise.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const read = p => fs.readFileSync(new URL(`../${p}`, import.meta.url), "utf8");
const PAGE = `https://alerts.example.workers.dev/s/${"k".repeat(43)}`;

function memoryCaches() {
  const store = new Map();
  const cache = {
    match: async k => store.get(k)?.clone(),
    put: async (k, r) => { store.set(k, r); },
    delete: async k => store.delete(k),
  };
  return { store, open: async () => cache, keys: async () => [], match: async k => store.get(k)?.clone() };
}

// openWindow() as the standard has it: a client for Steer's own pages, null for any other site's, opened or not.
function worker({ saved, fails = "" } = {}) {
  const caches = memoryCaches();
  if (saved !== undefined) caches.store.set("/__outage_page__", new Response(saved));
  const handlers = {}, opened = [];
  const openWindow = async url => {
    opened.push(url);
    if (fails && url !== "/") { if (fails === "null") return null; throw new Error("blocked"); }
    return new URL(url, "https://steer.example").origin === "https://steer.example" ? {} : null;
  };
  const self = {
    location: new URL("https://steer.example/"), caches,
    addEventListener: (type, fn) => { handlers[type] = fn; },
    clients: { matchAll: async () => [], openWindow }, registration: {},
  };
  vm.runInNewContext(read("static/sw.js"), { self, caches, URL, Response, Request, console, fetch: async () => { throw new TypeError("offline"); }, setTimeout, clearTimeout, crypto });
  return {
    opened, caches,
    async tap(tag, url = "/") {
      let done;
      handlers.notificationclick({ notification: { tag, data: { url }, close() {} }, waitUntil: p => { done = p; } });
      await done;
      return opened;
    },
    async visit(path, mode = "navigate") {
      let answer;
      handlers.fetch({ request: { method: "GET", mode, url: `https://steer.example${path}`, headers: new Headers() }, respondWith: p => { answer = p; }, waitUntil() {} });
      return answer;
    },
    purge() {
      let done;
      handlers.message({ data: { type: "STEER_CLEAR_OFFLINE_CACHES" }, waitUntil: p => { done = p; } });
      return done;
    },
    async signOut() {
      caches.keys = async () => ["steer-nav-v1"];
      caches.delete = async () => caches.store.clear();
      await this.purge();
    },
  };
}
const STEP = "/?outage=1";
const saved = JSON.stringify({ url: PAGE });

test("an outage alert opens Steer's own step, once, which moves on to the saved page without the network", async () => {
  const w = worker({ saved });
  assert.deepEqual(await w.tap("steer-watchdog-home-1a2b"), [STEP]);
  const res = await w.visit(STEP), html = await res.text();
  assert.equal(res.status, 200);
  assert.ok(html.includes(`content="1;url=${PAGE}"`) && html.includes(`<a href="${PAGE}">`) && html.includes('<a href="/">'));
  assert.equal(res.headers.get("Cache-Control"), "no-store");
  assert.match(res.headers.get("Content-Security-Policy"), /default-src 'none'/);
});

test("if nothing opened, null or an error, Steer opens instead", async () => {
  for (const fails of ["null", "error"]) assert.deepEqual(await worker({ saved, fails }).tap("steer-watchdog-home-1a2b"), [STEP, "/"], fails);
});

test("the address never comes from the alert, and a wrong saved one is refused", async () => {
  const key = "k".repeat(43);
  assert.deepEqual(await worker().tap("steer-watchdog-home-1a2b", `https://evil.example/s/${key}`), ["/"]);
  for (const url of [`http://a.example/s/${key}`, "https://a.example/other", PAGE + "?x=1", PAGE + "#x", `https://u:p@a.example/s/${key}`, `https://:p@a.example/s/${key}`, `https://a"onclick="x.example/s/${key}`, `https://a&quot;.example/s/${key}`, "javascript:alert(1)", 5]) {
    const w = worker({ saved: JSON.stringify({ url }) });
    assert.deepEqual(await w.tap("steer-watchdog-home-1a2b"), ["/"], String(url));
    assert.equal((await w.visit(STEP)).headers.get("Location"), "https://steer.example/", String(url));
  }
  assert.deepEqual(await worker({ saved: "not json" }).tap("steer-watchdog-home-1a2b"), ["/"]);
});

test("after signing out the step leads to Steer only", async () => {
  const w = worker({ saved });
  await w.signOut();
  assert.equal((await w.visit(STEP)).headers.get("Location"), "https://steer.example/");
});

test("signing out while the saved page is being read leads to Steer, at every step of the read", async () => {
  for (const step of ["open", "match", "json"]) {
    for (const act of ["visit", "tap"]) {
      const w = worker({ saved });
      let reached, go;
      const at = new Promise(done => { reached = done; }), held = new Promise(done => { go = done; });
      const hold = async (name, value) => { if (name === step) { reached(); await held; } return value; };
      const cache = await w.caches.open();
      w.caches.open = () => hold("open", {
        ...cache,
        match: async key => { const res = await cache.match(key); return hold("match", res && { json: async () => hold("json", await res.json()) }); },
      });
      const answer = act === "visit" ? w.visit(STEP) : w.tap("steer-watchdog-home-1a2b");
      await at;
      await w.signOut();
      go();
      if (act === "visit") assert.equal((await answer).headers.get("Location"), "https://steer.example/", step);
      else assert.deepEqual(await answer, ["/"], step);
    }
  }
});

test("a second sign-out that starts while the first is still wiping counts too", async () => {
  const w = worker({ saved });
  const wipes = [];
  w.caches.keys = async () => ["steer-nav-v1"];
  w.caches.delete = () => new Promise(done => wipes.push(done)); // the entry is still there until the end
  const end = () => w.purge();
  const first = end();
  const answer = w.visit(STEP), second = end();
  while (!wipes.length) await new Promise(setImmediate);
  wipes[0]();
  await first;
  assert.equal((await answer).headers.get("Location"), "https://steer.example/");
  while (wipes.length < 2) await new Promise(setImmediate);
  wipes[1]();
  await second;
});

test("a card's alert is untouched", async () => {
  assert.deepEqual(await worker({ saved: JSON.stringify({ url: PAGE }) }).tap("D12", "/?card=D12"), ["/?card=D12"]);
});

function link({ onLine = true, offline = true } = {}) {
  const caches = memoryCaches();
  const src = read("static/js/link.js");
  const el = tag => ({ tag, kids: [], appendChild(k) { this.kids.push(k); }, replaceChildren() { this.kids = []; }, setAttribute() {}, style: {} });
  const strip = el("div");
  const ctx = {
    caches, STEER_CONFIG: null, offlineAuthGeneration: 0, steerSignedOut: false, epoch: "a", steerAuthEpoch: () => ctx.epoch, NAV_CACHE: "steer-nav-v1", Response, navigator: { onLine }, setTimeout, clearTimeout, console,
    document: { getElementById: id => (id === "offlineStrip" ? strip : null), createElement: el, addEventListener() {} },
    offlineModeActive: offline, isDeviceOffline: () => !onLine, offlineOutboxCache: [], dumpInSession: () => true, isPendingAction: () => false,
    offlineDraining: false, offlineLastSyncedAt: 0, formatOfflineAge: () => "", steerReadOnlyLabel: () => "", window: { addEventListener() {} }, addEventListener() {},
  };
  vm.createContext(ctx);
  vm.runInContext(src, ctx);
  const find = n => (n.textContent === "What happened?" ? n : n.kids.map(find).find(Boolean));
  return { ctx, caches, link: () => { ctx.renderOfflineStrip(); return find(strip); } };
}

test("the app keeps the page for later and forgets it when it is withdrawn", async () => {
  const a = link({ offline: false });
  a.ctx.STEER_CONFIG = { app_name: "Steer" };
  a.link();
  assert.equal(a.caches.store.size, 0, "the config from before the sign-in changes nothing");
  a.ctx.STEER_CONFIG = { outage_page: PAGE };
  a.link();
  await new Promise(done => setTimeout(done, 10));
  assert.equal((await a.caches.store.get("/__outage_page__").clone().json()).url, PAGE);
  await a.ctx.saveOutagePage("https://evil.example/x");
  assert.equal(a.caches.store.has("/__outage_page__"), false);
});

test("a save still under way when the sign-in ends never lands", async () => {
  const ends = { "this tab": c => { c.offlineAuthGeneration += 1; }, "signed out": c => { c.steerSignedOut = true; }, "another tab": c => { c.epoch = "b"; } };
  for (const [how, end] of Object.entries(ends)) {
    const a = link(), open = a.caches.open;
    let go;
    a.caches.open = () => new Promise(done => { go = () => done(open()); });
    const saving = a.ctx.saveOutagePage(PAGE);
    end(a.ctx);
    a.caches.store.clear(); // the worker's purge
    go();
    await saving;
    assert.equal(a.caches.store.size, 0, how);
    a.caches.store.set("/__outage_page__", new Response(saved));
    const b = link(), openB = b.caches.open;
    b.caches.store.set("/__outage_page__", new Response(saved));
    b.caches.open = () => new Promise(done => { go = () => done(openB()); });
    const loading = b.ctx.loadOutagePage();
    end(b.ctx);
    go();
    await loading;
    assert.equal(b.link(), undefined, `${how}: a late read shows nothing`);
  }
});

test("signing out forgets the page here too, and signing in again saves it again", async () => {
  const a = link();
  a.ctx.STEER_CONFIG = { outage_page: PAGE };
  assert.ok(a.link());
  a.caches.store.clear(); // what the worker does on sign-out
  a.ctx.steerSignedOut = true;
  assert.equal(a.link(), undefined);
  assert.equal(a.caches.store.size, 0);
  a.ctx.steerSignedOut = false;
  assert.ok(a.link());
  await new Promise(done => setTimeout(done, 10));
  assert.equal(a.caches.store.size, 1);
});

test("while home does not answer, the offline strip links to the page, also after a cold open", async () => {
  const a = link();
  assert.equal(a.link(), undefined);
  a.caches.store.set("/__outage_page__", new Response(JSON.stringify({ url: PAGE })));
  await a.ctx.loadOutagePage();
  const node = a.link();
  assert.deepEqual([node.tag, node.href, node.rel], ["a", PAGE, "noopener noreferrer"]);
  const noSignal = link({ onLine: false });
  await noSignal.ctx.saveOutagePage(PAGE);
  assert.equal(noSignal.link(), undefined, "with no signal the page could not open either");
  const online = link({ offline: false });
  await online.ctx.saveOutagePage(PAGE);
  assert.equal(online.link(), undefined);
});
