// Project rows on Live > Teams (steer focus projects): a workspace's own collector publishes them; the server
// projects them into data.focus[owner].projects with per-section freshness. Loaded before focus_sheet.js, which
// calls focusProjectsFor / projectRailHtml / projectSheetHtml. Stale, unknown and missing never read as zero.
const PROJECT_LINK_RE = /^https:\/\/[A-Za-z0-9.-]+(?::\d+)?(?:[/?#][^\s"'<>]*)?$/;
const PROJECT_ROW_ITEMS = 3;  // per section on the team row; the sheet lists every project
const PROJECT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function _projStr(v, max) { return typeof v === "string" ? v.trim().slice(0, max) : ""; }
function _projInt(v, lo, hi) { return Number.isInteger(v) && v >= lo && v <= hi ? v : null; }

function focusProjectsFor(owner, data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const key = String(owner || "");
  if (!/^[a-z0-9][a-z0-9_-]{0,31}$/.test(key) || !data) return null;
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
    // Measured only when the collector sent a list or a total: absent means no data, never zero.
    row.blockersMeasured = fresh && (Array.isArray(r.blockers) || total !== null);
    row.blockersTotal = row.blockersMeasured ? Math.max(total ?? 0, row.blockers.length) : 0;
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

// "" when the section has facts; otherwise why it has none. Stale and unknown never read as zero.
function _projGap(p, section) {
  if (p.state !== "fresh") return "stale";
  return p.unknown.includes(section) ? "unknown" : "";
}

function _projUnknown(r, key) { return r.unknown.includes(key); }

function _projNoData(p) { return p.source ? `no data from ${p.source}` : "no data"; }

// One section per rail line: { key, label, age, gap, items, empty }. Every age has one style ("12m ago",
// "just now"); items carry name, value and, for NEXT, a meta (date · percent) that never wraps away from it.
function projectSections(p, steerN) {
  const age = p.age !== null ? _projAge(p.age) : "unknown";
  const noData = _projNoData(p);
  const today = p.rows.map(r => {
    const known = r.today && !_projUnknown(r, "today");
    return { name: r.name, link: r.link, unknown: !known, value: known ? `${r.today.merged} merged · ${r.today.proven} proven` : noData };
  });
  // A section marked unknown wins over any value beside it: no milestone, date or "overdue" is shown for it.
  const next = p.rows.filter(r => r.next || _projUnknown(r, "next")).map(r => r.next && !_projUnknown(r, "next")
    ? { name: r.name, link: r.link, value: r.next.name, overdue: r.next.overdue,
        meta: [_projDate(r.next.date), r.next.percent !== null ? `${r.next.percent}%` : ""].filter(Boolean).join(" · ") }
    : { name: r.name, link: r.link, value: noData, unknown: true });
  const unmeasured = r => _projUnknown(r, "blocked") || !r.blockersMeasured;
  const blocked = p.rows.flatMap(r => unmeasured(r)
    ? [{ name: r.name, value: noData, unknown: true }]
    : r.blockers.map(b => ({ name: r.name, value: b.title, link: b.link, sub: [b.id, b.state, b.owner].filter(Boolean).join(" · ") })));
  const now = p.now.map(g => ({ name: g.name, value: String(g.count), kind: g.group, sub: g.tickets.join(", ") }));
  return [
    { key: "today", label: "TODAY", age, gap: _projGap(p, "today"), items: today, empty: "no projects" },
    { key: "now", label: "NOW", age: "just now", gap: "", items: now, empty: "nothing running" },
    { key: "next", label: "NEXT", age, gap: _projGap(p, "next"), items: next, empty: "no milestones" },
    { key: "blocked", label: "BLOCKED", age, gap: _projGap(p, "blocked"), items: blocked, empty: "none blocked",
      blockers: p.rows.reduce((n, r) => n + (_projUnknown(r, "blocked") ? 0 : r.blockersTotal), 0),
      noData: p.rows.filter(unmeasured).length, measured: p.rows.some(r => !unmeasured(r)), steerN },
  ];
}

function _projGapText(p, gap) { return gap === "unknown" ? _projNoData(p) : gap; }

function _projSummary(p, s) {
  if (s.key === "blocked") {
    // A measured zero reads "0 blocked"; projects with no blocker data are counted apart, never as zero.
    const head = s.gap ? _projGapText(p, s.gap)
      : (s.measured || !p.rows.length ? `${s.blockers} blocked${s.noData ? `, ${s.noData} with no data` : ""}` : _projNoData(p));
    return `${head} · ${s.steerN} on you`;
  }
  if (s.gap) return _projGapText(p, s.gap);
  if (!s.items.length) return s.empty;
  return s.items.map(it => `${it.name}${s.key === "next" ? ":" : ""} ${it.value}${it.meta ? `, ${it.meta}` : ""}${it.overdue ? ", overdue" : ""}`).join("; ");
}

function _projLine(key, label, age, valHtml, cls = "") {
  return `<div class="prail-line is-${key}${cls}"><span class="prail-k">${label}<span class="prail-asof">${esc(age)}</span></span>`
    + `<span class="prail-v">${valHtml}</span></div>`;
}

function _projItemHtml(s, it) {
  const cls = `prail-item${it.kind === "untracked" ? " is-untracked" : ""}${it.unknown ? " is-unknown" : ""}`;
  if (s.key === "now") return `<span class="${cls}">${esc(it.name)} <b>${esc(it.value)}</b></span>`;
  if (s.key === "next" && !it.unknown) {
    return `<span class="${cls}"><span class="prail-name">${esc(it.name)}: ${esc(it.value)}</span>`
      + `<span class="prail-meta">${esc(it.meta)}${it.overdue ? ` <b class="prail-overdue">overdue</b>` : ""}</span></span>`;
  }
  return `<span class="${cls}"><span class="prail-name">${esc(it.name)}${s.key === "next" ? ":" : ""}</span><b class="prail-val">${esc(it.value)}</b></span>`;
}

function projectRailHtml(f, p, steerN) {
  // PRIORITY is the human-ruled headline, labelled so it reads as the order, not as a title; its age is when it was set.
  const priAge = p.prioritySet && f.set_age_seconds !== null ? _projAge(f.set_age_seconds) : "";
  const lines = [_projLine("priority", "PRIORITY", priAge,
    p.prioritySet ? esc(f.headline) : "not set", f.stale || !p.prioritySet ? " is-stale" : "")];
  for (const s of projectSections(p, steerN)) {
    const val = s.gap || !s.items.length || s.key === "blocked"
      ? esc(_projSummary(p, s))
      : s.items.slice(0, s.key === "now" ? 20 : PROJECT_ROW_ITEMS).map(it => _projItemHtml(s, it)).join("")
        + (s.key !== "now" && s.items.length > PROJECT_ROW_ITEMS ? `<span class="prail-more">+${s.items.length - PROJECT_ROW_ITEMS} more</span>` : "");
    lines.push(_projLine(s.key, s.label, s.age, val, s.gap ? ` is-${s.gap}` : ""));
  }
  return `<div class="prail" aria-hidden="true">${lines.join("")}</div>`;
}

function _projLink(text, link) {
  return link ? `<a class="fsh-proj-link" href="${esc(link)}" target="_blank" rel="noopener noreferrer">${esc(text)}</a>` : esc(text);
}

function projectSheetHtml(f, p, steerN) {
  const priAge = p.prioritySet && f.set_age_seconds !== null ? _projAge(f.set_age_seconds) : "";
  const out = [`<div class="fsh-sec"><div class="fsh-sec-h">PRIORITY${priAge ? ` · set ${esc(priAge)}` : ""}</div>`
    + `<div class="fsh-proj-pri${f.stale || !p.prioritySet ? " is-stale" : ""}">${p.prioritySet ? esc(f.headline) : "Not set"}</div></div>`];
  for (const s of projectSections(p, steerN)) {
    const head = `<div class="fsh-sec-h">${s.key === "blocked" ? "BLOCKED / ON YOU" : s.label} · as of ${esc(s.age)}</div>`;
    const onYou = s.key === "blocked"
      ? `<div class="fsh-proj-row"><span class="fsh-proj-name">Waiting on you</span><span class="fsh-proj-val">${s.steerN}</span></div>` : "";
    if (s.gap) {
      const why = s.gap === "unknown" ? `${esc(_projNoData(p)[0].toUpperCase() + _projNoData(p).slice(1))}: the collector could not read this, so it is unknown, not zero.`
        : (p.state === "unreadable" ? "Stale: the project rows could not be read. Counts are hidden, not zero."
          : `Stale: the last rows are ${esc(_projAge(p.age))}. Counts are hidden, not zero.`);
      out.push(`<div class="fsh-sec">${head}<div class="fsh-empty is-${s.gap}">${why}</div>${onYou ? `<div class="fsh-list">${onYou}</div>` : ""}</div>`);
      continue;
    }
    const rows = s.items.map(it => {
      const blockerRow = s.key === "blocked" && !it.unknown;
      const lead = blockerRow ? _projLink(it.value, it.link) : _projLink(it.name, it.link);
      const val = blockerRow ? esc(it.name) : esc([it.value, it.meta].filter(Boolean).join(" · "));
      return `<div class="fsh-proj-row${it.kind === "untracked" ? " is-untracked" : ""}${it.unknown ? " is-unknown" : ""}">`
        + `<span class="fsh-proj-name">${lead}${it.sub ? `<span class="fsh-proj-sub">${esc(it.sub)}</span>` : ""}</span>`
        + `<span class="fsh-proj-val">${val}${it.overdue ? ` <b class="prail-overdue">overdue</b>` : ""}</span></div>`;
    }).join("");
    const listed = s.key === "blocked" ? s.items.filter(it => !it.unknown).length : 0;
    const more = s.key === "blocked" && s.blockers > listed
      ? `<div class="fsh-proj-row"><span class="fsh-proj-name">${s.blockers - listed} more not listed</span><span class="fsh-proj-val"></span></div>` : "";
    // "None blocked" only when every project measured zero; a counted but unlisted blocker reads as "not listed".
    const empty = rows || more ? "" : `<div class="fsh-empty">${esc(s.empty[0].toUpperCase() + s.empty.slice(1))}.</div>`;
    out.push(`<div class="fsh-sec">${head}${empty}${rows || more || onYou ? `<div class="fsh-list">${rows}${more}${onYou}</div>` : ""}</div>`);
  }
  if (p.source) out.push(`<div class="fsh-proj-src">Rows from ${esc(p.source)}</div>`);
  return out.join("");
}

