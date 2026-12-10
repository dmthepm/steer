// System › Activity › Working: one card per workspace, each minimizable and remembered across polls.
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

// ---- Working groups -------------------------------------------------------------------------------

const groupStub = (items) => {
  const groups = [];
  for (const w of items) {
    let g = groups.find((x) => x.owner === w.owner);
    if (!g) groups.push(g = { owner: w.owner, items: [] });
    g.items.push(w);
  }
  return groups;
};

function loadActivity({ stored = null, storageThrows = false } = {}) {
  const store = new Map(stored === null ? [] : [["steer_activity_collapsed_v1", stored]]);
  const list = { innerHTML: "" };
  const ctx = {
    window: { SteerCore: core },
    esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
    ownerName: (o) => String(o || "").replace(/^./, (c) => c.toUpperCase()),
    catchupButtonHtml: (owner) => `<button class="btn-catchup" type="button" data-owner="${owner}">↻ Catch me up</button>`,
    localStorage: {
      getItem: (k) => { if (storageThrows) throw new Error("denied"); return store.get(k) ?? null; },
      setItem: (k, v) => { if (storageThrows) throw new Error("denied"); store.set(k, v); },
    },
    document: { getElementById: (id) => (id === "waitingList" ? list : null), querySelector: () => null },
    DUMP_SUBJECT_SENTINEL: "operator-dump",
    WORKSPACE_LIST: [],
    Date, Set, Array, String, Number, Math, JSON, console,
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/deck.js"), "utf8"), ctx, { filename: "deck.js" });
  vm.runInContext(read("static/js/owner_chip.js"), ctx, { filename: "owner_chip.js" });
  ctx.groupWaitingByOwnerPwa = groupStub;
  vm.runInContext(read("static/js/activity.js"), ctx, { filename: "activity.js" });
  ctx.waitingItems = [
    { code: "PR1", owner: "product", subject: "Checkout plan", delivery_status: "delivered", waiting_ack: { status: "Canary at 25%", at: new Date().toISOString() } },
    { code: "PR2", owner: "product", subject: "Tone pass", delivery_status: "delivered" },
    { code: "OP1", owner: "ops", subject: "Webhook fix", delivery_status: "delivered" },
  ];
  return { ctx, list, store };
}

test("the Working groups live in System's Activity tab, under the Working chip (no separate Activity page)", () => {
  const html = read("static/index.html");
  const act = html.slice(html.indexOf('id="activityScroll"'), html.indexOf('id="sysScroll"'));
  assert.ok(html.indexOf('id="sysPage"') < html.indexOf('id="activityScroll"'), "Activity's panes are inside #sysPage");
  assert.ok(act.indexOf('id="actSeg-working"') < act.indexOf('id="waitingList"'), "chips sit on top of the panes");
  assert.match(act, /<div class="wait-groups" id="waitingList"><\/div>/);
});

const groupHtml = (html, owner) => {
  const at = html.indexOf(`<section class="wait-group`, html.indexOf(`data-owner="${owner}"`) - 60);
  return html.slice(at, html.indexOf("</section>", at) + 10);
};

test("each workspace renders as its own card with a real toggle button, count and a sibling Catch me up", () => {
  const { ctx, list } = loadActivity();
  ctx.renderWaitingList();
  const html = list.innerHTML;
  assert.equal((html.match(/<section class="wait-group"/g) || []).length, 2, "one standalone card per workspace");
  const product = groupHtml(html, "product");
  assert.match(product, /<button class="wait-group-toggle" type="button" aria-expanded="true" aria-controls="waitGroupRows0"/);
  assert.match(product, /<span class="wait-group-name">Product<\/span><span class="wait-group-count">2<\/span>/);
  // Catch me up sits beside the toggle, never inside it, so its tap can never toggle the card.
  const toggle = product.slice(product.indexOf("<button class=\"wait-group-toggle\""), product.indexOf("</button>") + 9);
  assert.doesNotMatch(toggle, /btn-catchup/);
  assert.match(product, /<\/button>\s*<button class="btn-catchup"/);
  assert.match(product, /<div class="wait-group-rows" id="waitGroupRows0">/);
  assert.equal((product.match(/class="drawer-item tappable wait-row/g) || []).length, 2);
  // D284 row craft stays intact inside the card.
  assert.match(product, /<div class="wait-ack">Canary at 25%<\/div>/);
  assert.match(product, /data-nudge-code="PR1"/);
});

test("minimizing one workspace persists and survives poll re-renders; the other stays open", () => {
  const { ctx, list, store } = loadActivity();
  ctx.renderWaitingList();
  ctx.toggleWaitGroup("product"); // no live node in this stub DOM → falls back to a full re-render
  assert.equal(store.get("steer_activity_collapsed_v1"), JSON.stringify(["product"]));
  for (let i = 0; i < 2; i++) {
    ctx.renderWaitingList(); // background /api/state poll
    const product = groupHtml(list.innerHTML, "product");
    assert.match(product, /<section class="wait-group is-collapsed" data-owner="product">/);
    assert.match(product, /aria-expanded="false"/);
    assert.match(product, /<div class="wait-group-rows" id="waitGroupRows0" hidden>/);
    assert.match(product, /btn-catchup/, "Catch me up stays reachable on a minimized card");
    const ops = groupHtml(list.innerHTML, "ops");
    assert.match(ops, /<section class="wait-group" data-owner="ops">/);
    assert.match(ops, /aria-expanded="true"/);
  }
  ctx.toggleWaitGroup("product");
  assert.equal(store.get("steer_activity_collapsed_v1"), "[]");
  ctx.renderWaitingList();
  assert.doesNotMatch(list.innerHTML, /is-collapsed/);
});

test("toggling flips the live card in place (aria-expanded, hidden rows) without a re-render", () => {
  const { ctx, list } = loadActivity();
  ctx.renderWaitingList();
  const before = list.innerHTML;
  const cls = new Set();
  const btn = { attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } };
  const rows = { hidden: false };
  const group = {
    classList: { toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)) },
    querySelector: (sel) => (sel === ".wait-group-toggle" ? btn : sel === ".wait-group-rows" ? rows : null),
  };
  let selector = "";
  ctx.document.querySelector = (sel) => { selector = sel; return group; };
  ctx.toggleWaitGroup("ops");
  assert.equal(selector, '#waitingList .wait-group[data-owner="ops"]', "scoped to Working (History has its own cards)");
  assert.ok(cls.has("is-collapsed"));
  assert.equal(btn.attrs["aria-expanded"], "false");
  assert.equal(rows.hidden, true);
  assert.equal(list.innerHTML, before, "no re-render, so focus stays on the header button");
});

test("stale, corrupt or unavailable storage is harmless", () => {
  let { ctx, list } = loadActivity({ stored: JSON.stringify(["gone-workspace", 42]) });
  ctx.renderWaitingList();
  assert.doesNotMatch(list.innerHTML, /is-collapsed/);
  assert.doesNotMatch(list.innerHTML, /gone-workspace/);
  ({ ctx, list } = loadActivity({ stored: "{not json" }));
  ctx.renderWaitingList();
  assert.equal((list.innerHTML.match(/aria-expanded="true"/g) || []).length, 2);
  ({ ctx, list } = loadActivity({ storageThrows: true }));
  ctx.renderWaitingList();
  assert.doesNotThrow(() => ctx.toggleWaitGroup("ops"));
});

test("Catch me up stops propagation before anything else", () => {
  const src = read("static/js/api.js");
  const fn = src.slice(src.indexOf("async function requestWorkspaceCatchup("));
  assert.match(fn.slice(0, 120), /if \(ev\) \{ ev\.stopPropagation\(\); ev\.preventDefault\(\); \}/);
});

test("cards are separate hairline cards on --bg with a 44px+ header toggle and reduced-motion chevron", () => {
  assert.match(read("static/index.html"), /<div class="wait-groups" id="waitingList"><\/div>/, "no outer box around the cards");
  assert.match(CSS, /\.wait-group \+ \.wait-group \{ margin-top: var\(--space-4\); \}/);
  assert.match(CSS, /\.wait-group \{[^}]*background: var\(--card\); border: 1px solid var\(--border\); border-radius: var\(--r-sys\)/);
  assert.match(CSS, /\.wait-group-toggle \{[^}]*min-height: 48px/);
  assert.match(CSS, /\.wait-group-toggle:focus-visible \{[^}]*outline: 2px solid/);
  assert.match(CSS, /\.wait-group-name \{[^}]*text-transform: uppercase; color: var\(--ink\)/);
  assert.match(CSS, /\.wait-group-count \{[^}]*tabular-nums/);
  assert.match(CSS, /\.wait-group\.is-collapsed \.wait-group-chev \{ transform: rotate\(-90deg\); \}/);
  assert.match(CSS, /prefers-reduced-motion: reduce\) \{\s*\.wait-group-chev \{ transition: none; \}/);
  const block = CSS.slice(CSS.indexOf(".wait-group + .wait-group"), CSS.indexOf(".btn-catchup {"));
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
  const block = CSS.slice(CSS.indexOf(".composer-attach-bar {"), CSS.indexOf("/* D116: a pasted link sits"));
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
