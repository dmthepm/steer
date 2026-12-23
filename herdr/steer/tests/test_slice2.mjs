// Slice 2 suite: Steer layout + keys (native sheet-side + sheet-pane), steer-tabs top bar,
// Mission Control, single poller, System / Activity, terminal link handler,
// quiet Balance Deck strip, prototype safety and secret-free shared() traffic.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STEER_ROOT = path.resolve(__dirname, "..");
const MODS = path.join(STEER_ROOT, "mods");
const MOD_DIR = path.join(MODS, "steer");
const LAYOUT = JSON.parse(fs.readFileSync(path.join(STEER_ROOT, "layouts", "steer.json"), "utf8"));

const THEME = {
  background: "#1c1e24", canvas: "#14161a", chrome: "#181a20", surface: "#20232b", popover: "#23262f",
  raised: "#282c36", hover: "#303542", selected: "#343a49", border: "#383e4d", input: "#4b5263",
  foreground: "#e6eaf2", muted: "#9aa3b2", dim: "#6c7484", accent: "#d97706", accent_foreground: "#ffffff",
  solid: "#d97706", solid_foreground: "#ffffff", working: "#3b82f6", blocked: "#ef4444", done: "#22c55e",
  idle: "#64748b", ansi1: "#ef4444", ansi2: "#22c55e", ansi3: "#f59e0b", ansi4: "#2563eb", ansi5: "#c084fc",
  ansi6: "#06b6d4", ansi11: "#fbbf24", ansi12: "#60a5fa",
};

const h = {
  reset() {
    this.checking = false;
    this.windowState = { visible: true, platform: "linux" };
    this.files = new Map();
    this.runCalls = [];
    this.notifyCalls = [];
    this.badgeCalls = [];
    this.sharedSets = [];
    this.sharedStore = Object.create(null);
    this.overlayCalls = [];
    this.focusedState = null;
    this.agentsList = [];
    this.terminalsList = [];
    this.spacesList = [];
    this.pendingCommands = [];
    this.layoutTree = structuredClone(LAYOUT);
    this.layoutOpts = {};
    this.propsValue = {};
    this.agentOrder = null;
    this.zoom = 1;
    this.ls = new Map();
    this.lsWrites = [];
  },
};
h.reset();
globalThis.__S2__ = h;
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
  node.on_mouse_down = (_b, fn) => { node.handlers.mouse_down = fn; return proxy; };
  node.hover = () => proxy;
  node.child = (c) => { if (c !== null && c !== undefined && c !== false) node.items.push(c); return proxy; };
  node.children = (arr) => { for (const c of Array.isArray(arr) ? arr : []) if (c !== null && c !== undefined && c !== false) node.items.push(c); return proxy; };
  node.when = (cond, fn) => (cond ? fn(proxy) : proxy);
  return proxy;
}
export function div() { return __makeEl("div"); }
export function svg(p) { return __makeEl("svg", { path: p }); }
`;

const MOCK_BASE = `
import { __makeEl } from "gpui-kit";
export function h_flex() { return __makeEl("h_flex"); }
export function v_flex() { return __makeEl("v_flex"); }
export const ScrollHandle = { new() { return { scroll_to_item(i) { this.to = i; } }; } };
export const InputState = { new(o = {}) { let v = String(o.value ?? ""); return { value: () => v, set_value(n) { v = String(n ?? ""); }, focus() {}, blur() {}, release() { this.released = true; } }; } };
export const Input = { new(state) { return __makeEl("Input", { state }); } };
export const TextView = { markdown(id, text) { return __makeEl("md", { text }).id(id); } };
`;

const MOCK_HERDR = `
const h = globalThis.__S2__;
export function checking() { return h.checking; }
export function theme() { return ${JSON.stringify(THEME)}; }
export function settings() { return { dark: true, zoom: h.zoom }; }
export function window() { return h.windowState; }
export function home() { return "/tmp/mock-home"; }
export function appHome() { return "/tmp/mock-home/.config/herdr-app"; }
export function agents() { return h.agentsList; }
export function terminals() { return h.terminalsList; }
export function spaces() { return h.spacesList; }
export function focused() { return h.focusedState; }
export function layout() { return h.layoutTree; }
export function layoutOptions() { return h.layoutOpts; }
export function props() { return h.propsValue; }
export function shared(k) { return h.sharedStore[k]; }
export function setShared(k, v) { h.sharedSets.push([k, structuredClone(v)]); h.sharedStore[k] = structuredClone(v); }
export function setAgentOrder(list) { h.agentOrder = [...list]; }
export async function knownAgents() { return []; }
export function run(cmd, args) { h.runCalls.push({ cmd, args }); }
export function openOverlay(o) { h.overlayCalls.push(["open", o]); return "ov-" + h.overlayCalls.length; }
export function closeOverlay(id) { h.overlayCalls.push(["close", id]); }
export function notify(o) { h.notifyCalls.push(o); }
export function setBadge(v) { h.badgeCalls.push(v); }
export function nextCommand() { return h.pendingCommands.length ? Promise.resolve(h.pendingCommands.shift()) : new Promise(() => {}); }
export async function readTextFile(p) { if (!h.files.has(p)) throw new Error("ENOENT " + p); return h.files.get(p); }
export async function writeTextFile(p, text, expected) {
  if (arguments.length !== 3) throw new TypeError("writeTextFile needs 3 args");
  const exists = h.files.has(p);
  if (expected === null ? exists : (!exists || h.files.get(p) !== expected)) throw new Error("CAS mismatch " + p);
  h.files.set(p, String(text));
}
export async function exec() { return { code: 0, stdout: "", stderr: "" }; }
`;

registerHooks({
  resolve(spec, ctx, next) {
    if (spec === "gpui-kit" || spec === "gpui-base" || spec === "herdr") return { url: `virtual:${spec}`, shortCircuit: true };
    return next(spec, ctx);
  },
  load(url, ctx, next) {
    if (url === "virtual:gpui-kit") return { format: "module", source: MOCK_KIT, shortCircuit: true };
    if (url === "virtual:gpui-base") return { format: "module", source: MOCK_BASE, shortCircuit: true };
    if (url === "virtual:herdr") return { format: "module", source: MOCK_HERDR, shortCircuit: true };
    return next(url, ctx);
  },
});

const bus = await import(path.join(MOD_DIR, "steer_bus.js"));
const core = await import(path.join(MOD_DIR, "steer_core.js"));
const auth = await import(path.join(MOD_DIR, "auth.js"));
const link = await import(path.join(MOD_DIR, "link.js"));
const poller = await import(path.join(MOD_DIR, "poller.js"));
const mission = await import(path.join(MOD_DIR, "mission.js"));
const triage = await import(path.join(MOD_DIR, "triage.js"));
const { default: SteerMod } = await import(path.join(MOD_DIR, "main.js"));
const { default: SteerTabs, ...tabsMod } = await import(path.join(MODS, "steer-tabs", "main.js"));

// ---- helpers -------------------------------------------------------------------------------

function createCx() {
  const timers = [];
  const after = [];
  let notifies = 0;
  const cx = {
    focus_handle() { return { focused: false, focus() { this.focused = true; } }; },
    notify() { notifies += 1; },
    stop_propagation() {},
    write_to_clipboard() {},
    spawn(fn) { return Promise.resolve().then(() => fn(cx)); },
    timer: { every(ms, fn) { timers.push({ ms, fn }); }, after(ms, fn) { after.push({ ms, fn }); } },
    async flush() { for (let i = 0; i < 15; i++) await new Promise((r) => setImmediate(r)); },
    get timers() { return timers; },
    get after() { return after; },
    get notifies() { return notifies; },
  };
  return cx;
}

function walk(node, fn) {
  if (!node || typeof node !== "object") return;
  fn(node);
  for (const c of node.items || []) walk(c, fn);
}
function byId(tree, id) {
  let hit = null;
  walk(tree, (n) => { if (!hit && n.nodeId === id) hit = n; });
  return hit;
}
function findAll(tree, pred) {
  const out = [];
  walk(tree, (n) => { if (pred(n)) out.push(n); });
  return out;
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
function texts(tree) {
  const out = [];
  walk(tree, (n) => { for (const c of n.items || []) if (typeof c === "string") out.push(c); });
  return out.join(" ");
}
function click(tree, id, cx, ev = {}) {
  const n = byId(tree, id);
  assert.ok(n, `missing #${id}`);
  assert.equal(typeof n.handlers.click, "function", `#${id} has no click handler`);
  n.handlers.click(ev, cx);
}
function node(tree, id) {
  return bus.findLayoutNode(tree, id);
}
function setStage(child) {
  // Deck shows the Mission block beside the always-mounted terminals; Terminals hides it.
  node(h.layoutTree, "triage-steer").hidden = child !== "triage";
}
function showPanel(child) {
  node(h.layoutTree, "panel").hidden = false;
  node(h.layoutTree, "panel-body").active = child;
}
const isoAgo = (ms) => new Date(Date.now() - ms).toISOString();

function missionState() {
  return {
    config: { workspaces: [{ id: "product", label: "Product" }, { id: "ops", label: "Ops" }] },
    items: [
      { code: "D10", kind: "question", owner: "product", target_agent: "product-orchestrator", subject: "Ship onboarding?", revision_count: 1, created_at: isoAgo(90000), options: [{ key: "A", label: "20%" }, { key: "B", label: "100%" }] },
      { code: "A20", kind: "action", owner: "ops", target_agent: "ops-orchestrator", subject: "Rotate staging key", revision_count: 1, created_at: isoAgo(60000), action_meta: { steps: ["Open", "Paste"] } },
    ],
    parked_actions: [{ code: "A21", kind: "action", owner: "ops", subject: "Parked one", parked: true }],
    waiting: [], snoozed: [],
    recent_stats: { cleared_today: 4 },
    pulse: [{ owner: "product", state: "waiting_on_you" }, { owner: "ops", state: "moving" }],
    balance_deck: { pillar: "presence", rev: "0123456789abcdef", total: 1, cards: [{ id: "starter-01", kicker: "Queue clear", text: "Stand up and stretch.", author: "Steer" }] },
  };
}

const BASE = "http://127.0.0.1:8765";
async function bootSteer(role, state = missionState(), { routes = null, props = null } = {}) {
  h.files.set(auth.configFilePath(), JSON.stringify({ url: BASE, demo: true, poll_ms: 8000 }));
  const calls = [];
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || "GET";
    const p = String(url).slice(BASE.length);
    const parsedBody = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ method, path: p, body: parsedBody });
    let out = routes ? await routes(method, p, parsedBody) : null; // a route may answer late (a Promise)
    if (!out) {
      const snap = typeof state === "function" ? state() : state;
      if (p === "/api/state") out = { body: snap };
      else if (p === "/api/config") out = { body: { workspaces: snap.config?.workspaces || snap.workspaces || [] } };
      else if (p.startsWith("/api/item/")) {
        // Like the server: ?owner= (a History row's workspace) names whose card is wanted.
        const [code, query = ""] = p.slice(10).split("?");
        const owner = new URLSearchParams(query).get("owner") || "ops";
        out = { body: [...snap.items, ...snap.parked_actions].find((i) => i.code === code) || { code, owner, subject: "Closed", status: "answered" } };
      } else if (p.startsWith("/api/recent")) out = { body: { items: [{ code: "R1", kind: "action", owner: "ops", status: "done", subject: "Done thing", resolved_at: isoAgo(1000) }], total: 1, stats: { cleared_today: 1 } } };
      else if (p.startsWith("/api/system")) out = { body: systemPayload() };
      else out = { body: { ok: true } };
    }
    const status = out.status || 200;
    return { ok: status < 400, status, async json() { return out.body; } };
  };
  const cx = createCx();
  const mod = new SteerMod();
  mod.init(props ? { role, ...props } : { role }, cx);
  await cx.flush();
  return { mod, cx, calls };
}

function systemPayload() {
  return {
    level: "warn",
    // A fresh snapshot: Live > Teams reads a dash on every row once the reading is stale or unreadable.
    collected_at: new Date(Date.now() - 30e3).toISOString(),
    alerts: ["1 urgent alert"],
    alert_levels: ["crit"],
    pools: [{ name: "claude", pct: 82, reset: new Date(Date.now() + 3 * 3600e3).toISOString(), state: "ok" }, { name: "codex", used_pct: 40, window_end: new Date(Date.now() + 9 * 3600e3).toISOString() }],
    ram: { used_pct: 71, avail_gb: 9.5, total_gb: 32 },
    psi: { level: "ok", some_avg10: 0.4 },
    swap: { used_pct: 3, cold: true },
    disks: [{ mount: "/", used_pct: 61 }],
    pulse: [{ owner: "product", state: "waiting_on_you", blocking_code: "D10" }, { owner: "ops", state: "moving" }],
    fleet: [
      { name: "product-orchestrator", owner: "product", role: "orchestrator", state: "working" },
      { name: "ops-lane", owner: "ops", role: "task", state: "idle" },
    ],
    incident_watch: { present: true, status: "watch", active_alerts: [{ business: "product", business_label: "Product", short_id: "WEB-12", steer_card_code: "AL5", severity_label: "urgent", permalink: "https://example.com/issue/1", count: 4, user_count: 2 }] },
  };
}

// ---- A. Layout, keys and mod manifests --------------------------------------------------------

test("S2-1. Layout tree, preview, options and keys follow the brief; manifests register link + palette", () => {
  const t = LAYOUT;
  assert.equal(t.title, "Steer");
  assert.equal(t.titlebar, "none");
  assert.deepEqual(t.link_handlers, ["steer"]);
  assert.ok(fs.existsSync(path.join(STEER_ROOT, t.preview)));
  assert.equal(node(t, "sidebar").size.px, 268);
  assert.deepEqual(
    node(t, "sidebar").children.map((c) => [c.id, c.content]),
    [
      ["side-top", { mod: "sheet-side", props: { part: "top" } }],
      ["side-spaces", { mod: "sheet-side", props: { part: "spaces" } }],
      ["side-agents", { mod: "sheet-side", props: { part: "agents" } }],
      ["side-foot", { mod: "sheet-side", props: { part: "foot" } }],
    ],
  );
  assert.equal(node(t, "main").content.pane.header.content.mod, "sheet-pane");
  assert.equal(node(t, "tabs").content.mod, "steer-tabs");
  assert.deepEqual(node(t, "steer-drawer").content, { mod: "steer", props: { role: "drawer", bare: true } });
  assert.deepEqual(node(t, "triage-steer").content, { mod: "steer", props: { role: "mission" } });
  // Option A (HS812): no stage stack and no agent block. Mission starts hidden beside the
  // always-mounted terminals row, which holds the layout's one { "tab": "active" } block.
  assert.equal(node(t, "stage"), null, "no stage stack: Deck never hides the active tab");
  assert.equal(node(t, "triage-agent"), null, "no { agent: focused } block");
  assert.deepEqual(node(t, "sheet").children.map((c) => c.id), ["triage-steer", "terminals"]);
  assert.equal(node(t, "triage-steer").hidden, true, "Terminals is the first stage");
  assert.equal(node(t, "terminals").hidden, undefined, "the terminals are always mounted");
  assert.deepEqual(node(t, "terminals").children.map((c) => c.id), ["main", "panel"]);
  const tabBlocks = [];
  (function walkTree(n) { if (n?.content?.tab === "active") tabBlocks.push(n.id); for (const c of n?.children || []) walkTree(c); })(t);
  assert.deepEqual(tabBlocks, ["main"], "exactly one { tab: active } block");
  assert.equal(t.options.triage_terminal_peek.set, undefined, "peek is applied by the stage planner, not a static set");
  assert.equal(bus.isSteerLayout(t), true);
  assert.equal(bus.stageOf(t), "terminals");
  assert.equal(fs.existsSync(path.join(MODS, "steer-side")), false, "mods/steer-side retired in favor of native sheet-side");
  // Every option that sets a node points at an id that exists.
  for (const [name, opt] of Object.entries(t.options)) {
    for (const sets of Object.values(opt.set || {})) for (const id of Object.keys(sets)) assert.ok(node(t, id), `${name} sets unknown #${id}`);
  }
  const keys = JSON.parse(fs.readFileSync(path.join(STEER_ROOT, "keys.json"), "utf8"));
  assert.equal(keys["layout:steer"]["ctrl-shift-s"], "steer-tabs.toggle_mode");
  // Every mod:steer action is a name the triage router or the app router knows.
  for (const action of Object.values(keys["mod:steer"])) {
    const name = action.replace(/^steer\./, "");
    assert.ok(triage.namedTriageCommand(name), `unrouted ${action}`);
  }
  const steerManifest = JSON.parse(fs.readFileSync(path.join(MOD_DIR, "mod.json"), "utf8"));
  const pattern = new RegExp(steerManifest.link_handlers[0].pattern);
  assert.ok(pattern.test("https://steer.example/?card=PS12"));
  assert.equal(pattern.test("https://steer.example/?card=ps12"), false);
  for (const mod of ["steer-tabs"]) {
    const m = JSON.parse(fs.readFileSync(path.join(MODS, mod, "mod.json"), "utf8"));
    assert.equal(m.place, "none");
    const src = fs.readFileSync(path.join(MODS, mod, "main.js"), "utf8");
    assert.equal(/TextEncoder|TextDecoder|setTimeout|setInterval/.test(src), false, `${mod}: forbidden API`);
    assert.equal(/this\.cx\s*=/.test(src), false, `${mod}: cx stored on this`);
    assert.equal(fs.readFileSync(path.join(MODS, mod, "steer_bus.js"), "utf8"), fs.readFileSync(path.join(MOD_DIR, "steer_bus.js"), "utf8"));
  }
});

// ---- steer_bus: prototype safety, nav allowlist, planners -----------------------------------

test("S2-2. steer_bus readers reject prototype keys and keep shared() payloads allowlisted + secret-free", () => {
  const hostile = JSON.parse('{"byOwner":{"__proto__":{"open":5},"constructor":{"open":2},"ops":{"open":3,"urgent":1,"token":"x"}},"byAgent":{"prototype":{"count":1},"ops-orchestrator":{"count":2,"topCode":"javascript:alert(1)"}},"sysLevel":"evil","total":"7"}');
  const b = bus.readSteerBadge(hostile);
  assert.equal(Object.getPrototypeOf(b.byOwner), null);
  assert.deepEqual(Object.keys(b.byOwner), ["ops"]);
  assert.deepEqual(b.byOwner.ops, { open: 3, urgent: 1, actions: 0, pulseState: "clear" });
  assert.deepEqual(Object.keys(b.byAgent), ["ops-orchestrator"]);
  assert.equal(b.byAgent["ops-orchestrator"].topCode, null);
  assert.equal(b.sysLevel, "ok");
  assert.equal(({}).open, undefined, "Object.prototype untouched");

  // Nav: only allowlisted actions; URLs, free text and prototype owners never pass.
  assert.equal(bus.makeNav(null, { action: "open_url", code: "D1" }, 1), null);
  assert.equal(bus.makeNav(null, { action: "open_card", code: "https://x/?card=D1" }, 1), null);
  assert.equal(bus.makeNav(null, { action: "open_workspace", owner: "__proto__" }, 1), null);
  const nav = bus.makeNav({ seq: 4 }, { action: "open_card", code: "PS12", target: "mission" }, 1000);
  assert.deepEqual(Object.keys(nav).sort(), ["action", "at", "code", "owner", "seq", "target", "view"]);
  assert.equal(nav.seq, 5);
  assert.equal(bus.navIsFor(nav, { role: "mission", lastSeq: 4, now: 1500 }), true);
  assert.equal(bus.navIsFor(nav, { role: "drawer", lastSeq: 4, now: 1500 }), false);
  assert.equal(bus.navIsFor(nav, { role: "mission", lastSeq: 5, now: 1500 }), false);
  assert.equal(bus.navIsFor(nav, { role: "mission", lastSeq: 4, now: 1000 + bus.NAV_MAX_AGE_MS + 1 }), false);

  // Lease sanitizer drops anything but the four fields.
  const lease = bus.sanitizeLease({ holder: "abc123def456", role: "mission", until: 9, seq: 2, token: "t", url: "http://x" });
  assert.deepEqual(Object.keys(lease).sort(), ["holder", "role", "seq", "until"]);
  assert.equal(bus.sanitizeLease({ holder: "../../etc", role: "admin" }).holder, "");
});

test("S2-3. Layout planners: stage toggle, panel strip toggle/restore, sidebar rail/hide, role visibility", () => {
  const t = structuredClone(LAYOUT);
  assert.deepEqual(bus.stageToggleCommands(t), [["layout.show", { id: "triage-steer" }]]);
  assert.equal(bus.roleVisible(t, "drawer"), false, "panel starts hidden");
  assert.equal(bus.roleVisible(t, "mission"), false);
  assert.deepEqual(bus.panelToggleCommands(t, "steer-drawer"), [
    ["layout.show", { id: "panel" }], ["layout.select", { stack: "panel-body", child: "steer-drawer" }],
  ]);
  node(t, "panel").hidden = false;
  node(t, "panel-body").active = "steer-drawer";
  assert.equal(bus.roleVisible(t, "drawer"), true);
  assert.deepEqual(bus.panelToggleCommands(t, "steer-drawer"), [["layout.hide", { id: "panel" }]]);
  node(t, "triage-steer").hidden = false;
  assert.equal(bus.roleVisible(t, "mission"), true);
  assert.equal(bus.roleVisible(t, "drawer"), false);
  assert.deepEqual(bus.panelToggleCommands(t, "files")[0], ["layout.hide", { id: "triage-steer" }]);
  assert.deepEqual(bus.panelRestoreCommands(t, "steer-drawer"), []);
  assert.deepEqual(bus.panelRestoreCommands(t, ""), [["layout.hide", { id: "panel" }]]);
  assert.deepEqual(bus.panelRestoreCommands(t, "<script>"), [["layout.hide", { id: "panel" }]]);
  assert.deepEqual(bus.sidebarToggleCommands(t, "rail"), [["layout.resize", { id: "sidebar", px: 44 }]]);
  node(t, "sidebar").size = { px: 44 };
  assert.deepEqual(bus.sidebarToggleCommands(t, "rail"), [["layout.resize", { id: "sidebar", px: 268 }]]);
  assert.deepEqual(bus.sidebarToggleCommands(t, "hide"), [["layout.toggle", { id: "sidebar" }]]);
  // Outside the Steer layout both roles count as visible; the lease keeps polling single.
  assert.equal(bus.roleVisible({ id: "root", children: [] }, "drawer"), true);
  assert.deepEqual(bus.stageSelectCommands({ id: "root" }, "triage"), []);
  assert.equal(bus.panelMemoryKey("../x y"), "");
  assert.equal(bus.panelMemoryKey("s1"), "steer-tabs:panel:s1");
});

test("S2-3b. HS812 Option A: stageOf round-trips; Deck parks the docked drawer and peek-off terminals, leaving restores both", () => {
  const t = structuredClone(LAYOUT);
  const apply = (cmds) => {
    for (const [cmd, args] of cmds) {
      if (cmd === "layout.show") node(t, args.id).hidden = false;
      else if (cmd === "layout.hide") node(t, args.id).hidden = true;
      else if (cmd === "layout.select") node(t, args.stack).active = args.child;
    }
  };
  // stageOf round-trip through the planners (and "" outside the Steer layout).
  assert.equal(bus.stageOf(t), "terminals");
  assert.equal(bus.stageOf({ id: "root", children: [] }), "");
  apply(bus.stageSelectCommands(t, "triage"));
  assert.equal(bus.stageOf(t), "triage");
  assert.equal(node(t, "main").hidden, undefined, "the active tab stays on screen in Deck");
  assert.equal(node(t, "terminals").hidden, undefined);
  assert.deepEqual(bus.stageSelectCommands(t, "triage"), [["layout.show", { id: "triage-steer" }]], "re-entering is idempotent");
  apply(bus.stageToggleCommands(t));
  assert.equal(bus.stageOf(t), "terminals");
  assert.equal(bus.stageTargetOf([["layout.show", { id: "triage-steer" }]]), "triage");
  assert.equal(bus.stageTargetOf([["layout.show", { id: "panel" }], ["layout.hide", { id: "triage-steer" }]]), "terminals");
  assert.equal(bus.stageTargetOf([["layout.show", { id: "panel" }]]), "");

  // Docked drawer: entering Deck hides it (one Deck on screen); leaving brings it back.
  apply(bus.panelToggleCommands(t, "steer-drawer"));
  assert.equal(bus.panelSelection(t), "steer-drawer");
  const enter = bus.stageSelectCommands(t, "triage");
  assert.deepEqual(enter, [["layout.hide", { id: "panel" }], ["layout.show", { id: "triage-steer" }]]);
  apply(enter);
  assert.equal(bus.panelSelection(t), "");
  assert.equal(bus.roleVisible(t, "drawer"), false);
  apply(bus.stageSelectCommands(t, "terminals"));
  const back = bus.drawerReturnCommands(t, "steer-drawer");
  assert.deepEqual(back, [["layout.show", { id: "panel" }], ["layout.select", { stack: "panel-body", child: "steer-drawer" }]]);
  apply(back);
  assert.equal(bus.roleVisible(t, "drawer"), true);
  assert.deepEqual(bus.drawerReturnCommands(t, "steer-drawer"), [], "already back");
  assert.deepEqual(bus.drawerReturnCommands(t, ""), [], "a space that remembers nothing is never hidden");
  assert.deepEqual(bus.drawerReturnCommands(t, "files"), []);

  // Terminal peek off: Deck is Mission alone; leaving shows the terminals again.
  apply(bus.panelToggleCommands(t, "steer-drawer"));
  apply(bus.stageSelectCommands(t, "triage", { peek: "off" }));
  assert.equal(node(t, "terminals").hidden, true);
  assert.equal(bus.stageOf(t), "triage");
  const leave = bus.stageSelectCommands(t, "terminals");
  assert.deepEqual(leave.slice(0, 2), [["layout.show", { id: "terminals" }], ["layout.hide", { id: "triage-steer" }]]);
  apply(leave);
  assert.equal(node(t, "terminals").hidden, false);
  assert.equal(bus.stageOf(t), "terminals");
  // The drawer strip leaves Deck the same way (terminals first).
  apply(bus.stageSelectCommands(t, "triage", { peek: "off" }));
  assert.deepEqual(bus.panelToggleCommands(t, "steer-drawer").slice(0, 2), [["layout.show", { id: "terminals" }], ["layout.hide", { id: "triage-steer" }]]);
});

test("S2-3c. HS812 Option A: no Steer mod drives agent.focus or an agent block any more", () => {
  for (const dir of [MOD_DIR, path.join(MODS, "steer-tabs")]) {
    for (const f of fs.readdirSync(dir).filter((n) => n.endsWith(".js"))) {
      const src = fs.readFileSync(path.join(dir, f), "utf8");
      assert.equal(/["']agent\.focus["']/.test(src), false, `${path.basename(dir)}/${f} runs agent.focus`);
      assert.equal(/triage-agent/.test(src), false, `${path.basename(dir)}/${f} names the retired triage-agent block`);
    }
  }
});

// ---- B. Native sidebar + pane durability contract --------------------------------------------

const BADGE = {
  total: 6, urgent: 1, actions: 2, sysLevel: "ok",
  byOwner: { product: { open: 4, urgent: 1, actions: 0 }, ops: { open: 2, urgent: 0, actions: 2 }, design: { open: 12, urgent: 0, actions: 0 } },
  byAgent: { "product-orchestrator": { count: 3, urgent: 1, topCode: "D10" } },
};

test("S2-4. Durable main.json base: native sheet-side (top/spaces/agents/foot) + sheet-pane + steer-tabs sidebar toggle", () => {
  h.reset();
  const t = h.layoutTree;
  const side = node(t, "sidebar");
  assert.equal(side.type, "column");
  assert.equal(side.min, 44);
  assert.equal(side.max, 420);
  assert.deepEqual(
    side.children.map((c) => c.content),
    [
      { mod: "sheet-side", props: { part: "top" } },
      { mod: "sheet-side", props: { part: "spaces" } },
      { mod: "sheet-side", props: { part: "agents" } },
      { mod: "sheet-side", props: { part: "foot" } },
    ],
  );
  const mainNode = node(t, "main");
  assert.equal(mainNode.content.pane.header.content.mod, "sheet-pane");
  assert.equal(mainNode.content.pane.header.program_background, true);
  assert.equal(mainNode.padding, 8);
  // steer-tabs shows sidebar toggle when sidebar is hidden or sidebar_button === "hide", and toggles native sidebar cleanly.
  h.layoutOpts = { sidebar_button: "hide" };
  const cx = createCx();
  const bar = new SteerTabs();
  bar.init({}, cx);
  let tree = bar.render(cx);
  assert.ok(byId(tree, "steer-sidebar-btn"), "sidebar button visible in hide mode");
  click(tree, "steer-sidebar-btn", cx);
  assert.deepEqual(h.runCalls.at(-1), { cmd: "layout.toggle", args: { id: "sidebar" } });
});

// ---- B. Top bar -------------------------------------------------------------------------------

function tabsSetup() {
  h.reset();
  h.sharedStore[bus.BADGE_KEY] = structuredClone(BADGE);
  h.spacesList = [
    { id: "s1", name: "Product", tabs: [{ id: "tb1", name: "main", status: "working" }, { id: "tb2", name: "logs" }] },
    { id: "s2", name: "Ops", tabs: [{ id: "tb3", name: "deploy" }] },
  ];
  h.focusedState = { space: "s1", tab: "tb1" };
  const cx = createCx();
  const bar = new SteerTabs();
  bar.init({}, cx);
  return { bar, cx };
}

test("S2-7. steer-tabs: one job bar Terminals | Deck · N | Agents · N | Machine ●, + Dump, You (the gear's place), + menu", () => {
  const { bar, cx } = tabsSetup();
  let tree = bar.render(cx);
  assert.equal(h.runCalls.length + h.sharedSets.length + h.lsWrites.length, 0, "render is pure");
  assert.ok(byId(tree, "steer-tab-tb1"));
  assert.ok(byId(tree, "steer-tab-close-tb1"), "close × on the active tab");
  const jobs = byId(tree, "steer-job-bar");
  assert.deepEqual(
    jobs.items.map((n) => n.nodeId).filter((id) => id !== "steer-job-sep"),
    ["steer-job-terminals", "steer-job-deck", "steer-job-agents", "steer-job-machine"],
  );
  assert.equal(jobs.items[2].nodeId, "steer-job-sep", "hairline after Deck (the PWA's Fleet grouping)");
  assert.match(texts(jobs), /Terminals.*Deck · 6.*Agents.*Machine/);
  assert.doesNotMatch(texts(jobs), /Activity|Live|Playbooks/);
  assert.equal(texts(tree).match(/\bDeck\b/g).length, 1, "Deck appears once on screen");
  for (const gone of ["steer-mode-toggle", "steer-mode-steer", "steer-panel-steer-drawer"]) assert.equal(byId(tree, gone), null, `no #${gone}`);
  assert.equal(byId(tree, "steer-job-terminals").props.bg, THEME.background, "Terminals filled in Coding Mode");
  assert.equal(byId(tree, "steer-job-deck-dot").props.bg, THEME.blocked, "red dot on Deck while urgent > 0");
  assert.equal(byId(tree, "steer-job-machine-dot"), null, "calm Machine: no dot");
  assert.match(texts(byId(tree, "steer-you-btn")), /^You$/, "You, where the gear was: no count while Later is empty");
  assert.equal(byId(tree, "steer-settings-btn"), null, "no gear");

  // A job click opens Mission Control on that job; Mission and a docked drawer both follow.
  click(tree, "steer-job-machine", cx);
  assert.deepEqual(h.runCalls.at(-1), { cmd: "layout.show", args: { id: "triage-steer" } });
  assert.equal(h.sharedStore[bus.NAV_KEY].action, "open_view");
  assert.equal(h.sharedStore[bus.NAV_KEY].view, "machine");
  assert.equal(h.sharedStore[bus.NAV_KEY].target, "");
  setStage("triage");
  tree = bar.render(cx);
  assert.equal(byId(tree, "steer-job-machine").props.bg, THEME.background, "Machine filled in Mission");
  assert.equal(byId(tree, "steer-job-terminals").props.bg, THEME.raised);
  // Mission publishes the view it shows (an older "activity" included, via a card link): the bar follows.
  h.sharedStore[bus.BADGE_KEY] = { ...BADGE, working: 3, view: "activity", viewRole: "mission" };
  tree = bar.render(cx);
  assert.equal(byId(tree, "steer-job-agents").props.bg, THEME.background, "Agents filled from an older badge view");
  assert.match(texts(byId(tree, "steer-job-agents")), /Agents · 3/, "working count on Agents");
  // HS812 Option A: in Deck a top-tab click selects that tab in the always-mounted terminals
  // beside Mission (it stays live on screen) and never leaves Deck.
  const beforeTab = h.runCalls.length;
  click(tree, "steer-tab-tb2", cx);
  assert.deepEqual(h.runCalls.slice(beforeTab), [{ cmd: "tab.select", args: { id: "tb2" } }], "only tab.select: Deck stays open");
  assert.equal(bus.stageOf(h.layoutTree), "triage");
  assert.equal(node(h.layoutTree, "triage-steer").hidden, false, "Mission still shown");
  assert.notEqual(node(h.layoutTree, "terminals").hidden, true, "the active tab's terminals still shown beside it");
  assert.notEqual(node(h.layoutTree, "main").hidden, true);
  assert.equal(node(h.layoutTree, "main").content.tab, "active");
  click(tree, "steer-job-terminals", cx);
  assert.deepEqual(h.runCalls.find((c) => c.cmd === "layout.hide" && c.args.id === "triage-steer"), { cmd: "layout.hide", args: { id: "triage-steer" } });
  setStage("terminals");

  click(tree, "steer-tab-tb2", cx);
  assert.deepEqual(h.runCalls.at(-1), { cmd: "tab.select", args: { id: "tb2" } });
  const beforeDbl = h.runCalls.length;
  click(tree, "steer-tab-tb2", cx, { click_count: 2 });
  assert.equal(h.runCalls.length, beforeDbl + 1);
  assert.deepEqual(h.runCalls.at(-1), { cmd: "tab.rename", args: { id: "tb2" } });
  let stopped = false;
  click(tree, "steer-tab-close-tb1", { ...cx, stop_propagation() { stopped = true; } });
  assert.equal(stopped, true, "close × stops propagation");
  assert.deepEqual(h.runCalls.at(-1), { cmd: "tab.close", args: { id: "tb1" } });
  click(tree, "steer-dump-btn", cx);
  assert.deepEqual(h.overlayCalls.at(-1), ["open", { mod: "steer", kind: "dialog", width: 560, height: 360, props: { role: "dump" } }]);
  click(tree, "steer-tab-new", cx);
  assert.equal(h.overlayCalls.at(-1)[1].props.role, "new-menu");
  // You (where the gear was): Mission's You view; its count is Later (saved + snoozed) only.
  click(tree, "steer-you-btn", cx);
  assert.equal(h.sharedStore[bus.NAV_KEY].view, "you");
  assert.equal(h.sharedStore[bus.NAV_KEY].target, "mission");
  assert.equal(bar.job, "you");
  h.sharedStore[bus.BADGE_KEY] = { ...BADGE, later: 4, view: "you", viewRole: "mission" };
  setStage("triage");
  tree = bar.render(cx);
  assert.match(texts(byId(tree, "steer-you-btn")), /^You · 4$/);
  assert.equal(byId(tree, "steer-you-btn").props.bg, THEME.background, "You filled while it shows");
  assert.notEqual(byId(tree, "steer-job-deck").props.bg, THEME.background, "You fills no job segment");
  setStage("terminals");
  bar.handleCommand("open_settings");
  assert.equal(h.sharedStore[bus.NAV_KEY].view, "you:settings", "the old Settings command opens You › Settings");

  // Machine's one dot: the louder of Live's and Playbooks' levels; an older badge's sysLevel stands for Live.
  h.sharedStore[bus.BADGE_KEY] = { ...BADGE, urgent: 0, levelLive: "crit", levelPlaybooks: "warn" };
  tree = bar.render(cx);
  assert.equal(byId(tree, "steer-job-deck-dot"), null);
  assert.equal(byId(tree, "steer-job-machine-dot").props.bg, THEME.blocked);
  assert.equal(byId(tree, "steer-job-machine-dot").props.rounded, 999, "round only when something alerts");
  h.sharedStore[bus.BADGE_KEY] = { ...BADGE, urgent: 0, levelPlaybooks: "warn" };
  tree = bar.render(cx);
  assert.equal(byId(tree, "steer-job-machine-dot").props.bg, THEME.ansi3, "watch dot = the bar slot (ansi11 is the watch ink)");
  assert.equal(byId(tree, "steer-job-machine-dot").props.rounded, undefined, "calm marks are square");
  h.sharedStore[bus.BADGE_KEY] = { ...BADGE, urgent: 0, sysLevel: "warn" };
  tree = bar.render(cx);
  assert.equal(byId(tree, "steer-job-machine-dot").props.bg, THEME.ansi3);
  // Offline: the Deck segment says so (the connection dot moved here from Mission).
  h.sharedStore[bus.BADGE_KEY] = { ...BADGE, offline: true };
  tree = bar.render(cx);
  assert.equal(byId(tree, "steer-job-deck-offline").props.text_color, THEME.blocked);
  h.sharedStore[bus.BADGE_KEY] = { total: 0 };
  tree = bar.render(cx);
  assert.equal(byId(tree, "steer-job-deck-dot"), null);
  assert.match(texts(byId(tree, "steer-job-deck")), /^Deck$/);
  // Linux/Windows draw their own window buttons when the titlebar is none.
  assert.ok(byId(tree, "steer-win-close"));
  h.windowState = { visible: true, platform: "macos" };
  assert.equal(byId(bar.render(cx), "steer-win-close"), null);
});

test("S2-7b. Docked drawer: Terminals stays filled, the drawer's job gets a 2px underline; ctrl-shift-i opens it on the bar's job", () => {
  const { bar, cx } = tabsSetup();
  bar.handleCommand("open_playbooks");
  assert.equal(h.sharedStore[bus.NAV_KEY].view, "machine", "the old Playbooks command opens Machine");
  setStage("terminals");
  h.runCalls = [];
  bar.handleCommand("toggle_drawer");
  assert.deepEqual(h.runCalls.map((c) => c.cmd), ["layout.show", "layout.select"]);
  assert.deepEqual(
    { view: h.sharedStore[bus.NAV_KEY].view, target: h.sharedStore[bus.NAV_KEY].target },
    { view: "machine", target: "drawer" },
    "the drawer opens on the bar's last job",
  );
  showPanel("steer-drawer");
  let tree = bar.render(cx);
  assert.equal(byId(tree, "steer-job-terminals").props.bg, THEME.background, "Terminals stays filled");
  const pb = byId(tree, "steer-job-machine");
  assert.equal(pb.props.border_b, 2);
  assert.equal(pb.props.border_color, THEME.foreground, "docked job underlined");
  assert.notEqual(byId(tree, "steer-job-deck").props.border_color, THEME.foreground);
  // The drawer reports its own view: the underline follows it.
  h.sharedStore[bus.BADGE_KEY] = { ...BADGE, view: "deck", viewRole: "drawer" };
  tree = bar.render(cx);
  assert.equal(byId(tree, "steer-job-deck").props.border_color, THEME.foreground);
  // Leaving Mission (Terminals) re-syncs a docked drawer to the bar's job.
  bar.handleCommand("open_activity");
  setStage("triage");
  bar.render(cx);
  bar.handleCommand("toggle_mode");
  assert.deepEqual({ view: h.sharedStore[bus.NAV_KEY].view, target: h.sharedStore[bus.NAV_KEY].target }, { view: "agents", target: "drawer" });
  // ctrl-shift-a: Deck with the Actions chip (never an Actions job).
  bar.handleCommand("open_actions");
  assert.equal(h.sharedStore[bus.NAV_KEY].view, "actions");
  assert.equal(bar.job, "deck");
});

test("S2-8b. HS812 Option A: Deck parks the docked drawer; leaving brings it back on the bar's job; a space switch inside Deck never re-docks it", () => {
  const { bar, cx } = tabsSetup();
  bar.render(cx);
  // Docked drawer in s1, then Deck: the drawer hides with the same switch that shows Mission.
  bar.handleCommand("toggle_drawer");
  showPanel("steer-drawer");
  assert.equal(h.ls.get("steer-tabs:panel:s1"), "steer-drawer");
  h.runCalls = [];
  bar.pickJob("live");
  assert.deepEqual(h.runCalls.map((c) => [c.cmd, c.args]), [["layout.hide", { id: "panel" }], ["layout.show", { id: "triage-steer" }]]);
  node(h.layoutTree, "panel").hidden = true;
  setStage("triage");
  bar.render(cx);
  cx.after.length = 0;

  // Alt+Right / a jump chip lands on another space while in Deck: its remembered drawer waits.
  h.ls.set("steer-tabs:panel:s2", "steer-drawer");
  h.focusedState = { space: "s2", tab: "tb3" };
  h.runCalls = [];
  bar.render(cx);
  assert.equal(cx.after.length, 1);
  cx.after.shift().fn(cx);
  assert.deepEqual(h.runCalls, [], "no drawer beside Mission");

  // Terminals: Mission hides, then the remembered drawer returns and follows the bar's job.
  h.runCalls = [];
  const navSeq = h.sharedStore[bus.NAV_KEY]?.seq || 0;
  bar.pickJob("terminals");
  assert.deepEqual(h.runCalls.map((c) => [c.cmd, c.args]), [
    ["layout.hide", { id: "triage-steer" }],
    ["layout.show", { id: "panel" }],
    ["layout.select", { stack: "panel-body", child: "steer-drawer" }],
  ]);
  assert.equal(h.sharedStore[bus.NAV_KEY].seq, navSeq + 1);
  assert.deepEqual([h.sharedStore[bus.NAV_KEY].view, h.sharedStore[bus.NAV_KEY].target], ["machine", "drawer"]);

  // A space that never docked the drawer is left alone on the way back.
  setStage("triage");
  bar.lastStage = "triage";
  h.ls.delete("steer-tabs:panel:s2");
  h.runCalls = [];
  bar.pickJob("terminals");
  assert.deepEqual(h.runCalls.map((c) => [c.cmd, c.args]), [["layout.hide", { id: "triage-steer" }]]);
});

test("S2-8. steer-tabs: no Files | Changes on the bar; only the docked drawer is remembered per space; a stray Files panel hides", () => {
  const { bar, cx } = tabsSetup();
  h.spacesList.push({ id: "s3", name: "Docs", tabs: [] }, { id: "s4", name: "Site", tabs: [] });
  let tree = bar.render(cx);
  for (const gone of ["steer-panel-strip", "steer-panel-files", "steer-panel-changes", "steer-panel-menu-btn"]) {
    assert.equal(byId(tree, gone), null, `no #${gone}`);
  }
  assert.doesNotMatch(texts(tree), /\b(Files|Changes)\b/);
  assert.equal(cx.after.length, 0, "a hidden panel schedules nothing on the first render");
  // ctrl-shift-i still docks the drawer and is remembered per space.
  bar.handleCommand("toggle_drawer");
  assert.equal(h.ls.get("steer-tabs:panel:s1"), "steer-drawer");

  // Space s2 remembered "steer-drawer"; switching restores it from a deferred timer, never in render().
  h.ls.set("steer-tabs:panel:s2", "steer-drawer");
  node(h.layoutTree, "panel").hidden = true;
  h.runCalls = [];
  h.focusedState = { space: "s2" };
  bar.render(cx);
  assert.equal(h.runCalls.length, 0);
  assert.equal(cx.after.length, 1);
  cx.after.shift().fn(cx);
  assert.deepEqual(h.runCalls.map((c) => [c.cmd, c.args]), [["layout.show", { id: "panel" }], ["layout.select", { stack: "panel-body", child: "steer-drawer" }]]);

  // An older remembered "files" reads as hidden, so switching to s3 hides an open Files panel.
  h.ls.set("steer-tabs:panel:s3", "files");
  assert.equal(tabsMod.readPanelMemory("s3"), "");
  showPanel("files");
  h.runCalls = [];
  h.focusedState = { space: "s3" };
  bar.render(cx);
  cx.after.shift().fn(cx);
  assert.deepEqual(h.runCalls, [{ cmd: "layout.hide", args: { id: "panel" } }]);

  // Nothing remembered for s4: a Files or Changes panel still open hides.
  showPanel("changes");
  h.runCalls = [];
  h.focusedState = { space: "s4" };
  bar.render(cx);
  cx.after.shift().fn(cx);
  assert.deepEqual(h.runCalls, [{ cmd: "layout.hide", args: { id: "panel" } }]);

  // A fresh bar over a layout that saved the Files panel open hides it once, after the first render.
  const fresh = tabsSetup();
  showPanel("files");
  fresh.bar.render(fresh.cx);
  assert.equal(h.runCalls.length, 0);
  assert.equal(fresh.cx.after.length, 1);
  fresh.cx.after.shift().fn(fresh.cx);
  assert.deepEqual(h.runCalls, [{ cmd: "layout.hide", args: { id: "panel" } }]);

  // Unknown values in localStorage are sanitized to "hide".
  h.ls.set("steer-tabs:panel:s1", "javascript:alert(1)");
  assert.equal(tabsMod.readPanelMemory("s1"), "");
});

test("S2-9. Global keys route through steer-tabs: toggle_mode, open_dump, toggle_drawer, open_system (nav)", () => {
  const { bar } = tabsSetup();
  assert.equal(bar.handleCommand("toggle_mode"), true);
  assert.deepEqual(h.runCalls.at(-1), { cmd: "layout.show", args: { id: "triage-steer" } });
  bar.handleCommand("open_dump");
  assert.equal(h.overlayCalls.at(-1)[1].props.role, "dump");
  h.runCalls = [];
  bar.handleCommand("toggle_drawer");
  assert.deepEqual(h.runCalls.at(-1).args, { stack: "panel-body", child: "steer-drawer" });
  // The old System key (ctrl-shift-y) is a job pick: Fleet, always on Agents (Mission and a docked drawer follow).
  bar.handleCommand("open_system");
  assert.deepEqual(h.sharedStore[bus.NAV_KEY].view, "agents");
  assert.equal(h.sharedStore[bus.NAV_KEY].target, "");
  assert.equal(bar.job, "agents");
  assert.equal(bar.handleCommand("rm_rf"), false);
});

// ---- C. Mission Control + single poller -------------------------------------------------------

test("S2-10. Mission Control: 40px sub-header, 340px rail beside Detail; selecting focuses the agent only on change", async () => {
  h.reset();
  setStage("triage");
  h.agentsList = [
    { address: "t-1", tab_name: "product-orchestrator", status: "working", space: "s1" },
    { address: "t-2", tab_name: "ops-orchestrator", status: "idle", space: "s2" },
  ];
  h.spacesList = [{ id: "s1", name: "Product" }, { id: "s2", name: "Ops" }];
  const { mod, cx } = await bootSteer("mission");
  h.runCalls = [];
  let tree = mod.render(cx);
  assert.equal(h.runCalls.length, 0, "render() never focuses agents");
  // One nav row: the top bar's job bar picks the view; Mission draws no tab row and no gear.
  for (const gone of ["mission-subheader", "mission-view-tabs", "mission-gear", "mission-connection"]) assert.equal(byId(tree, gone), null, `no #${gone}`);
  assert.deepEqual(mission.MISSION_VIEWS.map((m) => m.label), ["Deck", "Agents", "Machine"]);
  assert.equal(mission.MISSION_YOU_VIEW, "you", "You is the button where the gear was, not a job");
  for (const v of ["deck", "actions", "agents", "machine", "you", "activity", "live", "playbooks", "system", "settings"]) assert.equal(byId(tree, `mission-view-${v}`), null, `no ${v} tab`);
  // The queue's own header: Actions chip, workspace pills, Pin, Newest/Oldest.
  const head = byId(tree, "mission-rail-header");
  assert.ok(head, "queue header");
  for (const id of ["mission-actions-chip", "mission-pills", "mission-peek-control", "mission-sort-btn"]) assert.ok(byId(head, id), `#${id} in the queue header`);
  assert.equal(byId(byId(tree, "mission-detail"), "mission-rail-header"), null, "the header is scoped to the rail");
  const rail = byId(tree, "mission-rail");
  assert.equal(rail.props.w, mission.MASTER_RAIL_PX);
  assert.ok(byId(tree, "mission-detail"));
  assert.ok(byId(tree, "mission-row-D10") && byId(tree, "mission-row-A20"));
  assert.equal(/Back to deck/.test(texts(byId(tree, "mission-detail"))), false, "embedded Detail has no back button");

  // Default peek mode is "pinned" so browsing cards never moves the terminals (no pane.focus).
  assert.equal(mod.peekMode, "pinned");
  click(tree, "mission-row-A20", cx);
  await cx.flush();
  assert.deepEqual(h.runCalls.filter((c) => c.cmd === "pane.focus" || c.cmd === "agent.focus"), [], "pinned mode never auto-focuses");

  // Follow mode was removed: asking for it stays pinned and still never auto-focuses on click.
  assert.equal(mod.setPeekMode("follow", cx), "pinned");
  assert.equal(mod.peekMode, "pinned");
  tree = mod.render(cx);
  click(tree, "mission-row-A20", cx);
  await cx.flush();
  assert.deepEqual(h.runCalls.filter((c) => c.cmd === "pane.focus" || c.cmd === "agent.focus"), [], "card clicks never switch terminals");

  // Newest/Oldest toggle and workspace pills.
  const before = mod.visibleItems().map((i) => i.code);
  mod.toggleSort(cx);
  assert.deepEqual(mod.visibleItems().map((i) => i.code), [...before].reverse());
  await mod.close(cx);
});

test("S2-11. `t` toggles the terminal peek (blocked when the option is off); Shift+Enter enters Coding Mode", async () => {
  h.reset();
  setStage("triage");
  h.agentsList = [{ address: "t-1", tab_name: "product-orchestrator", status: "working", space: "s1" }, { address: "t-2", tab_name: "ops-orchestrator", status: "idle", space: "s2" }];
  h.spacesList = [{ id: "s1", name: "Product" }, { id: "s2", name: "Ops" }];  // an agent is found inside its workspace's space
  const { mod, cx } = await bootSteer("mission");
  mod.render(cx);
  assert.equal(triage.triageTarget(mod).code, "A20", "newest first in Mission Control");
  // Default "pinned" mode: `t` toggles the terminals beside Mission without focusing any terminal.
  mod.peekTerminal = null;
  h.runCalls = [];
  assert.equal(triage.handleTriageKey(mod, { key: "t" }, cx), true);
  assert.deepEqual(h.runCalls.map((c) => c.cmd), ["layout.toggle"]);
  assert.deepEqual(h.runCalls[0].args, { id: "terminals" });
  assert.equal(mod.peekTerminal, null);

  // Follow mode was removed: even a stale "follow" request leaves `t` as a pure peek toggle.
  mod.setPeekMode("follow", cx);
  mod.peekTerminal = null;
  mod.lastTriage = null;
  h.runCalls = [];
  assert.equal(triage.handleTriageKey(mod, { key: "t" }, cx), true);
  assert.deepEqual(h.runCalls.map((c) => c.cmd), ["layout.toggle"]);
  assert.equal(mod.peekTerminal, null);

  h.layoutOpts = { triage_terminal_peek: "off" };
  h.runCalls = [];
  mod.lastTriage = null;
  triage.handleTriageKey(mod, { key: "t" }, cx);
  assert.equal(h.runCalls.some((c) => c.cmd === "layout.toggle"), false, "peek off: no toggle");
  assert.match(h.notifyCalls.at(-1).body, /Terminal peek is off/);

  h.runCalls = [];
  mod.lastTriage = null;
  assert.equal(triage.handleTriageKey(mod, { key: "Enter", modifiers: { shift: true } }, cx), true);
  assert.deepEqual(h.runCalls.map((c) => [c.cmd, c.args]), [["layout.hide", { id: "triage-steer" }], ["pane.focus", { terminal: "t-2" }]]);
  // keys.json route delivers the same commands by name; a quick repeat from the other source runs once.
  h.runCalls = [];
  mod.lastTriage = null;
  triage.handleTriageKey(mod, { key: "j" }, cx);
  const n = h.runCalls.length;
  triage.handleTriageNamed(mod, "next", cx);
  assert.equal(h.runCalls.length, n, "deduped across key + named");
  await mod.close(cx);
});

test("S2-12. Single poller: drawer + mission never double-poll; hidden window pauses; resume is deferred", async () => {
  h.reset();
  setStage("terminals");
  showPanel("steer-drawer");
  const drawer = await bootSteer("drawer");
  const mission = await bootSteer("mission");
  const statePolls = () => [...drawer.calls, ...mission.calls].filter((c) => c.path === "/api/state").length;
  const base = statePolls();
  const tickAll = async () => {
    drawer.cx.timers[0].fn(drawer.cx);
    mission.cx.timers[0].fn(mission.cx);
    await drawer.cx.flush();
  };
  await tickAll();
  assert.equal(statePolls() - base, 1, "only the visible drawer polls");
  const lease = h.sharedStore[bus.POLLER_KEY];
  assert.equal(lease.role, "drawer");
  assert.deepEqual(Object.keys(lease).sort(), ["holder", "role", "seq", "until"]);
  await tickAll();
  assert.equal(statePolls() - base, 2);

  // Switch to Mission Control: the hidden drawer stops, mission takes over without waiting for expiry.
  setStage("triage");
  await tickAll();
  assert.equal(statePolls() - base, 3);
  assert.equal(h.sharedStore[bus.POLLER_KEY].role, "mission");

  // Window hidden: nobody polls; coming back schedules exactly one deferred tick from render().
  h.windowState = { visible: false, platform: "linux" };
  await tickAll();
  assert.equal(statePolls() - base, 3);
  h.windowState = { visible: true, platform: "linux" };
  const afterBefore = mission.cx.after.length;
  mission.mod.render(mission.cx);
  mission.mod.render(mission.cx);
  assert.equal(statePolls() - base, 3, "render never polls");
  assert.equal(mission.cx.after.length, afterBefore + 1, "one wake scheduled");
  mission.cx.after.at(-1).fn(mission.cx);
  await mission.cx.flush();
  assert.equal(statePolls() - base, 4);

  // A mutation in one view bumps the lease seq; the other resyncs once when it renders on screen.
  const seq = h.sharedStore[bus.POLLER_KEY].seq;
  drawer.mod.poller.announceChange();
  assert.equal(h.sharedStore[bus.POLLER_KEY].seq, seq + 1);
  const a0 = mission.cx.after.length;
  mission.mod.render(mission.cx);
  assert.equal(mission.cx.after.length, a0 + 1);

  // close() releases the lease so the other copy can claim at once.
  await mission.mod.close(mission.cx);
  assert.equal(h.sharedStore[bus.POLLER_KEY].holder, "");
  await drawer.mod.close(drawer.cx);
});

test("S2-13. shared('steer.nav') from the sidebar/link reaches only the addressed role, applied from a timer", async () => {
  h.reset();
  setStage("triage");
  const { mod, cx } = await bootSteer("mission");
  h.sharedStore[bus.NAV_KEY] = bus.makeNav(null, { action: "open_workspace", owner: "ops", target: "mission" }, Date.now());
  mod.render(cx);
  assert.equal(mod.activeOwner, "all", "not applied inside render()");
  const wake = cx.after.at(-1);
  wake.fn(cx);
  await cx.flush();
  assert.equal(mod.activeOwner, "ops");
  // Same seq again: ignored.
  const n = cx.after.length;
  mod.render(cx);
  assert.equal(cx.after.length, n);
  // Drawer-addressed nav is ignored by Mission Control.
  h.sharedStore[bus.NAV_KEY] = bus.makeNav(h.sharedStore[bus.NAV_KEY], { action: "open_view", view: "system", target: "drawer" }, Date.now());
  mod.render(cx);
  assert.equal(cx.after.length, n);
  await mod.close(cx);
});

// ---- D. System, Activity, link handler -------------------------------------------------------

test("S2-14w. An open waiting team lists the cards it waits on, and a click opens that card's Detail (D440)", async () => {
  h.reset();
  setStage("triage");
  const { mod, cx } = await bootSteer("mission");
  mod.setMissionView("system", cx);
  await cx.flush();
  mod.system.data = { ...mod.system.data, pulse: [
    { owner: "product", state: "waiting_on_you", open_cards: 3, blocking_code: "D10", blocking_subject: "Ship the edge cache tonight?" },
    { owner: "ops", state: "moving" },
  ] };
  let tree = mod.render(cx);
  assert.equal(byId(tree, "sys-team-waiting-product"), null, "no separate waiting pill row under a team");
  assert.equal(texts(byId(tree, "sys-team-head-product")), "◆ Product › 1 of 1 agent · waiting on you", "the face is the disclosure only");
  assert.equal(byId(tree, "sys-team-cards-product"), null, "cards sit inside the open row");
  click(tree, "sys-team-head-product", cx);
  click(mod.render(cx), "sys-team-head-ops", cx);
  tree = mod.render(cx);
  // An older server names one blocking card at most; the rest of its open cards count as "more".
  assert.equal(texts(byId(tree, "sys-team-cards-product")), "Ship the edge cache tonight? D10 +2 more on the deck");
  assert.equal(byId(tree, "sys-team-cards-ops"), null, "only a team that waits on the operator has cards");
  // The server's own list: every card, snoozed ones marked, each opening (workspace, code).
  mod.system.data = { ...mod.system.data, pulse: [
    { owner: "product", status: "waiting_on_you", waiting_count: 2, waiting_cards: [
      { code: "D10", kind: "decision", subject: "Ship the edge cache tonight?" },
      { code: "A20", kind: "action", subject: "Rotate the key", snoozed: true },
    ] },
    { owner: "ops", status: "working" },
  ] };
  tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-team-cards-product")), "Ship the edge cache tonight? D10 Rotate the key A20 · snoozed");
  click(tree, "sys-team-card-product-D10", cx);
  assert.deepEqual([mod.detailCode, mod.detailOwner], ["D10", "product"]);
  await mod.close(cx);
});

test("S2-14x. A team's waiting card and the quiet row open THAT team's card in a Detail that is on screen, also for a code two workspaces share", async () => {
  // Security round on 8355b9f: the System line set Detail state while Mission stayed on Live (nothing showed),
  // and the quiet row opened by code alone.
  h.reset();
  setStage("triage");
  const CARDS = {
    ops: { code: "TW1", owner: "ops", kind: "question", subject: "Ops twin", status: "open", body: "", options: [] },
    product: { code: "TW1", owner: "product", kind: "question", subject: "Product twin", status: "open", body: "", options: [] },
  };
  const routes = (m, p) => {
    if (!p.startsWith("/api/item/TW1")) return null;
    const owner = new URLSearchParams(p.split("?")[1] || "").get("owner");
    if (!owner) return { status: 409, body: { error: "ambiguous code" } };
    return CARDS[owner] ? { body: CARDS[owner] } : { status: 404, body: { error: "not found" } };
  };
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes });
  const pulse = ["product", "ops"].map((owner) => ({ owner, state: "waiting_on_you", open_cards: 1, blocking_code: "TW1", blocking_subject: CARDS[owner].subject }));
  const itemCalls = () => calls.filter((c) => c.path.startsWith("/api/item/")).map((c) => c.path);
  const onLive = async () => {
    mod.closeDetail(cx); // Agents keeps a Detail beside it (as Activity did): start each pass from none
    mod.setMissionView("agents", cx);
    await cx.flush();
    mod.system.data = { ...mod.system.data, pulse };
    assert.equal(mod.detailCode, null);
    return mod.render(cx);
  };
  for (const owner of ["ops", "product"]) {
    const live = await onLive();
    assert.ok(byId(live, "sys-teams") && !/twin/.test(texts(byId(live, "mission-detail") || {})), "on Agents: no card's Detail yet");
    if (!mod.system.openTiles.has(`team:${owner}`)) click(live, `sys-team-head-${owner}`, cx);
    click(mod.render(cx), `sys-team-card-${owner}-TW1`, cx);
    await cx.flush();
    assert.equal(mod.missionView, "deck", "a team's card opens on the Deck, beside its queue");
    assert.deepEqual([mod.detailCode, mod.detailOwner, mod.detailItem?.owner, mod.detailItem?.subject], ["TW1", owner, owner, CARDS[owner].subject]);
    assert.equal(itemCalls().at(-1), `/api/item/TW1?owner=${owner}`);
    const tree = mod.render(cx);
    assert.equal(byId(tree, "sys-teams"), null, "the rerender left Agents");
    assert.match(texts(byId(tree, "mission-detail")), new RegExp(CARDS[owner].subject), "and shows this workspace's card");
    assert.doesNotMatch(texts(byId(tree, "mission-detail")), new RegExp(CARDS[owner === "ops" ? "product" : "ops"].subject), "never its twin");
  }
  // The quiet strip's Live Teams row: the same card, by the same (owner, code).
  for (const row of core.quietTeamRows(pulse, mod.workspaces || [])) {
    mod.closeDetail(cx);
    mod.openPulseTeam(row, cx);
    await cx.flush();
    assert.deepEqual([mod.detailCode, mod.detailOwner, mod.detailItem?.subject], ["TW1", row.owner, CARDS[row.owner].subject]);
    assert.equal(itemCalls().at(-1), `/api/item/TW1?owner=${row.owner}`);
    assert.match(texts(byId(mod.render(cx), "mission-detail")), new RegExp(CARDS[row.owner].subject));
  }
  await mod.close(cx);
});

test("S2-14y. A quiet row that is not waiting still jumps by (its owner, its code), and never shows another workspace's cached card", async () => {
  // Security round on 33a4a6f: a Moving / Spinning / Down row keeps its blocking code but has no waiting pill, and
  // the owner was read from the pill. An Ops Moving row asked for /api/item/TW1 with no owner and, after the
  // 409, showed the Product twin from the cache.
  h.reset();
  setStage("triage");
  const twin = (owner, subject) => ({ code: "TW1", owner, kind: "question", subject, status: "open", body: "", options: [] });
  let opsCard = twin("ops", "Ops twin");
  const routes = (m, p) => {
    if (!p.startsWith("/api/item/TW1")) return null;
    const owner = new URLSearchParams(p.split("?")[1] || "").get("owner");
    if (!owner) return { status: 409, body: { error: "ambiguous code" } };
    if (owner === "ops") return opsCard ? { body: opsCard } : { status: 404, body: { error: "not found" } };
    return owner === "product" ? { body: twin("product", "Product twin") } : { status: 404, body: { error: "not found" } };
  };
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes });
  mod.items = [...mod.items, twin("product", "Product twin")]; // Product's card is the one in the cache
  const itemCalls = () => calls.filter((c) => c.path.startsWith("/api/item/")).map((c) => c.path);
  for (const state of ["moving", "spinning", "down", "waiting_on_you"]) {
    const [row] = core.quietTeamRows([{ owner: "ops", state, blocking_code: "TW1" }], mod.workspaces || []);
    mod.closeDetail(cx);
    mod.openPulseTeam(row, cx);
    await cx.flush();
    assert.equal(itemCalls().at(-1), "/api/item/TW1?owner=ops", `${state}: asked for Ops's card`);
    assert.deepEqual([mod.detailCode, mod.detailOwner, mod.detailItem?.owner, mod.detailItem?.subject], ["TW1", "ops", "ops", "Ops twin"], state);
    assert.doesNotMatch(texts(byId(mod.render(cx), "mission-detail")), /Product twin/, state);
    assert.deepEqual([row.blockingCode, row.blockingOwner], ["TW1", "ops"], state);
  }
  // Ops's card is gone: Detail closes. The cached Product card with the same code is never shown in its place.
  opsCard = null;
  mod.closeDetail(cx);
  mod.openPulseTeam(core.quietTeamRows([{ owner: "ops", state: "moving", blocking_code: "TW1" }], mod.workspaces || [])[0], cx);
  assert.equal(mod.detailItem, null, "nothing from the cache while the request is out");
  await cx.flush();
  assert.deepEqual([mod.detailCode, mod.detailItem], [null, null]);
  // A row that cannot name its workspace opens the team (Agents), and asks for no card.
  const before = itemCalls().length;
  mod.openPulseTeam({ owner: "ops", blockingCode: "TW1", blockingOwner: "" }, cx);
  await cx.flush();
  assert.deepEqual([mod.missionView, mod.detailCode, itemCalls().length], ["agents", null, before]);
  await mod.close(cx);
});

test("S2-14z. An alert opens its own workspace's card: System 'Open card' and the quiet strip row, also for a code two workspaces share", async () => {
  // Before Security's review of 45a2930: both asked for the card by code alone, so an Ops alert whose code
  // Product also uses got the 409 and then Product's cached card.
  const twin = (owner, subject) => ({ code: "TW1", owner, kind: "question", subject, status: "open", body: "", options: [] });
  const CARDS = { ops: twin("ops", "Ops twin"), product: twin("product", "Product twin") };
  const routes = (m, p) => {
    if (!p.startsWith("/api/item/TW1")) return null;
    const owner = new URLSearchParams(p.split("?")[1] || "").get("owner");
    if (!owner) return { status: 409, body: { error: "ambiguous code" } };
    return CARDS[owner] ? { body: CARDS[owner] } : { status: 404, body: { error: "not found" } };
  };
  const issue = (business, extra = {}) => ({ business, business_label: business, issue_id: `${business}-1`, short_id: `${business.toUpperCase()}-1`, steer_card_code: "TW1", severity_label: "urgent", title: "Request failed", ...extra });
  const nowhere = issue("ops", { business: undefined, business_label: "Somewhere", issue_id: "lost-1", short_id: "LOST-1" });
  const alerts = { present: true, status: "watch", active_alerts: [issue("ops"), issue("product"), nowhere] };
  const itemCalls = (calls) => calls.filter((c) => c.path.startsWith("/api/item/")).map((c) => c.path);

  // System, Needs you (mission).
  h.reset();
  setStage("triage");
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes });
  mod.items = [...mod.items, CARDS.product]; // Product's card is the one in the cache
  const onLive = async (which) => { // Machine, with that one alert's row open (the list is an accordion)
    mod.closeDetail(cx);
    mod.setMissionView("machine", cx);
    await cx.flush();
    mod.system.data = { ...mod.system.data, alerts: [], incident_watch: alerts };
    const rows = core.needsYouModel(mod.system.data).rows;
    const idx = rows.findIndex((r) => r.incident && which(r.incident));
    if (!mod.system.openTiles.has(rows[idx].key)) click(mod.render(cx), `sys-needs-face-${rows[idx].id}`, cx);
    return { idx, row: rows[idx] };
  };
  for (const owner of ["ops", "product"]) {
    const { idx } = await onLive((a) => a.business === owner);
    click(mod.render(cx), `sys-alert-open-${idx}`, cx);
    await cx.flush();
    assert.equal(itemCalls(calls).at(-1), `/api/item/TW1?owner=${owner}`);
    assert.deepEqual([mod.missionView, mod.detailCode, mod.detailOwner, mod.detailItem?.owner, mod.detailItem?.subject], ["deck", "TW1", owner, owner, CARDS[owner].subject]);
    const tree = mod.render(cx);
    assert.match(texts(byId(tree, "mission-detail")), new RegExp(CARDS[owner].subject));
    assert.doesNotMatch(texts(byId(tree, "mission-detail")), new RegExp(CARDS[owner === "ops" ? "product" : "ops"].subject), "never its twin");
  }
  // An alert that names no workspace: the row is there, with no "Open card", and nothing is asked for.
  const lost = await onLive((a) => a.short_id === "LOST-1");
  const live = mod.render(cx);
  assert.ok(byId(live, `sys-needs-body-${lost.row.id}`), "the alert's row is open");
  assert.equal(byId(live, `sys-alert-open-${lost.idx}`), null);
  assert.equal(byId(live, `sys-alert-close-${lost.idx}`), null, "and no 'Ask agent to close'");
  // "Ask agent to close" (Security round on 6f97e18) sends the alert's own workspace with the code.
  const closeouts = () => calls.filter((c) => c.method === "POST" && c.path === "/api/alert-close-request").map((c) => c.body);
  assert.deepEqual(closeouts(), []);
  for (const owner of ["ops", "product"]) {
    const { idx } = await onLive((a) => a.business === owner);
    click(mod.render(cx), `sys-alert-close-${idx}`, cx);
    await cx.flush();
    assert.deepEqual(closeouts().at(-1), { code: "TW1", closeout_kind: "fix_deployed", owner });
  }
  assert.equal(closeouts().length, 2);
  await onLive((a) => a.short_id === "LOST-1");
  const before = itemCalls(calls).length;
  mod.openCardFromSystem("TW1", cx);
  mod.openCardFromSystem("TW1", cx, "");
  await cx.flush();
  assert.deepEqual([mod.missionView, mod.detailCode, itemCalls(calls).length], ["machine", null, before], "no workspace: stays on Machine, asks for no card");
  await mod.close(cx);

  // The quiet strip (drawer): one row per card, each opening its own; the row with no workspace opens Live.
  h.reset();
  showPanel("steer-drawer");
  const st = missionState();
  st.items = [];
  const drawer = await bootSteer("drawer", st, { routes });
  drawer.mod.system.data = { ...(drawer.mod.system.data || {}), incident_watch: alerts };
  click(drawer.mod.render(drawer.cx), "steer-pulse-toggle", drawer.cx);
  for (const owner of ["ops", "product"]) {
    drawer.mod.closeDetail(drawer.cx);
    click(drawer.mod.render(drawer.cx), `quiet-alert-${owner}-TW1`, drawer.cx);
    await drawer.cx.flush();
    assert.equal(itemCalls(drawer.calls).at(-1), `/api/item/TW1?owner=${owner}`);
    assert.deepEqual([drawer.mod.detailCode, drawer.mod.detailOwner, drawer.mod.detailItem?.owner, drawer.mod.detailItem?.subject], ["TW1", owner, owner, CARDS[owner].subject]);
  }
  drawer.mod.closeDetail(drawer.cx);
  const asked = itemCalls(drawer.calls).length;
  click(drawer.mod.render(drawer.cx), "quiet-alert-2", drawer.cx);
  await drawer.cx.flush();
  assert.deepEqual([drawer.mod.detailCode, itemCalls(drawer.calls).length], [null, asked]);
  await drawer.mod.close(drawer.cx);
});

test("S2-14zb. The card's own 'Close in Sentry' (deck and Detail) asks for (its workspace, its code) or for nothing", async () => {
  // Security round on 9344b71: the card button handed the raw card to a handler that checked only for a truthy
  // code, and the client trimmed the code and dropped an empty owner. A stored " A1 " went out as A1 for ops,
  // and a card with no owner as the code alone.
  const alert = (code, owner) => ({ code, kind: "alert", ...(owner === undefined ? {} : { owner }), subject: `Alert ${JSON.stringify(code)}`, revision_count: 1,
    created_at: isoAgo(30000), alert_meta: { severity: "urgent", short_id: "WEB-1" } });
  const cases = [
    [alert("a1", "ops"), { code: "A1", owner: "ops", closeout_kind: "fix_deployed" }],  // a lowercase legacy twin
    [alert("AL7", "ops"), { code: "AL7", owner: "ops", closeout_kind: "fix_deployed" }],
    [alert(" A1 ", "ops"), null],  // padded: another row to the server
    [alert("a1 ", "ops"), null],
    [alert("ß1", "ops"), null],
    [alert("AL8", undefined), null],  // no workspace
    [alert("AL9", ""), null],
    [alert("AL10", null), null],
  ];
  for (const [item, want] of cases) {
    for (const where of ["card", "detail"]) {
      h.reset();
      if (where === "card") showPanel("steer-drawer"); // the deck's cards are the drawer's
      else setStage("triage");
      const state = missionState();
      state.items = [item];
      const { mod, cx, calls } = await bootSteer(where === "card" ? "drawer" : "mission", state);
      if (where === "detail") {
        mod.selectedIdx = 0;
        mod.detailCode = item.code;
        mod.detailOwner = item.owner || "";
        mod.detailItem = item;
      }
      const before = calls.length;
      const tree = mod.render(cx);
      const shown = `${where} ${JSON.stringify([item.code, item.owner])}`;
      assert.ok(byId(tree, `${where}-ack-${item.code}`), `${shown}: the alert card itself is drawn`);
      // On d5a9d8e the button was still drawn for a card it could send nothing for: a dead button.
      assert.equal(Boolean(byId(tree, `${where}-sentry-close-${item.code}`)), Boolean(want), `${shown}: the button is there only when it can ask`);
      if (want) click(tree, `${where}-sentry-close-${item.code}`, cx);
      else mod.handleAlertCloseout(item, cx); // and the handler behind it still sends nothing
      await cx.flush();
      const sent = calls.slice(before).filter((c) => c.method === "POST").map((c) => [c.path, c.body]);
      assert.deepEqual(sent, want ? [["/api/alert-close-request", want]] : [], `${where} ${JSON.stringify([item.code, item.owner])}`);
      assert.equal(mod.busyCode, null);
      await mod.close(cx);
    }
  }
});

test("S2-14za. A code twin stored in another spelling ('tw1' beside 'TW1') keeps its waiting card and its alert row, each opening its own card", async () => {
  // Security round on 6f97e18: the code was checked as stored, so the lowercase twin had no pill and no alert
  // row. It is read uppercased first, as the server finds a card by it; the workspace is never changed.
  const stored = { ops: "TW1", product: "tw1" };
  const twin = (owner) => ({ code: stored[owner], owner, kind: "question", subject: `${owner} twin`, status: "open", body: "", options: [] });
  const routes = (m, p) => {
    if (!/^\/api\/item\/tw1(\?|$)/i.test(p)) return null;
    const owner = new URLSearchParams(p.split("?")[1] || "").get("owner");
    if (!owner) return { status: 409, body: { error: "ambiguous code" } };
    return stored[owner] ? { body: twin(owner) } : { status: 404, body: { error: "not found" } };
  };
  const itemCalls = (calls) => calls.filter((c) => c.path.startsWith("/api/item/")).map((c) => c.path);

  // The waiting line in System (mission).
  h.reset();
  setStage("triage");
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes });
  const pulse = ["ops", "product"].map((owner) => ({ owner, state: "waiting_on_you", open_cards: 1, blocking_code: stored[owner], blocking_subject: `${owner} twin` }));
  for (const owner of ["ops", "product"]) {
    mod.closeDetail(cx);
    mod.setMissionView("agents", cx);
    await cx.flush();
    mod.system.data = { ...mod.system.data, pulse };
    if (!mod.system.openTiles.has(`team:${owner}`)) click(mod.render(cx), `sys-team-head-${owner}`, cx);
    click(mod.render(cx), `sys-team-card-${owner}-TW1`, cx);
    await cx.flush();
    assert.equal(itemCalls(calls).at(-1), `/api/item/TW1?owner=${owner}`);
    assert.deepEqual([mod.detailCode, mod.detailOwner, mod.detailItem?.owner, mod.detailItem?.subject], ["TW1", owner, owner, `${owner} twin`]);
    assert.match(texts(byId(mod.render(cx), "mission-detail")), new RegExp(`${owner} twin`));
  }
  // Security round on c340319: a padded or non-ASCII stored value is another row to the server (" tw1" is not
  // TW1, "ß1" is not SS1, "ſ1" is not S1), so it gets no waiting card, no jump and no card action on its alert.
  for (const bad of [" tw1", "tw1 ", "tw1\n", "ß1", "ſ1", "Ｔw1"]) {
    mod.closeDetail(cx);
    mod.setMissionView("machine", cx);
    await cx.flush();
    const alert = { business: "ops", business_label: "Ops", issue_id: "9", short_id: "OPS-9", steer_card_code: bad, severity_label: "urgent", title: "Request failed" };
    mod.system.data = { ...mod.system.data, alerts: [], pulse: [{ owner: "ops", state: "waiting_on_you", open_cards: 1, blocking_code: bad, blocking_subject: "Not this one" }],
      incident_watch: { present: true, status: "watch", active_alerts: [alert] } };
    const rows = core.needsYouModel(mod.system.data).rows;
    const idx = rows.findIndex((r) => r.incident);
    if (!mod.system.openTiles.has(rows[idx].key)) click(mod.render(cx), `sys-needs-face-${rows[idx].id}`, cx);
    const live = mod.render(cx);
    const shown = JSON.stringify(bad);
    assert.ok(byId(live, `sys-needs-body-${rows[idx].id}`), shown);
    assert.deepEqual([byId(live, `sys-alert-open-${idx}`), byId(live, `sys-alert-close-${idx}`)], [null, null], shown);
    // The team row lives on Agents: open, with no waiting card to jump to.
    mod.setMissionView("agents", cx);
    const agents = mod.render(cx);
    assert.ok(mod.system.openTiles.has("team:ops") && byId(agents, "sys-team-body-ops"), "the Ops row is open");
    assert.equal(byId(agents, "sys-team-cards-ops"), null, shown);
    const before = calls.length;
    const [quiet] = core.quietTeamRows(mod.system.data.pulse, mod.workspaces || []);
    assert.deepEqual([quiet.waiting, quiet.blockingCode], [null, ""], shown);
    mod.openPulseTeam(quiet, cx);
    await cx.flush();
    assert.deepEqual([mod.detailCode, calls.slice(before).filter((c) => c.path.startsWith("/api/item/") || c.path === "/api/alert-close-request")], [null, []], shown);
  }
  await mod.close(cx);

  // The quiet strip's alert rows (drawer), from alert cards as they are stored.
  h.reset();
  showPanel("steer-drawer");
  const st = missionState();
  st.items = [];
  const drawer = await bootSteer("drawer", st, { routes });
  drawer.mod.activeAlerts = ["ops", "product"].map((owner) => ({ ...twin(owner), alert_meta: { severity: "urgent" } }));
  click(drawer.mod.render(drawer.cx), "steer-pulse-toggle", drawer.cx);
  for (const owner of ["ops", "product"]) {
    drawer.mod.closeDetail(drawer.cx);
    click(drawer.mod.render(drawer.cx), `quiet-alert-${owner}-TW1`, drawer.cx);
    await drawer.cx.flush();
    assert.equal(itemCalls(drawer.calls).at(-1), `/api/item/TW1?owner=${owner}`);
    assert.deepEqual([drawer.mod.detailCode, drawer.mod.detailOwner, drawer.mod.detailItem?.owner, drawer.mod.detailItem?.subject], ["TW1", owner, owner, `${owner} twin`]);
  }
  await drawer.mod.close(drawer.cx);
});

test("S2-14. Fleet parity: Agents (one card per workspace, no Catch me up) | Machine (Needs you, vitals, Playbooks; 2 columns); drawer 1 column", async () => {
  h.reset();
  setStage("triage");
  h.agentsList = [{ address: "t-1", tab_name: "product-orchestrator", status: "working", space: "s1" }];
  h.spacesList = [{ id: "s1", name: "Product" }, { id: "s2", name: "Ops" }];  // an agent is found inside its workspace's space
  const { mod, cx, calls } = await bootSteer("mission");
  // "system" is an accepted alias: Fleet always lands on Agents, even with an urgent incident (one line names it).
  mod.setMissionView("system", cx);
  await cx.flush();
  assert.equal(mod.missionView, "agents");
  let tree = mod.render(cx);
  for (const id of ["agents-alert-line", "sys-teams", "sys-team-product", "agents-card-product", "agents-card-ops"]) {
    assert.ok(byId(tree, id), `missing #${id}`);
  }
  // Needs you lists the legacy alert line and the incident it does not name: the line counts both.
  assert.match(texts(byId(tree, "agents-alert-line")), /2 alerts · .*Machine ›/);
  assert.equal(byId(tree, "sys-team-catchup-product"), null, "Catch me up lives in Playbooks > On demand only");
  assert.doesNotMatch(texts(byId(tree, "sys-teams")), /Catch me up|standby/);
  for (const id of ["sys-pools", "sys-vitals", "sys-needs", "sys-pb-filters"]) assert.equal(byId(tree, id), null, `#${id} is Machine's`);
  assert.equal(texts(byId(tree, "sys-teams-h")), "TEAMS · 1 ACTIVE");
  assert.equal(texts(byId(tree, "sys-team-head-product")), "◆ Product › 1 of 1 agent · waiting on you");
  assert.match(texts(byId(tree, "sys-team-line-ops")), /^0 of 1 agent · working$/, "the server's word for the team, over its roster");
  const cardIds = (byId(tree, "sys-teams").items || []).map((n) => n.nodeId).filter((id) => id !== "sys-teams-h");
  assert.deepEqual(cardIds, ["agents-card-product", "agents-card-ops"], "worst state first: waiting on you above working");
  tree = mod.render(cx);
  assert.equal(byId(tree, "sys-product-agent-product-orchestrator"), null, "roles hide until the team is expanded");
  click(tree, "sys-team-head-product", cx);
  tree = mod.render(cx);
  h.runCalls = [];
  click(tree, "sys-product-agent-product-orchestrator", cx);
  assert.deepEqual(h.runCalls.at(-1), { cmd: "pane.focus", args: { terminal: "t-1" } });

  // The alert line opens Machine: Needs you with every alert's actions, the vitals, then Playbooks (column B).
  click(tree, "agents-alert-line", cx);
  await cx.flush();
  assert.equal(mod.missionView, "machine");
  tree = mod.render(cx);
  for (const id of ["sys-refresh", "sys-needs", "sys-col-a", "sys-col-b", "sys-playbooks", "sys-pb-filters"]) assert.ok(byId(tree, id), `missing #${id}`);
  // This fixture predates tiles[]: Machine keeps the legacy Pools + Host Vitals cards as its vitals.
  for (const id of ["sys-pools", "sys-vitals", "sys-incident-watch"]) assert.ok(byId(tree, id), `#${id} is Machine's legacy vitals`);
  assert.ok(byId(byId(tree, "sys-col-b"), "sys-playbooks"), "Playbooks sit in the second column");
  assert.equal(byId(tree, "sys-teams"), null, "teams live on Agents");
  assert.equal(byId(tree, "sys-pulse"), null, "no separate Team Pulse card");
  click(tree, "sys-refresh", cx);
  await cx.flush();
  assert.ok(calls.some((c) => c.path === "/api/system?refresh=1"));
  const incident = core.needsYouModel(mod.system.data).rows.find(r => r.kind === "incident");
  click(tree, `sys-needs-face-${incident.id}`, cx);
  tree = mod.render(cx);
  click(tree, "sys-alert-close-0", cx);
  await cx.flush();
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/api/alert-close-request"));
  assert.equal(calls.some((c) => c.method === "POST" && /\/catchup$/.test(c.path)), false, "Fleet asks no team to catch up");
  // The old Playbooks job lands on Machine.
  assert.equal(byId(tree, "mission-view-playbooks"), null);
  mod.setMissionView("playbooks", cx);
  assert.equal(mod.missionView, "machine");
  await mod.close(cx);

  h.reset();
  showPanel("steer-drawer");
  const d = await bootSteer("drawer");
  d.mod.setMissionView("system", d.cx);
  await d.cx.flush();
  let dt = d.mod.render(d.cx);
  assert.equal(d.mod.drawerTab, "agents");
  assert.equal(byId(dt, "steer-drawer-tabs"), null, "no drawer mini-tabs (the top bar picks the job)");
  assert.ok(byId(dt, "sys-teams"));
  // The bar's Machine job (nav, no target) moves a docked drawer too.
  d.mod.setMissionView("live", d.cx);
  await d.cx.flush();
  dt = d.mod.render(d.cx);
  assert.equal(d.mod.drawerTab, "machine");
  assert.equal(d.mod.currentJob(), "machine");
  assert.ok(byId(dt, "sys-needs"));
  assert.ok(byId(dt, "sys-pb-filters"));
  assert.equal(byId(dt, "sys-col-b"), null, "one column in the drawer");
  assert.equal(byId(dt, "sys-seg-bar"), null, "no pinned bottom tab bar in Herdr");
  await d.mod.close(d.cx);
});

test("D454 Desktop: true counts on closed boxes; opening a box drains every capped page without a more control", async () => {
  h.reset();
  setStage("triage");
  const counts = { ops: 73, product: 51, personal: 4 };
  const rows = (owner, from, n) => Array.from({ length: n }, (_, i) => ({
    code: `${owner === "ops" ? "O" : "P"}${from + i + 1}`, owner, kind: "question", title: `Completed ${from+i+1}`,
    turns: 2, last_at: isoAgo(i*1000), outcome: { type: "chose", letter: "A", text: "steer: Ship it" },
  }));
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes: (m, p) => {
    if (!p.startsWith("/api/recent")) return null;
    const q = new URLSearchParams(p.split("?")[1]), owner = q.get("owner");
    if (!owner) return { body: { items: rows("ops", 0, 30), counts, more: { ops: { left: 43, before: "30" }, product: { left: 51, before: "0" }, personal: { left: 4, before: "0" } } } };
    const start = Number(q.get("before")), n = Math.min(30, counts[owner] - start), end = start + n;
    return { body: { items: rows(owner, start, n), counts: { [owner]: counts[owner] }, more: end < counts[owner] ? { [owner]: { left: counts[owner]-end, before: String(end) } } : {} } };
  }});
  mod.activity.segment = "history";
  mod.activity.collapsed = new Set(Object.keys(counts));
  mod.setMissionView("you", cx);
  await cx.flush();
  let tree = mod.render(cx);
  assert.equal(calls.filter(c => c.path.startsWith("/api/recent")).length, 1);
  assert.match(texts(byId(tree, "activity-history-head-product")), /51 threads/);
  assert.match(texts(byId(tree, "activity-seg-history")), /128/);
  assert.doesNotMatch(texts(tree), /Load more|Load remaining/);
  assert.equal(byId(tree, "activity-row-P1"), null);
  click(tree, "activity-history-head-product", cx);
  await cx.flush();
  tree = mod.render(cx);
  assert.equal(mod.activity.items.filter(r => r.owner === "product").length, 51);
  assert.ok(byId(tree, "activity-row-P51"));
  assert.match(texts(byId(tree, "activity-row-P1")), /Chose A.*Ship it/);
  assert.doesNotMatch(texts(tree), /Load more|Load remaining|steer:/);
  assert.equal(calls.filter(c => c.path.includes("owner=personal")).length, 0);
  click(tree, "activity-history-head-ops", cx);
  await cx.flush();
  tree = mod.render(cx);
  assert.equal(mod.activity.items.filter(r => r.owner === "ops").length, 73);
  assert.ok(byId(tree, "activity-row-O73"));
  assert.match(texts(byId(tree, "activity-seg-history")), /128/);
  // The same range/search and scoped root navigation still apply to the full list.
  click(tree, "activity-history-search", cx);
  mod.historyInput.set_value('foo"bar* (OR) --');
  const { onHistorySearchKey } = await import(path.join(MOD_DIR, "activity.js"));
  onHistorySearchKey(mod, { key: "enter" }, cx);
  await cx.flush();
  assert.ok(calls.some(c => c.path.includes("window=all") && c.path.includes(`q=${encodeURIComponent('foo"bar* (OR) --')}`)));
  click(mod.render(cx), "activity-row-P1", cx);
  await cx.flush();
  assert.equal(mod.detailCode, "P1");
  await mod.close(cx);
});

test("S2-15c. D422 R2-5: reopening Activity or a new-day poll refreshes even paged ledgers", async (t) => {
  h.reset();
  setStage("triage");
  let clock = Date.now();
  t.mock.method(Date, "now", () => clock);
  let n = { product: 13, ops: 12 };
  const row = (code, owner) => ({ code, root_code: code, owner, kind: "question", turns: 1, title: code, last_at: new Date(clock - 1000).toISOString(), outcome: { type: "read", text: "" } });
  const recent = (p) => (/owner=ops/.test(p)
    ? { items: Array.from({ length: n.ops - 1 }, (_, i) => row(`R${i + 9}`, "ops")), counts: { ops: n.ops }, more: {}, has_more: false }
    : { items: [row("R1", "product"), row("R2", "ops")], counts: { ...n }, more: { ops: { left: n.ops - 1, before: "2026-12-09T18:00:00Z~7" } }, has_more: true, stats: { cleared_today: 30, threads_today: n.product + n.ops } });
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/recent") ? { body: recent(p) } : null) });
  const asked = () => calls.filter((c) => c.path.startsWith("/api/recent")).length;
  const tab = () => texts(byId(mod.render(cx), "activity-seg-history")).replace(/\D+/g, "");
  mod.activity.collapsed.add("ops");
  mod.activity.segment = "history";
  mod.setMissionView("you", cx);
  await cx.flush();
  assert.deepEqual([asked(), tab()], [1, "25"]);
  // Away on the Deck while three more threads finish, then back: the cached 25 does not outlive the visit.
  n = { product: 15, ops: 13 };
  mod.setMissionView("deck", cx);
  mod.setMissionView("you", cx);
  await cx.flush();
  assert.deepEqual([asked(), tab()], [2, "28"], "reopening Activity asks for a fresh page 1");
  // Left open overnight: a poll finds the ledger stale and replaces yesterday's numbers.
  mod.refresh(cx);
  await cx.flush();
  assert.equal(asked(), 2, "a fresh ledger is not asked for again on every poll");
  n = { product: 1, ops: 2 };
  clock += 8 * 3600e3;
  mod.refresh(cx);
  await cx.flush();
  assert.deepEqual([asked(), tab()], [3, "3"], "the first poll of the new day refreshes it");
  // Expanded rows refresh on reopen, then finish loading again.
  click(mod.render(cx), "activity-history-head-ops", cx);
  await cx.flush();
  assert.ok(byId(mod.render(cx), "activity-row-R9"), "the expanded page");
  const paged = asked();
  n = { product: 9, ops: 9 };
  clock += 86400e3;
  mod.setMissionView("deck", cx);
  mod.setMissionView("you", cx);
  mod.refresh(cx);
  await cx.flush();
  assert.equal(asked(), paged + 2, "reopen refreshes page 1 and finishes the expanded group");
  assert.ok(byId(mod.render(cx), "activity-row-R9"), "expanded pages are kept");
  await mod.close(cx);
});

test("S2-15d. D422 R2-4/R2-6: cards page side by side; an older server drains its list automatically", async () => {
  h.reset();
  setStage("triage");
  const row = (code, owner) => ({ code, root_code: code, owner, kind: "question", turns: 1, title: code, last_at: isoAgo(1000), outcome: { type: "read", text: "" } });
  const at = (left) => ({ left, before: "2026-12-09T18:00:00Z~7" });
  let legacy = false;
  const recent = (p) => {
    if (legacy) return /offset=2&/.test(p) ? { items: [row("R7", "ops")], total: 3, has_more: false } : { items: [row("R1", "product"), row("R2", "ops")], total: 3, has_more: true };
    if (/owner=ops/.test(p)) return { items: Array.from({ length: 8 }, (_, i) => row(`R${i + 8}`, "ops")).concat(row("R5", "product")), counts: { ops: 9, product: 99 }, more: {}, has_more: false };
    if (/owner=product/.test(p)) return { items: [row("R9", "product")], counts: { product: 6 }, more: { product: at(4) }, has_more: true };
    return { items: [row("R1", "product"), row("R2", "ops")], counts: { product: 6, ops: 9 }, more: { product: at(5), ops: at(8) }, has_more: true };
  };
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/recent") ? { body: recent(p) } : null) });
  mod.activity.collapsed = new Set(["ops", "product"]);
  mod.activity.segment = "history";
  mod.setMissionView("you", cx);
  await cx.flush();
  let tree = mod.render(cx);
  // Two cards tapped before either answers: both pages are asked for and both land.
  click(tree, "activity-history-head-product", cx);
  click(tree, "activity-history-head-ops", cx);
  tree = mod.render(cx);
  assert.match(texts(byId(tree, "activity-history-group-product")), /Loading threads/);
  await cx.flush();
  assert.deepEqual(calls.filter((c) => /owner=/.test(c.path)).map((c) => c.path.match(/owner=(\w+)/)[1]), ["product", "ops"]);
  tree = mod.render(cx);
  assert.ok(byId(tree, "activity-row-R9") && byId(tree, "activity-row-R8"), "neither page cancelled the other");
  assert.equal(byId(tree, "activity-row-R5"), null, "a card's page adds only its own rows");
  const head = (owner) => texts(byId(tree, `activity-history-head-${owner}`));
  assert.match(head("product"), /6 threads/, "and only its own count");
  assert.match(head("ops"), /9 threads/);
  assert.match(texts(byId(tree, "activity-history-retry-product")), /Retry/);
  assert.equal(byId(tree, "activity-load-more-ops"), null);
  // An older server: no counts and no per-workspace numbers, only has_more. One list-wide button pages by offset.
  legacy = true;
  click(tree, "activity-window-week", cx);
  await cx.flush();
  tree = mod.render(cx);
  assert.equal(byId(tree, "activity-load-more-product"), null);
  assert.equal(byId(tree, "activity-load-more"), null);
  assert.ok(calls.some((c) => /offset=2&limit=30&group=thread&window=week$/.test(c.path)), "the old server's next page");
  tree = mod.render(cx);
  assert.ok(byId(tree, "activity-row-R7"), "the later page is reachable");
  assert.equal(byId(tree, "activity-load-more"), null, "and the button goes with the last page");
  await mod.close(cx);
});

test("S2-15e. D422 R3: a History row opens its own workspace's card; a stale cursor reloads page 1; `constructor` is a workspace", async () => {
  h.reset();
  setStage("triage");
  const row = (code, owner, title = code) => ({ code, root_code: code, owner, kind: "question", turns: 1, title, last_at: isoAgo(1000), outcome: { type: "read", text: "" } });
  const cursor = "2026-12-09T18:00:00Z~7~0123456789abcdef";
  // A legacy import left A1 in both Ops and Product.
  const CARDS = {
    ops: { code: "A1", owner: "ops", kind: "question", subject: "Ops twin", status: "answered" },
    product: { code: "A1", owner: "product", kind: "question", subject: "Product twin", status: "answered" },
  };
  let exact = true;
  let day = 1;
  const routes = (m, p) => {
    if (p.startsWith("/api/item/A1")) {
      if (!exact) return { body: CARDS.product }; // a server that ignores ?owner=
      const owner = new URLSearchParams(p.split("?")[1] || "").get("owner");
      if (!owner) return { status: 409, body: { error: "ambiguous code" } };
      return CARDS[owner] ? { body: CARDS[owner] } : { status: 404, body: { error: "not found" } };
    }
    if (!p.startsWith("/api/recent")) return null;
    if (/owner=/.test(p)) return { body: { items: [], counts: {}, more: {}, has_more: false, stale: true } }; // the day rolled over
    return day === 1
      ? { body: { items: [row("A1", "ops", "Ops twin"), row("A1", "product", "Product twin"), row("C1", "constructor")],
        counts: { ops: 7, product: 1, constructor: 4 }, more: {}, has_more: false } }
      : { body: { items: [], counts: {}, more: {}, has_more: false } };
  };
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes });
  mod.activity.segment = "history";
  mod.setMissionView("you", cx);
  await cx.flush();
  let tree = mod.render(cx);
  const group = (owner) => byId(tree, `activity-history-group-${owner}`);
  const itemCalls = () => calls.filter((c) => c.path.startsWith("/api/item/")).map((c) => c.path);
  // R3-3: a workspace called `constructor` keeps its card, rows, total and cursor.
  assert.match(texts(byId(tree, "activity-history-head-constructor")), /4 threads/);
  assert.ok(byId(group("constructor"), "activity-row-C1"));
  assert.equal(byId(tree, "activity-load-more-constructor"), null);
  assert.equal(texts(byId(tree, "activity-seg-history")).replace(/\D+/g, ""), "12", "7 + 1 + 4");
  // R3-1: the two A1 rows are two rows, and each opens the card of its own workspace.
  for (const owner of ["ops", "product"]) {
    click(group(owner), "activity-row-A1", cx);
    await cx.flush();
    assert.deepEqual([mod.detailCode, mod.detailOwner, mod.detailItem?.owner, mod.detailItem?.subject], ["A1", owner, owner, CARDS[owner].subject]);
    assert.equal(itemCalls().at(-1), `/api/item/A1?owner=${owner}`);
    // A poll refreshes the open Detail from the same workspace.
    mod.refresh(cx);
    await cx.flush();
    assert.equal(itemCalls().at(-1), `/api/item/A1?owner=${owner}`);
    assert.equal(mod.detailItem.owner, owner);
    mod.closeDetail(cx);
    assert.equal(mod.detailOwner, "");
    tree = mod.render(cx);
  }
  // A server that ignores ?owner= answers Product for both rows: the Ops row shows nothing, never Product's card.
  exact = false;
  click(group("ops"), "activity-row-A1", cx);
  await cx.flush();
  assert.deepEqual([mod.detailCode, mod.detailItem], [null, null], "refused and closed");
  click(group("product"), "activity-row-A1", cx);
  await cx.flush();
  assert.equal(mod.detailItem?.subject, "Product twin");
  mod.closeDetail(cx);
  // The client by itself: a card that is not the asked workspace's is an error, and the workspace id is encoded.
  const client = mod.client();
  await assert.rejects(client.getItem("A1", "ops"), /not found in this workspace/);
  await assert.rejects(client.getItem("A1", "a&b=c d"));
  assert.equal(itemCalls().at(-1), "/api/item/A1?owner=a%26b%3Dc%20d");
  exact = true;
  await assert.rejects(client.getItem("A1"), (err) => err.status === 409, "by code alone the shared code is refused by the server");
  // R3-2: Load more after midnight. The server refuses the cursor; page 1 of the new day replaces everything.
  day = 2;
  tree = mod.render(cx);
  const recent = () => calls.filter((c) => c.path.startsWith("/api/recent")).map((c) => c.path);
  const before = recent().length;
  mod.activity.more = { ops: { left: 6, before: cursor } };
  const { loadActivity } = await import(path.join(MOD_DIR, "activity.js"));
  loadActivity(mod, cx, { owner: "ops" });
  await cx.flush();
  const sent = recent().slice(before);
  assert.equal(sent.length, 2, "the card's page, then page 1 again with no second click");
  assert.match(sent[0], /owner=ops&group=thread&window=today&before=2026-12-09T18%3A00%3A00Z~7~0123456789abcdef$/);
  assert.match(sent[1], /^\/api\/recent\?offset=0&limit=30&group=thread&window=today$/);
  tree = mod.render(cx);
  assert.equal(byId(tree, "activity-row-A1"), null, "none of yesterday's rows stays under the new day");
  assert.equal(byId(tree, "activity-history-group-ops"), null);
  assert.match(texts(byId(tree, "activity-history-empty")), /Nothing cleared today/);
  assert.equal(texts(byId(tree, "activity-seg-history")).replace(/\D+/g, ""), "", "and no number of the old day");
  assert.equal(mod.activity.paged, false);
  await mod.close(cx);
});

test("S2-15f. D422 R4-1: while a History row's card loads, no shortcut or preview falls back to the cached twin", async () => {
  h.reset();
  setStage("triage");
  const row = (code, owner, title) => ({ code, root_code: code, owner, kind: "action", turns: 2, title, last_at: isoAgo(1000), outcome: { type: "read", text: "" } });
  // A legacy import left A20 in two workspaces. Product's is open, so it is in the cached queue. Ops's is archived:
  // it is nowhere in the cache, and its History row is the only way to it.
  const state = missionState();
  state.items = [{ code: "A20", kind: "action", owner: "product", target_agent: "product-orchestrator", subject: "Product twin (open)", revision_count: 1, created_at: isoAgo(60000) }];
  state.parked_actions = [];
  const OPS = { code: "A20", owner: "ops", kind: "action", subject: "Ops twin (archived)", status: "answered",
    thread: [{ code: "A19", kind: "card", subject: "Ops root", state: "answered", created_at: isoAgo(9e6) }, { code: "A20", kind: "card", parent_code: "A19", subject: "Ops twin (archived)", state: "answered", created_at: isoAgo(8e6) }] };
  let release = null;
  const routes = (m, p) => {
    if (p === "/api/item/A20?owner=ops") return new Promise((resolve) => { release = () => resolve({ body: OPS }); }); // a slow GET
    if (p.startsWith("/api/item/A19")) return { body: { code: "A19", owner: new URLSearchParams(p.split("?")[1] || "").get("owner"), kind: "action", subject: "Ops root", status: "answered" } };
    if (p.startsWith("/api/recent")) return { body: { items: [row("A20", "ops", "Ops twin (archived)")], counts: { ops: 1 }, more: {}, has_more: false } };
    return null;
  };
  const { mod, cx, calls } = await bootSteer("mission", state, { routes });
  mod.activity.segment = "history";
  mod.setMissionView("you", cx);
  await cx.flush();
  const writes = () => calls.filter((c) => c.method !== "GET");
  click(mod.render(cx), "activity-row-A20", cx);
  await cx.flush();
  // The GET for Ops's card is still out. Detail is open on (ops, A20) and holds no card yet.
  assert.deepEqual([mod.detailCode, mod.detailOwner, mod.detailItem, typeof release], ["A20", "ops", null, "function"]);
  assert.equal(mod.findLocalItem("A20", "product")?.subject, "Product twin (open)", "the twin is cached, one lookup away");
  assert.equal(mod.missionDetailItem(), null, "the Detail canvas shows nothing of Product's");
  assert.equal(triage.triageTarget(mod), null, "a shortcut has no card to act on");
  assert.equal(mod.findLocalItem("A20"), null, "any lookup of the open Detail's code means its workspace");
  assert.equal(mod.detailTarget(), null);
  for (const key of ["d", "y", "n", "g", "r", "s", "p", "f", "x", "space", "1", "a"]) {
    mod.lastTriage = null;
    triage.handleTriageKey(mod, { key }, cx);
    await cx.flush();
    assert.deepEqual([writes(), mod.busyCode, mod.replyOpenCode, mod.snoozeOpenCode, mod.fixOpenCode], [[], null, null, null, null], `key ${key} acted on the cached twin`);
  }
  assert.doesNotMatch(texts(mod.render(cx)), /Product twin \(open\)/, "nothing of the other workspace is drawn while Ops's card loads");
  // The GET lands: Detail is Ops's card, and shortcuts act on exactly that row.
  release();
  await cx.flush();
  assert.deepEqual([mod.detailItem?.owner, triage.triageTarget(mod)?.subject, mod.missionDetailItem()?.owner], ["ops", "Ops twin (archived)", "ops"]);
  assert.deepEqual(writes(), []);
  await mod.close(cx);
});

test("S2-15g. D422 R4-1: a Thread turn opens its own card, in the workspace the thread was walked in", async () => {
  h.reset();
  setStage("triage");
  // D10 is open in Product. Its thread has an earlier turn, D9, and another workspace holds a D9 of its own.
  const state = missionState();
  state.items[0].thread = [{ code: "D9", kind: "card", subject: "Earlier turn", state: "answered", created_at: isoAgo(9e6) },
    { code: "D10", kind: "card", parent_code: "D9", subject: "Ship onboarding?", created_at: isoAgo(90000) }];
  const D9 = { product: { code: "D9", owner: "product", kind: "question", subject: "Earlier turn", status: "answered" },
    ops: { code: "D9", owner: "ops", kind: "question", subject: "Ops's own D9", status: "answered" } };
  const routes = (m, p) => {
    if (!p.startsWith("/api/item/D9")) return null;
    const owner = new URLSearchParams(p.split("?")[1] || "").get("owner");
    return owner ? { body: D9[owner] } : { status: 409, body: { error: "ambiguous code" } };
  };
  const { mod, cx, calls } = await bootSteer("mission", state, { routes });
  mod.openDetail("D10", cx);
  await cx.flush();
  assert.equal(mod.detailOwner, "", "a queue card is opened by code; its turns still carry its workspace");
  const tree = mod.render(cx);
  assert.equal(byId(tree, "detail-thread-D10-1").handlers.click, undefined, "the open card's own turn is not a link to itself");
  click(tree, "detail-thread-D10-0", cx);
  await cx.flush();
  assert.equal(calls.filter((c) => c.path.startsWith("/api/item/")).at(-1).path, "/api/item/D9?owner=product");
  assert.deepEqual([mod.detailCode, mod.detailOwner, mod.detailItem?.owner, mod.detailItem?.subject], ["D9", "product", "product", "Earlier turn"]);
  await mod.close(cx);
});

test("S2-15b. History: a window switch, closing search, or Clear cancels the pending 250ms search", async () => {
  const act = await import(path.join(MOD_DIR, "activity.js"));
  let value = "", queued = [];
  const v = { closed: false, client: () => null, activity: { window: "today", q: "", searchSeq: 0, searchOpen: true, items: [] },
    historyInput: { value: () => value, set_value: (x) => { value = x; }, focus() {} } };
  const cx = { notify() {}, timer: { after: (_ms, fn) => queued.push(fn) } };
  const fire = () => queued.splice(0).forEach((fn) => fn());
  value = "checkout";
  act.onHistorySearchKey(v, { key: "k" }, cx);
  act.setHistoryWindow(v, "earlier", cx);
  value = "checkout";
  fire();
  assert.deepEqual([v.activity.window, v.activity.q], ["all", ""], "window kept, no stale q");
  act.onHistorySearchKey(v, { key: "k" }, cx);
  act.toggleHistorySearch(v, cx);
  value = "checkout";
  fire();
  assert.equal(v.activity.q, "", "closing search cancels it");
  act.onHistorySearchKey(v, { key: "k" }, cx);
  act.setHistoryQuery(v, "", cx);
  fire();
  assert.equal(v.activity.q, "", "Clear cancels it");
});

test("S2-16. Terminal link handler: valid card URLs open Mission Control; malicious links pass untouched", async () => {
  h.reset();
  const ok = link.planCardLink("https://steer.example/deck?x=1&card=PS12", h.layoutTree, null, 1000);
  assert.equal(ok.result, "handled");
  assert.equal(ok.code, "PS12");
  assert.equal(ok.nav.target, "mission");
  assert.deepEqual(ok.commands, [["layout.show", { id: "triage-steer" }]]);
  const evil = [
    "javascript:alert(1)//?card=PS12",
    "https://user:pw@steer.example/?card=PS12",
    "https://steer.example/?card=PS12&card=D1",
    "https://steer.example/?card=ps12",
    "https://steer.example/?card=PS12345678",
    "https://steer.example/?card=__proto__",
    "https://steer.example/\n?card=PS12",
    `https://steer.example/?pad=${"a".repeat(3000)}&card=PS12`,
    "file:///etc/passwd?card=PS12",
    "",
  ];
  for (const raw of evil) assert.equal(link.planCardLink(raw, h.layoutTree, null, 1000).result, "pass", raw.slice(0, 60));
  // Outside a layout with any steer block: pass to the browser.
  assert.equal(link.planCardLink("https://steer.example/?card=PS12", { id: "root", children: [{ id: "x", content: { tab: "active" } }] }, null, 1).result, "pass");

  assert.equal(await link.handleLink({ link: { url: "https://steer.example/?card=PS12" }, source: {} }), "handled");
  const stored = h.sharedStore[bus.NAV_KEY];
  assert.equal(stored.code, "PS12");
  assert.equal(JSON.stringify(stored).includes("steer.example"), false, "the URL never enters shared()");
  assert.equal(await link.handleLink({ link: { url: "https://steer.example/?card=<x>" } }), "pass");
  assert.equal(await link.handleLink(null), "pass");
});

// ---- E. Quiet Balance Deck strip --------------------------------------------------------------

test("S2-17. summarizeQuietPulseStrip: one calm line, tone, segments; prototype-safe", () => {
  assert.deepEqual(core.summarizeQuietPulseStrip({}), { tone: "calm", text: "All calm", segments: [], teams: [] });
  const s = core.summarizeQuietPulseStrip({
    pulse: [{ owner: "product", state: "moving" }, { owner: "ops", state: "spinning" }, { owner: "__proto__", state: "down" }],
    alerts: [{ severity: "urgent" }], parkedCount: 2, completedToday: 3,
  });
  assert.equal(s.tone, "urgent");
  // "spinning" is the old word for stalled: it is named, and never counted as an active team.
  assert.equal(s.text, "1 alert · 1 stalled · 1 team active · 2 parked · 3 done today");
  assert.deepEqual(s.teams.map((t) => t.owner), ["product", "ops"]);
  assert.equal(core.summarizeQuietPulseStrip({ alerts: [{}] }).text, "1 alert · All else calm");
  assert.equal(core.summarizeQuietPulseStrip({ parkedCount: 2 }).text, "2 parked");
  assert.equal(core.summarizeQuietPulseStrip({ pulse: [{ owner: "ops", state: "down" }] }).tone, "urgent");
  assert.equal(core.completedTodayFromStats(JSON.parse('{"__proto__":{"cleared_today":9}}')), 0);
});

test("S2-18. Herdr quiet strip: dot + one line + chevron, no Daily Pulse; expands to alerts, parked and teams (no Catch me up)", async () => {
  h.reset();
  showPanel("steer-drawer");
  const st = missionState();
  st.items = [];
  const { mod, cx, calls } = await bootSteer("drawer", st);
  let tree = mod.render(cx);
  const strip = byId(tree, "steer-quiet-strip");
  assert.ok(strip);
  assert.equal(/Daily Pulse/.test(texts(tree)), false);
  assert.match(texts(byId(tree, "steer-quiet-summary")), /1 parked|parked/);
  assert.ok(byId(tree, "balance-author"), "author line");
  assert.ok((byId(tree, "balance-author").props.pb ?? 0) >= 10, "generous spacing under the author");
  assert.equal(byId(tree, "quiet-parked"), null, "collapsed by default");
  click(tree, "steer-pulse-toggle", cx);
  tree = mod.render(cx);
  assert.ok(byId(tree, "quiet-parked"));
  assert.ok(byId(tree, "quiet-team-product"));
  // Each Live Teams chip is one of the five status words (a waiting team names its card instead).
  const labels = new Set(core.TEAM_STATUSES.map((x) => x.label));
  for (const row of core.quietTeamRows(mod.dailyPulse, mod.workspaces)) {
    assert.equal(texts(byId(tree, `quiet-team-chip-${row.owner}`)), row.chip);
    assert.ok(row.waiting ? row.chip === row.waiting.subject : labels.has(row.chip), `${row.owner}: ${row.chip}`);
    assert.equal(byId(tree, `quiet-catchup-${row.owner}`), null, "Catch me up lives in Playbooks > On demand only");
  }
  assert.doesNotMatch(texts(byId(tree, "steer-quiet-strip")), /Catch me up|Moving|Parked\b(?! Actions)|Clear\b|Spinning|Caught up/);
  await cx.flush();
  assert.equal(calls.some((c) => c.method === "POST" && /\/catchup$/.test(c.path)), false);
  click(tree, "quiet-parked", cx);
  assert.equal(mod.shelves.parked, true, "Parked Actions jumps to My Actions");
  await mod.close(cx);
});

test("S2-19. Every shared() write across a full session is allowlisted, regex-valid and secret-free", async () => {
  h.reset();
  setStage("triage");
  const token = ["sk", "live", "x".repeat(20)].join("_");
  h.files.set(auth.configFilePath(), JSON.stringify({ url: BASE, token, poll_ms: 8000 }));
  const { mod, cx } = await bootSteer("mission");
  cx.timers[0]?.fn(cx);
  await cx.flush();
  mod.poller.announceChange();
  await link.handleLink({ link: { url: "https://steer.example/?card=D10" } });
  const allowed = new Set([bus.BADGE_KEY, bus.POLLER_KEY, bus.NAV_KEY]);
  assert.ok(h.sharedSets.length >= 3);
  for (const [k, v] of h.sharedSets) {
    assert.ok(allowed.has(k), `unexpected shared key ${k}`);
    const blob = JSON.stringify(v);
    const leak = new RegExp([["sk", "live"].join("_"), ["gh", "p_"].join(""), "https?:", "Bearer", "token", "Ship onboarding", "Rotate staging"].join("|"), "i");
    assert.equal(leak.test(blob), false, `${k} leaked: ${blob.slice(0, 120)}`);
  }
  await mod.close(cx);
});

test("S2-20. Quick Dump role never polls and never clears the Dock badge; mission close releases inputs", async () => {
  h.reset();
  const { mod, cx, calls } = await bootSteer("dump");
  assert.deepEqual(cx.timers.map((t) => t.ms), [bus.MODAL_REFRESH_MS], "dump dialog has no poll timer (only the modal-lease renewal)");
  assert.equal(calls.filter((c) => c.path === "/api/state").length, 0);
  await mod.close(cx);
  assert.equal(h.badgeCalls.includes(null), false);
  assert.equal(h.sharedSets.some(([k]) => k === bus.POLLER_KEY), false);
});

// ---- Review fixes (t8 security hold + t14 behavioral fixes) -----------------------------------

const YEAR_MS = 365 * 24 * 3600e3;

test("S2-21. [t8] Far-future / zero / rolled-back leases never suppress polling; stale or future nav is rejected", async () => {
  const now = 1_700_000_000_000;
  const ttl = 24000;
  const other = { holder: "zzzzzzzzzzzz", role: "mission", seq: 3 };
  const decide = (lease, at = now) => bus.leaseDecision({ lease, selfId: "abcdefabcdef", role: "drawer", visible: true, roleVisible: () => true, now: at, ttlMs: ttl });
  // A valid live lease held by a visible sibling: this view stays quiet.
  assert.equal(decide({ ...other, until: now + ttl }).poll, false);
  assert.equal(decide({ ...other, until: now + ttl + bus.MAX_FUTURE_SKEW_MS }).poll, false, "skew is tolerated");
  // Far future (1 year), just past TTL + skew, zero and garbage expiries are all treated as expired.
  for (const until of [now + YEAR_MS, now + ttl + bus.MAX_FUTURE_SKEW_MS + 1, 0, "NaN", -5, 1e15]) {
    const d = decide({ ...other, until });
    assert.equal(d.poll, true, `until=${until} must not suppress polling`);
    assert.equal(d.claim, true);
    assert.equal(d.lease.holder, "abcdefabcdef");
    assert.equal(d.lease.until, now + ttl);
  }
  // Clock rollback: a lease written at T (until T+ttl) seen after the clock jumps back 1 hour.
  const written = { ...other, until: now + ttl };
  assert.equal(decide(written, now - 3600e3).poll, true, "rollback recovers: takeover instead of waiting an hour");
  // Small rollback within skew keeps the holder (no flapping).
  assert.equal(decide(written, now - 2000).poll, false);

  // Integration: a persisted 1-year lease from a dead copy; the visible drawer polls and takes over at boot.
  h.reset();
  setStage("terminals");
  showPanel("steer-drawer");
  h.sharedStore[bus.POLLER_KEY] = { holder: "zzzzzzzzzzzz", role: "drawer", until: Date.now() + YEAR_MS, seq: 1 };
  const d = await bootSteer("drawer");
  assert.equal(d.calls.filter((c) => c.path === "/api/state").length, 1, "boot load not suppressed");
  assert.equal(h.sharedStore[bus.POLLER_KEY].holder, d.mod.poller.id);
  assert.ok(h.sharedStore[bus.POLLER_KEY].until <= Date.now() + 3 * 8000 + 50);
  await d.mod.close(d.cx);

  // Nav: fresh within skew accepted; stale, far-future, zero and NaN clocks rejected.
  const nav = (at) => ({ action: "open_card", code: "D10", target: "mission", seq: 9, at });
  const ok = (at, t = now) => bus.navIsFor(nav(at), { role: "mission", lastSeq: 1, now: t });
  assert.equal(ok(now), true);
  assert.equal(ok(now + 4000), true);
  assert.equal(ok(now + bus.MAX_FUTURE_SKEW_MS + 1), false);
  assert.equal(ok(now + YEAR_MS), false);
  assert.equal(ok(now - bus.NAV_MAX_AGE_MS - 1), false);
  assert.equal(ok(0), false);
  assert.equal(ok(now, NaN), false);
  // Clock rollback: a nav written "now" is in the future after a 1-hour jump back.
  assert.equal(ok(now, now - 3600e3), false);

  // Integration: a persisted far-future nav is never applied by Mission Control.
  h.reset();
  setStage("triage");
  const m = await bootSteer("mission");
  h.sharedStore[bus.NAV_KEY] = { action: "open_workspace", owner: "ops", target: "mission", seq: 50, at: Date.now() + YEAR_MS };
  const before = m.cx.after.length;
  m.mod.render(m.cx);
  assert.equal(m.cx.after.length, before, "no nav scheduled");
  assert.equal(m.mod.activeOwner, "all");
  await m.mod.close(m.cx);
});

test("S2-22. [t14] Palette entries are not duplicated across steer and steer-tabs; keys still route", () => {
  const read = (mod) => JSON.parse(fs.readFileSync(path.join(MODS, mod, "mod.json"), "utf8")).palette || [];
  const steer = read("steer");
  const tabs = read("steer-tabs");
  const all = [...steer, ...tabs];
  const titles = all.map((e) => e.title);
  assert.equal(new Set(titles).size, titles.length, "unique palette titles");
  const actionOf = (e) => e.command.replace(/^steer(-tabs)?\./, "");
  const layoutLevel = ["toggle_mode", "open_dump", "toggle_drawer", "open_actions", "open_system"];
  for (const a of layoutLevel) {
    assert.equal(steer.some((e) => actionOf(e) === a), false, `steer/mod.json must not list ${a}`);
    assert.equal(tabs.filter((e) => actionOf(e) === a).length, 1, `steer-tabs lists ${a} once`);
  }
  assert.deepEqual(steer.map((e) => e.command), ["mod.open", "steer.refresh"]);
  // keys.json global steer.* bindings still have a handler in the steer mod.
  const main = fs.readFileSync(path.join(MOD_DIR, "main.js"), "utf8");
  for (const a of layoutLevel) assert.match(main, new RegExp(`"${a}"`));
});

test("S2-23. [t14] Boot load goes through the lease; hidden copies wait; only the holder clears the Dock badge", async () => {
  h.reset();
  setStage("triage");
  const mission = await bootSteer("mission");
  assert.equal(h.sharedStore[bus.POLLER_KEY].holder, mission.mod.poller.id, "visible copy claims at boot");
  assert.equal(h.sharedStore[bus.POLLER_KEY].role, "mission");
  const drawer = await bootSteer("drawer");
  assert.equal(drawer.calls.filter((c) => c.path === "/api/state").length, 0, "hidden drawer does not fetch at boot");
  assert.equal(h.sharedStore[bus.POLLER_KEY].holder, mission.mod.poller.id);
  // First show of the drawer loads once, from a deferred tick.
  setStage("terminals");
  showPanel("steer-drawer");
  drawer.mod.render(drawer.cx);
  assert.equal(drawer.calls.filter((c) => c.path === "/api/state").length, 0);
  drawer.cx.after.at(-1).fn(drawer.cx);
  await drawer.cx.flush();
  assert.equal(drawer.calls.filter((c) => c.path === "/api/state").length, 1);
  assert.equal(h.sharedStore[bus.POLLER_KEY].holder, drawer.mod.poller.id, "drawer took over: mission is off screen");

  // Closing the non-holder (mission) never wipes the badge.
  h.badgeCalls = [];
  await mission.mod.close(mission.cx);
  assert.equal(h.badgeCalls.includes(null), false);
  // Holder closing while the other role is on screen keeps it too.
  const mission2 = await bootSteer("mission");
  h.sharedStore[bus.POLLER_KEY] = { ...h.sharedStore[bus.POLLER_KEY], holder: mission2.mod.poller.id, role: "mission", until: Date.now() + 20000 };
  h.badgeCalls = [];
  await mission2.mod.close(mission2.cx);
  assert.equal(h.badgeCalls.includes(null), false, "drawer still on screen");
  // Last holder with no sibling on screen clears it.
  // mission2 released its lease on close; the visible drawer reclaims it on its next tick.
  assert.equal(drawer.mod.poller.holdsLease(), false);
  drawer.cx.timers[0].fn(drawer.cx);
  await drawer.cx.flush();
  assert.equal(drawer.mod.poller.holdsLease(), true);
  h.badgeCalls = [];
  await drawer.mod.close(drawer.cx);
  assert.deepEqual(h.badgeCalls, [null]);

  // Window hidden at boot: nothing fetched until it returns.
  h.reset();
  setStage("triage");
  h.windowState = { visible: false, platform: "linux" };
  const hidden = await bootSteer("mission");
  assert.equal(hidden.calls.filter((c) => c.path === "/api/state").length, 0);
  assert.equal(hidden.mod.poller.resumeDue, true);
  h.windowState = { visible: true, platform: "linux" };
  hidden.mod.render(hidden.cx);
  hidden.cx.after.at(-1).fn(hidden.cx);
  await hidden.cx.flush();
  assert.equal(hidden.calls.filter((c) => c.path === "/api/state").length, 1);
  await hidden.mod.close(hidden.cx);
});

test("S2-24. [t14] open_card nav clears a hiding workspace filter; openDetail syncs the agent peek (now and after fetch)", async () => {
  h.reset();
  setStage("triage");
  h.agentsList = [
    { address: "t-1", tab_name: "product-orchestrator", status: "working", space: "s1" },
    { address: "t-2", tab_name: "ops-orchestrator", status: "idle", space: "s2" },
    { address: "t-9", tab_name: "design-orchestrator", status: "idle", space: "s3" },
  ];
  const { mod, cx } = await bootSteer("mission", missionState(), {
    routes: (m, p) => (p === "/api/item/Z9" ? { body: { code: "Z9", kind: "question", owner: "design", target_agent: "design-orchestrator", subject: "Archived" } } : null),
  });
  // Follow mode was removed: open_card + openDetail must never auto-focus an agent.
  mod.setPeekMode("follow", cx);
  mod.peekTerminal = null;
  h.runCalls = [];
  mod.setOwnerFilter("product", cx);
  assert.deepEqual(mod.visibleItems().map((i) => i.code), ["D10"]);
  mod.applyNav(bus.makeNav(null, { action: "open_card", code: "A20", target: "mission" }, Date.now()), cx);
  await cx.flush();
  assert.equal(mod.activeOwner, "all", "filter reset so the rail shows A20");
  assert.equal(mod.visibleItems()[mod.selectedIdx].code, "A20");
  assert.equal(mod.detailCode, "A20");
  assert.equal(mod.peekTerminal, null);
  assert.deepEqual(h.runCalls.filter((c) => c.cmd === "pane.focus" || c.cmd === "agent.focus"), [], "open_card never switches terminals");

  // openDetail directly (System "Open card", Activity): never switches terminals, before or after fetch.
  h.runCalls = [];
  mod.openDetail("D10", cx);
  await cx.flush();
  mod.openDetail("Z9", cx);
  await cx.flush();
  assert.equal(mod.detailCode, "Z9");
  assert.deepEqual(h.runCalls.filter((c) => c.cmd === "pane.focus" || c.cmd === "agent.focus"), [], "openDetail never switches terminals");
  await mod.close(cx);

  // The drawer never drives the peek.
  h.reset();
  showPanel("steer-drawer");
  h.agentsList = [{ address: "t-1", tab_name: "product-orchestrator", status: "working", space: "s1" }];
  const d = await bootSteer("drawer");
  h.runCalls = [];
  d.mod.openDetail("D10", d.cx);
  await d.cx.flush();
  assert.equal(h.runCalls.some((c) => c.cmd === "pane.focus" || c.cmd === "agent.focus"), false);
  await d.mod.close(d.cx);
});

test("S2-25. [t14] /api/system loads on boot and every 45s while visible (live sysLevel dot); ticket without URL is static", async () => {
  h.reset();
  setStage("triage");
  const payload = systemPayload();
  payload.fleet[0].ticket_meta = { ticket: "ENG-1" };
  payload.fleet.push({ name: "product-pm", owner: "product", role: "project_pm", state: "working", ticket_meta: { ticket: "ENG-2", ticket_url: "https://tracker.example/ENG-2" } });
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: payload } : null) });
  const sysCalls = () => calls.filter((c) => c.path.startsWith("/api/system")).length;
  assert.equal(mod.missionView, "deck", "System never opened");
  assert.equal(sysCalls(), 1, "boot fetches /api/system");
  assert.equal(h.sharedStore[bus.BADGE_KEY].sysLevel, "warn", "top bar dot is live");
  assert.ok(mod.system.data.incident_watch, "quiet strip gets Incident Watch alerts");
  cx.timers[0].fn(cx);
  await cx.flush();
  assert.equal(sysCalls(), 1, "not again before 45s");
  mod.poller.lastSystemAt -= 45000;
  cx.timers[0].fn(cx);
  await cx.flush();
  assert.equal(sysCalls(), 2, "45s cadence");
  mod.poller.lastSystemAt -= 45000;
  h.windowState = { visible: false, platform: "linux" };
  cx.timers[0].fn(cx);
  await cx.flush();
  assert.equal(sysCalls(), 2, "hidden window: no system poll");
  h.windowState = { visible: true, platform: "linux" };

  mod.setMissionView("system", cx);
  await cx.flush();
  click(mod.render(cx), "sys-team-head-product", cx);
  const tree = mod.render(cx);
  const staticTicket = byId(tree, "sys-product-meta-product-orchestrator");
  assert.ok(staticTicket);
  assert.equal(staticTicket.handlers.click, undefined, "no click handler without a URL");
  assert.match(texts(staticTicket), /ENG-1/);
  assert.equal(/↗/.test(texts(staticTicket)), false);
  const linked = byId(tree, "sys-product-ticket-product-pm");
  assert.equal(typeof linked.handlers.click, "function");
  assert.match(texts(linked), /ENG-2 ↗/);
  await mod.close(cx);
});

// ---- HS202 (D184): idle agent recency, Option C ------------------------------------------------

test("S2-28. [D184] Herdr N quiet fold: quiet roles sit behind one toggle; down, stalled and working roles stay listed", async () => {
  h.reset();
  setStage("triage");
  const nowSec = Date.now() / 1000;
  const payload = systemPayload();
  payload.fleet = [
    { name: "product-orchestrator", owner: "product", role_kind: "orchestrator", state: "working", state_since_ts: nowSec - 600 },
    { name: "product-blocker", owner: "product", role_kind: "standing", state: "blocked" },
    { name: "product-proj-a", display_label: "Alpha PM", owner: "product", role_kind: "project", state: "done", app: "claude", state_since_ts: nowSec - 18 * 60 },
    { name: "product-proj-b", display_label: "Bravo PM", owner: "product", role_kind: "project", state: "idle", app: "codex", state_since_ts: nowSec - 3 * 3600 },
    { name: "product-research", display_label: "Research", owner: "product", role_kind: "standing", state: "done", app: "antigravity", state_since_ts: nowSec - 4 * 86400 },
    { name: "product-docs", display_label: "Docs", owner: "product", role_kind: "standing", state: "idle" },
    { name: "ops-orchestrator", owner: "ops", role_kind: "orchestrator", state: "working" },
    { name: "ops-old", owner: "ops", role_kind: "standing", state: "done" },
  ];
  const { mod, cx } = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: payload } : null) });
  mod.setMissionView("system", cx);
  await cx.flush();
  let tree = mod.render(cx);
  assert.equal(byId(tree, "sys-idle-toggle-product"), null, "the quiet fold sits inside the expanded team");
  assert.equal(texts(byId(tree, "sys-team-line-product")), "1 of 6 agents · waiting on you");
  click(tree, "sys-team-head-product", cx);
  click(tree, "sys-team-head-ops", cx);
  tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-idle-toggle-product")), "4 quiet ›");
  assert.equal(texts(byId(tree, "sys-idle-toggle-ops")), "1 quiet ›");
  assert.doesNotMatch(texts(byId(tree, "sys-teams")), /idle \/ ready|active today|standby/);
  assert.equal(byId(tree, "sys-product-idle-agent-product-proj-a"), null, "collapsed by default");

  click(tree, "sys-idle-toggle-product", cx);
  tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-idle-toggle-product")), "4 quiet ⌄");
  const model = core.fleetByTeam(payload.fleet, payload.pulse, { workspaces: mod.workspaces || [], nowSec }).teams.find((x) => x.owner === "product");
  const ids = [];
  walk(byId(tree, "sys-team-product"), (n) => { if (/^sys-product-idle-agent-/.test(n.nodeId || "")) ids.push(n.nodeId.slice("sys-product-idle-agent-".length)); });
  assert.deepEqual(ids, model.quiet.map((r) => r.name), "the core's order");
  assert.deepEqual([...ids].sort(), ["product-docs", "product-proj-a", "product-proj-b", "product-research"]);
  const rowText = (name) => texts(byId(tree, `sys-product-idle-agent-${name}`));
  // Quiet durations sit beside the status when known.
  assert.equal(rowText("product-proj-a"), "Alpha PM Claude quiet 18m");
  assert.equal(rowText("product-proj-b"), "Bravo PM Codex quiet 3h");
  assert.equal(rowText("product-research"), "Research Antigravity quiet 4d");
  assert.equal(rowText("product-docs"), "Docs quiet");
  let quietName = null;
  walk(byId(tree, "sys-product-idle-agent-product-research"), (n) => { if (!quietName && n.items.includes("Research")) quietName = n; });
  assert.equal(quietName.props.text_color, THEME.muted, "cold roles read in muted ink");
  // Roles outside the fold: worst first, each with its status word and how long it has held it.
  const roles = byId(tree, "sys-team-roles-product").items.map((n) => n.nodeId);
  assert.deepEqual(roles.slice(0, 3), ["sys-product-agent-product-blocker", "sys-product-agent-product-orchestrator", "sys-idle-toggle-product"]);
  assert.equal(texts(byId(tree, "sys-product-agent-product-blocker")), "product-blocker stalled");
  assert.equal(texts(byId(tree, "sys-product-agent-product-orchestrator")), "product-orchestrator working 10m");
  const labels = new Set([...core.TEAM_STATUSES.map((x) => x.label), core.TEAM_STATUS_UNKNOWN.label]);
  for (const r of [...model.active, ...model.quiet]) assert.ok(labels.has(r.status.label), r.name);
  // Clicking a quiet row still focuses the agent (inside its workspace's own space).
  h.agentsList = [{ address: "t-9", tab_name: "product-proj-a", status: "idle", space: "s1" }];
  h.spacesList = [{ id: "s1", name: "Product" }];
  h.runCalls = [];
  click(tree, "sys-product-idle-agent-product-proj-a", cx);
  assert.deepEqual(h.runCalls.at(-1), { cmd: "pane.focus", args: { terminal: "t-9" } });
  await mod.close(cx);
});

// ---- t20 follow-up: real-GPUI props, Mission sub-header, rail expand + agent icons, pinned CTA ----

test("S2-29. [real GPUI] resolveModProps: non-empty p wins; undefined / {} / junk fall back to herdr props()", () => {
  assert.deepEqual(bus.resolveModProps({ role: "mission" }, () => ({ role: "dump" })), { role: "mission" });
  assert.deepEqual(bus.resolveModProps(undefined, () => ({ role: "dump" })), { role: "dump" });
  assert.deepEqual(bus.resolveModProps({}, () => ({ section: "top" })), { section: "top" });
  assert.deepEqual(bus.resolveModProps(null, () => { throw new Error("no props"); }), {});
  assert.deepEqual(bus.resolveModProps(undefined, () => null), {});
  assert.deepEqual(bus.resolveModProps(undefined, () => ["x"]), {});
  assert.deepEqual(bus.resolveModProps(undefined, () => "mission"), {});
  assert.deepEqual(bus.resolveModProps(undefined, undefined), {});
  for (const mod of ["steer", "steer-tabs"]) {
    const src = fs.readFileSync(path.join(MODS, mod, "main.js"), "utf8");
    assert.match(src, /resolveModProps\(p, (herdrProps|props)\)/, `${mod} reads init props through herdr props()`);
  }
});

test("S2-30. [real GPUI] steer init(undefined, cx) takes role from herdr props(): mission, dump, lightbox, drawer", async () => {
  const LB_PATH = "data/steer/media/0123456789abcdef01234567/3-0.png";
  const cases = [
    [{ role: "mission" }, "mission"],
    [{ role: "dump", overlay: "ov-dump" }, "dump"],
    [{ role: "lightbox", items: [{ path: LB_PATH, caption: "shot" }], idx: 0, title: "D10", overlay: "ov-lb" }, "lightbox"],
    [{ role: "drawer", bare: true }, "drawer"],
    [{}, "drawer"],
  ];
  for (const [props, role] of cases) {
    h.reset();
    h.checking = true; // init only: no poller, no network
    h.propsValue = props;
    const cx = createCx();
    const mod = new SteerMod();
    mod.init(undefined, cx);
    assert.equal(mod.role, role, JSON.stringify(props));
    if (props.overlay) assert.equal(mod.overlayId, props.overlay);
    if (role === "lightbox") {
      assert.equal(mod.lightbox.items.length, 1);
      assert.equal(mod.lightbox.items[0].path, LB_PATH);
      assert.equal(mod.lightbox.title, "D10");
    }
  }
  // An explicit p still wins over props() (unit tests, older builds).
  h.reset();
  h.checking = true;
  h.propsValue = { role: "dump" };
  const mod = new SteerMod();
  mod.init({ role: "mission" }, createCx());
  assert.equal(mod.role, "mission");
});

test("S2-31. [real GPUI] steer-tabs roles come from herdr props() when p is undefined", () => {
  h.reset();
  h.checking = true;
  h.propsValue = { role: "new-menu", space: "s2", overlay: "ov-menu" };
  const menu = new SteerTabs();
  menu.init(undefined, createCx());
  assert.equal(menu.role, "new-menu");
  assert.equal(menu.menuSpace, "s2");
  assert.equal(menu.overlayId, "ov-menu");
  h.reset();
  h.checking = true;
  h.propsValue = {};
  const bar = new SteerTabs();
  bar.init(undefined, createCx());
  assert.equal(bar.role, "bar");
});

test("S2-32. Mission sub-header: All · N + only workspaces with open cards (active filter kept); no + Dump", async () => {
  assert.deepEqual(
    mission.missionPillKeys([{ owner: "product" }, { owner: "product" }, { owner: "ops" }], [{ id: "product" }, { id: "ops" }, { id: "design" }], "all").keys,
    ["all", "product", "ops"],
  );
  assert.deepEqual(mission.missionPillKeys([{ owner: "ops" }], [{ id: "product" }, { id: "ops" }], "product").keys, ["all", "product", "ops"], "active filter at 0 stays");
  assert.deepEqual(mission.missionPillKeys([], [{ id: "design" }], "zeta").keys, ["all", "zeta"]);
  assert.deepEqual(mission.missionPillKeys([{ owner: "x" }], [{ id: "all" }], "all").keys, ["all", "x"], "no duplicate All");

  h.reset();
  setStage("triage");
  const state = missionState();
  state.config.workspaces.push({ id: "design", label: "Design" }, { id: "research", label: "Research" });
  const { mod, cx } = await bootSteer("mission", state);
  let tree = mod.render(cx);
  assert.match(texts(byId(tree, "mission-pill-all")), /All · 2/);
  assert.ok(byId(tree, "mission-pill-product"));
  assert.ok(byId(tree, "mission-pill-ops"));
  assert.equal(byId(tree, "mission-pill-design"), null, "0-count workspace hidden");
  assert.equal(byId(tree, "mission-pill-research"), null);
  assert.equal(byId(tree, "mission-dump-btn"), null, "no redundant + Dump in Mission Control");
  assert.equal(byId(tree, "mission-subheader"), null, "no Mission sub-header at all");
  assert.equal(/\bDump\b/.test(texts(byId(tree, "mission-rail-header"))), false);
  mod.setOwnerFilter("design", cx);
  tree = mod.render(cx);
  assert.match(texts(byId(tree, "mission-pill-design")), /Design · 0/, "active filter stays visible at 0");
  await mod.close(cx);

  // The standalone drawer's one job row keeps its Dump (an icon beside the jobs).
  h.reset();
  showPanel("steer-drawer");
  const d = await bootSteer("drawer");
  assert.ok(byId(byId(d.mod.render(d.cx), "steer-dock-header"), "steer-dump-btn"));
  await d.mod.close(d.cx);
});

test("S2-34. Detail pins its CTA bar below a scrolling body (Action / Alert / FYI); Decision options stay in the body", async () => {
  h.reset();
  setStage("triage");
  const state = missionState();
  const longSteps = Array.from({ length: 30 }, (_, i) => `Step ${i + 1}`);
  state.items[1].action_meta = { steps: longSteps };
  state.items[1].context = "Long context ".repeat(80);
  state.items[0].context = "Cache costs rise 20% at full rollout.";
  state.items.push(
    { code: "AL7", kind: "alert", owner: "ops", subject: "API 500s", revision_count: 1, created_at: isoAgo(30000), alert_meta: { severity: "urgent", short_id: "WEB-1" } },
    { code: "N8", kind: "notice", owner: "ops", subject: "Deploy finished", revision_count: 1, created_at: isoAgo(20000) },
  );
  const { mod, cx } = await bootSteer("mission", state);
  const detailFor = (code) => {
    const idx = mod.visibleItems().findIndex((i) => i.code === code);
    mod.selectedIdx = idx;
    mod.detailCode = code;
    mod.detailItem = mod.visibleItems()[idx];
    return mod.render(cx);
  };
  const cta = (tree) => byId(tree, "detail-cta");
  const body = (tree) => byId(tree, "detail-body");

  let tree = detailFor("A20");
  const shell = byId(tree, "detail-shell");
  assert.equal(shell.props.size_full, true);
  assert.equal(body(tree).props.flex_1, true);
  assert.equal(body(tree).props.min_h, 0);
  assert.equal(body(tree).props.overflow_y_scrollbar, true, "body scrolls");
  assert.equal(shell.items.at(-1), cta(tree), "CTA bar is the last child");
  assert.equal(cta(tree).props.flex_none, true, "CTA never shrinks");
  assert.equal(cta(tree).props.border_t, 1);
  assert.equal(cta(tree).props.border_color, THEME.border);
  assert.equal(cta(tree).props.px, 16, "CTA bar aligns with the 16px Detail body inset (4px grid)");
  assert.equal(cta(tree).props.py, 12);
  for (const id of ["detail-done-A20", "detail-park-A20", "detail-shell-A20", "detail-reply-A20"]) {
    assert.ok(byId(cta(tree), id), `${id} pinned`);
    assert.equal(byId(body(tree), id), null, `${id} not in the scrolling body`);
  }
  assert.match(texts(body(tree)), /Step 30/);
  const mdet = byId(tree, "mission-detail");
  assert.notEqual(mdet.props.overflow_y_scrollbar, true, "the canvas no longer scrolls the CTA away");

  // Open Reply composer is pinned with the CTAs.
  mod.openReply("A20", cx);
  tree = mod.render(cx);
  assert.ok(byId(cta(tree), "reply-send-A20"), "reply composer pinned");
  assert.equal(byId(body(tree), "reply-send-A20"), null);

  tree = detailFor("AL7");
  for (const id of ["detail-ack-AL7", "detail-reply-AL7", "detail-sentry-close-AL7"]) assert.ok(byId(cta(tree), id), id);
  tree = detailFor("N8");
  for (const id of ["detail-gotit-N8", "detail-reply-N8"]) assert.ok(byId(cta(tree), id), id);

  // Decision: A/B options live in the body (above Context); no CTA bar until a composer opens.
  tree = detailFor("D10");
  assert.ok(byId(body(tree), "detail-opt-D10-0"));
  assert.ok(byId(body(tree), "detail-steer-D10"));
  assert.equal(cta(tree), null);
  assert.ok(byId(body(tree), "detail-fix-D10"), "closed Fix toggle sits at the end of the body");
  mod.toggleFixResend("D10", cx);
  tree = mod.render(cx);
  assert.ok(byId(cta(tree), "detail-fix-D10"), "open Fix composer pinned");
  assert.equal(byId(body(tree), "detail-fix-D10"), null);
  // Decision options render above Context in the body.
  const order = body(tree).items.map((n) => n.nodeId || (texts(n).includes("Context") ? "ctx" : ""));
  const optAt = body(tree).items.findIndex((n) => byId(n, "detail-opt-D10-0"));
  assert.ok(optAt >= 0);
  assert.ok(order.indexOf("ctx") > optAt, "options above Context");
  await mod.close(cx);

  // Drawer Detail pins the same bar at the bottom of the drawer.
  h.reset();
  showPanel("steer-drawer");
  const d = await bootSteer("drawer");
  d.mod.detailCode = "A20";
  d.mod.detailItem = d.mod.items.find((i) => i.code === "A20");
  const dt = d.mod.render(d.cx);
  const slot = byId(dt, "steer-detail-slot");
  assert.equal(slot.props.flex_1, true);
  assert.equal(slot.props.min_h, 0);
  assert.ok(byId(cta(dt), "detail-done-A20"));
  assert.equal(byId(dt, "steer-scroll"), null, "Detail is not nested in the outer scroll");
  await d.mod.close(d.cx);
});

// ---- System = Live | Playbooks · ⚙ Settings --------------------------------------------------

function tilePayload() {
  const p = systemPayload();
  p.alerts = ["Disk / at 97%"];
  p.alert_levels = ["warn"];
  p.alert_scopes = ["machine"];
  p.level_fleet = "ok";
  p.level_machine = "warn";
  p.machine = { host: "box", load: [1.2, 0.9, 0.8], uptime_days: 12 };
  p.collected_at = new Date(Date.now() - 30e3).toISOString();
  p.tiles = [
    { id: "pool-claude-primary", group: "capacity", source: "local", label: "Claude · Primary", value: "62%", pct: 62, level: "ok", detail: "resets 3h", more: ["Read 2m ago"], provider: "claude", stale: false },
    { id: "pool-codex", group: "capacity", source: "local", label: "Codex", value: "81%", pct: 81, level: "warn", detail: "resets 1h", more: [], provider: "codex", stale: false },
    { id: "pool-agy", group: "capacity", source: "local", label: "AGY", value: "34%", pct: 34, level: "ok", detail: "stale 18m", more: [], provider: "agy", stale: true },
    { id: "pool-jev", group: "capacity", source: "local", label: "Jev", value: "12%", pct: 12, level: "ok", detail: "", more: [], provider: "jev", stale: false },
    { id: "memory", group: "host", source: "local", label: "Memory", value: "21.4 / 31.2 GB", pct: 69, level: "ok", detail: "9.8 GB free", more: [], stale: false },
    { id: "pressure", group: "host", source: "local", label: "Pressure", value: "0.3%", pct: 0.3, level: "ok", detail: "Healthy", more: [], stale: false },
    { id: "swap", group: "host", source: "local", label: "Swap", value: "Cold", pct: 1, level: "ok", detail: "no pressure", more: [], stale: false },
    { id: "disk-root", group: "host", source: "local", label: "Disk /", value: "97%", pct: 97, level: "crit", detail: "15 GB free", more: [], stale: false },
    { id: "incident-watch", group: "watchers", source: "local", label: "Incident Watch", value: "OK", pct: null, level: "ok", detail: "last run 3m ago", more: [], stale: false },
    { id: "deliveries", group: "service", source: "local", label: "Deliveries", value: "0 · 0 · 0", pct: null, level: "ok", detail: "sending · held · failed", more: [], stale: false },
    { id: "__proto__", group: "host", label: "evil", value: "x", level: "ok" },
  ];
  return p;
}

test("I4-1. steer_core: scoped alerts (with older-payload fallback), the Fleet dot, Fleet tabs from any view name", () => {
  const legacy = { alerts: ["Ops orchestrator down (bare shell)", "Disk / at 91%", "Shop incident watch stale (20m)", "Shop: 2 urgent alerts", "Blocked: Ops QA", "2 held/failed deliveries"], alert_levels: ["crit", "warn", "warn", "crit", "warn", "warn"] };
  const s = core.scopeAlerts(legacy);
  assert.deepEqual(s.fleet.map((a) => a.text), ["Ops orchestrator down (bare shell)", "Shop: 2 urgent alerts", "Blocked: Ops QA"]);
  assert.deepEqual(s.machine.map((a) => a.text), ["Disk / at 91%", "Shop incident watch stale (20m)", "2 held/failed deliveries"]);
  assert.equal(s.levelFleet, "crit");
  assert.equal(s.levelMachine, "warn");
  // Server scopes win over text heuristics; mismatched lengths fall back to the heuristic.
  assert.deepEqual(core.scopeAlerts({ alerts: ["Blocked: x"], alert_levels: ["warn"], alert_scopes: ["machine"] }).machine.length, 1);
  assert.deepEqual(core.scopeAlerts({ alerts: ["Blocked: x"], alert_levels: ["warn"], alert_scopes: [] }).fleet.length, 1);
  assert.equal(core.scopeAlerts({ alerts: [], level_machine: "crit" }).levelMachine, "crit");
  assert.equal(core.scopeAlerts(null).level, "ok");

  // Every server alert (fleet or machine scope) is Live's; Playbooks warns only for a routine needing care.
  // Both light Fleet's one dot and Machine's tab; Fleet itself always opens on Agents (no smart landing).
  const machineAlert = { alerts: ["Disk / at 91%"], alert_levels: ["warn"], alert_scopes: ["machine"] };
  const fleetAlert = { alerts: ["Blocked: Ops QA"], alert_levels: ["warn"], alert_scopes: ["fleet"] };
  const care = { alerts: [], routines: [{ owner: "ops", id: "nightly", enabled: true, status: "timeout" }] };
  assert.equal(core.scopeAlerts(machineAlert).levelLive, "warn");
  assert.equal(core.scopeAlerts(care).levelPlaybooks, "warn");
  assert.equal(core.scopeAlerts({ routines: [{ owner: "ops", id: "x", enabled: false, status: "timeout" }] }).levelPlaybooks, "ok", "a paused routine never warns");
  for (const d of [machineAlert, fleetAlert, care]) assert.equal(core.fleetLevel(d), "warn");
  assert.equal(core.fleetLevel({ alerts: [] }), "ok");
  assert.deepEqual(core.fleetDoorState(machineAlert), { label: "Fleet", level: "warn", alerts: 1, aria: "Fleet: 1 alert needs a look" });
  assert.equal(core.fleetDoorState({ alerts: [] }).label, "Fleet", "the label never changes");
  for (const [v, tab] of [["system", "agents"], ["system:machine", "machine"], ["system:live", "machine"], ["system:playbooks", "machine"],
    ["fleet", "agents"], ["activity", "agents"], ["settings", ""], ["bogus", ""]]) {
    assert.equal(core.fleetTabFromView(v), tab, v);
  }
  assert.deepEqual([...core.FLEET_TABS], ["agents", "machine"]);
  assert.equal(core.fleetStripSummary({ fleet: [{ owner: "a", state: "working" }, { owner: "b", state: "blocked" }, { owner: "b", state: "shell" }] }), "2 teams · 1 agent · 1 blocked · 1 down");
  // D211: the strip never repeats CPU load (the CPU tile owns it): "{pretty host} · up Nd".
  assert.equal(core.machineStripSummary({ machine: { host: "box", cores: 12, load: [1.2, 0.9, 0.8], uptime_days: 12.4 } }), "Box · up 12d");
  assert.equal(core.machineStripSummary({ machine: { host: "box", cores: 4, load: [3.2, 2.0, 1.0], uptime_days: 3 } }), "Box · up 3d");
  assert.equal(core.machineStripSummary({ machine: { host: "box", load: [1.2, 0.9, 0.8], uptime_days: 12 } }), "Box · up 12d");
});

test("I4-2. steer_core tiles: prototype-safe normalize, stale never green, canonical groups, grid columns", () => {
  assert.equal(core.normalizeTile({ id: "__proto__", label: "x" }), null);
  assert.equal(core.normalizeTile(Object.assign(Object.create({ id: "inherited", label: "x" }))), null);
  assert.equal(core.normalizeTile({ id: "ok", label: "" }), null);
  const stale = core.normalizeTile({ id: "agy", label: "AGY", value: "34%", pct: 340, level: "ok", stale: true, provider: "agy", more: ["a", 5, "", "b", "c", "d", "e"] });
  assert.equal(stale.level, "unknown");
  assert.equal(stale.pct, 100);
  assert.equal(stale.icon, "provider-agy");
  assert.deepEqual(stale.more, ["a", "5", "b", "c"]);
  assert.equal(core.normalizeTile({ id: "x", label: "X", level: "purple", group: "evil", provider: "evilcorp" }).level, "unknown");
  assert.equal(core.normalizeTile({ id: "x", label: "X", group: "evil" }).group, "other");
  assert.equal(core.normalizeTile({ id: "x", label: "X", pct: true }).pct, null);

  const groups = core.machineTileGroups(tilePayload(), [{ id: "media-cache", group: "service", source: "herdr", label: "Media cache", value: "Empty", level: "ok" }]);
  assert.deepEqual(groups.map((g) => g.id), ["capacity", "host", "watchers", "service", "other"]);
  assert.equal(groups.find((g) => g.id === "other").tiles.length, 0, "Other boxes kept for its empty state");
  assert.deepEqual(groups.find((g) => g.id === "service").tiles.map((t) => t.id), ["deliveries", "media-cache"]);
  assert.equal(groups.flatMap((g) => g.tiles).some((t) => t.id === "__proto__"), false);
  assert.deepEqual(core.machineTileGroups({}).map((g) => g.id), ["other"]);
  assert.deepEqual(core.TILE_GROUPS.map((g) => g.id), ["capacity", "host", "routines", "watchers", "service", "other"]);
  assert.equal(stale.action, null, "tiles without an action normalize to action: null");
  assert.equal(core.tileGridColumns("phone"), 2);
  assert.equal(core.tileGridColumns("drawer", 2000), 2);
  assert.equal(core.tileGridColumns("mission", 900), 3);
  assert.equal(core.tileGridColumns("mission", 1440), 4);
});

test("I4-3. Nav: agents / machine / you (and its sections) are the views; every older name stays an accepted alias in every bus copy", () => {
  const VIEWS = ["deck", "actions", "agents", "machine", "you", "you:later", "you:history", "you:settings",
    "activity", "live", "playbooks", "fleet", "system", "settings", "later", "history"];
  for (const mod of ["steer", "steer-tabs"]) {
    assert.equal(fs.readFileSync(path.join(MODS, mod, "steer_bus.js"), "utf8"), fs.readFileSync(path.join(MOD_DIR, "steer_bus.js"), "utf8"));
  }
  assert.equal(fs.readFileSync(path.join(STEER_ROOT, "..", "..", "shared", "steer_bus.js"), "utf8"), fs.readFileSync(path.join(MOD_DIR, "steer_bus.js"), "utf8"));
  assert.deepEqual([...bus.NAV_VIEWS], VIEWS);
  for (const view of VIEWS) {
    assert.equal(bus.makeNav(null, { action: "open_view", view, target: "mission" }, Date.now()).view, view);
  }
  assert.equal(bus.makeNav(null, { action: "open_view", view: "cockpit", target: "mission" }, Date.now()), null);
});

test("I4-4. Mission: You (the gear's place) opens Later; Settings is You's; 'system' always lands on Agents, whatever alerts", async () => {
  h.reset();
  setStage("triage");
  const payload = tilePayload();
  const { mod, cx } = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: payload } : null) });
  let tree = mod.render(cx);
  assert.equal(byId(tree, "mission-gear"), null, "You lives in the top bar");
  const nav = (view) => {
    h.sharedStore[bus.NAV_KEY] = bus.makeNav(h.sharedStore[bus.NAV_KEY], { action: "open_view", view, target: "mission" }, Date.now());
    mod.render(cx);
    cx.after.at(-1).fn(cx);
    return mod.render(cx);
  };
  // The top bar's You button sends nav open_view you to Mission: Later, then History and Settings on one row.
  tree = nav("you");
  assert.equal(mod.missionView, "you");
  assert.equal(mod.activity.segment, "later");
  assert.deepEqual(["later", "history", "settings"].map((id) => Boolean(byId(tree, `activity-seg-${id}`))), [true, true, true]);
  assert.ok(byId(tree, "activity-pane-later"));
  // An older "settings" nav (the gear's) opens You › Settings: the setup view under the same row.
  tree = nav("settings");
  assert.deepEqual([mod.missionView, mod.activity.segment, mod.currentJob()], ["you", "settings", "you"]);
  assert.ok(byId(tree, "mission-settings"), "settings view");
  assert.ok(byId(byId(tree, "mission-settings"), "activity-seg-later"), "the You row stays on top");
  click(tree, "activity-seg-history", cx);
  assert.deepEqual([mod.missionView, mod.activity.segment], ["you", "history"]);
  assert.equal(byId(mod.render(cx), "mission-settings"), null);

  // Fleet: the disk alert never moves the landing. Older names land on their tab.
  mod.setMissionView("system", cx);
  assert.equal(mod.missionView, "agents");
  await cx.flush();
  assert.equal(mod.missionView, "agents", "fresh data never re-lands it");
  for (const [view, want] of [["playbooks", "machine"], ["live", "machine"], ["fleet", "agents"], ["machine", "machine"], ["activity", "agents"], ["later", "you"], ["history", "you"]]) {
    mod.setMissionView(view, cx);
    assert.equal(mod.missionView, want, view);
  }
  assert.equal(mod.activity.segment, "history");
  tree = nav("machine");
  assert.equal(mod.missionView, "machine", "a machine nav lands on Machine");
  await mod.close(cx);
});

test("D211. formatMachineHost / machineStripSummary: label wins unless generic, ugly hostnames prettified, no load text", () => {
  assert.equal(core.formatMachineHost("my-workstation.local", ""), "My Workstation");
  assert.equal(core.formatMachineHost("prod_box-01", ""), "Prod Box 01");
  assert.equal(core.formatMachineHost("node.example.ts.net", ""), "Node");
  assert.equal(core.formatMachineHost("build.internal.lan", ""), "Build");
  assert.equal(core.formatMachineHost("ip-192-0-2-10", ""), "192.0.2.10");
  assert.equal(core.formatMachineHost("web-7f9c2b1a", ""), "Web", "random hex suffix dropped");
  assert.equal(core.formatMachineHost("MacBook-Pro.lan", "Host"), "MacBook Pro", "generic 'Host' label falls back to the hostname");
  assert.equal(core.formatMachineHost("box", "host"), "Box");
  assert.equal(core.formatMachineHost("box", "  Studio  "), "Studio");
  assert.equal(core.formatMachineHost("box", "x".repeat(60)).length, 40);
  assert.equal(core.formatMachineHost("", ""), "Host");
  assert.equal(core.formatMachineHost(null, undefined), "Host");
  assert.equal(core.formatMachineHost("---", ""), "Host");
  assert.equal(core.formatMachineHost("<b>evil</b>", ""), "Bevilb", "markup characters stripped");
  assert.equal(core.formatMachineHost({ toString: () => "x" }, 5), "Host", "non-strings ignored");

  assert.equal(core.machineStripSummary({ machine: { host: "my-workstation.local", label: "Host", cores: 12, load: [0.4, 0.3, 0.2], uptime_days: 14 } }), "My Workstation · up 14d");
  assert.equal(core.machineStripSummary({ machine: { host: "box", label: "Studio", uptime_days: 0.4 } }), "Studio · up 0.4d");
  assert.equal(core.machineStripSummary({ machine: { host: "box", label: "Studio" } }), "Studio", "uptime unavailable → just the name");
  assert.equal(core.machineStripSummary({ machine: { host: "box", uptime_days: -1 } }), "Box");
  assert.equal(core.machineStripSummary({ machine: { host: "box", uptime_days: "" } }), "Box");
  assert.equal(core.machineStripSummary({}), "Host");
  assert.deepEqual(core.machineStripParts({ machine: { host: "prod_box-01", uptime_days: 3 } }), { host: "Prod Box 01", uptime: "up 3d" });
  for (const load of [[0, 0, 0], [5, 4, 3], [-1, 0, 0]]) {
    assert.doesNotMatch(core.machineStripSummary({ machine: { host: "box", cores: 4, load, uptime_days: 2 } }), /Calm|Busy|Heavy|Steady|load/);
  }
});

test("HS231-1. normalizeTile action: only {kind: steer, label, owner, prefill}, bounded and prototype-safe", () => {
  const base = { id: "routine-nightly-review", group: "routines", label: "Nightly Review", value: "00:00 PT", level: "ok" };
  const ok = core.normalizeTile({ ...base, action: { kind: "steer", label: "Steer routine", owner: "product", prefill: "Routine nightly-review (daily-architect-review): ", extra: "dropped" } });
  assert.equal(ok.group, "routines");
  assert.deepEqual(ok.action, { kind: "steer", label: "Steer routine", owner: "product", prefill: "Routine nightly-review (daily-architect-review): " });
  assert.equal(Object.getPrototypeOf(ok.action), Object.prototype);
  for (const bad of [
    null, "steer", [], { kind: "exec", owner: "ops", prefill: "x" }, { kind: "steer", owner: "Ops", prefill: "x" },
    { kind: "steer", owner: "../ops", prefill: "x" }, { kind: "steer", owner: "constructor", prefill: "x" },
    { kind: "steer", owner: "ops", prefill: "   " }, { kind: "steer", owner: "ops", prefill: 42 }, { kind: "steer", owner: "ops" },
    Object.create({ kind: "steer", owner: "ops", prefill: "inherited" }),
  ]) {
    assert.equal(core.normalizeTile({ ...base, action: bad }).action, null, JSON.stringify(bad));
  }
  const ctrl = core.normalizeTile({ ...base, action: { kind: "steer", owner: "ops", prefill: "  Routine x\u0000\n\u2028 (watch):  " + "y".repeat(400), label: "" } }).action;
  assert.equal(ctrl.label, "Steer routine", "empty label falls back");
  assert.equal(ctrl.prefill.length, core.TILE_PREFILL_MAX);
  assert.ok(ctrl.prefill.startsWith("Routine x (watch): y"));
  assert.doesNotMatch(ctrl.prefill, /[\u0000-\u001f\u2028]/);
  assert.equal(core.normalizeTileAction({ kind: "steer", owner: "ops", prefill: "Routine a (b): " }).prefill, "Routine a (b): ", "trailing space kept for the cursor");
  assert.equal(core.normalizeTileAction({ kind: "steer", owner: "ops", prefill: "x", label: "L".repeat(80) }).label.length, 24);
  const groups = core.machineTileGroups({ tiles: [{ ...base, action: { kind: "steer", owner: "product", prefill: "Routine a (b): " } }] });
  assert.deepEqual(groups.map((g) => g.id), ["routines", "other"], "routines group shows only with tiles");
  assert.deepEqual(core.machineTileGroups({ tiles: [] }).map((g) => g.id), ["other"], "no routines → no Routines group");
});

test("HS231-2. mergeComposerPrefill never clobbers a real draft", () => {
  const p = "Routine nightly-review (daily-architect-review): ";
  assert.equal(core.mergeComposerPrefill("", p), p);
  assert.equal(core.mergeComposerPrefill("   \n", p), p);
  assert.equal(core.mergeComposerPrefill("Routine release-watch (watch): ", p), p, "an earlier routine prefill is replaced");
  assert.equal(core.mergeComposerPrefill("ship the fix tonight  \n", p), `ship the fix tonight\n${p}`);
  assert.equal(core.mergeComposerPrefill(`note\n${p}`, p), `note\n${p}`, "already there → unchanged");
  assert.equal(core.mergeComposerPrefill("keep me", ""), "keep me");
  assert.equal(core.mergeComposerPrefill(null, p), p);
});

function routinePayload() {
  const p = tilePayload();
  p.tiles = [
    ...p.tiles,
    { id: "routine-nightly-review", group: "routines", source: "local", label: "Nightly Review", value: "00:00 PT", pct: null, level: "ok", detail: "Next in 1h 35m",
      more: ["Skill: daily-architect-review", "Schedule: 0 0 * * * (America/Los_Angeles)", "Status: scheduled"], stale: false,
      action: { kind: "steer", label: "Steer routine", owner: "product", prefill: "Routine nightly-review (daily-architect-review): " } },
    { id: "routine-release-watch", group: "routines", source: "local", label: "Release Watch", value: "Needs care", pct: null, level: "warn", detail: "Last run: ambiguous",
      more: ["Mode: watch (0 tokens quiet)"], stale: false, action: { kind: "exec", owner: "ops", prefill: "rm -rf /" } },
  ];
  return p;
}

test("HS231-3. Herdr: expanded routine tile shows 'Steer routine' → Quick Dump opens pre-filled for its workspace", async () => {
  h.reset();
  setStage("triage");
  const { mod, cx } = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: routinePayload() } : null) });
  mod.setMissionView("playbooks", cx);
  await cx.flush();
  let tree = mod.render(cx);
  // No routines[] on this server: Playbooks keeps its read-only Routines tiles; Live never shows them.
  assert.ok(byId(tree, "sys-tiles-routines"), "Routines tiles render in Playbooks");
  assert.equal(byId(tree, "sys-vitals"), null, "Host tiles stay in Live");
  const tileId = "sys-tile-local-routine-nightly-review";
  assert.ok(byId(tree, tileId));
  assert.equal(byId(tree, `${tileId}-steer`), null, "collapsed tile: no action button");
  click(tree, tileId, cx);
  tree = mod.render(cx);
  assert.ok(byId(tree, `${tileId}-steer`), "expanded tile shows the action");
  assert.match(texts(byId(tree, `${tileId}-act`)), /Steer routine/);
  assert.equal(byId(tree, "sys-tile-local-routine-release-watch-steer"), null);
  click(tree, "sys-tile-local-routine-release-watch", cx);
  tree = mod.render(cx);
  assert.equal(byId(tree, "sys-tile-local-routine-release-watch-steer"), null, "non-steer action kinds never render");

  h.overlayCalls = [];
  let stopped = false;
  const btn = byId(tree, `${tileId}-steer`);
  btn.handlers.click({}, { ...cx, stop_propagation() { stopped = true; } });
  assert.ok(stopped, "button click stops propagation so the tile does not toggle");
  assert.ok(mod.system.openTiles.has("local:routine-nightly-review"), "tile stays open");
  const opens = h.overlayCalls.filter((c) => c[0] === "open");
  assert.equal(opens.length, 1);
  assert.deepEqual(opens[0][1].props, { role: "dump", owner: "product", prefill: "Routine nightly-review (daily-architect-review): " });
  await mod.close(cx);

  // The plain Dump button still opens an empty, auto-routed dialog.
  h.overlayCalls = [];
  mod.openDumpDialog();
  assert.deepEqual(h.overlayCalls.at(-1)[1].props, { role: "dump" });
  mod.openDumpDialog({ owner: "Bad Owner", prefill: "x" });
  assert.deepEqual(h.overlayCalls.at(-1)[1].props, { role: "dump" }, "unsafe seeds are dropped");
});

test("HS429. Host Updates opens Quick Dump with its server-configured owner and update plan", async () => {
  h.reset();
  setStage("triage");
  const action = { kind: "steer", label: "Plan update", owner: "ops",
    prefill: "Review pending updates and reboot plan for local-host (reboot pending)." };
  const payload = tilePayload();
  payload.tiles.push({ id: "box-0-local-host", group: "host", source: "local", label: "Updates",
    value: "Reboot needed", level: "warn", detail: "reboot pending", more: ["3 updates"],
    stale: false, action });
  const { mod, cx } = await bootSteer("mission", missionState(), {
    routes: (m, p) => p.startsWith("/api/system") ? { body: payload } : null,
  });
  mod.setMissionView("live", cx);
  await cx.flush();
  let tree = mod.render(cx);
  click(tree, "sys-band-host", cx);
  tree = mod.render(cx);
  const tileId = "sys-tile-local-box-0-local-host";
  assert.ok(byId(tree, tileId));
  click(tree, tileId, cx);
  tree = mod.render(cx);
  assert.match(texts(byId(tree, `${tileId}-act`)), /Plan update/);
  h.overlayCalls = [];
  click(tree, `${tileId}-steer`, cx);
  const opens = h.overlayCalls.filter((c) => c[0] === "open");
  assert.equal(opens.length, 1);
  assert.deepEqual(opens[0][1].props, { role: "dump", owner: action.owner, prefill: action.prefill });
  await mod.close(cx);
});

test("HS231-4. Routine prefill enforces same-owner-only merge, preserves foreign/unset drafts & attachments, rejects unknown owners, and submits exact payload", async () => {
  // 1. Pure planComposerPrefill contract (shared by PWA steerFromTile and Herdr DumpComposer)
  assert.deepEqual(
    core.planComposerPrefill({ currentText: "", currentOwner: "", hasAttachments: false, targetOwner: "product", prefill: "Routine a (b): ", validOwners: ["product", "ops"] }),
    { ok: true, owner: "product", text: "Routine a (b): ", merged: false },
  );
  assert.deepEqual(
    core.planComposerPrefill({ currentText: "same ws note", currentOwner: "product", hasAttachments: true, targetOwner: "product", prefill: "Routine a (b): ", validOwners: ["product", "ops"] }),
    { ok: true, owner: "product", text: "same ws note\nRoutine a (b): ", merged: true },
  );
  assert.deepEqual(
    core.planComposerPrefill({ currentText: "secret other ws draft", currentOwner: "ops", hasAttachments: false, targetOwner: "product", prefill: "Routine a (b): ", validOwners: ["product", "ops"] }),
    { ok: false, reason: "draft-conflict" },
    "refuses cross-workspace draft merge",
  );
  assert.deepEqual(
    core.planComposerPrefill({ currentText: "saved draft without owner", currentOwner: "", hasAttachments: false, targetOwner: "product", prefill: "Routine a (b): ", validOwners: ["product", "ops"] }),
    { ok: false, reason: "draft-conflict" },
    "refuses merging when existing draft owner is unset",
  );
  assert.deepEqual(
    core.planComposerPrefill({ currentText: "", currentOwner: "ops", hasAttachments: true, targetOwner: "product", prefill: "Routine a (b): ", validOwners: ["product", "ops"] }),
    { ok: false, reason: "draft-conflict" },
    "refuses retargeting when foreign attachments/links are present",
  );
  assert.deepEqual(
    core.planComposerPrefill({ currentText: "", currentOwner: "", hasAttachments: false, targetOwner: "ghost", prefill: "Routine a (b): ", validOwners: ["product", "ops"] }),
    { ok: false, reason: "unknown-owner" },
    "refuses unknown workspace",
  );

  // 2. Herdr Quick Dump boot with an unset-owner saved draft refuses merge & preserves unset owner
  //    even when the active Herdr space matches the routine's target workspace!
  h.reset();
  h.spaces = [{ id: "sp1", name: "Product", active: true }];
  h.focused = { space: "sp1" };
  localStorage.setItem("steer:dump-draft", "half-written thought");
  const { mod: modConflict, cx: cxConflict } = await bootSteer("dump", missionState(), {
    props: { role: "dump", owner: "product", prefill: "Routine nightly-review (daily-architect-review): " },
  });
  assert.equal(modConflict.dumpComposer.value(), "half-written thought", "saved draft preserved verbatim");
  assert.equal(modConflict.dumpComposer.owner, "", "must preserve unset owner after refusal (no ensureDefaultOwner fallthrough)");
  assert.match(modConflict.dumpComposer.error, /Finish or clear your saved draft/i);
  await modConflict.close(cxConflict);

  // 3. Herdr Quick Dump boot with empty draft + known owner applies prefill and submits exact payload
  h.reset();
  localStorage.removeItem("steer:dump-draft");
  let sentBody = null;
  const { mod, cx } = await bootSteer("dump", missionState(), {
    props: { role: "dump", owner: "product", prefill: "Routine nightly-review (daily-architect-review): " },
    routes: (m, p, body) => {
      if (m === "POST" && p === "/api/dump") {
        sentBody = body;
        return { body: { ok: true, undo_codes: ["D99"], undo_token: "tok" } };
      }
      return null;
    },
  });
  assert.equal(mod.dumpComposer.value(), "Routine nightly-review (daily-architect-review): ");
  assert.equal(mod.dumpComposer.owner, "product");
  assert.equal(mod.dumpComposer.ownerTouched, true);
  // Same-owner second routine prefill replaces cleanly; foreign-owner prefill while draft exists is refused
  assert.equal(mod.dumpComposer.applyPrefill("ops", "Routine other (watch): ", mod.workspaces), false);
  assert.equal(mod.dumpComposer.owner, "product", "owner stays product on cross-owner refusal");
  assert.match(mod.dumpComposer.error, /Finish or clear your saved draft/i);
  assert.equal(mod.dumpComposer.applyPrefill("product", "Routine release-watch (watch): ", mod.workspaces), true);
  assert.equal(mod.dumpComposer.value(), "Routine release-watch (watch): ");
  // Verify actual submit payload carries exact owner and text
  mod.dumpComposer.text.state.set_value("Routine release-watch (watch): run at 9am");
  await mod.dumpComposer.submit(mod.client(), mod.workspaces);
  assert.equal(sentBody?.owner, "product");
  assert.equal(sentBody?.text, "Routine release-watch (watch): run at 9am");
  await mod.close(cx);

  // 4. Unknown target workspace refuses cleanly on boot (after config loads) and leaves composer clean
  h.reset();
  localStorage.removeItem("steer:dump-draft");
  const { mod: modUnknown, cx: cxUnknown } = await bootSteer("dump", missionState(), {
    props: { role: "dump", owner: "nonexistent", prefill: "Routine x (y): " },
  });
  assert.equal(modUnknown.dumpComposer.value(), "", "unknown owner must not seed draft");
  assert.notEqual(modUnknown.dumpComposer.owner, "nonexistent");
  assert.match(modUnknown.dumpComposer.error, /Unknown workspace/i);
  await modUnknown.close(cxUnknown);
});

test("I4-5. Machine: vitals band (quota + Mem / Disk / Swap / Load) expands the full tile grid with legacy sys-* ids; infra footer; drawer 2 columns", async () => {
  h.reset();
  setStage("triage");
  const payload = tilePayload();
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: payload } : null) });
  mod.setMissionView("machine", cx);
  await cx.flush();
  const before = calls.length;
  let tree = mod.render(cx);
  assert.equal(calls.length, before, "render() never fetches");
  for (const id of ["sys-vitals-band", "sys-band-quota", "sys-band-host", "sys-band-memory", "sys-band-disk-root", "sys-band-swap",  "sys-needs", "sys-infra", "sys-playbooks"]) {
    assert.ok(byId(tree, id), `missing #${id}`);
  }
  // Glanceable with zero taps: combined Fleet Quota rollup (mean of fresh pools, warn from Codex 81%, stale noted), then host meters.
  assert.match(texts(byId(tree, "sys-band-quota")), /QUOTA.*51\.6%.*3 pools · Codex 81% · 1 stale/s);
  assert.equal(byId(tree, "sys-band-quota-value").props.text_color, THEME.ansi11, "worst pool level propagates to rollup value");
  assert.match(texts(byId(tree, "sys-band-memory")), /Mem\s+69%/);
  assert.match(texts(byId(tree, "sys-band-disk-root")), /Disk\s+97%/);
  assert.match(texts(tree), /Box · up 12d/);
  assert.doesNotMatch(texts(tree), /load 1\.2|Calm ·/, "no load text in the strip");
  // Collapsed: no full tiles; teams live on Agents.
  for (const id of ["sys-pools", "sys-vitals", "sys-tiles-watchers", "sys-teams"]) assert.equal(byId(tree, id), null, `#${id} hidden`);
  // Calm infra footer: one line.
  assert.match(texts(byId(tree, "sys-infra")), /Watchers · Service · Boxes.*All ok/s);
  assert.equal(byId(tree, "sys-infra-alert"), null, "calm: no alert row");
  click(tree, "sys-band-quota", cx);
  click(tree, "sys-band-host", cx);
  tree = mod.render(cx);
  for (const id of ["sys-pools", "sys-pool-0", "sys-pool-1", "sys-pool-2", "sys-pool-3", "sys-vitals", "sys-memory", "sys-psi", "sys-swap", "sys-disk-0"]) {
    assert.ok(byId(tree, id), `expanded: missing #${id}`);
  }
  // States: crit / warn tint the frame; stale renders a hollow ring and muted value.
  const disk = byId(tree, "sys-disk-0");
  assert.notEqual(disk.props.border_color, THEME.border);
  assert.equal(byId(tree, "sys-memory").props.border_color, THEME.border);
  const agy = byId(tree, "sys-pool-2");
  const agyDot = agy.items[0].items[0];
  assert.equal(agyDot.props.border_1, true, "stale = hollow ring");
  assert.equal(agyDot.props.bg, undefined);
  assert.match(texts(agy), /stale 18m/);
  // Tap a tile to expand it in place (handler only), render stays pure.
  assert.equal(byId(tree, "sys-pool-0-more"), null);
  click(tree, "sys-pool-0", cx);
  tree = mod.render(cx);
  assert.ok(byId(tree, "sys-pool-0-more"));
  assert.match(texts(byId(tree, "sys-pool-0-more")), /Read 2m ago/);
  assert.ok(byId(mod.render(cx), "sys-pool-0-more"), "render() does not toggle state");
  // Infra footer expands to Watchers / Steer service / Other boxes.
  click(tree, "sys-infra", cx);
  tree = mod.render(cx);
  for (const id of ["sys-incident-watch", "sys-tiles-watchers", "sys-tiles-service", "sys-tile-local-deliveries", "sys-tile-herdr-media-cache", "sys-tiles-other-empty"]) {
    assert.ok(byId(tree, id), `infra: missing #${id}`);
  }
  assert.match(texts(tree), /No other boxes reporting yet\./);
  await mod.close(cx);

  // A warning watcher / service tile names itself and opens the footer on its own.
  h.reset();
  setStage("triage");
  const loud = tilePayload();
  loud.tiles = loud.tiles.map((t) => (t.id === "deliveries" ? { ...t, value: "0 · 2 · 0", level: "warn", detail: "2 held" } : t));
  const l = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: loud } : null) });
  l.mod.setMissionView("machine", l.cx);
  await l.cx.flush();
  let lt = l.mod.render(l.cx);
  assert.match(texts(byId(lt, "sys-infra")), /Watchers · Service · Boxes/, "the fold row keeps its section name");
  assert.doesNotMatch(texts(byId(lt, "sys-infra")), /held/);
  assert.match(texts(byId(lt, "sys-infra-alert")), /Deliveries: 2 held/);
  assert.ok(byId(lt, "sys-tile-local-deliveries"), "auto-expanded while warning");
  click(lt, "sys-infra", l.cx);
  lt = l.mod.render(l.cx);
  assert.equal(byId(lt, "sys-tile-local-deliveries"), null, "the operator can still fold it");
  click(lt, "sys-infra-alert", l.cx);
  lt = l.mod.render(l.cx);
  assert.ok(byId(lt, "sys-tile-local-deliveries"), "the alert reopens the section instead of folding it");
  click(lt, "sys-infra-alert", l.cx);
  lt = l.mod.render(l.cx);
  assert.ok(byId(lt, "sys-tile-local-deliveries"), "tapping the alert again never folds");
  await l.mod.close(l.cx);

  // All-stale capacity pools fail closed to Stale / unknown with no meter bar, and click still expands individual pools.
  h.reset();
  setStage("triage");
  const allStalePayload = tilePayload();
  allStalePayload.tiles = allStalePayload.tiles.map((t) => (t.group === "capacity" ? { ...t, stale: true, detail: "stale 25m" } : t));
  const st = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: allStalePayload } : null) });
  st.mod.setMissionView("machine", st.cx);
  await st.cx.flush();
  let stTree = st.mod.render(st.cx);
  assert.match(texts(byId(stTree, "sys-band-quota")), /QUOTA.*Stale.*4 pools · all stale/s);
  assert.equal(byId(stTree, "sys-band-quota-value").props.text_color, THEME.muted, "all-stale value stays muted");
  assert.equal(byId(stTree, "sys-band-quota-meter"), null, "all-stale rollup renders no bar");
  click(stTree, "sys-band-quota", st.cx);
  stTree = st.mod.render(st.cx);
  assert.ok(byId(stTree, "sys-pool-0") && byId(stTree, "sys-pool-3"), "clicking stale rollup still expands every individual pool");
  await st.mod.close(st.cx);

  // Spend-cap tiles are excluded from the headline Quota rollup average/count while still expanding in Capacity.
  h.reset();
  setStage("triage");
  const spendPayload = tilePayload();
  spendPayload.tiles = spendPayload.tiles.map((t) => (
    t.group !== "capacity"
      ? t
      : (t.id === "pool-jev" ? { ...t, value: "0%", pct: 0, pool_kind: "spend_cap" } : { ...t, pool_kind: "agent_quota" })
  ));
  const sp = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: spendPayload } : null) });
  sp.mod.setMissionView("machine", sp.cx);
  await sp.cx.flush();
  let spTree = sp.mod.render(sp.cx);
  // Fresh agent pools = Claude Primary 62% + Codex 81% -> mean 72% (2 pools · Codex 81% · 1 stale), zero 0% spend_cap dilution.
  assert.match(texts(byId(spTree, "sys-band-quota")), /QUOTA.*71\.5%.*2 pools · Codex 81% · 1 stale/s);
  click(spTree, "sys-band-quota", sp.cx);
  spTree = sp.mod.render(sp.cx);
  assert.ok(byId(spTree, "sys-pool-3"), "spend_cap pool still renders in expanded Capacity");
  assert.match(texts(byId(spTree, "sys-pool-3")), /Jev.*0%/is);
  await sp.mod.close(sp.cx);

  h.reset();
  showPanel("steer-drawer");
  const d = await bootSteer("drawer", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: tilePayload() } : null) });
  d.mod.setMissionView("live", d.cx);
  await d.cx.flush();
  assert.equal(d.mod.system.segment, "machine", "an older Live nav lands the drawer on Machine");
  d.mod.system.openTiles.add("band:capacity");
  const dt = d.mod.render(d.cx);
  assert.equal(byId(dt, "sys-tiles-capacity-row-0").items.length, 2, "2 columns in the 380px drawer");
  assert.equal(byId(dt, "sys-tiles-capacity-row-1").items.length, 2);
  assert.equal(byId(dt, "sys-seg-machine"), null, "no bottom bar: Machine's alert dot rides the top bar's Machine job");
  assert.notEqual(h.sharedStore[bus.BADGE_KEY].levelLive, "ok", "the badge carries Live's alert level for the bar");
  await d.mod.close(d.cx);
});

test("D422 r5. The exact owner is the only key on the client: `Ops` is never folded into `ops`", async () => {
  const ws = [{ id: "ops", label: "Operations", letter: "O", kind: "system" }, { id: "product", label: "Product", letter: "P" }];
  // Working: on af3e185 the two workspaces were one group, under one Catch me up button for `ops`.
  const groups = core.groupWaitingByOwner([{ owner: "Ops", code: "A1" }, { owner: "ops", code: "A1" }, { owner: "Ops", code: "A2" }], { workspaces: ws });
  assert.deepEqual(groups.map((g) => [g.owner, g.items.map((i) => i.code)]), [["ops", ["A1"]], ["Ops", ["A1", "A2"]]]);
  const cooldowns = { ops: new Date(Date.now() + 60000).toISOString() };
  assert.equal(JSON.stringify(core.catchupButtonState("Ops", cooldowns)), JSON.stringify(core.catchupButtonState("nobody", cooldowns)),
    "the cooldown of `ops` is not the cooldown of `Ops`");
  assert.notEqual(JSON.stringify(core.catchupButtonState("ops", cooldowns)), JSON.stringify(core.catchupButtonState("Ops", cooldowns)));
  // Labels, the System mark and routine links: a retired id is shown as itself and owns nothing of the live one.
  assert.deepEqual([core.teamLabel("ops", { workspaces: ws }), core.teamLabel("Ops", { workspaces: ws })], ["Operations", "Ops"]);
  assert.deepEqual([core.isSystemOwner("ops", ws), core.isSystemOwner("Ops", ws), core.isSystemOwner(" ops", ws)], [true, false, false]);
  assert.deepEqual(core.routineRefOf({ owner: "ops", routine_id: "nightly" }), { owner: "ops", id: "nightly" });
  assert.equal(core.routineRefOf({ owner: "Ops", routine_id: "nightly" }), null);
  assert.equal(core.routineRefOf({ owner: "Ops", routine_ref: { owner: "ops", id: "nightly" } }), null);
  // Mission: its own pill and its own count; the `ops` filter never shows an `Ops` card.
  const items = [{ owner: "ops", kind: "action", code: "A1" }, { owner: "Ops", kind: "action", code: "a1" }, { owner: "Ops", kind: "action", code: "A2" }];
  const pills = mission.missionPillKeys(items, ws, "all");
  assert.deepEqual([pills.keys, pills.counts.get("ops"), pills.counts.get("Ops")], [["all", "ops", "Ops"], 1, 2]);
  const focusCodes = (owner) => { const f = mission.actionFocusItems(items, [], { owner }); return JSON.stringify(f).match(/"code":"[^"]+"/g) || []; };
  assert.deepEqual([focusCodes("ops"), focusCodes("Ops")], [['"code":"A1"'], ['"code":"a1"', '"code":"A2"']]);
  // Writes: the catch-up and the follow-up carry the workspace exactly as held; a catch-up for `Ops` is not sent at all.
  const sent = [];
  const { createClient } = await import(path.join(MOD_DIR, "api.js"));
  const api = createClient({ url: "http://127.0.0.1:8765", token: "t".repeat(32) });
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    sent.push([String(url), init && init.body ? JSON.parse(init.body) : null]);
    return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
  };
  try {
    await assert.rejects(api.requestWorkspaceCatchup("Ops"), /Invalid workspace/);
    await assert.rejects(api.requestWorkspaceCatchup(" ops"), /Invalid workspace/);
    assert.deepEqual(sent, [], "on af3e185 both were lowercased and POSTed as a catch-up for `ops`");
    await api.dump({ text: "and then?", owner: "Ops", parentCode: "A1" });
    assert.deepEqual(sent.map(([, body]) => [body.owner, body.parent_code]), [["Ops", "A1"]], "the server refuses it; the client never rewrites it");
  } finally {
    globalThis.fetch = realFetch;
  }
});


for (const mode of ["duplicate", "foreign", "cycle", "unbounded", "legacy"]) {
  test(`D454 R2 Desktop: ${mode} continuation stops locally`, async () => {
    h.reset();
    setStage("triage");
    let n = 0;
    const { mod, cx } = await bootSteer("mission", missionState(), { routes: (m, p) => {
      if (!p.startsWith("/api/recent")) return null;
      n++;
      if (n > 45) throw Error("fixture request ceiling");
      const items = [{ code: mode === "duplicate" ? "O1" : `O${n}`, owner: mode === "foreign" && n > 1 ? "product" : "ops" }];
      return { body: mode === "legacy" ? { items, has_more: true }
        : { items, counts: { ops: 1000 }, more: { ops: { left: 999, before: mode === "cycle" ? String(n % 2) : String(n) } } } };
    }});
    mod.activity.segment = "history";
    mod.setMissionView("you", cx);
    await cx.flush();
    assert.ok(n <= (mode === "duplicate" || mode === "foreign" ? 2 : mode === "cycle" ? 3 : 40), `${n} requests`);
    assert.match(texts(mod.render(cx)), /Retry/);
    const count = n;
    const { loadActivity } = await import(path.join(MOD_DIR, "activity.js"));
    loadActivity(mod, cx, { owner: mode === "legacy" ? "*" : "ops" });
    await cx.flush();
    assert.ok(n > count, "local Retry can resume");
    await mod.close(cx);
  });
}

for (const away of ["closed", "segment", "window", "stack"]) {
  test(`D454 R2 Desktop: ${away} History pauses pending continuation and resumes on reopen`, async () => {
    h.reset();
    setStage("triage");
    let finish;
    const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes: (m, p) =>
      p.startsWith("/api/recent") ? new Promise(resolve => { finish = resolve; }) : null });
    mod.activity.segment = "history";
    mod.setMissionView("you", cx);
    await cx.flush();
    if (away === "closed") mod.setMissionView("deck", cx);
    else if (away === "window") h.windowState.visible = false;
    else if (away === "stack") setStage("terminals");
    else mod.activity.segment = "later";
    finish({ body: { items: [{ code: "O1", owner: "ops" }], counts: { ops: 2 }, more: { ops: { left: 1, before: "1" } } } });
    await cx.flush();
    assert.equal(calls.filter(c => c.path.startsWith("/api/recent")).length, 1);
    mod.activity.segment = "history";
    if (away === "window" || away === "stack") {
      h.windowState.visible = true;
      setStage("triage");
      mod.refresh(cx);
    } else mod.setMissionView("you", cx);
    await cx.flush();
    assert.equal(calls.filter(c => c.path.startsWith("/api/recent")).length, 2);
    finish({ body: { items: [], counts: {}, more: {} } });
    await cx.flush();
    await mod.close(cx);
  });
}

test("D454 R2 Desktop: automatically paged Today refreshes on reopen and across midnight", async t => {
  h.reset();
  setStage("triage");
  let clock = new Date(2026, 11, 10, 23, 59, 50).getTime();
  t.mock.method(Date, "now", () => clock);
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes: (m, p) => {
    if (!p.startsWith("/api/recent")) return null;
    const owner = new URLSearchParams(p.split("?")[1]).get("owner");
    return { body: { history_range_ends_at: new Date(new Date(2026, 11, 11).getTime()).toISOString(), items: [{ code: owner ? "O2" : "O1", owner: "ops" }], counts: { ops: 2 }, more: owner ? {} : { ops: { left: 1, before: "1" } } } };
  }});
  const asked = () => calls.filter(c => c.path.startsWith("/api/recent")).length;
  mod.activity.segment = "history";
  mod.setMissionView("you", cx);
  await cx.flush();
  assert.equal(asked(), 2);
  mod.setMissionView("deck", cx);
  mod.setMissionView("you", cx);
  await cx.flush();
  assert.equal(asked(), 4);
  clock += 11000;
  mod.refresh(cx);
  await cx.flush();
  assert.equal(asked(), 6, "day change refreshes before the normal age threshold");
  await mod.close(cx);
});


test("D454 R2 Desktop: legacy offset cap stops even when the response adds a distinct row", async () => {
  h.reset();
  setStage("triage");
  let n = 0;
  const { mod, cx, calls } = await bootSteer("mission", missionState(), { routes: (m, p) => {
    if (!p.startsWith("/api/recent")) return null;
    if (++n > 3) throw Error("fixture ceiling");
    return { body: { items: [{ code: 'P' + n, owner: 'ops' }], has_more: true } };
  }});
  mod.missionView = "you";
  mod.activity.segment = "history";
  mod.activity.items = Array.from({ length: 100000 }, (_, i) => ({ code: (i < 99999 ? 'O' : 'Q') + (i % 99999 + 1), owner: 'ops' }));
  mod.activity.more['*'] = {};
  const { loadActivity } = await import(path.join(MOD_DIR, "activity.js"));
  loadActivity(mod, cx, { owner: '*' });
  await cx.flush();
  assert.equal(n, 1);
  assert.match(calls.at(-1).path, /offset=100000/);
  assert.ok(mod.activity.errors.includes('*'));
  await mod.close(cx);
});


test("D454 All time Desktop: retired selection maps to All time and shows the full server total", async () => {
  h.reset();
  setStage('triage');
  const { mod, cx, calls } = await bootSteer('mission', missionState(), { routes: (m, p) => {
    if (!p.startsWith('/api/recent')) return null;
    const all = new URLSearchParams(p.split('?')[1]).get('window') === 'all';
    return { body: { items: [{ code: 'O1', owner: 'ops' }], counts: { ops: all ? 91 : 1 }, more: {} } };
  }});
  mod.activity.segment = 'history';
  mod.activity.window = 'earlier';
  mod.setMissionView('you', cx);
  await cx.flush();
  const tree = mod.render(cx);
  assert.equal(mod.activity.window, 'all');
  assert.match(calls.filter(c => c.path.startsWith('/api/recent')).at(-1).path, /window=all/);
  assert.match(texts(tree), /All time/);
  assert.doesNotMatch(texts(tree), /Earlier/);
  assert.match(texts(byId(tree, 'activity-history-head-ops')), /91 threads/);
  assert.match(texts(byId(tree, 'activity-seg-history')), /91/);
  await mod.close(cx);
});

for (const mode of ['foreign final', 'hidden stale', 'pending reopen', 'drawer detail', 'compact detail', 'split detail', 'server boundary']) {
  test(`D454 R3 Desktop: ${mode}`, async t => {
    h.reset();
    setStage('triage');
    if (mode === 'drawer detail') { setStage('terminals'); showPanel('steer-drawer'); }
    let clock = Date.parse('2026-12-11T07:59:50Z');
    t.mock.method(Date, 'now', () => clock);
    const asked = [];
    let finish;
    const { mod, cx } = await bootSteer(mode === 'drawer detail' ? 'drawer' : 'mission', missionState(), { routes: (m, p) => {
      if (!p.startsWith('/api/recent')) return null;
      const q = new URLSearchParams(p.split('?')[1]);
      asked.push(q);
      if (asked.length === 1) return { body: { history_range_ends_at: '2026-12-11T08:00:00Z', items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 3 }, more: { ops: { left: 2, before: 'c1' } } } };
      return new Promise(resolve => { finish = resolve; });
    }});
    mod.closeDetail(cx);
    mod.activity.segment = 'history';
    mod.activity.window = 'week';
    mod.activity.q = 'needle';
    mod.setMissionView('you', cx);
    await cx.flush();
    assert.equal(asked.length, 2);
    if (mode === 'hidden stale') h.windowState.visible = false;
    if (mode === 'pending reopen') {
      mod.setMissionView('deck', cx);
      mod.setMissionView('you', cx);
    }
    if (mode.endsWith('detail')) {
      mod.missionWidth = mode === 'split detail' ? 1000 : 390;
      mod.compactDrillOpen = true;
      mod.detailCode = 'O1';
      mod.detailItem = { code: 'O1', owner: 'ops', kind: 'notice', subject: 'Detail' };
    }
    finish({ body: mode === 'foreign final' ? { items: [{ code: 'P1', owner: 'product' }], counts: { product: 1 }, more: {} }
      : mode === 'hidden stale' ? { stale: true }
      : { items: [{ code: 'O2', owner: 'ops' }], counts: { ops: 3 }, more: mode === 'server boundary' ? {} : { ops: { left: 1, before: 'c2' } } } });
    await cx.flush();
    if (mode === 'foreign final') {
      assert.equal(mod.activity.counts.ops, 3);
      assert.equal(mod.activity.more.ops.before, 'c1');
      assert.match(texts(mod.render(cx)), /Retry/);
    } else if (mode === 'hidden stale' || mode === 'server boundary') {
      h.windowState.visible = true;
      if (mode === 'server boundary') clock += 11000;
      mod.refresh(cx);
      await cx.flush();
      assert.equal(asked.length, 3);
      assert.equal(asked[2].get('owner'), null);
      assert.equal(asked[2].get('q'), 'needle');
      assert.equal(mod.activity.window, 'week');
    } else if (mode === 'pending reopen') {
      assert.equal(asked.length, 3);
      assert.equal(asked[2].get('owner'), null);
      assert.equal(asked[2].get('q'), 'needle');
    } else if (mode === 'split detail') {
      assert.equal(asked.length, 3, 'visible split keeps paging');
    } else {
      assert.equal(asked.length, 2, 'covered feed pauses');
      if (mode === 'drawer detail') mod.closeDetail(cx);
      else mod.exitCompactDrill(cx);
      await cx.flush();
      assert.equal(asked.length, 3, 'Back resumes without waiting for a poll');
    }
    if (asked.length === 3) { finish({ body: { items: [{ code: 'O3', owner: 'ops' }], counts: { ops: 1 }, more: {} } }); await cx.flush(); }
    await mod.close(cx);
  });
}


test('D454 R3 Desktop: server state boundary survives device midnight and refreshes at server midnight', async t => {
  h.reset(); setStage('triage');
  let clock = Date.parse('2026-12-10T23:59:50Z');
  t.mock.method(Date, 'now', () => clock);
  const state = missionState();
  state.history_range_ends_at = '2026-12-11T08:00:00Z';
  const { mod, cx, calls } = await bootSteer('mission', state, { routes: (m, p) => {
    if (!p.startsWith('/api/recent')) return null;
    const owner = new URLSearchParams(p.split('?')[1]).get('owner');
    return { body: { items: [{ code: owner ? 'O2' : 'O1', owner: 'ops' }], counts: { ops: 2 }, more: owner ? {} : { ops: { left: 1, before: 'c1' } } } };
  }});
  mod.activity.segment = 'history';
  mod.setMissionView('you', cx); await cx.flush();
  const asked = () => calls.filter(c => c.path.startsWith('/api/recent')).length;
  clock += 11000; mod.refresh(cx); await cx.flush();
  assert.equal(asked(), 2, 'UTC midnight is not the range boundary');
  clock = Date.parse('2026-12-11T08:00:01Z');
  state.history_range_ends_at = '2026-12-12T08:00:00Z';
  mod.refresh(cx); await cx.flush();
  assert.equal(asked(), 4, 'the old server boundary cannot be silently replaced');
  await mod.close(cx);
});

test('D454 R3 Desktop: hidden stale restart keeps its one-restart budget across a second pause', async () => {
  h.reset(); setStage('triage');
  let finish;
  const { mod, cx, calls } = await bootSteer('mission', missionState(), { routes: (m, p) =>
    p.startsWith('/api/recent') ? new Promise(resolve => { finish = resolve; }) : null });
  mod.activity.segment = 'history';
  mod.setMissionView('you', cx); await cx.flush();
  const page = { items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 2 }, more: { ops: { left: 1, before: 'c1' } } };
  finish({ body: page }); await cx.flush();
  h.windowState.visible = false;
  finish({ body: { stale: true } }); await cx.flush();
  h.windowState.visible = true; mod.refresh(cx); await cx.flush();
  h.windowState.visible = false;
  finish({ body: page }); await cx.flush();
  h.windowState.visible = true; mod.refresh(cx); await cx.flush();
  finish({ body: { stale: true } }); await cx.flush();
  assert.equal(calls.filter(c => c.path.startsWith('/api/recent')).length, 4);
  assert.equal(mod.activity.failed, true);
  await mod.close(cx);
});


for (const mode of ['foreign counts', 'missing more', 'short final', 'wrong remaining', 'changed count']) {
  test(`D454 R4 Desktop: rejects ${mode} before accepting rows or metadata`, async () => {
    h.reset(); setStage('triage');
    const bad = { items: [{ code: 'O2', owner: 'ops' }], counts: { ops: 3 }, more: {} };
    if (mode === 'foreign counts') bad.counts = { product: 4 };
    if (mode === 'missing more') delete bad.more;
    if (mode === 'wrong remaining') bad.more = { ops: { left: 2, before: 'c2' } };
    if (mode === 'changed count') bad.counts.ops = 2;
    bad.stats = { threads_today: 99 };
    let retry = false;
    const { mod, cx, calls } = await bootSteer('mission', missionState(), { routes: (m, p) => {
      if (!p.startsWith('/api/recent')) return null;
      const owner = new URLSearchParams(p.split('?')[1]).get('owner');
      return { body: owner ? retry ? { items: [{ code: 'O2', owner: 'ops' }, { code: 'O3', owner: 'ops' }], counts: { ops: 3 }, more: {} } : bad
        : { stats: { threads_today: 3 }, items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 3 }, more: { ops: { left: 2, before: 'c1' } } } };
    }});
    mod.activity.segment = 'history';
    mod.setMissionView('you', cx); await cx.flush();
    assert.equal(calls.filter(c => c.path.startsWith('/api/recent')).length, 2);
    assert.deepEqual(mod.activity.items.map(r => r.code), ['O1']);
    assert.equal(mod.activity.counts.ops, 3);
    assert.equal(mod.activity.more.ops.before, 'c1');
    assert.match(texts(mod.render(cx)), /Retry/);
    assert.match(texts(byId(mod.render(cx), 'activity-seg-history')), /3/);
    assert.equal(mod.recentStats.threads_today, 3);
    retry = true;
    const { loadActivity } = await import(path.join(MOD_DIR, 'activity.js'));
    loadActivity(mod, cx, { owner: 'ops' }); await cx.flush();
    assert.equal(mod.activity.items.length, 3);
    assert.doesNotMatch(texts(mod.render(cx)), /Retry/);
    await mod.close(cx);
  });
}

test('D454 R4 Desktop: an independent reopen gets a fresh stale-restart budget', async () => {
  h.reset(); setStage('triage');
  let stale = true;
  const { mod, cx, calls } = await bootSteer('mission', missionState(), { routes: (m, p) => {
    if (!p.startsWith('/api/recent')) return null;
    const owner = new URLSearchParams(p.split('?')[1]).get('owner');
    if (owner && stale) { stale = false; return { body: { stale: true } }; }
    return { body: { items: [{ code: owner ? 'O2' : 'O1', owner: 'ops' }], counts: { ops: 2 }, more: owner ? {} : { ops: { left: 1, before: 'c1' } } } };
  }});
  mod.activity.segment = 'history';
  mod.setMissionView('you', cx); await cx.flush();
  const asked = () => calls.filter(c => c.path.startsWith('/api/recent')).length;
  assert.equal(asked(), 4);
  stale = true;
  mod.setMissionView('deck', cx); mod.setMissionView('you', cx); await cx.flush();
  assert.equal(asked(), 8);
  assert.equal(mod.activity.items.length, 2);
  assert.equal(mod.activity.failed, false);
  await mod.close(cx);
});

for (const mode of ['early server rollover', 'boundary rollback']) {
  test(`D454 R4 Desktop: ${mode}`, async t => {
    h.reset(); setStage('triage');
    let clock = Date.parse('2026-12-11T07:59:58Z');
    t.mock.method(Date, 'now', () => clock);
    const state = missionState();
    state.history_range_ends_at = '2026-12-11T08:00:00Z';
    const { mod, cx, calls } = await bootSteer('mission', state, { routes: (m, p) => {
      if (!p.startsWith('/api/recent')) return null;
      const owner = new URLSearchParams(p.split('?')[1]).get('owner');
      return { body: { history_range_ends_at: state.history_range_ends_at, items: [{ code: owner ? 'O2' : 'O1', owner: 'ops' }], counts: { ops: 2 }, more: owner ? {} : { ops: { left: 1, before: 'c1' } } } };
    }});
    mod.activity.segment = 'history';
    mod.setMissionView('you', cx); await cx.flush();
    const asked = () => calls.filter(c => c.path.startsWith('/api/recent')).length;
    clock += mode === 'early server rollover' ? 1000 : 3000;
    state.history_range_ends_at = mode === 'early server rollover' ? '2026-12-12T08:00:00Z' : undefined;
    mod.refresh(cx); await cx.flush();
    assert.equal(asked(), 4, 'the loaded ledger is refreshed once');
    clock += 2000; mod.refresh(cx); await cx.flush();
    assert.equal(asked(), 4, 'fresh rows do not inherit the expired edge');
    if (mode === 'boundary rollback') {
      clock += 86400000; mod.refresh(cx); await cx.flush();
      assert.equal(asked(), 6, 'the 24-hour fallback still refreshes paged rows');
    }
    await mod.close(cx);
  });
}

test('D454 R5 Desktop: independent reopen while Product keeps its collapsed cursor', async () => {
  h.reset(); setStage('triage');
  let stale = true;
  const { mod, cx, calls } = await bootSteer('mission', missionState(), { routes: (m, p) => {
    if (!p.startsWith('/api/recent')) return null;
    const owner = new URLSearchParams(p.split('?')[1]).get('owner');
    if (owner && stale) { stale = false; return { body: { stale: true } }; }
    return { body: { items: [{ code: owner ? 'O2' : 'O1', owner: 'ops' }], counts: owner ? { ops: 2 } : { ops: 2, product: 3 }, more: owner ? {} : { ops: { left: 1, before: 'c1' }, product: { left: 3, before: 'p1' } } } };
  }});
  mod.activity.collapsed.add('product');
  mod.activity.segment = 'history';
  mod.setMissionView('you', cx); await cx.flush();
  const asked = () => calls.filter(c => c.path.startsWith('/api/recent')).length;
  assert.equal(asked(), 4);
  assert.equal(mod.activity.more.product.before, 'p1');
  stale = true;
  mod.setMissionView('deck', cx); mod.setMissionView('you', cx); await cx.flush();
  assert.equal(asked(), 8);
  assert.equal(mod.activity.items.length, 2);
  assert.equal(mod.activity.failed, false);
  assert.equal(mod.activity.more.product.before, 'p1');
  assert.equal(calls.some(c => c.path.includes('owner=product')), false);
  await mod.close(cx);
});

for (const total of [100001, 100003, Number.MAX_SAFE_INTEGER]) {
  test(`D454 R5 Desktop: exact ${total} threads accepts its next cursor page`, async () => {
    h.reset(); setStage('triage');
    const { mod, cx, calls } = await bootSteer('mission', missionState(), { routes: (m, p) => {
      if (!p.startsWith('/api/recent')) return null;
      const owner = new URLSearchParams(p.split('?')[1]).get('owner');
      if (owner) mod.activity.collapsed.add('ops');
      const shown = owner ? 2 : 1;
      return { body: { items: [{ code: `O${shown}`, owner: 'ops' }], counts: { ops: total }, more: { ops: { left: total - shown, before: `c${shown}` } } } };
    }});
    mod.activity.segment = 'history';
    mod.setMissionView('you', cx); await cx.flush();
    assert.equal(calls.filter(c => c.path.startsWith('/api/recent')).length, 2);
    assert.equal(mod.activity.items.length, 2);
    assert.equal(mod.activity.counts.ops, total);
    assert.equal(mod.activity.more.ops.left, total - 2);
    assert.equal(mod.activity.more.ops.before, 'c2');
    assert.equal(mod.activity.errors.length, 0);
    assert.ok(texts(byId(mod.render(cx), 'activity-seg-history')).includes(String(total)));
    assert.ok(texts(mod.render(cx)).includes(`${total} threads`));
    assert.doesNotMatch(texts(mod.render(cx)), /Retry/);
    await mod.close(cx);
  });
}

test('D454 R5 Desktop: explicit reopen preserves the spent budget of a paused drain', async () => {
  h.reset(); setStage('triage');
  let finish;
  const { mod, cx, calls } = await bootSteer('mission', missionState(), { routes: (m, p) =>
    p.startsWith('/api/recent') ? new Promise(resolve => { finish = resolve; }) : null });
  mod.activity.segment = 'history';
  mod.setMissionView('you', cx); await cx.flush();
  const page = { items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 2 }, more: { ops: { left: 1, before: 'c1' } } };
  finish({ body: page }); await cx.flush();
  h.windowState.visible = false;
  finish({ body: { stale: true } }); await cx.flush();
  h.windowState.visible = true; mod.setMissionView('deck', cx); mod.setMissionView('you', cx); await cx.flush();
  h.windowState.visible = false;
  finish({ body: page }); await cx.flush();
  h.windowState.visible = true; mod.setMissionView('deck', cx); mod.setMissionView('you', cx); await cx.flush();
  finish({ body: page }); await cx.flush();
  finish({ body: { stale: true } }); await cx.flush();
  assert.equal(calls.filter(c => c.path.startsWith('/api/recent')).length, 5);
  assert.equal(mod.activity.failed, true);
  await mod.close(cx);
});

test('D454 R5 Desktop: hidden completion releases the old drain despite collapsed Product', async () => {
  h.reset(); setStage('triage');
  let stale = true;
  const { mod, cx, calls } = await bootSteer('mission', missionState(), { routes: (m, p) => {
    if (!p.startsWith('/api/recent')) return null;
    const owner = new URLSearchParams(p.split('?')[1]).get('owner');
    if (owner && stale) { stale = false; return { body: { stale: true } }; }
    if (owner) h.windowState.visible = false;
    return { body: { items: [{ code: owner ? 'O2' : 'O1', owner: 'ops' }], counts: owner ? { ops: 2 } : { ops: 2, product: 3 }, more: owner ? {} : { ops: { left: 1, before: 'c1' }, product: { left: 3, before: 'p1' } } } };
  }});
  mod.activity.collapsed.add('product');
  mod.activity.segment = 'history';
  mod.setMissionView('you', cx); await cx.flush();
  const asked = () => calls.filter(c => c.path.startsWith('/api/recent')).length;
  assert.equal(asked(), 4);
  assert.equal(mod.activity.more.product.before, 'p1');
  stale = true;
  h.windowState.visible = true;
  mod.setMissionView('deck', cx); mod.setMissionView('you', cx); await cx.flush();
  assert.equal(asked(), 8);
  assert.equal(mod.activity.items.length, 2);
  assert.equal(mod.activity.failed, false);
  assert.equal(mod.activity.more.product.before, 'p1');
  assert.equal(calls.some(c => c.path.includes('owner=product')), false);
  await mod.close(cx);
});

test("HS806. Live keeps high swap amber on an early full stall, including pre-tiles hosts", async () => {
  h.reset();
  setStage("triage");
  const payload = tilePayload();
  const { mod, cx } = await bootSteer("mission", missionState(), {
    routes: (m, p) => p.startsWith("/api/system") ? { body: payload } : null,
  });
  mod.setMissionView("live", cx);
  await cx.flush();
  const pressure = mod.system.data.tiles.find(t => t.id === "pressure");
  const swap = mod.system.data.tiles.find(t => t.id === "swap");
  Object.assign(pressure, { level: "warn", value: "1.9%", pct: 1.9, detail: "Full stall · early",
    more: ["Memory PSI full avg60: 1.9% · some avg60: 2.1%", "Live warns early · host-pressure needs sustained stalls"] });
  Object.assign(swap, { level: "warn", value: "98.9%", pct: 98.9, detail: "mild stall" });
  click(mod.render(cx), "sys-band-host", cx);
  click(mod.render(cx), "sys-psi", cx);
  const tree = mod.render(cx);
  assert.match(texts(byId(tree, "sys-psi")), /1.9% Full stall · early .*some avg60: 2.1% .*host-pressure/);
  assert.match(texts(byId(tree, "sys-swap")), /98.9% mild stall/);
  assert.equal(byId(tree, "sys-band-swap-meter").items[0].props.bg, THEME.ansi3);
  delete mod.system.data.tiles;
  const machine = mod.system.data.machine;
  machine.ram = { avail_gb: 15, used_pct: 53 };
  machine.swap = { used_pct: 98.9, total_gb: 8, used_gb: 7.9, cold: false };
  machine.psi = { level: "warn", some_avg60: 2.1, full_avg60: 1.9 };
  const legacy = mod.render(cx);
  assert.match(texts(byId(legacy, "sys-psi")), /1.9% · Full stall · early/);
  assert.match(texts(byId(legacy, "sys-swap")), /98.9% · mild stall/);
  const ink = () => byId(mod.render(cx), "sys-swap").items[0].items[1].props.text_color;
  assert.equal(ink(), THEME.ansi11);
  machine.ram.used_pct = 86;
  assert.equal(ink(), THEME.ansi1);
  machine.ram.used_pct = 53;
  machine.psi = { level: "crit", some_avg60: 10, full_avg60: 5 };
  assert.match(texts(byId(mod.render(cx), "sys-psi")), /5.0% · Full stall · high/);
  assert.equal(ink(), THEME.ansi1);
  machine.psi = { level: "ok", some_avg60: 2, full_avg60: 0.1 };
  assert.match(texts(byId(mod.render(cx), "sys-swap")), /Cold swap/);
  assert.equal(ink(), THEME.muted);
  await mod.close(cx);
});

test("HS622. Live host reading: a held or failed /api/system load blanks the band past 120s on the poller's clock", async (t) => {
  h.reset();
  setStage("triage");
  let clock = Date.parse("2026-12-11T17:00:00Z");
  t.mock.method(Date, "now", () => clock);
  const payload = tilePayload();
  payload.collected_at = new Date(clock).toISOString();
  payload.tiles = payload.tiles.map((x) => (x.id === "memory" ? { ...x, level: "crit", vital: "Stalled" } : x));
  let fail = false;
  const { mod, cx } = await bootSteer("mission", missionState(), {
    routes: (m, p) => (p.startsWith("/api/system") ? (fail ? { status: 503, body: { error: "busy" } } : { body: payload }) : null),
  });
  mod.setMissionView("live", cx);
  await cx.flush();
  let tree = mod.render(cx);
  assert.match(texts(byId(tree, "sys-band-memory")), /Mem\s+Stalled/);
  assert.equal(byId(tree, "sys-band-host-age"), null, "a fresh reading shows no age");
  // A held poll: the next load never starts (one is still in flight), so only the clock can age the reading.
  mod.system.loading = true;
  assert.equal(mod.loadSystem(cx, { refresh: false }), false, "the held poll is skipped");
  clock += 60e3;
  assert.equal(mod.hostAgeTick(cx), false, "still fresh at 60s: no re-render");
  clock += 61e3;
  assert.equal(mod.hostAgeTick(cx), true, "past 120s the poller's clock re-renders without any request finishing");
  tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-band-host-age")), "2m old");
  for (const id of ["memory", "disk-root", "swap"]) assert.match(texts(byId(tree, `sys-band-${id}`)), /—/, id);
  assert.doesNotMatch(texts(byId(tree, "sys-band-host")), /Stalled|69%|97%/, "no old numbers on show");
  assert.equal(byId(tree, "sys-band-memory-meter"), null, "no bars while stale");
  click(tree, "sys-band-host", cx);
  tree = mod.render(cx);
  assert.doesNotMatch(texts(byId(tree, "sys-vitals")), /21\.4|97%|Cold/, "expanded Host tiles blank too");
  assert.equal(mod.hostAgeTick(cx), false, "same age: no churn");
  clock += 120e3;
  assert.equal(mod.hostAgeTick(cx), true, "the age keeps counting");
  assert.equal(texts(byId(mod.render(cx), "sys-band-host-age")), "4m old");
  // A failed load blanks at once; the next answer restores the rows.
  mod.system.loading = false;
  payload.collected_at = new Date(clock).toISOString();
  fail = true;
  mod.loadSystem(cx, { refresh: false });
  await cx.flush();
  assert.equal(mod.system.failed, true);
  assert.equal(texts(byId(mod.render(cx), "sys-band-host-age")), "0s old");
  fail = false;
  mod.loadSystem(cx, { refresh: false });
  await cx.flush();
  tree = mod.render(cx);
  assert.equal(byId(tree, "sys-band-host-age"), null);
  assert.match(texts(byId(tree, "sys-band-memory")), /Mem\s+Stalled/);
  await mod.close(cx);
});

test("HS622. The poller's timer ages the host reading on every tick, even when it does not poll", () => {
  let every = null;
  const aged = [];
  const view = { closed: false, showSetup: true, config: null, pollMs: 8000, hostAgeTick: (cx) => aged.push(cx) };
  const p = new poller.SteerPoller(view);
  const cx = { timer: { every: (ms, fn) => { every = { ms, fn }; } } };
  p.start(cx);
  assert.equal(every.ms, 8000);
  every.fn(cx);
  every.fn(cx);
  assert.equal(aged.length, 2, "the age check runs even when tick() polls nothing (setup screen, hidden, held)");
});

// ---- Incident Watch on Fleet › Agents: the team badge and its alert row (same model as the phone) ------

test("S2-35. A team with an Incident Watch alert shows a badge on its face and one alert row that opens it", async () => {
  h.reset();
  setStage("triage");
  const payload = systemPayload();
  payload.pulse[0].incident = { p0: 0, p1: 1, breaker_tripped: false, first_steer_code: "AL5" };
  const { mod, cx } = await bootSteer("mission", missionState(), { routes: (m, p) => (p.startsWith("/api/system") ? { body: payload } : null) });
  const opened = [];
  mod.openCardFromSystem = (code, _cx, owner) => opened.push([code, owner]);
  mod.setMissionView("system", cx);
  await cx.flush();
  let tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-team-incident-product")), "1 watch alert");
  assert.equal(byId(tree, "sys-team-incident-ops"), null, "a calm team has no badge");
  assert.equal(byId(tree, "sys-team-incident-product").handlers.click, undefined, "the badge is not its own action");
  assert.equal(byId(tree, "sys-team-incident-row-product"), null, "the row lives in the open card");
  click(tree, "sys-team-head-product", cx);
  tree = mod.render(cx);
  const row = byId(tree, "sys-team-incident-row-product");
  assert.equal(texts(row), "1 watch alert AL5");
  const cards = byId(tree, "sys-team-cards-product");
  assert.equal(cards.items[0], row, "the alert leads the team's cards");
  click(tree, "sys-team-incident-row-product", cx);
  assert.deepEqual(opened, [["AL5", "product"]], "the team's own card, never the code alone");
  assert.equal(mod.missionView, "agents");

  // A team with no cards waiting still gets its alert row, in a cards section of its own.
  payload.pulse[1].incident = { p0: 0, p1: 1, breaker_tripped: false };
  mod.system.data = payload;
  click(mod.render(cx), "sys-team-head-ops", cx);
  tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-team-incident-row-ops")), "1 watch alert Needs you ›");
  assert.equal(byId(tree, "sys-team-cards-ops").items.length, 1, "the alert row alone");
  delete payload.pulse[1].incident;

  // Two alerts (or no stored card): Machine, with that team's alert open in Needs you.
  payload.pulse[0].incident = { p0: 1, p1: 1, breaker_tripped: false, first_steer_code: "AL5" };
  mod.system.data = payload;
  tree = mod.render(cx);
  assert.equal(texts(byId(tree, "sys-team-incident-product")), "1 urgent · 1 watch alerts");
  assert.equal(texts(byId(tree, "sys-team-incident-row-product")), "1 urgent · 1 watch alerts Needs you ›");
  click(tree, "sys-team-incident-row-product", cx);
  await cx.flush();
  assert.equal(mod.missionView, "machine");
  assert.equal(opened.length, 1);
  const needs = core.needsYouModel(payload).rows.find((r) => r.incident?.business === "product");
  assert.ok(mod.system.openTiles.has(needs.key), "that team's alert is open in Needs you");
  await mod.close(cx);
});
