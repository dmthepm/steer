// One reply dock for every card (reply_dock.js): Steer… / Reply on an open card (Home deck or Card Detail) and
// Follow-up on a closed card raise ONE .composer-dock with Quick-Steer chips above the shared pill, drafts kept per
// card code, the 12s Undo, and the same keyboard lift as Home. The legacy inline steer / follow-up boxes are gone.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const CSS_SRC = read("static/css/components.css");

// ---- A tiny DOM: enough HTML parsing and selector matching to drive the real scripts --------------------------

const VOID = new Set(["input", "img", "br", "hr", "path", "line", "polyline", "polygon", "circle", "rect"]);
const camel = (s) => s.replace(/-(\w)/g, (_, c) => c.toUpperCase());

function makeDoc() {
  const doc = { activeElement: null, listeners: {} };
  function node(tag, attrs = {}) {
    const cls = new Set(String(attrs.class || "").split(/\s+/).filter(Boolean));
    let html = "";
    const n = {
      nodeType: 1, tagName: tag.toUpperCase(), attrs: { ...attrs }, dataset: {}, children: [], parentElement: null,
      value: "", hidden: "hidden" in attrs, disabled: "disabled" in attrs, textContent: "", offsetHeight: 132, scrollHeight: 34,
      listeners: {}, clicks: 0, scrolled: 0,
      style: { props: {}, height: "", setProperty(k, v) { this.props[k] = String(v); }, removeProperty(k) { delete this.props[k]; } },
      classList: {
        add: (...c) => c.forEach((x) => cls.add(x)), remove: (...c) => c.forEach((x) => cls.delete(x)), contains: (c) => cls.has(c),
        toggle(c, on) { const v = on === undefined ? !cls.has(c) : Boolean(on); if (v) cls.add(c); else cls.delete(c); return v; },
      },
      get className() { return [...cls].join(" "); },
      set className(v) { cls.clear(); String(v).split(/\s+/).filter(Boolean).forEach((x) => cls.add(x)); },
      get text() { return n.children.length ? n.children.map((c) => c.text).join("") : n._text || ""; },
      get id() { return n.attrs.id || ""; },
      get isConnected() { let c = n; while (c) { if (c === doc.body) return true; c = c.parentElement; } return false; },
      get firstElementChild() { return n.children[0] || null; },
      get innerHTML() { return html; },
      set innerHTML(v) { html = String(v); n.children = []; parseInto(n, html); },
      get placeholder() { return n.attrs.placeholder || ""; }, set placeholder(v) { n.attrs.placeholder = v; },
      addEventListener(t, fn) { (n.listeners[t] ||= []).push(fn); },
      fire(t, extra = {}) {
        const ev = { type: t, target: n, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...extra };
        for (const fn of n.listeners[t] || []) fn(ev);
        return ev;
      },
      setAttribute(k, v) { n.attrs[k] = String(v); }, getAttribute(k) { return n.attrs[k] ?? null; }, removeAttribute(k) { delete n.attrs[k]; },
      hasAttribute: (k) => k in n.attrs,
      focus() { doc.activeElement = n; }, blur() {}, click() { n.clicks += 1; }, setSelectionRange() {}, scrollIntoView() { n.scrolled += 1; },
      getBoundingClientRect: () => n.rect || { top: 0, bottom: 0, width: 0, height: 0 },
      appendChild(c) { if (c.parentElement) c.remove(); c.parentElement = n; n.children.push(c); return c; },
      append(...cs) { cs.forEach((c) => n.appendChild(c)); },
      insertBefore(c, ref) { c.parentElement = n; const i = n.children.indexOf(ref); n.children.splice(i < 0 ? n.children.length : i, 0, c); return c; },
      remove() { const p = n.parentElement; if (p) p.children = p.children.filter((x) => x !== n); n.parentElement = null; },
      contains(o) { let c = o; while (c) { if (c === n) return true; c = c.parentElement; } return false; },
      matches: (sel) => matches(n, sel),
      closest(sel) { let c = n; while (c) { if (matches(c, sel)) return c; c = c.parentElement; } return null; },
      querySelectorAll(sel) { const out = []; walk(n, (c) => { if (c !== n && matches(c, sel)) out.push(c); }); return out; },
      querySelector(sel) { return n.querySelectorAll(sel)[0] || null; },
    };
    for (const [k, v] of Object.entries(attrs)) if (k.startsWith("data-")) n.dataset[camel(k.slice(5))] = v;
    return n;
  }
  function walk(n, fn) { for (const c of n.children) { fn(c); walk(c, fn); } }
  function matches(n, sel) {
    if (!sel || sel.includes(":scope")) return false;
    const parts = sel.trim().split(/\s+/);
    const last = parts.pop();
    if (!simple(n, last)) return false;
    let c = n.parentElement;
    for (const p of parts.reverse()) { while (c && !simple(c, p)) c = c.parentElement; if (!c) return false; c = c.parentElement; }
    return true;
  }
  function simple(n, sel) {
    const re = /([.#]?)([a-zA-Z0-9_-]+)|\[([a-z0-9-]+)(?:="([^"]*)")?\]/g;
    let m, ok = true, any = false;
    while ((m = re.exec(sel))) {
      any = true;
      if (m[3]) ok = ok && (m[4] === undefined ? m[3] in n.attrs : n.attrs[m[3]] === m[4]);
      else if (m[1] === ".") ok = ok && n.classList.contains(m[2]);
      else if (m[1] === "#") ok = ok && n.id === m[2];
      else ok = ok && n.tagName === m[2].toUpperCase();
    }
    return any && ok;
  }
  function parseInto(root, src) {
    const stack = [root];
    const re = /<(\/?)([a-zA-Z0-9-]+)((?:\s+[^\s=>/]+(?:="[^"]*")?)*)\s*(\/?)>/g;
    let m, last = 0;
    while ((m = re.exec(src))) {
      const [, close, tag, rawAttrs, self] = m;
      const between = src.slice(last, m.index).trim();
      last = re.lastIndex;
      if (between) stack.at(-1)._text = (stack.at(-1)._text || "") + between;
      if (close) { if (stack.length > 1) stack.pop(); continue; }
      const attrs = {};
      for (const a of rawAttrs.matchAll(/([^\s=]+)(?:="([^"]*)")?/g)) attrs[a[1]] = (a[2] ?? "").replace(/&quot;/g, '"').replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
      const el = node(tag.toLowerCase(), attrs);
      stack.at(-1).appendChild(el);
      if (!self && !VOID.has(tag.toLowerCase())) stack.push(el);
    }
  }
  doc.node = node;
  doc.body = node("body");
  doc.documentElement = node("html"); // a sign-out marks the root (blankPrivateViews, api.js)
  doc.createElement = (t) => node(t);
  doc.getElementById = (id) => { let hit = null; walk(doc.body, (c) => { if (!hit && c.id === id) hit = c; }); return hit; };
  doc.querySelector = (sel) => doc.body.querySelector(sel);
  doc.querySelectorAll = (sel) => doc.body.querySelectorAll(sel);
  doc.addEventListener = (t, fn) => { (doc.listeners[t] ||= []).push(fn); };
  doc.tap = (el) => { for (const fn of doc.listeners.click || []) fn({ target: el, preventDefault() {}, stopPropagation() {} }); };
  return doc;
}

// ---- Harness ---------------------------------------------------------------------------------------------------

const WS = [
  { id: "ops", label: "System", letter: "O", kind: "system" },
  { id: "product", label: "Product", letter: "P", kind: "workspace" },
];
const OPEN = { code: "PS1", owner: "product", kind: "decision", status: "open", subject: "Pick a cache", created_at: "2026-12-08T10:00:00Z",
  options: [{ key: "A", label: "Redis", recommended: true }, { key: "B", label: "Memcached" }] };
const NOTICE = { code: "PS2", owner: "product", kind: "notice", status: "open", subject: "Deploy done", created_at: "2026-12-08T10:00:00Z" };
const CLOSED = { code: "PS3", owner: "product", kind: "decision", status: "answered", subject: "Old call", created_at: "2026-12-08T09:00:00Z" };

function load({ postDump, items = [OPEN, NOTICE], server = null } = {}) {
  const doc = makeDoc();
  const store = new Map();
  const log = { decides: [], dumps: [], toasts: [], undos: [], loads: 0, reopened: [], reopenedOwners: [] };
  const labels = Object.fromEntries(WS.map((w) => [w.id, w.label]));
  const ctx = {
    // state.js (D441): these pages are past their sign-in check, so nothing is read-only.
    steerOpenConfirmed: true, steerReadOnly: () => false, steerReadOnlyLabel: () => "", syncReadOnly() {},
    console, URL, JSON, Intl, Date, Math, Promise, Set, Map, setTimeout: () => 0, clearTimeout() {},
    requestAnimationFrame: () => 0,
    CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {}, innerHeight: 844, matchMedia: () => ({ matches: true }) },
    navigator: { onLine: true },
    localStorage: { getItem: () => null, setItem() {} },
    sessionStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
    document: doc,
    WORKSPACE_LIST: WS, WORKSPACE_ENRICHMENT: {}, OWNER_LABELS: labels, pulseTeams: {},
    ownerName: (o) => labels[o] || o,
    allItems: items.slice(), parkedActionItems: [], snoozedItems: [], waitingItems: [], activeDetailItem: null, activeDetailCode: null,
    viewEpoch: 1, activeOwner: "all", sortDir: "newest", lastSystemData: {},
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/, DUMP_SUBJECT_SENTINEL: "operator-dump", UNDO_WINDOW_MS: 12000, UNDO_WINDOW_SECONDS: 12,
    LOCAL_OWNER: "ops", selectedDumpOwner: "", DRAFT_KEY: "steer_draft",
  };
  vm.createContext(ctx);
  // server: the real decide() and offline.js against a fake /api/decide (see fakeServer).
  const files = ["owner_chip.js", "image_files.js", "ui_helpers.js", "undo.js", "deck.js", "api.js", "message_team.js", "context_composer.js", "reply_dock.js"];
  for (const f of server ? ["offline.js", "link.js", ...files] : files) {
    vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  }
  if (!server) ctx.fetchWithin = (url, opts) => ctx.fetch(url, opts); // link.js
  ctx.triggerHaptic = () => {};
  ctx.captureTap = () => {};
  // A refresh that never settles proves nothing waits on it; Undo tests swap in a settling one.
  ctx.loadState = () => { log.loads += 1; return new Promise(() => {}); };
  ctx.openArchivedCard = async (code, _epoch, owner) => { log.reopened.push(code); log.reopenedOwners.push(owner); return false; };
  ctx.toast = (msg, _a, ms) => log.toasts.push({ msg, ms });
  ctx.showUndoToast = (summary, onUndo, ms) => { log.undos.push({ summary, onUndo, ms }); return 1; };
  if (!server) ctx.decide = async (...args) => { log.decides.push(args); };
  ctx.postDump = postDump || (async (payload, atts) => { log.dumps.push({ payload, atts }); return { status: "routed", undo_codes: ["PS9"], undo_token: "tok" }; });
  // Home: the Brain Dump dock and a deck with one card per item, each with its typing CTA.
  const home = doc.node("div", { class: "composer-dock", id: "composerDock" });
  home.innerHTML = `<div class="composer" id="composer"><textarea id="dumpInput"></textarea><button id="dumpBtn"></button></div>`;
  doc.body.appendChild(home);
  const deck = doc.node("div", { id: "deck" });
  doc.body.appendChild(deck);
  for (const it of items) {
    const card = doc.node("article", { class: "card", id: `card-${it.code}` });
    card.innerHTML = ctx.renderActionControls(it, false);
    deck.appendChild(card);
  }
  const page = doc.node("div", { class: "detail-page", id: "detailPage" });
  doc.body.appendChild(page);
  const st = () => vm.runInContext("replyDock", ctx);
  const docks = () => doc.querySelectorAll(".composer-dock").filter((d) => d.id !== "composerDock");
  const trigger = (root, code, mode) => root.querySelector(`[data-reply-code="${code}"][data-reply-mode="${mode}"]`);
  /** Open Card Detail for `item`: the sheet carries the same CTAs (or Follow-up on a closed card). */
  const openDetail = (item) => {
    ctx.activeDetailItem = item;
    ctx.activeDetailCode = item.code;
    page.classList.add("open");
    const closed = item.status !== "open";
    page.innerHTML = `<div class="detail-nav">${ctx.navSystemButtonHtml(item)}</div><div class="detail-scroll" id="detailScroll">${closed
      ? `<div class="detail-follow-up"><button class="btn-steer-full" type="button" data-reply-code="${item.code}" data-reply-mode="followup">Follow-up</button></div>`
      : ctx.renderActionControls(item, true)}</div>`;
    return page;
  };
  if (server) {
    log.shown = [];
    ctx.fetch = server.fetch;
    ctx.newlyArrivedCodes = new Set();
    ctx.lastTapPos = null;
    ctx.renderFilters = () => {};
    ctx.closeDetail = () => { ctx.activeDetailItem = null; ctx.activeDetailCode = null; page.classList.remove("open"); page.innerHTML = ""; };
    // The deck as the operator sees it: one card per item, its revision noted each time it is drawn.
    ctx.renderDeck = () => {
      deck.children = [];
      for (const it of ctx.allItems) {
        const card = doc.node("article", { class: "card", id: `card-${it.code}` });
        card.innerHTML = ctx.renderActionControls(it, false);
        deck.appendChild(card);
        log.shown.push(`${it.code}@${it.revision_count}`);
      }
      ctx.syncReplyDock();
    };
    // A refresh (poll or decide's own) reads the server and redraws the deck.
    ctx.loadState = async () => {
      log.loads += 1;
      ctx.allItems = server.cards().map((c) => ({ ...c }));
      ctx.renderDeck();
    };
  }
  return { ctx, doc, log, store, home, deck, page, st, docks, trigger, openDetail };
}

/** /api/decide as deck_pwa answers it: 409 on a stale expected_revision, a 2xx replayed per idempotency key. */
function fakeServer(cards) {
  const srv = { cards: () => byCode.filter((c) => c.status === "open"), posts: [], decisions: [], hold: null, offline: false };
  const byCode = cards.map((c) => ({ ...c }));
  const done = new Map();
  srv.card = (code) => byCode.find((c) => c.code === code);
  srv.reply = (status, data) => ({ status, ok: status >= 200 && status < 300, text: async () => JSON.stringify(data) });
  srv.fetch = async (url, opts = {}) => {
    assert.equal(url, "/api/decide");
    const body = JSON.parse(opts.body);
    const key = opts.headers["X-Idempotency-Key"];
    srv.posts.push({ body, key });
    if (srv.offline) throw new TypeError("Failed to fetch");
    if (srv.hold) return srv.hold;
    if (done.has(key)) return done.get(key);
    const card = srv.card(body.code);
    if (!card || card.status !== "open") return srv.reply(404, { error: "not open" });
    if (body.expected_revision !== card.revision_count) {
      return srv.reply(409, { error: `${card.code} was revised`, code: card.code, expected_revision: body.expected_revision,
        current_revision: card.revision_count, conflict: true });
    }
    card.status = "answered";
    srv.decisions.push(body);
    const res = srv.reply(200, { ok: true, decision_id: srv.decisions.length });
    done.set(key, res);
    return res;
  };
  return srv;
}

const later = () => { let resolve; const p = new Promise((r) => { resolve = r; }); return { p, resolve }; };
const settle = () => new Promise((r) => setImmediate(r));

const type = (ta, text) => { ta.value = text; ta.fire("input", { inputType: "insertText" }); };

// ---- Tests -----------------------------------------------------------------------------------------------------

test("Deck Steer…: one fixed Home dock with Quick-Steer chips over the pill, ↑ beside the input, keyboard on", () => {
  const { ctx, doc, deck, home, st, docks, trigger } = load();
  const btn = trigger(deck, "PS1", "steer");
  assert.ok(btn, "Steer… carries data-reply-code / data-reply-mode");
  assert.equal(btn.text, "Steer…");
  assert.doesNotMatch(ctx.renderActionControls(OPEN, false), /toggleSteer|steer-box|onclick="toggleDetailSteer/);
  doc.tap(btn);
  const [dock] = docks();
  assert.equal(docks().length, 1, "exactly one reply dock");
  assert.equal(dock.parentElement, doc.body, "Home dock is pinned on <body>, outside #deck, so feed re-renders keep it");
  assert.ok(dock.classList.contains("reply-dock") && dock.classList.contains("is-home") && dock.classList.contains("ctx-dock"));
  assert.ok(home.isConnected, "the Brain Dump dock stays in the DOM; CSS hides it while a reply dock is up");
  assert.match(CSS_SRC, /body:has\(> \.reply-dock\) #composerDock \{ display: none; \}/);
  // Anatomy: chips, then the pill: owner chip + ↳ CODE · Steer × + expand; + · textarea · ↑ in one row.
  const chips = dock.querySelector(".ctx-chips");
  assert.deepEqual(chips.querySelectorAll("[data-qsteer]").map((c) => c.dataset.qsteer), ["fresh", "visual", "second", "option-note"]);
  assert.equal(chips.querySelectorAll(".intent-g").length, 4, "every chip leads with its 12px mono intent shape");
  assert.ok(dock.querySelector(".composer-top .ctx-target"), "owner chip");
  assert.match(ctx._rdHtml(st()), /<span class="ctx-pill" tabindex="-1">↳ <span class="ctx-pill-label">PS1 · Steer<\/span>/);
  assert.equal(dock.querySelector(".ctx-pill-label").text, "PS1 · Steer", "↳ CODE · Steer");
  assert.ok(dock.querySelector(".ctx-pill [data-ctx-x]"), "× inside the context pill");
  assert.ok(dock.querySelector("[data-composer-expand]"), "↗ expand");
  const row = dock.querySelector(".composer-row");
  assert.deepEqual(row.children.map((c) => c.className.split(" ")[0]), ["attach-circle", "composer-input-wrap", "send-circle"],
    "↑ sits on the input's row, never below it");
  assert.equal(row.querySelector(".send-circle").getAttribute("type"), "submit");
  const ta = dock.querySelector("textarea");
  assert.equal(ta.id, "steer-in-PS1");
  assert.equal(ta.getAttribute("placeholder"), "Tell Product how to handle this…");
  assert.equal(doc.activeElement, ta, "an explicit Steer… tap opens the keyboard");
  assert.ok(btn.classList.contains("is-ctx-on") && btn.getAttribute("aria-expanded") === "true");
  assert.equal(st().mode, "steer");
  assert.equal(doc.getElementById("card-PS1").scrolled, 1, "the card scrolls clear of the dock");
});

test("Esc, × and a second tap close the Home dock and bring the dump dock back; another card swaps, never stacks", () => {
  const { doc, deck, st, docks, trigger } = load();
  doc.tap(trigger(deck, "PS1", "steer"));
  docks()[0].fire("keydown", { key: "Escape" });
  assert.equal(docks().length, 0, "Esc closes");
  assert.equal(st(), null);
  doc.tap(trigger(deck, "PS1", "steer"));
  const d = docks()[0];
  d.fire("click", { target: d.querySelector("[data-ctx-x]") });
  assert.equal(docks().length, 0, "× closes");
  doc.tap(trigger(deck, "PS1", "steer"));
  doc.tap(trigger(deck, "PS2", "reply"));
  assert.equal(docks().length, 1, "one dock: Reply on PS2 replaced Steer on PS1");
  assert.equal(st().code, "PS2");
  assert.match(docks()[0].getAttribute("aria-label"), /^Reply on PS2 for Product$/);
  assert.equal(trigger(deck, "PS1", "steer").classList.contains("is-ctx-on"), false);
  doc.tap(trigger(deck, "PS2", "reply"));
  assert.equal(docks().length, 0, "a second tap on the owning trigger closes");
});

test("drafts persist per card code: × keeps text, reopen restores it, Send clears it and steers with the 12s Undo", async () => {
  const { ctx, doc, deck, log, store, st, docks, trigger } = load();
  doc.tap(trigger(deck, "PS1", "steer"));
  type(docks()[0].querySelector("textarea"), "Go with Redis but cap memory");
  assert.equal(store.get("steer_reply_draft:PS1"), "Go with Redis but cap memory");
  vm.runInContext("closeReplyDock()", ctx);
  assert.equal(store.get("steer_reply_draft:PS1"), "Go with Redis but cap memory", "× keeps the draft");
  doc.tap(trigger(deck, "PS2", "reply"));
  assert.equal(docks()[0].querySelector("textarea").value, "", "drafts are per card");
  doc.tap(trigger(deck, "PS1", "steer"));
  const ta = docks()[0].querySelector("textarea");
  assert.equal(ta.value, "Go with Redis but cap memory", "reopen restores the draft");
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.deepEqual(JSON.parse(JSON.stringify(log.decides[0])), ["PS1", "steer", "Go with Redis but cap memory", [], [], { intent: "steer" }]);
  assert.equal(store.has("steer_reply_draft:PS1"), false, "Send clears the draft");
  assert.equal(docks().length, 0, "Send closes the dock (Home's dump dock returns)");
  assert.equal(st(), null);
  // Undo (or a failed send) brings the steer back as the card's draft and re-raises its dock without the keyboard.
  doc.activeElement = null;
  ctx.restoreReplyDraft("PS1", { note: "Go with Redis but cap memory", attachments: [], links: [] });
  assert.equal(docks().length, 1);
  assert.equal(docks()[0].querySelector("textarea").value, "Go with Redis but cap memory");
  assert.notEqual(doc.activeElement, docks()[0].querySelector("textarea"), "a restore never pops the keyboard");
});

test("Send is guarded per card while /api/decide is in flight, and an empty dock never sends", async () => {
  const { ctx, doc, deck, log, docks, trigger } = load();
  doc.tap(trigger(deck, "PS1", "steer"));
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(log.decides.length, 0, "nothing to send");
  type(docks()[0].querySelector("textarea"), "Ship it");
  vm.runInContext("inFlightCodes.add('PS1')", ctx);
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(log.decides.length, 0, "decide() still holds this card");
  vm.runInContext("inFlightCodes.delete('PS1')", ctx);
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(log.decides.length, 1);
  const api = read("static/js/api.js");
  const body = api.slice(api.indexOf("async function decide("), api.indexOf("/* ---- Live New-Card Banner"));
  assert.ok(body.indexOf("inFlightCodes.delete(code);\n    showDecisionUndo") < body.indexOf("await loadState(true);\n  } catch"),
    "decide() releases the card the moment the POST settles, before its refresh");
});

test("Quick-Steer: A + note… fills 'A — ' and focuses; a send chip fires the existing quickSteer and closes the dock", () => {
  const { ctx, doc, deck, log, docks, trigger } = load();
  doc.tap(trigger(deck, "PS1", "steer"));
  const dock = docks()[0];
  const ta = dock.querySelector("textarea");
  type(ta, "keep TTLs short");
  doc.activeElement = null;
  doc.tap(dock.querySelector('[data-qsteer="option-note"]'));
  assert.equal(ta.value, "A — keep TTLs short");
  assert.equal(doc.activeElement, ta);
  assert.equal(log.decides.length, 0, "a fill chip never sends");
  doc.tap(docks()[0].querySelector('[data-qsteer="second"]'));
  assert.equal(docks().length, 0, "a send chip closes the dock");
  const [code, decision, note, atts, links, extra] = log.decides[0];
  assert.deepEqual([code, decision, note, atts.length, links.length], ["PS1", "steer", "", 0, 0]);
  assert.equal(extra.intent, "second_opinion");
  assert.ok(extra.target_provider, "the 2nd opinion carries its default reviewer (Refine… comes from its Undo bar)");
  doc.tap(trigger(deck, "PS1", "steer"));
  doc.tap(docks()[0].querySelector('[data-qsteer="fresh"]'));
  assert.equal(log.decides[1][5].intent, "freshness");
  assert.match(read("static/js/api.js"), /\(!extra\.intent \|\| extra\.intent === "steer"\)/, "a chip's fixed note is never restored as a draft");
});

test("photo attachments: + opens the picker, 64px Lightbox tiles render in the pill, files ride the steer and clear", async () => {
  const { ctx, doc, deck, log, docks, trigger } = load();
  doc.tap(trigger(deck, "PS1", "steer"));
  const dock = docks()[0];
  const plus = dock.querySelector("[data-reply-attach]");
  dock.fire("click", { target: plus });
  assert.equal(dock.querySelector("[data-reply-files]").clicks, 1, "+ opens the photo / markdown picker");
  assert.match(dock.querySelector("[data-reply-files]").getAttribute("accept"), /image\/\*.*\.md/);
  const shot = { name: "shot.png", mime: "image/png", data_b64: "AAAA", previewUrl: "data:image/png;base64,AAAA", size: 9, isImage: true };
  ctx.__shot = shot;
  vm.runInContext("steerAttachments.PS1 = [__shot]; steerLinks.PS1 = ['https://example.com/a'];", ctx);
  ctx.renderSteerAttachments("PS1");
  const bar = dock.querySelector(".composer-attach-bar");
  assert.equal(bar.id, "steer-att-PS1");
  assert.ok(bar.classList.contains("has-files"));
  assert.ok(bar.querySelector(".att-thumb .att-thumb-open[data-preview-file]"), "image is a tappable Lightbox tile");
  assert.equal(bar.parentElement, dock.querySelector(".composer"), "the strip lives inside the pill, above its input row");
  vm.runInContext("closeReplyDock()", ctx);
  doc.tap(trigger(deck, "PS1", "steer"));
  assert.ok(docks()[0].querySelector(".att-thumb"), "× keeps files with the draft");
  await ctx.submitReplyDock({ preventDefault() {} });
  const [, , note, atts, links] = log.decides[0];
  assert.equal(note, "");
  assert.equal(atts[0].name, "shot.png");
  assert.deepEqual([...links], ["https://example.com/a"]);
  assert.equal(vm.runInContext("steerAttachments.PS1", ctx), undefined, "sent files leave the draft");
});

test("Card Detail Reply: the dock mounts inside #detailPage (no Home dock) and Detail re-render closes it", () => {
  const { ctx, doc, page, st, docks, trigger, openDetail } = load();
  openDetail(NOTICE);
  doc.tap(trigger(page, "PS2", "reply"));
  const [dock] = docks();
  assert.equal(docks().length, 1);
  assert.equal(dock.parentElement, page, "in the open sheet's flex column, so the sheet's keyboard pin lifts it");
  assert.equal(dock.classList.contains("is-home"), false);
  assert.equal(dock.getAttribute("aria-label"), "Reply on PS2 for Product");
  assert.equal(dock.querySelector(".composer-top .ctx-target"), null, "Detail direct Reply omits redundant team chip");
  assert.doesNotMatch(ctx._rdHtml(st()), /↳/, "Detail direct Reply omits cross-reference arrow");
  assert.equal(dock.querySelector(".ctx-pill-label").text, "Reply");
  assert.ok(dock.querySelector(".ctx-pill [data-ctx-x]"), "Detail direct Reply keeps close button");
  assert.ok(dock.querySelector(".ctx-chips [data-qsteer-detail]"), "Detail chips flag Detail");
  assert.equal(dock.querySelector("textarea").getAttribute("placeholder"), "Reply to Product…");
  assert.equal(st().page, page);
  type(dock.querySelector("textarea"), "Thanks, verified");
  vm.runInContext("closeReplyDock({ restoreFocus: false })", ctx);
  assert.equal(docks().length, 0);
  assert.match(read("static/js/detail.js"), /if \(typeof closeReplyDock === "function"\) closeReplyDock\(\{ restoreFocus: false \}\);\n  activeDetailCode = code;/);
  assert.match(read("static/js/state.js"), /closeContextComposer\(\{ restoreFocus: false, page \}\);\n  if \(typeof closeReplyDock === "function"\) closeReplyDock/);
});

test("single dock with >_ System: the cross-card composer replaces the reply dock (draft kept) and back again", () => {
  const { ctx, doc, page, store, st, docks, trigger, openDetail } = load();
  openDetail(OPEN);
  doc.tap(trigger(page, "PS1", "steer"));
  type(docks()[0].querySelector("textarea"), "Half-typed steer");
  const sys = page.querySelector(".nav-sys");
  assert.ok(sys, ">_ shows on a business card");
  ctx.openContextComposer({ kind: "card", id: "PS1" }, { owner: "ops", label: "PS1 · Product", page, starters: [] });
  assert.equal(docks().length, 1, "never two docks");
  assert.ok(docks()[0].querySelector(".composer-top .ctx-target"), "cross-card >_ keeps target team chip");
  assert.match(ctx._ctxDockHtml(vm.runInContext("ctxComposer", ctx)), /<span class="ctx-pill" tabindex="-1">↳ <span class="ctx-pill-label">PS1 · Product<\/span>/, "cross-card >_ keeps context arrow");
  assert.equal(docks()[0].querySelector(".ctx-pill-label").text, "PS1 · Product");
  assert.equal(docks()[0].classList.contains("reply-dock"), false, "the System dock took its place");
  assert.equal(st(), null);
  assert.equal(store.get("steer_reply_draft:PS1"), "Half-typed steer", "the steer draft survives the swap");
  doc.tap(trigger(page, "PS1", "steer"));
  assert.equal(docks().length, 1, "and back: Steer… replaces the System dock");
  assert.ok(docks()[0].classList.contains("reply-dock"));
  assert.equal(docks()[0].querySelector("textarea").value, "Half-typed steer");
  assert.equal(vm.runInContext("ctxComposer", ctx), null);
});

test("closed card Follow-up: same dock in Detail, posts parent_code, clears, 12s Undo, guard released when the POST settles", async () => {
  let settle;
  const pending = new Promise((r) => { settle = r; });
  const sent = [];
  const { ctx, doc, page, log, store, docks, trigger, openDetail } = load({
    items: [OPEN], postDump: async (payload, atts) => { sent.push({ payload, atts }); return pending; },
  });
  openDetail(CLOSED);
  doc.tap(trigger(page, "PS3", "followup"));
  const dock = docks()[0];
  assert.equal(dock.parentElement, page);
  assert.equal(dock.querySelector(".ctx-chips"), null, "no Quick-Steer chips on a closed card");
  assert.ok(dock.querySelector(".fu-stashed-bar"));
  assert.equal(dock.getAttribute("aria-label"), "Follow-up on PS3 for Product");
  assert.equal(dock.querySelector(".composer-top .ctx-target"), null, "Detail direct Follow-up omits redundant team chip");
  assert.doesNotMatch(ctx._rdHtml(vm.runInContext("replyDock", ctx)), /↳/, "Detail direct Follow-up omits cross-reference arrow");
  assert.equal(dock.querySelector(".ctx-pill-label").text, "Follow-up");
  assert.equal(dock.querySelector("textarea").getAttribute("placeholder"), "Write a note to Product…");
  type(dock.querySelector("textarea"), "Also bump the TTL");
  const run = ctx.submitReplyDock({ preventDefault() {} });
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(sent.length, 1, "a double tap while the POST is in flight sends once");
  assert.equal(vm.runInContext("replyBusy.has('PS3')", ctx), true);
  settle({ status: "routed", undo_codes: ["PS9"], undo_token: "tok", routes: [{ action: "route", code: "PS9", owner: "product" }] });
  await run;
  assert.equal(vm.runInContext("replyBusy.has('PS3')", ctx), false, "released as soon as the POST settles");
  assert.equal(log.loads, 1, "the refresh is fired, not awaited (the never-settling loadState did not block)");
  assert.deepEqual(JSON.parse(JSON.stringify(sent[0].payload)), { owner: "product", parent_code: "PS3", text: "Also bump the TTL", delay_seconds: 12 });
  assert.equal(store.has("steer_reply_draft:PS3"), false, "Send clears the draft");
  assert.equal(docks().length, 0);
  assert.equal(log.undos.length, 1);
  assert.equal(log.undos[0].ms, 12000);
  assert.equal(log.reopened.length, 1);
  assert.deepEqual(log.reopened, ["PS3"], "a routed follow-up reopens the card on its Thread");
});

test("D422 r5 finding 5: the refresh after a scoped follow-up keeps the card's workspace", async () => {
  // Two workspaces share the code A1 (`Ops` is a retired id beside today's `ops`). The follow-up was sent with the
  // card's own owner; on af3e185 the refresh that followed asked for /api/item/A1 with no owner, got the 409 a
  // shared code earns, and closed Detail on a card that had just been answered.
  for (const owner of ["ops", "Ops"]) {
    const card = { ...CLOSED, code: "A1", owner };
    const fetched = [];
    const { ctx, doc, page, log, docks, trigger, openDetail } = load({ items: [OPEN] });
    openDetail(card);
    doc.tap(trigger(page, "A1", "followup"));
    type(docks()[0].querySelector("textarea"), "And the runbook?");
    await ctx.submitReplyDock({ preventDefault() {} });
    assert.equal(log.dumps[0].payload.owner, owner, "the follow-up names the card's workspace exactly");
    assert.deepEqual([log.reopened, log.reopenedOwners], [["A1"], [owner]], "and so does the refresh that follows it");
    // The refresh itself: with the owner it asks for that workspace's card; a bare code is what the server refuses.
    ctx.fetch = async (url) => { fetched.push(url); return { status: 409, ok: false, json: async () => ({ error: "ambiguous code" }) }; };
    ctx._hideSystemPage = ctx._hideDetailPage = ctx._syncBodyOverflow = () => {};
    vm.runInContext(read("static/js/api.js").match(/async function openArchivedCard[\s\S]*?\n}\n/)[0], ctx);
    await vm.runInContext(`openArchivedCard("A1", null, ${JSON.stringify(owner)})`, ctx);
    assert.deepEqual(fetched, [`/api/item/A1?owner=${owner}`]);
  }
});

test("pending follow-up POST preserves new edits and attachments made in the open dock", async () => {
  let settle;
  const pending = new Promise((r) => { settle = r; });
  const { ctx, doc, page, log, store, docks, trigger, openDetail } = load({
    postDump: async () => pending,
  });
  ctx.addSteerFiles = async (code, fl) => {
    const arr = vm.runInContext(`steerAttachments[${JSON.stringify(code)}] || (steerAttachments[${JSON.stringify(code)}] = [])`, ctx);
    for (const f of fl) arr.push({ name: f.name, mime: f.type, data_b64: "AAAA", previewUrl: "data:image/png;base64,AAAA", size: 9, isImage: true });
    ctx.renderSteerAttachments(code);
  };
  openDetail(CLOSED);
  doc.tap(trigger(page, "PS3", "followup"));
  const dock = docks()[0];
  const ta = dock.querySelector("textarea");
  type(ta, "First follow-up");
  const run = ctx.submitReplyDock({ preventDefault() {} });

  // While the POST is still in flight, user types newer text and adds an attachment.
  type(ta, "Second follow-up while first is sending");
  const input = dock.querySelector("[data-reply-files]");
  input.files = [{ name: "while-pending.png", type: "image/png" }];
  input.fire("change");
  await Promise.resolve();

  settle({ status: "routed", undo_codes: ["PS9"], undo_token: "tok", routes: [{ action: "route", code: "PS9", owner: "product" }] });
  await run;

  assert.equal(docks().length, 1, "open dock with newer edits stays open");
  assert.equal(docks()[0].querySelector("textarea").value, "Second follow-up while first is sending");
  assert.equal(store.get("steer_reply_draft:PS3"), "Second follow-up while first is sending");
  const atts = vm.runInContext("steerAttachments.PS3", ctx);
  assert.equal(atts.length, 1, "attachment added mid-POST is preserved");
  assert.equal(atts[0].name, "while-pending.png");
  assert.deepEqual(log.reopened, [], "does not yank open Detail dock while user is typing a newer draft");
});

test("pending follow-up POST preserves attachment-only addition even when text is unchanged", async () => {
  let settle;
  const pending = new Promise((r) => { settle = r; });
  const { ctx, doc, page, store, docks, trigger, openDetail } = load({
    postDump: async () => pending,
  });
  openDetail(CLOSED);
  doc.tap(trigger(page, "PS3", "followup"));
  const dock = docks()[0];
  type(dock.querySelector("textarea"), "Same text");
  const run = ctx.submitReplyDock({ preventDefault() {} });

  // Simulate paste / attachment mutation directly into steerAttachments while POST is pending.
  ctx.__midShot = { name: "pasted-mid-post.png", mime: "image/png", data_b64: "BBBB", previewUrl: "data:image/png;base64,BBBB", size: 9, isImage: true };
  vm.runInContext("steerAttachments.PS3 = [__midShot];", ctx);

  settle({ status: "routed", undo_codes: ["PS11"], undo_token: "tok3", routes: [{ action: "route", code: "PS11", owner: "product" }] });
  await run;

  assert.equal(docks().length, 1, "dock stays open when a new attachment was added mid-POST");
  assert.equal(store.get("steer_reply_draft:PS3"), "Same text");
  assert.equal(vm.runInContext("steerAttachments.PS3[0].name", ctx), "pasted-mid-post.png");
});

test("pending follow-up POST preserves newer draft and attachment saved by closing the dock mid-request", async () => {
  let settle;
  const pending = new Promise((r) => { settle = r; });
  const { ctx, doc, page, store, docks, trigger, openDetail } = load({
    postDump: async () => pending,
  });
  ctx.addSteerFiles = async (code, fl) => {
    const arr = vm.runInContext(`steerAttachments[${JSON.stringify(code)}] || (steerAttachments[${JSON.stringify(code)}] = [])`, ctx);
    for (const f of fl) arr.push({ name: f.name, mime: f.type, data_b64: "AAAA", previewUrl: "data:image/png;base64,AAAA", size: 9, isImage: true });
    ctx.renderSteerAttachments(code);
  };
  openDetail(CLOSED);
  doc.tap(trigger(page, "PS3", "followup"));
  const dock = docks()[0];
  type(dock.querySelector("textarea"), "Initial note");
  const run = ctx.submitReplyDock({ preventDefault() {} });

  // While the POST is pending, user edits the dock, attaches a file, and closes the dock to save the draft.
  type(dock.querySelector("textarea"), "Saved before close");
  const input = dock.querySelector("[data-reply-files]");
  input.files = [{ name: "saved-shot.png", type: "image/png" }];
  input.fire("change");
  await Promise.resolve();
  dock.fire("click", { target: dock.querySelector("[data-ctx-x]") });
  assert.equal(docks().length, 0);
  assert.equal(store.get("steer_reply_draft:PS3"), "Saved before close");

  settle({ status: "routed", undo_codes: ["PS10"], undo_token: "tok2", routes: [{ action: "route", code: "PS10", owner: "product" }] });
  await run;

  // Saved draft & attachment survive settlement and reappear when the dock is reopened.
  assert.equal(store.get("steer_reply_draft:PS3"), "Saved before close");
  const atts = vm.runInContext("steerAttachments.PS3", ctx);
  assert.equal(atts.length, 1);
  assert.equal(atts[0].name, "saved-shot.png");
  doc.tap(trigger(page, "PS3", "followup"));
  assert.equal(docks()[0].querySelector("textarea").value, "Saved before close");
});

test("held follow-up draft preservation: keeps draft in the open dock and warns for 6s", async () => {
  const { ctx, doc, page, log, store, docks, trigger, openDetail } = load({
    postDump: async () => ({ status: "held", route_method: "credential_hold", reason: "credential_keyword" }),
  });
  openDetail(CLOSED);
  doc.tap(trigger(page, "PS3", "followup"));
  type(docks()[0].querySelector("textarea"), "password=hunter2");
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(docks().length, 1, "the dock stays up");
  assert.equal(docks()[0].querySelector("textarea").value, "password=hunter2");
  assert.equal(store.get("steer_reply_draft:PS3"), "password=hunter2");
  assert.equal(log.toasts.length, 1);
  assert.match(log.toasts[0].msg, /Held:.*draft kept/i);
  assert.equal(log.toasts[0].ms, 6000);
  assert.equal(log.undos.length, 0);
  assert.equal(log.loads, 0, "never reloads over a held draft");
  assert.equal(vm.runInContext("replyBusy.size", ctx), 0);
});

test("follow-up Undo restores into the empty Follow-up dock; a newer draft wins and the old one waits in the strip", async () => {
  const { ctx, doc, page, log, docks, trigger, openDetail } = load();
  ctx.fetch = async () => ({ status: 200, ok: true, text: async () => "{}" });
  ctx.loadState = async () => {};
  openDetail(CLOSED);
  doc.tap(trigger(page, "PS3", "followup"));
  type(docks()[0].querySelector("textarea"), "First note");
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(docks().length, 0);
  await log.undos[0].onUndo();
  assert.equal(docks().length, 1, "Undo raises the card's Follow-up dock");
  assert.equal(docks()[0].querySelector("textarea").value, "First note");
  assert.equal(log.toasts.at(-1).msg, "Follow-up cancelled");
  await ctx.submitReplyDock({ preventDefault() {} });
  doc.tap(trigger(page, "PS3", "followup"));
  type(docks()[0].querySelector("textarea"), "Newer note");
  await log.undos[1].onUndo();
  assert.equal(docks()[0].querySelector("textarea").value, "Newer note", "never overwrites newer text");
  assert.equal(log.toasts.at(-1).msg, "Follow-up cancelled — kept newer draft");
  const strip = docks()[0].querySelector(".fu-stashed-bar");
  assert.equal(strip.hidden, false);
  assert.match(strip.innerHTML, /Cancelled: “First note”/);
  assert.doesNotMatch(read("static/js/reply_dock.js").slice(read("static/js/reply_dock.js").indexOf('fetch("/api/dump/undo"')), /openArchivedCard/);
});

test("keyboard lift: updateDockKeyboardOffset lifts the Home dock by the keyboard and pins the Detail dock to the sheet", () => {
  const { ctx, doc, deck, page, docks, trigger, openDetail } = load();
  doc.tap(trigger(deck, "PS1", "steer"));
  ctx.window.visualViewport = { height: 508, offsetTop: 0 };
  doc.documentElement = doc.node("html");
  doc.documentElement.clientHeight = 844;
  ctx.updateDockKeyboardOffset({ skipActiveScroll: true });
  const homeDock = docks()[0];
  assert.equal(homeDock.style.props["--kb-offset"], "336px", "Home dock rides bottom: var(--kb-offset)");
  assert.ok(homeDock.classList.contains("kb-open"));
  assert.match(CSS_SRC, /\.reply-dock\.is-home \{ position: fixed; left: 0; right: 0; bottom: var\(--kb-offset, 0px\); z-index: var\(--z-dock\); \}/);
  // Detail: the sheet is pinned to the visual viewport (top 0, height 508), so the dock needs no extra offset.
  openDetail(NOTICE);
  doc.tap(trigger(page, "PS2", "reply"));
  page.rect = { top: 0, bottom: 508, width: 390, height: 508 };
  ctx.updateDockKeyboardOffset({ skipActiveScroll: true });
  const detailDock = docks()[0];
  assert.equal(detailDock.parentElement, page);
  assert.equal(detailDock.style.props["--kb-offset"], "0px", "flush above the keyboard bar");
  assert.equal(page.style.props["--kb-offset"], "0px");
  assert.match(CSS_SRC, /html\.kb-open \.detail-page\.open:has\(\.composer-dock\) \{\n  top: var\(--vv-top, 0px\);\n  height: var\(--vv-height, 100%\);\n  bottom: auto;\n  overflow: hidden;\n  box-shadow: 0 50vh 0 100vh var\(--bg\);/);
  // A sheet not yet pinned (iOS mid-animation) lifts the dock by the overlap instead.
  page.rect = { top: 0, bottom: 844, width: 390, height: 844 };
  ctx.updateDockKeyboardOffset({ skipActiveScroll: true });
  assert.equal(detailDock.style.props["--kb-offset"], "336px");
  // Direct Detail Steer also uses the minimal header without redundant team chip or ↳ CODE.
  openDetail(OPEN);
  doc.tap(trigger(page, "PS1", "steer"));
  const directSteer = docks()[0];
  assert.equal(directSteer.querySelector(".composer-top .ctx-target"), null);
  assert.doesNotMatch(ctx._rdHtml(vm.runInContext("replyDock", ctx)), /↳/);
  assert.equal(directSteer.querySelector(".ctx-pill-label").text, "Steer");
  assert.ok(directSteer.querySelector(".ctx-pill [data-ctx-x]"));
  assert.ok(directSteer.querySelector(".expand-btn"));
  // 1-axis horizontal chip scrollers with real vertical padding and zero negative vertical ::before overhang.
  assert.doesNotMatch(CSS_SRC, /\.ctx-chips \.qsteer-chip::before/);
  for (const sel of [".ctx-chips", ".routine-chips", ".quick-tags"]) {
    const start = CSS_SRC.indexOf(`\n${sel} {`);
    assert.ok(start >= 0, `${sel} rule exists`);
    const body = CSS_SRC.slice(start, CSS_SRC.indexOf("}", start));
    assert.match(body, /overflow-y:\s*hidden;/, `${sel} locks vertical overflow`);
    assert.match(body, /touch-action:\s*pan-x;/, `${sel} locks 1-axis pan-x`);
    assert.match(body, /overscroll-behavior-x:\s*contain;/, `${sel} contains horizontal overscroll`);
  }
});

test("a Home dock whose card leaves the deck steps aside with its draft; legacy inline boxes and dead CSS are gone", () => {
  const { ctx, doc, deck, store, docks, trigger } = load();
  doc.tap(trigger(deck, "PS1", "steer"));
  type(docks()[0].querySelector("textarea"), "keep me");
  deck.querySelector("#card-PS1").remove();
  ctx.syncReplyDock();
  assert.equal(docks().length, 0);
  assert.equal(store.get("steer_reply_draft:PS1"), "keep me");
  const js = ["deck.js", "detail.js", "api.js", "ui_helpers.js"].map((f) => read(`static/js/${f}`)).join("\n");
  for (const gone of ["steer-box", "steer-in-${", "toggleSteer", "sendSteer", "toggleDetailSteer", "sendDetailSteer", "detail-steer",
    "bindFollowUpComposer", "followUpText", "follow-up-box", "btn-steer-send", "handleSteerFileChange", "focusedSteer"]) {
    assert.ok(!js.includes(gone), `legacy ${gone} removed`);
  }
  for (const gone of [".steer-box", ".steer-footer", ".steer-attach-btn", ".btn-steer-send", ".btn-cancel", ".follow-up-box", ".detail-actions.steering"]) {
    assert.ok(!CSS_SRC.includes(gone), `dead CSS ${gone} removed`);
  }
  const src = read("static/js/reply_dock.js");
  assert.doesNotMatch(src, /onclick="/, "listeners and data-* only");
  assert.ok(Buffer.byteLength(src) <= 24000, "reply_dock.js stays inside the new-file budget");
  const html = read("static/index.html");
  assert.ok(html.indexOf("/static/js/context_composer.js") < html.indexOf("/static/js/reply_dock.js"));
  assert.ok(html.indexOf("/static/js/reply_dock.js") < html.indexOf("/static/js/app.js"));
  assert.ok(read("static_assets.py").includes('"/static/js/reply_dock.js"'));
});

test("Home quick tags: selected is the inverted ink fill; an unselected System tag is a quiet hairline, never look-alike", () => {
  const rule = (sel) => {
    const at = CSS_SRC.indexOf(`\n${sel} {`);
    assert.ok(at >= 0, `${sel} exists`);
    return CSS_SRC.slice(at, CSS_SRC.indexOf("}", at));
  };
  const sel = rule(".qtag.selected");
  assert.match(sel, /background: var\(--ink\);/);
  assert.match(sel, /color: var\(--bg\);/);
  assert.match(sel, /border-color: var\(--ink\);/);
  const sys = rule(".qtag.is-system:not(.selected)");
  assert.match(sys, /border-color: var\(--border\);/);
  assert.match(sys, /color: var\(--body\);/);
  assert.match(sys, /background: transparent;/);
  for (const tok of ["--ink", "--bg", "--accent-line", "--accent-tint"]) assert.ok(!sys.includes(tok), `unselected System avoids ${tok}`);
  assert.doesNotMatch(CSS_SRC, /\.qtag\.is-system\.selected \{[^}]*accent/, "no System-only selected override undercuts the fill");
});

// ---- D463: a reply typed on a card that was revised meanwhile is never lost, and never lands unseen ------------

const REV2 = { ...NOTICE, revision_count: 2, subject: "Smoke checks failing tonight are billing" };
const REV3 = { revision_count: 3, subject: "Progress rail slips until billing is fixed" };

test("D463: Detail on rev 2, poll brings rev 3: the 409 keeps the reply once, shows rev 3, and only ONE explicit ↑ resends", async () => {
  const server = fakeServer([REV2]);
  const { ctx, doc, log, store, page, docks, trigger, openDetail } = load({ items: [REV2], server });
  openDetail({ ...REV2 });
  Object.assign(server.card("PS2"), REV3); // the agent revises the card while it is open
  await ctx.loadState(); // the poll lands rev 3 on the deck; Detail still shows its rev 2 snapshot
  doc.tap(trigger(page, "PS2", "reply"));
  type(docks()[0].querySelector("textarea"), "Audit the checks deeply");
  vm.runInContext("steerLinks.PS2 = ['https://example.com/run/1']", ctx);
  await ctx.submitReplyDock({ preventDefault() {} });
  await settle();
  assert.equal(server.posts.length, 1);
  assert.equal(server.posts[0].body.expected_revision, 2, "the reply is pinned to the revision it was typed against");
  assert.equal(server.decisions.length, 0, "rev 3 never took a reply typed against rev 2");
  assert.ok(log.toasts.some((t) => t.msg === "Card changed. Review it, then send."));
  assert.equal(log.shown.at(-1), "PS2@3", "the revised card is on screen");
  const ta = docks()[0].querySelector("textarea");
  assert.equal(ta.value, "Audit the checks deeply", "the text is kept, once");
  assert.equal(store.get("steer_reply_draft:PS2"), "Audit the checks deeply");
  assert.deepEqual([...vm.runInContext("steerLinks.PS2", ctx)], ["https://example.com/run/1"], "links kept once");
  assert.equal(server.posts.length, 1, "nothing resends by itself");
  // The operator reviews rev 3 and sends: a new submission against rev 3, under a new key.
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(server.posts.length, 2);
  assert.equal(server.posts[1].body.expected_revision, 3);
  assert.notEqual(server.posts[1].key, server.posts[0].key);
  assert.equal(server.decisions.length, 1);
  assert.equal(server.decisions[0].note, "Audit the checks deeply");
  assert.deepEqual(server.decisions[0].links, ["https://example.com/run/1"]);
});

test("D463: a Home dock typed on rev 2 stays pinned when a poll redraws the card as rev 3 under it", async () => {
  const server = fakeServer([REV2]);
  const { ctx, doc, deck, log, docks, trigger } = load({ items: [REV2], server });
  doc.tap(trigger(deck, "PS2", "reply"));
  type(docks()[0].querySelector("textarea"), "Audit the checks deeply");
  Object.assign(server.card("PS2"), REV3);
  await ctx.loadState();
  assert.equal(docks().length, 1, "the dock rides through the poll");
  await ctx.submitReplyDock({ preventDefault() {} });
  await settle();
  assert.equal(server.posts[0].body.expected_revision, 2);
  assert.equal(server.decisions.length, 0);
  assert.equal(log.shown.at(-1), "PS2@3");
  assert.equal(docks()[0].querySelector("textarea").value, "Audit the checks deeply");
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.deepEqual(server.posts.map((p) => p.body.expected_revision), [2, 3]);
  assert.equal(server.decisions.length, 1);
});

test("D463: a restored reply joins a newer draft once; restoring twice is the same as once", () => {
  const { ctx, doc, deck, store, docks, trigger } = load();
  doc.tap(trigger(deck, "PS2", "reply"));
  type(docks()[0].querySelector("textarea"), "newer thought");
  const draft = { note: "older reply", attachments: [], links: ["https://example.com/a"], rev: 2 };
  ctx.restoreReplyDraft("PS2", draft);
  ctx.restoreReplyDraft("PS2", draft);
  assert.equal(docks()[0].querySelector("textarea").value, "newer thought\n\nolder reply");
  assert.equal(store.get("steer_reply_draft:PS2"), "newer thought\n\nolder reply");
  assert.deepEqual([...vm.runInContext("steerLinks.PS2", ctx)], ["https://example.com/a"]);
});

test("D463: ✓ Got it sends the owning dock's typed reply; with no text it is a plain ack; another card's text stays put", async () => {
  const server = fakeServer([{ ...OPEN, revision_count: 1 }, REV2]);
  const { ctx, doc, deck, docks, trigger } = load({ items: [{ ...OPEN, revision_count: 1 }, REV2], server });
  assert.match(ctx.renderActionControls(REV2, false), /onclick="captureTap\(event\);ackCard\('PS2'\)">✓ Got it/);
  doc.tap(trigger(deck, "PS2", "reply"));
  type(docks()[0].querySelector("textarea"), "Audit the checks deeply");
  await ctx.ackCard("PS2");
  assert.equal(server.decisions.length, 1);
  assert.equal(server.decisions[0].decision, "steer");
  assert.equal(server.decisions[0].note, "Audit the checks deeply");
  // Another card's open dock is not this card's reply.
  const s2 = fakeServer([REV2, { ...NOTICE, code: "PS4", revision_count: 1 }]);
  const h = load({ items: [REV2, { ...NOTICE, code: "PS4", revision_count: 1 }], server: s2 });
  h.doc.tap(h.trigger(h.deck, "PS4", "reply"));
  type(h.docks()[0].querySelector("textarea"), "for PS4 only");
  await h.ctx.ackCard("PS2");
  assert.equal(s2.decisions[0].decision, "ack");
  assert.equal(s2.decisions[0].note, "");
  assert.equal(h.docks()[0].querySelector("textarea").value, "for PS4 only");
  assert.equal(h.store.get("steer_reply_draft:PS4"), "for PS4 only");
});

test("D463: the offline path is no worse: a network error queues once under the original key; offline photos stay local", async () => {
  const server = fakeServer([REV2]);
  const { ctx, doc, deck, log, store, docks, trigger } = load({ items: [REV2], server });
  doc.tap(trigger(deck, "PS2", "reply"));
  type(docks()[0].querySelector("textarea"), "Audit the checks deeply");
  server.offline = true;
  await ctx.submitReplyDock({ preventDefault() {} });
  const rows = await vm.runInContext("idbListOutbox()", ctx);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].idempotency_key, server.posts[0].key, "queued under the key the failed POST carried");
  assert.equal(rows[0].payload.expected_revision, 2);
  assert.equal(rows[0].payload.note, "Audit the checks deeply");
  assert.equal(rows[0].tried, true);
  assert.equal(log.undos.length, 0, "it may already be on the desk, so there is no Undo to promise");
  assert.equal(log.toasts.at(-1).msg, "Not confirmed. Steer will retry");
  assert.equal(docks().length, 0, "one retry path: the queued reply is not also left in a dock to send again");
  assert.equal(store.has("steer_reply_draft:PS2"), false);
  // Offline with a photo: nothing is sent or queued, and the text and photo stay on the card.
  const s2 = fakeServer([REV2]);
  const h = load({ items: [REV2], server: s2 });
  h.ctx.navigator.onLine = false;
  const photo = { name: "a.png", mime: "image/png", data_b64: "AA==" };
  h.doc.tap(h.trigger(h.deck, "PS2", "reply"));
  type(h.docks()[0].querySelector("textarea"), "see photo");
  vm.runInContext("steerAttachments.PS2 = [__p]", Object.assign(h.ctx, { __p: photo }));
  await h.ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(s2.posts.length, 0);
  assert.equal((await vm.runInContext("idbListOutbox()", h.ctx)).length, 0);
  assert.equal(h.store.get("steer_reply_draft:PS2"), "see photo");
  assert.deepEqual([...vm.runInContext("steerAttachments.PS2", h.ctx)], [photo]);
});

for (const [status, body] of [[409, { error: "revised", current_revision: 3, conflict: true }], [502, { error: "Bad gateway" }]]) {
  test(`D463: a ${status} that lands after sign-out restores nothing (text, links or dock)`, async () => {
    const server = fakeServer([REV2]);
    const { ctx, doc, deck, store, docks, trigger } = load({ items: [REV2], server });
    doc.tap(trigger(deck, "PS2", "reply"));
    type(docks()[0].querySelector("textarea"), "Audit the checks deeply");
    vm.runInContext("steerLinks.PS2 = ['https://example.com/run/1']", ctx);
    const gate = later();
    server.hold = gate.p;
    const sent = ctx.submitReplyDock({ preventDefault() {} });
    await settle();
    await vm.runInContext("purgeOfflineDataOnAuthFailure()", ctx); // signed out while the POST is out
    gate.resolve(server.reply(status, body));
    await sent;
    await settle();
    assert.equal(store.has("steer_reply_draft:PS2"), false);
    assert.equal(vm.runInContext("steerLinks.PS2", ctx), undefined);
    assert.equal(docks().length, 0);
  });
}

test("D463: a reply refused because its card folded into another moves there, pinned only once that card is shown", async () => {
  const server = fakeServer([REV2, { ...NOTICE, code: "PS5", revision_count: 4, status: "closed" }]);
  const { ctx, doc, deck, log, store, docks, trigger } = load({ items: [REV2], server });
  doc.tap(trigger(deck, "PS2", "reply"));
  type(docks()[0].querySelector("textarea"), "Audit the checks deeply");
  server.card("PS2").status = "delivered";
  server.card("PS5").status = "open";
  server.hold = Promise.resolve(server.reply(409, { error: "folded", folded_into: "PS5", current_revision: 2, conflict: true }));
  await ctx.submitReplyDock({ preventDefault() {} });
  server.hold = null;
  assert.equal(log.shown.at(-1), "PS5@4");
  assert.equal(store.get("steer_reply_draft:PS5"), "Audit the checks deeply");
  assert.equal(docks()[0].getAttribute("data-reply-dock"), "PS5");
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.deepEqual(server.decisions.map((d) => [d.code, d.expected_revision, d.note]), [["PS5", 4, "Audit the checks deeply"]]);
});

test("D463: a refused reply that can't fit beside a newer full-length draft waits whole in Restore / Discard, its link with it", async () => {
  const PS5 = { ...NOTICE, code: "PS5", revision_count: 4 };
  const server = fakeServer([REV2, PS5]);
  const { ctx, doc, deck, log, store, docks, trigger } = load({ items: [REV2, PS5], server });
  // PS5 already holds a full-length newer draft with its own link.
  const long = "n".repeat(32000);
  doc.tap(trigger(deck, "PS5", "reply"));
  type(docks()[0].querySelector("textarea"), long);
  vm.runInContext("steerLinks.PS5 = ['https://example.com/newer']", ctx);
  vm.runInContext("closeReplyDock()", ctx);
  // A reply on PS2 is refused because PS2 folded into PS5.
  doc.tap(trigger(deck, "PS2", "reply"));
  type(docks()[0].querySelector("textarea"), "Audit the checks deeply");
  vm.runInContext("steerLinks.PS2 = ['https://example.com/run/1']", ctx);
  server.card("PS2").status = "delivered";
  server.hold = Promise.resolve(server.reply(409, { error: "folded", folded_into: "PS5", current_revision: 2, conflict: true }));
  await ctx.submitReplyDock({ preventDefault() {} });
  server.hold = null;
  const dock = docks()[0];
  assert.equal(dock.getAttribute("data-reply-dock"), "PS5");
  assert.equal(dock.querySelector("textarea").value, long, "the newer draft is untouched");
  assert.equal(store.get("steer_reply_draft:PS5"), long);
  assert.deepEqual([...vm.runInContext("steerLinks.PS5", ctx)], ["https://example.com/newer"], "each draft keeps its own links");
  const strip = dock.querySelector(".fu-stashed-bar");
  assert.equal(strip.hidden, false);
  assert.match(strip.innerHTML, /Not sent: “Audit the checks deeply” · 1 link/);
  // A second restore of the same reply (its own submission key) is the same as one.
  ctx.restoreReplyDraft("PS5", { note: "Audit the checks deeply", attachments: [], links: ["https://example.com/run/1"], rev: 4, key: server.posts[0].key }, true);
  assert.equal(vm.runInContext("getCancelledFollowUpDrafts('PS5').length", ctx), 1);
  assert.equal(server.posts.length, 1, "nothing resends by itself");
  // Restore waits for an empty dock, then brings the reply back with its own link; ↑ sends it to the shown PS5.
  strip.fire("click", { target: strip.querySelector("[data-stashed-restore]") });
  assert.equal(log.toasts.at(-1).msg, "Clear or send your current draft before restoring");
  type(dock.querySelector("textarea"), "");
  vm.runInContext("delete steerLinks.PS5", ctx);
  strip.fire("click", { target: strip.querySelector("[data-stashed-restore]") });
  assert.equal(dock.querySelector("textarea").value, "Audit the checks deeply");
  assert.deepEqual([...vm.runInContext("steerLinks.PS5", ctx)], ["https://example.com/run/1"]);
  assert.equal(strip.hidden, true);
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.deepEqual(server.decisions.map((d) => [d.code, d.expected_revision, d.note, d.links]),
    [["PS5", 4, "Audit the checks deeply", ["https://example.com/run/1"]]]);
});

test("D463: two refused replies with the same text, each with its own link, both wait in Restore / Discard", async () => {
  const PS1 = { ...OPEN, revision_count: 1 };
  const PS5 = { ...NOTICE, code: "PS5", revision_count: 4 };
  const server = fakeServer([PS1, REV2, PS5]);
  const { ctx, doc, deck, docks, trigger } = load({ items: [PS1, REV2, PS5], server });
  const long = "n".repeat(32000);
  doc.tap(trigger(deck, "PS5", "reply"));
  type(docks()[0].querySelector("textarea"), long);
  vm.runInContext("closeReplyDock()", ctx);
  // PS1 and PS2 both folded into PS5; each refused reply says the same words with a different link.
  for (const [code, mode, link] of [["PS1", "steer", "https://example.com/pr/1"], ["PS2", "reply", "https://example.com/pr/2"]]) {
    vm.runInContext("closeReplyDock()", ctx);
    doc.tap(trigger(deck, code, mode));
    type(docks()[0].querySelector("textarea"), "Please review");
    vm.runInContext(`steerLinks.${code} = [${JSON.stringify(link)}]`, ctx);
    server.card(code).status = "delivered";
    server.hold = Promise.resolve(server.reply(409, { error: "folded", folded_into: "PS5", current_revision: 1, conflict: true }));
    await ctx.submitReplyDock({ preventDefault() {} });
    server.hold = null;
  }
  assert.equal(server.posts.length, 2);
  assert.notEqual(server.posts[0].key, server.posts[1].key);
  const stashed = () => vm.runInContext("getCancelledFollowUpDrafts('PS5').map(x => [x.text, [...x.links]])", ctx);
  assert.deepEqual(JSON.parse(JSON.stringify(stashed())),
    [["Please review", ["https://example.com/pr/1"]], ["Please review", ["https://example.com/pr/2"]]], "PS2's link is not lost");
  // Restoring the PS2 submission again (Undo, or a late callback) is still one entry for it.
  ctx.restoreReplyDraft("PS5", { note: "Please review", attachments: [], links: ["https://example.com/pr/2"], rev: null, key: server.posts[1].key }, true);
  assert.equal(stashed().length, 2);
  assert.equal(docks()[0].querySelector("textarea").value, long, "the newer draft is untouched");
  assert.equal(server.decisions.length, 0, "nothing resends by itself");
});

test("D463: a draft reopened after a reload keeps the revision it was typed on; one saved without it asks for review first", async () => {
  // Typed on rev 2: the pin is saved beside the text, and cleared with it.
  const a = load({ items: [REV2], server: fakeServer([REV2]) });
  a.doc.tap(a.trigger(a.deck, "PS2", "reply"));
  type(a.docks()[0].querySelector("textarea"), "Audit the checks deeply");
  assert.equal(a.store.get("steer_reply_draft:PS2@"), "2");
  type(a.docks()[0].querySelector("textarea"), "");
  assert.equal(a.store.has("steer_reply_draft:PS2@"), false, "the pin lives exactly as long as the saved text");
  type(a.docks()[0].querySelector("textarea"), "Audit the checks deeply");
  // Reload: the card is rev 3 now; sessionStorage carries the draft.
  const server = fakeServer([{ ...REV2, ...REV3 }]);
  const b = load({ items: [{ ...REV2, ...REV3 }], server });
  for (const [k, v] of a.store) b.store.set(k, v);
  b.doc.tap(b.trigger(b.deck, "PS2", "reply"));
  assert.equal(b.docks()[0].querySelector("textarea").value, "Audit the checks deeply");
  await b.ctx.submitReplyDock({ preventDefault() {} });
  await settle();
  assert.equal(server.posts[0].body.expected_revision, 2, "the reloaded draft still carries the revision it was typed on");
  assert.equal(server.decisions.length, 0, "rev 3 never took it unseen");
  assert.ok(b.log.toasts.some((t) => t.msg === "Card changed. Review it, then send."));
  await b.ctx.submitReplyDock({ preventDefault() {} });
  assert.deepEqual(server.posts.map((p) => p.body.expected_revision), [2, 3]);
  assert.equal(server.decisions.length, 1);
  // A draft saved before pins (no revision beside it): the first ↑ asks for review and sends nothing.
  const s2 = fakeServer([{ ...REV2, ...REV3 }]);
  const c = load({ items: [{ ...REV2, ...REV3 }], server: s2 });
  c.store.set("steer_reply_draft:PS2", "Audit the checks deeply");
  c.doc.tap(c.trigger(c.deck, "PS2", "reply"));
  await c.ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(s2.posts.length, 0);
  assert.equal(c.log.toasts.at(-1).msg, "Card changed. Review it, then send.");
  assert.equal(c.docks()[0].querySelector("textarea").value, "Audit the checks deeply", "the text stays in the dock");
  await c.ctx.submitReplyDock({ preventDefault() {} });
  assert.deepEqual(s2.posts.map((p) => p.body.expected_revision), [3], "the second ↑ sends against the card on screen");
  assert.equal(s2.decisions.length, 1);
});

test("a long dictated reply is kept and sent whole; past the limit Send says so and keeps the draft", async () => {
  const server = fakeServer([REV2]);
  const { ctx, doc, deck, log, store, docks, trigger } = load({ items: [REV2], server });
  doc.tap(trigger(deck, "PS2", "reply"));
  const ta = docks()[0].querySelector("textarea");
  assert.equal(ta.getAttribute("maxlength"), null, "the box itself never cuts dictated or pasted text");
  const over = "a".repeat(32001);
  type(ta, over);
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(server.posts.length, 0);
  assert.match(log.toasts.at(-1).msg, /^Not sent: 1 characters over the 32,000 limit\. Shorten it/);
  assert.equal(ta.value, over);
  assert.equal(store.get("steer_reply_draft:PS2"), over, "the saved draft is whole too");
  assert.equal(docks().length, 1);
  // Closing and reopening the dock gives every character back.
  const whole = `${"word ".repeat(6399)}END`;
  type(ta, whole);
  vm.runInContext("closeReplyDock()", ctx);
  doc.tap(trigger(deck, "PS2", "reply"));
  assert.equal(docks()[0].querySelector("textarea").value, whole);
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.deepEqual(server.decisions.map((d) => d.note), [whole]);
});

test("a long reply is not a keepalive request: browsers refuse those over 64 KB, which would read as offline", async () => {
  for (const [note, keepalive] of [["Ship it", true], ["\u65e5".repeat(30000), undefined]]) {
    const server = fakeServer([REV2]);
    const { ctx } = load({ items: [REV2], server });
    let opts = null;
    ctx.fetch = (url, o) => { opts = o; return server.fetch(url, o); };
    await ctx.decide("PS2", "steer", note, [], [], { intent: "steer", rev: 2 });
    assert.equal(opts.keepalive, keepalive);
    assert.ok(!keepalive || Buffer.byteLength(opts.body) < 65536);
    assert.deepEqual(server.decisions.map((d) => d.note), [note]);
  }
});

test("the limit counts characters as the server does: an emoji is one", async () => {
  const server = fakeServer([REV2]);
  const { ctx, doc, deck, log, docks, trigger } = load({ items: [REV2], server });
  doc.tap(trigger(deck, "PS2", "reply"));
  const ta = docks()[0].querySelector("textarea");
  type(ta, "\u{1F44D}".repeat(32001));
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.equal(server.posts.length, 0);
  assert.match(log.toasts.at(-1).msg, /^Not sent: 1 characters over/);
  const whole = "\u{1F44D}".repeat(32000);
  type(ta, whole);
  await ctx.submitReplyDock({ preventDefault() {} });
  assert.deepEqual(server.decisions.map((d) => d.note), [whole]);
});
