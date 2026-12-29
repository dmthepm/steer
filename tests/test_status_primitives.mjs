// Status primitives (docs/DESIGN.md): live agents / teams, working requests, parked / later never
// share a word. "N working" only ever counts in-flight requests; agent panes read "N agents", and a team's
// health is one of the five status words (waiting on you, down, stalled, working, quiet).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const WORKSPACES = [
  { id: "ops", label: "Ops", letter: "O", pulse: true },
  { id: "product", label: "Product", letter: "P", pulse: true },
];
const PULSE = [
  { owner: "ops", state: "moving", active_count: 1, opened_today: 23, resolved_today: 23 },
  { owner: "product", state: "moving", active_count: 2, opened_today: 16, resolved_today: 17 },
];
const WAITING = Array.from({ length: 9 }, (_, i) => ({ code: `W${i + 1}`, owner: i % 2 ? "ops" : "product" }));

function loadPwa() {
  const ctx = {
    // state.js (D441): these pages are past their sign-in check, so nothing is read-only.
    steerOpenConfirmed: true, steerReadOnly: () => false, steerReadOnlyLabel: () => "", syncReadOnly() {},
    console, CSS: { escape: (s) => String(s) },
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    document: { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] },
    WORKSPACE_LIST: WORKSPACES, pulseTeams: { ops: "Ops", product: "Product" },
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/,
    parkedActionItems: [{ code: "A1" }], snoozedItems: [{ code: "S1" }], waitingItems: WAITING,
    triggerHaptic() {},
  };
  vm.createContext(ctx);
  for (const f of ["ui_helpers.js", "system.js", "teams.js", "activity.js"]) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js", f), "utf8"), ctx, { filename: f });
  }
  vm.runInContext(`businessPulse = ${JSON.stringify(PULSE)}; recentStatsCache = { cleared_today: 47 };`, ctx);
  return ctx;
}

// The card rows inside a team's open Live row (teams.js), drawn from the same Pulse row the pill reads.
function teamCardsHtml(ctx, row) {
  ctx.__row = row;
  const html = vm.runInContext(`(() => {
    const t = window.SteerCore.fleetByTeam([], [__row], { workspaces: teamWorkspaces() }).teams.find(x => x.pulse);
    if (!t) return "";
    openSystemTiles.add("team:" + t.owner);
    return teamRowHtml(t);
  })()`, ctx);
  const at = html.indexOf('<div class="team-sec team-cards">');
  if (at < 0) return "";
  const rest = html.slice(at);
  const next = rest.indexOf('<div class="team-sec', 1);
  return next < 0 ? rest : rest.slice(0, next);
}

test("Pulse strip owns fleet + today: explicit team noun, no request count, no 'working'/'waiting'", () => {
  const s = core.summarizeQuietPulseStrip({ pulse: PULSE, parkedCount: 1, waitingCount: 9, completedToday: 47 });
  // Caught up, the line is today only: "teams active" folds behind the chevron, never beside "N working".
  assert.equal(s.text, "1 parked · 47 done today");
  assert.equal(s.tone, "active");
  assert.equal(core.summarizeQuietPulseStrip({ pulse: [PULSE[0]] }).text, "All calm");
  assert.doesNotMatch(s.text, /active/);
  assert.doesNotMatch(s.text, /working|waiting/);
  assert.deepEqual(s.segments.map((x) => x.key), ["active", "parked", "done"]);
});

test("D440 Waiting on you says which card: subject, code as secondary, +N, and a tap target", () => {
  const row = { owner: "product", state: "waiting_on_you", active_count: 2, open_cards: 3, blocking_code: "PS2",
    blocking_subject: "Checkout latency:\n ship **edge cache** tonight?" };
  const pill = core.waitingPill(row);
  assert.deepEqual([pill.code, pill.text, pill.meta, pill.more], ["PS2", "Checkout latency: ship edge cache tonight?", "PS2 +2", 2]);
  assert.equal(pill.label, "Waiting on you: Checkout latency: ship edge cache tonight? (PS2), and 2 more");
  assert.equal(core.waitingPill({ ...row, open_cards: 1 }).meta, "PS2", "one card: no count");
  const long = core.waitingPill({ ...row, blocking_subject: "Approve the teammate replies and the sprint split for launch week" });
  assert.ok(long.text.length <= 48 && long.text.endsWith("…"), "the pill clips a long subject");
  assert.match(long.label, /sprint split for launch week \(PS2\)/, "the spoken label keeps it whole");
  const bare = core.waitingPill({ owner: "product", state: "waiting_on_you", blocking_code: "PS2" });
  assert.deepEqual([bare.text, bare.meta, bare.label], ["Waiting on you", "PS2", "Waiting on you: PS2"], "no subject on the row: today's words");
  // The state stays the server's call: no pill for a team that is not waiting, or that names no card.
  for (const other of [{ ...row, state: "moving" }, { ...row, blocking_code: "" }, { ...row, blocking_code: "<b>" }, null]) {
    assert.equal(core.waitingPill(other), null);
  }
  assert.equal(core.pulseSummaryLine(row), "PS2 +2 · 2 agents");
  const [team] = core.quietTeamRows([row], WORKSPACES);
  assert.deepEqual([team.chip, team.blockingCode, team.waiting.meta], ["Checkout latency: ship edge cache tonight?", "PS2", "PS2 +2"]);
  assert.equal(core.quietTeamRows([{ owner: "product", state: "waiting_on_you", blocking_code: "PS2" }], WORKSPACES)[0].chip, "waiting on you",
    "no subject: the chip is the literal status words");
  // The server's own list (v0.13): any open Decision or Action card waits on you, a snoozed one included; the
  // first card that is not snoozed leads the pill, and +N counts every card behind it.
  const listed = { owner: "product", status: "waiting_on_you", fleet_status: "working", waiting_count: 3, waiting_cards: [
    { code: "PS9", kind: "decision", subject: "Parked until Monday", snoozed: true },
    { code: "PS6", kind: "action", subject: "Create the API token" },
    { code: "PS2", kind: "decision", subject: "Ship the edge cache?" }] };
  const lp = core.waitingPill(listed);
  assert.deepEqual([lp.code, lp.text, lp.meta, lp.more, lp.owner], ["PS6", "Create the API token", "PS6 +2", 2, "product"]);
  assert.deepEqual(core.teamWaitingCards(listed).cards.map((c) => [c.code, c.kind, c.snoozed]),
    [["PS9", "decision", true], ["PS6", "action", false], ["PS2", "decision", false]]);
  assert.equal(core.waitingPill({ ...listed, status: "working" }), null, "the status is the server's call, whatever cards are listed");
  assert.equal(core.waitingPill({ owner: "product", status: "waiting_on_you", waiting_count: 2, waiting_cards: [] }), null, "no card named: no pill");

  const ctx = loadPwa();
  const evil = { ...row, blocking_subject: `"><img src=x onerror=alert(1)>` };
  const badge = vm.runInContext(`pulseBadge(${JSON.stringify(row)})`, ctx);
  assert.match(badge, /class="pulse-badge is-waiting is-alert"/);
  assert.match(badge, />Checkout latency: ship edge cache tonight\?<\/span>$/);
  assert.doesNotMatch(badge, /Waiting on you</, "the pill is the subject, not the bare state");
  // The badge is one of the five status words, in the words every surface uses.
  assert.equal(vm.runInContext(`pulseBadge({ owner: "ops", state: "stalled" })`, ctx), `<span class="pulse-badge is-alert">stalled</span>`);
  assert.equal(vm.runInContext(`pulseBadge({ owner: "ops", status: "down" })`, ctx), `<span class="pulse-badge is-alert is-crit">down</span>`);
  assert.equal(vm.runInContext(`pulseBadge({ owner: "ops", status: "working" })`, ctx), `<span class="pulse-badge">working</span>`);
  assert.equal(vm.runInContext(`pulseBadge({ owner: "ops", status: "quiet" })`, ctx), `<span class="pulse-badge">quiet</span>`);
  assert.equal(vm.runInContext(`pulseBadge({ owner: "ops", status: null })`, ctx), `<span class="pulse-badge">—</span>`, "not observed is a dash");
  for (const old of ["moving", "spinning", "caught_up", "quota"]) {
    assert.doesNotMatch(vm.runInContext(`pulseBadge({ owner: "ops", state: ${JSON.stringify(old)} })`, ctx), /Moving|Spinning|Clear|Quota|Waiting|Stalled|Down/, old);
  }
  // The same card is a row inside the team's open Live row: subject, code, and a tap that carries (owner, code).
  const line = teamCardsHtml(ctx, row);
  assert.equal(pill.owner, "product", "the pill names its workspace exactly as the row gave it");
  assert.match(line, /<button class="team-card" type="button" data-code="PS2" data-owner="product" aria-label="Checkout latency: ship edge cache tonight\?\. Open decision card PS2" onclick="openTeamTileCard\(event, this\.dataset\.code, this\.dataset\.owner\)">/);
  assert.match(line, /<span class="team-card-m">PS2<\/span><\/button><div class="team-more">\+2 more on the deck<\/div>/);
  assert.equal(teamCardsHtml(ctx, { owner: "ops", state: "moving", blocking_code: "PS2" }), "");
  for (const html of [vm.runInContext(`pulseBadge(${JSON.stringify(evil)})`, ctx), teamCardsHtml(ctx, evil)]) {
    assert.doesNotMatch(html, /<img|onerror=alert\(1\)>/, "a subject is text, never markup");
  }
});

test("D440 a waiting pill opens its own workspace's card in Detail, also for a code two workspaces share", async () => {
  // Security round on 8355b9f: the tap went to focusCard(code), which scrolls the deck to whichever card has
  // that code. A legacy import can leave one code in two workspaces; each team's pill must open its own.
  const CARDS = { ops: { code: "A1", owner: "ops", subject: "Ops twin" }, product: { code: "A1", owner: "product", subject: "Product twin" } };
  const boot = (answer) => {
    const ctx = loadPwa();
    const log = { asked: [], opened: [], toasts: [], focused: [] };
    Object.assign(ctx, {
      viewEpoch: 0, userChangedView: false, _hideSystemPage() {}, _hideDetailPage() {}, _syncBodyOverflow() {},
      toast: (m) => log.toasts.push(m),
      focusCard: (code) => { log.focused.push(code); return Promise.resolve(true); },
      openDetail: (code, item) => log.opened.push([code, item.owner, item.subject]),
      fetch: async (url) => {
        log.asked.push(url);
        const r = answer(new URL(url, "http://steer.local"));
        return { ok: r.status === 200, status: r.status, json: async () => r.body };
      },
    });
    vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/api.js"), "utf8").match(/async function openArchivedCard[\s\S]*?\n}\n/)[0], ctx);
    ctx.fetchWithin = (url, opts) => ctx.fetch(url, opts); // link.js
    const pulse = ["ops", "product"].map((owner) => ({ owner, state: "waiting_on_you", open_cards: 1, blocking_code: "A1", blocking_subject: CARDS[owner].subject }));
    vm.runInContext(`businessPulse = ${JSON.stringify(pulse)};`, ctx);
    return { ctx, log, pulse };
  };
  const exact = boot((u) => {
    const card = CARDS[u.searchParams.get("owner")];
    return u.searchParams.has("owner") ? (card ? { status: 200, body: card } : { status: 404, body: {} }) : { status: 409, body: { error: "ambiguous code" } };
  });
  // The home strip row and the card row inside the team's open Live row both carry (owner, code).
  await vm.runInContext(`openPulseTeam("ops")`, exact.ctx);
  for (const row of exact.pulse) {
    const html = teamCardsHtml(exact.ctx, row);
    const [, code, owner] = html.match(/data-code="(\w+)" data-owner="(\w+)"/);
    await vm.runInContext(`openTeamTileCard(null, ${JSON.stringify(code)}, ${JSON.stringify(owner)})`, exact.ctx);
  }
  assert.deepEqual(exact.log.asked, ["/api/item/A1?owner=ops", "/api/item/A1?owner=ops", "/api/item/A1?owner=product"]);
  assert.deepEqual(exact.log.opened, [["A1", "ops", "Ops twin"], ["A1", "ops", "Ops twin"], ["A1", "product", "Product twin"]], "Detail opens, on each team's own card");
  assert.deepEqual(exact.log.focused, [], "never the deck card that merely has the same code");
  // No workspace, or one that is not a team here: nothing is asked for and nothing opens.
  for (const call of [`openTeamTileCard(null, "A1")`, `openTeamTileCard(null, "A1", "")`, `openTeamTileCard(null, "A1", "nowhere")`]) {
    assert.equal(await vm.runInContext(call, exact.ctx), false);
  }
  assert.equal(exact.log.asked.length, 3);
  // A server that ignores ?owner= answers Product for both: the Ops pill opens nothing, never Product's card.
  const older = boot(() => ({ status: 200, body: CARDS.product }));
  await vm.runInContext(`openPulseTeam("ops")`, older.ctx);
  assert.deepEqual([older.log.opened, older.log.toasts], [[], ["Card A1 is no longer available"]]);
});

test("An alert opens its own workspace's card: System 'Open card', the quiet strip row and the team's alert badge, also for a code two workspaces share", async () => {
  // Before Security's review of 45a2930: all three asked for the card by code alone (openArchivedCard(code)).
  const CARDS = { ops: { code: "A1", owner: "ops", subject: "Ops twin" }, product: { code: "A1", owner: "product", subject: "Product twin" } };
  const issue = (business, extra = {}) => ({ business, business_label: business, issue_id: `${business}-1`, short_id: `${business.toUpperCase()}-1`, severity_label: "urgent", steer_card_code: "A1", title: "Request failed", ...extra });
  const boot = (alerts, answer) => {
    const ctx = loadPwa();
    const log = { asked: [], opened: [], toasts: [], pages: [], posted: [] };
    Object.assign(ctx, {
      viewEpoch: 0, userChangedView: false, _hideSystemPage() {}, _hideDetailPage() {}, _syncBodyOverflow() {},
      toast: (m) => log.toasts.push(m),
      // What is sent is checked here; the 12s Undo window before it is tests/test_deferred_undo_actions.mjs.
      scheduleUndoable: (_summary, o) => o.onCommit(() => true), undoNote: (m) => log.toasts.push(m), ownerName: (o) => o,
      relAge: () => "", safeHttpUrl: () => false,
      openDetail: (code, item) => log.opened.push([code, item.owner, item.subject]),
      openSystemPage: (...a) => { log.pages.push(a); return Promise.resolve(); },
      fetch: async (url, opts) => {
        if (opts?.method === "POST") {
          log.posted.push([url, JSON.parse(opts.body)]);
          return { ok: true, status: 200, text: async () => "{}" };
        }
        log.asked.push(url);
        const r = answer(new URL(url, "http://steer.local"));
        return { ok: r.status === 200, status: r.status, json: async () => r.body };
      },
    });
    vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/api.js"), "utf8").match(/async function openArchivedCard[\s\S]*?\n}\n/)[0], ctx);
    ctx.fetchWithin = (url, opts) => ctx.fetch(url, opts); // link.js
    ctx.sys = { alerts: [], incident_watch: { status: "watch", active_alerts: alerts } };
    vm.runInContext(`lastSystemData = sys; systemSegment = "machine"; setQuietAlerts(sys.incident_watch.active_alerts);
      for (const r of window.SteerCore.needsYouModel(sys).rows) openSystemTiles.add(r.key);`, ctx);
    return { ctx, log };
  };
  const exactServer = (u) => {
    const card = CARDS[u.searchParams.get("owner")];
    return u.searchParams.has("owner") ? (card ? { status: 200, body: card } : { status: 404, body: {} }) : { status: 409, body: { error: "ambiguous code" } };
  };
  const taps = (html) => [...html.matchAll(/data-code="(\w+)" data-owner="(\w+)" onclick="openTeamTileCard\(event, this\.dataset\.code, this\.dataset\.owner\)">(?:Open card|<span class="quiet-row-dot)/g)].map((m) => [m[1], m[2]]);
  const { ctx, log } = boot([issue("ops"), issue("product")], exactServer);

  // System, Needs you: each incident's "Open card" carries its own workspace.
  const needs = vm.runInContext(`needsYouHtml(sys)`, ctx);
  assert.deepEqual(taps(needs), [["A1", "ops"], ["A1", "product"]]);
  assert.doesNotMatch(needs, /openArchivedCard\(/, "no card is opened by code alone");
  // The quiet strip: one row per card (the twins are two cards, not one deduped row), each with its workspace.
  assert.deepEqual(core.quietAlertRows([], [issue("ops"), issue("product"), issue("ops")]).map((r) => [r.owner, r.code]), [["ops", "A1"], ["product", "A1"]]);
  const strip = vm.runInContext(`renderQuietPulseStrip()`, ctx);
  assert.deepEqual(taps(strip), [["A1", "ops"], ["A1", "product"]]);
  assert.doesNotMatch(strip, /openArchivedCard\(/);
  for (const [code, owner] of [...taps(needs), ...taps(strip)]) {
    await vm.runInContext(`openTeamTileCard(null, ${JSON.stringify(code)}, ${JSON.stringify(owner)})`, ctx);
  }
  // A team's alert badge with one alert opens that alert's card: the team's own.
  vm.runInContext(`businessPulse = [{ owner: "ops", state: "idle", incident: { p0: 1, p1: 0, first_steer_code: "A1" } }];`, ctx);
  await vm.runInContext(`openPulseTeam("ops")`, ctx);
  assert.deepEqual(log.asked, ["ops", "product", "ops", "product", "ops"].map((o) => `/api/item/A1?owner=${o}`));
  assert.deepEqual(log.opened, ["Ops", "Product", "Ops", "Product", "Ops"].map((n) => ["A1", n.toLowerCase(), `${n} twin`]), "Detail opens on each alert's own card");
  // "Ask agent to close" (Security round on 6f97e18): the row sent the code alone, and the server closed out
  // whichever workspace's card had it. Each button now sends its alert's workspace with the code.
  const closes = [...needs.matchAll(/data-needs-card="(\w+)" data-owner="(\w+)" onclick="requestSentryCloseout\(this\.dataset\.needsCard, this, this\.dataset\.owner\)">Ask agent to close</g)].map((m) => [m[1], m[2]]);
  assert.deepEqual(closes, [["A1", "ops"], ["A1", "product"]]);
  assert.equal((needs.match(/requestSentryCloseout\(/g) || []).length, 2, "no closeout button without a workspace");
  for (const [code, owner] of closes) await vm.runInContext(`requestSentryCloseout(${JSON.stringify(code)}, null, ${JSON.stringify(owner)})`, ctx);
  assert.deepEqual(log.posted, [["/api/alert-close-request", { code: "A1", owner: "ops" }], ["/api/alert-close-request", { code: "A1", owner: "product" }]]);
  // A workspace that was passed but is not one sends nothing; a card's own button (no workspace) sends the code.
  for (const bad of [`""`, `undefined`, `null`, `7`]) await vm.runInContext(`requestSentryCloseout("A1", null, ${bad})`, ctx);
  assert.equal(log.posted.length, 2);
  await vm.runInContext(`requestSentryCloseout("A1")`, ctx);
  assert.deepEqual(log.posted[2], ["/api/alert-close-request", { code: "A1" }]);

  // A server that ignores ?owner= answers Product for both: the Ops alert opens nothing, never Product's card.
  const older = boot([issue("ops")], () => ({ status: 200, body: CARDS.product }));
  await vm.runInContext(`openTeamTileCard(null, "A1", "ops")`, older.ctx);
  assert.deepEqual([older.log.opened, older.log.toasts], [[], ["Card A1 is no longer available"]]);

  // An alert that names no workspace, or one that is not a team here: no card is asked for. System shows the
  // alert with no "Open card"; the quiet row opens the alert in System instead.
  for (const lost of [issue("ops", { business: undefined, business_label: "Somewhere" }), issue("nowhere")]) {
    const none = boot([lost], exactServer);
    const html = vm.runInContext(`needsYouHtml(sys)`, none.ctx);
    assert.match(html, /Request failed/);
    assert.doesNotMatch(html, /Open card|openTeamTileCard|openArchivedCard|Ask agent to close|requestSentryCloseout/);
    const row = vm.runInContext(`renderQuietPulseStrip()`, none.ctx);
    assert.match(row, /data-needs-match="[^"]+" onclick="focusSystemActiveAlerts\(this\.dataset\.needsMatch\)"/);
    assert.doesNotMatch(row, /openTeamTileCard|openArchivedCard/);
    assert.deepEqual([none.log.asked, none.log.posted], [[], []]);
  }
  assert.equal(core.alertWorkspace({ owner: "ops", business: "product" }), "ops", "an alert card's own owner comes first");
  for (const bad of [null, {}, { owner: 7 }, { business: "" }, Object.create({ owner: "ops" })]) assert.equal(core.alertWorkspace(bad), "");
});

test("A code twin stored in another spelling ('a1' beside 'A1') keeps its pill and its alert row, each with its own workspace", async () => {
  // Security round on 6f97e18: the code was checked as stored, so the lowercase twin lost its pill and its row.
  // It is read uppercased first, as the server finds a card by it; the workspace is never changed.
  const pulse = [
    { owner: "ops", state: "waiting_on_you", open_cards: 1, blocking_code: "A1", blocking_subject: "Ops twin" },
    { owner: "product", state: "waiting_on_you", open_cards: 2, blocking_code: "a1", blocking_subject: "Product twin" },
  ];
  assert.deepEqual(pulse.map((r) => { const p = core.waitingPill(r); return p && [p.owner, p.code, p.text, p.meta]; }),
    [["ops", "A1", "Ops twin", "A1"], ["product", "A1", "Product twin", "A1 +1"]]);
  assert.deepEqual(core.quietTeamRows(pulse, WORKSPACES).map((r) => [r.blockingOwner, r.blockingCode]).sort(), [["ops", "A1"], ["product", "A1"]]);
  assert.deepEqual(core.quietTeamRows([{ owner: "product", state: "moving", blocking_code: "a1" }], WORKSPACES).map((r) => [r.blockingOwner, r.blockingCode]), [["product", "A1"]]);
  const ctx = loadPwa();
  const log = [];
  Object.assign(ctx, { openArchivedCard: (code, _epoch, owner) => { log.push([code, owner]); return Promise.resolve(true); } });
  vm.runInContext(`businessPulse = ${JSON.stringify(pulse)};`, ctx);
  for (const row of pulse) {
    assert.match(teamCardsHtml(ctx, row), new RegExp(`data-code="A1" data-owner="${row.owner}"`));
    await vm.runInContext(`openPulseTeam(${JSON.stringify(row.owner)})`, ctx);
  }
  assert.deepEqual(log, [["A1", "ops"], ["A1", "product"]]);
  // Alert rows: alert cards as stored, and Incident Watch issues. One row per card, with its own workspace.
  const cards = [{ code: "A1", owner: "ops", subject: "Ops alert" }, { code: "a1", owner: "product", subject: "Product alert" }];
  assert.deepEqual(core.quietAlertRows(cards, []).map((r) => [r.owner, r.code, r.label]), [["ops", "A1", "Ops alert"], ["product", "A1", "Product alert"]]);
  const issues = cards.map((c) => ({ business: c.owner, business_label: c.owner, short_id: `${c.owner.toUpperCase()}-1`, severity_label: "urgent", steer_card_code: c.code }));
  assert.deepEqual(core.quietAlertRows(cards, issues).map((r) => [r.owner, r.code]), [["ops", "A1"], ["product", "A1"]], "an issue and its card are one row");
  vm.runInContext(`setQuietAlerts(${JSON.stringify(issues)});`, ctx);
  assert.deepEqual([...vm.runInContext(`renderQuietPulseStrip()`, ctx).matchAll(/data-code="(\w+)" data-owner="(\w+)" onclick="openTeamTileCard/g)].map((m) => [m[1], m[2]]),
    [["A1", "ops"], ["A1", "product"]]);
  // Security round on c340319: the first cut trimmed and Unicode-uppercased. The server finds a card with
  // SQLite's UPPER(code), which does neither, so a padded " a1" is another row than A1, "ß1" is not SS1 and "ſ1"
  // is not S1: none of them may become a pill or a tap. The RAW value must be the ASCII card grammar.
  const notACode =[" a1", "a1 ", "a1\n", "\ta1", "ß1", "ſ1", "ı1", "Ａ1", "a１", "K1", "a0", "abcd1", "a 1", "a1b", "1a", "", null, undefined, 7, ["a1"]];
  for (const bad of notACode) {
    const shown = JSON.stringify(bad);
    assert.equal(core.waitingPill({ owner: "ops", state: "waiting_on_you", blocking_code: bad, blocking_subject: "Not this one" }), null, shown);
    assert.deepEqual(core.quietTeamRows([{ owner: "ops", state: "moving", blocking_code: bad }], WORKSPACES).map((r) => r.blockingCode), [""], shown);
    assert.deepEqual(core.quietAlertRows([{ code: bad, owner: "ops", subject: "x" }], [{ business: "ops", short_id: "OPS-1", steer_card_code: bad }]).map((r) => r.code), ["", ""], shown);
    // Web: no pill line, no card action on the System alert, and the openers ask for nothing.
    const page = loadPwa();
    const asked = [];
    Object.assign(page, {
      relAge: () => "", safeHttpUrl: () => false, toast() {}, undoNote() {}, scheduleUndoable: (_summary, o) => o.onCommit(() => true),
      openArchivedCard: (...a) => { asked.push(a); return Promise.resolve(true); },
      fetch: async (...a) => { asked.push(a); return { ok: true, status: 200, text: async () => "{}" }; },
    });
    page.row = { owner: "ops", state: "waiting_on_you", blocking_code: bad, blocking_subject: "Not this one" };
    page.sys = { alerts: [], incident_watch: { status: "watch", active_alerts: [{ business: "ops", business_label: "Ops", issue_id: "1", short_id: "OPS-1", severity_label: "urgent", steer_card_code: bad, title: "Request failed" }] } };
    page.bad = bad;
    vm.runInContext(`lastSystemData = sys; systemSegment = "machine"; for (const r of window.SteerCore.needsYouModel(sys).rows) openSystemTiles.add(r.key);`, page);
    assert.equal(teamCardsHtml(page, page.row), "", shown);
    assert.doesNotMatch(vm.runInContext(`needsYouHtml(sys)`, page), /Open card|Ask agent to close/, shown);
    assert.equal(await vm.runInContext(`openTeamTileCard(null, bad, "ops")`, page), false, shown);
    await vm.runInContext(`requestSentryCloseout(bad, null, "ops")`, page);
    await vm.runInContext(`requestSentryCloseout(bad)`, page);
    assert.deepEqual(asked, [], shown);
  }
  // The one function all of the above read a code through.
  assert.deepEqual(["a1", "Ab7", "ZZZ99999"].map(core.storedCardCode), ["A1", "AB7", "ZZZ99999"]);
  assert.deepEqual(notACode.map(core.storedCardCode), notACode.map(() => ""));
});

test("D440 one waitingPill result decides what a pill shows AND where its tap goes, for both spellings of the state", async () => {
  // Security round on 33a4a6f: Home drew the pill for the older state `waiting`, but the tap went to the team
  // page and the line under it had no code or +N, because those two places tested `waiting_on_you` by hand.
  for (const state of ["waiting_on_you", "waiting"]) {
    const row = { owner: "product", state, active_count: 2, open_cards: 3, blocking_code: "PS2", blocking_subject: "Ship the edge cache tonight?" };
    const ctx = loadPwa();
    const log = { cards: [], pages: [] };
    Object.assign(ctx, {
      openArchivedCard: (code, _epoch, owner) => { log.cards.push([code, owner]); return Promise.resolve(true); },
      openSystemPage: (...a) => { log.pages.push(a); return Promise.resolve(); },
      focusCard: () => { throw new Error("a pill never opens by code alone"); },
    });
    vm.runInContext(`businessPulse = ${JSON.stringify([row])};`, ctx);
    const pill = core.waitingPill(row);
    assert.deepEqual([pill.text, pill.meta, pill.owner], ["Ship the edge cache tonight?", "PS2 +2", "product"], state);
    assert.match(vm.runInContext(`pulseBadge(${JSON.stringify(row)})`, ctx), /class="pulse-badge is-waiting is-alert"[^>]*>Ship the edge cache tonight\?</, state);
    assert.equal(core.pulseSummaryLine(row), "PS2 +2 · 2 agents", `${state}: the line under the pill carries the code and the count`);
    await vm.runInContext(`openPulseTeam("product")`, ctx);
    assert.deepEqual([log.cards, log.pages], [[["PS2", "product"]], []], `${state}: the row with a pill opens its card, not the team page`);
  }
  // And the other way round: no pill, no card jump. A code the clients cannot open draws no pill either.
  for (const row of [{ owner: "product", state: "moving", blocking_code: "PS2" }, { owner: "product", state: "waiting_on_you", blocking_code: "ABCD01" }]) {
    const ctx = loadPwa();
    const log = { cards: [], pages: [] };
    Object.assign(ctx, { openArchivedCard: (...a) => { log.cards.push(a); return Promise.resolve(true); }, openSystemPage: (...a) => { log.pages.push(a); return Promise.resolve(); } });
    vm.runInContext(`businessPulse = ${JSON.stringify([row])};`, ctx);
    assert.equal(core.waitingPill(row), null);
    assert.doesNotMatch(vm.runInContext(`pulseBadge(${JSON.stringify(row)})`, ctx), /is-waiting/);
    assert.equal(teamCardsHtml(ctx, row), "");
    await vm.runInContext(`openPulseTeam("product")`, ctx);
    assert.deepEqual([log.cards.length, log.pages.length], [0, 1]);
  }
});

test("Live Teams rows count agent panes as agents and omit card-churn new/done counters", () => {
  assert.equal(core.pulseSummaryLine(PULSE[0]), "1 agent");
  assert.equal(core.pulseSummaryLine(PULSE[1]), "2 agents");
  assert.equal(core.pulseSummaryLine({ owner: "ops", state: "caught_up", opened_today: 9, resolved_today: 9 }), "");
  for (const row of core.quietTeamRows(PULSE, WORKSPACES)) {
    assert.doesNotMatch(row.line, /working|waiting|opened|resolved|\bnew\b|\bdone\b|No updates reported/i);
  }
});

test("Fleet strip and Live Teams rows use the same agent noun, over the roster", () => {
  const fleet = [
    { owner: "ops", name: "ops-a", state: "working" },
    { owner: "ops", name: "ops-b", state: "working" },
    { owner: "product", name: "product-a", state: "blocked" },
  ];
  assert.equal(core.fleetStripSummary({ fleet }), "2 teams · 2 agents · 1 blocked");
  const { teams, activeCount } = core.fleetByTeam(fleet, [], {});
  const ops = teams.find((t) => t.owner === "ops");
  assert.deepEqual([ops.working, ops.roster, ops.line], [2, 2, "2 of 2 agents · working"]);
  assert.equal(teams.find((t) => t.owner === "product").line, "0 of 1 agent · stalled");
  assert.equal(activeCount, 1, "Teams · N active counts teams with a working agent");
  // The roster is the server's count when it sends one; a working count is never above it.
  const [row] = core.fleetByTeam([], [{ owner: "ops", status: "working", active_count: 1, roster_count: 5 }], {}).teams;
  assert.equal(row.line, "1 of 5 agents · working");
  assert.equal(core.fleetByTeam([], [{ owner: "ops", status: "working", active_count: 3, roster_count: 1 }], {}).teams[0].line, "3 of 3 agents · working");
  for (const t of teams) assert.doesNotMatch(t.line, /\d+ working|\d+ active/, "never 'N working' or a bare 'N active'");
});

test("PWA Home: one screen, one 'working' (the Agents shortcut), matching Fleet › Agents", () => {
  const ctx = loadPwa();
  const html = ctx.renderQuietPulseStrip();
  const line = html.match(/<span class="quiet-line">([^<]*)<\/span>/)[1];
  assert.equal(line, "1 parked · 47 done today", "caught up: today only; teams active folds behind the chevron");
  assert.match(html, /<span class="pulse-summary" title="1 agent">1 agent<\/span>/);
  assert.match(html, /<span class="pulse-summary" title="2 agents">2 agents<\/span>/);
  assert.doesNotMatch(html, /23 new|23 done|16 new|17 done|No updates reported/);
  // "working" appears only as a team's status word (its badge), never as a count; nothing here waits.
  assert.equal((html.match(/<span class="pulse-badge">working<\/span>/g) || []).length, 2);
  assert.doesNotMatch(html.replace(/<span class="pulse-badge">working<\/span>/g, ""), /\bworking\b|\bwaiting\b/i);
  assert.doesNotMatch(html, /\d+ working|btn-catchup|Catch me up/, "no request count and no Catch me up on the strip");
  // A quiet team with only opened_today / resolved_today omits the summary span completely
  vm.runInContext(`businessPulse = [{ owner: "ops", state: "caught_up", opened_today: 8, resolved_today: 8 }];`, ctx);
  const quietHtml = ctx.renderQuietPulseStrip();
  assert.doesNotMatch(quietHtml, /pulse-summary|8 new|8 done|No updates reported/);
  const c = ctx.activityCounts();
  assert.deepEqual([c.working, c.parked, c.snoozed, c.later], [9, 1, 1, 2], "Later = parked + snoozed");
  // The Home shortcut says only work in flight (Later is the You door's count, never repeated under the deck).
  assert.equal(core.workingPillLabel(c), "9 working");
  assert.equal(core.youDoorState(c).count, 2);
});

test("Request surfaces say Working, never 'Waiting on' (that word is the team's 'waiting on you' chip)", () => {
  const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");
  assert.match(read("static/js/teams.js"), /<span>In flight<\/span>/, "Agents' rows say In flight, never 'Waiting on'");
  assert.doesNotMatch(read("static/js/activity.js"), /`Waiting on /);
  assert.match(read("static/js/detail.js"), />Hide from Working<\/button>/);
  assert.match(read("herdr/steer/mods/steer/cards.js"), /title: "Working with agents"/);
  for (const f of ["static/js/api.js", "herdr/steer/mods/steer/main.js"]) assert.doesNotMatch(read(f), /catch you up on \$\{n\} waiting/);
});
