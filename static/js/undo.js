/* ---- HS128: one 12-second Undo bar for every Steer action ---- */
const UNDO_WINDOW_SECONDS = 12;
const UNDO_WINDOW_MS = UNDO_WINDOW_SECONDS * 1000;

let _activeUndoSeq = 0;

function cancelActiveUndoToast() {
  _activeUndoSeq += 1;
  const el = document.getElementById("toast");
  if (!el) return;
  clearTimeout(el._t);
  if (typeof _resetToastSwipe === "function") _resetToastSwipe(el);
  el.classList.remove("show", "has-undo", "has-countdown");
  _flushNote();
}

/** The one-line top Undo bar with a 12s countdown, built via createElement + textContent (XSS-safe).
 * A newer undoable action replaces it; any earlier server-side timer still finishes normally. */
function showUndoToast(summary, onUndo, durationMs = UNDO_WINDOW_MS, actionLabel = "Undo", extra = {}) {
  const el = document.getElementById("toast");
  if (!el) return 0;
  const seq = ++_activeUndoSeq;
  const ms = Math.max(1000, Number(durationMs) || UNDO_WINDOW_MS);
  if (typeof bindToastSwipe === "function") bindToastSwipe();
  clearTimeout(el._t);
  if (typeof _resetToastSwipe === "function") _resetToastSwipe(el);
  el.classList.remove("show", "has-undo", "has-countdown");

  if (typeof el.appendChild !== "function" || typeof document.createElement !== "function") {
    toast(summary, onUndo, ms, actionLabel);
    return seq;
  }

  if (typeof el.replaceChildren === "function") el.replaceChildren();
  else el.innerHTML = "";

  const msgSpan = document.createElement("span");
  msgSpan.className = "toast-msg";
  msgSpan.textContent = String(summary || "");
  // The intent's mono shape leads the copy: fixed SteerCore markup chosen by an allowlisted key.
  const glyph = extra && extra.glyph && typeof intentIconHtml === "function" ? intentIconHtml(extra.glyph) : "";
  if (glyph && typeof msgSpan.insertAdjacentHTML === "function") msgSpan.insertAdjacentHTML("afterbegin", glyph);
  // An optional text-only second action (Refine…) sits before Undo; one tap of either settles the bar.
  let alt = null;
  if (extra && extra.label && typeof extra.onAction === "function") {
    alt = document.createElement("button");
    alt.className = "toast-alt";
    alt.type = "button";
    alt.textContent = String(extra.label);
    alt.setAttribute("aria-label", `${String(extra.label).replace(/…$/, "")}: ${String(summary || "")}`);
  }

  const btn = document.createElement("button");
  btn.className = "toast-undo";
  btn.type = "button";
  btn.textContent = String(actionLabel || "Undo");
  btn.setAttribute("aria-label", `${String(actionLabel || "Undo")}: ${String(summary || "")}`);

  const track = document.createElement("span");
  track.className = "toast-progress";
  track.setAttribute("aria-hidden", "true");
  const bar = document.createElement("span");
  bar.className = "toast-progress-bar";
  if (bar.style && typeof bar.style.setProperty === "function") {
    bar.style.setProperty("--undo-ms", `${ms}ms`);
  } else if (bar.style) {
    bar.style.animationDuration = `${ms}ms`;
  }
  track.appendChild(bar);

  el.appendChild(msgSpan);
  if (alt) el.appendChild(alt);
  el.appendChild(btn);
  el.appendChild(track);
  el.setAttribute("role", "status");
  el.setAttribute("aria-live", "polite");

  // Reflow so back-to-back Undo bars restart the countdown animation.
  if (typeof el.offsetWidth === "number") void el.offsetWidth;

  el.classList.add("has-undo", "has-countdown", "show");

  let clicked = false;
  const settle = (fn) => () => {
    if (clicked || seq !== _activeUndoSeq) return;
    clicked = true;
    btn.disabled = true;
    if (alt) alt.disabled = true;
    clearTimeout(el._t);
    el.classList.remove("show", "has-undo", "has-countdown");
    _flushNote();
    if (typeof fn === "function") {
      Promise.resolve(fn()).catch(() => {});
    }
  };
  btn.onclick = settle(onUndo);
  if (alt) alt.onclick = settle(extra.onAction);

  el._t = setTimeout(() => {
    if (seq !== _activeUndoSeq) return;
    el.classList.remove("show", "has-undo", "has-countdown");
    _flushNote();
  }, ms);

  return seq;
}

/* ---- D213 / D496: deferred-commit Undo, the one helper for every "nothing sent yet" action ----
 * For actions the server cannot take back (a nudge or Catch me up reaches an agent at once), nothing is
 * sent during the 12s window: Undo cancels locally, otherwise onCommit runs exactly once. Switching apps
 * preserves the wall-clock deadline. The sign-in it was made under is checked again right before dispatch
 * and handed to onCommit as live(): after a change there is no send, no Undo and no result, only onDrop.
 */
const _pendingUndoables = new Map();
let _undoableSeq = 0;

// D496 sign-in binding: an action, its Undo, answer and held note count only while this page's confirmed session
// and the device's shared one (re-read: another tab may switch it, no 401 here) are both known, nonempty and
// equal, and nothing changed since the tap (offline generation, auth epoch, sign-out). Else nothing is sent.
const _sid = () => [typeof steerSession === "string" ? steerSession : "", typeof storedSession === "function" ? storedSession() : null];
const _ogen = () => (typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0);
const _out = () => typeof steerSignedOut !== "undefined" && steerSignedOut;
const _undoGen = () => { const [p, d] = _sid();
  return p !== "" && p === d && !_out() && [_ogen(), p, typeof steerAuthEpoch === "function" ? steerAuthEpoch() : ""].join("|"); };
const undoBarShowing = () => Boolean(document.getElementById("toast")?.classList?.contains("has-undo"));
// A result or error note never replaces a live Undo bar: it waits until that bar is gone (15s at most).
let _heldNote = null;
function undoNote(msg, ms) {
  if (!undoBarShowing()) return toast(msg, null, ms);
  _heldNote = { msg, ms, at: Date.now(), gen: _undoGen() };
}
function _flushNote() {
  const n = _heldNote;
  _heldNote = null;
  if (n && n.gen && n.gen === _undoGen() && Date.now() - n.at < 15000 && !undoBarShowing()) toast(n.msg, null, n.ms);
}

function scheduleUndoable(summary, { onCommit, onUndo, onDrop, durationMs = UNDO_WINDOW_MS, actionLabel = "Undo" } = {}) {
  const gen = _undoGen(), og = _ogen();
  if (!gen) {  // unknown, empty or mismatched sign-in: put the tap back, as if Undo were tapped; nothing is sent
    const [p, d] = _sid();
    if (typeof onUndo === "function") onUndo();
    undoNote(p && d && p !== d ? "Signed in on another tab — reload Steer" : "Sign-in not confirmed yet — try again", 4500);
    return 0;
  }
  const id = ++_undoableSeq, ms = Math.max(1000, Number(durationMs) || UNDO_WINDOW_MS);
  // Not live at dispatch: put the tap back; but after a revocation here (views blanked) only free its holds.
  const live = () => gen === _undoGen(), run = fn => live() ? fn : !_out() && _ogen() === og && onUndo || onDrop;
  const entry = { id, done: false, deadlineMs: Date.now() + ms, toastSeq: 0, timer: null, commit: null };
  const finish = () => {
    if (entry.done) return false;
    entry.done = true;
    clearTimeout(entry.timer);
    _pendingUndoables.delete(id);
    return true;
  };
  entry.commit = () => {
    if (!finish()) return;
    if (entry.toastSeq && entry.toastSeq === _activeUndoSeq) cancelActiveUndoToast();
    Promise.resolve().then(() => { const fn = run(onCommit); if (typeof fn === "function") return fn(live); }).catch(() => {});
  };
  entry.timer = setTimeout(entry.commit, ms);
  _pendingUndoables.set(id, entry);
  entry.toastSeq = showUndoToast(summary, () => {
    if (!finish()) return;
    const fn = run(onUndo);
    if (typeof fn === "function") return fn();
  }, ms, actionLabel);
  return id;
}

function syncPendingUndoables() {
  const now = Date.now();
  for (const entry of [..._pendingUndoables.values()]) {
    if (entry.done) continue;
    const rem = entry.deadlineMs - now;
    if (rem <= 0) {
      entry.commit();
    } else {
      clearTimeout(entry.timer);
      entry.timer = setTimeout(entry.commit, rem);
    }
  }
}

function formatDecisionUndoSummary(decision, note = "", opts = {}) {
  const dec = String(decision || "").trim().toLowerCase();
  const attCount = Number(opts.attachmentCount || 0);
  const linkCount = Number(opts.linkCount || 0);
  const trimmed = String(note || "").trim();

  if (dec === "ack") return "Marked Got it";
  if (dec === "done") return "Marked done";
  if (dec === "yes") return "Replied Yes";
  if (dec === "no") return "Replied No";
  if (dec === "approve") return "Approved";
  if (dec === "hold") return "Held";

  // History's own words: "Chose B · Hold until Friday", so the toast says what B was.
  if (dec === "option") {
    const cut = trimmed.indexOf(":");
    const keyPart = (cut >= 0 ? trimmed.slice(0, cut) : trimmed).trim();
    const label = cut >= 0 ? trimmed.slice(cut + 1).replace(/\s+/g, " ").replace(/\s*\((?:rec|recommended)\)\s*$/i, "").trim() : "";
    if (!keyPart || keyPart.length > 18) return "Choice sent";
    const short = label.length > 48 ? `${label.slice(0, 47).trimEnd()}…` : label;
    return short ? `Chose ${keyPart} · ${short}` : `Chose ${keyPart}`;
  }

  if (dec === "steer" || dec === "note") {
    if (!trimmed && attCount > 0) {
      return `Steer sent · ${attCount} file${attCount > 1 ? "s" : ""}`;
    }
    if (!trimmed && linkCount > 0) {
      return `Steer sent · ${linkCount} link${linkCount > 1 ? "s" : ""}`;
    }
    return "Steer sent";
  }

  const fallback = trimmed ? trimmed.split(":")[0].trim() : dec;
  return fallback ? `Replied ${fallback}` : "Reply sent";
}

function formatSnoozeUndoSummary(preset = "", label = "") {
  const key = String(preset || "").trim().toLowerCase();
  if (key === "1h") return "Snoozed 1h";
  if (key === "3h") return "Snoozed 3h";
  if (key === "tonight") return "Snoozed Tonight";
  if (key === "tomorrow") return "Snoozed Tomorrow";
  if (key === "2d") return "Snoozed 2d";
  if (key === "next_week") return "Snoozed Next week";
  const clean = String(label || "").trim();
  return clean ? `Snoozed · ${clean}` : "Snoozed";
}

function formatDumpUndoSummary(data, followUp = false) {
  const routes = (data && Array.isArray(data.routes)) ? data.routes : [];
  const owners = [...new Set(routes.filter(r => r && r.owner).map(r => ownerName(r.owner)))];
  const base = followUp ? "Follow-up sent" : "Thought sent";
  if (owners.length === 1) return `${base} to ${owners[0]}`;
  return base;
}
