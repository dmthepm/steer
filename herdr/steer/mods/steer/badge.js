// The ONLY writer of Herdr's cross-mod shared bus for Steer: shared("steer.badge").
// Publishes counts and card codes only (via steer_core.buildSteerBadge) — never tokens,
// server URLs, subjects, or card bodies — and skips identical republishes.

import { setShared } from "herdr";
import { buildSteerBadge, sanitizeSteerBadge } from "./steer_core.js";

export const BADGE_KEY = "steer.badge";

export function publishBadge(v) {
  // Validate again at the publication boundary: nothing but allowlisted shapes crosses into shared().
  const badge = sanitizeSteerBadge(buildSteerBadge({
    items: v.items,
    parkedActions: v.parkedActions,
    sysLevel: v.sysLevel || "ok",
    offline: Boolean(v.error),
    pulse: v.dailyPulse,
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
