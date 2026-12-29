// Playbooks parity suite: Steer presets + workspace playbook groups (on demand + scheduled) as
// hairline rows in System → Playbooks, and the editorial Routine Inspector, against the PWA contracts
// (GET /api/routine/<owner>/<id>, PUT /api/routine-presets/<id>, /api/system routine_presets[] /
// routine_preset_slots[] / routines[] / routine_groups[]). Boots the real mods/steer modules through
// the same GPUI / Herdr mocks as test_width_matrix.mjs; the mock .child() throws on null.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STEER_ROOT = path.resolve(__dirname, "..");
const MOD_DIR = path.join(STEER_ROOT, "mods", "steer");
const LAYOUT = JSON.parse(fs.readFileSync(path.join(STEER_ROOT, "layouts", "steer.json"), "utf8"));

const THEME = {
  background: "#1c1e24", canvas: "#14161a", chrome: "#181a20", surface: "#20232b", popover: "#23262f",
  raised: "#282c36", hover: "#303542", selected: "#343a49", border: "#383e4d", input: "#4b5263",
  foreground: "#e6eaf2", muted: "#9aa3b2", dim: "#6c7484", accent: "#60a5fa", accent_foreground: "#ffffff",
  solid: "#60a5fa", solid_foreground: "#ffffff", working: "#3b82f6", blocked: "#ef4444", done: "#22c55e",
  idle: "#64748b", ansi1: "#ef4444", ansi2: "#22c55e", ansi3: "#f59e0b", ansi4: "#2563eb", ansi5: "#c084fc",
  ansi6: "#14b8a6", ansi11: "#fbbf24", ansi12: "#60a5fa",
};

const h = {
  reset() {
    this.checking = false;
    this.windowState = { visible: true, platform: "linux", width: 1280, height: 800 };
    this.files = new Map();
    this.runCalls = [];
    this.notifyCalls = [];
    this.sharedStore = Object.create(null);
    this.overlayCalls = [];
    this.layoutTree = structuredClone(LAYOUT);
    this.propsValue = {};
    this.pendingCommands = [];
    this.fontSize = 14;
    this.layoutOpts = {};
    this.ls = new Map();
  },
};
h.reset();
globalThis.__RP__ = h;
globalThis.localStorage = {
  getItem: (k) => (h.ls.has(k) ? h.ls.get(k) : null),
  setItem: (k, v) => { h.ls.set(k, String(v)); },
  removeItem: (k) => { h.ls.delete(k); },
};

const MOCK_KIT = `
export class View {}
const NOT_METHODS = new Set(["then", "toJSON", "constructor", "inspect"]);
export function __makeEl(tag, extra = {}) {
  const node = { tag, nodeId: null, props: { ...extra }, items: [], handlers: {} };
  const proxy = new Proxy(node, {
    get(target, key) {
      if (typeof key === "symbol" || NOT_METHODS.has(key)) return target[key];
      if (Object.prototype.hasOwnProperty.call(target, key)) return target[key];
      return (...args) => { target.props[key] = args.length <= 1 ? (args[0] ?? true) : args; return proxy; };
    },
  });
  node.id = (v) => { node.nodeId = v; return proxy; };
  node.on_click = (fn) => { node.handlers.click = fn; return proxy; };
  node.on_key_down = (fn) => { node.handlers.key_down = fn; return proxy; };
  node.on_size_change = (fn) => { node.handlers.size = fn; return proxy; };
  node.on_mouse_down = (b, fn) => { node.handlers.mouse_down = fn; return proxy; };
  node.on_window_mouse_move = (fn) => { node.handlers.window_mouse_move = fn; return proxy; };
  node.on_window_mouse_up = (_b, fn) => { node.handlers.window_mouse_up = fn; return proxy; };
  node.hover = () => proxy;
  node.child = (c) => {
    if (c === null || c === undefined || c === false) {
      throw new TypeError("child(value) expects an element, a string, or an entity from cx.new(Class, props)");
    }
    node.items.push(c);
    return proxy;
  };
  node.children = (arr) => { for (const c of Array.isArray(arr) ? arr : []) if (c !== null && c !== undefined && c !== false) node.items.push(c); return proxy; };
  node.when = (cond, fn) => (cond ? fn(proxy) : proxy);
  return proxy;
}
export function div() { return __makeEl("div"); }
export function svg(p) { return __makeEl("svg", { path: p }); }
export function image(p) { return __makeEl("image", { path: p }); }
`;

const MOCK_BASE = `
import { __makeEl } from "gpui-kit";
export function h_flex() { return __makeEl("h_flex"); }
export function v_flex() { return __makeEl("v_flex"); }
export const ScrollHandle = { new() { return { scroll_to_item(i) { this.to = i; } }; } };
export const InputState = { new(o = {}) { let v = String(o.value ?? ""); return { value: () => v, set_value(n) { v = String(n ?? ""); }, focus() {}, blur() {}, release() {} }; } };
export const TextareaState = { new(o = {}) { let v = String(o.value ?? ""); return { value: () => v, set_value(n) { v = String(n ?? ""); }, focus() {}, blur() {}, release() {} }; } };
export const Input = { new(state) { return __makeEl("Input", { state }); } };
export const Textarea = { new(state) { return __makeEl("Textarea", { state }); } };
`;

const MOCK_HERDR = `
const h = globalThis.__RP__;
export const theme = () => (${JSON.stringify(THEME)});
export const settings = () => ({ dark: true, zoom: 1, font_size: h.fontSize });
export const window = () => h.windowState;
export const checking = () => h.checking;
export const home = () => "/tmp/steer-rp-home";
export const appHome = () => "/tmp/steer-rp-app";
export const props = () => h.propsValue;
export const layout = () => h.layoutTree;
export const layoutOptions = () => h.layoutOpts;
export const spaces = () => [];
export const agents = () => [];
export const terminals = () => [];
export const focused = () => null;
export const shared = (k) => (Object.prototype.hasOwnProperty.call(h.sharedStore, k) ? h.sharedStore[k] : null);
export const setShared = (k, v) => { if (v === null) delete h.sharedStore[k]; else h.sharedStore[k] = v; };
export const setBadge = () => {};
export const notify = (o) => { h.notifyCalls.push(o); };
export const run = (c, a = {}) => { h.runCalls.push([c, a]); };
export const openOverlay = (o) => { h.overlayCalls.push(o); return "ov-1"; };
export const closeOverlay = () => {};
export const nextCommand = () => new Promise((resolve) => { h.pendingCommands.push(resolve); });
export const readTextFile = async (p) => { if (!h.files.has(p)) throw new Error("ENOENT"); return h.files.get(p); };
export const writeTextFile = async (p, text) => { h.files.set(p, text); };
export const exec = async () => ({ code: 0, stdout: "", stderr: "" });
export const knownAgents = async () => [];
`;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "gpui-kit" || specifier === "gpui-base" || specifier === "herdr") {
      return { url: `mock-rp:///${specifier}`, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url === "mock-rp:///gpui-kit") return { format: "module", source: MOCK_KIT, shortCircuit: true };
    if (url === "mock-rp:///gpui-base") return { format: "module", source: MOCK_BASE, shortCircuit: true };
    if (url === "mock-rp:///herdr") return { format: "module", source: MOCK_HERDR, shortCircuit: true };
    return nextLoad(url, context);
  },
});

const SteerMod = (await import(path.join(MOD_DIR, "main.js"))).default;
const api = await import(path.join(MOD_DIR, "api.js"));
const auth = await import(path.join(MOD_DIR, "auth.js"));
const core = await import(path.join(MOD_DIR, "steer_core.js"));
const routines = await import(path.join(MOD_DIR, "routines.js"));
const undo = await import(path.join(MOD_DIR, "undo.js"));
const ui = await import(path.join(MOD_DIR, "ui.js"));

const BASE = "http://127.0.0.1:8765";
const TOKEN = "tok_routine_parity_0123456789abcdef";
const iso = (deltaMs) => new Date(Date.now() + deltaMs).toISOString();
const KEY_RE = /^[A-Za-z0-9_-]{8,64}$/;

function makeCx() {
  const after = [];
  const cx = {
    notified: 0,
    after,
    notify() { this.notified += 1; },
    stop_propagation() {},
    focus_handle() { return { focused: false, focus() { this.focused = true; }, blur() {} }; },
    spawn(fn) { Promise.resolve().then(() => fn(cx)).catch(() => {}); },
    timer: { every: () => {}, after: (ms, fn) => { after.push({ ms, fn }); } },
    async flush() { for (let i = 0; i < 16; i += 1) await new Promise((r) => setTimeout(r, 0)); },
  };
  return cx;
}

function byId(node, id) {
  if (!node || typeof node !== "object") return null;
  if (node.nodeId === id) return node;
  for (const c of node.items || []) {
    const f = byId(c, id);
    if (f) return f;
  }
  return null;
}

function findAll(node, pred, out = []) {
  if (!node || typeof node !== "object") return out;
  if (pred(node)) out.push(node);
  for (const c of node.items || []) findAll(c, pred, out);
  return out;
}

function texts(node, out = []) {
  if (typeof node === "string" || typeof node === "number") { out.push(String(node)); return out.join(" "); }
  if (!node || typeof node !== "object") return out.join(" ");
  for (const c of node.items || []) texts(c, out);
  return out.join(" ");
}

function click(tree, id, cx) {
  const n = byId(tree, id);
  assert.ok(n, `missing #${id}`);
  assert.equal(typeof n.handlers.click, "function", `#${id} is not clickable`);
  n.handlers.click({}, cx);
}

/**
 * Nesting depth of bordered *containers* (cards r10, callouts r12, group lists). Dither's hairline
 * grammar puts 1px hairlines on controls (r <= 8 buttons / option rows / inputs / tags, 999px chips)
 * and on square marks (<= 24px keycaps, status dots) inside a card; those never count as boxes.
 */
function borderDepth(node, d = 0) {
  if (!node || typeof node !== "object") return d;
  const p = node.props || {};
  const mark = typeof p.size === "number" && p.size <= 24;
  const control = typeof p.rounded === "number" && (p.rounded <= 8 || p.rounded >= 999);
  const here = d + (p.border_1 && !mark && !control ? 1 : 0);
  let m = here;
  for (const c of node.items || []) m = Math.max(m, borderDepth(c, here));
  return m;
}

function assertScaleSizes(tree, label) {
  const ts = ui.typeScale();
  const allowed = new Set([ts.title, ts.subject, ts.heading, ts.body, ts.cardTitle, ts.code, ts.sub, ts.pill]);
  for (const n of findAll(tree, (x) => typeof x.props?.text_size === "number")) {
    assert.ok(allowed.has(n.props.text_size), `${label}: text_size ${n.props.text_size} is not a typeScale() step`);
  }
}

function setStage(child) {
  const walk = (n) => {
    if (!n || typeof n !== "object") return;
    // Deck shows the Mission block beside the always-mounted terminals; Terminals hides it.
    if (n.id === "triage-steer") n.hidden = child !== "triage";
    for (const c of n.children || []) walk(c);
  };
  walk(h.layoutTree);
}

const WORKSPACES = [{ id: "product", label: "Product" }, { id: "ops", label: "Ops" }, { id: "data_eng", label: "Data Eng" }];
const SLOTS = [
  { id: "sun_1730", cron: "30 17 * * 0", label: "Sun 5:30 PM" },
  { id: "sun_1800", cron: "0 18 * * 0", label: "Sun 6:00 PM" },
  { id: "mon_0800", cron: "0 8 * * 1", label: "Mon 8:00 AM" },
];

function presetRows() {
  return [
    {
      id: "balance-deck-curate", owner: "steer", mode: "routine", schedule: "0 18 * * 0", timezone: "UTC", skill: "balance-deck-curate",
      enabled: true, status: "scheduled", next_run_at: iso(5 * 3600e3), last_run_at: null, kind: "cli_skill", has_preflight: true,
      script_name: "desk_d.py", template: "", on_change: false, max_minutes: null, preset: true, title: "Balance Deck Curator",
      subtitle: "Refreshes homescreen cards from your votes", slot: "sun_1800", slot_label: "Sun 6:00 PM", cadence: "Weekly",
      preflight: "desk_d.py balance-deck-stats --preflight", status_line: "3 votes this week, 1 hidden · next run proposes 1 refresh", would_skip: false,
    },
    {
      id: "stale-queue-sweep", owner: "steer", mode: "routine", schedule: "0 8 * * 1", timezone: "UTC", skill: "stale-queue-sweep",
      enabled: false, status: "disabled", next_run_at: null, last_run_at: null, kind: "cli_skill", has_preflight: true,
      script_name: "desk_d.py", preset: true, title: "Stale Queue Sweep", subtitle: "Bundles items untouched 7+ days",
      slot: "mon_0800", slot_label: "Mon 8:00 AM", cadence: "Weekly", preflight: "desk_d.py stale-queue-stats --days 7 --preflight",
      status_line: "Nothing older than 7 days today, so it would skip", would_skip: true,
    },
  ];
}

function routineRows() {
  return [
    { id: "nightly-review", owner: "product", mode: "routine", schedule: "0 0 * * *", timezone: "UTC", skill: "daily-architect-review", enabled: true,
      status: "scheduled", next_run_at: iso(2 * 3600e3), last_run_at: iso(-22 * 3600e3), kind: "cli_skill", has_preflight: true,
      script_name: "collect_merged_prs.py", template: "claude", on_change: false, max_minutes: 20 },
    { id: "release-watch", owner: "ops", mode: "watch", schedule: "*/30 * * * *", timezone: "UTC", skill: "", enabled: true, status: "quiet",
      next_run_at: iso(600e3), last_run_at: iso(-1200e3), kind: "watch", has_preflight: false, script_name: "release_watch.py", on_change: true },
    { id: "weekly-digest", owner: "product", mode: "routine", schedule: "0 16 * * 5", timezone: "UTC", skill: "weekly-digest", enabled: false,
      status: "disabled", next_run_at: null, last_run_at: null, kind: "skill", has_preflight: false },
    { id: "ingest-check", owner: "data_eng", mode: "routine", schedule: "15 6 * * *", timezone: "UTC", skill: "ingest-check", enabled: true,
      status: "timeout", next_run_at: iso(3600e3), last_run_at: iso(-3600e3), kind: "skill" },
  ];
}

const SKILL_MD = [
  "# Daily review",
  "",
  "Read every PR merged since the last run.",
  "",
  "- Summarize the risky changes",
  "- Propose one follow-up fix",
  "",
  "```bash",
  "steer ask --owner product",
  "steer show --remote",
  "```",
  "",
  "> Never merge anything yourself.",
].join("\n");

function systemPayload({ withRoutines = true, withPresets = true, grouped = false } = {}) {
  const p = {
    level: "ok",
    collected_at: iso(-30e3),
    machine: { host: "box-01", uptime_days: 9 },
    fleet: [],
    pulse: [],
    tiles: [
      { id: "pool-codex", group: "capacity", source: "local", label: "Codex", value: "27%", pct: 27, level: "ok" },
      { id: "memory", group: "host", source: "local", label: "Memory", value: "71%", pct: 71, level: "ok" },
      { id: "routine-nightly-review", group: "routines", source: "local", label: "Nightly Review", value: "00:00", level: "ok" },
    ],
  };
  if (withRoutines) {
    if (grouped) {
      const rows = routineRows();
      p.routine_groups = ["product", "ops", "data_eng"].map((owner) => ({ owner, routines: rows.filter((r) => r.owner === owner).map(({ owner: _o, ...rest }) => rest) }));
    } else {
      p.routines = routineRows();
    }
  }
  if (withPresets) {
    p.routine_presets = presetRows();
    p.routine_preset_slots = SLOTS;
  }
  return p;
}

/** Boot a Steer view against a scripted server; `routes` may return { status, body } or a Promise of it. */
async function boot(role, { payload = systemPayload(), routes = null, detail = null } = {}) {
  h.files.set(auth.configFilePath(), JSON.stringify({ url: BASE, demo: true, poll_ms: 8000 }));
  const calls = [];
  const server = { presets: (payload.routine_presets || []).map((p) => ({ ...p })) };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || "GET";
    const p = String(url).slice(BASE.length);
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ method, path: p, url: String(url), body, headers: { ...(opts.headers || {}) } });
    let out = routes ? await routes(method, p, body, server) : null;
    if (!out) {
      if (p === "/api/state") out = { body: { config: { workspaces: WORKSPACES }, items: [], parked_actions: [], waiting: [], snoozed: [] } };
      else if (p === "/api/config") out = { body: { workspaces: WORKSPACES } };
      else if (p.startsWith("/api/system")) out = { body: { ...payload, routine_presets: server.presets.map((x) => ({ ...x })) } };
      else if (method === "PUT" && p.startsWith("/api/routine-presets/")) {
        const id = decodeURIComponent(p.slice("/api/routine-presets/".length));
        const row = server.presets.find((x) => x.id === id);
        Object.assign(row, body);
        if (body.slot) Object.assign(row, { slot_label: SLOTS.find((s) => s.id === body.slot).label, schedule: SLOTS.find((s) => s.id === body.slot).cron });
        out = { body: { ok: true, presets: server.presets.map((x) => ({ ...x })), slots: SLOTS, preset: { ...row } } };
      } else if (p.startsWith("/api/routine/")) {
        const [owner, id] = p.slice("/api/routine/".length).split("/").map(decodeURIComponent);
        const base = [...routineRows(), ...server.presets].find((r) => r.owner === owner && r.id === id);
        out = base ? { body: { ...base, ...(detail || { skill_status: "ok", skill_markdown: SKILL_MD, skill_description: "Reviews yesterday's merges.", skill_truncated: false }) } } : { status: 404, body: { error: "not found" } };
      } else out = { body: { ok: true } };
    }
    const status = out.status || 200;
    return { ok: status < 400, status, headers: new Headers(), json: async () => out.body };
  };
  const cx = makeCx();
  const mod = new SteerMod();
  mod.init({ role, bare: role === "drawer" }, cx);
  await cx.flush();
  return { mod, cx, calls, server };
}

const FOLDS = ["pb:product", "pb:ops", "pb:data_eng", "pb-built-in:steer"];

async function bootPlaybooks({ folded = false, ...opts } = {}) {
  h.reset();
  setStage("triage");
  const booted = await boot("mission", opts);
  if (!folded) for (const key of FOLDS) booted.mod.system.openTiles.add(key);
  booted.mod.setMissionView("playbooks", booted.cx);
  await booted.cx.flush();
  return booted;
}

const routeCalls = (calls, re) => calls.filter((c) => re.test(c.path));

// ---- 1. API client -----------------------------------------------------------------------------

test("RP-1. api.js: routine detail + preset PUT routes, headers, URL encoding and traversal rejection", async () => {
  const seen = [];
  globalThis.fetch = async (url, opts = {}) => {
    seen.push({ url: String(url), method: opts.method || "GET", headers: { ...(opts.headers || {}) }, body: opts.body ?? null });
    return { ok: true, status: 200, json: async () => ({ ok: true, presets: [] }) };
  };
  await api.getRoutineDetail(`${BASE}/`, TOKEN, "product", "nightly-review");
  await api.getRoutineDetail(BASE, TOKEN, "data_eng", "v1.2_x-y");
  assert.deepEqual(seen.map((s) => [s.method, s.url]), [
    ["GET", `${BASE}/api/routine/product/nightly-review`],
    ["GET", `${BASE}/api/routine/data_eng/v1.2_x-y`],
  ]);
  assert.equal(seen[0].headers.Authorization, `Bearer ${TOKEN}`);
  assert.equal(seen[0].headers["Content-Type"], undefined, "GET sends no body type");
  for (const s of seen) assert.ok(!s.url.includes(TOKEN), "the token never rides in a URL");

  // Traversal and malformed references never reach fetch().
  seen.length = 0;
  for (const [owner, id] of [
    ["", "x"], ["product", ""], ["..", "x"], ["product", ".."], ["product", "a..b"], ["../ops", "x"], ["product", "a/b"],
    ["Product", "x"], ["product", "X"], ["product", "%2e%2e"], ["product", ".hidden"], [null, "x"], ["product", 7], ["p".repeat(33), "x"],
  ]) {
    await assert.rejects(api.getRoutineDetail(BASE, TOKEN, owner, id), /Invalid routine/, `${owner}/${id}`);
    assert.equal(api.isRoutineRef(owner, id), false);
  }
  assert.equal(seen.length, 0, "rejected references make zero requests");

  // PUT /api/routine-presets/<id>: exact body, Idempotency-Key, X-Requested-With, bearer auth.
  await api.putRoutinePreset(BASE, TOKEN, "balance-deck-curate", { enabled: false }, "key_ABC-12345678");
  await api.putRoutinePreset(BASE, TOKEN, "evenings-back", { slot: "mon_0800" }, "key_ABC-87654321");
  assert.equal(seen.length, 2);
  assert.equal(seen[0].method, "PUT");
  assert.equal(seen[0].url, `${BASE}/api/routine-presets/balance-deck-curate`);
  assert.deepEqual(JSON.parse(seen[0].body), { enabled: false });
  assert.deepEqual(JSON.parse(seen[1].body), { slot: "mon_0800" });
  assert.equal(seen[0].headers["Idempotency-Key"], "key_ABC-12345678");
  assert.equal(seen[0].headers["X-Requested-With"], "XMLHttpRequest");
  assert.equal(seen[0].headers["Content-Type"], "application/json");
  assert.equal(seen[0].headers.Authorization, `Bearer ${TOKEN}`);
  seen.length = 0;
  for (const [id, body, key] of [
    ["../balance", { enabled: true }, "key_ABC-12345678"], ["Balance", { enabled: true }, "key_ABC-12345678"], ["", { enabled: true }, "key_ABC-12345678"],
    ["balance-deck-curate", {}, "key_ABC-12345678"], ["balance-deck-curate", { enabled: "yes" }, "key_ABC-12345678"],
    ["balance-deck-curate", { cron: "* * * * *" }, "key_ABC-12345678"], ["balance-deck-curate", { enabled: true, command: "rm" }, "key_ABC-12345678"],
    ["balance-deck-curate", { slot: "../x" }, "key_ABC-12345678"], ["balance-deck-curate", [true], "key_ABC-12345678"],
    ["balance-deck-curate", { enabled: true }, "short"], ["balance-deck-curate", { enabled: true }, ""], ["balance-deck-curate", { enabled: true }, "bad key with spaces"],
  ]) {
    await assert.rejects(api.putRoutinePreset(BASE, TOKEN, id, body, key), /Invalid/, `${id} ${JSON.stringify(body)} ${key}`);
  }
  assert.equal(seen.length, 0, "rejected preset writes make zero requests");

  // Client methods delegate with a fresh, server-valid key per write.
  const client = api.createClient({ url: BASE, token: TOKEN });
  await client.getRoutineDetail("ops", "release-watch");
  await client.putRoutinePreset("balance-deck-curate", { enabled: true });
  await client.putRoutinePreset("balance-deck-curate", { enabled: false });
  assert.equal(seen[0].url, `${BASE}/api/routine/ops/release-watch`);
  const k1 = seen[1].headers["Idempotency-Key"];
  const k2 = seen[2].headers["Idempotency-Key"];
  assert.match(k1, KEY_RE);
  assert.match(k2, KEY_RE);
  assert.notEqual(k1, k2, "every write gets its own key");
  for (const r of [() => 0, () => 0.9999999, () => NaN, Math.random]) assert.match(api.newIdempotencyKey(r), KEY_RE);

  // Universal Undo: a preset entry inverts through the same PUT.
  assert.ok(undo.UNDO_KINDS.includes("preset"));
  assert.equal(undo.makeUndoEntry("preset", { presetId: "../x", patch: { enabled: true } }), null);
  assert.equal(undo.makeUndoEntry("preset", { presetId: "balance-deck-curate", patch: { cron: "x" } }), null);
  const entry = undo.makeUndoEntry("preset", { presetId: "balance-deck-curate", patch: { enabled: true }, label: "Balance Deck Curator off" });
  assert.deepEqual(entry, { kind: "preset", code: "balance-deck-curate", presetId: "balance-deck-curate", patch: { enabled: true }, label: "Balance Deck Curator off" });
  seen.length = 0;
  const res = await undo.runUndo(client, entry);
  assert.equal(res.ok, true);
  assert.deepEqual(res.data, { ok: true, presets: [] });
  assert.equal(seen[0].method, "PUT");
  assert.deepEqual(JSON.parse(seen[0].body), { enabled: true });
});

// ---- 2. Rows -----------------------------------------------------------------------------------

test("RP-2. Playbooks: one hairline list of workspaces, then built-in playbooks; render() never fetches", async () => {
  const { mod, cx, calls } = await bootPlaybooks();
  const before = calls.length;
  const tree = mod.render(cx);
  mod.render(cx);
  assert.equal(calls.length, before, "render() never fetches");
  assert.match(texts(byId(tree, "sys-playbooks-h")), /^PLAYBOOKS · 6$/, "Machine's Playbooks heading counts presets + routines");
  assert.equal(byId(tree, "sys-tile-local-routine-nightly-review"), null, "routine tiles give way to rows");
  assert.equal(byId(tree, "sys-teams"), null, "teams live on Agents");

  assert.equal(texts(byId(tree, "sys-pb-counts")), "3 run on a schedule · 1 is off");
  const order = findAll(tree, (n) => /^sys-(pb-filters|presets|routine-list)$/.test(n.nodeId || "")).map((n) => n.nodeId);
  assert.deepEqual(order, ["sys-pb-filters", "sys-routine-list", "sys-presets"], "filters, what the workspaces run, then the built-ins");
  const card = byId(tree, "sys-presets");
  assert.equal(card.props.border_1, true, "one hairline card");
  assert.equal(borderDepth(card), 1, "rows inside never add a second box");
  const [face, r0, r1] = card.items;
  assert.equal(texts(face), "Built-in playbooks 1 on · 1 off · optional extras from Steer");
  assert.equal(r0.nodeId, "sys-preset-balance-deck-curate");
  assert.equal(r1.props.border_t, 1, "hairline divider between rows");
  assert.match(texts(r0), /Balance Deck Curator Weekly · Sun 6:00 PM( UTC)? On/);
  assert.match(texts(r1), /Stale Queue Sweep .*Off · would run Mon 8:00 AM/);
  const on = byId(tree, "sys-preset-toggle-balance-deck-curate");
  const off = byId(tree, "sys-preset-toggle-stale-queue-sweep");
  assert.equal(texts(on), "On");
  assert.equal(texts(off), "Off");
  assert.equal(on.props.min_h, 28, "toggle hit height");
  assert.notEqual(on.props.bg, off.props.bg, "On and Off read differently");
  assert.ok(on.items.some((n) => n.props?.size === 7 && n.props.bg), "On = filled violet dot");
  assert.ok(off.items.some((n) => n.props?.size === 7 && n.props.border_1), "Off = hollow ring");

  // Workspace groups in configured order, hairline rows, state dots and last-run labels.
  const ids = findAll(tree, (n) => typeof n.nodeId === "string" && /^sys-routine-group-/.test(n.nodeId)).map((n) => n.nodeId);
  assert.deepEqual(ids, ["sys-routine-group-product", "sys-routine-group-ops", "sys-routine-group-data_eng"]);
  assert.match(texts(byId(tree, "sys-routine-face-product")), /^Product 2 playbooks · 1 off · next in 1h$/);
  const product = byId(tree, "sys-routine-group-product");
  assert.equal(product.props.border_t, undefined, "first workspace: no divider");
  assert.equal(byId(tree, "sys-routine-group-ops").props.border_t, 1);
  assert.equal(borderDepth(byId(tree, "sys-routine-list")), 1);
  assert.deepEqual(product.items.map((n) => n.nodeId), ["sys-routine-face-product", "sys-routine-product-nightly-review", "sys-routine-product-weekly-digest"]);
  assert.match(texts(product.items[1]), /^Nightly Review Daily · 12:00 AM( UTC)? · in 1h ran 22h ago$/);
  assert.match(texts(product.items[2]), /^Weekly Digest Off$/);
  assert.match(texts(byId(tree, "sys-routine-data_eng-ingest-check")), /Timed out/);
  assert.match(texts(byId(tree, "sys-routine-ops-release-watch")), /Every 30 min · in \d+m ran 20m ago/);
  assertScaleSizes(tree, "playbook rows");
  await mod.close(cx);

  // routine_groups[] compat and presets-only servers.
  const grouped = await bootPlaybooks({ payload: systemPayload({ grouped: true }) });
  const gt = grouped.mod.render(grouped.cx);
  assert.ok(byId(gt, "sys-routine-ops-release-watch"), "routine_groups[] rows inherit the group owner");
  assert.ok(byId(gt, "sys-routine-group-data_eng"));
  await grouped.mod.close(grouped.cx);
  const presetsOnly = await bootPlaybooks({ payload: (() => { const p = systemPayload({ withRoutines: false }); p.tiles = p.tiles.filter((x) => x.group !== "routines"); return p; })() });
  const pt = presetsOnly.mod.render(presetsOnly.cx);
  assert.ok(byId(pt, "sys-presets"), "presets show with no workspace playbooks");
  assert.equal(byId(pt, "sys-routine-group-product"), null);
  await presetsOnly.mod.close(presetsOnly.cx);
  // Older servers (no routines[] / routine_presets[]) keep the read-only Routines tiles.
  const legacy = await bootPlaybooks({ payload: systemPayload({ withRoutines: false, withPresets: false }) });
  const lt = legacy.mod.render(legacy.cx);
  assert.ok(byId(lt, "sys-tile-local-routine-nightly-review"));
  assert.equal(byId(lt, "sys-presets"), null);
  await legacy.mod.close(legacy.cx);

  // Fleet › Agents never shows routines or presets (teams + working only); Machine holds them.
  const live = await bootPlaybooks();
  live.mod.setMissionView("agents", live.cx);
  const lv = live.mod.render(live.cx);
  for (const id of ["sys-routines", "sys-presets", "sys-presets-sec", "sys-tiles-routines", "sys-pb-filters", "sys-routine-group-product", "sys-vitals-band"]) {
    assert.equal(byId(lv, id), null, `Agents has no #${id}`);
  }
  live.mod.setMissionView("machine", live.cx);
  const mv = live.mod.render(live.cx);
  for (const id of ["sys-vitals-band", "sys-presets", "sys-pb-filters"]) assert.ok(byId(mv, id), `Machine has #${id}`);
  await live.mod.close(live.cx);
});

test("RP-2b. Folded: one line per workspace; only what needs a look stays out; a tap opens and folds", async () => {
  const { mod, cx } = await bootPlaybooks({ folded: true });
  const rowIds = (t2) => findAll(t2, (n) => /^sys-(routine-(product|ops|data_eng)|preset)-/.test(n.nodeId || "") && n.handlers.click && !/audit|toggle/.test(n.nodeId)).map((n) => n.nodeId);
  let tree = mod.render(cx);
  const shown = rowIds(tree).filter((id) => !/fix/.test(id));
  assert.ok(shown.includes("sys-routine-data_eng-ingest-check"), "the failing playbook shows");
  for (const id of ["sys-routine-product-nightly-review", "sys-routine-ops-release-watch", "sys-preset-balance-deck-curate"]) assert.equal(byId(tree, id), null, `${id} is folded`);
  assert.match(texts(byId(tree, "sys-routine-face-data_eng")), /1 playbook · 1 needs a look/);
  click(tree, "sys-routine-face-product", cx);
  click(tree, "sys-presets-face", cx);
  tree = mod.render(cx);
  assert.ok(byId(tree, "sys-routine-product-nightly-review"));
  assert.ok(byId(tree, "sys-preset-balance-deck-curate"));
  click(tree, "sys-routine-face-product", cx);
  assert.equal(byId(mod.render(cx), "sys-routine-product-nightly-review"), null);
  await mod.close(cx);
});

// ---- 3. Preset switch --------------------------------------------------------------------------

test("RP-3. Preset switch: optimistic flip, PUT with Idempotency-Key, 12s Undo through the universal bar", async () => {
  const { mod, cx, calls, server } = await bootPlaybooks();
  let tree = mod.render(cx);
  click(tree, "sys-preset-toggle-balance-deck-curate", cx);
  assert.equal(mod.system.inspector, null, "the switch never opens the inspector");
  tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-preset-toggle-balance-deck-curate")), "Off", "optimistic flip before the server answers");
  assert.equal(byId(tree, "sys-preset-toggle-balance-deck-curate").props.opacity, 0.55, "busy while saving");
  assert.equal(byId(tree, "sys-preset-toggle-balance-deck-curate").handlers.click, undefined, "a busy switch takes no second tap");
  await cx.flush();
  const puts = routeCalls(calls, /^\/api\/routine-presets\//);
  assert.equal(puts.length, 1);
  assert.equal(puts[0].method, "PUT");
  assert.equal(puts[0].path, "/api/routine-presets/balance-deck-curate");
  assert.deepEqual(puts[0].body, { enabled: false });
  assert.match(puts[0].headers["Idempotency-Key"], KEY_RE);
  assert.equal(puts[0].headers["X-Requested-With"], "XMLHttpRequest");
  assert.equal(server.presets[0].enabled, false);
  assert.equal(mod.system.presetPending.size, 0);
  assert.equal(mod.system.data.routine_presets[0].enabled, false, "server list adopted");
  assert.deepEqual(
    { kind: mod.undoEntry.kind, patch: mod.undoEntry.patch, label: mod.undoEntry.label },
    { kind: "preset", patch: { enabled: true }, label: "Balance Deck Curator off" },
  );
  assert.ok(cx.after.some((a) => a.ms === undo.UNDO_WINDOW_MS), "12s window");
  tree = mod.render(cx);
  assert.match(texts(byId(tree, "steer-undo-bar")), /Balance Deck Curator off/);
  assert.equal(texts(byId(tree, "sys-preset-toggle-balance-deck-curate")), "Off");

  click(tree, "steer-undo-btn", cx);
  assert.equal(mod.undoEntry, null);
  assert.equal(texts(byId(mod.render(cx), "sys-preset-toggle-balance-deck-curate")), "On", "Undo is optimistic too");
  await cx.flush();
  const puts2 = routeCalls(calls, /^\/api\/routine-presets\//);
  assert.equal(puts2.length, 2);
  assert.deepEqual(puts2[1].body, { enabled: true });
  assert.notEqual(puts2[1].headers["Idempotency-Key"], puts[0].headers["Idempotency-Key"]);
  assert.equal(server.presets[0].enabled, true);
  assert.equal(mod.system.data.routine_presets[0].enabled, true);
  assert.equal(mod.undoEntry, null, "undoing an undo offers no second Undo");

  // Turning one on names its slot.
  click(mod.render(cx), "sys-preset-toggle-stale-queue-sweep", cx);
  await cx.flush();
  assert.equal(mod.undoEntry.label, "Stale Queue Sweep on · Mon 8:00 AM");
  await mod.close(cx);
});

test("RP-4. Preset failures roll back: a refused PUT or a failed Undo restores the last saved state", async () => {
  let fail = true;
  const { mod, cx, calls } = await bootPlaybooks({
    routes: (m, p) => (m === "PUT" && fail ? { status: 503, body: { error: "busy, try again" } } : null),
  });
  click(mod.render(cx), "sys-preset-toggle-balance-deck-curate", cx);
  assert.equal(texts(byId(mod.render(cx), "sys-preset-toggle-balance-deck-curate")), "Off");
  await cx.flush();
  assert.equal(routeCalls(calls, /^\/api\/routine-presets\//).length, 1);
  assert.equal(texts(byId(mod.render(cx), "sys-preset-toggle-balance-deck-curate")), "On", "rolled back");
  assert.match(mod.error, /Balance Deck Curator not saved: busy, try again/);
  assert.equal(mod.undoEntry, null, "nothing to undo after a failure");
  assert.equal(mod.system.presetPending.size, 0, "switch usable again");

  // Save succeeds, then the Undo PUT fails: the saved state stays.
  fail = false;
  mod.error = "";
  click(mod.render(cx), "sys-preset-toggle-balance-deck-curate", cx);
  await cx.flush();
  assert.equal(mod.undoEntry.kind, "preset");
  fail = true;
  click(mod.render(cx), "steer-undo-btn", cx);
  await cx.flush();
  assert.equal(texts(byId(mod.render(cx), "sys-preset-toggle-balance-deck-curate")), "Off", "failed Undo rolls back to the saved Off");
  assert.match(mod.error, /not saved/);

  // An auth failure goes to Setup, never a raw token echo.
  fail = false;
  const authBoot = await bootPlaybooks({ routes: (m) => (m === "PUT" ? { status: 401, body: { error: "unauthorized" } } : null) });
  click(authBoot.mod.render(authBoot.cx), "sys-preset-toggle-balance-deck-curate", authBoot.cx);
  await authBoot.cx.flush();
  assert.equal(authBoot.mod.showSetup, true);
  assert.equal(texts(byId(authBoot.mod.render(authBoot.cx), "sys-preset-toggle-balance-deck-curate") || {}), "", "setup replaces the view");
  await authBoot.mod.close(authBoot.cx);
  await mod.close(cx);
});

test("RP-5. A System poll that started before a preset save never overwrites the saved list", async () => {
  let release = null;
  let hold = false;
  const { mod, cx, server } = await bootPlaybooks({
    routes: (m, p, _b, srv) => {
      if (!hold || !p.startsWith("/api/system")) return null;
      const stale = { ...systemPayload(), routine_presets: srv.presets.map((x) => ({ ...x })) };
      return new Promise((resolve) => { release = () => resolve({ body: stale }); });
    },
  });
  hold = true;
  mod.system.loading = false;
  mod.loadSystem(cx, { refresh: true });
  await cx.flush();
  assert.equal(typeof release, "function", "poll in flight with the pre-save list");
  hold = false;
  click(mod.render(cx), "sys-preset-toggle-balance-deck-curate", cx);
  await cx.flush();
  assert.equal(server.presets[0].enabled, false);
  release();
  await cx.flush();
  assert.equal(mod.system.data.routine_presets[0].enabled, false, "stale poll kept the saved preset");
  assert.equal(texts(byId(mod.render(cx), "sys-preset-toggle-balance-deck-curate")), "Off");
  await mod.close(cx);
});

// ---- 4. Inspector ------------------------------------------------------------------------------

test("RP-6. Routine Inspector: fetch on click only, unboxed INSTRUCTIONS prose, vertical pipeline rail, hairline facts", async () => {
  const { mod, cx, calls } = await bootPlaybooks();
  let tree = mod.render(cx);
  const before = routeCalls(calls, /^\/api\/routine\//).length;
  for (let i = 0; i < 3; i += 1) mod.render(cx);
  assert.equal(routeCalls(calls, /^\/api\/routine\//).length, before, "no detail fetch from render()");
  click(tree, "sys-routine-product-nightly-review", cx);
  tree = mod.render(cx);
  assert.match(texts(byId(tree, "sys-routine-insp-instr")), /Loading instructions…/);
  await cx.flush();
  assert.deepEqual(routeCalls(calls, /^\/api\/routine\//).map((c) => c.path), ["/api/routine/product/nightly-review"], "the click handler fetches once");
  const n = calls.length;
  tree = mod.render(cx);
  mod.render(cx);
  assert.equal(calls.length, n, "render() after load stays pure");

  const insp = byId(tree, "sys-routine-insp");
  assert.ok(insp);
  assert.equal(byId(tree, "sys-presets"), null, "the inspector replaces the Playbooks view");
  assert.match(texts(byId(tree, "sys-routine-insp-back")), /← Back/);
  assert.equal(texts(byId(tree, "sys-routine-insp-title")), "Nightly Review");
  assert.match(texts(byId(tree, "sys-routine-insp-meta")), /Product .*Active .*Script \+ agent/);
  assert.ok(byId(tree, "sys-routine-insp-status").items.some((x) => x.props?.size === 7 && x.props.bg), "status dot (ok = filled)");
  assert.equal(byId(tree, "sys-routine-insp-toggle"), null, "workspace routines have no preset switch");

  // Pipeline: a vertical rail of dots + 1px line, no boxes.
  const pipe = byId(tree, "sys-routine-insp-pipe");
  assert.equal(pipe.items.length, 4);
  assert.match(texts(pipe), /SCHEDULE .*CLI PREFLIGHT collect_merged_prs\.py .*SKILL\.MD daily-architect-review .*STEER CARD Product/);
  const rail0 = pipe.items[0].items[0];
  assert.equal(rail0.items[0].props.size, 7, "rail dot");
  assert.equal(rail0.items[1].props.w, 1, "rail line");
  assert.equal(pipe.items[3].items[0].items.length, 1, "the last step has no trailing line");

  // Facts: hairline rows (border_t), never boxes.
  const facts = byId(tree, "sys-routine-insp-facts");
  assert.deepEqual(facts.items.map((f) => f.nodeId), ["sys-routine-fact-cadence", "sys-routine-fact-schedule", "sys-routine-fact-runner", "sys-routine-fact-last", "sys-routine-fact-delivery"]);
  for (const f of facts.items) {
    assert.equal(f.props.border_t, 1);
    assert.equal(f.props.border_1, undefined);
  }
  assert.match(texts(byId(tree, "sys-routine-fact-schedule")), /Next in 1h .*0 0 \* \* \* · UTC/);
  assert.match(texts(byId(tree, "sys-routine-fact-runner")), /Script \+ agent · claude · max 20 min/);
  assert.match(texts(byId(tree, "sys-routine-fact-last")), /22h ago/);
  assert.match(texts(byId(tree, "sys-routine-fact-delivery")), /Steer card to Product/);

  // INSTRUCTIONS · <skill>/SKILL.md, then headings, bullets and code lines directly on the page.
  const instr = byId(tree, "sys-routine-insp-instr");
  assert.match(texts(instr.items[0]), /INSTRUCTIONS · daily-architect-review\/SKILL\.md/);
  assert.match(texts(byId(tree, "sys-routine-insp-desc")), /Reviews yesterday's merges\./);
  const prose = byId(tree, "sys-routine-insp-prose");
  const proseText = texts(prose);
  for (const line of ["Daily review", "Read every PR merged", "• Summarize the risky changes", "Propose one follow-up fix", "steer ask --owner product", "steer show --remote", "Never merge anything yourself."]) {
    assert.ok(proseText.includes(line), `prose shows ${line}`);
  }
  assert.equal(borderDepth(insp), 0, "ZERO boxes in the inspector (status rings are glyphs)");
  assert.equal(findAll(insp, (x) => x.props?.overflow_y_scrollbar || x.props?.overflow_y_scroll).length, 0, "no nested scroll box");
  assert.equal(findAll(insp, (x) => typeof x.props?.max_h === "number").length, 0, "no clipped prose box");
  assertScaleSizes(tree, "inspector");

  // Back (and Esc) return to the Playbooks rows.
  click(tree, "sys-routine-insp-back", cx);
  assert.equal(mod.system.inspector, null);
  tree = mod.render(cx);
  assert.ok(byId(tree, "sys-presets"));
  click(tree, "sys-routine-product-nightly-review", cx);
  await cx.flush();
  assert.equal(mod.handleEscape(cx), true);
  assert.equal(mod.system.inspector, null, "Esc closes the inspector");
  click(mod.render(cx), "sys-routine-product-nightly-review", cx);
  mod.setMissionView("deck", cx);
  assert.equal(mod.system.inspector, null, "leaving Playbooks closes it");
  await mod.close(cx);
});

test("RP-7b. HS431 snapshot playbook: summary from the row, no SKILL.md fetch, stale note", async () => {
  const payload = systemPayload();
  const snap = { id: "morning-brief", owner: "data_eng", mode: "routine", schedule: "0 7 * * *", timezone: "UTC", skill: "shop-brief", enabled: true,
    status: "done", next_run_at: null, last_run_at: iso(-3600e3), kind: "cli_skill", has_preflight: true, script_name: "collect_orders.py",
    source: "snapshot", summary: "Reads overnight orders and sends one card.", snapshot_stale: false, title: "Morning brief" };
  payload.routines.push(snap, { ...snap, id: "stale-one", summary: "", snapshot_stale: true });
  const env = await bootPlaybooks({ payload });
  click(env.mod.render(env.cx), "sys-routine-data_eng-morning-brief", env.cx);
  await env.cx.flush();
  assert.equal(routeCalls(env.calls, /^\/api\/routine\//).length, 0, "no cross-account SKILL.md fetch");
  let tree = env.mod.render(env.cx);
  const instr = texts(byId(tree, "sys-routine-insp-instr"));
  assert.match(instr, /WHAT IT CHECKS .*Reads overnight orders and sends one card\. .*Its instructions live in Data Eng's own account/);
  assert.doesNotMatch(instr, /SKILL\.md isn't readable|Loading instructions|Couldn't load/);
  assert.equal(byId(tree, "sys-routine-insp-stale"), null);
  assert.match(texts(byId(tree, "sys-routine-insp-pipe")), /collect_orders\.py/);
  click(tree, "sys-routine-insp-back", env.cx);
  click(env.mod.render(env.cx), "sys-routine-data_eng-stale-one", env.cx);
  await env.cx.flush();
  tree = env.mod.render(env.cx);
  assert.match(texts(byId(tree, "sys-routine-insp-stale")), /Snapshot is stale/);
  assert.equal(byId(tree, "sys-routine-insp-summary"), null, "no empty summary line");
  await env.mod.close(env.cx);
});

test("RP-7. Inspector states: missing skill, no skill, fetch error + Retry, watches (no fetch), stale responses", async () => {
  const unavailable = await bootPlaybooks({ detail: { skill_status: "unavailable", skill_markdown: null, skill_description: "", skill_truncated: false } });
  click(unavailable.mod.render(unavailable.cx), "sys-routine-product-nightly-review", unavailable.cx);
  await unavailable.cx.flush();
  let tree = unavailable.mod.render(unavailable.cx);
  assert.match(texts(byId(tree, "sys-routine-insp-instr-empty")), /SKILL\.md isn't readable on this host\./);
  assert.equal(byId(tree, "sys-routine-insp-prose"), null);
  await unavailable.mod.close(unavailable.cx);

  const none = await bootPlaybooks({ detail: { skill_status: "none", skill_markdown: null } });
  click(none.mod.render(none.cx), "sys-routine-product-weekly-digest", none.cx);
  await none.cx.flush();
  tree = none.mod.render(none.cx);
  assert.match(texts(byId(tree, "sys-routine-insp-instr-empty")), /No skill is attached to this routine\./);
  assert.match(texts(byId(tree, "sys-routine-insp-meta")), /Off/);
  await none.mod.close(none.cx);

  const truncated = await bootPlaybooks({ detail: { skill_status: "ok", skill_markdown: "Short body.", skill_truncated: true } });
  click(truncated.mod.render(truncated.cx), "sys-routine-product-nightly-review", truncated.cx);
  await truncated.cx.flush();
  assert.match(texts(byId(truncated.mod.render(truncated.cx), "sys-routine-insp-instr")), /first 32 KB/);
  await truncated.mod.close(truncated.cx);

  let failing = true;
  const err = await bootPlaybooks({ routes: (m, p) => (failing && p.startsWith("/api/routine/") ? { status: 500, body: { error: "boom" } } : null) });
  click(err.mod.render(err.cx), "sys-routine-product-nightly-review", err.cx);
  await err.cx.flush();
  tree = err.mod.render(err.cx);
  assert.match(texts(byId(tree, "sys-routine-insp-instr")), /Couldn't load the instructions\./);
  failing = false;
  click(tree, "sys-routine-insp-retry", err.cx);
  await err.cx.flush();
  assert.equal(routeCalls(err.calls, /^\/api\/routine\//).length, 2, "Retry refetches from its handler");
  assert.ok(byId(err.mod.render(err.cx), "sys-routine-insp-prose"));
  await err.mod.close(err.cx);

  const watch = await bootPlaybooks();
  click(watch.mod.render(watch.cx), "sys-routine-ops-release-watch", watch.cx);
  await watch.cx.flush();
  assert.equal(routeCalls(watch.calls, /^\/api\/routine\//).length, 0, "watches carry no SKILL.md: no fetch");
  tree = watch.mod.render(watch.cx);
  assert.match(texts(byId(tree, "sys-routine-insp-instr")), /WHAT IT CHECKS .*release_watch\.py .*0 tokens/);
  assert.match(texts(byId(tree, "sys-routine-insp-pipe")), /SCRIPT release_watch\.py .*EVENT on change/);

  // Opening B before A answers: A's late response is ignored.
  click(tree, "sys-routine-insp-back", watch.cx);
  tree = watch.mod.render(watch.cx);
  click(tree, "sys-routine-product-nightly-review", watch.cx);
  click(tree, "sys-routine-data_eng-ingest-check", watch.cx);
  await watch.cx.flush();
  assert.equal(watch.mod.system.inspector.id, "ingest-check");
  assert.equal(watch.mod.system.inspector.detail.id, "ingest-check");
  assert.match(texts(byId(watch.mod.render(watch.cx), "sys-routine-insp-meta")), /Data Eng .*Needs care/);
  await watch.mod.close(watch.cx);
});

test("RP-8. Preset inspector: live switch in the header, slot picker saves with 12s Undo", async () => {
  const { mod, cx, calls } = await bootPlaybooks();
  click(mod.render(cx), "sys-preset-balance-deck-curate", cx);
  await cx.flush();
  assert.deepEqual(routeCalls(calls, /^\/api\/routine\//).map((c) => c.path), ["/api/routine/steer/balance-deck-curate"]);
  let tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-routine-insp-title")), "Balance Deck Curator");
  assert.match(texts(byId(tree, "sys-routine-insp-meta")), /Built-in playbook .*Active/);
  assert.equal(texts(byId(tree, "sys-routine-insp-toggle")), "On");
  assert.match(texts(byId(tree, "sys-routine-insp-status-line")), /3 votes this week/);
  assert.equal(byId(tree, "sys-routine-insp-steer"), null, "presets have no quick-steer chips");
  assert.match(texts(byId(tree, "sys-routine-insp-pipe")), /CLI PREFLIGHT desk_d\.py balance-deck-stats --preflight .*STEER CARD 1 at most/);
  assert.match(texts(byId(tree, "sys-routine-fact-cadence")), /Weekly/);
  assert.match(texts(byId(tree, "sys-routine-fact-delivery")), /At most 1 Steer card per run/);

  const slots = byId(tree, "sys-routine-insp-slots");
  assert.deepEqual(slots.items.map((s) => s.nodeId), SLOTS.map((s) => `sys-routine-insp-slot-${s.id}`));
  const sel = byId(tree, "sys-routine-insp-slot-sun_1800");
  assert.equal(sel.props.bg, THEME.foreground, "selected slot in ink");
  assert.equal(sel.handlers.click, undefined, "the current slot is not a button");
  assert.ok(sel.props.min_h >= 28);

  click(tree, "sys-routine-insp-slot-mon_0800", cx);
  tree = mod.render(cx);
  assert.match(texts(byId(tree, "sys-routine-fact-schedule")), /0 8 \* \* 1/, "optimistic slot + cron");
  assert.equal(byId(tree, "sys-routine-insp-slot-sun_1730").props.opacity, 0.55, "slots wait for the save");
  await cx.flush();
  const puts = routeCalls(calls, /^\/api\/routine-presets\//);
  assert.equal(puts.length, 1);
  assert.deepEqual(puts[0].body, { slot: "mon_0800" });
  assert.match(puts[0].headers["Idempotency-Key"], KEY_RE);
  assert.deepEqual({ label: mod.undoEntry.label, patch: mod.undoEntry.patch }, { label: "Balance Deck Curator · Mon 8:00 AM", patch: { slot: "sun_1800" } });
  tree = mod.render(cx);
  assert.equal(byId(tree, "sys-routine-insp-slot-mon_0800").props.bg, THEME.foreground);
  click(tree, "steer-undo-btn", cx);
  await cx.flush();
  assert.deepEqual(routeCalls(calls, /^\/api\/routine-presets\//)[1].body, { slot: "sun_1800" });
  assert.equal(byId(mod.render(cx), "sys-routine-insp-slot-sun_1800").props.bg, THEME.foreground, "Undo restored the slot");

  // The header switch is the same live switch.
  click(mod.render(cx), "sys-routine-insp-toggle", cx);
  await cx.flush();
  tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-routine-insp-toggle")), "Off");
  assert.match(texts(byId(tree, "sys-routine-insp-meta")), /Off/);
  assert.match(texts(byId(tree, "sys-routine-fact-schedule")), /No next run/);
  assert.ok(mod.system.inspector, "the switch keeps the inspector open");
  await mod.close(cx);
});

test("RP-9. Quick-steer chips reuse the same-owner-only routine prefill flow and send nothing", async () => {
  const { mod, cx, calls } = await bootPlaybooks();
  click(mod.render(cx), "sys-routine-product-nightly-review", cx);
  await cx.flush();
  let tree = mod.render(cx);
  const steer = byId(tree, "sys-routine-insp-steer");
  assert.match(texts(steer), /Run now .*Change time .*Pause .*Edit instructions/);
  assert.match(texts(steer), /Pre-fills Quick Dump for Product\. Nothing is sent until you submit\./);
  h.overlayCalls = [];
  click(tree, "sys-routine-chip-run", cx);
  click(tree, "sys-routine-chip-edit", cx);
  const opens = h.overlayCalls.map((o) => o.props);
  assert.deepEqual(opens, [
    { role: "dump", owner: "product", prefill: "Routine nightly-review (daily-architect-review): Run it once now and tell me what it found." },
    { role: "dump", owner: "product", prefill: "Routine nightly-review (daily-architect-review): Edit the SKILL.md instructions: " },
  ]);
  assert.equal(calls.filter((c) => c.method === "POST").length, 0, "a chip never sends");

  // The Quick Dump side keeps the existing guard: foreign / unset drafts are never merged into.
  const prefill = opens[0].prefill;
  assert.deepEqual(core.planComposerPrefill({ currentText: "ops draft", currentOwner: "ops", targetOwner: "product", prefill, validOwners: ["product", "ops"] }), { ok: false, reason: "draft-conflict" });
  assert.deepEqual(core.planComposerPrefill({ currentText: "my note", currentOwner: "", targetOwner: "product", prefill, validOwners: ["product", "ops"] }), { ok: false, reason: "draft-conflict" });
  assert.equal(core.planComposerPrefill({ currentText: "", targetOwner: "product", prefill, validOwners: ["product", "ops"] }).text, prefill);

  // A paused routine offers Enable instead of Pause; a watch edits what it checks.
  click(byId(tree, "sys-routine-insp-back") ? tree : mod.render(cx), "sys-routine-insp-back", cx);
  click(mod.render(cx), "sys-routine-product-weekly-digest", cx);
  tree = mod.render(cx);
  assert.ok(byId(tree, "sys-routine-chip-enable"));
  assert.equal(byId(tree, "sys-routine-chip-pause"), null);
  click(tree, "sys-routine-insp-back", cx);
  click(mod.render(cx), "sys-routine-ops-release-watch", cx);
  h.overlayCalls = [];
  click(mod.render(cx), "sys-routine-chip-edit", cx);
  assert.equal(h.overlayCalls[0].props.prefill, "Routine release-watch (watch): Change what the watch checks: ");

  // An owner the prefill flow cannot address safely gets no chips at all (never a dead button).
  click(mod.render(cx), "sys-routine-insp-back", cx);
  click(mod.render(cx), "sys-routine-data_eng-ingest-check", cx);
  tree = mod.render(cx);
  assert.equal(byId(tree, "sys-routine-insp-steer"), null);
  assert.equal(routines.routineSteerAction({ id: "x", owner: "data_eng", skill: "s" }, "Run"), null);
  assert.equal(routines.routineSteerAction({ id: "x", owner: "steer", preset: true }, "Run"), null);
  await mod.close(cx);
});

test("RP-10. Drawer: rows and inspector run full width inside the drawer and Esc returns to Machine's Playbooks", async () => {
  h.reset();
  setStage("terminals");
  (function show(n) {
    if (!n || typeof n !== "object") return;
    if (n.id === "panel") n.hidden = false;
    if (n.id === "panel-body") n.active = "steer-drawer";
    for (const c of n.children || []) show(c);
  })(h.layoutTree);
  const { mod, cx, calls } = await boot("drawer");
  mod.setMissionView("playbooks", cx);
  for (const key of FOLDS) mod.system.openTiles.add(key);
  await cx.flush();
  let tree = mod.render(cx);
  assert.ok(byId(tree, "sys-presets"));
  assert.equal(byId(tree, "sys-seg-bar"), null, "no bottom tab bar (the top bar picks the job)");
  click(tree, "sys-routine-product-nightly-review", cx);
  await cx.flush();
  tree = mod.render(cx);
  assert.equal(byId(tree, "sys-routine-insp").props.px, 0, "drawer: full width");
  assert.equal(byId(tree, "sys-seg-bar"), null, "still no bottom bar inside the inspector");
  assert.ok(byId(tree, "sys-routine-insp-prose"));
  assert.equal(routeCalls(calls, /^\/api\/routine\//).length, 1);
  assert.equal(mod.handleEscape(cx), true);
  assert.equal(mod.system.inspector, null);
  click(mod.render(cx), "sys-routine-product-nightly-review", cx);
  // The top bar's Agents job (nav open_view agents) moves the drawer off Machine and closes the inspector.
  mod.setMissionView("agents", cx);
  assert.equal(mod.system.inspector, null, "leaving Machine closes it");
  await mod.close(cx);
});

test("RP-11. Static hygiene: routines.js renders with typeScale() only, no stored cx, no network in render paths", () => {
  const src = fs.readFileSync(path.join(MOD_DIR, "routines.js"), "utf8");
  const code = src.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
  assert.equal(/\.text_size\(\s*[0-9]/.test(code), false);
  assert.equal(/\bthis\.cx\b|\.cx\s*=/.test(code), false, "never keeps a cx");
  assert.equal(/\bfetch\s*\(/.test(code), false, "network only through api.js");
  assert.equal(/\.child\(\s*null\s*\)/.test(code), false);
  // Render functions never call the network-starting handlers directly (only inside on_click closures).
  const renders = [...code.matchAll(/function (render\w+)\([^)]*\)\s*\{([\s\S]*?)\n\}/g)];
  assert.ok(renders.length >= 8);
  for (const [, name, body] of renders) {
    const outside = body.replace(/on_click\(\([^)]*\)\s*=>\s*(?:\{[\s\S]*?\}|[^\n]*?)\)/g, "").replace(/onClick:\s*\([^)]*\)\s*=>\s*[^\n]*/g, "");
    assert.equal(/\b(?:loadRoutineDetail|openRoutineInspector|savePreset|togglePreset|changePresetSlot|undoPreset)\(/.test(outside), false, `${name} starts work outside a handler`);
  }
  const sys = fs.readFileSync(path.join(MOD_DIR, "system.js"), "utf8");
  assert.match(sys, /from "\.\/routines\.js"/);
});

// ---- On-demand playbooks (Catch Up) + Scheduled / On demand filters ------------------------------

function onDemandPayload() {
  const p = systemPayload();
  p.routines = [
    ...p.routines,
    { id: "catch-up", owner: "product", mode: "routine", schedule: "", timezone: "UTC", skill: "catch-up", enabled: true, status: "on-demand",
      next_run_at: null, last_run_at: iso(-3 * 3600e3), kind: "skill", has_preflight: false, template: "claude-writer", max_minutes: 15,
      trigger: "on-demand", trigger_label: "Catch me up button" },
    { id: "catch-up", owner: "ops", mode: "routine", schedule: "", timezone: "UTC", skill: "catch-up", enabled: true, status: "on-demand",
      next_run_at: null, last_run_at: null, kind: "skill", trigger: "on-demand", trigger_label: "" },
  ];
  return p;
}

test("RP-12. Playbooks groups mix on-demand Catch Up (first) with scheduled rows; filter toggles narrow them", async () => {
  const { mod, cx } = await bootPlaybooks({ payload: onDemandPayload() });
  let tree = mod.render(cx);
  assert.match(texts(byId(tree, "sys-playbooks-h")), /PLAYBOOKS · 8 · 2 ON DEMAND/);
  const product = byId(tree, "sys-routine-group-product");
  assert.deepEqual(product.items.map((n) => n.nodeId), ["sys-routine-face-product", "sys-routine-product-catch-up", "sys-routine-product-nightly-review", "sys-routine-product-weekly-digest"], "on demand leads its workspace");
  assert.match(texts(product.items[0]), /^Product 3 playbooks · 1 off/);
  assert.equal(texts(byId(tree, "sys-routine-product-catch-up")), "Catch Up Runs when you ask ran 3h ago");
  assert.equal(texts(byId(tree, "sys-routine-ops-catch-up")), "Catch Up Runs when you ask not run yet");
  assert.ok(borderDepth(tree) <= 1);
  assertScaleSizes(tree, "on-demand rows");

  // Filters: none pressed = all. On demand alone hides presets + scheduled rows.
  const pressed = (t2, id) => byId(t2, id).props.bg === THEME.foreground;
  assert.equal(pressed(tree, "sys-pb-filter-scheduled") || pressed(tree, "sys-pb-filter-on-demand"), false);
  click(tree, "sys-pb-filter-on-demand", cx);
  tree = mod.render(cx);
  assert.deepEqual(mod.system.playbookFilter, { scheduled: false, onDemand: true });
  assert.ok(pressed(tree, "sys-pb-filter-on-demand"));
  assert.equal(byId(tree, "sys-presets"), null, "presets are scheduled: hidden under On demand alone");
  assert.deepEqual(byId(tree, "sys-routine-group-product").items.map((n) => n.nodeId), ["sys-routine-face-product", "sys-routine-product-catch-up"], "one filter pressed: matches are open");
  assert.equal(byId(tree, "sys-routine-group-data_eng"), null, "a group the filter empties drops");
  // Both pressed reads as all.
  click(tree, "sys-pb-filter-scheduled", cx);
  tree = mod.render(cx);
  assert.ok(byId(tree, "sys-presets"));
  assert.equal(byId(tree, "sys-routine-group-product").items.length, 4);
  // Scheduled alone: presets stay pinned, Catch Up hides.
  click(tree, "sys-pb-filter-on-demand", cx);
  tree = mod.render(cx);
  assert.deepEqual(mod.system.playbookFilter, { scheduled: true, onDemand: false });
  assert.ok(byId(tree, "sys-presets"), "built-ins are scheduled");
  assert.equal(byId(tree, "sys-routine-product-catch-up"), null);
  assert.ok(byId(tree, "sys-routine-product-nightly-review"));
  await mod.close(cx);
});

test("RP-13b. HS431 snapshot Catch Up: Run now pre-fills Quick Dump to its owner; no catch-up POST ever", async () => {
  const payload = systemPayload();
  payload.routines.push({ id: "catch-up", owner: "ops", mode: "routine", schedule: "", timezone: "UTC", skill: "catch-up", enabled: true,
    status: "on-demand", next_run_at: null, last_run_at: null, kind: "skill", has_preflight: false, trigger: "on-demand",
    trigger_label: "Catch me up button", source: "snapshot", summary: "Rolls up the peer account.", snapshot_stale: false });
  const { mod, cx, calls } = await bootPlaybooks({ payload });
  const snap = payload.routines.at(-1);
  const chips = core.routineChips(snap);
  assert.deepEqual(chips.map((c) => c.id), ["run", "edit", "source"]);
  assert.ok(chips.every((c) => !c.catchup && c.text), "snapshot chips are prefill-only");
  click(mod.render(cx), "sys-routine-ops-catch-up", cx);
  await cx.flush();
  let tree = mod.render(cx);
  assert.doesNotMatch(texts(byId(tree, "sys-routine-insp-steer")), /asks .* for its catch-up/);
  for (const id of ["run", "edit", "source"]) {
    h.overlayCalls = [];
    click(tree, `sys-routine-chip-${id}`, cx);
    await cx.flush();
    assert.equal(h.overlayCalls.length, 1, `${id} opens Quick Dump`);
    assert.equal(h.overlayCalls[0].props.role, "dump");
    assert.equal(h.overlayCalls[0].props.owner, "ops");
    tree = mod.render(cx);
  }
  assert.equal(h.overlayCalls[0].props.prefill, "Routine catch-up (catch-up): Also check this source: ");
  assert.equal(routines.runCatchupPlaybook(mod, snap, cx), false, "the guard refuses a snapshot row too");
  assert.deepEqual(routeCalls(calls, /catchup/).filter((c) => c.method === "POST"), [], "no catch-up POST");
  await mod.close(cx);
});

test("RP-13. On-demand inspector: On demand pill, TRIGGER step, no schedule facts, no Change time; Run now requests the catch-up", async () => {
  const { mod, cx, calls } = await bootPlaybooks({ payload: onDemandPayload() });
  click(mod.render(cx), "sys-routine-product-catch-up", cx);
  await cx.flush();
  let tree = mod.render(cx);
  assert.ok(byId(tree, "sys-routine-insp-on-demand"), "On demand pill in the header");
  assert.equal(byId(tree, "sys-routine-insp-on-demand").props.border_1, undefined);
  const pipe = byId(tree, "sys-routine-insp-pipe");
  assert.match(texts(pipe.items[0]), /^TRIGGER Catch me up button$/);
  assert.doesNotMatch(texts(pipe), /SCHEDULE/);
  const facts = byId(tree, "sys-routine-insp-facts").items.map((f) => f.nodeId);
  assert.deepEqual(facts, ["sys-routine-fact-trigger", "sys-routine-fact-runner", "sys-routine-fact-last", "sys-routine-fact-delivery"], "no cadence / schedule / next run");
  const steer = byId(tree, "sys-routine-insp-steer");
  assert.match(texts(steer), /Run now .*Edit instructions .*Add a source/);
  assert.equal(byId(tree, "sys-routine-chip-time"), null, "no Change time on demand");
  assert.match(texts(byId(tree, "sys-routine-insp-instr").items[0]), /INSTRUCTIONS · catch-up\/SKILL\.md/);
  assert.equal(borderDepth(byId(tree, "sys-routine-insp")), 0, "still unboxed");
  assertScaleSizes(tree, "on-demand inspector");

  // Edit / Add a source still only pre-fill Quick Dump.
  h.overlayCalls = [];
  click(tree, "sys-routine-chip-source", cx);
  assert.deepEqual(h.overlayCalls.map((o) => o.props), [{ role: "dump", owner: "product", prefill: "Routine catch-up (catch-up): Also check this source: " }]);
  // Run now = the Catch me up request (one POST), then the shared cooldown disables it.
  h.overlayCalls = [];
  click(tree, "sys-routine-chip-run", cx);
  await cx.flush();
  assert.equal(h.overlayCalls.length, 0, "Run now opens no dialog");
  assert.deepEqual(calls.filter((c) => c.method === "POST").map((c) => c.path), ["/api/workspace/product/catchup"]);
  mod.catchupCooldowns = { product: new Date(Date.now() + 600e3).toISOString() };
  tree = mod.render(cx);
  const run = byId(tree, "sys-routine-chip-run");
  assert.match(texts(run), /Requested/);
  assert.equal(routines.runCatchupPlaybook(mod, mod.system.inspector.routine, cx), false, "cooling down: nothing sent");
  assert.equal(calls.filter((c) => c.method === "POST").length, 1);
  // Only a catch-up playbook wires Run now to the catch-up request.
  assert.equal(routines.runCatchupPlaybook(mod, { id: "nightly-review", owner: "product", trigger: "schedule" }, cx), false);
  const otherRun = core.routineChips({ id: "other", owner: "ops", trigger: "on-demand", enabled: true })[0];
  assert.equal(otherRun.id, "run");
  assert.equal(otherRun.catchup, undefined);
  await mod.close(cx);
});

test("Host pressure and watchdog render in native Playbooks with thresholds and external ownership", async () => {
  const payload = systemPayload();
  const guard = { id: "host-pressure", owner: "steer", preset: true, kind: "watch", mode: "watch",
    title: "Host pressure watch", subtitle: "Wakes System only after sustained pressure", profile: "server", enabled: true, cadence: "Every minute", schedule: "* * * * *",
    status: "scheduled", slot_label: "Every minute", skill: "", script_name: "steer host-pressure", on_change: true,
    status_line: "2 samples in a row · 30 min cooldown · asks an agent first", guard_details: "RAM available < 8% · memory full PSI > 30%" };
  payload.routine_presets.push(guard, { ...guard, id: "off-host-watchdog", title: "Off-host outage watchdog", read_only: true,
    profile: undefined, status_line: "Last heartbeat 1 min ago", guard_details: "Managed externally" });
  const { mod, cx, calls } = await bootPlaybooks({ payload });
  let tree = mod.render(cx);
  assert.match(texts(byId(tree, "sys-preset-host-pressure")), /server/);
  assert.match(texts(byId(tree, "sys-preset-off-host-watchdog")), /Last heartbeat 1 min ago/);
  const before = calls.length;
  assert.equal(byId(tree, "sys-preset-toggle-off-host-watchdog").handlers.click, undefined);
  assert.equal(calls.length, before);
  click(tree, "sys-preset-host-pressure", cx);
  await cx.flush();
  tree = mod.render(cx);
  assert.match(texts(byId(tree, "sys-routine-insp-facts")), /RAM available < 8%/);
  assert.equal(byId(tree, "sys-routine-slot-picker"), null);
  await mod.close(cx);
});
