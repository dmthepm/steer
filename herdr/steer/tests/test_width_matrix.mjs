// Width × pane regression matrix for the Herdr Steer shell. Boots the real mods/steer modules
// (Mission Control and the drawer) through the same GPUI / Herdr mocks as test_v04_parity.mjs,
// fires every on_size_change handler at each logical width, and checks the reflow contract:
//   1. Workspace-pill room never shrinks as Mission widens (no breakpoint cliff), pills that don't
//      fit sit behind a visible `+N`, and nothing in the sub-header overflows its row.
//   2. No view tab (Live | Playbooks last) is clipped, down to a 340px Mission at a 16px terminal font.
//   3. Live columns and expanded tiles stay >= 140px wide at every Mission / drawer width; the Live
//      vitals band keeps both columns and every host meter label + value.
//   4. The rail grows proportionally (264..380), Detail never narrows as Mission widens, and the
//      Detail content measure caps at 760px.
//   5. A 1280px window with the sidebar and the terminal peek stays 2-pane.
//   6. The existing invariants hold at every width: border depth <= 1, typeScale()-only text sizes,
//      and no .child(null) (the mock throws).
//   7. Playbooks (Steer presets + workspace rows) and the Routine Inspector hold the same
//      invariants at every Mission and drawer width; the inspector's prose measure caps at 760px,
//      and render() never fetches (GET /api/routine/... starts from the row click only).
// Text widths are estimated independently of the mod (0.58 em per glyph; the mod budgets 0.6).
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

// Theme intentionally gives accent === ansi12 (both blue!) like dark Herdr themes so
// semanticColors() MUST distinguish Decision (neutral foreground ink) from Action (cobalt ansi12).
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
    this.badgeCalls = [];
    this.sharedStore = Object.create(null);
    this.overlayCalls = [];
    this.layoutTree = structuredClone(LAYOUT);
    this.propsValue = {};
    this.spacesList = [];
    this.agentsList = [];
    this.terminalsList = [];
    this.focusedState = null;
    this.pendingCommands = [];
    this.zoom = 1;
    this.fontSize = 14;
    this.layoutOpts = {};
    this.execCalls = [];
    this.execHandler = null;
    this.ls = new Map();
    this.lsWrites = [];
  },
};
h.reset();
globalThis.__V04__ = h;
globalThis.localStorage = {
  getItem: (k) => (h.ls.has(k) ? h.ls.get(k) : null),
  setItem: (k, v) => { h.lsWrites.push([k, String(v)]); h.ls.set(k, String(v)); },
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
  node.on_mouse_down = (b, fn) => {
    node.handlers.mouse_down = fn;
    if (b === "right") node.handlers.right_mouse_down = fn;
    return proxy;
  };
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
export const InputState = { new(o = {}) { let v = String(o.value ?? ""); return { value: () => v, set_value(n) { v = String(n ?? ""); }, focus() {}, blur() {}, release() { this.released = true; } }; } };
export const TextareaState = { new(o = {}) { let v = String(o.value ?? ""); return { value: () => v, set_value(n) { v = String(n ?? ""); }, focus() {}, blur() {}, release() { this.released = true; } }; } };
export const Input = { new(state) { return __makeEl("Input", { state }); } };
export const Textarea = { new(state) { return __makeEl("Textarea", { state }); } };
`;

const MOCK_HERDR = `
const h = globalThis.__V04__;
export const theme = () => (${JSON.stringify(THEME)});
export const settings = () => ({ dark: true, zoom: h.zoom, font_size: h.fontSize });
export const window = () => h.windowState;
export const checking = () => h.checking;
export const home = () => "/tmp/steer-v04-home";
export const appHome = () => "/tmp/steer-v04-app";
export const props = () => h.propsValue;
export const layout = () => h.layoutTree;
export const layoutOptions = () => h.layoutOpts;
export const spaces = () => h.spacesList;
export const agents = () => h.agentsList;
export const terminals = () => h.terminalsList;
export const focused = () => h.focusedState;
export const shared = (k) => (Object.prototype.hasOwnProperty.call(h.sharedStore, k) ? h.sharedStore[k] : null);
export const setShared = (k, v) => { if (v === null) delete h.sharedStore[k]; else h.sharedStore[k] = v; };
export const setBadge = (t) => { h.badgeCalls.push(t); };
export const notify = (o) => { h.notifyCalls.push(o); };
export const run = (c, a = {}) => { h.runCalls.push([c, a]); };
export const openOverlay = (o) => { h.overlayCalls.push(o); return "ov-1"; };
export const closeOverlay = () => {};
export const nextCommand = () => new Promise((resolve) => { h.pendingCommands.push(resolve); });
export const readTextFile = async (p) => { if (!h.files.has(p)) throw new Error("ENOENT"); return h.files.get(p); };
export const writeTextFile = async (p, text) => { h.files.set(p, text); };
export const exec = async (cmd, args = [], opts = {}) => {
  h.execCalls.push({ cmd, args: [...args], opts });
  if (typeof h.execHandler === "function") return h.execHandler(cmd, args, opts);
  return { code: 0, stdout: "", stderr: "" };
};
export const knownAgents = async () => [];
`;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "gpui-kit" || specifier === "gpui-base" || specifier === "herdr") {
      return { url: `mock-wm:///${specifier}`, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url === "mock-wm:///gpui-kit") return { format: "module", source: MOCK_KIT, shortCircuit: true };
    if (url === "mock-wm:///gpui-base") return { format: "module", source: MOCK_BASE, shortCircuit: true };
    if (url === "mock-wm:///herdr") return { format: "module", source: MOCK_HERDR, shortCircuit: true };
    return nextLoad(url, context);
  },
});

const SteerMod = (await import(path.join(MOD_DIR, "main.js"))).default;
const ui = await import(path.join(MOD_DIR, "ui.js"));
const mission = await import(path.join(MOD_DIR, "mission.js"));
const cards = await import(path.join(MOD_DIR, "cards.js"));
const auth = await import(path.join(MOD_DIR, "auth.js"));
const core = await import(path.join(MOD_DIR, "steer_core.js"));
const tabsMod = await import(path.join(STEER_ROOT, "mods", "steer-tabs", "main.js"));
const SteerTabs = tabsMod.default;

const CHAR_K = 0.58;
const MISSION_WIDTHS = [340, 360, 420, 520, 560, 599, 600, 640, 759, 760, 900, 1200, 1280, 1440, 1680];
const DRAWER_WIDTHS = [280, 340, 380, 520, 640];
const MIN_TILE_PX = 140;
const isoAgo = (ms) => new Date(Date.now() - ms).toISOString();
const BASE = "http://127.0.0.1:8765";

function makeCx() {
  const after = [];
  const cx = {
    notified: 0,
    after,
    notify() { this.notified += 1; },
    stop_propagation() {},
    focus_handle() {
      return { focused: false, focus() { this.focused = true; }, blur() { this.focused = false; } };
    },
    spawn(fn) { Promise.resolve().then(() => fn(cx)).catch(() => {}); },
    timer: { every: () => {}, after: (ms, fn) => { after.push({ ms, fn }); } },
    async flush() {
      for (let i = 0; i < 16; i += 1) await new Promise((r) => setTimeout(r, 0));
    },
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

function parentOf(root, target) {
  for (const c of root?.items || []) {
    if (c === target) return root;
    const p = typeof c === "object" ? parentOf(c, target) : null;
    if (p) return p;
  }
  return null;
}

function texts(node, out = []) {
  if (typeof node === "string" || typeof node === "number") { out.push(String(node)); return out.join(" "); }
  if (!node || typeof node !== "object") return out.join(" ");
  for (const c of node.items || []) texts(c, out);
  return out.join(" ");
}

/** Intrinsic width (px) of a mock node: fixed w / size, else padding + border + children + gaps. */
function est(n, inherited = 14) {
  if (typeof n === "string" || typeof n === "number") return String(n).length * inherited * CHAR_K;
  if (!n || typeof n !== "object") return 0;
  const p = n.props || {};
  if (p.flex_1 === true) return 0;
  const size = typeof p.text_size === "number" ? p.text_size : inherited;
  if (typeof p.w === "number") return p.w;
  if (typeof p.size === "number") return p.size;
  const pad = (typeof p.px === "number" ? p.px * 2 : typeof p.p === "number" ? p.p * 2 : 0) + (p.pl || 0) + (p.pr || 0);
  const border = p.border_1 ? 2 : 0;
  const kids = n.items || [];
  const gap = typeof p.gap === "number" ? p.gap : 0;
  const inner = n.tag === "v_flex"
    ? Math.max(0, ...kids.map((c) => est(c, size)))
    : kids.reduce((s, c) => s + est(c, size), 0) + gap * Math.max(0, kids.length - 1);
  return inner + pad + border;
}

/** Content width of a flex row (its children + gaps), even when the row itself is flex_1. */
function contentWidth(row) {
  const kids = row.items || [];
  return kids.reduce((s, c) => s + est(c), 0) + (row.props.gap || 0) * Math.max(0, kids.length - 1);
}

/** Width a row's flexible child gets: row width minus padding, gaps and its other children. */
function roomFor(row, child, rowWidth) {
  const p = row.props || {};
  const others = row.items.filter((c) => c !== child).reduce((s, c) => s + est(c), 0);
  return rowWidth - (p.px || 0) * 2 - (p.gap || 0) * Math.max(0, row.items.length - 1) - others;
}

/** Nesting depth of bordered boxes; small status rings (<= 12px marks) are glyphs, not boxes. */
function borderDepth(node, d = 0) {
  if (!node || typeof node !== "object") return d;
  const mark = typeof node.props?.size === "number" && node.props.size <= 12;
  const here = d + (node.props?.border_1 && !mark ? 1 : 0);
  let m = here;
  for (const c of node.items || []) m = Math.max(m, borderDepth(c, here));
  return m;
}

function assertScaleSizes(tree, label) {
  const ts = ui.typeScale();
  const allowed = new Set([ts.title, ts.heading, ts.body, ts.cardTitle, ts.code, ts.sub, ts.pill]);
  for (const n of findAll(tree, (x) => typeof x.props?.text_size === "number")) {
    assert.ok(allowed.has(n.props.text_size), `${label}: text_size ${n.props.text_size} is not a typeScale() step`);
  }
}

function setStage(child) {
  const walk = (n) => {
    if (!n || typeof n !== "object") return;
    if (n.id === "stage") n.active = child;
    for (const c of n.children || []) walk(c);
  };
  walk(h.layoutTree);
}

function layoutNode(tree, id) {
  if (!tree || typeof tree !== "object") return null;
  if (tree.id === id) return tree;
  for (const c of tree.children || []) {
    const f = layoutNode(c, id);
    if (f) return f;
  }
  return null;
}

const WORKSPACES = [
  { id: "product", label: "Product" }, { id: "ops", label: "Ops" },
  { id: "marketing", label: "Marketing Hub" }, { id: "infra", label: "Infra" },
];
const STATE = {
  config: { workspaces: WORKSPACES },
  items: [
    { code: "AL30", kind: "question", owner: "ops", subject: "Checkout 500 spike on /api/pay", created_at: isoAgo(8e3), alert_meta: { severity: "urgent", events: 42, users: 9, breakdown: { body: "Webhook retries are timing out after the deploy." } } },
    { code: "D10", kind: "question", owner: "product", subject: "Ship the edge cache to all regions?", created_at: isoAgo(6e4), options: [{ key: "A", label: "Ship now", recommended: true }, { key: "B", label: "Canary 10% first" }, { key: "C", label: "Hold a week" }], context: "## Why\nLatency p95 drops 38%.\n```bash\nsteer deploy --edge\n```" },
    { code: "A20", kind: "action", owner: "ops", subject: "Rotate the restricted API key", created_at: isoAgo(9e4), action_meta: { hint: "~4m", unblocks: "Deploy pipeline and webhook verification", steps: ["Open the dashboard", "Roll key", "Paste into vault"] } },
    { code: "D11", kind: "question", owner: "marketing", subject: "Approve the new landing hero?", created_at: isoAgo(2e5) },
    { code: "N40", kind: "notice", owner: "infra", subject: "Nightly backup verified (3.1 GB)", created_at: isoAgo(3e5) },
    { code: "A21", kind: "action", owner: "infra", subject: "Replace the UPS battery", created_at: isoAgo(4e5), action_meta: { hint: "15m", steps: ["Order", "Swap"] } },
  ],
  parked_actions: [{ code: "A55", kind: "action", owner: "ops", parked: true, subject: "Saved key audit", created_at: isoAgo(5e5) }],
  waiting: [{ code: "W1", kind: "dump", owner: "ops", subject: "Checking logs", waiting_since: isoAgo(5e3) }],
  snoozed: [],
  system: {
    level: "warn",
    collected_at: isoAgo(3e4),
    machine: { host: "box-01", label: "Workstation", uptime_days: 9, load: [0.4, 0.3, 0.2] },
    fleet: [
      { name: "product-orchestrator", owner: "product", role: "orchestrator", state: "working" },
      { name: "ops-lane", owner: "ops", role: "task", state: "blocked" },
      { name: "infra-orchestrator", owner: "infra", role: "orchestrator", state: "idle" },
    ],
    pulse: [{ owner: "product", state: "waiting_on_you", blocking_code: "D10" }, { owner: "ops", state: "moving" }],
    tiles: [
      { id: "pool-codex", group: "capacity", source: "local", label: "Codex", value: "27%", pct: 27, pace_pct: 40, level: "ok", detail: "Tank 1 at 81% · resets 4h" },
      { id: "pool-claude", group: "capacity", source: "local", label: "Claude", value: "82%", pct: 82, level: "warn", detail: "resets 3h" },
      { id: "memory", group: "host", source: "local", label: "Memory", value: "71%", pct: 71, level: "ok", detail: "9.5 GB free of 32" },
      { id: "pressure", group: "host", source: "local", label: "Pressure", value: "0.4", level: "ok", detail: "PSI some avg10" },
      { id: "disk-0", group: "host", source: "local", label: "Disk /", value: "61%", pct: 61, level: "ok", detail: "/" },
      { id: "routine-morning", group: "routines", source: "local", label: "Morning brief", value: "ok 06:00", level: "ok", detail: "CLI → Skill" },
      { id: "routine-nightly", group: "routines", source: "local", label: "Nightly review", value: "care", level: "warn", detail: "timeout" },
      { id: "routine-sweep", group: "routines", source: "local", label: "Error sweep", value: "off", level: "unknown", detail: "0-tok CLI" },
    ],
  },
};

async function bootMod(role, state) {
  h.files.set(auth.configFilePath(), JSON.stringify({ url: BASE, demo: true, poll_ms: 8000 }));
  globalThis.fetch = async (url) => {
    const p = String(url).slice(BASE.length);
    const ok = (body) => ({ ok: true, status: 200, headers: new Headers(), json: async () => body });
    if (p === "/api/state") return ok(state);
    if (p === "/api/config") return ok({ workspaces: state.config?.workspaces || [] });
    if (p.startsWith("/api/item/")) {
      const code = p.split("/").pop();
      const all = [...state.items, ...state.waiting, ...state.parked_actions];
      return ok(all.find((i) => i.code === code) || { code, kind: "question", owner: "product", subject: code });
    }
    if (p.startsWith("/api/system")) return ok(state.system);
    if (p.startsWith("/api/routine/") && state.routineDetail) return ok(state.routineDetail);
    return ok({ ok: true });
  };
  const cx = makeCx();
  const mod = new SteerMod();
  mod.init({ role, bare: role === "drawer" }, cx);
  await cx.flush();
  return { mod, cx };
}

/** Herdr fires on_size_change on every measured element; feed the same logical width to each. */
function sizeAll(tree, w, cx) {
  for (const n of findAll(tree, (x) => typeof x.handlers?.size === "function")) n.handlers.size({ width: w, height: 860 }, cx);
}

function settle(mod, cx, w) {
  let tree = mod.render(cx);
  for (let i = 0; i < 2; i += 1) {
    sizeAll(tree, w, cx);
    tree = mod.render(cx);
  }
  return tree;
}

/** Usable pill strip room: min(raw room, every pill's width), plus what is shown / hidden. */
function subheaderMetrics(tree, w, pillNeed) {
  const strip = byId(tree, "mission-pills");
  const sub = byId(tree, "mission-subheader");
  const row = parentOf(sub, strip) || sub;
  const raw = roomFor(row, strip, w);
  const shown = strip.items.filter((c) => c.nodeId !== "mission-pill-more");
  const more = byId(strip, "mission-pill-more");
  const hidden = more ? Number(texts(more).replace("+", "")) : 0;
  const content = contentWidth(strip);
  const tabs = byId(tree, "mission-view-tabs");
  const tabsRow = parentOf(sub, tabs);
  return {
    rows: sub.tag === "v_flex" ? 2 : 1,
    raw,
    usable: Math.min(raw, pillNeed),
    shown: shown.length,
    hidden,
    content,
    tabsNeed: est(tabs),
    tabsRoom: roomFor(tabsRow, tabs, w),
    tabsScroll: tabs.props.overflow_x_scroll === true,
  };
}

/** Every pill's strip width, measured from an unmeasured (all-pills) render. */
function fullPillNeed(mod, cx) {
  const saved = mod.missionWidth;
  mod.missionWidth = 0;
  const strip = byId(mod.render(cx), "mission-pills");
  mod.missionWidth = saved;
  return { need: contentWidth(strip), count: strip.items.length };
}

async function missionRender(mod, cx, w, view, { detail = false } = {}) {
  mod.compactDrillOpen = false;
  mod.setMissionView(view, cx);
  if (detail) {
    mod.openDetail("A20", cx);
    await cx.flush();
    mod.compactDrillOpen = true;
  } else if (view === "deck" || view === "actions") {
    mod.detailCode = null;
    mod.detailItem = null;
  }
  return settle(mod, cx, w);
}

async function bootMission() {
  h.reset();
  setStage("triage");
  h.agentsList = [{ address: "t2", tab_name: "Orchestrator", status: "idle", space: "s0" }];
  h.focusedState = { terminal: "t2", space: "s0" };
  const booted = await bootMod("mission", STATE);
  booted.mod.system.data = STATE.system;
  return booted;
}

function assertMonotonicPills(rows, label) {
  for (let i = 1; i < rows.length; i += 1) {
    const [a, b] = [rows[i - 1], rows[i]];
    assert.ok(b.m.usable >= a.m.usable, `${label}: pill room shrank ${a.w}->${b.w} (${a.m.usable} -> ${b.m.usable})`);
    assert.ok(b.m.shown >= a.m.shown, `${label}: fewer pills shown ${a.w}->${b.w} (${a.m.shown} -> ${b.m.shown})`);
  }
}

function assertSubheaderFits(m, w, total, label) {
  assert.ok(m.content <= m.raw + 0.5, `${label}@${w}: pills (${Math.round(m.content)}) overflow their room (${Math.round(m.raw)})`);
  assert.equal(m.shown + m.hidden, total, `${label}@${w}: every pill is either shown or counted in +N`);
  assert.ok(m.tabsNeed <= m.tabsRoom + 0.5, `${label}@${w}: view tabs need ${Math.round(m.tabsNeed)} of ${Math.round(m.tabsRoom)}`);
  assert.equal(m.tabsScroll, false, `${label}@${w}: tabs never fall back to a hidden scroll`);
}

/** The 2-column vitals band: each column keeps >= 1/2 of the band and every host row fits its column. */
function assertBandFits(tree, colW, label) {
  const band = byId(tree, "sys-vitals-band");
  assert.ok(band, `${label}: vitals band`);
  const half = (colW - 1) / 2;
  const host = byId(band, "sys-band-host");
  for (const row of host.items.filter((n) => /^sys-band-/.test(n.nodeId || ""))) {
    // label (36) + value box (40) + gaps; the meter takes what is left and may shrink to 0.
    const fixed = row.items.filter((c) => typeof c.props?.w === "number").reduce((acc, c) => acc + c.props.w, 0) + (row.props.gap || 0) * (row.items.length - 1);
    assert.ok(fixed <= half - host.props.p * 2, `${label}: ${row.nodeId} needs ${fixed}px of ${half - host.props.p * 2}`);
  }
  const value = byId(band, "sys-band-quota-value");
  if (value) assert.ok(est(value) <= half - 24, `${label}: quota value fits`);
}

test("WM-1. Mission Control width × pane matrix: tabs, pills, rail, Detail, Live and Playbooks at every width", async () => {
  const { mod, cx } = await bootMission();
  const { need, count } = fullPillNeed(mod, cx);
  assert.equal(count, 5, "All + 4 workspaces");
  assert.ok(need > 300, `all five pills need ~${Math.round(need)}px`);
  const deckRows = [];
  let prevDetail = 0;
  let prevRail = 0;
  for (const w of MISSION_WIDTHS) {
    const compact = w < mission.COMPACT_MISSION_PX;
    for (const [view, detail] of [["deck", false], ["deck", true], ["actions", false], ["activity", false], ["live", false], ["playbooks", false]]) {
      const label = `${view}${detail ? "+detail" : ""}@${w}`;
      const tree = await missionRender(mod, cx, w, view, { detail });
      assert.equal(mod.missionWidth, w);
      assertScaleSizes(tree, label);
      assert.ok(borderDepth(tree) <= 1, `${label}: border depth ${borderDepth(tree)} > 1`);
      const pills = view === "deck" ? { need, count } : fullPillNeed(mod, cx);
      const m = subheaderMetrics(tree, w, pills.need);
      assertSubheaderFits(m, w, pills.count, `${view}${detail ? "+detail" : ""}`);
      for (const tab of mission.MISSION_VIEWS) assert.ok(byId(tree, `mission-view-${tab.id}`), `${label}: ${tab.label} tab rendered`);
      if (view === "deck" && !detail) deckRows.push({ w, m });

      if (view === "deck" || view === "actions") {
        const compactId = view === "deck" ? "mission-deck-compact" : "mission-actions-compact";
        assert.equal(Boolean(byId(tree, compactId)), compact, `${label}: single-column only below ${mission.COMPACT_MISSION_PX}px`);
      }
      if (view === "activity") assert.equal(Boolean(byId(tree, "activity-compact")), compact, `${label}: Activity collapse line`);

      if (view === "deck" && !compact) {
        const rail = byId(tree, "mission-rail").props.w;
        const detailW = w - rail - mission.SPLITTER_PX;
        const proportional = Math.max(264, Math.min(380, Math.round(w * 0.28)));
        assert.equal(rail, Math.min(proportional, w - mission.DETAIL_MIN_PX - mission.SPLITTER_PX), `${label}: proportional rail`);
        assert.ok(rail >= prevRail, `${label}: rail never shrinks as Mission widens`);
        assert.ok(detailW >= prevDetail, `${label}: Detail narrowed ${prevDetail} -> ${detailW}`);
        assert.ok(detailW >= mission.DETAIL_MIN_PX, `${label}: Detail >= ${mission.DETAIL_MIN_PX}px at the collapse line`);
        prevRail = rail;
        prevDetail = detailW;
        if (w >= 1000) assert.ok(rail > 264 && rail <= 380, `${label}: rail grows with Mission (${rail})`);
      }
      if (view === "deck" && detail) {
        const body = byId(tree, "detail-body");
        assert.ok(body, `${label}: Detail rendered`);
        const paneW = compact ? w : w - byId(tree, "mission-rail").props.w - mission.SPLITTER_PX;
        const railPx = byId(tree, "detail-rail") ? 3 : 0;
        const measure = paneW - railPx - body.props.px * 2;
        assert.ok(measure <= cards.DETAIL_MEASURE_PX, `${label}: Detail measure ${measure} > ${cards.DETAIL_MEASURE_PX}`);
        assert.ok(measure >= Math.min(cards.DETAIL_MEASURE_PX - 1, paneW - railPx - 32), `${label}: Detail over-inset (${measure})`);
        const cta = byId(tree, "detail-cta");
        if (cta) assert.equal(cta.props.px, body.props.px, `${label}: CTA bar aligns with the Detail measure`);
        if (w >= 1280) assert.ok(body.props.px > 16, `${label}: wide Detail is centred, not stretched`);
      }
      if (view === "live") {
        const grid = byId(tree, "sys-grid");
        const cols = grid ? grid.items.length : 1;
        assert.equal(cols, w < 520 ? 1 : 2, `${label}: Live columns`);
        const colW = (w - 24 - 12 * (cols - 1)) / cols;
        assert.ok(colW >= MIN_TILE_PX, `${label}: Live column ${colW}px < ${MIN_TILE_PX}`);
        assertBandFits(tree, colW, label);
        for (const id of ["sys-routines", "sys-presets", "sys-tiles-routines"]) assert.equal(byId(tree, id), null, `${label}: no #${id} on Live`);
        // Expanded Capacity / Host tiles size their grid by column A, never under the tile floor.
        mod.system.openTiles.add("band:capacity");
        mod.system.openTiles.add("band:host");
        const open = settle(mod, cx, w);
        assert.ok(borderDepth(open) <= 1, `${label}+tiles: border depth ${borderDepth(open)}`);
        assertScaleSizes(open, `${label}+tiles`);
        const rowsOfTiles = findAll(open, (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId));
        assert.ok(rowsOfTiles.length >= 2, `${label}: expanded tile grids`);
        const tcols = rowsOfTiles[0].items.length;
        const tileW = (colW - 8 * (tcols - 1)) / tcols;
        assert.ok(tileW >= MIN_TILE_PX, `${label}: Live tile ${tileW}px < ${MIN_TILE_PX}`);
        mod.system.openTiles.delete("band:capacity");
        mod.system.openTiles.delete("band:host");
      }
      if (view === "playbooks") {
        assert.ok(byId(tree, "sys-pb-filters"), `${label}: filter toggles`);
        assert.ok(contentWidth(byId(tree, "sys-pb-filters")) <= w - 24, `${label}: both filter toggles fit one row`);
        // This server predates routines[]: Playbooks keeps the read-only Routines tiles.
        const rowsOfTiles = findAll(tree, (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId));
        assert.ok(rowsOfTiles.length, `${label}: routines tile grid rendered`);
        const cols = rowsOfTiles[0].items.length;
        assert.equal(cols, core.tileGridColumns("mission", w), `${label}: Playbooks tile columns`);
        const tileW = (w - 24 - 8 * (cols - 1)) / cols;
        assert.ok(tileW >= MIN_TILE_PX, `${label}: Playbooks tile ${tileW}px < ${MIN_TILE_PX}`);
        assert.equal(byId(tree, "sys-vitals-band"), null, `${label}: vitals live in Live`);
      }
    }
  }
  assertMonotonicPills(deckRows, "14px font");
  // The old 760px cliff: widening 759 -> 760 must not take pill room away.
  const at = (w) => deckRows.find((r) => r.w === w).m;
  assert.ok(at(760).usable >= at(759).usable);
  assert.equal(at(1680).hidden, 0, "a wide Mission shows every workspace pill");
  assert.ok(at(340).hidden > 0 && byId(await missionRender(mod, cx, 340, "deck"), "mission-pill-more"), "narrow Mission folds extra pills into +N");
  await mod.close(cx);
});

test("WM-2. 16px terminal font and a drifted pin: pill room stays monotonic, tabs and chrome never clip", async () => {
  const { mod, cx } = await bootMission();
  h.fontSize = 16;
  const big = fullPillNeed(mod, cx);
  const fontRows = [];
  for (const w of MISSION_WIDTHS) {
    const tree = await missionRender(mod, cx, w, "deck");
    assertScaleSizes(tree, `16px@${w}`);
    const m = subheaderMetrics(tree, w, big.need);
    assertSubheaderFits(m, w, big.count, "16px");
    fontRows.push({ w, m });
  }
  assertMonotonicPills(fontRows, "16px font");
  for (const w of [340, 360]) assert.ok(byId(await missionRender(mod, cx, w, "deck"), "mission-view-playbooks"), `Playbooks tab at ${w}px / 16px font`);

  h.fontSize = 14;
  // Focus drifts to another terminal: snap-back + Set pin (+ Follow when roomy) join the chrome.
  h.agentsList.push({ address: "t9", tab_name: "Reviewer", status: "working", space: "s0" });
  h.focusedState = { terminal: "t9", space: "s0" };
  const drift = fullPillNeed(mod, cx);
  const driftRows = [];
  for (const w of MISSION_WIDTHS) {
    const tree = await missionRender(mod, cx, w, "deck");
    assert.ok(byId(tree, "mission-peek-snap"), `drift@${w}: snap-back shown`);
    const m = subheaderMetrics(tree, w, drift.need);
    assertSubheaderFits(m, w, drift.count, "drift");
    driftRows.push({ w, m });
  }
  assertMonotonicPills(driftRows, "drifted pin");
  await mod.close(cx);
});

test("WM-3. +N overflow: hidden pills open in a tray, the active filter is always visible", async () => {
  const { mod, cx } = await bootMission();
  let tree = await missionRender(mod, cx, 360, "deck");
  const more = byId(tree, "mission-pill-more");
  assert.ok(more, "+N toggle");
  const hidden = Number(texts(more).replace("+", ""));
  more.handlers.click({}, cx);
  tree = mod.render(cx);
  const tray = byId(tree, "mission-pill-tray");
  assert.ok(tray, "tray open");
  assert.equal(tray.items.length, hidden, "tray lists exactly the hidden pills");
  assert.ok(tray.props.flex_wrap, "tray wraps instead of scrolling");
  const pick = tray.items.at(-1);
  pick.handlers.click({}, cx);
  tree = mod.render(cx);
  assert.equal(byId(tree, "mission-pill-tray"), null, "picking closes the tray");
  assert.ok(byId(byId(tree, "mission-pills"), pick.nodeId), "the active filter is pinned into the strip");
  const m = subheaderMetrics(tree, 360, Infinity);
  assert.ok(m.content <= m.raw + 0.5, "a long active label is shortened, never overflowing");
  // Widening until every pill fits drops the +N and the tray.
  mod.setOwnerFilter("all", cx);
  mod.pillTrayOpen = true;
  tree = await missionRender(mod, cx, 1680, "deck");
  assert.equal(byId(tree, "mission-pill-more"), null);
  assert.equal(byId(tree, "mission-pill-tray"), null);
  await mod.close(cx);
});

test("WM-4. Drawer widths: Live band + tiles, Playbooks tiles and deck cards at 280..640px", async () => {
  h.reset();
  setStage("terminals");
  (function show(n) {
    if (!n || typeof n !== "object") return;
    if (n.id === "panel") n.hidden = false;
    if (n.id === "panel-body") n.active = "steer-drawer";
    for (const c of n.children || []) show(c);
  })(h.layoutTree);
  const { mod, cx } = await bootMod("drawer", STATE);
  mod.system.data = STATE.system;
  for (const w of DRAWER_WIDTHS) {
    mod.detailCode = null;
    mod.detailItem = null;
    mod.drawerTab = "system";
    mod.system.segment = "playbooks";
    let tree = settle(mod, cx, w);
    assert.equal(mod.system.width, w, `drawer@${w}: width measured`);
    let row0 = findAll(tree, (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId))[0];
    let cols = row0.items.length;
    assert.equal(cols, w < 340 ? 1 : 2, `drawer@${w}: Playbooks tile columns`);
    assert.ok((w - 24 - 8 * (cols - 1)) / cols >= MIN_TILE_PX, `drawer@${w}: Playbooks tile width`);
    assert.ok(contentWidth(byId(tree, "sys-pb-filters")) <= w - 24, `drawer@${w}: filter toggles fit`);
    assertScaleSizes(tree, `drawer-playbooks@${w}`);
    assert.ok(borderDepth(tree) <= 1, `drawer-playbooks@${w}: border depth`);

    mod.system.segment = "live";
    tree = settle(mod, cx, w);
    assert.equal(byId(tree, "sys-grid"), null, `drawer@${w}: Live is one column`);
    assertBandFits(tree, w - 24, `drawer@${w}`);
    assert.ok(est(byId(tree, "sys-seg-bar")) <= w, `drawer@${w}: Live | Playbooks bar fits`);
    mod.system.openTiles.add("band:host");
    tree = settle(mod, cx, w);
    row0 = findAll(tree, (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId))[0];
    cols = row0.items.length;
    assert.equal(cols, w < 340 ? 1 : 2, `drawer@${w}: Live tile columns`);
    const tileW = (w - 24 - 8 * (cols - 1)) / cols;
    assert.ok(tileW >= MIN_TILE_PX, `drawer@${w}: tile ${tileW}px < ${MIN_TILE_PX}`);
    assertScaleSizes(tree, `drawer-live@${w}`);
    assert.ok(borderDepth(tree) <= 1, `drawer-live@${w}: border depth`);
    mod.system.openTiles.delete("band:host");

    mod.drawerTab = "deck";
    tree = settle(mod, cx, w);
    const cardsShown = findAll(tree, (n) => typeof n.nodeId === "string" && /^steer-card-[A-Z]+\d+$/.test(n.nodeId));
    assert.ok(cardsShown.length >= 4, `drawer@${w}: deck cards rendered`);
    for (const c of cardsShown) assert.ok(borderDepth(c) <= 1, `drawer@${w}: ${c.nodeId} border depth`);
    const bar = byId(tree, "steer-drawer-bar");
    if (w >= 280) assert.ok(est(bar) <= w, `drawer@${w}: bare bar fits`);
    assertScaleSizes(tree, `drawer-deck@${w}`);
  }
  await mod.close(cx);
});

/** Window → Steer block width, from layouts/steer.json (sidebar, work-body padding, triage weights). */
function missionWidthFor(win, { sidebarPx, peek }) {
  const sidebar = layoutNode(LAYOUT, "sidebar");
  const pad = layoutNode(LAYOUT, "work-body").padding[1] * 2;
  const steerNode = layoutNode(LAYOUT, "triage-steer");
  const agentNode = layoutNode(LAYOUT, "triage-agent");
  const divider = sidebar.divider.width;
  const stage = win - sidebarPx - divider - pad;
  if (!peek) return stage;
  const ws = steerNode.size.weight;
  const wa = agentNode.size.weight;
  return Math.max(steerNode.min, Math.floor(((stage - divider) * ws) / (ws + wa)));
}

test("WM-5. Geometry: a 1280px laptop with sidebar + terminal peek stays 2-pane; Mission entry folds the sidebar", async () => {
  const expanded = layoutNode(LAYOUT, "sidebar").size.px;
  assert.equal(expanded, 268);
  // Even without the fold, the 560px collapse line keeps 1280 + sidebar + peek 2-pane.
  const unfolded = missionWidthFor(1280, { sidebarPx: expanded, peek: true });
  assert.ok(unfolded >= mission.COMPACT_MISSION_PX && unfolded < 600, `1280 + sidebar + peek = ${unfolded}px`);
  const folded = missionWidthFor(1280, { sidebarPx: tabsMod.SIDEBAR_RAIL_PX, peek: true });
  assert.ok(folded >= 720 && folded <= 740, `1280 + rail + peek = ${folded}px (~730)`);

  // The fold plan itself.
  h.reset();
  assert.deepEqual(tabsMod.missionSidebarFold(h.layoutTree, { windowPx: 1280 }), { cmds: [["layout.resize", { id: "sidebar", px: 44 }]], fromPx: 268 });
  assert.deepEqual(tabsMod.missionSidebarFold(h.layoutTree, { windowPx: 1366 }).cmds, [], "1366+ windows keep the sidebar");
  assert.deepEqual(tabsMod.missionSidebarFold(h.layoutTree, { windowPx: 0 }).cmds, [], "unknown window width: no fold");
  assert.deepEqual(tabsMod.missionSidebarFold(h.layoutTree, { windowPx: 1280, peekOption: "off" }).cmds, [], "peek off: Mission already has the room");
  assert.equal(tabsMod.logicalWindowWidth({ width: 1600 }, { zoom: 1.25 }), 1280, "zoom-normalized window width");

  // Steer button at 1280: fold first, then switch stage; back to Terminals restores 268.
  const barCx = makeCx();
  const bar = new SteerTabs();
  bar.init({ role: "bar" }, barCx);
  h.windowState = { visible: true, platform: "linux", width: 1280, height: 800 };
  setStage("terminals");
  bar.render(barCx);
  h.runCalls = [];
  bar.setMode("triage");
  assert.deepEqual(h.runCalls, [
    ["layout.resize", { id: "sidebar", px: 44 }],
    ["layout.select", { stack: "stage", child: "triage" }],
  ]);
  layoutNode(h.layoutTree, "sidebar").size = { px: 44 };
  setStage("triage");
  bar.render(barCx);
  assert.equal(barCx.after.length, 0, "a bar-driven switch needs no deferred fit");
  h.runCalls = [];
  bar.setMode("terminals");
  assert.deepEqual(h.runCalls[0], ["layout.resize", { id: "sidebar", px: 268 }], "leaving Mission re-expands the sidebar");
  assert.equal(h.runCalls[1][0], "layout.select");

  // A switch from elsewhere (a card link) is noticed at render and fitted from a timer, never in render().
  layoutNode(h.layoutTree, "sidebar").size = { px: 268 };
  setStage("terminals");
  bar.render(barCx);
  setStage("triage");
  h.runCalls = [];
  bar.render(barCx);
  assert.equal(h.runCalls.length, 0, "render() never runs commands");
  assert.equal(barCx.after.length, 1);
  barCx.after.shift().fn(barCx);
  assert.deepEqual(h.runCalls, [["layout.resize", { id: "sidebar", px: 44 }]]);
  // The operator re-widened the sidebar inside Mission: leaving keeps their choice.
  layoutNode(h.layoutTree, "sidebar").size = { px: 300 };
  h.runCalls = [];
  bar.setMode("terminals");
  assert.equal(h.runCalls.some(([c]) => c === "layout.resize"), false);
  await bar.close(barCx);

  // The 730px Mission renders 2-pane with the proportional rail and a 460px Detail.
  const { mod, cx } = await bootMission();
  const tree = await missionRender(mod, cx, folded, "deck", { detail: true });
  assert.ok(byId(tree, "mission-deck") && byId(tree, "mission-rail-splitter"), "2-pane at ~730px");
  const rail = byId(tree, "mission-rail").props.w;
  assert.equal(rail, 264);
  assert.ok(folded - rail - mission.SPLITTER_PX >= 450, "Detail ~460px beside the rail");
  const narrow = await missionRender(mod, cx, unfolded, "deck");
  assert.ok(byId(narrow, "mission-deck"), `2-pane even unfolded (${unfolded}px)`);
  await mod.close(cx);
});

test("WM-6. A dragged rail overrides the proportional default until a double-click reset", async () => {
  const { mod, cx } = await bootMission();
  let tree = await missionRender(mod, cx, 1200, "deck");
  assert.equal(byId(tree, "mission-rail").props.w, Math.round(1200 * 0.28));
  const splitter = byId(tree, "mission-rail-splitter");
  splitter.handlers.mouse_down({ position: { x: 336 }, click_count: 1 }, cx);
  splitter.handlers.window_mouse_move({ position: { x: 303 }, pressed_button: "left" }, cx);
  splitter.handlers.window_mouse_up({}, cx);
  assert.equal(h.ls.get(mission.RAIL_WIDTH_KEY), "303");
  for (const w of [900, 1680]) {
    tree = await missionRender(mod, cx, w, "deck");
    assert.equal(byId(tree, "mission-rail").props.w, 303, `dragged width holds at ${w}px`);
  }
  // A fresh view restores the drag from storage.
  const again = await bootMod("mission", STATE);
  assert.equal(again.mod.missionRailPx, 303);
  await again.mod.close(again.cx);
  tree = await missionRender(mod, cx, 1680, "deck");
  byId(tree, "mission-rail-splitter").handlers.mouse_down({ position: { x: 303 }, click_count: 2 }, cx);
  tree = await missionRender(mod, cx, 1680, "deck");
  assert.equal(byId(tree, "mission-rail").props.w, 380, "reset returns to proportional (capped 380)");
  assert.equal(h.ls.has(mission.RAIL_WIDTH_KEY), false);
  await mod.close(cx);
});

test("WM-7. shared/design-tokens.json Herdr layout numbers match the code", () => {
  const tokens = JSON.parse(fs.readFileSync(path.join(STEER_ROOT, "..", "..", "shared", "design-tokens.json"), "utf8"));
  const layout = tokens.scale.layout;
  assert.equal(layout.herdrRailWidth, mission.MASTER_RAIL_DEFAULT_PX);
  assert.equal(layout.herdrRailWidthMax, mission.MASTER_RAIL_AUTO_MAX_PX);
  assert.equal(layout.herdrDetailMeasure, cards.DETAIL_MEASURE_PX);
  assert.equal(layout.herdrCompactMissionWidth, mission.COMPACT_MISSION_PX);
  assert.equal(layout.herdrDrawerWidth, layoutNode(LAYOUT, "panel").size.px);
});

const ROUTINE_SYSTEM = {
  ...STATE.system,
  routine_preset_slots: [
    { id: "sun_1730", cron: "30 17 * * 0", label: "Sun 5:30 PM" },
    { id: "sun_1800", cron: "0 18 * * 0", label: "Sun 6:00 PM" },
    { id: "mon_0800", cron: "0 8 * * 1", label: "Mon 8:00 AM" },
  ],
  routine_presets: [
    { id: "balance-deck-curate", owner: "steer", mode: "routine", schedule: "0 18 * * 0", timezone: "UTC", skill: "balance-deck-curate", enabled: true,
      status: "scheduled", next_run_at: isoAgo(-5 * 3600e3), kind: "cli_skill", has_preflight: true, script_name: "desk_d.py", preset: true,
      title: "Balance Deck Curator", slot: "sun_1800", slot_label: "Sun 6:00 PM", cadence: "Weekly", preflight: "desk_d.py balance-deck-stats --preflight",
      status_line: "3 votes this week, 1 hidden · next run proposes 1 refresh", would_skip: false },
    { id: "stale-queue-sweep", owner: "steer", mode: "routine", schedule: "0 8 * * 1", timezone: "UTC", skill: "stale-queue-sweep", enabled: false,
      status: "disabled", kind: "cli_skill", has_preflight: true, preset: true, title: "Stale Queue Sweep", slot: "mon_0800", slot_label: "Mon 8:00 AM",
      cadence: "Weekly", status_line: "Nothing older than 7 days today, so it would skip", would_skip: true },
  ],
  routines: [
    { id: "nightly-architecture-review", owner: "product", mode: "routine", schedule: "0 0 * * *", timezone: "UTC", skill: "daily-architect-review",
      enabled: true, status: "scheduled", next_run_at: isoAgo(-2 * 3600e3), last_run_at: isoAgo(22 * 3600e3), kind: "cli_skill", has_preflight: true,
      script_name: "collect_merged_pull_requests_since_last_run.py", template: "claude", max_minutes: 20 },
    { id: "release-watch", owner: "ops", mode: "watch", schedule: "*/30 * * * *", timezone: "UTC", enabled: true, status: "quiet", kind: "watch",
      script_name: "release_watch.py", on_change: true },
  ],
};
const ROUTINE_DETAIL = {
  ...ROUTINE_SYSTEM.routines[0],
  skill_status: "ok",
  skill_description: "Reviews every merge since the last run and proposes at most one follow-up.",
  skill_markdown: "# Nightly architecture review\n\nRead every merged pull request and the diff stats, then write one decision card with the riskiest change first.\n\n## Steps\n\n1. Collect merges\n2. Rank by blast radius\n3. Propose one fix\n\n```bash\nsteer ask --owner product --title \"Nightly review\" --body-file /tmp/review.md\n```\n\n> Never merge anything yourself.",
  skill_truncated: false,
};

test("WM-8. Playbooks rows + Routine Inspector at every Mission (340..1680) and drawer (280..640) width", async () => {
  const state = { ...STATE, system: ROUTINE_SYSTEM, routineDetail: ROUTINE_DETAIL };
  h.reset();
  setStage("triage");
  const { mod, cx } = await bootMod("mission", state);
  const fetched = [];
  const inner = globalThis.fetch;
  globalThis.fetch = async (url, opts) => { fetched.push(String(url).slice(BASE.length)); return inner(url, opts); };
  mod.setMissionView("playbooks", cx);
  await cx.flush();
  mod.system.data = ROUTINE_SYSTEM;
  const measureOf = (tree, w) => w - 24 - byId(tree, "sys-routine-insp").props.px * 2;
  for (const w of MISSION_WIDTHS) {
    mod.system.inspector = null;
    let tree = settle(mod, cx, w);
    assert.ok(byId(tree, "sys-presets") && byId(tree, "sys-routine-group-product"), `playbooks@${w}: routine rows`);
    assert.ok(borderDepth(tree) <= 1, `playbooks@${w}: border depth ${borderDepth(tree)}`);
    assertScaleSizes(tree, `playbooks@${w}`);
    assert.ok(contentWidth(byId(tree, "sys-pb-filters")) <= w - 24, `playbooks@${w}: filter toggles fit`);
    assert.equal(findAll(tree, (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId)).length, 0, `playbooks@${w}: rows, never tiles`);
    const toggle = byId(tree, "sys-preset-toggle-balance-deck-curate");
    const row = byId(tree, "sys-preset-balance-deck-curate");
    assert.ok(est(toggle) + 24 + 12 <= w - 24, `playbooks@${w}: the switch fits beside the title`);
    assert.ok(toggle.props.min_h >= 28 && row.props.py >= 8, `playbooks@${w}: comfortable row + switch`);

    for (const [owner, id] of [["product", "nightly-architecture-review"], ["steer", "balance-deck-curate"], ["ops", "release-watch"]]) {
      const n = fetched.length;
      byId(tree, owner === "steer" ? `sys-preset-${id}` : `sys-routine-${owner}-${id}`).handlers.click({}, cx);
      await cx.flush();
      const label = `inspector:${id}@${w}`;
      assert.equal(fetched.length - n, id === "release-watch" ? 0 : 1, `${label}: one detail fetch from the click`);
      const n2 = fetched.length;
      const insp = settle(mod, cx, w);
      mod.render(cx);
      assert.equal(fetched.length, n2, `${label}: render() never fetches`);
      assert.ok(byId(insp, "sys-routine-insp"), label);
      assert.ok(borderDepth(insp) <= 1, `${label}: border depth ${borderDepth(insp)}`);
      assert.equal(borderDepth(byId(insp, "sys-routine-insp")), 0, `${label}: the inspector itself is unboxed`);
      assertScaleSizes(insp, label);
      const measure = measureOf(insp, w);
      assert.ok(measure <= cards.DETAIL_MEASURE_PX, `${label}: measure ${measure} > ${cards.DETAIL_MEASURE_PX}`);
      assert.ok(measure >= Math.min(cards.DETAIL_MEASURE_PX - 1, w - 24), `${label}: over-inset (${measure})`);
      if (w >= 1280) assert.ok(byId(insp, "sys-routine-insp").props.px > 0, `${label}: wide Mission centres the prose`);
      if (id !== "release-watch") assert.ok(byId(insp, "sys-routine-insp-prose") || id === "balance-deck-curate", `${label}: prose`);
      const bar = byId(insp, "sys-routine-insp-bar");
      assert.ok(contentWidth(bar) <= measure + 0.5, `${label}: header bar fits (${Math.round(contentWidth(bar))} of ${measure})`);
      mod.handleEscape(cx);
      tree = settle(mod, cx, w);
    }
  }
  await mod.close(cx);

  h.reset();
  setStage("terminals");
  (function show(n) {
    if (!n || typeof n !== "object") return;
    if (n.id === "panel") n.hidden = false;
    if (n.id === "panel-body") n.active = "steer-drawer";
    for (const c of n.children || []) show(c);
  })(h.layoutTree);
  const d = await bootMod("drawer", state);
  d.mod.system.data = ROUTINE_SYSTEM;
  for (const w of DRAWER_WIDTHS) {
    d.mod.drawerTab = "system";
    d.mod.system.segment = "playbooks";
    d.mod.system.inspector = null;
    let tree = settle(d.mod, d.cx, w);
    assert.ok(byId(tree, "sys-presets"), `drawer@${w}: rows`);
    assert.ok(borderDepth(tree) <= 1, `drawer@${w}: border depth`);
    assertScaleSizes(tree, `drawer-routines@${w}`);
    byId(tree, "sys-routine-product-nightly-architecture-review").handlers.click({}, d.cx);
    await d.cx.flush();
    tree = settle(d.mod, d.cx, w);
    const insp = byId(tree, "sys-routine-insp");
    assert.equal(insp.props.px, 0, `drawer@${w}: full width`);
    assert.ok(borderDepth(tree) <= 1, `drawer-insp@${w}: border depth`);
    assertScaleSizes(tree, `drawer-insp@${w}`);
    assert.ok(byId(tree, "sys-routine-insp-prose"), `drawer@${w}: prose`);
    assert.ok(contentWidth(byId(tree, "sys-routine-insp-bar")) <= w - 24 + 0.5, `drawer@${w}: header bar fits`);
  }
  await d.mod.close(d.cx);
});
