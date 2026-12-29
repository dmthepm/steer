// D441, Security rounds 3 to 6: what only a real browser, a real service worker and a real sign-in can show.
// Headless Chrome over CDP against a loopback token-auth Steer served from a copy of this tree, 390px wide.
//
// 1. The shell opens from the device before the server is asked, so it must say nothing about the
//    installation. A signed-in device holds a workspace roster, an owner and host name, a mode banner, a queued
//    action in conflict and an unsent draft. It reopens while the server holds its /api/state answer, and the
//    answer is then a 401. From the first byte of that open to the sign-in page, none of it is ever in the
//    page: not painted, not in the DOM, not in a field, and not in anything the worker kept.
// 2. A deploy lands between a page's HTML and one of its scripts. The page built from the old HTML never runs
//    the new file: the worker refuses it, stores the new release whole and tells the page, which reloads
//    itself once. A second deploy caught by the page that reload produced does not reload it again.
// 3. The same deploy while the person has a draft open: the worker's notice changes nothing under their hand.
// 4. A device holds a draft and a queued action exactly as deployed main wrote them. A reopen shows and sends
//    none of it while the server holds its answer; the answer brings the draft back and sends the queue once,
//    with its own payload and key. Nothing stored was renamed, tagged or deleted on the way. A typing attempt
//    while the answer is held leaves the original draft in the field and in storage.
// 5. An offline reopen paints the matching stored deck read-only: real taps on Reply, a decision, Snooze, the
//    card (Detail) and Ask open no composer, restore no draft, show no queued conflict and send nothing; the
//    records are as they were. Back online the same page is confirmed and the same taps work.
//
// Skips (with the reason) when Chrome, python3 or a WebSocket client is missing.
//   STEER_CHROME=/path/to/chrome    use this browser binary
//   STEER_BOOT_SHOT_DIR=<dir>       save boot-pending.png and boot-signed-in.png
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSteer } from "./helpers/steer_server.mjs";
import { spawn, spawnSync } from "node:child_process";
import crypto from "node:crypto";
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
// sign-in is accepted. hold-path holds any GET whose URL contains the text in that file; every POST is
// appended to posts.log with its idempotency key and body.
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
                       static_dir=site / "static", config=cfg, brain_dump_router=lambda _: [{"action": "clarify"}])
Handler = deck_pwa.make_handler(app)
plain_get, plain_post, plain_auth = Handler.do_GET, Handler.do_POST, Handler._check_auth
def held_path(path):
    try:
        return (work / "hold-path").read_text().strip() in path
    except OSError:
        return False
def held_get(self):
    name = "hold-state" if self.path.startswith("/api/state") else "hold-chip" if "/owner_chip.js" in self.path else ""
    if not (name and (work / name).exists()) and held_path(self.path):
        name = "hold-path"
    if name and (work / name).exists():
        (work / (name + ".seen")).write_text(self.path)
        deadline = time.time() + 30
        while (work / name).exists() and time.time() < deadline:
            time.sleep(0.02)
    return plain_get(self)
def logged_post(self):
    # Peek at the body without consuming it: the handler reads the same bytes afterwards.
    body = self.rfile.peek(int(self.headers.get("Content-Length") or 0))[:int(self.headers.get("Content-Length") or 0)]
    with open(work / "posts.log", "a") as log:
        log.write(json.dumps([self.path, self.headers.get("X-Idempotency-Key") or "", body.decode("utf-8", "replace")]) + "\n")
    return plain_post(self)
Handler.do_GET, Handler.do_POST = held_get, logged_post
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

function waitForLine(child, stream, re, what, ms = 60000) {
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
  server = spawnSteer(["-B", "-c", SERVER_PY, ROOT, work, TOKEN, OWNER, HOST, BANNER, ...TEAMS], ROOT, work);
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
  // Every POST the server was sent: [path, X-Idempotency-Key, body].
  const posts = () => (fs.existsSync(gate("posts.log")) ? fs.readFileSync(gate("posts.log"), "utf8").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l)) : []);
  // A real tap: the pointer goes down and up on the middle of the first element the selector finds.
  const tap = async (selector) => {
    const at = await evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return null;
      el.scrollIntoView({ block: "center", behavior: "instant" });
      const r = el.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    })()`);
    assert.ok(at, `nothing on the page to tap at ${selector}`);
    for (const type of ["mousePressed", "mouseReleased"]) await cdp("Input.dispatchMouseEvent", { type, x: at.x, y: at.y, button: "left", clickCount: 1 });
    await sleep(250);
  };
  const offline = (on) => cdp("Network.emulateNetworkConditions", { offline: on, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  return { cdp, evaluate, until, list, docNumber, seenAfter, gate, hold, heldSeen, shot, openSignedIn, posts, tap, offline, url, documents, site: path.join(work, "site") };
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

// Open the app with the worker in control but holding nothing (and the browser holding no copy), and land a
// deploy between the HTML and owner_chip.js. Deploy number `n`'s file writes down which page ran it.
// With holdNew the worker's own request for the new file then waits at the server (gate hold-path).
async function deployDuringLoad(b, n, { holdNew = false } = {}) {
  const chip = path.join(b.site, "static/js/owner_chip.js");
  await b.evaluate(`caches.delete(${JSON.stringify(SHELL_CACHE)})`);
  await b.cdp("Network.clearBrowserCache");
  b.hold("hold-chip");
  await b.cdp("Page.navigate", { url: b.url });
  await b.heldSeen("hold-chip");
  const at = fs.statSync(chip).mtimeMs / 1000 + 5;
  fs.appendFileSync(chip, `\ntry { sessionStorage.setItem("d441_ran", (sessionStorage.getItem("d441_ran") || "") + "${n}:" + document.documentElement.getAttribute("data-shell") + ";"); } catch (_) {}\n`);
  fs.utimesSync(chip, at, at);
  if (holdNew) {
    const stamp = crypto.createHash("sha256").update(fs.readFileSync(chip)).digest("hex").slice(0, 16);
    fs.rmSync(b.gate("hold-path.seen"), { force: true });
    fs.writeFileSync(b.gate("hold-path"), `owner_chip.js?v=${stamp}`);
  }
  fs.rmSync(b.gate("hold-chip"));
}
const shellOf = (b) => b.evaluate(`document.documentElement.getAttribute("data-shell")`);
const storedShell = (b) => b.evaluate(`(async () => {
  const hit = await (await caches.open(${JSON.stringify(SHELL_CACHE)})).match("/");
  const found = hit ? /data-shell="([0-9a-f]{16})"/.exec(await hit.text()) : null;
  return found ? found[1] : "";
})()`);
const ranIn = async (b) => String(await b.evaluate(`sessionStorage.getItem("d441_ran") || ""`)).split(";").filter(Boolean);
// The worker has stored a whole shell other than `shell` (and so has told the page whose file it refused).
const workerHoldsAnother = (b, shell) => b.until(`(async () => {
  const hit = await (await caches.open(${JSON.stringify(SHELL_CACHE)})).match("/");
  const found = hit ? /data-shell="([0-9a-f]{16})"/.exec(await hit.text()) : null;
  return Boolean(found && found[1] !== ${JSON.stringify(shell)});
})()`, "the worker to store the new release whole");

test("a deploy between the HTML and a script: the old page never runs the new file and reloads itself once; a second deploy does not reload it again", { skip, timeout: 180000 }, async (t) => {
  const b = await launch(t);
  await b.openSignedIn();
  const stampOf = () => b.evaluate(`document.querySelector('script[src*="owner_chip.js"]').getAttribute("src")`);
  const oldStamp = await stampOf();
  const oldShell = await shellOf(b);
  await b.evaluate(`sessionStorage.removeItem("d441_docs")`);

  await deployDuringLoad(b, 1);
  await b.until(`document.querySelectorAll("#deck .card").length > 0 && document.documentElement.getAttribute("data-shell") !== ${JSON.stringify(oldShell)}`,
    "the page to land on the new release");
  await sleep(2500); // and stay there
  const shell2 = await shellOf(b);
  assert.deepEqual(await b.list("d441_docs"), [oldShell, shell2], "one reload: the old page, then the new release");
  assert.notEqual(await stampOf(), oldStamp);
  assert.deepEqual([...new Set(await ranIn(b))], [`1:${shell2}`], "the new file ran, and only in a page built for it");
  assert.equal(await b.evaluate(`sessionStorage.getItem("steer_shell_auto")`), shell2, "the page spent its one automatic reload, and remembers");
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
  assert.deepEqual(audit, { wrong: [], missing: [], old: false, shell: shell2 });

  // A second deploy is caught by a page of the same tab with no return to the app in between: its file is
  // refused again and the worker stores release 3 and says so, but this tab has had its reload.
  await deployDuringLoad(b, 2);
  await workerHoldsAnother(b, shell2);
  await sleep(2500);
  const shell3 = await storedShell(b);
  assert.deepEqual(await b.list("d441_docs"), [oldShell, shell2, shell2], "no second automatic reload: no loop");
  assert.equal(await shellOf(b), shell2);
  assert.deepEqual([...new Set(await ranIn(b))], [`1:${shell2}`], "and the release-3 file never ran in the release-2 page");
  // A real return to the app is what buys the next reload: the page kept the notice and acts on it then.
  b.documents.length = 0;
  await b.evaluate(`handleForegroundResume()`);
  await b.until(`document.querySelectorAll("#deck .card").length > 0 && document.documentElement.getAttribute("data-shell") === ${JSON.stringify(shell3)}`, "release 3 after a return to the app");
  assert.equal(b.documents.at(-1).fromWorker, true);
  assert.deepEqual(await b.list("d441_docs"), [oldShell, shell2, shell2, shell3]);
  // Release 3's file carries both deploys' lines; each ran only in a page built from release 3's HTML.
  assert.deepEqual([...new Set(await ranIn(b))], [`1:${shell2}`, `1:${shell3}`, `2:${shell3}`]);
});

test("the same deploy while a draft is open: the worker's notice does not reload the page under the hand", { skip, timeout: 120000 }, async (t) => {
  const b = await launch(t);
  await b.openSignedIn();
  const oldShell = await shellOf(b);
  await b.evaluate(`sessionStorage.removeItem("d441_docs")`);

  // The page's file is refused; the worker's check for the new release is still waiting on the server.
  await deployDuringLoad(b, 1, { holdNew: true });
  await b.heldSeen("hold-path");
  await b.until(`document.readyState === "complete" && typeof steerBusyReason === "function"`, "the old page to finish loading");
  // Meanwhile the person starts a note.
  await b.evaluate(`(() => {
    const inp = document.getElementById("dumpInput");
    inp.focus();
    inp.value = "half a thought";
    inp.dispatchEvent(new Event("input", { bubbles: true }));
  })()`);
  assert.notEqual(await b.evaluate(`steerBusyReason()`), "", "the page is not at rest");
  fs.rmSync(b.gate("hold-path"));
  await workerHoldsAnother(b, oldShell); // the worker finished, and told the page
  await sleep(2500);
  assert.deepEqual(await b.list("d441_docs"), [oldShell], "no reload while busy");
  assert.equal(await b.evaluate(`document.getElementById("dumpInput").value`), "half a thought");
  assert.equal(await b.evaluate(`sessionStorage.getItem("steer_shell_auto")`), null, "and the one automatic reload is not spent");
  assert.deepEqual(await ranIn(b), [], "the new file has not run in the old page");
  // A return to the app while the note is still open changes nothing either.
  await b.evaluate(`handleForegroundResume()`);
  await sleep(1500);
  assert.deepEqual(await b.list("d441_docs"), [oldShell]);
  // Once the note is gone and they come back, the page takes the new release, whole, from the device.
  const shell2 = await storedShell(b);
  b.documents.length = 0;
  await b.evaluate(`(() => {
    const inp = document.getElementById("dumpInput");
    inp.value = "";
    inp.dispatchEvent(new Event("input", { bubbles: true }));
    inp.blur();
    return handleForegroundResume();
  })()`);
  await b.until(`document.readyState === "complete" && document.documentElement.getAttribute("data-shell") === ${JSON.stringify(shell2)} && typeof steerBusyReason === "function"`, "the new release after a return at rest");
  assert.equal(b.documents.at(-1).fromWorker, true);
  assert.deepEqual(await b.list("d441_docs"), [oldShell, shell2]);
  assert.deepEqual([...new Set(await ranIn(b))], [`1:${shell2}`]);
});

test("storage as deployed main left it: a held reopen shows and sends none of it; the answer restores the draft and sends the queue once", { skip, timeout: 120000 }, async (t) => {
  const KEY = "mp_3f9a1c07b2d84e6a5c10f7e2", REPLY = "only the first half, Featherline can wait";
  const b = await launch(t);
  await b.openSignedIn();
  await b.openSignedIn();
  const code = await b.evaluate(`allItems.find(it => it.status === "open").code`);
  // From here the server holds every /api/state answer, so the open page changes nothing below.
  b.hold("hold-state");
  // The device as a page of deployed main leaves it: one draft key, a reply draft with its revision in the
  // tab, and a queued row with main's fields (offline.js queueOfflineAction on 00002c1c) and nothing more.
  const row = { idempotency_key: KEY, endpoint: "/api/snooze", payload: { code, preset: "1h" }, label: "Snoozed", card_code: code,
    restore_draft: null, created_at: 1765432100000, status: "queued", conflict_message: "" };
  await b.evaluate(`(async () => {
    localStorage.setItem("desk_dump_draft_v1", ${JSON.stringify(DRAFT)});
    sessionStorage.setItem("steer_reply_draft:" + ${JSON.stringify(code)}, ${JSON.stringify(REPLY)});
    sessionStorage.setItem("steer_reply_draft:" + ${JSON.stringify(code)} + "@", "2");
    await idbAddOutbox(${JSON.stringify(row)});
  })()`);
  const stored = () => b.evaluate(`(async () => ({
    draft: localStorage.getItem("desk_dump_draft_v1"),
    reply: [sessionStorage.getItem("steer_reply_draft:" + ${JSON.stringify(code)}), sessionStorage.getItem("steer_reply_draft:" + ${JSON.stringify(code)} + "@")],
    rows: (await idbListOutbox()).map(({ id, ...rest }) => rest),
    tags: Object.keys(localStorage).concat(Object.keys(sessionStorage)).filter(k => /@$|tab_session/.test(k) && !k.startsWith("steer_reply_draft:")),
  }))()`);
  const asLeft = { draft: DRAFT, reply: [REPLY, "2"], rows: [row], tags: [] };
  assert.deepEqual(await stored(), asLeft);
  const docBefore = await b.docNumber();
  const before = b.posts().length;

  // Reopen from the device; the answer is still held.
  fs.rmSync(b.gate("hold-state.seen"), { force: true });
  b.documents.length = 0;
  await b.cdp("Page.navigate", { url: b.url });
  await b.heldSeen("hold-state");
  await b.until(`typeof syncComposer === "function" && document.readyState === "complete"`, "the app to boot");
  // Everything that could replay or autosave, short of a live answer: a return to the app, Sync, the empty composer.
  await b.evaluate(`(async () => { handleForegroundResume(); await drainOfflineOutbox(); syncComposer(); dispatchEvent(new Event("online")); })()`);
  // A typing attempt on the Home composer while the answer is held: a tap on the field, then keys.
  assert.deepEqual(await b.evaluate(`[document.getElementById("composer").inert, document.getElementById("dumpInput").placeholder]`), [true, "Waiting for Steer…"]);
  await b.tap("#dumpInput");
  await b.cdp("Input.insertText", { text: "typed while Steer was still answering" });
  await b.tap("#dumpBtn");
  await sleep(1200);
  assert.deepEqual(b.documents, [{ status: 200, fromWorker: true }]);
  assert.equal(await b.evaluate(`document.getElementById("dumpInput").value`), "", "the composer took no text");
  assert.equal(await b.evaluate(`document.getElementById("offlineStrip").childElementCount`), 0);
  assert.deepEqual(b.posts().slice(before).filter(([p]) => p === "/api/snooze"), [], "no replay before this open is confirmed");
  const pendingSeen = await b.seenAfter(docBefore);
  for (const what of ["draft", "offline strip", "cards", `in a field: ${DRAFT}`, `in the DOM: ${DRAFT}`]) assert.ok(!pendingSeen.includes(what), `pending, the page never showed: ${what}`);
  assert.deepEqual(await stored(), asLeft, "and stored work is exactly as it was: the empty composer wrote over nothing");

  // The answer arrives for the same sign-in.
  fs.rmSync(b.gate("hold-state"));
  await b.until(`document.getElementById("dumpInput").value === ${JSON.stringify(DRAFT)}`, "the draft to come back");
  assert.deepEqual(await b.evaluate(`[document.getElementById("composer").inert, /^(Brain dump|Tell )/.test(document.getElementById("dumpInput").placeholder), localStorage.getItem("desk_dump_draft_v1")]`),
    [false, true, DRAFT], "the original draft survived the typing attempt, in the field and in storage");
  await b.until(`(async () => (await idbListOutbox()).length === 0)()`, "the queue to be sent");
  await sleep(2500); // several polls later
  const sent = b.posts().slice(before).filter(([p]) => p === "/api/snooze");
  assert.equal(sent.length, 1, "sent once");
  assert.deepEqual([sent[0][1], JSON.parse(sent[0][2])], [KEY, row.payload], "with the key and payload it was queued with");
  assert.equal(await b.evaluate(`Boolean(document.getElementById("card-" + ${JSON.stringify(code)}))`), false, "the server carried it out");
  assert.deepEqual(await stored(), { ...asLeft, rows: [] });
});

test("an offline reopen is read-only: real taps on Reply, a decision, Snooze, Detail and Ask change nothing, and work again once Steer answers", { skip, timeout: 120000 }, async (t) => {
  const KEY = "mp_3f9a1c07b2d84e6a5c10f7e2", REPLY = "only the first half, Featherline can wait";
  const b = await launch(t);
  await b.openSignedIn();
  await b.openSignedIn();
  // Two open cards: one the operator was replying to and has a conflicted action on, one with a queued action.
  const [code, other] = await b.evaluate(`[...document.querySelectorAll("#deck .card")].map(c => c.id.slice(5)).filter(c => document.querySelector("#card-" + c + " [data-reply-code]")).slice(0, 2)`);
  assert.ok(code && other, "two cards with a reply control");
  // The device as a signed-in page leaves it: a Home draft and a reply draft typed into the page itself,
  // and two rows with main's fields (one queued, one the server refused earlier).
  await b.tap("#dumpInput");
  await b.cdp("Input.insertText", { text: DRAFT });
  await b.tap(`#card-${code} [data-reply-code]`);
  await b.until(`Boolean(replyDock && replyDock.dock.querySelector("textarea"))`, "the reply dock");
  await b.cdp("Input.insertText", { text: REPLY });
  await b.evaluate(`closeReplyDock()`);
  const row = (endpoint, card, more) => ({ idempotency_key: KEY, endpoint, payload: { code: card, preset: "1h" }, label: "Snoozed", card_code: card,
    restore_draft: null, created_at: 1765432100000, status: "queued", conflict_message: "", ...more });
  const queued = row("/api/snooze", other, {});
  const conflict = row("/api/snooze", code, { idempotency_key: "mp_a41be09c7d2f4c3e8b6a5d10", status: "conflict", conflict_message: "Card updated while offline" });
  await b.evaluate(`(async () => {
    await idbAddOutbox(${JSON.stringify(queued)});
    await idbAddOutbox(${JSON.stringify(conflict)});
  })()`);
  const stored = () => b.evaluate(`(async () => ({
    draft: localStorage.getItem("desk_dump_draft_v1"),
    tab: Object.fromEntries(Object.keys(sessionStorage).filter(k => /^steer_(reply|ctx)_draft:/.test(k)).sort().map(k => [k, sessionStorage.getItem(k)])),
    rows: (await idbListOutbox()).map(({ id, ...rest }) => rest),
  }))()`);
  const asLeft = await stored();
  assert.equal(asLeft.tab["steer_reply_draft:" + code], REPLY, "the reply dock kept its draft in this tab");
  assert.deepEqual([asLeft.draft, asLeft.rows], [DRAFT, [queued, conflict]]);
  const before = b.posts().length;
  const writes = () => b.posts().slice(before).filter(([p]) => /^\/api\/(decide|snooze|dump|undo|unsnooze|item|card)/.test(p));

  // No network, and the app is opened again from the device.
  await b.offline(true);
  b.documents.length = 0;
  await b.cdp("Page.navigate", { url: b.url });
  await b.until(`document.querySelectorAll("#deck .card").length > 0 && document.documentElement.hasAttribute("data-read-only")`, "the stored deck, read-only");
  // DevTools cuts off the page but not its worker, which would still carry a ping: nothing may get out.
  await b.evaluate(`window.__fetch = window.fetch; window.fetch = () => Promise.reject(new TypeError("Failed to fetch")); 0`);
  await b.shot("offline-read-only.png");
  assert.deepEqual(b.documents, [{ status: 200, fromWorker: true }]);
  const page = () => b.evaluate(`({
    label: steerReadOnlyLabel(), strip: document.getElementById("offlineStrip").textContent,
    composer: [document.getElementById("composer").inert, document.getElementById("dumpInput").value, document.getElementById("dumpInput").placeholder],
    docks: document.querySelectorAll(".composer-dock").length - 1, reply: Boolean(replyDock), ask: Boolean(typeof ctxComposer !== "undefined" && ctxComposer),
    snooze: document.getElementById("snoozeBackdrop").classList.contains("open"),
    conflict: Boolean(document.getElementById("detailOfflineConflict") || document.getElementById("detailDiscardConflictBtn")),
    cards: [${JSON.stringify(code)}, ${JSON.stringify(other)}].map(c => Boolean(document.getElementById("card-" + c))),
    queueRead: offlineOutboxCache.length, toast: document.getElementById("toast").textContent.trim(),
  })`);
  const readOnly = { label: "Offline: read only", composer: [true, "", "Offline: read only"], docks: 0, reply: false, ask: false, snooze: false, conflict: false, cards: [true, true], queueRead: 0 };
  const first = await page();
  assert.match(first.strip, /^Offline: read only · deck from (just now|\S+ ago)$/, "the strip names no queued action and no conflict");
  assert.deepEqual({ ...first, strip: 0, toast: 0 }, { ...readOnly, strip: 0, toast: 0 }, "both cards are there to read: the queue was not read, so it hides neither");

  // Real taps, each on the control itself. Every one answers "Offline: read only" and does nothing else.
  const controls = {
    "Reply": `#card-${code} [data-reply-code]`,
    "a decision": `#card-${code} :is(.btn-approve, .opt-btn, .btn-notice-ack, .btn-action-done)`,
    "Snooze": `#card-${code} :is(.btn-snooze, .btn-reply-icon)`,
    "Ask agent to close": `#deck .btn-alert-closeout`,
    "Reply on the card with a queued action": `#card-${other} [data-reply-code]`,
  };
  for (const [what, selector] of Object.entries(controls)) {
    await b.evaluate(`document.getElementById("toast").textContent = ""`);
    await b.tap(selector);
    const now = await page();
    assert.equal(now.toast, "Offline: read only", `${what}: the tap says why`);
    assert.deepEqual({ ...now, strip: 0, toast: 0 }, { ...readOnly, strip: 0, toast: 0 }, what);
    assert.equal(await b.evaluate(`Boolean(document.querySelector(".detail-page.open"))`), false, `${what}: the tap did not fall through to the card`);
  }
  // The Home composer takes neither focus nor keys.
  await b.tap("#dumpInput");
  await b.cdp("Input.insertText", { text: "typed with no network" });
  await b.tap("#dumpBtn");
  // The card itself still opens, to be read: no conflict label, message or Discard, and Ask opens nothing.
  await b.tap(`#card-${code} :is(h2, .age)`);
  await b.until(`Boolean(document.querySelector(".detail-page.open"))`, "the card to open in Detail");
  for (const [what, selector] of Object.entries({ "Ask": `.detail-page.open [data-ctx-kind="card"]`, "a Detail action": `.detail-page.open #detailActions button`, "Snooze in Detail": `.detail-page.open .nav-snooze` })) {
    await sleep(3000); // the last toast lies over Detail's top bar until it leaves
    if (what === "Ask") await b.shot("offline-read-only-detail.png");
    await b.evaluate(`document.getElementById("toast").textContent = ""`);
    await b.tap(selector);
    const now = await page();
    assert.equal(now.toast, "Offline: read only", `${what}: the tap says why`);
    assert.deepEqual({ ...now, strip: 0, toast: 0 }, { ...readOnly, strip: 0, toast: 0 }, what);
  }
  await b.evaluate(`closeDetail()`);
  assert.deepEqual(await stored(), asLeft, "every record is as it was");
  assert.deepEqual(writes(), [], "and nothing was sent");

  // The network returns: the same page asks Steer, is confirmed, and is the app again.
  await b.evaluate(`window.fetch = window.__fetch; 0`);
  await b.offline(false);
  await b.until(`!document.documentElement.hasAttribute("data-read-only") && document.getElementById("dumpInput").value === ${JSON.stringify(DRAFT)}`, "the confirmed page, draft restored");
  await b.until(`(async () => (await idbListOutbox()).every(r => r.status !== "queued"))()`, "the queue to be sent");
  await sleep(1500);
  const sent = writes();
  assert.deepEqual(sent.map(([p, key, body]) => [p, key, JSON.parse(body)]), [["/api/snooze", KEY, queued.payload]], "sent once, as queued");
  assert.match(await b.evaluate(`document.getElementById("offlineStrip").textContent`), /needs review/, "the conflict is shown to the confirmed page");
  await b.tap(`#card-${code} [data-reply-code]`);
  await b.until(`Boolean(replyDock && replyDock.dock.querySelector("textarea"))`, "the reply dock to open");
  assert.equal(await b.evaluate(`replyDock.dock.querySelector("textarea").value`), REPLY, "with the draft this tab had kept");
  await b.evaluate(`closeReplyDock()`);
  await b.tap(`#card-${code} :is(h2, .age)`);
  await b.until(`Boolean(document.querySelector(".detail-page.open #detailOfflineConflict"))`, "the conflict in Detail, with its Discard");
  assert.deepEqual((await stored()).rows, [conflict]);
  assert.deepEqual(b.documents, [{ status: 200, fromWorker: true }], "the same page throughout");
});

for (const linked of [false, true]) test(`Home restores an ambiguous send after reopen and the desk commits only one dump (${linked ? "link" : "text"})`, { skip, timeout: 120000 }, async t => {
  const b = await launch(t);
  await b.openSignedIn();
  const owner = await b.evaluate("WORKSPACE_LIST.find(w => w.id !== selectedDumpOwner).id");
  const original = await b.evaluate(`(async () => {
    selectedDumpOwner = ${JSON.stringify(owner)};
    dumpOwnerUserSet = true;
    dumpInput.value = "Please review the launch plan";
    if (${linked}) dumpLinks = ["https://example.org/plan"];
    syncComposer();
    const send = fetch;
    let receipt;
    window.fetch = async (...args) => {
      const res = await send(...args);
      if (args[0] !== "/api/dump") return res;
      receipt = await res.json();
      return new Response('{"status":"routed"}');
    };
    await submitDump();
    return [receipt, dumpInput.value];
  })()`);
  assert.equal(original[0].status, "routed");
  assert.equal(original[1], "Please review the launch plan");
  const doc = await b.docNumber();
  await b.cdp("Page.reload");
  await b.until(`Number(sessionStorage.getItem("d441_doc")) > ${doc} && steerOpenConfirmed && !document.documentElement.classList.contains("is-booting")`, "confirmed reopen");
  const dumps = () => b.posts().filter(([p]) => p === "/api/dump");
  assert.equal(dumps().length, 1, "only an explicit retry can send the draft");
  assert.deepEqual(await b.evaluate("[selectedDumpOwner, dumpInput.value]"), [owner, original[1]]);
  if (linked) {
    const warning = await b.evaluate(`(async () => {
      let warning;
      window.confirm = message => { warning = message; return false; };
      await submitDump();
      return warning;
    })()`);
    assert.equal(dumps().length, 1, "a missing link never silently becomes a second delivery");
    assert.match(warning, /link/i);
    await b.evaluate('dumpLinks = ["https://example.org/plan"]; syncComposer()');
  }
  const retry = await b.evaluate(`(async () => {
    const send = fetch;
    let receipt;
    window.fetch = async (...args) => {
      const res = await send(...args);
      if (args[0] === "/api/dump") receipt = await res.clone().json();
      return res;
    };
    await submitDump();
    return [receipt, dumpInput.value];
  })()`);
  assert.equal(dumps().length, 2);
  assert.ok(dumps()[0][1]);
  assert.equal(dumps()[1][1], dumps()[0][1]);
  assert.deepEqual([retry[0].rowid, retry[0].routes, retry[1]], [original[0].rowid, original[0].routes, ""]);
});

test("Identical Auto messages share a real clarification card through Home and replay", { skip, timeout: 120000 }, async t => {
  const b = await launch(t);
  await b.openSignedIn();
  const result = await b.evaluate(`(async () => {
    const send = fetch, receipts = [], drafts = [];
    window.fetch = async (...args) => {
      const res = await send(...args);
      if (args[0] === "/api/dump") receipts.push(await res.clone().json());
      return res;
    };
    const text = "Who handles the launch checklist?";
    for (let n = 0; n < 2; n++) {
      selectedDumpOwner = null;
      dumpOwnerUserSet = true;
      dumpInput.value = text;
      syncComposer();
      await submitDump();
      drafts.push(dumpInput.value);
    }
    for (const payload of [{text}, {text:"Check the next step",owner:WORKSPACE_LIST[0].id}])
      await queueOfflineAction({ endpoint: "/api/dump", payload });
    const result = await drainOfflineOutbox();
    return {receipts, drafts, result, left:(await idbListOutbox()).length};
  })()`);
  assert.deepEqual(result.drafts, ["", ""]);
  assert.equal(result.result.sent, 2);
  assert.equal(result.left, 0);
  const replies = result.receipts.slice(0, 3);
  assert.equal(new Set(replies.map(r=>r.rowid)).size, 3);
  assert.ok(replies.every(r => r.status === "needs_clarify" && r.clarify_code && r.clarify_code === replies[0].clarify_code));
  assert.equal(result.receipts[3].status, "routed");

  // Reproduce the older server's stored response for the coalesced message.
  // Replaying the key must read this row, even on a server that now returns the code.
  const [, key, body] = b.posts().filter(([p]) => p === "/api/dump")[1];
  const old = spawnSync("python3", ["-c", `
import json, sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    row = db.execute("SELECT response_json FROM client_idempotency WHERE idempotency_key=?", (sys.argv[2],)).fetchone()
    receipt = json.loads(row[0])
    receipt.pop("clarify_code")
    db.execute("UPDATE client_idempotency SET response_json=? WHERE idempotency_key=?", (json.dumps(receipt), sys.argv[2]))
`, b.gate("deck.db"), key], { encoding:"utf8" });
  assert.equal(old.status, 0, old.stderr);
  const upgrade = await b.evaluate(`(async () => {
    await queueOfflineAction({ endpoint:"/api/dump", payload:${body}, idempotency_key:${JSON.stringify(key)} });
    await queueOfflineAction({ endpoint:"/api/dump", payload:{text:"Review the next build",owner:WORKSPACE_LIST[0].id} });
    const drained = await drainOfflineOutbox();
    return [drained, await idbListOutbox()];
  })()`);
  assert.equal(upgrade[0].sent, 1);
  assert.equal(upgrade[0].conflicts, 1);
  assert.equal(upgrade[1].length, 1);
  assert.equal(upgrade[1][0].status, "conflict");
  assert.equal(upgrade[1][0].idempotency_key, key);
  assert.match(upgrade[1][0].conflict_message, /check/i);
});

test("Restore opens the original context for review and only explicit Send posts the reference", { skip, timeout: 120000 }, async t => {
  const b = await launch(t);
  await b.openSignedIn();
  const ref = {kind:"tile", id:"swap"};
  const owner = await b.evaluate(`(async () => {
    const owner = WORKSPACE_LIST[0].id;
    await idbAddOutbox({ status:"conflict", endpoint:"/api/dump", conflict_message:"Check History before resending.",
      payload:{text:"Review the chart",owner,context_ref:${JSON.stringify(ref)},links:["https://example.org/plan"]} });
    await refreshOfflineOutboxCache();
    return owner;
  })()`);
  await b.tap(".offline-conflict-btn.is-inspect");
  const dumps = () => b.posts().filter(([p]) => p === "/api/dump");
  assert.equal(dumps().length, 0);
  assert.deepEqual(await b.evaluate('[ctxComposer?.owner, ctxComposer?.ref, ctxComposer?.dock.querySelector("textarea").value, dumpInput.value]'),
    [owner, ref, "Review the chart", ""]);
  await b.shot("restore-context.png");
  const ambiguous = await b.evaluate(`(async () => {
    const send = fetch;
    let key;
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      key = args[1].headers["X-Idempotency-Key"];
      return new Response('{"status":"routed"}');
    };
    await submitContextComposer();
    window.fetch = send;
    return [key, ctxComposer?.dock.querySelector("textarea").value, ctxComposer?.files.links];
  })()`);
  assert.ok(ambiguous[0]);
  assert.deepEqual(ambiguous.slice(1), ["Review the chart", ["https://example.org/plan"]]);
  assert.equal(dumps().length, 0);
  await b.tap(".ctx-dock .send-circle");
  assert.equal(dumps().length, 1);
  assert.equal(dumps()[0][1], ambiguous[0]);
  await b.until("ctxComposer === null", "the real receipt to close the restored dock");
  const body = JSON.parse(dumps()[0][2]);
  assert.deepEqual([body.context_ref, body.owner, body.text, body.links], [ref, owner, "Review the chart", ["https://example.org/plan"]]);
});

// Tap Restore draft until the review dock holds the copy. A reload reopens the last view, System › Live, over
// the Home strip, so the tap would land on a Live tile: go back Home first, as the operator would.
async function restoreReview(b) {
  const restored = 'ctxComposer?.dock.querySelector("textarea").value === "Review the chart"';
  for (let i = 0; i < 4 && !(await b.evaluate(restored)); i++) {
    // The last view can reopen while the page hydrates, so every poll closes what is open.
    await b.until(`(() => {
      if (ctxComposer) closeContextComposer();
      if (document.querySelector("#sysPage.open")) closeSystemPage();
      else if (document.querySelector(".detail-page.open")) closeDetail();
      return Boolean(document.querySelector(".offline-conflict-btn.is-inspect")) && !document.querySelector(".detail-page.open");
    })()`, "Restore draft on Home");
    await b.tap(".offline-conflict-btn.is-inspect");
    for (let end = Date.now() + 3000; Date.now() < end && !(await b.evaluate(restored));) await sleep(50);
  }
  await b.until(restored, "restored context");
}

async function openReviewedContext(t) {
  const b = await launch(t);
  await b.openSignedIn();
  await b.evaluate(`(async () => {
    const owner = WORKSPACE_LIST[0].id;
    await idbAddOutbox({ status:"conflict", endpoint:"/api/dump", dispatch_session:confirmedSession(),
      payload:{text:"Review the chart",owner,context_ref:{kind:"tile",id:"swap"},links:["https://example.org/plan"]} });
    await refreshOfflineOutboxCache();
  })()`);
  await restoreReview(b);
  return b;
}

test("A reviewed context persists the key before dispatch and reuses it after a committed POST and reload", {skip, timeout:120000}, async t => {
  const b = await openReviewedContext(t);
  const original = await b.evaluate(`(async () => {
    const send = fetch;
    let receipt, attempt, key;
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      key = args[1].headers["X-Idempotency-Key"];
      attempt = (await idbListOutbox())[0].review_attempt;
      receipt = await (await send(...args)).json();
      return new Response('{"status":"routed"}');
    };
    await submitContextComposer();
    return {receipt,attempt,key};
  })()`);
  assert.equal(original.receipt.status, "routed");
  const doc = await b.docNumber();
  await b.cdp("Page.reload");
  await b.until(`Number(sessionStorage.getItem("d441_doc")) > ${doc} && steerOpenConfirmed && document.querySelector(".offline-conflict-btn.is-inspect")`, "review row on reopen");
  assert.equal(b.posts().filter(([p])=>p==="/api/dump").length, 1);
  await restoreReview(b);
  const retry = await b.evaluate(`(async () => {
    const send = fetch;
    let receipt, attempt, key;
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      key = args[1].headers["X-Idempotency-Key"];
      attempt = (await idbListOutbox())[0].review_attempt;
      const response = await send(...args);
      receipt = await response.clone().json();
      return response;
    };
    await submitContextComposer();
    return {receipt,attempt,key};
  })()`);
  assert.equal(retry.receipt.rowid, original.receipt.rowid);
  assert.equal(retry.key, original.key);
  assert.equal(original.attempt.key, original.key);
  assert.ok(original.attempt.first > 0);
  assert.match(original.attempt.digest, /^[a-f0-9]{64}$/);
  assert.deepEqual(retry.attempt, original.attempt);
});

// The reviewed copy gains a second link, the desk commits it, and its answer is lost before a reload.
async function sendEditedReviewAmbiguously(t) {
  const b = await openReviewedContext(t);
  const first = await b.evaluate(`(async () => {
    ctxComposer.files.links.push("https://example.org/notes");
    ctxComposer.renderFiles();
    const send = fetch;
    let receipt, key;
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      key = args[1].headers["X-Idempotency-Key"];
      receipt = await (await send(...args)).json();
      return new Response('{"status":"routed"}');
    };
    await submitContextComposer();
    window.fetch = send;
    const row = (await idbListOutbox())[0];
    return {receipt, key, attempt: row.review_attempt, message: row.conflict_message};
  })()`);
  assert.ok(first.receipt.rowid < 0, "the desk committed the edited copy");
  assert.equal(first.attempt.key, first.key);
  assert.deepEqual([first.attempt.text, first.attempt.links, first.attempt.files],
    ["Review the chart", ["https://example.org/plan", "https://example.org/notes"], 0]);
  assert.match(first.message, /not confirmed/i);
  const doc = await b.docNumber();
  await b.cdp("Page.reload");
  await b.until(`Number(sessionStorage.getItem("d441_doc")) > ${doc} && steerOpenConfirmed && document.querySelector(".offline-conflict-btn.is-inspect")`, "review row on reopen");
  assert.match(await b.evaluate(`document.getElementById("offlineStrip").textContent`), /not confirmed/i, "an unresolved attempt says so");
  await restoreReview(b);
  const dumps = () => b.posts().filter(([p]) => p === "/api/dump");
  assert.equal(dumps().length, 1);
  return { b, first, dumps };
}

const REVIEW_SEND = `(async () => {
  const send = fetch;
  let receipt = null, key = null, asked = 0;
  window.confirm = () => { asked += 1; return window.__answer; };
  window.fetch = async (...args) => {
    if (args[0] !== "/api/dump") return send(...args);
    key = args[1].headers["X-Idempotency-Key"];
    const response = await send(...args);
    receipt = await response.clone().json();
    return response;
  };
  await submitContextComposer();
  window.fetch = send;
  const rows = await idbListOutbox();
  return {receipt, key, asked, rows, open: Boolean(ctxComposer),
    text: ctxComposer?.dock.querySelector("textarea").value, links: ctxComposer?.files.links.slice()};
})()`;

test("Restore brings back the attempted copy, and an unchanged Send reuses its key and settles the row", {skip, timeout:120000}, async t => {
  const { b, first, dumps } = await sendEditedReviewAmbiguously(t);
  assert.deepEqual(await b.evaluate("ctxComposer.files.links"), ["https://example.org/plan", "https://example.org/notes"]);
  const retry = await b.evaluate(REVIEW_SEND);
  assert.equal(retry.asked, 0, "an exact copy needs no confirmation");
  assert.equal(dumps().length, 2);
  assert.equal(retry.key, first.key);
  assert.equal(retry.receipt.rowid, first.receipt.rowid, "one delivery");
  assert.deepEqual(retry.rows, [], "a confirmed send leaves no review row");
  assert.equal(retry.open, false);
  assert.equal(await b.evaluate(`document.querySelector(".offline-conflict-btn.is-inspect")`), null);
});

test("A changed copy after an ambiguous reviewed send asks first: Cancel sends nothing, Send as new posts once", {skip, timeout:120000}, async t => {
  const { b, first, dumps } = await sendEditedReviewAmbiguously(t);
  // The operator goes back to the one-link original the conflict row holds.
  await b.evaluate(`ctxComposer.files.links.splice(1); ctxComposer.renderFiles(); window.__answer = false;`);
  const cancelled = await b.evaluate(REVIEW_SEND);
  assert.equal(cancelled.asked, 1);
  assert.equal(cancelled.key, null);
  assert.equal(dumps().length, 1, "Cancel posts nothing");
  assert.equal(cancelled.rows.length, 1);
  assert.deepEqual(cancelled.rows[0].review_attempt, first.attempt, "the attempt is intact");
  assert.deepEqual([cancelled.open, cancelled.text, cancelled.links], [true, "Review the chart", ["https://example.org/plan"]]);
  await b.evaluate("window.__answer = true");
  const sent = await b.evaluate(REVIEW_SEND);
  assert.equal(sent.asked, 1);
  assert.equal(dumps().length, 2, "one deliberate new message");
  assert.notEqual(sent.key, first.key);
  assert.notEqual(sent.receipt.rowid, first.receipt.rowid);
  assert.deepEqual(JSON.parse(dumps()[1][2]).links, ["https://example.org/plan"]);
  assert.deepEqual(sent.rows, []);
  assert.equal(sent.open, false);
});

// A genuine receipt whose local cleanup aborts, then Undo. `keepKey` also stops the page from releasing the
// key, so only the desk's own answer can say the earlier message was cancelled.
async function undoAfterAbortedCleanup(t, { keepKey = false } = {}) {
  const b = await openReviewedContext(t);
  const sent = await b.evaluate(`(async () => {
    const del = IDBObjectStore.prototype.delete;
    IDBObjectStore.prototype.delete = function () { IDBObjectStore.prototype.delete = del; this.transaction.abort(); };
    const send = fetch;
    let receipt, key;
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      key = args[1].headers["X-Idempotency-Key"];
      const response = await send(...args);
      receipt = await response.clone().json();
      return response;
    };
    await submitContextComposer();
    window.fetch = send;
    const row = (await idbListOutbox())[0];
    return {receipt, key, open: Boolean(ctxComposer), attempt: row?.review_attempt, message: row?.conflict_message};
  })()`);
  assert.equal(sent.receipt.status, "routed");
  assert.equal(sent.open, false, "the genuine receipt closes the dock");
  assert.equal(sent.attempt.key, sent.key, "the aborted cleanup left the row and its key");
  assert.match(sent.message, /^Delivered/, "the row no longer claims the send is unconfirmed");
  if (keepKey) await b.evaluate("window.forgetUndoneAttempt = async () => {}");
  await b.tap("#toast .toast-undo");
  await b.until(`document.getElementById("toast").textContent.includes("cancelled")`, "the desk's Undo");
  const undone = await b.evaluate(`(async () => (await idbListOutbox())[0])()`);
  assert.equal(b.posts().filter(([p]) => p === "/api/dump/undo").length, 1);
  if (keepKey) assert.equal(undone.review_attempt.key, sent.key);
  else {
    assert.deepEqual(undone.review_attempt, { text: "Review the chart", links: ["https://example.org/plan"], files: 0 }, "Undo drops the key, keeps the copy");
    assert.equal(undone.conflict_message, "Undone. Nothing was delivered.");
  }
  const doc = await b.docNumber();
  await b.cdp("Page.reload");
  await b.until(`Number(sessionStorage.getItem("d441_doc")) > ${doc} && steerOpenConfirmed && document.querySelector(".offline-conflict-btn.is-inspect")`, "review row on reopen");
  await restoreReview(b);
  return { b, sent };
}

test("After an aborted cleanup and Undo, a reviewed resend is a real new delivery", {skip, timeout:120000}, async t => {
  const { b, sent } = await undoAfterAbortedCleanup(t);
  const again = await b.evaluate(REVIEW_SEND);
  const dumps = b.posts().filter(([p]) => p === "/api/dump");
  assert.equal(again.asked, 0);
  assert.equal(dumps.length, 2);
  assert.notEqual(again.key, sent.key, "the undone key is never reused");
  assert.equal(again.receipt.status, "routed");
  assert.notEqual(again.receipt.rowid, sent.receipt.rowid, "a new inbound row");
  assert.deepEqual([again.rows, again.open], [[], false]);
});

test("If the page kept the undone key, the desk reports the cancellation and the draft stays until a new Send", {skip, timeout:120000}, async t => {
  const { b, sent } = await undoAfterAbortedCleanup(t, { keepKey: true });
  const replay = await b.evaluate(REVIEW_SEND);
  assert.equal(replay.key, sent.key);
  assert.deepEqual([replay.receipt.status, replay.receipt.rowid], ["undone", sent.receipt.rowid]);
  assert.deepEqual([replay.open, replay.text, replay.links], [true, "Review the chart", ["https://example.org/plan"]], "draft kept");
  assert.match(await b.evaluate(`document.getElementById("toast").textContent`), /undone/i);
  assert.equal(replay.rows[0].review_attempt.key, undefined, "the cancellation releases the key");
  const fresh = await b.evaluate(REVIEW_SEND);
  const dumps = b.posts().filter(([p]) => p === "/api/dump");
  assert.equal(dumps.length, 3);
  assert.notEqual(fresh.key, sent.key);
  assert.equal(fresh.receipt.status, "routed");
  assert.notEqual(fresh.receipt.rowid, sent.receipt.rowid);
  assert.deepEqual([fresh.rows, fresh.open], [[], false]);
});

test("Settling a reviewed send keeps the row when the sign-in changes inside its transaction", {skip, timeout:120000}, async t => {
  const b = await openReviewedContext(t);
  const result = await b.evaluate(`(async () => {
    const get = IDBObjectStore.prototype.get, send = fetch;
    let armed = false, original = confirmedSession();
    IDBObjectStore.prototype.get = function (...args) {
      const request = get.apply(this, args);
      if (armed) { armed = false; IDBObjectStore.prototype.get = get; localStorage.setItem(STEER_SESSION_KEY, "abcdef0123456789"); }
      return request;
    };
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      const response = await send(...args);
      armed = true;
      return response;
    };
    await submitContextComposer();
    window.fetch = send;
    IDBObjectStore.prototype.get = get;
    const row = (await idbListOutbox())[0];
    const kept = {id: row?.id, key: row?.review_attempt?.key, session: row?.dispatch_session, original,
      open: Boolean(ctxComposer), review: Boolean(ctxComposer?.files.review)};
    localStorage.setItem(STEER_SESSION_KEY, original);
    return kept;
  })()`);
  assert.ok(result.id, "the original sign-in's row survives");
  assert.ok(result.key);
  assert.equal(result.session, result.original);
  assert.deepEqual([result.open, result.review], [true, true], "the dock keeps its review");
});

test("A status-only undone answer keeps the reviewed key, copy and draft, and the next Send is the same message", {skip, timeout:120000}, async t => {
  const { b, first, dumps } = await sendEditedReviewAmbiguously(t);
  const links = ["https://example.org/plan", "https://example.org/notes"];
  const partial = await b.evaluate(`(async () => {
    const send = fetch;
    let key;
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      key = args[1].headers["X-Idempotency-Key"];
      await send(...args);
      return new Response('{"status":"undone"}');
    };
    await submitContextComposer();
    window.fetch = send;
    const row = (await idbListOutbox())[0];
    return {key, attempt: row.review_attempt, message: row.conflict_message, open: Boolean(ctxComposer),
      text: ctxComposer?.dock.querySelector("textarea").value, links: ctxComposer?.files.links.slice(),
      toast: document.getElementById("toast").textContent};
  })()`);
  assert.equal(partial.key, first.key);
  assert.deepEqual(partial.attempt, first.attempt, "the key and deadline survive an incomplete cancellation");
  assert.match(partial.message, /not confirmed/i);
  assert.doesNotMatch(partial.toast, /undone/i);
  assert.deepEqual([partial.open, partial.text, partial.links], [true, "Review the chart", links]);
  const retry = await b.evaluate(REVIEW_SEND);
  assert.equal(retry.asked, 0);
  assert.equal(retry.key, first.key);
  assert.equal(retry.receipt.rowid, first.receipt.rowid, "no second inbound row");
  assert.deepEqual(dumps().map(([, key]) => key), [first.key, first.key, first.key]);
  assert.deepEqual([retry.rows, retry.open], [[], false]);
});

test("Home: a genuine cancellation of a withheld send keeps the draft, and only the next explicit Send delivers anew", {skip, timeout:120000}, async t => {
  const b = await launch(t);
  await b.openSignedIn();
  const owner = await b.evaluate("WORKSPACE_LIST.find(w => w.id !== selectedDumpOwner).id");
  const DRAFT = "Please review the launch plan";
  const SEND = `(async () => {
    const send = fetch;
    let receipt = null, key = null;
    window.fetch = async (...args) => {
      const res = await send(...args);
      if (args[0] !== "/api/dump") return res;
      key = args[1].headers["X-Idempotency-Key"];
      receipt = await res.clone().json();
      return window.__withhold ? new Response('{"status":"routed"}') : res;
    };
    await submitDump();
    window.fetch = send;
    return {receipt, key, draft: dumpInput.value, saved: localStorage.getItem(HOME_RETRY), toast: document.getElementById("toast").textContent};
  })()`;
  const sent = await b.evaluate(`selectedDumpOwner = ${JSON.stringify(owner)}; dumpOwnerUserSet = true;
    dumpInput.value = ${JSON.stringify(DRAFT)}; syncComposer(); window.__withhold = true; ${SEND}`);
  assert.equal(sent.receipt.status, "routed");
  assert.equal(sent.draft, DRAFT, "a withheld receipt keeps the draft");
  assert.equal(JSON.parse(sent.saved).key, sent.key);
  const undo = await b.evaluate(`(async () => (await fetch("/api/dump/undo", {method:"POST", headers:{"Content-Type":"application/json"},
    body: JSON.stringify({codes: ${JSON.stringify(sent.receipt.undo_codes)}, undo_token: ${JSON.stringify(sent.receipt.undo_token)}})})).json())()`);
  assert.equal(undo.undone, true, "the real Undo endpoint cancelled it");
  const dumps = () => b.posts().filter(([p]) => p === "/api/dump");
  const cancelled = await b.evaluate(`window.__withhold = false; ${SEND}`);
  assert.equal(cancelled.key, sent.key);
  assert.deepEqual([cancelled.receipt.status, cancelled.receipt.undone, cancelled.receipt.rowid, cancelled.receipt.routes],
    ["undone", true, sent.receipt.rowid, []]);
  assert.equal(cancelled.draft, DRAFT, "the draft stays open");
  assert.equal(cancelled.saved, null, "the cancelled key is released");
  assert.match(cancelled.toast, /undone/i);
  await sleep(800);
  assert.equal(dumps().length, 2, "a cancellation never sends by itself");
  const fresh = await b.evaluate(SEND);
  assert.equal(dumps().length, 3);
  assert.notEqual(fresh.key, sent.key);
  assert.equal(fresh.receipt.status, "routed");
  assert.notEqual(fresh.receipt.rowid, sent.receipt.rowid, "one real new delivery");
  assert.equal(fresh.draft, "");
});

test("Replay keeps a contextual note queued under its key and deadline through ambiguous answers, then the desk settles it once", {skip, timeout:120000}, async t => {
  const b = await launch(t);
  await b.openSignedIn();
  const result = await b.evaluate(`(async () => {
    const owner = WORKSPACE_LIST[0].id, send = fetch, ref = {kind:"tile",id:"swap"};
    const key = makeIdempotencyKey(), first = Date.now() - 60000;
    const real = [];
    let shape = null;
    // The desk always really answers; the page sees each ambiguous body instead, then the genuine one.
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      const receipt = await (await send(...args)).json();
      real.push([args[1].headers["X-Idempotency-Key"], receipt.rowid]);
      return new Response(JSON.stringify(shape ? shape(receipt) : receipt));
    };
    const settled = async () => { for (let i = 0; i < 100 && offlineDraining; i++) await new Promise(r => setTimeout(r, 30)); };
    await settled();
    const added = await idbAddOutbox({ status:"queued", endpoint:"/api/dump", created_at:first - 1000, first_dispatch_at:first,
      dispatch_session:confirmedSession(), idempotency_key:key, label:"Note",
      payload:{ text:"Review the chart", owner, context_ref:ref, delay_seconds:12 } });
    const seen = [];
    for (const make of [() => ({status:"routed"}), r => ({status:"routed",undone:true,rowid:r.rowid,routes:[]}),
        r => ({...r, undone:true}), () => ({status:"undone"}), r => ({...r, undone:null}),
        r => ({...r, undone:null, context_ref:{kind:"tile",id:"disk"}}), () => ({status:"held",undone:true}), () => ({status:"held",undone:null})]) {
      shape = make;
      await settled();
      await drainOfflineOutbox();
      await settled();
      const row = (await idbListOutbox()).find(x => x.id === added.id);
      seen.push([row?.status, row?.idempotency_key === key, row?.first_dispatch_at === first, row?.conflict_message || ""]);
    }
    shape = null;
    await settled();
    const out = await drainOfflineOutbox();
    await settled();
    window.fetch = send;
    return {seen, out, left: (await idbListOutbox()).length, real};
  })()`);
  for (const [status, sameKey, sameFirst, message] of result.seen) {
    assert.deepEqual([status, sameKey, sameFirst, message], ["queued", true, true, ""], "an ambiguous answer keeps the row queued under its key and deadline");
  }
  assert.equal(result.seen.length, 8);
  assert.equal(result.out.sent, 1, "the genuine answer settles it");
  assert.equal(result.left, 0);
  assert.equal(result.real.length, 9);
  assert.equal(new Set(result.real.map(([key]) => key)).size, 1, "one key throughout");
  assert.equal(new Set(result.real.map(([, rowid]) => rowid)).size, 1, "one inbound row: a single delivery");
  assert.ok(result.real[0][1] < 0);
  assert.equal(b.posts().filter(([p]) => p === "/api/dump").length, 9);
});

test("Auto replay keeps held and legacy clarification answers with a cancellation flag queued, then the desk settles it once", {skip, timeout:120000}, async t => {
  const b = await launch(t);
  await b.openSignedIn();
  const result = await b.evaluate(`(async () => {
    const send = fetch, key = makeIdempotencyKey(), first = Date.now() - 60000, real = [];
    let shape = null;
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      const receipt = await (await send(...args)).json();
      real.push([args[1].headers["X-Idempotency-Key"], receipt.rowid, receipt.status]);
      return new Response(JSON.stringify(shape ? shape(receipt) : receipt));
    };
    const settled = async () => { for (let i = 0; i < 100 && offlineDraining; i++) await new Promise(r => setTimeout(r, 30)); };
    await settled();
    const added = await idbAddOutbox({ status:"queued", endpoint:"/api/dump", created_at:first - 1000, first_dispatch_at:first,
      dispatch_session:confirmedSession(), idempotency_key:key, label:"Thought", payload:{ text:"Which team should take the swap?", delay_seconds:12 } });
    const legacy = r => ({status:"needs_clarify",route_method:"clarify",rowid:r.rowid,routes:[],confirm_required:[]});
    const seen = [];
    for (const make of [r => ({...legacy(r), undone:true}), r => ({...legacy(r), undone:null}), r => ({...r, undone:true}),
        r => ({...r, undone:null}), () => ({status:"held",undone:true}), () => ({status:"held",undone:null})]) {
      shape = make;
      await settled();
      await drainOfflineOutbox();
      await settled();
      const row = (await idbListOutbox()).find(x => x.id === added.id);
      seen.push([row?.status, row?.idempotency_key === key, row?.first_dispatch_at === first, row?.conflict_message || ""]);
    }
    shape = null;
    await settled();
    const out = await drainOfflineOutbox();
    await settled();
    window.fetch = send;
    return {seen, out, left: (await idbListOutbox()).length, real};
  })()`);
  assert.equal(result.seen.length, 6);
  for (const s of result.seen) assert.deepEqual(s, ["queued", true, true, ""], "a flagged answer keeps the row queued under its key and deadline");
  assert.equal(result.out.sent, 1);
  assert.equal(result.left, 0);
  assert.equal(result.real.length, 7);
  assert.equal(result.real[0][2], "needs_clarify");
  assert.equal(new Set(result.real.map(([key]) => key)).size, 1);
  assert.equal(new Set(result.real.map(([, rowid]) => rowid)).size, 1, "one inbound row");
});

test("Home and review keep the draft and key when held or routed answers carry a cancellation flag", {skip, timeout:120000}, async t => {
  const { b, first, dumps } = await sendEditedReviewAmbiguously(t);
  const review = await b.evaluate(`(async () => {
    const send = fetch, out = [];
    for (const shape of [r => ({...r, undone:null}), () => ({status:"held",undone:null}), () => ({status:"held",undone:true})]) {
      window.fetch = async (...args) => {
        if (args[0] !== "/api/dump") return send(...args);
        return new Response(JSON.stringify(shape(await (await send(...args)).json())));
      };
      await submitContextComposer();
      const row = (await idbListOutbox())[0];
      out.push([Boolean(ctxComposer), ctxComposer?.files.links.length, row?.review_attempt?.key, document.getElementById("toast").textContent]);
    }
    window.fetch = send;
    return out;
  })()`);
  for (const [open, links, key, toast] of review) {
    assert.deepEqual([open, links, key], [true, 2, first.key], "the reviewed draft and its key survive");
    assert.doesNotMatch(toast, /held|sent to|undone/i);
  }
  const retry = await b.evaluate(REVIEW_SEND);
  assert.equal(retry.key, first.key);
  assert.equal(retry.receipt.rowid, first.receipt.rowid, "still one inbound row");
  assert.deepEqual(retry.rows, []);
  assert.equal(new Set(dumps().map(([, key]) => key)).size, 1);

  const owner = await b.evaluate("WORKSPACE_LIST.find(w => w.id !== selectedDumpOwner).id");
  const home = await b.evaluate(`(async () => {
    selectedDumpOwner = ${JSON.stringify(owner)}; dumpOwnerUserSet = true;
    dumpInput.value = "Please review the launch plan"; syncComposer();
    const send = fetch, out = [];
    for (const shape of [r => ({...r, undone:null}), r => ({...r, undone:true}), () => ({status:"held",undone:null}), () => ({status:"held",undone:true})]) {
      let key, rowid;
      window.fetch = async (...args) => {
        if (args[0] !== "/api/dump") return send(...args);
        key = args[1].headers["X-Idempotency-Key"];
        const receipt = await (await send(...args)).json();
        rowid = receipt.rowid;
        return new Response(JSON.stringify(shape(receipt)));
      };
      await submitDump();
      out.push([key, rowid, dumpInput.value, JSON.parse(localStorage.getItem(HOME_RETRY) || "{}").key, document.getElementById("toast").textContent]);
    }
    window.fetch = send;
    return out;
  })()`);
  assert.equal(new Set(home.map(([key]) => key)).size, 1, "Home keeps one key");
  assert.equal(new Set(home.map(([, rowid]) => rowid)).size, 1, "one inbound row");
  for (const [key, , draft, saved, toast] of home) {
    assert.deepEqual([draft, saved], ["Please review the launch plan", key]);
    assert.match(toast, /not confirmed/i);
  }
});

test("A reviewed context belongs to the sign-in at Restore through the file wait and response", {skip, timeout:120000}, async t => {
  const b = await openReviewedContext(t);
  const result = await b.evaluate(`(async () => {
    const original = confirmedSession(), files = ctxComposer.files, send = fetch;
    const switchUser = () => localStorage.setItem(STEER_SESSION_KEY, "abcdef0123456789");
    let posts = 0, release;
    const receipt = {status:"routed",rowid:-4,context_ref:ctxComposer.ref,routes:[{action:"route",owner:ctxComposer.owner,code:"D5"}]};
    window.fetch = async (...args) => {
      if (args[0] !== "/api/dump") return send(...args);
      posts++;
      switchUser();
      return new Response(JSON.stringify(receipt));
    };
    files.pending = new Promise(resolve => {release=resolve;});
    const pending = submitContextComposer();
    switchUser();
    release();
    await pending;
    const afterWait = posts;
    localStorage.setItem(STEER_SESSION_KEY, original);
    if (ctxComposer) await submitContextComposer();
    return [afterWait, posts, ctxComposer?.dock.querySelector("textarea").value, files.links];
  })()`);
  assert.deepEqual(result, [0, 1, "Review the chart", ["https://example.org/plan"]]);
});

test("A photo selected after a reviewed Send keeps text and links, and the confirmed receipt settles the review", {skip, timeout:120000}, async t => {
  const b = await openReviewedContext(t);
  const result = await b.evaluate(`(async () => {
    const send = fetch, files = ctxComposer.files;
    let finish, started, encode, reading;
    const posted = new Promise(resolve => { started=resolve; });
    const picked = new Promise(resolve => { reading=resolve; });
    const receipt = {status:"routed",rowid:-4,context_ref:ctxComposer.ref,routes:[{action:"route",owner:ctxComposer.owner,code:"D5"}]};
    window.fetch = (...args) => args[0] !== "/api/dump" ? send(...args) :
      new Promise(resolve => { finish=()=>resolve(new Response(JSON.stringify(receipt))); started(); });
    encodeImageFile = () => new Promise(resolve => { encode=resolve; reading(); });
    const pending = submitContextComposer();
    await posted;
    const input = ctxComposer.dock.querySelector('input[type=file]');
    const transfer = new DataTransfer();
    transfer.items.add(new File(["x"],"later.png",{type:"image/png"}));
    input.files = transfer.files;
    input.dispatchEvent(new Event("change"));
    await picked;
    finish();
    await pending;
    const kept = [ctxComposer?.dock.querySelector("textarea").value, files.links.slice(), !!files.review];
    encode({size:1,mime:"image/png",data_b64:"eA==",previewUrl:""});
    await files.pending;
    return [...kept,files.attachments.length,(await idbListOutbox()).length];
  })()`);
  // The edits stay in the dock as a new message; the confirmed review row is gone.
  assert.deepEqual(result, ["Review the chart", ["https://example.org/plan"], false, 1, 0]);
});

test("A reviewed context stays local offline and on a failed review transaction", {skip, timeout:120000}, async t => {
  const b = await openReviewedContext(t);
  const result = await b.evaluate(`(async () => {
    const offline = isDeviceOffline;
    isDeviceOffline = () => true;
    await submitContextComposer();
    isDeviceOffline = offline;
    const put = IDBObjectStore.prototype.put;
    let aborted = false;
    IDBObjectStore.prototype.put = function(...args) {
      const req = put.apply(this,args);
      if (this.name === OFFLINE_STORE_OUTBOX) { this.transaction.abort(); aborted=true; }
      return req;
    };
    if (ctxComposer) await submitContextComposer();
    IDBObjectStore.prototype.put = put;
    return [aborted,ctxComposer?.dock.querySelector("textarea").value,(await idbListOutbox()).map(r=>r.status)];
  })()`);
  assert.deepEqual(result, [true, "Review the chart", ["conflict"]]);
  assert.equal(b.posts().filter(([p])=>p==="/api/dump").length, 0);
});
