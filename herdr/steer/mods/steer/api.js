// Thin fetch() client for the Steer HTTP API.
// Uses exact verified Steer endpoints with Bearer auth and JSON CSRF header.

import { attachmentPayload, MAX_UPLOAD_BODY_BYTES } from "./attachments.js";
import { scrubSecret, validateServerUrl } from "./auth.js";
import { cleanContextRef, PRIORITY_MAX_CHARS } from "./steer_core.js";

export class SteerApiError extends Error {
  constructor(message, { status = 0, isAuth = false, data = null } = {}) {
    super(message);
    this.name = "SteerApiError";
    this.status = status;
    this.isAuth = isAuth;
    // Parsed JSON error body (e.g. 429 cooldown_until). Never contains the bearer token.
    this.data = data;
  }
}

/** Seconds the desk holds an undoable write; undo.js shows the Undo bar for exactly as long. */
export const UNDO_WINDOW_SECONDS = 12;

const DECK_REV_RE = /^[0-9a-f]{16}$/;
const OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
// Same references the server accepts (system_status.valid_routine_ref, steer_presets.PRESET_SPECS ids).
export const ROUTINE_OWNER_RE = OWNER_RE;
export const ROUTINE_ID_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
export const PRESET_ID_RE = /^[a-z0-9][a-z0-9-]{0,47}$/;
export const IDEMPOTENCY_KEY_RE = /^[A-Za-z0-9_-]{8,64}$/;
/** A held / failed delivery row id: digits only, never 0 (same grammar as the server). */
export const DELIVERY_ID_RE = /^[1-9][0-9]{0,15}$/;
const DECIDE_TOKEN_RE = /^[a-z][a-z_]{0,23}$/;
export const DELIVERY_ACTIONS = Object.freeze(["retry", "dismiss", "retry-all", "dismiss-all"]);
const PRESET_PATCH_KEYS = Object.freeze(["enabled", "slot"]);

function cleanCode(code) {
  return String(code || "").trim().toUpperCase();
}

function clampInt(raw, lo, hi, dflt) {
  const n = Number(raw);
  if (!Number.isFinite(n)) return dflt;
  return Math.max(lo, Math.min(hi, Math.round(n)));
}

function buildHeaders(token, isPost, extra = null) {
  const headers = { Accept: "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  // application/json doubles as Steer's CSRF guard (cross-origin forms cannot send it without preflight).
  if (isPost) headers["Content-Type"] = "application/json";
  if (extra) {
    for (const [k, val] of Object.entries(extra)) {
      if (val) headers[k] = String(val);
    }
  }
  return headers;
}

async function requestJson({ baseUrl, token = null, method = "GET", path, body = null, headers = null }) {
  const v = validateServerUrl(baseUrl);
  if (!v.ok) throw new SteerApiError(v.error);

  const isPost = method !== "GET" && method !== "HEAD";
  const opts = {
    method,
    headers: buildHeaders(token, isPost, headers),
  };
  if (isPost && body !== null) {
    opts.body = JSON.stringify(body);
    // Same client-side guard as static/js/api.js: the server refuses bodies over 30 MiB (413).
    if (opts.body.length > MAX_UPLOAD_BODY_BYTES) throw new SteerApiError("Upload too large (max 30 MiB total)", { status: 413 });
  }

  let res;
  try {
    res = await fetch(`${v.url}${path}`, opts);
  } catch (err) {
    throw new SteerApiError(scrubSecret(err?.message ?? err, token) || "Could not reach Steer server.");
  }

  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }

  if (!res.ok) {
    const isAuth = res.status === 401 || res.status === 403;
    const rawMsg = (res.status === 413 && "Upload too large (max 30 MiB total)")
      || (data && typeof data.error === "string" && data.error)
      || (isAuth ? "Authentication required (invalid or missing bearer token)." : `Steer request failed (${res.status}).`);
    const safeData = data && typeof data === "object" ? data : null;
    throw new SteerApiError(scrubSecret(rawMsg, token), { status: res.status, isAuth, data: safeData });
  }
  return data;
}

/** One exact (owner, id) routine reference: non-empty, one path segment each, never "." / ".." traversal. */
export function isRoutineRef(owner, id) {
  if (typeof owner !== "string" || typeof id !== "string") return false;
  if (!ROUTINE_OWNER_RE.test(owner) || !ROUTINE_ID_RE.test(id)) return false;
  return !id.includes("..");
}

/** A fresh Idempotency-Key (^[A-Za-z0-9_-]{8,64}$). QuickJS has no crypto.randomUUID, so time + random base36. */
export function newIdempotencyKey(rand = Math.random, nowMs = Date.now()) {
  let tail = "";
  while (tail.length < 16) tail += Math.floor(Math.abs(Number(rand()) || 0) * 36 ** 6).toString(36).padStart(6, "0");
  return `h${Math.max(0, Math.floor(Number(nowMs) || 0)).toString(36)}-${tail.slice(0, 16)}`;
}

/** The strict preset patch the server accepts: a non-empty {enabled?: bool, slot?: string}; null otherwise. */
export function presetPatchBody(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return null;
  const keys = Object.keys(body);
  if (!keys.length || keys.some((k) => !PRESET_PATCH_KEYS.includes(k))) return null;
  const out = {};
  if (Object.prototype.hasOwnProperty.call(body, "enabled")) {
    if (typeof body.enabled !== "boolean") return null;
    out.enabled = body.enabled;
  }
  if (Object.prototype.hasOwnProperty.call(body, "slot")) {
    if (typeof body.slot !== "string" || !/^[a-z0-9_]{1,32}$/.test(body.slot)) return null;
    out.slot = body.slot;
  }
  return out;
}

/** Routine Inspector: GET /api/routine/<owner>/<id> (one routine + its SKILL.md). */
export function getRoutineDetail(baseUrl, token, owner, id) {
  if (!isRoutineRef(owner, id)) return Promise.reject(new SteerApiError("Invalid routine."));
  return requestJson({
    baseUrl: String(baseUrl || "").replace(/\/+$/, ""),
    token,
    method: "GET",
    path: `/api/routine/${encodeURIComponent(owner)}/${encodeURIComponent(id)}`,
  });
}

/** Steer preset switch / slot: PUT /api/routine-presets/<id> with {enabled?, slot?} and an Idempotency-Key. */
export function putRoutinePreset(baseUrl, token, presetId, body, idempotencyKey) {
  const id = typeof presetId === "string" ? presetId : "";
  if (!PRESET_ID_RE.test(id)) return Promise.reject(new SteerApiError("Invalid playbook."));
  const patch = presetPatchBody(body);
  if (!patch) return Promise.reject(new SteerApiError("Invalid playbook change."));
  const key = String(idempotencyKey || "");
  if (!IDEMPOTENCY_KEY_RE.test(key)) return Promise.reject(new SteerApiError("Invalid idempotency key."));
  return requestJson({
    baseUrl: String(baseUrl || "").replace(/\/+$/, ""),
    token,
    method: "PUT",
    path: `/api/routine-presets/${encodeURIComponent(id)}`,
    body: patch,
    headers: { "Idempotency-Key": key, "X-Requested-With": "XMLHttpRequest" },
  });
}

/** The one-line team priority change the server accepts: {text: one line <= 80 chars ("" clears)} or {renew: true}. */
export function teamPriorityBody(change) {
  if (!change || typeof change !== "object" || Array.isArray(change)) return null;
  const keys = Object.keys(change);
  if (keys.length !== 1) return null;
  if (keys[0] === "renew") return change.renew === true ? { renew: true } : null;
  if (keys[0] !== "text" || typeof change.text !== "string" || /[\r\n]/.test(change.text)) return null;
  const text = change.text.replace(/\s+/g, " ").trim();
  return text.length <= PRIORITY_MAX_CHARS ? { text } : null;
}

/** Live > Teams priority line: PUT /api/team/<owner>/priority with {text} (save, "" clears) or {renew: true}. */
export function putTeamPriority(baseUrl, token, owner, change) {
  const own = typeof owner === "string" ? owner : ""; // exact: the server refuses any other spelling of a workspace
  if (!OWNER_RE.test(own)) return Promise.reject(new SteerApiError("Invalid workspace."));
  const body = teamPriorityBody(change);
  if (!body) return Promise.reject(new SteerApiError("Invalid priority."));
  return requestJson({
    baseUrl: String(baseUrl || "").replace(/\/+$/, ""),
    token,
    method: "PUT",
    path: `/api/team/${encodeURIComponent(own)}/priority`,
    body,
    headers: { "X-Requested-With": "XMLHttpRequest" },
  });
}

export function createClient({ url, token = null }) {
  const baseUrl = String(url || "").replace(/\/+$/, "");

  return {
    getConfig() {
      return requestJson({ baseUrl, token, method: "GET", path: "/api/config" });
    },

    getDeck() {
      return requestJson({ baseUrl, token, method: "GET", path: "/api/deck" });
    },

    // Full deck state. Sends the cached Balance Deck rev so the server can omit unchanged card text.
    dismissRelease({ tag }) {
      return requestJson({ baseUrl, token, method: "POST", path: "/api/release-strip/dismiss", body: { tag } });
    },

    getState({ deckRev = "" } = {}) {
      const rev = String(deckRev || "");
      return requestJson({
        baseUrl,
        token,
        method: "GET",
        path: "/api/state",
        headers: DECK_REV_RE.test(rev) ? { "X-Steer-Deck-Rev": rev } : null,
      });
    },

    getRecent({ offset = 0, limit = 25, owner = "", kind = "", group = "", window = "", q: search = "", before = "" } = {}) {
      const q = [`offset=${clampInt(offset, 0, 100000, 0)}`, `limit=${clampInt(limit, 1, 100, 25)}`];
      if (owner) q.push(`owner=${encodeURIComponent(String(owner))}`);
      if (kind) q.push(`kind=${encodeURIComponent(String(kind))}`);
      if (group === "thread") q.push("group=thread");
      if (["today", "week", "earlier", "all"].includes(window)) q.push(`window=${window}`);
      if (search) q.push(`q=${encodeURIComponent(String(search).slice(0, 120))}`);
      if (before) q.push(`before=${encodeURIComponent(String(before).slice(0, 96))}`);
      return requestJson({ baseUrl, token, method: "GET", path: `/api/recent?${q.join("&")}` });
    },

    getSystem({ refresh = false } = {}) {
      return requestJson({ baseUrl, token, method: "GET", path: refresh ? "/api/system?refresh=1" : "/api/system" });
    },

    getRoutineDetail(owner, id) {
      return getRoutineDetail(baseUrl, token, owner, id);
    },

    putRoutinePreset(presetId, body, idempotencyKey = newIdempotencyKey()) {
      return putRoutinePreset(baseUrl, token, presetId, body, idempotencyKey);
    },

    putTeamPriority(owner, change) {
      return putTeamPriority(baseUrl, token, owner, change);
    },

    getAppearance() {
      return requestJson({ baseUrl, token, method: "GET", path: "/api/appearance" });
    },

    setAppearanceIcon({ preset }) {
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: "/api/appearance/icon",
        body: { preset: String(preset || "").trim() },
      });
    },

    clearAppearanceIcon() {
      return requestJson({ baseUrl, token, method: "POST", path: "/api/appearance/icon/clear", body: {} });
    },

    // Thought Dump (and Detail follow-ups with parentCode). delay_seconds opens the 12s undo window.
    // Attachments use the PWA wire shape: attachments: [{ name, mime, data_b64 }].
    // contextRef ({ kind, id } from the tapped Live tile / alert / slot / card) rides along as
    // context_ref; anything that does not validate against steer_core's registry is dropped.
    dump({ text, owner = "", links = [], parentCode = "", delaySeconds = UNDO_WINDOW_SECONDS, attachments = [], contextRef = null }) {
      const payload = {
        text: String(text || ""),
        delay_seconds: clampInt(delaySeconds, 0, 30, UNDO_WINDOW_SECONDS),
      };
      if (owner) payload.owner = String(owner);  // the workspace exactly as the card or the selector holds it
      const cleanLinks = (Array.isArray(links) ? links : []).map((u) => String(u || "").trim()).filter(Boolean);
      if (cleanLinks.length) payload.links = cleanLinks;
      if (parentCode) payload.parent_code = cleanCode(parentCode);
      const ref = parentCode ? null : cleanContextRef(contextRef);
      if (ref) payload.context_ref = ref;
      const atts = attachmentPayload(attachments);
      if (atts.length) payload.attachments = atts;
      return requestJson({ baseUrl, token, method: "POST", path: "/api/dump", body: payload });
    },

    // Stuck deliveries (Live › Needs you): Retry / Dismiss one row by id, or every stuck row.
    deliveryAction({ action, id = "" }) {
      const act = DELIVERY_ACTIONS.includes(action) ? action : "";
      const one = act === "retry" || act === "dismiss";
      const cleanId = String(id || "");
      if (!act || (one && !DELIVERY_ID_RE.test(cleanId))) return Promise.reject(new SteerApiError("Invalid delivery action.", { status: 400 }));
      return requestJson({ baseUrl, token, method: "POST", path: one ? `/api/deliveries/${cleanId}/${act}` : `/api/deliveries/${act}`, body: {} });
    },

    /** Inverse of a Dismiss inside its 12s window (the server checks the token and the window). */
    undismissDeliveries({ ids, undoToken = "" }) {
      const list = (Array.isArray(ids) ? ids : [ids]).map((x) => String(x || "")).filter((x) => DELIVERY_ID_RE.test(x));
      if (!list.length) return Promise.reject(new SteerApiError("Nothing to undo.", { status: 400 }));
      const undo_token = String(undoToken || "");
      if (list.length === 1) {
        return requestJson({ baseUrl, token, method: "POST", path: `/api/deliveries/${list[0]}/undismiss`, body: { undo_token } });
      }
      return requestJson({ baseUrl, token, method: "POST", path: "/api/deliveries/undismiss-all", body: { ids: list.map(Number), undo_token } });
    },

    undoDump({ codes, undoToken = "" }) {
      const list = (Array.isArray(codes) ? codes : [codes]).map(cleanCode).filter(Boolean);
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: "/api/dump/undo",
        body: { codes: list, undo_token: String(undoToken || "") },
      });
    },

    voteBalance({ cardId, vote, reason = "", note = "" }) {
      const payload = { card_id: String(cardId || ""), vote: vote === "down" ? "down" : "up" };
      if (payload.vote === "down") {
        payload.reason = String(reason || "");
        payload.note = String(note || "").slice(0, 280);
      }
      return requestJson({ baseUrl, token, method: "POST", path: "/api/balance-deck/vote", body: payload });
    },

    fixResend({ code, note = "" }) {
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: "/api/card/fix-resend",
        body: { code: cleanCode(code), note: String(note || "") },
      });
    },

    requestWorkspaceCatchup(owner) {
      const own = typeof owner === "string" ? owner : "";  // exact: the server refuses any other spelling of a workspace
      if (!OWNER_RE.test(own)) return Promise.reject(new SteerApiError("Invalid workspace."));
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: `/api/workspace/${encodeURIComponent(own)}/catchup`,
        body: {},
      });
    },

    // `owner` is the workspace of the row that was opened (History passes its own, exactly as archived). A code can
    // exist in two workspaces: the server then returns that workspace's card, and a server that ignores ?owner= and
    // answers with the other one is refused here rather than shown.
    async getItem(code, owner = "") {
      const clean = encodeURIComponent(String(code || "").trim());
      const own = typeof owner === "string" ? owner : "";
      const item = await requestJson({
        baseUrl, token, method: "GET", path: `/api/item/${clean}${own ? `?owner=${encodeURIComponent(own)}` : ""}`,
      });
      if (own && item?.owner !== own) throw new SteerApiError("Card not found in this workspace.", { status: 404 });
      return item;
    },

    // Attachments and links ride on steer replies only (server rule), in the PWA wire shape.
    // intent / targetProvider: the tap's decision intent and a review's target family (server-validated allowlists).
    decide({
      code, decision, note = "", delaySeconds = UNDO_WINDOW_SECONDS, expectedRevision = null, idempotencyKey = null, attachments = [], links = [],
      intent = "", targetProvider = "",
    }) {
      const payload = {
        code: String(code || "").trim(),
        decision: String(decision || "").trim(),
        note: String(note || ""),
        delay_seconds: Number.isFinite(Number(delaySeconds)) ? Math.max(0, Math.round(Number(delaySeconds))) : UNDO_WINDOW_SECONDS,
      };
      if (Number.isInteger(expectedRevision) && expectedRevision >= 1) {
        payload.expected_revision = expectedRevision;
      }
      if (idempotencyKey) {
        payload.idempotency_key = String(idempotencyKey);
      }
      const atts = attachmentPayload(attachments);
      if (atts.length) payload.attachments = atts;
      const cleanLinks = (Array.isArray(links) ? links : []).map((u) => String(u || "").trim()).filter(Boolean);
      if (cleanLinks.length) payload.links = cleanLinks;
      if (DECIDE_TOKEN_RE.test(String(intent || ""))) payload.intent = String(intent);
      if (DECIDE_TOKEN_RE.test(String(targetProvider || ""))) payload.target_provider = String(targetProvider);
      return requestJson({ baseUrl, token, method: "POST", path: "/api/decide", body: payload });
    },

    undo({ code, decisionId }) {
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: "/api/undo",
        body: {
          code: String(code || "").trim(),
          decision_id: String(decisionId || "").trim(),
        },
      });
    },

    parkAction({ code, parked }) {
      const clean = encodeURIComponent(String(code || "").trim());
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: `/api/item/${clean}/park`,
        body: { parked: Boolean(parked) },
      });
    },

    snooze({ code, preset = "", until = "" }) {
      const payload = { code: String(code || "").trim() };
      if (until) payload.until = String(until).trim();
      else payload.preset = String(preset || "3h").trim();
      return requestJson({ baseUrl, token, method: "POST", path: "/api/snooze", body: payload });
    },

    unsnooze({ code, expectedSnoozedUntil = null, expectedSnoozeToken = null }) {
      const payload = { code: String(code || "").trim() };
      if (expectedSnoozedUntil) payload.expected_snoozed_until = String(expectedSnoozedUntil);
      if (expectedSnoozeToken) payload.expected_snooze_token = String(expectedSnoozeToken);
      return requestJson({ baseUrl, token, method: "POST", path: "/api/unsnooze", body: payload });
    },

    nudgeWaiting({ code, delaySeconds = 5 }) {
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: "/api/waiting/nudge",
        body: { code: String(code || "").trim(), delay_seconds: delaySeconds },
      });
    },

    dismissWaiting({ code }) {
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: "/api/waiting/dismiss",
        body: { code: String(code || "").trim() },
      });
    },

    requestAlertCloseout({ code, owner, closeoutKind = "fix_deployed" } = {}) {
      // (code, owner) go out exactly as given: nothing is trimmed and nothing is left out. The caller has read
      // the code by storedCardCode and holds the card's own workspace; without both there is no request, so
      // this client can never send a closeout for a code alone.
      if (typeof code !== "string" || !code || typeof owner !== "string" || !owner) {
        return Promise.reject(new Error("A closeout needs a card code and its workspace."));
      }
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: "/api/alert-close-request",
        body: { code, owner, closeout_kind: String(closeoutKind || "fix_deployed") },
      });
    },
  };
}
