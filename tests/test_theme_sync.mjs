// D234: PWA theme sync (PUT /api/preferences) and the theme-aware Show visual quick-steer note.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function load({ theme = null, dark = true, demo = false, saved = undefined, boot = false, standalone = true, visibility = "visible",
  coarse = true, navigator = {}, respond = () => Promise.reject(new Error("offline")), clock = null, hasFocus = undefined } = {}) {
  const calls = [];
  const listeners = {};
  const winListeners = {};
  const media = { dark };
  const attrs = { "data-theme": theme };
  const store = new Map(saved === undefined ? [] : [["steer_theme_v1", saved]]);
  const metas = ["(prefers-color-scheme: light)", "(prefers-color-scheme: dark)"].map(media => {
    const m = { media, content: "" };
    return { getAttribute: k => (k === "media" ? m.media : null), setAttribute: (k, v) => { m[k] = v; }, m };
  });
  const ctx = {
    console,
    setTimeout: clock ? clock.setTimeout : setTimeout,
    clearTimeout: clock ? clock.clearTimeout : clearTimeout,
    window: { addEventListener: (type, fn) => { winListeners[type] = fn; } },
    STEER_CONFIG: { demo_mode: demo },
    matchMedia: q => ({
      matches: q.includes("display-mode") ? standalone : q.includes("pointer") ? coarse : media.dark, addEventListener() {},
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
      ...(hasFocus === undefined ? {} : { hasFocus }),
    },
  };
  vm.createContext(ctx);
  // theme_boot.js loads first in index.html; settings.js uses its alias map when present.
  const files = (boot ? ["static/js/theme_boot.js"] : []).concat(["static/js/settings.js", "static/js/deck.js"]);
  for (const f of files) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, f), "utf8"), ctx, { filename: f });
  }
  return { ctx, calls, attrs, store, listeners, winListeners, media, metas: metas.map(x => x.m) };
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

// A manual clock for the scheme settle timer: timers fire only when advanced.
function manualClock() {
  let now = 0;
  let seq = 0;
  const timers = new Map();
  return {
    setTimeout: (fn, ms = 0) => { const id = ++seq; timers.set(id, { fn, at: now + ms }); return id; },
    clearTimeout: id => { timers.delete(id); },
    advance(ms) {
      now += ms;
      for (const [id, t] of [...timers].sort((a, b) => a[1].at - b[1].at)) {
        if (t.at <= now && timers.delete(id)) t.fn();
      }
    },
    pending: () => timers.size,
  };
}

test("D721: app.js reports an OS scheme change through the settle timer, never straight away", () => {
  const app = fs.readFileSync(path.join(ROOT, "static/js/app.js"), "utf8");
  const wired = app.match(/matchMedia\("\(prefers-color-scheme: dark\)"\)\.addEventListener\("change", ([^;]*)\);/);
  assert.ok(wired, "scheme change listener");
  assert.equal(wired[1], "() => scheduleThemeSchemeSync()");
});

test("D721: a scheme flip followed by hidden, pagehide or blur inside the settle window sends nothing", async () => {
  for (const leave of ["visibilitychange", "pagehide", "blur"]) {
    const clock = manualClock();
    const { ctx, calls, listeners, winListeners, media } = load({ theme: "dither", dark: true, clock });
    media.dark = false;  // iOS app-switcher snapshot
    ctx.scheduleThemeSchemeSync();
    clock.advance(100);
    if (leave === "visibilitychange") foreground(ctx, listeners, "hidden");
    else winListeners[leave]();
    assert.equal(clock.pending(), 0, leave);
    clock.advance(5000);
    await settle();
    assert.equal(calls.length, 0, leave);
  }
});

test("D721: a scheme change that settles visible and focused sends one report with the new scheme", async () => {
  for (const hasFocus of [undefined, () => true]) {
    const clock = manualClock();
    const server = fakeServer({ theme: "dither", scheme: "dark", surface: "phone" });
    const { ctx, calls, media } = load({ theme: "dither", dark: true, clock, hasFocus, respond: server.respond });
    media.dark = false;
    ctx.scheduleThemeSchemeSync();
    clock.advance(200);
    ctx.scheduleThemeSchemeSync();  // a second change restarts the window and still sends once
    clock.advance(449);
    assert.equal(calls.length, 0);
    clock.advance(1);
    await settle();
    assert.equal(calls.length, 1);
    assert.deepEqual(server.stored, { theme: "dither", scheme: "light", surface: "phone" });
    clock.advance(5000);
    assert.equal(calls.length, 1);
  }
});

test("D721: a scheme change while the app is not focused sends nothing until the window is focused again", async () => {
  const clock = manualClock();
  const server = fakeServer({ theme: "dither", scheme: "dark", surface: "phone" });
  const { ctx, calls, media, winListeners } = load({ theme: "dither", dark: true, clock, hasFocus: () => false, respond: server.respond });
  media.dark = false;
  ctx.scheduleThemeSchemeSync();
  clock.advance(5000);
  await settle();
  assert.equal(calls.length, 0);
  winListeners.focus();
  await settle();
  winListeners.focus();  // a repeat focus in the same foreground is skipped
  await settle();
  assert.equal(calls.length, 1);
  assert.deepEqual(server.stored, { theme: "dither", scheme: "light", surface: "phone" });
});

test("D721: a direct report (theme pick or foreground return) supersedes a pending scheme report", async () => {
  const clock = manualClock();
  const { ctx, calls, media } = load({ theme: "dither", dark: true, clock });
  ctx.triggerHaptic = () => {};
  media.dark = false;
  ctx.scheduleThemeSchemeSync();
  ctx.setTheme("kyoto");
  assert.equal(clock.pending(), 0);
  clock.advance(5000);
  await settle();
  assert.deepEqual(calls.map(c => JSON.parse(c.opts.body)), [{ theme: "kyoto", scheme: "dark", surface: "phone" }]);
  // A foreground report (here a repeat visibilitychange to visible) takes over the pending one too.
  const backClock = manualClock();
  const back = load({ theme: "dither", dark: true, clock: backClock });
  back.media.dark = false;
  back.ctx.scheduleThemeSchemeSync();
  foreground(back.ctx, back.listeners, "visible");
  assert.equal(backClock.pending(), 0);
  backClock.advance(5000);
  await settle();
  assert.equal(back.calls.length, 1);
  assert.deepEqual(JSON.parse(back.calls[0].opts.body), { theme: "dither", scheme: "light", surface: "phone" });
});
