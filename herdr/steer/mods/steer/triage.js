// Keyboard-first triage for the focused Steer view. steer_core.triageCommandForKey maps keys
// to commands (ignored while a text field is open); this module routes each command to the
// view's existing handlers so shortcuts and buttons always do exactly the same thing.
//
// Two entry points share one router: on_key_down (handleTriageKey) and the optional keys.json
// `mod:steer` section, whose `steer.<name>` actions arrive through nextCommand()
// (handleTriageNamed). A key that reaches both within one moment runs once.

import { enterCodingMode, syncAgentPeek, toggleTerminalPeek } from "./mission.js";
import { isAlertItem, sortOptions, triageCommandForKey } from "./steer_core.js";

const SHELF_ORDER = ["parked", "waiting", "snoozed"];
const DEDUPE_MS = 150;

/** keys.json `mod:steer` action names -> triage commands. */
const NAMED = Object.freeze(Object.assign(Object.create(null), {
  next: { cmd: "next" },
  prev: { cmd: "prev" },
  option_a: { cmd: "option", key: "A" },
  option_b: { cmd: "option", key: "B" },
  option_c: { cmd: "option", key: "C" },
  option_1: { cmd: "option", index: 0 },
  option_2: { cmd: "option", index: 1 },
  option_3: { cmd: "option", index: 2 },
  option_4: { cmd: "option", index: 3 },
  option_5: { cmd: "option", index: 4 },
  option_6: { cmd: "option", index: 5 },
  option_7: { cmd: "option", index: 6 },
  option_8: { cmd: "option", index: 7 },
  option_9: { cmd: "option", index: 8 },
  yes: { cmd: "yes" },
  no: { cmd: "no" },
  done: { cmd: "done" },
  ack: { cmd: "ack" },
  reply: { cmd: "reply" },
  snooze: { cmd: "snooze" },
  park: { cmd: "park" },
  fix: { cmd: "fix" },
  undo: { cmd: "undo" },
  peek: { cmd: "peek" },
  coding: { cmd: "coding" },
  shelf: { cmd: "shelf" },
  back: { cmd: "back" },
  open: { cmd: "open" },
  lightbox: { cmd: "lightbox" },
  handoff: { cmd: "handoff" },
}));

/** Space opens the Lightbox (no modifiers, no text field open). Kept here, not in steer_core. */
export function isLightboxKey(rawKey, { inTextInput = false, modifiers = null } = {}) {
  const key = String(rawKey ?? "").toLowerCase();
  if (inTextInput || (key !== "space" && key !== " ")) return false;
  return !(modifiers && (modifiers.control || modifiers.platform || modifiers.alt || modifiers.ctrl || modifiers.meta || modifiers.shift));
}

/** `x` hands off the active card to the pinned terminal (no modifiers, no text field open). */
export function isHandoffKey(rawKey, { inTextInput = false, modifiers = null } = {}) {
  const key = String(rawKey ?? "").toLowerCase();
  if (inTextInput || key !== "x") return false;
  return !(modifiers && (modifiers.control || modifiers.platform || modifiers.alt || modifiers.ctrl || modifiers.meta || modifiers.shift));
}

export function namedTriageCommand(name) {
  const key = String(name || "");
  return Object.prototype.hasOwnProperty.call(NAMED, key) ? NAMED[key] : null;
}

function cmdSig(cmd) {
  return `${cmd.cmd}:${cmd.key || ""}:${cmd.index ?? ""}`;
}

/**
 * The card the next shortcut acts on: the open Detail card, else the selected feed card. While Detail is still
 * loading a History row's card, that is the cached card of the same workspace or nothing (v.detailTarget).
 */
export function triageTarget(v) {
  if (v.detailCode) return v.detailTarget();
  const list = v.visibleItems();
  if (!list.length) return null;
  const idx = Math.max(0, Math.min(list.length - 1, v.selectedIdx || 0));
  return list[idx];
}

function moveSelection(v, delta, cx) {
  const list = v.visibleItems();
  if (!list.length) return;
  const cur = Number.isInteger(v.selectedIdx) ? v.selectedIdx : 0;
  v.selectIndex(Math.max(0, Math.min(list.length - 1, cur + delta)), cx);
}

function cycleShelf(v) {
  const openIdx = SHELF_ORDER.findIndex((k) => v.shelves[k]);
  const next = SHELF_ORDER[(openIdx + 1) % SHELF_ORDER.length];
  for (const k of SHELF_ORDER) v.shelves[k] = k === next;
}

function pickOption(v, item, cmd, cx) {
  const opts = sortOptions(item.options);
  const opt = cmd.key
    ? opts.find((o) => String(o?.key || "").toUpperCase() === cmd.key)
    : opts[cmd.index];
  if (!opt) return false;
  v.handleDecide(item, "option", `${opt.key}: ${String(opt.label || "").trim()}`, cx);
  return true;
}

/** Route one triage command. Returns true when it was consumed. */
export function runTriageCommand(v, cmd, cx) {
  if (!cmd) return false;
  if (cmd.cmd === "back") return v.handleEscape(cx);
  if (cmd.cmd === "undo") {
    if (!v.undoEntry) return false;
    v.handleUndo(cx);
    return true;
  }
  if (cmd.cmd === "next" || cmd.cmd === "prev") {
    moveSelection(v, cmd.cmd === "next" ? 1 : -1, cx);
    cx.notify();
    return true;
  }
  if (cmd.cmd === "shelf") {
    cycleShelf(v);
    cx.notify();
    return true;
  }
  if (cmd.cmd === "peek") {
    if (v.role !== "mission") return false;
    const item = triageTarget(v);
    if (item) syncAgentPeek(v, item);
    return toggleTerminalPeek();
  }

  const item = triageTarget(v);
  if (!item || v.busyCode === item.code) return false;
  if (cmd.cmd === "coding") return enterCodingMode(v, item);
  if (cmd.cmd === "lightbox") return v.openLightboxFor(item, cx);
  if (cmd.cmd === "handoff") return v.handleCardHandoff(item, cx);
  const kind = item.kind;
  const alert = isAlertItem(item);
  const decision = !alert && kind !== "action" && kind !== "notice";
  const hasOptions = Array.isArray(item.options) && item.options.length > 0;

  switch (cmd.cmd) {
    case "open":
      if (v.detailCode && !(v.role === "mission" && !v.compactDrillOpen)) return false;
      v.openDetail(item.code, cx);
      return true;
    case "option":
      return decision && hasOptions ? pickOption(v, item, cmd, cx) : false;
    case "yes":
    case "no":
      if (!decision || hasOptions) return false;
      v.handleDecide(item, cmd.cmd, "", cx);
      return true;
    case "done":
      if (kind !== "action") return false;
      v.handleDecide(item, "done", "", cx);
      return true;
    case "ack":
      if (!(alert || kind === "notice")) return false;
      v.handleDecide(item, "ack", "", cx);
      return true;
    case "reply":
      v.openReply(item.code, cx);
      return true;
    case "snooze":
      v.toggleSnooze(item.code, cx);
      return true;
    case "park": {
      if (kind !== "action") return false;
      const parked = Boolean(item.parked || v.parkedActions.some((p) => p.code === item.code && p.owner === item.owner));
      v.handleParkAction(item, !parked, cx);
      return true;
    }
    case "fix":
      if (!v.detailCode) v.openDetail(item.code, cx);
      v.toggleFixResend(item.code, cx);
      return true;
    default:
      return false;
  }
}

/** The same command from the *other* source within DEDUPE_MS is the same key press. */
function recentlyRan(v, cmd, now, src) {
  const last = v.lastTriage;
  return Boolean(last && last.src !== src && last.sig === cmdSig(cmd) && now - last.at < DEDUPE_MS);
}

function remember(v, cmd, now, src) {
  v.lastTriage = { sig: cmdSig(cmd), at: now, src };
}

/**
 * Handle one key_down event. Returns true when the key was consumed.
 */
export function handleTriageKey(v, e, cx) {
  const key = e?.key ?? e?.keystroke?.key;
  const modifiers = e?.modifiers ?? e?.keystroke?.modifiers ?? null;
  const inTextInput = v.isTextEntryOpen();
  const cmd = isLightboxKey(key, { inTextInput, modifiers })
    ? { cmd: "lightbox" }
    : isHandoffKey(key, { inTextInput, modifiers })
      ? { cmd: "handoff" }
      : triageCommandForKey(key, { inTextInput, modifiers });
  if (!cmd) return false;
  const now = Date.now();
  if (recentlyRan(v, cmd, now, "key")) return true;
  remember(v, cmd, now, "key");
  return runTriageCommand(v, cmd, cx);
}

/** keys.json `mod:steer` actions (`steer.next`, `steer.peek`, ...) delivered via nextCommand(). */
export function handleTriageNamed(v, name, cx) {
  const cmd = namedTriageCommand(name);
  if (!cmd) return false;
  if (v.isTextEntryOpen() && cmd.cmd !== "back") return false;
  const now = Date.now();
  if (recentlyRan(v, cmd, now, "named")) return true;
  remember(v, cmd, now, "named");
  return runTriageCommand(v, cmd, cx);
}
