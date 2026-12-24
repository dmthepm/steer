// Working rows: a delivered card with no agent update shows a calm muted "No update yet · Nm" line after 2 minutes.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const SRC = fs.readFileSync(path.join(ROOT, "static/js/activity.js"), "utf8");

function loadActivity() {
  const ctx = {
    window: { SteerCore: core },
    esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
    ownerName: (o) => String(o || ""),
    DUMP_SUBJECT_SENTINEL: "operator-dump",
    Date,
    Set,
    Array,
    String,
    Number,
    Math,
    console,
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/deck.js"), "utf8"), ctx, { filename: "deck.js" });
  vm.runInContext(SRC, ctx, { filename: "activity.js" });
  return ctx;
}

const minsAgo = (m) => new Date(Date.now() - m * 60_000).toISOString();
const row = (extra) => ({
  code: "OS12", kind: "question", owner: "ops", target_agent: "ops-orchestrator", subject: "Ship the fix?",
  reply_text: "steer: yes", delivery_status: "delivered", waiting_since: minsAgo(7), ...extra,
});

test("delivered with zero acks for >= 2 minutes shows the muted no-ack line", () => {
  const { renderWaitingRow } = loadActivity();
  const html = renderWaitingRow(row({ ack_pending_since: minsAgo(7) }));
  assert.match(html, /<div class="wait-noack">No update yet · 7m<\/div>/);
});

test("no line before 2 minutes, after an ack, or without a server marker", () => {
  const { renderWaitingRow } = loadActivity();
  assert.doesNotMatch(renderWaitingRow(row({ ack_pending_since: minsAgo(1) })), /wait-noack/);
  assert.doesNotMatch(renderWaitingRow(row({ ack_pending_since: null })), /wait-noack/);
  const acked = renderWaitingRow(row({
    ack_pending_since: minsAgo(9),
    waiting_ack: { status: "On it: shipping now", at: minsAgo(3) },
  }));
  assert.doesNotMatch(acked, /wait-noack/);
  assert.match(acked, /On it: shipping now/);
});

test("a live Herdr label wins over the no-ack line (the agent is visibly working)", () => {
  const { renderWaitingRow } = loadActivity();
  const html = renderWaitingRow(row({ ack_pending_since: minsAgo(9), live_label: "Running tests" }));
  assert.match(html, /wait-live/);
  assert.doesNotMatch(html, /wait-noack/);
});

test("a request in flight names the model on it before the agent's first update, and an update's own model wins", () => {
  const { renderWaitingRow } = loadActivity();
  const agent_model = { model: "gemini-4-neon-high" };
  const neon = /<span class="prov-word">Neon 4<\/span><span class="prov-effort">High<\/span>/;
  const live = renderWaitingRow(row({ live_label: "Running tests", agent_model }));
  assert.match(live, neon);
  assert.match(live, /aria-label="Gemini Neon 4 \(gemini-4-neon-high\), high reasoning"/);
  assert.match(renderWaitingRow(row({ active_working_since: minsAgo(3), agent_model })), neon, "working, with nothing said yet");
  const acked = renderWaitingRow(row({ agent_model, waiting_ack: { status: "On it", at: minsAgo(3), model: "gpt-6-sol", effort: "xhigh" } }));
  assert.match(acked, /<span class="prov-word">Sol 6<\/span><span class="prov-effort">X-High<\/span>/);
  assert.doesNotMatch(acked, neon);
  assert.doesNotMatch(renderWaitingRow(row({ live_label: "Running tests", agent_model: null })), /prov-mark/);
});

test("no-ack style is muted and tabular", () => {
  const css = fs.readFileSync(path.join(ROOT, "static/css/components.css"), "utf8");
  const rule = css.match(/\.wait-noack\s*\{[^}]*\}/);
  assert.ok(rule, "missing .wait-noack rule");
  assert.match(rule[0], /color:\s*var\(--muted\)/);
  assert.match(rule[0], /tabular-nums/);
});

// Topic › the agent's live reply (hero) › your instruction, with Nudge in the footer, never squeezing the reply.
test("an agent reply renders as its own full-width callout, separate from the title and your reply", () => {
  const { renderWaitingRow } = loadActivity();
  const html = renderWaitingRow(row({
    target_agent: "ops-proj-api", reply_text: "steer: Option A please",
    waiting_ack: { status: "Canary at 25%, promoting at 21:30", at: minsAgo(2) },
  }));
  assert.match(html, /class="drawer-item tappable wait-row has-reply"/);
  const head = html.slice(html.indexOf('class="wait-head"'), html.indexOf('class="wait-reply"'));
  assert.match(head, /Ship the fix\?/);
  assert.doesNotMatch(head, /Canary|btn-wait-nudge/);
  assert.match(html, /<div class="wait-reply"><div class="wait-reply-h"><span class="wait-who">ops-proj-api<\/span>.*2m ago.*<\/div><div class="wait-ack">Canary at 25%, promoting at 21:30<\/div><\/div>/);
  const foot = html.slice(html.indexOf('class="wait-foot"'));
  assert.match(foot, /<span class="wait-you-k">You · 7m<\/span><span class="wait-you-q">Option A please<\/span>/);
  assert.match(foot, /class="btn-wait-nudge /);
});

test("no update yet stays a quiet line, never a reply callout", () => {
  const { renderWaitingRow } = loadActivity();
  const html = renderWaitingRow(row({ ack_pending_since: minsAgo(14) }));
  assert.doesNotMatch(html, /wait-reply|has-reply/);
  assert.match(html, /<div class="wait-state"><div class="wait-noack">No update yet · 14m<\/div><\/div>/);
  assert.match(html.slice(html.indexOf('class="wait-foot"')), /data-nudge-code="OS12"/);
});

test("reply callout uses tokens only, clamps without clipping a 140-char ack, and Nudge keeps a 44px hit area", () => {
  const css = fs.readFileSync(path.join(ROOT, "static/css/components.css"), "utf8");
  const block = css.slice(css.indexOf(".drawer-item.wait-row {"), css.indexOf(".wait-group + .wait-group"));
  assert.doesNotMatch(block, /#[0-9a-f]{3,8}\b|rgba?\(/i, "Working rows read --* tokens only");
  assert.match(block, /\.wait-reply \{[^}]*border-left: 2px solid var\(--ok\)/);
  assert.match(block, /\.wait-ack, \.wait-live \{[^}]*color: var\(--ink\)[^}]*line-clamp: 4/);
  assert.match(block, /\.btn-wait-nudge \{[^}]*min-height: 30px/);
  assert.match(block, /\.btn-wait-nudge::before \{[^}]*inset: -7px -4px/);
  assert.match(block, /\.wait-row\.has-reply \.btn-wait-nudge:not\(\.is-nudged\)/);
  assert.match(block, /prefers-reduced-motion: reduce/);
});
