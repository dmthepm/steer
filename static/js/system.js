// System is one sheet with three tabs, picked by a pinned bottom segmented control.
//   Activity  — "what is in motion?" (Working · Later · History chips; activity.js paints its static panes)
//   Live      — "is everything ok right now?" (vitals band, Needs you while alerting, one Teams list,
//               a quiet Watchers · Steer service · Other boxes footer)
//   Playbooks — "what runs, and when?" (Steer presets + workspace playbooks; playbooks.js)
// Settings (notifications, appearance, about) open from the quiet ⚙ beside ↻ as a sheet above (settings.js).
const SYSTEM_SEGMENT_KEY = "steer_system_segment_v1";
let lastSystemData = null;
// HS622: the last /api/system fetch failed. The Live band then blanks its host rows instead of keeping old numbers.
let systemFetchFailed = false;
let systemSegment = "live";
let systemSegmentPinned = false;
let pendingNeedsMatch = "";
const openSystemTiles = new Set();


// "activity" | "live" | "playbooks" | ""; "activity:<filter>" reads as Activity and a saved "fleet" /
// "machine" pick migrates to "live" / "playbooks".
function _systemSeg(v) {
  const s = String(v ?? "").replace(/^system:/, "");
  if (s === "activity" || s.startsWith("activity:")) return "activity";
  return s === "playbooks" || s === "machine" ? "playbooks" : (s === "live" || s === "fleet" ? "live" : "");
}

// The persisted view for the open tab: "system:activity:<filter>" | "system:live" | "system:playbooks".
function _systemView() {
  if (systemSegment !== "activity") return `system:${systemSegment}`;
  return `system:activity:${typeof activitySegment === "string" ? activitySegment : "working"}`;
}

function _lastSystemSegment() {
  try {
    return _systemSeg(localStorage.getItem(SYSTEM_SEGMENT_KEY));
  } catch (_) {
    return "";
  }
}

function _rememberSystemSegment(seg) {
  try { localStorage.setItem(SYSTEM_SEGMENT_KEY, _systemSeg(seg) || "live"); } catch (_) {}
}

// Scoped alerts (alert_scopes, else Machine).
function _systemScopes(data) {
  return window.SteerCore.scopeAlerts(data || {});
}

function _landingSegment(data) {
  const last = _lastSystemSegment();
  const seg = window.SteerCore.systemLandingSegment(data, last);
  // Activity is PWA-only (not a shared-core segment): a calm last pick of it beats the "live" default.
  return last === "activity" && seg === "live" && _systemScopes(data).levelLive === "ok" ? "activity" : seg;
}

// The one Home pill (`steer_core.homePillState`): `● 1 alert` > `■ 3 working` > `■ 2 later` > `■ System`.
let systemPillTarget = { kind: "calm", segment: "", filter: "" };
function updateSystemPill(data = lastSystemData) {
  const btn = document.getElementById("sysBtn");
  const act = typeof activityCounts === "function" ? activityCounts() : { working: 0, later: 0 };
  const state = window.SteerCore.homePillState(data, act, _lastSystemSegment());
  systemPillTarget = state;
  if (!btn) return state;
  btn.classList.toggle("is-warn", state.level === "warn" || state.level === "crit");
  btn.classList.toggle("is-crit", state.level === "crit");
  btn.classList.toggle("is-working", state.kind === "working");
  const label = document.getElementById("sysBtnLabel");
  if (label) label.textContent = state.label;
  btn.setAttribute("aria-label", state.kind === "alert" ? `System: ${state.label} needs attention`
    : (state.kind === "calm" ? "System" : `System: ${state.label}, open Activity`));
  return state;
}

// A tap opens the tab the pill names (Activity on the filter it counts; calm → the last-used tab).
function openSystemFromPill() {
  triggerHaptic();
  const t = systemPillTarget || {};
  if (t.segment === "activity" && typeof openActivityPage === "function") return openActivityPage(t.filter || "");
  return openSystemPage(false, "", t.segment || "");
}

async function refreshSystemDot() {
  try {
    const res = await fetch("/api/system");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lastSystemData = data;
    systemFetchFailed = false;
    repaintLiveHost();
    updateSystemPill(data);
    if (typeof document !== "undefined" && document.querySelector && document.querySelector(".pb-tag:not(.is-live)") && typeof renderDeck === "function") {
      renderDeck();
    }
    if (data.incident_watch) setQuietAlerts(_collectSystemActiveAlerts(data.incident_watch));
    return data;
  } catch (_) {
    systemFetchFailed = true;
    repaintLiveHost();
    return null;
  }
}

// HS622: each background poll (answered or failed) repaints only the open Live band and its expanded Host
// tiles, so a stalled host turns into dashes and an age instead of leaving the last numbers on show.
function repaintLiveHost() {
  if (systemSegment !== "live" || !lastSystemData || typeof document === "undefined" || !document.getElementById) return false;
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

// HS622: expiry runs on its own clock while Live is open, so a poll that is held, skipped or hanging (a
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
const pulseStates = {
  waiting_on_you: "Waiting on you", quota: "Quota", spinning: "Spinning",
  moving: "Moving", stalled: "Stalled", caught_up: "Caught up", quiet: "Quiet", down: "Down",
};
const pulseAlerts = new Set(["spinning", "stalled", "quota", "waiting_on_you", "down"]);
// HS86 (D108): a dead orchestrator is crit, not just amber.
const pulseCrit = new Set(["down"]);
function pulseAlertClass(row) {
  return (pulseAlerts.has(row.state) ? " is-alert" : "") + (pulseCrit.has(row.state) ? " is-crit" : "");
}

function pulseBadge(row) {
  // Waiting on you: the pill says what is waiting (the blocking card's subject), not only that something is.
  const waiting = window.SteerCore.waitingPill(row);
  if (waiting) return `<span class="pulse-badge is-waiting is-alert" title="${esc(waiting.label)}">${esc(waiting.text)}</span>`;
  const label = Object.hasOwn(pulseStates, row.state) ? pulseStates[row.state] : pulseStates.quiet;
  return `<span class="pulse-badge${pulseAlertClass(row)}">${label}</span>`;
}

// System team rows: the same answer as one tappable line under the row, opening the blocking card.
function teamWaitingHtml(pulse) {
  const waiting = window.SteerCore.waitingPill(pulse);
  if (!waiting) return "";
  return `<button class="quiet-row team-waiting" type="button" data-code="${esc(waiting.code)}" data-owner="${esc(waiting.owner)}" aria-label="${esc(`${waiting.label}. Open card`)}" onclick="openTeamTileCard(event, this.dataset.code, this.dataset.owner)">`
    + `<span class="quiet-row-dot is-action" aria-hidden="true"></span><span class="quiet-row-text">${esc(waiting.text)}</span><span class="quiet-row-meta">${esc(waiting.meta)}</span></button>`;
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
// chevron (no "Daily Pulse" label). Expanded: Active Alerts, Parked Actions, Live Teams + Catch me up.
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
  const dots = rows.map(row => `<span class="quiet-dot is-${esc(window.SteerCore.quietTeamTone(row.state))}" title="${esc(pulseTeamLabel(row))}"></span>`).join("");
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
        ${catchupButtonHtml(row.owner)}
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

// HS228: My Actions lives in Activity › Later.
function openMyActionsShelf() {
  if (typeof revealInActivityLater === "function") revealInActivityLater("", "actionsSection");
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

function focusSystemActiveAlerts(match = pendingNeedsMatch) {
  pendingNeedsMatch = "";
  const card = document.getElementById("sysNeedsYou");
  if (!card || systemSegment !== "live") {
    if (systemSegment === "live" && document.getElementById("sysPage")?.classList.contains("open") && !window.SteerCore.needsYouModel(lastSystemData).count) return;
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
// D496: the ask reaches an agent at once, so it waits in the shared 6s Undo window first (undo.js).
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

// host strip (Live › infra footer) = server icon · clean host name badge · muted "up Nd" (no load text:
// the Load tile already says how backed up the host is).
function machineHostStripHtml(data) {
  const parts = window.SteerCore.machineStripParts(data);
  const age = data.collected_at ? relAge(data.collected_at) : "";
  return `<div class="sys-strip sys-host-strip">
      <span class="sys-strip-main sys-host-main">${HOST_STRIP_ICON}<span class="sys-host-name" title="${esc(parts.host)}">${esc(parts.host)}</span>${parts.uptime ? `<span class="sys-host-up">${esc(parts.uptime)}</span>` : ""}</span>
      ${age ? `<span class="sys-strip-age">Updated ${esc(age)}</span>` : ""}
    </div>`;
}

// ---- Live: teams --------------------------------------------------------------------------------
// One Teams list (active first, standby muted beneath); a row expands its live roles in place.

const ROLE_MARK_SVGS = {
  shell: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2.5" y="4" width="19" height="16" rx="3"/><polyline points="7 10 10 12.5 7 15"/><line x1="12.5" y1="15" x2="16.5" y2="15"/></svg>`,
};

function shellMarkHtml(row) {
  return window.SteerCore.fleetProviderKey(row) === "shell"
    ? `<span class="role-mark is-shell" role="img" aria-label="Bare shell" title="Bare shell">${ROLE_MARK_SVGS.shell}</span>`
    : "";
}

function ticketChipsHtml(a) {
  const tm = a && a.ticket_meta && a.ticket_meta.ticket ? a.ticket_meta : null;
  if (!tm) return "";
  const parts = [];
  if (tm.ticket_url && safeHttpUrl(tm.ticket_url)) {
    parts.push(`<a class="ticket-link" href="${esc(tm.ticket_url)}" target="_blank" rel="noopener noreferrer">${esc(tm.ticket)} ↗</a>`);
  } else {
    parts.push(`<span class="ticket-state">${esc(tm.ticket)}</span>`);
  }
  if (tm.status) parts.push(`<span class="ticket-state">${esc(tm.status)}</span>`);
  if (tm.stale && tm.verified_label) {
    parts.push(`<span class="ticket-stale">${esc(tm.verified_label)}</span>`);
  } else if (tm.verified_label) {
    parts.push(`<span class="ticket-state">${esc(tm.verified_label)}</span>`);
  }
  if (tm.pr && tm.pr_url && safeHttpUrl(tm.pr_url)) {
    parts.push(`<a class="pr-link" href="${esc(tm.pr_url)}" target="_blank" rel="noopener noreferrer">${esc(tm.pr)} ↗</a>`);
  }
  return `<div class="fleet-meta">${parts.join("")}</div>`;
}

function fleetStateClass(st) {
  return (st === "idle" || st === "done") ? "ok" : (st === "working" ? "working" : (st === "blocked" ? "blocked" : (st === "shell" ? "shell" : "")));
}

// Live / down roles inside an expanded team row (core sortFleet order; tasks under "Active Tasks").
function fleetRowsHtml(list) {
  if (!list.length) return `<div class="meter-sub">None reported.</div>`;
  const hasStanding = list.some(x => (x.role_kind || "standing") !== "task" && !(x.ticket_meta && x.ticket_meta.ticket));
  let sawTaskHeader = false;
  return list.map(a => {
    const st = String(a.state || "unknown").toLowerCase();
    const isTask = a.role_kind === "task" || Boolean(a.ticket_meta && a.ticket_meta.ticket);
    let sep = "";
    if (!sawTaskHeader && isTask && hasStanding) {
      sawTaskHeader = true;
      sep = `<div class="fleet-subhead">Active Tasks</div>`;
    }
    return `${sep}<div class="fleet-row" data-agent-name="${esc(a.name)}" title="${esc(a.name)}">
      <div class="fleet-main">
        <div class="fleet-title-line">${shellMarkHtml(a)}<span class="fleet-name">${esc(a.display_label || a.name)}</span></div>
        ${ticketChipsHtml(a)}
      </div>
      ${providerMarkHtml(a, { live: true })}
      <span class="state-pill ${fleetStateClass(st)}">${esc(st)}</span>
    </div>`;
  }).join("");
}

// HS202 (D184) Option C: idle / ready rows show a quiet recency dot + short age, most recent first.
function idleDrawerHtml(owner, list) {
  if (!list.length) return "";
  const prep = window.SteerCore.prepareIdleAgents(list, Date.now() / 1000);
  let headRight = `<span>tap to expand</span>`;
  const rowsHtml = prep.rows.map(r => {
    const a = r.agent;
    const ageTitle = r.ageSec === null ? "No idle timestamp yet" : `Idle ${r.label}`;
    return `<div class="fleet-row idle-row" data-agent-name="${esc(a.name)}" title="${esc(a.name)}">
      <div class="fleet-main">
        <div class="fleet-title-line">${shellMarkHtml(a)}<span class="fleet-name${r.tier === "cold" ? " cold" : ""}">${esc(a.display_label || a.name)}</span></div>
      </div>
      ${providerMarkHtml(a, { live: true })}
      <span class="idle-recency idle-recency--${esc(r.tier)}" title="${esc(ageTitle)}"><span class="idle-dot" aria-hidden="true"></span><span class="idle-age">${esc(r.label)}</span></span>
    </div>`;
  }).join("");
  if (prep.hasRecencyData) {
    headRight = `<span class="idle-active-today${prep.activeTodayCount > 0 ? " has-active" : ""}">${prep.activeTodayCount} active today</span>`;
  }
  return `<details class="fleet-idle-details" data-idle-owner="${esc(owner)}">
      <summary><span><span class="idle-chev" aria-hidden="true">▸</span>${list.length} idle / ready</span>${headRight}</summary>
      <div class="fleet-idle-body"><div class="fleet-grid">${rowsHtml || `<div class="meter-sub">None reported.</div>`}</div></div>
    </details>`;
}

// Expanded team row: the card / alerts shortcut (Catch me up already sits on the row itself).
function teamExtraActionsHtml(team) {
  const p = team.pulse || null;
  const waiting = window.SteerCore.waitingPill(p);
  const code = waiting ? waiting.code : "";
  const inc = p && p.incident ? p.incident : null;
  const alerts = inc ? (Number(inc.p0) || 0) + (Number(inc.p1) || 0) : 0;
  const extra = code
    ? `<button class="tile-steer-btn" type="button" data-code="${esc(code)}" data-owner="${esc(waiting.owner)}" onclick="openTeamTileCard(event, this.dataset.code, this.dataset.owner)">Open ${esc(code)}</button>`
    : (alerts ? `<button class="tile-steer-btn" type="button" data-needs-match="${esc(team.owner)}" onclick="event.stopPropagation(); focusSystemActiveAlerts(this.dataset.needsMatch)">View alert${alerts === 1 ? "" : "s"}</button>` : "");
  // Ask…: raises the contextual composer aimed at this team (the team is both the target and the context).
  const ask = TEAM_OWNER_RE.test(team.owner) ? `<button class="fix-btn team-ask" type="button" data-ctx-kind="team" data-ctx-id="${esc(team.owner)}" data-ctx-owner="${esc(team.owner)}"
      data-ctx-label="${esc(team.teamName)}" aria-label="${esc(`Ask ${team.teamName} something`)}"><span>Ask ${esc(team.teamName)}…</span></button>` : "";
  return extra || ask ? `<div class="tile-act-row team-act-row">${extra}${ask}</div>` : "";
}

// One team = one hairline row in the Teams list: dot · name / "N agents" (+ state) · Catch me up.
// Active teams lead; standby teams sit muted beneath. The face is a real <button aria-expanded>
// that opens live roles + the idle drawer in place; Catch me up is its sibling, never nested.
function teamRowHtml(team) {
  if (typeof focusTeamRowHtml === "function") {
    const focusHtml = focusTeamRowHtml(team, lastSystemData);
    if (focusHtml) return focusHtml;
  }
  const key = `team:${team.owner}`;
  const open = openSystemTiles.has(key);
  const t = team.tile || { tone: "unknown", value: "", subvalue: "", detail: "" };
  const level = team.active && ["ok", "warn", "crit"].includes(t.tone) ? t.tone : "unknown";
  const bodyId = `sys-team-body-${team.owner}`;
  const sub = [t.value, t.subvalue].filter(Boolean).join(" · ");
  const fallback = team.size && team.quiet.length === team.size ? `All ${team.size} roles ready.` : (team.size ? "No roles active." : "No roles reported.");
  const body = open
    ? `<div class="team-row-body" id="${esc(bodyId)}">
        ${team.live.length ? `<div class="fleet-grid">${fleetRowsHtml(team.live)}</div>` : `<div class="meter-sub">${esc(fallback)}</div>`}
        ${idleDrawerHtml(team.owner, team.quiet)}
        ${t.detail ? `<div class="meter-sub team-row-detail">${esc(t.detail)}</div>` : ""}
        ${teamExtraActionsHtml(team)}
      </div>`
    : "";
  return `<div class="team-row is-${level}${team.active ? "" : " is-standby"}${team.isSystem ? " is-system" : ""}${open ? " is-open" : ""}" id="sys-team-${esc(team.owner)}" data-team="${esc(team.owner)}">
    <div class="team-row-head">
      <button class="team-row-face" type="button" data-tile-key="${esc(key)}" aria-expanded="${open ? "true" : "false"}"${open ? ` aria-controls="${esc(bodyId)}"` : ""}
          aria-label="${esc(`${team.teamName}: ${sub || (team.active ? "active" : "standby")}`)}" onclick="toggleSystemTile(this)">
        <span class="tile-dot" aria-hidden="true"></span>
        <span class="team-row-text">${team.isSystem ? ownerChipHtml(team.owner, "team-row-name", team.teamName) : `<span class="team-row-name">${esc(team.teamName)}</span>`}${sub ? `<span class="team-row-sub">${esc(sub)}</span>` : ""}</span>
        ${team.active ? "" : `<span class="team-row-state">standby</span>`}
      </button>
      ${team.active ? `<span class="sys-team-catchup" data-catchup-owner="${esc(team.owner)}">${catchupButtonHtml(team.owner)}</span>` : ""}
    </div>${teamWaitingHtml(team.pulse)}
    ${body}
  </div>`;
}

// Live, part 1: the 2-column vitals band. Left = combined Fleet Quota rollup (or single pool when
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

// Live, part 4: Watchers · Steer service · Other boxes as one quiet line. Calm stays folded; a warn /
// crit tile opens it (its own key, so "fold it anyway" sticks until the next calm).
function infraFooterHtml(data, groups) {
  const sum = window.SteerCore.liveInfraSummary(groups);
  if (!sum || !sum.groups.length) return "";
  const loud = sum.level !== "ok";
  const key = loud ? "band:infra-fold" : "band:infra";
  const open = loud ? !openSystemTiles.has(key) : openSystemTiles.has(key);
  const lvl = loud ? sum.level : "ok";
  return `<section class="infra-foot is-${lvl}${open ? " is-open" : ""}" id="sysInfra" data-tile-group="infra">
    <button class="infra-line" type="button" data-tile-key="${key}" aria-expanded="${open ? "true" : "false"}"${open ? ` aria-controls="sysInfraBody"` : ""} onclick="toggleSystemTile(this)">
      <span class="tile-dot" aria-hidden="true"></span>
      <span class="infra-text">${esc(sum.text)}</span>
      <svg class="infra-chev" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
    </button>
    ${open ? `<div class="infra-body" id="sysInfraBody">${machineHostStripHtml(data)}${sum.groups.map(g => tileGroupHtml(g)).join("")}${sum.groups.some(g => g.id === "watchers") ? "" : tileGroupHtml({ id: "watchers", label: "Watchers", tiles: [] })}</div>` : ""}
  </section>`;
}

function renderLiveSegment(data, scopes) {
  const groups = window.SteerCore.machineTileGroups(data, [_offlineCacheTile()]);
  const byId = id => groups.find(g => g.id === id);
  const band = vitalsBandHtml(groups, data);
  const expanded = [["capacity", "sysPoolsCard"], ["host", "sysVitalsCard"]]
    .filter(([id]) => openSystemTiles.has(`band:${id}`) && byId(id))
    .map(([id, dom]) => tileGroupHtml(id === "host" ? _liveHostGroup(byId(id), data) : byId(id), dom)).join("");
  const needs = needsYouHtml(data);
  const workspaces = teamWorkspaces();
  const teams = window.SteerCore.fleetByTeam(data.fleet, data.pulse, { teamOrder: workspaces.map(w => w.id), workspaces, focus: data.focus });
  // Pinned System row (any state) · hairline · businesses; the count covers every listed row.
  const all = teams.teams || [...teams.active, ...teams.inactive];
  const activeN = typeof teams.activeCount === "number" ? teams.activeCount : teams.active.length;
  // A pinned System row alone (no roles, Pulse, or Focus yet) is still "no agents reported": the empty state.
  const teamsHtml = all.some(team => team.size || team.pulse || team.focus)
    ? `<section class="tile-group" id="sysTeams" data-tile-group="teams">
        <div class="sys-sec-h"><span>Teams${activeN ? ` · ${activeN} active` : ""}</span></div>
        <div class="team-list">${all.map(teamRowHtml).join("")}</div>
      </section>`
    : `<div class="sys-empty">No agents reported yet.</div>${_setupRow("teams")}`;
  return `${band}${expanded}${needs}${teamsHtml}${infraFooterHtml(data, groups)}`;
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

// HS231: "Steer routine" closes System and pre-fills the Brain Dump for the routine's workspace.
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

// ---- The sheet --------------------------------------------------------------------------------

function systemSegmentBarHtml(scopes) {
  const dot = level => (level === "ok" ? "" : `<span class="sys-seg-dot is-${esc(level)}" aria-hidden="true"></span>`);
  const btn = (seg, label, pre, post = "") => `<button class="sys-seg-btn${systemSegment === seg ? " is-active" : ""}" type="button" role="tab"
      id="sysSeg-${seg}" aria-selected="${systemSegment === seg ? "true" : "false"}" onclick="setSystemSegment('${seg}')">${pre}<span>${label}</span>${post}</button>`;
  const working = typeof activityCounts === "function" ? activityCounts().working : 0;
  return `<div class="sys-seg" role="tablist">${btn("activity", "Activity", "", `<span class="act-seg-count" id="sysSegCount-activity">${working || ""}</span>`)}${btn("live", "Live", dot(scopes.levelLive))}${btn("playbooks", "Playbooks", dot(scopes.levelPlaybooks || "ok"))}</div>`;
}

// The sheet is a static shell (nav with ⚙ + ↻, Activity's panes, #sysScroll, #sysSegBar); only the bar and the
// Live / Playbooks body re-render. Activity paints without /api/system, so it never waits on telemetry.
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
  const onActivity = systemSegment === "activity";
  if (page.dataset) page.dataset.segment = systemSegment;
  const act = document.getElementById("activityScroll");
  const scroll = document.getElementById("sysScroll");
  if (act) act.hidden = !onActivity;
  if (scroll) scroll.hidden = onActivity;
  const bar = document.getElementById("sysSegBar");
  if (bar) bar.innerHTML = systemSegmentBarHtml(_systemScopes(data));
  if (onActivity || !scroll) return;
  if (!data) {
    scroll.innerHTML = '<div class="detail-inner"><p class="meter-sub">Loading live telemetry…</p></div>';
    return;
  }
  const keepTop = scroll.dataset.segment === systemSegment ? scroll.scrollTop : 0;
  scroll.dataset.segment = systemSegment;
  const focus = document.activeElement?.closest?.(".needs-row");
  const focusId = focus?.querySelector(".needs-face")?.dataset.needsId;
  const focusIndex = focus ? [...document.querySelectorAll(".needs-row")].indexOf(focus) : -1;
  const body = systemSegment === "playbooks" && typeof renderPlaybooksSegment === "function"
    ? renderPlaybooksSegment(data, _systemScopes(data)) : renderLiveSegment(data, _systemScopes(data));
  scroll.innerHTML = `<div class="detail-inner sys-${systemSegment}" id="sysSegment-${systemSegment}">${body}</div>`;
  scroll.scrollTop = keepTop;
  if (focusId) {
    const next = document.getElementById(`needs-face-${focusId}`) || document.querySelectorAll(".needs-face")[Math.max(0, focusIndex)] || document.querySelector(".needs-face") || document.getElementById("needsHeading") || document.getElementById("sysRefreshBtn");
    next?.focus({ preventScroll: true });
  }
  if (typeof syncContextTriggers === "function") syncContextTriggers();
}

function setSystemSegment(seg) {
  const next = _systemSeg(seg) || "live";
  systemSegmentPinned = true;
  _rememberSystemSegment(next);
  if (next === systemSegment && (lastSystemData || next === "activity")) return;
  systemSegment = next;
  triggerHaptic();
  setPersistedView(_systemView());
  renderSystemPage(lastSystemData);
  _historyShownOnActivity();
}

/** Activity came back on screen (its tab, or the sheet reopening on it): History gets the same refresh check as its own chip. */
function _historyShownOnActivity() {
  if (systemSegment === "activity" && typeof refreshHistoryShown === "function") refreshHistoryShown();
}

// openSystemPage(force, team, segment): `"__alerts__"` and team anchors always land on Live;
// otherwise a fresh open lands on the alerting job, else the last-used segment, else Live.
// `segment` also takes "activity" (openActivityPage picks its filter) and the old "fleet" / "machine" names.
async function openSystemPage(force = false, team = "", segment = "") {
  const reqEpoch = ++viewEpoch;
  userChangedView = true;
  _hideDetailPage();
  const page = document.getElementById("sysPage");
  const wasOpen = page.classList.contains("open");
  const prevSegment = systemSegment;
  if (_systemSeg(segment)) {
    systemSegment = _systemSeg(segment);
    systemSegmentPinned = true;
    // A restored "activity:later" also picks Activity's filter.
    const filter = String(segment).split(":").pop();
    if (systemSegment === "activity" && filter !== "activity" && typeof setActivitySegment === "function") {
      setActivitySegment(filter, { quiet: true });
    }
  } else if (team) {
    systemSegment = "live";
    systemSegmentPinned = true;
  } else if (!wasOpen) {
    systemSegment = _landingSegment(lastSystemData);
    systemSegmentPinned = false;
  }
  // a team deep link opens that team's row in place.
  if (team && team !== "__alerts__" && TEAM_OWNER_RE.test(String(team))) openSystemTiles.add(`team:${team}`);
  setPersistedView(_systemView());
  page.style.transform = "";
  page.classList.remove("dragging");
  page.classList.add("open");
  page.setAttribute("aria-hidden", "false");
  if (!wasOpen || prevSegment !== systemSegment) {
    renderSystemPage(lastSystemData);
    _historyShownOnActivity();
  }
  _startHostAgeTicker();
  _syncBodyOverflow();
  try {
    const res = await fetch(force ? "/api/system?refresh=1" : "/api/system");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lastSystemData = data;
    systemFetchFailed = false;
    updateSystemPill(data);
    if (typeof document !== "undefined" && document.querySelector && document.querySelector(".pb-tag:not(.is-live)") && typeof renderDeck === "function") {
      renderDeck();
    }
    if (reqEpoch !== viewEpoch || !page.classList.contains("open")) return;
    if (!systemSegmentPinned && !wasOpen) {
      const shown = systemSegment;
      systemSegment = _landingSegment(data);
      setPersistedView(_systemView());
      if (systemSegment !== shown) _historyShownOnActivity();
    }
    renderSystemPage(data);
    if (team === "__alerts__") {
      focusSystemActiveAlerts();
    } else if (team) {
      document.getElementById("sys-team-" + team)?.scrollIntoView({ block: "start" });
    }
    return true;
  } catch (e) {
    systemFetchFailed = true;
    if (reqEpoch === viewEpoch) {
      repaintLiveHost();
      toast("System telemetry error: " + e.message);
    }
    return false;
  }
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

function rerenderSystemTeamCatchup(owner) {
  const slot = document.querySelector(`.sys-team-catchup[data-catchup-owner="${CSS.escape(String(owner || ""))}"]`);
  if (slot) slot.innerHTML = catchupButtonHtml(owner);
}
