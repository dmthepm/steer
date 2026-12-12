// Home and the offline outbox both need evidence that submit_pwa_dump committed.
function dumpReceipt(data, payload) {
  if (!Number.isSafeInteger(data?.rowid) || data.rowid >= 0 || !Array.isArray(data.routes)) return false;
  const code = value => typeof value === "string" && /^[A-Z]{1,3}[1-9][0-9]*$/.test(value);
  if (!data.routes.every(r => r?.action === "route" && typeof r.code === "string" && /^D[1-9][0-9]*$/.test(r.code) && typeof r.owner === "string"
      && r.owner.trim() && (!payload.owner || r.owner === payload.owner))) return false;
  if (data.status === "routed") return data.routes.length > 0;
  // Auto routing may instead save a question asking which team to use.
  return data.status === "needs_clarify" && !payload.owner && data.route_method === "clarify"
    && (code(data.clarify_code) || (Array.isArray(data.confirm_required) &&
        data.confirm_required.some(r => r?.action === "confirm_reply" && code(r.code))));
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

// Before replacing the stored text, detach any retry that belonged to it.
function checkHomeDraft(text) {
  if (localStorage.getItem(DRAFT_KEY)?.trim() !== text.trim()) localStorage.removeItem(HOME_RETRY);
}

function restoreHomeOwner(session) {
  const saved = savedHomeAttempt();
  if (!saved || saved.session !== session || !saved.ownerUserSet || !document.getElementById("dumpInput")?.value) return;
  selectedDumpOwner = saved.owner;
  dumpOwnerUserSet = true;
  syncComposer();
}

function homeDumpAttempt(payload, files, generation) {
  const body = JSON.stringify(payload), session = confirmedSession();
  const previous = homeAttempt;
  if (previous && previous.generation === generation && previous.session === session && previous.body === body
      && previous.files.length === files.length && files.every((f, i) => {
        const old = previous.files[i];
        return f.name === old.name && f.mime === old.mime && f.data_b64 === old.data_b64;
      })) return previous;
  homeAttempt = { body, files, generation, session, key: makeIdempotencyKey(), first: null };
  return homeAttempt;
}

async function homeFingerprint(attempt) {
  const bytes = new TextEncoder().encode(JSON.stringify([attempt.body, attempt.files.map(f => [f.name, f.mime, f.data_b64])]));
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, "0")).join("");
}

function bindHomeAttempt(attempt, draft, payload, offline) {
  try {
    const saved = savedHomeAttempt();
    const sameText = localStorage.getItem(DRAFT_KEY)?.trim() === draft.rawText;
    // On plain HTTP Web Crypto may be unavailable. Only the exact stored
    // text and destination can then be recovered, never a file or link.
    const plain = !attempt.files.length && !payload.links;
    const same = attempt.digest ? attempt.digest === saved?.digest :
      sameText && plain && saved?.plain && saved.target === payload.owner;
    if (same && saved.session === attempt.session && attempt.first === null) {
      attempt.key = saved.key;
      attempt.first = saved.first;
    }
    if (offline || (!plain && !attempt.digest) || !sameText) return;
    attempt.first ??= Date.now();
    const { key, first, session, digest } = attempt;
    const { owner, ownerUserSet } = draft;
    localStorage.setItem(HOME_RETRY, JSON.stringify({ key, first, session, digest, owner, ownerUserSet, plain, target: payload.owner }));
  } catch (_) {} // Private browsing may allow this page only.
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
    if (row.payload.context_ref) return restoreContextDump(row.payload);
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
function prepareDumpReplay(row) {
  if (row.status === "sending" && !row.dispatch_session) return false;
  row.dispatch_session ||= globalThis.confirmedSession?.();
  if (row.status === "queued" && row.first_dispatch_at === null) row.first_dispatch_at = Date.now();
  else row.first_dispatch_at ??= row.created_at;
  return true;
}

// Use the original team-bound dock so the context stays visible through review
// and the ordinary contextual Send carries the same reference.
function restoreContextDump({ owner, context_ref, text, links = [] }) {
  const ref = _ctxClean(context_ref);
  if (!ref || !_ctxOwners().includes(owner)) return toast("Original context or team unavailable.");
  const st = { owner, ref, bound: true }, key = _ctxKey(st), files = ctxFiles.get(key);
  if (ctxComposer || _ctxDraft(st) || ctxRecovered.has(key) || files?.reading ||
      files?.links.length || files?.attachments.length) return toast("Clear the current context draft first.");
  openSystemPage(false, "", "live");
  if (!openContextComposer(ref, { owner, bound: true, starters: [] })) return;
  const restored = ctxComposer;
  restored.own = true;
  restored.files.links.push(...links);
  setComposerText(restored.dock.querySelector("textarea"), text);
  _ctxSaveDraft(restored);
  restored.renderFiles();
  toast("Draft restored for review. Nothing sent.");
}
