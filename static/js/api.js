/* ---- Durable Instant Commit + Server-Side 6s Undo + Haptic + Burst ---- */
const inFlightCodes = new Set();

const WAITING_AUTO_CLOSE_AWAY_MS = 300000;
let lastHiddenAtMs = null;

function markAppHidden() {
  if (lastHiddenAtMs === null) {
    lastHiddenAtMs = Date.now();
  }
}

// HS228: after 5+ minutes away, reopen on calm Home instead of a stale You page.
function maybeResetWaitingDrawerOnResume(forceIfUnknown = false) {
  const hiddenAt = lastHiddenAtMs;
  lastHiddenAtMs = null;
  if (typeof isYouPageOpen !== "function" || !isYouPageOpen()) return;
  if (hiddenAt === null) {
    if (forceIfUnknown) _hideYouPage(true);
    _syncBodyOverflow();
    return;
  }
  const elapsed = Date.now() - hiddenAt;
  if (!Number.isFinite(elapsed) || elapsed < 0 || elapsed >= WAITING_AUTO_CLOSE_AWAY_MS) {
    _hideYouPage(true);
    _syncBodyOverflow();
  }
}

// D455: a page that stays open across an install keeps the CSS and JS it loaded, so a shipped fix never
// reached a phone that only ever resumed Steer. The server stamps the shell it serves (<html data-shell>) and
// every live state answer names the one on disk now. If they differ the page reloads itself, only on
// the first answer after a return to the app, with the plain deck at rest and untouched, and once per
// LOADED shell (the mark names the shell this page runs), so later advertisements (B, C, B, C over a cache
// still serving A) cannot buy a second reload. It re-arms only when a different shell has loaded.
const SHELL_REV_RE = /^[0-9a-f]{16}$/;
const SHELL_TRIED_FROM_KEY = "steer_shell_tried_from";
// D441: an open is a return too (the worker may have served an older shell from its store), and a
// reload is an open. So a return buys one automatic reload: this mark (the shell it asked for) outlives the
// reload in sessionStorage, and only a real foreground return lifts it.
const SHELL_AUTO_KEY = "steer_shell_auto";
let shellReturnQuiet = true;
// Anything over the plain deck. Detail, System and Activity (with History search), the Routine
// Inspector and the Reader are all .detail-page; the four sheets are .bal-sheet-wrap; a reply or contextual
// dock is .ctx-dock; Home's own dock counts while it is expanded.
const STEER_OPEN_SURFACES = [
  ["page", ".detail-page.open"], ["lightbox", ".lightbox.open"], ["snooze", ".snooze-backdrop.open"],
  ["sheet", ".bal-sheet-wrap:not([hidden])"], ["dock", ".composer-dock.ctx-dock, .composer-dock.is-expanded"],
  ["undo", "#toast.show.has-undo"], ["pulse", "#quietStrip[open]"],
];
// A field that takes the keyboard (not the hidden haptic switch, which keeps focus after a tap in Chrome).
const STEER_TYPING_FIELDS = "textarea, select, [contenteditable], input:not([type=checkbox], [type=radio], [type=button], [type=submit], [type=file], [type=range], [type=hidden])";
/**
 * The one guard for anything that would throw this page away (the shell reload; D441 reuses it). "" is the
 * plain deck at rest. Otherwise the name of the first thing a reload would cost: an open surface, a focused
 * field or a selection, a filtered or scrolled deck, an unsent draft in any dock (text, links, files, a chosen
 * team; a closed dock keeps its files and links only in memory), a picked file still being read (it is in no
 * draft until the read ends), or a send still in flight. A check that throws counts as busy.
 */
function steerBusyReason() {
  try {
    if (document.hidden) return "hidden";
    if (isDeviceOffline()) return "offline";
    for (const [why, sel] of STEER_OPEN_SURFACES) if (document.querySelector(sel)) return why;
    if (document.activeElement?.matches?.(STEER_TYPING_FIELDS)) return "typing";
    if (window.getSelection && !window.getSelection().isCollapsed) return "selection";
    if (activeOwner !== "all" || sortDir !== "newest") return "filter";
    if (window.scrollY > 4) return "scrolled";
    const any = lists => Object.values(lists).some(l => l && l.length > 0);
    const home = window.SteerCore.defaultComposerOwner(WORKSPACE_LIST) || "";
    if (document.getElementById("dumpInput")?.value.trim() || dumpLinks.length || dumpAttachments.length
      || (dumpOwnerUserSet && (selectedDumpOwner || "") !== home)) return "draft";
    if (any(steerAttachments) || any(steerLinks) || any(_cancelledFollowUpDrafts)
      || [...ctxFiles.values()].some(f => f.attachments.length || f.links.length)) return "draft";
    if (typeof teamPriorityEdit !== "undefined" && teamPriorityEdit) return "draft";
    if (attachmentReadsPending > 0) return "reading";
    if (inFlightCodes.size || replyBusy.size || ctxBusy.size || refineBusy.size || nudgePendingCodes.size
      || _catchupInFlight.size || _pendingUndoables.size || _offlineMemOutbox.length || offlineDraining
      || mixSaving || mixPhotoUploading) return "sending";
    return "";
  } catch (_) {
    return "unknown";
  }
}
function steerAtRest() { return !steerBusyReason(); }
// D441: a worker controlling this page answers "/" from its store, so a reload would land on the same shell.
// It is asked to store the new shell whole first and names the shell it stored ("" if unfinished). The attempt
// is spent only if that is the advertised shell, with every check made afresh.
function askWorkerForShell(worker) {
  return new Promise(resolve => {
    setTimeout(() => resolve(""), 8000);
    try {
      const channel = new MessageChannel();
      channel.port1.onmessage = ev => resolve(String((ev.data && ev.data.shell) || ""));
      worker.postMessage({ type: "STEER_WARM_SHELL" }, [channel.port2]);
    } catch (_) { resolve(""); }
  });
}
function noteServerShell(rev, warmed = false) {
  const quiet = shellReturnQuiet;
  shellReturnQuiet = false;
  if (!quiet || !SHELL_REV_RE.test(rev || "")) return;
  const mine = document.documentElement?.getAttribute?.("data-shell") || "";
  if (!SHELL_REV_RE.test(mine) || rev === mine || !steerAtRest()) return;
  try {
    if (sessionStorage.getItem(SHELL_TRIED_FROM_KEY) === mine || sessionStorage.getItem(SHELL_AUTO_KEY)) return;
    const worker = !warmed && typeof navigator !== "undefined" && navigator.serviceWorker?.controller;
    if (worker) {
      shellReturnQuiet = true; // still this return's one decision: a touch while the worker works ends it
      askWorkerForShell(worker).then(got => {
        if (!steerSignedOut && got === rev) noteServerShell(rev, true);
        else shellReturnQuiet = false;
      });
      return;
    }
  } catch (_) { return; }
  spendShellReload(mine, rev);
}
// The one automatic reload of a return: both marks are kept before the page is thrown away.
function spendShellReload(mine, rev) {
  try {
    sessionStorage.setItem(SHELL_TRIED_FROM_KEY, mine);
    sessionStorage.setItem(SHELL_AUTO_KEY, rev);
    if (sessionStorage.getItem(SHELL_TRIED_FROM_KEY) !== mine || sessionStorage.getItem(SHELL_AUTO_KEY) !== rev) return;
  } catch (_) { return; }
  location.reload();
}
// D441: the worker refused a file of this page (a deploy mid-load) and holds the current shell whole.
// It only says so; the page reloads by the same rule (at rest, one per return), else on its next return.
let shellStaleRev = "";
function noteStaleShell(rev) {
  try {
    if (steerSignedOut || !SHELL_REV_RE.test(rev || "")) return;
    shellStaleRev = rev;
    if (!steerAtRest() || sessionStorage.getItem(SHELL_AUTO_KEY)) return;
  } catch (_) { return; }
  spendShellReload(document.documentElement?.getAttribute?.("data-shell") || "", rev);
}
if (typeof navigator !== "undefined" && navigator.serviceWorker?.addEventListener) {
  navigator.serviceWorker.addEventListener("message", ev => {
    if (ev.data && ev.data.type === "steer-shell-stale") noteStaleShell(ev.data.shell);
  });
}
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  for (const type of ["pointerdown", "keydown", "wheel"]) {
    window.addEventListener(type, () => { shellReturnQuiet = false; }, { capture: true, passive: true });
  }
}

async function handleForegroundResume({ persisted = false } = {}) {
  deckFirst = true;
  shellReturnQuiet = true;
  try { sessionStorage.removeItem(SHELL_AUTO_KEY); } catch (_) {}
  if (shellStaleRev) noteStaleShell(shellStaleRev);
  const resumeEpoch = viewEpoch;
  // What is on screen is from before the pause: it reads as syncing until the live answer lands.
  if (typeof activityFreshness !== "undefined" && activityFreshness === "live") activityFreshness = "cached";
  maybeResetWaitingDrawerOnResume(persisted);
  hideLiveBanner();
  reportPresence(true);
  const pendingCode = await consumePendingNotificationNav();
  if (pendingCode) {
    if (resumeEpoch !== viewEpoch) return;
    await focusCard(pendingCode);
    return;
  }
  if (!wakeLink()) loadState(false);
}

function captureSessionGuard() {
  return {
    authGen: typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0,
    session: typeof confirmedSession === "function" ? confirmedSession() : "",
    epoch: typeof steerAuthEpoch === "function" ? steerAuthEpoch() : "",
  };
}

function sessionGuardLive(g) {
  if (!g) return true;
  return (typeof getOfflineAuthGeneration !== "function" || g.authGen === getOfflineAuthGeneration())
    && (!g.session || typeof confirmedSession !== "function" || confirmedSession() === g.session)
    && (!g.epoch || typeof steerAuthEpoch !== "function" || steerAuthEpoch() === g.epoch)
    && !(typeof steerSignedOut !== "undefined" && steerSignedOut);
}

async function undoServerDecision(code, savedItem, decisionId = null, restoreDraft = null, guard = null) {
  const g = guard || captureSessionGuard();
  const undoLive = () => sessionGuardLive(g);
  if (!undoLive()) return false;
  try {
    const res = await fetch("/api/undo", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ code, decision_id: decisionId })
    });
    const rawText = await res.text();
    if (!undoLive()) return false;
    let data = {};
    try { data = JSON.parse(rawText); } catch (_) {}
    if (res.status === 409) {
      toast("Already sent — too late to undo");
      await loadState(true);
      return false;
    }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    toast("Undone");
    await loadState(true);
    if (!undoLive()) return false;
    // The undone steer returns as the card's reply-dock draft (text, files, links), dock raised.
    if (restoreDraft && typeof restoreReplyDraft === "function") restoreReplyDraft(code, restoreDraft);
    return true;
  } catch (e) {
    if (!undoLive()) return false;
    toast("Could not undo: " + e.message);
    await loadState(true);
  }
  return false;
}

async function undoServerDump(codes, undoToken, restoreDraft = null) {
  const list = Array.isArray(codes) ? codes.filter(Boolean) : (codes ? [codes] : []);
  if (!list.length) return;
  // Every answer belongs to the sign-in that sent this Undo; after a change nothing shows or restores.
  const authGen = () => (typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0);
  const gen = authGen();
  try {
    const res = await fetch("/api/dump/undo", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ codes: list, undo_token: String(undoToken || "") })
    });
    const rawText = await res.text();
    if (gen !== authGen()) return;
    let data = {};
    try { data = JSON.parse(rawText); } catch (_) {}
    if (res.status === 409) {
      toast("Already sent — too late to undo");
      await loadState(true);
      return;
    }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    // Only the server's own answer cancels: undone, for exactly the codes asked, as a flat list of unique strings
    // of the same length (a 200 page parses to {}; [["OS1"]] or ["OS1","OS1"] is not ["OS1"]).
    const want = new Set(list.map(String)), got = Array.isArray(data?.codes) ? data.codes : [];
    if (data?.undone !== true || !got.length || got.length !== list.length || want.size !== list.length
      || new Set(got).size !== got.length || !got.every(c => typeof c === "string" && want.has(c))) {
      throw new Error("not confirmed");
    }
    await globalThis.forgetUndoneAttempt?.(undoToken);
    let restored = true;
    if (typeof restoreDraft === "function") restoreDraft();
    else if (restoreDraft) restored = restoreHomeDraft(restoreDraft);
    toast(restored ? "Thought cancelled" : "Thought cancelled. Newer draft kept.");
    await loadState(true);
  } catch (e) {
    if (gen !== authGen()) return;
    toast("Could not undo: " + e.message);
    await loadState(true);
  }
}

// extra: { intent, target_provider } (allowlisted server-side); a review intent's Undo bar offers Refine….
// extra.rev: the revision a dock reply was typed against (its pin); else the revision this screen shows.
async function decide(code, decision, note = "", attachments = [], links = [], extra = {}) {
  if (steerReadOnly()) return;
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
  const rev = Number(extra.rev === undefined || extra.rev === null ? item && item.revision_count : extra.rev);
  const expRev = Number.isInteger(rev) && rev >= 1 ? rev : null;
  const idempotencyKey = typeof makeIdempotencyKey === "function" ? makeIdempotencyKey() : "";
  // A typed steer's draft is restorable (pinned to expRev, keyed by its submission); a Quick-Steer chip's is not.
  const restoreDraft = (decision === "steer" || decision === "note") && (!extra.intent || extra.intent === "steer")
    ? { note: String(note || ""), attachments: Array.isArray(attachments) ? attachments.slice() : [], links: linkPayload.slice(), rev: expRev, key: idempotencyKey }
    : null;
  const summary = formatDecisionUndoSummary(decision, note, {
    attachmentCount: attPayload.length,
    linkCount: linkPayload.length,
  });

  const bodyObj = { code, decision, note, delay_seconds: UNDO_WINDOW_SECONDS };
  if (extra.intent) bodyObj.intent = extra.intent;
  if (extra.target_provider) bodyObj.target_provider = extra.target_provider;
  if (expRev) bodyObj.expected_revision = expRev;
  if (hasAtts) bodyObj.attachments = attPayload;
  if (linkPayload.length) bodyObj.links = linkPayload;

  const reqGuard = captureSessionGuard();
  const reqAuthGen = reqGuard.authGen, reqSession = reqGuard.session, reqEpoch = reqGuard.epoch;
  const ticket = typeof decidedTicket === "function" ? decidedTicket() : null; // D509 (decided.js)
  // A late callback after sign-out, a 401, or a direct A->B session switch gives nothing back: no queue, card, draft or toast.
  const authLive = () => sessionGuardLive(reqGuard);
  const restoreCardLocal = () => {
    if (!authLive()) return;
    if (item && !allItems.some(i => i.code === code)) {
      allItems.unshift(item);
      renderFilters();
      renderDeck();
    }
    if (restoreDraft && typeof restoreReplyDraft === "function") return restoreReplyDraft(code, restoreDraft);
    if (hasAtts) steerAttachments[code] = attachments.slice();
    if (linkPayload.length) steerLinks[code] = linkPayload.slice();
  };

  // tried: this reply was sent and nothing came back, so it may be on the desk: retried under its key, with no Undo.
  const enqueueOfflineDecide = async (tried = false) => {
    inFlightCodes.delete(code);
    if (!authLive()) {
      return;
    }
    if (hasAtts) {
      restoreCardLocal();
      toast("Photos need signal to upload. Text replies queue offline.", null, 3800);
      return;
    }
    const queued = await queueOfflineAction({
      endpoint: "/api/decide",
      payload: bodyObj,
      label: summary,
      card_code: code,
      restore_draft: restoreDraft,
      expectedAuthGen: reqAuthGen,
      expectedSession: reqSession || null,
      expectedEpoch: reqEpoch || null,
      idempotency_key: idempotencyKey,
      tried,
    });
    if (!queued || !authLive()) return;
    noteLinkDown();
    if (tried) return toast("Not confirmed. Steer will retry", null, 4500);
    showUndoToast(`${summary} · queued offline`, async () => {
      if (!authLive()) return;
      const removed = await cancelOfflineOutboxEntry(queued.id);
      if (!authLive()) return;
      if (!removed) return undoServerDecision(code, item, null, restoreDraft, { authGen: reqAuthGen, session: reqSession, epoch: reqEpoch }); // it has just gone out
      restoreCardLocal();
      toast("Removed from offline queue");
    }, UNDO_WINDOW_MS);
  };

  if (hasAtts ? isDeviceOffline() : linkIsDown()) {
    await enqueueOfflineDecide();
    return;
  }

  try {
    // Persist in SQLite at once (<10ms) with a 6s delivery delay, so Undo survives iOS app switches
    const reqHeaders = { "Content-Type": "application/json" };
    if (idempotencyKey) reqHeaders["X-Idempotency-Key"] = idempotencyKey;
    const fetchOpts = {
      method: "POST",
      headers: reqHeaders,
      body: JSON.stringify(bodyObj),
    };
    if (!hasAtts) fetchOpts.keepalive = true;
    const res = await fetchWithin("/api/decide", fetchOpts, hasAtts ? 0 : SEND_LIMIT_MS);
    if (res.status === 401) {
      inFlightCodes.delete(code);
      if (typeof purgeOfflineDataOnAuthFailure === "function") await purgeOfflineDataOnAuthFailure();
      if (!steerSignedOut) restoreCardLocal();
      toast("Session expired — please sign in again");
      return;
    }
    const rawText = await res.text();
    if (!authLive()) {
      inFlightCodes.delete(code);
      return;
    }
    let data = {};
    try { data = JSON.parse(rawText); } catch (_) {}
    if (res.status === 409) {
      inFlightCodes.delete(code);
      const draftKey = (data.folded_into && CARD_CODE_RE.test(String(data.folded_into).toUpperCase()))
        ? String(data.folded_into).toUpperCase() : code;
      const kept = authLive() && restoreDraft && typeof restoreReplyDraft === "function";
      // A refused reply is kept once as the card's draft, pinned to the revision it was typed against until the
      // refresh shows the revised card. Resending is the operator's own ↑.
      if (kept) restoreReplyDraft(draftKey, data.folded_into ? { ...restoreDraft, rev: null } : restoreDraft, true);
      else if (authLive()) {
        if (hasAtts) steerAttachments[draftKey] = attachments.slice();
        if (linkPayload.length) steerLinks[draftKey] = linkPayload.slice();
      }
      if (item && !data.folded_into && !allItems.some(i => i.code === code)) {
        allItems.unshift(item);
        renderFilters();
        renderDeck();
      }
      toast(kept ? "Card changed. Review it, then send." : data.error || "Card updated — refreshed with latest details", null, kept ? 6000 : 2600);
      await loadState(true);
      if (kept && authLive() && typeof showRefusedReply === "function") showRefusedReply(draftKey);
      return;
    }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (ticket) ackDecided(ticket, code, res, data);
    inFlightCodes.delete(code);
    showDecisionUndo(code, item, data, restoreDraft, summary, extra);
    await loadState(true);
  } catch (e) {
    if (!authLive()) {
      inFlightCodes.delete(code);
      return;
    }
    if (typeof isFetchNetworkError === "function" && isFetchNetworkError(e)) {
      await enqueueOfflineDecide(true);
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
  // Skip the floating pill if the user is already at the top of the main feed for the matching owner
  const inOverlay = !!activeDetailCode || document.getElementById("sysPage").classList.contains("open")
    || (typeof isYouPageOpen === "function" && isYouPageOpen());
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
  _hideYouPage(true);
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
      const own = r && typeof r.owner === "string" ? r.owner : "";
      if (own && !owners.includes(own)) owners.push(own);
    }
  }
  if (!owners.length && typeof data.owner === "string" && data.owner) {
    owners.push(data.owner);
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
    if (typeof data.clarify_code === "string" && data.clarify_code) return "Saved — pick its team on the new card";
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
  if (body.length > 30 * 1024 * 1024) throw new Error("Upload too large (max 30 MiB request)");
  const headers = { "Content-Type": "application/json" };
  if (idempotencyKey) headers["X-Idempotency-Key"] = idempotencyKey;
  // Only a send its key makes safe to repeat is cut off, and never an upload.
  const res = await fetchWithin("/api/dump", { method: "POST", headers, body }, idempotencyKey && !attachments.length ? SEND_LIMIT_MS : 0);
  const raw = await res.text();
  let data = {};
  try { data = JSON.parse(raw); } catch (_) {}
  if (!res.ok) {
    if (res.status === 413) throw new Error("Upload too large (max 30 MiB request)");
    throw new Error(data?.error || `HTTP ${res.status}`);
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

/**
 * Undo / a failed send: the steer returns once, after any newer draft, pinned as sent; its dock rises. When both
 * texts can't fit, it waits whole (its own files, links and pin) in the dock's Restore / Discard strip instead.
 * (The reply dock's draft API, kept here beside the stash it shares with Follow-up.)
 */
function restoreReplyDraft(code, draft, hold) {
  if (!draft) return;
  const atts = Array.isArray(draft.attachments) ? draft.attachments : [];
  const links = Array.isArray(draft.links) ? draft.links : [];
  const note = String(draft.note || "").trim();
  const live = replyDock && replyDock.code === code ? replyDock : null;
  const cur = live ? _rdTa(live).value : _rdDraft(code);
  const both = cur.trim() ? `${cur.trimEnd()}\n\n${note}` : note;
  if (note && !cur.includes(note) && both.length > REPLY_MAX) {
    // One entry per submission (idempotency key): one reply restored twice is one; two sends of one text are two.
    const id = draft.key || note;
    if (!getCancelledFollowUpDrafts(code).some(x => (x.key || x.text) === id)) {
      _pushCancelledFollowUpDraft(code, { text: note, attachments: atts.slice(), links: links.slice(), rev: draft.rev, key: draft.key, why: "Not sent" });
    }
  } else {
    const pin = _rdPin(code);
    if (draft.rev >= 1) _rdSetPin(code, _rdHas(code) && !(pin >= draft.rev) ? pin : draft.rev);
    if (atts.length) { steerAttachments[code] = [...new Set([...(steerAttachments[code] || []), ...atts])]; _rdBumpRev(code); }
    if (links.length) { steerLinks[code] = [...new Set([...(steerLinks[code] || []), ...links])]; _rdBumpRev(code); }
    if (note && !cur.includes(note)) _rdSetDraft(code, both);
  }
  if (live) {
    setComposerText(_rdTa(live), _rdDraft(code));
    renderSteerAttachments(code);
    _rdSync(live);
    live.dock._followUpState.renderStashed();
  }
  if (hold || (!note && !atts.length && !links.length)) return;
  if (replyDock || document.querySelector(".detail-page.open")) return;
  const item = _rdItem(code);
  if (item && document.getElementById("card-" + code)) openReplyDock(code, replyModeFor(item), { focus: false });
}

/** Drafts stay pinned to the revision typed on; a 409 re-pins once the dock rises over the shown card. */
function showRefusedReply(code) {
  const item = _rdItem(code);
  if (!item || !document.getElementById("card-" + code)) return;
  if (!replyDock && !document.querySelector(".detail-page.open")) openReplyDock(code, replyModeFor(item), { focus: false });
  if (!replyDock || replyDock.code !== code) return;
  _rdSetPin(code, item.revision_count);
  for (const x of getCancelledFollowUpDrafts(code)) if ("rev" in x) x.rev = item.revision_count;
}

function bindFixResend(item) {
  const btn = document.getElementById("fixResendBtn");
  const form = document.getElementById("fixResendConfirm");
  const note = document.getElementById("fixResendNote");
  const send = document.getElementById("fixResendSend");
  if (!btn || !form || !note || !send) return;
  btn.onclick = () => {
    if (steerReadOnly()) return;
    const open = form.hidden;
    form.hidden = !open;
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    triggerHaptic();
    if (open) note.focus();
  };
  // D496: the flag reaches the team and Tools at once, so it waits in the shared 6s Undo window (undo.js).
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (send.disabled) return;
    send.disabled = true;
    note.disabled = true;
    triggerHaptic();
    const team = ownerName(item.owner), body = JSON.stringify({ code: item.code, note: note.value.trim().slice(0, 500) });
    const reopen = () => { send.disabled = false; note.disabled = false; };
    scheduleUndoable(`Flagging to ${team} + Tools`, { onUndo: reopen, onCommit: async live => {
      try {
        const res = await fetch("/api/card/fix-resend", { method: "POST", headers: {"Content-Type": "application/json"}, body, keepalive: true });
        const data = (await res.json().catch(() => null)) || {};
        if (!live()) return;  // heard after a sign-in change: touch nothing
        if (!res.ok || data.code !== item.code) throw new Error(data.error || (res.ok ? "no confirmation" : `HTTP ${res.status}`));
        undoNote(data.already_flagged ? `Already flagged to ${team}` : data.tools_notified === false ? "Flagged to Tools" : `Flagged to ${team} + Tools`);
        if (form.isConnected !== false) closeDetail();
        await loadState(true).catch(() => {});
      } catch (e) {
        if (!live()) return;
        reopen();
        undoNote("Flag error: " + e.message, 4500);
      }
    } });
  });
}

async function submitDump() {
  if (steerReadOnly()) return;
  const inp = document.getElementById("dumpInput");
  if (homeFilePending()) return toast("Wait for the file to finish loading.");
  const initial = inp.value;
  const rawText = initial.trim();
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
  const submitOwner = window.SteerCore.resolveComposerSubmitOwner({
    text: fallbackText,
    selectedOwner: selectedDumpOwner || "",
    ownerUserSet: Boolean(dumpOwnerUserSet),
    workspaces: WORKSPACE_LIST,
  }) || null;
  const text = submitOwner && !getExplicitOwnerPrefixRe().test(fallbackText)
    ? `${submitOwner}: ${fallbackText}`
    : fallbackText;
  const draftSnapshot = {
    rawText,
    owner: selectedDumpOwner,
    ownerUserSet: Boolean(dumpOwnerUserSet),
    links: dumpLinks.slice(),
    attachments: dumpAttachments.slice(),
  };
  const payload = { text, delay_seconds: UNDO_WINDOW_SECONDS };
  if (submitOwner) payload.owner = submitOwner;
  if (dumpLinks.length) payload.links = dumpLinks.slice();
  const btn = document.getElementById("dumpBtn");
  if (btn.disabled) return;
  const clearComposer = () => {
    const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
    if (homeFilePending() || inp.value !== initial || selectedDumpOwner !== draftSnapshot.owner ||
        Boolean(dumpOwnerUserSet) !== draftSnapshot.ownerUserSet ||
        !same(dumpAttachments, draftSnapshot.attachments) || !same(dumpLinks, draftSnapshot.links)) return;
    inp.value = "";
    dumpAttachments = [];
    dumpLinks = [];
    dumpOwnerUserSet = false;
    selectedDumpOwner = window.SteerCore.defaultComposerOwner(WORKSPACE_LIST) || null;
    renderDumpAttachments();
    if (composerExpanded) toggleComposerExpand(false);
    inp.blur();
    syncComposer();
  };
  const reqAuthGen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  const attempt = homeDumpAttempt(payload, draftSnapshot.attachments, reqAuthGen);
  const live = () => homeSessionCurrent(attempt) &&
    (typeof getOfflineAuthGeneration !== "function" || reqAuthGen === getOfflineAuthGeneration());
  const queueOfflineDump = async () => {
    if (!live()) return;
    if (draftSnapshot.attachments.length) {
      toast("Photos need signal to upload. Text thoughts queue offline.", null, 3800);
      return;
    }
    const labelOwner = submitOwner || window.SteerCore.explicitPrefixOwner(fallbackText, WORKSPACE_LIST) || null;
    const queued = await queueOfflineAction({
      endpoint: "/api/dump",
      payload,
      label: labelOwner ? `Thought for ${ownerName(labelOwner)}` : "Thought queued offline",
      restore_draft: draftSnapshot,
      expectedAuthGen: reqAuthGen,
      expectedSession: attempt.session || null,
      idempotency_key: attempt.key,
      first_dispatch_at: attempt.first,
    });
    if (!queued || !live()) return;
    forgetHomeAttempt(attempt);
    noteLinkDown();
    clearComposer();
    if (attempt.first !== null) return toast("Not confirmed. Steer will retry", null, 4500);
    showUndoToast("Thought queued offline", async () => {
      if (!live()) return;
      const removed = await cancelOfflineOutboxEntry(queued.id);
      if (!live()) return;
      if (removed) {
        toast(restoreHomeDraft(draftSnapshot) ? "Removed from offline queue" : "Removed from queue. Newer draft kept.");
      } else {
        toast("Too late to undo. It is on its way.");
      }
    }, UNDO_WINDOW_MS);
  };

  btn.disabled = true;
  triggerHaptic();
  try {
    if (globalThis.crypto?.subtle) attempt.digest ??= await homeFingerprint(attempt);
    if (!live()) return;
    const offline = draftSnapshot.attachments.length ? isDeviceOffline() : linkIsDown();
    if (!bindHomeAttempt(attempt, draftSnapshot, payload, offline) || !live()) return;
    if (attempt.first !== null && !dumpRetrySafe(attempt.key, attempt.first)) {
      return toast("Retry expired. Check History before editing and sending again.", null, 4500);
    }
    if (offline) return await queueOfflineDump();
    attempt.first ??= Date.now();
    const data = await postDump(payload, draftSnapshot.attachments, attempt.key);
    if (!live()) return;
    if (dumpHeld(data)) {
      toast(formatDumpToast(data), null, 6000);
      return;
    }
    if (homeUndone(attempt, data)) return;
    if (!dumpReceipt(data, payload)) {
      toast("Send not confirmed. Draft kept.", null, 4500);
      return;
    }
    forgetHomeAttempt(attempt);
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
        () => live() && undoServerDump(dumpCodes, dumpToken, draftSnapshot),
        UNDO_WINDOW_MS,
      );
    } else {
      toast(formatDumpToast(data));
    }
    await loadState(true).catch(() => {});
  } catch (e) {
    if (!live()) return;
    if (typeof isFetchNetworkError === "function" && isFetchNetworkError(e)) {
      await queueOfflineDump();
    } else {
      toast("Error: " + e.message, null, 4500);
    }
  } finally {
    btn.disabled = false;
  }
}

/** History ledger page: GET /api/recent?group=thread (window, owner and q bounded by SteerCore.historyQuery). */
async function fetchHistoryLedger(opts) {
  const res = await fetch("/api/recent?" + window.SteerCore.historyQueryString(opts));
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

// Keep the exact sections advertised by each request, even if another poll finishes first.
let pollSections = {};

// askedAt: when the deck's read was sent (0 if unknown); seq: its live read number (0 for a stored deck).
async function _applyStatePayload(data, { fromCache = false, photoRead = 0, seq = 0, askedAt = 0, session = "" } = {}) {
  if (steerSignedOut) return;
  if (data.config && typeof applyClientConfig === "function") applyClientConfig(data.config);
  if (data.appearance && typeof applyAppearanceState === "function") applyAppearanceState(data.appearance);
  ingestReleaseUpdate(data.release_update);
  if (!fromCache) noteServerShell(data.shell_rev);
  ingestBalanceDeck(data.balance_deck);
  pollSections = {
    deck: Array.isArray(data.balance_deck?.cards) ? data.balance_deck : null,
    feed: data.feed_items,
    feedRev: Array.isArray(data.feed_items) ? data.feed_rev : "",
  };
  if (typeof ingestMixPhotos === "function") ingestMixPhotos(data.mix_photos, { live: !fromCache, read: photoRead });
  if (typeof ingestQueueZeroMix === "function") ingestQueueZeroMix(data.queue_zero_mix, data.feed_items);
  businessPulse = data.pulse || [];
  // The quiet strip under the Balance Deck reads today's cleared count during renderDeck().
  if (data.recent_stats && typeof data.recent_stats === "object") recentStatsCache = data.recent_stats;
  if (Array.isArray(data.active_alerts) && typeof setQuietAlerts === "function") setQuietAlerts(data.active_alerts);
  // D509: a card in flight, or replied since this deck was asked for, is never shown from it.
  const held = i => inFlightCodes.has(i.code) || (typeof decidedSince === "function" && decidedSince(askedAt, i.code, session));
  let incoming = (data.items || []).filter(i => !held(i));
  if (typeof applyOutboxMaskToItems === "function") {
    incoming = applyOutboxMaskToItems(incoming);
  }
  snoozedItems = data.snoozed || [];
  parkedActionItems = (data.parked_actions || []).filter(i => !held(i));
  // HS228: Working | Later | History panes, the Home pill and header dot paint from one payload.
  if (typeof activityFreshness !== "undefined") activityFreshness = fromCache ? "cached" : "live";
  if (!fromCache) scheduleWaitingRecheck(data.waiting_meta);
  if (typeof renderActivityFromState === "function") renderActivityFromState(data);

  const toastedCodes = fromCache ? [] : await handlePendingInApp(data.pending_in_app || []);
  // That await may outlast a newer read's paint or a reply: the newest read paints, and never a replied card.
  if (steerSignedOut || (seq && seq < stateReadTop)) return;
  incoming = incoming.filter(i => !held(i));
  parkedActionItems = parkedActionItems.filter(i => !held(i));
  const toastedSet = new Set(toastedCodes);
  if (!fromCache && knownCodes !== null) {
    const fresh = incoming.filter(i => !knownCodes.has(i.code) && !toastedSet.has(i.code) && !i.quiet_release_welcome);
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
  // A card's reply dock lives outside #deck, so the feed can re-render under it (syncReplyDock keeps it honest).
  renderFilters();
  renderDeck();
  if (typeof renderOfflineStrip === "function") renderOfflineStrip();
  // A deck painted from the local copy while the live answer is still on its way says so.
  setDeckRefreshing(fromCache && !offlineModeActive && !(typeof isDeviceOffline === "function" && isDeviceOffline()));
  if (typeof steerBootReveal === "function") steerBootReveal();
  rememberBootFrame();
}

// D441: the shared core loads by the stamped URL the shell preloads, so both name one cached file.
function steerCoreUrl() {
  const link = typeof document !== "undefined" ? document.getElementById("steerCoreLink") : null;
  return (link && link.getAttribute("href")) || "/shared/steer_core.js";
}

// "Updating…" beside the count, after REFRESH_MARK_DELAY_MS so a quick answer never flashes it.
const REFRESH_MARK_DELAY_MS = 500;
let deckRefreshing = false;
let deckRefreshTimer = null;
function paintDeckRefreshing() {
  deckRefreshTimer = null;
  if (typeof document === "undefined") return;
  const mark = document.getElementById("headerRefresh");
  if (mark) mark.hidden = !deckRefreshing;
  const deck = document.getElementById("deck");
  if (deck && typeof deck.setAttribute === "function") deck.setAttribute("aria-busy", deckRefreshing ? "true" : "false");
}
function setDeckRefreshing(on) {
  deckRefreshing = Boolean(on);
  if (deckRefreshTimer) clearTimeout(deckRefreshTimer);
  deckRefreshTimer = null;
  if (deckRefreshing) deckRefreshTimer = setTimeout(paintDeckRefreshing, REFRESH_MARK_DELAY_MS);
  else paintDeckRefreshing();
}

// Release the boot frame and remember the one the deck settled into (filter row height, owner tags open)
// for the next open to reserve before any script runs. Two small numbers, never card content.
function rememberBootFrame() {
  try {
    document.documentElement.removeAttribute("data-boot");
    const row = document.getElementById("filters").offsetHeight;
    const tags = document.getElementById("composer").classList.contains("has-text") ? 1 : 0;
    if (row >= 0 && row < 100) localStorage.setItem(STEER_BOOT_HINT_KEY, `${Math.round(row)},${tags}`);
  } catch (_) {}
}

// D441: the shell opens from the device before the server is asked, so nothing private paints on the
// device's word alone. The stored deck is bound to the sign-in that fetched it (X-Steer-Session) and
// paints only for that session: online, once this open's own /api/state answer names it; with no
// network, for the session this device last confirmed. Until then an open shows only the shell.
const STEER_SESSION_KEY = "steer_session_v1";
let steerSession = "";
let steerSignedOut = false;
let stateReadSeq = 0, stateReadTop = 0; // once a newer /api/state read is accepted, older ones are void

function steerAuthEpoch() {
  try { return localStorage.getItem(STEER_AUTH_EPOCH_KEY) || ""; } catch (_) { return ""; }
}

// The device's shared sign-in, re-read on every call: another tab may have confirmed a different one.
// null when storage is unavailable (private mode): unknown, never "someone else". devSlot() reads it as "".
function storedSession() {
  try { return localStorage.getItem(STEER_SESSION_KEY) || ""; } catch (_) { return null; }
}
const devSlot = () => storedSession() || "";
function confirmedSession() {
  return steerSession || storedSession() || "";
}

function rememberSession(session) {
  if (!session || session === steerSession) return;
  if (steerSession && typeof inFlightCodes !== "undefined" && inFlightCodes?.clear) inFlightCodes.clear();
  if (!steerSession && typeof restoreHomeOwner === "function") restoreHomeOwner(session);
  steerSession = session;
  try { localStorage.setItem(STEER_SESSION_KEY, session); } catch (_) {}
}

// Every 401 and every sign-out heard from another tab or the worker ends here, before the purge awaits:
// private views go blank, the boot request is dropped, and the shared epoch moves so other tabs discard
// what they have in flight.
function onAuthRevoked() {
  if (typeof clearLightboxMediaCache === "function") clearLightboxMediaCache();
  if (steerSignedOut) return;
  steerSignedOut = true;
  if (typeof forgetHomeAttempt === "function") forgetHomeAttempt();
  steerSession = "";
  pollSections = {};
  if (typeof steerBootState !== "undefined") steerBootState = null;
  if (typeof clearDecided === "function") clearDecided();
  try {
    localStorage.removeItem(STEER_SESSION_KEY);
    localStorage.removeItem(STEER_BOOT_HINT_KEY);
    localStorage.setItem(STEER_AUTH_EPOCH_KEY, `${Date.now()}.${Math.random().toString(36).slice(2, 8)}`);
  } catch (_) {}
  blankPrivateViews();
  leaveForSignIn();
}

function blankPrivateViews() {
  allItems = [];
  snoozedItems = [];
  parkedActionItems = [];
  businessPulse = [];
  recentStatsCache = null;
  knownCodes = null;
  if (typeof document === "undefined") return;
  // One attribute hides every surface but the signed-out line, whatever was open.
  document.documentElement.setAttribute("data-signed-out", "");
  for (const el of document.querySelectorAll("#deck, #filters, #headerStatusText, .detail-page")) el.textContent = "";
  const line = document.getElementById("signedOut");
  if (line) line.hidden = false;
  setDeckRefreshing(false);
}

// Then the sign-in page (the worker has already dropped the cached shell); at most once a minute.
function leaveForSignIn() {
  try {
    const last = Number(sessionStorage.getItem("steer_signin_at")) || 0;
    if (Date.now() - last < 60000) return;
    sessionStorage.setItem("steer_signin_at", String(Date.now()));
    location.replace("/");
  } catch (_) {}
}

// Another tab saw a 401: the epoch it moved reaches this one as a storage event, worker or no worker.
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("storage", ev => {
    if (ev.key !== STEER_AUTH_EPOCH_KEY || !ev.newValue || steerSignedOut) return;
    if (typeof purgeOfflineDataOnAuthFailure === "function") purgeOfflineDataOnAuthFailure();
    else onAuthRevoked();
  });
}

// An answer whose agent probes were stale asks once more after 3.5 s instead of the 10 s tick. One
// recheck per stale run (a fresh answer re-arms it), and any live answer first cancels a pending one.
const WAITING_RECHECK_MS = 3500;
let waitingRecheckTimer = null;
let waitingRecheckUsed = false;
function scheduleWaitingRecheck(meta) {
  if (waitingRecheckTimer) clearTimeout(waitingRecheckTimer);
  waitingRecheckTimer = null;
  if (!meta || meta.fresh !== false) {
    waitingRecheckUsed = false;
    return;
  }
  if (waitingRecheckUsed) return;
  waitingRecheckUsed = true;
  waitingRecheckTimer = setTimeout(() => {
    waitingRecheckTimer = null;
    if (!document.hidden) loadState(true);
  }, WAITING_RECHECK_MS);
}

// False for a stored copy or stale probes: un-probed rows stay in flight and the syncing cue shows.
function activityWaitingFresh() {
  if (activityFreshness === "cached") return false;
  return typeof lastActivityStateData === "undefined" || lastActivityStateData?.waiting_meta?.fresh !== false;
}

async function loadState(silent = false) {
  if (steerSignedOut || (document.hidden && !silent)) return;
  const headers = pushEndpoint ? { "X-Steer-Push-Endpoint": pushEndpoint } : {};
  const { deck, feedRev } = pollSections;
  if (balanceDeckRev && deck?.rev === balanceDeckRev) headers["X-Steer-Deck-Rev"] = balanceDeckRev;
  const light = deckFirst;
  const stateUrl = "/api/state" + (light ? "?feed=0" : feedRev ? "?feed_rev=" + encodeURIComponent(feedRev) : "");
  const authGen = () => (typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0);

  const hydrateOffline = async () => {
    noteLinkDown();
    const gen = authGen();
    const epoch = steerAuthEpoch();
    const rec = await loadOfflineSnapshot();
    // Offline: only the last confirmed session's deck, and only if no sign-out landed meanwhile.
    const session = confirmedSession();
    if (rec && rec.data && session && rec.session === session && gen === authGen() && epoch === steerAuthEpoch()) {
      await _applyStatePayload(rec.data, { fromCache: true, askedAt: rec.asked_at, session: rec.session });
      return;
    }
    renderOfflineStrip();
    if (!silent) toast("Offline. No saved deck yet.");
  };

  if (isDeviceOffline()) {
    await hydrateOffline();
    return;
  }

  // D441: the first call takes theme_boot.js's answer, bound to the auth epoch (generation 0) and device
  // session at dispatch: an answer from before any sign-out is never used.
  let early = typeof steerBootState !== "undefined" && typeof performance !== "undefined" && performance.now() < 10000 ? steerBootState : null;
  if (typeof steerBootState !== "undefined") steerBootState = null;
  if (early && (authGen() !== 0 || early.epoch !== steerAuthEpoch())) early = null;
  const reqAuthGen = early ? 0 : authGen();
  const reqEpoch = early ? early.epoch : steerAuthEpoch();
  const seq = ++stateReadSeq, dev = early ? early.dev : devSlot();
  const askedAt = Date.now() - (early ? performance.now() : 0);
  const current = () => !steerSignedOut && reqAuthGen === authGen() && reqEpoch === steerAuthEpoch() && seq >= stateReadTop;
  // On a first paint the stored deck is read (unpainted) during the request.
  const stored = knownCodes === null ? readStoredDeck() : null;
  const photoRead = early || typeof mixPhotoReadMark !== "function" ? 0 : mixPhotoReadMark();
  let res;
  try {
    res = await (early ? answerWithin(early.res, READ_LIMIT_MS, READ_BODY_LIMIT_MS)
      : fetchWithin(stateUrl, { headers }, READ_LIMIT_MS, READ_BODY_LIMIT_MS));
  } catch (netErr) {
    if (!current()) return;
    await hydrateOffline();
    return;
  }

  if (res.status === 401) {
    // The purge blanks every private view and leaves for the sign-in page (onAuthRevoked).
    if (typeof purgeOfflineDataOnAuthFailure === "function") await purgeOfflineDataOnAuthFailure();
    else onAuthRevoked();
    if (!silent) toast("Unauthorized — sign in required");
    return;
  }
  if (!res.ok) {
    if (!silent) toast("Offline or unauthorized");
    return;
  }
  if (!current()) return;
  const session = (res.headers && typeof res.headers.get === "function" && res.headers.get("X-Steer-Session")) || "";
  if (stored) {
    // The server has answered this session: its stored deck may paint while the body arrives.
    const rec = await stored;
    if (rec && session && rec.session === session && current() && knownCodes === null) {
      await _applyStatePayload(rec.data, { fromCache: true, askedAt: rec.asked_at, session: rec.session });
      // Still a cold boot: no "new card" banner for what the stored deck showed.
      knownCodes = null;
    }
  }
  let data = null;
  try { data = await res.json(); } catch (err) {
    if (current() && isFetchNetworkError(err)) return hydrateOffline(); // cut off part way
  }
  // A delayed pre-401 200 never refills IndexedDB or the UI after revocation.
  if (!current()) return;
  // Only a recognizable Steer state answer confirms this open (state.js); a 200 sign-in page, 204 or bad
  // body leaves it read-only.
  if (!/^[0-9a-f]{16}$/.test(session) || !data || !Array.isArray(data.items)) return;
  await confirmOpen();
  if (!current()) return;
  // Offline snapshots must be self-contained, including after an unchanged poll.
  if (data.balance_deck?.unchanged && data.balance_deck.rev === deck?.rev) data.balance_deck = deck;
  await fillFeed(data, stored, session);
  if (!current()) return;
  stateReadTop = seq;
  noteLinkUp(reqEpoch);
  const photoOk = [dev, session].includes(devSlot());
  rememberSession(session);
  if (await saveOfflineSnapshot(data, reqAuthGen, session, askedAt) === false) return;
  if (!current() || confirmedSession() !== session) return;
  await _applyStatePayload(data, { fromCache: false, photoRead: photoOk ? photoRead : null, seq, askedAt, session });
  // Queued work replays here, or in linkBack() (link.js): either way the server has just named this sign-in.
  if (!current() || confirmedSession() !== session || offlineDraining) return;
  if (offlineOutboxCache.some(r => isPendingAction(r) && dumpInSession(r))) drainOfflineOutbox().catch(() => {});
  else if (!light) prefetchCardImages(data.items, reqAuthGen); // images last, once the feed is in too
}

function b64uToUint8(b64u) {
  const pad = "=".repeat((4 - b64u.length % 4) % 4);
  const bin = atob((b64u + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(bin, c => c.charCodeAt(0));
}

function _pushUi(state) {
  if (typeof setPushUiState === "function") setPushUiState(state);
}

// D441: the worker also keeps the shell on the device, so it registers even without push support.
// A page the worker did not serve (first install or a new worker) asks it to store the shell.
function warmShellCache() {
  navigator.serviceWorker.ready.then(reg => {
    if (reg && reg.active) reg.active.postMessage({ type: "STEER_WARM_SHELL" });
  }).catch(() => {});
}

async function initPushUi() {
  if (!("serviceWorker" in navigator)) {
    _pushUi("unsupported");
    return;
  }
  try {
    navigator.serviceWorker.addEventListener("controllerchange", warmShellCache);
    const reg = await navigator.serviceWorker.register("/sw.js");
    if (!("PushManager" in window)) {
      _pushUi("unsupported");
      return;
    }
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

// Issue #4: the toggle lives in Settings › Notifications; the header bell only nudges while off/failing.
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
      toast(typeof pushPlatform === "function" && pushPlatform().ios
        ? "Notifications blocked in iOS Settings"
        : "Allow notifications for this site in your browser settings");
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

/* `owner` is the workspace of the row that was tapped (a History row, a Detail thread turn). A code can exist in two
 * workspaces, so Detail opens that workspace's card or says it is gone. It never shows the other workspace's card. */
async function openArchivedCard(code, expectedEpoch = null, owner = "") {
  const own = typeof owner === "string" ? owner : "";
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
    const res = await fetchWithin("/api/item/" + encodeURIComponent(clean) + (own ? "?owner=" + encodeURIComponent(own) : ""));
    if (reqEpoch !== viewEpoch) return false;
    if (res.status === 401) {
      location.reload();
      return false;
    }
    const item = res.ok ? await res.json() : null;
    if (reqEpoch !== viewEpoch) return false;
    // Not found, a code two workspaces share (409), or another workspace's card (?owner= ignored).
    if (!item || (own && item.owner !== own)) {
      _hideSystemPage(true, true);
      _hideDetailPage();
      _syncBodyOverflow();
      toast(`Card ${clean} is no longer available`);
      return false;
    }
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
  // Clear the persisted System view and overlays so a notification click always lands on the item
  _hideSystemPage(true);
  _syncBodyOverflow();
  closeLightbox();
  closeSnooze();
  if (composerExpanded) toggleComposerExpand(false);
  hideLiveBanner();
  // A card this page already holds opens at once; the deck catches up behind it.
  const fresh = Promise.resolve(loadState(true)).catch(() => {});
  if (!pageHoldsCard(code)) await fresh;
  if (reqEpoch !== viewEpoch) return false;
  // 1. Open card -> land on main feed scrolled right to the compact card so A/B/C is 1-tap ready
  if (allItems.some(i => i.code === code)) {
    _hideDetailPage();
    _hideYouPage(true);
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
  // 2. Parked action -> You › Later, scrolled to it
  if (Array.isArray(parkedActionItems) && parkedActionItems.some(i => i.code === code)) {
    revealInYouLater("parked-action-" + code, "actionsSection");
    return true;
  }
  // 3. Snoozed card -> You › Later, scrolled to it
  if (snoozedItems.some(i => i.code === code)) {
    revealInYouLater("snoozed-" + code, "snoozedSection");
    toast("Currently snoozed");
    return true;
  }
  // 3. Closed / answered / delivered -> read-only receipt from SQLite (or a safe missing-item fallback)
  return await openArchivedCard(code, reqEpoch);
}

async function parkActionCard(code, parked) {
  if (steerReadOnly()) return;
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

// Catch me up lives in catchup.js; this set (a workspace waiting in its Undo window or being sent) keeps the page busy.
const _catchupInFlight = new Map();  // workspace → the token of the one request that holds it

function canHideWaiting(code) {
  return waitingItems.some(item => item.code === code && item.delivery_status !== "queued");
}

// D496: the hide waits in the shared 6s Undo window (undo.js); Undo keeps the item with nothing sent.
function dismissWaiting(btn, code) {
  if (!canHideWaiting(code)) {
    btn.hidden = true;
    toast("This item can no longer be hidden from Waiting");
    return;
  }
  const reqEpoch = viewEpoch;
  btn.disabled = true;
  triggerHaptic();
  scheduleUndoable("Hiding from Waiting", { onUndo: () => { btn.disabled = false; }, onCommit: async live => {
    let ok = false;
    try {
      const res = await fetch("/api/waiting/dismiss", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ code }), keepalive: true });
      const data = await res.json().catch(() => null);
      ok = res.ok && data?.code === code && data.dismissed === true;  // only Steer's own acknowledgement
    } catch (_) {}
    if (!live()) return;  // heard after a sign-in change: touch nothing
    if (!ok) {
      btn.disabled = false;
      return undoNote("Could not hide from Waiting. Try again.");
    }
    // The hide is saved even if this refresh fails. The next poll can retry it.
    await loadState(true).catch(() => {});
    if (!live()) return;
    if (reqEpoch === viewEpoch) closeDetail();
    undoNote("Hidden from Waiting");
  } });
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

// Fleet's ↻: Agents also reloads /api/state (its Working rows); both tabs reload /api/system.
function refreshSystemManual() {
  return runManualRefresh("sysRefreshBtn", async () => {
    if (typeof isFleetPageOpen === "function" && isFleetPageOpen("agents")) await loadState(true);
    return openSystemPage(true);
  });
}
