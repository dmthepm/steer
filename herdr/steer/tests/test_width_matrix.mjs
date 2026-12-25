// Width × pane regression matrix for the Herdr Steer shell. Boots the real mods/steer modules
// (Mission Control and the drawer) through the same GPUI / Herdr mocks as test_v04_parity.mjs,
// fires every on_size_change handler at each logical width, and checks the reflow contract:
//   1. Workspace-pill room in the Deck's queue header never shrinks as the rail widens (no breakpoint
//      cliff inside the split or the single-column regime), pills that don't fit sit behind a visible
//      `+N`, and nothing in the header (Actions chip, pills, Pin, sort) overflows its row.
//   2. Mission draws no nav row of its own; the top bar's one job bar (Terminals | Deck | Activity |
//      Live | Playbooks) never clips a segment from 1024 to 2560px windows at 11-20px fonts, sidebar
//      expanded or folded, docked or not (WM-9).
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
const barBus = await import(path.join(STEER_ROOT, "mods", "steer-tabs", "steer_bus.js"));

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
    pulse: [
      { owner: "product", state: "waiting_on_you", blocking_code: "D10", priority: { text: "Land the importer before the demo, then the pricing page copy", set_at: "2026-12-01T00:00:00Z", age_seconds: 8 * 86400 } },
      { owner: "ops", state: "moving" },
    ],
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

/**
 * Fleet › Agents fully open (every team row, the quiet folds, the inline priority editor) keeps the hairline
 * grammar at this width: one card per workspace, typeScale() text only, every row at least 58px tall.
 */
function assertTeamsOpen(mod, cx, w, label) {
  const owners = (byId(settle(mod, cx, w), "sys-teams")?.items || [])
    .filter((n) => /^agents-card-/.test(n.nodeId)).map((n) => n.nodeId.replace("agents-card-", ""));
  assert.ok(owners.length >= 2, `${label}: Teams list rendered`);
  for (const owner of owners) {
    mod.system.openTiles.add(`team:${owner}`);
    mod.system.openIdle.add(owner);
  }
  byId(settle(mod, cx, w), "sys-team-priority-edit-product").handlers.click({}, cx);
  const open = settle(mod, cx, w);
  assert.ok(byId(open, "sys-team-priority-editor-product"), `${label}: priority editor open`);
  assert.ok(byId(open, "sys-team-cards-product"), `${label}: waiting cards listed`);
  assert.ok(borderDepth(open) <= 1, `${label}+teams: border depth ${borderDepth(open)}`);
  assertScaleSizes(open, `${label}+teams`);
  for (const owner of owners) assert.ok(byId(open, `sys-team-${owner}`).props.min_h >= 58, `${label}: ${owner} row height`);
  byId(open, "sys-team-priority-cancel-product").handlers.click({}, cx);
  assert.equal(mod.system.priorityEdit, null);
  for (const owner of owners) {
    mod.system.openTiles.delete(`team:${owner}`);
    mod.system.openIdle.delete(owner);
  }
}

/** Width of the queue column the header spans: the rail (split) or the whole block (single column). */
function railColWidth(tree, w) {
  const col = byId(tree, "mission-rail");
  return typeof col?.props?.w === "number" ? col.props.w : w;
}

/** Usable pill strip room in the queue header: min(raw room, every pill's width), plus what is shown / hidden. */
function subheaderMetrics(tree, w, pillNeed) {
  const head = byId(tree, "mission-rail-header");
  const filters = byId(head, "mission-rail-filters");
  const tools = byId(head, "mission-rail-tools");
  const strip = byId(filters, "mission-pills");
  const rows = head.tag === "v_flex" ? 2 : 1;
  const inner = railColWidth(tree, w) - (head.props.px || 0) * 2;
  const filtersW = rows === 2 ? inner : inner - (head.props.gap || 0) - est(tools);
  const raw = roomFor(filters, strip, filtersW);
  const shown = strip.items.filter((c) => c.nodeId !== "mission-pill-more");
  const more = byId(strip, "mission-pill-more");
  const hidden = more ? Number(texts(more).replace("+", "")) : 0;
  return {
    rows,
    raw,
    usable: Math.min(raw, pillNeed),
    shown: shown.length,
    hidden,
    content: contentWidth(strip),
    toolsNeed: est(tools),
    toolsRoom: rows === 2 ? inner : inner - (head.props.gap || 0) - est(byId(filters, "mission-actions-chip")) - (filters.props.gap || 0),
    chip: Boolean(byId(filters, "mission-actions-chip")),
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

/** Pill room is monotonic within a regime: the split rail and the single-column list each widen smoothly. */
function assertMonotonicPills(rows, label) {
  for (let i = 1; i < rows.length; i += 1) {
    const [a, b] = [rows[i - 1], rows[i]];
    if ((a.w < mission.COMPACT_MISSION_PX) !== (b.w < mission.COMPACT_MISSION_PX)) continue;
    assert.ok(b.m.usable >= a.m.usable, `${label}: pill room shrank ${a.w}->${b.w} (${a.m.usable} -> ${b.m.usable})`);
    assert.ok(b.m.shown >= a.m.shown, `${label}: fewer pills shown ${a.w}->${b.w} (${a.m.shown} -> ${b.m.shown})`);
  }
}

function assertSubheaderFits(m, w, total, label) {
  assert.ok(m.chip, `${label}@${w}: Actions chip heads the queue filters`);
  assert.ok(m.content <= m.raw + 0.5, `${label}@${w}: pills (${Math.round(m.content)}) overflow their room (${Math.round(m.raw)})`);
  assert.equal(m.shown + m.hidden, total, `${label}@${w}: every pill is either shown or counted in +N`);
  assert.ok(m.toolsNeed <= m.toolsRoom + 0.5, `${label}@${w}: Pin + sort need ${Math.round(m.toolsNeed)} of ${Math.round(m.toolsRoom)}`);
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

test("WM-1. Mission Control width × pane matrix: queue header, pills, rail, Detail, Agents and Machine at every width", async () => {
  const { mod, cx } = await bootMission();
  const { need, count } = fullPillNeed(mod, cx);
  assert.equal(count, 5, "All + 4 workspaces");
  assert.ok(need > 300, `all five pills need ~${Math.round(need)}px`);
  const deckRows = [];
  let prevDetail = 0;
  let prevRail = 0;
  for (const w of MISSION_WIDTHS) {
    const compact = w < mission.COMPACT_MISSION_PX;
    for (const [view, detail] of [["deck", false], ["deck", true], ["actions", false], ["agents", false], ["machine", false]]) {
      const label = `${view}${detail ? "+detail" : ""}@${w}`;
      const tree = await missionRender(mod, cx, w, view, { detail });
      assert.equal(mod.missionWidth, w);
      assertScaleSizes(tree, label);
      assert.ok(borderDepth(tree) <= 1, `${label}: border depth ${borderDepth(tree)} > 1`);
      // One nav row: Mission has no tab row of its own at any width.
      for (const gone of ["mission-subheader", "mission-view-tabs", "mission-gear"]) assert.equal(byId(tree, gone), null, `${label}: no #${gone}`);
      const queue = (view === "deck" || view === "actions") && !(detail && compact);
      assert.equal(Boolean(byId(tree, "mission-rail-header")), queue, `${label}: queue header only over the Deck list`);
      if (queue) {
        const pills = view === "deck" ? { need, count } : fullPillNeed(mod, cx);
        const m = subheaderMetrics(tree, w, pills.need);
        assertSubheaderFits(m, w, pills.count, `${view}${detail ? "+detail" : ""}`);
        if (view === "deck" && !detail) deckRows.push({ w, m });
      }

      if (view === "deck" || view === "actions") {
        const compactId = view === "deck" ? "mission-deck-compact" : "mission-actions-compact";
        assert.equal(Boolean(byId(tree, compactId)), compact, `${label}: single-column only below ${mission.COMPACT_MISSION_PX}px`);
      }
      if (view === "agents") {
        assert.equal(Boolean(byId(tree, "activity-compact")), compact, `${label}: Agents collapse line`);
        for (const id of ["sys-vitals-band", "sys-pb-filters", "sys-needs"]) assert.equal(byId(tree, id), null, `${label}: no #${id} on Agents`);
        assertTeamsOpen(mod, cx, w, label);
      }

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
      if (view === "machine") {
        const grid = byId(tree, "sys-grid");
        const cols = grid ? grid.items.length : 1;
        assert.equal(cols, w < 520 ? 1 : 2, `${label}: Machine columns`);
        const colW = (w - 24 - 12 * (cols - 1)) / cols;
        assert.ok(colW >= MIN_TILE_PX, `${label}: Machine column ${colW}px < ${MIN_TILE_PX}`);
        assertBandFits(tree, colW, label);
        assert.equal(byId(tree, "sys-teams"), null, `${label}: teams live on Agents`);
        // Playbooks: column B when there are two, under the vitals when there is one.
        if (cols === 2) assert.ok(byId(byId(tree, "sys-col-b"), "sys-playbooks"), `${label}: Playbooks in column B`);
        assert.ok(byId(tree, "sys-pb-filters"), `${label}: filter toggles`);
        assert.ok(contentWidth(byId(tree, "sys-pb-filters")) <= colW, `${label}: both filter toggles fit one row`);
        // This server predates routines[]: Playbooks keeps the read-only Routines tiles, sized by its column.
        const pbRows = findAll(byId(tree, "sys-playbooks"), (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId));
        assert.ok(pbRows.length, `${label}: routines tile grid rendered`);
        const pcols = pbRows[0].items.length;
        const ptileW = (colW - 8 * (pcols - 1)) / pcols;
        assert.ok(ptileW >= MIN_TILE_PX, `${label}: Playbooks tile ${ptileW}px < ${MIN_TILE_PX}`);
        // Expanded Capacity / Host tiles size their grid by column A, never under the tile floor.
        mod.system.openTiles.add("band:capacity");
        mod.system.openTiles.add("band:host");
        const open = settle(mod, cx, w);
        assert.ok(borderDepth(open) <= 1, `${label}+tiles: border depth ${borderDepth(open)}`);
        assertScaleSizes(open, `${label}+tiles`);
        const rowsOfTiles = findAll(open, (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId));
        assert.ok(rowsOfTiles.length >= 3, `${label}: expanded tile grids`);
        const tcols = rowsOfTiles[0].items.length;
        const tileW = (colW - 8 * (tcols - 1)) / tcols;
        assert.ok(tileW >= MIN_TILE_PX, `${label}: Machine tile ${tileW}px < ${MIN_TILE_PX}`);
        mod.system.openTiles.delete("band:capacity");
        mod.system.openTiles.delete("band:host");
      }
    }
  }
  assertMonotonicPills(deckRows, "14px font");
  // The old 760px cliff: widening 759 -> 760 must not take pill room away.
  const at = (w) => deckRows.find((r) => r.w === w).m;
  assert.ok(at(760).usable >= at(759).usable);
  assert.ok(at(1680).usable >= at(560).usable, "the widest rail has at least the collapse line's room");
  // The header is scoped to the rail (capped at 380px), so a wide Mission folds the same few pills
  // into +N as the collapse line does, never more.
  assert.ok(at(1680).hidden <= at(560).hidden, "a wide Mission never hides more pills than the collapse line");
  assert.ok(at(1680).shown >= 3, "All, the active filter and at least one more stay visible");
  assert.ok(at(340).hidden > 0 && byId(await missionRender(mod, cx, 340, "deck"), "mission-pill-more"), "narrow Mission folds extra pills into +N");
  await mod.close(cx);
});

test("WM-2. 16px terminal font and a drifted pin: pill room stays monotonic, queue chrome never clips", async () => {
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
  for (const w of [340, 360]) {
    const tree = await missionRender(mod, cx, w, "deck");
    assert.ok(byId(tree, "mission-actions-chip") && byId(tree, "mission-sort-btn"), `queue chip + sort at ${w}px / 16px font`);
  }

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
  // The tray lives in the queue column, under its header (not across the Detail canvas).
  mod.pillTrayOpen = true;
  tree = mod.render(cx);
  assert.ok(byId(byId(tree, "mission-rail"), "mission-pill-tray") || !byId(tree, "mission-pill-more"), "tray sits in the rail");
  mod.pillTrayOpen = false;
  // Once every pill fits the rail (two workspaces with open cards), the +N and the tray drop.
  mod.setOwnerFilter("all", cx);
  mod.pillTrayOpen = true;
  const all = mod.items;
  mod.items = all.filter((i) => i.owner === "ops" || i.owner === "product");
  tree = await missionRender(mod, cx, 1680, "deck");
  assert.equal(byId(tree, "mission-pill-more"), null);
  assert.equal(byId(tree, "mission-pill-tray"), null);
  mod.items = all;
  await mod.close(cx);
});

test("WM-4. Drawer widths: Machine band + tiles + Playbooks, Agents team rows and deck cards at 280..640px", async () => {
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
    mod.drawerTab = "machine";
    mod.system.segment = "machine";
    let tree = settle(mod, cx, w);
    assert.equal(mod.system.width, w, `drawer@${w}: width measured`);
    let row0 = findAll(byId(tree, "sys-playbooks"), (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId))[0];
    let cols = row0.items.length;
    assert.equal(cols, w < 340 ? 1 : 2, `drawer@${w}: Playbooks tile columns`);
    assert.ok((w - 24 - 8 * (cols - 1)) / cols >= MIN_TILE_PX, `drawer@${w}: Playbooks tile width`);
    assert.ok(contentWidth(byId(tree, "sys-pb-filters")) <= w - 24, `drawer@${w}: filter toggles fit`);
    assertScaleSizes(tree, `drawer-playbooks@${w}`);
    assert.ok(borderDepth(tree) <= 1, `drawer-playbooks@${w}: border depth`);

    assert.equal(byId(tree, "sys-grid"), null, `drawer@${w}: Machine is one column`);
    assertBandFits(tree, w - 24, `drawer@${w}`);
    assert.equal(byId(tree, "sys-seg-bar"), null, `drawer@${w}: no bottom tab bar`);
    mod.system.openTiles.add("band:host");
    tree = settle(mod, cx, w);
    row0 = findAll(tree, (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId))[0];
    cols = row0.items.length;
    assert.equal(cols, w < 340 ? 1 : 2, `drawer@${w}: Machine tile columns`);
    const tileW = (w - 24 - 8 * (cols - 1)) / cols;
    assert.ok(tileW >= MIN_TILE_PX, `drawer@${w}: tile ${tileW}px < ${MIN_TILE_PX}`);
    assertScaleSizes(tree, `drawer-machine@${w}`);
    assert.ok(borderDepth(tree) <= 1, `drawer-machine@${w}: border depth`);
    mod.system.openTiles.delete("band:host");
    mod.drawerTab = "agents";
    assertTeamsOpen(mod, cx, w, `drawer-agents@${w}`);

    mod.drawerTab = "deck";
    tree = settle(mod, cx, w);
    const cardsShown = findAll(tree, (n) => typeof n.nodeId === "string" && /^steer-card-[A-Z]+\d+$/.test(n.nodeId));
    assert.ok(cardsShown.length >= 4, `drawer@${w}: deck cards rendered`);
    // The card is the one container; only an Alert's neutral breakdown callout nests inside it.
    for (const c of cardsShown) assert.ok(borderDepth(c) <= (/^steer-card-AL/.test(c.nodeId) ? 2 : 1), `drawer@${w}: ${c.nodeId} border depth`);
    assert.equal(byId(tree, "steer-drawer-bar"), null, `drawer@${w}: the bare drawer has zero chrome`);
    assertScaleSizes(tree, `drawer-deck@${w}`);
  }
  await mod.close(cx);
});

/** Window → Steer block width, from layouts/steer.json (sidebar, work-body padding, Mission | terminals weights). */
function missionWidthFor(win, { sidebarPx, peek }) {
  const sidebar = layoutNode(LAYOUT, "sidebar");
  const pad = layoutNode(LAYOUT, "work-body").padding[1] * 2;
  const steerNode = layoutNode(LAYOUT, "triage-steer");
  const termNode = layoutNode(LAYOUT, "terminals");
  const divider = sidebar.divider.width;
  assert.equal(layoutNode(LAYOUT, "sheet").divider.width, divider, "one hairline between Mission and the terminals");
  const stage = win - sidebarPx - divider - pad;
  if (!peek) return stage;
  const ws = steerNode.size.weight;
  const wa = termNode.size.weight;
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
    ["layout.show", { id: "triage-steer" }],
  ]);
  layoutNode(h.layoutTree, "sidebar").size = { px: 44 };
  setStage("triage");
  bar.render(barCx);
  assert.equal(barCx.after.length, 0, "a bar-driven switch needs no deferred fit");
  h.runCalls = [];
  bar.setMode("terminals");
  assert.deepEqual(h.runCalls[0], ["layout.resize", { id: "sidebar", px: 268 }], "leaving Mission re-expands the sidebar");
  assert.deepEqual(h.runCalls[1], ["layout.hide", { id: "triage-steer" }]);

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

test("WM-8. Machine's Playbooks rows + Routine Inspector at every Mission (340..1680) and drawer (280..640) width", async () => {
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
  for (const key of ["pb:product", "pb:ops", "pb-built-in:steer"]) mod.system.openTiles.add(key);
  const measureOf = (tree, w) => w - 24 - byId(tree, "sys-routine-insp").props.px * 2;
  for (const w of MISSION_WIDTHS) {
    mod.system.inspector = null;
    let tree = settle(mod, cx, w);
    assert.ok(byId(tree, "sys-presets") && byId(tree, "sys-routine-group-product"), `playbooks@${w}: routine rows`);
    assert.ok(borderDepth(tree) <= 1, `playbooks@${w}: border depth ${borderDepth(tree)}`);
    assertScaleSizes(tree, `playbooks@${w}`);
    // Playbooks share Machine: column B at two columns, the full width at one.
    const pbW = byId(tree, "sys-grid") ? (w - 24 - 12) / 2 : w - 24;
    assert.ok(contentWidth(byId(tree, "sys-pb-filters")) <= pbW, `playbooks@${w}: filter toggles fit`);
    assert.equal(findAll(byId(tree, "sys-playbooks"), (n) => typeof n.nodeId === "string" && /^sys-tiles-.*-row-0$/.test(n.nodeId)).length, 0, `playbooks@${w}: rows, never tiles`);
    const toggle = byId(tree, "sys-preset-toggle-balance-deck-curate");
    const row = byId(tree, "sys-preset-balance-deck-curate");
    assert.ok(est(toggle) + 24 + 12 <= pbW, `playbooks@${w}: the switch fits beside the title`);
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
  for (const key of ["pb:product", "pb:ops", "pb-built-in:steer"]) d.mod.system.openTiles.add(key);
  for (const w of DRAWER_WIDTHS) {
    d.mod.drawerTab = "machine";
    d.mod.system.segment = "machine";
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

test("WM-9. One job bar: no segment clips from 1024 to 2560px windows at 11-20px fonts, sidebar expanded or folded", () => {
  const bus = barBus;
  const WINDOWS = [1024, 1152, 1280, 1366, 1440, 1600, 1920, 2560];
  const FONTS = [11, 12, 14, 16, 18, 20];
  const BADGES = {
    calm: { total: 0 },
    loud: { total: 128, urgent: 3, working: 120, later: 12, levelLive: "crit", levelPlaybooks: "warn", sysLevel: "crit" },
    offline: { total: 7, working: 99, offline: true, levelPlaybooks: "warn" },
  };
  const SIDEBARS = [{ px: 268 }, { px: 44 }, { hidden: true }];
  const PLACES = [{ stage: "terminals", docked: false }, { stage: "terminals", docked: true }, { stage: "triage", docked: false }];
  const JOBS = [["terminals", "Terminals"], ["deck", "Deck"], ["agents", "Agents"], ["machine", "Machine"]];
  const levels = new Map();
  let renders = 0;
  for (const platform of ["linux", "macos"]) {
    for (const side of SIDEBARS) {
      for (const place of PLACES) {
        for (const [badgeName, badge] of Object.entries(BADGES)) {
          for (const font of FONTS) {
            let prevLevel = Infinity;
            for (const win of WINDOWS) {
              h.reset();
              h.fontSize = font;
              h.windowState = { visible: true, platform, width: win, height: 900 };
              h.sharedStore["steer.badge"] = badge;
              const sidebar = layoutNode(h.layoutTree, "sidebar");
              if (side.hidden) sidebar.hidden = true;
              else sidebar.size = { px: side.px };
              setStage(place.stage);
              const panel = layoutNode(h.layoutTree, "panel");
              panel.hidden = !place.docked;
              if (place.docked) layoutNode(h.layoutTree, "panel-body").active = "steer-drawer";
              const cx = makeCx();
              const bar = new SteerTabs();
              bar.init({}, cx);
              const tree = bar.render(cx);
              renders += 1;
              const label = `${platform}/${side.hidden ? "hidden" : side.px}/${place.stage}${place.docked ? "+dock" : ""}/${badgeName}/${font}px@${win}`;
              const root = byId(tree, "steer-tabs-root");
              const right = byId(tree, "steer-tabs-right");
              const barW = side.hidden ? win : win - side.px - LAYOUT.children[0].divider.width;
              const leftMin = 28 + (byId(tree, "steer-sidebar-btn") ? 28 + 4 : 0);
              const need = est(right) + (root.props.pl || 0) + (root.props.pr || 0) + root.props.gap + leftMin;
              assert.ok(need <= barW + 0.5, `${label}: the right cluster needs ${Math.round(need)}px of ${barW}`);
              // Every job segment is whole: its label (Terminals included, never an icon), never truncated.
              for (const [id, text] of JOBS) {
                const seg = byId(tree, `steer-job-${id}`);
                assert.ok(seg, `${label}: ${id} segment`);
                assert.equal(seg.props.flex_none, true, `${label}: ${id} never shrinks`);
                assert.equal(seg.items.find((n) => n.tag === "svg"), undefined, `${label}: ${id} has no icon`);
                assert.equal(texts(seg.items[0]), text, `${label}: ${id} label whole`);
                for (const n of findAll(seg, () => true)) assert.notEqual(n.props.truncate, true, `${label}: ${id} never truncates`);
              }
              assert.equal(texts(tree).match(/\bDeck\b/g).length, 1, `${label}: Deck once`);
              // You sits where the gear was: its label whole, never truncated, at every density.
              const you = byId(tree, "steer-you-btn");
              assert.ok(you, `${label}: You button`);
              assert.match(texts(you), /^You\b/, `${label}: You label whole`);
              for (const n of findAll(you, () => true)) assert.notEqual(n.props.truncate, true, `${label}: You never truncates`);
              assert.equal(byId(tree, "steer-settings-btn"), null, `${label}: no gear`);
              assert.equal(byId(tree, "steer-panel-strip"), null, `${label}: no Files | Changes on the bar`);
              // Agents carries a working count in the loud / offline badges: `· N` text vs a dot tells L1 from L2.
              const hasCount = badgeName !== "calm";
              const level = bus.BAR_DENSITIES.findIndex((d) => d.segPx === byId(tree, "steer-job-deck").props.px
                && d.gap === right.props.gap
                && !/\bDump\b/.test(texts(byId(tree, "steer-dump-btn"))) === d.iconDump
                && (!hasCount || Boolean(byId(tree, "steer-job-agents-count")) === d.countText));
              assert.ok(level >= 0, `${label}: a known density`);
              assert.ok(level <= prevLevel, `${label}: a wider window never picks a denser level (${prevLevel} -> ${level})`);
              prevLevel = level;
              if (hasCount) levels.set(level, (levels.get(level) || 0) + 1);
              if (place.docked) {
                assert.equal(byId(tree, "steer-job-terminals").props.bg, THEME.background, `${label}: Terminals filled while docked`);
                assert.equal(byId(tree, "steer-job-deck").props.border_color, THEME.foreground, `${label}: docked job underlined`);
              }
            }
          }
        }
      }
    }
  }
  assert.ok(renders >= 2500, `matrix covered ${renders} bars`);
  // Without Files | Changes the 1024-2560px matrix never needs L4; the spot checks below reach it.
  for (let l = 0; l < barBus.BAR_DENSITIES.length - 1; l += 1) assert.ok(levels.get(l) > 0, `density L${l} is reachable`);

  // Spot checks against the brief's budget: 1920 at 14px is full; 1024 at 20px with the sidebar still fits.
  const pick = (win, font, sidePx) => {
    const ts = { sub: font - 2, pill: Math.max(11.5, font - 2.5) };
    const segs = barBus.jobBarView(BADGES.loud, { stage: "terminals" });
    const you = barBus.youButtonView(BADGES.loud, { stage: "terminals" });
    return barBus.pickBarDensity(segs, ts, win - sidePx - 1, { windowButtons: true, you });
  };
  assert.equal(pick(1920, 14, 268).density.level, 0);
  assert.equal(pick(1440, 14, 268).density.level, 0);
  assert.ok(pick(1024, 20, 268).fits, "1024px / 20px / sidebar expanded fits");
  // Three jobs and You: the bar keeps its full form to 1280px at 20px and keeps counts as text to 1152px.
  assert.equal(pick(1280, 20, 268).density.level, 0);
  assert.equal(pick(1152, 20, 268).density.level, 1);
  assert.equal(pick(1024, 20, 268).density.level, 3);
  // Narrower than the matrix, the densest level still does its job.
  assert.equal(pick(900, 20, 268).density.level, 4);
  assert.ok(pick(900, 20, 268).fits, "900px / 20px / sidebar expanded fits at the densest level");
});

test("WM-10. The System pill is pinned after All and never folds into +N, down to the narrowest rail", async () => {
  const { mod, cx } = await bootMission();
  // The last configured workspace is the System team: it still leads the pills at every width.
  mod.workspaces = WORKSPACES.map((w) => ({ ...w, kind: w.id === "infra" ? "system" : "workspace" }));
  let sawOverflow = false;
  const cases = MISSION_WIDTHS.flatMap((w) => [[w, "all"], [w, "marketing"]]);
  for (const [w, owner] of cases) {
    mod.setOwnerFilter(owner, cx);
    const tree = await missionRender(mod, cx, w, "deck");
    const strip = byId(tree, "mission-pills");
    const ids = strip.items.map((n) => n.nodeId);
    assert.deepEqual(ids.slice(0, 3), ["mission-pill-all", "mission-pill-infra", "mission-pill-ws-divider"], `@${w}/${owner}: All · System · hairline (${ids})`);
    if (owner !== "all") assert.ok(ids.includes(`mission-pill-${owner}`), `@${w}: the active filter stays visible too`);
    const sys = byId(strip, "mission-pill-infra");
    assert.ok(sys.items.some((n) => n.tag === "svg" && /icons\/terminal\.svg$/.test(n.props.path)), `@${w}: the >_ mark`);
    // Shortened at worst (a short name, then just the >_ mark and count), never hidden.
    assert.match(texts(sys), /^(?:Inf(?:ra|…) · )?\d+$/, `@${w}/${owner}: ${texts(sys)}`);
    if (byId(strip, "mission-pill-more")) sawOverflow = true;
    // (An active business filter beside All already overflows some split rails without System;
    // that pre-existing squeeze is out of scope here, so the fit check covers the unfiltered strip.)
    const m = subheaderMetrics(tree, w, Infinity);
    if (owner === "all") assert.ok(m.content <= m.raw + 0.5, `@${w}/${owner}: pills (${Math.round(m.content)}) fit their room (${Math.round(m.raw)}) ${strip.items.map((n) => `${n.nodeId}=${texts(n)}:${Math.round(est(n))}`).join(" ")}`);
  }
  assert.ok(sawOverflow, "the narrow widths exercise +N");
  // Opening the +N tray never lists System.
  mod.setOwnerFilter("all", cx);
  await missionRender(mod, cx, 340, "deck");
  mod.pillTrayOpen = true;
  const tray = byId(mod.render(cx), "mission-pill-tray");
  if (tray) assert.ok(!tray.items.some((n) => n.nodeId === "mission-pill-infra"));
  mod.pillTrayOpen = false;
  // Without a System workspace nothing is pinned and no hairline renders.
  mod.workspaces = WORKSPACES;
  const plain = byId(await missionRender(mod, cx, 1680, "deck"), "mission-pills");
  assert.equal(byId(plain, "mission-pill-ws-divider"), null);
  assert.equal(plain.items[0].nodeId, "mission-pill-all");
  await mod.close(cx);
});

test("WM-11. One name per thing in Herdr: the >_ badge on cards, Agents, History and Playbooks; host head; All", async () => {
  const { mod, cx } = await bootMission();
  mod.workspaces = WORKSPACES.map((w) => ({ ...w, kind: w.id === "ops" ? "system" : "workspace" }));
  const hasMark = (node) => Boolean(node) && findAll(node, (n) => n.tag === "svg" && /icons\/terminal\.svg$/.test(n.props.path || "")).length > 0;

  // Deck: the System card wears the badge, a business card does not; Open shell is label-only.
  let tree = await missionRender(mod, cx, 1280, "deck");
  const sysOwner = findAll(tree, (n) => /-owner-(AL30|A20)$/.test(n.nodeId || ""));
  assert.ok(sysOwner.length && sysOwner.every(hasMark), "System card owner badge carries the >_ mark");
  assert.equal(findAll(tree, (n) => /-owner-(D10|D11)$/.test(n.nodeId || "")).length, 0, "business owners stay plain text");
  for (const btn of findAll(tree, (n) => /-shell-[A-Z0-9]+$/.test(n.nodeId || ""))) {
    assert.ok(!hasMark(btn), "Open shell is label-only: the >_ glyph means System");
    assert.match(texts(btn), /Open shell/);
  }

  // Agents: one card per workspace, worst state first (System unpinned), the team row then its In flight
  // rows; only the System card wears the >_ mark. Machine's host column head is the host name.
  const data = { ...STATE.system, fleet: [...STATE.system.fleet, { name: "ops-orchestrator", owner: "ops", role: "orchestrator", state: "idle" }], pulse: [{ owner: "product", state: "waiting_on_you", blocking_code: "D10" }] };
  mod.system.data = data;
  mod.waiting = [{ code: "W2", kind: "dump", owner: "product", subject: "Draft", waiting_since: isoAgo(4e3) }, ...STATE.waiting];
  tree = await missionRender(mod, cx, 1280, "agents");
  mod.system.data = data;
  tree = settle(mod, cx, 1280);
  const teams = byId(tree, "sys-teams");
  assert.ok(teams, "Teams list");
  const cardsIds = teams.items.map((n) => n.nodeId).filter((id) => /^agents-card-/.test(id));
  assert.equal(cardsIds[0], "agents-card-product", "the team waiting on the operator leads; System is not pinned");
  assert.ok(cardsIds.includes("agents-card-ops"), "System card listed");
  assert.equal(byId(teams, "agents-card-ops").items[0].nodeId, "sys-team-ops", "the team row heads its card");
  assert.ok(byId(byId(teams, "agents-card-ops"), "activity-working-row-W1"), "ops work in flight sits in the ops card");
  assert.ok(byId(byId(teams, "agents-card-product"), "activity-working-row-W2"), "product work in flight sits in the product card");
  assert.ok(hasMark(byId(teams, "sys-team-mark-ops")));
  assert.equal(findAll(teams, (n) => n.tag === "svg" && /icons\/terminal\.svg$/.test(n.props.path || "")).length, 1, "only System wears the >_ mark");
  assert.doesNotMatch(texts(teams), /Workstation/i, "Agents never show a machine");
  assert.equal(findAll(tree, (n) => /^activity-catchup-|^sys-team-catchup-/.test(n.nodeId || "")).length, 0, "no Catch me up on Agents");
  assert.doesNotMatch(texts(tree), /Catch me up/);
  tree = await missionRender(mod, cx, 1280, "machine");
  assert.match(texts(byId(tree, "sys-band-host")), /WORKSTATION/, "host column head = host name");

  // You › History: one card per workspace, System pinned first under its badge, then a hairline.
  await missionRender(mod, cx, 1280, "you:history");
  assert.equal(mod.activity.segment, "history");
  mod.activity.loaded = true;
  mod.activity.items = [
    { code: "P7", root_code: "P7", owner: "product", title: "Ship pricing", last_at: isoAgo(1e3), outcome: { type: "done", text: "Shipped" } },
    { code: "O7", root_code: "O7", owner: "ops", title: "Rotate key", last_at: isoAgo(5e3), outcome: { type: "read", text: "" } },
  ];
  tree = settle(mod, cx, 1280);
  const histGroups = findAll(tree, (n) => /^activity-history-group-/.test(n.nodeId || "")).map((n) => n.nodeId.replace("activity-history-group-", ""));
  assert.deepEqual(histGroups, ["ops", "product"], "History groups lead with System");
  assert.ok(hasMark(byId(tree, "activity-history-head-ops")));
  assert.ok(byId(tree, "activity-history-divider"), "hairline after System");
  assert.equal(byId(tree, "activity-owner-all"), null, "no V1 owner chip row");

  // Machine's Playbooks: one list, System first, a 1px hairline between workspaces.
  mod.setMissionView("machine", cx);
  mod.system.data = { ...ROUTINE_SYSTEM, routine_presets: [] };
  tree = settle(mod, cx, 1280);
  const rows = byId(tree, "sys-routines");
  const groups = byId(rows, "sys-routine-list").items;
  assert.deepEqual(groups.map((n) => n.nodeId), ["sys-routine-group-ops", "sys-routine-group-product"]);
  assert.equal(groups[1].props.border_t, 1);
  assert.ok(hasMark(byId(rows, "sys-routine-face-ops")));
  await mod.close(cx);
});

test('release strip adds one rail row and Update focuses the pinned card without a mutation', async () => {
  const {mod,cx}=await bootMission();
  const sc=ui.semanticColors(THEME);
  const baseline=mission.planRailHeader(mod,THEME,sc);
  assert.equal(mission.renderReleaseStrip(mod,THEME,sc),null);
  mod.releaseUpdate={tag:'v0.8.0',code:'D10'};
  const plan=mission.planRailHeader(mod,THEME,sc);
  assert.equal(plan.totalRows,baseline.totalRows+1);
  for(const width of [390,596,1280]) {
    const tree=settle(mod,cx,width);
    assert.ok(byId(tree,'mission-release-strip'));
  }
  let mutations=0;const fetch=globalThis.fetch;
  globalThis.fetch=async(url,opts)=>{if(opts?.method==='POST')mutations++;return fetch(url,opts);};
  const tree=settle(mod,cx,1280);
  byId(tree,'mission-release-open').handlers.click({},cx);
  await cx.flush();
  assert.equal(mod.missionDetailItem().code,'D10');
  assert.equal(mutations,0);
});

test('Desktop release dismissal sends only the tag, hides after success and accepts a new tag',async()=>{
  const {mod,cx}=await bootMission();
  mod.releaseUpdate={tag:'v0.8.0',code:'D10'};
  const sent=[];const fetch=globalThis.fetch;
  globalThis.fetch=async(url,opts)=>{
    if(String(url).endsWith('/api/release-strip/dismiss')) {
      sent.push(JSON.parse(opts.body));
      return {ok:true,status:200,json:async()=>({dismissed:'v0.8.0'})};
    }
    return fetch(url,opts);
  };
  // Keep the response's dismissed state in the subsequent poll too.
  const originalRefresh=mod.refresh;mod.refresh=()=>{};
  byId(settle(mod,cx,1280),'mission-release-dismiss').handlers.click({},cx);
  mod.dismissRelease(cx);
  await cx.flush();
  assert.deepEqual(sent,[{tag:'v0.8.0'}]);
  assert.equal(byId(settle(mod,cx,1280),'mission-release-strip'),null);
  mod.applyState({...STATE,release_update:{tag:'v0.9.0',code:'D10'}});
  assert.ok(byId(settle(mod,cx,1280),'mission-release-strip'));
  mod.refresh=originalRefresh;
});

test('Desktop failed dismissal keeps the release strip visible',async()=>{
  const {mod,cx}=await bootMission();mod.releaseUpdate={tag:'v0.8.0',code:'D10'};
  mod.client=()=>({dismissRelease:async()=>{throw Error('offline');}});
  mod.dismissRelease(cx);await cx.flush();
  assert.ok(byId(settle(mod,cx,1280),'mission-release-strip'));
  assert.equal(mod.releaseDismissBusy,false);
});

test("WM-12. Agents: each workspace's In flight folds from its head (apart from History); stale probes keep un-probed waits in flight", async () => {
  const { mod, cx } = await bootMission();
  const later = new Date(Date.now() + 3 * 3600e3).toISOString();
  const state = (fresh) => ({ ...STATE, waiting_meta: { age_s: fresh ? 3 : 90, fresh }, waiting: [
    { code: "W2", kind: "dump", owner: "product", subject: "Draft", waiting_since: isoAgo(4e3) },
    { code: "W3", kind: "dump", owner: "product", subject: "Copy pass", waiting_since: isoAgo(3e3), waiting_until: later },
  ] });
  mod.applyState(state(true));
  assert.equal(mod.waitingFresh, true);
  await missionRender(mod, cx, 1280, "agents");
  let tree = settle(mod, cx, 1280);
  assert.ok(byId(byId(tree, "activity-working-waits"), "activity-working-row-W3"), "fresh probes: an un-probed wait is paused");
  mod.applyState(state(false));
  assert.equal(mod.waitingFresh, false);
  tree = settle(mod, cx, 1280);
  const product = () => byId(settle(mod, cx, 1280), "agents-card-product");
  assert.ok(byId(product(), "activity-working-row-W3"), "stale probes: the unknown wait stays in its workspace's In flight");
  assert.equal(byId(tree, "activity-working-waits"), null);
  const head = byId(product(), "agents-flight-h-product");
  assert.match(texts(head), /IN FLIGHT/);
  head.handlers.click({}, cx);
  assert.ok(mod.activity.flightCollapsed.has("product"));
  assert.equal(mod.activity.collapsed.size, 0, "History's folds are a separate set");
  assert.equal(byId(product(), "activity-working-row-W2"), null, "folded: the rows leave");
  assert.match(texts(byId(product(), "agents-flight-h-product")), /\b2\b/, "the count stays on the folded head");
  byId(product(), "agents-flight-h-product").handlers.click({}, cx);
  assert.ok(byId(product(), "activity-working-row-W2"), "open again");
  mod.applyState(state(true));
  const waitsHead = byId(settle(mod, cx, 1280), "agents-flight-h-waits");
  assert.ok(waitsHead && !waitsHead.handlers.click, "Paused keeps its static head");
  await mod.close(cx);
});
