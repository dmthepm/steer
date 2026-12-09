import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(import.meta.dirname, "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

function makeBtn(label = "↻ Catch me up") {
  const classes = new Set(["btn-catchup"]);
  return {
    textContent: label,
    disabled: false,
    isConnected: true,
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      contains: (c) => classes.has(c),
    },
  };
}

function loadCatchupHarness({ online = true, fetchImpl } = {}) {
  const toasts = [];
  const rerenders = [];
  let loadStateCalls = 0;
  let hapticCalls = 0;
  const nav = { onLine: online };
  const ctx = vm.createContext({
    console,
    setTimeout,
    clearTimeout,
    AbortController,
    Date,
    Math,
    JSON,
    Promise,
    Set,
    Map,
    Array,
    Object,
    Error,
    TypeError,
    encodeURIComponent,
    navigator: nav,
    window: {},
    document: { getElementById: () => null, querySelector: () => null },
    catchupCooldowns: {},
    esc: (s) => String(s ?? ""),
    ownerName: (o) => ({ product: "Product", ops: "Ops" }[o] || o),
    triggerHaptic: () => { hapticCalls += 1; },
    toast: (msg, fn, dur) => { toasts.push({ msg, hasAction: Boolean(fn), dur }); },
    loadState: async () => { loadStateCalls += 1; },
    rerenderSystemTeamCatchup: (own) => { rerenders.push(own); },
    fetch: fetchImpl || (async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) })),
  });
  ctx.window = ctx;
  ctx.SteerCore = core;
  vm.runInContext(read("static/js/offline.js"), ctx, { filename: "offline.js" });
  vm.runInContext(read("static/js/api.js"), ctx, { filename: "api.js" });
  ctx.loadState = async () => { loadStateCalls += 1; };
  return {
    ctx,
    nav,
    toasts,
    rerenders,
    get loadStateCalls() { return loadStateCalls; },
    get hapticCalls() { return hapticCalls; },
    setFetch(fn) { ctx.fetch = fn; },
  };
}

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

test("Catch me up: in-flight Sending… + double-tap guard + 200 success toast and button lock", async () => {
  let resolveFetch;
  const calls = [];
  const h = loadCatchupHarness({
    fetchImpl: (url, opts) => {
      calls.push({ url, opts });
      return new Promise((resolve) => { resolveFetch = resolve; });
    },
  });
  const btn = makeBtn("↻ Catch me up");
  const ev = { stopPropagation() {}, preventDefault() {}, currentTarget: btn };
  const p1 = h.ctx.requestWorkspaceCatchup(ev, "product");
  assert.equal(btn.disabled, true, "disabled immediately while in-flight");
  assert.equal(btn.textContent, "Sending…", "immediate in-flight label");
  assert.equal(calls.length, 1);
  assert.ok(calls[0].opts.signal, "attaches AbortController timeout signal");

  // Rapid second tap while in-flight must be ignored.
  await h.ctx.requestWorkspaceCatchup(ev, "product");
  assert.equal(calls.length, 1);

  const future = new Date(Date.now() + 300000).toISOString();
  resolveFetch({
    ok: true,
    status: 200,
    json: async () => ({ ok: true, cooldown_until: future, waiting_codes: ["P1", "P2"] }),
  });
  await p1;

  assert.equal(h.toasts.length, 1);
  assert.equal(h.toasts[0].msg, "Asked Product to catch you up on 2 requests");
  assert.equal(btn.disabled, true);
  assert.equal(btn.textContent, "✓ Requested");
  assert.equal(btn.classList.contains("is-requested"), true);
  assert.deepEqual(h.rerenders, ["product"]);
  assert.equal(h.loadStateCalls, 1);
});

test("Catch me up: 429 cooldown toast and server 503 error toast + clean button restore", async () => {
  const future = new Date(Date.now() + 300000).toISOString();
  const h = loadCatchupHarness({
    fetchImpl: async () => ({ ok: false, status: 429, json: async () => ({ ok: false, cooldown_until: future }) }),
  });
  const btn429 = makeBtn("↻ Catch me up");
  await h.ctx.requestWorkspaceCatchup({ stopPropagation() {}, preventDefault() {}, currentTarget: btn429 }, "product");
  assert.equal(h.toasts.at(-1).msg, "Already asked Product · catch-up on its way");
  assert.equal(btn429.textContent, "✓ Requested");
  assert.equal(btn429.disabled, true);

  // Server 503 error -> clear toast + button restored to original label & enabled.
  h.setFetch(async () => ({ ok: false, status: 503, json: async () => ({ ok: false, error: "queue busy" }) }));
  const btn503 = makeBtn("Run now");
  await h.ctx.requestWorkspaceCatchup({ stopPropagation() {}, preventDefault() {}, currentTarget: btn503 }, "ops");
  assert.equal(h.toasts.at(-1).msg, "Couldn't ask Ops: queue busy");
  assert.equal(btn503.disabled, false);
  assert.equal(btn503.textContent, "Run now");
});

test("Catch me up: offline upfront check and network/timeout fetch throws show graceful toasts and restore button", async () => {
  let fetches = 0;
  const h = loadCatchupHarness({
    online: false,
    fetchImpl: async () => { fetches += 1; throw new TypeError("Load failed"); },
  });
  const btnOff = makeBtn("↻ Catch me up");
  await h.ctx.requestWorkspaceCatchup({ stopPropagation() {}, preventDefault() {}, currentTarget: btnOff }, "product");
  assert.equal(fetches, 0, "short-circuits cleanly when navigator.onLine === false");
  assert.equal(h.toasts.at(-1).msg, "Offline — couldn't reach Product");
  assert.equal(btnOff.disabled, false);
  assert.equal(btnOff.textContent, "↻ Catch me up");

  // Online according to navigator, but fetch throws TypeError ("Load failed" on iOS WebKit).
  h.nav.onLine = true;
  const btnNet = makeBtn("↻ Catch me up");
  await h.ctx.requestWorkspaceCatchup({ stopPropagation() {}, preventDefault() {}, currentTarget: btnNet }, "product");
  assert.equal(fetches, 1);
  assert.equal(h.toasts.at(-1).msg, "Couldn't reach Product — try again when back online");
  assert.doesNotMatch(h.toasts.at(-1).msg, /Load failed|TypeError/);
  assert.equal(btnNet.disabled, false);
  assert.equal(btnNet.textContent, "↻ Catch me up");

  // AbortError (timeout) also produces the graceful unreachable toast and restores the button.
  h.setFetch(async () => { throw Object.assign(new Error("The operation was aborted"), { name: "AbortError" }); });
  const btnTimeout = makeBtn("Run now");
  await h.ctx.requestWorkspaceCatchup({ stopPropagation() {}, preventDefault() {}, currentTarget: btnTimeout }, "ops");
  assert.equal(h.toasts.at(-1).msg, "Couldn't reach Ops — try again when back online");
  assert.equal(btnTimeout.disabled, false);
  assert.equal(btnTimeout.textContent, "Run now");
});

test("Catch me up: settled POST (200 and 429) releases mutation guard even when /api/state GET stalls indefinitely", async () => {
  for (const status of [200, 429]) {
    let postCount = 0;
    let stateGetCount = 0;
    const h = loadCatchupHarness({
      fetchImpl: async (url) => {
        if (String(url).includes("/catchup")) {
          postCount += 1;
          return {
            ok: status === 200,
            status,
            json: async () => ({
              ok: status === 200,
              cooldown_until: new Date(Date.now() + 60000).toISOString(),
              waiting_codes: [],
            }),
          };
        }
        // Simulate a permanently stalled /api/state GET (never resolves).
        stateGetCount += 1;
        return new Promise(() => {});
      },
    });
    // Also override loadState to issue the real hanging GET via ctx.fetch.
    h.ctx.loadState = () => h.ctx.fetch("/api/state");

    const btn1 = makeBtn("↻ Catch me up");
    await h.ctx.requestWorkspaceCatchup({ stopPropagation() {}, preventDefault() {}, currentTarget: btn1 }, "product");
    assert.equal(postCount, 1);
    assert.equal(stateGetCount, 1, "background refresh was kicked off without blocking POST settlement");
    assert.deepEqual(h.rerenders, ["product"], "team catch-up button rerendered immediately");

    // Simulate cooldown expiry while the first /api/state GET is STILL pending: a second catch-up MUST NOT be blocked.
    h.ctx.catchupCooldowns = {};
    const btn2 = makeBtn("↻ Catch me up");
    await h.ctx.requestWorkspaceCatchup({ stopPropagation() {}, preventDefault() {}, currentTarget: btn2 }, "product");
    assert.equal(postCount, 2, `status ${status}: second catch-up must not be locked out by stalled /api/state GET`);
  }
});
