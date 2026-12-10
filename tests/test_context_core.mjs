// Tap anything: the shared context-ref registry (CONTEXT_KINDS, isContextRef, contextStarters) and the
// stuck-delivery alert wording. One registry, byte-mirrored to Herdr, so both surfaces render the same chips.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

test("shared core and bus are byte-mirrored into Herdr", () => {
  const same = (a, b) => fs.readFileSync(path.join(ROOT, a)).equals(fs.readFileSync(path.join(ROOT, b)));
  assert.ok(same("shared/steer_core.js", "herdr/steer/mods/steer/steer_core.js"));
  assert.ok(same("shared/steer_bus.js", "herdr/steer/mods/steer/steer_bus.js"));
  assert.ok(same("shared/steer_bus.js", "herdr/steer/mods/steer-tabs/steer_bus.js"));
});

test("CONTEXT_KINDS is the frozen seven-kind allowlist", () => {
  assert.deepEqual(Object.keys(core.CONTEXT_KINDS).sort(), ["card", "needs", "outbox", "routine", "setup", "team", "tile"]);
  assert.ok(Object.isFrozen(core.CONTEXT_KINDS));
});

test("isContextRef accepts each kind with its own id grammar", () => {
  for (const ref of [
    { kind: "tile", id: "swap" }, { kind: "tile", id: "disk-root" }, { kind: "needs", id: "needs-you" },
    { kind: "setup", id: "watchers" }, { kind: "routine", id: "catch-up" }, { kind: "outbox", id: "17" },
    { kind: "team", id: "ops" }, { kind: "card", id: "C12" },
  ]) assert.equal(core.isContextRef(ref), true, JSON.stringify(ref));
});

test("isContextRef rejects prototype keys, overlong ids, extra keys and unknown kinds", () => {
  const bad = [
    null, undefined, "tile:swap", ["tile", "swap"], {}, { kind: "tile" }, { id: "swap" },
    { kind: "settings", id: "theme" }, { kind: "constructor", id: "x" }, { kind: "__proto__", id: "x" },
    { kind: "toString", id: "x" }, { kind: "tile", id: "constructor" }, { kind: "tile", id: "prototype" },
    { kind: "tile", id: "__proto__" }, { kind: "tile", id: "a".repeat(65) }, { kind: "tile", id: "Swap" },
    { kind: "tile", id: "" }, { kind: "tile", id: 7 }, { kind: "setup", id: "toString" }, { kind: "setup", id: "nope" },
    { kind: "outbox", id: "0" }, { kind: "outbox", id: "x1" }, { kind: "card", id: "c12" }, { kind: "card", id: "C0" },
    { kind: "card", id: "ABCD12" }, { kind: "tile", id: "swap", label: "Swap 100%" },
    JSON.parse('{"kind":"tile","id":"swap","__proto__":{"x":1}}'),
  ];
  for (const ref of bad) assert.equal(core.isContextRef(ref), false, JSON.stringify(ref));
  assert.equal(core.cleanContextRef({ kind: "tile", id: "swap", extra: 1 }), null);
});

test("contextStarters: plain labels send registry prompts, '…' labels fill, at most 3", () => {
  const crit = core.contextStarters("tile", "swap", "crit");
  assert.deepEqual(crit.map((c) => c.label), ["Audit & propose fix", "What's using swap?…", "Why now?…"]);
  assert.equal(crit[0].send, core.auditFixPrompt("tile", "swap"));
  for (const kind of Object.keys(core.CONTEXT_KINDS)) {
    for (const level of ["ok", "warn", "crit"]) {
      const id = { card: "C12", setup: "teams", outbox: "4" }[kind] || "swap";
      const chips = core.contextStarters(kind, id, level);
      assert.ok(chips.length <= 3, `${kind} ${level}`);
      for (const c of chips) {
        const fills = c.label.endsWith("…");
        assert.equal(Object.keys(c).sort().join(), fills ? "fill,label" : "label,send", c.label);
        if (!fills) assert.ok([core.auditFixPrompt(kind, id), core.setupPrompt(id)].includes(c.send), c.label);
      }
    }
  }
  assert.deepEqual(core.contextStarters("tile", "swap", "ok").map((c) => c.label), ["What's using swap?…", "Why now?…"]);
  assert.deepEqual(core.contextStarters("setup", "other_boxes").map((c) => c.label), ["Set it up", "What would this add?…"]);
  assert.equal(core.contextStarters("setup", "other_boxes")[0].send, core.setupPrompt("other_boxes"));
  assert.equal(core.contextStarters("outbox", "9")[0].send, core.auditFixPrompt("outbox", "9"));
});

test("card context has no starters, and invalid refs have none either", () => {
  assert.deepEqual(core.contextStarters("card", "C12"), []);
  assert.deepEqual(core.contextStarters("tile", "constructor", "crit"), []);
  assert.deepEqual(core.contextStarters("nope", "x"), []);
});

test("contextRefLabel / contextDraftKey mirror the server's kind label", () => {
  assert.equal(core.contextRefLabel({ kind: "tile", id: "swap" }), "Live tile · swap");
  assert.equal(core.contextRefLabel({ kind: "card", id: "C12" }), "Card C12");
  assert.equal(core.contextRefLabel({ kind: "nope", id: "x" }), "");
  assert.equal(core.contextDraftKey({ kind: "outbox", id: "3" }), "ctx:outbox:3");
  assert.equal(core.contextDraftKey({ kind: "tile", id: "__proto__" }), "");
});

test("stuck-delivery alert: old and new wording both recognised and both scoped to Live's machine list", () => {
  for (const text of ["2 held/failed deliveries", "1 message couldn't be delivered", "3 messages couldn't be delivered"]) {
    assert.equal(core.isStuckDeliveryAlert(text), true, text);
    const s = core.scopeAlerts({ alerts: [text], alert_levels: ["warn"] });
    assert.deepEqual(s.machine.map((a) => a.text), [text]);
    assert.equal(s.fleet.length, 0);
  }
  for (const text of ["Disk / at 91%", "messages couldn't be delivered", "2 uncertain push receipt(s)"]) {
    assert.equal(core.isStuckDeliveryAlert(text), false, text);
  }
});

test("needsAlertId maps a Needs you line to one stable slug (text never travels)", () => {
  assert.equal(core.needsAlertId("Host swap under pressure (100%)"), "swap");
  assert.equal(core.needsAlertId("Disk / at 91%"), "disk-root");
  assert.equal(core.needsAlertId("Disk /var at 92%"), "disk-var");
  assert.equal(core.needsAlertId("System orchestrator unverified"), "orchestrator-down-system");
  assert.equal(core.needsAlertId("Product orchestrator unverified"), "orchestrator-down-product");
  assert.equal(core.needsAlertId("Orchestrator offline"), "orchestrator-down");
  assert.equal(core.needsAlertId("Blocked: ops lane waiting on you"), "blocked-agents");
  assert.match(core.needsAlertId("Something new"), /^alert-[a-z0-9]+$/);
  assert.match(core.needsAlertId(null), /^alert-[a-z0-9]+$/);
  assert.deepEqual(
    core.distinctNeedsAlertIds([
      { text: "System orchestrator unverified" },
      { text: "Product orchestrator unverified" },
      { text: "Product orchestrator unverified" },
      { text: "Product-2 orchestrator unverified" },
      { text: "Something new" },
      { text: "Another fallback" },
    ]),
    [
      "orchestrator-down-system",
      "orchestrator-down-product",
      "orchestrator-down-product-3",
      "orchestrator-down-product-2",
      core.needsAlertId("Something new"),
      core.needsAlertId("Another fallback"),
    ],
  );
  // Overlong base slugs still suffix cleanly within the 64-char isAuditId limit without collisions.
  const longAlert = `${"a".repeat(30)} orchestrator unverified`;
  const longIds = core.distinctNeedsAlertIds([{ text: longAlert }, { text: longAlert }]);
  assert.equal(new Set(longIds).size, 2);
  for (const id of longIds) assert.equal(core.isContextRef({ kind: "needs", id }), true, id);
  for (const text of ["Host swap under pressure (100%)", "Disk / at 91%", "Product orchestrator unverified", "anything"]) {
    assert.equal(core.isContextRef({ kind: "needs", id: core.needsAlertId(text) }), true, text);
  }
});
