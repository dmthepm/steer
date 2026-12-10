// gpui call arity guard.
//
// `node --check` and `herdr-app check` only parse the mod, so a builder call with a
// missing argument ships and then throws at render time ("expected a number, got nil"):
// Dec 10 2026, `.flex_shrink()` blanked every Deck for every Steer user.
// fixtures/gpui-arity.json lists the gpui-kit element methods whose every overload needs
// at least one argument; regenerate it from a Herdr Desktop install with
//   node tests/fixtures/gen_gpui_arity.mjs ~/.config/herdr-app/mods/steer/gpui-kit.d.ts > tests/fixtures/gpui-arity.json
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const MOD_DIR = path.resolve(__dirname, "..", "mods", "steer");
const ARITY = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures", "gpui-arity.json"), "utf8"));

function stripComments(src) {
  // Keep newlines so reported line numbers match the file.
  return src.replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, "")).replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1");
}

export function zeroArgViolations(src, arity = ARITY) {
  const names = Object.keys(arity);
  const re = new RegExp(`\\.(${names.join("|")})\\(\\s*\\)`, "g");
  const code = stripComments(src);
  const hits = [];
  for (const m of code.matchAll(re)) {
    const line = code.slice(0, m.index).split("\n").length;
    hits.push(`${m[1]}() at line ${line} needs ${arity[m[1]]} argument(s)`);
  }
  return hits;
}

test("arity fixture covers the methods that broke the Deck", () => {
  assert.ok(Object.keys(ARITY).length > 100, "fixture looks truncated");
  for (const name of ["flex_shrink", "flex_grow", "min_w", "px", "text_size", "child", "when"]) {
    assert.ok(ARITY[name] >= 1, `${name} must be listed as needing arguments`);
  }
  for (const name of ["flex_shrink_1", "flex_none", "truncate", "overflow_hidden", "w_full"]) {
    assert.equal(ARITY[name], undefined, `${name} takes no arguments`);
  }
});

test("detector flags the Dec 10 regression and ignores comments", () => {
  assert.equal(zeroArgViolations("div().min_w(0).flex_shrink().truncate()").length, 1);
  assert.equal(zeroArgViolations("div().min_w(0).flex_shrink_1().truncate()").length, 0);
  assert.equal(zeroArgViolations("// a .on_drop() target\n/* .min_w() */ div()").length, 0);
});

test("no mod file calls an argument-requiring gpui method with no arguments", () => {
  const files = fs.readdirSync(MOD_DIR).filter((f) => f.endsWith(".js"));
  assert.ok(files.length > 10);
  const problems = [];
  for (const file of files) {
    for (const hit of zeroArgViolations(fs.readFileSync(path.join(MOD_DIR, file), "utf8"))) {
      problems.push(`${file}: ${hit}`);
    }
  }
  assert.deepEqual(problems, []);
});

test("Deck rows are isolated: a throwing row renders a placeholder", () => {
  const src = fs.readFileSync(path.join(MOD_DIR, "mission.js"), "utf8");
  assert.match(src, /export function renderCompactRow\([^)]*\)\s*\{\s*\/\/[^\n]*\n(?:\s*\/\/[^\n]*\n)*\s*try\s*\{\s*return renderCompactRowInner\(/);
  assert.match(src, /catch \{\s*return renderFailedRow\(t, item, idx\);/);
  // The fallback never surfaces exception text (it can hold card content or local paths).
  const fallback = src.slice(src.indexOf("function renderFailedRow"), src.indexOf("function renderCompactRowInner"));
  assert.doesNotMatch(fallback, /\berr\b|\.message\b/);
  assert.match(fallback, /HANDOFF_CODE_RE\.test/);
  assert.match(src, /failedRowLogged\.size < FAILED_ROW_LOG_MAX/);
});
