// HS432 Activity › History: the Workspace ledger. Shared view model (steer_core.js) + the PWA pane.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const WS = [
  { id: "ops", label: "Ops", kind: "system" },
  { id: "product", label: "Product", kind: "workspace" },
  { id: "personal", label: "Personal", kind: "workspace" },
];
const NOW = Date.parse("2026-12-09T20:00:00Z");
const iso = (msAgo) => new Date(NOW - msAgo).toISOString();

// ---- Shared view model ----------------------------------------------------------------------------

test("formatHistoryOutcome: chose / done / waiting / note / read / folded / replied; never steer: or Acknowledged", () => {
  const f = core.formatHistoryOutcome;
  assert.deepEqual(f({ type: "chose", letter: "a", text: "steer: Edge cache" }),
    { tone: "chose", letter: "A", label: "Chose A", text: "Edge cache", line: "Chose A · Edge cache" });
  assert.equal(f({ type: "done", text: "Promoted" }).line, "Done · Promoted");
  assert.equal(f({ type: "waiting", text: "steer: check first" }).line, "No update · You said “check first”");
  assert.equal(f({ type: "replied", text: "go" }).line, "You said · “go”");
  assert.equal(f({ type: "note", text: "Book dentist" }).line, "Note · Book dentist");
  assert.equal(f({ type: "read", text: "Acknowledged" }).line, "Read");
  assert.equal(f({ type: "folded", text: "" }).line, "Folded into · a newer card");
  assert.equal(f(null).line, "Read");
  assert.equal(f(JSON.parse('{"__proto__":{"type":"chose"}}')).tone, "read", "prototype keys ignored");
  assert.equal(f({ type: "chose", letter: "AB", text: "x" }).letter, "", "one letter only");
  for (const o of [{ type: "done", text: "steer: x" }, { type: "read", text: "acknowledged" }, { type: "waiting", text: "note: y" }]) {
    const line = f(o).line;
    assert.doesNotMatch(line, /steer:|note:|Acknowledged/i, line);
  }
});

test("historyQuery / historyQueryString: allowlisted window, bounded encoded q, q searches all time", () => {
  assert.deepEqual(core.historyQuery({}), { group: "thread", offset: 0, limit: core.HISTORY_PAGE_SIZE, owner: "", window: "today", q: "" });
  assert.equal(core.historyQuery({ window: "__proto__" }).window, "today");
  assert.equal(core.historyQuery({ window: "week", q: "  x " }).window, "all");
  assert.equal(core.historyQuery({ q: "x".repeat(400) }).q.length, 120);
  assert.equal(core.historyQuery({ offset: -3 }).offset, 0);
  const qs = core.historyQueryString({ window: "earlier", q: 'foo"bar* (OR) --&x=1' });
  assert.equal(qs, `group=thread&offset=0&limit=30&window=all&q=${encodeURIComponent('foo"bar* (OR) --&x=1')}`);
  assert.doesNotMatch(qs, /&x=1/, "q cannot inject a parameter");
  assert.equal(core.cleanHistoryQuery("a\u0000\tb\n"), "a b");
});

test("historyTimeLabel: compact mono 6m · 2h · Tue 18:40 · 27 Nov", { skip: process.env.TZ !== "UTC" && "run with TZ=UTC" }, () => {
  assert.equal(core.historyTimeLabel(iso(20e3), NOW), "now");
  assert.equal(core.historyTimeLabel(iso(6 * 60e3), NOW), "6m");
  assert.equal(core.historyTimeLabel(iso(2 * 3600e3), NOW), "2h");
  assert.equal(core.historyTimeLabel("2026-12-08T18:40:00Z", NOW), "Tue 18:40");
  assert.equal(core.historyTimeLabel("2026-11-27T09:00:00Z", NOW), "27 Nov");
  assert.equal(core.historyTimeLabel("nope", NOW), "");
});

test("groupHistoryByWorkspace: System pinned + divider, then businesses by most recent activity", () => {
  const items = [
    { code: "L1", owner: "personal", last_at: iso(9e5) },
    { code: "P1", owner: "product", last_at: iso(1e5) },
    { code: "O1", owner: "ops", last_at: iso(5e6) },
    { code: "P2", owner: "product", last_at: iso(2e5) },
  ];
  const g = core.groupHistoryByWorkspace(items, { workspaces: WS });
  assert.deepEqual(g.map((x) => [x.owner, x.isSystem, x.divider, x.items.map((i) => i.code)]), [
    ["ops", true, true, ["O1"]],
    ["product", false, false, ["P1", "P2"]],
    ["personal", false, false, ["L1"]],
  ]);
  assert.equal(core.groupHistoryByWorkspace(items.filter((i) => i.owner === "ops"), { workspaces: WS })[0].divider, false, "no lone divider");
  assert.deepEqual(core.groupHistoryByWorkspace(null), []);
  assert.deepEqual(g.map((x) => x.total), [1, 2, 1], "without server counts a card counts its own rows");
  assert.equal(core.historyRowAriaLabel({ title: "Ship?", turns: 3, outcome: { type: "chose", letter: "A", text: "Go" }, last_at: iso(6 * 60e3) }, NOW),
    "Ship?, Chose A · Go, 3 turns, 6m");
});

test("D422 a workspace's count is its threads in the selected range, not the rows loaded so far", () => {
  // One loaded page (the newest rows) is the same for Today and This week; only the server counts tell them apart.
  const page = [
    { code: "O1", owner: "ops", last_at: iso(1e5) },
    { code: "O2", owner: "ops", last_at: iso(2e5) },
    { code: "P1", owner: "product", last_at: iso(3e5) },
  ];
  const shape = (counts) => core.groupHistoryByWorkspace(page, { workspaces: WS, counts }).map((x) => [x.owner, x.total, x.items.length]);
  assert.deepEqual(shape({ ops: 2, product: 1 }), [["ops", 2, 2], ["product", 1, 1]], "today");
  assert.deepEqual(shape({ ops: 23, product: 9, personal: 4 }), [["ops", 23, 2], ["product", 9, 1], ["personal", 4, 0]],
    "this week: bigger counts, and a workspace with no rows loaded yet still gets its card");
  assert.deepEqual(shape({ personal: 4, zeta: 9, ops: 2, product: 1 }).slice(2), [["zeta", 9, 0], ["personal", 4, 0]], "unloaded cards: busiest first");
  assert.deepEqual(shape({ ops: 1 })[0], ["ops", 2, 2], "never fewer than the rows on screen");
  assert.deepEqual(shape(JSON.parse('{"__proto__":5,"constructor":3,"bad key":2,"personal":0,"ops":"x"}')),
    [["ops", 2, 2], ["product", 1, 1]], "hostile or empty count keys add no cards");
  // Paging one card: its rows append from what it already shows; other cards' rows and counts are untouched.
  const state = { items: page, counts: { ops: 23, product: 9, personal: 4 } };
  assert.equal(core.historyLoadedFor(page, "ops"), 2);
  assert.equal(core.historyLoadedFor(page, ""), 0);
  const next = core.mergeHistoryPage(state, { items: [{ code: "O3", owner: "ops" }, { code: "O2", owner: "ops" }], counts: { ops: 24 }, has_more: true }, { owner: "ops" });
  assert.deepEqual([next.items.map((r) => r.code), next.counts], [["O1", "O2", "P1", "O3"], { ops: 24, product: 9, personal: 4 }]);
  const last = core.mergeHistoryPage(next, { items: [], counts: { ops: 24 }, has_more: false }, { owner: "ops" });
  assert.equal(last.counts.ops, 3, "the last page settles the count on what is on screen: no button that cannot load");
  const fresh = core.mergeHistoryPage(last, { items: page.slice(0, 1), counts: { ops: 1 } });
  assert.deepEqual([fresh.items.length, fresh.counts], [1, { ops: 1 }], "page 1 replaces rows and counts (a new range starts clean)");
  assert.deepEqual(core.mergeHistoryPage(null, { items: page }).counts, {}, "an old server without counts still renders");
  assert.equal(core.historyThreadsLabel(1), "1 thread");
  assert.equal(core.historyThreadsLabel(23), "23 threads");
  assert.equal(core.historyThreadsLabel("nope"), "0 threads");
});

test("D422 the History tab count is threads (the same unit as the list), not cards", () => {
  const c = core.activityCounts({ recentStats: { cleared_today: 95, threads_today: 44 } });
  assert.equal(c.history, 44, "before the ledger loads, Today uses threads_today");
  assert.equal(core.activityCounts({ recentStats: { cleared_today: 95 } }).history, 0, "an older server shows no count rather than the wrong unit");
  assert.equal(core.activityCounts({ recentStats: JSON.parse('{"__proto__":{"threads_today":9}}') }).history, 0);
  assert.equal(core.completedTodayFromStats({ cleared_today: 95, threads_today: 44 }), 95, "Home's cleared-today stays a card count");
});

test("HS533 A: the History tab number follows the selected range and equals the sum of its workspace numbers", () => {
  const stats = { cleared_today: 95, threads_today: 3 };
  const items = [{ code: "O1", owner: "ops" }, { code: "P1", owner: "product" }, { code: "P2", owner: "product" }];
  const ranges = { today: { ops: 1, product: 2 }, week: { ops: 23, product: 9, personal: 4 }, earlier: { ops: 140, product: 61 } };
  const tab = {};
  for (const [win, counts] of Object.entries(ranges)) {
    const activity = { items, counts, window: win, q: "" };
    const cards = core.groupHistoryByWorkspace(items, { workspaces: WS, counts }).reduce((n, g) => n + g.total, 0);
    tab[win] = core.activityCounts({ recentStats: stats, activity }).history;
    assert.equal(tab[win], cards, `${win}: tab = the sum of the workspace numbers`);
  }
  assert.deepEqual(tab, { today: 3, week: 36, earlier: 201 }, "each range its own number; Today matches threads_today");
  // A card whose rows outnumber a stale count shows its rows; the tab adds exactly what the cards say.
  assert.equal(core.historyTabCount({ items, counts: { ops: 0, product: 1 } }, stats), 3);
  // Before a non-Today range has loaded there is no number yet, never today's under This week.
  assert.equal(core.historyTabCount({ items: [], counts: null, window: "week", q: "" }, stats), 0);
  assert.equal(core.historyTabCount({ items: [], counts: null, window: "today", q: "x" }, stats), 0);
  assert.equal(core.historyTabCount({ counts: JSON.parse('{"__proto__":{"ops":9}}') }, stats), 0, "prototype keys ignored");
});

test("History helpers stay QuickJS-safe: no lookbehind in the shared core", () => {
  assert.doesNotMatch(read("shared/steer_core.js"), /\(\?<[=!]/);
  assert.equal(read("shared/steer_core.js"), read("herdr/steer/mods/steer/steer_core.js"), "byte-identical mirror");
});

// ---- PWA pane ------------------------------------------------------------------------------------

function loadPwa({ stored = null } = {}) {
  const els = new Map();
  const store = new Map(stored === null ? [] : [["steer_history_collapsed_v1", stored]]);
  const el = (id) => els.get(id) || els.set(id, { id, innerHTML: "", value: "", hidden: true, attrs: {}, classList: { toggle() {} }, setAttribute(k, v) { this.attrs[k] = v; }, focus() {} }).get(id);
  const fetched = [];
  const timers = [];
  const ctx = {
    esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
    ownerName: (o) => String(o || "").replace(/^./, (c) => c.toUpperCase()),
    localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) },
    document: { getElementById: el, querySelector: () => null },
    window: { SteerCore: core },
    WORKSPACE_LIST: WS, DUMP_SUBJECT_SENTINEL: "operator-dump",
    setTimeout: (fn) => { timers.push(fn); return timers.length; }, clearTimeout: () => {},
    toast() {}, waitingItems: [], parkedActionItems: [], snoozedItems: [],
    fetchHistoryLedger: async (opts) => { fetched.push(opts); return { items: [], total: 0, has_more: false }; },
    Date, Set, Map, Array, String, Number, Math, JSON, console, Promise,
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/owner_chip.js"), ctx, { filename: "owner_chip.js" });
  vm.runInContext(read("static/js/activity.js"), ctx, { filename: "activity.js" });
  ctx.fetchHistoryLedger = async (opts) => { fetched.push(opts); return { items: [], total: 0, has_more: false }; };
  return { ctx, els, fetched, timers, store };
}

const ROWS = [
  { code: "PS8", root_code: "PS8", owner: "product", title: "Pricing <b>headline</b>", turns: 2, last_at: new Date(Date.now() - 6 * 60e3).toISOString(), outcome: { type: "chose", letter: "B", text: "Outcome-first" } },
  { code: "PS10", root_code: "PS10", owner: "product", title: "Sunset export?", turns: 1, last_at: new Date(Date.now() - 2 * 3600e3).toISOString(), outcome: { type: "waiting", text: "steer: check accounts" } },
  { code: "OS4", root_code: "OS4", owner: "ops", title: "Prune routine live", turns: 3, last_at: new Date(Date.now() - 9 * 60e3).toISOString(), outcome: { type: "read", text: "Acknowledged" } },
];

test("PWA ledger: System card pinned, hairline, one button per thread opening the root, outcome line, no leaks", () => {
  const { ctx, els } = loadPwa();
  ctx.recentItemsCache = ROWS;
  vm.runInContext("recentItemsCache = globalThis.recentItemsCache; renderRecentActivity()", ctx);
  const html = els.get("recentList").innerHTML;
  const order = [...html.matchAll(/data-owner="([a-z]+)">\s*<div|<hr class="(hist-divider)">/g)].map((m) => m[1] || m[2]);
  assert.deepEqual(order, ["ops", "hist-divider", "product"]);
  assert.match(html, /<span class="hist-count">2 threads<\/span>/);
  assert.match(html, /<span class="hist-count">1 thread<\/span>/);
  assert.match(html, /<button type="button" class="hist-row" data-card-code="PS8" aria-label="Pricing &#60;b&#62;headline&#60;\/b&#62;, Chose B · Outcome-first, 2 turns, 6m" onclick="openArchivedCard\(this\.dataset\.cardCode\)">/);
  assert.match(html, /<span class="hist-turns">2 turns<\/span><span class="hist-time">6m<\/span>/);
  assert.match(html, /<span class="hist-letter">B<\/span><span class="hist-out-l">Chose B<\/span> · Outcome-first/);
  assert.match(html, /<span class="hist-out is-waiting"><span class="hist-dot" aria-hidden="true"><\/span><span class="hist-out-l">No update<\/span> · You said “check accounts”/);
  assert.doesNotMatch(html, /steer:|Acknowledged|<b>/);
  assert.doesNotMatch(html, /hist-turns">1 turns/, "single-turn threads show no turns pill");
  assert.doesNotMatch(html, /onclick="[^"]*\$\{|onclick="[^"]*'(?:PS|OS)/, "no interpolated inline JS");
});

test("PWA ledger: collapse is remembered separately from Working, and survives a re-render (poll)", () => {
  const { ctx, els, store } = loadPwa({ stored: JSON.stringify(["product"]) });
  ctx.recentItemsCache = ROWS;
  vm.runInContext("recentItemsCache = globalThis.recentItemsCache; renderRecentActivity()", ctx);
  const html = els.get("recentList").innerHTML;
  assert.match(html, /class="wait-group hist-group is-collapsed" data-owner="product"/);
  assert.match(html, /aria-expanded="false" aria-controls="histRows1"/);
  vm.runInContext("toggleWaitGroup('ops', 1)", ctx);
  assert.deepEqual(JSON.parse(store.get("steer_history_collapsed_v1")).sort(), ["ops", "product"]);
  assert.equal(store.get("steer_activity_collapsed_v1"), undefined, "Working's set untouched");
  assert.match(els.get("recentList").innerHTML, /hist-group is-collapsed" data-owner="ops"/);
});

test("PWA ledger: date pills, 250ms debounced search across all time, clear, empty states", async () => {
  const { ctx, els, fetched, timers } = loadPwa();
  vm.runInContext("setHistoryWindow('week')", ctx);
  await new Promise((r) => setImmediate(r));
  assert.deepEqual({ ...fetched.at(-1) }, { offset: 0, window: "week", q: "", owner: "" });
  assert.equal(els.get("histWin-week").attrs["aria-pressed"], "true");
  assert.equal(els.get("histWin-today").attrs["aria-pressed"], "false");
  assert.match(els.get("recentList").innerHTML, /<p class="act-empty">Nothing this week\.<\/p>/);
  vm.runInContext("onHistorySearchInput('  checkout  ')", ctx);
  assert.equal(fetched.length, 1, "debounced");
  timers.at(-1)();
  await new Promise((r) => setImmediate(r));
  assert.deepEqual({ ...fetched.at(-1) }, { offset: 0, window: "week", q: "checkout", owner: "" });
  assert.equal(els.get("histWin-week").attrs["aria-pressed"], "false", "a query searches all time, so no pill is pressed");
  assert.match(els.get("recentList").innerHTML, /No matches for “checkout”\./);
  vm.runInContext("clearHistorySearch()", ctx);
  await new Promise((r) => setImmediate(r));
  assert.deepEqual({ ...fetched.at(-1) }, { offset: 0, window: "week", q: "", owner: "" });
});

test("D422 PWA: Today vs This week show different workspace counts for the same loaded rows; Load more is per card", async () => {
  const { ctx, els, fetched } = loadPwa();
  const tick = () => new Promise((r) => setImmediate(r));
  const html = () => els.get("recentList").innerHTML;
  const count = (owner) => html().match(new RegExp(`data-owner="${owner}" aria-label="[^"]*"[^>]*>[\\s\\S]*?<span class="hist-count">([^<]*)</span>`))[1];
  // The newest rows are the first page of BOTH ranges; the server's counts are what differ.
  const COUNTS = { today: { ops: 1, product: 2 }, week: { ops: 23, product: 9, personal: 4 } };
  const older = (n) => ({ code: `PS${n}`, root_code: `PS${n}`, owner: "product", title: `Older ${n}`, turns: 1, last_at: new Date(Date.now() - n * 3600e3).toISOString(), outcome: { type: "done", text: "" } });
  let lastPage = false;
  ctx.fetchHistoryLedger = async (opts) => {
    fetched.push(opts);
    if (opts.owner) return { items: [older(20), older(21)], counts: { product: 9 }, total: 9, has_more: !lastPage };
    return { items: ROWS, counts: COUNTS[opts.window], total: 99, has_more: true, stats: { cleared_today: 95, threads_today: 3 } };
  };
  vm.runInContext("fetchHistoryLedger = globalThis.fetchHistoryLedger; setHistoryWindow('today')", ctx);
  await tick();
  assert.deepEqual([count("ops"), count("product")], ["1 thread", "2 threads"]);
  assert.doesNotMatch(html(), /Load more/, "everything in range is on screen: no button");
  assert.equal(els.get("actSegCount-history").textContent, "3", "tab count = threads today = the sum of Today's cards");

  vm.runInContext("setHistoryWindow('week')", ctx);
  await tick();
  assert.deepEqual([count("ops"), count("product"), count("personal")], ["23 threads", "9 threads", "4 threads"]);
  assert.match(html(), /aria-label="Ops, 23 threads"/);
  assert.equal(els.get("actSegCount-history").textContent, "36", "HS533 A: the tab follows the range = 23 + 9 + 4");
  assert.doesNotMatch(html(), /id="recentMoreBtn"/, "no list-wide Load more");
  const more = [...html().matchAll(/class="recent-more-btn" data-owner="([a-z]+)" onclick="fetchRecentPage\(this\.dataset\.owner\)">Load more \((\d+) remaining\)/g)].map((m) => [m[1], Number(m[2])]);
  assert.deepEqual(more, [["ops", 22], ["product", 7], ["personal", 4]], "each card says how many of ITS threads are not shown");
  assert.match(html(), /id="histRows2"><div class="recent-more-wrap"><button type="button" class="recent-more-btn" data-owner="personal"/, "an unloaded card holds just its button");

  // Load more inside Product: that workspace only, from the rows it already shows.
  await vm.runInContext("fetchRecentPage('product')", ctx);
  assert.deepEqual({ ...fetched.at(-1) }, { offset: 2, window: "week", q: "", owner: "product" });
  assert.deepEqual([count("ops"), count("product"), count("personal")], ["23 threads", "9 threads", "4 threads"], "other cards keep their counts");
  assert.match(html(), /data-owner="product" onclick="[^"]*">Load more \(5 remaining\)/);
  assert.match(html(), /data-card-code="PS20"/);
  assert.equal(vm.runInContext("histDeep", ctx), true);

  // A background state poll must not snap a list the reader paged back to its first rows.
  const before = fetched.length;
  vm.runInContext("activitySegment = 'history'; isActivityPageOpen = () => true; canHideWaiting = () => false; activeDetailCode = ''; histFetchedAt = 0; renderActivityFromState({ waiting: [] })", ctx);
  await tick();
  assert.equal(fetched.length, before, "no refetch while paged");

  // The card's last page: the count settles on what is on screen, so no button can linger.
  lastPage = true;
  await vm.runInContext("fetchRecentPage('product')", ctx);
  assert.equal(count("product"), "4 threads");
  assert.doesNotMatch(html(), /recent-more-btn" data-owner="product"/);
  assert.equal(els.get("actSegCount-history").textContent, "31", "the tab still adds up the cards: 23 + 4 + 4");

  // Switching range starts clean, and the poll refresh resumes.
  vm.runInContext("setHistoryWindow('today')", ctx);
  await tick();
  assert.deepEqual([count("ops"), count("product")], ["1 thread", "2 threads"]);
  assert.equal(els.get("actSegCount-history").textContent, "3", "back to Today's number");
  assert.equal(vm.runInContext("histDeep", ctx), false);
});

test("PWA ledger: a window switch or closing search cancels the pending debounce; a stale in-flight answer is dropped", async () => {
  const { ctx, els, fetched, timers } = loadPwa();
  ctx.clearTimeout = (id) => { if (id) timers[id - 1] = null; };
  const fire = async () => { timers.splice(0).forEach((fn) => fn && fn()); await new Promise((r) => setImmediate(r)); };
  vm.runInContext("onHistorySearchInput('checkout')", ctx);
  vm.runInContext("setHistoryWindow('earlier')", ctx);
  await fire();
  assert.deepEqual(fetched.map((f) => f.q), [""], "zero q= fetch after the window switch");
  assert.equal(fetched.at(-1).window, "earlier");
  assert.equal(els.get("histWin-earlier").attrs["aria-pressed"], "true");
  vm.runInContext("toggleHistorySearch(); onHistorySearchInput('zebra'); toggleHistorySearch()", ctx);
  await fire();
  assert.deepEqual(fetched.map((f) => f.q), [""], "closing search cancels the pending query too");
  let release;
  ctx.fetchHistoryLedger = (opts) => { fetched.push(opts); return opts.q ? new Promise((r) => { release = r; }) : Promise.resolve({ items: [], total: 0, has_more: false }); };
  vm.runInContext("fetchHistoryLedger = globalThis.fetchHistoryLedger; onHistorySearchInput('stale')", ctx);
  await fire();
  vm.runInContext("setHistoryWindow('today')", ctx);
  await new Promise((r) => setImmediate(r));
  release({ items: ROWS, total: 3, has_more: false });
  await new Promise((r) => setImmediate(r));
  assert.equal(vm.runInContext("recentItemsCache.length", ctx), 0, "the stale q= page never lands");
  assert.equal(els.get("histWin-today").attrs["aria-pressed"], "true");
});

test("PWA markup + CSS: static bar keeps focus across renders; 44px targets, 16px input, tabular mono, reduced motion", () => {
  const html = read("static/index.html");
  const pane = html.slice(html.indexOf('id="actPaneHistory"'), html.indexOf("</section>", html.indexOf('id="actPaneHistory"')));
  for (const w of ["today", "week", "earlier"]) assert.match(pane, new RegExp(`id="histWin-${w}" aria-pressed="(true|false)" onclick="setHistoryWindow\\('${w}'\\)"`));
  assert.match(pane, /id="histSearchBtn" aria-label="Search history" aria-expanded="false" aria-controls="histSearch"/);
  assert.match(pane, /placeholder="Search decisions, notes, replies" aria-label="Search decisions, notes, replies"/);
  assert.match(pane, /maxlength="120"/);
  assert.match(pane, /aria-label="Clear search"/);
  assert.ok(pane.indexOf('id="histSearch"') < pane.indexOf('id="recentList"'), "search sits above the rendered list");
  const css = read("static/css/components.css");
  assert.match(css, /\.hist-search-btn \{[^}]*width: 44px; height: 44px;/);
  assert.match(css, /\.hist-search \{[^}]*min-height: 44px;/);
  assert.match(css, /\.hist-search-input \{[^}]*font-size: 16px;/);
  assert.match(css, /\.hist-pill \{[^}]*min-height: 36px;/);
  assert.match(css, /\.hist-pill::after \{ content: ""; position: absolute; inset: -4px -1px; \}/);
  assert.match(css, /\.hist-meta \{[^}]*font-variant-numeric: lining-nums tabular-nums;/);
  assert.match(css, /\.hist-title \{[^}]*font-size: 16px;[^}]*line-clamp: 2;/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{ \.hist-pill \{ transition: none; \} \}/);
  assert.doesNotMatch(css, /\.recent-chip|\.recent-stats-bar|\.recent-filters/, "V1 chip strip + stats bar retired");
  assert.doesNotMatch(read("static/js/activity.js"), /cleared today \(|recent-chip|recent-stats-bar/);
});
