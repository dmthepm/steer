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
  for (const f of ["focus_projects.js", "focus_sheet.js"]) vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js", f), "utf8"), ctx);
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

const line = key => new RegExp(`<div class="prail-line is-${key}[^"]*"><span class="prail-k">[A-Z]+<span class="prail-asof">([^<]*)<\/span><\/span><span class="prail-v">(.*?)<\/span><\/div>`);

test("fresh feed: labelled PRIORITY with age, TODAY merged and proven apart, NOW groups, NEXT overdue inline, BLOCKED", () => {
  const ctx = load(feedData(FRESH));
  const row = ctx.focusTeamRowHtml(team);
  const [, priAge, pri] = row.match(line("priority"));
  assert.equal(priAge, "2h ago");
  assert.equal(pri, "Ship the beta");
  assert.doesNotMatch(row, /focus-headline|>set 2h ago</, "the headline is the labelled PRIORITY line, its age under the label");
  assert.match(row, /<span class="prail-name">Beta<\/span><b class="prail-val">3 merged · 1 proven<\/b>/);
  assert.match(row, /<span class="prail-name">Docs<\/span><b class="prail-val">no data from collector<\/b>/,
    "a project the collector could not read says so, not zero and not a bare 'unknown'");
  assert.doesNotMatch(row, /Docs<\/span><b class="prail-val">0/);
  assert.match(row, /Beta <b>2<\/b>.*standing <b>1<\/b>.*untracked <b>1<\/b>/);
  // Overdue sits in the same no-wrap meta as its date and percent.
  assert.match(row, /<span class="prail-name">Billing &lt;b&gt;: Export<\/span><span class="prail-meta">Dec 8 · 88% <b class="prail-overdue">overdue<\/b><\/span>/);
  const [, blockedAge, blocked] = row.match(line("blocked"));
  assert.equal(blocked, "4 blocked, 2 with no data · 2 on you", "Billing sent no blocker list and Docs marked it unknown");
  assert.match(row, /<span class="prail-k">BLOCKED<span/);
  assert.doesNotMatch(row, /BLOCKED \/ ON YOU/);
  // One as-of style on every line.
  assert.deepEqual([...row.matchAll(/prail-asof">([^<]*)</g)].map(m => m[1]), ["2h ago", "12m ago", "just now", "12m ago", "12m ago"]);
  assert.equal(blockedAge, "12m ago");
  // Point 3: with a feed, the oldest owed card and Steer proof-closes are not the rail's NEXT and DONE.
  assert.doesNotMatch(row, /Oldest owed card|Proof close|pipe-rail/);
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
  test(`${state} feed reads stale, never zero`, () => {
    const p = { state, priority_set: true, unknown: [], rows: [{ id: "beta", name: "Beta" }], now: [] };
    if (state === "stale") Object.assign(p, { as_of: "2026-12-09T03:00:00Z", age_seconds: 5 * 3600 });
    const ctx = load(feedData(p));
    const row = ctx.focusTeamRowHtml(team);
    assert.equal(row.match(line("today"))[2], "stale");
    assert.equal(row.match(line("next"))[2], "stale");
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
  assert.equal(row.match(line("next"))[2], "no data from collector");
  assert.deepEqual(row.match(line("priority")).slice(1), ["", "not set"]);
});

// Security finding 2: missing or unknown evidence never renders as a fact (overdue, a date, or zero).
test("unknown NEXT beats a supplied milestone: no overdue, no date; it says no data", () => {
  const rows = [{ id: "a", name: "Alpha", unknown: ["next"], next: { name: "Launch", date: "2026-12-01", percent: 50, overdue: true }, blockers: [] }];
  const ctx = load(feedData({ ...FRESH, rows }));
  const row = ctx.focusTeamRowHtml(team);
  assert.doesNotMatch(row, /overdue|Dec 1|Launch|50%/);
  assert.match(row.match(line("next"))[2], /Alpha:<\/span><b class="prail-val">no data from collector/);
  assert.doesNotMatch(ctx.renderFocusSheetHtml("alpha"), /overdue|Dec 1/);
});

test("blockers: all unknown reads no data, never 0; a measured zero reads 0; a total without a list is not 'None'", () => {
  const unknownAll = [{ id: "a", name: "Alpha", unknown: ["blocked"] }, { id: "b", name: "Beta" }];
  let row = load(feedData({ ...FRESH, rows: unknownAll })).focusTeamRowHtml(team);
  assert.equal(row.match(line("blocked"))[2], "no data from collector · 2 on you");
  assert.doesNotMatch(row, /0\+\?|0 blocked/);
  const zero = [{ id: "a", name: "Alpha", blockers: [] }, { id: "b", name: "Beta", blockers_total: 0 }];
  let ctx = load(feedData({ ...FRESH, rows: zero }));
  assert.equal(ctx.focusTeamRowHtml(team).match(line("blocked"))[2], "0 blocked · 2 on you");
  assert.match(ctx.renderFocusSheetHtml("alpha"), /None blocked\./);
  const unlisted = [{ id: "a", name: "Alpha", blockers: [], blockers_total: 3 }];
  ctx = load(feedData({ ...FRESH, rows: unlisted }));
  assert.equal(ctx.focusTeamRowHtml(team).match(line("blocked"))[2], "3 blocked · 2 on you");
  const sheet = ctx.renderFocusSheetHtml("alpha");
  assert.match(sheet, /3 more not listed/);
  assert.doesNotMatch(sheet, /None blocked/);
});

test("missing date or percent is left out, never shown as 0% or overdue", () => {
  const rows = [{ id: "a", name: "Alpha", next: { name: "Ship" } }];
  const row = load(feedData({ ...FRESH, rows })).focusTeamRowHtml(team);
  assert.match(row, /<span class="prail-name">Alpha: Ship<\/span><span class="prail-meta"><\/span>/);
  assert.doesNotMatch(row, /0%|overdue/);
});

test("no feed: the row is today's Pipeline Rail", () => {
  const data = feedData(undefined);
  delete data.focus.alpha.projects;
  const row = load(data).focusTeamRowHtml(team);
  assert.match(row, /pipe-rail/);
  assert.match(row, /<b>1<\/b> DONE/);
  assert.doesNotMatch(row, /prail/);
});
