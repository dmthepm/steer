// Card head layout, measured in a real browser (D436/D437 Security hold): the tags may never paint across the
// pinned age. test_card_meta_row.mjs pins the markup and the CSS text; neither can see a nowrap owner label
// overflowing a shrunken .card-tags, which is what a 32-character workspace label did at 320px. This drives
// headless Chrome over CDP against the loopback `deck_pwa.py --demo` server and compares the painted bounds
// of every tag with the bounds of the age on narrow cards: 320px and 390px, Dither / Kyoto / Paper, light and
// dark, all four card primitives, with a 32-character business label, a 32-character System label and the
// widest label the config accepts (32 x "W"). While the page is up it also reads two computed styles the same
// hold touched: the pressed ack is ink-inverted in every theme, and Detail's hint pill keeps its own sizing.
//
// Skips (with the reason) when Chrome, python3 or a WebSocket client is missing.
//   STEER_CHROME=/path/to/chrome       use this browser binary
//   STEER_CARD_HEAD_REPORT=<file.json>  write every measurement
//   STEER_CARD_HEAD_SHOT_DIR=<dir>      save card-head-<width>-<labels>-<theme>.png for every dark-scheme deck
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSteer } from "./helpers/steer_server.mjs";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const THEMES = ["dither", "kyoto", "paper"];
const SCHEMES = ["dark", "light"];
const WIDTHS = [320, 390];
// 32 characters is the longest workspace label steer_config accepts.
const LABEL_SETS = [
  { name: "32-char", business: "WORLDWIDE WIRELESS MANUFACTURING", system: "PLATFORM INFRASTRUCTURE OPS TEAM" },
  { name: "max-width", business: "W".repeat(32), system: "W".repeat(32) },
];
for (const set of LABEL_SETS) {
  assert.equal(set.business.length, 32);
  assert.equal(set.system.length, 32);
}

function findChrome() {
  const cands = [process.env.STEER_CHROME, "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"];
  for (const name of ["google-chrome", "chromium", "chromium-browser"]) {
    for (const dir of (process.env.PATH || "").split(path.delimiter)) if (dir) cands.push(path.join(dir, name));
  }
  return cands.find((c) => c && fs.existsSync(c)) || "";
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

/** Resolve once `child`'s `stream` prints something matching `re`; reject on exit or timeout. */
function waitForLine(child, stream, re, what, ms = 60000) {
  return new Promise((resolve, reject) => {
    let buf = "";
    const timer = setTimeout(() => reject(new Error(`${what} did not start in ${ms}ms: ${buf.slice(-400)}`)), ms);
    child[stream].on("data", (d) => {
      buf += d;
      const m = buf.match(re);
      if (m) { clearTimeout(timer); resolve(m); }
    });
    child.on("exit", (code) => { clearTimeout(timer); reject(new Error(`${what} exited (${code}): ${buf.slice(-400)}`)); });
  });
}

// Runs in the page. Replaces the demo deck with all four primitives for a business owner and the System team,
// each with the widest realistic tag set (model + effort, playbook, kind, hint, urgent, revision).
function injectDeck(labels) {
  const now = Date.now();
  const iso = (min) => new Date(now - min * 60000).toISOString();
  const sys = systemOwnerPwa();
  const biz = WORKSPACE_LIST.map((w) => w.id).find((id) => id !== sys);
  if (!sys || !biz) throw new Error("demo config needs a System workspace and a business");
  OWNER_LABELS[sys] = labels.system;
  OWNER_LABELS[biz] = labels.business;
  WORKSPACE_LIST.forEach((w) => { if (w.id === sys) w.label = labels.system; if (w.id === biz) w.label = labels.business; });
  const items = [];
  let id = 9000;
  for (const [tag, owner] of [["B", biz], ["S", sys]]) {
    const wide = { owner, urgency: "normal", options: [], links: [], media_items: [], provider: "claude",
      model: "claude-opus-5-5", effort: "xhigh", revision_count: 3,
      routine_id: "nightly-architect-review", routine_ref: { owner, id: "nightly-architect-review" } };
    items.push(
      { ...wide, id: ++id, code: `${tag}FYI`, kind: "notice", subject: "Release notes drafted",
        body: "Four fixes since yesterday's tag, zero breaking changes.", created_at: iso(12 * 24 * 60) },
      { ...wide, id: ++id, code: `${tag}ACT`, kind: "action", urgency: "urgent", step_count: 2,
        subject: "One admin login for every team", body: "",
        action_meta: { unblocks: "No more stray password prompts.", hint: "~2 min · phone or workstation",
          steps: ["Approve the login prompt", "Confirm the gate is green"] }, created_at: iso(12 * 24 * 60) },
      { ...wide, id: ++id, code: `${tag}DEC`, kind: "question", urgency: "urgent", subject: "Ship tonight?",
        body: "Benchmarks are in.", options: [{ key: "A", label: "Ship", recommended: true }, { key: "B", label: "Hold" }],
        created_at: iso(0) },
      { ...wide, id: ++id, code: `${tag}ALR`, kind: "notice", urgency: "urgent", subject: "Host memory pressure",
        body: "Swap is climbing.", alert_meta: { alert_key: `demo:mem:${tag}`, severity: "urgent", events: 3, users: 0, source: "host" },
        created_at: iso(12 * 24 * 60), updated_at: iso(12 * 24 * 60) },
    );
  }
  // Colours are read while a press is forced, so nothing may still be mid-transition.
  const still = document.createElement("style");
  still.textContent = "*, *::before, *::after { transition: none !important; animation: none !important; }";
  document.head.appendChild(still);
  window.loadState = async () => {};
  allItems = items;
  activeOwner = "all";
  renderFilters();
  renderDeck();
  return document.querySelectorAll("#deck .card").length;
}

// Runs in the page. Per card: the age box, and the painted bounds of everything in the tags group (element
// boxes and text runs, each clipped by the ancestors that clip overflow), as the worst intrusion on the age.
function measureDeck() {
  const round = (n) => Math.round(n * 100) / 100;
  const out = [];
  for (const card of document.querySelectorAll("#deck .card")) {
    const row = card.querySelector(".notice-top, .meta, .alert-meta, .action-meta");
    const tags = row && row.querySelector(".card-tags");
    const age = row && row.querySelector(".age");
    if (!row || !tags || !age) { out.push({ code: card.id, missing: true }); continue; }
    card.scrollIntoView({ block: "center" });
    const a = age.getBoundingClientRect();
    const rowBox = row.getBoundingClientRect();
    const cardBox = card.getBoundingClientRect();
    const cs = getComputedStyle(card);
    const contentRight = cardBox.right - parseFloat(cs.paddingRight) - parseFloat(cs.borderRightWidth);

    const clipped = (rect, from) => {
      const b = { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
      for (let el = from; el && el !== row; el = el.parentElement) {
        const s = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        if (s.overflowX !== "visible") { b.left = Math.max(b.left, r.left); b.right = Math.min(b.right, r.right); }
        if (s.overflowY !== "visible") { b.top = Math.max(b.top, r.top); b.bottom = Math.min(b.bottom, r.bottom); }
      }
      return b;
    };
    const painted = [];
    for (const el of tags.querySelectorAll("*")) {
      const r = el.getBoundingClientRect();
      const what = typeof el.className === "string" && el.className ? `.${el.className}` : el.tagName;
      if (r.width && r.height) painted.push({ what, box: clipped(r, el.parentElement) });
    }
    const walker = document.createTreeWalker(tags, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.nodeValue.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) {
        if (r.width && r.height) painted.push({ what: `"${node.nodeValue.trim().slice(0, 16)}"`, box: clipped(r, node.parentElement) });
      }
    }
    // Overlap = how far the right edge of any painted tag box passes the age's left edge, among the boxes
    // that share the age's rows of pixels. Negative is the clear gap between the nearest tag and the age.
    let overlap = tags.getBoundingClientRect().right - a.left, worst = ".card-tags";
    for (const p of painted) {
      if (p.box.right <= p.box.left || p.box.bottom <= p.box.top) continue;
      if (Math.min(p.box.bottom, a.bottom) - Math.max(p.box.top, a.top) <= 0) continue;
      const past = p.box.right - a.left;
      if (past > overlap) { overlap = past; worst = p.what; }
    }

    const ageText = document.createRange();
    ageText.selectNodeContents(age);
    const y = (a.top + a.bottom) / 2;
    const hit = [a.left + 1, (a.left + a.right) / 2, a.right - 1].map((x) => document.elementFromPoint(x, y) === age);
    const owner = tags.querySelector(".owner-label");
    const os = getComputedStyle(owner);
    const ownerBox = owner.getBoundingClientRect();
    out.push({
      code: card.id.replace("card-", ""),
      age: { text: age.textContent, left: round(a.left), right: round(a.right), top: round(a.top), width: round(a.width) },
      ageTextWidth: round(ageText.getBoundingClientRect().width),
      overlap: round(overlap), worst,
      ageOnFirstLine: Math.abs(a.top - rowBox.top) <= 1,
      agePinnedRight: Math.abs(a.right - rowBox.right) <= 0.5,
      ageInsideCard: a.left >= cardBox.left && a.right <= contentRight + 0.5 && a.right <= window.innerWidth,
      ageHit: hit,
      owner: { left: round(ownerBox.left), right: round(ownerBox.right), width: round(ownerBox.width),
        truncated: owner.scrollWidth > owner.clientWidth, display: os.display, textOverflow: os.textOverflow, overflowX: os.overflowX },
      tagsRight: round(tags.getBoundingClientRect().right),
      overflowX: card.scrollWidth > card.clientWidth + 1 || row.scrollWidth > row.clientWidth + 1
        || document.documentElement.scrollWidth > window.innerWidth + 1,
    });
  }
  return out;
}

// Runs in the page with :active forced on the first ack button. Resolves the tokens through a probe element so
// the comparison is between computed colours, whatever notation the theme's palette uses.
function probeControls() {
  const probe = document.createElement("div");
  probe.style.cssText = "position:fixed;left:-999px;top:0;background:var(--ink);color:var(--bg);border:1px solid var(--approve)";
  probe.innerHTML = '<div class="detail-age-row" style="width:120px"><span class="action-hint-pill">~2 min · phone or workstation, sudo, sentry.io</span></div>';
  document.body.appendChild(probe);
  const ps = getComputedStyle(probe);
  const ack = getComputedStyle(document.querySelector("#deck .btn-ack"));
  const hint = (el) => { const h = getComputedStyle(el); return { maxWidth: h.maxWidth, flexShrink: h.flexShrink, whiteSpace: h.whiteSpace }; };
  const res = {
    ink: ps.backgroundColor, bg: ps.color, approve: ps.borderTopColor,
    ack: { background: ack.backgroundColor, color: ack.color, border: ack.borderTopColor },
    detailHint: hint(probe.querySelector(".action-hint-pill")),
    feedHint: hint(document.querySelector("#deck .card-tags .action-hint-pill")),
  };
  probe.remove();
  return res;
}

test("card heads: no tag paints across the age at 320px and 390px in any theme", async (t) => {
  const chromeBin = findChrome();
  if (!chromeBin) return t.skip("no headless Chrome/Chromium binary found (set STEER_CHROME)");
  if (typeof WebSocket !== "function") return t.skip("this Node has no global WebSocket (needs Node 22+)");
  if (spawnSync("python3", ["--version"]).status !== 0) return t.skip("python3 not found");

  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "steer-card-head-"));
  let server, chrome, ws;
  t.after(async () => {
    if (ws) ws.close();
    for (const child of [chrome, server]) if (child && child.exitCode === null) child.kill("SIGTERM");
    await sleep(300);
    fs.rmSync(profile, { recursive: true, force: true });
  });

  const port = await freePort();
  server = spawnSteer(["deck_pwa.py", "--demo", "--host", "127.0.0.1", "--port", String(port)], ROOT, profile);
  let serverErr = "";
  server.stderr.on("data", (d) => { serverErr = (serverErr + d).slice(-2000); });
  await waitForLine(server, "stdout", /Steer demo ready/, "deck_pwa.py --demo").catch((err) => {
    throw new Error(`${err.message}\n${serverErr}`);
  });
  const base = `http://127.0.0.1:${port}`;

  // --password-store=basic: without it Chrome asks the desktop keyring over D-Bus before its first request and,
  // on a headless box, waits out the 25s D-Bus timeout.
  chrome = spawn(chromeBin, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run",
    "--no-default-browser-check", "--password-store=basic", "--disable-background-networking", "--hide-scrollbars",
    "--disable-gpu", "--window-size=390,844", "about:blank"],
    { stdio: ["ignore", "ignore", "pipe"] });
  const [, wsUrl] = await waitForLine(chrome, "stderr", /DevTools listening on (ws:\/\/\S+)/, "headless Chrome");

  ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", () => reject(new Error("CDP socket failed")), { once: true });
  });
  let seq = 0;
  const pending = new Map();
  const events = [];
  ws.addEventListener("message", (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
    } else if (msg.method) events.push(msg);
  });
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });

  const report = [];
  const controls = [];
  const failures = [];
  const pageErrors = [];
  for (const theme of THEMES) {
    const { targetId } = await send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
    const cdp = (method, params) => send(method, params, sessionId);
    const evaluate = async (expression) => {
      const res = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (res.exceptionDetails) throw new Error(`page threw: ${res.exceptionDetails.exception?.description || res.exceptionDetails.text}`);
      return res.result.value;
    };
    // The measurement forces a synchronous layout, so it only has to wait for the emulated viewport to land.
    const viewportIs = async (width) => {
      for (let i = 0; i < 100; i++) {
        if (await evaluate(`window.innerWidth === ${width}`)) return;
        await sleep(20);
      }
      throw new Error(`viewport never became ${width}px wide`);
    };
    await cdp("Page.enable");
    await cdp("Runtime.enable");
    await cdp("Log.enable");
    await cdp("DOM.enable");
    await cdp("CSS.enable");
    await cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    await cdp("Page.navigate", { url: `${base}/?demo_theme=${theme}` });
    let booted = false;
    for (let i = 0; i < 150 && !booted; i++) {
      // ?demo_theme is applied right after the boot reveal, so wait for the theme as well as the cards.
      booted = await evaluate(`!document.documentElement.classList.contains("is-booting") && document.querySelectorAll("#deck .card").length > 0
        && document.documentElement.getAttribute("data-theme") === ${JSON.stringify(theme)}`).catch(() => false);
      if (!booted) await sleep(100);
    }
    assert.ok(booted, `${theme}: the demo deck booted in its theme`);

    for (const labels of LABEL_SETS) {
      assert.equal(await evaluate(`(${injectDeck})(${JSON.stringify(labels)})`), 8, `${theme}: eight cards rendered`);
      for (const scheme of SCHEMES) for (const width of WIDTHS) {
        await cdp("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: scheme }] });
        await cdp("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 2, mobile: true });
        await viewportIs(width);
        const cards = await evaluate(`(${measureDeck})()`);
        const where = `${theme}/${scheme} ${width}px ${labels.name}`;
        report.push({ theme, scheme, width, labels: labels.name, cards });
        assert.equal(cards.length, 8, where);
        for (const c of cards) {
          const at = `${where} ${c.code}`;
          if (c.missing) { failures.push(`${at}: no tags group or age`); continue; }
          if (c.overlap > 0) failures.push(`${at}: ${c.worst} overlaps the age "${c.age.text}" by ${c.overlap}px`);
          if (!c.ageOnFirstLine) failures.push(`${at}: the age left the first line`);
          if (!c.agePinnedRight) failures.push(`${at}: the age is not pinned to the right edge`);
          if (!c.ageInsideCard) failures.push(`${at}: the age leaves the card`);
          if (c.ageTextWidth > c.age.width + 0.5) failures.push(`${at}: the age text is clipped (${c.ageTextWidth} > ${c.age.width})`);
          if (c.ageHit.includes(false)) failures.push(`${at}: something covers the age (hit test ${c.ageHit})`);
          if (c.overflowX) failures.push(`${at}: horizontal overflow`);
          // The owner is bounded to the tags' space and ends in an ellipsis there (a flex container would only
          // clip its text). 32 x "W" never fits on a phone, so that set must actually be truncated.
          if (c.owner.right > c.tagsRight + 0.5) failures.push(`${at}: the owner label leaves the tags group by ${c.owner.right - c.tagsRight}px`);
          if (labels.name === "max-width" && !c.owner.truncated) failures.push(`${at}: the owner label is not truncated (${c.owner.width}px)`);
          if (c.owner.textOverflow !== "ellipsis" || c.owner.overflowX === "visible" || !/^(block|flow-root)$/.test(c.owner.display)) {
            failures.push(`${at}: the owner label cannot show an ellipsis (${c.owner.display} / ${c.owner.overflowX} / ${c.owner.textOverflow})`);
          }
        }
        if (labels === LABEL_SETS[0] && width === 390) {
          // Pressed ack = ink inversion in every theme, and the feed-only hint sizing leaves Detail's alone.
          const { root } = await cdp("DOM.getDocument", { depth: 0 });
          const { nodeId } = await cdp("DOM.querySelector", { nodeId: root.nodeId, selector: "#deck .btn-ack" });
          await cdp("CSS.forcePseudoState", { nodeId, forcedPseudoClasses: ["active"] });
          const k = await evaluate(`(${probeControls})()`);
          await cdp("CSS.forcePseudoState", { nodeId, forcedPseudoClasses: [] });
          controls.push({ theme, scheme, ...k });
          const on = `${theme}/${scheme}`;
          if (k.ack.background !== k.ink || k.ack.border !== k.ink || k.ack.color !== k.bg) {
            failures.push(`${on}: pressed ack is ${JSON.stringify(k.ack)}, want ink ${k.ink} with label ${k.bg}`);
          }
          if (k.detailHint.maxWidth !== "180px" || k.detailHint.flexShrink !== "0" || k.detailHint.whiteSpace !== "nowrap") {
            failures.push(`${on}: Detail hint sizing changed: ${JSON.stringify(k.detailHint)}`);
          }
          if (k.feedHint.maxWidth !== "100%" || k.feedHint.flexShrink !== "1") failures.push(`${on}: feed hint sizing: ${JSON.stringify(k.feedHint)}`);
        }
        if (process.env.STEER_CARD_HEAD_SHOT_DIR && scheme === "dark") {
          fs.mkdirSync(process.env.STEER_CARD_HEAD_SHOT_DIR, { recursive: true });
          const { cssContentSize } = await cdp("Page.getLayoutMetrics");
          await cdp("Emulation.setDeviceMetricsOverride", { width, height: Math.min(Math.ceil(cssContentSize.height) + 8, 6000), deviceScaleFactor: 2, mobile: true });
          await evaluate("window.scrollTo(0, 0)");
          await sleep(300);
          const shot = await cdp("Page.captureScreenshot", { format: "png" });
          fs.writeFileSync(path.join(process.env.STEER_CARD_HEAD_SHOT_DIR, `card-head-${width}-${labels.name}-${theme}.png`), Buffer.from(shot.data, "base64"));
        }
      }
    }
    for (const e of events.filter((ev) => ev.sessionId === sessionId)) {
      if (e.method === "Runtime.exceptionThrown") pageErrors.push(`${theme}: ${e.params.exceptionDetails.exception?.description || e.params.exceptionDetails.text}`);
      else if (e.method === "Runtime.consoleAPICalled" && e.params.type === "error") pageErrors.push(`${theme}: ${e.params.args.map((x) => x.value ?? x.description).join(" ")}`);
      else if (e.method === "Log.entryAdded" && e.params.entry.level === "error") pageErrors.push(`${theme}: ${e.params.entry.text} ${e.params.entry.url || ""}`);
    }
    await send("Target.closeTarget", { targetId });
  }

  if (process.env.STEER_CARD_HEAD_REPORT) fs.writeFileSync(process.env.STEER_CARD_HEAD_REPORT, JSON.stringify({ controls, report }, null, 2) + "\n");
  for (const width of WIDTHS) {
    const cards = report.filter((r) => r.width === width).flatMap((r) => r.cards).filter((c) => !c.missing);
    const worst = Math.max(...cards.map((c) => c.overlap));
    t.diagnostic(`${width}px: ${cards.length} card heads, worst tag-to-age overlap ${worst}px (negative = clear gap)`);
  }
  assert.equal(report.length, THEMES.length * SCHEMES.length * WIDTHS.length * LABEL_SETS.length);
  assert.equal(controls.length, THEMES.length * SCHEMES.length);
  t.diagnostic(`pressed ack is ink-inverted in ${controls.length} theme/scheme pairs: ${[...new Set(controls.map((k) => `${k.ack.background} on ${k.ack.color}`))].join(" | ")}`);
  assert.deepEqual(pageErrors, [], "zero console errors and zero JS exceptions");
  assert.deepEqual(failures, [], `${failures.length} card head layout failures`);
});
