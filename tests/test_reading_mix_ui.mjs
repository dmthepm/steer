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
  return {
    id, innerHTML: "", value: "", hidden: id === "mixSheet", style: {}, attrs, focused: 0,
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle: (c, force) => (force === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (force ? classes.add(c) : classes.delete(c))),
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    focus() { this.focused += 1; },
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}

function loadMixEnv({ fetchImpl } = {}) {
  const els = new Map([
    "deck", "mixSheet", "mixSheetPanel", "mixSheetBody", "readerPage", "readerScroll",
  ].map((id) => [id, makeEl(id)]));
  const store = new Map();
  const posts = [];
  const toasts = [];
  let overflowSyncs = 0;
  let emptyRenders = 0;

  const ctx = {
    console, URL, JSON, Math, Date, Set, Map, Number, String, Array, Object, Promise, setTimeout,
    localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) },
    document: {
      getElementById: (id) => els.get(id) || null,
      querySelector: (sel) => (sel === "#readerPage .rdr-inner" ? els.get("rdrInner") || null : null),
      addEventListener() {},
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
  vm.runInContext(read("static/js/reading_mix.js"), ctx, { filename: "reading_mix.js" });
  ctx.toast = (m) => toasts.push(m);
  ctx.triggerHaptic = () => {};
  return { ctx, els, posts, toasts, store, getOverflowSyncs: () => overflowSyncs, getEmptyRenders: () => emptyRenders };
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

test("News card reuses .empty frame, renders quiet 44px Mix strip, prefers unseen stories, and saves Mix via POST /api/mix", async () => {
  const { ctx, els, posts, toasts } = loadMixEnv();
  // Default 100/0/0 with empty feed_items hides Mix strip completely
  assert.equal(ctx.queueZeroMixStripHtml(), "");

  ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, SAMPLE_NEWS);
  const rendered = ctx.maybeRenderMixFeedCard(true, false);
  assert.equal(rendered, true);
  const html = els.get("deck").innerHTML;

  // Mix strip present with 0-anchored bar
  assert.match(html, /id="qzMixStrip"/);
  assert.match(html, /100%<\/strong> News/);
  assert.match(html, /class="qz-mix-bar"/);

  // Shared .empty frame with unseen story-1 first, ink-inverted Read button, safe external link
  assert.match(html, /class="empty qz-news-card"/);
  assert.match(html, /data-feed-id="story-1"/);
  assert.match(html, /NEWS · .* · 6 MIN READ/);
  assert.match(html, /How one town rebuilt main street/);
  assert.match(html, /Read clean article/);
  assert.match(html, /href="https:\/\/example\.org\/main-street" target="_blank" rel="noopener noreferrer"/);

  // Opening Mix dial sheet, stepping News down by 5%, and saving POSTs /api/mix
  ctx.openMixSheet();
  assert.equal(els.get("mixSheet").hidden, false);
  ctx.stepMixWeight("news", -30);
  await ctx.saveQueueZeroMix();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, "/api/mix");
  assert.deepEqual(posts[0].body, { balance: 30, news: 70, photos: 0 });
  assert.equal(els.get("mixSheet").hidden, true);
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
