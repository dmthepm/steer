const dumpRoute = r => r?.action === "route" && typeof r.code === "string" && /^D[1-9][0-9]*$/.test(r.code)
  && typeof r.owner === "string" && Boolean(r.owner.trim());

// The one rule for a cancellation field: only an absent field or literal false
// lets an answer count as delivered, held or a reason for review. Any other
// present value (null, true, 0, "false") contradicts it, so it is ambiguous.
function noCancelFlag(data) {
  return data != null && typeof data === "object" && (!Object.hasOwn(data, "undone") || data.undone === false);
}

// Held, with nothing contradicting it.
const dumpHeld = data => data?.status === "held" && noCancelFlag(data);

// Home and the offline outbox both need evidence that submit_pwa_dump committed.
function dumpReceipt(data, payload) {
  if (!noCancelFlag(data)) return false;
  if (!Number.isSafeInteger(data.rowid) || data.rowid >= 0 || !Array.isArray(data.routes)) return false;
  const code = value => typeof value === "string" && /^[A-Z]{1,3}[1-9][0-9]*$/.test(value);
  if (!data.routes.every(r => dumpRoute(r) && (!payload.owner || r.owner === payload.owner))) return false;
  if (payload.context_ref && (!payload.owner || !sameDumpContext(data, payload))) return false;
  if (data.status === "routed") return data.routes.length > 0;
  // Auto routing may instead save a question asking which team to use.
  return data.status === "needs_clarify" && !payload.owner && data.route_method === "clarify"
    && (code(data.clarify_code) || (Array.isArray(data.confirm_required) &&
        data.confirm_required.some(r => r?.action === "confirm_reply" && code(r.code))));
}

// The desk's whole answer for a replayed key whose message Undo cancelled.
// Anything less, or contradictory, keeps the attempt and its key.
function dumpCancelled(data) {
  return data?.status === "undone" && data.undone === true && Number.isSafeInteger(data.rowid) && data.rowid < 0
    && Array.isArray(data.routes) && data.routes.length === 0;
}

// Home: a cancelled earlier send releases only this attempt's key. The draft
// stays; nothing is sent until the next explicit Send, which is a new message.
function homeUndone(attempt, data) {
  if (!dumpCancelled(data)) return false;
  forgetHomeAttempt(attempt);
  toast("That message was undone. Draft kept; Send again to deliver it as new.", null, 4500);
  return true;
}

const DUMP_RETRY_MS = 7 * 86400000; // desk_d.IDEMPOTENCY_RETENTION_DAYS
function dumpRetrySafe(key, first) {
  const age = Date.now() - first;
  return typeof key === "string" && /^[A-Za-z0-9_-]{8,64}$/.test(key)
    && Number.isSafeInteger(first) && first > 0 && age >= 0 && age < DUMP_RETRY_MS;
}

// The existing draft still owns the only stored text. The retry record contains
// its destination, key and clock. Never write file bytes or links to storage.
const HOME_RETRY = "steer_home_retry_v1";
let homeAttempt = null;
function savedHomeAttempt() {
  try { return JSON.parse(localStorage.getItem(HOME_RETRY)); } catch (_) { return null; }
}

function forgetHomeAttempt(attempt) {
  if (!attempt || attempt === homeAttempt) homeAttempt = null;
  try {
    if (!attempt || savedHomeAttempt()?.key === attempt.key) localStorage.removeItem(HOME_RETRY);
  } catch (_) {}
}

// A new text draft releases the old key. Attachment changes still need review.
function checkHomeDraft(text) {
  if (localStorage.getItem(DRAFT_KEY)?.trim() === text.trim()) return;
  if (!text.trim() || savedHomeAttempt()?.plain !== false) localStorage.removeItem(HOME_RETRY);
}

function restoreHomeOwner(session) {
  const saved = savedHomeAttempt();
  if (!saved || saved.session !== session || !saved.ownerUserSet || !document.getElementById("dumpInput")?.value) return;
  selectedDumpOwner = saved.owner;
  dumpOwnerUserSet = true;
  syncComposer();
}

function sameDumpFiles(previous, files) {
  return previous.length === files.length && files.every((file, i) => {
    const old = previous[i];
    return file.name === old.name && file.mime === old.mime && file.data_b64 === old.data_b64;
  });
}

function homeDumpAttempt(payload, files, generation) {
  const body = JSON.stringify(payload), session = confirmedSession();
  const previous = homeAttempt;
  if (previous && previous.generation === generation && previous.session === session && previous.body === body
      && sameDumpFiles(previous.files, files)) return previous;
  homeAttempt = { body, files, generation, session, key: makeIdempotencyKey(), first: null };
  return homeAttempt;
}

async function homeFingerprint(attempt) {
  const bytes = new TextEncoder().encode(JSON.stringify([attempt.body, attempt.files.map(f => [f.name, f.mime, f.data_b64])]));
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, "0")).join("");
}

function homeSessionCurrent(attempt) {
  const shared = storedSession();
  return !steerSignedOut && attempt.session === confirmedSession() &&
    (shared === null || shared === attempt.session);
}

function bindHomeAttempt(attempt, draft, payload, offline) {
  const saved = savedHomeAttempt();
  let sameText = false;
  try { sameText = localStorage.getItem(DRAFT_KEY)?.trim() === draft.rawText; } catch (_) {}
  const plain = !attempt.files.length && !payload.links;
  if (saved && saved.session === attempt.session) {
    const same = attempt.digest ? attempt.digest === saved.digest :
      attempt.key === saved.key || (sameText && plain && saved.plain && saved.target === payload.owner);
    if (same) {
      attempt.key = saved.key;
      attempt.first = saved.first;
    } else if (saved.plain === false) {
      // Reopening restores text only. A fresh key could duplicate a committed send.
      const warning = "Links or files differ from the earlier message. It may have arrived. " +
        "Cancel to reattach the originals or check History. Send this version as a new message?";
      if (!window.confirm?.(warning)) {
        toast("Draft kept. Check History before resending.");
        return false;
      }
      if (!homeSessionCurrent(attempt)) return false;
    }
  }
  if (offline || !sameText) return true;
  attempt.first ??= Date.now();
  const { key, first, session, digest } = attempt;
  const { owner, ownerUserSet } = draft;
  try {
    localStorage.setItem(HOME_RETRY, JSON.stringify({ key, first, session, digest, owner, ownerUserSet, plain, target: payload.owner }));
  } catch (_) {} // Private browsing may allow this page only.
  return true;
}

function homeFilePending() {
  return typeof dumpFileReads !== "undefined" && dumpFileReads > 0;
}

// Restore is a local edit. Never submit, cancel another edit or move it to a different team.
function restoreHomeDraft(draft) {
  const input = document.getElementById("dumpInput");
  if (!input || !steerOpenConfirmed || steerSignedOut || input.value || homeFilePending()
      || dumpLinks.length || dumpAttachments.length || dumpOwnerUserSet) return false;
  input.value = draft.rawText || "";
  selectedDumpOwner = draft.owner || null;
  dumpOwnerUserSet = draft.ownerUserSet ?? true;
  dumpLinks = (draft.links || []).slice();
  dumpAttachments = (draft.attachments || []).slice();
  renderDumpAttachments();
  syncComposer();
  input.focus();
  return true;
}

function dumpRestoreButton(row) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "offline-conflict-btn is-inspect";
  button.textContent = "Restore draft";
  const generation = getOfflineAuthGeneration();
  button.onclick = () => {
    if (generation !== getOfflineAuthGeneration() || !steerOpenConfirmed || steerSignedOut) return;
    if (!dumpInSession(row)) return;
    if (row.payload.context_ref) return restoreContextDump(row);
    const draft = row.restore_draft || {
      rawText: row.payload.text, owner: row.payload.owner, links: row.payload.links,
    };
    if (!restoreHomeDraft(draft)) return toast("Clear the current draft first.");
    // Keep the review row until the operator chooses Discard.
    toast("Draft restored for review. Nothing sent.");
  };
  return button;
}

// Only dispatch gives a dump its session. Leave other sessions' interrupted
// rows untouched, and keep unattributed legacy interruptions for manual review.
function dumpInSession(row) {
  if (!row?.dispatch_session) return true;
  const stored = globalThis.storedSession?.();
  return row.dispatch_session === globalThis.confirmedSession?.() && (!stored || stored === row.dispatch_session);
}

// Legacy rows have no first_dispatch_at. Their creation date is the earliest
// possible attempt. Only a new, explicitly unsent row may start its clock now.
// Applies to every outbox endpoint: unattributed interruptions never auto-replay.
function prepareDumpReplay(row) {
  if ((row.status === "sending" || row.tried) && !row.dispatch_session) return false;
  row.dispatch_session ||= globalThis.confirmedSession?.();
  if (row.endpoint === "/api/dump") {
    if (row.status === "queued" && row.first_dispatch_at === null) row.first_dispatch_at = Date.now();
    else row.first_dispatch_at ??= row.created_at;
  }
  return true;
}

// Use the original team-bound dock so the context stays visible through review
// and the ordinary contextual Send carries the same reference.
// A row with an unconfirmed attempt restores that attempt's text and links,
// because that copy may already have arrived. File bytes are never stored.
function restoreContextDump(row) {
  const { owner, context_ref } = row.payload, tried = row.review_attempt;
  const copy = typeof tried?.text === "string" && Array.isArray(tried.links);
  const text = copy ? tried.text : row.payload.text, links = (copy ? tried.links : row.payload.links) || [];
  const review = { id: row.id, session: confirmedSession(), generation: _ctxGen(), epoch: steerAuthEpoch() };
  if (!contextReviewLive(review)) return toast("Reopen Steer to confirm this sign-in.");
  const ref = _ctxClean(context_ref);
  if (!ref || !_ctxOwners().includes(owner)) return toast("Original context or team unavailable.");
  const st = { owner, ref, bound: true }, key = _ctxKey(st), files = ctxFiles.get(key);
  if (ctxComposer || _ctxDraft(st) || ctxRecovered.has(key) || files?.reading ||
      files?.links.length || files?.attachments.length) return toast("Clear the current context draft first.");
  openSystemPage(false, "", "machine");
  if (!openContextComposer(ref, { owner, bound: true, starters: [] })) return;
  const restored = ctxComposer;
  restored.own = true;
  restored.files.review = review;
  restored.files.links.push(...links);
  setComposerText(restored.dock.querySelector("textarea"), text);
  _ctxSaveDraft(restored);
  restored.renderFiles();
  const missing = copy && tried.files > 0 ? tried.files : 0;
  toast(missing ? `Draft restored. Reattach the ${missing === 1 ? "file" : `${missing} files`} sent last time. Nothing sent.`
    : "Draft restored for review. Nothing sent.");
}

function sameDumpContext(a, b) {
  const ref = b.context_ref;
  return Boolean(ref?.kind && ref.id && a?.context_ref?.kind === ref.kind && a.context_ref.id === ref.id);
}

function contextReviewLive(review) {
  return steerOpenConfirmed && !steerSignedOut && review.session &&
    review.session === confirmedSession() && review.session === storedSession() &&
    review.generation === _ctxGen() && review.epoch === steerAuthEpoch();
}

const CONTEXT_UNCONFIRMED = "Send not confirmed. Check History before resending.";

// Read and update the review row in one transaction. Two tabs retrying the
// same payload get the same key. A discarded row must never be recreated.
// A different payload never silently replaces a saved attempt: the result is
// { changed } until the operator agrees to replace that exact key.
async function saveContextAttempt(review, payload, digest, copy, replaceKey = "") {
  const db = await openOfflineDb();
  if (!db || !contextReviewLive(review)) return null;
  return new Promise((resolve, reject) => {
    const tx = db.transaction(OFFLINE_STORE_OUTBOX, "readwrite");
    const store = tx.objectStore(OFFLINE_STORE_OUTBOX);
    const get = store.get(review.id);
    let result = null;
    tx.onabort = () => reject(new Error("Could not save the retry. Draft kept."));
    tx.oncomplete = () => resolve(result);
    get.onsuccess = () => {
      const row = get.result;
      if (!contextReviewLive(review) || !dumpInSession(row) || row?.endpoint !== "/api/dump" ||
          !["conflict", "failed"].includes(row.status) || row.payload.owner !== payload.owner ||
          !sameDumpContext(row.payload, payload)) return;
      const saved = row.review_attempt;
      // An attempt without a key was undone: it keeps its copy but proves nothing.
      if (saved?.key && saved.digest !== digest && saved.key !== replaceKey) { result = { changed: saved }; return; }
      const attempt = saved?.key && saved.digest === digest ? saved : { digest, key: makeIdempotencyKey(), first: Date.now(), ...copy };
      store.put({ ...row, dispatch_session: review.session, review_attempt: attempt, conflict_message: CONTEXT_UNCONFIRMED });
      result = { attempt };
    };
  });
}

// Change the review row only while it still belongs to this sign-in and still
// holds the key that was sent. Resolves true only once the change is committed.
async function changeContextReview(review, key, change) {
  const db = await openOfflineDb().catch(() => null);
  if (!db || !contextReviewLive(review)) return false;
  return new Promise(resolve => {
    let acted = false;
    try {
      const tx = db.transaction(OFFLINE_STORE_OUTBOX, "readwrite");
      const store = tx.objectStore(OFFLINE_STORE_OUTBOX);
      const get = store.get(review.id);
      tx.oncomplete = () => resolve(acted);
      tx.onabort = tx.onerror = () => resolve(false);
      get.onsuccess = () => {
        const row = get.result;
        if (!contextReviewLive(review) || !dumpInSession(row) || row?.review_attempt?.key !== key) return;
        const next = change(row);
        if (next) store.put(next);
        else store.delete(review.id);
        acted = true;
      };
    } catch (_) { resolve(false); }
  });
}

// A matching receipt resolves the review: the row leaves the outbox, so the
// strip lists only attempts that are still unconfirmed. The dock then drops
// its review, and edits kept there are a new message. If that cleanup fails,
// the row says it was delivered; its key then replays this same receipt.
async function settleContextReview(review, key) {
  if (await changeContextReview(review, key, () => null)) return true;
  await changeContextReview(review, key, row => ({ ...row, conflict_message: "Delivered. Discard this copy." }));
  return false;
}

// After Undo the old key is no evidence of delivery. Keep the copy for Restore
// and drop the key, so a deliberate Send is a new message.
function releaseContextAttempt(review, key, message) {
  return changeContextReview(review, key, row => {
    const { text, links, files } = row.review_attempt;
    return { ...row, review_attempt: { text, links, files }, conflict_message: message };
  });
}

const CONTEXT_UNDONE = "Undone. Nothing was delivered.";
const contextUndos = new Map(); // undo token -> { review, key }
async function forgetUndoneAttempt(token) {
  const sent = contextUndos.get(String(token || ""));
  if (!sent) return;
  contextUndos.delete(String(token));
  await releaseContextAttempt(sent.review, sent.key, CONTEXT_UNDONE);
  await refreshContextReviewStrip();
}

async function refreshContextReviewStrip() {
  try { if (typeof refreshOfflineOutboxCache === "function") await refreshOfflineOutboxCache(); } catch (_) {}
}

async function postReviewedContext(review, payload, files) {
  if (!contextReviewLive(review)) return;
  if (isDeviceOffline()) throw new Error("Reconnect to send this draft.");
  if (!globalThis.crypto?.subtle) throw new Error("Secure retry unavailable. Draft kept.");
  const digest = await homeFingerprint({ body: JSON.stringify(payload), files });
  const copy = { text: payload.text, links: (payload.links || []).slice(), files: files.length };
  let saved = await saveContextAttempt(review, payload, digest, copy);
  if (!contextReviewLive(review)) return;
  if (saved?.changed) {
    const warning = "Text, links or files differ from the copy sent last time. It may have arrived. " +
      "Cancel to check History, or Restore draft again for that copy. Send this version as a new message?";
    if (!window.confirm?.(warning)) throw new Error("Draft kept. Check History before resending.");
    if (!contextReviewLive(review)) return;
    saved = await saveContextAttempt(review, payload, digest, copy, saved.changed.key);
    if (!contextReviewLive(review)) return;
    if (saved?.changed) throw new Error("The review changed in another tab. Draft kept.");
  }
  const attempt = saved?.attempt;
  await refreshContextReviewStrip();
  if (!contextReviewLive(review)) return;
  if (!attempt) throw new Error("Review unavailable. Draft kept.");
  if (!dumpRetrySafe(attempt.key, attempt.first)) throw new Error("Retry expired. Check History.");
  if (isDeviceOffline()) throw new Error("Reconnect to send this draft.");
  const data = await postDump(payload, files, attempt.key);
  if (!contextReviewLive(review)) return data;
  if (dumpCancelled(data)) {
    await releaseContextAttempt(review, attempt.key, CONTEXT_UNDONE);
    await refreshContextReviewStrip();
    throw new Error("That message was undone. Draft kept; Send again to deliver it as new.");
  }
  if (dumpReceipt(data, payload)) {
    if (data.undo_token) contextUndos.set(String(data.undo_token), { review, key: attempt.key });
    await settleContextReview(review, attempt.key);
    await refreshContextReviewStrip();
  }
  return data;
}

// The desk's own evidence that a message was routed, before checking its team or context.
function dumpRoutes(data) {
  return data?.status === "routed" && noCancelFlag(data) && Number.isSafeInteger(data.rowid)
    && data.rowid < 0 && Array.isArray(data.routes) && data.routes.length > 0 && data.routes.every(dumpRoute);
}

function dumpReviewMessage(data, payload) {
  // The complete cancellation first; any other flagged answer gets no reason and stays queued.
  if (dumpCancelled(data)) return CONTEXT_UNDONE;
  if (!noCancelFlag(data)) return "";
  if (dumpHeld(data)) return "Held for possible sensitive content. Message not sent.";
  // Only real routes that miss this team or context are a conflict. A bare or
  // contradictory "routed" stays queued with its key and first dispatch time.
  if (payload.context_ref && dumpRoutes(data)) return "Context not confirmed. Check History before resending.";
  // Earlier servers cached a coalesced Auto answer without its question code.
  // Replaying that same key will keep returning it. Retain the row and let later work run.
  if (data?.status === "needs_clarify" && !payload.owner && data.route_method === "clarify" &&
      Number.isSafeInteger(data.rowid) && data.rowid < 0 && !data.clarify_code &&
      Array.isArray(data.routes) && !data.routes.length && Array.isArray(data.confirm_required) && !data.confirm_required.length) {
    return "This may already have a workspace question. Check before resending.";
  }
  return "";
}
