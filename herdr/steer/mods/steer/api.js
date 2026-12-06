// Thin fetch() client for the Steer HTTP API.
// Uses exact verified Steer endpoints with Bearer auth and JSON CSRF header.

import { scrubSecret, validateServerUrl } from "./auth.js";

export class SteerApiError extends Error {
  constructor(message, { status = 0, isAuth = false } = {}) {
    super(message);
    this.name = "SteerApiError";
    this.status = status;
    this.isAuth = isAuth;
  }
}

function buildHeaders(token, isPost) {
  const headers = { Accept: "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (isPost) headers["Content-Type"] = "application/json";
  return headers;
}

async function requestJson({ baseUrl, token = null, method = "GET", path, body = null }) {
  const v = validateServerUrl(baseUrl);
  if (!v.ok) throw new SteerApiError(v.error);

  const isPost = method !== "GET" && method !== "HEAD";
  const opts = {
    method,
    headers: buildHeaders(token, isPost),
  };
  if (isPost && body !== null) {
    opts.body = JSON.stringify(body);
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
    const rawMsg = (data && typeof data.error === "string" && data.error)
      || (isAuth ? "Authentication required (invalid or missing bearer token)." : `Steer request failed (${res.status}).`);
    throw new SteerApiError(scrubSecret(rawMsg, token), { status: res.status, isAuth });
  }
  return data;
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

    getItem(code) {
      const clean = encodeURIComponent(String(code || "").trim());
      return requestJson({ baseUrl, token, method: "GET", path: `/api/item/${clean}` });
    },

    decide({ code, decision, note = "", delaySeconds = 6, expectedRevision = null, idempotencyKey = null }) {
      const payload = {
        code: String(code || "").trim(),
        decision: String(decision || "").trim(),
        note: String(note || ""),
        delay_seconds: Number.isFinite(Number(delaySeconds)) ? Math.max(0, Math.round(Number(delaySeconds))) : 6,
      };
      if (Number.isInteger(expectedRevision) && expectedRevision >= 1) {
        payload.expected_revision = expectedRevision;
      }
      if (idempotencyKey) {
        payload.idempotency_key = String(idempotencyKey);
      }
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

    requestAlertCloseout({ code, closeoutKind = "fix_deployed" }) {
      return requestJson({
        baseUrl,
        token,
        method: "POST",
        path: "/api/alert-close-request",
        body: { code: String(code || "").trim(), closeout_kind: String(closeoutKind || "fix_deployed") },
      });
    },
  };
}
