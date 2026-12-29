// 1-click setup / fix rows (content only, zero chrome when healthy).
//
//   Empty slot  → one calm row: what it unlocks + `Ask <System> to set up` (offline: `Copy prompt`).
//   Warn / crit → one calm `Audit & propose fix` button (offline: `Copy fix prompt`).
//
// One pipe, same as Herdr: the prompt text comes only from SteerCore's allowlisted registry
// (SETUP_PROMPTS by slug, or auditFixPrompt with one slug-validated id, never payload text) and goes
// to the System team through POST /api/dump (owner = the System id) with the 12s Undo bar. Buttons
// carry kind / id in data-* attributes only. The per-key guard is released the moment the POST
// settles, before the non-blocking state refresh.

const FIX_ID_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const FIX_KINDS = ["setup", "tile", "routine", "needs"];
const fixCopyKeys = new Set();
const fixState = Object.create(null); // key -> "busy" | "sent" | "copied"

function _fixCore(name) {
  const c = typeof window !== "undefined" ? window.SteerCore : null;
  return c && typeof c[name] === "function" ? c[name] : null;
}

/** The fixed registry prompt for (kind, id), or "" for anything that does not validate. */
function fixPromptFor(kind, id) {
  if (typeof kind !== "string" || !FIX_KINDS.includes(kind) || typeof id !== "string" || !FIX_ID_RE.test(id)) return "";
  if (kind === "needs" && id === "all") {
    const model = _fixCore("needsYouModel");
    const prompt = _fixCore("auditAllNeedsPrompt");
    return model && prompt && typeof lastSystemData !== "undefined" ? prompt(model(lastSystemData).allIds) : "";
  }
  const fn = _fixCore(kind === "setup" ? "setupPrompt" : "auditFixPrompt");
  const text = fn ? (kind === "setup" ? fn(id) : fn(kind, id)) : "";
  return typeof text === "string" ? text : "";
}

function _fixOffline() {
  if (typeof isDeviceOffline === "function" && isDeviceOffline()) return true;
  return typeof offlineModeActive !== "undefined" && offlineModeActive === true;
}

/** { owner, label } for the System team (or the only workspace); null offline or with no team. */
function fixTarget() {
  if (_fixOffline()) return null;
  const list = typeof chipWorkspaces === "function" ? chipWorkspaces() : [];
  const sys = typeof systemOwnerPwa === "function" ? systemOwnerPwa() : "";
  const owner = sys || (list.length === 1 ? String(list[0].id || "") : "");
  return owner ? { owner, label: typeof ownerName === "function" ? ownerName(owner) : owner } : null;
}

function _fixLabel(kind, key) {
  const st = fixState[key];
  if (st === "busy") return "Sending…";
  if (st === "sent") return "Sent ✓";
  if (st === "copied") return "Copied ✓";
  const target = fixCopyKeys.has(key) ? null : fixTarget();
  if (kind === "needs") return target ? `Audit ${window.SteerCore.needsItemName(key.slice(6))}` : "Copy audit prompt";
  if (kind === "setup") return target ? `Ask ${target.label} to set up` : "Copy prompt";
  return target ? "Audit & propose fix" : "Copy fix prompt";
}

/** One fix / setup button, or "" when the (kind, id) pair is not in the registry. */
function fixButtonHtml(kind, id, { label = "" } = {}) {
  if (!fixPromptFor(kind, id)) return "";
  const key = `${kind}:${id}`;
  const mark = fixTarget() && typeof SYSTEM_MARK_SVG === "string" ? SYSTEM_MARK_SVG : "";
  return `<button class="fix-btn" type="button" data-fix-kind="${kind}" data-fix-id="${id}"${fixState[key] === "busy" ? " disabled" : ""}
      onclick="runFixPrompt(event, this.dataset.fixKind, this.dataset.fixId)" onkeydown="event.stopPropagation()">${mark}<span>${esc(fixState[key] || fixCopyKeys.has(key) || !fixTarget() ? _fixLabel(kind, key) : label || _fixLabel(kind, key))}</span></button>`;
}

/** Empty-state setup row: what it unlocks + the button ("" for an unregistered slug). The slot's own words are
 *  a second button that raises the contextual composer ({ kind: "setup", id: slug }) for a question first. */
function setupRowHtml(slug) {
  const labels = typeof window !== "undefined" && window.SteerCore ? window.SteerCore.SETUP_LABELS : null;
  const btn = fixButtonHtml("setup", slug);
  if (!btn || !labels || !Object.prototype.hasOwnProperty.call(labels, slug)) return "";
  const target = fixTarget();
  const ask = target ? `<button class="fix-text is-ctx" type="button" data-ctx-kind="setup" data-ctx-id="${slug}" data-ctx-label="${esc(`${labels[slug]} · none yet`)}"
      aria-label="${esc(`Ask ${target.label} about ${labels[slug]}`)}">${esc(labels[slug])}</button>` : `<span class="fix-text">${esc(labels[slug])}</span>`;
  return `<div class="fix-row" data-fix-row="${slug}">${ask}${btn}</div>`;
}

function _fixRerender() {
  if (typeof renderSystemPage === "function" && typeof lastSystemData !== "undefined" && lastSystemData) renderSystemPage(lastSystemData);
}

function _fixFlash(key, st) {
  fixState[key] = st;
  _fixRerender();
  setTimeout(() => {
    if (fixState[key] !== st) return;
    delete fixState[key];
    _fixRerender();
  }, 2200);
}

async function _fixCopy(key, text) {
  let ok = false;
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      ok = true;
    }
  } catch (_) {}
  if (ok) _fixFlash(key, "copied");
  else toast("Could not copy the prompt", null, 3500);
  return ok;
}

/** Tap handler: POST the registry prompt to the System team (12s Undo), or copy it offline. */
async function runFixPrompt(ev, kind, id) {
  if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
  const text = fixPromptFor(kind, id);
  if (!text) return false;
  const key = `${kind}:${id}`;
  const target = fixCopyKeys.has(key) ? null : fixTarget();
  if (!target) return _fixCopy(key, text);
  if (fixState[key] === "busy") return false;
  fixState[key] = "busy";
  _fixRerender();
  let data = null;
  let failure = null;
  try {
    data = await postDump({ text, owner: target.owner, delay_seconds: UNDO_WINDOW_SECONDS }, []);
  } catch (e) {
    failure = e || new Error("send failed");
  }
  // Release the in-flight guard as soon as the POST settles, before any refresh.
  delete fixState[key];
  if (failure || (data && data.status === "held")) {
    if (kind === "needs") fixCopyKeys.add(key);
    const offline = failure && typeof isFetchNetworkError === "function" && isFetchNetworkError(failure);
    await _fixCopy(key, text);
    toast(offline ? `Offline. Prompt copied for ${target.label}` : `Couldn't ask ${target.label} · prompt copied`, null, 4000);
    return false;
  }
  const codes = Array.isArray(data && data.undo_codes) ? data.undo_codes.filter(Boolean) : [];
  const token = String((data && data.undo_token) || "");
  if (codes.length && token && typeof showUndoToast === "function") {
    showUndoToast(`Asked ${target.label} ✓`, () => undoServerDump(codes, token, null), UNDO_WINDOW_MS);
  } else {
    toast(`Asked ${target.label} ✓`);
  }
  _fixFlash(key, "sent");
  if (typeof loadState === "function") loadState(true);
  return true;
}
