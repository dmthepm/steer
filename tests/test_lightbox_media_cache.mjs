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
  const timers = [], decoded = [];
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
    setTimeout(fn, ms) { timers.push({ fn, ms, live: true }); return timers.length; },
    clearTimeout(id) { if (id && timers[id - 1]) timers[id - 1].live = false; },
    Image: class { set src(v) { decoded.push(v); } decode() { ctx.onDecode?.(); return ctx.decodeGate || Promise.resolve(); } },
  };
  if (fetchable) {
    ctx.fetch = (href, opts) => new Promise((resolve, reject) => {
      fetches.push({
        href, opts, reject,
        reply(status, type = "image/png", size = 2.5 * MiB, beforeBody = null, variant = null) {
          const blob = { type, size, tag: href };
          const headers = { get: k => (k === "X-Steer-Media-Variant" ? variant : null) };
          resolve({ ok: status >= 200 && status < 300, status, headers, blob: async () => { beforeBody?.(); return blob; } });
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
  // Fires every live timer of exactly `ms` (the feedback and HD-label timers), as if that time passed.
  const runTimers = ms => { for (const t of timers) if (t.live && t.ms === ms) { t.live = false; t.fn(); } };
  const cacheBytes = () => run("[..._mediaBlobCache.values()].reduce((a, e) => a + e.bytes, 0)");
  return { ctx, doc, run, fetches, live, revoked, lbImg, stage, page, addCard, open, cardImgs, clipboardWrites, shared,
    minted: () => blobSeq, timers, runTimers, decoded, cacheBytes, MAX: run("MEDIA_CACHE_MAX"), hd: doc.getElementById("lightboxHd") };
}

const PNG = "/media/7/0";
const href = rel => `${ORIGIN}${rel}`;

test("a card image downloads once; tapping it opens the cached blob at once; Copy and Share reuse its Blob", async () => {
  const h = setup();
  const card = h.addCard(PNG);
  assert.equal(card.attr, `data-media-src="${PNG}"`, "no direct <img> GET: the card waits for the shared download");
  h.ctx._ensureDetailImagesPainted(h.page);
  assert.equal(h.fetches.length, 1);
  assert.deepEqual([h.fetches[0].href, h.fetches[0].opts.redirect], [`${href(PNG)}?v=preview`, "error"], "cards ask for the preview");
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

test("the cache holds MEDIA_CACHE_MAX (48) entries and 24 MiB, evicting the oldest unpinned, never what is on screen", async () => {
  const h = setup();
  assert.equal(h.MAX, 48);
  const S = 256 * 1024; // 48 of these are 12 MiB: the entry cap binds first
  const load = async (n, size = S) => {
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
  for (let n = 2; n <= h.MAX; n++) rest.push(await load(n));
  assert.equal(h.run("_mediaBlobCache.size"), h.MAX);
  assert.ok(!h.revoked.includes(first.objectUrl), "the Lightbox's URL survives the entry cap");
  assert.ok(!h.revoked.includes(second.objectUrl), "the card's URL survives the entry cap");
  assert.deepEqual(h.revoked, [rest[0].objectUrl], "the oldest unpinned entry went");
  assert.equal(h.ctx.getCachedLightboxMediaUrl("/media/1/2"), null);

  // Bytes: 48 x 256 KiB (12 MiB) + 14 MiB. One eviction meets the entry cap; seven more bring it to 24 MiB.
  const big = await load(100, 14 * MiB);
  assert.ok(h.live.has(big.objectUrl), "the newest entry stays");
  assert.ok(h.live.has(first.objectUrl) && h.live.has(second.objectUrl));
  assert.deepEqual(h.revoked, rest.slice(0, 9).map(e => e.objectUrl));
  assert.equal(h.cacheBytes(), 24 * MiB);

  // Once the Lightbox closes and the card leaves, those URLs are evictable again.
  h.ctx.closeLightbox();
  shown.img.detached = true;
  for (let n = 200; n <= 200 + h.MAX; n++) await load(n);
  assert.ok(h.revoked.includes(first.objectUrl) && h.revoked.includes(second.objectUrl));
});

test("the caps are hard: a fully pinned MEDIA_CACHE_MAX cache refuses one more image, which loads its URL directly", async () => {
  const h = setup();
  const S = 256 * 1024;
  for (let n = 0; n < h.MAX; n++) {
    const p = h.ctx.loadLightboxMedia(`/media/2/${n}`);
    h.fetches.at(-1).reply(200, "image/png", S);
    await p;
    assert.match(h.addCard(`/media/2/${n}`).img.getAttribute("src"), /^blob:/, "each one is on screen (pinned)");
  }
  assert.equal(h.minted(), h.MAX);
  const extra = `/media/2/${h.MAX}`;
  const card = h.addCard(extra);
  h.ctx._ensureDetailImagesPainted(h.page);
  h.fetches.at(-1).reply(200, "image/png", S);
  await flush();
  assert.equal(h.minted(), h.MAX, "no object URL for one more");
  assert.deepEqual(h.revoked, [], "nothing on screen was evicted");
  assert.equal(card.img.getAttribute("src"), extra, "it falls back to its URL");
  assert.equal(card.img._imgWatch?.src, extra, "with the loader's retries");
  for (let n = 0; n < h.MAX; n++) assert.ok(h.ctx.getCachedLightboxMediaUrl(`/media/2/${n}`), `entry ${n} kept`);
  assert.equal(h.ctx.getCachedLightboxMediaUrl(extra), null);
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

// A card whose preview is cached (the server tagged it X-Steer-Media-Variant: preview), open in the Lightbox.
async function previewOpen(h, src = PNG, size = 240 * 1024) {
  const card = h.addCard(src);
  h.ctx._ensureDetailImagesPainted(h.page);
  h.fetches.at(-1).reply(200, "image/webp", size, null, "preview");
  await flush();
  h.open([src]);
  Object.assign(h.lbImg, { naturalWidth: 780, naturalHeight: 2956, complete: true });
  h.lbImg.fire("load"); // the preview's own load (lays out, consumes the first-open scroll reset)
  return { card, preview: card.img.getAttribute("src") };
}

test("cards and cold opens ask for ?v=preview; a cached preview opens at once and offers HD", async () => {
  const h = setup();
  const { card, preview } = await previewOpen(h);
  assert.equal(h.fetches[0].href, `${href(PNG)}?v=preview`);
  assert.match(preview, /^blob:/);
  assert.equal(h.ctx.getCachedLightboxMediaEntry(PNG).variant, "preview");
  assert.equal(h.lbImg.getAttribute("src"), preview, "opens at once on the cached preview");
  assert.equal(h.fetches.length, 1);
  assert.deepEqual([h.hd.hidden, h.hd.textContent, h.hd.disabled], [false, "HD", false]);
  assert.equal(h.run("lightboxUrls[0]"), PNG, "the Lightbox still keys on the canonical URL");
  assert.equal(card.img.getAttribute("data-media-src"), null);
  const cold = setup();
  cold.open(["/media/8/0"]);
  assert.equal(cold.fetches[0].href, `${href("/media/8/0")}?v=preview`, "a cold open asks for the preview too");
  // An HD request while the preview is still downloading is its own download, and the preview landing
  // after the original never replaces it.
  const hd = cold.ctx.loadLightboxMedia("/media/8/0", { preferPreview: false });
  assert.equal(cold.fetches[1].href, href("/media/8/0"));
  const original = cold.fetches[1].reply(200, "image/png", 2.5 * MiB, null, "original");
  await hd;
  cold.fetches[0].reply(200, "image/webp", 1000, null, "preview");
  await flush();
  const entry = cold.ctx.getCachedLightboxMediaEntry("/media/8/0");
  assert.deepEqual([entry.variant, entry.blob], ["original", original], "never downgraded to the preview");
  assert.equal(cold.minted(), 1);
  assert.equal(cold.hd.hidden, true, "no HD for an original");
  const fresh = setup();
  fresh.open(["/media/8/1"]);
  fresh.fetches[0].reply(200, "image/webp", 1000, null, "preview");
  await flush();
  assert.equal(fresh.hd.hidden, false, "HD appears once a preview lands");
});

test("zooming past 1.15x into a preview loads the original behind it and swaps it in, keeping zoom and scroll", async () => {
  const h = setup();
  const { card, preview } = await previewOpen(h);
  h.ctx.commitLightboxZoom(1.1, 0, 0);
  assert.equal(h.fetches.length, 1, "1.1x does not ask for HD");
  h.ctx.commitLightboxZoom(2, 0, 0);
  assert.equal(h.fetches.length, 2, "past 1.15x asks for the original");
  assert.equal(h.fetches[1].href, href(PNG), "the canonical URL, no ?v=preview");
  assert.deepEqual([h.hd.disabled, h.hd.textContent], [true, "Loading HD…"]);
  assert.equal(h.lbImg.getAttribute("src"), preview, "the preview stays on screen meanwhile");
  assert.notEqual(h.stage.getAttribute("data-img"), "loading", "no loading state, no black screen");
  h.ctx.commitLightboxZoom(2.5, 0, 0);
  assert.equal(h.fetches.length, 2, "one HD download however the zoom moves");
  h.stage.scrollLeft = 40;
  h.stage.scrollTop = 120;
  let atDecode = null;
  h.ctx.onDecode = () => { atDecode = { shown: h.lbImg.getAttribute("src"), revoked: h.revoked.includes(preview) }; };
  const original = h.fetches[1].reply(200, "image/png", 2.5 * MiB, null, "original");
  await flush();
  assert.deepEqual(atDecode, { shown: preview, revoked: false }, "while HD decodes, the preview on screen is still live");
  assert.notEqual(h.stage.getAttribute("data-img"), "loading", "the swap shows no loading state");
  const entry = h.ctx.getCachedLightboxMediaEntry(PNG);
  assert.deepEqual([entry.variant, entry.blob], ["original", original]);
  assert.ok(h.decoded.includes(entry.objectUrl), "decoded off screen before the swap");
  assert.equal(h.lbImg.getAttribute("src"), entry.objectUrl);
  assert.equal(card.img.getAttribute("src"), entry.objectUrl, "the card switches too");
  assert.ok(h.revoked.includes(preview), "the preview URL is revoked once nothing shows it");
  assert.equal(h.live.size, 1);
  assert.equal(h.run("lbScale"), 2.5);
  assert.deepEqual([h.stage.scrollLeft, h.stage.scrollTop], [40, 120]);
  h.lbImg.fire("load");
  assert.equal(h.run("lbScale"), 2.5, "the HD load keeps the zoom");
  assert.deepEqual([h.stage.scrollLeft, h.stage.scrollTop], [40, 120], "and the scroll");
  assert.equal(h.hd.textContent, "HD ✓");
  h.runTimers(1200);
  assert.equal(h.hd.hidden, true, "then HD hides");
  h.ctx.commitLightboxZoom(3, 0, 0);
  assert.equal(h.fetches.length, 2, "an original never asks again");
});

test("the HD button at 1x swaps in place without jumping the scroll back to the top", async () => {
  const h = setup();
  await previewOpen(h);
  h.stage.scrollTop = 900;
  h.ctx.upgradeLightboxToHd();
  h.fetches[1].reply(200, "image/png", 2.5 * MiB, null, "original");
  await flush();
  h.lbImg.fire("load");
  assert.equal(h.stage.scrollTop, 900);
  assert.equal(h.run("lbScale"), 1);
  // A later ordinary load (a new image) still resets to the top.
  h.lbImg.fire("load");
  assert.equal(h.stage.scrollTop, 0);
});

test("an image the server sent whole (small, or no preview) shows no HD and zooming fetches nothing", async () => {
  const h = setup();
  const card = h.addCard(PNG);
  h.ctx._ensureDetailImagesPainted(h.page);
  h.fetches[0].reply(200, "image/png", 90 * 1024, null, "original");
  await flush();
  h.open([PNG]);
  Object.assign(h.lbImg, { naturalWidth: 780, naturalHeight: 2956, complete: true });
  assert.equal(h.ctx.getCachedLightboxMediaEntry(PNG).variant, "original");
  assert.equal(h.hd.hidden, true);
  h.ctx.commitLightboxZoom(3, 0, 0);
  assert.equal(h.fetches.length, 1);
  assert.match(card.img.getAttribute("src"), /^blob:/);
  // A server without the header is treated as sending the original.
  const old = setup();
  old.open([PNG]);
  old.fetches[0].reply(200, "image/png", 1000);
  await flush();
  assert.equal(old.hd.hidden, true);
});

test("a preview still on the Lightbox stays counted during an HD upgrade; one only on cards frees its slot and bytes", async () => {
  // Security's boundary: 8 MiB pinned + a 1 MiB preview on the Lightbox + a 16 MiB original would hold 25 MiB
  // until the swap, so it is refused: no object URL, the preview kept.
  const h = setup();
  const other = h.ctx.loadLightboxMedia("/media/9/9");
  h.fetches[0].reply(200, "image/png", 8 * MiB);
  await other;
  h.addCard("/media/9/9");
  const { preview } = await previewOpen(h, PNG, MiB);
  const minted = h.minted();
  h.ctx.upgradeLightboxToHd();
  h.fetches[2].reply(200, "image/png", 16 * MiB, null, "original");
  await flush();
  assert.equal(h.minted(), minted, "no object URL: 8 + 1 + 16 = 25 MiB would be live");
  assert.equal(h.lbImg.getAttribute("src"), preview);
  assert.ok(h.live.has(preview));
  assert.equal(h.ctx.getCachedLightboxMediaEntry(PNG).variant, "preview");
  assert.equal(h.hd.textContent, "Preview only");
  assert.ok(h.cacheBytes() <= 24 * MiB);

  // Bytes, preview only on its card (the Lightbox closed): the card switches and the preview is revoked at
  // once, so its bytes are freed: 16 + 7 = 23 MiB fits beside a 2 MiB preview that 16 + 2 + 7 would not.
  const b = setup();
  const big = b.ctx.loadLightboxMedia("/media/9/9");
  b.fetches[0].reply(200, "image/png", 16 * MiB);
  await big;
  b.addCard("/media/9/9");
  const { card, preview: p2 } = await previewOpen(b, PNG, 2 * MiB);
  b.ctx.closeLightbox();
  const up = b.ctx.loadLightboxMedia(PNG, { preferPreview: false });
  b.fetches[2].reply(200, "image/png", 7 * MiB, null, "original");
  const entry = await up;
  assert.equal(entry.variant, "original");
  assert.equal(card.img.getAttribute("src"), entry.objectUrl);
  assert.ok(b.revoked.includes(p2), "revoked at once: nothing else shows it");
  assert.equal(b.cacheBytes(), 23 * MiB);

  // Slots: MEDIA_CACHE_MAX entries all pinned. With the preview on the Lightbox, its original would be one
  // live URL too many; with it only on its card, the upgrade reuses its slot.
  for (const onLightbox of [true, false]) {
    const k = setup();
    for (let n = 0; n < k.MAX - 1; n++) {
      const p = k.ctx.loadLightboxMedia(`/media/4/${n}`);
      k.fetches.at(-1).reply(200, "image/png", 1024);
      await p;
      k.addCard(`/media/4/${n}`);
    }
    await previewOpen(k, PNG, 1024);
    if (!onLightbox) k.ctx.closeLightbox();
    assert.equal(k.run("_mediaBlobCache.size"), k.MAX);
    const hd = k.ctx.loadLightboxMedia(PNG, { preferPreview: false });
    k.fetches.at(-1).reply(200, "image/png", 4096, null, "original");
    const got = await hd;
    assert.equal(got === null, onLightbox, `on the Lightbox: ${onLightbox}`);
    assert.equal(k.minted(), onLightbox ? k.MAX : k.MAX + 1);
    assert.equal(k.ctx.getCachedLightboxMediaEntry(PNG).variant, onLightbox ? "preview" : "original");
  }
});

test("while HD decodes, the retired preview still on screen counts against later admissions until the swap", async () => {
  // Bytes: 2 MiB pinned + a 1 MiB preview on the Lightbox; its 16 MiB original is admitted (19 MiB live).
  const h = setup();
  const other = h.ctx.loadLightboxMedia("/media/9/9");
  h.fetches[0].reply(200, "image/png", 2 * MiB);
  await other;
  h.addCard("/media/9/9");
  const { preview } = await previewOpen(h, PNG, MiB);
  let release;
  h.ctx.decodeGate = new Promise(r => { release = r; });
  h.ctx.upgradeLightboxToHd();
  h.fetches[2].reply(200, "image/png", 16 * MiB, null, "original");
  await flush();
  assert.equal(h.ctx.getCachedLightboxMediaEntry(PNG).variant, "original", "admitted");
  assert.equal(h.lbImg.getAttribute("src"), preview, "the preview is still on screen while HD decodes");
  assert.ok(h.live.has(preview));
  // 2 + 16 in the cache + 1 retired = 19 MiB live: a 6 MiB image (25) is refused, a 5 MiB one (24) fits.
  const tooBig = h.ctx.loadLightboxMedia("/media/5/1");
  h.fetches.at(-1).reply(200, "image/png", 6 * MiB);
  assert.equal(await tooBig, null, "the retired preview's bytes count");
  const fits = h.ctx.loadLightboxMedia("/media/5/2");
  h.fetches.at(-1).reply(200, "image/png", 5 * MiB);
  assert.ok(await fits);
  const live = [...h.live];
  assert.equal(live.length, 4);
  // After the swap the retired preview is revoked and no longer counts.
  release();
  await flush();
  assert.ok(h.revoked.includes(preview));
  assert.equal(h.run("_lbRetired"), null);

  // Slots: MEDIA_CACHE_MAX - 2 pinned + the preview on the Lightbox; its original is admitted (MAX - 1 entries
  // plus the retired preview: MAX live). One more image is refused until the swap revokes the preview.
  const k = setup();
  for (let n = 0; n < k.MAX - 2; n++) {
    const p = k.ctx.loadLightboxMedia(`/media/4/${n}`);
    k.fetches.at(-1).reply(200, "image/png", 1024);
    await p;
    k.addCard(`/media/4/${n}`);
  }
  await previewOpen(k, PNG, 1024);
  let go;
  k.ctx.decodeGate = new Promise(r => { go = r; });
  k.ctx.upgradeLightboxToHd();
  k.fetches.at(-1).reply(200, "image/png", 4096, null, "original");
  await flush();
  assert.equal(k.ctx.getCachedLightboxMediaEntry(PNG).variant, "original");
  assert.equal(k.live.size, k.MAX, "MAX live object URLs, the retired preview among them");
  const extra = k.ctx.loadLightboxMedia("/media/5/9");
  k.fetches.at(-1).reply(200, "image/png", 1024);
  assert.equal(await extra, null, "one more would be MAX + 1 live");
  go();
  await flush();
  const again = k.ctx.loadLightboxMedia("/media/5/9");
  k.fetches.at(-1).reply(200, "image/png", 1024);
  assert.ok(await again, "admitted once the swap revoked the preview");
  assert.equal(k.live.size, k.MAX);
});

test("closing or signing out while HD decodes revokes the preview it still held", async () => {
  for (const act of ["close", "signout"]) {
    const h = setup();
    const { preview } = await previewOpen(h);
    h.ctx.upgradeLightboxToHd();
    h.ctx.onDecode = () => (act === "close" ? h.ctx.closeLightbox() : h.ctx.onAuthRevoked());
    h.fetches[1].reply(200, "image/png", 2.5 * MiB, null, "original");
    await flush();
    assert.ok(h.revoked.includes(preview), `${act}: the preview is revoked`);
    assert.ok(!h.live.has(preview));
    assert.equal(h.minted(), 2);
    assert.notEqual(h.lbImg.getAttribute("src"), `blob:${ORIGIN}/b2`, `${act}: the original is never swapped in after it`);
    if (act === "signout") assert.equal(h.live.size, 0);
  }
});

test("HD offline: the preview stays, zoomed and visible; HD says so and comes back to try again", async () => {
  const h = setup();
  const { preview } = await previewOpen(h);
  h.ctx.commitLightboxZoom(2, 0, 0);
  h.fetches[1].reject(new TypeError("offline"));
  await flush();
  assert.equal(h.lbImg.getAttribute("src"), preview);
  assert.ok(h.live.has(preview), "the preview URL is still live");
  assert.equal(h.run("lbScale"), 2);
  assert.deepEqual([h.hd.hidden, h.hd.disabled, h.hd.textContent], [false, false, "Offline · preview"]);
  h.runTimers(1600);
  assert.equal(h.hd.textContent, "HD");
  h.ctx.commitLightboxZoom(2.4, 0, 0);
  assert.equal(h.fetches.length, 3, "back online, zooming tries again");
});

test("HD over the RAM caps keeps the preview, says Preview only, and zooming does not download it again", async () => {
  const h = setup();
  // Another card holds 16 MiB on screen; 16 + 9 MiB is over the caps even before the 1 MiB preview still on screen.
  const other = h.ctx.loadLightboxMedia("/media/9/9");
  h.fetches[0].reply(200, "image/png", 16 * MiB);
  await other;
  h.addCard("/media/9/9");
  const { preview } = await previewOpen(h, PNG, MiB);
  const minted = h.minted();
  h.ctx.commitLightboxZoom(2, 0, 0);
  h.fetches[2].reply(200, "image/png", 9 * MiB, null, "original");
  await flush();
  assert.equal(h.minted(), minted, "no object URL over the caps");
  assert.equal(h.lbImg.getAttribute("src"), preview);
  assert.equal(h.ctx.getCachedLightboxMediaEntry(PNG).variant, "preview");
  assert.ok(h.cacheBytes() <= 24 * MiB);
  assert.deepEqual([h.hd.disabled, h.hd.textContent], [false, "Preview only"]);
  h.ctx.commitLightboxZoom(3, 0, 0);
  assert.equal(h.fetches.length, 3, "zoom does not retry a refused HD");
  // An original over 16 MiB is refused the same way.
  const big = setup();
  await previewOpen(big);
  big.ctx.upgradeLightboxToHd();
  big.fetches[1].reply(200, "image/png", 16 * MiB + 1, null, "original");
  await flush();
  assert.equal(big.hd.textContent, "Preview only");
  assert.equal(big.minted(), 1);
});

test("Copy and Share on a preview fetch the untouched original; they never use the preview", async () => {
  const h = setup();
  await previewOpen(h);
  const previewBlob = h.ctx.getCachedLightboxMediaEntry(PNG).blob;
  const copied = h.ctx.copyLightboxImage();
  assert.equal(h.fetches[1].href, href(PNG), "Copy asks for the original");
  const original = h.fetches[1].reply(200, "image/png", 2.5 * MiB);
  await copied;
  assert.equal(h.clipboardWrites[0], original);
  assert.notEqual(h.clipboardWrites[0], previewBlob);
  const sharing = h.ctx.shareLightboxImage();
  await flush();
  assert.equal(h.fetches[2].href, href(PNG));
  const again = h.fetches[2].reply(200, "image/png", 2.5 * MiB);
  await sharing;
  assert.equal(h.shared[0].parts[0], again);
  // With the original cached (after HD), they reuse it with no download.
  h.ctx.upgradeLightboxToHd();
  const hd = h.fetches[3].reply(200, "image/png", 2.5 * MiB, null, "original");
  await flush();
  await h.ctx.copyLightboxImage();
  assert.equal(h.clipboardWrites[1], hd);
  assert.equal(h.fetches.length, 4);
});

test("sign-out or a 401 during an HD download drops its bytes and revokes every object URL", async () => {
  for (const how of ["signout", "401"]) {
    const h = setup();
    const { preview } = await previewOpen(h);
    h.ctx.upgradeLightboxToHd();
    assert.equal(h.run("_mediaHdInFlight.size"), 1);
    if (how === "signout") {
      h.ctx.onAuthRevoked();
      assert.equal(h.run("_mediaHdInFlight.size"), 0, "sign-out drops the HD download at once");
      h.fetches[1].reply(200, "image/png", 2.5 * MiB, null, "original");
    } else {
      h.fetches[1].reply(401);
    }
    await flush();
    assert.equal(h.minted(), 1, `${how}: no object URL for the original`);
    assert.ok(h.revoked.includes(preview), `${how}: the preview on screen is revoked too`);
    assert.equal(h.live.size, 0);
    assert.equal(h.run("steerSignedOut"), true);
    assert.equal(h.run("_mediaHdInFlight.size"), 0);
  }
});

test("closing during an HD download: the original is cached, the old preview revoked, nothing on the closed Lightbox", async () => {
  const h = setup();
  const { card, preview } = await previewOpen(h);
  h.ctx.upgradeLightboxToHd();
  h.ctx.closeLightbox();
  assert.equal(h.hd.hidden, true, "HD hides on close");
  assert.deepEqual([h.hd.disabled, h.hd.textContent], [false, "HD"]);
  h.fetches[1].reply(200, "image/png", 2.5 * MiB, null, "original");
  await flush();
  const entry = h.ctx.getCachedLightboxMediaEntry(PNG);
  assert.equal(entry.variant, "original");
  assert.equal(h.lbImg.getAttribute("src"), null);
  assert.equal(card.img.getAttribute("src"), entry.objectUrl);
  assert.ok(h.revoked.includes(preview));
  assert.deepEqual([...h.live], [entry.objectUrl], "exactly one live object URL");
});

test("stepping to another image during an HD download leaves the new image alone", async () => {
  const h = setup();
  await previewOpen(h);
  h.open([PNG, "/media/7/8"]);
  h.ctx.upgradeLightboxToHd();
  h.ctx.stepLightbox(1);
  h.fetches.find(f => f.href === href(PNG)).reply(200, "image/png", 2.5 * MiB, null, "original");
  await flush();
  assert.notEqual(h.lbImg.getAttribute("src"), h.ctx.getCachedLightboxMediaUrl(PNG));
  assert.equal(h.hd.textContent, "HD");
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
  assert.match(css, /\.gallery-slide\[data-img="loading"\]::before \{[^}]*border-top-color: var\(--muted\);[^}]*animation: steer-spin/);
  assert.match(css, /\.gallery-slide\[data-img="loading"\]::after \{[^}]*content: "Loading…";[^}]*color: var\(--muted\)/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{ \.gallery-slide\[data-img="loading"\]::before \{ animation: none; \} \}/);
  const html = read("static/index.html");
  assert.match(html, /id="lightboxShare"[^\n]*\n\s*<button class="lightbox-btn" id="lightboxHd" type="button" onclick="upgradeLightboxToHd\(\)" hidden>HD<\/button>/);
});
