import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const OFFLINE_JS = ["offline.js", "link.js"].map(f => fs.readFileSync(path.join(ROOT, "static/js", f), "utf8")).join("\n");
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
    setTimeout: (fn, ms) => setTimeout(fn, ms).unref(), // a page keeps asking for Steer; a test must be able to end
    clearTimeout,
    navigator: { onLine: true },
    // state.js (D441): these pages are past their sign-in check, so nothing is read-only.
    steerSession: "5e55aaaaaaaaaaaa",
    confirmedSession: () => "5e55aaaaaaaaaaaa",
    steerOpenConfirmed: true, steerReadOnly: () => false, steerReadOnlyLabel: () => "", syncReadOnly() {},
    UNDO_WINDOW_SECONDS: 12,
    UNDO_WINDOW_MS: 12000,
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
  vm.runInNewContext(fs.readFileSync(path.join(ROOT, "static/js/dump_delivery.js"), "utf8"), sandbox);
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
  sandbox.rememberSession("5e55aaaaaaaaaaaa");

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

test("A dump requires durable storage, even if the add request succeeds before the transaction aborts", async () => {
  for (const abort of [false, true]) {
    const { sandbox, toasts } = createSandbox();
    if (abort) sandbox.openOfflineDb = async () => ({ transaction() {
      const req = { result: 7 };
      const tx = { objectStore: () => ({ add: () => req }) };
      queueMicrotask(() => { req.onsuccess?.(); tx.onabort?.(); });
      return tx;
    } });
    const saved = await sandbox.queueOfflineAction({ endpoint: "/api/dump", payload: { text: "Review plan" } });
    assert.equal(saved, null);
    assert.match(toasts.at(-1).msg, /could not queue/i);
    assert.equal((await sandbox.idbListOutbox()).length, 0);
  }
});

test("Dump replay keeps its key across an interrupted send and an unconfirmed 200, and reports held drafts", async () => {
  for (const status of ["routed", "held"]) {
    const keys = [], replies = ["<html>", JSON.stringify({ status, rowid: -1, routes: [{ action: "route", code: "D1", owner: "ops" }] })];
    const { sandbox } = createSandbox({ fetch: async (_, opts) => {
      keys.push(opts.headers["X-Idempotency-Key"]);
      return { ok: true, status: 200, text: async () => replies.shift() };
    } });
    const key = "retry-example-42";
    const row = { id: 1, created_at: Date.now(), endpoint: "/api/dump", idempotency_key: key, payload: { text: "Review plan" }, status: "sending", dispatch_session: "5e55aaaaaaaaaaaa" };
    await sandbox.idbPutOutbox(row);
    assert.equal((await sandbox.drainOfflineOutbox()).sent, 0);
    assert.equal((await sandbox.idbListOutbox())[0].status, "queued");
    const result = await sandbox.drainOfflineOutbox();
    assert.deepEqual(keys, [key, key]);
    const remaining = await sandbox.idbListOutbox();
    if (status === "held") {
      assert.equal(result.conflicts, 1);
      assert.equal(remaining[0].status, "conflict");
      assert.match(remaining[0].conflict_message, /held/i);
    } else {
      assert.equal(result.sent, 1);
      assert.equal(remaining.length, 0);
    }
  }
});

test("An interrupted dump past the server's seven-day key lifetime needs review instead of another send", async () => {
  let calls = 0;
  const { sandbox } = createSandbox({ fetch: async () => { calls++; throw new TypeError("Load failed"); } });
  await sandbox.idbPutOutbox({ id: 2, created_at: Date.now() - 8 * 86400000, endpoint: "/api/dump",
    idempotency_key: "expired-test-key", payload: { text: "Review plan" }, status: "sending", dispatch_session: "5e55aaaaaaaaaaaa" });
  assert.equal((await sandbox.drainOfflineOutbox()).conflicts, 1);
  assert.equal(calls, 0);
});

for (const reason of ["expired", "held"]) {
  test(`An offline dump (${reason}) can be restored locally without sending or overwriting newer work`, async () => {
    const input = { value: "Newer work", focus() {} };
    let posts = 0;
    const { sandbox, stripEl } = createSandbox({
      steerSignedOut: false, dumpLinks: [], dumpAttachments: [], dumpOwnerUserSet: false,
      selectedDumpOwner: "ops", renderDumpAttachments() {}, syncComposer() {},
      fetch: async () => {
        posts++;
        return { ok: true, status: 200, text: async () => '{"status":"held"}' };
      },
    });
    sandbox.document.getElementById = id => id === "dumpInput" ? input : id === "offlineStrip" ? stripEl : null;
    const draft = { rawText: "Review plan", owner: "product", ownerUserSet: true, links: ["https://example.org"] };
    await sandbox.idbPutOutbox({ id: 4, created_at: Date.now(), endpoint: "/api/dump",
      first_dispatch_at: Date.now() - (reason === "expired" ? 8 : 1) * 86400000, status: "queued",
      idempotency_key: "restore-test-key", payload: { text: "product: Review plan" }, restore_draft: draft });
    assert.equal((await sandbox.drainOfflineOutbox()).conflicts, 1);
    const chip = stripEl.children.find(c => c.className === "offline-conflict");
    const actions = chip.children.find(c => c.className === "offline-conflict-actions");
    const restore = actions.children.find(b => b.textContent === "Restore draft");
    restore.onclick();
    assert.equal(input.value, "Newer work");
    assert.equal(sandbox.selectedDumpOwner, "ops");
    input.value = "";
    restore.onclick();
    assert.equal(input.value, draft.rawText);
    assert.equal(sandbox.selectedDumpOwner, "product");
    assert.deepEqual(sandbox.dumpLinks, draft.links);
    assert.equal((await sandbox.idbListOutbox())[0].status, "conflict");
    assert.equal(posts, reason === "expired" ? 0 : 1);
  });
}

test("A replay checks the current open after persisting the first dispatch", async () => {
  let posts = 0;
  const { sandbox } = createSandbox({ fetch: async () => { posts++; } });
  await sandbox.idbPutOutbox({ id: 2, created_at: Date.now(), endpoint: "/api/dump", first_dispatch_at: null,
    idempotency_key: "dispatch-test-key", payload: { text: "Review plan" }, status: "queued" });
  const put = sandbox.idbPutOutbox;
  sandbox.idbPutOutbox = async row => {
    const result = await put(row);
    if (row.status === "sending") sandbox.steerOpenConfirmed = false;
    return result;
  };
  await sandbox.drainOfflineOutbox();
  assert.ok((await sandbox.idbListOutbox())[0].first_dispatch_at > 0);
  assert.equal(posts, 0);
});

test("A suspended tab rechecks expiry after the outbox write, just before dispatch", async () => {
  let now = Date.now(), posts = 0;
  const { sandbox } = createSandbox({ Date: { now: () => now }, fetch: async () => { posts++; throw new Error("expired"); } });
  await sandbox.idbPutOutbox({ id: 3, created_at: now, endpoint: "/api/dump", first_dispatch_at: now,
    idempotency_key: "suspend-test-key", payload: { text: "Review plan" }, status: "sending", dispatch_session: "5e55aaaaaaaaaaaa" });
  const put = sandbox.idbPutOutbox;
  sandbox.idbPutOutbox = async row => {
    const result = await put(row);
    if (row.status === "sending") now += 8 * 86400000;
    return result;
  };
  await sandbox.drainOfflineOutbox();
  assert.equal(posts, 0);
  assert.equal((await sandbox.idbListOutbox())[0].status, "conflict");
});

test("Replay requires the original team and exact context before dropping a queued note", async () => {
  const ref = {kind:"tile",id:"swap"};
  for (const [owner, context, sent] of [["ops",{...ref,id:"disk"},0],["ops",null,0],["product",ref,0],["ops",ref,1]]) {
    const data = {status:"routed",rowid:-4,routes:[{action:"route",owner,code:"D5"}],context_ref:context};
    const {sandbox} = createSandbox({fetch:async()=>({ok:true,status:200,text:async()=>JSON.stringify(data)})});
    await sandbox.idbPutOutbox({id:1,created_at:Date.now(),endpoint:"/api/dump",status:"queued",
      payload:{owner:"ops",text:"Review the chart",context_ref:ref},idempotency_key:"example-review-key"});
    assert.equal((await sandbox.drainOfflineOutbox()).sent, sent);
    assert.equal((await sandbox.idbListOutbox()).length, 1-sent);
  }
});

test("Replay names a cancellation only from the desk's whole undone receipt; an ambiguous answer stays queued", async () => {
  const ref = {kind:"tile",id:"swap"}, route = {action:"route",owner:"ops",code:"D5"};
  const genuine = {status:"routed",rowid:-2,routes:[route],context_ref:ref};
  const whole = {status:"undone",undone:true,rowid:-2,routes:[]};
  const ambiguous = [{status:"undone"},{...whole,undone:"true"},{...whole,rowid:2},{...whole,rowid:-2.5},{...whole,routes:undefined},
    {...whole,routes:[route]},{...whole,status:"routed"},{status:"routed"},{...genuine,undone:true},{...genuine,undone:"yes"},
    {...genuine,routes:[]},{...genuine,routes:[{action:"route",owner:"ops"}]},
    // Only an absent field or literal false lets a receipt count; null, 0 and "false" are present.
    {...genuine,undone:null},{...genuine,undone:0},{...genuine,undone:"false"},
    {...genuine,context_ref:{...ref,id:"disk"},undone:null},{...genuine,context_ref:{...ref,id:"disk"},undone:true},
    {status:"held",undone:true},{status:"held",undone:null}];
  const outcomes = [[whole, "Undone. Nothing was delivered."], [{...genuine,context_ref:{...ref,id:"disk"}}, "Context not confirmed. Check History before resending."],
    [{...genuine,context_ref:{...ref,id:"disk"},undone:false}, "Context not confirmed. Check History before resending."],
    [{status:"held"}, "Held for possible sensitive content. Message not sent."],
    ...ambiguous.map(d => [d, null])];
  for (const [data, conflict] of outcomes) {
    const what = JSON.stringify(data), keys = [];
    let answer = data;
    const {sandbox} = createSandbox({fetch:async (url, init) => {
      keys.push(init?.headers?.["X-Idempotency-Key"]);
      return {ok:true,status:200,text:async()=>JSON.stringify(answer)};
    }});
    const first = Date.now() - 60000;
    await sandbox.idbPutOutbox({id:1,created_at:first - 1000,endpoint:"/api/dump",status:"queued",first_dispatch_at:first,
      dispatch_session:"",payload:{owner:"ops",text:"Review the chart",context_ref:ref},idempotency_key:"example-review-key"});
    assert.equal((await sandbox.drainOfflineOutbox()).sent, 0, what);
    const [row] = await sandbox.idbListOutbox();
    assert.deepEqual([row.idempotency_key, row.first_dispatch_at], ["example-review-key", first], what);
    if (conflict) {
      assert.deepEqual([row.status, row.conflict_message], ["conflict", conflict], what);
      continue;
    }
    assert.equal(row.status, "queued", what);
    assert.ok(!row.conflict_message, what);
    answer = genuine; // the desk replays the original receipt for the same key
    assert.equal((await sandbox.drainOfflineOutbox()).sent, 1, what);
    assert.equal((await sandbox.idbListOutbox()).length, 0, what);
    assert.deepEqual(keys, ["example-review-key", "example-review-key"], what);
  }
});

test("Auto replay: held and legacy clarification answers carrying any cancellation flag stay queued", async () => {
  const legacy = {status:"needs_clarify",route_method:"clarify",rowid:-2,routes:[],confirm_required:[]};
  const genuine = {...legacy,clarify_code:"C5"};
  const outcomes = [
    [legacy, "This may already have a workspace question. Check before resending."],
    [{...legacy,undone:false}, "This may already have a workspace question. Check before resending."],
    [{status:"held"}, "Held for possible sensitive content. Message not sent."],
    [{status:"undone",undone:true,rowid:-2,routes:[]}, "Undone. Nothing was delivered."],
    ...[{...legacy,undone:true},{...legacy,undone:null},{...legacy,undone:0},{status:"held",undone:true},{status:"held",undone:null},
      {...genuine,undone:true},{...genuine,undone:null}].map(d => [d, null]),
  ];
  for (const [data, conflict] of outcomes) {
    const what = JSON.stringify(data), keys = [];
    let answer = data;
    const {sandbox} = createSandbox({fetch:async (url, init) => {
      keys.push(init?.headers?.["X-Idempotency-Key"]);
      return {ok:true,status:200,text:async()=>JSON.stringify(answer)};
    }});
    const first = Date.now() - 60000;
    await sandbox.idbPutOutbox({id:1,created_at:first - 1000,endpoint:"/api/dump",status:"queued",first_dispatch_at:first,
      dispatch_session:"",payload:{text:"Which team should take the swap?"},idempotency_key:"example-auto-key"});
    assert.equal((await sandbox.drainOfflineOutbox()).sent, 0, what);
    const [row] = await sandbox.idbListOutbox();
    assert.deepEqual([row.idempotency_key, row.first_dispatch_at], ["example-auto-key", first], what);
    if (conflict) {
      assert.deepEqual([row.status, row.conflict_message], ["conflict", conflict], what);
      continue;
    }
    assert.equal(row.status, "queued", what);
    assert.ok(!row.conflict_message, what);
    answer = genuine;
    assert.equal((await sandbox.drainOfflineOutbox()).sent, 1, what);
    assert.equal((await sandbox.idbListOutbox()).length, 0, what);
    assert.deepEqual(keys, ["example-auto-key", "example-auto-key"], what);
  }
});
