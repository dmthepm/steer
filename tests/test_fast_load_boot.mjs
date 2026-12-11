// D441, Security round 3: what only a real browser, a real service worker and a real sign-in can show.
// Headless Chrome over CDP against a loopback token-auth Steer served from a copy of this tree, 390px wide.
//
// 1. The shell opens from the device before the server is asked, so it must say nothing about the
//    installation. A signed-in device holds a workspace roster, an owner and host name, a mode banner, a queued
//    action in conflict and an unsent draft. It reopens while the server holds its /api/state answer, and the
//    answer is then a 401. From the first byte of that open to the sign-in page, none of it is ever in the
//    page: not painted, not in the DOM, not in a field, and not in anything the worker kept.
// 2. A deploy lands between a page's HTML and one of its scripts. The page built from the old HTML never runs
//    the new file: the worker refuses it, stores the new release whole and reloads that page onto it, once.
//
// Skips (with the reason) when Chrome, python3 or a WebSocket client is missing.
//   STEER_CHROME=/path/to/chrome    use this browser binary
//   STEER_BOOT_SHOT_DIR=<dir>       save boot-pending.png and boot-signed-in.png
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const SHELL_CACHE = /const SHELL_CACHE = "([^"]+)"/.exec(fs.readFileSync(path.join(ROOT, "static/sw.js"), "utf8"))[1];
const TOKEN = "boot-test-token-0123456789";

// What this installation is, and what this device kept. Every string is unlike anything in the app's own files.
const OWNER = "Zed Quillfeather", HOST = "zq-host-77", TEAMS = ["Quillworks", "Featherline"];
const BANNER = "Dry run for the Quillfeather desk";
const CONFLICT = "the Quillworks card moved on while you were away";
const DRAFT = "remember to ask Featherline about the ledger";
const PRIVATE = [OWNER, HOST, ...TEAMS, BANNER, CONFLICT, DRAFT];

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

// A token-auth Steer on a seeded throwaway deck (dry-run deliveries), served from WORK/site so a test can
// "deploy" by rewriting a file. Gate files in WORK steer it: while hold-state exists /api/state waits, while
// hold-chip exists owner_chip.js waits (the file is read after the wait), and once `revoked` exists no
// sign-in is accepted.
const SERVER_PY = String.raw`
import json, shutil, sys, time
from http.server import ThreadingHTTPServer
from pathlib import Path
repo, work, token, owner, host, banner = sys.argv[1], Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
teams = sys.argv[7:]
sys.path.insert(0, repo)
import deck_pwa, demo_mode, steer_config
site = work / "site"
shutil.copytree(Path(repo) / "static", site / "static")
shutil.copytree(Path(repo) / "shared", site / "shared")
demo_mode.seed_demo_workspace(work / "deck.db", work / "assets", work / "balance-deck" / "deck.json")
cfg = json.loads(json.dumps(steer_config.load_steer_config(use_starter_only=True)))
cfg["owner_name"], cfg["host_label"] = owner, host
for ws, label in zip(cfg["workspaces"], teams):
    ws["label"] = label
app = deck_pwa.DeckApp(db_path=work / "deck.db", token=token, dry_run_deliveries=True, banner=banner,
                       static_dir=site / "static", config=cfg)
Handler = deck_pwa.make_handler(app)
plain_get, plain_auth = Handler.do_GET, Handler._check_auth
def held_get(self):
    name = "hold-state" if self.path.startswith("/api/state") else "hold-chip" if "/owner_chip.js" in self.path else ""
    if name and (work / name).exists():
        (work / (name + ".seen")).write_text(self.path)
        deadline = time.time() + 30
        while (work / name).exists() and time.time() < deadline:
            time.sleep(0.02)
    return plain_get(self)
Handler.do_GET = held_get
Handler._check_auth = lambda self: not (work / "revoked").exists() and plain_auth(self)
srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
print(f"boot test server ready on {srv.server_address[1]}", flush=True)
srv.serve_forever()
`;

// Runs before any page script, in every document of the tab. It writes down (in sessionStorage, which outlives
// a reload) every moment something private is in the page, per document, and the shell each document ran.
const RECORDER = `(() => {
  const PRIVATE = ${JSON.stringify(PRIVATE)};
  const add = (key, what, once) => { try {
    const list = JSON.parse(sessionStorage.getItem(key) || "[]");
    if (once && list.includes(what)) return;
    list.push(what); sessionStorage.setItem(key, JSON.stringify(list));
  } catch (_) {} };
  let doc = 0;
  try { doc = Number(sessionStorage.getItem("d441_doc") || 0) + 1; sessionStorage.setItem("d441_doc", String(doc)); } catch (_) {}
  const saw = what => add("d441_seen_" + doc, what, true);
  const check = () => {
    const root = document.documentElement;
    if (!root) return;
    const html = root.outerHTML;
    for (const p of PRIVATE) if (html.includes(p)) saw("in the DOM: " + p);
    for (const el of document.querySelectorAll("textarea, input")) {
      for (const p of PRIVATE) if (String(el.value || "").includes(p)) saw("in a field: " + p);
    }
    if (document.querySelector("#dumpQuickTags .qtag")) saw("workspace tags");
    if ((document.getElementById("modeBanner") || {}).textContent) saw("mode banner");
    if ((document.getElementById("offlineStrip") || {}).childElementCount) saw("offline strip");
    if ((document.getElementById("dumpInput") || {}).value) saw("draft");
    if (document.querySelector("#deck .card")) saw("cards");
  };
  new MutationObserver(check).observe(document, { childList: true, subtree: true, attributes: true, characterData: true });
  setInterval(check, 10); // a field's value changes without a mutation
  addEventListener("DOMContentLoaded", () => { add("d441_docs", document.documentElement.getAttribute("data-shell") || document.title); check(); });
})();`;

function waitForLine(child, stream, re, what, ms = 30000) {
  return new Promise((resolve, reject) => {
    let buf = "";
    const timer = setTimeout(() => reject(new Error(`${what} did not start in ${ms}ms: ${buf.slice(-600)}`)), ms);
    child[stream].on("data", (d) => {
      buf += d;
      const m = buf.match(re);
      if (m) { clearTimeout(timer); resolve(m); }
    });
    child.on("exit", (code) => { clearTimeout(timer); reject(new Error(`${what} exited (${code}): ${buf.slice(-600)}`)); });
  });
}

/** The token server plus one headless Chrome with a signed-in 390px tab. */
async function launch(t) {
  const work = fs.mkdtempSync(path.join(os.tmpdir(), "steer-boot-"));
  const profile = path.join(work, "chrome");
  let server, chrome, ws;
  t.after(async () => {
    if (ws) ws.close();
    for (const child of [chrome, server]) if (child && child.exitCode === null) child.kill("SIGTERM");
    await sleep(300);
    fs.rmSync(work, { recursive: true, force: true });
  });
  server = spawn("python3", ["-B", "-c", SERVER_PY, ROOT, work, TOKEN, OWNER, HOST, BANNER, ...TEAMS],
    { stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1", STEER_STATE_DIR: path.join(work, "state") } });
  let serverErr = "";
  server.stderr.on("data", (d) => { serverErr = (serverErr + d).slice(-2000); });
  const [, port] = await waitForLine(server, "stdout", /boot test server ready on (\d+)/, "the boot test server").catch((err) => {
    throw new Error(`${err.message}\n${serverErr}`);
  });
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
  const documents = []; // every top-level document the tab was given: { status, fromWorker }
  ws.addEventListener("message", (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
    } else if (msg.method === "Network.responseReceived" && msg.params.type === "Document") {
      documents.push({ status: msg.params.response.status, fromWorker: Boolean(msg.params.response.fromServiceWorker) });
    }
  });
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  const cdp = (method, params) => send(method, params, sessionId);
  for (const domain of ["Page", "Runtime", "Network"]) await cdp(`${domain}.enable`);
  await cdp("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }] });
  await cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
  await cdp("Page.addScriptToEvaluateOnNewDocument", { source: RECORDER });
  const url = `http://127.0.0.1:${port}/`;
  await cdp("Network.setCookie", { name: "desk_token", value: TOKEN, url, httpOnly: true });

  // The value of an expression in the page, or undefined while the page is between two documents.
  const evaluate = async (expression) => {
    try {
      const res = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      return res.exceptionDetails ? undefined : res.result.value;
    } catch (_) { return undefined; }
  };
  const until = async (expression, what, ms = 20000) => {
    for (const end = Date.now() + ms; Date.now() < end; await sleep(50)) if (await evaluate(expression)) return;
    assert.fail(`timed out waiting for ${what}`);
  };
  const list = async (key) => JSON.parse((await evaluate(`sessionStorage.getItem(${JSON.stringify(key)}) || "[]"`)) || "[]");
  // The number of the document now open, and everything private seen in any document after number `after`.
  const docNumber = async () => Number(await evaluate(`sessionStorage.getItem("d441_doc")`));
  const seenAfter = async (after) => JSON.parse(await evaluate(`JSON.stringify(Object.keys(sessionStorage)
    .filter(k => k.startsWith("d441_seen_") && Number(k.slice(10)) > ${Number(after)}).flatMap(k => JSON.parse(sessionStorage.getItem(k))))`) || "[]");
  const gate = (name) => path.join(work, name);
  const hold = (name) => { for (const f of [name, `${name}.seen`]) fs.rmSync(gate(f), { force: true }); fs.writeFileSync(gate(name), "1"); };
  const heldSeen = async (name, ms = 15000) => {
    for (const end = Date.now() + ms; Date.now() < end; await sleep(30)) if (fs.existsSync(gate(`${name}.seen`))) return;
    assert.fail(`the server never saw the request ${name} holds`);
  };
  const shot = async (name) => {
    const dir = process.env.STEER_BOOT_SHOT_DIR;
    if (!dir) return;
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, name), Buffer.from((await cdp("Page.captureScreenshot", { format: "png" })).data, "base64"));
  };
  // Open the app and wait until the deck is up, the worker controls the page and holds a whole shell.
  const openSignedIn = async () => {
    await cdp("Page.navigate", { url });
    await until(`document.querySelectorAll("#deck .card").length > 0 && !document.documentElement.classList.contains("is-booting")`, "the signed-in deck");
    await until(`(async () => Boolean(navigator.serviceWorker.controller && await (await caches.open(${JSON.stringify(SHELL_CACHE)})).match("/")))()`,
      "the worker to control the page and hold the shell");
  };
  return { cdp, evaluate, until, list, docNumber, seenAfter, gate, hold, heldSeen, shot, openSignedIn, url, documents, site: path.join(work, "site") };
}

const skip = skipReason() || false;

test("a reopen from the device paints nothing about the installation while the server holds its answer, nor after a 401", { skip, timeout: 120000 }, async (t) => {
  const b = await launch(t);
  await b.openSignedIn();
  await b.openSignedIn(); // the second open is the worker's own copy of the shell
  assert.equal(b.documents.at(-1).fromWorker, true, "the shell came from the device");

  // The device as a signed-in person leaves it: a draft in the composer and a queued action in conflict.
  await b.evaluate(`(async () => {
    const inp = document.getElementById("dumpInput");
    inp.value = ${JSON.stringify(DRAFT)};
    inp.dispatchEvent(new Event("input", { bubbles: true }));
    await idbAddOutbox({ idempotency_key: "mp_boot_test", endpoint: "/api/decide", payload: { code: "ZZ9", decision: "A" }, label: "Decided A",
      card_code: "ZZ9", restore_draft: null, created_at: Date.now(), status: "conflict", conflict_message: ${JSON.stringify(CONFLICT)} });
    await refreshOfflineOutboxCache();
  })()`);
  await b.until(`document.getElementById("offlineStrip").textContent.includes(${JSON.stringify(CONFLICT)})`, "the conflict in the offline strip");
  await sleep(100);
  // Signed in, all of it is on screen, and the recorder sees every part: the check below can fail.
  const signedInDoc = await b.docNumber();
  const signedIn = await b.seenAfter(signedInDoc - 1);
  for (const what of ["workspace tags", "mode banner", "offline strip", "draft", "cards", `in a field: ${DRAFT}`, ...[...TEAMS, BANNER, CONFLICT].map((p) => `in the DOM: ${p}`)]) {
    assert.ok(signedIn.includes(what), `signed in, the page shows ${what}`);
  }
  assert.equal(await b.evaluate(`localStorage.getItem("desk_dump_draft_v1")`), DRAFT);
  await b.shot("boot-signed-in.png");

  // Reopen. The server holds /api/state: this is the shell on the device's word alone.
  b.hold("hold-state");
  b.documents.length = 0;
  await b.cdp("Page.navigate", { url: b.url });
  await b.heldSeen("hold-state");
  await sleep(1500);
  assert.deepEqual(b.documents, [{ status: 200, fromWorker: true }], "the open was answered by the worker's stored shell");
  assert.equal(await b.evaluate(`document.querySelectorAll("script[src]").length > 20 && typeof loadState === "function"`), true, "the app booted");
  assert.equal(await b.docNumber(), signedInDoc + 1);
  assert.deepEqual(await b.seenAfter(signedInDoc), [], "a pending open shows only the shell");
  // Nothing the worker kept names the installation: the shell, its boot config, every stored file.
  const kept = await b.evaluate(`(async () => {
    const found = [];
    for (const name of await caches.keys()) {
      const cache = await caches.open(name);
      for (const req of await cache.keys()) {
        const text = await (await cache.match(req)).text();
        for (const p of ${JSON.stringify(PRIVATE)}) if (text.includes(p)) found.push(new URL(req.url).pathname + " names " + p);
      }
    }
    const config = await (await fetch(document.querySelector('script[src^="/config.js"]').getAttribute("src"))).text();
    return { found, config };
  })()`);
  assert.deepEqual(kept.found, []);
  assert.equal(kept.config, 'window.__STEER_BOOT_CONFIG__ = {"demo_mode":false};\n');
  assert.equal(await b.evaluate(`localStorage.getItem("desk_dump_draft_v1")`), DRAFT, "the draft is still stored, only not shown");
  await b.shot("boot-pending.png");

  // The answer arrives: the sign-in was revoked.
  fs.writeFileSync(b.gate("revoked"), "1");
  fs.rmSync(b.gate("hold-state"));
  await b.until(`Boolean(document.querySelector('form[action="/login"]'))`, "the sign-in page");
  assert.deepEqual(await b.seenAfter(signedInDoc), [], "nothing private was in the page at any point, up to the sign-in page");
  assert.ok(await b.docNumber() > signedInDoc + 1, "the sign-in page is a new document");
  assert.equal(b.documents.at(-1).status, 401);
  const left = await b.evaluate(`(async () => ({
    shell: (await (await caches.open(${JSON.stringify(SHELL_CACHE)})).keys()).map(r => new URL(r.url)).map(u => u.pathname + u.search)
      .filter(key => key === "/" || key.includes("?v=") || key.includes("config.js")),
    session: localStorage.getItem("steer_session_v1"),
    outbox: await new Promise(res => {
      const rq = indexedDB.open("steer_offline_v1");
      rq.onerror = () => res("error");
      rq.onsuccess = () => { try { const c = rq.result.transaction("outbox").objectStore("outbox").count(); c.onsuccess = () => res(c.result); c.onerror = () => res("error"); } catch (_) { res(0); } };
    }),
  }))()`);
  assert.deepEqual(left, { shell: [], session: null, outbox: 0 }, "and the device kept neither the shell nor the queued action");
});

test("a deploy between the HTML and a script: the old page never runs the new file, and is reloaded once onto the new release", { skip, timeout: 120000 }, async (t) => {
  const b = await launch(t);
  await b.openSignedIn();
  const chip = path.join(b.site, "static/js/owner_chip.js");
  const stampOf = () => b.evaluate(`document.querySelector('script[src*="owner_chip.js"]').getAttribute("src")`);
  const oldStamp = await stampOf();
  const oldShell = await b.evaluate(`document.documentElement.getAttribute("data-shell")`);

  // The worker keeps control but holds nothing, and the browser holds no copy: every file is asked of the server.
  await b.evaluate(`caches.delete(${JSON.stringify(SHELL_CACHE)})`);
  await b.cdp("Network.clearBrowserCache");
  await b.evaluate(`sessionStorage.removeItem("d441_docs")`);
  b.hold("hold-chip");
  await b.cdp("Page.navigate", { url: b.url });
  await b.heldSeen("hold-chip");
  // The deploy lands while that request is in flight. The new file says which page ran it.
  const at = fs.statSync(chip).mtimeMs / 1000 + 5;
  fs.appendFileSync(chip, `\ntry { sessionStorage.setItem("d441_ran", (sessionStorage.getItem("d441_ran") || "") + document.documentElement.getAttribute("data-shell") + ";"); } catch (_) {}\n`);
  fs.utimesSync(chip, at, at);
  fs.rmSync(b.gate("hold-chip"));

  await b.until(`document.querySelectorAll("#deck .card").length > 0 && document.documentElement.getAttribute("data-shell") !== ${JSON.stringify(oldShell)}`,
    "the page to land on the new release");
  await sleep(2500); // and stay there
  const newShell = await b.evaluate(`document.documentElement.getAttribute("data-shell")`);
  assert.deepEqual(await b.list("d441_docs"), [oldShell, newShell], "one reload: the old page, then the new release");
  assert.notEqual(await stampOf(), oldStamp);
  const ran = String(await b.evaluate(`sessionStorage.getItem("d441_ran") || ""`)).split(";").filter(Boolean);
  assert.ok(ran.length >= 1, "the new file ran");
  assert.deepEqual([...new Set(ran)], [newShell], "and only ever in a page built for it");
  // The device now holds the new release whole, every body under the stamp that names it.
  const audit = await b.evaluate(`(async () => {
    const cache = await caches.open(${JSON.stringify(SHELL_CACHE)});
    const keys = (await cache.keys()).map(r => new URL(r.url)).map(u => u.pathname + u.search);
    const wrong = [];
    for (const key of keys.filter(k => k.includes("?v="))) {
      const digest = await crypto.subtle.digest("SHA-256", await (await cache.match(key)).arrayBuffer());
      const hex = [...new Uint8Array(digest)].slice(0, 8).map(x => x.toString(16).padStart(2, "0")).join("");
      if (hex !== key.split("?v=")[1]) wrong.push(key);
    }
    const html = await (await cache.match("/")).text();
    const named = [...html.matchAll(/(?:src|href)="([^"]+\\?v=[0-9a-f]{16})"/g)].map(m => m[1]);
    return { wrong, missing: named.filter(k => !keys.includes(k)), old: keys.includes(${JSON.stringify(oldStamp)}), shell: /data-shell="([0-9a-f]{16})"/.exec(html)[1] };
  })()`);
  assert.deepEqual(audit, { wrong: [], missing: [], old: false, shell: newShell });
});
