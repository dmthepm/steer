// Slim FYI cards show what they carry (visuals, links, Details) in one compact hint row, and a bare FYI stays one
// line. In Detail a FYI's Context starts collapsed, so its summary and visuals stay first.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const WORKSPACES = [{ id: "ops", label: "Ops" }, { id: "product", label: "Product" }];
const LABELS = { ops: "Ops", product: "Product" };
const LIVE_ROUTINES = [
  { id: "release-notes", owner: "ops", mode: "routine", enabled: true, status: "done", skill: "release-notes-draft" },
];

function makeEl(id) {
  const classes = new Set();
  return {
    id, innerHTML: "", value: "", hidden: false, style: {}, attrs: {}, dataset: {},
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle() {},
    },
    setAttribute(k, v) { this.attrs[k] = v; },
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}

function loadPwa({ routines = LIVE_ROUTINES } = {}) {
  const els = new Map(["deck", "detailPage", "detailScroll", "waitingBar", "countBadge", "filterRow", "emptyState"].map((id) => [id, makeEl(id)]));
  const calls = { inspector: [] };
  const ctx = {
    // state.js (D441): these pages are past their sign-in check, so nothing is read-only.
    steerOpenConfirmed: true, steerReadOnly: () => false, steerReadOnlyLabel: () => "", syncReadOnly() {},
    console, URL, JSON, Intl, Date, Math, Set, Map, encodeURIComponent, Promise,
    navigator: {},
    window: { SteerCore: core, addEventListener() {}, innerWidth: 390 },
    SteerCore: core,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: {
      getElementById: (id) => els.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    WORKSPACE_LIST: WORKSPACES,
    WORKSPACE_ENRICHMENT: {},
    OWNER_LABELS: LABELS,
    LOCAL_OWNER: "ops",
    TOOLS_ROLE: "ops-tools",
    ownerName: (o) => LABELS[o] || o,
    items: [],
    allItems: [],
    parkedActionItems: [],
    waitingItems: [],
    snoozedItems: [],
    recentItems: [],
    activeOwner: "all",
    activeOwnerFilter: "all",
    sortDir: "newest",
    seenCodes: new Set(),
    newlyArrivedCodes: new Set(),
    expandedReplies: new Set(),
    replyDrafts: {},
    hasLoadedOnce: true,
    _syncBodyOverflow() {},
    triggerHaptic() {},
    toast() {},
    canHideWaiting: () => false,
    renderThreadHtml: () => "",
    renderFilters() {},
    renderBalanceDeck() {},
    openRoutineInspector: (owner, id) => { calls.inspector.push({ owner, id }); },
    viewEpoch: 1,
    userChangedView: false,
    currentDetailCode: null,
    activeDetailCode: null,
    activeDetailItem: null,
    activeReplyCode: null,
    offlineConflicts: [],
    waitingAckByCode: {},
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/,
    DUMP_SUBJECT_SENTINEL: "(quick dump)",
    offlineConflictsByCode: {},
    hideLiveBanner() {},
    _hideSystemPage() {},
    clearShownNotification() {},
    setPersistedView() {},
    pushNav() {},
    popNav() {},
    bindFixResend() {},
    syncReplyDock() {},
  };
  vm.createContext(ctx);
  for (const f of ["static/js/owner_chip.js", "static/js/ui_helpers.js", "static/js/deck.js", "static/js/detail.js", "static/js/routines.js"]) {
    vm.runInContext(read(f), ctx, { filename: path.basename(f) });
  }
  ctx.openRoutineInspector = (owner, id) => { calls.inspector.push({ owner, id }); };
  ctx.__sys = { routines, routine_presets: [] };
  vm.runInContext("lastSystemData = __sys;", ctx);
  return { ctx, els, calls };
}

const NOW = new Date().toISOString();
const base = { owner: "ops", urgency: "normal", created_at: NOW };
const PROJECT = { label: "Checkout revamp", url: "https://linear.app/acme/project/checkout-revamp-1a2b", kind: "project" };
const PR = { label: "PR 412", url: "https://github.com/acme/app/pull/412" };

function deckHtml(items) {
  const { ctx, els } = loadPwa();
  ctx.allItems = items;
  ctx.renderDeck();
  return els.get("deck").innerHTML;
}
const cardBlock = (html, code) => html.split("<article").find((a) => a.includes(`id="card-${code}"`)).split("</article>")[0];
// The row is one line of markup: everything between its opening tag and the line's last </div>.
const hintsRow = (block) => {
  const m = block.match(/<div class="hints-row">(.*)<\/div>\n/);
  return m ? m[1] : null;
};

test("a FYI with visuals, links and Context shows them in one hint row under its ack button", () => {
  const html = deckHtml([
    { ...base, id: 1, code: "N1", kind: "notice", subject: "Result screens", body: "Three screens attached.",
      context: "## Shipped\n- Screens: three", links: [PROJECT, PR],
      media_items: [{ url: "/media/1/0", type: "image" }, { url: "/media/1/1", type: "image" }, { url: "/media/1/2", type: "image" }] },
  ]);
  const card = cardBlock(html, "N1");
  assert.match(card, /class="card tappable is-notice/);
  const row = hintsRow(card);
  assert.ok(row, "the FYI has a hint row");
  assert.match(row, /3 visuals/);
  assert.match(row, /class="link-chip is-project"[^>]*href="https:\/\/linear\.app\/acme\/project\/checkout-revamp-1a2b"/);
  assert.match(row, /<span class="meta-pill">1 link<\/span>/);
  assert.match(row, /<span class="meta-pill">Details<\/span>/);
  assert.ok(card.indexOf('class="btn-ack"') < card.indexOf('class="hints-row"'), "the row sits under the summary and button");
});

test("one visual reads Visual, Video or Diagram on a FYI, and Context alone shows only Details", () => {
  const html = deckHtml([
    { ...base, id: 2, code: "N2", kind: "notice", subject: "Shot", body: "One.", media_items: [{ url: "/media/2/0", type: "image" }] },
    { ...base, id: 3, code: "N3", kind: "notice", subject: "Clip", body: "One.", media_items: [{ url: "/media/3/0", type: "video" }] },
    { ...base, id: 4, code: "N4", kind: "notice", subject: "Map", body: "One.", media_items: [{ url: "/media/4/0", type: "diagram", svg: true }] },
    { ...base, id: 5, code: "N5", kind: "notice", subject: "Report", body: "Done.", context: "## Detail\n- Rows: 12" },
  ]);
  assert.match(hintsRow(cardBlock(html, "N2")), /<\/svg> Visual<\/div>/);
  assert.match(hintsRow(cardBlock(html, "N3")), /<\/svg> Video<\/div>/);
  assert.match(hintsRow(cardBlock(html, "N4")), /<\/svg> Diagram<\/div>/);
  for (const c of ["N2", "N3", "N4"]) assert.doesNotMatch(cardBlock(html, c), /Details/);
  assert.equal(hintsRow(cardBlock(html, "N5")), '<span class="meta-pill">Details</span>');
});

test("a bare FYI (no visuals, no links, blank Context) has no hint row at all", () => {
  const html = deckHtml([
    { ...base, id: 6, code: "N6", kind: "notice", subject: "Checks passed", body: "All green." },
    { ...base, id: 7, code: "N7", kind: "notice", subject: "Checks passed", body: "All green.", context: "  \n ", links: [], media_items: [] },
  ]);
  for (const c of ["N6", "N7"]) {
    const card = cardBlock(html, c);
    assert.doesNotMatch(card, /hints-row|meta-pill|ctx-hint/);
    assert.doesNotMatch(card, /height:2px/, "no spacer either");
  }
});

test("decision cards keep their hint row and never show a Details chip", () => {
  const html = deckHtml([
    { ...base, id: 8, code: "Q8", kind: "question", subject: "Ship?", body: "Ready.", context: "## Plan\n- Ship: today",
      options: [{ key: "A", label: "Ship" }], links: [PROJECT], media_items: [{ url: "/media/8/0", type: "image" }] },
    { ...base, id: 9, code: "Q9", kind: "question", subject: "Ship?", body: "Ready.", context: "## Plan\n- Ship: today",
      options: [{ key: "A", label: "Ship" }] },
  ]);
  const row = hintsRow(cardBlock(html, "Q8"));
  assert.match(row, /<\/svg> Visual<\/div>/);
  assert.match(row, /link-chip is-project/);
  assert.doesNotMatch(row, /Details/);
  assert.match(cardBlock(html, "Q9"), /<div style="height:2px"><\/div>/);
});

test("the FYI hint row spans the notice grid beneath the summary and button", () => {
  const css = read("static/css/components.css").replace(/\/\*[\s\S]*?\*\//g, "");
  const m = css.match(/\n\.card\.is-notice > \.hints-row \{([^}]*)\}/);
  assert.ok(m, "components.css has a .card.is-notice > .hints-row rule");
  assert.match(m[1], /grid-column: 1 \/ -1;/);
  assert.match(m[1], /margin: 2px 0 0;/);
});

test("in Detail a FYI's Context starts collapsed; a decision's short Context stays open", () => {
  const { ctx, els } = loadPwa();
  const fyi = { ...base, id: 10, code: "N10", kind: "notice", subject: "Report", body: "Done.", context: "## Detail\n- Rows: 12" };
  const long = { ...base, id: 11, code: "N11", kind: "notice", subject: "Report", body: "Done.",
    context: Array.from({ length: 40 }, (_, i) => `- Row ${i}: value ${i}`).join("\n") };
  const ask = { ...base, id: 12, code: "Q12", kind: "question", subject: "Ship?", body: "Ready.",
    context: "## Plan\n- Ship: today", options: [{ key: "A", label: "Ship" }] };
  ctx.allItems = [fyi, long, ask];
  ctx.openDetail("N10", fyi);
  let page = els.get("detailPage").innerHTML;
  assert.match(page, /class="ctx-block is-collapsible is-compact"/);
  assert.match(page, /Show details ▾/);
  assert.match(page, /id="detailCtxFull" hidden/);
  assert.match(page, /Rows: 12|Rows<\/[a-z]+>/, "the full Context is still in the page, one tap away");
  ctx.openDetail("N11", long);
  page = els.get("detailPage").innerHTML;
  assert.match(page, /class="ctx-block is-collapsible"/);
  assert.match(page, /Show full details \(/);
  ctx.openDetail("Q12", ask);
  page = els.get("detailPage").innerHTML;
  assert.match(page, /<div class="ctx-block"><div class="ctx-label">Context<\/div>/);
  assert.doesNotMatch(page, /is-collapsible/);
});
