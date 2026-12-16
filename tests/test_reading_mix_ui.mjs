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
    id, dataset: {}, innerHTML: "", value: "", hidden: id === "mixSheet", style: {}, attrs, focused: 0, listeners,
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

  assert.match(html, /class="empty qz-news-card"/);
  assert.match(html, /data-feed-id="story-1"/);
  assert.match(html, /FIELD NOTES · 2H · 6 MIN/);
  assert.match(html, /How one town rebuilt main street/);
  assert.match(html, /<button class="qz-read-cue"[^>]*>Read ›<\/button>/);
  // HS630: nothing on the empty-deck page skips ahead; Read is the article card's only footer action.
  assert.match(html, /<div class="qz-news-foot"><button class="qz-read-cue"[^>]*>Read ›<\/button><\/div>/);
  assert.doesNotMatch(html, /Next article|qz-next|advanceReading/);
  assert.doesNotMatch(read("static/css/components.css"), /\.qz-next/);
  assert.doesNotMatch(html, /Pinned|href="https:/i);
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
  assert.match(mdHtml, /<blockquote class="rdr-quote rdr-pull">/);
  assert.match(mdHtml, /<ul class="rdr-list"><li>Bullet <strong>strong<\/strong> and <code class="rdr-code">code<\/code><\/li><\/ul>/);

  // Opening Reader sheet marks seen and renders full-screen reader
  ctx.ingestQueueZeroMix({ balance: 70, news: 30, photos: 0 }, SAMPLE_NEWS);
  ctx.openReaderSheet("story-1");
  assert.equal(els.get("readerPage").classList.contains("open"), true);
  assert.match(els.get("readerPage").innerHTML, /<span>Field Notes · <\/span>How one town rebuilt main street/);
  assert.match(els.get("readerPage").innerHTML, /Open original ↗/);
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

  // The native Read button is keyboard operable and carries the same article ID.
  ctx._openCardEl(cardEl);
  assert.equal(els.get("readerPage").classList.contains("open"), true);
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
  assert.match(els.get("readerPage").innerHTML, /example\.com · .* · 6 min read/);
  ctx.openReaderSheet(pinned.id);
  assert.doesNotMatch(els.get("readerPage").innerHTML, /Pinned/i);
  assert.equal(ctx.feedProvenance({ source: "Same", tier: "discovery", via: "Same" }), "Same");
  const hostile = { ...discovery, source: '<img src=x>', via: '<script>bad</script>' };
  ctx.ingestQueueZeroMix(null, [hostile]);
  ctx.openReaderSheet(hostile.id);
  for (const html of [ctx.renderNewsQueueZeroHtml(hostile), els.get("readerPage").innerHTML]) {
    assert.doesNotMatch(html, /<img|<script>/);
    assert.match(html, /&lt;img src=x&gt;/);

  }
});

test("Reader preserves multiple quote paragraphs, nested quotes, dividers, and escaped fenced code", () => {
  const { ctx } = loadMixEnv();
  const html = ctx.renderReaderMarkdown('> First **bold** paragraph.\n>\n> Second *italic* paragraph.\n>\n> > Nested excerpt.\n\nCommentary.\n\n---\n\n```html\n<img src=x onerror=alert(1)>\n\n  indented\n```');
  assert.match(html, /<blockquote class="rdr-quote"><p class="rdr-p">First <strong>bold<\/strong> paragraph\.<\/p><p class="rdr-p">Second <em>italic<\/em> paragraph\.<\/p><blockquote class="rdr-quote rdr-pull">/);
  assert.match(html, /<\/blockquote><\/blockquote><p class="rdr-p">Commentary\.<\/p><div class="rdr-hr" role="separator">· · ·<\/div>/);
  assert.match(html, /<pre class="rdr-pre"><code>&lt;img src=x onerror=alert\(1\)&gt;\n\n  indented<\/code><\/pre>/);
  assert.doesNotMatch(html, /<img/);
  assert.doesNotThrow(() => ctx.renderReaderMarkdown('> '.repeat(1000) + 'Deep excerpt'));
  assert.match(ctx.renderReaderMarkdown('First line  \nSecond line'), /First line<br>Second line/);
  assert.match(ctx.renderReaderMarkdown('3. Third\n4. Fourth\n\n  - Nested'), /<ol class="rdr-list is-ol" start="3"><li>Third<\/li><li>Fourth<ul class="rdr-list"><li>Nested<\/li><\/ul><\/li><\/ol>/);
  assert.match(ctx.renderReaderMarkdown('> ```\n>   indented\n> ```'), /<code>  indented<\/code>/);
});

// Exercise the real event handlers with a small DOM adapter.
function feedbackControls(env, inReader = false, docked = false) {
  const { ctx, els } = env;
  const reader = els.get("readerPage"), tray = makeEl("readerTray");
  const article = makeEl(inReader ? "article" : "news"), row = makeEl("votes");
  const host = docked ? tray : article;
  const btn = makeEl("down"), footer = makeEl("footer-down");
  const closest = (sel, top) => ({
    ".rdr-nav": top ? makeEl("nav") : null,
    "#readerPage": inReader ? reader : null,
    ".qz-news-card, .rdr-inner": top ? null : article,
  })[sel];
  btn.closest = sel => closest(sel, docked);
  footer.closest = sel => closest(sel, false);
  els.set("readerTray", tray);
  article.querySelector = sel => sel === ".feed-feedback" ? article.feedback || null : row;
  article.querySelectorAll = sel => sel === ".feed-feedback" && host.feedback ? [host.feedback] : [];
  row.insertAdjacentElement = (_, bar) => { host.feedback = bar; };
  tray.append = bar => { tray.feedback = bar; };
  const root = inReader ? reader : els.get("deck");
  root.querySelector = sel => sel === ".feed-feedback" ? host.feedback || null : null;
  root.querySelectorAll = article.querySelectorAll;
  ctx.document.createElement = () => {
    const form = makeEl("feedback");
    const input = makeEl("input"), status = makeEl("status"), custom = makeEl("custom");
    const undo = makeEl("undo"), next = makeEl("next");
    custom.hidden = true;
    form.isConnected = true;
    form.querySelector = sel => ({
      input, ".feed-feedback-status": status, ".feed-feedback-custom": custom, "[data-undo]": undo, "[data-next]": next,
    })[sel];
    form.querySelectorAll = sel => {
      const chips = form.chips ??= Array.from(form.innerHTML.matchAll(/data-reason="([^"]+)"/g), match => {
        const chip = makeEl("chip"); chip.dataset = { reason: match[1] }; return chip;
      });
      return sel === "[data-reason]" ? chips : [...chips, input, undo, next];
    };
    form.remove = () => { host.feedback = null; form.isConnected = false; };
    return form;
  };
  return { host, btn, footer };
}
const tick = () => new Promise(resolve => setImmediate(resolve));

test("Upvote toggles Liked on the existing card and reader buttons and the article stays", async () => {
  const { ctx, els, posts, toasts } = loadMixEnv();
  ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, SAMPLE_NEWS.map(it => ({ ...it })));
  ctx.maybeRenderMixFeedCard();
  const deck = els.get("deck");
  const card = deck.innerHTML;
  const button = makeEl("up"), readerButton = makeEl("rdr-up"), headerButton = makeEl("rdr-top-up");
  headerButton.closest = sel => sel === ".rdr-nav" ? makeEl("nav") : null;
  for (const btn of [button, readerButton, headerButton]) btn.dataset = { feedId: "story-1", vote: "up" };
  deck.querySelectorAll = sel => sel === ".feed-vote" ? [button] : [];
  els.get("readerPage").querySelectorAll = sel => sel === ".feed-vote" ? [readerButton, headerButton] : [];
  await ctx.feedVote("story-1", "up", headerButton);
  assert.equal(deck.innerHTML, card);
  assert.equal(button.getAttribute("aria-pressed"), "true");
  assert.equal(button.classList.contains("is-voted"), true);
  assert.equal(readerButton.getAttribute("aria-pressed"), "true");
  assert.equal(headerButton.getAttribute("aria-pressed"), "true");
  assert.match(ctx.renderNewsQueueZeroHtml(SAMPLE_NEWS[0]), /empty-up is-voted[^>]*>.*class="feed-liked">Liked/);
  await ctx.feedVote("story-1", "up", button);
  assert.equal(deck.innerHTML, card);
  assert.equal(button.getAttribute("aria-pressed"), "false");
  assert.equal(readerButton.getAttribute("aria-pressed"), "false");
  assert.deepEqual(posts.map(({ body }) => body.vote), ["up", "clear"]);
  assert.deepEqual(toasts, ["Liked · tap again to undo"]);
  assert.equal(headerButton.getAttribute("aria-pressed"), "false");
  ctx.maybeRenderMixFeedCard(false);
  assert.equal(deck.innerHTML, card);
});

test("Downvote confirms, offers five chips and sends broken text as quality feedback before advancing", async () => {
  const env = loadMixEnv();
  const { ctx, els, posts } = env;
  const scheduled = [];
  ctx.setTimeout = (fn, ms) => scheduled.push({ fn, ms });
  ctx.ingestQueueZeroMix({ balance: 0, news: 100, photos: 0 }, SAMPLE_NEWS.map(it => ({ ...it })));
  ctx.maybeRenderMixFeedCard();
  const { host, btn } = feedbackControls(env);
  await ctx.feedVote("story-1", "down", btn);
  assert.equal(posts[0].body.vote, "down");
  const bar = host.feedback;
  assert.match(bar.innerHTML, /✓<\/span> Noted\. You'll see fewer like this\./);
  assert.match(bar.innerHTML, /Why\? Optional, one tap:/);
  assert.match(bar.innerHTML, /class="feed-feedback-custom" hidden/);
  assert.deepEqual(Array.from(bar.chips, chip => chip.dataset.reason), ["topic", "hide", "too_short", "broken_text", "other"]);
  for (const text of ["Not interested in the topic", "Hide Field Notes", "Too short", "Text looks broken", "Other…"]) {
    assert.ok(bar.innerHTML.includes(text));
  }
  ctx.maybeRenderMixFeedCard(false);
  assert.match(els.get("deck").innerHTML, /data-feed-id="story-1"/);
  assert.equal(host.feedback, bar);
  bar.chips[3].dispatch("click");
  await tick();
  assert.deepEqual(posts[1].body, { item_id: "story-1", kind: "news", vote: "down", quality_flag: "broken_text" });
  assert.equal(bar.querySelector(".feed-feedback-status").textContent, "Saved");
  assert.equal(scheduled[0].ms, 600);
  scheduled[0].fn();
  assert.match(els.get("deck").innerHTML, /data-feed-id="story-2"/);
});

test("Reader downvote can be undone and Next article closes the reader", async () => {
  const env = loadMixEnv();
  const { ctx, els, posts } = env;
  ctx.ingestQueueZeroMix(null, SAMPLE_NEWS.map(it => ({ ...it, seen: true })));
  ctx.openReaderSheet("story-1");
  const { host, btn } = feedbackControls(env, true);
  await ctx.feedVote("story-1", "down", btn);
  host.feedback.querySelector("[data-undo]").dispatch("click");
  await tick();
  assert.equal(posts[1].body.vote, "clear");
  assert.equal(host.feedback, null);
  assert.equal(els.get("readerPage").classList.contains("open"), true);
  await ctx.feedVote("story-1", "down", btn);
  host.feedback.querySelector("[data-next]").dispatch("click");
  await tick();
  assert.equal(els.get("readerPage").classList.contains("open"), false);
  assert.match(els.get("deck").innerHTML, /data-feed-id="story-2"/);
});

test("Other reveals the input and a failed note can be retried with its text intact", async () => {
  const calls = [];
  const env = loadMixEnv({ fetchImpl: async (_, opts) => {
    calls.push(JSON.parse(opts.body));
    return { ok: calls.length !== 2 };
  } });
  const { ctx } = env;
  ctx.setTimeout = () => {};
  ctx.ingestQueueZeroMix(null, [{ ...SAMPLE_NEWS[0] }]);
  const { host, btn } = feedbackControls(env);
  await ctx.feedVote("story-1", "down", btn);
  const bar = host.feedback;
  const input = bar.querySelector("input");
  bar.chips[4].dispatch("click");
  assert.equal(bar.querySelector(".feed-feedback-custom").hidden, false);
  assert.equal(input.focused, 1);
  input.value = "  Less repetition  ";
  const submit = { preventDefault() {} };
  bar.dispatch("submit", submit);
  bar.dispatch("submit", submit);
  await tick();
  assert.equal(calls.length, 2);
  assert.match(bar.querySelector(".feed-feedback-status").textContent, /Couldn't save/);
  assert.equal(input.value, "  Less repetition  ");
  bar.dispatch("submit", submit);
  await tick();
  assert.deepEqual(calls[2], { item_id: "story-1", kind: "news", vote: "down", reason: "other", note: "Less repetition" });
  assert.equal(bar.querySelector(".feed-feedback-status").textContent, "Saved");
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
  ctx.ingestMixPhotos([{ id: "a".repeat(16), hidden: false }, { id: "b".repeat(16), hidden: false }], { live: true });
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
  assert.equal(ctx.renderReaderMarkdown('Start **[LLM UI Smells](https://example.com)**'), `<p class="rdr-p">Start <strong>${link}</strong></p>`);
  assert.equal(ctx.renderReaderMarkdown('*[LLM UI Smells](https://example.com)*'), `<p class="rdr-p"><em>${link}</em></p>`);
  assert.equal(ctx.renderReaderMarkdown('**`code`** too'), '<p class="rdr-p"><strong><code class="rdr-code">code</code></strong> too</p>');
  const html = ctx.renderReaderMarkdown('**bold with [link](https://example.com/?q=`x`&a=*b*) inside** end');
  assert.equal(html, '<p class="rdr-p"><strong>bold with <a class="rdr-link" href="https://example.com/?q=`x`&amp;a=*b*" target="_blank" rel="noopener noreferrer">link</a> inside</strong> end</p>');
  assert.equal(ctx.renderReaderMarkdown('**bold *and italic* with [**label**](https://example.com)** end'), '<p class="rdr-p"><strong>bold <em>and italic</em> with <a class="rdr-link" href="https://example.com/" target="_blank" rel="noopener noreferrer"><strong>label</strong></a></strong> end</p>');
});

test("Publication and title lead the reader while the card shows age and read time", () => {
  const { ctx, els } = loadMixEnv();
  const discovery = { ...SAMPLE_NEWS[0], read_min: 4, source: "example.com", tier: "discovery", via: "Hacker News" };
  const following = { ...SAMPLE_NEWS[1], read_min: 6, tier: "pinned", author: "Sample Author" };
  ctx.ingestQueueZeroMix(null, [discovery, following]);
  for (const [item, kicker] of [[discovery, "EXAMPLE.COM · VIA HACKER NEWS"], [following, "CRAFT DISPATCH"]]) {
    ctx.openReaderSheet(item.id);
    const reader = els.get("readerPage").innerHTML, card = ctx.renderNewsQueueZeroHtml(item);
    assert.ok(reader.includes(`<span>${item.source} · </span>${item.title}</div>`));
    assert.ok(card.includes(kicker));
    assert.match(card, / · \d+[MHD] · \d+ MIN/);
    assert.match(card, /class="qz-news-meta">[^<]+ · .* ago · \d+ min read</);
    assert.doesNotMatch(reader + card, /Pinned/i);
  }
  assert.match(els.get("readerPage").innerHTML, /class="rdr-sign-off">Sample Author · Craft Dispatch · 6 min read/);
});

test("Reader promotes the highest body heading and styles standalone quotes and link-only list items", () => {
  const { ctx } = loadMixEnv();
  const html = ctx.renderReaderMarkdown([
    "```md", "# Code, not a heading", "```", "#### Main heading", "##### Subheading", "",
    "**A standalone emphasis.**", "", "> A short excerpt.", "", "- [Link](https://example.org)",
  ].join("\n"));
  assert.match(html, /<h2 class="rdr-h2">Main heading<\/h2><h3 class="rdr-h3">Subheading<\/h3>/);
  assert.match(html, /<blockquote class="rdr-quote rdr-pull"><p>A standalone emphasis\.<\/p><\/blockquote>/);
  assert.match(html, /<blockquote class="rdr-quote rdr-pull"><p class="rdr-p">A short excerpt\.<\/p>/);
  assert.match(html, /<li class="rdr-link-item"><a class="rdr-link"/);
});

test("inline reader keeps long labels, balanced URL parentheses, escapes, and code spans intact", () => {
  const { ctx } = loadMixEnv();
  const label = 'https://example.com/' + 'long-path/'.repeat(25);
  const long = ctx.renderReaderMarkdown(`[${label}](https://example.com/file)`);
  assert.ok(long.includes(`>${label}</a>`));
  assert.doesNotMatch(long, /\]\(/);
  const balanced = ctx.renderReaderMarkdown('Prefix **[a [nested] label](https://example.com/wiki/Thing_(name)?x=*a*)&end**');
  assert.match(balanced, /href="https:\/\/example.com\/wiki\/Thing_\(name\)\?x=\*a\*"/);
  assert.ok(balanced.endsWith('</a>&amp;end</strong></p>'));
  assert.equal(ctx.renderReaderMarkdown('***both***'), '<p class="rdr-p"><em><strong>both</strong></em></p>');
  assert.equal(ctx.renderReaderMarkdown('\\*literal\\* and ``a `tick` *raw*``'), '<p class="rdr-p">*literal* and <code class="rdr-code">a `tick` *raw*</code></p>');
  assert.equal(ctx.renderReaderMarkdown('**`' + 'a'.repeat(240) + '`**'), '<blockquote class="rdr-quote"><p><code class="rdr-code">' + 'a'.repeat(240) + '</code></p></blockquote>');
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

test("Header downvote docks one panel, deduplicates repeated presses, and returns focus on undo", async () => {
  const env = loadMixEnv();
  const { ctx, els, posts } = env;
  ctx.ingestQueueZeroMix(null, SAMPLE_NEWS.map(it => ({ ...it, seen: true })));
  ctx.openReaderSheet("story-1");
  assert.match(els.get("readerPage").innerHTML, /rdr-top-up.*rdr-top-down.*rdr-nav-div.*Aa.*id="readerTray".*id="readerScroll"/);
  const { host, btn, footer } = feedbackControls(env, true, true);
  await ctx.feedVote("story-1", "down", btn);
  const panel = host.feedback;
  await ctx.feedVote("story-1", "down", btn);
  await ctx.feedVote("story-1", "down", footer);
  assert.equal(host.feedback, panel);
  assert.equal(panel.focused, 3);
  assert.deepEqual(posts.map(({ body }) => body.vote), ["down"]);
  panel.querySelector("[data-undo]").dispatch("click");
  await tick();
  assert.equal(host.feedback, null);
  assert.equal(btn.focused, 1);
  assert.deepEqual(posts.map(({ body }) => body.vote), ["down", "clear"]);
  await ctx.feedVote("story-1", "down", btn);
  ctx.closeReaderSheet();
  assert.equal(host.feedback, null);
});

test("Reader figures use validated same-origin IDs and escape the caption", () => {
  const { ctx } = loadMixEnv();
  const id = "abcd".repeat(6);
  const html = ctx.renderReaderMarkdown(`![alt](rimg:${id})\n\n![other](rimg:${"f".repeat(24)})\n\n![external](https://example.org/image.png)`, 0, [
    { id, w: 320, h: 200, alt: '"angle <', caption: "<reader caption>", alpha: true },
  ]);
  assert.equal((html.match(/<img/g) || []).length, 1);
  assert.match(html, /class="rdr-fig-btn is-alpha"/);
  assert.match(html, new RegExp(`src="/api/reading-images/${id}" width="320" height="200"`));
  assert.match(html, /loading="lazy" decoding="async"/);
  assert.match(html, /&lt;reader caption&gt;/);
  assert.doesNotMatch(html, /https:|other/);
});

test("A failed header vote restores both thumb states and focuses the opener", async () => {
  const env = loadMixEnv({ fetchImpl: async () => ({ ok: false }) });
  const { ctx, els, toasts } = env;
  ctx.ingestQueueZeroMix(null, SAMPLE_NEWS.map(it => ({ ...it, seen: true })));
  ctx.openReaderSheet("story-1");
  const { host, btn, footer } = feedbackControls(env, true, true);
  for (const thumb of [btn, footer]) thumb.dataset = { feedId: "story-1", vote: "down" };
  const reader = els.get("readerPage"), panels = reader.querySelectorAll;
  reader.querySelectorAll = sel => sel === ".feed-vote" ? [btn, footer] : panels(sel);
  const pending = ctx.feedVote("story-1", "down", btn);
  assert.equal(btn.disabled, true);
  assert.equal(footer.disabled, true);
  assert.equal(await pending, "failed");
  assert.equal(btn.disabled, false);
  assert.equal(btn.getAttribute("aria-pressed"), "false");
  assert.equal(footer.getAttribute("aria-pressed"), "false");
  assert.equal(host.feedback, null);
  assert.equal(btn.focused, 1);
  assert.deepEqual(toasts, ["Couldn't save that vote"]);
});

test("Reader puts Open original above the fold, beside the byline, and keeps the bottom link", () => {
  const { ctx, els } = loadMixEnv();
  ctx.ingestQueueZeroMix(null, SAMPLE_NEWS);
  ctx.openReaderSheet("story-1");
  const html = els.get("readerPage").innerHTML;
  const byline = html.match(/<div class="rdr-byline">([\s\S]*?)<\/div><div class="rdr-body">/);
  assert.ok(byline, "the byline sits directly above the article body");
  assert.match(byline[1], /^<span class="rdr-byline-meta">Field Notes · .* · 6 min read<\/span>/);
  const pill = byline[1].match(/<a class="rdr-byline-orig" ([^>]*)><span>Open original<\/span>(<svg[\s\S]*?<\/svg>)<\/a>$/);
  assert.ok(pill, "a compact Open original link closes the byline row");
  assert.equal(pill[1], 'href="https://example.org/main-street" target="_blank" rel="noopener noreferrer"');
  assert.match(pill[2], /aria-hidden="true"/);
  assert.match(pill[2], /<polyline points="15 3 21 3 21 9"\/><line x1="10" y1="14" x2="21" y2="3"\/>/);
  assert.ok(html.indexOf('class="rdr-byline-orig"') < html.indexOf('class="rdr-body"'), "above the fold");
  assert.ok(html.indexOf('class="rdr-foot-orig"') > html.indexOf('class="rdr-body"'), "the bottom link stays");
  assert.match(html, /<a class="rdr-foot-orig" href="https:\/\/example\.org\/main-street" target="_blank" rel="noopener noreferrer">Open original ↗<\/a>/);
});

test("Reader shows no Open original link for a missing or unsafe URL", () => {
  for (const url of [undefined, "", "javascript:alert(1)", "data:text/html,<b>x</b>", "JaVaScRiPt:alert(1)", "/relative/path"]) {
    const { ctx, els } = loadMixEnv();
    ctx.ingestQueueZeroMix(null, [{ ...SAMPLE_NEWS[0], url }]);
    ctx.openReaderSheet("story-1");
    const html = els.get("readerPage").innerHTML;
    assert.doesNotMatch(html, /rdr-byline-orig|rdr-foot-orig|Open original/, String(url));
    assert.doesNotMatch(html, /href="(?:javascript|data):/i, String(url));
    assert.match(html, /<div class="rdr-byline"><span class="rdr-byline-meta">Field Notes · /, "the byline itself stays");
  }
});

test("Reader keeps the byline row for the Open original link when there is no byline text", () => {
  const { ctx, els } = loadMixEnv();
  ctx.ingestQueueZeroMix(null, SAMPLE_NEWS);
  const feedMeta = ctx._feedMeta;
  ctx._feedMeta = (item) => ({ ...feedMeta(item), meta: "" });
  ctx.openReaderSheet("story-1");
  const html = els.get("readerPage").innerHTML;
  assert.match(html, /<div class="rdr-byline"><a class="rdr-byline-orig" href="https:\/\/example\.org\/main-street" target="_blank" rel="noopener noreferrer"><span>Open original<\/span><svg /);
  assert.doesNotMatch(html, /rdr-byline-meta/);
  // With neither byline text nor a safe link there is no byline row at all.
  ctx.ingestQueueZeroMix(null, [{ ...SAMPLE_NEWS[0], url: "javascript:alert(1)" }]);
  ctx.openReaderSheet("story-1");
  assert.doesNotMatch(els.get("readerPage").innerHTML, /rdr-byline/);
});

test("the above-the-fold Open original pill is styled as a themed link with a focus ring and a large hit area", () => {
  const css = read("static/css/components.css");
  const rule = (sel) => {
    const m = css.match(new RegExp(`(?:^|\\n)${sel.replace(/[.:()]/g, "\\$&")} \\{([^}]*)\\}`));
    assert.ok(m, sel);
    return m[1];
  };
  const byline = rule(".rdr-byline");
  for (const decl of ["display: flex", "align-items: center", "justify-content: space-between", "flex-wrap: wrap",
    "font-size: 13px", "color: var(--muted)", "border-bottom: 1px solid var(--border)"]) assert.ok(byline.includes(decl), decl);
  const pill = rule(".rdr-byline-orig");
  for (const decl of ["position: relative", "display: inline-flex", "margin-left: auto", "border-radius: 999px",
    "border: 1px solid var(--border)", "color: var(--ink)", "text-decoration: none", "white-space: nowrap", "flex-shrink: 0"]) assert.ok(pill.includes(decl), decl);
  assert.match(rule(".rdr-byline-orig::after"), /content: ""; position: absolute; inset: -8px -4px;/);
  assert.match(rule(".rdr-byline-orig:hover"), /border-color: var\(--ink\)/);
  const focus = css.match(/([^{}]*\.rdr-byline-orig:focus-visible[^{}]*)\{([^}]*)\}/);
  assert.ok(focus, "the pill is in a focus-visible rule");
  assert.match(focus[2], /outline: 2px solid var\(--approve\); outline-offset: 2px;/);
});
