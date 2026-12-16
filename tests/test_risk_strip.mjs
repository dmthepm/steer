// 4-axis Risk Strip: one shared parser (shared/steer_core.js, mirrored into Herdr) turns a canonical
// `## Risk` context block into 4 cells and strips it from Context; anything else is left exactly as it was.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const { parseRiskStrip } = await import(path.join(ROOT, "shared/steer_core.js"));

const CANON = "## Risk\n- Undo: easy\n- Blast: team\n- Prod: live\n- Deps: few";

test("canonical block parses into ordered axes with levels and leaves the rest of Context", () => {
  const r = parseRiskStrip(`${CANON}\n\n## Why\n- Tests: green`);
  assert.deepEqual(r.axes, [
    { key: "undo", label: "Undo", value: "easy", level: "low" },
    { key: "blast", label: "Blast", value: "team", level: "med" },
    { key: "prod", label: "Prod", value: "live", level: "high" },
    { key: "deps", label: "Deps", value: "few", level: "med" },
  ]);
  assert.equal(r.restContext, "## Why\n- Tests: green");
});

test("any axis order, any case, mid-context block; every value maps to its level", () => {
  const r = parseRiskStrip("Intro line.\n\n## risk\n* deps: MANY\n- prod: staging\n- blast: Public\n- undo: none\n\nTail.");
  assert.deepEqual(r.axes.map((a) => `${a.key}=${a.value}:${a.level}`),
    ["undo=none:high", "blast=public:high", "prod=staging:med", "deps=many:high"]);
  assert.equal(r.restContext, "Intro line.\n\nTail.");
  assert.equal(parseRiskStrip(CANON).restContext, "");
});

test("no block, prose block, partial, bad value, duplicate axis or fenced block all return null", () => {
  for (const ctx of [
    "", null, "## Why\n- Undo: easy",
    "## Risk\nCould log people out.",
    "## Risk\n- Undo: easy\n- Blast: team",
    "## Risk\n- Undo: soon\n- Blast: team\n- Prod: live\n- Deps: few",
    "## Risk\n- Undo: easy\n- Undo: hard\n- Blast: team\n- Prod: live\n- Deps: few",
    "## Risk\n- Undo: easy\n- Blast: team\n- Prod: live\n- Deps: few\n- Cost: high",
    "```\n" + CANON + "\n```",
  ]) assert.equal(parseRiskStrip(ctx), null, JSON.stringify(ctx));
});

test("PWA and Herdr both draw the strip from the one parser and drop the block from Context", () => {
  const detail = read("static/js/detail.js");
  assert.match(detail, /window\.SteerCore\.parseRiskStrip\(item\.context\)/);
  assert.match(detail, /renderContextBlockHtml\(ctxText,/);
  const cards = read("herdr/steer/mods/steer/cards.js");
  assert.match(cards, /parseRiskStrip\(item\.context\)/);
  assert.match(cards, /parseContextBlocks\(risk\.restContext\)/);
  assert.equal(read("shared/steer_core.js"), read("herdr/steer/mods/steer/steer_core.js"));
  const css = read("static/css/components.css");
  assert.match(css, /\.risk-strip \{ display: grid; grid-template-columns: repeat\(4, minmax\(0, 1fr\)\)/);
  assert.match(css, /\.risk-cell\.is-med \{[^}]*var\(--alert-watch-ink\)/);
  assert.match(css, /\.risk-cell\.is-high \{[^}]*var\(--alert-urgent-ink\)/);
});
