// Shared GPUI primitives, theme() semantic colors, clipboard helper,
// URL opener, fenced code extractor, and live Herdr agent-jump resolver.

import { div, svg } from "gpui-kit";
import { h_flex } from "gpui-base";
import { agents, exec, layoutOptions, run, settings, spaces, terminals } from "herdr";
import { detectPlatform, feedPayloadViaStdin } from "./auth.js";
import { extractCopyBlocks as coreExtractCopyBlocks, formatAge } from "./steer_core.js";

const HEX_COLOR_RE = /^#[0-9a-f]{6}$/i;
const SAFE_HTTP_URL_RE = /^https?:\/\/[^\s\u0000-\u001F\u007F]+$/i;
const TERM_BASE_MIN = 11;
const TERM_BASE_MAX = 20;
const TERM_BASE_DEFAULT = 14;
const COMPACT_SCALE = 0.86;
const MATCH_PILL_FLOOR = 11.5;
const COMPACT_PILL_FLOOR = 10;

function roundHalf(n) {
  return Math.round(n * 2) / 2;
}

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

/**
 * Centralized semantic typography scale locked 1:1 to Herdr's terminal font across zoom levels.
 * Reads `settings().font_size` directly (Herdr JS already reports the unzoomed base font size,
 * default 14px, clamped 11..20; GPUI scales text_size by zoom automatically) and
 * `layoutOptions().steer_text_size` ("match_terminal" default, or "compact").
 * Pure read: zero side effects, safe inside render().
 */
export function typeScale(overrides = null) {
  let s = overrides?.settings;
  if (s === undefined) {
    try {
      s = settings();
    } catch {
      s = null;
    }
  }
  let opts = overrides?.layoutOptions;
  if (opts === undefined) {
    try {
      opts = layoutOptions();
    } catch {
      opts = null;
    }
  }
  const rawFont = Number(s?.font_size);
  const unzoomed = Number.isFinite(rawFont) && rawFont > 0 ? roundHalf(rawFont) : TERM_BASE_DEFAULT;
  const termBase = Math.max(TERM_BASE_MIN, Math.min(TERM_BASE_MAX, unzoomed));
  const mode = opts?.steer_text_size === "compact" ? "compact" : "match_terminal";

  if (mode === "compact") {
    return Object.freeze({
      mode,
      termBase,
      title: roundHalf((termBase + 2) * COMPACT_SCALE),
      heading: roundHalf((termBase + 0.5) * COMPACT_SCALE),
      body: roundHalf(termBase * COMPACT_SCALE),
      cardTitle: roundHalf((termBase - 1) * COMPACT_SCALE),
      code: roundHalf((termBase - 1) * COMPACT_SCALE),
      sub: roundHalf((termBase - 2) * COMPACT_SCALE),
      pill: Math.max(COMPACT_PILL_FLOOR, roundHalf((termBase - 2.5) * COMPACT_SCALE)),
    });
  }

  return Object.freeze({
    mode,
    termBase,
    title: roundHalf(termBase + 2),
    heading: roundHalf(termBase + 0.5),
    body: termBase,
    cardTitle: roundHalf(termBase - 1),
    code: roundHalf(termBase - 1),
    sub: roundHalf(termBase - 2),
    pill: Math.max(MATCH_PILL_FLOOR, roundHalf(termBase - 2.5)),
  });
}

export function iconPath(name) {
  return `mods/steer/icons/${name}.svg`;
}

export function iconEl(name, size, color) {
  return svg(iconPath(name)).size(size).text_color(color).flex_none();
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
    if (typeof el.px === "function") el = el.px(10);
    if (typeof el.py === "function") el = el.py(8);
  } else {
    if (typeof el.h === "function") el = el.h(height);
    if (typeof el.px === "function") el = el.px(10);
  }
  if (typeof el.rounded === "function") el = el.rounded(7);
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

/**
 * Semantic palette derived 100% from Herdr's active theme().
 * Zero hardcoded colors: adapts automatically to every light and dark theme.
 */
export function semanticColors(t) {
  const dark = isDarkTheme();
  const action = dark ? (t.ansi12 || t.ansi4 || t.accent) : (t.ansi4 || t.accent);
  // Decision uses teal/emerald (matching phone PWA --approve) so it is unmistakably
  // distinct from Action's cobalt blue in every light and dark Herdr theme.
  const decision = t.ansi6 || t.done || t.ansi2 || t.accent;
  const watch = dark ? (t.ansi11 || t.ansi3 || t.accent) : (t.ansi3 || t.accent);
  return {
    decision,
    action,
    alertUrgent: t.blocked || t.ansi1 || t.accent,
    alertWatch: watch,
    alertResolved: t.done || t.ansi2 || t.accent,
    fyi: t.muted,
    primaryBg: t.solid || t.accent,
    primaryFg: t.solid_foreground || t.accent_foreground || t.background,
  };
}

export function pill(t, label, { fg, bg, border = null, size = null } = {}) {
  const fontSize = Number.isFinite(Number(size)) && Number(size) > 0 ? Number(size) : typeScale().pill;
  let el = h_flex()
    .items_center()
    .px(6)
    .py(2)
    .rounded(5)
    .bg(bg || tint(fg || t.muted, "20"))
    .child(div().text_size(fontSize).font_semibold().text_color(fg || t.foreground).child(label));
  if (border) {
    el = el.border_1().border_color(border);
  }
  return el;
}

export function actionButton(t, { id, label, icon = null, variant = "secondary", activeColor = null, onClick, disabled = false }) {
  const sc = semanticColors(t);
  let bg = t.raised;
  let fg = t.foreground;
  let border = t.border;
  let hoverBg = t.hover || t.selected || t.raised;

  if (variant === "primary") {
    bg = activeColor || sc.primaryBg;
    fg = sc.primaryFg;
    border = activeColor || sc.primaryBg;
    hoverBg = tint(bg, "dd");
  } else if (variant === "action") {
    bg = sc.action;
    fg = sc.primaryFg;
    border = sc.action;
    hoverBg = tint(sc.action, "dd");
  } else if (variant === "subtle") {
    bg = tint(activeColor || t.muted, "1c");
    fg = activeColor || t.foreground;
    border = tint(activeColor || t.border, "55");
    hoverBg = tint(activeColor || t.muted, "2e");
  } else if (variant === "danger") {
    bg = tint(sc.alertUrgent, "22");
    fg = sc.alertUrgent;
    border = tint(sc.alertUrgent, "66");
    hoverBg = tint(sc.alertUrgent, "36");
  }

  let el = h_flex()
    .id(id)
    .h(28)
    .px(9)
    .gap(5)
    .items_center()
    .justify_center()
    .rounded(7)
    .bg(bg)
    .border_1()
    .border_color(border)
    .cursor_pointer();

  if (!disabled) {
    el = el.hover((s) => s.bg(hoverBg)).on_click((e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      if (onClick) onClick(e, cx);
    });
  } else {
    el = el.opacity(0.55);
  }

  if (icon) el = el.child(iconEl(icon, 12, fg));
  return el.child(div().text_size(typeScale().sub).font_semibold().text_color(fg).truncate().child(label));
}

export function iconBtn(t, { id, icon, color, onClick }) {
  return h_flex()
    .id(id)
    .size(26)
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

export function safeHttpUrl(raw) {
  const s = String(raw || "").trim();
  return SAFE_HTTP_URL_RE.test(s) ? s : "";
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
  const key = String(owner || "").trim().toLowerCase();
  if (!key) return "Workspace";
  if (Array.isArray(workspaces)) {
    const found = workspaces.find((w) => String(w?.id || "").toLowerCase() === key);
    if (found && found.label) return String(found.label);
  }
  return key.charAt(0).toUpperCase() + key.slice(1);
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
  const owner = String(item.owner || "").trim().toLowerCase();
  const ownerLbl = workspaceLabel(owner, workspaces).toLowerCase();

  const agentNames = (a) => [a?.tab_name, a?.title, a?.name, a?.label]
    .map((x) => String(x || "").trim().toLowerCase())
    .filter(Boolean);

  const spaceNameForAgent = (a) => {
    if (a?.space_name) return String(a.space_name).trim().toLowerCase();
    const sp = spaceList.find((s) => s && s.id === a?.space);
    return sp ? String(sp.name || "").trim().toLowerCase() : "";
  };

  // Tier 1: exact match on target_agent against live agent tab_name / title / name.
  if (target) {
    const exact = agentList.find((a) => a?.address && agentNames(a).includes(target));
    if (exact) {
      return {
        kind: "pane",
        terminal: exact.address,
        label: exact.tab_name || exact.title || item.target_agent,
      };
    }
  }

  // Tier 2: space matches owner (or label) AND agent name contains role suffix.
  if (owner) {
    const roleSuffix = target && target.startsWith(`${owner}-`) ? target.slice(owner.length + 1) : target;
    const inSpace = agentList.filter((a) => {
      if (!a?.address) return false;
      const sn = spaceNameForAgent(a);
      return sn === owner || sn === ownerLbl;
    });
    if (inSpace.length) {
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
  }

  // Tier 3: fallback to matching Herdr space by owner or workspace label.
  if (owner) {
    const sp = spaceList.find((s) => {
      const sn = String(s?.name || "").trim().toLowerCase();
      return s?.id && (sn === owner || sn === ownerLbl);
    });
    if (sp) {
      return {
        kind: "space",
        id: sp.id,
        label: sp.name || workspaceLabel(owner, workspaces),
      };
    }
  }

  return null;
}

export function jumpToAgentTarget(target) {
  if (!target) return false;
  if (target.kind === "pane" && target.terminal) {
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

