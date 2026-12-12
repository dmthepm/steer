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

// Keep one unconfirmed submission in this page only. The payload includes the chosen
// recipient and links. Files are immutable once read. Never persist a second draft.
let homeAttempt = null;
function homeDumpAttempt(payload, files, generation) {
  const body = JSON.stringify(payload);
  const previous = homeAttempt;
  if (previous && previous.generation === generation && previous.body === body
      && previous.files.length === files.length && files.every((f, i) => {
        const old = previous.files[i];
        return f.name === old.name && f.mime === old.mime && f.data_b64 === old.data_b64;
      })) return previous;
  homeAttempt = { body, files, generation, key: makeIdempotencyKey(), first: null };
  return homeAttempt;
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
    const draft = row.restore_draft || {
      rawText: row.payload.text, owner: row.payload.owner, links: row.payload.links,
    };
    if (!restoreHomeDraft(draft)) return toast("Clear the current draft first.");
    // Keep the review row until the operator chooses Discard.
    toast("Draft restored for review. Nothing sent.");
  };
  return button;
}

// Legacy rows have no first_dispatch_at. Their creation date is the earliest
// possible attempt. Only a new, explicitly unsent row may start its clock now.
function prepareDumpReplay(row) {
  if (row.status === "queued" && row.first_dispatch_at === null) row.first_dispatch_at = Date.now();
  else row.first_dispatch_at ??= row.created_at;
}
