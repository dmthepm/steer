// The ONLY writer of Herdr's cross-mod shared bus for Steer: shared("steer.badge").
// Publishes counts, enum levels and the on-screen view only (via steer_core.buildSteerBadge) —
// never tokens, server URLs, subjects, or card bodies — and skips identical republishes.

import { setShared } from "herdr";
import { buildSteerBadge, sanitizeSteerBadge, scopeAlerts } from "./steer_core.js";

export const BADGE_KEY = "steer.badge";

/** The view this Steer surface shows, published only while it is on screen (the top bar fills it). */
function publishedView(v) {
  if (v.role !== "drawer" && v.role !== "mission") return { view: "", viewRole: "" };
  if (typeof v.currentJob !== "function") return { view: "", viewRole: "" };
  let onScreen = true;
  try {
    if (v.poller && typeof v.poller.onScreen === "function") onScreen = v.poller.onScreen();
  } catch {
    onScreen = false;
  }
  return onScreen ? { view: v.currentJob(), viewRole: v.role } : { view: "", viewRole: "" };
}

export function publishBadge(v) {
  const data = v.system?.data;
  const scopes = data && typeof data === "object" ? scopeAlerts(data) : null;
  const sysLevel = v.sysLevel || "ok";
  // Validate again at the publication boundary: nothing but allowlisted shapes crosses into shared().
  const badge = sanitizeSteerBadge(buildSteerBadge({
    items: v.items,
    parkedActions: v.parkedActions,
    sysLevel,
    offline: Boolean(v.error),
    pulse: v.dailyPulse,
    working: Array.isArray(v.waiting) ? v.waiting.length : 0,
    // You's count: saved actions + snoozed cards (Later).
    later: (Array.isArray(v.parkedActions) ? v.parkedActions.length : 0) + (Array.isArray(v.snoozed) ? v.snoozed.length : 0),
    levelLive: scopes ? scopes.levelLive : sysLevel,
    levelPlaybooks: scopes ? scopes.levelPlaybooks : "ok",
    ...publishedView(v),
  }));
  const sig = JSON.stringify(badge);
  if (sig === v.lastBadgeSig) return badge;
  v.lastBadgeSig = sig;
  try {
    setShared(BADGE_KEY, badge);
  } catch {
    // Older Herdr builds without shared(): the badge bus is optional.
  }
  return badge;
}
