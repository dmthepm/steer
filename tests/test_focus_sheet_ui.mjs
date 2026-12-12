import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import * as SteerCore from "../shared/steer_core.js";

const ROOT = path.resolve(import.meta.dirname, "..");

function makeEl(id = "") {
  const listeners = new Map();
  return {
    id,
    hidden: true,
    scrollTop: 0,
    style: {},
    innerHTML: "",
    textContent: "",
    dataset: {},
    attrs: {},
    focused: false,
    isConnected: true,
    classList: {
      _set: new Set(),
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
      contains(c) { return this._set.has(c); },
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    focus() { this.focused = true; },
    addEventListener(type, fn) { listeners.set(type, fn); },
    emit(type, event) { listeners.get(type)?.(event); },
    closest(sel) {
      if (sel === "[data-focus-owner]" && this.dataset.focusOwner) return this;
      if (sel === "[data-focus-close]" && this.dataset.focusClose !== undefined) return this;
      if (sel === "[data-focus-steer]" && this.dataset.focusSteer) return this;
      if (sel === "[data-focus-catchup]" && this.dataset.focusCatchup) return this;
      return null;
    },
  };
}

// A team that reported one idle role: the measured evidence a fleetByTeam team carries.
const IDLE = { size: 1, quiet: [{ name: "role", state: "idle" }] };

function loadFocusContext(systemData) {
  const focusSheet = makeEl("focusSheet");
  const focusSheetPanel = makeEl("focusSheetPanel");
  const focusSheetContent = makeEl("focusSheetContent");
  const backdrop = makeEl("backdrop");
  focusSheet.querySelector = selector => selector === ".bal-backdrop" ? backdrop : null;
  const docListeners = [];
  const calls = { composer: [], catchup: [], overflow: 0 };

  const ctx = {
    console,
    window: { SteerCore },
    // The sheet reads the same team as the card: one measured idle role unless a test says otherwise.
    teamForOwner: (owner) => ({ owner, ...IDLE }),
    setTimeout,
    clearTimeout,
    Math,
    Number,
    String,
    Array,
    Object,
    Set,
    Map,
    Boolean,
    esc(s) {
      return String(s ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    },
    WORKSPACE_LIST: [
      { id: "product", label: "Product" },
      { id: "ops", label: "Ops" },
      { id: "personal", label: "Personal" },
    ],
    ownerName(id) {
      const m = { product: "Product", ops: "Ops", personal: "Personal" };
      return m[id] || id;
    },
    ownerChipHtml(owner, cls, label) {
      return `<span class="${cls}">&gt;_ ${label || owner}</span>`;
    },
    lastSystemData: systemData,
    state: { items: [] },
    triggerHaptic() {},
    _syncBodyOverflow() { calls.overflow += 1; },
    openContextComposer(ref, opts) { calls.composer.push({ ref, opts }); return true; },
    requestWorkspaceCatchup(ev, owner) { calls.catchup.push(owner); },
    document: {
      activeElement: null,
      getElementById(id) {
        return { focusSheet, focusSheetPanel, focusSheetContent }[id] || null;
      },
      addEventListener(type, fn) { docListeners.push({ type, fn }); },
    },
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/primitives.js"), "utf8"), ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/focus_sheet.js"), "utf8"), ctx, {
    filename: "focus_sheet.js",
  });
  return { ctx, focusSheet, focusSheetPanel, focusSheetContent, backdrop, docListeners, calls };
}

test("focus_sheet.js is registered in static_assets.py, index.html, and stays under 24KB", () => {
  const jsBytes = fs.statSync(path.join(ROOT, "static/js/focus_sheet.js")).size;
  assert.ok(jsBytes < 24000, `focus_sheet.js is ${jsBytes} bytes (cap 24000)`);
  const assetsPy = fs.readFileSync(path.join(ROOT, "static_assets.py"), "utf8");
  const indexHtml = fs.readFileSync(path.join(ROOT, "static/index.html"), "utf8");
  assert.ok(assetsPy.includes('"/static/js/focus_sheet.js"'));
  assert.ok(indexHtml.includes('src="/static/js/focus_sheet.js"'));
  assert.ok(indexHtml.includes('id="focusSheet"'));
});

test("Every card draws the same DONE · NOW · NEXT rail: Healthy, Stalled (hatched NEXT + banner) and Calm Clear (dashed zeros)", () => {
  const data = {
    steer_counts: { product: 1, ops: 0, personal: 0 },
    focus: {
      product: {
        headline: "Checkout V2 launch",
        set_age_seconds: 600,
        jobs_cap: 3,
        running: [
          { title: "Webhook retry guard", elapsed: "14m", model: "Codex" },
          { title: "Checkout empty state", elapsed: "6m", model: "Opus" },
        ],
        queued: [
          { title: "Billing preview" },
          { title: "Email copy pass" },
          { title: "Mobile QA" },
          { title: "Launch checklist" },
        ],
        shipped: [
          { title: "Cache key purge", age: "18m ago" },
          { title: "Pricing banner", age: "2h ago" },
          { title: "Cart tax rounding", age: "4h ago" },
        ],
      },
      ops: {
        headline: "Release pipeline refresh",
        set_age_seconds: 600,
        jobs_cap: 2,
        stall_reason: "quota or paused, nothing running",
        running: [],
        queued: [{ title: "Canary deploy" }, { title: "Changelog check" }, { title: "Rollback drill" }],
        shipped: [],
      },
      personal: {
        headline: "Weekend trip prep",
        set_age_seconds: 600,
        running: [],
        queued: [],
        shipped: [],
      },
    },
  };
  const { ctx } = loadFocusContext(data);

  // State 1: Healthy / Running
  const prodHtml = ctx.focusTeamRowHtml({ owner: "product", teamName: "Product", isSystem: false, ...IDLE }, data);
  assert.ok(prodHtml.includes('data-focus-state="running"'));
  assert.ok(prodHtml.includes('<span class="focus-for-you"><span class="focus-dot" aria-hidden="true"></span>1 for you</span>'));
  assert.ok(!prodHtml.includes("2/3"), "row must NOT show /3 slot cap");
  assert.ok(!prodHtml.includes("Engine"), "row must NOT show Engine wording");
  assert.ok(!prodHtml.includes("cap 3"), "row must NOT show cap 3");
  assert.ok(prodHtml.includes("Checkout V2 launch"));
  assert.ok(prodHtml.includes('class="pipe-seg is-done" style="flex:3 1 0"'));
  assert.ok(prodHtml.includes('class="pipe-seg is-now" style="flex:2 1 0"'));
  assert.ok(prodHtml.includes('class="pipe-seg is-next" style="flex:4 1 0"'));
  assert.ok(prodHtml.includes("<b>3</b> DONE"));
  assert.ok(prodHtml.includes("<b>2</b> NOW"));
  assert.ok(prodHtml.includes("<b>4</b> NEXT"));
  assert.ok(!prodHtml.includes("last 18m ago"), "the card is four lines; shipped ages live in the sheet");
  assert.match(prodHtml, /<div class="focus-line"><span class="focus-line-k">NEXT<\/span><span class="focus-line-t">Billing preview<\/span><\/div>/);

  // State 2: Stalled (running == 0 && queued > 0)
  const opsHtml = ctx.focusTeamRowHtml({ owner: "ops", teamName: "Ops", isSystem: false, ...IDLE }, data);
  assert.ok(opsHtml.includes("is-stalled") && opsHtml.includes('data-focus-state="stalled"'));
  assert.ok(opsHtml.includes('<span class="focus-for-you is-zero">0 for you</span>'), "every card carries the count; a zero is quiet");
  const labels = html => [...html.matchAll(/<span class="pipe-lbl is-([a-z]+)"[^>]*><b>([^<]*)<\/b> ([A-Z]+)</g)].map(m => `${m[2]} ${m[3]}:${m[1]}`);
  assert.deepEqual(labels(opsHtml), ["0 DONE:empty", "0 NOW:empty", "3 NEXT:waiting"], "one label set; NEXT is the hatched waiting segment");
  assert.ok(opsHtml.includes('class="pipe-seg is-waiting" style="flex:3 1 0"'));
  assert.doesNotMatch(opsHtml, /WAITING</);
  assert.ok(opsHtml.includes("STALLED</span> · quota or paused, nothing running"));

  // Default stall reason when stall_reason is omitted
  const defaultStallData = {
    steer_counts: { ops: 0 },
    focus: { ops: { headline: "Release queue", running: [], queued: [{ title: "Deploy" }], shipped: [] } },
  };
  const defStallHtml = ctx.focusTeamRowHtml({ owner: "ops", teamName: "Ops", isSystem: false, ...IDLE }, defaultStallData);
  assert.ok(defStallHtml.includes("STALLED</span> · paused or waiting — nothing running"));

  // State 3: Calm Clear (running == 0 && queued == 0)
  const clearHtml = ctx.focusTeamRowHtml({ owner: "personal", teamName: "Personal", isSystem: false, ...IDLE }, data);
  assert.ok(clearHtml.includes('data-focus-state="clear"'));
  assert.ok(clearHtml.includes("0 for you"));
  assert.deepEqual(labels(clearHtml), ["0 DONE:empty", "0 NOW:empty", "0 NEXT:empty"], "the rail stays, drawn dashed");
  assert.match(clearHtml, /<div class="focus-line is-clear"><span class="focus-line-k">ALL CLEAR<\/span><span class="focus-line-t">nothing running or waiting<\/span><\/div>/);

  // No focus, roles all idle: the same card, "No priority set", a measured ALL CLEAR, no age.
  const noneHtml = ctx.focusTeamRowHtml({ owner: "finance", teamName: "Finance", isSystem: false, active: true, size: 2, counts: {}, live: [], quiet: [{ state: "idle" }, { state: "idle" }] }, data);
  assert.match(noneHtml, /<div class="team-row is-focus is-clear" id="sys-team-finance" data-team="finance" data-focus-state="clear">/);
  assert.match(noneHtml, /<div class="focus-headline is-unset">No priority set<\/div>/);
  assert.deepEqual(labels(noneHtml), ["0 DONE:empty", "0 NOW:empty", "0 NEXT:empty"]);
  assert.match(noneHtml, /data-focus-owner="finance" aria-label="Finance: no priority set\. 0 done, 0 now, 0 next\. all clear: nothing running or waiting\. 0 for you"/);
  assert.doesNotMatch(noneHtml, /focus-set-age|btn-catchup/);

  // A team that has reported nothing at all (no roles, Pulse or focus) is unknown, never clear.
  const silentHtml = ctx.focusTeamRowHtml({ owner: "finance", teamName: "Finance", isSystem: false, active: false, size: 0, counts: {}, live: [], pulse: null }, data);
  assert.match(silentHtml, /data-focus-state="nodata"/);
  assert.deepEqual(labels(silentHtml), ["? DONE:unknown", "? NOW:unknown", "? NEXT:unknown"]);
  assert.match(silentHtml, /focus-line-k">NO DATA<\/span><span class="focus-line-t">nothing reported yet</);
  assert.doesNotMatch(silentHtml, /ALL CLEAR|all clear/);
});

test("Live Focus Sheet shows (cap N) ONLY when jobs_cap is set, escapes XSS including stall_reason, and routes Steer + Catch Me Up", () => {
  const xss = '<img src=x onerror="alert(1)">';
  const data = {
    steer_counts: { product: 2, ops: 0 },
    focus: {
      product: {
        headline: `Launch ${xss}`,
        jobs_cap: 3,
        running: [{ title: `Build ${xss}`, elapsed: "8m", model: `Codex${xss}` }],
        queued: [{ title: `Next ${xss}` }],
        shipped: [{ title: `Done ${xss}`, age: "5m ago" }],
      },
      ops: {
        headline: "Quiet ops work",
        stall_reason: `Paused ${xss}`,
        running: [],
        queued: [{ title: "Deploy check" }],
        shipped: [],
      },
    },
  };
  const { ctx, focusSheet, focusSheetContent, docListeners, calls } = loadFocusContext(data);

  // Row HTML escapes XSS in both running headline and stalled stall_reason
  const prodRow = ctx.focusTeamRowHtml({ owner: "product", teamName: "Product", isSystem: false, ...IDLE }, data);
  assert.ok(!prodRow.includes("<img"), "running row escapes XSS");
  assert.ok(prodRow.includes("&lt;img"));
  const opsRow = ctx.focusTeamRowHtml({ owner: "ops", teamName: "Ops", isSystem: false, ...IDLE }, data);
  assert.ok(!opsRow.includes("<img"), "stalled row escapes stall_reason XSS");
  assert.ok(opsRow.includes("Paused &lt;img"));

  // Open Focus Sheet for product (with jobs_cap=3)
  assert.equal(ctx.openFocusSheet("product"), true);
  assert.equal(focusSheet.hidden, false);
  assert.equal(focusSheet.getAttribute("aria-hidden"), "false");
  assert.ok(focusSheetContent.innerHTML.includes("1 running (cap 3) · 2 waiting on you"));
  assert.ok(focusSheetContent.innerHTML.includes("RUNNING NOW (1)"));
  assert.doesNotMatch(focusSheetContent.innerHTML, /0 tok/);
  assert.ok(focusSheetContent.innerHTML.includes("QUEUED NEXT (1)"));
  assert.ok(focusSheetContent.innerHTML.includes("SHIPPED TODAY (1)"));
  assert.ok(!focusSheetContent.innerHTML.includes("<img"), "sheet escapes XSS");

  // Open Focus Sheet for ops (stalled, without jobs_cap -> no '(cap ...)', shows escaped stall banner)
  assert.equal(ctx.openFocusSheet("ops"), true);
  assert.ok(focusSheetContent.innerHTML.includes("Stalled · 0 waiting on you"));
  assert.ok(!focusSheetContent.innerHTML.includes("(cap"));
  assert.ok(focusSheetContent.innerHTML.includes("Paused &lt;img"));
  assert.ok(!focusSheetContent.innerHTML.includes("<img"), "stalled sheet escapes XSS");

  // Delegated click on Steer button closes sheet and opens contextual composer
  const clickHandler = docListeners.find(l => l.type === "click").fn;
  const steerBtn = makeEl();
  steerBtn.dataset.focusSteer = "product";
  clickHandler({ target: steerBtn, preventDefault() {} });
  assert.equal(focusSheet.hidden, true);
  assert.equal(calls.composer.length, 1);
  assert.deepEqual({ ...calls.composer[0].ref }, { kind: "team", id: "product" });
  assert.equal(calls.composer[0].opts.owner, "product");

  // Delegated click on Deep Catch Me Up closes sheet and triggers catch-up
  ctx.openFocusSheet("product");
  const cuBtn = makeEl();
  cuBtn.dataset.focusCatchup = "product";
  clickHandler({ target: cuBtn, preventDefault() {} });
  assert.equal(focusSheet.hidden, true);
  assert.deepEqual(calls.catchup, ["product"]);
});

test("Pipeline Row and Sheet preserve live work when an explicit stall reason is set", () => {
  const focus = {
    headline: "Release", stall_reason: "Launch paused",
    queued: [], running: [{ title: "Verify release", elapsed: "1h 5m", model: "Codex" }],
  };
  const data = { pulse: [{ owner: "ops", focus }] };
  const { ctx } = loadFocusContext(data);
  const renderRow = () => ctx.focusTeamRowHtml({ owner: "ops", teamName: "Ops", ...IDLE }, data);
  assert.match(renderRow(), /data-focus-state="stalled"/);
  assert.match(renderRow(), /<b>1<\/b> NOW/);
  const sheet = ctx.renderFocusSheetHtml("ops");
  assert.match(sheet, /STALLED<\/span> · Launch paused/);
  assert.match(sheet, /RUNNING NOW \(1\)/);
  assert.match(sheet, /Verify release.*1h 5m.*Codex/);
  focus.queued.push({ title: "Publish" });
  focus.stall_reason = "";
  assert.match(renderRow(), /data-focus-state="running"/);
  assert.doesNotMatch(renderRow(), /STALLED/);
  focus.running = [];
  assert.match(renderRow(), /data-focus-state="stalled"/);
  focus.queued = [];
  assert.match(renderRow(), /data-focus-state="clear"/);
});

test("Focus Sheet swipe dismisses through the shared gesture and restores focus", async () => {
  const data = { focus: { ops: { headline: "Release" } } };
  const { ctx, focusSheet, focusSheetPanel: panel, focusSheetContent: content, backdrop, calls } = loadFocusContext(data);
  const trigger = makeEl("trigger");
  const swipe = target => {
    panel.emit("touchstart", { target, touches: [{ clientX: 180, clientY: 400 }] });
    panel.emit("touchmove", { touches: [{ clientX: 180, clientY: 510 }] });
    panel.emit("touchend");
  };
  ctx.openFocusSheet("ops", trigger);
  content.scrollTop = 50;
  swipe(content);
  assert.equal(panel.style.transform, "");
  assert.equal(focusSheet.hidden, false);
  swipe({ closest: selector => selector === ".set-grabber" });
  assert.equal(panel.style.transform, "translateY(100%)");
  assert.equal(backdrop.style.opacity, "0");
  await new Promise(resolve => setTimeout(resolve, 175));
  assert.equal(focusSheet.hidden, true);
  assert.equal(focusSheet.getAttribute("aria-hidden"), "true");
  assert.equal(panel.style.transform, "");
  assert.equal(backdrop.style.opacity, "");
  assert.equal(trigger.focused, true);
  assert.equal(calls.overflow, 2);
});

test("hand-set focus shows its age and dims when stale; owed rows show ages; shipped count equals the rows shown", () => {
  const data = {
    steer_counts: { product: 0, ops: 0, personal: 0 },
    focus: {
      product: {
        headline: "Checkout V2 launch", set_age_seconds: 12 * 60,
        running: [{ title: "Webhook retry guard", elapsed: "14m" }],
        queued: [{ title: "Checkout cache rollout plan", code: "PS6", age: "2d" }, { title: "Mobile QA" }],
        shipped: [{ title: "Release 0.9 shipped", code: "PS9", age: "18m ago" }, { title: "Pricing banner", code: "PS8", age: "2h ago" }],
      },
      ops: {
        headline: "Release pipeline refresh", set_age_seconds: 5 * 3600, stale: true, stall_expired: true,
        running: [], queued: [], shipped: [],
      },
      personal: { headline: "Owed work", running: [], queued: [{ title: "Book the dentist", code: "D4", age: "35m" }], shipped: [] },
    },
  };
  const { ctx } = loadFocusContext(data);

  const prodRow = ctx.focusTeamRowHtml({ owner: "product", teamName: "Product", isSystem: false, ...IDLE }, data);
  assert.ok(prodRow.includes('<span class="focus-set-age">set 12m ago</span>'));
  assert.ok(prodRow.includes('<div class="focus-headline">Checkout V2 launch</div>'), "fresh text is not dimmed");
  const prodSheet = ctx.renderFocusSheetHtml("product", data);
  assert.ok(prodSheet.includes("· focus set 12m ago"));
  assert.ok(prodSheet.includes('<span class="fsh-chip">Checkout cache rollout plan · 2d</span>'));
  assert.ok(prodSheet.includes('<span class="fsh-chip">Mobile QA</span>'), "a hand-set entry carries no invented age");
  const shippedCount = Number(/SHIPPED TODAY \((\d+)\)/.exec(prodSheet)[1]);
  assert.equal(shippedCount, prodSheet.split('class="fsh-ship-row"').length - 1, "the count is the rows shown");
  assert.equal(shippedCount, 2);
  assert.ok(prodRow.includes(`<b>${shippedCount}</b> DONE`), "the row's DONE count is the same list");

  const opsRow = ctx.focusTeamRowHtml({ owner: "ops", teamName: "Ops", isSystem: false, ...IDLE }, data);
  assert.ok(opsRow.includes('<div class="focus-headline is-stale">Release pipeline refresh</div>'));
  assert.ok(opsRow.includes('<span class="focus-set-age">set 5h ago</span>'));
  assert.ok(!opsRow.includes("STALLED"), "an expired stall line is gone, not replaced by a default");
  assert.ok(ctx.renderFocusSheetHtml("ops", data).includes('class="fsh-title is-stale"'));

  const ownRow = ctx.focusTeamRowHtml({ owner: "personal", teamName: "Personal", isSystem: false, ...IDLE }, data);
  assert.ok(!ownRow.includes("focus-set-age"), "a focus derived only from owed work has no hand-set age");
  assert.equal(SteerCore.focusSetAgeText({ set_age_seconds: null, stale: true }), "set a while ago");
  assert.equal(SteerCore.focusSetAgeText({ set_age_seconds: 3 * 86400 }), "set 3d ago");
});

test("roles on the card: a blocked or down role is line 4 (worst first), a standby team is muted, derived text is no priority", () => {
  const data = {
    steer_counts: {},
    focus: {
      product: { headline: "Owed work", running: [], queued: [{ title: "Reply to the vendor", code: "P4" }], shipped: [] },
      ops: { headline: "Live work", running: [{ title: "Lane" }], queued: [], shipped: [] },
    },
  };
  const { ctx } = loadFocusContext(data);
  const card = (owner, extra) => ctx.focusTeamRowHtml({ owner, teamName: owner[0].toUpperCase() + owner.slice(1), isSystem: false, active: true, size: 3, counts: {}, ...extra }, data);
  const line = html => (html.match(/<div class="focus-line[^"]*"><span class="focus-line-k">([A-Z ]+)<\/span><span class="focus-line-t">([^<]*)</) || []).slice(1);

  const product = card("product", { counts: { blocked: 1 } });
  assert.match(product, /<div class="focus-headline is-unset">No priority set<\/div>/, "a focus derived from the owed list is not a priority");
  assert.deepEqual(line(product), ["BLOCKED", "1 of 3 roles blocked"], "a blocked role beats the next owed card");
  assert.match(product, /class="team-row is-focus is-stalled is-alert"/);
  assert.match(product, /<span class="pipe-lbl is-waiting"[^>]*><b>1<\/b> NEXT/);

  const ops = card("ops", { counts: { offline: 1, blocked: 1, error: 1 } });
  assert.match(ops, /<div class="focus-headline is-unset">No priority set<\/div>/, "'Live work' is a placeholder, not a priority");
  assert.deepEqual(line(ops), ["DOWN", "1 of 3 roles down · 2 blocked"]);
  assert.match(ops, /<b>1<\/b> NOW/);

  const calm = card("personal", { active: false, size: 1, quiet: [{ name: "personal-notes", state: "idle" }] });
  assert.match(calm, /class="team-row is-focus is-clear is-standby"/);
  assert.deepEqual(line(calm), ["ALL CLEAR", "nothing running or waiting"]);
  assert.doesNotMatch(calm, /is-alert/);
});

test("the sheet opens for a team with no focus: roles, Steer and Catch me up, no priority in the title", () => {
  const { ctx, focusSheetContent } = loadFocusContext({ steer_counts: { ops: 1 }, focus: {} });
  ctx.teamRolesHtml = owner => `<div class="fsh-sec fsh-roles">ROLES for ${owner}</div>`;
  const idle = { owner: "ops", teamName: "Ops", size: 2, counts: {}, live: [], quiet: [{ state: "idle" }, { state: "done" }], pulse: null, active: false };
  ctx.teamForOwner = () => idle;
  assert.equal(ctx.openFocusSheet("ops"), true);
  let html = focusSheetContent.innerHTML;
  assert.match(html, /<h2 class="fsh-title" id="focusSheetTitle">Ops<\/h2>/);
  assert.match(html, /All clear · 1 waiting on you/);
  assert.match(html, /ROLES for ops/);
  assert.match(html, /data-focus-steer="ops">Steer Ops</);
  assert.match(html, /data-focus-catchup="ops"/);
  assert.equal(ctx.renderFocusSheetHtml('x"><img'), "", "an owner that is not a workspace id opens nothing");

  // Security case 2: a working terminal and no focus reads the same on the card and in the sheet.
  const busy = { ...idle, active: true, counts: { working: 1 }, live: [{ name: "ops-lane", display_label: "Cache lane", state: "working" }] };
  ctx.teamForOwner = () => busy;
  assert.match(ctx.focusTeamRowHtml(busy), /<b>1<\/b> NOW/);
  html = ctx.renderFocusSheetHtml("ops");
  assert.match(html, /1 running · 1 waiting on you/);
  assert.match(html, /RUNNING NOW \(1\)[\s\S]*Cache lane/);
  assert.doesNotMatch(html, /All clear|RUNNING NOW \(0\)/);

  // A silent team's sheet says it has no data, never "All clear".
  ctx.teamForOwner = () => ({ ...idle, size: 0 });
  html = ctx.renderFocusSheetHtml("ops");
  assert.match(html, /No data reported yet · 1 waiting on you/);
  assert.doesNotMatch(html, /All clear|No autonomous jobs/);
});
