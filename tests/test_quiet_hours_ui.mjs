// Settings › Notifications: editable Quiet FYIs start/end hours (two native selects under the switch row).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function el(extra = {}) {
  const attrs = {};
  return { hidden: false, disabled: false, textContent: "", isConnected: true, attrs, setAttribute: (k, v) => { attrs[k] = v; }, ...extra };
}

function load({ respond = () => ({ ok: true, body: {} }), demo = false } = {}) {
  const calls = [];
  const toasts = [];
  const nodes = {};
  const body = el();
  const doc = { body, activeElement: body };
  const select = () => {
    const s = el({ options: Array.from({ length: 24 }, (_, n) => ({ value: String(n), disabled: false })), value: "0" });
    s.focus = () => { doc.activeElement = s; };
    return s;
  };
  Object.assign(nodes, {
    setQuietSwitch: el(),
    setQuietTitle: el(),
    setQuietHoursRow: el(),
    setQuietStart: select(),
    setQuietEnd: select(),
    settingsBody: el(),
  });
  const ctx = {
    console,
    setTimeout,
    STEER_CONFIG: { demo_mode: demo },
    Intl: { DateTimeFormat: () => ({ resolvedOptions: () => ({ timeZone: "Asia/Tokyo" }) }) },
    toast: msg => toasts.push(msg),
    triggerHaptic() {},
    fetch: async (url, opts) => {
      calls.push({ url, opts });
      const r = respond(opts);
      if (r instanceof Error) throw r;
      return { ok: r.ok, status: r.ok ? 200 : 400, json: async () => r.body };
    },
    document: Object.assign(doc, {
      documentElement: { getAttribute: () => null, setAttribute() {}, classList: { add() {}, remove() {} } },
      querySelector: sel => (sel === "#setQuietRow .set-switch" ? nodes.setQuietSwitch : null),
      querySelectorAll: () => [],
      getElementById: id => nodes[id] || null,
    }),
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js/settings.js"), "utf8"), ctx, { filename: "settings.js" });
  const setPrefs = p => vm.runInContext(`quietFyiPrefs = ${JSON.stringify(p)}; syncQuietFyiRow();`, ctx);
  const prefs = () => vm.runInContext("quietFyiPrefs", ctx);
  return { ctx, calls, toasts, nodes, setPrefs, prefs, doc };
}

const disabledHours = s => s.options.filter(o => o.disabled).map(o => Number(o.value));
const PREFS = { enabled: true, start_hour: 18, end_hour: 7, timezone: "America/Los_Angeles" };

test("renders 24 labelled hour options per select under the switch row", () => {
  const { ctx } = load();
  const html = ctx.renderQuietFyiRowHtml();
  assert.ok(html.indexOf('id="setQuietRow"') < html.indexOf('id="setQuietHoursRow"'));
  for (const [id, label] of [["setQuietStart", "Quiet FYIs start hour"], ["setQuietEnd", "Quiet FYIs end hour"]]) {
    const sel = html.split(`id="${id}"`)[1].split("</select>")[0];
    assert.ok(sel.includes(`aria-label="${label}"`));
    assert.ok(sel.includes('onchange="updateQuietFyiHours()"'));
    const labels = [...sel.matchAll(/<option value="(\d+)">([^<]+)<\/option>/g)].map(m => [Number(m[1]), m[2]]);
    assert.equal(labels.length, 24);
    assert.deepEqual(labels.slice(0, 2), [[0, "12 AM"], [1, "1 AM"]]);
    assert.deepEqual(labels[12], [12, "12 PM"]);
    assert.deepEqual(labels[23], [23, "11 PM"]);
  }
  assert.ok(html.includes('<span class="set-hours-sep">to</span>'));
});

test("sync sets values, disables the opposite hour, and disables while loading", () => {
  const { nodes, setPrefs, ctx } = load();
  ctx.syncQuietFyiRow();
  assert.equal(nodes.setQuietHoursRow.hidden, false);
  assert.equal(nodes.setQuietStart.disabled, true);
  assert.equal(nodes.setQuietEnd.disabled, true);
  setPrefs({ ...PREFS, start_hour: 20, end_hour: 8 });
  assert.equal(nodes.setQuietTitle.textContent, "Quiet FYIs (8 PM – 8 AM)");
  assert.equal(nodes.setQuietStart.value, "20");
  assert.equal(nodes.setQuietEnd.value, "8");
  assert.deepEqual(disabledHours(nodes.setQuietStart), [8]);
  assert.deepEqual(disabledHours(nodes.setQuietEnd), [20]);
  assert.equal(nodes.setQuietStart.disabled, false);
  assert.equal(nodes.setQuietEnd.disabled, false);
});

test("hours row hides while Quiet FYIs is off", () => {
  const { nodes, setPrefs } = load();
  setPrefs({ ...PREFS, enabled: false });
  assert.equal(nodes.setQuietHoursRow.hidden, true);
  setPrefs(PREFS);
  assert.equal(nodes.setQuietHoursRow.hidden, false);
});

test("updateQuietFyiHours updates optimistically and PUTs start/end with the device timezone", async () => {
  let release;
  const gate = new Promise(r => { release = r; });
  const { ctx, nodes, calls, toasts, setPrefs, prefs, doc } = load({
    respond: opts => ({ ok: true, body: { fyi_quiet_hours: { ...PREFS, ...JSON.parse(opts.body).fyi_quiet_hours } } }),
  });
  setPrefs(PREFS);
  nodes.setQuietStart.value = "20";
  doc.activeElement = nodes.setQuietStart;
  const fetchStub = ctx.fetch;
  ctx.fetch = async (...a) => { await gate; return fetchStub(...a); };
  const pending = ctx.updateQuietFyiHours();
  assert.equal(nodes.setQuietTitle.textContent, "Quiet FYIs (8 PM – 7 AM)");
  assert.equal(nodes.setQuietStart.disabled, true, "disabled while saving");
  doc.activeElement = doc.body; // a disabled select drops focus
  release();
  await pending;
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/preferences");
  assert.equal(calls[0].opts.method, "PUT");
  assert.deepEqual(JSON.parse(calls[0].opts.body), { fyi_quiet_hours: { start_hour: 20, end_hour: 7, timezone: "Asia/Tokyo" } });
  assert.equal(prefs().start_hour, 20);
  assert.equal(prefs().timezone, "Asia/Tokyo");
  assert.equal(nodes.setQuietStart.disabled, false);
  assert.deepEqual(disabledHours(nodes.setQuietEnd), [20]);
  assert.equal(doc.activeElement, nodes.setQuietStart, "focus returns to the select");
  assert.deepEqual(toasts, ["Quiet FYIs set to 8 PM – 7 AM"]);
});

test("updateQuietFyiHours rolls back on a server error", async () => {
  const { ctx, nodes, toasts, setPrefs, prefs } = load({
    respond: () => ({ ok: false, body: { error: "start_hour and end_hour must differ" } }),
  });
  setPrefs(PREFS);
  nodes.setQuietEnd.value = "9";
  await ctx.updateQuietFyiHours();
  assert.equal(prefs().end_hour, 7);
  assert.equal(nodes.setQuietEnd.value, "7");
  assert.equal(nodes.setQuietTitle.textContent, "Quiet FYIs (6 PM – 7 AM)");
  assert.deepEqual(toasts, ["Quiet FYIs not saved: start_hour and end_hour must differ"]);
});

test("matching hours are reverted without a request; nothing is sent while loading", async () => {
  const { ctx, nodes, calls, toasts, setPrefs } = load();
  await ctx.updateQuietFyiHours();
  assert.equal(calls.length, 0, "no request while prefs are loading");
  setPrefs(PREFS);
  nodes.setQuietStart.value = "7";
  await ctx.updateQuietFyiHours();
  assert.equal(calls.length, 0);
  assert.equal(nodes.setQuietStart.value, "18");
  assert.equal(toasts.length, 1);
});

test("toggle still flips enabled via the shared save and keeps its toasts", async () => {
  const { ctx, nodes, calls, toasts, setPrefs } = load({ respond: () => new Error("offline") });
  setPrefs(PREFS);
  await ctx.toggleQuietFyis();
  assert.deepEqual(JSON.parse(calls[0].opts.body), { fyi_quiet_hours: { enabled: false, timezone: "Asia/Tokyo" } });
  assert.equal(nodes.setQuietSwitch.attrs["aria-checked"], "true", "reverted");
  assert.equal(nodes.setQuietHoursRow.hidden, false);
  assert.deepEqual(toasts, ["Quiet FYIs not saved: offline"]);
});

test("demo mode seeds default hours so the controls are interactive", () => {
  const { ctx, nodes, prefs } = load({ demo: true });
  ctx.fetch = undefined;
  nodes.settingsSheet = el({ querySelector: () => null });
  nodes.settingsPanel = el({ focus() {} });
  ctx._syncBodyOverflow = () => {};
  ctx.renderSettingsBodyHtml = () => ""; // the rest of the sheet is covered elsewhere
  ctx.bindSheetSwipeDown = () => ({ reset() {} });
  ctx.openSettingsSheet();
  assert.deepEqual({ ...prefs() }, PREFS);
  assert.equal(nodes.setQuietStart.value, "18");
  assert.equal(nodes.setQuietStart.disabled, false);
});
