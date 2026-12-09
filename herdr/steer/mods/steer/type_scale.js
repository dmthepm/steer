// Centralized semantic typography scale shared by both Steer mods. mods/steer/type_scale.js and
// mods/steer-tabs/type_scale.js stay byte-identical (each mod installs self-contained).

import { layoutOptions, settings } from "herdr";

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

  // Hierarchy steps (match mode at 14px): title 18 / subject (feed card subject) 16.5 /
  // heading 15.5 / body 14 / cardTitle 13.5 / code 13 / sub (meta) 12 / pill 11.5 floor.
  if (mode === "compact") {
    return Object.freeze({
      mode,
      termBase,
      title: roundHalf((termBase + 4) * COMPACT_SCALE),
      subject: roundHalf((termBase + 2.5) * COMPACT_SCALE),
      heading: roundHalf((termBase + 1.5) * COMPACT_SCALE),
      body: roundHalf(termBase * COMPACT_SCALE),
      cardTitle: roundHalf((termBase - 0.5) * COMPACT_SCALE),
      code: roundHalf((termBase - 1) * COMPACT_SCALE),
      sub: roundHalf((termBase - 2) * COMPACT_SCALE),
      pill: Math.max(COMPACT_PILL_FLOOR, roundHalf((termBase - 2.5) * COMPACT_SCALE)),
    });
  }

  return Object.freeze({
    mode,
    termBase,
    title: roundHalf(termBase + 4),
    subject: roundHalf(termBase + 2.5),
    heading: roundHalf(termBase + 1.5),
    body: termBase,
    cardTitle: roundHalf(termBase - 0.5),
    code: roundHalf(termBase - 1),
    sub: roundHalf(termBase - 2),
    pill: Math.max(MATCH_PILL_FLOOR, roundHalf(termBase - 2.5)),
  });
}
