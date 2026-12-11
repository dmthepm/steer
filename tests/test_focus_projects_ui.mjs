// Project rows on the Live > Teams rail: sections with as-of, stale/unknown never read as zero, no feed unchanged.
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
    state: { items: [] },
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/focus_sheet.js"), "utf8"), ctx);
  return ctx;
}

const team = { owner: "alpha", teamName: "Alpha", isSystem: false };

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

test("fresh feed: PRIORITY with age, TODAY merged and proven apart, NOW groups, NEXT overdue, BLOCKED / ON YOU", () => {
  const ctx = load(feedData(FRESH));
  const row = ctx.focusTeamRowHtml(team);
  assert.match(row, /Ship the beta/);
  assert.match(row, /set 2h ago/);
  assert.match(row, /TODAY<span class="prail-asof">[^<]*<\/span><\/span><span class="prail-v"><span class="prail-item">Beta <b>3 merged · 1 proven<\/b>/);
  assert.match(row, /Docs <b>unknown<\/b>/, "a project the collector could not read is unknown, not zero");
  assert.doesNotMatch(row, /Docs <b>0/);
  assert.match(row, /Beta <b>2<\/b>.*standing <b>1<\/b>.*untracked <b>1<\/b>/);
  assert.match(row, /Export · Dec 8 · 88%<\/b> <b class="prail-overdue">overdue<\/b>/);
  assert.match(row, /4\+\? blocked · 2 on you/);
  assert.equal((row.match(/prail-asof">12m ago</g) || []).length, 3);
  assert.match(row, /prail-asof">live</);
  assert.match(row, /Billing &lt;b&gt;/);
  // Point 3: with a feed, the oldest owed card and Steer proof-closes are not the rail's NEXT and DONE.
  assert.doesNotMatch(row, /Oldest owed card|Proof close|pipe-rail/);
});

test("fresh feed sheet: links only https, blocker state shown, truncated blockers counted, source named", () => {
  const ctx = load(feedData(FRESH));
  const html = ctx.renderFocusSheetHtml("alpha");
  assert.match(html, /PRIORITY · set 2h ago/);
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
  test(`${state} feed reads stale, never zero`, () => {
    const p = { state, priority_set: true, unknown: [], rows: [{ id: "beta", name: "Beta" }], now: [] };
    if (state === "stale") Object.assign(p, { as_of: "2026-12-09T03:00:00Z", age_seconds: 5 * 3600 });
    const ctx = load(feedData(p));
    const row = ctx.focusTeamRowHtml(team);
    assert.match(row, /TODAY<span class="prail-asof">[^<]*<\/span><\/span><span class="prail-v">stale</);
    assert.match(row, /NEXT<span class="prail-asof">[^<]*<\/span><\/span><span class="prail-v">stale</);
    assert.match(row, /stale · 2 on you/);
    assert.doesNotMatch(row, /0 merged|0 proven|0 blocked/);
    assert.match(row, state === "stale" ? /prail-asof">5h ago</ : /prail-asof">unknown</);
    const sheet = ctx.renderFocusSheetHtml("alpha");
    assert.match(sheet, /Counts are hidden, not zero/);
  });
}

test("a feed-wide unknown section reads unknown; priority not set reads so", () => {
  const ctx = load(feedData({ ...FRESH, unknown: ["next"], priority_set: false }));
  const row = ctx.focusTeamRowHtml(team);
  assert.match(row, /NEXT<span class="prail-asof">[^<]*<\/span><\/span><span class="prail-v">unknown</);
  assert.match(row, /Priority not set/);
});

test("no feed: the row is today's Pipeline Rail", () => {
  const data = feedData(undefined);
  delete data.focus.alpha.projects;
  const row = load(data).focusTeamRowHtml(team);
  assert.match(row, /pipe-rail/);
  assert.match(row, /<b>1<\/b> DONE/);
  assert.doesNotMatch(row, /prail/);
});
