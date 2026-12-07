// Native GPUI Lightbox (role: "lightbox", Slice 3).
//
// Opened as openOverlay({ kind: "dialog", width, height, mod: "steer", props: { role: "lightbox",
// items, idx, title } }) with integer pixel sizes: 92% of the window in logical px (window px ÷
// settings().zoom), clamped to 640–1440 × 480–960, else 1040 × 760. Props carry only non-secret local cache
// paths (`data/steer/media/<hash>/<item>-<idx>.<ext>`), captions, indices and validated http(s)
// URLs — never tokens. The view shows the full-resolution image inside a dual-axis ScrollHandle
// viewport whose content is laid out at 1×–4× the viewport size, so scrolling pans for real.
//
// Keys: + / = zoom in, - zoom out, 0 reset, double-click toggles 1× ↔ 2×, ← / → step,
// o open externally (raster only: SVG stays inside GPUI's non-scripted renderer), Esc close. The lightbox never polls and never touches the Dock badge.

import * as kit from "gpui-kit";
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { appHome, closeOverlay, exec, openOverlay, settings, window as herdrWindow } from "herdr";
import { detectPlatform } from "./auth.js";
import { actionButton, iconBtn, logicalPx, openExternalUrl, safeHttpUrl, typeScale } from "./ui.js";

export const LIGHTBOX_ZOOMS = Object.freeze([1, 1.5, 2, 3, 4]);
export const LIGHTBOX_DIALOG = Object.freeze({ kind: "dialog", width: 1040, height: 760 });
export const LIGHTBOX_FRACTION = 0.92;
export const LIGHTBOX_BOUNDS = Object.freeze({ minW: 640, maxW: 1440, minH: 480, maxH: 960 });
const EXTERNAL_OK_RE = /\.(png|jpg|webp|gif)$/;
export const LIGHTBOX_MAX_ITEMS = 32;
export const DOUBLE_CLICK_MS = 350;
const HEADER_H = 46;
const FOOTER_H = 30;
const CONTROL_RE = /[\u0000-\u001F\u007F]/g;

export const SAFE_MEDIA_PATH_RE = /^data\/steer\/media\/[0-9a-f]{24}\/[0-9]{1,10}-[0-9]{1,10}\.(png|jpg|webp|gif|svg)$/;

/** Only `data/steer/media/<hash>/<item>-<idx>.<ext>`: no absolute paths, no `..`, nothing else. */
export function isSafeMediaPath(p) {
  const s = String(p ?? "");
  return SAFE_MEDIA_PATH_RE.test(s) && !s.includes("..");
}

function cleanText(raw, max) {
  return String(raw ?? "").replace(CONTROL_RE, " ").trim().slice(0, max);
}

function cleanUrl(raw) {
  const url = safeHttpUrl(raw);
  if (!url || url.length > 2048) return "";
  try {
    const u = new URL(url);
    return u.username || u.password ? "" : url;
  } catch {
    return "";
  }
}

/** Validate overlay props: unsafe paths are dropped, idx is clamped, text is bounded. */
export function sanitizeLightboxProps(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const list = Object.prototype.hasOwnProperty.call(src, "items") && Array.isArray(src.items) ? src.items : [];
  const items = [];
  for (const it of list.slice(0, LIGHTBOX_MAX_ITEMS)) {
    if (!it || typeof it !== "object" || !isSafeMediaPath(it.path)) continue;
    items.push({ path: String(it.path), caption: cleanText(it.caption, 200), url: cleanUrl(it.url) });
  }
  const n = Number(src.idx);
  const idx = items.length ? Math.max(0, Math.min(items.length - 1, Number.isInteger(n) ? n : 0)) : 0;
  return { items, idx, title: cleanText(src.title, 160) };
}

function positive(n) {
  const v = Number(n);
  return Number.isFinite(v) && v > 0 ? v : 0;
}

/** Integer px dialog size: 92% of the window (logical px), clamped; fallback 1040 × 760. */
export function lightboxDialogSize(win, zoomRaw) {
  const w = positive(win?.width ?? win?.size?.width);
  const h = positive(win?.height ?? win?.size?.height);
  if (!w || !h) return { width: LIGHTBOX_DIALOG.width, height: LIGHTBOX_DIALOG.height };
  const zoom = positive(zoomRaw) || 1;
  const b = LIGHTBOX_BOUNDS;
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, Math.round(v)));
  return {
    width: clamp((w / zoom) * LIGHTBOX_FRACTION, b.minW, b.maxW),
    height: clamp((h / zoom) * LIGHTBOX_FRACTION, b.minH, b.maxH),
  };
}

function currentDialogSize() {
  try {
    return lightboxDialogSize(herdrWindow(), settings()?.zoom);
  } catch {
    return { width: LIGHTBOX_DIALOG.width, height: LIGHTBOX_DIALOG.height };
  }
}

export function buildLightboxOverlay(props) {
  const clean = sanitizeLightboxProps(props);
  const size = currentDialogSize();
  return {
    kind: LIGHTBOX_DIALOG.kind,
    width: size.width,
    height: size.height,
    mod: "steer",
    props: { role: "lightbox", items: clean.items, idx: clean.idx, title: clean.title },
  };
}

/** Open the Lightbox dialog. Returns the overlay id, or null when there is nothing safe to show. */
export function openLightbox(props) {
  const spec = buildLightboxOverlay(props);
  if (!spec.props.items.length) return null;
  try {
    return openOverlay(spec) ?? null;
  } catch {
    return null;
  }
}

export class LightboxState {
  constructor(props) {
    const clean = sanitizeLightboxProps(props);
    this.items = clean.items;
    this.idx = clean.idx;
    this.title = clean.title;
    this.zoomIdx = 0;
    this.lastClickAt = 0;
    this.size = null;
  }

  get zoom() {
    return LIGHTBOX_ZOOMS[this.zoomIdx];
  }

  current() {
    return this.items[this.idx] || null;
  }

  zoomIn() {
    this.zoomIdx = Math.min(LIGHTBOX_ZOOMS.length - 1, this.zoomIdx + 1);
  }

  zoomOut() {
    this.zoomIdx = Math.max(0, this.zoomIdx - 1);
  }

  reset() {
    this.zoomIdx = 0;
  }

  /** Double-click: 1× ↔ 2× (any other zoom goes back to 1×). */
  toggleDouble() {
    this.zoomIdx = this.zoomIdx === 0 ? LIGHTBOX_ZOOMS.indexOf(2) : 0;
  }

  step(delta) {
    if (this.items.length < 2) return false;
    const n = this.items.length;
    this.idx = (this.idx + delta + n) % n;
    this.zoomIdx = 0;
    return true;
  }

  /** A click on the image: true when it completes a double-click (event count or 350 ms pair). */
  noteClick(event, now = Date.now()) {
    const count = Number(event?.click_count ?? event?.up?.click_count ?? event?.clickCount ?? 1);
    const isDouble = count >= 2 || (now - this.lastClickAt >= 0 && now - this.lastClickAt <= DOUBLE_CLICK_MS);
    this.lastClickAt = isDouble ? 0 : now;
    return isDouble;
  }

  /** Content box for the current zoom: the viewport scaled, so overflow pans in both axes. */
  contentSize() {
    const w = Math.max(240, Number(this.size?.width) || 960);
    const h = Math.max(180, (Number(this.size?.height) || 720) - HEADER_H - FOOTER_H);
    return { width: Math.round((w - 16) * this.zoom), height: Math.round((h - 16) * this.zoom) };
  }
}

export function lightboxKeyCommand(rawKey, modifiers = null) {
  const key = String(rawKey || "").toLowerCase();
  if (modifiers && (modifiers.control || modifiers.platform || modifiers.alt || modifiers.ctrl || modifiers.meta)) return null;
  switch (key) {
    case "+":
    case "=":
    case "plus":
    case "equal":
      return "zoom_in";
    case "-":
    case "minus":
      return "zoom_out";
    case "0":
      return "reset";
    case "left":
    case "arrowleft":
      return "prev";
    case "right":
    case "arrowright":
      return "next";
    case "escape":
      return "close";
    case "o":
      return "open";
    default:
      return null;
  }
}

/** Absolute path of a validated cache file, for the OS opener. */
export function lightboxLocalPath(item) {
  if (!item || !isSafeMediaPath(item.path)) return "";
  return `${appHome()}/${item.path}`;
}

/** Only cached raster images may leave GPUI; SVG is never handed to a browser or OS viewer. */
export function canOpenExternally(item) {
  return Boolean(item) && isSafeMediaPath(item.path) && EXTERNAL_OK_RE.test(item.path);
}

/** Open the current raster image in the OS viewer (argv only, never a shell); else its http(s) URL. */
export function openLightboxExternally(item) {
  if (!canOpenExternally(item)) return false;
  const local = lightboxLocalPath(item);
  if (local) {
    const os = detectPlatform();
    const [cmd, args] = os === "macos" ? ["open", [local]] : os === "windows" ? ["explorer", [local]] : ["xdg-open", [local]];
    exec(cmd, args).catch(() => null);
    return true;
  }
  return openExternalUrl(item?.url || "");
}

export function closeLightbox(v) {
  if (v.overlayId === null || v.overlayId === undefined) return false;
  try {
    closeOverlay(v.overlayId);
  } catch {
    // Already closed.
  }
  return true;
}

/** Route one lightbox command. Returns true when consumed. */
export function runLightboxCommand(v, cmd, cx) {
  const lb = v.lightbox;
  if (!lb || !cmd) return false;
  if (cmd === "close") return closeLightbox(v);
  if (cmd === "open") return openLightboxExternally(lb.current());
  if (cmd === "zoom_in") lb.zoomIn();
  else if (cmd === "zoom_out") lb.zoomOut();
  else if (cmd === "reset") lb.reset();
  else if (cmd === "prev") lb.step(-1);
  else if (cmd === "next") lb.step(1);
  else return false;
  cx.notify();
  return true;
}

export function handleLightboxKey(v, e, cx) {
  const key = e?.key ?? e?.keystroke?.key;
  const modifiers = e?.modifiers ?? e?.keystroke?.modifiers ?? null;
  return runLightboxCommand(v, lightboxKeyCommand(key, modifiers), cx);
}

function imageElement(path, w, h, ts) {
  const make = typeof kit.image === "function" ? kit.image : (typeof kit.img === "function" ? kit.img : null);
  if (!make) return div().text_size(ts.body).child("Images are not supported by this Herdr build.");
  let el = make(path).w(w).h(h);
  if (typeof el.object_fit === "function") el = el.object_fit("contain");
  return el;
}

/** Both axes scroll: prefer a single two-axis call, else one per axis. */
function dualScroll(el) {
  if (typeof el.overflow_scrollbar === "function") return el.overflow_scrollbar();
  if (typeof el.overflow_scroll === "function") return el.overflow_scroll();
  return el.overflow_x_scrollbar().overflow_y_scrollbar();
}

/** Pure renderer for role: "lightbox". */
export function renderLightbox(v, t) {
  const ts = typeScale();
  const lb = v.lightbox;
  const item = lb?.current() || null;
  const n = lb?.items.length || 0;
  const zoomLabel = `${lb ? lb.zoom : 1}×`;
  const root = v_flex()
    .id("steer-lightbox-root")
    .size_full()
    .min_h(0)
    .bg(t.canvas || t.background)
    .text_color(t.foreground)
    .track_focus(v.focusHandle)
    .on_size_change((size, cx) => {
      if (lb) lb.size = { width: logicalPx(size?.width), height: logicalPx(size?.height) };
      cx.notify();
    })
    .on_key_down((e, cx) => {
      if (handleLightboxKey(v, e, cx) && cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
    });

  const header = h_flex()
    .id("lightbox-header")
    .w_full()
    .h(HEADER_H)
    .px(12)
    .gap(8)
    .items_center()
    .justify_between()
    .flex_none()
    .bg(t.chrome || t.surface)
    .border_b(1)
    .border_color(t.border)
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .child(div().text_size(ts.cardTitle).font_semibold().truncate().child(lb?.title || "Attachments"))
        .child(div().text_size(ts.pill).text_color(t.muted).truncate().child(item?.caption || "")),
    )
    .child(
      h_flex()
        .gap(4)
        .items_center()
        .flex_none()
        .when(n > 1, (el) =>
          el.child(actionButton(t, { id: "lightbox-prev", label: "←", onClick: (_e, cx) => runLightboxCommand(v, "prev", cx) })),
        )
        .child(div().px(6).text_size(ts.sub).font_semibold().text_color(t.muted).child(n ? `${lb.idx + 1} / ${n}` : "0 / 0"))
        .when(n > 1, (el) =>
          el.child(actionButton(t, { id: "lightbox-next", label: "→", onClick: (_e, cx) => runLightboxCommand(v, "next", cx) })),
        )
        .child(actionButton(t, { id: "lightbox-zoom-out", label: "−", onClick: (_e, cx) => runLightboxCommand(v, "zoom_out", cx) }))
        .child(actionButton(t, { id: "lightbox-zoom-reset", label: zoomLabel, onClick: (_e, cx) => runLightboxCommand(v, "reset", cx) }))
        .child(actionButton(t, { id: "lightbox-zoom-in", label: "+", onClick: (_e, cx) => runLightboxCommand(v, "zoom_in", cx) }))
        .when(canOpenExternally(item), (el) =>
          el.child(
            actionButton(t, {
              id: "lightbox-open-external",
              label: "Open externally",
              icon: "external-link",
              onClick: (_e, cx) => runLightboxCommand(v, "open", cx),
            }),
          ),
        )
        .child(iconBtn(t, { id: "lightbox-close", icon: "x", color: t.muted, onClick: (_e, cx) => runLightboxCommand(v, "close", cx) })),
    );
  root.child(header);

  if (!item) {
    return root.child(
      v_flex().flex_1().items_center().justify_center().child(div().text_size(ts.body).text_color(t.muted).child("No cached image to show.")),
    );
  }

  const box = lb.contentSize();
  const viewport = dualScroll(
    div()
      .id("lightbox-viewport")
      .flex_1()
      .min_h(0)
      .w_full()
      .p(8)
      .track_scroll(v.lightboxScroll),
  );
  viewport.child(
    h_flex()
      .id("lightbox-stage")
      .w(box.width)
      .h(box.height)
      .flex_none()
      .items_center()
      .justify_center()
      .cursor_pointer()
      .on_click((e, cx) => {
        if (lb.noteClick(e)) {
          lb.toggleDouble();
          cx.notify();
        }
      })
      .child(imageElement(item.path, box.width, box.height, ts)),
  );
  root.child(viewport);

  return root.child(
    h_flex()
      .id("lightbox-footer")
      .w_full()
      .h(FOOTER_H)
      .px(12)
      .items_center()
      .flex_none()
      .border_t(1)
      .border_color(t.border)
      .child(
        div()
          .text_size(ts.pill)
          .text_color(t.dim || t.muted)
          .child(`+ / − zoom · 0 reset · double-click 1× ↔ 2× · ← → step · ${canOpenExternally(item) ? "O open · " : ""}Esc close`),
      ),
  );
}
