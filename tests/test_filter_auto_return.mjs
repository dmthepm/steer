// Filtered workspace empty state: clearing the last card of a filtered workspace
// auto-returns to All (with a calm toast when other cards remain) and never orphans
// the chip bar or hides the Balance Deck at true 0-open.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SRC = fs.readFileSync(path.join(ROOT, "static/js/deck.js"), "utf8");
const CHIP_SRC = fs.readFileSync(path.join(ROOT, "static/js/owner_chip.js"), "utf8");
const UNDO_SRC = fs.readFileSync(path.join(ROOT, "static/js/undo.js"), "utf8");
const UI_HELPERS_SRC = fs.readFileSync(path.join(ROOT, "static/js/ui_helpers.js"), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

function loadDeck({ items = [], activeOwner = "all" } = {}) {
  const filtersEl = { innerHTML: "", querySelectorAll: () => [] };
  const deckEl = { innerHTML: "" };
  const toasts = [];
  let emptyFamilyCalls = 0;

  const ctx = {
    allItems: items,
    activeOwner,
    sortDir: "newest",
    _prevDeckTotalCount: null,
    _pendingFocusBalanceQuote: false,
    currentFamilyNote: null,
    currentClearBrow: null,
    newlyArrivedCodes: new Set(),
    WORKSPACE_ENRICHMENT: {},
    WORKSPACE_LIST: [],
    steerAttachments: {},
    steerLinks: {},
    document: {
      getElementById: (id) => {
        if (id === "filters") return filtersEl;
        if (id === "deck") return deckEl;
        return null;
      },
    },
    esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
    ownerName: (o) => ({ ops: "Ops", sales: "Sales", personal: "Personal" }[o] || String(o)),
    toast: (msg) => toasts.push(msg),
    collapseHomeDrawersAndFocusQuote: () => {},
    renderEmptyFamilyCard: () => { emptyFamilyCalls += 1; },
    window: { SteerCore: core },
    isActionItem: () => false,
    renderRevPillHtml: () => "",
    relAge: () => "1m",
    formatInline: (s) => String(s || ""),
    Set, Array, String, Number, Math, Date, Object, console,
  };
  vm.createContext(ctx);
  vm.runInContext(CHIP_SRC, ctx, { filename: "owner_chip.js" });
  vm.runInContext(SRC, ctx, { filename: "deck.js" });
  return {
    ctx,
    filtersEl,
    deckEl,
    toasts,
    getEmptyFamilyCalls: () => emptyFamilyCalls,
  };
}

const notice = (id, code, owner) => ({
  id, code, owner, kind: "notice", urgency: "normal",
  subject: `Item ${code}`, body: "Body", created_at: "2026-12-07T20:00:00Z", options: [],
});

test("clearing last card in filtered workspace returns to All with a single toast and active All chip", () => {
  const env = loadDeck({
    activeOwner: "ops",
    items: [notice(1, "PS1", "personal"), notice(2, "SA1", "sales")],
  });
  env.ctx.renderFilters();
  env.ctx.renderDeck();

  assert.equal(env.ctx.activeOwner, "all");
  assert.deepEqual(env.toasts, ["Ops clear · Back to All"]);
  assert.match(env.filtersEl.innerHTML, /class="chip active" type="button" aria-pressed="true" aria-label="[^"]*" data-owner="all">All · 2 ↓/);
  assert.match(env.deckEl.innerHTML, /card-PS1/);
  assert.match(env.deckEl.innerHTML, /card-SA1/);
  assert.equal(env.getEmptyFamilyCalls(), 0);
});

test("clearing last card in filtered workspace at true 0-open returns to All and shows Balance Deck", () => {
  const env = loadDeck({ activeOwner: "ops", items: [] });
  env.ctx.renderFilters();
  env.ctx.renderDeck();

  assert.equal(env.ctx.activeOwner, "all");
  assert.deepEqual(env.toasts, []);
  assert.equal(env.filtersEl.innerHTML, "");
  assert.equal(env.getEmptyFamilyCalls(), 1);
});

test("filtered workspace stays active when it still has cards alongside other workspaces", () => {
  const env = loadDeck({
    activeOwner: "ops",
    items: [notice(1, "OP1", "ops"), notice(2, "PS1", "personal")],
  });
  env.ctx.renderFilters();
  env.ctx.renderDeck();

  assert.equal(env.ctx.activeOwner, "ops");
  assert.deepEqual(env.toasts, []);
  assert.match(env.filtersEl.innerHTML, /class="chip active" type="button" aria-pressed="true" aria-label="[^"]*" data-owner="ops">Ops · 1 ↓/);
  assert.match(env.deckEl.innerHTML, /card-OP1/);
  assert.doesNotMatch(env.deckEl.innerHTML, /card-PS1/);
});

test("when only the filtered workspace remains, silently resets to All so the single chip stays active", () => {
  const env = loadDeck({
    activeOwner: "ops",
    items: [notice(1, "OP1", "ops"), notice(2, "OP2", "ops")],
  });
  env.ctx.renderFilters();
  env.ctx.renderDeck();

  assert.equal(env.ctx.activeOwner, "all");
  assert.deepEqual(env.toasts, []);
  assert.match(env.filtersEl.innerHTML, /class="chip active" type="button" aria-pressed="true" aria-label="[^"]*" data-owner="all">All · 2 ↓/);
});

test("renderDeck alone reconciles an orphaned activeOwner and syncs the chip bar", () => {
  const env = loadDeck({
    activeOwner: "ops",
    items: [notice(1, "PS1", "personal"), notice(2, "SA1", "sales")],
  });
  env.ctx.renderDeck();

  assert.equal(env.ctx.activeOwner, "all");
  assert.deepEqual(env.toasts, ["Ops clear · Back to All"]);
  assert.match(env.filtersEl.innerHTML, /class="chip active" type="button" aria-pressed="true" aria-label="[^"]*" data-owner="all">All · 2 ↓/);
  assert.match(env.deckEl.innerHTML, /card-PS1/);
});

function makeFakeElement(tag) {
  const classes = new Set();
  const children = [];
  const attrs = {};
  return {
    tagName: String(tag || "div").toUpperCase(),
    children,
    style: { setProperty(k, v) { this[k] = v; } },
    className: "",
    textContent: "",
    innerHTML: "",
    disabled: false,
    offsetWidth: 100,
    classList: {
      add(...cs) { cs.forEach((c) => classes.add(c)); },
      remove(...cs) { cs.forEach((c) => classes.delete(c)); },
      contains(c) { return classes.has(c); },
    },
    setAttribute(k, v) { attrs[k] = v; },
    appendChild(child) { children.push(child); return child; },
    replaceChildren(...els) { children.length = 0; children.push(...els); },
    querySelector(sel) {
      if (sel === ".toast-undo") return children.find((c) => c.className === "toast-undo") || null;
      return null;
    },
  };
}

test("reconciliation during an active pending Undo resets filter without clobbering or invalidating Undo", () => {
  const filtersEl = { innerHTML: "", querySelectorAll: () => [] };
  const deckEl = { innerHTML: "" };
  const toastEl = makeFakeElement("div");
  const scheduled = [];
  let nextTimerId = 1;

  const ctx = {
    allItems: [notice(1, "PS1", "personal"), notice(2, "SA1", "sales")],
    activeOwner: "ops",
    sortDir: "newest",
    _prevDeckTotalCount: 3,
    _pendingFocusBalanceQuote: false,
    currentFamilyNote: null,
    currentClearBrow: null,
    newlyArrivedCodes: new Set(),
    WORKSPACE_ENRICHMENT: {},
    steerAttachments: {},
    steerLinks: {},
    _activeUndoSeq: 0,
    UNDO_WINDOW_MS: 12000,
    document: {
      getElementById: (id) => {
        if (id === "filters") return filtersEl;
        if (id === "deck") return deckEl;
        if (id === "toast") return toastEl;
        return null;
      },
      createElement: (tag) => makeFakeElement(tag),
    },
    esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
    ownerName: (o) => ({ ops: "Ops", sales: "Sales", personal: "Personal" }[o] || String(o)),
    collapseHomeDrawersAndFocusQuote: () => {},
    renderEmptyFamilyCard: () => {},
    window: { SteerCore: core },
    isActionItem: () => false,
    renderRevPillHtml: () => "",
    relAge: () => "1m",
    formatInline: (s) => String(s || ""),
    setTimeout: (fn, ms) => {
      const id = nextTimerId++;
      scheduled.push({ id, fn, ms, cleared: false });
      return id;
    },
    clearTimeout: (id) => {
      const item = scheduled.find((t) => t.id === id);
      if (item) item.cleared = true;
    },
    Set, Array, String, Number, Math, Date, Object, Promise, console,
  };
  vm.createContext(ctx);
  vm.runInContext(UI_HELPERS_SRC, ctx, { filename: "ui_helpers.js" });
  vm.runInContext(UNDO_SRC, ctx, { filename: "undo.js" });
  vm.runInContext(CHIP_SRC, ctx, { filename: "owner_chip.js" });
  vm.runInContext(SRC, ctx, { filename: "deck.js" });

  let undoInvoked = 0;
  const seqBefore = ctx.showUndoToast("Answered OP1", () => { undoInvoked += 1; }, 6000);
  assert.equal(seqBefore, 1);
  assert.equal(toastEl.classList.contains("show"), true);
  assert.equal(toastEl.classList.contains("has-undo"), true);

  // Reconcile (simulating a poll/refresh clearing the filtered workspace while Undo is live)
  ctx.renderFilters();
  ctx.renderDeck();

  // Filter reset happened, AND Undo toast + seq stayed completely intact
  assert.equal(ctx.activeOwner, "all");
  assert.equal(vm.runInContext("_activeUndoSeq", ctx), seqBefore);
  assert.equal(toastEl.classList.contains("show"), true);
  assert.equal(toastEl.classList.contains("has-undo"), true);
  assert.equal(toastEl.classList.contains("has-countdown"), true);
  assert.equal(toastEl.children[0].textContent, "Answered OP1");
  assert.match(filtersEl.innerHTML, /class="chip active" type="button" aria-pressed="true" aria-label="[^"]*" data-owner="all">All · 2 ↓/);

  // Clicking the Undo button still fires onUndo cleanly
  const undoBtn = toastEl.querySelector(".toast-undo");
  assert.ok(undoBtn, "expected live .toast-undo button");
  undoBtn.onclick();
  assert.equal(undoInvoked, 1);
  assert.equal(toastEl.classList.contains("has-undo"), false);

  // Once Undo is gone, a later reconciliation without an active Undo shows the informational toast
  ctx.activeOwner = "ops";
  ctx.renderFilters();
  assert.equal(ctx.activeOwner, "all");
  assert.match(toastEl.innerHTML, /Ops clear · Back to All/);
});
