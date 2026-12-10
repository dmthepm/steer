// System › Live sees every configured team (one Teams list: active first, standby muted; calm strip).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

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

test("D248 fleetByTeam: every working team is Active (no 2-team cap), quiet teams are Standby", () => {
  const { active, inactive } = core.fleetByTeam(FLEET, PULSE, { teamOrder: ORDER, workspaces: WORKSPACES });
  assert.deepEqual(active.map((t) => t.owner).sort(), ["product", "shop", "studio"]);
  assert.deepEqual(inactive.map((t) => t.owner), ["ops", "personal"]);
  // Tone order: warn (bare shell) before ok; config order inside a tone.
  assert.deepEqual(active.map((t) => t.owner), ["shop", "product", "studio"]);
  const shop = active[0];
  assert.equal(shop.tile.tone, "warn");
  assert.equal(shop.tile.value, "1 agent");
  assert.equal(shop.tile.subvalue, "1 shell");
  assert.match(shop.tile.detail, /1 role at bare shell/);
  assert.equal(shop.letter, "H");
  assert.equal(shop.teamName, "Shop");
  const studio = active.find((t) => t.owner === "studio");
  assert.deepEqual([studio.tile.tone, studio.tile.value], ["ok", "1 agent"]);
  const personal = inactive.find((t) => t.owner === "personal");
  assert.deepEqual([personal.tile.tone, personal.tile.value, personal.tile.subvalue], ["unknown", "2 ready", "Clear"]);
  assert.ok(!/0 ready/.test(personal.tile.detail), "the Pulse queue never contradicts the ready-role count");
  assert.equal(personal.tile.detail, "", "standby team with only card churn omits redundant detail line");
  assert.doesNotMatch(personal.tile.detail, /\bnew\b|\bdone\b|No updates reported/i);
});

test("D248 fleetByTeam: active Pulse state or a dead orchestrator alone makes a team Active", () => {
  const waiting = core.fleetByTeam([role("shop", "shop-orchestrator", "idle", { role_kind: "orchestrator" })],
    [{ owner: "shop", state: "waiting_on_you", blocking_code: "S12" }], { workspaces: WORKSPACES });
  assert.equal(waiting.active.length, 1);
  assert.deepEqual([waiting.active[0].tile.tone, waiting.active[0].tile.value, waiting.active[0].tile.subvalue], ["warn", "Waiting", "S12"]);

  const down = core.fleetByTeam([role("studio", "studio-orchestrator", "offline", { role_kind: "orchestrator" })], [], {});
  assert.equal(down.active.length, 1);
  assert.deepEqual([down.active[0].tile.tone, down.active[0].tile.value, down.active[0].tile.subvalue], ["crit", "Down", "offline"]);

  const incident = core.fleetByTeam([], [{ owner: "personal", state: "quiet", incident: { p0: 0, p1: 2 } }], {});
  assert.equal(incident.active.length, 1);
  assert.deepEqual([incident.active[0].tile.tone, incident.active[0].tile.value], ["warn", "Watch"]);

  const unverified = core.fleetByTeam([role("shop", "shop-orchestrator", "unknown", { role_kind: "orchestrator" })], [{ owner: "shop", state: "quiet" }], {});
  assert.equal(unverified.inactive.length, 1, "an unverified orchestrator is not live work");
  assert.equal(unverified.inactive[0].tile.value, "Unverified");
});

test("D248 fleetByTeam: labels resolve row -> workspace -> role -> humanized; letters are validated", () => {
  const out = core.fleetByTeam(
    [role("night-shift", "night-shift-orchestrator", "working", { role_kind: "orchestrator" })],
    [{ owner: "studio", state: "quiet" }, { owner: "__proto__", state: "moving" }, { owner: "<img src=x>", state: "moving" }],
    { workspaces: [...WORKSPACES, { id: "evil", label: "Evil", letter: "<b>" }] },
  );
  const all = [...out.active, ...out.inactive];
  assert.deepEqual(all.map((t) => t.owner).sort(), ["night-shift", "studio"]);
  assert.equal(all.find((t) => t.owner === "night-shift").teamName, "Night Shift");
  assert.equal(all.find((t) => t.owner === "night-shift").letter, "N");
  assert.equal(all.find((t) => t.owner === "studio").teamName, "Studio");
  assert.equal(core.teamLetter("evil", [{ id: "evil", letter: "<b>" }]), "E");
  assert.equal(core.teamLetter("_x", []), "?");
});

test("D248 fleetStripParts: team count equals Active + Standby tiles (fleet ∪ pulse owners)", () => {
  const data = { fleet: FLEET, pulse: [...PULSE, { owner: "garden", state: "quiet" }] };
  const p = core.fleetStripParts(data);
  const { active, inactive } = core.fleetByTeam(data.fleet, data.pulse, { teamOrder: ORDER, workspaces: WORKSPACES });
  assert.equal(p.teams, active.length + inactive.length);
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
    catchupButtonHtml: (owner) => `<button class="btn-catchup" data-owner="${owner}">Catch me up</button>`,
    triggerHaptic() {},
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/ui_helpers.js"), "utf8"), ctx, { filename: "ui_helpers.js" });
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/deck.js"), "utf8"), ctx, { filename: "deck.js" });
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/system.js"), "utf8"), ctx, { filename: "system.js" });
  return ctx;
}

const scopes = { fleet: [], machine: [], levelFleet: "ok", levelMachine: "ok", level: "ok", levelLive: "ok", levelPlaybooks: "ok" };

test("PWA Live: ONE Teams list (active first with Catch me up, standby muted beneath), no Live Roles card", () => {
  const ctx = loadPwa();
  const html = ctx.renderLiveSegment({ fleet: FLEET, pulse: PULSE, incident_watch: null }, scopes);
  assert.match(html, /id="sysTeams"[\s\S]*<span>Teams · 3 active<\/span>/);
  assert.equal((html.match(/class="team-list"/g) || []).length, 1, "one list, not Active + Standby sections");
  const order = [...html.matchAll(/id="sys-team-([a-z]+)"/g)].map((m) => m[1]);
  assert.deepEqual(order, ["shop", "product", "studio", "ops", "personal"], "active (crit → warn → ok) first, standby after");
  for (const own of ["product", "studio", "shop"]) assert.match(html, new RegExp(`data-catchup-owner="${own}"`));
  for (const own of ["ops", "personal"]) {
    const row = html.slice(html.indexOf(`id="sys-team-${own}"`));
    assert.match(row.slice(0, row.indexOf("</div>\n  </div>")), /class="team-row-state">standby</);
    assert.doesNotMatch(html, new RegExp(`data-catchup-owner="${own}"`), "standby rows stay calm");
  }
  assert.match(html, /class="team-row is-ok" id="sys-team-product"[\s\S]*?team-row-sub">2 agents · 2 roles</);
  assert.match(html, /class="team-row is-unknown is-standby" id="sys-team-personal"/);
  assert.doesNotMatch(html, /\d+ working/, "status primitives: live panes read N agents");
  assert.doesNotMatch(html, /sysLiveRoles|sysActiveTeams|sysStandbyTeams|team-tile|sys-host-strip/);
  assert.doesNotMatch(html, /sysNeedsYou/, "Needs you renders only while something alerts");
  assert.doesNotMatch(html, /routine-|preset-/, "routines and Steer presets live on Playbooks, never on Live");
});

test("PWA Live: tap-to-expand team row reveals roles and idle drawer; Catch me up stays a sibling of the face", () => {
  const ctx = loadPwa();
  const data = { fleet: FLEET, pulse: PULSE, incident_watch: null };
  let html = ctx.renderLiveSegment(data, scopes);
  assert.match(html, /<button class="team-row-face" type="button" data-tile-key="team:studio" aria-expanded="false"/);
  vm.runInContext('openSystemTiles.add("team:studio")', ctx);
  html = ctx.renderLiveSegment(data, scopes);
  assert.match(html, /class="team-row is-ok is-open" id="sys-team-studio"/);
  assert.match(html, /data-tile-key="team:studio" aria-expanded="true" aria-controls="sys-team-body-studio"/);
  const row = html.slice(html.indexOf('id="sys-team-studio"'), html.indexOf('id="sys-team-ops"'));
  const face = row.slice(row.indexOf("<button class=\"team-row-face\""), row.indexOf("</button>") + 9);
  assert.doesNotMatch(face, /btn-catchup/, "no button nested inside the face");
  assert.match(row, /<\/button>\s*<span class="sys-team-catchup" data-catchup-owner="studio">/);
  const body = row.slice(row.indexOf('id="sys-team-body-studio"'));
  assert.match(body, /studio-editor/);
  assert.match(body, /1 idle \/ ready/);
});

test("PWA Live: Needs you appears only while alerting and carries fleet + machine alerts", () => {
  const ctx = loadPwa();
  const alerting = { fleet: [{ text: "Blocked: Ops QA", level: "warn" }], machine: [{ text: "Disk / at 91%", level: "warn" }], levelFleet: "warn", levelMachine: "warn", level: "warn", levelLive: "warn", levelPlaybooks: "ok" };
  const html = ctx.renderLiveSegment({ fleet: FLEET, pulse: PULSE, incident_watch: null, alerts: ["Blocked: Ops QA", "Disk / at 91%"] }, alerting);
  assert.match(html, /id="sysNeedsYou"[\s\S]*NEEDS YOU · 2/);
  assert.match(html, /Blocked: Ops QA[\s\S]*Disk \/ at 91%/);
  assert.ok(html.indexOf("sysNeedsYou") < html.indexOf("sysTeams"), "Needs you sits above Teams");
});

test("PWA Live: vitals band (quota + Mem / Disk / Swap / CPU) expands full tiles; infra footer folds when calm", () => {
  const ctx = loadPwa();
  const tiles = [
    { id: "pool-primary", group: "capacity", label: "Primary Pool", value: "71%", pct: 71, pace_pct: 60, level: "ok", detail: "2d left" },
    { id: "memory", group: "host", label: "Memory", value: "13 / 32 GB", pct: 42, level: "ok" },
    { id: "pressure", group: "host", label: "Pressure", value: "0%", pct: 0, level: "ok" },
    { id: "swap", group: "host", label: "Swap", value: "Cold", pct: 3, level: "ok" },
    { id: "cpu", group: "host", label: "CPU", value: "Calm", pct: 12, level: "ok" },
    { id: "disk-root", group: "host", label: "Disk /", value: "58%", pct: 58, level: "warn" },
    { id: "incident-watch", group: "watchers", label: "Incident Watch", value: "OK", level: "ok" },
    { id: "push", group: "service", label: "Push", value: "OK", level: "ok" },
  ];
  const data = { fleet: [], pulse: [], tiles, incident_watch: null };
  let html = ctx.renderLiveSegment(data, scopes);
  assert.match(html, /<section class="vitals-band" id="sysVitalsBand"/);
  assert.match(html, /data-tile-key="band:capacity" aria-expanded="false"[\s\S]*vitals-big">71%<[\s\S]*class="tile-pace" style="left:60\.0%"[\s\S]*vitals-sub">Primary Pool · 2d left</);
  const vitals = [...html.matchAll(/vital-k">([A-Za-z]+)<\/span><span class="vital-v">([0-9%]+)</g)].map((m) => `${m[1]} ${m[2]}`);
  assert.deepEqual(vitals, ["Mem 42%", "Disk 58%", "Swap 3%", "CPU 12%"]);
  // Each host vital is its own button that raises the contextual composer for that tile (kind / id via data-*).
  assert.match(html, /<button class="vital is-warn" type="button" data-ctx-kind="tile" data-ctx-id="disk-root" data-ctx-level="warn"[\s\S]*?aria-label="Ask System about Disk 58%">\s*<span class="vital-k">Disk/);
  assert.match(html, /<button class="vitals-host-face" type="button" data-tile-key="band:host" aria-expanded="false"/, "the host head still expands its tiles");
  assert.doesNotMatch(html, /<button class="vitals-col vitals-host"/, "no button nested in a button");
  assert.doesNotMatch(html, /sysPoolsCard|sysVitalsCard|Pressure/, "full tiles stay folded until a column is tapped");
  assert.match(html, /<section class="infra-foot is-ok" id="sysInfra"[\s\S]*infra-text">Watchers · service ok</);
  assert.match(html, /data-tile-key="band:infra" aria-expanded="false"/);
  vm.runInContext('openSystemTiles.add("band:host"); openSystemTiles.add("band:capacity")', ctx);
  html = ctx.renderLiveSegment(data, scopes);
  assert.match(html, /<section class="tile-group" id="sysPoolsCard" data-tile-group="capacity">/);
  assert.match(html, /<section class="tile-group" id="sysVitalsCard" data-tile-group="host">[\s\S]*Pressure/);
  // A loud infra tile opens the footer by itself and names itself; folding it uses its own key.
  const loud = { ...data, tiles: [...tiles.slice(0, 6), { id: "push", group: "service", label: "Push", value: "2 uncertain", detail: "2 uncertain", level: "warn" }] };
  html = ctx.renderLiveSegment(loud, scopes);
  assert.match(html, /class="infra-foot is-warn is-open"[\s\S]*data-tile-key="band:infra-fold" aria-expanded="true"[\s\S]*infra-text">Push 2 uncertain</);
  assert.match(html, /id="sysInfraBody"/);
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
  let html = ctx.renderLiveSegment(data, scopes);
  // Collapsed band: single combined 52% bar in warn tone (Codex 81% never hidden) + peak & stale subline.
  assert.match(html, /vitals-quota is-warn"[^>]*data-tile-key="band:capacity" aria-expanded="false"[\s\S]*vitals-big">51\.6%<[\s\S]*width:51\.6%[\s\S]*class="tile-pace" style="left:60\.0%"[\s\S]*vitals-sub">3 pools · Codex 81% · 1 stale</);
  assert.doesNotMatch(html, /sysPoolsCard/, "individual pools stay folded until Quota is tapped");
  // Tap Quota -> expands full Capacity section with all 4 independent pools.
  vm.runInContext('openSystemTiles.add("band:capacity")', ctx);
  html = ctx.renderLiveSegment(data, scopes);
  assert.match(html, /<section class="tile-group" id="sysPoolsCard" data-tile-group="capacity">[\s\S]*sys-sec-count">4</);
  for (const label of ["Claude · Primary", "Codex", "AGY", "Jev"]) {
    assert.ok(html.includes(label), `expanded Capacity lists ${label}`);
  }
  // All-stale pools fail closed to unknown / Stale with no meter bar.
  vm.runInContext('openSystemTiles.clear()', ctx);
  const staleHtml = ctx.renderLiveSegment({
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
  let spendHtml = ctx.renderLiveSegment({ fleet: [], pulse: [], tiles: spendTiles, incident_watch: null }, scopes);
  assert.match(spendHtml, /vitals-big">50%<[\s\S]*vitals-sub">2 pools · Claude · Primary 60%</);
  vm.runInContext('openSystemTiles.add("band:capacity")', ctx);
  spendHtml = ctx.renderLiveSegment({ fleet: [], pulse: [], tiles: spendTiles, incident_watch: null }, scopes);
  assert.match(spendHtml, /id="sysPoolsCard"[\s\S]*sys-sec-count">3<[\s\S]*Monthly API/);
});

test("PWA Live: labels, letters and role names are escaped (no XSS)", () => {
  const evil = "<img src=x onerror=alert(1)>";
  const ctx = loadPwa({ workspaces: [{ id: "studio", label: evil, letter: "S" }] });
  const fleet = [role("studio", "studio-orchestrator", "working", { role_kind: "orchestrator", display_label: evil, team_label: evil,
    ticket_meta: { ticket: evil, ticket_url: "javascript:alert(1)", pr: evil, pr_url: "javascript:alert(1)" } })];
  const pulse = [{ owner: "studio", state: "waiting_on_you", team_label: evil, outcome_line: evil, blocking_code: "S1" }];
  vm.runInContext('openSystemTiles.add("team:studio")', ctx);
  const html = ctx.renderLiveSegment({ fleet, pulse, incident_watch: null, tiles: [{ id: "pool-x", group: "capacity", label: evil, pct: 5, detail: evil }] }, scopes);
  assert.doesNotMatch(html, /<img/);
  assert.doesNotMatch(html, /href="javascript:/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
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
