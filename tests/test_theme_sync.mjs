// D234: PWA theme sync (PUT /api/preferences) and the theme-aware Show visual quick-steer note.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function load({ theme = null, dark = true, demo = false, saved = undefined, boot = false, standalone = true, visibility = "visible",
  coarse = true, navigator = {}, respond = () => Promise.reject(new Error("offline")) } = {}) {
  const calls = [];
  const listeners = {};
  const attrs = { "data-theme": theme };
  const store = new Map(saved === undefined ? [] : [["steer_theme_v1", saved]]);
  const metas = ["(prefers-color-scheme: light)", "(prefers-color-scheme: dark)"].map(media => {
    const m = { media, content: "" };
    return { getAttribute: k => (k === "media" ? m.media : null), setAttribute: (k, v) => { m[k] = v; }, m };
  });
  const ctx = {
    console,
    setTimeout,
    clearTimeout,
    STEER_CONFIG: { demo_mode: demo },
    matchMedia: q => ({
      matches: q.includes("display-mode") ? standalone : q.includes("pointer") ? coarse : dark, addEventListener() {},
    }),
    navigator,
    fetch: (url, opts) => { calls.push({ url, opts }); return respond(opts); },
    localStorage: {
      getItem: k => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: k => store.delete(k),
    },
    document: {
      documentElement: {
        getAttribute: name => attrs[name] ?? null,
        setAttribute: (name, v) => { attrs[name] = v; },
        removeAttribute: name => { attrs[name] = null; },
        classList: { add() {}, remove() {} },
      },
      querySelectorAll: sel => (sel.includes("theme-color") ? metas : []),
      getElementById: () => null,
      visibilityState: visibility,
      addEventListener: (type, fn) => { listeners[type] = fn; },
    },
  };
  vm.createContext(ctx);
  // theme_boot.js loads first in index.html; settings.js uses its alias map when present.
  const files = (boot ? ["static/js/theme_boot.js"] : []).concat(["static/js/settings.js", "static/js/deck.js"]);
  for (const f of files) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, f), "utf8"), ctx, { filename: f });
  }
  return { ctx, calls, attrs, store, listeners, metas: metas.map(x => x.m) };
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
  assert.deepEqual(JSON.parse(calls[0].opts.body), { theme: "paper", scheme: "light", surface: "phone" });
  assert.deepEqual(JSON.parse(calls[1].opts.body), { theme: "dither", scheme: "light", surface: "phone" });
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
    assert.deepEqual(JSON.parse(calls[0].opts.body), { theme: "dither", scheme, surface: "phone" });
  }
});

test("syncThemePreference is a no-op in demo mode", () => {
  const { ctx, calls } = load({ demo: true });
  ctx.syncThemePreference("kyoto");
  assert.equal(calls.length, 0);
});

test("HS658b: only the foreground installed app reports its theme; tabs, agents and hidden pages never overwrite it", async () => {
  const silent = [
    { standalone: false },
    { visibility: "hidden" },
    { navigator: { webdriver: true } },
    { navigator: { userAgent: "Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/140.0.0.0 Safari/537.36" } },
    { navigator: { standalone: true, webdriver: true } },
  ];
  for (const opts of silent) {
    const { ctx, calls } = load(opts);
    ctx.syncThemePreference("dither");
    assert.equal(calls.length, 0, JSON.stringify(opts));
  }
  // iOS Home Screen app: navigator.standalone counts even where display-mode does not match.
  const { ctx, calls } = load({ standalone: false, navigator: { standalone: true } });
  ctx.syncThemePreference("dither");
  assert.equal(calls.length, 1);
});

// A fake /api/preferences that stores only accepted writes; `up` false answers 503, "offline" rejects.
function fakeServer(stored) {
  const server = { stored, up: true };
  server.respond = opts => {
    if (server.up === "offline") return Promise.reject(new Error("offline"));
    if (!server.up) return Promise.resolve({ ok: false, status: 503 });
    server.stored = JSON.parse(opts.body);
    return Promise.resolve({ ok: true, status: 200 });
  };
  return server;
}
const settle = () => new Promise(r => setTimeout(r, 0));

function foreground(ctx, listeners, state) {
  ctx.document.visibilityState = state;
  listeners.visibilitychange();
}

test("HS658b: a flip seen while hidden is dropped and the foreground app reports what it renders, once per foreground", async () => {
  const server = fakeServer({ theme: "dither", scheme: "light", surface: "phone" });
  const { ctx, calls, listeners } = load({ theme: "dither", visibility: "hidden", respond: server.respond });
  ctx.syncThemePreference("dither");
  assert.equal(calls.length, 0);
  foreground(ctx, listeners, "visible");
  await settle();
  foreground(ctx, listeners, "visible");
  await settle();
  assert.equal(calls.length, 1);
  assert.deepEqual(server.stored, { theme: "dither", scheme: "dark", surface: "phone" });
});

test("HS658b: a failed foreground report stays eligible and the next return corrects the server", async () => {
  for (const failure of [false, "offline"]) {
    const server = fakeServer({ theme: "dither", scheme: "light", surface: "phone" });
    server.up = failure;
    const { ctx, listeners } = load({ theme: "dither", respond: server.respond });
    ctx.syncThemePreference("dither");
    await settle();
    assert.deepEqual(server.stored, { theme: "dither", scheme: "light", surface: "phone" }, String(failure));
    server.up = true;
    foreground(ctx, listeners, "hidden");
    foreground(ctx, listeners, "visible");
    await settle();
    assert.deepEqual(server.stored, { theme: "dither", scheme: "dark", surface: "phone" }, String(failure));
  }
});

test("HS658b: a write by another installed client while hidden is corrected on the next return", async () => {
  const server = fakeServer({ theme: "dither", scheme: "light", surface: "phone" });
  const { ctx, calls, listeners } = load({ theme: "dither", respond: server.respond });
  ctx.syncThemePreference("dither");
  await settle();
  assert.deepEqual(server.stored, { theme: "dither", scheme: "dark", surface: "phone" });
  foreground(ctx, listeners, "hidden");
  server.stored = { theme: "dither", scheme: "light", surface: "phone" };
  foreground(ctx, listeners, "visible");
  await settle();
  assert.equal(calls.length, 2);
  assert.deepEqual(server.stored, { theme: "dither", scheme: "dark", surface: "phone" });
});

test("HS658b: scheme reports send the resolved palette and skip repeats unless forced", async () => {
  const server = fakeServer(null);
  const { ctx, calls } = load({ dark: false, respond: server.respond });
  ctx.syncThemePreference("kyoto");
  await settle();
  assert.deepEqual(server.stored, { theme: "kyoto", scheme: "dark", surface: "phone" });
  ctx.syncThemePreference("kyoto", false);
  assert.equal(calls.length, 1);
  ctx.syncThemePreference("dither", false);
  await settle();
  assert.deepEqual(server.stored, { theme: "dither", scheme: "light", surface: "phone" });
  ctx.syncThemePreference("dither");
  assert.equal(calls.length, 3);
});

test("resolvedThemeScheme mirrors the server mapping (steer_config.SCHEME_PAIRED_THEME_KEYS)", () => {
  for (const [dark, os] of [[false, "light"], [true, "dark"]]) {
    const { ctx } = load({ dark, boot: true });
    assert.equal(ctx.resolvedThemeScheme("dither"), os);
    assert.equal(ctx.resolvedThemeScheme("kyoto"), "dark");
    // HS328: Paper follows the OS, so its agent visuals turn espresso at night instead of arriving cream.
    assert.equal(ctx.resolvedThemeScheme("paper"), os);
    // Retired keys resolve through their survivor.
    assert.equal(ctx.resolvedThemeScheme("classic"), os);
    assert.equal(ctx.resolvedThemeScheme("forest"), "dark");
    assert.equal(ctx.resolvedThemeScheme("ceramic"), os);
  }
});

test("Paper syncs paper-dark at night and paper-light by day", async () => {
  for (const [dark, scheme] of [[true, "dark"], [false, "light"]]) {
    const { ctx, calls } = load({ saved: "paper", dark, boot: true });
    assert.equal(ctx.activeThemeKey(), "paper");
    ctx.syncThemePreference("paper");
    await new Promise(r => setTimeout(r, 0));
    assert.deepEqual(JSON.parse(calls[0].opts.body), { theme: "paper", scheme, surface: "phone" });
  }
});

test("steerThemeKey aliases retired themes to their survivor and allowlists everything else", () => {
  const { ctx } = load({ boot: true });
  assert.deepEqual([...vm.runInContext("STEER_THEMES", ctx)], ["dither", "kyoto", "paper"]);
  const cases = [["classic", "dither"], ["forest", "kyoto"], ["ceramic", "paper"], ["dither", "dither"], ["kyoto", "kyoto"],
    ["paper", "paper"], [null, "dither"], ["", "dither"], ["neon", "dither"], ["constructor", "dither"], ["__proto__", "dither"],
    ["toString", "dither"], ["Kyoto", "dither"]];
  for (const [input, want] of cases) assert.equal(ctx.steerThemeKey(input), want, String(input));
});

test("boot migrates a saved retired theme in localStorage and always sets data-theme", () => {
  const cases = [
    [undefined, "dither", undefined],
    ["classic", "dither", "dither"],
    ["forest", "kyoto", "kyoto"],
    ["ceramic", "paper", "paper"],
    ["kyoto", "kyoto", "kyoto"],
    ["paper", "paper", "paper"],
    ["dither", "dither", "dither"],
    ["neon", "dither", undefined],
  ];
  for (const [saved, theme, stored] of cases) {
    const { attrs, store, metas } = load({ saved, dark: true, boot: true });
    assert.equal(attrs["data-theme"], theme, `data-theme for ${saved}`);
    assert.equal(store.get("steer_theme_v1"), stored, `stored for ${saved}`);
    const colors = { dither: ["#F4F1EA", "#0B0B0C"], kyoto: ["#121520", "#121520"], paper: ["#F5F0E6", "#191613"] }[theme];
    assert.deepEqual(metas.map(m => m.content), colors);
  }
});

test("setTheme keeps the default out of storage, persists the others, and maps retired keys", () => {
  const { ctx, attrs, store, calls } = load({ dark: false, boot: true });
  ctx.triggerHaptic = () => {};
  ctx.setTheme("kyoto");
  assert.equal(attrs["data-theme"], "kyoto");
  assert.equal(store.get("steer_theme_v1"), "kyoto");
  ctx.setTheme("forest");
  assert.equal(attrs["data-theme"], "kyoto");
  ctx.setTheme("dither");
  assert.equal(attrs["data-theme"], "dither");
  assert.equal(store.has("steer_theme_v1"), false);
  assert.deepEqual(calls.map(c => JSON.parse(c.opts.body).theme), ["kyoto", "kyoto", "dither"]);
});

test("the Settings picker offers exactly Dither, Kyoto and Paper", () => {
  const { ctx } = load({ saved: "kyoto", boot: true });
  const html = ctx.renderThemeChipsHtml();
  const keys = [...html.matchAll(/data-theme-key="([a-z]+)"/g)].map(m => m[1]);
  assert.deepEqual(keys, ["dither", "kyoto", "paper"]);
  assert.match(html, /data-theme-key="kyoto" aria-checked="true"/);
  for (const gone of ["classic", "forest", "ceramic"]) assert.doesNotMatch(html, new RegExp(gone));
});

test("Show visual sends the steer-visual note with the active resolved theme", async () => {
  const core = await import(path.join(ROOT, "shared/steer_core.js"));
  for (const [theme, dark, want] of [["kyoto", false, "kyoto / dark"], [null, false, "dither / light"], ["paper", true, "paper / dark"],
    ["paper", false, "paper / light"], ["dither", true, "dither / dark"], ["dither", false, "dither / light"]]) {
    const { ctx } = load({ theme, dark });
    const sent = [];
    Object.assign(ctx, {
      window: { SteerCore: core }, activeDetailItem: null, allItems: [{ code: "D12" }], parkedActionItems: [], snoozedItems: [],
      captureTap() {}, decide: (...args) => sent.push(args),
    });
    ctx.runQuickSteer({}, "D12", "visual", false);
    assert.equal(sent.length, 1);
    const [code, decision, note, atts, links, extra] = sent[0];
    assert.deepEqual([code, decision, atts.length, links.length, extra.intent], ["D12", "steer", 0, 0, "visual"]);
    assert.equal(
      note,
      `Show visual: use skill steer-visual to send a real visual, UI screenshot, or native 390px diagram for this so I can see it clearly (active theme: ${want}; use var(--steer-*) tokens)`,
    );
  }
});

// A fake /api/preferences that keeps one report per surface and resolves the phone's first (desk_d rule).
function surfaceServer() {
  const server = { surfaces: {} };
  server.respond = opts => {
    const body = JSON.parse(opts.body);
    server.surfaces[body.surface || "desktop"] = { theme: body.theme, scheme: body.scheme };
    return Promise.resolve({ ok: true, status: 200 });
  };
  server.effective = () => {
    const e = server.surfaces.phone || server.surfaces.desktop;
    return e ? `${e.theme}-${e.scheme}` : "dither-dark";
  };
  return server;
}

test("surface tagging: reports are tagged phone (iOS Home Screen or touch-first app) or desktop (fine-pointer app)", async () => {
  const cases = [
    [{ standalone: false, coarse: false, navigator: { standalone: true } }, "phone"],
    [{ standalone: true, coarse: true }, "phone"],
    [{ standalone: true, coarse: false }, "desktop"],
  ];
  for (const [opts, want] of cases) {
    const { ctx, calls } = load(opts);
    assert.equal(ctx.themeReportSurface(), want, JSON.stringify(opts));
    ctx.syncThemePreference("dither");
    assert.equal(JSON.parse(calls[0].opts.body).surface, want, JSON.stringify(opts));
  }
});

test("surface tagging: a light desktop app never flips the dark phone; the phone's own scheme flip still lands", async () => {
  const server = surfaceServer();
  const phone = load({ theme: "dither", dark: true, coarse: true, navigator: { standalone: true }, respond: server.respond });
  const desk = load({ theme: "dither", dark: false, coarse: false, respond: server.respond });
  phone.ctx.syncThemePreference("dither");
  desk.ctx.syncThemePreference("dither");
  foreground(desk.ctx, desk.listeners, "hidden");
  foreground(desk.ctx, desk.listeners, "visible");
  await settle();
  assert.deepEqual(server.surfaces, { phone: { theme: "dither", scheme: "dark" }, desktop: { theme: "dither", scheme: "light" } });
  assert.equal(server.effective(), "dither-dark");
  // Daytime on the phone: its own report flips the effective theme to light.
  const day = load({ theme: "dither", dark: false, coarse: true, navigator: { standalone: true }, respond: server.respond });
  day.ctx.syncThemePreference("dither");
  await settle();
  assert.equal(server.effective(), "dither-light");
});

test("surface tagging: a desktop-only operator gets the desktop's theme, and Settings picks report from either surface", async () => {
  const server = surfaceServer();
  const desk = load({ theme: "dither", dark: false, coarse: false, boot: true, respond: server.respond });
  desk.ctx.triggerHaptic = () => {};
  desk.ctx.syncThemePreference("dither");
  await settle();
  assert.equal(server.effective(), "dither-light");
  desk.ctx.setTheme("kyoto");
  await settle();
  assert.equal(server.effective(), "kyoto-dark");
  const phone = load({ theme: "dither", dark: false, coarse: true, boot: true, navigator: { standalone: true }, respond: server.respond });
  phone.ctx.triggerHaptic = () => {};
  phone.ctx.setTheme("paper");
  await settle();
  assert.equal(server.effective(), "paper-light");
});

test("surface tagging: a non-standalone browser tab still never reports, from any surface", () => {
  for (const coarse of [true, false]) {
    const { ctx, calls } = load({ standalone: false, coarse });
    ctx.syncThemePreference("dither");
    assert.equal(calls.length, 0, String(coarse));
  }
});
