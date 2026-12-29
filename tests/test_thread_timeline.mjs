// Card Detail Thread, newest turn first: the 2 newest turns show, older ones fold behind one "Show N earlier"
// tap (then "Hide earlier"). SteerCore.threadTimeline owns the order and the fold for the PWA and Herdr alike;
// the PWA keeps the open card's choice across re-renders and starts any other card (or a reopen) folded.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

/** n turns T1..Tn, oldest first (the server's order), each a minute apart; T1 is the answered root. */
function turns(n, over = {}) {
  return Array.from({ length: n }, (_, i) => ({
    code: `T${i + 1}`, kind: "card", subject: `Turn ${i + 1}`, provider: "claude",
    created_at: new Date(Date.UTC(2026, 11, 8, 10, i)).toISOString(),
    ...(i ? { parent_code: `T${i}` } : { has_options: true, state: "answered", reply: "A: Keep Redis", decision_intent: "decision",
      resolved_at: new Date(Date.UTC(2026, 11, 8, 10, 0, 30)).toISOString() }),
    ...(over[i + 1] || {}),
  }));
}
const codes = (list) => list.map((t) => t.entry.code);

// ---- SteerCore.threadTimeline -------------------------------------------------------------------------------

test("core: 0, 1 and 2 turns never fold", () => {
  for (const n of [0, 1, 2]) {
    const tl = core.threadTimeline(turns(n), n ? `T${n}` : "");
    assert.equal(tl.hiddenCount, 0);
    assert.equal(tl.toggle, null, `${n} turns: no toggle`);
    assert.deepEqual(codes(tl.recent), turns(n).map((e) => e.code).reverse());
    assert.deepEqual(tl.earlier, []);
  }
  assert.equal(core.THREAD_VISIBLE_DEFAULT, 2);
  assert.equal(core.threadTimeline(null).turns.length, 0, "a missing thread is empty, not a throw");
});

test("core: 5 turns read newest first, 2 show, 3 fold behind Show 3 earlier; expanded flips to Hide earlier", () => {
  const tl = core.threadTimeline(turns(5), "T5");
  assert.deepEqual(codes(tl.turns), ["T5", "T4", "T3", "T2", "T1"]);
  assert.deepEqual(tl.turns.map((t) => t.index), [4, 3, 2, 1, 0], "index is the stable chronological position");
  assert.deepEqual(codes(tl.recent), ["T5", "T4"]);
  assert.deepEqual(codes(tl.earlier), ["T3", "T2", "T1"]);
  assert.deepEqual([tl.hiddenCount, tl.expanded, tl.toggle], [3, false, { label: "Show 3 earlier", expanded: false }]);
  const open = core.threadTimeline(turns(5), "T5", true);
  assert.deepEqual(codes(open.recent).concat(codes(open.earlier)), ["T5", "T4", "T3", "T2", "T1"]);
  assert.deepEqual([open.expanded, open.toggle], [true, { label: "Hide earlier", expanded: true }]);
  assert.equal(core.threadToggleLabel(1, false), "Show 1 earlier");
});

test("core: order follows created_at, not arrival; ties and unparsable stamps keep the server's order reversed", () => {
  const shuffled = turns(4);
  [shuffled[1], shuffled[3]] = [shuffled[3], shuffled[1]];
  assert.deepEqual(codes(core.threadTimeline(shuffled, "T4").turns), ["T4", "T3", "T2", "T1"]);
  const tie = turns(3, { 2: { created_at: turns(3)[2].created_at } });
  assert.deepEqual(codes(core.threadTimeline(tie).turns), ["T3", "T2", "T1"], "a tie puts the later server row first");
  const bad = turns(3, { 2: { created_at: "" } });
  assert.deepEqual(codes(core.threadTimeline(bad).turns), ["T3", "T2", "T1"]);
});

test("core: an older open card never folds away; the window stretches down to it", () => {
  const tl = core.threadTimeline(turns(6), "T2");
  assert.deepEqual(codes(tl.recent), ["T6", "T5", "T4", "T3", "T2"]);
  assert.deepEqual(codes(tl.earlier), ["T1"]);
  assert.equal(tl.toggle.label, "Show 1 earlier");
  assert.equal(core.threadTimeline(turns(3), "T1").toggle, null, "the oldest open card shows everything");
  assert.equal(core.threadTimeline(turns(3), "T9", true).expanded, true, "an unknown code keeps the default window");
});

test("core: the open card is found whatever case its stored code is in (D422 r6)", () => {
  // The server lists thread turns in capitals; Detail holds the open row's code as stored. On 2614033 the two
  // were compared with ===, so an open `t2` matched no turn: it lost Active and folded away under Earlier.
  for (const open of ["t2", "T2", " t2 "]) {
    const tl = core.threadTimeline(turns(6), open);
    assert.deepEqual(codes(tl.turns.filter((t) => t.current)), ["T2"], `${open}: exactly one current turn`);
    assert.deepEqual(codes(tl.recent), ["T6", "T5", "T4", "T3", "T2"], `${open}: the window stretches down to it`);
    assert.deepEqual(codes(tl.earlier), ["T1"]);
  }
  const lower = turns(6, { 2: { code: "t2" } });
  assert.deepEqual(codes(core.threadTimeline(lower, "T2").recent).at(-1), "t2", "and the other way round");
  // Nothing is current without an open code, and a code is never matched by prefix or by type coercion.
  for (const open of ["", null, undefined, 2, "T", "T22", ["T2"]]) {
    assert.deepEqual(core.threadTimeline(turns(6), open).turns.filter((t) => t.current), [], JSON.stringify(open));
  }
  assert.deepEqual(core.threadTimeline([{ code: 2 }, { code: null }, {}], "2").turns.filter((t) => t.current), []);
});

// ---- PWA: real openDetail on a tiny DOM -----------------------------------------------------------------------

function makeDoc() {
  const byId = new Map();
  function node(tag, attrs = {}) {
    const cls = new Set(String(attrs.class || "").split(/\s+/).filter(Boolean));
    const n = {
      tagName: tag.toUpperCase(), attrs: { ...attrs }, children: [], parentElement: null, hidden: "hidden" in attrs, _text: "",
      dataset: Object.fromEntries(Object.entries(attrs).filter(([k]) => k.startsWith("data-"))
        .map(([k, v]) => [k.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase()), v])),
      style: {}, classList: { add: (...c) => c.forEach((x) => cls.add(x)), remove: (...c) => c.forEach((x) => cls.delete(x)), contains: (c) => cls.has(c) },
      get parentNode() { return n.parentElement; },
      get textContent() { return n._text + n.children.map((c) => c.textContent).join(""); },
      set textContent(v) { n.children = []; n._text = String(v); },
      set innerHTML(v) { n.children = []; parse(n, String(v)); },
      setAttribute(k, v) { n.attrs[k] = String(v); }, getAttribute: (k) => n.attrs[k] ?? null,
      closest(sel) { let c = n; while (c && !match(c, sel)) c = c.parentElement; return c; },
      querySelectorAll(sel) { const out = []; const walk = (p) => p.children.forEach((c) => { if (match(c, sel)) out.push(c); walk(c); }); walk(n); return out; },
      querySelector(sel) { return n.querySelectorAll(sel)[0] || null; },
    };
    if (attrs.id) byId.set(attrs.id, n);
    return n;
  }
  const match = (n, sel) => (sel.startsWith(".") ? n.classList.contains(sel.slice(1)) : n.tagName === sel.toUpperCase());
  function parse(root, src) {
    const stack = [root];
    const re = /<(\/?)([a-zA-Z0-9-]+)((?:\s+[^\s=>/]+(?:="[^"]*")?)*)\s*(\/?)>/g;
    let m, last = 0;
    while ((m = re.exec(src))) {
      const text = src.slice(last, m.index).trim();
      if (text) stack.at(-1)._text += text;
      last = re.lastIndex;
      if (m[1]) { if (stack.length > 1) stack.pop(); continue; }
      const attrs = Object.fromEntries([...m[3].matchAll(/([^\s=]+)(?:="([^"]*)")?/g)].map((a) => [a[1], a[2] ?? ""]));
      const el = node(m[2].toLowerCase(), attrs);
      el.parentElement = stack.at(-1);
      stack.at(-1).children.push(el);
      if (!m[4] && !["path", "circle", "polyline", "line", "rect", "img", "input", "br"].includes(el.tagName.toLowerCase())) stack.push(el);
    }
  }
  const page = node("div", { id: "detailPage" });
  page.setAttribute = (k, v) => { page.attrs[k] = String(v); };
  return { node, page, getElementById: (id) => (id === "detailPage" ? page : byId.get(id) || null) };
}

function loadPwa(items) {
  const dom = makeDoc();
  const log = { opened: [], owners: [] };
  const ctx = {
    // state.js (D441): these pages are past their sign-in check, so nothing is read-only.
    steerOpenConfirmed: true, steerReadOnly: () => false, steerReadOnlyLabel: () => "", syncReadOnly() {},
    console, URL, JSON, Intl, Date, Math, Promise, Set, Map, Number, String, Object, Array,
    setTimeout: () => 0, clearTimeout() {}, requestAnimationFrame: () => 0,
    window: { SteerCore: core, addEventListener() {} },
    document: { getElementById: dom.getElementById, addEventListener() {}, querySelectorAll: () => [], querySelector: () => null },
    navigator: { onLine: true },
    localStorage: { getItem: () => null, setItem() {} }, sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    WORKSPACE_LIST: [{ id: "product", label: "Product", letter: "P", kind: "workspace" }], WORKSPACE_ENRICHMENT: {},
    OWNER_LABELS: { product: "Product" }, OWNER_NAME: "Operator", ownerName: (o) => ({ product: "Product" }[o] || o), pulseTeams: {},
    allItems: items, parkedActionItems: [], snoozedItems: [], waitingItems: [], activeDetailItem: null, activeDetailCode: null,
    viewEpoch: 1, userChangedView: false, activeOwner: "all", lastSystemData: {},
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/, DUMP_SUBJECT_SENTINEL: "operator-dump", UNDO_WINDOW_MS: 12000, UNDO_WINDOW_SECONDS: 12,
    LOCAL_OWNER: "ops",
  };
  vm.createContext(ctx);
  for (const f of ["owner_chip.js", "ui_helpers.js", "deck.js", "detail.js"]) vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  Object.assign(ctx, {
    hideLiveBanner() {}, _hideSystemPage() {}, clearShownNotification() {}, _syncBodyOverflow() {}, refreshHistoryShown() {}, canHideWaiting: () => false, bindFixResend() {},
    openArchivedCard: (code, _epoch, owner) => { log.opened.push(code); log.owners.push(owner); return Promise.resolve(true); },
  });
  // closeDetail's sheet teardown, as state.js does it.
  ctx._hideDetailPage = () => { ctx.activeDetailCode = null; ctx.activeDetailItem = null; };
  vm.runInContext("_hideDetailPage = globalThis._hideDetailPage; activeDetailCode = null;", ctx);
  const open = (code) => vm.runInContext(`openDetail(${JSON.stringify(code)})`, ctx);
  const ol = () => dom.page.querySelector(".detail-thread").querySelector("ol");
  /** Card codes of the visible turn rows, top to bottom. */
  const shown = () => ol().children.filter((li) => !li.hidden && li.dataset.threadCode).map((li) => li.dataset.threadCode);
  const allRows = () => ol().children.filter((li) => li.dataset.threadCode).map((li) => li.dataset.threadCode);
  const btn = () => ol().querySelector(".thread-more-btn");
  return { ctx, dom, log, open, ol, shown, allRows, btn };
}

/** Run an inline onclick with `this` bound to the element, like the browser does. */
function click(ctx, el) {
  ctx.__el = el;
  return vm.runInContext(`(function () { ${el.getAttribute("onclick")} }).call(globalThis.__el)`, ctx);
}

const card = (code, thread, over = {}) => ({
  code, owner: "product", kind: "question", status: "open", subject: `Card ${code}`, provider: "claude",
  created_at: thread.find((e) => e.code === code)?.created_at || "2026-12-08T10:00:00Z", thread, ...over,
});

test("PWA: 0, 1 and 2 turns render no toggle (and 0/1 render no Thread at all)", () => {
  for (const n of [0, 1]) {
    const { dom, open } = loadPwa([card("T1", turns(n))]);
    open("T1");
    assert.equal(dom.page.querySelector(".detail-thread"), null, `${n} turns: no Thread section`);
  }
  const { open, shown, btn } = loadPwa([card("T2", turns(2))]);
  open("T2");
  assert.deepEqual(shown(), ["T2", "T1"], "newest first");
  assert.equal(btn(), null);
});

test("PWA: 5 turns show T5, T4 then Show 3 earlier; one tap reveals all 5 newest first and flips to Hide earlier", () => {
  const { ctx, open, ol, shown, allRows, btn } = loadPwa([card("T5", turns(5))]);
  open("T5");
  assert.deepEqual(allRows(), ["T5", "T4", "T3", "T2", "T1"], "the DOM order is newest first");
  assert.deepEqual(shown(), ["T5", "T4"]);
  const items = ol().children;
  const btnLi = items.findIndex((li) => li.classList.contains("thread-more"));
  assert.equal(btnLi, 2, "the toggle sits right under the 2 newest turns, above the folded ones");
  assert.equal(btn().textContent, "Show 3 earlier");
  assert.equal(btn().getAttribute("aria-expanded"), "false");
  assert.equal(btn().getAttribute("type"), "button");
  const youRow = items.find((li) => li.classList.contains("thread-you"));
  assert.ok(youRow.hidden && youRow.classList.contains("thread-earlier"), "the root's reply folds with its card");
  assert.ok(items.indexOf(youRow) > items.findIndex((li) => li.dataset.threadCode === "T1"), "your reply stays right under its card");
  assert.match(items[0].querySelector(".thread-pill").textContent, /Active/, "the open card is the top row");

  click(ctx, btn());
  assert.deepEqual(shown(), ["T5", "T4", "T3", "T2", "T1"]);
  assert.equal(youRow.hidden, false);
  assert.equal(btn().textContent, "Hide earlier");
  assert.equal(btn().getAttribute("aria-expanded"), "true");

  click(ctx, btn());
  assert.deepEqual(shown(), ["T5", "T4"], "Hide earlier folds back to 2");
  assert.equal(btn().textContent, "Show 3 earlier");
});

test("PWA: a poll re-render of the open card keeps it expanded; another card, or a reopen, starts folded", () => {
  const thread = turns(5);
  const { ctx, open, shown, btn } = loadPwa([card("T5", thread), card("T4", thread)]);
  open("T5");
  click(ctx, btn());
  open("T5"); // the 8s poll re-renders the same open card
  assert.deepEqual(shown(), ["T5", "T4", "T3", "T2", "T1"]);
  assert.equal(btn().textContent, "Hide earlier");
  assert.equal(btn().getAttribute("aria-expanded"), "true");

  open("T4"); // switch cards
  assert.deepEqual(shown(), ["T5", "T4"]);
  assert.equal(btn().textContent, "Show 3 earlier");
  open("T5"); // and back: folded again, nothing leaks from the earlier tap
  assert.equal(btn().textContent, "Show 3 earlier");

  click(ctx, btn());
  vm.runInContext("closeDetail()", ctx);
  open("T5"); // reopen after a close
  assert.deepEqual(shown(), ["T5", "T4"]);
});

test("PWA: tapping any shown or revealed turn still opens that card", () => {
  const { ctx, log, ol, open, btn } = loadPwa([card("T5", turns(5))]);
  open("T5");
  const row = (code) => ol().children.find((li) => li.dataset.threadCode === code).querySelector("button");
  click(ctx, row("T4"));
  click(ctx, btn());
  click(ctx, row("T1"));
  click(ctx, row("T5"));
  assert.deepEqual(log.opened, ["T4", "T1", "T5"]);
});

test("D422 R3-1 PWA: a thread turn opens in the open card's own workspace, never by code alone", () => {
  // A legacy import can leave one code in two workspaces. The thread was walked inside this card's workspace, so
  // every turn is opened there too.
  const { ctx, log, ol, open } = loadPwa([card("T3", turns(3), { owner: "personal" })]);
  open("T3");
  const rows = ol().children.filter((li) => li.dataset.threadCode);
  assert.deepEqual(rows.map((li) => [li.dataset.threadCode, li.dataset.threadOwner]), [["T3", "personal"], ["T2", "personal"], ["T1", "personal"]]);
  click(ctx, rows[1].querySelector("button"));
  assert.deepEqual([log.opened, log.owners], [["T2"], ["personal"]]);
  assert.doesNotMatch(read("static/js/detail.js"), /openArchivedCard\(this\.parentNode\.dataset\.threadCode\)/, "no thread turn is opened by code alone");
});

test("D422 r6 PWA: an open card whose stored code is lowercase keeps Active and never folds under Earlier", () => {
  // The twin of a legacy import: the open row is `t2` (as stored), its thread lists T1..T6 in capitals.
  const { ol, open, shown, btn } = loadPwa([card("t2", turns(6), { owner: "personal" })]);
  open("t2");
  assert.deepEqual(shown(), ["T6", "T5", "T4", "T3", "T2"], "on 2614033 only T6 and T5 showed; the open turn was folded away");
  assert.equal(btn().textContent, "Show 1 earlier");
  const rows = ol().children.filter((li) => li.dataset.threadCode);
  const active = rows.filter((li) => li.querySelector(".thread-pill")?.classList.contains("is-active"));
  assert.deepEqual(active.map((li) => li.dataset.threadCode), ["T2"], "exactly the open turn wears Active");
  assert.deepEqual(rows.filter((li) => li.querySelector("button").getAttribute("aria-current") === "true").map((li) => li.dataset.threadCode), ["T2"]);
  assert.deepEqual([...new Set(rows.map((li) => li.dataset.threadOwner))], ["personal"], "the workspace stays exactly the open card's");
  assert.doesNotMatch(read("static/js/detail.js"), /entry\.code === code\b/, "surfaces read the core's `current`, they never compare spellings");
});

test("PWA: an alert card's 'Ask agent to close' sends the card's own workspace with its code, on the deck and in Detail", async () => {
  // Security round on c340319: the System alert row sent its workspace, the card's own buttons still sent the
  // code alone (interpolated into the onclick). Both now carry (code, owner) as data attributes.
  const alert = (code, owner) => ({ code, owner, kind: "notice", status: "open", subject: "Checkout 500s", body: "Spike", created_at: new Date().toISOString(),
    alert_key: "sentry:web-1", alert_meta: { alert_key: "sentry:web-1", severity: "urgent", short_id: "WEB-1", source: "sentry" } });
  const items = [alert("PS1", "product"), alert("ps2", "personal")];
  const { ctx, dom, open } = loadPwa(items);
  const asked = [];
  ctx.requestSentryCloseout = (...args) => { asked.push(args); };
  ctx.event = { stopPropagation() {} };
  const press = (el) => { asked.length = 0; click(ctx, el); return asked.map((a) => [a.length, a[0], a[1] === el, a[2]]); };
  for (const item of items) {
    // Detail.
    open(item.code);
    const inDetail = dom.page.querySelector(".btn-alert-closeout");
    assert.deepEqual([inDetail.dataset.code, inDetail.dataset.owner], [item.code, item.owner]);
    assert.deepEqual(press(inDetail), [[3, item.code, true, item.owner]]);
    // The deck card.
    const holder = dom.node("div");
    ctx.__item = item;
    holder.innerHTML = vm.runInContext("renderAlertCard(globalThis.__item, false)", ctx);
    const onDeck = holder.querySelector(".btn-alert-closeout");
    assert.deepEqual([onDeck.dataset.code, onDeck.dataset.owner], [item.code, item.owner]);
    assert.deepEqual(press(onDeck), [[3, item.code, true, item.owner]]);
    for (const btn of [inDetail, onDeck]) assert.doesNotMatch(btn.getAttribute("onclick"), /['`]|\$\{/, "the onclick carries no dynamic text");
  }
  // The real sender: the workspace goes in the body, and a card with no workspace sends nothing.
  const posted = [];
  // What is sent is checked here; the 12s Undo window before it is tests/test_deferred_undo_actions.mjs.
  Object.assign(ctx, { toast() {}, scheduleUndoable: (_s, o) => o.onCommit(() => true), undoNote() {},
    fetch: async (url, opts) => { posted.push([url, JSON.parse(opts.body)]); return { ok: true, status: 200, text: async () => "{}" }; } });
  vm.runInContext(read("static/js/system.js").match(/\nfunction requestSentryCloseout[\s\S]*?\nasync function _sendSentryCloseout[\s\S]*?\n}\n/)[0] + "\nglobalThis.requestSentryCloseout = requestSentryCloseout;", ctx);
  for (const item of items) {
    const holder = dom.node("div");
    ctx.__item = item;
    holder.innerHTML = vm.runInContext("renderAlertCard(globalThis.__item, false)", ctx);
    await click(ctx, holder.querySelector(".btn-alert-closeout"));
  }
  assert.deepEqual(posted, [["/api/alert-close-request", { code: "PS1", owner: "product" }], ["/api/alert-close-request", { code: "PS2", owner: "personal" }]]);
  // A card that could ask for nothing draws no button, on the deck or in Detail. On b943fda the button was
  // drawn for these and a tap only raised a toast. The rest of the alert card is still there.
  const mute = [alert(" PS3 ", "product"), alert("ps3 ", "product"), alert("ß3", "product"),
    { ...alert("PS4", "product"), owner: undefined }, alert("PS5", ""), alert("PS6", null)];
  const muted = loadPwa(mute);
  for (const item of mute) {
    const shown = JSON.stringify([item.code, item.owner]);
    muted.open(item.code);
    assert.ok(muted.dom.page.querySelector(".alert-owner-row"), `Detail ${shown}: the alert card is drawn`);
    assert.equal(muted.dom.page.querySelector(".btn-alert-closeout"), null, `Detail ${shown}`);
    const holder = muted.dom.node("div");
    muted.ctx.__item = item;
    holder.innerHTML = vm.runInContext("renderAlertCard(globalThis.__item, false)", muted.ctx);
    assert.ok(holder.querySelector(".btn-reply-icon"), `deck ${shown}: the alert card is drawn`);
    assert.equal(holder.querySelector(".btn-alert-closeout"), null, `deck ${shown}`);
  }
  // And the sender behind the button still sends nothing for them.
  for (const item of mute) await ctx.requestSentryCloseout(item.code, null, item.owner);
  assert.equal(posted.length, 2, "no code the server would find, or no workspace: nothing is sent, never the code alone");
});

/** The deck card and Detail of one alert, as text. */
function alertText(over) {
  const at = "2026-12-13T15:53:00Z";
  const item = { code: "AL7", owner: "product", kind: "notice", status: "open", subject: "worker is stuck and needs you",
    body: "worker has stopped.", created_at: at, alert_key: "agent:worker:blocked",
    alert_meta: { alert_key: "agent:worker:blocked", severity: "watch", source: "monitor", ...over } };
  const { ctx, dom, open } = loadPwa([item]);
  open(item.code);
  const holder = dom.node("div");
  ctx.__item = item;
  holder.innerHTML = vm.runInContext("renderAlertCard(globalThis.__item, false)", ctx);
  return { deck: holder, detail: dom.page, pills: [holder, dom.page].map((el) => el.querySelector(".alert-owner-pill").textContent.trim()) };
}

test("PWA: an open monitor alert says whether it needs you, never that somebody else has it", () => {
  const hp = { alert_key: "host-pressure", owner_label: "System" };
  for (const [over, state] of [
    [{}, "Product · Needs you"],
    [{ severity: "urgent" }, "Product · Needs you"],
    [{ quiet: true }, "Product · Nothing needed"],
    [{ ...hp, quiet: true, wake_status: "queued" }, "System · Working on it"],
    [{ ...hp, wake_status: "action_needed" }, "System · Needs you"],
  ]) {
    const { deck, detail, pills } = alertText(over);
    assert.deepEqual(pills, [state, state], JSON.stringify(over));
    for (const el of [deck, detail]) assert.doesNotMatch(el.textContent, /Monitoring|Awaiting triage/, JSON.stringify(over));
  }
  assert.deepEqual(alertText({ severity: "resolved" }).pills, ["Product · Resolved", "Product · Resolved"]);
  // A Sentry alert nobody has looked at yet really is waiting for an agent: it keeps its words.
  const sentry = alertText({ source: "sentry" });
  assert.deepEqual(sentry.pills, ["Product · Monitoring", "Product · Monitoring"]);
  assert.match(sentry.deck.textContent, /Awaiting triage/);
});

test("PWA: every Timeline row, breakdown and wake time carries its date", () => {
  const { detail } = alertText({ history: [
    { at: "2026-12-13T15:53:00Z", event: "opened", label: "Opened as Watch", severity: "watch" },
    { at: "2026-12-14T15:53:00Z", event: "resolved", label: "Marked resolved", severity: "resolved" }] });
  const times = detail.querySelector(".alert-timeline-list").children.map((li) => li.querySelector(".alert-tl-time").textContent.trim());
  assert.deepEqual(times, ["Dec 13, 7:53 AM PT", "Dec 14, 7:53 AM PT"], "the same clock time on two days reads as two days");
  const posted = alertText({ source: "sentry", breakdown: { body: "Fixed.", sender_label: "Ops", updated_at: "2026-12-13T15:53:00Z" } });
  assert.equal(posted.deck.querySelector(".alert-breakdown-by").textContent.trim(), "Dec 13, 7:53 AM PT");
  assert.equal(posted.detail.querySelector(".alert-breakdown-by").textContent.trim(), "Ops · Dec 13, 7:53 AM PT");
  const woken = alertText({ source: "sentry", wake_status: "woken", woke_at: "2026-12-13T15:53:00Z" });
  assert.match(woken.deck.textContent, /was woken at Dec 13, 7:53 AM PT/);
});

test("PWA CSS: the toggle is a quiet 44px button with a focus ring, hidden rows stay hidden, tokens only", () => {
  const css = read("static/css/components.css");
  const rule = css.match(/\.thread-more-btn \{[^}]*\}/)[0];
  assert.match(rule, /min-height: 44px/);
  assert.match(rule, /color: var\(--muted\)/);
  assert.match(rule, /tabular-nums/);
  assert.doesNotMatch(rule, /#[0-9a-f]{3,6}\b/i, "no hard-coded hues");
  assert.match(css, /\.thread-more-btn:focus-visible \{ outline: 2px solid var\(--approve\)/);
  assert.match(css, /\.detail-thread li\[hidden\] \{ display: none; \}/);
  assert.doesNotMatch(read("static/js/detail.js"), /onclick="[^"]*\$\{[^}]*\}[^"]*toggleThreadEarlier/, "the toggle's onclick carries no dynamic text");
});
