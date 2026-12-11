// Card meta row (D436 FYI, D437 Action): the age must never wrap alone, and the FYI ack is a card button.
// The bug: the age was a wrapping flex item pinned right with `margin-left: auto`. When the tags filled the
// line (a System chip + model badge beside the FYI ack button, or an Action card's oversized owner chip +
// hint pill) the age dropped onto a second line and left a hole in the top-right corner. These tests pin
// the structure that makes that impossible on all four primitives: tags wrap inside `.card-tags`, and the
// age is that group's sibling in a row that never wraps.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const WORKSPACES = [{ id: "ops", label: "System", kind: "system" }, { id: "product", label: "Product" }];
const LABELS = { ops: "System", product: "Product" };

function renderDeckHtml(items) {
  const deck = { id: "deck", innerHTML: "", style: {}, dataset: {}, classList: { add() {}, remove() {}, contains: () => false, toggle() {} } };
  const ctx = {
    console, URL, JSON, Intl, Date, Math, Set, Map, encodeURIComponent, Promise,
    navigator: {},
    window: { SteerCore: core, addEventListener() {}, innerWidth: 390 },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: {
      getElementById: (id) => (id === "deck" ? deck : null),
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    WORKSPACE_LIST: WORKSPACES,
    WORKSPACE_ENRICHMENT: {},
    OWNER_LABELS: LABELS,
    ownerName: (o) => LABELS[o] || o,
    allItems: items,
    parkedActionItems: [],
    waitingItems: [],
    snoozedItems: [],
    recentItems: [],
    activeOwner: "all",
    sortDir: "newest",
    newlyArrivedCodes: new Set(),
    activeDetailItem: null,
    lastSystemData: { routines: [{ id: "release-notes", owner: "ops", mode: "routine", enabled: true, status: "done" }] },
    _routineFromSystem: (owner, id) => owner === "ops" && id === "release-notes",
    updateHeaderStatus() {},
    reconcileActiveOwner: () => false,
    renderFilters() {},
    syncReplyDock() {},
  };
  vm.createContext(ctx);
  for (const f of ["static/js/owner_chip.js", "static/js/ui_helpers.js", "static/js/deck.js"]) {
    vm.runInContext(read(f), ctx, { filename: path.basename(f) });
  }
  ctx.renderDeck();
  return deck.innerHTML;
}

const cardBlock = (html, code) => html.split(`id="card-${code}"`)[1].split("</article>")[0];

/** Declarations of one top-level `selector { ... }` rule in components.css (comments stripped). */
const CSS = read("static/css/components.css").replace(/\/\*[\s\S]*?\*\//g, "");
function rule(selector) {
  const esc = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const m = CSS.match(new RegExp(`(?:^|\\n)${esc} \\{([^}]*)\\}`));
  assert.ok(m, `components.css has a top-level ${selector} rule`);
  return m[1].replace(/\s+/g, " ").trim();
}

// The widest realistic row on every primitive: System chip + model badge + playbook + kind + extras.
const NOW = new Date().toISOString();
const WIDE = { owner: "ops", urgency: "normal", provider: "claude", model: "claude-opus-5-5", created_at: NOW,
  revision_count: 3, routine_id: "release-notes", routine_ref: { owner: "ops", id: "release-notes" } };
const ITEMS = [
  { ...WIDE, id: 1, code: "S1", kind: "notice", subject: "Product's rail shows only 'Now': its Steer is too old", body: "Product is busy." },
  { ...WIDE, id: 2, code: "S2", kind: "action", subject: "One admin login for every team", body: "",
    action_meta: { unblocks: "No more stray password prompts.", hint: "~2 min · phone or workstation", steps: ["Open settings", "Approve"] } },
  { ...WIDE, id: 3, code: "S3", kind: "question", urgency: "urgent", subject: "Ship tonight?", body: "Benchmarks are in.",
    options: [{ key: "A", label: "Ship", recommended: true }, { key: "B", label: "Hold" }] },
  { ...WIDE, id: 4, code: "S4", kind: "notice", subject: "Elevated 502 rate", body: "Retries succeeded.",
    alert_meta: { alert_key: "demo:502", severity: "urgent", events: 14, users: 3, source: "sentry" } },
  { id: 5, code: "P5", owner: "product", kind: "notice", urgency: "normal", subject: "", body: "Backups verified.", created_at: NOW },
];
const ROWS = { S1: "notice-top", S2: "action-meta", S3: "meta", S4: "alert-meta", P5: "notice-top" };

test("every card head: tags are grouped in .card-tags and the age is their sibling", () => {
  const html = renderDeckHtml(ITEMS);
  for (const [code, rowClass] of Object.entries(ROWS)) {
    const card = cardBlock(html, code);
    const open = card.indexOf(`<div class="${rowClass}">`);
    assert.ok(open > -1, `${code}: has a .${rowClass} row`);
    const row = card.slice(open);
    const tagsOpen = row.indexOf('<div class="card-tags">');
    const tagsClose = row.indexOf("</div>", tagsOpen);
    const age = row.indexOf('<span class="age">');
    assert.equal(tagsOpen, row.indexOf("<div", 1), `${code}: the tags group is the row's first child`);
    assert.ok(age > tagsClose, `${code}: the age sits after the tags group, not inside it`);
    assert.match(row.slice(tagsClose, age), /^<\/div>\s*$/, `${code}: nothing sits between the tags group and the age`);
    assert.equal(card.split('<span class="age">').length, 2, `${code}: exactly one age`);
    assert.match(row.slice(tagsOpen, tagsClose), /class="owner-label/, `${code}: the owner is a tag`);
  }

  const tagsOf = (code) => cardBlock(html, code).split('<div class="card-tags">')[1].split('<span class="age">')[0];
  assert.match(tagsOf("S1"), /owner-chip is-system[\s\S]*prov-word">Opus 5\.5<[\s\S]*pb-tag is-live[\s\S]*notice-pill">FYI<[\s\S]*rev-pill">Updated 3×</);
  // A kind tag and its qualifier wrap as one phrase: ACTION + hint. An alert has one tag, its severity (HS588).
  assert.match(tagsOf("S2"), /owner-chip is-system[\s\S]*prov-word">Opus 5\.5<[\s\S]*<span class="tag-pair"><span class="action-kind-pill">Action<\/span><span class="action-hint-pill">~2 min · phone or workstation<\/span><\/span>/);
  assert.match(tagsOf("S3"), /owner-chip is-system[\s\S]*badge-urgent">Urgent<[\s\S]*rev-pill/);
  assert.match(tagsOf("S4"), /owner-chip is-system[\s\S]*<span class="alert-sev-badge is-urgent" role="img" aria-label="Urgent alert" title="Urgent alert">Urgent<\/span>\s*<\/div>\s*$/);
  assert.doesNotMatch(tagsOf("S4"), /alert-kind-pill|>Alert</);
});

test("slim FYI card: meta row, then summary, then ack; never a column beside the button", () => {
  const html = renderDeckHtml(ITEMS);
  for (const code of ["S1", "P5"]) {
    const card = cardBlock(html, code);
    assert.doesNotMatch(card, /notice-main/, `${code}: no side column wraps the meta row`);
    const top = card.indexOf('<div class="notice-top">');
    const text = card.indexOf('<p class="notice-text">');
    const ack = card.indexOf('<button class="btn-ack"');
    assert.ok(top > -1 && top < text && text < ack, `${code}: meta row, then summary, then ack`);
    assert.doesNotMatch(card.slice(top, text), /btn-ack/, `${code}: the ack button is not in the meta row`);
  }
  assert.match(cardBlock(html, "S1"), /<button class="btn-ack" type="button"[^>]*decide\('S1','ack'\)[^>]*>✓ Got it<\/button>/);
});

test("meta row CSS: the row holding the age never wraps, the tags do, the age is pinned", () => {
  const tags = rule(".card-tags");
  assert.match(tags, /flex: 1;/);
  assert.match(tags, /min-width: 0;/);
  assert.match(tags, /flex-wrap: wrap;/, "long tag sets wrap beneath themselves");

  const pair = rule(".tag-pair");
  assert.match(pair, /display: inline-flex;/);
  assert.match(pair, /max-width: 100%;/);
  assert.match(pair, /min-width: 0;/);

  for (const sel of [".meta", ".notice-top", ".alert-meta", ".action-meta"]) {
    const row = rule(sel);
    assert.match(row, /display: flex;/, sel);
    assert.match(row, /align-items: flex-start;/, `${sel}: the age stays on the first line`);
    assert.doesNotMatch(row, /flex-wrap/, `${sel}: the row holding the age never wraps`);
    assert.match(row, /font-weight: 600;/, `${sel}: one meta type scale`);
  }
  // The Action row once inherited the card's 16px, which is what pushed its hint and age to line two.
  assert.match(rule(".action-meta"), /font-size: 12px;/);
  assert.match(rule(".meta"), /font-size: 12px;/);
  assert.match(rule(".alert-meta"), /font-size: 12px;/);

  const age = rule(".age");
  assert.match(age, /margin-left: auto;/);
  assert.match(age, /white-space: nowrap;/);
  assert.match(age, /flex-shrink: 0;/);
  assert.match(age, /font-variant-numeric: lining-nums tabular-nums;/);

  // The owner is the one operator-named tag (32 characters at most): bounded to the tags' space, ellipsized
  // there, so it cannot paint across the age. tests/test_card_head_layout.mjs measures it in a browser.
  const owner = rule(".card-tags > .owner-label");
  assert.match(owner, /flex: 0 1 auto;/, "the owner shrinks");
  assert.match(owner, /min-width: 0;/);
  assert.match(owner, /max-width: 100%;/);
  assert.match(owner, /overflow: hidden;/);
  assert.match(owner, /text-overflow: ellipsis;/);
  assert.match(rule(".owner-label"), /white-space: nowrap;/);
  // A flex container never draws the ellipsis for its own text, so the System chip is a block in the card head.
  assert.match(rule(".card-tags > .owner-chip.is-system"), /display: block;/);

  // On the feed card the hint may use the whole line it wraps onto and ellipsizes past it. The base rule is
  // Detail's documented sizing (docs/DESIGN.md: nowrap, flex-shrink: 0) and stays as it was.
  const hint = rule(".action-hint-pill");
  assert.match(hint, /white-space: nowrap; flex-shrink: 0;/);
  assert.match(hint, /max-width: 180px;/);
  assert.match(hint, /text-overflow: ellipsis;/);
  const feedHint = rule(".card-tags .action-hint-pill");
  assert.match(feedHint, /flex-shrink: 1;/);
  assert.match(feedHint, /min-width: 0;/);
  assert.match(feedHint, /max-width: 100%;/);
  assert.doesNotMatch(read("static/js/detail.js"), /card-tags/, "Detail renders no .card-tags, so the feed sizing cannot reach it");

  const notice = rule(".card.is-notice");
  assert.match(notice, /display: grid;/);
  assert.match(notice, /grid-template-columns: minmax\(0, 1fr\) auto;/, "summary column shrinks, ack column hugs the button");
  assert.match(rule(".notice-top"), /grid-column: 1 \/ -1;/, "the FYI meta row is not squeezed beside the ack button");
});

test("FYI ack button: squared token-only control with a 44px hit area and a reduced-motion fallback", () => {
  const btn = rule(".btn-ack");
  assert.match(btn, /border-radius: var\(--r-btn\);/, "a card button, not a 999px chip");
  assert.match(btn, /border: 1px solid var\(--border\);/);
  assert.match(btn, /background: var\(--surface\);/);
  assert.match(btn, /color: var\(--ink\);/);
  assert.doesNotMatch(btn, /#[0-9a-fA-F]{3,8}\b|rgba?\(/, "tokens only, no raw colour");
  assert.match(btn, /position: relative;/);

  const minH = Number(btn.match(/min-height: (\d+)px;/)[1]);
  const slop = rule(".btn-ack::before").match(/inset: -(\d+)px/);
  assert.ok(minH >= 40, "visible height");
  assert.ok(slop && minH + 2 * Number(slop[1]) >= 44, "hit area reaches 44px");

  // Pressed = ink inversion (docs/DESIGN.md), the same in every theme; never the theme's approve hue.
  const pressed = rule(".btn-ack:active");
  assert.match(pressed, /background: var\(--ink\);/);
  assert.match(pressed, /border-color: var\(--ink\);/);
  assert.match(pressed, /color: var\(--bg\);/);
  assert.doesNotMatch(pressed, /approve/);

  // No theme re-skins it with a literal (the Kyoto glow is gone).
  assert.doesNotMatch(CSS, /html\[data-theme="[a-z]+"\] \.btn-ack\b/);
  const reduced = [...CSS.matchAll(/@media \(prefers-reduced-motion: reduce\) \{((?:[^{}]*\{[^{}]*\})*)\s*\}/g)].map((m) => m[1]).join("\n");
  assert.match(reduced, /\.btn-ack \{ transition: none; \}/);
  assert.match(reduced, /\.btn-ack:active \{ transform: none; \}/);
});

test("Action card boxes share the option corner token", () => {
  for (const sel of [".action-unblocks", ".action-feed-more"]) {
    assert.match(rule(sel), /border-radius: var\(--r-opt\);/, sel);
  }
});
