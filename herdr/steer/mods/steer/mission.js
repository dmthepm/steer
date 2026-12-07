// Mission Control (role: "mission"): the full-screen `triage-steer` block of the Steer layout.
//
//   40px sub-header: Deck | Activity | Fleet | Machine (Issue #4; Settings only via the gear),
//   workspace pills (All · N + one per workspace with open cards, plus the active filter),
//   Newest/Oldest sort, connection dot + gear. No + Dump here: steer-tabs right above has it.
//   Deck view: 340px compact master list (68–76px rows + collapsible shelves) beside a flex_1
//   Card Detail canvas that follows the selection immediately.
//
// Live terminal peek: defaults to "pinned" (steer:peek-mode) so browsing cards never yanks the
// right-hand { "agent": "focused" } terminal or active Herdr Space away from your pinned terminal
// (steer:pinned-terminal). Switching to opt-in "follow" mode resolves each card's (owner,
// target_agent) to a live agent via findAgentTarget(card, terminals()) and runs agent.focus once
// per change. Explicit <agent> ↗ chips and Fleet rows still peek/focus on demand without
// overwriting the pinned terminal, lighting up a 1-click `↩ <label>` snap-back button in the
// sub-header. `t` toggles the peek column; Shift+Enter jumps to Coding Mode focused on the card's
// agent pane. None of this ever writes storage or runs commands inside render().

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { agents, focused, layout, layoutOptions, notify, run, settings, spaces, terminals } from "herdr";
import { renderActivityView } from "./activity.js";
import {
  actionStepsCountLabel,
  alertSeverityInfo,
  isAlertItem,
  renderDetailView,
  renderSetupView,
  renderShelves,
} from "./cards.js";
import { buildFeedSummary } from "./steer_core.js";
import { findLayoutNode, stageSelectCommands } from "./steer_bus.js";
import { renderSystemSegment } from "./system.js";
import {
  actionButton,
  findAgentTarget,
  iconBtn,
  liveAgentCandidates,
  logicalPx,
  pill,
  relativeTime,
  runCommands,
  tint,
  typeScale,
  workspaceLabel,
} from "./ui.js";

export const MISSION_VIEWS = Object.freeze([
  Object.freeze({ id: "deck", label: "Deck" }),
  Object.freeze({ id: "actions", label: "Actions" }),
  Object.freeze({ id: "activity", label: "Activity" }),
  Object.freeze({ id: "fleet", label: "Fleet" }),
  Object.freeze({ id: "machine", label: "Machine" }),
]);
/** Views reachable without a tab: Settings opens from the gear only. */
export const MISSION_GEAR_VIEW = "settings";
export const SUBHEADER_PX = 40;
export const MASTER_RAIL_DEFAULT_PX = 264;
export const MASTER_RAIL_MIN_PX = 180;
export const MASTER_RAIL_MAX_PX = 440;
export const DETAIL_MIN_PX = 300;
export const SPLITTER_PX = 6;
export const MASTER_RAIL_PX = MASTER_RAIL_DEFAULT_PX;
export const COMPACT_MISSION_PX = 600;
export const RAIL_WIDTH_KEY = "steer:mission-rail-px";
export const PEEK_MODE_KEY = "steer:peek-mode";
export const PINNED_TERMINAL_KEY = "steer:pinned-terminal";
export const PEEK_MODES = Object.freeze(["pinned", "follow"]);
export const HANDOFF_TERMINAL_RE = /^[a-zA-Z0-9._-]+\/[a-zA-Z0-9_-]+$|^[a-zA-Z0-9_-]+$/;
export const HANDOFF_CODE_RE = /^[A-Z]{1,3}[1-9][0-9]{0,4}$/;
const PIN_LABEL_MAX = 24;
export const ROW_MIN_PX = 68;
export const PEEK_BLOCK_ID = "triage-agent";
const SPLITTER_DBLCLICK_MS = 350;

/** Collapse Mission Control 2-pane (Queue | Detail) into single-column drill-in below 600px. */
export function isCompactMissionWidth(widthPx) {
  const w = Number(widthPx);
  return Number.isFinite(w) && w > 0 && w < COMPACT_MISSION_PX;
}

/** Clamp the saved/dragged rail width and protect Detail from getting crushed on narrow windows. */
export function resolveRailWidth(preferredPx, containerPx = 0) {
  const raw = Number(preferredPx);
  let w = Number.isFinite(raw) && raw > 0 ? Math.round(raw) : MASTER_RAIL_DEFAULT_PX;
  w = Math.max(MASTER_RAIL_MIN_PX, Math.min(MASTER_RAIL_MAX_PX, w));
  const total = Number(containerPx);
  if (Number.isFinite(total) && total > 0) {
    const maxForDetail = Math.floor(total - DETAIL_MIN_PX - SPLITTER_PX);
    if (maxForDetail >= MASTER_RAIL_MIN_PX) w = Math.min(w, maxForDetail);
    else w = MASTER_RAIL_MIN_PX;
  }
  return w;
}

export function readSavedRailWidth() {
  try {
    if (typeof localStorage === "undefined") return MASTER_RAIL_DEFAULT_PX;
    const raw = localStorage.getItem(RAIL_WIDTH_KEY);
    const n = raw === null ? NaN : Number(raw);
    return Number.isFinite(n) && n >= MASTER_RAIL_MIN_PX ? resolveRailWidth(n) : MASTER_RAIL_DEFAULT_PX;
  } catch {
    return MASTER_RAIL_DEFAULT_PX;
  }
}

export function writeSavedRailWidth(px) {
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(RAIL_WIDTH_KEY, String(resolveRailWidth(px)));
  } catch {
    // Ignore storage failures.
  }
}

export function readPeekMode() {
  try {
    if (typeof localStorage === "undefined") return "pinned";
    return localStorage.getItem(PEEK_MODE_KEY) === "follow" ? "follow" : "pinned";
  } catch {
    return "pinned";
  }
}

export function writePeekMode(mode) {
  const next = mode === "follow" ? "follow" : "pinned";
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(PEEK_MODE_KEY, next);
  } catch {
    // Ignore storage failures.
  }
  return next;
}

export function sanitizePinnedTerminal(raw) {
  if (!raw || typeof raw !== "object") return null;
  const terminal = String(raw.terminal || "").trim();
  if (!terminal || terminal.length > 128) return null;
  const rawLabel = String(raw.label || "").trim();
  const label = (rawLabel || terminal).slice(0, PIN_LABEL_MAX);
  return { terminal, label };
}

export function readPinnedTerminal() {
  try {
    if (typeof localStorage === "undefined") return null;
    const raw = localStorage.getItem(PINNED_TERMINAL_KEY);
    if (!raw) return null;
    return sanitizePinnedTerminal(JSON.parse(raw));
  } catch {
    return null;
  }
}

export function writePinnedTerminal(pin) {
  const clean = sanitizePinnedTerminal(pin);
  try {
    if (typeof localStorage === "undefined") return clean;
    if (clean) localStorage.setItem(PINNED_TERMINAL_KEY, JSON.stringify(clean));
    else localStorage.removeItem(PINNED_TERMINAL_KEY);
  } catch {
    // Ignore storage failures.
  }
  return clean;
}

function allLiveTerminals() {
  const list = [];
  const seen = new Set();
  try {
    for (const a of Array.isArray(agents()) ? agents() : []) {
      if (a && a.address && !seen.has(a.address)) {
        seen.add(a.address);
        list.push(a);
      }
    }
  } catch {
    // Ignore agents() failures.
  }
  try {
    for (const term of Array.isArray(terminals()) ? terminals() : []) {
      if (term && term.address && !seen.has(term.address)) {
        seen.add(term.address);
        list.push(term);
      }
    }
  } catch {
    // terminals() is optional on older builds.
  }
  return list;
}

function liveSpaceList() {
  try {
    return Array.isArray(spaces()) ? spaces() : [];
  } catch {
    return [];
  }
}

function friendlyTerminalLabel(entry, spaceList, fallbackAddr = "") {
  const candidates = [entry?.tab_name, entry?.title, entry?.name, entry?.label, entry?.space_name];
  for (const c of candidates) {
    const s = String(c || "").trim();
    if (s) return s.slice(0, PIN_LABEL_MAX);
  }
  if (entry?.space) {
    const sp = spaceList.find((s) => s && s.id === entry.space);
    const spName = String(sp?.name || "").trim();
    if (spName) return spName.slice(0, PIN_LABEL_MAX);
  }
  return String(fallbackAddr || "").trim().slice(0, PIN_LABEL_MAX);
}

/** Resolve a live terminal address to { terminal, label, live: true } or null if not live. */
export function resolveTerminalInfo(termAddr, preloadedLive = null) {
  const addr = String(termAddr || "").trim();
  if (!addr) return null;
  const live = Array.isArray(preloadedLive) ? preloadedLive : allLiveTerminals();
  const entry = live.find((item) => item && item.address === addr);
  if (!entry) return null;
  return {
    terminal: addr,
    label: friendlyTerminalLabel(entry, liveSpaceList(), addr),
    live: true,
  };
}

/**
 * Pure read of the currently focused terminal in Herdr (safe to call inside render()).
 * Always prefers `focused().terminal` (the operator's active terminal) FIRST before falling
 * back to `focused().agent` (an agent block when no terminal pane is focused) or an entry
 * marked `focused: true`.
 */
export function currentFocusedTerminal(preloadedLive = null) {
  const live = Array.isArray(preloadedLive) ? preloadedLive : allLiveTerminals();
  const spaceList = liveSpaceList();
  let f = null;
  try {
    f = focused();
  } catch {
    f = null;
  }
  const addr = String(f?.terminal || f?.agent || "").trim();
  if (addr) {
    const entry = live.find((item) => item && item.address === addr);
    if (entry) return { terminal: addr, label: friendlyTerminalLabel(entry, spaceList, addr) };
    const sp = f?.space ? spaceList.find((s) => s && s.id === f.space) : null;
    const spName = String(sp?.name || "").trim();
    return { terminal: addr, label: (spName || addr).slice(0, PIN_LABEL_MAX) };
  }
  const marked = live.find((item) => item && item.address && item.focused === true);
  if (marked) {
    return { terminal: String(marked.address), label: friendlyTerminalLabel(marked, spaceList, marked.address) };
  }
  return null;
}

/**
 * Resolve the initial pinned terminal on boot / stale-pin recovery.
 * Strictly prioritizes `focused().terminal` (the active terminal) ahead of `focused().agent`
 * and any `focused: true` entry so a stale agent-block address never beats the active terminal.
 */
export function resolveInitialPin(preloadedLive = null) {
  return currentFocusedTerminal(preloadedLive);
}

/**
 * Handler/init-only: ensure v.pinnedTerminal points to a live terminal when in "pinned" mode.
 * Never evicts a saved pin before Herdr hydrates live terminals; once live terminals are present,
 * refreshes stale/missing pins from resolveInitialPin().
 */
export function ensurePinnedTerminal(v, { persist = true } = {}) {
  if (!v || v.peekMode !== "pinned") return v?.pinnedTerminal || null;
  const live = allLiveTerminals();
  const existing = sanitizePinnedTerminal(v.pinnedTerminal);
  if (existing) {
    if (!live.length || live.some((item) => item && item.address === existing.terminal)) {
      const info = resolveTerminalInfo(existing.terminal, live);
      const next = info && info.label ? { terminal: existing.terminal, label: info.label } : existing;
      const changed = !v.pinnedTerminal || v.pinnedTerminal.label !== next.label || v.pinnedTerminal.terminal !== next.terminal;
      v.pinnedTerminal = next;
      if (persist && changed) writePinnedTerminal(next);
      return v.pinnedTerminal;
    }
  }
  const cur = resolveInitialPin(live);
  if (cur) {
    v.pinnedTerminal = { terminal: cur.terminal, label: cur.label };
    if (persist) writePinnedTerminal(v.pinnedTerminal);
    return v.pinnedTerminal;
  }
  if (existing && live.length) {
    v.pinnedTerminal = null;
    if (persist) writePinnedTerminal(null);
  }
  return v.pinnedTerminal;
}

/** Return focus to the pinned terminal in 1 click without changing the saved pin. */
export function snapBackToPinned(v, cx) {
  const pin = sanitizePinnedTerminal(v?.pinnedTerminal);
  if (!pin) return false;
  v.peekTerminal = pin.terminal;
  run("agent.focus", { terminal: pin.terminal });
  cx?.notify?.();
  return true;
}

/** Update the saved pin to the currently focused terminal and keep peekMode = "pinned". */
export function pinCurrentTerminal(v, cx) {
  const cur = currentFocusedTerminal();
  if (!cur) return false;
  v.pinnedTerminal = { terminal: cur.terminal, label: cur.label };
  v.peekMode = "pinned";
  v.peekTerminal = cur.terminal;
  writePinnedTerminal(v.pinnedTerminal);
  writePeekMode("pinned");
  cx?.notify?.();
  return true;
}

/** Switch between "pinned" (default) and "follow" (opt-in auto-follow), persisting to localStorage. */
export function setPeekMode(v, mode, cx) {
  const next = mode === "follow" ? "follow" : "pinned";
  v.peekMode = next;
  writePeekMode(next);
  if (next === "pinned") {
    ensurePinnedTerminal(v, { persist: true });
  } else {
    v.peekTerminal = null;
    const item = typeof v.missionDetailItem === "function" ? v.missionDetailItem() : null;
    if (item) syncAgentPeek(v, item);
  }
  cx?.notify?.();
  return next;
}

export function togglePeekMode(v, cx) {
  return setPeekMode(v, v?.peekMode === "follow" ? "pinned" : "follow", cx);
}

/** Strict allowlist for an `hc send` target terminal (rejects shell chars, leading `-`, `..`). */
export function isValidHandoffTerminal(raw) {
  const s = String(raw ?? "").trim();
  if (!s || s.length > 128 || s.startsWith("-") || s.includes("..")) return false;
  return HANDOFF_TERMINAL_RE.test(s);
}

/** Strict allowlist for a Steer card code passed into a fixed handoff prompt. */
export function isValidHandoffCode(raw) {
  return typeof raw === "string" && HANDOFF_CODE_RE.test(raw);
}

/**
 * Resolve the pinned terminal target for 1-click card handoff (falls back to focused().terminal).
 * Pure read: zero writes, safe in render().
 */
export function resolveHandoffTarget(v) {
  const pin = sanitizePinnedTerminal(v?.pinnedTerminal);
  const candidate = pin || resolveInitialPin();
  if (!candidate || !isValidHandoffTerminal(candidate.terminal)) return null;
  return { terminal: candidate.terminal, label: candidate.label || candidate.terminal };
}

/**
 * Fixed, code-only handoff prompt (t8-safe: NEVER interpolates untrusted subject/body/context).
 */
export function buildCardHandoffMessage(item) {
  const code = String(item?.code || "").trim();
  if (!isValidHandoffCode(code)) return "";
  if (item?.kind === "action") {
    return `Handle Steer action ${code} (run steer show ${code} --remote and proceed).`;
  }
  return `Review Steer card ${code} (run steer show ${code} --remote and help me with it).`;
}

/**
 * Build direct argv exec spec for `hc send` without invoking any shell, stripping
 * HC_TERMINAL_ID and HC_SCOPE so `hc send` never fails with self-scope errors.
 */
export function buildCardHandoffExec(targetTerminal, item) {
  const terminal = String(targetTerminal ?? "").trim();
  const code = String(item?.code || "").trim();
  if (!isValidHandoffTerminal(terminal) || !isValidHandoffCode(code)) return null;
  const message = buildCardHandoffMessage(item);
  if (!message) return null;
  return {
    cmd: "env",
    args: ["-u", "HC_TERMINAL_ID", "-u", "HC_SCOPE", "hc", "send", terminal, message],
    terminal,
    code,
    message,
  };
}

/** Compact label for the 1-click handoff button (`Do in <pinned>` / `Send to <pinned>`). */
export function handoffButtonLabel(item, target, { compact = false } = {}) {
  const verb = item?.kind === "action" ? "Do in" : "Send to";
  const lbl = shortPinLabel(target?.label, compact ? 10 : 14);
  return lbl ? `${verb} ${lbl}` : `${verb} pinned`;
}

function pointerX(e) {
  const x = e?.position?.x ?? e?.window_position?.x ?? e?.x ?? e?.clientX;
  return typeof x === "number" && Number.isFinite(x) ? x : null;
}

/**
 * Draggable splitter handle between the left queue/feed rail and Detail canvas.
 * Uses GPUI window mouse listeners (per herdr-app-AGENTS.md), cancels cleanly if the
 * left button is released outside the window, persists on drag-end (never in render),
 * and resets to MASTER_RAIL_DEFAULT_PX on double-click.
 */
export function renderSplitHandle(v, t) {
  const dragging = Boolean(v.railDrag);
  let handle = h_flex()
    .id("mission-rail-splitter")
    .w(SPLITTER_PX)
    .h_full()
    .flex_none()
    .items_center()
    .justify_center()
    .bg(dragging ? tint(t.accent, "1c") : t.surface)
    .hover((s) => s.bg(tint(t.accent, "16")))
    .child(div().w(dragging ? 2 : 1).h_full().bg(dragging ? t.accent : t.border));
  if (typeof handle.cursor_col_resize === "function") handle = handle.cursor_col_resize();
  else handle = handle.cursor_pointer();
  if (typeof handle.on_mouse_down === "function") {
    handle = handle.on_mouse_down("left", (e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      const now = Date.now();
      const isDouble = Number(e?.click_count || 1) >= 2
        || (v.railSplitterLastDown && now - v.railSplitterLastDown <= SPLITTER_DBLCLICK_MS);
      v.railSplitterLastDown = isDouble ? 0 : now;
      if (isDouble) {
        v.railDrag = null;
        v.missionRailPx = MASTER_RAIL_DEFAULT_PX;
        writeSavedRailWidth(MASTER_RAIL_DEFAULT_PX);
        cx.notify();
        return;
      }
      const x = pointerX(e);
      if (x === null) return;
      const startW = resolveRailWidth(v.missionRailPx, v.missionWidth);
      v.railDrag = { startX: x, startW };
      cx.notify();
    });
  }
  if (typeof handle.on_window_mouse_move === "function") {
    handle = handle.on_window_mouse_move((e, cx) => {
      const drag = v.railDrag;
      if (!drag) return;
      // Cancel drag cleanly if release happened outside the window.
      if (e && "pressed_button" in e && e.pressed_button !== "left") {
        v.railDrag = null;
        writeSavedRailWidth(v.missionRailPx);
        cx.notify();
        return;
      }
      const x = pointerX(e);
      if (x === null) return;
      const rawZ = Number(settings()?.zoom);
      const zoom = Number.isFinite(rawZ) && rawZ > 0 ? rawZ : 1;
      const next = resolveRailWidth(drag.startW + (x - drag.startX) / zoom, v.missionWidth);
      if (next !== v.missionRailPx) {
        v.missionRailPx = next;
        cx.notify();
      }
    });
  }
  if (typeof handle.on_window_mouse_up === "function") {
    handle = handle.on_window_mouse_up("left", (_e, cx) => {
      if (!v.railDrag) return;
      v.railDrag = null;
      writeSavedRailWidth(v.missionRailPx);
      cx.notify();
    });
  }
  return handle;
}

export function isMissionView(id) {
  return MISSION_VIEWS.some((m) => m.id === id);
}

/** Items in display order: "newest" (default) or "oldest" by created_at; stable otherwise. */
export function sortItems(items, dir = "newest") {
  const list = Array.isArray(items) ? [...items] : [];
  if (dir !== "newest" && dir !== "oldest") return list;
  const ts = (i) => {
    const n = Date.parse(String(i?.created_at || ""));
    return Number.isFinite(n) ? n : 0;
  };
  return list
    .map((item, idx) => ({ item, idx }))
    .sort((a, b) => (dir === "newest" ? ts(b.item) - ts(a.item) : ts(a.item) - ts(b.item)) || a.idx - b.idx)
    .map((x) => x.item);
}

/**
 * Unified Action Focus queue: Open Actions first, followed by Parked ("Saved for later") Actions.
 * Excludes Decisions, FYIs/notices, and Alerts; obeys active workspace filter and sort order
 * within each bucket without mutating server item objects.
 */
export function actionFocusItems(items, parkedActions, { owner = "all", sortDir = "newest" } = {}) {
  const filterOwner = String(owner || "all").toLowerCase();
  const matchesOwner = (item) => filterOwner === "all" || String(item?.owner || "").toLowerCase() === filterOwner;
  const openRaw = (Array.isArray(items) ? items : [])
    .filter((i) => i && i.kind === "action" && !isAlertItem(i) && matchesOwner(i));
  const openCodes = new Set(openRaw.map((i) => i.code).filter(Boolean));
  const parkedRaw = (Array.isArray(parkedActions) ? parkedActions : [])
    .filter((i) => i && !isAlertItem(i) && !openCodes.has(i.code) && matchesOwner(i));
  const openSorted = sortDir ? sortItems(openRaw, sortDir) : openRaw;
  const parkedSorted = sortDir ? sortItems(parkedRaw, sortDir) : parkedRaw;
  return [...openSorted, ...parkedSorted];
}

/** Total open + deduped parked actions across all workspaces (drives the `Actions · N` tab badge). */
export function countAllActions(items, parkedActions) {
  return actionFocusItems(items, parkedActions, { owner: "all", sortDir: null }).length;
}

/** Compact master-list row model (Tier 1B in docs/DESIGN.md). */
export function compactRowModel(item, sc, workspaces = [], { isParked = false } = {}) {
  const alert = isAlertItem(item);
  const parked = Boolean(isParked || item?.parked);
  let kind = "DECISION";
  let color = sc.decision;
  let badgeBorder = tint(sc.decision, "50");
  let secondaryBadge = "";
  let railColor = null;
  let neutralBadge = false;
  if (alert) {
    const sev = alertSeverityInfo(item.alert_meta, sc);
    kind = sev.label;
    color = sev.color;
    badgeBorder = tint(sev.color, "55");
    secondaryBadge = "ALERT";
    railColor = sev.color;
  } else if (item.kind === "action" || parked) {
    kind = "ACTION";
    color = sc.action;
    badgeBorder = tint(sc.action, "66");
    railColor = sc.action;
    if (parked) secondaryBadge = "Saved";
  } else if (item.kind === "notice") {
    kind = "FYI";
    color = sc.fyi;
    badgeBorder = null;
    neutralBadge = true;
  } else if (item.urgency === "urgent") {
    railColor = sc.alertUrgent;
  }
  const isActionLike = item.kind === "action" || parked;
  const hint = isActionLike ? String(item.action_meta?.hint || "").trim() : "";
  const steps = isActionLike ? actionStepsCountLabel(item) : "";
  const summary = String(item.feed_summary || buildFeedSummary(item) || "").trim();
  return {
    code: String(item.code || ""),
    owner: workspaceLabel(item.owner, workspaces),
    kind,
    hint,
    color,
    badgeBorder,
    secondaryBadge,
    railColor,
    neutralBadge,
    parked,
    subject: String(item.subject || "(untitled)"),
    line3: isActionLike && steps ? [steps, hint].filter(Boolean).join(" · ") : summary,
    age: relativeTime(item.created_at),
  };
}

/** The live agent terminal for a card, or null (space-only matches can't drive agent.focus). */
export function peekTargetFor(item, workspaces = []) {
  if (!item) return null;
  let spaceList = [];
  try {
    spaceList = spaces() || [];
  } catch {
    spaceList = [];
  }
  const target = findAgentTarget(item, liveAgentCandidates(), spaceList, workspaces);
  return target && target.kind === "pane" && target.terminal ? target : null;
}

/**
 * Point the { agent: "focused" } peek at the card's agent.
 * Strictly a no-op in default "pinned" mode unless force=true so browsing Steer cards
 * never yanks the right-hand terminal or active Herdr Space.
 */
export function syncAgentPeek(v, item, { force = false } = {}) {
  if (!force && v?.peekMode !== "follow") return false;
  const target = peekTargetFor(item, v.workspaces);
  if (!target || target.terminal === v.peekTerminal) return false;
  v.peekTerminal = target.terminal;
  run("agent.focus", { terminal: target.terminal });
  return true;
}

/** `t`: show/hide the live terminal column (unless Settings > Look turned peek off). */
export function toggleTerminalPeek() {
  let opts = null;
  try {
    opts = layoutOptions();
  } catch {
    opts = null;
  }
  if (opts && opts.triage_terminal_peek === "off") {
    notify({ title: "Steer", body: "Terminal peek is off in Settings › Look.", level: "info", timeout: 2500 });
    return false;
  }
  let tree = null;
  try {
    tree = layout();
  } catch {
    tree = null;
  }
  if (!findLayoutNode(tree, PEEK_BLOCK_ID)) return false;
  run("layout.toggle", { id: PEEK_BLOCK_ID });
  return true;
}

/** Shift+Enter: leave Mission Control for Coding Mode, focused on the card's agent pane. */
export function enterCodingMode(v, item) {
  let tree = null;
  try {
    tree = layout();
  } catch {
    tree = null;
  }
  runCommands(stageSelectCommands(tree, "terminals"));
  const target = peekTargetFor(item, v.workspaces);
  if (target) run("pane.focus", { terminal: target.terminal });
  return Boolean(target);
}

function renderViewTabs(v, t, sc, { scrollable = false } = {}) {
  const actionCount = countAllActions(v.items, v.parkedActions);
  let tabs = h_flex()
    .gap(2)
    .p(2)
    .rounded(7)
    .bg(t.raised)
    .children(
      MISSION_VIEWS.map((m) => {
        const ts = typeScale();
        const active = v.missionView === m.id;
        const showCount = m.id === "actions" && actionCount > 0;
        let lbl = div().text_size(ts.sub).font_semibold().text_color(active ? t.foreground : t.muted).child(m.label);
        if (typeof lbl.whitespace_nowrap === "function") lbl = lbl.whitespace_nowrap();
        let cnt = showCount
          ? div().text_size(ts.pill).font_bold().text_color(sc.action).child(`· ${actionCount}`)
          : null;
        if (cnt && typeof cnt.whitespace_nowrap === "function") cnt = cnt.whitespace_nowrap();
        return h_flex()
          .id(`mission-view-${m.id}`)
          .h(24)
          .px(8)
          .gap(4)
          .items_center()
          .rounded(5)
          .flex_none()
          .bg(active ? t.background : t.raised)
          .cursor_pointer()
          .hover((s) => s.bg(active ? t.background : (t.hover || t.selected)))
          .on_click((_e, cx) => v.setMissionView(m.id, cx))
          .child(lbl)
          .when(Boolean(cnt), (el) => el.child(cnt));
      }),
    );
  if (scrollable) tabs = tabs.flex_1().min_w(0).overflow_x_scroll();
  else tabs = tabs.flex_none();
  return tabs;
}

/**
 * Sub-header pill keys: "all", then configured workspaces (in config order) and any other owner,
 * kept only while they have open cards. The active filter stays visible even at 0 so it can be
 * cleared, and 0-count pills never crowd the 40px bar.
 */
export function missionPillKeys(items, workspaces, activeOwner = "all") {
  const counts = new Map();
  for (const i of Array.isArray(items) ? items : []) {
    const own = String(i?.owner || "").toLowerCase();
    if (own) counts.set(own, (counts.get(own) || 0) + 1);
  }
  const configured = (Array.isArray(workspaces) ? workspaces : []).map((w) => String(w?.id || "").toLowerCase()).filter(Boolean);
  const active = String(activeOwner || "all").toLowerCase();
  const owners = [...new Set([...configured, ...counts.keys()])]
    .filter((key) => key !== "all" && ((counts.get(key) || 0) > 0 || key === active));
  if (active !== "all" && !owners.includes(active)) owners.push(active);
  return { keys: ["all", ...owners], counts };
}

function renderWorkspacePills(v, t, { narrow = false } = {}) {
  const sourceItems = v.missionView === "actions"
    ? actionFocusItems(v.items, v.parkedActions, { owner: "all", sortDir: null })
    : v.items;
  const { keys: allKeys, counts } = missionPillKeys(sourceItems, v.workspaces, v.activeOwner);
  // Below 600px, condense workspace pills to `All · N` (+ active filter if set) so nothing clips.
  const activeKey = String(v.activeOwner || "all").toLowerCase();
  const keys = narrow
    ? (activeKey !== "all" ? ["all", activeKey] : ["all"])
    : allKeys;
  return h_flex()
    .id("mission-pills")
    .flex_1()
    .min_w(0)
    .gap(4)
    .items_center()
    .overflow_x_scroll()
    .children(
      keys.map((key) => {
        const ts = typeScale();
        const active = v.activeOwner === key;
        const n = key === "all" ? sourceItems.length : (counts.get(key) || 0);
        const label = key === "all" ? `All · ${n}` : `${workspaceLabel(key, v.workspaces)} · ${n}`;
        let txt = div().text_size(ts.pill).font_semibold().text_color(active ? t.accent : t.muted).child(label);
        if (typeof txt.whitespace_nowrap === "function") txt = txt.whitespace_nowrap();
        return h_flex()
          .id(`mission-pill-${key}`)
          .h(24)
          .px(8)
          .items_center()
          .rounded(99)
          .flex_none()
          .bg(active ? tint(t.accent, "24") : t.background)
          .border_1()
          .border_color(active ? t.accent : t.border)
          .opacity(n || active || key === "all" ? 1 : 0.6)
          .cursor_pointer()
          .on_click((_e, cx) => v.setOwnerFilter(key, cx))
          .child(txt);
      }),
    );
}

function renderConnection(v, t, sc, compact = false) {
  const color = v.error ? sc.alertUrgent : v.loading ? sc.alertWatch : (t.done || sc.alertResolved);
  const label = v.error ? "Offline" : v.loading ? "Syncing" : "Live";
  return h_flex()
    .id("mission-connection")
    .gap(5)
    .items_center()
    .flex_none()
    .child(div().size(7).rounded(99).bg(color))
    .when(!compact || Boolean(v.error), (el) => el.child(div().text_size(typeScale().pill).font_semibold().text_color(t.muted).child(label)));
}

export function shortPinLabel(label, max = 14) {
  const s = String(label || "").trim();
  if (!s) return "";
  return s.length > max ? `${s.slice(0, Math.max(1, max - 1))}…` : s;
}

function peekPill(id, label, { bg, border, fg, dotColor, onClick, onRightClick }) {
  let txt = div().text_size(typeScale().pill).font_semibold().text_color(fg).child(label);
  if (typeof txt.whitespace_nowrap === "function") txt = txt.whitespace_nowrap();
  let el = h_flex()
    .id(id)
    .h(24)
    .px(8)
    .gap(5)
    .items_center()
    .rounded(6)
    .flex_none()
    .bg(bg)
    .border_1()
    .border_color(border)
    .cursor_pointer()
    .when(Boolean(dotColor), (e) => e.child(div().size(6).rounded(99).bg(dotColor).flex_none()))
    .child(txt);
  if (onClick) el = el.on_click(onClick);
  if (onRightClick && typeof el.on_mouse_down === "function") {
    el = el.on_mouse_down("right", (e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      onRightClick(e, cx);
    });
  }
  return el;
}

/**
 * Compact Pin vs Follow control for the Mission Control sub-header (pure read, zero writes).
 * - Pinned (default, steady): `Pin · <label>` (click toggles Follow; Shift/right-click updates pin).
 * - Pinned (drifted to another terminal): highlighted `↩ <label>` 1-click snap-back + `Set pin` + `Follow`.
 * - Follow (opt-in): highlighted `Follow` pill (click returns to Pinned).
 */
export function renderPeekControl(v, t, sc, compact = false) {
  const mode = v.peekMode === "follow" ? "follow" : "pinned";
  const pin = sanitizePinnedTerminal(v.pinnedTerminal);
  const cur = currentFocusedTerminal();
  const drifted = mode === "pinned" && Boolean(pin) && Boolean(cur) && cur.terminal !== pin.terminal;
  const lbl = shortPinLabel(pin?.label, compact ? 9 : 14);

  if (mode === "follow") {
    return h_flex()
      .id("mission-peek-control")
      .gap(4)
      .items_center()
      .flex_none()
      .child(
        peekPill("mission-peek-mode", "Follow", {
          bg: tint(t.accent, "22"),
          border: t.accent,
          fg: t.accent,
          dotColor: t.accent,
          onClick: (_e, cx) => v.togglePeekMode(cx),
        }),
      );
  }

  if (drifted) {
    return h_flex()
      .id("mission-peek-control")
      .gap(4)
      .items_center()
      .flex_none()
      .child(
        peekPill("mission-peek-snap", `↩ ${lbl || pin.terminal}`, {
          bg: tint(sc.action, "24"),
          border: sc.action,
          fg: sc.action,
          onClick: (_e, cx) => v.snapBackToPinned(cx),
        }),
      )
      .child(
        peekPill("mission-peek-set", compact ? "Pin" : "Set pin", {
          bg: t.background,
          border: t.border,
          fg: t.muted,
          onClick: (_e, cx) => v.pinCurrentTerminal(cx),
        }),
      )
      .when(!compact, (el) =>
        el.child(
          peekPill("mission-peek-mode", "Follow", {
            bg: t.background,
            border: t.border,
            fg: t.muted,
            onClick: (_e, cx) => v.togglePeekMode(cx),
          }),
        ),
      );
  }

  const pinText = pin ? (compact ? "Pin" : `Pin · ${lbl}`) : "Pin";
  return h_flex()
    .id("mission-peek-control")
    .gap(4)
    .items_center()
    .flex_none()
    .child(
      peekPill("mission-peek-mode", pinText, {
        bg: t.background,
        border: t.border,
        fg: t.foreground,
        dotColor: sc.action,
        onClick: (e, cx) => {
          if (e?.modifiers?.shift) v.pinCurrentTerminal(cx);
          else v.togglePeekMode(cx);
        },
        onRightClick: (_e, cx) => v.pinCurrentTerminal(cx),
      }),
    )
    .when(!pin && Boolean(cur), (el) =>
      el.child(
        peekPill("mission-peek-set", compact ? "Set" : "Set pin", {
          bg: t.background,
          border: t.border,
          fg: t.muted,
          onClick: (_e, cx) => v.pinCurrentTerminal(cx),
        }),
      ),
    );
}

export function renderSubHeader(v, t, sc) {
  const narrow = isCompactMissionWidth(v.missionWidth);
  const compact = narrow || (Number(v.missionWidth) > 0 && Number(v.missionWidth) < 760);
  const sortBtn = actionButton(t, {
    id: "mission-sort-btn",
    label: compact ? (v.sortDir === "oldest" ? "↑" : "↓") : (v.sortDir === "oldest" ? "Oldest ↑" : "Newest ↓"),
    variant: "subtle",
    onClick: (_e, cx) => v.toggleSort(cx),
  });
  const gearBtn = iconBtn(t, {
    id: "mission-gear",
    icon: "gear",
    color: v.missionView === "settings" ? t.accent : t.muted,
    onClick: (_e, cx) => v.setMissionView("settings", cx),
  });
  if (narrow) {
    return v_flex()
      .id("mission-subheader")
      .w_full()
      .bg(t.chrome || t.surface)
      .border_b(1)
      .border_color(t.border)
      .flex_none()
      .child(
        h_flex()
          .w_full()
          .h(34)
          .px(8)
          .gap(6)
          .items_center()
          .child(renderViewTabs(v, t, sc, { scrollable: true }))
          .child(gearBtn),
      )
      .child(
        h_flex()
          .w_full()
          .h(32)
          .px(8)
          .gap(6)
          .items_center()
          .border_t(1)
          .border_color(t.border)
          .child(renderWorkspacePills(v, t, { narrow: true }))
          .child(renderPeekControl(v, t, sc, true))
          .child(sortBtn)
          .child(renderConnection(v, t, sc, true)),
      );
  }
  return h_flex()
    .id("mission-subheader")
    .w_full()
    .h(SUBHEADER_PX)
    .px(10)
    .gap(compact ? 6 : 8)
    .items_center()
    .bg(t.chrome || t.surface)
    .border_b(1)
    .border_color(t.border)
    .flex_none()
    .child(renderViewTabs(v, t, sc))
    .child(renderWorkspacePills(v, t))
    .child(renderPeekControl(v, t, sc, compact))
    .child(sortBtn)
    .child(renderConnection(v, t, sc, compact))
    .child(gearBtn);
}

/** Shared back header bar when Mission Control (Deck, Actions, Activity) collapses to single-column drill-in. */
export function renderCompactBackBar(v, t, { id = "mission-compact-back", label = "Back to Deck", code = "" } = {}) {
  const ts = typeScale();
  let lbl = div().text_size(ts.sub).font_semibold().text_color(t.foreground).child(`← ${label}`);
  if (typeof lbl.whitespace_nowrap === "function") lbl = lbl.whitespace_nowrap();
  return h_flex()
    .id(`${id}-bar`)
    .w_full()
    .h(34)
    .px(10)
    .gap(8)
    .items_center()
    .justify_between()
    .bg(t.chrome || t.surface)
    .border_b(1)
    .border_color(t.border)
    .flex_none()
    .child(
      h_flex()
        .id(id)
        .h(24)
        .px(8)
        .gap(4)
        .items_center()
        .rounded(6)
        .bg(t.raised)
        .cursor_pointer()
        .hover((s) => s.bg(t.hover || t.selected))
        .on_click((_e, cx) => v.exitCompactDrill(cx))
        .child(lbl),
    )
    .when(Boolean(code), (el) =>
      el.child(div().text_size(ts.pill).font_semibold().text_color(t.dim || t.muted).child(String(code))),
    );
}

/**
 * One tight master-list row with instant 50ms Action vs Decision vs Alert vs FYI contrast:
 * - Action:   3px cobalt left rail + outlined cobalt ACTION pill + neutral hint pill
 * - Decision: clean border (no cobalt rail; crimson rail only if urgent) + teal DECISION pill
 * - Alert:    3px crimson/amber/green rail + URGENT/WATCH pill + neutral ALERT pill
 * - FYI:      clean border + quiet neutral FYI pill
 */
export function renderCompactRow(v, t, sc, item, idx, selected, { isParked = false } = {}) {
  const ts = typeScale();
  const m = compactRowModel(item, sc, v.workspaces, { isParked });
  const selAccent = m.railColor || m.color || t.accent;
  return h_flex()
    .id(`mission-row-${m.code}`)
    .w_full()
    .min_h(ROW_MIN_PX)
    .items_stretch()
    .rounded(8)
    .bg(selected ? tint(selAccent, "16") : t.background)
    .border_1()
    .border_color(selected ? selAccent : t.border)
    .cursor_pointer()
    .hover((s) => s.bg(selected ? tint(selAccent, "22") : (t.hover || t.raised)))
    .on_click((_e, cx) => v.selectIndex(idx, cx, { drill: true }))
    .when(Boolean(m.railColor), (el) => el.child(div().id(`mission-row-rail-${m.code}`).w(3).rounded(2).bg(m.railColor).flex_none()))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .px(9)
        .py(7)
        .gap(4)
        .child(
          h_flex()
            .gap(5)
            .items_center()
            .child(
              pill(t, m.kind, {
                fg: m.color,
                bg: m.neutralBadge ? t.raised : tint(m.color, "20"),
                border: m.badgeBorder,
                size: ts.pill,
              }),
            )
            .when(Boolean(m.secondaryBadge), (el) => el.child(pill(t, m.secondaryBadge, { fg: t.muted, bg: t.raised, size: ts.pill })))
            .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).truncate().child(m.owner))
            .when(Boolean(m.hint), (el) => el.child(pill(t, m.hint, { fg: t.muted, bg: t.raised, size: ts.pill })))
            .child(div().flex_1())
            .child(div().text_size(ts.pill).text_color(t.dim || t.muted).flex_none().child(m.age)),
        )
        .child(div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).truncate().child(m.subject))
        .when(Boolean(m.line3), (el) => el.child(div().text_size(ts.sub).text_color(t.muted).truncate().child(m.line3))),
    );
}

function renderEmptyCanvas(t, title, body) {
  const ts = typeScale();
  return v_flex()
    .size_full()
    .items_center()
    .justify_center()
    .gap(4)
    .child(div().text_size(ts.heading).font_semibold().text_color(t.foreground).child(title))
    .child(div().text_size(ts.body).text_color(t.muted).child(body));
}

function renderColdStartSkeleton(t, count = 3) {
  const rows = [];
  for (let i = 0; i < count; i += 1) {
    rows.push(
      v_flex()
        .id(`skeleton-row-${i}`)
        .w_full()
        .p(10)
        .gap(6)
        .rounded(8)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(div().w(52).h(12).rounded(4).bg(t.raised))
            .child(div().w(68).h(10).rounded(4).bg(t.raised)),
        )
        .child(div().w_full().h(13).rounded(4).bg(t.raised))
        .child(div().w(140).h(10).rounded(4).bg(t.raised)),
    );
  }
  return v_flex().id("steer-skeleton").w_full().gap(6).children(rows);
}

function renderActionsEmptyCanvas(v, t, sc) {
  const ts = typeScale();
  const totalAll = countAllActions(v.items, v.parkedActions);
  const filteredOut = v.activeOwner !== "all" && totalAll > 0;
  const wsName = workspaceLabel(v.activeOwner, v.workspaces);
  return v_flex()
    .id("actions-empty-state")
    .size_full()
    .items_center()
    .justify_center()
    .p(16)
    .child(
      v_flex()
        .max_w(380)
        .w_full()
        .p(18)
        .gap(10)
        .items_center()
        .rounded(12)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(div().size(10).rounded(99).bg(t.done || sc.alertResolved))
        .child(
          div()
            .text_size(ts.heading)
            .font_semibold()
            .text_color(t.foreground)
            .child(filteredOut ? `No actions in ${wsName}` : "All actions clear"),
        )
        .child(
          div()
            .text_size(ts.body)
            .text_color(t.muted)
            .child(
              filteredOut
                ? `${totalAll} ${totalAll === 1 ? "action" : "actions"} waiting in other workspaces.`
                : "No open or saved actions left to run right now.",
            ),
        )
        .child(
          h_flex()
            .gap(8)
            .pt(4)
            .items_center()
            .when(filteredOut, (el) =>
              el.child(
                actionButton(t, {
                  id: "actions-show-all",
                  label: `Show all (${totalAll})`,
                  variant: "subtle",
                  onClick: (_e, cx) => v.setOwnerFilter("all", cx),
                }),
              ),
            )
            .child(
              actionButton(t, {
                id: "actions-back-to-deck",
                label: "Back to Deck",
                variant: "primary",
                onClick: (_e, cx) => v.setMissionView("deck", cx),
              }),
            ),
        ),
    );
}

function renderDeckView(v, t, sc) {
  const actionsOnly = v.missionView === "actions";
  const narrow = isCompactMissionWidth(v.missionWidth);
  const list = v.visibleItems();
  const parkedCodes = new Set((Array.isArray(v.parkedActions) ? v.parkedActions : []).map((p) => p?.code).filter(Boolean));
  const item = v.missionDetailItem();

  // Compact / half-screen (< 600px): progressive single-column drill-in (Queue OR Detail + Back).
  if (narrow) {
    let wrap = v_flex()
      .id(actionsOnly ? "mission-actions-compact" : "mission-deck-compact")
      .flex_1()
      .min_h(0)
      .w_full();
    if (typeof wrap.on_size_change === "function") {
      wrap = wrap.on_size_change((size, cx) => {
        const w = logicalPx(size?.width);
        if (w > 0 && w !== v.missionWidth) {
          v.missionWidth = w;
          cx.notify();
        }
      });
    }
    if (v.compactDrillOpen && item) {
      const isParked = Boolean(item.parked || parkedCodes.has(item.code));
      return wrap
        .child(
          renderCompactBackBar(v, t, {
            id: "mission-compact-back",
            label: actionsOnly ? "Back to Actions" : "Back to Deck",
            code: item.code,
          }),
        )
        .child(
          v_flex()
            .id("mission-detail")
            .flex_1()
            .min_w(0)
            .min_h(0)
            .w_full()
            .child(renderDetailView(v, t, item, { workspaces: v.workspaces, isParked, embedded: true })),
        );
    }
    const listCol = v_flex()
      .id("mission-rail")
      .w_full()
      .flex_1()
      .min_h(0)
      .p(8)
      .gap(6)
      .overflow_y_scrollbar()
      .track_scroll(v.scrollHandle);
    if (!v.hasLoadedOnce && v.loading && !list.length) {
      listCol.child(renderColdStartSkeleton(t, 3));
    } else if (list.length) {
      listCol.children(
        list.map((rowItem, idx) =>
          renderCompactRow(
            v,
            t,
            sc,
            rowItem,
            idx,
            idx === v.selectedIdx && (!v.detailCode || v.detailCode === rowItem.code),
            { isParked: Boolean(rowItem.parked || parkedCodes.has(rowItem.code)) },
          ),
        ),
      );
    } else if (actionsOnly) {
      listCol.child(renderActionsEmptyCanvas(v, t, sc));
    } else if (!v.items.length && v.activeOwner === "all") {
      listCol.child(v.renderEmptyState(t));
    } else {
      listCol.child(
        v_flex()
          .p(12)
          .gap(3)
          .rounded(8)
          .bg(t.background)
          .border_1()
          .border_color(t.border)
          .child(div().text_size(typeScale().cardTitle).font_semibold().text_color(t.foreground).child("All clear"))
          .child(div().text_size(typeScale().sub).text_color(t.muted).child("Nothing open in this view.")),
      );
    }
    if (!actionsOnly) {
      const shelves = renderShelves(v, t, {
        parkedActions: v.parkedActions,
        waiting: v.waiting,
        snoozed: v.snoozed,
        workspaces: v.workspaces,
      });
      if (shelves) listCol.child(shelves);
    }
    return wrap.child(listCol);
  }

  const railW = resolveRailWidth(v.missionRailPx, v.missionWidth);
  const rail = v_flex()
    .id("mission-rail")
    .w(railW)
    .h_full()
    .min_h(0)
    .flex_none()
    .p(8)
    .gap(6)
    .overflow_y_scrollbar()
    .track_scroll(v.scrollHandle);
  if (!v.hasLoadedOnce && v.loading && !list.length) {
    rail.child(renderColdStartSkeleton(t, 3));
  } else if (list.length) {
    rail.children(
      list.map((rowItem, idx) =>
        renderCompactRow(
          v,
          t,
          sc,
          rowItem,
          idx,
          idx === v.selectedIdx && (!v.detailCode || v.detailCode === rowItem.code),
          { isParked: Boolean(rowItem.parked || parkedCodes.has(rowItem.code)) },
        ),
      ),
    );
  } else {
    rail.child(
      v_flex()
        .p(12)
        .gap(3)
        .rounded(8)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(typeScale().cardTitle).font_semibold().text_color(t.foreground).child(actionsOnly ? "All actions clear" : "All clear"))
        .child(
          div()
            .text_size(typeScale().sub)
            .text_color(t.muted)
            .child(actionsOnly ? "No open or saved actions in this view." : "Nothing open in this view."),
        ),
    );
  }
  if (!actionsOnly) {
    const shelves = renderShelves(v, t, {
      parkedActions: v.parkedActions,
      waiting: v.waiting,
      snoozed: v.snoozed,
      workspaces: v.workspaces,
    });
    if (shelves) rail.child(shelves);
  }

  const canvas = v_flex()
    .id("mission-detail")
    .flex_1()
    .min_w(0)
    .h_full()
    .min_h(0);
  // Detail scrolls its own body and pins its CTA bar; the empty states scroll in a padded canvas.
  if (!item) canvas.p(14).overflow_y_scrollbar();
  if (item) {
    const isParked = Boolean(item.parked || parkedCodes.has(item.code));
    canvas.child(renderDetailView(v, t, item, { workspaces: v.workspaces, isParked, embedded: true }));
  } else if (!v.hasLoadedOnce && v.loading) {
    canvas.child(renderColdStartSkeleton(t, 2));
  } else if (actionsOnly) {
    canvas.child(renderActionsEmptyCanvas(v, t, sc));
  } else if (!v.items.length && v.activeOwner === "all") {
    canvas.child(v.renderEmptyState(t));
  } else {
    canvas.child(renderEmptyCanvas(t, "Select a card", "j / k to move · t to peek at the agent · Shift+Enter to code"));
  }
  let split = h_flex().id(actionsOnly ? "mission-actions" : "mission-deck").flex_1().min_h(0).w_full().items_stretch();
  if (typeof split.on_size_change === "function") {
    split = split.on_size_change((size, cx) => {
      const w = logicalPx(size?.width);
      if (w > 0 && w !== v.missionWidth) {
        v.missionWidth = w;
        cx.notify();
      }
    });
  }
  return split.child(rail).child(renderSplitHandle(v, t)).child(canvas);
}

/** The whole Mission Control view (below the undo/error bars main.js adds). */
export function renderMissionBody(v, t, sc) {
  if (v.missionView === "activity") return renderActivityView(v, t, { layout: "split" });
  if (v.missionView === "fleet" || v.missionView === "machine") {
    return v_flex()
      .id("mission-system")
      .flex_1()
      .min_h(0)
      .w_full()
      .p(12)
      .overflow_y_scrollbar()
      .on_size_change((size, cx) => {
        // Layout px (window px ÷ zoom) pick 3 or 4 Machine tile columns; handlers only, never render().
        const w = logicalPx(size?.width);
        if (w !== v.system.width) {
          v.system.width = w;
          cx.notify();
        }
      })
      .child(renderSystemSegment(v, t, { surface: "mission", segment: v.missionView }));
  }
  if (v.missionView === "settings") {
    return v_flex()
      .id("mission-settings")
      .flex_1()
      .min_h(0)
      .w_full()
      .p(14)
      .gap(10)
      .overflow_y_scrollbar()
      .child(div().max_w(560).w_full().child(renderSetupView(v, t)))
      .child(
        div()
          .text_size(typeScale().sub)
          .text_color(t.muted)
          .child(`Polls every ${Math.round((v.pollMs || 8000) / 1000)}s while this view is on screen; System refreshes every 45s while open.`),
      );
  }
  return renderDeckView(v, t, sc);
}

