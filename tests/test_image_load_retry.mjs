// D511: an attached visual loads calmly. A failed request (desk-deck restarting for a deploy) retries
// quietly and then shows the image; a persistent failure ends in "Tap to retry", never the broken-image box.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(import.meta.dirname, "..");
const read = rel => fs.readFileSync(path.join(ROOT, rel), "utf8");

function makeEl(tag) {
  const listeners = new Map();
  const el = {
    tagName: tag, attrs: {}, children: [], parentNode: null, isConnected: true, textContent: "",
    complete: false, naturalWidth: 0, srcSets: 0,
    setAttribute(k, v) { this.attrs[k] = String(v); if (k === "src") this.srcSets++; },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (listeners.get(type) || listeners.set(type, []).get(type)).push(fn); },
    fire(type, ev = {}) { for (const fn of listeners.get(type) || []) fn({ stopPropagation() {}, ...ev }); },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
  };
  return el;
}

function setup() {
  const timers = [];
  const doc = makeEl("#document");
  doc.visibilityState = "visible";
  doc.createElement = tag => makeEl(tag);
  const win = makeEl("#window");
  const ctx = {
    document: doc, window: win, console,
    setTimeout(fn, ms) { timers.push({ fn, ms, live: true }); return timers.length; },
    clearTimeout(id) { if (id && timers[id - 1]) timers[id - 1].live = false; },
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/primitives.js"), ctx, { filename: "primitives.js" });
  const host = makeEl("div");
  const img = makeEl("img");
  img.setAttribute("src", "/media/42/0");
  img.srcSets = 0;
  host.appendChild(img);
  const runNextTimer = () => {
    const t = timers.find(x => x.live);
    assert.ok(t, "a retry is scheduled");
    t.live = false;
    t.fn();
    return t.ms;
  };
  const pending = () => timers.filter(x => x.live).length;
  return { ctx, doc, win, host, img, runNextTimer, pending };
}

const retryBtn = host => host.children.find(c => c.className === "img-retry");

test("a failed load, then success on retry, shows the image with no broken state", () => {
  const { ctx, host, img, runNextTimer } = setup();
  ctx.watchImageLoad(img, host);
  assert.equal(host.getAttribute("data-img"), "loading");
  img.fire("error"); // the server was down for ~2 s
  assert.equal(host.getAttribute("data-img"), "loading", "no failed state on the first error");
  assert.equal(runNextTimer(), 500);
  assert.equal(img.getAttribute("src"), "/media/42/0", "the same URL is requested again, no cache-busting");
  assert.equal(img.srcSets, 1);
  img.fire("load");
  assert.equal(host.getAttribute("data-img"), "ready");
});

test("a persistent failure retries at 0.5 s, 1.5 s and 4 s, then offers Tap to retry", () => {
  const { ctx, host, img, runNextTimer, pending } = setup();
  ctx.watchImageLoad(img, host);
  const delays = [];
  for (let i = 0; i < 3; i++) {
    img.fire("error");
    assert.equal(host.getAttribute("data-img"), "loading");
    delays.push(runNextTimer());
  }
  assert.deepEqual(delays, [500, 1500, 4000]);
  img.fire("error");
  assert.equal(host.getAttribute("data-img"), "failed");
  assert.equal(pending(), 0, "no more automatic retries");
  const btn = retryBtn(host);
  assert.equal(btn.tagName, "button");
  assert.equal(btn.type, "button");
  assert.equal(btn.textContent, "Couldn’t load the visual. Tap to retry");
  btn.fire("click");
  assert.equal(host.getAttribute("data-img"), "loading");
  assert.equal(img.srcSets, 4);
  img.fire("load");
  assert.equal(host.getAttribute("data-img"), "ready");
});

test("returning to the foreground or coming back online retries a visual that is still down", () => {
  const { ctx, doc, win, host, img, runNextTimer } = setup();
  ctx.watchImageLoad(img, host);
  for (let i = 0; i < 3; i++) { img.fire("error"); runNextTimer(); }
  img.fire("error");
  assert.equal(host.getAttribute("data-img"), "failed");
  doc.fire("visibilitychange");
  assert.equal(host.getAttribute("data-img"), "loading");
  assert.equal(img.srcSets, 4);
  img.fire("error");
  assert.equal(host.getAttribute("data-img"), "loading", "the foreground retry gets its own quiet retries");
  win.fire("online");
  assert.equal(img.srcSets, 5);
  img.fire("load");
  assert.equal(host.getAttribute("data-img"), "ready");
  win.fire("online");
  assert.equal(img.srcSets, 5, "a loaded visual is left alone");
});

test("an image already decoded is ready at once; a stale src or an unwatched image is ignored", () => {
  const { ctx, host, img, pending } = setup();
  img.complete = true;
  img.naturalWidth = 640;
  ctx.watchImageLoad(img, host);
  assert.equal(host.getAttribute("data-img"), "ready");
  img.complete = false;
  img.naturalWidth = 0;
  img.attrs.src = "blob:raster";
  img.fire("error"); // a different src than the watched one
  assert.equal(pending(), 0);
  ctx.watchImageLoad(img, host);
  ctx.unwatchImageLoad(img);
  assert.equal(host.getAttribute("data-img"), null);
  img.fire("error");
  assert.equal(pending(), 0);
});

test("the detail gallery and the lightbox use the loader; the CSS hides the image until it is ready", () => {
  const detail = read("static/js/detail.js");
  assert.match(detail, /<div class="gallery-slide" data-img="loading">[\s\S]{0,160}<img class="card-img/);
  assert.match(detail, /watchImageLoad\(img, img\.parentElement\)/);
  const lightbox = read("static/js/lightbox.js");
  assert.match(lightbox, /img\.src = src;\n\s*if \(typeof watchImageLoad === "function"\) watchImageLoad\(img, document\.getElementById\("lightboxStage"\)\)/);
  assert.equal((lightbox.match(/unwatchImageLoad\(/g) || []).length, 2, "diagram mode and close stop watching");
  const css = read("static/css/components.css");
  assert.match(css, /\.gallery-slide\[data-img="loading"\] > \.card-img, \.gallery-slide\[data-img="failed"\] > \.card-img \{[^}]*opacity: 0/);
  assert.match(css, /\.lightbox-stage\[data-img="loading"\] > img, \.lightbox-stage\[data-img="failed"\] > img \{ opacity: 0/);
  assert.match(css, /\[data-img\] > \.img-retry \{ display: none; \}/);
  assert.match(css, /prefers-reduced-motion: reduce\) \{ \.gallery-slide\[data-img="loading"\] \{ animation: none; \} \}/);
});
