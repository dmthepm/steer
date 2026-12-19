// Mobile behavior in headless Chrome over CDP against the loopback `deck_pwa.py --demo` server, 390px wide.
//
// A page that outlives an install. The phone kept painting the card head from before its fix: Steer was
// only ever resumed, and a resumed page keeps the CSS and JS it loaded. The first test serves the demo from a
// copy of this tree, changes a stylesheet under the open page (an install), then leaves and returns to the
// app the way a phone does. The page must reload itself onto the new shell: once, and only from the plain
// deck at rest. It holds under every open surface (Fleet and You with a History search included) and
// while any dock keeps an unsent draft, blurred or closed: a link chip, a chosen team, a file on a card's
// reply, or a file picked a moment ago whose read has not ended (it is in no draft yet). A cache that keeps
// serving the old page gets one reload for that page, whatever the server names next.
//
// The Card Detail nav. `>_` + DELIVERED needed more than their third of the row and painted over the
// ALERT tag. The second test opens Detail for every kind of card (open, closed, snoozed, with and without a
// model, tags, and the cross-card `>_`) at 320px, 375px and 390px in all three themes, and compares painted
// boxes: Back, the title's tags and the right-hand controls may never overlap, leave the row or be cut.
// An alert carries one tag (its severity; the name read aloud adds "alert") and a
// closed card's status is said once, by the page's first block, not again in the nav.
//
// The Working row's reply head. "· Orchestrator" sat 2.8px below "Opus 5.5": the model mark's flex box
// took its baseline from its icon. The third test puts a zero-height probe on each part's baseline.
//
// Skips (with the reason) when Chrome, python3 or a WebSocket client is missing.
//   STEER_CHROME=/path/to/chrome    use this browser binary
//   STEER_NAV_SHOT_DIR=<dir>        save detail-nav-<width>-<case>.png for every Dither dark header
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

/** The demo server from `root` plus one headless Chrome; `page()` opens a 390px tab with console capture. */
async function launch(t, root, { standalone = false, scheme = "dark", motion = "no-preference" } = {}) {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "steer-resume-nav-"));
  let server, chrome, ws;
  t.after(async () => {
    if (ws) ws.close();
    for (const child of [chrome, server]) if (child && child.exitCode === null) child.kill("SIGTERM");
    await sleep(300);
    fs.rmSync(profile, { recursive: true, force: true });
  });
  const port = await freePort();
  server = spawnSteer(["deck_pwa.py", "--demo", "--host", "127.0.0.1", "--port", String(port)], root, profile);
  let serverErr = "";
  server.stderr.on("data", (d) => { serverErr = (serverErr + d).slice(-2000); });
  await waitForLine(server, "stdout", /Steer demo ready/, "deck_pwa.py --demo").catch((err) => {
    throw new Error(`${err.message}\n${serverErr}`);
  });
  // Start the app window on an inert asset so emulation is in place before the very first deck load.
  const origin = `http://127.0.0.1:${port}`;
  const start = `${origin}/icon.svg`;
  // --password-store=basic and the dead D-Bus addresses: otherwise Chrome waits out a 25s D-Bus timeout.
  chrome = spawn(findChrome(), ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run",
    "--no-default-browser-check", "--password-store=basic", "--disable-background-networking", "--hide-scrollbars",
    "--disable-gpu", "--window-size=390,844", standalone ? `--app=${start}` : "about:blank"],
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
  const subs = [];
  ws.addEventListener("message", (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
    } else if (msg.method) {
      events.push(msg);
      for (const sub of subs) if (sub.sessionId === msg.sessionId && sub.method === msg.method) sub.fn(msg.params);
    }
  });
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });

  async function page(theme = "dither") {
    let targetId;
    if (standalone) {
      for (let i = 0; i < 100 && !targetId; i++) {
        targetId = (await send("Target.getTargets")).targetInfos.find(t => t.type === "page" && t.url === start)?.targetId;
        if (!targetId) await sleep(50);
      }
      assert.ok(targetId, "Chrome opened the standalone app window");
      await send("Target.activateTarget", { targetId });
    } else {
      targetId = (await send("Target.createTarget", { url: "about:blank" })).targetId;
    }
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
    await cdp("Emulation.setEmulatedMedia", { features: [
      { name: "prefers-color-scheme", value: scheme }, { name: "prefers-reduced-motion", value: motion },
    ] });
    await cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    if (standalone) await cdp("Emulation.setSafeAreaInsetsOverride", { insets: { top: 59, bottom: 34 } });
    await cdp("Page.navigate", { url: standalone ? `${origin}/` : `${origin}/?demo_theme=${theme}` });
    assert.ok(await booted(), `${theme}: the demo deck booted in its theme`);
    const errors = () => events.filter((ev) => ev.sessionId === sessionId).flatMap((e) => {
      if (e.method === "Runtime.exceptionThrown") return [e.params.exceptionDetails.exception?.description || e.params.exceptionDetails.text];
      if (e.method === "Runtime.consoleAPICalled" && e.params.type === "error") return [e.params.args.map((x) => x.value ?? x.description).join(" ")];
      if (e.method === "Log.entryAdded" && e.params.entry.level === "error") return [`${e.params.entry.text} ${e.params.entry.url || ""}`];
      return [];
    });
    const on = (method, fn) => subs.push({ sessionId, method, fn });
    const waitFor = async (condition) => {
      for (let i = 0; i < 150; i++) {
        if (await evaluate(condition)) return;
        await sleep(30);
      }
      assert.fail(`${scheme} timed out waiting for ${condition}`);
    };
    return { cdp, evaluate, waitFor, booted, errors, on, close: () => send("Target.closeTarget", { targetId }) };
  }
  return { page };
}

// ---- Shell refresh ----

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
function install(file, bytes) {
  const at = fs.statSync(file).mtimeMs / 1000 + 5;
  fs.writeFileSync(file, bytes);
  fs.utimesSync(file, at, at);
}

// Runs in the page. A paste of one URL into a field, the way the clipboard delivers it.
function pasteInto(el, url) {
  const cd = new DataTransfer();
  cd.setData("text/plain", url);
  el.dispatchEvent(new ClipboardEvent("paste", { clipboardData: cd, bubbles: true, cancelable: true }));
}

// Runs in the page. A Home draft left for later: a pasted link, a team that is not the default, a line of
// text, then the keyboard goes away. Only the text is ever written to storage.
function draftLinkAndTeam(url, text) {
  const inp = document.getElementById("dumpInput");
  inp.focus();
  pasteInto(inp, url);
  const home = window.SteerCore.defaultComposerOwner(WORKSPACE_LIST) || "";
  const tag = [...document.querySelectorAll("#dumpQuickTags .qtag")].find((b) => b.dataset.owner !== home);
  tag.click();
  inp.value = text;
  inp.dispatchEvent(new Event("input", { bubbles: true }));
  inp.blur();
  return { owner: tag.dataset.owner, home, chips: document.querySelectorAll("#composerAttachBar .att-link").length,
    blurred: document.activeElement !== inp };
}

// Runs in the page. Records what Send really posts to /api/dump.
function recordDumps() {
  window.__dumps = [];
  const real = window.fetch;
  window.fetch = function (url, init) {
    if (String(url) === "/api/dump") window.__dumps.push(JSON.parse(init.body));
    return real.apply(this, arguments);
  };
}

// Runs in the page. A link pasted into a card's reply, then the dock is closed: the reply keeps it in memory.
function replyLinkThenClose(url) {
  const item = allItems[0];
  openReplyDock(item.code, replyModeFor(item), { focus: true });
  pasteInto(document.getElementById("steer-in-" + item.code), url);
  closeReplyDock();
  if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
  window.scrollTo(0, 0); // raising the dock brought its card into view
  return { code: item.code, mode: replyModeFor(item), docks: document.querySelectorAll(".composer-dock.ctx-dock").length };
}

// Runs in the page. A slow disk: every FileReader read waits until __finishReads() lets it run.
function holdFileReads() {
  const real = FileReader.prototype.readAsDataURL;
  window.__heldReads = [];
  FileReader.prototype.readAsDataURL = function (blob) { window.__heldReads.push(() => real.call(this, blob)); };
  window.__finishReads = () => {
    FileReader.prototype.readAsDataURL = real;
    for (const go of window.__heldReads.splice(0)) go();
  };
}

// What the guard must call each surface while it is up: [name, open, close, the guard's word for it].
const SURFACES = [
  ["Fleet", `await openSystemPage(true, "", "machine")`, `closeSystemPage()`, "page"],
  ["You", `openYouPage("later")`, `closeYouPage()`, "page"],
  ["Card Detail", `openDetail(allItems[0].code)`, `closeDetail()`, "page"],
  ["Settings", `openSettingsSheet()`, `closeSettingsSheet()`, "sheet"],
  ["Empty-deck mix", `openMixSheet()`, `closeMixSheet()`, "sheet"],
  ["Snooze", `openSnooze(allItems[0].code)`, `closeSnooze()`, "snooze"],
  ["a card's reply dock", `openReplyDock(allItems[0].code, replyModeFor(allItems[0]), { focus: false })`, `closeReplyDock({ restoreFocus: false }); window.scrollTo(0, 0)`, "dock"],
  ["Home's dock, expanded", `toggleComposerExpand(true)`, `toggleComposerExpand(false); document.getElementById("dumpInput").blur()`, "dock"],
  ["a deck filtered to one team", `activeOwner = allItems[0].owner`, `activeOwner = "all"`, "filter"],
  ["a deck scrolled down", `document.body.style.minHeight = "3000px"; window.scrollTo(0, 400)`, `window.scrollTo(0, 0); document.body.style.minHeight = ""`, "scrolled"],
];

test("a page left open across an install reloads onto the new shell on a quiet return", async (t) => {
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
  const cssBytes = fs.readFileSync(css, "utf8");
  const withProbe = (n) => `${cssBytes}\n:root { --shell-probe: ${n}; }\n`;

  const { page } = await launch(t, tree);
  const p = await page();
  const shell = () => p.evaluate(`document.documentElement.getAttribute("data-shell") || ""`);
  const serverShell = () => p.evaluate(`fetch("/api/state").then(r => r.json()).then(s => s.shell_rev || "")`);
  const probe = () => p.evaluate(`getComputedStyle(document.documentElement).getPropertyValue("--shell-probe").trim()`);
  const busy = () => p.evaluate(`steerBusyReason()`);
  const mark = () => p.evaluate(`window.__samePage = true`);
  const samePage = () => p.evaluate(`window.__samePage === true`).catch(() => false);
  const atRest = async (what) => {
    let last = "";
    for (let i = 0; i < 240; i++) {
      last = await busy();
      if (!last) return;
      await sleep(50);
    }
    assert.fail(`${what}: the page never came back to rest (${last})`);
  };
  // One return to the app. "kept" once its state answer has been read and the page is still this one.
  const comeBack = async () => {
    await p.evaluate(`(${leaveAndReturn})()`);
    let decidedAt = 0;
    for (let i = 0; i < 120; i++) {
      await sleep(50);
      if (!(await samePage())) { assert.ok(await p.booted(), "the reloaded page booted"); return "reloaded"; }
      if (!decidedAt && await p.evaluate(`shellReturnQuiet === false`).catch(() => false)) decidedAt = Date.now();
      if (decidedAt && Date.now() - decidedAt > 600) return "kept";
    }
    assert.fail("the return's state answer never arrived");
  };
  // A cache in front of Steer that keeps answering with a page it stored: every reload lands on that shell.
  let stalePage = "";
  p.on("Fetch.requestPaused", ({ requestId }) => {
    const answer = stalePage
      ? p.cdp("Fetch.fulfillRequest", { requestId, responseCode: 200, body: Buffer.from(stalePage).toString("base64"),
        responseHeaders: [{ name: "Content-Type", value: "text/html; charset=utf-8" }] })
      : p.cdp("Fetch.continueRequest", { requestId });
    answer.catch(() => {});
  });
  // (Steer's own service worker is network-first for the page; it steps aside so the cache is the only one.)
  await p.cdp("Network.enable");
  await p.cdp("Network.setBypassServiceWorker", { bypass: true });
  await p.cdp("Fetch.enable", { patterns: [{ urlPattern: "*", resourceType: "Document" }] });

  const first = await shell();
  assert.match(first, /^[0-9a-f]{16}$/, "the served page names its shell");
  assert.equal(await serverShell(), first);
  assert.equal(await busy(), "", "a booted demo deck is at rest");
  await mark();
  assert.equal(await comeBack(), "kept", "a return with the same shell leaves the page alone");

  install(css, withProbe(1));
  const second = await serverShell();
  assert.notEqual(second, first, "the state answer names the installed shell");
  assert.equal(await probe(), "", "the open page still paints the stylesheet it loaded");

  // ---- Holds. None of them may reload, and none may use up the one attempt this page has. ----

  // Every surface over the plain deck is busy by name, and the deck is at rest again once it closes.
  for (const [name, open, close, word] of SURFACES) {
    await p.evaluate(`(async () => { ${open}; })()`);
    assert.equal(await busy(), word, `${name} is not the plain deck at rest`);
    await p.evaluate(`(() => { ${close}; })()`);
    await atRest(name);
  }

  // A card is open, or the keyboard is up.
  const code = await p.evaluate(`(() => { const c = allItems[0].code; openDetail(c); return c; })()`);
  assert.ok(await p.evaluate(`document.getElementById("detailPage").classList.contains("open")`), `Detail ${code} opened`);
  assert.equal(await comeBack(), "kept", "never reloads under an open card");
  await p.evaluate(`closeDetail()`);
  await atRest("Card Detail closed");
  await p.evaluate(`document.getElementById("dumpInput").focus()`);
  assert.equal(await comeBack(), "kept", "never reloads while a field has the keyboard");
  await p.evaluate(`document.getElementById("dumpInput").blur()`);

  // You is open on History with a search typed, the keyboard gone and the list scrolled.
  await p.evaluate(`openYouPage("history")`);
  await p.evaluate(`(() => { toggleHistorySearch(); const i = document.getElementById("histSearchInput");
    i.value = "ship"; i.dispatchEvent(new Event("input", { bubbles: true })); })()`);
  await sleep(700);
  const reading = await p.evaluate(`(() => { const i = document.getElementById("histSearchInput"); i.blur();
    const sc = document.getElementById("activityScroll"); sc.querySelector(".detail-inner").style.minHeight = "2400px"; sc.scrollTop = 300;
    return { blurred: document.activeElement !== i, top: sc.scrollTop }; })()`);
  assert.deepEqual(reading, { blurred: true, top: 300 }, "History is being read: search typed, field blurred, list scrolled");
  assert.equal(await comeBack(), "kept", "never reloads under You (a History search and its place would be lost)");
  assert.deepEqual(await p.evaluate(`({ q: document.getElementById("histSearchInput").value, top: document.getElementById("activityScroll").scrollTop,
    open: document.getElementById("youPage").classList.contains("open") })`), { q: "ship", top: 300, open: true });
  await p.evaluate(`(() => { clearHistorySearch(false); document.querySelector("#activityScroll .detail-inner").style.minHeight = ""; closeYouPage(); })()`);
  await atRest("You closed");

  // A blurred Home draft: a link chip and a chosen team live only in memory. The return must leave them, and
  // Send must post exactly what was drafted, to the team that was chosen.
  const link = "https://example.com/pricing/2027";
  const note = "Look at this before Friday";
  const draft = await p.evaluate(`${pasteInto}; (${draftLinkAndTeam})(${JSON.stringify(link)}, ${JSON.stringify(note)})`);
  assert.ok(draft.owner && draft.owner !== draft.home, "a team other than the default is chosen");
  assert.deepEqual({ chips: draft.chips, blurred: draft.blurred }, { chips: 1, blurred: true });
  assert.equal(await busy(), "draft");
  assert.equal(await comeBack(), "kept", "never reloads over a blurred draft that holds a link and a chosen team");
  await p.evaluate(`(${recordDumps})()`);
  await p.evaluate(`document.getElementById("dumpBtn").click()`);
  for (let i = 0; i < 100 && !(await p.evaluate(`window.__dumps.length`)); i++) await sleep(50);
  const sent = await p.evaluate(`window.__dumps`);
  assert.equal(sent.length, 1, "Send posted one dump");
  assert.equal(sent[0].owner, draft.owner, "the dump goes to the team that was chosen, not the default");
  assert.deepEqual(sent[0].links, [link], "the pasted link rides along");
  assert.ok(sent[0].text.endsWith(note), `the text is intact: ${sent[0].text}`);
  await atRest("the dump sent and its Undo bar gone");

  // A closed reply dock still holds its card's files and links.
  const reply = await p.evaluate(`${pasteInto}; (${replyLinkThenClose})(${JSON.stringify(link)})`);
  assert.equal(reply.docks, 0, "the reply dock is closed");
  assert.equal(await busy(), "draft");
  assert.equal(await comeBack(), "kept", "never reloads while a closed reply dock holds a link");
  await p.evaluate(`openReplyDock(${JSON.stringify(reply.code)}, ${JSON.stringify(reply.mode)}, { focus: false })`);
  assert.equal(await p.evaluate(`document.querySelectorAll("#steer-att-${reply.code} .att-link").length`), 1, "the reply still has its link");
  await p.evaluate(`(() => { document.querySelector("#steer-att-${reply.code} .att-rm").click(); closeReplyDock({ restoreFocus: false }); window.scrollTo(0, 0); })()`);
  await atRest("the reply's link removed");

  // A file picked on Home (the real picker's change event) whose read is slow. Nothing is in the draft yet and
  // no field has the keyboard: only the queued read says a reload would cost something.
  const notesText = "Pricing notes for Friday\n- keep the annual plan\n";
  const notes = path.join(tree, "notes.txt");
  fs.writeFileSync(notes, notesText);
  await p.evaluate(`(${holdFileReads})()`);
  const picker = await p.cdp("Runtime.evaluate", { expression: `document.getElementById("dumpFileInput")` });
  await p.cdp("DOM.setFileInputFiles", { files: [notes], objectId: picker.result.objectId });
  for (let i = 0; i < 100 && !(await p.evaluate(`window.__heldReads.length`)); i++) await sleep(20);
  assert.deepEqual(await p.evaluate(`({ reads: window.__heldReads.length, files: dumpAttachments.length, typing: document.activeElement?.matches?.(STEER_TYPING_FIELDS) || false })`),
    { reads: 1, files: 0, typing: false }, "the picked file is being read and is not in the draft yet");
  assert.equal(await comeBack(), "kept", "never reloads while a picked file is still being read");
  assert.equal(await busy(), "reading", "the pending read is what held the page, by name");
  await p.evaluate(`window.__finishReads()`);
  for (let i = 0; i < 100 && !(await p.evaluate(`dumpAttachments.length`)); i++) await sleep(20);
  assert.deepEqual(await p.evaluate(`dumpAttachments.map(a => ({ name: a.name, text: atob(a.data_b64) }))`), [{ name: "notes.txt", text: notesText }],
    "the picked file joined the draft whole once its read ended");
  assert.equal(await p.evaluate(`document.querySelector("#composerAttachBar .att-doc-name")?.textContent`), "notes.txt", "and its chip is on the composer");
  await p.evaluate(`document.getElementById("dumpInput").blur()`);
  assert.equal(await busy(), "draft", "the read has ended: now the file itself holds the page");
  assert.equal(await comeBack(), "kept", "never reloads over the attached file");
  assert.equal(await p.evaluate(`dumpAttachments.length`), 1);
  await p.evaluate(`(() => { document.querySelector("#composerAttachBar .att-rm").click(); document.activeElement?.blur?.(); })()`);
  await atRest("the picked file removed");

  // A touch after the return also holds it: the answer that arrives next belongs to someone using the app.
  await p.evaluate(`(${leaveAndReturn})(); window.dispatchEvent(new Event("pointerdown")); loadState(true)`);
  await sleep(1500);
  assert.ok(await samePage(), "never reloads once the page has been touched since the return");

  // ---- The reload itself: none of the holds above spent the attempt. A tap's haptic leaves the hidden
  // switch focused in Chrome; that is not a keyboard. ----
  assert.equal(await p.evaluate(`(triggerHaptic(), document.activeElement.id)`), "hapticSwitch");
  assert.equal(await comeBack(), "reloaded", "a quiet return reloads the page that outlived the install");
  assert.equal(await shell(), second, "the reloaded page runs the installed shell");
  assert.equal(await probe(), "1", "the installed stylesheet now paints");
  await mark();
  assert.equal(await comeBack(), "kept", "one reload per install, not one per return");

  // ---- One attempt per LOADED shell. A cache keeps serving this page while installs B and C alternate. ----
  stalePage = await p.evaluate(`fetch("/").then(r => r.text())`);
  assert.ok(stalePage.includes(`data-shell="${second}"`));
  install(css, withProbe(2));
  const shellB = await serverShell();
  assert.notEqual(shellB, second);
  assert.equal(await comeBack(), "reloaded", "the first quiet return after install B tries once");
  assert.equal(await shell(), second, "the cache answered: the page is still the old shell");
  await mark();
  await p.evaluate(`loadState(true)`);
  await sleep(1200);
  assert.ok(await samePage(), "never reloads at boot, even though the first answer names another shell");
  install(css, withProbe(3));
  const shellC = await serverShell();
  assert.ok(shellC !== shellB && shellC !== second);
  assert.equal(await comeBack(), "kept", "install C buys no second reload for the same loaded shell");
  install(css, withProbe(2));
  assert.equal(await serverShell(), shellB, "install B again");
  assert.equal(await comeBack(), "kept", "nor does B again");
  install(css, withProbe(3));
  assert.equal(await serverShell(), shellC);
  assert.equal(await comeBack(), "kept", "nor C again: four returns, one reload");

  // The cache lets go and the app is reopened: the new shell has loaded, so the next install is followed again.
  stalePage = "";
  await p.cdp("Page.reload");
  assert.ok(await p.booted());
  assert.equal(await shell(), shellC, "a reopen loads the installed shell");
  assert.equal(await probe(), "3");
  await mark();
  assert.equal(await comeBack(), "kept");
  install(css, withProbe(4));
  const shellD = await serverShell();
  assert.equal(await comeBack(), "reloaded", "a page on a newly loaded shell has its own one attempt");
  assert.equal(await shell(), shellD);
  assert.equal(await probe(), "4");

  assert.deepEqual(p.errors(), [], "zero console errors and zero JS exceptions");
});

// ---- Detail navigation ----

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
  const item = { id: 9100, code: "ITEM1", owner: c.owner === "sys" ? ids.sys : ids.biz, urgency: "normal", status: "open", options: [],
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
  // One tag per alert, and a closed card's status is said by the page, not repeated in the nav.
  if (c.alert) {
    const sev = [...title.querySelectorAll(".alert-sev-badge")];
    if (sev.length !== 1 || title.querySelector(".alert-kind-pill")) problems.push(`an alert shows ${sev.length} severity tags${title.querySelector(".alert-kind-pill") ? " and an ALERT tag" : ""}`);
    else if (sev[0].getAttribute("aria-label") !== `${sev[0].textContent} alert` || sev[0].getAttribute("role") !== "img") problems.push("the severity tag is not named as an alert");
  }
  if (item.status !== "open" && !c.snoozed) {
    if (nav.querySelector(".drawer-status")) problems.push("the nav repeats the closed status");
    const said = document.querySelector("#detailPage .detail-inner > .closed-banner");
    if (!said || !said.textContent.toLowerCase().includes(item.status)) problems.push(`the page does not say it is ${item.status}`);
  }
  return { problems, ownerCut: owner.scrollWidth > owner.clientWidth, ownerWidth: ownerBox.width };
}

test("Card Detail nav: Back, the title and the right-hand controls never overlap or leave the row", async (t) => {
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

// ---- Reply alignment ----

// Runs in the page. Paints Working rows built from a demo row and reports where every part of each reply head
// puts its baseline (a zero-height inline-block sits exactly on it).
function replyHeadBaselines() {
  window.loadState = async () => {};
  const seed = waitingItems.find((w) => w.waiting_ack && w.waiting_ack.model);
  if (!seed) throw new Error("the demo has no acknowledged Working row with a model");
  const now = Date.now();
  const ack = (over) => ({ ...seed.waiting_ack, at: new Date(now - 39 * 60000).toISOString(), ...over });
  const row = (n, over) => ({ ...seed, id: 9200 + n, code: `W${n}`, subject: `Row ${n}`, target_agent: `${seed.owner}-orchestrator`,
    active_working_since: null, last_nudged_at: null, live_label: "", ...over });
  waitingItems = [
    // The photographed head: mark, model, effort, role, age, then Working (which wraps at 390px).
    row(1, { waiting_ack: ack({ provider: "claude", model: "claude-opus-5-5", effort: "high" }), active_working_since: new Date(now - 60000).toISOString() }),
    row(2, { waiting_ack: ack({ provider: "claude", model: "claude-opus-5-5", effort: "" }) }),
    row(3, { waiting_ack: ack({ provider: "codex", model: "gpt-6-sol", effort: "xhigh" }), target_agent: `${seed.owner}-proj-checkout`, last_nudged_at: new Date(now - 5000).toISOString() }),
    row(4, { waiting_ack: ack({ provider: "", model: "", effort: "" }) }),
    row(5, { waiting_ack: null, live_label: "Reading the checkout logs" }),
  ];
  renderWaitingList();
  const baseline = (el) => {
    const probe = document.createElement("span");
    probe.style.cssText = "display:inline-block;width:0;height:0";
    el.appendChild(probe);
    const y = probe.getBoundingClientRect().bottom;
    probe.remove();
    return y;
  };
  const mid = (el) => { const b = el.getBoundingClientRect(); return (b.top + b.bottom) / 2; };
  return [...document.querySelectorAll("#sysScroll .wait-reply-h")].map((h) => {
    const word = h.querySelector(".prov-word");
    const mark = h.querySelector(".prov-mark");
    return {
      text: h.innerText.replace(/\s+/g, " ").trim(),
      // Each flex item of the head; `top` tells the wrapped line from the first.
      parts: [...h.children].map((part) => ({ text: part.textContent.trim(), top: part.getBoundingClientRect().top, baseline: baseline(part) })),
      name: word ? baseline(word) : null,
      role: baseline(h.querySelector(".wait-who")),
      iconOffCentre: word && mark ? Math.abs(mid(mark) - mid(word)) : 0,
    };
  });
}

test("Working row: every part of the agent's reply head sits on one baseline", async (t) => {
  const why = skipReason();
  if (why) return t.skip(why);
  const { page } = await launch(t, ROOT);
  const failures = [];
  const pageErrors = [];
  let heads = 0;
  for (const theme of ["dither", "kyoto", "paper"]) {
    const p = await page(theme);
    await p.evaluate(`openSystemPage(false, "", "agents")`);
    for (const width of [320, 390]) {
      await p.cdp("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 2, mobile: true });
      for (let i = 0; i < 100 && !(await p.evaluate(`window.innerWidth === ${width}`)); i++) await sleep(20);
      const res = await p.evaluate(`(${replyHeadBaselines})()`);
      assert.equal(res.length, 5, `${theme} ${width}px: five reply heads painted`);
      for (const h of res) {
        heads++;
        const at = `${theme} ${width}px "${h.text}"`;
        // Parts on the same line (the head wraps) share a baseline to the half pixel.
        const lines = new Map();
        for (const part of h.parts) {
          const line = [...lines.keys()].find((top) => Math.abs(top - part.top) < 8) ?? part.top;
          lines.set(line, [...(lines.get(line) || []), part]);
        }
        for (const parts of lines.values()) {
          const ys = parts.map((x) => x.baseline);
          const spread = Math.max(...ys) - Math.min(...ys);
          if (spread > 0.5) failures.push(`${at}: ${parts.map((x) => `${x.text || "·"}@${x.baseline.toFixed(1)}`).join(", ")} are ${spread.toFixed(1)}px apart`);
        }
        if (h.name !== null && Math.abs(h.name - h.role) > 0.5) failures.push(`${at}: the role sits ${(h.role - h.name).toFixed(1)}px below the model's name`);
        if (h.iconOffCentre > 1) failures.push(`${at}: the model's icon is ${h.iconOffCentre.toFixed(1)}px off its name's centre`);
      }
      if (process.env.STEER_NAV_SHOT_DIR && theme === "dither") {
        fs.mkdirSync(process.env.STEER_NAV_SHOT_DIR, { recursive: true });
        const shot = await p.cdp("Page.captureScreenshot", { format: "png" });
        fs.writeFileSync(path.join(process.env.STEER_NAV_SHOT_DIR, `working-heads-${width}.png`), Buffer.from(shot.data, "base64"));
      }
    }
    pageErrors.push(...p.errors().map((e) => `${theme}: ${e}`));
    await p.close();
  }
  t.diagnostic(`${heads} reply heads measured`);
  assert.deepEqual(pageErrors, [], "zero console errors and zero JS exceptions");
  assert.deepEqual(failures, [], `${failures.length} reply-head alignment failures`);
});

function sendSample() {
  const input = document.getElementById("dumpInput");
  input.focus(); input.value = "Draft a sample timetable";
  input.dispatchEvent(new Event("input", { bubbles: true }));
  document.getElementById("dumpBtn").click();
}

// Home owns the composer. Fleet owns the Agents | Machine tabs, in the sheet's last flex row.
// Check the painted controls on each surface, including whether a tap would reach them.
async function checkBottomControls(notification) {
  const byId = id => document.getElementById(id);
  const finish = el => el.getAnimations().forEach(a => a.finish());
  const check = id => {
    const el = byId(id);
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true }) ||
        !r.width || !r.height || r.left < 0 || r.top < 0 || r.right > innerWidth ||
        r.bottom > visualViewport.height || !el.contains(hit)) {
      throw Error(id + " clipped or covered: " + JSON.stringify(r) + ", hit " + hit?.id);
    }
  };
  const checkNotice = () => {
    for (const id of ["toast", "liveBanner"]) {
      const el = byId(id);
      finish(el);
      const shown = el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
      if (shown !== (id === notification)) throw Error("unexpected state of " + id);
    }
  };
  checkNotice();
  check("composerDock");
  check("dumpInput");
  const sheet = byId("sysPage");
  await openSystemPage(false, "", "agents");
  finish(sheet);
  checkNotice();
  // Chrome normally gives 100vh and the visible screen the same height. Also
  // model WebKit reporting a sheet one status inset taller than the screen.
  for (const height of ["", "calc(100vh + 59px)"]) {
    sheet.style.height = height;
    for (const id of ["sysSegBar", "sysSeg-agents", "sysSeg-machine"]) check(id);
  }
  sheet.style.height = "";
  closeSystemPage();
  finish(sheet);
}

test("pageshow updates the viewport without erasing another tab's Home draft", async t => {
  const why = skipReason();
  if (why) return t.skip(why);
  const { page } = await launch(t, ROOT);
  const empty = await page();
  const writer = await page();
  const draft = "Sketch the garden layout";
  await writer.evaluate(`(() => {
    const input = document.getElementById("dumpInput");
    input.focus();
    input.value = ${JSON.stringify(draft)};
    input.dispatchEvent(new Event("input", { bubbles: true }));
  })()`);
  assert.equal(await empty.evaluate('document.getElementById("dumpInput").value'), "");
  assert.equal(await empty.evaluate("localStorage.getItem(DRAFT_KEY)"), draft);
  const restored = await empty.evaluate(`(() => {
    Object.defineProperty(visualViewport, "height", { value: 785 });
    window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
    return [getComputedStyle(document.documentElement).getPropertyValue("--vv-height"), localStorage.getItem(DRAFT_KEY)];
  })()`);
  assert.deepEqual(restored, ["785px", draft]);
  await empty.cdp("Page.bringToFront");
  await empty.evaluate("loadState(true)");
  assert.equal(await writer.evaluate("localStorage.getItem(DRAFT_KEY)"), draft, "the resumed tab refreshed");
  assert.deepEqual([...empty.errors(), ...writer.errors()], []);
});

test("Fleet tabs remain tappable across the keyboard threshold and real page zoom", async t => {
  const why = skipReason();
  if (why) return t.skip(why);
  const { page } = await launch(t, ROOT, { standalone: true });
  const p = await page();
  await p.evaluate('openSystemPage(false, "", "agents")');
  await p.evaluate('document.getElementById("sysPage").getAnimations().forEach(a => a.finish())');
  assert.ok(await p.evaluate(`!document.querySelector("#sysPage .composer-dock, :is(input, textarea):focus")`));
  const checkTabs = async label => {
    const result = await p.evaluate(`(() => {
      const tabs = [...document.querySelectorAll("#sysSegBar [role=tab]")];
      return { height: visualViewport.height, bottom: document.getElementById("sysSegBar").getBoundingClientRect().bottom,
        hits: tabs.filter(tab => {
          const r = tab.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          return x < visualViewport.width && y < visualViewport.height && tab.contains(document.elementFromPoint(x, y));
        }).map(tab => tab.id) };
    })()`);
    assert.ok(Math.abs(result.bottom - result.height) <= 0.5, `${label}: ${JSON.stringify(result)}`);
    assert.deepEqual(result.hits, ["sysSeg-agents", "sysSeg-machine"], label);
  };
  for (const scale of [1.07, 1.08]) {
    await p.cdp("Emulation.setPageScaleFactor", { pageScaleFactor: scale });
    await p.waitFor(`Math.abs(visualViewport.scale - ${scale}) < 0.001 &&
      parseFloat(document.documentElement.style.getPropertyValue("--vv-height")) === Math.round(visualViewport.height)`);
    await checkTabs("zoom " + scale);
  }
  await p.cdp("Emulation.setPageScaleFactor", { pageScaleFactor: 1 });
  await p.waitFor("visualViewport.height === 844");
  for (const height of [784, 783]) {
    await p.evaluate(`Object.defineProperty(visualViewport, "height", { configurable: true, value: ${height} });
      visualViewport.dispatchEvent(new Event("resize"))`);
    await checkTabs("height " + height);
  }
  assert.deepEqual(p.errors(), []);
});

test("Card Detail System composer stays visible and tappable when standalone 100vh exceeds viewport or zooms", async t => {
  const why = skipReason();
  if (why) return t.skip(why);
  const { page } = await launch(t, ROOT, { standalone: true });
  const p = await page();
  await p.evaluate(`(() => {
    openDetail(allItems[0].code);
    document.getElementById("detailPage").getAnimations().forEach(a => a.finish());
    const btn = document.querySelector("#detailPage .nav-sys");
    if (!btn) throw new Error("missing Detail System button");
    btn.click();
    const dock = document.querySelector("#detailPage .ctx-dock");
    if (!dock) throw new Error("missing Detail ctx-dock");
    dock.getAnimations().forEach(a => a.finish());
  })()`);
  const checkDock = async label => {
    const res = await p.evaluate(`(() => {
      const sheet = document.getElementById("detailPage");
      const dock = sheet.querySelector(".ctx-dock");
      const ids = ["ctxInput", "ctxSend"];
      const controls = [
        ...ids.map(id => [id, document.getElementById(id)]),
        ["attach", dock.querySelector(".attach-circle")],
      ];
      const checks = controls.map(([name, el]) => {
        const r = el.getBoundingClientRect();
        const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
        const hit = cx >= 0 && cx < visualViewport.width && cy >= 0 && cy < visualViewport.height
          && (el.contains(document.elementFromPoint(cx, cy)) || document.elementFromPoint(cx, cy)?.contains(el));
        return { name, top: Math.round(r.top), bottom: Math.round(r.bottom), height: Math.round(r.height), hit };
      });
      return {
        vvHeight: visualViewport.height,
        sheetBottom: Math.round(sheet.getBoundingClientRect().bottom),
        dockBottom: Math.round(dock.getBoundingClientRect().bottom),
        checks,
      };
    })()`);
    assert.ok(res.dockBottom <= res.vvHeight + 1, `${label}: dock clipped below viewport: ${JSON.stringify(res)}`);
    for (const c of res.checks) {
      assert.ok(c.bottom <= res.vvHeight + 1 && c.hit, `${label}: ${c.name} not visible/hittable: ${JSON.stringify(res)}`);
    }
  };
  await checkDock("normal");
  // Model standalone WebKit reporting 100vh one 59px status inset taller than visualViewport.height.
  await p.evaluate(`document.getElementById("detailPage").style.height = "calc(100vh + 59px)"`);
  await checkDock("100vh + 59px");
  await p.evaluate(`document.getElementById("detailPage").style.height = ""`);
  for (const height of [785, 783]) {
    await p.evaluate(`Object.defineProperty(visualViewport, "height", { configurable: true, value: ${height} });
      visualViewport.dispatchEvent(new Event("resize"))`);
    await checkDock("vvHeight " + height);
  }
  await p.evaluate(`delete visualViewport.height; visualViewport.dispatchEvent(new Event("resize"))`);
  for (const scale of [1.07, 1.08]) {
    await p.cdp("Emulation.setPageScaleFactor", { pageScaleFactor: scale });
    await p.waitFor(`Math.abs(visualViewport.scale - ${scale}) < 0.001 &&
      parseFloat(document.documentElement.style.getPropertyValue("--vv-height")) === Math.round(visualViewport.height)`);
    await checkDock("zoom " + scale);
  }
  await p.cdp("Emulation.setPageScaleFactor", { pageScaleFactor: 1 });
  assert.deepEqual(p.errors(), []);
});

test("standalone Home composer and Fleet tabs stay on screen through Send, bell and banner", async t => {
  const why = skipReason();
  if (why) return t.skip(why);
  for (const scheme of ["dark", "light"]) for (const motion of ["no-preference", "reduce"]) {
    const { page } = await launch(t, ROOT, { standalone: true, scheme, motion });
    const p = await page();
    assert.ok(await p.evaluate('matchMedia("(display-mode: standalone)").matches && innerWidth === 390 && innerHeight === 844'));
    const check = async (step, notice = "") => {
      await p.evaluate(`(${checkBottomControls})("${notice}")`).catch(e => {
        assert.fail(`${scheme} ${motion} ${step}: ${e.message}`);
      });
    };
    await check("boot");
    await p.evaluate("toggleComposerExpand(true)");
    await p.evaluate(`(${sendSample})()`);
    await p.waitFor("undoBarShowing()");
    await check("Send", "toast");
    await p.evaluate("cancelActiveUndoToast()");
    await check("Undo hidden");

    await p.waitFor('!document.getElementById("pushBtn").hidden');
    await p.evaluate('Notification.requestPermission = async () => "denied"; document.getElementById("pushBtn").click()');
    await p.waitFor('pushUiState === "failed" && !!document.querySelector("#toast.show")');
    await check("bell", "toast");
    await p.waitFor('!document.querySelector("#toast.show")');
    await check("bell toast expired");

    await p.evaluate("window.scrollTo(0, 200); showLiveBanner([allItems[0]])");
    await check("banner", "liveBanner");
    await p.evaluate("hideLiveBanner()");
    await check("banner hidden");

    // A restored sheet can have a smaller visual viewport before any resize event.
    await p.evaluate(`(async () => {
      await openSystemPage(false, "", "agents");
      Object.defineProperty(visualViewport, "height", { value: 785 });
      window.dispatchEvent(new PageTransitionEvent("pageshow"));
    })()`);
    assert.equal(await p.evaluate('document.getElementById("sysSegBar").getBoundingClientRect().bottom'), 785);
    assert.deepEqual(p.errors(), []);
    await p.close();
  }
});

// After an app switch iOS can report a keyboard-sized visual viewport with nothing focused, or keep the
// keyboard's height once the app is reopened. Fleet must still cover the screen and never show Home beneath it.
test("standalone Fleet keeps the whole screen through a stale reopen height", async t => {
  const why = skipReason();
  if (why) return t.skip(why);
  const { page } = await launch(t, ROOT, { standalone: true });
  const p = await page();
  await p.evaluate(`openSystemPage(false, "", "agents")`);
  const fleet = () => p.evaluate(`(() => {
    const r = document.getElementById("sysPage").getBoundingClientRect();
    return { height: r.height, bar: document.getElementById("sysSegBar").getBoundingClientRect().bottom,
      kb: document.documentElement.classList.contains("kb-open") };
  })()`);
  const setVv = height => p.evaluate(`Object.defineProperty(visualViewport, "height", { configurable: true, value: ${height} })`);
  await setVv(290);
  await p.evaluate(`visualViewport.dispatchEvent(new Event("resize"))`);
  assert.deepEqual(await fleet(), { height: 844, bar: 844, kb: false }, "a stale 290px height with nothing focused");

  // A real keyboard on a focused field still caps the sheet; reopening re-measures once it is gone.
  await p.evaluate(`(() => { const i = document.createElement("input"); i.style.cssText = "position: fixed; top: 0";
    document.getElementById("sysPage").appendChild(i); i.focus(); visualViewport.dispatchEvent(new Event("resize")); })()`);
  const typing = await fleet();
  assert.deepEqual([typing.height, typing.kb], [290, true]);
  await setVv(844);
  await p.evaluate(`Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    document.dispatchEvent(new Event("visibilitychange"))`);
  assert.deepEqual(await fleet(), { height: 844, bar: 844, kb: false }, "reopen re-measures with no resize event");
  assert.deepEqual(p.errors(), []);
  await p.close();
});

// Chrome can't show the native status bar. Check both its theme inputs and the fixed
// notifications that can paint across the top edge, even for a fraction of the exit transition.
test("Send, sheets and floating notifications keep the status area on the deck theme", async (t) => {
  const why = skipReason();
  if (why) return t.skip(why);
  for (const scheme of ["dark", "light"]) {
    const { page } = await launch(t, ROOT, { standalone: true, scheme });
    const p = await page();
    assert.ok(await p.evaluate('matchMedia("(display-mode: standalone)").matches'));
    const checkTheme = async (step) => {
      const { bg, meta, root, body } = await p.evaluate(`(() => {
        const root = getComputedStyle(document.documentElement);
        const meta = [...document.querySelectorAll('meta[name="theme-color"]')].find(m => matchMedia(m.media).matches);
        return { bg: root.getPropertyValue("--bg").trim(), meta: meta.content,
          root: root.backgroundColor, body: getComputedStyle(document.body).backgroundColor };
      })()`);
      assert.equal(bg, scheme === "dark" ? "#0B0B0C" : "#F4F1EA", `${scheme} Dither after ${step}`);
      const rgb = `rgb(${bg.slice(1).match(/../g).map(x => parseInt(x, 16)).join(", ")})`;
      assert.deepEqual([meta, root, body], [bg, rgb, rgb], `${scheme} after ${step}`);
    };
    const dismiss = async (id, close = "") => {
      const tops = await p.evaluate(`(async () => {
        const el = document.getElementById("${id}");
        if (!el.classList.contains("show")) throw Error("${id} did not open");
        const top = () => el.getBoundingClientRect().top;
        const finish = () => el.getAnimations().forEach(a => a.finish());
        finish();
        const positions = [top()];
        // Catch the bell's own expiry in the same frame that removes .show.
        if (${Boolean(close)}) { ${close}; }
        else await new Promise((resolve, reject) => {
          const observer = new MutationObserver(() => {
            if (el.classList.contains("show")) return;
            observer.disconnect();
            clearTimeout(timeout);
            resolve();
          });
          const timeout = setTimeout(() => { observer.disconnect(); reject(Error("toast did not expire")); }, 5000);
          observer.observe(el, { attributes: true, attributeFilter: ["class"] });
        });
        const animations = el.getAnimations();
        if (!animations.some(a => a.transitionProperty === "opacity")) throw Error("missing exit fade");
        for (const a of animations) a.currentTime = a.effect.getTiming().duration / 3;
        positions.push(top());
        finish();
        return positions;
      })()`);
      await p.waitFor(`!document.getElementById("${id}").classList.contains("show")`);
      await p.evaluate(`Promise.all(document.getElementById("${id}").getAnimations().map(a => a.finished))`);
      tops.push(await p.evaluate(`document.getElementById("${id}").getBoundingClientRect().top`));
      assert.ok(tops.every(y => y >= 59), `${scheme} ${id} crossed the 59px inset: ${tops}`);
      await checkTheme(id);
    };

    // A fresh install has no subscription. Exercise the actual bell and service worker,
    // simulating only the permission dialog, push service and routes disabled in demo mode.
    await checkTheme("standalone launch");
    await p.evaluate(`(() => {
      const realFetch = window.fetch;
      window.fetch = (url, opts) => {
        if (url === "/api/push/key") return Promise.resolve(Response.json({publicKey: "AA"}));
        if (url === "/api/push/subscribe") return Promise.resolve(Response.json({ok: true}));
        return realFetch(url, opts);
      };
      PushManager.prototype.subscribe = async () => ({ toJSON: () => ({endpoint: "https://example.org/push", keys: {}}) });
    })()`);
    for (const [permission, expected] of [["denied", "failed"], ["granted", "on"]]) {
      await p.waitFor('!document.getElementById("pushBtn").hidden');
      await p.evaluate(`Notification.requestPermission = async () => "${permission}"; document.getElementById("pushBtn").click()`);
      await p.waitFor('!!document.querySelector("#toast.show")');
      assert.equal(await p.evaluate("pushUiState"), expected, permission);
      await dismiss("toast"); // Let the permission toast expire on its own.
    }

    await p.evaluate("toggleComposerExpand(true)");
    assert.equal(await p.evaluate("steerBusyReason()"), "dock");
    await p.evaluate(`(${sendSample})()`);
    await p.waitFor("undoBarShowing()");
    assert.ok(await p.evaluate('undoBarShowing() && !document.querySelector("#composerDock.is-expanded")'), "sent and closed");
    await checkTheme("Send");
    await dismiss("toast", "cancelActiveUndoToast()");

    await p.evaluate('window.scrollTo(0, 200); showLiveBanner([allItems[0]])');
    await dismiss("liveBanner", "hideLiveBanner()");
    await p.evaluate("window.scrollTo(0, 0)");

    for (const [name, open, close, kind] of [
      ...SURFACES,
      ["Lightbox", 'openLightboxUrls(["/icon-180.png"], 0)', "closeLightbox()", "lightbox"],
      ["Reader", 'feedItems = [{id:"sample", title:"Sample", seen:true}]; openReaderSheet("sample")', "closeReaderSheet()", "page"],
      ["Balance", 'currentFamilyNote = {id:"sample"}; openBalanceSheet()', "closeBalanceSheet()", "sheet"],
    ]) {
      if (kind === "filter" || kind === "scrolled") continue;
      await p.evaluate(`(async () => { ${open}; })()`);
      assert.equal(await p.evaluate("steerBusyReason()"), kind, name);
      await p.evaluate(`(() => { ${close}; })()`);
      assert.notEqual(await p.evaluate("steerBusyReason()"), kind, name);
      await checkTheme(name);
    }
    assert.deepEqual(p.errors(), []);
    await p.close();
  }
});

// Run in the page. Read the dragged style before lifting the finger so a release transition
// cannot disappear into the same style calculation as the drag.
function swipeNotification(event) {
  toast("Saved");
  const el = document.getElementById("toast");
  el.getAnimations().forEach(a => a.finish());
  const touch = (type, y) => el.dispatchEvent(new TouchEvent(type, {
    touches: y == null ? [] : [new Touch({ identifier: 1, target: el, clientX: 100, clientY: y })],
  }));
  touch("touchstart", 100);
  touch("touchmove", 30);
  const dragged = el.getBoundingClientRect().top;
  touch(event);
  return {
    dragged, released: el.getBoundingClientRect().top,
    duration: getComputedStyle(el).transitionDuration,
    animations: el.getAnimations().map(a => a.transitionProperty).sort(),
  };
}

test("notification swipe dismissal and cancellation respect reduced motion", async (t) => {
  const why = skipReason();
  if (why) return t.skip(why);
  const { page } = await launch(t, ROOT, { standalone: true });
  const p = await page();
  for (const motion of ["reduce", "no-preference"]) {
    await p.cdp("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: motion }] });
    for (const event of ["touchcancel", "touchend"]) {
      const result = await p.evaluate(`(${swipeNotification})("${event}")`);
      assert.ok(result.dragged >= 59 && result.released >= 59, `${motion} ${event} kept the inset clear`);
      if (motion === "reduce") {
        assert.deepEqual(result.animations, [], event);
        assert.equal(result.duration, "0s", event);
      } else {
        assert.ok(result.animations.includes("opacity"), `${event} fades`);
        assert.ok(result.animations.every(key => ["opacity", "transform"].includes(key)));
        await sleep(400);
      }
      const cancelled = event === "touchcancel";
      assert.equal(await p.evaluate('!!document.querySelector("#toast.show")'), cancelled, event);
      assert.equal(await p.evaluate('getComputedStyle(document.getElementById("toast")).opacity'), cancelled ? "1" : "0");
    }
  }
  assert.deepEqual(p.errors(), []);
});
