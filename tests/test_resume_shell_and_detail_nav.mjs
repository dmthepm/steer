// Two things only a real browser can show, both from one evening on a phone (D455, D457). Headless Chrome over
// CDP against the loopback `deck_pwa.py --demo` server, 390px wide.
//
// D455, a page that outlives an install. The phone kept painting the card head from before its fix: Steer was
// only ever resumed, and a resumed page keeps the CSS and JS it loaded. The first test serves the demo from a
// copy of this tree, changes a stylesheet under the open page (an install), then leaves and returns to the
// app the way a phone does. The page must reload itself onto the new shell: once, only when nothing is open
// or focused, and never in a loop when a reload still lands on the old files.
//
// D457, the Card Detail nav. `>_` + DELIVERED needed more than their third of the row and painted over the
// ALERT tag. The second test opens Detail for every kind of card (open, closed, snoozed, with and without a
// model, tags, and the cross-card `>_`) at 320px, 375px and 390px in all three themes, and compares painted
// boxes: Back, the title's tags and the right-hand controls may never overlap, leave the row or be cut.
//
// Skips (with the reason) when Chrome, python3 or a WebSocket client is missing.
//   STEER_CHROME=/path/to/chrome    use this browser binary
//   STEER_NAV_SHOT_DIR=<dir>        save detail-nav-<width>-<case>.png for every Dither dark header
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function findChrome() {
  const cands = [process.env.STEER_CHROME, "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"];
  for (const name of ["google-chrome", "chromium", "chromium-browser"]) {
    for (const dir of (process.env.PATH || "").split(path.delimiter)) if (dir) cands.push(path.join(dir, name));
  }
  return cands.find((c) => c && fs.existsSync(c)) || "";
}

function skipReason() {
  if (!findChrome()) return "no headless Chrome/Chromium binary found (set STEER_CHROME)";
  if (typeof WebSocket !== "function") return "this Node has no global WebSocket (needs Node 22+)";
  if (spawnSync("python3", ["--version"]).status !== 0) return "python3 not found";
  return "";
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

function waitForLine(child, stream, re, what, ms = 30000) {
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

/** The demo server from `root` plus one headless Chrome; `page()` opens a 390px tab with console capture. */
async function launch(t, root) {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "steer-resume-nav-"));
  let server, chrome, ws;
  t.after(async () => {
    if (ws) ws.close();
    for (const child of [chrome, server]) if (child && child.exitCode === null) child.kill("SIGTERM");
    await sleep(300);
    fs.rmSync(profile, { recursive: true, force: true });
  });
  const port = await freePort();
  server = spawn("python3", ["deck_pwa.py", "--demo", "--host", "127.0.0.1", "--port", String(port)],
    { cwd: root, stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" } });
  server.stderr.on("data", () => {});
  await waitForLine(server, "stdout", /Steer demo ready/, "deck_pwa.py --demo");
  // --password-store=basic and the dead D-Bus addresses: otherwise Chrome waits out a 25s D-Bus timeout.
  chrome = spawn(findChrome(), ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run",
    "--no-default-browser-check", "--password-store=basic", "--disable-background-networking", "--hide-scrollbars",
    "--disable-gpu", "--window-size=390,844", "about:blank"],
    { stdio: ["ignore", "ignore", "pipe"], env: { ...process.env,
      DBUS_SESSION_BUS_ADDRESS: "unix:path=/nonexistent/bus", DBUS_SYSTEM_BUS_ADDRESS: "unix:path=/nonexistent/sysbus" } });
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

  async function page(theme = "dither") {
    const { targetId } = await send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
    const cdp = (method, params) => send(method, params, sessionId);
    const evaluate = async (expression) => {
      const res = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (res.exceptionDetails) throw new Error(`page threw: ${res.exceptionDetails.exception?.description || res.exceptionDetails.text}`);
      return res.result.value;
    };
    const booted = async () => {
      for (let i = 0; i < 150; i++) {
        const ok = await evaluate(`!document.documentElement.classList.contains("is-booting") && document.querySelectorAll("#deck .card").length > 0
          && document.documentElement.getAttribute("data-theme") === ${JSON.stringify(theme)}`).catch(() => false);
        if (ok) return true;
        await sleep(100);
      }
      return false;
    };
    for (const domain of ["Page", "Runtime", "Log"]) await cdp(`${domain}.enable`);
    await cdp("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }] });
    await cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    await cdp("Page.navigate", { url: `http://127.0.0.1:${port}/?demo_theme=${theme}` });
    assert.ok(await booted(), `${theme}: the demo deck booted in its theme`);
    const errors = () => events.filter((ev) => ev.sessionId === sessionId).flatMap((e) => {
      if (e.method === "Runtime.exceptionThrown") return [e.params.exceptionDetails.exception?.description || e.params.exceptionDetails.text];
      if (e.method === "Runtime.consoleAPICalled" && e.params.type === "error") return [e.params.args.map((x) => x.value ?? x.description).join(" ")];
      if (e.method === "Log.entryAdded" && e.params.entry.level === "error") return [`${e.params.entry.text} ${e.params.entry.url || ""}`];
      return [];
    });
    return { cdp, evaluate, booted, errors, close: () => send("Target.closeTarget", { targetId }) };
  }
  return { page };
}

// ---- D455 ----

// Runs in the page. A phone leaving Steer and coming back: hidden, then visible, with the real listeners.
function leaveAndReturn() {
  const set = (state) => {
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
    Object.defineProperty(document, "hidden", { configurable: true, get: () => state === "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
  };
  set("hidden");
  set("visible");
}

/** Rewrite a served file the way an install does (new bytes, a later mtime). */
function install(file, extra) {
  const at = fs.statSync(file).mtimeMs / 1000 + 5;
  fs.appendFileSync(file, extra);
  fs.utimesSync(file, at, at);
}

test("a page left open across an install reloads onto the new shell on a quiet return (D455)", async (t) => {
  const why = skipReason();
  if (why) return t.skip(why);

  // The demo serves the tree it runs from, so the install happens in a copy.
  const tree = fs.mkdtempSync(path.join(os.tmpdir(), "steer-shell-tree-"));
  t.after(() => fs.rmSync(tree, { recursive: true, force: true }));
  for (const name of fs.readdirSync(ROOT)) {
    if (/\.(py|json)$/.test(name)) fs.copyFileSync(path.join(ROOT, name), path.join(tree, name));
  }
  for (const dir of ["static", "shared"]) fs.cpSync(path.join(ROOT, dir), path.join(tree, dir), { recursive: true });
  const css = path.join(tree, "static", "css", "components.css");

  const { page } = await launch(t, tree);
  const p = await page();
  const shell = () => p.evaluate(`document.documentElement.getAttribute("data-shell") || ""`);
  const serverShell = () => p.evaluate(`fetch("/api/state").then(r => r.json()).then(s => s.shell_rev || "")`);
  const probe = () => p.evaluate(`getComputedStyle(document.documentElement).getPropertyValue("--d455-probe").trim()`);
  const mark = () => p.evaluate(`window.__samePage = true`);
  const samePage = () => p.evaluate(`window.__samePage === true`).catch(() => false);
  // One return to the app, then long enough for its state answer (and a reload, if one is coming) to land.
  const comeBack = async () => {
    await p.evaluate(`(${leaveAndReturn})()`);
    for (let i = 0; i < 30; i++) {
      await sleep(100);
      if (!(await samePage())) { assert.ok(await p.booted(), "the reloaded page booted"); return "reloaded"; }
    }
    return "kept";
  };

  const first = await shell();
  assert.match(first, /^[0-9a-f]{16}$/, "the served page names its shell");
  assert.equal(await serverShell(), first);
  await mark();
  assert.equal(await comeBack(), "kept", "a return with the same shell leaves the page alone");

  install(css, "\n:root { --d455-probe: 1; }\n");
  const second = await serverShell();
  assert.notEqual(second, first, "the state answer names the installed shell");
  assert.equal(await probe(), "", "the open page still paints the stylesheet it loaded");

  // Not at rest: a card is open, or the keyboard is up. The reload waits for a later return.
  const code = await p.evaluate(`(() => { const c = allItems[0].code; openDetail(c); return c; })()`);
  assert.ok(await p.evaluate(`document.getElementById("detailPage").classList.contains("open")`), `Detail ${code} opened`);
  assert.equal(await comeBack(), "kept", "never reloads under an open card");
  await p.evaluate(`closeDetail()`);
  await sleep(400);
  await p.evaluate(`document.getElementById("dumpInput").focus()`);
  assert.equal(await comeBack(), "kept", "never reloads while a field has the keyboard");
  await p.evaluate(`document.getElementById("dumpInput").blur()`);
  // A touch after the return also holds it: the answer that arrives next belongs to someone using the app.
  await p.evaluate(`(${leaveAndReturn})(); window.dispatchEvent(new Event("pointerdown")); loadState(true)`);
  await sleep(1500);
  assert.ok(await samePage(), "never reloads once the page has been touched since the return");

  assert.equal(await comeBack(), "reloaded", "a quiet return reloads the page that outlived the install");
  assert.equal(await shell(), second, "the reloaded page runs the installed shell");
  assert.equal(await probe(), "1", "the installed stylesheet now paints");

  await mark();
  assert.equal(await comeBack(), "kept", "one reload per install, not one per return");

  // A reload that would land on the same old files (a cache in front) is tried once per shell, never looped.
  install(css, "\n:root { --d455-probe: 2; }\n");
  const third = await serverShell();
  assert.notEqual(third, second);
  await p.evaluate(`sessionStorage.setItem("steer_shell_tried", ${JSON.stringify(third)})`);
  assert.equal(await comeBack(), "kept", "a shell already tried in this session is not tried again");
  await p.evaluate(`sessionStorage.removeItem("steer_shell_tried")`);
  assert.equal(await comeBack(), "reloaded");
  assert.equal(await probe(), "2");
  assert.equal(await shell(), third);

  assert.deepEqual(p.errors(), [], "zero console errors and zero JS exceptions");
});

// ---- D457 ----

const MODEL = { provider: "claude", model: "claude-opus-5-5", effort: "high" };
const NAV_CASES = [
  // The photographed state: a closed, acknowledged business Watch alert.
  { name: "closed-biz-alert", owner: "biz", alert: "watch", item: { kind: "notice", status: "delivered", decision: "ack" } },
  { name: "open-biz-alert", owner: "biz", alert: "watch", item: { kind: "notice" } },
  { name: "open-biz-alert-urgent-model", owner: "biz", alert: "urgent", item: { kind: "notice", urgency: "urgent", ...MODEL } },
  { name: "open-biz-decision-model-urgent-rev", owner: "biz", item: { kind: "question", urgency: "urgent", revision_count: 3, ...MODEL, options: [{ key: "A", label: "Ship" }, { key: "B", label: "Hold" }] } },
  { name: "closed-biz-decision-model", owner: "biz", item: { kind: "question", status: "answered", ...MODEL, options: [{ key: "A", label: "Ship" }] } },
  { name: "snoozed-biz-decision-model", owner: "biz", snoozed: true, item: { kind: "question", status: "snoozed", ...MODEL, options: [{ key: "A", label: "Ship" }] } },
  { name: "open-biz-action-model-rev", owner: "biz", item: { kind: "action", revision_count: 2, ...MODEL, action_meta: { unblocks: "One login.", steps: ["Approve"] } } },
  { name: "closed-sys-alert", owner: "sys", alert: "watch", item: { kind: "notice", status: "delivered", decision: "ack" } },
  { name: "open-sys-fyi-model", owner: "sys", item: { kind: "notice", ...MODEL } },
  { name: "closed-biz-superseded", owner: "biz", item: { kind: "question", status: "superseded", options: [{ key: "A", label: "Ship" }] } },
];
// 32 characters is the longest workspace label steer_config accepts.
const NAV_LABELS = [
  { name: "short", business: "Shop", system: "System" },
  { name: "32-char", business: "WORLDWIDE WIRELESS MANUFACTURING", system: "PLATFORM INFRASTRUCTURE OPS TEAM" },
];
const NAV_WIDTHS = [320, 375, 390];

// Runs in the page. Renames the two demo teams and stills every transition.
function navSetup(labels) {
  const sys = systemOwnerPwa();
  const biz = WORKSPACE_LIST.map((w) => w.id).find((id) => id !== sys);
  if (!sys || !biz) throw new Error("demo config needs a System workspace and a business");
  OWNER_LABELS[sys] = labels.system;
  OWNER_LABELS[biz] = labels.business;
  WORKSPACE_LIST.forEach((w) => { if (w.id === sys) w.label = labels.system; if (w.id === biz) w.label = labels.business; });
  if (!document.getElementById("navStill")) {
    const still = document.createElement("style");
    still.id = "navStill";
    still.textContent = "*, *::before, *::after { transition: none !important; animation: none !important; }";
    document.head.appendChild(still);
  }
  window.loadState = async () => {};
  return { sys, biz };
}

// Runs in the page. Opens Detail for one card and reports what its nav paints where.
function navMeasure(c, ids) {
  const iso = new Date(Date.now() - 31 * 60000).toISOString();
  const item = { id: 9100, code: "D457", owner: c.owner === "sys" ? ids.sys : ids.biz, urgency: "normal", status: "open", options: [],
    links: [], media_items: [], subject: "SHOP-WEB-6 still active after 15m", body: "Body.", created_at: iso, updated_at: iso, ...c.item };
  if (c.alert) item.alert_meta = { alert_key: "sentry:SHOP-WEB-6", severity: c.alert, events: 1, users: 0, source: "sentry", short_id: "SHOP-WEB-6" };
  snoozedItems = c.snoozed ? [item] : [];
  allItems = !c.snoozed && item.status === "open" ? [item] : [];
  openDetail(item.code, item);
  const nav = document.querySelector("#detailPage .detail-nav");
  const box = (el) => { const b = el.getBoundingClientRect(); return { left: b.left, right: b.right, width: b.width }; };
  const cs = getComputedStyle(nav);
  const navBox = box(nav);
  const inner = { left: navBox.left + parseFloat(cs.paddingLeft), right: navBox.right - parseFloat(cs.paddingRight) };
  const backEl = nav.querySelector(".nav-back");
  const back = box(backEl);
  const chevron = box(backEl.querySelector("svg"));
  const title = nav.querySelector(".nav-title");
  const titleBox = box(title);
  const shown = (el) => el.getBoundingClientRect().width > 0 && getComputedStyle(el).display !== "none";
  const tags = [...title.children].filter(shown).map((el) => ({ what: String(el.className).split(" ")[0], ...box(el) }));
  const controls = [...nav.querySelector(".nav-right").children].filter(shown).map((el) => ({ what: String(el.className).split(" ")[0], ...box(el) }));
  const problems = [];
  const px = (n) => `${Math.round(n * 10) / 10}px`;
  const titleRight = Math.min(titleBox.right, Math.max(...tags.map((k) => k.right)));
  if (chevron.left < back.left - 0.5 || chevron.right > back.right + 0.5) problems.push("the Back chevron is cut");
  if (back.width < 29.5) problems.push(`Back is ${px(back.width)} wide`);
  if (titleBox.left < back.right - 0.5) problems.push(`the title starts ${px(back.right - titleBox.left)} inside Back`);
  for (const k of controls) {
    if (k.left < titleRight - 0.5) problems.push(`${k.what} paints ${px(titleRight - k.left)} over the title`);
    if (k.right > inner.right + 0.5 || k.left < inner.left - 0.5) problems.push(`${k.what} leaves the row`);
  }
  for (let i = 1; i < controls.length; i++) if (controls[i].left < controls[i - 1].right - 0.5) problems.push("the right-hand controls overlap");
  for (const k of tags) {
    if (k.what !== "nav-owner" && k.what !== "prov-mark-wrap" && k.right > titleBox.right + 0.5) problems.push(`${k.what} is cut by ${px(k.right - titleBox.right)}`);
  }
  const owner = title.querySelector(".nav-owner");
  const ownerBox = box(owner);
  if (ownerBox.width < 20) problems.push(`the owner is ${px(ownerBox.width)} wide`);
  // The model's name and effort leave whole: each is either fully inside the mark's box or fully outside it.
  const mark = title.querySelector(".prov-mark-wrap");
  if (mark) {
    const m = mark.getBoundingClientRect();
    for (const part of mark.children) {
      const b = part.getBoundingClientRect();
      if (!b.width) continue;
      const inside = b.left >= m.left - 0.5 && b.right <= m.right + 0.5 && b.top >= m.top - 0.5 && b.bottom <= m.bottom + 0.5;
      const outside = b.top >= m.bottom - 0.5 || b.left >= m.right - 0.5;
      if (!inside && !outside) problems.push(`the model's ${String(part.className.baseVal ?? part.className)} is half cut`);
    }
  }
  if (nav.scrollWidth > nav.clientWidth + 1 || document.documentElement.scrollWidth > window.innerWidth + 1) problems.push("horizontal overflow");
  return { problems, ownerCut: owner.scrollWidth > owner.clientWidth, ownerWidth: ownerBox.width };
}

test("Card Detail nav: Back, the title and the right-hand controls never overlap or leave the row (D457)", async (t) => {
  const why = skipReason();
  if (why) return t.skip(why);
  const { page } = await launch(t, ROOT);
  const failures = [];
  const pageErrors = [];
  let states = 0;
  for (const theme of ["dither", "kyoto", "paper"]) {
    const p = await page(theme);
    for (const labels of NAV_LABELS) {
      const ids = await p.evaluate(`(${navSetup})(${JSON.stringify(labels)})`);
      for (const width of NAV_WIDTHS) {
        await p.cdp("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 2, mobile: true });
        for (let i = 0; i < 100 && !(await p.evaluate(`window.innerWidth === ${width}`)); i++) await sleep(20);
        for (const c of NAV_CASES) {
          const res = await p.evaluate(`(${navMeasure})(${JSON.stringify(c)}, ${JSON.stringify(ids)})`);
          states++;
          const at = `${theme} ${width}px ${labels.name} ${c.name}`;
          for (const problem of res.problems) failures.push(`${at}: ${problem}`);
          // A short owner label is never the thing that gives way on a phone-sized row.
          if (labels.name === "short" && res.ownerCut) failures.push(`${at}: the owner label is cut to ${Math.round(res.ownerWidth)}px`);
          if (process.env.STEER_NAV_SHOT_DIR && theme === "dither" && labels.name === "short") {
            fs.mkdirSync(process.env.STEER_NAV_SHOT_DIR, { recursive: true });
            const shot = await p.cdp("Page.captureScreenshot", { format: "png", clip: { x: 0, y: 0, width, height: 72, scale: 1 } });
            fs.writeFileSync(path.join(process.env.STEER_NAV_SHOT_DIR, `detail-nav-${width}-${c.name}.png`), Buffer.from(shot.data, "base64"));
          }
        }
      }
    }
    pageErrors.push(...p.errors().map((e) => `${theme}: ${e}`));
    await p.close();
  }
  assert.equal(states, 3 * NAV_LABELS.length * NAV_WIDTHS.length * NAV_CASES.length);
  t.diagnostic(`${states} Detail navs measured`);
  assert.deepEqual(pageErrors, [], "zero console errors and zero JS exceptions");
  assert.deepEqual(failures, [], `${failures.length} Detail nav layout failures`);
});
