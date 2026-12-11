// D496: every PWA action that reaches someone at once (an agent, a team, the server's files) and that Steer can
// simply not send yet waits in ONE shared 6s Undo window, undo.js scheduleUndoable (Catch me up has its own file,
// tests/test_catchup_feedback.mjs). For each: a tap sends nothing, Undo sends nothing and puts the page back,
// the window closing sends exactly once, and a sign-in change inside the window drops it unsent and silently.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(import.meta.dirname, "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const flush = async (n = 6) => { for (let i = 0; i < n; i += 1) await new Promise((r) => setImmediate(r)); };

function classList(init = []) {
  const s = new Set(init);
  return { add: (...c) => c.forEach((x) => s.add(x)), remove: (...c) => c.forEach((x) => s.delete(x)), contains: (c) => s.has(c), toggle() {} };
}

// The real undo.js + offline.js (its sign-in generation) with a fake #toast and hand-run timers.
function harness(files, globals = {}, answer = () => ({ ok: true, status: 200, body: { ok: true } })) {
  const sent = [];
  const toasts = [];
  const timers = new Map();
  let nextTimer = 1;
  let undoBtn = null;
  let undoMsg = "";
  const toastEl = {
    classList: classList(),
    replaceChildren() { undoBtn = null; undoMsg = ""; },
    appendChild(c) { if (c.className === "toast-undo") undoBtn = c; if (c.className === "toast-msg") undoMsg = c.textContent; },
    setAttribute() {},
  };
  const ctx = vm.createContext({
    console, URL, JSON, Math, Date, Set, Map, Number, String, Array, Object, Promise, Error, encodeURIComponent,
    setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, { fn, ms }); return id; },
    clearTimeout: (id) => { timers.delete(id); },
    navigator: { onLine: true },
    window: { SteerCore: core, addEventListener() {} },
    document: {
      getElementById: (id) => (id === "toast" ? toastEl : null),
      querySelector: () => null,
      querySelectorAll: () => [],
      createElement: (tag) => ({ tag, className: "", textContent: "", style: { setProperty() {} }, setAttribute() {}, appendChild() {} }),
    },
    steerReadOnly: () => false,
    triggerHaptic() {},
    ownerName: (o) => ({ product: "Product", ops: "Ops" }[o] || o),
    fetch: async (url, opts = {}) => {
      sent.push({ url, method: opts.method || "GET", body: opts.body ? JSON.parse(opts.body) : null, keepalive: opts.keepalive });
      const a = answer(url, opts);
      return { ok: a.ok, status: a.status, json: async () => a.body, text: async () => JSON.stringify(a.body) };
    },
    ...globals,
  });
  for (const f of ["offline.js", "undo.js", ...files]) vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  ctx.toast = (m) => { toasts.push(m); toastEl.classList.remove("has-undo"); };
  return {
    ctx, sent, toasts,
    get undoBtn() { return undoBtn; },
    get undoMsg() { return undoMsg; },
    get undoShowing() { return toastEl.classList.contains("has-undo"); },
    async closeWindow() {
      for (const [id, t] of [...timers]) if (t.ms === 6000) { timers.delete(id); t.fn(); }
      await flush();
    },
    async undo() { undoBtn.onclick(); await flush(); },
    signOut() { vm.runInContext("offlineAuthGeneration += 1", ctx); },
    pending: () => vm.runInContext("_pendingUndoables.size", ctx),
  };
}

const only = (h, method) => h.sent.filter((s) => s.method === method);

test("the shared helper: a sign-in change drops the commit AND a late Undo, calling only onDrop", async () => {
  for (const late of ["commit", "undo"]) {
    const h = harness([]);
    const seen = [];
    h.ctx.scheduleUndoable("Something", { onCommit: () => seen.push("commit"), onUndo: () => seen.push("undo"), onDrop: () => seen.push("drop") });
    h.signOut();
    if (late === "undo") await h.undo();
    await h.closeWindow();
    assert.deepEqual(seen, ["drop"], late);
    assert.equal(h.pending(), 0, late);
  }
  const h = harness([]);
  const seen = [];
  h.ctx.scheduleUndoable("Something", { onCommit: () => seen.push("commit"), onUndo: () => seen.push("undo") });
  await h.closeWindow();
  await h.closeWindow();
  assert.deepEqual(seen, ["commit"], "same sign-in: commits exactly once");
  assert.equal(vm.runInContext("undoBarShowing()", h.ctx), false);
});

test("Ask agent to close in Sentry: waits 6s, Undo sends nothing and gives the button back", async () => {
  const button = () => ({ disabled: false, textContent: "Ask agent to close in Sentry", classList: classList() });
  const h = harness(["system.js"], {}, () => ({ ok: true, status: 200, body: { short_id: "OPS-1", target_agent: "ops-pm" } }));
  const btn = button();
  h.ctx.requestSentryCloseout("A1", btn, "ops");
  assert.equal(h.sent.length, 0);
  assert.equal(h.undoMsg, "Asking Ops to close A1 in Sentry");
  assert.equal(btn.disabled, true);
  await h.undo();
  await h.closeWindow();
  assert.equal(h.sent.length, 0, "Undo: nothing sent");
  assert.deepEqual([btn.disabled, btn.textContent], [false, "Ask agent to close in Sentry"]);

  const btn2 = button();
  h.ctx.requestSentryCloseout("A1", btn2, "ops");
  await h.closeWindow();
  assert.deepEqual(h.sent.map((s) => [s.url, s.body, s.keepalive]), [["/api/alert-close-request", { code: "A1", owner: "ops" }, true]]);
  assert.equal(btn2.textContent, "Closeout requested ✓");
  assert.equal(h.toasts.at(-1), "Asked ops-pm to close OPS-1 in Sentry");

  const h2 = harness(["system.js"]);
  const btn3 = button();
  h2.ctx.requestSentryCloseout("A1", btn3, "ops");
  h2.signOut();
  await h2.closeWindow();
  assert.equal(h2.sent.length, 0, "never sent under another sign-in");
  assert.equal(h2.toasts.length, 0);
});

function fixResendPage(h) {
  const listeners = {};
  const els = {
    fixResendBtn: { setAttribute() {} },
    fixResendConfirm: { hidden: true, isConnected: true, addEventListener: (type, fn) => { listeners[type] = fn; } },
    fixResendNote: { value: "  wrong file  ", disabled: false, focus() {} },
    fixResendSend: { disabled: false },
  };
  h.ctx.document.getElementById = (id) => els[id] || (id === "toast" ? h.toastEl : null);
  return { els, submit: () => listeners.submit({ preventDefault() {} }) };
}

test("Flag to team + Tools: waits 6s, Undo sends nothing and leaves the note editable", async () => {
  const h = harness(["api.js"], { closeDetail() { h.closed += 1; }, loadState: async () => {} },
    () => ({ ok: true, status: 200, body: { ok: true, tools_notified: true } }));
  h.closed = 0;
  const realToast = h.ctx.document.getElementById("toast");
  h.toastEl = realToast;
  const page = fixResendPage(h);
  h.ctx.bindFixResend({ code: "PS1", owner: "product" });
  page.submit();
  assert.equal(h.sent.length, 0);
  assert.equal(h.undoMsg, "Flagging to Product + Tools");
  assert.deepEqual([page.els.fixResendSend.disabled, page.els.fixResendNote.disabled], [true, true]);
  await h.undo();
  await h.closeWindow();
  assert.equal(h.sent.length, 0, "Undo: nothing sent");
  assert.deepEqual([page.els.fixResendSend.disabled, page.els.fixResendNote.disabled, page.els.fixResendNote.value], [false, false, "  wrong file  "]);
  assert.equal(h.closed, 0);

  page.submit();
  await h.closeWindow();
  assert.deepEqual(h.sent.map((s) => [s.url, s.body, s.keepalive]), [["/api/card/fix-resend", { code: "PS1", note: "wrong file" }, true]]);
  assert.equal(h.toasts.at(-1), "Flagged to Product + Tools");
  assert.equal(h.closed, 1);

  const h2 = harness(["api.js"], { closeDetail() {}, loadState: async () => {} });
  h2.toastEl = h2.ctx.document.getElementById("toast");
  const page2 = fixResendPage(h2);
  h2.ctx.bindFixResend({ code: "PS1", owner: "product" });
  page2.submit();
  h2.signOut();
  await h2.closeWindow();
  assert.equal(h2.sent.length, 0, "never sent under another sign-in");
});

test("Hide from Waiting: waits 6s, Undo keeps the item with nothing sent", async () => {
  const globals = { waitingItems: [{ code: "PS1", delivery_status: "delivered" }], viewEpoch: 0, closeDetail() { globals.closed += 1; }, closed: 0, loadState: async () => {} };
  const h = harness(["api.js"], globals);
  const btn = { disabled: false, hidden: false };
  vm.runInContext("waitingItems = [{ code: 'PS1', delivery_status: 'delivered' }]; viewEpoch = 0;", h.ctx);
  h.ctx.closeDetail = () => { globals.closed += 1; };
  h.ctx.dismissWaiting(btn, "PS1");
  assert.equal(h.sent.length, 0);
  assert.equal(h.undoMsg, "Hiding from Waiting");
  assert.equal(btn.disabled, true);
  await h.undo();
  await h.closeWindow();
  assert.equal(h.sent.length, 0, "Undo: nothing sent");
  assert.equal(btn.disabled, false);

  h.ctx.dismissWaiting(btn, "PS1");
  await h.closeWindow();
  assert.deepEqual(h.sent.map((s) => [s.url, s.body, s.keepalive]), [["/api/waiting/dismiss", { code: "PS1" }, true]]);
  assert.equal(h.toasts.at(-1), "Hidden from Waiting");
  assert.equal(globals.closed, 1);
});

test("Retry a stuck message: waits 6s, Undo puts the rows back with nothing re-sent", async () => {
  const HELD = [{ id: 41, owner: "ops", subject: "a", attempts: 1 }, { id: 43, owner: "ops", subject: "b", attempts: 1 }];
  const h = harness(["stuck_deliveries.js"], { renderSystemPage() {}, refreshSystemDot: () => new Promise(() => {}) },
    () => ({ ok: true, status: 200, body: { ok: true, count: 2 } }));
  vm.runInContext(`var lastSystemData = ${JSON.stringify({ held_deliveries: HELD })};`, h.ctx);
  const rows = () => JSON.parse(vm.runInContext("JSON.stringify(lastSystemData.held_deliveries.map(r => r.id))", h.ctx));
  const first = h.ctx.runStuckAction("retry-all");
  assert.equal(h.sent.length, 0);
  assert.equal(h.undoMsg, "Retrying 2 messages");
  assert.deepEqual(rows(), [], "the rows leave at once");
  assert.equal(await h.ctx.runStuckAction("retry-all"), false, "a second tap inside the window is dropped");
  await h.undo();
  assert.equal(await first, false);
  await h.closeWindow();
  assert.equal(h.sent.length, 0, "Undo: nothing re-sent");
  assert.deepEqual(rows(), [41, 43], "Undo: the rows are back");
  assert.equal(vm.runInContext("stuckBusy.size", h.ctx), 0);

  const one = h.ctx.runStuckAction("retry", "41");
  await h.closeWindow();
  assert.equal(await one, true);
  assert.deepEqual(h.sent.map((s) => [s.url, s.keepalive]), [["/api/deliveries/41/retry", true]]);
  assert.deepEqual(rows(), [43]);

  const fail = harness(["stuck_deliveries.js"], { renderSystemPage() {}, refreshSystemDot: () => new Promise(() => {}) },
    () => ({ ok: false, status: 500, body: { error: "busy" } }));
  vm.runInContext(`var lastSystemData = ${JSON.stringify({ held_deliveries: HELD })};`, fail.ctx);
  const p = fail.ctx.runStuckAction("retry", "41");
  await fail.closeWindow();
  assert.equal(await p, false);
  assert.deepEqual(JSON.parse(vm.runInContext("JSON.stringify(lastSystemData.held_deliveries.map(r => r.id))", fail.ctx)), [41, 43], "a failed retry keeps its row");
  assert.equal(fail.toasts.at(-1), "Couldn't retry: busy");
});

test("Remove a Mix photo: it leaves the strip at once, Undo puts it back with nothing deleted", async () => {
  const A = "a".repeat(24), B = "b".repeat(24);
  const h = harness(["mix_photos.js", "mix_photo_remove.js"], {}, () => ({ ok: true, status: 200, body: { ok: true } }));
  vm.runInContext(`mixPhotos = [{ id: "${A}" }, { id: "${B}" }]; currentMixPhotoId = "${A}";`, h.ctx);
  const ids = () => JSON.parse(vm.runInContext("JSON.stringify(mixPhotos.map(p => p.id))", h.ctx));
  const first = h.ctx.deleteMixPhoto(A);
  assert.equal(h.sent.length, 0);
  assert.equal(h.undoMsg, "Photo removed");
  assert.deepEqual(ids(), [B]);
  await h.undo();
  assert.equal(await first, false);
  await h.closeWindow();
  assert.equal(h.sent.length, 0, "Undo: nothing deleted");
  assert.deepEqual(ids(), [A, B], "Undo: back in its place");

  const second = h.ctx.deleteMixPhoto(A);
  await h.closeWindow();
  assert.equal(await second, true);
  assert.deepEqual(only(h, "DELETE").map((s) => [s.url, s.keepalive]), [[`/api/photos/${A}`, true]]);
  assert.deepEqual(ids(), [B]);

  const h2 = harness(["mix_photos.js", "mix_photo_remove.js"]);
  vm.runInContext(`mixPhotos = [{ id: "${A}" }];`, h2.ctx);
  const dropped = h2.ctx.deleteMixPhoto(A);
  h2.signOut();
  await h2.closeWindow();
  assert.equal(await dropped, false);
  assert.equal(h2.sent.length, 0, "never deleted under another sign-in");
  assert.equal(vm.runInContext("mixPhotoDeleting.size", h2.ctx), 0);
});

test("Hide a Balance card: it leaves at once, Undo puts it back in rotation with no vote sent", async () => {
  const h = harness([], {
    balanceSheetCardId: "bal-7", BALANCE_REASONS: ["preachy"], balanceReason: "preachy", balanceSuppressed: new Set(),
    closeBalanceSheet() {}, isFamilyCardShown: () => true, renderEmptyFamilyCard() { h.renders += 1; },
  });
  h.renders = 0;
  const votes = [];
  h.ctx.postBalanceVote = async (body) => { votes.push(body); return h.answer; };
  h.ctx.document.getElementById = ((orig) => (id) => (id === "balNote" ? { value: "  too much\n" } : orig(id)))(h.ctx.document.getElementById);
  vm.runInContext(read("static/js/app.js").match(/\nfunction submitBalanceDownvote\(\) \{[\s\S]*?\n}\n/)[0], h.ctx);
  h.answer = "ok";
  h.ctx.submitBalanceDownvote();
  assert.equal(h.undoMsg, "Card hidden");
  assert.equal(h.ctx.balanceSuppressed.has("bal-7"), true, "hidden at once");
  await h.undo();
  await h.closeWindow();
  assert.deepEqual(votes, [], "Undo: no vote sent");
  assert.equal(h.ctx.balanceSuppressed.has("bal-7"), false, "Undo: back in rotation");

  h.ctx.submitBalanceDownvote();
  await h.closeWindow();
  assert.deepEqual(JSON.parse(JSON.stringify(votes)), [{ card_id: "bal-7", vote: "down", reason: "preachy", note: "too much" }]);
  assert.equal(h.ctx.balanceSuppressed.has("bal-7"), true);
  assert.deepEqual(h.toasts, [], "a saved vote needs no second note");

  h.answer = "refused";
  h.ctx.submitBalanceDownvote();
  await h.closeWindow();
  assert.equal(h.ctx.balanceSuppressed.has("bal-7"), false, "a refused note hides nothing");
  assert.equal(h.toasts.at(-1), "Not saved — that note looked like a secret");
});
