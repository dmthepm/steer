// Live > Teams: one four-line card for every team (name · priority · Pipeline Rail · one keyed line) and the
// tap-to-open Live Focus Sheet. Reads data.focus[owner] (and its project feed), data.steer_counts[owner] and the
// team's roles. All user/file strings pass through esc(). Slot caps and per-project detail live in the sheet only.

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

// Project rows live in focus_projects.js; without it (or without a feed) the rail is the classic pipeline.
function _focusProjects(owner, data) { return typeof focusProjectsFor === "function" ? focusProjectsFor(owner, data) : null; }

// A priority is set only by hand (it carries an age, or reads stale); "Live work", "Owed work" and "Projects"
// are derived placeholders and read "No priority set".
function focusPrioritySet(f, proj) {
  return Boolean(f) && (proj ? proj.prioritySet : (f.set_age_seconds !== null || f.stale));
}

function focusStallHtml(f) {
  const reason = f.stall_reason || window.SteerCore.DEFAULT_STALL_REASON;
  return `<div class="pipe-stall-banner"><span class="pipe-stall-tag">STALLED</span> · ${esc(reason)}</div>`;
}

// What is running: the focus's verified live rows, or with no focus the team's working roles. Card and sheet share it.
function _focusRunning(f, team) {
  if (f) return f.running;
  return ((team && team.live) || []).filter(a => /^working$/i.test(String(a.state || "")))
    .map(a => ({ title: String(a.display_label || a.name || "Agent") }));
}

// The team tile's own reading (core teamTileModel over the same fleet counts and Pulse row), so the card never
// derives a second status of its own. A silent roster stub carries no tile and is computed here.
function _focusTile(team) {
  if (!team || !team.owner) return null;
  return team.tile && team.tile.value !== undefined ? team.tile : window.SteerCore.teamTileModel(team);
}

// Work no role verifies: roles in the server's unknown state, or Pulse saying it moves with no working role seen.
// NOW is then "?" rather than a measured zero.
function _focusUnverified(team) {
  return [...((team && team.live) || []), ...((team && team.quiet) || [])].filter(a => /^unknown$/i.test(String(a.state || "unknown"))).length;
}

// Pulse's ready queue (biz.queue_ready): work waiting to start, shown as NEXT on a card with no focus.
function _focusQueued(team) {
  const n = Number(team && team.pulse ? team.pulse.queue_ready : 0);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
}

// ALL CLEAR needs evidence, not silence: Pulse caught_up (a readable desk and an empty queue), or roles that
// reported and are every one measured idle or done. A quiet Pulse row with no roles is no observation at all.
function _focusAffirmedClear(team) {
  if (!team) return false;
  if (team.pulse && /^caught_up$/i.test(String(team.pulse.state || ""))) return true;
  const roles = [...(team.live || []), ...(team.quiet || [])];
  return roles.length > 0 && roles.every(a => /^(idle|done)$/i.test(String(a.state || "")));
}

function _focusNowUnknown(f, team, now) {
  if (f || now || !team) return false;
  const p = team.pulse || null;
  return Boolean(_focusUnverified(team) || (p && /^(moving|working)$/i.test(String(p.state || ""))));
}

// The rail's counts: { done, now, next, blocked, mode, incomplete }; done / next are { n, q (unknown), plus (lower
// bound) }. No feed: proof closes, live terminals, owed list. Feed: merged today, live terminals, open milestones and
// its measured blockers; a stale, unreadable or unknown section is "?" (drawn dashed), never zero. A team that has
// reported nothing at all is "nodata". "clear" is only ever a measured clear: nothing running, next, blocked or unknown.
function focusRailCounts(f, proj = null, team = null) {
  const now = _focusRunning(f, team).length;
  if (!f && !proj && !(team && (team.size || team.pulse))) {
    const q = { n: 0, q: true };
    return { done: q, now: 0, next: q, blocked: 0, mode: "nodata", incomplete: true };
  }
  if (!proj) {
    const nowQ = _focusNowUnknown(f, team, now);
    const mode = f ? window.SteerCore.focusPipelineState(f) : (now ? "running" : nowQ ? "rail" : "clear");
    return { done: { n: f ? f.shipped.length : 0 }, now, nowQ, next: { n: f ? f.queued.length : _focusQueued(team) }, blocked: 0, mode, incomplete: nowQ };
  }
  const blk = projectSections(proj, 0)[3];
  const fresh = proj.state === "fresh";
  const tKnown = proj.rows.filter(r => r.today && !r.unknown.includes("today"));
  const nKnown = proj.rows.filter(r => r.next && !r.unknown.includes("next"));
  const tUnk = tKnown.length < proj.rows.length;
  const nUnk = proj.rows.some(r => r.unknown.includes("next"));
  const merged = tKnown.reduce((s, r) => s + r.today.merged, 0);
  // Only what was read is counted: "3+" when some projects could not say, "?" when none could or the rest say zero.
  const done = !fresh || proj.unknown.includes("today") || (tUnk && !merged) ? { n: 0, q: true } : { n: merged, plus: tUnk };
  const next = !fresh || proj.unknown.includes("next") || (nUnk && !nKnown.length) ? { n: 0, q: true }
    : { n: nKnown.length, plus: nUnk };
  const blocked = !blk.gap && blk.measured ? blk.blockers : 0;
  const incomplete = done.q || done.plus || next.q || next.plus || Boolean(blk.gap) || blk.noData > 0;
  const mode = f && f.stall_reason ? "stalled" : now ? "running"
    : (!next.n && !blocked && !incomplete ? "clear" : "rail");
  return { done, now, next, blocked, mode, incomplete };
}

const _railN = c => (c.q ? "?" : `${c.n}${c.plus ? "+" : ""}`);

// One rail on every card, always DONE · NOW · NEXT. A zero or unknown segment is drawn dashed; a stalled team's
// NEXT is the hatched waiting segment and its banner sits under the rail. Labels share their segment's weight.
function focusPipelineHtml(f, c = focusRailCounts(f)) {
  const nowC = c.mode === "nodata" || c.nowQ ? { n: 0, q: true } : { n: c.now };
  const parts = [["done", c.done, "DONE"], ["now", nowC, "NOW"], ["next", c.next, "NEXT"]].map(([k, v, l]) => {
    const kind = v.q ? "unknown" : !v.n ? "empty" : (k === "next" && c.mode === "stalled" ? "waiting" : k);
    return { kind, w: v.q || !v.n ? 1 : v.n, txt: _railN(v), l };
  });
  const lbls = parts.map(p => `<span class="pipe-lbl is-${p.kind}" style="flex:${p.w} 0 auto"><b>${p.txt}</b> ${p.l}</span>`);
  if (c.blocked > 0) lbls.push(`<span class="pipe-lbl is-blocked"><b>${c.blocked}</b> BLOCKED</span>`);
  return `<div class="pipe-rail is-${c.mode}" aria-hidden="true">`
    + parts.map(p => `<span class="pipe-seg is-${p.kind}" style="flex:${p.w} 1 0"></span>`).join("") + `</div>`
    + `<div class="pipe-legend">${lbls.join("")}</div>` + (c.mode === "stalled" && f ? focusStallHtml(f) : "");
}

function _focusDate(iso) { return typeof _projDate === "function" ? _projDate(iso) : iso; }

// Line 4, worst first: an overdue milestone, blocked or down roles, stale project rows, else what is next.
// Returns { key, text, meta, tone } or null.
function focusKeyLine(f, proj, team) {
  const nexts = proj && !proj.unknown.includes("next") ? proj.rows.filter(r => r.next && !r.unknown.includes("next")) : [];
  const meta = r => [_focusDate(r.next.date), r.next.percent !== null ? `${r.next.percent}%` : ""].filter(Boolean).join(" · ");
  const late = nexts.find(r => r.next.overdue);
  if (late) return { key: "OVERDUE", text: `${late.name}: ${late.next.name}`, meta: meta(late), tone: "late" };
  const c = (team && team.counts) || {};
  const down = (c.offline || 0) + (c.shell || 0);
  const blocked = (c.blocked || 0) + (c.error || 0);
  if (down || blocked) {
    const of = `of ${team.size} role${team.size === 1 ? "" : "s"}`;
    const text = down ? `${down} ${of} down${blocked ? ` · ${blocked} blocked` : ""}` : `${blocked} ${of} blocked`;
    return { key: down ? "DOWN" : "BLOCKED", text, meta: "", tone: "alert" };
  }
  const status = _focusStatusLine(team);
  if (status) return status;
  if (proj && proj.state !== "fresh") {
    const age = proj.state === "stale" && proj.age !== null ? _projAge(proj.age).replace(/ ago$/, " old") : "";
    return { key: "STALE", text: age ? `project rows ${age}` : "project rows unreadable", meta: "", tone: "stale" };
  }
  if (proj) {
    const first = [...nexts].sort((a, b) => (a.next.date || "9999").localeCompare(b.next.date || "9999"))[0];
    return first ? { key: "NEXT", text: `${first.name}: ${first.next.name}`, meta: meta(first), tone: "" } : null;
  }
  const q = f && f.queued[0];
  return q ? { key: "NEXT", text: String(q.title), meta: String(q.code || q.age || ""), tone: "" } : null;
}

// What the team tile says beyond the role counts above: a down orchestrator, an alert, a stall, a wait with no card
// to show (a card pill already sits under the card and is said late), and unverified work. Tile tone decides; its
// value and subvalue are the words.
function _focusStatusLine(team) {
  const tile = _focusTile(team);
  if (!tile) return null;
  const words = [tile.value, tile.subvalue].filter(Boolean).join(" · ");
  if (tile.value === "Down") return { key: "DOWN", text: `orchestrator ${tile.subvalue || "down"}`, meta: "", tone: "alert" };
  // The tile reads a standby team as Quiet even beside an orchestrator_down flag; the card never calls that clear.
  if (team.pulse && team.pulse.orchestrator_down === true) return { key: "DOWN", text: "orchestrator down", meta: "", tone: "alert" };
  if ((tile.tone === "crit" || tile.tone === "warn") && !window.SteerCore.waitingPill(team.pulse)) {
    const named = { Waiting: "WAITING", Urgent: "URGENT", Watch: "WATCH", Breaker: "BREAKER" }[tile.value];
    const key = named || (/^\d/.test(tile.value) ? (/wait/i.test(String((team.pulse || {}).state || "")) ? "WAITING" : "ATTENTION") : tile.value.toUpperCase());
    return { key, text: words, meta: "", tone: "alert" };
  }
  const c = team.counts || {};
  const unv = _focusUnverified(team);
  if (unv) return { key: "UNKNOWN", text: `${unv} of ${team.size} role${team.size === 1 ? "" : "s"} unverified`, meta: "", tone: "stale" };
  if (_focusNowUnknown(null, team, Number(c.working) || 0)) return { key: "UNKNOWN", text: "Pulse says moving; no working role seen", meta: "", tone: "stale" };
  return null;
}

// Line 4 after the keyed facts: nothing reported, a project blocker (its title, else the measured total) with nothing
// next, what is running, a measured clear, or a partial read. ALL CLEAR is only ever said of a measured clear.
function _focusLine4(f, proj, team, c, run) {
  if (c.mode === "nodata") return { key: "NO DATA", text: "nothing reported yet", meta: "", tone: "stale" };
  const line = focusKeyLine(f, proj, team);
  if (line) return line;
  const hit = c.blocked && proj ? proj.rows.flatMap(r => r.blockers.map(b => ({ r, b })))[0] : null;
  if (hit) return { key: "BLOCKED", text: `${hit.r.name}: ${hit.b.title}`, meta: hit.b.id, tone: "blocked" };
  if (c.blocked) return { key: "BLOCKED", text: `${c.blocked} project blocker${c.blocked === 1 ? "" : "s"}, not listed`, meta: "", tone: "blocked" };
  if (run.length) return { key: "NOW", text: String(run[0].title), meta: run.length > 1 ? `+${run.length - 1}` : "", tone: "" };
  const pill = window.SteerCore.waitingPill(team && team.pulse);
  if (pill) return { key: "WAITING", text: pill.text, meta: pill.meta, tone: "alert" };
  const tickets = team && team.counts ? Number(team.counts.tickets) || 0 : 0;
  if (tickets) return { key: "TASKS", text: `${tickets} held, none running`, meta: "", tone: "" };
  const ready = !proj ? _focusQueued(team) : 0;
  if (ready) return { key: "READY", text: `${ready} queued, none running`, meta: "", tone: "ready" };
  if (c.mode === "clear" && !f && !proj && !_focusAffirmedClear(team)) {
    return { key: "QUIET", text: "nothing observed; not confirmed clear", meta: "", tone: "stale" };
  }
  if (c.mode === "clear") return { key: "ALL CLEAR", text: "nothing running or waiting", meta: "", tone: "clear" };
  return c.incomplete ? { key: "NO DATA", text: "some projects sent no counts", meta: "", tone: "stale" } : null;
}

// One state behind both the card and the sheet: the same focus, feed, running list, counts, tile reading and keyed
// line. Nothing the tile, roles or feed report can sit beside an all clear on either surface.
function focusTeamState(team, data) {
  const f = focusForTeam(team.owner, data);
  const proj = _focusProjects(team.owner, data);
  const run = _focusRunning(f, team);
  const c = focusRailCounts(f, proj, team);
  const line = _focusLine4(f, proj, team, c, run);
  // ALL CLEAR is the only line a clear card may carry: anything the tile, roles or feed still say keeps it a rail.
  if (c.mode === "clear" && (!line || line.key !== "ALL CLEAR")) c.mode = "rail";
  // Quiet with no role seen: NOW is unknown, not a measured zero.
  if (line && line.key === "QUIET" && !team.size) c.nowQ = c.incomplete = true;
  return { f, proj, run, c, line, priSet: focusPrioritySet(f, proj), steerN: steerCountForTeam(team.owner, team, data) };
}

function focusTeamRowHtml(team, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const { f, c, line, priSet, steerN } = focusTeamState(team, data);
  const nameHtml = team.isSystem && typeof ownerChipHtml === "function"
    ? ownerChipHtml(team.owner, "focus-team-name", team.teamName)
    : `<span class="focus-team-name">${esc(team.teamName)}</span>`;
  const setAge = priSet ? window.SteerCore.focusSetAgeText(f) : "";
  // Every card carries the count, so line 1 is one shape; a zero is quiet (no dot, muted).
  const forYouHtml = `<span class="focus-for-you${steerN ? "" : " is-zero"}">${steerN ? `<span class="focus-dot" aria-hidden="true"></span>` : ""}${steerN} for you</span>`;
  const word = v => (v.q ? "unknown" : _railN(v));
  const railText = `${c.mode === "stalled" ? "stalled, " : ""}${word(c.done)} done, ${c.mode === "nodata" || c.nowQ ? "unknown" : c.now} now, ${word(c.next)} next${c.blocked ? `, ${c.blocked} blocked` : ""}`;
  const aria = `${team.teamName}: ${priSet ? f.headline : "no priority set"}${setAge ? ` (${setAge})` : ""}. ${railText}`
    + `${line ? `. ${line.key.toLowerCase()}: ${line.text}${line.meta ? `, ${line.meta}` : ""}` : ""}. ${steerN} for you`;
  const lineHtml = line
    ? `<div class="focus-line${line.tone ? ` is-${line.tone}` : ""}"><span class="focus-line-k">${line.key}</span>`
      + `<span class="focus-line-t">${esc(line.text)}</span>${line.meta ? `<span class="focus-line-m">${esc(line.meta)}</span>` : ""}</div>`
    : "";
  const cls = `${team.isSystem ? " is-system" : ""}${team.active === false ? " is-standby" : ""}${line && line.tone === "alert" ? " is-alert" : ""}`;
  return `<div class="team-row is-focus is-${c.mode}${cls}" id="sys-team-${esc(team.owner)}" data-team="${esc(team.owner)}" data-focus-state="${c.mode}">`
    + `<button class="team-focus-btn" type="button" data-focus-owner="${esc(team.owner)}" aria-label="${esc(aria)}">`
    + `<div class="focus-row-top">${nameHtml}${setAge ? `<span class="focus-set-age">${esc(setAge)}</span>` : ""}${forYouHtml}</div>`
    + `<div class="focus-headline${priSet ? (f.stale ? " is-stale" : "") : " is-unset"}">${priSet ? esc(f.headline) : "No priority set"}</div>`
    + focusPipelineHtml(f, c) + lineHtml
    + `</button>${typeof teamWaitingHtml === "function" ? teamWaitingHtml(team.pulse) : ""}</div>`;
}

function _focusTeamLabel(owner) {
  if (typeof ownerName === "function") return ownerName(owner);
  const ws = (typeof WORKSPACE_LIST !== "undefined" && Array.isArray(WORKSPACE_LIST))
    ? WORKSPACE_LIST.find(w => w && w.id === owner)
    : null;
  return (ws && ws.label) ? String(ws.label) : (owner ? owner[0].toUpperCase() + owner.slice(1) : "Team");
}

// The sheet opens for every listed team: with no focus it still carries the roles, Steer and Catch me up.
function renderFocusSheetHtml(owner, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const own = String(owner || "");
  if (!FOCUS_OWNER_RE.test(own)) return "";
  const team = (typeof teamForOwner === "function" ? teamForOwner(own, data) : null) || { owner: own };
  const label = _focusTeamLabel(own);
  // The card's own state: the summary, the RUNNING NOW count and the keyed line say what the card said.
  const { f, proj, run, c, line, priSet, steerN } = focusTeamState(team, data);
  const w = { running: run, queued: f ? f.queued : [], shipped: f ? f.shipped : [], jobs_cap: f ? f.jobs_cap : null };
  const runN = w.running.length;
  const mode = c.mode;
  const capPart = w.jobs_cap !== null ? ` (cap ${w.jobs_cap})` : "";
  const unknownNow = mode === "nodata" || c.nowQ;
  const runPart = mode === "nodata" ? "No data reported yet" : c.nowQ ? "Running: unknown" : runN > 0 ? `${runN} running${capPart}`
    : (mode === "stalled" ? `Stalled${capPart}` : mode === "clear" ? `All clear${capPart}` : `Nothing running${capPart}`);
  const keyed = line && ["alert", "late", "blocked", "stale", "ready"].includes(line.tone) && mode !== "nodata"
    ? ` · ${line.key[0]}${line.key.slice(1).toLowerCase()}: ${line.text}` : "";
  const setAge = priSet ? window.SteerCore.focusSetAgeText(f) : "";
  const metaLine = `${runPart}${keyed} · ${steerN} waiting on you${setAge ? ` · focus ${setAge}` : ""}`;
  const rolesHtml = typeof teamRolesHtml === "function" ? teamRolesHtml(own, data) : "";

  const runningHtml = runN > 0
    ? `<div class="fsh-sec"><div class="fsh-sec-h">RUNNING NOW (${runN})</div><div class="fsh-list">`
      + w.running.map((r, i) => `<div class="fsh-run-row">`
        + `<span class="fsh-idx">#${i + 1}</span>`
        + `<span class="fsh-pulse-dot" aria-hidden="true"></span>`
        + `<span class="fsh-run-title">${esc(r.title)}</span>`
        + (r.elapsed ? `<span class="fsh-elapsed">${esc(r.elapsed)}</span>` : "")
        + (r.app ? providerMarkHtml(r, { live: true }) : (r.model ? `<span class="fsh-model">${esc(r.model)}</span>` : ""))
        + `</div>`).join("")
      + `</div></div>`
    : `<div class="fsh-sec"><div class="fsh-sec-h">RUNNING NOW (${unknownNow ? "?" : 0})</div>`
      + (mode === "clear" ? `<div class="fsh-empty">No autonomous jobs running right now.</div>`
        : unknownNow ? `<div class="fsh-empty is-unknown">${mode === "nodata" ? "Nothing reported yet" : "No working role verified"}: unknown, not zero.</div>` : "")
      + `</div>`;

  const queuedHtml = w.queued.length
    ? `<div class="fsh-sec"><div class="fsh-sec-h">QUEUED NEXT (${w.queued.length})</div><div class="fsh-chips">`
      + w.queued.map(q => `<span class="fsh-chip">${esc(q.title)}${q.age ? ` · ${esc(q.age)}` : ""}</span>`).join("")
      + `</div></div>`
    : "";

  const shippedHtml = w.shipped.length
    ? `<div class="fsh-sec"><div class="fsh-sec-h">SHIPPED TODAY (${w.shipped.length})</div><div class="fsh-list">`
      + w.shipped.map(s => `<div class="fsh-ship-row">`
        + `<span class="fsh-check" aria-hidden="true">✓</span>`
        + `<span class="fsh-ship-title">${esc(s.title)}</span>`
        + (s.age ? `<span class="fsh-age">${esc(s.age)}</span>` : "")
        + `</div>`).join("")
      + `</div></div>`
    : "";

  return `<div class="fsh-head-wrap"><div class="fsh-head">`
    + `<h2 class="fsh-title${priSet && f.stale ? " is-stale" : ""}" id="focusSheetTitle">${esc(label)}${priSet ? ` · ${esc(f.headline)}` : ""}</h2>`
    + `<button class="mix-close-x" type="button" aria-label="Close" data-focus-close>×</button>`
    + `</div><div class="fsh-meta">${esc(metaLine)}</div></div>`
    + `<div class="fsh-body">${mode === "stalled" && f ? focusStallHtml(f) : ""}${proj && f ? projectSheetHtml(f, proj, steerN) : runningHtml + queuedHtml + shippedHtml}${rolesHtml}</div>`
    + `<div class="fsh-foot">`
    + `<button class="fsh-btn-primary" type="button" data-focus-steer="${esc(own)}">Steer ${esc(label)}</button>`
    + `<button class="fsh-btn-ghost" type="button" data-focus-catchup="${esc(own)}">Deep Catch Me Up ›</button>`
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
