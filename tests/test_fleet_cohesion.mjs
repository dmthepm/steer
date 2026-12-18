// System › Live sees every configured team: one hairline Teams list, worst status first, and a calm strip.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

// Fleet, both tabs: Agents (alert line, one card per workspace) then Machine (band, Needs you, infra, Playbooks).
const fleetHtml = (ctx, data) => ctx.agentsSegmentHtml(data) + ctx.renderMachineSegment(data);

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SHARED = path.join(ROOT, "shared/steer_core.js");
const MIRROR = path.join(ROOT, "herdr/steer/mods/steer/steer_core.js");
const core = await import(SHARED);

const WORKSPACES = [
  { id: "ops", label: "Ops", letter: "O", pulse: true },
  { id: "product", label: "Product", letter: "P", pulse: true },
  { id: "studio", label: "Studio", letter: "S", pulse: false },
  { id: "shop", label: "Shop", letter: "H", pulse: false },
  { id: "personal", label: "Personal", letter: "L", pulse: false },
];
const ORDER = WORKSPACES.map((w) => w.id);
const role = (owner, name, state, extra = {}) => ({ owner, name, display_label: name, role_kind: "standing", state, ...extra });

const FLEET = [
  role("ops", "ops-orchestrator", "idle", { role_kind: "orchestrator", app: "claude" }),
  role("ops", "ops-docs", "idle", { app: "codex" }),
  role("product", "product-orchestrator", "working", { role_kind: "orchestrator", app: "claude" }),
  role("product", "product-design", "working", { app: "antigravity" }),
  role("studio", "studio-orchestrator", "idle", { role_kind: "orchestrator" }),
  role("studio", "studio-editor", "working", { app: "claude-code" }),
  role("shop", "shop-orchestrator", "working", { role_kind: "orchestrator", app: "agy" }),
  role("shop", "shop-catalog", "shell", { app: "bash" }),
  role("personal", "personal-orchestrator", "idle", { role_kind: "orchestrator" }),
  role("personal", "personal-notes", "idle"),
];
const PULSE = [
  { owner: "product", state: "moving", active_count: 2, team_label: "Product" },
  { owner: "studio", state: "moving", active_count: 1, team_label: "Studio" },
  { owner: "shop", state: "moving", active_count: 1, shell_count: 1, team_label: "Shop" },
  { owner: "ops", state: "quiet", team_label: "Ops" },
  { owner: "personal", state: "caught_up", queue_ready: 0, resolved_today: 2, team_label: "Personal" },
];

test("D248 mirror: shared steer_core.js is byte-identical to the Herdr copy", () => {
  assert.equal(fs.readFileSync(SHARED, "utf8"), fs.readFileSync(MIRROR, "utf8"));
});

test("D248 fleetByTeam: every configured team is one row (no cap), worst status first and then by name", () => {
  const { teams, activeCount, reported } = core.fleetByTeam(FLEET, PULSE, { teamOrder: ORDER, workspaces: WORKSPACES });
  assert.deepEqual(teams.map((t) => t.owner), ["product", "shop", "studio", "ops", "personal"], "working teams, then quiet ones, each by name");
  assert.deepEqual(teams.map((t) => t.status.key), ["working", "working", "working", "quiet", "quiet"]);
  assert.deepEqual([activeCount, reported], [3, true], "every team with a working agent counts, not two");
  const by = Object.fromEntries(teams.map((t) => [t.owner, t]));
  assert.deepEqual([by.product.working, by.product.roster, by.product.line], [2, 2, "2 of 2 agents · working"]);
  assert.deepEqual([by.studio.working, by.studio.roster, by.studio.line], [1, 2, "1 of 2 agents · working"]);
  assert.equal(by.personal.line, "0 of 2 agents · quiet");
  assert.deepEqual([by.shop.letter, by.shop.teamName, by.shop.size], ["H", "Shop", 2]);
  // A bare-shell role is down inside its team; the team's own word stays the server's.
  assert.deepEqual(by.shop.active.map((r) => [r.name, r.status.key]), [["shop-catalog", "down"], ["shop-orchestrator", "working"]]);
  assert.deepEqual(by.personal.active, []);
  assert.deepEqual(by.personal.quiet.map((r) => r.name), ["personal-notes", "personal-orchestrator"]);
  for (const t of teams) {
    assert.deepEqual(Object.keys(t).sort(), ["active", "cards", "incident", "isSystem", "letter", "line", "moreCards", "owner", "priority", "pulse", "quiet",
      "quietAgeText", "quietTier", "roster", "size", "status", "teamName", "unknown", "working"], "one team shape for both clients");
    assert.doesNotMatch(t.line, /\d+ working|ready|standby|Clear/i);
  }
});

test("D619 quiet roles sort by age then display label, with missing ages last and tickets intact", () => {
  const nowSec = 2_000_000;
  const idle = (name, age, extra) => role("ops", name, "idle", { state_since_ts: nowSec - age, ...extra });
  const fleet = [
    role("ops", "Missing", "idle", { working_started_at: nowSec - 10 }),
    idle("Old", 172800), idle("Recent", 120), idle("Later", 21600),
    idle("Z", 120, { display_label: "First", ticket_meta: { ticket: "T-7" } }),
    idle("Ahead", -301, { role_kind: "orchestrator" }),
  ];
  const [team] = core.fleetByTeam(fleet, [], { nowSec }).teams;
  assert.deepEqual(team.quiet.map(r => [r.label, r.idleAgeSec, r.idleTier, r.meta, r.isIdleAge]), [
    ["First", 120, "fresh", "T-7", false], ["Recent", 120, "fresh", "2m", true],
    ["Later", 21600, "today", "6h", true], ["Old", 172800, "cold", "2d", true],
    ["Ahead", null, "unknown", "", false], ["Missing", null, "unknown", "", false],
  ]);
  assert.deepEqual([team.line, team.quietTier, team.quietAgeText], ["0 of 6 agents · quiet · 2m", "fresh", "2m"]);
  const [working] = core.fleetByTeam([...fleet, role("ops", "Busy", "working", { state_since_ts: nowSec - 120 })], [], { nowSec }).teams;
  assert.deepEqual([working.line, working.quietTier, working.quietAgeText], ["1 of 7 agents · working", "", ""]);
  assert.deepEqual([working.active[0].idleTier, working.active[0].idleAgeSec, working.active[0].meta], ["", null, "2m"]);
  const [stale] = core.fleetByTeam(fleet, [], { nowSec, staleAgeSec: 180 }).teams;
  assert.deepEqual([stale.line, stale.quietTier, stale.quietAgeText, stale.quiet], ["— · last seen 3m ago", "", "", []]);
});

test("D619 quiet team ages change tier at exactly 2h and 24h and never invent a duration", () => {
  const nowSec = 2_000_000;
  for (const [age, tier, text] of [
    [-300, "fresh", "<1m"], [0, "fresh", "<1m"], [7199, "fresh", "1h"], [7200, "today", "2h"],
    [86399, "today", "23h"], [86400, "cold", "1d"], [14 * 86400, "cold", "2w"],
  ]) {
    const [team] = core.fleetByTeam([role("ops", "Docs", "done", { state_since_ts: nowSec - age })], [], { nowSec }).teams;
    assert.deepEqual([team.quietTier, team.quietAgeText, team.line], [tier, text, `0 of 1 agent · quiet · ${text}`]);
  }
  for (const ts of [undefined, null, 0, -1, "123", NaN, Infinity, nowSec + 301]) {
    const [team] = core.fleetByTeam([role("ops", "Docs", "idle", { state_since_ts: ts })], [], { nowSec }).teams;
    assert.deepEqual([team.quietTier, team.quietAgeText, team.line, team.quiet[0].meta], ["", "", "0 of 1 agent · quiet", ""]);
  }
});

test("D248 fleetByTeam: the server's status word wins; roles alone decide only when no Pulse row was sent", () => {
  const one = (fleet, pulse, opts = { workspaces: WORKSPACES }) => core.fleetByTeam(fleet, pulse, opts).teams.find((t) => t.size || t.pulse);
  // An older server's waiting row names one blocking card: the team waits on you, and the card is listed.
  const waiting = one([role("shop", "shop-orchestrator", "idle", { role_kind: "orchestrator" })],
    [{ owner: "shop", state: "waiting_on_you", blocking_code: "S12", blocking_subject: "Ship it?" }]);
  assert.deepEqual([waiting.status.key, waiting.line], ["waiting_on_you", "0 of 1 agent · waiting on you"]);
  assert.deepEqual(waiting.cards.map((c) => [c.owner, c.code, c.kind, c.text]), [["shop", "S12", "decision", "Ship it?"]]);

  const down = one([role("studio", "studio-orchestrator", "offline", { role_kind: "orchestrator" })], [], {});
  assert.deepEqual([down.status.key, down.line], ["down", "0 of 1 agent · down"]);
  assert.deepEqual(down.active.map((r) => r.status.key), ["down"]);

  // An incident is Needs you's business: it never changes a team's status word.
  const incident = one([], [{ owner: "personal", state: "quiet", incident: { p0: 0, p1: 2 } }], {});
  assert.deepEqual([incident.status.key, incident.line], ["quiet", "quiet"]);

  // A role nobody has verified is not quiet and not down: with no Pulse row the team is a dash.
  const unverified = one([role("shop", "shop-orchestrator", "unknown", { role_kind: "orchestrator" })], [], {});
  assert.deepEqual([unverified.status.key, unverified.line], ["unknown", "—"]);
  // The server's field decides, also against an older state word on the same row.
  assert.equal(one([], [{ owner: "shop", status: "quiet", state: "down" }]).status.key, "quiet");
  assert.equal(one([], [{ owner: "shop", status: null, state: "moving" }]).status.key, "unknown", "null is 'not observed', never the old word");
  assert.equal(one([], [{ owner: "shop", status: "ALL CLEAR" }]).status.key, "unknown", "a word outside the five is a dash");
});

test("D248 fleetByTeam: labels resolve row -> workspace -> role -> humanized; letters are validated", () => {
  const out = core.fleetByTeam(
    [role("night-shift", "night-shift-orchestrator", "working", { role_kind: "orchestrator" })],
    [{ owner: "studio", state: "quiet" }, { owner: "__proto__", state: "moving" }, { owner: "<img src=x>", state: "moving" }],
    { workspaces: [...WORKSPACES, { id: "evil", label: "Evil", letter: "<b>" }] },
  );
  const all = out.teams;
  assert.deepEqual(all.map((t) => t.owner).sort(), ["evil", "night-shift", "ops", "personal", "product", "shop", "studio"],
    "every configured workspace plus the reported teams; a forbidden or malformed owner is no team");
  assert.deepEqual(all.filter((t) => t.size || t.pulse).map((t) => t.owner).sort(), ["night-shift", "studio"]);
  assert.equal(all.find((t) => t.owner === "night-shift").teamName, "Night Shift");
  assert.equal(all.find((t) => t.owner === "night-shift").letter, "N");
  assert.equal(all.find((t) => t.owner === "studio").teamName, "Studio");
  assert.equal(all.find((t) => t.owner === "evil").letter, "E");
  assert.equal(core.teamLetter("evil", [{ id: "evil", letter: "<b>" }]), "E");
  assert.equal(core.teamLetter("_x", []), "?");
});

test("D248 fleetStripParts: team count equals the Teams rows (fleet ∪ pulse owners)", () => {
  const data = { fleet: FLEET, pulse: [...PULSE, { owner: "garden", state: "quiet" }] };
  const p = core.fleetStripParts(data);
  const { teams } = core.fleetByTeam(data.fleet, data.pulse, {});
  assert.equal(p.teams, teams.length);
  assert.equal(p.teams, 6);
  assert.deepEqual([p.teamsLabel, p.countsLabel], ["6 teams", "4 agents · 1 down"]);
  assert.equal(core.fleetStripSummary(data), "6 teams · 4 agents · 1 down");
  // Legacy contract still holds.
  assert.equal(core.fleetStripSummary({ fleet: [{ owner: "a", state: "working" }, { owner: "b", state: "blocked" }, { owner: "b", state: "shell" }] }),
    "2 teams · 1 agent · 1 blocked · 1 down");
});

test("D248 fleetLiveRoles: every live / down role with provider marks, most urgent first", () => {
  const fleet = [...FLEET,
    role("studio", "studio-lane", "idle", { role_kind: "task", app: "codex", ticket_meta: { ticket: "ST-9", ticket_url: "https://tracker.example/ST-9", pr: "web#4", pr_url: "https://code.example/web/4" } }),
    role("personal", "personal-sync", "offline")];
  const live = core.fleetLiveRoles(fleet, { teamOrder: ORDER, workspaces: WORKSPACES });
  assert.equal(live.show, true);
  const names = live.rows.map((r) => r.name);
  assert.deepEqual(names.slice(0, 2).sort(), ["personal-sync", "shop-catalog"], "shell / offline lead");
  assert.ok(!names.includes("ops-docs") && !names.includes("personal-notes"), "idle roles stay in their team tile");
  const by = Object.fromEntries(live.rows.map((r) => [r.name, r]));
  assert.equal(by["shop-catalog"].provider, "shell");
  assert.equal(by["studio-editor"].provider, "claude");
  assert.equal(by["product-design"].provider, "agy");
  assert.equal(by["shop-orchestrator"].provider, "agy");
  assert.equal(by["studio-lane"].provider, "codex");
  assert.equal(by["studio-lane"].ticket, "ST-9");
  assert.equal(by["studio-lane"].pr, "web#4");
  assert.equal(by["studio-orchestrator"], undefined);
  assert.equal(by["studio-editor"].teamName, "Studio");
  assert.equal(core.fleetLiveRoles([role("ops", "ops-x", "offline")]).show, false, "offline alone does not open the card");
});

test("D248 quietStripRows / quietTeamRows: active + priority teams only, never hiding a working team", () => {
  const rows = core.quietStripRows(PULSE, WORKSPACES).map((r) => r.owner);
  assert.deepEqual(rows, ["product", "studio", "shop", "ops"], "quiet non-priority teams drop; working studio/shop stay");
  assert.deepEqual(core.quietTeamRows(PULSE, WORKSPACES).map((r) => [r.owner, r.label]),
    [["product", "Product"], ["studio", "Studio"], ["shop", "Shop"], ["ops", "Ops"]]);
  assert.equal(core.quietStripRows(PULSE, []).length, PULSE.length, "no workspace config keeps every row");
  assert.ok(core.isPulseRowActive({ state: "quiet", incident: { breaker_tripped: true } }));
  assert.ok(!core.isPulseRowActive({ state: "caught_up" }));
});

// ---- PWA renderer (static/js/system.js) in a VM with the real shared core --------------------------

function loadPwa({ workspaces = WORKSPACES, pulseTeams = { ops: "Ops", product: "Product" } } = {}) {
  const store = new Map();
  const ctx = {
    console, CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) },
    document: { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] },
    WORKSPACE_LIST: workspaces, pulseTeams, CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/,
    parkedActionItems: [], waitingItems: [],
    triggerHaptic() {},
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/ui_helpers.js"), "utf8"), ctx, { filename: "ui_helpers.js" });
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/deck.js"), "utf8"), ctx, { filename: "deck.js" });
  for (const f of ["system.js", "teams.js"]) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js", f), "utf8"), ctx, { filename: f });
  }
  return ctx;
}

const scopes = { fleet: [], machine: [], levelFleet: "ok", levelMachine: "ok", level: "ok", levelLive: "ok", levelPlaybooks: "ok" };

// A snapshot the clients treat as fresh: without `collected_at` every team reads as a dash (nothing is inferred).
const live = (extra = {}) => ({ fleet: FLEET, pulse: PULSE, incident_watch: null, collected_at: new Date().toISOString(), ...extra });
const rowsOf = (html) => [...html.matchAll(/id="sys-team-([a-z-]+)" data-team="[a-z-]+" data-status="([a-z_]+)"/g)].map((m) => `${m[1]}:${m[2]}`);
const rowOf = (html, own) => html.slice(html.indexOf(`id="sys-team-${own}"`)).split('<div class="team-row ')[0];
const lineOf = (html, own) => (rowOf(html, own).match(/<span class="team-line">([^<]*)</) || [])[1];
const RETIRED = /RUNNING NOW|QUEUED NEXT|SHIPPED TODAY|ALL CLEAR|All clear|\bSTALE\b|\bWAITING\b|\bowed\b|standby|for you|No priority set|pipe-rail|focus-line|team-focus-btn/;

test("PWA Live: ONE hairline Teams list, one row per team, worst status first; no rails, no Live Roles card", () => {
  const ctx = loadPwa();
  const html = fleetHtml(ctx, live(), scopes);
  assert.match(html, /id="sysTeams"[\s\S]*<span>Teams · 3 active<\/span>/);
  assert.equal((html.match(/class="agents-list"/g) || []).length, 1, "one list, not Active + Standby sections");
  assert.equal((html.match(/<section class="team-list agents-card"/g) || []).length, 5, "one card per workspace");
  assert.deepEqual(rowsOf(html), ["product:working", "shop:working", "studio:working", "ops:quiet", "personal:quiet"], "status rank, then name");
  assert.equal((html.match(/<div class="team-row is-/g) || []).length, 5, "every team is the same row");
  assert.equal((html.match(/<button class="team-face" type="button" data-tile-key="team:[a-z]+" aria-expanded="false"/g) || []).length, 5, "the whole face is the disclosure");
  assert.deepEqual(["product", "shop", "studio", "ops", "personal"].map((own) => lineOf(html, own)),
    ["2 of 2 agents · working", "1 of 2 agents · working", "1 of 2 agents · working", "0 of 2 agents · quiet", "0 of 2 agents · quiet"]);
  assert.match(rowOf(html, "product"), /<span class="team-status-mark is-working" aria-hidden="true"><\/span><span class="team-name">Product<\/span>/);
  assert.match(rowOf(html, "ops"), /<span class="team-status-mark is-quiet" aria-hidden="true"><\/span>/);
  assert.doesNotMatch(html, /btn-catchup|data-catchup-owner|Catch me up/, "Catch me up has one home: Playbooks");
  assert.doesNotMatch(html, RETIRED);
  assert.doesNotMatch(html, /\d+ working/, "status primitives: live panes read N of M agents");
  assert.doesNotMatch(html, /sysLiveRoles|sysActiveTeams|sysStandbyTeams|team-tile|sys-host-strip|team-body/, "closed rows carry no body");
  assert.doesNotMatch(html, /sysNeedsYou/, "Needs you renders only while something alerts");
  assert.doesNotMatch(html, /routine-|preset-/, "routines and built-in playbooks live on Playbooks, never on Live");
});

test("PWA Live: a row opens in place: the roles that are down, stalled or working, then the N quiet fold", () => {
  const ctx = loadPwa();
  const data = live();
  vm.runInContext('openSystemTiles.add("team:studio"); openSystemTiles.add("team:shop")', ctx);
  let html = fleetHtml(ctx, data, scopes);
  const studio = rowOf(html, "studio");
  assert.match(studio, /<button class="team-face" type="button" data-tile-key="team:studio" aria-expanded="true" aria-controls="sys-team-body-studio" aria-label="Studio: 1 of 2 agents · working"/);
  assert.match(studio, /<div class="team-body" id="sys-team-body-studio">/);
  assert.match(studio, /<div class="team-role is-working" data-agent-name="studio-editor"[^>]*>[\s\S]*?team-role-name">studio-editor<\/span><span class="team-role-vendor">claude<\/span><\/span><span class="team-role-state">working<\/span>/);
  assert.match(studio, /<button class="team-quiet-btn" type="button" data-tile-key="quiet:studio" aria-expanded="false" onclick="toggleSystemTile\(this\)"><span>1 quiet<\/span>/);
  assert.doesNotMatch(studio, /studio-orchestrator/, "quiet roles stay behind the fold");
  // Down leads working inside a team; a bare shell names its vendor as the shell it is.
  const shop = [...rowOf(html, "shop").matchAll(/data-agent-name="([a-z-]+)"[\s\S]*?team-role-state">([a-z ]+)</g)].map((m) => `${m[1]}:${m[2]}`);
  assert.deepEqual(shop, ["shop-catalog:down", "shop-orchestrator:working"]);
  assert.doesNotMatch(rowOf(html, "product"), /team-body/, "the others stay closed");
  ctx.toggleSystemTile({ dataset: { tileKey: "quiet:studio" } });
  html = fleetHtml(ctx, data, scopes);
  assert.match(rowOf(html, "studio"), /data-tile-key="quiet:studio" aria-expanded="true"[\s\S]*<div class="team-roles is-quiet"><div class="team-role is-quiet" data-agent-name="studio-orchestrator"[\s\S]*team-role-state">quiet</);
  assert.doesNotMatch(html, /fsh-|idle \/ ready|state-pill|ROLES \(/, "no sheet, no idle drawer, no state pills");
});

// Security HOLD on 22315804, case 3: rows come from the configured roster as well as from reports. No Pulse row is
// injected for the silent team, and silence is a dash: never quiet, never down.
test("PWA Live: a configured team that reports nothing still gets its row, as a dash", () => {
  const roster = [{ id: "ops", label: "System", kind: "system" }, { id: "product", label: "Product" }];
  const ctx = loadPwa({ workspaces: roster, pulseTeams: {} });
  let html = fleetHtml(ctx, live({ fleet: [role("ops", "ops-orchestrator", "idle", { role_kind: "orchestrator" })], pulse: [] }), scopes);
  assert.deepEqual(rowsOf(html), ["ops:quiet", "product:unknown"]);
  assert.equal(lineOf(html, "product"), "—");
  assert.match(rowOf(html, "product"), /<span class="team-status-mark is-unknown" aria-hidden="true"><\/span>/);
  assert.doesNotMatch(html, /sys-empty/, "a team has reported, so no setup hint");
  html = fleetHtml(ctx, live({ fleet: [], pulse: [] }), scopes);
  assert.deepEqual(rowsOf(html), [], "nobody has reported: the setup hint stands in for the list");
  assert.match(html, /<div class="sys-empty">No agents reported yet\.<\/div>/);
  assert.doesNotMatch(html, /team-list|sysTeams|ALL CLEAR|>quiet</);
});

// Security HOLD r2 case 1, on the rows themselves: with no Pulse row a team's word comes from its roles alone.
test("PWA Live: silent, blocked, down, idle and working teams each read their own word", () => {
  const roster = [{ id: "ops", label: "System", kind: "system" }, { id: "product", label: "Product" }, { id: "studio", label: "Studio" },
    { id: "shop", label: "Shop" }, { id: "personal", label: "Personal" }, { id: "quiet", label: "Quiet" }];
  const ctx = loadPwa({ workspaces: roster, pulseTeams: {} });
  const data = live({ fleet: [
    role("product", "product-qa", "blocked"), role("product", "product-docs", "idle"),
    role("studio", "studio-orchestrator", "offline", { role_kind: "orchestrator" }), role("studio", "studio-editor", "idle"),
    role("shop", "shop-catalog", "idle"), role("personal", "personal-notes", "working", { display_label: "Notes lane" }),
  ], pulse: [] });
  vm.runInContext('for (const o of ["product", "studio", "shop", "personal", "quiet"]) openSystemTiles.add("team:" + o)', ctx);
  const html = fleetHtml(ctx, data, scopes);
  assert.deepEqual(rowsOf(html), ["studio:down", "product:stalled", "personal:working", "shop:quiet", "quiet:unknown", "ops:unknown"],
    "worst first; the System team (ops) sorts by its name like every other team");
  assert.deepEqual(["quiet", "product", "studio", "shop", "personal"].map((own) => lineOf(html, own)),
    ["—", "0 of 2 agents · stalled", "0 of 2 agents · down", "0 of 1 agent · quiet", "1 of 1 agent · working"]);
  assert.match(rowOf(html, "product"), /<div class="team-role is-stalled" data-agent-name="product-qa"[\s\S]*?team-role-state">stalled</);
  assert.match(rowOf(html, "studio"), /<div class="team-role is-down" data-agent-name="studio-orchestrator"[\s\S]*?team-role-state">down</);
  assert.match(rowOf(html, "personal"), /team-role-name">Notes lane<\/span><\/span><span class="team-role-state">working</);
  assert.doesNotMatch(rowOf(html, "quiet"), /team-role|team-quiet-btn/, "a silent team lists no roles");
  assert.doesNotMatch(html, RETIRED);
});

// Security HOLD r3, kept as a sweep of every input a team's word can come from: each older Pulse state word, the new
// `status` field, and each role state, alone, through the real row. Every one reads one of the five words or a dash.
test("PWA Live: every Pulse state and role state reaches the row as one of the five words, or a dash", () => {
  const roster = [{ id: "ops", label: "System", kind: "system" }, { id: "alpha", label: "Alpha" }];
  const ctx = loadPwa({ workspaces: roster, pulseTeams: {} });
  const P = (extra) => [{ owner: "alpha", team_label: "Alpha", ...extra }];
  const R = (state, extra) => [role("alpha", "alpha-docs", state, extra)];
  const cases = [
    ["unknown standing role", R("unknown"), [], "unknown", "—"],
    ["task role in the unknown state", R("unknown", { role_kind: "task" }), [], "unknown", "—"],
    ["Pulse-only down", [], P({ state: "down", orchestrator_state: "offline" }), "down", "down"],
    ["fleet orchestrator offline", [role("alpha", "alpha-orchestrator", "offline", { role_kind: "orchestrator" })], [], "down", "0 of 1 agent · down"],
    ["Pulse waiting_on_you with a card", [], P({ state: "waiting_on_you", blocking_code: "S12", blocking_subject: "Ship it?" }), "waiting_on_you", "waiting on you"],
    ["Pulse waiting with no card", [], P({ state: "waiting", open_cards: 2 }), "waiting_on_you", "waiting on you"],
    ["Pulse stalled", [], P({ state: "stalled", queue_ready: 3 }), "stalled", "stalled"],
    ["Pulse spinning", [], P({ state: "spinning" }), "stalled", "stalled"],
    ["Pulse quota", [], P({ state: "quota" }), "stalled", "stalled"],
    ["Pulse incident only", [], P({ state: "quiet", incident: { p0: 1, p1: 0 } }), "quiet", "quiet"],
    ["Pulse moving", [], P({ state: "moving", active_count: 2 }), "working", "2 of 2 agents · working"],
    ["Pulse working", [], P({ state: "working" }), "working", "working"],
    ["Pulse caught_up", R("idle"), P({ state: "caught_up" }), "quiet", "0 of 1 agent · quiet"],
    ["status field: each of the five", [], P({ status: "waiting_on_you", fleet_status: "working", active_count: 1, roster_count: 3 }), "waiting_on_you", "1 of 3 agents · waiting on you"],
    ["status field beats the old word", [], P({ status: "stalled", state: "moving", active_count: 0, roster_count: 4 }), "stalled", "0 of 4 agents · stalled"],
    ["status null is not observed", R("idle"), P({ status: null, state: "caught_up" }), "unknown", "—"],
    ["blocked role", R("blocked"), [], "stalled", "0 of 1 agent · stalled"],
    ["error role", R("error"), [], "stalled", "0 of 1 agent · stalled"],
    ["bare-shell role", R("shell", { app: "bash" }), [], "down", "0 of 1 agent · down"],
    ["task lane that left is done, not down", R("offline", { role_kind: "task" }), [], "quiet", "0 of 1 agent · quiet"],
    ["idle role holding a ticket", R("idle", { ticket_meta: { ticket: "A-1" } }), [], "quiet", "0 of 1 agent · quiet"],
    ["working role", R("working", { display_label: "Docs lane" }), [], "working", "1 of 1 agent · working"],
  ];
  for (const [name, fleet, pulse, key, line] of cases) {
    const html = fleetHtml(ctx, live({ fleet, pulse }), scopes);
    assert.ok(rowsOf(html).includes(`alpha:${key}`), `${name}: ${rowsOf(html)}`);
    assert.equal(lineOf(html, "alpha"), line, `${name}: line`);
    assert.match(rowOf(html, "alpha"), new RegExp(`team-status-mark is-${core.teamStatus({ status: key }).tone}"`), `${name}: mark`);
    assert.doesNotMatch(html, RETIRED, `${name}: no retired word`);
  }
});

test("PWA Live: Needs you appears only while alerting and carries fleet + machine alerts", () => {
  const ctx = loadPwa();
  const alerting = { fleet: [{ text: "Blocked: Ops QA", level: "warn" }], machine: [{ text: "Disk / at 91%", level: "warn" }], levelFleet: "warn", levelMachine: "warn", level: "warn", levelLive: "warn", levelPlaybooks: "ok" };
  const html = fleetHtml(ctx, { fleet: FLEET, pulse: PULSE, incident_watch: null, alerts: ["Blocked: Ops QA", "Disk / at 91%"] }, alerting);
  assert.match(html, /id="sysNeedsYou"[\s\S]*NEEDS YOU · 2/);
  assert.match(html, /Blocked: Ops QA[\s\S]*Disk \/ at 91%/);
  // Agents leads with one line that opens Machine; Needs you (every alert, every action) lives on Machine.
  assert.ok(html.indexOf('id="fleetAlertLine"') < html.indexOf("sysTeams"), "the alert line sits above Teams");
  assert.match(html, /<span class="fleet-alert-text">2 alerts · (Blocked: Ops QA|Disk \/ at 91%)<\/span>/);
  assert.doesNotMatch(ctx.agentsSegmentHtml({ fleet: FLEET, pulse: PULSE, incident_watch: null, alerts: ["Blocked: Ops QA", "Disk / at 91%"] }), /sysNeedsYou/);
});

test("PWA Live: vitals band (quota + Mem / Disk / Swap / Load) expands full tiles; infra footer folds when calm", () => {
  const ctx = loadPwa();
  const tiles = [
    { id: "pool-primary", group: "capacity", label: "Primary Pool", value: "71%", pct: 71, pace_pct: 60, level: "ok", detail: "2d left" },
    { id: "memory", group: "host", label: "Memory", value: "13 / 32 GB", pct: 42, level: "ok" },
    { id: "pressure", group: "host", label: "Pressure", value: "0%", pct: 0, level: "ok" },
    { id: "swap", group: "host", label: "Swap", value: "Cold", pct: 3, level: "ok" },
    { id: "cpu", group: "host", label: "Load", value: "Calm", pct: 12, level: "ok" },
    { id: "disk-root", group: "host", label: "Disk /", value: "58%", pct: 58, level: "warn" },
    { id: "incident-watch", group: "watchers", label: "Incident Watch", value: "OK", level: "ok" },
    { id: "push", group: "service", label: "Push", value: "OK", level: "ok" },
  ];
  const data = { fleet: [], pulse: [], tiles, incident_watch: null, collected_at: new Date().toISOString() };
  let html = fleetHtml(ctx, data, scopes);
  assert.match(html, /<section class="vitals-band" id="sysVitalsBand"/);
  assert.match(html, /data-tile-key="band:capacity" aria-expanded="false"[\s\S]*vitals-big">71%<[\s\S]*class="tile-pace" style="left:60\.0%"[\s\S]*vitals-sub">Primary Pool · 2d left</);
  const vitals = [...html.matchAll(/vital-k">([A-Za-z]+)<\/span><span class="vital-v">([0-9%]+)</g)].map((m) => `${m[1]} ${m[2]}`);
  assert.deepEqual(vitals, ["Mem 42%", "Disk 58%", "Swap 3%", "Load 12%"]);
  // Each host vital is its own button that raises the contextual composer for that tile (kind / id via data-*).
  assert.match(html, /<button class="vital is-warn" type="button" data-ctx-kind="tile" data-ctx-id="disk-root" data-ctx-level="warn"[\s\S]*?aria-label="Ask System about Disk 58%">\s*<span class="vital-k">Disk/);
  assert.match(html, /<button class="vitals-host-face" type="button" data-tile-key="band:host" aria-expanded="false"/, "the host head still expands its tiles");
  assert.doesNotMatch(html, /<button class="vitals-col vitals-host"/, "no button nested in a button");
  assert.doesNotMatch(html, /sysPoolsCard|sysVitalsCard|Pressure/, "full tiles stay folded until a column is tapped");
  // The fold button always names its section; calm adds a short status, never the alert text.
  assert.match(html, /<section class="infra-foot is-ok" id="sysInfra"[\s\S]*infra-text">Watchers · Service · Boxes<\/span><span class="infra-status">All ok</);
  assert.doesNotMatch(html, /infra-alert/, "calm has no alert line");
  assert.match(html, /data-tile-key="band:infra" aria-expanded="false"/);
  vm.runInContext('openSystemTiles.add("band:host"); openSystemTiles.add("band:capacity")', ctx);
  html = fleetHtml(ctx, data, scopes);
  assert.match(html, /<section class="tile-group" id="sysPoolsCard" data-tile-group="capacity">/);
  assert.match(html, /<section class="tile-group" id="sysVitalsCard" data-tile-group="host">[\s\S]*Pressure/);
  // A loud infra tile opens the footer by itself and names itself; folding it uses its own key.
  const loud = { ...data, tiles: [...tiles.slice(0, 6), { id: "push", group: "service", label: "Push", value: "2 uncertain", detail: "2 uncertain", level: "warn" }] };
  html = fleetHtml(ctx, loud, scopes);
  assert.match(html, /class="infra-foot is-warn is-open"[\s\S]*data-tile-key="band:infra-fold" aria-expanded="true"[\s\S]*infra-text">Watchers · Service · Boxes</);
  // P1-3: the loud tile is a sub-line button that jumps to its tile (scroll + pulse), not the fold toggle.
  assert.match(html, /<button class="infra-alert" type="button" data-infra-jump="local:push"[\s\S]*?onclick="jumpToInfraTile\(this\)"><span class="infra-alert-text">Push: 2 uncertain</);
  assert.match(html, /id="sysInfraBody"/);
  // Folded anyway: the alert stays visible and tapping it reopens the section instead of folding it further.
  vm.runInContext('openSystemTiles.add("band:infra-fold")', ctx);
  html = fleetHtml(ctx, loud, scopes);
  assert.match(html, /class="infra-foot is-warn"[\s\S]*class="infra-alert"/);
  assert.doesNotMatch(html, /id="sysInfraBody"/);
  vm.runInContext('openSystemTiles.delete("band:infra-fold")', ctx);
});

test("PWA Live: multi-pool Fleet Quota rollup shows combined bar + peak subline and expands every individual pool", () => {
  const ctx = loadPwa();
  const multiTiles = [
    { id: "pool-claude", group: "capacity", label: "Claude · Primary", value: "62%", pct: 62, pace_pct: 50, level: "ok", detail: "resets 3h" },
    { id: "pool-codex", group: "capacity", label: "Codex", value: "81%", pct: 81, pace_pct: 70, level: "warn", detail: "resets 1h" },
    { id: "pool-agy", group: "capacity", label: "AGY", value: "34%", pct: 34, level: "ok", stale: true, detail: "stale 18m" },
    { id: "pool-jev", group: "capacity", label: "Jev", value: "12%", pct: 12, level: "ok", detail: "" },
    { id: "memory", group: "host", label: "Memory", value: "13 / 32 GB", pct: 42, level: "ok" },
  ];
  const data = { fleet: [], pulse: [], tiles: multiTiles, incident_watch: null };
  let html = fleetHtml(ctx, data, scopes);
  // Collapsed band: single combined 52% bar in warn tone (Codex 81% never hidden) + peak & stale subline.
  assert.match(html, /vitals-quota is-warn"[^>]*data-tile-key="band:capacity" aria-expanded="false"[\s\S]*vitals-big">51\.6%<[\s\S]*width:51\.6%[\s\S]*class="tile-pace" style="left:60\.0%"[\s\S]*vitals-sub">3 pools · Codex 81% · 1 stale</);
  assert.doesNotMatch(html, /sysPoolsCard/, "individual pools stay folded until Quota is tapped");
  // Tap Quota -> expands full Capacity section with all 4 independent pools.
  vm.runInContext('openSystemTiles.add("band:capacity")', ctx);
  html = fleetHtml(ctx, data, scopes);
  assert.match(html, /<section class="tile-group" id="sysPoolsCard" data-tile-group="capacity">[\s\S]*sys-sec-count">4</);
  for (const label of ["Claude · Primary", "Codex", "AGY", "Jev"]) {
    assert.ok(html.includes(label), `expanded Capacity lists ${label}`);
  }
  // All-stale pools fail closed to unknown / Stale with no meter bar.
  vm.runInContext('openSystemTiles.clear()', ctx);
  const staleHtml = fleetHtml(ctx, {
    fleet: [], pulse: [], incident_watch: null,
    tiles: [
      { id: "pool-a", group: "capacity", label: "Alpha", value: "50%", pct: 50, level: "ok", stale: true, detail: "stale 20m" },
      { id: "pool-b", group: "capacity", label: "Beta", value: "90%", pct: 90, level: "warn", stale: true, detail: "stale 30m" },
    ],
  }, scopes);
  assert.match(staleHtml, /vitals-quota is-unknown"[\s\S]*vitals-big">Stale<[\s\S]*vitals-sub">2 pools · all stale</);
  assert.doesNotMatch(staleHtml, /vitals-quota[\s\S]*tile-bar/, "all-stale rollup renders no meter bar");

  // Spend-cap tiles are excluded from the headline average/count/peak but remain visible in expanded Capacity (including warn/crit).
  const spendTiles = [
    { id: "pool-claude", group: "capacity", label: "Claude · Primary", value: "60%", pct: 60, level: "ok", pool_kind: "agent_quota" },
    { id: "pool-codex", group: "capacity", label: "Codex", value: "40%", pct: 40, level: "ok", pool_kind: "agent_quota" },
    { id: "pool-budget", group: "capacity", label: "Monthly API", value: "0%", pct: 0, level: "ok", pool_kind: "spend_cap" },
    { id: "memory", group: "host", label: "Memory", value: "13 / 32 GB", pct: 42, level: "ok" },
  ];
  let spendHtml = fleetHtml(ctx, { fleet: [], pulse: [], tiles: spendTiles, incident_watch: null }, scopes);
  assert.match(spendHtml, /vitals-big">50%<[\s\S]*vitals-sub">2 pools · Claude · Primary 60%</);
  vm.runInContext('openSystemTiles.add("band:capacity")', ctx);
  spendHtml = fleetHtml(ctx, { fleet: [], pulse: [], tiles: spendTiles, incident_watch: null }, scopes);
  assert.match(spendHtml, /id="sysPoolsCard"[\s\S]*sys-sec-count">3<[\s\S]*Monthly API/);
});

test("PWA Live: labels, letters and role names are escaped (no XSS)", () => {
  const evil = "<img src=x onerror=alert(1)>";
  const ctx = loadPwa({ workspaces: [{ id: "studio", label: evil, letter: "S" }] });
  const fleet = [role("studio", "studio-orchestrator", "working", { role_kind: "orchestrator", display_label: evil, team_label: evil,
    ticket_meta: { ticket: evil, ticket_url: "javascript:alert(1)", pr: evil, pr_url: "javascript:alert(1)" } }),
  role("studio", evil, "idle", { display_label: evil })];
  const pulse = [{ owner: "studio", state: "waiting_on_you", team_label: evil, outcome_line: evil, blocking_code: "S1", blocking_subject: evil,
    priority: { text: evil, set_at: evil, age_seconds: 60 } }];
  const data = live({ fleet, pulse, tiles: [{ id: "pool-x", group: "capacity", label: evil, pct: 5, detail: evil }] });
  const closed = fleetHtml(ctx, data, scopes);
  vm.runInContext('openSystemTiles.add("team:studio"); openSystemTiles.add("quiet:studio")', ctx);
  const html = closed + fleetHtml(ctx, data, scopes);
  assert.doesNotMatch(html, /<img/);
  assert.doesNotMatch(html, /href="javascript:/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.ok((html.match(/&lt;img src=x onerror=alert\(1\)&gt;/g) || []).length >= 6, "name, aria-label, priority, card subject, role label and ticket all escape");
  ctx.businessPulse = pulse;
  vm.runInContext("businessPulse = globalThis.businessPulse", ctx);
  const strip = ctx.renderQuietPulseStrip();
  assert.doesNotMatch(strip, /<img/);
});

test("D248 PWA openSystemTiles toggle ignores missing or malformed keys", () => {
  const ctx = loadPwa();
  const el = (key) => ({ dataset: { tileKey: key }, classList: { contains: () => false } });
  ctx.toggleSystemTile(el('team:"><svg onload=alert(1)>'));
  ctx.toggleSystemTile(el(""));
  ctx.toggleSystemTile(null);
  assert.equal(vm.runInContext("openSystemTiles.size", ctx), 0);
  ctx.toggleSystemTile(el("team:studio"));
  assert.equal(vm.runInContext('openSystemTiles.has("team:studio")', ctx), true);
  ctx.toggleSystemTile(el("team:studio"));
  assert.equal(vm.runInContext("openSystemTiles.size", ctx), 0);
  ctx.toggleSystemTile(el("local:disk-0"));
  assert.equal(vm.runInContext('openSystemTiles.has("local:disk-0")', ctx), true, "Machine tile keys still toggle");
  ctx.toggleSystemTile(el("quiet:studio"));
  assert.equal(vm.runInContext('openSystemTiles.has("quiet:studio")', ctx), true, "a team's N quiet fold has its own key");
});

test("D248 PWA quiet strip: calm (priority + active teams), never a hidden working team", () => {
  const ctx = loadPwa();
  vm.runInContext(`businessPulse = ${JSON.stringify(PULSE)}`, ctx);
  const html = ctx.renderQuietPulseStrip();
  const dots = (html.match(/class="quiet-dot /g) || []).length;
  assert.equal(dots, 4, "personal (quiet, non-priority) stays out of the strip");
  assert.match(html, /data-pulse-team="studio"/);
  assert.match(html, /data-pulse-team="shop"/);
  assert.doesNotMatch(html, /data-pulse-team="personal"/);
});

// ---- HS622: the Live host tile (Load as a multiple, Mem / Disk Stalled, blank when stale) -----------------

const HOST_STATES = {
  healthy: [
    { id: "memory", group: "host", label: "Memory", value: "13.1 / 32.0 GB", pct: 41, level: "ok" },
    { id: "swap", group: "host", label: "Swap", value: "4%", pct: 4, level: "ok" },
    { id: "cpu", group: "host", label: "Load", value: "0.2×", pct: 20, level: "ok" },
    { id: "disk-root", group: "host", label: "Disk /", value: "61%", pct: 61, level: "ok" },
  ],
  busy: [
    { id: "memory", group: "host", label: "Memory", value: "16.6 / 32.0 GB", pct: 52, level: "ok" },
    { id: "swap", group: "host", label: "Swap", value: "4%", pct: 4, level: "ok" },
    { id: "cpu", group: "host", label: "Load", value: "1.0×", pct: 100, level: "ok" },
    { id: "disk-root", group: "host", label: "Disk /", value: "61%", pct: 61, level: "ok" },
  ],
  stalled: [
    { id: "memory", group: "host", label: "Memory", value: "28.1 / 32.0 GB", pct: 88, level: "crit", vital: "Stalled" },
    { id: "swap", group: "host", label: "Swap", value: "100%", pct: 100, level: "crit" },
    { id: "cpu", group: "host", label: "Load", value: "2.9×", pct: 100, pace_pct: 34.3, level: "warn" },
    { id: "disk-root", group: "host", label: "Disk /", value: "61%", pct: 61, level: "ok" },
  ],
  disk: [
    { id: "memory", group: "host", label: "Memory", value: "19.8 / 32.0 GB", pct: 62, level: "ok" },
    { id: "swap", group: "host", label: "Swap", value: "4%", pct: 4, level: "ok" },
    { id: "cpu", group: "host", label: "Load", value: "2.5×", pct: 100, pace_pct: 40, level: "warn" },
    { id: "disk-root", group: "host", label: "Disk /", value: "61%", pct: 61, level: "crit", vital: "Stalled" },
  ],
  mac: [
    { id: "memory", group: "host", label: "Memory", value: "Unavailable", level: "unknown" },
    { id: "swap", group: "host", label: "Swap", value: "Unavailable", level: "unknown" },
    { id: "cpu", group: "host", label: "Load", value: "0.5×", pct: 48, level: "ok" },
    { id: "disk-root", group: "host", label: "Disk /", value: "61%", pct: 61, level: "unknown" },
  ],
};
const hostRows = (html) => [...html.matchAll(/<button class="vital ([^"]+)"[\s\S]*?vital-k">([A-Za-z]+)<\/span><span class="vital-v">([^<]+)<\/span>\s*(<span class="tile-bar"[^]*?<\/span><\/span>)?\s*<\/button>/g)]
  .map((m) => ({ cls: m[1], row: `${m[2]} ${m[3]}`, bar: m[4] || "" }));
const nowIso = (agoSec = 0) => new Date(Date.now() - agoSec * 1000).toISOString();

test("core HS622: a host word wins over its bar, Load prints its multiple, the pace tick rides along, stale blanks", () => {
  const g = (tiles) => core.machineTileGroups({ tiles });
  const st = core.liveVitals(g(HOST_STATES.stalled)).host;
  assert.deepEqual(st.map((h) => [h.label, h.value, h.pct, h.pace_pct, h.level, h.word]), [
    ["Mem", "Stalled", 88, null, "crit", true],
    ["Disk", "61%", 61, null, "ok", false],
    ["Swap", "100%", 100, null, "crit", false],
    ["Load", "2.9×", 100, 34.3, "warn", false],
  ]);
  const disk = core.liveVitals(g(HOST_STATES.disk)).host;
  assert.deepEqual(disk.map((h) => `${h.label} ${h.value}`), ["Mem 62%", "Disk Stalled", "Swap 4%", "Load 2.5×"]);
  assert.deepEqual(core.liveVitals(g(HOST_STATES.busy)).host.map((h) => h.value), ["52%", "61%", "4%", "1.0×"]);
  assert.deepEqual(core.liveVitals(g([{ id: "cpu", group: "host", label: "Load", value: "11×", pct: 100, pace_pct: 9.2 }])).host[0].value, "11×");
  const mac = core.liveVitals(g(HOST_STATES.mac)).host;
  assert.deepEqual(mac.map((h) => [h.value, h.level]), [["Unavailable", "unknown"], ["61%", "unknown"], ["Unavailable", "unknown"], ["0.5×", "ok"]]);
  const blank = core.liveVitals(g(HOST_STATES.stalled), { hostStale: true }).host;
  assert.deepEqual(blank.map((h) => [h.label, h.value, h.pct, h.pace_pct, h.level, h.word]),
    ["Mem", "Disk", "Swap", "Load"].map((l) => [l, "—", null, null, "unknown", false]));
  assert.equal(core.normalizeTile({ id: "memory", label: "Memory", vital: "Stalled\u0000 and much longer text" }).vital.length <= 12, true);
});

test("core HS622: hostReadingAge is stale past 120s, on a failed fetch, or without a timestamp; the age shows only when stale", () => {
  const now = Date.parse("2026-12-11T17:10:00Z");
  const at = (sec) => ({ collected_at: new Date(now - sec * 1000).toISOString() });
  assert.equal(core.HOST_STALE_SEC, 120);
  assert.deepEqual(core.hostReadingAge(at(65), now), { stale: false, ageSec: 65, text: "" }, "the normal worst case never flaps");
  assert.deepEqual(core.hostReadingAge(at(120), now), { stale: false, ageSec: 120, text: "" });
  assert.deepEqual(core.hostReadingAge(at(121), now), { stale: true, ageSec: 121, text: "2m old" });
  assert.deepEqual(core.hostReadingAge(at(240), now), { stale: true, ageSec: 240, text: "4m old" });
  assert.deepEqual(core.hostReadingAge(at(20), now, { failed: true }), { stale: true, ageSec: 20, text: "20s old" });
  assert.deepEqual(core.hostReadingAge(at(7300), now).text, "2h old");
  assert.deepEqual(core.hostReadingAge(at(-30), now), { stale: false, ageSec: 0, text: "" }, "a server clock ahead reads as fresh, not negative");
  assert.deepEqual(core.hostReadingAge({}, now), { stale: true, ageSec: null, text: "no reading" });
  assert.deepEqual(core.hostReadingAge({ collected_at: "garbage" }, now).stale, true);
  assert.deepEqual(core.hostReadingAge(null, now).stale, true);
});

test("PWA Live HS622: each host state paints as approved (healthy, busy, Mem Stalled, Disk Stalled, no PSI)", () => {
  const ctx = loadPwa();
  const paint = (tiles, extra = {}) => fleetHtml(ctx, { fleet: [], pulse: [], tiles, incident_watch: null, collected_at: nowIso(30), ...extra }, scopes);
  const healthy = hostRows(paint(HOST_STATES.healthy));
  assert.deepEqual(healthy.map((r) => r.row), ["Mem 41%", "Disk 61%", "Swap 4%", "Load 0.2×"]);
  assert.match(healthy[3].bar, /tile-fill" style="width:20%"/);
  assert.doesNotMatch(healthy[3].bar, /tile-pace/, "no tick below 1x");
  const busy = hostRows(paint(HOST_STATES.busy));
  assert.deepEqual(busy.map((r) => r.cls), ["is-ok", "is-ok", "is-ok", "is-ok"], "a machine doing its job raises no alarm colour");
  assert.match(busy[3].bar, /width:100%/);
  const stalledHtml = paint(HOST_STATES.stalled);
  const stalled = hostRows(stalledHtml);
  assert.deepEqual(stalled.map((r) => [r.row, r.cls]), [["Mem Stalled", "is-crit is-word"], ["Disk 61%", "is-ok"], ["Swap 100%", "is-crit"], ["Load 2.9×", "is-warn"]]);
  assert.match(stalled[0].bar, /width:88%/, "the Stalled row keeps its occupancy bar");
  assert.match(stalled[3].bar, /width:100%[\s\S]*class="tile-pace" style="left:34\.3%"/, "full bar, tick at 1x");
  assert.doesNotMatch(stalledHtml, /vitals-host-age/, "a fresh reading shows no age");
  const disk = hostRows(paint(HOST_STATES.disk));
  assert.deepEqual(disk.map((r) => [r.row, r.cls]), [["Mem 62%", "is-ok"], ["Disk Stalled", "is-crit is-word"], ["Swap 4%", "is-ok"], ["Load 2.5×", "is-warn"]]);
  const mac = hostRows(paint(HOST_STATES.mac));
  assert.deepEqual(mac.map((r) => [r.row, r.cls]), [["Mem Unavailable", "is-unknown"], ["Disk 61%", "is-unknown"], ["Swap Unavailable", "is-unknown"], ["Load 0.5×", "is-ok"]]);
  assert.ok(!mac.some((r) => r.cls.includes("is-word")), "no stall word without PSI");
  assert.ok(!mac.some((r) => r.row.startsWith("Swap 0%")), "no calm 0% swap without a reading");
});

test("PWA Live shows the triggering full stall and keeps nearly full swap amber", () => {
  const ctx = loadPwa();
  const tiles = [
    { id: "pressure", group: "host", label: "Pressure", value: "1.9%", pct: 1.9, level: "warn",
      detail: "Full stall · early", more: ["Memory PSI full avg60: 1.9% · some avg60: 2.1%",
        "Live warns early · host-pressure needs sustained stalls"] },
    { id: "swap", group: "host", label: "Swap", value: "98.9%", pct: 98.9, level: "warn", detail: "mild stall" },
  ];
  vm.runInContext('openSystemTiles.add("band:host"); openSystemTiles.add("local:pressure")', ctx);
  const html = fleetHtml(ctx, { tiles, collected_at: nowIso() }, scopes);
  assert.deepEqual(hostRows(html).map(r => [r.row, r.cls]), [["Swap 99%", "is-warn"]]);
  assert.match(html, /tile-value">1\.9%<[\s\S]*width:1\.9%[\s\S]*Full stall · early/);
  assert.match(html, /full avg60: 1\.9% · some avg60: 2\.1%[\s\S]*host-pressure/);
  assert.match(html, /tile-value">98\.9%<[\s\S]*mild stall/);
});

test("PWA Live HS622: a stale or failed reading blanks the host rows, names its age, and blanks expanded Host tiles", () => {
  const ctx = loadPwa();
  const data = { fleet: [], pulse: [], tiles: HOST_STATES.stalled, incident_watch: null, collected_at: nowIso(240) };
  let html = fleetHtml(ctx, data, scopes);
  assert.deepEqual(hostRows(html).map((r) => [r.row, r.cls, r.bar]), ["Mem", "Disk", "Swap", "Load"].map((l) => [`${l} —`, "is-unknown", ""]));
  assert.match(html, /<span class="vitals-host-end"><span class="vitals-host-age">4m old<\/span><span class="vitals-host-chev"/);
  assert.match(html, /aria-label="Host: no fresh reading, 4m old\. Show host"/);
  assert.doesNotMatch(html, /Stalled|2\.9×|100%/, "no old numbers on show");
  vm.runInContext('openSystemTiles.add("band:host")', ctx);
  html = fleetHtml(ctx, data, scopes);
  const card = html.slice(html.indexOf('id="sysVitalsCard"'));
  assert.doesNotMatch(card.slice(0, card.indexOf("</section>")), /28\.1|tile-fill|is-crit/, "expanded Host tiles keep no old numbers either");
  // A fetch that fails right after a fresh answer blanks too; the next answer restores the rows.
  vm.runInContext("openSystemTiles.delete('band:host'); systemFetchFailed = true", ctx);
  html = fleetHtml(ctx, { ...data, collected_at: nowIso(30) }, scopes);
  assert.match(html, /vitals-host-age">30s old</);
  assert.ok(hostRows(html).every((r) => r.row.endsWith("—")));
  vm.runInContext("systemFetchFailed = false", ctx);
  html = fleetHtml(ctx, { ...data, collected_at: nowIso(30) }, scopes);
  assert.deepEqual(hostRows(html).map((r) => r.row), ["Mem Stalled", "Disk 61%", "Swap 100%", "Load 2.9×"]);
});

test("PWA HS622: a failed or answered background poll repaints the open Live band in place", async () => {
  const ctx = loadPwa();
  const band = { outerHTML: "" };
  const page = { classList: { contains: (c) => c === "open" } };
  ctx.document.getElementById = (id) => ({ sysVitalsBand: band, sysPage: page }[id] || null);
  ctx.updateDoors = () => {};
  vm.runInContext("systemSegment = 'machine'", ctx);
  ctx.lastSystemData = undefined;
  vm.runInContext(`lastSystemData = { fleet: [], pulse: [], incident_watch: null, collected_at: new Date().toISOString(), tiles: ${JSON.stringify(HOST_STATES.busy)} }`, ctx);
  ctx.fetch = async () => { throw new Error("offline"); };
  assert.equal(await ctx.refreshSystemDot(), null);
  assert.equal(vm.runInContext("systemFetchFailed", ctx), true);
  assert.match(band.outerHTML, /vitals-host-age">0s old<[\s\S]*vital-v">—</);
  ctx.fetch = async () => ({ ok: false, status: 503 });
  await ctx.refreshSystemDot();
  assert.equal(vm.runInContext("systemFetchFailed", ctx), true, "an HTTP error is a failed reading too");
  ctx.fetch = async () => ({ ok: true, json: async () => ({ fleet: [], pulse: [], incident_watch: null, collected_at: new Date().toISOString(), tiles: HOST_STATES.stalled }) });
  await ctx.refreshSystemDot();
  assert.equal(vm.runInContext("systemFetchFailed", ctx), false);
  assert.match(band.outerHTML, /vital-v">Stalled</);
  assert.doesNotMatch(band.outerHTML, /vitals-host-age/);
});

test("PWA HS622 security recheck: a held poll that never answers still blanks the band once the reading passes 120s", async () => {
  const ctx = loadPwa();
  const band = { outerHTML: "", dataset: { hostAge: "" }, contains: () => false };
  const page = { classList: { contains: (c) => c === "open" } };
  ctx.document.getElementById = (id) => ({ sysVitalsBand: band, sysPage: page }[id] || null);
  ctx.updateDoors = () => {};
  const intervals = [];
  ctx.setInterval = (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; };
  ctx.clearInterval = (id) => { intervals[id - 1].cleared = true; };
  const t0 = Date.parse("2026-12-11T17:00:00Z");
  vm.runInContext(`systemSegment = "machine"; Date.now = () => ${t0};
    lastSystemData = { fleet: [], pulse: [], incident_watch: null, collected_at: new Date(${t0}).toISOString(), tiles: ${JSON.stringify(HOST_STATES.stalled)} };`, ctx);
  // The background poll is held: it never resolves, so neither repaint branch of refreshSystemDot ever runs.
  ctx.fetch = () => new Promise(() => {});
  void ctx.refreshSystemDot();
  vm.runInContext("_startHostAgeTicker(); _startHostAgeTicker()", ctx);
  assert.equal(intervals.length, 1, "one ticker, started once");
  assert.equal(intervals[0].ms, 10000);
  vm.runInContext(`Date.now = () => ${t0 + 60e3}`, ctx);
  assert.equal(intervals[0].fn(), false, "fresh at 60s: nothing repaints");
  assert.equal(band.outerHTML, "");
  vm.runInContext(`Date.now = () => ${t0 + 121e3}`, ctx);
  assert.equal(intervals[0].fn(), true, "past 120s the clock alone blanks the band");
  assert.match(band.outerHTML, /data-host-age="2m old"[\s\S]*vitals-host-age">2m old<[\s\S]*vital-v">—</);
  assert.doesNotMatch(band.outerHTML, /Stalled|2\.9×/);
  band.dataset.hostAge = "2m old";
  vm.runInContext(`Date.now = () => ${t0 + 130e3}`, ctx);
  assert.equal(intervals[0].fn(), false, "same age shown: no repaint churn");
  vm.runInContext(`Date.now = () => ${t0 + 240e3}`, ctx);
  assert.equal(intervals[0].fn(), true, "the shown age keeps counting while the poll stays held");
  assert.match(band.outerHTML, /vitals-host-age">4m old</);
  page.classList.contains = () => false;
  assert.equal(intervals[0].fn(), false);
  assert.equal(intervals[0].cleared, true, "a closed sheet stops the ticker");
});
