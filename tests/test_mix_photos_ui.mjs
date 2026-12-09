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

function photoFile(file) {
  const headers = { jpeg: [255, 216, 255], png: [137, 80, 78, 71, 13, 10, 26, 10],
    webp: [82, 73, 70, 70, 0, 0, 0, 0, 87, 69, 66, 80] };
  const ext = file.name.split('.').at(-1).toLowerCase();
  const bytes = headers[ext] || [0, 0, 0, 24, 102, 116, 121, 112, 104, 101, 105, 99];
  return { ...file, slice: () => ({ arrayBuffer: async () => Uint8Array.from(bytes).buffer }) };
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
      calls.push({ url, method: opts.method || "GET", body: opts.body ? (opts.headers?.["Content-Type"] === "application/octet-stream" ? opts.body : JSON.parse(opts.body)) : null });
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
  const upload = ctx.uploadMixPhotoFiles;
  ctx.uploadMixPhotoFiles = files => upload(files.map(file => file.slice ? file : photoFile(file)));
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
  assert.match(body, /id="mixPhotoInput"[^>]*accept="image\/\*,\.heic,\.heif"[^>]*multiple/);

  // Upload 1 photo -> updates thumbnail strip & count description live
  const res = await ctx.uploadMixPhotoFiles([{ name: "trail.png", type: "image/png", size: 1024, _b64: "iVBORw0KGgo=" }]);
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

test("small HEIC and unknown photo formats convert to JPEG before uploading", async () => {
  const { ctx, calls } = loadPhotoMixEnv();
  const decoded = [], drawn = [], encoded = [];
  let closed = 0;
  ctx.createImageBitmap = async file => {
    decoded.push(file.name);
    return { width: 4032, height: 3024, close() { closed++; } };
  };
  ctx.document.createElement = tag => {
    assert.equal(tag, 'canvas');
    return { width: 0, height: 0, getContext: () => ({ drawImage: (...args) => drawn.push(args.slice(1)) }),
      toDataURL: (...args) => { encoded.push(args); return 'data:image/jpeg;base64,/9j/converted'; } };
  };
  const files = [
    { name: 'IMG_1234.HEIC', type: 'image/heic', size: 2_000_000 },
    { name: 'photo.heif', type: 'image/heif', size: 1024 },
    { name: 'unknown', type: '', size: 1024 },
    { name: 'mislabeled.HEIC', type: 'image/jpeg', size: 1024 },
  ];
  assert.deepEqual({ ...await ctx.uploadMixPhotoFiles(files) }, { added: 4, failed: 0 });
  assert.deepEqual(decoded, files.map(file => file.name));
  assert.equal(closed, 4);
  assert.ok(drawn.every(args => JSON.stringify(args) === '[0,0,1600,1200]'));
  assert.ok(encoded.every(args => JSON.stringify(args) === '["image/jpeg",0.88]'));
  assert.deepEqual(calls.map(call => call.body), ['IMG_1234.jpg', 'photo.jpg', 'unknown.jpg', 'mislabeled.jpg']
    .map(filename => ({ filename, data_b64: '/9j/converted' })));
});

test("HEIC falls back to Image decoding and releases the object URL", async () => {
  const { ctx, calls } = loadPhotoMixEnv();
  const revoked = [];
  ctx.createImageBitmap = async () => { throw Error('Decoder unavailable'); };
  ctx.URL = { createObjectURL: () => 'blob:photo', revokeObjectURL: url => revoked.push(url) };
  ctx.Image = class {
    naturalWidth = 800; naturalHeight = 1200;
    set src(url) { assert.equal(url, 'blob:photo'); queueMicrotask(() => this.onload()); }
  };
  ctx.document.createElement = () => ({ getContext: () => ({ drawImage() {} }),
    toDataURL: () => 'data:image/jpeg;base64,/9j/fallback' });
  assert.deepEqual({ ...await ctx.uploadMixPhotoFiles([{ name: 'photo.heic', type: 'image/heic', size: 1000 }]) }, { added: 1, failed: 0 });
  assert.deepEqual(calls[0].body, { filename: 'photo.jpg', data_b64: '/9j/fallback' });
  assert.deepEqual(revoked, ['blob:photo']);
});

test("undecodable HEIC uploads raw bytes for server decoding", async () => {
  const { ctx, calls, toasts } = loadPhotoMixEnv();
  assert.deepEqual({ ...await ctx.uploadMixPhotoFiles([{ name: 'photo.HEIC', type: 'image/heic', size: 1000 }]) }, { added: 1, failed: 0 });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].body.filename, "photo.HEIC");
});

test("small supported formats keep their original bytes and names; oversized JPEG converts", async () => {
  const { ctx, calls } = loadPhotoMixEnv();
  let decodes = 0;
  ctx.createImageBitmap = async () => { decodes++; return { width: 600, height: 400, close() {} }; };
  ctx.document.createElement = () => ({ getContext: () => ({ drawImage() {} }),
    toDataURL: () => 'data:image/jpeg;base64,/9j/resized' });
  const files = ['jpeg', 'png', 'webp'].map(ext => ({ name: `small.${ext}`, type: `image/${ext}`, size: 1000, _b64: 'original' }));
  await ctx.uploadMixPhotoFiles(files);
  assert.equal(decodes, 0);
  assert.deepEqual(calls.map(call => call.body), files.map(file => ({ filename: file.name, data_b64: 'original' })));
  await ctx.uploadMixPhotoFiles([{ name: 'large.jpeg', type: 'image/jpeg', size: 6_000_000 }]);
  assert.equal(decodes, 1);
  assert.deepEqual(calls.at(-1).body, { filename: 'large.jpg', data_b64: '/9j/resized' });
});


test("HEIC magic overrides JPEG MIME and filename and survives canvas failure", async () => {
  const { ctx, calls } = loadPhotoMixEnv();
  const file = photoFile({ name: 'hidden.heic', type: 'image/jpeg', size: 1024, _b64: 'raw-heic' });
  file.name = 'hidden.jpg';
  let attempts = 0;
  ctx.createImageBitmap = async () => { attempts++; throw Error('unsupported'); };
  assert.deepEqual({ ...await ctx.uploadMixPhotoFiles([file]) }, { added: 1, failed: 0 });
  assert.equal(attempts, 1);
  assert.deepEqual(calls[0].body, { filename: 'hidden.jpg', data_b64: 'raw-heic' });
});


test("raw HEIC up to 8 MiB uses a bounded binary request when canvas fails", async () => {
  const { ctx, calls } = loadPhotoMixEnv();
  const file = photoFile({ name: 'large.heic', type: 'image/heic', size: 8 * 1024 * 1024 });
  assert.deepEqual({ ...await ctx.uploadMixPhotoFiles([file]) }, { added: 1, failed: 0 });
  assert.equal(calls[0].body, file);
  assert.deepEqual({ ...await ctx.uploadMixPhotoFiles([{ ...file, size: file.size + 1 }]) }, { added: 0, failed: 1 });
  assert.equal(calls.length, 1);
});
