// Tap anything: one contextual bottom composer.
//
// A tap on a live thing that needs judgment (a Live vitals row, a Needs you alert, an empty setup slot,
// a team's Ask…, a stuck message's Ask System…, the Detail nav's >_) raises ONE .composer-dock.ctx-dock
// at the bottom of the open .detail-page, with that thing pinned as `↳ <label> ×`. It is the same pill
// as Home (composerPillHtml + initComposerDock), so the keyboard lift needs no new code.
//
//   - It rises WITHOUT the keyboard: focus goes to the context pill (tabindex=-1), never the textarea.
//   - A 2nd trigger swaps the context in place and keeps typed text; one dock per screen, ever.
//   - Drafts are kept per kind:id in sessionStorage; Esc, a swipe down on the grab bar, or × closes it.
//   - A plain starter chip sends its registry prompt (6s Undo); a chip ending in "…" only fills the input.
//   - Sends go through POST /api/dump with { owner, context_ref: { kind, id } }. The label is display-only:
//     the server re-validates the ref and writes its own "Re: …" line.
//
// Triggers carry data-ctx-kind / data-ctx-id (+ optional data-ctx-owner / -label / -level) and are wired
// by one delegated listener: no inline onclick with dynamic text.

const CTX_DRAFT_PREFIX = "steer_ctx_draft:";
const CTX_MAX = 4000;
const CTX_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
let ctxComposer = null; // { ref, owner, label, level, starters, dock, page }
const ctxBusy = new Set();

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
    .map(w => String((w && w.id) || "").toLowerCase()).filter(id => CTX_OWNER_RE.test(id));
  return typeof systemFirst === "function" ? systemFirst(ids) : ids;
}

/** The System team, or the only workspace on a 1-workspace install; "" with no team. */
function ctxSystemOwner() {
  const sys = typeof systemOwnerPwa === "function" ? systemOwnerPwa() : "";
  const all = _ctxOwners();
  return sys || (all.length === 1 ? all[0] : "");
}

/** "Ask <System label>": the System team's own name (or the only workspace's) for trigger labels. */
function ctxAskLabel() {
  const owner = ctxSystemOwner();
  return owner ? _ctxOwnerLabel(owner) : "System";
}

function _ctxOwnerLabel(owner) {
  return typeof ownerName === "function" ? ownerName(owner) : owner;
}

function _ctxDraftKey(ref) {
  const fn = _ctxCore("contextDraftKey");
  const key = fn ? fn(ref) : "";
  return key ? CTX_DRAFT_PREFIX + key : "";
}

function _ctxSaveDraft(st = ctxComposer) {
  const ta = st && st.dock && st.dock.querySelector("textarea");
  const key = st && _ctxDraftKey(st.ref);
  if (!ta || !key) return;
  try {
    if (ta.value.trim()) sessionStorage.setItem(key, ta.value.slice(0, CTX_MAX));
    else sessionStorage.removeItem(key);
  } catch (_) {}
}

function _ctxDraft(ref) {
  const key = _ctxDraftKey(ref);
  try { return key ? String(sessionStorage.getItem(key) || "") : ""; } catch (_) { return ""; }
}

function _ctxDropDraft(ref) {
  const key = _ctxDraftKey(ref);
  try { if (key) sessionStorage.removeItem(key); } catch (_) {}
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

// Refine… on a 2nd opinion / Stress-test: four send chips, Claude | Codex | Gemini | All 3 (default outlined).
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

/** Swap the context of the open dock in place: text, focus and keyboard state stay as they are. */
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
  const send = d.querySelector(".send-circle");
  if (send) send.setAttribute("aria-label", `Send to ${owner}`);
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

/**
 * Raise (or swap) the contextual composer. `ref` is { kind, id } (validated by SteerCore); opts: owner (target
 * team; System by default), label (display only), level ("ok" | "warn" | "crit"), starters (override the
 * registry, e.g. [] for none), page (defaults to the open Detail, else System). Returns true when shown.
 */
function openContextComposer(rawRef, opts = {}) {
  const ref = _ctxClean(rawRef);
  const page = opts.page || _ctxTopPage();
  if (!ref || !page || typeof composerPillHtml !== "function") return false;
  const wanted = String(opts.owner || "").toLowerCase();
  const owner = _ctxOwners().includes(wanted) ? wanted : ctxSystemOwner();
  if (!owner) {
    toast("No team to ask yet", null, 3000);
    return false;
  }
  const labelFn = _ctxCore("contextRefLabel");
  const label = String(opts.label || (labelFn ? labelFn(ref) : "")).replace(/\s+/g, " ").trim().slice(0, 80);
  const level = ["warn", "crit"].includes(opts.level) ? opts.level : "ok";
  // One dock per screen: a card's reply dock steps aside (its draft is kept) for the cross-card `>_`.
  if (typeof closeReplyDock === "function") closeReplyDock({ restoreFocus: false });
  const prev = ctxComposer && ctxComposer.dock && ctxComposer.dock.isConnected ? ctxComposer : null;
  if (prev && prev.page !== page) closeContextComposer({ restoreFocus: false });
  const st = { ref, owner, label, level, starters: Array.isArray(opts.starters) ? opts.starters : null, dock: null, page,
    review: _ctxReview(ref, opts.review) };
  const live = ctxComposer && ctxComposer.dock && ctxComposer.dock.isConnected ? ctxComposer : null;
  if (live) {
    // Swap in place: typed text moves with the dock, so the old context's draft is retired.
    st.dock = live.dock;
    const ta = st.dock.querySelector("textarea");
    if (ta && ta.value.trim()) _ctxDropDraft(live.ref);
    else if (ta) setComposerText(ta, _ctxDraft(ref));
    ctxComposer = st;
    _ctxRepaint(st);
  } else {
    const holder = document.createElement("div");
    holder.innerHTML = _ctxDockHtml(st);
    st.dock = holder.firstElementChild;
    const bar = page.querySelector(":scope > .sys-seg-bar");
    if (bar) page.insertBefore(st.dock, bar);
    else page.appendChild(st.dock);
    ctxComposer = st;
    _ctxBind(st.dock);
    initComposerDock(st.dock, { submit: submitContextComposer, enterSends: true });
    const draft = _ctxDraft(ref);
    if (draft) setComposerText(st.dock.querySelector("textarea"), draft);
    page.classList.add("has-ctx-dock");
  }
  // Haptic first: it clicks a hidden <label>, which would otherwise take focus from the pill.
  if (typeof triggerHaptic === "function") triggerHaptic();
  _ctxFocusPill(st);
  _ctxAnnounce(st);
  syncContextTriggers();
  return true;
}

/** Close the dock (the draft stays per kind:id). `page` limits the close to a dock inside that page. */
function closeContextComposer({ restoreFocus = true, page = null } = {}) {
  const st = ctxComposer;
  if (!st || (page && st.page !== page)) return;
  _ctxSaveDraft(st);
  ctxComposer = null;
  if (st.dock) st.dock.remove();
  if (st.page) {
    st.page.classList.remove("has-ctx-dock");
    if (st.page.style) st.page.style.removeProperty("--dock-h");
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
  st.owner = all[(all.indexOf(st.owner) + 1) % all.length];
  _ctxRepaint(st);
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
    // A fill chip never sends: it seeds the input (after any text already there) and opens the keyboard.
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
  const ta = st && st.dock.querySelector("textarea");
  const text = ta ? ta.value.trim() : "";
  if (text) await _ctxSend(text, { fromStarter: false });
}

async function _ctxSend(text, { fromStarter }) {
  const st = ctxComposer;
  if (!st) return;
  const busyKey = `${st.ref.kind}:${st.ref.id}:${fromStarter ? text.slice(0, 40) : "text"}`;
  if (ctxBusy.has(busyKey)) return;
  ctxBusy.add(busyKey);
  const owner = _ctxOwnerLabel(st.owner);
  const payload = { text, owner: st.owner, delay_seconds: UNDO_WINDOW_SECONDS, context_ref: { kind: st.ref.kind, id: st.ref.id } };
  const ta = st.dock.querySelector("textarea");
  const sendBtn = st.dock.querySelector(".send-circle");
  const idem = typeof makeIdempotencyKey === "function" ? makeIdempotencyKey() : "";
  const authGen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  const clearIfSame = () => {
    if (fromStarter || ctxComposer !== st || !ta.isConnected) return;
    setComposerText(ta, "");
    _ctxDropDraft(st.ref);
  };
  const queue = async () => {
    if (typeof queueOfflineAction !== "function") return;
    const queued = await queueOfflineAction({ endpoint: "/api/dump", payload, label: `Note for ${owner}`, expectedAuthGen: authGen, idempotency_key: idem });
    if (!queued) return;
    if (typeof renderOfflineStrip === "function") { offlineModeActive = true; renderOfflineStrip(); }
    clearIfSame();
    toast(`Queued for ${owner} offline`);
  };
  if (sendBtn) sendBtn.disabled = true;
  if (typeof triggerHaptic === "function") triggerHaptic();
  let data = null;
  let failure = null;
  try {
    if (typeof isDeviceOffline === "function" && isDeviceOffline()) failure = new TypeError("offline");
    else data = await postDump(payload, [], idem);
  } catch (e) {
    failure = e || new Error("send failed");
  } finally {
    // Release the per-key guard the moment the POST settles, before any refresh.
    ctxBusy.delete(busyKey);
    if (sendBtn) sendBtn.disabled = false;
  }
  if (failure) {
    if (failure.message === "offline" || (typeof isFetchNetworkError === "function" && isFetchNetworkError(failure))) await queue();
    else toast("Error: " + (failure.message || "send failed"), null, 4500);
    return;
  }
  if (data && data.status === "held") {
    toast(typeof formatDumpToast === "function" ? formatDumpToast(data) : "Held", null, 6000);
    return;
  }
  clearIfSame();
  const codes = Array.isArray(data && data.undo_codes) ? data.undo_codes.filter(Boolean) : [];
  const token = String((data && data.undo_token) || "");
  if (codes.length && token && typeof showUndoToast === "function") {
    showUndoToast(`Sent to ${owner} ✓`, () => undoServerDump(codes, token, null), UNDO_WINDOW_MS);
  } else {
    toast(`Sent to ${owner} ✓`);
  }
  if (typeof loadState === "function") loadState(true);
}

/** A review dock's { intent, provider } for a card ref, or null: allowlisted intent, provider defaults to Claude. */
function _ctxReview(ref, raw) {
  const intents = (typeof window !== "undefined" && window.SteerCore && window.SteerCore.REVIEW_INTENTS) || [];
  if (!raw || !ref || ref.kind !== "card" || !intents.includes(raw.intent)) return null;
  return { intent: raw.intent, provider: ["claude", "codex", "gemini"].includes(raw.provider) ? raw.provider : "claude" };
}

/** A model chip (or the send circle, with the default) posts the review as a steer on the card, with 6s Undo. */
async function _ctxReviewSend(provider) {
  const st = ctxComposer;
  if (!st || !st.review) return;
  const key = `review:${st.ref.id}`;
  if (ctxBusy.has(key)) return;
  ctxBusy.add(key);
  const ta = st.dock.querySelector("textarea");
  const note = ta ? ta.value.trim().slice(0, CTX_MAX) : "";
  const { intent } = st.review;
  const code = st.ref.id;
  if (ta) setComposerText(ta, "");
  _ctxDropDraft(st.ref);
  closeContextComposer({ restoreFocus: false });
  try {
    await decide(code, "steer", note, [], [], { intent, target_provider: provider });
  } finally {
    ctxBusy.delete(key);
  }
}

const refineBusy = new Set();

/**
 * Refine… on a review's Undo bar: undo first (nothing is delivered), then reopen the card and raise its
 * composer with "↳ <CODE> · 2nd opinion" and the four model chips. Guarded per card until it settles.
 */
async function refineReviewDecision(code, item, decisionId, intent, provider) {
  if (!code || refineBusy.has(code)) return false;
  refineBusy.add(code);
  try {
    const undone = await undoServerDecision(code, item, decisionId, null);
    if (!undone || !(await openArchivedCard(code))) return false;
    const core = window.SteerCore;
    const word = core && core.intentMeta ? core.intentMeta(intent).word : "Review";
    return openContextComposer({ kind: "card", id: code }, {
      owner: item && item.owner, label: `${code} · ${word}`, starters: [], review: { intent, provider },
    });
  } finally {
    refineBusy.delete(code);
  }
}

/* A decide tap's Undo bar leads with its intent shape. A 2nd opinion / Stress-test reads "2nd opinion from
 * Claude…" and adds Refine…: it undoes first (so nothing is delivered), then raises the card's composer with
 * Claude | Codex | Gemini | All 3. */
function showDecisionUndo(code, item, data, restoreDraft, summary, extra = {}) {
  const core = typeof window !== "undefined" ? window.SteerCore : null;
  const intent = String((extra && extra.intent) || "");
  const decId = (data && data.decision_id) || null;
  const prov = String((data && data.target_provider) || (extra && extra.target_provider) || "");
  const team = item && typeof ownerName === "function" ? ownerName(item.owner) : "";
  const copy = (core && core.intentUndoSummary ? core.intentUndoSummary(intent, { provider: prov, team }) : "") || summary;
  const opts = { glyph: intent === "decision" ? "" : intent };
  if (core && core.REVIEW_INTENTS && core.REVIEW_INTENTS.includes(intent) && typeof refineReviewDecision === "function") {
    opts.label = "Refine…";
    opts.onAction = () => refineReviewDecision(code, item, decId, intent, prov);
  }
  return showUndoToast(copy, () => undoServerDecision(code, item, decId, restoreDraft), UNDO_WINDOW_MS, "Undo", opts);
}

function _ctxTrigger(ref, root = document) {
  if (!ref || !root || typeof root.querySelector !== "function") return null;
  return root.querySelector(`[data-ctx-kind="${CSS.escape(ref.kind)}"][data-ctx-id="${CSS.escape(ref.id)}"]`);
}

/** Pressed state on the trigger that owns the open dock; its live label (e.g. "Swap 41%") refreshes the pill. */
function syncContextTriggers() {
  if (typeof document === "undefined" || typeof document.querySelectorAll !== "function") return;
  for (const el of document.querySelectorAll(".is-ctx-on")) el.classList.remove("is-ctx-on");
  const st = ctxComposer;
  if (!st || st.review || !st.dock || !st.dock.isConnected) return;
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

/** The quiet `>_` in Card Detail's nav: business cards only, and only when a System team exists. */
function navSystemButtonHtml(item) {
  const sys = typeof systemOwnerPwa === "function" ? systemOwnerPwa() : "";
  const code = String((item && item.code) || "");
  if (!sys || _ctxOwners().length < 2 || !item || String(item.owner || "").toLowerCase() === sys) return "";
  if (!_ctxClean({ kind: "card", id: code })) return "";
  const label = `${code} · ${_ctxOwnerLabel(item.owner)}`;
  return `<button class="nav-sys" type="button" data-ctx-kind="card" data-ctx-id="${esc(code)}" data-ctx-owner="${esc(sys)}" data-ctx-label="${esc(label)}"
      aria-label="${esc(`Ask ${_ctxOwnerLabel(sys)} about ${code}`)}" title="${esc(`Ask ${_ctxOwnerLabel(sys)}`)}"><span aria-hidden="true">&gt;_</span></button>`;
}

// One delegated listener for every trigger. A button inside a trigger row stops propagation itself.
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("click", ev => {
    const t = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-ctx-kind][data-ctx-id]") : null;
    if (!t || t.closest(".composer-dock")) return;
    const page = t.closest(".detail-page.open");
    if (!page) return;
    ev.preventDefault();
    const d = t.dataset;
    openContextComposer({ kind: d.ctxKind, id: d.ctxId }, {
      owner: d.ctxOwner, label: d.ctxLabel, level: d.ctxLevel, page,
      starters: d.ctxKind === "card" ? [] : undefined,
    });
  });
}
