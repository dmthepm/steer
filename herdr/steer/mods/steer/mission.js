// Mission Control (role: "mission"): the `triage-steer` block of the Steer layout, shown beside the
// always-mounted `terminals` row (the live active tab), so tab clicks and tab keys stay live in Deck.
//
//   No nav row of its own: steer-tabs' one job bar (Terminals | Deck | Agents | Machine, plus + Dump
//   and the You button where the gear was) picks the view. Deck view: a proportional compact master list
//   (clamp(264, 28%, 380) until dragged; 68–76px rows + collapsible shelves) under its own queue
//   header (the `Actions · N` filter chip, workspace pills with +N overflow, Pin, Newest/Oldest),
//   laid out by a measured budget (planRailHeader), beside a flex_1 Card Detail canvas (content
//   measure <= 760px) that follows the selection immediately; single-column drill-in below 560px.
//
// Terminals beside Mission: the right side is Herdr's own active tab, so browsing or clicking cards
// never moves it or the active Herdr Space. The pinned terminal (steer:pinned-terminal, peek mode
// always "pinned"; a saved "follow" from older releases reads as "pinned") is the card handoff target.
// Explicit <agent> ↗ chips and Agents team rows `pane.focus` that agent on demand (its tab shows on the
// right) without overwriting the pin, lighting up a 1-click `↩ <label>` snap-back button in the
// queue header. `t` toggles the terminals column; Shift+Enter jumps to Coding Mode focused on the
// card's agent pane. None of this ever writes storage or runs commands inside render().

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { agents, focused, layout, layoutOptions, notify, run, settings, spaces, terminals } from "herdr";
import { renderActivityView, renderYouSectionBar } from "./activity.js";
import {
  actionStepsCountLabel,
  alertSeverityInfo,
  detailSysButton,
  kindBadge,
  renderDetailView,
  renderSetupView,
  renderShelves,
} from "./cards.js";
import { buildFeedSummary, isAlertItem, systemOwnerId, releaseStripModel } from "./steer_core.js";
import { TERMINALS_BLOCK_ID, findLayoutNode, stageOf, stageSelectCommands } from "./steer_bus.js";
import { renderSystemSegment } from "./system.js";
import {
  actionButton,
  CHIP_GAP_PX,
  CHIP_PAD_PX,
  chip,
  findAgentTarget,
  iconBtn,
  iconEl,
  isLiveAddress,
  liveAgentCandidates,
  logicalPx,
  pill,
  relativeTime,
  runCommands,
  tint,
  typeScale,
  workspaceLabel,
} from "./ui.js";

/** Mission's jobs, in the job bar's order (steer-tabs renders the bar; Mission has no tab row). */
export const MISSION_VIEWS = Object.freeze([
  Object.freeze({ id: "deck", label: "Deck" }),
  Object.freeze({ id: "agents", label: "Agents" }),
  Object.freeze({ id: "machine", label: "Machine" }),
]);
/** "actions" is the Deck with its `Actions` filter chip pressed (not a job of its own). */
export const ACTIONS_FILTER_VIEW = "actions";
/** You (Later · History · Settings) opens from the top bar's You button, where the gear was. */
export const MISSION_YOU_VIEW = "you";
export const RAIL_HEADER_ROW_PX = 36;
export const MASTER_RAIL_DEFAULT_PX = 264;
export const MASTER_RAIL_MIN_PX = 180;
export const MASTER_RAIL_MAX_PX = 440;
/** The never-dragged rail grows with Mission width: clamp(264, 28%, 380). */
export const MASTER_RAIL_AUTO_MAX_PX = 380;
export const MASTER_RAIL_RATIO = 0.28;
export const DETAIL_MIN_PX = 300;
export const SPLITTER_PX = 6;
export const MASTER_RAIL_PX = MASTER_RAIL_DEFAULT_PX;
/**
 * Single-column drill-in below 560 logical px of the Steer block (window px ÷ zoom). A 1280px
 * laptop with the sidebar open and the terminal peek showing gives Mission ~596px: still 2-pane.
 */
export const COMPACT_MISSION_PX = 560;
export const RAIL_WIDTH_KEY = "steer:mission-rail-px";
export const PEEK_MODE_KEY = "steer:peek-mode";
export const PINNED_TERMINAL_KEY = "steer:pinned-terminal";
export const PEEK_MODES = Object.freeze(["pinned"]);
export const HANDOFF_TERMINAL_RE = /^[a-zA-Z0-9._-]+\/[a-zA-Z0-9_-]+$|^[a-zA-Z0-9_-]+$/;
export const HANDOFF_CODE_RE = /^[A-Z]{1,3}[1-9][0-9]{0,4}$/;
const PIN_LABEL_MAX = 24;
export const ROW_MIN_PX = 68;
export const PEEK_BLOCK_ID = TERMINALS_BLOCK_ID;
const SPLITTER_DBLCLICK_MS = 350;

/** Collapse Mission Control 2-pane (Queue | Detail) into single-column drill-in below 560px. */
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

/** Default rail for a Mission width nobody has dragged: clamp(264, round(28%), 380). */
export function defaultRailWidth(containerPx = 0) {
  const w = Number(containerPx);
  if (!Number.isFinite(w) || w <= 0) return MASTER_RAIL_DEFAULT_PX;
  return Math.max(MASTER_RAIL_DEFAULT_PX, Math.min(MASTER_RAIL_AUTO_MAX_PX, Math.round(w * MASTER_RAIL_RATIO)));
}

/**
 * The rail width actually rendered: an explicitly dragged width (v.missionRailPx) wins, otherwise
 * the proportional default. Either way Detail keeps >= DETAIL_MIN_PX, so as Mission widens the
 * Detail column never gets narrower.
 */
export function missionRailWidth(v) {
  const dragged = Number(v?.missionRailPx);
  const preferred = Number.isFinite(dragged) && dragged > 0 ? dragged : defaultRailWidth(v?.missionWidth);
  return resolveRailWidth(preferred, v?.missionWidth);
}

/** The saved (explicitly dragged) rail width, or null when the rail should stay proportional. */
export function readSavedRailWidth() {
  try {
    if (typeof localStorage === "undefined") return null;
    const raw = localStorage.getItem(RAIL_WIDTH_KEY);
    const n = raw === null ? NaN : Number(raw);
    return Number.isFinite(n) && n >= MASTER_RAIL_MIN_PX ? resolveRailWidth(n) : null;
  } catch {
    return null;
  }
}

/** Persist a dragged rail width; null forgets it so the rail goes back to proportional. */
export function writeSavedRailWidth(px) {
  try {
    if (typeof localStorage === "undefined") return;
    if (px === null || px === undefined) localStorage.removeItem(RAIL_WIDTH_KEY);
    else localStorage.setItem(RAIL_WIDTH_KEY, String(resolveRailWidth(px)));
  } catch {
    // Ignore storage failures.
  }
}

/** Always "pinned": auto-follow was removed (card clicks must never switch terminals). */
export function readPeekMode() {
  return "pinned";
}

export function writePeekMode(_mode) {
  const next = "pinned";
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
  if (!pin || !isLiveAddress(pin.terminal)) return false;
  v.peekTerminal = pin.terminal;
  run("pane.focus", { terminal: pin.terminal });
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

/** Peek mode is always "pinned"; this normalizes a stale saved value and keeps the pin live. */
export function setPeekMode(v, _mode, cx) {
  v.peekMode = "pinned";
  writePeekMode("pinned");
  ensurePinnedTerminal(v, { persist: true });
  cx?.notify?.();
  return "pinned";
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
  const live = allLiveTerminals();
  const isLive = (addr) => !live.length || live.some((item) => item && item.address === addr);
  const pin = sanitizePinnedTerminal(v?.pinnedTerminal);
  const pinAlive = pin && isLive(pin.terminal);
  let candidate = pinAlive ? pin : resolveInitialPin(live);
  if (candidate && !isLive(candidate.terminal)) {
    const marked = live.find((item) => item && item.address && item.focused === true);
    candidate = marked
      ? { terminal: String(marked.address), label: friendlyTerminalLabel(marked, liveSpaceList(), marked.address) }
      : null;
  }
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

/** `hc send` holds for up to 60s after the last key typed in the target's text box, so allow longer. */
export const HANDOFF_TIMEOUT_MS = 75000;
/** A send still running after this long says so. */
export const HANDOFF_SLOW_MS = 3000;
const HANDOFF_REASON_MAX = 140;
const ANSI_RE = /\u001B(?:\[[0-?]*[ -/]*[@-~]|\][^\u0007\u001B]*(?:\u0007|\u001B\\)?|.)/g;
// Control characters, line separators, and the invisible or direction-changing ones.
const UNPRINTABLE_RE = /[\u0000-\u001F\u007F-\u009F\u061C\u200B-\u200F\u2028-\u202E\u2060-\u206F\uFEFF]+/g;

function plainLine(value) {
  const text = String(value ?? "").replace(ANSI_RE, "").replace(UNPRINTABLE_RE, " ").replace(/\s+/g, " ").trim();
  const chars = Array.from(text);
  return chars.length > HANDOFF_REASON_MAX ? `${chars.slice(0, HANDOFF_REASON_MAX - 1).join("").trimEnd()}…` : text;
}

/**
 * Why a finished send failed, as one short plain line. `hc` prints `{"error":{"message"}}` on
 * stderr; anything else falls back to the first line with words in it, then to the exit code.
 */
export function handoffFailureReason(res) {
  const lines = [res?.stderr, res?.stdout].flatMap((s) => String(s ?? "").slice(0, 8192).split(/\r?\n/));
  for (const line of lines) {
    try {
      const message = plainLine(JSON.parse(line)?.error?.message);
      if (message) return message;
    } catch {
      // Not a JSON line.
    }
  }
  return lines.map(plainLine).find((line) => /[^\s!-/:-@[-`{-~]/.test(line)) || `exit code ${res?.code ?? "unknown"}`;
}

/** Short plain text of a rejected `exec` (the program could not start). */
export function handoffErrorText(err) {
  return plainLine(err?.message ?? err) || "the command did not run";
}

/**
 * `exec` rejects both on a timeout and when the program cannot start, with no field to tell them
 * apart. The elapsed time decides; the message is a second hint.
 */
export function isHandoffTimeout(err, elapsedMs) {
  return elapsedMs >= HANDOFF_TIMEOUT_MS || /took longer than|timed out/i.test(String(err?.message ?? err ?? ""));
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
 * and resets to the proportional default rail on double-click.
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
        v.missionRailPx = null;
        writeSavedRailWidth(null);
        cx.notify();
        return;
      }
      const x = pointerX(e);
      if (x === null) return;
      const startW = missionRailWidth(v);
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
  return id === ACTIONS_FILTER_VIEW || id === MISSION_YOU_VIEW || MISSION_VIEWS.some((m) => m.id === id);
}

/** The job a Mission view belongs to (the Actions filter is the Deck): deck · agents · machine · you. */
export function missionJob(view) {
  if (view === ACTIONS_FILTER_VIEW) return "deck";
  return MISSION_VIEWS.some((m) => m.id === view) || view === MISSION_YOU_VIEW ? view : "deck";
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
  const filterOwner = String(owner || "all");
  const matchesOwner = (item) => filterOwner === "all" || item?.owner === filterOwner;
  const openRaw = (Array.isArray(items) ? items : [])
    .filter((i) => i && i.kind === "action" && !isAlertItem(i) && matchesOwner(i));
  const openCodes = new Set(openRaw.map((i) => i.code).filter(Boolean));
  const parkedRaw = (Array.isArray(parkedActions) ? parkedActions : [])
    .filter((i) => i && !isAlertItem(i) && !openCodes.has(i.code) && matchesOwner(i));
  const openSorted = sortDir ? sortItems(openRaw, sortDir) : openRaw;
  const parkedSorted = sortDir ? sortItems(parkedRaw, sortDir) : parkedRaw;
  return [...openSorted, ...parkedSorted];
}

/** Total open + deduped parked actions across all workspaces (drives the `Actions · N` chip). */
export function countAllActions(items, parkedActions) {
  return actionFocusItems(items, parkedActions, { owner: "all", sortDir: null }).length;
}

/** Compact master-list row model (Tier 1B in docs/DESIGN.md). */
export function compactRowModel(item, sc, workspaces = [], { isParked = false } = {}) {
  const alert = isAlertItem(item);
  const parked = Boolean(isParked || item?.parked);
  let kind = "DECISION";
  let color = sc.decision;
  let secondaryBadge = "";
  let railColor = null;
  let neutralBadge = false;
  let sev = null;
  if (alert) {
    sev = alertSeverityInfo(item.alert_meta, sc);
    kind = sev.label;
    color = sev.color;
    secondaryBadge = "ALERT";
    railColor = sev.color;
  } else if (item.kind === "action" || parked) {
    kind = "ACTION";
    color = sc.action;
    railColor = sc.action;
    if (parked) secondaryBadge = "Saved";
  } else if (item.kind === "notice") {
    kind = "FYI";
    color = sc.fyi;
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
    secondaryBadge,
    railColor,
    neutralBadge,
    sev,
    parked,
    subject: String(item.subject || "(untitled)"),
    line3: isActionLike && steps ? [steps, hint].filter(Boolean).join(" · ") : summary,
    age: relativeTime(item.created_at),
  };
}

/** The live agent terminal for a card, or null (space-only matches can't drive pane.focus). */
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
 * Show the card's agent on the right: `pane.focus` selects its space and tab in the terminals.
 * A no-op unless force=true (an explicit user action), so selecting or clicking Steer cards
 * never yanks the right-hand terminal or active Herdr Space.
 */
export function syncAgentPeek(v, item, { force = false } = {}) {
  if (!force) return false;
  const target = peekTargetFor(item, v.workspaces);
  if (!target || target.terminal === v.peekTerminal) return false;
  v.peekTerminal = target.terminal;
  run("pane.focus", { terminal: target.terminal });
  return true;
}

/** `t`: show/hide the terminals beside Mission, in Deck only (unless Settings > Look turned peek off). */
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
  // Outside Deck the terminals are the whole stage: hiding them would blank the sheet.
  if (!findLayoutNode(tree, PEEK_BLOCK_ID) || stageOf(tree) !== "triage") return false;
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

// ---- Sub-header: measured budget, progressive disclosure -------------------------------------
//
// GPUI gives JS no text metrics, so the queue header budgets with the same box model it renders:
// fixed px/gap/size constants plus a conservative glyph-advance estimate for labels (at the live
// typeScale(), so a 16px terminal font is counted). Workspace pills come first: richer tool labels
// (full Pin label, then the sort label) only appear once every pill fits, and the header stays two
// rows until one row holds all pills. That keeps usable pill room monotonic as the rail widens (no
// cliff at a fixed breakpoint); pills that still don't fit fold into `+N`.

/** Average semibold UI glyph advance (em) for the queue header's label width estimate. */
export const SUBHEADER_GLYPH_EM = 0.6;
const PILL_GAP_PX = 4;
const HEADER_GAP_PX = 6;
const HEADER_PAD_PX = 8;
/** Tool disclosure levels: 0 = short labels, 1 = full Pin label, 2 = full sort label too. */
export const SUBHEADER_MAX_LEVEL = 2;

export function estimateTextPx(text, size) {
  return Math.ceil(String(text ?? "").length * Number(size || 0) * SUBHEADER_GLYPH_EM);
}

function toolFlags(level) {
  return { peekFull: level >= 1, sortFull: level >= 2 };
}

/**
 * Queue-header pill keys: "all", then configured workspaces (in config order) and any other owner,
 * kept only while they have open cards. The active filter stays visible even at 0 so it can be
 * cleared, and 0-count pills never crowd the queue header.
 */
export function missionPillKeys(items, workspaces, activeOwner = "all") {
  const counts = new Map();
  for (const i of Array.isArray(items) ? items : []) {
    const own = String(i?.owner || "");  // exact: a retired `Ops` is its own pill, never counted into `ops`
    if (own) counts.set(own, (counts.get(own) || 0) + 1);
  }
  const configured = (Array.isArray(workspaces) ? workspaces : []).map((w) => String(w?.id || "")).filter(Boolean);
  const active = String(activeOwner || "all");
  const owners = [...new Set([...configured, ...counts.keys()])]
    .filter((key) => key !== "all" && ((counts.get(key) || 0) > 0 || key === active));
  if (active !== "all" && !owners.includes(active)) owners.push(active);
  // The System pill is pinned right after All (count-gated like every pill, never folded into +N).
  const sys = systemOwnerId(workspaces);
  const system = sys && owners.includes(sys) ? sys : "";
  return { keys: ["all", ...(system ? [system] : []), ...owners.filter((k) => k !== system)], counts, system };
}

/** Workspace pill models in display order: { key, label, n, active }. */
export function workspacePillEntries(v) {
  const sourceItems = v.missionView === ACTIONS_FILTER_VIEW
    ? actionFocusItems(v.items, v.parkedActions, { owner: "all", sortDir: null })
    : v.items;
  const { keys, counts, system } = missionPillKeys(sourceItems, v.workspaces, v.activeOwner);
  return keys.map((key) => {
    const n = key === "all" ? (Array.isArray(sourceItems) ? sourceItems.length : 0) : (counts.get(key) || 0);
    const name = key === "all" ? "All" : workspaceLabel(key, v.workspaces);
    return { key, name, label: `${name} · ${n}`, n, active: v.activeOwner === key, isSystem: Boolean(system) && key === system };
  });
}

// The System pill's `>_` mark (icons/terminal.svg) and the 1px hairline + gap that follows it.
const PILL_MARK_PX = 12 + CHIP_GAP_PX;
const PILL_DIVIDER_PX = 1 + PILL_GAP_PX;

/** Chip box: CHIP_PAD_PX each side + its 1px hairline each side + the label (+ the `>_` mark). */
function pillWidthPx(label, ts, isSystem = false) {
  return CHIP_PAD_PX * 2 + 2 + estimateTextPx(label, ts.pill) + (isSystem ? PILL_MARK_PX : 0);
}

function entryWidthPx(e, ts, label = e.label) {
  return pillWidthPx(label, ts, e.isSystem);
}

function stripWidthPx(widths) {
  return widths.length ? widths.reduce((s, w) => s + w, 0) + PILL_GAP_PX * (widths.length - 1) : 0;
}

/** Pill strip width, counting the hairline after a System pill that has pills after it. */
function entriesWidthPx(entries, ts) {
  const sysDivider = entries.some((e, i) => e.isSystem && i < entries.length - 1) ? PILL_DIVIDER_PX : 0;
  return stripWidthPx(entries.map((e) => entryWidthPx(e, ts))) + sysDivider;
}

/** The `Actions · N` filter chip label (no count at 0). */
export function actionsChipLabel(v) {
  const n = countAllActions(v.items, v.parkedActions);
  return n > 0 ? `Actions · ${n > 99 ? "99+" : n}` : "Actions";
}

/**
 * Pills that fit `room` beside a `+N` overflow pill: All first, then the active filter and the pinned
 * System pill (shortened rather than hidden: System is never folded into `+N`; when even a short name
 * does not fit, it keeps its `>_` mark and count), then the rest in order, as a prefix, so more room
 * never shows fewer pills. Returns { shown: Set, labels: Map<key, shortened label> }.
 */
export function fitPills(entries, ts, room) {
  const all = entries.filter((e) => e.key === "all");
  const system = entries.filter((e) => e.key !== "all" && e.isSystem);
  const active = entries.filter((e) => e.key !== "all" && !e.isSystem && e.active);
  const rest = entries.filter((e) => e.key !== "all" && !e.isSystem && !e.active);
  const sysDivider = system.length ? PILL_DIVIDER_PX : 0;
  const budget = room - pillWidthPx(`+${entries.length}`, ts) - PILL_GAP_PX - sysDivider;
  const shown = new Set();
  const labels = new Map();
  let used = 0;
  for (const e of all) {
    shown.add(e.key);
    used += pillWidthPx(e.label, ts);
  }
  const shortLabel = (e, avail, minChars) => {
    const suffix = ` · ${e.n}`;
    const chars = Math.floor((avail - entryWidthPx(e, ts, suffix)) / (ts.pill * SUBHEADER_GLYPH_EM));
    return chars >= minChars ? `${shortPinLabel(e.name, chars)}${suffix}` : "";
  };
  // The active filter is placed first, leaving room for the System pill's mark + count.
  const sysMin = system.reduce((sum, e) => sum + PILL_GAP_PX + entryWidthPx(e, ts, String(e.n)), 0);
  for (const e of active) {
    const gap = shown.size ? PILL_GAP_PX : 0;
    let label = e.label;
    const avail = budget - sysMin - used - gap;
    if (entryWidthPx(e, ts, label) > avail) {
      label = shortLabel(e, avail, 4) || `${shortPinLabel(e.name, 4)} · ${e.n}`;
      labels.set(e.key, label);
    }
    shown.add(e.key);
    used += gap + entryWidthPx(e, ts, label);
  }
  for (const e of system) {
    const gap = PILL_GAP_PX;
    let label = e.label;
    const avail = budget - used - gap;
    if (entryWidthPx(e, ts, label) > avail) {
      label = shortLabel(e, avail, 4) || String(e.n);
      labels.set(e.key, label);
    }
    shown.add(e.key);
    used += gap + entryWidthPx(e, ts, label);
  }
  for (const e of rest) {
    const w = entryWidthPx(e, ts) + (shown.size ? PILL_GAP_PX : 0);
    if (shown.size && used + w > budget) break;
    shown.add(e.key);
    used += w;
  }
  return { shown, labels };
}

function peekWidthPx(specs, ts) {
  const each = specs.map((s) => 16 + 2 + (s.dotColor ? 10 : 0) + estimateTextPx(s.label, ts.pill));
  return each.reduce((a, b) => a + b, 0) + 4 * Math.max(0, each.length - 1);
}

function sortLabel(v, full) {
  if (!full) return v.sortDir === "oldest" ? "↑" : "↓";
  return v.sortDir === "oldest" ? "Oldest ↑" : "Newest ↓";
}

/** The queue header's width: the rail (split view) or the whole Mission block (single column). */
export function railHeaderWidth(v) {
  const w = Number(v?.missionWidth) > 0 ? Number(v.missionWidth) : 0;
  if (!w) return 0;
  return isCompactMissionWidth(w) ? w : missionRailWidth(v);
}

/**
 * Pure layout plan for the queue header at the rail width (render-safe, no writes):
 * { rows, level, chipPx, pillRoom, pillNeed, visible: Set, labels, hidden: [] }.
 * Row 1 = Actions chip + workspace pills; row 2 (only while the pills need the room) = Pin + sort.
 * An unmeasured width (0) renders the richest one-row header with every pill.
 */
export function planRailHeader(v, t, sc, ts = typeScale(), width = railHeaderWidth(v)) {
  const w = Number(width) > 0 ? Number(width) : 0;
  const entries = workspacePillEntries(v);
  const need = entriesWidthPx(entries, ts);
  const chipPx = pillWidthPx(actionsChipLabel(v), ts);
  const peekPx = [peekWidthPx(peekControlSpecs(v, t, sc, true), ts), peekWidthPx(peekControlSpecs(v, t, sc, false), ts)];
  const toolsPx = (level) => {
    const f = toolFlags(level);
    return peekPx[f.peekFull ? 1 : 0] + HEADER_GAP_PX + 24 + estimateTextPx(sortLabel(v, f.sortFull), ts.sub);
  };
  const all = new Set(entries.map((e) => e.key));
  const plan = (fields) => ({
    entries,
    pillNeed: need,
    chipPx,
    visible: all,
    labels: new Map(),
    hidden: [],
    ...fields,
    updateRows: releaseStripModel(v.releaseUpdate) ? 1 : 0,
    totalRows: fields.rows + (releaseStripModel(v.releaseUpdate) ? 1 : 0),
  });
  if (!w) return plan({ rows: 1, level: SUBHEADER_MAX_LEVEL, pillRoom: Infinity });

  // One row: chip · pills · Pin · sort.
  for (let level = SUBHEADER_MAX_LEVEL; level >= 0; level -= 1) {
    const room = w - HEADER_PAD_PX * 2 - HEADER_GAP_PX * 2 - chipPx - toolsPx(level);
    if (room >= need) return plan({ rows: 1, level, pillRoom: room });
  }
  // Two rows: chip · pills above Pin · sort, so the pills keep the whole rail width.
  const room = w - HEADER_PAD_PX * 2 - HEADER_GAP_PX - chipPx;
  let level = 0;
  for (let l = SUBHEADER_MAX_LEVEL; l >= 0; l -= 1) {
    if (toolsPx(l) <= w - HEADER_PAD_PX * 2) {
      level = l;
      break;
    }
  }
  if (room >= need) return plan({ rows: 2, level, pillRoom: room });
  const { shown, labels } = fitPills(entries, ts, room);
  return plan({
    rows: 2,
    level,
    pillRoom: room,
    visible: shown,
    labels,
    hidden: entries.filter((e) => !shown.has(e.key)).map((e) => e.key),
  });
}

function renderPill(v, t, entry, { onPick = null } = {}) {
  return chip(t, {
    id: `mission-pill-${entry.key}`,
    label: entry.label,
    active: entry.active,
    isSystem: Boolean(entry.isSystem),
    dim: !(entry.n || entry.key === "all"),
    onClick: (_e, cx) => {
      if (onPick) onPick();
      v.setOwnerFilter(entry.key, cx);
    },
  });
}

/**
 * `Actions · N`: the kind chip at the head of the queue's filters (the PWA has no Actions tab).
 * Cobalt outline at rest; active = cobalt fill with canvas ink.
 */
function renderActionsChip(v, t, sc) {
  const ts = typeScale();
  const on = v.missionView === ACTIONS_FILTER_VIEW;
  let txt = div().text_size(ts.pill).font_semibold().text_color(on ? (t.canvas || t.background) : sc.actionInk).child(actionsChipLabel(v));
  if (typeof txt.whitespace_nowrap === "function") txt = txt.whitespace_nowrap();
  let el = h_flex()
    .id("mission-actions-chip")
    .h(26)
    .px(CHIP_PAD_PX)
    .items_center()
    .rounded(999)
    .flex_none()
    .border_1()
    .border_color(on ? sc.action : tint(sc.action, "57"))
    .cursor_pointer()
    .on_click((_e, cx) => v.setMissionView(on ? "deck" : ACTIONS_FILTER_VIEW, cx));
  el = on ? el.bg(sc.action) : el.hover((s) => s.bg(tint(sc.action, "1c")));
  return el.child(txt);
}

function renderWorkspacePills(v, t, plan) {
  const ts = typeScale();
  const strip = h_flex()
    .id("mission-pills")
    .flex_1()
    .min_w(0)
    .gap(PILL_GAP_PX)
    .items_center()
    .overflow_x_scroll()
    .children(
      plan.entries
        .filter((e) => plan.visible.has(e.key))
        .flatMap((e, i, shown) => {
          const pillEl = renderPill(v, t, plan.labels.has(e.key) ? { ...e, label: plan.labels.get(e.key) } : e);
          // Pinned System · 1px hairline · businesses.
          return e.isSystem && (i < shown.length - 1 || plan.hidden.length)
            ? [pillEl, div().id("mission-pill-ws-divider").w(1).h(14).flex_none().bg(t.border)]
            : [pillEl];
        }),
    );
  if (!plan.hidden.length) return strip;
  const open = Boolean(v.pillTrayOpen);
  return strip.child(
    chip(t, {
      id: "mission-pill-more",
      label: `+${plan.hidden.length}`,
      active: open,
      onClick: (_e, cx) => {
        v.pillTrayOpen = !v.pillTrayOpen;
        cx.notify();
      },
    }),
  );
}

/** The `+N` tray: workspace pills that did not fit, wrapped under the queue header while open. */
export function renderPillTray(v, t, sc) {
  if (!v.pillTrayOpen) return null;
  const plan = planRailHeader(v, t, sc);
  if (!plan.hidden.length) return null;
  const hidden = new Set(plan.hidden);
  return h_flex()
    .id("mission-pill-tray")
    .w_full()
    .flex_wrap()
    .px(HEADER_PAD_PX)
    .py(8)
    .gap(PILL_GAP_PX)
    .items_center()
    .border_b(1)
    .border_color(t.border)
    .flex_none()
    .children(
      plan.entries.filter((e) => hidden.has(e.key)).map((e) => renderPill(v, t, e, { onPick: () => { v.pillTrayOpen = false; } })),
    );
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
    .gap(4)
    .items_center()
    .rounded(6)
    .flex_none()
    .bg(bg)
    .border_1()
    .border_color(border)
    .cursor_pointer()
    .when(Boolean(dotColor), (e) => e.child(div().size(6).rounded(999).bg(dotColor).flex_none()))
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

/** The peek control's pills as data, so the queue header budget and the render agree. */
function peekControlSpecs(v, t, sc, compact = false) {
  const pin = sanitizePinnedTerminal(v.pinnedTerminal);
  const cur = currentFocusedTerminal();
  const drifted = Boolean(pin) && Boolean(cur) && cur.terminal !== pin.terminal;
  const lbl = shortPinLabel(pin?.label, compact ? 9 : 14);

  if (drifted) {
    return [
      {
        id: "mission-peek-snap",
        label: `↩ ${lbl || pin.terminal}`,
        bg: tint(sc.action, "24"),
        border: sc.action,
        fg: sc.action,
        onClick: (_e, cx) => v.snapBackToPinned(cx),
      },
      {
        id: "mission-peek-set",
        label: compact ? "Pin" : "Set pin",
        bg: t.background,
        border: t.border,
        fg: t.muted,
        onClick: (_e, cx) => v.pinCurrentTerminal(cx),
      },
    ];
  }

  const specs = [{
    id: "mission-peek-mode",
    label: pin ? (compact ? "Pin" : `Pin · ${lbl}`) : "Pin",
    bg: t.background,
    border: t.border,
    fg: t.foreground,
    dotColor: sc.action,
    // Click returns focus to the pinned terminal; Shift-click (or right-click) pins the focused one.
    onClick: (e, cx) => {
      if (e?.modifiers?.shift || !pin) v.pinCurrentTerminal(cx);
      else v.snapBackToPinned(cx);
    },
    onRightClick: (_e, cx) => v.pinCurrentTerminal(cx),
  }];
  if (!pin && cur) {
    specs.push({
      id: "mission-peek-set",
      label: compact ? "Set" : "Set pin",
      bg: t.background,
      border: t.border,
      fg: t.muted,
      onClick: (_e, cx) => v.pinCurrentTerminal(cx),
    });
  }
  return specs;
}

/**
 * Compact Pin control for the Mission Control queue header (pure read, zero writes).
 * - Steady: `Pin · <label>` (click focuses the pinned terminal; Shift/right-click pins the focused one).
 * - Drifted to another terminal: highlighted `↩ <label>` 1-click snap-back + `Set pin`.
 */
export function renderPeekControl(v, t, sc, compact = false) {
  return h_flex()
    .id("mission-peek-control")
    .gap(4)
    .items_center()
    .flex_none()
    .children(peekControlSpecs(v, t, sc, compact).map((s) => peekPill(s.id, s.label, s)));
}


/**
 * The Deck queue's own header (scoped to the list it filters, like a mail client's list header):
 * `Actions · N` chip + workspace pills (+N), then Pin and Newest/Oldest, one row or two.
 */
export function renderRailHeader(v, t, sc) {
  const plan = planRailHeader(v, t, sc);
  const f = toolFlags(plan.level);
  const sortBtn = actionButton(t, {
    id: "mission-sort-btn",
    label: sortLabel(v, f.sortFull),
    variant: "quiet",
    compact: true,
    onClick: (_e, cx) => v.toggleSort(cx),
  });
  const filters = h_flex()
    .id("mission-rail-filters")
    .w_full()
    .min_w(0)
    .gap(HEADER_GAP_PX)
    .items_center()
    .child(renderActionsChip(v, t, sc))
    .child(renderWorkspacePills(v, t, plan));
  const tools = (row) => row.child(renderPeekControl(v, t, sc, !f.peekFull)).child(sortBtn);
  const shell = (el) => el
    .id("mission-rail-header")
    .w_full()
    .px(HEADER_PAD_PX)
    .flex_none()
    .border_b(1)
    .border_color(t.border);
  if (plan.rows === 2) {
    return shell(v_flex())
      .py(4)
      .gap(4)
      .child(filters.h(28))
      .child(tools(h_flex().id("mission-rail-tools").w_full().h(28).gap(HEADER_GAP_PX).items_center().justify_between()));
  }
  return shell(h_flex())
    .h(RAIL_HEADER_ROW_PX)
    .gap(HEADER_GAP_PX)
    .items_center()
    .child(filters.flex_1())
    .child(tools(h_flex().id("mission-rail-tools").flex_none().gap(HEADER_GAP_PX).items_center()));
}

/** Shared back header bar when Mission Control (Deck, Actions, Activity) collapses to single-column drill-in. */
export function renderCompactBackBar(v, t, { id = "mission-compact-back", label = "Back to Deck", code = "", sysBtn = null } = {}) {
  const ts = typeScale();
  let lbl = div().text_size(ts.sub).font_semibold().text_color(t.foreground).child(`← ${label}`);
  if (typeof lbl.whitespace_nowrap === "function") lbl = lbl.whitespace_nowrap();
  const hasRight = Boolean(sysBtn || code);
  return h_flex()
    .id(`${id}-bar`)
    .w_full()
    .h(34)
    .px(12)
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
    .when(hasRight, (el) =>
      el.child(
        h_flex()
          .gap(6)
          .items_center()
          .when(Boolean(sysBtn), (r) => r.child(sysBtn))
          .when(Boolean(code), (r) =>
            r.child(div().text_size(ts.pill).font_semibold().text_color(t.dim || t.muted).child(String(code))),
          ),
      ),
    );
}

/**
 * One tight master-list row with instant 50ms Action vs Decision vs Alert vs FYI contrast:
 * - Action:   3px cobalt rail + r6 outlined ACTION tag + neutral hint pill
 * - Decision: clean border, owner + age only (no DECISION pill; crimson rail only if urgent)
 * - Alert:    3px crimson/amber/green rail + URGENT/WATCH severity badge + neutral ALERT pill
 * - FYI:      clean border + quiet neutral FYI pill
 */
export function renderCompactRow(v, t, sc, item, idx, selected, opts = {}) {
  // One bad card must never blank the whole Deck: a throw while building this row
  // (bad data, or a gpui call the runtime rejects) renders a small placeholder instead.
  try {
    return renderCompactRowInner(v, t, sc, item, idx, selected, opts);
  } catch {
    return renderFailedRow(t, item, idx);
  }
}

// Exception text can carry card content or local paths, so it is never shown or logged:
// only a validated card code (or the row index) and a fixed message. The log-once set is capped.
const FAILED_ROW_LOG_MAX = 64;
const failedRowLogged = new Set();

function renderFailedRow(t, item, idx) {
  const rawCode = String((item && item.code) || "");
  const code = HANDOFF_CODE_RE.test(rawCode) ? rawCode : `row-${Number(idx) || 0}`;
  if (!failedRowLogged.has(code) && failedRowLogged.size < FAILED_ROW_LOG_MAX) {
    failedRowLogged.add(code);
    console.error(`steer: card ${code} failed to render`);
  }
  return h_flex()
    .id(`mission-row-failed-${code}`)
    .w_full()
    .px(10)
    .py(8)
    .rounded(10)
    .border_1()
    .border_color(t.border)
    .bg(t.background)
    .child(div().text_size(typeScale().sub).text_color(t.muted).truncate().child(`${code}: this card failed to render`));
}

function renderCompactRowInner(v, t, sc, item, idx, selected, { isParked = false } = {}) {
  const ts = typeScale();
  const m = compactRowModel(item, sc, v.workspaces, { isParked });
  const rowBg = selected ? t.raised : t.background;
  // Rail (Dither border-left): the shell paints the rail hue; the r9 body sits 3px in.
  return h_flex()
    .id(`mission-row-${m.code}`)
    .w_full()
    .min_h(ROW_MIN_PX)
    .items_stretch()
    .rounded(10)
    .overflow_hidden()
    .bg(m.railColor || rowBg)
    .when(Boolean(m.railColor), (el) => el.pl(3))
    .border_1()
    .border_color(selected ? sc.selection : t.border)
    .cursor_pointer()
    .hover((s) => s.border_color(selected ? sc.selection : (t.input || t.border)))
    .on_click((_e, cx) => v.selectIndex(idx, cx, { drill: true }))
    .child(
      v_flex()
        .id(`mission-row-body-${m.code}`)
        .flex_1()
        .min_w(0)
        .px(10)
        .py(8)
        .gap(4)
        .when(Boolean(m.railColor), (el) => el.rounded(9).bg(rowBg))
        .child(
          h_flex()
            .w_full()
            .min_w(0)
            .gap(6)
            .items_center()
            .child(
              h_flex()
                .flex_1()
                .min_w(0)
                .gap(6)
                .items_center()
                .overflow_hidden()
                .when(m.kind !== "DECISION", (el) => el.child(kindBadge(t, sc, { badgeLabel: m.kind, badgeColor: m.color, sev: m.sev, size: ts.pill })))
                .when(Boolean(m.secondaryBadge), (el) => el.child(pill(t, m.secondaryBadge, { fg: t.muted, bg: sc.accentTint, size: ts.pill })))
                .child(div().min_w(0).flex_shrink_1().text_size(ts.sub).font_semibold().text_color(t.foreground).truncate().child(m.owner))
                .when(Boolean(m.hint), (el) => el.child(pill(t, m.hint, { fg: t.muted, bg: t.raised, size: ts.pill, truncate: true }))),
            )
            .child(div().text_size(ts.pill).text_color(t.muted).flex_none().whitespace_nowrap().child(m.age)),
        )
        .child(div().text_size(ts.cardTitle).font_bold().text_color(t.foreground).truncate().child(m.subject))
        .when(Boolean(m.line3), (el) => el.child(div().text_size(ts.sub).text_color(sc.body).truncate().child(m.line3))),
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
        .p(12)
        .gap(8)
        .rounded(8)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(
          h_flex()
            .gap(8)
            .items_center()
            .child(div().w(52).h(12).rounded(4).bg(t.raised))
            .child(div().w(68).h(10).rounded(4).bg(t.raised)),
        )
        .child(div().w_full().h(13).rounded(4).bg(t.raised))
        .child(div().w(140).h(10).rounded(4).bg(t.raised)),
    );
  }
  return v_flex().id("steer-skeleton").w_full().gap(8).children(rows);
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
        .p(16)
        .gap(12)
        .items_center()
        .rounded(10)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(div().size(10).rounded(999).bg(t.done || sc.alertResolved))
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
                  variant: "quiet",
                  onClick: (_e, cx) => v.setOwnerFilter("all", cx),
                }),
              ),
            )
            .child(
              actionButton(t, {
                id: "actions-back-to-deck",
                label: "Show all cards",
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
            sysBtn: detailSysButton(v, t, item, v.workspaces),
          }),
        )
        .child(
          v_flex()
            .id("mission-detail")
            .flex_1()
            .min_w(0)
            .min_h(0)
            .w_full()
            .child(renderDetailView(v, t, item, { workspaces: v.workspaces, isParked, embedded: true, compact: true })),
        );
    }
    const listCol = v_flex()
      .id("mission-rail-list")
      .w_full()
      .flex_1()
      .min_h(0)
      .p(8)
      .gap(8)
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
          .gap(4)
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
    return wrap.child(railColumn(v, t, sc, listCol, v_flex().w_full().flex_1()));
  }

  const railW = missionRailWidth(v);
  const rail = v_flex()
    .id("mission-rail-list")
    .w_full()
    .flex_1()
    .min_h(0)
    .p(8)
    .gap(8)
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
        .gap(4)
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
  if (!item) canvas.p(16).overflow_y_scrollbar();
  if (item) {
    const isParked = Boolean(item.parked || parkedCodes.has(item.code));
    const containerW = Number(v.missionWidth) > 0 ? v.missionWidth - railW - SPLITTER_PX : 0;
    const offList = Boolean(v.detailCode && !list.some((row) => row?.code === item.code));
    canvas.child(renderDetailView(v, t, item, { workspaces: v.workspaces, isParked, embedded: true, closeable: offList, containerW }));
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
  return split
    .child(railColumn(v, t, sc, rail, v_flex().w(railW).h_full().flex_none()))
    .child(renderSplitHandle(v, t))
    .child(canvas);
}

export function renderReleaseStrip(v, t, sc) {
  const update = releaseStripModel(v.releaseUpdate);
  if (!update) return null;
  return h_flex().id("mission-release-strip").h(36).w_full().flex_none()
    .px(8).gap(6).items_center().border_b(1).border_color(t.border)
    .child(div().w(6).h(6).rounded(3).flex_none().bg(sc.rec))
    .child(div().flex_1().min_w(0).truncate().text_size(typeScale().sub).text_color(t.foreground).child(update.label))
    .child(actionButton(t, { id: "mission-release-open", label: "Update", variant: "quiet", compact: true,
      onClick: (_e, cx) => v.applyNav({ action: "open_card", code: update.code }, cx) }).h(30))
    .child(actionButton(t, { id: "mission-release-dismiss", label: "×", variant: "quiet", compact: true, disabled: Boolean(v.releaseDismissBusy),
      onClick: (_e, cx) => v.dismissRelease(cx) }).h(30).w(30));
}

/** The queue column: its own header (chip, pills, Pin, sort), the +N tray, then the scrolling list. */
function railColumn(v, t, sc, list, col) {
  const tray = renderPillTray(v, t, sc);
  const update = renderReleaseStrip(v, t, sc);
  return col
    .id("mission-rail")
    .when(Boolean(update), (el) => el.child(update))
    .min_h(0)
    .child(renderRailHeader(v, t, sc))
    .when(Boolean(tray), (el) => el.child(tray))
    .child(list);
}

/** The whole Mission Control view (below the undo/error bars main.js adds). */
export function renderMissionBody(v, t, sc) {
  if (v.missionView === "agents") return renderActivityView(v, t, { layout: "split", door: "agents" });
  if (v.missionView === "machine") {
    return v_flex()
      .id("mission-system")
      .flex_1()
      .min_h(0)
      .w_full()
      .p(12)
      .overflow_y_scrollbar()
      .on_size_change((size, cx) => {
        // Layout px (window px ÷ zoom) pick Machine's columns; handlers only, never render().
        const w = logicalPx(size?.width);
        if (w !== v.system.width) {
          v.system.width = w;
          cx.notify();
        }
      })
      .child(renderSystemSegment(v, t, { surface: "mission" }));
  }
  if (v.missionView === MISSION_YOU_VIEW && v.activity.segment === "settings") {
    // You › Settings: the You row on top (Later · History · Settings), then the full-width settings.
    return v_flex()
      .id("mission-settings")
      .flex_1()
      .min_h(0)
      .w_full()
      .p(16)
      .gap(12)
      .overflow_y_scrollbar()
      .child(renderYouSectionBar(v, t))
      .child(div().max_w(560).w_full().child(renderSetupView(v, t)))
      .child(
        div()
          .text_size(typeScale().sub)
          .text_color(t.muted)
          .child(`Polls every ${Math.round((v.pollMs || 8000) / 1000)}s while this view is on screen; Fleet refreshes every 45s while open.`),
      );
  }
  if (v.missionView === MISSION_YOU_VIEW) return renderActivityView(v, t, { layout: "split", door: "you" });
  return renderDeckView(v, t, sc);
}

