// Project rows on the Live > Teams card: the rail counts the feed, stale/unknown never read as zero, the sheet lists it.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import * as SteerCore from "../shared/steer_core.js";

const ROOT = path.resolve(import.meta.dirname, "..");

function load(data) {
  const ctx = {
    console, window: { SteerCore }, Math, Number, String, Array, Object, Set, Map, Boolean,
    esc: s => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;"),
    ownerName: id => id[0].toUpperCase() + id.slice(1),
    lastSystemData: data,
    teamForOwner: (owner) => (owner === team.owner ? team : null),
    state: { items: [] },
  };
  vm.createContext(ctx);
  for (const f of ["focus_projects.js", "focus_sheet.js"]) vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js", f), "utf8"), ctx);
  return ctx;
}

// One measured idle role, as fleetByTeam reports it: the feed's own counts are what these tests read.
const team = { owner: "alpha", teamName: "Alpha", isSystem: false, size: 1, quiet: [{ name: "alpha-docs", state: "idle" }] };

function feedData(projects, extra = {}) {
  return {
    steer_counts: { alpha: 2 },
    focus: { alpha: { headline: "Ship the beta", updated_at: "2026-12-09T08:00:00Z", set_age_seconds: 7200,
      running: [{ title: "A-1 · Lane" }], queued: [{ title: "Oldest owed card" }], shipped: [{ title: "Proof close" }],
      projects, ...extra } },
  };
}

const FRESH = {
  state: "fresh", priority_set: true, unknown: [], as_of: "2026-12-09T07:48:00Z", age_seconds: 720, source: "collector",
  rows: [
    { id: "beta", name: "Beta", link: "https://tracker.example.com/p/beta", today: { merged: 3, proven: 1 },
      next: { name: "Public beta", date: "2026-12-16", percent: 64 },
      blockers: [{ id: "A-9", title: "Sandbox keys", owner: "Finance", state: "Canceled", link: "javascript:alert(1)" }],
      blockers_total: 4 },
    { id: "bill", name: "Billing <b>", today: { merged: 0, proven: 2 }, next: { name: "Export", date: "2026-12-08", percent: 88, overdue: true } },
    { id: "docs", name: "Docs", unknown: ["today", "blocked"] },
  ],
  now: [{ group: "project", id: "beta", name: "Beta", count: 2, tickets: ["A-1", "A-2"] },
    { group: "standing", name: "standing", count: 1, tickets: [] },
    { group: "untracked", name: "untracked", count: 1, tickets: [] }],
};

const legend = row => [...row.matchAll(/<span class="pipe-lbl is-([a-z-]+)"[^>]*><b>([^<]*)<\/b> ([A-Z]+)<\/span>/g)].map(m => `${m[2]} ${m[3]}:${m[1]}`);
const keyLine = row => {
  const m = row.match(/<div class="focus-line([^"]*)"><span class="focus-line-k">([A-Z ]+)<\/span><span class="focus-line-t">([^<]*)<\/span>(?:<span class="focus-line-m">([^<]*)<\/span>)?<\/div>/);
  return m ? { tone: m[1].trim(), key: m[2], text: m[3], meta: m[4] || "" } : null;
};

test("fresh feed: the same four-line card: priority with age, rail counted from the feed, the overdue milestone first", () => {
  const ctx = load(feedData(FRESH));
  const row = ctx.focusTeamRowHtml(team);
  assert.match(row, /<span class="focus-set-age">set 2h ago<\/span><span class="focus-for-you">/);
  assert.match(row, /<div class="focus-headline">Ship the beta<\/div>/);
  // DONE is merged today over the projects that could say (Docs could not: a lower bound); NOW the live terminals;
  // NEXT the open milestones; BLOCKED the measured blockers (Billing sent no list, Docs marked it unknown).
  assert.deepEqual(legend(row), ["3+ DONE:done", "1 NOW:now", "2 NEXT:next", "4 BLOCKED:blocked"]);
  assert.match(row, /class="pipe-seg is-done" style="flex:3 1 0"/);
  assert.deepEqual(keyLine(row), { tone: "is-late", key: "OVERDUE", text: "Billing &lt;b&gt;: Export", meta: "Dec 8 · 88%" });
  // The detail lives behind the tap: no per-project text, and Steer proof-closes / owed cards are not the feed's rail.
  assert.doesNotMatch(row, /prail|merged|proven|Docs|Public beta|Oldest owed card|Proof close/);
  assert.match(row, /aria-label="Alpha: Ship the beta \(set 2h ago\)\. 3\+ done, 1 now, 2 next, 4 blocked\. overdue: Billing &lt;b&gt;: Export, Dec 8 · 88%\. 2 for you"/);
});

test("fresh feed with nothing overdue: line 4 is the earliest dated milestone", () => {
  const rows = [{ id: "a", name: "Alpha", next: { name: "Later", date: "2026-12-30", percent: 10 } },
    { id: "b", name: "Beta", next: { name: "Sooner", date: "2026-12-12", percent: 40 }, blockers: [] }];
  const row = load(feedData({ ...FRESH, rows })).focusTeamRowHtml(team);
  assert.deepEqual(keyLine(row), { tone: "", key: "NEXT", text: "Beta: Sooner", meta: "Dec 12 · 40%" });
  assert.deepEqual(legend(row), ["? DONE:unknown", "1 NOW:now", "2 NEXT:next"], "no merged counts sent: DONE is unknown, not zero");
});

test("fresh feed sheet: links only https, blocker state shown, truncated blockers counted, source named", () => {
  const ctx = load(feedData(FRESH));
  const html = ctx.renderFocusSheetHtml("alpha");
  assert.match(html, /PRIORITY · set 2h ago/);
  assert.match(html, /TODAY · as of 12m ago/);
  assert.match(html, /NOW · as of just now/);
  assert.match(html, /BLOCKED \/ ON YOU · as of 12m ago/);
  assert.match(html, /href="https:\/\/tracker\.example\.com\/p\/beta"/);
  assert.doesNotMatch(html, /javascript:/);
  assert.match(html, /A-9 · Canceled · Finance/);
  assert.match(html, /3 more not listed/);
  assert.match(html, /A-1, A-2/);
  assert.match(html, /Waiting on you<\/span><span class="fsh-proj-val">2/);
  assert.match(html, /Rows from collector/);
  assert.doesNotMatch(html, /RUNNING NOW|QUEUED NEXT|SHIPPED TODAY/);
});

for (const state of ["stale", "unreadable"]) {
  test(`${state} feed: DONE and NEXT dashed "?", NOW stays live, line 4 reads STALE, never zero`, () => {
    const p = { state, priority_set: true, unknown: [], rows: [{ id: "beta", name: "Beta" }], now: [] };
    if (state === "stale") Object.assign(p, { as_of: "2026-12-09T03:00:00Z", age_seconds: 5 * 3600 });
    const ctx = load(feedData(p));
    const row = ctx.focusTeamRowHtml(team);
    assert.deepEqual(legend(row), ["? DONE:unknown", "1 NOW:now", "? NEXT:unknown"]);
    assert.match(row, /class="pipe-seg is-unknown" style="flex:1 1 0"/);
    assert.deepEqual(keyLine(row), { tone: "is-stale", key: "STALE", text: state === "stale" ? "project rows 5h old" : "project rows unreadable", meta: "" });
    assert.doesNotMatch(row, /0 merged|0 proven|BLOCKED|is-alert/);
    assert.match(ctx.renderFocusSheetHtml("alpha"), /Counts are hidden, not zero/);
  });
}

test("a feed-wide unknown section reads ?; priority not set reads 'No priority set', with no age", () => {
  const ctx = load(feedData({ ...FRESH, unknown: ["next"], priority_set: false }));
  const row = ctx.focusTeamRowHtml(team);
  assert.ok(legend(row).includes("? NEXT:unknown"));
  assert.doesNotMatch(row, /OVERDUE|Export/, "a milestone in an unknown section is never overdue on the card");
  assert.match(row, /<div class="focus-headline is-unset">No priority set<\/div>/);
  assert.doesNotMatch(row, /focus-set-age|Ship the beta/);
  assert.doesNotMatch(ctx.renderFocusSheetHtml("alpha"), /<h2[^>]*>Alpha · /);
});

// Security finding 2: missing or unknown evidence never renders as a fact (overdue, a date, or zero).
test("unknown NEXT beats a supplied milestone: no overdue, no date; the rail says ?", () => {
  const rows = [{ id: "a", name: "Alpha", unknown: ["next"], next: { name: "Launch", date: "2026-12-01", percent: 50, overdue: true }, blockers: [] }];
  const ctx = load(feedData({ ...FRESH, rows }));
  const row = ctx.focusTeamRowHtml(team);
  assert.doesNotMatch(row, /overdue|OVERDUE|Dec 1|Launch|50%/);
  assert.ok(legend(row).includes("? NEXT:unknown"));
  assert.doesNotMatch(ctx.renderFocusSheetHtml("alpha"), /overdue|Dec 1/);
});

test("blockers: unknown or a measured zero draw no BLOCKED count; a total without a list is counted, not 'None'", () => {
  const unknownAll = [{ id: "a", name: "Alpha", unknown: ["blocked"] }, { id: "b", name: "Beta" }];
  let row = load(feedData({ ...FRESH, rows: unknownAll })).focusTeamRowHtml(team);
  assert.doesNotMatch(row, /BLOCKED/);
  const zero = [{ id: "a", name: "Alpha", blockers: [] }, { id: "b", name: "Beta", blockers_total: 0 }];
  let ctx = load(feedData({ ...FRESH, rows: zero }));
  assert.doesNotMatch(ctx.focusTeamRowHtml(team), /BLOCKED/);
  assert.match(ctx.renderFocusSheetHtml("alpha"), /None blocked\./);
  const unlisted = [{ id: "a", name: "Alpha", blockers: [], blockers_total: 3 }];
  ctx = load(feedData({ ...FRESH, rows: unlisted }));
  assert.ok(legend(ctx.focusTeamRowHtml(team)).includes("3 BLOCKED:blocked"));
  const sheet = ctx.renderFocusSheetHtml("alpha");
  assert.match(sheet, /3 more not listed/);
  assert.doesNotMatch(sheet, /None blocked/);
});

test("missing date or percent is left out, never shown as 0% or overdue", () => {
  const rows = [{ id: "a", name: "Alpha", next: { name: "Ship" } }];
  const row = load(feedData({ ...FRESH, rows })).focusTeamRowHtml(team);
  assert.deepEqual(keyLine(row), { tone: "", key: "NEXT", text: "Alpha: Ship", meta: "" });
  assert.doesNotMatch(row, /0%|overdue/);
});

test("no feed: the same card, the rail from proof closes, live terminals and the owed list; line 4 the oldest owed", () => {
  const data = feedData(undefined);
  delete data.focus.alpha.projects;
  data.focus.alpha.queued[0].code = "A7";
  const row = load(data).focusTeamRowHtml(team);
  assert.deepEqual(legend(row), ["1 DONE:done", "1 NOW:now", "1 NEXT:next"]);
  assert.deepEqual(keyLine(row), { tone: "", key: "NEXT", text: "Oldest owed card", meta: "A7" });
  assert.doesNotMatch(row, /prail/);
});

// Security HOLD on 22315804, case 1: ALL CLEAR is only a measured clear. Known blockers and incomplete counts keep
// the rail, the line and the accessible name honest even with nothing running.
test("two measured blockers with no merges, milestone or terminal never read ALL CLEAR", () => {
  const data = feedData({ ...FRESH, now: [], rows: [{ id: "a", name: "Alpha", today: { merged: 0, proven: 0 },
    blockers: [{ id: "A-1", title: "Keys" }, { id: "A-2", title: "Legal" }] }] });
  data.focus.alpha.running = [];
  const row = load(data).focusTeamRowHtml(team);
  assert.deepEqual(legend(row), ["0 DONE:empty", "0 NOW:empty", "0 NEXT:empty", "2 BLOCKED:blocked"]);
  assert.deepEqual(keyLine(row), { tone: "is-blocked", key: "BLOCKED", text: "Alpha: Keys", meta: "A-1" });
  assert.match(row, /aria-label="[^"]*0 done, 0 now, 0 next, 2 blocked\. blocked: Alpha: Keys, A-1/);
  assert.doesNotMatch(row, /ALL CLEAR|all clear|data-focus-state="clear"/);
});

test("zero merges in one project and TODAY unknown in another is unknown, never ALL CLEAR", () => {
  const data = feedData({ ...FRESH, now: [], rows: [{ id: "a", name: "Alpha", today: { merged: 0, proven: 0 }, blockers: [] },
    { id: "b", name: "Beta", unknown: ["today"], blockers: [] }] });
  data.focus.alpha.running = [];
  const row = load(data).focusTeamRowHtml(team);
  assert.deepEqual(legend(row), ["? DONE:unknown", "0 NOW:empty", "0 NEXT:empty"]);
  assert.deepEqual(keyLine(row), { tone: "is-stale", key: "NO DATA", text: "some projects sent no counts", meta: "" });
  assert.doesNotMatch(row, /ALL CLEAR|all clear|data-focus-state="clear"/);
  // Every project measured, nothing next or blocked: that is the one clear.
  const clear = feedData({ ...FRESH, now: [], rows: [{ id: "a", name: "Alpha", today: { merged: 0, proven: 0 }, blockers: [] }] });
  clear.focus.alpha.running = [];
  assert.match(load(clear).focusTeamRowHtml(team), /data-focus-state="clear"[\s\S]*focus-line-k">ALL CLEAR</);
});

// Security HOLD r2 case 2a: a measured blocker total with no list is still line 4, by its count.
test("only blockers_total: the rail and line 4 both say 2 BLOCKED, never ALL CLEAR", () => {
  const data = feedData({ ...FRESH, now: [], rows: [{ id: "a", name: "Alpha", today: { merged: 0, proven: 0 }, blockers_total: 2 }] });
  data.focus.alpha.running = [];
  const ctx = load(data);
  const row = ctx.focusTeamRowHtml(team);
  assert.ok(legend(row).includes("2 BLOCKED:blocked"));
  assert.deepEqual(keyLine(row), { tone: "is-blocked", key: "BLOCKED", text: "2 project blockers, not listed", meta: "" });
  assert.doesNotMatch(row, /ALL CLEAR|data-focus-state="clear"/);
  assert.match(ctx.renderFocusSheetHtml("alpha"), /<div class="fsh-meta">Nothing running · Blocked: 2 project blockers, not listed · /);
});
