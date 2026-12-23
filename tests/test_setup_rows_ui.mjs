// One pipe for 1-click setup / fix rows in the PWA: registry prompts only (SteerCore SETUP_PROMPTS /
// auditFixPrompt, strict slug ids), POST /api/dump to the System team with the 6s Undo bar, a per-key
// in-flight guard released as soon as the POST settles, and Copy prompt while offline.
// Healthy surfaces carry zero extra chrome.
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
  { id: "ops", label: "System", letter: "O", kind: "system" },
  { id: "product", label: "Product", letter: "P", kind: "workspace" },
];
const SOLO = [{ id: "ops", label: "Ops", letter: "O", kind: "workspace" }];

function el(id) {
  return { id, innerHTML: "", dataset: {}, style: {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, querySelectorAll: () => [], setAttribute() {} };
}

function load(workspaces = WS, extra = {}) {
  const els = new Map();
  const labels = Object.fromEntries(workspaces.map((w) => [w.id, w.label]));
  const log = { dumps: [], undos: [], undoCalls: [], toasts: [], copied: [], loads: 0 };
  const ctx = {
    console, URL, JSON, Intl, Date, Math, Promise, Set, Map, setTimeout: () => 0, clearTimeout() {},
    CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {} },
    navigator: { onLine: true, clipboard: { writeText: async (t) => { log.copied.push(t); } } },
    localStorage: { getItem: () => null, setItem() {} },
    document: { getElementById: (id) => els.get(id) || els.set(id, el(id)).get(id), querySelector: () => null, querySelectorAll: () => [], addEventListener() {} },
    WORKSPACE_LIST: workspaces, WORKSPACE_ENRICHMENT: {}, OWNER_LABELS: labels, pulseTeams: {},
    ownerName: (o) => labels[o] || o,
    parkedActionItems: [], waitingItems: [], snoozedItems: [], allItems: [], activeOwner: "all", sortDir: "newest",
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/, DUMP_SUBJECT_SENTINEL: "operator-dump", UNDO_WINDOW_MS: 6000,
    triggerHaptic() {},
    toast: (msg) => log.toasts.push(msg),
    postDump: async (payload) => { log.dumps.push(payload); return { status: "routed", undo_codes: ["OS1"], undo_token: "tok" }; },
    showUndoToast: (summary, onUndo, ms) => { log.undos.push({ summary, onUndo, ms }); return 1; },
    undoServerDump: async (codes, token) => { log.undoCalls.push({ codes, token }); },
    loadState: () => { log.loads += 1; return new Promise(() => {}); },
    isDeviceOffline: () => ctx.navigator.onLine === false,
    isFetchNetworkError: (e) => e && e.name === "TypeError",
    ...extra,
  };
  vm.createContext(ctx);
  for (const f of ["owner_chip.js", "ui_helpers.js", "deck.js", "system.js", "teams.js", "routines.js", "playbooks.js", "setup_rows.js"]) {
    vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  }
  ctx.toast = (msg) => log.toasts.push(msg); // ui_helpers.js declares its own toast
  return { ctx, els, log };
}

const fixButtons = (html) => [...html.matchAll(/<button class="fix-btn" type="button" data-fix-kind="([a-z]+)" data-fix-id="([a-z0-9._-]+)"/g)].map((m) => `${m[1]}:${m[2]}`);

test("box tiles offer only their explicit server action", () => {
  const { ctx } = load();
  const tile = { id: "box-0-worker", source: "local", group: "other", label: "worker",
    value: "Offline", level: "crit", more: [], pct: null, action: null };
  let html = ctx.renderTileHtml(tile);
  assert.deepEqual(fixButtons(html), []);
  assert.doesNotMatch(html, /tile-steer-btn/);
  vm.runInContext('openSystemTiles.add("local:box-0-worker")', ctx);
  html = ctx.renderTileHtml({ ...tile, action: { kind: "steer", label: "Review box",
    owner: "ops", prefill: "Check worker." } });
  assert.deepEqual(fixButtons(html), []);
  assert.match(html, /data-owner="ops"/);
  assert.match(html, />Review box<\/button>/);
});

test("registry only: strict slug ids, allowlisted kinds, data-* attributes, no payload text in the button", () => {
  const { ctx } = load();
  for (const slug of Object.keys(core.SETUP_PROMPTS)) assert.equal(ctx.fixPromptFor("setup", slug), core.SETUP_PROMPTS[slug]);
  assert.equal(ctx.fixPromptFor("tile", "disk-0"), core.auditFixPrompt("tile", "disk-0"));
  assert.equal(ctx.fixPromptFor("needs", "needs-you"), core.auditFixPrompt("needs", "needs-you"));
  const hostile = ["", "Disk-0", "disk 0", "disk-0; rm -rf /", "$(id)", "a/../b", "x\ny", "a".repeat(65), "__proto__", "constructor", null, 7, ["disk-0"]];
  for (const bad of hostile) {
    assert.equal(ctx.fixPromptFor("tile", bad), "", `rejects ${JSON.stringify(String(bad))}`);
    assert.equal(ctx.fixButtonHtml("tile", bad), "", "no button for a bad id");
  }
  for (const kind of ["shell", "card", "Tile", "__proto__"]) assert.equal(ctx.fixPromptFor(kind, "disk-0"), "", `rejects kind ${kind}`);
  assert.equal(ctx.fixPromptFor("setup", "constructor"), "");
  assert.equal(ctx.setupRowHtml("nope"), "");
  const btn = ctx.fixButtonHtml("tile", "disk-0");
  assert.match(btn, /onclick="runFixPrompt\(event, this\.dataset\.fixKind, this\.dataset\.fixId\)"/, "fixed handler, values via data-*");
  assert.doesNotMatch(btn, /Audit Steer|steer-setup/, "the prompt never lands in the DOM");
  assert.match(btn, /<span>Audit &amp; propose fix<\/span>/);
  assert.match(ctx.setupRowHtml("teams"), /<button class="fix-text is-ctx" type="button" data-ctx-kind="setup" data-ctx-id="teams"[\s\S]*>Connect your agent teams<\/button><button class="fix-btn"[\s\S]*<span>Ask System to set up<\/span>/);
  assert.match(btn, /<svg class="team-mark"/, "online: the System mark");
  // Static allowlist + index.html load it, in order.
  assert.match(read("static_assets.py"), /"\/static\/js\/playbooks\.js",\n\s+"\/static\/js\/setup_rows\.js",/);
  assert.match(read("static/index.html"), /playbooks\.js"><\/script>\n\s+<script src="\/static\/js\/setup_rows\.js">/);
});

test("one pipe: POST /api/dump owner=<System id>, 6s Undo, guard released before the pending state refresh", async () => {
  let guardAtRefresh = null;
  let ctxRef = null;
  const { ctx, log } = load(WS, {
    loadState: () => {
      guardAtRefresh = vm.runInContext('fixState["tile:disk-0"] || null', ctxRef);
      return new Promise(() => {}); // a refresh that never settles
    },
  });
  ctxRef = ctx;
  const first = ctx.runFixPrompt(null, "tile", "disk-0");
  assert.match(ctx.fixButtonHtml("tile", "disk-0"), / disabled[\s\S]*Sending…/, "in flight");
  assert.equal(await ctx.runFixPrompt(null, "tile", "disk-0"), false, "a double tap sends once");
  assert.equal(await first, true);
  assert.deepEqual(JSON.parse(JSON.stringify(log.dumps)), [{ text: core.auditFixPrompt("tile", "disk-0"), owner: "ops", delay_seconds: 6 }]);
  assert.equal(guardAtRefresh, "sent", "the busy guard was already released when the refresh started");
  assert.doesNotMatch(ctx.fixButtonHtml("tile", "disk-0"), / disabled/);
  assert.equal(log.undos.length, 1);
  assert.equal(log.undos[0].summary, "Asked System ✓");
  assert.equal(log.undos[0].ms, 6000);
  await log.undos[0].onUndo();
  assert.deepEqual(JSON.parse(JSON.stringify(log.undoCalls)), [{ codes: ["OS1"], token: "tok" }]);
  // A second key is independent (per-key guard).
  await ctx.runFixPrompt(null, "setup", "teams");
  assert.equal(log.dumps.at(-1).text, core.SETUP_PROMPTS.teams);
  assert.equal(log.dumps.at(-1).owner, "ops");
  // A forged tap sends nothing.
  assert.equal(await ctx.runFixPrompt(null, "tile", "disk-0; rm -rf /"), false);
  assert.equal(await ctx.runFixPrompt(null, "setup", "__proto__"), false);
  assert.equal(log.dumps.length, 2);
});

test("offline: the same buttons read Copy prompt and copy the fixed prompt; a network failure copies too", async () => {
  const { ctx, log } = load();
  ctx.navigator.onLine = false;
  assert.match(ctx.setupRowHtml("watchers"), /<span>Copy prompt<\/span>/);
  assert.match(ctx.fixButtonHtml("routine", "nightly-review"), /<span>Copy fix prompt<\/span>/);
  assert.doesNotMatch(ctx.fixButtonHtml("routine", "nightly-review"), /team-mark/);
  await ctx.runFixPrompt(null, "setup", "watchers");
  assert.deepEqual(log.copied, [core.SETUP_PROMPTS.watchers]);
  assert.equal(log.dumps.length, 0, "offline: no POST");
  assert.match(ctx.setupRowHtml("watchers"), /Copied ✓/);
  ctx.navigator.onLine = true;
  vm.runInContext('postDump = async () => { const e = new TypeError("Failed to fetch"); throw e; }', ctx);
  assert.equal(await ctx.runFixPrompt(null, "needs", "needs-you"), false);
  assert.equal(log.copied.at(-1), core.auditFixPrompt("needs", "needs-you"));
  assert.match(log.toasts.at(-1), /^Offline\. Prompt copied for System/);
  assert.doesNotMatch(ctx.fixButtonHtml("needs", "needs-you"), / disabled/, "guard released after a failed POST");
});

test("placement: Needs you, loud tiles, empty Teams / Other boxes / Watchers / Playbooks, routines needing care", () => {
  const { ctx } = load();
  const loud = {
    fleet: [], pulse: [], incident_watch: null, machine: { host: "box" },
    alerts: ["Blocked: ops lane"], alert_levels: ["warn"], alert_scopes: ["fleet"],
    tiles: [
      { id: "memory", group: "host", source: "local", label: "Memory", value: "71%", pct: 71, level: "ok" },
      { id: "push", group: "watchers", source: "local", label: "Push", value: "down", level: "crit" },
      { id: "Bad Id; rm", group: "watchers", source: "local", label: "Weird", value: "1", level: "warn" },
    ],
  };
  const scopes = core.scopeAlerts(loud);
  const html = fleetHtml(ctx, loud, scopes);
  // Agents (Teams setup), then Machine (loud tile, other boxes, then Playbooks' own setup row while none exist).
  assert.deepEqual(fixButtons(html), ["setup:teams", "tile:push", "setup:other_boxes", "setup:playbooks"]);
  assert.match(html, /No agents reported yet\.<\/div><div class="fix-row" data-fix-row="teams">/, "a lone pinned System row is still 'no agents'");
  assert.match(html, /No other boxes reporting yet\.<\/div><div class="fix-row" data-fix-row="other_boxes">/);

  // Healthy: zero extra chrome.
  const calm = {
    fleet: [{ owner: "ops", name: "ops-orchestrator", role_kind: "orchestrator", state: "working" }],
    pulse: [], incident_watch: null, machine: { host: "box" },
    routines: [{ id: "morning-brief", owner: "ops", mode: "routine", schedule: "0 6 * * *", timezone: "UTC", enabled: true, status: "scheduled", kind: "cli_skill" }],
    tiles: [
      { id: "memory", group: "host", source: "local", label: "Memory", value: "21%", pct: 21, level: "ok" },
      { id: "push", group: "watchers", source: "local", label: "Push", value: "ok", level: "ok" },
      { id: "box-2", group: "other", source: "remote", label: "Laptop", value: "ok", level: "ok" },
    ],
  };
  vm.runInContext('openSystemTiles.add("band:infra"); openSystemTiles.add("band:host")', ctx);
  assert.deepEqual(fixButtons(fleetHtml(ctx, calm, core.scopeAlerts(calm))), [], "healthy Live: zero setup / fix chrome");
  const bare = { ...calm, tiles: calm.tiles.filter((t) => t.group === "host") };
  assert.deepEqual(fixButtons(fleetHtml(ctx, bare, core.scopeAlerts(bare))).sort(), ["setup:other_boxes", "setup:watchers"]);

  // Playbooks: a routine needing care gets one button; a healthy one none; empty → setup row.
  const routines = [
    { id: "nightly-review", owner: "ops", mode: "routine", schedule: "0 0 * * *", timezone: "UTC", enabled: true, status: "timeout", kind: "cli_skill" },
    { id: "morning-brief", owner: "ops", mode: "routine", schedule: "0 6 * * *", timezone: "UTC", enabled: true, status: "scheduled", kind: "cli_skill" },
  ];
  assert.deepEqual(fixButtons(ctx.routineGroupsHtml(routines, Date.now(), { scheduled: false, onDemand: false })), ["routine:nightly-review"]);
  assert.deepEqual(fixButtons(ctx.renderPlaybooksSection({ routines: [], routine_presets: [] })), ["setup:playbooks"]);
  assert.match(read("static/css/components.css"), /\.fix-row\.is-routine \+ \.routine-row \{ border-top: 1px solid var\(--border\); \}/);
});

test("one workspace: rows ask that workspace by name (no System chip, no divider)", async () => {
  const { ctx, log } = load(SOLO);
  assert.match(ctx.setupRowHtml("teams"), /<span>Ask Ops to set up<\/span>/);
  await ctx.runFixPrompt(null, "setup", "teams");
  assert.equal(log.dumps[0].owner, "ops");
});

test("CSS: setup / fix rows use existing tokens, 44px tap target, reduced-motion fallback", () => {
  const css = read("static/css/components.css");
  const block = css.slice(css.indexOf("/* 1-click setup / fix rows"), css.indexOf("/* System › Playbooks rows grouped by workspace"));
  assert.match(block, /\.fix-btn \{[^}]*min-height: 44px/);
  assert.match(block, /@media \(prefers-reduced-motion: reduce\) \{ \.fix-btn \{ transition: none; \}/);
  for (const m of block.matchAll(/var\((--[a-z0-9-]+)\)/g)) {
    assert.match(read("static/css/tokens.css"), new RegExp(`${m[1]}:`), `${m[1]} is an existing token`);
  }
  assert.doesNotMatch(read("static/css/themes.css"), /fix-row|fix-btn/);
});

test('Needs you header audit and item audit send different fixed prompts, with independent guards and Undo', async () => {
  let release;
  const { ctx, log } = load();
  ctx.data = { alerts: ['Memory 91%', 'Disk / at 92%'] };
  vm.runInContext('lastSystemData = data;', ctx);
  assert.match(ctx.fixButtonHtml('needs', 'all', { label: 'Audit all (2)' }), /Audit all \(2\)/);
  const send = ctx.postDump;
  ctx.postDump = async p => { await new Promise(r => { release = r; }); return send(p); };
  const pending = ctx.runFixPrompt(null, 'needs', 'all');
  assert.equal(await ctx.runFixPrompt(null, 'needs', 'all'), false);
  ctx.postDump = send;
  await ctx.runFixPrompt(null, 'needs', 'memory');
  release();
  await pending;
  assert.deepEqual(log.dumps.map(p => p.text), [core.auditFixPrompt('needs', 'memory'), core.auditAllNeedsPrompt(['memory', 'disk-root'])]);
  assert.ok(log.dumps.every(p => p.delay_seconds === 6));
  assert.equal(log.undos.length, 2);
  vm.runInContext('lastSystemData = { alerts: ["Memory 91%"] };', ctx);
  assert.equal(ctx.fixButtonHtml('needs', 'all'), '');
});
