// PWA: one Quick-Steer strip from SteerCore with 12px mono intent shapes, the calm Thread meta line, quiet
// provider marks in Working, and the 12s Undo bar whose Refine… undoes first and then raises the card's
// composer with Claude | Codex | Gemini | All 3.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

function fakeNode(tag) {
  const n = {
    tag, className: "", textContent: "", type: "", disabled: false, children: [], attrs: {}, html: "", style: { setProperty() {} },
    classList: { set: new Set(), add(...c) { c.forEach((x) => this.set.add(x)); }, remove(...c) { c.forEach((x) => this.set.delete(x)); }, contains(c) { return this.set.has(c); } },
    appendChild(c) { this.children.push(c); return c; },
    replaceChildren() { this.children = []; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    insertAdjacentHTML(where, h) { this.html = h + this.html; },
  };
  return n;
}

const GEMINI_DRAFT = {
  code: "DS1", owner: "product", provider: "gemini", status: "open", options: [{ key: "A", label: "Redis", recommended: true }],
};
const STAGE1 = {
  code: "DS2", owner: "product", provider: "claude", parent_code: "DS1", status: "open", options: [{ key: "A", label: "Keep Redis" }],
  thread: [
    { code: "DS1", kind: "card", subject: "Pick a cache", provider: "gemini", has_options: true, state: "answered",
      reply: "2nd opinion (Claude)", decision_intent: "second_opinion", target_provider: "claude",
      created_at: "2026-12-08T16:10:00Z", resolved_at: "2026-12-08T16:12:00Z" },
    { code: "DS2", kind: "card", subject: "Keep Redis, add TTLs", provider: "claude", parent_code: "DS1",
      created_at: "2026-12-08T16:14:00Z" },
  ],
};

function load(extra = {}) {
  const toastEl = fakeNode("div");
  const log = { decides: [], undos: [], opened: [], composer: [], toasts: [] };
  const ctx = {
    console, URL, JSON, Intl, Date, Math, Promise, Set, Map, setTimeout: () => 0, clearTimeout() {},
    CSS: { escape: (s) => String(s) },
    window: { SteerCore: core, addEventListener() {} },
    navigator: { onLine: true },
    localStorage: { getItem: () => null, setItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: {
      getElementById: (id) => (id === "toast" ? toastEl : null), createElement: fakeNode,
      querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
    },
    OWNER_LABELS: { product: "Product" }, OWNER_NAME: "Operator", ownerName: (o) => ({ product: "Product" }[o] || o),
    allItems: [GEMINI_DRAFT, STAGE1], parkedActionItems: [], snoozedItems: [], activeDetailItem: null,
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/, DUMP_SUBJECT_SENTINEL: "operator-dump", UNDO_WINDOW_MS: 12000, UNDO_WINDOW_SECONDS: 12,
    captureTap() {}, triggerHaptic() {},
    toast: (m) => log.toasts.push(m),
    ...extra,
  };
  vm.createContext(ctx);
  for (const f of ["ui_helpers.js", "undo.js", "deck.js", "message_team.js", "context_composer.js"]) {
    vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  }
  ctx.decide = async (...args) => { log.decides.push(args); };
  return { ctx, log, toastEl };
}

test("the strip comes from SteerCore: data-qsteer chips with mono shapes, no inline onclick", () => {
  const { ctx } = load();
  const s0 = ctx.renderQuickSteerRow(GEMINI_DRAFT, false);
  assert.deepEqual([...s0.matchAll(/data-qsteer="([a-z-]+)"/g)].map((m) => m[1]), ["fresh", "visual", "second", "option-note"]);
  assert.doesNotMatch(s0, /onclick=/);
  assert.equal((s0.match(/class="intent-g"/g) || []).length, 4, "every chip leads with its 12px shape");
  assert.doesNotMatch(s0, /↻/, "the arc shape replaces the font glyph");
  const s1 = ctx.renderQuickSteerRow(STAGE1, true);
  assert.match(s1, /data-qsteer="stress"[^>]*data-qsteer-detail>.*Stress-test<\/button>/s, "Stage 1 replaces slot 3 in place");
  assert.doesNotMatch(s1, /2nd opinion/);
  const deck = read("static/js/deck.js");
  for (const gone of ["Have another strong model weigh in", "showVisualQuickSteer", "quickSteer(event"]) {
    assert.ok(!deck.includes(gone), `duplicated chip string removed: ${gone}`);
  }
});

test("a review chip posts intent + the default target, with no prompt of its own", () => {
  const { ctx, log } = load();
  ctx.runQuickSteer({}, "DS2", "stress", true);
  assert.deepEqual(JSON.parse(JSON.stringify(log.decides[0])), ["DS2", "steer", "", [], [], { intent: "stress_test", target_provider: "codex" }]);
  ctx.runQuickSteer({}, "DS1", "fresh", false);
  assert.equal(log.decides[1][5].intent, "freshness");
  assert.match(log.decides[1][2], /^Still fresh\?/);
});

test("Undo bar: shape-led copy, Refine… before Undo, one tap settles both", async () => {
  const calls = [];
  const { ctx, toastEl } = load({
    undoServerDecision: async (...a) => { calls.push(["undo", ...a]); return true; },
  });
  ctx.refineReviewDecision = async (...a) => { calls.push(["refine", ...a]); };
  ctx.showDecisionUndo("DS1", GEMINI_DRAFT, { decision_id: "d1", target_provider: "claude" }, null, "Steer sent", { intent: "second_opinion" });
  const [msg, alt, undo] = toastEl.children;
  assert.equal(msg.textContent, "2nd opinion from Claude…");
  assert.match(msg.html, /^<svg class="intent-g"[^>]*aria-hidden="true"><circle cx="8.75"/);
  assert.equal(alt.className, "toast-alt");
  assert.equal(alt.textContent, "Refine…");
  assert.equal(alt.attrs["aria-label"], "Refine: 2nd opinion from Claude…");
  assert.equal(undo.textContent, "Undo");
  alt.onclick();
  alt.onclick();
  undo.onclick();
  await Promise.resolve();
  assert.deepEqual(calls.map((c) => c[0]), ["refine"], "double taps and a late Undo are ignored once settled");
  assert.ok(alt.disabled && undo.disabled);
  assert.deepEqual(calls[0].slice(1), ["DS1", GEMINI_DRAFT, "d1", "second_opinion", "claude"]);

  ctx.showDecisionUndo("DS2", STAGE1, { decision_id: "d2", target_provider: "codex" }, null, "Steer sent", { intent: "stress_test" });
  assert.equal(toastEl.children[0].textContent, "Stress-test from Codex…");
  ctx.showDecisionUndo("DS2", STAGE1, { decision_id: "d3" }, null, "Steer sent", { intent: "visual" });
  assert.equal(toastEl.children[0].textContent, "Visual requested from Product");
  assert.equal(toastEl.children.length, 3, "no Refine… outside reviews");
  ctx.showDecisionUndo("DS2", STAGE1, { decision_id: "d4" }, null, "Replied A", { intent: "decision" });
  assert.equal(toastEl.children[0].html, "", "Chose A keeps the key letter as its glyph");
});

test("Refine… undoes first, then opens the card's review composer; guarded until settled", async () => {
  const order = [];
  let release;
  const gate = new Promise((r) => { release = r; });
  const { ctx } = load({
    undoServerDecision: async () => { order.push("undo"); await gate; return true; },
    openArchivedCard: async (code) => { order.push(`open:${code}`); return true; },
  });
  ctx.openContextComposer = (ref, opts) => { order.push(["compose", ref, opts]); return true; };
  const first = ctx.refineReviewDecision("DS1", GEMINI_DRAFT, "d1", "second_opinion", "claude");
  const second = await ctx.refineReviewDecision("DS1", GEMINI_DRAFT, "d1", "second_opinion", "claude");
  assert.equal(second, false, "a second Refine… while the first is in flight is ignored");
  release();
  assert.equal(await first, true);
  assert.deepEqual(JSON.parse(JSON.stringify(order)), ["undo", "open:DS1", ["compose", { kind: "card", id: "DS1" },
    { owner: "product", label: "DS1 · 2nd opinion", starters: [], review: { intent: "second_opinion", provider: "claude" } }]]);
  assert.equal(vm.runInContext("refineBusy.size", ctx), 0);
  // A failed undo (already sent) never opens anything.
  const { ctx: c2 } = load({ undoServerDecision: async () => false, openArchivedCard: async () => { throw new Error("no"); } });
  assert.equal(await c2.refineReviewDecision("DS1", GEMINI_DRAFT, "d1", "second_opinion", "claude"), false);
});

test("review composer: Claude | Codex | Gemini | All 3, default outlined; a chip posts its target + note", async () => {
  const { ctx, log } = load();
  const st = { ref: { kind: "card", id: "DS2" }, owner: "product", label: "DS2 · Stress-test", review: ctx._ctxReview({ kind: "card", id: "DS2" }, { intent: "stress_test", provider: "codex" }) };
  const chips = ctx._ctxChipsHtml(st);
  assert.deepEqual([...chips.matchAll(/data-ctx-review="([a-z]+)"/g)].map((m) => m[1]), ["claude", "codex", "gemini", "all"]);
  assert.match(chips, /class="qsteer-chip ctx-model is-default" type="button"\s+data-ctx-review="codex"/);
  assert.match(chips, /data-ctx-review="all" title="3-way shootout"[^>]*>All 3<\/button>/);
  assert.equal((chips.match(/class="prov-mark"/g) || []).length, 3, "mono marks on the three model chips");
  assert.equal(ctx._ctxReview({ kind: "tile", id: "x" }, { intent: "stress_test" }), null, "cards only");
  assert.equal(ctx._ctxReview({ kind: "card", id: "DS2" }, { intent: "visual" }), null, "review intents only");

  let text = "  tighten the rollback  ";
  const ta = { get value() { return text; }, set value(v) { text = v; } };
  const dock = { querySelector: (sel) => (sel === "textarea" ? ta : null), remove() {}, isConnected: true };
  ctx.setComposerText = (t, v) => { t.value = v; };
  Object.assign(ctx, { __st: { ...st, dock, page: null } });
  vm.runInContext("ctxComposer = globalThis.__st;", ctx);
  const sending = vm.runInContext(`_ctxReviewSend("gemini")`, ctx);
  assert.equal(vm.runInContext("ctxBusy.size", ctx), 1);
  await sending;
  assert.equal(vm.runInContext("ctxBusy.size", ctx), 0, "released when settled");
  assert.deepEqual(JSON.parse(JSON.stringify(log.decides.at(-1))),
    ["DS2", "steer", "tighten the rollback", [], [], { intent: "stress_test", target_provider: "gemini" }]);
  assert.equal(vm.runInContext("ctxComposer", ctx), null, "the dock closes once sent");
});

test("Thread: Team [mark] · Decision · time, then You · [shape] Intent · time; no Answered pill", () => {
  const { ctx } = load();
  ctx._stripWirePrefix = (s) => s;
  vm.runInContext(read("static/js/detail.js").split("/* ---- Full-Page Slide-In Detail View")[0], ctx, { filename: "detail-thread.js" });
  const html = ctx.renderThreadTurnsHtml(STAGE1.thread, "DS2", "product");
  const rows = html.split("</li>").filter((r) => r.includes("<li"));
  // Newest turn first: the open follow-up, then the root card with your reply right under it.
  assert.equal(rows.length, 3, "agent card, agent card, your reply");
  assert.match(rows[0], /aria-label="Claude"/);
  assert.doesNotMatch(rows[0], /thread-intent/, "non-root agent turns carry no word");
  assert.match(rows[0], /thread-pill is-active/);
  assert.match(rows[1], /<span class="thread-who">Product<\/span><span class="prov-mark-wrap" role="img" aria-label="Gemini" title="Gemini"><svg class="prov-mark"/);
  assert.match(rows[1], /<span class="thread-intent">Decision<\/span>/);
  assert.match(rows[2], /class="thread-you"/);
  assert.match(rows[2], /<span class="thread-who">You<\/span><span class="thread-sep" aria-hidden="true">·<\/span><span class="thread-intent"><svg class="intent-g"[^>]*><circle cx="8.75"[\s\S]*<\/svg>2nd opinion<\/span>/);
  assert.match(rows[2], /<time class="thread-time">/);
  assert.match(rows[2], /<span class="thread-title">2nd opinion \(Claude\)<\/span>/);
  assert.doesNotMatch(rows[2], /<button/, "your turns are text, not buttons");
  assert.doesNotMatch(html, /is-answered|Answered/);
  assert.doesNotMatch(html, /thread-more/, "two turns never fold");
  assert.equal((rows[2].match(/<svg/g) || []).length, 1, "one glyph per line");
});

test("Working attributes a reply to the ack and names the requested reviewer before a reply", () => {
  const { ctx } = load();
  vm.runInContext(read("static/js/activity.js"), ctx, { filename: "activity.js" });
  const row = { code: "DS1", owner: "product", kind: "question", subject: "Cache", target_agent: "product-orchestrator",
    review_target: "gemini", provider: "gemini", waiting_since: new Date().toISOString() };
  const pending = ctx.renderWaitingRow(row);
  assert.match(pending, /Asked Gemini/);
  assert.doesNotMatch(pending, /prov-mark/);
  const html = ctx.renderWaitingRow({ ...row, waiting_ack: { status: "Comparing eviction policies", at: new Date().toISOString(),
    provider: "claude", model: "claude-opus-5-5-medium" } });
  assert.match(html, /role="img" aria-label="Claude Opus 5.5 \(claude-opus-5-5-medium\), medium reasoning"/);
  assert.match(html, /#D97757[\s\S]*class="prov-word">Opus 5.5<\/span><span class="prov-effort">Medium<\/span><\/span>/, "the level named in the id");
  const withEffort = ctx.renderWaitingRow({ ...row, waiting_ack: { status: "Comparing eviction policies", at: new Date().toISOString(),
    provider: "claude", model: "claude-opus-5-5", effort: "high" } });
  assert.match(withEffort, /role="img" aria-label="Claude Opus 5.5 \(claude-opus-5-5\), high reasoning"/);
  assert.match(withEffort, /class="prov-word">Opus 5.5<\/span><span class="prov-effort">High<\/span><\/span>/);
  assert.doesNotMatch(withEffort + html, /Written by/);
  assert.equal((html.match(/class="wait-reply-h"/g) || []).length, 1);
});

test("CSS: 12px mono glyphs from existing tokens only; themes.css untouched", () => {
  const css = read("static/css/components.css");
  assert.match(css, /\.intent-g, \.prov-mark \{ width: 12px; height: 12px; flex: none; \}/);
  assert.match(css, /\.intent-g \{ fill: none; stroke: currentColor; stroke-width: 2\.1;/);
  assert.match(css, /\.toast-msg \.intent-g \{ width: 13px; height: 13px;/);
  assert.match(css, /\.toast-alt::before \{ content: ""; position: absolute; inset: -6px -2px; \}/);
  assert.match(css, /\.thread-intent \{[^}]*color: var\(--body\); font-weight: 600;/);
  const block = css.slice(css.indexOf(".intent-g, .prov-mark"), css.indexOf(".rev-pill"));
  assert.doesNotMatch(block, /#[0-9a-f]{3,6}\b/i, "no hard-coded hues");
  assert.doesNotMatch(read("static/css/themes.css"), /intent-g|prov-mark|toast-alt/);
});
