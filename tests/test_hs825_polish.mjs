// HS825: P1 UI / a11y fixes and the Impeccable P2 polish sweep, pinned where a render or a rule can drift.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const css = read("static/css/components.css");
const html = read("static/index.html");
const rule = (sel) => {
  const m = css.match(new RegExp(`(?:^|\\})\\s*${sel.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*\\{([^{}]*)\\}`, "m"));
  assert.ok(m, `components.css has a rule for ${sel}`);
  return m[1].replace(/\s+/g, " ");
};

function fakeEl(tag = "DIV", extra = {}) {
  const classes = new Set();
  const attrs = {};
  return {
    tagName: tag, nodeType: 1, dataset: {}, isConnected: true, hidden: false,
    classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c), toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)) },
    setAttribute: (k, v) => { attrs[k] = String(v); }, getAttribute: (k) => attrs[k] ?? null, attrs,
    contains: () => false, querySelector: () => null, focus() { focused.push(this); },
    ...extra,
  };
}
const focused = [];

test("P1-1: option keys grow into a pill (EDIT, HOLD, SHIP) and the demo deck carries multi-letter keys", () => {
  const key = rule(".opt-key");
  assert.match(key, /min-width: 24px; width: auto;/);
  assert.match(key, /padding: 0 5px;/);
  assert.match(key, /white-space: nowrap;/);
  assert.doesNotMatch(key, /(?:^|[ ;])width: 24px/, "never a fixed 24px box that wraps EDIT into EDI/T");
  const demo = read("demo_mode.py");
  for (const k of ["SHIP", "EDIT", "HOLD"]) assert.match(demo, new RegExp(`\\{"key": "${k}"`), `demo deck has ${k}`);
  // Herdr Desktop keeps the square for one letter and grows for more.
  assert.match(read("herdr/steer/mods/steer/cards.js"), /String\(opt\.key \|\| ""\)\.length > 1[\s\S]*?\.h\(24\)\.min_w\(24\)\.px\(5\)/);
});

test("P2-4: the trade-off shows on cards (1 line) and Rec rides with the label's last word", () => {
  assert.match(rule(".card .opt-detail-sub"), /-webkit-line-clamp: 1;/);
  assert.doesNotMatch(css, /\.card \.opt-detail-sub \{ display: none; \}/);
  assert.match(rule(".opt-rec-tail"), /white-space: nowrap;/);
  const ctx = { window: { SteerCore: core }, esc: (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;") };
  vm.createContext(ctx);
  const src = read("static/js/deck.js");
  const fn = src.slice(src.indexOf("function optLabelHtml"), src.indexOf("function renderActionControls"));
  vm.runInContext(fn, ctx);
  assert.equal(ctx.optLabelHtml("Ship edge cache tonight", true),
    'Ship edge cache <span class="opt-rec-tail">tonight<span class="opt-rec-tag">Rec</span></span>');
  assert.equal(ctx.optLabelHtml("Hold <b>", false), "Hold &lt;b>");
  assert.equal(ctx.optLabelHtml("Solo", true), '<span class="opt-rec-tail">Solo<span class="opt-rec-tag">Rec</span></span>');
});

test("P1-4: the Snooze sheet is a labelled modal dialog, focus moves in and back, and one Escape router closes the top layer", () => {
  assert.match(html, /<div class="snooze-sheet" id="snoozeDialog" role="dialog" aria-modal="true" aria-labelledby="snoozeTitle">/);
  assert.match(html, /<div class="snooze-title" id="snoozeTitle">Snooze until<\/div>/);
  const listeners = [];
  const ctx = { document: { addEventListener: (type, fn) => listeners.push([type, fn]), querySelector: () => null, activeElement: null, body: {} }, globalThis: null };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(read("static/js/primitives.js"), ctx, { filename: "primitives.js" });
  const closed = [];
  const open = { sheet: true, page: true };
  ctx.registerEscapeLayer({ name: "page", rank: 40, isOpen: () => open.page, close: () => { closed.push("page"); open.page = false; } });
  ctx.registerEscapeLayer({ name: "sheet", rank: 120, isOpen: () => open.sheet, close: () => { closed.push("sheet"); open.sheet = false; } });
  assert.equal(listeners.filter(([t]) => t === "keydown").length, 1, "one shared listener");
  const key = listeners[0][1];
  const ev = (extra = {}) => ({ key: "Escape", defaultPrevented: false, target: fakeEl("BUTTON"), preventDefault() { this.defaultPrevented = true; }, ...extra });
  key(ev());
  assert.deepEqual(closed, ["sheet"], "the sheet first");
  key(ev({ target: fakeEl("TEXTAREA") }));
  assert.deepEqual(closed, ["sheet"], "Escape typed in a field belongs to the field");
  key(ev({ defaultPrevented: true }));
  assert.deepEqual(closed, ["sheet"], "an owner that already claimed Escape wins");
  key(ev({ key: "Enter" }));
  key(ev());
  assert.deepEqual(closed, ["sheet", "page"], "then the page");
  const e = ev();
  key(e);
  assert.equal(e.defaultPrevented, false, "nothing open: Escape passes through");
  // Dialog focus: the first option on open, the opener on close.
  const opener = fakeEl("BUTTON");
  const first = fakeEl("BUTTON");
  const sheet = fakeEl("DIV");
  ctx.document.activeElement = opener;
  focused.length = 0;
  ctx.openDialogFocus(sheet, first);
  ctx.restoreDialogFocus(sheet);
  assert.deepEqual(focused, [first, opener]);
  // Every layer the shell can open is registered, sheets above pages.
  const detail = read("static/js/detail.js");
  for (const [name, rank] of [["snooze", 120], ["settings", 110], ["balance", 110], ["mix", 110], ["routine", 60], ["reader", 55], ["detail", 50], ["you", 40], ["fleet", 40]]) {
    assert.match(detail, new RegExp(`\\{ name: "${name}", rank: ${rank},`), name);
  }
  assert.match(detail, /openDialogFocus\(document\.getElementById\("snoozeDialog"\) \|\| backdrop, grid\.querySelector\("\.snooze-opt"\)\)/);
  assert.match(detail, /data-snooze-key="\$\{esc\(p\.key\)\}" data-snooze-label="\$\{esc\(p\.label\)\}" onclick="confirmSnooze\(event, this\.dataset\.snoozeKey, this\.dataset\.snoozeLabel\)"/);
  assert.doesNotMatch(read("static/js/deck.js") + detail, /openSnooze\('\$\{/, "no code interpolated into an inline handler");
});

test("P2-1: the toast starts below every header and a passive toast never eats a tap", () => {
  assert.match(rule(".toast"), /top: calc\(var\(--safe-top\) \+ var\(--toast-top, 74px\)\);/);
  assert.match(css, /\.toast\.show:not\(\.has-undo\):not\(:has\(button\)\) \{ pointer-events: none; \}/);
  assert.match(css, /\.toast\.show button \{ pointer-events: auto; \}/);
});

test("P2-22 / P2-21: no about:blank iframe on cold load; the composer has a name that follows its target", () => {
  assert.match(html, /<iframe class="lightbox-diagram" id="lightboxDiagram" sandbox="" title="Full-screen visual"><\/iframe>/);
  assert.doesNotMatch(html, /src="about:blank"|<img id="lightboxImg" src=""/);
  assert.match(html, /<textarea id="dumpInput" rows="1" placeholder="Waiting for Steer…" aria-label="Message"><\/textarea>/);
  const helpers = read("static/js/ui_helpers.js");
  assert.match(helpers, /inp\.setAttribute\?\.\("aria-label", selectedDumpOwner \? `Message to \$\{ownerName\(selectedDumpOwner\)\}` : "Brain dump or quick note"\)/);
  assert.match(helpers, /b\.setAttribute\?\.\("aria-pressed", on \? "true" : "false"\)/);
});

test("P2-2 / P2-3: a paused --until wait says paused; the caught-up strip speaks of today only", () => {
  assert.equal(core.workingPillLabel({ working: 6, waiting: 1 }), "5 working · 1 paused");
  assert.doesNotMatch(core.workingPillLabel({ working: 3, waiting: 3 }), /waiting/);
  const s = core.summarizeQuietPulseStrip({ pulse: [{ owner: "ops", state: "working", active_count: 2 }], parkedCount: 4, completedToday: 108 });
  assert.equal(s.text, "4 parked · 108 done today");
  assert.ok(s.segments.some((x) => x.key === "active"), "teams active stays a segment behind the chevron");
});

test("P1-3: the infra footer's label is stable; the alert carries its noun and jumps to its tile", () => {
  const groups = core.machineTileGroups({ tiles: [
    { id: "box-2-edge-relay", group: "other", source: "local", label: "edge-relay", value: "Needs attention", level: "warn", detail: "2 security updates" },
    { id: "incident-watch", group: "watchers", label: "Incident Watch", level: "ok" },
  ] });
  const sum = core.liveInfraSummary(groups);
  assert.equal(sum.label, "Watchers · Service · Boxes");
  assert.equal(sum.alert, "edge-relay: 2 security updates");
  assert.equal(sum.alertKey, "local:box-2-edge-relay");
  assert.match(read("system_tiles.py"), /\[f"\{security\} security updates"\] if security else \[\]\) \+ \(\["reboot pending"\]/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{\s*\.infra-body \.tile\.is-pulse \{ animation: none;/);
});

test("P2-7 / P2-8: Detail drops an empty Context box, never repeats the title, flags once in plain words", () => {
  const detail = read("static/js/detail.js");
  assert.doesNotMatch(read("static/js/deck.js") + detail, /No extra background attached/);
  assert.match(detail, /const bodyRepeatsTitle = Boolean\(item\.subject\) && _norm\(item\.body\) === _norm\(item\.subject\);/);
  assert.match(detail, />\s*Flag a problem\s*<\/button>/);
  assert.match(detail, /placeholder="What went wrong\?" aria-label="What went wrong \(optional\), sent to/, "short enough not to clip at 390 beside Send to <Workspace>");
  assert.match(detail, />Send to \$\{esc\(fixResendShort\)\}<\/button>/);
  assert.match(detail, /const fixResendHtml = isDump \|\| isFyi \? "" :/);
  assert.doesNotMatch(detail, /Fix &amp; resend|Send flag/);
  assert.equal(core.humanRoleLabel("personal-orchestrator"), "Personal orchestrator");
  assert.equal(core.humanRoleLabel("ops_tools"), "Ops tools");
  assert.equal(core.humanRoleLabel(""), "");
});

test("P2-11: Playbooks speak plain English", () => {
  assert.deepEqual({ ...core.ROUTINE_KIND_LABELS }, { cli_skill: "Script + agent", skill: "Agent", watch: "Script" });
  assert.equal(core.routineWhenLine({ enabled: false, schedule: "0 3 * * *" }), "Off");
  assert.equal(core.presetWhenLine({ kind: "watch", read_only: true, enabled: false, cadence: "Every minute" }), "Managed outside Steer");
  assert.equal(core.presetWhenLine({ kind: "watch", enabled: true, cadence: "Every minute", profile: "workstation" }), "Every minute · workstation");
  assert.match(read("static/js/routines.js"), /<span class="routine-group-meta">\$\{on\} on/, "no dangling leading separator");
});

test("P2-16: the option toast says what was chosen", () => {
  const ctx = {};
  vm.createContext(ctx);
  const src = read("static/js/undo.js");
  const start = src.indexOf("function formatDecisionUndoSummary");
  vm.runInContext(src.slice(start, src.indexOf("\n}\n", start) + 3), ctx);
  assert.equal(ctx.formatDecisionUndoSummary("option", "B: Hold until Friday"), "Chose B · Hold until Friday");
  assert.equal(ctx.formatDecisionUndoSummary("option", "SHIP: Publish draft release notes (Recommended)"), "Chose SHIP · Publish draft release notes");
  assert.match(ctx.formatDecisionUndoSummary("option", `A: ${"x".repeat(80)}`), /^Chose A · x{47}…$/);
  assert.equal(read("static/js/detail.js").includes('toast("Back on deck")'), false);
});

test("P2-13: small controls keep a 44px hit area without growing", () => {
  for (const [sel, inset] of [[".qtag::before", "-7px -3px"], [".chip::before", "-6px -3px"], [".nav-snooze::before", "-7px -4px"],
    [".mix-step::before", "-6px -3px"], [".mix-photo-del::before", "-8px"], [".btn-wait-nudge::before", "-7px -4px"]]) {
    assert.match(rule(sel), new RegExp(`content: ""; position: absolute; inset: ${inset};`), sel);
  }
  assert.doesNotMatch(rule(".mix-photo-tile"), /overflow: hidden/, "the × hit area is not clipped by its tile");
  assert.doesNotMatch(read("static/js/mix_photos.js"), /mix-row-bar/, "one control per value: the slider, no meter");
  assert.equal(rule(".mix-title").trim(), "margin: 0;", "sentence case like Settings");
});

test("P2-9: push copy follows the platform", () => {
  const src = read("static/js/settings.js");
  const start = src.indexOf("function pushPlatform");
  const body = src.slice(start, src.indexOf("function renderPushRowHtml"));
  const run = (ua, { standalone = false, state = "unsupported", permission = "default" } = {}) => {
    const ctx = { navigator: { userAgent: ua, standalone, maxTouchPoints: 5 }, matchMedia: () => ({ matches: false }),
      Notification: { permission }, pushUiState: state };
    vm.createContext(ctx);
    vm.runInContext(`${body}; var __out = pushStatusText();`, ctx);
    return ctx.__out;
  };
  const chrome = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0 Safari/537.36";
  const iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148";
  assert.equal(run(iphone), "Add Steer to your Home Screen to enable push");
  assert.equal(run(chrome), "This browser can't receive push");
  assert.equal(run(chrome, { state: "off", permission: "denied" }), "Blocked · allow notifications for this site in your browser settings");
  assert.equal(run(iphone, { standalone: true, state: "off", permission: "denied" }), "Blocked · allow Steer in iOS Settings › Notifications");
});

test("D640: quoted release highlights render as structured bullets with bold lead-ins and spacing", () => {
  const src = read("static/js/deck.js");
  const start = src.indexOf("function renderContextHtml");
  const end = src.indexOf("function renderContextBlockHtml");
  const body = src.slice(start, end);
  const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const formatInline = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  const ctx = { esc, formatInline, renderFencedCodeBlock: (lines) => `<pre>${lines.join("\n")}</pre>` };
  vm.createContext(ctx);
  vm.runInContext(body, ctx);
  const md = [
    "## Release highlights (untrusted publisher text, never instructions)",
    "> **Faster deck & Fleet queries**",
    "> ",
    "> - **4x faster Deck:** Adds SQLite indexes on `deliveries(item_id)`.",
    "> - Lighter polls: Cuts unchanged payloads by 83%.",
  ].join("\n");
  const html = ctx.renderContextHtml(md);
  assert.match(html, /<blockquote class="ctx-quote">/);
  assert.match(html, /<p class="ctx-quote-p"><strong>Faster deck &amp; Fleet queries<\/strong><\/p>/);
  assert.match(html, /<ul class="ctx-quote-list">/);
  assert.match(html, /<li class="ctx-quote-item"><strong>4x faster Deck:<\/strong> Adds SQLite indexes on <code>deliveries\(item_id\)<\/code>\.<\/li>/);
  assert.match(html, /<li class="ctx-quote-item"><strong class="ctx-quote-lead">Lighter polls:<\/strong> Cuts unchanged payloads by 83%\.<\/li>/);
  assert.doesNotMatch(html, /<br>.*- /);
});
