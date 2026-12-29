/* ---- You: the operator's own door (Later on top, then History › and Settings ›) + the Working row ----
 * Home is the deck plus two header doors whose labels never change: You and Fleet (system.js).
 *   Later    parked My Actions + Snoozed cards (Move to deck, Wake, open Detail)
 *   History  a subview of You: one row per thread, one card per workspace (tap a row for its Detail)
 *   Settings the settings sheet (settings.js) rises over You; Done returns to the Settings row
 * Working rows (agents we are waiting on: live elapsed, Nudge + Undo) are drawn here and ride inside their
 * workspace's card in Fleet › Agents (teams.js). #youPage sits under #detailPage in the DOM, so a row opens
 * Detail on top and Back returns here.
 */
const YOU_SECTIONS = ["later", "history"];
let youSection = "later";
let lastActivityStateData = null;
const nudgePendingCodes = new Set();

const ACT_ROW_CHEV = `<svg class="row-chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>`;

function activityCounts() {
  return window.SteerCore.activityCounts({ waiting: waitingItems, parkedActions: parkedActionItems, snoozed: snoozedItems, recentStats: recentStatsCache, activity: histState(), waitingFresh: globalThis.activityWaitingFresh?.() !== false });
}

function _setText(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

function _setHidden(id, hidden) {
  const el = document.getElementById(id);
  if (el) el.hidden = !!hidden;
}

/** The two doors, Home's Working shortcut, the Agents tab count, You's counts and empty state. Cheap; safe on every render. */
function renderActivityChrome() {
  const c = activityCounts();
  if (typeof updateDoors === "function") updateDoors();
  // Under the Balance Deck only (CSS): "3 working · 1 waiting ›" opens Fleet › Agents.
  const pill = document.getElementById("homeActivityPill");
  if (pill) {
    const text = c.working ? window.SteerCore.workingPillLabel(c) : "";
    pill.hidden = !text;
    pill.classList.toggle("is-working", Boolean(text));
    pill.classList.toggle("is-syncing", !!text && c.syncing);
    pill.setAttribute("aria-label", text ? `Agents: ${text}${c.syncing ? ", updating" : ""}` : "Agents");
    _setText("homeActivityText", text);
    _setHidden("homeActivityDot", !text);
  }
  _setText("sysSegCount-agents", c.working ? String(c.working) : "");
  _setText("laterCount", c.later ? String(c.later) : "");
  _setText("youHistorySub", c.history ? `${window.SteerCore.historyThreadsLabel(c.history)} · by workspace` : "Your decisions, by workspace");
  _setHidden("laterEmpty", c.later > 0);
  const laterPane = document.getElementById("actPaneLater");
  if (laterPane && laterPane.classList) laterPane.classList.toggle("is-mixed", c.parked > 0 && c.snoozed > 0);
}

/* ---- Working ---- */
const NO_ACK_AFTER_MS = 2 * 60 * 1000;

function _fmtWaitDur(iso) {
  return window.SteerCore.waitDurLabel(iso);
}

function _nudgeButtonHtml(w, ownerLbl) {
  if (w.delivery_status === "queued") return "";
  const inCooldown = !!(w.nudge_cooldown_until && Date.parse(w.nudge_cooldown_until) > Date.now());
  const nudged = inCooldown || nudgePendingCodes.has(w.code);
  return `<button class="btn-wait-nudge ${nudged ? "is-nudged" : ""}" type="button" data-nudge-code="${esc(w.code)}" data-owner-label="${esc(ownerLbl)}" ${nudged ? "disabled" : ""} onclick="nudgeWaiting(event, this.dataset.nudgeCode, this.dataset.ownerLabel)">${nudged ? "Nudged" : "Nudge"}</button>`;
}

/* D284: one Working row reads top-down as topic › what the agent said › what you said.
 * The agent's latest status is the hero (full width, accent rail, up to 3 lines); each age sits beside its speaker. */
function renderWaitingRow(w, inWaits = false) {
  const isDump = w.kind === "dump";
  const core = window.SteerCore, due = core.workingDueState(w);
  const { title, preview } = core.workingRowText(w, DUMP_SUBJECT_SENTINEL);
  const ownerLbl = ownerName(w.owner);
  const targetRole = (w.target_agent && w.target_agent !== `${w.owner}-orchestrator`)
    ? String(w.target_agent) : "";
  const waitDur = _fmtWaitDur(w.waiting_since || w.resolved_at);
  const isAgentWorking = Boolean(w.active_working_since);
  const upd = core.workingUpdate(w), ackStatus = upd.status, ackAgo = ackStatus && upd.at ? _fmtWaitDur(upd.at) : "";
  const ackAtMs = upd.at ? Date.parse(upd.at) : 0;
  const nudgeAtMs = w.last_nudged_at ? Date.parse(w.last_nudged_at) : 0;
  const showNudged = Boolean(w.last_nudged_at) && (!ackAtMs || nudgeAtMs > ackAtMs);
  const nudgedAgo = showNudged ? _fmtWaitDur(w.last_nudged_at) : "";
  const liveLabel = (!ackStatus && typeof w.live_label === "string") ? w.live_label.trim() : "";
  const pendingMs = (!ackStatus && w.ack_pending_since) ? Date.now() - Date.parse(w.ack_pending_since) : 0;
  const statusLbl = w.delivery_status === "queued" || w.delivery_status === "sending"
    ? "sending"
    : (["uncertain", "held", "failed"].includes(w.delivery_status) ? "check" : "");
  const agentBits = [];
  if (isAgentWorking && !liveLabel) agentBits.push(`<span class="wait-active">Working</span>`);
  if (upd.notice) agentBits.push(`<span class="wait-notice">Notice, still owed</span>`);
  if (nudgedAgo) agentBits.push(`<span>Nudged ${esc(nudgedAgo)} ago</span>`);
  if (due) agentBits.push(due === "late" ? `<span class="wait-late">Due ${esc(_fmtWaitDur(w.waiting_until))} ago</span>` : `<span>${esc(core.waitUntilLabel(w.waiting_until))}</span>`);
  const sep = '<span aria-hidden="true"> · </span>';
  const run = ackStatus ? w.waiting_ack : w.agent_model;
  const mark = run ? providerMarkHtml(run) : "";
  const reviewer = window.SteerCore.PROVIDER_MARK_LABELS[w.review_target];
  const namedModel = Boolean(window.SteerCore.providerMark(run)?.word);
  const role = targetRole || (namedModel ? "Orchestrator" : "Agent");
  const replyHead = bits => `<div class="wait-reply-h"><span class="wait-who">${namedModel ? mark + sep : ""}${esc(role)}</span>${namedModel ? "" : mark}${bits.map(b => sep + b).join("")}</div>`;
  let agentBlock = "";
  if (ackStatus) {
    agentBlock = `<div class="wait-reply">${replyHead([...(ackAgo ? [`<span>${esc(ackAgo)} ago</span>`] : []), ...agentBits])}<div class="wait-ack">${esc(ackStatus)}</div></div>`;
  } else if (liveLabel) {
    agentBlock = `<div class="wait-reply is-live">${replyHead([`<span class="wait-active">Working now</span>`, ...agentBits])}<div class="wait-live">${esc(liveLabel)}</div></div>`;
  } else if (pendingMs >= NO_ACK_AFTER_MS || agentBits.length) {
    const noAck = pendingMs >= NO_ACK_AFTER_MS ? `<div class="wait-noack">No update yet · ${esc(_fmtWaitDur(w.ack_pending_since))}</div>` : "";
    agentBlock = `<div class="wait-state">${noAck}${mark}${agentBits.map(b => `<span class="wait-state-bit">${b}</span>`).join("")}</div>`;
  }
  const youKey = `${isDump ? "Sent" : "You"}${waitDur ? ` · ${waitDur}` : ""}`;
  return `
      <div class="drawer-item tappable wait-row${ackStatus || liveLabel ? " has-reply" : ""}" data-card-code="${esc(w.code)}" onclick="openArchivedCard(this.dataset.cardCode)">
        <div class="wait-head">
          ${inWaits ? ownerChipHtml(w.owner) : ""}<button class="row-open" type="button" data-card-code="${esc(w.code)}" onclick="event.stopPropagation();openArchivedCard(this.dataset.cardCode)"><span class="act-row-title">${esc(title)}</span></button>
          ${statusLbl ? `<span class="drawer-status">${esc(statusLbl)}</span>` : due === "late" ? `<span class="drawer-status is-late">Late</span>` : ""}
          ${ACT_ROW_CHEV}
        </div>
        ${agentBlock}
        ${!ackStatus && reviewer ? `<div class="wait-state">Asked ${esc(reviewer)}</div>` : ""}
        <div class="wait-foot">
          <div class="wait-you"><span class="wait-you-k">${esc(youKey)}</span>${preview ? `<span class="wait-you-q">${esc(preview)}</span>` : ""}</div>
          ${_nudgeButtonHtml(w, ownerLbl)}
        </div>
      </div>`;
}

/* The Waiting card (Fleet › Agents) and each History workspace card fold from their header. Folded keys persist
 * across launches and state polls, and a key for a card with nothing in it is simply never read. */
const WAIT_COLLAPSED_KEY = "steer_activity_collapsed_v1";
const WAITS_GROUP = ":waiting";
const WAIT_GROUP_CHEV = `<svg class="wait-group-chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>`;

function collapsedWaitOwners(lsKey = WAIT_COLLAPSED_KEY) {
  try {
    const v = JSON.parse(localStorage.getItem(lsKey) || "[]");
    return new Set(Array.isArray(v) ? v.filter(o => typeof o === "string") : []);
  } catch (_) {
    return new Set();
  }
}

/** Collapse / expand the Waiting card in Agents, or one History workspace card when `hist` is set (separate remembered sets). */
function toggleWaitGroup(owner, hist) {
  const key = String(owner || "");
  if (!key) return;
  const lsKey = hist ? HIST_COLLAPSED_KEY : WAIT_COLLAPSED_KEY;
  const set = collapsedWaitOwners(lsKey);
  const collapsed = !set.has(key);
  if (collapsed) set.add(key); else set.delete(key);
  try { localStorage.setItem(lsKey, JSON.stringify([...set].slice(-24))); } catch (_) {}
  // Flip the one group in place so focus stays on its header button.
  const group = document.querySelector(`#${hist ? "recentList" : "sysScroll"} .wait-group[data-owner="${key.replace(/["\\]/g, "")}"]`);
  if (hist && !collapsed) fetchRecentPage(key);
  if (!group) return hist ? renderRecentActivity() : renderWaitingList();
  group.classList.toggle("is-collapsed", collapsed);
  const btn = group.querySelector(".wait-group-toggle");
  if (btn) btn.setAttribute("aria-expanded", String(!collapsed));
  const rows = group.querySelector(".wait-group-rows");
  if (rows) rows.hidden = collapsed;
}

/** Working rows live in their workspace's card on Fleet › Agents: repaint that tab while it is on screen. */
function renderWaitingList() {
  if (typeof isFleetPageOpen === "function" && isFleetPageOpen("agents") && typeof renderSystemPage === "function") {
    renderSystemPage(typeof lastSystemData === "undefined" ? null : lastSystemData);
  }
}

/* D213: Nudge goes through the 12s deferred Undo; the POST is sent only when the window closes. */
function _paintNudgeButtons(code, nudged) {
  const btns = document.querySelectorAll ? document.querySelectorAll(`[data-nudge-code="${String(code).replace(/["\\]/g, "")}"]`) : [];
  for (const b of btns) {
    b.disabled = nudged;
    b.textContent = nudged ? "Nudged" : "Nudge";
    if (b.classList) b.classList.toggle("is-nudged", nudged);
  }
}

function nudgeWaiting(ev, code, ownerLbl = "owner") {
  if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
  if (!code || nudgePendingCodes.has(code)) return;
  triggerHaptic();
  if (isDeviceOffline()) { toast(`Offline. Couldn't nudge ${ownerLbl}`, null, 3400); return; }
  nudgePendingCodes.add(code);
  _paintNudgeButtons(code, true);
  scheduleUndoable(`Nudged ${ownerLbl}`, {
    onUndo: () => {
      nudgePendingCodes.delete(code);
      _paintNudgeButtons(code, false);
    },
    onDrop: () => nudgePendingCodes.delete(code),
    onCommit: live => commitNudgeWaiting(code, ownerLbl, live),
  });
}

// live(): the tap's sign-in (undo.js): an answer heard after a change says and reloads nothing.
// Each try stops at 10s, and a dropped connection gets one more try: the server keeps one nudge per
// card for 10 minutes, so a repeat never nudges twice. Nothing ever shows a raw "Load failed".
async function commitNudgeWaiting(code, ownerLbl, live = () => true, retryMs = 1200) {
  let note = "", ok = false;
  try {
    for (let n = 1; ; n++) {
      const ctrl = typeof AbortController === "function" ? new AbortController() : null;
      const timer = ctrl && setTimeout(() => ctrl.abort(), 10000);
      let err = null;
      try {
        const res = await fetch("/api/waiting/nudge", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code }),
          keepalive: true,
          signal: ctrl?.signal,
        });
        const data = (await res.json().catch(() => null)) || {};
        if (!res.ok || data.code !== code) {
          throw Object.assign(new Error(data.error || (res.ok ? "no confirmation" : `HTTP ${res.status}`)), { httpStatus: res.status });
        }
        ok = true;
        // A cooldown heard on the retry is most likely the first try landing unheard: a plain success.
        if (data.coalesced && (n === 1 || data.reason !== "cooldown")) note = data.reason === "already_replied" ? "Update already arrived" : `Already nudged ${ownerLbl} · coalesced`;
      } catch (e) {
        err = e;
      } finally {
        if (timer) clearTimeout(timer);
      }
      if (!err) break;
      const net = !err.httpStatus && isFetchNetworkError(err);
      if (net && n === 1 && !isDeviceOffline() && live()) {
        await new Promise(r => setTimeout(r, retryMs));
        if (live() && !isDeviceOffline()) continue;
      }
      note = net ? `${isDeviceOffline() ? "Offline" : "Couldn't reach Steer"}. Nudge to ${ownerLbl} not confirmed. Try again.` : "Nudge error: " + err.message;
      break;
    }
  } finally {
    nudgePendingCodes.delete(code);
  }
  if (!live()) return;
  if (!ok) _paintNudgeButtons(code, false);  // even when the reload below fails too
  if (note) undoNote(note);  // never over a newer Undo bar
  await loadState(true).catch(() => {});
}

/* ---- Later: parked My Actions + Snoozed (`wake`). A row owns no styling (D460): the deck card's meta row,
 * History's title, Working's head and foot. An alert (a notice with alert_meta) wears the deck's one tag. ---- */
function _laterRowHtml(item, wake, fact) {
  const code = esc(item.code), isAction = !wake || item.kind === "action";
  const hint = isAction ? String((item.action_meta || {}).hint || "").trim() : "";
  const tags = isAction
    ? `<span class="tag-pair"><span class="action-kind-pill">Action</span>${hint ? `<span class="action-hint-pill">${esc(hint)}</span>` : ""}</span>`
    : isAlertItem(item) ? alertTagHtml(alertSeverityInfo(item.alert_meta))
    : item.kind === "notice" ? `<span class="notice-pill">FYI</span>` : "";
  const button = wake
    ? `<button class="btn-wait-nudge" type="button" data-card-code="${code}" onclick="event.stopPropagation();unsnoozeCard(this.dataset.cardCode)">Wake</button>`
    : `<button class="btn-wait-nudge" type="button" data-card-code="${code}" onclick="event.stopPropagation();parkActionCard(this.dataset.cardCode, false)">Move to deck</button>`;
  return `
      <div class="drawer-item tappable wait-row" id="${wake ? "snoozed" : "parked-action"}-${code}" data-card-code="${code}" onclick="openDetail(this.dataset.cardCode)">
        <div class="action-meta"><div class="card-tags">${ownerChipHtml(item.owner)}${tags}</div>${item.created_at ? `<span class="age">${esc(relAge(item.created_at))}</span>` : ""}</div>
        <div class="wait-head"><button class="row-open" type="button" data-card-code="${code}" onclick="event.stopPropagation();openDetail(this.dataset.cardCode)"><span class="hist-title">${esc(String(item.subject || item.body || item.code).slice(0, 140))}</span></button>${ACT_ROW_CHEV}</div>
        <div class="wait-foot"><div class="wait-you">${fact ? `<span class="wait-you-k">${esc(fact)}</span>` : ""}</div>${button}</div>
      </div>`;
}

function renderParkedActionsDrawer() {
  const section = document.getElementById("actionsSection");
  const countEl = document.getElementById("actionsCount");
  const listEl = document.getElementById("actionsList");
  const parked = Array.isArray(parkedActionItems) ? parkedActionItems : [];
  if (section) section.hidden = !parked.length;
  if (countEl) countEl.textContent = String(parked.length);
  if (listEl) {
    listEl.innerHTML = parked.map(item => _laterRowHtml(item, false, typeof actionStepsCountLabel === "function" ? actionStepsCountLabel(item) : "")).join("");
  }
  renderActivityChrome();
}

function renderSnoozedList() {
  const section = document.getElementById("snoozedSection");
  const list = document.getElementById("snoozedList");
  const items = Array.isArray(snoozedItems) ? snoozedItems : [];
  if (section) section.hidden = !items.length;
  _setText("snoozedCount", String(items.length));
  if (!list) return;
  list.innerHTML = items.map(r => _laterRowHtml(r, true, `Wakes ${formatWakeTime(r.snoozed_until)}`)).join("");
}

/* ---- History (You › History): Workspace ledger (one row per thread, one card per workspace, System pinned) ----
 * State and request rules are SteerCore's (shared with Desktop); every number is the server's. */
let recentStatsCache = null;
let histDebounce = null;
let _hist = null; // lazy: the core loads after this file
function histState() {
  return _hist || (_hist = window.SteerCore.newHistoryState());
}
const HIST_COLLAPSED_KEY = "steer_history_collapsed_v1";
const HIST_EMPTY = { today: "today", week: "this week", all: "in your history" };

function _histRowHtml(r, now) {
  const core = window.SteerCore, o = core.formatHistoryOutcome(r.outcome), note = core.historyNoteLine(r);
  const turns = Number(r.turns) || 1;
  const mark = o.tone === "chose" && o.letter ? `<span class="hist-letter">${esc(o.letter)}</span>`
    : o.tone === "working" ? `<span class="hist-square" aria-hidden="true"></span>`
    : o.tone === "done" ? `<span class="hist-mark" aria-hidden="true">✓</span>`
    : o.tone === "waiting" ? `<span class="hist-dot" aria-hidden="true"></span>` : "";
  return `<button type="button" class="hist-row" data-card-code="${esc(r.root_code || r.code)}" data-owner="${esc(r.owner)}" aria-label="${esc(core.historyRowAriaLabel(r, now))}" onclick="openArchivedCard(this.dataset.cardCode, null, this.dataset.owner)">
    <span class="hist-meta">${turns > 1 ? `<span class="hist-turns">${turns} turns</span>` : ""}<span class="hist-time">${esc(core.historyTimeLabel(r.last_at || r.resolved_at, now))}</span></span>
    <span class="hist-title">${esc(core.historyRowTitle(r))}</span>
    ${note ? `<span class="hist-out">${esc(note)}</span>` : ""}
    ${r.outcome ? `<span class="hist-out is-${esc(o.tone)}">${mark}<span class="hist-out-l">${esc(o.label)}</span>${o.text ? ` · ${esc(o.text)}` : ""}</span>` : ""}
  </button>`;
}

function renderRecentActivity() {
  const rec = document.getElementById("recentList");
  if (!rec) return;
  const focusOwner = document.activeElement?.closest?.("#recentList .wait-group-toggle")?.dataset.owner;
  const core = window.SteerCore, h = histState(), now = Date.now();
  for (const w in HIST_EMPTY) {
    const b = document.getElementById(`histWin-${w}`);
    if (b) b.setAttribute("aria-pressed", String(!h.q && h.window === w));
  }
  const collapsed = collapsedWaitOwners(HIST_COLLAPSED_KEY);
  const loadStatus = (key) => h.errors.includes(key)
    ? `<div class="hist-load-status"><button type="button" class="hist-retry-btn" data-owner="${esc(key)}" onclick="fetchRecentPage(this.dataset.owner)">Could not load threads · Retry</button></div>`
    : `<p class="act-empty" role="status">Loading threads…</p>`;
  const groups = core.groupHistoryByWorkspace(h.items, { workspaces: chipWorkspaces(), counts: h.counts, more: h.more, complete: h.loaded });
  const html = groups.map((g, i) => {
    const shut = collapsed.has(g.owner), n = core.historyThreadsLabel(g.total);
    return `<section class="wait-group hist-group${shut ? " is-collapsed" : ""}" data-owner="${esc(g.owner)}">
      <div class="wait-group-h"><button class="wait-group-toggle" type="button" aria-expanded="${!shut}" aria-controls="histRows${i}" data-owner="${esc(g.owner)}" aria-label="${esc(ownerName(g.owner))}, ${n}" onclick="toggleWaitGroup(this.dataset.owner, 1)">
        ${ownerChipHtml(g.owner, "wait-group-name")}<span class="hist-count">${n}</span>${WAIT_GROUP_CHEV}
      </button></div>
      <div class="wait-group-rows" id="histRows${i}"${shut ? " hidden" : ""}>${g.items.map(r => _histRowHtml(r, now)).join("")}${g.more ? loadStatus(g.owner) : ""}</div>
    </section>${g.divider ? `<hr class="hist-divider">` : ""}`;
  }).join("");
  // Older servers drain automatically before their workspace totals are known.
  const rest = h.more[core.HISTORY_REST] ? loadStatus(core.HISTORY_REST) : "";
  const empty = h.pending.includes("") ? "Loading…"
    : h.failed ? "Could not load history."
      : h.q ? `No matches for “${esc(h.q)}”.` : `Nothing ${HIST_EMPTY[h.window]}.`;
  rec.innerHTML = html ? html + rest : `<p class="act-empty">${empty}</p>`;
  if (focusOwner) [...rec.querySelectorAll(".wait-group-toggle")]
    .find(b => b.dataset.owner === focusOwner)?.focus({ preventScroll: true });
}

function renderHistory() {
  renderRecentActivity();
  renderActivityChrome();
}

function isHistoryVisible() {
  return !document.hidden && !document.getElementById("detailPage")?.classList.contains?.("open")
    && isYouPageOpen() && youSection === "history";
}

/** Page 1 of the selected range, or with `owner` that card's next rows. */
async function fetchRecentPage(owner = "", automatic = false) {
  if (automatic && !isHistoryVisible()) return;
  const core = window.SteerCore, h = histState(), ticket = core.beginHistoryLoad(h, owner, { automatic });
  if (!ticket) return;
  if (owner || !h.loaded) renderHistory();
  let data = null;
  try {
    data = await fetchHistoryLedger(ticket.query);
  } catch (_) { /* lands as a failure */ }
  const done = core.endHistoryLoad(h, ticket, data);
  if (!done) return;
  if (done === core.HISTORY_RELOAD) {
    if (h.drain.restarts > 1) {
      h.drain = null;
      h.refreshRequested = false;
      h.failed = true; // a continuously changing ledger must not spin requests
      return renderHistory();
    }
    if (!isHistoryVisible()) return renderHistory();
    return fetchRecentPage("", true);
  }
  if (data && data.stats && !h.errors.includes(owner)) recentStatsCache = data.stats;
  if (!data && owner) toast("Could not load history");
  if (isHistoryVisible() && h.refreshRequested && core.historyRefreshDue(h)) return fetchRecentPage();
  const next = core.nextHistoryLoad(h, collapsedWaitOwners(HIST_COLLAPSED_KEY), { paused: !isHistoryVisible() });
  renderHistory();
  if (next !== null) return fetchRecentPage(next, true);
}

/** A new range or search: the old rows and buttons go at once, then page 1. */
function reloadHistory(filter) {
  clearTimeout(histDebounce);
  window.SteerCore.resetHistory(histState(), filter);
  fetchRecentPage();
}

function setHistoryWindow(w) {
  document.getElementById("histSearchInput").value = "";
  reloadHistory({ window: w, q: "" });
}

function toggleHistorySearch() {
  clearTimeout(histDebounce);
  const box = document.getElementById("histSearch"), open = box.hidden;
  box.hidden = !open;
  document.getElementById("histSearchBtn").setAttribute("aria-expanded", String(open));
  if (open) document.getElementById("histSearchInput").focus();
  else if (histState().q) clearHistorySearch(false);
}

function onHistorySearchInput(v) {
  clearTimeout(histDebounce);
  histDebounce = setTimeout(() => {
    const q = window.SteerCore.cleanHistoryQuery(v);
    if (q !== histState().q) reloadHistory({ q });
  }, 250);
}

function clearHistorySearch(focus = true) {
  const inp = document.getElementById("histSearchInput");
  inp.value = "";
  if (focus) inp.focus();
  reloadHistory({ q: "" });
}

/** Paint Working (Agents), Later and History from a /api/state payload (live or the offline snapshot). */
function renderActivityFromState(data) {
  if (!data || typeof data !== "object") return;
  lastActivityStateData = data;
  waitingItems = Array.isArray(data.waiting) ? data.waiting : [];
  catchupCooldowns = (data.catchup_cooldowns && typeof data.catchup_cooldowns === "object") ? data.catchup_cooldowns : {};
  const hideWaiting = document.getElementById("detailHideWaiting");
  if (hideWaiting) hideWaiting.hidden = !canHideWaiting(activeDetailCode);
  renderWaitingList();
  renderParkedActionsDrawer();
  renderSnoozedList();
  recentStatsCache = data.recent_stats || recentStatsCache;
  const h = histState(), asked = h.gen > 0 || h.loaded || h.failed;
  window.SteerCore.updateHistoryBoundary(h, data.history_range_ends_at);
  if (!asked && !h.pending.length) {
    // Until the ledger is asked for (offline snapshot), show the flat recent turns as single-turn rows.
    h.items = Array.isArray(data.recent) ? data.recent : [];
    renderRecentActivity();
  } else if (isHistoryVisible()) {
    if (window.SteerCore.historyRefreshDue(h)) fetchRecentPage();
    else {
      const errorsBefore = h.errors.length;
      const next = window.SteerCore.nextHistoryLoad(h, collapsedWaitOwners(HIST_COLLAPSED_KEY));
      if (next !== null) fetchRecentPage(next, true);
      else if (h.errors.length !== errorsBefore) renderRecentActivity();
    }
  }
  renderActivityChrome();
}

/* ---- The page ---- */
function isYouPageOpen() {
  const page = document.getElementById("youPage");
  return !!page?.classList?.contains?.("open");
}

/** History comes on screen: refresh the range and resume its expanded groups. */
function refreshHistoryShown() {
  if (!isYouPageOpen() || youSection !== "history") return;
  const h = histState(), due = window.SteerCore.historyRefreshDue(h, Date.now(), 0);
  if (isHistoryVisible() && due) fetchRecentPage();
}

/** Show Later (You's own page) or its History subview. Back from History returns to Later. */
function setYouSection(sec, { quiet = false } = {}) {
  const next = YOU_SECTIONS.includes(sec) ? sec : "later";
  const changed = next !== youSection;
  youSection = next;
  const page = document.getElementById("youPage");
  if (page && page.dataset) page.dataset.section = next;
  const scroll = document.getElementById("activityScroll");
  if (scroll && scroll.dataset) scroll.dataset.section = next;
  _setHidden("actPaneLater", next !== "later");
  _setHidden("actPaneHistory", next !== "history");
  _setText("youTitle", next === "history" ? "History" : "You");
  refreshHistoryShown();
  if (changed) {
    if (scroll) scroll.scrollTop = 0;
    if (!quiet) triggerHaptic();
    if (isYouPageOpen()) setPersistedView(next === "history" ? "you:history" : "you");
    if (next === "later") document.getElementById("youHistoryRow")?.focus?.({ preventScroll: true });
  }
  renderActivityChrome();
}

// openYouPage(section): You on "later" (its own page) or "history"; "settings" opens the sheet above Later.
function openYouPage(section = "") {
  viewEpoch++;
  userChangedView = true;
  hideLiveBanner();
  _hideDetailPage();
  if (typeof _hideSystemPage === "function") _hideSystemPage(false);
  const want = window.SteerCore.doorForView(section ? `you:${section}` : "you").tab;
  setYouSection(want === "history" ? "history" : "later", { quiet: true });
  const page = document.getElementById("youPage");
  if (!page) return false;
  page.style.transform = "";
  page.classList.remove("dragging");
  page.classList.add("open");
  page.setAttribute("aria-hidden", "false");
  setPersistedView(youSection === "history" ? "you:history" : "you");
  _syncBodyOverflow();
  refreshHistoryShown();
  if (want === "settings" && typeof openSettingsSheet === "function") openSettingsSheet();
  return true;
}

function openYouFromDoor() {
  triggerHaptic();
  return openYouPage("later");
}

function openYouHistory() {
  setYouSection("history");
}

// Back: History returns to You; You returns Home.
function youBack() {
  if (youSection === "history") return setYouSection("later");
  return closeYouPage();
}

function closeYouPage() {
  viewEpoch++;
  userChangedView = true;
  _hideYouPage(true);
  _syncBodyOverflow();
  if (typeof _pendingFocusBalanceQuote !== "undefined" && _pendingFocusBalanceQuote) {
    _pendingFocusBalanceQuote = false;
    if (allItems.length === 0 && typeof collapseHomeDrawersAndFocusQuote === "function") collapseHomeDrawersAndFocusQuote();
  }
}

// Home's Working shortcut (under the Balance Deck) is Fleet › Agents, where every request in flight rides in its card.
function openActivityFromPill() {
  triggerHaptic();
  return openSystemPage(false, "", "agents");
}

/** Open You › Later and bring one row (or the section) into view. */
function revealInYouLater(elId, sectionId) {
  openYouPage("later");
  const reqEpoch = viewEpoch;
  requestAnimationFrame(() => {
    if (reqEpoch !== viewEpoch) return;
    const el = (elId && document.getElementById(elId)) || (sectionId && document.getElementById(sectionId));
    if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ behavior: "smooth", block: "center" });
  });
}
