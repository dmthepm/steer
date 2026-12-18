// /media/ is served no-store, so a card image tapped into the Lightbox used to download again from
// scratch behind a black screen. A session-only RAM cache now shares one download between the card,
// the Lightbox, Copy and Share; it is bounded, never revokes what is on screen, and is purged on sign-out.
// Closing the Lightbox always drops its src, and a cold image shows a loading cue.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(import.meta.dirname, "..");
const read = rel => fs.readFileSync(path.join(ROOT, rel), "utf8");
const ORIGIN = "http://127.0.0.1:8787";
const MiB = 1024 * 1024;

function makeEl(tag, id = "") {
  const listeners = new Map();
  const cls = new Set();
  return {
    tagName: tag, id, attrs: {}, children: [], parentNode: null, textContent: "", style: {}, hidden: false,
    complete: false, naturalWidth: 0, srcSets: 0, clientWidth: 390, clientHeight: 844,
    scrollTop: 0, scrollLeft: 0, scrollHeight: 0, scrollWidth: 0, detached: false, disabled: false,
    get isConnected() { return !this.detached && (!this.parentNode || this.parentNode.isConnected); },
    get parentElement() { return this.parentNode; },
    classList: {
      add: (...c) => c.forEach(x => cls.add(x)), remove: (...c) => c.forEach(x => cls.delete(x)),
      contains: c => cls.has(c), toggle: (c, on) => ((on ?? !cls.has(c)) ? cls.add(c) : cls.delete(c)),
    },
    setAttribute(k, v) { this.attrs[k] = String(v); if (k === "src") this.srcSets++; },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    set src(v) { this.setAttribute("src", v); },
    get src() { return this.attrs.src || ""; },
    addEventListener(type, fn) { (listeners.get(type) || listeners.set(type, []).get(type)).push(fn); },
    fire(type, ev = {}) { for (const fn of listeners.get(type) || []) fn({ stopPropagation() {}, ...ev }); },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    remove() {
      if (!this.parentNode) return;
      this.parentNode.children = this.parentNode.children.filter(c => c !== this);
      this.parentNode = null;
    },
    contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; },
    focus() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 390, height: 844 }),
  };
}

const flush = async () => { for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r)); };

function setup({ fetchable = true } = {}) {
  const els = new Map();
  const doc = makeEl("#document");
  doc.visibilityState = "visible";
  doc.createElement = tag => makeEl(tag);
  doc.getElementById = id => els.get(id) || els.set(id, makeEl("div", id)).get(id);
  doc.querySelector = () => null;
  const cardImgs = [];
  doc.querySelectorAll = sel => (sel === ".card-img" ? cardImgs : []);
  doc.body = makeEl("body");
  const win = makeEl("#window");
  win.innerHeight = 844;
  const live = new Set(), revoked = [];
  let blobSeq = 0;
  class FakeURL extends URL {}
  if (fetchable) {
    FakeURL.createObjectURL = () => { const u = `blob:${ORIGIN}/b${++blobSeq}`; live.add(u); return u; };
    FakeURL.revokeObjectURL = u => { revoked.push(u); live.delete(u); };
  } else {
    FakeURL.revokeObjectURL = () => {};
  }
  const fetches = [];
  const clipboardWrites = [];
  const shared = [];
  const store = {};
  const ctx = {
    document: doc, window: win, console, URL: FakeURL, location: { origin: ORIGIN },
    navigator: {
      clipboard: { write: async items => { clipboardWrites.push(await items[0].data["image/png"]); } },
      canShare: () => true, share: async ({ files }) => { shared.push(files[0]); },
    },
    ClipboardItem: class { constructor(data) { this.data = data; } },
    File: class { constructor(parts, name, o) { this.parts = parts; this.name = name; this.type = o.type; } },
    localStorage: { setItem: (k, v) => { store[k] = v; }, removeItem: k => { delete store[k]; }, getItem: k => store[k] ?? null },
    requestAnimationFrame: fn => fn(),
    setTimeout: () => 0, clearTimeout() {},
  };
  if (fetchable) {
    ctx.fetch = (href, opts) => new Promise((resolve, reject) => {
      fetches.push({
        href, opts, reject,
        reply(status, type = "image/png", size = 2.5 * MiB, beforeBody = null) {
          const blob = { type, size, tag: href };
          resolve({ ok: status >= 200 && status < 300, status, blob: async () => { beforeBody?.(); return blob; } });
          return blob;
        },
      });
    });
  }
  vm.createContext(ctx);
  // The real session state and onAuthRevoked from api.js, with its page-level helpers stubbed.
  const api = read("static/js/api.js");
  const revokeSrc = api.slice(api.indexOf("function onAuthRevoked()"), api.indexOf("function blankPrivateViews()"));
  vm.runInContext(`let steerSignedOut = false, steerSession = "s", pollSections = {};
    const STEER_SESSION_KEY = "k1", STEER_BOOT_HINT_KEY = "k2", STEER_AUTH_EPOCH_KEY = "k3";
    let offlineAuthGeneration = 0;
    function getOfflineAuthGeneration() { return offlineAuthGeneration; }
    let signInCount = 0;
    function blankPrivateViews() {}
    function leaveForSignIn() { signInCount++; }
    function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;"); }
    ${revokeSrc}`, ctx, { filename: "api.js#onAuthRevoked" });
  vm.runInContext(read("static/js/primitives.js"), ctx, { filename: "primitives.js" });
  const stage = doc.getElementById("lightboxStage");
  const lbImg = doc.getElementById("lightboxImg");
  stage.appendChild(lbImg);
  vm.runInContext(read("static/js/lightbox.js"), ctx, { filename: "lightbox.js" });
  const detail = read("static/js/detail.js");
  vm.runInContext(detail.slice(detail.indexOf("function _ensureDetailImagesPainted("), detail.indexOf("\n}\n", detail.indexOf("function _ensureDetailImagesPainted(")) + 3),
    ctx, { filename: "detail.js#paint" });
  const run = src => vm.runInContext(src, ctx);
  const page = makeEl("section");
  page.querySelectorAll = () => cardImgs;
  // A card image as detail.js renders it: the template's src attribute, parsed onto a real element.
  const addCard = (url, svg = false) => {
    const attr = ctx.cardMediaSrcAttr(url, svg);
    const [, name, value] = attr.match(/^([a-z-]+)="([^"]*)"$/);
    const slide = makeEl("div");
    slide.setAttribute("data-img", "loading");
    const img = makeEl("img");
    img.classList.add("card-img");
    img.attrs[name] = value.replace(/&amp;/g, "&");
    slide.appendChild(img);
    cardImgs.push(img);
    return { img, slide, attr };
  };
  const open = (urls, idx = 0) => { ctx.openLightboxUrls(urls, idx); };
  return { ctx, doc, run, fetches, live, revoked, lbImg, stage, page, addCard, open, cardImgs, clipboardWrites, shared,
    minted: () => blobSeq };
}

const PNG = "/media/7/0";
const href = rel => `${ORIGIN}${rel}`;

test("a card image downloads once; tapping it opens the cached blob at once; Copy and Share reuse its Blob", async () => {
  const h = setup();
  const card = h.addCard(PNG);
  assert.equal(card.attr, `data-media-src="${PNG}"`, "no direct <img> GET: the card waits for the shared download");
  h.ctx._ensureDetailImagesPainted(h.page);
  assert.equal(h.fetches.length, 1);
  assert.deepEqual([h.fetches[0].href, h.fetches[0].opts.redirect], [href(PNG), "error"]);
  const blob = h.fetches[0].reply(200);
  await flush();
  const objectUrl = card.img.getAttribute("src");
  assert.match(objectUrl, /^blob:/);
  assert.equal(card.img.getAttribute("data-media-src"), null);
  assert.equal(card.img._imgWatch?.src, objectUrl, "the card's loader watches the blob: URL (retry still works)");

  h.open([PNG]);
  assert.equal(h.lbImg.getAttribute("src"), objectUrl, "opens on the cached blob: URL with no network");
  assert.equal(h.fetches.length, 1);
  assert.equal(h.run("lightboxMediaUrl(lightboxUrls[0]).href"), href(PNG), "Copy/Share/nav still see /media/");

  await h.ctx.copyLightboxImage();
  assert.equal(h.clipboardWrites[0], blob, "Copy writes the cached PNG Blob");
  await h.ctx.shareLightboxImage();
  assert.equal(h.shared[0].parts[0], blob, "Share sends the cached Blob");
  assert.equal(h.fetches.length, 1, "zero extra downloads for Copy and Share");
});

test("concurrent card hydration and Lightbox open, or a double open, share one download", async () => {
  const h = setup();
  const card = h.addCard(PNG);
  h.ctx._ensureDetailImagesPainted(h.page);
  h.open([PNG]);
  assert.equal(h.stage.getAttribute("data-img"), "loading", "a cold open shows the loading cue");
  assert.equal(h.lbImg.getAttribute("src"), null, "no blank src-less stall: the image waits for the download");
  h.open([PNG]);
  assert.equal(h.fetches.length, 1, "one fetch for card + two opens");
  h.fetches[0].reply(200);
  await flush();
  const objectUrl = card.img.getAttribute("src");
  assert.match(objectUrl, /^blob:/);
  assert.equal(h.lbImg.getAttribute("src"), objectUrl, "the Lightbox shows the same object URL");
  assert.equal(h.live.size, 1);
});

test("SVG, data:, cross-origin, non-raster and >16 MiB images are never cached as blob: entries", async () => {
  const h = setup();
  assert.equal(h.addCard("/media/9/0.svg", true).attr, `src="/media/9/0.svg"`, "SVG keeps its direct src");
  assert.equal(h.ctx.cardMediaSrcAttr("data:image/png;base64,AAAA", false), `src="data:image/png;base64,AAAA"`);
  assert.equal(h.ctx.cardMediaSrcAttr("https://elsewhere.example/media/1", false), `src="https://elsewhere.example/media/1"`);
  assert.equal(await h.ctx.loadLightboxMedia("data:image/png;base64,AAAA"), null);
  assert.equal(await h.ctx.loadLightboxMedia("https://elsewhere.example/media/1"), null);
  assert.equal(h.fetches.length, 0, "no fetch for data: or cross-origin");

  const svg = h.ctx.loadLightboxMedia("/media/9/1");
  h.fetches[0].reply(200, "image/svg+xml", 1000);
  assert.equal(await svg, null, "an SVG served under a raster-looking name is not cached");
  const gif = h.ctx.loadLightboxMedia("/media/9/2");
  h.fetches[1].reply(200, "image/gif", 1000);
  assert.equal(await gif, null);
  const huge = h.ctx.loadLightboxMedia("/media/9/3");
  h.fetches[2].reply(200, "image/png", 16 * MiB + 1);
  assert.equal(await huge, null);
  assert.equal(h.live.size, 0, "no object URL was made for any of them");

  // The card falls back to its URL (and the loader's retries) when the blob may not be cached.
  const card = h.addCard("/media/9/4");
  h.ctx._ensureDetailImagesPainted(h.page);
  h.fetches[3].reply(200, "image/png", 17 * MiB);
  await flush();
  assert.equal(card.img.getAttribute("src"), "/media/9/4");
  assert.equal(card.img._imgWatch?.src, "/media/9/4");

  // The Lightbox keeps SVG on its own PNG conversion path, not this cache.
  h.run('svgMediaUrls.add("/media/9/5")');
  h.open(["/media/9/5"]);
  assert.equal(h.lbImg.getAttribute("src"), "/media/9/5", "the raw SVG shows first, as before");
});

test("the cache holds 12 entries and 24 MiB, evicting the oldest unpinned and never what is on screen", async () => {
  const h = setup();
  const load = async (n, size = MiB) => {
    const p = h.ctx.loadLightboxMedia(`/media/1/${n}`);
    h.fetches.at(-1).reply(200, "image/png", size);
    return p;
  };
  const first = await load(0);
  h.open(["/media/1/0"]);
  assert.equal(h.lbImg.getAttribute("src"), first.objectUrl, "the first entry is now on screen (pinned)");
  const second = await load(1);
  const shown = h.addCard("/media/1/1");
  assert.equal(shown.img.getAttribute("src"), second.objectUrl, "a card rendered from the cache pins its URL too");
  const rest = [];
  for (let n = 2; n < 13; n++) rest.push(await load(n));
  assert.ok(!h.revoked.includes(first.objectUrl), "the Lightbox's URL survives the entry cap");
  assert.ok(!h.revoked.includes(second.objectUrl), "the card's URL survives the entry cap");
  assert.deepEqual(h.revoked, [rest[0].objectUrl], "the oldest unpinned entry went");
  assert.equal(h.ctx.getCachedLightboxMediaUrl("/media/1/2"), null);

  // Bytes: 12 x 1 MiB + 14 MiB is 26 MiB. One eviction meets the entry cap (25 MiB); the byte cap takes one more.
  const big = await load(20, 14 * MiB);
  assert.ok(h.live.has(big.objectUrl), "the newest entry stays");
  assert.ok(h.live.has(first.objectUrl) && h.live.has(second.objectUrl));
  assert.deepEqual(h.revoked, [rest[0], rest[1], rest[2]].map(e => e.objectUrl));
  let total = 0;
  for (const n of [0, 1, 5, 6, 7, 8, 9, 10, 11, 12, 20]) total += h.ctx.getCachedLightboxMediaEntry(`/media/1/${n}`).bytes;
  assert.equal(total, 24 * MiB);

  // Once the Lightbox closes and the card leaves, those URLs are evictable again.
  h.ctx.closeLightbox();
  shown.img.detached = true;
  for (let n = 30; n < 43; n++) await load(n);
  assert.ok(h.revoked.includes(first.objectUrl) && h.revoked.includes(second.objectUrl));
});

test("the caps are hard: a fully pinned 12-entry cache refuses a 13th image, which loads its URL directly", async () => {
  const h = setup();
  for (let n = 0; n < 12; n++) {
    const p = h.ctx.loadLightboxMedia(`/media/2/${n}`);
    h.fetches.at(-1).reply(200, "image/png", MiB);
    await p;
    assert.match(h.addCard(`/media/2/${n}`).img.getAttribute("src"), /^blob:/, "each one is on screen (pinned)");
  }
  assert.equal(h.minted(), 12);
  const card = h.addCard("/media/2/12");
  h.ctx._ensureDetailImagesPainted(h.page);
  h.fetches.at(-1).reply(200, "image/png", MiB);
  await flush();
  assert.equal(h.minted(), 12, "no object URL for the 13th");
  assert.deepEqual(h.revoked, [], "nothing on screen was evicted");
  assert.equal(card.img.getAttribute("src"), "/media/2/12", "the 13th falls back to its URL");
  assert.equal(card.img._imgWatch?.src, "/media/2/12", "with the loader's retries");
  for (let n = 0; n < 12; n++) assert.ok(h.ctx.getCachedLightboxMediaUrl(`/media/2/${n}`), `entry ${n} kept`);
  assert.equal(h.ctx.getCachedLightboxMediaUrl("/media/2/12"), null);
});

test("the caps are hard: a second 16 MiB gallery image beside a pinned one is not cached; the total stays in 24 MiB", async () => {
  const h = setup();
  const a = h.addCard("/media/3/0");
  const b = h.addCard("/media/3/1");
  h.ctx._ensureDetailImagesPainted(h.page);
  assert.equal(h.fetches.length, 2);
  h.fetches[0].reply(200, "image/png", 16 * MiB);
  await flush();
  assert.match(a.img.getAttribute("src"), /^blob:/, "the first is cached and on screen");
  h.fetches[1].reply(200, "image/png", 16 * MiB);
  await flush();
  assert.equal(h.minted(), 1, "no object URL for the second: 32 MiB would pass the cap");
  assert.equal(b.img.getAttribute("src"), "/media/3/1", "the second falls back to its URL");
  assert.equal(h.ctx.getCachedLightboxMediaEntry("/media/3/0").bytes, 16 * MiB);
  assert.equal(h.ctx.getCachedLightboxMediaUrl("/media/3/1"), null);
  // Opening the second in the Lightbox also falls back to its URL, still with one object URL in total.
  h.open(["/media/3/0", "/media/3/1"], 1);
  h.fetches[2].reply(200, "image/png", 16 * MiB);
  await flush();
  assert.equal(h.lbImg.getAttribute("src"), "/media/3/1");
  assert.equal(h.minted(), 1);
  assert.deepEqual(h.revoked, []);
});

test("sign-out revokes every object URL (even on screen) and drops downloads still running", async () => {
  const h = setup();
  const card = h.addCard(PNG);
  h.ctx._ensureDetailImagesPainted(h.page);
  h.fetches[0].reply(200);
  await flush();
  const onScreen = card.img.getAttribute("src");
  h.open([PNG]);
  const late = h.ctx.loadLightboxMedia("/media/7/1");
  h.ctx.onAuthRevoked();
  assert.ok(h.revoked.includes(onScreen), "a pinned URL is revoked on sign-out");
  assert.equal(h.live.size, 0);
  assert.equal(h.ctx.getCachedLightboxMediaUrl(PNG), null);
  h.fetches[1].reply(200);
  await assert.rejects(late, e => e.signedOut === true);
  assert.equal(h.live.size, 0, "a download landing after sign-out makes no object URL");
  assert.equal(h.ctx.getCachedLightboxMediaUrl("/media/7/1"), null);
});

test("an auth-generation bump or a direct purge mid-download drops the bytes and leaves the card alone", async () => {
  for (const purge of ["offlineAuthGeneration++", "clearLightboxMediaCache()"]) {
    const h = setup();
    const card = h.addCard(PNG);
    h.ctx._ensureDetailImagesPainted(h.page);
    h.run(purge);
    h.fetches[0].reply(200);
    await flush();
    assert.equal(h.live.size, 0, `${purge}: no object URL`);
    assert.equal(card.img.getAttribute("src"), null, `${purge}: the card does not fall back to a network load`);
  }
});

test("a sign-out landing while the body downloads (headers already in) still drops the bytes", async () => {
  for (const purge of ["offlineAuthGeneration++", "onAuthRevoked()"]) {
    const h = setup();
    const p = h.ctx.loadLightboxMedia(PNG);
    h.fetches[0].reply(200, "image/png", MiB, () => h.run(purge));
    await assert.rejects(p, e => e.signedOut === true);
    assert.equal(h.live.size, 0, `${purge}: no object URL for bytes that arrived after it`);
    assert.equal(h.ctx.getCachedLightboxMediaUrl(PNG), null);
  }
});

test("a 401 from /media/ purges the cache and signs out", async () => {
  const h = setup();
  const kept = h.ctx.loadLightboxMedia("/media/7/9");
  h.fetches[0].reply(200);
  const entry = await kept;
  const card = h.addCard(PNG);
  h.ctx._ensureDetailImagesPainted(h.page);
  h.fetches[1].reply(401);
  await flush();
  assert.ok(h.revoked.includes(entry.objectUrl), "the cache was purged");
  assert.equal(h.run("steerSignedOut"), true, "onAuthRevoked ran");
  assert.equal(h.run("signInCount"), 1);
  assert.equal(card.img.getAttribute("src"), null, "no second /media/ request after the 401");
  assert.equal(await h.ctx.loadLightboxMedia("/media/7/2"), null, "nothing downloads while signed out");
  assert.equal(h.fetches.length, 2);
});

test("a failed download falls back to the URL so the quiet retries and Tap to retry still run", async () => {
  const h = setup();
  const card = h.addCard(PNG);
  h.ctx._ensureDetailImagesPainted(h.page);
  h.fetches[0].reply(503);
  await flush();
  assert.equal(card.img.getAttribute("src"), PNG);
  h.open(["/media/7/3"]);
  h.fetches[1].reject(new TypeError("network"));
  await flush();
  assert.equal(h.lbImg.getAttribute("src"), "/media/7/3");
  assert.equal(h.lbImg._imgWatch?.src, "/media/7/3", "the Lightbox loader watches the fallback URL");
});

test("close always drops src and bumps the epoch; a late download never touches the image; reopen loads afresh", async () => {
  for (const src of ["/media/7/4", `blob:${ORIGIN}/x`, "data:image/png;base64,AAAA"]) {
    const h = setup({ fetchable: false });
    h.open([src]);
    assert.equal(h.lbImg.getAttribute("src"), src);
    const epoch = h.run("lightboxImgEpoch");
    h.ctx.closeLightbox();
    assert.equal(h.lbImg.getAttribute("src"), null, `close drops ${src.slice(0, 5)}`);
    assert.equal(h.run("lightboxImgEpoch"), epoch + 1);
  }
  const h = setup();
  h.open([PNG]);
  h.ctx.closeLightbox();
  assert.equal(h.stage.getAttribute("data-img"), null, "no loading cue left on a closed stage");
  h.fetches[0].reply(200);
  await flush();
  assert.equal(h.lbImg.getAttribute("src"), null, "a download landing after close leaves the image empty");
  // Reopen: the download finished meanwhile, so it opens at once from the cache, a fresh src.
  const sets = h.lbImg.srcSets;
  h.open([PNG]);
  assert.match(h.lbImg.getAttribute("src"), /^blob:/);
  assert.equal(h.lbImg.srcSets, sets + 1);
  assert.equal(h.fetches.length, 1);

  // Close mid-download, reopen before it lands: the reopened view gets the image, once.
  const k = setup();
  k.open(["/media/7/5"]);
  k.ctx.closeLightbox();
  k.open(["/media/7/5"]);
  assert.equal(k.fetches.length, 1, "the running download is reused");
  k.fetches[0].reply(200);
  await flush();
  assert.match(k.lbImg.getAttribute("src"), /^blob:/);
});

test("stepping away mid-download keeps the image the user moved to", async () => {
  const h = setup();
  h.open(["/media/7/6", "/media/7/7"]);
  h.ctx.stepLightbox(1);
  h.fetches[0].reply(200);
  await flush();
  assert.equal(h.lbImg.getAttribute("src"), null, "the first image's download does not land on the second");
  h.fetches[1].reply(200);
  await flush();
  assert.equal(h.lbImg.getAttribute("src"), h.ctx.getCachedLightboxMediaUrl("/media/7/7"));
});

test("without fetch or createObjectURL the Lightbox and cards keep their direct src", () => {
  const h = setup({ fetchable: false });
  assert.equal(h.ctx.cardMediaSrcAttr(PNG, false), `src="${PNG}"`);
  h.open([PNG]);
  assert.equal(h.lbImg.getAttribute("src"), PNG);
});

test("sources: the card template, sign-out hook, cache scope and the loading cue", () => {
  const detail = read("static/js/detail.js");
  assert.match(detail, /<img class="card-img\$\{m\.svg \? ' is-svg' : ''\}" \$\{typeof cardMediaSrcAttr === "function" \? cardMediaSrcAttr\(m\.url, m\.svg\) : `src="\$\{esc\(m\.url\)\}"`\}/);
  assert.match(detail, /data-media-src"\) && typeof hydrateCardMediaImage === "function"\) hydrateCardMediaImage\(img\)/);
  const api = read("static/js/api.js");
  assert.match(api, /function onAuthRevoked\(\) \{\n  if \(typeof clearLightboxMediaCache === "function"\) clearLightboxMediaCache\(\);\n  if \(steerSignedOut\) return;/);
  const lightbox = read("static/js/lightbox.js");
  for (const store of ["localStorage", "sessionStorage", "caches.", "indexedDB"]) {
    assert.ok(!lightbox.includes(store), `the media cache never persists (${store})`);
  }
  const css = read("static/css/components.css");
  assert.match(css, /\.lightbox-stage\[data-img="loading"\]::before \{[^}]*border-radius: 50%;[^}]*animation: steer-spin/);
  assert.match(css, /\.lightbox-stage\[data-img="loading"\]::after \{[^}]*content: "Loading…";/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{ \.lightbox-stage\[data-img="loading"\]::before \{ animation: none; \} \}/);
  assert.match(css, /prefers-reduced-motion: reduce\) \{ \.gallery-slide\[data-img="loading"\] \{ animation: none; \} \}/);
});
