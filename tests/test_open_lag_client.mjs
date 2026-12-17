// Opening Steer: rows whose agent probes are not fresh stay in flight (never a confident "1 working · 5 paused"),
// a stale answer asks again once after 3.5 s, an unknown empty list says "Checking requests…", and each workspace's
// In flight block folds from its head (plus one fold-all on the Agents head) with focus kept across repaints.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");

const NOW = Date.now();
const LATER = new Date(NOW + 3 * 3600e3).toISOString();
// One request in motion and five owed with a future --until; no probe has answered for any of them yet.
const SIX = [
  { code: "P1", owner: "product", subject: "Checkout", delivery_status: "delivered" },
  ...[2, 3, 4, 5, 6].map((n) => ({ code: `R${n}`, owner: "relay", subject: `Task ${n}`, delivery_status: "delivered", waiting_until: LATER })),
];

test("core: fresh probes split un-probed waits into Paused; stale probes keep them in flight with a syncing count", () => {
  const fresh = core.splitWorkingRows(SIX, NOW);
  assert.deepEqual([fresh.active.length, fresh.waiting.length], [1, 5]);
  assert.equal(core.workingPillLabel(core.activityCounts({ waiting: SIX, now: NOW })), "1 working · 5 paused");
  assert.equal(core.activityCounts({ waiting: SIX, now: NOW, waitingFresh: true }).syncing, false);

  const stale = core.splitWorkingRows(SIX, NOW, { fresh: false });
  assert.deepEqual([stale.active.length, stale.waiting.length], [6, 0]);
  const c = core.activityCounts({ waiting: SIX, now: NOW, waitingFresh: false });
  assert.deepEqual([c.working, c.waiting, c.syncing], [6, 0, true]);
  assert.equal(core.workingPillLabel(c), "6 in flight", "never a confident 'working' while syncing");
  assert.equal(core.activityCounts({ waiting: [], waitingFresh: false }).syncing, false, "nothing to sync");

  // A probe that answered (idle) is known: that wait is paused even while other probes are stale.
  const known = [...SIX.slice(0, 5), { ...SIX[5], agent_state: "idle" }];
  const k = core.activityCounts({ waiting: known, now: NOW, waitingFresh: false });
  assert.equal(core.workingPillLabel(k), "5 in flight · 1 paused");

  const cards = core.agentsCards([], SIX, { nowMs: NOW, fresh: false });
  assert.equal(cards.cards.find((x) => x.owner === "relay").working.length, 5, "the five stay in their workspace's card");
  assert.equal(cards.waits.length, 0);
  assert.equal(core.agentsCards([], SIX, { nowMs: NOW }).waits.length, 5);
});

test("core: the Herdr copy of steer_core.js is byte-identical", () => {
  assert.ok(fs.readFileSync(path.join(ROOT, "shared/steer_core.js")).equals(fs.readFileSync(path.join(ROOT, "herdr/steer/mods/steer/steer_core.js"))));
});

// api.js's one recheck: the function itself, run with a fake clock.
function loadRecheck({ hidden = false } = {}) {
  const src = read("static/js/api.js");
  const start = src.indexOf("const WAITING_RECHECK_MS");
  const end = src.indexOf("async function loadState(");
  assert.ok(start > 0 && end > start);
  const timers = new Map();
  let id = 0;
  const ctx = {
    loads: [],
    document: { hidden },
    setTimeout: (fn, ms) => { timers.set(++id, { fn, ms }); return id; },
    clearTimeout: (t) => timers.delete(t),
  };
  ctx.loadState = (silent) => ctx.loads.push(silent);
  vm.createContext(ctx);
  vm.runInContext(src.slice(start, end), ctx, { filename: "api.js#recheck" });
  return { ctx, timers, fire: () => { const [[k, t]] = [...timers]; timers.delete(k); t.fn(); } };
}

test("api: a stale answer asks once more at 3.5 s; a live answer first cancels it; a fresh one re-arms it", () => {
  const { ctx, timers, fire } = loadRecheck();
  ctx.scheduleWaitingRecheck({ fresh: false, age_s: 90 });
  assert.deepEqual([...timers.values()].map((t) => t.ms), [3500]);
  ctx.scheduleWaitingRecheck({ fresh: false, age_s: 92 }); // a regular poll landed first, still stale
  assert.equal(timers.size, 0, "cancelled, and no second recheck in the same stale run");
  ctx.scheduleWaitingRecheck({ fresh: true, age_s: 1 });
  ctx.scheduleWaitingRecheck(undefined); // an older server: no field, nothing scheduled
  assert.equal(timers.size, 0);
  ctx.scheduleWaitingRecheck({ fresh: false, age_s: 70 });
  assert.equal(timers.size, 1, "a fresh answer re-armed the one recheck");
  fire();
  assert.deepEqual(ctx.loads, [true]);
  const hidden = loadRecheck({ hidden: true });
  hidden.ctx.scheduleWaitingRecheck({ fresh: false });
  hidden.fire();
  assert.deepEqual(hidden.ctx.loads, [], "a hidden page waits for its own return");
});

test("api: a stored copy marks activity cached, a live answer marks it live, a resume makes it cached again", () => {
  const src = read("static/js/api.js");
  assert.match(src, /activityFreshness = fromCache \? "cached" : "live";\n {2}if \(!fromCache\) scheduleWaitingRecheck\(data\.waiting_meta\);/);
  assert.match(src, /if \(typeof activityFreshness !== "undefined" && activityFreshness === "live"\) activityFreshness = "cached";\n {2}maybeResetWaitingDrawerOnResume/);
});

// The real PWA scripts (state, deck, owner chip, activity, teams) in a VM with the real core.
function loadAgents(rows, { freshness = "live", meta } = {}) {
  const store = new Map();
  const scroll = { dataset: {}, innerHTML: "", scrollTop: 0 };
  const els = {};
  const el = (id) => (els[id] ||= {
    id, hidden: false, textContent: "", attrs: {}, classes: new Set(),
    classList: { toggle(name, on) { on ? els[id].classes.add(name) : els[id].classes.delete(name); }, contains: (n) => els[id].classes.has(n) },
    setAttribute(k, v) { els[id].attrs[k] = v; },
  });
  const focused = [];
  const ctx = {
    window: { SteerCore: core },
    esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
    ownerName: (o) => String(o || "").replace(/^./, (c) => c.toUpperCase()),
    localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) },
    document: {
      activeElement: null,
      getElementById: (id) => (id === "sysScroll" ? scroll : el(id)),
      querySelector: (sel) => (sel.startsWith("#sysTeams button") ? { focus: () => focused.push(sel) } : null),
      querySelectorAll: (sel) => (sel === "#sysScroll .agents-flight[data-owner]"
        ? [...ctx.html().matchAll(/<div class="agents-flight[^"]*" role="group" data-owner="([^"]+)"/g)].map((m) => ({ dataset: { owner: m[1] } }))
        : []),
    },
    DUMP_SUBJECT_SENTINEL: "operator-dump",
    WORKSPACE_LIST: [],
    Date, Set, Array, String, Number, Math, JSON, console,
  };
  vm.createContext(ctx);
  ctx.globalThis = ctx;
  vm.runInContext(read("static/js/state.js").replace(/^if \(typeof __STEER_BOOT_CONFIG__[\s\S]*$/m, ""), ctx, { filename: "state.js" });
  for (const f of ["deck.js", "owner_chip.js", "activity.js", "teams.js"]) vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  // api.js's freshness test, alone (the rest of api.js needs a browser).
  const api = read("static/js/api.js");
  vm.runInContext(api.slice(api.indexOf("function activityWaitingFresh()"), api.indexOf("async function loadState(")), ctx, { filename: "api.js#fresh" });
  ctx.html = () => vm.runInContext("agentsSegmentHtml(null)", ctx);
  ctx.__rows = rows;
  ctx.__meta = meta;
  vm.runInContext(`waitingItems = __rows; activityFreshness = ${JSON.stringify(freshness)};
    lastActivityStateData = __meta ? { waiting_meta: __meta } : null;`, ctx);
  return { ctx, store, els, focused, html: ctx.html };
}

test("pwa: stale probes keep the five in Relay's In flight with an 'updating' cue; fresh ones send them to Paused", () => {
  let out = loadAgents(SIX, { meta: { fresh: false, age_s: 120 } }).html();
  assert.match(out, /data-owner="flight:relay" aria-label="relay: 5 in flight"/);
  assert.doesNotMatch(out, /class="wait-group is-waits"/);
  assert.match(out, /<span>6 in flight<\/span><span class="agents-sync"> · updating<\/span>/);
  out = loadAgents(SIX, { freshness: "cached" }).html();
  assert.doesNotMatch(out, /is-waits/, "a stored copy is not fresh either");
  out = loadAgents(SIX, { meta: { fresh: true, age_s: 2 } }).html();
  assert.match(out, /<section class="wait-group is-waits" data-owner=":waiting">/);
  assert.doesNotMatch(out, /updating/);
});

test("pwa: an empty list that no live answer has confirmed says Checking requests…, never nothing", () => {
  assert.match(loadAgents([], { freshness: "cached" }).html(), /<p class="meter-sub agents-loading">Checking requests…<\/p>/);
  assert.match(loadAgents([], { freshness: "pending" }).html(), /Checking requests…/);
  const live = loadAgents([], { freshness: "live" }).html();
  assert.doesNotMatch(live, /Checking requests/);
  assert.match(live, /Loading teams…/);
});

test("pwa: the Home pill reads 'N in flight' with the syncing class while probes are stale", () => {
  const { ctx, els } = loadAgents(SIX, { meta: { fresh: false } });
  vm.runInContext("renderActivityChrome()", ctx);
  assert.equal(els.homeActivityText.textContent, "6 in flight");
  assert.ok(els.homeActivityPill.classes.has("is-syncing"));
  assert.equal(els.homeActivityPill.attrs["aria-label"], "Agents: 6 in flight, updating");
  const fresh = loadAgents(SIX, { meta: { fresh: true } });
  vm.runInContext("renderActivityChrome()", fresh.ctx);
  assert.equal(fresh.els.homeActivityText.textContent, "1 working · 5 paused");
  assert.ok(!fresh.els.homeActivityPill.classes.has("is-syncing"));
});

test("pwa: a workspace's In flight folds from its head, remembered as flight:<owner> apart from Paused; the count stays", () => {
  const rows = [...SIX, { code: "R9", owner: "relay", subject: "Due later", delivery_status: "delivered", waiting_until: LATER, agent_state: "idle" }];
  const { ctx, store, html } = loadAgents(rows, { meta: { fresh: false } });
  let out = html();
  assert.match(out, /<button class="wait-group-toggle agents-flight-toggle" type="button" aria-expanded="true" aria-controls="agentsFlight-relay" data-owner="flight:relay" onclick="toggleWaitGroup\(this\.dataset\.owner\)">/);
  assert.match(out, /<div class="wait-group-rows" id="agentsFlight-relay">/);
  vm.runInContext('toggleWaitGroup("flight:relay")', ctx);
  assert.equal(store.get("steer_activity_collapsed_v1"), JSON.stringify(["flight:relay"]));
  out = html();
  assert.match(out, /<div class="agents-flight wait-group is-collapsed" role="group" data-owner="flight:relay"/);
  assert.match(out, /aria-expanded="false" aria-controls="agentsFlight-relay"[^>]*>[\s\S]*?<span class="act-sec-count">5<\/span><\/button><div class="wait-group-rows" id="agentsFlight-relay" hidden>/);
  assert.match(out, /<section class="wait-group is-waits" data-owner=":waiting">/, "Paused stays open: its own key");
  assert.match(out, /aria-controls="agentsFlight-product"/, "Product stays open");
});

test("pwa: the Agents head folds every In flight block in one tap, then opens them all", () => {
  const { ctx, store, html } = loadAgents(SIX, { meta: { fresh: false } });
  assert.match(html(), /<button class="agents-h-flight agents-flight-all" type="button" data-owner="flight:\*" aria-expanded="true" aria-controls="(agentsFlight-product agentsFlight-relay|agentsFlight-relay agentsFlight-product)" aria-label="6 in flight\. Fold all" onclick="toggleAllFlight\(\)">/);
  vm.runInContext("toggleAllFlight()", ctx);
  assert.deepEqual(JSON.parse(store.get("steer_activity_collapsed_v1")).sort(), ["flight:product", "flight:relay"]);
  let out = html();
  assert.equal((out.match(/class="agents-flight wait-group is-collapsed"/g) || []).length, 2);
  assert.match(out, /agents-flight-all is-collapsed" type="button" data-owner="flight:\*" aria-expanded="false"[^>]*aria-label="6 in flight\. Open all"/);
  vm.runInContext('toggleWaitGroup("flight:relay")', ctx); // one opened by hand: the head offers Fold again
  assert.match(html(), /agents-flight-all" type="button" data-owner="flight:\*" aria-expanded="true"/);
  vm.runInContext("toggleAllFlight()", ctx);
  assert.equal((html().match(/class="agents-flight wait-group is-collapsed"/g) || []).length, 2, "fold-all folds the open one too");
  vm.runInContext("toggleAllFlight()", ctx);
  assert.equal(store.get("steer_activity_collapsed_v1"), "[]");
  out = html();
  assert.doesNotMatch(out, /is-collapsed/);
});

test("pwa: a fold button keeps keyboard focus across a poll's repaint", () => {
  const { ctx, focused } = loadAgents(SIX);
  for (const owner of ["flight:relay", "flight:*", ":waiting"]) {
    ctx.document.activeElement = { closest: (sel) => (sel === "#sysTeams button[data-owner]" ? { dataset: { owner } } : null) };
    const held = vm.runInContext("teamsBeforeRender()", ctx);
    assert.deepEqual({ ...held }, { fold: owner });
    ctx.__held = held;
    vm.runInContext("teamsAfterRender(__held)", ctx);
  }
  assert.deepEqual(focused, [
    '#sysTeams button[data-owner="flight:relay"]', '#sysTeams button[data-owner="flight:*"]', '#sysTeams button[data-owner=":waiting"]',
  ]);
});

test("css: In flight folds inside its card (no nested card), 44px targets, focus ring and a still syncing dot", () => {
  const css = read("static/css/components.css");
  assert.match(css, /\.agents-flight, \.agents-flight\.wait-group \{\n {2}border: 0; border-top: 1px solid var\(--border\); border-radius: 0; background: transparent; box-shadow: none;/);
  assert.match(css, /\.agents-flight-toggle\.wait-group-toggle \{\n {2}min-height: 44px;/);
  assert.match(css, /\.agents-flight-all \{[^}]*min-height: 44px;/);
  assert.match(css, /\.agents-flight-all:focus-visible \{ outline: 2px solid var\(--approve\);/);
  assert.match(css, /\.home-activity-pill\.is-working\.is-syncing \.hap-dot \{ background: var\(--muted\); box-shadow: none; animation: none; \}/);
  assert.match(css, /html\[data-theme="dither"\] \.home-activity-pill\.is-syncing \.hap-dot \{ animation: none; \}/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{\n {2}\.wait-group-chev \{ transition: none; \}/, "the chevron's turn stops under reduced motion");
});
