/**
 * iOS standalone WebKit .detail-page regressions:
 * 1. Standalone 100vh chin + visualViewport.offsetTop pan keyboard tracking for shared .composer-dock.
 * 2. Single-image Detail gallery stays non-scrolling (no nested scroll-snap) with eager/sync image decode.
 * 3. A stale reopen height never squishes a sheet, and the page re-measures on reopen, resize and sheet open.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function makeNode(tag, classes = [], { rect = null } = {}) {
  const cls = new Set(classes);
  const props = Object.create(null);
  const listeners = new Map();
  const children = [];
  const node = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: "",
    value: "",
    offsetHeight: 118,
    scrollHeight: 42,
    parentElement: null,
    dataset: {},
    classList: {
      add: (...c) => c.forEach((x) => cls.add(x)),
      remove: (...c) => c.forEach((x) => cls.delete(x)),
      toggle: (c, on) => { const v = on === undefined ? !cls.has(c) : Boolean(on); if (v) cls.add(c); else cls.delete(c); return v; },
      contains: (c) => cls.has(c),
    },
    style: {
      props,
      setProperty(k, v) { props[k] = String(v); },
      removeProperty(k) { delete props[k]; },
    },
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    dispatch(ev, payload = {}) {
      for (const fn of listeners.get(ev) || []) fn(payload);
    },
    getBoundingClientRect: () => rect || { top: 0, bottom: 0, width: 0, height: 0 },
    closest: (sel) => {
      let cur = node;
      while (cur) {
        if (sel === ".composer-dock" && cur.classList.contains("composer-dock")) return cur;
        if (sel === ".detail-page.open" && cur.classList.contains("detail-page") && cur.classList.contains("open")) return cur;
        cur = cur.parentElement;
      }
      return null;
    },
    contains: (other) => other === node || children.includes(other),
    querySelector: (sel) => children.find((c) => c._matches?.(sel)) || null,
    querySelectorAll: () => [],
    setAttribute() {},
    _children: children,
  };
  return node;
}

function loadUiHelpers({ docks = [], innerHeight = 812, clientHeight = 812, vv = null } = {}) {
  const root = makeNode("HTML");
  root.clientHeight = clientHeight;
  const timers = [];
  const rafs = [];
  const cancelledRafs = [];
  const docListeners = new Map();
  const winListeners = new Map();
  const ctx = {
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Set,
    Map,
    Date,
    RegExp,
    JSON,
    requestAnimationFrame: (fn) => { rafs.push(fn); return rafs.length; },
    cancelAnimationFrame: (id) => { cancelledRafs.push(id); },
    setTimeout: (fn, ms) => { const id = timers.length + 1; timers.push({ id, ms, fn, cleared: false }); return id; },
    clearTimeout: (id) => { const t = timers.find((x) => x.id === id); if (t) t.cleared = true; },
    window: {
      innerHeight,
      visualViewport: vv,
      matchMedia: () => ({ matches: false }),
      addEventListener: (ev, fn) => {
        if (!winListeners.has(ev)) winListeners.set(ev, []);
        winListeners.get(ev).push(fn);
      },
      scrollTo() {},
    },
    document: {
      documentElement: root,
      activeElement: null,
      body: { style: {} },
      querySelector: () => null,
      querySelectorAll: (sel) => (sel === ".composer-dock" ? docks : []),
      getElementById: () => null,
      addEventListener: (ev, fn) => {
        if (!docListeners.has(ev)) docListeners.set(ev, []);
        docListeners.get(ev).push(fn);
      },
    },
    triggerHaptic() {},
    bindSubmitShortcut() {},
    syncComposer() {},
    selectedDumpOwner: "",
    dumpAttachments: [],
    dumpLinks: [],
    composerExpanded: false,
    DRAFT_KEY: "draft",
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/ui_helpers.js"), "utf8"), ctx, { filename: "ui_helpers.js" });
  return { ctx, root, timers, rafs, cancelledRafs, docListeners, winListeners };
}

function makeSheetDock({ sheetRect, expanded = false } = {}) {
  const sheet = makeNode("DIV", ["detail-page", "routine-page", "open"], { rect: sheetRect });
  const dock = makeNode("FORM", ["composer-dock", "routine-dock", ...(expanded ? ["is-expanded"] : [])]);
  dock.parentElement = sheet;
  const box = makeNode("DIV", ["composer"]);
  box._matches = (s) => s === ".composer";
  const ta = makeNode("TEXTAREA");
  ta._matches = (s) => s === "textarea";
  ta.parentElement = dock;
  const send = makeNode("BUTTON", ["send-circle"]);
  send._matches = (s) => s === ".send-circle";
  dock._children.push(box, ta, send);
  return { sheet, dock, box, ta, send };
}

test("standalone 100vh chin + vv.offsetTop pan keeps sheet dock flush above keyboard", () => {
  // Layer A fallback (unshrunk standalone 100vh sheet = 874px while innerHeight = 812, vv = 430 @ offsetTop 100):
  const { sheet, dock, ta } = makeSheetDock({ sheetRect: { top: 0, bottom: 874, width: 390, height: 874 } });
  const { ctx, root } = loadUiHelpers({
    docks: [dock],
    innerHeight: 812,
    clientHeight: 812,
    vv: { height: 430, offsetTop: 100, width: 390 },
  });
  ctx.document.activeElement = ta; // the keyboard is up because this field has focus
  ctx.updateDockKeyboardOffset();
  assert.equal(root.classList.contains("kb-open"), true);
  assert.equal(root.style.props["--vv-top"], "100px");
  assert.equal(root.style.props["--vv-height"], "430px");
  // visBottom = 100 + 430 = 530; unshrunk sheet bottom = 874 -> exact lift is 344px (NOT 282px, zero 62px bury!)
  assert.equal(dock.style.props["--kb-offset"], "344px");
  assert.equal(sheet.style.props["--kb-offset"], "344px");
  assert.equal(dock.classList.contains("kb-open"), true);
  assert.equal(dock.style.props["--vv-top"], undefined, "collapsed dock never gets --vv-top");

  // Layer B active (CSS pins .detail-page.open to top: 100px, height: 430px -> bottom: 530):
  // dock sits at bottom: 0 of the pinned sheet with zero double-lift!
  const pinned = makeSheetDock({ sheetRect: { top: 100, bottom: 530, width: 390, height: 430 }, expanded: true });
  const env2 = loadUiHelpers({
    docks: [pinned.dock],
    innerHeight: 812,
    clientHeight: 812,
    vv: { height: 430, offsetTop: 100, width: 390 },
  });
  env2.ctx.document.activeElement = pinned.ta;
  env2.ctx.updateDockKeyboardOffset();
  assert.equal(env2.root.classList.contains("kb-open"), true);
  assert.equal(pinned.dock.style.props["--kb-offset"], "0px", "no double-lift when sheet already ends at visBottom");
  assert.equal(pinned.sheet.style.props["--kb-offset"], "0px");
  assert.equal(pinned.dock.style.props["--vv-top"], "0px", "expanded dock inside vv-pinned sheet avoids double top offset");
});

test("large iOS vv.offsetTop pan never falsely closes kbOpen, while closed safe-area delta stays 0", () => {
  const { dock, ta } = makeSheetDock({ sheetRect: { top: 0, bottom: 812, width: 390, height: 812 } });
  const { ctx, root } = loadUiHelpers({
    docks: [dock],
    innerHeight: 812,
    clientHeight: 812,
    // rawKb = 812 - 430 - 340 = 42 <= 60, yet viewport shrank by 382px (> 120px)
    vv: { height: 430, offsetTop: 340, width: 390 },
  });
  ctx.document.activeElement = ta;
  ctx.updateDockKeyboardOffset();
  assert.equal(root.classList.contains("kb-open"), true, "large native pan keeps kbOpen true");
  assert.equal(dock.classList.contains("kb-open"), true);
  assert.equal(dock.style.props["--kb-offset"], "42px");

  // Closed keyboard with 34px iOS standalone bottom safe-area delta -> kbOpen stays false, offset 0px.
  ctx.window.visualViewport = { height: 778, offsetTop: 0, width: 390 };
  ctx.updateDockKeyboardOffset();
  assert.equal(root.classList.contains("kb-open"), false);
  assert.equal(root.style.props["--kb-offset"], "0px");
  assert.equal(dock.classList.contains("kb-open"), false);
  assert.equal(dock.style.props["--kb-offset"], "0px");
});

test("dock focus schedules multi-step keyboard sync (rAF + 80/220/420ms) and expands Home dock with --vv-top", () => {
  const homeDock = makeNode("DIV", ["composer-dock", "is-expanded"]);
  homeDock.id = "composerDock";
  const { sheet, dock, ta } = makeSheetDock({ sheetRect: { top: 0, bottom: 844, width: 390, height: 844 } });
  const env = loadUiHelpers({
    docks: [homeDock, dock],
    innerHeight: 812,
    clientHeight: 812,
    vv: { height: 430, offsetTop: 100, width: 390 },
  });
  const { ctx, timers, rafs } = env;
  ctx.syncComposer = () => {};
  ctx.initComposerDock(dock, { submit() {} });
  ta.dispatch("focus");
  assert.equal(rafs.length, 1);
  assert.deepEqual(timers.map((t) => t.ms), [80, 220, 420]);

  ctx.document.activeElement = ta;
  ctx.updateDockKeyboardOffset();
  assert.equal(homeDock.style.props["--vv-top"], "100px", "expanded Home dock keeps vvTop");
  assert.equal(homeDock.style.props["--kb-offset"], "282px");
  assert.equal(sheet.style.props["--kb-offset"], "314px");
  assert.equal(env.root.style.props["--vv-bottom"], "530px", "root publishes exact visBottom for Home dock top-pinning");
});

test("Home and reply docks pin to visualViewport bottom/box while kb-open and re-sync on long input", () => {
  const css = fs.readFileSync(path.join(ROOT, "static/css/components.css"), "utf8");
  assert.match(
    css,
    /html\.kb-open\s+#composerDock:not\(\.is-expanded\),\s*html\.kb-open\s+\.reply-dock\.is-home:not\(\.is-expanded\)\s*\{[^}]*top:\s*var\(--vv-bottom,\s*auto\);[^}]*bottom:\s*auto;[^}]*transform:\s*translateY\(-100%\);/,
    "collapsed Home/reply docks pin bottom edge to --vv-bottom instead of standalone 100vh bottom chin",
  );
  assert.match(
    css,
    /html\.kb-open\s+#composerDock\.is-expanded,\s*html\.kb-open\s+\.reply-dock\.is-home\.is-expanded\s*\{[^}]*top:\s*var\(--vv-top,\s*0px\);[^}]*height:\s*var\(--vv-height,\s*100%\);[^}]*bottom:\s*auto;[^}]*padding-top:\s*calc\(env\(safe-area-inset-top\)\s*\+\s*8px\);[^}]*padding-bottom:\s*8px;/,
    "expanded Home/reply docks pin to visualViewport box while preserving safe-area-inset-top",
  );

  // Short visualViewport (tall 3rd-party keyboard + accessory bar or landscape) caps textarea below chrome.
  const { dock, ta } = makeSheetDock({ sheetRect: { top: 100, bottom: 360, width: 390, height: 260 } });
  ta.scrollHeight = 400;
  const env = loadUiHelpers({
    docks: [dock],
    innerHeight: 840,
    clientHeight: 840,
    vv: { height: 260, offsetTop: 0, width: 390 },
  });
  const { ctx, root, timers, rafs } = env;
  ctx.initComposerDock(dock, { submit() {} });
  ctx.document.activeElement = ta;
  ctx.updateDockKeyboardOffset();
  assert.equal(root.classList.contains("kb-open"), true);
  assert.equal(root.style.props["--vv-bottom"], "260px");
  assert.equal(ta.style.height, "90px", "collapsed textarea stays clear of top status bar in short viewports");

  // Long voice dump / paste while kb-open re-syncs keyboard tracking (debounced, clearing prior timers).
  const beforeTimers = timers.length;
  const beforeRafs = rafs.length;
  ta.value = "A long dictated thought that expands the box all at once.";
  ta.dispatch("input");
  for (const fn of env.docListeners.get("input") || []) fn({ target: ta });
  assert.equal(rafs.length, beforeRafs + 1);
  assert.deepEqual(timers.slice(beforeTimers).map((t) => t.ms), [80, 220, 420]);
});

test("single-image Detail gallery omits horizontal scroll-snap and uses eager/sync decoding", () => {
  const css = fs.readFileSync(path.join(ROOT, "static/css/components.css"), "utf8");
  const baseGallery = css.match(/\.gallery\s*\{([^}]*)\}/);
  assert.ok(baseGallery, ".gallery rule exists");
  assert.match(baseGallery[1], /display:\s*block/);
  assert.doesNotMatch(baseGallery[1], /overflow-x:\s*auto|scroll-snap-type|-webkit-overflow-scrolling/);

  const multiGallery = css.match(/\.gallery\.multi\s*\{([^}]*)\}/);
  assert.ok(multiGallery, ".gallery.multi rule exists");
  assert.match(multiGallery[1], /overflow-x:\s*auto/);
  assert.match(multiGallery[1], /scroll-snap-type:\s*x mandatory/);
  assert.match(multiGallery[1], /-webkit-overflow-scrolling:\s*touch/);

  // Layer B rule pins open .detail-page with a .composer-dock to the visual viewport when kb-open.
  assert.match(
    css,
    /html\.kb-open\s+\.detail-page\.open:has\(\.composer-dock\)\s*\{[^}]*top:\s*var\(--vv-top,\s*0px\);[^}]*height:\s*var\(--vv-height,\s*100%\);[^}]*bottom:\s*auto;/,
  );

  // Check detail.js single-image markup + eager/sync + post-open repaint helper.
  const detailJs = fs.readFileSync(path.join(ROOT, "static/js/detail.js"), "utf8");
  assert.match(detailJs, /class="gallery\$\{mc > 1 \? ' multi' : ''\}"/);
  assert.match(detailJs, /<img class="card-img\$\{m\.svg \? ' is-svg' : ''\}"[^>]*loading="eager" decoding="sync"/);
  assert.match(detailJs, /_ensureDetailImagesPainted\(page\)/);
});

// iPhone 390x844 Home Screen app. After an app switch iOS can report visualViewport.height ~290 with no
// keyboard, which squished Fleet into the top third and showed Home underneath.
function reopenEnv(vv, { active = null } = {}) {
  const { sheet, dock, ta } = makeSheetDock({ sheetRect: { top: 0, bottom: 844, width: 390, height: 844 } });
  const env = loadUiHelpers({ docks: [dock], innerHeight: 844, clientHeight: 844, vv: { offsetTop: 0, width: 390, ...vv } });
  env.ctx.document.activeElement = active === "ta" ? ta : active;
  env.ctx.updateDockKeyboardOffset();
  return { ...env, sheet, dock, ta, props: env.root.style.props };
}

test("iOS reopen: a stale 290px reopen height with nothing focused is no keyboard and never sizes a sheet", () => {
  const { root, props, dock, sheet } = reopenEnv({ height: 290, scale: 1 });
  assert.equal(root.classList.contains("kb-open"), false, "no keyboard without a focused field");
  assert.equal(props["--sheet-max-height"], "844px", "the sheet keeps the whole screen, not 290px");
  assert.equal(props["--kb-offset"], "0px");
  assert.equal(dock.classList.contains("kb-open"), false);
  assert.equal(dock.style.props["--kb-offset"], "0px");
  assert.equal(sheet.style.props["--kb-offset"], undefined);
  // A focused control that raises no keyboard changes nothing.
  for (const type of ["button", "checkbox", "radio", "file", "hidden", "submit"]) {
    const input = makeNode("INPUT");
    input.type = type;
    const env = reopenEnv({ height: 290, scale: 1 }, { active: input });
    assert.equal(env.props["--sheet-max-height"], "844px", type);
    assert.equal(env.root.classList.contains("kb-open"), false, type);
  }
});

test("iOS reopen: the standalone chin and a pinch zoom still cap the sheet to what is visible", () => {
  const chin = reopenEnv({ height: 790, scale: 1 });
  assert.equal(chin.props["--sheet-max-height"], "790px", "bottom bars clear the 54px chin");
  assert.equal(chin.root.classList.contains("kb-open"), false);
  const edge = reopenEnv({ height: 704, scale: 1 });
  assert.equal(edge.props["--sheet-max-height"], "704px", "140px short is still a chin, not a stale height");
  const zoom = reopenEnv({ height: 520, scale: 1.6 });
  assert.equal(zoom.props["--sheet-max-height"], "520px", "tabs stay reachable at zoom");
  assert.equal(zoom.props["--vv-height"], "520px");
  const slight = reopenEnv({ height: 600, scale: 1.03 });
  assert.equal(slight.props["--sheet-max-height"], "600px", "just past 1.02 counts as zoomed");
  const unzoomed = reopenEnv({ height: 600, scale: 1.02 });
  assert.equal(unzoomed.props["--sheet-max-height"], "844px", "1.02 is still unzoomed");
});

test("iOS reopen: a real keyboard on a focused field still opens, lifts and pins as before", () => {
  const kb = reopenEnv({ height: 460, scale: 1 }, { active: "ta" });
  assert.equal(kb.root.classList.contains("kb-open"), true);
  assert.equal(kb.props["--kb-offset"], "384px");
  assert.equal(kb.props["--vv-height"], "460px");
  assert.equal(kb.props["--sheet-max-height"], "460px");
  assert.equal(kb.dock.classList.contains("kb-open"), true);
  assert.equal(kb.dock.style.props["--kb-offset"], "384px", "dock rides above the keyboard on the unpinned sheet");
  assert.equal(kb.sheet.style.props["--kb-offset"], "384px");
  const text = makeNode("INPUT");
  text.type = "text";
  const editable = makeNode("DIV");
  editable.isContentEditable = true;
  for (const [name, el] of [["text input", text], ["contentEditable", editable]]) {
    const env = reopenEnv({ height: 460, scale: 1 }, { active: el });
    assert.equal(env.root.classList.contains("kb-open"), true, name);
    assert.equal(env.props["--sheet-max-height"], "460px", name);
  }
  const css = fs.readFileSync(path.join(ROOT, "static/css/components.css"), "utf8");
  const guard = css.match(/@media \(display-mode: standalone\), \(display-mode: fullscreen\) \{([\s\S]*?)\n\}/);
  assert.ok(guard, "standalone guard exists");
  assert.match(guard[1], /\.detail-page \{ height: 100vh; max-height: var\(--sheet-max-height, 100%\); \}/);
  assert.doesNotMatch(guard[1], /--vv-height/, "a sheet is never sized by the raw visual viewport");
  assert.match(css, /html\.kb-open \.detail-page\.open:has\(\.composer-dock\) \{\n  top: var\(--vv-top, 0px\);\n  height: var\(--vv-height, 100%\);/);
});

test("iOS reopen: inline-field keyboard scrolling keeps its old rule after the shared editable check", () => {
  const { ctx } = loadUiHelpers({ vv: { height: 812, offsetTop: 0 } });
  const field = (tag, type) => { const n = makeNode(tag); if (type) n.type = type; return n; };
  assert.equal(ctx._isInlineEditable(field("TEXTAREA")), true);
  assert.equal(ctx._isInlineEditable(field("INPUT", "text")), true);
  assert.equal(ctx._isInlineEditable(field("INPUT", "checkbox")), false);
  const editable = field("DIV");
  editable.isContentEditable = true;
  assert.equal(ctx._isInlineEditable(editable), false, "contentEditable never scrolls as an inline field");
  assert.equal(ctx._isEditableActive(editable), true);
  const { ta } = makeSheetDock({ sheetRect: { top: 0, bottom: 812, width: 390, height: 812 } });
  assert.equal(ctx._isInlineEditable(ta), false, "a dock's own field is the dock's to pin");
  assert.equal(ctx._isEditableActive(ta), true, "but it can raise the keyboard");
  assert.equal(ctx._isEditableActive(null), false);
});

test("iOS reopen: reopen, resize, turn, focus and pageshow re-measure until settled, leaving no timers behind", () => {
  const env = reopenEnv({ height: 290, scale: 1 });
  const { ctx, timers, rafs, cancelledRafs, docListeners, winListeners } = env;
  for (const ev of ["pageshow", "focus", "resize", "orientationchange"]) {
    assert.deepEqual(winListeners.get(ev), [ctx.scheduleViewportSync], ev);
  }
  const fire = (state) => { ctx.document.visibilityState = state; for (const fn of docListeners.get("visibilitychange")) fn({}); };
  const live = () => timers.filter((t) => !t.cleared && !t.fired && t.ms >= 120);
  const step = (t) => { t.fired = true; t.fn(); };
  delete env.props["--sheet-max-height"];
  fire("visible");
  assert.equal(env.props["--sheet-max-height"], "844px", "measured at once on reopen");
  assert.equal(rafs.length, 1);
  assert.deepEqual(live().map((t) => t.ms), [120, 360]);
  // iOS settles on a short chin height a moment later; the 120ms check catches it.
  ctx.window.visualViewport = { height: 790, offsetTop: 0, scale: 1 };
  step(live()[0]);
  assert.equal(env.props["--sheet-max-height"], "790px");
  // A new call replaces the pending checks; hiding cancels them all.
  ctx.scheduleViewportSync();
  assert.deepEqual(live().map((t) => t.ms), [120, 360], "never more than one set of checks");
  assert.deepEqual(cancelledRafs, [1]);
  fire("hidden");
  assert.deepEqual(live(), [], "hidden leaves no pending checks");
  assert.deepEqual(cancelledRafs, [1, 2]);
  // The frame check re-measures too.
  ctx.window.visualViewport = { height: 844, offsetTop: 0, scale: 1 };
  for (const fn of winListeners.get("resize")) fn({});
  rafs[rafs.length - 1]();
  assert.equal(env.props["--sheet-max-height"], "844px");
  // A re-sync never scrolls the field being edited (skipActiveScroll).
  const field = makeNode("INPUT", [], { rect: { top: 700, bottom: 740, width: 300, height: 40 } });
  field.type = "text";
  let scrolled = 0;
  ctx.window.scrollBy = () => { scrolled += 1; };
  ctx.document.activeElement = field;
  ctx.window.visualViewport = { height: 460, offsetTop: 0, scale: 1 };
  fire("visible");
  for (const t of live()) step(t);
  rafs[rafs.length - 1]();
  assert.equal(env.root.classList.contains("kb-open"), true);
  assert.equal(scrolled, 0);
  ctx.updateDockKeyboardOffset();
  assert.equal(scrolled, 1, "the field is below the keyboard, so a plain sync would scroll it");
});

test("iOS reopen: every sheet open or close re-measures through _syncBodyOverflow", () => {
  const src = fs.readFileSync(path.join(ROOT, "static/js/state.js"), "utf8");
  const body = src.match(/\nfunction _syncBodyOverflow\(\) \{[\s\S]*?\n\}\n/);
  assert.ok(body, "_syncBodyOverflow exists");
  let syncs = 0;
  const style = {};
  const ctx = {
    scheduleViewportSync: () => { syncs += 1; },
    window: { scrollY: 0, scrollTo() {} },
    document: { getElementById: () => null, documentElement: { style: {} }, body: { style } },
  };
  vm.createContext(ctx);
  vm.runInContext("let _bodyScrollLockY = null;" + body[0], ctx);
  ctx._syncBodyOverflow();
  assert.equal(syncs, 1);
  delete ctx.scheduleViewportSync;
  ctx._syncBodyOverflow();
  assert.equal(syncs, 1, "safe before ui_helpers.js has loaded");
});
