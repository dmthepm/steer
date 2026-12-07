// Working rows: a delivered card with no agent update shows a calm muted "No update yet · Nm" line after 2 minutes.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SRC = fs.readFileSync(path.join(ROOT, "static/js/activity.js"), "utf8");

function loadActivity() {
  const ctx = {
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

test("no-ack style is muted and tabular", () => {
  const css = fs.readFileSync(path.join(ROOT, "static/css/components.css"), "utf8");
  const rule = css.match(/\.wait-noack\s*\{[^}]*\}/);
  assert.ok(rule, "missing .wait-noack rule");
  assert.match(rule[0], /color:\s*var\(--muted\)/);
  assert.match(rule[0], /tabular-nums/);
});
