// HS322: Machine → Routines rows grouped by workspace + Routine Inspector (pipeline, SKILL.md, inline Steer).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const API_SRC = read("static/js/api.js");
// The real Brain Dump POST helper, lifted verbatim from api.js.
const POST_DUMP_SRC = API_SRC.slice(API_SRC.indexOf("async function postDump("), API_SRC.indexOf("\n}\n", API_SRC.indexOf("async function postDump(")) + 3);

// Real clock (the inspector reads Date.now()); +30s slack keeps "in 5h 25m" stable across the test run.
const NOW = Date.now();
const SLACK = 30e3;
const iso = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");
const WORKSPACES = [{ id: "ops", label: "Ops" }, { id: "product", label: "Product" }];
const LABELS = { ops: "Ops", product: "Product" };

const ROUTINES = [
  { id: "nightly-review", owner: "product", mode: "routine", schedule: "0 0 * * *", timezone: "UTC", skill: "daily-architect-review",
    enabled: true, expires: null, status: "scheduled", next_run_at: iso(NOW + 12 * 3600e3 + SLACK), last_run_at: iso(NOW - 12 * 3600e3),
    kind: "skill", has_preflight: false, script_name: "", template: "claude-review", on_change: false, max_minutes: 25 },
  { id: "release-notes", owner: "ops", mode: "routine", schedule: "0 3 * * *", timezone: "America/Los_Angeles", skill: "release-notes-draft",
    enabled: true, expires: null, status: "done", next_run_at: iso(NOW + (5 * 60 + 25) * 60e3 + SLACK), last_run_at: iso(NOW - 18 * 3600e3),
    kind: "cli_skill", has_preflight: true, script_name: "collect_merged_prs.py", template: "", on_change: false, max_minutes: null },
  { id: "release-watch", owner: "ops", mode: "watch", schedule: "*/30 * * * *", timezone: "UTC", skill: "",
    enabled: true, expires: null, status: "quiet", next_run_at: iso(NOW + 18 * 60e3 + SLACK), last_run_at: iso(NOW - 12 * 60e3),
    kind: "watch", has_preflight: false, script_name: "release_watch.sh", template: "", on_change: true, max_minutes: null },
  { id: "weekly-digest-for-the-whole-product-team", owner: "product", mode: "routine", schedule: "0 16 * * 5", timezone: "America/Los_Angeles",
    skill: "weekly-digest", enabled: false, expires: null, status: "disabled", next_run_at: null, last_run_at: null,
    kind: "skill", has_preflight: false, script_name: "", template: "", on_change: false, max_minutes: null },
];

function el(id) {
  const classes = new Set();
  return {
    id, innerHTML: "", value: "", disabled: false, isConnected: true, style: {}, attrs: {}, focused: 0,
    classList: { add: (...c) => c.forEach((x) => classes.add(x)), remove: (...c) => c.forEach((x) => classes.delete(x)), contains: (c) => classes.has(c) },
    setAttribute(k, v) { this.attrs[k] = v; },
    querySelector: () => null,
    focus() { this.focused += 1; },
    setSelectionRange() {},
  };
}

function loadPwa({ detail = null, detailStatus = 200, workspaces = WORKSPACES } = {}) {
  const els = new Map(["routinePage", "routineInstr", "routineSteerInput", "routineSteerSend", "toast"].map((id) => [id, el(id)]));
  const listeners = {};
  const fetches = [];
  const toasts = [];
  const undoToasts = [];
  const ctx = {
    console, URL, JSON, Intl, Date, Math, encodeURIComponent, Promise,
    CSS: { escape: (s) => String(s).replace(/["\\]/g, "\\$&") },
    window: { SteerCore: core, addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    document: {
      getElementById: (id) => els.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
    },
    WORKSPACE_LIST: workspaces, WORKSPACE_ENRICHMENT: {}, OWNER_LABELS: LABELS,
    ownerName: (o) => LABELS[o] || o,
    pulseTeams: {}, parkedActionItems: [], waitingItems: [],
    triggerHaptic() {},
    toast: (msg) => toasts.push(msg),
    showUndoToast: (msg, fn, ms) => undoToasts.push({ msg, fn, ms }),
    undoServerDump: async () => {},
    makeIdempotencyKey: () => "idem-routine-1",
    getOfflineAuthGeneration: () => 0,
    isDeviceOffline: () => false,
    isFetchNetworkError: () => false,
    loadState: async () => {},
    _syncBodyOverflow() {},
    UNDO_WINDOW_SECONDS: 6, UNDO_WINDOW_MS: 6000,
    fetch: async (url, opts = {}) => {
      fetches.push({ url, opts });
      if (String(url).startsWith("/api/routine/")) {
        return { ok: detailStatus === 200, status: detailStatus, json: async () => detail };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ status: "routed", undo_codes: ["OP1"], undo_token: "tok" }) };
    },
  };
  vm.createContext(ctx);
  for (const f of ["static/js/ui_helpers.js", "static/js/deck.js", "static/js/system.js", "static/js/routines.js"]) {
    vm.runInContext(read(f), ctx, { filename: path.basename(f) });
  }
  vm.runInContext(POST_DUMP_SRC, ctx, { filename: "api.js#postDump" });
  // ui_helpers.js declares the real toast/haptic; keep the recording stubs.
  ctx.toast = (msg) => toasts.push(msg);
  ctx.triggerHaptic = () => {};
  ctx.__routines = ROUTINES;
  vm.runInContext("lastSystemData = { routines: __routines }", ctx);
  return { ctx, els, fetches, toasts, undoToasts, listeners };
}

const flush = () => new Promise((r) => setImmediate(r));

test("rows render grouped by workspace with kind badges, counts and full titles (no metric squares)", () => {
  const { ctx } = loadPwa();
  const data = {
    routines: ROUTINES,
    tiles: ROUTINES.map((r) => ({ id: `routine-${r.id}`, group: "routines", label: r.id, value: "x", level: "ok" })),
  };
  const scopes = { fleet: [], machine: [], levelFleet: "ok", levelMachine: "ok", level: "ok" };
  const html = ctx.renderMachineSegment(data, scopes);
  const sec = html.slice(html.indexOf('data-tile-group="routines"'));
  const routinesSec = sec.slice(0, sec.indexOf("</section>"));
  assert.match(routinesSec, /Routines<\/span><span class="sys-sec-count">4<\/span>/);
  assert.doesNotMatch(routinesSec, /tile-grid|tile-value|class="tile /, "routines are rows, not 2-col metric tiles");
  const opsAt = routinesSec.indexOf('data-routine-group="ops"');
  const productAt = routinesSec.indexOf('data-routine-group="product"');
  assert.ok(opsAt > -1 && productAt > opsAt, "groups follow WORKSPACE_LIST order");
  assert.match(routinesSec, /routine-group-name">Ops<\/span><span class="routine-group-meta">· 2 active<\/span>/);
  assert.match(routinesSec, /routine-group-name">Product<\/span><span class="routine-group-meta">· 1 active · 1 off<\/span>/);
  assert.match(routinesSec, /routine-kind is-cli_skill">CLI → Skill</);
  assert.match(routinesSec, /routine-kind is-skill">Skill</);
  assert.match(routinesSec, /routine-kind is-watch">0-tok CLI</);
  assert.match(routinesSec, /routine-title">Weekly Digest For The Whole Product Team<\/span>/, "the full title is rendered");
  assert.equal((routinesSec.match(/<button class="routine-row /g) || []).length, 4);
  assert.match(routinesSec, /data-routine-owner="ops" data-routine-id="release-notes"/);
  assert.doesNotMatch(routinesSec, /onclick="[^"]*release-notes/, "no dynamic text inside inline handlers");
  const css = read("static/css/components.css");
  const titleRule = css.slice(css.indexOf(".routine-title {"), css.indexOf("}", css.indexOf(".routine-title {")));
  assert.doesNotMatch(titleRule, /ellipsis|nowrap/, "titles wrap instead of truncating");
});

test("row second line: human schedule + countdown on the left, last-run outcome on the right", () => {
  const { ctx } = loadPwa();
  const [nightly, notes, watch, off] = ROUTINES;
  assert.equal(ctx.routineWhenLine(notes, NOW), "3:00 AM PT · in 5h 25m");
  assert.equal(ctx.routineLastLabel(notes, NOW), "✓ done");
  assert.equal(ctx.routineWhenLine(watch, NOW), "Every 30 min · in 18m");
  assert.equal(ctx.routineLastLabel(watch, NOW), "✓ quiet");
  assert.equal(ctx.routineWhenLine(nightly, NOW), "12:00 AM UTC · in 12h");
  assert.equal(ctx.routineLastLabel(nightly, NOW), "ran 12h ago");
  assert.equal(ctx.routineWhenLine(off, NOW), "Off · Disabled");
  assert.equal(ctx.routineWhenLine({ ...notes, status: "expired", expires: "2026-12-01" }, NOW), "Expired · 2026-12-01");
  assert.equal(ctx.routineLastLabel({ ...notes, status: "timeout" }, NOW), "⚠ timeout");
  assert.equal(ctx.routineScheduleHuman("0 17 * * 1-5", "America/Los_Angeles", NOW), "Weekdays 5:00 PM PT");
  assert.equal(ctx.routineScheduleHuman("0 16 * * 5", "America/New_York", NOW), "Fridays 4:00 PM ET");
  assert.equal(ctx.routineScheduleHuman("15 */4 * * *", "UTC", NOW), "Every 4h");
  assert.equal(ctx.routineScheduleHuman("0 0 1 * *", "UTC", NOW), "Custom schedule");
  assert.match(ctx.routineRowHtml(ROUTINES[3], NOW), /class="routine-row is-unknown is-off"/);
});

test("pipeline strip matches each kind", () => {
  const { ctx } = loadPwa();
  const steps = (r) => JSON.parse(JSON.stringify(ctx.routinePipelineSteps(r, NOW).map((s) => `${s.k}:${s.v}`)));
  assert.deepEqual(steps(ROUTINES[1]), ["Schedule:3:00 AM PT", "CLI preflight:collect_merged_prs.py", "SKILL.md:release-notes-draft", "Steer card:Ops"]);
  assert.deepEqual(steps(ROUTINES[0]), ["Schedule:12:00 AM UTC", "SKILL.md:daily-architect-review", "Steer card:Product"]);
  assert.deepEqual(steps(ROUTINES[2]), ["Schedule:Every 30 min", "0-tok CLI:release_watch.sh", "Event:on change"]);
  const html = ctx.routinePipelineHtml(ROUTINES[1], NOW);
  assert.doesNotMatch(html, /style=/, "a vertical rail, never an inline grid of narrow boxes");
  assert.equal((html.match(/class="routine-step"/g) || []).length, 4);
  assert.equal((html.match(/routine-step-v is-code/g) || []).length, 2, "script and skill names read as code");
});

test("SKILL.md reads as page prose: no nested scroll box, real lists, flush nested code", async () => {
  const css = read("static/css/components.css");
  const rules = [...css.matchAll(/(^|\n)([^{}\n]*\.routine-md[^{}\n]*)\{([^}]*)\}/g)];
  assert.ok(rules.length > 3);
  for (const [, , sel, body] of rules) {
    assert.doesNotMatch(body, /max-height|overflow-y|overscroll-behavior/, `${sel.trim()} must not trap the document in a scroll box`);
  }
  assert.doesNotMatch(read("static/js/routines.js"), /ctx-block routine-md|role="region"/);
  const md = "# Doc\n\n## Steps\n\n1. Read the deck:\n   ```bash\n   sqlite3 desk.db\n     -- indented\n   ```\n2. Draft\n   - nested\n\n### Rules\nPlain **text**.";
  const env = loadPwa({ detail: { ...ROUTINES[0], skill_status: "ok", skill_markdown: md, skill_description: "Uses `desk.db`.", skill_truncated: false } });
  env.ctx.openRoutineInspector("product", "nightly-review");
  await flush();
  const instr = env.els.get("routineInstr").innerHTML;
  assert.match(instr, /<div class="body-h is-h1">Doc<\/div><div class="body-h is-h2">Steps<\/div><ol class="body-ol"><li>Read the deck:<\/li><\/ol>/);
  assert.match(instr, /<code>sqlite3 desk\.db\n  -- indented<\/code>/, "the list item's indent is dropped, relative indent kept");
  assert.match(instr, /<ol class="body-ol" start="2"><li>Draft<ul class="body-list is-nested"><li>nested<\/li><\/ul><\/li><\/ol>/, "numbering survives the fence");
  assert.match(instr, /<div class="body-h is-h3">Rules<\/div><p class="body-p">Plain <strong>text<\/strong>\.<\/p>/);
  assert.match(instr, /<p class="routine-desc">Uses <code>desk\.db<\/code>\.<\/p>/);
});

test("XSS: title, script_name, owner and SKILL.md content are escaped", async () => {
  const evil = {
    ...ROUTINES[1], id: "x\"><img src=x onerror=alert(1)>", owner: "ops",
    script_name: "<svg onload=alert(2)>.py", skill: "s\"><b>", template: "<i>t</i>", schedule: "<x>",
  };
  const { ctx } = loadPwa();
  const html = ctx.routineInspectorHtml(evil, { loading: true }, NOW) + ctx.routineRowHtml(evil, NOW);
  assert.doesNotMatch(html, /<img|<svg onload|<b>|<i>t|<x>/);
  assert.match(html, /&lt;svg onload=alert\(2\)&gt;<wbr>\.py/, "escaped, with only our own soft break added");
  assert.match(html, /X&quot;&gt;&lt;img Src=x Onerror=alert\(1\)&gt;/);

  const md = "# Title\n- **bold** `code`\n<script>alert(3)</script>\n<img src=x onerror=alert(4)>\n[click](javascript:alert(5))\n```\n<b>in code</b>\n```";
  const env = loadPwa({ detail: { ...ROUTINES[1], skill_status: "ok", skill_markdown: md, skill_description: "<i>desc</i>", skill_truncated: true } });
  env.ctx.openRoutineInspector("ops", "release-notes");
  await flush();
  const instr = env.els.get("routineInstr").innerHTML;
  assert.match(instr, /Instructions<\/span><span class="routine-instr-path">release-<wbr>notes-<wbr>draft\/<wbr>SKILL\.md/);
  assert.match(instr, /<div class="body-h is-h1">Title<\/div>/, "Markdown headings render through Steer's body renderer");
  assert.match(instr, /<strong>bold<\/strong> <code>code<\/code>/);
  assert.doesNotMatch(instr, /<script|<img|href="javascript|<i>desc|<b>in code/);
  assert.match(instr, /&lt;script&gt;alert\(3\)&lt;\/script&gt;/);
  assert.match(instr, /first 32 KB/);
});

test("inspector fetches the routine by owner/id, shows facts, and degrades cleanly", async () => {
  const env = loadPwa({ detail: { ...ROUTINES[1], skill_status: "unavailable", skill_markdown: null, skill_description: "" } });
  env.ctx.openRoutineInspector("ops", "release-notes");
  const page = env.els.get("routinePage");
  assert.ok(page.classList.contains("open"));
  assert.equal(page.attrs["aria-hidden"], "false");
  assert.match(page.innerHTML, /routine-h1" id="routineInspectorTitle">Release Notes</);
  assert.match(page.innerHTML, /routine-owner-pill">Ops</);
  assert.match(page.innerHTML, /routine-status is-ok is-ok">.*Active/s);
  assert.match(page.innerHTML, /<dt>Schedule<\/dt><dd>3:00 AM PT<span class="routine-fact-sub"><code>0 3 \* \* \*<\/code> · America\/Los_Angeles/);
  assert.match(page.innerHTML, /<dt>Next run<\/dt><dd>in 5h 25m/);
  assert.match(page.innerHTML, /<dt>Last run<\/dt><dd>18h ago · ✓ done/);
  assert.match(page.innerHTML, /aria-busy="true"/, "loading state before the fetch lands");
  await flush();
  assert.deepEqual(env.fetches.map((f) => f.url), ["/api/routine/ops/release-notes"]);
  assert.match(env.els.get("routineInstr").innerHTML, /SKILL\.md isn't readable on this host/);

  const failed = loadPwa({ detailStatus: 500 });
  failed.ctx.openRoutineInspector("ops", "release-notes");
  await flush();
  assert.match(failed.els.get("routineInstr").innerHTML, /Couldn't load the instructions[\s\S]*Retry/);

  const watch = loadPwa();
  watch.ctx.openRoutineInspector("ops", "release-watch");
  await flush();
  assert.equal(watch.fetches.length, 0, "a watch has no SKILL.md to fetch");
  assert.match(watch.els.get("routinePage").innerHTML, /<code>release_watch\.sh<\/code> runs on schedule[\s\S]*0 tokens on quiet runs/);

  const bogus = loadPwa();
  bogus.ctx.openRoutineInspector("ops", "../etc");
  bogus.ctx.openRoutineInspector("ops", "not-listed");
  assert.ok(!bogus.els.get("routinePage").classList.contains("open"));
  assert.equal(bogus.fetches.length, 0);
});

test("Escape and Back close the inspector", () => {
  const env = loadPwa({ detail: {} });
  env.ctx.openRoutineInspector("ops", "release-watch");
  const page = env.els.get("routinePage");
  let prevented = false;
  env.listeners.keydown.forEach((fn) => fn({ key: "Escape", preventDefault() { prevented = true; } }));
  assert.ok(prevented);
  assert.ok(!page.classList.contains("open"));
  assert.equal(page.attrs["aria-hidden"], "true");
  assert.match(read("static/js/routines.js"), /onclick="closeRoutineInspector\(\)"/);
});

test("quick chips prefill only; explicit submit posts to /api/dump with owner + routine prefix", async () => {
  const env = loadPwa({ detail: { ...ROUTINES[1], skill_status: "ok", skill_markdown: "# x", skill_description: "" } });
  env.ctx.openRoutineInspector("ops", "release-notes");
  await flush();
  const html = env.els.get("routinePage").innerHTML;
  for (const chip of ["Run now", "Change time", "Pause", "Edit instructions"]) assert.match(html, new RegExp(`>${chip}</button>`));
  assert.match(html, /placeholder="Steer this routine to Ops…"/);
  assert.match(html, /onclick="prefillRoutineSteer\(this\.dataset\.prefill\)"/);
  const input = env.els.get("routineSteerInput");
  env.ctx.prefillRoutineSteer("Run it once now and tell me what it found.");
  await flush();
  assert.equal(input.value, "Run it once now and tell me what it found.");
  assert.ok(input.focused > 0);
  assert.equal(env.fetches.filter((f) => f.url === "/api/dump").length, 0, "a chip never sends");

  await env.ctx.submitRoutineSteer({ preventDefault() {} });
  const posts = env.fetches.filter((f) => f.url === "/api/dump");
  assert.equal(posts.length, 1);
  assert.equal(posts[0].opts.method, "POST");
  assert.equal(posts[0].opts.headers["X-Idempotency-Key"], "idem-routine-1");
  const body = JSON.parse(posts[0].opts.body);
  assert.equal(body.owner, "ops");
  assert.equal(body.text, "Routine release-notes (release-notes-draft): Run it once now and tell me what it found.");
  assert.equal(body.delay_seconds, 6);
  assert.deepEqual(body.attachments, []);
  assert.equal(env.undoToasts[0].msg, "Sent to Ops ✓");
  assert.equal(input.value, "", "input clears after send");
  assert.ok(env.els.get("routinePage").classList.contains("open"), "operator stays on the inspector");

  await env.ctx.submitRoutineSteer({ preventDefault() {} });
  assert.equal(env.fetches.filter((f) => f.url === "/api/dump").length, 1, "empty input sends nothing");

  const off = loadPwa();
  off.ctx.openRoutineInspector("product", "weekly-digest-for-the-whole-product-team");
  assert.match(off.els.get("routinePage").innerHTML, />Enable<\/button>/);
  assert.doesNotMatch(off.els.get("routinePage").innerHTML, />Pause<\/button>/);

  const watch = loadPwa();
  watch.ctx.openRoutineInspector("ops", "release-watch");
  watch.els.get("routineSteerInput").value = "check every 10 min";
  await watch.ctx.submitRoutineSteer({ preventDefault() {} });
  assert.equal(JSON.parse(watch.fetches.find((f) => f.url === "/api/dump").opts.body).text, "Routine release-watch (watch): check every 10 min");
});

test("inline steer refuses a workspace outside WORKSPACE_LIST", async () => {
  const env = loadPwa({ workspaces: [{ id: "product", label: "Product" }] });
  env.ctx.openRoutineInspector("ops", "release-watch");
  env.els.get("routineSteerInput").value = "pause";
  await env.ctx.submitRoutineSteer({ preventDefault() {} });
  assert.equal(env.fetches.length, 0);
  assert.deepEqual(env.toasts, ["Unknown workspace for this routine"]);
  assert.equal(env.els.get("routineSteerInput").value, "pause", "draft is kept");
});

test("routines.js is allowlisted, loaded after system.js, and the page is in index.html", () => {
  const html = read("static/index.html");
  assert.ok(html.indexOf("/static/js/routines.js") > html.indexOf("/static/js/system.js"));
  assert.match(html, /id="routinePage" role="dialog" aria-modal="true" aria-labelledby="routineInspectorTitle" aria-hidden="true"/);
  assert.match(read("static_assets.py"), /"\/static\/js\/routines\.js": \(Path\("js\/routines\.js"\)/);
  assert.match(read("static/js/state.js"), /closeRoutineInspector\(\{ restoreFocus: false \}\)/);
});
