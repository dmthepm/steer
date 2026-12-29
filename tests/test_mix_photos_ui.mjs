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

// The server's acknowledgement of a photo vote (deck_pwa.DeckApp._photo_vote).
const photoAck = body => ({ ok: true, status: 200, json: async () => ({
  ok: true, item_id: body.item_id, kind: "photo", vote: body.vote, hidden: body.vote === "down",
}) });

function loadPhotoMixEnv(fetchImpl) {
  const els = new Map([
    "deck", "mixSheet", "mixSheetPanel", "mixSheetBody", "readerPage",
    "setMixRow", "setMixSummary", "setMixBar", "mixPhotoInput",
  ].map((id) => [id, makeEl(id)]));
  const toasts = [];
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
    encodeURIComponent, UNDO_WINDOW_MS: 12000,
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
      if (url === "/api/balance-deck/vote") {
        const b = JSON.parse(opts.body);
        return { ok: true, status: 200, json: async () => ({ ok: true, card_id: b.card_id, vote: b.vote, suppressed: b.vote === "down" }) };
      }
      if (url.startsWith("/api/photos/") && opts.method === "DELETE") {
        return { ok: true, status: 200, json: async () => ({ ok: true, deleted: url.slice("/api/photos/".length), count: 0 }) };
      }
      if (url === "/api/feed-vote") return photoAck(JSON.parse(opts.body));
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }),
    toast: (m) => toasts.push(m),
    // The 12s Undo window before the DELETE is tests/test_deferred_undo_actions.mjs; here it closes at once.
    scheduleUndoable: (summary, o) => { toasts.push(summary); return o.onCommit(() => true); },
    undoNote: (m) => toasts.push(m),
    triggerHaptic() {},
    _syncBodyOverflow() {},
    renderQuietPulseStrip: () => '<div class="quiet-strip-stub"></div>',
    visibleFamilyNotes: () => [{ id: "bal-1", text: "Take a breath.", author: "House note" }],
    isFamilyCardShown: () => false,
    renderEmptyFamilyCard() {},
  };
  vm.createContext(ctx);
  for (const f of ["image_files.js", "ui_helpers.js"]) vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  vm.runInContext(read("static/js/mix_photos.js"), ctx, { filename: "mix_photos.js" });
  vm.runInContext(read("static/js/mix_photo_remove.js"), ctx, { filename: "mix_photo_remove.js" });
  for (const module of ["reader_markdown", "feed_feedback", "reading_mix"]) {
    vm.runInContext(read(`static/js/${module}.js`), ctx, { filename: `${module}.js` });
  }
  vm.runInContext(read("static/js/settings.js"), ctx, { filename: "settings.js" });
  const upload = ctx.uploadMixPhotoFiles;
  ctx.uploadMixPhotoFiles = files => upload(files.map(file => file.slice ? file : photoFile(file)));
  ctx.toast = (m) => toasts.push(m);
  ctx.triggerHaptic = () => {};
  return { ctx, els, calls, toasts };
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
  poll(ctx, []);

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
  // Every poll redraws the sheet body. The picker's input lives outside it, so an open photo picker keeps its input.
  assert.doesNotMatch(body, /type="file"/);
  assert.match(read("static/index.html"), /id="mixSheetBody"><\/div>[^]{0,200}<input[^>]*id="mixPhotoInput" type="file" accept="image\/\*" multiple[^>]*onchange="onMixPhotoFilesSelected\(this\)"/);

  // Upload 1 photo -> updates thumbnail strip & count description live
  const res = await ctx.uploadMixPhotoFiles([{ name: "trail.png", type: "image/png", size: 1024, _b64: "iVBORw0KGgo=" }]);
  assert.deepEqual({ ...res }, { added: 1, failed: 0 });
  assert.equal(calls.filter((c) => c.url === "/api/photos" && c.method === "POST").length, 1);
  body = els.get("mixSheetBody").innerHTML;
  assert.match(body, /1 photo · Stored privately on your server/);
  assert.match(body, /YOUR PHOTOS \(1\)/);
  assert.match(body, /class="mix-photo-thumb" src="\/api\/photos\/a{22}01\?v=preview" alt="Photo 1" loading="lazy" decoding="async"/);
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

const PID1 = "111111111111111111111111";
const PID2 = "222222222222222222222222";
const photoRow = (id, extra = {}) => ({ id, url: `/api/photos/${id}`, width: 800, height: 1000, created_at: "2026-12-09T12:00:00Z", hidden: false, ...extra });
// A live /api/state answer whose request started now (api.js takes the read mark before it fetches).
const poll = (ctx, list) => ctx.ingestMixPhotos(list, { live: true, read: ctx.mixPhotoReadMark() });

test("Photo card is one calm photo in the quote frame: no counter, no Next, no viewer, one hide control", () => {
  const { ctx, els } = loadPhotoMixEnv();
  ctx.ingestQueueZeroMix({ balance: 0, news: 0, photos: 100 }, []);

  // 0 photos -> falls back cleanly (returns false so Balance card renders)
  poll(ctx, []);
  assert.equal(ctx.maybeRenderMixFeedCard(true, false), false);

  poll(ctx, [photoRow(PID1), photoRow(PID2, { width: 1200, height: 800 })]);
  ctx.pickNextClearBrow = () => "Quiet on the deck";
  for (let i = 0; i < 6; i += 1) {
    assert.equal(ctx.maybeRenderMixFeedCard(true, false), true);
    const html = els.get("deck").innerHTML;
    const id = html.match(/data-photo-id="(\d{24})"/)[1];
    assert.match(html, /^<div class="empty qz-photo-card" data-photo-id="\d{24}"/);
    assert.match(html, /<div class="empty-kicker">Quiet on the deck<\/div>/);
    assert.doesNotMatch(html, / OF |Next|qz-photo-btn|qz-photo-next|Lightbox|View photo|<button[^>]*qz-photo-img/);
    assert.equal((html.match(/<button/g) || []).length, 1);
    assert.match(html, /<button class="empty-act qz-photo-hide" type="button" data-photo-id="\d{24}" aria-label="Don't show this photo again" title="Don't show this photo again" onclick="hideMixPhoto\(this\.dataset\.photoId\)"><svg/);
    assert.match(html, new RegExp(`<div class="qz-photo-frame ${id === PID1 ? "is-portrait" : "is-landscape"}"><img class="qz-photo-img" src="/api/photos/${id}\\?v=preview" alt="Photo you added on 9 Dec" loading="lazy" decoding="async"></div><div class="quiet-strip-stub"></div></div>$`));
  }
  assert.equal(typeof ctx.openMixPhotoLightbox, "undefined");
  assert.equal(typeof ctx.nextMixPhotoCard, "undefined");
  const css = read("static/css/components.css");
  assert.doesNotMatch(css, /qz-photo-next|qz-photo-btn|max-height: 360px/);
  assert.match(css, /\.qz-photo-frame \{\n  margin: 0 -22px; aspect-ratio: 4 \/ 5;/);
  assert.match(css, /\.qz-photo-frame\.is-landscape \{ aspect-ratio: 3 \/ 2; \}/);
  assert.match(css, /html\[data-theme="dither"\] \.empty:not\(\.qz-news-card\):not\(\.qz-photo-card\):not\(:has\(> details\)\) \{ padding-bottom: 76px; \}/);
  assert.match(css, /html\[data-theme="kyoto"\] \.qz-photo-frame \{ margin-left: -24px; margin-right: -24px; \}/);
  assert.match(css, /html\[data-theme="paper"\] \.qz-photo-frame \{ margin-left: -34px; \}/);
});

test("A photo hidden on any device is filtered from every roll; all hidden falls back to Balance", () => {
  const { ctx, els } = loadPhotoMixEnv();
  ctx.ingestQueueZeroMix({ balance: 0, news: 0, photos: 100 }, []);
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  ctx.maybeRenderMixFeedCard(true, false);
  // The next state poll says PID1 was hidden elsewhere: it never shows again here.
  poll(ctx, [photoRow(PID1, { hidden: true }), photoRow(PID2)]);
  assert.deepEqual(Array.from(ctx.visibleMixPhotos(), p => p.id), [PID2]);
  for (let i = 0; i < 8; i += 1) {
    assert.equal(ctx.maybeRenderMixFeedCard(i % 2 === 0, false), true);
    assert.match(els.get("deck").innerHTML, new RegExp(`data-photo-id="${PID2}"`));
  }
  poll(ctx, [photoRow(PID1, { hidden: true }), photoRow(PID2, { hidden: true })]);
  assert.equal(ctx.maybeRenderMixFeedCard(true, false), false);

  ctx.openMixSheet();
  const body = els.get("mixSheetBody").innerHTML;
  assert.match(body, /2 photos · 2 hidden · Stored privately on your server/);
  assert.equal((body.match(/class="mix-photo-tile is-hidden"/g) || []).length, 2);
  assert.match(body, /alt="Photo 1, hidden"[^>]*><span class="mix-photo-flag" aria-hidden="true">Hidden<\/span><button class="mix-photo-del"/);
  assert.match(body, /Every photo here is hidden\. Add one below so photos appear when caught up\./);
});

test("Don't show this photo again stores one photo vote, hides it at once, and Undo stores clear", async () => {
  const { ctx, els, calls } = loadPhotoMixEnv();
  const toasts = [];
  ctx.toast = (msg, action, ms) => toasts.push({ msg, action, ms });
  let rerenders = 0;
  ctx.isFamilyCardShown = () => true;
  ctx.renderEmptyFamilyCard = () => { rerenders += 1; ctx.maybeRenderMixFeedCard(true, true); };
  ctx.ingestQueueZeroMix({ balance: 0, news: 0, photos: 100 }, []);
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  const deck = els.get("deck");
  deck.querySelector = sel => {
    const id = (deck.innerHTML.match(/data-photo-id="(\d{24})"/) || [])[1];
    return sel === ".qz-photo-card" && id ? { getAttribute: () => id } : null;
  };
  ctx.maybeRenderMixFeedCard(true, false);
  const shown = deck.innerHTML.match(/data-photo-id="(\d{24})"/)[1];
  const other = shown === PID1 ? PID2 : PID1;
  const before = ctx.mixPhotoReadMark(); // a poll already in flight when the user taps

  assert.equal(await ctx.hideMixPhoto(shown), true);
  assert.deepEqual(calls.map(c => [c.url, c.method, c.body]), [["/api/feed-vote", "POST", { item_id: shown, kind: "photo", vote: "down" }]]);
  assert.equal(rerenders, 1);
  assert.match(deck.innerHTML, new RegExp(`data-photo-id="${other}"`));
  assert.deepEqual(Array.from(ctx.visibleMixPhotos(), p => p.id), [other]);
  assert.equal(toasts.length, 1);
  assert.equal(toasts[0].msg, "Hidden. Won't show again.");
  assert.equal(typeof toasts[0].action, "function");
  // A poll that started before the vote cannot show it again, even though it says hidden:false.
  ctx.ingestMixPhotos([photoRow(PID1), photoRow(PID2)], { live: true, read: before });
  assert.deepEqual(Array.from(ctx.visibleMixPhotos(), p => p.id), [other]);

  // Undo: the photo is back on the card once a read started after the clear says hidden:false.
  ctx.loadState = async () => poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  ctx.showMixPhotoSlot = () => ctx.renderMixPhotoQueueZero(false, true);
  assert.equal(await toasts[0].action(), true);
  assert.deepEqual(calls.at(-1).body, { item_id: shown, kind: "photo", vote: "clear" });
  assert.match(deck.innerHTML, new RegExp(`data-photo-id="${shown}"`));
  assert.equal(ctx.visibleMixPhotos().length, 2);

  // Refused or failed: unconfirmed, so it stays hidden (no Undo) until a live row for this sign-in decides.
  const failing = loadPhotoMixEnv(async () => ({ ok: false, status: 400, json: async () => ({ error: "unknown item_id" }) }));
  poll(failing.ctx, [photoRow(PID1)]);
  assert.equal(await failing.ctx.hideMixPhoto(PID1), false);
  assert.equal(failing.ctx.visibleMixPhotos().length, 0);
  assert.deepEqual(failing.toasts, ["Couldn't confirm. Hidden until Steer answers."]);
  poll(failing.ctx, [photoRow(PID1, { hidden: false })]);
  assert.equal(failing.ctx.visibleMixPhotos().length, 1, "the server says it was not stored");
  assert.equal(await failing.ctx.hideMixPhoto("not-a-photo"), false);
});

test("Security: Hide and Undo send nothing while the deck is read-only", async () => {
  const { ctx, calls } = loadPhotoMixEnv();
  const toasts = [];
  ctx.toast = (msg, action) => toasts.push({ msg, action });
  let readOnly = true;
  ctx.steerReadOnly = (quiet) => { if (readOnly && !quiet) toasts.push({ msg: "Waiting for Steer…" }); return readOnly; };
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  assert.equal(await ctx.hideMixPhoto(PID1), false);
  assert.deepEqual(calls, []);
  assert.equal(ctx.visibleMixPhotos().length, 2);
  assert.deepEqual(toasts.map(t => t.msg), ["Waiting for Steer…"]);
  readOnly = false;
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  const undo = toasts.at(-1).action;
  readOnly = true;
  assert.equal(await undo(), false);
  assert.equal(calls.length, 1);
  assert.deepEqual(Array.from(ctx.visibleMixPhotos(), p => p.id), [PID2]);
});

test("Security: a reply or Undo from an earlier sign-in is dropped and sends nothing", async () => {
  let release;
  const calls = [];
  const env = loadPhotoMixEnv(async (url, opts) => {
    const body = JSON.parse(opts.body);
    calls.push(body);
    if (calls.length === 1) await new Promise(r => { release = r; });
    return photoAck(body);
  });
  const { ctx } = env;
  const toasts = [];
  ctx.toast = (msg, action) => toasts.push({ msg, action });
  let gen = 0;
  ctx.getOfflineAuthGeneration = () => gen;
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  const pending = ctx.hideMixPhoto(PID1);
  await new Promise(setImmediate);
  gen = 1; // signed out and back in while the vote was in flight
  release();
  assert.equal(await pending, false);
  assert.deepEqual(toasts, [], "no toast and no Undo for a reply from an earlier sign-in");
  assert.deepEqual(Array.from(ctx.visibleMixPhotos()), [], "nothing read under the earlier sign-in counts now");
  poll(ctx, [photoRow(PID1, { hidden: true }), photoRow(PID2)]); // this sign-in's own live read
  assert.deepEqual(Array.from(ctx.visibleMixPhotos(), p => p.id), [PID2]);

  assert.equal(await ctx.hideMixPhoto(PID2), true);
  const undo = toasts.at(-1).action;
  gen = 2;
  assert.equal(await undo(), false);
  assert.deepEqual(calls.map(c => c.vote), ["down", "down"]);
  // The epoch counts as the sign-in too.
  let epoch = "a";
  ctx.steerAuthEpoch = () => epoch;
  poll(ctx, [photoRow(PID1), photoRow(PID2, { hidden: true })]);
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  epoch = "b";
  assert.equal(await toasts.at(-1).action(), false);
  assert.equal(calls.length, 3);
});

test("Security: only the server's exact acknowledgement counts; anything else is reconciled, never promised", async () => {
  const replies = [];
  const env = loadPhotoMixEnv(async (url, opts) => replies.shift()(JSON.parse(opts.body)));
  const { ctx } = env;
  const toasts = [];
  let reconciles = 0;
  ctx.toast = (msg, action) => toasts.push({ msg, action });
  ctx.loadState = async () => { reconciles += 1; };
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  const html = () => ({ ok: true, status: 200, json: async () => { throw new SyntaxError("Unexpected token <"); } });
  const wrongId = body => ({ ok: true, status: 200, json: async () => ({ ok: true, item_id: PID2, kind: "photo", vote: body.vote, hidden: true }) });
  const noBody = () => ({ ok: true, status: 204, json: async () => { throw new SyntaxError("empty"); } });
  for (const reply of [html, wrongId, noBody]) {
    replies.push(reply);
    assert.equal(await ctx.hideMixPhoto(PID1), false);
    assert.equal(toasts.at(-1).msg, "Couldn't confirm. Hidden until Steer answers.");
    assert.equal(toasts.at(-1).action, undefined);
    assert.deepEqual(Array.from(ctx.visibleMixPhotos(), p => p.id), [PID2]);
  }
  assert.equal(reconciles, 3);
  replies.push(photoAck, noBody);
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  assert.equal(await toasts.at(-1).action(), false, "a 204 to clear is not an Undo");
  assert.equal(toasts.at(-1).msg, "Couldn't undo. The photo stays hidden.");
  assert.deepEqual(Array.from(ctx.visibleMixPhotos(), p => p.id), [PID2]);
  // The reconcile has the last word: the server says the clear did land.
  ctx.loadState = async () => { poll(ctx, [photoRow(PID1, { hidden: false }), photoRow(PID2)]); };
  replies.push(photoAck, noBody);
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  await toasts.at(-1).action();
  await new Promise(setImmediate);
  assert.equal(ctx.visibleMixPhotos().length, 2);
});

test("Security: a switch to another confirmed session (no 401) drops a held Hide reply and an offered Undo", async () => {
  let release;
  const calls = [];
  const { ctx } = loadPhotoMixEnv(async (url, opts) => {
    const body = JSON.parse(opts.body);
    calls.push(body);
    if (calls.length === 1) await new Promise(r => { release = r; });
    return photoAck(body);
  });
  const toasts = [];
  ctx.toast = (msg, action) => toasts.push({ msg, action });
  let session = "aaaaaaaaaaaaaaaa", stored = "aaaaaaaaaaaaaaaa";
  ctx.confirmedSession = () => session;
  ctx.localStorage = { getItem: k => (k === "steer_session_v1" ? stored : null), setItem() {} };
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);

  const held = ctx.hideMixPhoto(PID1);
  await new Promise(setImmediate);
  session = stored = "bbbbbbbbbbbbbbbb"; // loadState confirmed session B; nothing answered 401
  release();
  assert.equal(await held, false);
  assert.deepEqual(toasts, []);
  assert.deepEqual(Array.from(ctx.visibleMixPhotos()), [], "A's reads and votes say nothing for B");

  session = stored = "aaaaaaaaaaaaaaaa";
  assert.equal(await ctx.hideMixPhoto(PID2), true);
  const undoFromA = toasts.at(-1).action;
  session = stored = "bbbbbbbbbbbbbbbb";
  assert.equal(await undoFromA(), false);
  assert.deepEqual(calls.map(c => c.vote), ["down", "down"], "A's Undo sent nothing under B");
  // Another tab confirming a different session for the device counts too.
  session = stored = "aaaaaaaaaaaaaaaa";
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  stored = "cccccccccccccccc";
  assert.equal(await toasts.at(-1).action(), false);
  assert.equal(calls.length, 3);
});

test("Security: an unconfirmed Undo keeps the photo hidden until a live answer for the same session; snapshots never settle it", async () => {
  const replies = [];
  const { ctx } = loadPhotoMixEnv(async (url, opts) => replies.shift()(JSON.parse(opts.body)));
  const toasts = [];
  ctx.toast = (msg, action) => toasts.push({ msg, action });
  let session = "aaaaaaaaaaaaaaaa";
  ctx.confirmedSession = () => session;
  ctx.localStorage = { getItem: k => (k === "steer_session_v1" ? session : null), setItem() {} }; // rememberSession stores it
  const snapshot = [photoRow(PID1, { hidden: false }), photoRow(PID2)]; // an older stored deck
  let stateAnswer = () => ctx.ingestMixPhotos(snapshot); // the network failed: hydrateOffline paints the cache
  ctx.loadState = async () => stateAnswer();
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  const noBody = () => ({ ok: true, status: 204, json: async () => { throw new SyntaxError("empty"); } });

  replies.push(photoAck);
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  poll(ctx, [photoRow(PID1, { hidden: true }), photoRow(PID2)]); // the server agrees
  let sentWhileVisible = null;
  replies.push(body => { sentWhileVisible = ctx.visibleMixPhotos().some(p => p.id === PID1); return noBody(body); });
  assert.equal(await toasts.at(-1).action(), false);
  assert.equal(sentWhileVisible, false, "the photo is not shown before the server confirms the clear");
  await new Promise(setImmediate);
  const hiddenNow = () => !ctx.visibleMixPhotos().some(p => p.id === PID1);
  assert.ok(hiddenNow(), "the cached hidden:false paint did not settle the Undo");
  ctx.ingestMixPhotos(snapshot);
  assert.ok(hiddenNow());
  session = "bbbbbbbbbbbbbbbb";
  poll(ctx, [photoRow(PID1, { hidden: false }), photoRow(PID2)]);
  assert.ok(!hiddenNow(), "B's own live row decides for B");
  session = "aaaaaaaaaaaaaaaa";
  assert.ok(hiddenNow(), "B's read does not settle A's uncertain Undo");
  poll(ctx, [photoRow(PID1, { hidden: null }), photoRow(PID2)]);
  assert.ok(hiddenNow(), "an unreadable vote does not settle it");
  poll(ctx, [photoRow(PID1, { hidden: false }), photoRow(PID2)]);
  assert.ok(!hiddenNow(), "the live answer for the same session decides: the clear did land");

  // Without any Undo, a stored snapshot never brings back what the last live answer hid.
  poll(ctx, [photoRow(PID1, { hidden: true }), photoRow(PID2)]);
  ctx.ingestMixPhotos(snapshot);
  assert.ok(hiddenNow());
});

test("Security r3: a fresh Hide sends nothing while the page and device name different sessions", async () => {
  const { ctx, calls } = loadPhotoMixEnv();
  const toasts = [];
  ctx.toast = (msg, action) => toasts.push({ msg, action });
  let stored = "aaaaaaaaaaaaaaaa";
  ctx.steerSession = "aaaaaaaaaaaaaaaa"; // this page confirmed A and read its photos
  ctx.localStorage = { getItem: k => (k === "steer_session_v1" ? stored : null), setItem() {} };
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  assert.equal(ctx.visibleMixPhotos().length, 2);
  stored = "bbbbbbbbbbbbbbbb"; // another tab has since confirmed B for the device, with no 401 here
  assert.equal(await ctx.hideMixPhoto(PID1), false);
  assert.deepEqual(calls, []);
  assert.deepEqual(toasts.map(t => [t.msg, t.action]), [["Sign-in changed. Reload Steer to continue.", undefined]]);
  assert.equal(ctx.visibleMixPhotos().length, 0, "a page whose session the device no longer stores shows no photo");
  ctx.steerSession = "bbbbbbbbbbbbbbbb"; // the page confirms B
  poll(ctx, [photoRow(PID1), photoRow(PID2)]); // B's own read
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  assert.equal(calls.length, 1);
  // An Undo offered under B is refused the moment the device moves on again.
  stored = "cccccccccccccccc";
  assert.equal(await toasts.at(-1).action(), false);
  assert.equal(calls.length, 1);
});

test("Security r3: a live list that omits the photo resolves nothing; only a same-session boolean row does", async () => {
  const replies = [];
  const { ctx } = loadPhotoMixEnv(async (url, opts) => replies.shift()(JSON.parse(opts.body)));
  const toasts = [];
  ctx.toast = (msg, action) => toasts.push({ msg, action });
  let session = "aaaaaaaaaaaaaaaa";
  ctx.confirmedSession = () => session;
  ctx.localStorage = { getItem: k => (k === "steer_session_v1" ? session : null), setItem() {} }; // rememberSession stores it
  ctx.loadState = async () => {};
  const cache = [photoRow(PID1, { hidden: false }), photoRow(PID2)];
  const hidden = () => !ctx.visibleMixPhotos().some(p => p.id === PID1);
  const noBody = () => ({ ok: true, status: 204, json: async () => { throw new SyntaxError("empty"); } });
  poll(ctx, cache);

  replies.push(photoAck, noBody);
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  assert.equal(await toasts.at(-1).action(), false); // 204 to clear: unconfirmed
  ctx.ingestMixPhotos(cache);
  assert.ok(hidden());
  poll(ctx, []); // a live list that omits the photo
  ctx.ingestMixPhotos(cache); // the identical old cache replayed
  assert.ok(hidden(), "omission did not resolve the unconfirmed Undo");
  poll(ctx, [photoRow(PID2)]);
  poll(ctx, [photoRow(PID1, { hidden: null })]);
  ctx.ingestMixPhotos(cache);
  assert.ok(hidden());
  poll(ctx, [photoRow(PID1, { hidden: true })]); // same session, explicit: still hidden
  ctx.ingestMixPhotos(cache);
  assert.ok(hidden(), "and a later cache cannot undo that answer");

  // A confirmed Hide followed by an omission and an old cache stays hidden too.
  poll(ctx, [photoRow(PID1, { hidden: false }), photoRow(PID2)]);
  assert.ok(!hidden());
  replies.push(photoAck);
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  poll(ctx, [photoRow(PID2)]);
  ctx.ingestMixPhotos(cache);
  assert.ok(hidden());
});

test("Security r4: one sign-in's confirmed Undo never overrides another sign-in's live hidden:true", async () => {
  const { ctx } = loadPhotoMixEnv();
  const toasts = [];
  ctx.toast = (msg, action) => toasts.push({ msg, action });
  let session = "aaaaaaaaaaaaaaaa";
  ctx.confirmedSession = () => session;
  ctx.localStorage = { getItem: k => (k === "steer_session_v1" ? session : null), setItem() {} }; // rememberSession stores it
  ctx.loadState = async () => {}; // A's refresh after the clear has not come back yet
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  assert.equal(await toasts.at(-1).action(), true); // A: confirmed clear
  assert.deepEqual(Array.from(ctx.visibleMixPhotos(), p => p.id), [PID2], "back only after A reads it");
  session = "bbbbbbbbbbbbbbbb"; // switched before A's matching live row arrived
  poll(ctx, [photoRow(PID1, { hidden: true }), photoRow(PID2)]);
  assert.deepEqual(Array.from(ctx.visibleMixPhotos(), p => p.id), [PID2], "B's own live hidden:true keeps it out");
  session = "aaaaaaaaaaaaaaaa";
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  assert.equal(ctx.visibleMixPhotos().length, 2, "A's own later read decides for A");
});

test("Security r4: a pending clear stays out, and only a read started after an uncertain vote can settle it", async () => {
  const replies = [];
  const { ctx } = loadPhotoMixEnv(async (url, opts) => replies.shift()(JSON.parse(opts.body)));
  const toasts = [];
  ctx.toast = (msg, action) => toasts.push({ msg, action });
  ctx.loadState = async () => {};
  const noBody = () => ({ ok: true, status: 204, json: async () => { throw new SyntaxError("empty"); } });
  const shown = () => ctx.visibleMixPhotos().some(p => p.id === PID1);
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);

  replies.push(photoAck);
  assert.equal(await ctx.hideMixPhoto(PID1), true);
  poll(ctx, [photoRow(PID1, { hidden: true }), photoRow(PID2)]);
  let release;
  replies.push(body => new Promise(r => { release = () => r(noBody(body)); }));
  const undo = toasts.at(-1).action();
  await new Promise(setImmediate);
  poll(ctx, [photoRow(PID1), photoRow(PID2)]); // a live false while the clear is still pending
  assert.equal(shown(), false, "pending clear stays out");
  release();
  assert.equal(await undo, false); // 204: unconfirmed
  assert.equal(shown(), false, "the read during the pending clear predates its outcome");
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  assert.equal(shown(), true, "a read started after the outcome decides");

  // A poll started before an uncertain Hide and delivered after its 204 cannot settle it.
  const early = ctx.mixPhotoReadMark();
  replies.push(noBody);
  assert.equal(await ctx.hideMixPhoto(PID1), false);
  ctx.ingestMixPhotos([photoRow(PID1), photoRow(PID2)], { live: true, read: early });
  assert.equal(shown(), false);
  poll(ctx, [photoRow(PID1, { hidden: true }), photoRow(PID2)]);
  assert.equal(shown(), false);
  poll(ctx, [photoRow(PID1), photoRow(PID2)]);
  assert.equal(shown(), true);
});

test("Security r4: a live hidden:null stays unknown for cached paints until a fresh boolean arrives", () => {
  const { ctx } = loadPhotoMixEnv();
  const cache = [photoRow(PID1), photoRow(PID2)];
  const shown = () => ctx.visibleMixPhotos().some(p => p.id === PID1);
  poll(ctx, cache);
  assert.equal(shown(), true);
  poll(ctx, [photoRow(PID1, { hidden: null }), photoRow(PID2)]);
  assert.equal(shown(), false);
  ctx.ingestMixPhotos(cache);
  assert.equal(shown(), false, "a cached false never re-exposes an unknown photo");
  ctx.ingestMixPhotos([photoRow(PID1), photoRow(PID2)], { live: true, read: 0 }); // the boot answer, started earlier
  assert.equal(shown(), false, "a read started before the newest one is ignored");
  poll(ctx, cache);
  assert.equal(shown(), true);
});

test("Security: a photo whose hidden state is unknown stays out of rotation", () => {
  const { ctx, els } = loadPhotoMixEnv();
  ctx.ingestQueueZeroMix({ balance: 0, news: 0, photos: 100 }, []);
  poll(ctx, [photoRow(PID1, { hidden: null }), photoRow(PID2, { hidden: undefined })]);
  assert.deepEqual(Array.from(ctx.visibleMixPhotos()), []);
  assert.equal(ctx.maybeRenderMixFeedCard(true, false), false);
  poll(ctx, [photoRow(PID1, { hidden: null }), photoRow(PID2, { hidden: false })]);
  for (let i = 0; i < 6; i += 1) {
    assert.equal(ctx.maybeRenderMixFeedCard(true, false), true);
    assert.match(els.get("deck").innerHTML, new RegExp(`data-photo-id="${PID2}"`));
  }
});

test("A photo that fails to load is replaced by a Balance quote, never a broken image", () => {
  const { ctx, els } = loadPhotoMixEnv();
  let renders = 0;
  ctx.isFamilyCardShown = () => true;
  ctx.renderEmptyFamilyCard = () => { renders += 1; assert.equal(ctx.maybeRenderMixFeedCard(false, false), false); };
  ctx.ingestQueueZeroMix({ balance: 50, news: 0, photos: 50 }, []);
  poll(ctx, [photoRow(PID1)]);
  const deck = els.get("deck");
  const img = makeEl("img");
  deck.querySelector = sel => (sel === ".qz-photo-img" ? img
    : (sel === ".qz-photo-card" && deck.innerHTML.includes("qz-photo-card") ? { getAttribute: () => PID1 } : null));
  ctx.Math = Object.create(Math, { random: { value: () => 0.99 } });
  assert.equal(ctx.maybeRenderMixFeedCard(true, false), true);
  assert.match(deck.innerHTML, /qz-photo-card/);
  ctx.onMixPhotoLoadError(PID1);
  assert.equal(renders, 1);
  assert.equal(ctx.visibleMixPhotos().length, 0);
});

test("Quote thumbs-up records the vote and the quote stays on screen", async () => {
  const { ctx, els, calls } = loadPhotoMixEnv();
  const app = read("static/js/app.js");
  const fn = name => {
    const m = app.match(new RegExp(`(?:async )?function ${name}\\([\\s\\S]*?\\n\\}`));
    assert.ok(m, `expected ${name} in app.js`);
    return m[0];
  };
  const scheduled = [];
  ctx.setTimeout = (cb, ms) => scheduled.push(ms);
  ctx.ingestQueueZeroMix({ balance: 100, news: 0, photos: 0 }, []);
  vm.runInContext(`let familyNotes = [{ id: "bal-1", text: "Take a breath." }, { id: "bal-2", text: "Go outside." }];
    let currentFamilyNote = null, currentClearBrow = null, balanceDeckTotal = 2;
    const balanceSuppressed = new Set(), balanceUpvoted = new Set();
    const FAMILY_SEEN_KEY = "seen", CLEAR_BROW_SEEN_KEY = "brow", ALL_CLEAR_BROWS = ["Nothing waiting on you"], BALANCE_CAUGHT_UP = "x";
    ${["visibleFamilyNotes", "pickNextFamilyNote", "pickNextClearBrow", "renderEmptyFamilyCard", "postBalanceVote", "balanceUpvote", "_markBalanceUp"].map(fn).join("\n")}`, ctx);
  const deck = els.get("deck");
  ctx.renderEmptyFamilyCard(true, false);
  const cardId = deck.innerHTML.match(/data-card-id="(bal-\d)"/)[1];
  assert.match(deck.innerHTML, /class="empty-act empty-up" type="button" aria-label="More like this" title="More like this" aria-pressed="false"/);
  const btn = makeEl("up");
  btn.classList.toggle = (c, on) => (on ? btn.classList.add(c) : btn.classList.remove(c));
  await ctx.balanceUpvote(btn);
  assert.deepEqual(calls.map(c => c.body), [{ card_id: cardId, vote: "up" }]);
  assert.deepEqual(scheduled, []);
  assert.equal(btn.classList.contains("is-voted"), true);
  assert.equal(btn.getAttribute("aria-pressed"), "true");
  // The next state poll redraws the same quote, still marked as liked; a second tap sends nothing.
  ctx.renderEmptyFamilyCard(false, false);
  assert.match(deck.innerHTML, new RegExp(`data-card-id="${cardId}"`));
  assert.match(deck.innerHTML, /class="empty-act empty-up is-voted"[^>]*aria-pressed="true"/);
  await ctx.balanceUpvote(btn);
  assert.equal(calls.length, 1);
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
    return { width: 0, height: 0, getContext: () => ({ fillRect() {}, drawImage: (...args) => drawn.push(args.slice(1)) }),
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
  assert.ok(encoded.every(args => JSON.stringify(args) === '["image/jpeg",0.82]'));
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
  ctx.document.createElement = () => ({ getContext: () => ({ fillRect() {}, drawImage() {} }),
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
  ctx.document.createElement = () => ({ getContext: () => ({ fillRect() {}, drawImage() {} }),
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
