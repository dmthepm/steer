// Dither chrome contract for the Herdr Steer mods (the PWA's hairline + matte surface + ink
// inversion + square-mark grammar):
// 1. Hairlines: one container per card (the r10 card; the Alert breakdown callout is the only
//    container allowed inside, never deeper). Controls carry their own 1px hairline: secondary =
//    matte surface + hairline, quiet = transparent + hairline, r8; A/B/C options are hairline rows
//    with a 24px square keycap; kind tags are r6 outlined. A control never holds another boxed
//    control (square marks <= 24px aside). Unblocks / cue / Reply / Snooze stay hairline-top rows.
// 2. Dither ink: Decision chrome is neutral ink (never ansi6 teal or the brand accent), primary =
//    ink button, violet only on the recommended option's keycap + REC text, active chip = ink
//    inversion, selection = foreground hairline, 6px square Bayer meter in violet unless warn / crit,
//    severity text on the AA ink step (never the bar hue).
// 3. `bare: true` drawer: no duplicate Steer title / open count / Dump; refresh + gear in one bar
//    that fits the panel's 280px minimum.
// 4. Type hygiene: zero raw .text_size(<number>) anywhere in mods/, steer-tabs on typeScale() via a
//    byte-identical type_scale.js mirror, SVG icons instead of the ☰ / + text glyphs.
// 5. Contrast: across the 5 shipped theme JSONs, every badge / chip / keycap text clears 4.5:1 on
//    its own fill, and body ink clears 4.5:1 on the card.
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
  ansi6: "#14b8a6", ansi9: "#fca5a5", ansi10: "#86efac", ansi11: "#fbbf24", ansi12: "#60a5fa", ansi13: "#a78bfa",
};

const h = {
  reset() {
    this.windowState = { visible: true, platform: "linux", width: 1280, height: 800 };
    this.files = new Map();
    this.sharedStore = Object.create(null);
    this.layoutTree = structuredClone(LAYOUT);
    this.propsValue = {};
    this.fontSize = 14;
    this.dark = true;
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
export const settings = () => ({ dark: h.dark !== false, zoom: 1, font_size: h.fontSize });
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
const { tint } = ui;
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

/** Square marks (keycaps, status dots) are glyphs, not boxes. */
const isMark = (n) => typeof n?.props?.size === "number" && n.props.size <= 24;
/** A hairlined control: r <= 8 (buttons, option rows, tags, inputs) or a 999px chip / pill. */
const isControl = (n) => n?.props?.border_1 === true && !isMark(n)
  && typeof n.props.rounded === "number" && (n.props.rounded <= 8 || n.props.rounded >= 999);
/** A container: any other all-sides box (cards r10, callouts r12, group lists). */
const isContainer = (n) => n?.props?.border_1 === true && !isMark(n) && !isControl(n);

/** Containers in a subtree, and the deepest stack of containers nested inside the root container. */
function containerStats(root) {
  let count = 0;
  let depth = 0;
  const visit = (n, d) => {
    if (!n || typeof n !== "object") return;
    const boxed = isContainer(n);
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

/** Hairlined controls nested inside another hairlined control or a mark (square marks inside are fine). */
function nestedControls(root) {
  const out = [];
  const visit = (n, inside) => {
    if (!n || typeof n !== "object") return;
    if (inside && (isControl(n) || isContainer(n))) out.push(`${inside} > ${n.nodeId || n.tag}`);
    const next = isControl(n) ? (n.nodeId || n.tag) : inside;
    for (const c of n.items || []) visit(c, next);
  };
  visit(root, null);
  return out;
}

/** WCAG contrast of two #RRGGBB colors; an #RRGGBBAA fg / bg is composited over `base` first. */
function hexRgb(hex, base = "#000000") {
  const s = String(hex);
  const rgb = [1, 3, 5].map((i) => parseInt(s.slice(i, i + 2), 16));
  if (s.length !== 9) return rgb;
  const a = parseInt(s.slice(7, 9), 16) / 255;
  const b = hexRgb(base);
  return rgb.map((c, i) => c * a + b[i] * (1 - a));
}
function lum(rgb) {
  const lin = rgb.map((c) => { const v = c / 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
}
function contrast(fg, bg, base = "#000000") {
  const bgRgb = hexRgb(bg, base);
  const toHex = (rgb) => `#${rgb.map((c) => Math.round(c).toString(16).padStart(2, "0")).join("")}`;
  const [a, b] = [lum(hexRgb(fg, toHex(bgRgb))), lum(bgRgb)];
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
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

test("DC-1. Hairline grammar: one container per card, hairlined r8 controls, square keycaps, outlined tags", async () => {
  h.reset();
  const { mod, cx } = await bootDrawer();
  let tree = mod.render(cx);
  for (const code of ["D10", "D11", "A20", "AL30", "N40"]) {
    const card = byId(tree, `steer-card-${code}`);
    assert.ok(card, `card ${code} rendered`);
    assert.equal(card.props.border_1, true, `${code} keeps one crisp outer hairline`);
    assert.equal(card.props.rounded, 10, `${code} uses the 10px card radius`);
    const { count, depth } = containerStats(card);
    assert.ok(depth <= 1, `${code} nests containers ${depth} deep (want <= 1)`);
    assert.equal(count, code === "AL30" ? 2 : 1, `${code}: ${count} containers (the card${code === "AL30" ? " + its breakdown callout" : ""})`);
    assert.deepEqual(nestedControls(card), [], `${code}: no boxed control inside another control`);
    // Dither .card padding 15 / 16 / 14 and a 16.5px bold subject.
    const body = byId(card, `steer-card-body-${code}`);
    assert.deepEqual([body.props.pt, body.props.px, body.props.pb], [15, 16, 14], `${code} card padding`);
    const subject = findAll(body, (n) => n.props?.text_size === ui.typeScale().subject);
    assert.equal(subject.length, 1, `${code}: one subject at typeScale().subject`);
    assert.equal(subject[0].props.font_bold, true);
  }
  assert.equal(ui.typeScale().subject, 16.5, "16.5px subject at a 14px terminal");

  // Feed header: a Decision is owner + age only (no DECISION pill, no card code).
  for (const code of ["D10", "D11"]) {
    const txt = texts(byId(tree, `steer-card-${code}`));
    assert.doesNotMatch(txt, /DECISION/, `${code}: no DECISION pill on the feed card`);
    assert.doesNotMatch(txt, new RegExp(`\\b${code}\\b`), `${code}: no raw card code on the feed card`);
  }
  // ACTION = r6 outlined tag; URGENT = severity badge (6px dot, opaque fill) + neutral ALERT pill.
  const tag = findAll(byId(tree, "steer-card-A20"), (n) => n.items?.some((c) => c?.items?.includes?.("ACTION")))[0];
  assert.equal(tag.props.rounded, 6, "ACTION is an r6 tag");
  assert.equal(tag.props.border_1, true, "ACTION tag is outlined");
  const sc = ui.semanticColors(THEME);
  const urgentTxt = findAll(byId(tree, "steer-card-AL30"), (n) => n.items?.includes?.("URGENT"))[0];
  assert.equal(urgentTxt.props.text_color, sc.urgentInk, "URGENT reads the AA ink step, not the bar hue");
  assert.notEqual(sc.urgentInk, sc.alertUrgent);
  // The breakdown is a neutral callout (matte surface, hairline, r12, muted head), never a red box.
  const bd = byId(tree, "card-breakdown-AL30");
  assert.equal(bd.props.bg, THEME.raised);
  assert.equal(bd.props.rounded, 12);
  assert.equal(bd.props.border_color, THEME.input);
  assert.match(texts(bd.items[0]), /^(PLAIN-ENGLISH BREAKDOWN|STATUS)$/);
  assert.equal(bd.items[0].props.text_color, THEME.muted);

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

  // Buttons: r8, h34. Filled (primary ink / action cobalt) carry no hairline; secondary = matte
  // surface + hairline; quiet = transparent + hairline, muted. Save for later is neutral, not cobalt.
  const btn = (id) => {
    const b = byId(tree, id);
    assert.ok(b, `${id} rendered`);
    assert.equal(b.props.rounded, 8, `${id} uses the 8px control radius`);
    assert.equal(b.props.h, 34, `${id} is a 34px card-level control`);
    return b;
  };
  for (const id of ["card-done-A20", "card-yes-D11"]) assert.equal(btn(id).props.border_1, undefined, `${id} is a filled button`);
  assert.equal(btn("card-done-A20").props.bg, sc.action);
  assert.equal(btn("card-yes-D11").props.bg, THEME.foreground);
  for (const id of ["card-park-A20", "card-shell-A20", "card-reply-A20", "card-reply-D11", "card-steer-D10"]) {
    const b = btn(id);
    assert.equal(b.props.border_1, true, `${id}: hairline`);
    assert.equal(b.props.border_color, THEME.border, `${id}: neutral hairline`);
    assert.equal(b.props.bg, THEME.raised, `${id}: matte surface`);
  }
  assert.match(texts(byId(tree, "card-park-A20")), /Save for later/);
  assert.equal(findAll(byId(tree, "card-park-A20"), (n) => n.props?.text_color === sc.action).length, 0, "Save for later is neutral");
  for (const id of ["card-no-D11", "card-snooze-D11", "card-snooze-D10"]) {
    const b = btn(id);
    assert.equal(b.props.border_1, true, `${id}: quiet hairline`);
    assert.equal(b.props.bg, undefined, `${id}: quiet = transparent`);
    assert.ok(findAll(b, (n) => n.props?.text_color === THEME.muted).length > 0, `${id}: muted label`);
  }

  // A/B/C options: hairline rows (r8, min-h 44) with a 24px square keycap; the label is regular weight.
  for (const idx of [0, 1, 2]) {
    const row = byId(tree, `card-opt-D10-${idx}`);
    assert.equal(row.props.border_1, true, "option rows are hairlined");
    assert.equal(row.props.rounded, 8);
    assert.equal(row.props.min_h, 44);
    const key = byId(row, `card-opt-key-D10-${idx}`);
    assert.equal(key.props.size, 24, "24px keycap");
    assert.equal(key.props.rounded, undefined, "Dither keycap is square");
    assert.equal(key.props.border_1, true);
  }
  const label = findAll(byId(tree, "card-opt-D10-1"), (n) => n.items?.includes?.("Wait"))[0];
  assert.equal(label.props.font_semibold, undefined, "option label is regular weight");

  // Opening Reply keeps the budget: the composer is a hairline-top row; quick-steer chips are hairlined.
  mod.openReply("A20", cx);
  tree = mod.render(cx);
  const replyBox = byId(tree, "reply-box-A20");
  assert.equal(replyBox.props.border_t, 1);
  assert.equal(replyBox.props.border_1, undefined);
  const withReply = containerStats(byId(tree, "steer-card-A20"));
  assert.ok(withReply.count === 1 && withReply.depth === 0, `reply open: ${withReply.count} containers, depth ${withReply.depth}`);
  mod.closeReply(cx);
  mod.openReply("D10", cx);
  tree = mod.render(cx);
  const qs = findAll(byId(tree, "reply-box-D10"), (n) => /^quick-steer-D10-/.test(n.nodeId || ""));
  assert.ok(qs.length > 0, "quick-steer chips on a Decision reply");
  for (const c of qs) {
    assert.equal(c.props.border_1, true, `${c.nodeId}: hairline`);
    assert.equal(c.props.border_color, THEME.border);
  }
  mod.closeReply(cx);

  // Snooze strip is a hairline-top row too.
  mod.toggleSnooze("D11", cx);
  tree = mod.render(cx);
  const strip = byId(tree, "snooze-strip-D11");
  assert.ok(strip);
  assert.equal(strip.props.border_t, 1);
  const withSnooze = containerStats(byId(tree, "steer-card-D11"));
  assert.ok(withSnooze.count === 1 && withSnooze.depth === 0);

  // Pills: default tint-only 999px; `shape: "tag"` is the r6 outlined kind tag.
  const p = ui.pill(THEME, "FYI", { fg: THEME.muted });
  assert.equal(p.props.border_1, undefined);
  assert.equal(p.props.rounded, 999);
  const t6 = ui.pill(THEME, "ACTION", { fg: THEME.ansi12, shape: "tag" });
  assert.equal(t6.props.rounded, 6);
  assert.equal(t6.props.border_1, true);

  // The System owner chip is outlined (1px accent-line), never a grey tint smudge.
  const ws = [{ id: "ops", label: "Ops", kind: "system" }];
  const sys = ui.ownerBadge(THEME, "ops", ws);
  assert.equal(sys.props.border_1, true);
  assert.equal(sys.props.border_color, sc.accentLine);
  assert.equal(sys.props.bg, undefined);
  assert.ok(sys.items.some((n) => n.tag === "svg" && /terminal\.svg$/.test(n.props.path)), ">_ mark");

  // Undo: an inverted floating overlay pill (absolute bottom/left/right 12px, max_w 440, r16)
  // painted as the last child of a relative root so it never causes layout shift.
  mod.undoEntry = { kind: "decision", code: "D11", decisionId: "x", label: "Approved", review: true };
  const undo = mod.renderUndoBar(THEME);
  assert.equal(undo.props.absolute, true, "floats out of flex flow (zero layout shift)");
  assert.equal(undo.props.bottom, 12, "floats 12px above the bottom edge");
  assert.equal(undo.props.left, 12, "floats 12px in from the left edge");
  assert.equal(undo.props.right, 12, "floats 12px in from the right edge");
  assert.equal(undo.props.justify_center, true, "centers the floating pill");
  const pillBar = byId(undo, "steer-undo-bar");
  assert.equal(pillBar.props.max_w, 440, "matches PWA floating toast max width");
  assert.equal(pillBar.props.rounded, 16);
  assert.equal(pillBar.props.bg, THEME.foreground);
  assert.equal(pillBar.props.border_b, undefined, "no strip hairline");
  const drawerTree = mod.render(cx);
  assert.equal(drawerTree.props.relative, true, "drawer root anchors absolute toast");
  assert.equal(drawerTree.items.at(-1).nodeId, "steer-undo-wrap", "drawer paints undo overlay last");
  mod.drawerTab = "activity";
  assert.equal(mod.render(cx).items.at(-1).nodeId, "steer-undo-wrap", "drawer activity paints undo overlay last");
  mod.drawerTab = "deck";
  const missionMod = await bootDrawer({ role: "mission" });
  missionMod.mod.undoEntry = mod.undoEntry;
  const missionTree = missionMod.mod.render(missionMod.cx);
  assert.equal(missionTree.props.relative, true, "mission root anchors absolute toast");
  assert.equal(missionTree.items.at(-1).nodeId, "steer-undo-wrap", "mission paints undo overlay last");
  await missionMod.mod.close(missionMod.cx);
  const dumpMod = await bootDrawer({ role: "dump" });
  dumpMod.mod.undoEntry = mod.undoEntry;
  const dumpTree = dumpMod.mod.render(dumpMod.cx);
  assert.equal(dumpTree.props.relative, true, "dump root anchors absolute toast");
  assert.equal(dumpTree.items.at(-1).nodeId, "steer-undo-wrap", "dump paints undo overlay last");
  await dumpMod.mod.close(dumpMod.cx);
  for (const id of ["steer-undo-btn", "steer-refine-btn"]) {
    const b = byId(undo, id);
    assert.equal(b.props.bg, undefined, `${id}: text button on the pill`);
    assert.equal(b.props.border_1, undefined);
    const lbl = findAll(b, (n) => typeof n.props?.text_size === "number")[0];
    assert.equal(lbl.props.text_color, THEME.canvas, `${id}: canvas ink`);
    assert.equal(lbl.props.font_bold, true, `${id}: bold`);
  }
  mod.undoEntry = null;
  await mod.close(cx);
});

test("DC-2. Dither ink: neutral Decision chrome, ink primary, violet rec key + REC only, ink-inverted chips, square Bayer meters", async () => {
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
  assert.equal(sc.alertWatch, THEME.ansi3, "the watch bar is the normal yellow slot");
  // Ink steps: severity text reads the bright ANSI slot, never the bar hue.
  assert.equal(sc.urgentInk, THEME.ansi9);
  assert.equal(sc.resolvedInk, THEME.ansi10);
  assert.equal(sc.watchInk, THEME.ansi11);
  assert.equal(sc.actionInk, ui.mixHex(THEME.ansi12, THEME.foreground, 0.3));
  assert.equal(sc.body, ui.mixHex(THEME.foreground, THEME.background, 0.16), "body ink step between ink and muted");
  assert.equal(ui.mixHex("#EDEDEA", "#131315", 0.16), "#CACAC8", "Dither dark body = #CACAC8");
  for (const [k, a] of [["accentLine", "57"], ["accentTint", "14"], ["accentWash", "0A"]]) assert.equal(sc[k], `${THEME.foreground}${a}`, `${k} is ink alpha, never violet`);
  assert.match(sc.badgeBg(THEME.blocked), /^#[0-9A-F]{6}$/, "badge fills are opaque");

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
  // Violet lives on D10's recommended keycap + REC text only; nowhere on D11 or the other rows.
  assert.equal(colorsIn(byId(tree, "steer-card-D11")).has(THEME.ansi13), false);
  const recRow = byId(tree, "card-opt-D10-0");
  const plainRow = byId(tree, "card-opt-D10-1");
  assert.equal(colorsIn(plainRow).has(THEME.ansi13), false, "other options stay neutral");
  const violet = findAll(recRow, (n) => [n.props?.bg, n.props?.text_color, n.props?.border_color].some((c) => typeof c === "string" && c.slice(0, 7).toLowerCase() === THEME.ansi13));
  assert.deepEqual(violet.map((n) => n.nodeId).sort(), ["card-opt-key-D10-0", "card-opt-rec-D10-0"], "violet = rec keycap + REC only");
  assert.equal(recRow.props.bg, sc.accentWash, "rec row = neutral accent wash, not a violet wash");
  assert.equal(recRow.props.border_color, sc.accentLine);
  assert.equal(plainRow.props.bg, THEME.raised);
  assert.equal(plainRow.props.border_color, THEME.border);
  assert.deepEqual(texts(byId(recRow, "card-opt-rec-D10-0")), "REC", "REC is bare text, no pill");
  assert.equal(byId(recRow, "card-opt-rec-D10-0").props.bg, undefined);
  // Yes = ink button.
  assert.equal(byId(tree, "card-yes-D11").props.bg, THEME.foreground);
  // Accent and teal never leak anywhere into the drawer deck.
  const deck = colorsIn(byId(tree, "steer-scroll"));
  assert.equal(deck.has(THEME.accent), false, "drawer deck never paints the brand accent");
  assert.equal(deck.has(THEME.ansi6), false, "drawer deck never paints ansi6 teal");

  // Selected card = 1px foreground hairline.
  assert.equal(byId(tree, "steer-card-D10").props.border_color, THEME.foreground);
  assert.equal(byId(tree, "steer-card-D11").props.border_color, THEME.border);
  // Rails follow the corner: the shell paints the rail hue and the r9 body sits 3px in.
  const a20 = byId(tree, "steer-card-A20");
  assert.equal(a20.props.bg, sc.action);
  assert.equal(a20.props.pl, 3);
  assert.equal(byId(a20, "steer-card-body-A20").props.rounded, 9);
  assert.equal(byId(a20, "steer-card-body-A20").props.bg, THEME.background);
  assert.equal(byId(tree, "steer-card-D11").props.pl, undefined, "no rail on a calm Decision");

  // Chips: inactive = hairline + muted, no fill; active = ink inversion; System = >_ on accent-line.
  const off = ui.chip(THEME, { id: "c-off", label: "Ops · 2" });
  assert.equal(off.props.border_1, true);
  assert.equal(off.props.border_color, THEME.border);
  assert.equal(off.props.bg, undefined);
  assert.equal(off.items.at(-1).props.text_color, THEME.muted);
  const on = ui.chip(THEME, { id: "c-on", label: "All · 5", active: true, count: 5 });
  assert.equal(on.props.bg, THEME.foreground, "active chip = ink fill");
  assert.equal(on.props.border_color, THEME.foreground);
  assert.equal(findAll(on, (n) => n.items?.includes?.("All · 5"))[0].props.text_color, THEME.canvas, "active chip text = canvas");
  assert.ok(findAll(on, (n) => n.props?.h === 18 && n.props?.rounded === 999).length === 1, "18px count bubble");
  const sysChip = ui.chip(THEME, { id: "c-sys", label: "Ops", isSystem: true });
  assert.equal(sysChip.props.border_color, sc.accentLine);
  assert.ok(sysChip.items.some((n) => n.tag === "svg" && /terminal\.svg$/.test(n.props.path)));
  for (const id of ["steer-filter-all", "steer-filter-product"]) {
    const c = byId(tree, id);
    if (!c) continue;
    assert.equal(c.props.border_1, true, `${id}: hairline chip`);
    if (mod.activeOwner === id.replace("steer-filter-", "")) assert.equal(c.props.bg, THEME.foreground);
  }

  // Meters: 6px square track, no gaps; the filled run is a 12% tint under Bayer tiles that step
  // sparse -> dense toward the value; violet unless warn / crit; 2x10 ink pace tick.
  const cells = (m) => m.items.filter((n) => n.props.flex_1);
  const ok = system.renderMeter(THEME, sc, "m-ok", 50, "", null, 20);
  assert.equal(ok.props.gap, 0, "one continuous bar");
  assert.ok(cells(ok).every((n) => n.props.rounded === undefined && n.props.h === 6), "6px square cells");
  const filled = cells(ok).filter((n) => n.items.length);
  const empty = cells(ok).filter((n) => !n.items.length);
  assert.equal(filled.length, 10);
  assert.ok(empty.every((n) => n.props.bg === THEME.raised), "track = matte surface");
  assert.ok(filled.every((n) => n.props.bg === `${sc.rec}1F`), "filled = 12% violet tint");
  const steps = filled.map((n) => Number(/^mods\/steer\/textures\/dither-d(\d)\.svg$/.exec(n.items[0].props.path)[1]));
  assert.equal(steps[0], 0, "sparse at the start");
  assert.equal(steps.at(-1), 4, "dense at the value");
  assert.ok(steps.every((k, i) => i === 0 || k >= steps[i - 1]), `density never steps back (${steps})`);
  assert.ok(filled.every((n) => n.items[0].props.text_color === sc.rec && n.items[0].props.w === ui.DITHER_TILE_W && n.items[0].props.h === 6), "1:1 violet tile");
  assert.ok(filled.every((n) => n.props.overflow_hidden === true), "tiles clip to their cell");
  assert.ok(cells(system.renderMeter(THEME, sc, "m-w", 50, "warn")).some((n) => n.items[0]?.props.text_color === sc.alertWatch));
  assert.ok(cells(system.renderMeter(THEME, sc, "m-c", 50, "crit")).some((n) => n.items[0]?.props.text_color === sc.alertUrgent));
  const paced = system.renderMeter(THEME, sc, "m-p", 40, "", 20, 60);
  assert.ok(paced.items.some((n) => n.props.w === 2 && n.props.h === 10 && n.props.bg === THEME.foreground), "2x10 pace tick");
  const host = system.renderMeter(THEME, sc, "m-h", 50, "", null, 10, { h: 3 });
  assert.ok(cells(host).every((n) => n.props.h === 3 && !n.items.length), "3px host vitals are solid");
  for (let k = 0; k < ui.DITHER_STEPS; k += 1) {
    const src = fs.readFileSync(path.join(MOD_DIR, "textures", `dither-d${k}.svg`), "utf8");
    assert.match(src, /^<svg\b[^>]*width="96" height="6" viewBox="0 0 96 6"[^>]*shape-rendering="crispEdges"/, `dither-d${k}.svg is a 96x6 crisp tile`);
    assert.ok(src.includes('fill="currentColor"'));
  }
  // Square marks: status dots and keycaps carry no rounding.
  assert.equal(ui.squareDot(sc.rec).props.rounded, undefined);
  assert.equal(ui.squareDot(sc.rec).props.size, 6);
  assert.equal(ui.squareDot(THEME.muted, { hollow: true }).props.border_1, true);
  await mod.close(cx);
});

test("DC-3. One nav row: the standalone dock header is one job row; the bare drawer has zero chrome", async () => {
  h.reset();
  const full = await bootDrawer({ role: "drawer" });
  let tree = full.mod.render(full.cx);
  const header = byId(tree, "steer-dock-header");
  assert.ok(header, "standalone dock: one job row");
  assert.ok(byId(header, "steer-dump-btn"), "standalone dock keeps its Dump");
  assert.ok(byId(header, "steer-you-btn"), "standalone dock: You where the gear was");
  assert.equal(byId(header, "steer-settings-btn"), null, "no gear");
  assert.equal(/\bSteer\b/.test(texts(header)), false, "no title row (the dock tab already says Steer)");
  assert.equal(byId(tree, "steer-drawer-tabs"), null, "no second mini-tab row");
  for (const job of ["deck", "agents", "machine"]) assert.ok(byId(header, `steer-dock-job-${job}`), `${job} job`);
  for (const gone of ["activity", "live", "playbooks"]) assert.equal(byId(header, `steer-dock-job-${gone}`), null, `no ${gone} job`);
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
  // A job click switches the dock's view; You opens Later, its Settings chip opens Setup, You again leaves.
  byId(tree, "steer-dock-job-machine").handlers.click({}, full.cx);
  tree = full.mod.render(full.cx);
  assert.equal(full.mod.drawerTab, "machine");
  assert.equal(full.mod.system.segment, "machine");
  assert.equal(byId(tree, "steer-dock-job-machine").props.bg, THEME.background, "Machine filled");
  assert.equal(byId(tree, "sys-seg-bar"), null, "no bottom tab bar");
  byId(tree, "steer-you-btn").handlers.click({}, full.cx);
  assert.deepEqual([full.mod.drawerTab, full.mod.showSetup], ["you", false]);
  tree = full.mod.render(full.cx);
  assert.ok(byId(tree, "activity-pane-later"), "You opens on Later");
  byId(tree, "activity-seg-settings").handlers.click({}, full.cx);
  assert.equal(full.mod.showSetup, true, "You › Settings is the setup view");
  tree = full.mod.render(full.cx);
  assert.equal(byId(tree, "steer-you-btn").props.bg, THEME.background, "You filled while Settings shows");
  byId(tree, "steer-you-btn").handlers.click({}, full.cx);
  assert.deepEqual([full.mod.drawerTab, full.mod.showSetup], ["deck", false], "You again returns to the Deck");
  await full.mod.close(full.cx);

  const bare = await bootDrawer({ role: "drawer", bare: true });
  assert.equal(bare.mod.bare, true);
  tree = bare.mod.render(bare.cx);
  for (const id of ["steer-dock-header", "steer-drawer-bar", "steer-drawer-tabs", "steer-dump-btn", "steer-you-btn", "steer-refresh-btn", "sys-seg-bar"]) {
    assert.equal(byId(tree, id), null, `bare drawer: no #${id} (the top bar owns navigation)`);
  }
  assert.equal(/\bopen\b/.test(texts(tree)), false, "no duplicate N open count");
  // It shows whichever job the bar picked: an older Playbooks nav lands on Machine, still chrome-less.
  bare.mod.setMissionView("playbooks", bare.cx);
  tree = bare.mod.render(bare.cx);
  assert.equal(bare.mod.currentJob(), "machine");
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

test("DC-5. Contrast across the 5 shipped theme JSONs: badge, chip, keycap and body ink clear AA", () => {
  const THEMES_DIR = path.join(STEER_ROOT, "themes");
  const files = fs.readdirSync(THEMES_DIR).filter((f) => f.endsWith(".json")).sort();
  assert.deepEqual(files, ["dither-dark.json", "dither-light.json", "kyoto.json", "paper-dark.json", "paper-light.json"]);
  try {
    for (const f of files) {
      const data = JSON.parse(fs.readFileSync(path.join(THEMES_DIR, f), "utf8"));
      const t = { ...data.colors };
      data.ansi.forEach((c, i) => { t[`ansi${i}`] = c; });
      h.dark = lum(hexRgb(t.background)) < 0.25;
      const sc = ui.semanticColors(t);
      const card = t.background;
      const aa = (fg, bg, what) => {
        const r = contrast(fg, bg, card);
        assert.ok(r >= 4.5, `${f}: ${what} ${fg} on ${bg} = ${r.toFixed(2)}:1 (want >= 4.5)`);
      };
      aa(sc.urgentInk, sc.badgeBg(sc.alertUrgent), "URGENT badge");
      aa(sc.watchInk, sc.badgeBg(sc.alertWatch), "WATCH badge");
      aa(sc.resolvedInk, sc.badgeBg(sc.alertResolved), "RESOLVED badge");
      aa(sc.actionInk, tint(sc.action, "21"), "ACTION tag");
      for (const [k, ink] of [["urgentInk", sc.urgentInk], ["watchInk", sc.watchInk], ["resolvedInk", sc.resolvedInk], ["actionInk", sc.actionInk]]) aa(ink, card, `${k} on the card`);
      aa(sc.body, card, "body ink");
      aa(t.muted, card, "muted ink");
      aa(t.canvas, t.foreground, "active chip (canvas on ink)");
      aa(t.canvas, sc.rec, "rec keycap");
      aa(sc.rec, sc.accentWash, "REC text on the rec row");
      aa(t.foreground, t.raised, "secondary button / option label");
      aa(t.muted, sc.accentTint, "ALERT pill");
      aa(t.canvas, sc.action, "Action Done");
      // Live > Teams: the status mark is a non-text glyph (3:1 on the card and on the row's hover fill);
      // the words beside it (status label, vendor, age) read in the AA ink steps checked above.
      for (const [what, hue] of [["waiting / stalled mark", sc.watchInk], ["down mark", sc.urgentInk], ["working mark", sc.rec], ["quiet mark", t.muted]]) {
        for (const bg of [card, t.hover || t.raised]) {
          const r = contrast(hue, bg, card);
          assert.ok(r >= 3, `${f}: ${what} ${hue} on ${bg} = ${r.toFixed(2)}:1 (want >= 3)`);
        }
      }
      aa(t.muted, t.hover || t.raised, "muted ink on a hovered team row");
      aa(sc.watchInk, t.hover || t.raised, "stalled role label on a hovered row");
      aa(sc.urgentInk, t.hover || t.raised, "down role label on a hovered row");
      // Hover steps further from the card than the matte surface (dither-light used to invert it).
      assert.ok(contrast(t.hover, card) > contrast(t.raised, card), `${f}: hover is a step beyond raised`);
      assert.ok(contrast(sc.body, card) < contrast(t.foreground, card) && contrast(sc.body, card) > contrast(t.muted, card), `${f}: body sits between ink and muted`);
    }
  } finally {
    h.dark = true;
  }
});
