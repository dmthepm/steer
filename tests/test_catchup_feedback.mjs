import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

// D496: Catch me up waits in the shared 6s Undo window (undo.js scheduleUndoable) before anything is sent.
const ROOT = path.resolve(import.meta.dirname, "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const flush = async (n = 6) => { for (let i = 0; i < n; i += 1) await new Promise((r) => setImmediate(r)); };

function makeClassList(init = []) {
  const s = new Set(init);
  return {
    add: (...cs) => cs.forEach((c) => s.add(c)),
    remove: (...cs) => cs.forEach((c) => s.delete(c)),
    contains: (c) => s.has(c),
    toggle: (c, on) => ((on ?? !s.has(c)) ? s.add(c) : s.delete(c)),
  };
}

function makeBtn(label = "↻ Catch me up") {
  return { tagName: "BUTTON", textContent: label, disabled: false, isConnected: true, classList: makeClassList(["btn-catchup"]) };
}

function loadCatchupHarness({ online = true, fetchImpl } = {}) {
  const toasts = [];
  const rerenders = [];
  const posts = [];
  const timers = new Map();
  let nextTimer = 1;
  let loadStateCalls = 0;
  let undoBtn = null;
  let undoMsg = "";
  const nav = { onLine: online };
  const toastEl = {
    classList: makeClassList(),
    replaceChildren() { undoBtn = null; undoMsg = ""; },
    appendChild(c) {
      if (c.className === "toast-undo") undoBtn = c;
      if (c.className === "toast-msg") undoMsg = c.textContent;
    },
    setAttribute() {},
    set innerHTML(v) { this.html = v; },
    querySelector: () => ({}),
  };
  const ctx = vm.createContext({
    console, AbortController, Date, Math, JSON, Promise, Set, Map, Array, Object, Error, TypeError, encodeURIComponent,
    setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, { fn, ms }); return id; },
    clearTimeout: (id) => { timers.delete(id); },
    navigator: nav,
    window: {},
    document: {
      getElementById: (id) => (id === "toast" ? toastEl : null),
      querySelector: () => null,
      querySelectorAll: () => [],
      createElement: (tag) => ({ tag, className: "", textContent: "", style: { setProperty() {} }, setAttribute() {}, appendChild() {} }),
    },
    catchupCooldowns: {},
    esc: (s) => String(s ?? ""),
    ownerName: (o) => ({ product: "Product", ops: "Ops" }[o] || o),
    triggerHaptic: () => {},
    rerenderSystemTeamCatchup: (own) => { rerenders.push(own); },
  });
  ctx.window = ctx;
  ctx.SteerCore = core;
  const store = new Map();  // the device's shared storage, as every tab sees it
  ctx.localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) };
  ctx.STEER_AUTH_EPOCH_KEY = "steer_auth_epoch";
  for (const f of ["offline.js", "undo.js", "api.js", "catchup.js"]) {
    vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  }
  // The production toast() (it also ends the active Undo sequence), recorded.
  const ui = read("static/js/ui_helpers.js");
  for (const name of ["_resetToastSwipe", "bindToastSwipe", "toast"]) {
    vm.runInContext(ui.match(new RegExp(`\\nfunction ${name}\\([\\s\\S]*?\\n}\\n`))[0], ctx);
  }
  const realToast = ctx.toast;
  ctx.toast = (msg, fn, dur) => { toasts.push({ msg, hasAction: Boolean(fn), dur }); return realToast(msg, fn, dur); };
  ctx.loadState = async () => { loadStateCalls += 1; };
  const h = {
    ctx, nav, toasts, rerenders, posts,
    get loadStateCalls() { return loadStateCalls; },
    get undoBtn() { return undoBtn; },
    get undoMsg() { return undoMsg; },
    get undoShowing() { return toastEl.classList.contains("has-undo"); },
    setFetch(fn) {
      ctx.fetch = (url, opts) => { if (String(url).includes("/catchup")) posts.push({ url, opts }); return fn(url, opts); };
    },
    tap(owner, btn = makeBtn()) {
      ctx.requestWorkspaceCatchup({ stopPropagation() {}, preventDefault() {}, currentTarget: btn }, owner);
      return btn;
    },
    // The Undo window closes: run its 6s timer, then let the POST settle.
    async closeWindow() {
      for (const [id, t] of [...timers]) if (t.ms === 6000) { timers.delete(id); t.fn(); }
      await flush();
    },
    fireWindowTimer() { for (const [id, t] of [...timers]) if (t.ms === 6000) { timers.delete(id); t.fn(); } },
    commitNow() { for (const e of vm.runInContext("[..._pendingUndoables.values()]", ctx)) e.commit(); },
    busy: () => vm.runInContext("_catchupInFlight.size + _pendingUndoables.size", ctx),
  };
  h.setFetch(fetchImpl || (async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) })));
  vm.runInContext("rememberSession('A')", ctx);  // a normal page: its confirmed session is the device's
  return h;
}

const answer = (status, data) => async () => ({ ok: status >= 200 && status < 300, status, json: async () => data });
const soon = () => new Date(Date.now() + 300000).toISOString();

test("toast layer z-index sits strictly above System, Playbooks, modals, sheets, and Lightbox", () => {
  const tokens = read("static/css/tokens.css");
  const z = (name) => {
    const m = tokens.match(new RegExp(`--z-${name}:\\s*(\\d+);`));
    assert.ok(m, `missing --z-${name}`);
    return Number(m[1]);
  };
  const zToast = z("toast");
  assert.ok(zToast > z("page") + 1, "toast above #sysPage / #detailPage / #routinePage");
  assert.ok(zToast > z("snooze"), "toast above snooze modal");
  assert.ok(zToast > z("sheet"), "toast above bottom sheets (#settingsSheet / #balanceSheet)");
  assert.ok(zToast > z("lightbox"), "toast above lightbox");
  assert.match(read("static/css/components.css"), /\.toast\s*\{[\s\S]*?z-index:\s*var\(--z-toast\)/);

  const html = read("static/index.html");
  const toastIdx = html.indexOf('id="toast"');
  for (const id of ["sysPage", "detailPage", "routinePage", "snoozeBackdrop", "lightbox", "settingsSheet"]) {
    assert.ok(html.indexOf(`id="${id}"`) < toastIdx, `#toast must follow #${id} in DOM order`);
  }
});


test("Catch me up: a tap sends nothing, shows the 6s Undo bar, and posts once when the window closes", async () => {
  const h = loadCatchupHarness({ fetchImpl: answer(200, { ok: true, cooldown_until: soon(), waiting_codes: ["P1", "P2"] }) });
  const btn = h.tap("product");
  assert.equal(h.posts.length, 0, "nothing is sent inside the Undo window");
  assert.equal(h.undoShowing, true);
  assert.equal(h.undoMsg, "Asking Product to catch you up");
  assert.equal(btn.disabled, true);
  assert.equal(btn.textContent, "Asking…");
  assert.equal(h.ctx.catchupStatePwa("product").label, "Asking…", "a redraw inside the window keeps the button locked");
  assert.match(h.ctx.catchupButtonHtml("product"), /disabled[\s\S]*>Asking…<\/button>/);
  assert.ok(h.busy() > 0, "the page is busy while a catch-up waits");

  h.tap("product", makeBtn());
  assert.equal(vm.runInContext("_pendingUndoables.size", h.ctx), 1, "a second tap inside the window is ignored");

  await h.closeWindow();
  assert.equal(h.posts.length, 1);
  assert.equal(h.posts[0].url, "/api/workspace/product/catchup");
  assert.equal(h.posts[0].opts.method, "POST");
  assert.equal(h.posts[0].opts.keepalive, true, "survives the app being put away right after the window");
  assert.ok(h.posts[0].opts.signal, "attaches the AbortController timeout signal");
  assert.equal(h.undoShowing, false, "the Undo bar is gone once it is sent");
  assert.equal(h.toasts.at(-1).msg, "Asked Product to catch you up on 2 requests");
  assert.equal(btn.disabled, true);
  assert.equal(btn.textContent, "✓ Requested");
  assert.equal(btn.classList.contains("is-requested"), true);
  assert.ok(h.rerenders.includes("product"));
  assert.equal(h.loadStateCalls, 1);
  assert.equal(h.busy(), 0);
});

test("Catch me up: Undo inside the window cancels with nothing sent and gives the button back", async () => {
  const h = loadCatchupHarness();
  const btn = h.tap("product");
  assert.ok(h.undoBtn, "Undo is offered");
  h.undoBtn.onclick();
  await flush();
  assert.equal(btn.disabled, false);
  assert.equal(btn.textContent, "↻ Catch me up");
  assert.equal(btn.classList.contains("is-requested"), false);
  assert.equal(h.ctx.catchupStatePwa("product").cooling, false);
  assert.equal(h.busy(), 0, "nothing left pending");
  await h.closeWindow();
  assert.equal(h.posts.length, 0, "Undo means nothing is ever sent");
  assert.equal(h.toasts.length, 0, "and nothing is announced");

  h.tap("product");
  await h.closeWindow();
  assert.equal(h.posts.length, 1, "a fresh tap after Undo works");
});

test("Catch me up: a sign-in change inside the window drops it unsent and silently", async () => {
  const h = loadCatchupHarness();
  const btn = h.tap("product");
  vm.runInContext("offlineAuthGeneration += 1", h.ctx);
  await h.closeWindow();
  assert.equal(h.posts.length, 0, "never sent under another sign-in");
  assert.equal(h.toasts.length, 0, "nothing visible");
  assert.equal(h.loadStateCalls, 0);
  assert.equal(h.busy(), 0, "the guard is released");
  assert.equal(btn.textContent, "Asking…", "the old page is left as the sign-out blanked it");

  const h2 = loadCatchupHarness();
  const btn2 = h2.tap("ops");
  vm.runInContext("offlineAuthGeneration += 1", h2.ctx);
  h2.undoBtn.onclick();
  await h2.closeWindow();
  assert.equal(h2.posts.length, 0);
  assert.equal(btn2.textContent, "Asking…", "a late Undo from the old sign-in changes nothing");
  assert.equal(h2.busy(), 0);
});

test("Catch me up: a result note waits behind a newer Undo bar and shows once that bar is gone", async () => {
  const h = loadCatchupHarness({ fetchImpl: answer(200, { ok: true, cooldown_until: soon() }) });
  h.tap("product");
  h.commitNow();
  h.ctx.showUndoToast("Nudged Ops", () => {});
  await flush();
  assert.equal(h.posts.length, 1);
  assert.equal(h.toasts.length, 0, "the newer Undo bar stays");
  assert.equal(h.undoMsg, "Nudged Ops");
  await h.closeWindow();
  assert.equal(h.toasts.at(-1).msg, "Asked Product for a status card", "then the note shows");
});

test("Security D496 #2: an older request's failure leaves a newer Undo bar actionable (real toast)", async () => {
  let failProduct;
  const h = loadCatchupHarness({
    fetchImpl: (url) => (String(url).includes("/product/") ? new Promise((_, reject) => { failProduct = reject; }) : answer(200, { ok: true })()),
  });
  h.tap("product");
  await h.closeWindow();
  assert.equal(h.posts.length, 1, "Product's POST is out and held");
  h.tap("ops");
  const opsUndo = h.undoBtn;
  assert.equal(h.undoMsg, "Asking Ops to catch you up");
  failProduct(Object.assign(new Error("queue busy"), { httpStatus: 503 }));
  await flush();
  assert.equal(h.toasts.length, 0, "Product's failure does not replace Ops's Undo bar");
  assert.equal(h.undoShowing, true);
  opsUndo.onclick();
  await h.closeWindow();
  assert.deepEqual(h.posts.map((p) => p.url), ["/api/workspace/product/catchup"], "Ops's Undo still works: zero Ops sends");
  assert.equal(h.toasts.at(-1).msg, "Couldn't ask Product: queue busy", "the failure shows once Ops's bar is gone");
  assert.equal(h.busy(), 0);
});

test("Security D496 #1: a sign-in change between the timer and the dispatch sends nothing", async () => {
  const h = loadCatchupHarness();
  h.tap("product");
  h.fireWindowTimer();  // the 6s timer runs; dispatch is queued, not yet run
  vm.runInContext("offlineAuthGeneration += 1", h.ctx);
  await flush();
  assert.equal(h.posts.length, 0, "re-checked right before dispatch");
  assert.equal(h.toasts.length, 0);
  assert.equal(h.busy(), 0);
});

test("Security D496 #1: a late answer heard after a sign-in change sets no cooldown, says nothing, reloads nothing", async () => {
  for (const late of [answer(200, { ok: true, cooldown_until: soon(), waiting_codes: ["P1"] }), answer(503, { ok: false, error: "queue busy" })]) {
    let release;
    const h = loadCatchupHarness({ fetchImpl: () => new Promise((r) => { release = r; }) });
    const btn = h.tap("product");
    await h.closeWindow();
    assert.equal(h.posts.length, 1);
    const paints = h.rerenders.length;
    vm.runInContext("offlineAuthGeneration += 1", h.ctx);
    release(await late());
    await flush();
    assert.deepEqual(JSON.parse(JSON.stringify(h.ctx.catchupCooldowns)), {}, "no cooldown from the old sign-in");
    assert.equal(h.toasts.length, 0, "nothing said");
    assert.equal(h.loadStateCalls, 0, "nothing reloaded");
    assert.equal(h.rerenders.length, paints, "nothing repainted");
    assert.equal(btn.textContent, "Asking…", "the old page is left alone");
    assert.equal(h.busy(), 0, "its own hold is freed");
  }
});

test("Catch me up: 429 cooldown and 503 error after the window, with a clean button restore", async () => {
  const h = loadCatchupHarness({ fetchImpl: answer(429, { ok: false, cooldown_until: soon() }) });
  const btn429 = h.tap("product");
  await h.closeWindow();
  assert.equal(h.toasts.at(-1).msg, "Already asked Product · catch-up on its way");
  assert.equal(btn429.textContent, "✓ Requested");
  assert.equal(btn429.disabled, true);

  h.setFetch(answer(503, { ok: false, error: "queue busy" }));
  const btn503 = h.tap("ops", makeBtn("Run now"));
  await h.closeWindow();
  assert.equal(h.toasts.at(-1).msg, "Couldn't ask Ops: queue busy");
  assert.equal(btn503.disabled, false);
  assert.equal(btn503.textContent, "Run now");
  assert.equal(h.busy(), 0);
});

test("Catch me up: offline at the tap schedules nothing; network and timeout throws restore the button", async () => {
  const h = loadCatchupHarness({ online: false, fetchImpl: async () => { throw new TypeError("Load failed"); } });
  const btnOff = h.tap("product");
  assert.equal(h.undoShowing, false, "no Undo bar for something that cannot go");
  assert.equal(h.toasts.at(-1).msg, "Offline — couldn't reach Product");
  assert.equal(btnOff.disabled, false);
  assert.equal(btnOff.textContent, "↻ Catch me up");
  assert.equal(h.busy(), 0);

  h.nav.onLine = true;
  const btnNet = h.tap("product");
  await h.closeWindow();
  assert.equal(h.posts.length, 1);
  assert.equal(h.toasts.at(-1).msg, "Couldn't reach Product — try again when back online");
  assert.doesNotMatch(h.toasts.at(-1).msg, /Load failed|TypeError/);
  assert.equal(btnNet.disabled, false);
  assert.equal(btnNet.textContent, "↻ Catch me up");

  h.setFetch(async () => { throw Object.assign(new Error("The operation was aborted"), { name: "AbortError" }); });
  const btnTimeout = h.tap("ops", makeBtn("Run now"));
  await h.closeWindow();
  assert.equal(h.toasts.at(-1).msg, "Couldn't reach Ops — try again when back online");
  assert.equal(btnTimeout.disabled, false);
  assert.equal(btnTimeout.textContent, "Run now");
});

test("Catch me up: the Focus sheet's delegated event is never relabelled as if it were the button", async () => {
  const h = loadCatchupHarness();
  const sheet = { tagName: "DIV", textContent: "Focus sheet body", disabled: false, isConnected: true, classList: makeClassList() };
  h.tap("product", sheet);
  await h.closeWindow();
  assert.equal(sheet.textContent, "Focus sheet body");
  assert.equal(sheet.disabled, false);
  assert.equal(h.posts.length, 1);
});

test("Catch me up: a settled POST (200 and 429) releases the guard even when /api/state stalls", async () => {
  for (const status of [200, 429]) {
    let stateGetCount = 0;
    const h = loadCatchupHarness({
      fetchImpl: async (url) => {
        if (String(url).includes("/catchup")) {
          return answer(status, { ok: status === 200, cooldown_until: new Date(Date.now() + 60000).toISOString(), waiting_codes: [] })();
        }
        stateGetCount += 1;
        return new Promise(() => {});
      },
    });
    h.ctx.loadState = () => h.ctx.fetch("/api/state");
    h.tap("product");
    await h.closeWindow();
    assert.equal(h.posts.length, 1);
    assert.equal(stateGetCount, 1, "background refresh was kicked off without blocking the POST settling");

    h.ctx.catchupCooldowns = {};
    h.tap("product");
    await h.closeWindow();
    assert.equal(h.posts.length, 2, `status ${status}: a second catch-up is not locked out by the stalled /api/state`);
  }
});

// ---- Round 3 (Security HOLD on 35ad50c5) ----------------------------------------------------------------

test("Security D496 r3 #1: a note held behind an Undo bar is dropped once the session changes (rememberSession)", async () => {
  let failProduct;
  const h = loadCatchupHarness({
    fetchImpl: (url) => (String(url).includes("/product/") ? new Promise((_, reject) => { failProduct = reject; }) : answer(200, { ok: true })()),
  });
  vm.runInContext("rememberSession('A')", h.ctx);
  h.tap("product");
  await h.closeWindow();
  h.tap("ops");
  const opsUndo = h.undoBtn;
  failProduct(Object.assign(new Error("queue busy"), { httpStatus: 503 }));
  await flush();
  assert.equal(h.toasts.length, 0, "held behind Ops's Undo bar");
  vm.runInContext("rememberSession('B')", h.ctx);
  opsUndo.onclick();
  await h.closeWindow();
  assert.equal(h.toasts.length, 0, "session A's note never shows under B");
  assert.deepEqual(h.posts.map((p) => p.url), ["/api/workspace/product/catchup"], "and Ops sent nothing");
});

test("Security D496 r3 #1: a confirmed session change between the tap and the window's end sends nothing", async () => {
  const h = loadCatchupHarness();
  vm.runInContext("rememberSession('A')", h.ctx);
  const btn = h.tap("product");
  vm.runInContext("rememberSession('B')", h.ctx);
  await h.closeWindow();
  // r5: no revocation on this page, so the tap is put back (the button returns), and nothing is sent.
  assert.deepEqual([h.posts.length, h.toasts.length, h.busy(), btn.textContent], [0, 0, 0, "↻ Catch me up"]);
});

test("Round 3: an HTML 200 to Catch me up is a failure, never a request", async () => {
  const h = loadCatchupHarness({ fetchImpl: async () => ({ ok: true, status: 200, json: async () => { throw new SyntaxError("<"); } }) });
  const btn = h.tap("product");
  await h.closeWindow();
  assert.equal(h.posts.length, 1);
  assert.equal(h.toasts.at(-1).msg, "Couldn't ask Product: HTTP 200");
  assert.deepEqual([btn.disabled, btn.textContent], [false, "↻ Catch me up"]);
  assert.deepEqual(JSON.parse(JSON.stringify(h.ctx.catchupCooldowns)), {});
  assert.equal(h.loadStateCalls, 0);
});

// ---- Round 4 (Security HOLD on 42e8606d) ----------------------------------------------------------------

test("Security D496 r4: Catch me up is refused on a stale tab and dropped when another tab confirms B; its held note too", async () => {
  const m = new Map();
  const shared = { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) };
  const boot = (opts) => { const h = loadCatchupHarness(opts); h.ctx.localStorage = shared; m.clear(); vm.runInContext("steerSession = ''; rememberSession('A')", h.ctx); return h; };
  const otherTab = (h, s) => vm.runInContext(`localStorage.setItem(STEER_SESSION_KEY, ${JSON.stringify(s)})`, h.ctx);

  const mid = boot();
  mid.tap("product");
  otherTab(mid, "B");
  await mid.closeWindow();
  assert.deepEqual([mid.posts.length, mid.toasts.length, mid.busy()], [0, 0, 0], "mid-window: nothing sent, nothing said");

  const stale = boot();
  otherTab(stale, "B");
  const btn = stale.tap("product");
  assert.equal(stale.undoShowing, false, "no Undo bar on a stale tab");
  assert.deepEqual([btn.disabled, btn.textContent], [false, "↻ Catch me up"], "the button is given back");
  assert.equal(stale.toasts.at(-1).msg, "Signed in on another tab — reload Steer");
  await stale.closeWindow();
  assert.deepEqual([stale.posts.length, stale.busy()], [0, 0]);

  let failProduct;
  const held = boot({ fetchImpl: (url) => (String(url).includes("/product/") ? new Promise((_, rej) => { failProduct = rej; }) : answer(200, { ok: true })()) });
  held.tap("product");
  await held.closeWindow();
  held.tap("ops");
  const opsUndo = held.undoBtn;
  failProduct(Object.assign(new Error("queue busy"), { httpStatus: 503 }));
  await flush();
  otherTab(held, "B");
  opsUndo.onclick();
  await held.closeWindow();
  assert.equal(held.toasts.length, 0, "A's held note never shows once the device is B");

  const same = boot({ fetchImpl: answer(200, { ok: true, cooldown_until: soon() }) });
  same.tap("product");
  await same.closeWindow();
  assert.equal(same.posts.length, 1, "same session: sent once");
});

// ---- Round 5 (Security HOLD on 4be7e738) ----------------------------------------------------------------

test("Security D496 r5: Catch me up needs both sessions known, nonempty and equal; unknown storage or no page session sends nothing", async () => {
  const broken = { getItem() { throw new Error("SecurityError"); }, setItem() { throw new Error("SecurityError"); }, removeItem() {} };

  const unread = loadCatchupHarness();  // (a) the shared session can't be read at the tap
  unread.ctx.localStorage = broken;
  const b1 = unread.tap("product");
  assert.deepEqual([unread.undoShowing, b1.textContent, unread.toasts.at(-1)?.msg], [false, "↻ Catch me up", "Sign-in not confirmed yet — try again"]);
  await unread.closeWindow();
  assert.deepEqual([unread.posts.length, unread.busy()], [0, 0]);

  const later = loadCatchupHarness();  // (a) it becomes unreadable inside the window (another tab writes B meanwhile)
  const b2 = later.tap("product");
  later.ctx.localStorage = broken;
  await later.closeWindow();
  assert.deepEqual([later.posts.length, later.toasts.length, later.busy(), b2.textContent], [0, 0, 0, "↻ Catch me up"]);

  const empty = loadCatchupHarness();  // (b) no confirmed page session, B in storage
  vm.runInContext("steerSession = ''; localStorage.setItem(STEER_SESSION_KEY, 'B')", empty.ctx);
  const b3 = empty.tap("product");
  assert.deepEqual([empty.undoShowing, b3.textContent], [false, "↻ Catch me up"]);
  await empty.closeWindow();
  assert.deepEqual([empty.posts.length, empty.busy()], [0, 0]);

  const ok = loadCatchupHarness({ fetchImpl: answer(200, { ok: true, cooldown_until: soon() }) });  // control
  ok.tap("product");
  await ok.closeWindow();
  assert.equal(ok.posts.length, 1, "a stable session sends exactly once");
});
