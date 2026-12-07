// HS262: steer_core normalizeTile forwards bounded subvalue + multi-tank segments; Herdr mirror parity.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SHARED = path.join(ROOT, "shared/steer_core.js");
const MIRROR = path.join(ROOT, "herdr/steer/mods/steer/steer_core.js");
const core = await import(SHARED);
const mirror = await import(MIRROR);

test("HS262 normalizeTile: subvalue + segments are bounded and sanitized", () => {
  const t = core.normalizeTile({
    id: "pool-codex", label: "Codex", value: "25%", pct: 76, subvalue: "+2 resets " + "x".repeat(80),
    segments: [
      { kind: "active", pct: 176, pace_pct: 62.4, label: "Tank 1 · 76%", sub: "24% to reset" },
      { kind: "reserve", pct: "nope", pace_pct: true, label: "R".repeat(50), sub: 7 },
      { kind: "evil", pct: 4 }, null, [], "x",
      ...Array.from({ length: 8 }, () => ({ kind: "reserve" })),
    ],
  });
  assert.ok(t.subvalue.startsWith("+2 resets "));
  assert.ok(t.subvalue.length <= 40);
  assert.equal(t.segments.length, 6);
  assert.deepEqual(t.segments[0], { kind: "active", pct: 100, pace_pct: 62.4, label: "Tank 1 · 76%", sub: "24% to reset" });
  assert.deepEqual(t.segments[1], { kind: "reserve", pct: 0, pace_pct: null, label: "R".repeat(32), sub: "7" });
  assert.ok(t.segments.every((s) => s.kind === "active" || s.kind === "reserve"));
});

test("HS262 normalizeTile: plain tiles keep empty subvalue and null segments", () => {
  const plain = core.normalizeTile({ id: "pool-claude", label: "Claude", value: "62%", pct: 62 });
  assert.equal(plain.subvalue, "");
  assert.equal(plain.segments, null);
  assert.equal(core.normalizeTile({ id: "x", label: "X", segments: [{ kind: "active", pct: 3 }] }).segments, null, "one tank is not a segmented bar");
  assert.equal(core.normalizeTile({ id: "x", label: "X", segments: "nope" }).segments, null);
  const proto = Object.create({ segments: [{ kind: "active" }, { kind: "reserve" }], subvalue: "inherited" });
  Object.assign(proto, { id: "x", label: "X" });
  const t = core.normalizeTile(proto);
  assert.equal(t.segments, null);
  assert.equal(t.subvalue, "");
});

test("HS262 Herdr steer_core mirror is byte-identical and behaves the same", () => {
  assert.equal(fs.readFileSync(MIRROR, "utf8"), fs.readFileSync(SHARED, "utf8"));
  const raw = { id: "pool-codex", label: "Codex", subvalue: "+1 reset", segments: [{ kind: "active", pct: 40 }, { kind: "reserve" }] };
  assert.deepEqual(mirror.normalizeTile(raw), core.normalizeTile(raw));
});
