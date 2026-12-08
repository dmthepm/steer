/* ---- Durable Instant Commit + Server-Side 6s Undo + Haptic + Burst ---- */
const inFlightCodes = new Set();

const WAITING_AUTO_CLOSE_AWAY_MS = 300000;
let lastHiddenAtMs = null;

function markAppHidden() {
  if (lastHiddenAtMs === null) {
    lastHiddenAtMs = Date.now();
  }
}

// HS228: after 5+ minutes away, reopen on calm Home instead of a stale Activity view.
function maybeResetWaitingDrawerOnResume(forceIfUnknown = false) {
  const hiddenAt = lastHiddenAtMs;
  lastHiddenAtMs = null;
  if (typeof isActivityPageOpen !== "function" || !isActivityPageOpen()) return;
  if (hiddenAt === null) {
    if (forceIfUnknown) _hideActivityPage();
    _syncBodyOverflow();
    return;
  }
  const elapsed = Date.now() - hiddenAt;
  if (!Number.isFinite(elapsed) || elapsed < 0 || elapsed >= WAITING_AUTO_CLOSE_AWAY_MS) {
    _hideActivityPage();
    _syncBodyOverflow();
  }
}

async function handleForegroundResume({ persisted = false } = {}) {
  const resumeEpoch = viewEpoch;
  maybeResetWaitingDrawerOnResume(persisted);
  hideLiveBanner();
  reportPresence(true);
  if (typeof drainOfflineOutbox === "function" && !isDeviceOffline()) {
    drainOfflineOutbox().catch(() => {});
  }
  const pendingCode = await consumePendingNotificationNav();
  if (pendingCode) {
    if (resumeEpoch !== viewEpoch) return;
    await focusCard(pendingCode);
    return;
  }
  loadState(false);
}

async function undoServerDecision(code, savedItem, decisionId = null, restoreDraft = null) {
  try {
    const res = await fetch("/api/undo", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ code, decision_id: decisionId })
    });
    const rawText = await res.text();
    let data = {};
    try { data = JSON.parse(rawText); } catch (_) {}
    if (res.status === 409) {
      toast("Already sent — too late to undo");
      await loadState(true);
      return;
    }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (restoreDraft) {
      if (Array.isArray(restoreDraft.attachments) && restoreDraft.attachments.length) {
        steerAttachments[code] = restoreDraft.attachments.slice();
      }
      if (Array.isArray(restoreDraft.links) && restoreDraft.links.length) {
        steerLinks[code] = restoreDraft.links.slice();
      }
    }
    toast("Undone");
    await loadState(true);
    if (restoreDraft && (restoreDraft.note || (restoreDraft.links && restoreDraft.links.length) || (restoreDraft.attachments && restoreDraft.attachments.length))) {
      const box = document.getElementById("steer-box-" + code);
      const inp = document.getElementById("steer-in-" + code);
      if (box) box.classList.add("open");
      if (inp && restoreDraft.note) inp.value = restoreDraft.note;
      if (typeof renderSteerAttachments === "function") renderSteerAttachments(code);
      if (inp && typeof inp.focus === "function") inp.focus();
    }
  } catch (e) {
    toast("Could not undo: " + e.message);
    await loadState(true);
  }
}

async function undoServerDump(codes, undoToken, restoreDraft = null) {
  const list = Array.isArray(codes) ? codes.filter(Boolean) : (codes ? [codes] : []);
  if (!list.length) return;
  try {
    const res = await fetch("/api/dump/undo", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ codes: list, undo_token: String(undoToken || "") })
    });
    const rawText = await res.text();
    let data = {};
    try { data = JSON.parse(rawText); } catch (_) {}
    if (res.status === 409) {
      toast("Already sent — too late to undo");
      await loadState(true);
      return;
    }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (restoreDraft) {
      const inp = document.getElementById("dumpInput");
      if (inp && restoreDraft.rawText) inp.value = restoreDraft.rawText;
      if (restoreDraft.owner !== undefined) selectedDumpOwner = restoreDraft.owner;
      if (Array.isArray(restoreDraft.attachments)) dumpAttachments = restoreDraft.attachments.slice();
      if (Array.isArray(restoreDraft.links)) dumpLinks = restoreDraft.links.slice();
      if (typeof renderDumpAttachments === "function") renderDumpAttachments();
      if (typeof syncComposer === "function") syncComposer();
      if (inp && typeof inp.focus === "function") inp.focus();
    }
    toast("Thought cancelled");
    await loadState(true);
  } catch (e) {
    toast("Could not undo: " + e.message);
    await loadState(true);
  }
}

async function decide(code, decision, note = "", attachments = [], links = []) {
  triggerHaptic();
  if (lastTapPos) spawnBurst(lastTapPos.x, lastTapPos.y);
  clearShownNotification(code);
  const item = (activeDetailItem && activeDetailItem.code === code ? activeDetailItem : null)
    || allItems.find(i => i.code === code)
    || (Array.isArray(parkedActionItems) ? parkedActionItems.find(i => i.code === code) : null)
    || snoozedItems.find(i => i.code === code)
    || null;
  closeDetail();
  inFlightCodes.add(code);
  allItems = allItems.filter(i => i.code !== code);
  if (Array.isArray(parkedActionItems)) parkedActionItems = parkedActionItems.filter(i => i.code !== code);
  newlyArrivedCodes.delete(code);
  renderFilters();
  renderDeck();
  if (typeof renderParkedActionsDrawer === "function") renderParkedActionsDrawer();
  const attPayload = Array.isArray(attachments)
    ? attachments.map(a => ({ name: a.name, mime: a.mime, data_b64: a.data_b64 }))
    : [];
  const hasAtts = attPayload.length > 0;
  const linkPayload = Array.isArray(links) ? links.slice() : [];
  const restoreDraft = (decision === "steer" || decision === "note")
    ? { note: String(note || ""), attachments: Array.isArray(attachments) ? attachments.slice() : [], links: linkPayload.slice() }
    : null;
  const summary = formatDecisionUndoSummary(decision, note, {
    attachmentCount: attPayload.length,
    linkCount: linkPayload.length,
  });

  const bodyObj = { code, decision, note, delay_seconds: UNDO_WINDOW_SECONDS };
  if (item && Number.isInteger(Number(item.revision_count)) && Number(item.revision_count) >= 1) {
    bodyObj.expected_revision = Number(item.revision_count);
  }
  if (hasAtts) bodyObj.attachments = attPayload;
  if (linkPayload.length) bodyObj.links = linkPayload;

  const restoreCardLocal = () => {
    if (hasAtts) steerAttachments[code] = attachments.slice();
    if (linkPayload.length) steerLinks[code] = linkPayload.slice();
    if (item && !allItems.some(i => i.code === code)) {
      allItems.unshift(item);
      renderFilters();
      renderDeck();
    }
    if (restoreDraft && (restoreDraft.note || (restoreDraft.links && restoreDraft.links.length))) {
      const box = document.getElementById("steer-box-" + code);
      const inp = document.getElementById("steer-in-" + code);
      if (box) box.classList.add("open");
      if (inp && restoreDraft.note) inp.value = restoreDraft.note;
      if (typeof renderSteerAttachments === "function") renderSteerAttachments(code);
    }
  };

  const reqAuthGen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  const idempotencyKey = typeof makeIdempotencyKey === "function" ? makeIdempotencyKey() : "";
  const enqueueOfflineDecide = async () => {
    inFlightCodes.delete(code);
    if (typeof getOfflineAuthGeneration === "function" && reqAuthGen !== getOfflineAuthGeneration()) {
      return;
    }
    if (hasAtts) {
      restoreCardLocal();
      toast("Photos need signal to upload — text thoughts queue offline", null, 3800);
      return;
    }
    const queued = await queueOfflineAction({
      endpoint: "/api/decide",
      payload: bodyObj,
      label: summary,
      card_code: code,
      restore_draft: restoreDraft,
      expectedAuthGen: reqAuthGen,
      idempotency_key: idempotencyKey,
    });
    if (!queued) return;
    offlineModeActive = true;
    renderOfflineStrip();
    showUndoToast(`${summary} · queued offline`, async () => {
      const removed = await cancelOfflineOutboxEntry(queued.id);
      if (removed) {
        restoreCardLocal();
        toast("Removed from offline queue");
      } else {
        toast("Already syncing");
      }
    }, UNDO_WINDOW_MS);
  };

  if (typeof isDeviceOffline === "function" && isDeviceOffline()) {
    await enqueueOfflineDecide();
    return;
  }

  try {
    // Persist immediately in SQLite (<10ms) with a 6s delivery delay so Undo is 100% durable across iOS app switches
    const reqHeaders = { "Content-Type": "application/json" };
    if (idempotencyKey) reqHeaders["X-Idempotency-Key"] = idempotencyKey;
    const fetchOpts = {
      method: "POST",
      headers: reqHeaders,
      body: JSON.stringify(bodyObj),
    };
    if (!hasAtts) fetchOpts.keepalive = true;
    const res = await fetch("/api/decide", fetchOpts);
    if (res.status === 401) {
      inFlightCodes.delete(code);
      if (typeof purgeOfflineDataOnAuthFailure === "function") await purgeOfflineDataOnAuthFailure();
      restoreCardLocal();
      toast("Session expired — please sign in again");
      return;
    }
    const rawText = await res.text();
    let data = {};
    try { data = JSON.parse(rawText); } catch (_) {}
    if (res.status === 409) {
      inFlightCodes.delete(code);
      const draftKey = (data.folded_into && CARD_CODE_RE.test(String(data.folded_into).toUpperCase()))
        ? String(data.folded_into).toUpperCase() : code;
      if (hasAtts) steerAttachments[draftKey] = attachments.slice();
      if (linkPayload.length) steerLinks[draftKey] = linkPayload.slice();
      if (item && !data.folded_into && !allItems.some(i => i.code === code)) {
        allItems.unshift(item);
        renderFilters();
        renderDeck();
      }
      toast(data.error || "Card updated — refreshed with latest details");
      await loadState(true);
      return;
    }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    inFlightCodes.delete(code);
    showUndoToast(summary, () => undoServerDecision(code, item, data.decision_id || null, restoreDraft), UNDO_WINDOW_MS);
    await loadState(true);
  } catch (e) {
    if (typeof isFetchNetworkError === "function" && isFetchNetworkError(e)) {
      await enqueueOfflineDecide();
      return;
    }
    inFlightCodes.delete(code);
    restoreCardLocal();
    toast("Error: " + e.message);
  }
}

/* ---- Live New-Card Banner ---- */
let liveBannerTimer = null;
let liveBannerCodes = [];

function hideLiveBanner() {
  const el = document.getElementById("liveBanner");
  if (liveBannerTimer) { clearTimeout(liveBannerTimer); liveBannerTimer = null; }
  liveBannerCodes = [];
  if (el) el.classList.remove("show");
}

function showLiveBanner(newItems) {
  const el = document.getElementById("liveBanner");
  const txt = document.getElementById("liveBannerText");
  if (!newItems.length) { hideLiveBanner(); return; }
  // Skip the floating pill if the user is already at the top of the main feed viewing the matching owner
  const inOverlay = !!activeDetailCode || document.getElementById("sysPage").classList.contains("open")
    || (typeof isActivityPageOpen === "function" && isActivityPageOpen());
  const ownerHidden = activeOwner !== "all" && newItems.every(i => i.owner !== activeOwner);
  const scrolledDown = window.scrollY > 140;
  if (!inOverlay && !ownerHidden && !scrolledDown) return;

  liveBannerCodes = newItems.map(i => i.code);
  if (newItems.length === 1) {
    txt.textContent = `1 new from ${ownerName(newItems[0].owner)} · View`;
  } else {
    txt.textContent = `${newItems.length} new cards · View`;
  }
  el.classList.add("show");
  if (liveBannerTimer) clearTimeout(liveBannerTimer);
  liveBannerTimer = setTimeout(hideLiveBanner, 4500);
}

function revealNewCards() {
  hideLiveBanner();
  closeDetail();
  closeSystemPage();
  _hideActivityPage();
  _syncBodyOverflow();
  activeOwner = "all";
  sortDir = "newest";
  renderFilters();
  renderDeck();
  window.scrollTo({ top: 0, behavior: "smooth" });
  setTimeout(() => { newlyArrivedCodes.clear(); }, 4500);
}

function formatDumpToast(data, followUp = false) {
  if (!data || data.status === "held") {
    return `Held: looks like a pasted secret — draft kept (edit & resend, or send secrets via ${LOCAL_OWNER} directly)`;
  }
  const owners = [];
  if (Array.isArray(data.routes)) {
    for (const r of data.routes) {
      const own = r && typeof r.owner === "string" ? r.owner.trim().toLowerCase() : "";
      if (own && !owners.includes(own)) owners.push(own);
    }
  }
  if (!owners.length && typeof data.owner === "string" && data.owner.trim()) {
    owners.push(data.owner.trim().toLowerCase());
  }
  const target = owners.length === 1
    ? ownerName(owners[0])
    : (owners.length === 2
      ? `${ownerName(owners[0])} & ${ownerName(owners[1])}`
      : (owners.length > 2 ? `${ownerName(owners[0])} (+${owners.length - 1})` : ""));

  const confirmCodes = [];
  if (Array.isArray(data.confirm_required)) {
    for (const c of data.confirm_required) {
      const code = c && typeof c.code === "string" ? c.code.trim().toUpperCase() : "";
      if (code && !confirmCodes.includes(code)) confirmCodes.push(code);
    }
  }

  const drain = (data.drain && typeof data.drain === "object") ? data.drain : null;
  const atts = Array.isArray(data.attachment_deliveries) ? data.attachment_deliveries : [];
  const hasPendingAtt = atts.some(a => a && a.status !== "notified");
  const hasDeferredOrUncertain = Boolean(
    hasPendingAtt
    || (drain && ((drain.deferred || 0) > 0 || (drain.held || 0) > 0 || (drain.uncertain || 0) > 0))
  );
  const verb = hasDeferredOrUncertain
    ? (followUp ? "Queued follow-up for" : "Queued for")
    : (followUp ? "Routed follow-up to" : "Routed to");

  if (data.status === "needs_clarify") {
    if (target && confirmCodes.length) {
      return `${verb} ${target} — confirm ${confirmCodes.join(", ")} on card`;
    }
    if (target) {
      return `${verb} ${target} — part needs a team`;
    }
    if (confirmCodes.length) {
      return `Saved unrouted — confirm ${confirmCodes.join(", ")} on card`;
    }
    return "Saved unrouted — no team selected";
  }
  if (target) return `${verb} ${target}`;
  if (Array.isArray(data.routes) && data.routes.length) return `Routed (${data.routes.length})`;
  return "Saved unrouted — no team selected";
}

async function postDump(payload, attachments, idempotencyKey = "") {
  const body = JSON.stringify({
    ...payload,
    attachments: attachments.map(({name, mime, data_b64}) => ({name, mime, data_b64}))
  });
  if (body.length > 10 * 1024 * 1024) throw new Error("Upload too large (max 10 MB total)");
  const headers = { "Content-Type": "application/json" };
  if (idempotencyKey) headers["X-Idempotency-Key"] = idempotencyKey;
  const res = await fetch("/api/dump", {
    method: "POST",
    headers,
    body
  });
  const raw = await res.text();
  let data = {};
  try { data = JSON.parse(raw); } catch (_) {}
  if (!res.ok) {
    if (res.status === 413) throw new Error("Upload too large (max 10 MB total)");
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

const _cancelledFollowUpDrafts = Object.create(null);

function getCancelledFollowUpDrafts(code) {
  const list = _cancelledFollowUpDrafts[code];
  return Array.isArray(list) ? list.slice() : [];
}

function _pushCancelledFollowUpDraft(code, draft) {
  if (!Array.isArray(_cancelledFollowUpDrafts[code])) _cancelledFollowUpDrafts[code] = [];
  _cancelledFollowUpDrafts[code].push(draft);
}

function _restoreStashedFollowUpDraft(liveForm, itemCode, idx) {
  const list = _cancelledFollowUpDrafts[itemCode];
  if (!Array.isArray(list) || idx < 0 || idx >= list.length) return { ok: false, reason: "missing" };
  const state = liveForm && liveForm._followUpState;
  if (!state || state.code !== itemCode) return { ok: false, reason: "inactive" };
  if (state.isOccupied()) {
    toast("Clear or send your current draft before restoring", null, 3200);
    return { ok: false, reason: "occupied" };
  }
  const [draft] = list.splice(idx, 1);
  if (!list.length) delete _cancelledFollowUpDrafts[itemCode];
  state.loadDraft(draft);
  if (typeof state.renderStashed === "function") state.renderStashed();
  return { ok: true, draft };
}

function _discardStashedFollowUpDraft(liveForm, itemCode, idx) {
  const list = _cancelledFollowUpDrafts[itemCode];
  if (!Array.isArray(list) || idx < 0 || idx >= list.length) return false;
  list.splice(idx, 1);
  if (!list.length) delete _cancelledFollowUpDrafts[itemCode];
  const state = liveForm && liveForm._followUpState;
  if (state && state.code === itemCode && typeof state.renderStashed === "function") state.renderStashed();
  return true;
}

function _applyFollowUpUndoInPlace(liveForm, itemCode, cancelledDraft, removedCodes, doc) {
  const root = doc || (typeof document !== "undefined" ? document : null);
  if (root && typeof root.querySelectorAll === "function" && Array.isArray(removedCodes)) {
    const codeSet = new Set(removedCodes.map(c => String(c || "").toUpperCase()));
    root.querySelectorAll("[data-thread-code]").forEach(el => {
      const c = String((el.dataset && el.dataset.threadCode) || (el.getAttribute && el.getAttribute("data-thread-code")) || "").toUpperCase();
      if (codeSet.has(c) && typeof el.remove === "function") el.remove();
    });
  }
  const safeCancelled = {
    text: String((cancelledDraft && cancelledDraft.text) || ""),
    attachments: ((cancelledDraft && cancelledDraft.attachments) || []).slice(),
    links: ((cancelledDraft && cancelledDraft.links) || []).slice(),
  };
  const state = liveForm && liveForm._followUpState;
  if (state && state.code === itemCode) {
    if (!state.isOccupied()) {
      state.loadDraft(safeCancelled);
      if (typeof state.renderStashed === "function") state.renderStashed();
      return { restoredInPlace: true, preservedNewer: false, stashedCancelled: false };
    }
    _pushCancelledFollowUpDraft(itemCode, safeCancelled);
    if (typeof state.renderStashed === "function") state.renderStashed();
    return { restoredInPlace: false, preservedNewer: true, stashedCancelled: true };
  }
  _pushCancelledFollowUpDraft(itemCode, safeCancelled);
  return { restoredInPlace: false, preservedNewer: false, stashedCancelled: true };
}

function bindFollowUpComposer(item) {
  const form = document.getElementById("detailFollowUp");
  const textarea = document.getElementById("followUpText");
  const attach = document.getElementById("followUpAttach");
  const files = document.getElementById("followUpFiles");
  const bar = document.getElementById("followUpAttachments");
  const stashedBar = document.getElementById("followUpStashed");
  const send = document.getElementById("followUpSend");
  const box = document.getElementById("followUpBox");
  const attachments = [];
  const links = [];
  let busy = false;
  function isOccupied() {
    return Boolean(busy || textarea.value.trim().length > 0 || attachments.length > 0 || links.length > 0);
  }
  function renderStashed() {
    if (!stashedBar) return;
    const list = getCancelledFollowUpDrafts(item.code);
    if (!list.length) {
      stashedBar.innerHTML = "";
      stashedBar.hidden = true;
      return;
    }
    stashedBar.hidden = false;
    stashedBar.innerHTML = list.map((d, idx) => {
      const extras = [];
      if (d.attachments.length) extras.push(`${d.attachments.length} file${d.attachments.length === 1 ? "" : "s"}`);
      if (d.links.length) extras.push(`${d.links.length} link${d.links.length === 1 ? "" : "s"}`);
      const snippet = d.text ? (d.text.length > 36 ? d.text.slice(0, 36) + "…" : d.text) : "";
      const summary = [snippet ? `“${snippet}”` : "", extras.join(", ")].filter(Boolean).join(" · ") || "Cancelled draft";
      return `<div class="fu-stashed-item">
        <span class="fu-stashed-txt">Cancelled: ${esc(summary)}</span>
        <span class="fu-stashed-acts">
          <button class="fu-stashed-btn" type="button" data-stashed-restore="${idx}">Restore</button>
          <button class="fu-stashed-btn is-discard" type="button" data-stashed-discard="${idx}">Discard</button>
        </span>
      </div>`;
    }).join("");
  }
  if (stashedBar) {
    stashedBar.addEventListener("click", ev => {
      const restoreBtn = ev.target && ev.target.closest ? ev.target.closest("[data-stashed-restore]") : null;
      if (restoreBtn) {
        _restoreStashedFollowUpDraft(form, item.code, Number(restoreBtn.dataset.stashedRestore));
        return;
      }
      const discardBtn = ev.target && ev.target.closest ? ev.target.closest("[data-stashed-discard]") : null;
      if (discardBtn) {
        _discardStashedFollowUpDraft(form, item.code, Number(discardBtn.dataset.stashedDiscard));
      }
    });
  }
  function loadDraft(draft) {
    textarea.value = String((draft && draft.text) || "");
    attachments.length = 0;
    links.length = 0;
    if (draft && Array.isArray(draft.attachments)) attachments.push(...draft.attachments);
    if (draft && Array.isArray(draft.links)) links.push(...draft.links);
    renderAttachments();
    sync();
    if (typeof textarea.focus === "function") textarea.focus();
  }
  form._followUpState = {
    code: item.code,
    isOccupied,
    getDraft: () => ({ text: textarea.value, attachments: attachments.slice(), links: links.slice() }),
    loadDraft,
    renderStashed,
  };
  function resize() {
    // Grow from one compact row like #dumpInput, capped so the thread stays in view.
    const vh = (window.visualViewport && window.visualViewport.height) || window.innerHeight || 700;
    const maxH = Math.min(240, Math.max(96, Math.round(vh * 0.4)));
    textarea.style.height = "auto";
    textarea.style.height = Math.min(maxH, Math.max(34, textarea.scrollHeight || 0)) + "px";
  }
  function sync() {
    const hasContent = textarea.value.trim().length > 0 || attachments.length > 0 || links.length > 0;
    attach.disabled = busy;
    send.disabled = busy || !hasContent;
    send.classList.toggle("ready", hasContent && !busy);
    resize();
  }
  function renderAttachments() {
    bar.innerHTML = attachmentChipsHtml(attachments);
    bar.classList.toggle("has-files", attachments.length > 0 || links.length > 0);
    bindAttachmentBar(bar, attachments, idx => {
      if (busy) return;
      attachments.splice(idx, 1);
      renderAttachments();
      sync();
    });
    appendLinkChips(bar, links, idx => {
      if (busy) return;
      links.splice(idx, 1);
      renderAttachments();
      sync();
    });
  }
  async function submit() {
    if (send.disabled) return;
    const epoch = viewEpoch;
    busy = true;
    textarea.disabled = true;
    sync();
    triggerHaptic();
    try {
      const draftText = textarea.value.trim();
      const draftAtts = attachments.slice();
      const draftLinks = links.slice();
      const payload = { owner: item.owner, parent_code: item.code, text: draftText, delay_seconds: UNDO_WINDOW_SECONDS };
      if (links.length) payload.links = links.slice();
      const data = await postDump(payload, attachments);
      if (data && data.status === "held") {
        toast(formatDumpToast(data, true), null, 6000);
        return;
      }
      textarea.value = "";
      attachments.length = 0;
      links.length = 0;
      renderAttachments();
      const fuCodes = Array.isArray(data.undo_codes) && data.undo_codes.length
        ? data.undo_codes.filter(Boolean)
        : (Array.isArray(data.routes)
          ? data.routes.filter(r => r && r.action === "route" && r.code).map(r => r.code)
          : []);
      const fuToken = String(data.undo_token || "");
      if (fuCodes.length && fuToken) {
        const fuSummary = data.status === "routed" ? formatDumpUndoSummary(data, true) : formatDumpToast(data, true);
        showUndoToast(fuSummary, async () => {
          try {
            const ures = await fetch("/api/dump/undo", {
              method: "POST",
              headers: {"Content-Type": "application/json"},
              body: JSON.stringify({ codes: fuCodes, undo_token: fuToken }),
            });
            const utxt = await ures.text();
            let udata = {};
            try { udata = JSON.parse(utxt); } catch (_) {}
            if (ures.status === 409) {
              toast("Already sent — too late to undo");
              await loadState(true).catch(() => {});
              return;
            }
            if (!ures.ok) throw new Error(udata.error || `HTTP ${ures.status}`);
            const liveForm = activeDetailCode === item.code ? document.getElementById("detailFollowUp") : null;
            const outcome = _applyFollowUpUndoInPlace(
              liveForm,
              item.code,
              { text: draftText, attachments: draftAtts, links: draftLinks },
              fuCodes,
              document,
            );
            toast(outcome.preservedNewer ? "Follow-up cancelled — kept newer draft" : "Follow-up cancelled");
            await loadState(true).catch(() => {});
          } catch (ue) {
            toast("Could not undo: " + ue.message);
            await loadState(true).catch(() => {});
          }
        }, UNDO_WINDOW_MS);
      } else {
        toast(formatDumpToast(data, true));
      }
      if (epoch === viewEpoch && data.status === "routed") {
        const reopened = await openArchivedCard(item.code, epoch);
        if (reopened && viewEpoch === epoch + 1) {
          document.getElementById("threadTitle")?.scrollIntoView({block: "nearest"});
        }
      }
      await loadState(true).catch(() => {});
    } catch (e) {
      toast("Error: " + e.message, null, 4500);
    } finally {
      busy = false;
      textarea.disabled = false;
      sync();
    }
  }
  textarea.addEventListener("input", e => {
    if (!busy && typeof promoteInlinePastedLinks === "function" && promoteInlinePastedLinks(textarea, links, e)) {
      renderAttachments();
    }
    sync();
  });
  bindSubmitShortcut(textarea, submit);
  form.addEventListener("submit", event => {
    event.preventDefault();
    submit();
  });
  async function addFiles(list) {
    if (busy || !list || !list.length) return;
    busy = true;
    sync();
    try {
      await readDumpFiles(list, attachments);
      renderAttachments();
    } finally {
      busy = false;
      sync();
    }
  }
  attach.onclick = () => files.click();
  files.onchange = async () => {
    try {
      await addFiles(files.files);
    } finally {
      files.value = "";
    }
  };
  // Pasted screenshots attach through the same pipeline as the + picker (matches #dumpInput).
  textarea.addEventListener("paste", e => {
    const cd = e.clipboardData;
    if (!cd) return;
    const pasted = [];
    if (cd.files && cd.files.length) {
      for (const f of cd.files) pasted.push(f);
    } else if (cd.items) {
      for (const it of cd.items) {
        if (it.kind === "file") {
          const f = it.getAsFile();
          if (f) pasted.push(f);
        }
      }
    }
    if (pasted.length) {
      e.preventDefault();
      return addFiles(pasted);
    }
    if (!busy && interceptLinkPaste(e, links)) {
      renderAttachments();
      sync();
    }
  });
  if (box) {
    box.addEventListener("dragover", e => { e.preventDefault(); box.classList.add("drag-over"); });
    box.addEventListener("dragleave", () => box.classList.remove("drag-over"));
    box.addEventListener("drop", e => {
      e.preventDefault();
      box.classList.remove("drag-over");
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
    });
  }
  renderStashed();
  sync();
}

function bindFixResend(item) {
  const btn = document.getElementById("fixResendBtn");
  const form = document.getElementById("fixResendConfirm");
  const note = document.getElementById("fixResendNote");
  const send = document.getElementById("fixResendSend");
  if (!btn || !form || !note || !send) return;
  btn.onclick = () => {
    const open = form.hidden;
    form.hidden = !open;
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    triggerHaptic();
    if (open) note.focus();
  };
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (send.disabled) return;
    send.disabled = true;
    note.disabled = true;
    triggerHaptic();
    try {
      const res = await fetch("/api/card/fix-resend", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ code: item.code, note: note.value.trim().slice(0, 500) })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      const team = ownerName(item.owner);
      if (data.already_flagged) {
        toast(`Already flagged to ${team}`);
      } else {
        toast(data.tools_notified === false ? "Flagged to Tools" : `Flagged to ${team} + Tools`);
      }
      closeDetail();
      await loadState(true).catch(() => {});
    } catch (e) {
      send.disabled = false;
      note.disabled = false;
      toast("Flag error: " + e.message, null, 4500);
    }
  });
}

async function submitDump() {
  const inp = document.getElementById("dumpInput");
  const rawText = inp.value.trim();
  const hasAttached = dumpAttachments.length > 0 || dumpLinks.length > 0;
  if (!rawText && !hasAttached) return;
  if (hasAttached && !hasExplicitDumpOwner(rawText)) {
    const qtags = document.getElementById("dumpQuickTags");
    if (qtags) {
      qtags.classList.add("needs-owner");
      setTimeout(() => qtags.classList.remove("needs-owner"), 1800);
    }
    triggerHaptic();
    toast("Tap a team above before sending attachments", null, 3800);
    return;
  }
  // Link-only sends leave the body to the server ("Attached link ENG-214 · comment").
  const fallbackText = !rawText && dumpAttachments.length
    ? `Attached ${[...dumpAttachments.map(a => a.name), ...dumpLinks.map(u => linkChipInfo(u).label)].join(", ")}`
    : rawText;
  const text = selectedDumpOwner && !getExplicitOwnerPrefixRe().test(fallbackText)
    ? `${selectedDumpOwner}: ${fallbackText}`
    : fallbackText;
  const draftSnapshot = {
    rawText,
    owner: selectedDumpOwner,
    links: dumpLinks.slice(),
    attachments: dumpAttachments.slice(),
  };
  const payload = { text, delay_seconds: UNDO_WINDOW_SECONDS };
  if (selectedDumpOwner) payload.owner = selectedDumpOwner;
  if (dumpLinks.length) payload.links = dumpLinks.slice();
  const btn = document.getElementById("dumpBtn");
  const clearComposer = () => {
    inp.value = "";
    dumpAttachments = [];
    dumpLinks = [];
    selectedDumpOwner = null;
    renderDumpAttachments();
    if (composerExpanded) toggleComposerExpand(false);
    inp.blur();
    syncComposer();
  };
  const restoreComposerDraft = () => {
    inp.value = draftSnapshot.rawText;
    selectedDumpOwner = draftSnapshot.owner;
    dumpLinks = draftSnapshot.links.slice();
    dumpAttachments = draftSnapshot.attachments.slice();
    renderDumpAttachments();
    syncComposer();
    if (typeof inp.focus === "function") inp.focus();
  };
  const reqAuthGen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  const idempotencyKey = typeof makeIdempotencyKey === "function" ? makeIdempotencyKey() : "";
  const queueOfflineDump = async () => {
    if (typeof getOfflineAuthGeneration === "function" && reqAuthGen !== getOfflineAuthGeneration()) {
      return;
    }
    if (dumpAttachments.length > 0) {
      toast("Photos need signal to upload — text thoughts queue offline", null, 3800);
      return;
    }
    const queued = await queueOfflineAction({
      endpoint: "/api/dump",
      payload,
      label: selectedDumpOwner ? `Thought for ${ownerName(selectedDumpOwner)}` : "Thought queued offline",
      restore_draft: draftSnapshot,
      expectedAuthGen: reqAuthGen,
      idempotency_key: idempotencyKey,
    });
    if (!queued) return;
    offlineModeActive = true;
    renderOfflineStrip();
    clearComposer();
    showUndoToast("Thought queued offline", async () => {
      const removed = await cancelOfflineOutboxEntry(queued.id);
      if (removed) {
        restoreComposerDraft();
        toast("Removed from offline queue");
      } else {
        toast("Already syncing");
      }
    }, UNDO_WINDOW_MS);
  };

  if (typeof isDeviceOffline === "function" && isDeviceOffline()) {
    triggerHaptic();
    await queueOfflineDump();
    return;
  }

  btn.disabled = true;
  triggerHaptic();
  try {
    const data = await postDump(payload, dumpAttachments, idempotencyKey);
    if (data && data.status === "held") {
      toast(formatDumpToast(data), null, 6000);
      return;
    }
    clearComposer();
    const dumpCodes = Array.isArray(data.undo_codes) && data.undo_codes.length
      ? data.undo_codes.filter(Boolean)
      : (Array.isArray(data.routes)
        ? data.routes.filter(r => r && r.action === "route" && r.code).map(r => r.code)
        : []);
    const dumpToken = String(data.undo_token || "");
    if (dumpCodes.length && dumpToken) {
      const dumpSummary = data.status === "routed" ? formatDumpUndoSummary(data, false) : formatDumpToast(data);
      showUndoToast(
        dumpSummary,
        () => undoServerDump(dumpCodes, dumpToken, draftSnapshot),
        UNDO_WINDOW_MS,
      );
    } else {
      toast(formatDumpToast(data));
    }
    await loadState(true);
  } catch (e) {
    if (typeof isFetchNetworkError === "function" && isFetchNetworkError(e)) {
      await queueOfflineDump();
    } else {
      toast("Error: " + e.message, null, 4500);
    }
  } finally {
    btn.disabled = false;
  }
}

async function _applyStatePayload(data, { fromCache = false } = {}) {
  if (data.config && typeof applyClientConfig === "function") applyClientConfig(data.config);
  if (data.appearance && typeof applyAppearanceState === "function") applyAppearanceState(data.appearance);
  ingestBalanceDeck(data.balance_deck);
  businessPulse = data.pulse || [];
  // The quiet strip under the Balance Deck reads today's cleared count during renderDeck().
  if (data.recent_stats && typeof data.recent_stats === "object") recentStatsCache = data.recent_stats;
  if (Array.isArray(data.active_alerts) && typeof setQuietAlerts === "function") setQuietAlerts(data.active_alerts);
  let incoming = (data.items || []).filter(i => !inFlightCodes.has(i.code));
  if (typeof applyOutboxMaskToItems === "function") {
    incoming = applyOutboxMaskToItems(incoming);
  }
  snoozedItems = data.snoozed || [];
  parkedActionItems = (data.parked_actions || []).filter(i => !inFlightCodes.has(i.code));
  // HS228: Working | Later | History panes, the Home pill and header dot paint from the same payload.
  if (typeof renderActivityFromState === "function") renderActivityFromState(data);

  const toastedCodes = fromCache ? [] : await handlePendingInApp(data.pending_in_app || []);
  const toastedSet = new Set(toastedCodes);
  if (!fromCache && knownCodes !== null) {
    const fresh = incoming.filter(i => !knownCodes.has(i.code) && !toastedSet.has(i.code));
    if (fresh.length) {
      fresh.forEach(i => newlyArrivedCodes.add(i.code));
      showLiveBanner(fresh);
    }
  }
  knownCodes = new Set(incoming.map(i => i.code));
  allItems = incoming;
  if (liveBannerCodes.length && !liveBannerCodes.some(c => knownCodes.has(c))) {
    hideLiveBanner();
  }

  if (data.banner) {
    const b = document.getElementById("modeBanner");
    b.textContent = data.banner;
    b.style.display = "block";
  }
  // Don't re-render feed underneath while the user is typing a steer on a card
  const focusedSteer = document.activeElement && document.activeElement.id && document.activeElement.id.startsWith("steer-in-");
  if (!focusedSteer) {
    renderFilters();
    renderDeck();
  }
  if (typeof renderOfflineStrip === "function") renderOfflineStrip();
  if (typeof steerBootReveal === "function") steerBootReveal();
}

async function loadState(silent = false) {
  if (document.hidden && !silent) return;
  const headers = pushEndpoint ? { "X-Steer-Push-Endpoint": pushEndpoint } : {};
  if (balanceDeckRev) headers["X-Steer-Deck-Rev"] = balanceDeckRev;

  const hydrateOffline = async () => {
    offlineModeActive = true;
    if (typeof loadOfflineSnapshot === "function") {
      const snap = await loadOfflineSnapshot();
      if (snap && snap.data) {
        await _applyStatePayload(snap.data, { fromCache: true });
        return;
      }
    }
    if (typeof renderOfflineStrip === "function") renderOfflineStrip();
    if (!silent) toast("Offline — no cached deck yet");
  };

  if (typeof isDeviceOffline === "function" && isDeviceOffline()) {
    await hydrateOffline();
    return;
  }

  const reqAuthGen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  let res;
  try {
    res = await fetch("/api/state", { headers });
  } catch (netErr) {
    if (typeof getOfflineAuthGeneration === "function" && reqAuthGen !== getOfflineAuthGeneration()) return;
    await hydrateOffline();
    return;
  }

  if (res.status === 401) {
    if (typeof purgeOfflineDataOnAuthFailure === "function") {
      await purgeOfflineDataOnAuthFailure();
    }
    if (!silent) toast("Unauthorized — sign in required");
    return;
  }
  if (!res.ok) {
    if (!silent) toast("Offline or unauthorized");
    return;
  }
  const data = await res.json();
  // Fence off delayed pre-401 200 responses so they NEVER repopulate IndexedDB or UI after revocation.
  if (typeof getOfflineAuthGeneration === "function" && reqAuthGen !== getOfflineAuthGeneration()) {
    return;
  }
  if (typeof saveOfflineSnapshot === "function") {
    const saved = await saveOfflineSnapshot(data, reqAuthGen);
    if (saved === false) return;
  }
  await _applyStatePayload(data, { fromCache: false });
  if (
    typeof drainOfflineOutbox === "function" &&
    Array.isArray(offlineOutboxCache) &&
    offlineOutboxCache.some(r => r && r.status === "queued") &&
    !offlineDraining
  ) {
    drainOfflineOutbox().catch(() => {});
  }

}

function b64uToUint8(b64u) {
  const pad = "=".repeat((4 - b64u.length % 4) % 4);
  const bin = atob((b64u + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(bin, c => c.charCodeAt(0));
}

function _pushUi(state) {
  if (typeof setPushUiState === "function") setPushUiState(state);
}

async function initPushUi() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    _pushUi("unsupported");
    return;
  }
  try {
    const reg = await navigator.serviceWorker.register("/sw.js");
    const sub = await reg.pushManager.getSubscription();
    pushEndpoint = sub ? sub.endpoint : "";
    _pushUi(sub ? "on" : "off");
    if (pushEndpoint && document.visibilityState === "visible") {
      reportPresence(true);
    }
  } catch (_) {
    _pushUi("off");
  }
}

// Issue #4: the toggle lives in Settings › Notifications; the header bell is only a nudge while off/failing.
async function togglePush() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    toast("Add Steer to Home Screen to enable iOS push");
    return;
  }
  try {
    const reg = await navigator.serviceWorker.register("/sw.js");
    const existing = await reg.pushManager.getSubscription();
    if (existing) {
      await fetch("/api/push/unsubscribe", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({endpoint: existing.endpoint})
      });
      await existing.unsubscribe();
      pushEndpoint = "";
      _pushUi("off");
      toast("Notifications off");
      return;
    }
    const perm = await Notification.requestPermission();
    if (perm !== "granted") {
      _pushUi("failed");
      toast("Notifications blocked in iOS Settings");
      return;
    }
    const kr = await fetch("/api/push/key");
    if (!kr.ok) throw new Error(`push key HTTP ${kr.status}`);
    const { publicKey } = await kr.json();
    const sub = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: b64uToUint8(publicKey),
    });
    const sj = sub.toJSON();
    const sr = await fetch("/api/push/subscribe", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({endpoint: sj.endpoint, keys: sj.keys})
    });
    if (!sr.ok) throw new Error("subscribe failed");
    pushEndpoint = sj.endpoint || "";
    if (pushEndpoint && document.visibilityState === "visible") reportPresence(true);
    _pushUi("on");
    toast("Push notifications enabled");
  } catch (e) {
    _pushUi("failed");
    toast("Push error: " + e.message);
  }
}

async function openArchivedCard(code, expectedEpoch = null) {
  const reqEpoch = expectedEpoch !== null ? expectedEpoch : ++viewEpoch;
  if (reqEpoch !== viewEpoch) return false;
  userChangedView = true;
  const clean = String(code || "").trim().toUpperCase();
  if (!CARD_CODE_RE.test(clean)) {
    _hideSystemPage(true, true);
    _hideDetailPage();
    _syncBodyOverflow();
    toast("Card not found");
    return false;
  }
  try {
    const res = await fetch("/api/item/" + encodeURIComponent(clean));
    if (reqEpoch !== viewEpoch) return false;
    if (res.status === 401) {
      location.reload();
      return false;
    }
    if (!res.ok) {
      _hideSystemPage(true, true);
      _hideDetailPage();
      _syncBodyOverflow();
      toast(`Card ${clean} is no longer available`);
      return false;
    }
    const item = await res.json();
    if (reqEpoch !== viewEpoch) return false;
    openDetail(item.code, item);
    return true;
  } catch (e) {
    if (reqEpoch !== viewEpoch) return false;
    _hideSystemPage(true, true);
    _syncBodyOverflow();
    toast("Could not load card");
    return false;
  }
}

async function focusCard(rawCode, expectedEpoch = null) {
  const code = String(rawCode || "").trim().toUpperCase();
  if (!CARD_CODE_RE.test(code)) return false;
  const reqEpoch = expectedEpoch !== null ? expectedEpoch : ++viewEpoch;
  if (reqEpoch !== viewEpoch) return false;
  userChangedView = true;
  // Clear persisted System view & dismiss any overlays so notification click ALWAYS lands on the item
  _hideSystemPage(true);
  _syncBodyOverflow();
  closeLightbox();
  closeSnooze();
  if (composerExpanded) toggleComposerExpand(false);
  hideLiveBanner();
  await loadState(true);
  if (reqEpoch !== viewEpoch) return false;
  // 1. Open card -> land on main feed scrolled right to the compact card so A/B/C is 1-tap ready
  if (allItems.some(i => i.code === code)) {
    _hideDetailPage();
    _hideActivityPage();
    _syncBodyOverflow();
    if (activeOwner !== "all") {
      activeOwner = "all";
      renderFilters();
      renderDeck();
    }
    requestAnimationFrame(() => {
      if (reqEpoch !== viewEpoch) return;
      const el = document.getElementById("card-" + code);
      if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        el.classList.add("is-focus-flash");
        setTimeout(() => el.classList.remove("is-focus-flash"), 2800);
      }
    });
    return true;
  }
  // 2. Parked action -> Activity › Later, scrolled to it
  if (Array.isArray(parkedActionItems) && parkedActionItems.some(i => i.code === code)) {
    revealInActivityLater("parked-action-" + code, "actionsSection");
    return true;
  }
  // 3. Snoozed card -> Activity › Later, scrolled to it
  if (snoozedItems.some(i => i.code === code)) {
    revealInActivityLater("snoozed-" + code, "snoozedSection");
    toast("Currently snoozed");
    return true;
  }
  // 3. Already closed / answered / delivered -> durable read-only receipt view from SQLite (or safe missing-item fallback)
  return await openArchivedCard(code, reqEpoch);
}

async function parkActionCard(code, parked) {
  triggerHaptic();
  const prevAll = allItems.slice();
  const prevParked = Array.isArray(parkedActionItems) ? parkedActionItems.slice() : [];
  const item = (activeDetailItem && activeDetailItem.code === code ? activeDetailItem : null)
    || allItems.find(i => i.code === code)
    || prevParked.find(i => i.code === code);
  closeDetail();
  if (item) {
    if (parked) {
      allItems = allItems.filter(i => i.code !== code);
      const parkedCopy = { ...item, parked: true };
      parkedActionItems = [parkedCopy, ...prevParked.filter(i => i.code !== code)];
    } else {
      parkedActionItems = prevParked.filter(i => i.code !== code);
      const activeCopy = { ...item, parked: false };
      if (!allItems.some(i => i.code === code)) allItems = [activeCopy, ...allItems];
    }
    renderFilters();
    renderDeck();
    renderParkedActionsDrawer();
  }
  try {
    const res = await fetch(`/api/item/${encodeURIComponent(code)}/park`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ parked: Boolean(parked) }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (parked) {
      showUndoToast("Saved to My Actions", () => parkActionCard(code, false), UNDO_WINDOW_MS);
    } else {
      toast("Moved back to deck");
    }
    await loadState(true);
  } catch (e) {
    allItems = prevAll;
    parkedActionItems = prevParked;
    renderFilters();
    renderDeck();
    renderParkedActionsDrawer();
    toast("Could not update Action: " + e.message, null, 4000);
  }
}

function groupWaitingByOwnerPwa(waiting) {
  if (window.SteerCore && typeof window.SteerCore.groupWaitingByOwner === "function") {
    return window.SteerCore.groupWaitingByOwner(waiting);
  }
  const groups = [];
  for (const w of waiting || []) {
    const owner = String(w.owner || "").toLowerCase() || "unknown";
    let g = groups.find(x => x.owner === owner);
    if (!g) { g = { owner, items: [] }; groups.push(g); }
    g.items.push(w);
  }
  return groups;
}

function catchupStatePwa(owner) {
  if (window.SteerCore && typeof window.SteerCore.catchupButtonState === "function") {
    return window.SteerCore.catchupButtonState(owner, catchupCooldowns);
  }
  const until = catchupCooldowns[String(owner || "").toLowerCase()];
  const cooling = !!(until && Date.parse(until) > Date.now());
  return { cooling, until: until || "", label: cooling ? "✓ Requested" : "↻ Catch me up" };
}

// 1-tap "Catch me up": one status-rollup card from the workspace orchestrator (per-workspace cooldown).
function catchupButtonHtml(owner) {
  const st = catchupStatePwa(owner);
  return `<button class="btn-catchup ${st.cooling ? "is-requested" : ""}" type="button" ${st.cooling ? "disabled" : ""}
    data-owner="${esc(owner)}" onclick="requestWorkspaceCatchup(event, this.dataset.owner)">${esc(st.label)}</button>`;
}

const _catchupInFlight = new Set();

async function requestWorkspaceCatchup(ev, owner) {
  if (ev) { ev.stopPropagation(); ev.preventDefault(); }
  const own = String(owner || "").trim().toLowerCase();
  if (!own || _catchupInFlight.has(own)) return;
  const label = ownerName(own);
  triggerHaptic();
  const offline = () => typeof isDeviceOffline === "function" && isDeviceOffline();
  if (offline()) { toast(`Offline — couldn't reach ${label}`, null, 3400); return; }
  const btn = ev && ev.currentTarget, orig = btn ? btn.textContent : "";
  _catchupInFlight.add(own);
  if (btn) { btn.disabled = true; btn.textContent = "Sending…"; }
  const ctrl = typeof AbortController === "function" ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => ctrl.abort(), 10000) : null;
  let settled = false;
  try {
    const res = await fetch(`/api/workspace/${encodeURIComponent(own)}/catchup`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
      ...(ctrl ? { signal: ctrl.signal } : {}),
    });
    const data = await res.json().catch(() => ({}));
    if (data && data.cooldown_until) catchupCooldowns = { ...catchupCooldowns, [own]: data.cooldown_until };
    if (res.status === 429) {
      toast(`Already asked ${label} · catch-up on its way`);
    } else if (!res.ok || !data.ok) {
      throw Object.assign(new Error(data.error || `HTTP ${res.status}`), { httpStatus: res.status });
    } else {
      const n = Array.isArray(data.waiting_codes) ? data.waiting_codes.length : 0;
      toast(n ? `Asked ${label} to catch you up on ${n} request${n === 1 ? "" : "s"}` : `Asked ${label} for a status card`);
    }
    if (btn && btn.isConnected !== false && catchupStatePwa(own).cooling) {
      btn.disabled = true; btn.textContent = "✓ Requested";
      if (btn.classList) btn.classList.add("is-requested");
    }
    settled = true;
  } catch (e) {
    if (btn && btn.isConnected !== false) { btn.disabled = false; if (orig) btn.textContent = orig; }
    toast(typeof formatCatchupError === "function" ? formatCatchupError(label, e) : `Couldn't ask ${label}`, null, 3400);
  } finally {
    if (timer) clearTimeout(timer);
    _catchupInFlight.delete(own);
  }
  if (settled) {
    if (typeof rerenderSystemTeamCatchup === "function") rerenderSystemTeamCatchup(own);
    loadState(true).catch(() => {});
  }
}

function canHideWaiting(code) {
  return waitingItems.some(item => item.code === code && item.delivery_status !== "queued");
}

async function dismissWaiting(btn, code) {
  if (!canHideWaiting(code)) {
    btn.hidden = true;
    toast("This item can no longer be hidden from Waiting");
    return;
  }
  const reqEpoch = viewEpoch;
  btn.disabled = true;
  triggerHaptic();
  try {
    const res = await fetch("/api/waiting/dismiss", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ code })
    });
    if (!res.ok) throw new Error();
  } catch (_) {
    btn.disabled = false;
    toast("Could not hide from Waiting. Try again.");
    return;
  }
  // The hide is saved even if this refresh fails. The next poll can retry it.
  await loadState(true).catch(() => {});
  if (reqEpoch === viewEpoch) closeDetail();
  toast("Hidden from Waiting");
}

function fmtReset(iso) {
  if (!iso) return "";
  const ms = Date.parse(iso) - Date.now();
  if (Number.isNaN(ms)) return "";
  if (ms <= 0) return "resets soon";
  const hrs = Math.round(ms / 3600000);
  if (hrs < 24) return `resets in ${hrs}h`;
  const days = Math.floor(hrs / 24);
  const rem = hrs % 24;
  return `resets in ${days}d ${rem}h`;
}

const MIN_MANUAL_REFRESH_MS = 350;
const MANUAL_REFRESH_DONE_MS = 1200;
const _manualRefreshState = Object.create(null);
const _manualRefreshSeq = Object.create(null);
const _manualRefreshTimers = Object.create(null);

function refreshButtonHtml(id, onClickExpr) {
  const st = _manualRefreshState[id] || "idle";
  const busy = st === "loading";
  const done = st === "done";
  const cls = `nav-snooze nav-refresh${busy ? " is-refreshing" : ""}${done ? " is-refreshed" : ""}`;
  const ico = done ? "✓" : "↻";
  const lbl = busy ? "Refreshing…" : (done ? "Updated" : "Refresh");
  const attrs = busy ? ' disabled aria-busy="true"' : "";
  return `<button class="${cls}" id="${esc(id)}" type="button"${attrs} onclick="${esc(onClickExpr)}"><span class="refresh-ico" aria-hidden="true">${ico}</span><span class="refresh-lbl">${lbl}</span></button>`;
}

function _syncRefreshButton(id) {
  const btn = document.getElementById(id);
  if (!btn) return;
  const st = _manualRefreshState[id] || "idle";
  const busy = st === "loading";
  const done = st === "done";
  btn.disabled = busy;
  if (busy) btn.setAttribute("aria-busy", "true");
  else btn.removeAttribute("aria-busy");
  btn.classList.toggle("is-refreshing", busy);
  btn.classList.toggle("is-refreshed", done);
  const ico = btn.querySelector(".refresh-ico");
  const lbl = btn.querySelector(".refresh-lbl");
  if (ico) ico.textContent = done ? "✓" : "↻";
  if (lbl) lbl.textContent = busy ? "Refreshing…" : (done ? "Updated" : "Refresh");
}

async function runManualRefresh(id, fn, { minSpinMs = MIN_MANUAL_REFRESH_MS, doneMs = MANUAL_REFRESH_DONE_MS, doneToast = "Updated" } = {}) {
  if (_manualRefreshState[id] === "loading") return false;
  clearTimeout(_manualRefreshTimers[id]);
  const seq = (_manualRefreshSeq[id] || 0) + 1;
  _manualRefreshSeq[id] = seq;
  _manualRefreshState[id] = "loading";
  if (typeof triggerHaptic === "function") triggerHaptic();
  _syncRefreshButton(id);
  const started = Date.now();
  let ok = false;
  try {
    const res = await fn();
    ok = res !== false;
  } catch (e) {
    ok = false;
    if (typeof toast === "function") toast("Refresh error: " + (e && e.message ? e.message : "try again"));
  }
  if (_manualRefreshSeq[id] !== seq) return ok;
  if (!ok) {
    _manualRefreshState[id] = "idle";
    _syncRefreshButton(id);
    return false;
  }
  const waitMs = Math.max(0, minSpinMs - (Date.now() - started));
  if (waitMs > 0) await new Promise(resolve => setTimeout(resolve, waitMs));
  if (_manualRefreshSeq[id] !== seq) return true;
  _manualRefreshState[id] = "done";
  _syncRefreshButton(id);
  if (doneToast && typeof toast === "function") toast(doneToast, null, 1400);
  _manualRefreshTimers[id] = setTimeout(() => {
    if (_manualRefreshSeq[id] !== seq) return;
    _manualRefreshState[id] = "idle";
    _syncRefreshButton(id);
  }, doneMs);
  return true;
}

// ↻ refreshes the open tab: Activity reloads /api/state, every tab reloads /api/system (pill + tab dots).
function refreshSystemManual() {
  return runManualRefresh("sysRefreshBtn", async () => {
    if (typeof isActivityPageOpen === "function" && isActivityPageOpen()) await loadState(true);
    return openSystemPage(true);
  });
}
