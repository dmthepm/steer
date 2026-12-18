// Incident Watch alerts (urgent and Watch) agree on every surface: Needs you, the Fleet dot and count, Machine's tab
// dot, Agents' alert line, and each team's badge and alert row on Fleet › Agents.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const WATCH = { business: "lab", business_label: "Lab", severity_label: "watch", short_id: "LAB-9", issue_id: "9", steer_card_code: "AL2" };
const WATCH2 = { ...WATCH, short_id: "LAB-10", issue_id: "10", steer_card_code: "AL3" };
const URGENT = { business: "shop", business_label: "Shop", severity_label: "urgent", short_id: "SHOP-1", issue_id: "1", steer_card_code: "AL1" };
const BIZ = [{ business: "lab", label: "Lab" }, { business: "shop", label: "Shop" }];
const iw = (alerts, businesses = BIZ) => ({ present: true, businesses, active_alerts: alerts });

test("core: a Watch summary is a Fleet alert, like an urgent one; watcher health stays Machine", () => {
  assert.equal(core.classifyAlertText("Lab: 1 watch alert"), "fleet");
  assert.equal(core.classifyAlertText("Lab: 3 watch alerts"), "fleet");
  assert.equal(core.classifyAlertText("Shop: 2 urgent alerts"), "fleet");
  assert.equal(core.classifyAlertText("Lab incident watch poll failed"), "machine");
  assert.equal(core.classifyAlertText("Lab incident watch: 1 uncertain send"), "machine");
  assert.equal(core.classifyAlertText("Stopwatch alerting"), "machine", "only the summary words");
});

test("core: Needs you collapses Watch summaries into the incidents they cover, exactly as urgent ones", () => {
  const covered = core.needsYouModel({ alerts: ["Lab: 2 watch alerts"], alert_levels: ["warn"], alert_scopes: ["fleet"], incident_watch: iw([WATCH, WATCH2]) });
  assert.deepEqual(covered.rows.map((r) => [r.kind, r.level, r.why]), [["incident", "warn", "Watch"], ["incident", "warn", "Watch"]], "no duplicate summary row");
  const partial = core.needsYouModel({ alerts: ["Lab: 3 watch alerts"], alert_levels: ["warn"], incident_watch: iw([WATCH]) });
  assert.deepEqual(partial.rows.map((r) => r.title), ["Lab · LAB-9", "Lab: 2 more watch alerts"]);
  const mixed = core.needsYouModel({
    alerts: ["Shop: 1 urgent alert", "Lab: 1 watch alert"], alert_levels: ["crit", "warn"],
    incident_watch: iw([URGENT, WATCH]),
  });
  assert.deepEqual(mixed.rows.map((r) => [r.title, r.level]), [["Shop · SHOP-1", "crit"], ["Lab · LAB-9", "warn"]]);
  // A Watch summary never counts urgent incidents as covering it (and the other way round).
  const crossed = core.needsYouModel({ alerts: ["Shop: 1 watch alert"], alert_levels: ["warn"], incident_watch: iw([URGENT]) });
  assert.deepEqual(crossed.rows.map((r) => r.title), ["Shop · SHOP-1", "Shop: 1 watch alert"]);
});

const PAYLOADS = {
  "server line + incident": { alerts: ["Lab: 1 watch alert"], alert_levels: ["warn"], alert_scopes: ["fleet"], incident_watch: iw([WATCH]) },
  "incident only (older server)": { alerts: [], alert_levels: [], incident_watch: iw([WATCH]) },
  "urgent incident only": { alerts: [], incident_watch: iw([URGENT]) },
  "legacy line + unrelated incident": { alerts: ["1 urgent alert"], alert_levels: ["crit"], incident_watch: iw([WATCH], []) },
  "watch incident, no businesses list": { alerts: ["Lab: 1 watch alert"], alert_levels: ["warn"], incident_watch: iw([WATCH], []) },
  "two businesses": { alerts: ["Shop: 1 urgent alert", "Memory 91%"], alert_levels: ["crit", "warn"], incident_watch: iw([URGENT, WATCH, WATCH2]) },
  "calm": { alerts: [], incident_watch: iw([]) },
  "unreadable ledger": { alerts: ["Incident watch state is unreadable"], alert_levels: ["warn"], alert_scopes: ["machine"], incident_watch: { present: true, error: "x", active_alerts: [WATCH] } },
};

test("core: the Fleet dot, count, door and alert line never disagree with Needs you", () => {
  for (const [name, data] of Object.entries(PAYLOADS)) {
    const needs = core.needsYouModel(data);
    const level = core.fleetLevel(data);
    const door = core.fleetDoorState(data);
    const line = core.fleetAlertLine(data);
    const worst = needs.rows.some((r) => r.level === "crit") ? "crit" : needs.count ? "warn" : "ok";
    assert.equal(level, worst, `${name}: the dot is Needs you's worst row`);
    assert.equal(door.level, level, name);
    assert.ok(core.systemAlertCount(data) >= needs.count, `${name}: the count covers every Needs you row`);
    assert.equal(door.alerts, needs.count ? core.systemAlertCount(data) : 0, name);
    assert.equal(Boolean(line), needs.count > 0, `${name}: the Agents line shows exactly while Needs you does`);
    if (line) assert.equal(line.level, level, name);
  }
});

test("core: an incident no alert line names still lights Fleet and names itself on the Agents line", () => {
  const watchOnly = PAYLOADS["incident only (older server)"];
  assert.equal(core.fleetLevel(watchOnly), "warn");
  assert.equal(core.systemAlertCount(watchOnly), 1);
  assert.deepEqual(core.fleetAlertLine(watchOnly), { level: "warn", count: 1, text: "1 alert · Lab · LAB-9 watch alert" });
  assert.equal(core.fleetDoorState(watchOnly).aria, "Fleet: 1 alert needs a look");
  const urgent = PAYLOADS["urgent incident only"];
  assert.equal(core.fleetLevel(urgent), "crit");
  assert.equal(core.fleetAlertLine(urgent).text, "1 alert · Shop · SHOP-1 urgent alert");
  // A server line, when present, still leads.
  assert.equal(core.fleetAlertLine(PAYLOADS["server line + incident"]).text, "1 alert · Lab: 1 watch alert");
  const s = core.scopeAlerts(watchOnly);
  assert.deepEqual([s.levelFleet, s.levelMachine, s.levelLive], ["warn", "ok", "warn"]);
});

test("core: teamIncident is the team's badge model; codes pass storedCardCode or are dropped", () => {
  assert.equal(core.teamIncident(null), null);
  assert.equal(core.teamIncident({ owner: "lab" }), null);
  assert.equal(core.teamIncident({ incident: { p0: 0, p1: 0, breaker_tripped: false } }), null);
  assert.deepEqual(core.teamIncident({ incident: { p0: 0, p1: 1, breaker_tripped: false, first_steer_code: "AL2" } }),
    { p0: 0, p1: 1, breakerTripped: false, total: 1, level: "warn", label: "1 watch alert", firstCardCode: "AL2" });
  assert.deepEqual(core.teamIncident({ incident: { p0: 1, p1: 2, breaker_tripped: true } }),
    { p0: 1, p1: 2, breakerTripped: true, total: 3, level: "crit", label: "1 urgent · 2 watch alerts · breaker tripped", firstCardCode: "" });
  const breaker = core.teamIncident({ incident: { breaker_tripped: true } });
  assert.deepEqual([breaker.total, breaker.level, breaker.label], [0, "warn", "Incident breaker tripped"]);
  assert.equal(core.teamIncident({ incident: { p1: 1, breaker_tripped: "yes" } }).breakerTripped, false, "only true trips");
  for (const bad of ["AL2<script>", "javascript:x", "AL0", "Ａ1", " AL2", "AL2 ", 42, { code: "AL2" }]) {
    assert.equal(core.teamIncident({ incident: { p1: 1, first_steer_code: bad } }).firstCardCode, "", String(bad));
  }
  assert.equal(core.teamIncident({ incident: { p1: 1, first_steer_code: "al2" } }).firstCardCode, "AL2");
  assert.equal(core.teamIncident({ incident: { p0: "many", p1: -1 } }), null, "counts must be counts");
});

test("core: fleetByTeam carries each team's incident, drops it on a stale snapshot, and keeps the status order", () => {
  const fleet = [{ name: "lab-orchestrator", owner: "lab", state: "idle" }, { name: "shop-orchestrator", owner: "shop", state: "working" }];
  const pulse = [
    { owner: "lab", state: "quiet", incident: { p0: 0, p1: 1, breaker_tripped: false, first_steer_code: "AL2" } },
    { owner: "shop", state: "moving" },
  ];
  const { teams } = core.fleetByTeam(fleet, pulse, { teamOrder: ["lab", "shop"] });
  assert.deepEqual(teams.map((t) => t.owner), ["shop", "lab"], "an alert does not reorder the five-word status sort");
  assert.equal(teams[0].incident, null);
  assert.deepEqual(teams[1].incident, { p0: 0, p1: 1, breakerTripped: false, total: 1, level: "warn", label: "1 watch alert", firstCardCode: "AL2" });
  const stale = core.fleetByTeam(fleet, pulse, { teamOrder: ["lab", "shop"], staleAgeSec: 900 }).teams;
  assert.ok(stale.every((t) => t.incident === null), "a stale snapshot claims no alert");
});

test("core: incidentWatchLine warns for a Watch-only ledger, as urgent is crit", () => {
  assert.deepEqual(core.incidentWatchLine({ present: true, businesses: [{ label: "Lab", active_p1: 2 }] }), { text: "Lab 2 watch alerts", level: "warn" });
  assert.equal(core.incidentWatchLine({ present: true, businesses: [{ label: "Shop", active_p0: 1 }] }).level, "crit");
  assert.deepEqual(core.incidentWatchLine({ present: true, businesses: [{ label: "Lab" }] }), { text: "Healthy", level: "" });
});

test("core: the Herdr copy of steer_core is byte-identical", () => {
  assert.equal(fs.readFileSync(path.join(ROOT, "herdr/steer/mods/steer/steer_core.js"), "utf8"),
    fs.readFileSync(path.join(ROOT, "shared/steer_core.js"), "utf8"));
});

// ---- PWA (static/js/system.js + teams.js) in a VM with the real shared core ------------------------------

const WORKSPACES = [{ id: "lab", label: "Lab", letter: "C", pulse: true }, { id: "shop", label: "Shop", letter: "S", pulse: true }];

function loadPwa() {
  const ctx = {
    console, CSS: { escape: (s) => String(s) },
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    document: { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] },
    WORKSPACE_LIST: WORKSPACES, pulseTeams: { lab: "Lab", shop: "Shop" }, CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/,
    parkedActionItems: [], waitingItems: [], triggerHaptic() {},
  };
  vm.createContext(ctx);
  for (const f of ["ui_helpers.js", "deck.js", "system.js", "teams.js"]) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js", f), "utf8"), ctx, { filename: f });
  }
  return ctx;
}

const team = (incident, owner = "lab") => core.fleetByTeam(
  [{ name: `${owner}-orchestrator`, owner, state: "idle" }],
  [{ owner, state: "quiet", ...(incident ? { incident } : {}) }],
  { teamOrder: [owner], workspaces: WORKSPACES },
).teams[0];
const faceOf = (html) => html.slice(html.indexOf('<button class="team-face"'), html.indexOf("</button>", html.indexOf('<button class="team-face"')) + 9);

test("PWA: a closed team row carries a calm, non-interactive badge, named in its label", () => {
  const ctx = loadPwa();
  const html = ctx.teamRowHtml(team({ p0: 0, p1: 1, breaker_tripped: false, first_steer_code: "AL2" }));
  const face = faceOf(html);
  assert.match(face, /<span class="team-incident-badge is-watch"><span class="team-incident-dot" aria-hidden="true"><\/span>1 watch alert<\/span><svg/);
  assert.match(face, /aria-label="Lab: [^"]*\. 1 watch alert"/);
  assert.equal((face.match(/<button/g) || []).length, 1, "no button inside the face");
  assert.doesNotMatch(html, /team-card is-alert/, "the row lives in the open card only");
  assert.match(faceOf(ctx.teamRowHtml(team({ p0: 2, p1: 0 }))), /team-incident-badge is-crit"[^>]*>.*2 urgent alerts</);
  assert.doesNotMatch(ctx.teamRowHtml(team(null)), /team-incident/, "no alert, no badge");
});

test("PWA: the open card leads with one alert row that opens the team's own card, or Needs you", () => {
  const ctx = loadPwa();
  vm.runInContext('openSystemTiles.add("team:lab")', ctx);
  const one = ctx.teamRowHtml(team({ p0: 0, p1: 1, first_steer_code: "AL2" }));
  const row = one.match(/<div class="team-sec team-cards">(<button class="team-card is-alert[^]*?<\/button>)/);
  assert.ok(row, "the alert row opens the cards section");
  assert.match(row[1], /^<button class="team-card is-alert is-watch" type="button" data-owner="lab" data-alert-code="AL2" aria-label="1 watch alert\. Open alert card AL2" onclick="openTeamIncident\(event, this\)">/);
  assert.match(row[1], /<span class="team-card-m">AL2<\/span><\/button>$/);
  const two = ctx.teamRowHtml(team({ p0: 1, p1: 1, first_steer_code: "AL2" }));
  assert.match(two, /<button class="team-card is-alert is-crit" type="button" data-owner="lab" data-alert-code="" aria-label="1 urgent · 1 watch alerts\. Open Needs you"/);
  assert.match(two, /<span class="team-card-m">Needs you ›<\/span>/);
  assert.equal((one.match(/team-card is-alert/g) || []).length, 1, "one row, no extra depth");
  // A team the PWA does not know never builds a card link.
  vm.runInContext('openSystemTiles.add("team:stray")', ctx);
  assert.match(ctx.teamRowHtml(team({ p1: 1, first_steer_code: "AL2" }, "stray")), /data-alert-code=""/);
});

test("PWA: badge and row escape every string they print", () => {
  const ctx = loadPwa();
  const evil = { owner: "lab", incident: { level: "warn", total: 1, label: '<img src=x onerror="x()">', firstCardCode: "" } };
  for (const html of [ctx.teamIncidentBadgeHtml(evil), ctx.teamIncidentRowHtml(evil)]) {
    assert.doesNotMatch(html, /<img/);
    assert.match(html, /&lt;img src=x onerror=&quot;x\(\)&quot;&gt;/);
  }
  assert.equal(ctx.teamIncidentBadgeHtml({ owner: "lab", incident: null }), "");
});

test("PWA: tapping the alert row opens the card within its team, else Machine › Needs you on that team", () => {
  const ctx = loadPwa();
  const calls = [];
  ctx.openTeamTileCard = (ev, code, owner) => calls.push(["card", code, owner]);
  ctx.focusSystemActiveAlerts = (match) => calls.push(["needs", match]);
  ctx.openTeamIncident({}, { dataset: { alertCode: "AL2", owner: "lab" } });
  ctx.openTeamIncident({}, { dataset: { alertCode: "", owner: "lab" } });
  assert.deepEqual(calls, [["card", "AL2", "lab"], ["needs", "lab"]]);
});

test("PWA: Machine's tab dot and Agents' alert line follow Needs you on a Watch-only payload", () => {
  const ctx = loadPwa();
  const data = PAYLOADS["incident only (older server)"];
  assert.match(ctx.systemSegmentBarHtml(data), /<span class="sys-seg-dot is-warn" aria-hidden="true"><\/span>/);
  assert.match(ctx.fleetAlertHtml(data), /id="fleetAlertLine"[^]*1 alert · Lab · LAB-9 watch alert/);
  assert.doesNotMatch(ctx.systemSegmentBarHtml(PAYLOADS.calm), /sys-seg-dot/);
  // Queue Zero's strip reads /api/state's active_alerts: one row per card, the alert's own workspace.
  ctx.setQuietAlerts([WATCH, URGENT]);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx._quietAlertRows())), [
    { code: "AL2", owner: "lab", label: "Lab · LAB-9", urgent: false },
    { code: "AL1", owner: "shop", label: "Shop · SHOP-1", urgent: true },
  ]);
});

test("PWA CSS: the badge uses the alert tokens with AA ink on an opaque fill and a 6px dot", () => {
  const css = fs.readFileSync(path.join(ROOT, "static/css/components.css"), "utf8");
  assert.match(css, /\.team-incident-badge\.is-watch \{ background: var\(--alert-watch-bg\); color: var\(--alert-watch-ink\); \}/);
  assert.match(css, /\.team-incident-badge\.is-crit \{ background: var\(--alert-urgent-bg\); color: var\(--alert-urgent-ink\); \}/);
  assert.match(css, /\.team-incident-dot \{ width: 6px; height: 6px;[^}]*background: var\(--alert-watch-bar\); \}/);
  assert.match(css, /\.is-crit > \.team-incident-dot \{ background: var\(--alert-urgent-bar\); \}/);
});
