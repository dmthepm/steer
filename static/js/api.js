/* ---- Durable Instant Commit + Server-Side 6s Undo + Haptic + Burst ---- */
const inFlightCodes = new Set();

const WAITING_AUTO_CLOSE_AWAY_MS = 300000;
let lastHiddenAtMs = null;

function markAppHidden() {
  if (lastHiddenAtMs === null) {
    lastHiddenAtMs = Date.now();
  }
}

function maybeResetWaitingDrawerOnResume(forceIfUnknown = false) {
  const wDrawer = document.getElementById("waitingDrawer");
  const hiddenAt = lastHiddenAtMs;
  lastHiddenAtMs = null;
  if (!wDrawer) return;
  if (hiddenAt === null) {
    if (forceIfUnknown) wDrawer.open = false;
    return;
  }
  const elapsed = Date.now() - hiddenAt;
  if (!Number.isFinite(elapsed) || elapsed < 0 || elapsed >= WAITING_AUTO_CLOSE_AWAY_MS) {
    wDrawer.open = false;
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
    const fetchOpts = {
      method: "POST",
      headers: {"Content-Type": "application/json"},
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
  const inOverlay = !!activeDetailCode || document.getElementById("sysPage").classList.contains("open");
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
  activeOwner = "all";
  sortDir = "newest";
  renderFilters();
  renderDeck();
  window.scrollTo({ top: 0, behavior: "smooth" });
  setTimeout(() => { newlyArrivedCodes.clear(); }, 4500);
}

function formatDumpToast(data, followUp = false) {
  if (!data || data.status === "held") return `Held: credentials go via ${LOCAL_OWNER} directly`;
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

async function postDump(payload, attachments) {
  const body = JSON.stringify({
    ...payload,
    attachments: attachments.map(({name, mime, data_b64}) => ({name, mime, data_b64}))
  });
  if (body.length > 10 * 1024 * 1024) throw new Error("Upload too large (max 10 MB total)");
  const res = await fetch("/api/dump", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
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

function bindFollowUpComposer(item) {
  const form = document.getElementById("detailFollowUp");
  const textarea = document.getElementById("followUpText");
  const attach = document.getElementById("followUpAttach");
  const files = document.getElementById("followUpFiles");
  const bar = document.getElementById("followUpAttachments");
  const send = document.getElementById("followUpSend");
  const box = document.getElementById("followUpBox");
  const attachments = [];
  const links = [];
  let busy = false;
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
    bar.innerHTML = dumpAttachmentListHtml(attachments);
    bar.classList.toggle("has-files", attachments.length > 0 || links.length > 0);
    bar.querySelectorAll("[data-remove-file]").forEach(btn => {
      btn.onclick = () => {
        if (busy) return;
        attachments.splice(Number(btn.dataset.removeFile), 1);
        renderAttachments();
        sync();
      };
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
            toast("Follow-up cancelled");
            const curTa = document.getElementById("followUpText");
            if (curTa && activeDetailCode === item.code) {
              curTa.value = draftText;
              if (curTa.focus) curTa.focus();
            }
            if (activeDetailCode === item.code) {
              await openArchivedCard(item.code, viewEpoch).catch(() => {});
              const ta2 = document.getElementById("followUpText");
              if (ta2 && draftText) ta2.value = draftText;
            }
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
  textarea.addEventListener("input", sync);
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
    const data = await postDump(payload, dumpAttachments);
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
  renderParkedActionsDrawer();
  if (typeof renderOfflineStrip === "function") renderOfflineStrip();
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

  const rowChev = `<svg class="row-chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>`;

  // Waiting-on-agents live strip
  const waiting = data.waiting || [];
  waitingItems = waiting;
  catchupCooldowns = (data.catchup_cooldowns && typeof data.catchup_cooldowns === "object") ? data.catchup_cooldowns : {};
  const hideWaiting = document.getElementById("detailHideWaiting");
  if (hideWaiting) hideWaiting.hidden = !canHideWaiting(activeDetailCode);
  const wDrawer = document.getElementById("waitingDrawer");
  const wLabel = document.getElementById("waitingLabel");
  const wCount = document.getElementById("waitingCount");
  const wList = document.getElementById("waitingList");
  if (waiting.length) {
    wDrawer.style.display = "block";
    const wOwners = [...new Set(waiting.map(w => ownerName(w.owner)))];
    wLabel.textContent = wOwners.length === 1
      ? `Waiting on ${wOwners[0]}`
      : `Waiting on ${wOwners.join(" · ")}`;
    wCount.textContent = String(waiting.length);
    const fmtDur = (iso) => {
      if (!iso) return "";
      const sec = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 1000));
      if (sec < 60) return "<1m";
      const mins = Math.floor(sec / 60);
      if (mins < 60) return `${mins}m`;
      const hrs = Math.floor(mins / 60);
      const remM = mins % 60;
      return hrs < 24 ? (remM ? `${hrs}h ${remM}m` : `${hrs}h`) : `${Math.floor(hrs / 24)}d`;
    };
    const renderWaitingRow = (w) => {
      const isDump = w.kind === "dump";
      const rawSubj = String(w.subject || "").trim();
      const title = (isDump && (!rawSubj || rawSubj === DUMP_SUBJECT_SENTINEL))
        ? "Thought dump"
        : (rawSubj || w.code);
      const preview = isDump
        ? String(w.summary || "").replace(/\s+/g, " ").trim().slice(0, 110)
        : String(w.reply_text || "").replace(/^steer:\s*/i, "");
      const ownerLbl = ownerName(w.owner);
      const targetRole = (w.target_agent && w.target_agent !== `${w.owner}-orchestrator`)
        ? String(w.target_agent) : "";
      const waitDur = fmtDur(w.waiting_since || w.resolved_at);
      const waitVerb = isDump ? "Sent" : "Replied";
      const waitPhrase = waitDur ? `${waitVerb} ${waitDur} ago` : "";
      // Show a clean "Working" signal when server verifies the agent is live-working (avoid misleading pane-uptime durations next to card age)
      const isAgentWorking = Boolean(w.active_working_since);
      const inCooldown = !!(w.nudge_cooldown_until && Date.parse(w.nudge_cooldown_until) > Date.now());
      const ackAtMs = (w.waiting_ack && w.waiting_ack.at) ? Date.parse(w.waiting_ack.at) : 0;
      const nudgeAtMs = w.last_nudged_at ? Date.parse(w.last_nudged_at) : 0;
      const showNudged = Boolean(w.last_nudged_at) && (!ackAtMs || nudgeAtMs > ackAtMs);
      const nudgedAgo = showNudged ? fmtDur(w.last_nudged_at) : "";
      const ackStatus = (w.waiting_ack && typeof w.waiting_ack.status === "string") ? w.waiting_ack.status.trim() : "";
      const ackAgo = (ackStatus && w.waiting_ack.at) ? fmtDur(w.waiting_ack.at) : "";
      const liveLabel = (!ackStatus && typeof w.live_label === "string") ? w.live_label.trim() : "";
      const progressLine = ackStatus
        ? `<div class="wait-ack">${esc(ackStatus)}${ackAgo ? ` · ${esc(ackAgo)} ago` : ''}</div>`
        : (liveLabel ? `<div class="wait-live">${esc(liveLabel)}</div>` : "");
      const statusLbl = w.delivery_status === "queued" || w.delivery_status === "sending"
        ? "sending"
        : (["uncertain", "held", "failed"].includes(w.delivery_status) ? "check" : "");
      const metaParts = [];
      if (targetRole) metaParts.push(`<span class="wait-owner">${esc(targetRole)}</span>`);
      if (waitPhrase) metaParts.push(`<span>${esc(waitPhrase)}</span>`);
      if (isAgentWorking) metaParts.push(`<span class="wait-active">● Working</span>`);
      if (nudgedAgo) metaParts.push(`<span>Nudged ${esc(nudgedAgo)} ago</span>`);
      return `
      <div class="drawer-item tappable" onclick="openArchivedCard('${esc(w.code)}')">
        <div style="min-width:0;flex:1">
          <div class="wait-meta">${metaParts.join('<span aria-hidden="true"> · </span>')}</div>
          <div style="color:var(--ink);font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(title)}</div>
          ${progressLine}
          ${preview ? `<div style="font-size:12px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(preview)}</div>` : ''}
        </div>
        <span class="drawer-row-right">
          ${statusLbl ? `<span class="drawer-status">${esc(statusLbl)}</span>` : ''}
          ${w.delivery_status !== "queued" ? `<button class="btn-wait-nudge ${inCooldown ? 'is-nudged' : ''}" type="button" ${inCooldown ? 'disabled' : ''} onclick="nudgeWaiting(event, '${esc(w.code)}', '${esc(ownerLbl)}')">${inCooldown ? 'Nudged' : 'Nudge'}</button>` : ''}
          ${rowChev}
        </span>
      </div>`;
    };
    wList.innerHTML = groupWaitingByOwnerPwa(waiting).map(g => `
      <div class="wait-group" data-owner="${esc(g.owner)}">
        <div class="wait-group-h">
          <span class="wait-group-name">${esc(ownerName(g.owner))} <span class="wait-group-count">${g.items.length}</span></span>
          ${catchupButtonHtml(g.owner)}
        </div>
        ${g.items.map(renderWaitingRow).join("")}
      </div>`).join("");
  } else {
    wDrawer.open = false;
    wDrawer.style.display = "none";
  }

  // Snoozed drawer
  renderParkedActionsDrawer();
  const sDrawer = document.getElementById("snoozedDrawer");
  const sCount = document.getElementById("snoozedCount");
  const sList = document.getElementById("snoozedList");
  if (snoozedItems.length) {
    sDrawer.style.display = "block";
    sCount.textContent = String(snoozedItems.length);
    sList.innerHTML = snoozedItems.map(r => `
      <div class="drawer-item tappable" id="snoozed-${esc(r.code)}" onclick="openDetail('${esc(r.code)}')">
        <div style="min-width:0">
          <div style="color:var(--ink);font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(ownerName(r.owner))} · ${esc(r.subject || r.body.slice(0, 52))}</div>
          <div style="font-size:12px;color:var(--muted)">Wakes ${esc(formatWakeTime(r.snoozed_until))}</div>
        </div>
        <span class="drawer-row-right">
          <button class="btn-wake" type="button" onclick="event.stopPropagation();unsnoozeCard('${esc(r.code)}')">Wake</button>
          ${rowChev}
        </span>
      </div>`).join("");
  } else {
    sDrawer.style.display = "none";
  }

  const recentArr = data.recent || [];
  recentStatsCache = data.recent_stats || recentStatsCache;
  const rCount = document.getElementById("recentCount");
  if (rCount) {
    const ct = Number((recentStatsCache && recentStatsCache.cleared_today) || 0);
    const tot = Number((recentStatsCache && recentStatsCache.total_recent) || recentArr.length);
    rCount.textContent = ct > 0 ? `${ct} today` : String(tot);
  }
  if (!recentCustomLoaded) {
    recentItemsCache = recentArr;
    recentTotalFiltered = Number((recentStatsCache && recentStatsCache.total_recent) || recentArr.length);
    recentHasMore = recentTotalFiltered > recentItemsCache.length;
    renderRecentActivity();
  }
}

let recentStatsCache = null;
let recentItemsCache = [];
let recentFilter = "all";
let recentTotalFiltered = 0;
let recentHasMore = false;
let recentCustomLoaded = false;

function renderRecentActivity() {
  const rec = document.getElementById("recentList");
  if (!rec) return;
  const rowChev = `<svg class="row-chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>`;
  const st = recentStatsCache || {};
  const ct = Number(st.cleared_today || 0);
  const decT = Number(st.decisions_today || 0);
  const dumpT = Number(st.dumps_today || 0);
  const allT = Number(st.total_recent || recentItemsCache.length);
  const statsLine = `${ct} cleared today (${decT} decisions · ${dumpT} notes) · ${allT} all-time`;
  const featuredWorkspaces = WORKSPACE_LIST.filter(w => w && (w.pulse || w.show_in_pulse)).slice(0, 3);
  const wsChips = (featuredWorkspaces.length ? featuredWorkspaces : WORKSPACE_LIST.slice(0, 2))
    .map(w => [w.id, w.label || w.id]);
  const chips = [
    ["all", "All"],
    ["decisions", "Decisions"],
    ["dumps", "Notes"],
    ...wsChips,
  ].map(([k, lbl]) => `<button type="button" class="recent-chip ${recentFilter === k ? 'active' : ''}" onclick="setRecentFilter('${esc(k)}')">${esc(lbl)}</button>`).join("");
  const rowsHtml = recentItemsCache.map(r => {
    const rawSubj = String(r.subject || "").trim();
    const label = (r.kind === "dump" || rawSubj === DUMP_SUBJECT_SENTINEL)
      ? (rawSubj && rawSubj !== DUMP_SUBJECT_SENTINEL ? rawSubj : "Thought dump")
      : (rawSubj || String(r.summary || "").slice(0, 48));
    const ageTxt = r.resolved_at ? relAge(r.resolved_at) : "";
    return `
    <div class="drawer-item tappable" onclick="openArchivedCard('${esc(r.code)}')">
      <div style="min-width:0">
        <div style="color:var(--ink);font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(ownerName(r.owner))} · ${esc(label)}</div>
        <div style="font-size:12px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(r.reply_text || String(r.summary || "").slice(0, 80))}</div>
      </div>
      <span class="drawer-row-right">
        <span class="drawer-status">${esc(ageTxt || r.status)}</span>
        ${rowChev}
      </span>
    </div>`;
  }).join("") || `<div class="drawer-item"><span>No matching items yet.</span></div>`;
  const rem = Math.max(0, recentTotalFiltered - recentItemsCache.length);
  const moreHtml = recentHasMore
    ? `<div class="recent-more-wrap"><button type="button" class="recent-more-btn" id="recentMoreBtn" onclick="loadMoreRecent()">Load more (${rem} remaining)</button></div>`
    : "";
  rec.innerHTML = `<div class="recent-stats-bar"><span>${esc(statsLine)}</span></div><div class="recent-filters">${chips}</div>${rowsHtml}${moreHtml}`;
}

async function fetchRecentPage(offset, append) {
  const params = new URLSearchParams({ offset: String(offset), limit: "25" });
  if (recentFilter === "decisions" || recentFilter === "dumps") params.set("kind", recentFilter);
  else if (recentFilter !== "all") params.set("owner", recentFilter);
  const res = await fetch("/api/recent?" + params.toString());
  if (!res.ok) { toast("Could not load history"); return; }
  const data = await res.json();
  if (data.stats) recentStatsCache = data.stats;
  const incoming = data.items || [];
  recentItemsCache = append ? [...recentItemsCache, ...incoming] : incoming;
  recentTotalFiltered = Number(data.total || recentItemsCache.length);
  recentHasMore = Boolean(data.has_more);
  recentCustomLoaded = (recentFilter !== "all") || (recentItemsCache.length > 15);
  renderRecentActivity();
}

async function setRecentFilter(key) {
  recentFilter = key;
  await fetchRecentPage(0, false);
}

async function loadMoreRecent() {
  const btn = document.getElementById("recentMoreBtn");
  if (btn) { btn.disabled = true; btn.textContent = "Loading…"; }
  await fetchRecentPage(recentItemsCache.length, true);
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
    _hideSystemPage(true);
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
      _hideSystemPage(true);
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
    _hideSystemPage(true);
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
  // 2. Parked action -> open My Actions shelf and scroll to it
  if (Array.isArray(parkedActionItems) && parkedActionItems.some(i => i.code === code)) {
    _hideDetailPage();
    _syncBodyOverflow();
    const drawer = document.getElementById("actionsDrawer");
    if (drawer) drawer.open = true;
    requestAnimationFrame(() => {
      if (reqEpoch !== viewEpoch) return;
      const el = document.getElementById("parked-action-" + code);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    return true;
  }
  // 3. Snoozed card -> open Snoozed drawer and scroll to it
  if (snoozedItems.some(i => i.code === code)) {
    _hideDetailPage();
    _syncBodyOverflow();
    const drawer = document.getElementById("snoozedDrawer");
    if (drawer) drawer.open = true;
    requestAnimationFrame(() => {
      if (reqEpoch !== viewEpoch) return;
      const el = document.getElementById("snoozed-" + code);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    toast("Currently snoozed");
    return true;
  }
  // 3. Already closed / answered / delivered -> durable read-only receipt view from SQLite (or safe missing-item fallback)
  return await openArchivedCard(code, reqEpoch);
}

function renderParkedActionsDrawer() {
  const drawer = typeof document !== "undefined" ? document.getElementById("actionsDrawer") : null;
  const countEl = typeof document !== "undefined" ? document.getElementById("actionsCount") : null;
  const listEl = typeof document !== "undefined" ? document.getElementById("actionsList") : null;
  if (!drawer || !countEl || !listEl) return;
  const parked = Array.isArray(parkedActionItems) ? parkedActionItems : [];
  if (!parked.length) {
    drawer.open = false;
    drawer.style.display = "none";
    countEl.textContent = "0";
    listEl.innerHTML = "";
    return;
  }
  const rowChev = `<svg class="row-chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>`;
  drawer.style.display = "block";
  countEl.textContent = String(parked.length);
  listEl.innerHTML = parked.map(item => {
    const meta = (item.action_meta && typeof item.action_meta === "object") ? item.action_meta : {};
    const hint = typeof meta.hint === "string" ? meta.hint.trim() : "";
    const stepsLbl = typeof actionStepsCountLabel === "function" ? actionStepsCountLabel(item) : "";
    const subParts = [ownerName(item.owner)];
    if (stepsLbl) subParts.push(stepsLbl);
    const title = String(item.subject || item.body || item.code).slice(0, 90);
    return `
      <div class="drawer-item tappable" id="parked-action-${esc(item.code)}" onclick="openDetail('${esc(item.code)}')">
        <div style="min-width:0;flex:1">
          <div style="color:var(--ink);font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(title)}</div>
          <div style="font-size:12px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(subParts.join(" · "))}</div>
        </div>
        <span class="drawer-row-right">
          ${hint ? `<span class="action-shelf-tag">${esc(hint)}</span>` : ""}
          ${rowChev}
        </span>
      </div>`;
  }).join("");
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

async function nudgeWaiting(ev, code, ownerLbl = "owner") {
  ev.stopPropagation();
  triggerHaptic();
  const btn = ev.currentTarget;
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/waiting/nudge", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ code })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (data.coalesced) {
      toast(data.reason === "already_replied" ? "Update already arrived" : `Already nudged ${ownerLbl} · coalesced`);
    } else {
      toast(`Nudged ${ownerLbl} for status`);
    }
    await loadState(true);
  } catch (e) {
    if (btn) btn.disabled = false;
    toast("Nudge error: " + e.message);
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

async function requestWorkspaceCatchup(ev, owner) {
  if (ev) { ev.stopPropagation(); ev.preventDefault(); }
  const own = String(owner || "").trim().toLowerCase();
  if (!own) return;
  triggerHaptic();
  const btn = ev && ev.currentTarget;
  if (btn) btn.disabled = true;
  try {
    const res = await fetch(`/api/workspace/${encodeURIComponent(own)}/catchup`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: "{}"
    });
    const data = await res.json().catch(() => ({}));
    if (data && data.cooldown_until) catchupCooldowns = { ...catchupCooldowns, [own]: data.cooldown_until };
    if (res.status === 429) {
      toast(`Already asked ${ownerName(own)} · catch-up on its way`);
    } else if (!res.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    } else {
      const n = Array.isArray(data.waiting_codes) ? data.waiting_codes.length : 0;
      toast(n ? `Asked ${ownerName(own)} to catch you up on ${n} waiting` : `Asked ${ownerName(own)} for a status card`);
    }
    await loadState(true).catch(() => {});
    if (typeof rerenderSystemTeamCatchup === "function") rerenderSystemTeamCatchup(own);
  } catch (e) {
    if (btn) btn.disabled = false;
    toast("Catch-up error: " + e.message);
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
