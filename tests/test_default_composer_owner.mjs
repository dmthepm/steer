import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import * as core from "../shared/steer_core.js";

const read = f => fs.readFileSync(new URL(`../static/js/${f}.js`, import.meta.url), "utf8");
const ws = [
  { id: "product", label: "Product" },
  { id: "ops", label: "System", kind: "system" },
  { id: "personal", label: "Personal" },
];
function node(id) {
  const classes = new Set();
  return { id, value: "", dataset: {}, style: {}, innerHTML: "", focus() {}, blur() {},
    classList: { toggle(c, on) { on ? classes.add(c) : classes.delete(c); }, contains: c => classes.has(c), remove: c => classes.delete(c) } };
}
function boot({ offline = false, deferredCore = false, realPost = false } = {}) {
  const els = Object.fromEntries(["dumpInput", "dumpBtn", "composer", "dumpQuickTags"].map(id => [id, node(id)]));
  const pills = ws.map(w => Object.assign(node(w.id), { dataset: { owner: w.id } }));
  const log = { posts: [], undo: null };
  const ctx = { console, Set, Map, URL, Date, Promise, UNDO_WINDOW_SECONDS: 12, UNDO_WINDOW_MS: 12000, __STEER_BOOT_CONFIG__: { workspaces: ws },
    document: { getElementById: id => els[id] || null, querySelectorAll: s => s === ".qtag" ? pills : [] },
    localStorage: { getItem() { return null; }, setItem() {} },
    triggerHaptic() {}, toast() {}, makeIdempotencyKey: () => "example-key-001", setTimeout() {},
    isDeviceOffline: () => offline, renderOfflineStrip() {},
    linkIsDown: () => ctx.isDeviceOffline(), noteLinkDown() {}, wakeLink: () => false, SEND_LIMIT_MS: 8000, // link.js
    fetchWithin: (url, opts) => ctx.fetch(url, opts),
    queueOfflineAction: async p => { log.posts.push(p.payload); return { id: "entry" }; },
    cancelOfflineOutboxEntry: async () => true,
    showUndoToast: (_label, cb) => { log.undo = cb; },
    loadState: async () => ctx.applyClientConfig({ workspaces: ws }),
    // The server's Undo answer (desk_d.undo_dumps): only undone for exactly the asked codes counts (D477).
    fetch: async () => ({ ok: true, text: async () => JSON.stringify({ code: "O1", codes: ["O1"], undone: true }) }),
  };
  ctx.window = ctx;
  if (!deferredCore) ctx.SteerCore = core;
  vm.createContext(ctx);
  for (const f of ["owner_chip", "state", "image_files", "ui_helpers", "dump_delivery", "api"]) vm.runInContext(read(f), ctx);
  vm.runInContext("steerOpenConfirmed = true;", ctx); // past its sign-in check (D441): the composer is live
  // Exercise the actual pill handlers without the rest of app.js's page event wiring.
  const app = read("app");
  vm.runInContext(`const dumpInput = document.getElementById("dumpInput");\n${app.slice(app.indexOf("function bindQuickTagButtons()"), app.indexOf('if ("serviceWorker" in navigator)'))}`, ctx);
  ctx.syncComposer();
  if (!realPost) ctx.postDump = async p => { log.posts.push(p); return { ...receipt, routes: [{ ...receipt.routes[0], owner: p.owner || "product" }], undo_codes: ["O1"], undo_token: "token" }; };
  ctx.loadState = async () => ctx.applyClientConfig({ workspaces: ws });
  ctx.renderDumpAttachments = () => {};
  ctx.formatDumpUndoSummary = () => "Thought sent";
  const owner = () => vm.runInContext("selectedDumpOwner", ctx);
  return { ctx, els, pills, log, owner };
}

test("shared default prefers a valid workspace, then System, then a single workspace", () => {
  assert.equal(core.defaultComposerOwner(ws), "ops");
  assert.equal(core.defaultComposerOwner(ws, "product"), "product");
  assert.equal(core.defaultComposerOwner(ws, "missing"), "ops");
  assert.equal(core.defaultComposerOwner([{ id: "product" }]), "product");
  assert.equal(core.defaultComposerOwner(ws.filter(w => !w.kind)), "");
  for (const invalid of [[], null, [{ id: "../invalid" }], [null]]) assert.equal(core.defaultComposerOwner(invalid), "");
});

test("PWA boot defaults System; empty Send stays quiet; switch and explicit Auto survive polling", () => {
  const { ctx, els, pills, owner } = boot({ deferredCore: true });
  ctx.SteerCore = core;
  ctx.applyClientConfig({ workspaces: ws });
  assert.equal(owner(), "ops");
  assert.equal(els.dumpInput.placeholder, "Tell System…");
  assert.equal(els.dumpBtn.classList.contains("ready"), false);
  assert.equal(els.composer.classList.contains("has-text"), true, "keeps the selected target row visible");
  assert.equal(pills[1].classList.contains("selected"), true);
  pills[0].onclick();
  assert.equal(owner(), "product");
  assert.equal(els.dumpInput.placeholder, "Tell Product…");
  ctx.applyClientConfig({ workspaces: ws });
  assert.equal(owner(), "product");
  pills[1].onclick();
  pills[1].onclick();
  assert.equal(owner(), null);
  ctx.applyClientConfig({ workspaces: ws });
  assert.equal(owner(), null);
  assert.equal(els.dumpInput.placeholder, "Brain dump or quick note…");
  assert.equal(els.dumpBtn.classList.contains("ready"), false);
  assert.ok(pills.every(p => !p.classList.contains("selected")));
});

for (const offline of [false, true]) test(`PWA ${offline ? "offline" : "server"} send resets System; Undo restores explicit Auto through config refresh`, async () => {
  const { ctx, els, pills, log, owner } = boot({ offline });
  pills[1].onclick();
  els.dumpInput.value = "A new thought";
  ctx.syncComposer();
  assert.equal(els.dumpBtn.classList.contains("ready"), true);
  await ctx.submitDump();
  assert.equal(log.posts.length, 1);
  assert.equal(log.posts[0].owner, undefined);
  assert.equal(owner(), "ops");
  assert.equal(els.dumpInput.value, "");
  assert.equal(els.dumpInput.placeholder, "Tell System…");
  assert.equal(els.dumpBtn.classList.contains("ready"), false);
  assert.equal(vm.runInContext("dumpOwnerUserSet", ctx), false);
  await log.undo();
  assert.equal(owner(), null);
  assert.equal(els.dumpInput.value, "A new thought");
  ctx.applyClientConfig({ workspaces: ws });
  assert.equal(owner(), null);
  assert.equal(vm.runInContext("dumpOwnerUserSet", ctx), true);
});

test("PWA prefill overrides the untouched System default and survives background config refresh", async () => {
  const { ctx, els, log, owner } = boot();
  ctx.document.querySelector = () => null;
  ctx.CSS = { escape: s => s };
  vm.runInContext(read("system"), ctx);
  ctx.closeSystemPage = () => {};
  ctx.steerFromTile(null, "product", "Routine release review: ");
  assert.equal(owner(), "product");
  assert.equal(els.dumpInput.value, "Routine release review: ");
  ctx.applyClientConfig({ workspaces: ws });
  assert.equal(owner(), "product");
  await ctx.submitDump();
  assert.equal(log.posts[0].owner, "product");
  assert.equal(owner(), "ops");
});

test("PWA typed workspace prefix overrides untouched implicit System default only; explicit pill mismatch still sends owner", async () => {
  const { ctx, els, pills, log, owner } = boot();
  assert.equal(owner(), "ops");
  assert.equal(vm.runInContext("dumpOwnerUserSet", ctx), false);

  // 1. Untouched implicit System + valid typed workspace prefix -> omit payload.owner so server routes by prefix.
  els.dumpInput.value = "product: ship billing fix";
  await ctx.submitDump();
  assert.equal(log.posts.length, 1);
  assert.equal(log.posts[0].owner, undefined, "implicit default must not collide with typed workspace prefix");
  assert.equal(log.posts[0].text, "product: ship billing fix");
  assert.equal(owner(), "ops");

  // 1b. Online Undo after untouched implicit System + typed prefix preserves untouched state so resend still omits owner.
  await log.undo();
  assert.equal(owner(), "ops");
  assert.equal(vm.runInContext("dumpOwnerUserSet", ctx), false, "online Undo must preserve untouched implicit default");
  assert.equal(els.dumpInput.value, "product: ship billing fix");
  await ctx.submitDump();
  assert.equal(log.posts.length, 2);
  assert.equal(log.posts[1].owner, undefined, "resend after online Undo must still let typed prefix win");
  assert.equal(log.posts[1].text, "product: ship billing fix");

  // 2. Display label that is NOT an id or alias does NOT drop implicit System; configured alias DOES.
  const wsAlias = [
    { id: "product", label: "Widgets", aliases: ["prod"] },
    { id: "ops", label: "System", kind: "system", aliases: ["sys"] },
  ];
  ctx.loadState = async () => ctx.applyClientConfig({ workspaces: wsAlias });
  ctx.applyClientConfig({ workspaces: wsAlias });
  els.dumpInput.value = "Widgets: check inventory";
  await ctx.submitDump();
  assert.equal(log.posts.length, 3);
  assert.equal(log.posts[2].owner, "ops", "label-only prefix must not drop implicit System default");
  assert.equal(log.posts[2].text, "ops: Widgets: check inventory");
  els.dumpInput.value = "prod: check inventory";
  await ctx.submitDump();
  assert.equal(log.posts.length, 4);
  assert.equal(log.posts[3].owner, undefined, "configured alias prefix must override untouched System default");
  assert.equal(log.posts[3].text, "prod: check inventory");

  // 3. Explicitly picked Product pill + mismatched ops prefix -> STILL sends payload.owner="product" so server rejects mismatch.
  pills[0].onclick();
  assert.equal(owner(), "product");
  assert.equal(vm.runInContext("dumpOwnerUserSet", ctx), true);
  els.dumpInput.value = "ops: check backups";
  await ctx.submitDump();
  assert.equal(log.posts.length, 5);
  assert.equal(log.posts[4].owner, "product", "explicit user-picked owner must be sent for server mismatch rejection");
  assert.equal(log.posts[4].text, "ops: check backups");
});

test("Home keeps the selected team and draft until a real dump response confirms it", async () => {
  const { ctx, els, pills, owner } = boot({ realPost: true });
  const warnings = [];
  ctx.toast = msg => warnings.push(msg);
  pills[0].onclick();
  els.dumpInput.value = "Check the release";
  for (const [status, body] of [[200, "<html>"], [200, 'null'], [200, '{"status":"unknown"}'], [503, "{}"]]) {
    ctx.fetch = async () => ({ ok: status === 200, status, text: async () => body });
    await ctx.submitDump();
    assert.equal(els.dumpInput.value, "Check the release");
    assert.equal(owner(), "product");
    assert.match(warnings.pop(), /not confirmed|HTTP 503/i);
    assert.equal(els.dumpBtn.disabled, false);
  }
});

for (const offline of [false, true]) test(`A slow ${offline ? "outbox write" : "POST"} cannot clear a newer draft`, async () => {
  const { ctx, els, pills, owner } = boot({ offline });
  pills[0].onclick();
  els.dumpInput.value = "Check the release";
  let finish;
  ctx[offline ? "queueOfflineAction" : "postDump"] = () => new Promise(resolve => { finish = resolve; });
  const send = ctx.submitDump();
  els.dumpInput.value = "Check the other build";
  finish(offline ? { id: 1 } : { ...receipt, undo_codes: ["A1"], undo_token: "test" });
  await send;
  assert.equal(els.dumpInput.value, "Check the other build");
  assert.equal(owner(), "product");
});

const receipt = { status: "routed", rowid: -7, routes: [{ action: "route", owner: "product", code: "D9" }] };
test("Home retries the same ambiguous POST with one key and requires a negative inbound id and real route", async () => {
  const { ctx, els, pills } = boot({ realPost: true });
  let key = 0;
  const keys = [];
  ctx.makeIdempotencyKey = () => `draft-attempt-${++key}`;
  pills[0].onclick();
  els.dumpInput.value = "Schedule the review";
  for (const body of [{ status: "routed" }, { ...receipt, rowid: 7 }, { ...receipt, rowid: -1.2 },
                      { ...receipt, routes: [] }, { ...receipt, routes: [{}] }, { ...receipt, status: "unknown" }]) {
    ctx.fetch = async (_, opts) => {
      keys.push(opts.headers["X-Idempotency-Key"]);
      return { ok: true, text: async () => JSON.stringify(body) };
    };
    await ctx.submitDump();
    assert.equal(els.dumpInput.value, "Schedule the review");
  }
  assert.deepEqual([...new Set(keys)], ["draft-attempt-1"]);
  els.dumpInput.value += " on Friday";
  await ctx.submitDump();
  assert.equal(keys.at(-1), "draft-attempt-2");
  ctx.fetch = async (_, opts) => {
    assert.equal(opts.headers["X-Idempotency-Key"], "draft-attempt-2");
    return { ok: true, text: async () => JSON.stringify(receipt) };
  };
  await ctx.submitDump();
  assert.equal(els.dumpInput.value, "");
});

for (const offline of [false, true]) test(`A file reading during ${offline ? "enqueue" : "POST"} and a later edit survive completion and Undo`, async () => {
  const { ctx, els, pills, log, owner } = boot({ offline });
  pills[0].onclick();
  els.dumpInput.value = "Review this";
  let finish, readFile;
  ctx[offline ? "queueOfflineAction" : "postDump"] = () => new Promise(resolve => { finish = resolve; });
  ctx.FileReader = class { readAsDataURL() { readFile = () => { this.result = "data:text/plain;base64,eA=="; this.onload(); }; } };
  const send = ctx.submitDump();
  const file = ctx.addDumpFiles([{ name: "check.txt", size: 1, type: "text/plain" }]);
  await Promise.resolve();
  finish(offline ? { id: 1 } : { ...receipt, undo_codes: ["O1"], undo_token: "test" });
  await send;
  readFile();
  await file;
  assert.equal(vm.runInContext("dumpAttachments[0]?.name", ctx), "check.txt");
  assert.equal(owner(), "product");
  els.dumpInput.value = "Newer words";
  await log.undo();
  assert.equal(els.dumpInput.value, "Newer words");
  assert.equal(vm.runInContext("dumpAttachments[0]?.name", ctx), "check.txt");
});

test("Home Undo does not replace a draft started after success", async () => {
  const { ctx, els, log } = boot();
  els.dumpInput.value = "First";
  await ctx.submitDump();
  els.dumpInput.value = "Second";
  await log.undo();
  assert.equal(els.dumpInput.value, "Second");
});

test("Home keeps the original dispatch time and key when an ambiguous send later queues offline", async () => {
  const { ctx, els } = boot();
  let dispatched, queued;
  ctx.postDump = async (_, files, key) => { dispatched = key; return { status: "routed" }; };
  els.dumpInput.value = "Review this";
  const now = Date.now();
  ctx.Date = { now: () => now };
  await ctx.submitDump();
  ctx.isDeviceOffline = () => true;
  ctx.Date.now = () => now + 60000;
  ctx.queueOfflineAction = async row => { queued = row; return { id: 1 }; };
  await ctx.submitDump();
  assert.equal(queued.first_dispatch_at, now);
  assert.equal(queued.idempotency_key, dispatched);
  assert.equal(els.dumpInput.value, "");
});

test("Auto requires a saved clarification before clearing the draft", async () => {
  const { ctx, els, pills } = boot();
  pills[1].onclick();
  els.dumpInput.value = "Who handles this?";
  const answer = { status: "needs_clarify", rowid: -2, route_method: "clarify", routes: [] };
  ctx.postDump = async () => answer;
  await ctx.submitDump();
  assert.equal(els.dumpInput.value, "Who handles this?");
  answer.clarify_code = "OS2";
  await ctx.submitDump();
  assert.equal(els.dumpInput.value, "");
});

test("An unconfirmed Home attempt retains its original deadline across pages and releases it on edit", async () => {
  const store = new Map();
  const storage = { getItem: k => store.get(k) ?? null, setItem: (k,v) => store.set(k,v), removeItem: k => store.delete(k) };
  const first = Date.now(), keys = [];
  function page(now) {
    const {ctx, els} = boot();
    ctx.localStorage = storage;
    ctx.Date = { now: () => now };
    ctx.makeIdempotencyKey = () => "attempt-" + now;
    ctx.postDump = async (_, files, key) => { keys.push(key); return {status:"routed"}; };
    els.dumpInput.value = storage.getItem("desk_dump_draft_v1") || "Review the release";
    ctx.syncComposer();
    return {ctx, els};
  }
  await page(first).ctx.submitDump();
  await page(first + 86400000).ctx.submitDump();
  const later = page(first + 7 * 86400000);
  await later.ctx.submitDump();
  assert.deepEqual(keys, ["attempt-" + first, "attempt-" + first]);
  assert.equal(later.els.dumpInput.value, "Review the release");
  later.els.dumpInput.value += " tomorrow";
  later.ctx.syncComposer();
  await later.ctx.submitDump();
  assert.equal(keys.length, 3);
  assert.notEqual(keys[2], keys[0]);
});

for (const during of ["fingerprint", "response"]) test(`Home rejects a shared session switch during the ${during}`, async () => {
  const { ctx, els } = boot();
  let shared = "5e55aaaaaaaaaaaa", release, started;
  const pending = new Promise(resolve => { release = resolve; });
  const reached = new Promise(resolve => { started = resolve; });
  ctx.localStorage.getItem = key => key === "steer_session_v1" ? shared : null;
  ctx.rememberSession(shared);
  ctx.crypto = { subtle: {} };
  ctx.homeFingerprint = async () => {
    if (during === "fingerprint") { started(); await pending; }
    return "payload";
  };
  let posts = 0;
  ctx.postDump = async () => {
    posts++;
    started();
    await pending;
    return { ...receipt, routes: [{ ...receipt.routes[0], owner: "ops" }] };
  };
  els.dumpInput.value = "Review the build";
  const sending = ctx.submitDump();
  await reached;
  shared = "5e55bbbbbbbbbbbb";
  release();
  await sending;
  assert.equal(posts, during === "fingerprint" ? 0 : 1);
  assert.equal(els.dumpInput.value, "Review the build");
});

test("Missing or different files need a choice and exact reattachment recovers the key and deadline", async () => {
  const store = new Map(), keys = [], warnings = [];
  let n = 0;
  function page(accept = false) {
    const {ctx, els, pills} = boot();
    ctx.localStorage = {getItem: k => store.get(k) ?? null, setItem: (k,v) => store.set(k,v), removeItem: k => store.delete(k)};
    ctx.crypto = globalThis.crypto;
    ctx.TextEncoder = TextEncoder;
    ctx.makeIdempotencyKey = () => "file-attempt-" + (++n);
    ctx.postDump = async (_, files, key) => { keys.push(key); return { status: "routed" }; };
    ctx.confirm = msg => { warnings.push(msg); return accept; };
    els.dumpInput.value = ctx.localStorage.getItem("desk_dump_draft_v1") || "Review the report";
    pills[0].onclick();
    ctx.syncComposer();
    return ctx;
  }
  const send = async (ctx, data) => {
    vm.runInContext(`dumpAttachments = ${data ? JSON.stringify([{ name:"note.txt", mime:"text/plain", data_b64:data }]) : "[]"}`, ctx);
    await ctx.submitDump();
  };
  const original = page();
  await send(original, "eA==");
  const saved = original.savedHomeAttempt();
  assert.ok(saved.first > 0);
  assert.equal(JSON.stringify(saved).includes("eA=="), false);
  const again = page();
  await send(again);
  await send(again, "eQ==");
  assert.equal(keys.length, 1);
  assert.equal(warnings.length, 2);
  assert.match(warnings[0], /file/i);
  await send(again, "eA==");
  assert.deepEqual(keys, [saved.key, saved.key]);
  assert.equal(again.savedHomeAttempt().first, saved.first);
  await send(page(true));
  assert.equal(keys.length, 3);
  assert.notEqual(keys[2], saved.key);
});

test("Home sends a long dump whole; past the limit nothing is sent and the draft stays", async () => {
  const { ctx, els, log } = boot();
  const toasts = [];
  ctx.toast = msg => toasts.push(msg);
  const over = "b".repeat(32250);
  els.dumpInput.value = over;
  await ctx.submitDump();
  assert.equal(log.posts.length, 0);
  assert.equal(els.dumpInput.value, over);
  assert.match(toasts.at(-1), /^Not sent: 250 characters over the 32,000 limit/);
  const whole = `${"thought ".repeat(3990)}END`;
  els.dumpInput.value = whole;
  await ctx.submitDump();
  assert.equal(log.posts.length, 1);
  assert.ok(log.posts[0].text.endsWith(whole));
});
