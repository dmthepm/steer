// Quiet Playbook provenance meta row: SteerCore.routineRefOf validation, PWA .meta/.notice-top/.action-meta/.alert-meta
// rendering (+0px on normal cards, escaped slug, interactive button when live vs muted span when absent), and Detail row.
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

test("SteerCore.routineRefOf validates same-owner slugs and fails closed on tampering", () => {
  assert.deepEqual(
    core.routineRefOf({ owner: "ops", routine_id: "release-notes" }),
    { owner: "ops", id: "release-notes" },
  );
  assert.deepEqual(
    core.routineRefOf({ owner: "ops", routine_ref: { owner: "ops", id: "nightly_v2.1" } }),
    { owner: "ops", id: "nightly_v2.1" },
  );
  // Cross-workspace mismatch fails closed
  assert.equal(core.routineRefOf({ owner: "ops", routine_ref: { owner: "product", id: "nightly-review" } }), null);
  // Malformed / XSS / path traversal / oversized slugs fail closed
  for (const bad of ["", "../etc/passwd", "<img src=x onerror=1>", "UPPER", "a".repeat(65), "has space"]) {
    assert.equal(core.routineRefOf({ owner: "ops", routine_id: bad }), null, `reject ${bad}`);
    assert.equal(core.routineRefOf({ owner: "ops", routine_ref: { owner: "ops", id: bad } }), null, `reject ref ${bad}`);
  }
  assert.equal(core.routineRefOf({ owner: "", routine_id: "release-notes" }), null);
});

test("PWA deck renders quiet mono Playbook tag in meta rows, +0px on normal cards, and opens Routine Inspector when live", async () => {
  const { ctx, els, calls } = loadPwa({ routines: LIVE_ROUTINES });
  const nowIso = new Date().toISOString();
  ctx.allItems = [
    {
      id: 1, code: "OS1", owner: "ops", kind: "question", urgency: "normal",
      subject: "Publish release notes?", body: "Ready to ship.",
      options: [{ key: "A", label: "Ship", recommended: true }],
      created_at: nowIso, routine_id: "release-notes", routine_ref: { owner: "ops", id: "release-notes" },
    },
    {
      id: 2, code: "OS2", owner: "ops", kind: "question", urgency: "normal",
      subject: "Plain decision card", body: "Not from a playbook.",
      options: [{ key: "A", label: "Yes" }],
      created_at: nowIso,
    },
    {
      id: 3, code: "PS3", owner: "product", kind: "notice", urgency: "normal",
      subject: "Retired routine notice", body: "Routine no longer in live system list.",
      created_at: nowIso, routine_id: "archived-check", routine_ref: { owner: "product", id: "archived-check" },
    },
    {
      id: 4, code: "OS4", owner: "ops", kind: "notice", urgency: "normal",
      subject: "Injection test", body: "Bad slug must render nothing.",
      created_at: nowIso, routine_id: "<script>alert(1)</script>",
    },
  ];

  ctx.renderDeck();
  const html = els.get("deck").innerHTML;

  // Routine-spawned card with live routine -> interactive button inside .meta
  const os1Block = html.split('id="card-OS1"')[1].split("</article>")[0];
  assert.match(os1Block, /<button class="pb-tag is-live"[^>]*data-pb-owner="ops"[^>]*data-pb-id="release-notes"/);
  assert.match(os1Block, /class="pb-tag-ic"/);
  assert.match(os1Block, /<span class="pb-tag-slug">release-notes<\/span>/);

  // Normal card -> zero .pb-tag (+0px)
  const os2Block = html.split('id="card-OS2"')[1].split("</article>")[0];
  assert.doesNotMatch(os2Block, /pb-tag/);

  // Routine not in live state -> non-interactive muted <span>, NOT a <button>
  const ps3Block = html.split('id="card-PS3"')[1].split("</article>")[0];
  assert.match(ps3Block, /<span class="pb-tag" data-pb-owner="product" data-pb-id="archived-check">/);
  assert.doesNotMatch(ps3Block, /<button class="pb-tag/);

  // Malicious routine_id -> fails closed with zero XSS
  const os4Block = html.split('id="card-OS4"')[1].split("</article>")[0];
  assert.doesNotMatch(os4Block, /pb-tag|<script>/);

  // Tapping live Playbook tag stops propagation and opens Routine Inspector
  let stopped = false;
  let prevented = false;
  await ctx.openPlaybookTag(
    { stopPropagation() { stopped = true; }, preventDefault() { prevented = true; } },
    { dataset: { pbOwner: "ops", pbId: "release-notes" } },
  );
  assert.equal(stopped, true);
  assert.equal(prevented, true);
  assert.deepEqual(calls.inspector, [{ owner: "ops", id: "release-notes" }]);

  // Detail page shows quiet .detail-pb-row for routine card and omits it for normal card
  ctx.openDetail("OS1", ctx.allItems[0]);
  assert.match(els.get("detailPage").innerHTML, /<div class="detail-pb-row"><button class="pb-tag is-live"/);
  ctx.openDetail("OS2", ctx.allItems[1]);
  assert.doesNotMatch(els.get("detailPage").innerHTML, /detail-pb-row|pb-tag/);
});
