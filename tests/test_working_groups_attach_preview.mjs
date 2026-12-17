// Fleet › Agents: a workspace's Working rows ride inside its card; paused waits gather in one minimizable Waiting card.
// Shared composer attachment strip: a 64px image tile that opens the Lightbox without touching the draft.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");
const CSS = read("static/css/components.css");

// ---- Working rows ride in their workspace's Agents card ---------------------------------------------

function loadAgents({ stored = null, storageThrows = false } = {}) {
  const store = new Map(stored === null ? [] : [["steer_activity_collapsed_v1", stored]]);
  const scroll = { innerHTML: "" };
  const ctx = {
    window: { SteerCore: core },
    esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
    ownerName: (o) => String(o || "").replace(/^./, (c) => c.toUpperCase()),
    localStorage: {
      getItem: (k) => { if (storageThrows) throw new Error("denied"); return store.get(k) ?? null; },
      setItem: (k, v) => { if (storageThrows) throw new Error("denied"); store.set(k, v); },
    },
    document: { getElementById: (id) => (id === "sysScroll" ? scroll : null), querySelector: () => null },
    DUMP_SUBJECT_SENTINEL: "operator-dump",
    WORKSPACE_LIST: [],
    Date, Set, Array, String, Number, Math, JSON, console,
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/deck.js"), "utf8"), ctx, { filename: "deck.js" });
  vm.runInContext(read("static/js/owner_chip.js"), ctx, { filename: "owner_chip.js" });
  vm.runInContext(read("static/js/activity.js"), ctx, { filename: "activity.js" });
  vm.runInContext(read("static/js/teams.js"), ctx, { filename: "teams.js" });
  const later = new Date(Date.now() + 3 * 3600e3).toISOString();
  vm.runInContext(`waitingItems = ${JSON.stringify([
    { code: "PR1", owner: "product", subject: "Checkout plan", delivery_status: "delivered", waiting_ack: { status: "Canary at 25%", at: new Date().toISOString() } },
    { code: "PR2", owner: "product", subject: "Tone pass", delivery_status: "delivered" },
    { code: "OP1", owner: "ops", subject: "Webhook fix", delivery_status: "delivered" },
    { code: "OP2", owner: "ops", subject: "Rotate keys", delivery_status: "delivered", waiting_until: later },
  ])}`, ctx);
  return { ctx, scroll, store, html: () => ctx.agentsSegmentHtml(null) };
}

const cardHtml = (html, owner) => {
  const at = html.indexOf(`<section class="team-list agents-card`, html.indexOf(`data-owner="${owner}"`) - 80);
  return html.slice(at, html.indexOf("</section>", at) + 10);
};

test("Working has no page of its own: its rows ride in Fleet › Agents (no Working pane on You)", () => {
  const html = read("static/index.html");
  assert.doesNotMatch(html, /id="waitingList"|id="actPaneWorking"|id="actSeg-working"/);
  assert.match(read("static/js/teams.js"), /renderWaitingRow\(w\)/, "one row anatomy, drawn by activity.js");
});

test("each workspace with work in flight is one card: its head, then In flight · N with every row's reply and Nudge", () => {
  const { html } = loadAgents();
  const out = html();
  assert.equal((out.match(/<section class="team-list agents-card has-flight"/g) || []).length, 2, "one card per workspace");
  const product = cardHtml(out, "product");
  assert.match(product, /<div class="agents-card-h"><span class="wait-group-name">Product<\/span><span class="agents-card-line">2 in flight<\/span><\/div>/);
  assert.match(product, /<div class="agents-flight wait-group" role="group" data-owner="flight:product" aria-label="Product: 2 in flight"><button class="wait-group-toggle agents-flight-toggle" type="button" aria-expanded="true" aria-controls="agentsFlight-product"/);
  assert.equal((product.match(/class="drawer-item tappable wait-row/g) || []).length, 2);
  assert.match(product, /<div class="wait-ack">Canary at 25%<\/div>/);
  assert.match(product, /data-nudge-code="PR1"/);
  assert.doesNotMatch(out, /btn-catchup|Catch me up/);
  assert.match(out, /<section class="agents-list" id="sysTeams" data-tile-group="teams"><div class="sys-sec-h agents-h"><span>Teams<\/span><button class="agents-h-flight agents-flight-all" type="button" data-owner="flight:\*" aria-expanded="true"[^>]*>[\s\S]*?<span>4 in flight<\/span><\/button><\/div>/);
});

test("a paused wait leaves its workspace card for one Waiting card; minimizing it persists across polls", () => {
  const { ctx, html, store } = loadAgents();
  let out = html();
  assert.doesNotMatch(cardHtml(out, "ops"), /data-card-code="OP2"/);
  assert.match(out, /<section class="wait-group is-waits" data-owner=":waiting">[\s\S]*aria-label="Paused, 1 paused"[\s\S]*data-card-code="OP2"/);
  ctx.toggleWaitGroup(":waiting");
  assert.equal(store.get("steer_activity_collapsed_v1"), JSON.stringify([":waiting"]));
  for (let i = 0; i < 2; i++) {
    out = html();
    assert.match(out, /<section class="wait-group is-waits is-collapsed" data-owner=":waiting">/);
    assert.match(out, /<div class="wait-group-rows" id="agentsWaitRows" hidden>/);
  }
});

test("toggling the Waiting card flips it in place inside Fleet (aria-expanded, hidden rows) without a re-render", () => {
  const { ctx } = loadAgents();
  const cls = new Set();
  const btn = { attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } };
  const rows = { hidden: false };
  const group = {
    classList: { toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)) },
    querySelector: (sel) => (sel === ".wait-group-toggle" ? btn : sel === ".wait-group-rows" ? rows : null),
  };
  let selector = "";
  ctx.document.querySelector = (sel) => { selector = sel; return group; };
  ctx.toggleWaitGroup(":waiting");
  assert.equal(selector, '#sysScroll .wait-group[data-owner=":waiting"]', "scoped to Fleet (History has its own cards)");
  assert.ok(cls.has("is-collapsed"));
  assert.equal(btn.attrs["aria-expanded"], "false");
  assert.equal(rows.hidden, true);
});

test("stale, corrupt or unavailable storage is harmless", () => {
  let { html, ctx } = loadAgents({ stored: JSON.stringify(["gone-workspace", 42]) });
  assert.doesNotMatch(html(), /is-collapsed|gone-workspace/);
  ({ html } = loadAgents({ stored: "{not json" }));
  assert.match(html(), /aria-expanded="true" aria-controls="agentsWaitRows"/);
  ({ html, ctx } = loadAgents({ storageThrows: true }));
  assert.doesNotThrow(() => html());
  assert.doesNotThrow(() => ctx.toggleWaitGroup(":waiting"));
});

test("Catch me up stops propagation before anything else", () => {
  const src = read("static/js/catchup.js");
  const fn = src.slice(src.indexOf("function requestWorkspaceCatchup("));
  assert.match(fn.slice(0, 120), /if \(ev\) \{ ev\.stopPropagation\(\); ev\.preventDefault\(\); \}/);
});

test("cards are separate hairline cards on --bg with a 44px+ header toggle and reduced-motion chevron", () => {
  assert.match(CSS, /\.wait-group \+ \.wait-group \{ margin-top: var\(--space-4\); \}/);
  assert.match(CSS, /\.wait-group \{[^}]*background: var\(--card\); border: 1px solid var\(--border\); border-radius: var\(--r-sys\)/);
  assert.match(CSS, /\.wait-group-toggle \{[^}]*min-height: 48px/);
  assert.match(CSS, /\.wait-group-toggle:focus-visible \{[^}]*outline: 2px solid/);
  assert.match(CSS, /\.wait-group-name \{[^}]*text-transform: uppercase; color: var\(--ink\)/);
  assert.match(CSS, /\.wait-group-count \{[^}]*tabular-nums/);
  assert.match(CSS, /\.wait-group\.is-collapsed \.wait-group-chev \{ transform: rotate\(-90deg\); \}/);
  assert.match(CSS, /prefers-reduced-motion: reduce\) \{\s*\.wait-group-chev \{ transition: none; \}/);
  const block = CSS.slice(CSS.indexOf(".wait-group + .wait-group"), CSS.indexOf(".btn-wait-nudge.is-nudged {"));
  assert.doesNotMatch(block, /#[0-9a-f]{3,8}\b|rgba?\(/i, "tokens only");
});

// ---- Shared attachment strip ----------------------------------------------------------------------

function fakeBar() {
  const bar = {
    innerHTML: "", buttons: [],
    classList: { add() {}, remove() {}, toggle() {} },
    appendChild() {},
    querySelectorAll(sel) {
      const attr = sel.slice(1, -1); // "[data-remove-file]" -> "data-remove-file"
      const key = attr.replace(/^data-/, "").replace(/-(\w)/g, (_, c) => c.toUpperCase());
      const out = [];
      for (const m of this.innerHTML.matchAll(new RegExp(`${attr}="(\\d+)"`, "g"))) {
        const btn = { dataset: { [key]: m[1] }, onclick: null, focused: false };
        this.buttons.push(btn);
        out.push(btn);
      }
      return out;
    },
  };
  return bar;
}

function loadHelpers() {
  const bar = fakeBar();
  const textarea = { value: "Look at row two while I talk", focus() {} };
  const opened = [];
  const ctx = {
    console, window: { addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    document: {
      getElementById: (id) => (id === "steer-att-OS12" ? bar : id === "steer-in-OS12" ? textarea : null),
      querySelector: () => null, querySelectorAll: () => [],
    },
    openLightboxUrls: (urls, idx, opener) => opened.push({ urls, idx, opener }),
    triggerHaptic() {},
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/ui_helpers.js"), ctx, { filename: "ui_helpers.js" });
  return { ctx, bar, textarea, opened };
}

const IMG_A = { name: 'shot "1" <a>.png', isImage: true, previewUrl: "data:image/png;base64,AAAA", size: 900 };
const DOC = { name: "notes.md", isImage: false, previewUrl: "", size: 7 };
const IMG_B = { name: "b.jpg", isImage: true, previewUrl: "data:image/jpeg;base64,BBBB", size: 800 };

test("an image renders as a tappable preview tile with an escaped, labelled × in its corner; files stay pills", () => {
  const { ctx } = loadHelpers();
  const html = ctx.attachmentChipsHtml([IMG_A, DOC]);
  assert.match(html, /<div class="att-thumb">\s*<button class="att-thumb-open" type="button" aria-label="Preview shot &quot;1&quot; &lt;a&gt;\.png" title="shot &quot;1&quot; &lt;a&gt;\.png" data-preview-file="0"><img src="data:image\/png;base64,AAAA" alt="" \/><\/button>/);
  assert.match(html, /<button class="att-rm" type="button" aria-label="Remove shot &quot;1&quot; &lt;a&gt;\.png" data-remove-file="0">×<\/button>/);
  assert.match(html, /<div class="att-doc" title="notes\.md">[\s\S]*aria-label="Remove notes\.md" data-remove-file="1"/);
  assert.doesNotMatch(html, /data-preview-file="1"/, "a file pill is not a preview");
  assert.doesNotMatch(html, /onclick=/, "no inline handlers; filenames never reach JS strings");
});

test("tapping a tile opens the Lightbox on that image, keeps the draft and attachments, and returns focus", () => {
  const { ctx, bar, textarea, opened } = loadHelpers();
  ctx.__atts = [IMG_A, DOC, IMG_B];
  vm.runInContext("steerAttachments.OS12 = __atts;", ctx);
  ctx.renderSteerAttachments("OS12");
  const preview = bar.buttons.filter((b) => "previewFile" in b.dataset);
  assert.equal(preview.length, 2);
  let stopped = 0;
  preview[1].onclick({ stopPropagation: () => stopped++ });
  assert.equal(stopped, 1);
  assert.equal(opened.length, 1);
  assert.deepEqual([...opened[0].urls], [IMG_A.previewUrl, IMG_B.previewUrl], "only images, so the Lightbox can swipe between them");
  assert.equal(opened[0].idx, 1, "opens on the tapped image (index within images, not attachments)");
  assert.equal(opened[0].opener, preview[1], "close returns focus to the tile");
  assert.equal(textarea.value, "Look at row two while I talk");
  assert.equal(ctx.__atts.length, 3);
});

test("× removes only that attachment and never opens the preview", () => {
  const { ctx, bar, opened } = loadHelpers();
  ctx.__atts = [IMG_A, DOC];
  vm.runInContext("steerAttachments.OS12 = __atts;", ctx);
  ctx.renderSteerAttachments("OS12");
  const rm = bar.buttons.find((b) => b.dataset.removeFile === "0");
  let stopped = 0;
  rm.onclick({ stopPropagation: () => stopped++ });
  assert.equal(stopped, 1);
  assert.equal(opened.length, 0);
  assert.deepEqual(ctx.__atts.map((a) => a.name), ["notes.md"]);
});

test("the card reply dock and Home dock share the strip; Escape over an open Lightbox keeps the expanded dock", () => {
  const ui = read("static/js/ui_helpers.js");
  assert.match(ui, /bar\.innerHTML = attachmentChipsHtml\(list\);\n\s*bindAttachmentBar\(bar, list, idx => removeSteerAttachment\(key, idx\)\);/);
  assert.match(read("static/js/reply_dock.js"), /<div class="composer-attach-bar" id="steer-att-\$\{esc\(code\)\}"><\/div>/);
  assert.match(ui, /bar\.innerHTML = attachmentChipsHtml\(dumpAttachments\)[^\n]*\n\s*bindAttachmentBar\(bar, dumpAttachments, removeDumpAttachment\);/);
  assert.match(ui, /e\.key === "Escape" && dock\.classList\.contains\("is-expanded"\) && !document\.querySelector\("#lightbox\.open"\)/);
  assert.match(read("static/js/app.js"), /e\.key === "Escape" && composerExpanded && !document\.querySelector\("#lightbox\.open"\)/);
});

test("tile is 64px, token-only, with a focus ring and a reduced-motion press", () => {
  assert.match(CSS, /\.att-thumb \{[^}]*width: 64px; height: 64px; border-radius: var\(--r-sys\)/);
  assert.match(CSS, /\.att-thumb-open:focus-visible \{[^}]*outline: 2px solid/);
  assert.match(CSS, /\.att-thumb \.att-rm \{[^}]*background: var\(--ink\); color: var\(--bg\)/);
  assert.match(CSS, /\.att-rm::before \{ content: ""; position: absolute; inset: -6px; \}/);
  const block = CSS.slice(CSS.indexOf(".composer-attach-bar {"), CSS.indexOf(".att-link {"));
  assert.doesNotMatch(block, /#[0-9a-f]{3,8}\b|rgba?\(/i, "tokens only");
  assert.match(block, /prefers-reduced-motion: reduce/);
});

// ---- Lightbox: return focus, release a local preview, no dead Copy/Share --------------------------

function fakeEl(id) {
  const cls = new Set();
  const attrs = {};
  return {
    id, style: {}, hidden: false, textContent: "", complete: false, naturalWidth: 0, clientWidth: 390, clientHeight: 844,
    scrollTop: 0, scrollLeft: 0, scrollHeight: 0, scrollWidth: 0, isConnected: true,
    classList: { add: (...c) => c.forEach((x) => cls.add(x)), remove: (...c) => c.forEach((x) => cls.delete(x)), contains: (c) => cls.has(c), toggle: (c, on) => ((on ?? !cls.has(c)) ? cls.add(c) : cls.delete(c)) },
    setAttribute: (k, v) => { attrs[k] = String(v); },
    getAttribute: (k) => attrs[k] ?? null,
    removeAttribute: (k) => { delete attrs[k]; },
    addEventListener() {}, getBoundingClientRect: () => ({ left: 0, top: 0, width: 390, height: 844 }),
    set src(v) { attrs.src = String(v); }, get src() { return attrs.src || ""; },
  };
}

test("closing the Lightbox refocuses its opener, drops a data: preview and hides Copy/Share for local images", () => {
  const els = new Map();
  const ctx = {
    console, URL, location: { origin: "http://127.0.0.1:8787" }, window: { innerHeight: 844, addEventListener() {} },
    requestAnimationFrame: (fn) => fn(), setTimeout, clearTimeout, navigator: {},
    document: { getElementById: (id) => els.get(id) || els.set(id, fakeEl(id)).get(id), addEventListener() {}, querySelector: () => null },
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/lightbox.js"), ctx, { filename: "lightbox.js" });
  let focused = null;
  const opener = { isConnected: true, focus: (opts) => { focused = opts; } };
  ctx.openLightboxUrls(["data:image/jpeg;base64,BBBB"], 0, opener);
  assert.ok(els.get("lightbox").classList.contains("open"));
  assert.equal(els.get("lightboxCopy").hidden, true);
  assert.equal(els.get("lightboxShare").hidden, true);
  ctx.closeLightbox();
  assert.equal(focused && focused.preventScroll, true);
  assert.equal(els.get("lightboxImg").getAttribute("src"), null, "the preview's bytes are released");
  focused = null;
  ctx.openLightboxUrls(["/media/abc.png"], 0);
  assert.equal(els.get("lightboxCopy").hidden, false, "served media keeps Copy / Share");
  ctx.closeLightbox();
  assert.equal(focused, null, "a card image opened without an opener moves no focus");
});
