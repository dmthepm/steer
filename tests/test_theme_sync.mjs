// D234: PWA theme sync (PUT /api/preferences) and the theme-aware Show visual quick-steer note.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function load({ theme = null, dark = true, demo = false } = {}) {
  const calls = [];
  const ctx = {
    console,
    STEER_CONFIG: { demo_mode: demo },
    matchMedia: () => ({ matches: dark, addEventListener() {} }),
    fetch: (url, opts) => { calls.push({ url, opts }); return Promise.reject(new Error("offline")); },
    document: {
      documentElement: { getAttribute: name => (name === "data-theme" ? theme : null) },
      querySelectorAll: () => [],
      getElementById: () => null,
    },
  };
  vm.createContext(ctx);
  for (const f of ["static/js/settings.js", "static/js/deck.js"]) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, f), "utf8"), ctx, { filename: f });
  }
  return { ctx, calls };
}

test("syncThemePreference PUTs the theme with the OS scheme and swallows network errors", async () => {
  const { ctx, calls } = load({ dark: false });
  ctx.syncThemePreference("paper");
  ctx.syncThemePreference("not-a-theme");
  await new Promise(r => setTimeout(r, 0));
  assert.equal(calls.length, 2);
  assert.equal(calls[0].url, "/api/preferences");
  assert.equal(calls[0].opts.method, "PUT");
  assert.equal(calls[0].opts.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(calls[0].opts.body), { theme: "paper", scheme: "light" });
  assert.deepEqual(JSON.parse(calls[1].opts.body), { theme: "classic", scheme: "light" });
});

test("Dither follows the OS scheme and syncs Carbon (dark) or Riso paper (light) via PUT /api/preferences", async () => {
  for (const [dark, scheme] of [[true, "dark"], [false, "light"]]) {
    const { ctx, calls } = load({ theme: "dither", dark });
    assert.equal(ctx.activeThemeKey(), "dither");
    assert.equal(ctx.resolvedThemeScheme("dither"), scheme);
    ctx.syncThemePreference("dither");
    await new Promise(r => setTimeout(r, 0));
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/api/preferences");
    assert.equal(calls[0].opts.method, "PUT");
    assert.deepEqual(JSON.parse(calls[0].opts.body), { theme: "dither", scheme });
  }
});

test("syncThemePreference is a no-op in demo mode", () => {
  const { ctx, calls } = load({ demo: true });
  ctx.syncThemePreference("kyoto");
  assert.equal(calls.length, 0);
});

test("resolvedThemeScheme mirrors the server mapping", () => {
  const { ctx } = load({ dark: false });
  assert.equal(ctx.resolvedThemeScheme("classic"), "light");
  assert.equal(ctx.resolvedThemeScheme("kyoto"), "dark");
  assert.equal(ctx.resolvedThemeScheme("forest"), "dark");
  assert.equal(ctx.resolvedThemeScheme("ceramic"), "dark");
  assert.equal(ctx.resolvedThemeScheme("paper"), "light");
  assert.equal(ctx.resolvedThemeScheme("dither"), "light");
});

test("Show visual sends the steer-visual note with the active resolved theme", () => {
  for (const [theme, dark, want] of [["kyoto", false, "kyoto / dark"], [null, false, "classic / light"], ["paper", true, "paper / light"],
    ["dither", true, "dither / dark"], ["dither", false, "dither / light"]]) {
    const { ctx } = load({ theme, dark });
    const sent = [];
    ctx.quickSteer = (ev, code, msg) => sent.push([code, msg]);
    ctx.showVisualQuickSteer({}, "D12");
    assert.equal(sent.length, 1);
    assert.equal(sent[0][0], "D12");
    assert.equal(
      sent[0][1],
      `Use skill steer-visual: send a real visual, UI screenshot, or native 390px diagram for this so I can see it clearly (active theme: ${want}; use var(--steer-*) tokens)`,
    );
  }
});
