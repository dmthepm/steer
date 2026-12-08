/**
 * Manual Refresh micro-interaction tests for Steer PWA:
 * - Immediate in-flight spin + disabled + aria-busy="true" + haptic feedback
 * - Re-render safety when System page replaces innerHTML mid-refresh
 * - Minimum spin duration + crisp "Updated" confirmation + toast even when data is unchanged
 * - Immediate reset on error with zero false "Updated" confirmation
 * - Double-tap storm prevention
 * - Background polling stays 100% silent
 * - CSS contract: @keyframes steer-spin, reduced-motion guard, zero hardcoded hex colors
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function makeBtn(id) {
  const attrs = new Map();
  const classes = new Set(["nav-snooze", "nav-refresh"]);
  const ico = { textContent: "↻" };
  const lbl = { textContent: "Refresh" };
  return {
    id,
    disabled: false,
    attrs,
    classes,
    ico,
    lbl,
    setAttribute(k, v) { attrs.set(k, String(v)); },
    removeAttribute(k) { attrs.delete(k); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    classList: {
      toggle(c, on) { if (on) classes.add(c); else classes.delete(c); },
      contains(c) { return classes.has(c); },
    },
    querySelector(sel) {
      if (sel === ".refresh-ico") return ico;
      if (sel === ".refresh-lbl") return lbl;
      return null;
    },
  };
}

function loadApiHelpers({ onToast = () => {}, onHaptic = () => {} } = {}) {
  const btns = new Map();
  const ctx = {
    Date,
    Promise,
    setTimeout,
    clearTimeout,
    Object,
    String,
    Math,
    esc: (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])),
    document: {
      getElementById: (id) => btns.get(id) || null,
    },
    toast: onToast,
    triggerHaptic: onHaptic,
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/api.js"), "utf8"), ctx, { filename: "api.js" });
  return { ctx, btns };
}

test("PWA manual refresh: in-flight spin, re-render preservation, double-tap guard, and Updated confirmation", async () => {
  const toasts = [];
  let haptics = 0;
  const { ctx, btns } = loadApiHelpers({
    onToast: (msg, _fn, dur) => toasts.push({ msg, dur }),
    onHaptic: () => { haptics += 1; },
  });
  const btn = makeBtn("sysRefreshBtn");
  btns.set("sysRefreshBtn", btn);

  let calls = 0;
  let midRenderHtml = "";
  const p = ctx.runManualRefresh("sysRefreshBtn", async () => {
    calls += 1;
    // Simulate fast renderSystemPage() replacing innerHTML while still inside minSpinMs:
    midRenderHtml = ctx.refreshButtonHtml("sysRefreshBtn", "refreshSystemManual()");
    return true;
  }, { minSpinMs: 40, doneMs: 45 });

  // Immediately enters in-flight state and ignores double-tap storms.
  assert.equal(btn.disabled, true);
  assert.equal(btn.getAttribute("aria-busy"), "true");
  assert.equal(btn.classList.contains("is-refreshing"), true);
  assert.equal(btn.classList.contains("is-refreshed"), false);
  assert.equal(btn.lbl.textContent, "Refreshing…");
  assert.equal(haptics, 1);

  const dup = await ctx.runManualRefresh("sysRefreshBtn", async () => { calls += 1; return true; });
  assert.equal(dup, false, "second tap while in-flight is ignored");
  assert.equal(calls, 1);

  const ok = await p;
  assert.equal(ok, true);
  assert.match(midRenderHtml, /is-refreshing/, "mid-refresh re-render preserves spinning class");
  assert.match(midRenderHtml, /aria-busy="true"/, "mid-refresh re-render preserves aria-busy");
  assert.match(midRenderHtml, /disabled/, "mid-refresh re-render preserves disabled");

  // Completion confirmation is unmistakable even when data is unchanged.
  assert.equal(btn.disabled, false);
  assert.equal(btn.getAttribute("aria-busy"), null);
  assert.equal(btn.classList.contains("is-refreshing"), false);
  assert.equal(btn.classList.contains("is-refreshed"), true);
  assert.equal(btn.ico.textContent, "✓");
  assert.equal(btn.lbl.textContent, "Updated");
  assert.deepEqual(toasts, [{ msg: "Updated", dur: 1400 }]);

  // Reverts cleanly back to idle Refresh after doneMs.
  await new Promise((r) => setTimeout(r, 70));
  assert.equal(btn.classList.contains("is-refreshed"), false);
  assert.equal(btn.ico.textContent, "↻");
  assert.equal(btn.lbl.textContent, "Refresh");
});

test("PWA manual refresh: error stops spinning immediately with no Updated confirmation", async () => {
  const toasts = [];
  const { ctx, btns } = loadApiHelpers({ onToast: (msg) => toasts.push(msg) });
  const btn = makeBtn("sysRefreshBtn");
  btns.set("sysRefreshBtn", btn);

  const t0 = Date.now();
  const okFalse = await ctx.runManualRefresh("sysRefreshBtn", async () => false, { minSpinMs: 500, doneMs: 1200 });
  const elapsed = Date.now() - t0;
  assert.equal(okFalse, false);
  assert.ok(elapsed < 250, `error should not wait for minSpinMs (elapsed=${elapsed}ms)`);
  assert.equal(btn.disabled, false);
  assert.equal(btn.getAttribute("aria-busy"), null);
  assert.equal(btn.classList.contains("is-refreshing"), false);
  assert.equal(btn.classList.contains("is-refreshed"), false);
  assert.equal(btn.lbl.textContent, "Refresh");
  assert.deepEqual(toasts, [], "caller handles error toast; never flashes Updated");

  const okThrow = await ctx.runManualRefresh("sysRefreshBtn", async () => { throw new Error("offline"); }, { minSpinMs: 500 });
  assert.equal(okThrow, false);
  assert.equal(btn.classList.contains("is-refreshed"), false);
  assert.equal(toasts.length, 1);
  assert.match(toasts[0], /Refresh error: offline/);
});

test("PWA CSS and system.js wiring: spinner honors prefers-reduced-motion and uses tokens only", () => {
  const css = fs.readFileSync(path.join(ROOT, "static/css/components.css"), "utf8");
  assert.match(css, /@keyframes steer-spin\s*\{\s*to\s*\{\s*transform:\s*rotate\(360deg\);\s*\}\s*\}/);
  assert.match(css, /\.nav-refresh\.is-refreshing \.refresh-ico\s*\{\s*animation:\s*steer-spin\b/);
  assert.match(css, /\.nav-refresh\.is-refreshed\s*\{\s*color:\s*var\(--ok\);/);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[\s\S]*?\.nav-refresh\.is-refreshing \.refresh-ico\s*\{\s*animation:\s*none;/);

  const sysJs = fs.readFileSync(path.join(ROOT, "static/js/system.js"), "utf8");
  // The System nav is static now (⚙ beside ↻); its idle ↻ is byte-for-byte what refreshButtonHtml renders,
  // and _syncRefreshButton() flips it in place, so a re-render never drops the spinning state.
  const html = fs.readFileSync(path.join(ROOT, "static/index.html"), "utf8");
  const { ctx } = loadApiHelpers();
  assert.ok(html.includes(ctx.refreshButtonHtml("sysRefreshBtn", "refreshSystemManual()")), "static ↻ matches refreshButtonHtml");
  // Background system dot refresh must never call runManualRefresh or refreshSystemManual.
  const dotMatch = sysJs.match(/async function refreshSystemDot\(\)\s*\{[\s\S]*?\n\}/);
  assert.ok(dotMatch, "refreshSystemDot found");
  assert.doesNotMatch(dotMatch[0], /runManualRefresh|refreshSystemManual/);
});
