// Shared GPUI primitives, theme() semantic colors, clipboard helper,
// URL opener, fenced code extractor, and live Herdr agent-jump resolver.

import { div, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { agents, exec, run, settings, spaces, terminals } from "herdr";
import { detectPlatform, feedPayloadViaStdin } from "./auth.js";
import { liveTerminalAddresses, ownerKeyForSpace } from "./steer_bus.js";
import { extractCopyBlocks as coreExtractCopyBlocks, formatAge, isSystemOwner, safeHttpUrl, socialLinkSite } from "./steer_core.js";
import { typeScale } from "./type_scale.js";

// The one strict http(s) check (steer_core), re-exported for the renderers that open links.
export { safeHttpUrl, typeScale };

const HEX_COLOR_RE = /^#[0-9a-f]{6}$/i;

/**
 * Pure zoom-normalized logical px helper (window px ÷ settings().zoom per Herdr AGENTS.md).
 * Keeps responsive breakpoints and drag deltas accurate at 0.7×, 1.0×, and 1.25× zoom.
 */
export function logicalPx(windowPx, s = null) {
  const raw = Number(windowPx);
  if (!Number.isFinite(raw) || raw <= 0) return 0;
  let cfg = s;
  if (!cfg) {
    try {
      cfg = settings();
    } catch {
      cfg = null;
    }
  }
  const z = Number(cfg?.zoom);
  const zoom = Number.isFinite(z) && z > 0 ? z : 1;
  return Math.round(raw / zoom);
}

export function iconPath(name) {
  return `mods/steer/icons/${name}.svg`;
}

export function iconEl(name, size, color) {
  return svg(iconPath(name)).size(size).text_color(color).flex_none();
}

const INTENT_ICON_FILES = Object.freeze({
  freshness: "intent-freshness", visual: "intent-visual", second_opinion: "intent-second-opinion",
  stress_test: "intent-stress-test", steer: "intent-steer",
});
const PROVIDER_ICON_FILES = Object.freeze({
  claude: "provider-claude", codex: "provider-codex", gemini: "provider-gemini", jev: "provider-jev",
});

const LINK_ICON_FILES = Object.freeze({ instagram: "link-instagram", facebook: "link-facebook" });

/** The 12px mono Instagram or Facebook mark for a link's host, or null for any other link. */
export function linkMarkEl(url, color, size = 12) {
  const site = socialLinkSite(url);
  return site ? iconEl(LINK_ICON_FILES[site], size, color) : null;
}

/** The 12px mono intent shape (steer_core INTENT_ICONS, as icon files), or null for word-only intents. */
export function intentIconEl(intent, color, size = 12) {
  const name = Object.prototype.hasOwnProperty.call(INTENT_ICON_FILES, intent) ? INTENT_ICON_FILES[intent] : "";
  return name ? iconEl(name, size, color) : null;
}

export function providerMarkEl(mark, color, size = 14) {
  if (!mark) return null;
  const ink = mark.color && !isDarkTheme() ? mixHex(mark.color, color, 0.24) : mark.color || color;
  const file = PROVIDER_ICON_FILES[mark.key];
  const icon = file ? iconEl(file, mark.word ? size : 12, ink)
    : mark.key === "agy" ? div().w(10).h(10).rounded(5).border_1().border_color(color).flex_none() : null;
  if (!mark.word) return icon;
  const row = h_flex().gap(4).items_center().flex_none()
    .children([icon].filter(Boolean))
    .child(div().text_size(typeScale().sub).text_color(color).child(mark.word));
  // Reasoning effort as a small outlined tag ("Opus 5.5 [High]"); nothing when none was recorded.
  return mark.effort
    ? row.child(div().px(5).rounded(6).border_1().border_color(tint(color, "57")).text_size(typeScale().pill).font_bold().text_color(color).child(mark.effort))
    : row;
}

/**
 * Exact shipped Herdr `mods/prompt/main.js` GPUI Input/Textarea styling: returns the Input or
 * Textarea element directly (zero outer wrapper div — gpui-base Input is already a framed editor,
 * so a wrapper div draws double borders) with single border, generous height, and typeScale().body.
 */
export function styledInputField(t, inputEl, { height = 34, multi = false, minH = 96 } = {}) {
  const ts = typeScale();
  let el = inputEl;
  if (!el) return div();
  if (typeof el.w_full === "function") el = el.w_full();
  if (multi) {
    if (typeof el.min_h === "function") el = el.min_h(minH);
    if (typeof el.px === "function") el = el.px(12);
    if (typeof el.py === "function") el = el.py(8);
  } else {
    if (typeof el.h === "function") el = el.h(height);
    if (typeof el.px === "function") el = el.px(12);
  }
  if (typeof el.rounded === "function") el = el.rounded(6);
  if (typeof el.bg === "function") el = el.bg(t.background);
  if (typeof el.border_1 === "function") el = el.border_1();
  if (typeof el.border_color === "function") el = el.border_color(t.input || t.border);
  if (typeof el.text_size === "function") el = el.text_size(ts.body);
  if (typeof el.text_color === "function") el = el.text_color(t.foreground);
  return el;
}

export function isDarkTheme() {
  try {
    return Boolean(settings()?.dark);
  } catch {
    return true;
  }
}

export function tint(color, alphaHex = "22") {
  const s = String(color || "").trim();
  if (HEX_COLOR_RE.test(s)) return `${s}${alphaHex}`;
  return s;
}

function parseHex(color) {
  const s = String(color || "").trim();
  if (!HEX_COLOR_RE.test(s)) return null;
  return [1, 3, 5].map((i) => parseInt(s.slice(i, i + 2), 16));
}

/** Opaque blend of two #RRGGBB colors: `w` = share of `b` (0..1). Non-hex input returns `a` as-is. */
export function mixHex(a, b, w = 0.5) {
  const pa = parseHex(a);
  const pb = parseHex(b);
  if (!pa || !pb) return a || b || "";
  const k = Math.max(0, Math.min(1, Number(w) || 0));
  return `#${pa.map((x, i) => Math.round(x + (pb[i] - x) * k).toString(16).padStart(2, "0")).join("").toUpperCase()}`;
}

/**
 * Semantic palette derived 100% from Herdr's active theme(), following Dither's ink discipline
 * (docs/DESIGN.md): neutral ink chrome, one violet highlight for data / selection marks / the
 * recommended option, cobalt only for Action, red / amber only for alert states.
 * Three ink steps (foreground / body / muted). Severity text reads the bright ANSI slot (the
 * theme's AA `*-ink` step: ansi9 urgent, ansi10 resolved, ansi11 watch), never the bar hue.
 * Zero hardcoded colors: adapts automatically to every light and dark theme.
 */
export function semanticColors(t) {
  const dark = isDarkTheme();
  const fg = t.foreground;
  const action = dark ? (t.ansi12 || t.ansi4 || t.accent) : (t.ansi4 || t.accent);
  const watch = t.ansi3 || t.ansi11 || t.accent;
  const rec = dark ? (t.ansi13 || t.ansi5 || t.accent) : (t.ansi5 || t.accent);
  const alertUrgent = t.blocked || t.ansi1 || t.accent;
  const alertResolved = t.done || t.ansi2 || t.accent;
  return {
    // Decision chrome is neutral ink, distinct from Action's cobalt by hue rather than a second loud color.
    decision: fg,
    rec,
    action,
    alertUrgent,
    alertWatch: watch,
    alertResolved,
    fyi: t.muted,
    // Body ink: the PWA's --body step between ink and muted (prose, summaries, quick-steer marks).
    body: mixHex(fg, t.background, 0.16),
    // Ink-alpha accents (Dither --accent-line / --accent-tint / --accent-wash): neutral, never violet.
    accentLine: tint(fg, "57"),
    accentTint: tint(fg, "14"),
    accentWash: tint(fg, "0A"),
    // AA text steps for severity / kind badges.
    urgentInk: t.ansi9 || alertUrgent,
    watchInk: t.ansi11 || watch,
    resolvedInk: t.ansi10 || alertResolved,
    actionInk: dark ? mixHex(action, fg, 0.3) : (t.ansi12 || action),
    // Solid badge fill for a bar hue (opaque, so the ink step keeps its contrast on any card).
    badgeBg: (bar) => mixHex(t.background, bar, 0.16),
    // Selected card / active row: a crisp 1px foreground hairline, never an accent fill.
    selection: fg,
    // Primary = ink button (Dither --approve / --on-approve), not the theme's brand accent.
    primaryBg: fg,
    primaryFg: t.background,
  };
}

/**
 * Pill label (kind / status / workspace / hint). Default: tint-only 999px pill.
 * `shape: "tag"`: the PWA's r6 kind tag (ACTION): 1px hairline in the hue + tinted fill.
 */
export function pill(t, label, { fg, bg, size = null, shape = "pill", border = null, truncate = false } = {}) {
  const fontSize = Number.isFinite(Number(size)) && Number(size) > 0 ? Number(size) : typeScale().pill;
  const tag = shape === "tag";
  let el = h_flex()
    .items_center()
    .px(tag ? 6 : 8)
    .py(2)
    .rounded(tag ? 6 : 999)
    .bg(bg || tint(fg || t.muted, "20"));
  if (tag) el = el.border_1().border_color(border || tint(fg || t.muted, "57"));
  el = truncate ? el.min_w(0).flex_shrink_1().overflow_hidden() : el.flex_none();
  const lbl = div().text_size(fontSize).font_bold().text_color(fg || t.foreground);
  if (truncate) lbl.min_w(0).truncate();
  return el.child(lbl.child(label));
}

/** Severity badge (URGENT / WATCH / RESOLVED): solid badge fill, a 6px dot in the bar hue, AA ink text. */
export function sevBadge(t, sc, sev, { size = null } = {}) {
  const fontSize = Number(size) > 0 ? Number(size) : typeScale().pill;
  const key = sev && sev.key ? sev.key : "watch";
  const bar = sev && sev.color ? sev.color : sc.alertWatch;
  const ink = key === "urgent" ? sc.urgentInk : key === "resolved" ? sc.resolvedInk : sc.watchInk;
  return h_flex()
    .items_center()
    .gap(4)
    .px(8)
    .py(2)
    .rounded(999)
    .flex_none()
    .bg(sc.badgeBg(bar))
    .child(div().size(6).rounded(999).flex_none().bg(bar))
    .child(div().text_size(fontSize).font_bold().text_color(ink).child(String(sev?.label || key.toUpperCase())));
}

/** Square Dither status mark (6px): solid, or a hollow 1px square for standby / stale. */
export function squareDot(color, { size = 6, hollow = false, id = "" } = {}) {
  let el = div().size(size).flex_none();
  el = hollow ? el.border_1().border_color(color) : el.bg(color);
  return id ? el.id(id) : el;
}

/** 18px count bubble beside a chip / group head label (tabular counts). */
export function countBubble(t, n, { active = false, id = "" } = {}) {
  let el = h_flex()
    .h(18)
    .px(6)
    .items_center()
    .justify_center()
    .rounded(999)
    .flex_none()
    .bg(active ? tint(t.canvas || t.background, "24") : (t.hover || t.raised))
    .child(div().text_size(typeScale().pill).font_bold().text_color(active ? (t.canvas || t.background) : t.muted).child(String(n)));
  if (id) el = el.id(id);
  return el;
}

/**
 * Shared filter / segment chip (Dither .chip): inactive = transparent with a 1px hairline and muted
 * text; active = ink inversion (foreground fill, canvas text). `isSystem` draws the `>_` mark and an
 * accent-line hairline; `count` adds a count bubble. CHIP_PAD_PX + the 1px hairline = the 8px box
 * edge the width planners budget (mission.js pillWidthPx).
 */
export const CHIP_PAD_PX = 7;
export const CHIP_GAP_PX = 2;
export const CHIP_H_PX = 26;
export function chip(t, { id, label, active = false, count = null, isSystem = false, onClick = null, dim = false } = {}) {
  const sc = semanticColors(t);
  const ink = t.canvas || t.background;
  const fg = active ? ink : t.muted;
  let txt = div().text_size(typeScale().pill).font_semibold().text_color(fg).child(label);
  if (typeof txt.whitespace_nowrap === "function") txt = txt.whitespace_nowrap();
  let el = h_flex()
    .id(id)
    .h(CHIP_H_PX)
    .px(CHIP_PAD_PX)
    .gap(CHIP_GAP_PX)
    .items_center()
    .rounded(999)
    .flex_none()
    .border_1()
    .border_color(active ? t.foreground : (isSystem ? sc.accentLine : t.border))
    .cursor_pointer();
  if (active) el = el.bg(t.foreground);
  else el = el.hover((s) => s.bg(t.raised));
  if (dim && !active) el = el.opacity(0.6);
  if (onClick) el = el.on_click(onClick);
  if (isSystem) el = el.child(iconEl("terminal", 12, fg));
  el = el.child(txt);
  if (count !== null && count !== undefined && count !== "") el = el.child(countBubble(t, count, { active }));
  return el;
}

/**
 * Dither button grammar (r8; card-level h34 at 13.5px semibold, `compact` h28 at 12px for header /
 * row controls that sit in the 28px header rows):
 *   primary     ink fill (Dither --approve), or `activeColor` fill
 *   action      cobalt fill (Action Done only)
 *   secondary   matte surface (t.raised) + 1px hairline, ink text
 *   quiet       transparent + 1px hairline, muted text (Snooze, Hide, Cancel-class)
 *   outlinePill 999px pill, accent-tint fill + accent-line hairline, ink text (Close in Sentry, Nudge)
 *   danger      urgent badge fill + urgent hairline, AA urgent ink
 *   inverse     bold canvas-ink text on the inverted (foreground) Undo pill, no fill at rest
 * `subtle` is the legacy name for `quiet`; `activeColor` on quiet / subtle colors its text + icon.
 */
export function actionButton(t, { id, label, icon = null, variant = "secondary", activeColor = null, onClick, disabled = false, compact = false }) {
  const sc = semanticColors(t);
  let bg = null;
  let fg = t.foreground;
  let border = null;
  let hoverBg = t.hover || t.selected || t.raised;
  let radius = 8;

  if (variant === "primary") {
    bg = activeColor || sc.primaryBg;
    fg = activeColor ? t.background : sc.primaryFg;
    hoverBg = tint(bg, "dd");
  } else if (variant === "action") {
    bg = sc.action;
    fg = t.canvas || t.background;
    hoverBg = tint(sc.action, "dd");
  } else if (variant === "quiet" || variant === "subtle") {
    border = t.border;
    fg = activeColor || t.muted;
    hoverBg = t.raised;
  } else if (variant === "outlinePill") {
    bg = sc.accentTint;
    border = sc.accentLine;
    hoverBg = tint(t.foreground, "1f");
    radius = 999;
  } else if (variant === "danger") {
    bg = sc.badgeBg(sc.alertUrgent);
    border = tint(sc.alertUrgent, "57");
    fg = sc.urgentInk;
    hoverBg = mixHex(t.background, sc.alertUrgent, 0.24);
  } else if (variant === "inverse") {
    fg = t.canvas || t.background;
    hoverBg = tint(fg, "14");
  } else {
    bg = t.raised;
    border = t.border;
  }

  let el = h_flex()
    .id(id)
    .h(compact ? 28 : 34)
    .px(variant === "inverse" ? 8 : compact ? 10 : 12)
    .gap(6)
    .items_center()
    .justify_center()
    .rounded(radius)
    .flex_none()
    .cursor_pointer();
  if (bg) el = el.bg(bg);
  if (border) el = el.border_1().border_color(border);

  if (!disabled) {
    el = el.hover((s) => s.bg(hoverBg)).on_click((e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      if (onClick) onClick(e, cx);
    });
  } else {
    el = el.opacity(0.55);
  }

  if (icon) el = el.child(iconEl(icon, 12, fg));
  const ts = typeScale();
  let txt = div().text_size(compact ? ts.sub : ts.cardTitle).text_color(fg).truncate().child(label);
  txt = variant === "inverse" ? txt.font_bold() : txt.font_semibold();
  return el.child(txt);
}

/**
 * Agent reply callout (Dither .wait-reply): a 2px violet rule beside a violet-washed block. Head =
 * square violet dot · provider mark · who · when (muted); body = the reply in ink, wrapped (no
 * truncate), capped at `maxChars`.
 */
export function replyCallout(t, sc, { id = "", who = "", mark = null, at = "", body = "", maxChars = 280 } = {}) {
  const ts = typeScale();
  const text = String(body || "").trim();
  const clipped = text.length > maxChars ? `${text.slice(0, maxChars - 1).trimEnd()}…` : text;
  const meta = [who, at].filter(Boolean).join(" · ");
  const head = h_flex()
    .gap(6)
    .items_center()
    .min_w(0)
    .child(squareDot(sc.rec))
    .children([mark].filter(Boolean))
    .when(Boolean(meta), (el) => el.child(div().min_w(0).text_size(ts.sub).text_color(t.muted).truncate().child(meta)));
  let el = h_flex()
    .w_full()
    .items_stretch()
    .child(div().w(2).flex_none().bg(sc.rec))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .px(10)
        .py(8)
        .gap(4)
        .bg(tint(sc.rec, "14"))
        .child(head)
        .when(Boolean(clipped), (c) => c.child(div().text_size(ts.body).text_color(t.foreground).child(clipped))),
    );
  if (id) el = el.id(id);
  return el;
}

/**
 * Dither meter ramp: 5 ordered-Bayer tiles (textures/dither-d0..d4.svg, 25% → 100% ink), 96×6 each.
 * Textures, not icons: they live outside icons/ (the shared 16px stroke kit mirrored from shared/icons/).
 */
export const DITHER_STEPS = 5;
export const DITHER_TILE_W = 96;
export const METER_H_PX = 6;

/** Bayer density step (0..4) for filled cell `i` of a `filled`-cell run: sparse at the start, dense at the value. */
export function ditherStep(i, filled) {
  const n = Math.max(1, Number(filled) || 1);
  return Math.max(0, Math.min(DITHER_STEPS - 1, Math.floor(((i + 1) / n) * DITHER_STEPS - 1e-9)));
}

/**
 * One filled meter cell: a 12% tint of `color` under a crisp Bayer tile in `color`, clipped to the
 * cell (the tile is drawn 1:1 at its own 96×6 size, so it never scales or blurs).
 */
export function ditherCell(color, step, { h = METER_H_PX } = {}) {
  const k = Math.max(0, Math.min(DITHER_STEPS - 1, Number(step) || 0));
  return div()
    .flex_1()
    .min_w(0)
    .h(h)
    .overflow_hidden()
    .bg(tint(color, "1F"))
    .child(svg(`mods/steer/textures/dither-d${k}.svg`).w(DITHER_TILE_W).h(h).flex_none().text_color(color));
}

/** Icon-only header control: 32px hit area (>= 30px compact-icon floor in AGENTS.md). */
export function iconBtn(t, { id, icon, color, onClick }) {
  return h_flex()
    .id(id)
    .size(32)
    .items_center()
    .justify_center()
    .rounded(6)
    .cursor_pointer()
    .hover((s) => s.bg(t.raised))
    .on_click((e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      if (onClick) onClick(e, cx);
    })
    .child(iconEl(icon, 13, color || t.muted));
}

export function openExternalUrl(rawUrl) {
  const url = safeHttpUrl(rawUrl);
  if (!url) return false;
  const os = detectPlatform();
  const [cmd, args] = os === "windows"
    ? ["rundll32", ["url.dll,FileProtocolHandler", url]]
    : os === "macos"
      ? ["open", [url]]
      : ["xdg-open", [url]];
  exec(cmd, args).catch(() => null);
  return true;
}

/**
 * Copy text to the OS clipboard using native GPUI cx.write_to_clipboard first,
 * falling back to pbcopy / wl-copy / xclip fed over a descriptor-safe unlinked stdin FD
 * (0700 mkdtemp staging via python3, zero shell, never in argv).
 */
export async function copyToClipboard(text, cx = null) {
  const content = String(text ?? "");
  if (!content) return false;
  if (cx && typeof cx.write_to_clipboard === "function") {
    try {
      cx.write_to_clipboard(content);
      return true;
    } catch {
      // Fall through to descriptor-safe OS clipboard helper.
    }
  }
  const os = detectPlatform();
  if (os === "macos") {
    const res = await feedPayloadViaStdin(content, { maxBytes: 1048576, mode: "exec", argv: ["pbcopy"] });
    return res.ok;
  }
  if (os === "linux") {
    const res = await feedPayloadViaStdin(content, { maxBytes: 1048576, mode: "linux-clip", argv: [] });
    return res.ok;
  }
  return false;
}

export function relativeTime(isoStr, nowMs = Date.now()) {
  return formatAge(isoStr, nowMs);
}

export function formatWakeTime(isoStr) {
  if (!isoStr) return "";
  const ts = Date.parse(isoStr);
  if (!Number.isFinite(ts)) return "";
  try {
    return new Date(ts).toLocaleString("en-US", {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  } catch {
    return String(isoStr).slice(0, 16);
  }
}

export function workspaceLabel(owner, workspaces = []) {
  const key = String(owner || "");  // exact: a retired `Ops` is shown as itself, never under today's `ops` label
  if (!key) return "Workspace";
  if (Array.isArray(workspaces)) {
    const found = workspaces.find((w) => w?.id === key);
    if (found && found.label) return String(found.label);
  }
  return key.charAt(0).toUpperCase() + key.slice(1);
}

/**
 * One name per thing: the team's name where a team is named (card header, Working / Later / History
 * rows and group heads, Teams, Playbooks, rail pill). The System team (`kind: "system"`) gets the
 * one `>_` mark (icons/terminal.svg) on an outlined rounded(6) badge (1px accent-line hairline, no
 * fill: Dither .owner-chip.is-system); a business stays plain text.
 * `upper` is for small-caps group heads; `suffix` (e.g. " · 3") stays outside the badge.
 */
export function ownerBadge(t, owner, workspaces, { size = null, color = null, upper = false, suffix = "", id = "" } = {}) {
  const fs = Number(size) > 0 ? Number(size) : typeScale().sub;
  const fg = color || t.muted;
  const raw = workspaceLabel(owner, workspaces);
  const label = upper ? raw.toUpperCase() : raw;
  if (!isSystemOwner(owner, workspaces)) {
    return div().text_size(fs).font_semibold().text_color(fg).truncate().child(`${label}${suffix}`);
  }
  const sc = semanticColors(t);
  let badge = h_flex()
    .items_center()
    .gap(3)
    .pl(5)
    .pr(6)
    .rounded(6)
    .flex_none()
    .border_1()
    .border_color(sc.accentLine)
    .child(iconEl("terminal", Math.round(fs), t.foreground))
    .child(div().text_size(fs).font_semibold().text_color(t.foreground).child(label));
  if (id) badge = badge.id(id);
  if (!suffix) return badge;
  return h_flex().items_center().gap(4).min_w(0).child(badge).child(div().text_size(fs).font_semibold().text_color(fg).flex_none().child(suffix.replace(/^\s+/, "")));
}

/**
 * Extract fenced code blocks from Markdown context/body (via shared steer_core.js).
 */
export function extractCopyBlocks(rawContext, extraText = "") {
  return coreExtractCopyBlocks(rawContext, extraText);
}

/**
 * Deterministically resolve a Steer card's (owner, target_agent) to a live Herdr agent
 * terminal or space without any hardcoded pane IDs.
 */
export function findAgentTarget(item, liveAgents = null, liveSpaces = null, workspaces = []) {
  if (!item || typeof item !== "object") return null;
  const agentList = Array.isArray(liveAgents) ? liveAgents : (() => { try { return agents() || []; } catch { return []; } })();
  const spaceList = Array.isArray(liveSpaces) ? liveSpaces : (() => { try { return spaces() || []; } catch { return []; } })();

  const target = String(item.target_agent || "").trim().toLowerCase();
  // The card's workspace exactly as its row carries it: a retired `Ops` opens no pane of today's `ops`.
  const owner = String(item.owner || "");
  const ownerWs = Array.isArray(workspaces) ? workspaces.find((w) => w?.id === owner) : null;
  // Jump is scoped to that configured workspace's own Herdr space. A card whose workspace is not in today's config
  // jumps nowhere, and an agent of the same name in another space (or in no known space) is never the target.
  if (!owner || !ownerWs) return null;
  // Which workspace a Herdr space belongs to is one rule, the sidebar badge's (ownerKeyForSpace): a space's name is
  // free text the operator typed in Herdr, matched there against today's config (an exact id first, then a label
  // or alias only one workspace claims). Its answer is compared exactly.
  const isOwnerSpace = (name) => Boolean(name) && ownerKeyForSpace({ name }, workspaces) === owner;

  const agentNames = (a) => [a?.tab_name, a?.title, a?.name, a?.label]
    .map((x) => String(x || "").trim().toLowerCase())
    .filter(Boolean);

  // An agent says where it lives twice: its space id (looked up in the live space list) and the space name it
  // carries. Every statement it makes must name this workspace; an agent whose live space id and space name
  // point at different workspaces is in neither. A space id it supplies has to be verified: when that id is not
  // in the live list (a stale id, or the space lookup failed and the list is empty) the agent is left out, and
  // the name it carries is not trusted in the id's place. Only an agent that supplies no space id is placed by
  // its carried name alone.
  const agentInOwnerSpace = (a) => {
    const names = [];
    if (a?.space !== undefined && a?.space !== null) {
      const sp = spaceList.find((s) => s && s.id === a.space);
      if (!sp) return false;
      names.push(String(sp.name || ""));
    }
    if (a?.space_name) names.push(String(a.space_name));
    return names.length > 0 && names.every(isOwnerSpace);
  };
  const inSpace = agentList.filter((a) => a?.address && agentInOwnerSpace(a));

  // Tier 1: exact match on target_agent against the tab_name / title / name of an agent in the workspace's space.
  if (target) {
    const exact = inSpace.find((a) => agentNames(a).includes(target));
    if (exact) {
      return {
        kind: "pane",
        terminal: exact.address,
        label: exact.tab_name || exact.title || item.target_agent,
      };
    }
  }

  // Tier 2: an agent in the workspace's space whose name contains the role suffix, else its orchestrator.
  if (inSpace.length) {
    const roleSuffix = target && target.startsWith(`${owner}-`) ? target.slice(owner.length + 1) : target;
    const suffixMatch = roleSuffix
      ? inSpace.find((a) => agentNames(a).some((n) => n.includes(roleSuffix)))
      : null;
    const orchMatch = inSpace.find((a) => agentNames(a).some((n) => n.includes("orchestrator")));
    const chosen = suffixMatch || orchMatch || inSpace[0];
    return {
      kind: "pane",
      terminal: chosen.address,
      label: chosen.tab_name || chosen.title || workspaceLabel(owner, workspaces),
    };
  }

  // Tier 3: fall back to the workspace's own Herdr space.
  const sp = spaceList.find((s) => s?.id && isOwnerSpace(String(s?.name || "")));
  if (sp) {
    return {
      kind: "space",
      id: sp.id,
      label: sp.name || workspaceLabel(owner, workspaces),
    };
  }

  return null;
}

/** Addresses Herdr lists live now, or null when this build cannot list terminals (see steer_bus.js). */
export function liveAddresses() {
  const read = (fn) => {
    try {
      return fn();
    } catch {
      return null;
    }
  };
  return liveTerminalAddresses(read(agents), read(terminals));
}

/** True only when Herdr's terminal list was read and lists this remembered address. */
export function isLiveAddress(address, live = liveAddresses()) {
  return Boolean(address) && live instanceof Set && live.has(address);
}

export function jumpToAgentTarget(target) {
  if (!target) return false;
  if (target.kind === "pane" && target.terminal) {
    // The chip was drawn earlier: a terminal closed since then fails quietly, never with Herdr's toast.
    if (!isLiveAddress(target.terminal)) return false;
    run("pane.focus", { terminal: target.terminal });
    return true;
  }
  if (target.kind === "space" && target.id) {
    run("space.select", { id: target.id });
    return true;
  }
  return false;
}

/** Run a planned list of [command, args] pairs (see steer_bus.js planners). */
export function runCommands(cmds) {
  let n = 0;
  for (const pair of Array.isArray(cmds) ? cmds : []) {
    if (!Array.isArray(pair) || typeof pair[0] !== "string") continue;
    run(pair[0], pair[1] || {});
    n += 1;
  }
  return n;
}

/** Live agent candidates: agents(), plus agent-like terminals() the agent list doesn't carry. */
export function liveAgentCandidates() {
  let list = [];
  try {
    list = Array.isArray(agents()) ? [...agents()] : [];
  } catch {
    list = [];
  }
  try {
    const seen = new Set(list.map((a) => a?.address));
    for (const term of Array.isArray(terminals()) ? terminals() : []) {
      if (term && term.address && !seen.has(term.address) && (term.status || term.app)) list.push(term);
    }
  } catch {
    // terminals() is optional on older builds.
  }
  return list;
}

