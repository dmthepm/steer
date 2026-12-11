import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const OFFLINE_JS = fs.readFileSync(path.join(ROOT, "static/js/offline.js"), "utf8");
const API_JS = fs.readFileSync(path.join(ROOT, "static/js/api.js"), "utf8");

function makeDomNode(tag = "div") {
  const node = {
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    type: "",
    disabled: false,
    hidden: false,
    style: {},
    children: [],
    attrs: {},
    onclick: null,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    appendChild(child) { this.children.push(child); return child; },
    replaceChildren(...items) { this.children = items; },
  };
  return node;
}

function createSandbox(overrides = {}) {
  const stripEl = makeDomNode("div");
  const toasts = [];
  const openedDetails = [];
  const sandbox = {
    console,
    Date,
    setTimeout,
    clearTimeout,
    navigator: { onLine: true },
    // state.js (D441): these pages are past their sign-in check, so nothing is read-only.
    steerOpenConfirmed: true, steerReadOnly: () => false, steerReadOnlyLabel: () => "", syncReadOnly() {},
    UNDO_WINDOW_SECONDS: 6,
    UNDO_WINDOW_MS: 6000,
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/,
    allItems: [],
    parkedActionItems: [],
    snoozedItems: [],
    newlyArrivedCodes: new Set(),
    activeDetailItem: null,
    lastTapPos: null,
    steerAttachments: Object.create(null),
    steerLinks: Object.create(null),
    document: {
      hidden: false,
      getElementById(id) {
        if (id === "offlineStrip") return stripEl;
        return null;
      },
      createElement(tag) { return makeDomNode(tag); },
    },
    triggerHaptic: () => {},
    spawnBurst: () => {},
    clearShownNotification: () => {},
    closeDetail: () => {},
    renderFilters: () => {},
    renderDeck: () => {},
    formatDecisionUndoSummary: (dec) => (dec === "done" ? "Marked Done" : `Decided ${dec}`),
    showUndoToast: (msg) => { toasts.push({ msg, undo: true }); },
    toast: (msg) => { toasts.push({ msg }); },
    loadState: async () => { throw new Error("Inspect must not block on loadState"); },
    openDetail: (code, item, opts) => { openedDetails.push({ code, item, opts }); },
    _hideSystemPage: () => {},
    closeLightbox: () => {},
    closeSnooze: () => {},
    ...overrides,
  };
  sandbox.window = sandbox;
  vm.runInNewContext(OFFLINE_JS, sandbox, { filename: "offline.js" });
  return { sandbox, stripEl, toasts, openedDetails };
}

test("Online POST /api/decide sends X-Idempotency-Key and reuses the exact same key on offline fallback + drain", async () => {
  const requests = [];
  let attempt = 0;
  const { sandbox } = createSandbox({
    allItems: [{ code: "A42", kind: "action", revision_count: 1, subject: "Rotate key" }],
    fetch: async (url, opts = {}) => {
      requests.push({ url, opts });
      attempt += 1;
      if (attempt === 1) {
        // Simulate server committing A42 while client socket drops (BrokenPipeError / Load failed)
        throw new TypeError("Load failed");
      }
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ code: "A42", status: "delivered", reply: "Done" }),
      };
    },
    loadState: async () => {},
  });
  vm.runInNewContext(API_JS, sandbox, { filename: "api.js" });

  await sandbox.decide("A42", "done");

  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, "/api/decide");
  const initialKey = requests[0].opts.headers["X-Idempotency-Key"];
  assert.match(initialKey, /^[A-Za-z0-9_-]{8,64}$/, "initial POST /api/decide must send X-Idempotency-Key");

  const outbox = await sandbox.idbListOutbox();
  assert.equal(outbox.length, 1);
  assert.equal(outbox[0].idempotency_key, initialKey, "queued offline fallback must preserve the exact initial idempotency_key");

  const res = await sandbox.drainOfflineOutbox();
  assert.equal(res.sent, 1);
  assert.equal(res.conflicts, 0);
  assert.equal(requests.length, 2);
  assert.equal(requests[1].opts.headers["X-Idempotency-Key"], initialKey, "outbox retry must replay the exact same X-Idempotency-Key");
});

test("Offline retry reconciles 404 open item not found when card is already closed with the exact same reply, but flags mismatches", async () => {
  const serverItems = {
    A10: { code: "A10", status: "delivered", reply_text: "Done" },
    D20: { code: "D20", status: "delivered", reply_text: "Option A" },
  };
  const { sandbox, stripEl, openedDetails } = createSandbox({
    fetch: async (url, opts = {}) => {
      if (url === "/api/decide") {
        const body = JSON.parse(opts.body);
        return {
          ok: false,
          status: 404,
          text: async () => JSON.stringify({ error: `open item not found: '${body.code}'` }),
        };
      }
      if (url.startsWith("/api/item/")) {
        const code = decodeURIComponent(url.slice("/api/item/".length));
        const it = serverItems[code];
        if (!it) return { ok: false, status: 404, text: async () => "{}" };
        return { ok: true, status: 200, json: async () => it };
      }
      throw new Error("unexpected url " + url);
    },
    loadState: async () => {},
  });

  await sandbox.queueOfflineAction({
    endpoint: "/api/decide",
    payload: { code: "A10", decision: "done", note: "" },
    label: "Marked Done",
    card_code: "A10",
  });
  await sandbox.queueOfflineAction({
    endpoint: "/api/decide",
    payload: { code: "D20", decision: "option", note: "Option B" },
    label: "Chose Option B",
    card_code: "D20",
  });

  const drained = await sandbox.drainOfflineOutbox();
  assert.equal(drained.sent, 1, "A10 matching Done must reconcile cleanly without conflict");
  assert.equal(drained.conflicts, 1, "D20 conflicting Option B vs Option A must stay a conflict");

  const remaining = await sandbox.idbListOutbox();
  assert.equal(remaining.length, 1);
  assert.equal(remaining[0].card_code, "D20");
  assert.equal(remaining[0].status, "conflict");
  assert.match(remaining[0].conflict_message, /Already delivered.*Option A/i);

  // Inspect button on the conflict chip opens D20 directly via /api/item/D20 without calling loadState
  const chip = stripEl.children.find(c => c.className === "offline-conflict");
  assert.ok(chip, "conflict chip rendered");
  const actionsWrap = chip.children.find(c => c.className === "offline-conflict-actions");
  const inspectBtn = actionsWrap.children.find(b => b.textContent === "Inspect");
  assert.ok(inspectBtn && typeof inspectBtn.onclick === "function", "Inspect button wired");

  await inspectBtn.onclick();
  await new Promise(r => setTimeout(r, 0));

  assert.equal(openedDetails.length, 1, "Inspect must open Detail directly for closed/conflicted card");
  assert.equal(openedDetails[0].code, "D20");
  assert.equal(openedDetails[0].item.reply_text, "Option A");
  assert.equal(openedDetails[0].opts.offlineConflict.id, remaining[0].id);
  assert.equal(inspectBtn.disabled, false);
  assert.equal(inspectBtn.textContent, "Inspect");
});

test("Inspect falls back cleanly to local cached snapshot or shows clear toast when card is missing", async () => {
  const { sandbox, toasts, openedDetails } = createSandbox({
    fetch: async () => ({ ok: false, status: 404, text: async () => "{}" }),
  });

  // 1. Cached snapshot fallback works even if server returns 404 or is unreachable, for the sign-in
  //    that stored it (D441): a snapshot is bound to its session and opened only for that session.
  const row = { id: 7, card_code: "A99", label: "Marked Done", conflict_message: "open item not found: 'A99'" };
  await sandbox.saveOfflineSnapshot({
    items: [],
    recent: [{ code: "A99", status: "delivered", subject: "Cached closed card", reply_text: "Done" }],
  }, null, "sess-one");
  assert.equal(await sandbox.inspectOfflineConflict(row), false, "no confirmed session: the stored card stays shut");
  sandbox.confirmedSession = () => "sess-two";
  assert.equal(await sandbox.inspectOfflineConflict(row), false, "another session: the stored card stays shut");
  assert.equal(openedDetails.length, 0);
  toasts.length = 0;
  sandbox.confirmedSession = () => "sess-one";
  const okCached = await sandbox.inspectOfflineConflict(row);
  assert.equal(okCached, true);
  assert.equal(openedDetails.length, 1);
  assert.equal(openedDetails[0].code, "A99");

  // 2. Truly missing card shows actionable toast instead of failing silently
  const okMissing = await sandbox.inspectOfflineConflict({
    id: 8,
    card_code: "Z99",
    label: "Marked Done",
    conflict_message: "open item not found: 'Z99'",
  });
  assert.equal(okMissing, false);
  assert.ok(toasts.some(t => /Z99.*Discard/i.test(t.msg)), "missing card must toast clear guidance");
});
