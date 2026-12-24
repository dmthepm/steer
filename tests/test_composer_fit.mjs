// Composer fit, measured in a real browser: with the phone keyboard open and a long dictation dumped into the
// box at once, + and ↑ stay whole. They must lie inside the composer, inside every ancestor that clips, and
// inside the visual viewport, and nothing may cover them. test_ios_keyboard_dock.mjs pins the keyboard maths
// against stub nodes; it cannot see a flex column pushing ↑ under a sheet's clipped bottom edge.
//
// Every surface that raises the shared .composer is driven here: the Home dump box, Home Steer…, Card Detail
// Steer… / Reply / Follow-up, the contextual composer on a sheet, and the Playbook steer box. The last test
// fails when a new surface calls composerPillHtml() without being added.
//
// Chrome has no on-screen keyboard, so the page gets a visualViewport it can shrink the way iOS does: innerHeight
// keeps the full screen while visualViewport.height drops.
//
// Skips (with the reason) when Chrome, python3 or a WebSocket client is missing.
//   STEER_CHROME=/path/to/chrome           use this browser binary
//   STEER_COMPOSER_FIT_REPORT=<file.json>  write every measurement
//   STEER_COMPOSER_FIT_SHOT_DIR=<dir>      save one image per surface, long text, on the phone screen
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSteer } from "./helpers/steer_server.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// kb: the visual viewport left above the keyboard and its accessory bar. safe: the notch / home indicator insets.
const SCREENS = [
  { name: "phone 390x844", width: 390, height: 844, kb: 415, safe: { top: 59, bottom: 34 }, minText: 90 },
  { name: "phone, page panned", width: 390, height: 844, kb: 415, pan: 120, safe: { top: 59, bottom: 34 }, minText: 90 },
  { name: "small phone 375x667", width: 375, height: 667, kb: 363, safe: { top: 20, bottom: 0 }, minText: 60 },
  { name: "tall keyboard", width: 390, height: 844, kb: 300, safe: { top: 59, bottom: 34 }, minText: 30 },
  { name: "landscape", width: 844, height: 390, kb: 180, pan: 60, safe: { top: 0, bottom: 21 }, minText: 30 },
];

const SENTENCE = "This all sounds good, but we need sign-off first, and then we need to think about where this fits. ";
const TEXTS = {
  "one line": "Looks good.",
  "six lines": SENTENCE.repeat(2).trim(),
  // Under 1000 characters: the Playbook box takes no more.
  "long dictation": Array.from({ length: 4 }, (_, i) => `${i + 1}. ${SENTENCE.repeat(2).trim()}`).join("\n\n"),
};

const SURFACES = ["Home dump", "Home Steer", "Detail Steer", "Detail Reply", "Detail Follow-up", "Context on a sheet", "Playbook steer"];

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

// Runs before any page script: a visualViewport the test can shrink. Everything the page reads or binds goes to it.
function installKeyboard() {
  const vv = new EventTarget();
  const state = { height: null, offsetTop: 0 };
  Object.defineProperties(vv, {
    height: { get: () => state.height ?? window.innerHeight },
    width: { get: () => window.innerWidth },
    offsetTop: { get: () => state.offsetTop },
    offsetLeft: { get: () => 0 },
    pageTop: { get: () => window.scrollY + state.offsetTop },
    pageLeft: { get: () => 0 },
    scale: { get: () => 1 },
  });
  Object.defineProperty(window, "visualViewport", { configurable: true, get: () => vv });
  window.__keyboard = (height, offsetTop = 0) => {
    state.height = height;
    state.offsetTop = offsetTop;
    vv.dispatchEvent(new Event("resize"));
  };
}

// Runs in the page: raise one composer. Returns the selector of its dock.
function openSurface(name) {
  window.loadState = async () => {};
  if (!document.getElementById("fit-still")) {
    const still = document.createElement("style");
    still.id = "fit-still";
    still.textContent = "*, *::before, *::after { transition: none !important; animation: none !important; }";
    document.head.appendChild(still);
  }
  const owner = WORKSPACE_LIST.map((w) => w.id).find((id) => id !== systemOwnerPwa());
  const card = (code, extra) => ({
    id: 9000 + code.length, code, owner, urgency: "normal", options: [], links: [], media_items: [], subject: "Ship tonight?",
    body: "Benchmarks are in. ".repeat(60), created_at: new Date(Date.now() - 60000).toISOString(), ...extra,
  });
  const question = card("FIT1", { kind: "question", options: [{ key: "A", label: "Ship", recommended: true }, { key: "B", label: "Hold" }] });
  const notice = card("FIT22", { kind: "notice" });
  const closed = card("FIT333", { kind: "question", status: "decided", decided_at: new Date().toISOString(), reply_text: "A" });
  allItems = [question, notice];
  activeOwner = "all";
  renderDeck();
  const detail = (item, mode) => {
    openDetail(item.code, item);
    if (!openReplyDock(item.code, mode, { page: document.getElementById("detailPage") })) throw new Error(`${mode} dock refused`);
    return "#detailPage > .reply-dock";
  };
  switch (name) {
    case "Home dump": return "#composerDock";
    case "Home Steer":
      if (!openReplyDock("FIT1", "steer")) throw new Error("Home dock refused");
      return "body > .reply-dock";
    case "Detail Steer": return detail(question, "steer");
    case "Detail Reply": return detail(notice, "reply");
    case "Detail Follow-up": return detail(closed, "followup");
    case "Context on a sheet": {
      openDetail(question.code, question);
      if (!openContextComposer({ kind: "card", id: question.code }, { page: document.getElementById("detailPage") })) throw new Error("context dock refused");
      return "#detailPage > .ctx-dock:not(.reply-dock)";
    }
    case "Playbook steer": {
      const routine = (lastSystemData.routines || []).find((r) => _routineValid(r) && !r.preset);
      if (!routine) throw new Error("the demo has no playbook to steer");
      openRoutineInspector(routine.owner, routine.id);
      return "#routinePage .composer-dock";
    }
    default: throw new Error(`unknown surface ${name}`);
  }
}

// Runs in the page: a photo tile in the box, as a picked screenshot leaves there.
function addPhoto(dockSel) {
  const bar = document.querySelector(`${dockSel} .composer-attach-bar`);
  if (!bar) return false;
  bar.classList.add("has-files");
  bar.innerHTML = '<span class="att-thumb"></span>';
  updateDockKeyboardOffset();
  return true;
}

// Runs in the page: how far each control leaves the boxes it has to stay in, in px (0 = whole).
function measure(dockSel) {
  const dock = document.querySelector(dockSel);
  const box = dock.querySelector(".composer");
  const ta = dock.querySelector("textarea");
  const vv = window.visualViewport;
  const visible = { left: 0, right: vv.width, top: vv.offsetTop, bottom: vv.offsetTop + vv.height };
  const outside = (r, b) => Math.max(0, b.top - r.top, r.bottom - b.bottom, b.left - r.left, r.right - b.right);
  const round = (n) => Math.round(n * 10) / 10;
  const boxRect = box.getBoundingClientRect();
  const out = { boxHeight: round(boxRect.height), boxOff: round(outside(boxRect, visible)), text: round(ta.clientHeight), controls: {} };
  for (const [name, sel] of [["send", ".send-circle"], ["attach", ".attach-circle"], ["textarea", "textarea"], ["top row", ".composer-top"]]) {
    const el = dock.querySelector(sel);
    if (!el || getComputedStyle(el).display === "none") continue;
    const r = el.getBoundingClientRect();
    let cut = 0;
    let by = "";
    const limit = (over, who) => { if (over > cut) { cut = over; by = who; } };
    limit(outside(r, visible), "the keyboard or screen edge");
    limit(outside(r, boxRect), "the composer edge");
    for (let p = el.parentElement; p && p !== document.documentElement; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (s.overflowX !== "visible" || s.overflowY !== "visible") limit(outside(r, p.getBoundingClientRect()), p.id || p.className);
    }
    const inset = 3;
    const points = [[r.left + r.width / 2, r.top + inset], [r.left + r.width / 2, r.bottom - inset], [r.left + r.width / 2, r.top + r.height / 2]];
    const covered = /send|attach/.test(name) && points.some(([x, y]) => { const hit = document.elementFromPoint(x, y); return !hit || !el.contains(hit); });
    out.controls[name] = { cut: round(cut), by, covered, height: round(r.height) };
  }
  const nav = dock.closest(".detail-page")?.querySelector(".nav-back");
  if (nav) out.navTop = round(nav.getBoundingClientRect().top - vv.offsetTop);
  out.textFromEnd = round(ta.scrollHeight - ta.clientHeight - ta.scrollTop);
  return out;
}

test("every composer keeps + and ↑ whole above the keyboard, however much text lands at once", { timeout: 180000 }, async (t) => {
  const chromeBin = findChrome();
  if (!chromeBin) return t.skip("no headless Chrome/Chromium binary found (set STEER_CHROME)");
  if (typeof WebSocket !== "function") return t.skip("this Node has no global WebSocket (needs Node 22+)");
  if (spawnSync("python3", ["--version"]).status !== 0) return t.skip("python3 not found");

  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "steer-composer-fit-"));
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
  // --password-store=basic: without it Chrome waits out a 25s D-Bus keyring timeout on a headless box.
  chrome = spawn(chromeBin, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run",
    "--no-default-browser-check", "--password-store=basic", "--disable-background-networking", "--hide-scrollbars",
    "--disable-gpu", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
  const [, wsUrl] = await waitForLine(chrome, "stderr", /DevTools listening on (ws:\/\/\S+)/, "headless Chrome");
  ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", () => reject(new Error("CDP socket failed")), { once: true });
  });
  let seq = 0;
  const pending = new Map();
  const pageErrors = [];
  ws.addEventListener("message", (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
    } else if (msg.method === "Runtime.exceptionThrown") {
      pageErrors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text);
    }
  });
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });

  const report = [];
  const failures = [];
  // One tab per screen, side by side: focus emulation lets each keep its own focused field.
  await Promise.all(SCREENS.map(async (screen) => {
    const { targetId } = await send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
    const cdp = (method, params) => send(method, params, sessionId);
    const evaluate = async (expression) => {
      const res = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (res.exceptionDetails) throw new Error(`page threw: ${res.exceptionDetails.exception?.description || res.exceptionDetails.text}`);
      return res.result.value;
    };
    const call = (fn, ...args) => evaluate(`(${fn})(${args.map((a) => JSON.stringify(a)).join(",")})`);
    await cdp("Page.enable");
    await cdp("Runtime.enable");
    await cdp("Emulation.setFocusEmulationEnabled", { enabled: true });
    await cdp("Emulation.setDeviceMetricsOverride", { width: screen.width, height: screen.height, deviceScaleFactor: 2, mobile: true });
    await cdp("Emulation.setSafeAreaInsetsOverride", { insets: screen.safe });
    await cdp("Page.addScriptToEvaluateOnNewDocument", { source: `(${installKeyboard})()` });

    for (const surface of SURFACES) {
      await cdp("Page.navigate", { url: `http://127.0.0.1:${port}/?demo_theme=dither` });
      let booted = false;
      for (let i = 0; i < 300 && !booted; i++) {
        booted = await evaluate(`typeof steerOpenConfirmed !== "undefined" && steerOpenConfirmed
          && !document.documentElement.classList.contains("is-booting") && document.querySelectorAll("#deck .card").length > 0
          && !document.getElementById("composer").inert && Boolean(lastSystemData && lastSystemData.routines)`).catch(() => false);
        if (!booted) await sleep(50);
      }
      assert.ok(booted, `${screen.name}: the demo deck booted`);
      const safeTop = await evaluate(`(() => { const d = document.createElement("div"); d.style.cssText = "position:fixed;height:env(safe-area-inset-top)";
        document.body.append(d); const h = d.offsetHeight; d.remove(); return h; })()`);
      assert.equal(safeTop, screen.safe.top, "the notch inset is emulated");

      const dockSel = await call(openSurface, surface);
      const ta = `document.querySelector(${JSON.stringify(`${dockSel} textarea`)})`;
      const check = async (what, { typed = false } = {}) => {
        await sleep(460); // the page re-measures up to 420ms after focus or input
        const m = await call(measure, dockSel);
        const at = `${screen.name} / ${surface} / ${what}`;
        report.push({ at, ...m });
        assert.ok(m.controls.send, `${at}: ↑ exists`);
        if (surface !== "Playbook steer") assert.ok(m.controls.attach, `${at}: + exists`);
        for (const [name, c] of Object.entries(m.controls)) {
          if (c.cut > 0.5) failures.push(`${at}: ${name} is cut ${c.cut}px by ${c.by}`);
          if (c.covered) failures.push(`${at}: something covers ${name}`);
          if (/send|attach/.test(name) && c.height < 33.5) failures.push(`${at}: ${name} is only ${c.height}px tall`);
        }
        if (m.boxOff > 0.5) failures.push(`${at}: the composer leaves the visible screen by ${m.boxOff}px`);
        // With an ordinary keyboard there is room for the sheet's Back too, clear of the notch.
        if (screen.kb >= 360 && m.navTop !== undefined && !/photo|taller|expanded|collapsed/.test(what) && m.navTop < screen.safe.top) {
          failures.push(`${at}: Back sits ${m.navTop}px from the top, under the notch`);
        }
        // What was just said stays readable: the box scrolls to its end and keeps a useful height.
        if (typed && m.textFromEnd > 8) failures.push(`${at}: the end of the text is ${m.textFromEnd}px out of view`);
        if (what === "expanded" && m.text < 28) failures.push(`${at}: expanded shows only ${m.text}px of text`);
        if (what === "long dictation" && m.text < screen.minText) failures.push(`${at}: only ${m.text}px of text shows, want ${screen.minText}px`);
        return m;
      };

      await evaluate(`${ta}.focus({ preventScroll: true })`);
      assert.equal(await evaluate(`document.activeElement === ${ta}`), true, `${surface}: the field has focus`);
      await evaluate(`window.__keyboard(${screen.kb}, ${screen.pan || 0})`);
      assert.equal(await evaluate(`document.documentElement.classList.contains("kb-open")`), true, "the page sees a keyboard");
      for (const [what, text] of Object.entries(TEXTS)) {
        await evaluate(`${ta}.select()`);
        await cdp("Input.insertText", { text }); // one insertion, as dictation and paste arrive
        assert.equal(await evaluate(`${ta}.value.length`), text.length);
        await check(what, { typed: true });
      }
      if (process.env.STEER_COMPOSER_FIT_SHOT_DIR && screen === SCREENS[0]) {
        fs.mkdirSync(process.env.STEER_COMPOSER_FIT_SHOT_DIR, { recursive: true });
        const shot = await cdp("Page.captureScreenshot", { format: "png", clip: { x: 0, y: 0, width: screen.width, height: screen.kb, scale: 1 } });
        fs.writeFileSync(path.join(process.env.STEER_COMPOSER_FIT_SHOT_DIR, `${surface.toLowerCase().replace(/\W+/g, "-")}.png`), Buffer.from(shot.data, "base64"));
      }
      if (await call(addPhoto, dockSel)) await check("long dictation and a photo");
      // The keyboard grows (its suggestion bar appears) under text that is already there.
      await evaluate(`window.__keyboard(${screen.kb - 40}, ${screen.pan || 0})`);
      await check("taller keyboard");
      await evaluate(`document.querySelector(${JSON.stringify(`${dockSel} .expand-btn`)}).click()`);
      await check("expanded");
      await evaluate(`document.querySelector(${JSON.stringify(`${dockSel} .expand-btn`)}).click()`);
      // The collapse tap's haptic click can take the focus (and so the keyboard) away: tap back into the text.
      await evaluate(`${ta}.focus({ preventScroll: true })`);
      await check("collapsed again");
      await evaluate(`${ta}.blur(); window.__keyboard(null)`);
      await check("keyboard closed");
    }
    await send("Target.closeTarget", { targetId });
  }));

  if (process.env.STEER_COMPOSER_FIT_REPORT) fs.writeFileSync(process.env.STEER_COMPOSER_FIT_REPORT, JSON.stringify({ failures, report }, null, 2) + "\n");
  t.diagnostic(`${report.length} composer states measured on ${SCREENS.length} screens`);
  assert.deepEqual(pageErrors, [], "zero JS exceptions");
  assert.deepEqual(failures, [], `${failures.length} composer fit failures`);
});

test("every surface that builds the shared composer is measured above", () => {
  const calls = fs.readdirSync(path.join(ROOT, "static/js")).filter((f) => f.endsWith(".js")).flatMap((f) => {
    const src = fs.readFileSync(path.join(ROOT, "static/js", f), "utf8");
    return [...src.matchAll(/(?<!function )\bcomposerPillHtml\(\{/g)].map(() => f);
  });
  assert.deepEqual(calls.sort(), ["context_composer.js", "reply_dock.js", "routines.js"], "add the new composer to SURFACES");
  const html = fs.readFileSync(path.join(ROOT, "static/index.html"), "utf8");
  assert.equal((html.match(/<textarea\b/g) || []).length, 1, "Home's dump box is the only textarea in the page shell");
});
