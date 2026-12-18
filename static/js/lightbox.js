/* ---- iOS Photos-Grade Lightbox (pinch-zoom, pan, double-tap, swipe-down dismiss, in-app diagrams) ---- */
let lightboxUrls = [], lightboxIdx = 0, lightboxMode = "image";
// SVG media shows and leaves the lightbox as a PNG (D82): iMessage, Photos and Discord reject SVG.
const svgMediaUrls = new Set();
const LIGHTBOX_SVG_SCALE = 2;
const LIGHTBOX_PNG_MAX_SIDE = 4096;
const LIGHTBOX_PNG_MAX_PIXELS = 16777216; // iOS canvas area limit
// A one-<image> SVG wrapper around a data: raster (D85) is shown, shared and copied as those exact bytes.
const LIGHTBOX_NATIVE_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);
const LIGHTBOX_EMBEDDED_MAX_BYTES = 25 * 1024 * 1024;
const LIGHTBOX_TALL_RATIO = 1.8;
const LIGHTBOX_MAX_SCALE = 5;
let lightboxRaster = null; // { href, image, objectUrl } for the SVG on screen (PNG or native raster)
let lightboxImgEpoch = 0; // bumps on every #lightboxImg src change; stale decodes are ignored
let lightboxReturnFocus = null; // the control that opened the Lightbox, refocused on close
// lbScale is the settled zoom over the fitted size, applied as real layout width/height (never a CSS
// scale, which iOS paints from a small cached bitmap: D85). A transform is used only while a finger
// is down (pinch, dismiss or swipe drag) and for the settle animation.
let lbScale = 1, lbDragX = 0, lbDragY = 0, lbHdSwap = false; // lbHdSwap: next load is HD, keep the view
let lbEdgeRgb = null; // [r, g, b] sampled from top-edge pixel of same-origin decoded tall image (D169)

function clearLightboxEdgeBg() {
  lbEdgeRgb = null;
  const lb = document.getElementById("lightbox");
  if (!lb) return;
  if (lb.dataset) delete lb.dataset.edgeBg;
  lb.style.background = "";
}

function applyLightboxBg(alpha = null) {
  const lb = document.getElementById("lightbox");
  if (!lb) return;
  if (lbEdgeRgb) {
    const [r, g, b] = lbEdgeRgb;
    lb.style.background = alpha === null
      ? `rgb(${r}, ${g}, ${b})`
      : `rgba(${r}, ${g}, ${b}, ${alpha.toFixed(2)})`;
    return;
  }
  lb.style.background = alpha === null ? "" : `rgba(0, 0, 0, ${alpha.toFixed(2)})`;
}

function sampleLightboxEdgeBg(img) {
  const lb = document.getElementById("lightbox");
  if (!lb || !img || !img.complete || !img.naturalWidth || !img.naturalHeight) return null;
  const rawSrc = img.currentSrc || img.src || "";
  if (rawSrc && !rawSrc.startsWith("blob:")) {
    try {
      const u = new URL(rawSrc, location.origin);
      if (u.origin !== location.origin) return null;
    } catch (_) {
      return null;
    }
  }
  if (typeof document === "undefined" || typeof document.createElement !== "function") return null;
  try {
    const canvas = document.createElement("canvas");
    canvas.width = 1;
    canvas.height = 1;
    const ctx = canvas.getContext && canvas.getContext("2d");
    if (!ctx || typeof ctx.drawImage !== "function" || typeof ctx.getImageData !== "function") return null;
    const sx = Math.floor(img.naturalWidth / 2);
    const sy = Math.min(2, img.naturalHeight - 1);
    ctx.drawImage(img, sx, sy, 1, 1, 0, 0, 1, 1);
    const data = ctx.getImageData(0, 0, 1, 1).data;
    if (!data || data.length < 4 || data[3] < 240) return null;
    const r = data[0] & 255, g = data[1] & 255, b = data[2] & 255;
    lbEdgeRgb = [r, g, b];
    const cssRgb = `rgb(${r}, ${g}, ${b})`;
    if (lb.dataset) lb.dataset.edgeBg = cssRgb;
    return cssRgb;
  } catch (_) {
    return null;
  }
}

function updateLightboxResetButton() {
  const resetBtn = document.getElementById("lightboxReset");
  if (lbScale > 1.04) {
    resetBtn.textContent = "Reset";
    resetBtn.classList.add("show");
  } else {
    resetBtn.classList.remove("show");
  }
}

function setLightboxTransform(transform, animate = false) {
  const img = document.getElementById("lightboxImg");
  img.classList.toggle("anim", animate);
  img.style.transform = transform;
}

function isLightboxImageTall(img, stage) {
  if (lightboxMode !== "image" || !img || !img.naturalWidth || !img.naturalHeight) return false;
  const nw = img.naturalWidth, nh = img.naturalHeight;
  if (nh / nw > LIGHTBOX_TALL_RATIO) return true;
  const sw = stage ? (stage.clientWidth || 0) : 0;
  const sh = stage ? (stage.clientHeight || 0) : 0;
  return sw > 0 && sh > 0 && (sw * nh / nw) > (sh - 110);
}

// Fitted size at zoom 1: tall portrait fills the stage width, anything else fits inside without upscaling.
function lightboxBaseSize() {
  const img = document.getElementById("lightboxImg");
  const stage = document.getElementById("lightboxStage");
  const nw = img.naturalWidth, nh = img.naturalHeight, sw = stage.clientWidth, sh = stage.clientHeight;
  if (nw > 0 && nh > 0 && sw > 0 && sh > 0) {
    if (isLightboxImageTall(img, stage)) return { w: sw, h: sw * nh / nw };
    const fit = Math.min(1, sw / nw, sh / nh);
    return { w: nw * fit, h: nh * fit };
  }
  const w = img.offsetWidth / lbScale, h = img.offsetHeight / lbScale;
  return w > 0 && h > 0 ? { w, h } : null;
}

// The image's top-left corner in stage coordinates (layout only, transform ignored).
function lightboxImgOrigin() {
  const img = document.getElementById("lightboxImg");
  const stage = document.getElementById("lightboxStage");
  return { x: (img.offsetLeft || 0) - (stage.scrollLeft || 0), y: (img.offsetTop || 0) - (stage.scrollTop || 0) };
}

function lightboxStagePoint(clientX, clientY) {
  const stage = document.getElementById("lightboxStage");
  const rect = typeof stage.getBoundingClientRect === "function" ? stage.getBoundingClientRect() : null;
  return { x: clientX - (rect ? rect.left : 0), y: clientY - (rect ? rect.top : 0) };
}

// Settles a zoom: sets the real layout size for `scale`, scrolls so the image's top-left lands at
// (left, top) in stage coordinates (the scroller clamps), and clears every transform. With `from`
// (the on-screen box before the commit) and animate, it plays the move as a FLIP that ends at none.
function commitLightboxZoom(scale, left, top, from = null, animate = false) {
  const img = document.getElementById("lightboxImg");
  const stage = document.getElementById("lightboxStage");
  const base = lightboxBaseSize();
  lbScale = base ? Math.max(1, Math.min(LIGHTBOX_MAX_SCALE, scale)) : 1;
  if (lbScale <= 1.001) lbScale = 1;
  if (lbScale === 1) {
    img.classList.remove("is-zoomed");
    img.style.width = img.style.height = "";
  } else {
    img.classList.add("is-zoomed");
    img.style.width = `${(base.w * lbScale).toFixed(2)}px`;
    img.style.height = `${(base.h * lbScale).toFixed(2)}px`;
  }
  stage.scrollLeft = Math.max(0, (img.offsetLeft || 0) - left);
  stage.scrollTop = Math.max(0, (img.offsetTop || 0) - top);
  lbDragX = lbDragY = 0;
  const to = lightboxImgOrigin();
  const width = img.offsetWidth || 0;
  if (animate && from && width > 0 && from.w > 0) {
    setLightboxTransform(`translate3d(${(from.x - to.x).toFixed(1)}px, ${(from.y - to.y).toFixed(1)}px, 0) scale(${(from.w / width).toFixed(4)})`);
    void img.offsetWidth;
    setLightboxTransform("none", true);
  } else {
    setLightboxTransform("none");
  }
  updateLightboxResetButton();
  // Zoomed into a preview: auto-HD.
  const shown = lbScale > 1.15 && lightboxMode === "image" && _mediaBlobCache.get(lightboxImageUrl()?.href);
  if (shown?.variant === "preview" && !shown.noHd) upgradeLightboxToHd();
}

// Zooms so the image point under stage point (px, py) moves to (toX, toY).
function zoomLightboxAt(scale, px, py, toX = px, toY = py, animate = false) {
  const img = document.getElementById("lightboxImg");
  const base = lightboxBaseSize();
  const next = base ? Math.max(1, Math.min(LIGHTBOX_MAX_SCALE, scale)) : 1;
  const o = lightboxImgOrigin();
  const ratio = next / lbScale;
  const from = { x: o.x, y: o.y, w: img.offsetWidth || 0 };
  commitLightboxZoom(next, toX - (px - o.x) * ratio, toY - (py - o.y) * ratio, from, animate);
}

// Puts a dismiss or swipe drag back to rest; the scroll position and zoom are kept.
function clearLightboxDrag(animate = false) {
  lbDragX = lbDragY = 0;
  applyLightboxBg(null);
  setLightboxTransform("none", animate);
}

let lightboxNeedsInitialScrollReset = false;

// Tall portrait opens fitted full-width edge-to-edge and clears the top bar at y=0 (D169).
function layoutLightboxImage({ resetScroll = false } = {}) {
  const img = document.getElementById("lightboxImg");
  const stage = document.getElementById("lightboxStage");
  const tall = isLightboxImageTall(img, stage);
  stage.classList.toggle("is-tall", tall);
  if (tall) {
    sampleLightboxEdgeBg(img);
    if (lbDragY === 0) applyLightboxBg(null);
  } else if (lbDragY === 0) {
    clearLightboxEdgeBg();
  }
  if (lbScale > 1) {
    const o = lightboxImgOrigin();
    commitLightboxZoom(lbScale, o.x, o.y);
  } else if (resetScroll || lightboxNeedsInitialScrollReset) {
    lightboxNeedsInitialScrollReset = false;
    stage.scrollTop = 0;
    stage.scrollLeft = 0;
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => {
        if (lbScale <= 1) {
          stage.scrollTop = 0;
          stage.scrollLeft = 0;
        }
      });
    }
  }
}

// Animated: back to the fitted size around the stage centre. Not animated: a hard reset to the top.
function resetLightboxZoom(animate = false) {
  const stage = document.getElementById("lightboxStage");
  if (animate && lbScale > 1) {
    const cx = (stage.clientWidth || 0) / 2, cy = (stage.clientHeight || 0) / 2;
    zoomLightboxAt(1, cx, cy, cx, cy, true);
  } else if (animate) {
    clearLightboxDrag(true);
  } else {
    const img = document.getElementById("lightboxImg");
    lbScale = 1;
    img.classList.remove("is-zoomed");
    img.style.width = img.style.height = "";
    stage.scrollLeft = 0;
    stage.scrollTop = 0;
    clearLightboxDrag(false);
  }
  updateLightboxResetButton();
}

function openLightboxUrls(urls, idx, returnFocus = null) {
  lightboxUrls = urls || [];
  lightboxIdx = idx || 0;
  lightboxMode = "image";
  if (!lightboxUrls.length) return;
  lightboxReturnFocus = returnFocus;
  const lb = document.getElementById("lightbox");
  lb.classList.remove("chrome-hidden");
  lb.setAttribute("aria-hidden", "false");
  lb.classList.add("open");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  document.getElementById("lightboxImg").style.display = "block";
  document.getElementById("lightboxDiagramWrap").classList.remove("open");
  const diag = document.getElementById("lightboxDiagram");
  diag.src = "about:blank";
  renderLightbox();
}

function openLightboxDiagram(urlsOrUrl, idx = 0) {
  lightboxUrls = Array.isArray(urlsOrUrl) ? urlsOrUrl : [urlsOrUrl];
  lightboxIdx = idx || 0;
  lightboxMode = "diagram";
  if (!lightboxUrls.length) return;
  const lb = document.getElementById("lightbox");
  lb.classList.remove("chrome-hidden");
  lb.setAttribute("aria-hidden", "false");
  lb.classList.add("open");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  document.getElementById("lightboxImg").style.display = "none";
  if (typeof unwatchImageLoad === "function") unwatchImageLoad(document.getElementById("lightboxImg"));
  const wrap = document.getElementById("lightboxDiagramWrap");
  wrap.classList.add("open");
  renderLightbox();
}

// Sets #lightboxImg. A raw SVG gets .is-svg-raw (no long-press callout) at once. A safe image (PNG or
// raster) clears it only after that image has decoded for this epoch: until then the browser can still be
// showing the SVG. A failed or superseded decode leaves the callout suppressed.
function setLightboxImg(src, safe) {
  const img = document.getElementById("lightboxImg");
  const epoch = ++lightboxImgEpoch;
  if (!safe) img.classList.add("is-svg-raw");
  img.src = src;
  if (typeof watchImageLoad === "function") watchImageLoad(img, document.getElementById("lightboxStage"));
  _releaseRetiredUrl();
  if (!safe || !img.classList.contains("is-svg-raw")) return;
  let expected;
  try { expected = new URL(src, location.origin).href; } catch (_) { return; }
  const reveal = () => {
    if (epoch !== lightboxImgEpoch || !img.complete || !img.naturalWidth) return;
    if (img.currentSrc !== undefined && img.currentSrc !== expected) return;
    img.classList.remove("is-svg-raw");
  };
  if (typeof img.decode === "function") img.decode().then(reveal, () => {});
  else img.addEventListener("load", reveal, { once: true });
}

function clearLightboxRaster() {
  if (lightboxRaster) URL.revokeObjectURL(lightboxRaster.objectUrl);
  lightboxRaster = null;
}

function renderLightbox() {
  clearLightboxEdgeBg();
  const stage = document.getElementById("lightboxStage");
  stage.classList.remove("is-tall");
  stage.scrollTop = 0;
  stage.scrollLeft = 0;
  lightboxNeedsInitialScrollReset = true;
  resetLightboxZoom(false);
  clearLightboxRaster();
  const copyBtn = document.getElementById("lightboxCopy");
  const shareBtn = document.getElementById("lightboxShare");
  // Copy / Share only work for served /media/ images; a local composer preview gets a clean bar instead of "Can't copy".
  copyBtn.hidden = shareBtn.hidden = lightboxMode !== "image" || !lightboxMediaUrl(lightboxUrls[lightboxIdx]);
  copyBtn.textContent = "Copy";
  shareBtn.textContent = "Share";
  if (lightboxMode === "diagram") {
    const wrap = document.getElementById("lightboxDiagramWrap");
    wrap.scrollTop = 0; wrap.scrollLeft = 0;
    const diag = document.getElementById("lightboxDiagram");
    diag.style.width = "100%";
    diag.style.minHeight = window.innerHeight + "px";
    diag.src = lightboxUrls[lightboxIdx];
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => { wrap.scrollTop = 0; wrap.scrollLeft = 0; });
    }
  } else {
    const src = lightboxUrls[lightboxIdx];
    const rawSvg = svgMediaUrls.has(src);
    const cached = !rawSvg && getCachedLightboxMediaUrl(src);
    if (!rawSvg && !cached && _mediaCacheable(src)) showLightboxMedia(src);
    else setLightboxImg(cached || src, !rawSvg);
    const img = document.getElementById("lightboxImg");
    if (img && img.complete && img.naturalWidth > 0) {
      layoutLightboxImage({ resetScroll: true });
    } else if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => {
        if (lbScale <= 1) { stage.scrollTop = 0; stage.scrollLeft = 0; }
      });
    }
    if (rawSvg) showLightboxSvgAsPng(lightboxUrls[lightboxIdx]);
  }
  syncLightboxHd();
  document.getElementById("lightboxCounter").textContent = lightboxUrls.length > 1 ? `${lightboxIdx + 1} / ${lightboxUrls.length}` : "";
  document.getElementById("lightboxNav").style.display = lightboxUrls.length > 1 ? "flex" : "none";
}

function lightboxMediaUrl(src) {
  try {
    const url = new URL(src, location.origin);
    return url.origin === location.origin && url.pathname.startsWith("/media/") ? url : null;
  } catch (_) {
    return null;
  }
}

// Session-only RAM cache of /media/ rasters (never persisted; /media/ is no-store), purged on sign-out.
// Cards and cold opens load the small ?v=preview; HD replaces it with the original.
const MEDIA_CACHE_MAX = 48, MEDIA_CACHE_MAX_BYTES = 24 * 1024 * 1024, MEDIA_CACHE_ITEM_MAX = 16 * 1024 * 1024;
const _mediaBlobCache = new Map(); // href -> { blob, objectUrl, bytes, variant }, LRU first
const _mediaBlobInFlight = new Map(); // href -> its one preview download
const _mediaHdInFlight = new Map(); // href -> its one original (HD) download
let _mediaCacheGen = 0;
let _lbRetired = null; // { url, bytes }: a replaced preview still on the Lightbox, counted in the caps
const _lbShows = u => document.getElementById("lightboxImg")?.getAttribute("src") === u;

const _mediaAuthGen = () => (typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0);
const _mediaSignedOut = () => typeof steerSignedOut !== "undefined" && steerSignedOut;
const _mediaStale = () => Object.assign(new Error("Signed out"), { signedOut: true });

function _mediaCacheable(src) {
  return Boolean(lightboxMediaUrl(src)) && typeof fetch === "function" && typeof URL.createObjectURL === "function";
}

function getCachedLightboxMediaEntry(src) {
  const url = lightboxMediaUrl(src);
  const entry = url && _mediaBlobCache.get(url.href);
  if (!entry) return null;
  _mediaBlobCache.delete(url.href);
  _mediaBlobCache.set(url.href, entry);
  return entry;
}

function getCachedLightboxMediaUrl(src) {
  return getCachedLightboxMediaEntry(src)?.objectUrl || null;
}

// On screen (the Lightbox or a card image in the page): never evicted.
function _mediaObjectUrlPinned(objectUrl) {
  if (document.getElementById("lightboxImg")?.getAttribute("src") === objectUrl) return true;
  for (const img of document.querySelectorAll?.(".card-img") || []) {
    if (img.isConnected && img.getAttribute("src") === objectUrl) return true;
  }
  return false;
}

// Room for `size` bytes and a slot within both hard caps, evicting only unpinned entries, LRU first. A retired
// preview counts; `replacing` frees its slot and bytes only if not on the Lightbox (else it stays live until
// the swap). Too little room: nothing evicted, false.
function _makeMediaRoom(size, replacing = null) {
  const freed = replacing && !_lbShows(replacing.objectUrl);
  let count = _mediaBlobCache.size + (freed ? 0 : 1) + (_lbRetired ? 1 : 0);
  let bytes = size - (freed ? replacing.bytes : 0) + (_lbRetired?.bytes || 0);
  for (const entry of _mediaBlobCache.values()) bytes += entry.bytes;
  const evict = [];
  for (const [href, entry] of _mediaBlobCache) {
    if (count <= MEDIA_CACHE_MAX && bytes <= MEDIA_CACHE_MAX_BYTES) break;
    if (entry === replacing || _mediaObjectUrlPinned(entry.objectUrl)) continue;
    evict.push(href);
    count--;
    bytes -= entry.bytes;
  }
  if (count > MEDIA_CACHE_MAX || bytes > MEDIA_CACHE_MAX_BYTES) return false;
  for (const href of evict) {
    URL.revokeObjectURL(_mediaBlobCache.get(href).objectUrl);
    _mediaBlobCache.delete(href);
  }
  return true;
}

// One download per image: its entry, or null (not cacheable: the caller loads the URL). preferPreview takes
// any cached copy, else the preview; false wants the original. .signedOut rejection (401, session changed):
// bytes dropped.
function loadLightboxMedia(src, { preferPreview = true } = {}) {
  const url = lightboxMediaUrl(src);
  if (!url || !_mediaCacheable(src) || _mediaSignedOut()) return Promise.resolve(null);
  const hit = getCachedLightboxMediaEntry(url.href);
  if (hit && (preferPreview || hit.variant === "original")) return Promise.resolve(hit);
  const flights = preferPreview ? _mediaBlobInFlight : _mediaHdInFlight;
  if (flights.has(url.href)) return flights.get(url.href);
  const gen = _mediaCacheGen, authGen = _mediaAuthGen();
  const live = () => gen === _mediaCacheGen && authGen === _mediaAuthGen() && !_mediaSignedOut();
  const run = (async () => {
    const res = await fetch(preferPreview ? `${url.href}${url.search ? "&" : "?"}v=preview` : url.href, { redirect: "error" });
    if (res.status === 401) {
      clearLightboxMediaCache();
      if (typeof onAuthRevoked === "function") onAuthRevoked();
      throw _mediaStale();
    }
    if (!live()) throw _mediaStale();
    if (!res.ok) throw new Error("Image unavailable");
    const blob = await res.blob();
    if (!live()) throw _mediaStale();
    if (!LIGHTBOX_NATIVE_TYPES.has(blob.type) || blob.size > MEDIA_CACHE_ITEM_MAX) return null;
    const variant = res.headers?.get?.("X-Steer-Media-Variant") === "preview" ? "preview" : "original";
    const old = _mediaBlobCache.get(url.href);
    // One entry per image, never downgraded.
    if (old && (old.variant === "original" || variant === "preview")) return old;
    if (!_makeMediaRoom(blob.size, old)) return null;
    const entry = { blob, objectUrl: URL.createObjectURL(blob), bytes: blob.size, variant };
    _mediaBlobCache.delete(url.href);
    _mediaBlobCache.set(url.href, entry);
    if (old) _retireMedia(old, entry.objectUrl);
    return entry;
  })();
  flights.set(url.href, run);
  const done = () => { if (flights.get(url.href) === run) flights.delete(url.href); };
  run.then(done, done);
  return run;
}

// Sign-out: every object URL goes (even on screen); running downloads are dropped.
function clearLightboxMediaCache() {
  _mediaCacheGen++;
  for (const entry of _mediaBlobCache.values()) URL.revokeObjectURL(entry.objectUrl);
  _mediaBlobCache.clear();
  _mediaBlobInFlight.clear();
  _mediaHdInFlight.clear();
  if (_lbRetired) URL.revokeObjectURL(_lbRetired.url);
  _lbRetired = null;
}

// A preview replaced by its original: cards switch now; the Lightbox keeps it until the HD swap.
function _retireMedia(old, to) {
  const from = old.objectUrl;
  for (const img of document.querySelectorAll?.(".card-img") || []) if (img.getAttribute("src") === from) img.src = to;
  if (!_lbShows(from)) return URL.revokeObjectURL(from);
  _releaseRetiredUrl();
  _lbRetired = { url: from, bytes: old.bytes };
}

function _releaseRetiredUrl() {
  if (!_lbRetired || _lbShows(_lbRetired.url)) return;
  URL.revokeObjectURL(_lbRetired.url);
  _lbRetired = null;
}

// HD shows only while the Lightbox image on screen is a cached preview.
function syncLightboxHd() {
  const btn = document.getElementById("lightboxHd"), url = lightboxImageUrl();
  if (!btn) return;
  clearTimeout(btn._feedbackTimer);
  btn.hidden = !url || _mediaBlobCache.get(url.href)?.variant !== "preview";
  btn.disabled = false;
  btn.textContent = "HD";
}

// HD: the original downloads behind the preview, decodes off screen, then swaps in keeping zoom and scroll.
// Offline or over the caps, the preview stays.
async function upgradeLightboxToHd() {
  const btn = document.getElementById("lightboxHd"), url = lightboxImageUrl();
  if (!url || !btn || btn.disabled) return;
  const epoch = lightboxImgEpoch, gen = _mediaCacheGen;
  const same = () => epoch === lightboxImgEpoch && gen === _mediaCacheGen && lightboxImageUrl()?.href === url.href;
  btn.disabled = true;
  btn.textContent = "Loading HD…";
  let entry = null, offline = false;
  try { entry = await loadLightboxMedia(url.href, { preferPreview: false }); } catch (e) { if (e.signedOut) return; offline = true; }
  if (!same()) return;
  if (entry?.variant !== "original") {
    const preview = _mediaBlobCache.get(url.href);
    if (preview && !offline) preview.noHd = true; // no room: zoom won't retry
    btn.disabled = false;
    lightboxActionFeedback(btn, "HD", offline ? "Offline · preview" : "Preview only");
    return;
  }
  if (typeof Image === "function") {
    const probe = new Image();
    probe.src = entry.objectUrl;
    try { await probe.decode?.(); } catch (_) {}
    if (!same()) return;
  }
  const img = document.getElementById("lightboxImg"), stage = document.getElementById("lightboxStage");
  const [left, top] = [stage.scrollLeft, stage.scrollTop];
  if (img.getAttribute("src") !== entry.objectUrl) {
    lbHdSwap = true;
    img.src = entry.objectUrl;
    stage.scrollLeft = left;
    stage.scrollTop = top;
    _releaseRetiredUrl();
  }
  lightboxActionFeedback(btn, "HD", "HD ✓");
  btn._feedbackTimer = setTimeout(() => { if (same()) btn.hidden = true; }, 1200);
}

// Card image source: a cached blob: URL; else data-media-src for hydrateCardMediaImage; else the URL (SVG).
function cardMediaSrcAttr(src, svg) {
  const hit = !svg && getCachedLightboxMediaUrl(src);
  if (hit) return `src="${esc(hit)}"`;
  return `${!svg && _mediaCacheable(src) ? "data-media-src" : "src"}="${esc(src)}"`;
}

async function hydrateCardMediaImage(img) {
  const src = img.getAttribute("data-media-src");
  if (!src) return;
  img.removeAttribute("data-media-src");
  const gen = _mediaCacheGen;
  let entry = null;
  try { entry = await loadLightboxMedia(src); } catch (e) { if (e.signedOut) return; }
  if (!img.isConnected || img.getAttribute("src") || gen !== _mediaCacheGen || _mediaSignedOut()) return;
  // Failed or uncacheable: the URL, with the quiet retries and "Tap to retry".
  img.src = entry?.objectUrl || src;
  if (typeof watchImageLoad === "function") watchImageLoad(img, img.parentElement);
}

// A cold Lightbox image: loading cue, shared download, then its blob: URL.
async function showLightboxMedia(src) {
  const img = document.getElementById("lightboxImg");
  const epoch = ++lightboxImgEpoch;
  img.removeAttribute("src");
  document.getElementById("lightboxStage").setAttribute("data-img", "loading");
  let entry = null;
  try { entry = await loadLightboxMedia(src); } catch (e) { if (e.signedOut) return; }
  if (epoch !== lightboxImgEpoch || lightboxImageUrl()?.href !== lightboxMediaUrl(src).href) return;
  setLightboxImg(entry?.objectUrl || src, true);
  syncLightboxHd();
}

function lightboxImageUrl() {
  if (lightboxMode !== "image" || !document.getElementById("lightbox").classList.contains("open")) return null;
  return lightboxMediaUrl(lightboxUrls[lightboxIdx]);
}

async function fetchLightboxImage(url) {
  const res = await fetch(url.href, { redirect: "error" });
  if (!res.ok) throw new Error("Image unavailable");
  const blob = await res.blob();
  if (!blob.type.startsWith("image/")) throw new Error("Image unavailable");
  return blob;
}

function isSvgImage(blob, name = "") {
  return blob.type === "image/svg+xml" || /\.svg$/i.test(name);
}

const SVG_NS = "http://www.w3.org/2000/svg";
const XLINK_NS = "http://www.w3.org/1999/xlink";
const XMLNS_NS = "http://www.w3.org/2000/xmlns/";
// Root x/y/preserveAspectRatio are refused: only the viewBox and an aspect-equal outer size place content.
// Names here are no-namespace attributes; the image may also carry href in the real XLink namespace.
const SVG_WRAPPER_ROOT_ATTRS = new Set(["version", "baseProfile", "viewBox", "width", "height", "id"]);
const SVG_WRAPPER_IMAGE_ATTRS = new Set(["href", "x", "y", "width", "height", "id"]);
const SVG_INERT_TAGS = new Set(["title", "desc", "metadata"]);

// Namespace-aware allowlist: attributes are matched by (namespace, local name), never by prefix, so a
// prefix rebound to another namespace (xmlns:xlink="https://example.invalid") can't pass as XLink.
function svgOnlyAllowedAttrs(el, allowed, allowXlinkHref = false) {
  return Array.from(el.attributes || []).every(a => {
    const ns = a.namespaceURI ?? null;
    if (a.name === "xmlns" || a.name.startsWith("xmlns:")) return ns === null || ns === XMLNS_NS;
    if (ns === null) return !a.name.includes(":") && allowed.has(a.name);
    return allowXlinkHref && ns === XLINK_NS && a.localName === "href";
  });
}

function isSvgInert(el) {
  return el.namespaceURI === SVG_NS && (SVG_INERT_TAGS.has(el.localName) ||
    (el.localName === "defs" && !el.children.length));
}

// Natural pixel size read from the raster's own header, or null when the bytes do not prove one, or when
// the file could draw differently from its header size (EXIF orientation, animation): PNG IHDR as the
// first chunk with no acTL/fcTL/eXIf before IDAT; JPEG's SOFn before SOS with no Exif APP1; WebP VP8 /
// VP8L, or VP8X without its EXIF or animation flags. The type's magic must match.
function nativeImageSize(bytes, type) {
  const at = (i, ...v) => i + v.length <= bytes.length && v.every((b, k) => bytes[i + k] === b);
  const u16be = i => (bytes[i] << 8) | bytes[i + 1];
  const u24le = i => bytes[i] | (bytes[i + 1] << 8) | (bytes[i + 2] << 16);
  const u32be = i => ((bytes[i] << 24) >>> 0) + (bytes[i + 1] << 16) + (bytes[i + 2] << 8) + bytes[i + 3];
  const tag = i => String.fromCharCode(bytes[i], bytes[i + 1], bytes[i + 2], bytes[i + 3]);
  const size = (w, h) => w > 0 && h > 0 ? { w, h } : null;
  if (type === "image/png") {
    if (!at(0, 0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a)) return null;
    let i = 8, dims = null;
    while (i + 12 <= bytes.length) {
      const len = u32be(i), kind = tag(i + 4);
      if (i === 8 && (kind !== "IHDR" || len !== 13)) return null;
      if (kind === "IHDR") dims = i === 8 ? size(u32be(i + 8), u32be(i + 12)) : null;
      if (kind === "IDAT") return dims;
      if (kind === "acTL" || kind === "fcTL" || kind === "eXIf") return null;
      i += 12 + len;
    }
    return null;
  }
  if (type === "image/jpeg") {
    if (!at(0, 0xff, 0xd8)) return null;
    let i = 2, dims = null;
    while (i + 3 < bytes.length) {
      if (bytes[i] !== 0xff) return null;
      const marker = bytes[i + 1];
      if (marker === 0xff) { i++; continue; }
      if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) { i += 2; continue; }
      if (marker === 0xda) return dims;
      if (marker === 0xd9) return null;
      const len = u16be(i + 2);
      if (len < 2) return null;
      if (marker === 0xe1 && at(i + 4, 0x45, 0x78, 0x69, 0x66, 0x00, 0x00)) return null; // Exif: may rotate
      const sof = marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc;
      if (sof) {
        if (dims || i + 8 >= bytes.length) return null;
        dims = size(u16be(i + 7), u16be(i + 5));
        if (!dims) return null;
      }
      i += 2 + len;
    }
    return null;
  }
  if (!at(0, 0x52, 0x49, 0x46, 0x46) || !at(8, 0x57, 0x45, 0x42, 0x50) || bytes.length < 30) return null;
  if (at(12, 0x56, 0x50, 0x38, 0x20)) {
    if (!at(23, 0x9d, 0x01, 0x2a)) return null;
    return size((bytes[26] | (bytes[27] << 8)) & 0x3fff, (bytes[28] | (bytes[29] << 8)) & 0x3fff);
  }
  if (at(12, 0x56, 0x50, 0x38, 0x4c)) {
    if (bytes[20] !== 0x2f) return null;
    const bits = (bytes[21] | (bytes[22] << 8) | (bytes[23] << 16) | (bytes[24] << 24)) >>> 0;
    return size((bits & 0x3fff) + 1, ((bits >>> 14) & 0x3fff) + 1);
  }
  if (at(12, 0x56, 0x50, 0x38, 0x58)) {
    if (bytes[20] & 0x0a) return null; // EXIF (0x08) or animation (0x02)
    return size(u24le(24) + 1, u24le(27) + 1);
  }
  return null;
}

// Strict grammars for the wrapper, all narrower than what browsers accept, so anything unusual
// takes the canvas path (D85 security re-review). Lengths: digits, an optional fraction, an optional
// lowercase px glued to the number; no whitespace, sign, exponent or other unit. viewBox: the SVG
// grammar with XML whitespace only (space, tab, CR, LF; never JS \s, which also matches NBSP, FF,
// VT and BOM): wsp* num comma-wsp num comma-wsp num comma-wsp num wsp*.
const SVG_LENGTH_RE = /^(\d{1,7})(?:\.(\d{1,6}))?(?:px)?$/;
const SVG_VIEWBOX_RE = (() => {
  const wsp = "[ \\t\\r\\n]", num = "(\\d{1,7}(?:\\.\\d{1,6})?)", sep = `(?:${wsp}+,?${wsp}*|,${wsp}*)`;
  return new RegExp(`^${wsp}*${num}${sep}${num}${sep}${num}${sep}${num}${wsp}*$`);
})();
// Exact lowercase prefix, no parameters; then canonical base64: no whitespace, padding only at the
// end, length a multiple of 4 (a flat character class, safe on a 25 MiB string in every engine).
const SVG_DATA_URL_PREFIX_RE = /^data:image\/(png|jpeg|webp);base64,/;
const SVG_BASE64_RE = /^[A-Za-z0-9+\/]+={0,2}$/;

// Wrapper geometry is compared exactly: every number is a plain decimal (at most 7 integer and 6
// fraction digits, no sign or exponent, px allowed on lengths) held as a BigInt fraction, and every
// comparison is an exact cross-multiplied equality. No tolerance exists, so no sub-pixel or tiny-viewBox
// crop can pass as equal (D85 security re-review). null when the text is outside that grammar.
function svgExactDecimal(raw, allowPx) {
  const m = (allowPx ? SVG_LENGTH_RE : /^(\d{1,7})(?:\.(\d{1,6}))?$/).exec(raw);
  if (!m) return null;
  const fraction = m[2] || "";
  return { n: BigInt(m[1] + fraction), d: 10n ** BigInt(fraction.length) };
}
const svgExactEq = (a, b) => a.n * b.d === b.n * a.d;
const svgExactMul = (a, b) => ({ n: a.n * b.n, d: a.d * b.d });
const svgAtLeastOne = a => a.n >= a.d;

// True only when the SVG provably draws the whole raster, edge to edge in its viewport: nothing
// clipped, offset, letterboxed or stretched. Then the raw bytes are exactly what the SVG shows.
// Every dimension must be at least 1; anything unproven is false and the canvas renders what the
// SVG actually displays (D85 security review).
function svgWrapperGeometryOk(root, image, natural) {
  // A present length: an exact decimal >= 1. Absent: null. Anything else: false.
  const length = (el, attr) => {
    const raw = el.getAttributeNS(null, attr);
    if (raw === null) return null;
    const v = svgExactDecimal(raw, true);
    return v && svgAtLeastOne(v) ? v : false;
  };
  const outerW = length(root, "width"), outerH = length(root, "height");
  if (outerW === false || outerH === false) return false;
  // User space: the viewBox, exactly at 0 0; without one, an explicit outer size on both sides.
  let userW, userH;
  const viewBox = root.getAttributeNS(null, "viewBox");
  if (viewBox !== null) {
    const parts = SVG_VIEWBOX_RE.exec(viewBox);
    const vb = parts ? parts.slice(1, 5).map(p => svgExactDecimal(p, false)) : [];
    if (vb.length !== 4 || vb.some(v => !v) || vb[0].n !== 0n || vb[1].n !== 0n ||
        !svgAtLeastOne(vb[2]) || !svgAtLeastOne(vb[3])) {
      return false;
    }
    [userW, userH] = [vb[2], vb[3]];
    // An outer size on both sides must have exactly the viewBox's aspect: uniform scale, no letterbox.
    if (outerW && outerH && !svgExactEq(svgExactMul(outerW, userH), svgExactMul(outerH, userW))) return false;
  } else {
    if (!outerW || !outerH) return false;
    [userW, userH] = [outerW, outerH];
  }
  // The image exactly at the user-space origin.
  for (const attr of ["x", "y"]) {
    const raw = image.getAttributeNS(null, attr);
    if (raw === null) continue;
    const v = svgExactDecimal(raw, true);
    if (!v || v.n !== 0n) return false;
  }
  const w = length(image, "width"), h = length(image, "height");
  if (w === false || h === false) return false;
  const nw = { n: BigInt(natural.w), d: 1n }, nh = { n: BigInt(natural.h), d: 1n };
  // The raster has exactly the user space's aspect (default meet: no crop, no bars).
  if (!svgExactEq(svgExactMul(nw, userH), svgExactMul(nh, userW))) return false;
  // The image box is exactly the user space. An auto side follows the natural aspect, so with the
  // aspect equal above, one exact side fixes the other; with both auto the natural size must match.
  if (w && h) return svgExactEq(w, userW) && svgExactEq(h, userH);
  if (w) return svgExactEq(w, userW);
  if (h) return svgExactEq(h, userH);
  return svgExactEq(nw, userW) && svgExactEq(nh, userH);
}

// The raster inside an SVG that is nothing but one <image href="data:image/png|jpeg|webp;base64,...">
// (title/desc/metadata and an empty <defs> allowed) whose geometry is provably the whole viewport, as its
// exact decoded bytes: no canvas, no 4096 px cap. Anything else (shapes, text, groups, styles, filters,
// a second image, any crop, offset, letterbox or unproven size) returns null and keeps the canvas
// rasterizer. The bytes must decode within 25 MiB and their own header must give the natural size.
function svgEmbeddedRaster(text) {
  if (typeof DOMParser !== "function" || typeof atob !== "function") return null;
  let doc;
  try { doc = new DOMParser().parseFromString(text, "image/svg+xml"); } catch (_) { return null; }
  const root = doc && doc.documentElement;
  if (!root || doc.doctype || root.localName !== "svg" || root.namespaceURI !== SVG_NS || !root.children ||
      doc.getElementsByTagName("parsererror").length || !svgOnlyAllowedAttrs(root, SVG_WRAPPER_ROOT_ATTRS)) {
    return null;
  }
  const visual = Array.from(root.children).filter(el => !isSvgInert(el));
  const image = visual[0];
  if (visual.length !== 1 || image.namespaceURI !== SVG_NS || image.localName !== "image" ||
      !svgOnlyAllowedAttrs(image, SVG_WRAPPER_IMAGE_ATTRS, true) ||
      Array.from(image.children).some(el => !(el.namespaceURI === SVG_NS && (el.localName === "title" || el.localName === "desc")))) {
    return null;
  }
  // href in no namespace (SVG 2) or in the actual XLink namespace; both present is ambiguous across
  // engines, so it takes the canvas path.
  const plainHref = image.getAttributeNS(null, "href");
  const xlinkHref = image.getAttributeNS(XLINK_NS, "href");
  if (plainHref !== null && xlinkHref !== null) return null;
  const href = plainHref ?? xlinkHref;
  const m = SVG_DATA_URL_PREFIX_RE.exec(href || "");
  if (!m) return null;
  const type = "image/" + m[1];
  const b64 = href.slice(m[0].length);
  if (b64.length % 4 !== 0 || Math.floor(b64.length * 3 / 4) > LIGHTBOX_EMBEDDED_MAX_BYTES + 2 ||
      !SVG_BASE64_RE.test(b64)) {
    return null;
  }
  let binary;
  try { binary = atob(b64); } catch (_) { return null; }
  if (!binary.length || binary.length > LIGHTBOX_EMBEDDED_MAX_BYTES) return null;
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  const natural = nativeImageSize(bytes, type);
  if (!natural || !svgWrapperGeometryOk(root, image, natural)) return null;
  return new Blob([bytes], { type });
}

// What the lightbox shows and shares for an image: rasters as they are; an SVG wrapper as its native
// raster; any other SVG as its PNG rendering.
async function lightboxDisplayImage(blob, name = "") {
  if (LIGHTBOX_NATIVE_TYPES.has(blob.type) || !isSvgImage(blob, name)) return blob;
  return svgEmbeddedRaster(await blob.text()) || lightboxPng(blob, name, true);
}

function lightboxRasterScale(width, height, preferred) {
  return Math.min(preferred, LIGHTBOX_PNG_MAX_SIDE / Math.max(width, height),
    Math.sqrt(LIGHTBOX_PNG_MAX_PIXELS / (width * height)));
}

function svgLength(value) {
  const m = /^\s*(\d*\.?\d+(?:e[+-]?\d+)?)\s*(?:px)?\s*$/i.exec(value || "");
  const n = m ? parseFloat(m[1]) : 0;
  return Number.isFinite(n) && n > 0 ? n : 0;
}

function lightboxPngBackground() {
  try {
    return getComputedStyle(document.documentElement).getPropertyValue("--bg").trim() || "#FFFFFF";
  } catch (_) {
    return "#FFFFFF";
  }
}

// iOS taints a canvas that drew an SVG with <foreignObject>; the retry keeps each label as plain SVG text.
function isDarkColor(color) {
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec((color || "").trim());
  if (!hex) return false;
  const h = hex[1].length === 3 ? hex[1].replace(/./g, c => c + c) : hex[1];
  const [r, g, b] = [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16));
  return 0.299 * r + 0.587 * g + 0.114 * b < 128;
}

function flattenSvgForeignObjects(doc, background) {
  const ns = "http://www.w3.org/2000/svg";
  const fallbackFill = isDarkColor(background) ? "#F2F0EC" : "#1A1A18";
  for (const fo of Array.from(doc.getElementsByTagNameNS(ns, "foreignObject"))) {
    const label = (fo.textContent || "").replace(/\s+/g, " ").trim().slice(0, 300);
    if (label) {
      const num = name => parseFloat(fo.getAttribute(name)) || 0;
      const styled = [fo, ...Array.from(fo.getElementsByTagName("*"))]
        .map(el => /(?:^|;)\s*color\s*:\s*([^;!]+)/i.exec(el.getAttribute("style") || ""))
        .find(Boolean);
      const fill = styled ? styled[1].trim().replace(/[^#a-z0-9(),.%\s-]/gi, "") : "";
      const text = doc.createElementNS(ns, "text");
      text.setAttribute("x", String(num("x") + num("width") / 2));
      text.setAttribute("y", String(num("y") + num("height") / 2));
      text.setAttribute("text-anchor", "middle");
      text.setAttribute("dominant-baseline", "central");
      text.setAttribute("font-family", "-apple-system, system-ui, Helvetica, Arial, sans-serif");
      text.setAttribute("font-size", "14");
      text.setAttribute("fill", fill || fallbackFill);
      text.textContent = label;
      fo.replaceWith(text);
    } else {
      fo.remove();
    }
  }
}

// Gives the root <svg> an explicit pixel size (viewBox kept or added) so every engine decodes it
// at the output size: crisp at 2x, capped for iOS canvas limits, never 0x0.
function prepareSvgForRaster(text, flatten, background) {
  const doc = new DOMParser().parseFromString(text, "image/svg+xml");
  const root = doc.documentElement;
  if (!root || root.localName !== "svg" || doc.getElementsByTagName("parsererror").length) {
    throw new Error("Image conversion failed");
  }
  const vb = (root.getAttribute("viewBox") || "").trim().split(/[\s,]+/).map(Number);
  const hasViewBox = vb.length === 4 && vb.every(Number.isFinite) && vb[2] > 0 && vb[3] > 0;
  let width = svgLength(root.getAttribute("width"));
  let height = svgLength(root.getAttribute("height"));
  if (hasViewBox) {
    if (!width && !height) { width = vb[2]; height = vb[3]; }
    else if (!width) width = height * vb[2] / vb[3];
    else if (!height) height = width * vb[3] / vb[2];
  }
  width = width || 300;
  height = height || 150;
  if (!hasViewBox) root.setAttribute("viewBox", `0 0 ${width} ${height}`);
  const scale = lightboxRasterScale(width, height, LIGHTBOX_SVG_SCALE);
  const outWidth = Math.max(1, Math.round(width * scale));
  const outHeight = Math.max(1, Math.round(height * scale));
  root.setAttribute("width", String(outWidth));
  root.setAttribute("height", String(outHeight));
  const hasForeignObject = doc.getElementsByTagNameNS("http://www.w3.org/2000/svg", "foreignObject").length > 0;
  if (flatten) flattenSvgForeignObjects(doc, background);
  return {
    text: new XMLSerializer().serializeToString(doc), width: outWidth, height: outHeight, hasForeignObject,
  };
}

async function drawLightboxPng(blob, size, background) {
  const objectUrl = URL.createObjectURL(blob);
  try {
    const image = new Image();
    const loaded = typeof image.decode === "function" ? null : new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = () => reject(new Error("Image conversion failed"));
    });
    image.src = objectUrl;
    await (loaded || image.decode());
    let width = size?.width, height = size?.height;
    if (!width || !height) {
      if (!image.naturalWidth || !image.naturalHeight) throw new Error("Image conversion failed");
      const scale = lightboxRasterScale(image.naturalWidth, image.naturalHeight, 1);
      width = Math.max(1, Math.round(image.naturalWidth * scale));
      height = Math.max(1, Math.round(image.naturalHeight * scale));
    }
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Image conversion failed");
    if (background) {
      context.fillStyle = background;
      context.fillRect(0, 0, width, height);
    }
    context.drawImage(image, 0, 0, width, height);
    return await new Promise((resolve, reject) => {
      canvas.toBlob(png => png ? resolve(png) : reject(new Error("Image conversion failed")), "image/png");
    });
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

// A PNG for the clipboard. An SVG wrapper gives its embedded PNG untouched (JPEG/WebP via canvas);
// other SVG renders at 2x on a canvas. `vector` says the wrapper check already ran and failed.
async function lightboxPng(blob, name = "", vector = false) {
  if (blob.type === "image/png") return blob;
  if (LIGHTBOX_NATIVE_TYPES.has(blob.type) || !isSvgImage(blob, name)) return drawLightboxPng(blob, null, null);
  // The SVG only ever loads as an <img> from a blob: URL, so its scripts and external references never run.
  const text = await blob.text();
  const embedded = vector ? null : svgEmbeddedRaster(text);
  if (embedded) return embedded.type === "image/png" ? embedded : drawLightboxPng(embedded, null, null);
  const background = lightboxPngBackground();
  const svg = prepareSvgForRaster(text, false, background);
  const draw = prepared => drawLightboxPng(new Blob([prepared.text], { type: "image/svg+xml" }), prepared, background);
  try {
    return await draw(svg);
  } catch (error) {
    if (!svg.hasForeignObject) throw error;
    return draw(prepareSvgForRaster(text, true, background));
  }
}

// Copy and Share use only the untouched original, never a preview.
function lightboxCachedImage(url) {
  if (lightboxRaster?.href === url.href) return lightboxRaster.image;
  const entry = _mediaBlobCache.get(url.href);
  return entry?.variant === "original" ? entry.blob : null;
}

// Swaps the on-screen SVG for a raster (its native embedded image, else its PNG rendering) so a native
// long-press copies or saves an image, not SVG. Called from renderLightbox, before openLightboxUrls
// marks the lightbox open.
async function showLightboxSvgAsPng(src) {
  const url = lightboxMediaUrl(src);
  if (!url) return;
  try {
    const image = await lightboxDisplayImage(await fetchLightboxImage(url), url.pathname);
    if (lightboxImageUrl()?.href !== url.href || !LIGHTBOX_NATIVE_TYPES.has(image.type)) return;
    clearLightboxRaster();
    lightboxRaster = { href: url.href, image, objectUrl: URL.createObjectURL(image) };
    setLightboxImg(lightboxRaster.objectUrl, true);
  } catch (_) {
    // The SVG stays on screen; Copy and Share retry the conversion and report failure.
  }
}

function lightboxActionFeedback(button, label, message) {
  clearTimeout(button._feedbackTimer);
  button.textContent = message;
  button._feedbackTimer = setTimeout(() => { button.textContent = label; }, 1600);
}

async function copyLightboxImage() {
  const url = lightboxImageUrl();
  const button = document.getElementById("lightboxCopy");
  if (!url || !navigator.clipboard?.write || typeof ClipboardItem !== "function") {
    lightboxActionFeedback(button, "Copy", "Can't copy");
    return;
  }
  button.disabled = true;
  try {
    const cached = lightboxCachedImage(url);
    const pngBlobPromise = cached
      ? lightboxPng(cached)
      : fetchLightboxImage(url).then(blob => lightboxPng(blob, url.pathname));
    // The clipboard write must start before the click's user activation is lost.
    pngBlobPromise.catch(() => {});
    await navigator.clipboard.write([new ClipboardItem({ "image/png": pngBlobPromise })]);
    if (lightboxImageUrl()?.href === url.href) lightboxActionFeedback(button, "Copy", "Copied");
  } catch (_) {
    if (lightboxImageUrl()?.href === url.href) lightboxActionFeedback(button, "Copy", "Can't copy");
  } finally {
    button.disabled = false;
  }
}

async function shareLightboxImage() {
  const url = lightboxImageUrl();
  const button = document.getElementById("lightboxShare");
  if (!url) {
    lightboxActionFeedback(button, "Share", "Can't share");
    return;
  }
  button.disabled = true;
  try {
    const basename = url.pathname.split("/").pop().replace(/[^a-z0-9._-]/gi, "-").replace(/^\.+/, "").slice(0, 80) || "image";
    const fetched = lightboxCachedImage(url) || await fetchLightboxImage(url);
    // SVG is shared as a photo (its native embedded raster, else a PNG): the share sheet then offers
    // Copy, Save Image, Messages and Discord.
    const blob = await lightboxDisplayImage(fetched, basename);
    if (isSvgImage(blob) || (blob.type !== fetched.type && !LIGHTBOX_NATIVE_TYPES.has(blob.type))) {
      throw new Error("Image conversion failed");
    }
    const extension = {
      "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/heic": ".heic",
    }[blob.type];
    const stem = blob !== fetched || isSvgImage(fetched, basename) ? (basename.replace(/\.svg$/i, "") || "image") : basename;
    const name = extension && !stem.toLowerCase().endsWith(extension) ? stem + extension : stem;
    const file = new File([blob], name, { type: blob.type });
    if (lightboxImageUrl()?.href !== url.href) return;
    try {
      if (navigator.canShare?.({ files: [file] })) {
        await navigator.share({ files: [file] });
        return;
      }
    } catch (e) {
      if (e.name === "AbortError") return;
    }
    const objectUrl = URL.createObjectURL(file);
    const link = document.createElement("a");
    try {
      link.href = objectUrl;
      link.download = file.name;
      document.body.appendChild(link);
      link.click();
    } finally {
      link.remove();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    }
  } catch (_) {
    if (lightboxImageUrl()?.href === url.href) lightboxActionFeedback(button, "Share", "Can't share");
  } finally {
    button.disabled = false;
  }
}

function stepLightbox(delta) {
  if (lightboxUrls.length < 2) return;
  lightboxIdx = (lightboxIdx + delta + lightboxUrls.length) % lightboxUrls.length;
  renderLightbox();
}

function closeLightbox() {
  const lb = document.getElementById("lightbox");
  lb.classList.remove("open", "chrome-hidden");
  clearLightboxEdgeBg();
  lb.setAttribute("aria-hidden", "true");
  document.getElementById("lightboxDiagramWrap").classList.remove("open");
  const diag = document.getElementById("lightboxDiagram");
  if (diag) diag.src = "about:blank";
  document.getElementById("lightboxStage").classList.remove("is-tall");
  resetLightboxZoom(false);
  clearLightboxRaster();
  const img = document.getElementById("lightboxImg");
  if (typeof unwatchImageLoad === "function") unwatchImageLoad(img);
  // A download or decode landing after close never touches the image; reopening always loads afresh (an
  // identical src can stall without a load event), and a composer preview's bytes are dropped.
  lightboxImgEpoch++;
  img.removeAttribute("src");
  _releaseRetiredUrl();
  syncLightboxHd();
  document.getElementById("lightboxStage").removeAttribute("data-img");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  const back = lightboxReturnFocus;
  lightboxReturnFocus = null;
  if (back && back.isConnected && typeof back.focus === "function") back.focus({ preventScroll: true });
}

(function bindLightboxGestures() {
  const stage = document.getElementById("lightboxStage");
  const lb = document.getElementById("lightbox");
  const img = document.getElementById("lightboxImg");
  // "decide" (1 finger, undecided) | "own" (nothing to scroll: ours) | "native" (the scroller pans)
  // | "pinch" | "dismiss" | "swipe"
  let mode = null;
  let startX = 0, startY = 0;
  let startDist = 1, pinchScale = 1, pinchOrigin = null, pinchPoint = null, pinchWidth = 0, pinchLive = null;
  let lastTapTime = 0, singleTapTimer = null, touchStartedAt = 0, moved = false;

  const touchDist = (t0, t1) => Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY);
  const touchMid = (t0, t1) => lightboxStagePoint((t0.clientX + t1.clientX) / 2, (t0.clientY + t1.clientY) / 2);

  function startPinch(touches) {
    if (mode === "dismiss" || mode === "swipe") clearLightboxDrag(false);
    mode = "pinch";
    moved = true;
    startDist = touchDist(touches[0], touches[1]) || 1;
    pinchScale = lbScale;
    pinchOrigin = lightboxImgOrigin();
    pinchPoint = touchMid(touches[0], touches[1]);
    pinchWidth = img.offsetWidth || 0;
    pinchLive = { scale: lbScale, x: pinchOrigin.x, y: pinchOrigin.y };
  }

  // Live pinch: a transform over the settled layout, so tracking stays at 60fps. It never outlives the gesture.
  function movePinch(touches) {
    const next = Math.max(1, Math.min(LIGHTBOX_MAX_SCALE, pinchScale * (touchDist(touches[0], touches[1]) / startDist)));
    const ratio = next / pinchScale;
    const mid = touchMid(touches[0], touches[1]);
    const x = mid.x - (pinchPoint.x - pinchOrigin.x) * ratio;
    const y = mid.y - (pinchPoint.y - pinchOrigin.y) * ratio;
    pinchLive = { scale: next, x, y, w: pinchWidth * ratio };
    setLightboxTransform(`translate3d(${(x - pinchOrigin.x).toFixed(1)}px, ${(y - pinchOrigin.y).toFixed(1)}px, 0) scale(${ratio.toFixed(4)})`);
  }

  // Settle: the pinched size becomes real layout width/height at scale(1), crisp from the full bitmap.
  function settlePinch() {
    const live = pinchLive;
    pinchLive = null;
    if (live) commitLightboxZoom(live.scale, live.x, live.y, { x: live.x, y: live.y, w: live.w ?? pinchWidth }, true);
  }

  stage.addEventListener("touchstart", e => {
    if (lightboxMode !== "image") return;
    if (e.touches.length >= 2) {
      if (e.cancelable) e.preventDefault();
      startPinch(e.touches);
    } else if (e.touches.length === 1) {
      moved = false;
      touchStartedAt = Date.now();
      startX = e.touches[0].clientX;
      startY = e.touches[0].clientY;
      mode = "decide";
    }
  }, {passive: false});

  stage.addEventListener("touchmove", e => {
    if (lightboxMode !== "image" || !mode) return;
    if (e.touches.length >= 2) {
      if (e.cancelable) e.preventDefault();
      if (mode !== "pinch") startPinch(e.touches);
      movePinch(e.touches);
      return;
    }
    if (e.touches.length !== 1 || mode === "native" || mode === "pinch") return;
    const dx = e.touches[0].clientX - startX;
    const dy = e.touches[0].clientY - startY;
    if (Math.hypot(dx, dy) > 6) moved = true;
    // Decided on the first move: iOS lets a page cancel native scrolling only there.
    if (mode === "decide") {
      const isTall = stage.classList.contains("is-tall");
      const scrollTop = stage.scrollTop || 0;
      if (isTall && (dy < 0 || scrollTop > 1)) {
        mode = "native";
        return;
      }
      if (lbScale <= 1 && !isTall) mode = "own";
      else if (lbScale <= 1 && Math.abs(dx) > Math.abs(dy) && lightboxUrls.length > 1) mode = "swipe";
      else if (lbScale <= 1 && isTall && scrollTop <= 1 && dy > 0) {
        // D168: own downward pull at top of a tall image on the first touchmove so iOS never chains scroll behind.
        mode = (dy > 14 && dy > Math.abs(dx) * 1.3) ? "dismiss" : "own";
      }
      else { mode = "native"; return; }
    }
    if (e.cancelable) e.preventDefault();
    if (mode === "own") {
      if (Math.abs(dy) > Math.abs(dx) && dy > 10) mode = "dismiss";
      else if (Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > 12 && lightboxUrls.length > 1) mode = "swipe";
      else return;
    }
    if (mode === "dismiss") {
      lbDragX = dx * 0.35;
      lbDragY = Math.max(0, dy);
      const alpha = Math.max(0.2, 0.96 * (1 - lbDragY / 420));
      applyLightboxBg(alpha);
      setLightboxTransform(`translate3d(${lbDragX.toFixed(1)}px, ${lbDragY.toFixed(1)}px, 0)`);
    } else if (mode === "swipe") {
      lbDragX = dx * 0.65;
      lbDragY = 0;
      setLightboxTransform(`translate3d(${lbDragX.toFixed(1)}px, 0px, 0)`);
    }
  }, {passive: false});

  lb.addEventListener("touchmove", e => {
    if (!lb.classList.contains("open")) return;
    const target = e.target;
    const insideScroll = !!(target && typeof target.closest === "function" && target.closest("#lightboxStage, #lightboxDiagramWrap"));
    if (!insideScroll && e.cancelable) e.preventDefault();
  }, {passive: false});

  stage.addEventListener("touchend", e => {
    if (lightboxMode !== "image") return;
    if (mode === "pinch") {
      // Lifting one finger settles the zoom; the other finger then does nothing until lifted.
      if (e.touches.length < 2) { settlePinch(); mode = null; }
      return;
    }
    if (e.touches.length) return;
    const ended = mode;
    mode = null;
    if (!ended) return;
    if (!moved && Date.now() - touchStartedAt < 290) {
      if (ended === "dismiss" || ended === "swipe") clearLightboxDrag(false);
      const now = Date.now();
      if (now - lastTapTime < 290) {
        lastTapTime = 0;
        if (singleTapTimer) { clearTimeout(singleTapTimer); singleTapTimer = null; }
        const p = lightboxStagePoint(startX, startY);
        if (lbScale > 1.05) zoomLightboxAt(1, p.x, p.y, p.x, p.y, true);
        else zoomLightboxAt(2.5, p.x, p.y, (stage.clientWidth || 0) / 2, (stage.clientHeight || 0) / 2, true);
      } else {
        lastTapTime = now;
        if (singleTapTimer) clearTimeout(singleTapTimer);
        singleTapTimer = setTimeout(() => {
          singleTapTimer = null;
          if (lb.classList.contains("open")) lb.classList.toggle("chrome-hidden");
        }, 295);
      }
    } else if (ended === "dismiss") {
      if (lbDragY > 85) { closeLightbox(); return; }
      clearLightboxDrag(true);
    } else if (ended === "swipe") {
      const dx = lbDragX;
      clearLightboxDrag(true);
      if (dx < -45) stepLightbox(1);
      else if (dx > 45) stepLightbox(-1);
    }
  }, {passive: true});

  stage.addEventListener("touchcancel", () => {
    if (mode === "pinch") settlePinch();
    else if (mode === "dismiss" || mode === "swipe") clearLightboxDrag(true);
    mode = null;
  }, {passive: true});

  // Desktop / trackpad: wheel zooms what fits; once it overflows, the wheel scrolls and ctrl+wheel
  // (trackpad pinch) zooms. Each step commits real layout size.
  stage.addEventListener("wheel", e => {
    if (lightboxMode !== "image" || !lb.classList.contains("open")) return;
    const overflows = stage.scrollHeight > stage.clientHeight + 1 || stage.scrollWidth > stage.clientWidth + 1;
    if (overflows && !e.ctrlKey) return;
    e.preventDefault();
    const p = lightboxStagePoint(e.clientX || 0, e.clientY || 0);
    zoomLightboxAt(lbScale * (e.deltaY < 0 ? 1.18 : 0.85), p.x, p.y);
  }, {passive: false});
  img.addEventListener("load", () => {
    if (lightboxMode === "image") layoutLightboxImage({ resetScroll: !lbHdSwap });
    lbHdSwap = false;
  });
  img.addEventListener("transitionend", () => img.classList.remove("anim"));
  if (typeof window.addEventListener === "function") {
    window.addEventListener("resize", () => { if (lb.classList.contains("open")) layoutLightboxImage({ resetScroll: false }); });
  }
  document.addEventListener("keydown", e => {
    if (!lb.classList.contains("open")) return;
    if (e.key === "Escape") closeLightbox();
    else if (e.key === "ArrowRight") stepLightbox(1);
    else if (e.key === "ArrowLeft") stepLightbox(-1);
  });
})();
