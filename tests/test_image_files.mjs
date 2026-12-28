// Picking several photos and shrinking them before upload. The unit tests pin the rules against stubs; the last
// test picks real camera-sized JPEGs in headless Chrome on a 390px touch screen (skipped without Chrome).
//   STEER_IMAGE_SHOT_DIR=<dir>  save the screens it passes through
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import { spawnSteer } from "./helpers/steer_server.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = rel => fs.readFileSync(path.join(ROOT, rel), "utf8");
const MiB = 1024 * 1024;
const JPEG = "data:image/jpeg;base64,";

function load({ width = 4032, height = 3024, jpegBytes = 300 * 1024, decode = true } = {}) {
  const log = { bitmaps: [], canvases: [], toasts: [], reads: 0 };
  const ctx = vm.createContext({
    console, Set, Map, WeakMap, Promise, performance,
    URL: { createObjectURL: () => "blob:x", revokeObjectURL() {} },
    Image: class { set src(_) { queueMicrotask(() => this.onerror()); } },
    FileReader: class { readAsDataURL(f) { log.reads++; this.result = `data:${f.type};base64,b3JpZ2luYWw=`; queueMicrotask(() => this.onload()); } },
    createImageBitmap: async (file, opts) => {
      log.bitmaps.push(opts);
      if (!decode) throw new Error("cannot decode");
      return { width, height, close() { log.closed = (log.closed || 0) + 1; } };
    },
    document: {
      getElementById: () => null,
      createElement: () => {
        const c = { getContext: () => ({ fillRect() {}, drawImage() {} }), toDataURL: (type, q) => { log.canvases.push([c.width, c.height, type, q]); return JPEG + "A".repeat(Math.ceil(jpegBytes / 0.75)); } };
        return c;
      },
    },
  });
  for (const f of ["image_files.js", "ui_helpers.js"]) vm.runInContext(read(`static/js/${f}`), ctx, { filename: f });
  ctx.toast = m => log.toasts.push(m);
  return { ctx, log };
}
const photo = (n, size = 5 * MiB, type = "image/jpeg") => ({ name: `IMG_${n}.${type.split("/")[1].replace("jpeg", "JPG")}`, size, type });

test("a camera photo goes up as an upright JPEG no longer than 1600px; a screenshot keeps 2048px", async () => {
  const { ctx, log } = load();
  const enc = await ctx.encodeImageFile(photo(1));
  assert.deepEqual([enc.mime, enc.ext], ["image/jpeg", ".jpg"]);
  assert.ok(enc.size < 310 * 1024, `${enc.size} bytes`);
  assert.equal(enc.previewUrl, JPEG + enc.data_b64);
  assert.deepEqual({ ...log.bitmaps[0] }, { imageOrientation: "from-image" });
  await ctx.encodeImageFile(photo(2, 5 * MiB, "image/png"));
  assert.deepEqual(log.canvases, [[1600, 1200, "image/jpeg", 0.82], [2048, 1536, "image/jpeg", 0.82]]);
  assert.equal(log.closed, 2, "each decoded photo is released");
});

test("the original is sent when it is small, a GIF or SVG, no bigger than the JPEG, or cannot be decoded", async () => {
  const { ctx, log } = load();
  assert.equal(await ctx.shrinkImageFile(photo(1, 450 * 1024)), "");
  for (const type of ["image/gif", "image/svg+xml"]) assert.equal(await ctx.shrinkImageFile({ name: "x", size: 5 * MiB, type }, { web: false }), "");
  assert.equal(log.bitmaps.length, 0, "none of those is even decoded");
  assert.equal(await load({ jpegBytes: 700 * 1024 }).ctx.shrinkImageFile(photo(1, 600 * 1024)), "");
  const broken = load({ decode: false });
  const enc = await broken.ctx.encodeImageFile(photo(1));
  assert.deepEqual([enc.mime, enc.data_b64, enc.size, enc.ext], ["image/jpeg", "b3JpZ2luYWw=", 5 * MiB, null]);
});

test("several photos in one pick all attach, a later pick adds to them, and limits count what is sent", async () => {
  const { ctx, log } = load();
  const list = [];
  assert.equal(await ctx.readDumpFiles([photo(1, 14 * MiB), photo(2, 14 * MiB), photo(3, 14 * MiB)], list), 3);
  assert.deepEqual(log.toasts, [], "14 MiB camera photos are shrunk before the 10 and 20 MiB limits are applied");
  assert.equal(await ctx.readDumpFiles([photo(4), photo(5)], list), 1);
  assert.deepEqual(list.map(a => a.name), ["IMG_1.JPG", "IMG_2.JPG", "IMG_3.JPG", "IMG_4.JPG"]);
  assert.deepEqual(log.toasts, ["Max 4 attachments per message"]);
  const broken = load({ decode: false }), none = [];
  assert.equal(await broken.ctx.readDumpFiles([photo(1, 14 * MiB), photo(2, 1 * MiB)], none), 1, "one bad photo does not stop the rest");
  assert.equal(broken.log.reads, 1, "a photo over the limit is never read into memory");
  assert.match(broken.log.toasts[0], /IMG_1\.JPG exceeds 10 MiB/);
});

test("a mouse, or a browser without popovers, opens the one picker for everything", () => {
  const { ctx } = load();
  let clicks = 0;
  const input = { accept: "image/*,.pdf", dataset: {}, click: () => clicks++ };
  ctx.matchMedia = () => ({ matches: false });
  ctx.openAttachPicker(input, { showPopover() {} });
  ctx.matchMedia = () => ({ matches: true });
  ctx.openAttachPicker(input, {});
  assert.deepEqual([clicks, input.accept], [2, "image/*,.pdf"]);
  for (const f of ["static/index.html", "static/js/ui_helpers.js", "static/js/reply_dock.js"]) assert.match(read(f), /openAttachPicker\(/, f);
});

const CHROME = [process.env.STEER_CHROME, "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"].find(c => c && fs.existsSync(c));
const line = (child, stream, re) => new Promise((resolve, reject) => {
  let buf = "";
  child[stream].on("data", d => { const m = (buf += d).match(re); if (m) resolve(m); });
  child.on("exit", code => reject(new Error(`exited ${code}: ${buf.slice(-400)}`)));
});
// An EXIF block saying "rotate 90° clockwise to show", as a phone held upright writes it.
const EXIF_ROTATE = Buffer.from("ffe1002245786966000049492a0008000000010012010300010000000600000000000000", "hex");

test("on a phone screen: + asks Photos or Files, three camera photos attach at once, and the Mix picker outlives a poll",
  { timeout: 90000, skip: !CHROME ? "no Chrome" : typeof WebSocket !== "function" ? "Node 22+ needed" : false }, async t => {
    const work = fs.mkdtempSync(path.join(os.tmpdir(), "steer-images-"));
    const kids = [];
    t.after(async () => {
      for (const k of kids) k.kill("SIGTERM");
      await new Promise(r => setTimeout(r, 300));
      fs.rmSync(work, { recursive: true, force: true });
    });
    const port = 20000 + (process.pid % 20000);
    const server = spawnSteer(["deck_pwa.py", "--demo", "--host", "127.0.0.1", "--port", String(port)], ROOT, work);
    const chrome = spawn(CHROME, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${work}/chrome`, "--no-first-run",
      "--password-store=basic", "--disable-background-networking", "--disable-gpu", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
    kids.push(server, chrome);
    const [[, wsUrl]] = await Promise.all([line(chrome, "stderr", /DevTools listening on (ws:\S+)/), line(server, "stdout", /Steer demo ready/)]);
    const ws = new WebSocket(wsUrl), waiting = new Map(), errors = [];
    let seq = 0, sessionId;
    await new Promise(r => ws.addEventListener("open", r, { once: true }));
    t.after(() => ws.close());
    ws.addEventListener("message", ev => {
      const m = JSON.parse(ev.data);
      if (m.method === "Runtime.exceptionThrown") errors.push(m.params.exceptionDetails.exception?.description);
      const w = waiting.get(m.id);
      if (w) m.error ? w[1](new Error(m.error.message)) : w[0](m.result);
    });
    const cdp = (method, params = {}) => new Promise((...w) => { waiting.set(++seq, w); ws.send(JSON.stringify({ id: seq, method, params, sessionId })); });
    const run = async expression => {
      const r = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true, userGesture: true });
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description);
      return r.result.value;
    };
    const until = async (expr, what) => {
      for (let i = 0; i < 400; i++) { if (await run(expr).catch(() => false)) return; await new Promise(r => setTimeout(r, 50)); }
      throw new Error(`timed out: ${what}`);
    };
    const shot = async name => {
      if (!process.env.STEER_IMAGE_SHOT_DIR) return;
      fs.writeFileSync(path.join(process.env.STEER_IMAGE_SHOT_DIR, `${name}.png`), Buffer.from((await cdp("Page.captureScreenshot")).data, "base64"));
    };
    const { targetId } = await cdp("Target.createTarget", { url: "about:blank" });
    ({ sessionId } = await cdp("Target.attachToTarget", { targetId, flatten: true }));
    await cdp("Runtime.enable");
    await cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    await cdp("Emulation.setTouchEmulationEnabled", { enabled: true });
    await cdp("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }] });
    await cdp("Page.navigate", { url: `http://127.0.0.1:${port}/?demo_theme=dither` });
    await until(`steerOpenConfirmed && !document.getElementById("composer").inert`, "the demo deck");
    assert.equal(await run(`matchMedia("(pointer: coarse)").matches`), true);

    // Four 12 MP camera photos: a dusk scene with sensor grain, red across the top once shown upright.
    const b64 = await run(`(() => { const c = document.createElement("canvas"); c.width = 4032; c.height = 3024; const x = c.getContext("2d");
      const g = x.createLinearGradient(0, 0, 4032, 0); g.addColorStop(0, "#f00"); g.addColorStop(.12, "#c4562f"); g.addColorStop(.6, "#3a3a6a"); g.addColorStop(1, "#101820");
      x.fillStyle = g; x.fillRect(0, 0, 4032, 3024);
      const n = document.createElement("canvas"); n.width = n.height = 512; const d = n.getContext("2d").createImageData(512, 512);
      for (let i = 0; i < d.data.length; i += 4) { d.data[i] = d.data[i + 1] = d.data[i + 2] = Math.random() * 255; d.data[i + 3] = 34; }
      n.getContext("2d").putImageData(d, 0, 0); x.fillStyle = x.createPattern(n, "repeat"); x.fillRect(200, 0, 3832, 3024);
      return c.toDataURL("image/jpeg", 0.95).split(",")[1]; })()`);
    const raw = Buffer.from(b64, "base64"), bytes = Buffer.concat([raw.subarray(0, 2), EXIF_ROTATE, raw.subarray(2)]);
    assert.ok(bytes.length > 2 * MiB, `a camera-sized original (${bytes.length})`);
    const files = [1, 2, 3, 4].map(n => { const f = path.join(work, `IMG_000${n}.JPG`); fs.writeFileSync(f, bytes); return f; });
    const input = async id => (await cdp("Runtime.evaluate", { expression: `document.getElementById(${JSON.stringify(id)})` })).result.objectId;
    const pick = (objectId, list) => cdp("DOM.setFileInputFiles", { files: list, objectId });

    // + → Photos: a plain image picker. + → Files: the documents.
    await run(`window.__opened = []; HTMLInputElement.prototype.click = function () { __opened.push([this.id, this.accept, this.multiple]); }`);
    const plus = await run(`(() => { const r = document.getElementById("attachBtn").getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`);
    const tapPlus = async () => { for (const type of ["touchStart", "touchEnd"]) await cdp("Input.dispatchTouchEvent", { type, touchPoints: type === "touchStart" ? [{ x: plus[0], y: plus[1] }] : [] }); };
    await tapPlus();
    await until(`document.querySelector(".attach-menu:popover-open")`, "the menu");
    const menu = await run(`(() => { const r = document.querySelector(".attach-menu").getBoundingClientRect(), p = document.getElementById("attachBtn").getBoundingClientRect();
      return { inside: r.left >= 0 && r.top >= 0 && r.right <= innerWidth, above: r.bottom <= p.top, tall: [...document.querySelectorAll(".attach-menu button")].every(b => b.offsetHeight >= 44) }; })()`);
    assert.deepEqual(menu, { inside: true, above: true, tall: true });
    await shot("attach-menu-390");
    await run(`document.querySelector('[data-attach="photos"]').click()`);
    await until(`!document.querySelector(".attach-menu")`, "the first menu is gone"); // else "files" is still its button
    await run(`openAttachPicker(document.getElementById("dumpFileInput"), document.getElementById("composerDock"))`);
    await run(`document.querySelector('[data-attach="files"]').click()`);
    const [photos, docs] = await run(`__opened.filter(o => o[0] === "dumpFileInput")`);
    assert.deepEqual(photos, ["dumpFileInput", "image/*", true]);
    assert.ok(docs[2] && docs[1].startsWith(".md,") && docs[1].includes(".pdf") && !docs[1].includes("image"), docs[1]);
    await until(`!document.querySelector(".attach-menu")`, "the menu is gone");

    // Three at once, then one more: four, in order, small and upright.
    const home = await input("dumpFileInput");
    await pick(home, files.slice(0, 3));
    await until(`dumpAttachments.length === 3`, "three photos attached from one pick");
    await pick(home, files.slice(3));
    await until(`dumpAttachments.length === 4`, "the second pick adds to the first");
    const sent = await run(`Promise.all(dumpAttachments.map(async a => { const i = new Image(); i.src = a.previewUrl; await i.decode();
      const c = document.createElement("canvas"); c.width = i.width; c.height = i.height; const x = c.getContext("2d"); x.drawImage(i, 0, 0);
      return { name: a.name, w: i.width, h: i.height, size: a.size, top: [...x.getImageData(600, 4, 1, 1).data].slice(0, 3) }; }))`);
    assert.deepEqual(sent.map(s => s.name), ["IMG_0001.JPG", "IMG_0002.JPG", "IMG_0003.JPG", "IMG_0004.JPG"]);
    for (const s of sent) {
      assert.deepEqual([s.w, s.h], [1200, 1600], "turned upright");
      assert.ok(s.top[0] > 180 && s.top[1] < 80 && s.top[2] < 80, `the red edge is on top: ${s.top}`);
      assert.ok(s.size < bytes.length / 3, `${bytes.length} → ${s.size}`);
    }
    await shot("composer-four-photos-390");
    t.diagnostic(`composer photo: ${bytes.length} → ${sent[0].size} bytes`);

    // The Mix sheet: a poll redraws it while the photo picker is open; the photos picked then still arrive.
    await run(`dumpAttachments.length = 0; renderDumpAttachments(); openMixSheet()`);
    const mix = await input("mixPhotoInput"), before = await run(`mixPhotos.length`);
    await run(`window.__posts = []; { const f = fetch; window.fetch = (u, o) => { if (u === "/api/photos") __posts.push(o.body.length); return f(u, o); }; } loadState(true)`);
    const live = await cdp("Runtime.callFunctionOn", { objectId: mix, functionDeclaration: "function () { return this.isConnected; }", returnByValue: true });
    assert.equal(live.result.value, true, "the open picker's input is still on the page after a poll");
    await pick(mix, files.slice(0, 3));
    await until(`!mixPhotoUploading && mixPhotos.length === ${before + 3}`, "three photos added to the library");
    const posts = await run(`__posts`);
    assert.ok(posts.length === 3 && posts.every(n => n < bytes.length / 2), `small uploads: ${posts}`);
    await until(`[...document.querySelectorAll(".mix-photo-thumb")].slice(0, 3).every(i => i.complete && i.naturalWidth)`, "tiles");
    await run(`document.getElementById("mixPhotosSec").scrollIntoView()`);
    await shot("mix-sheet-390");

    // The cleared board shows the small preview, not the stored photo.
    await run(`closeMixSheet(); allItems = []; queueZeroMix = { balance: 0, news: 0, photos: 100 }; currentMixPhotoId = mixPhotos[0].id; loadState(true)`);
    const card = await run(`(async () => { loadState = async () => {}; const id = mixPhotos[0].id; currentMixPhotoId = id;
      document.getElementById("deck").innerHTML = renderMixPhotoCardHtml(mixPhotos[0]); const i = document.querySelector(".qz-photo-img"); await i.decode();
      const size = async u => { const r = await fetch(u); return [r.headers.get("X-Steer-Media-Variant"), (await r.blob()).size]; };
      return { src: i.getAttribute("src") === "/api/photos/" + id + "?v=preview", w: i.naturalWidth, small: await size(i.src), full: await size("/api/photos/" + id) }; })()`);
    assert.equal(card.src, true);
    if (card.small[0] === "preview") { // Pillow with WebP is optional
      assert.equal(card.w, 780);
      assert.ok(card.small[1] < card.full[1] / 2, JSON.stringify(card));
    }
    t.diagnostic(`cleared board: ${JSON.stringify(card)}`);
    await run(`window.scrollTo(0, 0)`);
    await shot("cleared-board-photo-390");
    assert.deepEqual(errors, []);
  });
