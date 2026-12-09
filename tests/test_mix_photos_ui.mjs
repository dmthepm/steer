import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");

function makeEl(id) {
  const classes = new Set();
  const attrs = {};
  return {
    id, innerHTML: "", value: "", hidden: id === "mixSheet", style: {}, attrs, focused: 0,
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c),
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    focus() { this.focused += 1; },
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}

function loadPhotoMixEnv(fetchImpl) {
  const els = new Map([
    "deck", "mixSheet", "mixSheetPanel", "mixSheetBody", "readerPage",
    "setMixRow", "setMixSummary", "setMixBar", "mixPhotoInput",
  ].map((id) => [id, makeEl(id)]));
  const toasts = [];
  const lightboxCalls = [];
  const calls = [];

  class FakeFileReader {
    readAsDataURL(file) {
      queueMicrotask(() => {
        this.result = `data:image/png;base64,${file._b64 || "iVBORw0KGgo="}`;
        if (typeof this.onload === "function") this.onload();
      });
    }
  }

  const ctx = {
    console, URL, JSON, Math, Date, Set, Map, Number, String, Array, Object, Promise, setTimeout,
    encodeURIComponent,
    FileReader: FakeFileReader,
    STEER_CONFIG: { demo_mode: true, app_name: "Steer" },
    localStorage: { getItem: () => null, setItem() {} },
    window: { addEventListener() {} },
    document: {
      documentElement: makeEl("html"),
      getElementById: (id) => els.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    fetch: fetchImpl || (async (url, opts = {}) => {
      calls.push({ url, method: opts.method || "GET", body: opts.body ? JSON.parse(opts.body) : null });
      if (url === "/api/photos" && opts.method === "POST") {
        const id = "a".repeat(22) + String(calls.length).padStart(2, "0");
        return { ok: true, status: 201, json: async () => ({ ok: true, photo: { id, url: `/api/photos/${id}`, width: 800, height: 600 }, count: 1 }) };
      }
      if (url.startsWith("/api/photos/") && opts.method === "DELETE") {
        return { ok: true, status: 200, json: async () => ({ ok: true, count: 0 }) };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }),
    toast: (m) => toasts.push(m),
    triggerHaptic() {},
    _syncBodyOverflow() {},
    renderQuietPulseStrip: () => '<div class="quiet-strip-stub"></div>',
    visibleFamilyNotes: () => [{ id: "bal-1", text: "Take a breath.", author: "House note" }],
    isFamilyCardShown: () => false,
    renderEmptyFamilyCard() {},
    openLightboxUrls: (urls, idx) => lightboxCalls.push({ urls, idx }),
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/ui_helpers.js"), ctx, { filename: "ui_helpers.js" });
  vm.runInContext(read("static/js/mix_photos.js"), ctx, { filename: "mix_photos.js" });
  for (const module of ["reader_markdown", "feed_feedback", "reading_mix"]) {
    vm.runInContext(read(`static/js/${module}.js`), ctx, { filename: `${module}.js` });
  }
  vm.runInContext(read("static/js/settings.js"), ctx, { filename: "settings.js" });
  ctx.toast = (m) => toasts.push(m);
  ctx.triggerHaptic = () => {};
  return { ctx, els, calls, toasts, lightboxCalls };
}

test("mix_photos.js and reading_mix.js are allowlisted, wired in index.html, and under 24KB", () => {
  const mixPhotoBytes = fs.statSync(path.join(ROOT, "static/js/mix_photos.js")).size;
  const readingMixBytes = fs.statSync(path.join(ROOT, "static/js/reading_mix.js")).size;
  assert.ok(mixPhotoBytes <= 24000, `mix_photos.js is ${mixPhotoBytes} B (cap 24000)`);
  assert.ok(readingMixBytes <= 24000, `reading_mix.js is ${readingMixBytes} B (cap 24000)`);
  for (const module of ["reader_markdown", "feed_feedback"]) {
    const size = fs.statSync(path.join(ROOT, `static/js/${module}.js`)).size;
    assert.ok(size <= 12000, `${module}.js is ${size} B (cap 12000)`);
    assert.ok(read("static_assets.py").includes(`"/static/js/${module}.js"`));
    assert.ok(read("static/index.html").includes(`src="/static/js/${module}.js"`));
  }
  const assetsPy = read("static_assets.py");
  const indexHtml = read("static/index.html");
  assert.ok(assetsPy.includes('"/static/js/mix_photos.js"'));
  assert.ok(indexHtml.includes('src="/static/js/mix_photos.js"'));
  assert.match(indexHtml, /id="mixSheetTitle">Empty-deck mix</);
});

test("Settings & Mix sheet use plain-English copy, show + Add photos, upload & delete thumbnails live", async () => {
  const { ctx, els, calls, toasts } = loadPhotoMixEnv();
  ctx.ingestQueueZeroMix({ balance: 70, news: 20, photos: 10 }, []);
  ctx.ingestMixPhotos([]);

  const settingsHtml = ctx.renderSettingsBodyHtml();
  assert.match(settingsHtml, /When caught up/);
  assert.match(settingsHtml, /Empty-deck mix/);
  assert.doesNotMatch(settingsHtml, /Queue-Zero/);

  ctx.openMixSheet();
  let body = els.get("mixSheetBody").innerHTML;
  assert.match(body, /Choose what appears when your deck is clear\./);
  assert.match(body, /Calm screen-break prompts/);
  assert.match(body, /Clean articles from your local feeds/);
  assert.match(body, /0 photos added · Add from your phone below/);
  assert.match(body, /Add at least 1 photo below so photos appear when caught up\./);
  assert.match(body, /\+ Add photos/);
  assert.match(body, /id="mixPhotoInput"[^>]*accept="image\/\*"[^>]*multiple/);

  // Upload 1 photo -> updates thumbnail strip & count description live
  const res = await ctx.uploadMixPhotoFiles([{ name: "trail.png", size: 1024, _b64: "iVBORw0KGgo=" }]);
  assert.deepEqual({ ...res }, { added: 1, failed: 0 });
  assert.equal(calls.filter((c) => c.url === "/api/photos" && c.method === "POST").length, 1);
  body = els.get("mixSheetBody").innerHTML;
  assert.match(body, /1 photo · Stored privately on your server/);
  assert.match(body, /YOUR PHOTOS \(1\)/);
  assert.match(body, /class="mix-photo-thumb" src="\/api\/photos\/a{22}01"/);
  assert.doesNotMatch(body, /Add at least 1 photo below/);
  assert.ok(toasts.includes("Photo added"));

  // Delete photo -> calls DELETE /api/photos/<id> and reverts count to 0
  const okDel = await ctx.deleteMixPhoto("a".repeat(22) + "01");
  assert.equal(okDel, true);
  assert.equal(calls.filter((c) => c.method === "DELETE" && c.url.startsWith("/api/photos/")).length, 1);
  body = els.get("mixSheetBody").innerHTML;
  assert.match(body, /0 photos added · Add from your phone below/);
  assert.ok(toasts.includes("Photo removed"));
});

test("Empty deck rolls and renders Photo card when photos exist and falls back cleanly when 0 photos exist", () => {
  const { ctx, els, lightboxCalls } = loadPhotoMixEnv();
  const pid1 = "111111111111111111111111";
  const pid2 = "222222222222222222222222";
  ctx.ingestQueueZeroMix({ balance: 0, news: 0, photos: 100 }, []);

  // 0 photos -> falls back cleanly (returns false so Balance card renders)
  ctx.ingestMixPhotos([]);
  assert.equal(ctx.maybeRenderMixFeedCard(true, false), false);

  // 2 photos -> renders Photo card with kicker, img, Next button, and lightbox hook
  ctx.ingestMixPhotos([
    { id: pid1, url: `/api/photos/${pid1}`, width: 800, height: 600, created_at: "2026-12-09T07:00:00Z" },
    { id: pid2, url: `/api/photos/${pid2}`, width: 800, height: 600, created_at: "2026-12-09T06:00:00Z" },
  ]);
  assert.equal(ctx.maybeRenderMixFeedCard(true, false), true);
  const deckHtml = els.get("deck").innerHTML;
  assert.match(deckHtml, /class="empty qz-photo-card"/);
  assert.match(deckHtml, /PHOTO · [12] OF 2/);
  assert.match(deckHtml, /class="qz-photo-img" src="\/api\/photos\/(1{24}|2{24})"/);
  assert.match(deckHtml, /Next ›/);

  ctx.openMixPhotoLightbox(pid2);
  assert.equal(lightboxCalls.length, 1);
  assert.equal(lightboxCalls[0].idx, 1);
  assert.deepEqual([...lightboxCalls[0].urls], [`/api/photos/${pid1}`, `/api/photos/${pid2}`]);
});
