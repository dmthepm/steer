// Empty-deck mix + Clean Reader Sheet PWA tests: weighted roll & Balance fallback,
// Mix strip & dial sheet normalization/save, News card in .empty frame, and XSS-safe markdown reader.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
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

function loadMixEnv({ fetchImpl, withEdgeSwipe = false, withSettings = false, savedStore } = {}) {
  const els = new Map([
    "deck", "mixSheet", "mixSheetPanel", "mixSheetBody", "readerPage", "readerScroll",
    "settingsSheet", "settingsPanel", "settingsBody", "setMixRow", "setMixSummary", "setMixBar",
  ].map((id) => [id, makeEl(id)]));
  const store = new Map(savedStore);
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
    window: { addEventListener: reg(winListeners), SteerCore: core },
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
  for (const module of ["reader_markdown", "feed_feedback", "reading_mix"]) {
    vm.runInContext(read(`static/js/${module}.js`), ctx, { filename: `${module}.js` });
  }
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

test("Home empty deck hides Mix strip completely while Settings renders Empty-deck mix row and saves via POST /api/mix", async () => {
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
  assert.match(html, /READING · .* · 6M/);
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

test("provenance is escaped on both News card and Reader, with discovery and pinned labels", () => {
  const { ctx, els } = loadMixEnv();
  const discovery = { ...SAMPLE_NEWS[0], source: "example.com", tier: "discovery", via: "Hacker News" };
  const pinned = { ...SAMPLE_NEWS[1], tier: "pinned" };
  ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, [discovery, pinned]);
  assert.match(ctx.renderNewsQueueZeroHtml(discovery), /example\.com · .* · 6 min read/);
  assert.match(ctx.renderNewsQueueZeroHtml(pinned), /Craft Dispatch · .* · 4 min read/);
  ctx.openReaderSheet(discovery.id);
  assert.match(els.get("readerPage").innerHTML, /example\.com · via Hacker News/);
  ctx.openReaderSheet(pinned.id);
  assert.match(els.get("readerPage").innerHTML, /Craft Dispatch · Pinned/);
  assert.equal(ctx.feedProvenance({ source: "Same", tier: "discovery", via: "Same" }), "Same");
  const hostile = { ...discovery, source: '<img src=x>', via: '<script>bad</script>' };
  ctx.ingestQueueZeroMix(null, [hostile]);
  ctx.openReaderSheet(hostile.id);
  for (const html of [ctx.renderNewsQueueZeroHtml(hostile), els.get("readerPage").innerHTML]) {
    assert.doesNotMatch(html, /<img|<script>/);
    assert.match(html, /&lt;img src=x&gt;/);
    assert.match(html, /(?:via &lt;script&gt;bad&lt;\/script&gt;|VIA &lt;SCRIPT&gt;BAD&lt;\/SCRIPT&gt;)/);
  }
});

test("Reader preserves multiple quote paragraphs, nested quotes, dividers, and escaped fenced code", () => {
  const { ctx } = loadMixEnv();
  const html = ctx.renderReaderMarkdown('> First **bold** paragraph.\n>\n> Second *italic* paragraph.\n>\n> > Nested excerpt.\n\nCommentary.\n\n---\n\n```html\n<img src=x onerror=alert(1)>\n\n  indented\n```');
  assert.match(html, /<blockquote class="rdr-quote"><p class="rdr-p">First <strong>bold<\/strong> paragraph\.<\/p><p class="rdr-p">Second <em>italic<\/em> paragraph\.<\/p><blockquote class="rdr-quote">/);
  assert.match(html, /<\/blockquote><\/blockquote><p class="rdr-p">Commentary\.<\/p><hr class="rdr-hr">/);
  assert.match(html, /<pre class="rdr-pre"><code>&lt;img src=x onerror=alert\(1\)&gt;\n\n  indented<\/code><\/pre>/);
  assert.doesNotMatch(html, /<img/);
  assert.doesNotThrow(() => ctx.renderReaderMarkdown('> '.repeat(1000) + 'Deep excerpt'));
  assert.match(ctx.renderReaderMarkdown('First line  \nSecond line'), /First line<br>Second line/);
  assert.match(ctx.renderReaderMarkdown('3. Third\n4. Fourth\n\n  - Nested'), /<ol class="rdr-list is-ol" start="3"><li>Third<\/li><li>Fourth<ul class="rdr-list"><li>Nested<\/li><\/ul><\/li><\/ol>/);
  assert.match(ctx.renderReaderMarkdown('> ```\n>   indented\n> ```'), /<code>  indented<\/code>/);
});

// Tiny DOM adapter for exercising the real form's event handlers without a runtime dependency.
function feedbackControls(env, inReader = false) {
  const { ctx, els } = env;
  const host = makeEl(inReader ? "article" : "news");
  if (!inReader) host.classList.add("qz-news-card");
  const row = makeEl("votes");
  const btn = makeEl("down");
  btn.closest = () => host;
  host.querySelector = sel => sel === ".feed-feedback" ? host.feedback || null : row;
  row.insertAdjacentElement = (_, bar) => { host.feedback = bar; };
  els.get("deck").querySelector = () => host.feedback || null;
  ctx.document.createElement = () => {
    const form = makeEl("feedback");
    const input = makeEl("input"), status = makeEl("status"), save = makeEl("save"), skip = makeEl("skip");
    let html = "", chips = [];
    Object.defineProperty(form, "innerHTML", {
      get: () => html,
      set: value => {
        html = value;
        chips = Array.from(value.matchAll(/data-note="([^"]+)"/g), match => {
          const chip = makeEl("chip"); chip.dataset = { note: match[1] }; return chip;
        });
      },
    });
    form.querySelector = sel => ({ input, ".feed-feedback-status": status, "[data-skip]": skip })[sel];
    form.querySelectorAll = sel => sel === "[data-note]" ? chips : [...chips, input, save, skip];
    form.remove = () => { host.feedback = null; };
    return form;
  };
  return { host, btn };
}
const tick = () => new Promise(resolve => setImmediate(resolve));

test("News downvote posts immediately, reveals reason chips, survives polls, and never opens Reader", async () => {
  const env = loadMixEnv();
  const { ctx, els, posts } = env;
  ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, SAMPLE_NEWS.map(it => ({ ...it, vote: null })));
  ctx.maybeRenderMixFeedCard();
  const { host, btn } = feedbackControls(env);
  const voted = ctx.feedVote("story-1", "down", btn);
  assert.equal(posts[0].body.vote, "down");
  assert.match(host.feedback.innerHTML, /What should we show less of\?/);
  assert.match(host.feedback.innerHTML, /maxlength="240"/);
  assert.match(host.feedback.innerHTML, /Say why or what to mute…/);
  let stopped = 0;
  host.feedback.dispatch("click", { stopPropagation: () => { stopped++; } });
  ctx.onNewsCardClick({ target: { closest: () => host.feedback } }, host);
  assert.equal(stopped, 1);
  assert.equal(els.get("readerPage").classList.contains("open"), false);
  const bar = host.feedback;
  ctx.maybeRenderMixFeedCard(false);
  assert.equal(host.feedback, bar);
  bar.querySelectorAll("[data-note]")[0].dispatch("click");
  await voted; await tick();
  assert.deepEqual(posts[1], { url: "/api/feed-vote", body: { item_id: "story-1", kind: "news", vote: "down", note: "Less of this topic" } });
  assert.match(bar.innerHTML, /Saved to taste notes/);
});

test("Reader custom reason saves once, waits for the immediate vote, and Skip sends no extra vote", async () => {
  const pending = [];
  const env = loadMixEnv({ fetchImpl: (url, opts) => new Promise(resolve => pending.push({ url, body: JSON.parse(opts.body), resolve })) });
  const { ctx, els } = env;
  ctx.ingestQueueZeroMix(null, [{ ...SAMPLE_NEWS[0], seen: true, vote: null }]);
  ctx.openReaderSheet("story-1");
  const { host, btn } = feedbackControls(env, true);
  const voted = ctx.feedVote("story-1", "down", btn);
  const bar = host.feedback;
  bar.querySelector("input").value = "  Fewer noisy launch posts  ";
  const submit = { preventDefault() {}, stopPropagation() {} };
  bar.dispatch("submit", submit); bar.dispatch("submit", submit);
  assert.equal(pending.length, 1);
  pending[0].resolve({ ok: true });
  await voted; await tick();
  assert.equal(pending.length, 2);
  assert.deepEqual(pending[1].body, { item_id: "story-1", kind: "news", vote: "down", note: "Fewer noisy launch posts" });
  pending[1].resolve({ ok: true }); await tick();
  assert.match(bar.innerHTML, /Saved to taste notes/);
  assert.equal(els.get("readerPage").classList.contains("open"), true);
  host.feedback = null;
  ctx.showFeedFeedback({ id: "story-1" }, btn, Promise.resolve("ok"));
  host.feedback.querySelector("[data-skip]").dispatch("click");
  assert.equal(host.feedback, null);
  assert.equal(pending.length, 2);
});

test("failed taste notes retain their input and can be retried without claiming success", async () => {
  let calls = 0;
  const env = loadMixEnv({ fetchImpl: async () => ({ ok: ++calls !== 2 }) });
  const { ctx } = env;
  ctx.ingestQueueZeroMix(null, [{ ...SAMPLE_NEWS[0], vote: null }]);
  const { host, btn } = feedbackControls(env);
  await ctx.feedVote("story-1", "down", btn);
  const bar = host.feedback;
  bar.querySelector("input").value = "Less repetition";
  bar.dispatch("submit", { preventDefault() {}, stopPropagation() {} });
  await tick();
  assert.match(bar.querySelector(".feed-feedback-status").textContent, /Couldn't save/);
  assert.equal(bar.querySelector("input").value, "Less repetition");
  assert.doesNotMatch(bar.innerHTML, /Saved to taste notes/);
  bar.dispatch("submit", { preventDefault() {}, stopPropagation() {} });
  await tick();
  assert.match(bar.innerHTML, /Saved to taste notes/);
});

function useRealDeck(env) {
  const { ctx } = env;
  Object.assign(ctx, {
    allItems: [], activeOwner: "all", sortDir: "newest", newlyArrivedCodes: new Set(),
    currentFamilyNote: null, currentClearBrow: null,
  });
  vm.runInContext(read("static/js/deck.js"), ctx, { filename: "deck.js" });
  ctx.updateHeaderStatus = () => {};
  ctx.reconcileActiveOwner = () => false;
  ctx.isActionItem = () => true;
  ctx.isAlertItem = () => false;
  ctx.renderActionCard = () => '<article class="card">A new task</article>';
  ctx.renderEmptyFamilyCard = forceNew => ctx.maybeRenderMixFeedCard(forceNew);
}

test("fresh queue clears advance unread articles, empty polls stay stable, and reload skips the last article", () => {
  const env = loadMixEnv();
  const { ctx, els, store } = env;
  useRealDeck(env);
  const articles = SAMPLE_NEWS.map(it => ({ ...it, seen: false, vote: null }));
  ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, articles);
  ctx.renderDeck();
  assert.match(els.get("deck").innerHTML, /data-feed-id="story-1"/);
  ctx.allItems = [{ id: 1 }]; ctx.renderDeck();
  assert.match(els.get("deck").innerHTML, /A new task/);
  ctx.allItems = []; ctx.renderDeck();
  assert.match(els.get("deck").innerHTML, /data-feed-id="story-2"/);
  ctx.ingestQueueZeroMix(null, articles.map(it => ({ ...it })));
  ctx.renderDeck();
  assert.match(els.get("deck").innerHTML, /data-feed-id="story-2"/);
  ctx.allItems = [{ id: 2 }]; ctx.renderDeck();
  ctx.allItems = []; ctx.renderDeck();
  assert.match(els.get("deck").innerHTML, /data-feed-id="story-1"/);
  const reloaded = loadMixEnv({ savedStore: store });
  reloaded.ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, articles);
  reloaded.ctx.maybeRenderMixFeedCard();
  assert.match(reloaded.els.get("deck").innerHTML, /data-feed-id="story-2"/);
});

test("fresh queue clears advance photos and reroll weights while empty polls preserve Balance", () => {
  const env = loadMixEnv();
  const { ctx, els } = env;
  useRealDeck(env);
  ctx.ingestQueueZeroMix({ balance: 0, news: 0, photos: 100 }, []);
  ctx.ingestMixPhotos([{ id: "a".repeat(16) }, { id: "b".repeat(16) }]);
  ctx.renderDeck();
  const first = els.get("deck").innerHTML;
  ctx.renderDeck();
  assert.equal(els.get("deck").innerHTML, first);
  ctx.allItems = [{ id: 1 }]; ctx.renderDeck();
  ctx.allItems = []; ctx.renderDeck();
  assert.notEqual(els.get("deck").innerHTML, first);
  const rolls = [];
  ctx.rollQueueZeroSlot = () => { rolls.push(1); return "balance"; };
  ctx.maybeRenderMixFeedCard(true);
  ctx.maybeRenderMixFeedCard(false);
  ctx.maybeRenderMixFeedCard(false);
  assert.equal(rolls.length, 1);
  ctx.allItems = [{ id: 2 }]; ctx.renderDeck();
  ctx.allItems = []; ctx.renderDeck();
  assert.equal(rolls.length, 2);
});


test("inline emphasis wraps links and code without formatting href attributes", () => {
  const { ctx } = loadMixEnv();
  const link = '<a class="rdr-link" href="https://example.com/" target="_blank" rel="noopener noreferrer">LLM UI Smells</a>';
  assert.equal(ctx.renderReaderMarkdown('**[LLM UI Smells](https://example.com)**'), `<p class="rdr-p"><strong>${link}</strong></p>`);
  assert.equal(ctx.renderReaderMarkdown('*[LLM UI Smells](https://example.com)*'), `<p class="rdr-p"><em>${link}</em></p>`);
  assert.equal(ctx.renderReaderMarkdown('**`code`**'), '<p class="rdr-p"><strong><code class="rdr-code">code</code></strong></p>');
  const html = ctx.renderReaderMarkdown('**bold with [link](https://example.com/?q=`x`&a=*b*) inside**');
  assert.equal(html, '<p class="rdr-p"><strong>bold with <a class="rdr-link" href="https://example.com/?q=`x`&amp;a=*b*" target="_blank" rel="noopener noreferrer">link</a> inside</strong></p>');
  assert.equal(ctx.renderReaderMarkdown('**bold *and italic* with [**label**](https://example.com)**'), '<p class="rdr-p"><strong>bold <em>and italic</em> with <a class="rdr-link" href="https://example.com/" target="_blank" rel="noopener noreferrer"><strong>label</strong></a></strong></p>');
});

test("provenance leads the Reader bar and card kicker with compact age and duration", () => {
  const { ctx, els } = loadMixEnv();
  const discovery = { ...SAMPLE_NEWS[0], read_min: 4, source: 'example.com', tier: 'discovery', via: 'Hacker News Best' };
  const pinned = { ...SAMPLE_NEWS[1], read_min: 6, tier: 'pinned' };
  ctx.ingestQueueZeroMix(null, [discovery, pinned]);
  ctx.openReaderSheet(discovery.id);
  assert.match(els.get('readerPage').innerHTML, /class="rdr-nav-mid"[^>]*>VIA HACKER NEWS · 4M</);
  assert.match(els.get('readerPage').innerHTML, /example.com · via Hacker News Best · .* · 4 min read/);
  ctx.openReaderSheet(pinned.id);
  assert.match(els.get('readerPage').innerHTML, /class="rdr-nav-mid"[^>]*>PINNED · 6M</);
  for (const [item, label] of [[discovery, 'VIA HACKER NEWS'], [pinned, 'PINNED'], [SAMPLE_NEWS[0], 'READING']]) {
    const html = ctx.renderNewsQueueZeroHtml(item);
    const kicker = html.slice(html.indexOf('class="empty-kicker'), html.indexOf('<h2'));
    assert.ok(kicker.includes(label));
    assert.match(kicker, / · \d+[MHD] · \d+M/);
    assert.match(html, /class="qz-news-meta">[^<]+ · .* ago · \d+ min read</);
  }
});


test("inline reader keeps long labels, balanced URL parentheses, escapes, and code spans intact", () => {
  const { ctx } = loadMixEnv();
  const label = 'https://example.com/' + 'long-path/'.repeat(25);
  const long = ctx.renderReaderMarkdown(`[${label}](https://example.com/file)`);
  assert.ok(long.includes(`>${label}</a>`));
  assert.doesNotMatch(long, /\]\(/);
  const balanced = ctx.renderReaderMarkdown('**[a [nested] label](https://example.com/wiki/Thing_(name)?x=*a*)&end**');
  assert.match(balanced, /href="https:\/\/example.com\/wiki\/Thing_\(name\)\?x=\*a\*"/);
  assert.ok(balanced.endsWith('</a>&amp;end</strong></p>'));
  assert.equal(ctx.renderReaderMarkdown('***both***'), '<p class="rdr-p"><em><strong>both</strong></em></p>');
  assert.equal(ctx.renderReaderMarkdown('\\*literal\\* and ``a `tick` *raw*``'), '<p class="rdr-p">*literal* and <code class="rdr-code">a `tick` *raw*</code></p>');
  assert.equal(ctx.renderReaderMarkdown('**`' + 'a'.repeat(240) + '`**'), '<p class="rdr-p"><strong><code class="rdr-code">' + 'a'.repeat(240) + '</code></strong></p>');
  assert.equal(ctx.renderReaderMarkdown('Unmatched ** and * markers.'), '<p class="rdr-p">Unmatched ** and * markers.</p>');
});

test("reader markdown stays linear on adversarial unmatched delimiters", () => {
  const { ctx } = loadMixEnv();
  const p = (body) => `<p class="rdr-p">${body}</p>`;
  const cases = [
    ["[".repeat(20000), p("[".repeat(20000))],
    ["[".repeat(5000) + "](http://x", p("[".repeat(5000) + "](http://x")],
    ["[a](".repeat(5000).trim(), p("[a](".repeat(5000))],
    ["*".repeat(20000), p("*".repeat(20000))],
    ["**".repeat(10000), p("*".repeat(20000))],
    ["`".repeat(20000), ""],
    ["x" + "`".repeat(20000), p("x" + "`".repeat(20000))],
    ["a`".repeat(10000), p(Array.from({ length: 5000 }, () => 'a<code class="rdr-code">a</code>').join(""))],
    ["a\n".repeat(20000).trim(), p(Array(20000).fill("a").join(" "))],
  ];
  for (const [input, expected] of cases) {
    const t0 = performance.now();
    const html = ctx.renderReaderMarkdown(input);
    const ms = performance.now() - t0;
    assert.equal(html, expected, `exact escaped output for ${JSON.stringify(input.slice(0, 12))}`);
    assert.ok(ms < 150, `${JSON.stringify(input.slice(0, 12))} took ${ms.toFixed(1)}ms`);
  }
});
