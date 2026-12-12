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
  for (const f of ["system.js", "focus_projects.js", "focus_sheet.js"]) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js", f), "utf8"), ctx, { filename: f });
  }
  return ctx;
}

const scopes = { fleet: [], machine: [], levelFleet: "ok", levelMachine: "ok", level: "ok", levelLive: "ok", levelPlaybooks: "ok" };

test("PWA Live: ONE Teams list, one card per team (active first, standby muted beneath), no Live Roles card", () => {
  const ctx = loadPwa();
  const html = ctx.renderLiveSegment({ fleet: FLEET, pulse: PULSE, incident_watch: null }, scopes);
  assert.match(html, /id="sysTeams"[\s\S]*<span>Teams · 3 active<\/span>/);
  assert.equal((html.match(/class="team-list"/g) || []).length, 1, "one list, not Active + Standby sections");
  const order = [...html.matchAll(/id="sys-team-([a-z]+)"/g)].map((m) => m[1]);
  assert.deepEqual(order, ["shop", "product", "studio", "ops", "personal"], "active (crit → warn → ok) first, standby after");
  assert.equal((html.match(/class="team-row is-focus /g) || []).length, 5, "every team is the same card");
  assert.equal((html.match(/No priority set/g) || []).length, 5);
  assert.doesNotMatch(html, /btn-catchup|data-catchup-owner|team-row-face/, "Catch me up moved behind the tap");
  for (const own of ["ops", "personal"]) assert.match(html, new RegExp(`class="team-row is-focus is-clear is-standby" id="sys-team-${own}"`));
  // With no focus, NOW is the team's working terminals; a bare-shell role is down and is line 4.
  assert.match(html, /id="sys-team-product"[\s\S]*?<b>2<\/b> NOW/);
  assert.match(html, /class="team-row is-focus is-running is-alert" id="sys-team-shop"[\s\S]*?focus-line-k">DOWN<\/span><span class="focus-line-t">1 of 2 roles down</);
  assert.doesNotMatch(html, /\d+ working/, "status primitives: live panes read N agents");
  assert.doesNotMatch(html, /sysLiveRoles|sysActiveTeams|sysStandbyTeams|team-tile|sys-host-strip/);
  assert.doesNotMatch(html, /sysNeedsYou/, "Needs you renders only while something alerts");
  assert.doesNotMatch(html, /routine-|preset-/, "routines and Steer presets live on Playbooks, never on Live");
});

test("PWA Live: a card opens the Focus Sheet, whose ROLES list live roles and the idle drawer", () => {
  const ctx = loadPwa();
  const data = { fleet: FLEET, pulse: PULSE, incident_watch: null };
  const html = ctx.renderLiveSegment(data, scopes);
  assert.match(html, /<button class="team-focus-btn" type="button" data-focus-owner="studio" aria-label="Studio: no priority set\. 0 done, 1 now, 0 next\. now: studio-editor\. 1 for you"/);
  const roles = ctx.teamRolesHtml("studio", data);
  assert.match(roles, /<div class="fsh-sec-h">ROLES \(2\)<\/div>/);
  assert.match(roles, /studio-editor/);
  assert.match(roles, /1 idle \/ ready/);
  assert.equal(ctx.teamRolesHtml("nowhere", data), "");
});

// Security HOLD on 22315804, case 3: cards come from the configured roster as well as from reports. No Pulse or Focus
// row is injected for the silent team.
test("PWA Live: a configured team that reports nothing still gets its card, in the no-data state", () => {
  const roster = [{ id: "ops", label: "System", kind: "system" }, { id: "product", label: "Product" }];
  const ctx = loadPwa({ workspaces: roster, pulseTeams: {} });
  const cards = (html) => [...html.matchAll(/id="sys-team-([a-z]+)" data-team="[a-z]+" data-focus-state="([a-z]+)"/g)].map((m) => `${m[1]}:${m[2]}`);
  let html = ctx.renderLiveSegment({ fleet: [role("ops", "ops-orchestrator", "idle", { role_kind: "orchestrator" })], pulse: [], incident_watch: null }, scopes);
  assert.deepEqual(cards(html), ["ops:clear", "product:nodata"]);
  assert.match(html, /id="sys-team-product"[\s\S]*?focus-line-k">NO DATA<\/span><span class="focus-line-t">nothing reported yet</);
  assert.doesNotMatch(html, /sys-empty/, "a team has reported, so no setup hint");
  html = ctx.renderLiveSegment({ fleet: [], pulse: [], incident_watch: null }, scopes);
  assert.deepEqual(cards(html), ["ops:nodata", "product:nodata"], "both silent: both cards, neither reads clear");
  assert.doesNotMatch(html, /ALL CLEAR/);
  assert.match(html, /<\/section><div class="sys-empty">No agents reported yet\.<\/div>/, "the setup hint sits under the cards");
});

// Security HOLD r2 case 1: the sheet reads the card's own state, through the real renderers (no stubbed team).
test("PWA Live: card and sheet agree for silent, blocked, down, idle and working teams", () => {
  const roster = [{ id: "ops", label: "System", kind: "system" }, { id: "product", label: "Product" }, { id: "studio", label: "Studio" },
    { id: "shop", label: "Shop" }, { id: "personal", label: "Personal" }, { id: "quiet", label: "Quiet" }];
  const ctx = loadPwa({ workspaces: roster, pulseTeams: {} });
  const data = { fleet: [
    role("product", "product-qa", "blocked"), role("product", "product-docs", "idle"),
    role("studio", "studio-orchestrator", "offline", { role_kind: "orchestrator" }), role("studio", "studio-editor", "idle"),
    role("shop", "shop-catalog", "idle"), role("personal", "personal-notes", "working", { display_label: "Notes lane" }),
  ], pulse: [], incident_watch: null };
  vm.runInContext(`lastSystemData = ${JSON.stringify(data)}`, ctx);
  const card = (own) => { const html = ctx.renderLiveSegment(data, scopes); return html.slice(html.indexOf(`id="sys-team-${own}"`)).split('<div class="team-row ')[0]; };
  const meta = (own) => (ctx.renderFocusSheetHtml(own, data).match(/<div class="fsh-meta">([^<]*)</) || [])[1];
  const heading = (own) => (ctx.renderFocusSheetHtml(own, data).match(/RUNNING NOW \(([^)]*)\)/) || [])[1];
  assert.match(card("quiet"), /<b>\?<\/b> NOW/);
  assert.deepEqual([meta("quiet"), heading("quiet")], ["No data reported yet · 0 waiting on you", "?"], "silent stays unknown in the sheet");
  assert.match(card("product"), /focus-line-k">BLOCKED<\/span><span class="focus-line-t">1 of 2 roles blocked</);
  assert.equal(meta("product"), "Nothing running · Blocked: 1 of 2 roles blocked · 0 waiting on you");
  assert.match(card("studio"), /focus-line-k">DOWN</);
  assert.equal(meta("studio"), "Nothing running · Down: 1 of 2 roles down · 0 waiting on you");
  for (const own of ["product", "studio"]) assert.doesNotMatch(card(own) + ctx.renderFocusSheetHtml(own, data), /ALL CLEAR|All clear/);
  assert.match(card("shop"), /focus-line-k">ALL CLEAR</);
  assert.equal(meta("shop"), "All clear · 0 waiting on you");
  // Security HOLD r2 case 2b: a lone working role is line 4, by its running title.
  assert.match(card("personal"), /<b>1<\/b> NOW[\s\S]*focus-line-k">NOW<\/span><span class="focus-line-t">Notes lane</);
  assert.deepEqual([meta("personal"), heading("personal")], ["1 running · 0 waiting on you", "1"]);
});

// Security HOLD r3, and the sweep of every input core teamTileModel reads (active, Pulse state, incident p0 / p1 /
// breaker, orchestrator_down / orchestrator_state, blocking_code, open_cards, queue_ready, and the fleet counts working /
// shell / blocked / error / offline / unverified / tickets / ready): each one, alone and with no focus, through the real
// card and sheet. None may read ALL CLEAR except the measured-idle control, and a Pulse row with no role seen is NOW ?.
test("PWA Live: every tile-model input reaches the card and the sheet; only a measured idle team is ALL CLEAR", () => {
  const roster = [{ id: "ops", label: "System", kind: "system" }, { id: "alpha", label: "Alpha" }];
  const ctx = loadPwa({ workspaces: roster, pulseTeams: {} });
  const P = (extra) => [{ owner: "alpha", team_label: "Alpha", ...extra }];
  const R = (state, extra) => [role("alpha", "alpha-docs", state, extra)];
  const cases = [
    ["unknown standing role (_gate_unknown_role)", R("unknown"), [], "?", "UNKNOWN", /1 of 1 role unverified/, /Running: unknown/],
    ["Pulse-only down, orchestrator offline", [], P({ state: "down", orchestrator_state: "offline" }), "?", "DOWN", /orchestrator offline/, /Down: orchestrator offline/],
    ["Pulse orchestrator_down flag", [], P({ state: "quiet", orchestrator_down: true }), "?", "DOWN", /orchestrator down/, /Down: /],
    ["fleet orchestrator offline", [role("alpha", "alpha-orchestrator", "offline", { role_kind: "orchestrator" })], [], "0", "DOWN", /1 of 1 role down/, /Down: /],
    ["Pulse waiting_on_you with a card", [], P({ state: "waiting_on_you", blocking_code: "S12", blocking_subject: "Ship it?" }), "?", "WAITING", /Ship it\?/, /Waiting: Ship it\?/],
    ["Pulse waiting with no card", [], P({ state: "waiting", open_cards: 2 }), "?", "WAITING", /Waiting · 2 cards/, /Waiting: /],
    ["Pulse stalled", [], P({ state: "stalled", queue_ready: 3 }), "?", "STALLED", /3 ready/, /Stalled: /],
    ["Pulse spinning", [], P({ state: "spinning" }), "?", "SPINNING", /Spinning/, /Spinning: /],
    ["Pulse quota", [], P({ state: "quota" }), "?", "QUOTA", /Quota/i, /Quota: /i],
    ["Pulse urgent incident (p0)", [], P({ state: "quiet", incident: { p0: 1, p1: 0 } }), "?", "URGENT", /1 alert/, /Urgent: /],
    ["Pulse watch incident (p1)", [], P({ state: "quiet", incident: { p0: 0, p1: 2 } }), "?", "WATCH", /2 alerts/, /Watch: /],
    ["Pulse breaker tripped", [], P({ state: "quiet", incident: { breaker_tripped: true } }), "?", "BREAKER", /tripped/, /Breaker: /],
    ["Pulse moving, no working role", [], P({ state: "moving", active_count: 2 }), "?", "UNKNOWN", /no working role seen/, /Running: unknown/],
    ["Pulse working, no working role", [], P({ state: "working" }), "?", "UNKNOWN", /no working role seen/, /Running: unknown/],
    ["task role in the unknown state", R("unknown", { role_kind: "task" }), [], "?", "UNKNOWN", /1 of 1 role unverified/, /Running: unknown/],
    ["blocked role", R("blocked"), [], "0", "BLOCKED", /1 of 1 role blocked/, /Blocked: /],
    ["error role", R("error"), [], "0", "BLOCKED", /1 of 1 role blocked/, /Blocked: /],
    ["bare-shell role", R("shell", { app: "bash" }), [], "0", "DOWN", /1 of 1 role down/, /Down: /],
    ["idle role holding a ticket", R("idle", { ticket_meta: { ticket: "A-1" } }), [], "0", "TASKS", /1 held, none running/, /^Nothing running · /],
    ["working role", R("working", { display_label: "Docs lane" }), [], "1", "NOW", /Docs lane/, /^1 running · /],
    ["measured idle (control)", R("idle"), P({ state: "caught_up" }), "0", "ALL CLEAR", /nothing running or waiting/, /^All clear · /],
  ];
  for (const [name, fleet, pulse, now, key, text, meta] of cases) {
    const data = { fleet, pulse, incident_watch: null };
    vm.runInContext(`lastSystemData = ${JSON.stringify(data)}`, ctx);
    const html = ctx.renderLiveSegment(data, scopes);
    const card = html.slice(html.indexOf('id="sys-team-alpha"')).split('<div class="team-row ')[0];
    const sheet = ctx.renderFocusSheetHtml("alpha", data);
    assert.match(card, new RegExp(`<b>${now === "?" ? "\\?" : now}</b> NOW`), `${name}: NOW`);
    const [, k, t] = card.match(/focus-line-k">([A-Z ]+)<\/span><span class="focus-line-t">([^<]*)</) || [];
    assert.equal(k, key, `${name}: line 4 key`);
    assert.match(t, text, `${name}: line 4 text`);
    assert.match(sheet.match(/<div class="fsh-meta">([^<]*)</)[1], meta, `${name}: sheet summary`);
    if (key !== "ALL CLEAR") assert.doesNotMatch(card + sheet, /ALL CLEAR|All clear|data-focus-state="clear"/, `${name}: never clear`);
    if (now === "?") assert.match(sheet, /RUNNING NOW \(\?\)/, `${name}: the sheet keeps it unknown`);
    if (now === "1") assert.match(sheet, /RUNNING NOW \(1\)[\s\S]*Docs lane/, `${name}: the sheet lists it`);
  }
});

test("PWA Live: Needs you appears only while alerting and carries fleet + machine alerts", () => {
  const ctx = loadPwa();
  const alerting = { fleet: [{ text: "Blocked: Ops QA", level: "warn" }], machine: [{ text: "Disk / at 91%", level: "warn" }], levelFleet: "warn", levelMachine: "warn", level: "warn", levelLive: "warn", levelPlaybooks: "ok" };
  const html = ctx.renderLiveSegment({ fleet: FLEET, pulse: PULSE, incident_watch: null, alerts: ["Blocked: Ops QA", "Disk / at 91%"] }, alerting);
  assert.match(html, /id="sysNeedsYou"[\s\S]*NEEDS YOU · 2/);
  assert.match(html, /Blocked: Ops QA[\s\S]*Disk \/ at 91%/);
  assert.ok(html.indexOf("sysNeedsYou") < html.indexOf("sysTeams"), "Needs you sits above Teams");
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
  let html = ctx.renderLiveSegment(data, scopes);
  assert.match(html, /<section class="vitals-band" id="sysVitalsBand"/);
  assert.match(html, /data-tile-key="band:capacity" aria-expanded="false"[\s\S]*vitals-big">71%<[\s\S]*class="tile-pace" style="left:60\.0%"[\s\S]*vitals-sub">Primary Pool · 2d left</);
  const vitals = [...html.matchAll(/vital-k">([A-Za-z]+)<\/span><span class="vital-v">([0-9%]+)</g)].map((m) => `${m[1]} ${m[2]}`);
  assert.deepEqual(vitals, ["Mem 42%", "Disk 58%", "Swap 3%", "Load 12%"]);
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
  const data = { fleet, pulse, incident_watch: null, tiles: [{ id: "pool-x", group: "capacity", label: evil, pct: 5, detail: evil }] };
  const html = ctx.renderLiveSegment(data, scopes) + ctx.teamRolesHtml("studio", data);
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
  const paint = (tiles, extra = {}) => ctx.renderLiveSegment({ fleet: [], pulse: [], tiles, incident_watch: null, collected_at: nowIso(30), ...extra }, scopes);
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

test("PWA Live HS622: a stale or failed reading blanks the host rows, names its age, and blanks expanded Host tiles", () => {
  const ctx = loadPwa();
  const data = { fleet: [], pulse: [], tiles: HOST_STATES.stalled, incident_watch: null, collected_at: nowIso(240) };
  let html = ctx.renderLiveSegment(data, scopes);
  assert.deepEqual(hostRows(html).map((r) => [r.row, r.cls, r.bar]), ["Mem", "Disk", "Swap", "Load"].map((l) => [`${l} —`, "is-unknown", ""]));
  assert.match(html, /<span class="vitals-host-end"><span class="vitals-host-age">4m old<\/span><span class="vitals-host-chev"/);
  assert.match(html, /aria-label="Host: no fresh reading, 4m old\. Show host"/);
  assert.doesNotMatch(html, /Stalled|2\.9×|100%/, "no old numbers on show");
  vm.runInContext('openSystemTiles.add("band:host")', ctx);
  html = ctx.renderLiveSegment(data, scopes);
  const card = html.slice(html.indexOf('id="sysVitalsCard"'));
  assert.doesNotMatch(card.slice(0, card.indexOf("</section>")), /28\.1|tile-fill|is-crit/, "expanded Host tiles keep no old numbers either");
  // A fetch that fails right after a fresh answer blanks too; the next answer restores the rows.
  vm.runInContext("openSystemTiles.delete('band:host'); systemFetchFailed = true", ctx);
  html = ctx.renderLiveSegment({ ...data, collected_at: nowIso(30) }, scopes);
  assert.match(html, /vitals-host-age">30s old</);
  assert.ok(hostRows(html).every((r) => r.row.endsWith("—")));
  vm.runInContext("systemFetchFailed = false", ctx);
  html = ctx.renderLiveSegment({ ...data, collected_at: nowIso(30) }, scopes);
  assert.deepEqual(hostRows(html).map((r) => r.row), ["Mem Stalled", "Disk 61%", "Swap 100%", "Load 2.9×"]);
});

test("PWA HS622: a failed or answered background poll repaints the open Live band in place", async () => {
  const ctx = loadPwa();
  const band = { outerHTML: "" };
  const page = { classList: { contains: (c) => c === "open" } };
  ctx.document.getElementById = (id) => ({ sysVitalsBand: band, sysPage: page }[id] || null);
  ctx.updateSystemPill = () => {};
  vm.runInContext("systemSegment = 'live'", ctx);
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
  ctx.updateSystemPill = () => {};
  const intervals = [];
  ctx.setInterval = (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; };
  ctx.clearInterval = (id) => { intervals[id - 1].cleared = true; };
  const t0 = Date.parse("2026-12-11T17:00:00Z");
  vm.runInContext(`systemSegment = "live"; Date.now = () => ${t0};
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
