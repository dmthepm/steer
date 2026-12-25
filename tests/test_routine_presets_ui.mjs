// System › Playbooks › Steer presets — rows with a 1-tap switch (optimistic PUT + 6s Undo + rollback)
// and the Routine Inspector's Schedule <select> (allowlisted slots only).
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
const LA = "America/Los_Angeles";
const SLOTS = [
  { id: "sun_1730", cron: "30 17 * * 0", label: "Sun 5:30 PM" },
  { id: "sun_1800", cron: "0 18 * * 0", label: "Sun 6:00 PM" },
  { id: "sun_1900", cron: "0 19 * * 0", label: "Sun 7:00 PM" },
  { id: "mon_0800", cron: "0 8 * * 1", label: "Mon 8:00 AM" },
  { id: "fri_1700", cron: "0 17 * * 5", label: "Fri 5:00 PM" },
  { id: "sat_1000", cron: "0 10 * * 6", label: "Sat 10:00 AM" },
];
const base = (id, title, enabled, slot, status_line, would_skip) => {
  const s = SLOTS.find((x) => x.id === slot);
  return {
    id, owner: "steer", mode: "routine", schedule: s.cron, timezone: LA, skill: id, enabled, expires: null,
    status: enabled ? "scheduled" : "disabled", next_run_at: null, last_run_at: null, kind: "cli_skill",
    has_preflight: true, script_name: "desk_d.py", template: "", on_change: false, max_minutes: null,
    preset: true, title, subtitle: "", slot, slot_label: s.label, cadence: "Weekly", updated_at: null,
    status_line, would_skip,
  };
};
const PRESETS = () => [
  base("balance-deck-curate", "Balance Deck Curator", true, "sun_1800", "10 votes this week, 2 hidden · next run proposes 1 refresh", false),
  base("evenings-back", "Evenings Back", true, "sun_1730", "Skips when no phone push rang after 6 PM", true),
  base("stale-queue-sweep", "Stale Queue Sweep", false, "mon_0800", "Nothing older than 7 days today, so it would skip", true),
];

function el(id) {
  const classes = new Set();
  return {
    id, innerHTML: "", value: "", disabled: false, isConnected: true, style: {}, attrs: {}, focused: 0, dataset: {},
    classList: { add: (...c) => c.forEach((x) => classes.add(x)), remove: (...c) => c.forEach((x) => classes.delete(x)), contains: (c) => classes.has(c) },
    setAttribute(k, v) { this.attrs[k] = v; },
    querySelector: () => null,
    focus() { this.focused += 1; },
  };
}

// `respond(url, opts)` -> { status, body } lets each test script the server.
function loadPwa({ respond, folded = false } = {}) {
  const els = new Map(["routinePage", "routineInstr", "presetList", "presetFace", "presetInsp", "presetSlot", "toast"].map((id) => [id, el(id)]));
  const fetches = [];
  const toasts = [];
  const undoToasts = [];
  let serverPresets = PRESETS();
  const defaultRespond = (url, opts) => {
    if (String(url).startsWith("/api/routine/")) {
      return { status: 200, body: { ...serverPresets[0], skill_status: "ok", skill_markdown: "# Balance Deck Curate\n- `desk_d.py balance-deck-stats --preflight`", skill_description: "Curates" } };
    }
    const id = decodeURIComponent(String(url).split("/").pop());
    const patch = JSON.parse(opts.body);
    serverPresets = serverPresets.map((p) => {
      if (p.id !== id) return p;
      const s = SLOTS.find((x) => x.id === (patch.slot || p.slot));
      const enabled = "enabled" in patch ? patch.enabled : p.enabled;
      return { ...p, ...patch, schedule: s.cron, slot_label: s.label, status: enabled ? "scheduled" : "disabled" };
    });
    return { status: 200, body: { ok: true, preset: serverPresets.find((p) => p.id === id), presets: serverPresets, slots: SLOTS } };
  };
  const ctx = {
    console, URL, JSON, Intl, Date, Math, encodeURIComponent, decodeURIComponent, Promise,
    CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    document: {
      getElementById: (id) => els.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    WORKSPACE_LIST: [{ id: "ops", label: "Ops" }], WORKSPACE_ENRICHMENT: {}, OWNER_LABELS: { ops: "Ops" },
    ownerName: (o) => o,
    pulseTeams: {}, parkedActionItems: [], waitingItems: [],
    triggerHaptic() {},
    makeIdempotencyKey: () => `idem-preset-${fetches.length + 1}`,
    _syncBodyOverflow() {},
    UNDO_WINDOW_SECONDS: 6, UNDO_WINDOW_MS: 6000,
    fetch: async (url, opts = {}) => {
      fetches.push({ url, opts });
      const r = await (respond || defaultRespond)(url, opts, defaultRespond);
      return { ok: r.status >= 200 && r.status < 300, status: r.status, json: async () => r.body };
    },
  };
  vm.createContext(ctx);
  for (const f of ["static/js/owner_chip.js", "static/js/ui_helpers.js", "static/js/deck.js", "static/js/system.js", "static/js/teams.js", "static/js/routines.js", "static/js/playbooks.js"]) {
    vm.runInContext(read(f), ctx, { filename: path.basename(f) });
  }
  ctx.toast = (msg) => toasts.push(msg);
  ctx.showUndoToast = (msg, fn, ms) => undoToasts.push({ msg, fn, ms });
  ctx.triggerHaptic = () => {};
  ctx.__presets = PRESETS();
  ctx.__slots = SLOTS;
  vm.runInContext("lastSystemData = { routines: [], routine_presets: __presets, routine_preset_slots: __slots }", ctx);
  if (!folded) vm.runInContext("openSystemTiles.add(PRESET_FOLD_KEY)", ctx);
  const sys = () => vm.runInContext("lastSystemData", ctx);
  return { ctx, els, fetches, toasts, undoToasts, sys };
}

const flush = () => new Promise((r) => setImmediate(r));
const preset = (env, id) => env.ctx.presetViews().find((p) => p.id === id);

test("Built-in playbooks: open, each row is a name, when it runs and a switch", () => {
  const { ctx } = loadPwa();
  const data = vm.runInContext("lastSystemData", ctx);
  const sec = ctx.renderPlaybooksSection({ ...data, tiles: [] });
  assert.ok(sec.indexOf("preset-sec") > sec.indexOf("pb-filters"), "they show even with no runner routines");
  assert.match(sec, /routine-group-name">Built-in playbooks<\/span>[\s\S]*?routine-group-meta">2 on · 1 off · optional extras from Steer</);
  const rows = sec.match(/<div class="preset-row(?: [^"]*)?"/g) || [];
  assert.deepEqual(rows, ['<div class="preset-row"', '<div class="preset-row"', '<div class="preset-row is-off"']);
  assert.match(sec, /preset-title">Balance Deck Curator<[\s\S]*preset-when">Weekly · Sun 6:00 PM PT</);
  assert.match(sec, /preset-when">Weekly · Sun 5:30 PM PT</);
  assert.match(sec, /preset-when">Off · would run Mon 8:00 AM PT</);
  assert.doesNotMatch(sec, /10 votes this week|Skips when no phone push/, "the live status line waits in the Inspector");
  assert.match(ctx.presetInspectorBodyHtml(PRESETS()[0]), /<strong>10 votes this week, 2 hidden<\/strong> · next run proposes 1 refresh/);
  const switches = sec.match(/<button class="set-switch preset-switch" type="button" role="switch" aria-checked="(true|false)" aria-label="[^"]+"/g);
  assert.equal(switches.length, 3);
  assert.match(switches[2], /aria-checked="false" aria-label="Stale Queue Sweep"/);
  assert.match(sec, /onclick="event\.stopPropagation\(\); togglePreset\(this\.dataset\.presetId\)"/, "the switch never opens the inspector");
  assert.match(sec, /onclick="openPresetInspector\(this\.dataset\.presetId\)"/);
  assert.doesNotMatch(sec, /onclick="[^"]*(balance-deck|evenings-back|stale-queue)/, "no dynamic text inside inline handlers");
});

test("Built-in playbooks fold to one line; one that needs a look stays out; the line follows a switch", async () => {
  const env = loadPwa({ folded: true });
  const { ctx } = env;
  const data = vm.runInContext("lastSystemData", ctx);
  const face = /data-tile-key="pb-built-in:steer" aria-expanded="false"/;
  let sec = ctx.presetSectionHtml(data);
  assert.match(sec, face);
  assert.doesNotMatch(sec, /preset-row|role="switch"/, "folded: no rows");
  const failing = PRESETS();
  failing[1].status = "timeout";
  sec = ctx.presetSectionHtml({ ...data, routine_presets: failing });
  assert.match(sec, face);
  assert.match(sec, /class="routine-group-face is-warn"[\s\S]*1 needs a look · 2 on · 1 off/);
  assert.deepEqual([...sec.matchAll(/class="preset-title">([^<]+)</g)].map((m) => m[1]), ["Evenings Back"]);
  assert.match(sec, /<strong>Timed out<\/strong> · Weekly · Sun 5:30 PM PT/);
  await ctx.togglePreset("stale-queue-sweep");
  assert.match(env.els.get("presetFace").innerHTML, />3 on · optional extras from Steer</, "the count updates with the switch");
});

test("escapes server text and ignores rows that are not steer presets", () => {
  const { ctx } = loadPwa();
  const evil = { ...PRESETS()[0], title: '<img src=x onerror=alert(1)>', status_line: "<b>x</b> · <i>y</i>", slot_label: "<svg>" };
  const html = ctx.presetRowHtml(evil, NOW);
  assert.doesNotMatch(html, /<img|<b>x|<i>y|<svg>/);
  assert.equal(ctx.presetViews({ routine_presets: [{ ...evil, owner: "ops" }, { ...evil, id: "../x" }, null] }).length, 0);
});

test("1-tap switch saves optimistically, shows a 6s Undo, and Undo flips it back", async () => {
  const env = loadPwa();
  const pending = env.ctx.togglePreset("stale-queue-sweep");
  assert.equal(preset(env, "stale-queue-sweep").enabled, true, "optimistic before the server answers");
  assert.match(env.els.get("presetList").innerHTML, /aria-checked="true" aria-label="Stale Queue Sweep"[\s\S]*aria-disabled="true"/);
  await pending;
  assert.equal(env.fetches.length, 1);
  const put = env.fetches[0];
  assert.equal(put.url, "/api/routine-presets/stale-queue-sweep");
  assert.equal(put.opts.method, "PUT");
  assert.equal(put.opts.headers["Content-Type"], "application/json");
  assert.equal(put.opts.headers["Idempotency-Key"], "idem-preset-1");
  assert.deepEqual(JSON.parse(put.opts.body), { enabled: true }, "only enabled goes over the wire");
  assert.equal(env.sys().routine_presets.find((p) => p.id === "stale-queue-sweep").enabled, true, "server state adopted");
  assert.equal(env.undoToasts.length, 1);
  assert.equal(env.undoToasts[0].msg, "Stale Queue Sweep on · Mon 8:00 AM PT");
  assert.equal(env.undoToasts[0].ms, 6000);
  assert.match(env.els.get("presetList").innerHTML, /aria-disabled="false"/);

  await env.undoToasts[0].fn();
  assert.equal(env.fetches.length, 2);
  assert.deepEqual(JSON.parse(env.fetches[1].opts.body), { enabled: false });
  assert.equal(preset(env, "stale-queue-sweep").enabled, false);
  assert.match(env.els.get("presetList").innerHTML, /aria-checked="false" aria-label="Stale Queue Sweep"/);
});

test("a failed save rolls back with a toast and no Undo; taps during a save are ignored", async () => {
  let release;
  const gate = new Promise((r) => { release = r; });
  const env = loadPwa({ respond: async () => { await gate; return { status: 503, body: { error: "busy, try again" } }; } });
  const first = env.ctx.togglePreset("evenings-back");
  assert.equal(preset(env, "evenings-back").enabled, false);
  await env.ctx.togglePreset("evenings-back");
  assert.equal(env.fetches.length, 1, "a second tap while saving does nothing");
  release();
  await first;
  assert.equal(preset(env, "evenings-back").enabled, true, "rolled back");
  assert.match(env.els.get("presetList").innerHTML, /aria-checked="true" aria-label="Evenings Back"/);
  assert.deepEqual(env.toasts, ["Evenings Back not saved: busy, try again"]);
  assert.equal(env.undoToasts.length, 0);
});

test("inspector shows SKILL.md and a Schedule select of the six slots; picking one saves with rollback", async () => {
  const env = loadPwa();
  env.ctx.openPresetInspector("balance-deck-curate");
  await flush();
  const page = env.els.get("routinePage");
  assert.ok(page.classList.contains("open"));
  assert.equal(env.fetches[0].url, "/api/routine/steer/balance-deck-curate");
  assert.match(page.innerHTML, /routine-h1" id="routineInspectorTitle">Balance Deck Curator</);
  assert.match(page.innerHTML, /routine-owner-pill">Built-in playbook</);
  assert.doesNotMatch(page.innerHTML, /routine-steer-bar|routineSteerInput/, "presets take no free-text steer");
  assert.match(page.innerHTML, /<label class="preset-sched-k" for="presetSlot">Schedule<\/label>/);
  const opts = page.innerHTML.match(/<option value="([a-z0-9_]+)"( selected)?>([^<]+)<\/option>/g);
  assert.deepEqual(opts.map((o) => o.replace(/<[^>]+>/g, "")), SLOTS.map((s) => s.label));
  assert.match(page.innerHTML, /<option value="sun_1800" selected>Sun 6:00 PM<\/option>/);
  assert.match(page.innerHTML, /onchange="changePresetSlot\(this\.dataset\.presetId, this\.value\)"/);
  assert.match(page.innerHTML, /Steer card<\/span><span class="routine-step-v">1 at most/);
  assert.match(env.els.get("routineInstr").innerHTML, /balance-<wbr>deck-<wbr>curate\/<wbr>SKILL\.md[\s\S]*Balance Deck Curate/);

  await env.ctx.changePresetSlot("balance-deck-curate", "sun_1900");
  const put = env.fetches.at(-1);
  assert.equal(put.url, "/api/routine-presets/balance-deck-curate");
  assert.deepEqual(JSON.parse(put.opts.body), { slot: "sun_1900" });
  assert.equal(preset(env, "balance-deck-curate").schedule, "0 19 * * 0");
  assert.match(env.els.get("presetInsp").innerHTML, /<option value="sun_1900" selected>/);
  assert.match(env.els.get("presetInsp").innerHTML, /Weekly · Sun 7:00 PM PT/, "the pipeline follows the new slot");
  assert.deepEqual(env.toasts, ["Balance Deck Curator · Sun 7:00 PM PT"]);
  assert.ok(env.els.get("presetSlot").focused > 0, "focus returns to the select");

  const n = env.fetches.length;
  await env.ctx.changePresetSlot("balance-deck-curate", "0 3 * * *");
  await env.ctx.changePresetSlot("balance-deck-curate", "sun_1900");
  assert.equal(env.fetches.length, n, "unknown slots and no-op picks send nothing");
});

test("slot save failure rolls the select back", async () => {
  const env = loadPwa({ respond: async (url, opts, dflt) => (opts.method === "PUT" ? { status: 400, body: { error: "unknown slot" } } : dflt(url, opts)) });
  env.ctx.openPresetInspector("evenings-back");
  await flush();
  const saving = env.ctx.changePresetSlot("evenings-back", "sat_1000");
  assert.match(env.els.get("presetInsp").innerHTML, /<option value="sat_1000" selected>/);
  assert.match(env.els.get("presetInsp").innerHTML, /id="presetSlot"[^>]* disabled/, "disabled while saving");
  await saving;
  assert.equal(preset(env, "evenings-back").slot, "sun_1730");
  assert.match(env.els.get("presetInsp").innerHTML, /<option value="sun_1730" selected>/);
  assert.doesNotMatch(env.els.get("presetInsp").innerHTML, /id="presetSlot"[^>]* disabled/);
  assert.deepEqual(env.toasts, ["Evenings Back not saved: unknown slot"]);
});

test("CSS: tokens only, 16px select, focus rings, 44px switch hit area", () => {
  const css = read("static/css/components.css");
  const block = css.slice(css.indexOf("/* Steer's built-in playbooks follow"), css.indexOf("/* Settings sheet"));
  assert.ok(block.length > 200);
  assert.doesNotMatch(block, /#[0-9a-fA-F]{3,8}\b|rgba?\(/, "no hardcoded colours");
  assert.match(block, /\.preset-switch::after \{ content: ""; position: absolute; inset: -7px -6px; \}/);
  assert.match(block, /\.set-hour\.preset-slot \{ min-height: 44px;/, "beats .set-hour's 40px");
  assert.match(css, /\.set-hour \{[^}]*font-size: 16px/, "the slot select reuses the 16px .set-hour so iOS never zooms");
  assert.match(css, /\.preset-switch:focus-visible, \.preset-slot:focus-visible/);
  assert.match(block, /\.preset-main:focus-visible \{ outline: 2px solid var\(--approve\)/);
});

test("Host pressure Inspector discloses its duty profile and watchdog remains read-only", () => {
  const { ctx } = loadPwa();
  const guard = { id: "host-pressure", owner: "steer", preset: true, kind: "watch", mode: "watch",
    title: "Host pressure watch", profile: "workstation", enabled: true, cadence: "Every minute", schedule: "* * * * *",
    status_line: "2 samples in a row · 30 min cooldown · asks an agent first",
    guard_details: "RAM available < 12% · memory full PSI > 20%", script_name: "steer host-pressure", on_change: true };
  const inspector = ctx.presetInspectorBodyHtml(guard);
  assert.match(inspector, /workstation/);
  assert.match(inspector, /12%/);
  assert.match(inspector, /2 samples in a row/);
  assert.match(inspector, /ask an agent/);
  assert.doesNotMatch(inspector, /<select/);
  assert.match(core.presetWhenLine(guard), /Every minute · workstation/);
  const watchdog = { ...guard, id: "off-host-watchdog", title: "Off-host outage watchdog", read_only: true,
    profile: undefined, status_line: "Last heartbeat 1 min ago" };
  assert.match(ctx.presetRowHtml(watchdog), /disabled aria-disabled="true"/);
  assert.match(ctx.presetRowHtml(watchdog), /Last heartbeat 1 min ago/);
  assert.match(ctx.presetRowHtml(watchdog), /Managed outside Steer/, "one honest when-line, never Off · managed externally");
  assert.doesNotMatch(ctx.presetRowHtml(watchdog), /managed externally|not configured/);
});
