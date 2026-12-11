/* ---- Activity: the first tab of the System sheet (Working · Later · History chips) + the Home shortcut ----
 * Home is the deck plus one header pill. Everything that is in motion or deferred lives one tap away:
 *   Working  agents we are waiting on (workspace groups, Catch me up, live elapsed, Nudge + Undo)
 *   Later    parked My Actions + Snoozed cards
 *   History  one row per thread, one card per workspace (tap a row for its Detail)
 * The panes are static markup inside #sysPage, which sits under #detailPage in the DOM, so a row opens Detail
 * on top and Back returns here.
 */
const ACTIVITY_SEGMENTS = ["working", "later", "history"];
let activitySegment = "working";
let lastActivityStateData = null;
const nudgePendingCodes = new Set();

const ACT_ROW_CHEV = `<svg class="row-chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>`;

function activityCounts() {
  return window.SteerCore.activityCounts({ waiting: waitingItems, parkedActions: parkedActionItems, snoozed: snoozedItems, recentStats: recentStatsCache, activity: histState() });
}

/** "● 3 working · 2 later" / "2 later" / "" (hidden). `head` = what the header pill already says, never repeated. */
function activityPillText(c, head = "") {
  const parts = [];
  if (c.working && head !== "working" && head !== "later") parts.push(`${c.working} working`);
  if (c.later && head !== "later") parts.push(`${c.later} later`);
  return parts.join(" · ");
}

function _setText(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

function _setHidden(id, hidden) {
  const el = document.getElementById(id);
  if (el) el.hidden = !!hidden;
}

/** Header pill, Home shortcut, tab + chip counts and empty states. Cheap; safe to call on every render. */
function renderActivityChrome() {
  const c = activityCounts();
  const head = typeof updateSystemPill === "function" ? (updateSystemPill() || {}).kind : "";
  // Under the Balance Deck only (CSS), and only with what the header pill is not already saying.
  const pill = document.getElementById("homeActivityPill");
  if (pill) {
    const text = activityPillText(c, head);
    const working = c.working > 0 && head !== "working" && head !== "later";
    pill.hidden = !text;
    pill.classList.toggle("is-working", working);
    pill.setAttribute("aria-label", text ? `Activity: ${text}` : "Activity");
    _setText("homeActivityText", text);
    _setHidden("homeActivityDot", !working);
  }
  _setText("sysSegCount-activity", c.working ? String(c.working) : "");
  _setText("actSegCount-working", c.working ? String(c.working) : "");
  _setText("actSegCount-later", c.later ? String(c.later) : "");
  _setText("actSegCount-history", c.history ? String(c.history) : "");
  _setHidden("waitingEmpty", c.working > 0);
  _setHidden("waitingHead", c.working === 0);
  _setHidden("laterEmpty", c.later > 0);
  const laterPane = document.getElementById("actPaneLater");
  if (laterPane && laterPane.classList) laterPane.classList.toggle("is-mixed", c.parked > 0 && c.snoozed > 0);
}

/* ---- Working ---- */
const NO_ACK_AFTER_MS = 2 * 60 * 1000;

function _fmtWaitDur(iso) {
  if (!iso) return "";
  const sec = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 1000));
  if (sec < 60) return "<1m";
  const mins = Math.floor(sec / 60);
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const remM = mins % 60;
  return hrs < 24 ? (remM ? `${hrs}h ${remM}m` : `${hrs}h`) : `${Math.floor(hrs / 24)}d`;
}

function _nudgeButtonHtml(w, ownerLbl) {
  if (w.delivery_status === "queued") return "";
  const inCooldown = !!(w.nudge_cooldown_until && Date.parse(w.nudge_cooldown_until) > Date.now());
  const nudged = inCooldown || nudgePendingCodes.has(w.code);
  return `<button class="btn-wait-nudge ${nudged ? "is-nudged" : ""}" type="button" data-nudge-code="${esc(w.code)}" data-owner-label="${esc(ownerLbl)}" ${nudged ? "disabled" : ""} onclick="nudgeWaiting(event, this.dataset.nudgeCode, this.dataset.ownerLabel)">${nudged ? "Nudged" : "Nudge"}</button>`;
}

/* D284: one Working row reads top-down as topic › what the agent said › what you said.
 * The agent's latest status is the hero (full width, accent rail, up to 3 lines); each age sits beside its speaker. */
function renderWaitingRow(w) {
  const isDump = w.kind === "dump";
  const rawSubj = String(w.subject || "").trim();
  const title = (isDump && (!rawSubj || rawSubj === DUMP_SUBJECT_SENTINEL))
    ? "Thought dump"
    : (rawSubj || w.code);
  const core = typeof window !== "undefined" ? window.SteerCore : null;
  const refLbl = isDump && w.context_ref && core && typeof core.contextRefLabel === "function" ? core.contextRefLabel(w.context_ref) : "";
  const preview = refLbl ? `↳ ${refLbl}` : (isDump
    ? String(w.summary || "").replace(/\s+/g, " ").trim().slice(0, 110)
    : String(w.reply_text || "").replace(/^steer:\s*/i, ""));
  const ownerLbl = ownerName(w.owner);
  const targetRole = (w.target_agent && w.target_agent !== `${w.owner}-orchestrator`)
    ? String(w.target_agent) : "";
  const waitDur = _fmtWaitDur(w.waiting_since || w.resolved_at);
  const isAgentWorking = Boolean(w.active_working_since);
  const ackAtMs = (w.waiting_ack && w.waiting_ack.at) ? Date.parse(w.waiting_ack.at) : 0;
  const nudgeAtMs = w.last_nudged_at ? Date.parse(w.last_nudged_at) : 0;
  const showNudged = Boolean(w.last_nudged_at) && (!ackAtMs || nudgeAtMs > ackAtMs);
  const nudgedAgo = showNudged ? _fmtWaitDur(w.last_nudged_at) : "";
  const ackStatus = (w.waiting_ack && typeof w.waiting_ack.status === "string") ? w.waiting_ack.status.trim() : "";
  const ackAgo = (ackStatus && w.waiting_ack.at) ? _fmtWaitDur(w.waiting_ack.at) : "";
  const liveLabel = (!ackStatus && typeof w.live_label === "string") ? w.live_label.trim() : "";
  const pendingMs = (!ackStatus && w.ack_pending_since) ? Date.now() - Date.parse(w.ack_pending_since) : 0;
  const statusLbl = w.delivery_status === "queued" || w.delivery_status === "sending"
    ? "sending"
    : (["uncertain", "held", "failed"].includes(w.delivery_status) ? "check" : "");
  const agentBits = [];
  if (isAgentWorking && !liveLabel) agentBits.push(`<span class="wait-active">Working</span>`);
  if (nudgedAgo) agentBits.push(`<span>Nudged ${esc(nudgedAgo)} ago</span>`);
  const sep = '<span aria-hidden="true"> · </span>';
  const mark = w.waiting_ack ? providerMarkHtml(w.waiting_ack) : "";
  const reviewer = window.SteerCore.PROVIDER_MARK_LABELS[w.review_target];
  const namedModel = Boolean(window.SteerCore.providerMark(w.waiting_ack)?.word);
  const role = targetRole || (namedModel ? "Orchestrator" : "Agent");
  const replyHead = (bits, ackMark = "") => `<div class="wait-reply-h"><span class="wait-who">${namedModel ? ackMark + sep : ""}${esc(role)}</span>${namedModel ? "" : ackMark}${bits.map(b => sep + b).join("")}</div>`;
  let agentBlock = "";
  if (ackStatus) {
    agentBlock = `<div class="wait-reply">${replyHead([...(ackAgo ? [`<span>${esc(ackAgo)} ago</span>`] : []), ...agentBits], mark)}<div class="wait-ack">${esc(ackStatus)}</div></div>`;
  } else if (liveLabel) {
    agentBlock = `<div class="wait-reply is-live">${replyHead([`<span class="wait-active">Working now</span>`, ...agentBits])}<div class="wait-live">${esc(liveLabel)}</div></div>`;
  } else if (pendingMs >= NO_ACK_AFTER_MS || agentBits.length) {
    const noAck = pendingMs >= NO_ACK_AFTER_MS ? `<div class="wait-noack">No update yet · ${esc(_fmtWaitDur(w.ack_pending_since))}</div>` : "";
    agentBlock = `<div class="wait-state">${noAck}${agentBits.map(b => `<span class="wait-state-bit">${b}</span>`).join("")}</div>`;
  }
  const youKey = `${isDump ? "Sent" : "You"}${waitDur ? ` · ${waitDur}` : ""}`;
  return `
      <div class="drawer-item tappable wait-row${ackStatus || liveLabel ? " has-reply" : ""}" data-card-code="${esc(w.code)}" onclick="openArchivedCard(this.dataset.cardCode)">
        <div class="wait-head">
          <div class="act-row-title">${esc(title)}</div>
          ${statusLbl ? `<span class="drawer-status">${esc(statusLbl)}</span>` : ""}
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

/* Each workspace is its own card; tapping its header minimizes it. Minimized owners persist across launches and
 * state polls, and a key for an owner with nothing in flight is simply never read. */
const WAIT_COLLAPSED_KEY = "steer_activity_collapsed_v1";
const WAIT_GROUP_CHEV = `<svg class="wait-group-chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>`;

function collapsedWaitOwners(lsKey = WAIT_COLLAPSED_KEY) {
  try {
    const v = JSON.parse(localStorage.getItem(lsKey) || "[]");
    return new Set(Array.isArray(v) ? v.filter(o => typeof o === "string") : []);
  } catch (_) {
    return new Set();
  }
}

/** Collapse / expand one workspace card in Working, or in History when `hist` is set (separate remembered sets). */
function toggleWaitGroup(owner, hist) {
  const key = String(owner || "");
  if (!key) return;
  const lsKey = hist ? HIST_COLLAPSED_KEY : WAIT_COLLAPSED_KEY;
  const set = collapsedWaitOwners(lsKey);
  const collapsed = !set.has(key);
  if (collapsed) set.add(key); else set.delete(key);
  try { localStorage.setItem(lsKey, JSON.stringify([...set].slice(-24))); } catch (_) {}
  // Flip the one group in place so focus stays on its header button.
  const group = document.querySelector(`#${hist ? "recentList" : "waitingList"} .wait-group[data-owner="${key.replace(/["\\]/g, "")}"]`);
  if (hist && !collapsed) fetchRecentPage(key);
  if (!group) return hist ? renderRecentActivity() : renderWaitingList();
  group.classList.toggle("is-collapsed", collapsed);
  const btn = group.querySelector(".wait-group-toggle");
  if (btn) btn.setAttribute("aria-expanded", String(!collapsed));
  const rows = group.querySelector(".wait-group-rows");
  if (rows) rows.hidden = collapsed;
}

function renderWaitingList() {
  const list = document.getElementById("waitingList");
  if (!list) return;
  const waiting = Array.isArray(waitingItems) ? waitingItems : [];
  if (!waiting.length) {
    list.innerHTML = "";
    return;
  }
  const collapsed = collapsedWaitOwners();
  list.innerHTML = groupWaitingByOwnerPwa(waiting).map((g, i) => {
    const shut = collapsed.has(g.owner);
    const name = ownerName(g.owner);
    return `
      <section class="wait-group${shut ? " is-collapsed" : ""}" data-owner="${esc(g.owner)}">
        <div class="wait-group-h">
          <button class="wait-group-toggle" type="button" aria-expanded="${!shut}" aria-controls="waitGroupRows${i}" data-owner="${esc(g.owner)}" aria-label="${esc(name)}, ${g.items.length} working" onclick="toggleWaitGroup(this.dataset.owner)">
            ${WAIT_GROUP_CHEV}${ownerChipHtml(g.owner, "wait-group-name")}<span class="wait-group-count">${g.items.length}</span>
          </button>
          ${catchupButtonHtml(g.owner)}
        </div>
        <div class="wait-group-rows" id="waitGroupRows${i}"${shut ? " hidden" : ""}>${g.items.map(renderWaitingRow).join("")}</div>
      </section>`;
  }).join("");
}

/* D213: Nudge goes through the 6s deferred Undo; the POST is sent only when the window closes. */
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
  nudgePendingCodes.add(code);
  _paintNudgeButtons(code, true);
  scheduleUndoable(`Nudged ${ownerLbl}`, {
    onUndo: () => {
      nudgePendingCodes.delete(code);
      _paintNudgeButtons(code, false);
    },
    onCommit: () => commitNudgeWaiting(code, ownerLbl),
  });
}

async function commitNudgeWaiting(code, ownerLbl) {
  try {
    const res = await fetch("/api/waiting/nudge", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
      keepalive: true,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    // Never stomp a newer Undo bar with a follow-up note.
    const t = document.getElementById("toast");
    const undoShowing = !!(t && t.classList && t.classList.contains("has-undo"));
    if (data.coalesced && !undoShowing) {
      toast(data.reason === "already_replied" ? "Update already arrived" : `Already nudged ${ownerLbl} · coalesced`);
    }
  } catch (e) {
    toast("Nudge error: " + e.message);
  } finally {
    nudgePendingCodes.delete(code);
    await loadState(true).catch(() => {});
  }
}

/* ---- Later: parked My Actions + Snoozed (`wake`). A row owns no styling (D460): the deck card's meta row,
 * History's title, Working's head and foot. ---- */
const LATER_KIND_TAG = { notice: `<span class="notice-pill">FYI</span>`, alert: `<span class="alert-kind-pill">Alert</span>` };

function _laterRowHtml(item, wake, fact) {
  const code = esc(item.code), isAction = !wake || item.kind === "action";
  const hint = isAction ? String((item.action_meta || {}).hint || "").trim() : "";
  const tags = isAction
    ? `<span class="tag-pair"><span class="action-kind-pill">Action</span>${hint ? `<span class="action-hint-pill">${esc(hint)}</span>` : ""}</span>`
    : (LATER_KIND_TAG[item.kind] || "");
  const button = wake
    ? `<button class="btn-wait-nudge" type="button" data-card-code="${code}" onclick="event.stopPropagation();unsnoozeCard(this.dataset.cardCode)">Wake</button>`
    : `<button class="btn-wait-nudge" type="button" data-card-code="${code}" onclick="event.stopPropagation();parkActionCard(this.dataset.cardCode, false)">Move to deck</button>`;
  return `
      <div class="drawer-item tappable wait-row" id="${wake ? "snoozed" : "parked-action"}-${code}" data-card-code="${code}" onclick="openDetail(this.dataset.cardCode)">
        <div class="action-meta"><div class="card-tags">${ownerChipHtml(item.owner)}${tags}</div>${item.created_at ? `<span class="age">${esc(relAge(item.created_at))}</span>` : ""}</div>
        <div class="wait-head"><div class="hist-title">${esc(String(item.subject || item.body || item.code).slice(0, 140))}</div>${ACT_ROW_CHEV}</div>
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

/* ---- History: Workspace ledger (one row per thread, one card per workspace, System pinned) ----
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
  const core = window.SteerCore, o = core.formatHistoryOutcome(r.outcome);
  const turns = Number(r.turns) || 1;
  const mark = o.tone === "chose" && o.letter ? `<span class="hist-letter">${esc(o.letter)}</span>`
    : o.tone === "done" ? `<span class="hist-mark" aria-hidden="true">✓</span>` : o.tone === "waiting" ? `<span class="hist-dot" aria-hidden="true"></span>` : "";
  return `<button type="button" class="hist-row" data-card-code="${esc(r.root_code || r.code)}" data-owner="${esc(r.owner)}" aria-label="${esc(core.historyRowAriaLabel(r, now))}" onclick="openArchivedCard(this.dataset.cardCode, null, this.dataset.owner)">
    <span class="hist-meta">${turns > 1 ? `<span class="hist-turns">${turns} turns</span>` : ""}<span class="hist-time">${esc(core.historyTimeLabel(r.last_at || r.resolved_at, now))}</span></span>
    <span class="hist-title">${esc(core.historyRowTitle(r))}</span>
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
    && isActivityPageOpen() && activitySegment === "history";
}

/** Page 1 of the selected range, or with `owner` that card's next rows. */
async function fetchRecentPage(owner = "", restarts = 0, automatic = false) {
  if (automatic && !isHistoryVisible()) return;
  const core = window.SteerCore, h = histState(), ticket = core.beginHistoryLoad(h, owner, { automatic });
  if (!ticket) return;
  h.refreshRestarts = restarts;
  if (owner || !h.loaded) renderHistory();
  let data = null;
  try {
    data = await fetchHistoryLedger(ticket.query);
  } catch (_) { /* lands as a failure */ }
  const done = core.endHistoryLoad(h, ticket, data);
  if (!done) return;
  if (done === core.HISTORY_RELOAD) {
    if (restarts >= 1) {
      h.refreshRequested = false;
      h.failed = true; // a continuously changing ledger must not spin requests
      return renderHistory();
    }
    h.refreshRestarts = restarts + 1;
    if (!isHistoryVisible()) return renderHistory();
    return fetchRecentPage("", h.refreshRestarts, true);
  }
  if (data && data.stats && !h.errors.includes(owner)) recentStatsCache = data.stats;
  if (!data && owner) toast("Could not load history");
  if (isHistoryVisible() && h.refreshRequested && core.historyRefreshDue(h)) return fetchRecentPage("", h.refreshRestarts);
  const next = isHistoryVisible() ? core.nextHistoryLoad(h, collapsedWaitOwners(HIST_COLLAPSED_KEY)) : null;
  renderHistory();
  if (next !== null) return fetchRecentPage(next, restarts, true);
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

/** Paint all three panes from a /api/state payload (live or the offline snapshot). */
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
    if (window.SteerCore.historyRefreshDue(h)) fetchRecentPage("", h.refreshRestarts);
    else {
      const errorsBefore = h.errors.length;
      const next = window.SteerCore.nextHistoryLoad(h, collapsedWaitOwners(HIST_COLLAPSED_KEY));
      if (next !== null) fetchRecentPage(next, h.refreshRestarts, true);
      else if (h.errors.length !== errorsBefore) renderRecentActivity();
    }
  }
  renderActivityChrome();
}

/* ---- The tab ---- */
function isActivityPageOpen() {
  const page = document.getElementById("sysPage");
  return !!(page && page.classList.contains("open") && systemSegment === "activity");
}

function _defaultActivitySegment() {
  const c = activityCounts();
  if (c.working) return "working";
  if (c.later) return "later";
  return "history";
}

/** History comes on screen: refresh the range and resume its expanded groups. */
function refreshHistoryShown() {
  if (!isActivityPageOpen() || activitySegment !== "history") return;
  const h = histState(), due = window.SteerCore.historyRefreshDue(h, Date.now(), 0);
  if (isHistoryVisible() && due) fetchRecentPage("", h.refreshRestarts);
}

function setActivitySegment(seg, { quiet = false } = {}) {
  const next = ACTIVITY_SEGMENTS.includes(seg) ? seg : "working";
  const changed = next !== activitySegment;
  activitySegment = next;
  const scroll = document.getElementById("activityScroll");
  if (scroll && scroll.dataset) scroll.dataset.filter = next;
  for (const s of ACTIVITY_SEGMENTS) {
    const pane = document.querySelector(`#activityScroll .act-pane[data-pane="${s}"]`);
    if (pane) pane.hidden = s !== next;
    const btn = document.getElementById(`actSeg-${s}`);
    if (btn) btn.setAttribute("aria-pressed", s === next ? "true" : "false");
  }
  refreshHistoryShown();
  if (changed) {
    if (scroll) scroll.scrollTop = 0;
    if (!quiet) triggerHaptic();
    if (isActivityPageOpen()) setPersistedView(`system:activity:${next}`);
  }
  renderActivityChrome();
}

// openActivityPage(seg): System › Activity on "working" | "later" | "history"; no filter picks the busiest one.
function openActivityPage(seg = "") {
  hideLiveBanner();
  setActivitySegment(ACTIVITY_SEGMENTS.includes(seg) ? seg : _defaultActivitySegment(), { quiet: true });
  return openSystemPage(false, "", "activity");
}

function openActivityFromPill() {
  triggerHaptic();
  openActivityPage(Array.isArray(waitingItems) && waitingItems.length ? "working" : "later");
}

function closeActivityPage() {
  closeSystemPage();
}

/** Open Later and bring one row (or the section) into view. */
function revealInActivityLater(elId, sectionId) {
  openActivityPage("later");
  const reqEpoch = viewEpoch;
  requestAnimationFrame(() => {
    if (reqEpoch !== viewEpoch) return;
    const el = (elId && document.getElementById(elId)) || (sectionId && document.getElementById(sectionId));
    if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ behavior: "smooth", block: "center" });
  });
}
