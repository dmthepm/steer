// Tap anything in the PWA: ONE contextual composer (context_composer.js), the inline stuck-deliveries list
// (stuck_deliveries.js) and the quiet cross-card `>_` in Card Detail. Triggers carry kind / id in data-*
// only, sends go through POST /api/dump with a validated context_ref and the 12s Undo, and every in-flight
// key is released the moment its POST settles.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));

const WS = [
  { id: "ops", label: "System", letter: "O", kind: "system" },
  { id: "product", label: "Product", letter: "P", kind: "workspace" },
];
const SOLO = [{ id: "ops", label: "Ops", letter: "O", kind: "workspace" }];

const HELD = [
  { id: 41, code: "PS12", owner: "product", subject_preview: "Ship the <b>copy</b>", reason: "Sending failed", attempts: 3, age_s: 7200, status: "held" },
  { id: 43, code: "", owner: "ops", subject_preview: "Rotate the drive", reason: "Sending failed", attempts: 1, age_s: 30, status: "failed" },
  { id: "x9", owner: "ops", subject_preview: "bad id", attempts: 5 },
];

function el(id) {
  return { id, innerHTML: "", dataset: {}, style: {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, querySelectorAll: () => [], setAttribute() {} };
}

function load(workspaces = WS, extra = {}) {
  const els = new Map();
  const labels = Object.fromEntries(workspaces.map((w) => [w.id, w.label]));
  const log = { dumps: [], undos: [], toasts: [], posts: [], loads: 0, renders: 0 };
  const ctx = {
    // state.js (D441): these pages are past their sign-in check, so nothing is read-only.
    steerOpenConfirmed: true, steerReadOnly: () => false, steerReadOnlyLabel: () => "", syncReadOnly() {},
    console, URL, JSON, Intl, Date, Math, Promise, Set, Map, setTimeout: () => 0, clearTimeout() {},
    CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {} },
    navigator: { onLine: true },
    localStorage: { getItem: () => null, setItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: { getElementById: (id) => els.get(id) || els.set(id, el(id)).get(id), querySelector: () => null, querySelectorAll: () => [], addEventListener() {} },
    WORKSPACE_LIST: workspaces, WORKSPACE_ENRICHMENT: {}, OWNER_LABELS: labels, pulseTeams: {},
    ownerName: (o) => labels[o] || o,
    parkedActionItems: [], waitingItems: [], snoozedItems: [], allItems: [], activeOwner: "all", sortDir: "newest",
    CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/, DUMP_SUBJECT_SENTINEL: "operator-dump", UNDO_WINDOW_MS: 12000, UNDO_WINDOW_SECONDS: 12,
    triggerHaptic() {},
    postDump: async (payload) => { log.dumps.push(payload); return { status: "routed", undo_codes: ["OS1"], undo_token: "tok" }; },
    showUndoToast: (summary, onUndo, ms) => { log.undos.push({ summary, onUndo, ms }); return 1; },
    // A Retry's 12s window before it is sent is tests/test_deferred_undo_actions.mjs; here the window closes at once.
    scheduleUndoable: (_summary, o) => o.onCommit(() => true),
    undoNote: (m) => log.toasts.push(m),
    undoServerDump: async () => {},
    loadState: () => { log.loads += 1; return new Promise(() => {}); },
    refreshSystemDot: () => new Promise(() => {}),
    isDeviceOffline: () => false, linkIsDown: () => ctx.isDeviceOffline(),
    SEND_LIMIT_MS: 8000, fetchWithin: (url, opts) => ctx.fetch(url, opts), // link.js
    isFetchNetworkError: (e) => e && e.name === "TypeError",
    fetch: async (url, opts) => {
      log.posts.push({ url, body: JSON.parse(opts.body || "{}") });
      if (url.endsWith("/dismiss") || url.endsWith("/dismiss-all")) {
        return { status: 200, ok: true, json: async () => ({ ok: true, ids: url.endsWith("-all") ? [41, 43] : [41], undo_token: "dt" }) };
      }
      if (url.includes("/9999/")) return { status: 404, ok: false, json: async () => ({ error: "not stuck" }) };
      const one = url.match(/\/api\/deliveries\/(\d+)\/retry$/);
      if (one) return { status: 200, ok: true, json: async () => ({ ok: true, id: Number(one[1]), status: "queued" }) };
      return { status: 200, ok: true, json: async () => ({ ok: true, count: 2 }) };
    },
    ...extra,
  };
  vm.createContext(ctx);
  for (const f of ["owner_chip.js", "image_files.js", "ui_helpers.js", "deck.js", "system.js", "routines.js", "playbooks.js", "setup_rows.js", "stuck_deliveries.js", "dump_delivery.js", "message_team.js", "context_composer.js"]) {
    vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  }
  ctx.toast = (msg) => log.toasts.push(msg);
  ctx.renderSystemPage = () => { log.renders += 1; };
  vm.runInContext(`lastSystemData = ${JSON.stringify({ held_deliveries: HELD })};`, ctx);
  return { ctx, els, log };
}

test("new scripts are allowlisted and load after setup_rows.js, before the app boot", () => {
  const html = read("static/index.html");
  const assets = read("static_assets.py");
  for (const f of ["stuck_deliveries.js", "message_team.js", "context_composer.js"]) {
    assert.ok(html.includes(`/static/js/${f}`), f);
    assert.ok(assets.includes(`/static/js/${f}`), f);
    assert.ok(html.indexOf("/static/js/setup_rows.js") < html.indexOf(`/static/js/${f}`), f);
    assert.ok(html.indexOf(`/static/js/${f}`) < html.indexOf("/static/js/app.js"), f);
    const src = read(`static/js/${f}`);
    assert.doesNotMatch(src, /onclick="/, `${f}: listeners and data-* only, never inline onclick`);
    // context_composer.js moved to a reviewed baseline (D477; test_ui_contract.py): 20000 × 1.25.
    assert.ok(Buffer.byteLength(src) <= (f === "context_composer.js" ? 25000 : 24000), `${f} stays inside its budget`);
  }
});

test("composerPillHtml renders the ↳ context pill with a close button and keeps text escaped", () => {
  const { ctx } = load();
  const html = ctx.composerPillHtml({ id: "x", sendId: "y", placeholder: "Tell Ops…", label: "Note", ctx: { label: "Swap <100%>", removable: true } });
  assert.match(html, /<span class="composer-ctx"><span class="ctx-pill" tabindex="-1">↳ <span class="ctx-pill-label">Swap &lt;100%&gt;<\/span>/);
  assert.match(html, /<button class="ctx-x" type="button" data-ctx-x aria-label="Close composer">×<\/button>/);
  const plain = ctx.composerPillHtml({ id: "x", sendId: "y", placeholder: "p", label: "l" });
  assert.doesNotMatch(plain, /ctx-pill/);
});

test("nav >_ appears on other teams' cards only, with 2+ workspaces and a valid code", () => {
  const { ctx } = load();
  const btn = ctx.navSystemButtonHtml({ code: "PS1", owner: "product" });
  assert.match(btn, /^<button class="nav-sys" type="button" data-ctx-kind="card" data-ctx-id="PS1" data-ctx-owner="ops" data-ctx-label="PS1 · Product"/);
  assert.match(btn, /aria-label="Ask System about PS1"/);
  assert.match(btn, /<span aria-hidden="true">&gt;_<\/span><\/button>$/);
  assert.equal(ctx.navSystemButtonHtml({ code: "OS1", owner: "ops" }), "", "hidden on System cards");
  assert.equal(ctx.navSystemButtonHtml({ code: "ps1", owner: "product" }), "", "invalid code");
  assert.equal(ctx.navSystemButtonHtml(null), "");
  const solo = load(SOLO);
  assert.equal(solo.ctx.navSystemButtonHtml({ code: "PS1", owner: "product" }), "", "hidden on 1-workspace installs");
});

test("stuck list: folded by default, then rows with Retry / Dismiss and Ask… only at 2+ attempts", () => {
  const { ctx } = load();
  assert.equal(ctx.stuckDeliveriesHtml(), "");
  const html = ctx.stuckDeliveriesHtml(true);
  assert.equal((html.match(/class="stuck-row"/g) || []).length, 2, "rows with a bad id are dropped");
  assert.match(html, /Ship the &lt;b&gt;copy&lt;\/b&gt;/, "subjects are escaped");
  assert.equal((html.match(/data-stuck-act="retry"/g) || []).length, 2);
  assert.equal((html.match(/data-stuck-act="dismiss"/g) || []).length, 2);
  assert.match(html, /data-stuck-act="retry-all"[^>]*>Retry all \(2\)</);
  assert.match(html, /data-stuck-act="dismiss-all"[^>]*>Dismiss all \(2\)</);
  const asks = [...html.matchAll(/data-ctx-kind="outbox" data-ctx-id="(\d+)"/g)].map((m) => m[1]);
  assert.deepEqual(asks, ["41"], "Ask System… only on the row that failed 2+ times");
  assert.match(html, />Ask System…<\/button>/);
  assert.match(html, /<span class="stuck-age">2h ago<\/span>/);
});

test("stuck Retry / Dismiss: one POST per id, guard released, Dismiss offers a 12s Undo", async () => {
  const { ctx, log } = load();
  const first = ctx.runStuckAction("retry", "41");
  assert.equal(await ctx.runStuckAction("retry", "41"), false, "a second tap while in flight is dropped");
  assert.equal(await first, true);
  assert.equal(vm.runInContext("stuckBusy.size", ctx), 0);
  assert.deepEqual(log.posts.map((p) => p.url), ["/api/deliveries/41/retry"]);
  assert.equal(await ctx.runStuckAction("retry", "41; drop"), false, "ids are digits only");
  await ctx.runStuckAction("dismiss", "43");
  assert.equal(log.posts.at(-1).url, "/api/deliveries/43/dismiss");
  assert.equal(log.undos.length, 1);
  assert.equal(log.undos[0].ms, 12000);
  await log.undos[0].onUndo();
  assert.deepEqual(log.posts.at(-1), { url: "/api/deliveries/41/undismiss", body: { undo_token: "dt" } });
  assert.equal(await ctx.runStuckAction("retry", "9999"), true, "404 means someone already handled it");
  assert.equal(await ctx.runStuckAction("explode", ""), false);
});

test("composer send carries a validated context_ref to the dock's owner with the 12s Undo", async () => {
  const { ctx, log } = load();
  const dock = { querySelector: () => null };
  vm.runInContext(`ctxComposer = { ref: { kind: "tile", id: "swap" }, owner: "ops", label: "Swap 100%", level: "crit", starters: [], dock: ${"__DOCK__"} };`.replace("__DOCK__", "globalThis.__dock"), Object.assign(ctx, { __dock: dock }));
  const sending = vm.runInContext(`_ctxSend("Audit swap", { fromStarter: true })`, ctx);
  assert.equal(vm.runInContext("ctxBusy.size", ctx), 1);
  await sending;
  assert.equal(vm.runInContext("ctxBusy.size", ctx), 0, "guard released when the POST settles");
  assert.deepEqual(JSON.parse(JSON.stringify(log.dumps)), [{ text: "Audit swap", owner: "ops", delay_seconds: 12, context_ref: { kind: "tile", id: "swap" } }]);
  assert.equal(log.undos[0].summary, "Sent to System ✓");
  assert.equal(log.undos[0].ms, 12000);
});

test("Live triggers: vitals rows, alert pills and setup slots carry kind / id in data-* only", () => {
  const sys = read("static/js/system.js");
  const setup = read("static/js/setup_rows.js");
  assert.match(sys, /<button class="vital is-\$\{[^}]+\}(?:\$\{[^}]+\})?" type="button" data-ctx-kind="tile"/);
  assert.match(sys, /data-ctx-kind="needs"/);
  // Live Teams rows carry no composer trigger: a team is asked from the Home composer's team chips.
  assert.doesNotMatch(read("static/js/teams.js"), /data-ctx-kind|openContextComposer/);
  assert.match(setup, /data-ctx-kind="setup"/);
  for (const f of ["static/js/settings.js"]) {
    if (fs.existsSync(path.join(ROOT, f))) assert.doesNotMatch(read(f), /data-ctx-kind/, "Settings stays untouched");
  }
  const detail = read("static/js/detail.js");
  assert.ok(detail.indexOf("navSystemButtonHtml") < detail.indexOf("nav-snooze"), "`>_` sits left of Snooze");
});

test("CSS: ctx-dock and stuck list live in components.css with reduced-motion fallbacks, no dvh on overlays", () => {
  const css = read("static/css/components.css");
  const themes = read("static/css/themes.css");
  assert.doesNotMatch(themes, /ctx-|stuck-|nav-sys/, "themes.css stays palette-only");
  assert.match(css, /\.ctx-dock \{[^}]*animation: ctx-rise/);
  const rm = css.slice(css.indexOf("@keyframes ctx-rise"));
  assert.match(rm, /@media \(prefers-reduced-motion: reduce\) \{\s*\.ctx-dock \{ animation: ctx-fade/);
  assert.match(css, /\.nav-sys \{[^}]*width: 30px; height: 30px;[^}]*border: 0;[^}]*background: transparent; color: var\(--muted\)/);
  assert.match(css, /\.nav-sys::before \{ content: ""; position: absolute; inset: -7px; \}/, "44px hit area");
  assert.match(css, /@container \(max-width: 124px\) \{\s*\.nav-snooze \.snooze-lbl \{ display: none; \}/);
  assert.match(css, /\.stuck-age \{ font-variant-numeric: lining-nums tabular-nums; \}/);
  assert.doesNotMatch(css.slice(css.indexOf("/* Tap anything")), /100dvh/);
});

function attachmentComposer(extra = {}, { ref = { kind: 'card', id: 'PS1' }, label = 'PS1 · Product', owner = 'ops' } = {}) {
  const storage = new Map();
  class FileReader {
    readAsDataURL(file) {
      this.result = `data:${file.type};base64,${Buffer.from(file.bytes || 'file').toString('base64')}`;
      this.onload();
    }
  }
  const { ctx, log } = load(WS, {
    FileReader,
    sessionStorage: { getItem: k => storage.get(k) || null, setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    ...extra,
  });
  function node() {
    const classes = new Set();
    const events = {};
    return {
      value: '', isConnected: true, style: { removeProperty() {} }, dataset: {}, events,
      classList: { contains: c => classes.has(c), add: c => classes.add(c), remove: c => classes.delete(c), toggle(c, on) { on ? classes.add(c) : classes.delete(c); } },
      addEventListener: (type, fn) => { events[type] = fn; },
      children: [], append(...xs) { this.children.push(...xs); }, appendChild(x) { this.children.push(x); },
      querySelectorAll: () => [], setAttribute() {}, contains: () => false,
      click() { this.clicked = true; }, remove() { this.isConnected = false; },
    };
  }
  // A reopened dock (D477 Undo) is the same fake dock, attached again to the same open page, its input empty as new.
  ctx.document.createElement = () => Object.defineProperty(node(), 'firstElementChild', { get: () => { ta.value = ''; return dock; } });
  const ta = node(), box = node(), bar = node(), picker = node(), plus = node(), send = node();
  const dock = node();
  dock.querySelector = s => ({ textarea: ta, '.composer': box, '.composer-attach-bar': bar, 'input[type="file"]': picker,
    '[data-composer-attach]': plus, '.send-circle': send, '.composer-attach-bar.has-files': bar.classList.contains('has-files') ? bar : null }[s] || null);
  ta.closest = () => dock;
  const files = { attachments: [], links: [] };
  const page = node();
  page.classList.add('open');
  page.querySelector = () => null;
  page.appendChild = x => { x.isConnected = true; };
  const st = { ref, owner, label, level: 'warn', starters: null, dock, files, page };
  st.renderFiles = ctx.bindComposerAttachments(dock, () => vm.runInContext('ctxComposer && ctxComposer.files', ctx));
  ctx.__st = st;
  vm.runInContext('ctxComposer = __st; ctxFiles.set(`${__st.owner}:${_ctxDraftKey(__st.ref)}`, __st.files);', ctx);
  const paste = async file => {
    const e = { clipboardData: { items: [{ kind: 'file', getAsFile: () => file }] }, preventDefault() { this.prevented = true; } };
    ta.events.paste(e);
    await files.pending;
    assert.equal(e.prevented, true);
  };
  return { ctx, log, ta, dock, files, bar, picker, plus, send, box, paste, page, st };
}

// desk_d.undo_dumps: the only answer that confirms a cancel.
const UNDONE = { code: 'OS1', codes: ['OS1'], undone: true };

const image = { name: 'screen.png', type: 'image/png', size: 4, bytes: 'png' };
const pdf = { name: 'report.pdf', type: 'application/pdf', size: 8, bytes: '%PDF-1.7' };

test('context pill includes + picker and an attachment bar with the exact Brain Dump accept list', () => {
  const { ctx } = load();
  const html = ctx._ctxDockHtml({ owner: 'ops', label: 'Swap', ref: { kind: 'tile', id: 'swap' }, starters: [] });
  const accept = read('static/index.html').match(/id="dumpFileInput"[^>]*accept="([^"]+)"/)[1];
  assert.ok(html.includes(`accept="${accept}"`));
  assert.match(html, /id="ctxFileInput"[^>]*multiple hidden/);
  assert.match(html, /class="attach-circle"[^>]*data-composer-attach/);
  assert.ok(html.indexOf('id="ctxAttachBar"') < html.indexOf('class="composer-row"'));
  const h = attachmentComposer();
  h.plus.events.click();
  assert.equal(h.picker.clicked, true);
});

test('image and PDF clipboard items render chips and make an attachment-only send ready', async () => {
  const h = attachmentComposer();
  assert.equal(h.send.classList.contains('ready'), false);
  await h.paste(image);
  assert.match(h.bar.innerHTML, /att-thumb/);
  await h.paste(pdf);
  assert.match(h.bar.innerHTML, /report.pdf/);
  assert.equal(h.ta.value, '');
  assert.equal(h.send.classList.contains('ready'), true);
  assert.equal(h.files.attachments.length, 2);
});

test('file-only context send posts sanitized attachments and context_ref; successful Undo restores chips', async () => {
  const h = attachmentComposer();
  vm.runInContext(read('static/js/api.js'), h.ctx);
  const requests = [];
  h.ctx.fetch = async (url, opts) => {
    requests.push({ url, body: JSON.parse(opts.body) });
    return { ok: true, status: 200, text: async () => JSON.stringify(url === '/api/dump/undo' ? UNDONE : { status: 'routed', undo_codes: ['OS1'], undo_token: 'tok' }) };
  };
  h.ctx.loadState = async () => {};
  await h.paste(image);
  await h.paste(pdf);
  await h.ctx.submitContextComposer();
  assert.deepEqual(requests[0], { url: '/api/dump', body: { text: '', owner: 'ops', delay_seconds: 12,
    context_ref: { kind: 'card', id: 'PS1' }, attachments: [image, pdf].map(f => ({ name: f.name, mime: f.type, data_b64: Buffer.from(f.bytes).toString('base64') })) } });
  assert.equal(h.files.attachments.length, 0);
  assert.equal(h.send.classList.contains('ready'), false);
  await h.log.undos[0].onUndo();
  assert.equal(requests[1].url, '/api/dump/undo');
  assert.equal(h.files.attachments.length, 2);
  assert.match(h.bar.innerHTML, /report.pdf/);
  assert.equal(h.send.classList.contains('ready'), true);
});

test('offline and failed attachment sends preserve their drafts without queuing binary payloads', async () => {
  for (const offline of [true, false]) {
    let queued = 0;
    const h = attachmentComposer({ isDeviceOffline: () => offline,
      postDump: async () => { throw new TypeError('network failed'); },
      queueOfflineAction: async () => { queued++; return { id: 1 }; } });
    await h.paste(pdf);
    await h.ctx.submitContextComposer();
    assert.equal(queued, 0);
    assert.equal(h.files.attachments.length, 1);
    assert.match(h.bar.innerHTML, /report.pdf/);
    assert.equal(h.send.disabled, false);
  }
});

test('picker, drop and pasted links share the context attachment bar', async () => {
  const h = attachmentComposer();
  h.picker.files = [pdf];
  h.picker.events.change();
  await h.files.pending;
  assert.equal(h.picker.value, '');
  const event = { preventDefault() {}, dataTransfer: { files: [image] } };
  h.box.events.dragover(event);
  assert.equal(h.box.classList.contains('drag-over'), true);
  h.box.events.drop(event);
  await h.files.pending;
  assert.equal(h.box.classList.contains('drag-over'), false);
  h.ta.events.paste({ clipboardData: { getData: t => t === 'text/plain' ? 'https://example.com/report' : '' }, preventDefault() {} });
  assert.equal(h.files.links.length, 1);
  assert.equal(h.bar.children.at(-1).title, 'https://example.com/report');
  assert.equal(h.files.attachments.length, 2);
});

test('context send preserves edits and new files added while the POST is in flight', async () => {
  let finish;
  const h = attachmentComposer({ postDump: () => new Promise(resolve => { finish = resolve; }) });
  await h.paste(image);
  const sending = h.ctx.submitContextComposer();
  await new Promise(resolve => setImmediate(resolve));
  h.ta.value = 'New thought';
  await h.paste(pdf);
  finish({ status: 'routed' });
  await sending;
  assert.equal(h.ta.value, 'New thought');
  assert.equal(h.files.attachments.length, 2);
});

test('a successful send clears a closed context draft so reopening cannot resend its files', async () => {
  let finish;
  const h = attachmentComposer({ postDump: () => new Promise(resolve => { finish = resolve; }) });
  await h.paste(pdf);
  h.ta.value = 'Read this';
  const sending = h.ctx.submitContextComposer();
  await new Promise(resolve => setImmediate(resolve));
  vm.runInContext('_ctxSaveDraft(); ctxComposer = null;', h.ctx);
  h.dock.isConnected = h.ta.isConnected = false;
  finish({ status: 'routed' });
  await sending;
  assert.equal(h.files.attachments.length, 0);
  assert.equal(vm.runInContext('_ctxDraft(__st)', h.ctx), '');
});

test('failed server Undo leaves the cancelled attachment draft cleared; newer drafts survive Undo', async () => {
  for (const newer of [false, true]) {
    const h = attachmentComposer();
    vm.runInContext(read('static/js/api.js'), h.ctx);
    h.ctx.loadState = async () => {};
    h.ctx.fetch = async url => ({ ok: true, status: 200, text: async () => JSON.stringify({ status: 'routed', undo_codes: ['OS1'], undo_token: 'tok' }) });
    await h.paste(image);
    await h.ctx.submitContextComposer();
    // The send closed the dock (D477); a newer draft means the operator asked again from the same row.
    if (newer) { assert.equal(h.ctx.openContextComposer(h.st.ref, h.st), true); await h.paste(pdf); }
    else h.ctx.fetch = async () => ({ ok: false, status: 409, text: async () => '{}' });
    await h.log.undos[0].onUndo();
    assert.deepEqual(h.files.attachments.map(a => a.name), newer ? ['report.pdf'] : []);
  }
});

test('attachments and pending file reads stay isolated per owner and context across swaps and target cycling', async () => {
  const h = attachmentComposer();
  const page = h.dock;
  h.ctx.__st.page = page;
  h.ctx._ctxRepaint = () => {};
  h.ctx._ctxFocusPill = () => {};
  h.ctx._ctxAnnounce = () => {};
  h.ctx.syncContextTriggers = () => {};
  const curNames = () => Array.from(vm.runInContext('ctxComposer.files.attachments.map(a => a.name)', h.ctx));
  await h.paste(pdf);
  assert.deepEqual(curNames(), ['report.pdf']);
  // Swap to a different context and owner in place: prior workspace file MUST NOT carry over.
  h.ctx.openContextComposer({ kind: 'card', id: 'OS2' }, { page, owner: 'product' });
  assert.deepEqual(curNames(), []);
  assert.equal(h.bar.classList.contains('has-files'), false);
  // Start a slow async file read in product, then switch back to ops before it resolves.
  let releaseRead;
  const origRead = h.ctx.readDumpFiles;
  h.ctx.readDumpFiles = (files, list) => new Promise(resolve => {
    releaseRead = () => origRead(files, list).then(resolve);
  });
  h.ta.events.paste({ clipboardData: { items: [{ kind: 'file', getAsFile: () => image }] }, preventDefault() {} });
  h.ctx.openContextComposer({ kind: 'card', id: 'PS1' }, { page, owner: 'ops' });
  await releaseRead();
  // Ops still sees only its own report.pdf; product's late-finishing image stayed in product's bucket.
  assert.deepEqual(curNames(), ['report.pdf']);
  // Cycling target owner on the same ref isolates attachments per owner too.
  h.ctx.cycleContextTarget();
  assert.deepEqual(curNames(), []);
  h.ctx.openContextComposer({ kind: 'card', id: 'OS2' }, { page, owner: 'product' });
  assert.deepEqual(curNames(), ['screen.png']);
});

// D477: Live > Needs you > "Ask System…" left the dock up after "Sent to System ✓". A confirmed send now closes
// the dock and drops the context; Undo raises it again with the same context and the text back in it.
const NEEDS = { kind: 'needs', id: 'orchestrator-offline' };
const ctxOpen = h => vm.runInContext('ctxComposer', h.ctx);
const undoRestores = { undoServerDump: async (codes, token, restore) => { if (typeof restore === 'function') restore(); } };
// An Undo-recovered text lives in memory for its team + context only.
const recovered = (h, owner = 'product') => vm.runInContext('o => typeof ctxRecovered === "undefined" ? "" : ctxRecovered.get(o + ":" + _ctxDraftKey(__st.ref))?.text || ""', h.ctx)(owner);

test('D477: a confirmed item-scoped send closes the dock and clears its context; Undo reopens it with the text', async () => {
  const h = attachmentComposer(undoRestores, { ref: NEEDS, label: 'Product orchestrator offline' });
  h.page.classList.add('has-ctx-dock');
  h.ta.value = 'Why is it down?';
  await h.ctx.submitContextComposer();
  assert.deepEqual(JSON.parse(JSON.stringify(h.log.dumps[0].context_ref)), NEEDS);
  assert.equal(h.log.undos[0].summary, 'Sent to System ✓');
  assert.equal(ctxOpen(h), null, 'context cleared');
  assert.equal(h.dock.isConnected, false, 'dock removed');
  assert.equal(h.page.classList.contains('has-ctx-dock'), false);
  assert.equal(vm.runInContext('_ctxDraft(__st)', h.ctx), '', 'nothing left to resend');
  await h.log.undos[0].onUndo();
  const st = ctxOpen(h);
  assert.ok(st, 'Undo raises the dock again');
  assert.deepEqual(JSON.parse(JSON.stringify({ ref: st.ref, owner: st.owner, label: st.label, level: st.level, page: st.page === h.page })),
    { ref: NEEDS, owner: 'ops', label: 'Product orchestrator offline', level: 'warn', page: true });
  assert.equal(h.ta.value, 'Why is it down?');
  assert.equal(h.dock.isConnected, true);
});

test('D477: a starter send closes the dock too; typed text left in it keeps it open', async () => {
  const h = attachmentComposer(undoRestores, { ref: NEEDS, label: 'Product orchestrator offline' });
  await vm.runInContext('_ctxSend("Audit it", { fromStarter: true })', h.ctx);
  assert.equal(ctxOpen(h), null);
  await h.log.undos[0].onUndo();
  const back = ctxOpen(h);
  assert.equal(back?.ref.id, NEEDS.id, 'Undo brings the same dock back');
  h.ta.value = 'half a thought';
  await vm.runInContext('_ctxSend("Audit it", { fromStarter: true })', h.ctx);
  assert.equal(ctxOpen(h), back, 'unsent text stays on screen');
  assert.equal(h.ta.value, 'half a thought');
});

test('D477: failure, a hold and offline queueing keep the dock open as before', async () => {
  const cases = {
    failed: { postDump: async () => { throw new Error('boom'); } },
    held: { postDump: async () => ({ status: 'held', reason: 'quiet hours' }) },
    offline: { isDeviceOffline: () => true, queueOfflineAction: async () => ({ id: 1 }) },
  };
  for (const [name, extra] of Object.entries(cases)) {
    const h = attachmentComposer(extra, { ref: NEEDS, label: 'Product orchestrator offline' });
    h.ta.value = 'Why is it down?';
    await h.ctx.submitContextComposer();
    assert.equal(ctxOpen(h), h.st, `${name}: dock and context stay`);
    assert.equal(h.dock.isConnected, true, name);
    assert.equal(h.ta.value, name === 'offline' ? '' : 'Why is it down?', `${name}: text as today`);
    assert.equal(h.log.undos.length, 0, name);
  }
});

// D477 round 2 (security): only a recognized dump result closes the dock, a file read begun during the POST
// keeps it open, and Undo reopens it only for the exact team and sign-in it was sent under.
test('D477: a 200 that is not a dump result (an HTML page) keeps the text and the dock and never says Sent', async () => {
  for (const body of ['<!doctype html><title>Sign in</title>', '{}', '[]', '"routed"', '{"status":"new"}']) {
    const h = attachmentComposer(undoRestores, { ref: NEEDS, label: 'Product orchestrator offline' });
    vm.runInContext(read('static/js/api.js'), h.ctx);
    h.ctx.fetch = async () => ({ ok: true, status: 200, text: async () => body });
    h.ta.value = 'Why is it down?';
    await h.ctx.submitContextComposer();
    assert.equal(ctxOpen(h), h.st, `${body}: dock and context stay`);
    assert.equal(h.dock.isConnected, true, body);
    assert.equal(h.ta.value, 'Why is it down?', `${body}: the draft is kept`);
    assert.equal(h.log.undos.length, 0, body);
    assert.ok(!h.log.toasts.some(t => /^Sent/.test(t)), `${body}: no Sent toast`);
    assert.deepEqual(h.log.toasts, ['Not confirmed; your note is kept'], body);
  }
});

test('D477: a file pasted while the ask is in flight keeps the dock open, and the file lands in it', async () => {
  let finish, releaseRead;
  const h = attachmentComposer({ postDump: () => new Promise(resolve => { finish = resolve; }) }, { ref: NEEDS, label: 'Product orchestrator offline' });
  const read = h.ctx.readDumpFiles;
  h.ctx.readDumpFiles = (files, list) => new Promise(resolve => { releaseRead = () => read(files, list).then(resolve); });
  h.ta.value = 'Why is it down?';
  const sending = h.ctx.submitContextComposer();
  await new Promise(resolve => setImmediate(resolve));
  h.ta.events.paste({ clipboardData: { items: [{ kind: 'file', getAsFile: () => pdf }] }, preventDefault() {} });
  finish({ status: 'routed', undo_codes: ['OS1'], undo_token: 'tok' });
  await sending;
  assert.equal(ctxOpen(h), h.st, 'the read is still running: the dock stays');
  assert.equal(h.dock.isConnected, true);
  assert.equal(h.ta.value, '', 'the sent text is cleared');
  await releaseRead();
  await h.files.pending;
  assert.deepEqual(h.files.attachments.map(a => a.name), ['report.pdf']);
  assert.match(h.bar.innerHTML, /report.pdf/, 'the new file is on screen, not in a hidden buffer');
  assert.equal(h.files.reading, 0);
});

test('D477: Undo never reopens for a substitute team, another sign-in or over a newer reply dock; the draft is kept', async () => {
  for (const change of ['roster', 'signin', 'reply', 'none']) {
    let gen = 3, undoCalls = 0;
    const h = attachmentComposer({ getOfflineAuthGeneration: () => gen,
      undoServerDump: async (codes, token, restore) => { undoCalls += 1; return undoRestores.undoServerDump(codes, token, restore); } },
      { ref: NEEDS, label: 'Product orchestrator offline', owner: 'product' });
    h.ta.value = 'Ship it?';
    await h.ctx.submitContextComposer();
    assert.equal(h.log.dumps[0].owner, 'product');
    assert.equal(h.log.undos[0].summary, 'Sent to Product ✓');
    assert.equal(ctxOpen(h), null);
    if (change === 'roster') h.ctx.WORKSPACE_LIST = [WS[0]];
    if (change === 'signin') gen += 1;
    if (change === 'reply') vm.runInContext('var replyDock = { code: "PS9" };', h.ctx);
    await h.log.undos[0].onUndo();
    const st = ctxOpen(h);
    if (change === 'none') {
      assert.equal(st?.owner, 'product', 'unchanged: the same team gets its dock back');
      assert.equal(h.ta.value, 'Ship it?');
      continue;
    }
    assert.equal(st, null, `${change}: no dock opens (and never one addressed to System)`);
    assert.equal(h.dock.isConnected, false, change);
    if (change === 'reply') assert.deepEqual({ ...vm.runInContext('replyDock', h.ctx) }, { code: 'PS9' }, 'the newer reply dock stays');
    // Round 3: another sign-in never even sends the Undo, and nothing of the old sign-in is stored.
    assert.equal(undoCalls, change === 'signin' ? 0 : 1, `${change}: Undo sent only under the sending sign-in`);
    assert.equal(recovered(h), change === 'signin' ? '' : 'Ship it?',
      `${change}: the text is kept in memory for its own team, or not at all after a sign-in change`);
    assert.equal(vm.runInContext('_ctxDraft(__st)', h.ctx), '', `${change}: no draft any other team's dock would read`);
  }
});

// D477 round 3 (security): Undo is bound to the sign-in that sent it at every step (the send's own answer,
// dispatching Undo, Undo's answer), and a recovered text is read back only by the team it was sent to.
test('D477: a sign-in change during the send shows, clears and stores nothing', async () => {
  for (const outcome of ['routed', 'error']) {
    let gen = 3;
    const h = attachmentComposer({ getOfflineAuthGeneration: () => gen, postDump: async () => {
      gen += 1;
      if (outcome === 'error') throw new Error('HTTP 401');
      return { status: 'routed', undo_codes: ['OS1'], undo_token: 'tok' };
    } }, { ref: NEEDS, label: 'Product orchestrator offline', owner: 'product' });
    h.ta.value = 'Ship it?';
    await h.ctx.submitContextComposer();
    assert.deepEqual(h.log.toasts, [], `${outcome}: no Sent, no error`);
    assert.equal(h.log.undos.length, 0, `${outcome}: no Undo bar`);
    assert.equal(h.log.loads, 0, `${outcome}: no refresh`);
    assert.equal(ctxOpen(h), h.st, `${outcome}: the dock is left as it was`);
    assert.equal(h.ta.value, 'Ship it?', `${outcome}: nothing cleared`);
    assert.equal(vm.runInContext('_ctxDraft(__st)', h.ctx) + recovered(h), '', `${outcome}: nothing stored`);
  }
});


// Real undoServerDump (api.js) behind a Product ask; `answer(url)` plays the server's Undo reply.
async function productUndo(answer, extra = {}) {
  const h = attachmentComposer(extra, { ref: NEEDS, label: 'Product orchestrator offline', owner: 'product' });
  vm.runInContext(read('static/js/api.js'), h.ctx);
  h.ctx.postDump = async () => ({ status: 'routed', undo_codes: ['OS1'], undo_token: 'tok' });
  h.ctx.loadState = async () => { h.log.loads += 1; };
  h.ctx.fetch = async url => { assert.equal(url, '/api/dump/undo'); return answer(); };
  await h.paste(pdf);
  h.ta.value = 'Ship it?';
  await h.ctx.submitContextComposer();
  assert.equal(ctxOpen(h), null);
  h.log.toasts.length = 0;
  h.log.loads = 0;
  await h.log.undos[0].onUndo();
  return h;
}

test('D477: every Undo outcome heard after a sign-in change restores, stores and shows nothing', async () => {
  const body = text => ({ text: async () => text });
  const outcomes = {
    undone: () => ({ ok: true, status: 200, ...body(JSON.stringify(UNDONE)) }),
    conflict: () => ({ ok: false, status: 409, ...body('{"error":"already sending"}') }),
    error: () => ({ ok: false, status: 500, ...body('{"error":"boom"}') }),
    network: () => { throw new TypeError('Failed to fetch'); },
    body: () => ({ ok: true, status: 200, text: async () => { throw new TypeError('body stream failed'); } }),
  };
  for (const [name, reply] of Object.entries(outcomes)) {
    let gen = 3;
    const h = await productUndo(() => { gen += 1; return reply(); }, { getOfflineAuthGeneration: () => gen });
    assert.equal(ctxOpen(h), null, `${name}: no dock`);
    assert.equal(h.files.attachments.length, 0, `${name}: no files restored`);
    assert.equal(vm.runInContext('_ctxDraft(__st)', h.ctx) + recovered(h), '', `${name}: nothing stored`);
    assert.deepEqual(h.log.toasts, [], `${name}: no toast`);
    assert.equal(h.log.loads, 0, `${name}: no refresh`);
  }
});

test('D477: only undone=true for exactly the asked codes counts as cancelled; anything else could not undo', async () => {
  const bad = ['<!doctype html><title>Sign in</title>', '', '{}', '{"undone":true}', '{"undone":true,"codes":[]}',
    '{"undone":true,"codes":["OS2"]}', '{"undone":true,"codes":["OS1","OS2"]}', '{"undone":false,"codes":["OS1"]}', '{"undone":"true","codes":["OS1"]}',
    // Round 5: a flat list of unique strings only; String() coercion must not turn these into ["OS1"].
    '{"undone":true,"codes":[["OS1"]]}', '{"undone":true,"codes":["OS1","OS1"]}', '{"undone":true,"codes":"OS1"}', '{"undone":true,"codes":[{"0":"OS1"}]}'];
  for (const text of bad) {
    const h = await productUndo(() => ({ ok: true, status: 200, text: async () => text }));
    assert.equal(ctxOpen(h), null, `${text}: nothing reopens`);
    assert.equal(h.files.attachments.length, 0, `${text}: no files restored`);
    assert.equal(recovered(h), '', `${text}: no text restored`);
    assert.deepEqual(h.log.toasts, ['Could not undo: not confirmed'], text);
    assert.equal(h.log.loads, 1, `${text}: refresh as before`);
  }
  const h = await productUndo(() => ({ ok: true, status: 200, text: async () => JSON.stringify(UNDONE) }));
  assert.equal(ctxOpen(h)?.owner, 'product', 'a confirmed cancel reopens the dock');
  assert.equal(h.ta.value, 'Ship it?');
  assert.deepEqual(h.files.attachments.map(a => a.name), ['report.pdf']);
  assert.deepEqual(h.log.toasts, ['Thought cancelled']);
});

test('D477: with several codes asked, Undo confirms on the same unique set in any order, and on nothing else', async () => {
  const h = attachmentComposer();
  vm.runInContext(read('static/js/api.js'), h.ctx);
  h.ctx.loadState = async () => {};
  const cases = [
    [['OS2', 'OS1'], true], [['OS1', 'OS2'], true], [['OS1'], false], [['OS1', 'OS1'], false],
    [['OS1', 'OS2', 'OS2'], false], [['OS1', ['OS2']], false], [['OS1', 'OS2', 'OS3'], false],
  ];
  for (const [codes, ok] of cases) {
    let restored = 0;
    h.log.toasts.length = 0;
    h.ctx.fetch = async () => ({ ok: true, status: 200, text: async () => JSON.stringify({ code: 'OS1', codes, undone: true }) });
    await h.ctx.undoServerDump(['OS1', 'OS2'], 'tok', () => { restored += 1; });
    assert.equal(restored, ok ? 1 : 0, JSON.stringify(codes));
    assert.deepEqual(h.log.toasts, [ok ? 'Thought cancelled' : 'Could not undo: not confirmed'], JSON.stringify(codes));
  }
  // An ask that repeats a code is never confirmed by a deduplicated answer.
  let restored = 0;
  h.ctx.fetch = async () => ({ ok: true, status: 200, text: async () => JSON.stringify({ codes: ['OS1'], undone: true }) });
  await h.ctx.undoServerDump(['OS1', 'OS1'], 'tok', () => { restored += 1; });
  assert.equal(restored, 0);
});

test('D477: a recovered Product text stays with Product through edit, close, target cycling and reopen', async () => {
  const h = attachmentComposer(undoRestores, { ref: NEEDS, label: 'Product orchestrator offline', owner: 'product' });
  h.ta.value = 'Ship it?';
  await h.ctx.submitContextComposer();
  await h.log.undos[0].onUndo();
  assert.equal(ctxOpen(h)?.owner, 'product');
  h.ta.value = 'Ship it today?';
  h.dock.events.input();
  assert.equal(vm.runInContext('_ctxDraft(__st)', h.ctx), '', 'an edit is never stored for the item alone');
  // Cycling to System leaves the text with Product, and back again brings it back.
  h.ctx.cycleContextTarget();
  assert.equal(ctxOpen(h).owner, 'ops');
  assert.equal(h.ta.value, '', 'System never sees it');
  h.ctx.cycleContextTarget();
  assert.equal(h.ta.value, 'Ship it today?');
  h.ctx.closeContextComposer();
  assert.equal(vm.runInContext('_ctxDraft(__st)', h.ctx), '', 'closing stores nothing for the item alone');
  assert.equal(recovered(h), 'Ship it today?');
  assert.equal(h.ctx.openContextComposer(NEEDS, { page: h.page, owner: 'ops' }), true);
  assert.equal(h.ta.value, '', 'the same item opened for System stays empty');
  h.ctx.closeContextComposer();
  assert.equal(recovered(h, 'ops'), '');
  assert.equal(h.ctx.openContextComposer(NEEDS, { page: h.page, owner: 'product' }), true);
  assert.equal(h.ta.value, 'Ship it today?', 'Product gets it back');
  // Sent from the recovered dock, it is gone from memory too.
  await h.ctx.submitContextComposer();
  assert.equal(ctxOpen(h), null);
  assert.equal(recovered(h), '');
  assert.equal(h.log.dumps.at(-1).owner, 'product');
});

test('D477: after a Product send, roster removal and Undo, the same item opened for System stays empty', async () => {
  const h = attachmentComposer(undoRestores, { ref: NEEDS, label: 'Product orchestrator offline', owner: 'product' });
  h.ta.value = 'Ship it?';
  await h.ctx.submitContextComposer();
  h.ctx.WORKSPACE_LIST = [WS[0]];
  await h.log.undos[0].onUndo();
  assert.equal(ctxOpen(h), null);
  assert.equal(h.ctx.openContextComposer(NEEDS, { page: h.page, owner: 'product' }), true, 'Product is gone: this opens for System');
  assert.equal(ctxOpen(h).owner, 'ops');
  assert.equal(h.ta.value, '', 'System never sees the Product text');
  h.ctx.closeContextComposer();
  assert.equal(vm.runInContext('_ctxDraft(__st)', h.ctx), '', 'closing System\'s dock stores nothing for the item');
  // Product back on the roster: its own dock takes the text back.
  h.ctx.WORKSPACE_LIST = WS;
  assert.equal(h.ctx.openContextComposer(NEEDS, { page: h.page, owner: 'product' }), true);
  assert.equal(ctxOpen(h).owner, 'product');
  assert.equal(h.ta.value, 'Ship it?');
});

test('D502: a Sentry row its team owns offers "Message <Team>"; it opens that team\'s composer with the issue as text and link chip', async () => {
  const PERMALINK = 'https://acme.sentry.io/issues/4242/';
  const issue = (business, extra = {}) => ({ business, business_label: business === 'product' ? 'Product' : business, issue_id: '4242',
    short_id: 'WEB-7', severity_label: 'watch', title: 'TypeError: x is "undefined"', permalink: PERMALINK, user_count: 1, count: 1, ...extra });
  const rowHtml = (ctx, alerts) => {
    ctx.sys = { alerts: [], incident_watch: { status: 'watch', active_alerts: alerts } };
    ctx.safeHttpUrl = (u) => core.safeHttpUrl(u);
    ctx.relAge = () => '19m ago';
    return vm.runInContext('lastSystemData = sys; for (const r of window.SteerCore.needsYouModel(sys).rows) openSystemTiles.add(r.key); needsYouHtml(sys)', ctx);
  };
  const { ctx } = load();
  const html = rowHtml(ctx, [issue('product')]);
  const btn = html.match(/<button class="stuck-btn" type="button" data-ctx-kind="needs"[^>]*>[^<]*<\/button>/);
  assert.ok(btn, html);
  assert.match(btn[0], />Message Product<\/button>$/);
  assert.match(btn[0], /data-ctx-owner="product"/);
  assert.match(btn[0], /data-ctx-prefill="Sentry WEB-7: TypeError: x is &quot;undefined&quot;"/);
  assert.match(btn[0], new RegExp(`data-ctx-link="${PERMALINK}"`));
  assert.doesNotMatch(btn[0], /onclick/, 'data-* only, no inline JS');
  assert.match(html, /Sentry ↗/, 'the outbound link stays');
  // No card is needed (the reported row had none), and a row with no team we can send to offers nothing.
  for (const lost of [issue('nowhere'), issue(undefined, { business_label: 'Somewhere' })]) {
    assert.doesNotMatch(rowHtml(load().ctx, [lost]), /data-ctx-kind="needs"|Message /);
  }

  // Tapping it: the composer opens for Product, about this alert, prefilled once.
  const ref = { kind: 'needs', id: btn[0].match(/data-ctx-id="([^"]+)"/)[1] };
  const h = attachmentComposer({}, { ref, label: 'Product · WEB-7', owner: 'product' });
  h.ctx.closeContextComposer();
  const opts = { page: h.page, owner: 'product', prefill: 'Sentry WEB-7: TypeError', link: PERMALINK, starters: [] };
  assert.equal(h.ctx.openContextComposer(ref, opts), true);
  assert.equal(h.ta.value, 'Sentry WEB-7: TypeError\n');
  assert.deepEqual([...h.files.links], [PERMALINK]);
  h.ta.value += 'Can you look at this today?';
  assert.equal(h.ctx.openContextComposer(ref, opts), true, 'tapped again while open');
  assert.equal(h.ta.value, 'Sentry WEB-7: TypeError\nCan you look at this today?', 'typed text is never replaced');
  assert.deepEqual([...h.files.links], [PERMALINK], 'the link chip is added once');
  await h.ctx.submitContextComposer();
  assert.deepEqual(JSON.parse(JSON.stringify(h.log.dumps.at(-1))), { text: 'Sentry WEB-7: TypeError\nCan you look at this today?', owner: 'product',
    delay_seconds: 12, context_ref: ref, links: [PERMALINK] });
  // A link that is not a safe https link never becomes a chip.
  const bad = attachmentComposer({}, { ref, owner: 'product' });
  bad.ctx.closeContextComposer();
  bad.ctx.openContextComposer(ref, { page: bad.page, owner: 'product', prefill: 'x', link: 'javascript:alert(1)' });
  assert.deepEqual([...bad.files.links], []);
});

// D502 security round on 66d02585: an open draft for another team was carried into "Message Product" and sent
// to Product with Product's link, and a trigger whose team left the roster opened for System instead.
const INC = { kind: 'needs', id: 'sentry-incident-alert-b' };
const chips = (h) => JSON.parse(vm.runInContext('JSON.stringify(ctxComposer.files.links)', h.ctx));
const INC_OPTS = (h) => ({ page: h.page, owner: 'product', prefill: 'Sentry WEB-9: Boom', link: 'https://acme.sentry.io/issues/9/', starters: [] });

test('D502: "Message <Team>" never takes over another draft; each keeps its own context, team and link', async () => {
  const h = attachmentComposer({}, { ref: { kind: 'tile', id: 'swap' }, label: 'Swap', owner: 'ops' });
  h.ta.value = 'Ops: what is eating swap?';
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  assert.equal(ctxOpen(h).owner, 'product');
  assert.equal(h.ta.value, 'Sentry WEB-9: Boom\n', 'only this alert\'s reference, never the Ops text');
  assert.deepEqual(chips(h), ['https://acme.sentry.io/issues/9/']);
  h.ta.value += 'Please look';
  await h.ctx.submitContextComposer();
  assert.deepEqual(JSON.parse(JSON.stringify(h.log.dumps)), [{ text: 'Sentry WEB-9: Boom\nPlease look', owner: 'product', delay_seconds: 12,
    context_ref: INC, links: ['https://acme.sentry.io/issues/9/'] }]);
  // The Ops draft is intact, on its own context, with no Product link.
  assert.equal(h.ctx.openContextComposer({ kind: 'tile', id: 'swap' }, { page: h.page, owner: 'ops' }), true);
  assert.equal(h.ta.value, 'Ops: what is eating swap?');
  assert.deepEqual(chips(h), []);
  // The other way round: a bound dock's text is not carried into the next trigger either.
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  h.ta.value += 'second note';
  assert.equal(h.ctx.openContextComposer({ kind: 'tile', id: 'swap' }, { page: h.page, owner: 'ops' }), true);
  assert.equal(h.ta.value, 'Ops: what is eating swap?');
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  assert.equal(h.ta.value, 'Sentry WEB-9: Boom\nsecond note', 'the Product edit came back with its alert');
  assert.deepEqual(chips(h), ['https://acme.sentry.io/issues/9/'], 'one link chip');
  assert.equal(h.log.dumps.length, 1);
});

test('D502: "Message <Team>" is bound to its team at open and at send; a team that left opens and sends nothing', async () => {
  const h = attachmentComposer({}, { ref: { kind: 'tile', id: 'swap' }, label: 'Swap', owner: 'ops' });
  h.ta.value = 'Ops draft';
  h.ctx.WORKSPACE_LIST = [WS[0]];
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), false, 'no System fallback');
  assert.equal(ctxOpen(h).owner, 'ops');
  assert.deepEqual([ctxOpen(h).ref, h.ta.value], [{ kind: 'tile', id: 'swap' }, 'Ops draft'], 'the open draft is untouched');
  assert.match(h.log.toasts.at(-1), /^Product isn't here now; nothing sent$/);
  // Open while Product is here, then Product leaves before Send: refused, text and link kept.
  h.ctx.WORKSPACE_LIST = WS;
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  h.ta.value += 'still there?';
  h.ctx.WORKSPACE_LIST = [WS[0]];
  await h.ctx.submitContextComposer();
  assert.deepEqual(h.log.dumps, []);
  assert.equal(ctxOpen(h).owner, 'product');
  assert.equal(h.ta.value, 'Sentry WEB-9: Boom\nstill there?');
  assert.deepEqual(chips(h), ['https://acme.sentry.io/issues/9/']);
  // Back on the roster, the same Send goes to Product.
  h.ctx.WORKSPACE_LIST = WS;
  await h.ctx.submitContextComposer();
  assert.equal(h.log.dumps.at(-1).owner, 'product');
  // An unbound trigger keeps its System fallback.
  h.ctx.WORKSPACE_LIST = [WS[0]];
  assert.equal(h.ctx.openContextComposer(NEEDS, { page: h.page, owner: 'product' }), true);
  assert.equal(ctxOpen(h).owner, 'ops');
});

// D502 security round 3 on 58204bd0, scoped to the Message <Team> path (the ordinary composer is unchanged here).
const SWAP = { kind: 'tile', id: 'swap' };
const boundDraft = (h, owner) => vm.runInContext('o => _ctxDraft({ ref: ' + JSON.stringify(INC) + ', owner: o, bound: true })', h.ctx)(owner);

test('D502 r3: a Message <Team> text draft is kept per team + alert; reopening Message Product never picks up an Ops note', async () => {
  const h = attachmentComposer({}, { ref: SWAP, owner: 'ops' });
  h.ctx.closeContextComposer();
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  h.ctx.cycleContextTarget();
  assert.equal(ctxOpen(h).owner, 'ops');
  h.ta.value = 'Ops only: restart the worker';
  h.dock.events.input();
  h.ctx.closeContextComposer();
  assert.equal(boundDraft(h, 'ops'), 'Ops only: restart the worker', 'the Ops note is kept, under Ops');
  assert.equal(boundDraft(h, 'product'), '', 'nothing under Product');
  assert.equal(vm.runInContext(`_ctxDraft({ ref: ${JSON.stringify(INC)}, owner: 'ops' })`, h.ctx), '', 'nor under the unbound alert key');
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  assert.equal(ctxOpen(h).owner, 'product');
  assert.equal(h.ta.value, 'Sentry WEB-9: Boom\n', 'a fresh Message Product: its own reference only');
  await h.ctx.submitContextComposer();
  assert.equal(h.log.dumps.length, 1);
  assert.equal(h.log.dumps[0].owner, 'product');
  assert.doesNotMatch(h.log.dumps[0].text, /Ops only/);
  assert.equal(boundDraft(h, 'ops'), 'Ops only: restart the worker', 'the Ops note is still there');
});

test('D502 r3: a Message <Team> Send is fixed at the tap; a team change while a file reads cancels it, a new Send may go', async () => {
  const h = attachmentComposer({}, { ref: SWAP, owner: 'ops' });
  h.ctx.closeContextComposer();
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  let releaseRead;
  const read = h.ctx.readDumpFiles;
  h.ctx.readDumpFiles = (files, list) => new Promise(resolve => { releaseRead = () => read(files, list).then(resolve); });
  h.ta.events.paste({ clipboardData: { items: [{ kind: 'file', getAsFile: () => image }] }, preventDefault() {} });
  const sending = h.ctx.submitContextComposer();
  h.ctx.cycleContextTarget(); // Ops, before the read lands
  await releaseRead();
  await sending;
  assert.deepEqual(h.log.dumps, [], 'nothing sent, to anyone');
  assert.equal(h.log.toasts.at(-1), 'Changed before sending; nothing sent');
  assert.equal(ctxOpen(h).owner, 'ops');
  // Back on Product: the file and the link are still Product's, and a new Send goes to Product with both.
  h.ctx.cycleContextTarget();
  assert.equal(ctxOpen(h).owner, 'product');
  h.ctx.readDumpFiles = read;
  await h.ctx.submitContextComposer();
  assert.equal(h.log.dumps.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify([h.log.dumps[0].owner, h.log.dumps[0].links])), ['product', ['https://acme.sentry.io/issues/9/']]);
  // A chip removed while a read is pending also cancels the tap.
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  h.ctx.readDumpFiles = (files, list) => new Promise(resolve => { releaseRead = () => read(files, list).then(resolve); });
  h.ta.value = 'again';
  h.ta.events.paste({ clipboardData: { items: [{ kind: 'file', getAsFile: () => pdf }] }, preventDefault() {} });
  const again = h.ctx.submitContextComposer();
  vm.runInContext('ctxComposer.files.links.length = 0', h.ctx);
  await releaseRead();
  await again;
  assert.equal(h.log.dumps.length, 1);
  assert.equal(h.ta.value, 'again', 'the text stays');
});

test('D502 r3: Undo keeps the Message <Team> binding; once the team leaves, a Send after Undo sends nothing and the text is kept', async () => {
  const h = attachmentComposer(undoRestores, { ref: SWAP, owner: 'ops' });
  h.ctx.closeContextComposer();
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  h.ta.value += 'first try';
  await h.ctx.submitContextComposer();
  assert.equal(h.log.dumps.length, 1);
  assert.equal(ctxOpen(h), null);
  await h.log.undos[0].onUndo();
  assert.deepEqual([ctxOpen(h).owner, ctxOpen(h).bound], ['product', true], 'Undo reopens bound to Product');
  assert.equal(h.ta.value, 'Sentry WEB-9: Boom\nfirst try');
  h.ctx.WORKSPACE_LIST = [WS[0]];
  await h.ctx.submitContextComposer();
  assert.equal(h.log.dumps.length, 1, 'no second request for a team that left');
  assert.equal(h.log.toasts.at(-1), "Product isn't here now; nothing sent");
  assert.equal(h.ta.value, 'Sentry WEB-9: Boom\nfirst try');
  // Undo heard after the team left: no dock opens for anyone, and the text waits for Product in memory.
  h.ctx.WORKSPACE_LIST = WS;
  await h.ctx.submitContextComposer();
  assert.equal(h.log.dumps.length, 2);
  h.ctx.WORKSPACE_LIST = [WS[0]];
  await h.log.undos[1].onUndo();
  assert.equal(ctxOpen(h), null, 'no System fallback');
  assert.equal(h.log.dumps.length, 2);
  h.ctx.WORKSPACE_LIST = WS;
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  assert.equal(h.ta.value, 'Sentry WEB-9: Boom\nfirst try', 'Product gets it back');
});

// D502 security round 4 on ef0234e0: a second paste whose read finished before the one pending at Send put the
// later PDF and the text typed after the tap into the bound Send. The tap now fixes the text and the reads.
const heldReads = (h) => {
  const read = h.ctx.readDumpFiles, releases = [];
  h.ctx.readDumpFiles = (files, list) => new Promise(resolve => { releases.push(() => read(files, list).then(resolve)); });
  return releases;
};
const pasteFile = (h, file) => h.ta.events.paste({ clipboardData: { items: [{ kind: 'file', getAsFile: () => file }] }, preventDefault() {} });
const names = (h) => JSON.parse(vm.runInContext('JSON.stringify(ctxComposer.files.attachments.map(a => a.name))', h.ctx));

test('D502 r4: a paste after a bound Send tap cancels it, even when its read lands first; the edited draft and both files stay', async () => {
  const h = attachmentComposer({}, { ref: SWAP, owner: 'ops' });
  h.ctx.closeContextComposer();
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  const releases = heldReads(h);
  pasteFile(h, image);
  h.ta.value = 'at tap';
  const sending = h.ctx.submitContextComposer();
  h.ta.value = 'edited after tap';
  pasteFile(h, pdf);
  await releases[1]();   // the later PDF lands first
  await releases[0]();   // then the read that was pending at the tap
  await sending;
  assert.deepEqual(h.log.dumps, [], 'zero requests');
  assert.equal(h.log.toasts.at(-1), 'Changed before sending; nothing sent');
  assert.equal(h.ta.value, 'edited after tap', 'the draft is intact');
  assert.deepEqual(names(h).sort(), ['report.pdf', 'screen.png']);
  assert.deepEqual(chips(h), ['https://acme.sentry.io/issues/9/']);
});

test('D502 r4: text typed while the tap\'s read is pending is not sent and stays in the draft; the tap\'s file goes', async () => {
  const sentFiles = [];
  const h = attachmentComposer({ postDump: async (payload, atts) => { h.log.dumps.push(payload); sentFiles.push(atts.map(a => a.name));
    return { status: 'routed', undo_codes: ['OS1'], undo_token: 'tok' }; } }, { ref: SWAP, owner: 'ops' });
  h.ctx.closeContextComposer();
  assert.equal(h.ctx.openContextComposer(INC, INC_OPTS(h)), true);
  const releases = heldReads(h);
  pasteFile(h, image);
  h.ta.value = 'at tap';
  const sending = h.ctx.submitContextComposer();
  h.ta.value = 'at tap, and more';
  await releases[0]();
  await sending;
  assert.equal(h.log.dumps.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(h.log.dumps[0])), { text: 'at tap', owner: 'product', delay_seconds: 12, context_ref: INC,
    links: ['https://acme.sentry.io/issues/9/'] });
  assert.deepEqual(JSON.parse(JSON.stringify(sentFiles)), [['screen.png']], 'the file pending at the tap is sent');
  assert.equal(h.ta.value, 'at tap, and more', 'the later edit is kept, not cleared');
  assert.equal(ctxOpen(h).owner, 'product', 'the dock stays open with it');
  // An ordinary (unbound) dock is unchanged: it still reads the text once its read lands (F525 is separate).
  const o = attachmentComposer({}, { ref: SWAP, owner: 'ops' });
  const oReleases = heldReads(o);
  pasteFile(o, image);
  o.ta.value = 'at tap';
  const plain = o.ctx.submitContextComposer();
  o.ta.value = 'at tap, and more';
  await oReleases[0]();
  await plain;
  assert.equal(o.log.dumps[0].text, 'at tap, and more');
});

test('a long message about a card or a review note goes whole; past the limit nothing is sent and the text stays', async () => {
  const over = 'c'.repeat(32001), whole = `${'point '.repeat(5000)}END`;
  const h = attachmentComposer();
  h.ta.value = over;
  await h.ctx.submitContextComposer();
  assert.equal(h.log.dumps.length, 0);
  assert.equal(h.ta.value, over);
  assert.match(h.log.toasts.at(-1), /^Not sent: 1 characters over/);
  h.ta.value = whole;
  await h.ctx.submitContextComposer();
  assert.deepEqual(h.log.dumps.map(d => d.text), [whole]);

  const r = attachmentComposer(), decided = [];
  r.ctx.decide = async (...args) => { decided.push(args[2]); };
  r.st.review = { intent: 'stress_test', provider: 'codex' };
  r.ta.value = over;
  await r.ctx.submitContextComposer();
  assert.deepEqual(decided, []);
  assert.equal(r.ta.value, over);
  r.ta.value = whole;
  await r.ctx.submitContextComposer();
  assert.deepEqual(decided, [whole]);
});
