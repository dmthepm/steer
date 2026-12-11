// Live > Teams Current Focus rows (Pipeline Rail: DONE -> NOW -> NEXT) and tap-to-open Live Focus Sheet.
// Reads the live projection in data.focus[owner] and data.steer_counts[owner].
// All user/file strings pass through esc(). Slot caps live strictly inside the tap sheet, never on team rows.

const FOCUS_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
let focusSheetSwipe = null;
let focusReturnEl = null;

function focusForTeam(owner, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  return window.SteerCore.focusForTeam(owner, data);
}

function steerCountForTeam(owner, team = null, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const key = String(owner || "");
  if (data && data.steer_counts && typeof data.steer_counts === "object" && Object.hasOwn(data.steer_counts, key)) {
    const n = Number(data.steer_counts[key]);
    if (Number.isFinite(n) && n >= 0) return Math.floor(n);
  }
  if (typeof state !== "undefined" && state && Array.isArray(state.items)) {
    return state.items.filter(it => it && it.owner === key && it.status === "open").length;
  }
  if (team && team.pulse && typeof team.pulse.active_count === "number" && Number.isFinite(team.pulse.active_count)) {
    return Math.max(0, Math.floor(team.pulse.active_count));
  }
  return 0;
}

function focusStallHtml(f) {
  const reason = f.stall_reason || window.SteerCore.DEFAULT_STALL_REASON;
  return `<div class="pipe-stall-banner"><span class="pipe-stall-tag">STALLED</span> · ${esc(reason)}</div>`;
}

function focusPipelineHtml(f) {
  const doneN = f.shipped.length;
  const nowN = f.running.length;
  const nextN = f.queued.length;
  const mode = window.SteerCore.focusPipelineState(f);

  if (nowN > 0) {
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
      + `<div class="pipe-legend">${lbls.join("")}</div>${lastHtml}`
      + (mode === "stalled" ? focusStallHtml(f) : "");
  }

  if (mode === "stalled") {
    return `<div class="pipe-rail is-stalled" aria-hidden="true">`
      + `<span class="pipe-seg is-now-empty"></span>`
      + `<span class="pipe-seg is-waiting"></span>`
      + `</div>`
      + `<div class="pipe-legend is-stalled">`
      + `<span class="pipe-lbl is-now-empty"><b>0</b> NOW</span>`
      + `<span class="pipe-lbl is-waiting"><b>${nextN}</b> WAITING</span>`
      + `</div>`
      + focusStallHtml(f);
  }

  return `<div class="pipe-clear-rule" aria-hidden="true"></div>`
    + `<div class="pipe-clear-line"><strong>ALL CLEAR</strong> · 0 now · 0 next</div>`;
}

// Project rows: a workspace's own collector publishes them (steer focus projects); the server projects them into
// data.focus[owner].projects with per-section freshness. A stale or unreadable feed reads "stale", never zero.
const PROJECT_LINK_RE = /^https:\/\/[A-Za-z0-9.-]+(?::\d+)?(?:[/?#][^\s"'<>]*)?$/;
const PROJECT_ROW_ITEMS = 3;  // per section on the team row; the sheet lists every project
const PROJECT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function _projStr(v, max) { return typeof v === "string" ? v.trim().slice(0, max) : ""; }
function _projInt(v, lo, hi) { return Number.isInteger(v) && v >= lo && v <= hi ? v : null; }

function focusProjectsFor(owner, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const key = String(owner || "");
  if (!FOCUS_OWNER_RE.test(key) || !data) return null;
  let raw = data.focus && typeof data.focus === "object" && Object.hasOwn(data.focus, key) ? data.focus[key] : null;
  if (!raw && Array.isArray(data.pulse)) raw = (data.pulse.find(r => r && r.owner === key && r.focus) || {}).focus;
  const p = raw && typeof raw === "object" ? raw.projects : null;
  if (!p || typeof p !== "object") return null;
  const state = ["fresh", "stale", "unreadable"].includes(p.state) ? p.state : "unreadable";
  const fresh = state === "fresh";
  const rows = (Array.isArray(p.rows) ? p.rows : []).slice(0, 12).filter(r => r && _projStr(r.name, 60)).map(r => {
    const row = { id: _projStr(r.id, 40), name: _projStr(r.name, 60), link: PROJECT_LINK_RE.test(r.link || "") ? r.link : "",
      unknown: Array.isArray(r.unknown) ? r.unknown.filter(x => ["today", "next", "blocked"].includes(x)) : [] };
    if (fresh && r.today && typeof r.today === "object") {
      const merged = _projInt(r.today.merged, 0, 999);
      const proven = _projInt(r.today.proven, 0, 999);
      if (merged !== null && proven !== null) row.today = { merged, proven };
    }
    if (fresh && r.next && typeof r.next === "object" && _projStr(r.next.name, 80)) {
      row.next = { name: _projStr(r.next.name, 80), date: /^\d{4}-\d{2}-\d{2}$/.test(r.next.date || "") ? r.next.date : "",
        percent: _projInt(r.next.percent, 0, 100), overdue: r.next.overdue === true };
    }
    row.blockers = fresh && Array.isArray(r.blockers) ? r.blockers.slice(0, 20).filter(b => b && _projStr(b.title, 80)).map(b => ({
      id: _projStr(b.id, 40), title: _projStr(b.title, 80), owner: _projStr(b.owner, 40), state: _projStr(b.state, 24),
      link: PROJECT_LINK_RE.test(b.link || "") ? b.link : "" })) : [];
    const total = _projInt(r.blockers_total, 0, 999);
    row.blockersTotal = fresh ? Math.max(total ?? 0, row.blockers.length) : 0;
    return row;
  });
  const now = (Array.isArray(p.now) ? p.now : []).slice(0, 20).filter(g => g && Number.isInteger(g.count) && g.count > 0
    && ["project", "other", "standing", "untracked"].includes(g.group)).map(g => ({
    group: g.group, name: _projStr(g.name, 60) || g.group, count: g.count,
    tickets: Array.isArray(g.tickets) ? g.tickets.slice(0, 20).map(t => _projStr(t, 24)).filter(Boolean) : [] }));
  const age = Number.isInteger(p.age_seconds) && p.age_seconds >= 0 ? p.age_seconds : null;
  const unknown = Array.isArray(p.unknown) ? p.unknown.filter(x => ["today", "next", "blocked"].includes(x)) : [];
  return { state, rows, now, age, unknown, source: _projStr(p.source, 40), prioritySet: p.priority_set === true };
}

function _projAge(sec) {
  if (sec === null) return "";
  const m = Math.floor(sec / 60);
  return m < 1 ? "just now" : m < 60 ? `${m}m ago` : m < 1440 ? `${Math.floor(m / 60)}h ago` : `${Math.floor(m / 1440)}d ago`;
}

function _projDate(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
  return m ? `${PROJECT_MONTHS[Number(m[2]) - 1] || m[2]} ${Number(m[3])}` : "";
}

// "" when the section has facts; otherwise the word it shows instead of numbers.
function _projGap(p, section) {
  if (p.state !== "fresh") return "stale";
  return p.unknown.includes(section) ? "unknown" : "";
}

function _projUnknown(r, key) { return r.unknown.includes(key); }

// One section per rail line: { key, label, gap, items, empty, tag }. gap is "stale" / "unknown" when the
// section has no facts to show; items never invent a zero for a project the collector could not read.
function projectSections(p, steerN) {
  const asOf = p.age !== null ? `as of ${_projAge(p.age)}` : "as of unknown";
  const today = p.rows.map(r => ({ name: r.name, link: r.link, unknown: _projUnknown(r, "today"),
    text: _projUnknown(r, "today") ? "unknown" : (r.today ? `${r.today.merged} merged · ${r.today.proven} proven` : "not reported") }));
  const next = p.rows.filter(r => r.next || _projUnknown(r, "next")).map(r => ({ name: r.name, link: r.link,
    unknown: !r.next, overdue: !!(r.next && r.next.overdue),
    text: r.next ? [r.next.name, _projDate(r.next.date), r.next.percent !== null ? `${r.next.percent}%` : ""].filter(Boolean).join(" · ") : "unknown" }));
  const blocked = p.rows.flatMap(r => _projUnknown(r, "blocked")
    ? [{ name: r.name, text: "unknown", unknown: true }]
    : r.blockers.map(b => ({ name: r.name, text: b.title, link: b.link, sub: [b.id, b.state, b.owner].filter(Boolean).join(" · ") })));
  const now = p.now.map(g => ({ name: g.name, text: String(g.count), kind: g.group, sub: g.tickets.join(", ") }));
  return [
    { key: "today", label: "TODAY", gap: _projGap(p, "today"), items: today, empty: "no projects", tag: asOf },
    { key: "now", label: "NOW", gap: "", items: now, empty: "nothing running", tag: "live" },
    { key: "next", label: "NEXT", gap: _projGap(p, "next"), items: next, empty: "no milestones", tag: asOf },
    { key: "blocked", label: "BLOCKED / ON YOU", gap: _projGap(p, "blocked"), items: blocked, empty: "none blocked", tag: asOf,
      blockers: p.rows.reduce((n, r) => n + (_projUnknown(r, "blocked") ? 0 : r.blockersTotal), 0),
      partial: blocked.some(it => it.unknown), steerN },
  ];
}

function _projSummary(s) {
  if (s.key === "blocked") return `${s.gap || `${s.blockers}${s.partial ? "+?" : ""} blocked`} · ${s.steerN} on you`;
  if (s.gap) return s.gap;
  if (!s.items.length) return s.empty;
  return s.items.map(it => `${it.name}${s.key === "next" ? ":" : ""} ${it.text}${it.overdue ? " (overdue)" : ""}`).join(" · ");
}

function projectRailHtml(f, p, steerN) {
  const lines = projectSections(p, steerN).map(s => {
    const val = s.gap || !s.items.length || s.key === "blocked"
      ? esc(_projSummary(s))
      : s.items.slice(0, s.key === "now" ? 20 : PROJECT_ROW_ITEMS).map(it => `<span class="prail-item${it.kind === "untracked" ? " is-untracked" : ""}${it.unknown ? " is-unknown" : ""}">`
        + `${esc(it.name)}${s.key === "next" ? ":" : ""} <b>${esc(it.text)}</b>`
        + `${it.overdue ? ` <b class="prail-overdue">overdue</b>` : ""}</span>`).join("")
        + (s.key !== "now" && s.items.length > PROJECT_ROW_ITEMS ? `<span class="prail-more">+${s.items.length - PROJECT_ROW_ITEMS} more</span>` : "");
    // The as-of sits under its label so the facts keep the row's width ("12m ago", "live", "unknown").
    return `<div class="prail-line is-${s.key}${s.gap ? ` is-${s.gap}` : ""}"><span class="prail-k">${s.label}`
      + `<span class="prail-asof">${esc(s.tag.replace(/^as of /, ""))}</span></span><span class="prail-v">${val}</span></div>`;
  });
  return `<div class="prail" aria-hidden="true">${lines.join("")}</div>`;
}

function _projLink(text, link) {
  return link ? `<a class="fsh-proj-link" href="${esc(link)}" target="_blank" rel="noopener noreferrer">${esc(text)}</a>` : esc(text);
}

function projectSheetHtml(f, p, steerN) {
  const setAge = window.SteerCore.focusSetAgeText(f);
  const out = [`<div class="fsh-sec"><div class="fsh-sec-h">PRIORITY${p.prioritySet && setAge ? ` · ${esc(setAge)}` : ""}</div>`
    + `<div class="fsh-proj-pri${f.stale || !p.prioritySet ? " is-stale" : ""}">${p.prioritySet ? esc(f.headline) : "Not set"}</div></div>`];
  for (const s of projectSections(p, steerN)) {
    const head = `<div class="fsh-sec-h">${s.label} · ${esc(s.tag)}</div>`;
    const onYou = s.key === "blocked"
      ? `<div class="fsh-proj-row"><span class="fsh-proj-name">Waiting on you</span><span class="fsh-proj-val">${s.steerN}</span></div>` : "";
    if (s.gap) {
      const why = s.gap === "unknown" ? "The collector could not read this; it is unknown, not zero."
        : (p.state === "unreadable" ? "Stale: the project rows could not be read. Counts are hidden, not zero."
          : `Stale: the last rows are ${esc(_projAge(p.age))}. Counts are hidden, not zero.`);
      out.push(`<div class="fsh-sec">${head}<div class="fsh-empty is-${s.gap}">${why}</div>${onYou ? `<div class="fsh-list">${onYou}</div>` : ""}</div>`);
      continue;
    }
    const rows = s.items.map(it => {
      const blockerRow = s.key === "blocked" && !it.unknown;
      const lead = blockerRow ? _projLink(it.text, it.link) : _projLink(it.name, it.link);
      const val = blockerRow ? esc(it.name) : esc(it.text);
      return `<div class="fsh-proj-row${it.kind === "untracked" ? " is-untracked" : ""}${it.unknown ? " is-unknown" : ""}">`
        + `<span class="fsh-proj-name">${lead}${it.sub ? `<span class="fsh-proj-sub">${esc(it.sub)}</span>` : ""}</span>`
        + `<span class="fsh-proj-val">${val}${it.overdue ? ` <b class="prail-overdue">overdue</b>` : ""}</span></div>`;
    }).join("");
    const listed = s.key === "blocked" ? s.items.filter(it => !it.unknown).length : 0;
    const more = s.key === "blocked" && s.blockers > listed
      ? `<div class="fsh-proj-row"><span class="fsh-proj-name">${s.blockers - listed} more not listed</span><span class="fsh-proj-val"></span></div>` : "";
    const empty = rows ? "" : `<div class="fsh-empty">${esc(s.empty[0].toUpperCase() + s.empty.slice(1))}.</div>`;
    out.push(`<div class="fsh-sec">${head}${empty}${rows || onYou ? `<div class="fsh-list">${rows}${more}${onYou}</div>` : ""}</div>`);
  }
  if (p.source) out.push(`<div class="fsh-proj-src">Rows from ${esc(p.source)}</div>`);
  return out.join("");
}

function focusTeamRowHtml(team, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const f = focusForTeam(team.owner, data);
  if (!f) return "";
  const steerN = steerCountForTeam(team.owner, team, data);
  const proj = focusProjectsFor(team.owner, data);
  const mode = proj ? (f.stall_reason ? "stalled" : (f.running.length ? "running" : "clear")) : window.SteerCore.focusPipelineState(f);
  const nameHtml = team.isSystem && typeof ownerChipHtml === "function"
    ? ownerChipHtml(team.owner, "focus-team-name", team.teamName)
    : `<span class="focus-team-name">${esc(team.teamName)}</span>`;
  const forYouHtml = steerN > 0
    ? `<span class="focus-for-you"><span class="focus-dot" aria-hidden="true"></span>${steerN} for you</span>`
    : "";
  const stateSummary = proj
    ? projectSections(proj, steerN).map(sec => `${sec.label.toLowerCase()}: ${_projSummary(sec)}`).join(". ")
    : mode === "running"
    ? `${f.shipped.length} done, ${f.running.length} now, ${f.queued.length} next`
    : (mode === "stalled"
      ? `stalled, ${f.running.length} now, ${f.queued.length} next`
      : "all clear, 0 now, 0 next");
  const setAge = window.SteerCore.focusSetAgeText(f);
  const setAgeHtml = setAge ? `<span class="focus-set-age">${esc(setAge)}</span>` : "";
  const aria = `${team.teamName}: ${proj && !proj.prioritySet ? "priority not set" : f.headline}${setAge ? ` (${setAge})` : ""}. ${stateSummary}${steerN > 0 ? `. ${steerN} for you` : ""}`;
  return `<div class="team-row is-focus is-${mode}${team.isSystem ? " is-system" : ""}" id="sys-team-${esc(team.owner)}" data-team="${esc(team.owner)}" data-focus-state="${mode}">`
    + `<button class="team-focus-btn" type="button" data-focus-owner="${esc(team.owner)}" aria-label="${esc(aria)}">`
    + `<div class="focus-row-top">${nameHtml}${setAgeHtml}${forYouHtml}</div>`
    + (proj
      ? `<div class="focus-headline${f.stale || !proj.prioritySet ? " is-stale" : ""}">${proj.prioritySet ? esc(f.headline) : "Priority not set"}</div>`
        + projectRailHtml(f, proj, steerN)
      : `<div class="focus-headline${f.stale ? " is-stale" : ""}">${esc(f.headline)}</div>` + focusPipelineHtml(f))
    + `</button>${typeof teamWaitingHtml === "function" ? teamWaitingHtml(team.pulse) : ""}</div>`;
}

function _focusTeamLabel(owner) {
  if (typeof ownerName === "function") return ownerName(owner);
  const ws = (typeof WORKSPACE_LIST !== "undefined" && Array.isArray(WORKSPACE_LIST))
    ? WORKSPACE_LIST.find(w => w && w.id === owner)
    : null;
  return (ws && ws.label) ? String(ws.label) : (owner ? owner[0].toUpperCase() + owner.slice(1) : "Team");
}

function renderFocusSheetHtml(owner, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const f = focusForTeam(owner, data);
  if (!f) return "";
  const label = _focusTeamLabel(f.owner);
  const steerN = steerCountForTeam(f.owner, null, data);
  const proj = focusProjectsFor(f.owner, data);
  const runN = f.running.length;
  const mode = window.SteerCore.focusPipelineState(f);
  const capPart = f.jobs_cap !== null ? ` (cap ${f.jobs_cap})` : "";
  const runPart = runN > 0
    ? `${runN} running${capPart}`
    : (mode === "stalled" ? `Stalled${capPart}` : `All clear${capPart}`);
  const setAge = window.SteerCore.focusSetAgeText(f);
  const metaLine = `${runPart} · ${steerN} waiting on you${setAge ? ` · focus ${setAge}` : ""}`;

  const runningHtml = runN > 0
    ? `<div class="fsh-sec"><div class="fsh-sec-h">RUNNING NOW (${runN})</div><div class="fsh-list">`
      + f.running.map((r, i) => `<div class="fsh-run-row">`
        + `<span class="fsh-idx">#${i + 1}</span>`
        + `<span class="fsh-pulse-dot" aria-hidden="true"></span>`
        + `<span class="fsh-run-title">${esc(r.title)}</span>`
        + (r.elapsed ? `<span class="fsh-elapsed">${esc(r.elapsed)}</span>` : "")
        + (r.app ? providerMarkHtml(r, { live: true }) : (r.model ? `<span class="fsh-model">${esc(r.model)}</span>` : ""))
        + `</div>`).join("")
      + `</div></div>`
    : `<div class="fsh-sec"><div class="fsh-sec-h">RUNNING NOW (0)</div>`
      + (mode === "clear" ? `<div class="fsh-empty">No autonomous jobs running right now.</div>` : "")
      + `</div>`;

  const queuedHtml = f.queued.length
    ? `<div class="fsh-sec"><div class="fsh-sec-h">QUEUED NEXT (${f.queued.length})</div><div class="fsh-chips">`
      + f.queued.map(q => `<span class="fsh-chip">${esc(q.title)}${q.age ? ` · ${esc(q.age)}` : ""}</span>`).join("")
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
    + `<h2 class="fsh-title${f.stale ? " is-stale" : ""}" id="focusSheetTitle">${esc(label)}${proj && !proj.prioritySet ? "" : ` · ${esc(f.headline)}`}</h2>`
    + `<button class="mix-close-x" type="button" aria-label="Close" data-focus-close>×</button>`
    + `</div><div class="fsh-meta">${esc(metaLine)}</div></div>`
    + `<div class="fsh-body">${mode === "stalled" ? focusStallHtml(f) : ""}${proj ? projectSheetHtml(f, proj, steerN) : runningHtml + queuedHtml + shippedHtml}</div>`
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
  if (!focusSheetSwipe && panel) {
    focusSheetSwipe = bindSheetSwipeDown(panel, {
      backdrop: sheet.querySelector(".bal-backdrop"),
      isOpen: () => !sheet.hidden,
      canStart: ev => ev.target?.closest?.(".set-grabber") || body.scrollTop <= 0,
      onDismiss: closeFocusSheet,
    });
  }
  focusSheetSwipe?.reset();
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
  focusSheetSwipe?.reset();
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
      const own = String(steerBtn.dataset.focusSteer || "");
      closeFocusSheet({ restoreFocus: false });
      if (FOCUS_OWNER_RE.test(own) && typeof openContextComposer === "function") {
        openContextComposer({ kind: "team", id: own }, { owner: own, label: _focusTeamLabel(own) });
      }
      return;
    }
    const cuBtn = t.closest("[data-focus-catchup]");
    if (cuBtn) {
      ev.preventDefault();
      const own = String(cuBtn.dataset.focusCatchup || "");
      closeFocusSheet({ restoreFocus: false });
      if (FOCUS_OWNER_RE.test(own) && typeof requestWorkspaceCatchup === "function") {
        requestWorkspaceCatchup(ev, own);
      }
    }
  });
}
