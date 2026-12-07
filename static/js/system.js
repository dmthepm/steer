async function refreshSystemDot() {
  try {
    const res = await fetch("/api/system");
    if (!res.ok) return null;
    const data = await res.json();
    const btn = document.getElementById("sysBtn");
    if (btn) btn.classList.toggle("is-warn", data.level === "warn" || data.level === "crit");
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

function pulseSummary(row) {
  const stats = teamDownNotes(row);
  if (row.state === "waiting_on_you" && CARD_CODE_RE.test(row.blocking_code || "")) stats.push(row.blocking_code);
  if (row.active_count > 0) stats.push(`${row.active_count} working`);
  // HS77 (D100): a moving team can still hold an unsnoozed card; note it quietly, never as a stall.
  const cards = Number(row.open_cards) || 0;
  if (row.state === "moving" && cards > 0) stats.push(`${cards} card${cards === 1 ? "" : "s"}`);
  if (row.blocked_count > 0) stats.push(`${row.blocked_count} blocked`);
  if (row.queue_ready > 0 || row.queue_ready === 0) stats.push(`${row.queue_ready} ready`);
  if (row.wins_today > 0) stats.push(`${row.wins_today} landed`);
  if (row.opened_today > 0) stats.push(`${row.opened_today} opened`);
  if (row.resolved_today > 0) stats.push(`${row.resolved_today} resolved`);
  const outcome = row.outcome_line || row.headline || row.shipped_today || row.outcome_counts;
  if (outcome) stats.push(outcome);
  const line = esc(stats.join(" · ") || "No updates reported");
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

function pulseRowsHtml(rows, handler) {
  return rows.map(row => `<button class="daily-pulse-row" type="button" data-pulse-team="${row.owner}"
        onclick="${handler}(this.dataset.pulseTeam)">
      <span class="pulse-team-line">${pulseTeams[row.owner]} ${pulseBadge(row)}${pulseIncidentBadge(row)}</span>
      ${pulseSummary(row)}
    </button>`).join("");
}

function pulseChip(row) {
  const label = Object.hasOwn(pulseChipStates, row.state) ? pulseChipStates[row.state] : pulseChipStates.quiet;
  return `<span class="pulse-chip${pulseAlertClass(row)}">${pulseTeams[row.owner]} ${label}</span>`;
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
    waitingCount: Array.isArray(waitingItems) ? waitingItems.length : 0,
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
  const rows = businessPulse.filter(row => Object.hasOwn(pulseTeams, row.owner));
  const sum = _quietSummary(rows);
  const parked = Array.isArray(parkedActionItems) ? parkedActionItems.length : 0;
  if (!rows.length && !quietAlerts.length && !parked && sum.tone === "calm" && sum.text === "All calm") return "";
  const dots = rows.map(row => `<span class="quiet-dot is-${esc(window.SteerCore?.quietTeamTone ? window.SteerCore.quietTeamTone(row.state) : "calm")}" title="${esc(pulseTeams[row.owner])}"></span>`).join("");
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
        <button class="daily-pulse-row" type="button" data-pulse-team="${row.owner}" onclick="openPulseTeam(this.dataset.pulseTeam)">
          <span class="pulse-team-line">${pulseTeams[row.owner]} ${pulseBadge(row)}${pulseIncidentBadge(row)}</span>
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

function openMyActionsShelf() {
  const drawer = document.getElementById("actionsDrawer");
  if (!drawer) return;
  drawer.open = true;
  drawer.scrollIntoView({ behavior: "smooth", block: "start" });
}

let systemPulseRows = [];
function renderSystemPulseCard(pulse) {
  systemPulseRows = (pulse || []).filter(row => Object.hasOwn(pulseTeams, row.owner));
  if (!systemPulseRows.length) return "";
  return `<div class="sys-card sys-pulse-card" id="sysPulseCard">
    <div class="sys-card-h"><span>Daily Pulse</span><span>${systemPulseRows.length} teams</span></div>
    ${pulseRowsHtml(systemPulseRows, "openSystemPulseTeam")}
  </div>`;
}

async function openSystemPulseTeam(owner) {
  if (!Object.hasOwn(pulseTeams, owner)) return;
  const row = systemPulseRows.find(p => p.owner === owner);
  if (row?.state === "waiting_on_you" && CARD_CODE_RE.test(row.blocking_code || "")) {
    await focusCard(row.blocking_code);
  } else if (row?.incident && ((Number(row.incident.p0) || 0) > 0 || (Number(row.incident.p1) || 0) > 0)) {
    const totalAlerts = (Number(row.incident.p0) || 0) + (Number(row.incident.p1) || 0);
    const firstCode = String(row.incident.first_steer_code || "").toUpperCase();
    if (totalAlerts === 1 && CARD_CODE_RE.test(firstCode)) {
      await openArchivedCard(firstCode);
    } else {
      focusSystemActiveAlerts();
    }
  } else {
    document.getElementById("sys-team-" + owner)?.scrollIntoView({ block: "start", behavior: "smooth" });
  }
}

async function openPulseTeam(owner) {
  if (!Object.hasOwn(pulseTeams, owner)) return;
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

function renderSystemPage(data) {
  const page = document.getElementById("sysPage");
  const m = data.machine || {};
  const ram = m.ram || {};
  const swap = m.swap || {};
  const q = data.queue || {};
  const psi = m.psi;
  const fillCls = pct => pct >= 95 ? "crit" : (pct >= 80 ? "warn" : "");
  const gb = value => (value ?? 0).toFixed(1);
  const lowRam = ram.avail_gb != null && ram.avail_gb < 4;
  const memoryClass = lowRam || ram.used_pct >= 88 ? "warn" : "";
  const pressureClass = psi?.level === "crit" ? "crit" : psi?.level === "warn" ? "warn" : "";
  const pressureLabel = pressureClass === "crit" ? "High" : pressureClass === "warn" ? "Elevated" : "Healthy";
  const swapClass = swap.cold ? "cold" : pressureClass || lowRam ? fillCls(swap.used_pct) : "";
  const swapDetail = swap.cold ? "no pressure" : `${Math.round(swap.used_pct || 0)}%`;

  const alertLevels = data.alert_levels || [];
  const activeAlertsList = _collectSystemActiveAlerts(data.incident_watch);
  setQuietAlerts(activeAlertsList);
  const activeAlertsHtml = renderSystemActiveAlertsCard(data.incident_watch);
  const alertsHtml = (data.alerts && data.alerts.length)
    ? `<div class="sys-alert-list">${data.alerts.map((a, i) => {
        const isCrit = alertLevels[i] === "crit";
        const isSentryAlert = activeAlertsList.length > 0 && /urgent alert/i.test(String(a || ""));
        if (isSentryAlert) {
          return `<button class="sys-alert-pill${isCrit ? " is-crit" : ""} is-tappable" type="button" onclick="focusSystemActiveAlerts()">${esc(a)}</button>`;
        }
        return `<span class="sys-alert-pill${isCrit ? " is-crit" : ""}">${esc(a)}</span>`;
      }).join("")}</div>`
    : "";
  const incidentWatchHtml = renderIncidentWatchRow(data.incident_watch);

  const poolBrandInfo = (p) => {
    const id = String(p.id || "");
    const prov = String(p.provider || "");
    if (prov === "anthropic" || id.startsWith("claude")) {
      const tier = id.includes("backup") ? "Backup" : "Primary";
      return {
        company: "Anthropic",
        name: "Claude",
        tier,
        svg: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 2.5v19M4.2 7.2l15.6 9.6M19.8 7.2L4.2 16.8" stroke="#D97757" stroke-width="2.4" stroke-linecap="round"/></svg>`,
      };
    }
    if (prov === "openai" || id === "codex") {
      return {
        company: "OpenAI",
        name: "Codex",
        tier: "",
        svg: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><polygon points="12,2.8 19.8,7.3 19.8,16.7 12,21.2 4.2,16.7 4.2,7.3" stroke="#10A37F" stroke-width="2.1" stroke-linejoin="round"/><circle cx="12" cy="12" r="3" stroke="#10A37F" stroke-width="2"/></svg>`,
      };
    }
    if (prov === "google" || id.startsWith("antigravity")) {
      const tier = id.includes("third_party") ? "Claude / GPT" : (id.includes("gemini") ? "Gemini" : "Antigravity");
      return {
        company: "Google",
        name: "Antigravity",
        tier,
        svg: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 2.5C13.1 8.1 15.9 10.9 21.5 12C15.9 13.1 13.1 15.9 12 21.5C10.9 15.9 8.1 13.1 2.5 12C8.1 10.9 10.9 8.1 12 2.5Z" fill="#4285F4"/></svg>`,
      };
    }
    if (prov === "typesafe" || id === "jev") {
      return {
        company: "TypeSafe",
        name: "Jev",
        tier: "System One",
        svg: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3L19.5 6.8V12.5C19.5 16.8 16.3 19.9 12 21.2C7.7 19.9 4.5 16.8 4.5 12.5V6.8L12 3Z" stroke="#248F88" stroke-width="2.1" stroke-linejoin="round"/></svg>`,
      };
    }
    return { company: "", name: p.label || id, tier: "", svg: "" };
  };

  const poolsHtml = (data.pools || []).map(p => {
    const hasPct = p.used_pct !== null && p.used_pct !== undefined;
    const pct = hasPct ? Math.min(100, Math.max(0, Number(p.used_pct))) : 0;
    const resetStr = fmtReset(p.window_end);
    const rightTxt = hasPct ? `${pct.toFixed(pct % 1 ? 1 : 0)}%` : "active";
    const brand = poolBrandInfo(p);
    const subParts = [resetStr, p.note].filter(Boolean).join(" · ");
    const cls = hasPct ? fillCls(pct) : "";
    return `<div class="meter-row" data-pool-id="${esc(p.id || '')}" data-provider="${esc(brand.company)}">
      <div class="meter-top">
        <span class="pool-id-wrap">
          ${brand.svg ? `<span class="provider-logo" title="${esc(brand.company)}" aria-hidden="true">${brand.svg}</span>` : ''}
          <span class="pool-name">${esc(brand.name)}</span>
          ${brand.tier ? `<span class="pool-tier">${esc(brand.tier)}</span>` : ''}
        </span>
        <span class="pool-pct ${cls}">${esc(rightTxt)}</span>
      </div>
      ${hasPct ? `<div class="meter-track"><div class="meter-fill ${cls}" style="width:${pct}%"></div></div>` : ''}
      ${subParts ? `<div class="meter-sub" style="margin-top:4px">${esc(subParts)}</div>` : ''}
    </div>`;
  }).join("");

  const disksHtml = (m.disks || []).map(dk => `
    <div class="meter-row">
      <div class="meter-top"><span>Disk ${esc(dk.mount)}</span><span class="meter-sub">${dk.used_gb} / ${dk.total_gb} GB (${dk.free_gb} GB free)</span></div>
      <div class="meter-track"><div class="meter-fill ${fillCls(dk.used_pct)}" style="width:${Math.min(100, dk.used_pct)}%"></div></div>
    </div>`).join("");

  const roleOrder = { orchestrator: 0, project_pm: 1, standing: 2, task: 3 };
  const sortFleet = (list) => [...(list || [])].sort((a, b) => {
    const oa = roleOrder[a.role_kind || "standing"] ?? 2;
    const ob = roleOrder[b.role_kind || "standing"] ?? 2;
    if (oa !== ob) return oa - ob;
    return String(a.display_label || a.name).localeCompare(String(b.display_label || b.name));
  });
  const renderFleetRows = (list) => {
    const sorted = sortFleet(list);
    if (!sorted.length) return `<div class="meter-sub">None reported.</div>`;
    let sawTaskHeader = false;
    return sorted.map(a => {
      const st = String(a.state || "unknown").toLowerCase();
      const cls = (st === "idle" || st === "done") ? "ok" : (st === "working" ? "working" : (st === "blocked" ? "blocked" : (st === "shell" ? "shell" : "")));
      const disp = a.display_label || a.name;
      const appShort = a.app === "antigravity" ? "agy" : (a.app || "");
      const tm = a.ticket_meta && a.ticket_meta.ticket ? a.ticket_meta : null;
      let metaHtml = "";
      if (tm) {
        const parts = [];
        if (tm.ticket_url) {
          parts.push(`<a class="ticket-link" href="${esc(tm.ticket_url)}" target="_blank" rel="noopener noreferrer">${esc(tm.ticket)} ↗</a>`);
        }
        if (tm.status) {
          parts.push(`<span class="ticket-state">${esc(tm.status)}</span>`);
        }
        if (tm.stale && tm.verified_label) {
          parts.push(`<span class="ticket-stale">${esc(tm.verified_label)}</span>`);
        } else if (tm.verified_label) {
          parts.push(`<span class="ticket-state">${esc(tm.verified_label)}</span>`);
        }
        if (tm.pr && tm.pr_url) {
          parts.push(`<a class="pr-link" href="${esc(tm.pr_url)}" target="_blank" rel="noopener noreferrer">${esc(tm.pr)} ↗</a>`);
        }
        if (parts.length) metaHtml = `<div class="fleet-meta">${parts.join("")}</div>`;
      }
      let sep = "";
      if (!sawTaskHeader && (a.role_kind === "task" || tm)) {
        const hasStandingBefore = sorted.some(x => (x.role_kind || "standing") !== "task" && !(x.ticket_meta && x.ticket_meta.ticket));
        if (hasStandingBefore) {
          sawTaskHeader = true;
          sep = `<div class="fleet-subhead">Active Tasks</div>`;
        }
      }
      return `${sep}<div class="fleet-row" data-agent-name="${esc(a.name)}" title="${esc(a.name)}">
        <div class="fleet-main">
          <div class="fleet-title-line"><span class="fleet-name">${esc(disp)}</span>${appShort ? `<span class="fleet-app">${esc(appShort)}</span>` : ''}</div>
          ${metaHtml}
        </div>
        <span class="state-pill ${cls}">${esc(st)}</span>
      </div>`;
    }).join("");
  };

  // HS202 (D184) Option C: idle / ready rows show a quiet recency dot + short age, never a DONE pill,
  // most recently active first. Header shows "M active today" once any idle role carries state_since_ts.
  const idleDrawer = (list) => {
    const core = window.SteerCore;
    if (!core || typeof core.prepareIdleAgents !== "function") {
      return { rowsHtml: renderFleetRows(list), headRight: `<span>tap to expand</span>` };
    }
    const prep = core.prepareIdleAgents(list, Date.now() / 1000);
    const rowsHtml = prep.rows.map(r => {
      const a = r.agent;
      const disp = a.display_label || a.name;
      const appShort = a.app === "antigravity" ? "agy" : (a.app || "");
      const ageTitle = r.ageSec === null ? "No idle timestamp yet" : `Idle ${r.label}`;
      return `<div class="fleet-row idle-row" data-agent-name="${esc(a.name)}" title="${esc(a.name)}">
        <div class="fleet-main">
          <div class="fleet-title-line"><span class="fleet-name${r.tier === "cold" ? " cold" : ""}">${esc(disp)}</span>${appShort ? `<span class="fleet-app">${esc(appShort)}</span>` : ''}</div>
        </div>
        <span class="idle-recency idle-recency--${esc(r.tier)}" title="${esc(ageTitle)}"><span class="idle-dot" aria-hidden="true"></span><span class="idle-age">${esc(r.label)}</span></span>
      </div>`;
    }).join("");
    const headRight = prep.hasRecencyData
      ? `<span class="idle-active-today${prep.activeTodayCount > 0 ? " has-active" : ""}">${prep.activeTodayCount} active today</span>`
      : `<span>tap to expand</span>`;
    return { rowsHtml: rowsHtml || `<div class="meter-sub">None reported.</div>`, headRight };
  };

  const isAgentActive = (a) => {
    const st = String(a.state || "unknown").toLowerCase();
    const hasTicket = Boolean(a.ticket_meta && a.ticket_meta.ticket);
    return st === "working" || st === "blocked" || st === "error" || st === "shell" || hasTicket;
  };
  // HS86 (D108): bare-shell, offline and unverified standing roles are never "idle / ready".
  const isAgentDown = (a) => {
    const st = String(a.state || "unknown").toLowerCase();
    return st === "shell" || ((st === "offline" || st === "unknown") && (a.role_kind || "standing") !== "task");
  };
  const allFleet = data.fleet || [];
  const teamGroups = new Map();
  for (const a of allFleet) {
    const own = a.owner || "other";
    if (!teamGroups.has(own)) teamGroups.set(own, []);
    teamGroups.get(own).push(a);
  }
  const teamPulse = new Map((data.pulse || [])
    .filter(row => Object.hasOwn(pulseTeams, row.owner)).map(row => [row.owner, row]));
  const teamOrder = Object.keys(pulseTeams);
  const orderedOwners = [
    ...teamOrder.filter(o => teamGroups.has(o) || teamPulse.has(o)),
    ...[...teamGroups.keys()].filter(o => !teamOrder.includes(o)).sort(),
  ];

  const activeTeamCards = [];
  const inactiveTeamGroups = [];
  for (const own of orderedOwners) {
    const list = teamGroups.get(own) || [];
    const teamName = (list[0] && list[0].team_label) || (own.charAt(0).toUpperCase() + own.slice(1));
    const pulse = teamPulse.get(own);
    const activeAgents = list.filter(isAgentActive);
    const liveAgents = list.filter(a => isAgentActive(a) || isAgentDown(a));
    const quietAgents = list.filter(a => !isAgentActive(a) && !isAgentDown(a));
    const hasPendingQueue = own === LOCAL_OWNER && ((q.queued || 0) > 0 || (q.held || 0) > 0 || (q.push_uncertain || 0) > 0);
    if (pulse || activeAgents.length > 0 || hasPendingQueue) {
      const working = list.filter(a => String(a.state || "").toLowerCase() === "working").length;
      const blocked = list.filter(a => String(a.state || "").toLowerCase() === "blocked").length;
      const errors = list.filter(a => String(a.state || "").toLowerCase() === "error").length;
      const shellCount = list.filter(a => String(a.state || "").toLowerCase() === "shell").length;
      const offlineCount = list.filter(a => isAgentDown(a) && String(a.state || "").toLowerCase() === "offline").length;
      const unverifiedCount = list.filter(a => isAgentDown(a) && String(a.state || "unknown").toLowerCase() === "unknown").length;
      const metaParts = [];
      if (working) metaParts.push(`${working} working`);
      if (shellCount) metaParts.push(`${shellCount} at shell`);
      if (offlineCount) metaParts.push(`${offlineCount} offline`);
      if (unverifiedCount) metaParts.push(`${unverifiedCount} unverified`);
      if (blocked) metaParts.push(`${blocked} blocked`);
      if (errors) metaParts.push(`${errors} error`);
      if (own === LOCAL_OWNER && hasPendingQueue) metaParts.push(`queue: ${q.queued || 0} sending · ${q.held || 0} held`);
      if (quietAgents.length) metaParts.push(`${quietAgents.length} ready`);
      const rightMeta = metaParts.join(" · ") || `${list.length} active`;
      const idle = quietAgents.length ? idleDrawer(quietAgents) : null;
      const quietHtml = idle
        ? `<details class="fleet-idle-details">
             <summary><span><span class="idle-chev">▸</span>${quietAgents.length} idle / ready</span>${idle.headRight}</summary>
             <div class="fleet-idle-body"><div class="fleet-grid">${idle.rowsHtml}</div></div>
           </details>`
        : "";
      const headerMeta = pulse ? pulseBadge(pulse) : `<span>${esc(rightMeta)}</span>`;
      const target = pulse ? ` id="sys-team-${own}"` : "";
      // HS86 (D108): never claim "All N roles ready." while any role is at a bare shell or offline.
      const orchDown = list.find(a => a.role_kind === "orchestrator" && isAgentDown(a));
      const downNotes = pulse ? teamDownNotes(pulse) : [];
      if (!downNotes.length) {
        const orchSt = orchDown ? String(orchDown.state || "unknown").toLowerCase() : "";
        if (orchDown) downNotes.push(orchSt === "shell" ? "Orchestrator down (bare shell)" : (orchSt === "offline" ? "Orchestrator offline" : "Orchestrator unverified"));
        if (shellCount) downNotes.push(`${shellCount} role${shellCount === 1 ? "" : "s"} at bare shell`);
        if (unverifiedCount) downNotes.push(`${unverifiedCount} unverified`);
      }
      const allReady = list.length > 0 && quietAgents.length === list.length;
      const fallback = allReady ? `All ${list.length} roles ready.` : (list.length ? "No roles active." : "No roles reported.");
      const downHtml = downNotes.length ? `<div class="meter-sub fleet-down-note">${esc(downNotes.join(" · "))}</div>` : "";
      activeTeamCards.push(`<div class="sys-card sys-team-card"${target}>
        <div class="sys-card-h"><span>${esc(teamName)}</span>${headerMeta}</div>
        <div class="sys-team-catchup" data-catchup-owner="${esc(own)}">${catchupButtonHtml(own)}</div>
        ${pulse ? `<div class="sys-team-pulse">${pulseSummary(pulse)}</div>` : downHtml}
        ${liveAgents.length ? `<div class="fleet-grid">${renderFleetRows(liveAgents)}</div>` : `<div class="meter-sub">${fallback}</div>`}
        ${quietHtml}
      </div>`);
    } else {
      inactiveTeamGroups.push({ own, teamName, list });
    }
  }

  const inactiveDrawerHtml = inactiveTeamGroups.length
    ? (() => {
        const totalInactiveAgents = inactiveTeamGroups.reduce((acc, g) => acc + g.list.length, 0);
        const inner = inactiveTeamGroups.map(g => {
          const onlineCnt = g.list.filter(a => !["offline", "unknown"].includes(String(a.state || "").toLowerCase())).length;
          const sub = onlineCnt > 0 ? `${onlineCnt} ready` : "parked";
          return `<div class="fleet-subhead" style="display:flex;justify-content:space-between;align-items:center;">
            <span>${esc(g.teamName)}</span><span>${esc(sub)}</span>
          </div>
          <div class="fleet-grid" style="margin-top:6px;">${renderFleetRows(g.list)}</div>`;
        }).join("");
        return `<details class="drawer" id="inactiveTeamsDrawer" style="margin-top:0;margin-bottom:12px;">
          <summary>
            <span class="drawer-sum-left">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" style="color:var(--muted)"><circle cx="12" cy="12" r="9"/><line x1="8" y1="12" x2="16" y2="12"/></svg>
              <span>Inactive &amp; parked teams</span>
            </span>
            <span class="drawer-sum-right">
              <span class="drawer-count">${inactiveTeamGroups.length} · ${totalInactiveAgents}</span>
              <svg class="drawer-chev" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>
            </span>
          </summary>
          <div style="padding:2px 15px 14px;">${inner}</div>
        </details>`;
      })()
    : "";

  page.innerHTML = `
    <div class="detail-nav">
      <button class="nav-back" type="button" onclick="closeSystemPage()">
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
        Back
      </button>
      <div class="nav-title"><span>System</span></div>
      <button class="nav-snooze" type="button" onclick="openSystemPage(true)">↻ Refresh</button>
    </div>
    <div class="detail-scroll">
      <div class="detail-inner">
        ${alertsHtml}
        ${activeAlertsHtml}
        ${renderSystemPulseCard(data.pulse)}
        <div class="sys-card">
          <div class="sys-card-h"><span>Subscription Pools</span><span>${esc(relAge(data.collected_at))}</span></div>
          ${poolsHtml}
        </div>
        <div class="sys-card" id="sysVitalsCard">
          <div class="sys-card-h"><span>${esc(m.host || HOST_LABEL)}</span><span>load ${(m.load || [0,0,0]).join(" · ")} · up ${m.uptime_days || 0}d</span></div>
          <div class="meter-row">
            <div class="meter-top"><span>Memory</span><span class="meter-sub">${ram.avail_gb == null ? "Unavailable" : `${gb(ram.used_gb)} / ${gb(ram.total_gb)} GB (${gb(ram.avail_gb)} GB free)`}</span></div>
            <div class="meter-track"><div class="meter-fill ${memoryClass}" style="width:${Math.min(100, ram.used_pct || 0)}%"></div></div>
          </div>
          <div class="meter-row">
            <div class="meter-top"><span>Memory pressure (PSI)</span><span class="meter-sub">${psi ? `${psi.some_avg60.toFixed(1)}% · ${pressureLabel}` : "Unavailable"}</span></div>
            <div class="meter-track"><div class="meter-fill ${pressureClass}" style="width:${Math.min(100, psi?.some_avg60 ?? 0)}%"></div></div>
          </div>
          <div class="meter-row">
            <div class="meter-top"><span>${swap.cold ? "Cold swap" : "Swap"}</span><span class="meter-sub">${gb(swap.used_gb)} / ${gb(swap.total_gb)} GB (${swapDetail})</span></div>
            <div class="meter-track"><div class="meter-fill ${swapClass}" style="width:${Math.min(100, swap.used_pct || 0)}%"></div></div>
          </div>
          ${disksHtml}
          ${incidentWatchHtml}
          <div class="meter-row" id="sysOfflineCache">
            <div class="meter-top"><span>Offline cache</span><span class="meter-sub">${esc((typeof getOfflineCacheSummary === "function" ? getOfflineCacheSummary().label : "Not cached yet"))}</span></div>
          </div>
        </div>
        ${activeTeamCards.join("")}
        ${inactiveDrawerHtml}
        ${renderAppearanceCard()}
      </div>
    </div>`;
}

async function openSystemPage(force = false, team = "") {
  const reqEpoch = ++viewEpoch;
  userChangedView = true;
  _hideDetailPage();
  setPersistedView("system");
  const page = document.getElementById("sysPage");
  page.style.transform = "";
  page.classList.remove("dragging");
  page.classList.add("open");
  page.setAttribute("aria-hidden", "false");
  _syncBodyOverflow();
  if (!page.innerHTML.trim()) {
    page.innerHTML = `<div class="detail-nav"><button class="nav-back" type="button" onclick="closeSystemPage()">‹ Back</button><div class="nav-title">System</div><span></span></div><div class="detail-scroll"><div class="detail-inner"><p class="meter-sub">Loading live telemetry…</p>${renderAppearanceCard()}</div></div>`;
  }
  try {
    const res = await fetch(force ? "/api/system?refresh=1" : "/api/system");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const btn = document.getElementById("sysBtn");
    if (btn) btn.classList.toggle("is-warn", data.level === "warn" || data.level === "crit");
    if (reqEpoch !== viewEpoch || !page.classList.contains("open")) return;
    renderSystemPage(data);
    if (team === "__alerts__") {
      focusSystemActiveAlerts();
    } else if (team) {
      document.getElementById("sys-team-" + team)?.scrollIntoView({ block: "start" });
    }
  } catch (e) {
    if (reqEpoch === viewEpoch) toast("System telemetry error: " + e.message);
  }
}

// HS72 (D93): Appearance switcher. Every key and label is a fixed literal; storage only picks among them.
const THEME_CHOICES = [
  ["classic", "Classic", "Classic"],
  ["forest", "Forest", "Forest Sanctuary"],
  ["kyoto", "Kyoto", "Kyoto Twilight"],
  ["paper", "Paper", "Studio Paper"],
  ["ceramic", "Ceramic", "Sunlit Ceramic"],
];
function activeThemeKey() {
  const root = document.documentElement;
  const attr = root && typeof root.getAttribute === "function" ? root.getAttribute("data-theme") : null;
  return THEME_CHOICES.some(([key]) => key === attr) ? attr : "classic";
}
function renderAppIconPickerHtml() {
  const ap = STEER_APPEARANCE || {};
  const defaultPreset = String((STEER_CONFIG && STEER_CONFIG.default_icon) || "obsidian");
  const activePreset = String(ap.icon_preset || defaultPreset);
  const presets = Array.isArray(ap.presets) && ap.presets.length ? ap.presets : [
    { id: "obsidian", label: "Obsidian", full_name: "Obsidian Minimal", preview_url: "/static/icons/obsidian-180.png" },
    { id: "twilight", label: "Twilight", full_name: "Kyoto Compass Helm", preview_url: "/static/icons/twilight-180.png" },
    { id: "forest", label: "Forest", full_name: "Forest Sanctuary Helm", preview_url: "/static/icons/forest-180.png" },
    { id: "ceramic", label: "Ceramic", full_name: "Sunlit Ceramic", preview_url: "/static/icons/ceramic-180.png" },
    { id: "paper", label: "Paper", full_name: "Studio Paper", preview_url: "/static/icons/paper-180.png" },
  ];
  const matched = presets.find(p => p.id === activePreset);
  const activeIconName = activePreset === "avatar"
    ? "Saved Avatar"
    : (matched ? (matched.full_name || matched.tagline || matched.name) : "Obsidian Minimal");
  const iconChips = presets.map(p => {
    const shortLbl = p.label || p.name || p.id;
    const fullLbl = p.full_name || p.tagline || shortLbl;
    return `
            <button class="icon-chip" type="button" role="radio" data-icon-key="${esc(p.id)}" aria-checked="${p.id === activePreset ? "true" : "false"}" onclick="selectAppIcon('${esc(p.id)}')">
              <img class="icon-chip-thumb" src="${esc(p.preview_url)}" alt="${esc(fullLbl)}" width="38" height="38" />
              <span>${esc(shortLbl)}</span>
            </button>`;
  }).join("");
  const showReset = activePreset !== defaultPreset;
  const resetRow = showReset ? `
          <div class="icon-picker-actions">
            <button class="icon-action-btn is-ghost" type="button" onclick="resetAppIcon()">Reset to default</button>
          </div>` : "";
  return `
          <div class="appearance-divider"></div>
          <div class="icon-picker-head"><span>App Icon</span><span class="theme-active-name" id="iconActiveName">${esc(activeIconName)}</span></div>
          <div class="icon-picker-grid" role="radiogroup" aria-label="App icon">${iconChips}
          </div>${resetRow}
          <p class="icon-picker-note">Updates favicon &amp; web manifest immediately. On iOS, re-add to Home Screen to refresh the icon.</p>`;
}

function _rerenderAppearanceCard() {
  const card = document.getElementById("sysThemeCard");
  if (!card) return;
  const tmp = document.createElement("div");
  tmp.innerHTML = renderAppearanceCard();
  if (tmp.firstElementChild) card.replaceWith(tmp.firstElementChild);
}

async function selectAppIcon(preset) {
  triggerHaptic();
  try {
    const res = await fetch("/api/appearance/icon", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preset }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    applyAppearanceState(data);
    _rerenderAppearanceCard();
    toast("App icon updated");
  } catch (e) {
    toast("Icon update failed: " + e.message, null, 4000);
  }
}

async function resetAppIcon() {
  triggerHaptic();
  try {
    const res = await fetch("/api/appearance/icon/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    applyAppearanceState(data);
    _rerenderAppearanceCard();
    toast("Icon reset to default");
  } catch (e) {
    toast("Icon reset failed: " + e.message, null, 4000);
  }
}

function renderAppearanceCard() {
  const active = activeThemeKey();
  const activeName = (THEME_CHOICES.find(([key]) => key === active) || THEME_CHOICES[0])[2];
  const chips = THEME_CHOICES.map(([key, label]) => `
            <button class="theme-chip" type="button" role="radio" data-theme-key="${key}" aria-checked="${key === active ? "true" : "false"}" onclick="setTheme('${key}')">
              <span class="theme-sw theme-sw-${key}" aria-hidden="true"></span><span>${label}</span>
            </button>`).join("");
  return `
        <div class="sys-card theme-card" id="sysThemeCard">
          <div class="sys-card-h"><span>Appearance</span><span class="theme-active-name" id="themeActiveName">${activeName}</span></div>
          <div class="theme-chips" role="radiogroup" aria-label="Theme">${chips}
          </div>${renderAppIconPickerHtml()}
        </div>`;
}
function setTheme(value) {
  const choice = THEME_CHOICES.find(([key]) => key === value) || THEME_CHOICES[0];
  const key = choice[0];
  if (typeof applySteerTheme === "function") applySteerTheme(key);
  try {
    if (key === "classic") localStorage.removeItem("steer_theme_v1");
    else localStorage.setItem("steer_theme_v1", key);
  } catch (_) {}
  document.querySelectorAll(".theme-chip").forEach(btn => {
    btn.setAttribute("aria-checked", btn.getAttribute("data-theme-key") === key ? "true" : "false");
  });
  const name = document.getElementById("themeActiveName");
  if (name) name.textContent = choice[2];
  triggerHaptic();
}

function closeSystemPage() {
  viewEpoch++;
  userChangedView = true;
  _hideSystemPage(true);
  _syncBodyOverflow();
}

function rerenderSystemTeamCatchup(owner) {
  const slot = document.querySelector(`.sys-team-catchup[data-catchup-owner="${CSS.escape(String(owner || ""))}"]`);
  if (slot) slot.innerHTML = catchupButtonHtml(owner);
}
