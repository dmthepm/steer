// Tap anything in the PWA: ONE contextual composer (context_composer.js), the inline stuck-deliveries list
// (stuck_deliveries.js) and the quiet cross-card `>_` in Card Detail. Triggers carry kind / id in data-*
// only, sends go through POST /api/dump with a validated context_ref and the 6s Undo, and every in-flight
// key is released the moment its POST settles.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const WS = [
  { id: "ops", label: "System", letter: "O", kind: "system" },
  { id: "product", label: "Product", letter: "P", kind: "workspace" },
];
const SOLO = [{ id: "ops", label: "Ops", letter: "O", kind: "workspace" }];

const HELD = [
  { id: 41, code: "PS12", owner: "product", subject_preview: "Ship the <b>copy</b>", reason: "Sending failed", attempts: 3, age_s: 7200, status: "held" },
  { id: 43, code: "", owner: "ops", subject_preview: "Rotate the drive", reason: "Sending failed", attempts: 1, age_s: 30, status: "failed" },
  { id: "x9", owner: "ops", subject_preview: "bad id", attempts: 5 },
];

function el(id) {
  return { id, innerHTML: "", dataset: {}, style: {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, querySelectorAll: () => [], setAttribute() {} };
}

function load(workspaces = WS, extra = {}) {
  const els = new Map();
  const labels = Object.fromEntries(workspaces.map((w) => [w.id, w.label]));
  const log = { dumps: [], undos: [], toasts: [], posts: [], loads: 0, renders: 0 };
  const ctx = {
    console, URL, JSON, Intl, Date, Math, Promise, Set, Map, setTimeout: () => 0, clearTimeout() {},
    CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {} },
    navigator: { onLine: true },
    localStorage: { getItem: () => null, setItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: { getElementById: (id) => els.get(id) || els.set(id, el(id)).get(id), querySelector: () => null, querySelectorAll: () => [], addEventListener() {} },
    WORKSPACE_LIST: workspaces, WORKSPACE_ENRICHMENT: {}, OWNER_LABELS: labels, pulseTeams: {},
    ownerName: (o) => labels[o] || o,
    parkedActionItems: [], waitingItems: [], snoozedItems: [], allItems: [], activeOwner: "all", sortDir: "newest",
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/, DUMP_SUBJECT_SENTINEL: "operator-dump", UNDO_WINDOW_MS: 6000, UNDO_WINDOW_SECONDS: 6,
    catchupButtonHtml: () => "", triggerHaptic() {},
    postDump: async (payload) => { log.dumps.push(payload); return { status: "routed", undo_codes: ["OS1"], undo_token: "tok" }; },
    showUndoToast: (summary, onUndo, ms) => { log.undos.push({ summary, onUndo, ms }); return 1; },
    undoServerDump: async () => {},
    loadState: () => { log.loads += 1; return new Promise(() => {}); },
    refreshSystemDot: () => new Promise(() => {}),
    isDeviceOffline: () => false,
    isFetchNetworkError: (e) => e && e.name === "TypeError",
    fetch: async (url, opts) => {
      log.posts.push({ url, body: JSON.parse(opts.body || "{}") });
      if (url.endsWith("/dismiss") || url.endsWith("/dismiss-all")) {
        return { status: 200, ok: true, json: async () => ({ ok: true, ids: url.endsWith("-all") ? [41, 43] : [41], undo_token: "dt" }) };
      }
      if (url.includes("/9999/")) return { status: 404, ok: false, json: async () => ({ error: "not stuck" }) };
      return { status: 200, ok: true, json: async () => ({ ok: true, count: 2 }) };
    },
    ...extra,
  };
  vm.createContext(ctx);
  for (const f of ["owner_chip.js", "ui_helpers.js", "deck.js", "system.js", "routines.js", "playbooks.js", "setup_rows.js", "stuck_deliveries.js", "context_composer.js"]) {
    vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  }
  ctx.toast = (msg) => log.toasts.push(msg);
  ctx.renderSystemPage = () => { log.renders += 1; };
  vm.runInContext(`lastSystemData = ${JSON.stringify({ held_deliveries: HELD })};`, ctx);
  return { ctx, els, log };
}

test("new scripts are allowlisted and load after setup_rows.js, before the app boot", () => {
  const html = read("static/index.html");
  const assets = read("static_assets.py");
  for (const f of ["stuck_deliveries.js", "context_composer.js"]) {
    assert.ok(html.includes(`/static/js/${f}`), f);
    assert.ok(assets.includes(`/static/js/${f}`), f);
    assert.ok(html.indexOf("/static/js/setup_rows.js") < html.indexOf(`/static/js/${f}`), f);
    assert.ok(html.indexOf(`/static/js/${f}`) < html.indexOf("/static/js/app.js"), f);
    const src = read(`static/js/${f}`);
    assert.doesNotMatch(src, /onclick="/, `${f}: listeners and data-* only, never inline onclick`);
    assert.ok(Buffer.byteLength(src) <= 24000, `${f} stays inside the new-file budget`);
  }
});

test("composerPillHtml renders the ↳ context pill with a close button and keeps text escaped", () => {
  const { ctx } = load();
  const html = ctx.composerPillHtml({ id: "x", sendId: "y", placeholder: "Tell Ops…", label: "Note", ctx: { label: "Swap <100%>", removable: true } });
  assert.match(html, /<span class="composer-ctx"><span class="ctx-pill" tabindex="-1">↳ <span class="ctx-pill-label">Swap &lt;100%&gt;<\/span>/);
  assert.match(html, /<button class="ctx-x" type="button" data-ctx-x aria-label="Close composer">×<\/button>/);
  const plain = ctx.composerPillHtml({ id: "x", sendId: "y", placeholder: "p", label: "l" });
  assert.doesNotMatch(plain, /ctx-pill/);
});

test("nav >_ appears on other teams' cards only, with 2+ workspaces and a valid code", () => {
  const { ctx } = load();
  const btn = ctx.navSystemButtonHtml({ code: "PS1", owner: "product" });
  assert.match(btn, /^<button class="nav-sys" type="button" data-ctx-kind="card" data-ctx-id="PS1" data-ctx-owner="ops" data-ctx-label="PS1 · Product"/);
  assert.match(btn, /aria-label="Ask System about PS1"/);
  assert.match(btn, /<span aria-hidden="true">&gt;_<\/span><\/button>$/);
  assert.equal(ctx.navSystemButtonHtml({ code: "OS1", owner: "ops" }), "", "hidden on System cards");
  assert.equal(ctx.navSystemButtonHtml({ code: "ps1", owner: "product" }), "", "invalid code");
  assert.equal(ctx.navSystemButtonHtml(null), "");
  const solo = load(SOLO);
  assert.equal(solo.ctx.navSystemButtonHtml({ code: "PS1", owner: "product" }), "", "hidden on 1-workspace installs");
});

test("stuck list: folded by default, then rows with Retry / Dismiss and Ask… only at 2+ attempts", () => {
  const { ctx } = load();
  assert.equal(ctx.stuckDeliveriesHtml(), "");
  const pill = ctx.stuckAlertPillHtml({ text: "2 messages couldn't be delivered", level: "warn" });
  assert.match(pill, /<button class="sys-alert-pill is-tappable is-stuck" type="button" data-stuck-toggle\s+aria-expanded="false" aria-controls="sysStuckList">/);
  vm.runInContext("stuckOpen = true;", ctx);
  const html = ctx.stuckDeliveriesHtml();
  assert.equal((html.match(/class="stuck-row"/g) || []).length, 2, "rows with a bad id are dropped");
  assert.match(html, /Ship the &lt;b&gt;copy&lt;\/b&gt;/, "subjects are escaped");
  assert.equal((html.match(/data-stuck-act="retry"/g) || []).length, 2);
  assert.equal((html.match(/data-stuck-act="dismiss"/g) || []).length, 2);
  assert.match(html, /data-stuck-act="retry-all"[^>]*>Retry all</);
  assert.match(html, /data-stuck-act="dismiss-all"[^>]*>Dismiss all</);
  const asks = [...html.matchAll(/data-ctx-kind="outbox" data-ctx-id="(\d+)"/g)].map((m) => m[1]);
  assert.deepEqual(asks, ["41"], "Ask System… only on the row that failed 2+ times");
  assert.match(html, />Ask System…<\/button>/);
  assert.match(html, /<span class="stuck-age">2h ago<\/span>/);
});

test("stuck Retry / Dismiss: one POST per id, guard released, Dismiss offers a 6s Undo", async () => {
  const { ctx, log } = load();
  vm.runInContext("stuckOpen = true;", ctx);
  const first = ctx.runStuckAction("retry", "41");
  assert.equal(await ctx.runStuckAction("retry", "41"), false, "a second tap while in flight is dropped");
  assert.equal(await first, true);
  assert.equal(vm.runInContext("stuckBusy.size", ctx), 0);
  assert.deepEqual(log.posts.map((p) => p.url), ["/api/deliveries/41/retry"]);
  assert.equal(await ctx.runStuckAction("retry", "41; drop"), false, "ids are digits only");
  await ctx.runStuckAction("dismiss", "43");
  assert.equal(log.posts.at(-1).url, "/api/deliveries/43/dismiss");
  assert.equal(log.undos.length, 1);
  assert.equal(log.undos[0].ms, 6000);
  await log.undos[0].onUndo();
  assert.deepEqual(log.posts.at(-1), { url: "/api/deliveries/41/undismiss", body: { undo_token: "dt" } });
  assert.equal(await ctx.runStuckAction("retry", "9999"), true, "404 means someone already handled it");
  assert.equal(await ctx.runStuckAction("explode", ""), false);
});

test("composer send carries a validated context_ref to the dock's owner with the 6s Undo", async () => {
  const { ctx, log } = load();
  const dock = { querySelector: () => null };
  vm.runInContext(`ctxComposer = { ref: { kind: "tile", id: "swap" }, owner: "ops", label: "Swap 100%", level: "crit", starters: [], dock: ${"__DOCK__"} };`.replace("__DOCK__", "globalThis.__dock"), Object.assign(ctx, { __dock: dock }));
  const sending = vm.runInContext(`_ctxSend("Audit swap", { fromStarter: true })`, ctx);
  assert.equal(vm.runInContext("ctxBusy.size", ctx), 1);
  await sending;
  assert.equal(vm.runInContext("ctxBusy.size", ctx), 0, "guard released when the POST settles");
  assert.deepEqual(JSON.parse(JSON.stringify(log.dumps)), [{ text: "Audit swap", owner: "ops", delay_seconds: 6, context_ref: { kind: "tile", id: "swap" } }]);
  assert.equal(log.undos[0].summary, "Sent to System ✓");
  assert.equal(log.undos[0].ms, 6000);
});

test("Live triggers: vitals rows, alert pills, setup slots and Teams Ask… carry kind / id in data-* only", () => {
  const sys = read("static/js/system.js");
  const setup = read("static/js/setup_rows.js");
  assert.match(sys, /<button class="vital is-\$\{[^}]+\}" type="button" data-ctx-kind="tile"/);
  assert.match(sys, /data-ctx-kind="needs"/);
  assert.match(sys, /data-ctx-kind="team"/);
  assert.match(setup, /data-ctx-kind="setup"/);
  for (const f of ["static/js/settings.js"]) {
    if (fs.existsSync(path.join(ROOT, f))) assert.doesNotMatch(read(f), /data-ctx-kind/, "Settings stays untouched");
  }
  const detail = read("static/js/detail.js");
  assert.ok(detail.indexOf("navSystemButtonHtml") < detail.indexOf("nav-snooze"), "`>_` sits left of Snooze");
});

test("CSS: ctx-dock and stuck list live in components.css with reduced-motion fallbacks, no dvh on overlays", () => {
  const css = read("static/css/components.css");
  const themes = read("static/css/themes.css");
  assert.doesNotMatch(themes, /ctx-|stuck-|nav-sys/, "themes.css stays palette-only");
  assert.match(css, /\.ctx-dock \{[^}]*animation: ctx-rise/);
  const rm = css.slice(css.indexOf("@keyframes ctx-rise"));
  assert.match(rm, /@media \(prefers-reduced-motion: reduce\) \{\s*\.ctx-dock \{ animation: ctx-fade/);
  assert.match(css, /\.nav-sys \{[^}]*width: 30px; height: 30px;[^}]*border: 0;[^}]*background: transparent; color: var\(--muted\)/);
  assert.match(css, /\.nav-sys::before \{ content: ""; position: absolute; inset: -7px; \}/, "44px hit area");
  assert.match(css, /@container \(max-width: 124px\) \{\s*\.nav-snooze \.snooze-lbl \{ display: none; \}/);
  assert.match(css, /\.stuck-age \{ font-variant-numeric: lining-nums tabular-nums; \}/);
  assert.doesNotMatch(css.slice(css.indexOf("/* Tap anything")), /100dvh/);
});
