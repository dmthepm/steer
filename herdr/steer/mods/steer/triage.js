// Keyboard-first triage for the focused Steer view. steer_core.triageCommandForKey maps keys
// to commands (ignored while a text field is open); this module routes each command to the
// view's existing handlers so shortcuts and buttons always do exactly the same thing.

import { isAlertItem, sortOptions } from "./cards.js";
import { triageCommandForKey } from "./steer_core.js";

const SHELF_ORDER = ["parked", "waiting", "snoozed"];

/** The card the next shortcut acts on: the open Detail card, else the selected feed card. */
export function triageTarget(v) {
  if (v.detailCode) return v.detailItem || v.findLocalItem(v.detailCode);
  const list = v.visibleItems();
  if (!list.length) return null;
  const idx = Math.max(0, Math.min(list.length - 1, v.selectedIdx || 0));
  return list[idx];
}

function moveSelection(v, delta, cx) {
  const list = v.visibleItems();
  if (!list.length) return;
  const cur = Number.isInteger(v.selectedIdx) ? v.selectedIdx : 0;
  v.selectedIdx = Math.max(0, Math.min(list.length - 1, cur + delta));
  if (v.scrollHandle && typeof v.scrollHandle.scroll_to_item === "function") {
    v.scrollHandle.scroll_to_item(v.selectedIdx);
  }
  if (v.detailCode) v.openDetail(list[v.selectedIdx].code, cx);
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

/**
 * Handle one key_down event. Returns true when the key was consumed.
 */
export function handleTriageKey(v, e, cx) {
  const key = e?.key ?? e?.keystroke?.key;
  const modifiers = e?.modifiers ?? e?.keystroke?.modifiers ?? null;
  const cmd = triageCommandForKey(key, { inTextInput: v.isTextEntryOpen(), modifiers });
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

  const item = triageTarget(v);
  if (!item || v.busyCode === item.code) return false;
  const kind = item.kind;
  const alert = isAlertItem(item);
  const decision = !alert && kind !== "action" && kind !== "notice";
  const hasOptions = Array.isArray(item.options) && item.options.length > 0;

  switch (cmd.cmd) {
    case "open":
      if (v.detailCode) return false;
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
      const parked = Boolean(item.parked || v.parkedActions.some((p) => p.code === item.code));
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
