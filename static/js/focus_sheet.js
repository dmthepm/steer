// Live > Teams Current Focus rows (Pipeline Rail: DONE -> NOW -> NEXT) and tap-to-open Live Focus Sheet.
// Reads server-sanitized data.focus[owner] (from focus.json or --demo) + data.steer_counts[owner].
// All user/file strings pass through esc(). Slot caps live strictly inside the tap sheet, never on team rows.

const FOCUS_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const DEFAULT_STALL_REASON = "paused or waiting — nothing running";
let activeFocusOwner = "";
let focusReturnEl = null;

function focusForTeam(owner, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const key = String(owner || "").trim().toLowerCase();
  if (!FOCUS_OWNER_RE.test(key)) return null;
  let raw = data && data.focus && typeof data.focus === "object" && Object.hasOwn(data.focus, key) ? data.focus[key] : null;
  if (!raw && data && Array.isArray(data.pulse)) {
    const p = data.pulse.find(r => r && String(r.owner || "").toLowerCase() === key && r.focus);
    if (p) raw = p.focus;
  }
  if (!raw || typeof raw !== "object") return null;
  const headline = String(raw.headline || "").trim();
  if (!headline) return null;
  const running = Array.isArray(raw.running)
    ? raw.running.filter(r => r && typeof r === "object" && String(r.title || "").trim()).slice(0, 10)
    : [];
  const queued = Array.isArray(raw.queued)
    ? raw.queued.filter(q => q && typeof q === "object" && String(q.title || "").trim()).slice(0, 20)
    : [];
  const shipped = Array.isArray(raw.shipped)
    ? raw.shipped.filter(s => s && typeof s === "object" && String(s.title || "").trim()).slice(0, 10)
    : [];
  const pct = typeof raw.progress_pct === "number" && Number.isFinite(raw.progress_pct)
    ? Math.max(0, Math.min(100, Math.round(raw.progress_pct)))
    : null;
  const cap = typeof raw.jobs_cap === "number" && Number.isInteger(raw.jobs_cap) && raw.jobs_cap >= 1 && raw.jobs_cap <= 64
    ? raw.jobs_cap
    : null;
  return {
    owner: key,
    headline,
    summary: String(raw.summary || "").trim(),
    stall_reason: String(raw.stall_reason || "").trim(),
    progress_pct: pct,
    jobs_cap: cap,
    running,
    queued,
    shipped,
    updated_at: String(raw.updated_at || "").trim(),
  };
}

function steerCountForTeam(owner, team = null, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const key = String(owner || "").trim().toLowerCase();
  if (data && data.steer_counts && typeof data.steer_counts === "object" && Object.hasOwn(data.steer_counts, key)) {
    const n = Number(data.steer_counts[key]);
    if (Number.isFinite(n) && n >= 0) return Math.floor(n);
  }
  if (typeof state !== "undefined" && state && Array.isArray(state.items)) {
    return state.items.filter(it => it && String(it.owner || "").toLowerCase() === key && it.status === "open").length;
  }
  if (team && team.pulse && typeof team.pulse.active_count === "number" && Number.isFinite(team.pulse.active_count)) {
    return Math.max(0, Math.floor(team.pulse.active_count));
  }
  return 0;
}

function focusPipelineState(f) {
  if (!f) return "clear";
  if (f.running.length > 0) return "running";
  if (f.queued.length > 0) return "stalled";
  return "clear";
}

function focusPipelineHtml(f) {
  const doneN = f.shipped.length;
  const nowN = f.running.length;
  const nextN = f.queued.length;
  const mode = focusPipelineState(f);

  if (mode === "running") {
    const segs = [];
    const lbls = [];
    if (doneN > 0) {
      segs.push(`<span class="pipe-seg is-done" style="flex:${doneN} 1 0"></span>`);
      lbls.push(`<span class="pipe-lbl is-done" style="flex:${doneN} 0 auto"><b>${doneN}</b> DONE</span>`);
    }
    segs.push(`<span class="pipe-seg is-now" style="flex:${nowN} 1 0"></span>`);
    lbls.push(`<span class="pipe-lbl is-now" style="flex:${nowN} 0 auto"><b>${nowN}</b> NOW</span>`);
    if (nextN > 0) {
      segs.push(`<span class="pipe-seg is-next" style="flex:${nextN} 1 0"></span>`);
      lbls.push(`<span class="pipe-lbl is-next" style="flex:${nextN} 0 auto"><b>${nextN}</b> NEXT</span>`);
    }
    const lastAge = doneN > 0 && f.shipped[0].age ? String(f.shipped[0].age).trim() : "";
    const lastHtml = lastAge ? `<div class="pipe-last">last ${esc(lastAge)}</div>` : "";
    return `<div class="pipe-rail is-running" aria-hidden="true">${segs.join("")}</div>`
      + `<div class="pipe-legend">${lbls.join("")}</div>${lastHtml}`;
  }

  if (mode === "stalled") {
    const reason = f.stall_reason || DEFAULT_STALL_REASON;
    return `<div class="pipe-rail is-stalled" aria-hidden="true">`
      + `<span class="pipe-seg is-now-empty"></span>`
      + `<span class="pipe-seg is-waiting"></span>`
      + `</div>`
      + `<div class="pipe-legend is-stalled">`
      + `<span class="pipe-lbl is-now-empty"><b>0</b> NOW</span>`
      + `<span class="pipe-lbl is-waiting"><b>${nextN}</b> WAITING</span>`
      + `</div>`
      + `<div class="pipe-stall-banner"><span class="pipe-stall-tag">STALLED</span> · ${esc(reason)}</div>`;
  }

  return `<div class="pipe-clear-rule" aria-hidden="true"></div>`
    + `<div class="pipe-clear-line"><strong>ALL CLEAR</strong> · 0 now · 0 next</div>`;
}

function focusTeamRowHtml(team, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const f = focusForTeam(team.owner, data);
  if (!f) return "";
  const steerN = steerCountForTeam(team.owner, team, data);
  const mode = focusPipelineState(f);
  const nameHtml = team.isSystem && typeof ownerChipHtml === "function"
    ? ownerChipHtml(team.owner, "focus-team-name", team.teamName)
    : `<span class="focus-team-name">${esc(team.teamName)}</span>`;
  const forYouHtml = steerN > 0
    ? `<span class="focus-for-you"><span class="focus-dot" aria-hidden="true"></span>${steerN} for you</span>`
    : "";
  const stateSummary = mode === "running"
    ? `${f.shipped.length} done, ${f.running.length} now, ${f.queued.length} next`
    : (mode === "stalled"
      ? `stalled, 0 now, ${f.queued.length} waiting`
      : "all clear, 0 now, 0 next");
  const aria = `${team.teamName}: ${f.headline}. ${stateSummary}${steerN > 0 ? `. ${steerN} for you` : ""}`;
  return `<div class="team-row is-focus is-${mode}${team.isSystem ? " is-system" : ""}" id="sys-team-${esc(team.owner)}" data-team="${esc(team.owner)}" data-focus-state="${mode}">`
    + `<button class="team-focus-btn" type="button" data-focus-owner="${esc(team.owner)}" aria-label="${esc(aria)}">`
    + `<div class="focus-row-top">${nameHtml}${forYouHtml}</div>`
    + `<div class="focus-headline">${esc(f.headline)}</div>`
    + focusPipelineHtml(f)
    + `</button></div>`;
}

function _focusTeamLabel(owner) {
  if (typeof ownerName === "function") return ownerName(owner);
  const ws = (typeof WORKSPACE_LIST !== "undefined" && Array.isArray(WORKSPACE_LIST))
    ? WORKSPACE_LIST.find(w => w && String(w.id || "").toLowerCase() === owner)
    : null;
  return (ws && ws.label) ? String(ws.label) : (owner ? owner[0].toUpperCase() + owner.slice(1) : "Team");
}

function renderFocusSheetHtml(owner, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const f = focusForTeam(owner, data);
  if (!f) return "";
  const label = _focusTeamLabel(f.owner);
  const steerN = steerCountForTeam(f.owner, null, data);
  const runN = f.running.length;
  const mode = focusPipelineState(f);
  const capPart = f.jobs_cap !== null ? ` (cap ${f.jobs_cap})` : "";
  const runPart = mode === "running"
    ? `${runN} running${capPart}`
    : (mode === "stalled" ? `Stalled${capPart}` : `All clear${capPart}`);
  const metaLine = `${runPart} · ${steerN} waiting on you`;

  const runningHtml = runN > 0
    ? `<div class="fsh-sec"><div class="fsh-sec-h">RUNNING NOW (${runN})</div><div class="fsh-list">`
      + f.running.map((r, i) => `<div class="fsh-run-row">`
        + `<span class="fsh-idx">#${i + 1}</span>`
        + `<span class="fsh-pulse-dot" aria-hidden="true"></span>`
        + `<span class="fsh-run-title">${esc(r.title)}</span>`
        + (r.elapsed ? `<span class="fsh-elapsed">${esc(r.elapsed)}</span>` : "")
        + (r.model ? `<span class="fsh-model">${esc(r.model)}</span>` : "")
        + `</div>`).join("")
      + `</div></div>`
    : (mode === "stalled"
      ? `<div class="fsh-sec"><div class="fsh-sec-h">RUNNING NOW (0)</div>`
        + `<div class="pipe-stall-banner"><span class="pipe-stall-tag">STALLED</span> · ${esc(f.stall_reason || DEFAULT_STALL_REASON)}</div></div>`
      : `<div class="fsh-sec"><div class="fsh-sec-h">RUNNING NOW (0)</div><div class="fsh-empty">No autonomous jobs running right now.</div></div>`);

  const queuedHtml = f.queued.length
    ? `<div class="fsh-sec"><div class="fsh-sec-h">QUEUED NEXT (${f.queued.length})</div><div class="fsh-chips">`
      + f.queued.map(q => `<span class="fsh-chip">${esc(q.title)}</span>`).join("")
      + `</div></div>`
    : "";

  const shippedHtml = f.shipped.length
    ? `<div class="fsh-sec"><div class="fsh-sec-h">SHIPPED TODAY (${f.shipped.length})</div><div class="fsh-list">`
      + f.shipped.map(s => `<div class="fsh-ship-row">`
        + `<span class="fsh-check" aria-hidden="true">✓</span>`
        + `<span class="fsh-ship-title">${esc(s.title)}</span>`
        + (s.age ? `<span class="fsh-age">${esc(s.age)}</span>` : "")
        + `</div>`).join("")
      + `</div></div>`
    : "";

  return `<div class="fsh-head-wrap"><div class="fsh-head">`
    + `<h2 class="fsh-title" id="focusSheetTitle">${esc(label)} · ${esc(f.headline)}</h2>`
    + `<div class="fsh-head-right"><span class="fsh-live-pill">live · 0 tok</span>`
    + `<button class="mix-close-x" type="button" aria-label="Close" data-focus-close>×</button></div>`
    + `</div><div class="fsh-meta">${esc(metaLine)}</div></div>`
    + `<div class="fsh-body">${runningHtml}${queuedHtml}${shippedHtml}</div>`
    + `<div class="fsh-foot">`
    + `<button class="fsh-btn-primary" type="button" data-focus-steer="${esc(f.owner)}">Steer ${esc(label)}</button>`
    + `<button class="fsh-btn-ghost" type="button" data-focus-catchup="${esc(f.owner)}">Deep Catch Me Up ›</button>`
    + `</div>`;
}

function openFocusSheet(owner, triggerEl = null) {
  const sheet = document.getElementById("focusSheet");
  const panel = document.getElementById("focusSheetPanel");
  const body = document.getElementById("focusSheetContent");
  if (!sheet || !body) return false;
  const html = renderFocusSheetHtml(owner);
  if (!html) return false;
  activeFocusOwner = String(owner || "").trim().toLowerCase();
  focusReturnEl = triggerEl || document.activeElement || null;
  body.innerHTML = html;
  sheet.hidden = false;
  sheet.setAttribute("aria-hidden", "false");
  if (typeof triggerHaptic === "function") triggerHaptic();
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  if (panel && typeof panel.focus === "function") {
    try { panel.focus({ preventScroll: true }); } catch (_) {}
  }
  return true;
}

function closeFocusSheet({ restoreFocus = true } = {}) {
  const sheet = document.getElementById("focusSheet");
  if (!sheet || sheet.hidden) return;
  sheet.hidden = true;
  sheet.setAttribute("aria-hidden", "true");
  activeFocusOwner = "";
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  const ret = focusReturnEl;
  focusReturnEl = null;
  if (restoreFocus && ret && ret.isConnected && typeof ret.focus === "function") {
    try { ret.focus({ preventScroll: true }); } catch (_) {}
  }
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("click", ev => {
    const t = ev.target && typeof ev.target.closest === "function" ? ev.target : null;
    if (!t) return;
    const openBtn = t.closest("[data-focus-owner]");
    if (openBtn) {
      ev.preventDefault();
      openFocusSheet(openBtn.dataset.focusOwner, openBtn);
      return;
    }
    if (t.closest("[data-focus-close]")) {
      ev.preventDefault();
      closeFocusSheet();
      return;
    }
    const steerBtn = t.closest("[data-focus-steer]");
    if (steerBtn) {
      ev.preventDefault();
      const own = String(steerBtn.dataset.focusSteer || "").trim().toLowerCase();
      closeFocusSheet({ restoreFocus: false });
      if (FOCUS_OWNER_RE.test(own) && typeof openContextComposer === "function") {
        openContextComposer({ kind: "team", id: own }, { owner: own, label: _focusTeamLabel(own) });
      }
      return;
    }
    const cuBtn = t.closest("[data-focus-catchup]");
    if (cuBtn) {
      ev.preventDefault();
      const own = String(cuBtn.dataset.focusCatchup || "").trim().toLowerCase();
      closeFocusSheet({ restoreFocus: false });
      if (FOCUS_OWNER_RE.test(own) && typeof requestWorkspaceCatchup === "function") {
        requestWorkspaceCatchup(ev, own);
      }
    }
  });
}
