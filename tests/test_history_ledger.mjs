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
// History's { workspace: … } maps have no prototype (a workspace may be called "constructor"): compare their own keys.
const own = (m) => (m && typeof m === "object" ? { ...m } : m);

// ---- Shared view model ----------------------------------------------------------------------------

test("formatHistoryOutcome: chose / working / done / waiting / note / read / folded / replied; never steer: or Acknowledged", () => {
  const f = core.formatHistoryOutcome;
  assert.deepEqual(f({ type: "chose", letter: "a", text: "steer: Edge cache" }),
    { tone: "chose", letter: "A", label: "Chose A", text: "Edge cache", line: "Chose A · Edge cache" });
  assert.deepEqual(f({ type: "working", text: "Checking" }),
    { tone: "working", letter: "", label: "Working", text: "Checking", line: "Working · Checking" });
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
  assert.deepEqual(core.historyQuery({}), { group: "thread", offset: 0, limit: core.HISTORY_PAGE_SIZE, owner: "", window: "today", q: "", before: "" });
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
  assert.deepEqual(shape({ ops: 1 })[0], ["ops", 1, 2], "the server's number is shown as sent, never patched from the rows");
  assert.deepEqual(shape(JSON.parse('{"__proto__":5,"bad key":2,"personal":0,"ops":"x"}')).map((x) => x[0]),
    ["ops", "product"], "hostile or empty count keys add no cards");
  // Paging one card: its rows append; its count and what is left are the server's; other cards are untouched.
  const more = { ops: { left: 21, before: "c1" }, product: { left: 8, before: "c1" }, personal: { left: 4, before: "c1" } };
  const state = { items: page, counts: { ops: 23, product: 9, personal: 4 }, more };
  const next = core.mergeHistoryPage(state, { items: [{ code: "O3", owner: "ops" }, { code: "O2", owner: "ops" }], counts: { ops: 23 }, more: { ops: { left: 20, before: "c2" } }, has_more: true }, { owner: "ops" });
  assert.deepEqual([next.items.map((r) => r.code), own(next.counts)], [["O1", "O2", "P1", "O3"], { ops: 23, product: 9, personal: 4 }]);
  assert.deepEqual(own(next.more), { ...more, ops: { left: 20, before: "c2" } });
  const fresh = core.mergeHistoryPage(next, { items: page.slice(0, 1), counts: { ops: 1 }, more: {} });
  assert.deepEqual([fresh.items.length, own(fresh.counts), own(fresh.more)], [1, { ops: 1 }, {}], "page 1 replaces rows and numbers (a new range starts clean)");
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
  const ranges = { today: { ops: 1, product: 2 }, week: { ops: 23, product: 9, personal: 4 }, all: { ops: 163, product: 70, personal: 4 } };
  const tab = {};
  for (const [win, counts] of Object.entries(ranges)) {
    const activity = { items, counts, window: win, q: "" };
    const cards = core.groupHistoryByWorkspace(items, { workspaces: WS, counts }).reduce((n, g) => n + g.total, 0);
    tab[win] = core.activityCounts({ recentStats: stats, activity }).history;
    assert.equal(tab[win], cards, `${win}: tab = the sum of the workspace numbers`);
  }
  assert.deepEqual(tab, { today: 3, week: 36, all: 237 }, "each range its own number; Today matches threads_today");
  // The tab adds up the server's numbers, exactly what the cards print; rows on screen never change it.
  assert.equal(core.historyTabCount({ items, counts: { ops: 0, product: 1 } }, stats), 1);
  // Before a non-Today range has loaded there is no number yet, never today's under This week.
  assert.equal(core.historyTabCount({ items: [], counts: null, window: "week", q: "" }, stats), 0);
  assert.equal(core.historyTabCount({ items: [], counts: null, window: "today", q: "x" }, stats), 0);
  assert.equal(core.historyTabCount({ counts: JSON.parse('{"__proto__":{"ops":9}}') }, stats), 0, "prototype keys ignored");
});

// ---- D422 round 2: one regression test per review finding ------------------------------------------

test("R2-1 rows are keyed by (workspace, thread): the same code in two workspaces stays two rows and two counts", () => {
  const a1 = (owner) => ({ code: "A1", root_code: "A1", owner, last_at: iso(1e5) });
  let s = core.mergeHistoryPage(null, { items: [a1("ops")], counts: { ops: 1, product: 1 }, more: { product: { left: 1, before: "c~1" } }, has_more: true });
  s = core.mergeHistoryPage(s, { items: [a1("product")], counts: { product: 1 }, more: {}, has_more: false }, { owner: "product" });
  assert.deepEqual(s.items.map((r) => [r.owner, r.code]), [["ops", "A1"], ["product", "A1"]]);
  assert.deepEqual(own(s.counts), { ops: 1, product: 1 }, "the final product page leaves both workspaces at 1");
  assert.deepEqual(core.groupHistoryByWorkspace(s.items, { workspaces: WS, counts: s.counts }).map((g) => [g.owner, g.total, g.items.length]),
    [["ops", 1, 1], ["product", 1, 1]]);
  assert.notEqual(core.historyRowKey(a1("ops")), core.historyRowKey(a1("product")));
  assert.equal(core.historyRowKey({ code: "a1", owner: "ops" }), core.historyRowKey(a1("ops")), "a flat row keys by its own code");
  // The same thread twice in one workspace is still one row.
  assert.equal(core.mergeHistoryPage(s, { items: [a1("product")], counts: { product: 1 }, more: {} }, { owner: "product" }).items.length, 2);
  assert.equal(core.historyRowKey({ code: "A1" }), "", "a row without a workspace is not a ledger row");
});

test("R2-2 a continuation cannot patch a changed total into a verified ledger", () => {
  const row = (n) => ({ code: `O${n}`, root_code: `O${n}`, owner: "ops" });
  const first = core.mergeHistoryPage(null, { items: [row(1), row(2)], counts: { ops: 23 }, more: { ops: { left: 21, before: "c~9" } } });
  const next = core.mergeHistoryPage(first, { items: [row(3)], counts: { ops: 25 }, more: {} }, { owner: "ops" });
  assert.deepEqual(next, first, "new arrivals require a fresh ledger; no rows or metadata are patched in");
  assert.equal(core.historyTabCount(next, null), 23);
  const h = Object.assign(core.newHistoryState(), first);
  const ticket = core.beginHistoryLoad(h, "ops");
  assert.deepEqual([ticket.query.owner, ticket.query.before, ticket.query.offset], ["ops", "c~9", 0]);
});

test("R2-3 the workspace id is exact: `all` is a real id, and a card's page accepts only its own rows and numbers", () => {
  assert.equal(core.historyQuery({ owner: "all" }).owner, "all", "a workspace called all is asked for by name");
  assert.match(core.historyQueryString({ owner: "all", window: "week" }), /&owner=all$/);
  assert.equal(core.historyQuery({ owner: "Retired-2024" }).owner, "Retired-2024", "kept exactly as archived: no case folding");
  for (const bad of ["__proto__", "a b", "x".repeat(65), 7, null]) assert.equal(core.historyQuery({ owner: bad }).owner, "", String(bad));
  const state = { items: [{ code: "P1", owner: "product" }], counts: { ops: 3, product: 9, all: 2 }, more: { all: { left: 2, before: "c~1" }, ops: { left: 3, before: "c~1" } } };
  const page = { items: [{ code: "L1", owner: "all" }, { code: "L2", owner: "all" }, { code: "O9", owner: "ops" }, { code: "X1" }], counts: { all: 2, ops: 99 }, more: { ops: { left: 98, before: "c~2" } } };
  const next = core.mergeHistoryPage(state, page, { owner: "all" });
  assert.deepEqual(next.items.map((r) => r.code), ["P1", "L1", "L2"], "a row of another workspace (or of none) is not accepted");
  assert.deepEqual(own(next.counts), { ops: 3, product: 9, all: 2 }, "nor is another workspace's count");
  assert.deepEqual(own(next.more), { ops: { left: 3, before: "c~1" } }, "nor its cursor; the card that was asked for is done");
  const groups = core.groupHistoryByWorkspace(next.items, { workspaces: WS, counts: next.counts, more: next.more });
  assert.deepEqual(groups.map((g) => [g.owner, g.total, g.items.length, g.more && g.more.left]),
    [["ops", 3, 0, 3], ["product", 9, 1, null], ["all", 2, 2, null]], "a workspace missing from today's config still has its card");
});

test("R2-4 requests are scoped to the filter and the workspace: stale answers are dropped, cards load side by side", () => {
  const p1 = (n) => ({ items: [{ code: `O${n}`, owner: "ops" }], counts: { ops: 9, product: 4 }, more: { ops: { left: 8, before: `o~${n}` }, product: { left: 4, before: `o~${n}` } } });
  const h = core.newHistoryState();
  const first = core.beginHistoryLoad(h);
  assert.deepEqual([first.owner, first.query.window, h.pending], ["", "today", [""]]);
  assert.equal(core.beginHistoryLoad(h, "ops"), null, "nothing loaded yet: no card can be paged");
  assert.equal(core.endHistoryLoad(h, first, p1(1), 1000), true);
  assert.deepEqual([h.loaded, h.paged, h.fetchedAt, h.pending], [true, false, 1000, []]);
  // Two cards page at once; neither cancels the other, and a second tap on the same card asks nothing.
  const ops = core.beginHistoryLoad(h, "ops"), product = core.beginHistoryLoad(h, "product");
  assert.equal(core.beginHistoryLoad(h, "ops"), null);
  assert.deepEqual(h.pending, ["ops", "product"]);
  assert.equal(core.historyRefreshDue(h, 1000 + 60000), false, "a due poll waits for the pages in flight");
  assert.equal(core.endHistoryLoad(h, product, { items: [{ code: "P5", owner: "product" }], counts: { product: 4 }, more: { product: { left: 3, before: "p~5" } } }, 2000), true);
  assert.equal(core.endHistoryLoad(h, ops, { items: [{ code: "O5", owner: "ops" }], counts: { ops: 9 }, more: { ops: { left: 7, before: "o~5" } } }, 2000), true);
  assert.deepEqual([h.items.map((r) => r.code), h.paged, h.pending], [["O1", "P5", "O5"], true, []]);
  assert.equal(core.historyRefreshDue(h, 60000), false, "same-day polls preserve expanded rows");
  assert.equal(core.historyRefreshDue(h, 1e12), true, "a different day refreshes paged rows");
  // A new range drops everything of the old one at once: rows, numbers, buttons and answers still on their way.
  const late = core.beginHistoryLoad(h, "ops");
  core.resetHistory(h, { window: "week" });
  assert.deepEqual([h.items, h.counts, own(h.more), h.paged, h.loaded, h.pending], [[], null, {}, false, false, []]);
  assert.equal(core.beginHistoryLoad(h, "ops"), null, "an old button has nothing to ask in the new range");
  const week = core.beginHistoryLoad(h);
  assert.equal(week.query.window, "week");
  assert.equal(core.endHistoryLoad(h, late, { items: [{ code: "O6", owner: "ops" }], counts: { ops: 9 }, more: {} }), false, "stale: other range");
  assert.deepEqual(h.items, []);
  assert.equal(core.endHistoryLoad(h, week, p1(7), 3000), true);
  // A tap outranks a background refresh in flight (same range, rows still valid); the refresh's answer is dropped.
  const refresh = core.beginHistoryLoad(h);
  const tap = core.beginHistoryLoad(h, "product");
  assert.equal(tap.query.before, "o~7");
  assert.equal(core.endHistoryLoad(h, refresh, p1(8), 4000), false);
  assert.equal(core.endHistoryLoad(h, tap, { items: [{ code: "P8", owner: "product" }], counts: { product: 4 }, more: { product: { left: 3, before: "p~8" } } }, 4000), true);
  assert.deepEqual(h.items.map((r) => r.code), ["O7", "P8"]);
  // A failed page 1 is remembered and retried; a failed card page leaves the card as it was.
  core.resetHistory(h, { q: "disk" });
  const failed = core.beginHistoryLoad(h);
  assert.deepEqual([failed.query.window, failed.query.q], ["all", "disk"]);
  assert.equal(core.endHistoryLoad(h, failed, null, 5000), true);
  assert.deepEqual([h.failed, h.loaded, h.pending], [true, false, []]);
  assert.equal(core.historyRefreshDue(h, 5000 + core.HISTORY_REFRESH_MS), true);
});

test("R2-5 reopen and day changes refresh all ledgers; same-day polls preserve paged rows", () => {
  const h = core.newHistoryState();
  assert.equal(core.historyRefreshDue(h, 0, 0), true, "never asked: due at once");
  core.endHistoryLoad(h, core.beginHistoryLoad(h), { items: [{ code: "O1", owner: "ops" }], counts: { ops: 9 }, more: { ops: { left: 8, before: "o~1" } } }, 1000);
  assert.equal(core.historyRefreshDue(h, 1500), false, "fresh");
  assert.equal(core.historyRefreshDue(h, 1500, 0), true, "reopen: refresh whatever its age");
  assert.equal(core.historyRefreshDue(h, 1000 + core.HISTORY_REFRESH_MS), true, "stale: the next poll refreshes it");
  // The cached total never outlives a refresh: page 1 replaces every number.
  core.endHistoryLoad(h, core.beginHistoryLoad(h), { items: [], counts: { ops: 2 }, more: {} }, 90e6);
  assert.equal(core.historyTabCount(h, { threads_today: 2 }), 2);
  // Expanded rows survive same-day polls, but not a reopen or a new day.
  core.endHistoryLoad(h, core.beginHistoryLoad(h), { items: [{ code: "O1", owner: "ops" }], counts: { ops: 9 }, more: { ops: { left: 8, before: "o~1" } } }, 90e6);
  core.endHistoryLoad(h, core.beginHistoryLoad(h, "ops"), { items: [{ code: "O2", owner: "ops" }], counts: { ops: 9 }, more: { ops: { left: 7, before: "o~2" } } }, 90e6);
  assert.equal(core.historyRefreshDue(h, 90e6 + 60000), false);
  assert.equal(core.historyRefreshDue(h, 90e6, 0), true);
  assert.equal(core.historyRefreshDue(h, 90e6 + 86400e3), true);
  assert.deepEqual(h.items.map((r) => r.code), ["O1", "O2"]);
});

test("R2-6 an older server waits for all offset pages before counting workspace rows", () => {
  const h = core.newHistoryState();
  core.endHistoryLoad(h, core.beginHistoryLoad(h), { items: [{ code: "O1", owner: "ops" }, { code: "P1", owner: "product" }], total: 5, has_more: true });
  assert.deepEqual([h.counts, own(h.more)], [null, { [core.HISTORY_REST]: {} }]);
  assert.deepEqual(core.groupHistoryByWorkspace(h.items, { workspaces: WS, counts: h.counts, more: h.more }).map((g) => [g.owner, g.total, g.more]),
    [["ops", null, null], ["product", null, null]], "partial rows cannot stand in for a workspace total");
  const rest = core.beginHistoryLoad(h, core.HISTORY_REST);
  assert.deepEqual([rest.query.offset, rest.query.owner, rest.query.before], [2, "", ""], "the old server pages by offset");
  core.endHistoryLoad(h, rest, { items: [{ code: "P1", owner: "product" }, { code: "L1", owner: "personal" }], total: 5, has_more: true });
  assert.deepEqual([h.items.map((r) => r.code), own(h.more), h.paged], [["O1", "P1", "L1"], { [core.HISTORY_REST]: {} }, true]);
  core.endHistoryLoad(h, core.beginHistoryLoad(h, core.HISTORY_REST), { items: [{ code: "L2", owner: "personal" }], total: 5, has_more: false });
  assert.deepEqual([h.items.length, own(h.more)], [4, {}], "the last page removes the button");
  assert.equal(core.historyTabCount(h, { cleared_today: 9 }), 0, "and no tab number is invented");
});

// ---- D422 round 3: one regression test per review finding ------------------------------------------

test("R3-2 a refused (stale) cursor empties the ledger and asks for page 1: no row, number or button of the old ledger survives", () => {
  const p1 = { items: [{ code: "O1", owner: "ops" }, { code: "P1", owner: "product" }], counts: { ops: 7, product: 3 },
    more: { ops: { left: 6, before: "2026-12-09T19:50:00Z~41~0123456789abcdef" }, product: { left: 2, before: "2026-12-09T19:50:00Z~41~fedcba9876543210" } } };
  const h = core.newHistoryState();
  core.endHistoryLoad(h, core.beginHistoryLoad(h), p1, 1000);
  // The cursor is the server's own word, sent back untouched (position and generation).
  const ops = core.beginHistoryLoad(h, "ops"), product = core.beginHistoryLoad(h, "product");
  assert.equal(ops.query.before, "2026-12-09T19:50:00Z~41~0123456789abcdef");
  assert.match(core.historyQueryString(ops.query), /&owner=ops&before=2026-12-09T19%3A50%3A00Z~41~0123456789abcdef$/);
  // Midnight, or a follow-up on a thread not shown yet: the server answers `stale` with nothing to merge.
  const gen = h.gen;
  assert.equal(core.endHistoryLoad(h, ops, { items: [], counts: {}, more: {}, has_more: false, stale: true }, 2000), core.HISTORY_RELOAD);
  assert.deepEqual([h.items, h.counts, own(h.more), h.loaded, h.paged, h.pending], [[], null, {}, false, false, []],
    "yesterday's rows are not kept under an empty count");
  assert.ok(h.gen > gen);
  assert.equal(core.endHistoryLoad(h, product, { items: [{ code: "P2", owner: "product" }], counts: { product: 3 }, more: {} }, 2000), false,
    "a page of the old ledger still on its way is dropped");
  assert.equal(core.beginHistoryLoad(h, "ops"), null, "and no old button can ask again");
  // Page 1 of the same range is what comes next, and it is a normal load.
  const again = core.beginHistoryLoad(h);
  assert.deepEqual([again.query.window, again.query.before, again.query.owner], ["today", "", ""]);
  assert.equal(core.endHistoryLoad(h, again, { items: [], counts: {}, more: {} }, 3000), true);
  assert.deepEqual([h.items, own(h.counts), h.loaded], [[], {}, true]);
  assert.equal(core.historyTabCount(h, { threads_today: 0 }), 0, "the new day's Today is empty, in rows and in numbers");
  // `stale` is the server's word on a card's cursor only: it never turns a page 1 into a loop.
  const first = core.beginHistoryLoad(h);
  assert.equal(core.endHistoryLoad(h, first, { ...p1, stale: true }, 4000), true);
  assert.equal(h.items.length, 2);
});

test("R3-3 `constructor` and `prototype` are workspaces like any other: rows, totals and cursors are kept", () => {
  const ids = ["constructor", "prototype", "toString", "hasOwnProperty"];
  const row = (owner, n = 1) => ({ code: `C${n}`, root_code: `C${n}`, owner, last_at: iso(n * 1e5) });
  const counts = Object.fromEntries(ids.map((id, i) => [id, 5 + i]));
  const more = Object.fromEntries(ids.map((id, i) => [id, { left: 4 + i, before: `c~${i}~0123456789abcdef` }]));
  const h = core.newHistoryState();
  core.endHistoryLoad(h, core.beginHistoryLoad(h), { items: ids.map((id) => row(id)), counts, more, has_more: true }, 1000);
  assert.deepEqual(h.items.map((r) => r.owner), ids, "every row is kept");
  assert.deepEqual([own(h.counts), own(h.more)], [counts, more], "and every total and cursor");
  assert.equal(core.historyTabCount(h, null), 5 + 6 + 7 + 8);
  const groups = core.groupHistoryByWorkspace(h.items, { workspaces: WS, counts: h.counts, more: h.more });
  assert.deepEqual(groups.map((g) => [g.owner, g.total, g.items.length, g.more.left]), ids.map((id, i) => [id, 5 + i, 1, 4 + i]));
  for (const id of ids) {
    assert.equal(core.historyQuery({ owner: id }).owner, id);
    assert.equal(core.historyRowKey(row(id)), `${id} C1`);
  }
  // The card pages from its own cursor, and its page lands on its own rows, count and cursor.
  const ticket = core.beginHistoryLoad(h, "constructor");
  assert.deepEqual([ticket.query.owner, ticket.query.before], ["constructor", "c~0~0123456789abcdef"]);
  assert.match(core.historyQueryString(ticket.query), /&owner=constructor&before=c~0~0123456789abcdef$/);
  assert.equal(core.endHistoryLoad(h, ticket, { items: [row("constructor", 2), row("constructor", 3), row("constructor", 4), row("constructor", 5), row("prototype", 3)], counts: { constructor: 5, prototype: 99 }, more: {} }, 2000), true);
  assert.deepEqual(h.items.map((r) => [r.owner, r.code]).filter(([o]) => o === "constructor"), [["constructor", "C1"], ["constructor", "C2"], ["constructor", "C3"], ["constructor", "C4"], ["constructor", "C5"]]);
  assert.deepEqual([h.items.length, h.counts.prototype, h.counts.constructor, Object.keys(h.more)], [8, 6, 5, ["prototype", "toString", "hasOwnProperty"]]);
  // The storage is own-key-only: an id nobody sent reads as nothing, whatever Object.prototype calls it.
  const plain = core.newHistoryState();
  core.endHistoryLoad(plain, core.beginHistoryLoad(plain), { items: [row("ops")], counts: { ops: 1 }, more: { ops: { left: 1, before: "c~9~0123456789abcdef" } } }, 1000);
  assert.equal(Object.getPrototypeOf(plain.counts), null);
  assert.equal(Object.getPrototypeOf(plain.more), null);
  assert.equal(Object.getPrototypeOf(core.newHistoryState().more), null);
  for (const id of [...ids, "valueOf", "__proto__"]) {
    assert.equal(core.beginHistoryLoad(plain, id), null, `${id}: no card, no request`);
    assert.equal(plain.counts[id], undefined, id);
  }
  assert.deepEqual(core.groupHistoryByWorkspace(plain.items, { workspaces: WS, counts: plain.counts, more: plain.more }).map((g) => [g.owner, g.total]), [["ops", 1]]);
  // "__proto__" is not id-shaped, so it is still never a key; a JSON body cannot smuggle one in.
  const hostile = core.mergeHistoryPage(null, JSON.parse('{"items":[{"code":"X1","owner":"__proto__"}],"counts":{"__proto__":3,"ops":1},"more":{"__proto__":{"left":2,"before":"c"}}}'));
  assert.deepEqual([hostile.items, own(hostile.counts), own(hostile.more)], [[], { ops: 1 }, {}]);
  assert.equal(core.historyQuery({ owner: "__proto__" }).owner, "");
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
  vm.runInContext("youSection = 'history'; isYouPageOpen = () => true; setPersistedView = () => {}; canHideWaiting = () => false; activeDetailCode = ''", ctx);
  return { ctx, els, fetched, timers, store };
}

/** The filter and position one ledger request asked for. */
const asked = (f) => ({ window: f.window, q: f.q, owner: f.owner, before: f.before || "", offset: f.offset });
const tick = () => new Promise((r) => setImmediate(r));

const ROWS = [
  { code: "PS8", root_code: "PS8", owner: "product", title: "Pricing <b>headline</b>", turns: 2, last_at: new Date(Date.now() - 6 * 60e3).toISOString(), outcome: { type: "chose", letter: "B", text: "Outcome-first" } },
  { code: "PS10", root_code: "PS10", owner: "product", title: "Sunset export?", turns: 1, last_at: new Date(Date.now() - 2 * 3600e3).toISOString(), outcome: { type: "waiting", text: "steer: check accounts" } },
  { code: "OS4", root_code: "OS4", owner: "ops", title: "Prune routine live", turns: 3, last_at: new Date(Date.now() - 9 * 60e3).toISOString(), outcome: { type: "read", text: "Acknowledged" } },
];

test("PWA History distinguishes working, completed and chosen rows", () => {
  const { ctx } = loadPwa();
  const row = (outcome) => ctx._histRowHtml({ ...ROWS[0], outcome }, NOW);
  const progress = row({ type: "working", text: "Checking" });
  assert.match(progress, /aria-label="[^"]*Working · Checking,/);
  assert.ok(progress.includes('<span class="hist-square" aria-hidden="true"></span><span class="hist-out-l">Working</span> · Checking'));
  assert.doesNotMatch(progress, /✓|Done/);
  assert.match(row({ type: "done", text: "Verified" }), /✓.*Done.* · Verified/);
  const choice = row({ ...ROWS[0].outcome, status: "Checking" });
  assert.match(choice, /Chose B/);
  assert.doesNotMatch(choice, /✓|Done/);
});

test("PWA ledger: System card pinned, hairline, one button per thread opening the root, outcome line, no leaks", () => {
  const { ctx, els } = loadPwa();
  ctx.ROWS = ROWS;
  vm.runInContext("histState().items = ROWS; histState().loaded = true; renderRecentActivity()", ctx);
  const html = els.get("recentList").innerHTML;
  const order = [...html.matchAll(/data-owner="([a-z]+)">\s*<div|<hr class="(hist-divider)">/g)].map((m) => m[1] || m[2]);
  assert.deepEqual(order, ["ops", "hist-divider", "product"]);
  assert.match(html, /<span class="hist-count">2 threads<\/span>/);
  assert.match(html, /<span class="hist-count">1 thread<\/span>/);
  assert.match(html, /<button type="button" class="hist-row" data-card-code="PS8" data-owner="product" aria-label="Pricing &#60;b&#62;headline&#60;\/b&#62;, Chose B · Outcome-first, 2 turns, 6m" onclick="openArchivedCard\(this\.dataset\.cardCode, null, this\.dataset\.owner\)">/);
  assert.match(html, /<span class="hist-turns">2 turns<\/span><span class="hist-time">6m<\/span>/);
  assert.match(html, /<span class="hist-letter">B<\/span><span class="hist-out-l">Chose B<\/span> · Outcome-first/);
  assert.match(html, /<span class="hist-out is-waiting"><span class="hist-dot" aria-hidden="true"><\/span><span class="hist-out-l">No update<\/span> · You said “check accounts”/);
  assert.doesNotMatch(html, /steer:|Acknowledged|<b>/);
  assert.doesNotMatch(html, /hist-turns">1 turns/, "single-turn threads show no turns pill");
  assert.doesNotMatch(html, /onclick="[^"]*\$\{|onclick="[^"]*'(?:PS|OS)/, "no interpolated inline JS");
});

test("PWA ledger: collapse is remembered separately from Working, and survives a re-render (poll)", () => {
  const { ctx, els, store } = loadPwa({ stored: JSON.stringify(["product"]) });
  ctx.ROWS = ROWS;
  vm.runInContext("histState().items = ROWS; histState().loaded = true; renderRecentActivity()", ctx);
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
  assert.equal(els.get("histWin-week").attrs["aria-pressed"], "true", "the pill answers the tap at once");
  assert.match(els.get("recentList").innerHTML, /<p class="act-empty">Loading…<\/p>/);
  await tick();
  assert.deepEqual(asked(fetched.at(-1)), { offset: 0, window: "week", q: "", owner: "", before: "" });
  assert.equal(els.get("histWin-week").attrs["aria-pressed"], "true");
  assert.equal(els.get("histWin-today").attrs["aria-pressed"], "false");
  assert.match(els.get("recentList").innerHTML, /<p class="act-empty">Nothing this week\.<\/p>/);
  vm.runInContext("onHistorySearchInput('  checkout  ')", ctx);
  assert.equal(fetched.length, 1, "debounced");
  timers.at(-1)();
  await tick();
  assert.deepEqual(asked(fetched.at(-1)), { offset: 0, window: "all", q: "checkout", owner: "", before: "" }, "a query searches all time");
  assert.equal(els.get("histWin-week").attrs["aria-pressed"], "false", "so no pill is pressed");
  assert.match(els.get("recentList").innerHTML, /No matches for “checkout”\./);
  vm.runInContext("clearHistorySearch()", ctx);
  await tick();
  assert.deepEqual(asked(fetched.at(-1)), { offset: 0, window: "week", q: "", owner: "", before: "" });
  // A page 1 that cannot load says so instead of sitting on "Loading…" or on another range's rows.
  ctx.fetchHistoryLedger = async () => { throw new Error("offline"); };
  vm.runInContext("setHistoryWindow('earlier')", ctx);
  await tick();
  assert.match(els.get("recentList").innerHTML, /<p class="act-empty">Could not load history\.<\/p>/);
});

test("D454 PWA: closed boxes show full server counts; opening one loads every page without a more button", async () => {
  const { ctx, els, fetched } = loadPwa({ stored: JSON.stringify(["ops", "product", "personal"]) });
  const html = () => els.get("recentList").innerHTML;
  const counts = { ops: 73, product: 51, personal: 4 };
  const rows = (owner, from, n) => Array.from({ length: n }, (_, i) => ({ code: `${owner === "ops" ? "O" : "P"}${from + i + 1}`, owner, title: "Completed" }));
  ctx.fetchHistoryLedger = async (q) => {
    fetched.push(q);
    if (!q.owner) return { items: rows("ops", 0, 30), counts, more: { ops: { left: 43, before: "30" }, product: { left: 51, before: "0" }, personal: { left: 4, before: "0" } } };
    const start = Number(q.before), n = Math.min(30, counts[q.owner] - start), end = start + n;
    return { items: rows(q.owner, start, n), counts: { [q.owner]: counts[q.owner] }, more: end < counts[q.owner] ? { [q.owner]: { left: counts[q.owner] - end, before: String(end) } } : {} };
  };
  await vm.runInContext("fetchRecentPage()", ctx);
  assert.equal(fetched.length, 1, "closed boxes do not fetch their rows");
  assert.match(els.get("youHistorySub").textContent, /^128 threads? · by workspace$/);
  assert.match(html(), /aria-label="Product, 51 threads"/);
  assert.doesNotMatch(html(), /Load more|Load remaining|recent-more-btn/);
  vm.runInContext("toggleWaitGroup('product', 1)", ctx);
  await tick();
  assert.deepEqual(fetched.slice(1).map(q => [q.owner, q.before]), [["product", "0"], ["product", "30"]]);
  assert.equal(vm.runInContext("histState().items.filter(r => r.owner === 'product').length", ctx), 51);
  assert.match(html(), /data-card-code="P51"/);
  assert.match(els.get("youHistorySub").textContent, /^128 threads? · by workspace$/, "loaded pages never change true totals");
  vm.runInContext("toggleWaitGroup('ops', 1)", ctx);
  await tick();
  assert.equal(vm.runInContext("histState().items.filter(r => r.owner === 'ops').length", ctx), 73);
  assert.equal(fetched.filter(q => q.owner === "personal").length, 0);
  assert.doesNotMatch(html(), /Load more|Load remaining|recent-more-btn/);
});

test("R2-4 PWA: a continuation of the old range cannot act on the new one; concurrent loads survive polls", async (t) => {
  const { ctx, els, fetched } = loadPwa({ stored: JSON.stringify(["ops", "product"]) });
  let clock = Date.now();
  t.mock.method(Date, "now", () => clock);
  const html = () => els.get("recentList").innerHTML;
  const row = (code, owner) => ({ code, root_code: code, owner, title: code, turns: 1, last_at: new Date(clock - 3600e3).toISOString(), outcome: { type: "done", text: "" } });
  const more = (left) => ({ left, before: "2026-12-09T18:00:00Z~7" });
  const page1 = (win) => (win === "week"
    ? { items: [row("OS1", "ops"), row("PS1", "product")], counts: { ops: 9, product: 6 }, more: { ops: more(8), product: more(5) }, has_more: true }
    : { items: [row("OS1", "ops")], counts: { ops: 1 }, more: {}, has_more: false });
  const held = {};
  ctx.fetchHistoryLedger = (q) => {
    fetched.push(q);
    return new Promise((resolve) => { held[q.owner || q.window] = resolve; });
  };
  vm.runInContext("youSection = 'history'; isYouPageOpen = () => true; canHideWaiting = () => false; activeDetailCode = ''", ctx);
  vm.runInContext("setHistoryWindow('week')", ctx);
  held.week(page1("week"));
  await tick();
  assert.match(html(), /aria-label="Ops, 9 threads"/);

  // (a) Today is asked for; before it answers, a This week button is tapped (its handler runs for "ops").
  vm.runInContext("setHistoryWindow('today')", ctx);
  assert.doesNotMatch(html(), /recent-more-btn/, "the old range's buttons leave the screen with the tap");
  vm.runInContext("fetchRecentPage('ops')", ctx);
  await tick();
  assert.deepEqual(fetched.filter((f) => f.owner).length, 0, "an old button asks nothing in the new range");
  held.today(page1("today"));
  await tick();
  assert.match(html(), /aria-label="Ops, 1 thread"/, "Today's page 1 lands; ranges never mix");
  assert.doesNotMatch(html(), /data-card-code="PS1"|Load more/);

  // (b) A Load more is pending when a poll comes due and another card is tapped: both pages land, no page 1 is sent.
  vm.runInContext("setHistoryWindow('week')", ctx);
  held.week(page1("week"));
  await tick();
  const sent = fetched.length;
  vm.runInContext("fetchRecentPage('product')", ctx);
  clock += 60000;
  vm.runInContext("renderActivityFromState({ waiting: [] })", ctx);
  vm.runInContext("fetchRecentPage('ops')", ctx);
  vm.runInContext("fetchRecentPage('ops')", ctx);
  await tick();
  assert.deepEqual(fetched.slice(sent).map((f) => f.owner), ["product", "ops"], "one request per card, and no poll refresh over them");
  held.ops({ items: [row("OS2", "ops")], counts: { ops: 9 }, more: { ops: more(7) }, has_more: true });
  await tick();
  held.product({ items: [2, 3, 4, 5, 6].map(n => row(`PS${n}`, "product")).concat(row("OS3", "ops")), counts: { product: 6, ops: 99 }, more: {}, has_more: false });
  await tick();
  assert.match(html(), /data-card-code="OS2"/, "the first card's page landed");
  assert.match(html(), /data-card-code="PS2"/, "and so did the second: neither cancelled the other");
  assert.doesNotMatch(html(), /data-card-code="OS3"/, "a card's page adds only its own rows");
  assert.match(html(), /aria-label="Ops, 9 threads"/, "and only its own count");
  assert.match(html(), /aria-label="Ops, 9 threads"/);
  assert.doesNotMatch(html(), /recent-more-btn" data-owner="product"/);
});

// The PWA already refreshed like this; the Desktop regression for finding 5 is S2-15c in herdr/steer/tests/test_slice2.mjs.
test("D422 PWA: an unpaged ledger refreshes when History is reopened and when a poll finds it stale (as Desktop now does)", async (t) => {
  const { ctx, els, fetched } = loadPwa();
  let clock = Date.now();
  t.mock.method(Date, "now", () => clock);
  let n = 4;
  ctx.fetchHistoryLedger = async (q) => { fetched.push(q); return { items: [], counts: { ops: n }, more: {}, has_more: false, stats: { threads_today: n } }; };
  vm.runInContext("setPersistedView = () => {}; triggerHaptic = () => {}; isYouPageOpen = () => true; canHideWaiting = () => false; activeDetailCode = ''", ctx);
  vm.runInContext("setYouSection('history', { quiet: true })", ctx);
  await tick();
  assert.match(els.get("youHistorySub").textContent, /^4 threads? · by workspace$/);
  // Away on Working while two more threads finish, then back: the cached 4 is replaced.
  n = 6;
  vm.runInContext("setYouSection('later', { quiet: true })", ctx);
  vm.runInContext("setYouSection('history', { quiet: true })", ctx);
  await tick();
  assert.equal(fetched.length, 2, "reopening History asks again");
  assert.match(els.get("youHistorySub").textContent, /^6 threads? · by workspace$/);
  // Left open overnight: the first poll of the new day replaces yesterday's numbers.
  n = 1;
  vm.runInContext("renderActivityFromState({ waiting: [] })", ctx);
  await tick();
  assert.equal(fetched.length, 2, "a fresh ledger is not asked for again");
  clock += 8 * 3600e3;
  vm.runInContext("renderActivityFromState({ waiting: [] })", ctx);
  await tick();
  assert.equal(fetched.length, 3);
  assert.match(els.get("youHistorySub").textContent, /^1 threads? · by workspace$/);
});

test("D454 PWA: an older server drains its offset pages automatically, without partial totals", async () => {
  const { ctx, els, fetched } = loadPwa();
  let finish;
  const old = { code: "PS30", owner: "personal", title: "Older" };
  ctx.fetchHistoryLedger = async (q) => {
    fetched.push(q);
    return q.offset ? new Promise(resolve => { finish = resolve; }) : { items: ROWS, total: 4, has_more: true };
  };
  const loaded = vm.runInContext("fetchRecentPage()", ctx);
  await tick();
  assert.match(els.get("recentList").innerHTML, /Counting threads/);
  assert.doesNotMatch(els.get("recentList").innerHTML, /Load more|2 threads/);
  finish({ items: [old], total: 4, has_more: false });
  await loaded;
  assert.equal(fetched.at(-1).offset, 3);
  assert.match(els.get("recentList").innerHTML, /data-card-code="PS30"/);
  assert.doesNotMatch(els.get("recentList").innerHTML, /Load more|Counting threads/);
});

/** static/js/api.js on a bare context with a scripted GET /api/item: what Detail was asked for and what it opened. */
function loadApi(answer) {
  const log = { asked: [], opened: [], toasts: [] };
  const ctx = {
    Date, Promise, setTimeout, clearTimeout, Object, String, Math, JSON,
    viewEpoch: 0, userChangedView: false, CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/,
    document: { getElementById: () => null },
    _hideSystemPage() {}, _hideDetailPage() {}, _syncBodyOverflow() {},
    toast: (m) => log.toasts.push(m),
    openDetail: (code, item) => log.opened.push([code, item.owner, item.subject]),
    fetch: async (url) => {
      log.asked.push(url);
      const r = answer(new URL(url, "http://steer.local"));
      return { ok: r.status === 200, status: r.status, json: async () => r.body };
    },
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/api.js"), ctx, { filename: "api.js" });
  ctx.fetchWithin = (url, opts) => ctx.fetch(url, opts); // link.js
  return { ctx, log };
}

test("R3-1 PWA: a History row opens its own workspace's card; a code two workspaces share never opens the other one", async () => {
  // A legacy import left A1 in both Ops and Product. The ledger shows two rows; each carries its own workspace.
  const twin = (owner, title) => ({ code: "A1", root_code: "A1", owner, title, turns: 1, last_at: iso(6 * 60e3), outcome: { type: "done", text: "" } });
  const { ctx, els } = loadPwa();
  ctx.TWINS = [twin("ops", "Ops twin"), twin("product", "Product twin")];
  vm.runInContext("histState().items = TWINS; renderRecentActivity()", ctx);
  const rows = [...els.get("recentList").innerHTML.matchAll(/class="hist-row" data-card-code="(\w+)" data-owner="(\w+)"[^>]*onclick="([^"]*)"/g)].map((m) => m.slice(1));
  const tap = "openArchivedCard(this.dataset.cardCode, null, this.dataset.owner)";
  assert.deepEqual(rows, [["A1", "ops", tap], ["A1", "product", tap]], "the row hands Detail its workspace, as data (never interpolated JS)");

  // This server matches (code, owner): each row gets its own card.
  const CARDS = { ops: { code: "A1", owner: "ops", subject: "Ops twin" }, product: { code: "A1", owner: "product", subject: "Product twin" } };
  const exact = loadApi((u) => {
    const card = CARDS[u.searchParams.get("owner")];
    return u.searchParams.has("owner") ? (card ? { status: 200, body: card } : { status: 404, body: { error: "not found" } }) : { status: 409, body: { error: "ambiguous code" } };
  });
  for (const [, owner] of rows) await vm.runInContext(`openArchivedCard("A1", null, ${JSON.stringify(owner)})`, exact.ctx);
  assert.deepEqual(exact.log.asked, ["/api/item/A1?owner=ops", "/api/item/A1?owner=product"]);
  assert.deepEqual(exact.log.opened, [["A1", "ops", "Ops twin"], ["A1", "product", "Product twin"]], "Ops opens Ops, Product opens Product");
  // Opened by code alone (a deep link, an alert row), the shared code is refused by the server: nothing opens.
  assert.equal(await vm.runInContext('openArchivedCard("A1")', exact.ctx), false);
  assert.equal(exact.log.asked.at(-1), "/api/item/A1");
  assert.equal(exact.log.opened.length, 2);
  assert.deepEqual(exact.log.toasts, ["Card A1 is no longer available"]);

  // A server that ignores ?owner= answers Product for both rows: the Ops row is refused, never shown as Product.
  const older = loadApi(() => ({ status: 200, body: CARDS.product }));
  assert.equal(await vm.runInContext('openArchivedCard("A1", null, "ops")', older.ctx), false);
  assert.equal(await vm.runInContext('openArchivedCard("A1", null, "product")', older.ctx), true);
  assert.deepEqual(older.log.opened, [["A1", "product", "Product twin"]]);
  assert.deepEqual(older.log.toasts, ["Card A1 is no longer available"]);
  // The workspace id is encoded, never spliced into the path.
  await vm.runInContext('openArchivedCard("A1", null, "a&b=c d")', older.ctx);
  assert.equal(older.log.asked.at(-1), "/api/item/A1?owner=a%26b%3Dc%20d");
});

test("R3-2 PWA: a stale cursor reloads page 1 at once; yesterday's rows never sit under today's empty count", async () => {
  const { ctx, els, fetched } = loadPwa({ stored: JSON.stringify(["ops", "product"]) });
  const html = () => els.get("recentList").innerHTML;
  const row = (code, owner) => ({ code, root_code: code, owner, title: code, turns: 1, last_at: iso(3600e3), outcome: { type: "done", text: "" } });
  const cursor = "2026-12-09T19:50:00Z~41~0123456789abcdef";
  let day = 1;
  ctx.fetchHistoryLedger = async (q) => {
    fetched.push(q);
    if (q.owner) return { items: [], counts: {}, more: {}, total: 0, has_more: false, stale: true }; // the day rolled over
    return day === 1
      ? { items: [row("OS1", "ops"), row("PS1", "product")], counts: { ops: 7, product: 3 }, more: { ops: { left: 6, before: cursor }, product: { left: 2, before: cursor } }, has_more: true, stats: { threads_today: 10 } }
      : { items: [], counts: {}, more: {}, total: 0, has_more: false, stats: { threads_today: 0 } };
  };
  vm.runInContext("fetchHistoryLedger = globalThis.fetchHistoryLedger; setHistoryWindow('today')", ctx);
  await tick();
  assert.match(html(), /aria-label="Ops, 7 threads"/);
  assert.match(els.get("youHistorySub").textContent, /^10 threads? · by workspace$/);
  day = 2;
  await vm.runInContext("fetchRecentPage('ops')", ctx);
  await tick();
  assert.deepEqual(fetched.map(asked), [
    { window: "today", q: "", owner: "", before: "", offset: 0 },
    { window: "today", q: "", owner: "ops", before: cursor, offset: 0 },
    { window: "today", q: "", owner: "", before: "", offset: 0 },
  ], "the refused cursor is followed by page 1 of the same range, with no second tap");
  assert.doesNotMatch(html(), /data-card-code|hist-count|Load more/, "none of yesterday's rows, numbers or buttons stays");
  assert.match(html(), /Nothing today\./);
  assert.equal(els.get("youHistorySub").textContent, "Your decisions, by workspace", "the tab number is the new day's too");
  assert.equal(vm.runInContext("histState().paged", ctx), false, "and the ledger is an ordinary unpaged one again");
});

test("R4-5 PWA: a retired workspace called `constructor` is named by its id, never by a function (the production ownerName)", () => {
  // The other PWA tests stub ownerName. This one loads the real one from state.js, with the real owner chip.
  const { ctx, els } = loadPwa();
  delete ctx.ownerName;
  vm.runInContext(read("static/js/state.js"), ctx, { filename: "state.js" });
  assert.match(String(ctx.ownerName), /^function ownerName\(key\)/, "state.js's own function");
  const run = (code) => vm.runInContext(code, ctx);
  run(`applyClientConfig({ workspaces: [{ id: "ops", label: "Ops", kind: "system" }, { id: "product", label: "Product" }] }, false)`);
  // Ids that History can hold (archived rows of retired workspaces) and that are also names on Object.prototype.
  const inherited = ["constructor", "toString", "valueOf", "hasOwnProperty", "isPrototypeOf", "toLocaleString"];
  for (const id of inherited) {
    assert.equal(ctx.ownerName(id), id, `${id} is shown as itself`);
    assert.equal(typeof ctx.ownerName(id), "string");
    assert.equal(ctx.ownerChipHtml(id), `<span class="owner-label">${id}</span>`);
  }
  assert.deepEqual(["ops", "product", "retired-2024"].map((id) => ctx.ownerName(id)), ["Ops", "Product", "retired-2024"]);
  // On screen: the History card of a retired `constructor` workspace, its head and its screen-reader name.
  ctx.ROWS = [{ code: "C1", root_code: "C1", owner: "constructor", title: "Old thread", turns: 1, last_at: new Date(Date.now() - 6e4).toISOString(), outcome: { type: "read", text: "" } },
    { ...ROWS[2] }];
  run("histState().items = ROWS; histState().counts = Object.assign(Object.create(null), { constructor: 1, ops: 1 }); renderRecentActivity()");
  const html = els.get("recentList").innerHTML;
  assert.match(html, /data-owner="constructor" aria-label="constructor, 1 thread"/);
  assert.match(html, /<span class="wait-group-name">constructor<\/span><span class="hist-count">1 thread<\/span>/);
  assert.doesNotMatch(html, /native code|function |\[object/, "no function source is ever a workspace name");
  // A workspace configured under such an id keeps its label, and the Detail follow-up gate still reads own keys.
  run(`applyClientConfig({ workspaces: [{ id: "constructor", label: "Builders" }] }, false)`);
  assert.equal(ctx.ownerName("constructor"), "Builders");
  assert.equal(ctx.ownerName("ops"), "ops", "ops left the config: its id is all that is known");
  // The inline-enrichment map is read the same way (deck.js formatInline).
  assert.match(read("static/js/deck.js"), /Object\.hasOwn\(WORKSPACE_ENRICHMENT, item\.owner\) && WORKSPACE_ENRICHMENT\[item\.owner\]/);
});

test("PWA ledger: a window switch or closing search cancels the pending debounce; a stale in-flight answer is dropped", async () => {
  const { ctx, els, fetched, timers } = loadPwa();
  ctx.clearTimeout = (id) => { if (id) timers[id - 1] = null; };
  const fire = async () => { timers.splice(0).forEach((fn) => fn && fn()); await new Promise((r) => setImmediate(r)); };
  vm.runInContext("onHistorySearchInput('checkout')", ctx);
  vm.runInContext("setHistoryWindow('earlier')", ctx);
  await fire();
  assert.deepEqual(fetched.map((f) => f.q), [""], "zero q= fetch after the window switch");
  assert.equal(fetched.at(-1).window, "all");
  assert.equal(els.get("histWin-all").attrs["aria-pressed"], "true");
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
  assert.equal(vm.runInContext("histState().items.length", ctx), 0, "the stale q= page never lands");
  assert.equal(els.get("histWin-today").attrs["aria-pressed"], "true");
});

test("PWA markup + CSS: static bar keeps focus across renders; 44px targets, 16px input, tabular mono, reduced motion", () => {
  const html = read("static/index.html");
  const pane = html.slice(html.indexOf('id="actPaneHistory"'), html.indexOf("</section>", html.indexOf('id="actPaneHistory"')));
  for (const w of ["today", "week", "all"]) assert.match(pane, new RegExp(`id="histWin-${w}" aria-pressed="(true|false)" onclick="setHistoryWindow\\('${w}'\\)"`));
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

 test("D454 PWA: failed and non-advancing pages stop and offer retry without changing the total", async () => {
  const { ctx, els, fetched } = loadPwa();
  let fail = true;
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    if (!q.owner) return { items: [{ code: "O1", owner: "ops" }], counts: { ops: 2 }, more: { ops: { left: 1, before: "c1" } } };
    if (fail) throw Error("offline");
    return { items: [{ code: "O2", owner: "ops" }], counts: { ops: 2 }, more: {} };
  };
  await vm.runInContext("fetchRecentPage()", ctx);
  assert.equal(fetched.length, 2);
  assert.match(els.get("recentList").innerHTML, /Could not load threads · Retry/);
  assert.match(els.get("recentList").innerHTML, /Ops, 2 threads/);
  fail = false;
  await vm.runInContext("fetchRecentPage('ops')", ctx);
  assert.match(els.get("recentList").innerHTML, /data-card-code="O2"/);
  assert.doesNotMatch(els.get("recentList").innerHTML, /Retry|Load more/);
  ctx.fetchHistoryLedger = async q => ({ items: [{ code: "O1", owner: "ops" }], counts: { ops: 2 }, more: { ops: { left: 1, before: "c1" } } });
  await vm.runInContext("fetchRecentPage()", ctx);
  assert.match(els.get("recentList").innerHTML, /Could not load threads · Retry/);
});

test("D454 PWA: collapsing during a request pauses the next page; reopening resumes from its cursor", async () => {
  const { ctx, fetched } = loadPwa();
  let finish;
  ctx.fetchHistoryLedger = q => {
    fetched.push(q);
    if (!q.owner) return Promise.resolve({ items: [{ code: "O1", owner: "ops" }], counts: { ops: 3 }, more: { ops: { left: 2, before: "1" } } });
    return new Promise(resolve => { finish = resolve; });
  };
  const loading = vm.runInContext("fetchRecentPage()", ctx);
  await tick();
  vm.runInContext("toggleWaitGroup('ops', 1)", ctx);
  finish({ items: [{ code: "O2", owner: "ops" }], counts: { ops: 3 }, more: { ops: { left: 1, before: "2" } } });
  await loading;
  assert.equal(fetched.length, 2, "closing pauses after the in-flight page");
  vm.runInContext("toggleWaitGroup('ops', 1)", ctx);
  assert.equal(fetched.at(-1).before, "2");
  finish({ items: [{ code: "O3", owner: "ops" }], counts: { ops: 3 }, more: {} });
  await tick();
  assert.equal(vm.runInContext("histState().items.length", ctx), 3);
});

test("D454 PWA: repeated stale cursors stop after one automatic restart", async () => {
  const { ctx, els, fetched } = loadPwa();
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    return q.owner ? { stale: true, items: [], counts: {}, more: {} }
      : { items: [{ code: "O1", owner: "ops" }], counts: { ops: 2 }, more: { ops: { left: 1, before: "c1" } } };
  };
  await vm.runInContext("fetchRecentPage()", ctx);
  assert.equal(fetched.length, 4);
  assert.match(els.get("recentList").innerHTML, /Could not load history/);
});

test("D454 PWA: the partial offline snapshot never supplies workspace totals", () => {
  const { ctx, els } = loadPwa();
  ctx.ROWS = ROWS;
  vm.runInContext("histState().items = ROWS; renderRecentActivity()", ctx);
  assert.match(els.get("recentList").innerHTML, /Counting threads/);
  assert.doesNotMatch(els.get("recentList").innerHTML, /[12] threads?/);
});


for (const mode of ["duplicate", "foreign", "cycle", "unbounded", "legacy"]) {
  test(`D454 R2 PWA: ${mode} continuation stops locally`, async () => {
    const { ctx, els, fetched } = loadPwa();
    ctx.fetchHistoryLedger = async q => {
      fetched.push(q);
      const n = fetched.length;
      if (n > 45) throw Error("fixture request ceiling");
      const code = mode === "duplicate" ? "O1" : `O${n}`;
      const items = [{ code, owner: mode === "foreign" && n > 1 ? "product" : "ops" }];
      return mode === "legacy" ? { items, has_more: true }
        : { items, counts: { ops: 1000 }, more: { ops: { left: 999, before: mode === "cycle" ? String(n % 2) : String(n) } } };
    };
    await vm.runInContext("fetchRecentPage()", ctx);
    assert.ok(fetched.length <= (mode === "duplicate" || mode === "foreign" ? 2 : mode === "cycle" ? 3 : 40), `${fetched.length} requests`);
    assert.match(els.get("recentList").innerHTML, /Retry/);
    const count = fetched.length;
    await vm.runInContext(`fetchRecentPage('${mode === "legacy" ? "*" : "ops"}')`, ctx);
    assert.ok(fetched.length > count, "local Retry can resume");
  });
}

for (const away of ["closed", "segment", "background"]) {
  test(`D454 R2 PWA: ${away} History pauses pending continuation and resumes on reopen`, async () => {
    const { ctx, fetched } = loadPwa();
    let finish;
    ctx.fetchHistoryLedger = q => {
      fetched.push(q);
      return new Promise(resolve => { finish = resolve; });
    };
    const loading = vm.runInContext("fetchRecentPage()", ctx);
    vm.runInContext(away === "closed" ? "isYouPageOpen = () => false" : away === "background" ? "document.hidden = true" : "youSection = 'later'", ctx);
    finish({ items: [{ code: "O1", owner: "ops" }], counts: { ops: 2 }, more: { ops: { left: 1, before: "1" } } });
    await tick();
    assert.equal(fetched.length, 1);
    await loading;
    vm.runInContext(away === "background" ? "document.hidden = false; renderActivityFromState({ waiting: [] })" : "isYouPageOpen = () => true; setYouSection('history', { quiet: true })", ctx);
    assert.equal(fetched.length, 2);
    finish({ items: [], counts: {}, more: {} });
    await tick();
  });
}

test("D454 R2 PWA: automatically paged Today refreshes on reopen and across midnight", async t => {
  const { ctx, fetched } = loadPwa();
  let clock = new Date(2026, 11, 10, 23, 59, 50).getTime();
  t.mock.method(Date, "now", () => clock);
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    return { history_range_ends_at: new Date(new Date(2026, 11, 11).getTime()).toISOString(), items: [{ code: q.owner ? "O2" : "O1", owner: "ops" }], counts: { ops: 2 }, more: q.owner ? {} : { ops: { left: 1, before: "1" } } };
  };
  await vm.runInContext("fetchRecentPage()", ctx);
  assert.equal(fetched.length, 2);
  vm.runInContext("youSection = 'later'; setYouSection('history', { quiet: true })", ctx);
  await tick();
  assert.equal(fetched.length, 4, "reopen refreshes automatically paged rows");
  clock += 11000;
  vm.runInContext("renderActivityFromState({ waiting: [] })", ctx);
  await tick();
  assert.equal(fetched.length, 6, "day change refreshes before the normal age threshold");
});


test("D454 R2 PWA: legacy offset cap stops even when the response adds a distinct row", async () => {
  const { ctx, fetched } = loadPwa();
  vm.runInContext(`histState().items = Array.from({ length: 100000 }, (_, i) => ({ code: (i < 99999 ? 'O' : 'Q') + (i % 99999 + 1), owner: 'ops' }));
    histState().more['*'] = {}; renderHistory = () => {}`, ctx);
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    if (fetched.length > 3) throw Error("fixture ceiling");
    return { items: [{ code: 'P' + fetched.length, owner: 'ops' }], has_more: true };
  };
  await vm.runInContext("fetchRecentPage('*')", ctx);
  assert.equal(fetched.length, 1);
  assert.equal(fetched[0].offset, 100000);
  assert.equal(vm.runInContext("histState().errors.includes('*')", ctx), true);
});


test("D454 R2 PWA: foreground paints Retry if the drain exhausted its budget while hidden", () => {
  const { ctx, els } = loadPwa();
  vm.runInContext(`Object.assign(histState(), { loaded: true, paged: true, fetchedAt: Date.now(), drainPages: 40,
    items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 2 }, more: { ops: { left: 1, before: '1' } } });
    renderRecentActivity(); renderActivityFromState({ waiting: [] })`, ctx);
  assert.match(els.get('recentList').innerHTML, /Retry/);
});


test("D454 All time: labels, legacy remembered selection and full-ledger totals in the PWA", async () => {
  assert.deepEqual(core.HISTORY_WINDOWS.map(w => w.label), ['Today', 'This week', 'All time']);
  assert.equal(core.newHistoryState().window, 'today');
  assert.equal(core.historyQuery({ window: 'earlier' }).window, 'all');
  const remembered = core.newHistoryState();
  core.resetHistory(remembered, { window: 'earlier' });
  assert.equal(remembered.window, 'all');
  const { ctx, els, fetched } = loadPwa();
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    return { items: [{ code: 'O1', owner: 'ops' }], counts: { ops: q.window === 'all' ? 91 : 1 }, more: {} };
  };
  vm.runInContext("histState().window = 'earlier'", ctx);
  await vm.runInContext('fetchRecentPage()', ctx);
  assert.equal(fetched.at(-1).window, 'all');
  assert.equal(vm.runInContext('histState().window', ctx), 'all');
  assert.equal(els.get('histWin-all').attrs['aria-pressed'], 'true');
  assert.equal(els.get('youHistorySub').textContent, '91 threads · by workspace');
  assert.match(els.get('recentList').innerHTML, /91 threads/);
  assert.match(read('static/index.html'), /id="histWin-all"[^>]*>All time<\/button>/);
  assert.doesNotMatch(read('static/index.html'), /histWin-earlier/);
});

// D454 R3: exercise the actual PWA request and rendering lifecycle.
test('D454 R3 PWA: foreign-only terminal page preserves verified count and retry cursor', async () => {
  const { ctx, els, fetched } = loadPwa();
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    return q.owner
      ? { items: [{ code: 'P1', owner: 'product' }], counts: { product: 1 }, more: {} }
      : { items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 2 }, more: { ops: { left: 1, before: 'c1' } } };
  };
  await vm.runInContext('fetchRecentPage()', ctx);
  assert.equal(vm.runInContext('histState().counts.ops', ctx), 2);
  assert.equal(vm.runInContext('histState().more.ops.before', ctx), 'c1');
  assert.match(els.get('recentList').innerHTML, /Retry/);
  assert.equal(fetched.length, 2);
});

for (const mode of ['hidden stale', 'pending reopen']) {
  test(`D454 R3 PWA: ${mode} retains range/search and requests page one`, async () => {
    const { ctx, els, fetched } = loadPwa();
    let finish;
    ctx.fetchHistoryLedger = q => {
      fetched.push(q);
      if (fetched.length === 1) return Promise.resolve({ items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 3 }, more: { ops: { left: 2, before: 'c1' } } });
      return new Promise(resolve => { finish = resolve; });
    };
    vm.runInContext("reloadHistory({ window: 'week', q: 'needle' })", ctx);
    await tick();
    vm.runInContext('document.hidden = true', ctx);
    if (mode === 'pending reopen') vm.runInContext('document.hidden = false; refreshHistoryShown()', ctx);
    finish(mode === 'hidden stale' ? { stale: true } : { items: [{ code: 'O2', owner: 'ops' }], counts: { ops: 3 }, more: { ops: { left: 1, before: 'c2' } } });
    await tick();
    vm.runInContext("document.hidden = false; renderActivityFromState({ waiting: [], recent: [{ code: 'P1', owner: 'product', title: 'UNRELATED' }] })", ctx);
    await tick();
    assert.equal(fetched.length, 3);
    assert.deepEqual([fetched[2].owner, fetched[2].q, fetched[2].window], ['', 'needle', 'all']);
    assert.equal(vm.runInContext('histState().window', ctx), 'week');
    assert.doesNotMatch(els.get('recentList').innerHTML, /UNRELATED/);
    finish({ items: [{ code: 'O3', owner: 'ops' }], counts: { ops: 1 }, more: {} });
    await tick();
  });
}

test('D454 R3 PWA: full-screen Detail pauses paging and Back resumes it', async () => {
  const { ctx, fetched } = loadPwa();
  let finish;
  ctx.fetchHistoryLedger = q => { fetched.push(q); return new Promise(resolve => { finish = resolve; }); };
  vm.runInContext('fetchRecentPage()', ctx);
  vm.runInContext("document.getElementById('detailPage').classList.contains = () => true", ctx);
  finish({ items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 2 }, more: { ops: { left: 1, before: 'c1' } } });
  await tick();
  assert.equal(fetched.length, 1);
  vm.runInContext(read('static/js/detail.js'), ctx);
  vm.runInContext("viewEpoch = 0; userChangedView = false; _syncBodyOverflow = () => {}; _hideDetailPage = () => { document.getElementById('detailPage').classList.contains = () => false; }; closeDetail()", ctx);
  await tick();
  assert.equal(fetched.length, 2);
  finish({ items: [{ code: 'O2', owner: 'ops' }], counts: { ops: 2 }, more: {} });
  await tick();
});

test('D454 R3 PWA: UTC device refreshes paged Today at server Los Angeles boundary', async t => {
  const { ctx, fetched } = loadPwa();
  let clock = Date.parse('2026-12-11T07:59:50Z');
  t.mock.method(Date, 'now', () => clock);
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    return { history_range_ends_at: '2026-12-11T08:00:00Z', items: [{ code: q.owner ? 'O2' : 'O1', owner: 'ops' }], counts: { ops: 2 }, more: q.owner ? {} : { ops: { left: 1, before: 'c1' } } };
  };
  await vm.runInContext('fetchRecentPage()', ctx);
  clock += 11000;
  vm.runInContext("renderActivityFromState({ waiting: [], history_range_ends_at: '2026-12-12T08:00:00Z' })", ctx);
  await tick();
  assert.equal(fetched.length, 4);
});


test('D454 R3 PWA: server state boundary survives device midnight and refreshes at server midnight', async t => {
  const { ctx, fetched } = loadPwa();
  let clock = Date.parse('2026-12-10T23:59:50Z');
  t.mock.method(Date, 'now', () => clock);
  vm.runInContext("renderActivityFromState({ history_range_ends_at: '2026-12-11T08:00:00Z' })", ctx);
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    return { items: [{ code: q.owner ? 'O2' : 'O1', owner: 'ops' }], counts: { ops: 2 }, more: q.owner ? {} : { ops: { left: 1, before: 'c1' } } };
  };
  await vm.runInContext('fetchRecentPage()', ctx);
  clock += 11000;
  vm.runInContext("renderActivityFromState({ history_range_ends_at: '2026-12-11T08:00:00Z' })", ctx);
  await tick();
  assert.equal(fetched.length, 2, 'UTC midnight is not the range boundary');
  clock = Date.parse('2026-12-11T08:00:01Z');
  vm.runInContext("renderActivityFromState({ history_range_ends_at: '2026-12-12T08:00:00Z' })", ctx);
  await tick();
  assert.equal(fetched.length, 4, 'the old server boundary cannot be silently replaced');
});

test('D454 R3 PWA: hidden stale restart keeps its one-restart budget across a second pause', async () => {
  const { ctx, fetched } = loadPwa();
  let finish;
  ctx.fetchHistoryLedger = q => { fetched.push(q); return new Promise(resolve => { finish = resolve; }); };
  vm.runInContext('fetchRecentPage()', ctx);
  const page = { items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 2 }, more: { ops: { left: 1, before: 'c1' } } };
  finish(page); await tick();
  vm.runInContext('document.hidden = true', ctx);
  finish({ stale: true }); await tick();
  vm.runInContext('document.hidden = false; renderActivityFromState({})', ctx);
  vm.runInContext('document.hidden = true', ctx);
  finish(page); await tick();
  vm.runInContext('document.hidden = false; renderActivityFromState({})', ctx);
  finish({ stale: true }); await tick();
  assert.equal(fetched.length, 4);
  assert.equal(vm.runInContext('histState().failed', ctx), true);
});


for (const mode of ['foreign counts', 'missing more', 'short final', 'wrong remaining', 'changed count']) {
  test(`D454 R4 PWA: rejects ${mode} before accepting rows or metadata`, async () => {
    const { ctx, els, fetched } = loadPwa();
    const first = { items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 3 }, more: { ops: { left: 2, before: 'c1' } } };
    const bad = { items: [{ code: 'O2', owner: 'ops' }], counts: { ops: 3 }, more: {} };
    if (mode === 'foreign counts') bad.counts = { product: 4 };
    if (mode === 'missing more') delete bad.more;
    if (mode === 'wrong remaining') bad.more = { ops: { left: 2, before: 'c2' } };
    if (mode === 'changed count') bad.counts.ops = 2;
    first.stats = { threads_today: 3 }; bad.stats = { threads_today: 99 };
    ctx.fetchHistoryLedger = async q => { fetched.push(q); return q.owner ? bad : first; };
    await vm.runInContext('fetchRecentPage()', ctx);
    assert.equal(fetched.length, 2);
    assert.deepEqual(vm.runInContext('histState().items.map(r => r.code)', ctx), ['O1']);
    assert.equal(vm.runInContext('histState().counts.ops', ctx), 3);
    assert.equal(vm.runInContext('histState().more.ops.before', ctx), 'c1');
    assert.match(els.get('recentList').innerHTML, /Retry/);
    assert.equal(els.get('youHistorySub').textContent, '3 threads · by workspace');
    assert.equal(vm.runInContext('recentStatsCache.threads_today', ctx), 3);
    ctx.fetchHistoryLedger = async () => ({ items: [{ code: 'O2', owner: 'ops' }, { code: 'O3', owner: 'ops' }], counts: { ops: 3 }, more: {} });
    await vm.runInContext("fetchRecentPage('ops')", ctx);
    assert.equal(vm.runInContext('histState().items.length', ctx), 3);
    assert.doesNotMatch(els.get('recentList').innerHTML, /Retry/);
  });
}

test('D454 R4 PWA: an independent reopen gets a fresh stale-restart budget', async () => {
  const { ctx, fetched } = loadPwa();
  let stale = true;
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    if (q.owner && stale) { stale = false; return { stale: true }; }
    return { items: [{ code: q.owner ? 'O2' : 'O1', owner: 'ops' }], counts: { ops: 2 }, more: q.owner ? {} : { ops: { left: 1, before: 'c1' } } };
  };
  await vm.runInContext('fetchRecentPage()', ctx);
  assert.equal(fetched.length, 4);
  stale = true;
  vm.runInContext("youSection = 'later'; setYouSection('history', { quiet: true })", ctx);
  await tick();
  assert.equal(fetched.length, 8);
  assert.equal(vm.runInContext('histState().items.length', ctx), 2);
  assert.equal(vm.runInContext('histState().failed', ctx), false);
});

for (const mode of ['early server rollover', 'boundary rollback']) {
  test(`D454 R4 PWA: ${mode}`, async t => {
    const { ctx, fetched } = loadPwa();
    let clock = Date.parse('2026-12-11T07:59:58Z');
    t.mock.method(Date, 'now', () => clock);
    let edge = '2026-12-11T08:00:00Z';
    ctx.fetchHistoryLedger = async q => {
      fetched.push(q);
      return { history_range_ends_at: edge, items: [{ code: q.owner ? 'O2' : 'O1', owner: 'ops' }], counts: { ops: 2 }, more: q.owner ? {} : { ops: { left: 1, before: 'c1' } } };
    };
    await vm.runInContext('fetchRecentPage()', ctx);
    clock += mode === 'early server rollover' ? 1000 : 3000;
    edge = mode === 'early server rollover' ? '2026-12-12T08:00:00Z' : undefined;
    ctx.STATE = { history_range_ends_at: edge };
    vm.runInContext('renderActivityFromState(STATE)', ctx); await tick();
    assert.equal(fetched.length, 4, 'the loaded ledger is refreshed once');
    clock += 2000;
    vm.runInContext('renderActivityFromState(STATE)', ctx); await tick();
    assert.equal(fetched.length, 4, 'fresh rows do not inherit the expired edge');
    if (mode === 'boundary rollback') {
      clock += 86400000;
      vm.runInContext('renderActivityFromState(STATE)', ctx); await tick();
      assert.equal(fetched.length, 6, 'the 24-hour fallback still refreshes paged rows');
    }
  });
}

test('D454 R5 PWA: independent reopen while Product keeps its collapsed cursor', async () => {
  const { ctx, fetched } = loadPwa({ stored: JSON.stringify(["product"]) });
  let stale = true;
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    if (q.owner && stale) { stale = false; return { stale: true }; }
    return { items: [{ code: q.owner ? 'O2' : 'O1', owner: 'ops' }], counts: q.owner ? { ops: 2 } : { ops: 2, product: 3 }, more: q.owner ? {} : { ops: { left: 1, before: 'c1' }, product: { left: 3, before: 'p1' } } };
  };
  await vm.runInContext('fetchRecentPage()', ctx);
  assert.equal(fetched.length, 4);
  assert.equal(vm.runInContext('histState().more.product.before', ctx), 'p1');
  stale = true;
  vm.runInContext("youSection = 'later'; setYouSection('history', { quiet: true })", ctx);
  await tick();
  assert.equal(fetched.length, 8);
  assert.equal(vm.runInContext('histState().items.length', ctx), 2);
  assert.equal(vm.runInContext('histState().failed', ctx), false);
  assert.equal(vm.runInContext('histState().more.product.before', ctx), 'p1');
  assert.equal(fetched.some(q => q.owner === 'product'), false);
});

for (const total of [100001, 100003, Number.MAX_SAFE_INTEGER]) {
  test(`D454 R5 PWA: exact ${total} threads accepts its next cursor page`, async () => {
    const { ctx, els, fetched } = loadPwa();
    ctx.fetchHistoryLedger = async q => {
      fetched.push(q);
      if (q.owner) vm.runInContext("localStorage.setItem(HIST_COLLAPSED_KEY, JSON.stringify(['ops']))", ctx);
      const shown = q.owner ? 2 : 1;
      return { items: [{ code: `O${shown}`, owner: 'ops' }], counts: { ops: total }, more: { ops: { left: total - shown, before: `c${shown}` } } };
    };
    await vm.runInContext('fetchRecentPage()', ctx);
    assert.equal(fetched.length, 2);
    assert.equal(vm.runInContext('histState().items.length', ctx), 2);
    assert.equal(vm.runInContext('histState().counts.ops', ctx), total);
    assert.equal(vm.runInContext('histState().more.ops.left', ctx), total - 2);
    assert.equal(vm.runInContext('histState().more.ops.before', ctx), 'c2');
    assert.equal(vm.runInContext('histState().errors.length', ctx), 0);
    assert.equal(els.get('youHistorySub').textContent, `${total} threads · by workspace`);
    assert.ok(els.get('recentList').innerHTML.includes(`Ops, ${total} threads`));
    assert.doesNotMatch(els.get('recentList').innerHTML, /Retry/);
  });
}

test('D454 R5 ledger counts accept only positive safe integers without the offset cap', () => {
  for (const invalid of [NaN, Infinity, -1, 0, 1.5, '100001', Number.MAX_SAFE_INTEGER + 1]) {
    const state = core.mergeHistoryPage({}, { items: [], counts: { ops: invalid }, more: { ops: { left: invalid, before: 'c1' } } });
    assert.deepEqual(own(state.counts), {});
    assert.deepEqual(own(state.more), {});
  }
  assert.equal(core.historyTabCount(null, { threads_today: 100001 }), 100001);
  const big = { ops: Number.MAX_SAFE_INTEGER, product: Number.MAX_SAFE_INTEGER };
  assert.equal(core.historyTabCount({ counts: big }, null), Number.MAX_SAFE_INTEGER, 'a cross-workspace sum is capped, never rounded');
  assert.equal(core.historyQuery({ offset: 100001 }).offset, 100000, 'legacy offset limit is unchanged');
});

test('D454 R5 PWA: explicit reopen preserves the spent budget of a paused drain', async () => {
  const { ctx, fetched } = loadPwa();
  let finish;
  ctx.fetchHistoryLedger = q => { fetched.push(q); return new Promise(resolve => { finish = resolve; }); };
  vm.runInContext('fetchRecentPage()', ctx);
  const page = { items: [{ code: 'O1', owner: 'ops' }], counts: { ops: 2 }, more: { ops: { left: 1, before: 'c1' } } };
  finish(page); await tick();
  vm.runInContext('document.hidden = true', ctx);
  finish({ stale: true }); await tick();
  vm.runInContext('document.hidden = false; refreshHistoryShown()', ctx);
  vm.runInContext('document.hidden = true', ctx);
  finish(page); await tick();
  vm.runInContext('document.hidden = false; refreshHistoryShown()', ctx);
  finish(page); await tick();
  finish({ stale: true }); await tick();
  assert.equal(fetched.length, 5);
  assert.equal(vm.runInContext('histState().failed', ctx), true);
});

test('D454 R5 PWA: hidden completion releases the old drain despite collapsed Product', async () => {
  const { ctx, fetched } = loadPwa({ stored: JSON.stringify(["product"]) });
  let stale = true;
  ctx.fetchHistoryLedger = async q => {
    fetched.push(q);
    if (q.owner && stale) { stale = false; return { stale: true }; }
    if (q.owner) vm.runInContext('document.hidden = true', ctx);
    return { items: [{ code: q.owner ? 'O2' : 'O1', owner: 'ops' }], counts: q.owner ? { ops: 2 } : { ops: 2, product: 3 }, more: q.owner ? {} : { ops: { left: 1, before: 'c1' }, product: { left: 3, before: 'p1' } } };
  };
  await vm.runInContext('fetchRecentPage()', ctx);
  assert.equal(fetched.length, 4);
  assert.equal(vm.runInContext('histState().more.product.before', ctx), 'p1');
  stale = true;
  vm.runInContext("document.hidden = false; youSection = 'later'; setYouSection('history', { quiet: true })", ctx);
  await tick();
  assert.equal(fetched.length, 8);
  assert.equal(vm.runInContext('histState().items.length', ctx), 2);
  assert.equal(vm.runInContext('histState().failed', ctx), false);
  assert.equal(vm.runInContext('histState().more.product.before', ctx), 'p1');
  assert.equal(fetched.some(q => q.owner === 'product'), false);
});

test("History keeps the original note visible and accessible beside the latest title, without echoes", () => {
  const { ctx } = loadPwa();
  const row = { ...ROWS[0], root_kind: "dump", root_note: "Ship <today>?", title: "Build complete", turns: 1 };
  const html = ctx._histRowHtml(row, NOW);
  assert.match(html, /hist-title">Build complete</);
  assert.match(html, /hist-out">You · Ship &#60;today&#62;\?</);
  assert.match(html, /aria-label="Build complete, You · Ship &#60;today&#62;\?, Chose B/);
  assert.doesNotMatch(ctx._histRowHtml({ ...row, title: row.root_note }, NOW), /You ·/);
  assert.doesNotMatch(ctx._histRowHtml({ ...row, outcome: { type: "note", text: row.root_note } }, NOW), /You ·/);
});
