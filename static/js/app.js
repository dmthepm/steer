// HS94: /api/state carries the Balance Deck with hidden cards already removed on the server.
// A poll that echoes our rev comes back without cards, so the text is only sent when the deck changes.
function ingestBalanceDeck(bd) {
  if (!bd || typeof bd !== "object" || bd.unchanged) return;
  const total = Number(bd.total);
  balanceDeckTotal = Number.isFinite(total) && total > 0 ? total : 0;
  if (!Array.isArray(bd.cards)) return;
  familyNotes = bd.cards.filter(c => c && typeof c.id === "string" && c.id && typeof c.text === "string" && c.text);
  balanceDeckRev = typeof bd.rev === "string" ? bd.rev : "";
}

function visibleFamilyNotes() {
  return familyNotes.filter(n => !balanceSuppressed.has(n.id));
}

function pickNextFamilyNote(forceNew = false) {
  const pool = visibleFamilyNotes();
  if (!pool.length) { currentFamilyNote = null; return null; }
  const curId = currentFamilyNote ? currentFamilyNote.id : null;
  const stillShown = curId ? pool.find(n => n.id === curId) : null;
  if (stillShown && !forceNew) { currentFamilyNote = stillShown; return stillShown; }
  const ids = new Set(pool.map(n => n.id));
  let seen = [];
  try { seen = JSON.parse(localStorage.getItem(FAMILY_SEEN_KEY) || "[]"); } catch (_) {}
  seen = Array.isArray(seen) ? seen.filter(id => ids.has(id)) : [];
  // Shuffle without repeats; never show the card just voted on again straight away.
  const notCurrent = n => pool.length === 1 || n.id !== curId;
  let avail = pool.filter(n => !seen.includes(n.id) && notCurrent(n));
  if (!avail.length) {
    seen = [];
    avail = pool.filter(notCurrent);
  }
  const chosen = avail[Math.floor(Math.random() * avail.length)];
  seen.push(chosen.id);
  try { localStorage.setItem(FAMILY_SEEN_KEY, JSON.stringify(seen)); } catch (_) {}
  currentFamilyNote = chosen;
  return chosen;
}

function isFamilyCardShown() {
  return activeOwner === "all" && !allItems.length;
}

// Resolves "ok", "refused" (the server judged the note to carry a credential; nothing was stored) or "failed".
async function postBalanceVote(body) {
  try {
    const res = await fetch("/api/balance-deck/vote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      keepalive: true,
    });
    if (res && res.ok) {  // only Steer's ack for this card counts
      const d = await res.json().catch(() => null);
      return d && d.ok === true && d.card_id === body.card_id ? "ok" : "failed";
    }
    if (res && res.status === 400) {
      const data = await res.json().catch(() => null);
      if (data && typeof data.error === "string" && data.error.startsWith("note refused")) return "refused";
    }
    return "failed";
  } catch (_) {
    return "failed";
  }
}

// HS630: an upvote is recorded and the quote stays; a new card comes when the deck next clears.
async function balanceUpvote(btn) {
  const card = currentFamilyNote;
  if (!card || balanceUpvoted.has(card.id)) return;
  balanceUpvoted.add(card.id);
  triggerHaptic();
  _markBalanceUp(btn, true);
  const result = await postBalanceVote({ card_id: card.id, vote: "up" });
  if (result !== "ok") {
    balanceUpvoted.delete(card.id);
    _markBalanceUp(document.querySelector(`#deck .empty-up`), false);
  }
  toast(result === "ok" ? "Saved — more like this" : "Couldn't save that vote");
}

function _markBalanceUp(btn, on) {
  if (!btn || !btn.classList) return;
  btn.classList.toggle("is-voted", on);
  btn.setAttribute("aria-pressed", String(on));
}

function openBalanceSheet() {
  const card = currentFamilyNote;
  if (!card) return;
  triggerHaptic();
  balanceSheetCardId = card.id;
  balanceReason = "";
  const sheet = document.getElementById("balanceSheet");
  const note = document.getElementById("balNote");
  if (note) note.value = "";
  (sheet.querySelectorAll(".bal-chip") || []).forEach(c => c.setAttribute("aria-pressed", "false"));
  sheet.hidden = false;
  sheet.setAttribute("aria-hidden", "false");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  const panel = document.getElementById("balSheetPanel");
  if (panel) panel.focus();
}

function closeBalanceSheet() {
  const sheet = document.getElementById("balanceSheet");
  sheet.hidden = true;
  sheet.setAttribute("aria-hidden", "true");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  balanceSheetCardId = null;
  balanceReason = "";
}

function toggleBalanceReason(chip) {
  const reason = chip && chip.dataset ? chip.dataset.reason : "";
  if (!BALANCE_REASONS.includes(reason)) return;
  balanceReason = balanceReason === reason ? "" : reason;
  triggerHaptic();
  const sheet = document.getElementById("balanceSheet");
  (sheet.querySelectorAll(".bal-chip") || []).forEach(c => {
    c.setAttribute("aria-pressed", c.dataset && c.dataset.reason === balanceReason ? "true" : "false");
  });
  chip.setAttribute("aria-pressed", balanceReason === reason ? "true" : "false");
}

function submitBalanceDownvote() {
  const cardId = balanceSheetCardId;
  if (!cardId) { closeBalanceSheet(); return; }
  const reason = BALANCE_REASONS.includes(balanceReason) ? balanceReason : "";
  const input = document.getElementById("balNote");
  const note = String((input && input.value) || "").replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, " ").trim().slice(0, 280);
  closeBalanceSheet();
  triggerHaptic();
  // Hidden here at once; the server keeps it hidden on every device and after reloads.
  balanceSuppressed.add(cardId);
  if (isFamilyCardShown()) renderEmptyFamilyCard(true, true);
  // D496: waits in the shared 6s Undo window (undo.js); Undo puts the card back unsent.
  const back = () => { balanceSuppressed.delete(cardId); if (isFamilyCardShown()) renderEmptyFamilyCard(true, true); };
  scheduleUndoable("Card hidden", { onUndo: back, onCommit: async live => {
    const result = await postBalanceVote({ card_id: cardId, vote: "down", reason, note });
    if (!live()) return;  // another sign-in: touch nothing
    // Refused: nothing was stored anywhere, so it comes back here too.
    if (result === "refused") { back(); undoNote("Not saved — that note looked like a secret"); }
    else if (result !== "ok") undoNote("Hidden here — feedback not saved");
  } });
}

function pickNextClearBrow(forceNew = false) {
  if (currentClearBrow && !forceNew) return currentClearBrow;
  const total = ALL_CLEAR_BROWS.length;
  let seen = [];
  try { seen = JSON.parse(localStorage.getItem(CLEAR_BROW_SEEN_KEY) || "[]"); } catch (_) {}
  if (!Array.isArray(seen)) seen = [];
  seen = seen.filter(i => Number.isInteger(i) && i >= 0 && i < total);
  const currentIdx = ALL_CLEAR_BROWS.indexOf(currentClearBrow);
  const lastIdx = currentIdx >= 0 ? currentIdx : (seen.length ? seen[seen.length - 1] : -1);
  let avail = [];
  for (let i = 0; i < total; i++) {
    if (!seen.includes(i) && i !== lastIdx) avail.push(i);
  }
  if (!avail.length) {
    // Wrap after the full set, never repeating the brow just shown.
    seen = [];
    for (let i = 0; i < total; i++) if (i !== lastIdx || total === 1) avail.push(i);
  }
  const chosenIdx = avail[Math.floor(Math.random() * avail.length)];
  seen.push(chosenIdx);
  try { localStorage.setItem(CLEAR_BROW_SEEN_KEY, JSON.stringify(seen)); } catch (_) {}
  currentClearBrow = ALL_CLEAR_BROWS[chosenIdx];
  return currentClearBrow;
}

function renderEmptyFamilyCard(forceNew = false, entering = false) {
  if (typeof maybeRenderMixFeedCard === "function" && maybeRenderMixFeedCard(forceNew, entering)) return;
  const deck = document.getElementById("deck");
  const note = pickNextFamilyNote(forceNew);
  const brow = pickNextClearBrow(forceNew);
  const enterCls = entering ? " is-entering" : "";
  const upvoted = Boolean(note && balanceUpvoted.has(note.id));
  // HS94 (D118): the header carries Balance Deck feedback; only Hide card (thumbs-down) replaces the card.
  const actions = note ? `
        <div class="empty-actions">
          <button class="empty-act empty-up${upvoted ? " is-voted" : ""}" type="button" aria-label="More like this" title="More like this" aria-pressed="${upvoted}" onclick="balanceUpvote(this)">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/></svg>
          </button>
          <button class="empty-act empty-down" type="button" aria-label="Less like this" title="Less like this" aria-haspopup="dialog" onclick="openBalanceSheet()">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 14V2"/><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"/></svg>
          </button>
        </div>` : "";
  const head = `
      <div class="empty-head">
        <div class="empty-kicker">${esc(brow)}</div>${actions}
      </div>`;
  if (!note) {
    // Cards exist but every one is hidden: one calm line until the weekly curation pass.
    const caughtUp = balanceDeckTotal > 0 || familyNotes.length > 0;
    deck.innerHTML = `
      <div class="empty${enterCls}">${head}
        <p class="empty-quote${caughtUp ? " is-caught-up" : ""}">${caughtUp ? esc(BALANCE_CAUGHT_UP) : "No open decisions right now."}</p>
        ${renderQuietPulseStrip()}
      </div>`;
    return;
  }
  const isLong = (note.text || "").length > 155;
  deck.innerHTML = `
    <div class="empty${enterCls}" data-card-id="${esc(note.id)}">${head}
      <p class="empty-quote ${isLong ? 'is-long' : ''}">${esc(note.text)}</p>
      ${note.author ? `<div class="empty-author">— ${esc(note.author)}</div>` : ''}
      ${renderQuietPulseStrip()}
    </div>`;
}

/* ---- Initial DOM & Window Event Wiring ---- */
function updateHeaderDate() {
  const now = new Date();
  const mainEl = document.getElementById("dateMain");
  const wkEl = document.getElementById("dateWeekday");
  if (mainEl) {
    mainEl.textContent = now.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  if (wkEl) {
    wkEl.textContent = now.toLocaleDateString(undefined, { weekday: "short" });
  }
}
updateHeaderDate();

if (window.visualViewport) {
  window.visualViewport.addEventListener("resize", updateDockKeyboardOffset);
  window.visualViewport.addEventListener("scroll", updateDockKeyboardOffset);
}
document.addEventListener("focusin", ev => {
  if (_isInlineEditable(ev.target)) {
    scheduleInputAboveKeyboard(ev.target);
  }
});
document.addEventListener("focusout", () => {
  setTimeout(updateDockKeyboardOffset, 120);
});

bindEdgeSwipeBack(document.getElementById("detailPage"), closeDetail);
bindEdgeSwipeBack(document.getElementById("sysPage"), closeSystemPage);
bindEdgeSwipeBack(document.getElementById("youPage"), youBack);
bindEdgeSwipeBack(document.getElementById("routinePage"), closeRoutineInspector);

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    if (typeof syncPendingUndoables === "function") syncPendingUndoables();
    handleForegroundResume();
  } else {
    markAppHidden();
    reportPresence(false);
  }
});
window.addEventListener("pagehide", () => {
  // Commit expired Undo entries only. Preserve the six-second Nudge deadline.
  if (typeof syncPendingUndoables === "function") syncPendingUndoables();
  markAppHidden();
  reportPresence(false);
});
window.addEventListener("pageshow", ev => {
  updateDockKeyboardOffset();
  if (typeof syncPendingUndoables === "function") syncPendingUndoables();
  if (ev.persisted) {
    viewEpoch++;
    const persisted = getPersistedView();
    if (!persisted.startsWith("system:")) _hideSystemPage(false);
    if (!persisted.startsWith("you")) _hideYouPage(false);
    _hideDetailPage();
    _syncBodyOverflow();
    handleForegroundResume({ persisted: true });
  }
});

const dumpInput = document.getElementById("dumpInput");
const composerEl = document.getElementById("composer");
// D441: the unsent draft is private, so it comes back only once this open is confirmed (confirmOpen,
// state.js). The composer was read-only until then, so the stored draft wins over anything in the field.
function restoreDumpDraft() {
  try { const saved = localStorage.getItem(DRAFT_KEY); if (saved) dumpInput.value = saved; } catch (_) {}
  syncComposer();
}
syncReadOnly();
dumpInput.addEventListener("input", e => {
  if (typeof promoteInlinePastedLinks === "function" && promoteInlinePastedLinks(dumpInput, dumpLinks, e)) {
    renderDumpAttachments();
  }
  syncComposer();
});
dumpInput.addEventListener("focus", () => {
  composerEl.classList.add("is-active");
  setTimeout(updateDockKeyboardOffset, 80);
});
dumpInput.addEventListener("blur", () => {
  setTimeout(() => {
    if (!composerEl.contains(document.activeElement)) {
      composerEl.classList.remove("is-active");
    }
  }, 120);
});
bindSubmitShortcut(dumpInput, submitDump);
dumpInput.addEventListener("keydown", e => {
  // An open Lightbox owns Escape.
  if (e.key === "Escape" && composerExpanded && !document.querySelector("#lightbox.open")) toggleComposerExpand(false);
});
dumpInput.addEventListener("paste", e => {
  const pastedFiles = clipboardFiles(e.clipboardData);
  if (pastedFiles.length) {
    e.preventDefault();
    addDumpFiles(pastedFiles);
    return;
  }
  if (interceptLinkPaste(e, dumpLinks)) {
    renderDumpAttachments();
    syncComposer();
  }
});
document.getElementById("dumpFileInput").addEventListener("change", e => {
  if (e.target.files && e.target.files.length) {
    addDumpFiles(e.target.files);
    e.target.value = "";
  }
});
composerEl.addEventListener("dragover", e => {
  e.preventDefault();
  composerEl.classList.add("drag-over");
});
composerEl.addEventListener("dragleave", e => {
  if (!composerEl.contains(e.relatedTarget)) composerEl.classList.remove("drag-over");
});
composerEl.addEventListener("drop", e => {
  e.preventDefault();
  composerEl.classList.remove("drag-over");
  if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
    addDumpFiles(e.dataTransfer.files);
  }
});
document.getElementById("dumpBtn").onclick = submitDump;
function bindQuickTagButtons() {
  document.querySelectorAll(".qtag").forEach(btn => {
    btn.onmousedown = e => e.preventDefault();
    btn.onclick = () => {
      const owner = btn.dataset.owner;
      selectedDumpOwner = selectedDumpOwner === owner ? null : owner;
      dumpOwnerUserSet = true;
      const qtags = document.getElementById("dumpQuickTags");
      if (selectedDumpOwner && qtags && typeof qtags.scrollTo === "function" && typeof btn.offsetLeft === "number") {
        const left = Math.max(0, btn.offsetLeft - 12);
        if (btn.offsetLeft < qtags.scrollLeft || (btn.offsetLeft + (btn.offsetWidth || 0)) > (qtags.scrollLeft + (qtags.clientWidth || 0) - 16)) {
          qtags.scrollTo({ left, behavior: "smooth" });
        }
      }
      triggerHaptic();
      dumpInput.focus();
      syncComposer();
    };
  });
}
bindQuickTagButtons();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.addEventListener("message", async ev => {
    if (ev.data && ev.data.type === "steer-auth-revoked") {
      if (typeof purgeOfflineDataOnAuthFailure === "function") {
        await purgeOfflineDataOnAuthFailure();
      }
      return;
    }
    if (ev.data && ev.data.type === "focus-card" && ev.data.code) {
      const msgEpoch = ++viewEpoch;
      await consumePendingNotificationNav();
      if (msgEpoch !== viewEpoch) return;
      await focusCard(ev.data.code, msgEpoch);
    }
  });
}

if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("online", () => {
    if (typeof offlineModeActive !== "undefined") offlineModeActive = false;
    if (typeof renderOfflineStrip === "function") renderOfflineStrip();
    syncReadOnly();
    // The server is asked first: loadState() replays the queue once its answer has arrived (D441).
    loadState(true);
  });
  window.addEventListener("offline", () => {
    if (typeof offlineModeActive !== "undefined") offlineModeActive = true;
    if (typeof renderOfflineStrip === "function") renderOfflineStrip();
    syncReadOnly();
  });
}

let deepLinked = false;
async function bootDeck() {
  const bootEpoch = viewEpoch;
  updateHeaderDate();
  // Loopback-only --demo skeleton preview: keep the boot skeleton intact for 390px visual checks.
  if (STEER_CONFIG && STEER_CONFIG.demo_mode && typeof location !== "undefined") {
    const dp = new URLSearchParams(location.search);
    if ((dp.get("demo_view") || "").trim().toLowerCase() === "skeleton") {
      const dTheme = (dp.get("demo_theme") || "").trim().toLowerCase();
      if (dTheme) applySteerTheme(dTheme);
      const dm = document.getElementById("dateMain");
      const dw = document.getElementById("dateWeekday");
      if (dm) dm.textContent = "";
      if (dw) dw.textContent = "";
      if (steerBootTimer) {
        clearTimeout(steerBootTimer);
        steerBootTimer = null;
      }
      document.documentElement.classList.add("is-booting");
      return;
    }
  }
  // The stored deck, the offline strip and the unsent draft paint inside loadState(), once this open's
  // sign-in is confirmed (confirmOpen, api.js).
  await loadState(true);
  const leftoverSkel = document.querySelector("#deck > .boot-skeleton");
  if (leftoverSkel) leftoverSkel.remove();
  steerBootReveal();
  // Loopback-only --demo view helpers (never active outside demo_mode)
  if (STEER_CONFIG && STEER_CONFIG.demo_mode && typeof location !== "undefined") {
    const dp = new URLSearchParams(location.search);
    const dTheme = (dp.get("demo_theme") || "").trim().toLowerCase();
    if (dTheme) applySteerTheme(dTheme);
    const dView = (dp.get("demo_view") || "").trim().toLowerCase();
    // Demo doors: any view doorForView knows (you, history, settings, fleet, agents, machine and older names).
    const demoDoor = window.SteerCore.doorForView(dView === "appearance" ? "settings" : dView);
    if (demoDoor.door) {
      for (const id of ["sysPage", "youPage"]) document.getElementById(id).style.transition = "none";
      if (demoDoor.door === "fleet") await openSystemPage(true, "", demoDoor.tab);
      else openYouPage(demoDoor.tab); // "settings" raises its sheet over Later
      if (demoDoor.tab === "settings") document.getElementById(dView === "appearance" ? "sysThemeCard" : "setPushSec")?.scrollIntoView?.({ block: "start" });
      return;
    }
    if (dView === "detail") {
      const dpEl = document.getElementById("detailPage");
      if (dpEl) dpEl.style.transition = "none";
      const target = allItems.find(i => String(i.context || "").includes("\n> ")) || allItems[0];
      if (target) await openDetail(target.code);
      return;
    }
    if (dView === "balance") {
      allItems = [];
      activeOwner = "all";
      renderFilters();
      renderDeck();
      return;
    }
    if (dView === "catalog") {
      renderDemoCatalog();
      return;
    }
  }
  initPushUi();
  refreshSystemDot();
  if (typeof syncThemePreference === "function") {
    let savedTheme = null;
    try { savedTheme = localStorage.getItem("steer_theme_v1"); } catch (_) {}
    syncThemePreference(savedTheme || "dither");
    try {
      matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => syncThemePreference(activeThemeKey()));
    } catch (_) {}
  }
  // Notification target (URL ?card= or SW pending-nav cache) strictly overrides any persisted door view
  const rawUrlCard = (new URLSearchParams(location.search).get("card") || "").trim().toUpperCase();
  const pendingCacheCard = await consumePendingNotificationNav();
  const notifCard = CARD_CODE_RE.test(rawUrlCard) ? rawUrlCard : pendingCacheCard;
  if (notifCard && !deepLinked) {
    deepLinked = true;
    try { history.replaceState({}, "", "/"); } catch (_) {}
    if (userChangedView || bootEpoch !== viewEpoch) return;
    const notifEpoch = ++viewEpoch;
    await focusCard(notifCard, notifEpoch);
    return;
  }
  // Ordinary reopen without a notification: restore the door (You or Fleet) if it was left open
  const persisted = getPersistedView();
  if (!userChangedView && bootEpoch === viewEpoch && isDoorView(persisted)) {
    openDoorView(persisted);
  }
}
function renderDemoCatalog() {
  if (!(STEER_CONFIG && STEER_CONFIG.demo_mode)) return;
  const deck = document.getElementById("deck");
  const filters = document.getElementById("filters");
  if (!deck) return;
  if (filters) filters.style.display = "none";
  const tokens = ["--bg", "--card", "--surface", "--border", "--ink", "--muted", "--approve", "--urgent-bar", "--action"];
  const themes = typeof STEER_THEMES !== "undefined" ? STEER_THEMES : ["dither", "kyoto", "paper"];
  const panel = document.createElement("section");
  panel.className = "cat-panel";
  panel.id = "demoCatalog";
  const paintSwatches = () => {
    const cs = getComputedStyle(document.documentElement);
    const cur = document.documentElement.getAttribute("data-theme") || "dither";
    panel.querySelectorAll(".cat-theme-btn").forEach(b => b.classList.toggle("active", b.dataset.theme === cur));
    const grid = panel.querySelector("#catSwatches");
    if (!grid) return;
    grid.innerHTML = tokens.map(t => {
      const val = cs.getPropertyValue(t).trim() || "—";
      return `<div class="cat-swatch"><div class="cat-chip-dot" style="background:var(${t})"></div><span class="cat-tok-name">${esc(t)}</span><span class="cat-tok-val">${esc(val)}</span></div>`;
    }).join("");
  };
  const receipt = typeof renderReceiptCard === "function"
    ? renderReceiptCard({ actor: "You replied", meta: "just now", text: "Approved Option A — keep zero-build tokens and run the 390px visual gate before release." })
    : "";
  panel.innerHTML = `
    <div class="cat-head"><h2 class="cat-title">Design System &amp; State Catalog</h2><span class="cat-sub">390px · --demo</span></div>
    <div class="cat-themes">${themes.map(t => `<button class="chip cat-theme-btn" type="button" data-theme="${esc(t)}">${esc(t[0].toUpperCase() + t.slice(1))}</button>`).join("")}</div>
    <div class="cat-sec-h">Semantic Tokens</div>
    <div class="cat-swatches" id="catSwatches"></div>
    <div class="cat-sec-h">Micro-States &amp; Primitives</div>
    <div class="home-activity-pill" role="presentation"><span class="hap-dot"></span><span class="hap-text">2 working · 1 later</span><span class="hap-chev">›</span></div>
    ${receipt}
    <div class="skel-card"><div class="skel-meta"><span class="skel-bar skel-w-badge"></span><span class="skel-bar skel-w-time"></span></div><div class="skel-bar skel-title skel-w-lg"></div><div class="skel-bar skel-body skel-w-full"></div></div>
    ${needsYouHtml(lastSystemData = { alerts: ["Memory 91%", "Disk / at 92%", "Product orchestrator offline", "Host swap high", "Spend cap reached", "Blocked: agent waiting"].slice(0, Number(new URLSearchParams(location.search).get("demo_needs")) || 6) })}
    ${demoCatalogTeamsHtml()}
    <div class="cat-sec-h">System &amp; Routine Tiles</div>
    <div class="tile-grid">
      <div class="tile is-ok"><span class="tile-top"><span class="tile-dot"></span><span class="tile-label">CPU</span></span><span class="tile-value">Calm</span><span class="tile-bar"><span class="tile-fill" style="width:12%"></span></span><span class="tile-detail">3.5% of 12 cores</span></div>
      <div class="tile is-warn"><span class="tile-top"><span class="tile-dot"></span><span class="tile-label">MODEL POOL</span></span><span class="tile-value">68%</span><span class="tile-bar"><span class="tile-fill" style="width:68%"></span><span class="tile-pace" style="left:52%"></span></span><span class="tile-detail">resets 2h 14m</span></div>
    </div>
    <div class="cat-sec-h">Live Card Primitives</div>`;
  panel.addEventListener("click", (e) => {
    const btn = e.target.closest(".cat-theme-btn");
    if (!btn) return;
    applySteerTheme(btn.dataset.theme);
    paintSwatches();
  });
  deck.parentNode.insertBefore(panel, deck);
  paintSwatches();
}

// The deck boots once the shared core (/shared/steer_core.js) loads; if it cannot, #bootError says so.
function showSteerBootError() {
  steerBootReveal();
  document.querySelector("#deck > .boot-skeleton")?.remove();
  const el = document.getElementById("bootError");
  if (el) el.hidden = false;
}

function startSteer(core) {
  window.SteerCore = core;
  applyClientConfig(STEER_CONFIG);
  bootDeck();
  setInterval(() => loadState(false), 10000);
  setInterval(() => { if (!document.hidden && pushEndpoint) reportPresence(true); }, 15000);
  setInterval(() => { if (!document.hidden) refreshSystemDot(); }, 45000);
}

import(steerCoreUrl()).then(startSteer, showSteerBootError);
