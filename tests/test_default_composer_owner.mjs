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
function boot({ offline = false, deferredCore = false } = {}) {
  const els = Object.fromEntries(["dumpInput", "dumpBtn", "composer", "dumpQuickTags"].map(id => [id, node(id)]));
  const pills = ws.map(w => Object.assign(node(w.id), { dataset: { owner: w.id } }));
  const log = { posts: [], undo: null };
  const ctx = { console, Set, Map, URL, Date, Promise, UNDO_WINDOW_SECONDS: 6, UNDO_WINDOW_MS: 6000, __STEER_BOOT_CONFIG__: { workspaces: ws },
    document: { getElementById: id => els[id] || null, querySelectorAll: s => s === ".qtag" ? pills : [] },
    localStorage: { getItem() { return null; }, setItem() {} },
    triggerHaptic() {}, toast() {}, setTimeout() {},
    isDeviceOffline: () => offline, renderOfflineStrip() {},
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
  for (const f of ["owner_chip", "state", "ui_helpers", "api"]) vm.runInContext(read(f), ctx);
  vm.runInContext("steerOpenConfirmed = true;", ctx); // past its sign-in check (D441): the composer is live
  // Exercise the actual pill handlers without the rest of app.js's page event wiring.
  const app = read("app");
  vm.runInContext(`const dumpInput = document.getElementById("dumpInput");\n${app.slice(app.indexOf("function bindQuickTagButtons()"), app.indexOf('if ("serviceWorker" in navigator)'))}`, ctx);
  ctx.syncComposer();
  ctx.postDump = async p => { log.posts.push(p); return { status: "routed", undo_codes: ["O1"], undo_token: "token", routes: [] }; };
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
