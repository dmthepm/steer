// Dither chrome contract for the Herdr Steer mods:
// 1. Hairline discipline: <= 2 bordered boxes per Action / Decision card, nesting depth <= 1,
//    tint-only pills, Unblocks + steps cue as hairline-top rows, borderless buttons.
// 2. Dither ink: Decision chrome is neutral ink (never ansi6 teal or the brand accent), primary =
//    ink button, one violet mark for the recommended option, selection = foreground hairline,
//    square meter segments in violet unless a level is actually warn / crit.
// 3. `bare: true` drawer: no duplicate Steer title / open count / Dump; refresh + gear in one bar
//    that fits the panel's 280px minimum.
// 4. Type hygiene: zero raw .text_size(<number>) anywhere in mods/, steer-tabs on typeScale() via a
//    byte-identical type_scale.js mirror, SVG icons instead of the ☰ / + text glyphs.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STEER_ROOT = path.resolve(__dirname, "..");
const MODS_DIR = path.join(STEER_ROOT, "mods");
const MOD_DIR = path.join(MODS_DIR, "steer");
const TABS_DIR = path.join(MODS_DIR, "steer-tabs");
const LAYOUT = JSON.parse(fs.readFileSync(path.join(STEER_ROOT, "layouts", "steer.json"), "utf8"));

// Accent, teal (ansi6), cobalt (ansi12) and violet (ansi13) are all distinct so any leak is visible.
const THEME = {
  background: "#1c1e24", canvas: "#14161a", chrome: "#181a20", surface: "#20232b", popover: "#23262f",
  raised: "#282c36", hover: "#303542", selected: "#343a49", border: "#383e4d", input: "#4b5263",
  foreground: "#e6eaf2", muted: "#9aa3b2", dim: "#6c7484", accent: "#d97706", accent_foreground: "#ffffff",
  solid: "#d97706", solid_foreground: "#ffffff", working: "#3b82f6", blocked: "#ef4444", done: "#22c55e",
  idle: "#64748b", ansi1: "#ef4444", ansi2: "#22c55e", ansi3: "#f59e0b", ansi4: "#2563eb", ansi5: "#c084fc",
  ansi6: "#14b8a6", ansi11: "#fbbf24", ansi12: "#60a5fa", ansi13: "#a78bfa",
};

const h = {
  reset() {
    this.windowState = { visible: true, platform: "linux", width: 1280, height: 800 };
    this.files = new Map();
    this.sharedStore = Object.create(null);
    this.layoutTree = structuredClone(LAYOUT);
    this.propsValue = {};
    this.fontSize = 14;
    this.layoutOpts = {};
    this.ls = new Map();
  },
};
h.reset();
globalThis.__DITHER__ = h;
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
  node.on_mouse_down = (_b, fn) => { node.handlers.mouse_down = fn; return proxy; };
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
export const ScrollHandle = { new() { return { scroll_to_item() {} }; } };
export const InputState = { new(o = {}) { let v = String(o.value ?? ""); return { value: () => v, set_value(n) { v = String(n ?? ""); }, focus() {}, blur() {}, release() {} }; } };
export const TextareaState = InputState;
export const Input = { new(state) { return __makeEl("Input", { state }); } };
export const Textarea = { new(state) { return __makeEl("Textarea", { state }); } };
`;

const MOCK_HERDR = `
const h = globalThis.__DITHER__;
export const theme = () => (${JSON.stringify(THEME)});
export const settings = () => ({ dark: true, zoom: 1, font_size: h.fontSize });
export const window = () => h.windowState;
export const checking = () => false;
export const home = () => "/tmp/steer-dither-home";
export const appHome = () => "/tmp/steer-dither-app";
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
export const notify = () => {};
export const run = () => {};
export const openOverlay = () => "ov-1";
export const closeOverlay = () => {};
export const nextCommand = () => new Promise(() => {});
export const readTextFile = async (p) => { if (!h.files.has(p)) throw new Error("ENOENT"); return h.files.get(p); };
export const writeTextFile = async (p, text) => { h.files.set(p, text); };
export const exec = async () => ({ code: 0, stdout: "", stderr: "" });
export const knownAgents = async () => [];
`;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "gpui-kit" || specifier === "gpui-base" || specifier === "herdr") {
      return { url: `mock-dither:///${specifier}`, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url === "mock-dither:///gpui-kit") return { format: "module", source: MOCK_KIT, shortCircuit: true };
    if (url === "mock-dither:///gpui-base") return { format: "module", source: MOCK_BASE, shortCircuit: true };
    if (url === "mock-dither:///herdr") return { format: "module", source: MOCK_HERDR, shortCircuit: true };
    return nextLoad(url, context);
  },
});

const SteerMod = (await import(path.join(MOD_DIR, "main.js"))).default;
const ui = await import(path.join(MOD_DIR, "ui.js"));
const auth = await import(path.join(MOD_DIR, "auth.js"));
const system = await import(path.join(MOD_DIR, "system.js"));
const SteerTabs = (await import(path.join(TABS_DIR, "main.js"))).default;

function makeCx() {
  const cx = {
    notify() {},
    stop_propagation() {},
    focus_handle() { return { focus() {}, blur() {} }; },
    spawn(fn) { Promise.resolve().then(() => fn(cx)).catch(() => {}); },
    timer: { every: () => {}, after: () => {} },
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

function walk(node, fn) {
  if (!node || typeof node !== "object") return;
  fn(node);
  for (const c of node.items || []) walk(c, fn);
}

function texts(node, out = []) {
  if (typeof node === "string" || typeof node === "number") { out.push(String(node)); return out.join(" "); }
  if (!node || typeof node !== "object") return out.join(" ");
  for (const c of node.items || []) texts(c, out);
  return out.join(" ");
}

function findAll(node, pred, out = []) {
  if (!node || typeof node !== "object") return out;
  if (pred(node)) out.push(node);
  for (const c of node.items || []) findAll(c, pred, out);
  return out;
}

/** Intrinsic width (px) of a mock node at a 0.58em glyph estimate (independent of the mods' 0.6em budget). */
function est(n, inherited = 14) {
  if (typeof n === "string" || typeof n === "number") return String(n).length * inherited * 0.58;
  if (!n || typeof n !== "object") return 0;
  const p = n.props || {};
  if (p.flex_1 === true && !(n.items || []).length) return 0;
  const size = typeof p.text_size === "number" ? p.text_size : inherited;
  if (typeof p.w === "number") return p.w;
  if (typeof p.size === "number") return p.size;
  const pad = (typeof p.px === "number" ? p.px * 2 : typeof p.p === "number" ? p.p * 2 : 0) + (p.pl || 0) + (p.pr || 0);
  const border = p.border_1 ? 2 : 0;
  const kids = n.items || [];
  const gap = typeof p.gap === "number" ? p.gap : 0;
  const inner = n.tag === "v_flex"
    ? Math.max(0, ...kids.map((c) => est(c, size)))
    : kids.reduce((acc, c) => acc + est(c, size), 0) + gap * Math.max(0, kids.length - 1);
  return inner + pad + border;
}

/** Boxed (all-sides) borders in a subtree, and the deepest stack of boxes nested inside the root box. */
function borderStats(root) {
  let count = 0;
  let depth = 0;
  const visit = (n, d) => {
    if (!n || typeof n !== "object") return;
    const boxed = n.props?.border_1 === true;
    const here = boxed ? d + 1 : d;
    if (boxed) {
      count += 1;
      depth = Math.max(depth, here - 1);
    }
    for (const c of n.items || []) visit(c, here);
  };
  visit(root, 0);
  return { count, depth };
}

const isoAgo = (ms) => new Date(Date.now() - ms).toISOString();
const BASE = "http://127.0.0.1:8765";

const STATE = {
  config: { workspaces: [{ id: "product", label: "Product" }, { id: "ops", label: "Ops" }] },
  items: [
    {
      code: "D10", kind: "question", owner: "product", subject: "Ship v0.5?", created_at: isoAgo(10000),
      options: [{ key: "A", label: "Ship", recommended: true }, { key: "B", label: "Wait" }, { key: "C", label: "Split" }],
    },
    { code: "D11", kind: "question", owner: "product", subject: "Rename tab?", body: "Short check", created_at: isoAgo(9500) },
    {
      code: "A20", kind: "action", owner: "ops", subject: "Rotate key", body: "Rotate then redeploy", created_at: isoAgo(9000),
      action_meta: { hint: "~4m", unblocks: "Deploy pipeline and webhook verification", steps: ["Open", "Paste", "Verify"] },
    },
    { code: "AL30", kind: "question", owner: "ops", subject: "500 spike", created_at: isoAgo(8000), alert_meta: { severity: "urgent", events: 10 } },
    { code: "N40", kind: "notice", owner: "product", subject: "Weekly wrap", created_at: isoAgo(7000) },
  ],
};

function findNode(n, id) {
  if (!n || typeof n !== "object") return null;
  if (n.id === id) return n;
  for (const c of n.children || []) {
    const f = findNode(c, id);
    if (f) return f;
  }
  return null;
}

async function bootDrawer(p = { role: "drawer" }) {
  // The drawer is shown in the Terminals stage's panel (it never polls while hidden).
  findNode(h.layoutTree, "panel").hidden = false;
  findNode(h.layoutTree, "panel-body").active = "steer-drawer";
  h.files.set(auth.configFilePath(), JSON.stringify({ url: BASE, demo: true, poll_ms: 8000 }));
  globalThis.fetch = async (url) => {
    const route = String(url).slice(BASE.length);
    const json = route === "/api/state" ? STATE
      : route === "/api/config" ? { workspaces: STATE.config.workspaces }
        : route.startsWith("/api/system") ? { level: "ok", tiles: [] }
          : { ok: true };
    return { ok: true, status: 200, headers: new Headers(), json: async () => json };
  };
  const cx = makeCx();
  const mod = new SteerMod();
  mod.init(p, cx);
  await cx.flush();
  return { mod, cx };
}

test("DC-1. Action & Decision cards: <= 2 bordered boxes, nesting depth <= 1, hairline-top rows, borderless buttons", async () => {
  h.reset();
  const { mod, cx } = await bootDrawer();
  let tree = mod.render(cx);
  for (const code of ["D10", "D11", "A20", "AL30", "N40"]) {
    const card = byId(tree, `steer-card-${code}`);
    assert.ok(card, `card ${code} rendered`);
    assert.equal(card.props.border_1, true, `${code} keeps one crisp outer hairline`);
    assert.equal(card.props.rounded, 10, `${code} uses the 10px card radius`);
    const { count, depth } = borderStats(card);
    assert.ok(count <= 2, `${code} has ${count} bordered boxes (want <= 2)`);
    assert.ok(depth <= 1, `${code} nests bordered boxes ${depth} deep (want <= 1)`);
  }
  // The A/B/C Decision and the Action card carry no inner boxed border at all at rest.
  assert.equal(borderStats(byId(tree, "steer-card-D10")).count, 1);
  assert.equal(borderStats(byId(tree, "steer-card-A20")).count, 1);

  // Unblocks + steps cue are hairline-top rows inside the card, never boxes within the box.
  for (const id of ["card-unblocks-A20", "card-cue-A20"]) {
    const row = byId(tree, id);
    assert.ok(row, `${id} rendered`);
    assert.equal(row.props.border_t, 1, `${id} is a hairline-top row`);
    assert.equal(row.props.border_1, undefined, `${id} is not boxed`);
    assert.equal(row.props.bg, undefined, `${id} has no tinted box fill`);
  }
  assert.match(texts(byId(tree, "card-unblocks-A20")), /Unblocks:.*Deploy pipeline/);
  assert.match(texts(byId(tree, "card-cue-A20")), /3 steps/);

  // Buttons (primary, action, secondary, subtle) draw no 1px box.
  for (const id of ["card-done-A20", "card-park-A20", "card-shell-A20", "card-reply-A20", "card-yes-D11", "card-no-D11", "card-snooze-D11"]) {
    const btn = byId(tree, id);
    assert.ok(btn, `${id} rendered`);
    assert.equal(btn.props.border_1, undefined, `${id} is borderless`);
    assert.equal(btn.props.rounded, 6, `${id} uses the 6px control radius`);
  }

  // Opening Reply keeps the budget: the composer is a hairline-top row; only the Input is boxed.
  mod.openReply("A20", cx);
  tree = mod.render(cx);
  const replyBox = byId(tree, "reply-box-A20");
  assert.equal(replyBox.props.border_t, 1);
  assert.equal(replyBox.props.border_1, undefined);
  const withReply = borderStats(byId(tree, "steer-card-A20"));
  assert.ok(withReply.count <= 2 && withReply.depth <= 1, `reply open: ${withReply.count} boxes, depth ${withReply.depth}`);
  mod.closeReply(cx);

  // Snooze strip is a hairline-top row too.
  mod.toggleSnooze("D11", cx);
  tree = mod.render(cx);
  const strip = byId(tree, "snooze-strip-D11");
  assert.ok(strip);
  assert.equal(strip.props.border_t, 1);
  const withSnooze = borderStats(byId(tree, "steer-card-D11"));
  assert.ok(withSnooze.count <= 2 && withSnooze.depth <= 1);

  // Pills are tint-only, pill radius.
  const p = ui.pill(THEME, "ACTION", { fg: THEME.ansi12 });
  assert.equal(p.props.border_1, undefined);
  assert.equal(p.props.rounded, 999);
  await mod.close(cx);
});

test("DC-2. Dither ink: neutral Decision chrome, ink primary, one violet rec mark, foreground selection, square meters", async () => {
  h.reset();
  const sc = ui.semanticColors(THEME);
  assert.equal(sc.decision, THEME.foreground, "Decision = neutral ink");
  assert.notEqual(sc.decision, THEME.ansi6, "never ansi6 teal");
  assert.equal(sc.primaryBg, THEME.foreground, "primary = ink button, not the brand accent");
  assert.equal(sc.primaryFg, THEME.background);
  assert.equal(sc.selection, THEME.foreground);
  assert.equal(sc.rec, THEME.ansi13, "one violet for data / rec (bright magenta slot in dark themes)");
  assert.equal(sc.action, THEME.ansi12, "cobalt stays Action-only");
  assert.equal(sc.alertUrgent, THEME.blocked);

  const { mod, cx } = await bootDrawer();
  const tree = mod.render(cx);
  const colorsIn = (node) => {
    const out = new Set();
    walk(node, (n) => {
      for (const k of ["bg", "text_color", "border_color"]) if (typeof n.props?.[k] === "string") out.add(n.props[k].slice(0, 7).toLowerCase());
    });
    return out;
  };
  for (const code of ["D10", "D11"]) {
    const used = colorsIn(byId(tree, `steer-card-${code}`));
    assert.equal(used.has(THEME.ansi6), false, `${code}: no ansi6 teal`);
    assert.equal(used.has(THEME.accent), false, `${code}: no brand accent`);
    assert.equal(used.has(THEME.ansi12), false, `${code}: no Action cobalt`);
  }
  // Violet appears only on the recommended option of D10 (key chip + Rec pill), nowhere on D11.
  assert.equal(colorsIn(byId(tree, "steer-card-D11")).has(THEME.ansi13), false);
  const recRow = byId(tree, "card-opt-D10-0");
  const plainRow = byId(tree, "card-opt-D10-1");
  assert.ok(colorsIn(recRow).has(THEME.ansi13), "recommended row carries the violet mark");
  assert.equal(colorsIn(plainRow).has(THEME.ansi13), false, "other options stay neutral");
  assert.equal(recRow.props.border_1, undefined, "option rows are tint-only");
  // Yes = ink button.
  const yes = byId(tree, "card-yes-D11");
  assert.equal(yes.props.bg, THEME.foreground);
  // Accent and teal never leak anywhere into the drawer deck.
  const deck = colorsIn(byId(tree, "steer-scroll"));
  assert.equal(deck.has(THEME.accent), false, "drawer deck never paints the brand accent");
  assert.equal(deck.has(THEME.ansi6), false, "drawer deck never paints ansi6 teal");

  // Selected card = 1px foreground hairline.
  assert.equal(byId(tree, "steer-card-D10").props.border_color, THEME.foreground);
  assert.equal(byId(tree, "steer-card-D11").props.border_color, THEME.border);

  // Meters: square violet segments when ok, amber / red only for warn / crit.
  const segs = (m) => m.items.filter((n) => n.props.flex_1);
  const ok = system.renderMeter(THEME, sc, "m-ok", 50, "");
  assert.ok(segs(ok).every((n) => n.props.rounded === undefined), "square segments");
  assert.deepEqual([...new Set(segs(ok).map((n) => n.props.bg))].sort(), [THEME.raised, sc.rec].sort());
  assert.ok(segs(system.renderMeter(THEME, sc, "m-w", 50, "warn")).some((n) => n.props.bg === sc.alertWatch));
  assert.ok(segs(system.renderMeter(THEME, sc, "m-c", 50, "crit")).some((n) => n.props.bg === sc.alertUrgent));
  await mod.close(cx);
});

test("DC-3. One nav row: the standalone dock header is one job row; the bare drawer has zero chrome", async () => {
  h.reset();
  const full = await bootDrawer({ role: "drawer" });
  let tree = full.mod.render(full.cx);
  const header = byId(tree, "steer-dock-header");
  assert.ok(header, "standalone dock: one job row");
  assert.ok(byId(header, "steer-dump-btn"), "standalone dock keeps its Dump");
  assert.ok(byId(header, "steer-settings-btn"), "standalone dock keeps its gear");
  assert.equal(/\bSteer\b/.test(texts(header)), false, "no title row (the dock tab already says Steer)");
  assert.equal(byId(tree, "steer-drawer-tabs"), null, "no second mini-tab row");
  for (const job of ["deck", "activity", "live", "playbooks"]) assert.ok(byId(header, `steer-dock-job-${job}`), `${job} job`);
  assert.equal(byId(header, "steer-dock-job-terminals"), null, "no Terminals outside the Steer layout");
  assert.equal(texts(tree).match(/\bDeck\b/g).length, 1, "Deck appears once");
  // Width budget at the default 14px terminal font (0.58em per glyph estimate): fits the 360px dock.
  for (const w of [280, 320, 360, 420]) {
    for (const n of findAll(tree, (x) => typeof x.handlers?.size === "function")) n.handlers.size({ width: w, height: 800 }, full.cx);
    tree = full.mod.render(full.cx);
    const jobs = byId(tree, "steer-dock-jobs");
    const row = byId(tree, "steer-dock-header");
    const need = row.props.px * 2 + est(jobs) + row.props.gap * 3 + 32 * 2;
    if (w >= 360) assert.ok(need <= w, `dock row needs ~${Math.round(need)}px at ${w}px`);
    if (need > w) assert.equal(jobs.props.overflow_x_scroll, true, `${w}px: a row that cannot fit scrolls, never overlaps`);
  }
  // A job click switches the dock's view; the gear opens Setup and closes it again.
  byId(tree, "steer-dock-job-live").handlers.click({}, full.cx);
  tree = full.mod.render(full.cx);
  assert.equal(full.mod.drawerTab, "system");
  assert.equal(full.mod.system.segment, "live");
  assert.equal(byId(tree, "steer-dock-job-live").props.bg, THEME.background, "Live filled");
  assert.equal(byId(tree, "sys-seg-bar"), null, "no bottom Live | Playbooks bar");
  byId(tree, "steer-settings-btn").handlers.click({}, full.cx);
  assert.equal(full.mod.showSetup, true);
  tree = full.mod.render(full.cx);
  byId(tree, "steer-settings-btn").handlers.click({}, full.cx);
  assert.equal(full.mod.showSetup, false, "gear closes Setup again");
  await full.mod.close(full.cx);

  const bare = await bootDrawer({ role: "drawer", bare: true });
  assert.equal(bare.mod.bare, true);
  tree = bare.mod.render(bare.cx);
  for (const id of ["steer-dock-header", "steer-drawer-bar", "steer-drawer-tabs", "steer-dump-btn", "steer-settings-btn", "steer-refresh-btn", "sys-seg-bar"]) {
    assert.equal(byId(tree, id), null, `bare drawer: no #${id} (the top bar owns navigation)`);
  }
  assert.equal(/\bopen\b/.test(texts(tree)), false, "no duplicate N open count");
  // It shows whichever job the bar picked: a nav to Playbooks swaps the content, still chrome-less.
  bare.mod.setMissionView("playbooks", bare.cx);
  tree = bare.mod.render(bare.cx);
  assert.equal(bare.mod.currentJob(), "playbooks");
  assert.equal(byId(tree, "sys-seg-bar"), null);
  await bare.mod.close(bare.cx);
});

test("DC-4. Zero raw .text_size(<number>) across mods/, mirrored type_scale.js, SVG icons in steer-tabs", () => {
  const jsFiles = [];
  for (const dir of [MOD_DIR, TABS_DIR]) {
    for (const f of fs.readdirSync(dir)) if (f.endsWith(".js")) jsFiles.push(path.join(dir, f));
  }
  for (const full of jsFiles) {
    const src = fs.readFileSync(full, "utf8");
    assert.equal(/\.text_size\(\s*[0-9]/.test(src), false, `${path.relative(MODS_DIR, full)} must use typeScale(), not raw .text_size(number)`);
  }
  assert.equal(
    fs.readFileSync(path.join(MOD_DIR, "type_scale.js"), "utf8"),
    fs.readFileSync(path.join(TABS_DIR, "type_scale.js"), "utf8"),
    "type_scale.js is byte-identical in both mods",
  );
  const tabsSrc = fs.readFileSync(path.join(TABS_DIR, "main.js"), "utf8");
  assert.match(tabsSrc, /from "\.\/type_scale\.js"/);
  assert.equal(/child\("☰"\)|child\("\+"\)|"\+ Dump"/.test(tabsSrc), false, "no ☰ / + text glyphs");
  for (const name of ["sidebar", "plus"]) {
    const svgSrc = fs.readFileSync(path.join(TABS_DIR, "icons", `${name}.svg`), "utf8");
    assert.match(svgSrc, /^<svg\b[^>]*viewBox="0 0 16 16"[^>]*>.*<\/svg>\s*$/s);
    assert.ok(svgSrc.includes('stroke="currentColor"'));
  }

  // Live steer-tabs render follows the terminal font through typeScale().
  h.reset();
  const cx = makeCx();
  const bar = new SteerTabs();
  bar.init({ role: "tabs" }, cx);
  const sizesAt = (font) => {
    h.fontSize = font;
    const sizes = new Set();
    walk(bar.render(cx), (n) => { if (typeof n.props?.text_size === "number") sizes.add(n.props.text_size); });
    return sizes;
  };
  assert.ok(sizesAt(14).has(12), "top bar labels use typeScale().sub at 14px");
  assert.ok(sizesAt(18).has(16), "top bar labels follow an 18px terminal font");
  h.fontSize = 14;
  const tree = bar.render(cx);
  const newBtn = byId(tree, "steer-tab-new");
  assert.ok(newBtn.items.some((n) => n.tag === "svg" && /steer-tabs\/icons\/plus\.svg$/.test(n.props.path)), "+ menu uses an SVG icon");
  const dump = byId(tree, "steer-dump-btn");
  assert.equal(dump.props.border_1, undefined, "Dump is borderless");
  assert.match(texts(dump), /Dump/);
});
