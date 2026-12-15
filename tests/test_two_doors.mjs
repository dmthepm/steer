// HS818 Option B: Home is the deck plus two header doors whose labels never change.
//   You   (a count only while Later is not empty) → Later on top, then History › and Settings ›
//   Fleet (an alert dot)                         → one tab row, Agents | Machine, always opening on Agents
// Every older view name (activity, live, playbooks, settings, system, ...) lands on one of the two doors.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const bus = await import(path.join(ROOT, "shared/steer_bus.js"));
const HTML = read("static/index.html");

const ALERT = { alerts: ["Disk / at 91%"], alert_levels: ["warn"], alert_scopes: ["machine"] };
const CRIT2 = { alerts: ["Blocked: Ops QA", "Push 2 uncertain"], alert_levels: ["crit", "warn"], alert_scopes: ["fleet", "machine"] };
const CARE = { routines: [{ id: "x", owner: "ops", enabled: true, status: "timeout" }] };

// ---- shared core --------------------------------------------------------------------------------

test("core: every view name lands on one door (Fleet: agents | machine, You: later | history | settings)", () => {
  const cases = [
    ["activity", "fleet", "agents"], ["activity:working", "fleet", "agents"], ["system:activity", "fleet", "agents"],
    ["system", "fleet", "agents"], ["fleet", "fleet", "agents"], ["agents", "fleet", "agents"], ["teams", "fleet", "agents"],
    ["live", "fleet", "machine"], ["system:live", "fleet", "machine"], ["playbooks", "fleet", "machine"],
    ["system:playbooks", "fleet", "machine"], ["machine", "fleet", "machine"], ["alerts", "fleet", "machine"], ["fleet:machine", "fleet", "machine"],
    ["activity:later", "you", "later"], ["system:activity:later", "you", "later"], ["activity:history", "you", "history"],
    ["you", "you", "later"], ["you:history", "you", "history"], ["you:settings", "you", "settings"], ["later", "you", "later"],
    ["history", "you", "history"], ["settings", "you", "settings"],
  ];
  for (const [view, door, tab] of cases) assert.deepEqual(core.doorForView(view), { door, tab }, view);
  for (const junk of ["", "deck", "feed", "activity:bogus", "constructor", "__proto__", null, undefined]) {
    assert.deepEqual(core.doorForView(junk), { door: "", tab: "" }, String(junk));
  }
  assert.equal(core.fleetTabFromView("live"), "machine");
  assert.equal(core.fleetTabFromView("settings"), "");
  assert.deepEqual([...core.FLEET_TABS], ["agents", "machine"]);
});

test("core: the doors' labels never change; You counts Later only, Fleet carries the louder alert level", () => {
  for (const data of [null, {}, ALERT, CRIT2, CARE]) assert.equal(core.fleetDoorState(data).label, "Fleet");
  assert.deepEqual(core.fleetDoorState({}), { label: "Fleet", level: "ok", alerts: 0, aria: "Fleet: agents and machine" });
  assert.deepEqual(core.fleetDoorState(ALERT), { label: "Fleet", level: "warn", alerts: 1, aria: "Fleet: 1 alert needs a look" });
  assert.deepEqual(core.fleetDoorState(CRIT2), { label: "Fleet", level: "crit", alerts: 2, aria: "Fleet: 2 alerts urgent" });
  assert.equal(core.fleetDoorState(CARE).level, "warn", "a routine needing care lights Fleet too");
  assert.deepEqual(core.youDoorState({ later: 0, working: 9, history: 40 }), { label: "You", count: 0, aria: "You: later, history and settings" });
  assert.deepEqual(core.youDoorState({ later: 3 }), { label: "You", count: 3, aria: "You: 3 saved for later" });
  assert.equal(core.youDoorState({ later: -2 }).count, 0);
  assert.equal(core.youDoorState(Object.create({ later: 4 })).count, 0, "prototype counts are never read");
});

test("core: the Agents alert line names the count and the loudest alert; calm reads nothing", () => {
  assert.equal(core.fleetAlertLine({}), null);
  assert.equal(core.fleetAlertLine(null), null);
  assert.deepEqual(core.fleetAlertLine(ALERT), { level: "warn", count: 1, text: "1 alert · Disk / at 91%" });
  assert.deepEqual(core.fleetAlertLine(CRIT2), { level: "crit", count: 2, text: "2 alerts · Blocked: Ops QA" });
});

test("core: agentsCards merges each workspace's in-flight rows into its team card; paused waits come apart", () => {
  const now = Date.parse("2026-12-15T12:00:00Z");
  const teams = [{ owner: "ops" }, { owner: "product" }];
  const waiting = [
    { code: "W1", owner: "product", waiting_since: "2026-12-15T11:00:00Z" },
    { code: "W2", owner: "ops", waiting_since: "2026-12-15T11:30:00Z" },
    { code: "W3", owner: "personal", waiting_since: "2026-12-15T11:40:00Z" },
    { code: "W4", owner: "ops", waiting_since: "2026-12-15T10:00:00Z", waiting_until: "2026-12-15T15:00:00Z" },
  ];
  const { cards, waits } = core.agentsCards(teams, waiting, { nowMs: now });
  assert.deepEqual(cards.map((c) => [c.owner, c.team ? "team" : "none", c.working.map((w) => w.code)]),
    [["personal", "none", ["W3"]], ["ops", "team", ["W2"]], ["product", "team", ["W1"]]]);
  assert.deepEqual(waits.map((w) => w.code), ["W4"]);
  assert.deepEqual(core.agentsCards(null, null), { cards: [], waits: [] });
});

// ---- markup -------------------------------------------------------------------------------------

test("Home header: bell nudge + two fixed doors (You, Fleet); no chameleon pill, no gear", () => {
  const header = HTML.slice(HTML.indexOf('<div class="header-right">'), HTML.indexOf("</header>"));
  assert.match(header, /id="youBtn"[^>]*onclick="openYouFromDoor\(\)">\s*<span class="door-label">You<\/span>\s*<span class="door-count" id="youCount" hidden><\/span>/);
  assert.match(header, /id="fleetBtn"[^>]*onclick="openFleetFromDoor\(\)">\s*<span class="door-label">Fleet<\/span>\s*<span class="door-dot" id="fleetDot" aria-hidden="true"><\/span>/);
  assert.ok(header.indexOf('id="youBtn"') < header.indexOf('id="fleetBtn"'), "You, then Fleet");
  assert.match(header, /id="pushBtn"[^>]*hidden/);
  assert.equal((header.match(/<button /g) || []).length, 3, "bell nudge + You + Fleet");
  for (const gone of ["sysBtn", "sysBtnLabel", "gearBtn", "activityBtn"]) assert.doesNotMatch(HTML, new RegExp(`id="${gone}"`));
  for (const gone of ["openSystemFromPill", "updateSystemPill", "homePillState", "systemPillState", "openActivityPage", "_landingSegment"]) {
    for (const f of ["static/js/system.js", "static/js/activity.js", "static/js/app.js", "static/js/api.js", "shared/steer_core.js"]) {
      assert.doesNotMatch(read(f), new RegExp(`\\b${gone}\\b`), `${gone} in ${f}`);
    }
  }
});

test("You page: Later (My Actions + Snoozed) on top, then History › and Settings › rows; History is a subview", () => {
  const you = HTML.slice(HTML.indexOf('id="youPage"'), HTML.indexOf('id="sysPage"'));
  assert.ok(HTML.indexOf('id="youPage"') < HTML.indexOf('id="detailPage"'), "Detail stacks over You");
  assert.match(you, /onclick="youBack\(\)"/);
  const later = you.slice(you.indexOf('id="actPaneLater"'), you.indexOf('id="actPaneHistory"'));
  for (const id of ["laterCount", "actionsList", "snoozedList", "laterEmpty", "youHistoryRow", "youSettingsRow"]) assert.match(later, new RegExp(`id="${id}"`));
  assert.ok(later.indexOf('id="actionsList"') < later.indexOf('id="snoozedList"'));
  assert.ok(later.indexOf('id="snoozedList"') < later.indexOf('id="youHistoryRow"'), "Later sits above the drill-in rows");
  assert.ok(later.indexOf('id="youHistoryRow"') < later.indexOf('id="youSettingsRow"'));
  assert.match(later, /id="youHistoryRow" onclick="openYouHistory\(\)"/);
  assert.match(later, /id="youSettingsRow" aria-haspopup="dialog" aria-expanded="false" aria-controls="settingsSheet" onclick="openSettingsSheet\(\)"/);
  const hist = you.slice(you.indexOf('id="actPaneHistory"'));
  for (const id of ["histWin-today", "histWin-week", "histWin-all", "histSearchBtn", "histSearchInput", "recentList"]) assert.match(hist, new RegExp(`id="${id}"`));
  assert.doesNotMatch(you, /act-chip|role="tablist"|sys-seg/, "no tabs on You");
  assert.doesNotMatch(HTML, /id="waitingList"|id="actPaneWorking"/, "Working rides in Fleet › Agents now");
});

test("Fleet page: Back · Fleet · ↻ (no gear), one Agents | Machine bar, under Detail", () => {
  const sys = HTML.slice(HTML.indexOf('id="sysPage"'), HTML.indexOf('id="detailPage"'));
  assert.match(sys, /<div class="nav-title"><span>Fleet<\/span><\/div>/);
  assert.match(sys, /id="sysRefreshBtn"[^>]*onclick="refreshSystemManual\(\)"/);
  assert.doesNotMatch(sys, /gear-btn|gearBtn|activityScroll/);
  assert.match(sys, /id="sysScroll" data-segment="agents"/);
  assert.equal((sys.match(/class="sys-seg-bar"/g) || []).length, 1);
});

// ---- PWA behavior -------------------------------------------------------------------------------

function makeEl(id, attrs = {}) {
  const classes = new Set(String(attrs.class || "").split(/\s+/).filter(Boolean));
  return {
    id, innerHTML: "", textContent: "", hidden: !!attrs.hidden, style: {}, dataset: { ...(attrs.dataset || {}) }, attrs: {}, scrollTop: 0,
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)), remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c), toggle: (c, on) => { if (on === undefined ? !classes.has(c) : on) classes.add(c); else classes.delete(c); },
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    querySelector: () => null,
    focus() {},
  };
}

function loadPwa({ store = {}, system = null } = {}) {
  const ids = ["sysPage", "youPage", "youBtn", "youCount", "fleetBtn", "fleetDot", "sysScroll", "sysSegBar", "activityScroll", "detailPage",
    "routinePage", "homeActivityPill", "homeActivityText", "homeActivityDot", "laterEmpty", "laterCount", "youTitle", "youHistorySub",
    "actPaneLater", "actPaneHistory", "actionsSection", "snoozedSection", "recentList", "sysSegCount-agents", "youHistoryRow"];
  const els = new Map(ids.map((id) => [id, makeEl(id)]));
  const local = new Map(Object.entries(store));
  const fetches = [];
  const ctx = {
    console, URL, JSON, Intl, Date, Math, Promise, Set, Map, setTimeout, clearTimeout,
    CSS: { escape: (s) => String(s) },
    requestAnimationFrame: (fn) => fn(),
    window: { SteerCore: core, addEventListener() {}, scrollY: 0, scrollTo() {} },
    localStorage: { getItem: (k) => local.get(k) ?? null, setItem: (k, v) => local.set(k, String(v)), removeItem: (k) => local.delete(k) },
    document: {
      getElementById: (id) => els.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
      documentElement: { style: {} },
      body: { style: {} },
    },
    fetch: async (url) => { fetches.push(url); return { ok: true, status: 200, json: async () => system || {} }; },
  };
  vm.createContext(ctx);
  for (const f of ["static/js/state.js", "static/js/ui_helpers.js", "static/js/system.js", "static/js/teams.js", "static/js/activity.js"]) {
    vm.runInContext(read(f), ctx, { filename: path.basename(f) });
  }
  Object.assign(ctx, { triggerHaptic() {}, hideLiveBanner() {}, toast() {}, chipWorkspaces: () => [], ownerChipHtml: (o) => String(o) });
  const run = (code) => vm.runInContext(code, ctx);
  return { ctx, els, local, fetches, run };
}

test("PWA doors: You shows a count only while Later is not empty; Fleet paints its level, labels fixed", () => {
  const { ctx, els, run } = loadPwa();
  ctx.renderActivityChrome();
  assert.equal(els.get("youCount").hidden, true);
  assert.equal(els.get("youBtn").attrs["aria-label"], "You: later, history and settings");
  run(`waitingItems = [{ code: "A1" }, { code: "A2" }]`);
  ctx.renderActivityChrome();
  assert.equal(els.get("youCount").hidden, true, "work in flight is Fleet's, never a You count");
  assert.equal(els.get("sysSegCount-agents").textContent, "2", "the Agents tab carries the in-flight count");
  run(`parkedActionItems = [{ code: "B1" }]; snoozedItems = [{ code: "C1" }, { code: "C2" }]`);
  ctx.renderActivityChrome();
  assert.equal(els.get("youCount").hidden, false);
  assert.equal(els.get("youCount").textContent, "3");
  assert.equal(els.get("laterCount").textContent, "3");
  assert.equal(els.get("laterEmpty").hidden, true);
  run(`parkedActionItems = Array.from({ length: 120 }, (_, i) => ({ code: "P" + i }))`);
  ctx.renderActivityChrome();
  assert.equal(els.get("youCount").textContent, "99+");
  ctx.updateDoors(ALERT);
  assert.ok(els.get("fleetBtn").classList.contains("is-warn"));
  assert.equal(els.get("fleetBtn").attrs["aria-label"], "Fleet: 1 alert needs a look");
  ctx.updateDoors(CRIT2);
  assert.ok(els.get("fleetBtn").classList.contains("is-crit"));
  assert.equal(els.get("fleetBtn").classList.contains("is-warn"), false);
  ctx.updateDoors({});
  assert.equal(els.get("fleetBtn").classList.contains("is-crit"), false);
  assert.equal(els.get("fleetBtn").attrs["aria-label"], "Fleet: agents and machine");
});

test("PWA Fleet always opens on Agents; the alert line jumps to Machine; the tab pick persists while open", async () => {
  const { ctx, els, local, run } = loadPwa({ system: ALERT });
  await ctx.openFleetFromDoor();
  assert.ok(els.get("sysPage").classList.contains("open"));
  assert.equal(run("systemSegment"), "agents");
  assert.equal(local.get("steer_active_view_v1"), "system:agents");
  assert.match(els.get("sysScroll").innerHTML, /<button class="fleet-alert is-warn" type="button" id="fleetAlertLine" onclick="openMachineAlerts\(\)"/);
  assert.match(els.get("sysScroll").innerHTML, /1 alert · Disk \/ at 91%/);
  assert.match(els.get("sysSegBar").innerHTML, /id="sysSeg-agents" aria-selected="true" data-seg="agents" onclick="setSystemSegment\(this.dataset.seg\)"/);
  assert.match(els.get("sysSegBar").innerHTML, /id="sysSeg-machine" aria-selected="false"[^>]*><span>Machine<\/span><span class="sys-seg-dot is-warn"/);
  ctx.openMachineAlerts();
  assert.equal(run("systemSegment"), "machine");
  assert.equal(local.get("steer_active_view_v1"), "system:machine");
  ctx.closeSystemPage();
  assert.equal(local.get("steer_active_view_v1"), "feed");
  await ctx.openFleetFromDoor();
  assert.equal(run("systemSegment"), "agents", "a fresh open never lands on the last tab");
  await ctx.openSystemPage(false, "", "playbooks");
  assert.equal(run("systemSegment"), "machine", "older names still land");
  ctx.closeSystemPage();
  await ctx.openSystemPage(false, "__alerts__");
  assert.equal(run("systemSegment"), "machine");
  ctx.closeSystemPage();
  ctx.updateDoors({});
  await ctx.openSystemPage(false, "ops");
  assert.equal(run("systemSegment"), "agents");
  assert.equal(run("openSystemTiles.has('team:ops')"), true, "a team link opens that team's card");
});

test("PWA You: Later is its own page; History is a subview whose Back returns to Later; doors swap pages", async () => {
  const { ctx, els, local, run } = loadPwa();
  ctx.openYouFromDoor();
  assert.ok(els.get("youPage").classList.contains("open"));
  assert.equal(run("youSection"), "later");
  assert.equal(els.get("actPaneLater").hidden, false);
  assert.equal(els.get("actPaneHistory").hidden, true);
  assert.equal(local.get("steer_active_view_v1"), "you");
  ctx.openYouHistory();
  assert.equal(run("youSection"), "history");
  assert.equal(els.get("youTitle").textContent, "History");
  assert.equal(els.get("actPaneHistory").hidden, false);
  assert.equal(local.get("steer_active_view_v1"), "you:history");
  ctx.youBack();
  assert.equal(run("youSection"), "later");
  assert.ok(els.get("youPage").classList.contains("open"), "Back from History stays on You");
  await ctx.openFleetFromDoor();
  assert.equal(els.get("youPage").classList.contains("open"), false, "one door open at a time");
  ctx.openYouFromDoor();
  assert.equal(els.get("sysPage").classList.contains("open"), false);
  ctx.youBack();
  assert.equal(els.get("youPage").classList.contains("open"), false);
  assert.equal(local.get("steer_active_view_v1"), "feed");
});

test("PWA persisted view: every older value migrates to a door, and openDoorView restores it", async () => {
  for (const [stored, want] of [["activity", "system:agents"], ["activity:working", "system:agents"], ["system:activity:later", "you"],
    ["activity:history", "you:history"], ["system", "system:agents"], ["system:live", "system:machine"], ["system:playbooks", "system:machine"],
    ["system:fleet", "system:agents"], ["system:machine", "system:machine"], ["you:history", "you:history"], ["you:settings", "you"],
    ["feed", "feed"], ["bogus", "feed"]]) {
    const { ctx } = loadPwa({ store: { steer_active_view_v1: stored } });
    assert.equal(ctx.getPersistedView(), want, stored);
  }
  const { ctx, run, els } = loadPwa({ store: { steer_active_view_v1: "system:playbooks" } });
  await ctx.openDoorView(ctx.getPersistedView());
  assert.equal(run("systemSegment"), "machine");
  ctx.openDoorView("you:history");
  assert.equal(run("youSection"), "history");
  assert.ok(els.get("youPage").classList.contains("open"));
});

// ---- Herdr Desktop bus ----------------------------------------------------------------------------

test("Desktop bus: Deck · Agents · Machine jobs, You where the gear was; every older name still navigates", () => {
  assert.deepEqual([...bus.STEER_JOBS], ["deck", "agents", "machine"]);
  for (const [view, job] of [["deck", "deck"], ["actions", "deck"], ["activity", "agents"], ["fleet", "agents"], ["system", "agents"],
    ["agents", "agents"], ["live", "machine"], ["playbooks", "machine"], ["machine", "machine"], ["settings", "you"], ["later", "you"],
    ["history", "you"], ["you", "you"], ["you:history", "you"]]) {
    assert.equal(bus.jobForView(view), job, view);
  }
  for (const v of ["activity", "live", "playbooks", "settings", "actions", "system", "agents", "machine", "you", "you:settings"]) {
    assert.ok(bus.NAV_VIEWS.has(v), v);
  }
  assert.equal(bus.youSectionForView("settings"), "settings");
  assert.equal(bus.youSectionForView("you:history"), "history");
  assert.equal(bus.youSectionForView("live"), "");
  const badge = { count: 2, working: 3, later: 4, sysLevel: "ok", levelPlaybooks: "warn" };
  const segs = bus.jobBarView(badge, { stage: "triage", job: "agents" });
  assert.deepEqual(segs.map((s) => s.id), ["terminals", "deck", "agents", "machine"]);
  assert.equal(segs.find((s) => s.id === "machine").dot, "watch", "a routine needing care lights Machine");
  assert.equal(segs.find((s) => s.id === "agents").active, true);
  assert.deepEqual(bus.youButtonView(badge, { stage: "triage", job: "you" }), { id: "you", label: "You", count: 4, countLabel: "4", active: true });
  assert.equal(bus.youButtonView({ later: 0 }, { stage: "triage", job: "deck" }).countLabel, "");
  assert.equal(bus.youButtonView(badge, { stage: "terminals", job: "you" }).active, false, "Coding Mode fills only Terminals");
  for (const p of ["herdr/steer/mods/steer/steer_bus.js", "herdr/steer/mods/steer-tabs/steer_bus.js"]) assert.equal(read(p), read("shared/steer_bus.js"), p);
  assert.equal(read("herdr/steer/mods/steer/steer_core.js"), read("shared/steer_core.js"));
});

test("CSS: fixed doors with 44px hits and focus rings; round Dither dot only when alerting; reduced motion", () => {
  const css = read("static/css/components.css");
  assert.match(css, /\.door-btn \{/);
  assert.match(css, /\.door-btn::before \{[^}]*inset:/, "a hit area beyond the 30px pill");
  assert.match(css, /\.door-btn:focus-visible \{/);
  assert.match(css, /\.door-count \{[^}]*font-variant-numeric: lining-nums tabular-nums/);
  assert.match(css, /html\[data-theme="dither"\] #fleetBtn\.is-(warn|crit)/);
  assert.match(css, /grid-template-columns: repeat\(2, 1fr\); gap: 2px;/, "Agents | Machine");
  assert.doesNotMatch(css, /\.sys-btn|\.gear-btn|\.act-chips/);
  const reduced = css.slice(css.lastIndexOf("prefers-reduced-motion: reduce"));
  assert.match(css, /prefers-reduced-motion: reduce\)[^@]*\.door-btn/);
  assert.ok(reduced.length > 0);
});

test("boot, poll and Fleet share a read, and manual refresh supersedes slow JSON and errors", async () => {
  for (const fail of [false, true]) {
    const { ctx, run } = loadPwa();
    const calls = [];
    let finish;
    const slow = new Promise((resolve, reject) => {
      finish = () => fail ? reject(new Error("late")) : resolve(ALERT);
    });
    ctx.fetch = async url => {
      calls.push(url);
      return { ok: true, json: () => url.includes("?") ? CRIT2 : slow };
    };
    const boot = ctx.refreshSystemDot();
    const door = ctx.openFleetFromDoor();
    const poll = ctx.refreshSystemDot();
    assert.deepEqual(calls, ["/api/system"]);
    await ctx.openSystemPage(true);
    assert.deepEqual(calls, ["/api/system", "/api/system?refresh=1"]);
    finish();
    await Promise.all([boot, door, poll]);
    assert.equal(run("lastSystemData"), CRIT2);
    assert.equal(run("systemFetchFailed"), false);
  }
});

test("a closed Fleet view cannot publish its delayed snapshot", async () => {
  const { ctx, run } = loadPwa({ system: ALERT });
  const opening = ctx.openFleetFromDoor();
  ctx.closeSystemPage();
  await opening;
  assert.equal(run("lastSystemData"), null);
});

test("first 503 offers Retry on both tabs and Machine recovers on retry or poll", async () => {
  for (const manual of [true, false]) {
    const { ctx, els } = loadPwa();
    const scroll = els.get("sysScroll");
    ctx.fetch = async () => ({ ok: false, status: 503 });
    await ctx.openFleetFromDoor();
    assert.match(scroll.innerHTML, /unavailable · Retry/);
    assert.doesNotMatch(scroll.innerHTML, /Loading teams/);
    ctx.setSystemSegment("machine");
    assert.match(scroll.innerHTML, /onclick="refreshSystemManual\(\)">Live telemetry unavailable · Retry/);
    assert.doesNotMatch(scroll.innerHTML, /Loading live/);
    ctx.fetch = async () => ({ ok: true, json: async () => ALERT });
    if (manual) await ctx.openSystemPage(true);
    else await ctx.refreshSystemDot();
    assert.match(scroll.innerHTML, /id="sysSegment-machine"/);
    assert.doesNotMatch(scroll.innerHTML, /Loading live|unavailable · Retry/);
  }
});
