// Status primitives (docs/DESIGN.md): live agents / teams, working requests, parked / later never
// share a word. "working" only ever counts in-flight requests; agent panes read "N agents".
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const WORKSPACES = [
  { id: "ops", label: "Ops", letter: "O", pulse: true },
  { id: "product", label: "Product", letter: "P", pulse: true },
];
const PULSE = [
  { owner: "ops", state: "moving", active_count: 1, opened_today: 23, resolved_today: 23 },
  { owner: "product", state: "moving", active_count: 2, opened_today: 16, resolved_today: 17 },
];
const WAITING = Array.from({ length: 9 }, (_, i) => ({ code: `W${i + 1}`, owner: i % 2 ? "ops" : "product" }));

function loadPwa() {
  const ctx = {
    console, CSS: { escape: (s) => String(s) },
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    document: { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] },
    WORKSPACE_LIST: WORKSPACES, pulseTeams: { ops: "Ops", product: "Product" },
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/,
    parkedActionItems: [{ code: "A1" }], snoozedItems: [{ code: "S1" }], waitingItems: WAITING,
    catchupButtonHtml: (owner) => `<button class="btn-catchup" data-owner="${owner}">Catch me up</button>`,
    triggerHaptic() {},
  };
  vm.createContext(ctx);
  for (const f of ["ui_helpers.js", "system.js", "activity.js"]) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js", f), "utf8"), ctx, { filename: f });
  }
  vm.runInContext(`businessPulse = ${JSON.stringify(PULSE)}; recentStatsCache = { cleared_today: 47 };`, ctx);
  return ctx;
}

test("Pulse strip owns fleet + today: explicit team noun, no request count, no 'working'/'waiting'", () => {
  const s = core.summarizeQuietPulseStrip({ pulse: PULSE, parkedCount: 1, waitingCount: 9, completedToday: 47 });
  assert.equal(s.text, "2 teams active · 1 parked · 47 done");
  assert.equal(s.tone, "active");
  assert.equal(core.summarizeQuietPulseStrip({ pulse: [PULSE[0]] }).text, "1 team active");
  assert.doesNotMatch(s.text, /working|waiting/);
  assert.deepEqual(s.segments.map((x) => x.key), ["active", "parked", "done"]);
});

test("Live Teams rows count agent panes as agents and omit card-churn new/done counters", () => {
  assert.equal(core.pulseSummaryLine(PULSE[0]), "1 agent");
  assert.equal(core.pulseSummaryLine(PULSE[1]), "2 agents");
  assert.equal(core.pulseSummaryLine({ owner: "ops", state: "caught_up", opened_today: 9, resolved_today: 9 }), "");
  for (const row of core.quietTeamRows(PULSE, WORKSPACES)) {
    assert.doesNotMatch(row.line, /working|waiting|opened|resolved|\bnew\b|\bdone\b|No updates reported/i);
  }
});

test("Fleet tiles and strip use the same agent noun as Live Teams", () => {
  const fleet = [
    { owner: "ops", name: "ops-a", state: "working" },
    { owner: "ops", name: "ops-b", state: "working" },
    { owner: "product", name: "product-a", state: "blocked" },
  ];
  assert.equal(core.fleetStripSummary({ fleet }), "2 teams · 2 agents · 1 blocked");
  const { active } = core.fleetByTeam(fleet, [], {});
  const ops = active.find((t) => t.owner === "ops");
  assert.equal(ops.tile.value, "2 agents");
  assert.match(ops.meta, /^2 agents/);
});

test("PWA Home: one screen, one 'working' (the Activity pill), matching the Working segment", () => {
  const ctx = loadPwa();
  const html = ctx.renderQuietPulseStrip();
  const line = html.match(/<span class="quiet-line">([^<]*)<\/span>/)[1];
  assert.equal(line, "2 teams active · 1 parked · 47 done");
  assert.match(html, /<span class="pulse-summary" title="1 agent">1 agent<\/span>/);
  assert.match(html, /<span class="pulse-summary" title="2 agents">2 agents<\/span>/);
  assert.doesNotMatch(html, /23 new|23 done|16 new|17 done|No updates reported/);
  assert.doesNotMatch(html, /\bworking\b|\bwaiting\b/i);
  // A quiet team with only opened_today / resolved_today omits the summary span completely
  vm.runInContext(`businessPulse = [{ owner: "ops", state: "caught_up", opened_today: 8, resolved_today: 8 }];`, ctx);
  const quietHtml = ctx.renderQuietPulseStrip();
  assert.doesNotMatch(quietHtml, /pulse-summary|8 new|8 done|No updates reported/);
  const c = ctx.activityCounts();
  assert.deepEqual([c.working, c.parked, c.snoozed, c.later], [9, 1, 1, 2], "Later = parked + snoozed");
  assert.equal(ctx.activityPillText(c), "9 working · 2 later");
  // The Home shortcut never repeats what the one header pill already says.
  assert.equal(ctx.activityPillText(c, "alert"), "9 working · 2 later");
  assert.equal(ctx.activityPillText(c, "working"), "2 later");
  assert.equal(ctx.activityPillText(c, "later"), "");
});

test("Request surfaces say Working, never 'Waiting on' (that word is the team's 'waiting on you' chip)", () => {
  const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");
  assert.match(read("static/index.html"), /<span id="waitingLabel">Working with agents<\/span>/);
  assert.doesNotMatch(read("static/js/activity.js"), /`Waiting on /);
  assert.match(read("static/js/detail.js"), />Hide from Working<\/button>/);
  assert.match(read("herdr/steer/mods/steer/cards.js"), /title: "Working with agents"/);
  for (const f of ["static/js/api.js", "herdr/steer/mods/steer/main.js"]) assert.doesNotMatch(read(f), /catch you up on \$\{n\} waiting/);
});
