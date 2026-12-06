import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFile, execFileSync } from "node:child_process";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STEER_ROOT = path.resolve(__dirname, "..");
const MOD_DIR = path.join(STEER_ROOT, "mods", "steer");

// Shared harness state exposed to virtual mock modules for "gpui-kit", "gpui-base", and "herdr".
const harness = {
  checking: false,
  dark: true,
  windowState: { visible: true, platform: "linux" },
  homeDir: "/tmp/mock-home",
  appHomeDir: "/tmp/mock-home/.config/herdr-app",
  files: new Map(),
  realFs: false,
  execCalls: [],
  execHandler: async () => ({ code: 0, stdout: "", stderr: "" }),
  runCalls: [],
  notifyCalls: [],
  badgeCalls: [],
  sharedCalls: [],
  agentsList: [],
  spacesList: [],
  pendingCommands: [],
  themeTokens: {
    background: "#1c1e24",
    canvas: "#14161a",
    chrome: "#181a20",
    surface: "#20232b",
    popover: "#23262f",
    raised: "#282c36",
    hover: "#303542",
    selected: "#343a49",
    border: "#383e4d",
    input: "#4b5263",
    foreground: "#e6eaf2",
    muted: "#9aa3b2",
    dim: "#6c7484",
    accent: "#d97706",
    accent_foreground: "#ffffff",
    solid: "#d97706",
    solid_foreground: "#ffffff",
    working: "#3b82f6",
    blocked: "#ef4444",
    done: "#22c55e",
    idle: "#64748b",
    ansi1: "#ef4444",
    ansi2: "#22c55e",
    ansi3: "#f59e0b",
    ansi4: "#2563eb",
    ansi11: "#fbbf24",
    ansi12: "#60a5fa",
  },
  reset() {
    this.checking = false;
    this.dark = true;
    this.windowState = { visible: true, platform: "linux" };
    this.homeDir = "/tmp/mock-home";
    this.appHomeDir = "/tmp/mock-home/.config/herdr-app";
    this.files.clear();
    this.realFs = false;
    this.execCalls.length = 0;
    this.execHandler = async () => ({ code: 0, stdout: "", stderr: "" });
    this.runCalls.length = 0;
    this.notifyCalls.length = 0;
    this.badgeCalls.length = 0;
    this.sharedCalls.length = 0;
    this.agentsList = [];
    this.spacesList = [];
    this.pendingCommands = [];
  },
};

globalThis.__STEER_TEST_HARNESS__ = harness;
globalThis.__STEER_NODE_FS__ = fs;

const MOCK_GPUI_KIT = `
export class View {}

function makeEl(tag, extra = {}) {
  const node = {
    tag,
    nodeId: null,
    props: { ...extra },
    items: [],
    handlers: {},
  };
  const chainMethods = [
    "size_full", "w_full", "h_full", "flex", "flex_1", "flex_none", "flex_wrap",
    "min_w", "min_h", "w", "h", "size", "gap", "p", "px", "py", "pt", "pb", "pl", "pr",
    "mt", "mb", "items_center", "items_start", "items_stretch", "justify_between", "justify_center",
    "bg", "text_color", "text_size", "font_semibold", "font_bold", "truncate",
    "rounded", "border_1", "border_b", "border_t", "border_color", "opacity",
    "cursor_pointer", "hover", "overflow_y_scrollbar", "track_scroll", "track_focus",
    "raw_html", "selectable", "on_link_click",
  ];
  for (const m of chainMethods) {
    node[m] = (...args) => {
      node.props[m] = args.length <= 1 ? (args[0] ?? true) : args;
      return node;
    };
  }
  node.id = (v) => { node.nodeId = v; return node; };
  node.on_click = (fn) => { node.handlers.click = fn; return node; };
  node.on_key_down = (fn) => { node.handlers.key_down = fn; return node; };
  node.child = (c) => { if (c !== null && c !== undefined) node.items.push(c); return node; };
  node.children = (arr) => {
    if (Array.isArray(arr)) {
      for (const c of arr) if (c !== null && c !== undefined) node.items.push(c);
    }
    return node;
  };
  node.when = (cond, fn) => (cond ? fn(node) : node);
  return node;
}

export function div() { return makeEl("div"); }
export function svg(path) { return makeEl("svg", { path }); }
export { makeEl as __makeEl };
`;

const MOCK_GPUI_BASE = `
import { __makeEl as makeEl } from "gpui-kit";

export function h_flex() { return makeEl("h_flex"); }
export function v_flex() { return makeEl("v_flex"); }

export const ScrollHandle = {
  new() { return { kind: "scroll_handle", scrolledTo: null, scroll_to_item(i) { this.scrolledTo = i; } }; },
};

export const InputState = {
  new(opts = {}) {
    let val = String(opts.value ?? "");
    return {
      placeholder: opts.placeholder ?? "",
      focused: false,
      value() { return val; },
      set_value(next) { val = String(next ?? ""); },
      focus() { this.focused = true; },
      blur() { this.focused = false; },
    };
  },
};

export const Input = {
  new(state) { return makeEl("Input", { state }); },
};

export const TextView = {
  markdown(id, text) {
    const el = makeEl("TextView.markdown", { markdown: text });
    el.id(id);
    return el;
  },
};
`;

const MOCK_HERDR = `
const h = globalThis.__STEER_TEST_HARNESS__;
const nodeFs = globalThis.__STEER_NODE_FS__;

export function checking() { return h.checking; }
export function theme() { return h.themeTokens; }
export function settings() { return { dark: h.dark, zoom: 1 }; }
export function window() { return h.windowState; }
export function home() { return h.homeDir; }
export function appHome() { return h.appHomeDir; }
export function agents() { return h.agentsList; }
export function spaces() { return h.spacesList; }
export function shared(k) { h.sharedCalls.push(["get", k]); return undefined; }
export function setShared(k, v) { h.sharedCalls.push(["set", k, v]); }
export function run(cmd, args) { h.runCalls.push({ cmd, args }); }
export function notify(opts) { h.notifyCalls.push(opts); }
export function setBadge(val) { h.badgeCalls.push(val); }
export function nextCommand() {
  if (h.pendingCommands.length) return Promise.resolve(h.pendingCommands.shift());
  return new Promise(() => {});
}
export async function readTextFile(p) {
  if (h.realFs) return nodeFs.readFileSync(p, "utf8");
  if (!h.files.has(p)) throw new Error("ENOENT: " + p);
  return h.files.get(p);
}
export async function writeTextFile(p, text, expected) {
  if (arguments.length !== 3) {
    throw new TypeError("writeTextFile requires exactly 3 arguments: (path, text, expected)");
  }
  if (expected !== null && typeof expected !== "string") {
    throw new TypeError("writeTextFile expected argument must be string or null");
  }
  if (h.realFs) {
    const exists = nodeFs.existsSync(p);
    if (expected === null) {
      if (exists) throw new Error("CAS mismatch: file already exists: " + p);
    } else {
      if (!exists) throw new Error("CAS mismatch: file does not exist: " + p);
      const cur = nodeFs.readFileSync(p, "utf8");
      if (cur !== expected) throw new Error("CAS mismatch: file changed: " + p);
    }
    nodeFs.writeFileSync(p, String(text), "utf8");
    return;
  }
  const exists = h.files.has(p);
  if (expected === null) {
    if (exists) throw new Error("CAS mismatch: file already exists: " + p);
  } else {
    if (!exists) throw new Error("CAS mismatch: file does not exist: " + p);
    if (h.files.get(p) !== expected) throw new Error("CAS mismatch: file changed: " + p);
  }
  h.files.set(p, String(text));
}
export async function exec(cmd, args = [], opts = {}) {
  h.execCalls.push({ cmd, args, opts });
  return h.execHandler(cmd, args, opts);
}
`;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "gpui-kit" || specifier === "gpui-base" || specifier === "herdr") {
      return { url: `virtual:${specifier}`, shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url === "virtual:gpui-kit") return { format: "module", source: MOCK_GPUI_KIT, shortCircuit: true };
    if (url === "virtual:gpui-base") return { format: "module", source: MOCK_GPUI_BASE, shortCircuit: true };
    if (url === "virtual:herdr") return { format: "module", source: MOCK_HERDR, shortCircuit: true };
    return nextLoad(url, context);
  },
});

const auth = await import(path.join(MOD_DIR, "auth.js"));
const api = await import(path.join(MOD_DIR, "api.js"));
const ui = await import(path.join(MOD_DIR, "ui.js"));
const cards = await import(path.join(MOD_DIR, "cards.js"));
const { default: SteerMod } = await import(path.join(MOD_DIR, "main.js"));

function runRealExec(cmd, args, extraEnv = null) {
  return new Promise((resolve) => {
    execFile(
      cmd,
      args,
      { env: extraEnv ? { ...process.env, ...extraEnv } : process.env },
      (err, stdout, stderr) => {
        resolve({
          code: err ? (typeof err.code === "number" ? err.code : 1) : 0,
          stdout: String(stdout || ""),
          stderr: String(stderr || ""),
        });
      },
    );
  });
}

async function waitFor(pred, timeoutMs = 3000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (pred()) return;
    await new Promise((resolve) => setTimeout(resolve, 15));
  }
  throw new Error("Timed out waiting for async condition");
}

function createMockCx() {
  const timers = [];
  const afterTimers = [];
  const spawns = [];
  let notifyCount = 0;
  let clipboardText = null;

  const cx = {
    focus_handle() {
      return { focused: false, focus() { this.focused = true; } };
    },
    notify() {
      notifyCount += 1;
    },
    stop_propagation() {},
    write_to_clipboard(text) {
      clipboardText = String(text);
    },
    spawn(fn) {
      const p = Promise.resolve().then(() => fn(cx));
      spawns.push(p);
      return p;
    },
    timer: {
      every(ms, fn) {
        timers.push({ ms, fn });
      },
      after(ms, fn) {
        afterTimers.push({ ms, fn });
      },
    },
    async flush() {
      for (let i = 0; i < 12; i++) {
        await new Promise((resolve) => setImmediate(resolve));
      }
    },
    get notifyCount() { return notifyCount; },
    get timers() { return timers; },
    get afterTimers() { return afterTimers; },
    get clipboardText() { return clipboardText; },
  };
  return cx;
}

function createMockLocalStorage() {
  const store = new Map();
  return {
    getItem(k) { return store.has(k) ? store.get(k) : null; },
    setItem(k, v) { store.set(k, String(v)); },
    removeItem(k) { store.delete(k); },
    clear() { store.clear(); },
  };
}

function collectText(node, out = []) {
  if (node === null || node === undefined) return out;
  if (typeof node === "string" || typeof node === "number") {
    out.push(String(node));
    return out;
  }
  if (node.props?.markdown) out.push(String(node.props.markdown));
  if (Array.isArray(node.items)) {
    for (const c of node.items) collectText(c, out);
  }
  return out;
}

function findNodeById(node, targetId) {
  if (!node || typeof node !== "object") return null;
  if (node.nodeId === targetId) return node;
  if (Array.isArray(node.items)) {
    for (const c of node.items) {
      const hit = findNodeById(c, targetId);
      if (hit) return hit;
    }
  }
  return null;
}

function findNodes(node, pred, out = []) {
  if (!node || typeof node !== "object") return out;
  if (pred(node)) out.push(node);
  if (Array.isArray(node.items)) {
    for (const c of node.items) findNodes(c, pred, out);
  }
  return out;
}

test("1. Static syntax, mod.json, SVG icons, RECIPE.md contract, and Herdr runtime rules", () => {
  const jsFiles = fs.readdirSync(MOD_DIR).filter((f) => f.endsWith(".js"));
  assert.deepEqual(jsFiles.sort(), ["api.js", "auth.js", "cards.js", "main.js", "steer_core.js", "ui.js"]);

  for (const file of jsFiles) {
    const full = path.join(MOD_DIR, file);
    execFileSync(process.execPath, ["--check", full], { stdio: "pipe" });
    const rawSrc = fs.readFileSync(full, "utf8");
    const codeOnly = rawSrc.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
    assert.equal(/\b(?:setTimeout|setInterval)\s*\(/.test(codeOnly), false, `${file} must not use setTimeout/setInterval`);
    assert.equal(/\bglobalThis\b/.test(codeOnly), false, `${file} must not touch globalThis`);
    assert.equal(/\b(?:shared|setShared)\s*\(/.test(codeOnly), false, `${file} must never store/read state in shared()`);
    assert.equal(/^await\s+|^(?:const|let|var)\s+[^=\n]+=\s*await\s+/m.test(codeOnly), false, `${file} must not use top-level await`);
    assert.equal(/["']#[0-9a-fA-F]{6}["']/.test(codeOnly), false, `${file} must not hardcode #rrggbb theme colors`);
    assert.equal(/\bexec\s*\(\s*["']sh["']/.test(codeOnly), false, `${file} must not shell out to sh -c`);
    assert.equal(/\bText(?:Encoder|Decoder)\b/.test(codeOnly), false, `${file} must not use QuickJS-absent TextEncoder/TextDecoder`);
    assert.equal(/steer:action-steps:/.test(codeOnly), false, `${file} must not persist local action step checkboxes`);
    assert.equal(/\bTextView\.markdown\b/.test(codeOnly), false, `${file} must render structured context_blocks natively instead of oversized TextView.markdown`);
  }

  // Validate mod.json
  const modJson = JSON.parse(fs.readFileSync(path.join(MOD_DIR, "mod.json"), "utf8"));
  assert.equal(modJson.place, "right");
  assert.equal(modJson.size, 360);
  assert.equal(modJson.focusable, true);
  assert.equal(modJson.overlay?.kind, "window");
  assert.ok(Array.isArray(modJson.palette));
  assert.ok(modJson.palette.some((p) => p.title === "Steer — Decision Deck" && p.command === "mod.open" && p.args?.name === "steer"));

  // Validate all 28 canonical 16x16 shared SVG icons
  const expectedIcons = [
    "action-bolt", "decision-branch", "alert-triangle", "fyi-info",
    "snooze-clock", "snooze-moon", "dump-plus", "check", "copy",
    "external-link", "bookmark", "refresh", "undo", "gear",
    "chevron-right", "chevron-down", "terminal", "image", "zoom-in",
    "thumbs-up", "thumbs-down", "trash", "bell", "x",
    "provider-claude", "provider-codex", "provider-agy", "provider-jev",
  ];
  for (const name of expectedIcons) {
    const svgPath = path.join(MOD_DIR, "icons", `${name}.svg`);
    assert.ok(fs.existsSync(svgPath), `Missing icon ${name}.svg`);
    const content = fs.readFileSync(svgPath, "utf8");
    assert.match(content, /^<svg\b[^>]*viewBox="0 0 16 16"[^>]*>.*<\/svg>\s*$/s);
    assert.ok(content.includes('stroke="currentColor"'), `${name}.svg must use currentColor`);
  }

  // Validate 6-section RECIPE.md contract in exact order
  const recipe = fs.readFileSync(path.join(STEER_ROOT, "RECIPE.md"), "utf8");
  const requiredHeadings = [
    "# Steer",
    "## What you see",
    "## How it behaves",
    "## Built from",
    "## Watch out",
    "## Done when",
  ];
  let prevIdx = -1;
  for (const heading of requiredHeadings) {
    const idx = recipe.indexOf(heading);
    assert.ok(idx > prevIdx, `RECIPE.md missing or out-of-order section: ${heading}`);
    prevIdx = idx;
  }
  assert.ok(recipe.includes("![Steer](preview.png)"));
});

test("2. checking() guard short-circuits init() with zero exec/network/timers and null window()", () => {
  harness.reset();
  harness.checking = true;
  harness.windowState = null;

  let fetchCalls = 0;
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => { fetchCalls += 1; throw new Error("should not fetch during check"); };

  try {
    const cx = createMockCx();
    const mod = new SteerMod();
    mod.init({}, cx);
    assert.equal(cx.timers.length, 0, "checking() must not register timers");
    assert.equal(harness.execCalls.length, 0, "checking() must not run exec");
    assert.equal(fetchCalls, 0, "checking() must not call fetch");

    const tree = mod.render(cx);
    const text = collectText(tree).join(" ");
    assert.match(text, /Steer Decision Deck/);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("3. auth.js enforces HTTPS/loopback URL rules, full-origin keys, and zero argv secrets", async () => {
  harness.reset();

  // Valid URLs
  assert.equal(auth.validateServerUrl("https://steer.example.ts.net/").ok, true);
  assert.equal(auth.validateServerUrl("https://steer.example.ts.net/").url, "https://steer.example.ts.net");
  assert.equal(auth.validateServerUrl("http://127.0.0.1:8765").ok, true);
  assert.equal(auth.validateServerUrl("http://localhost:8765").ok, true);
  assert.equal(auth.validateServerUrl("http://[::1]:8765").ok, true);

  // Refused URLs
  assert.equal(auth.validateServerUrl("http://192.168.1.50:8765").ok, false);
  assert.equal(auth.validateServerUrl("http://steer.example.ts.net").ok, false);
  assert.equal(auth.validateServerUrl("http://100.64.0.10:8765").ok, false);
  assert.equal(auth.validateServerUrl("https://user:pass@steer.example.ts.net").ok, false);
  assert.equal(auth.validateServerUrl("file:///etc/passwd").ok, false);
  assert.equal(auth.validateServerUrl("javascript:alert(1)").ok, false);

  // Full normalized origin keys never collide across scheme, host, or port
  const kA = auth.accountKeyForUrl("https://steer.example.ts.net");
  const kAExplicit = auth.accountKeyForUrl("https://steer.example.ts.net:443/sub/path");
  const kAPort = auth.accountKeyForUrl("https://steer.example.ts.net:8443");
  const kB = auth.accountKeyForUrl("https://other.example.ts.net");
  const kLocalHttp = auth.accountKeyForUrl("http://127.0.0.1:8765");
  const kLocalHttps = auth.accountKeyForUrl("https://127.0.0.1:8765");
  assert.equal(kA, kAExplicit, "Same origin with explicit default port must map to same key");
  assert.notEqual(kA, kAPort, "Different port must produce distinct key");
  assert.notEqual(kA, kB, "Different host must produce distinct key");
  assert.notEqual(kLocalHttp, kLocalHttps, "Different scheme must produce distinct key");

  // Pure-JS UTF-8 SHA-256 matches Node crypto across ASCII, multibyte UTF-8, and emoji surrogate pairs
  for (const sample of ["", "https://steer.example.ts.net:443", "café naïve — 東京", "🚀🧭 Steer 日本語 123"]) {
    const expectedHash = crypto.createHash("sha256").update(sample, "utf8").digest("hex");
    assert.equal(auth.sha256Hex(sample), expectedHash, `sha256Hex mismatch for ${JSON.stringify(sample)}`);
  }

  // saveConfig() passes 3-arg CAS writeTextFile cleanly for both create (null) and update (prior content)
  const firstSave = await auth.saveConfig({ url: "https://steer.example.ts.net", demo: false, poll_ms: 8000 });
  assert.equal(firstSave.ok, true);
  const secondSave = await auth.saveConfig({ url: "https://steer.example.ts.net", demo: false, poll_ms: 12000 });
  assert.equal(secondSave.ok, true);
  assert.equal((await auth.loadConfig())?.poll_ms, 12000);

  // Secret scrubbing
  const secret = "tok_test_super_secret_987654321";
  assert.equal(auth.scrubSecret(`Failed with ${secret} and Bearer ${secret}`, secret), "Failed with [redacted] and Bearer [redacted]");

  // Linux keyring storage via python3 descriptor-safe stdin helper (never in argv)
  harness.windowState = { visible: true, platform: "linux" };
  let keyringStored = "";
  harness.execHandler = async (cmd, args) => {
    for (const a of args) {
      assert.equal(String(a).includes(secret), false, `Secret leaked into argv: ${cmd} ${a}`);
    }
    if (cmd === "python3" && args[1] === auth.PY_MAKE_STAGE_DIR) {
      return { code: 0, stdout: `${harness.appHomeDir}/data/steer/private/s-mock`, stderr: "" };
    }
    if (cmd === "python3" && args[1] === auth.PY_FEED_STDIN_FROM_STAGE) {
      const stagedPath = `${args[2]}/${args[3]}`;
      assert.equal(args[6], "secret-tool");
      keyringStored = harness.files.get(stagedPath) || "";
      harness.files.delete(stagedPath);
      return { code: 0, stdout: "", stderr: "" };
    }
    if (cmd === "secret-tool" && args[0] === "lookup") {
      return { code: 0, stdout: `${keyringStored}\n`, stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const savedLinux = await auth.saveToken("https://steer.example.ts.net", secret);
  assert.equal(savedLinux.ok, true);
  assert.equal(savedLinux.source, "keyring");
  assert.equal(keyringStored, secret);

  // macOS Keychain storage via python3 descriptor-safe stdin helper (never in argv)
  harness.reset();
  harness.windowState = { visible: true, platform: "macos" };
  let keychainStored = "";
  harness.execHandler = async (cmd, args) => {
    for (const a of args) {
      assert.equal(String(a).includes(secret), false, `Secret leaked into macOS argv: ${cmd} ${a}`);
    }
    if (cmd === "python3" && args[1] === auth.PY_MAKE_STAGE_DIR) {
      return { code: 0, stdout: `${harness.appHomeDir}/data/steer/private/s-mock`, stderr: "" };
    }
    if (cmd === "python3" && args[1] === auth.PY_FEED_STDIN_FROM_STAGE) {
      const stagedPath = `${args[2]}/${args[3]}`;
      assert.equal(args[6], "security");
      const line = harness.files.get(stagedPath) || "";
      const m = /-w "([^"]+)"/.exec(line);
      keychainStored = m ? m[1] : "";
      harness.files.delete(stagedPath);
      return { code: 0, stdout: "", stderr: "" };
    }
    if (cmd === "security" && args[0] === "find-generic-password") {
      return { code: 0, stdout: `${keychainStored}\n`, stderr: "" };
    }
    return { code: 0, stdout: "", stderr: "" };
  };

  const savedMac = await auth.saveToken("https://steer.example.ts.net", secret);
  assert.equal(savedMac.ok, true);
  assert.equal(savedMac.source, "keyring");
  assert.equal(keychainStored, secret);
  assert.equal(harness.sharedCalls.length, 0, "Auth must never read or write shared()");
});

test("4. api.js sends exact verified Steer routes, headers, and bodies", async () => {
  const calls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts) => {
    calls.push({ url, opts, body: opts?.body ? JSON.parse(opts.body) : null });
    return {
      ok: true,
      status: 200,
      async json() { return { ok: true, decision_id: "dec-42" }; },
    };
  };

  try {
    const client = api.createClient({ url: "https://steer.example.ts.net", token: "tok_abc123456" });
    await client.getDeck();
    await client.getItem("D12");
    await client.decide({ code: "D12", decision: "option", note: "A: Ship it", expectedRevision: 3 });
    await client.undo({ code: "D12", decisionId: "dec-42" });
    await client.parkAction({ code: "A7", parked: true });
    await client.snooze({ code: "D12", preset: "3h" });
    await client.unsnooze({ code: "D12", expectedSnoozedUntil: "2026-12-07T16:00:00Z" });
    await client.nudgeWaiting({ code: "W4" });
    await client.dismissWaiting({ code: "W4" });
    await client.requestAlertCloseout({ code: "AL1" });

    assert.equal(calls[0].url, "https://steer.example.ts.net/api/deck");
    assert.equal(calls[0].opts.headers.Authorization, "Bearer tok_abc123456");

    assert.equal(calls[1].url, "https://steer.example.ts.net/api/item/D12");

    assert.equal(calls[2].url, "https://steer.example.ts.net/api/decide");
    assert.equal(calls[2].opts.headers["Content-Type"], "application/json");
    assert.deepEqual(calls[2].body, {
      code: "D12",
      decision: "option",
      note: "A: Ship it",
      delay_seconds: 6,
      expected_revision: 3,
    });

    assert.equal(calls[3].url, "https://steer.example.ts.net/api/undo");
    assert.deepEqual(calls[3].body, { code: "D12", decision_id: "dec-42" });

    assert.equal(calls[4].url, "https://steer.example.ts.net/api/item/A7/park");
    assert.deepEqual(calls[4].body, { parked: true });

    assert.equal(calls[5].url, "https://steer.example.ts.net/api/snooze");
    assert.deepEqual(calls[5].body, { code: "D12", preset: "3h" });

    assert.equal(calls[6].url, "https://steer.example.ts.net/api/unsnooze");
    assert.deepEqual(calls[6].body, { code: "D12", expected_snoozed_until: "2026-12-07T16:00:00Z" });

    assert.equal(calls[7].url, "https://steer.example.ts.net/api/waiting/nudge");
    assert.equal(calls[8].url, "https://steer.example.ts.net/api/waiting/dismiss");
    assert.equal(calls[9].url, "https://steer.example.ts.net/api/alert-close-request");
  } finally {
    globalThis.fetch = origFetch;
  }

  globalThis.fetch = async () => ({
    ok: false,
    status: 401,
    async json() { return { error: "unauthorized" }; },
  });
  try {
    const client = api.createClient({ url: "https://steer.example.ts.net", token: "tok_bad123456" });
    await assert.rejects(
      () => client.getDeck(),
      (err) => err instanceof api.SteerApiError && err.isAuth === true && err.status === 401,
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("5. Renders all 4 primitives with strict 2-tier disclosure, numbered Detail steps (no checkboxes), My Actions, and Undo", async () => {
  harness.reset();
  const origStorage = globalThis.localStorage;
  const origFetch = globalThis.fetch;
  globalThis.localStorage = createMockLocalStorage();

  const sampleDeck = {
    config: {
      workspaces: [
        { id: "product", label: "Product" },
        { id: "ops", label: "Ops" },
      ],
    },
    items: [
      {
        code: "D10",
        kind: "question",
        owner: "product",
        target_agent: "product-orchestrator",
        subject: "Ship new onboarding flow?",
        body: "Ready for release behind a 20% flag.",
        revision_count: 2,
        options: [
          { key: "A", label: "Recommended: Roll out to 20% first", detail: "Low risk" },
          { key: "B", label: "Ship to 100% now" },
        ],
        created_at: new Date().toISOString(),
      },
      {
        code: "A20",
        kind: "action",
        owner: "ops",
        target_agent: "ops-orchestrator",
        subject: "Rotate staging webhook key",
        body: "Paste the rotated key into staging.",
        context: "### Rotate command\n```bash\nsteer-ctl rotate --env staging\n```",
        action_meta: {
          hint: "~60s",
          unblocks: "Staging webhook smoke tests",
          steps: ["Open staging dashboard", "Paste rotated secret"],
        },
        created_at: new Date().toISOString(),
      },
      {
        code: "N30",
        kind: "notice",
        owner: "product",
        subject: "Weekly digest published",
        body: "Zero regressions detected.",
        created_at: new Date().toISOString(),
      },
      {
        code: "AL40",
        kind: "alert",
        owner: "ops",
        subject: "Checkout 500 spike",
        links: [{ label: "PROJ-99", url: "https://sentry.io/issues/99" }],
        alert_meta: {
          severity: "urgent",
          events: 42,
          users: 11,
          short_id: "PROJ-99",
          breakdown: { body: "Null token on retry path." },
        },
        created_at: new Date().toISOString(),
      },
    ],
    parked_actions: [
      {
        code: "A21",
        kind: "action",
        owner: "ops",
        parked: true,
        subject: "Verify DNS TTL before cutover",
        action_meta: { hint: "5m", steps: ["Check apex record", "Confirm TTL 60s"] },
        created_at: new Date().toISOString(),
      },
    ],
    waiting: [
      {
        code: "W50",
        owner: "product",
        subject: "Re-running integration tests",
        waiting_ack: { status: "Running final suite on worker 2", sender: "product-orchestrator" },
        resolved_at: new Date().toISOString(),
      },
    ],
    snoozed: [
      {
        code: "S60",
        owner: "ops",
        subject: "Review Q4 capacity plan",
        snoozed_until: "2026-12-08T16:00:00Z",
      },
    ],
  };

  const apiPosts = [];
  harness.files.set(
    auth.configFilePath(),
    JSON.stringify({ url: "http://127.0.0.1:8765", demo: true, poll_ms: 8000 }),
  );

  globalThis.fetch = async (url, opts) => {
    if (opts?.method === "POST") {
      apiPosts.push({ url, body: JSON.parse(opts.body) });
      return { ok: true, status: 200, async json() { return { ok: true, decision_id: "dec-101" }; } };
    }
    if (url.endsWith("/api/item/A20")) {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            ...sampleDeck.items[1],
            waiting_ack: { status: "Ready for operator confirmation", sender: "ops-orchestrator" },
            thread: [
              { code: "D9", subject: "Earlier request", state: "answered" },
              { code: "A20", subject: "Rotate staging webhook key", state: "open" },
            ],
          };
        },
      };
    }
    return { ok: true, status: 200, async json() { return sampleDeck; } };
  };

  try {
    const cx = createMockCx();
    const mod = new SteerMod();
    mod.init({}, cx);
    await cx.flush();

    assert.equal(harness.badgeCalls.at(-1), "4");

    const tree = mod.render(cx);
    const fullText = collectText(tree).join(" | ");
    assert.match(fullText, /DECISION/);
    assert.match(fullText, /Rec/);
    assert.match(fullText, /ACTION/);
    assert.match(fullText, /~60s/);
    assert.match(fullText, /Unblocks:/);
    assert.match(fullText, /Staging webhook smoke tests/);
    // Strict 2-tier progressive disclosure: feed Action card shows compact cue, NOT steps or copy blocks!
    assert.match(fullText, /2 steps · Commands & details/);
    assert.equal(fullText.includes("Open staging dashboard"), false, "Action steps must live in Detail only, not feed");
    assert.equal(fullText.includes("steer-ctl rotate --env staging"), false, "Copy blocks must live in Detail only, not feed");
    assert.match(fullText, /FYI/);
    assert.match(fullText, /URGENT/);
    assert.match(fullText, /42 events · 11 users/);
    assert.match(fullText, /Null token on retry path/);
    assert.match(fullText, /Close in Sentry/);
    assert.match(fullText, /My Actions/);
    assert.match(fullText, /Verify DNS TTL before cutover/);
    assert.match(fullText, /2 steps/);
    assert.equal(fullText.includes("checked"), false, "My Actions must never render checked step counts");

    const clickableWithoutId = findNodes(tree, (n) => Boolean(n.handlers?.click) && !n.nodeId);
    assert.equal(clickableWithoutId.length, 0, "Every GPUI element with on_click must have .id(...)");

    // Open Detail view for A20 -> renders numbered steps (1, 2 — no checkboxes!), Copy blocks, waiting_ack, TextView.markdown, Thread
    mod.openDetail("A20", cx);
    await cx.flush();
    const detailTree = mod.render(cx);
    const detailText = collectText(detailTree).join(" | ");
    assert.match(detailText, /Agent update/);
    assert.match(detailText, /Ready for operator confirmation/);
    assert.match(detailText, /Open staging dashboard/);
    assert.match(detailText, /Paste rotated secret/);
    assert.match(detailText, /steer-ctl rotate --env staging/);
    assert.match(detailText, /Thread \(2\)/);
    const step0 = findNodeById(detailTree, "detail-step-A20-0");
    assert.ok(step0, "Numbered step 1 must render in Detail");
    assert.equal(step0.handlers?.click, undefined, "Numbered steps must NOT be interactive checkboxes");

    // Click Copy on Action copy block in Detail -> writes to clipboard via cx.write_to_clipboard
    const copyBtn = findNodes(detailTree, (n) => typeof n.nodeId === "string" && n.nodeId.includes("copy-A20-"))[0];
    assert.ok(copyBtn, "Copy block button must exist in Detail");
    copyBtn.handlers.click({}, cx);
    await cx.flush();
    assert.equal(cx.clipboardText, "steer-ctl rotate --env staging");

    // Structured context_blocks render natively at sidebar scale (zero TextView.markdown)
    const mdViews = findNodes(detailTree, (n) => n.tag === "TextView.markdown");
    assert.equal(mdViews.length, 0, "Context must render natively without TextView.markdown");

    mod.closeDetail(cx);
    const deckTree2 = mod.render(cx);
    const optA = findNodeById(deckTree2, "card-opt-D10-0");
    assert.ok(optA);
    optA.handlers.click({}, cx);
    await cx.flush();
    assert.equal(apiPosts[0].url, "http://127.0.0.1:8765/api/decide");
    assert.equal(apiPosts[0].body.code, "D10");
    assert.equal(apiPosts[0].body.decision, "option");
    assert.equal(apiPosts[0].body.delay_seconds, 6);
    assert.equal(apiPosts[0].body.expected_revision, 2);

    const undoTree = mod.render(cx);
    const undoBtn = findNodeById(undoTree, "steer-undo-btn");
    assert.ok(undoBtn);
    undoBtn.handlers.click({}, cx);
    await cx.flush();
    assert.equal(apiPosts[1].url, "http://127.0.0.1:8765/api/undo");
    assert.deepEqual(apiPosts[1].body, { code: "D10", decision_id: "dec-101" });
  } finally {
    globalThis.localStorage = origStorage;
    globalThis.fetch = origFetch;
  }
});

test("6. Agent-jump matching ladder focuses live terminal or space deterministically", () => {
  harness.reset();
  const liveSpaces = [
    { id: "sp-1", name: "product" },
    { id: "sp-2", name: "ops" },
  ];
  const liveAgents = [
    { address: "t1", space: "sp-1", space_name: "product", tab_name: "product-orchestrator" },
    { address: "t2", space: "sp-1", space_name: "product", tab_name: "product-proj-checkout" },
  ];

  const t1 = ui.findAgentTarget({ owner: "product", target_agent: "product-proj-checkout" }, liveAgents, liveSpaces);
  assert.deepEqual(t1, { kind: "pane", terminal: "t2", label: "product-proj-checkout" });
  ui.jumpToAgentTarget(t1);
  assert.deepEqual(harness.runCalls.at(-1), { cmd: "pane.focus", args: { terminal: "t2" } });

  const t2 = ui.findAgentTarget({ owner: "product", target_agent: "product-unknown" }, liveAgents, liveSpaces);
  assert.deepEqual(t2, { kind: "pane", terminal: "t1", label: "product-orchestrator" });

  const t3 = ui.findAgentTarget({ owner: "ops", target_agent: "ops-orchestrator" }, liveAgents, liveSpaces);
  assert.deepEqual(t3, { kind: "space", id: "sp-2", label: "ops" });
  ui.jumpToAgentTarget(t3);
  assert.deepEqual(harness.runCalls.at(-1), { cmd: "space.select", args: { id: "sp-2" } });

  assert.equal(ui.findAgentTarget({ owner: "other" }, liveAgents, liveSpaces), null);
});

test("7. window()?.visible pauses polling while hidden, resumes in render(), and close() clears badge", async () => {
  harness.reset();
  let deckFetches = 0;
  const origFetch = globalThis.fetch;

  harness.files.set(
    auth.configFilePath(),
    JSON.stringify({ url: "http://127.0.0.1:8765", demo: true, poll_ms: 8000 }),
  );
  globalThis.fetch = async () => {
    deckFetches += 1;
    return { ok: true, status: 200, async json() { return { items: [], parked_actions: [], waiting: [], snoozed: [] }; } };
  };

  try {
    const cx = createMockCx();
    const mod = new SteerMod();
    mod.init({}, cx);
    await cx.flush();
    assert.equal(deckFetches, 1);
    assert.equal(cx.timers.length, 1);
    assert.equal(cx.timers[0].ms, 8000);

    harness.windowState = { visible: false, platform: "linux" };
    cx.timers[0].fn(cx);
    await cx.flush();
    assert.equal(deckFetches, 1);
    assert.equal(mod.resumeDue, true);

    harness.windowState = { visible: true, platform: "linux" };
    mod.render(cx);
    await cx.flush();
    assert.equal(mod.resumeDue, false);
    assert.equal(deckFetches, 2);

    await mod.close(cx);
    assert.equal(mod.closed, true);
    assert.equal(harness.badgeCalls.at(-1), null);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("8. Regression (a & b): Blank-token Setup refuses new remote origin with 0 HTTP probes and reuses same origin only", async () => {
  harness.reset();
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "steer-origin-test-"));
  const origFetch = globalThis.fetch;
  const origStorage = globalThis.localStorage;
  globalThis.localStorage = createMockLocalStorage();

  const requests = [];
  const serverA = "https://server-a.example.ts.net";
  const serverB = "https://server-b.example.ts.net";
  const tokA = "tok_origin_alpha_1234567890";
  const tokLocal = "tok_local_box_only_9876543210";

  try {
    harness.realFs = true;
    harness.homeDir = tmpRoot;
    harness.appHomeDir = path.join(tmpRoot, ".config", "herdr-app");
    fs.mkdirSync(harness.appHomeDir, { recursive: true, mode: 0o700 });
    fs.chmodSync(harness.appHomeDir, 0o700);

    // Plant local ~/.local/state/desk/token (0600) — must ONLY be auto-read for loopback!
    const localStateDir = path.join(tmpRoot, ".local", "state", "desk");
    fs.mkdirSync(localStateDir, { recursive: true, mode: 0o700 });
    fs.chmodSync(localStateDir, 0o700);
    const localTokenPath = path.join(localStateDir, "token");
    fs.writeFileSync(localTokenPath, `${tokLocal}\n`, { mode: 0o600 });
    fs.chmodSync(localTokenPath, 0o600);

    // Real python3 execution for descriptor-safe custody; simulate keyring unavailable so per-origin file is used.
    harness.execHandler = async (cmd, args) => {
      if (cmd === "secret-tool" || cmd === "security") return { code: 1, stdout: "", stderr: "unavailable" };
      if (cmd === "python3" && args[1] === auth.PY_FEED_STDIN_FROM_STAGE) return { code: 127, stdout: "", stderr: "no keyring" };
      if (cmd === "python3") return runRealExec("python3", args);
      return { code: 1, stdout: "", stderr: "" };
    };

    // Save origin-bound token for serverA and save steer.json for serverA
    const savedA = await auth.saveToken(serverA, tokA);
    assert.equal(savedA.ok, true);
    assert.equal(savedA.source, "file");
    await auth.saveConfig({ url: serverA, demo: false, poll_ms: 8000 });

    // Confirm resolveToken for remote serverB AND any unconfigured loopback port returns NONE
    // (no implicit auto-discovery of ~/.local/state/desk/token for any host or loopback port!)
    const resB = await auth.resolveToken({ url: serverB, demo: false });
    assert.deepEqual(resB, { token: null, source: "none" });
    const resLoopImplicit = await auth.resolveToken({ url: "http://127.0.0.1:9999", demo: false });
    assert.deepEqual(resLoopImplicit, { token: null, source: "none" });

    // Confirm explicit token_file + matching token_origin resolves ONLY for that exact origin
    const resLoopExplicit = await auth.resolveToken({
      url: "http://127.0.0.1:8765",
      demo: false,
      token_file: "~/.local/state/desk/token",
      token_origin: "http://127.0.0.1:8765",
    });
    assert.equal(resLoopExplicit.token, tokLocal);
    assert.equal(resLoopExplicit.source, "file");
    const resLoopMismatch = await auth.resolveToken({
      url: "http://127.0.0.1:9999",
      demo: false,
      token_file: "~/.local/state/desk/token",
      token_origin: "http://127.0.0.1:8765",
    });
    assert.deepEqual(resLoopMismatch, { token: null, source: "none" });

    globalThis.fetch = async (url, opts) => {
      requests.push({ url, auth: opts?.headers?.Authorization || null });
      if (url.endsWith("/api/config")) {
        return { ok: true, status: 200, async json() { return { demo_mode: false, workspaces: [] }; } };
      }
      return { ok: true, status: 200, async json() { return { items: [], parked_actions: [], waiting: [], snoozed: [] }; } };
    };

    const cx = createMockCx();
    const mod = new SteerMod();
    mod.init({}, cx);
    await waitFor(() => requests.length >= 1);
    assert.equal(mod.config.url, serverA);
    assert.equal(requests[0].auth, `Bearer ${tokA}`);

    // (a1) Blank-token Setup with a NEW remote HTTPS URL (serverB) MUST refuse with 0 HTTP probes!
    const countBefore = requests.length;
    mod.showSetup = true;
    mod.setupUrlInput.set_value(serverB);
    mod.setupTokenInput.set_value("");
    mod.handleSaveSetup(cx);
    await waitFor(() => mod.savingSetup === false);
    assert.equal(mod.setupError, "Enter a bearer token for this server.");
    assert.equal(requests.length, countBefore, "Zero HTTP requests may be sent to a new remote origin with blank token");
    assert.equal(mod.showSetup, true);

    // (a2) Blank-token Setup with a NEW loopback port (http://127.0.0.1:9999) MUST ALSO refuse
    // with 0 HTTP probes and NEVER send ~/.local/state/desk/token!
    mod.setupError = "";
    mod.setupUrlInput.set_value("http://127.0.0.1:9999");
    mod.setupTokenInput.set_value("");
    mod.handleSaveSetup(cx);
    await waitFor(() => mod.savingSetup === false);
    assert.equal(mod.setupError, "Enter a bearer token for this server.");
    assert.equal(requests.length, countBefore, "Zero HTTP requests may be sent to an unconfigured loopback port with blank token");
    assert.equal(mod.showSetup, true);

    // (b) Blank-token Setup with the SAME already-configured origin (serverA) reuses serverA's token cleanly!
    mod.setupUrlInput.set_value(serverA);
    mod.setupTokenInput.set_value("");
    mod.handleSaveSetup(cx);
    await waitFor(() => mod.showSetup === false);
    assert.equal(mod.setupError, "");
    const probeCall = requests.slice(countBefore).find((r) => r.url === `${serverA}/api/config`);
    assert.ok(probeCall, "Same-origin blank-token setup must probe /api/config");
    assert.equal(probeCall.auth, `Bearer ${tokA}`);
  } finally {
    globalThis.fetch = origFetch;
    globalThis.localStorage = origStorage;
    fs.rmSync(tmpRoot, { recursive: true, force: true });
  }
});

test("9. Regression (c & d): Real python3 descriptor-safe token read & write reject symlinks and loose modes", async () => {
  harness.reset();
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "steer-custody-test-"));
  try {
    harness.realFs = true;
    harness.homeDir = tmpRoot;
    harness.appHomeDir = path.join(tmpRoot, ".config", "herdr-app");
    fs.mkdirSync(harness.appHomeDir, { recursive: true, mode: 0o700 });
    fs.chmodSync(harness.appHomeDir, 0o700);

    harness.execHandler = async (cmd, args) => {
      if (cmd === "secret-tool" || cmd === "security") return { code: 1, stdout: "", stderr: "unavailable" };
      if (cmd === "python3" && args[1] === auth.PY_FEED_STDIN_FROM_STAGE) return { code: 127, stdout: "", stderr: "no keyring" };
      if (cmd === "python3") return runRealExec("python3", args);
      return { code: 1, stdout: "", stderr: "" };
    };

    const safeDir = path.join(tmpRoot, "safe-dir");
    fs.mkdirSync(safeDir, { mode: 0o700 });
    fs.chmodSync(safeDir, 0o700);

    // (c1) Valid 0600 file inside 0700 dir -> reads cleanly
    const goodPath = path.join(safeDir, "good.token");
    fs.writeFileSync(goodPath, "tok_valid_descriptor_12345\n", { mode: 0o600 });
    fs.chmodSync(goodPath, 0o600);
    assert.equal(await auth.readTokenFile(goodPath), "tok_valid_descriptor_12345");

    // (c2) World-readable 0644 file -> REFUSED (returns null)
    const loosePath = path.join(safeDir, "loose.token");
    fs.writeFileSync(loosePath, "tok_loose_0644_12345\n", { mode: 0o644 });
    fs.chmodSync(loosePath, 0o644);
    assert.equal(await auth.readTokenFile(loosePath), null, "0644 token file must be rejected");

    // (c3) Group-readable 0640 file -> REFUSED (returns null)
    const grpPath = path.join(safeDir, "group.token");
    fs.writeFileSync(grpPath, "tok_group_0640_12345\n", { mode: 0o640 });
    fs.chmodSync(grpPath, 0o640);
    assert.equal(await auth.readTokenFile(grpPath), null, "0640 token file must be rejected");

    // (c4) Symlink pointing to valid 0600 file -> REFUSED (O_NOFOLLOW)
    const symPath = path.join(safeDir, "link.token");
    fs.symlinkSync(goodPath, symPath);
    assert.equal(await auth.readTokenFile(symPath), null, "Symlink token file must be rejected");

    // (c5) Oversize (>4096 bytes) 0600 file -> REFUSED
    const bigPath = path.join(safeDir, "big.token");
    fs.writeFileSync(bigPath, "a".repeat(5000), { mode: 0o600 });
    fs.chmodSync(bigPath, 0o600);
    assert.equal(await auth.readTokenFile(bigPath), null, "Oversize token file must be rejected");

    // (d1) Descriptor-safe saveToken writes exact 0600 file inside 0700 dir & cleans up mkdtemp
    const urlOne = "https://one.example.ts.net";
    const tokOne = "tok_written_safely_0600_xyz";
    const saved = await auth.saveToken(urlOne, tokOne);
    assert.equal(saved.ok, true);
    assert.equal(saved.source, "file");

    const tokDirStat = fs.statSync(auth.tokenDirPath());
    assert.equal(tokDirStat.mode & 0o777, 0o700, "Token dir must have exact 0700 permissions");
    const tokFileStat = fs.lstatSync(saved.path);
    assert.equal(tokFileStat.isFile(), true);
    assert.equal(tokFileStat.isSymbolicLink(), false);
    assert.equal(tokFileStat.mode & 0o777, 0o600, "Token file must have exact 0600 permissions");
    assert.equal(await auth.readTokenFile(saved.path), tokOne);

    const privDir = path.join(harness.appHomeDir, "data", "steer", "private");
    assert.deepEqual(fs.readdirSync(privDir), [], "mkdtemp staging dir must be removed after token install");

    // (d2) Plant a symlink at target token path -> saveToken MUST refuse and leave victim untouched!
    const urlTwo = "https://two.example.ts.net";
    const victimPath = path.join(tmpRoot, "victim.txt");
    fs.writeFileSync(victimPath, "ORIGINAL_UNTOUCHED", "utf8");
    const targetTwoPath = auth.perOriginTokenFilePath(urlTwo);
    fs.symlinkSync(victimPath, targetTwoPath);

    const refused = await auth.saveToken(urlTwo, "tok_should_never_overwrite_victim");
    assert.equal(refused.ok, false, "Planted symlink at target token path must fail closed");
    assert.equal(fs.readFileSync(victimPath, "utf8"), "ORIGINAL_UNTOUCHED", "Symlink target must remain untouched");
    assert.equal(fs.lstatSync(targetTwoPath).isSymbolicLink(), true, "Planted symlink must not be followed");
    assert.deepEqual(fs.readdirSync(privDir), [], "mkdtemp staging dir must be cleaned up even on failure");
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true });
  }
});

test("10. Regression (e): Clipboard fallback stages descriptor-safely via python3 and cleans up mkdtemp dir", async () => {
  harness.reset();
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "steer-clip-test-"));
  try {
    harness.realFs = true;
    harness.homeDir = tmpRoot;
    harness.appHomeDir = path.join(tmpRoot, ".config", "herdr-app");
    fs.mkdirSync(harness.appHomeDir, { recursive: true, mode: 0o700 });
    fs.chmodSync(harness.appHomeDir, 0o700);

    // Create a mock `wl-copy` binary on PATH that verifies the staged file is already unlinked
    // and records exact stdin bytes to a capture file.
    const binDir = path.join(tmpRoot, "bin");
    fs.mkdirSync(binDir, { mode: 0o700 });
    const capturePath = path.join(tmpRoot, "captured-clip.txt");
    const wlCopyPath = path.join(binDir, "wl-copy");
    fs.writeFileSync(
      wlCopyPath,
      `#!/usr/bin/env python3\nimport sys\nopen(${JSON.stringify(capturePath)}, "wb").write(sys.stdin.buffer.read())\n`,
      { mode: 0o700 },
    );
    fs.chmodSync(wlCopyPath, 0o700);

    harness.windowState = { visible: true, platform: "linux" };
    harness.execHandler = async (cmd, args) => {
      assert.equal(cmd, "python3", "Clipboard fallback must invoke python3 directly (zero shell)");
      for (const a of args) {
        assert.equal(String(a).includes("steer-ctl rotate --secret-test"), false, "Clipboard text must never appear in argv");
      }
      return runRealExec("python3", args, { PATH: `${binDir}:${process.env.PATH || ""}` });
    };

    // Call copyToClipboard with cx=null to exercise the OS clipboard fallback path.
    const ok = await ui.copyToClipboard("steer-ctl rotate --secret-test", null);
    assert.equal(ok, true);
    assert.equal(fs.readFileSync(capturePath, "utf8"), "steer-ctl rotate --secret-test");

    const privDir = path.join(harness.appHomeDir, "data", "steer", "private");
    assert.deepEqual(fs.readdirSync(privDir), [], "Clipboard mkdtemp staging dir must be removed in finally");
  } finally {
    fs.rmSync(tmpRoot, { recursive: true, force: true });
  }
});

test("11. Detail renders structured context_blocks natively with zero duplicate fenced code blocks and quote Copy buttons", () => {
  harness.reset();
  const copiedCalls = [];
  const fakeView = {
    copiedKey: "",
    busyCode: "",
    replyOpenCode: "",
    snoozeOpenCode: "",
    handleCopy(key, text) { copiedCalls.push({ key, text }); },
    closeDetail() {},
    handleDecide() {},
    handleParkAction() {},
    openReply() {},
    toggleSnooze() {},
  };
  const theme = harness.themeTokens;

  // Case A: fenced code block + quote + list + heading inside item.context (pre-parsed context_blocks OR fallback)
  const snippet = "steer-ctl verify --env staging --once";
  const draftQuote = "Approved — proceed with the 20% canary rollout.";
  const item = {
    code: "OS99",
    kind: "action",
    owner: "ops",
    subject: "Verify staging webhook",
    body: "Confirm the webhook endpoint and run the check.",
    action_meta: { unblocks: "Staging smoke runs", hint: "~60s", steps: ["Open settings", "Run check"] },
    copy_blocks: [{ label: "BASH", lang: "bash", code: snippet }],
    context: [
      "## Verification",
      "Run this command once:",
      "- Check exit code 0",
      "- Confirm status ok",
      "```bash",
      snippet,
      "```",
      "## Suggested reply",
      `> ${draftQuote}`,
    ].join("\n"),
  };

  const detailTree = cards.renderDetailView(fakeView, theme, item, { workspaces: [] });
  const textList = collectText(detailTree);
  const fullText = textList.join("\n");

  // Regression check: fenced code block inside item.context MUST appear EXACTLY ONCE (never duplicated!)
  const occurrences = fullText.split(snippet).length - 1;
  assert.equal(occurrences, 1, `Expected context code snippet once, found ${occurrences}`);
  assert.ok(fullText.includes("Verification"), "Heading rendered natively");
  assert.ok(fullText.includes("Check exit code 0"), "Unordered list rendered natively");
  assert.ok(fullText.includes("Draft reply"), "Quote callout header rendered");
  assert.ok(fullText.includes(draftQuote), "Quote callout text rendered");

  // Inline Copy buttons exist on BOTH code block and quote callout
  const codeCopyBtn = findNodes(detailTree, (n) => typeof n.nodeId === "string" && n.nodeId.includes("detail-ctx-copy-OS99-"))[0];
  const quoteCopyBtn = findNodes(detailTree, (n) => typeof n.nodeId === "string" && n.nodeId.includes("detail-ctx-quote-copy-OS99-"))[0];
  assert.ok(codeCopyBtn && typeof codeCopyBtn.handlers.click === "function", "Code block has inline Copy button");
  assert.ok(quoteCopyBtn && typeof quoteCopyBtn.handlers.click === "function", "Quote callout has inline Copy button");
  codeCopyBtn.handlers.click({}, {});
  quoteCopyBtn.handlers.click({}, {});
  assert.equal(copiedCalls.length, 2);
  assert.equal(copiedCalls[0].text, snippet);
  assert.equal(copiedCalls[1].text, draftQuote);

  // Case B: fenced code block ONLY in item.body (not in item.context) still renders ONCE with Copy button
  const bodySnippet = "echo body-only-check";
  const bodyOnlyItem = {
    code: "OS100",
    kind: "question",
    owner: "ops",
    subject: "Run body-only snippet?",
    body: `Please run:\n\`\`\`bash\n${bodySnippet}\n\`\`\``,
    context: "",
  };
  const bodyTree = cards.renderDetailView(fakeView, theme, bodyOnlyItem, { workspaces: [] });
  const bodyText = collectText(bodyTree).join("\n");
  assert.equal(bodyText.split(bodySnippet).length - 1, 1, "Body-only code snippet renders exactly once");

  // Case C (D179): Closed card renders first-person "You replied" receipt without raw "steer: " prefix
  const deliveredItem = {
    code: "OS101",
    kind: "question",
    owner: "ops",
    status: "delivered",
    subject: "Keep docs unified?",
    body: "Body text.",
    reply_text: "steer: Keep everything unified with zero redundant docs.",
    resolved_at: new Date().toISOString(),
    thread: [
      { code: "OS100", subject: "Earlier note", state: "answered", reply: "steer: Sounds good." },
      { code: "OS101", subject: "Keep docs unified?", state: "answered", reply: "steer: Keep everything unified." },
    ],
  };
  const receiptTree = cards.renderDetailView(fakeView, theme, deliveredItem, { workspaces: [] });
  const receiptText = collectText(receiptTree).join("\n");
  assert.ok(receiptText.includes("You replied"), "Receipt must attribute reply to You");
  assert.ok(receiptText.includes("✓ Delivered"), "Receipt must show secondary delivery status");
  assert.ok(receiptText.includes("Keep everything unified with zero redundant docs."), "Receipt must show clean human text");
  assert.equal(/\bsteer:\s/i.test(receiptText), false, "Raw 'steer: ' wire prefix must never leak in receipt or thread");
});
