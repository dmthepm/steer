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

test("model marks cover recorded models, unknown Antigravity and legacy rows in both clients", async () => {
  const desktop = await import(path.join(ROOT, "herdr/steer/mods/steer/steer_core.js"));
  for (const { providerMark, providerMarkSvg } of [core, desktop]) {
    const opus = providerMark({ provider: "claude", model: "claude-opus-5-5-medium" });
    assert.deepEqual(opus, { key: "claude", label: "Claude Opus 5.5 (claude-opus-5-5-medium), medium reasoning", word: "Opus 5.5", effort: "Medium", color: "#D97757" });
    assert.match(providerMarkSvg(opus.key, "prov-mark", opus), /aria-hidden="true".*#D97757/);
    assert.equal(providerMark({ model: "o3-mini" }).word, "Codex");
    assert.equal(providerMark({ model: "gemini-2.5-pro" }).word, "Pro 2.5");
    const unknown = providerMark({ provider: "agy" });
    assert.deepEqual(unknown, { key: "agy", label: "Model not recorded", word: "", color: "" });
    assert.match(providerMarkSvg(unknown.key, "prov-mark", unknown), /<circle.*currentColor/);
    assert.equal(providerMark({ app: "antigravity" }, { live: true }).word, "Antigravity");
    assert.equal(providerMark({ app: "antigravity", model: "gemini-4-neon-high" }, { live: true }).key, "gemini");
    assert.equal(providerMark({ app: "antigravity", model: "claude-sonnet-5-5" }, { live: true }).word, "Sonnet 5.5");
    assert.equal(providerMark({ app: "bash" }, { live: true }), null);
    assert.equal(providerMark({ provider: "<img>", model: "../x" }), null);
    assert.deepEqual(providerMark({ provider: "codex" }), { key: "codex", label: "Codex", word: "", effort: "", color: "" });
    assert.equal(providerMark({ provider: "codex" }, { showLegacy: false }), null);
    assert.equal(providerMark({ model: null }).label, "Model not recorded");
    assert.equal(providerMark({}), null);
  }
});

test("model marks: model short name plus an allowlisted effort chip, never 'Written by'", async () => {
  const desktop = await import(path.join(ROOT, "herdr/steer/mods/steer/steer_core.js"));
  for (const { providerMark } of [core, desktop]) {
    const high = providerMark({ provider: "claude", model: "claude-opus-5-5", effort: "high" });
    assert.deepEqual(high, { key: "claude", label: "Claude Opus 5.5 (claude-opus-5-5), high reasoning", word: "Opus 5.5", effort: "High", color: "#D97757" });
    const codex = providerMark({ provider: "codex", model: "gpt-6-sol", effort: "xhigh" });
    assert.deepEqual([codex.word, codex.effort, codex.label], ["Sol 6", "X-High", "Codex Sol 6 (gpt-6-sol), extra high reasoning"]);
    assert.equal(providerMark({ model: "gemini-2.5-pro", effort: "minimal" }).effort, "Minimal");
    for (const junk of ["turbo", "HIGH", " high", "__proto__", "constructor", "", null, 3, ["high"], { high: 1 }]) {
      const m = providerMark({ provider: "claude", model: "claude-opus-5-5", effort: junk });
      assert.deepEqual([m.effort, m.label], ["", "Claude Opus 5.5 (claude-opus-5-5)"], String(junk));
    }
    // Old rows (no effort key) and rows with no recorded model carry no chip.
    assert.equal(providerMark({ provider: "claude", model: "claude-opus-5-5" }).effort, "");
    assert.equal(providerMark({ provider: "codex", effort: "high" }).effort, "");
    assert.equal(providerMark({ provider: "codex", effort: "high" }, { showLegacy: false }), null);
    assert.equal(providerMark({ provider: "agy", effort: "high" }).effort, undefined);
    for (const row of [high, codex]) assert.doesNotMatch(row.label, /Written/);
  }
});

// one parser reads the name and the reasoning level from any model id. The provider column is checked
// against steer_cli's send-time rule in test_model_effort.py, from this same fixture.
test("modelParts: every recorded id names its model and level in both clients, with no per-model table", async () => {
  const desktop = await import(path.join(ROOT, "herdr/steer/mods/steer/steer_core.js"));
  const { ids } = JSON.parse(fs.readFileSync(path.join(ROOT, "tests/fixtures/model_labels.json"), "utf8"));
  for (const { providerMark, roleRowModel } of [core, desktop]) {
    // An agent row names the model only; the same record keeps its reasoning level on cards and in Working.
    for (const [app, model, effort, key, word, spoken] of [
      ["claude-code", "claude-opus-5-6", "high", "claude", "Opus 5.6", "Claude Opus 5.6 (claude-opus-5-6)"],
      ["codex", "gpt-6.2-sol", "low", "codex", "Sol 6.2", "Codex Sol 6.2 (gpt-6.2-sol)"],
      ["codex", "gpt-6.3-astra", "high", "codex", "Astra 6.3", "Codex Astra 6.3 (gpt-6.3-astra)"],
      ["antigravity", "gemini-4-neon-high", undefined, "gemini", "Neon 4", "Gemini Neon 4 (gemini-4-neon-high)"],
      ["antigravity", "gemini-4-neon-medium", undefined, "gemini", "Neon 4", "Gemini Neon 4 (gemini-4-neon-medium)"],
      ["claude-code", "claude-opus-5-5", "high", "claude", "Opus 5.5", "Claude Opus 5.5 (claude-opus-5-5)"],
      ["antigravity", "claude-opus-5-6", "high", "claude", "Opus 5.6", "Claude Opus 5.6 (claude-opus-5-6)"],
    ]) {
      const { mark } = roleRowModel({ app, model, effort, state: "working" });
      assert.deepEqual([mark.key, mark.word, mark.effort, mark.label], [key, word, "", spoken]);
      assert.ok(mark.color, "the logo keeps its colour");
      assert.notEqual(providerMark({ model, effort }).effort, "", model);
      assert.match(providerMark({ model, effort }).label, / reasoning$/);
      assert.notEqual(providerMark({ app, model, effort }, { live: true }).effort, "", "only the option drops it");
    }
    assert.equal(roleRowModel({ app: "antigravity", state: "working" }).mark.word, "Antigravity", "no model known");
  }
  for (const { modelParts, providerMark } of [core, desktop]) {
    for (const { model, provider, name, effort } of ids) {
      assert.deepEqual(modelParts(model), { name, effort }, model);
      const mark = providerMark({ model });
      assert.equal(mark.key, provider || "agy", model);
      assert.equal(mark.word, name, model);
      // An Antigravity turn on a known model takes that model's mark; a recorded level wins over the id's.
      assert.deepEqual(providerMark({ provider: "agy", model }), mark, model);
      if (name) assert.equal(providerMark({ model, effort: "low" }).effort, "Low", model);
    }
    for (const junk of ["", "../x", "GPT-6", "__proto__", null, 7, ["gpt-6-sol"], {}]) assert.deepEqual(modelParts(junk), { name: "", effort: "" });
    assert.equal(providerMark({ provider: "gemini", model: "gemini-4-neon-high" }).label, "Gemini Neon 4 (gemini-4-neon-high), high reasoning");
    assert.equal(providerMark({ provider: "codex", model: "gpt-5.4" }).label, "Codex 5.4 (gpt-5.4)", "the provider is not named twice");
    assert.equal(providerMark({ provider: "jev", model: "gpt-6-sol" }).word, "Jev", "a model of another provider lends no name");
  }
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
  assert.match(src, /REVIEW_PROVIDERS = \("claude", "codex", "gemini"\)/);
  assert.deepEqual([...core.REVIEW_PROVIDERS], ["claude", "codex", "gemini"]);
});
