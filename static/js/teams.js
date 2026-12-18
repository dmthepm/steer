// Fleet › Agents: one card per workspace, the same cards the Herdr desktop draws (core fleetByTeam + agentsCards).
// A card's head is its team row: the status mark, the team, "N of M agents · <status> · <quiet for>" and the
// operator's optional one-line priority; the whole face is one disclosure. Open, it shows the full priority with
// its inline editor, the cards the team is waiting on the operator for, the roles that are down, stalled or
// working, and "N quiet" for the rest. Below the head ride the workspace's requests in flight (the Working rows:
// open, Nudge, honest Working / Done status, ETA). Every string from the server or the operator passes through
// esc(). No rails, no ledger, no Catch me up: that lives in Machine › Playbooks.

const TEAM_CHEV = `<svg class="team-chev" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>`;

// The one priority being edited or saved: { owner, editing, text, saving, failed }. `failed` is the request body
// that did not land (Retry sends it again); the typed words stay in `text` until a save succeeds or Cancel.
let teamPriorityEdit = null;
// Owners whose priority Clear waits in the 6s Undo window: the line is hidden here until it commits or is undone.
const _priorityClearPending = new Set();
const _shownPriority = team => (_priorityClearPending.has(team.owner) ? null : team.priority);

// The list both clients draw. A snapshot that is stale or failed to load reads as a dash with its age on every
// row: nothing is inferred from silence.
function liveTeams(data) {
  const ws = teamWorkspaces();
  const age = window.SteerCore.hostReadingAge(data, Date.now(), { failed: typeof systemFetchFailed !== "undefined" && systemFetchFailed });
  return window.SteerCore.fleetByTeam(data && data.fleet, data && data.pulse, {
    workspaces: ws, nowSec: Date.now() / 1000,
    staleAgeSec: age.stale ? (age.ageSec === null ? NaN : age.ageSec) : null,
  });
}

function teamStatusMarkHtml(status) {
  return `<span class="team-status-mark is-${esc(status.tone)}" aria-hidden="true"></span>`;
}

function _teamPriorityLineHtml(p) {
  return `<span class="team-pri${p.dim ? " is-dim" : ""}"><span class="team-pri-t">${esc(p.text)}</span>`
    + (p.ageText ? `<span class="team-pri-age">${esc(p.ageText)}</span>` : "") + `</span>`;
}

function _idleClass(tier) {
  return tier && tier !== "unknown" ? ` is-idle-${esc(tier)}` : "";
}

function _teamRoleHtml(r) {
  const url = r.ticketUrl && typeof safeHttpUrl === "function" ? safeHttpUrl(r.ticketUrl) : "";
  const meta = !r.meta ? "" : url
    ? `<a class="team-role-meta" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(r.meta)}</a>`
    : `<span class="team-role-meta${r.isIdleAge ? " is-age" : ""}">${esc(r.meta)}</span>`;
  return `<div class="team-role is-${esc(r.status.tone)}${_idleClass(r.idleTier)}" data-agent-name="${esc(r.name)}" title="${esc(r.name)}">`
    + `<span class="team-role-who"><span class="team-role-name">${esc(r.label)}</span>`
    + (r.vendor ? `<span class="team-role-vendor">${esc(r.vendor)}</span>` : "") + `</span>`
    + `<span class="team-role-state">${esc(r.status.label)}</span>${meta}</div>`;
}

function _teamPriorityHtml(team) {
  const own = esc(team.owner);
  const p = _shownPriority(team);
  const edit = teamPriorityEdit && teamPriorityEdit.owner === team.owner ? teamPriorityEdit : null;
  const failed = edit && edit.failed
    ? `<div class="team-pri-err" role="alert">Couldn’t save. <button class="team-link" type="button" data-team-act="retry" data-owner="${own}">Retry</button></div>`
    : "";
  if (edit && edit.editing) {
    const busy = edit.saving ? " disabled" : "";
    return `<form class="team-pri-form" data-team-form="${own}" novalidate>`
      + `<input class="team-pri-input" id="teamPriorityInput" type="text" maxlength="${window.SteerCore.PRIORITY_MAX_CHARS}" autocomplete="off" autocapitalize="sentences" enterkeyhint="done"`
      + ` aria-label="${esc(`Priority for ${team.teamName}`)}" aria-describedby="teamPriorityHelp" placeholder="What matters most this week?" value="${esc(edit.text)}" data-owner="${own}"${busy}>`
      + `<span id="teamPriorityHelp" class="team-pri-help">Shared with the team on save, wakes and replies.</span>`
      + `<div class="team-pri-btns"><button class="team-btn is-primary" type="submit"${busy}>${edit.saving ? "Saving…" : "Save"}</button>`
      + `<button class="team-btn" type="button" data-team-act="cancel" data-owner="${own}"${busy}>Cancel</button>`
      + (p ? `<button class="team-btn" type="button" data-team-act="clear" data-owner="${own}"${busy}>Clear</button>` : "")
      + `</div>${failed}</form>`;
  }
  const full = p ? `<div class="team-pri-full${p.dim ? " is-dim" : ""}">${esc(p.text)}${p.ageText ? ` <span class="team-pri-age">${esc(p.ageText)}</span>` : ""}</div>` : "";
  const renew = p && p.renewable
    ? `<button class="team-link" type="button" data-team-act="renew" data-owner="${own}"${edit && edit.saving ? " disabled" : ""}>Keep this week</button>` : "";
  return `${full}<div class="team-pri-acts"><button class="team-link" type="button" data-team-act="edit" data-owner="${own}">${p ? "Edit priority" : "Add priority"}</button>${renew}</div>${failed}`;
}

function _teamBodyHtml(team) {
  const own = esc(team.owner);
  const cards = teamIncidentRowHtml(team) + team.cards.map(c => `<button class="team-card" type="button" data-code="${esc(c.code)}" data-owner="${esc(c.owner)}"`
    + ` aria-label="${esc(`${c.text}. Open ${c.kind} card ${c.code}`)}" onclick="openTeamTileCard(event, this.dataset.code, this.dataset.owner)">`
    + `<span class="team-card-t">${esc(c.text)}</span><span class="team-card-m">${esc(c.snoozed ? `${c.code} · snoozed` : c.code)}</span></button>`).join("")
    + (team.moreCards ? `<div class="team-more">+${team.moreCards} more on the deck</div>` : "");
  const quietOpen = openSystemTiles.has(`quiet:${team.owner}`);
  const unknownRoles = Array.isArray(team.unknown) ? team.unknown : [];
  const foldedRoles = [...team.quiet, ...unknownRoles];
  const foldLabel = [
    team.quiet.length ? `${team.quiet.length} quiet` : "",
    unknownRoles.length ? `${unknownRoles.length} unverified` : "",
  ].filter(Boolean).join(" · ");
  const quiet = foldedRoles.length
    ? `<button class="team-quiet-btn" type="button" data-tile-key="quiet:${own}" aria-expanded="${quietOpen ? "true" : "false"}" onclick="toggleSystemTile(this)">`
      + `<span>${esc(foldLabel)}</span>${TEAM_CHEV}</button>`
      + (quietOpen ? `<div class="team-roles is-quiet">${foldedRoles.map(_teamRoleHtml).join("")}</div>` : "")
    : "";
  return `<div class="team-body" id="sys-team-body-${own}">`
    + `<div class="team-sec team-pri-sec">${_teamPriorityHtml(team)}</div>`
    + (cards ? `<div class="team-sec team-cards">${cards}</div>` : "")
    + (team.active.length ? `<div class="team-sec team-roles">${team.active.map(_teamRoleHtml).join("")}</div>` : "")
    + (quiet ? `<div class="team-sec${quietOpen ? " is-open" : ""}">${quiet}</div>` : "")
    + `</div>`;
}

function teamRowHtml(team) {
  const own = esc(team.owner);
  const open = openSystemTiles.has(`team:${team.owner}`);
  const p = _shownPriority(team);
  const name = team.isSystem && typeof ownerChipHtml === "function"
    ? ownerChipHtml(team.owner, "team-name", team.teamName)
    : `<span class="team-name">${esc(team.teamName)}</span>`;
  // 14 days and older: the line leaves the closed row, and stays readable and editable inside the open one.
  const shown = p && !(p.hidden && !open);
  const aria = `${team.teamName}: ${team.line}${team.incident ? `. ${team.incident.label}` : ""}${shown ? `. Priority: ${p.text}${p.ageText ? `, set ${p.ageText === "today" ? "today" : `${p.ageText} ago`}` : ""}` : ""}`;
  const stateClass = open ? " is-open" : _idleClass(team.quietTier);
  return `<div class="team-row is-${esc(team.status.tone)}${stateClass}${team.isSystem ? " is-system" : ""}" id="sys-team-${own}" data-team="${own}" data-status="${esc(team.status.key)}">`
    + `<button class="team-face" type="button" data-tile-key="team:${own}" aria-expanded="${open ? "true" : "false"}"${open ? ` aria-controls="sys-team-body-${own}"` : ""} aria-label="${esc(aria)}" onclick="toggleSystemTile(this)">`
    + `<span class="team-face-top">${teamStatusMarkHtml(team.status)}${name}${teamIncidentBadgeHtml(team)}${TEAM_CHEV}</span>`
    + `<span class="team-line">${esc(team.line)}</span>`
    + (shown && !open ? _teamPriorityLineHtml(p) : "")
    + `</button>${open ? _teamBodyHtml(team) : ""}</div>`;
}

// While anything alerts: one line at the top of Agents. A tap opens Machine, where every alert keeps its actions.
function fleetAlertHtml(data) {
  const line = window.SteerCore.fleetAlertLine(data);
  if (!line) return "";
  return `<button class="fleet-alert is-${esc(line.level)}" type="button" id="fleetAlertLine" onclick="openMachineAlerts()"
      aria-label="${esc(`${line.text}. Open Machine`)}"><span class="fleet-alert-dot" aria-hidden="true"></span>`
    + `<span class="fleet-alert-text">${esc(line.text)}</span><span class="fleet-alert-cta" aria-hidden="true">Machine ›</span></button>`;
}

// Agents head: fold every In flight block, or open them all when all are folded.
function toggleAllFlight() {
  const keys = [...document.querySelectorAll("#sysScroll .agents-flight[data-owner]")].map(el => el.dataset.owner);
  const set = collapsedWaitOwners(), fold = keys.some(k => !set.has(k));
  for (const k of keys) fold ? set.add(k) : set.delete(k);
  try { localStorage.setItem(WAIT_COLLAPSED_KEY, JSON.stringify([...set].slice(-24))); } catch (_) {}
  renderWaitingList();
}

// A workspace's requests in flight, inside its card (renderWaitingRow is activity.js: one anatomy everywhere).
// Its head folds the rows (flight:<owner>, apart from Paused and History); the count stays.
function _agentsFlightHtml(card, name) {
  if (!card.working.length || typeof renderWaitingRow !== "function") return "";
  const n = card.working.length, key = esc(`flight:${card.owner}`), rows = esc(`agentsFlight-${card.owner}`);
  const shut = typeof collapsedWaitOwners === "function" && collapsedWaitOwners().has(`flight:${card.owner}`);
  return `<div class="agents-flight wait-group${shut ? " is-collapsed" : ""}" role="group" data-owner="${key}" aria-label="${esc(`${name}: ${n} in flight`)}">`
    + `<button class="wait-group-toggle agents-flight-toggle" type="button" aria-expanded="${!shut}" aria-controls="${rows}" data-owner="${key}" onclick="toggleWaitGroup(this.dataset.owner)">`
    + `${WAIT_GROUP_CHEV}<span class="pulse-dot" aria-hidden="true"></span><span>In flight</span><span class="act-sec-count">${n}</span></button>`
    + `<div class="wait-group-rows" id="${rows}"${shut ? " hidden" : ""}>${card.working.map(w => renderWaitingRow(w)).join("")}</div></div>`;
}

// The head's "N in flight" folds or opens them all.
function _agentsFlightAllHtml(cards, flight, syncing) {
  const owners = cards.filter(c => c.working.length).map(c => c.owner);
  const sync = syncing ? `<span class="agents-sync"> · updating</span>` : "";
  if (!owners.length) return `<span class="agents-h-flight">${flight} in flight${sync}</span>`;
  const folded = collapsedWaitOwners(), open = owners.some(o => !folded.has(`flight:${o}`));
  return `<button class="agents-h-flight agents-flight-all${open ? "" : " is-collapsed"}" type="button" data-owner="flight:*" aria-expanded="${open}"`
    + ` aria-controls="${esc(owners.map(o => `agentsFlight-${o}`).join(" "))}" aria-label="${flight} in flight. ${open ? "Fold" : "Open"} all" onclick="toggleAllFlight()">`
    + `${WAIT_GROUP_CHEV}<span>${flight} in flight</span>${sync}</button>`;
}

function agentsCardHtml(card) {
  const own = esc(card.owner);
  const name = card.team ? card.team.teamName : ownerName(card.owner);
  // A workspace with work in flight but no team row yet: its chip and count stand in for the team head.
  const head = card.team ? teamRowHtml(card.team)
    : `<div class="agents-card-h">${ownerChipHtml(card.owner, "wait-group-name")}<span class="agents-card-line">${card.working.length} in flight</span></div>`;
  return `<section class="team-list agents-card${card.working.length ? " has-flight" : ""}" data-owner="${own}">${head}${_agentsFlightHtml(card, name)}</section>`;
}

// Paused waits (`steer ack --until`) gather in one Paused card under the workspaces until they are due
// ("waiting" is reserved for "waiting on you").
function _agentsWaitsHtml(waits) {
  if (!waits.length || typeof renderWaitingRow !== "function") return "";
  const shut = typeof collapsedWaitOwners === "function" && collapsedWaitOwners().has(WAITS_GROUP);
  return `<section class="wait-group is-waits${shut ? " is-collapsed" : ""}" data-owner="${WAITS_GROUP}">
      <div class="wait-group-h">
        <button class="wait-group-toggle" type="button" aria-expanded="${!shut}" aria-controls="agentsWaitRows" data-owner="${WAITS_GROUP}" aria-label="Paused, ${waits.length} paused" onclick="toggleWaitGroup(this.dataset.owner)">
          ${WAIT_GROUP_CHEV}<span class="wait-group-name">Paused</span><span class="wait-group-count">${waits.length}</span>
        </button>
      </div>
      <div class="wait-group-rows" id="agentsWaitRows"${shut ? " hidden" : ""}>${waits.map(w => renderWaitingRow(w, true)).join("")}</div>
    </section>`;
}

// Fleet › Agents. Working rows paint from /api/state alone; team heads join once /api/system has answered.
// Until any team has reported a role or a Pulse row, the setup hint stands in (as in Herdr).
function agentsSegmentHtml(data) {
  const waiting = Array.isArray(waitingItems) ? waitingItems : [];
  const live = data ? liveTeams(data) : { teams: [], activeCount: 0, reported: false };
  const fresh = typeof activityWaitingFresh !== "function" || activityWaitingFresh();
  const { cards, waits } = window.SteerCore.agentsCards(live.reported ? live.teams : [], waiting, { workspaces: typeof chipWorkspaces === "function" ? chipWorkspaces() : [], fresh });
  const flight = cards.reduce((n, c) => n + c.working.length, 0) + waits.length;
  // Until a live answer confirms it, empty is unknown.
  const checking = typeof activityFreshness !== "undefined" && activityFreshness !== "live";
  const flightHead = flight ? _agentsFlightAllHtml(cards, flight, !fresh)
    : checking ? `<span class="agents-h-flight agents-sync">Checking requests…</span>` : "";
  const head = `<div class="sys-sec-h agents-h"><span>Teams${live.activeCount ? ` · ${live.activeCount} active` : ""}</span>${flightHead}</div>`;
  const alert = data ? fleetAlertHtml(data) : "";
  if (!live.reported && !cards.length && !waits.length) {
    // Nothing reported and nothing in flight: the quiet line (with its setup row) stands in for the list.
    if (checking) return alert + `<p class="meter-sub agents-loading">Checking requests…</p>`;
    return alert + (data ? `<div class="sys-empty">No agents reported yet.</div>${typeof setupRowHtml === "function" ? setupRowHtml("teams") : ""}`
      : `<p class="meter-sub agents-loading">Loading teams…</p>`);
  }
  return `${alert}<section class="agents-list" id="sysTeams" data-tile-group="teams">${head}`
    + `${cards.map(agentsCardHtml).join("")}${_agentsWaitsHtml(waits)}</section>`;
}

// --demo catalog: one sample row per team status (the five words, then a team nothing fresh is known about).
function demoCatalogTeamsHtml() {
  const now = Date.now() / 1000;
  const row = (owner, status, active, roster, extra = {}) => ({ owner, status, fleet_status: status, active_count: active, roster_count: roster, seen_ts: now, ...extra });
  const pulse = [
    row("north", "waiting_on_you", 1, 3, {
      waiting_count: 1, waiting_cards: [{ code: "NS4", kind: "decision", subject: "Approve the pricing page copy" }],
      priority: { text: "Get the first ten customers through checkout", set_at: "", age_seconds: 2 * 86400 },
    }),
    row("relay", "down", 0, 2),
    row("ledger", "stalled", 1, 4, { priority: { text: "Close the books for November", set_at: "", age_seconds: 9 * 86400 } }),
    row("atlas", "working", 2, 5),
    row("garden", "quiet", 0, 1),
    { owner: "harbor", status: null, fleet_status: null, active_count: 0, roster_count: 2, seen_ts: now - 240 },
  ];
  const workspaces = pulse.map(r => ({ id: r.owner, label: r.owner[0].toUpperCase() + r.owner.slice(1) }));
  const { teams } = window.SteerCore.fleetByTeam([], pulse, { workspaces, nowSec: now });
  return `<div class="cat-sec-h">Team Status</div><div class="team-list">${teams.map(teamRowHtml).join("")}</div>`;
}


// ---- Priority: the operator's own line. The server shares changes with the team. ----

function _teamPulseRow(owner) {
  const rows = lastSystemData && Array.isArray(lastSystemData.pulse) ? lastSystemData.pulse : [];
  return rows.find(r => r && r.owner === owner) || null;
}

function _teamRepaint() {
  if (typeof lastSystemData !== "undefined" && lastSystemData && typeof renderSystemPage === "function") renderSystemPage(lastSystemData);
}

// A re-render (a poll, a toggle) rebuilds the field: the typed words live in teamPriorityEdit, and focus with its
// caret is put back so typing is never interrupted.
function teamsBeforeRender() {
  // A failed Keep this week has no draft to protect: once its row is folded, the error line goes with it.
  const e = teamPriorityEdit;
  if (e && !e.editing && !e.saving && !openSystemTiles.has(`team:${e.owner}`)) teamPriorityEdit = null;
  const el = typeof document !== "undefined" ? document.activeElement : null;
  // A fold button keeps focus across a repaint.
  const fold = el?.closest?.("#sysTeams button[data-owner]");
  if (fold) return { fold: String(fold.dataset.owner).replace(/["\\]/g, "") };
  if (!el || el.id !== "teamPriorityInput") return null;
  return { start: el.selectionStart, end: el.selectionEnd };
}

function teamsAfterRender(held) {
  if (!held) return;
  if (held.fold) {
    try { document.querySelector(`#sysTeams button[data-owner="${held.fold}"]`)?.focus({ preventScroll: true }); } catch (_) {}
    return;
  }
  const el = document.getElementById("teamPriorityInput");
  if (!el) return;
  try {
    el.focus({ preventScroll: true });
    el.setSelectionRange(held.start, held.end);
  } catch (_) {}
}

function editTeamPriority(owner) {
  if (!TEAM_OWNER_RE.test(owner)) return;
  const p = window.SteerCore.teamPriority(_teamPulseRow(owner));
  const kept = teamPriorityEdit && teamPriorityEdit.owner === owner ? teamPriorityEdit.text : null;
  teamPriorityEdit = { owner, editing: true, text: kept !== null && kept !== undefined ? kept : (p ? p.text : ""), saving: false, failed: null };
  openSystemTiles.add(`team:${owner}`);
  _teamRepaint();
  const el = document.getElementById("teamPriorityInput");
  if (el) try { el.focus({ preventScroll: true }); el.setSelectionRange(el.value.length, el.value.length); } catch (_) {}
}

function cancelTeamPriority() {
  teamPriorityEdit = null;
  _teamRepaint();
}

async function sendTeamPriority(owner, body) {
  if (!TEAM_OWNER_RE.test(owner) || (teamPriorityEdit && teamPriorityEdit.owner === owner && teamPriorityEdit.saving)) return false;
  const prev = teamPriorityEdit && teamPriorityEdit.owner === owner ? teamPriorityEdit : { owner, editing: false, text: "" };
  teamPriorityEdit = { ...prev, saving: true, failed: null };
  _teamRepaint();
  try {
    const res = await fetch(`/api/team/${encodeURIComponent(owner)}/priority`, {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => null);
    if (!res.ok || !data || data.ok !== true) throw new Error((data && data.error) || `HTTP ${res.status}`);
    const row = _teamPulseRow(owner);
    if (row) {
      if (data.priority) row.priority = data.priority;
      else delete row.priority;
    }
    if (teamPriorityEdit && teamPriorityEdit.owner === owner) teamPriorityEdit = null;
    _teamRepaint();
    return true;
  } catch (_) {
    // The draft stays exactly as typed; Retry sends the same request again.
    if (teamPriorityEdit && teamPriorityEdit.owner === owner) teamPriorityEdit = { ...teamPriorityEdit, saving: false, failed: body };
    _teamRepaint();
    return false;
  }
}

// Clear is like every other action: it leaves at once, says so, and waits out the shared Undo window (undo.js).
function clearTeamPriority(owner) {
  if (!TEAM_OWNER_RE.test(owner) || _priorityClearPending.has(owner)) return;
  if (teamPriorityEdit && teamPriorityEdit.owner === owner && teamPriorityEdit.saving) return;
  if (typeof scheduleUndoable !== "function") { sendTeamPriority(owner, { text: "" }); return; }
  const kept = teamPriorityEdit && teamPriorityEdit.owner === owner ? teamPriorityEdit : null;
  const name = typeof ownerName === "function" ? ownerName(owner) : owner;
  _priorityClearPending.add(owner);
  teamPriorityEdit = null;
  _teamRepaint();
  const putBack = () => { _priorityClearPending.delete(owner); _teamRepaint(); };
  scheduleUndoable(`${name} priority cleared`, {
    onUndo: () => {
      _priorityClearPending.delete(owner);
      teamPriorityEdit = kept ? { ...kept, saving: false, failed: null } : null;
      _teamRepaint();
    },
    onDrop: putBack,
    onCommit: async live => {
      if (!live()) { putBack(); return; }
      // Hidden until the server answers, so the old line never flashes back while the PUT is in flight.
      try { await sendTeamPriority(owner, { text: "" }); } finally { putBack(); }
    },
  });
}

function saveTeamPriority(owner) {
  const edit = teamPriorityEdit && teamPriorityEdit.owner === owner ? teamPriorityEdit : null;
  if (!edit) return;
  const text = String(edit.text || "").replace(/\s+/g, " ").trim().slice(0, window.SteerCore.PRIORITY_MAX_CHARS);
  // Saving an empty field clears a line that exists, and is a plain Cancel when there is none.
  if (!text && !window.SteerCore.teamPriority(_teamPulseRow(owner))) { cancelTeamPriority(); return; }
  if (!text) { clearTeamPriority(owner); return; }
  sendTeamPriority(owner, { text });
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("click", ev => {
    const btn = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-team-act]") : null;
    if (!btn) return;
    ev.preventDefault();
    const owner = String(btn.dataset.owner || "");
    const act = btn.dataset.teamAct;
    if (act === "edit") editTeamPriority(owner);
    else if (act === "cancel") cancelTeamPriority();
    else if (act === "clear") clearTeamPriority(owner);
    else if (act === "renew") sendTeamPriority(owner, { renew: true });
    else if (act === "retry" && teamPriorityEdit && teamPriorityEdit.owner === owner && teamPriorityEdit.failed) {
      sendTeamPriority(owner, teamPriorityEdit.failed);
    }
  });
  document.addEventListener("input", ev => {
    const el = ev.target;
    if (el && el.id === "teamPriorityInput" && teamPriorityEdit && teamPriorityEdit.owner === el.dataset.owner) {
      teamPriorityEdit.text = el.value;
    }
  });
  document.addEventListener("submit", ev => {
    const form = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-team-form]") : null;
    if (!form) return;
    ev.preventDefault();
    saveTeamPriority(String(form.dataset.teamForm || ""));
  });
  document.addEventListener("keydown", ev => {
    if (ev.key === "Escape" && ev.target && ev.target.id === "teamPriorityInput") {
      ev.preventDefault();
      ev.stopPropagation();
      const owner = ev.target.dataset.owner;
      cancelTeamPriority();
      document.querySelector(`button[data-tile-key="team:${CSS.escape(String(owner || ""))}"]`)?.focus({ preventScroll: true });
    }
  });
}
