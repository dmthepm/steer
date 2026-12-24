// System › Live › Teams on the phone (static/js/teams.js): one hairline list drawn from the shared core's
// fleetByTeam, the same model Herdr renders. Five status words, a dash for silence, the operator's own priority
// with its 7 / 14 day rule and inline editor, the cards a team waits on you for, and no retired surface.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

// Fleet, both tabs: Agents (alert line, one card per workspace) then Machine (band, Needs you, infra, Playbooks).
const fleetHtml = (ctx, data) => ctx.agentsSegmentHtml(data) + ctx.renderMachineSegment(data);

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");

const NOW_MS = Date.parse("2026-12-14T18:00:00Z");
const NOW = NOW_MS / 1000;
const DAY = 86400;
const WORKSPACES = [
  { id: "ops", label: "Ops", kind: "system" },
  { id: "north", label: "North" },
  { id: "relay", label: "Relay" },
  { id: "ledger", label: "Ledger" },
  { id: "atlas", label: "Atlas" },
  { id: "garden", label: "Garden" },
];
const role = (owner, name, state, extra = {}) => ({ owner, name, display_label: name, role_kind: "standing", state, ...extra });
const team = (owner, status, active, roster, extra = {}) => ({ owner, status, fleet_status: status, active_count: active, roster_count: roster, seen_ts: NOW, ...extra });
const priority = (text, days, extraSec = 0) => ({ text, set_at: "2026-12-01T00:00:00Z", age_seconds: days * DAY + extraSec });

// One row per status word, in an order that is NOT the list order.
const FIVE = [
  team("garden", "quiet", 0, 1),
  team("ops", "working", 1, 2),
  team("atlas", "working", 2, 5),
  team("ledger", "stalled", 1, 4),
  team("relay", "down", 0, 2),
  team("north", "waiting_on_you", 1, 3, { waiting_count: 1, waiting_cards: [{ code: "NS4", kind: "decision", subject: "Approve the pricing page copy" }] }),
];
const WORDS = { waiting_on_you: "waiting on you", down: "down", stalled: "stalled", working: "working", quiet: "quiet" };
const TONES = { waiting_on_you: "waiting", down: "down", stalled: "stalled", working: "working", quiet: "quiet" };

// The real PWA scripts in a VM with the real shared core. `Date.now` is pinned inside the VM, so the page and the
// model below read one clock. The fake document keeps what renderSystemPage paints and the listeners teams.js adds.
function loadPwa({ workspaces = WORKSPACES } = {}) {
  const handlers = {};
  const scroll = { dataset: {}, innerHTML: "", scrollTop: 0, hidden: false };
  const els = { sysPage: { dataset: {}, classList: { contains: () => true } }, sysScroll: scroll, sysSegBar: { innerHTML: "" } };
  const labels = Object.fromEntries(workspaces.map((w) => [w.id, w.label]));
  const ctx = {
    console, CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    document: {
      getElementById: (id) => els[id] || null, querySelector: () => null, querySelectorAll: () => [],
      addEventListener: (type, fn) => { handlers[type] = fn; },
    },
    WORKSPACE_LIST: workspaces, pulseTeams: {}, CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/,
    ownerName: (o) => labels[o] || o,
    parkedActionItems: [], waitingItems: [],
    triggerHaptic() {},
  };
  vm.createContext(ctx);
  for (const f of ["owner_chip.js", "ui_helpers.js", "deck.js", "system.js", "teams.js"]) {
    vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  }
  vm.runInContext(`Date.now = () => ${NOW_MS}; systemSegment = "agents";`, ctx);
  return { ctx, handlers, scroll, run: (code) => vm.runInContext(code, ctx) };
}

const snapshot = (pulse, fleet = [], extra = {}) => ({ fleet, pulse, incident_watch: null, collected_at: new Date(NOW_MS - 20e3).toISOString(), ...extra });
const teamsHtml = (page, data) => page.ctx.agentsSegmentHtml(data);
const open = (page, ...keys) => { page.ctx.__keys = keys; page.run("for (const k of __keys) openSystemTiles.add(k)"); };
const rowsOf = (html) => [...html.matchAll(/id="sys-team-([a-z-]+)" data-team="[a-z-]+" data-status="([a-z_]+)"/g)].map((m) => `${m[1]}:${m[2]}`);
// One team's whole row, from its opening <div class="team-row …"> to the next row.
const rowOf = (html, own) => {
  const at = html.indexOf(`id="sys-team-${own}"`);
  return at < 0 ? "" : html.slice(html.lastIndexOf('<div class="team-row ', at)).split(/(?=<div class="team-row )/)[0];
};
const lineOf = (html, own) => (rowOf(html, own).match(/<span class="team-line">([^<]*)</) || [])[1];
const closedPri = (html, own) => {
  const m = rowOf(html, own).match(/<span class="team-pri( is-dim)?"><span class="team-pri-t">([^<]*)<\/span>(?:<span class="team-pri-age">([^<]*)<\/span>)?<\/span>/);
  return m ? { dim: Boolean(m[1]), text: m[2], age: m[3] || "" } : null;
};
const RETIRED = /RUNNING NOW|Running now|QUEUED NEXT|SHIPPED TODAY|\bNOW\b|\bWAITING\b|\bSTALE\b|ALL CLEAR|All clear|\bowed\b|\bOWED\b|standby|Standby|for you|BLOCKED|ON YOU|pipe-rail|focus-line|\d+%/;

test("five words: every status renders its shape AND its literal words, worst first then by name; System is not pinned", () => {
  const page = loadPwa();
  const html = teamsHtml(page, snapshot(FIVE));
  assert.deepEqual(rowsOf(html), ["north:waiting_on_you", "relay:down", "ledger:stalled", "atlas:working", "ops:working", "garden:quiet"],
    "status rank, then name: the System team (ops) sits among the working teams, after Atlas");
  assert.deepEqual(core.TEAM_STATUSES.map((s) => [s.key, s.label, s.rank]), Object.entries(WORDS).map(([k, w], i) => [k, w, i]), "exactly five, in this order");
  for (const row of FIVE) {
    const r = rowOf(html, row.owner);
    assert.match(r, new RegExp(`<span class="team-status-mark is-${TONES[row.status]}" aria-hidden="true"></span>`), `${row.owner}: mark`);
    assert.equal(lineOf(html, row.owner), `${row.active_count} of ${row.roster_count} agent${row.roster_count === 1 ? "" : "s"} · ${WORDS[row.status]}`, `${row.owner}: line`);
    assert.match(r, new RegExp(`class="team-row is-${TONES[row.status]}(?: is-system)?" id="sys-team-${row.owner}"`));
    assert.match(r, new RegExp(`aria-label="[^"]*· ${WORDS[row.status]}`), `${row.owner}: the spoken label carries the words, not the hidden mark`);
  }
  assert.equal((html.match(/class="team-status-mark /g) || []).length, 6, "one mark per row");
  // The System team keeps its `>_` chip and its class, and follows the sort like every other team.
  assert.match(rowOf(html, "ops"), /class="team-row is-working is-system" id="sys-team-ops"/);
  assert.match(rowOf(html, "ops"), /<span class="team-name owner-chip is-system"><svg class="team-mark"[\s\S]*?<\/svg>Ops<\/span>/);
  assert.equal((html.match(/owner-chip is-system/g) || []).length, 1);
  assert.match(rowOf(html, "atlas"), /<span class="team-name">Atlas<\/span>/);
});

test("D619 quiet durations and decay stay on the existing team and role lines", () => {
  const page = loadPwa();
  const idle = (owner, name, age) => role(owner, name, "idle", { state_since_ts: NOW - age });
  const data = snapshot([], [
    role("garden", "unknown", "idle"), idle("garden", "cold", 2 * DAY),
    idle("garden", "today", 6 * 3600), idle("garden", "fresh", 120),
    idle("atlas", "docs", 6 * 3600), idle("ops", "review", 2 * DAY), role("relay", "notes", "idle"),
  ]);
  const closed = teamsHtml(page, data);
  for (const [owner, tier, line] of [
    ["garden", "fresh", "0 of 4 agents · quiet · 2m"], ["atlas", "today", "0 of 1 agent · quiet · 6h"],
    ["ops", "cold", "0 of 1 agent · quiet · 2d"], ["relay", "", "0 of 1 agent · quiet"],
  ]) {
    const row = rowOf(closed, owner);
    assert.equal(lineOf(closed, owner), line);
    assert.ok(row.includes(`aria-label="${page.ctx.ownerName(owner)}: ${line}"`));
    assert.equal(row.match(/is-idle-(\w+)/)?.[1] || "", tier);
    assert.doesNotMatch(row, /team-body|team-role/);
  }
  open(page, "team:garden", "quiet:garden");
  const row = rowOf(teamsHtml(page, data), "garden");
  assert.match(row, /class="team-row is-quiet is-open"/);
  const roles = [...row.matchAll(/class="team-role is-quiet(?: is-idle-(\w+))?" data-agent-name="(\w+)"[^>]*>(.*?)<\/div>/g)];
  assert.deepEqual(roles.map(([, tier, name, body]) => [name, tier, body.match(/team-role-meta is-age">([^<]+)/)?.[1]]), [
    ["fresh", "fresh", "2m"], ["today", "today", "6h"], ["cold", "cold", "2d"], ["unknown", undefined, undefined],
  ]);
  assert.doesNotMatch(roles.at(-1)[3], /team-role-meta|—|0m/);
});

test("Teams · N active counts teams with a working agent, whatever their status word", () => {
  const page = loadPwa();
  // north waits on you with 1 working, ledger is stalled with 1 working, atlas and ops work: four teams.
  const html = teamsHtml(page, snapshot(FIVE));
  const model = core.fleetByTeam([], FIVE, { workspaces: WORKSPACES, nowSec: NOW });
  assert.equal(model.activeCount, 4);
  assert.match(html, new RegExp(`<span>Teams · ${model.activeCount} active</span>`));
  assert.match(teamsHtml(page, snapshot([team("garden", "quiet", 0, 1)])), /<span>Teams<\/span>/, "nobody working: no count");
});

test("silence is a dash: an unobserved team, a stale snapshot and a failed poll never read quiet or down", () => {
  const page = loadPwa();
  const pulse = [
    team("north", "working", 1, 3),
    { owner: "relay", status: null, fleet_status: null, active_count: 0, roster_count: 2, seen_ts: NOW - 240 },
    { owner: "ledger", status: null, fleet_status: null, active_count: 0, roster_count: 2, seen_ts: null },
  ];
  let html = teamsHtml(page, snapshot(pulse));
  assert.equal(lineOf(html, "relay"), "— · last seen 4m ago");
  assert.equal(lineOf(html, "ledger"), "—", "never seen: the dash alone");
  assert.match(rowOf(html, "relay"), /class="team-row is-unknown" id="sys-team-relay" data-team="relay" data-status="unknown"/);
  assert.match(rowOf(html, "relay"), /<span class="team-status-mark is-unknown" aria-hidden="true"><\/span>/);
  assert.equal(lineOf(html, "north"), "1 of 3 agents · working", "an observed team beside it keeps its word");
  assert.deepEqual(rowsOf(html).slice(0, 1), ["north:working"], "unknown sorts after every known state");
  // Configured, never reported: a dash too (garden, atlas, ops have no row here).
  assert.equal(lineOf(html, "garden"), "—");

  // The whole snapshot is 5 minutes old: every row is a dash with that age, and the header drops its count.
  const five = FIVE.map((r) => ({ ...r }));
  const stale = snapshot(five, [], { collected_at: new Date(NOW_MS - 300e3).toISOString() });
  open(page, "team:north");
  html = teamsHtml(page, stale);
  assert.deepEqual(rowsOf(html).map((r) => r.split(":")[1]), Array(6).fill("unknown"));
  for (const r of five) assert.equal(lineOf(html, r.owner), "— · last seen 5m ago", r.owner);
  assert.match(html, /<span>Teams<\/span>/);
  assert.doesNotMatch(html, /Teams · \d/);
  assert.doesNotMatch(html.replace(/aria-label="[^"]*"/g, ""), />[^<]*\b(quiet|down|working|stalled|waiting on you)\b[^<]*</, "no status word on a stale row");
  assert.doesNotMatch(rowOf(html, "north"), /team-card/, "a stale row offers no card it cannot vouch for");

  // A failed poll right after a fresh answer blanks the rows the same way.
  page.run("systemFetchFailed = true");
  html = teamsHtml(page, snapshot(five));
  assert.deepEqual(rowsOf(html).map((r) => r.split(":")[1]), Array(6).fill("unknown"));
  assert.equal(lineOf(html, "atlas"), "— · last seen just now");
  page.run("systemFetchFailed = false");
  assert.equal(lineOf(teamsHtml(page, snapshot(five)), "atlas"), "2 of 5 agents · working", "the next answer restores the words");
  // No timestamp at all: still a dash, with no invented age.
  html = teamsHtml(page, { fleet: [], pulse: five, incident_watch: null });
  assert.equal(lineOf(html, "atlas"), "—");
});

test("retired words and surfaces never render in Teams, closed or open, for any status", () => {
  const page = loadPwa();
  const fleet = [
    role("north", "north-orchestrator", "working", { role_kind: "orchestrator", app: "claude", state_since_ts: NOW - 360 }),
    role("north", "north-docs", "idle", { app: "codex" }),
    role("relay", "relay-orchestrator", "offline", { role_kind: "orchestrator" }),
    role("ledger", "ledger-books", "blocked", { app: "codex", state_since_ts: NOW - 4320 }),
    role("atlas", "atlas-maps", "working", { app: "antigravity" }),
    role("garden", "garden-notes", "done"),
  ];
  const pulse = FIVE.map((r) => ({ ...r, state: "moving", queue_ready: 3, open_cards: 2, blocking_code: "NS4", outcome_line: "Shipped the rail",
    priority: priority("Hold the line this week", 9) }));
  // Everything the old cards read: authored Focus sections, tracker feeds, milestone percentages, the steer count.
  const data = snapshot(pulse, fleet, {
    focus: Object.fromEntries(FIVE.map((r) => [r.owner, { headline: "AUTHORED HEADLINE", summary: "authored summary", stall_reason: "authored stall",
      running: [{ title: "authored running" }], queued: [{ title: "authored queued" }], shipped_today: [{ title: "authored shipped" }],
      projects: { blockers_total: 2, blockers: [{ title: "tracker blocker" }], milestones: [{ name: "tracker milestone", percent: 62 }] } }])),
    steer_counts: Object.fromEntries(FIVE.map((r) => [r.owner, 4])),
  });
  const closed = teamsHtml(page, data);
  open(page, ...FIVE.flatMap((r) => [`team:${r.owner}`, `quiet:${r.owner}`]));
  const opened = teamsHtml(page, data);
  for (const [name, html] of [["closed", closed], ["open", opened]]) {
    assert.doesNotMatch(html, RETIRED, name);
    assert.doesNotMatch(html, /authored|AUTHORED|tracker|Shipped the rail|\b3 ready\b|Catch me up|btn-catchup|fsh-|state-pill|idle \/ ready/, `${name}: no focus, feed, ledger or catch-up`);
    for (const word of ["Moving", "Spinning", "Caught up", "Clear", "Waiting", "Stalled", "Down"]) assert.ok(!html.includes(`>${word}<`), `${name}: ${word}`);
  }
  assert.equal((opened.match(/class="team-body"/g) || []).length, 6);
  // What a role may read: one of the five words, or a dash.
  const states = [...opened.matchAll(/class="team-role-state">([^<]*)</g)].map((m) => m[1]);
  assert.ok(states.length >= 6);
  for (const st of states) assert.ok(["down", "stalled", "working", "quiet", "—"].includes(st), st);
});

test("'N for you' is gone: working agents are never counted as cards waiting on you", () => {
  const page = loadPwa();
  // The old fallback: no steer count for the team, so its two working agents were shown as "2 for you".
  const pulse = [team("atlas", "working", 2, 4, { waiting_count: 0, waiting_cards: [] }), team("north", "working", 2, 3)];
  const data = snapshot(pulse, [role("atlas", "atlas-maps", "working"), role("atlas", "atlas-tiles", "working")], { steer_counts: {} });
  open(page, "team:atlas", "team:north");
  const html = teamsHtml(page, data);
  assert.doesNotMatch(html, /for you|team-card|team-more|waiting on you/i);
  assert.equal(lineOf(html, "atlas"), "2 of 4 agents · working");
  const model = core.fleetByTeam(data.fleet, pulse, { workspaces: WORKSPACES, nowSec: NOW });
  for (const own of ["atlas", "north"]) {
    const t = model.teams.find((x) => x.owner === own);
    assert.deepEqual([t.cards, t.moreCards, t.status.key], [[], 0, "working"], own);
  }
  assert.equal(core.waitingPill(pulse[0]), null);
  assert.deepEqual(core.teamWaitingCards({ owner: "atlas", status: "working", active_count: 2 }), { cards: [], total: 0 });
});

test("closed row: a 58px-class face that is the whole disclosure, the priority on one line with its age at the right", () => {
  const page = loadPwa();
  const at = (days, extraSec = 0) => teamsHtml(page, snapshot([team("north", "working", 1, 3, { priority: priority("Get artists through first payout", days, extraSec) })]));
  let html = at(2);
  const face = rowOf(html, "north");
  assert.match(face, /<button class="team-face" type="button" data-tile-key="team:north" aria-expanded="false" aria-label="North: 1 of 3 agents · working\. Priority: Get artists through first payout, set 2d ago" onclick="toggleSystemTile\(this\)">/);
  assert.doesNotMatch(face, /aria-controls|team-body|Edit priority|team-pri-full/, "closed: no body");
  assert.match(face, /<span class="team-line">1 of 3 agents · working<\/span><span class="team-pri"><span class="team-pri-t">Get artists through first payout<\/span><span class="team-pri-age">2d<\/span><\/span><\/button>/);
  assert.deepEqual(closedPri(html, "north"), { dim: false, text: "Get artists through first payout", age: "2d" });
  // The face's CSS floor and tap targets (components.css), so the contract is not only in markup.
  const css = read("static/css/components.css");
  assert.match(css, /\.team-face \{[^}]*min-height: 58px;/);
  assert.match(css, /\.team-card \{[^}]*min-height: 44px;/);
  assert.match(css, /\.team-link \{[^}]*min-height: 44px;/);
  assert.match(css, /\.team-pri-age \{[^}]*margin-left: auto;[^}]*tabular-nums/);

  // The 7 / 14 day rule. Nothing greys by the hour.
  assert.deepEqual(closedPri(at(0), "north"), { dim: false, text: "Get artists through first payout", age: "today" });
  assert.deepEqual(closedPri(at(0, 2 * 3600), "north"), { dim: false, text: "Get artists through first payout", age: "today" }, "2h old: full ink");
  assert.deepEqual(closedPri(at(0, 23 * 3600), "north").dim, false);
  assert.deepEqual(closedPri(at(6, DAY - 1), "north"), { dim: false, text: "Get artists through first payout", age: "6d" }, "day 6, to the last second");
  assert.deepEqual(closedPri(at(7), "north"), { dim: true, text: "Get artists through first payout", age: "7d" });
  assert.deepEqual(closedPri(at(13, DAY - 1), "north"), { dim: true, text: "Get artists through first payout", age: "13d" });
  html = at(14);
  assert.equal(closedPri(html, "north"), null, "day 14: off the closed row");
  assert.doesNotMatch(rowOf(html, "north"), /Get artists|team-pri/);
  assert.match(rowOf(html, "north"), /aria-label="North: 1 of 3 agents · working"/, "and out of the closed row's spoken label");
  assert.equal(lineOf(html, "north"), "1 of 3 agents · working", "age changes how the line is drawn, never the status");

  // Open, the same line is always readable; "Keep this week" appears from day 7.
  open(page, "team:north");
  const opened = (days) => rowOf(at(days), "north");
  assert.match(opened(14), /<div class="team-pri-full is-dim">Get artists through first payout <span class="team-pri-age">14d<\/span><\/div>/);
  assert.match(opened(14), /data-team-act="edit" data-owner="north">Edit priority<\/button><button class="team-link" type="button" data-team-act="renew" data-owner="north">Keep this week<\/button>/);
  assert.match(opened(30), /team-pri-full is-dim">Get artists through first payout <span class="team-pri-age">30d</);
  assert.match(opened(7), /Keep this week/);
  assert.match(opened(7), /<div class="team-pri-full is-dim">/);
  assert.doesNotMatch(opened(6), /Keep this week|is-dim/);
  assert.match(opened(6), /<div class="team-pri-full">Get artists through first payout <span class="team-pri-age">6d<\/span><\/div>/);
  assert.doesNotMatch(opened(6), /<span class="team-pri"/, "open: the line lives in the body, not twice");
  assert.deepEqual([core.PRIORITY_DIM_DAYS, core.PRIORITY_HIDE_DAYS, core.PRIORITY_MAX_CHARS], [7, 14, 80]);
});

test("parity: at days 6, 7 and 14 the phone row prints exactly the core model both clients read", () => {
  const fleet = [role("north", "north-orchestrator", "working", { role_kind: "orchestrator", app: "claude" }), role("north", "north-docs", "idle")];
  for (const days of [6, 7, 14]) {
    const page = loadPwa();
    const pulse = [
      team("north", "waiting_on_you", 1, 2, { waiting_count: 1, waiting_cards: [{ code: "NS4", kind: "action", subject: "Create the payout token" }],
        priority: priority("Get artists through first payout", days) }),
      team("ledger", "stalled", 0, 4, { priority: priority("Close the books", days, 3600) }),
      { owner: "relay", status: null, fleet_status: null, active_count: 0, roster_count: 2, seen_ts: NOW - 600, priority: priority("Bring the relay back", days) },
      team("ops", "quiet", 0, 1),
    ];
    const data = snapshot(pulse, fleet);
    const model = core.fleetByTeam(fleet, pulse, { workspaces: page.ctx.teamWorkspaces(), nowSec: NOW, staleAgeSec: null });
    const closed = teamsHtml(page, data);
    assert.deepEqual(rowsOf(closed), model.teams.map((t) => `${t.owner}:${t.status.key}`), `day ${days}: order and status`);
    assert.match(closed, new RegExp(`<span>Teams${model.activeCount ? ` · ${model.activeCount} active` : ""}</span>`));
    open(page, ...model.teams.map((t) => `team:${t.owner}`));
    const opened = teamsHtml(page, data);
    for (const t of model.teams) {
      const where = `day ${days} ${t.owner}`;
      assert.equal(lineOf(closed, t.owner), t.line, `${where}: line`);
      assert.ok(rowOf(closed, t.owner).includes(t.isSystem ? `</svg>${t.teamName}</span>` : `<span class="team-name">${t.teamName}</span>`), `${where}: name`);
      assert.match(rowOf(closed, t.owner), new RegExp(`team-status-mark is-${t.status.tone}"`), `${where}: mark`);
      const shown = closedPri(closed, t.owner);
      if (!t.priority || t.priority.hidden) assert.equal(shown, null, `${where}: no closed priority`);
      else assert.deepEqual(shown, { dim: t.priority.dim, text: t.priority.text, age: t.priority.ageText }, `${where}: closed priority`);
      const body = rowOf(opened, t.owner);
      if (t.priority) {
        assert.ok(body.includes(`<div class="team-pri-full${t.priority.dim ? " is-dim" : ""}">${t.priority.text} <span class="team-pri-age">${t.priority.ageText}</span></div>`), `${where}: open priority`);
        assert.equal(body.includes("Keep this week"), t.priority.renewable, `${where}: Keep this week`);
      } else {
        assert.match(body, /Add priority/, where);
      }
      assert.deepEqual([...body.matchAll(/class="team-card" type="button" data-code="([A-Z0-9]+)" data-owner="([a-z]+)"/g)].map((m) => [m[2], m[1]]),
        t.cards.map((c) => [c.owner, c.code]), `${where}: cards`);
      assert.deepEqual([...body.matchAll(/data-agent-name="([a-z-]+)"[\s\S]*?team-role-state">([^<]*)</g)].map((m) => `${m[1]}:${m[2]}`),
        t.active.map((r) => `${r.name}:${r.status.label}`), `${where}: roles on show`);
      assert.equal((body.match(/<span>(\d+) quiet<\/span>/) || [])[1], t.quiet.length ? String(t.quiet.length) : undefined, `${where}: quiet fold`);
    }
    const north = model.teams.find((t) => t.owner === "north").priority;
    assert.deepEqual([north.ageDays, north.dim, north.hidden, north.renewable], [days, days >= 7, days >= 14, days >= 7]);
  }
});

test("open row: Edit or Add priority, the waiting cards, the roles with model and status, then the N quiet fold", () => {
  const page = loadPwa();
  const cards = [
    { code: "NS4", kind: "decision", subject: "Approve the pricing page copy" },
    { code: "NS6", kind: "action", subject: "Create the payout token" },
    { code: "NS9", kind: "decision", subject: "Parked until Monday", snoozed: true },
  ];
  const fleet = [
    role("north", "north-orchestrator", "blocked", { role_kind: "orchestrator", app: "claude", display_label: "Orchestrator", state_since_ts: NOW - 4320 }),
    role("north", "north-review", "working", { app: "codex", model: "gpt-6-sol", effort: "xhigh", display_label: "Reviewer", ticket_meta: { ticket: "HS42", ticket_url: "https://tracker.example/HS42" } }),
    role("north", "north-draft", "working", { app: "antigravity", model: "gemini-4-neon-high", display_label: "Drafts", state_since_ts: NOW - 360 }),
    role("north", "north-docs", "idle", { app: "codex", display_label: "Docs" }),
    role("north", "north-lane", "offline", { role_kind: "task", display_label: "Old lane" }),
  ];
  const pulse = [
    team("north", "waiting_on_you", 2, 5, { waiting_count: 5, waiting_cards: cards, priority: priority("Get artists through first payout", 2) }),
    team("garden", "quiet", 0, 1),
  ];
  const data = snapshot(pulse, fleet);
  open(page, "team:north", "team:garden");
  let html = teamsHtml(page, data);
  const north = rowOf(html, "north");
  assert.match(north, /<button class="team-face" type="button" data-tile-key="team:north" aria-expanded="true" aria-controls="sys-team-body-north"/);
  assert.match(north, /class="team-row is-waiting is-open" id="sys-team-north"/);
  // Section order: priority, cards, roles, quiet.
  const order = ["team-sec team-pri-sec", "team-sec team-cards", "team-sec team-roles", "team-quiet-btn"].map((c) => north.indexOf(c));
  assert.ok(order.every((n, i) => n > 0 && (i === 0 || n > order[i - 1])), `section order ${order}`);
  assert.match(north, /data-team-act="edit" data-owner="north">Edit priority<\/button>/);
  assert.doesNotMatch(north, /Add priority|Keep this week/);
  assert.match(rowOf(html, "garden"), /<div class="team-pri-acts"><button class="team-link" type="button" data-team-act="edit" data-owner="garden">Add priority<\/button><\/div>/);
  assert.doesNotMatch(rowOf(html, "garden"), /Edit priority|team-pri-full|team-cards/);

  // Cards: a real button each, subject + code, the workspace and code in data-* only.
  const rows = [...north.matchAll(/<button class="team-card" type="button" data-code="([A-Z0-9]+)" data-owner="([a-z]+)" aria-label="([^"]*)" onclick="([^"]*)"><span class="team-card-t">([^<]*)<\/span><span class="team-card-m">([^<]*)<\/span><\/button>/g)]
    .map((m) => m.slice(1));
  assert.deepEqual(rows, [
    ["NS4", "north", "Approve the pricing page copy. Open decision card NS4", "openTeamTileCard(event, this.dataset.code, this.dataset.owner)", "Approve the pricing page copy", "NS4"],
    ["NS6", "north", "Create the payout token. Open action card NS6", "openTeamTileCard(event, this.dataset.code, this.dataset.owner)", "Create the payout token", "NS6"],
    ["NS9", "north", "Parked until Monday. Open decision card NS9", "openTeamTileCard(event, this.dataset.code, this.dataset.owner)", "Parked until Monday", "NS9 · snoozed"],
  ]);
  assert.match(north, /<div class="team-more">\+2 more on the deck<\/div>/, "5 waiting, 3 listed");
  // No dynamic text is ever interpolated into inline JS: every handler in Teams is one of two fixed strings.
  const handlers = new Set([...html.matchAll(/ on[a-z]+="([^"]*)"/g)].map((m) => m[1]));
  assert.deepEqual([...handlers].sort(), ["openTeamTileCard(event, this.dataset.code, this.dataset.owner)", "toggleSystemTile(this)"]);

  // Roles: stalled before working, each with its model mark (no reasoning level on an agent row), its status word, and its age or ticket.
  const shown = [...north.slice(north.indexOf("team-sec team-roles")).split("team-quiet-btn")[0]
    .matchAll(/<div class="team-role is-([a-z]+)" data-agent-name="([a-z-]+)" title="[a-z-]+"><span class="team-role-who"><span class="team-role-name">([^<]*)<\/span>(?:<span class="prov-mark-wrap"[^>]*><svg[^>]*>.*?<\/svg><span class="prov-word">([^<]*)<\/span>(?:<span class="prov-effort">([^<]*)<\/span>)?<\/span>)?<\/span><span class="team-role-state">([^<]*)<\/span>(?:<(a|span) class="team-role-meta"[^>]*>([^<]*)<)?/g)]
    .map((m) => m.slice(1));
  assert.deepEqual(shown, [
    ["stalled", "north-orchestrator", "Orchestrator", "Claude", undefined, "stalled", "span", "1h 12m"],
    ["working", "north-draft", "Drafts", "Neon 4", undefined, "working", "span", "6m"],
    ["working", "north-review", "Reviewer", "Sol 6", undefined, "working", "a", "HS42"],
  ]);
  assert.match(north, /<a class="team-role-meta" href="https:\/\/tracker\.example\/HS42" target="_blank" rel="noopener noreferrer">HS42<\/a>/);
  assert.deepEqual(["claude", "codex", "antigravity", "agy", "bash", ""].map((app) => core.roleRowModel({ app }).mark?.word), ["Claude", "Codex", "Antigravity", "Antigravity", "shell", undefined]);

  // N quiet: folded by default behind its own key; a finished task lane is quiet, not down.
  assert.match(north, /<button class="team-quiet-btn" type="button" data-tile-key="quiet:north" aria-expanded="false" onclick="toggleSystemTile\(this\)"><span>2 quiet<\/span>/);
  assert.doesNotMatch(north, /Docs|Old lane|team-roles is-quiet/);
  page.ctx.toggleSystemTile({ dataset: { tileKey: "quiet:north" } });
  html = teamsHtml(page, data);
  const quiet = rowOf(html, "north").split('<div class="team-roles is-quiet">')[1];
  assert.match(rowOf(html, "north"), /data-tile-key="quiet:north" aria-expanded="true"/);
  assert.deepEqual([...quiet.matchAll(/team-role is-quiet" data-agent-name="([a-z-]+)"[\s\S]*?team-role-state">([^<]*)</g)].map((m) => `${m[1]}:${m[2]}`),
    ["north-docs:quiet", "north-lane:quiet"]);
  page.ctx.toggleSystemTile({ dataset: { tileKey: "quiet:north" } });
  assert.doesNotMatch(teamsHtml(page, data), /team-roles is-quiet/);
  // The face toggles the row the same way.
  page.ctx.toggleSystemTile({ dataset: { tileKey: "team:north" } });
  assert.match(rowOf(teamsHtml(page, data), "north"), /aria-expanded="false"/);
  assert.doesNotMatch(rowOf(teamsHtml(page, data), "north"), /team-body/);
});

test("hostile text is escaped everywhere: team label, priority, card subject, role label, vendor and ticket", () => {
  const evil = `"><img src=x onerror=alert(1)>'`;
  const page = loadPwa({ workspaces: [{ id: "north", label: evil }, { id: "ops", label: evil, kind: "system" }] });
  const fleet = [
    role("north", "north-a", "working", { display_label: evil, app: evil, model: evil, ticket_meta: { ticket: evil, ticket_url: "javascript:alert(1)" } }),
    role("north", evil, "idle", { display_label: evil }),
    role("ops", "ops-a", "blocked", { display_label: evil }),
  ];
  const pulse = [
    team("north", "waiting_on_you", 1, 2, { team_label: evil, waiting_count: 2, priority: { text: evil, set_at: evil, age_seconds: 2 * DAY },
      waiting_cards: [{ code: "NS4", kind: evil, subject: evil }, { code: evil, kind: "action", subject: "never listed" }] }),
    team("ops", evil, 0, 1, { team_label: evil, priority: { text: evil, age_seconds: evil } }),
  ];
  const data = snapshot(pulse, fleet);
  const closed = teamsHtml(page, data);
  open(page, "team:north", "team:ops", "quiet:north", "quiet:ops");
  page.run(`lastSystemData = ${JSON.stringify(data)}; teamPriorityEdit = { owner: "north", editing: true, text: ${JSON.stringify(evil)}, saving: false, failed: { text: ${JSON.stringify(evil)} } }`);
  const editing = teamsHtml(page, data);
  page.run("teamPriorityEdit = null");
  const html = closed + teamsHtml(page, data) + editing;
  assert.doesNotMatch(html, /<img|onerror=alert\(1\)>|href="javascript:/);
  assert.doesNotMatch(html, /"><img/);
  assert.ok((html.match(/&quot;&gt;&lt;img src=x onerror=alert\(1\)&gt;&#39;/g) || []).length >= 12, "label, aria-label, priority, subject, role label and ticket, closed, open and while editing");
  assert.match(editing, /value="&quot;&gt;&lt;img src=x onerror=alert\(1\)&gt;&#39;"/, "the draft is an attribute value, never markup");
  assert.doesNotMatch(html, /never listed/, "a card whose code is not a card code is not listed");
  assert.match(html, /data-status="unknown"/, "a status outside the five is a dash, not a class name");
  assert.doesNotMatch(html, /team-row is-[^"]*[<>]/);
  // A hostile owner is no team at all, and names no DOM id or tile key.
  const odd = teamsHtml(page, snapshot([team(`x" onmouseover="alert(1)`, "working", 1, 1), team("__proto__", "working", 1, 1), team("north", "working", 1, 1)]));
  assert.deepEqual(rowsOf(odd).map((r) => r.split(":")[0]).sort(), ["north", "ops"]);
  assert.doesNotMatch(odd, /onmouseover|__proto__/);
});

test("editor: one inline field (80 chars) with Save and Cancel, and Clear only when a priority exists", () => {
  const page = loadPwa();
  const pulse = [team("north", "working", 1, 3, { priority: priority("Get artists through first payout", 2) }), team("garden", "quiet", 0, 1)];
  page.ctx.__data = snapshot(pulse);
  page.run("lastSystemData = __data");
  assert.equal(page.run("teamPriorityEdit"), null);
  page.ctx.editTeamPriority("north");
  assert.deepEqual(JSON.parse(JSON.stringify(page.run("teamPriorityEdit"))), { owner: "north", editing: true, text: "Get artists through first payout", saving: false, failed: null });
  assert.equal(page.run('openSystemTiles.has("team:north")'), true, "editing opens the row");
  let north = rowOf(page.scroll.innerHTML, "north");
  assert.match(north, /<form class="team-pri-form" data-team-form="north" novalidate><input class="team-pri-input" id="teamPriorityInput" type="text" maxlength="80" [^>]*aria-label="Priority for North" [^>]*value="Get artists through first payout" data-owner="north">/);
  assert.ok(north.includes('aria-describedby="teamPriorityHelp"'));
  assert.ok(north.includes('id="teamPriorityHelp" class="team-pri-help">Shared with the team on save, wakes and replies.</span>'));
  assert.equal((page.scroll.innerHTML.match(/id="teamPriorityInput"/g) || []).length, 1, "one field at a time");
  assert.deepEqual([...north.matchAll(/<button class="team-btn[^"]*" type="(submit|button)"(?: data-team-act="([a-z]+)" data-owner="north")?>([^<]*)</g)].map((m) => [m[1], m[2] || "", m[3]]),
    [["submit", "", "Save"], ["button", "cancel", "Cancel"], ["button", "clear", "Clear"]]);
  assert.doesNotMatch(north, /Edit priority|team-pri-full|Keep this week|<textarea/, "the field replaces the line; one line only");
  assert.match(north, /<button class="team-face"[^>]*aria-expanded="true"/);

  // A team with no priority: Add priority opens an empty field with no Clear.
  page.ctx.editTeamPriority("garden");
  assert.equal(page.run("teamPriorityEdit.owner"), "garden", "the editor moves; it never opens twice");
  const garden = rowOf(page.scroll.innerHTML, "garden");
  assert.match(garden, /id="teamPriorityInput"[^>]*value="" data-owner="garden"/);
  assert.match(garden, />Save<\/button><button class="team-btn" type="button" data-team-act="cancel" data-owner="garden">Cancel<\/button><\/div><\/form>/);
  assert.doesNotMatch(garden, /data-team-act="clear"/);
  assert.doesNotMatch(rowOf(page.scroll.innerHTML, "north"), /teamPriorityInput/);

  // Typing lands in the draft (delegated input listener), survives a poll's re-render, and Cancel drops it.
  page.handlers.input({ target: { id: "teamPriorityInput", value: "Plant the winter beds", dataset: { owner: "garden" } } });
  assert.equal(page.run("teamPriorityEdit.text"), "Plant the winter beds");
  page.handlers.input({ target: { id: "teamPriorityInput", value: "someone else's field", dataset: { owner: "north" } } });
  assert.equal(page.run("teamPriorityEdit.text"), "Plant the winter beds", "only the open editor's own field writes the draft");
  page.ctx.renderSystemPage(page.ctx.__data);
  assert.match(rowOf(page.scroll.innerHTML, "garden"), /id="teamPriorityInput"[^>]*value="Plant the winter beds"/);
  let prevented = 0;
  page.handlers.click({ target: { closest: (sel) => (sel === "[data-team-act]" ? { dataset: { teamAct: "cancel", owner: "garden" } } : null) }, preventDefault() { prevented += 1; } });
  assert.equal(prevented, 1);
  assert.equal(page.run("teamPriorityEdit"), null);
  assert.doesNotMatch(page.scroll.innerHTML, /teamPriorityInput|Plant the winter beds/);
  // The Edit link reaches editTeamPriority through the same delegated click; an unrelated click is ignored.
  page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "edit", owner: "north" } }) }, preventDefault() {} });
  assert.equal(page.run("teamPriorityEdit.owner"), "north");
  page.handlers.click({ target: { closest: () => null }, preventDefault() { throw new Error("not a Teams control"); } });
  page.ctx.cancelTeamPriority();
  // An owner that is not a workspace id opens nothing.
  for (const bad of ["", "North", "../x", `a"b`, "__proto__ "]) page.ctx.editTeamPriority(bad);
  assert.equal(page.run("teamPriorityEdit"), null);
});

// What each control sends, and what a success does to the page.
function editorPage(answer) {
  const page = loadPwa();
  const sent = [];
  page.ctx.fetch = async (url, opts) => {
    sent.push({ url, method: opts.method, type: opts.headers["Content-Type"], body: opts.body, keys: Object.keys(opts).sort().join(",") });
    return answer(sent.length, JSON.parse(opts.body));
  };
  const pulse = [team("north", "working", 1, 3, { priority: priority("Get artists through first payout", 9) }), team("garden", "quiet", 0, 1)];
  page.ctx.__data = snapshot(pulse);
  page.run("lastSystemData = __data");
  return { page, sent, edit: () => JSON.parse(JSON.stringify(page.run("teamPriorityEdit"))), row: (own) => page.run("lastSystemData").pulse.find((r) => r.owner === own) };
}
const ok = (priorityView) => ({ ok: true, status: 200, json: async () => ({ ok: true, owner: "north", priority: priorityView }) });
const submit = (page, owner) => page.handlers.submit({ target: { closest: (sel) => (sel === "[data-team-form]" ? { dataset: { teamForm: owner } } : null) }, preventDefault() {} });
const settle = () => new Promise((r) => setTimeout(r, 0));

test("saving: PUT /api/team/<owner>/priority with exactly {text}, {text: \"\"} or {renew: true}; a success patches the row", async () => {
  const { page, sent, edit, row } = editorPage((n, body) => ok(body.text === "" ? null
    : { text: body.renew ? "Get artists through first payout" : body.text, set_at: "2026-12-14T18:00:00Z", age_seconds: 0 }));
  // Save: the typed line, whitespace folded and trimmed, cut at 80.
  page.ctx.editTeamPriority("north");
  page.handlers.input({ target: { id: "teamPriorityInput", value: `  Ship   the payout\tflow ${"x".repeat(90)}`, dataset: { owner: "north" } } });
  submit(page, "north");
  assert.deepEqual([edit().saving, edit().editing], [true, true], "the field stays, disabled, while the save is in flight");
  assert.match(rowOf(page.scroll.innerHTML, "north"), /id="teamPriorityInput"[^>]* disabled>[\s\S]*<button class="team-btn is-primary" type="submit" disabled>Saving…<\/button>/);
  submit(page, "north");
  await settle();
  assert.equal(sent.length, 1, "a second Save during the first sends nothing");
  const text = `Ship the payout flow ${"x".repeat(59)}`;
  assert.equal(text.length, 80);
  assert.deepEqual(sent[0], { url: "/api/team/north/priority", method: "PUT", type: "application/json", body: JSON.stringify({ text }), keys: "body,headers,method" });
  assert.equal(edit(), null, "a success closes the editor");
  assert.deepEqual(JSON.parse(JSON.stringify(row("north").priority)), { text, set_at: "2026-12-14T18:00:00Z", age_seconds: 0 }, "the row takes the server's answer");
  assert.match(rowOf(page.scroll.innerHTML, "north"), /<div class="team-pri-full">Ship the payout flow x+ <span class="team-pri-age">today<\/span><\/div>/);
  assert.doesNotMatch(rowOf(page.scroll.innerHTML, "north"), /teamPriorityInput|Keep this week/);

  // Keep this week: {renew: true}, nothing else, with no editor involved.
  row("north").priority.age_seconds = 9 * DAY;
  page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "renew", owner: "north" } }) }, preventDefault() {} });
  await settle();
  assert.equal(sent[1].body, '{"renew":true}');
  assert.equal(row("north").priority.age_seconds, 0);
  assert.equal(edit(), null);

  // Clear: {text: ""}; the row loses its priority and offers Add priority again.
  page.ctx.editTeamPriority("north");
  page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "clear", owner: "north" } }) }, preventDefault() {} });
  await settle();
  assert.equal(sent[2].body, '{"text":""}');
  assert.equal(Object.hasOwn(row("north"), "priority"), false);
  assert.match(rowOf(page.scroll.innerHTML, "north"), /Add priority/);
  // Saving an emptied field clears an existing line; on a team with none it is a plain Cancel and sends nothing.
  page.ctx.editTeamPriority("garden");
  page.handlers.input({ target: { id: "teamPriorityInput", value: "   ", dataset: { owner: "garden" } } });
  submit(page, "garden");
  await settle();
  assert.equal(sent.length, 3);
  assert.equal(edit(), null);
  for (const s of sent) assert.deepEqual([s.url, s.method, s.type], ["/api/team/north/priority", "PUT", "application/json"]);
  for (const s of sent) assert.ok(["text", "renew"].includes(Object.keys(JSON.parse(s.body)).join(",")), "exactly one key, never both");
});

test("a failed save keeps the draft, reads 'Couldn’t save.' with Retry, and Retry re-sends the identical body", async () => {
  for (const [name, fail] of [
    ["rejected fetch", () => { throw new Error("offline"); }],
    ["HTTP 503", () => ({ ok: false, status: 503, json: async () => ({ ok: false, error: "busy" }) })],
    ["200 without ok", () => ({ ok: true, status: 200, json: async () => ({}) })],
    ["unreadable body", () => ({ ok: true, status: 200, json: async () => { throw new Error("not json"); } })],
  ]) {
    let failing = true;
    const { page, sent, edit, row } = editorPage((n, body) => (failing ? fail() : ok({ text: body.text, set_at: "2026-12-14T18:00:00Z", age_seconds: 0 })));
    page.ctx.editTeamPriority("north");
    page.handlers.input({ target: { id: "teamPriorityInput", value: "Ship the payout flow", dataset: { owner: "north" } } });
    submit(page, "north");
    await settle();
    assert.deepEqual(edit(), { owner: "north", editing: true, text: "Ship the payout flow", saving: false, failed: { text: "Ship the payout flow" } }, name);
    const north = rowOf(page.scroll.innerHTML, "north");
    assert.match(north, /id="teamPriorityInput"[^>]*value="Ship the payout flow" data-owner="north">/, `${name}: the draft is still in the field, enabled`);
    assert.match(north, /<div class="team-pri-err" role="alert">Couldn’t save\. <button class="team-link" type="button" data-team-act="retry" data-owner="north">Retry<\/button><\/div>/, name);
    assert.equal(row("north").priority.text, "Get artists through first payout", `${name}: the saved line is untouched`);
    assert.ok(page.run("teamPriorityEdit") !== null, `${name}: the page still holds an unsent draft`);
    // A poll re-renders in between: the draft and the Retry stay.
    page.ctx.renderSystemPage(page.ctx.__data);
    assert.match(rowOf(page.scroll.innerHTML, "north"), /value="Ship the payout flow"[\s\S]*Couldn’t save\./, name);
    // Retry while still failing: the same body again, the same state after.
    page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "retry", owner: "north" } }) }, preventDefault() {} });
    await settle();
    assert.equal(sent.length, 2, name);
    assert.equal(sent[1].body, sent[0].body, `${name}: identical body`);
    assert.equal(edit().failed.text, "Ship the payout flow");
    failing = false;
    page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "retry", owner: "north" } }) }, preventDefault() {} });
    await settle();
    assert.deepEqual(sent.map((s) => s.body), Array(3).fill('{"text":"Ship the payout flow"}'), name);
    assert.equal(edit(), null, `${name}: the retry landed`);
    assert.equal(row("north").priority.text, "Ship the payout flow");
    assert.doesNotMatch(page.scroll.innerHTML, /Couldn’t save|teamPriorityInput/);
  }
  // A failed Keep this week has no field to keep: the line stays, with the same Retry; a failed Clear retries as a Clear.
  for (const [act, body] of [["renew", '{"renew":true}'], ["clear", '{"text":""}']]) {
    const { page, sent, edit, row } = editorPage(() => { throw new Error("offline"); });
    open(page, "team:north");
    if (act === "clear") page.ctx.editTeamPriority("north");
    page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: act, owner: "north" } }) }, preventDefault() {} });
    await settle();
    assert.deepEqual(edit().failed, JSON.parse(body), act);
    assert.match(rowOf(page.scroll.innerHTML, "north"), /Couldn’t save\. <button class="team-link" type="button" data-team-act="retry" data-owner="north">Retry</, act);
    assert.equal(row("north").priority.text, "Get artists through first payout", act);
    page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "retry", owner: "north" } }) }, preventDefault() {} });
    await settle();
    assert.deepEqual(sent.map((s) => s.body), [body, body], act);
  }
});

test("guards: an invalid owner sends nothing, Retry needs a failed request, and an open draft holds the page", async () => {
  const { page, sent, edit } = editorPage((n, body) => ok({ text: body.text, set_at: "", age_seconds: 0 }));
  for (const bad of ["", "North", "north/../ops", "a b", `x"y`, "-north", "n".repeat(33)]) {
    assert.equal(await page.ctx.sendTeamPriority(bad, { text: "x" }), false, JSON.stringify(bad));
  }
  assert.equal(sent.length, 0);
  assert.equal(edit(), null);
  // Retry with nothing failed, or for another team than the one that failed, does nothing.
  page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "retry", owner: "north" } }) }, preventDefault() {} });
  page.ctx.editTeamPriority("north");
  page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "retry", owner: "north" } }) }, preventDefault() {} });
  page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "bogus", owner: "north" } }) }, preventDefault() {} });
  await settle();
  assert.equal(sent.length, 0);
  // The reload guard (api.js steerBusyReason) reads this one variable: non-null while editing, saving or failed.
  assert.match(read("static/js/api.js"), /if \(typeof teamPriorityEdit !== "undefined" && teamPriorityEdit\) return "draft";/);
  assert.equal(edit().editing, true);
  let release;
  page.ctx.fetch = () => new Promise((resolve) => { release = resolve; });
  page.handlers.input({ target: { id: "teamPriorityInput", value: "Ship it", dataset: { owner: "north" } } });
  submit(page, "north");
  assert.equal(edit().saving, true);
  release({ ok: false, status: 500, json: async () => ({}) });
  await settle();
  assert.deepEqual([edit().saving, edit().failed], [false, { text: "Ship it" }]);
  page.ctx.cancelTeamPriority();
  assert.equal(edit(), null, "Cancel is the one way to drop a failed draft");
  // The owner is path-encoded, and the request carries no card, no agent and no CLI verb.
  page.ctx.fetch = async (url, opts) => { sent.push({ url, body: opts.body }); return ok(null); };
  await page.ctx.sendTeamPriority("night-shift_2", { renew: true });
  assert.deepEqual(sent, [{ url: "/api/team/night-shift_2/priority", body: '{"renew":true}' }]);
  const src = read("static/js/teams.js");
  assert.doesNotMatch(src, /\/api\/dump|\/api\/reply|\/api\/workspace\/|steer focus|steer ask/, "the editor only saves the line and leaves delivery to the server");
  assert.equal((src.match(/fetch\(/g) || []).length, 1, "one request in the file: the PUT");
});

test("Catch me up has one home: Playbooks › On demand. Not Teams, not Working, not a sheet", () => {
  const js = fs.readdirSync(path.join(ROOT, "static/js")).filter((f) => f.endsWith(".js"));
  const mentions = (needle) => js.filter((f) => read(`static/js/${f}`).includes(needle)).sort();
  assert.deepEqual(mentions("requestWorkspaceCatchup"), ["catchup.js", "routines.js"], "defined once, called by the Catch Up playbook's Run now");
  assert.deepEqual(mentions("catchupButtonHtml"), []);
  assert.deepEqual(mentions("btn-catchup"), []);
  for (const f of ["teams.js", "activity.js", "system.js"]) {
    assert.doesNotMatch(read(`static/js/${f}`).replace(/^\s*(\/\/|\*|\/\*).*$/gm, ""), /catchupButtonHtml|btn-catchup|requestWorkspaceCatchup|Catch me up/, f);
  }
  assert.match(read("static/js/routines.js"), /requestWorkspaceCatchup\(/);
  assert.doesNotMatch(read("static/css/components.css"), /\.btn-catchup|\.focus-sheet|\.fsh-|\.pipe-rail|\.pipe-seg|\.team-waiting|\.team-focus-btn/);
  // The Focus Sheet and its two scripts are gone from the page, the disk and the asset allowlist.
  const index = read("static/index.html");
  assert.doesNotMatch(index, /focusSheet|focus_sheet|focus_projects|closeFocusSheet|Catch me up/);
  assert.match(index, /<script src="\/static\/js\/system\.js"><\/script>\s*<script src="\/static\/js\/teams\.js"><\/script>/, "teams.js loads right after system.js");
  for (const gone of ["static/js/focus_sheet.js", "static/js/focus_projects.js"]) assert.equal(fs.existsSync(path.join(ROOT, gone)), false, gone);
  assert.deepEqual(mentions("openFocusSheet"), []);
  assert.deepEqual(mentions("focusSheet"), []);
  const assets = read("static_assets.py");
  assert.equal((assets.match(/"\/static\/js\/teams\.js"/g) || []).length, 2, "listed in the script order and in the served map");
  assert.match(assets, /"\/static\/js\/teams\.js": \(Path\("js\/teams\.js"\), "application\/javascript; charset=utf-8"\)/);
  assert.doesNotMatch(assets, /focus_sheet|focus_projects/);
  // A rendered Live segment carries no Catch me up either.
  const page = loadPwa();
  open(page, ...FIVE.map((r) => `team:${r.owner}`));
  const scopes = { fleet: [], machine: [], levelFleet: "ok", levelMachine: "ok", level: "ok", levelLive: "ok", levelPlaybooks: "ok" };
  assert.doesNotMatch(fleetHtml(page.ctx, snapshot(FIVE), scopes), /Catch me up|catchup/i);
});

test("empty state: until any team reports, 'No agents reported yet.' stands in for the list", () => {
  const page = loadPwa();
  // Before the first /api/system answer, Agents says it is loading (its Working rows never wait on telemetry).
  assert.equal(teamsHtml(page, null), '<p class="meter-sub agents-loading">Loading teams…</p>');
  for (const data of [snapshot([], []), { fleet: [], pulse: [], incident_watch: null }, snapshot(undefined, undefined)]) {
    const html = teamsHtml(page, data);
    assert.match(html, /^<div class="sys-empty">No agents reported yet\.<\/div>/);
    assert.doesNotMatch(html, /team-list|sysTeams|team-row|>Teams</);
  }
  assert.match(teamsHtml(loadPwa({ workspaces: [] }), snapshot([], [])), /No agents reported yet\./, "no workspaces configured either");
  // One role or one Pulse row is a report: the list appears, with every configured team in it.
  for (const data of [snapshot([team("garden", "quiet", 0, 1)]), snapshot([], [role("garden", "garden-notes", "idle")])]) {
    const html = teamsHtml(page, data);
    assert.doesNotMatch(html, /sys-empty|No agents reported yet/);
    assert.equal((html.match(/<div class="team-row /g) || []).length, 6);
    assert.equal(rowsOf(html)[0], "garden:quiet", "the one known team leads the dashes");
  }
});

test("a stale snapshot says nothing about roles either: an open row lists no status words and no 'N quiet'", () => {
  const page = loadPwa();
  const fleet = [role("north", "north-builder", "working"), role("north", "north-docs", "idle"), role("north", "north-sync", "offline")];
  const pulse = [team("north", "working", 1, 3, { priority: priority("Get artists through first payout", 2) })];
  open(page, "team:north", "quiet:north");
  const fresh = rowOf(teamsHtml(page, snapshot(pulse, fleet)), "north");
  assert.match(fresh, /team-role-state">working</);
  assert.match(fresh, /<span>1 quiet<\/span>/);
  const old = snapshot(pulse, fleet, { collected_at: new Date(NOW_MS - 300e3).toISOString() });
  const stale = rowOf(teamsHtml(page, old), "north");
  assert.equal(lineOf(teamsHtml(page, old), "north"), "— · last seen 5m ago");
  assert.doesNotMatch(stale, /team-role|team-quiet-btn|>working<|>down<|quiet/, "no role word is inferred from an old reading");
  assert.match(stale, /Get artists through first payout/, "the operator's own line is not a reading and stays");
  const model = core.fleetByTeam(fleet, pulse, { workspaces: WORKSPACES, nowSec: NOW, staleAgeSec: 300 }).teams.find((t) => t.owner === "north");
  assert.deepEqual([model.active.length, model.quiet.length, model.cards.length], [0, 0, 0], "the shared model withholds them for both clients");
});

test("a failed Keep this week leaves no hidden hold: folding its row drops the error, and a typed draft survives a fold", async () => {
  const { page, edit } = editorPage(() => { throw new Error("offline"); });
  open(page, "team:north");
  await page.ctx.sendTeamPriority("north", { renew: true });
  assert.deepEqual(edit(), { owner: "north", editing: false, text: "", saving: false, failed: { renew: true } });
  page.ctx.renderSystemPage(page.ctx.__data);
  assert.match(rowOf(page.scroll.innerHTML, "north"), /Couldn’t save\./, "open: the error and its Retry stay through a poll");
  page.run('openSystemTiles.delete("team:north")');
  page.ctx.renderSystemPage(page.ctx.__data);
  assert.equal(page.run("teamPriorityEdit"), null, "folded: nothing is left holding the page");
  assert.doesNotMatch(page.scroll.innerHTML, /Couldn’t save/);
  // A typed draft is different: it is the operator's words, so a fold keeps it.
  page.ctx.editTeamPriority("north");
  page.handlers.input({ target: { id: "teamPriorityInput", value: "Ship the payout flow", dataset: { owner: "north" } } });
  page.run('openSystemTiles.delete("team:north")');
  page.ctx.renderSystemPage(page.ctx.__data);
  assert.equal(edit().text, "Ship the payout flow");
});

test("Clear waits out the shared Undo window: the line leaves at once, Undo puts it back, commit sends {text: \"\"}", async () => {
  const { page, sent, edit, row } = editorPage(() => ok(null));
  const undos = [];
  page.ctx.scheduleUndoable = (summary, opts) => { undos.push({ summary, opts }); return undos.length; };
  open(page, "team:north");
  page.ctx.editTeamPriority("north");
  page.handlers.click({ target: { closest: () => ({ dataset: { teamAct: "clear", owner: "north" } }) }, preventDefault() {} });
  await settle();
  assert.equal(sent.length, 0, "nothing is sent inside the Undo window");
  assert.equal(undos.length, 1);
  assert.match(undos[0].summary, /priority cleared$/, "a crisp toast like every other action");
  assert.doesNotMatch(rowOf(page.scroll.innerHTML, "north"), /Get artists through first payout|teamPriorityInput/, "the line leaves at once");
  // A second tap during the window does not stack another Undo.
  page.ctx.clearTeamPriority("north");
  assert.equal(undos.length, 1);
  // Undo: the line and the open editor come back; nothing was sent.
  undos[0].opts.onUndo();
  assert.match(rowOf(page.scroll.innerHTML, "north"), /value="Get artists through first payout"/);
  assert.equal(edit().editing, true);
  assert.equal(sent.length, 0);
  // Clear again and let it commit: exactly one PUT {text: ""}, and the row loses its priority.
  page.ctx.clearTeamPriority("north");
  assert.equal(undos.length, 2);
  await undos[1].opts.onCommit(() => true);
  assert.deepEqual(sent.map((s) => s.body), ['{"text":""}']);
  assert.equal(row("north").priority, undefined);
  assert.doesNotMatch(rowOf(page.scroll.innerHTML, "north"), /Get artists through first payout/);
});

test("non-interactive running lanes count and render as working rather than quiet dashes", () => {
  const fleet = [
    role("north", "north-orchestrator", "done", { role_kind: "orchestrator", app: "claude", state_since_ts: NOW - 300 }),
    role("north", "north-site-build", "running", { role_kind: "task", app: "" }),
  ];
  const model = core.fleetByTeam(fleet, [], { workspaces: [{ id: "north", label: "North" }], nowSec: NOW, staleAgeSec: null });
  const north = model.teams.find((t) => t.owner === "north");
  assert.equal(north.status.key, "working");
  assert.equal(north.working, 1);
  assert.equal(north.line, "1 of 2 agents · working");
  assert.deepEqual(north.active.map((r) => `${r.name}:${r.status.key}`), ["north-site-build:working"]);
  assert.deepEqual(north.quiet.map((r) => r.name), ["north-orchestrator"]);
  assert.equal(core.isFleetAgentActive(fleet[1]), true);
  assert.equal(core.fleetStripParts({ fleet, pulse: [] }).working, 1);
});

test("unknown role rows stay separate from quiet counts and render as unverified", () => {
  const page = loadPwa();
  const fleet = [
    role("garden", "garden-orchestrator", "done", { role_kind: "orchestrator", app: "antigravity", state_since_ts: NOW - 60 }),
    role("garden", "garden-worker", "unknown", { role_kind: "task", app: "" }),
  ];
  const data = snapshot([team("garden", "quiet", 0, 2)], fleet);
  const model = core.fleetByTeam(fleet, data.pulse, { workspaces: WORKSPACES, nowSec: NOW });
  const garden = model.teams.find((t) => t.owner === "garden");
  assert.deepEqual(garden.quiet.map((r) => r.name), ["garden-orchestrator"]);
  assert.deepEqual(garden.unknown.map((r) => r.name), ["garden-worker"]);
  open(page, "team:garden", "quiet:garden");
  const html = teamsHtml(page, data);
  assert.match(rowOf(html, "garden"), /<span>1 quiet · 1 unverified<\/span>/);
  assert.doesNotMatch(rowOf(html, "garden"), /<span>2 quiet<\/span>/);
});

test("quiet team with active in-flight work promotes header mark to working (violet) without faking agent count", () => {
  const nowMs = Date.parse("2026-12-15T12:00:00Z");
  const nowSec = nowMs / 1000;
  const fleet = [
    role("garden", "garden-orchestrator", "done", { role_kind: "orchestrator", app: "antigravity", state_since_ts: nowSec - 60 }),
    role("atlas", "atlas-orchestrator", "done", { role_kind: "orchestrator", app: "claude", state_since_ts: nowSec - 120 }),
  ];
  const pulse = [
    team("garden", "quiet", 0, 2, { seen_ts: nowSec }),
    team("atlas", "quiet", 0, 1, { seen_ts: nowSec }),
  ];
  const { teams } = core.fleetByTeam(fleet, pulse, { workspaces: WORKSPACES, nowSec });
  const waiting = [
    { code: "G1", owner: "garden", waiting_since: "2026-12-15T11:58:00Z" },
    { code: "A1", owner: "atlas", waiting_since: "2026-12-15T11:00:00Z", waiting_until: "2026-12-15T15:00:00Z" },
  ];
  const { cards, waits } = core.agentsCards(teams, waiting, { nowMs, workspaces: WORKSPACES });
  assert.deepEqual(waits.map((w) => w.code), ["A1"]);
  const gardenCard = cards.find((c) => c.owner === "garden");
  const atlasCard = cards.find((c) => c.owner === "atlas");
  assert.equal(gardenCard.team.status.key, "working");
  assert.equal(gardenCard.team.status.tone, "working");
  assert.equal(gardenCard.team.line, "0 of 2 agents · 1 in flight");
  assert.equal(gardenCard.team.quietTier, "");
  assert.equal(atlasCard.team.status.key, "quiet", "paused waits must not promote a quiet team header");
  assert.ok(cards.indexOf(gardenCard) < cards.indexOf(atlasCard), "in-flight team sorts ahead of quiet teams");
});

test("unknown team with in-flight work or prior seen_ts stays above quiet teams; quiet ties sort by priority then recency", () => {
  const nowMs = Date.parse("2026-12-15T12:00:00Z");
  const nowSec = nowMs / 1000;
  const ws = [
    { id: "zeta", label: "Zeta", pulse: true },
    { id: "alpha", label: "Alpha", pulse: false },
    { id: "beta", label: "Beta", pulse: false },
    { id: "gamma", label: "Gamma", pulse: false },
    { id: "never", label: "Never", pulse: false },
  ];
  const fleet = [
    role("alpha", "alpha-orchestrator", "done", { role_kind: "orchestrator", state_since_ts: nowSec - 3600 }),
    role("beta", "beta-orchestrator", "done", { role_kind: "orchestrator", state_since_ts: nowSec - 420 }),
    role("gamma", "gamma-orchestrator", "done", { role_kind: "orchestrator", state_since_ts: nowSec - 900 }),
  ];
  // zeta is unreachable (status null, seen_ts known) and has an active in-flight item; never has never reported.
  const pulse = [
    { owner: "zeta", status: null, active_count: 0, roster_count: 4, seen_ts: nowSec - 180 },
    team("alpha", "quiet", 0, 1, { seen_ts: nowSec }),
    team("beta", "quiet", 0, 1, { seen_ts: nowSec }),
    team("gamma", "quiet", 0, 1, { seen_ts: nowSec }),
  ];
  const { teams } = core.fleetByTeam(fleet, pulse, { workspaces: ws, nowSec });
  assert.deepEqual(teams.map((t) => t.owner), ["zeta", "beta", "gamma", "alpha", "never"],
    "previously-seen unknown sorts above quiet; quiet sorts by recency (7m, 15m, 1h); never-seen unknown stays last");

  const waiting = [{ code: "Z1", owner: "zeta", waiting_since: "2026-12-15T11:55:00Z" }];
  const { cards } = core.agentsCards(teams, waiting, { nowMs, workspaces: ws });
  assert.equal(cards[0].owner, "zeta");
  assert.equal(cards[0].team.status.key, "unknown", "never fakes agent observation");
  assert.match(cards[0].team.line, /1 in flight/);

  // When zeta is quiet (healthy), priority workspace (pulse: true) leads quiet teams even if older than non-priority.
  const fleetQuiet = [
    role("zeta", "zeta-orchestrator", "done", { role_kind: "orchestrator", state_since_ts: nowSec - 1800 }),
    ...fleet,
  ];
  const pulseQuiet = [
    team("zeta", "quiet", 0, 1, { seen_ts: nowSec }),
    ...pulse.slice(1),
  ];
  const quietOrder = core.fleetByTeam(fleetQuiet, pulseQuiet, { workspaces: ws, nowSec }).teams.map((t) => t.owner);
  assert.deepEqual(quietOrder, ["zeta", "beta", "gamma", "alpha", "never"],
    "priority workspace leads quiet ties, then most recently active, then never-seen last");
});
