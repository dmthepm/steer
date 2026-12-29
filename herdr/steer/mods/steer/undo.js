// Universal 12-second Undo: one entry shape for every undoable action and one inverse dispatcher.
//
//   decision  Decisions / Replies / Done / Ack  -> POST /api/undo
//   snooze    Snooze                            -> POST /api/unsnooze
//   dump      Thought Dump & Follow-ups         -> POST /api/dump/undo
//   park      Park / Unpark                     -> POST /api/item/<code>/park (inverse)
//   waiting   Waiting Dismiss                   -> local restore (the dismiss is only sent after the window)
//   nudge     Waiting Nudge (D213)              -> local restore (the nudge is only sent after the window)
//   preset    Steer preset switch / slot        -> PUT /api/routine-presets/<id> with the previous values
//   delivery  Stuck delivery Dismiss / all      -> POST /api/deliveries/<id>/undismiss (or undismiss-all)

import { DELIVERY_ID_RE, newIdempotencyKey, presetPatchBody, PRESET_ID_RE, UNDO_WINDOW_SECONDS } from "./api.js";
import { REVIEW_INTENTS, TARGET_PROVIDERS, intentMeta } from "./steer_core.js";

export { UNDO_WINDOW_SECONDS };
export const UNDO_WINDOW_MS = UNDO_WINDOW_SECONDS * 1000;
export const UNDO_KINDS = ["decision", "snooze", "dump", "park", "waiting", "nudge", "preset", "delivery"];

const DECISION_VERBS = {
  done: "Marked done",
  ack: "Got it",
  steer: "Reply sent",
  yes: "Approved",
  no: "Declined",
  option: "Chose",
};

export function decisionUndoLabel(decision, code, note = "") {
  if (decision === "option") {
    const key = String(note || "").split(":")[0].trim();
    return key ? `Chose ${key} (${code})` : `Chose (${code})`;
  }
  return `${DECISION_VERBS[decision] || "Recorded"} (${code})`;
}

/**
 * Build a validated undo entry. Returns null when the server gave nothing to undo with.
 */
export function makeUndoEntry(kind, fields = {}) {
  if (!UNDO_KINDS.includes(kind)) return null;
  if (kind === "preset") {
    const presetId = typeof fields.presetId === "string" ? fields.presetId : "";
    const patch = presetPatchBody(fields.patch);
    const label = String(fields.label || "").trim() || "Playbook updated";
    return PRESET_ID_RE.test(presetId) && patch ? { kind, code: presetId, presetId, patch, label } : null;
  }
  if (kind === "delivery") {
    const ids = (Array.isArray(fields.ids) ? fields.ids : []).map((x) => String(x || "")).filter((x) => DELIVERY_ID_RE.test(x));
    const undoToken = String(fields.undoToken || "");
    const label = String(fields.label || "").trim() || "Message dismissed";
    return ids.length && undoToken ? { kind, ids, undoToken, label, code: `delivery-${ids[0]}` } : null;
  }
  const code = String(fields.code || "").trim().toUpperCase();
  const label = String(fields.label || "").trim() || `Updated ${code}`;
  if (kind === "decision") {
    const decisionId = String(fields.decisionId || "").trim();
    if (!code || !decisionId) return null;
    const entry = { kind, code, decisionId, label };
    // The bar leads with the tap's intent shape (none for a plain option pick).
    const glyph = intentMeta(fields.intent).icon;
    if (fields.intent && fields.intent !== "decision" && glyph) entry.glyph = glyph;
    // A review tap also offers Refine…: undo, then reopen the card's composer on the same intent.
    const rv = fields.review;
    if (rv && REVIEW_INTENTS.includes(rv.intent) && TARGET_PROVIDERS.includes(rv.provider)) {
      entry.review = { intent: rv.intent, provider: rv.provider, owner: String(fields.owner || "") };
    }
    if (typeof fields.note === "string" && fields.note) entry.note = fields.note;
    return entry;
  }
  if (kind === "snooze") {
    return code
      ? { kind, code, label, snoozedUntil: fields.snoozedUntil || null, snoozeToken: fields.snoozeToken || null }
      : null;
  }
  if (kind === "dump") {
    const codes = (Array.isArray(fields.codes) ? fields.codes : []).map((c) => String(c || "").trim()).filter(Boolean);
    const undoToken = String(fields.undoToken || "");
    return codes.length && undoToken ? { kind, codes, undoToken, label, code: codes[0], draft: fields.draft || null } : null;
  }
  if (kind === "park") {
    return code ? { kind, code, label, parked: Boolean(fields.parked) } : null;
  }
  return code ? { kind, code, label } : null;
}

/**
 * Run the inverse of an undo entry. Resolves { ok, local } where local means no request was needed.
 */
export async function runUndo(api, entry) {
  if (!entry || !api) return { ok: false, local: false };
  switch (entry.kind) {
    case "decision":
      await api.undo({ code: entry.code, decisionId: entry.decisionId });
      return { ok: true, local: false };
    case "snooze":
      await api.unsnooze({
        code: entry.code,
        expectedSnoozedUntil: entry.snoozedUntil,
        expectedSnoozeToken: entry.snoozeToken,
      });
      return { ok: true, local: false };
    case "dump":
      await api.undoDump({ codes: entry.codes, undoToken: entry.undoToken });
      return { ok: true, local: false };
    case "park":
      await api.parkAction({ code: entry.code, parked: !entry.parked });
      return { ok: true, local: false };
    case "preset": {
      const data = await api.putRoutinePreset(entry.presetId, entry.patch, newIdempotencyKey());
      return { ok: true, local: false, data };
    }
    case "delivery":
      await api.undismissDeliveries({ ids: entry.ids, undoToken: entry.undoToken });
      return { ok: true, local: false };
    case "waiting":
    case "nudge":
      return { ok: true, local: true };
    default:
      return { ok: false, local: false };
  }
}
