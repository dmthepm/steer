// Home has ONE System pill (`● 1 alert` > `■ 3 working` > `■ 2 later` > `■ System`) that opens the tab it names;
// the System sheet is Activity | Live | Playbooks with a quiet ⚙ beside ↻, and Activity's Working · Later · History
// are top chips inside the tab (never a second tab bar). openActivityPage(seg) stays a thin wrapper.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const HTML = read("static/index.html");

const ALERT = { alerts: ["Disk / at 91%"], alert_levels: ["warn"], alert_scopes: ["machine"] };
const CRIT2 = { alerts: ["Blocked: Ops QA", "Push 2 uncertain"], alert_levels: ["crit", "warn"], alert_scopes: ["fleet", "machine"] };
const CARE = { routines: [{ id: "x", owner: "ops", enabled: true, status: "timeout" }] };

// ---- shared core --------------------------------------------------------------------------------

test("core: homePillState priority is alert > working > later > calm System", () => {
  const busy = { working: 3, later: 2 };
  assert.deepEqual(core.homePillState(ALERT, busy, "playbooks"),
    { label: "1 alert", level: "warn", kind: "alert", segment: "live", filter: "" }, "an alert outranks working");
  assert.deepEqual(core.homePillState(CRIT2, busy), { label: "2 alerts", level: "crit", kind: "alert", segment: "live", filter: "" });
  assert.deepEqual(core.homePillState(CARE, busy), { label: "1 alert", level: "warn", kind: "alert", segment: "playbooks", filter: "" });
  assert.deepEqual(core.homePillState({ level: "warn" }, busy), { label: "Live", level: "warn", kind: "alert", segment: "live", filter: "" },
    "a server level with no alert lines names the job");
  assert.deepEqual(core.homePillState({}, busy), { label: "3 working", level: "ok", kind: "working", segment: "activity", filter: "working" });
  assert.deepEqual(core.homePillState(null, { working: 0, later: 2 }), { label: "2 later", level: "ok", kind: "later", segment: "activity", filter: "later" });
  for (const [last, seg] of [["", "live"], ["activity", "activity"], ["system:activity:later", "activity"], ["playbooks", "playbooks"],
    ["machine", "playbooks"], ["fleet", "live"], ["bogus", "live"]]) {
    assert.deepEqual(core.homePillState({}, { working: 0, later: 0 }, last), { label: "System", level: "ok", kind: "calm", segment: seg, filter: "" }, last);
  }
  assert.equal(core.homePillState({}, { working: "x", later: -4 }).kind, "calm", "junk counts stay calm");
  assert.equal(core.homePillState({}, Object.create({ working: 9 })).kind, "calm", "prototype counts are never read");
  assert.equal(core.systemAlertCount({ ...ALERT, ...CARE }), 2);
  assert.equal(core.systemAlertCount(null), 0);
  // The shared systemPillState (Herdr's) keeps its shape.
  assert.deepEqual(core.systemPillState(ALERT), { label: "Live", level: "warn", segment: "live" });
});

// ---- markup -------------------------------------------------------------------------------------

test("Home header carries one System pill: no Activity icon, no gear", () => {
  const header = HTML.slice(HTML.indexOf('<div class="header-right">'), HTML.indexOf("</header>"));
  assert.match(header, /id="sysBtn"[^>]*onclick="openSystemFromPill\(\)"/);
  assert.match(header, /id="pushBtn"[^>]*hidden/, "the push nudge stays, hidden unless push is off or failing");
  for (const gone of ["activityBtn", "gearBtn", "activityDot"]) assert.doesNotMatch(header, new RegExp(`id="${gone}"`));
  assert.equal((header.match(/<button /g) || []).length, 2, "bell nudge + the pill, nothing else");
  assert.doesNotMatch(HTML, /id="activityPage"/, "no separate Activity overlay fighting System");
});

test("System sheet: Back · System · [⚙] [↻], Activity chips on top, one bottom tab bar, under Detail", () => {
  const sys = HTML.slice(HTML.indexOf('id="sysPage"'), HTML.indexOf('id="detailPage"'));
  assert.ok(HTML.indexOf('id="sysPage"') < HTML.indexOf('id="detailPage"'), "Detail stacks over System › Activity");
  const nav = sys.slice(sys.indexOf('class="detail-nav"'), sys.indexOf('id="activityScroll"'));
  assert.match(nav, /<div class="sys-nav-actions">\s*<button class="gear-btn" id="gearBtn"[^>]*aria-label="Settings"[^>]*aria-haspopup="dialog"[^>]*onclick="openSettingsSheet\(\)"/);
  assert.ok(nav.indexOf('id="gearBtn"') < nav.indexOf('id="sysRefreshBtn"'), "⚙ sits right beside ↻");
  assert.match(nav, /id="sysRefreshBtn"[^>]*onclick="refreshSystemManual\(\)"><span class="refresh-ico" aria-hidden="true">↻<\/span><span class="refresh-lbl">Refresh<\/span>/);
  const act = sys.slice(sys.indexOf('id="activityScroll"'), sys.indexOf('id="sysScroll"'));
  const chips = [...act.matchAll(/<button class="pb-filter act-chip" type="button" id="actSeg-(\w+)" aria-pressed="(true|false)"/g)].map((m) => `${m[1]}:${m[2]}`);
  assert.deepEqual(chips, ["working:true", "later:false", "history:false"]);
  assert.match(act, /<div class="act-chips" role="group" aria-label="Activity filter">/);
  assert.doesNotMatch(act, /role="tablist"|sys-seg/, "no tabs inside tabs");
  for (const id of ["waitingList", "actionsList", "snoozedList", "recentList", "actSegCount-working", "actSegCount-later", "actSegCount-history"]) {
    assert.match(act, new RegExp(`id="${id}"`));
  }
  assert.equal((sys.match(/class="sys-seg-bar"/g) || []).length, 1);
  // Settings opens above System: the sheet layer beats the page layer.
  const tokens = read("static/css/tokens.css");
  const z = (k) => Number(tokens.match(new RegExp(`--z-${k}: (\\d+)`))[1]);
  assert.ok(z("sheet") > z("page"));
  assert.match(read("static/css/components.css"), /\.bal-sheet-wrap \{ position: fixed; inset: 0; z-index: var\(--z-sheet\)/);
  assert.doesNotMatch(read("static/js/system.js"), /theme, app icon, push, about/);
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
  const ids = ["sysPage", "sysBtn", "sysBtnLabel", "sysScroll", "sysSegBar", "activityScroll", "detailPage", "routinePage",
    "homeActivityPill", "homeActivityText", "homeActivityDot", "waitingList", "waitingEmpty", "waitingHead", "laterEmpty",
    "actPaneLater", "actionsSection", "snoozedSection", "recentList", "sysSegCount-activity",
    ...["working", "later", "history"].flatMap((s) => [`actSeg-${s}`, `actSegCount-${s}`])];
  const els = new Map(ids.map((id) => [id, makeEl(id)]));
  els.get("sysPage").dataset.segment = "live";
  const panes = Object.fromEntries(["working", "later", "history"].map((s) => [s, makeEl(`pane-${s}`)]));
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
      querySelector: (sel) => {
        const m = sel.match(/^#activityScroll \.act-pane\[data-pane="(\w+)"\]$/);
        return m ? panes[m[1]] || null : null;
      },
      querySelectorAll: () => [],
      addEventListener() {},
      documentElement: { style: {} },
      body: { style: {} },
    },
    fetch: async (url) => { fetches.push(url); return { ok: true, status: 200, json: async () => system || {} }; },
  };
  vm.createContext(ctx);
  for (const f of ["static/js/state.js", "static/js/ui_helpers.js", "static/js/system.js", "static/js/activity.js"]) {
    vm.runInContext(read(f), ctx, { filename: path.basename(f) });
  }
  Object.assign(ctx, { triggerHaptic() {}, hideLiveBanner() {}, toast() {}, catchupButtonHtml: () => "", groupWaitingByOwnerPwa: () => [], chipWorkspaces: () => [] });
  const run = (code) => vm.runInContext(code, ctx);
  return { ctx, els, panes, local, fetches, run };
}

test("PWA pill: label + target follow alert > working > later > calm, and the tap opens that tab", async () => {
  const env = loadPwa({ store: { steer_system_segment_v1: "playbooks" } });
  const { ctx, els, run } = env;
  const label = () => els.get("sysBtnLabel").textContent;
  ctx.updateSystemPill({});
  assert.equal(label(), "System");
  assert.equal(els.get("sysBtn").attrs["aria-label"], "System");
  run(`waitingItems = [{ code: "A1" }, { code: "A2" }, { code: "A3" }]; parkedActionItems = [{ code: "B1" }]`);
  ctx.renderActivityChrome();
  assert.equal(label(), "3 working");
  assert.ok(els.get("sysBtn").classList.contains("is-working"));
  assert.equal(els.get("sysBtn").attrs["aria-label"], "System: 3 working, open Activity");
  assert.equal(els.get("homeActivityText").textContent, "1 later", "the Home shortcut never repeats the header");
  assert.equal(els.get("sysSegCount-activity").textContent, "3", "the Activity tab carries a tabular count");
  await ctx.openSystemFromPill();
  assert.ok(els.get("sysPage").classList.contains("open"));
  assert.equal(run("systemSegment"), "activity");
  assert.equal(run("activitySegment"), "working");
  assert.equal(els.get("sysPage").dataset.segment, "activity");
  assert.equal(els.get("activityScroll").hidden, false);
  assert.equal(els.get("sysScroll").hidden, true);
  assert.match(els.get("sysSegBar").innerHTML, /id="sysSeg-activity" aria-selected="true" onclick="setSystemSegment\('activity'\)"><span>Activity<\/span><span class="act-seg-count" id="sysSegCount-activity">3<\/span>/);
  assert.equal(env.local.get("steer_active_view_v1"), "system:activity:working");
  ctx.closeSystemPage();

  run(`waitingItems = []`);
  ctx.renderActivityChrome();
  assert.equal(label(), "1 later");
  assert.equal(els.get("homeActivityPill").hidden, true, "nothing left to say under the deck");
  await ctx.openSystemFromPill();
  assert.equal(run("activitySegment"), "later");
  assert.equal(env.local.get("steer_active_view_v1"), "system:activity:later");
  ctx.closeSystemPage();

  run(`parkedActionItems = []`);
  ctx.updateSystemPill(ALERT);
  assert.equal(label(), "1 alert");
  assert.ok(els.get("sysBtn").classList.contains("is-warn"));
  assert.equal(els.get("sysBtn").attrs["aria-label"], "System: 1 alert needs attention");
  assert.deepEqual({ ...run("systemPillTarget") }, { label: "1 alert", level: "warn", kind: "alert", segment: "live", filter: "" });

  ctx.updateSystemPill({});
  assert.equal(label(), "System");
  assert.equal(run("systemPillTarget").segment, "playbooks", "calm opens the last-used tab");
});

test("PWA openActivityPage(seg) wraps openSystemPage('activity'); chips swap panes with aria-pressed; Back closes", async () => {
  const { ctx, els, panes, local, run } = loadPwa();
  await ctx.openActivityPage("history");
  assert.equal(ctx.isActivityPageOpen(), true);
  assert.equal(run("activitySegment"), "history");
  assert.deepEqual(["working", "later", "history"].map((s) => els.get(`actSeg-${s}`).attrs["aria-pressed"]), ["false", "false", "true"]);
  assert.deepEqual(["working", "later", "history"].map((s) => panes[s].hidden), [true, true, false]);
  ctx.setActivitySegment("later");
  assert.equal(els.get("actSeg-later").attrs["aria-pressed"], "true");
  assert.equal(panes.later.hidden, false);
  assert.equal(local.get("steer_active_view_v1"), "system:activity:later", "the chip pick persists");
  ctx.setSystemSegment("playbooks");
  assert.equal(ctx.isActivityPageOpen(), false);
  assert.equal(els.get("activityScroll").hidden, true);
  assert.equal(els.get("sysScroll").hidden, false);
  ctx.setSystemSegment("activity");
  assert.equal(local.get("steer_active_view_v1"), "system:activity:later");
  // Detail stacks over Activity (Back returns there); every other tab closes for Detail.
  ctx._hideSystemPage(true, true);
  assert.ok(els.get("sysPage").classList.contains("open"));
  ctx.closeActivityPage();
  assert.equal(els.get("sysPage").classList.contains("open"), false);
  assert.equal(local.get("steer_active_view_v1"), "feed");
  await ctx.openSystemPage(false, "", "live");
  ctx._hideSystemPage(true, true);
  assert.equal(els.get("sysPage").classList.contains("open"), false);
  ctx._hideActivityPage();
});

test("PWA persisted view: activity[:filter] migrates to system:activity[:filter] and restores that tab + filter", async () => {
  const { ctx, run } = loadPwa({ store: { steer_active_view_v1: "activity:later" } });
  const v = ctx.getPersistedView();
  assert.equal(v, "system:activity:later");
  for (const [view, seg] of [["system:activity:later", "activity:later"], ["system:activity", "activity"], ["system:fleet", "live"],
    ["system:machine", "playbooks"], ["system", ""]]) {
    assert.equal(ctx.persistedSystemSegment(view), seg, view);
  }
  assert.equal(ctx.isSystemView("activity:working"), true);
  assert.equal(ctx.isSystemView("activity:bogus"), false);
  ctx.setPersistedView("activity");
  assert.equal(ctx.getPersistedView(), "system:activity");
  await ctx.openSystemPage(false, "", ctx.persistedSystemSegment(v));
  assert.equal(run("systemSegment"), "activity");
  assert.equal(run("activitySegment"), "later");
});

test("PWA smart landing: a calm last pick of Activity wins; an alerting job still lands on its tab", () => {
  const { ctx } = loadPwa({ store: { steer_system_segment_v1: "activity" } });
  assert.equal(ctx._lastSystemSegment(), "activity");
  assert.equal(ctx._landingSegment({}), "activity");
  assert.equal(ctx._landingSegment(ALERT), "live");
  assert.equal(ctx._landingSegment(CARE), "playbooks");
});

test("D422 R3-4 PWA: Activity coming back by its outer tab, or by the sheet reopening on it, refreshes History like its own chip", async () => {
  const { ctx, els, run } = loadPwa();
  const tick = () => new Promise((r) => setImmediate(r));
  const asked = [];
  let n = 4;
  let more = {};
  ctx.fetchHistoryLedger = async (q) => {
    asked.push(q.owner || "page 1");
    return q.owner ? { items: Array.from({ length: n - 1 }, (_, i) => ({ code: `O${i + 2}`, owner: "ops" })), counts: { ops: n }, more: {}, has_more: false }
      : { items: [{ code: "O1", owner: "ops" }], counts: { ops: n }, more, has_more: false, stats: { threads_today: n } };
  };
  ctx.ownerChipHtml = (owner) => String(owner);
  const tab = () => els.get("actSegCount-history").textContent;
  await ctx.openActivityPage("history");
  await tick();
  assert.deepEqual([asked.length, tab()], [1, "4"]);
  // Over to Live and back by the outer Activity tab. History is still the chip on screen, and its 4 is stale.
  n = 6;
  ctx.setSystemSegment("live");
  assert.equal(asked.length, 1, "leaving asks nothing");
  ctx.setSystemSegment("activity");
  await tick();
  assert.deepEqual([asked.length, tab()], [2, "6"], "the outer tab runs the same refresh check as the History chip");
  // Close the sheet and reopen it with no target: it lands on Activity (the last-used tab) with History still picked.
  n = 7;
  ctx.closeSystemPage();
  await ctx.openSystemPage();
  await tick();
  assert.equal(run("systemSegment"), "activity");
  assert.deepEqual([asked.length, tab()], [3, "7"], "reopening the sheet on Activity refreshes too");
  // Another chip is on screen: Activity coming back asks for no ledger.
  ctx.setActivitySegment("working");
  ctx.setSystemSegment("playbooks");
  ctx.setSystemSegment("activity");
  await tick();
  assert.equal(asked.length, 3);
  // Reopening also refreshes automatically paged rows, then completes the expanded group.
  more = { ops: { left: n - 1, before: "2026-12-09T18:00:00Z~7~0123456789abcdef" } };
  ctx.setActivitySegment("history");
  await tick();
  await ctx.fetchRecentPage("ops");
  n = 9;
  ctx.setSystemSegment("live");
  ctx.setSystemSegment("activity");
  ctx.closeSystemPage();
  await ctx.openSystemPage();
  await tick();
  assert.deepEqual(asked.slice(3), ["page 1", "ops", "page 1", "page 1", "ops"], "reopening while an older page is pending queues page 1 before any continuation");
  assert.equal(tab(), "9");
});

test("CSS: one pill (round mark only when alerting), icon-only ↻ beside ⚙ at 44px hits, chips not tabs", () => {
  const css = read("static/css/components.css");
  assert.match(css, /\.sys-btn\.is-working \{ border-color:/);
  assert.match(css, /html\[data-theme="dither"\] \.sys-btn\.is-warn \.sys-dot \{ border-radius: 50%; \}/);
  assert.match(css, /\.sys-nav-actions > button \{ position: relative; width: 32px; height: 32px;/);
  assert.match(css, /\.sys-nav-actions > button::before \{ content: ""; position: absolute; inset: -6px; \}/, "32 + 2×6 = 44px");
  assert.match(css, /\.sys-nav-actions \{[^}]*gap: 12px;/, "hit areas meet without overlapping");
  assert.match(css, /grid-template-columns: repeat\(3, 1fr\); gap: 2px;/);
  assert.match(css, /#deck:not\(:has\(> \.empty\)\) \+ \.home-activity-pill \{ display: none; \}/);
  assert.match(css, /#sysPage > \.detail-scroll\[hidden\] \{ display: none; \}/);
  assert.doesNotMatch(css, /\.act-btn|#activityPage|\.act-nav-count/);
});
