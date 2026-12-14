// System = Activity | Live | Playbooks: shared core helpers, the PWA tab bar + saved-tab migration, Playbooks filter
// toggles and workspace groups, the on-demand Inspector (Trigger step, Run now → catch-up), and the
// finished catch-up card's `skill_ref` provenance line.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const NOW = Date.now();
const iso = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");
const WORKSPACES = [{ id: "product", label: "Product" }, { id: "ops", label: "Ops" }];
const LABELS = { product: "Product", ops: "Ops" };

const base = { mode: "routine", enabled: true, expires: null, has_preflight: false, script_name: "", on_change: false, max_minutes: null, template: "" };
const ROUTINES = [
  { ...base, id: "nightly-review", owner: "product", schedule: "0 9 * * *", timezone: "America/Los_Angeles", skill: "daily-architect-review",
    status: "scheduled", next_run_at: iso(NOW + 3600e3), last_run_at: iso(NOW - 3600e3), kind: "skill", trigger: "schedule", trigger_label: "" },
  { ...base, id: "catch-up", owner: "product", schedule: "", timezone: "America/Los_Angeles", skill: "catch-up",
    status: "on-demand", next_run_at: null, last_run_at: iso(NOW - 3 * 3600e3), kind: "skill", template: "claude-writer", max_minutes: 15,
    trigger: "on-demand", trigger_label: "Catch me up button" },
  { ...base, id: "release-notes", owner: "ops", schedule: "0 17 * * 1-5", timezone: "America/Los_Angeles", skill: "release-notes-draft",
    status: "done", next_run_at: iso(NOW + 7200e3), last_run_at: iso(NOW - 7200e3), kind: "skill", trigger: "schedule", trigger_label: "" },
  { ...base, id: "catch-up", owner: "ops", schedule: "", timezone: "UTC", skill: "catch-up", status: "on-demand", next_run_at: null,
    last_run_at: null, kind: "skill", trigger: "on-demand", trigger_label: "" },
];
const PRESETS = [
  { id: "balance-deck-curate", owner: "steer", preset: true, title: "Balance Deck Curator", enabled: true, schedule: "0 18 * * 0",
    timezone: "America/Los_Angeles", slot: "sun_1800", slot_label: "Sun 6:00 PM", cadence: "Weekly", kind: "cli_skill", status: "scheduled",
    status_line: "10 votes this week · next run proposes 1 refresh", would_skip: false, skill: "balance-deck-curate" },
];

function el(id) {
  const classes = new Set();
  return {
    id, innerHTML: "", value: "", disabled: false, isConnected: true, style: {}, attrs: {}, focused: 0, dataset: {},
    classList: { add: (...c) => c.forEach((x) => classes.add(x)), remove: (...c) => c.forEach((x) => classes.delete(x)), contains: (c) => classes.has(c), toggle() {} },
    setAttribute(k, v) { this.attrs[k] = v; },
    querySelector: () => null,
    focus() { this.focused += 1; },
    setSelectionRange() {},
  };
}

function loadPwa({ store = {} } = {}) {
  const els = new Map(["routinePage", "routineInstr", "routineSteerInput", "routineSteerSend", "sysPage", "sysBtn", "sysBtnLabel", "sysScroll", "sysSegBar", "activityScroll"].map((id) => [id, el(id)]));
  const local = new Map(Object.entries(store));
  const calls = { catchup: [], inspector: [], toasts: [], persisted: [] };
  const ctx = {
    console, URL, JSON, Intl, Date, Math, encodeURIComponent, Promise,
    CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: (k) => local.get(k) ?? null, setItem: (k, v) => local.set(k, v) },
    document: {
      getElementById: (id) => els.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    WORKSPACE_LIST: WORKSPACES, WORKSPACE_ENRICHMENT: {}, OWNER_LABELS: LABELS, pulseTeams: {},
    ownerName: (o) => LABELS[o] || o,
    parkedActionItems: [], waitingItems: [],
    triggerHaptic() {},
    toast: (msg) => calls.toasts.push(msg),
    setPersistedView: (v) => calls.persisted.push(v),
    _syncBodyOverflow() {},
    UNDO_WINDOW_SECONDS: 6, UNDO_WINDOW_MS: 6000,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ skill_status: "ok", skill_markdown: "# Catch-up", skill_description: "" }) }),
  };
  vm.createContext(ctx);
  for (const f of ["static/js/owner_chip.js", "static/js/ui_helpers.js", "static/js/deck.js", "static/js/system.js", "static/js/teams.js", "static/js/routines.js", "static/js/playbooks.js"]) {
    vm.runInContext(read(f), ctx, { filename: path.basename(f) });
  }
  // catchup.js owns the real catch-up request + cooldown state; record calls instead.
  ctx.catchupStatePwa = (owner) => ({ cooling: calls.catchup.includes(owner), label: "↻ Catch me up" });
  ctx.requestWorkspaceCatchup = async (ev, owner) => { calls.catchup.push(owner); };
  ctx.toast = (msg) => calls.toasts.push(msg);
  ctx.triggerHaptic = () => {};
  ctx.__data = { routines: ROUTINES, routine_presets: PRESETS, routine_preset_slots: [], tiles: [], fleet: [], pulse: [] };
  vm.runInContext("lastSystemData = __data", ctx);
  return { ctx, els, calls, local };
}

const flush = () => new Promise((r) => setImmediate(r));

// ---- shared core --------------------------------------------------------------------------------

test("core: System segments are live | playbooks; saved fleet / machine picks migrate", () => {
  assert.deepEqual([...core.SYSTEM_SEGMENTS], ["live", "playbooks"]);
  for (const [v, want] of [["system:fleet", "live"], ["fleet", "live"], ["system:live", "live"], ["live", "live"],
    ["system:machine", "playbooks"], ["machine", "playbooks"], ["system:playbooks", "playbooks"], ["system", ""], ["settings", ""], [null, ""]]) {
    assert.equal(core.systemSegmentFromView(v), want, String(v));
  }
  assert.equal(core.systemLandingSegment({}, "system:machine"), "playbooks", "calm: the last pick wins (migrated)");
  assert.equal(core.systemLandingSegment(null, ""), "live");
});

test("core: every server alert is Live's; a routine needing care makes Playbooks the louder job", () => {
  const disk = { alerts: ["Disk / at 91%"], alert_levels: ["warn"], alert_scopes: ["machine"] };
  assert.deepEqual(core.systemPillState(disk), { label: "Live", level: "warn", segment: "live" });
  assert.equal(core.systemLandingSegment(disk, "playbooks"), "live");
  const care = { routines: [{ id: "x", owner: "ops", enabled: true, status: "timeout" }] };
  assert.equal(core.playbooksLevel(care), "warn");
  assert.deepEqual(core.systemPillState(care), { label: "Playbooks", level: "warn", segment: "playbooks" });
  assert.equal(core.systemLandingSegment(care, "live"), "playbooks");
  assert.equal(core.playbooksLevel({ routines: [{ id: "x", owner: "ops", enabled: false, status: "timeout" }] }), "ok", "a paused routine never alerts");
  assert.deepEqual(core.systemPillState({}), { label: "System", level: "ok", segment: "" });
  const s = core.scopeAlerts({ ...disk, ...care });
  assert.equal(s.levelLive, "warn");
  assert.equal(s.levelPlaybooks, "warn");
});

test("core: playbookGroups puts on-demand first inside each workspace; filters narrow and drop empty groups", () => {
  const ids = (groups) => groups.map((g) => `${g.owner}:${g.rows.map((r) => r.id).join(",")}`);
  assert.deepEqual(ids(core.playbookGroups(ROUTINES, { teamOrder: ["product", "ops"] })),
    ["product:catch-up,nightly-review", "ops:catch-up,release-notes"]);
  assert.deepEqual(ids(core.playbookGroups(ROUTINES, { teamOrder: ["ops", "product"], filter: { onDemand: true } })),
    ["ops:catch-up", "product:catch-up"]);
  assert.deepEqual(ids(core.playbookGroups(ROUTINES, { teamOrder: ["product", "ops"], filter: { scheduled: true } })),
    ["product:nightly-review", "ops:release-notes"]);
  assert.deepEqual(ids(core.playbookGroups(ROUTINES, { teamOrder: ["product", "ops"], filter: { scheduled: true, onDemand: true } })),
    ["product:catch-up,nightly-review", "ops:catch-up,release-notes"], "both pressed = everything");
  const g = core.playbookGroups(ROUTINES, { teamOrder: ["product"] })[0];
  assert.equal(g.onDemand, 1);
  assert.equal(g.scheduled, 1);
  assert.deepEqual(core.playbookGroups([{ id: "../x", owner: "ops" }, { id: "ok", owner: "Ops!" }, null, "x"]), []);
  assert.equal(core.routineTrigger({ trigger: "catchup-button" }), "on-demand");
  assert.equal(core.routineTrigger({}), "schedule");
  assert.equal(core.playbookPresetsVisible(null), true);
  assert.equal(core.playbookPresetsVisible({ onDemand: true }), false, "presets are scheduled: On demand alone hides them");
  assert.equal(core.playbookPresetsVisible({ scheduled: true }), true);
});

test("core: liveVitals picks the primary pool + Mem / Disk / Swap / CPU; liveInfraSummary stays calm on hollow tiles", () => {
  const groups = core.machineTileGroups({ tiles: [
    { id: "pool-a", group: "capacity", label: "No pct", value: "?" },
    { id: "pool-b", group: "capacity", label: "Primary", pct: 70.6, pace_pct: 55, detail: "2d left" },
    { id: "cpu", group: "host", label: "CPU", pct: 11.6 },
    { id: "disk-data", group: "host", label: "Disk /data", pct: 10 },
    { id: "disk-root", group: "host", label: "Disk /", pct: 58 },
    { id: "memory", group: "host", label: "Memory", pct: 42.2 },
    { id: "incident-watch", group: "watchers", label: "Incident Watch", level: "ok" },
    { id: "offline-cache", group: "service", label: "Offline cache", level: "unknown", source: "pwa" },
  ] });
  const v = core.liveVitals(groups);
  assert.deepEqual({ ...v.quota, segments: undefined }, {
    id: "pool-b", label: "Primary", value: "70.6%", pct: 70.6, pace_pct: 55, level: "unknown",
    segments: undefined, sub: "Primary · 2d left", poolCount: 2, freshCount: 1, staleCount: 0,
    peak: { id: "pool-b", label: "Primary", pct: 70.6 },
  });
  assert.deepEqual(v.host.map((h) => `${h.label} ${h.value}`), ["Mem 42%", "Disk 58%", "Load 12%"], "root disk first; Swap absent stays absent");
  assert.deepEqual(core.liveVitals([]), { quota: null, host: [], capacityCount: 0, hostCount: 0 });
  const calm = core.liveInfraSummary(groups);
  assert.equal(calm.level, "ok");
  assert.equal(calm.text, "Watchers · service ok", "an empty Other boxes group is not named");
  const loud = core.liveInfraSummary(core.machineTileGroups({ tiles: [
    { id: "push", group: "service", label: "Push", level: "warn", detail: "2 uncertain" },
    { id: "deliveries", group: "service", label: "Deliveries", level: "crit", value: "3 failed" },
    { id: "attachments", group: "service", label: "Attachments", level: "warn", detail: "1 failed" },
  ] }));
  assert.equal(loud.level, "crit");
  assert.equal(loud.text, "Push 2 uncertain · Deliveries 3 failed · +1 more");
});

test("core: liveVitals Fleet Quota rollup averages fresh pools, propagates worst level, names peak, and fails closed when all stale", () => {
  // 1. Multi-pool rollup with a hot pool (88% warn) + calm pools + stale 99% pool excluded from math:
  //    fresh = [20, 88, 25.3 (multi-tank Codex effective_used_pct)] -> mean 44.43 -> 44.4%;
  //    pace = [40, 60] -> mean 50; peak = Claude · Primary 88%; level = warn (never hidden by 44% avg!).
  const mixed = core.liveVitals(core.machineTileGroups({ tiles: [
    { id: "pool-jev", group: "capacity", label: "Jev", value: "20%", pct: 20, pace_pct: 40, level: "ok" },
    { id: "pool-claude", group: "capacity", label: "Claude · Primary", value: "88%", pct: 88, pace_pct: 60, level: "warn" },
    {
      id: "pool-codex", group: "capacity", label: "Codex", value: "25.3%", pct: 76, level: "ok", subvalue: "+2 resets",
      segments: [
        { kind: "active", pct: 76, pace_pct: 62, label: "Tank 1 · 76%", sub: "24% to reset" },
        { kind: "reserve", pct: 0, label: "Reset 1", sub: "available" },
        { kind: "reserve", pct: 0, label: "Reset 2", sub: "available" },
      ],
    },
    { id: "pool-agy", group: "capacity", label: "AGY", value: "99%", pct: 99, level: "crit", stale: true, detail: "stale 30m" },
  ] }));
  assert.equal(mixed.capacityCount, 4);
  assert.deepEqual(mixed.quota, {
    id: "quota-rollup",
    label: "Fleet Quota",
    value: "44.4%",
    pct: 44.4,
    pace_pct: 50,
    level: "warn",
    segments: null,
    sub: "3 pools · Claude · Primary 88% · 1 stale",
    poolCount: 4,
    freshCount: 3,
    staleCount: 1,
    peak: { id: "pool-claude", label: "Claude · Primary", pct: 88 },
  });

  // 2. Crit propagation when a fresh pool is at crit (even with calm mean and no pace):
  const crit = core.liveVitals(core.machineTileGroups({ tiles: [
    { id: "pool-a", group: "capacity", label: "Alpha", value: "10%", pct: 10, level: "ok" },
    { id: "pool-b", group: "capacity", label: "Beta", value: "96%", pct: 96, level: "crit" },
  ] }));
  assert.equal(crit.quota.value, "53%");
  assert.equal(crit.quota.pct, 53);
  assert.equal(crit.quota.pace_pct, null);
  assert.equal(crit.quota.level, "crit");
  assert.equal(crit.quota.sub, "2 pools · Beta 96%");

  // 3. All-stale pools fail closed to unknown / Stale (no percentage bar, never stale green):
  const allStale = core.liveVitals(core.machineTileGroups({ tiles: [
    { id: "pool-a", group: "capacity", label: "Alpha", value: "40%", pct: 40, level: "ok", stale: true, detail: "stale 20m" },
    { id: "pool-b", group: "capacity", label: "Beta", value: "70%", pct: 70, level: "ok", stale: true, detail: "stale 45m" },
  ] }));
  assert.deepEqual(allStale.quota, {
    id: "quota-rollup",
    label: "Fleet Quota",
    value: "Stale",
    pct: null,
    pace_pct: null,
    level: "unknown",
    segments: null,
    sub: "2 pools · all stale",
    poolCount: 2,
    freshCount: 0,
    staleCount: 2,
    peak: null,
  });

  // 4. Single stale pool also fails closed:
  const oneStale = core.liveVitals(core.machineTileGroups({ tiles: [
    { id: "pool-a", group: "capacity", label: "Alpha", value: "40%", pct: 40, level: "ok", stale: true, detail: "stale 20m" },
  ] }));
  assert.equal(oneStale.quota.value, "Stale");
  assert.equal(oneStale.quota.pct, null);
  assert.equal(oneStale.quota.level, "unknown");
  assert.equal(oneStale.quota.sub, "Alpha · stale 20m");

  // 5. Single fresh pool keeps single-pool fallback cleanly (including multi-tank segments):
  const single = core.liveVitals(core.machineTileGroups({ tiles: [
    { id: "pool-only", group: "capacity", label: "Solo Pool", value: "38%", pct: 38, pace_pct: 50, level: "ok", detail: "resets 4h" },
  ] }));
  assert.equal(single.quota.id, "pool-only");
  assert.equal(single.quota.value, "38%");
  assert.equal(single.quota.level, "ok");
  assert.equal(single.quota.sub, "Solo Pool · resets 4h");
});

test("core: liveVitals rolls up agent_quota pools only, excludes spend_cap from headline average, and falls back when only spend_cap exists", () => {
  // normalizeTile allowlists pool_kind and ignores unknown / inherited values.
  assert.equal(core.normalizeTile({ id: "pool-a", group: "capacity", label: "A", pool_kind: "agent_quota" }).pool_kind, "agent_quota");
  assert.equal(core.normalizeTile({ id: "pool-b", group: "capacity", label: "B", pool_kind: "spend_cap" }).pool_kind, "spend_cap");
  assert.equal(core.normalizeTile({ id: "pool-c", group: "capacity", label: "C", pool_kind: "bogus" }).pool_kind, "");
  assert.equal(core.normalizeTile(Object.assign(Object.create({ pool_kind: "spend_cap" }), { id: "pool-d", group: "capacity", label: "D" })).pool_kind, "");

  // 5 coding-agent pools + 0% spend_cap pool: headline averages ONLY the 5 agent pools (zero 0% dilution),
  // while capacityCount stays 6 so expanded Capacity still lists every tile including the spend_cap.
  const fivePlusSpend = core.liveVitals(core.machineTileGroups({ tiles: [
    { id: "pool-claude-primary", group: "capacity", label: "Claude · Primary", value: "42%", pct: 42, pace_pct: 50, level: "ok", pool_kind: "agent_quota" },
    { id: "pool-claude-backup", group: "capacity", label: "Claude · Backup", value: "19%", pct: 19, pace_pct: 30, level: "ok", pool_kind: "agent_quota" },
    { id: "pool-codex", group: "capacity", label: "Codex", value: "30%", pct: 89, pace_pct: 70, level: "ok", pool_kind: "agent_quota",
      segments: [{ kind: "active", pct: 89 }, { kind: "reserve", pct: 0 }, { kind: "reserve", pct: 0 }] },
    { id: "pool-agy-gemini", group: "capacity", label: "AGY · Gemini", value: "74%", pct: 74, pace_pct: 60, level: "ok", pool_kind: "agent_quota" },
    { id: "pool-agy-third", group: "capacity", label: "AGY · Claude / GPT", value: "35%", pct: 35, pace_pct: 40, level: "ok", pool_kind: "agent_quota" },
    { id: "pool-utility", group: "capacity", label: "Utility Cap", value: "0%", pct: 0, pace_pct: 25, level: "ok", pool_kind: "spend_cap" },
  ] }));
  // Mean of [42, 19, 30, 74, 35] = 200 / 5 = 40% (would be 33% if 0% spend_cap diluted it!).
  assert.equal(fivePlusSpend.capacityCount, 6);
  assert.equal(fivePlusSpend.quota.value, "40%");
  assert.equal(fivePlusSpend.quota.pct, 40);
  assert.equal(fivePlusSpend.quota.pace_pct, 50);
  assert.equal(fivePlusSpend.quota.poolCount, 5);
  assert.equal(fivePlusSpend.quota.freshCount, 5);
  assert.equal(fivePlusSpend.quota.sub, "5 pools · AGY · Gemini 74%");

  // All agent_quota pools stale + 1 fresh spend_cap -> still fails closed to Stale (never shows 0% green!).
  const staleAgents = core.liveVitals(core.machineTileGroups({ tiles: [
    { id: "pool-a", group: "capacity", label: "Agent A", value: "50%", pct: 50, stale: true, pool_kind: "agent_quota" },
    { id: "pool-b", group: "capacity", label: "Agent B", value: "60%", pct: 60, stale: true, pool_kind: "agent_quota" },
    { id: "pool-cap", group: "capacity", label: "Utility Cap", value: "0%", pct: 0, level: "ok", pool_kind: "spend_cap" },
  ] }));
  assert.equal(staleAgents.quota.value, "Stale");
  assert.equal(staleAgents.quota.level, "unknown");
  assert.equal(staleAgents.quota.pct, null);
  assert.equal(staleAgents.quota.sub, "2 pools · all stale");

  // Deployment with ONLY spend_cap tiles and zero agent_quota pools -> falls back cleanly so Quota is never empty.
  const spendOnly = core.liveVitals(core.machineTileGroups({ tiles: [
    { id: "pool-cap-1", group: "capacity", label: "Search Cap", value: "20%", pct: 20, level: "ok", pool_kind: "spend_cap" },
    { id: "pool-cap-2", group: "capacity", label: "Audio Cap", value: "40%", pct: 40, level: "ok", pool_kind: "spend_cap" },
  ] }));
  assert.equal(spendOnly.quota.value, "30%");
  assert.equal(spendOnly.quota.sub, "2 pools · Audio Cap 40%");
  assert.equal(spendOnly.capacityCount, 2);
});

// ---- PWA tab bar, migration, header pill -------------------------------------------------------

test("PWA System tab bar reads Activity | Live | Playbooks; a saved fleet / machine tab migrates", () => {
  const { ctx, els, calls } = loadPwa({ store: { steer_system_segment_v1: "machine" } });
  assert.equal(ctx._lastSystemSegment(), "playbooks");
  ctx._rememberSystemSegment("fleet");
  assert.equal(ctx._lastSystemSegment(), "live");
  ctx.renderSystemPage(ctx.__data);
  const html = els.get("sysSegBar").innerHTML;
  const tabs = [...html.matchAll(/id="sysSeg-(\w+)"/g)].map((m) => m[1]);
  assert.deepEqual(tabs, ["activity", "live", "playbooks"]);
  assert.match(html, /id="sysSeg-activity" aria-selected="false" onclick="setSystemSegment\('activity'\)"><span>Activity<\/span><span class="act-seg-count" id="sysSegCount-activity"><\/span>/);
  assert.match(html, /role="tab"\s+id="sysSeg-live" aria-selected="true" onclick="setSystemSegment\('live'\)"><span>Live<\/span>/);
  assert.match(html, /id="sysSeg-playbooks" aria-selected="false" onclick="setSystemSegment\('playbooks'\)"><span>Playbooks<\/span>/);
  assert.doesNotMatch(html, />Fleet<|>Machine</);
  assert.match(els.get("sysScroll").innerHTML, /id="sysSegment-live"/);
  ctx.setSystemSegment("machine");
  assert.equal(vm.runInContext("systemSegment", ctx), "playbooks", "old names still switch");
  assert.deepEqual(calls.persisted, ["system:playbooks"]);
  assert.match(els.get("sysScroll").innerHTML, /id="sysSegment-playbooks"[\s\S]*class="pb-filters"/);
  ctx.setSystemSegment("activity");
  assert.deepEqual(calls.persisted, ["system:playbooks", "system:activity:working"]);
  assert.equal(els.get("activityScroll").hidden, false);
  assert.equal(els.get("sysScroll").hidden, true);
  const state = read("static/js/state.js");
  assert.match(state, /const SYSTEM_VIEWS = \["system", "system:live", "system:playbooks", "system:fleet", "system:machine"\];/);
  assert.match(state, /const ACTIVITY_VIEW_RE = \/\^\(\?:system:\)\?activity\(\?::\(working\|later\|history\)\)\?\$\/;/);
});

test("PWA header pill counts alerts and opens the louder job: ● 1 alert → Live / Playbooks", () => {
  const { ctx, els } = loadPwa();
  ctx.updateSystemPill({ alerts: ["Blocked: Ops QA"], alert_levels: ["warn"], alert_scopes: ["fleet"] });
  assert.equal(els.get("sysBtnLabel").textContent, "1 alert");
  assert.equal(els.get("sysBtn").attrs["aria-label"], "System: 1 alert needs attention");
  assert.equal(vm.runInContext("systemPillTarget.segment", ctx), "live");
  ctx.updateSystemPill({ routines: [{ id: "x", owner: "ops", enabled: true, status: "error" }] });
  assert.equal(els.get("sysBtnLabel").textContent, "1 alert");
  assert.equal(vm.runInContext("systemPillTarget.segment", ctx), "playbooks");
  ctx.updateSystemPill({});
  assert.equal(els.get("sysBtnLabel").textContent, "System");
});

// ---- Playbooks segment -------------------------------------------------------------------------

test("Playbooks: two aria-pressed toggles, presets pinned on top, workspace groups with Catch Up first", () => {
  const { ctx } = loadPwa();
  let html = ctx.renderPlaybooksSegment(ctx.__data);
  const pills = [...html.matchAll(/<button class="pb-filter" type="button" data-pb-filter="(\w+)" aria-pressed="(true|false)"/g)].map((m) => `${m[1]}:${m[2]}`);
  assert.deepEqual(pills, ["scheduled:false", "onDemand:false"]);
  assert.match(html, />Scheduled<\/button>[\s\S]*>On demand<\/button>/);
  assert.doesNotMatch(html, />All<|>Presets</, "only two toggles: none pressed = everything");
  assert.ok(html.indexOf("preset-sec") < html.indexOf('data-routine-group="product"'), "Steer presets pinned above the groups");
  const product = html.slice(html.indexOf('data-routine-group="product"'), html.indexOf('data-routine-group="ops"'));
  assert.match(product, /routine-group-meta">2 playbooks</);
  assert.ok(product.indexOf('data-routine-id="catch-up"') < product.indexOf('data-routine-id="nightly-review"'), "on-demand first");
  assert.match(product, /class="routine-row is-ok is-ok is-ondemand"[\s\S]*?routine-title">Catch Up<\/span>\s*<span class="routine-kind is-ondemand">On demand<\/span>[\s\S]*?routine-when">Catch me up button</);
  assert.match(product, /routine-when">Daily · 9:00 AM PT · in /);
  const ops = html.slice(html.indexOf('data-routine-group="ops"'));
  assert.match(ops, /data-routine-id="catch-up"[\s\S]*?routine-when">Catch me up button</, "a missing trigger_label reads as the button");
  assert.match(html, /onclick="openRoutineInspector\(this\.dataset\.routineOwner, this\.dataset\.routineId\)"/);

  ctx.togglePlaybookFilter("onDemand");
  html = ctx.renderPlaybooksSegment(ctx.__data);
  assert.match(html, /data-pb-filter="onDemand" aria-pressed="true"/);
  assert.doesNotMatch(html, /preset-sec|nightly-review|release-notes/, "On demand alone: presets + scheduled rows hide");
  assert.equal((html.match(/data-routine-id="catch-up"/g) || []).length, 2);
  ctx.togglePlaybookFilter("onDemand");
  ctx.togglePlaybookFilter("scheduled");
  html = ctx.renderPlaybooksSegment(ctx.__data);
  assert.match(html, /preset-sec/);
  assert.doesNotMatch(html, /data-routine-id="catch-up"/);
  ctx.togglePlaybookFilter("bogus");
  assert.match(ctx.renderPlaybooksSegment({ routines: [] }), /<div class="sys-empty">No scheduled playbooks yet\.<\/div>/);
  const css = read("static/css/components.css");
  assert.match(css, /\.pb-filter\[aria-pressed="true"\] \{ background: var\(--approve\); border-color: var\(--approve\); color: var\(--on-approve\); \}/);
});

// ---- On-demand Inspector -----------------------------------------------------------------------

test("on-demand Inspector: On demand pill, TRIGGER step, no schedule facts, no Change time, SKILL.md + shared dock", async () => {
  const { ctx, els } = loadPwa();
  ctx.openRoutineInspector("product", "catch-up");
  await flush();
  const html = els.get("routinePage").innerHTML;
  assert.match(html, /routine-head-meta">[\s\S]*<span class="routine-kind is-ondemand">On demand<\/span><span class="routine-kind is-skill">Skill<\/span>/);
  const steps = JSON.parse(JSON.stringify(ctx.routinePipelineSteps(ROUTINES[1]).map((s) => `${s.k}:${s.v}`)));
  assert.deepEqual(steps, ["Trigger:Catch me up button", "SKILL.md:catch-up", "Steer card:Product"]);
  assert.match(html, /routine-step-k">Trigger<\/span><span class="routine-step-v">Catch me up button</);
  assert.doesNotMatch(html, /<dt>(Schedule|Next run|Trigger)<\/dt>/, "the rail already names the trigger; there is no next run");
  assert.match(html, /<dt>Last run<\/dt><dd>3h ago<\/dd>/);
  const chips = [...html.matchAll(/class="qsteer-chip[^"]*"[^>]*>([^<]+)<\/button>/g)].map((m) => m[1]);
  assert.deepEqual(chips, ["Run now", "Edit instructions", "Add a source"]);
  assert.match(html, /<form class="composer-dock routine-dock"/);
  assert.match(els.get("routineInstr").innerHTML, /Instructions<\/span><span class="routine-instr-path">catch-<wbr>up\/<wbr>SKILL\.md/);
  // A scheduled routine keeps Change time + Pause.
  ctx.openRoutineInspector("product", "nightly-review");
  const sched = [...els.get("routinePage").innerHTML.matchAll(/class="qsteer-chip[^"]*"[^>]*>([^<]+)<\/button>/g)].map((m) => m[1]);
  assert.deepEqual(sched, ["Run now", "Change time", "Pause", "Edit instructions"]);
});

test("Catch Up › Run now requests the workspace catch-up (cooldown aware); other chips only prefill", async () => {
  const { ctx, els, calls } = loadPwa();
  ctx.openRoutineInspector("ops", "catch-up");
  const html = els.get("routinePage").innerHTML;
  assert.match(html, /<button class="qsteer-chip is-run" type="button" id="routineRunNow" data-catchup-owner="ops"\s+onmousedown="event\.preventDefault\(\)" onclick="runRoutineCatchup\(event, this\.dataset\.catchupOwner\)">Run now<\/button>/);
  const btn = { disabled: false, textContent: "Run now", isConnected: true };
  await ctx.runRoutineCatchup({ currentTarget: btn, stopPropagation() {}, preventDefault() {} }, "ops");
  assert.deepEqual(calls.catchup, ["ops"]);
  // D496: the chip's Asking… / ✓ Requested label belongs to catchup.js (after its Undo window), not routines.js.
  assert.equal(btn.disabled, false);
  assert.equal(btn.textContent, "Run now");
  ctx.catchupStatePwa = () => ({ cooling: true, pending: true, label: "Asking…" });
  ctx.openRoutineInspector("ops", "catch-up");
  assert.match(els.get("routinePage").innerHTML, /id="routineRunNow" data-catchup-owner="ops" disabled[\s\S]*>Asking…<\/button>/, "inside the Undo window");
  ctx.catchupStatePwa = (owner) => ({ cooling: calls.catchup.includes(owner), label: "↻ Catch me up" });
  ctx.openRoutineInspector("ops", "catch-up");
  assert.match(els.get("routinePage").innerHTML, /id="routineRunNow" data-catchup-owner="ops" disabled[\s\S]*>✓ Requested<\/button>/, "the cooldown survives a re-open");
  await ctx.runRoutineCatchup({ currentTarget: null }, "elsewhere");
  assert.deepEqual(calls.catchup, ["ops"], "unknown workspaces are refused");
  assert.match(html, /data-prefill="Edit the SKILL\.md instructions: "[^>]*onclick="prefillRoutineSteer\(this\.dataset\.prefill\)">Edit instructions</);
  assert.match(html, /data-prefill="Also check this source: "[^>]*onclick="prefillRoutineSteer\(this\.dataset\.prefill\)">Add a source</);
});

test("HS431 snapshot Catch Up: Run now and every other chip only prefill; nothing POSTs a catch-up", async () => {
  const { ctx, els, calls } = loadPwa();
  const snap = { ...ROUTINES[3], source: "snapshot", summary: "Rolls up the peer account.", snapshot_stale: false };
  ctx.__data = { ...ctx.__data, routines: [snap] };
  vm.runInContext("lastSystemData = __data", ctx);
  const chips = JSON.parse(JSON.stringify(ctx.routineChips(snap)));
  assert.deepEqual(chips.map((c) => c.id), ["run", "edit", "source"]);
  assert.ok(chips.every((c) => !c.catchup && c.text), "snapshot chips are prefill-only");
  ctx.openRoutineInspector("ops", "catch-up");
  await flush();
  const html = els.get("routinePage").innerHTML;
  assert.doesNotMatch(html, /routineRunNow|is-run|runRoutineCatchup|data-catchup-owner/);
  assert.match(html, /data-prefill="Run it once now and tell me what it found\."[^>]*onclick="prefillRoutineSteer\(this\.dataset\.prefill\)">Run now</);
  const prefills = [...html.matchAll(/class="qsteer-chip"[^>]*data-prefill="([^"]*)"[^>]*onclick="prefillRoutineSteer/g)].map((m) => m[1]);
  assert.equal(prefills.length, 3, "all three chips prefill");
  for (const text of prefills) ctx.prefillRoutineSteer(text);
  assert.deepEqual(calls.catchup, [], "no catch-up request from a snapshot row");
});

// ---- skill_ref provenance -------------------------------------------------------------------------

test("skill_ref: one quiet footer line on a finished catch-up card, zero pixels otherwise, no inline interpolation", () => {
  const { ctx } = loadPwa();
  const item = { code: "P12", owner: "product", kind: "notice", skill_ref: { owner: "product", id: "catch-up", label: "catch-up" } };
  const html = ctx.skillRefFooterHtml(item);
  assert.match(html, /^<button class="skill-ref" type="button" data-skill-owner="product" data-skill-id="catch-up" onclick="openSkillRef\(event, this\)">/);
  assert.match(html, /<span class="skill-ref-src">Related playbook · <code>catch-up<\/code><\/span><span class="skill-ref-go">Inspect &amp; steer ›<\/span>/);
  assert.doesNotMatch(html, /\bvia\b/i, "no unauthenticated authorship claim");
  assert.equal(ctx.skillRefFooterHtml({ code: "P1", owner: "product", kind: "question" }), "");
  for (const bad of [
    { owner: "ops", id: "catch-up", label: "catch-up" },
    { owner: "product", id: "../x", label: "catch-up" },
    { owner: "product", id: "catch-up", label: "<b>x</b>" },
    "catch-up",
  ]) assert.equal(ctx.skillRefFooterHtml({ ...item, skill_ref: bad }), "", JSON.stringify(bad));
  const deck = read("static/js/deck.js");
  assert.equal((deck.match(/\$\{skillRefFooterHtml\(item\)\}/g) || []).length, 2, "notice + question cards");
  assert.match(read("static/js/detail.js"), /\$\{skillRefFooterHtml\(item\)\}/);
});

test("skill_ref: tapping the line opens that playbook's Inspector (fetching /api/system once if needed)", async () => {
  const { ctx, els, calls } = loadPwa();
  const target = { dataset: { skillOwner: "product", skillId: "catch-up" } };
  let stopped = false;
  await ctx.openSkillRef({ stopPropagation() { stopped = true; }, preventDefault() {} }, target);
  assert.ok(stopped, "the card underneath never opens");
  assert.ok(els.get("routinePage").classList.contains("open"));
  assert.match(els.get("routinePage").innerHTML, /routineInspectorTitle">Catch Up</);
  ctx.closeRoutineInspector();
  let refreshed = 0;
  vm.runInContext("lastSystemData = { routines: [] }", ctx);
  ctx.refreshSystemDot = async () => { refreshed += 1; vm.runInContext("lastSystemData = __data", ctx); };
  await ctx.openSkillRef(null, target);
  assert.equal(refreshed, 1);
  assert.ok(els.get("routinePage").classList.contains("open"));
  ctx.closeRoutineInspector();
  await ctx.openSkillRef(null, { dataset: { skillOwner: "product", skillId: "gone" } });
  assert.ok(!els.get("routinePage").classList.contains("open"));
  assert.deepEqual(calls.toasts.slice(-1), ["That playbook isn't reporting right now"]);
});
