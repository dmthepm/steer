/* ---- Shared UI primitives (zero-build, plain globals) ----
 * One implementation of each recurring gesture/card, reused by settings.js, ui_helpers.js,
 * detail.js, app.js and activity.js. Nothing here touches the DOM at load time.
 *
 *   bindSheetSwipeDown(panel, opts)   swipe a bottom sheet down to dismiss (spring back otherwise)
 *   bindSwipeUpDismiss(el, onDismiss) flick a top bar (toast / Undo bar) up to dismiss
 *   resetSwipeUp(el)                  clear any in-flight swipe-up transform + timer on el
 *   renderReceiptCard(opts)           calm neutral "You sent" / "You replied" receipt (3-line clamp)
 *   toggleReceiptCard(el)             expand / collapse a clamped receipt
 *   watchImageLoad(img, host)         calm skeleton, quiet retries, then "Tap to retry"
 *   unwatchImageLoad / releaseImageWatches(root)  end one watch / every watch inside a closing view
 *   registerEscapeLayer(layer)        one shared Escape router: closes the topmost open layer (sheet, then page)
 *   openDialogFocus(el, first) / restoreDialogFocus(el)  move focus into a dialog and hand it back on close
 */

/**
 * Bottom-sheet swipe-down-to-dismiss. Returns { reset } so the owner can clear transforms and
 * pending close/spring timers when it opens or closes the sheet programmatically.
 *   opts.isOpen()        -> boolean; gestures are ignored while closed
 *   opts.backdrop        -> element whose opacity follows the drag (optional)
 *   opts.canStart(e)     -> boolean; e.g. only from the grabber or when content is scrolled to top
 *   opts.onDismiss()     -> called once the slide-out finishes
 */
function bindSheetSwipeDown(panel, opts = {}) {
  const noop = { reset() {} };
  if (!panel || typeof panel.addEventListener !== "function") return noop;
  if (panel._sheetSwipe) return panel._sheetSwipe;
  const isOpen = typeof opts.isOpen === "function" ? opts.isOpen : () => true;
  const canStart = typeof opts.canStart === "function" ? opts.canStart : () => true;
  const onDismiss = typeof opts.onDismiss === "function" ? opts.onDismiss : () => {};
  const backdrop = opts.backdrop || null;
  let closeTimer = null, springTimer = null;
  let startX = 0, startY = 0, startTime = 0, dy = 0;
  let tracking = false, dragging = false;

  const clearTimers = () => {
    if (closeTimer) { clearTimeout(closeTimer); closeTimer = null; }
    if (springTimer) { clearTimeout(springTimer); springTimer = null; }
  };
  const reset = () => {
    clearTimers();
    tracking = false;
    dragging = false;
    panel.style.transform = "";
    panel.style.transition = "";
    if (backdrop) {
      backdrop.style.opacity = "";
      backdrop.style.transition = "";
    }
  };

  panel.addEventListener("touchstart", e => {
    if (!isOpen() || !e.touches || e.touches.length !== 1) return;
    if (springTimer) { clearTimeout(springTimer); springTimer = null; }
    if (!canStart(e)) return;
    const t = e.touches[0];
    startX = t.clientX;
    startY = t.clientY;
    startTime = Date.now();
    dy = 0;
    dragging = false;
    tracking = true;
  }, { passive: true });

  panel.addEventListener("touchmove", e => {
    if (!tracking || !e.touches || !e.touches.length) return;
    const t = e.touches[0];
    const deltaY = t.clientY - startY;
    const deltaX = Math.abs(t.clientX - startX);
    if (!dragging) {
      if (deltaY <= 8) return;
      if (deltaX > deltaY) { tracking = false; return; }
      dragging = true;
      panel.style.transition = "none";
      if (backdrop) backdrop.style.transition = "none";
    }
    if (e.cancelable && typeof e.preventDefault === "function") e.preventDefault();
    dy = Math.max(0, deltaY);
    panel.style.transform = `translateY(${dy}px)`;
    if (backdrop) {
      const ratio = Math.min(1, dy / 280);
      backdrop.style.opacity = String(Math.max(0.15, 1 - ratio * 0.75));
    }
  }, { passive: false });

  const finish = (cancelled = false) => {
    if (!tracking) return;
    tracking = false;
    if (!dragging) return;
    dragging = false;
    const elapsed = Math.max(1, Date.now() - startTime);
    const velocity = dy / elapsed;
    const shouldClose = !cancelled && (dy >= 72 || (dy >= 28 && velocity >= 0.45));
    clearTimers();
    if (shouldClose) {
      panel.style.transition = "transform 0.16s ease-out";
      panel.style.transform = "translateY(100%)";
      if (backdrop) {
        backdrop.style.transition = "opacity 0.16s ease-out";
        backdrop.style.opacity = "0";
      }
      closeTimer = setTimeout(() => {
        closeTimer = null;
        onDismiss();
      }, 150);
    } else {
      panel.style.transition = "transform 0.2s cubic-bezier(0.22, 1, 0.36, 1)";
      panel.style.transform = "translateY(0)";
      if (backdrop) {
        backdrop.style.transition = "opacity 0.2s ease";
        backdrop.style.opacity = "";
      }
      springTimer = setTimeout(() => {
        springTimer = null;
        if (isOpen()) reset();
      }, 210);
    }
  };

  panel.addEventListener("touchend", () => finish(false), { passive: true });
  // touchcancel (an iOS system gesture or alert stole the touch) always springs back, never dismisses.
  panel.addEventListener("touchcancel", () => finish(true), { passive: true });
  panel._sheetSwipe = { reset };
  return panel._sheetSwipe;
}

/** Clear any swipe-up transform and pending spring/dismiss timer on el. */
function resetSwipeUp(el) {
  if (!el || !el.style) return;
  if (el._swipeTimer) {
    clearTimeout(el._swipeTimer);
    el._swipeTimer = null;
  }
  el.style.transform = "";
  el.style.opacity = "";
  el.style.transition = "";
}

/**
 * Flick-up-to-dismiss for a top bar (toast, Undo bar). Touches that start on a button are left
 * alone so Undo / View stay 1-tap.
 *   onDismiss()          -> called after the bar has slid away (remove the "show" state here)
 *   opts.isActive()      -> boolean; defaults to el.classList.contains("show")
 *   opts.onDismissStart()-> called the moment the flick commits (stop timers, cancel Undo here)
 */
function bindSwipeUpDismiss(el, onDismiss, opts = {}) {
  if (!el || typeof el.addEventListener !== "function") return false;
  if (el._swipeUpBound) return true;
  el._swipeUpBound = true;
  const isActive = typeof opts.isActive === "function" ? opts.isActive : () => el.classList.contains("show");
  const onStart = typeof opts.onDismissStart === "function" ? opts.onDismissStart : () => {};
  const done = typeof onDismiss === "function" ? onDismiss : () => {};
  let startX = 0, startY = 0, startTime = 0, dy = 0;
  let tracking = false, dragging = false;

  el.addEventListener("touchstart", e => {
    if (!isActive() || !e.touches || e.touches.length !== 1) return;
    if (e.target && e.target.closest && e.target.closest("button")) return;
    if (el._swipeTimer) {
      clearTimeout(el._swipeTimer);
      el._swipeTimer = null;
    }
    const t = e.touches[0];
    startX = t.clientX;
    startY = t.clientY;
    startTime = Date.now();
    dy = 0;
    dragging = false;
    tracking = true;
  }, { passive: true });

  el.addEventListener("touchmove", e => {
    if (!tracking || !e.touches || !e.touches.length) return;
    const t = e.touches[0];
    const deltaY = t.clientY - startY;
    const deltaX = Math.abs(t.clientX - startX);
    if (!dragging) {
      if (deltaY >= -6) return;
      if (deltaX > Math.abs(deltaY)) { tracking = false; return; }
      dragging = true;
      el.style.transition = "none";
    }
    if (e.cancelable && typeof e.preventDefault === "function") e.preventDefault();
    dy = Math.min(0, deltaY);
    // Measure the full gesture, but keep the bar within its CSS travel limit.
    el.style.transform = `translateY(max(var(--bar-lift, -130%), ${dy}px))`;
    el.style.opacity = String(Math.max(0.15, 1 + dy / 90));
  }, { passive: false });

  const finish = (cancelled = false) => {
    if (!tracking) return;
    tracking = false;
    if (!dragging) return;
    dragging = false;
    const elapsed = Math.max(1, Date.now() - startTime);
    const velocity = Math.abs(dy) / elapsed;
    const shouldDismiss = !cancelled && (dy <= -24 || (dy <= -12 && velocity >= 0.35));
    if (shouldDismiss) onStart();
    // Settle both release and cancellation before any inline transition can override CSS.
    if (typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches) {
      if (shouldDismiss) done();
      resetSwipeUp(el);
      return;
    }
    if (shouldDismiss) {
      el.style.transition = "transform 0.14s ease-out, opacity 0.14s ease-out";
      el.style.transform = "translateY(var(--bar-lift, -130%))";
      el.style.opacity = "0";
      el._swipeTimer = setTimeout(() => {
        el._swipeTimer = null;
        done();
        resetSwipeUp(el);
      }, 145);
    } else {
      el.style.transition = "transform 0.18s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.18s ease";
      el.style.transform = "translateY(0)";
      el.style.opacity = "";
      el._swipeTimer = setTimeout(() => {
        el._swipeTimer = null;
        if (isActive()) resetSwipeUp(el);
      }, 190);
    }
  };

  el.addEventListener("touchend", () => finish(false), { passive: true });
  el.addEventListener("touchcancel", () => finish(true), { passive: true });
  return true;
}

const RECEIPT_CLAMP_CHARS = 140;

/**
 * Calm neutral receipt for what the operator sent ("You sent" / "You replied" / "You chose A").
 * Text longer than ~3 lines is clamped with a Show full reply toggle. All text is escaped here;
 * opts.extraHtml must already be safe markup (e.g. link chips).
 *   { actor, meta, text, extraHtml }
 */
function renderReceiptCard(opts = {}) {
  const escape = typeof esc === "function" ? esc : (s => String(s));
  const text = String(opts.text || "");
  const isLong = text.length > RECEIPT_CLAMP_CHARS || (text.match(/\n/g) || []).length >= 2;
  const bodyHtml = text
    ? `<div class="closed-banner-body${isLong ? " is-clamped" : ""}"${isLong ? ' onclick="toggleReceiptCard(this)"' : ""}>${escape(text)}</div>`
    : "";
  const toggleHtml = isLong
    ? `<button class="closed-banner-toggle" type="button" aria-expanded="false" onclick="toggleReceiptCard(this)">Show full reply ▾</button>`
    : "";
  return `
    <div class="closed-banner is-you-receipt${isLong ? " is-collapsible" : ""}">
      <div class="closed-banner-head">
        <span class="closed-banner-actor">${escape(opts.actor || "You sent")}</span>
        ${opts.meta ? `<span class="closed-banner-meta">${escape(opts.meta)}</span>` : ""}
      </div>
      ${bodyHtml}
      ${toggleHtml}
      ${opts.extraHtml || ""}
    </div>`;
}

function toggleReceiptCard(el) {
  const banner = el && el.closest ? el.closest(".closed-banner.is-collapsible") : null;
  if (!banner) return;
  const body = banner.querySelector(".closed-banner-body");
  const btn = banner.querySelector(".closed-banner-toggle");
  if (!body) return;
  const expanded = body.classList.toggle("is-clamped") === false;
  if (btn) {
    btn.setAttribute("aria-expanded", expanded ? "true" : "false");
    btn.textContent = expanded ? "Show less ▴" : "Show full reply ▾";
  }
}

/* An attached visual never shows the browser's broken-image box. host[data-img] is "loading"
   (skeleton, image hidden), "ready" or "failed". A failed load retries the same URL at 0.5 s, 1.5 s
   and 4 s, then offers a quiet retry button; coming back to the foreground or online retries again.
   A watch ends when its view closes (unwatchImageLoad / releaseImageWatches) or its image leaves the
   DOM, so a hidden or detached view never fetches again; showing the view again watches afresh. */
const IMG_RETRY_DELAYS_MS = [500, 1500, 4000];
const _imgWatches = new Set();
let _imgWakeBound = false;

function _retryWatchedImages() {
  for (const w of _imgWatches) {
    if (!w.img.isConnected) unwatchImageLoad(w.img);
    else if (w.host.getAttribute("data-img") !== "ready") w.restart();
  }
}

function watchImageLoad(img, host = img && img.parentElement) {
  if (!img || !host || typeof img.addEventListener !== "function") return null;
  let w = img._imgWatch;
  if (!w) {
    w = img._imgWatch = { img, host, src: "", tries: 0, timer: null, btn: null };
    const live = () => w.src && img.getAttribute("src") === w.src;
    w.set = state => {
      w.host.setAttribute("data-img", state);
      if (state === "ready") _imgWatches.delete(w); else _imgWatches.add(w);
    };
    const reload = () => {
      clearTimeout(w.timer);
      w.timer = null;
      if (!img.isConnected) { unwatchImageLoad(img); return; }
      if (!live()) return;
      img.removeAttribute("src");
      img.setAttribute("src", w.src);
    };
    w.restart = () => {
      if (!live()) return;
      w.tries = 0;
      w.set("loading");
      reload();
    };
    // An error while a retry is already armed is the same failure seen twice (attach, then the event).
    w.fail = () => {
      if (!live() || w.timer) return;
      if (w.tries < IMG_RETRY_DELAYS_MS.length) {
        w.set("loading");
        w.timer = setTimeout(reload, IMG_RETRY_DELAYS_MS[w.tries++]);
      } else {
        w.set("failed");
      }
    };
    img.addEventListener("load", () => {
      if (!live()) return;
      clearTimeout(w.timer);
      w.timer = null;
      w.set("ready");
    });
    img.addEventListener("error", w.fail);
  }
  w.host = host;
  w.src = img.getAttribute("src") || "";
  w.tries = 0;
  clearTimeout(w.timer);
  w.timer = null;
  if (!w.btn || w.btn.parentNode !== host) {
    if (w.btn) w.btn.remove();
    w.btn = document.createElement("button");
    w.btn.type = "button";
    w.btn.className = "img-retry";
    w.btn.textContent = "Couldn’t load the visual. Tap to retry";
    w.btn.addEventListener("click", e => { e.stopPropagation(); w.restart(); });
    host.appendChild(w.btn);
  }
  const loaded = w.src && img.complete && img.naturalWidth > 0;
  w.set(loaded ? "ready" : "loading");
  // Its request already failed before we attached: the error event is gone, so start the retries now.
  if (w.src && img.complete && !loaded) w.fail();
  if (!_imgWakeBound && typeof document.addEventListener === "function") {
    _imgWakeBound = true;
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") _retryWatchedImages(); });
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("online", _retryWatchedImages);
      window.addEventListener("pageshow", _retryWatchedImages);
    }
  }
  return w;
}

// End a watch: no timer, no wake retry, no skeleton (data-img) and no retry button left behind.
function unwatchImageLoad(img) {
  const w = img && img._imgWatch;
  if (!w) return;
  clearTimeout(w.timer);
  w.timer = null;
  w.src = "";
  _imgWatches.delete(w);
  w.host.removeAttribute("data-img");
  if (w.btn) w.btn.remove();
  w.btn = null;
}

// A view closing or re-rendering ends every watch inside it (and any whose image already left the DOM).
function releaseImageWatches(root) {
  for (const w of [..._imgWatches]) {
    if (!w.img.isConnected || (root && root.contains(w.img))) unwatchImageLoad(w.img);
  }
}

/* ---- Shared Escape router ----
 * One document keydown listener closes the topmost open layer: sheets (rank >= 100) before pages.
 *   layer = { name, rank, isOpen() -> boolean, close() }
 * Owners that already claim Escape (lightbox, docks, the composer, the routine inspector, the reader / mix
 * capture handler) preventDefault or stopPropagation first, and the router then stays out of the way.
 * Escape typed into a text field belongs to that field; the router ignores it.
 */
const _escapeLayers = [];
let _escapeBound = false;

function _escapeTargetIsField(t) {
  if (!t || t.nodeType !== 1) return false;
  if (t.isContentEditable) return true;
  const tag = String(t.tagName || "").toUpperCase();
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  if (tag !== "INPUT") return false;
  const type = String(t.type || "text").toLowerCase();
  return !["button", "checkbox", "radio", "range", "submit", "reset", "color", "file"].includes(type);
}

function topEscapeLayer() {
  let top = null;
  for (const l of _escapeLayers) {
    let open = false;
    try { open = Boolean(l.isOpen()); } catch (_) { open = false; }
    if (open && (!top || l.rank > top.rank)) top = l;
  }
  return top;
}

function handleEscapeKey(ev) {
  if (!ev || ev.key !== "Escape" || ev.defaultPrevented) return false;
  if (typeof document !== "undefined" && document.querySelector && document.querySelector("#lightbox.open")) return false;
  if (_escapeTargetIsField(ev.target)) return false;
  const top = topEscapeLayer();
  if (!top) return false;
  ev.preventDefault();
  try { top.close(); } catch (_) {}
  return true;
}

function registerEscapeLayer(layer) {
  if (!layer || typeof layer.isOpen !== "function" || typeof layer.close !== "function") return;
  const i = _escapeLayers.findIndex(l => l.name === layer.name);
  const entry = { name: String(layer.name || ""), rank: Number(layer.rank) || 0, isOpen: layer.isOpen, close: layer.close };
  if (i >= 0) _escapeLayers[i] = entry;
  else _escapeLayers.push(entry);
  if (!_escapeBound && typeof document !== "undefined" && typeof document.addEventListener === "function") {
    _escapeBound = true;
    document.addEventListener("keydown", handleEscapeKey);
  }
}

/* Dialog focus: remember the opener, focus the first control inside, give focus back on close. */
function openDialogFocus(dialog, first) {
  if (!dialog) return;
  const active = typeof document !== "undefined" ? document.activeElement : null;
  if (active && active !== document.body && !dialog.contains(active)) dialog._returnFocus = active;
  const target = first || (dialog.querySelector && dialog.querySelector("button:not([disabled]), [href], input, select, textarea, [tabindex]:not([tabindex='-1'])"));
  if (target && typeof target.focus === "function") {
    try { target.focus({ preventScroll: true }); } catch (_) {}
  }
}

function restoreDialogFocus(dialog) {
  const back = dialog && dialog._returnFocus;
  if (dialog) dialog._returnFocus = null;
  if (back && back.isConnected && typeof back.focus === "function") {
    try { back.focus({ preventScroll: true }); } catch (_) {}
  }
}
