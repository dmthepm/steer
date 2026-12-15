// D460: Activity › Later owns no row styling. Each list is a .wait-group card and each row is assembled from the
// deck card's meta row, History's 2-line title and Working's head + foot, so Later can never drift from them again.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const WS = [
  { id: "ops", label: "Ops", letter: "O", kind: "system", pulse: false },
  { id: "product", label: "Product", letter: "P", kind: "workspace", pulse: true },
];

function el(id) {
  return { id, innerHTML: "", textContent: "", hidden: false, dataset: {}, style: {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, querySelectorAll: () => [], setAttribute() {} };
}

function load() {
  const els = new Map();
  const labels = Object.fromEntries(WS.map((w) => [w.id, w.label]));
  const ctx = {
    console, URL, JSON, Intl, Date, Math, Promise, Set, Map,
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    document: { getElementById: (id) => els.get(id) || els.set(id, el(id)).get(id), querySelector: () => null, querySelectorAll: () => [], addEventListener() {} },
    WORKSPACE_LIST: WS, WORKSPACE_ENRICHMENT: {}, OWNER_LABELS: labels, pulseTeams: {},
    ownerName: (o) => labels[o] || o,
    parkedActionItems: [], waitingItems: [], snoozedItems: [], allItems: [], activeOwner: "all", sortDir: "newest",
    DUMP_SUBJECT_SENTINEL: "operator-dump",
  };
  vm.createContext(ctx);
  for (const f of ["owner_chip.js", "ui_helpers.js", "deck.js", "activity.js"]) vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  ctx.relAge = () => "2h ago";
  ctx.formatWakeTime = () => "Fri 8:00 AM";
  const paint = (parked, snoozed) => {
    ctx.__p = parked; ctx.__s = snoozed;
    vm.runInContext("parkedActionItems = __p; snoozedItems = __s; renderParkedActionsDrawer(); renderSnoozedList();", ctx);
    return { actions: els.get("actionsList").innerHTML, snoozed: els.get("snoozedList").innerHTML };
  };
  return { ctx, els, paint };
}

const action = (extra = {}) => ({
  code: "PS5", kind: "action", owner: "product", subject: "Create API token for issue tracker", created_at: "2026-01-01T00:00:00Z",
  action_meta: { hint: "~60s", steps: ["a", "b", "c"] }, ...extra,
});
const rows = (html) => html.split('<div class="drawer-item').slice(1);
const RETIRED = ["act-list", "act-row-main", "act-row-sub", "act-kind-badge", "act-move-btn", "btn-wake", "drawer-row-right", "act-owner"];

test("a parked action is the deck meta row, History's title and Working's foot", () => {
  const { paint, els } = load();
  const long = "Unblock the order sync before the morning batch runs, then confirm the queue has drained and the webhook is back";
  const [row] = rows(paint([action({ subject: long })], []).actions);
  assert.match(row, /^ tappable wait-row" id="parked-action-PS5" data-card-code="PS5" onclick="openDetail\(this\.dataset\.cardCode\)">/);
  assert.match(row, /<div class="action-meta">\s*<div class="card-tags"><span class="owner-label">Product<\/span><span class="tag-pair"><span class="action-kind-pill">Action<\/span><span class="action-hint-pill">~60s<\/span><\/span><\/div>\s*<span class="age">2h ago<\/span>/);
  assert.ok(/<div class="wait-head"><button class="row-open" type="button" data-card-code="[A-Z0-9]+" onclick="event\.stopPropagation\(\);openDetail\(this\.dataset\.cardCode\)"><span class="hist-title">/.test(row) && row.includes(`<span class="hist-title">${long}</span></button><svg class="row-chev"`), "the whole title, never cut for the button");
  assert.match(row, /<div class="wait-you"><span class="wait-you-k">3 steps<\/span><\/div>/);
  assert.match(row, /<button class="btn-wait-nudge" type="button" data-card-code="PS5" onclick="event\.stopPropagation\(\);parkActionCard\(this\.dataset\.cardCode, false\)">Move to deck<\/button>/);
  assert.equal(els.get("actionsSection").hidden, false);
  assert.equal(els.get("actionsCount").textContent, "1");
});

test("a snoozed card keeps its kind tag, says when it wakes, and wakes from the same pill", () => {
  const { paint, els } = load();
  const snz = (code, kind, extra = {}) => ({ code, kind, owner: "ops", subject: `${kind} card`, created_at: "2026-01-01T00:00:00Z", snoozed_until: "2026-01-02T16:00:00Z", ...extra });
  // An alert is stored as a notice that carries alert_meta (the items table has no "alert" kind).
  const alert = (code, meta) => snz(code, "notice", { alert_meta: { alert_key: "sentry:SHOP-WEB-6", ...meta } });
  const out = rows(paint([], [snz("OS1", "question"), snz("OS2", "notice"), alert("OS3", { severity: "urgent" }),
    snz("OS4", "action", { action_meta: { hint: "5 min" } }), alert("OS5", { severity: "watch" }),
    alert("OS6", { severity: "resolved" }), alert("OS7", {})]).snoozed);
  assert.equal(out.length, 7);
  const tags = out.map((r) => r.match(/<div class="card-tags">(.*?)<\/div>\s*<span class="age">/s)[1].replace(/^<span class="owner-label owner-chip is-system">.*?<\/span>/s, ""));
  assert.deepEqual(tags, [
    "",
    '<span class="notice-pill">FYI</span>',
    '<span class="alert-sev-badge is-urgent" role="img" aria-label="Urgent alert" title="Urgent alert">Urgent</span>',
    '<span class="tag-pair"><span class="action-kind-pill">Action</span><span class="action-hint-pill">5 min</span></span>',
    '<span class="alert-sev-badge is-watch" role="img" aria-label="Watch alert" title="Watch alert">Watch</span>',
    '<span class="alert-sev-badge is-resolved" role="img" aria-label="Resolved alert" title="Resolved alert">Resolved</span>',
    '<span class="alert-sev-badge is-watch" role="img" aria-label="Watch alert" title="Watch alert">Watch</span>',
  ], "a Decision shows its owner only, and an alert its one severity tag (never FYI), as on the deck");
  // HS588: the neutral ALERT pill is gone from every surface, and its style with it.
  for (const f of ["static/js/activity.js", "static/js/deck.js", "static/js/detail.js", "static/css/components.css"]) {
    assert.doesNotMatch(read(f), /alert-kind-pill/, `${f} still knows the ALERT pill`);
  }
  assert.match(out[0], /^ tappable wait-row" id="snoozed-OS1" data-card-code="OS1"/);
  assert.match(out[0], /<div class="wait-you"><span class="wait-you-k">Wakes Fri 8:00 AM<\/span><\/div>/);
  assert.match(out[0], /<button class="btn-wait-nudge" type="button" data-card-code="OS1" onclick="event\.stopPropagation\(\);unsnoozeCard\(this\.dataset\.cardCode\)">Wake<\/button>/);
  assert.equal(els.get("snoozedCount").textContent, "7");
  assert.equal(els.get("actionsSection").hidden, true, "an empty bucket hides its section");
});

test("rows degrade cleanly: no steps, no hint, no subject, no date, hostile text", () => {
  const { paint } = load();
  const bare = rows(paint([action({ code: "PS6", subject: "", body: "Body stands in", created_at: null, action_meta: null })], []).actions)[0];
  assert.match(bare, /<span class="tag-pair"><span class="action-kind-pill">Action<\/span><\/span><\/div>\s*<\/div>/, "no hint pill and no age");
  assert.doesNotMatch(bare, /class="age"|action-hint-pill|wait-you-k/);
  assert.match(bare, /<button class="row-open" type="button"[^>]*><span class="hist-title">Body stands in<\/span><\/button>/, "the title is the keyboard-reachable drill-in");
  assert.match(bare, /<div class="wait-you"><\/div>\s*<button class="btn-wait-nudge"/, "the pill keeps its place on the right");
  const evil = rows(paint([action({ subject: '<img src=x onerror="1">', action_meta: { hint: "<b>now</b>", steps: [] } })], []).actions)[0];
  assert.doesNotMatch(evil, /<img|<b>/);
  assert.match(evil, /&lt;img src=x onerror=&quot;1&quot;&gt;/);
  assert.match(evil, /<span class="action-hint-pill">&lt;b&gt;now&lt;\/b&gt;<\/span>/);
});

test("Later has no row, badge or button style of its own", () => {
  const { paint } = load();
  const html = Object.values(paint([action()], [{ code: "OS1", kind: "question", owner: "ops", subject: "nap", snoozed_until: "2026-01-02T16:00:00Z" }])).join("");
  const css = read("static/css/components.css"), page = read("static/index.html"), js = read("static/js/activity.js");
  for (const cls of RETIRED) {
    assert.doesNotMatch(html, new RegExp(`class="[^"]*\\b${cls}\\b`), `${cls} in a rendered row`);
    assert.doesNotMatch(css, new RegExp(`\\.${cls}\\b`), `${cls} still styled`);
    assert.doesNotMatch(page + js, new RegExp(`\\b${cls}\\b`), `${cls} still referenced`);
  }
  // Both lists are the card Working and History use, and the one layout rule seats History's title in Working's head.
  assert.match(page, /<div class="wait-group" id="actionsList"><\/div>/);
  assert.match(page, /<div class="wait-group" id="snoozedList"><\/div>/);
  assert.match(css, /\.wait-head \.hist-title \{ flex: 1; min-width: 0; \}/);
  // A hidden My Actions section must not push a Snoozed-only list 6px below where every other pane starts.
  assert.match(css, /\.act-section:not\(\[hidden\]\) \+ \.act-section \{ margin-top: var\(--space-sec-top\); \}/);
  assert.doesNotMatch(css, /^\.act-section \+ \.act-section/m);
  // The pill both rows borrow is a 30px control with a 44px hit area and a visible focus ring.
  assert.match(css, /\.btn-wait-nudge \{\s*position: relative; min-height: 30px;/);
  assert.match(css, /\.btn-wait-nudge::before \{ content: ""; position: absolute; inset: -7px -4px; \}/);
  assert.match(css, /\.btn-wait-nudge:focus-visible \{ outline: 2px solid var\(--approve\); outline-offset: 2px; \}/);
  // Dither marks are squares; the My Actions dot is one of them.
  assert.match(css, /html\[data-theme="dither"\] \.actions-dot,/);
});
