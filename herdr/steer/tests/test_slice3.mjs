// Slice 3 suite: authenticated /media/ cache coordinator + inline gallery (media.js), native
// Lightbox (lightbox.js), attachment picker / drop / chips / payload parity (attachments.js),
// Space shortcut, purge triggers (401, sign-out, origin switch), and the runtime rules:
// pure render(), zero stored cx, zero tokens in argv / shared() / overlay props, badge guard.
import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STEER_ROOT = path.resolve(__dirname, "..");
const MOD_DIR = path.join(STEER_ROOT, "mods", "steer");
const REPO = path.resolve(STEER_ROOT, "..", "..");

const THEME = {
  background: "#1c1e24", canvas: "#14161a", chrome: "#181a20", surface: "#20232b", popover: "#23262f",
  raised: "#282c36", hover: "#303542", selected: "#343a49", border: "#383e4d", input: "#4b5263",
  foreground: "#e6eaf2", muted: "#9aa3b2", dim: "#6c7484", accent: "#d97706", accent_foreground: "#ffffff",
  solid: "#d97706", solid_foreground: "#ffffff", working: "#3b82f6", blocked: "#ef4444", done: "#22c55e",
  idle: "#64748b", ansi1: "#ef4444", ansi2: "#22c55e", ansi3: "#f59e0b", ansi4: "#2563eb", ansi5: "#c084fc",
  ansi6: "#06b6d4", ansi11: "#fbbf24", ansi12: "#60a5fa",
};
const APP_HOME = "/tmp/mock-home/.config/herdr-app";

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
    this.execCalls = [];
    this.execImpl = null;
    this.pickResult = null;
    this.pickCalls = [];
    this.focusedState = null;
    this.ls = new Map();
    this.lsWrites = [];
    this.propsValue = {};
    this.inRender = false;
    this.renderSideEffects = [];
    this.pendingCommands = [];
    this.cmdWaiters = [];
  },
  /** Herdr delivers a `<mod>.<command>` to every shown copy of the mod. */
  broadcast(cmd) {
    const waiters = this.cmdWaiters;
    this.cmdWaiters = [];
    for (const resolve of waiters) resolve(cmd);
  },
};
h.reset();
globalThis.__S3__ = h;
globalThis.localStorage = {
  getItem: (k) => (h.ls.has(k) ? h.ls.get(k) : null),
  setItem: (k, v) => { if (h.inRender) h.renderSideEffects.push(["localStorage", k]); h.lsWrites.push([k, String(v)]); h.ls.set(k, String(v)); },
  removeItem: (k) => { if (h.inRender) h.renderSideEffects.push(["localStorage", k]); h.ls.delete(k); },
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
  node.on_drop = (fn) => { node.handlers.drop = fn; return proxy; };
  node.on_mouse_down = (_b, fn) => { node.handlers.mouse_down = fn; return proxy; };
  node.hover = () => proxy;
  node.child = (c) => { if (c !== null && c !== undefined && c !== false) node.items.push(c); return proxy; };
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
export const ScrollHandle = { new() { return { scroll_to_item(i) { this.to = i; }, offset() { return { x: 0, y: 0 }; } }; } };
export const InputState = { new(o = {}) { let v = String(o.value ?? ""); return { value: () => v, set_value(n) { if (globalThis.__S3__.inRender) globalThis.__S3__.renderSideEffects.push(["set_value"]); v = String(n ?? ""); }, focus() {}, blur() {}, release() { this.released = true; } }; } };
export const Input = { new(state) { return __makeEl("Input", { state }); } };
export const TextView = { markdown(id, text) { return __makeEl("md", { text }).id(id); } };
`;

const MOCK_HERDR = `
const h = globalThis.__S3__;
export function checking() { return h.checking; }
export function theme() { return ${JSON.stringify(THEME)}; }
export function settings() { return { dark: true, zoom: 1 }; }
export function window() { return h.windowState; }
export function home() { return "/tmp/mock-home"; }
export function appHome() { return "${APP_HOME}"; }
export function agents() { return []; }
export function terminals() { return []; }
export function spaces() { return []; }
export function focused() { return h.focusedState; }
export function layout() { return null; }
export function layoutOptions() { return {}; }
export function props() { return h.propsValue; }
export function shared(k) { return h.sharedStore[k]; }
export function setShared(k, v) { if (h.inRender) h.renderSideEffects.push(["setShared", k]); h.sharedSets.push([k, structuredClone(v)]); h.sharedStore[k] = structuredClone(v); }
export function setAgentOrder() {}
export async function knownAgents() { return []; }
export function run(cmd, args) { h.runCalls.push({ cmd, args }); }
export function openOverlay(o) { if (h.inRender) h.renderSideEffects.push(["openOverlay"]); h.overlayCalls.push(["open", structuredClone(o)]); return "ov-" + h.overlayCalls.length; }
export function closeOverlay(id) { h.overlayCalls.push(["close", id]); }
export function notify(o) { h.notifyCalls.push(o); }
export function setBadge(v) { h.badgeCalls.push(v); }
export function nextCommand() { return h.pendingCommands.length ? Promise.resolve(h.pendingCommands.shift()) : new Promise((r) => h.cmdWaiters.push(r)); }
export async function pickFiles(o) { h.pickCalls.push(o); return h.pickResult; }
export async function readTextFile(p) { if (!h.files.has(p)) throw new Error("ENOENT " + p); return h.files.get(p); }
export async function writeTextFile(p, text, expected) {
  if (arguments.length !== 3) throw new TypeError("writeTextFile needs 3 args");
  const exists = h.files.has(p);
  if (expected === null ? exists : (!exists || h.files.get(p) !== expected)) throw new Error("CAS mismatch " + p);
  h.files.set(p, String(text));
}
export async function exec(cmd, args = [], opts = {}) {
  if (h.inRender) h.renderSideEffects.push(["exec", cmd]);
  h.execCalls.push({ cmd, args: [...args], opts });
  return h.execImpl ? h.execImpl(cmd, args, opts) : { code: 1, stdout: "", stderr: "" };
}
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

const auth = await import(path.join(MOD_DIR, "auth.js"));
const media = await import(path.join(MOD_DIR, "media.js"));
const lightbox = await import(path.join(MOD_DIR, "lightbox.js"));
const atts = await import(path.join(MOD_DIR, "attachments.js"));
const triage = await import(path.join(MOD_DIR, "triage.js"));
const bus = await import(path.join(MOD_DIR, "steer_bus.js"));
const { default: SteerMod } = await import(path.join(MOD_DIR, "main.js"));

// ---- helpers -------------------------------------------------------------------------------

function createCx() {
  const timers = [];
  const after = [];
  const cx = {
    focus_handle() { return { focused: false, focus() { this.focused = true; } }; },
    notify() {},
    stop_propagation() {},
    write_to_clipboard() {},
    spawn(fn) { return Promise.resolve().then(() => fn(cx)); },
    timer: { every(ms, fn) { timers.push({ ms, fn }); }, after(ms, fn) { after.push({ ms, fn }); } },
    async flush() { for (let i = 0; i < 25; i++) await new Promise((r) => setImmediate(r)); },
    get timers() { return timers; },
    get after() { return after; },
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
function allNodes(tree, pred) {
  const out = [];
  walk(tree, (n) => { if (pred(n)) out.push(n); });
  return out;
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
function render(mod, cx) {
  h.inRender = true;
  try {
    return mod.render(cx);
  } finally {
    h.inRender = false;
  }
}
const sha = (s) => crypto.createHash("sha256").update(s).digest("hex");

const PNG_B64 = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3]).toString("base64");
const BASE = "http://127.0.0.1:8765";
const DEMO_HASH = sha("http://127.0.0.1:8765").slice(0, 24);

/** exec router: PY_MEDIA fetch / purge, PY_READ_ATTACHMENT, keyring tools. */
function installExec({ mediaResult = null, deferMedia = false } = {}) {
  const pending = [];
  h.execImpl = (cmd, args) => {
    if (cmd === "python3" && args[1] === media.PY_MEDIA) {
      const mode = args[2];
      if (mode === "fetch") {
        const [, , , home, , , hash, item, idx] = args;
        const out = mediaResult
          ? mediaResult(item, idx)
          : { code: 0, stdout: JSON.stringify({ ok: true, path: `data/steer/media/${hash}/${item}-${idx}.png`, bytes: 10 }) };
        assert.equal(home, APP_HOME);
        if (deferMedia) return new Promise((resolve) => pending.push(() => resolve(out)));
        return out;
      }
      return { code: 0, stdout: JSON.stringify({ ok: true, removed: 1 }) };
    }
    if (cmd === "python3" && args[1] === atts.PY_READ_ATTACHMENT) {
      const p = args[2];
      const name = path.basename(p);
      if (name.startsWith("bad")) return { code: 3, stdout: JSON.stringify({ ok: false, error: "symlink" }) };
      const ext = name.split(".").pop();
      const mime = { png: "image/png", md: "text/markdown", txt: "text/plain" }[ext];
      return { code: 0, stdout: JSON.stringify({ ok: true, name, mime, size: 11, data_b64: PNG_B64 }) };
    }
    return { code: 0, stdout: "", stderr: "" };
  };
  return { release() { while (pending.length) pending.shift()(); } };
}
const mediaExecs = (mode = "fetch") => h.execCalls.filter((c) => c.cmd === "python3" && c.args[1] === media.PY_MEDIA && c.args[2] === mode);

function mediaItem(code = "D7", id = 41, extra = {}) {
  return {
    code, id, kind: "question", owner: "product", subject: "Ship the chart?", revision_count: 1, status: "open",
    created_at: new Date().toISOString(),
    media_count: 4,
    has_media: true,
    media_items: [
      { url: `/media/${id}/0`, type: "image" },
      { url: `/media/${id}/1`, type: "image", svg: true },
      { url: `/media/${id}/2`, type: "diagram" },
      { url: `/media/${id}/3`, type: "video" },
    ],
    ...extra,
  };
}

function stateWith(items) {
  return { config: { workspaces: [{ id: "product", label: "Product" }] }, items, parked_actions: [], waiting: [], snoozed: [] };
}

async function bootSteer(role, { items = [mediaItem()], routes = null, config = null } = {}) {
  h.files.set(auth.configFilePath(), JSON.stringify(config || { url: BASE, demo: true, poll_ms: 8000 }));
  const calls = [];
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || "GET";
    const p = String(url).replace(/^https?:\/\/[^/]+/, "");
    calls.push({ method, path: p, body: opts.body ? JSON.parse(opts.body) : null, headers: opts.headers });
    let out = routes ? routes(method, p) : null;
    if (!out) {
      if (p === "/api/state") out = { body: stateWith(items) };
      else if (p === "/api/config") out = { body: { workspaces: [{ id: "product", label: "Product" }] } };
      else if (p.startsWith("/api/item/")) out = { body: items.find((i) => i.code === p.slice(10)) || { code: p.slice(10), status: "answered", owner: "product" } };
      else out = { body: { ok: true, decision_id: "dec-1", undo_codes: ["DU1"], undo_token: "tok-undo" } };
    }
    const status = out.status || 200;
    return { ok: status < 400, status, async json() { return out.body; } };
  };
  const cx = createCx();
  const mod = new SteerMod();
  mod.init({ role }, cx);
  await cx.flush();
  return { mod, cx, calls };
}

// ---- media.js ------------------------------------------------------------------------------

test("S3-1. Origin binding matches the Python helper (sha256 canonical origin) and paths stay in data/steer/media", () => {
  const o = media.mediaOrigin({ url: "https://Steer.Example.ts.net/" });
  assert.equal(o.canonical, "https://steer.example.ts.net:443");
  assert.equal(o.hash, sha("https://steer.example.ts.net:443").slice(0, 24));
  assert.ok(o.acct.endsWith("_" + sha("https://steer.example.ts.net:443").slice(0, 16)));
  assert.equal(media.mediaOrigin({ url: "http://evil.example" }), null, "cleartext remote refused");
  assert.equal(media.mediaCacheDir(o.hash), `data/steer/media/${o.hash}`);
  assert.equal(media.mediaCacheDir("../x"), null);
  for (const bad of ["../data/steer/media/x.png", `/etc/data/steer/media/${o.hash}/1-0.png`, `data/steer/media/${o.hash}/../1-0.png`,
    `data/steer/media/${o.hash}/1-0.html`, `data/steer/tokens/${o.hash}/1-0.png`, `data/steer/media/${o.hash}/a-0.png`, ""]) {
    assert.equal(media.isSafeMediaPath(bad), false, bad);
  }
  assert.equal(media.isSafeMediaPath(`data/steer/media/${o.hash}/12-0.webp`), true);
  // The Python helper validates the same things on its own (never trusts the JS side).
  for (const needle of ["ProxyHandler({})", "NoRedirect()", "8 * 1024 * 1024", "O_NOFOLLOW", "O_DIRECTORY", "os.replace", "fsync", "MAX_FILES = 64"]) {
    assert.ok(media.PY_MEDIA.includes(needle), needle);
  }
});

test("S3-2. mediaEntries validates media_items (bounded, prototype-safe, strict /media/<id>/<idx>)", () => {
  const hostile = JSON.parse(`{"code":"D1","media_items":[{"url":"/media/5/0"},{"url":"/media/5/../../x"},{"url":"https://evil/x.png"},
    {"url":"/media/5/1","type":"__proto__"},{"url":"/media/5/2","type":"diagram"},{"__proto__":{"url":"/media/9/9"}},null,"x"]}`);
  const list = media.mediaEntries(hostile);
  assert.deepEqual(list.map((e) => [e.itemId, e.idx, e.type]), [["5", 0, "image"], ["5", 1, "image"], ["5", 2, "diagram"]]);
  assert.deepEqual(media.mediaEntries({ media_items: Array.from({ length: 50 }, (_, i) => ({ url: `/media/1/${i}` })) }).length, 32);
  assert.equal(media.mediaBrowserUrl({ url: BASE }, list[2]), `${BASE}/media/5/2`);
  assert.equal(media.mediaBrowserUrl({ url: "ftp://x" }, list[2]), "");
});

test("S3-3. Downloads start from openDetail (never render), dedupe in flight, skip diagrams/videos; argv carries no token", async () => {
  h.reset();
  const ex = installExec({ deferMedia: true });
  const TOKEN = "s3cr3t-bearer-token-XYZ";
  const tokFile = `${APP_HOME}/data/steer/tokens/x.token`;
  const { mod, cx } = await bootSteer("drawer", { config: { url: "https://steer.example.ts.net", poll_ms: 8000, token_file: tokFile, token_origin: "https://steer.example.ts.net:443" } });
  mod.token = TOKEN;
  mod.showSetup = false;
  mod.items = [mediaItem()];
  h.execCalls = [];
  // Rendering the deck (and later Detail) never fetches.
  render(mod, cx);
  assert.equal(mediaExecs().length, 0);
  mod.openDetail("D7", cx);
  mod.openDetail("D7", cx);
  await cx.flush();
  mod.media.ensureItem(mod, mod.detailItem, cx);
  const fetches = mediaExecs();
  assert.equal(fetches.length, 2, "two images fetched once each; diagram + video skipped");
  assert.deepEqual(fetches.map((f) => f.args.slice(7, 9)), [["41", "0"], ["41", "1"]]);
  for (const f of fetches) {
    assert.equal(f.args.join(" ").includes(TOKEN), false, "token never in argv");
    assert.equal(f.args[11], "0", "not demo");
    assert.equal(f.args[12], tokFile, "origin-matched token_file path only");
    assert.equal(f.opts.timeout, media.MEDIA_FETCH_TIMEOUT_MS);
  }
  const loading = render(mod, cx);
  assert.match(texts(loading), /Loading…/);
  ex.release();
  await cx.flush();
  const tree = render(mod, cx);
  const imgs = allNodes(tree, (n) => n.tag === "image");
  assert.deepEqual(imgs.map((n) => n.props.path), [
    `data/steer/media/${sha("https://steer.example.ts.net:443").slice(0, 24)}/41-0.png`,
    `data/steer/media/${sha("https://steer.example.ts.net:443").slice(0, 24)}/41-1.png`,
  ]);
  assert.match(texts(tree), /1 \/ 4/);
  assert.match(texts(tree), /2 \/ 4/);
  assert.match(texts(tree), /Attachments · 4/);
  assert.ok(byId(tree, "media-card-D7-2"), "diagram card");
  assert.ok(byId(tree, "media-card-D7-3"), "video card");
  assert.match(texts(byId(tree, "media-card-D7-2")), /DIAGRAM/);
  assert.match(texts(byId(tree, "media-card-D7-3")), /VIDEO/);
  assert.match(texts(tree), /Open in browser ↗/);
  // Same rev: no refetch.
  mod.media.ensureItem(mod, mod.detailItem, cx);
  assert.equal(mediaExecs().length, 2);
  assert.deepEqual(h.renderSideEffects, [], "render() stayed pure");
  // Open in browser: validated https URL via the OS opener (argv, no shell).
  h.execCalls = [];
  click(tree, "media-open-D7-2", cx);
  assert.deepEqual(h.execCalls.map((c) => [c.cmd, c.args]), [["xdg-open", ["https://steer.example.ts.net/media/41/2"]]]);
  for (const [, v] of h.sharedSets) assert.equal(JSON.stringify(v).includes(TOKEN), false);
});

test("S3-4. Unsupported images (bad type / unsafe SVG) become attachment cards; network errors retry", async () => {
  h.reset();
  let fail = true;
  installExec({ mediaResult: (item, idx) => (idx === "1"
    ? { code: 46, stdout: JSON.stringify({ ok: false, error: "unsafe_svg" }) }
    : fail ? { code: 40, stdout: JSON.stringify({ ok: false, error: "network" }) } : { code: 0, stdout: JSON.stringify({ ok: true, path: `data/steer/media/${DEMO_HASH}/${item}-${idx}.png` }) }) });
  const { mod, cx } = await bootSteer("drawer");
  mod.openDetail("D7", cx);
  await cx.flush();
  let tree = render(mod, cx);
  assert.ok(byId(tree, "media-card-D7-1"), "unsafe SVG shown as a card, never rendered");
  assert.match(texts(byId(tree, "media-card-D7-1")), /SVG/);
  assert.match(texts(tree), /Unavailable/);
  fail = false;
  mod.openDetail("D7", cx);
  await cx.flush();
  tree = render(mod, cx);
  assert.equal(allNodes(tree, (n) => n.tag === "image").length, 1);
  assert.equal(mediaExecs().filter((c) => c.args[8] === "1").length, 1, "unsupported is not refetched");
});

test("S3-5. Purge triggers: /media/ 401, /api/* 401, Sign out, and server origin switch", async () => {
  h.reset();
  installExec({ mediaResult: () => ({ code: 41, stdout: JSON.stringify({ ok: false, error: "auth" }) }) });
  let { mod, cx } = await bootSteer("drawer");
  mod.openDetail("D7", cx);
  await cx.flush();
  assert.equal(mod.showSetup, true, "media 401 asks to reconnect");
  assert.match(mod.setupError, /Cached media for this server was cleared/);

  // /api/state 401 -> purge-origin for this origin.
  h.reset();
  installExec();
  ({ mod, cx } = await bootSteer("drawer", { routes: (m, p) => (p === "/api/state" ? { status: 401, body: { error: "unauthorized" } } : null) }));
  mod.refresh(cx);
  await cx.flush();
  const purges = mediaExecs("purge-origin");
  assert.ok(purges.length >= 1);
  assert.deepEqual(purges[0].args.slice(3), [APP_HOME, DEMO_HASH]);

  // Sign out: keyring clear + token file delete + purge, token dropped from memory.
  h.reset();
  installExec();
  ({ mod, cx } = await bootSteer("drawer", { config: { url: "https://steer.example.ts.net", poll_ms: 8000 } }));
  mod.token = "tok-signout-123456";
  mod.handleSignOut(cx);
  await cx.flush();
  assert.equal(mod.token, null);
  assert.ok(h.execCalls.some((c) => c.cmd === "secret-tool" && c.args[0] === "clear"));
  assert.deepEqual(mediaExecs("purge-origin").map((c) => c.args[4]), [sha("https://steer.example.ts.net:443").slice(0, 24)]);
  assert.ok(h.execCalls.every((c) => !c.args.join(" ").includes("tok-signout-123456")));

  // Origin switch: saving a new server purges the previous origin's cache.
  h.reset();
  installExec();
  ({ mod, cx } = await bootSteer("drawer"));
  globalThis.fetch = async () => ({ ok: true, status: 200, async json() { return { workspaces: [] }; } });
  mod.setupUrlInput.set_value("https://other.example.com");
  mod.setupTokenInput.set_value(""); // the new origin's token is already in the keyring
  installExec();
  h.execImpl = ((base) => (cmd, args, opts) => (cmd === "secret-tool" && args[0] === "lookup" ? { code: 0, stdout: "new-token-abcdef12" } : base(cmd, args, opts)))(h.execImpl);
  mod.handleSaveSetup(cx);
  await cx.flush();
  assert.deepEqual(mediaExecs("purge-origin").map((c) => c.args[4]), [DEMO_HASH]);
  assert.equal(mod.config.url, "https://other.example.com");
});

test("S3-6. Space opens the Lightbox for the active card (queued until cached); never while typing", async () => {
  h.reset();
  const ex = installExec({ deferMedia: true });
  const { mod, cx } = await bootSteer("mission");
  mod.selectIndex(0, cx);
  await cx.flush();
  h.overlayCalls = [];
  assert.equal(triage.isLightboxKey("space"), true);
  assert.equal(triage.isLightboxKey("space", { inTextInput: true }), false);
  assert.equal(triage.isLightboxKey("space", { modifiers: { control: true } }), false);
  assert.equal(triage.namedTriageCommand("lightbox").cmd, "lightbox");
  const keys = JSON.parse(fs.readFileSync(path.join(STEER_ROOT, "keys.json"), "utf8"));
  assert.equal(Object.prototype.hasOwnProperty.call(keys["mod:steer"], "space"), false, "space must NOT be in keys.json mod:steer (would swallow Space inside GPUI Input)");
  // Not cached yet: Space queues the open.
  assert.equal(triage.handleTriageKey(mod, { key: "space" }, cx), true);
  assert.equal(h.overlayCalls.length, 0);
  ex.release();
  await cx.flush();
  const opens = h.overlayCalls.filter((c) => c[0] === "open");
  assert.equal(opens.length, 1, "opens once the first image lands");
  const spec = opens[0][1];
  assert.equal(spec.kind, "dialog");
  assert.deepEqual([spec.width, spec.height], [1040, 760], "integer px fallback when window() has no size");
  assert.equal(spec.mod, "steer");
  assert.equal(spec.props.role, "lightbox");
  assert.equal(spec.props.idx, 0);
  assert.deepEqual(spec.props.items.map((i) => i.path), [`data/steer/media/${DEMO_HASH}/41-0.png`]);
  // Cached now: Space opens immediately with both images; while a text field is open it is ignored.
  h.overlayCalls = [];
  await cx.flush();
  triage.handleTriageKey(mod, { key: "space" }, cx);
  assert.equal(h.overlayCalls.filter((c) => c[0] === "open").at(-1)[1].props.items.length, 2);
  h.overlayCalls = [];
  mod.openReply("D7", cx);
  assert.equal(triage.handleTriageKey(mod, { key: "space" }, cx), false);
  assert.equal(h.overlayCalls.length, 0);
  // A card without images: Space is not consumed.
  mod.closeReply(cx);
  mod.items = [{ code: "A1", kind: "action", owner: "product", subject: "x" }];
  mod.detailCode = null;
  mod.selectedIdx = 0;
  assert.equal(triage.handleTriageKey(mod, { key: "space" }, cx), false);
  // Thumb click opens at that index.
  mod.items = [mediaItem()];
  mod.openDetail("D7", cx);
  await cx.flush();
  h.overlayCalls = [];
  click(render(mod, cx), "media-thumb-D7-1", cx);
  assert.equal(h.overlayCalls[0][1].props.idx, 1);
  // Overlay props never carry a token or server credentials.
  assert.equal(JSON.stringify(h.overlayCalls).includes("Bearer"), false);
});

// ---- lightbox.js -----------------------------------------------------------------------------

test("S3-7. Lightbox props: unsafe paths dropped, idx clamped, URLs http(s) without credentials", () => {
  const ok = `data/steer/media/${DEMO_HASH}/1-0.png`;
  const clean = lightbox.sanitizeLightboxProps({
    items: [
      { path: ok, caption: "a\u0000b", url: "javascript:alert(1)" },
      { path: "../../.ssh/id_rsa" }, { path: "/etc/passwd" }, { path: `data/steer/media/${DEMO_HASH}/../../tokens/x.png` },
      { path: `data/steer/tokens/${DEMO_HASH}/1-0.png` }, { path: `data/steer/media/${DEMO_HASH}/1-1.gif`, url: "https://u:p@x.example/a" },
      { path: `data/steer/media/${DEMO_HASH}/1-2.webp`, url: "https://x.example/media/1/2" },
    ],
    idx: 99,
    title: "T",
  });
  assert.deepEqual(clean.items.map((i) => i.path), [ok, `data/steer/media/${DEMO_HASH}/1-1.gif`, `data/steer/media/${DEMO_HASH}/1-2.webp`]);
  assert.deepEqual(clean.items.map((i) => i.url), ["", "", "https://x.example/media/1/2"]);
  assert.equal(clean.items[0].caption, "a b");
  assert.equal(clean.idx, 2);
  const spec = lightbox.buildLightboxOverlay({ items: [{ path: ok }], idx: 0, title: "x", token: "nope" });
  assert.deepEqual(Object.keys(spec.props).sort(), ["idx", "items", "role", "title"]);
  assert.equal(lightbox.openLightbox({ items: [{ path: "/etc/passwd" }] }), null, "nothing safe -> no overlay");
});

test("S3-8. Lightbox view: zoom 1×→4× (+/-/0/double-click), ←/→ stepping, real layout sizing, Esc closes", async () => {
  h.reset();
  installExec();
  const items = [0, 1, 2].map((i) => ({ path: `data/steer/media/${DEMO_HASH}/9-${i}.png`, caption: `img ${i}` }));
  const cx = createCx();
  const mod = new SteerMod();
  mod.init({ role: "lightbox", items, idx: 1, title: "Chart", overlay: "ov-lb" }, cx);
  await cx.flush();
  assert.equal(mod.role, "lightbox");
  assert.equal(mod.poller, undefined, "lightbox never polls");
  assert.deepEqual(cx.timers.map((t) => t.ms), [bus.MODAL_REFRESH_MS], "only the modal-lease renewal");
  assert.equal(h.execCalls.length, 0);
  let tree = render(mod, cx);
  assert.match(texts(tree), /2 \/ 3/);
  byId(tree, "steer-lightbox-root").handlers.size({ width: 1000, height: 800 }, cx);
  const press = (key) => byId(render(mod, cx), "steer-lightbox-root").handlers.key_down({ key }, cx);
  const zooms = [];
  for (const k of ["+", "=", "+", "+", "+"]) { press(k); zooms.push(mod.lightbox.zoom); }
  assert.deepEqual(zooms, [1.5, 2, 3, 4, 4]);
  tree = render(mod, cx);
  const stage = byId(tree, "lightbox-stage");
  assert.deepEqual([stage.props.w, stage.props.h], [(1000 - 16) * 4, (800 - 46 - 30 - 16) * 4], "content laid out at 4× so the viewport pans");
  const vp = byId(tree, "lightbox-viewport");
  assert.ok(vp.props.track_scroll, "ScrollHandle attached");
  assert.ok(vp.props.overflow_scrollbar || (vp.props.overflow_x_scrollbar && vp.props.overflow_y_scrollbar), "dual-axis scroll");
  press("-");
  assert.equal(mod.lightbox.zoom, 3);
  press("0");
  assert.equal(mod.lightbox.zoom, 1);
  // Double-click toggles 1× ↔ 2× (click_count from GPUI, or two clicks within 350 ms).
  click(render(mod, cx), "lightbox-stage", cx, { click_count: 2 });
  assert.equal(mod.lightbox.zoom, 2);
  click(render(mod, cx), "lightbox-stage", cx, {});
  click(render(mod, cx), "lightbox-stage", cx, {});
  assert.equal(mod.lightbox.zoom, 1);
  press("right");
  assert.equal(mod.lightbox.idx, 2);
  press("right");
  assert.equal(mod.lightbox.idx, 0, "wraps");
  press("left");
  assert.equal(mod.lightbox.idx, 2);
  click(render(mod, cx), "lightbox-prev", cx);
  assert.equal(mod.lightbox.idx, 1);
  // Open externally: the validated absolute cache path, argv only.
  press("o");
  assert.deepEqual(h.execCalls.at(-1), { cmd: "xdg-open", args: [`${APP_HOME}/data/steer/media/${DEMO_HASH}/9-1.png`], opts: {} });
  press("escape");
  assert.deepEqual(h.overlayCalls.at(-1), ["close", "ov-lb"]);
  await mod.close(cx);
  assert.deepEqual(h.badgeCalls, [], "Lightbox close never clears the Dock badge");
  assert.deepEqual(h.renderSideEffects, []);
  // Single image: no prev/next buttons.
  const one = new SteerMod();
  one.init({ role: "lightbox", items: items.slice(0, 1), idx: 0 }, createCx());
  const t1 = render(one, cx);
  assert.equal(byId(t1, "lightbox-prev"), null);
  assert.equal(byId(t1, "lightbox-next"), null);
  // keys.json `mod:steer` escape arrives as steer.back: it closes the Lightbox too.
  await createCx().flush(); // let earlier copies park on nextCommand first
  h.pendingCommands = ["back"];
  const viaKeys = new SteerMod();
  const kcx = createCx();
  viaKeys.init({ role: "lightbox", items: items.slice(0, 1), idx: 0, overlay: "ov-keys" }, kcx);
  await kcx.flush();
  assert.deepEqual(h.overlayCalls.at(-1), ["close", "ov-keys"]);
  // Check mode renders without data.
  h.checking = true;
  const chk = new SteerMod();
  chk.init({ role: "lightbox" }, createCx());
  assert.match(texts(render(chk, cx)), /No cached image/);
  h.checking = false;
});

// ---- attachments.js --------------------------------------------------------------------------

test("S3-9. Quick Dump: Attach (pickFiles) + drop, removable chips, payload parity, kept on error, cleared on success", async () => {
  h.reset();
  installExec();
  let dumpStatus = 409;
  const { mod, cx, calls } = await bootSteer("dump", {
    routes: (m, p) => (p === "/api/dump" ? { status: dumpStatus, body: dumpStatus === 200 ? { ok: true, undo_codes: ["DU1"], undo_token: "ut" } : { error: "conflict" } } : null),
  });
  let tree = render(mod, cx);
  h.pickResult = ["/tmp/picked/shot.png", "/tmp/picked/notes.md"];
  click(tree, "dump-attach", cx);
  await cx.flush();
  assert.deepEqual(h.pickCalls, [{ prompt: "Attach to Steer", multiple: true }]);
  const reads = h.execCalls.filter((c) => c.args[1] === atts.PY_READ_ATTACHMENT);
  assert.deepEqual(reads.map((c) => c.args.slice(2)), [["/tmp/picked/shot.png", String(10 * 1024 * 1024)], ["/tmp/picked/notes.md", String(10 * 1024 * 1024)]]);
  // Drop target on the composer root.
  tree = render(mod, cx);
  const dropNode = allNodes(tree, (n) => typeof n.handlers.drop === "function")[0];
  assert.ok(dropNode, "Quick Dump accepts dropped files");
  dropNode.handlers.drop({ paths: ["/tmp/picked/log.txt", "/tmp/picked/bad-link.png", "relative.png"] }, cx);
  await cx.flush();
  tree = render(mod, cx);
  assert.match(texts(tree), /shot\.png/);
  assert.match(texts(tree), /notes\.md/);
  assert.match(texts(tree), /log\.txt/);
  assert.match(texts(tree), /11 B/);
  assert.equal(mod.dumpComposer.attachments.count, 3);
  assert.match(mod.dumpComposer.attachments.error, /That path can't be attached|Symlinks/);
  // Remove one chip.
  click(tree, "dump-att-rm-2", cx);
  assert.equal(mod.dumpComposer.attachments.count, 2);
  // Turn off the default target: attachments in Auto still refuse locally, nothing posted.
  assert.ok(mod.dumpComposer.owner, "Quick Dump starts with a configured target");
  mod.dumpComposer.toggleOwner(mod.dumpComposer.owner);
  assert.equal(mod.dumpComposer.owner, "");
  mod.dumpComposer.text.state.set_value("look at this");
  mod.submitDump(cx);
  await cx.flush();
  assert.match(mod.dumpComposer.error, /Pick a workspace/);
  assert.equal(calls.filter((c) => c.path === "/api/dump").length, 0);
  mod.dumpComposer.owner = "product";
  // 409: draft + attachments preserved.
  mod.submitDump(cx);
  await cx.flush();
  const post = calls.filter((c) => c.path === "/api/dump").at(-1);
  assert.deepEqual(post.body.attachments, [
    { name: "shot.png", mime: "image/png", data_b64: PNG_B64 },
    { name: "notes.md", mime: "text/markdown", data_b64: PNG_B64 },
  ]);
  assert.equal(post.body.owner, "product");
  assert.equal(mod.dumpComposer.attachments.count, 2, "kept on 409");
  assert.equal(mod.dumpComposer.value(), "look at this");
  // Success clears; Undo restores attachments too.
  dumpStatus = 200;
  mod.submitDump(cx);
  await cx.flush();
  assert.equal(mod.dumpComposer.attachments.count, 0, "cleared on accepted POST");
  assert.equal(mod.undoEntry.draft.attachments.length, 2);
  mod.handleUndo(cx);
  await cx.flush();
  assert.equal(mod.dumpComposer.attachments.count, 2, "Undo restores attachments");
  // Dump dialog close never clears the badge.
  await mod.close(cx);
  assert.equal(h.badgeCalls.includes(null), false);
});

test("S3-10. Reply (steer) and Follow-up composers: Attach + drop + chips; /api/decide and /api/dump parity", async () => {
  h.reset();
  installExec();
  let status = 409;
  const closed = mediaItem("D8", 42, { status: "answered", media_items: [] });
  const { mod, cx, calls } = await bootSteer("drawer", {
    items: [mediaItem("D7", 41, { media_items: [] }), closed],
    routes: (m, p) => ((p === "/api/decide" || p === "/api/dump") ? { status, body: status === 200 ? { ok: true, decision_id: "d1", undo_codes: ["F1"], undo_token: "ut" } : { error: "stale revision" } } : null),
  });
  // Reply composer.
  mod.openReply("D7", cx);
  let tree = render(mod, cx);
  assert.ok(byId(tree, "reply-D7-attach"), "Reply has an Attach button");
  const replyBox = byId(tree, "reply-box-D7");
  assert.equal(typeof replyBox.handlers.drop, "function", "Reply box is a drop target");
  h.pickResult = ["/tmp/picked/shot.png"];
  click(tree, "reply-D7-attach", cx);
  await cx.flush();
  replyBox.handlers.drop({ paths: ["/tmp/picked/notes.md"] }, cx);
  await cx.flush();
  mod.replyInput.set_value("use this layout");
  mod.submitReply(mod.items[0], "steer", cx);
  await cx.flush();
  let post = calls.filter((c) => c.path === "/api/decide").at(-1);
  assert.equal(post.body.decision, "steer");
  assert.deepEqual(post.body.attachments.map((a) => Object.keys(a).sort()), [["data_b64", "mime", "name"], ["data_b64", "mime", "name"]]);
  assert.deepEqual(post.body.attachments.map((a) => a.name), ["shot.png", "notes.md"]);
  assert.equal(mod.replyAttachments.D7.count, 2, "kept on 409");
  assert.equal(mod.replyInput.value(), "use this layout");
  status = 200;
  mod.submitReply(mod.items[0], "steer", cx);
  await cx.flush();
  assert.equal(Object.prototype.hasOwnProperty.call(mod.replyAttachments, "D7"), false, "cleared on success");
  // Non-steer decisions never carry attachments (server rule).
  mod.openReply("D7", cx);
  h.pickResult = ["/tmp/picked/shot.png"];
  click(render(mod, cx), "reply-D7-attach", cx);
  await cx.flush();
  mod.handleDecide(mod.items[0], "yes", "", cx);
  await cx.flush();
  post = calls.filter((c) => c.path === "/api/decide").at(-1);
  assert.equal(post.body.attachments, undefined);
  mod.closeReply(cx);

  // Follow-up composer on a closed card.
  status = 500;
  mod.openDetail("D8", cx);
  await cx.flush();
  mod.toggleFollowUp("D8", cx);
  tree = render(mod, cx);
  assert.ok(byId(tree, "followup-D8-attach"));
  const fuBox = byId(tree, "detail-followup-D8");
  assert.equal(typeof fuBox.handlers.drop, "function", "Follow-up box is a drop target");
  fuBox.handlers.drop({ paths: ["/tmp/picked/shot.png"] }, cx);
  await cx.flush();
  click(render(mod, cx), "followup-D8-attach", cx);
  await cx.flush();
  assert.equal(mod.followUpAttachments.D8.count, 2);
  click(render(mod, cx), "followup-D8-att-rm-1", cx);
  assert.equal(mod.followUpAttachments.D8.count, 1);
  mod.submitFollowUp(closed, cx);
  await cx.flush();
  post = calls.filter((c) => c.path === "/api/dump").at(-1);
  assert.equal(post.body.parent_code, "D8");
  assert.equal(post.body.text, "Attached shot.png");
  assert.deepEqual(post.body.attachments, [{ name: "shot.png", mime: "image/png", data_b64: PNG_B64 }]);
  assert.equal(mod.followUpAttachments.D8.count, 1, "kept on error");
  status = 200;
  mod.submitFollowUp(closed, cx);
  await cx.flush();
  assert.equal(Object.prototype.hasOwnProperty.call(mod.followUpAttachments, "D8"), false, "cleared on success");
  assert.deepEqual(h.renderSideEffects, []);
});

test("S3-11. Attachment limits: 4 files, allowlist + path precheck before any exec, 30 MiB body guard", async () => {
  h.reset();
  installExec();
  assert.equal(atts.precheckAttachmentPath("relative.png").ok, false);
  assert.equal(atts.precheckAttachmentPath("/x/a\nb.png").ok, false);
  for (const ext of ["gif", "svg", "html", "exe"]) assert.equal(atts.precheckAttachmentPath(`/x/a.${ext}`).ok, false, ext);
  for (const ext of ["png", "jpg", "jpeg", "webp", "heic", "md", "markdown", "txt", "pdf", "docx", "xlsx", "pptx", "csv", "json"]) assert.equal(atts.precheckAttachmentPath(`/x/a.${ext}`).ok, true, ext);
  assert.equal(Object.getPrototypeOf(atts.ATTACHMENT_MIME), null);
  assert.equal(atts.precheckAttachmentPath("/x/a.__proto__").ok, false);
  h.execCalls = [];
  const set = new atts.AttachmentSet();
  await set.addPaths(["/x/a.gif", "rel.png"]);
  assert.equal(h.execCalls.length, 0, "rejected before any process runs");
  await set.addPaths(["/x/1.png", "/x/2.png", "/x/3.png", "/x/4.png", "/x/5.png"]);
  assert.equal(set.count, 4);
  assert.match(set.error, /At most 4/);
  // Body guard mirrors static/js/api.js (30 MiB).
  const api = (await import(path.join(MOD_DIR, "api.js"))).createClient({ url: BASE });
  let posted = false;
  globalThis.fetch = async () => { posted = true; return { ok: true, status: 200, async json() { return {}; } }; };
  await assert.rejects(api.dump({ text: "x", attachments: [{ name: "a.png", mime: "image/png", data_b64: "A".repeat(31 * 1024 * 1024) }] }), /Upload too large/);
  assert.equal(posted, false);
});

// ---- runtime rules ---------------------------------------------------------------------------

test("S3-12. Slice 3 modules: no stored cx, no TextEncoder/setTimeout, 3-arg writeTextFile, no tokens in argv/shared", () => {
  for (const f of ["media.js", "lightbox.js", "attachments.js", "modal.js", "main.js", "cards.js", "dump.js", "api.js", "triage.js"]) {
    const src = fs.readFileSync(path.join(MOD_DIR, f), "utf8");
    const code = src.replace(/String\.raw`[\s\S]*?`;/g, "").replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
    assert.equal(/this\.\w*cx\w*\s*=/.test(code), false, `${f}: cx stored on this`);
    assert.equal(/TextEncoder|TextDecoder|setTimeout|setInterval/.test(code), false, `${f}: forbidden API`);
    for (const m of code.matchAll(/writeTextFile\(([^;]*?)\);/g)) assert.equal(m[1].split(",").length >= 3, true, `${f}: 2-arg writeTextFile`);
    assert.equal(/setShared\s*\(/.test(code) && !["badge.js", "poller.js", "link.js", "modal.js"].includes(f), false, `${f}: shared() write`);
  }
  for (const f of ["media.js", "attachments.js"]) {
    const src = fs.readFileSync(path.join(MOD_DIR, f), "utf8");
    assert.equal(/token\s*[,\]]/.test(src.split("export async function runMediaFetch")[0].split("export function mediaFetchArgv")[1] || ""), false);
    assert.equal(/Bearer \$\{|Authorization/.test(src.replace(/String\.raw`[\s\S]*?`;/g, "")), false, `${f}: JS never builds auth headers`);
  }
  // Icons used by the Slice 3 UI exist in the shared kit.
  for (const icon of ["image", "external-link", "x", "copy"]) assert.ok(fs.existsSync(path.join(REPO, "shared", "icons", `${icon}.svg`)), icon);
});

// ---- review fixes (t8 / t14) -----------------------------------------------------------------

test("S3-13. [t14] Lightbox overlay uses integer px: 92% of the logical window, clamped, else 1040×760", () => {
  assert.deepEqual(lightbox.lightboxDialogSize({ width: 1000, height: 800 }, 1), { width: 920, height: 736 });
  assert.deepEqual(lightbox.lightboxDialogSize({ width: 3000, height: 2000 }, 1), { width: 1440, height: 960 });
  assert.deepEqual(lightbox.lightboxDialogSize({ width: 2000, height: 1600 }, 2), { width: 920, height: 736 }, "window px ÷ zoom");
  assert.deepEqual(lightbox.lightboxDialogSize({ width: 600, height: 400 }, 1), { width: 640, height: 480 });
  for (const bad of [null, {}, { width: 0, height: 800 }, { width: -5, height: 9 }, { width: "x", height: 1 }]) {
    assert.deepEqual(lightbox.lightboxDialogSize(bad, 1), { width: 1040, height: 760 });
  }
  h.reset();
  h.windowState = { visible: true, platform: "linux", width: 1280, height: 900 };
  const spec = lightbox.buildLightboxOverlay({ items: [{ path: `data/steer/media/${DEMO_HASH}/1-0.png` }] });
  assert.deepEqual([spec.width, spec.height], [1178, 828]);
  assert.ok(Number.isInteger(spec.width) && Number.isInteger(spec.height) && spec.width >= 1 && spec.height >= 1);
  h.reset();
});

test("S3-14. [t8] Lightbox never opens an SVG externally (button hidden, O ignored); raster still opens", async () => {
  h.reset();
  const svgItem = { path: `data/steer/media/${DEMO_HASH}/3-0.svg`, url: "https://x.example/media/3/0" };
  const pngItem = { path: `data/steer/media/${DEMO_HASH}/3-1.png` };
  assert.equal(lightbox.canOpenExternally(svgItem), false);
  assert.equal(lightbox.canOpenExternally(pngItem), true);
  assert.equal(lightbox.openLightboxExternally(svgItem), false);
  const cx = createCx();
  const mod = new SteerMod();
  mod.init({ role: "lightbox", items: [svgItem, pngItem], idx: 0, overlay: "ov-svg" }, cx);
  let tree = render(mod, cx);
  assert.equal(byId(tree, "lightbox-open-external"), null, "no Open externally on SVG");
  assert.doesNotMatch(texts(tree), /O open/);
  byId(tree, "steer-lightbox-root").handlers.key_down({ key: "o" }, cx);
  assert.deepEqual(h.execCalls, [], "neither the OS viewer nor the browser sees the SVG");
  byId(tree, "steer-lightbox-root").handlers.key_down({ key: "right" }, cx);
  tree = render(mod, cx);
  assert.ok(byId(tree, "lightbox-open-external"), "raster keeps Open externally");
  byId(tree, "steer-lightbox-root").handlers.key_down({ key: "o" }, cx);
  assert.deepEqual(h.execCalls.map((c) => c.args), [[`${APP_HOME}/data/steer/media/${DEMO_HASH}/3-1.png`]]);
  await mod.close(cx);
});

test("S3-15. [t14] Modal lease: Esc / letter keys in Lightbox or Quick Dump never reach the deck behind; resumes on close / expiry", async () => {
  h.reset();
  installExec();
  const { mod: deck, cx, calls } = await bootSteer("drawer");
  const decides = () => calls.filter((c) => c.path === "/api/decide").length;
  const lbItems = [{ path: `data/steer/media/${DEMO_HASH}/41-0.png` }];
  const send = async (cmd) => { h.broadcast(cmd); await cx.flush(); };

  // Lightbox open: steer.back closes only the Lightbox; letters and Space do nothing behind it.
  deck.openDetail("D7", cx);
  await cx.flush();
  const lcx = createCx();
  const lb = new SteerMod();
  lb.init({ role: "lightbox", items: lbItems, idx: 0, overlay: "ov-lb2" }, lcx);
  await lcx.flush();
  const lease = h.sharedStore[bus.MODAL_KEY];
  assert.equal(lease.role, "lightbox");
  assert.deepEqual(Object.keys(lease).sort(), ["holder", "role", "until"], "non-secret lease");
  assert.equal(bus.modalActive(lease, Date.now()), true);
  h.overlayCalls = [];
  for (const cmd of ["yes", "no", "option_a", "done", "ack", "snooze", "park", "undo", "lightbox", "next"]) await send(cmd);
  assert.equal(decides(), 0, "no card decided behind the Lightbox");
  assert.equal(deck.detailCode, "D7");
  assert.equal(deck.snoozeOpenCode, null);
  assert.deepEqual(h.overlayCalls, [], "Space behind the Lightbox opened nothing");
  await send("back");
  assert.deepEqual(h.overlayCalls.at(-1), ["close", "ov-lb2"], "the Lightbox handled Esc");
  assert.equal(deck.detailCode, "D7", "the deck did not back out");
  await lb.close(lcx);
  assert.equal(h.sharedStore[bus.MODAL_KEY], null, "close() clears the lease immediately");
  assert.equal(h.badgeCalls.includes(null), false, "Lightbox close never clears the Dock badge");
  await send("back");
  assert.equal(deck.detailCode, null, "deck resumes right after close()");

  // Quick Dump open: the same keys never reach the deck; close() resumes it.
  deck.openDetail("D7", cx);
  await cx.flush();
  const dcx = createCx();
  const dump = new SteerMod();
  dump.init({ role: "dump" }, dcx);
  await dcx.flush();
  assert.equal(h.sharedStore[bus.MODAL_KEY].role, "dump");
  for (const cmd of ["a", "option_a", "yes", "done", "back"]) await send(cmd);
  assert.equal(decides(), 0);
  assert.equal(deck.detailCode, "D7");
  await dump.close(dcx);
  assert.equal(h.sharedStore[bus.MODAL_KEY], null);
  await send("back");
  assert.equal(deck.detailCode, null);

  // Expired, far-future (beyond TTL + skew) and malformed leases never lock the deck.
  const now = Date.now();
  for (const [raw, locks] of [
    [{ holder: "abcdef123456", role: "lightbox", until: now + 30000 }, true],
    [{ holder: "abcdef123456", role: "lightbox", until: now - 1 }, false],
    [{ holder: "abcdef123456", role: "dump", until: now + bus.MODAL_TTL_MS + bus.MAX_FUTURE_SKEW_MS + 1000 }, false],
    [{ holder: "abcdef123456", role: "drawer", until: now + 30000 }, false],
    [{ holder: "x", role: "dump", until: now + 30000 }, false],
    [JSON.parse('{"__proto__":{"holder":"abcdef123456","role":"dump","until":9e12}}'), false],
  ]) {
    h.sharedStore[bus.MODAL_KEY] = raw;
    deck.openDetail("D7", cx);
    await cx.flush();
    await send("back");
    assert.equal(deck.detailCode, locks ? "D7" : null, JSON.stringify(raw));
  }
  // A second dialog's close() never clears a lease that is not its own.
  const other = { holder: "zzzzzz999999", role: "dump", until: Date.now() + 30000 };
  const l2 = new SteerMod();
  const l2cx = createCx();
  l2.init({ role: "lightbox", items: lbItems, idx: 0 }, l2cx);
  h.sharedStore[bus.MODAL_KEY] = other;
  await l2.close(l2cx);
  assert.deepEqual(h.sharedStore[bus.MODAL_KEY], other);
  assert.equal(bus.makeModalLease("abcdef123456", "drawer", Date.now()), null);
});

test("S3-16. [t14] Thumb click on a failed image retries that image and opens it, never a different one", async () => {
  h.reset();
  let fail = true;
  installExec({ mediaResult: (item, idx) => (idx === "1" && fail
    ? { code: 40, stdout: JSON.stringify({ ok: false, error: "network" }) }
    : { code: 0, stdout: JSON.stringify({ ok: true, path: `data/steer/media/${DEMO_HASH}/${item}-${idx}.png` }) }) });
  const { mod, cx } = await bootSteer("drawer");
  mod.openDetail("D7", cx);
  await cx.flush();
  assert.match(texts(byId(render(mod, cx), "media-thumb-D7-1")), /Unavailable/);
  h.overlayCalls = [];
  h.execCalls = [];
  click(render(mod, cx), "media-thumb-D7-1", cx);
  await cx.flush();
  assert.deepEqual(mediaExecs().map((c) => c.args[8]), ["1"], "retried exactly the clicked image");
  assert.deepEqual(h.overlayCalls, [], "did not open image 0 instead");
  fail = false;
  click(render(mod, cx), "media-thumb-D7-1", cx);
  await cx.flush();
  const opened = h.overlayCalls.filter((c) => c[0] === "open");
  assert.equal(opened.length, 1);
  assert.equal(opened[0][1].props.items[opened[0][1].props.idx].path, `data/steer/media/${DEMO_HASH}/41-1.png`);
});

test("S3-17. [t14] Quick Dump 401/403 purges this server's media cache", async () => {
  h.reset();
  installExec();
  const { mod, cx } = await bootSteer("dump", { routes: (m, p) => (p === "/api/dump" ? { status: 401, body: { error: "unauthorized" } } : null) });
  mod.dumpComposer.text.state.set_value("hello");
  mod.dumpComposer.owner = "product";
  mod.submitDump(cx);
  await cx.flush();
  assert.deepEqual(mediaExecs("purge-origin").map((c) => c.args.slice(3)), [[APP_HOME, DEMO_HASH]]);
  assert.equal(mod.dumpComposer.value(), "hello", "draft kept");
  await mod.close(cx);
  assert.equal(h.badgeCalls.includes(null), false);
});

test("S3-18. [HS445] Herdr Quick Dump typed workspace prefix overrides untouched implicit System only; explicit pill mismatch still sends owner", async () => {
  h.reset();
  const ws = [
    { id: "product", label: "Product" },
    { id: "ops", label: "System", kind: "system" },
  ];
  let n = 0;
  const { mod, cx, calls } = await bootSteer("dump", {
    routes: (m, p) => {
      if (m === "GET" && p === "/api/config") {
        return { body: { workspaces: ws } };
      }
      if (m === "GET" && p.startsWith("/api/state")) {
        return { body: { config: { workspaces: ws }, items: [], parked_actions: [], waiting: [], snoozed: [] } };
      }
      if (m === "POST" && p === "/api/dump") {
        n += 1;
        return { body: { ok: true, id: n, code: `D${n}`, undo_token: `u${n}` } };
      }
      return null;
    },
  });
  const dumps = () => calls.filter((c) => c.method === "POST" && c.path === "/api/dump").map((c) => c.body);
  assert.equal(mod.dumpComposer.owner, "ops");
  assert.equal(mod.dumpComposer.ownerTouched, false);

  // 1. Untouched implicit System + validated typed prefix "product: ..." -> omits owner so server accepts prefix.
  mod.dumpComposer.text.state.set_value("product: ship release");
  mod.submitDump(cx);
  await cx.flush();
  assert.equal(dumps().length, 1);
  assert.equal(dumps()[0].owner, undefined, "implicit default must not collide with typed workspace prefix");
  assert.equal(dumps()[0].text, "product: ship release");
  assert.match(mod.dumpComposer.sentLabel, /Product/);
  assert.equal(mod.dumpComposer.owner, "ops");

  // 2. Untouched implicit System + non-workspace prefix "Note: ..." -> keeps implicit System owner.
  mod.dumpComposer.text.state.set_value("Note: check disk");
  mod.submitDump(cx);
  await cx.flush();
  assert.equal(dumps().length, 2);
  assert.equal(dumps()[1].owner, "ops");

  // 3. Explicit user-picked Product pill + mismatched typed "ops: ..." -> sends owner="product" so server rejects mismatch.
  mod.dumpComposer.toggleOwner("product");
  assert.equal(mod.dumpComposer.ownerTouched, true);
  mod.dumpComposer.text.state.set_value("ops: check disk");
  mod.submitDump(cx);
  await cx.flush();
  assert.equal(dumps().length, 3);
  assert.equal(dumps()[2].owner, "product", "explicit user-picked owner must still be sent for server mismatch rejection");
  await mod.close(cx);
});
