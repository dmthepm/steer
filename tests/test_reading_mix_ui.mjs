// Queue-Zero Mix + Clean Reader Sheet PWA tests: weighted roll & Balance fallback,
// Mix strip & dial sheet normalization/save, News card in .empty frame, and XSS-safe markdown reader.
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
  const listeners = new Map();
  return {
    id, innerHTML: "", value: "", hidden: id === "mixSheet", style: {}, attrs, focused: 0, listeners,
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle: (c, force) => (force === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (force ? classes.add(c) : classes.delete(c))),
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    focus() { this.focused += 1; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type, ev = {}) {
      for (const fn of listeners.get(type) || []) fn(ev);
    },
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}

function loadMixEnv({ fetchImpl, withEdgeSwipe = false, withSettings = false } = {}) {
  const els = new Map([
    "deck", "mixSheet", "mixSheetPanel", "mixSheetBody", "readerPage", "readerScroll",
    "settingsSheet", "settingsPanel", "settingsBody", "setMixRow", "setMixSummary", "setMixBar",
  ].map((id) => [id, makeEl(id)]));
  const store = new Map();
  const posts = [];
  const toasts = [];
  const docListeners = new Map();
  const winListeners = new Map();
  let overflowSyncs = 0;
  let emptyRenders = 0;
  const reg = (map) => (type, fn) => {
    if (!map.has(type)) map.set(type, []);
    map.get(type).push(fn);
  };
  const fire = (map, type, ev = {}) => {
    for (const fn of map.get(type) || []) fn(ev);
  };

  const ctx = {
    console, URL, JSON, Math, Date, Set, Map, Number, String, Array, Object, Promise, setTimeout,
    STEER_CONFIG: { demo_mode: true, app_name: "Steer" },
    localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) },
    window: { addEventListener: reg(winListeners) },
    document: {
      documentElement: makeEl("html"),
      getElementById: (id) => els.get(id) || null,
      querySelector: (sel) => (sel === "#readerPage .rdr-inner" ? els.get("rdrInner") || null : null),
      querySelectorAll: () => [],
      addEventListener: reg(docListeners),
    },
    fetch: fetchImpl || (async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      posts.push({ url, body });
      if (url === "/api/mix") return { ok: true, status: 200, json: async () => ({ ok: true, mix: body }) };
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }),
    toast: (m) => toasts.push(m),
    triggerHaptic() {},
    _syncBodyOverflow: () => { overflowSyncs += 1; },
    renderQuietPulseStrip: () => '<div class="quiet-strip-stub"></div>',
    visibleFamilyNotes: () => [{ id: "bal-1", text: "Step outside for five minutes.", author: "House note" }],
    isFamilyCardShown: () => true,
    renderEmptyFamilyCard: () => { emptyRenders += 1; },
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/ui_helpers.js"), ctx, { filename: "ui_helpers.js" });
  if (withEdgeSwipe) {
    const detailSrc = read("static/js/detail.js");
    const m = detailSrc.match(/function bindEdgeSwipeBack\([\s\S]*?\n\}/);
    assert.ok(m, "expected bindEdgeSwipeBack in detail.js");
    vm.runInContext(m[0], ctx, { filename: "detail_swipe.js" });
  }
  vm.runInContext(read("static/js/mix_photos.js"), ctx, { filename: "mix_photos.js" });
  vm.runInContext(read("static/js/reading_mix.js"), ctx, { filename: "reading_mix.js" });
  if (withSettings) {
    vm.runInContext(read("static/js/settings.js"), ctx, { filename: "settings.js" });
  }
  ctx.toast = (m) => toasts.push(m);
  ctx.triggerHaptic = () => {};
  return {
    ctx, els, posts, toasts, store,
    fireDoc: (t, ev) => fire(docListeners, t, ev),
    fireWin: (t, ev) => fire(winListeners, t, ev),
    getOverflowSyncs: () => overflowSyncs,
    getEmptyRenders: () => emptyRenders,
  };
}

const SAMPLE_NEWS = [
  {
    id: "story-1", kind: "news", title: "How one town rebuilt main street", source: "Field Notes",
    url: "https://example.org/main-street", teaser: "Two blocks went car-free.",
    body_md: "## What changed\n\nFirst paragraph with **bold** and *italic* and `code`.\n\n> People lingered twice as long.\n\n- Point one\n- Point two\n\n[Read report](https://example.org/report)",
    published_at: new Date(Date.now() - 2 * 3600e3).toISOString(), read_min: 6, seen: false, vote: null,
  },
  {
    id: "story-2", kind: "news", title: "Quiet tools outlast dashboards", source: "Craft Dispatch",
    url: "https://example.org/quiet-tools", teaser: "Respect attention.",
    body_md: "Paragraph body.", published_at: new Date(Date.now() - 5 * 3600e3).toISOString(), read_min: 4, seen: true, vote: null,
  },
];

test("weighted percentage roll respects weights without cap-of-3 and falls back to Balance when pool is empty", () => {
  const { ctx } = loadMixEnv();
  const pools = { balance: [{ id: "b1" }], news: SAMPLE_NEWS, photos: [] };
  const mix = { balance: 70, news: 30, photos: 0 };

  assert.equal(ctx.rollQueueZeroSlot(mix, pools, () => 0.0), "balance");
  assert.equal(ctx.rollQueueZeroSlot(mix, pools, () => 0.69), "balance");
  assert.equal(ctx.rollQueueZeroSlot(mix, pools, () => 0.70), "news");
  assert.equal(ctx.rollQueueZeroSlot(mix, pools, () => 0.99), "news");

  // No cap of 3: rolling news 10 times in a row keeps rolling news cleanly
  for (let i = 0; i < 10; i++) {
    assert.equal(ctx.rollQueueZeroSlot({ balance: 0, news: 100, photos: 0 }, pools, () => 0.5), "news");
  }

  // Empty news pool auto-falls back to Balance
  assert.equal(ctx.rollQueueZeroSlot({ balance: 20, news: 80, photos: 0 }, { balance: [{ id: "b1" }], news: [], photos: [] }, () => 0.9), "balance");
  // Empty photos pool auto-falls back to Balance
  assert.equal(ctx.rollQueueZeroSlot({ balance: 50, news: 0, photos: 50 }, { balance: [{ id: "b1" }], news: [], photos: [] }, () => 0.9), "balance");
});

test("normalizeMixWeights always sums cleanly to 100 across 0..100 adjustments", () => {
  const { ctx } = loadMixEnv();
  const plain = (o) => JSON.parse(JSON.stringify(o));
  let m = { balance: 70, news: 30, photos: 0 };
  m = ctx.normalizeMixWeights(m, "news", 50);
  assert.deepEqual(plain(m), { balance: 50, news: 50, photos: 0 });
  m = ctx.normalizeMixWeights(m, "photos", 20);
  assert.equal(m.balance + m.news + m.photos, 100);
  assert.equal(m.photos, 20);
  m = ctx.normalizeMixWeights(m, "balance", 100);
  assert.deepEqual(plain(m), { balance: 100, news: 0, photos: 0 });
  m = ctx.normalizeMixWeights(m, "news", 25);
  assert.deepEqual(plain(m), { balance: 75, news: 25, photos: 0 });
});

test("D332: Home Queue-Zero hides Mix strip completely while Settings renders Queue-Zero Mix row and saves via POST /api/mix", async () => {
  const { ctx, els, posts, toasts } = loadMixEnv({ withSettings: true });
  // Home Queue-Zero News card renders WITHOUT any Mix strip
  ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, SAMPLE_NEWS);
  const rendered = ctx.maybeRenderMixFeedCard(true, false);
  assert.equal(rendered, true);
  const html = els.get("deck").innerHTML;

  assert.doesNotMatch(html, /id="qzMixStrip"|class="qz-mix-strip"/);
  assert.doesNotMatch(read("static/js/app.js"), /queueZeroMixStripHtml/);

  // Shared .empty frame with tappable card, quiet cue, compact ↗ link, and NO chunky primary Read button
  assert.match(html, /class="empty qz-news-card"/);
  assert.match(html, /data-feed-id="story-1"/);
  assert.match(html, /role="button" tabindex="0"/);
  assert.match(html, /NEWS · .* · 6 MIN READ/);
  assert.match(html, /How one town rebuilt main street/);
  assert.match(html, /Tap to read/);
  assert.doesNotMatch(html, /Read clean article|qz-read-btn|reader-open-btn/);
  assert.match(html, /class="qz-ext-btn" href="https:\/\/example\.org\/main-street" target="_blank" rel="noopener noreferrer"[^>]*onclick="event\.stopPropagation\(\)"/);
  assert.match(html, /onclick="event\.stopPropagation\(\);feedVote\(this\.dataset\.feedId,this\.dataset\.vote,this\)"/);

  // Settings renders plain-English When caught up / Empty-deck mix row with live split and onclick="openMixSheet()"
  const settingsHtml = ctx.renderSettingsBodyHtml();
  assert.match(settingsHtml, /id="setMixSec"/);
  assert.match(settingsHtml, /id="setMixRow"[^>]*onclick="openMixSheet\(\)"/);
  assert.match(settingsHtml, /When caught up/);
  assert.match(settingsHtml, /Empty-deck mix/);
  assert.match(settingsHtml, /100%<\/strong> Reading/);

  // Opening Mix dial sheet from Settings, stepping News down by 30%, and saving POSTs /api/mix and updates Settings row
  ctx.openMixSheet();
  assert.equal(els.get("mixSheet").hidden, false);
  ctx.stepMixWeight("news", -30);
  await ctx.saveQueueZeroMix();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, "/api/mix");
  assert.deepEqual(posts[0].body, { balance: 30, news: 70, photos: 0 });
  assert.equal(els.get("mixSheet").hidden, true);
  assert.match(els.get("setMixSummary").innerHTML, /30%<\/strong> Balance · <strong class="qz-v-news">70%<\/strong> Reading/);
  assert.match(toasts[0], /Mix saved/);
});

test("Clean Reader markdown renderer escapes all HTML/XSS and blocks unsafe URL schemes", () => {
  const { ctx, els, posts } = loadMixEnv();
  const nasty = [
    "# Title <script>alert(1)</script>",
    "",
    'Intro with <img src=x onerror=alert(1)> and [bad](javascript:alert(1)) and [data](data:text/html,<b>x</b>) and [good](https://example.org/ok?a=1&b=2).',
    "",
    "> Quote <b>escaped</b>",
    "",
    "- Bullet **strong** and `code`",
  ].join("\n");

  const mdHtml = ctx.renderReaderMarkdown(nasty);
  assert.doesNotMatch(mdHtml, /<script|<img|<[^>]+onerror=|href="javascript:|href="data:/i);
  assert.match(mdHtml, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(mdHtml, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.match(mdHtml, /<a class="rdr-link" href="https:\/\/example\.org\/ok\?a=1&amp;b=2" target="_blank" rel="noopener noreferrer">good<\/a>/);
  assert.match(mdHtml, /<blockquote class="rdr-quote">/);
  assert.match(mdHtml, /<ul class="rdr-list"><li>Bullet <strong>strong<\/strong> and <code class="rdr-code">code<\/code><\/li><\/ul>/);

  // Opening Reader sheet marks seen and renders full-screen reader
  ctx.ingestQueueZeroMix({ balance: 70, news: 30, photos: 0 }, SAMPLE_NEWS);
  ctx.openReaderSheet("story-1");
  assert.equal(els.get("readerPage").classList.contains("open"), true);
  assert.match(els.get("readerPage").innerHTML, /READER · 6M/);
  assert.match(els.get("readerPage").innerHTML, /What changed/);
  assert.equal(posts.some((p) => p.url === "/api/feed-vote" && p.body.vote === "seen" && p.body.item_id === "story-1"), true);

  // Aa toggle cycles size and persists
  const rdrInner = makeEl("rdrInner");
  els.set("rdrInner", rdrInner);
  ctx.cycleReaderSize();
  assert.equal(rdrInner.getAttribute("data-size"), "lg");

  // Closing Reader sheet removes .open cleanly
  ctx.closeReaderSheet();
  assert.equal(els.get("readerPage").classList.contains("open"), false);
});

test("Clean Reader inline tokenizer keeps href attributes untouched by backticks/emphasis and safeFeedUrl aligns with server", () => {
  const { ctx } = loadMixEnv();
  const md = "See [link](https://example.com/p?q=`x`&a=*b*) and `code *raw*` plus **bold** and *italic*.";
  const html = ctx.renderReaderMarkdown(md);

  // Extract the generated anchor href and confirm ZERO markup or broken quotes leaked into href
  const m = html.match(/<a class="rdr-link" href="([^"]+)" target="_blank" rel="noopener noreferrer">([^<]+)<\/a>/);
  assert.ok(m, `expected intact anchor in: ${html}`);
  assert.equal(m[2], "link");
  assert.doesNotMatch(m[1], /<code|<em|&lt;code|&lt;em|"/);
  assert.match(m[1], /^https:\/\/example\.com\/p\?q=(?:%60|`)[x](?:%60|`)&amp;a=\*b\*$/);
  // Surrounding code/bold/italic still render properly
  assert.match(html, /<code class="rdr-code">code \*raw\*<\/code>/);
  assert.match(html, /<strong>bold<\/strong>/);
  assert.match(html, /<em>italic<\/em>/);

  // safeFeedUrl rejects malformed ports, raw/encoded backslashes, missing // authority, and userinfo
  const userinfo = "https://user:pass" + "@" + "example.com/a";
  for (const bad of [
    "https://example.com:99999/x",
    "https://example.com:0/x",
    "https://example.com:abc/x",
    "https://example.com:/x",
    "https://example.com\\evil.com/x",
    "https://example.com/a%5cb",
    "https://example.com/a%5Cb",
    "https:example.com/no-slashes",
    "https:/example.com/one-slash",
    "//example.com/rel",
    userinfo,
  ]) {
    assert.equal(ctx.safeFeedUrl(bad), "", `safeFeedUrl should reject ${bad}`);
  }
  assert.equal(ctx.safeFeedUrl("https://example.com:8443/ok?a=1"), "https://example.com:8443/ok?a=1");
  assert.equal(ctx.safeFeedUrl("http://example.com:80/ok"), "http://example.com/ok");
});

test("D331: tapping News card opens Clean Reader while compact ↗ link, vote buttons, and quiet strip do not", () => {
  const { ctx, els } = loadMixEnv();
  ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, SAMPLE_NEWS);
  ctx.maybeRenderMixFeedCard(true, false);

  const cardEl = { dataset: { feedId: "story-1" }, getAttribute: (k) => (k === "data-feed-id" ? "story-1" : null) };
  const makeTarget = (matchedSel) => ({ closest: (sel) => (matchedSel && sel.split(",").includes(matchedSel) ? {} : null) });

  // Clicking ↗ link, thumbs vote buttons, or quiet pulse strip must NOT open Clean Reader
  for (const ignored of ["a", "button", ".quiet-strip", ".empty-actions", "summary"]) {
    ctx.onNewsCardClick({ target: makeTarget(ignored) }, cardEl);
    assert.equal(els.get("readerPage").classList.contains("open"), false, `click on ${ignored} should not open reader`);
  }

  // Clicking News card body (e.g. title or teaser) opens Clean Reader
  ctx.onNewsCardClick({ target: makeTarget(null) }, cardEl);
  assert.equal(els.get("readerPage").classList.contains("open"), true);
  ctx.closeReaderSheet();
  assert.equal(els.get("readerPage").classList.contains("open"), false);

  // Keyboard Enter/Space on card opens Clean Reader; ignored on child interactive controls
  let prevented = 0;
  ctx.onNewsCardKeydown({ key: "Enter", target: makeTarget("a"), preventDefault: () => { prevented++; } }, cardEl);
  assert.equal(els.get("readerPage").classList.contains("open"), false);
  assert.equal(prevented, 0);

  ctx.onNewsCardKeydown({ key: " ", target: cardEl, preventDefault: () => { prevented++; } }, cardEl);
  assert.equal(els.get("readerPage").classList.contains("open"), true);
  assert.equal(prevented, 1);
});

test("D331: edge-swipe close, interrupted swipe, touchcancel, and visibility/pageshow/blur never leave Reader frozen half-offscreen", () => {
  const { ctx, els, fireDoc, fireWin } = loadMixEnv({ withEdgeSwipe: true });
  ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, SAMPLE_NEWS);
  const rd = els.get("readerPage");

  // 1. Edge-swipe past 85px closes reader AND clears inline transform/transition/dragging so reopen is at X=0
  ctx.openReaderSheet("story-1");
  rd.dispatch("touchstart", { touches: [{ clientX: 10, clientY: 200 }], cancelable: true, preventDefault() {} });
  rd.dispatch("touchmove", { touches: [{ clientX: 205, clientY: 202 }], cancelable: true, preventDefault() {} });
  assert.equal(rd.style.transform, "translateX(195px)");
  assert.equal(rd.classList.contains("dragging"), true);
  rd.dispatch("touchend", {});
  assert.equal(rd.classList.contains("open"), false);
  assert.equal(rd.classList.contains("dragging"), false);
  assert.equal(rd.style.transform, "");
  assert.equal(rd.style.transition, "");

  // Reopen after edge-swipe close -> clean transform
  ctx.openReaderSheet("story-1");
  assert.equal(rd.classList.contains("open"), true);
  assert.equal(rd.style.transform, "");
  assert.equal(rd.style.transition, "");

  // 2. Interrupted swipe (touchmove without touchend) + visibilitychange resets transform cleanly
  rd.dispatch("touchstart", { touches: [{ clientX: 12, clientY: 240 }], cancelable: true, preventDefault() {} });
  rd.dispatch("touchmove", { touches: [{ clientX: 180, clientY: 242 }], cancelable: true, preventDefault() {} });
  assert.equal(rd.style.transform, "translateX(168px)");
  fireDoc("visibilitychange");
  assert.equal(rd.style.transform, "");
  assert.equal(rd.style.transition, "");
  assert.equal(rd.classList.contains("dragging"), false);

  // 3. Interrupted swipe + touchcancel resets transform cleanly
  rd.dispatch("touchstart", { touches: [{ clientX: 8, clientY: 200 }], cancelable: true, preventDefault() {} });
  rd.dispatch("touchmove", { touches: [{ clientX: 150, clientY: 201 }], cancelable: true, preventDefault() {} });
  assert.equal(rd.style.transform, "translateX(142px)");
  rd.dispatch("touchcancel", {});
  assert.equal(rd.style.transform, "");
  assert.equal(rd.classList.contains("dragging"), false);

  // 4. Stale inline transform/transition on pageshow, blur, and openReaderSheet ALWAYS resets to ""
  for (const trigger of [() => fireWin("pageshow"), () => fireWin("blur"), () => ctx.openReaderSheet("story-1")]) {
    rd.style.transform = "translateX(195px)";
    rd.style.transition = "none";
    rd.classList.add("dragging");
    trigger();
    assert.equal(rd.style.transform, "");
    assert.equal(rd.style.transition, "");
    assert.equal(rd.classList.contains("dragging"), false);
  }
});
