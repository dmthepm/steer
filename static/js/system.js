// System is one sheet with three tabs, picked by a pinned bottom segmented control.
//   Activity  — "what is in motion?" (Working · Later · History chips; activity.js paints its static panes)
//   Live      — "is everything ok right now?" (vitals band, Needs you while alerting, one Teams list,
//               a quiet Watchers · Steer service · Other boxes footer)
//   Playbooks — "what runs, and when?" (Steer presets + workspace playbooks; playbooks.js)
// Settings (notifications, appearance, about) open from the quiet ⚙ beside ↻ as a sheet above (settings.js).
const SYSTEM_SEGMENT_KEY = "steer_system_segment_v1";
let lastSystemData = null;
let systemSegment = "live";
let systemSegmentPinned = false;
const openSystemTiles = new Set();

function _core(name) {
  return window.SteerCore && typeof window.SteerCore[name] === "function" ? window.SteerCore[name] : null;
}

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

// Scoped alerts with a local fallback until the shared module loads (alert_scopes, else Machine).
function _systemScopes(data) {
  const scope = _core("scopeAlerts");
  if (scope) return scope(data || {});
  const out = { fleet: [], machine: [], levelFleet: "ok", levelMachine: "ok", level: "ok" };
  const alerts = Array.isArray(data?.alerts) ? data.alerts : [];
  const levels = Array.isArray(data?.alert_levels) ? data.alert_levels : [];
  const scopes = Array.isArray(data?.alert_scopes) ? data.alert_scopes : [];
  alerts.forEach((text, i) => {
    const level = levels[i] === "crit" ? "crit" : "warn";
    const seg = scopes[i] === "fleet" ? "fleet" : "machine";
    out[seg].push({ text: String(text || ""), level });
    const key = seg === "fleet" ? "levelFleet" : "levelMachine";
    if (level === "crit" || out[key] === "ok") out[key] = level;
  });
  out.level = out.levelFleet === "crit" || out.levelMachine === "crit" ? "crit"
    : (out.levelFleet === "warn" || out.levelMachine === "warn" ? "warn" : "ok");
  out.levelLive = out.level;
  out.levelPlaybooks = "ok";
  return out;
}

function _landingSegment(data) {
  const landing = _core("systemLandingSegment");
  const last = _lastSystemSegment();
  const seg = landing ? landing(data, last) : (_systemScopes(data).levelLive !== "ok" ? "live" : (last || "live"));
  // Activity is PWA-only (not a shared-core segment): a calm last pick of it beats the "live" default.
  return last === "activity" && seg === "live" && _systemScopes(data).levelLive === "ok" ? "activity" : seg;
}

// The one Home pill (`steer_core.homePillState`): `● 1 alert` > `■ 3 working` > `■ 2 later` > `■ System`.
let systemPillTarget = { kind: "calm", segment: "", filter: "" };
function updateSystemPill(data = lastSystemData) {
  const btn = document.getElementById("sysBtn");
  const act = typeof activityCounts === "function" ? activityCounts() : { working: 0, later: 0 };
  const pill = _core("homePillState");
  let state;
  if (pill) {
    state = pill(data, act, _lastSystemSegment());
  } else {
    const s = _systemScopes(data);
    state = s.levelLive !== "ok" ? { label: "Live", level: s.levelLive, kind: "alert", segment: "live" }
      : act.working ? { label: `${act.working} working`, level: "ok", kind: "working", segment: "activity", filter: "working" }
      : act.later ? { label: `${act.later} later`, level: "ok", kind: "later", segment: "activity", filter: "later" }
      : { label: "System", level: "ok", kind: "calm", segment: "" };
  }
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
    if (!res.ok) return null;
    const data = await res.json();
    lastSystemData = data;
    updateSystemPill(data);
    if (typeof document !== "undefined" && document.querySelector && document.querySelector(".pb-tag:not(.is-live)") && typeof renderDeck === "function") {
      renderDeck();
    }
    if (data.incident_watch) setQuietAlerts(_collectSystemActiveAlerts(data.incident_watch));
    return data;
  } catch (_) {
    return null;
  }
}

let businessPulse = [];
const pulseStates = {
  waiting_on_you: "Waiting on you", quota: "Quota", spinning: "Spinning",
  moving: "Moving", stalled: "Stalled", caught_up: "Caught up", quiet: "Quiet", down: "Down",
};
// HS74 (D94): the collapsed bar uses short labels so every chip fits one 390px line; rows keep the full ones.
const pulseChipStates = { ...pulseStates, waiting_on_you: "Waiting", caught_up: "Clear" };
const pulseAlerts = new Set(["spinning", "stalled", "quota", "waiting_on_you", "down"]);
// HS86 (D108): a dead orchestrator is crit, not just amber.
const pulseCrit = new Set(["down"]);
function pulseAlertClass(row) {
  return (pulseAlerts.has(row.state) ? " is-alert" : "") + (pulseCrit.has(row.state) ? " is-crit" : "");
}

function pulseBadge(row) {
  const label = Object.hasOwn(pulseStates, row.state) ? pulseStates[row.state] : pulseStates.quiet;
  return `<span class="pulse-badge${pulseAlertClass(row)}">${label}</span>`;
}

// HS86 (D108): honest words for a team whose orchestrator or roles dropped to a bare shell.
function teamDownNotes(row) {
  const notes = [];
  if (!row) return notes;
  if (row.state === "down" || row.orchestrator_down === true) {
    notes.push(row.orchestrator_state === "offline" ? "Orchestrator offline" : "Orchestrator down (bare shell)");
  }
  const shell = Number(row.shell_count) || 0;
  if (shell > 0) notes.push(`${shell} role${shell === 1 ? "" : "s"} at bare shell`);
  const offline = Number(row.offline_count) || 0;
  if (offline > 0 && row.orchestrator_state !== "offline") notes.push(`${offline} offline`);
  if (row.orchestrator_unverified === true) notes.push("Orchestrator unverified");
  const unverified = Number(row.unverified_count) || 0;
  if (unverified > 0) notes.push(`${unverified} unverified`);
  return notes;
}

// Status primitives (docs/DESIGN.md): live panes read "N agents"; "working" is reserved for requests.
function pulseSummary(row) {
  const fn = _core("pulseSummaryLine");
  if (fn) {
    const raw = fn(row);
    if (!raw || raw === "No updates reported") return "";
    const line = esc(raw);
    return `<span class="pulse-summary" title="${line}">${line}</span>`;
  }
  const stats = teamDownNotes(row);
  if (row.state === "waiting_on_you" && CARD_CODE_RE.test(row.blocking_code || "")) stats.push(row.blocking_code);
  if (row.active_count > 0) stats.push(`${row.active_count} agent${row.active_count === 1 ? "" : "s"}`);
  // HS77 (D100): a moving team can still hold an unsnoozed card; note it quietly, never as a stall.
  const cards = Number(row.open_cards) || 0;
  if (row.state === "moving" && cards > 0) stats.push(`${cards} card${cards === 1 ? "" : "s"}`);
  if (row.blocked_count > 0) stats.push(`${row.blocked_count} blocked`);
  if (row.queue_ready > 0 || row.queue_ready === 0) stats.push(`${row.queue_ready} ready`);
  if (row.wins_today > 0) stats.push(`${row.wins_today} landed`);
  const outcome = row.outcome_line || row.headline || row.shipped_today || row.outcome_counts;
  if (outcome) stats.push(outcome);
  const raw = stats.join(" · ");
  if (!raw) return "";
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
  const fn = _core("teamLabel");
  if (fn) return fn(owner, { row, workspaces: teamWorkspaces() });
  const ws = teamWorkspaces().find(w => w.id === owner);
  return String((row && row.team_label) || (ws && ws.label) || (owner.charAt(0).toUpperCase() + owner.slice(1)));
}

function isKnownTeam(owner) {
  const own = String(owner || "");
  if (!TEAM_OWNER_RE.test(own)) return false;
  return teamWorkspaces().some(w => w.id === own)
    || businessPulse.some(r => r && r.owner === own)
    || (Array.isArray(lastSystemData?.fleet) && lastSystemData.fleet.some(a => a && a.owner === own));
}

function pulseChip(row) {
  const label = Object.hasOwn(pulseChipStates, row.state) ? pulseChipStates[row.state] : pulseChipStates.quiet;
  return `<span class="pulse-chip${pulseAlertClass(row)}">${esc(pulseTeamLabel(row))} ${label}</span>`;
}

// Calm Balance Deck rows: active / alerting teams + configured priority teams (never all quiet teams).
function quietPulseRows() {
  const fn = _core("quietStripRows");
  if (fn) return fn(businessPulse, teamWorkspaces());
  return businessPulse.filter(row => row && (Object.hasOwn(pulseTeams, row.owner) || pulseAlerts.has(row.state) || row.state === "moving"));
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
  if (window.SteerCore && typeof window.SteerCore.summarizeQuietPulseStrip === "function") {
    return window.SteerCore.summarizeQuietPulseStrip(input);
  }
  // Fallback until the shared module loads: same calm shape, fewer words.
  const n = quietAlerts.length;
  const parts = [];
  if (n) parts.push(`${n} alert${n === 1 ? "" : "s"}`);
  if (input.parkedCount) parts.push(`${input.parkedCount} parked`);
  return { tone: n ? "watch" : "calm", text: n ? parts.join(" · ") : ["All calm", ...parts].join(" · "), segments: [], teams: [] };
}

function _quietAlertRows() {
  if (window.SteerCore && typeof window.SteerCore.quietAlertRows === "function") {
    return window.SteerCore.quietAlertRows([], quietAlerts);
  }
  return quietAlerts.map(a => {
    const code = String(a.steer_card_code || "").trim().toUpperCase();
    return { code: CARD_CODE_RE.test(code) ? code : "", label: String(a.business_label || a.short_id || "Alert"), urgent: a.severity_label === "urgent" };
  });
}

function renderQuietPulseStrip() {
  const rows = quietPulseRows();
  const sum = _quietSummary(rows);
  const parked = Array.isArray(parkedActionItems) ? parkedActionItems.length : 0;
  if (!rows.length && !quietAlerts.length && !parked && sum.tone === "calm" && sum.text === "All calm") return "";
  const dots = rows.map(row => `<span class="quiet-dot is-${esc(window.SteerCore?.quietTeamTone ? window.SteerCore.quietTeamTone(row.state) : "calm")}" title="${esc(pulseTeamLabel(row))}"></span>`).join("");
  const alertsHtml = quietAlerts.length ? `<div class="quiet-sec">
      <div class="quiet-sec-h">Active Alerts</div>
      ${_quietAlertRows().map(a => {
        const tone = a.urgent ? "is-urgent" : "is-watch";
        return a.code
          ? `<button class="quiet-row" type="button" data-code="${esc(a.code)}" onclick="openArchivedCard(this.dataset.code)"><span class="quiet-row-dot ${tone}"></span><span class="quiet-row-text">${esc(a.label)}</span><span class="quiet-row-meta">${esc(a.code)}</span></button>`
          : `<button class="quiet-row" type="button" onclick="focusSystemActiveAlerts()"><span class="quiet-row-dot ${tone}"></span><span class="quiet-row-text">${esc(a.label)}</span></button>`;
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
  if (row?.state === "waiting_on_you" && CARD_CODE_RE.test(row.blocking_code || "")) {
    await focusCard(row.blocking_code);
  } else if (row?.incident && ((Number(row.incident.p0) || 0) > 0 || (Number(row.incident.p1) || 0) > 0)) {
    const totalAlerts = (Number(row.incident.p0) || 0) + (Number(row.incident.p1) || 0);
    const firstCode = String(row.incident.first_steer_code || "").toUpperCase();
    if (totalAlerts === 1 && CARD_CODE_RE.test(firstCode)) {
      await openArchivedCard(firstCode);
    } else {
      await openSystemPage(false, "__alerts__");
    }
  } else {
    await openSystemPage(false, owner);
  }
}

function _collectSystemActiveAlerts(iw) {
  if (!iw || typeof iw !== "object" || !iw.present || iw.error) return [];
  if (Array.isArray(iw.active_alerts) && iw.active_alerts.length) return iw.active_alerts;
  const out = [];
  for (const b of (Array.isArray(iw.businesses) ? iw.businesses : [])) {
    for (const iss of (Array.isArray(b.active_issues) ? b.active_issues : [])) out.push(iss);
  }
  return out;
}

function focusSystemActiveAlerts() {
  const card = document.getElementById("sysActiveAlertsCard");
  if (card) {
    card.scrollIntoView({ block: "start", behavior: "smooth" });
  } else {
    // Not on screen (sheet closed or on Playbooks): Active Alerts always live in Live.
    openSystemPage(false, "__alerts__");
  }
}

async function requestSentryCloseout(code, btnEl = null) {
  const clean = String(code || "").trim().toUpperCase();
  if (!CARD_CODE_RE.test(clean)) {
    toast("No linked alert card for closeout");
    return;
  }
  const prevLabel = btnEl ? btnEl.textContent : "";
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "Requesting…";
  }
  try {
    const res = await fetch("/api/alert-close-request", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ code: clean }),
    });
    const rawText = await res.text();
    let data = {};
    try { data = JSON.parse(rawText); } catch (_) {}
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (btnEl) {
      btnEl.classList.add("is-done");
      btnEl.textContent = data.coalesced ? "Already requested ✓" : "Closeout requested ✓";
    }
    const sid = data.short_id || clean;
    const who = data.target_agent || "agent";
    toast(data.coalesced ? `Closeout already requested for ${sid}` : `Asked ${who} to close ${sid} in Sentry`);
  } catch (e) {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = prevLabel || "Ask agent to close in Sentry";
    }
    toast("Closeout error: " + e.message);
  }
}

function renderSystemActiveAlertsCard(iw) {
  const list = _collectSystemActiveAlerts(iw);
  if (!list.length) return "";
  const hasUrgent = list.some(a => a && a.severity_label === "urgent");
  const rowsHtml = list.map(a => {
    const sevKey = a.severity_label === "urgent" ? "urgent" : "watch";
    const sevLabel = sevKey === "urgent" ? "Urgent" : "Watch";
    const bizLabel = String(a.business_label || a.business || "");
    const sid = String(a.short_id || "");
    const users = Number(a.user_count) || 0;
    const events = Number(a.count) || 0;
    const metricParts = [];
    if (users > 0) metricParts.push(`${users} ${users === 1 ? "user" : "users"}`);
    if (events > 0) metricParts.push(`${events} ${events === 1 ? "event" : "events"}`);
    if (a.last_seen) metricParts.push(relAge(a.last_seen));
    const sc = String(a.steer_card_code || "").trim().toUpperCase();
    const hasCard = CARD_CODE_RE.test(sc);
    const safeUrl = safeHttpUrl(a.permalink) ? String(a.permalink) : "";
    const sentryChipHtml = safeUrl
      ? `<a class="alert-sentry-chip" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">Sentry ↗</a>`
      : "";
    const openBtnHtml = hasCard
      ? `<button class="btn-alert-open" type="button" onclick="openArchivedCard('${sc}')">Open card</button>`
      : "";
    const closeBtnHtml = hasCard
      ? `<button class="btn-alert-closeout" type="button" onclick="requestSentryCloseout('${sc}', this)">Ask agent to close in Sentry</button>`
      : "";
    return `<div class="sys-alert-item" data-alert-sid="${esc(sid)}">
      <button class="sys-alert-head" type="button"${hasCard ? ` onclick="openArchivedCard('${sc}')"` : " disabled"}>
        <span class="sys-alert-head-left">
          <span class="sys-alert-biz">${esc(bizLabel)}</span>
          <span class="alert-sev-badge is-${sevKey}">${esc(sevLabel)}</span>
          <span class="sys-alert-sid">${esc(sid)}</span>
        </span>
        ${metricParts.length ? `<span class="sys-alert-metrics">${esc(metricParts.join(" · "))}</span>` : ""}
      </button>
      ${(openBtnHtml || sentryChipHtml || closeBtnHtml) ? `<div class="sys-alert-actions">${openBtnHtml}${sentryChipHtml}${closeBtnHtml}</div>` : ""}
    </div>`;
  }).join("");
  return `<div class="sys-card sys-alerts-card${hasUrgent ? " has-urgent" : ""}" id="sysActiveAlertsCard">
    <div class="sys-card-h"><span>Active Alerts</span><span>${list.length} open</span></div>
    ${rowsHtml}
  </div>`;
}

// HS67 / HS119: quiet Incident Watch health line in the vitals card using calm Alert labels.
function renderIncidentWatchRow(iw) {
  if (!iw || typeof iw !== "object") return "";
  const row = (text, cls = "") => `<div class="meter-row iw-row" id="sysIncidentWatch">
      <div class="meter-top"><span>Incident Watch</span><span class="meter-sub iw-sub${cls ? " " + cls : ""}" title="${esc(text)}">${esc(text)}</span></div>
    </div>`;
  if (!iw.present) return row("Not enabled");
  if (iw.error) return row("Unreadable", "warn");
  const list = Array.isArray(iw.businesses) ? iw.businesses : [];
  if (!list.length) return row("No polls yet");
  const n = v => Number(v) || 0;
  const label = b => String(b.label || b.business || "");
  const hard = [], soft = [];
  let crit = false;
  for (const b of list) {
    if (n(b.active_p0)) {
      crit = true;
      hard.push(`${label(b)} ${n(b.active_p0) > 1 ? `${n(b.active_p0)} urgent alerts` : "urgent alert"}`);
    }
    if (b.breaker_tripped === true) hard.push(`${label(b)} breaker tripped`);
    if (b.last_run_ok === false) hard.push(`${label(b)} poll failed`);
    if (b.stale === true) hard.push(b.last_run_age_sec == null ? `${label(b)} never polled` : `${label(b)} stale ${Math.floor(n(b.last_run_age_sec) / 60)}m`);
    if (n(b.uncertain_sends_24h)) hard.push(`${label(b)} ${n(b.uncertain_sends_24h)} uncertain`);
    if (n(b.active_p1)) soft.push(`${label(b)} ${n(b.active_p1)} watch alert${n(b.active_p1) === 1 ? "" : "s"}`);
  }
  if (hard.length) return row(hard.concat(soft).join(" · "), crit ? "crit" : "warn");
  const age = iw.last_run_age_sec;
  const ageText = age == null ? "" : age < 60 ? "just now" : `${Math.floor(n(age) / 60)}m ago`;
  const wakes = list.reduce((acc, b) => acc + n(b.wakes_24h), 0);
  const wakesText = wakes ? `${wakes} wake${wakes === 1 ? "" : "s"}/24h` : "";
  return row([soft.length ? soft.join(" · ") : "Healthy", ageText, wakesText].filter(Boolean).join(" · "));
}


// Provider marks for Capacity tiles (inline so they keep their brand colours in every theme).
const PROVIDER_SVGS = {
  claude: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 2.5v19M4.2 7.2l15.6 9.6M19.8 7.2L4.2 16.8" stroke="#D97757" stroke-width="2.4" stroke-linecap="round"/></svg>`,
  codex: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><polygon points="12,2.8 19.8,7.3 19.8,16.7 12,21.2 4.2,16.7 4.2,7.3" stroke="#10A37F" stroke-width="2.1" stroke-linejoin="round"/><circle cx="12" cy="12" r="3" stroke="#10A37F" stroke-width="2"/></svg>`,
  agy: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 2.5C13.1 8.1 15.9 10.9 21.5 12C15.9 13.1 13.1 15.9 12 21.5C10.9 15.9 8.1 13.1 2.5 12C8.1 10.9 10.9 8.1 12 2.5Z" fill="#4285F4"/></svg>`,
  jev: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3L19.5 6.8V12.5C19.5 16.8 16.3 19.9 12 21.2C7.7 19.9 4.5 16.8 4.5 12.5V6.8L12 3Z" stroke="#248F88" stroke-width="2.1" stroke-linejoin="round"/></svg>`,
};
const PROVIDER_ICON_KEYS = { "provider-claude": "claude", "provider-codex": "codex", "provider-agy": "agy", "provider-jev": "jev" };

// A stable slug per Needs you line for the contextual composer (SteerCore, shared with Herdr); the text is display-only.
function needsAlertId(text) {
  const fn = _core("needsAlertId");
  return fn ? fn(text) : "needs-you";
}

const _askWho = () => (typeof ctxAskLabel === "function" ? ctxAskLabel() : "System");

function systemAlertPillsHtml(list, { tappable = false } = {}) {
  if (!list.length) return "";
  const stuck = _core("isStuckDeliveryAlert");
  return `<div class="sys-alert-list">${list.map(a => {
    const isCrit = a.level === "crit";
    if (tappable && /urgent alert/i.test(a.text)) {
      return `<button class="sys-alert-pill${isCrit ? " is-crit" : ""} is-tappable" type="button" onclick="focusSystemActiveAlerts()">${esc(a.text)}</button>`;
    }
    if (stuck && stuck(a.text) && typeof stuckAlertPillHtml === "function") return stuckAlertPillHtml(a);
    // The alert body raises the contextual composer (it needs judgment); its kind / id ride in data-*.
    return `<button class="sys-alert-pill${isCrit ? " is-crit" : ""} is-tappable" type="button" data-ctx-kind="needs" data-ctx-id="${needsAlertId(a.text)}"
        data-ctx-level="${isCrit ? "crit" : "warn"}" data-ctx-label="${esc(a.text)}" aria-label="${esc(`Ask ${_askWho()} about ${a.text}`)}">${esc(a.text)}</button>`;
  }).join("")}</div>`;
}

function systemStripHtml(text, collectedAt) {
  const age = collectedAt ? relAge(collectedAt) : "";
  return `<div class="sys-strip"><span class="sys-strip-main">${esc(text)}</span>${age ? `<span class="sys-strip-age">Updated ${esc(age)}</span>` : ""}</div>`;
}

const HOST_STRIP_ICON = `<svg class="sys-host-icon" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><line x1="7" y1="7.5" x2="7.01" y2="7.5"/><line x1="7" y1="16.5" x2="7.01" y2="16.5"/></svg>`;

// host strip (Live › infra footer) = server icon · clean host name badge · muted "up Nd" (no load text:
// the CPU tile already says Calm / Busy / Heavy).
function machineHostStripHtml(data) {
  const partsFn = _core("machineStripParts");
  const parts = partsFn ? partsFn(data) : { host: (data.machine && (data.machine.label || data.machine.host)) || HOST_LABEL, uptime: "" };
  const age = data.collected_at ? relAge(data.collected_at) : "";
  return `<div class="sys-strip sys-host-strip">
      <span class="sys-strip-main sys-host-main">${HOST_STRIP_ICON}<span class="sys-host-name" title="${esc(parts.host)}">${esc(parts.host)}</span>${parts.uptime ? `<span class="sys-host-up">${esc(parts.uptime)}</span>` : ""}</span>
      ${age ? `<span class="sys-strip-age">Updated ${esc(age)}</span>` : ""}
    </div>`;
}

// ---- Live: teams --------------------------------------------------------------------------------
// One Teams list (active first, standby muted beneath); a row expands its live roles in place.

const ROLE_MARK_SVGS = {
  claude: PROVIDER_SVGS.claude,
  codex: PROVIDER_SVGS.codex,
  agy: PROVIDER_SVGS.agy,
  shell: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2.5" y="4" width="19" height="16" rx="3"/><polyline points="7 10 10 12.5 7 15"/><line x1="12.5" y1="15" x2="16.5" y2="15"/></svg>`,
};
const ROLE_MARK_NAMES = { claude: "Claude", codex: "Codex", agy: "Antigravity", shell: "Bare shell" };

function roleProviderKey(a) {
  const fn = _core("fleetProviderKey");
  if (fn) return fn(a);
  const app = String((a && a.app) || "").toLowerCase();
  if (String((a && a.state) || "").toLowerCase() === "shell") return "shell";
  return app === "claude-code" ? "claude" : (app === "antigravity" ? "agy" : (Object.hasOwn(ROLE_MARK_SVGS, app) ? app : ""));
}

// 15px provider mark (Claude / Codex / Antigravity / terminal) instead of plain "codex" / "bash" text.
function roleMarkHtml(key) {
  if (!key || !Object.hasOwn(ROLE_MARK_SVGS, key)) return `<span class="role-mark is-none" aria-hidden="true"></span>`;
  const name = ROLE_MARK_NAMES[key] || key;
  return `<span class="role-mark is-${esc(key)}" role="img" aria-label="${esc(name)}" title="${esc(name)}">${ROLE_MARK_SVGS[key]}</span>`;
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
        <div class="fleet-title-line">${roleMarkHtml(roleProviderKey(a))}<span class="fleet-name">${esc(a.display_label || a.name)}</span></div>
        ${ticketChipsHtml(a)}
      </div>
      <span class="state-pill ${fleetStateClass(st)}">${esc(st)}</span>
    </div>`;
  }).join("");
}

// HS202 (D184) Option C: idle / ready rows show a quiet recency dot + short age, most recent first.
function idleDrawerHtml(owner, list) {
  if (!list.length) return "";
  const prepare = _core("prepareIdleAgents");
  let rowsHtml = "";
  let headRight = `<span>tap to expand</span>`;
  if (prepare) {
    const prep = prepare(list, Date.now() / 1000);
    rowsHtml = prep.rows.map(r => {
      const a = r.agent;
      const ageTitle = r.ageSec === null ? "No idle timestamp yet" : `Idle ${r.label}`;
      return `<div class="fleet-row idle-row" data-agent-name="${esc(a.name)}" title="${esc(a.name)}">
        <div class="fleet-main">
          <div class="fleet-title-line">${roleMarkHtml(roleProviderKey(a))}<span class="fleet-name${r.tier === "cold" ? " cold" : ""}">${esc(a.display_label || a.name)}</span></div>
        </div>
        <span class="idle-recency idle-recency--${esc(r.tier)}" title="${esc(ageTitle)}"><span class="idle-dot" aria-hidden="true"></span><span class="idle-age">${esc(r.label)}</span></span>
      </div>`;
    }).join("");
    if (prep.hasRecencyData) {
      headRight = `<span class="idle-active-today${prep.activeTodayCount > 0 ? " has-active" : ""}">${prep.activeTodayCount} active today</span>`;
    }
  } else {
    rowsHtml = fleetRowsHtml(list);
  }
  return `<details class="fleet-idle-details" data-idle-owner="${esc(owner)}">
      <summary><span><span class="idle-chev" aria-hidden="true">▸</span>${list.length} idle / ready</span>${headRight}</summary>
      <div class="fleet-idle-body"><div class="fleet-grid">${rowsHtml || `<div class="meter-sub">None reported.</div>`}</div></div>
    </details>`;
}

// Expanded team row: the card / alerts shortcut (Catch me up already sits on the row itself).
function teamExtraActionsHtml(team) {
  const p = team.pulse || null;
  const code = p && p.state === "waiting_on_you" && CARD_CODE_RE.test(p.blocking_code || "") ? p.blocking_code : "";
  const inc = p && p.incident ? p.incident : null;
  const alerts = inc ? (Number(inc.p0) || 0) + (Number(inc.p1) || 0) : 0;
  const extra = code
    ? `<button class="tile-steer-btn" type="button" data-code="${esc(code)}" onclick="openTeamTileCard(event, this.dataset.code)">Open ${esc(code)}</button>`
    : (alerts ? `<button class="tile-steer-btn" type="button" onclick="event.stopPropagation(); focusSystemActiveAlerts()">View alert${alerts === 1 ? "" : "s"}</button>` : "");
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
    </div>
    ${body}
  </div>`;
}

// Live, part 1: the 2-column vitals band. Left = combined Fleet Quota rollup (or single pool when
// only 1 exists): big %, combined bar, quiet peak/count subline; right = Mem · Disk · Swap · CPU
// slim meters. Each column is a <button> that expands its full tiles (Capacity / Host) right below.
function vitalsMeterHtml(pct, pace) {
  if (typeof pct !== "number" || !Number.isFinite(pct)) return "";
  const paceMark = typeof pace === "number" && Number.isFinite(pace)
    ? `<span class="tile-pace" style="left:${Math.min(100, Math.max(0, pace)).toFixed(1)}%"></span>` : "";
  return `<span class="tile-bar" aria-hidden="true"><span class="tile-fill" style="width:${Math.round(Math.min(100, Math.max(0, pct)))}%"></span>${paceMark}</span>`;
}

function vitalsBandHtml(groups, data = null) {
  const fn = _core("liveVitals");
  const strip = _core("machineStripParts");
  const hostName = strip && data ? strip(data).host : "";
  const v = fn ? fn(groups) : null;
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
  // each Mem · Disk · Swap · CPU row is its own button that raises the contextual composer for that tile.
  const hostOpen = openSystemTiles.has("band:host");
  const at = hostName ? ` · ${hostName}` : "";
  const host = v.host.length ? `<div class="vitals-col vitals-host">
      <button class="vitals-host-face" type="button" data-tile-key="band:host" aria-expanded="${hostOpen ? "true" : "false"}"${hostOpen ? ` aria-controls="sysVitalsCard"` : ""}
        aria-label="${esc(`${hostName || "Host"}: ${v.host.map(h => `${h.label} ${h.value}`).join(", ")}. Show host`)}" onclick="toggleSystemTile(this)"><span class="vitals-k vitals-host-name">${esc(hostName || "Host")}</span><span class="vitals-host-chev" aria-hidden="true">›</span></button>
      ${v.host.map(h => `<button class="vital is-${lvl(h.level)}" type="button" data-ctx-kind="tile" data-ctx-id="${esc(h.id)}" data-ctx-level="${lvl(h.level)}"
        data-ctx-label="${esc(`${h.label} ${h.value}${at}`)}" aria-label="${esc(`Ask ${_askWho()} about ${h.label} ${h.value}`)}">
        <span class="vital-k">${esc(h.label)}</span><span class="vital-v">${esc(h.value)}</span>
        ${vitalsMeterHtml(h.pct, null)}
      </button>`).join("")}
    </div>` : "";
  return `<section class="vitals-band${quota && host ? "" : " is-single"}" id="sysVitalsBand" aria-label="Vitals">${quota}${host}</section>`;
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
  const fn = _core("liveInfraSummary");
  const sum = fn ? fn(groups) : null;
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
  const groupsFn = _core("machineTileGroups");
  const groups = groupsFn ? groupsFn(data, [_offlineCacheTile()]) : [];
  const byId = id => groups.find(g => g.id === id);
  const band = vitalsBandHtml(groups, data);
  const expanded = [["capacity", "sysPoolsCard"], ["host", "sysVitalsCard"]]
    .filter(([id]) => openSystemTiles.has(`band:${id}`) && byId(id))
    .map(([id, dom]) => tileGroupHtml(byId(id), dom)).join("");
  // Needs you renders only while something alerts: fleet + machine pills and Active Alerts.
  const activeAlertsList = _collectSystemActiveAlerts(data.incident_watch);
  const alerts = [...scopes.fleet, ...scopes.machine];
  const needsYou = systemAlertPillsHtml(alerts, { tappable: activeAlertsList.length > 0 })
    + (typeof stuckDeliveriesHtml === "function" ? stuckDeliveriesHtml() : "")
    + renderSystemActiveAlertsCard(data.incident_watch);
  const fix = alerts.length ? _fixBtn("needs", "needs-you") : "";
  const needs = needsYou
    ? `<div class="sys-sec-h" id="sysNeedsYou"><span>Needs you</span><span class="sys-sec-count">${alerts.length + activeAlertsList.length}</span></div>${needsYou}${fix ? `<div class="fix-row is-solo">${fix}</div>` : ""}`
    : "";
  const byTeam = _core("fleetByTeam");
  let teamsHtml = `<p class="meter-sub">Loading teams…</p>`;
  if (byTeam) {
    const workspaces = teamWorkspaces();
    const teams = byTeam(data.fleet, data.pulse, { teamOrder: workspaces.map(w => w.id), workspaces });
    // Pinned System row (any state) · hairline · businesses; the count covers every listed row.
    const all = teams.teams || [...teams.active, ...teams.inactive];
    const activeN = typeof teams.activeCount === "number" ? teams.activeCount : teams.active.length;
    // A pinned System row alone (no roles, Pulse, or Focus yet) is still "no agents reported": the empty state.
    teamsHtml = all.some(team => team.size || team.pulse || (typeof focusForTeam === "function" && focusForTeam(team.owner, data)))
      ? `<section class="tile-group" id="sysTeams" data-tile-group="teams">
          <div class="sys-sec-h"><span>Teams${activeN ? ` · ${activeN} active` : ""}</span></div>
          <div class="team-list">${all.map(teamRowHtml).join("")}</div>
        </section>`
      : `<div class="sys-empty">No agents reported yet.</div>${_setupRow("teams")}`;
  }
  return `${band}${expanded}${needs}${teamsHtml}${infraFooterHtml(data, groups)}`;
}

async function openTeamTileCard(ev, code) {
  if (ev) { ev.stopPropagation(); ev.preventDefault(); }
  const c = String(code || "").toUpperCase();
  if (CARD_CODE_RE.test(c)) await focusCard(c);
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
      ? `<span class="tile-seg"><span class="tile-fill" style="width:${Math.round(seg.pct)}%"></span>${segPace(seg)}</span>`
      : `<span class="tile-seg is-reserve"></span>`).join("")}</span>`
      + (open ? `<span class="tile-seg-labels" style="${cols}">${segs.map(seg =>
        `<span class="tile-seg-label"><strong>${esc(seg.label)}</strong><span>${esc(seg.sub)}</span></span>`).join("")}</span>` : "")
    : (tile.pct === null ? "" : `<span class="tile-bar" aria-hidden="true"><span class="tile-fill" style="width:${Math.round(tile.pct)}%"></span>${paceMark}</span>`);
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
    ${(tile.level === "warn" || tile.level === "crit") && tile.group !== "routines" ? `<span class="tile-act-row">${_fixBtn("tile", tile.id)}</span>` : ""}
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
  const planFn = _core("planComposerPrefill");
  const validOwners = Array.isArray(WORKSPACE_LIST) ? WORKSPACE_LIST.map(w => w && w.id).filter(Boolean) : [];
  const hasAttachments = Boolean(
    (typeof dumpAttachments !== "undefined" && Array.isArray(dumpAttachments) && dumpAttachments.length > 0)
    || (typeof dumpLinks !== "undefined" && Array.isArray(dumpLinks) && dumpLinks.length > 0)
  );
  const curOwner = typeof selectedDumpOwner === "string" ? selectedDumpOwner : "";
  const plan = planFn
    ? planFn({
      currentText: inp.value,
      currentOwner: curOwner,
      hasAttachments,
      targetOwner: owner,
      prefill,
      validOwners,
    })
    : { ok: false, reason: "invalid" };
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
  const body = systemSegment === "playbooks" && typeof renderPlaybooksSegment === "function"
    ? renderPlaybooksSegment(data, _systemScopes(data)) : renderLiveSegment(data, _systemScopes(data));
  scroll.innerHTML = `<div class="detail-inner sys-${systemSegment}" id="sysSegment-${systemSegment}">${body}</div>`;
  scroll.scrollTop = keepTop;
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
  if (!wasOpen || prevSegment !== systemSegment) renderSystemPage(lastSystemData);
  _syncBodyOverflow();
  try {
    const res = await fetch(force ? "/api/system?refresh=1" : "/api/system");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lastSystemData = data;
    updateSystemPill(data);
    if (typeof document !== "undefined" && document.querySelector && document.querySelector(".pb-tag:not(.is-live)") && typeof renderDeck === "function") {
      renderDeck();
    }
    if (reqEpoch !== viewEpoch || !page.classList.contains("open")) return;
    if (!systemSegmentPinned && !wasOpen) {
      systemSegment = _landingSegment(data);
      setPersistedView(_systemView());
    }
    renderSystemPage(data);
    if (team === "__alerts__") {
      focusSystemActiveAlerts();
    } else if (team) {
      document.getElementById("sys-team-" + team)?.scrollIntoView({ block: "start" });
    }
    return true;
  } catch (e) {
    if (reqEpoch === viewEpoch) toast("System telemetry error: " + e.message);
    return false;
  }
}

// The shared module loads after these classic scripts; repaint an open sheet once it lands.
window.addEventListener("steercore", () => {
  const page = document.getElementById("sysPage");
  updateSystemPill();
  if (page && page.classList.contains("open") && lastSystemData) renderSystemPage(lastSystemData);
});

function closeSystemPage() {
  viewEpoch++;
  userChangedView = true;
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
