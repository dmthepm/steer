// D511: an attached visual loads calmly. A failed request (desk-deck restarting for a deploy) retries
// quietly and then shows the image; a persistent failure ends in "Tap to retry", never the broken-image box.
// A watch ends with its view: a closed, hidden or detached view never fetches again or leaves a button.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(import.meta.dirname, "..");
const read = rel => fs.readFileSync(path.join(ROOT, rel), "utf8");

function makeEl(tag, id = "") {
  const listeners = new Map();
  const cls = new Set();
  const el = {
    tagName: tag, id, attrs: {}, children: [], parentNode: null, textContent: "", style: {}, hidden: false,
    complete: false, naturalWidth: 0, srcSets: 0, clientWidth: 390, clientHeight: 844,
    scrollTop: 0, scrollLeft: 0, scrollHeight: 0, scrollWidth: 0, detached: false,
    get isConnected() { return !this.detached && (!this.parentNode || this.parentNode.isConnected); },
    classList: {
      add: (...c) => c.forEach(x => cls.add(x)), remove: (...c) => c.forEach(x => cls.delete(x)),
      contains: c => cls.has(c), toggle: (c, on) => ((on ?? !cls.has(c)) ? cls.add(c) : cls.delete(c)),
    },
    setAttribute(k, v) { this.attrs[k] = String(v); if (k === "src") this.srcSets++; },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    set src(v) { this.setAttribute("src", v); },
    get src() { return this.attrs.src || ""; },
    addEventListener(type, fn) { (listeners.get(type) || listeners.set(type, []).get(type)).push(fn); },
    fire(type, ev = {}) { for (const fn of listeners.get(type) || []) fn({ stopPropagation() {}, ...ev }); },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    remove() {
      if (!this.parentNode) return;
      this.parentNode.children = this.parentNode.children.filter(c => c !== this);
      this.parentNode = null;
    },
    contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; },
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 390, height: 844 }),
  };
  return el;
}

function setup({ lightbox = false } = {}) {
  const timers = [];
  const els = new Map();
  const doc = makeEl("#document");
  doc.visibilityState = "visible";
  doc.createElement = tag => makeEl(tag);
  doc.getElementById = id => els.get(id) || els.set(id, makeEl("div", id)).get(id);
  doc.querySelector = () => null;
  const win = makeEl("#window");
  win.innerHeight = 844;
  const ctx = {
    document: doc, window: win, console, URL, navigator: {}, location: { origin: "http://127.0.0.1:8787" },
    requestAnimationFrame: fn => fn(),
    setTimeout(fn, ms) { timers.push({ fn, ms, live: true }); return timers.length; },
    clearTimeout(id) { if (id && timers[id - 1]) timers[id - 1].live = false; },
  };
  vm.createContext(ctx);
  vm.runInContext(read("static/js/primitives.js"), ctx, { filename: "primitives.js" });
  if (lightbox) {
    const stage = doc.getElementById("lightboxStage");
    stage.appendChild(doc.getElementById("lightboxImg"));
    vm.runInContext(read("static/js/lightbox.js"), ctx, { filename: "lightbox.js" });
  }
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
  return { ctx, doc, win, els, host, img, runNextTimer, pending, timers };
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

test("an image whose request failed before the watch attached goes straight into the retries", () => {
  const { ctx, host, img, runNextTimer, pending } = setup();
  img.complete = true; // broken: complete with no pixels, and its error event already fired
  img.naturalWidth = 0;
  ctx.watchImageLoad(img, host);
  assert.equal(host.getAttribute("data-img"), "loading");
  assert.equal(pending(), 1, "the first retry is armed without waiting for an error event");
  img.fire("error"); // the same failure, if its event was still queued, is not counted twice
  assert.equal(pending(), 1);
  const delays = [runNextTimer()];
  for (let i = 0; i < 2; i++) { img.fire("error"); delays.push(runNextTimer()); }
  assert.deepEqual(delays, [500, 1500, 4000]);
  img.fire("error");
  assert.equal(host.getAttribute("data-img"), "failed");
  assert.ok(retryBtn(host));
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

test("an image already decoded is ready at once; a stale src is ignored", () => {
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
});

test("a detached image never fetches again, even when its retry timer fires", () => {
  const { ctx, doc, host, img, runNextTimer, pending } = setup();
  ctx.watchImageLoad(img, host);
  img.fire("error");
  host.detached = true; // Detail re-rendered: the old gallery left the DOM
  runNextTimer();
  assert.equal(img.srcSets, 0, "no request from a detached image");
  assert.equal(pending(), 0);
  doc.fire("visibilitychange");
  assert.equal(img.srcSets, 0);
  assert.equal(img._imgWatch.src, "", "the watch is over");
});

test("Detail to home: hiding Detail ends its watches, so nothing retries until Detail is shown again", () => {
  const { ctx, doc, els, img, pending } = setup();
  const page = doc.getElementById("detailPage");
  const slide = makeEl("div");
  page.appendChild(slide);
  slide.appendChild(img);
  ctx.watchImageLoad(img, slide);
  img.fire("error");
  assert.equal(pending(), 1);
  const state = read("static/js/state.js");
  const hide = state.slice(state.indexOf("function _hideDetailPage()"), state.indexOf("// You (Later, History; Settings rises over it"));
  vm.runInContext(`var activeDetailCode = "x", activeDetailItem = {};\n${hide}\n_hideDetailPage();`, ctx);
  assert.equal(pending(), 0, "its retry timer is cleared");
  assert.equal(slide.getAttribute("data-img"), null);
  assert.equal(retryBtn(slide), undefined);
  doc.fire("visibilitychange");
  ctx.window.fire("online");
  assert.equal(img.srcSets, 0, "a hidden Detail never fetches");
  assert.ok(els.get("detailPage"));
  // Detail re-renders on open: the previous card's watches end before its markup is replaced.
  const detail = read("static/js/detail.js");
  assert.match(detail, /releaseImageWatches\(page\);\n {2}page\.innerHTML = `/);
});

test("Lightbox: image, then diagram, then image, then close leaves no state, button or timer behind", () => {
  const { ctx, doc, els, pending, runNextTimer } = setup({ lightbox: true });
  const stage = els.get("lightboxStage");
  const lbImg = els.get("lightboxImg");
  ctx.openLightboxUrls(["/media/7/0"], 0);
  assert.equal(stage.getAttribute("data-img"), "loading");
  for (let i = 0; i < 3; i++) { lbImg.fire("error"); runNextTimer(); }
  lbImg.fire("error");
  assert.equal(stage.getAttribute("data-img"), "failed");
  assert.ok(retryBtn(stage), "the failed image offers Tap to retry");

  ctx.openLightboxDiagram(["/media/7/1"], 0);
  assert.equal(stage.getAttribute("data-img"), null, "diagram mode drops the image state");
  assert.equal(retryBtn(stage), undefined, "and the retry button: nothing to see or focus");
  assert.equal(pending(), 0);
  doc.fire("visibilitychange");
  assert.equal(lbImg.getAttribute("data-img"), null);

  ctx.openLightboxUrls(["/media/7/0"], 0);
  assert.equal(stage.getAttribute("data-img"), "loading", "back to the image: watched afresh");
  assert.equal(stage.children.filter(c => c.className === "img-retry").length, 1, "one button, not two");
  lbImg.fire("error");
  assert.equal(pending(), 1);

  ctx.closeLightbox();
  assert.equal(stage.getAttribute("data-img"), null);
  assert.equal(retryBtn(stage), undefined);
  assert.equal(pending(), 0, "closing clears the retry");
  const sets = lbImg.srcSets;
  doc.fire("visibilitychange");
  ctx.window.fire("online");
  assert.equal(lbImg.srcSets, sets, "a closed lightbox never fetches");
});

test("the detail gallery and the lightbox use the loader; the CSS hides the image and the button by default", () => {
  const detail = read("static/js/detail.js");
  assert.match(detail, /<div class="gallery-slide" data-img="loading">[\s\S]{0,160}<img class="card-img/);
  assert.match(detail, /watchImageLoad\(img, img\.parentElement\)/);
  const lightbox = read("static/js/lightbox.js");
  assert.match(lightbox, /img\.src = src;\n\s*if \(typeof watchImageLoad === "function"\) watchImageLoad\(img, document\.getElementById\("lightboxStage"\)\)/);
  assert.equal((lightbox.match(/unwatchImageLoad\(/g) || []).length, 2, "diagram mode and close stop watching");
  const css = read("static/css/components.css");
  assert.match(css, /\.gallery-slide\[data-img="loading"\] > \.card-img, \.gallery-slide\[data-img="failed"\] > \.card-img \{[^}]*opacity: 0/);
  assert.match(css, /\.lightbox-stage\[data-img="loading"\] > img, \.lightbox-stage\[data-img="failed"\] > img \{ opacity: 0/);
  assert.match(css, /\n\.img-retry \{ display: none; \}/, "a stray button is hidden even without data-img");
  assert.match(css, /prefers-reduced-motion: reduce\) \{ \.gallery-slide\[data-img="loading"\] \{ animation: none; \} \}/);
});
