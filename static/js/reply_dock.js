// One reply dock for every card. Steer… / Reply on an open card (Home deck or Card Detail) and Follow-up on a
// closed card raise ONE .composer-dock: the same pill as Home and the contextual composer (composerPillHtml +
// initComposerDock), so updateDockKeyboardOffset keeps its last line and ↑ clear of the iOS keyboard bar.
//
//   - Home: it stands in for the Brain Dump dock (CSS hides #composerDock while it is up); × / Send / Esc bring it back.
//   - Card Detail: it sits in the sheet's flex column like the contextual composer; the nav's `>_` swaps one for
//     the other, so a screen never holds two docks.
//   - Quick-Steer chips sit above the pill on an open card: a send chip fires quickSteer (6s Undo) and closes the
//     dock; "A + note…" fills "A — " and focuses the input.
//   - Drafts are kept per card code (text in sessionStorage, files and links in memory); × keeps them, Send clears
//     them. A held follow-up keeps its draft in the dock.
//   - Steer / Reply go through decide(code, "steer", …), whose per-card inFlightCodes guard is released as soon
//     as /api/decide settles; Follow-up posts /api/dump with parent_code under its own guard, released the same way.
//
// Triggers carry data-reply-code / data-reply-mode and are wired by one delegated listener: no inline onclick.

const REPLY_DRAFT_PREFIX = "steer_reply_draft:";
const REPLY_MAX = 4000;
const REPLY_WORDS = { steer: "Steer", reply: "Reply", followup: "Follow-up" };
const REPLY_PLUS_SVG = `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>`;
let replyDock = null; // { code, mode, item, page, dock }
const replyBusy = new Set();
const replyDraftRev = new Map();
const replyPins = new Map();
let _rdRevSeq = 0;

function _rdRev(code) { return replyDraftRev.get(code) || 0; }
function _rdBumpRev(code) {
  const next = ++_rdRevSeq;
  replyDraftRev.set(code, next);
  return next;
}

function _rdItem(code) {
  return typeof _qsItem === "function" ? _qsItem(code) : null;
}

/** The trigger word an open card shows: Reply on an Action / FYI / Alert without options, else Steer. */
function replyModeFor(item) {
  const opts = item && Array.isArray(item.options) ? item.options : [];
  if (!opts.length && item && (item.kind === "action" || item.kind === "notice" || item.alert_meta)) return "reply";
  return "steer";
}

function _rdKey(code) { return REPLY_DRAFT_PREFIX + code; }

function _rdDraft(code) {
  try { return String(sessionStorage.getItem(_rdKey(code)) || ""); } catch (_) { return ""; }
}

function _rdSetDraft(code, text) {
  const prev = _rdDraft(code);
  const t = String(text || "").slice(0, REPLY_MAX);
  const next = t.trim() ? t : "";
  if (next !== prev) _rdBumpRev(code);
  try {
    if (next) sessionStorage.setItem(_rdKey(code), next);
    else sessionStorage.removeItem(_rdKey(code));
  } catch (_) {}
}

function _rdSameList(a, b) {
  const la = Array.isArray(a) ? a : [];
  const lb = Array.isArray(b) ? b : [];
  if (la.length !== lb.length) return false;
  for (let i = 0; i < la.length; i++) if (la[i] !== lb[i]) return false;
  return true;
}

function _rdSnapDraft(st) {
  const ta = _rdTa(st);
  const f = _rdFiles(st.code);
  return { rev: _rdRev(st.code), rawText: ta ? ta.value : "", savedText: _rdDraft(st.code), attachments: f.attachments, links: f.links };
}

function _rdMatchesDraft(code, snap, st) {
  if (_rdRev(code) !== snap.rev || _rdDraft(code) !== snap.savedText) return false;
  if (replyDock === st) {
    const ta = _rdTa(st);
    if (ta && ta.value !== snap.rawText) return false;
  }
  const cur = _rdFiles(code);
  return _rdSameList(cur.attachments, snap.attachments) && _rdSameList(cur.links, snap.links);
}

function _rdHas(code) {
  const f = _rdFiles(code);
  return Boolean(_rdDraft(code).trim() || f.attachments.length || f.links.length);
}

function _rdFiles(code) {
  return { attachments: (steerAttachments[code] || []).slice(), links: (steerLinks[code] || []).slice() };
}

function _rdClearFiles(code) {
  delete steerAttachments[code];
  delete steerLinks[code];
  if (typeof renderSteerAttachments === "function") renderSteerAttachments(code);
}

function _rdPlaceholder(mode, owner) {
  if (mode === "followup") return `Write a note to ${owner}…`;
  return mode === "reply" ? `Reply to ${owner}…` : `Tell ${owner} how to handle this…`;
}

function _rdHtml(st) {
  const code = st.code;
  const word = REPLY_WORDS[st.mode];
  const owner = ownerName(st.item.owner);
  const region = `${word} on ${code} for ${owner}`;
  const top = st.mode === "followup" ? `<div class="fu-stashed-bar" hidden></div>` : renderQuickSteerRow(st.item, Boolean(st.page));
  const inDetail = Boolean(st.page);
  const pill = composerPillHtml({
    id: `steer-in-${code}`, sendId: "replySend", max: REPLY_MAX, label: region,
    placeholder: _rdPlaceholder(st.mode, owner), sendLabel: `Send ${word.toLowerCase()} to ${owner}`,
    targets: inDetail ? "" : ownerChipHtml(st.item.owner, "ctx-target"),
    attach: `<button class="attach-circle" type="button" data-reply-attach aria-label="Attach image or file" title="Attach image or file">${REPLY_PLUS_SVG}</button>`,
    ctx: inDetail ? { label: word, removable: true, arrow: false } : { label: `${code} · ${word}`, removable: true },
  }).replace(`<div class="composer-row">`, `<div class="composer-attach-bar" id="steer-att-${esc(code)}"></div><div class="composer-row">`);
  return `<form class="composer-dock ctx-dock reply-dock${st.page ? "" : " is-home"}" role="region" aria-label="${esc(region)}" autocomplete="off" data-reply-dock="${esc(code)}">
      <div class="ctx-grab" aria-hidden="true"><span></span></div>
      ${top}
      ${pill}
      <input type="file" accept="image/*,.md,.markdown,.txt,.pdf,.docx,.xlsx,.pptx,.csv,.json,application/pdf,text/csv,application/json,text/markdown,text/plain" multiple hidden data-reply-files />
      <span class="ctx-live" role="status" aria-live="polite"></span>
    </form>`;
}

function _rdTa(st) {
  return st && st.dock ? st.dock.querySelector("textarea") : null;
}

/** Ready state counts files and links as content, so ↑ lights up for a photo-only reply. */
function _rdSync(st) {
  const ta = _rdTa(st);
  if (!ta) return;
  const f = _rdFiles(st.code);
  const has = Boolean(ta.value.trim() || f.attachments.length || f.links.length);
  const box = st.dock.querySelector(".composer");
  const send = st.dock.querySelector(".send-circle");
  if (box) box.classList.toggle("has-text", has);
  if (send) send.classList.toggle("ready", has);
}

function _rdTrigger(st) {
  const root = st.page || document.getElementById("deck") || document;
  if (!root || typeof root.querySelector !== "function") return null;
  return root.querySelector(`[data-reply-code="${CSS.escape(st.code)}"][data-reply-mode="${CSS.escape(st.mode)}"]`);
}

/** The trigger that owns the open dock wears the screen's one accent ring. */
function _rdMark(st, on) {
  const t = _rdTrigger(st);
  if (!t) return;
  t.classList.toggle("is-ctx-on", on);
  t.setAttribute("aria-expanded", on ? "true" : "false");
}

function _rdFocus(el) {
  if (el) try { el.focus({ preventScroll: true }); } catch (_) {}
}

function _rdBind(st) {
  const d = st.dock;
  const ta = _rdTa(st);
  const files = d.querySelector("[data-reply-files]");
  d.addEventListener("submit", submitReplyDock);
  d.addEventListener("click", ev => {
    const t = ev.target && typeof ev.target.closest === "function" ? ev.target : null;
    if (!t) return;
    if (t.closest("[data-ctx-x]")) { ev.preventDefault(); closeReplyDock(); return; }
    if (t.closest("[data-reply-attach]") && files) { ev.preventDefault(); files.click(); }
  });
  if (files) {
    files.addEventListener("change", () => {
      if (files.files && files.files.length) {
        _rdBumpRev(st.code);
        addSteerFiles(st.code, files.files).then(() => { _rdBumpRev(st.code); _rdSync(st); });
      }
      files.value = "";
    });
  }
  d.addEventListener("keydown", ev => {
    if (ev.key !== "Escape" || d.classList.contains("is-expanded") || document.querySelector("#lightbox.open")) return;
    ev.preventDefault();
    ev.stopPropagation();
    closeReplyDock();
  });
  if (ta) {
    ta.addEventListener("input", e => {
      const links = steerLinks[st.code] || (steerLinks[st.code] = []);
      if (typeof promoteInlinePastedLinks === "function" && promoteInlinePastedLinks(ta, links, e)) {
        _rdBumpRev(st.code);
        renderSteerAttachments(st.code);
      }
      if (!links.length) delete steerLinks[st.code];
      _rdSetDraft(st.code, ta.value);
      _rdSync(st);
    });
    bindSteerInput(ta, st.code, () => { _rdBumpRev(st.code); _rdSync(st); });
  }
  const box = d.querySelector(".composer");
  if (box) {
    box.addEventListener("dragover", e => { e.preventDefault(); box.classList.add("drag-over"); });
    box.addEventListener("dragleave", e => { if (!box.contains(e.relatedTarget)) box.classList.remove("drag-over"); });
    box.addEventListener("drop", e => {
      e.preventDefault();
      box.classList.remove("drag-over");
      const dt = e.dataTransfer;
      if (dt && dt.files && dt.files.length) {
        _rdBumpRev(st.code);
        addSteerFiles(st.code, dt.files).then(() => { _rdBumpRev(st.code); _rdSync(st); });
      }
    });
  }
  const grab = d.querySelector(".ctx-grab");
  let y0 = null;
  if (grab) {
    grab.addEventListener("touchstart", e => { y0 = e.touches && e.touches.length === 1 ? e.touches[0].clientY : null; }, { passive: true });
    grab.addEventListener("touchend", e => {
      const t = e.changedTouches && e.changedTouches[0];
      if (y0 !== null && t && t.clientY - y0 > 40) closeReplyDock();
      y0 = null;
    }, { passive: true });
  }
}

/**
 * Raise the reply dock for `code`. mode: "steer" | "reply" (open card) or "followup" (closed card); page: the open
 * Card Detail sheet, or null for Home. focus: true from an explicit typing CTA (opens the keyboard), false from a
 * restore. A second tap on the same trigger keeps the dock; any other card swaps it (the old draft is kept).
 */
function openReplyDock(code, mode = "steer", { page = null, focus = true } = {}) {
  const item = _rdItem(code);
  if (!item || !REPLY_WORDS[mode] || typeof composerPillHtml !== "function") return false;
  const live = replyDock && replyDock.dock && replyDock.dock.isConnected ? replyDock : null;
  if (live && live.code === code && live.mode === mode && live.page === page) {
    if (focus) _rdFocus(_rdTa(live));
    return true;
  }
  closeReplyDock({ restoreFocus: false });
  if (typeof closeContextComposer === "function") closeContextComposer({ restoreFocus: false });
  if (!replyPins.has(code) || !_rdHas(code)) replyPins.set(code, item.revision_count);
  const st = { code, mode, item, page, dock: null };
  const holder = document.createElement("div");
  holder.innerHTML = _rdHtml(st);
  st.dock = holder.firstElementChild;
  (page || document.body).appendChild(st.dock);
  replyDock = st;
  _rdBind(st);
  initComposerDock(st.dock, { submit: submitReplyDock, enterSends: true });
  const ta = _rdTa(st);
  const draft = _rdDraft(code);
  if (draft && ta) setComposerText(ta, draft);
  renderSteerAttachments(code);
  if (mode === "followup") _rdFollowUpState(st);
  _rdSync(st);
  _rdMark(st, true);
  if (!page) {
    const card = document.getElementById("card-" + code);
    if (card && typeof card.scrollIntoView === "function") card.scrollIntoView({ block: "nearest" });
  }
  // Haptic first: it clicks a hidden <label>, which would otherwise take focus from the input.
  if (typeof triggerHaptic === "function") triggerHaptic();
  _rdFocus(focus ? ta : st.dock.querySelector(".ctx-pill"));
  const liveEl = st.dock.querySelector(".ctx-live");
  if (liveEl) liveEl.textContent = `${REPLY_WORDS[mode]} · ${code}`;
  if (typeof updateDockKeyboardOffset === "function") updateDockKeyboardOffset({ skipActiveScroll: true });
  return true;
}

/** Close the dock; its text stays as the card's draft and its files stay in memory. */
function closeReplyDock({ restoreFocus = true } = {}) {
  const st = replyDock;
  if (!st) return;
  replyDock = null;
  const ta = _rdTa(st);
  if (ta && st.dock.isConnected) _rdSetDraft(st.code, ta.value);
  const host = st.dock.parentElement;
  st.dock.remove();
  if (host && host.style) host.style.removeProperty("--dock-h");
  _rdMark(st, false);
  if (restoreFocus) _rdFocus(_rdTrigger(st));
}

/** After the feed re-renders: a Home dock whose card left the deck steps aside (draft kept); the ring comes back. */
function syncReplyDock() {
  const st = replyDock;
  if (!st) return;
  if (!st.dock.isConnected) { replyDock = null; return; }
  if (!st.page && !document.getElementById("card-" + st.code)) { closeReplyDock({ restoreFocus: false }); return; }
  _rdMark(st, true);
}

/** A Quick-Steer chip that only fills ("A + note…"): seed its "A — " note ahead of any typed text, open the keyboard. */
function prefillSteer(code, inDetail, prefix) {
  const page = inDetail ? document.getElementById("detailPage") : null;
  if (!replyDock || replyDock.code !== code) openReplyDock(code, replyModeFor(_rdItem(code)), { page, focus: false });
  const ta = replyDock && replyDock.code === code ? _rdTa(replyDock) : null;
  if (!ta) return;
  const next = window.SteerCore.seedReplyDraft(prefix, ta.value, REPLY_MAX);
  if (next !== ta.value) setComposerText(ta, next);
  _rdSetDraft(code, ta.value);
  _rdSync(replyDock);
  _rdFocus(ta);
  try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (_) {}
}

async function submitReplyDock(ev) {
  if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
  const st = replyDock;
  const ta = _rdTa(st);
  if (!st || !ta) return;
  const text = ta.value.trim().slice(0, REPLY_MAX);
  const { attachments, links } = _rdFiles(st.code);
  if (!text && !attachments.length && !links.length) return;
  if (st.mode === "followup") return _rdSendFollowUp(st, text, attachments, links);
  // decide() holds inFlightCodes for this card until /api/decide settles (never across its loadState).
  if (typeof inFlightCodes !== "undefined" && inFlightCodes.has(st.code)) return;
  setComposerText(ta, "");
  _rdSetDraft(st.code, "");
  _rdClearFiles(st.code);
  closeReplyDock({ restoreFocus: false });
  const rev = replyPins.get(st.code);
  replyPins.delete(st.code);
  await decide(st.code, "steer", text, attachments, links, { intent: "steer", rev });
}

/** Undo / a failed send: the steer returns once, after any newer draft, pinned as sent; its dock rises. */
function restoreReplyDraft(code, draft, hold) {
  if (!draft) return;
  const atts = Array.isArray(draft.attachments) ? draft.attachments : [];
  const links = Array.isArray(draft.links) ? draft.links : [];
  const note = String(draft.note || "").trim();
  const pin = replyPins.get(code);
  if (draft.rev >= 1) replyPins.set(code, _rdHas(code) && pin < draft.rev ? pin : draft.rev);
  if (atts.length) { steerAttachments[code] = [...new Set([...(steerAttachments[code] || []), ...atts])]; _rdBumpRev(code); }
  if (links.length) { steerLinks[code] = [...new Set([...(steerLinks[code] || []), ...links])]; _rdBumpRev(code); }
  const live = replyDock && replyDock.code === code ? replyDock : null;
  const cur = live ? _rdTa(live).value : _rdDraft(code);
  if (note && !cur.includes(note)) _rdSetDraft(code, cur.trim() ? `${cur.trimEnd()}\n\n${note}` : note);
  if (live) {
    setComposerText(_rdTa(live), _rdDraft(code));
    renderSteerAttachments(code);
    _rdSync(live);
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
  if (replyDock && replyDock.code === code) replyPins.set(code, item.revision_count);
}

async function _rdSendFollowUp(st, text, attachments, links) {
  const code = st.code;
  if (replyBusy.has(code)) return;
  const submitted = _rdSnapDraft(st);
  replyBusy.add(code);
  const epoch = viewEpoch;
  const send = st.dock.querySelector(".send-circle");
  if (send) send.disabled = true;
  if (typeof triggerHaptic === "function") triggerHaptic();
  const payload = { owner: st.item.owner, parent_code: code, text, delay_seconds: UNDO_WINDOW_SECONDS };
  if (links.length) payload.links = links.slice();
  let data = null;
  try {
    data = await postDump(payload, attachments);
  } catch (e) {
    toast("Error: " + ((e && e.message) || "send failed"), null, 4500);
    return;
  } finally {
    // Released the moment the POST settles, before any refresh.
    replyBusy.delete(code);
    if (send) send.disabled = false;
  }
  if (data && data.status === "held") {
    // A held follow-up keeps its draft in the dock and says why for 6s.
    toast(formatDumpToast(data, true), null, 6000);
    return;
  }
  // Clear only the exact submitted draft version: never erase edits, new attachments, or a draft saved on close.
  const sameDraft = _rdMatchesDraft(code, submitted, st);
  if (sameDraft) {
    if (replyDock === st) {
      setComposerText(_rdTa(st), "");
      _rdSetDraft(code, "");
      _rdClearFiles(code);
      closeReplyDock({ restoreFocus: false });
    } else if (!replyDock || replyDock.code !== code) {
      _rdSetDraft(code, "");
      _rdClearFiles(code);
    }
  }
  _rdFollowUpUndo(code, data || {}, { text, attachments, links });
  const keepOpen = replyDock === st && !sameDraft;
  if (!keepOpen && epoch === viewEpoch && data && data.status === "routed" && typeof openArchivedCard === "function") {
    // The card's own workspace rides along: a code two workspaces share reopens this card, not a 409 that closes Detail.
    openArchivedCard(code, epoch, st.item.owner).then(ok => {
      const title = ok && viewEpoch === epoch + 1 ? document.getElementById("threadTitle") : null;
      if (title) title.scrollIntoView({ block: "nearest" });
    }, () => {});
  }
  if (typeof loadState === "function") Promise.resolve(loadState(true)).catch(() => {});
}

function _rdFollowUpUndo(code, data, draft) {
  const codes = Array.isArray(data.undo_codes) && data.undo_codes.length
    ? data.undo_codes.filter(Boolean)
    : (Array.isArray(data.routes) ? data.routes.filter(r => r && r.action === "route" && r.code).map(r => r.code) : []);
  const token = String(data.undo_token || "");
  if (!codes.length || !token) {
    toast(formatDumpToast(data, true));
    return;
  }
  const summary = data.status === "routed" ? formatDumpUndoSummary(data, true) : formatDumpToast(data, true);
  showUndoToast(summary, async () => {
    try {
      const res = await fetch("/api/dump/undo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ codes, undo_token: token }),
      });
      let out = {};
      try { out = JSON.parse(await res.text()); } catch (_) {}
      if (res.status === 409) {
        toast("Already sent — too late to undo");
        await loadState(true).catch(() => {});
        return;
      }
      if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
      // Never rebuild Detail here: the cancelled draft goes back into this card's Follow-up dock when it is
      // empty; a newer draft wins and the cancelled one waits in the dock's Restore / Discard strip.
      if (activeDetailCode === code && !(replyDock && replyDock.code === code)) {
        openReplyDock(code, "followup", { page: document.getElementById("detailPage"), focus: false });
      }
      const live = replyDock && replyDock.code === code && replyDock.mode === "followup" ? replyDock.dock : null;
      const outcome = _applyFollowUpUndoInPlace(live, code, draft, codes, document);
      toast(outcome.preservedNewer ? "Follow-up cancelled — kept newer draft" : "Follow-up cancelled");
      await loadState(true).catch(() => {});
    } catch (e) {
      toast("Could not undo: " + e.message);
      await loadState(true).catch(() => {});
    }
  }, UNDO_WINDOW_MS);
}

/** The Follow-up dock's draft API for the cancelled-draft stash (api.js _applyFollowUpUndoInPlace). */
function _rdFollowUpState(st) {
  const d = st.dock;
  const code = st.code;
  const ta = _rdTa(st);
  const bar = d.querySelector(".fu-stashed-bar");
  const renderStashed = () => {
    if (!bar) return;
    const list = getCancelledFollowUpDrafts(code);
    bar.hidden = !list.length;
    bar.innerHTML = list.map((x, idx) => {
      const extras = [];
      if (x.attachments.length) extras.push(`${x.attachments.length} file${x.attachments.length === 1 ? "" : "s"}`);
      if (x.links.length) extras.push(`${x.links.length} link${x.links.length === 1 ? "" : "s"}`);
      const snip = x.text ? (x.text.length > 36 ? x.text.slice(0, 36) + "…" : x.text) : "";
      const summary = [snip ? `“${snip}”` : "", extras.join(", ")].filter(Boolean).join(" · ") || "Cancelled draft";
      return `<div class="fu-stashed-item"><span class="fu-stashed-txt">Cancelled: ${esc(summary)}</span>
        <span class="fu-stashed-acts"><button class="fu-stashed-btn" type="button" data-stashed-restore="${idx}">Restore</button>
        <button class="fu-stashed-btn is-discard" type="button" data-stashed-discard="${idx}">Discard</button></span></div>`;
    }).join("");
  };
  d._followUpState = {
    code,
    isOccupied: () => {
      const f = _rdFiles(code);
      return Boolean(replyBusy.has(code) || ta.value.trim() || f.attachments.length || f.links.length);
    },
    getDraft: () => ({ text: ta.value, ..._rdFiles(code) }),
    loadDraft: draft => {
      setComposerText(ta, String((draft && draft.text) || ""));
      const atts = (draft && draft.attachments) || [];
      const links = (draft && draft.links) || [];
      if (atts.length) steerAttachments[code] = atts.slice(); else delete steerAttachments[code];
      if (links.length) steerLinks[code] = links.slice(); else delete steerLinks[code];
      _rdBumpRev(code);
      renderSteerAttachments(code);
      _rdSetDraft(code, ta.value);
      _rdSync(st);
    },
    renderStashed,
  };
  if (bar) {
    bar.addEventListener("click", ev => {
      const t = ev.target && typeof ev.target.closest === "function" ? ev.target : null;
      const restore = t && t.closest("[data-stashed-restore]");
      const discard = t && t.closest("[data-stashed-discard]");
      if (restore) _restoreStashedFollowUpDraft(d, code, Number(restore.dataset.stashedRestore));
      else if (discard) _discardStashedFollowUpDraft(d, code, Number(discard.dataset.stashedDiscard));
    });
  }
  renderStashed();
}

// One delegated listener for every Steer… / Reply / Follow-up trigger. A second tap on the owning trigger closes.
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("click", ev => {
    const t = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-reply-code][data-reply-mode]") : null;
    if (!t || t.closest(".composer-dock")) return;
    ev.preventDefault();
    const page = t.closest(".detail-page.open");
    const { replyCode, replyMode } = t.dataset;
    if (replyDock && replyDock.code === replyCode && replyDock.mode === replyMode && replyDock.page === page) {
      closeReplyDock();
      return;
    }
    openReplyDock(replyCode, replyMode, { page, focus: true });
  });
}
