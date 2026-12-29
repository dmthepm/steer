// Fleet: the agents and the box they run on. One tab row, picked by a pinned bottom segmented control, and it
// always opens on Agents (no smart landing):
//   Agents  — one card per workspace: its team (status word, quiet duration, operator priority, agents) and the
//             requests in flight for it (Working rows: open, Nudge, status, ETA); teams.js draws the cards.
//             While anything alerts, one line at the top jumps to Machine.
//   Machine — "is the box ok, and what runs on it?": vitals band, Needs you (every alert and its actions),
//             Host, Watchers · Steer service · Other boxes, then Playbooks (presets + workspace playbooks).
// The other door, You (Later, History, Settings), is activity.js. The header pills never change their labels:
// You carries a count while Later is not empty, Fleet a dot at the alert level (steer_core fleetDoorState).
let lastSystemData = null;
// HS622: the last /api/system fetch failed. The Machine band then blanks its host rows instead of keeping old numbers.
let systemFetchFailed = false;
let systemSegment = "agents";
let pendingNeedsMatch = "";
const openSystemTiles = new Set();

// The persisted view for the open tab: "system:agents" | "system:machine".
function _systemView() {
  return `system:${systemSegment}`;
}

// The two header doors. Their labels never change: You shows a count only while Later is not empty, and
// Fleet's dot follows the alert level (ok / warn / crit).
function updateDoors(data = lastSystemData) {
  const act = typeof activityCounts === "function" ? activityCounts() : { later: 0 };
  const you = window.SteerCore.youDoorState(act);
  const fleet = window.SteerCore.fleetDoorState(data);
  const youBtn = document.getElementById("youBtn");
  if (youBtn) {
    youBtn.setAttribute("aria-label", you.aria);
    const n = document.getElementById("youCount");
    if (n) {
      n.textContent = you.count ? String(you.count > 99 ? "99+" : you.count) : "";
      n.hidden = !you.count;
    }
  }
  const fleetBtn = document.getElementById("fleetBtn");
  if (fleetBtn) {
    fleetBtn.classList.toggle("is-warn", fleet.level === "warn");
    fleetBtn.classList.toggle("is-crit", fleet.level === "crit");
    fleetBtn.setAttribute("aria-label", fleet.aria);
  }
  return { you, fleet };
}

// Fleet always opens on Agents; an alert shows there as one line that jumps to Machine.
function openFleetFromDoor() {
  triggerHaptic();
  return openSystemPage(false, "", "agents");
}

// A door opening during boot joins that read. Manual refresh supersedes any older read,
// including one whose HTTP response arrived but whose JSON is still being decoded.
let systemRequest = null;
function requestSystem(force, doorEpoch = null) {
  if (!force && systemRequest) {
    if (doorEpoch !== null) systemRequest.doorEpoch = doorEpoch;
    return systemRequest.promise;
  }
  const request = { doorEpoch };
  systemRequest = request;
  request.promise = readSystem(request, force).finally(() => {
    if (systemRequest === request) systemRequest = null;
  });
  return request.promise;
}

async function readSystem(request, force) {
  let data, failure;
  try {
    const res = await fetch(force ? "/api/system?refresh=1" : "/api/system");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    data = await res.json();
  } catch (error) {
    failure = error;
  }
  const door = request.doorEpoch !== null;
  if (systemRequest !== request || (door && request.doorEpoch !== viewEpoch)) return null;
  systemFetchFailed = !data;
  if (!data) {
    if (!lastSystemData && isFleetPageOpen()) renderSystemPage(null);
    else repaintLiveHost();
    if (door && lastSystemData) toast("Fleet telemetry error: " + failure?.message);
    return null;
  }
  lastSystemData = data;
  updateDoors(data);
  if (isFleetPageOpen() && (door || !repaintLiveHost())) renderSystemPage(data);
  if (document.querySelector?.(".pb-tag:not(.is-live)") && typeof renderDeck === "function") renderDeck();
  if (data.incident_watch) setQuietAlerts(_collectSystemActiveAlerts(data.incident_watch));
  return data;
}

async function refreshSystemDot() {
  return requestSystem(false);
}

// HS622: each background poll (answered or failed) repaints only the open Machine band and its expanded Host
// tiles, so a stalled host turns into dashes and an age instead of leaving the last numbers on show.
function repaintLiveHost() {
  if (systemSegment !== "machine" || !lastSystemData || typeof document === "undefined" || !document.getElementById) return false;
  if (!document.getElementById("sysPage")?.classList.contains("open")) return false;
  const band = document.getElementById("sysVitalsBand");
  if (!band) return false;
  // Keep keyboard focus on the same band control across the in-place repaint.
  const active = document.activeElement;
  const had = active && typeof band.contains === "function" && band.contains(active)
    ? (active.dataset?.tileKey ? `[data-tile-key="${active.dataset.tileKey}"]` : (active.dataset?.ctxId ? `[data-ctx-id="${active.dataset.ctxId}"]` : "")) : "";
  const groups = window.SteerCore.machineTileGroups(lastSystemData, [_offlineCacheTile()]);
  band.outerHTML = vitalsBandHtml(groups, lastSystemData);
  const card = document.getElementById("sysVitalsCard");
  const host = groups.find(g => g.id === "host");
  if (card && host) card.outerHTML = tileGroupHtml(_liveHostGroup(host, lastSystemData), "sysVitalsCard");
  if (had) document.getElementById("sysVitalsBand")?.querySelector?.(had)?.focus({ preventScroll: true });
  if (typeof syncContextTriggers === "function") syncContextTriggers();
  return true;
}

// HS622: expiry runs on its own clock while Fleet is open, so a poll that is held, skipped or hanging (a
// stalled host can take 20s+ to answer, or never) still blanks the band once the reading passes 120s.
// It repaints only when the shown age changes, never on every tick.
const HOST_AGE_TICK_MS = 10000;
let hostAgeTimer = null;
function hostAgeTick() {
  const page = typeof document !== "undefined" && document.getElementById ? document.getElementById("sysPage") : null;
  if (!page?.classList.contains("open")) { _stopHostAgeTicker(); return false; }
  const band = document.getElementById("sysVitalsBand");
  if (!band || !lastSystemData) return false;
  if (_hostAge(lastSystemData).text === (band.dataset?.hostAge || "")) return false;
  return repaintLiveHost();
}
function _startHostAgeTicker() {
  if (hostAgeTimer === null && typeof setInterval === "function") hostAgeTimer = setInterval(hostAgeTick, HOST_AGE_TICK_MS);
}
function _stopHostAgeTicker() {
  if (hostAgeTimer !== null && typeof clearInterval === "function") clearInterval(hostAgeTimer);
  hostAgeTimer = null;
}

let businessPulse = [];

// A team's health on the Pulse strip: one of the five status words (core teamStatus), or, while it waits on
// you, what it is waiting for (the first waiting card's subject).
function pulseBadge(row) {
  const waiting = window.SteerCore.waitingPill(row);
  if (waiting) return `<span class="pulse-badge is-waiting is-alert" title="${esc(waiting.label)}">${esc(waiting.text)}</span>`;
  const st = window.SteerCore.teamStatus(row);
  const cls = st.key === "down" ? " is-alert is-crit" : (st.key === "stalled" || st.key === "waiting_on_you" ? " is-alert" : "");
  return `<span class="pulse-badge${cls}">${esc(st.label)}</span>`;
}

// Status primitives (docs/DESIGN.md): live panes read "N agents"; "working" is reserved for requests.
function pulseSummary(row) {
  const raw = window.SteerCore.pulseSummaryLine(row);
  if (!raw || raw === "No updates reported") return "";
  const line = esc(raw);
  return `<span class="pulse-summary" title="${line}">${line}</span>`;
}

// HS67 / HS119: calm Alerts badge (Urgent > breaker > Watch) only while Incident Watch has something active.
function pulseIncidentBadge(row) {
  const inc = row && row.incident;
  if (!inc) return "";
  const p0 = Number(inc.p0) || 0, p1 = Number(inc.p1) || 0;
  if (p0 > 0) return `<span class="pulse-badge is-crit">${p0 > 1 ? `${p0} urgent alerts` : "Urgent alert"}</span>`;
  if (inc.breaker_tripped === true) return `<span class="pulse-badge is-alert">Breaker tripped</span>`;
  if (p1 > 0) return `<span class="pulse-badge">${p1 > 1 ? `${p1} watch alerts` : "Watch alert"}</span>`;
  return "";
}

// D248: team labels and membership come from the configured workspaces (plus any team the server
// reports), never from the two-team pulseTeams map alone. Every label is escaped where it is rendered.
const TEAM_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;

function teamWorkspaces() {
  const list = Array.isArray(WORKSPACE_LIST) ? WORKSPACE_LIST.filter(w => w && typeof w === "object" && w.id) : [];
  for (const [id, label] of Object.entries(pulseTeams)) {
    if (!list.some(w => w.id === id)) list.push({ id, label, pulse: true });
  }
  return list;
}

function pulseTeamLabel(row) {
  const owner = String((row && row.owner) || "");
  return window.SteerCore.teamLabel(owner, { row, workspaces: teamWorkspaces() });
}

function isKnownTeam(owner) {
  const own = String(owner || "");
  if (!TEAM_OWNER_RE.test(own)) return false;
  return teamWorkspaces().some(w => w.id === own)
    || businessPulse.some(r => r && r.owner === own)
    || (Array.isArray(lastSystemData?.fleet) && lastSystemData.fleet.some(a => a && a.owner === own));
}

// Calm Balance Deck rows: active / alerting teams + configured priority teams (never all quiet teams).
function quietPulseRows() {
  return window.SteerCore.quietStripRows(businessPulse, teamWorkspaces());
}

// HS199=A / D182: quiet Balance Deck footer strip. Collapsed: one tone dot + one calm line +
// chevron (no "Daily Pulse" label). Expanded: Active Alerts, Parked Actions, Live Teams.
// Session-only open state survives re-renders.
let pulseMiniOpen = false;
let quietAlerts = [];
function setPulseMiniOpen(open) { pulseMiniOpen = Boolean(open); }
function setQuietAlerts(list) {
  quietAlerts = (Array.isArray(list) ? list : []).filter(a => a && typeof a === "object").slice(0, 50);
}

function _quietSummary(rows) {
  const input = {
    pulse: rows,
    alerts: quietAlerts,
    parkedCount: Array.isArray(parkedActionItems) ? parkedActionItems.length : 0,
    completedToday: Number((typeof recentStatsCache !== "undefined" && recentStatsCache && recentStatsCache.cleared_today) || 0),
  };
  return window.SteerCore.summarizeQuietPulseStrip(input);
}

function _quietAlertRows() {
  return window.SteerCore.quietAlertRows([], quietAlerts);
}

function renderQuietPulseStrip() {
  const rows = quietPulseRows();
  const sum = _quietSummary(rows);
  const parked = Array.isArray(parkedActionItems) ? parkedActionItems.length : 0;
  if (!rows.length && !quietAlerts.length && !parked && sum.tone === "calm" && sum.text === "All calm") return "";
  const dots = rows.map(row => `<span class="quiet-dot is-${esc(window.SteerCore.quietTeamTone(row))}" title="${esc(pulseTeamLabel(row))}"></span>`).join("");
  const alertsHtml = quietAlerts.length ? `<div class="quiet-sec">
      <div class="quiet-sec-h">Active Alerts</div>
      ${_quietAlertRows().map(a => {
        const tone = a.urgent ? "is-urgent" : "is-watch";
        return a.code && isKnownTeam(a.owner) // else the alert itself: no card is asked for without its workspace
          ? `<button class="quiet-row" type="button" data-code="${esc(a.code)}" data-owner="${esc(a.owner)}" onclick="openTeamTileCard(event, this.dataset.code, this.dataset.owner)"><span class="quiet-row-dot ${tone}"></span><span class="quiet-row-text">${esc(a.label)}</span><span class="quiet-row-meta">${esc(a.code)}</span></button>`
          : `<button class="quiet-row" type="button" data-needs-match="${esc(a.label)}" onclick="focusSystemActiveAlerts(this.dataset.needsMatch)"><span class="quiet-row-dot ${tone}"></span><span class="quiet-row-text">${esc(a.label)}</span></button>`;
      }).join("")}
    </div>` : "";
  const parkedHtml = parked ? `<div class="quiet-sec">
      <div class="quiet-sec-h">Parked Actions</div>
      <button class="quiet-row" type="button" onclick="openMyActionsShelf()"><span class="quiet-row-dot is-action"></span><span class="quiet-row-text">${parked} parked in My Actions</span><span class="quiet-row-meta">Open</span></button>
    </div>` : "";
  const teamsHtml = rows.length ? `<div class="quiet-sec">
      <div class="quiet-sec-h">Live Teams</div>
      ${rows.map(row => `<div class="quiet-team">
        <button class="daily-pulse-row" type="button" data-pulse-team="${esc(row.owner)}" onclick="openPulseTeam(this.dataset.pulseTeam)">
          <span class="pulse-team-line">${esc(pulseTeamLabel(row))} ${pulseBadge(row)}${pulseIncidentBadge(row)}</span>
          ${pulseSummary(row)}
        </button>
      </div>`).join("")}
    </div>` : "";
  return `<details class="quiet-strip is-${esc(sum.tone)}" id="quietStrip"${pulseMiniOpen ? " open" : ""} ontoggle="setPulseMiniOpen(this.open)">
    <summary aria-label="${esc(sum.text)}">
      <span class="quiet-tone-dot is-${esc(sum.tone)}" aria-hidden="true"></span>
      <span class="quiet-line">${esc(sum.text)}</span>
      <span class="quiet-dots" aria-hidden="true">${dots}</span>
      <svg class="drawer-chev" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
    </summary>
    <div class="quiet-body">${alertsHtml}${parkedHtml}${teamsHtml}</div>
  </details>`;
}

// HS228: My Actions lives in You › Later.
function openMyActionsShelf() {
  if (typeof revealInYouLater === "function") revealInYouLater("", "actionsSection");
}

async function openPulseTeam(owner) {
  if (!isKnownTeam(owner)) return;
  const row = businessPulse.find(p => p.owner === owner);
  // The same waitingPill the row was drawn from decides the jump: a pill on screen always opens its card.
  const waiting = window.SteerCore.waitingPill(row);
  if (waiting) {
    await openTeamTileCard(null, waiting.code, waiting.owner);
  } else if (row?.incident && ((Number(row.incident.p0) || 0) > 0 || (Number(row.incident.p1) || 0) > 0)) {
    const totalAlerts = (Number(row.incident.p0) || 0) + (Number(row.incident.p1) || 0);
    const firstCode = window.SteerCore.storedCardCode(row.incident.first_steer_code);
    if (totalAlerts === 1 && firstCode) {
      await openTeamTileCard(null, firstCode, owner); // the badge is this team's: its card, never a twin's
    } else {
      await openSystemPage(false, "__alerts__");
    }
  } else {
    await openSystemPage(false, owner);
  }
}

function _collectSystemActiveAlerts(iw) {
  return window.SteerCore.collectActiveAlerts(iw);
}

// A team's Incident Watch alert (steer_core teamIncident) on Fleet › Agents: a calm badge in the closed row and one
// row in the open card. The row opens the team's own alert card when exactly one alert has one, else Needs you.
function teamIncidentBadgeHtml(team) {
  const inc = team.incident;
  return inc ? `<span class="team-incident-badge is-${inc.level === "crit" ? "crit" : "watch"}"><span class="team-incident-dot" aria-hidden="true"></span>${esc(inc.label)}</span>` : "";
}

function teamIncidentRowHtml(team) {
  const inc = team.incident;
  if (!inc) return "";
  const code = inc.total === 1 && inc.firstCardCode && isKnownTeam(team.owner) ? inc.firstCardCode : "";
  return `<button class="team-card is-alert is-${inc.level === "crit" ? "crit" : "watch"}" type="button" data-owner="${esc(team.owner)}" data-alert-code="${esc(code)}"`
    + ` aria-label="${esc(`${inc.label}. ${code ? `Open alert card ${code}` : "Open Needs you"}`)}" onclick="openTeamIncident(event, this)">`
    + `<span class="team-incident-dot" aria-hidden="true"></span><span class="team-card-t">${esc(inc.label)}</span>`
    + `<span class="team-card-m">${esc(code || "Needs you ›")}</span></button>`;
}

function openTeamIncident(event, btn) {
  const { alertCode, owner } = btn.dataset;
  if (alertCode) openTeamTileCard(event, alertCode, owner);
  else focusSystemActiveAlerts(owner);
}

function focusSystemActiveAlerts(match = pendingNeedsMatch) {
  pendingNeedsMatch = "";
  const card = document.getElementById("sysNeedsYou");
  if (!card || systemSegment !== "machine") {
    if (systemSegment === "machine" && document.getElementById("sysPage")?.classList.contains("open") && !window.SteerCore.needsYouModel(lastSystemData).count) return;
    pendingNeedsMatch = match; openSystemPage(false, "__alerts__"); return;
  }
  const rows = window.SteerCore.needsYouModel(lastSystemData).rows;
  const row = rows.find(r => r.incident && (!match || [r.id, r.incident.business, r.incident.business_label, r.incident.short_id, [r.incident.business_label || r.incident.business, r.incident.short_id || r.incident.title].filter(Boolean).join(" · ")].includes(match)));
  if (row) {
    for (const key of openSystemTiles) if (key.startsWith("needs:") && key !== "needs:more") openSystemTiles.delete(key);
    openSystemTiles.add(row.key);
    if (rows.indexOf(row) >= 5) openSystemTiles.add("needs:more");
    renderSystemPage(lastSystemData);
  }
  document.getElementById("sysNeedsYou")?.scrollIntoView({ block: "start", behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
}

// `owner`: the workspace of the alert that was tapped (a System alert row names one). The server then closes
// out only that workspace's card. A card's own button (deck, Detail) passes the card's owner the same way.
// A third argument that is not a workspace (a missing data-owner) sends nothing, never the code alone.
// D496: the ask reaches an agent at once, so it waits in the shared 12s Undo window first (undo.js).
function requestSentryCloseout(code, btnEl = null, owner) {
  if (steerReadOnly()) return;
  const clean = window.SteerCore.storedCardCode(code);
  const bound = arguments.length > 2;
  if (!clean || (bound && (typeof owner !== "string" || !owner))) {
    toast("No linked alert card for closeout");
    return;
  }
  const prevLabel = btnEl ? btnEl.textContent : "";
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "Requesting…";
  }
  const restore = () => {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = prevLabel || "Ask agent to close in Sentry";
    }
  };
  scheduleUndoable(`Asking ${bound ? ownerName(owner) : "the agent"} to close ${clean} in Sentry`, {
    onUndo: restore,
    onCommit: live => _sendSentryCloseout(bound ? { code: clean, owner } : { code: clean }, btnEl, restore, live),
  });
}

// live(): the tap's sign-in (undo.js). An answer heard after a change touches nothing.
async function _sendSentryCloseout(body, btnEl, restore, live = () => true) {
  try {
    const res = await fetch("/api/alert-close-request", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body),
      keepalive: true,
    });
    const rawText = await res.text();
    let data = {};
    try { data = JSON.parse(rawText) || {}; } catch (_) {}
    if (!live()) return;
    // Only Steer's own acknowledgement for this card counts (an HTML 200 is a failure).
    if (!res.ok || data.code !== body.code) throw new Error(data.error || (res.ok ? "no confirmation" : `HTTP ${res.status}`));
    if (btnEl) {
      btnEl.classList.add("is-done");
      btnEl.textContent = data.coalesced ? "Already requested ✓" : "Closeout requested ✓";
    }
    const sid = data.short_id || body.code;
    const who = data.target_agent || "agent";
    undoNote(data.coalesced ? `Closeout already requested for ${sid}` : `Asked ${who} to close ${sid} in Sentry`);
  } catch (e) {
    if (!live()) return;
    restore();
    undoNote("Closeout error: " + e.message);
  }
}

// Provider marks for Capacity tiles (inline so they keep their brand colours in every theme).
const PROVIDER_SVGS = {
  claude: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 2.5v19M4.2 7.2l15.6 9.6M19.8 7.2L4.2 16.8" stroke="#D97757" stroke-width="2.4" stroke-linecap="round"/></svg>`,
  codex: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><polygon points="12,2.8 19.8,7.3 19.8,16.7 12,21.2 4.2,16.7 4.2,7.3" stroke="#10A37F" stroke-width="2.1" stroke-linejoin="round"/><circle cx="12" cy="12" r="3" stroke="#10A37F" stroke-width="2"/></svg>`,
  agy: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 2.5C13.1 8.1 15.9 10.9 21.5 12C15.9 13.1 13.1 15.9 12 21.5C10.9 15.9 8.1 13.1 2.5 12C8.1 10.9 10.9 8.1 12 2.5Z" fill="#4285F4"/></svg>`,
  jev: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3L19.5 6.8V12.5C19.5 16.8 16.3 19.9 12 21.2C7.7 19.9 4.5 16.8 4.5 12.5V6.8L12 3Z" stroke="#248F88" stroke-width="2.1" stroke-linejoin="round"/></svg>`,
};
const PROVIDER_ICON_KEYS = { "provider-claude": "claude", "provider-codex": "codex", "provider-agy": "agy", "provider-jev": "jev" };

const _askWho = () => (typeof ctxAskLabel === "function" ? ctxAskLabel() : "System");

function needsYouHtml(data) {
  const model = window.SteerCore.needsYouModel(data);
  const keys = new Set(model.rows.map(r => r.key));
  for (const key of openSystemTiles) if (key.startsWith("needs:") && key !== "needs:more" && !keys.has(key)) openSystemTiles.delete(key);
  if (!model.count) return "";
  const more = openSystemTiles.has("needs:more");
  const tags = { incident: "Sentry", agent: "Agents", delivery: "Deliveries", machine: "Machine", spend: "Spend" };
  const rows = model.rows.slice(0, more ? undefined : 5).map(r => {
    const open = openSystemTiles.has(r.key);
    let body = "";
    if (r.incident) {
      const a = r.incident;
      const code = window.SteerCore.storedCardCode(a.steer_card_code);
      const valid = Boolean(code);
      // The card is the alert's workspace's. An alert that names no workspace we know gets no card action:
      // neither "Open card" nor "Ask agent to close".
      const owner = window.SteerCore.alertWorkspace(a);
      const url = safeHttpUrl(a.permalink) ? String(a.permalink) : "";
      body = `<p class="needs-why">${esc([a.title, a.user_count ? `${a.user_count} users` : "", a.count ? `${a.count} events` : "", a.last_seen ? relAge(a.last_seen) : ""].filter(Boolean).join(" · "))}</p><div class="needs-actions">
        ${valid && isKnownTeam(owner) ? `<button class="stuck-btn" type="button" data-code="${code}" data-owner="${esc(owner)}" onclick="openTeamTileCard(event, this.dataset.code, this.dataset.owner)">Open card</button>` : ""}
        ${url ? `<a class="stuck-btn needs-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Sentry ↗</a>` : ""}
        ${valid && isKnownTeam(owner) ? `<button class="stuck-btn" type="button" data-needs-card="${code}" data-owner="${esc(owner)}" onclick="requestSentryCloseout(this.dataset.needsCard, this, this.dataset.owner)">Ask agent to close</button>` : ""}
        ${needsMessageTeamHtml(r, owner, url)}</div>`;
    } else if (r.kind === "delivery") {
      body = typeof stuckDeliveriesHtml === "function" ? stuckDeliveriesHtml(true) : "";
    } else {
      body = `<div class="needs-actions"><button class="fix-btn" type="button" data-ctx-kind="needs" data-ctx-id="${r.id}" data-ctx-level="${r.level}" data-ctx-label="${esc(r.title)}">${esc(`Ask ${_askWho()}…`)}</button></div>`;
    }
    return `<div class="needs-row${open ? " is-open" : ""}" onkeydown="needsRowKey(event, this.querySelector('.needs-face'))"><button class="needs-face" type="button" id="needs-face-${r.id}" data-needs-id="${r.id}" aria-expanded="${open}" aria-controls="needs-body-${r.id}" onclick="toggleNeedsRow(this.dataset.needsId)">
      <span class="needs-dot is-${r.level}" aria-hidden="true"></span><span class="needs-copy"><span class="needs-title">${esc(r.title)}</span><span class="needs-meta">${esc([tags[r.kind], r.why].filter(Boolean).join(" · "))}</span></span><span class="needs-chev" aria-hidden="true">›</span></button>
      <div class="needs-body" id="needs-body-${r.id}"${open ? "" : " hidden"}>${body}</div></div>`;
  }).join("");
  const audit = model.allIds.length >= 2 && typeof fixButtonHtml === "function" ? fixButtonHtml("needs", "all", { label: `Audit all (${model.allIds.length})` }) : "";
  return `<section class="needs-card" id="sysNeedsYou" aria-label="Needs you"><div class="needs-header"><span tabindex="-1" id="needsHeading">NEEDS YOU · ${model.count}</span>${audit}</div>${rows}${model.count > 5 ? `<button class="needs-more" type="button" aria-expanded="${more}" onclick="toggleNeedsMore()">${more ? "Show less" : `+${model.count - 5} more`}</button>` : ""}</section>`;
}

// D502: "Message <Team>" on an alert its workspace owns raises the contextual composer for that team,
// prefilled with the issue (id and title as text, the Sentry link as a link chip). Data-* only.
function needsMessageTeamHtml(r, owner, url) {
  const a = r.incident;
  // Only a team the composer can send to: its roster, never the System fallback under another name.
  if (!a || !isKnownTeam(owner) || typeof _ctxOwners !== "function" || !_ctxOwners().includes(owner)) return "";
  const team = ownerName(owner);
  const line = [a.short_id ? `Sentry ${a.short_id}` : "Sentry issue", a.title].filter(Boolean).join(": ");
  return `<button class="stuck-btn" type="button" data-ctx-kind="needs" data-ctx-id="${r.id}" data-ctx-owner="${esc(owner)}" data-ctx-level="${r.level}"
          data-ctx-label="${esc(r.title)}" data-ctx-prefill="${esc(line)}"${url ? ` data-ctx-link="${esc(url)}"` : ""} aria-label="${esc(`Message ${team} about ${a.short_id || "this alert"}`)}">${esc(`Message ${team}`)}</button>`;
}

function toggleNeedsRow(id) {
  const key = `needs:${id}`;
  const was = openSystemTiles.has(key);
  for (const k of openSystemTiles) if (k.startsWith("needs:") && k !== "needs:more") openSystemTiles.delete(k);
  if (!was) openSystemTiles.add(key);
  if (typeof triggerHaptic === "function") triggerHaptic();
  renderSystemPage(lastSystemData);
  document.getElementById(`needs-face-${id}`)?.focus({ preventScroll: true });
}

function needsRowKey(ev, el) {
  if (ev.key !== "Escape" || !openSystemTiles.has(`needs:${el.dataset.needsId}`)) return;
  ev.preventDefault(); ev.stopPropagation(); toggleNeedsRow(el.dataset.needsId);
}

function toggleNeedsMore() {
  if (openSystemTiles.has("needs:more")) openSystemTiles.delete("needs:more");
  else openSystemTiles.add("needs:more");
  renderSystemPage(lastSystemData);
  document.querySelector(".needs-more")?.focus({ preventScroll: true });
}

const HOST_STRIP_ICON = `<svg class="sys-host-icon" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><line x1="7" y1="7.5" x2="7.01" y2="7.5"/><line x1="7" y1="16.5" x2="7.01" y2="16.5"/></svg>`;

// host strip (Machine › infra footer) = server icon · clean host name badge · muted "up Nd" (no load text:
// the Load tile already says how backed up the host is).
function machineHostStripHtml(data) {
  const parts = window.SteerCore.machineStripParts(data);
  const age = data.collected_at ? relAge(data.collected_at) : "";
  return `<div class="sys-strip sys-host-strip">
      <span class="sys-strip-main sys-host-main">${HOST_STRIP_ICON}<span class="sys-host-name" title="${esc(parts.host)}">${esc(parts.host)}</span>${parts.uptime ? `<span class="sys-host-up">${esc(parts.uptime)}</span>` : ""}</span>
      ${age ? `<span class="sys-strip-age">Updated ${esc(age)}</span>` : ""}
    </div>`;
}

// Machine, part 1: the 2-column vitals band. Left = combined Fleet Quota rollup (or single pool when
// only 1 exists): big %, combined bar, quiet peak/count subline; right = Mem · Disk · Swap · Load
// slim meters. Each column is a <button> that expands its full tiles (Capacity / Host) right below.
function vitalsMeterHtml(pct, pace) {
  if (typeof pct !== "number" || !Number.isFinite(pct)) return "";
  const paceMark = typeof pace === "number" && Number.isFinite(pace)
    ? `<span class="tile-pace" style="left:${Math.min(100, Math.max(0, pace)).toFixed(1)}%"></span>` : "";
  return `<span class="tile-bar" aria-hidden="true"><span class="tile-fill" style="width:${Math.min(100, Math.max(0, pct))}%"></span>${paceMark}</span>`;
}

function _hostAge(data) {
  return window.SteerCore.hostReadingAge(data, Date.now(), { failed: systemFetchFailed });
}

// A stale host reading shows no old numbers in the expanded Host tiles either: dashes, unknown tone, no bar.
function _liveHostGroup(g, data) {
  if (!g || !_hostAge(data).stale) return g;
  return { ...g, tiles: g.tiles.map(t => ({ ...t, value: "—", unit: "", pct: null, pace_pct: null, level: "unknown", detail: "", more: [], vital: "" })) };
}

function vitalsBandHtml(groups, data = null) {
  const hostName = data ? window.SteerCore.machineStripParts(data).host : "";
  const age = data ? _hostAge(data) : { stale: false, text: "" };
  const v = window.SteerCore.liveVitals(groups, { hostStale: age.stale });
  if (!v || (!v.quota && !v.host.length)) return "";
  const lvl = l => (["ok", "warn", "crit", "unknown"].includes(l) ? l : "unknown");
  const col = (key, cls, label, inner, targetId) => {
    const open = openSystemTiles.has(`band:${key}`);
    return `<button class="vitals-col ${cls}" type="button" data-tile-key="band:${key}" aria-expanded="${open ? "true" : "false"}"${open ? ` aria-controls="${targetId}"` : ""}
        aria-label="${esc(label)}" onclick="toggleSystemTile(this)">${inner}</button>`;
  };
  const q = v.quota;
  const quota = q ? col("capacity", `vitals-quota is-${lvl(q.level)}`,
    `Quota ${q.value}${q.sub ? `, ${q.sub}` : ""}. Show capacity`,
    `<span class="vitals-k">Quota</span>
      <span class="vitals-big">${esc(q.value)}</span>
      ${vitalsMeterHtml(q.pct, q.pace_pct)}
      ${q.sub ? `<span class="vitals-sub">${esc(q.sub)}</span>` : ""}`, "sysPoolsCard") : "";
  // The host column is headed by the machine's own name (never a team name). Its head expands the Host tiles;
  // each Mem · Disk · Swap · Load row is its own button that raises the contextual composer for that tile.
  const hostOpen = openSystemTiles.has("band:host");
  const at = hostName ? ` · ${hostName}` : "";
  const host = v.host.length ? `<div class="vitals-col vitals-host">
      <button class="vitals-host-face" type="button" data-tile-key="band:host" aria-expanded="${hostOpen ? "true" : "false"}"${hostOpen ? ` aria-controls="sysVitalsCard"` : ""}
        aria-label="${esc(age.stale ? `${hostName || "Host"}: no fresh reading, ${age.text}. Show host` : `${hostName || "Host"}: ${v.host.map(h => `${h.label} ${h.value}`).join(", ")}. Show host`)}" onclick="toggleSystemTile(this)"><span class="vitals-k vitals-host-name">${esc(hostName || "Host")}</span><span class="vitals-host-end">${age.stale ? `<span class="vitals-host-age">${esc(age.text)}</span>` : ""}<span class="vitals-host-chev" aria-hidden="true">›</span></span></button>
      ${v.host.map(h => `<button class="vital is-${lvl(h.level)}${h.word ? " is-word" : ""}" type="button" data-ctx-kind="tile" data-ctx-id="${esc(h.id)}" data-ctx-level="${lvl(h.level)}"
        data-ctx-label="${esc(`${h.label} ${h.value}${at}`)}" aria-label="${esc(`Ask ${_askWho()} about ${h.label} ${h.value}`)}">
        <span class="vital-k">${esc(h.label)}</span><span class="vital-v">${esc(h.value)}</span>
        ${vitalsMeterHtml(h.pct, h.pace_pct)}
      </button>`).join("")}
    </div>` : "";
  return `<section class="vitals-band${quota && host ? "" : " is-single"}" id="sysVitalsBand" data-host-age="${esc(age.text)}" aria-label="Vitals">${quota}${host}</section>`;
}

// 1-click setup / fix rows live in setup_rows.js (registry prompts only); "" when it is not loaded.
const _fixBtn = (kind, id) => (typeof fixButtonHtml === "function" ? fixButtonHtml(kind, id) : "");
const _setupRow = slug => (typeof setupRowHtml === "function" ? setupRowHtml(slug) : "");
const GROUP_SETUP = { other: ["other_boxes", "No other boxes reporting yet."], watchers: ["watchers", "No watchers reporting yet."] };

function tileGroupHtml(g, domId = "") {
  const empty = Object.prototype.hasOwnProperty.call(GROUP_SETUP, g.id) ? GROUP_SETUP[g.id] : ["", "Nothing reporting yet."];
  const body = g.tiles.length
    ? `<div class="tile-grid">${g.tiles.map(renderTileHtml).join("")}</div>`
    : `<div class="tile-empty">${empty[1]}</div>${_setupRow(empty[0])}`;
  return `<section class="tile-group"${domId ? ` id="${domId}"` : ""} data-tile-group="${esc(g.id)}">
      <div class="sys-sec-h"><span>${esc(g.label)}</span>${g.tiles.length ? `<span class="sys-sec-count">${g.tiles.length}</span>` : ""}</div>
      ${body}
    </section>`;
}

// Machine, part 4: Watchers · Steer service · Other boxes as one quiet line. Calm stays folded; a warn /
// crit tile opens it (its own key, so "fold it anyway" sticks until the next calm). The fold button always
// names the section; a loud tile rides below it as its own button that jumps to (and pulses) that tile.
function infraFooterHtml(data, groups) {
  const sum = window.SteerCore.liveInfraSummary(groups);
  if (!sum || !sum.groups.length) return "";
  const loud = sum.level !== "ok";
  const key = loud ? "band:infra-fold" : "band:infra";
  const open = loud ? !openSystemTiles.has(key) : openSystemTiles.has(key);
  const lvl = loud ? sum.level : "ok";
  const label = sum.label || "Watchers · Service · Boxes";
  const status = loud || !sum.status ? "" : `<span class="infra-status">${esc(sum.status)}</span>`;
  const alert = loud && sum.alert
    ? `<button class="infra-alert" type="button" data-infra-jump="${esc(sum.alertKey || "")}" aria-controls="sysInfraBody"
        aria-label="${esc(`${sum.alert}. Show tile`)}" onclick="jumpToInfraTile(this)"><span class="infra-alert-text">${esc(sum.alert)}</span><span class="infra-alert-go" aria-hidden="true">›</span></button>`
    : "";
  return `<section class="infra-foot is-${lvl}${open ? " is-open" : ""}" id="sysInfra" data-tile-group="infra">
    <button class="infra-line" type="button" data-tile-key="${key}" aria-expanded="${open ? "true" : "false"}"${open ? ` aria-controls="sysInfraBody"` : ""} onclick="toggleSystemTile(this)">
      <span class="tile-dot" aria-hidden="true"></span>
      <span class="infra-text">${esc(label)}</span>${status}
      <svg class="infra-chev" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
    </button>
    ${alert}
    ${open ? `<div class="infra-body" id="sysInfraBody">${machineHostStripHtml(data)}${sum.groups.map(g => tileGroupHtml(g)).join("")}${sum.groups.some(g => g.id === "watchers") ? "" : tileGroupHtml({ id: "watchers", label: "Watchers", tiles: [] })}</div>` : ""}
  </section>`;
}

// The loud alert never folds the section: it opens it if folded, then scrolls to and pulses the tile it names.
function jumpToInfraTile(btn) {
  const key = btn && btn.dataset ? String(btn.dataset.infraJump || "") : "";
  if (openSystemTiles.has("band:infra-fold")) {
    openSystemTiles.delete("band:infra-fold");
    if (lastSystemData) renderSystemPage(lastSystemData);
  }
  triggerHaptic();
  const tile = key ? document.querySelector(`#sysInfraBody .tile[data-tile-key="${CSS.escape(key)}"]`) : null;
  if (!tile) return;
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  try { tile.scrollIntoView({ block: "center", behavior: still ? "auto" : "smooth" }); } catch (_) {}
  try { tile.focus({ preventScroll: true }); } catch (_) {}
  tile.classList.remove("is-pulse");
  void tile.offsetWidth;
  tile.classList.add("is-pulse");
  setTimeout(() => tile.classList.remove("is-pulse"), 1600);
}

// Machine: the band (Quota · Host), its expanded tiles, Needs you (every alert), the infra footer, then Playbooks.
function renderMachineSegment(data) {
  const groups = window.SteerCore.machineTileGroups(data, [_offlineCacheTile()]);
  const byId = id => groups.find(g => g.id === id);
  const band = vitalsBandHtml(groups, data);
  const expanded = [["capacity", "sysPoolsCard"], ["host", "sysVitalsCard"]]
    .filter(([id]) => openSystemTiles.has(`band:${id}`) && byId(id))
    .map(([id, dom]) => tileGroupHtml(id === "host" ? _liveHostGroup(byId(id), data) : byId(id), dom)).join("");
  const playbooks = typeof renderPlaybooksSection === "function" ? renderPlaybooksSection(data) : "";
  return `${band}${expanded}${needsYouHtml(data)}${infraFooterHtml(data, groups)}${playbooks}`;
}

/* A team's blocking card is that team's card: a code can exist in two workspaces, so the tap carries the workspace
 * and lands in Detail on exactly that card (openArchivedCard refuses any other workspace's). Never by code alone. */
async function openTeamTileCard(ev, code, owner) {
  if (ev) { ev.stopPropagation(); ev.preventDefault(); }
  const c = window.SteerCore.storedCardCode(code);
  if (!c || typeof owner !== "string" || !isKnownTeam(owner)) return false;
  return await openArchivedCard(c, null, owner);
}

// ---- Tiles (one anatomy: expanded vitals, infra footer, legacy routine tiles) -------------------

function _offlineCacheTile() {
  const sum = typeof getOfflineCacheSummary === "function" ? getOfflineCacheSummary() : null;
  const cached = Boolean(sum && sum.syncedAt);
  return {
    id: "offline-cache", group: "service", source: "pwa", label: "Offline cache",
    value: cached ? "Cached" : "Not yet", level: cached ? "ok" : "unknown",
    detail: sum ? sum.label : "Not cached yet", more: ["Cards stay readable on this device offline"],
  };
}

const TILE_ELEMENT_IDS = { "incident-watch": "sysIncidentWatch", "offline-cache": "sysOfflineCache" };

function renderTileHtml(tile) {
  const key = `${tile.source}:${tile.id}`;
  const open = openSystemTiles.has(key);
  const hasMore = Boolean(tile.more.length);
  const svg = PROVIDER_SVGS[PROVIDER_ICON_KEYS[tile.icon] || ""] || "";
  const domId = tile.source === "local" || tile.source === "pwa" ? TILE_ELEMENT_IDS[tile.id] : "";
  const paceMark = (typeof tile.pace_pct === "number" && Number.isFinite(tile.pace_pct))
    ? `<span class="tile-pace" style="left:${Math.min(100, Math.max(0, tile.pace_pct)).toFixed(1)}%"></span>`
    : "";
  const segs = Array.isArray(tile.segments) && tile.segments.length > 1 ? tile.segments : null;
  // HS262: multi-tank Codex bar (active cycle + one reserve tank per reset credit).
  const cols = segs ? `grid-template-columns:repeat(${segs.length},minmax(0,1fr))` : "";
  const segPace = (seg) => (typeof seg.pace_pct === "number" && Number.isFinite(seg.pace_pct))
    ? `<span class="tile-pace" style="left:${Math.min(100, Math.max(0, seg.pace_pct)).toFixed(1)}%"></span>`
    : "";
  const bar = segs
    ? `<span class="tile-seg-bar" style="${cols}" aria-hidden="true">${segs.map(seg => seg.kind === "active"
      ? `<span class="tile-seg"><span class="tile-fill" style="width:${seg.pct}%"></span>${segPace(seg)}</span>`
      : `<span class="tile-seg is-reserve"></span>`).join("")}</span>`
      + (open ? `<span class="tile-seg-labels" style="${cols}">${segs.map(seg =>
        `<span class="tile-seg-label"><strong>${esc(seg.label)}</strong><span>${esc(seg.sub)}</span></span>`).join("")}</span>` : "")
    : (tile.pct === null ? "" : `<span class="tile-bar" aria-hidden="true"><span class="tile-fill" style="width:${tile.pct}%"></span>${paceMark}</span>`);
  const act = tile.action && tile.action.kind === "steer" ? tile.action : null;
  // HS231: the tile is a div[role=button] so the expanded "Steer routine" <button> is valid HTML.
  const actHtml = open && act
    ? `<span class="tile-act-row"><button class="tile-steer-btn" type="button" data-owner="${esc(act.owner)}" data-prefill="${esc(act.prefill)}"
        onclick="steerFromTile(event, this.dataset.owner, this.dataset.prefill)" onkeydown="event.stopPropagation()">${esc(act.label || "Steer routine")}</button></span>`
    : "";
  return `<div class="tile is-${esc(tile.level)}${open ? " is-open" : ""}${hasMore || act ? " has-more" : ""}" role="button" tabindex="0"${domId ? ` id="${domId}"` : ""}
      data-tile-key="${esc(key)}" aria-expanded="${open ? "true" : "false"}" onclick="toggleSystemTile(this)" onkeydown="systemTileKey(event, this)">
    <span class="tile-top">
      <span class="tile-dot" aria-hidden="true"></span>
      <span class="tile-label">${esc(tile.label)}</span>
      ${svg ? `<span class="tile-mark">${svg}</span>` : ""}
    </span>
    ${tile.subvalue
      ? `<span class="tile-value-row"><span class="tile-value">${esc(tile.value)}${tile.unit ? `<span class="tile-unit"> ${esc(tile.unit)}</span>` : ""}</span><span class="tile-subvalue">${esc(tile.subvalue)}</span></span>`
      : `<span class="tile-value">${esc(tile.value)}${tile.unit ? `<span class="tile-unit"> ${esc(tile.unit)}</span>` : ""}</span>`}
    ${bar}
    ${tile.detail ? `<span class="tile-detail">${esc(tile.detail)}</span>` : ""}
    ${open && hasMore ? `<span class="tile-more">${tile.more.map(m => `<span>${esc(m)}</span>`).join("")}</span>` : ""}
    ${actHtml}
    ${(tile.level === "warn" || tile.level === "crit") && tile.group !== "routines" && !tile.id.startsWith("box-") ? `<span class="tile-act-row">${_fixBtn("tile", tile.id)}</span>` : ""}
  </div>`;
}

function systemTileKey(ev, el) {
  if (!ev || ev.target !== el || (ev.key !== "Enter" && ev.key !== " ")) return;
  ev.preventDefault();
  const key = String(el.dataset.tileKey || "");
  toggleSystemTile(el);
  // The sheet re-renders; keep keyboard focus on the same tile.
  const again = key ? document.querySelector(`.tile[data-tile-key="${CSS.escape(key)}"]`) : null;
  if (again) try { again.focus({ preventScroll: true }); } catch (_) {}
}

// HS231: "Steer routine" closes Fleet and pre-fills the Brain Dump for the routine's workspace.
// Security: same-owner merge only; refuses to retarget/merge foreign or unset-owner drafts/attachments,
// and refuses unknown target workspaces. Read-only: nothing is sent until the operator taps send.
function steerFromTile(ev, owner, prefill) {
  if (ev) {
    ev.stopPropagation();
    ev.preventDefault();
  }
  const inp = document.getElementById("dumpInput");
  if (!inp) return;
  const validOwners = Array.isArray(WORKSPACE_LIST) ? WORKSPACE_LIST.map(w => w && w.id).filter(Boolean) : [];
  const hasAttachments = Boolean(
    (typeof dumpAttachments !== "undefined" && Array.isArray(dumpAttachments) && dumpAttachments.length > 0)
    || (typeof dumpLinks !== "undefined" && Array.isArray(dumpLinks) && dumpLinks.length > 0)
  );
  const curOwner = typeof selectedDumpOwner === "string" ? selectedDumpOwner : "";
  const plan = window.SteerCore.planComposerPrefill({
    currentText: inp.value,
    currentOwner: curOwner,
    hasAttachments,
    targetOwner: owner,
    prefill,
    validOwners,
  });
  if (!plan.ok) {
    if (plan.reason === "draft-conflict") {
      toast("Finish or clear your current draft before steering another workspace's routine", null, 4000);
    } else if (plan.reason === "unknown-owner") {
      toast("Unknown workspace for this routine", null, 3500);
    }
    return;
  }
  closeSystemPage();
  selectedDumpOwner = plan.owner;
  dumpOwnerUserSet = true;
  const tag = document.querySelector(`#dumpQuickTags .qtag[data-owner="${CSS.escape(plan.owner)}"]`);
  if (tag && typeof tag.scrollIntoView === "function") tag.scrollIntoView({ block: "nearest", inline: "nearest" });
  inp.value = plan.text;
  syncComposer();
  triggerHaptic();
  try { inp.focus({ preventScroll: true }); } catch (_) { inp.focus(); }
  const end = inp.value.length;
  try { inp.setSelectionRange(end, end); } catch (_) {}
}

const SYSTEM_TILE_KEY_RE = /^[a-z0-9-]{1,48}:[a-z0-9._-]{1,64}$/;
function toggleSystemTile(el) {
  const key = el && el.dataset ? String(el.dataset.tileKey || "") : "";
  if (!key || !SYSTEM_TILE_KEY_RE.test(key)) return;
  if (openSystemTiles.has(key)) openSystemTiles.delete(key);
  else openSystemTiles.add(key);
  triggerHaptic();
  if (!lastSystemData) return;
  const wasButton = el.tagName === "BUTTON";
  renderSystemPage(lastSystemData);
  // Team rows, vitals columns and the infra line are real buttons; keep focus across the re-render.
  if (wasButton) {
    const again = document.querySelector(`button[data-tile-key="${CSS.escape(key)}"]`);
    if (again) try { again.focus({ preventScroll: true }); } catch (_) {}
  }
}

// ---- The page ----------------------------------------------------------------------------------

function systemSegmentBarHtml(data) {
  const level = window.SteerCore.fleetLevel(data);
  const dot = level === "ok" ? "" : `<span class="sys-seg-dot is-${esc(level)}" aria-hidden="true"></span>`;
  const working = typeof activityCounts === "function" ? activityCounts().working : 0;
  const btn = (seg, label, post) => `<button class="sys-seg-btn${systemSegment === seg ? " is-active" : ""}" type="button" role="tab"
      id="sysSeg-${seg}" aria-selected="${systemSegment === seg ? "true" : "false"}" data-seg="${seg}" onclick="setSystemSegment(this.dataset.seg)"><span>${label}</span>${post}</button>`;
  return `<div class="sys-seg" role="tablist">${btn("agents", "Agents", `<span class="act-seg-count" id="sysSegCount-agents">${working || ""}</span>`)}${btn("machine", "Machine", dot)}</div>`;
}

// The page is a static shell (nav with ↻, #sysScroll, #sysSegBar); the bar and the open tab's body re-render.
// Agents paints its Working rows without /api/system, so it never waits on telemetry; Machine does.
function renderSystemPage(data) {
  const catalog = document.getElementById("demoCatalog");
  const sample = catalog?.querySelector?.("#sysNeedsYou");
  if (sample) { lastSystemData = data; sample.outerHTML = needsYouHtml(data); return; }
  const page = document.getElementById("sysPage");
  if (!page) return;
  if (data) {
    lastSystemData = data;
    setQuietAlerts(_collectSystemActiveAlerts(data.incident_watch));
  }
  if (page.dataset) page.dataset.segment = systemSegment;
  const scroll = document.getElementById("sysScroll");
  const bar = document.getElementById("sysSegBar");
  if (bar) bar.innerHTML = systemSegmentBarHtml(data);
  if (!scroll) return;
  const unavailable = !data && systemFetchFailed;
  if (!data && !unavailable && systemSegment === "machine") {
    scroll.dataset.segment = systemSegment;
    scroll.innerHTML = '<div class="detail-inner"><p class="meter-sub">Loading live telemetry…</p></div>';
    return;
  }
  const keepTop = scroll.dataset.segment === systemSegment ? scroll.scrollTop : 0;
  scroll.dataset.segment = systemSegment;
  const focus = document.activeElement?.closest?.(".needs-row");
  const focusId = focus?.querySelector(".needs-face")?.dataset.needsId;
  const focusIndex = focus ? [...document.querySelectorAll(".needs-row")].indexOf(focus) : -1;
  const typing = teamsBeforeRender();
  let body;
  if (unavailable) {
    body = '<div class="hist-load-status" role="status"><button type="button" class="hist-retry-btn" onclick="refreshSystemManual()">Live telemetry unavailable · Retry</button></div>';
    // Working still comes from state, independently of telemetry.
    if (systemSegment === "agents" && waitingItems.length) body += agentsSegmentHtml(null);
  } else {
    body = systemSegment === "machine" ? renderMachineSegment(data) : agentsSegmentHtml(data);
  }
  scroll.innerHTML = `<div class="detail-inner sys-${systemSegment}" id="sysSegment-${systemSegment}">${body}</div>`;
  scroll.scrollTop = keepTop;
  teamsAfterRender(typing);
  if (focusId) {
    const next = document.getElementById(`needs-face-${focusId}`) || document.querySelectorAll(".needs-face")[Math.max(0, focusIndex)] || document.querySelector(".needs-face") || document.getElementById("needsHeading") || document.getElementById("sysRefreshBtn");
    next?.focus({ preventScroll: true });
  }
  if (typeof syncContextTriggers === "function") syncContextTriggers();
}

function isFleetPageOpen(tab = "") {
  const page = typeof document !== "undefined" && document.getElementById ? document.getElementById("sysPage") : null;
  return Boolean(page && page.classList.contains("open") && (!tab || systemSegment === tab));
}

function setSystemSegment(seg) {
  const next = window.SteerCore.fleetTabFromView(seg) || "agents";
  if (next === systemSegment) return;
  systemSegment = next;
  triggerHaptic();
  setPersistedView(_systemView());
  renderSystemPage(lastSystemData);
}

// The alert line on Agents: Machine, scrolled to Needs you (where every alert keeps its actions).
function openMachineAlerts() {
  setSystemSegment("machine");
  if (window.SteerCore.needsYouModel(lastSystemData).count) focusSystemActiveAlerts();
}

// openSystemPage(force, team, segment) opens Fleet. Every fresh open lands on Agents unless the caller names a
// tab: `segment` takes "agents" | "machine" or any older name (live / playbooks → Machine, activity → Agents);
// `"__alerts__"` lands on Machine at Needs you; a team id lands on Agents with that team's card open.
async function openSystemPage(force = false, team = "", segment = "") {
  const reqEpoch = ++viewEpoch;
  userChangedView = true;
  _hideDetailPage();
  if (typeof _hideYouPage === "function") _hideYouPage(false);
  const page = document.getElementById("sysPage");
  const wasOpen = page.classList.contains("open");
  const prevSegment = systemSegment;
  const named = window.SteerCore.fleetTabFromView(segment);
  if (named) {
    systemSegment = named;
  } else if (team === "__alerts__") {
    systemSegment = "machine";
  } else if (team) {
    systemSegment = "agents";
    if (TEAM_OWNER_RE.test(team)) openSystemTiles.add(`team:${team}`);  // a team deep link opens that card
  } else if (!wasOpen) {
    systemSegment = "agents";
  }
  setPersistedView(_systemView());
  page.style.transform = "";
  page.classList.remove("dragging");
  page.classList.add("open");
  page.setAttribute("aria-hidden", "false");
  if (!wasOpen || prevSegment !== systemSegment || systemSegment === "agents") renderSystemPage(lastSystemData);
  _startHostAgeTicker();
  _syncBodyOverflow();
  const data = await requestSystem(force, reqEpoch);
  if (!data || reqEpoch !== viewEpoch || !page.classList.contains("open")) return false;
  if (team === "__alerts__") {
    focusSystemActiveAlerts();
  } else if (team) {
    document.getElementById("sys-team-" + team)?.scrollIntoView({ block: "start" });
  }
  return true;
}

function closeSystemPage() {
  viewEpoch++;
  userChangedView = true;
  _stopHostAgeTicker();
  _hideSystemPage(true);
  _syncBodyOverflow();
  if (typeof _pendingFocusBalanceQuote !== "undefined" && _pendingFocusBalanceQuote) {
    _pendingFocusBalanceQuote = false;
    if (allItems.length === 0 && typeof collapseHomeDrawersAndFocusQuote === "function") collapseHomeDrawersAndFocusQuote();
  }
}
