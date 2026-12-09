// Review escalation (2nd opinion -> Stress-test -> capped), 3-family provider rotation, the five mono intent
// shapes and provider marks: pure helpers in the shared core, byte-mirrored to Herdr.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const OPTS = [{ key: "A", label: "Redis", recommended: true }, { key: "B", label: "Memcached" }];
// Gemini drafts D1; the operator asks a 2nd opinion (Claude answers with D2); then a stress-test (Codex, D3).
function chain({ firstIntent = "second_opinion", secondIntent = "" } = {}) {
  const thread = [
    { code: "D1", provider: "gemini", decision_intent: firstIntent, target_provider: firstIntent ? "claude" : undefined, has_options: true },
    { code: "D2", parent_code: "D1", provider: "claude", ...(secondIntent ? { decision_intent: secondIntent, target_provider: "codex" } : {}) },
    { code: "D3", parent_code: "D2", provider: "codex" },
    { code: "X9", parent_code: "D1", provider: "codex", decision_intent: "stress_test" }, // a sibling branch
  ];
  return thread;
}

test("stage walks only the ancestor chain and ignores sibling branches", () => {
  const thread = chain();
  assert.equal(core.reviewEscalationStage({ code: "D1", provider: "gemini", thread, options: OPTS }), 1,
    "the card's own stored intent counts (it is on its own path)");
  assert.equal(core.reviewEscalationStage({ code: "D2", parent_code: "D1", provider: "claude", thread }), 1);
  const t2 = chain({ secondIntent: "stress_test" });
  assert.equal(core.reviewEscalationStage({ code: "D3", parent_code: "D2", provider: "codex", thread: t2 }), 2);
  assert.equal(core.reviewEscalationStage({ code: "Z1", provider: "gemini" }), 0);
  assert.deepEqual(core.reviewAncestorChain({ code: "D3", parent_code: "D2", thread: t2 }).map((r) => r.code), ["D3", "D2", "D1"]);
});

test("an undone tap (intent cleared by the server) never advances the stage", () => {
  const thread = chain({ firstIntent: "" });
  assert.equal(core.reviewEscalationStage({ code: "D2", parent_code: "D1", provider: "claude", thread }), 0);
});

test("folded cards walk up through folded_into, and cycles stop", () => {
  const thread = [{ code: "F1", provider: "gemini", decision_intent: "second_opinion" }, { code: "F2", folded_into: "F1" }];
  assert.equal(core.reviewEscalationStage({ code: "F3", parent_code: "F2", thread }), 1);
  const loop = [{ code: "L1", parent_code: "L2" }, { code: "L2", parent_code: "L1" }];
  assert.equal(core.reviewEscalationStage({ code: "L1", parent_code: "L2", thread: loop }), 0);
});

test("3-family rotation: Gemini draft -> Claude 2nd opinion -> Codex stress-test", () => {
  const draft = { code: "D1", provider: "gemini", options: OPTS };
  assert.equal(core.defaultReviewProvider(draft, 0), "claude");
  assert.equal(core.defaultReviewProvider({ code: "C1", provider: "claude" }, 0), "codex");
  assert.equal(core.defaultReviewProvider({ code: "U1" }, 0), "claude", "unknown writer -> Claude");
  const second = { code: "D2", parent_code: "D1", provider: "claude", thread: chain() };
  assert.equal(core.defaultReviewProvider(second), "codex");
  // Every family already seen: fall back to one that did not write the latest card.
  const seenAll = { code: "S3", parent_code: "S2", provider: "codex",
    thread: [{ code: "S1", provider: "gemini", decision_intent: "second_opinion", target_provider: "claude" }, { code: "S2", parent_code: "S1", provider: "claude" }] };
  seenAll.thread.push({ code: "S3", parent_code: "S2", provider: "codex" });
  assert.equal(core.defaultReviewProvider(seenAll, 1), "claude");
});

test("quickSteerChips slot 3 evolves 2nd opinion -> Stress-test -> omitted", () => {
  const ids = (item) => core.quickSteerChips(item).map((c) => c.id);
  assert.deepEqual(ids({ code: "D1", provider: "gemini", options: OPTS }), ["fresh", "visual", "second", "option-note"]);
  const s1 = core.quickSteerChips({ code: "D2", parent_code: "D1", provider: "claude", thread: chain(), options: OPTS });
  assert.deepEqual(s1.map((c) => [c.id, c.label, c.intent]), [
    ["fresh", "Still fresh?", "freshness"], ["visual", "Show visual", "visual"], ["stress", "Stress-test", "stress_test"],
    ["option-note", "A + note…", "steer"]]);
  assert.equal(s1[2].provider, "codex");
  assert.equal(s1[2].note, "", "the server writes review instructions; the chip carries no prompt");
  assert.equal(s1[2].review, true);
  const s2 = { code: "D3", parent_code: "D2", provider: "codex", thread: chain({ secondIntent: "stress_test" }) };
  assert.deepEqual(ids(s2), ["fresh", "visual"]);
});

test("Show visual names the active theme only when both parts are slugs", () => {
  const v = (o) => core.quickSteerChips({}, o).find((c) => c.id === "visual").note;
  assert.match(v({ theme: "kyoto", scheme: "dark" }), /^Show visual: .*\(active theme: kyoto \/ dark; use var\(--steer-\*\) tokens\)$/);
  assert.match(v({ theme: "<x>", scheme: "dark" }), /\(use var\(--steer-\*\) tokens\)$/);
  assert.match(core.quickSteerChips({})[0].note, /^Still fresh\? /);
});

test("intent shapes: five fixed mono SVGs, Decision is word-only, unknown reads as Steer", () => {
  assert.deepEqual(Object.keys(core.INTENT_ICONS).sort(), ["freshness", "second_opinion", "steer", "stress_test", "visual"]);
  for (const k of Object.keys(core.INTENT_ICONS)) {
    const svg = core.intentIconSvg(k);
    assert.match(svg, /^<svg class="intent-g" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2\.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">/);
    assert.doesNotMatch(svg, /fill="(?!none)|#[0-9a-f]{3,6}/i, "pure mono: no fills, no hex colours");
  }
  assert.equal(core.intentIconSvg("__proto__"), "");
  assert.equal(core.intentIconSvg("visual", '"><img src=x>'), core.intentIconSvg("visual"));
  assert.deepEqual(core.intentMeta("decision"), { key: "decision", word: "Decision", icon: "" });
  assert.deepEqual(core.intentMeta("bogus"), { key: "steer", word: "Steer", icon: "steer" });
  assert.equal(core.intentMeta("stress_test").word, "Stress-test");
});

test("providerMark: explicit -> model prefix -> role app -> none (never guessed)", () => {
  assert.deepEqual(core.providerMark({ provider: "gemini", model: "claude-x" }), { key: "gemini", label: "Gemini" });
  assert.deepEqual(core.providerMark({ model: "claude-opus-4" }), { key: "claude", label: "Claude (claude-opus-4)" });
  assert.equal(core.providerMark({ model: "o3-mini" }).key, "codex");
  assert.equal(core.providerMark({ model: "gemini-2.5-pro" }).key, "gemini");
  assert.equal(core.providerMark({ app: "antigravity" }).key, "agy");
  assert.equal(core.providerMark({ app: "bash" }), null);
  assert.equal(core.providerMark({ provider: "<img>", model: "llama-3" }), null);
  assert.equal(core.providerMark(null), null);
  const svg = core.providerMarkSvg("codex");
  assert.match(svg, /role="img" aria-label="Codex"><title>Codex<\/title>/);
  assert.doesNotMatch(svg, /#[0-9a-f]{6}/i, "mono marks use currentColor, never brand hex");
  assert.equal(core.providerMarkSvg("shell"), "");
});

test("thread turn meta: one glyph per line", () => {
  assert.deepEqual(core.threadTurnMeta({ decision_intent: "decision", reply: "B: Memcached" }, { operator: true }),
    { author: "you", word: "Chose B", icon: "" });
  assert.deepEqual(core.threadTurnMeta({ decision_intent: "second_opinion" }, { operator: true }),
    { author: "you", word: "2nd opinion", icon: "second_opinion" });
  assert.deepEqual(core.threadTurnMeta({}, { operator: true }), { author: "you", word: "Steer", icon: "steer" });
  const root = core.threadTurnMeta({ provider: "gemini", has_options: true }, { isRoot: true });
  assert.equal(root.word, "Decision");
  assert.equal(root.mark.key, "gemini");
  assert.equal(root.icon, undefined, "agent rows carry the provider mark, never an intent shape");
  assert.equal(core.threadTurnMeta({ provider: "claude", has_options: true }).word, "");
});

test("undo copy and Refine chips", () => {
  assert.equal(core.intentUndoSummary("second_opinion", { provider: "claude" }), "2nd opinion from Claude…");
  assert.equal(core.intentUndoSummary("stress_test", { provider: "all" }), "Stress-test from all 3…");
  assert.equal(core.intentUndoSummary("visual", { team: "Ops" }), "Visual requested from Ops");
  assert.equal(core.intentUndoSummary("steer"), "");
  const chips = core.reviewProviderChips("codex");
  assert.deepEqual(chips.map((c) => [c.label, c.provider, c.isDefault]),
    [["Claude", "claude", false], ["Codex", "codex", true], ["Gemini", "gemini", false], ["All 3", "all", false]]);
  assert.equal(chips[3].title, "3-way shootout");
  assert.equal(core.reviewProviderChips("bogus")[0].isDefault, true);
  assert.deepEqual([...core.TARGET_PROVIDERS], ["auto", "claude", "codex", "gemini", "all"]);
});

test("server and client agree on the allowlists", () => {
  const src = fs.readFileSync(path.join(ROOT, "desk_d.py"), "utf8");
  assert.match(src, /TARGET_PROVIDERS: Tuple\[str, \.\.\.\] = \("auto", "claude", "codex", "gemini", "all"\)/);
  assert.match(src, /PROVIDER_KEYS: Tuple\[str, \.\.\.\] = \("claude", "codex", "gemini"\)/);
  assert.deepEqual([...core.REVIEW_PROVIDERS], ["claude", "codex", "gemini"]);
});
