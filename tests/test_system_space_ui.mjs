// One name per thing in the PWA: the System team is the same outlined `>_ <label>` chip in the composer,
// Deck filters, card / Detail badges, Activity (Working · Later · History), Live Teams and Playbooks;
// machines are named only by host. A single-workspace install shows no System chip or divider.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

// Fleet, both tabs: Agents (alert line, one card per workspace) then Machine (band, Needs you, infra, Playbooks).
const fleetHtml = (ctx, data) => ctx.agentsSegmentHtml(data) + ctx.renderMachineSegment(data);

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const WS = [
  { id: "ops", label: "Ops", letter: "O", kind: "system", pulse: false },
  { id: "product", label: "Product", letter: "P", kind: "workspace", pulse: true },
  { id: "personal", label: "Personal", letter: "L", kind: "workspace", pulse: false },
];
const SOLO = [{ id: "ops", label: "Ops", letter: "O", kind: "workspace", pulse: true }];
const TERMINAL_PATHS = '<path d="m3.2 5 3.3 3-3.3 3"/><path d="M8 11.5h4.8"/>';

function el(id) {
  return { id, innerHTML: "", dataset: {}, style: {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, querySelectorAll: () => [], setAttribute() {} };
}

function load(workspaces = WS, { files = [], extra = {} } = {}) {
  const els = new Map();
  const labels = Object.fromEntries(workspaces.map((w) => [w.id, w.label]));
  const ctx = {
    console, URL, JSON, Intl, Date, Math, Promise, Set, Map,
    CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    document: { getElementById: (id) => els.get(id) || els.set(id, el(id)).get(id), querySelector: () => null, querySelectorAll: () => [], addEventListener() {} },
    WORKSPACE_LIST: workspaces, WORKSPACE_ENRICHMENT: {}, OWNER_LABELS: labels, pulseTeams: {},
    ownerName: (o) => labels[o] || o,
    parkedActionItems: [], waitingItems: [], snoozedItems: [], allItems: [], activeOwner: "all", sortDir: "newest",
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/, DUMP_SUBJECT_SENTINEL: "operator-dump",
    triggerHaptic() {}, toast() {},
    ...extra,
  };
  vm.createContext(ctx);
  for (const f of ["static/js/owner_chip.js", "static/js/ui_helpers.js", ...files]) vm.runInContext(read(f), ctx, { filename: path.basename(f) });
  return { ctx, els };
}

test("ownerChipHtml: outlined >_ chip for System only, escaped, reusing the terminal.svg mark", () => {
  const { ctx } = load();
  const sys = ctx.ownerChipHtml("ops");
  assert.match(sys, /^<span class="owner-label owner-chip is-system"><svg class="team-mark"[^>]*aria-hidden="true"/);
  assert.ok(sys.includes(TERMINAL_PATHS) && read("shared/icons/terminal.svg").includes(TERMINAL_PATHS), "one glyph: terminal.svg");
  assert.ok(sys.endsWith(">Ops</span>"));
  assert.equal(ctx.ownerChipHtml("product"), '<span class="owner-label">Product</span>');
  assert.equal(ctx.ownerChipHtml("product", "act-owner", "<b>"), '<span class="act-owner">&lt;b&gt;</span>');
  assert.ok(!fs.existsSync(path.join(ROOT, "shared/icons/prompt.svg")), "no duplicate prompt icon");
  const solo = load(SOLO).ctx;
  assert.equal(solo.ownerChipHtml("ops"), '<span class="owner-label">Ops</span>', "one workspace: no System chip");
});

test("composer: pinned System tag · hairline · businesses; 'Tell <label>…' for any target", () => {
  const { ctx, els } = load(WS, { files: [] });
  vm.runInContext(read("static/js/state.js").replace(/^if \(typeof __STEER_BOOT_CONFIG__[\s\S]*$/m, ""), ctx, { filename: "state.js" });
  ctx.WORKSPACE_LIST = WS;
  vm.runInContext("WORKSPACE_LIST = globalThis.WORKSPACE_LIST; renderDumpQuickTags()", ctx);
  const html = els.get("dumpQuickTags").innerHTML;
  const order = [...html.matchAll(/data-owner="([a-z]+)"|class="(ws-divider)"/g)].map((m) => m[1] || m[2]);
  assert.deepEqual(order, ["ops", "ws-divider", "product", "personal"]);
  assert.match(html, /<button class="qtag is-system" type="button" aria-pressed="(?:true|false)" data-owner="ops"><svg class="team-mark"/);
  vm.runInContext("WORKSPACE_LIST = [{ id: 'ops', label: 'Ops', kind: 'workspace' }]; renderDumpQuickTags()", ctx);
  assert.doesNotMatch(els.get("dumpQuickTags").innerHTML, /is-system|ws-divider/, "one workspace: no chip, no divider");
  assert.match(read("static/js/ui_helpers.js"), /inp\.placeholder = selectedDumpOwner \? `Tell \$\{ownerName\(selectedDumpOwner\)\}…`/);
});

test("Deck: filters are count-gated with System pinned after All; all four card kinds wear the badge", () => {
  const items = [
    { code: "P1", owner: "product", kind: "question", subject: "a" },
    { code: "O1", owner: "ops", kind: "notice", subject: "b" },
    { code: "L1", owner: "personal", kind: "notice", subject: "c" },
  ];
  const { ctx, els } = load(WS, { files: ["static/js/deck.js"], extra: { allItems: items } });
  ctx.renderFilters();
  const html = els.get("filters").innerHTML;
  const order = [...html.matchAll(/data-owner="([a-z]+)"|class="(ws-divider)"/g)].map((m) => m[1] || m[2]);
  assert.deepEqual(order, ["all", "ops", "ws-divider", "product", "personal"]);
  assert.match(html, /class="chip is-system" type="button" aria-pressed="false" aria-label="Ops · 1" data-owner="ops"><svg class="team-mark"[\s\S]*?Ops · 1<\/button>/);
  ctx.allItems = items.filter((i) => i.owner !== "ops");
  ctx.renderFilters();
  assert.doesNotMatch(els.get("filters").innerHTML, /is-system|ws-divider/, "filters show only owners with cards");
  const deck = read("static/js/deck.js");
  assert.equal((deck.match(/\$\{ownerChipHtml\(item\.owner\)\}/g) || []).length, 4, "Decision, Action, Alert and FYI badges");
  assert.doesNotMatch(deck, /<span class="owner-label">\$\{esc\(ownerName/);
  assert.match(read("static/js/detail.js"), /\$\{ownerChipHtml\(item\.owner, "nav-owner"\)\}/, "Detail nav badge");
});

test("Agents pins the System card; Later / History rows carry the chip; History always offers System", () => {
  // deck.js before activity.js, as index.html loads them: a Later row borrows the deck's alert tag.
  const { ctx, els } = load(WS, { files: ["static/js/deck.js", "static/js/activity.js", "static/js/teams.js"], extra: { relAge: () => "1m", formatWakeTime: () => "9 AM", _fmtWaitDur: () => "1m" } });
  ctx.waitingItems = [{ code: "P1", owner: "product", kind: "question", subject: "a" }, { code: "O1", owner: "ops", kind: "question", subject: "b" }];
  const working = vm.runInContext("waitingItems = globalThis.waitingItems; agentsSegmentHtml(null)", ctx);
  assert.ok(working.indexOf('data-owner="ops"') < working.indexOf('data-owner="product"'), "System card first");
  assert.match(working, /<span class="wait-group-name owner-chip is-system"><svg class="team-mark"/);
  assert.match(working, /<span class="wait-group-name">Product<\/span>/);

  ctx.snoozedItems = [{ code: "O2", owner: "ops", subject: "nap", snoozed_until: "2026-01-01T00:00:00Z" }];
  vm.runInContext("snoozedItems = globalThis.snoozedItems; renderSnoozedList()", ctx);
  assert.match(els.get("snoozedList").innerHTML, /<div class="card-tags"><span class="owner-label owner-chip is-system"><svg class="team-mark"/);

  vm.runInContext("histState().items = [{ code: 'P3', owner: 'product', kind: 'question', title: 'later', last_at: '2026-01-01T00:00:00Z' }, { code: 'O3', owner: 'ops', kind: 'notice', subject: 'done', status: 'acked', last_at: '2025-12-01T00:00:00Z' }]; renderRecentActivity()", ctx);
  const hist = els.get("recentList").innerHTML;
  const order = [...hist.matchAll(/<section class="wait-group hist-group[^"]*" data-owner="([a-z]+)"|<hr class="(hist-divider)">/g)].map((m) => m[1] || m[2]);
  assert.deepEqual(order, ["ops", "hist-divider", "product"], "History: System card pinned, a hairline, then businesses");
  assert.match(hist, /<span class="wait-group-name owner-chip is-system"><svg class="team-mark"/);
  assert.doesNotMatch(hist, /recent-chip|data-filter=/, "no V1 kind / workspace chip strip");
});

test("Playbooks: System group › hairline › businesses, in one list", () => {
  const { ctx } = load(WS, { files: ["static/js/deck.js", "static/js/system.js", "static/js/teams.js", "static/js/routines.js", "static/js/playbooks.js"] });
  const routines = [{ id: "a", owner: "product", trigger: "schedule" }, { id: "b", owner: "ops", trigger: "on-demand" }];
  const html = ctx.routineGroupsHtml(routines, Date.now(), { scheduled: false, onDemand: false });
  assert.ok(html.indexOf('data-routine-group="ops"') < html.indexOf('data-routine-group="product"'));
  assert.match(html, /<section class="routine-group is-system" data-routine-group="ops">\s*<button class="routine-group-face[^>]*>\s*<span class="routine-face-top"><span class="tile-dot" aria-hidden="true"><\/span><span class="routine-group-name owner-chip is-system">/);
  assert.match(read("static/css/components.css"), /\.routine-group \+ \.routine-group \{ border-top: 1px solid var\(--border\); \}/);
});

test("Live: the System row keeps its chip and sorts by status like every team; host column head is the host name", () => {
  const { ctx } = load(WS, { files: ["static/js/deck.js", "static/js/system.js", "static/js/teams.js"] });
  const fleet = [
    { owner: "product", name: "product-orchestrator", role_kind: "orchestrator", state: "working" },
    { owner: "ops", name: "ops-orchestrator", role_kind: "orchestrator", state: "idle" },
  ];
  const scopes = { fleet: [], machine: [], level: "ok" };
  const pulse = [
    { owner: "product", status: "working", fleet_status: "working", active_count: 1, roster_count: 1 },
    { owner: "ops", status: "quiet", fleet_status: "quiet", active_count: 0, roster_count: 1 },
  ];
  const html = fleetHtml(ctx, { fleet, pulse, collected_at: new Date().toISOString(), incident_watch: null, machine: { host: "my-workstation.local" },
    tiles: [{ id: "memory", group: "host", label: "Memory", value: "40%", pct: 40, level: "ok" }] }, scopes);
  const order = [...html.matchAll(/id="sys-team-([a-z]+)"/g)].map((m) => m[1]);
  assert.deepEqual(order, ["product", "ops", "personal"], "worst status first: a quiet System follows a working team; a silent configured team still gets its row");
  assert.match(html, /class="team-row is-quiet is-system" id="sys-team-ops"[\s\S]*?<span class="team-name owner-chip is-system">/);
  assert.match(html, /id="sys-team-personal"[\s\S]*?<span class="team-line">—<\/span>/, "nothing is inferred from silence");
  assert.match(html, /<span>Teams · 1 active<\/span>/);
  assert.match(html, /<span class="vitals-k vitals-host-name">My Workstation<\/span>/);
});

test("CSS: chip, mark and divider use existing tokens only; themes.css untouched", () => {
  const css = read("static/css/components.css");
  for (const sel of [".owner-chip.is-system", ".team-mark", ".ws-divider"]) assert.ok(css.includes(sel), sel);
  const block = css.slice(css.indexOf("/* System team: one outlined"), css.indexOf(".vitals-host-name"));
  for (const m of block.matchAll(/var\((--[a-z0-9-]+)\)/g)) {
    assert.match(read("static/css/tokens.css"), new RegExp(`${m[1]}:`), `${m[1]} is an existing token`);
  }
  assert.doesNotMatch(read("static/css/themes.css"), /is-system|ws-divider|team-mark/);
});
