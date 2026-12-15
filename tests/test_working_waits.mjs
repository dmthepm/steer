// Working (PWA) splits waits (`steer ack <CODE> "..." --until <time>`) into one Waiting card, marks a wait past its
// time Late in its workspace, and the pill reads "N working · M waiting". Fictional fixtures only.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");

const NOW = Date.parse("2027-01-05T18:00:00Z");
const iso = (mins) => new Date(Date.now() + mins * 60_000).toISOString();
const rows = () => [
  { code: "OP1", owner: "ops", subject: "Webhook fix", delivery_status: "delivered", waiting_ack: { status: "Deploying tonight", at: iso(-5) } },
  { code: "OP2", owner: "ops", subject: "Vendor countersign", delivery_status: "delivered",
    waiting_ack: { status: "Legal has it; back tomorrow", at: iso(-40), until: iso(18 * 60) }, waiting_until: iso(18 * 60) },
  { code: "PR3", owner: "product", subject: "Pricing readout", delivery_status: "delivered",
    waiting_ack: { status: "Readout by 2pm", at: iso(-300), until: iso(-95) }, waiting_until: iso(-95) },
  { code: "PR4", owner: "product", subject: "Sample review", delivery_status: "delivered",
    waiting_ack: { status: "Auditor replies in an hour", at: iso(-2), until: iso(60) }, waiting_until: iso(60) },
];

test("due state, split and soonest-first order come from waiting_until", () => {
  assert.equal(core.workingDueState({}, NOW), "");
  assert.equal(core.workingDueState({ waiting_until: "2027-01-05T19:00:00Z" }, NOW), "waiting");
  assert.equal(core.workingDueState({ waiting_until: "2027-01-05T18:00:00Z" }, NOW), "late", "late from the due time on");
  assert.equal(core.workingDueState({ waiting_until: "garbage" }, NOW), "");
  const split = core.splitWorkingRows(rows());
  assert.deepEqual(split.active.map((w) => w.code), ["OP1", "PR3"], "a late wait is back with its workspace");
  assert.deepEqual(split.waiting.map((w) => w.code), ["PR4", "OP2"], "the soonest wait first");
});

test("the pill reads N working · M waiting, and the counts keep the pane total", () => {
  const c = core.activityCounts({ waiting: rows(), parkedActions: [], snoozed: [] });
  assert.deepEqual([c.working, c.active, c.waiting], [4, 2, 2]);
  assert.equal(core.workingPillLabel(c), "2 working · 2 waiting");
  assert.equal(core.workingPillLabel({ working: 2, waiting: 2 }), "2 waiting");
  assert.equal(core.workingPillLabel({ working: 3 }), "3 working");
  assert.equal(core.homePillState({}, c).label, "2 working · 2 waiting");
  assert.equal(core.homePillState({}, { working: 3 }).label, "3 working", "no waits: the pill is unchanged");
});

test("an agent working right now stays in Working whatever its --until; only a paused wait goes to Waiting", () => {
  const live = { code: "OP5", owner: "ops", subject: "Lane running", delivery_status: "delivered",
    active_working_since: iso(-3), waiting_ack: { status: "Lane is running; PR by 17:00", at: iso(-3), until: iso(90) },
    waiting_until: iso(90) };
  const paused = rows()[3];
  const split = core.splitWorkingRows([live, paused]);
  assert.deepEqual(split.active.map((w) => w.code), ["OP5"], "a live agent is working, not waiting");
  assert.deepEqual(split.waiting.map((w) => w.code), ["PR4"], "a wait with no live agent is a wait");
  const all = [...rows(), live];
  const c = core.activityCounts({ waiting: all, parkedActions: [], snoozed: [] });
  const s = core.splitWorkingRows(all);
  assert.deepEqual([c.working, c.active, c.waiting, c.live], [5, 3, 2, 1]);
  assert.deepEqual([c.active, c.waiting], [s.active.length, s.waiting.length], "the pill counts what the pane shows");
  assert.equal(core.workingPillLabel(c), "3 working · 2 waiting");
  const { ctx, list } = loadActivity();
  ctx.waitingItems = all;
  ctx.renderWaitingList();
  const html = list.innerHTML, at = html.indexOf('data-owner=":waiting"');
  const ops = html.slice(html.indexOf('data-owner="ops"'), html.indexOf('data-owner="product"'));
  assert.match(ops, /data-card-code="OP5"/);
  assert.match(ops, /<span class="wait-active">Working<\/span>/);
  assert.match(ops, /<span>until [^<]+<\/span>/, "the due time shows quietly on the Working row");
  assert.doesNotMatch(html.slice(at), /OP5/);
  assert.match(html.slice(at), /aria-label="Waiting, 2 waiting"/);
});

test("the Herdr mirror of steer_core.js is byte-identical", () => {
  assert.equal(read("shared/steer_core.js"), read("herdr/steer/mods/steer/steer_core.js"));
});

test("the due label names the local day and time", () => {
  const base = new Date(2027, 0, 5, 10, 30).getTime();
  const at = (d, h, m = 0) => new Date(2027, 0, 5 + d, h, m).toISOString();
  assert.equal(core.waitUntilLabel(at(0, 17), base), "until 17:00");
  assert.equal(core.waitUntilLabel(at(1, 9), base), "until tomorrow 09:00");
  assert.equal(core.waitUntilLabel(at(6, 9), base), "until Mon 09:00");
  assert.equal(core.waitUntilLabel(at(9, 9), base), "until 14 Jan");
  assert.equal(core.waitDurLabel(new Date(NOW - 95 * 60_000).toISOString(), NOW), "1h 35m");
});

function loadActivity() {
  const list = { innerHTML: "" };
  const ctx = {
    window: { SteerCore: core },
    esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
    ownerName: (o) => String(o || "").replace(/^./, (c) => c.toUpperCase()),
    localStorage: { getItem: () => null, setItem: () => {} },
    document: { getElementById: (id) => (id === "waitingList" ? list : null), querySelector: () => null },
    DUMP_SUBJECT_SENTINEL: "operator-dump",
    WORKSPACE_LIST: [],
    Date, Set, Array, String, Number, Math, JSON, console,
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/deck.js"), ctx, { filename: "deck.js" });
  vm.runInContext(read("static/js/owner_chip.js"), ctx, { filename: "owner_chip.js" });
  ctx.groupWaitingByOwnerPwa = (items) => {
    const groups = [];
    for (const w of items) {
      let g = groups.find((x) => x.owner === w.owner);
      if (!g) groups.push(g = { owner: w.owner, items: [] });
      g.items.push(w);
    }
    return groups;
  };
  vm.runInContext(read("static/js/activity.js"), ctx, { filename: "activity.js" });
  ctx.waitingItems = rows();
  return { ctx, list };
}

test("Working renders the workspaces, then one Waiting card with owner chips; the late row is tagged", () => {
  const { ctx, list } = loadActivity();
  ctx.renderWaitingList();
  const html = list.innerHTML;
  const at = html.indexOf('data-owner=":waiting"');
  assert.ok(at > html.indexOf('data-owner="ops"') && at > html.indexOf('data-owner="product"'), "Waiting comes last");
  const waits = html.slice(html.lastIndexOf("<section", at));
  assert.match(waits, /<section class="wait-group is-waits" data-owner=":waiting">/);
  assert.match(waits, /aria-label="Waiting, 2 waiting"/);
  assert.match(waits, /<span class="wait-group-name">Waiting<\/span><span class="wait-group-count">2<\/span>/);
  assert.doesNotMatch(waits, /btn-catchup/, "Catch me up belongs to a workspace, not to Waiting");
  assert.ok(waits.indexOf('data-card-code="PR4"') < waits.indexOf('data-card-code="OP2"'));
  assert.match(waits, /until /);
  assert.equal((waits.match(/class="owner-label"/g) || []).length, 2, "each wait names its workspace");
  const product = html.slice(html.indexOf('data-owner="product"'), at);
  assert.match(product, /data-card-code="PR3"/);
  assert.match(product, /<span class="drawer-status is-late">Late<\/span>/);
  assert.match(product, /<span class="wait-late">Due 1h 3\dm ago<\/span>/);
  assert.doesNotMatch(product, /PR4/);
  assert.doesNotMatch(html.slice(0, html.indexOf('data-owner="product"')), /is-late/, "an on-time row carries no Late tag");
});

test("the late and waiting marks have styles, with a reduced-motion-safe card", () => {
  const css = read("static/css/components.css");
  for (const sel of [".wait-group.is-waits", ".drawer-status.is-late", ".wait-late", ".wait-head > .owner-label"]) {
    assert.ok(css.includes(sel), sel);
  }
  assert.match(css, /\.drawer-status\.is-late \{ background: var\(--pulse-warn-bg\); color: var\(--pulse-warn-ink\); \}/);
});

test("a notice newer than the ack is the row's newest word, labelled as still owed", () => {
  const ack = { status: "On it", at: iso(-30) };
  const n = { code: "OP9", subject: "Halfway through the rollout", at: iso(-10), read: true };
  assert.deepEqual(core.workingUpdate({ waiting_ack: ack, latest_notice: n }), { status: n.subject, at: n.at, notice: true });
  const later = iso(-2);
  assert.deepEqual(core.workingUpdate({ waiting_ack: { status: "Rollout done; verifying", at: later }, latest_notice: n }),
    { status: "Rollout done; verifying", at: later, notice: false }, "an ack after the notice wins");
  assert.deepEqual(core.workingUpdate({}), { status: "", at: "", notice: false });
  assert.equal(core.workingUpdate({ latest_notice: { subject: "x", at: "bad" } }).notice, false);
  const { ctx } = loadActivity();
  const html = ctx.renderWaitingRow({ code: "OP9", owner: "ops", subject: "Rollout", delivery_status: "delivered", waiting_ack: ack, latest_notice: n });
  assert.match(html, /<div class="wait-ack">Halfway through the rollout<\/div>/);
  assert.match(html, /<span class="wait-notice">Notice, still owed<\/span>/);
  assert.match(html, /10m ago/);
  const plain = ctx.renderWaitingRow({ code: "OP8", owner: "ops", subject: "Rollout", delivery_status: "delivered", waiting_ack: ack });
  assert.doesNotMatch(plain, /wait-notice/);
});
