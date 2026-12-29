// D496: every PWA action that reaches someone at once (an agent, a team, the server's files) and that Steer can
// simply not send yet waits in ONE shared 12s Undo window, undo.js scheduleUndoable (Catch me up has its own file,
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

// Steer's own acknowledgement for each deferred endpoint (what deck_pwa.py answers on success, D496 r3).
function steerAck(url, opts = {}) {
  const body = opts.body ? JSON.parse(opts.body) : {};
  const ok = (b) => ({ ok: true, status: 200, body: b });
  if (url === "/api/waiting/dismiss") return ok({ code: body.code, dismissed: true });
  if (["/api/card/fix-resend", "/api/alert-close-request", "/api/waiting/nudge"].includes(url)) return ok({ code: body.code });
  let m = url.match(/^\/api\/photos\/(\w+)$/);
  if (m) return ok({ ok: true, deleted: m[1], count: 0 });
  m = url.match(/^\/api\/deliveries\/(\d+)\/retry$/);
  if (m) return ok({ ok: true, id: Number(m[1]), status: "queued" });
  if (url === "/api/deliveries/retry-all") return ok({ ok: true, count: (body.ids || []).length });
  return ok({ ok: true });
}

const SESSION_SRC = read("static/js/api.js").match(/\nlet steerSession = ""[\s\S]*?\nfunction rememberSession[\s\S]*?\n}\n/)[0];

// The real undo.js + offline.js (its sign-in generation) with a fake #toast and hand-run timers.
function harness(files, globals = {}, answer = steerAck) {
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
      // a.html: a non-JSON body (a proxy page, a login page) that a 200 can carry.
      return { ok: a.ok, status: a.status, json: async () => { if (a.html) throw new SyntaxError("Unexpected token <"); return a.body; },
        text: async () => a.html || JSON.stringify(a.body) };
    },
    ...globals,
  });
  const store = new Map();  // the device's shared storage, as every tab sees it
  ctx.localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) };
  Object.assign(ctx, { STEER_AUTH_EPOCH_KEY: "steer_auth_epoch", STEER_SESSION_KEY: "steer_session_v1" });
  for (const f of ["offline.js", "link.js", "undo.js", ...files]) vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  // The production session helpers (api.js), and a normal page: its confirmed session A is the device's.
  if (!files.includes("api.js")) vm.runInContext(SESSION_SRC, ctx, { filename: "api.js#session" });
  vm.runInContext("rememberSession('A')", ctx);
  ctx.toast = (m) => { toasts.push(m); toastEl.classList.remove("has-undo"); };
  return {
    ctx, sent, toasts,
    get undoBtn() { return undoBtn; },
    get undoMsg() { return undoMsg; },
    get undoShowing() { return toastEl.classList.contains("has-undo"); },
    async closeWindow() {
      for (const [id, t] of [...timers]) if (t.ms === 12000) { timers.delete(id); t.fn(); }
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

test("Security D496 #1: the helper re-checks the sign-in right before dispatch and hands live() to the commit", async () => {
  const h = harness([]);
  const seen = [];
  h.ctx.scheduleUndoable("Something", { onCommit: (live) => seen.push(["commit", live()]), onDrop: () => seen.push(["drop"]) });
  vm.runInContext("[..._pendingUndoables.values()][0].commit()", h.ctx);  // the timer fired; dispatch is queued
  h.signOut();
  await flush();
  assert.deepEqual(seen, [["drop"]], "no dispatch after the change");
  const ok = harness([]);
  let live = null;
  ok.ctx.scheduleUndoable("Something", { onCommit: (l) => { live = l; } });
  await ok.closeWindow();
  assert.equal(live(), true);
  ok.signOut();
  assert.equal(live(), false, "the commit can tell its answer arrived after a change");
});

test("Security D496 #1: closeout, Hide from Waiting and Balance answers heard after a sign-in change touch nothing", async () => {
  const held = (h) => { let r; h.ctx.fetch = (url, opts) => { h.sent.push({ url }); return new Promise((res) => { r = res; }); }; return (a) => r(a); };
  const reply = { ok: false, status: 500, json: async () => ({ error: "x" }), text: async () => "{\"error\":\"x\"}" };

  const c = harness(["system.js"]);
  const btn = { disabled: false, textContent: "Ask agent to close in Sentry", classList: classList() };
  const answerC = held(c);
  c.ctx.requestSentryCloseout("A1", btn, "ops");
  await c.closeWindow();
  c.signOut();
  answerC(reply);
  await flush();
  assert.equal(c.sent.length, 1);
  assert.deepEqual([c.toasts.length, btn.disabled, btn.textContent], [0, true, "Requesting…"], "closeout: no restore, no note");

  const w = harness(["api.js"], { closeDetail() { w.closed = true; }, loadState: async () => { w.loaded = true; } });
  vm.runInContext("waitingItems = [{ code: 'PS1', delivery_status: 'delivered' }]; viewEpoch = 0;", w.ctx);
  const wbtn = { disabled: false };
  const answerW = held(w);
  w.ctx.dismissWaiting(wbtn, "PS1");
  await w.closeWindow();
  w.signOut();
  answerW({ ok: true, status: 200 });
  await flush();
  assert.deepEqual([w.toasts.length, Boolean(w.closed), Boolean(w.loaded)], [0, false, false], "hide: no note, no close, no reload");

  const b = harness([], {
    balanceSheetCardId: "bal-7", BALANCE_REASONS: [], balanceReason: "", balanceSuppressed: new Set(),
    closeBalanceSheet() {}, isFamilyCardShown: () => true, renderEmptyFamilyCard() {},
  });
  let vote;
  b.ctx.postBalanceVote = () => new Promise((r) => { vote = r; });
  vm.runInContext(read("static/js/app.js").match(/\nfunction submitBalanceDownvote\(\) \{[\s\S]*?\n}\n/)[0], b.ctx);
  b.ctx.submitBalanceDownvote();
  await b.closeWindow();
  b.signOut();
  vote("refused");
  await flush();
  assert.deepEqual([b.toasts.length, b.ctx.balanceSuppressed.has("bal-7")], [0, true], "balance: no note, nothing put back");
});

test("Ask agent to close in Sentry: waits 12s, Undo sends nothing and gives the button back", async () => {
  const button = () => ({ disabled: false, textContent: "Ask agent to close in Sentry", classList: classList() });
  const h = harness(["system.js"], {}, () => ({ ok: true, status: 200, body: { code: "A1", short_id: "OPS-1", target_agent: "ops-pm" } }));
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

test("Flag to team + Tools: waits 12s, Undo sends nothing and leaves the note editable", async () => {
  const h = harness(["api.js"], { closeDetail() { h.closed += 1; }, loadState: async () => {} },
    () => ({ ok: true, status: 200, body: { code: "PS1", tools_notified: true } }));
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

test("Hide from Waiting: waits 12s, Undo keeps the item with nothing sent", async () => {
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

const HELD = [{ id: 41, owner: "ops", subject: "a", attempts: 1 }, { id: 43, owner: "ops", subject: "b", attempts: 1 }];
const stuckHarness = (answer) => {
  const h = harness(["stuck_deliveries.js"], { renderSystemPage() {}, refreshSystemDot: () => new Promise(() => {}) }, answer);
  h.poll = (rows) => vm.runInContext(`var lastSystemData = ${JSON.stringify({ held_deliveries: rows })};`, h.ctx);
  h.poll(HELD);
  h.rows = () => JSON.parse(vm.runInContext("JSON.stringify(_stuckRows().map(r => r.id))", h.ctx));
  return h;
};

test("Retry a stuck message: waits 12s, Undo puts the rows back with nothing re-sent", async () => {
  const h = stuckHarness(steerAck);
  const first = h.ctx.runStuckAction("retry-all");
  assert.equal(h.sent.length, 0);
  assert.equal(h.undoMsg, "Retrying 2 messages");
  assert.deepEqual(h.rows(), [], "the rows leave at once");
  assert.equal(await h.ctx.runStuckAction("retry-all"), false, "a second tap inside the window is dropped");
  await h.undo();
  assert.equal(await first, false);
  await h.closeWindow();
  assert.equal(h.sent.length, 0, "Undo: nothing re-sent");
  assert.deepEqual(h.rows(), [41, 43], "Undo: the rows are back");
  assert.equal(vm.runInContext("stuckBusy.size + stuckPending.size", h.ctx), 0);

  const one = h.ctx.runStuckAction("retry", "41");
  await h.closeWindow();
  assert.equal(await one, true);
  assert.deepEqual(h.sent.map((s) => [s.url, s.keepalive]), [["/api/deliveries/41/retry", true]]);
  assert.deepEqual(h.rows(), [43]);

  const fail = stuckHarness(() => ({ ok: false, status: 500, body: { error: "busy" } }));
  const p = fail.ctx.runStuckAction("retry", "41");
  await fail.closeWindow();
  assert.equal(await p, false);
  assert.deepEqual(fail.rows(), [41, 43], "a failed retry keeps its row");
  assert.equal(fail.toasts.at(-1), "Couldn't retry: busy");
});

test("Security D496 #4: Retry all sends only the ids on screen at the tap; Undo reconciles them by id", async () => {
  const h = stuckHarness(steerAck);
  const first = h.ctx.runStuckAction("retry-all");
  h.poll([...HELD, { id: 47, owner: "product", subject: "new", attempts: 1 }]);  // 47 got stuck during the window
  assert.deepEqual(h.rows(), [47], "the tapped rows stay hidden through a poll; the new one shows");
  await h.closeWindow();
  assert.equal(await first, true);
  assert.deepEqual(h.sent.map((s) => [s.url, s.body]), [["/api/deliveries/retry-all", { ids: [41, 43] }]], "47 is not part of the tap");
  assert.deepEqual(h.rows(), [47]);

  const u = stuckHarness(steerAck);
  u.ctx.runStuckAction("retry-all");
  u.poll([{ id: 43, owner: "ops", subject: "b", attempts: 1 }, { id: 47, owner: "product", subject: "new", attempts: 1 }]);  // 41 handled elsewhere
  await u.undo();
  assert.deepEqual(u.rows(), [43, 47], "Undo shows the latest read, never the tap-time snapshot (41 stays gone)");
  assert.equal(u.sent.length, 0);

  const f = stuckHarness(() => ({ ok: false, status: 500, body: { error: "busy" } }));
  const p = f.ctx.runStuckAction("retry-all");
  f.poll([{ id: 43, owner: "ops", subject: "b", attempts: 1 }]);
  await f.closeWindow();
  assert.equal(await p, false);
  assert.deepEqual(f.rows(), [43], "a failure also shows the latest read");

  const s = stuckHarness(steerAck);
  const q = s.ctx.runStuckAction("retry-all");
  s.signOut();
  await s.closeWindow();
  assert.equal(await q, false);
  assert.equal(s.sent.length, 0, "never re-sent under another sign-in");
});

const A = "a".repeat(24), B = "b".repeat(24);
const photoHarness = (answer) => {
  const h = harness(["mix_photos.js", "mix_photo_remove.js"], {}, answer);
  h.ids = () => JSON.parse(vm.runInContext("JSON.stringify(mixPhotos.map(p => p.id))", h.ctx));
  h.poll = (list) => h.ctx.ingestMixPhotos(list.map((id) => ({ id })));
  return h;
};

test("Remove a Mix photo: it leaves the strip at once, Undo puts it back with nothing deleted", async () => {
  const h = photoHarness(steerAck);
  vm.runInContext(`mixPhotos = [{ id: "${A}" }, { id: "${B}" }]; currentMixPhotoId = "${A}";`, h.ctx);
  const first = h.ctx.deleteMixPhoto(A);
  assert.equal(h.sent.length, 0);
  assert.equal(h.undoMsg, "Photo removed");
  assert.deepEqual(h.ids(), [B]);
  await h.undo();
  assert.equal(await first, false);
  await h.closeWindow();
  assert.equal(h.sent.length, 0, "Undo: nothing deleted");
  assert.deepEqual(h.ids(), [A, B], "Undo: back in its place");

  const second = h.ctx.deleteMixPhoto(A);
  await h.closeWindow();
  assert.equal(await second, true);
  assert.deepEqual(only(h, "DELETE").map((s) => [s.url, s.keepalive]), [[`/api/photos/${A}`, true]]);
  assert.deepEqual(h.ids(), [B]);

  const h2 = photoHarness();
  vm.runInContext(`mixPhotos = [{ id: "${A}" }];`, h2.ctx);
  const dropped = h2.ctx.deleteMixPhoto(A);
  h2.signOut();
  await h2.closeWindow();
  assert.equal(await dropped, false);
  assert.equal(h2.sent.length, 0, "never deleted under another sign-in");
  assert.equal(vm.runInContext("mixPhotoDeleting.size", h2.ctx), 0);
});

test("Security D496 #5: a poll never brings back a photo pending removal, before or after the DELETE", async () => {
  let ack;
  const h = photoHarness(steerAck);
  h.poll([A, B]);
  const del = h.ctx.deleteMixPhoto(A);
  h.poll([A, B]);
  assert.deepEqual(h.ids(), [B], "a poll inside the window keeps it hidden");
  const realFetch = h.ctx.fetch;
  h.ctx.fetch = (url, opts) => { realFetch(url, opts); return new Promise((r) => { ack = r; }); };
  await h.closeWindow();
  h.poll([A, B]);
  assert.deepEqual(h.ids(), [B], "a poll between the DELETE and its answer keeps it hidden");
  ack({ ok: true, status: 200, json: async () => ({ ok: true, deleted: A, count: 1 }) });
  await flush();
  assert.equal(await del, true);
  assert.deepEqual(h.ids(), [B]);
  h.poll([A, B]);
  assert.deepEqual(h.ids(), [B], "a stale poll after the DELETE does not bring it back");

  const u = photoHarness();
  u.poll([A, B]);
  u.ctx.deleteMixPhoto(A);
  u.poll([B]);
  u.poll([A, B]);
  await u.undo();
  assert.deepEqual(u.ids(), [A, B], "Undo after polls: back once, by id");

  let fail;
  const s = photoHarness();
  s.poll([A, B]);
  const late = s.ctx.deleteMixPhoto(A);
  s.ctx.fetch = () => new Promise((r) => { fail = r; });
  await s.closeWindow();
  s.signOut();
  fail({ ok: false, status: 500, json: async () => ({ error: "disk" }) });
  await flush();
  assert.equal(await late, false);
  assert.deepEqual(s.ids(), [B], "a failure heard after a sign-in change restores nothing");
  assert.equal(s.toasts.length, 0, "and says nothing");
  assert.equal(vm.runInContext("mixPhotoDeleting.size", s.ctx), 0, "it frees only its own hold");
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

// ---- Round 3 (Security HOLD on 35ad50c5) ----------------------------------------------------------------

const storage = () => {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) };
};
const HTML = { ok: true, status: 200, html: "<!doctype html><title>Sign in</title>" };

test("Security D496 r3 #1: a confirmed session change (rememberSession) or another tab's sign-out stops a pending DELETE", async () => {
  for (const change of ["rememberSession('B')", "localStorage.setItem(STEER_AUTH_EPOCH_KEY, 'e2')", "steerSignedOut = true"]) {
    const h = photoHarness();
    vm.runInContext("localStorage.setItem(STEER_AUTH_EPOCH_KEY, 'e1');", h.ctx);
    h.poll([A, B]);
    const del = h.ctx.deleteMixPhoto(A);
    vm.runInContext(change, h.ctx);
    await h.closeWindow();
    assert.equal(await del, false, change);
    assert.equal(h.sent.length, 0, `${change}: no DELETE under another session`);
    assert.equal(vm.runInContext("mixPhotoDeleting.size", h.ctx), 0, change);
  }
});

test("Security D496 r3 #2: a stale Retry answer heard after revocation still releases that tap's rows", async () => {
  let answer;
  const h = stuckHarness();
  h.ctx.fetch = (url, opts) => { h.sent.push({ url, body: JSON.parse(opts.body) }); return new Promise((r) => { answer = r; }); };
  const p = h.ctx.runStuckAction("retry-all");
  await h.closeWindow();
  assert.deepEqual(h.sent.map((s) => s.body), [{ ids: [41, 43] }]);
  h.signOut();
  answer({ ok: true, status: 200, json: async () => ({ ok: true, count: 2 }) });
  await flush();
  assert.equal(await p, false);
  assert.equal(vm.runInContext("stuckBusy.size + stuckPending.size", h.ctx), 0, "no hold or reservation left behind");
  h.poll(HELD);
  assert.deepEqual(h.rows(), [41, 43], "the next read shows both rows");
  assert.equal(h.toasts.length, 0, "and the stale answer said nothing");
});

test("Security D496 r3 #3: only Steer's exact acknowledgement removes a photo; an HTML 200 puts it back", async () => {
  for (const [what, ans] of [["HTML 200", HTML], ["200 for another id", { ok: true, status: 200, body: { ok: true, deleted: B } }],
    ["200 without ok", { ok: true, status: 200, body: { deleted: A } }], ["404", { ok: false, status: 404, body: { error: "not found" } }]]) {
    const h = photoHarness(() => ans);
    h.poll([A, B]);
    const del = h.ctx.deleteMixPhoto(A);
    await h.closeWindow();
    assert.equal(await del, false, what);
    assert.deepEqual(h.ids(), [A, B], `${what}: back in its place`);
    assert.equal(vm.runInContext("mixPhotoGone.size + mixPhotoDeleting.size", h.ctx), 0, `${what}: nothing masked`);
    h.poll([A, B]);
    assert.deepEqual(h.ids(), [A, B], `${what}: the next authoritative list shows it`);
    assert.equal(h.toasts.length, 1, `${what}: one failure note`);
  }
});

test("Round 3: an HTML 200 is never taken as success by any deferred action", async () => {
  const c = harness(["system.js"], {}, () => HTML);
  const btn = { disabled: false, textContent: "Ask agent to close in Sentry", classList: classList() };
  c.ctx.requestSentryCloseout("A1", btn, "ops");
  await c.closeWindow();
  assert.deepEqual([btn.disabled, btn.textContent, c.toasts.at(-1)], [false, "Ask agent to close in Sentry", "Closeout error: no confirmation"], "closeout");

  const f = harness(["api.js"], { closeDetail() { f.closed = true; }, loadState: async () => {} }, () => HTML);
  f.toastEl = f.ctx.document.getElementById("toast");
  const page = fixResendPage(f);
  f.ctx.bindFixResend({ code: "PS1", owner: "product" });
  page.submit();
  await f.closeWindow();
  assert.deepEqual([page.els.fixResendSend.disabled, Boolean(f.closed), f.toasts.at(-1)], [false, false, "Flag error: no confirmation"], "flag");

  const w = harness(["api.js"], { closeDetail() { w.closed = true; }, loadState: async () => {} }, () => HTML);
  vm.runInContext("waitingItems = [{ code: 'PS1', delivery_status: 'delivered' }]; viewEpoch = 0;", w.ctx);
  const wbtn = { disabled: false };
  w.ctx.dismissWaiting(wbtn, "PS1");
  await w.closeWindow();
  assert.deepEqual([wbtn.disabled, Boolean(w.closed), w.toasts.at(-1)], [false, false, "Could not hide from Waiting. Try again."], "hide");

  const r = stuckHarness(() => HTML);
  const q = r.ctx.runStuckAction("retry-all");
  await r.closeWindow();
  assert.equal(await q, false, "retry");
  assert.deepEqual(r.rows(), [41, 43], "retry: rows kept");

  const v = harness([]);
  vm.runInContext(read("static/js/app.js").match(/\nasync function postBalanceVote\([\s\S]*?\n}\n/)[0], v.ctx);
  v.ctx.fetch = async () => ({ ok: true, status: 200, json: async () => { throw new SyntaxError("<"); } });
  assert.equal(await v.ctx.postBalanceVote({ card_id: "bal-7", vote: "down" }), "failed", "balance: HTML 200");
  v.ctx.fetch = async () => ({ ok: true, status: 200, json: async () => ({ ok: true, card_id: "bal-7", vote: "down" }) });
  assert.equal(await v.ctx.postBalanceVote({ card_id: "bal-7", vote: "down" }), "ok", "balance: the real acknowledgement");

  const n = harness([], { nudgePendingCodes: new Set(["PS1"]), loadState: async () => {} }, () => HTML);
  vm.runInContext(read("static/js/activity.js").match(/\n\/\* D213: Nudge goes through[\s\S]*?\nasync function commitNudgeWaiting\([\s\S]*?\n}\n/)[0], n.ctx);
  await n.ctx.commitNudgeWaiting("PS1", "Product");
  assert.equal(n.toasts.at(-1), "Nudge error: no confirmation", "nudge");
});

// ---- Round 4 (Security HOLD on 42e8606d) ----------------------------------------------------------------

// The production session helpers over a shared localStorage, as two tabs of one device see it.
function sessionPhotoHarness() {
  const h = photoHarness();

  h.otherTab = (s) => vm.runInContext(`localStorage.setItem(STEER_SESSION_KEY, ${JSON.stringify(s)})`, h.ctx);
  h.poll([A, B]);
  return h;
}

test("Security D496 r4: another tab confirming B mid-window (no 401 here) stops the pending DELETE", async () => {
  const h = sessionPhotoHarness();
  const del = h.ctx.deleteMixPhoto(A);
  assert.equal(vm.runInContext("confirmedSession()", h.ctx), "A");
  h.otherTab("B");
  assert.equal(vm.runInContext("confirmedSession()", h.ctx), "A", "this page still believes A");
  await h.closeWindow();
  assert.equal(await del, false);
  assert.equal(h.sent.length, 0, "no DELETE once the device's session is B");
  assert.equal(vm.runInContext("mixPhotoDeleting.size", h.ctx), 0);
});

test("Security D496 r4: a tap on a tab that is already stale is refused and put back, with nothing sent", async () => {
  const h = sessionPhotoHarness();
  h.otherTab("B");
  const del = h.ctx.deleteMixPhoto(A);
  assert.equal(await del, false);
  assert.equal(h.undoShowing, false, "no Undo bar: nothing was scheduled");
  assert.deepEqual(h.ids(), [A, B], "the photo is back");
  assert.equal(h.toasts.at(-1), "Signed in on another tab — reload Steer");
  await h.closeWindow();
  assert.equal(h.sent.length, 0);
  assert.equal(vm.runInContext("_pendingUndoables.size + mixPhotoDeleting.size", h.ctx), 0);

  const gone = sessionPhotoHarness();
  gone.otherTab("");  // another tab signed out
  assert.equal(await gone.ctx.deleteMixPhoto(A), false);
  assert.equal(gone.sent.length, 0);
});

test("Security D496 r4: an answer heard after another tab confirms B touches nothing; same-session taps still send once", async () => {
  let fail;
  const h = sessionPhotoHarness();
  const del = h.ctx.deleteMixPhoto(A);
  h.ctx.fetch = (url, opts) => { h.sent.push({ url, method: opts.method }); return new Promise((r) => { fail = r; }); };
  await h.closeWindow();
  assert.equal(h.sent.length, 1);
  h.otherTab("B");
  fail({ ok: false, status: 500, json: async () => ({ error: "disk" }) });
  await flush();
  assert.equal(await del, false);
  assert.deepEqual(h.ids(), [B], "nothing put back under B");
  assert.equal(h.toasts.length, 0, "nothing said");

  const ok = sessionPhotoHarness();
  const done = ok.ctx.deleteMixPhoto(A);
  await ok.closeWindow();
  assert.equal(await done, true);
  assert.deepEqual(only(ok, "DELETE").map((s) => s.url), [`/api/photos/${A}`], "one DELETE in the normal case");
});

// ---- Round 5 (Security HOLD on 4be7e738) ----------------------------------------------------------------

const unreadable = { getItem() { throw new Error("SecurityError"); }, setItem() { throw new Error("SecurityError"); }, removeItem() {} };

test("Security D496 r5 (a): with the shared session unreadable, A's photo DELETE never goes out and the photo comes back", async () => {
  // Unreadable from the start: the tap is refused and put back.
  const at = sessionPhotoHarness();
  at.ctx.localStorage = unreadable;
  assert.equal(await at.ctx.deleteMixPhoto(A), false);
  assert.deepEqual([at.undoShowing, at.ids(), at.toasts.at(-1)], [false, [A, B], "Sign-in not confirmed yet — try again"]);
  await at.closeWindow();
  assert.equal(at.sent.length, 0);

  // Readable at the tap; another tab writes B and reads start failing before the window closes.
  const mid = sessionPhotoHarness();
  const del = mid.ctx.deleteMixPhoto(A);
  assert.deepEqual(mid.ids(), [B]);
  mid.otherTab("B");
  mid.ctx.localStorage = unreadable;
  await mid.closeWindow();
  assert.equal(await del, false);
  assert.equal(mid.sent.length, 0, "no DELETE");
  // r6: the device's sign-in is no longer A's, so A's captured photo is not painted back; the hold is freed.
  assert.deepEqual(mid.ids(), [B], "nothing restored into a view that is no longer A's");
  assert.equal(vm.runInContext("_pendingUndoables.size + mixPhotoDeleting.size + mixPhotoGone.size", mid.ctx), 0);
});

test("Security D496 r5 (b): with no confirmed page session, storage alone (B) never sends; the photo comes back", async () => {
  const h = sessionPhotoHarness();
  vm.runInContext("steerSession = ''", h.ctx);
  h.otherTab("B");
  assert.equal(await h.ctx.deleteMixPhoto(A), false);
  assert.deepEqual([h.undoShowing, h.ids()], [false, [A, B]]);
  await h.closeWindow();
  assert.equal(h.sent.length, 0);

  const lost = sessionPhotoHarness();  // the page's session is cleared inside the window
  const del = lost.ctx.deleteMixPhoto(A);
  vm.runInContext("steerSession = ''", lost.ctx);
  await lost.closeWindow();
  assert.equal(await del, false);
  assert.deepEqual([lost.sent.length, lost.ids()], [0, [A, B]]);
});

test("Security D496 r5: a pending answer or held note heard while the shared session is unreadable touches nothing", async () => {
  let fail;
  const h = sessionPhotoHarness();
  const del = h.ctx.deleteMixPhoto(A);
  h.ctx.fetch = (url, opts) => { h.sent.push({ url, method: opts.method }); return new Promise((r) => { fail = r; }); };
  await h.closeWindow();
  assert.equal(h.sent.length, 1);
  h.ctx.localStorage = unreadable;
  fail({ ok: false, status: 500, json: async () => ({ error: "disk" }) });
  await flush();
  assert.equal(await del, false);
  assert.deepEqual([h.ids(), h.toasts.length], [[B], 0], "nothing put back, nothing said");

  const n = sessionPhotoHarness();
  n.ctx.scheduleUndoable("Other", { onCommit() {} });
  vm.runInContext("undoNote('A result for A')", n.ctx);
  n.ctx.localStorage = unreadable;
  vm.runInContext("cancelActiveUndoToast()", n.ctx);
  assert.equal(n.toasts.length, 0, "the held note is dropped");
});

// ---- Round 6 (Security HOLD on a1c19517) ----------------------------------------------------------------

const C = "c".repeat(24);
// A live /api/state answer for the page's current sign-in (HS630: only a live read makes the library authoritative).
const livePoll = (h, ids) => h.ctx.ingestMixPhotos(ids.map((id) => ({ id, url: `/api/photos/${id}`, hidden: false })),
  { live: true, read: h.ctx.mixPhotoReadMark() });
const settingsHtml = (h) => {
  h.ctx.esc ??= (v) => String(v).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  return h.ctx.renderMixPhotosSectionHtml({ photos: 1 });
};

for (const how of ["expiry", "late Undo"]) {
  test(`Security D496 r6: after B confirms and supplies its library, A's pending Remove never paints A's photo into B's Settings (${how})`, async () => {
    const h = sessionPhotoHarness();
    livePoll(h, [A, B]);
    const del = h.ctx.deleteMixPhoto(A);
    assert.deepEqual(h.ids(), [B]);
    vm.runInContext("rememberSession('B')", h.ctx);  // this page confirms B
    livePoll(h, [C]);  // B's own live library, without A's photo
    assert.deepEqual(h.ids(), [C]);
    if (how === "late Undo") await h.undo();
    await h.closeWindow();
    assert.equal(await del, false);
    assert.equal(only(h, "DELETE").length, 0, "zero DELETEs");
    assert.deepEqual(h.ids(), [C], "B's library as B's list says");
    assert.doesNotMatch(settingsHtml(h), new RegExp(A), "no thumbnail URL or Remove control for A's photo");
    assert.equal(vm.runInContext("mixPhotoDeleting.size + _pendingUndoables.size", h.ctx), 0, "the hold is freed");
  });
}

test("Security D496 r6: same sign-in, a newer live list decides: one that omits the photo wins over Undo; one that has it lets Undo restore", async () => {
  const gone = sessionPhotoHarness();
  livePoll(gone, [A, B]);
  const d1 = gone.ctx.deleteMixPhoto(A);
  livePoll(gone, [B]);  // removed elsewhere meanwhile
  await gone.undo();
  assert.equal(await d1, false);
  assert.deepEqual([gone.ids(), only(gone, "DELETE").length], [[B], 0]);
  assert.doesNotMatch(settingsHtml(gone), new RegExp(A));

  const kept = sessionPhotoHarness();
  livePoll(kept, [A, B]);
  const d2 = kept.ctx.deleteMixPhoto(A);
  livePoll(kept, [A, B]);  // a poll while the Remove waits: the server still has it
  assert.deepEqual(kept.ids(), [B], "still held out while the Remove waits");
  await kept.undo();
  assert.equal(await d2, false);
  assert.deepEqual([kept.ids(), only(kept, "DELETE").length], [[A, B], 0], "a valid same-session Undo restores it");
  assert.match(settingsHtml(kept), new RegExp(A));
});

// ---- A nudge on a phone whose connection drops (iOS 5G, a resume) ------------------------------------

const NUDGE_SRC = read("static/js/activity.js").match(/\n\/\* D213: Nudge goes through[\s\S]*?\nasync function commitNudgeWaiting\([\s\S]*?\n}\n/)[0];
const LOAD_FAILED = () => new TypeError("Load failed");
const RAW = /Load failed|TypeError|AbortError|aborted|Failed to fetch/;

// replies: one per try: an Error to throw, "hang" (answers only by aborting), or { status, body, html }.
function nudgeHarness(replies, { reloadFails = false } = {}) {
  const btn = { disabled: false, textContent: "Nudge", classList: classList() };
  const h = harness([], {
    nudgePendingCodes: new Set(),
    AbortController,
    loadState: async () => { h.reloads += 1; if (reloadFails) throw LOAD_FAILED(); },
  });
  Object.assign(h, { btn, reloads: 0, tries: [], timers: [] });
  h.ctx.document.querySelectorAll = (sel) => (sel === '[data-nudge-code="PS1"]' ? [btn] : []);
  h.ctx.setTimeout = (fn, ms) => { h.timers.push({ fn, ms, cleared: false }); return h.timers.length; };
  h.ctx.clearTimeout = (id) => { if (h.timers[id - 1]) h.timers[id - 1].cleared = true; };
  h.ctx.fetch = (url, opts) => {
    h.tries.push({ url, body: JSON.parse(opts.body), keepalive: opts.keepalive, signal: opts.signal });
    const r = replies.shift();
    if (r instanceof Error) return Promise.reject(r);
    if (r === "hang") {
      return new Promise((_, reject) => opts.signal.addEventListener("abort", () => reject(new DOMException("The operation was aborted.", "AbortError"))));
    }
    return Promise.resolve({ ok: r.status < 300, status: r.status, json: async () => { if (r.html) throw new SyntaxError("Unexpected token <"); return r.body; } });
  };
  vm.runInContext(NUDGE_SRC, h.ctx);
  h.fire = async (ms) => {
    const t = h.timers.find((x) => x.ms === ms && !x.cleared && !x.fired);
    assert.ok(t, `a pending ${ms}ms timer`);
    t.fired = true;
    t.fn();
    await flush();
  };
  h.live = () => h.timers.filter((t) => !t.cleared && !t.fired);
  h.nudged = () => [btn.disabled, btn.textContent];
  h.paintNudged = () => { btn.disabled = true; btn.textContent = "Nudged"; vm.runInContext("nudgePendingCodes.add('PS1')", h.ctx); };
  return h;
}

const ack = (body = { code: "PS1" }) => ({ status: 200, body });

test("Nudge retry: an offline tap says so at once and schedules, paints and sends nothing", async () => {
  const h = nudgeHarness([ack()]);
  h.ctx.navigator.onLine = false;
  h.ctx.nudgeWaiting(null, "PS1", "Product");
  assert.deepEqual(h.toasts, ["Offline. Couldn't nudge Product"]);
  assert.equal(h.pending(), 0, "no Undo window");
  assert.deepEqual(h.nudged(), [false, "Nudge"]);
  assert.equal(vm.runInContext("nudgePendingCodes.size", h.ctx), 0);
  assert.deepEqual(h.live(), [], "nothing waits to send");
  assert.equal(h.tries.length, 0);
});

test("Nudge retry: a dropped connection is tried once more after a short wait, and the retry's success is silent", async () => {
  const h = nudgeHarness([LOAD_FAILED(), ack()]);
  h.ctx.nudgeWaiting(null, "PS1", "Product");
  assert.deepEqual(h.nudged(), [true, "Nudged"]);
  await h.fire(12000);  // the Undo window closes
  assert.equal(h.tries.length, 1);
  assert.equal(h.tries[0].keepalive, true);
  assert.ok(h.tries[0].signal, "each try can be stopped");
  assert.deepEqual(h.live().map((t) => t.ms), [1200], "the 10s cap is cleared before the wait");
  await h.fire(1200);
  assert.equal(h.tries.length, 2);
  assert.deepEqual(h.tries.map((t) => t.body), [{ code: "PS1" }, { code: "PS1" }]);
  assert.deepEqual(h.toasts, [], "nothing to say");
  assert.deepEqual(h.nudged(), [true, "Nudged"], "the reload repaints it");
  assert.equal(h.reloads, 1);
  assert.deepEqual(h.live(), [], "no timer left");
  assert.equal(vm.runInContext("nudgePendingCodes.size", h.ctx), 0);
});

test("Nudge retry: a cooldown heard on the retry is the first try landing; on the first try it is still said", async () => {
  const cooldown = ack({ code: "PS1", coalesced: true, reason: "cooldown" });
  const retry = nudgeHarness([LOAD_FAILED(), cooldown]);
  const p = retry.ctx.commitNudgeWaiting("PS1", "Product");
  await flush();
  await retry.fire(1200);
  await p;
  assert.deepEqual(retry.toasts, [], "no confusing 'Already nudged' after a retry");

  const first = nudgeHarness([cooldown]);
  await first.ctx.commitNudgeWaiting("PS1", "Product");
  assert.deepEqual(first.toasts, ["Already nudged Product · coalesced"]);

  const replied = nudgeHarness([LOAD_FAILED(), ack({ code: "PS1", coalesced: true, reason: "already_replied" })]);
  const q = replied.ctx.commitNudgeWaiting("PS1", "Product");
  await flush();
  await replied.fire(1200);
  await q;
  assert.deepEqual(replied.toasts, ["Update already arrived"]);
});

test("Nudge retry: two dropped tries say so plainly and put the button back, even when the reload fails too", async () => {
  const h = nudgeHarness([LOAD_FAILED(), LOAD_FAILED()], { reloadFails: true });
  h.paintNudged();
  const p = h.ctx.commitNudgeWaiting("PS1", "Product");
  await flush();
  await h.fire(1200);
  await p;
  assert.equal(h.tries.length, 2, "one retry only");
  assert.deepEqual(h.toasts, ["Couldn't reach Steer. Nudge to Product not confirmed. Try again."]);
  assert.doesNotMatch(h.toasts.join(" "), RAW);
  assert.deepEqual(h.nudged(), [false, "Nudge"], "never stuck on Nudged with nothing confirmed");
  assert.equal(h.reloads, 1);
  assert.equal(vm.runInContext("nudgePendingCodes.size", h.ctx), 0);
  assert.deepEqual(h.live(), []);

  // Gone offline after the first try: no retry, and the note says why.
  const off = nudgeHarness([LOAD_FAILED(), ack()]);
  off.paintNudged();
  off.ctx.fetch = ((f) => (url, opts) => { off.ctx.navigator.onLine = false; return f(url, opts); })(off.ctx.fetch);
  await off.ctx.commitNudgeWaiting("PS1", "Product");
  assert.equal(off.tries.length, 1);
  assert.deepEqual(off.toasts, ["Offline. Nudge to Product not confirmed. Try again."]);
  assert.deepEqual(off.nudged(), [false, "Nudge"]);

  // Offline when the wait ends: the retry is not sent.
  const later = nudgeHarness([LOAD_FAILED(), ack()]);
  const q = later.ctx.commitNudgeWaiting("PS1", "Product");
  await flush();
  later.ctx.navigator.onLine = false;
  await later.fire(1200);
  await q;
  assert.equal(later.tries.length, 1);
  assert.deepEqual(later.toasts, ["Offline. Nudge to Product not confirmed. Try again."]);
});

test("Nudge retry: a sign-in change before or during the wait sends no retry and touches nothing", async () => {
  for (const when of ["before", "during"]) {
    const h = nudgeHarness([LOAD_FAILED(), ack()]);
    h.paintNudged();
    let live = when === "during";
    const p = h.ctx.commitNudgeWaiting("PS1", "Product", () => live);
    await flush();
    if (when === "during") {
      assert.deepEqual(h.live().map((t) => t.ms), [1200]);
      live = false;
      await h.fire(1200);
    } else {
      assert.deepEqual(h.live(), [], "no wait is started");
    }
    await p;
    assert.equal(h.tries.length, 1, when);
    assert.deepEqual(h.toasts, [], when);
    assert.deepEqual(h.nudged(), [true, "Nudged"], `${when}: the button is the new sign-in's to paint`);
    assert.equal(h.reloads, 0, when);
    assert.equal(vm.runInContext("nudgePendingCodes.size", h.ctx), 0, when);
  }
});

test("Nudge retry: a try that hangs is stopped at 10s and counts as a dropped connection", async () => {
  const h = nudgeHarness(["hang", "hang"]);
  h.paintNudged();
  const p = h.ctx.commitNudgeWaiting("PS1", "Product");
  await flush();
  assert.deepEqual(h.live().map((t) => t.ms), [10000]);
  await h.fire(10000);
  assert.equal(h.tries[0].signal.aborted, true);
  await h.fire(1200);
  await h.fire(10000);
  await p;
  assert.equal(h.tries.length, 2);
  assert.deepEqual(h.toasts, ["Couldn't reach Steer. Nudge to Product not confirmed. Try again."]);
  assert.doesNotMatch(h.toasts.join(" "), RAW);
  assert.deepEqual(h.nudged(), [false, "Nudge"]);
});

test("Nudge retry: a server's own refusal is never retried and keeps its words", async () => {
  for (const [reply, said] of [
    [{ status: 500, html: true }, "Nudge error: HTTP 500"],
    [{ status: 409, body: { error: "card is closed" } }, "Nudge error: card is closed"],
    // A refusal that names a network word is still the server's answer, not a dropped connection.
    [{ status: 409, body: { error: "agent is offline" } }, "Nudge error: agent is offline"],
    [ack({}), "Nudge error: no confirmation"],
    [{ status: 200, html: true }, "Nudge error: no confirmation"],
  ]) {
    const h = nudgeHarness([reply, ack()]);
    h.paintNudged();
    await h.ctx.commitNudgeWaiting("PS1", "Product");
    assert.equal(h.tries.length, 1, said);
    assert.deepEqual(h.toasts, [said]);
    assert.deepEqual(h.nudged(), [false, "Nudge"], said);
    assert.deepEqual(h.live(), [], said);
  }
});
