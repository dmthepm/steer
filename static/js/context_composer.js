// Contextual composer: shared pill, in-memory files, text drafts; sends via /api/dump (context_ref, Undo).
const CTX_DRAFT_PREFIX = "steer_ctx_draft:";
const CTX_MAX = 4000;
const CTX_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
let ctxComposer = null; // { ref, owner, label, level, starters, dock, page }
const ctxBusy = new Set();
const ctxFiles = new Map();
// Undo-recovered text, in memory only, per team + context: { text, gen }. A dock showing it (st.own) saves here.
const ctxRecovered = new Map();
const _ctxGen = () => typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;

function _ctxCore(name) {
  const c = typeof window !== "undefined" ? window.SteerCore : null;
  return c && typeof c[name] === "function" ? c[name] : null;
}

function _ctxClean(ref) {
  const fn = _ctxCore("cleanContextRef");
  return fn && ref ? fn({ kind: ref.kind, id: ref.id }) : null;
}

function _ctxOwners() {
  const ids = (typeof chipWorkspaces === "function" ? chipWorkspaces() : [])
    .map(w => String((w && w.id) || "")).filter(id => CTX_OWNER_RE.test(id));
  return typeof systemFirst === "function" ? systemFirst(ids) : ids;
}

/** The System team, else a lone workspace; "" with no team. */
function ctxSystemOwner() {
  const sys = typeof systemOwnerPwa === "function" ? systemOwnerPwa() : "";
  const all = _ctxOwners();
  return sys || (all.length === 1 ? all[0] : "");
}

/** The System team's (or lone workspace's) name for "Ask <label>" triggers. */
function ctxAskLabel() {
  const owner = ctxSystemOwner();
  return owner ? _ctxOwnerLabel(owner) : "System";
}

function _ctxOwnerLabel(owner) {
  return typeof ownerName === "function" ? ownerName(owner) : owner;
}

function _ctxDraftKey(ref, owner = "") {
  const fn = _ctxCore("contextDraftKey");
  const key = fn ? fn(ref) : "";
  return key ? CTX_DRAFT_PREFIX + owner + key : "";
}

const _ctxKey = s => `${s.owner}:${_ctxDraftKey(s.ref)}`; // files, links, recovered text: per team + context
const _ctxStore = s => _ctxDraftKey(s.ref, s.bound ? `${s.owner}:` : "");

function _ctxSaveDraft(st = ctxComposer) {
  const ta = st?.dock?.querySelector("textarea"), key = st && _ctxStore(st);
  if (!ta || !key) return;
  const text = ta.value.trim() ? ta.value.slice(0, CTX_MAX) : "";
  if (st.own) text ? ctxRecovered.set(_ctxKey(st), { text, gen: _ctxGen() }) : ctxRecovered.delete(_ctxKey(st));
  else try { text ? sessionStorage.setItem(key, text) : sessionStorage.removeItem(key); } catch (_) {}
}

function _ctxDraft(s) {
  const key = _ctxStore(s);
  try { return key ? String(sessionStorage.getItem(key) || "") : ""; } catch (_) { return ""; }
}

function _ctxDropDraft(s) {
  const key = _ctxStore(s);
  try { if (key) sessionStorage.removeItem(key); } catch (_) {}
}

// Opening text: this team's recovered text (st.own), else the context draft.
function _ctxOpenText(st) {
  const r = ctxRecovered.get(_ctxKey(st));
  st.own = Boolean(r && r.gen === _ctxGen());
  return st.own ? r.text : _ctxDraft(st);
}

/** The page the dock lives in: Card Detail over System over the Routine Inspector's parent. */
function _ctxTopPage() {
  for (const id of ["detailPage", "sysPage"]) {
    const p = document.getElementById(id);
    if (p && p.classList.contains("open")) return p;
  }
  return null;
}

function _ctxStarters(st) {
  if (Array.isArray(st.starters)) return st.starters;
  const fn = _ctxCore("contextStarters");
  return fn ? fn(st.ref.kind, st.ref.id, st.level) : [];
}

function _ctxReviewChipsHtml(st) {
  const fn = _ctxCore("reviewProviderChips");
  const svg = _ctxCore("providerMarkSvg");
  return (fn ? fn(st.review.provider) : []).map(c => `<button class="qsteer-chip ctx-model${c.isDefault ? " is-default" : ""}" type="button"
      data-ctx-review="${esc(c.provider)}"${c.title ? ` title="${esc(c.title)}"` : ""} onmousedown="event.preventDefault()">${c.mark && svg ? svg(c.mark) : ""}${esc(c.label)}</button>`).join("");
}

function _ctxChipsHtml(st) {
  if (st.review) return _ctxReviewChipsHtml(st);
  return _ctxStarters(st).slice(0, 3).map((c, i) => `<button class="qsteer-chip${c.fill ? " is-fill" : ""}" type="button" data-ctx-starter="${i}" onmousedown="event.preventDefault()">${esc(c.label)}</button>`).join("");
}

function _ctxTargetHtml(owner) {
  const lbl = _ctxOwnerLabel(owner);
  const chip = typeof ownerChipHtml === "function" ? ownerChipHtml(owner, "ctx-target-name") : `<span class="ctx-target-name">${esc(lbl)}</span>`;
  const many = _ctxOwners().length > 1;
  return `<button class="ctx-target" type="button" data-ctx-target aria-label="${esc(`Send to ${lbl}${many ? ". Tap to change" : ""}`)}">${chip}</button>`;
}

function _ctxRegionLabel(st) {
  return `Ask ${_ctxOwnerLabel(st.owner)} about ${st.label}`;
}

function _ctxPlaceholder(st) {
  return st.review ? "Add a note (optional)…" : `Tell ${_ctxOwnerLabel(st.owner)}…`;
}

function _ctxDockHtml(st) {
  const owner = _ctxOwnerLabel(st.owner);
  const chips = _ctxChipsHtml(st);
  return `<form class="composer-dock ctx-dock${st.review ? " is-review" : ""}" role="region" aria-label="${esc(_ctxRegionLabel(st))}" autocomplete="off">
      <div class="ctx-grab" aria-hidden="true"><span></span></div>
      <div class="qsteer-row ctx-chips"${chips ? "" : " hidden"}>${chips}</div>
      ${composerPillHtml({ id: "ctxInput", sendId: "ctxSend", max: CTX_MAX, label: `Message for ${owner} about ${st.label}`,
        files: { inputId: "ctxFileInput", barId: "ctxAttachBar" },
        placeholder: _ctxPlaceholder(st), sendLabel: `Send to ${owner}`, targets: _ctxTargetHtml(st.owner), ctx: { label: st.label, removable: true } })}
      <span class="ctx-live" role="status" aria-live="polite"></span>
    </form>`;
}

function _ctxAnnounce(st) {
  const live = st.dock.querySelector(".ctx-live");
  if (live) live.textContent = `Composer open · ${st.label}`;
}

function _ctxFocusPill(st) {
  const pill = st.dock.querySelector(".ctx-pill");
  if (pill) try { pill.focus({ preventScroll: true }); } catch (_) {}
}

/** Swap the open dock's context in place: text, focus and keyboard state stay. */
function _ctxRepaint(st) {
  const d = st.dock;
  const chips = d.querySelector(".ctx-chips");
  if (chips) {
    chips.innerHTML = _ctxChipsHtml(st);
    chips.hidden = !chips.innerHTML;
  }
  const lbl = d.querySelector(".ctx-pill-label");
  if (lbl) lbl.textContent = st.label;
  const tgt = d.querySelector("[data-ctx-target]");
  if (tgt) tgt.outerHTML = _ctxTargetHtml(st.owner);
  const owner = _ctxOwnerLabel(st.owner);
  const ta = d.querySelector("textarea");
  d.classList.toggle("is-review", Boolean(st.review));
  if (ta) {
    ta.placeholder = _ctxPlaceholder(st);
    ta.setAttribute("aria-label", `Message for ${owner} about ${st.label}`);
  }
  d.querySelector(".send-circle")?.setAttribute("aria-label", `Send to ${owner}`);
  d.setAttribute("aria-label", _ctxRegionLabel(st));
}

function _ctxBind(dock) {
  dock.addEventListener("submit", submitContextComposer);
  dock.addEventListener("click", ev => {
    const t = ev.target && typeof ev.target.closest === "function" ? ev.target : null;
    if (!t) return;
    if (t.closest("[data-ctx-x]")) { ev.preventDefault(); closeContextComposer(); return; }
    if (t.closest("[data-ctx-target]")) { ev.preventDefault(); cycleContextTarget(); return; }
    const model = t.closest("[data-ctx-review]");
    if (model) { ev.preventDefault(); _ctxReviewSend(model.dataset.ctxReview); return; }
    const chip = t.closest("[data-ctx-starter]");
    if (chip) { ev.preventDefault(); runContextStarter(Number(chip.dataset.ctxStarter)); }
  });
  dock.addEventListener("keydown", ev => {
    if (ev.key !== "Escape" || dock.classList.contains("is-expanded") || document.querySelector("#lightbox.open")) return;
    ev.preventDefault();
    ev.stopPropagation();
    closeContextComposer();
  });
  dock.addEventListener("input", () => _ctxSaveDraft());
  const grab = dock.querySelector(".ctx-grab");
  let y0 = null;
  if (grab) {
    grab.addEventListener("touchstart", e => { y0 = e.touches && e.touches.length === 1 ? e.touches[0].clientY : null; }, { passive: true });
    grab.addEventListener("touchend", e => {
      const t = e.changedTouches && e.changedTouches[0];
      if (y0 !== null && t && t.clientY - y0 > 40) closeContextComposer();
      y0 = null;
    }, { passive: true });
  }
}

/** Raise (or swap) the dock. ref { kind, id } (SteerCore-checked); opts: owner (else System), label, level
 * (ok|warn|crit), starters ([] for none), page (open Detail, else System). True when shown. */
function openContextComposer(rawRef, opts = {}) {
  const ref = _ctxClean(rawRef);
  const page = opts.page || _ctxTopPage();
  if (!ref || !page || typeof composerPillHtml !== "function" || steerReadOnly()) return false;
  const wanted = typeof opts.owner === "string" ? opts.owner : "";  // exact: a retired `Ops` is not today's `ops`
  const bound = !!(opts.prefill || opts.bound), owner = _ctxOwners().includes(wanted) ? wanted : bound ? "" : ctxSystemOwner();
  if (!owner) return bound ? teamGone(wanted) : (toast("No team to ask yet", null, 3000), false);
  const labelFn = _ctxCore("contextRefLabel");
  const label = String(opts.label || (labelFn ? labelFn(ref) : "")).replace(/\s+/g, " ").trim().slice(0, 80);
  const level = ["warn", "crit"].includes(opts.level) ? opts.level : "ok";
  // One dock per screen: a card's reply dock steps aside (draft kept) for the cross-card `>_`.
  if (typeof closeReplyDock === "function") closeReplyDock({ restoreFocus: false });
  const prev = ctxComposer?.dock?.isConnected ? ctxComposer : null;
  if (prev && prev.page !== page) closeContextComposer({ restoreFocus: false });
  const fileKey = _ctxKey({ owner, ref });
  const st = { ref, owner, label, level, starters: Array.isArray(opts.starters) ? opts.starters : null, dock: null, page,
    review: _ctxReview(ref, opts.review), bound, files: ctxFiles.get(fileKey) || { attachments: [], links: [] } };
  ctxFiles.set(fileKey, st.files);
  const live = ctxComposer?.dock?.isConnected ? ctxComposer : null;
  if (live) {
    // Swap in place: attachments/links stay isolated per owner+context.
    st.dock = live.dock;
    st.renderFiles = live.renderFiles;
    const ta = st.dock.querySelector("textarea");
    const keep = live.own || live.bound || st.bound;
    if (keep) _ctxSaveDraft(live);
    if (ta && ta.value.trim() && !keep) _ctxDropDraft(live);
    else if (ta) setComposerText(ta, _ctxOpenText(st));
    ctxComposer = st;
    _ctxRepaint(st);
    st.renderFiles();
  } else {
    const holder = document.createElement("div");
    holder.innerHTML = _ctxDockHtml(st);
    st.dock = holder.firstElementChild;
    const bar = page.querySelector(":scope > .sys-seg-bar");
    if (bar) page.insertBefore(st.dock, bar);
    else page.appendChild(st.dock);
    ctxComposer = st;
    _ctxBind(st.dock);
    st.renderFiles = bindComposerAttachments(st.dock, () => ctxComposer && ctxComposer.files);
    initComposerDock(st.dock, { submit: submitContextComposer, enterSends: true });
    const draft = _ctxOpenText(st);
    if (draft) setComposerText(st.dock.querySelector("textarea"), draft);
    page.classList.add("has-ctx-dock");
  }
  prefillComposer(st, opts);
  // Haptic first: its hidden <label> click would steal the pill's focus.
  if (typeof triggerHaptic === "function") triggerHaptic();
  _ctxFocusPill(st);
  _ctxAnnounce(st);
  syncContextTriggers();
  return true;
}

/** Close the dock (the draft stays per kind:id); `page` limits it to a dock in that page. */
function closeContextComposer({ restoreFocus = true, page = null } = {}) {
  const st = ctxComposer;
  if (!st || (page && st.page !== page)) return;
  _ctxSaveDraft(st);
  ctxComposer = null;
  st.dock?.remove();
  if (st.page) {
    st.page.classList.remove("has-ctx-dock");
    st.page.style?.removeProperty("--dock-h");
  }
  syncContextTriggers();
  if (restoreFocus && st.page && !st.review) {
    const back = _ctxTrigger(st.ref, st.page);
    if (back) try { back.focus({ preventScroll: true }); } catch (_) {}
  }
}

function cycleContextTarget() {
  const st = ctxComposer;
  if (!st || st.review) return;
  const all = _ctxOwners();
  if (all.length < 2) return;
  // Typed text goes along to the next team; a recovered text stays with its own.
  const ta = st.dock.querySelector("textarea"), carry = !st.own && ta?.value.trim();
  if (st.own) _ctxSaveDraft(st);
  st.owner = all[(all.indexOf(st.owner) + 1) % all.length];
  if (!carry) setComposerText(ta, _ctxOpenText(st));
  const fileKey = _ctxKey(st);
  st.files = ctxFiles.get(fileKey) || { attachments: [], links: [] };
  ctxFiles.set(fileKey, st.files);
  _ctxRepaint(st);
  st.renderFiles?.();
  if (typeof triggerHaptic === "function") triggerHaptic();
  const tgt = st.dock.querySelector("[data-ctx-target]");
  if (tgt) try { tgt.focus({ preventScroll: true }); } catch (_) {}
}

function runContextStarter(i) {
  const st = ctxComposer;
  const chip = st ? _ctxStarters(st)[i] : null;
  if (!chip) return;
  const ta = st.dock.querySelector("textarea");
  if (chip.fill) {
    // A fill chip never sends: it appends to the input and opens the keyboard.
    const cur = ta.value.trimEnd();
    setComposerText(ta, (cur ? `${cur} ${chip.fill}` : chip.fill).slice(0, CTX_MAX));
    _ctxSaveDraft(st);
    try { ta.focus({ preventScroll: true }); } catch (_) {}
    try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (_) {}
    return;
  }
  if (typeof chip.send === "string" && chip.send) _ctxSend(chip.send, { fromStarter: true });
}

async function submitContextComposer(ev) {
  if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
  const st = ctxComposer;
  if (st && st.review) return _ctxReviewSend(st.review.provider);
  if (st?.bound) return boundSubmit(st);
  const ta = st && st.dock.querySelector("textarea");
  if (st && st.files) await st.files.pending;
  const text = ta ? ta.value.trim() : "";
  if (ctxComposer === st && (text || st?.files?.attachments.length || st?.files?.links.length)) await _ctxSend(text, { fromStarter: false });
}

async function _ctxSend(text, { fromStarter, raw }) {
  const st = ctxComposer;
  if (!st) return;
  if (boundGone(st)) return;
  const busyKey = `${st.ref.kind}:${st.ref.id}:${fromStarter ? text.slice(0, 40) : "text"}`;
  if (ctxBusy.has(busyKey)) return;
  ctxBusy.add(busyKey);
  const files = st.files || { attachments: [], links: [] };
  const attachments = fromStarter ? [] : files.attachments.slice();
  const links = fromStarter ? [] : files.links.slice();
  const ta = st.dock.querySelector("textarea"), rawText = raw ?? ta?.value ?? "";
  const owner = _ctxOwnerLabel(st.owner);
  const payload = { text, owner: st.owner, delay_seconds: UNDO_WINDOW_SECONDS, context_ref: { kind: st.ref.kind, id: st.ref.id } };
  if (links.length) payload.links = links;
  const sendBtn = st.dock.querySelector(".send-circle");
  const idem = typeof makeIdempotencyKey === "function" ? makeIdempotencyKey() : "";
  const authGen = _ctxGen(), own = st.own, at = { ...st };
  const fileKey = _ctxKey(st);
  const clearIfSame = () => {
    if (fromStarter || ctxFiles.get(fileKey) !== files) return;
    const live = ctxComposer, input = live && _ctxKey(live) === fileKey ? live.dock.querySelector("textarea") : null;
    const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
    const saved = own ? ctxRecovered.get(fileKey)?.text || "" : _ctxDraft(at);
    if ((input ? input.value : saved) !== rawText || !same(files.attachments, attachments) || !same(files.links, links)) return;
    files.attachments.length = files.links.length = 0;
    if (own) ctxRecovered.delete(fileKey);
    else _ctxDropDraft(at);
    if (input) { setComposerText(input, ""); live.renderFiles(); }
  };
  const queue = async () => {
    if (attachments.length) { toast("Files need signal to upload", null, 3800); return; }
    if (typeof queueOfflineAction !== "function") return;
    const queued = await queueOfflineAction({ endpoint: "/api/dump", payload, label: `Note for ${owner}`, expectedAuthGen: authGen, idempotency_key: idem });
    if (!queued) return;
    if (typeof renderOfflineStrip === "function") { offlineModeActive = true; renderOfflineStrip(); }
    clearIfSame();
    toast(`Queued for ${owner} offline`);
  };
  if (sendBtn) sendBtn.disabled = true;
  if (typeof triggerHaptic === "function") triggerHaptic();
  let data = null, failure = null;
  try {
    if (typeof isDeviceOffline === "function" && isDeviceOffline()) failure = new TypeError("offline");
    else data = await postDump(payload, attachments, idem);
  } catch (e) {
    failure = e || new Error("send failed");
  } finally {
    // Release the guard as the POST settles, before any refresh.
    ctxBusy.delete(busyKey);
    if (sendBtn) sendBtn.disabled = false;
  }
  // Signed in anew since sending: show, clear and store nothing.
  if (_ctxGen() !== authGen) return;
  if (failure) return failure.message === "offline" || (typeof isFetchNetworkError === "function" && isFetchNetworkError(failure))
    ? queue() : toast("Error: " + (failure.message || "send failed"), null, 4500);
  if (data?.status === "held") return toast(typeof formatDumpToast === "function" ? formatDumpToast(data) : "Held", null, 6000);
  // Only a known dump result confirms a send (a 200 HTML page parses to {}).
  if (!["routed", "needs_clarify"].includes(data?.status)) return toast("Not confirmed; your note is kept", null, 4500);
  clearIfSame();
  // A confirmed send closes an emptied dock (no file read pending); Undo reopens it.
  const shut = ctxComposer === st && st.owner === payload.owner && ta && !ta.value.trim() && !files.attachments.length && !files.links.length && !files.reading;
  if (shut) closeContextComposer();
  // ...for the exact team, never over a newer dock.
  const reopen = () => shut && !ctxComposer && !(typeof replyDock !== "undefined" && replyDock) && st.page.classList.contains("open")
    && _ctxOwners().includes(st.owner) && openContextComposer(st.ref, st);
  const codes = Array.isArray(data.undo_codes) ? data.undo_codes.filter(Boolean) : [];
  const token = String(data.undo_token || "");
  if (codes.length && token && typeof showUndoToast === "function") {
    // Same sign-in only (undoServerDump drops an answer heard after a change).
    showUndoToast(`Sent to ${owner} ✓`, () => _ctxGen() === authGen && undoServerDump(codes, token, () => {
      if (fromStarter) return reopen();
      const live = ctxComposer, current = ctxFiles.get(fileKey), input = live?.dock.querySelector("textarea");
      const sameLive = live && _ctxKey(live) === fileKey;
      if (_ctxDraft(at) || ctxRecovered.has(fileKey) || current?.attachments.length || current?.links.length
        || (sameLive && input?.value.trim())) return toast("Cancelled; kept newer draft");
      const restored = current || files;
      restored.attachments.push(...attachments);
      restored.links.push(...links);
      ctxFiles.set(fileKey, restored);
      // Recovered text: in memory, for this team's dock only.
      if (rawText.trim()) ctxRecovered.set(fileKey, { text: rawText, gen: authGen });
      if (sameLive) { // its files are `restored`
        live.own = true;
        setComposerText(input, rawText);
        live.renderFiles();
      } else reopen();
    }), UNDO_WINDOW_MS);
  } else {
    toast(`Sent to ${owner} ✓`);
  }
  if (typeof loadState === "function") loadState(true);
}

/** A card review dock's { intent, provider } or null: allowlisted intent, Claude by default. */
function _ctxReview(ref, raw) {
  const intents = (typeof window !== "undefined" && window.SteerCore?.REVIEW_INTENTS) || [];
  if (!raw || !ref || ref.kind !== "card" || !intents.includes(raw.intent)) return null;
  return { intent: raw.intent, provider: ["claude", "codex", "gemini"].includes(raw.provider) ? raw.provider : "claude" };
}

/** A model chip (send circle: the default) posts the review as a card steer, 6s Undo. */
async function _ctxReviewSend(provider) {
  const st = ctxComposer;
  if (!st || !st.review) return;
  if (st.files) await st.files.pending;
  if (ctxComposer !== st) return;
  const key = `review:${st.ref.id}`;
  if (ctxBusy.has(key)) return;
  ctxBusy.add(key);
  const ta = st.dock.querySelector("textarea");
  const note = ta ? ta.value.trim().slice(0, CTX_MAX) : "";
  const attachments = st.files?.attachments.splice(0) || [];
  const links = st.files?.links.splice(0) || [];
  const { intent } = st.review, code = st.ref.id;
  if (ta) setComposerText(ta, "");
  _ctxDropDraft(st);
  closeContextComposer({ restoreFocus: false });
  try {
    await decide(code, "steer", note, attachments, links, { intent, target_provider: provider });
  } finally {
    ctxBusy.delete(key);
  }
}

const refineBusy = new Set();

/** Refine… on a review's Undo bar: undo, reopen the card, raise its model-chip dock; one per card. */
async function refineReviewDecision(code, item, decisionId, intent, provider) {
  if (!code || refineBusy.has(code)) return false;
  refineBusy.add(code);
  try {
    const undone = await undoServerDecision(code, item, decisionId, null);
    if (!undone || !(await openArchivedCard(code, null, item?.owner))) return false;
    const core = window.SteerCore;
    const word = core?.intentMeta ? core.intentMeta(intent).word : "Review";
    return openContextComposer({ kind: "card", id: code }, {
      owner: item?.owner, label: `${code} · ${word}`, starters: [], review: { intent, provider },
    });
  } finally {
    refineBusy.delete(code);
  }
}

function showDecisionUndo(code, item, data, restoreDraft, summary, extra = {}) {
  const core = typeof window !== "undefined" ? window.SteerCore : null;
  const intent = String(extra?.intent || "");
  const decId = data?.decision_id || null;
  const prov = String(data?.target_provider || extra?.target_provider || "");
  const team = item && typeof ownerName === "function" ? ownerName(item.owner) : "";
  const copy = (core?.intentUndoSummary ? core.intentUndoSummary(intent, { provider: prov, team }) : "") || summary;
  const opts = { glyph: intent === "decision" ? "" : intent };
  if (core?.REVIEW_INTENTS?.includes(intent) && typeof refineReviewDecision === "function") {
    opts.label = "Refine…";
    opts.onAction = () => refineReviewDecision(code, item, decId, intent, prov);
  }
  return showUndoToast(copy, () => undoServerDecision(code, item, decId, restoreDraft), UNDO_WINDOW_MS, "Undo", opts);
}

function _ctxTrigger(ref, root = document) {
  if (!ref || !root || typeof root.querySelector !== "function") return null;
  return root.querySelector(`[data-ctx-kind="${CSS.escape(ref.kind)}"][data-ctx-id="${CSS.escape(ref.id)}"]`);
}

/** Pressed state on the open dock's trigger; its live label refreshes the pill. */
function syncContextTriggers() {
  if (typeof document === "undefined" || typeof document.querySelectorAll !== "function") return;
  for (const el of document.querySelectorAll(".is-ctx-on")) el.classList.remove("is-ctx-on");
  const st = ctxComposer;
  if (!st || st.review || !st.dock?.isConnected) return;
  const el = _ctxTrigger(st.ref, st.page);
  if (!el) return;
  el.classList.add("is-ctx-on");
  const fresh = String(el.dataset.ctxLabel || "").replace(/\s+/g, " ").trim().slice(0, 80);
  if (fresh && fresh !== st.label) {
    st.label = fresh;
    const lbl = st.dock.querySelector(".ctx-pill-label");
    if (lbl) lbl.textContent = fresh;
    st.dock.setAttribute("aria-label", _ctxRegionLabel(st));
  }
}

/** The quiet `>_` in Card Detail's nav: business cards only, when a System team exists. */
function navSystemButtonHtml(item) {
  const sys = typeof systemOwnerPwa === "function" ? systemOwnerPwa() : "";
  const code = String(item?.code || "");
  if (!sys || _ctxOwners().length < 2 || !item || item.owner === sys) return "";
  if (!_ctxClean({ kind: "card", id: code })) return "";
  const label = `${code} · ${_ctxOwnerLabel(item.owner)}`;
  return `<button class="nav-sys" type="button" data-ctx-kind="card" data-ctx-id="${esc(code)}" data-ctx-owner="${esc(sys)}" data-ctx-label="${esc(label)}"
      aria-label="${esc(`Ask ${_ctxOwnerLabel(sys)} about ${code}`)}" title="${esc(`Ask ${_ctxOwnerLabel(sys)}`)}"><span aria-hidden="true">&gt;_</span></button>`;
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("click", ev => {
    const t = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-ctx-kind][data-ctx-id]") : null;
    if (!t || t.closest(".composer-dock")) return;
    const page = t.closest(".detail-page.open");
    if (!page) return;
    ev.preventDefault();
    const d = t.dataset;
    openContextComposer({ kind: d.ctxKind, id: d.ctxId }, {
      owner: d.ctxOwner, label: d.ctxLabel, level: d.ctxLevel, page, prefill: d.ctxPrefill, link: d.ctxLink,
      starters: d.ctxKind === "card" || d.ctxPrefill ? [] : undefined,
    });
  });
}
